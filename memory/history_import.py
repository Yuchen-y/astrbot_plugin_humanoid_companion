"""历史对话导入：把 AstrBot 里已有的会话历史灌进记忆事件表。

对应 docs/M2_MEMORY.md §3.10。默认只导入私聊（`history_import_private_only`），
导入的事件标记 `imported=1`，不参与实时捕获守卫，但会进入总结队列。
"""

from __future__ import annotations

import json
from typing import Any

from .audience import cfg_flag, cfg_int, parse_umo
from .store import MemoryStore


class HistoryImporter:
    def __init__(self, config: Any, db: Any, clock: Any, store: MemoryStore, context: Any = None) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.context = context

    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    def available(self) -> bool:
        return self._flag("history_import_enabled", True) and self.context is not None

    async def _list_conversations(self) -> list[Any]:
        convs = getattr(self.context, "conversations", None) if self.context is not None else None
        if convs is None:
            return []
        getter = getattr(convs, "get_conversations", None)
        if getter is None:
            return []
        try:
            result = getter(None)
            if hasattr(result, "__await__"):
                result = await result
            return list(result or [])
        except Exception:
            return []

    async def _history_of(self, umo: str) -> list[dict[str, Any]]:
        convs = getattr(self.context, "conversations", None) if self.context is not None else None
        if convs is None:
            return []
        try:
            cid = await convs.get_curr_conversation_id(umo)
        except Exception:
            cid = None
        if not cid:
            return []
        try:
            conv = await convs.get_conversation(umo, cid)
        except Exception:
            conv = None
        if conv is None:
            return []
        raw = getattr(conv, "history", "") or ""
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
        try:
            data = json.loads(raw)
        except Exception:
            return []
        return [x for x in data if isinstance(x, dict)]

    async def run(
        self,
        role_id: str = "default",
        *,
        dry_run: bool = False,
        umo: str = "",
        limit_sessions: int | None = None,
        max_events_per_session: int = 200,
    ) -> dict[str, Any]:
        """导入历史。`umo` 非空时只导入该会话。"""
        if not self.available():
            return {"ok": False, "reason": "DISABLED", "sessions": 0, "events": 0, "skipped": 0}
        private_only = self._flag("history_import_private_only", True)
        max_sessions = int(limit_sessions if limit_sessions is not None else self._int("history_import_max_sessions", 10))
        sessions = 0
        events = 0
        skipped = 0
        imported_umos: list[str] = []
        convs = await self._list_conversations()
        target_umos: list[str] = []
        if umo:
            target_umos = [umo]
        else:
            for c in convs:
                u = str(getattr(c, "user_id", "") or getattr(c, "unified_msg_origin", "") or "")
                if not u:
                    continue
                if private_only and "GroupMessage" in u:
                    continue
                if u not in target_umos:
                    target_umos.append(u)
        for u in target_umos:
            if max_sessions > 0 and sessions >= max_sessions:
                break
            history = await self._history_of(u)
            if not history:
                continue
            platform, _mt, sid = parse_umo(u)
            is_group = "GroupMessage" in u
            channel = "group" if is_group else "private"
            peer = sid
            count = 0
            for rec in history[-max_events_per_session:]:
                role = str(rec.get("role") or "")
                text = str(rec.get("content") or "").strip()
                if not text:
                    continue
                is_bot = role == "assistant"
                sender = "bot" if is_bot else sid
                ts = int(rec.get("timestamp") or rec.get("time") or 0) or self.now()
                if dry_run:
                    count += 1
                    continue
                # 去重：同会话同文本同时间视为已导入
                try:
                    exists = self.store.db._one(
                        "SELECT id FROM events WHERE role_id=? AND scope=? AND text=? AND is_bot=? AND ts=? LIMIT 1",
                        (role_id, u, text[:1000], 1 if is_bot else 0, ts),
                    )
                except Exception:
                    exists = None
                if exists is not None:
                    skipped += 1
                    continue
                self.store.insert_event(
                    role_id,
                    u,
                    sender_id=sender,
                    text=text,
                    is_bot=is_bot,
                    channel=channel,
                    peer_id=peer,
                    msg_id=f"import:{ts}:{count}",
                    sender_name="",
                    ts=ts,
                    kind="imported_bot" if is_bot else "imported_user",
                    meta={"source": "history_import", "platform": platform},
                    imported=True,
                )
                count += 1
            if count > 0 or dry_run:
                sessions += 1
                events += count
                imported_umos.append(u)
        return {
            "ok": True,
            "dry_run": dry_run,
            "sessions": sessions,
            "events": events,
            "skipped": skipped,
            "umos": imported_umos,
        }
