"""记忆工具（LLM function-calling）：remember / recall / notes / people / reconstruction
以及 query / correct / core_memory / person_weight。

对应 docs/M2_MEMORY.md §3.11。逻辑在 `MemoryTools`，由 main.py 里的
`@filter.llm_tool` 方法转调。每个工具受独立开关控制（tool_*_enabled）。
"""

from __future__ import annotations

from typing import Any

from ..core.textutil import truncate
from .audience import (
    AUDIENCES,
    R_EXPLICIT_DISCLOSURE,
    SENSITIVITIES,
    RecallContext,
    acl_rule_decision,
    cfg_flag,
    cfg_int,
    cfg_str,
    decide_visibility,
    detect_disclosure,
    parse_umo,
)
from .store import MemoryStore, PersonCard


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
            role_id=self._role(umo, user_id),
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

    # ------------------------------------------------------------------ 受众过滤辅助
    def _members(self, role_id: str, ctx: RecallContext) -> set[str]:
        if ctx.channel != "group" or not ctx.group_id:
            return set()
        try:
            return set(self.store.group_member_ids(role_id, ctx.group_id))
        except Exception:
            return set()

    def _acl_rules(self, role_id: str) -> list[Any]:
        if not self._flag("enable_acl_rules", True):
            return []
        try:
            return list(self.store.list_acl_rules(role_id) or [])
        except Exception:
            return []

    def _mem_visible(self, mem: Any, role_id: str, ctx: RecallContext, *, allow_archived: bool = True) -> tuple[bool, str]:
        members = self._members(role_id, ctx)
        allowed, reason = decide_visibility(
            mem, ctx, self.config, members, allow_archived=allow_archived and str(getattr(mem, "status", "")) == "archived"
        )
        if allowed:
            rules = self._acl_rules(role_id)
            if rules:
                ok, why = acl_rule_decision(mem, ctx, rules)
                if not ok:
                    return False, why
        return allowed, reason

    def _loop_visible(self, loop: Any, ctx: RecallContext, role_id: str = "") -> bool:
        """未完成话题按受众/主体过滤：群聊不能读角色级私有话题。"""
        aud = str(loop.audience or "group")
        sens = str(loop.sensitivity or "normal")
        subject = str(loop.subject_user_id or loop.user_id or "")
        if ctx.channel == "group":
            if sens in ("private", "secret") or aud == "private":
                return False
            if aud == "user" and subject and subject not in set(ctx.present_user_ids or ()):
                return False
            return True
        # 私聊：只留与当前对象相关的话题；群话题仅在对象属于该群时可见（跨群开关）
        if aud in ("private", "user"):
            if subject and subject != ctx.peer_id:
                return False
            return True
        if aud == "group":
            if not self._flag("memory_cross_group_enabled", True):
                return False
            gid = str(loop.origin_peer_id or "")
            if not gid:
                return False
            try:
                members = set(self.store.group_member_ids(role_id or ctx.role_id, gid))
            except Exception:
                members = set()
            return str(ctx.peer_id) in members
        return True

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

    # ------------------------------------------------------------------ query（结构化查询，含归档）
    def query(
        self,
        umo: str,
        user_id: str,
        *,
        query: str = "",
        kind: str = "",
        include_archived: bool = True,
        limit: int = 8,
    ) -> str:
        """结构化查询记忆（带 id/受众/状态，便于核对与更正）；受 tool_query_enabled 控制。"""
        if not self._flag("tool_query_enabled", True):
            return "记忆查询工具未启用。"
        role_id = self._role(umo, user_id)
        ctx = self._ctx(umo, user_id, "", at_bot=False)
        lim = max(1, min(20, int(limit or 8)))
        q = str(query or "").strip()
        rows: list[Any] = []
        if q:
            try:
                kw = self.store.search_keyword(
                    role_id, q, limit=max(20, lim * 4), include_archived=include_archived
                )
            except Exception:
                kw = []
            for mid, _score in kw:
                mem = self.store.get_memory(int(mid))
                if mem is not None:
                    rows.append(mem)
        else:
            try:
                rows = self.store.list_memories(
                    role_id, status=None, limit=max(20, lim * 4), kind=kind or "", include_archived=include_archived
                )
            except Exception:
                rows = []
        if not include_archived:
            rows = [m for m in rows if str(m.status) != "archived"]
        out: list[str] = []
        for mem in rows:
            if kind and str(mem.kind) != str(kind):
                continue
            allowed, _why = self._mem_visible(mem, role_id, ctx, allow_archived=include_archived)
            if not allowed:
                continue
            out.append(
                f"- #{mem.id} [{mem.audience}/{mem.status}] {truncate(str(mem.content or ''), 120)}"
                f"（重要度 {int(round(float(mem.importance or 0) * 100))}）"
            )
            if len(out) >= lim:
                break
        if not out:
            return "没有查到相关记忆。"
        return "查到这些记忆（#id [受众/状态] 内容）：\n" + "\n".join(out)

    # ------------------------------------------------------------------ correct（更正记忆）
    def correct(
        self,
        umo: str,
        user_id: str,
        memory_id: int,
        *,
        content: str = "",
        importance: float | None = None,
        audience: str = "",
        sensitivity: str = "",
    ) -> str:
        """更正一条可见记忆的内容/重要度/受众；受 tool_correct_enabled 控制。"""
        if not self._flag("tool_correct_enabled", True):
            return "记忆更正工具未启用。"
        role_id = self._role(umo, user_id)
        try:
            mid = int(memory_id)
        except Exception:
            return "要更正哪条记忆呢？给我一个记忆编号。"
        mem = self.store.get_memory(mid)
        if mem is None or str(mem.role_id) != str(role_id):
            return "没找到这条记忆。"
        ctx = self._ctx(umo, user_id, "", at_bot=False)
        allowed, why = self._mem_visible(mem, role_id, ctx, allow_archived=True)
        if not allowed:
            return f"没有权限修改这条记忆（{why}）。"
        changed: list[str] = []
        new_content = str(content or "").strip()
        val: float | None = None
        if importance is not None:
            try:
                val = float(importance)
            except Exception:
                val = None
            if val is not None:
                if val > 1.0:
                    val = val / 100.0
                val = max(0.0, min(1.0, val))
        new_audience = str(audience) if audience and str(audience) in AUDIENCES else ""
        new_sensitivity = str(sensitivity) if sensitivity and str(sensitivity) in SENSITIVITIES else ""
        if new_content and new_content != str(mem.content or ""):
            # 内容更正走 supersedes 链：新建更正后的记忆，旧记忆置 superseded 并互链，
            # 保留可追溯的修正历史（writer.supersede），而不是原地覆盖。
            import copy as _copy

            fresh = _copy.deepcopy(mem)
            fresh.id = 0
            fresh.content = new_content[:1000]
            fresh.summary = ""
            fresh.canonical_key = self.store.make_canonical_key(
                fresh.content, fresh.kind, str((mem.meta or {}).get("dimension", "")), fresh.subject_user_id
            )
            fresh.fingerprint = self.store.make_fingerprint(fresh)
            fresh.supersedes_id = 0
            fresh.status = "active"
            fresh.archived_at = 0
            fresh.created_at = self.store.now()
            fresh.meta = dict(mem.meta or {})
            fresh.meta["corrected_at"] = fresh.created_at
            fresh.meta["corrected_from"] = int(mid)
            if val is not None:
                fresh.importance = val
            if new_audience:
                fresh.audience = new_audience
            if new_sensitivity:
                fresh.sensitivity = new_sensitivity
            try:
                new_id = int(self.store.insert_memory(fresh))
            except Exception:
                return "更正失败：保存时出错。"
            if new_id and new_id != int(mid):
                # 指纹/规范键去重命中已有记录时，确保那条记录承载更正后的内容与字段
                hit = self.store.get_memory(new_id)
                if hit is not None and str(hit.content or "") != fresh.content:
                    hit.content = fresh.content
                    hit.summary = ""
                    hit.importance = fresh.importance
                    hit.audience = fresh.audience
                    hit.sensitivity = fresh.sensitivity
                    hit.meta = dict(hit.meta or {})
                    hit.meta["corrected_at"] = fresh.meta["corrected_at"]
                    try:
                        self.store.save_memory(hit)
                    except Exception:
                        return "更正失败：保存时出错。"
                try:
                    self.writer.supersede(int(mid), int(new_id))
                except Exception:
                    pass
                try:
                    self.db.add_audit("memory", "correct", f"role={role_id} id={mid}->{new_id} fields=内容")
                except Exception:
                    pass
                return f"已更正记忆 #{mid} → #{new_id}（旧记忆已标记 superseded）。"
            # 极端情况：insert 返回旧记录自身，退回原地更新
            mem.content = fresh.content
            mem.canonical_key = fresh.canonical_key
            mem.fingerprint = fresh.fingerprint
            mem.summary = ""
            mem.importance = fresh.importance
            mem.audience = fresh.audience
            mem.sensitivity = fresh.sensitivity
            mem.meta = fresh.meta
            try:
                self.store.save_memory(mem)
            except Exception:
                return "更正失败：保存时出错。"
            changed.append("内容")
        if val is not None and abs(val - float(mem.importance or 0)) > 1e-9:
            mem.importance = val
            changed.append("重要度")
        if new_audience and new_audience != str(mem.audience or ""):
            mem.audience = new_audience
            changed.append("受众")
        if new_sensitivity and new_sensitivity != str(mem.sensitivity or ""):
            mem.sensitivity = new_sensitivity
            changed.append("敏感级")
        if not changed:
            return f"这条记忆现在的内容：{truncate(str(mem.content or ''), 120)}（没有给出修改项）"
        mem.meta = dict(mem.meta or {})
        mem.meta["corrected_at"] = self.store.now()
        try:
            self.store.save_memory(mem)
        except Exception:
            return "更正失败：保存时出错。"
        try:
            self.db.add_audit("memory", "correct", f"role={role_id} id={mid} fields={','.join(changed)}")
        except Exception:
            pass
        return f"已更正记忆 #{mid}：{'、'.join(changed)}。"

    # ------------------------------------------------------------------ core_memory（核心记忆管理）
    def core_memory(
        self,
        umo: str,
        user_id: str,
        *,
        action: str = "list",
        label: str = "",
        content: str = "",
        block_id: int = 0,
        pinned: bool | None = None,
        salience: float | None = None,
    ) -> str:
        """查看/新增/删除/置顶核心记忆块；受 tool_core_memory_enabled 控制。"""
        if not self._flag("tool_core_memory_enabled", True):
            return "核心记忆工具未启用。"
        if not self._flag("core_llm_management_enabled", True):
            return "核心记忆管理未启用。"
        mode = str(cfg_str(self.config, "core_llm_management_mode", "explicit_only") or "explicit_only").strip().lower()
        if mode in ("disabled", "off", "none", "false"):
            return "核心记忆管理未启用。"
        role_id = self._role(umo, user_id)
        ctx = self._ctx(umo, user_id, "", at_bot=False)
        act = str(action or "list").strip().lower()
        if act in ("list", "show", "查看"):
            try:
                blocks = self.core.visible_blocks(role_id, ctx, user_id=user_id or "")
            except Exception:
                blocks = []
            if not blocks:
                return "还没有核心记忆。"
            lines = ["核心记忆："]
            for b in blocks[: max(1, self._int("core_max_blocks", 12))]:
                pin = "[置顶] " if int(b.get("pinned") or 0) else ""
                lines.append(f"- #{b.get('id')} {pin}{b.get('label') or ''}：{truncate(str(b.get('content') or ''), 100)}")
            return "\n".join(lines)
        if act in ("add", "set", "新增", "添加"):
            label = str(label or "").strip()[:40]
            content = str(content or "").strip()
            if not content:
                return "核心记忆内容为空，没有写入。"
            if not label:
                label = "核心"
            is_group = ctx.channel == "group"
            audience = "group" if is_group else ("user" if user_id else "global")
            try:
                sal = float(salience) if salience is not None else 0.6
            except Exception:
                sal = 0.6
            bid = self.core.set_block(
                role_id,
                label,
                content,
                user_id="" if is_group else str(user_id or ""),
                audience=audience,
                sensitivity="normal",
                salience=max(0.0, min(1.0, sal if sal <= 1.0 else sal / 100.0)),
                pinned=bool(pinned),
            )
            if not bid:
                return "内容被过滤或为空，未写入核心记忆。"
            try:
                self.db.add_audit("memory", "core_memory_tool", f"role={role_id} add id={bid} label={label}")
            except Exception:
                pass
            return f"已记入核心记忆（#{bid}）。"
        if act in ("delete", "remove", "删除"):
            try:
                bid = int(block_id)
            except Exception:
                return "要删除哪个核心记忆块？给我编号。"
            row = self.db._one("SELECT * FROM core_memory_blocks WHERE id=?", (bid,))
            if row is None or str(row["role_id"]) != str(role_id):
                return "没找到这个核心记忆块。"
            self.core.delete_block(bid)
            try:
                self.db.add_audit("memory", "core_memory_tool", f"role={role_id} delete id={bid}")
            except Exception:
                pass
            return f"已删除核心记忆 #{bid}。"
        if act in ("pin", "unpin", "置顶", "取消置顶"):
            try:
                bid = int(block_id)
            except Exception:
                return "要操作哪个核心记忆块？给我编号。"
            row = self.db._one("SELECT * FROM core_memory_blocks WHERE id=?", (bid,))
            if row is None or str(row["role_id"]) != str(role_id):
                return "没找到这个核心记忆块。"
            want = bool(pinned) if pinned is not None else act in ("pin", "置顶")
            self.core.pin(bid, want)
            return f"核心记忆 #{bid} 已{'置顶' if want else '取消置顶'}。"
        return "不认识的核心记忆操作（可用：list/add/delete/pin）。"

    # ------------------------------------------------------------------ person_weight（人物分量）
    def person_weight(
        self,
        umo: str,
        user_id: str,
        *,
        target_user_id: str = "",
        set_value: float | None = None,
    ) -> str:
        """查询/设置某人的记忆分量（0–100）；受 tool_person_weight_enabled 控制。"""
        if not self._flag("tool_person_weight_enabled", True):
            return "人物分量工具未启用。"
        role_id = self._role(umo, user_id)
        is_group = "GroupMessage" in str(umo)
        peer = parse_umo(umo)[2]
        target = str(target_user_id or "").strip() or ("" if is_group else str(peer or user_id or ""))
        if is_group and not target:
            target = str(user_id or "")
        if not target:
            return "要查谁的人物分量呢？"
        t = self.store.now()
        if set_value is not None:
            try:
                val = float(set_value)
            except Exception:
                return "人物分量要是 0–100 的数字。"
            val = max(0.0, min(100.0, val))
            card = self.store.get_persona_card(role_id, target)
            if card is None:
                card = PersonCard(role_id=role_id, user_id=target, weight=val, updated_at=t, created_at=t)
            else:
                card.weight = val
                card.updated_at = t
            try:
                self.store.save_persona_card(card)
            except Exception:
                return "设置人物分量失败。"
            try:
                self.db.add_audit("memory", "person_weight", f"role={role_id} target={target} set={val:.0f}")
            except Exception:
                pass
            return f"已把对 {target} 的人物分量设为 {val:.0f}/100。"
        try:
            w = float(self.persona_memory.weight_for(role_id, target, now=t))
        except Exception:
            w = 0.0
        return f"对 {target} 的人物分量：{w:.0f}/100。"

    # ------------------------------------------------------------------ notes（未完成话题/承诺）
    def notes(self, umo: str, user_id: str, *, status: str = "open") -> str:
        if not self._flag("tool_notes_enabled", True):
            return "备忘工具未启用。"
        role_id = self._role(umo, user_id)
        ctx = self._ctx(umo, user_id, "", at_bot=False)
        try:
            loops = self.store.list_open_loops(role_id, status=status or "open", limit=50)
        except Exception:
            loops = []
        # 按受众/主体过滤：群聊不能读角色级未完成话题与私有话题
        visible = [lp for lp in loops if self._loop_visible(lp, ctx, role_id)]
        if not visible:
            return "没有记着的未完成话题。"
        lines = ["还没做完的事："]
        for loop in visible[:10]:
            kind = str(loop.kind or "topic")
            prefix = "答应过" if kind == "promise" else "话题"
            lines.append(f"- [{prefix}] {truncate(str(loop.topic or ''), 120)}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ people（人物）
    def people(self, umo: str, user_id: str, *, limit: int = 8) -> str:
        if not self._flag("tool_people_enabled", True):
            return "人物工具未启用。"
        role_id = self._role(umo, user_id)
        ctx = self._ctx(umo, user_id, "", at_bot=False)
        try:
            rows = self.store.list_people(role_id, limit=50)
        except Exception:
            rows = []
        members: set[str] = set()
        if ctx.channel == "group" and ctx.group_id:
            try:
                members = set(self.store.group_member_ids(role_id, ctx.group_id))
            except Exception:
                members = set()
        visible: list[Any] = []
        for r in rows:
            uid = str(r["user_id"] or "")
            sens = str(r["sensitivity"] or "normal")
            if sens in ("private", "secret"):
                # 私有摘要只在私聊且对象本人时可见
                if ctx.channel == "group" or uid != str(ctx.peer_id):
                    continue
            if ctx.channel == "group":
                # 群聊只读本群成员/在场者的人物摘要
                if uid and uid not in members and uid not in set(ctx.present_user_ids or ()):
                    continue
            visible.append(r)
            if len(visible) >= max(1, min(20, int(limit or 8))):
                break
        if not visible:
            return "还没记住什么人。"
        lines = ["你记得的人："]
        for r in visible:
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
        ctx = self._ctx(umo, user_id, "", at_bot=False)
        q = str(query or "").strip()
        k = max(1, min(20, int(limit or 6)))
        lines: list[str] = []
        # 1) 相关长期记忆（含归档，按受众过滤）
        if q:
            try:
                kw = self.store.search_keyword(role_id, q, limit=20, include_archived=True)
            except Exception:
                kw = []
            for mid, _s in kw:
                mem = self.store.get_memory(int(mid))
                if mem is None:
                    continue
                allowed, _why = self._mem_visible(mem, role_id, ctx, allow_archived=True)
                if not allowed:
                    continue
                lines.append(f"- 记忆：{truncate(str(mem.content or ''), 100)}")
                if len(lines) >= k:
                    break
        # 2) 摘要片段
        try:
            summaries = self.store.recent_summaries(role_id, limit=10, umo=umo)
        except Exception:
            summaries = []
        for r in summaries:
            text = str(r["text"] or "").strip()
            if not text:
                continue
            if q and q not in text:
                continue
            lines.append(f"- 摘要：{truncate(text, 120)}")
            if len(lines) >= k:
                break
        # 3) 最近事件片段
        if len(lines) < k:
            since = self.store.now() - 30 * 86400
            try:
                rows = self.store.recent_events(role_id, umo, limit=200, since_ts=since)
            except Exception:
                rows = []
            if q:
                rows = [r for r in rows if q in str(r["text"] or "")]
            for r in rows[-k:]:
                who = "你" if bool(r["is_bot"]) else "对方"
                lines.append(f"- {who}：{truncate(str(r['text'] or ''), 100)}")
                if len(lines) >= k:
                    break
        if not lines:
            return "没有找到可重建的记录。"
        return "那段时间的片段：\n" + "\n".join(lines[:k])
