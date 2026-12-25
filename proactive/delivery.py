"""主动消息投递：发送、分条、记账、写历史、写事件与记忆。

- `send_text` / `send_burst`：只负责把文本发出去（context.send_message 或测试注入的 sender）；
- `record_sent` / `record_failure`：账本 + `last_proactive` 元信息 + 事件 + 关系时间；
- `write_history`：direct 模式把 assistant 消息补进会话历史；
- `cleanup_wake_history`：wake 模式按 `wake_history_mode` / `persist_proactive_history` 清理历史。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core import errors as E
from .verify import split_burst

logger = logging.getLogger("astrbot_plugin_humanoid_companion")


@dataclass
class DeliveryResult:
    ok: bool = False
    code: str = E.OK
    detail: str = ""
    text: str = ""
    parts: list[str] = field(default_factory=list)
    ledger_id: int = 0
    via: str = "direct"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "detail": self.detail,
            "text": self.text,
            "parts": len(self.parts),
            "via": self.via,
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

    # ------------------------------------------------------------------ 发送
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

    async def send_burst(self, umo: str, text: str, *, allow_burst: bool | None = None) -> DeliveryResult:
        """按配置分条发送（allow_burst）。"""
        if allow_burst is None:
            allow_burst = self._flag("allow_burst", True)
        parts = split_burst(text, max_parts=4) if allow_burst else [text]
        if not parts:
            return DeliveryResult(False, E.VERIFY_EMPTY, "内容为空", text)
        sent: list[str] = []
        for i, part in enumerate(parts):
            ok, detail = await self.send_text(umo, part)
            if not ok:
                return DeliveryResult(False, E.SEND_FAILED, detail, text, sent, via="direct")
            sent.append(part)
            if i < len(parts) - 1:
                lo = max(0.0, self._float("part_interval_min_seconds", 1.2))
                hi = max(lo, self._float("part_interval_max_seconds", 4.0))
                delay = lo + (hi - lo) * 0.5
                if delay > 0:
                    await asyncio.sleep(delay)
        return DeliveryResult(True, E.OK, "", text, sent, via="direct")

    # ------------------------------------------------------------------ 记账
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
        now: int | None = None,
    ) -> dict[str, Any]:
        """发送成功后记账：账本、事件、关系时间、last_proactive 元信息。"""
        ts = int(now if now is not None else self.clock.ts())
        if ledger_id:
            try:
                self.db.update_ledger(ledger_id, state="delivered", sent_at=ts, text=text if self._flag("store_message_text", True) else "")
            except Exception:
                pass
        store_text = self._flag("store_message_text", True)
        try:
            self.db.add_event(
                role_id,
                user_id,
                "proactive",
                (text if store_text else "[主动消息]")[:500],
                scope=umo,
                ts=ts,
                meta={"intent": intent, "kind": kind, "via": via, "parts": parts},
            )
        except Exception:
            pass
        # 关系上的最近主动时间
        try:
            rel = self.db.get_relation(role_id, user_id)
            if rel is not None:
                rel.last_proactive_at = ts
                self.db.save_relation(rel)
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
        now: int | None = None,
    ) -> dict[str, Any]:
        ts = int(now if now is not None else self.clock.ts())
        if ledger_id:
            try:
                self.db.update_ledger(ledger_id, state="failed", error=f"{code}: {detail}"[:300], sent_at=ts)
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
                    state="failed",
                    meta={"error": f"{code}: {detail}"[:300], "via": "direct"},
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
        self._meta_last(umo, payload)
        return payload

    # ------------------------------------------------------------------ 历史
    async def _conversations(self) -> Any:
        if self.context is None:
            return None
        return getattr(self.context, "conversations", None)

    async def write_history(self, umo: str, text: str) -> bool:
        """direct 模式：把主动消息作为 assistant 消息补进会话历史。"""
        if not self._flag("persist_proactive_history", True):
            return False
        mgr = await self._conversations()
        if mgr is None:
            return False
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
            history.append({"role": "assistant", "content": text})
            await mgr.update_conversation(umo, cid, history=history)
            return True
        except Exception as exc:
            logger.debug("写主动消息历史失败: %s", exc)
            return False

    async def cleanup_wake_history(
        self,
        umo: str,
        *,
        cue: str = "",
        bot_text: str = "",
        mode: str = "strip",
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
    async def capture_memory(self, role_id: str, umo: str, text: str, *, is_group: bool, now: int | None = None) -> None:
        if self.memory is None:
            return
        try:
            await self.memory.capture_bot(role_id, umo, text, is_group=is_group, now=now)
        except Exception as exc:
            logger.debug("主动消息写入记忆失败: %s", exc)
