"""记忆工具（LLM function-calling）：remember / recall / notes / people / reconstruction。

对应 docs/M2_MEMORY.md §3.11。逻辑在 `MemoryTools`，由 main.py 里的
`@filter.llm_tool` 方法转调。每个工具受独立开关控制（tool_*_enabled）。
"""

from __future__ import annotations

from typing import Any

from ..core.textutil import truncate
from .audience import (
    RecallContext,
    cfg_flag,
    cfg_int,
    cfg_str,
    detect_disclosure,
    parse_umo,
)
from .store import MemoryStore


class MemoryTools:
    def __init__(self, config: Any, db: Any, clock: Any, store: MemoryStore, writer: Any, retriever: Any, injector: Any, core: Any, persona_memory: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.writer = writer
        self.retriever = retriever
        self.injector = injector
        self.core = core
        self.persona_memory = persona_memory

    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def enabled(self) -> bool:
        return self._flag("memory_tools_enabled", True) and self._flag("memory_enabled", True)

    def _ctx(self, umo: str, user_id: str, user_text: str, *, at_bot: bool = True) -> RecallContext:
        is_group = "GroupMessage" in str(umo)
        platform, _mt, sid = parse_umo(umo)
        ctx = RecallContext(
            role_id="default",
            platform=platform,
            umo=umo,
            channel="group" if is_group else "private",
            peer_id=sid,
            group_id=sid if is_group else "",
            present_user_ids={str(user_id)} if user_id else set(),
            now=self.store.now(),
        )
        if is_group:
            ctx.disclosure = detect_disclosure(
                user_text,
                is_group=True,
                sender_id=str(user_id),
                at_bot=at_bot,
                cfg=self.config,
                bot_names=(),
            )
        return ctx

    def _role(self, umo: str, user_id: str) -> str:
        try:
            return self.config.role_for(user_id) or "default"
        except Exception:
            return "default"

    # ------------------------------------------------------------------ remember
    def remember(
        self,
        umo: str,
        user_id: str,
        content: str,
        *,
        about: str = "user",
        audience: str = "",
        sensitivity: str = "",
        kind: str = "fact",
        idempotency_key: str = "",
    ) -> str:
        if not self._flag("tool_remember_enabled", True):
            return "记忆写入工具未启用。"
        is_group = "GroupMessage" in str(umo)
        if is_group and not self._flag("allow_group_remember", False):
            return "群聊里不写入长期记忆。"
        content = str(content or "").strip()
        if not content:
            return "内容为空，没有写入。"
        role_id = self._role(umo, user_id)
        platform, _mt, sid = parse_umo(umo)
        channel = "group" if is_group else "private"
        result = self.writer.remember(
            role_id,
            content,
            umo=umo,
            channel=channel,
            peer_id=sid,
            platform=platform,
            subject_user_id=user_id if about in ("user", "peer", "") else "",
            about=about or "user",
            audience=audience,
            sensitivity=sensitivity,
            kind=kind or "fact",
            source="tool",
            idempotency_key=idempotency_key,
            ts=self.store.now(),
        )
        if not result.get("ok"):
            return f"没有写入：{result.get('reason') or 'FAILED'}"
        action = result.get("action")
        if action == "merged":
            return "这件事我已经记得了，补充进去了。"
        if action == "duplicate":
            return "这件事我已经记得了。"
        return "记下了。"

    # ------------------------------------------------------------------ recall
    async def recall(self, umo: str, user_id: str, query: str, *, top_k: int = 0) -> str:
        if not self._flag("tool_recall_enabled", True):
            return "记忆检索工具未启用。"
        query = str(query or "").strip()
        if not query:
            return "要查什么呢？"
        role_id = self._role(umo, user_id)
        ctx = self._ctx(umo, user_id, query)
        k = int(top_k) if top_k and int(top_k) > 0 else self._int("retrieval_top_k", 8)
        result = await self.retriever.recall(role_id, query, ctx, top_k=max(1, min(20, k)))
        if not result.hits:
            return "没想起相关的事。"
        lines = ["想起来这些："]
        for hit in result.hits[: max(1, min(20, k))]:
            lines.append(f"- {truncate(str(hit.memory.content or ''), 160)}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ notes（未完成话题/承诺）
    def notes(self, umo: str, user_id: str, *, status: str = "open") -> str:
        if not self._flag("tool_notes_enabled", True):
            return "备忘工具未启用。"
        role_id = self._role(umo, user_id)
        loops = self.store.list_open_loops(role_id, status=status or "open", limit=10)
        if not loops:
            return "没有记着的未完成话题。"
        lines = ["还没做完的事："]
        for loop in loops:
            kind = str(loop.kind or "topic")
            prefix = "答应过" if kind == "promise" else "话题"
            lines.append(f"- [{prefix}] {truncate(str(loop.topic or ''), 120)}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ people（人物）
    def people(self, umo: str, user_id: str, *, limit: int = 8) -> str:
        if not self._flag("tool_people_enabled", True):
            return "人物工具未启用。"
        role_id = self._role(umo, user_id)
        rows = self.store.list_people(role_id, limit=max(1, min(20, int(limit or 8))))
        if not rows:
            return "还没记住什么人。"
        lines = ["你记得的人："]
        for r in rows:
            name = str(r["nickname"] or r["user_id"] or "").strip()
            summary = str(r["summary"] or "").strip()
            if summary:
                lines.append(f"- {name}：{truncate(summary, 100)}")
            else:
                lines.append(f"- {name}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ reconstruction（重建/回忆细节）
    def reconstruction(self, umo: str, user_id: str, *, query: str = "", limit: int = 6) -> str:
        if not self._flag("tool_reconstruction_enabled", False):
            return "重建工具未启用。"
        role_id = self._role(umo, user_id)
        since = self.store.now() - 30 * 86400
        rows = self.store.recent_events(role_id, umo, limit=200, since_ts=since)
        if query:
            rows = [r for r in rows if query in str(r["text"] or "")]
        if not rows:
            return "没有找到可重建的记录。"
        lines = ["那段时间的片段："]
        for r in rows[-max(1, min(20, int(limit or 6))):]:
            who = "你" if bool(r["is_bot"]) else "对方"
            lines.append(f"- {who}：{truncate(str(r['text'] or ''), 100)}")
        return "\n".join(lines)
