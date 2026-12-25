"""人物卡 / 画像：关于「对方」的稳定印象。

对应 docs/M2_MEMORY.md §3.7。人物卡面向当前会话对象（私聊 peer / 群聊发言者），
由印记(imprint) + 特质(traits) + 权重(weight) 组成；群聊只使用 public 内容。
"""

from __future__ import annotations

import json
from typing import Any

from ..core.textutil import truncate, truncate_tokens
from .audience import (
    RecallContext,
    cfg_flag,
    cfg_float,
    cfg_int,
    cfg_str,
    decide_visibility,
    parse_umo,
)
from .store import MemoryStore, PersonCard, Portrait

PORTRAIT_SYSTEM = """你根据关于某人的长期记忆，写一段 120 字以内的稳定画像（性格、偏好、相处方式）。
只输出 JSON：{"summary":"画像文本","confidence":0.0-1.0}
要求：只写有证据支持的内容；不要写隐私细节；不要编造。"""


class PersonaMemory:
    def __init__(self, config: Any, db: Any, clock: Any, store: MemoryStore, provider: Any = None) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.provider = provider

    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _float(self, key: str, default: float = 0.0) -> float:
        return cfg_float(self.config, key, default)

    def _str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 权重
    def weight_for(self, role_id: str, user_id: str, *, now: int | None = None) -> float:
        """0–100 的人物分量（影响检索与人物卡排序）；随未更新时长半衰衰减。"""
        if not self._flag("persona_weight_enabled", True):
            return 0.0
        t = int(now if now is not None else self.now())
        card = self.store.get_persona_card(role_id, user_id)
        base = 0.0
        if card is not None:
            try:
                base = float(card.weight or 0.0)
            except Exception:
                base = 0.0
            # 权重衰减：距上次更新超过半衰期后按 0.5^(天数/半衰期) 衰减
            half_life = self._int("persona_weight_decay_half_life_days", 30)
            if half_life > 0 and base > 0:
                updated = int(card.updated_at or 0)
                age_days = max(0.0, (t - updated) / 86400.0) if updated else 0.0
                if age_days > 0:
                    base *= 0.5 ** (age_days / float(half_life))
        # 证据数加成
        try:
            row = self.db._one(
                "SELECT COUNT(*) AS c FROM memories WHERE role_id=? AND subject_user_id=? AND status='active'",
                (role_id, user_id),
            )
            n = int(row["c"]) if row else 0
        except Exception:
            n = 0
        base = max(base, min(100.0, n * 6.0))
        return max(0.0, min(100.0, base))

    # ------------------------------------------------------------------ 人物卡
    def card_for(self, role_id: str, user_id: str, ctx: RecallContext, *, now: int | None = None) -> PersonCard | None:
        """构建/读取人物卡（按可见性过滤敏感内容）。"""
        if not self._flag("persona_memory_enabled", True) or not user_id:
            return None
        t = int(now if now is not None else self.now())
        stored = self.store.get_persona_card(role_id, user_id)
        card = stored or PersonCard(role_id=role_id, user_id=user_id, weight=1.0, updated_at=t, created_at=t)
        # 从可见记忆/断言里提炼特质（群聊只取 public）
        rows = self.db._query(
            """SELECT content, kind, sensitivity, audience, origin_channel, cross_scene_safe
               FROM memories WHERE role_id=? AND subject_user_id=? AND status='active'
               ORDER BY salience DESC, importance DESC, id DESC LIMIT 40""",
            (role_id, user_id),
        )
        traits: list[str] = []
        max_items = max(1, self._int("persona_memory_max_items", 6))
        item_chars = max(8, self._int("persona_memory_max_item_chars", 90))
        for r in rows:
            aud = str(r["audience"] or "group")
            sens = str(r["sensitivity"] or "normal")
            if ctx.channel == "group":
                if sens in ("private", "secret") or aud == "private":
                    continue
                if aud == "user" and not bool(r["cross_scene_safe"]):
                    continue
            content = str(r["content"] or "").strip()
            if not content:
                continue
            item = truncate(content, item_chars)
            if item not in traits:
                traits.append(item)
            if len(traits) >= max_items:
                break
        keep_forever = self._flag("persona_imprint_keep_forever", True)
        if keep_forever and card.imprint and card.imprint not in traits:
            # 印记保护：始终置于特质首位，不被新特质挤出
            traits = [card.imprint] + traits[: max(0, max_items - 1)]
        card.traits = traits
        card.sensitivity = "normal" if ctx.channel == "group" else (stored.sensitivity if stored else "normal")
        # 印记：首次记住对方时生成，之后不覆盖
        if not card.imprint and traits:
            card.imprint = traits[0][:120]
        try:
            card.weight = self.weight_for(role_id, user_id, now=t)
        except Exception:
            pass
        return card

    def render(self, role_id: str, user_id: str, ctx: RecallContext, *, max_tokens: int = 300) -> str:
        if not self._flag("persona_memory_enabled", True) or not user_id:
            return ""
        card = self.card_for(role_id, user_id, ctx)
        if card is None:
            return ""
        max_items = max(1, self._int("persona_memory_max_items", 6))
        item_chars = max(8, self._int("persona_memory_max_item_chars", 90))
        max_chars = max(0, self._int("persona_memory_max_chars", 420))
        lines: list[str] = []
        if card.imprint:
            lines.append(f"你对对方的印象：{truncate(card.imprint, item_chars * 2)}")
        if card.traits:
            shown = [truncate(t, item_chars) for t in card.traits[:max_items]]
            lines.append("你记得关于对方的事：" + "；".join(shown))
        # 群常客（仅群聊）
        if ctx.channel == "group" and ctx.group_id and self._flag("group_regulars_enabled", True):
            regulars = self.group_regulars(role_id, ctx.group_id, limit=self._int("group_regulars_limit", 12))
            if regulars:
                lines.append("群里你比较熟的人：" + "、".join(regulars))
        if not lines:
            return ""
        text = "\n".join(lines)
        if max_chars > 0:
            text = truncate(text, max_chars)
        return truncate_tokens(text, max_tokens) if max_tokens > 0 else text

    def group_regulars(self, role_id: str, group_id: str, *, limit: int = 12) -> list[str]:
        members = self.store.group_members(role_id, group_id)
        if not members:
            return []
        ordered = sorted(
            members.items(),
            key=lambda kv: (int(kv[1].get("msg_count", 0) or 0), int(kv[1].get("last_seen", 0) or 0)),
            reverse=True,
        )
        out: list[str] = []
        for uid, info in ordered[: max(1, limit)]:
            name = str(info.get("nickname") or "").strip()
            if name:
                out.append(name)
            elif uid:
                out.append(str(uid))
        return out

    # ------------------------------------------------------------------ 吸收（把断言并入人物卡）
    def absorb(self, role_id: str, user_id: str, *, now: int | None = None) -> int:
        if not self._flag("persona_absorb_enabled", True) or not user_id:
            return 0
        t = int(now if now is not None else self.now())
        card = self.store.get_persona_card(role_id, user_id)
        if card is None:
            card = PersonCard(role_id=role_id, user_id=user_id, weight=1.0, updated_at=t, created_at=t)
        assertions = self.store.list_assertions(role_id, user_id=user_id, limit=30)
        max_items = max(1, self._int("persona_memory_max_items", 6))
        item_chars = max(8, self._int("persona_memory_max_item_chars", 90))
        added = 0
        for a in assertions:
            stmt = truncate(str(a.statement or "").strip(), item_chars)
            if not stmt:
                continue
            if stmt not in card.traits:
                card.traits.append(stmt)
                added += 1
        if self._flag("persona_imprint_keep_forever", True) and card.imprint:
            if card.imprint not in card.traits:
                card.traits = [card.imprint] + card.traits
        card.traits = card.traits[:max_items]
        if not card.imprint and card.traits:
            card.imprint = card.traits[0][:120]
        card.weight = self.weight_for(role_id, user_id, now=t)
        card.updated_at = t
        self.store.save_persona_card(card)
        return added

    # ------------------------------------------------------------------ 画像（LLM）
    def _day_meta(self, role_id: str, user_id: str, day_key: str) -> dict[str, Any]:
        raw = self.db.get_meta(f"memory.portrait_day.{role_id}:{user_id}", {}) or {}
        meta = dict(raw) if isinstance(raw, dict) else {}
        if meta.get("day") != day_key:
            meta = {"day": day_key, "attempts": 0, "success": 0}
        meta.setdefault("attempts", 0)
        meta.setdefault("success", 0)
        return meta

    def should_update_portrait(self, role_id: str, user_id: str, now: int | None = None) -> bool:
        if not self._flag("portrait_enabled", True) or self.provider is None:
            return False
        t = int(now if now is not None else self.now())
        hour = self.clock.hour(t) if hasattr(self.clock, "hour") else 0
        start = self._int("portrait_update_window_start_hour", 3)
        end = self._int("portrait_update_window_end_hour", 5)
        if start != end and not _in_window(hour, start, end):
            return False
        day_key = self.clock.day_key(t) if hasattr(self.clock, "day_key") else str(t // 86400)
        meta = self._day_meta(role_id, user_id, day_key)
        if int(meta.get("attempts", 0)) >= self._int("portrait_daily_attempt_limit", 6):
            return False
        return int(meta.get("success", 0)) < self._int("portrait_daily_success_limit", 3)

    async def update_portrait(self, role_id: str, user_id: str, umo: str = "", *, now: int | None = None) -> dict[str, Any]:
        if not self.should_update_portrait(role_id, user_id, now):
            return {"ok": False, "reason": "SKIPPED"}
        t = int(now if now is not None else self.now())
        day_key = self.clock.day_key(t) if hasattr(self.clock, "day_key") else str(t // 86400)
        meta = self._day_meta(role_id, user_id, day_key)
        meta["attempts"] = int(meta.get("attempts", 0)) + 1
        self.db.set_meta(f"memory.portrait_day.{role_id}:{user_id}", meta)
        rows = self.db._query(
            "SELECT content FROM memories WHERE role_id=? AND subject_user_id=? AND status='active' ORDER BY salience DESC LIMIT 20",
            (role_id, user_id),
        )
        if len(rows) < self._int("portrait_min_evidence", 2):
            return {"ok": False, "reason": "NOT_ENOUGH_EVIDENCE"}
        prompt = "关于此人的记忆：\n" + "\n".join(f"- {r['content']}" for r in rows)
        res = await self.provider.chat(
            prompt,
            system_prompt=PORTRAIT_SYSTEM,
            umo=umo,
            provider_name=self._str("memory_llm_provider_id", ""),
            purpose="portrait",
        )
        if not getattr(res, "ok", False):
            return {"ok": False, "reason": "LLM_FAILED"}
        from ..core.provider import parse_json_object

        data = parse_json_object(getattr(res, "text", "")) or {}
        summary = str(data.get("summary") or "").strip()[:600]
        if not summary:
            return {"ok": False, "reason": "EMPTY"}
        try:
            conf = float(data.get("confidence", 0.6))
        except Exception:
            conf = 0.6
        old = self.store.get_portrait(role_id, user_id)
        portrait = Portrait(
            role_id=role_id,
            user_id=user_id,
            summary=summary,
            confidence=max(0.0, min(1.0, conf)),
            evidence_count=len(rows),
            updated_at=t,
            sensitivity="normal",
            meta={"source": "llm", "inferred": True},
        )
        self.store.save_portrait(portrait)
        meta["success"] = int(meta.get("success", 0)) + 1
        self.db.set_meta(f"memory.portrait_day.{role_id}:{user_id}", meta)
        return {"ok": True, "summary": summary, "confidence": portrait.confidence}

    def portrait_line(self, role_id: str, user_id: str, *, ctx: RecallContext | None = None, now: int | None = None) -> str:
        """画像注入文本：置信门槛 + 推断新鲜度 + 群聊屏蔽 private/secret。"""
        if not self._flag("portrait_enabled", True) or not user_id:
            return ""
        p = self.store.get_portrait(role_id, user_id)
        if p is None:
            return ""
        t = int(now if now is not None else self.now())
        # 配置为 0–1 小数（默认 0.75）；兼容旧的 0–100 百分比写法
        threshold = self._float("portrait_usage_min_confidence", 0.75)
        if threshold > 1.0:
            threshold = threshold / 100.0
        threshold = max(0.0, min(1.0, threshold))
        if float(p.confidence or 0) < threshold:
            return ""
        # 群聊里不注入 private/secret 画像
        if ctx is not None and getattr(ctx, "channel", "") == "group":
            if str(p.sensitivity or "normal") in ("private", "secret"):
                return ""
        # 推断画像的新鲜度：超过 N 天不再注入
        meta = p.meta if isinstance(p.meta, dict) else {}
        fresh_days = self._int("portrait_inferred_freshness_days", 90)
        if meta.get("inferred") and fresh_days > 0:
            updated = int(p.updated_at or 0)
            if updated > 0 and (t - updated) > fresh_days * 86400:
                return ""
        text = f"你对对方的整体印象：{p.summary}"
        max_chars = max(0, self._int("persona_memory_max_chars", 420))
        if max_chars > 0:
            text = truncate(text, max_chars)
        return text


def _in_window(hour: int, start: int, end: int) -> bool:
    if start <= end:
        return start <= hour < end
    return hour >= start or hour < end
