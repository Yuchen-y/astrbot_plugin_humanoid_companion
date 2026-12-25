"""核心记忆：少量、稳定、长期保留的记忆块。

对应 docs/M2_MEMORY.md §3.7。
- 块有 label/content/salience/pinned/audience/sensitivity；
- 群聊只注入 normal 且非 private 的块；
- 会话内冻结快照（前缀缓存友好），块内容变化才刷新；
- auto distill 从高 salience 记忆自动生成块；
- LLM 管理默认 explicit_only（只在用户明确要求时触发）。
"""

from __future__ import annotations

import hashlib
import json
import re
import time as _time
from typing import Any

from ..core.textutil import truncate, truncate_tokens
from .audience import (
    RecallContext,
    cfg_flag,
    cfg_int,
    cfg_str,
    decide_visibility,
)
from .store import MemoryStore

CORE_SYSTEM = """你负责整理角色长期记住的核心事实（核心记忆块）。
只输出 JSON：{"blocks":[{"label":"简短标签","content":"一句陈述","salience":0.0-1.0,"pinned":false}]}
要求：最多 12 条；每条不超过 80 字；只保留长期有效、对关系重要的事实；
不要记录隐私敏感内容（密码/住址/健康/亲密细节）；不要编造。"""


class CoreMemoryManager:
    def __init__(self, config: Any, db: Any, clock: Any, store: MemoryStore, provider: Any = None) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.provider = provider

    # ------------------------------------------------------------------ 配置
    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 约束
    def _filter_patterns(self) -> list[re.Pattern[str]]:
        """core_content_filter_patterns：逗号/换行分隔的正则；命中则禁止进入核心记忆。"""
        raw = self._str("core_content_filter_patterns", "")
        out: list[re.Pattern[str]] = []
        for part in re.split(r"[,，\n;；]+", raw or ""):
            part = part.strip()
            if not part:
                continue
            try:
                out.append(re.compile(part))
            except Exception:
                continue
        return out

    def _filtered(self, text: str) -> bool:
        for pat in self._filter_patterns():
            try:
                if pat.search(str(text or "")):
                    return True
            except Exception:
                continue
        return False

    def _block_text(self, content: str) -> str:
        """按 core_max_block_chars 裁剪单块内容（0=不限）。"""
        limit = max(0, self._int("core_max_block_chars", 0))
        text = str(content or "").strip()
        if limit > 0:
            text = truncate(text, limit)
        return text

    # ------------------------------------------------------------------ 可见块
    def visible_blocks(self, role_id: str, ctx: RecallContext, *, user_id: str = "") -> list[dict[str, Any]]:
        if not self._flag("core_memory_enabled", True):
            return []
        rows = self.store.list_core_blocks(role_id, user_id or "")
        out: list[dict[str, Any]] = []
        for r in rows:
            block = dict(r)
            try:
                meta = json.loads(block.get("meta_json") or "{}")
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            block["audience"] = str(meta.get("audience") or "global")
            block["_meta"] = meta
            aud = block["audience"]
            sens = str(block.get("sensitivity") or "normal")
            if ctx.channel == "group":
                if sens in ("private", "secret") or aud == "private":
                    continue
                if aud == "user":
                    # 群聊里 user 受众的块需要主体在场或公开
                    subject = str(block.get("user_id") or "")
                    if subject and subject not in set(ctx.present_user_ids or ()):
                        continue
            else:
                if aud == "user":
                    subject = str(block.get("user_id") or "")
                    if subject and subject != ctx.peer_id:
                        continue
                if aud == "private" and sens in ("private", "secret"):
                    subject = str(block.get("user_id") or "")
                    if subject and subject != ctx.peer_id:
                        continue
            out.append(block)
        return out

    def render(self, role_id: str, ctx: RecallContext, *, user_id: str = "", max_tokens: int = 600) -> str:
        blocks = self.visible_blocks(role_id, ctx, user_id=user_id)
        if not blocks:
            return ""
        include_date = self._flag("core_include_updated_date", False)
        lines: list[str] = []
        for b in blocks[: self._int("core_max_blocks", 12)]:
            content = self._block_text(str(b.get("content") or ""))
            if not content:
                continue
            if self._filtered(content):
                continue
            if include_date:
                updated = int(b.get("updated_at") or b.get("created_at") or 0)
                lines.append(f"- {content}（更新于 {_date_text(updated)}）" if updated else f"- {content}")
            else:
                lines.append(f"- {content}")
        if not lines:
            return ""
        text = "你长期记住的事：\n" + "\n".join(lines)
        max_chars = max(0, self._int("core_max_chars", 1200))
        if max_chars > 0:
            text = truncate(text, max_chars)
        return truncate_tokens(text, max_tokens) if max_tokens > 0 else text

    # ------------------------------------------------------------------ 快照（会话冻结）
    def _snapshot_key(self, role_id: str, umo: str) -> str:
        return f"memory.core_snapshot.{role_id}:{umo}"

    def _blocks_hash(self, blocks: list[dict[str, Any]]) -> str:
        raw = json.dumps(
            [[str(b.get("label") or ""), str(b.get("content") or "")] for b in blocks],
            ensure_ascii=False,
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def snapshot(self, role_id: str, umo: str, ctx: RecallContext, *, user_id: str = "", max_tokens: int = 600) -> str:
        """返回会话冻结的核心记忆文本；内容变化或过期才刷新。"""
        blocks = self.visible_blocks(role_id, ctx, user_id=user_id)
        h = self._blocks_hash(blocks)
        t = self.now()
        key = self._snapshot_key(role_id, umo)
        cached = self.db.get_meta(key, {}) or {}
        if not isinstance(cached, dict):
            cached = {}
        idle = self._int("core_session_freeze_idle_seconds", 1800)
        if cached.get("hash") == h and (t - int(cached.get("ts", 0))) <= max(1, idle):
            return str(cached.get("text") or "")
        text = self.render(role_id, ctx, user_id=user_id, max_tokens=max_tokens)
        try:
            self.db.set_meta(key, {"hash": h, "ts": t, "text": text})
        except Exception:
            pass
        return text

    # ------------------------------------------------------------------ 自动蒸馏
    def auto_distill(self, role_id: str, now: int | None = None) -> int:
        if not self._flag("core_auto_distill_enabled", True):
            return 0
        t = int(now if now is not None else self.now())
        min_sal = float(self._int("core_auto_distill_min_salience", 45) or 45) / 100.0
        if min_sal <= 0:
            min_sal = 0.45
        max_new = max(1, self._int("core_auto_distill_max_blocks", 6))
        max_blocks = max(1, self._int("core_max_blocks", 12))
        existing = self.store.list_core_blocks(role_id)
        existing_labels = {str(r["label"] or "") for r in existing}
        existing_contents = {str(r["content"] or "") for r in existing}
        if len(existing) >= max_blocks:
            return 0
        rows = self.db._query(
            """SELECT * FROM memories WHERE role_id=? AND status='active'
               AND sensitivity='normal' AND audience IN ('global','group','user')
               ORDER BY salience DESC, importance DESC, id DESC LIMIT ?""",
            (role_id, max_blocks * 3),
        )
        created = 0
        for r in rows:
            if len(existing) + created >= max_blocks or created >= max_new:
                break
            content = str(r["content"] or "").strip()
            if not content or content in existing_contents:
                continue
            if self._filtered(content):
                continue
            sal = float(r["salience"] or 0.0)
            imp = float(r["importance"] or 0.0)
            if max(sal, imp) < min_sal:
                continue
            label = f"auto:{int(r['id'])}"
            if label in existing_labels:
                continue
            content = self._block_text(content)
            if not content or self._filtered(content) or content in existing_contents:
                continue
            self.store.upsert_core_block(
                role_id,
                label=label,
                content=content,
                user_id=str(r["subject_user_id"] or "") if str(r["audience"]) == "user" else "",
                salience=max(0.3, min(1.0, max(sal, imp))),
                pinned=False,
                sensitivity="normal",
                meta={"source": "auto_distill", "memory_id": int(r["id"]), "audience": str(r["audience"] or "group")},
                ts=t,
            )
            existing_labels.add(label)
            existing_contents.add(content)
            created += 1
        return created

    # ------------------------------------------------------------------ LLM 管理
    async def manage_with_llm(self, role_id: str, umo: str = "", *, explicit: bool = False) -> dict[str, Any]:
        if not self._flag("core_llm_management_enabled", True) or self.provider is None:
            return {"ok": False, "reason": "DISABLED"}
        mode = self._str("core_llm_management_mode", "explicit_only")
        if mode == "explicit_only" and not explicit:
            return {"ok": False, "reason": "EXPLICIT_ONLY"}
        current = self.store.list_core_blocks(role_id)
        lines = [f"- {r['label']}: {r['content']}" for r in current]
        rows = self.db._query(
            """SELECT content, kind, importance FROM memories
               WHERE role_id=? AND status='active' AND sensitivity='normal'
               ORDER BY salience DESC, importance DESC LIMIT 40""",
            (role_id,),
        )
        mems = [f"- {r['content']}" for r in rows]
        prompt = "已有核心记忆：\n" + ("\n".join(lines) or "（无）") + "\n\n候选长期记忆：\n" + ("\n".join(mems) or "（无）")
        res = await self.provider.chat(
            prompt,
            system_prompt=CORE_SYSTEM,
            umo=umo,
            provider_name=self._str("memory_llm_provider_id", ""),
            purpose="core_memory",
        )
        if not getattr(res, "ok", False):
            return {"ok": False, "reason": "LLM_FAILED", "detail": getattr(res, "detail", "")}
        from ..core.provider import parse_json_object

        data = parse_json_object(getattr(res, "text", "")) or {}
        blocks = data.get("blocks") if isinstance(data, dict) else None
        if not isinstance(blocks, list):
            return {"ok": False, "reason": "PARSE_FAILED"}
        max_blocks = max(1, self._int("core_max_blocks", 12))
        written = 0
        for b in blocks[:max_blocks]:
            if not isinstance(b, dict):
                continue
            content = str(b.get("content") or "").strip()
            if not content:
                continue
            if self._filtered(content):
                continue
            content = self._block_text(content)
            if not content or self._filtered(content):
                continue
            label = str(b.get("label") or "核心").strip()[:40]
            try:
                sal = float(b.get("salience", 0.5))
            except Exception:
                sal = 0.5
            self.store.upsert_core_block(
                role_id,
                label=label,
                content=content,
                salience=max(0.0, min(1.0, sal)),
                pinned=bool(b.get("pinned", False)),
                sensitivity="normal",
                meta={"source": "llm_manage"},
                ts=self.now(),
            )
            written += 1
        return {"ok": True, "written": written}

    # ------------------------------------------------------------------ 手动
    def set_block(
        self,
        role_id: str,
        label: str,
        content: str,
        *,
        user_id: str = "",
        audience: str = "global",
        sensitivity: str = "normal",
        salience: float = 0.6,
        pinned: bool = False,
    ) -> int:
        content = self._block_text(content)
        if not content or self._filtered(content):
            return 0
        return self.store.upsert_core_block(
            role_id,
            label=label,
            content=content,
            user_id=user_id,
            salience=salience,
            pinned=pinned,
            sensitivity=sensitivity,
            meta={"source": "manual", "audience": audience},
            ts=self.now(),
        )

    def delete_block(self, block_id: int) -> None:
        self.store.delete_core_block(block_id)

    def pin(self, block_id: int, pinned: bool = True) -> None:
        self.store.set_core_block_pin(block_id, pinned)


def _date_text(ts: int) -> str:
    try:
        return _time.strftime("%Y-%m-%d", _time.localtime(int(ts)))
    except Exception:
        return ""
