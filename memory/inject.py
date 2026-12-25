"""记忆注入：把召回结果与长期记忆组装成分槽文本块。

对应 docs/M2_MEMORY.md §3.6。返回的块会交给 InjectBuilder 统一裁剪与预算，
不直接修改 req；动态块由 builder 用 TextPart.mark_as_temp() 写入。
"""

from __future__ import annotations

import json
import time as _time
from dataclasses import dataclass, field
from typing import Any

from ..core.textutil import estimate_tokens, truncate, truncate_tokens
from .audience import (
    RecallContext,
    R_EXPLICIT_DISCLOSURE,
    cfg_flag,
    cfg_int,
    cfg_str,
    decide_visibility,
    detect_disclosure,
    parse_umo,
)
from .core_memory import CoreMemoryManager
from .persona_memory import PersonaMemory
from .retrieval import RecallHit, RecallResult, Retriever
from .store import MemoryStore, freshness

MEMORY_PREAMBLE = "（以下是与对方相关的长期记忆，只作为背景参考，不要逐条复述，也不要说“根据记忆”。）"
DISCLOSURE_PREAMBLE = (
    "（对方在群里明确要求你转述你们私聊时说过的事。你只在本轮回答里使用下面的内容，"
    "不要主动扩散到其他话题，也不要在以后没被要求时提起。）"
)


@dataclass
class MemoryBlock:
    name: str
    header: str
    text: str
    budget: int = 200
    priority: int = 5

    def as_tuple(self) -> tuple[str, str, str, int, int]:
        return (self.name, self.header, self.text, self.budget, self.priority)


@dataclass
class MemoryInjection:
    blocks: list[MemoryBlock] = field(default_factory=list)
    recall: RecallResult | None = None
    tokens: int = 0
    dropped: list[str] = field(default_factory=list)
    disclosure: bool = False
    empty_notice: bool = False

    def to_tuples(self) -> list[tuple[str, str, str, int, int]]:
        return [b.as_tuple() for b in self.blocks]


