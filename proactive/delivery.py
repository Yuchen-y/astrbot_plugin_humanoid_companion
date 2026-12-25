"""主动消息投递：发送、分条、重试、平台熔断、记账、写历史、写事件与记忆。

- `send_text` / `send_burst`：只负责把文本发出去（context.send_message 或测试注入的 sender）；
  发送失败按错误类型分类（timeout/network → 结果未知，rate_limit/unreachable/send → 明确失败），
  按 `send_retry_attempts` 重试，并维护按平台前缀的熔断器；
- `record_sent` / `record_failure`：账本 + `last_proactive` 元信息 + 事件 + 关系时间；
  `group_store_message_text=false` 时群聊不落正文；失败时清空正文；
- `write_history`：direct 模式把 assistant 消息补进会话历史（去重 + 重试 1 次）；
- `cleanup_wake_history`：wake 模式按 `wake_history_mode` / `persist_proactive_history` 清理历史。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core import errors as E
from ..core.textutil import normalize, similarity
from .verify import split_burst

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

# 结果「未知」的错误类型：发送请求可能已到达平台，但拿不到确认
UNKNOWN_ERROR_KINDS = ("timeout", "network")
# 不计入平台熔断的错误类型（空稿等本地问题）
NON_SEND_ERROR_KINDS = ("empty",)


def classify_failure(detail: str) -> str:
    """把发送失败原因分类：timeout / network / rate_limit / unreachable / empty / send。"""
    d = str(detail or "").lower()
    if any(k in d for k in ("timeout", "timed out", "time out", "超时")):
        return "timeout"
    if any(k in d for k in ("connection", "connectionreset", "reset by peer", "eof", "network", "broken pipe", "网络", "断开")):
        return "network"
    if any(k in d for k in ("rate limit", "ratelimit", "too many", "429", "限流", "频率")):
        return "rate_limit"
    if any(k in d for k in ("no such", "not found", "blocked", "unreachable", "not exist", "peer", "拉黑", "不在群", "未找到", "没有可用的发送")):
        return "unreachable"
    if any(k in d for k in ("内容为空", "empty")):
        return "empty"
    return "send"


@dataclass
class DeliveryResult:
    ok: bool = False
    code: str = E.OK
    detail: str = ""
    text: str = ""
    parts: list[str] = field(default_factory=list)
    ledger_id: int = 0
    via: str = "direct"
    error_kind: str = ""
    attempts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "detail": self.detail,
            "text": self.text,
            "parts": len(self.parts),
            "via": self.via,
            "error_kind": self.error_kind,
            "attempts": self.attempts,
        }


class Delivery:
    """主动消息发送与记账。"""

    def __init__(
        self,
        config: Any,
        db: Any,
        clock: Any,
        *,
        context: Any = None,
        memory: Any = None,
        sender: Callable[[str, str], Awaitable[bool]] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.context = context
        self.memory = memory
        self.sender = sender

    # ------------------------------------------------------------------ 配置
    def _flag(self, key: str, default: bool = False) -> bool:
        try:
            return bool(self.config.get_bool(key, default))
        except Exception:
            return default

    def _int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.config.get_int(key, default))
        except Exception:
            return default

    def _float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.config.get_float(key, default))
        except Exception:
            return default

    # ------------------------------------------------------------------ 发送
    async def send_text(self, umo: str, text: str) -> tuple[bool, str]:
        """发送一条文本，返回 (ok, detail)。"""
        text = str(text or "").strip()
        if not text:
            return False, "内容为空"
        if self.sender is not None:
            try:
                ok = await self.sender(umo, text)
                return bool(ok), "" if ok else "sender 返回 False"
            except Exception as exc:
                return False, f"{type(exc).__name__}: {exc}"
        ctx = self.context
        if ctx is None:
            return False, "没有可用的发送上下文"
        try:
            chain = None
            try:
                from astrbot.api.event import MessageChain  # type: ignore

                chain = MessageChain().message(text)
            except Exception:
                chain = None
            if chain is not None:
                res = await ctx.send_message(umo, chain)
            else:
                res = await ctx.send_message(umo, text)
            if res is False:
                return False, "平台返回发送失败"
            return True, ""
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    async def _send_part(self, umo: str, part: str) -> tuple[bool, str, int]:
        """发送单段，按 `send_retry_attempts` 重试；返回 (ok, detail, attempts)。"""
        retries = max(0, self._int("send_retry_attempts", 1))
        interval = max(0.0, self._float("send_retry_interval_seconds", 0.5))
        attempts = 0
        detail = ""
        kind = ""
        for i in range(retries + 1):
            attempts = i + 1
            ok, detail = await self.send_text(umo, part)
            if ok:
                self.note_send_result(umo, True)
                return True, "", attempts
            kind = classify_failure(detail)
            if kind in ("empty", "unreachable", "rate_limit") or i >= retries:
                break
            if interval > 0:
                await asyncio.sleep(interval)
        # 平台熔断按「一次发送请求」计数，而不是按重试次数放大（P1-2）。
        self.note_send_result(umo, False, error_kind=kind or "send")
        return False, detail, attempts

    async def send_burst(
        self,
        umo: str,
        text: str,
        *,
        allow_burst: bool | None = None,
        max_parts: int | None = None,
    ) -> DeliveryResult:
        """按配置分条发送（allow_burst）；`max_parts` 可限制段数（如群话题）。"""
        if allow_burst is None:
            allow_burst = self._flag("allow_burst", True)
        parts = split_burst(text, max_parts=max(1, int(max_parts or 4))) if allow_burst else [text]
        if not parts:
            return DeliveryResult(False, E.VERIFY_EMPTY, "内容为空", text, error_kind="empty")
        sent: list[str] = []
        total_attempts = 0
        for i, part in enumerate(parts):
            ok, detail, attempts = await self._send_part(umo, part)
            total_attempts += attempts
            if not ok:
                kind = classify_failure(detail)
                error_kind = "unknown" if kind in UNKNOWN_ERROR_KINDS else kind
                return DeliveryResult(
                    False,
                    E.SEND_FAILED,
                    detail,
                    text,
                    sent,
                    via="direct",
                    error_kind=error_kind,
                    attempts=total_attempts,
                )
            sent.append(part)
            if i < len(parts) - 1:
                lo = max(0.0, self._float("part_interval_min_seconds", 1.2))
                hi = max(lo, self._float("part_interval_max_seconds", 4.0))
                delay = lo + (hi - lo) * 0.5
                if delay > 0:
                    await asyncio.sleep(delay)
        return DeliveryResult(True, E.OK, "", text, sent, via="direct", attempts=total_attempts)

    # ------------------------------------------------------------------ 平台熔断
    def platform_of(self, umo: str) -> str:
        return str(umo or "").split(":", 1)[0] or "unknown"

    def _breaker_key(self, umo: str) -> str:
        return f"proactive_platform_breaker:{self.platform_of(umo)}"

    def platform_breaker_left(self, umo: str, now: int | None = None) -> int:
        """平台熔断剩余秒数（0 表示未熔断）。"""
        ts = int(now if now is not None else self.clock.ts())
        try:
            data = self.db.get_meta(self._breaker_key(umo))
        except Exception:
            data = None
        if isinstance(data, dict):
            try:
                until = int(data.get("until", 0) or 0)
            except Exception:
                until = 0
            if until > ts:
                return until - ts
        return 0

    def note_send_result(self, umo: str, ok: bool, now: int | None = None, error_kind: str = "") -> dict[str, Any]:
        """发送成功后清空平台失败计数；失败累计到阈值后进入冷却。"""
        ts = int(now if now is not None else self.clock.ts())
        key = self._breaker_key(umo)
        try:
            old = self.db.get_meta(key)
        except Exception:
            old = None
        data = old if isinstance(old, dict) else {}
        if ok:
            data = {"failures": 0, "until": 0, "last_ok": ts}
        elif str(error_kind or "") in NON_SEND_ERROR_KINDS:
            return data
        else:
            threshold = max(0, self._int("platform_breaker_threshold", 3))
            cooldown = max(1, self._int("platform_breaker_cooldown_seconds", 300))
            failures = int(data.get("failures", 0) or 0) + 1
            until = int(data.get("until", 0) or 0)
            if threshold > 0 and failures >= threshold:
                until = ts + cooldown
            data = {
                "failures": failures,
                "until": until,
                "last_fail": ts,
                "error_kind": str(error_kind or "send"),
            }
        try:
            self.db.set_meta(key, data)
        except Exception:
            pass
        return data

    # ------------------------------------------------------------------ 记账
    def _store_text(self, umo: str, is_group: bool = False) -> bool:
        if not self._flag("store_message_text", True):
            return False
        if is_group and not self._flag("group_store_message_text", True):
            return False
        return True

    def _ledger_add(
        self,
        umo: str,
        *,
        user_id: str,
        kind: str,
        intent: str,
        text: str,
        state: str,
        idempotency_key: str = "",
        meta: dict[str, Any] | None = None,
        now: int | None = None,
    ) -> int:
        ts = int(now if now is not None else self.clock.ts())
        try:
            return int(
                self.db.add_ledger(
                    umo,
                    user_id=user_id,
                    kind=kind,
                    intent=intent,
                    text=text,
                    state=state,
                    idempotency_key=idempotency_key,
                    meta=meta or {},
                    ts=ts,
                )
            )
        except Exception as exc:
            logger.debug("写入主动账本失败: %s", exc)
            return 0

    def _meta_last(self, umo: str, payload: dict[str, Any]) -> None:
        try:
            self.db.set_meta(f"last_proactive:{umo}", payload)
        except Exception:
            pass

    def record_sent(
        self,
        umo: str,
        *,
        user_id: str,
        role_id: str,
        kind: str,
        intent: str,
        text: str,
        ledger_id: int = 0,
        via: str = "direct",
        parts: int = 1,
        gates: list[dict[str, Any]] | None = None,
        is_group: bool = False,
        now: int | None = None,
    ) -> dict[str, Any]:
        """发送成功后记账：账本、事件、关系时间、last_proactive 元信息。"""
        ts = int(now if now is not None else self.clock.ts())
        # 发送成功：清空平台失败计数（wake 路径不经过 `_send_part`，在这里补记）。
        self.note_send_result(umo, True, now=ts)
        store_text = self._store_text(umo, is_group)
        if ledger_id:
            try:
                self.db.update_ledger(
                    ledger_id,
                    state="delivered",
                    sent_at=ts,
                    text=text if store_text else "",
                )
            except Exception:
                pass
        try:
            self.db.add_event(
                role_id,
                user_id,
                "proactive",
                (text if store_text else "[主动消息]")[:500],
                scope=umo,
                ts=ts,
                meta={"intent": intent, "kind": kind, "via": via, "parts": parts, "is_group": is_group},
            )
        except Exception:
            pass
        # 关系上的最近主动时间（仅私聊；群聊用 group_state）
        # 无回复计数：若上次主动之后用户没有发过消息（last_talk_at 未更新），本次 +1；
        # 用户发来消息时由引擎 `observe_message` / roleplay `record_turn` 清零。
        if not is_group:
            try:
                rel = self.db.get_relation(role_id, user_id)
                if rel is not None:
                    old_pro = int(rel.last_proactive_at or 0)
                    last_talk = int(rel.last_talk_at or 0)
                    if old_pro and last_talk <= old_pro:
                        rel.no_reply_streak = int(rel.no_reply_streak or 0) + 1
                    elif not old_pro:
                        rel.no_reply_streak = max(0, int(rel.no_reply_streak or 0))
                    rel.last_proactive_at = ts
                    self.db.save_relation(rel)
            except Exception:
                pass
        try:
            self.db.set_meta(f"last_bot_at:{umo}", ts)
        except Exception:
            pass
        payload = {
            "ts": ts,
            "code": E.OK,
            "detail": "",
            "kind": kind,
            "intent": intent,
            "via": via,
            "parts": parts,
            "text": text[:200] if store_text else "",
            "gates": gates or [],
        }
        self._meta_last(umo, payload)
        return payload

    def record_failure(
        self,
        umo: str,
        *,
        user_id: str,
        role_id: str,
        kind: str,
        intent: str,
        code: str,
        detail: str = "",
        ledger_id: int = 0,
        gates: list[dict[str, Any]] | None = None,
        is_group: bool = False,
        error_kind: str = "send",
        state: str = "",
        now: int | None = None,
    ) -> dict[str, Any]:
        """记录一次失败：`error_kind` 区分发送失败 / LLM / 校验 / wake，供熔断与 why 使用。"""
        ts = int(now if now is not None else self.clock.ts())
        if not state:
            state = "unknown" if str(error_kind or "").lower() in UNKNOWN_ERROR_KINDS else "failed"
        # 平台熔断由 `_send_part`/`send_burst` 记账；`record_sent` 清空成功计数。
        # 这里不重复计数，避免一次失败被记两次（P0-3/P1-2）。
        store_text = self._store_text(umo, is_group)
        meta = {
            "error": f"{code}: {detail}"[:300],
            "error_kind": str(error_kind or "send"),
            "role_id": str(role_id or ""),
            "via": "direct",
        }
        if ledger_id:
            try:
                self.db.update_ledger(
                    ledger_id,
                    state=state,
                    error=f"{code}: {detail}"[:300],
                    sent_at=ts,
                    text="" if not store_text else None,
                    meta=meta,
                )
            except Exception:
                pass
        else:
            # 没有预先写入 pending 账本（例如校验失败、wake 失败）时补一条失败记录，
            # 便于 /companion why 与熔断计数看到这次尝试。
            try:
                self.db.add_ledger(
                    umo,
                    user_id=user_id,
                    kind=kind,
                    intent=intent,
                    text="",
                    state=state,
                    meta=meta,
                    ts=ts,
                )
            except Exception:
                pass
        payload = {
            "ts": ts,
            "code": code,
            "detail": detail,
            "kind": kind,
            "intent": intent,
            "via": "direct",
            "error_kind": str(error_kind or "send"),
            "gates": gates or [],
        }
        self._meta_last(umo, payload)
        return payload

    def record_skipped(
        self,
        umo: str,
        *,
        code: str,
        detail: str = "",
        gates: list[dict[str, Any]] | None = None,
        kind: str = "",
        intent: str = "",
        record: bool = True,
        now: int | None = None,
    ) -> dict[str, Any]:
        """没有发送（被闸门拦下）时只更新 last_proactive 供 /companion why。"""
        ts = int(now if now is not None else self.clock.ts())
        payload = {
            "ts": ts,
            "code": code,
            "detail": detail,
            "kind": kind,
            "intent": intent,
            "via": "skipped",
            "gates": gates or [],
        }
        if record:
            self._meta_last(umo, payload)
        return payload

    # ------------------------------------------------------------------ 历史
    async def _conversations(self) -> Any:
        if self.context is None:
            return None
        return getattr(self.context, "conversations", None)

    async def write_history(self, umo: str, text: str, *, is_group: bool = False) -> bool:
        """direct 模式：把主动消息作为 assistant 消息补进会话历史（去重 + 重试 1 次）。"""
        if not self._flag("persist_proactive_history", True):
            return False
        if is_group and self._flag("history_private_only", True):
            return False
        mgr = await self._conversations()
        if mgr is None:
            return False
        norm = normalize(text)
        for attempt in range(2):
            try:
                cid = await mgr.get_curr_conversation_id(umo)
                if not cid:
                    try:
                        cid = await mgr.new_conversation(umo)
                    except Exception:
                        cid = None
                if not cid:
                    return False
                conv = await mgr.get_conversation(umo, cid)
                if conv is None:
                    return False
                raw = getattr(conv, "history", "[]")
                history = json.loads(raw) if isinstance(raw, str) else list(raw or [])
                # 去重：末条已是相同/高度相似的 assistant 消息则跳过，避免重复写回
                for item in reversed(history[-2:]):
                    if not isinstance(item, dict) or item.get("role") != "assistant":
                        continue
                    last = str(item.get("content") or "")
                    if not last:
                        continue
                    if normalize(last) == norm or similarity(last, text) >= 0.92:
                        return False
                    break
                history.append({"role": "assistant", "content": text})
                await mgr.update_conversation(umo, cid, history=history)
                return True
            except Exception as exc:
                logger.debug("写主动消息历史失败（第 %d 次）: %s", attempt + 1, exc)
        return False

    async def cleanup_wake_history(
        self,
        umo: str,
        *,
        cue: str = "",
        bot_text: str = "",
        mode: str = "strip",
        is_group: bool = False,
    ) -> bool:
        """wake 模式发送后清理历史中的合成 user 消息 / 助手消息。

        - mode == "strip"：移除与 cue 匹配的最后一条 user 消息；
        - persist_proactive_history == False：移除最后一条 assistant 消息。
        """
        mgr = await self._conversations()
        if mgr is None:
            return False
        try:
            cid = await mgr.get_curr_conversation_id(umo)
            if not cid:
                return False
            conv = await mgr.get_conversation(umo, cid)
            if conv is None:
                return False
            raw = getattr(conv, "history", "[]")
            history = json.loads(raw) if isinstance(raw, str) else list(raw or [])
            if not history:
                return False
            changed = False
            if not self._flag("persist_proactive_history", True):
                if history and history[-1].get("role") == "assistant":
                    last = str(history[-1].get("content") or "")
                    if not bot_text or last.strip() == bot_text.strip() or bot_text.strip() in last:
                        history.pop()
                        changed = True
            if mode == "strip" and cue:
                for i in range(len(history) - 1, -1, -1):
                    item = history[i]
                    if item.get("role") != "user":
                        continue
                    content = str(item.get("content") or "")
                    if content.strip() == cue.strip() or content.strip().startswith("【主动消息任务】"):
                        history.pop(i)
                        changed = True
                    break
            if changed:
                await mgr.update_conversation(umo, cid, history=history)
            return changed
        except Exception as exc:
            logger.debug("清理主动消息历史失败: %s", exc)
            return False

    # ------------------------------------------------------------------ 记忆
    async def capture_memory(
        self,
        role_id: str,
        umo: str,
        text: str,
        *,
        is_group: bool,
        now: int | None = None,
        ledger_id: int = 0,
    ) -> None:
        """主动消息写回记忆；`history_ingest` 关闭时跳过，按 ledger_id 幂等。"""
        if self.memory is None:
            return
        if not self._flag("history_ingest", True):
            return
        key = f"proactive_mem:{role_id}:{ledger_id}" if ledger_id else ""
        if key:
            try:
                if self.db.get_meta(key):
                    return
            except Exception:
                pass
        try:
            await self.memory.capture_bot(role_id, umo, text, is_group=is_group, now=now)
            if key:
                try:
                    self.db.set_meta(key, 1)
                except Exception:
                    pass
        except Exception as exc:
            logger.debug("主动消息写入记忆失败: %s", exc)
