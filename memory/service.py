"""记忆子系统门面：捕获、注入、总结、维护、命令辅助。

对应 docs/M2_MEMORY.md §2–§3。main.py 只依赖本类，内部组件可单独测试。
"""

from __future__ import annotations

import json
from typing import Any

from ..core.textutil import truncate
from .audience import (
    RecallContext,
    cfg_flag,
    cfg_int,
    cfg_str,
    parse_umo,
)
from .core_memory import CoreMemoryManager
from .guards import (
    cross_window_context,
    group_capture_allowed,
    low_info_decision,
    recent_facts,
    topic_shift_decision,
)
from .history_import import HistoryImporter
from .inject import MemoryInjection, MemoryInjector
from .knowledge import KnowledgeGraph
from .maintenance import Maintenance
from .persona_memory import PersonaMemory
from .retrieval import Retriever
from .store import MemoryStore
from .summarizer import Summarizer, SummaryOutcome
from .tools import MemoryTools
from .writer import MemoryWriter


class MemoryService:
    def __init__(
        self,
        config: Any,
        db: Any,
        clock: Any,
        provider: Any = None,
        context: Any = None,
        data_dir: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.provider = provider
        self.context = context
        self.data_dir = data_dir
        self.store = MemoryStore(db, config, clock)
        self.writer = MemoryWriter(config, db, clock, self.store)
        self.retriever = Retriever(config, db, clock, self.store, context=context)
        self.core = CoreMemoryManager(config, db, clock, self.store, provider)
        self.persona_memory = PersonaMemory(config, db, clock, self.store, provider)
        self.kg = KnowledgeGraph(config, db, clock, self.store)
        self.injector = MemoryInjector(
            config, db, clock, self.store, self.retriever, self.core, self.persona_memory, self.kg
        )
        self.summarizer = Summarizer(config, db, clock, provider, self.store)
        self.maintenance = Maintenance(config, db, clock, self.store, data_dir)
        self.history = HistoryImporter(config, db, clock, self.store, context)
        self.tools = MemoryTools(
            config,
            db,
            clock,
            self.store,
            self.writer,
            self.retriever,
            self.injector,
            self.core,
            self.persona_memory,
        )
        self._summarizing: set[str] = set()

    # ------------------------------------------------------------------ 开关
    def enabled(self) -> bool:
        return bool(cfg_flag(self.config, "memory_enabled", True))

    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 捕获
    async def capture_user(
        self,
        role_id: str,
        umo: str,
        user_id: str,
        text: str,
        *,
        is_group: bool = False,
        sender_name: str = "",
        msg_id: str = "",
        at_bot: bool = False,
        is_reply: bool = False,
        flags: dict[str, Any] | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """捕获用户消息为事件（经守卫），返回 {captured, reason, event_id}。"""
        if not self.enabled() or not self._flag("capture_user_messages", True):
            return {"captured": False, "reason": "DISABLED"}
        text = str(text or "").strip()
        if not text:
            return {"captured": False, "reason": "EMPTY"}
        if len(text) < max(0, self._int("capture_min_chars", 2)):
            return {"captured": False, "reason": "TOO_SHORT"}
        t = int(now if now is not None else self.now())
        if msg_id and self.store.event_exists(role_id, umo, msg_id):
            return {"captured": False, "reason": "DUPLICATE"}
        if is_group:
            if not self._flag("capture_group_enabled", True):
                return {"captured": False, "reason": "GROUP_DISABLED"}
            allowed, why = group_capture_allowed(
                self.store,
                role_id,
                umo,
                text,
                self.config,
                t,
                is_bot=False,
                flags={**(flags or {}), "at_bot": at_bot, "is_reply": is_reply},
            )
            if not allowed:
                return {"captured": False, "reason": f"GROUP_{why.upper()}"}
        else:
            if not self._flag("capture_private_enabled", True):
                return {"captured": False, "reason": "PRIVATE_DISABLED"}

        meta: dict[str, Any] = {"at_bot": bool(at_bot), "is_reply": bool(is_reply)}
        low = low_info_decision(self.store, role_id, umo, text, self.config, t)
        if low.get("low_info"):
            meta["low_info"] = True
        if low.get("suppress"):
            meta["suppress"] = True
        elif self._flag("topic_shift_guard_enabled", True):
            shift = topic_shift_decision(self.store, role_id, umo, text, self.config, t)
            if shift.get("topic_shift"):
                meta["topic_shift"] = True
                if self._flag("suppress_memory_on_topic_shift", False):
                    meta["suppress"] = True
        if self._flag("cross_window_recent_continuity_enabled", True):
            try:
                ctx = cross_window_context(
                    self.store, role_id, umo, self.config, t, channel="group" if is_group else "private"
                )
                if ctx:
                    meta["cross_ctx"] = len(ctx)
            except Exception:
                pass
        event_id = self.store.insert_event(
            role_id,
            umo,
            sender_id=user_id,
            text=text,
            is_bot=False,
            channel="group" if is_group else "private",
            peer_id=parse_umo(umo)[2],
            msg_id=msg_id,
            sender_name=sender_name,
            ts=t,
            kind="user_message",
            meta=meta,
        )
        # 群成员记录（群常客）
        if is_group:
            try:
                self.store.add_group_member(role_id, parse_umo(umo)[2], user_id, sender_name, t)
            except Exception:
                pass
        return {"captured": True, "reason": "OK", "event_id": event_id, "suppressed": bool(meta.get("suppress"))}

    async def capture_bot(
        self,
        role_id: str,
        umo: str,
        text: str,
        *,
        is_group: bool = False,
        now: int | None = None,
    ) -> dict[str, Any]:
        if not self.enabled() or not self._flag("capture_bot_responses", True):
            return {"captured": False, "reason": "DISABLED"}
        text = str(text or "").strip()
        if not text:
            return {"captured": False, "reason": "EMPTY"}
        t = int(now if now is not None else self.now())
        event_id = self.store.insert_event(
            role_id,
            umo,
            sender_id="bot",
            text=text,
            is_bot=True,
            channel="group" if is_group else "private",
            peer_id=parse_umo(umo)[2],
            ts=t,
            kind="bot_message",
            meta={},
        )
        return {"captured": True, "reason": "OK", "event_id": event_id}

    # ------------------------------------------------------------------ 注入
    async def build_injection(
        self,
        role_id: str,
        umo: str,
        user_id: str,
        user_text: str,
        *,
        is_group: bool = False,
        at_bot: bool = False,
        is_reply: bool = False,
        mentioned_ids: list[str] | None = None,
        bot_names: list[str] | None = None,
        now: int | None = None,
    ) -> MemoryInjection:
        if not self.enabled():
            return MemoryInjection()
        t = int(now if now is not None else self.now())
        try:
            ctx = self.injector.make_context(
                role_id,
                umo,
                user_id,
                user_text,
                is_group=is_group,
                now=t,
                at_bot=at_bot,
                is_reply=is_reply,
                mentioned_ids=mentioned_ids,
                bot_names=bot_names,
            )
            return await self.injector.build(ctx, user_text, now=t)
        except Exception:
            return MemoryInjection()

    # ------------------------------------------------------------------ 总结
    def should_summarize(self, role_id: str, umo: str) -> tuple[bool, str]:
        return self.summarizer.should_summarize(role_id, umo)

    async def summarize(
        self,
        role_id: str,
        umo: str,
        *,
        force: bool = False,
        only_unsummarized: bool = True,
        drain_imported: bool = False,
    ) -> SummaryOutcome:
        if not self.enabled():
            return SummaryOutcome(reason="DISABLED")
        if not force and umo in self._summarizing:
            return SummaryOutcome(reason="BUSY")
        max_conc = max(1, self._int("summary_max_concurrent_calls", 1))
        if len(self._summarizing) >= max_conc:
            return SummaryOutcome(reason="BUSY")
        self._summarizing.add(umo)
        try:
            return await self.summarizer.summarize(
                role_id, umo, force=force, only_unsummarized=only_unsummarized, drain_imported=drain_imported
            )
        except Exception as exc:
            return SummaryOutcome(reason="ERROR", raw_text=f"{type(exc).__name__}: {exc}")
        finally:
            self._summarizing.discard(umo)

    async def maybe_summarize(self, role_id: str, umo: str) -> SummaryOutcome:
        ok, why = self.should_summarize(role_id, umo)
        if not ok:
            return SummaryOutcome(reason=why)
        return await self.summarize(role_id, umo)

    # ------------------------------------------------------------------ 回合后维护
    async def after_turn(self, role_id: str, umo: str, *, is_group: bool = False, now: int | None = None) -> dict[str, Any]:
        """一轮对话后的后台维护：总结、核心记忆蒸馏、人物卡吸收、画像、周期任务。"""
        out: dict[str, Any] = {}
        if not self.enabled():
            return out
        t = int(now if now is not None else self.now())
        summarized_ok = False
        try:
            summary = await self.maybe_summarize(role_id, umo)
            out["summary"] = summary.reason or ("OK" if summary.ok else "FAILED")
            summarized_ok = bool(summary.ok)
        except Exception:
            out["summary"] = "ERROR"
        # 自动 drain：顺手把其它会话积压的未总结事件也处理掉（本会话已尝试过，排除）
        if self._flag("summary_auto_drain_enabled", True):
            try:
                out["drain"] = await self.drain(
                    role_id,
                    limit_sessions=max(1, self._int("summary_auto_drain_limit_sessions", 2)),
                    now=t,
                    exclude_umo=umo if summarized_ok else "",
                )
            except Exception:
                out["drain"] = {}
        try:
            out["distill"] = self.core.auto_distill(role_id, now=t)
        except Exception:
            out["distill"] = 0
        try:
            peer = parse_umo(umo)[2]
            if not is_group:
                out["absorb"] = self.persona_memory.absorb(role_id, peer, now=t)
                if self.persona_memory.should_update_portrait(role_id, peer, now=t):
                    out["portrait"] = await self.persona_memory.update_portrait(role_id, peer, umo=umo, now=t)
        except Exception:
            pass
        try:
            if self.kg.enabled():
                out["kg"] = self.kg.extract_from_assertions(role_id, now=t)
        except Exception:
            out["kg"] = 0
        try:
            out["maintenance"] = self.maintenance.run_periodic(role_id, now=t)
        except Exception:
            out["maintenance"] = {}
        return out

    # ------------------------------------------------------------------ 命令辅助
    def stats(self, role_id: str = "") -> dict[str, Any]:
        data = self.store.stats()
        try:
            data.update(self.kg.counts(role_id))
        except Exception:
            pass
        data["db"] = self.db.stats() if hasattr(self.db, "stats") else {}
        data["flags"] = {
            "memory_enabled": self.enabled(),
            "cross_group": self._flag("memory_cross_group_enabled", True),
            "cross_private_group": self._flag("memory_cross_private_group_enabled", True),
            "disclosure": self._flag("private_disclosure_enabled", True),
            "cross_platform": self._flag("memory_cross_platform_enabled", False),
            "acl_rules": self._flag("enable_acl_rules", True),
            "archived_recall": True,
        }
        return data

    def recent(self, role_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.store.list_memories(role_id, limit=limit)
        return [
            {
                "id": m.id,
                "content": m.content,
                "kind": m.kind,
                "audience": m.audience,
                "sensitivity": m.sensitivity,
                "importance": m.importance,
                "occurred_at": m.occurred_at,
                "recall_count": m.recall_count,
            }
            for m in rows
        ]

    async def search(self, role_id: str, query: str, *, umo: str = "", user_id: str = "") -> dict[str, Any]:
        is_group = "GroupMessage" in str(umo)
        platform, _mt, sid = parse_umo(umo)
        ctx = RecallContext(
            role_id=role_id,
            platform=platform,
            umo=umo,
            channel="group" if is_group else "private",
            peer_id=sid,
            group_id=sid if is_group else "",
            present_user_ids={str(user_id)} if user_id else set(),
            now=self.now(),
        )
        result = await self.retriever.recall(role_id, query, ctx, record=False)
        return result.to_dict()

    def explain(self, role_id: str, memory_id: int, *, umo: str = "", user_id: str = "") -> dict[str, Any]:
        from .audience import decide_visibility

        mem = self.store.get_memory(int(memory_id))
        if mem is None:
            return {"ok": False, "reason": "NOT_FOUND"}
        is_group = "GroupMessage" in str(umo)
        platform, _mt, sid = parse_umo(umo)
        ctx = RecallContext(
            role_id=role_id,
            platform=platform,
            umo=umo,
            channel="group" if is_group else "private",
            peer_id=sid,
            group_id=sid if is_group else "",
            present_user_ids={str(user_id)} if user_id else set(),
            now=self.now(),
        )
        members = self.store.group_member_ids(role_id, sid) if is_group else set()
        allowed, reason = decide_visibility(
            mem, ctx, self.config, members, allow_archived=mem.status == "archived"
        )
        acl_denied = False
        if allowed and self._flag("enable_acl_rules", True):
            from .audience import acl_rule_decision

            try:
                rules = self.store.list_acl_rules(role_id)
            except Exception:
                rules = []
            if rules:
                acl_ok, acl_why = acl_rule_decision(mem, ctx, rules)
                if not acl_ok:
                    allowed, reason, acl_denied = False, acl_why, True
        return {
            "ok": True,
            "id": mem.id,
            "content": mem.content,
            "audience": mem.audience,
            "sensitivity": mem.sensitivity,
            "cross_scene_safe": mem.cross_scene_safe,
            "origin_channel": mem.origin_channel,
            "origin_peer_id": mem.origin_peer_id,
            "allowed": allowed,
            "reason": reason,
            "status": mem.status,
            "archived": mem.status == "archived",
            "archived_at": mem.archived_at,
            "acl_denied": acl_denied,
            "sessions": mem.sessions,
            "merged_count": mem.merged_count,
        }

    def forget(self, role_id: str, memory_id: int) -> bool:
        mem = self.store.get_memory(int(memory_id))
        if mem is None or str(mem.role_id) != str(role_id):
            return False
        try:
            mem.status = "deleted"
            self.store.save_memory(mem)
            try:
                self.db.add_audit("memory", "forget", f"role={role_id} id={mem.id}")
            except Exception:
                pass
            return True
        except Exception:
            return False

    def restore(self, role_id: str, memory_id: int, *, now: int | None = None) -> dict[str, Any]:
        """恢复归档/已删除的记忆；返回 {ok, id, status, reason}。"""
        try:
            mid = int(memory_id)
        except Exception:
            return {"ok": False, "reason": "BAD_ID"}
        mem = self.store.get_memory(mid)
        if mem is None:
            return {"ok": False, "id": mid, "reason": "NOT_FOUND"}
        if str(mem.role_id) != str(role_id):
            return {"ok": False, "id": mid, "reason": "ROLE_MISMATCH"}
        prev = str(mem.status or "active")
        if prev == "active":
            return {"ok": True, "id": mid, "status": "active", "reason": "ALREADY_ACTIVE"}
        restored = self.store.restore_memory(mid, role_id=role_id, status="active", ts=now)
        if restored is None:
            return {"ok": False, "id": mid, "reason": "RESTORE_FAILED"}
        try:
            self.db.add_audit("memory", "restore", f"role={role_id} id={mid} from={prev}")
        except Exception:
            pass
        return {"ok": True, "id": mid, "status": restored.status, "reason": "OK", "previous": prev}

    def archived(self, role_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        try:
            rows = self.store.list_archived(role_id, limit=max(1, int(limit)))
        except Exception:
            rows = []
        return [
            {
                "id": m.id,
                "content": m.content,
                "summary": m.summary,
                "importance": m.importance,
                "audience": m.audience,
                "archived_at": m.archived_at,
            }
            for m in rows
        ]

    def audit(self, *, limit: int = 20) -> list[dict[str, Any]]:
        try:
            rows = self.db.recent_audit(int(limit))
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                d = dict(r)
            except Exception:
                d = {"ts": getattr(r, "ts", 0), "actor": getattr(r, "actor", ""), "action": getattr(r, "action", ""), "detail": getattr(r, "detail", "")}
            out.append({"ts": int(d.get("ts", 0) or 0), "actor": str(d.get("actor", "")), "action": str(d.get("action", "")), "detail": str(d.get("detail", ""))})
        return out

    def verify_backup(self, path: str = "") -> dict[str, Any]:
        return self.maintenance.verify_backup(path)

    def restore_backup(self, path: str = "", *, now: int | None = None) -> dict[str, Any]:
        return self.maintenance.restore_backup(path, now=now)

    def list_backups(self) -> list[str]:
        return self.maintenance.list_backups()

    async def drain(
        self, role_id: str, *, limit_sessions: int = 5, now: int | None = None, exclude_umo: str = ""
    ) -> dict[str, Any]:
        """把积压未总结的会话跑一遍总结（drain）。"""
        out: dict[str, Any] = {"ok": True, "sessions": 0, "summarized": 0, "skipped": 0}
        if not self.enabled() or not self._flag("summary_auto_drain_enabled", True):
            return out
        try:
            rows = self.db._query(
                """SELECT role_id, scope, COUNT(*) AS c FROM events
                   WHERE summarized_at=0 GROUP BY role_id, scope ORDER BY c DESC LIMIT ?""",
                (max(1, int(limit_sessions)),),
            )
        except Exception:
            return out
        for r in rows:
            if str(r["role_id"]) != role_id and role_id:
                continue
            umo = str(r["scope"] or "")
            if not umo:
                continue
            if exclude_umo and umo == exclude_umo:
                continue
            out["sessions"] += 1
            res = await self.summarize(role_id, umo, force=False)
            if res.ok:
                out["summarized"] += 1
            else:
                out["skipped"] += 1
        return out

    def summary_text(self) -> str:
        s = self.store.stats()
        lines = [
            "【记忆统计】",
            f"记忆：{s['memories_active']} 条活跃 / 共 {s['memories']} 条",
            f"事件：{s['events']} 条（未总结 {s['events_unsummarized']}）",
            f"摘要：{s['summaries']} 条；断言：{s['assertions']} 条",
            f"未完成：{s['open_loops']} 条；核心记忆：{s['core_blocks']} 块",
            f"人物卡：{s['persona_cards']} 张；画像：{s['portrait']} 条",
            f"跨群记忆：{'开' if self._flag('memory_cross_group_enabled', True) else '关'}；"
            f"群私互通：{'开' if self._flag('memory_cross_private_group_enabled', True) else '关'}；"
            f"显式披露：{'开' if self._flag('private_disclosure_enabled', True) else '关'}",
        ]
        return "\n".join(lines)