class MemoryInjector:
    def __init__(
        self,
        config: Any,
        db: Any,
        clock: Any,
        store: MemoryStore,
        retriever: Retriever,
        core: CoreMemoryManager,
        persona_memory: PersonaMemory,
        kg: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.retriever = retriever
        self.core = core
        self.persona_memory = persona_memory
        self.kg = kg

    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 组装上下文
    def make_context(
        self,
        role_id: str,
        umo: str,
        user_id: str,
        user_text: str,
        *,
        is_group: bool,
        now: int | None = None,
        at_bot: bool = False,
        is_reply: bool = False,
        mentioned_ids: list[str] | None = None,
        bot_names: list[str] | None = None,
    ) -> RecallContext:
        t = int(now if now is not None else self.now())
        platform, _mt, sid = parse_umo(umo)
        channel = "group" if is_group else "private"
        ctx = RecallContext(
            role_id=role_id,
            platform=platform,
            umo=umo,
            channel=channel,
            peer_id=sid,
            group_id=sid if is_group else "",
            now=t,
        )
        present: set[str] = set()
        if is_group:
            if user_id:
                present.add(str(user_id))
            for m in mentioned_ids or []:
                if m:
                    present.add(str(m))
            if self._flag("subject_mention_enabled", True):
                turns = max(0, self._int("subject_mention_recent_turns", 2))
                if turns > 0:
                    rows = self.store.recent_events(role_id, umo, limit=max(4, turns * 4))
                    for r in rows[-turns * 2 :]:
                        uid = str(r["user_id"] or "")
                        if uid:
                            present.add(uid)
                        txt = str(r["text"] or "")
                        for m in mentioned_ids or []:
                            if m and m in txt:
                                present.add(str(m))
            ctx.present_user_ids = present
            ctx.disclosure = detect_disclosure(
                user_text,
                is_group=True,
                sender_id=str(user_id),
                at_bot=at_bot,
                is_reply=is_reply,
                cfg=self.config,
                bot_names=bot_names or (),
            )
        else:
            ctx.present_user_ids = {str(user_id)} if user_id else set()
            ctx.disclosure = detect_disclosure(
                user_text, is_group=False, sender_id=str(user_id), cfg=self.config
            )
        return ctx

    # ------------------------------------------------------------------ 主入口
    async def build(
        self,
        ctx: RecallContext,
        query: str,
        *,
        now: int | None = None,
        include_raw_events: bool | None = None,
    ) -> MemoryInjection:
        out = MemoryInjection()
        if not self._flag("memory_injection_enabled", True) or not self._flag("memory_enabled", True):
            return out
        t = int(now if now is not None else self.now())
        if not ctx.now:
            ctx.now = t
        role_id = ctx.role_id
        user_id = ctx.peer_id if ctx.channel == "private" else ""
        # 群聊里“对方”是当前发言者
        if ctx.channel == "group":
            try:
                row = self.store.db._one(
                    "SELECT user_id FROM events WHERE role_id=? AND scope=? ORDER BY id DESC LIMIT 1",
                    (role_id, ctx.umo),
                )
                if row is not None:
                    user_id = str(row["user_id"] or "")
            except Exception:
                user_id = ""

        # 1) 相关记忆检索
        recall = await self.retriever.recall(role_id, query, ctx, now=t)
        out.recall = recall
        hits = recall.hits
        disclosure = any(h.reason == R_EXPLICIT_DISCLOSURE for h in hits) or bool(
            ctx.disclosure and ctx.disclosure.explicit
        )
        if not disclosure:
            disclosure = any(R_EXPLICIT_DISCLOSURE in str(h.reason or "") for h in hits)
        out.disclosure = bool(disclosure)

        # 2) 核心记忆
        core_text = self.core.snapshot(
            role_id,
            ctx.umo,
            ctx,
            user_id=user_id,
            max_tokens=max(60, self._int("inject_core_memory_block_tokens", 600)),
        )
        if core_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_core",
                    header="长期记住的事",
                    text=core_text,
                    budget=max(60, self._int("inject_core_memory_block_tokens", 600)),
                    priority=5,
                )
            )

        # 3) 相关记忆
        rel_text = self._render_hits(hits, disclosure=disclosure, now=t)
        if rel_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_relevant",
                    header="相关记忆",
                    text=rel_text,
                    budget=max(80, self._int("inject_memory_block_tokens", 800)),
                    priority=6,
                )
            )

        # 4) 人物卡
        persona_text = self.persona_memory.render(
            role_id,
            user_id,
            ctx,
            max_tokens=max(60, self._int("inject_persona_block_tokens", 300)),
        )
        if persona_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_persona",
                    header="你记得的对方",
                    text=persona_text,
                    budget=max(60, self._int("inject_persona_block_tokens", 300)),
                    priority=7,
                )
            )

        # 4.5) 画像（LLM 推断的整体印象；有且通过置信/新鲜度/受众检查才注入）
        portrait_text = ""
        try:
            portrait_text = self.persona_memory.portrait_line(role_id, user_id, ctx=ctx, now=t)
        except Exception:
            portrait_text = ""
        if portrait_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_portrait",
                    header="你对对方的印象",
                    text=portrait_text,
                    budget=max(40, self._int("inject_persona_block_tokens", 300)),
                    priority=7,
                )
            )

        # 5) 未完成话题 / 承诺
        loops_text = self._render_open_loops(role_id, ctx, user_id)
        if loops_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_open_loops",
                    header="还没聊完的事",
                    text=loops_text,
                    budget=max(40, self._int("inject_open_loop_block_tokens", 200)),
                    priority=8,
                )
            )

        # 6) 最近事件摘要
        recent_text = self._render_recent(role_id, ctx, user_id, now=t)
        if recent_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_recent",
                    header="最近发生的事",
                    text=recent_text,
                    budget=max(60, self._int("inject_recent_block_tokens", 300)),
                    priority=9,
                )
            )

        # 7) 跨会话近况
        cross_text = self._render_cross_session(role_id, ctx, now=t)
        if cross_text:
            out.blocks.append(
                MemoryBlock(
                    name="memory_cross_session",
                    header="跨会话近况",
                    text=cross_text,
                    budget=max(40, self._int("inject_cross_session_block_tokens", 200)),
                    priority=10,
                )
            )

        # 7.5) 知识图谱（可选，默认关；最低优先级）
        if self.kg is not None:
            try:
                kg_text = self.kg.render(role_id) if self.kg.enabled() else ""
            except Exception:
                kg_text = ""
            if kg_text:
                out.blocks.append(
                    MemoryBlock(
                        name="memory_kg",
                        header="你记得的关系",
                        text=kg_text,
                        budget=120,
                        priority=11,
                    )
                )

        # 8) 无召回提示
        if not out.blocks and (
            self._flag("inject_empty_recall_notice", False) or self._flag("no_recall_hint_enabled", False)
        ):
            out.empty_notice = True
        # 总字符硬上限
        out = self._apply_hard_cap(out)
        out.tokens = sum(estimate_tokens(b.text) for b in out.blocks)
        return out

    # ------------------------------------------------------------------ 渲染
    def _render_hits(self, hits: list[RecallHit], *, disclosure: bool = False, now: int | None = None) -> str:
        if not hits:
            return ""
        t = int(now if now is not None else self.now())
        max_item = max(40, self._int("inject_max_item_chars", 240))
        top_k = max(1, self._int("inject_top_k", 8))
        full_days = max(1, self._int("vivid_full_days", 180))
        fuzzy_days = max(full_days, self._int("vivid_fuzzy_days", 540))
        fuzzy_max = max(0, self._int("fuzzy_impression_max_items", 2))
        tone_abs = self._flag("inject_tone_abstraction_enabled", True)
        max_chars = max(0, self._int("retrieval_max_chars", 4000))
        lines: list[str] = []
        total = 0
        fuzzy_used = 0
        overflow: list[str] = []

        def _line_for(h: RecallHit, content: str, fuzzy: bool) -> str:
            mem = h.memory
            prefix = "（私聊内容·本轮经对方要求转述）" if (mem.audience == "private" and disclosure) else ""
            if not fuzzy:
                return f"- {prefix}{content}"
            occurred = int(mem.occurred_at or mem.created_at or 0)
            when = _date_text(occurred) if occurred else ""
            if tone_abs:
                tag = f"隐约记得{('，约' + when) if when else ''}"
                return f"- {prefix}（{tag}）{content}"
            return f"- {prefix}（大约 {when or '很久以前'}）{content}"

        for h in hits[:top_k]:
            mem = h.memory
            content = truncate(str(mem.content or "").strip(), max_item)
            if not content:
                continue
            occurred = int(mem.occurred_at or mem.created_at or 0)
            age_days = max(0.0, (t - occurred) / 86400.0) if occurred else 0.0
            fuzzy = age_days > fuzzy_days if fuzzy_days > 0 else False
            if fuzzy and fuzzy_used >= fuzzy_max:
                overflow.append(_line_for(h, content, True))
                continue
            line = _line_for(h, content, fuzzy)
            if max_chars > 0 and total + len(line) + 1 > max_chars:
                continue
            if fuzzy:
                fuzzy_used += 1
            lines.append(line)
            total += len(line) + 1
        if not lines and overflow:
            lines.append(overflow[0])
        if not lines:
            return ""
        if disclosure:
            return DISCLOSURE_PREAMBLE + "\n" + "\n".join(lines)
        return MEMORY_PREAMBLE + "\n" + "\n".join(lines)

    def _render_open_loops(self, role_id: str, ctx: RecallContext, user_id: str) -> str:
        try:
            loops = self.store.list_open_loops(role_id, limit=20)
        except Exception:
            return ""
        lines: list[str] = []
        now = ctx.now or self.now()
        for loop in loops:
            aud = str(loop.audience or "group")
            sens = str(loop.sensitivity or "normal")
            subject = str(loop.subject_user_id or loop.user_id or "")
            if ctx.channel == "group":
                if sens in ("private", "secret") or aud == "private":
                    continue
                if aud == "user" and subject and subject not in set(ctx.present_user_ids or ()):
                    continue
            else:
                if aud == "private" and subject and subject != ctx.peer_id:
                    continue
                if aud == "user" and subject and subject != ctx.peer_id:
                    continue
            topic = str(loop.topic or "").strip()
            if not topic:
                continue
            due = int(loop.due_at or 0)
            if due and due > 0:
                if due < now:
                    lines.append(f"- 之前答应过的事（已到时间）：{topic}")
                else:
                    lines.append(f"- 之前答应过的事：{topic}")
            elif str(loop.kind) == "promise":
                lines.append(f"- 之前答应过的事：{topic}")
            else:
                lines.append(f"- 还没聊完的话题：{topic}")
            if len(lines) >= 4:
                break
        return "\n".join(lines)

    def _render_recent(self, role_id: str, ctx: RecallContext, user_id: str, *, now: int) -> str:
        try:
            rows = self.store.recent_summaries(role_id, limit=3, umo=ctx.umo)
        except Exception:
            return ""
        if not rows:
            return ""
        lines: list[str] = []
        for r in rows:
            text = str(r["text"] or "").strip()
            if not text:
                continue
            lines.append(f"- {truncate(text, 180)}")
        if not lines:
            return ""
        return "你们最近聊过的：\n" + "\n".join(lines)

    def _render_cross_session(self, role_id: str, ctx: RecallContext, *, now: int) -> str:
        if not self._flag("cross_session_recent_events_enabled", True):
            return ""
        hours = max(1, self._int("cross_session_recent_hours", 24))
        limit = max(1, self._int("cross_session_recent_limit", 6))
        since = now - hours * 3600
        try:
            rows = self.store.recent_events_all(role_id, since_ts=since, limit=limit * 3, exclude_umo=ctx.umo)
        except Exception:
            return ""
        cross_group = self._flag("memory_cross_group_enabled", True)
        cross_cpg = self._flag("memory_cross_private_group_enabled", True)
        lines: list[str] = []
        for r in rows:
            ch = str(r["channel"] or ("group" if "Group" in str(r["scope"] or "") else "private"))
            peer = str(r["peer_id"] or "")
            # 群聊里绝不带出私聊内容；私聊里不带出别的私聊
            if ctx.channel == "group":
                if ch == "private":
                    continue
                if not cross_group and peer != ctx.group_id:
                    continue
            else:
                if ch == "group":
                    if not cross_cpg:
                        continue
                else:
                    if peer != ctx.peer_id:
                        continue
            text = str(r["text"] or "").strip()
            if not text:
                continue
            who = "你" if bool(r["is_bot"]) else "对方"
            lines.append(f"- {who}：{truncate(text, 80)}")
            if len(lines) >= limit:
                break
        if not lines:
            return ""
        return "（其它会话里最近的片段，只作背景，不要主动提起）\n" + "\n".join(lines)

    def _apply_hard_cap(self, out: MemoryInjection) -> MemoryInjection:
        """总字符硬上限（inject_max_chars，默认 4000）。"""
        max_chars = self._int("inject_max_chars", 4000)
        if max_chars <= 0:
            return out
        total = sum(len(b.text) for b in out.blocks)
        if total <= max_chars:
            return out
        # 从低优先级开始丢
        while out.blocks and total > max_chars:
            lowest = max(out.blocks, key=lambda b: b.priority)
            if lowest.priority <= 5:
                # 核心块仍超：截断
                allowed = max(60, len(lowest.text) - (total - max_chars))
                lowest.text = truncate(lowest.text, allowed)
                total = sum(len(b.text) for b in out.blocks)
                break
            out.blocks.remove(lowest)
            out.dropped.append(lowest.name)
            total = sum(len(b.text) for b in out.blocks)
        return out


def _date_text(ts: int) -> str:
    try:
        return _time.strftime("%Y-%m-%d", _time.localtime(int(ts)))
    except Exception:
        return ""
