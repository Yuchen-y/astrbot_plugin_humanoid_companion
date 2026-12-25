"""主动消息引擎：心跳、闸门、候选、生成、校验、投递、wake 集成与诊断。

工作流（私聊）：
  心跳 tick → 闸门链 → 冲动结算 → 候选排序 → 生成（direct/wake/simulated）
  → 校验（+补救重试）→ 投递 → 记账/事件/历史/记忆 → 扣减冲动。

wake 模式（默认）：
  `wake_main_agent` 把一条 AgentWakeupEvent 放进主代理管道；
  本插件在 `on_llm_request` 中注入主动任务块并（按 `wake_history_mode`）改写 prompt；
  在 `on_llm_response` 中校验/补救改写响应文本并记账；在 `after_message_sent` 中清理历史。
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any, Awaitable, Callable

from ..core import errors as E
from ..core.textutil import estimate_tokens
from ..inject.builder import make_temp_part
from .candidates import Candidate, CandidateBuilder
from .delivery import Delivery
from .desire import FIRE_THRESHOLD, UrgeManager
from .group import GroupManager
from .guards import GuardChain
from .intents import intent_hint, intent_label
from .verify import split_burst, verify_text

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

PLUGIN_ID = "astrbot_plugin_humanoid_companion"
PENDING_TTL_SECONDS = 600
WAKE_HISTORY_MARK = "【主动消息任务】"


def _resp_text(resp: Any) -> str:
    if resp is None:
        return ""
    try:
        chain = getattr(resp, "result_chain", None)
        if chain is not None and hasattr(chain, "get_plain_text"):
            text = chain.get_plain_text()
            if text:
                return str(text)
    except Exception:
        pass
    try:
        return str(getattr(resp, "completion_text", "") or "")
    except Exception:
        return ""


def _set_resp_text(resp: Any, text: str) -> bool:
    """改写响应文本（wake 模式校验失败后补救用）。"""
    changed = False
    try:
        if hasattr(resp, "completion_text"):
            resp.completion_text = text
            changed = True
    except Exception:
        pass
    try:
        from astrbot.api.event import MessageChain  # type: ignore

        resp.result_chain = MessageChain().message(text)
        changed = True
    except Exception:
        # 没有 MessageChain 时用最小对象兜底
        try:
            class _Chain:
                def __init__(self, t: str) -> None:
                    self._t = t

                def get_plain_text(self) -> str:
                    return self._t

            resp.result_chain = _Chain(text)
            changed = True
        except Exception:
            pass
    return changed


class ProactiveEngine:
    """主动消息总控。"""

    def __init__(
        self,
        config: Any,
        db: Any,
        clock: Any,
        *,
        persona: Any = None,
        state: Any = None,
        mood: Any = None,
        schedule: Any = None,
        body: Any = None,
        master: Any = None,
        memory: Any = None,
        provider: Any = None,
        context: Any = None,
        sender: Callable[[str, str], Awaitable[bool]] | None = None,
        wake_fn: Callable[[str, str], Awaitable[bool]] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.persona = persona
        self.state = state
        self.mood = mood
        self.schedule = schedule
        self.body = body
        self.master = master
        self.memory = memory
        self.provider = provider
        self.context = context
        self.wake_fn = wake_fn

        self.urge = UrgeManager(config, db, clock)
        self.guards = GuardChain(config, db, clock)
        store = getattr(memory, "store", None) if memory is not None else None
        self.candidates = CandidateBuilder(
            config, db, clock, schedule=schedule, store=store, persona=persona
        )
        self.delivery = Delivery(
            config, db, clock, context=context, memory=memory, sender=sender
        )
        self.group = GroupManager(config, db, clock)
        self._task: asyncio.Task | None = None
        self._stopped = False
        self._last_prune_day = ""

    # ------------------------------------------------------------------ 基础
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

    def _meta(self, key: str, default: Any = None) -> Any:
        try:
            val = self.db.get_meta(key)
        except Exception:
            return default
        return default if val is None else val

    def _set_meta(self, key: str, value: Any) -> None:
        try:
            self.db.set_meta(key, value)
        except Exception:
            pass

    def enabled(self) -> bool:
        if not self._flag("proactive_enabled", True) and not self._flag("group_proactive_enabled", False):
            return False
        return True

    def paused(self, umo: str = "") -> bool:
        return self.guards.is_paused(umo)

    def pause(self, umo: str = "", paused: bool = True) -> None:
        self.guards.set_paused(umo, paused)

    # ------------------------------------------------------------------ 目标
    def _targets_meta(self) -> dict[str, Any]:
        m = self._meta("proactive_targets", {})
        return m if isinstance(m, dict) else {}

    def register_target(
        self,
        umo: str,
        user_id: str,
        role_id: str = "default",
        is_group: bool = False,
        now: int | None = None,
    ) -> None:
        """记录一个可主动触达的会话（心跳只会考虑这里登记过的会话）。"""
        if not umo:
            return
        ts = int(now if now is not None else self.clock.ts())
        targets = self._targets_meta()
        targets[umo] = {
            "umo": umo,
            "user_id": str(user_id or ""),
            "role_id": str(role_id or "default"),
            "is_group": bool(is_group),
            "last_seen": ts,
            "registered_at": int((targets.get(umo) or {}).get("registered_at", ts) or ts),
        }
        self._set_meta("proactive_targets", targets)

    def unregister_target(self, umo: str) -> None:
        targets = self._targets_meta()
        if umo in targets:
            targets.pop(umo, None)
            self._set_meta("proactive_targets", targets)

    def targets(self) -> list[dict[str, Any]]:
        targets = self._targets_meta()
        out = [v for v in targets.values() if isinstance(v, dict)]
        out.sort(key=lambda x: int(x.get("last_seen", 0) or 0), reverse=True)
        return out

    def seed_targets(self, now: int | None = None) -> int:
        """按 `seed_users` + `seed_platform` 预登记私聊目标。"""
        try:
            users = [str(x) for x in (self.config.get_list("seed_users") or [])]
        except Exception:
            users = []
        platform = ""
        try:
            platform = str(self.config.get_str("seed_platform", "aiocqhttp") or "aiocqhttp")
        except Exception:
            platform = "aiocqhttp"
        count = 0
        for uid in users:
            if not uid:
                continue
            umo = f"{platform}:FriendMessage:{uid}"
            self.register_target(umo, uid, "default", False, now=now)
            count += 1
        return count

    # ------------------------------------------------------------------ 心跳
    async def start(self) -> None:
        if self.context is None:
            return
        if not self.enabled():
            return
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self.seed_targets()
        self._task = asyncio.create_task(self._heartbeat_loop())

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def _heartbeat_loop(self) -> None:
        # 启动后稍等，避免与启动流程抢资源
        await asyncio.sleep(random.uniform(20, 60))
        while not self._stopped:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("主动消息心跳异常", exc_info=True)
            lo = max(1, self._int("heartbeat_min_minutes", 6))
            hi = max(lo, self._int("heartbeat_max_minutes", 18))
            delay = random.uniform(lo, hi) * 60
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise

    async def tick(self, now: int | None = None) -> dict[str, Any]:
        """一轮心跳：对所有已登记目标尝试一次（受并发与每轮上限约束）。"""
        if not self.enabled():
            return {"ok": False, "code": E.DISABLED, "targets": 0}
        ts = int(now if now is not None else self.clock.ts())
        self._maybe_prune(ts)
        targets = self.targets()
        if not targets:
            return {"ok": True, "code": E.OK, "targets": 0, "results": []}
        limit = max(1, self._int("max_sends_per_round", 4))
        batch = targets[:limit]
        sem = asyncio.Semaphore(max(1, self._int("batch_send_concurrency", 3)))
        results: list[dict[str, Any]] = []

        async def _one(t: dict[str, Any]) -> None:
            async with sem:
                try:
                    res = await self.try_once(
                        str(t.get("umo") or ""),
                        user_id=str(t.get("user_id") or ""),
                        role_id=str(t.get("role_id") or "default"),
                        is_group=bool(t.get("is_group")),
                        now=ts,
                    )
                except Exception as exc:
                    logger.debug("主动消息目标处理异常: %s", exc)
                    res = {"ok": False, "code": E.GENERATE_FAILED, "detail": str(exc)}
                res["umo"] = t.get("umo")
                results.append(res)

        await asyncio.gather(*[_one(t) for t in batch])
        return {"ok": True, "code": E.OK, "targets": len(targets), "results": results}

    def _maybe_prune(self, now: int) -> None:
        day = ""
        try:
            day = self.clock.day_key(now)
        except Exception:
            day = ""
        if day and day == self._last_prune_day:
            return
        self._last_prune_day = day
        try:
            self.group.prune(now)
        except Exception:
            pass
        # 清理过期 pending 标记
        try:
            targets = self._targets_meta()
            for umo in targets:
                pending = self._meta(f"proactive_pending:{umo}", None)
                if isinstance(pending, dict) and (now - int(pending.get("ts", 0) or 0)) > PENDING_TTL_SECONDS * 2:
                    self._set_meta(f"proactive_pending:{umo}", None)
        except Exception:
            pass

    # ------------------------------------------------------------------ 状态
    def _pending(self, umo: str) -> dict[str, Any] | None:
        p = self._meta(f"proactive_pending:{umo}", None)
        if not isinstance(p, dict):
            return None
        if (self.clock.ts() - int(p.get("ts", 0) or 0)) > PENDING_TTL_SECONDS:
            return None
        return p

    def _set_pending(self, umo: str, payload: dict[str, Any] | None) -> None:
        self._set_meta(f"proactive_pending:{umo}", payload)

    def status(self, umo: str) -> dict[str, Any]:
        st = self.urge.summary(umo)
        last = self._meta(f"last_proactive:{umo}", None)
        pending = self._pending(umo)
        return {
            "enabled": self.enabled(),
            "paused": self.paused(umo),
            "urge": st,
            "last_proactive": last,
            "pending": bool(pending),
            "mode": self._mode(),
            "targets": len(self.targets()),
        }

    def _mode(self) -> str:
        try:
            mode = str(self.config.get_str("generate_mode", "wake") or "wake")
        except Exception:
            mode = "wake"
        if mode not in ("wake", "direct", "simulated"):
            mode = "wake"
        return mode

    # ------------------------------------------------------------------ 生成
    async def _generate(
        self,
        prompt: str,
        umo: str,
        *,
        max_tokens: int = 0,
    ) -> tuple[str, str, str]:
        """调 provider 生成文本，返回 (ok_text, code, detail)。"""
        if self.provider is None:
            return "", E.NO_PROVIDER, "没有可用的模型"
        system_prompt = ""
        try:
            if self.persona is not None:
                system_prompt = self.persona.system_prompt()
        except Exception:
            system_prompt = ""
        try:
            res = await self.provider.chat(
                prompt,
                system_prompt=system_prompt,
                umo=umo,
                purpose="proactive",
                provider_name=str(self.config.get_str("proactive_llm_provider_id", "") or ""),
                max_tokens=max_tokens,
            )
        except Exception as exc:
            return "", E.GENERATE_FAILED, f"{type(exc).__name__}: {exc}"
        if not getattr(res, "ok", False):
            return "", str(getattr(res, "reason", E.GENERATE_FAILED) or E.GENERATE_FAILED), str(getattr(res, "detail", "") or "")
        return str(getattr(res, "text", "") or ""), E.OK, ""

    def _recent_texts(self, umo: str, limit: int = 6) -> list[str]:
        out: list[str] = []
        try:
            for row in self.db.recent_ledger(umo=umo, limit=limit * 2, states=("delivered", "unknown", "pending")):
                t = str(row["text"] or "").strip()
                if t:
                    out.append(t)
        except Exception:
            pass
        return out[:limit]

    def _state_lines(self, role_id: str, user_id: str, rel: Any, now: int, is_group: bool) -> list[str]:
        lines: list[str] = []
        try:
            if self.state is not None and rel is not None:
                desc = self.state.describe(rel, now)
                if desc:
                    lines.append(desc)
        except Exception:
            pass
        try:
            if self.mood is not None and rel is not None:
                md = self.mood.describe(rel)
                if md:
                    lines.append(md)
        except Exception:
            pass
        try:
            if self.schedule is not None and not is_group:
                sc = self.schedule.describe_current(role_id, now)
                if sc:
                    lines.append(sc)
        except Exception:
            pass
        return lines

    def _pick(self, candidates: list[Candidate], intent: str = "") -> Candidate | None:
        if not candidates:
            return None
        if intent:
            for c in candidates:
                if c.intent == intent or c.kind == intent:
                    return c
            return None
        return candidates[0]

    # ------------------------------------------------------------------ 单次尝试
    async def try_once(
        self,
        umo: str,
        *,
        user_id: str = "",
        role_id: str = "default",
        is_group: bool = False,
        now: int | None = None,
        force: bool = False,
        manual: bool = False,
        intent: str = "",
    ) -> dict[str, Any]:
        """对单个会话尝试一次主动消息。"""
        ts = int(now if now is not None else self.clock.ts())
        if not umo:
            return {"ok": False, "code": E.INVALID_CONFIG, "detail": "缺少 umo"}
        if is_group:
            if not self._flag("allow_group_chat", True):
                return {"ok": False, "code": E.DISABLED, "detail": "allow_group_chat=false"}
        elif not self._flag("proactive_enabled", True):
            return {"ok": False, "code": E.DISABLED, "detail": "proactive_enabled=false"}

        pending = self._pending(umo)
        if pending is not None:
            return {"ok": False, "code": E.ALREADY_PENDING, "detail": "已有待发送的主动消息"}

        rel = None
        if not is_group and self.state is not None:
            try:
                rel = self.state.get_or_create(role_id, user_id)
            except Exception:
                rel = None

        asleep = False
        if self.schedule is not None and not is_group:
            try:
                asleep = bool(self.schedule.is_sleeping(role_id, ts))
            except Exception:
                asleep = False

        gates = self.guards.check(
            umo,
            rel,
            ts,
            is_group=is_group,
            asleep=asleep,
            ignore_quiet=manual,
            kind="group" if is_group else "private",
        )
        if not gates.allowed:
            self.delivery.record_skipped(umo, code=gates.code, detail=gates.detail, gates=gates.checks, now=ts)
            return {"ok": False, "code": gates.code, "detail": gates.detail, "gates": gates.checks}

        # 冲动结算（私聊）
        if not is_group:
            affinity = float(getattr(rel, "affinity", 50.0) or 0.0) if rel is not None else 50.0
            mood_factor = 1.0
            try:
                if rel is not None:
                    mood_factor = max(0.5, min(1.8, 1.0 + float(rel.mood) / 100.0))
            except Exception:
                mood_factor = 1.0
            recent_talk = 0.0
            if rel is not None:
                last_talk = int(getattr(rel, "last_talk_at", 0) or 0)
                window = self._int("recent_talk_minutes", 0) * 60
                if window and last_talk and (ts - last_talk) < window:
                    recent_talk = float(ts - last_talk)
            quiet = False
            try:
                quiet = self.clock.is_quiet(self._int("quiet_start", 23), self._int("quiet_end", 7), ts)
            except Exception:
                quiet = False
            value = self.urge.settle(
                umo,
                ts,
                affinity=affinity,
                mood_factor=mood_factor,
                recent_talk_seconds=recent_talk,
                quiet=quiet,
            )
            if not force and value < FIRE_THRESHOLD:
                detail = f"冲动值 {value:.2f} < {FIRE_THRESHOLD:.2f}"
                self.delivery.record_skipped(umo, code=E.LOW_URGE, detail=detail, gates=gates.checks, now=ts)
                return {"ok": False, "code": E.LOW_URGE, "detail": detail, "gates": gates.checks}

        # 候选
        if is_group:
            candidates = self.candidates.group_candidates(umo, ts)
        else:
            candidates = self.candidates.private_candidates(umo, role_id, user_id, rel, ts)
        cand = self._pick(candidates, intent)
        if cand is None:
            self.delivery.record_skipped(umo, code=E.NO_CANDIDATE, detail="没有合适的由头", gates=gates.checks, now=ts)
            return {"ok": False, "code": E.NO_CANDIDATE, "detail": "没有合适的由头", "gates": gates.checks}

        activity = str((cand.payload or {}).get("activity") or "")
        period = str((cand.payload or {}).get("period") or "")
        if not activity and self.schedule is not None and not is_group:
            try:
                slot = self.schedule.current(role_id, ts)
                activity = str(getattr(slot, "activity", "") or "") if slot is not None else ""
            except Exception:
                activity = ""
        state_lines = self._state_lines(role_id, user_id, rel, ts, is_group)
        if is_group:
            recent_lines = self.group.recent_lines(umo)
        else:
            recent_lines = self.candidates.recent_context(role_id, user_id, ts)
        persona_name = ""
        try:
            if self.persona is not None:
                persona_name = self.persona.name()
        except Exception:
            persona_name = ""

        mode = self._mode()
        if mode == "wake" and self.context is not None or mode == "wake" and self.wake_fn is not None:
            return await self._try_wake(
                umo,
                cand,
                is_group=is_group,
                user_id=user_id,
                role_id=role_id,
                recent_lines=recent_lines,
                state_lines=state_lines,
                activity=activity,
                period=period,
                persona_name=persona_name,
                gates=gates.checks,
                now=ts,
            )

        # direct / simulated
        prompt = self.candidates.build_prompt(
            cand,
            is_group=is_group,
            recent_lines=recent_lines,
            state_lines=state_lines,
            activity=activity,
            period=period,
            persona_name=persona_name,
        )
        recent_texts = self._recent_texts(umo)
        text, code, detail = await self._generate(prompt, umo)
        if code != E.OK:
            self.delivery.record_failure(
                umo, user_id=user_id, role_id=role_id, kind=cand.kind, intent=cand.intent,
                code=code, detail=detail, gates=gates.checks, now=ts,
            )
            return {"ok": False, "code": code, "detail": detail, "kind": cand.kind, "intent": cand.intent}

        vr = verify_text(text, self.config, recent_texts=recent_texts, intent=cand.intent)
        attempts = max(0, self._int("remedy_retry_attempts", 2)) if self._flag("remedy_retry_enabled", True) else 0
        attempt = 0
        while not vr.ok and attempt < attempts:
            attempt += 1
            remedy_prompt = (
                prompt
                + f"\n\n上一次的输出不合格（{vr.code}: {vr.detail}），请换一种说法，直接输出要发的那条消息。"
            )
            text2, code2, detail2 = await self._generate(remedy_prompt, umo)
            if code2 != E.OK:
                break
            vr = verify_text(text2, self.config, recent_texts=recent_texts, intent=cand.intent)
        if not vr.ok:
            self.delivery.record_failure(
                umo, user_id=user_id, role_id=role_id, kind=cand.kind, intent=cand.intent,
                code=vr.code, detail=vr.detail, gates=gates.checks, now=ts,
            )
            return {"ok": False, "code": vr.code, "detail": vr.detail, "kind": cand.kind, "intent": cand.intent}

        text = vr.text
        if mode == "simulated" or self._flag("simulated_message_enabled", False):
            ledger_id = self.delivery._ledger_add(
                umo, user_id=user_id, kind=cand.kind, intent=cand.intent, text=text,
                state="delivered", idempotency_key=f"{umo}:{cand.kind}:{ts}", meta={"simulated": True}, now=ts,
            )
            self.delivery.record_sent(
                umo, user_id=user_id, role_id=role_id, kind=cand.kind, intent=cand.intent, text=text,
                ledger_id=ledger_id, via="simulated", gates=gates.checks, now=ts,
            )
            self._after_sent_common(umo, role_id, user_id, cand, text, is_group, ts)
            return {"ok": True, "code": E.OK, "detail": "模拟发送（未真正发出）", "kind": cand.kind, "intent": cand.intent, "text": text, "via": "simulated"}

        ledger_id = self.delivery._ledger_add(
            umo, user_id=user_id, kind=cand.kind, intent=cand.intent, text=text,
            state="pending", idempotency_key=f"{umo}:{cand.kind}:{ts}", meta={"gates": gates.checks}, now=ts,
        )
        burst = await self.delivery.send_burst(umo, text)
        if not burst.ok:
            self.delivery.record_failure(
                umo, user_id=user_id, role_id=role_id, kind=cand.kind, intent=cand.intent,
                code=E.SEND_FAILED, detail=burst.detail, ledger_id=ledger_id, gates=gates.checks, now=ts,
            )
            return {"ok": False, "code": E.SEND_FAILED, "detail": burst.detail, "kind": cand.kind, "intent": cand.intent}

        self.delivery.record_sent(
            umo, user_id=user_id, role_id=role_id, kind=cand.kind, intent=cand.intent, text=text,
            ledger_id=ledger_id, via="direct", parts=len(burst.parts), gates=gates.checks, now=ts,
        )
        await self.delivery.write_history(umo, text)
        await self.delivery.capture_memory(role_id, umo, text, is_group=is_group, now=ts)
        self._after_sent_common(umo, role_id, user_id, cand, text, is_group, ts)
        return {
            "ok": True,
            "code": E.OK,
            "detail": "已发送",
            "kind": cand.kind,
            "intent": cand.intent,
            "text": text,
            "via": "direct",
            "parts": len(burst.parts),
        }

    def _after_sent_common(
        self,
        umo: str,
        role_id: str,
        user_id: str,
        cand: Candidate,
        text: str,
        is_group: bool,
        now: int,
    ) -> None:
        """发送后的公共记账：扣减冲动、群状态、问候/话题时间。"""
        if not is_group:
            try:
                self.urge.consume(umo, now)
            except Exception:
                pass
            if cand.kind == "greeting":
                self._set_meta(f"greeting_last:{umo}", now)
        else:
            self.group.on_bot_message(umo, now, proactive=True)
            if cand.kind == "group_topic":
                self.group.mark_topic(umo, now)
            elif cand.kind == "group_icebreak":
                self.group.mark_icebreak(umo, now)

    # ------------------------------------------------------------------ wake 模式
    async def _wake(self, umo: str, cue: str) -> tuple[bool, str]:
        if self.wake_fn is not None:
            try:
                ok = await self.wake_fn(umo, cue)
                return bool(ok), "" if ok else "wake_fn 返回 False"
            except Exception as exc:
                return False, f"{type(exc).__name__}: {exc}"
        if self.context is None:
            return False, "没有可用的上下文"
        try:
            from astrbot.core.agent_wakeup import wake_main_agent  # type: ignore

            await wake_main_agent(
                self.context,
                umo=umo,
                user_prompt=cue,
                source="plugin",
                source_id=PLUGIN_ID,
            )
            return True, ""
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    async def _try_wake(
        self,
        umo: str,
        cand: Candidate,
        *,
        is_group: bool,
        user_id: str,
        role_id: str,
        recent_lines: list[str],
        state_lines: list[str],
        activity: str,
        period: str,
        persona_name: str,
        gates: list[dict[str, Any]],
        now: int,
    ) -> dict[str, Any]:
        cue = self.candidates.build_cue(
            cand,
            is_group=is_group,
            recent_lines=recent_lines,
            state_lines=state_lines,
            activity=activity,
            period=period,
            persona_name=persona_name,
        )
        ledger_id = self.delivery._ledger_add(
            umo,
            user_id=user_id,
            kind=cand.kind,
            intent=cand.intent,
            text="",
            state="pending",
            idempotency_key=f"{umo}:{cand.kind}:{now}",
            meta={"via": "wake", "gates": gates},
            now=now,
        )
        pending = {
            "ts": now,
            "ledger_id": ledger_id,
            "cue": cue,
            "kind": cand.kind,
            "intent": cand.intent,
            "user_id": user_id,
            "role_id": role_id,
            "is_group": is_group,
            "gates": gates,
        }
        self._set_pending(umo, pending)
        ok, detail = await self._wake(umo, cue)
        if not ok:
            self._set_pending(umo, None)
            self.delivery.record_failure(
                umo, user_id=user_id, role_id=role_id, kind=cand.kind, intent=cand.intent,
                code=E.WAKE_FAILED, detail=detail, ledger_id=ledger_id, gates=gates, now=now,
            )
            return {"ok": False, "code": E.WAKE_FAILED, "detail": detail, "kind": cand.kind, "intent": cand.intent}
        return {
            "ok": True,
            "code": E.OK,
            "detail": "已唤醒主代理（等待响应）",
            "kind": cand.kind,
            "intent": cand.intent,
            "via": "wake",
        }

    def is_wake_event(self, event: Any) -> bool:
        """判断事件是否由本插件 wake_main_agent 触发。"""
        if event is None:
            return False
        try:
            if str(getattr(event, "event_kind", "") or "") != "agent_wakeup":
                return False
            src = str(getattr(event, "source", "") or "")
            sid = str(getattr(event, "source_id", "") or "")
            return src == "plugin" and sid in (PLUGIN_ID, "humanoid_companion")
        except Exception:
            return False

    async def on_wake_request(self, event: Any, req: Any) -> dict[str, Any]:
        """wake 事件的 on_llm_request：注入主动任务块、按 wake_history_mode 改写 prompt。"""
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        pending = self._pending(umo) or {}
        cue = str(pending.get("cue") or "")
        if not cue:
            try:
                cue = str(event.get_message_str() or "")
            except Exception:
                cue = ""
        is_group = bool(pending.get("is_group"))
        role_id = str(pending.get("role_id") or "default")
        user_id = str(pending.get("user_id") or "")
        now = int(pending.get("ts") or self.clock.ts())
        cand = Candidate(
            kind=str(pending.get("kind") or "warm_small"),
            intent=str(pending.get("intent") or "warm_small"),
            reason="",
        )
        state_lines = self._state_lines(role_id, user_id, None, now, is_group)
        block_lines = [cue]
        if state_lines:
            block_lines.append("你此刻的状态：" + "；".join(s for s in state_lines if s))
        block_lines.append("只输出你要发的那条消息本身，不要解释、不要加引号、不要写“主动消息”。")
        block = "\n".join(block_lines)

        # 按 wake_history_mode 改写 prompt
        mode = "strip"
        try:
            mode = str(self.config.get_str("wake_history_mode", "strip") or "strip")
        except Exception:
            mode = "strip"
        try:
            if mode == "inworld":
                req.prompt = "（你突然想主动找对方说句话）" if not is_group else "（你想在群里说句话）"
        except Exception:
            pass

        try:
            req.extra_user_content_parts.append(make_temp_part(block))
        except Exception:
            pass

        try:
            event.set_extra("_hc_proactive", True)
            event.set_extra("_hc_proactive_pending", pending)
        except Exception:
            pass
        # 把主动任务块并入 last_injection（保留 builder 记录的状态块）
        try:
            last = self._meta(f"last_injection:{umo}", None)
            if not isinstance(last, dict):
                last = {"ts": now, "tokens": 0, "blocks": [], "dropped": [], "stable_chars": 0}
            blocks = list(last.get("blocks") or [])
            blocks.append(
                {"name": "proactive", "tokens": estimate_tokens(block), "chars": len(block)}
            )
            last["ts"] = now
            last["blocks"] = blocks
            last["tokens"] = int(last.get("tokens", 0) or 0) + estimate_tokens(block)
            last["mode"] = "proactive_wake"
            self._set_meta(f"last_injection:{umo}", last)
        except Exception:
            pass
        return {"cue": cue, "block": block, "mode": mode, "pending": pending}

    async def on_wake_response(self, event: Any, resp: Any) -> dict[str, Any]:
        """wake 事件的 on_llm_response：校验、补救改写、记账、记忆。"""
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        pending = None
        try:
            pending = event.get_extra("_hc_proactive_pending")
        except Exception:
            pending = None
        if not isinstance(pending, dict):
            pending = self._pending(umo) or {}
        now = int(pending.get("ts") or self.clock.ts())
        role_id = str(pending.get("role_id") or "default")
        user_id = str(pending.get("user_id") or "")
        is_group = bool(pending.get("is_group"))
        kind = str(pending.get("kind") or "warm_small")
        intent = str(pending.get("intent") or "warm_small")
        ledger_id = int(pending.get("ledger_id") or 0)
        gates = pending.get("gates") if isinstance(pending.get("gates"), list) else []

        raw = _resp_text(resp)
        recent_texts = self._recent_texts(umo)
        vr = verify_text(raw, self.config, recent_texts=recent_texts, intent=intent)
        attempts = max(0, self._int("remedy_retry_attempts", 2)) if self._flag("remedy_retry_enabled", True) else 0
        attempt = 0
        while not vr.ok and attempt < attempts:
            attempt += 1
            remedy_prompt = (
                "【主动消息补救】你现在要主动给对方发一条消息。"
                f"\n上一次的输出不合格（{vr.code}: {vr.detail}）。"
                "\n请重新写一条自然、口语化的消息，只输出消息本身，不要解释、不要加引号、不要提“主动消息”。"
            )
            text2, code2, detail2 = await self._generate(remedy_prompt, umo)
            if code2 != E.OK:
                break
            vr2 = verify_text(text2, self.config, recent_texts=recent_texts, intent=intent)
            if vr2.ok:
                vr = vr2
                break
            vr = vr2
        if not vr.ok:
            self.delivery.record_failure(
                umo, user_id=user_id, role_id=role_id, kind=kind, intent=intent,
                code=vr.code, detail=vr.detail, ledger_id=ledger_id, gates=gates, now=now,
            )
            self._set_pending(umo, None)
            try:
                event.set_extra("_hc_proactive_result", {"ok": False, "code": vr.code, "detail": vr.detail})
            except Exception:
                pass
            return {"ok": False, "code": vr.code, "detail": vr.detail}

        text = vr.text
        if raw.strip() != text:
            _set_resp_text(resp, text)
        self.delivery.record_sent(
            umo, user_id=user_id, role_id=role_id, kind=kind, intent=intent, text=text,
            ledger_id=ledger_id, via="wake", gates=gates, now=now,
        )
        self._after_sent_common(umo, role_id, user_id, Candidate(kind, intent), text, is_group, now)
        await self.delivery.capture_memory(role_id, umo, text, is_group=is_group, now=now)
        try:
            event.set_extra("_hc_proactive_result", {"ok": True, "code": E.OK, "text": text, "kind": kind, "intent": intent})
            event.set_extra("_hc_proactive_pending", pending)
            event.set_extra("_hc_mem_bot_captured", True)
        except Exception:
            pass
        return {"ok": True, "code": E.OK, "text": text, "kind": kind, "intent": intent}

    async def after_wake_sent(self, event: Any) -> None:
        """wake 事件发送完成后的收尾：清理历史、群状态、记忆 after_turn。"""
        try:
            if event.get_extra("_hc_proactive_done"):
                return
        except Exception:
            pass
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        pending = None
        try:
            pending = event.get_extra("_hc_proactive_pending")
        except Exception:
            pending = None
        if not isinstance(pending, dict):
            pending = self._pending(umo) or {}
        result = None
        try:
            result = event.get_extra("_hc_proactive_result")
        except Exception:
            result = None
        bot_text = ""
        if isinstance(result, dict):
            bot_text = str(result.get("text") or "")
        if not bot_text:
            try:
                bot_text = str(event.get_result().get_plain_text() or "")
            except Exception:
                bot_text = ""
        mode = "strip"
        try:
            mode = str(self.config.get_str("wake_history_mode", "strip") or "strip")
        except Exception:
            mode = "strip"
        if bot_text:
            await self.delivery.cleanup_wake_history(
                umo, cue=str(pending.get("cue") or ""), bot_text=bot_text, mode=mode
            )
            if self.memory is not None:
                try:
                    await self.memory.after_turn(
                        str(pending.get("role_id") or "default"), umo, is_group=bool(pending.get("is_group"))
                    )
                except Exception:
                    pass
        self._set_pending(umo, None)
        try:
            event.set_extra("_hc_proactive_done", True)
        except Exception:
            pass

    # ------------------------------------------------------------------ 普通轮提示
    def hint_block(self, umo: str, role_id: str, user_id: str, is_group: bool, now: int) -> str:
        """普通对话轮里给角色一点“主动念头”的提示（可关）。"""
        if is_group or not self._flag("opportunity_evidence_enabled", True):
            return ""
        if not self._flag("proactive_enabled", True):
            return ""
        try:
            value = self.urge.load(umo).value
        except Exception:
            value = 0.0
        if value < FIRE_THRESHOLD * 0.6:
            return ""
        return (
            f"【此刻的念头】你有点想主动找对方说话（想说话的冲动 {value:.1f}/{FIRE_THRESHOLD:.1f}）。"
            "这只是你心里的念头，不用现在说出来。"
        )

    # ------------------------------------------------------------------ 诊断
    def explain(self, umo: str) -> str:
        st = self.status(umo)
        lines = ["【主动消息状态】"]
        lines.append(f"开关：{'开' if st['enabled'] else '关'}；暂停：{'是' if st['paused'] else '否'}；模式：{st['mode']}")
        urge = st["urge"]
        lines.append(f"冲动：{urge['value']} / {urge['threshold']}（今日已发 {urge['fires_today']} 次）")
        lines.append(f"已登记目标：{st['targets']} 个；待响应：{'是' if st['pending'] else '否'}")
        last = st.get("last_proactive")
        if isinstance(last, dict):
            lines.append(
                f"上次尝试：{last.get('ts')} {last.get('code')} {last.get('detail') or ''} "
                f"（{last.get('kind') or '-'} / {last.get('via') or '-'}）"
            )
            checks = last.get("gates") or []
            if checks:
                bad = [c for c in checks if not c.get("ok")]
                if bad:
                    lines.append("未通过的闸门：" + "；".join(f"{c['name']}={c['code']}" for c in bad))
        else:
            lines.append("上次尝试：暂无记录")
        return "\n".join(lines)
