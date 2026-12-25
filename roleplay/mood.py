"""情绪：规则即时变化 + 批量 LLM 微调 + 随时间衰减 + 情绪标签。"""

from __future__ import annotations

import logging
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import Relation
from ..core.provider import Provider
from ..core.provider import parse_json_object
from .state import (
    INSULT_WORDS,
    NEGATIVE_WORDS,
    POSITIVE_WORDS,
    clamp,
    mood_tag,
)

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

MOOD_PROMPT = """你是角色情绪分析器。根据下面这轮对话，判断角色情绪与关系的变化。
只输出 JSON：{{"mood_delta": -10到10的整数, "affinity_delta": -2到2的小数, "reason": "不超过20字的中文原因"}}
规则：对方友善/亲近→正向；对方冷淡/冒犯→负向；普通闲聊→0。不要输出任何其他内容。
角色当前心情：{mood_tag}；当前好感阶段：{stage}。
对话：
{conversation}
"""


class MoodManager:
    """情绪与关系变化的规则/LLM 混合更新。"""

    def __init__(
        self,
        config: Config,
        db: Database,
        clock: Clock,
        provider: Provider | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.provider = provider

    # ------------------------------------------------------------------ 规则层
    def rule_delta(self, user_text: str, bot_text: str = "", *, is_group: bool = False) -> tuple[float, str]:
        """根据关键词估计本轮情绪变化（在 state 规则更新之外，只做情绪基调）。"""
        if not self.config.get_bool("mood_enabled", True):
            return 0.0, ""
        if is_group and not self.config.get_bool("mood_enabled_in_group", False):
            return 0.0, ""
        text = (user_text or "").strip()
        if not text:
            return 0.0, ""
        sensitivity = self.config.get_float("mood_sensitivity", 60.0) / 60.0
        pos = sum(1 for w in POSITIVE_WORDS if w in text)
        neg = sum(1 for w in NEGATIVE_WORDS if w in text)
        insult = sum(1 for w in INSULT_WORDS if w in text)
        delta = 0.0
        reason = ""
        if pos and not neg:
            delta = min(pos, 3) * 2.0 * sensitivity
            reason = "对方说了让人开心的话"
        elif neg and not pos:
            delta = -min(neg, 3) * 2.5 * sensitivity
            reason = "对方的话让人不太舒服"
        if insult and neg:
            delta -= 2.0 * sensitivity
            reason = "对方在冒犯你"
        # 问句、长消息轻微提神
        if "?" in text or "？" in text:
            delta += 0.5 * sensitivity
        if len(text) >= 30 and delta >= 0:
            delta += 0.5 * sensitivity
        return round(clamp(delta, -10.0, 10.0), 2), reason

    def apply_rule(
        self,
        rel: Relation,
        user_text: str,
        bot_text: str = "",
        now: int | None = None,
        *,
        is_group: bool = False,
    ) -> float:
        delta, reason = self.rule_delta(user_text, bot_text, is_group=is_group)
        if not delta:
            return 0.0
        ts = int(now if now is not None else self.clock.ts())
        rel.mood = clamp(rel.mood + delta, -100.0, 100.0)
        if self.config.get_bool("mood_log_enabled", True):
            self.db.add_mood_log(rel.role_id, rel.user_id, delta, reason, ts)
        return delta

    # ------------------------------------------------------------------ LLM 批量
    def should_llm(self, role_id: str, user_id: str, is_group: bool) -> bool:
        if not self.config.get_bool("mood_enabled", True):
            return False
        if not self.config.get_bool("mood_use_llm_for_delta", True):
            return False
        if is_group and not self.config.get_bool("mood_enabled_in_group", False):
            return False
        if self.provider is None:
            return False
        key = f"mood_pending:{role_id}:{user_id}"
        pending = int(self.db.get_meta(key, 0) or 0) + 1
        threshold = self.config.get_int(
            "mood_group_llm_interval_messages", 20
        ) if is_group else self.config.get_int("mood_llm_interval_messages", 4)
        threshold = max(1, threshold)
        if pending >= threshold:
            self.db.set_meta(key, 0)
            return True
        self.db.set_meta(key, pending)
        return False

    async def apply_llm(
        self,
        rel: Relation,
        conversation: str,
        umo: str = "",
        is_group: bool = False,
    ) -> dict[str, Any]:
        """调用 LLM 做一次情绪微调；失败静默返回。"""
        if self.provider is None or not self.config.get_bool("mood_use_llm_for_delta", True):
            return {}
        text = conversation.strip()
        if not text:
            return {}
        max_chars = self.config.get_int("mood_llm_message_chars", 300)
        if max_chars > 0 and len(text) > max_chars * 4:
            text = text[-(max_chars * 4):]
        batch_max = self.config.get_int("mood_llm_batch_max", 10)
        if batch_max > 0:
            lines = text.splitlines()
            if len(lines) > batch_max:
                text = "\n".join(lines[-batch_max:])
        prompt = MOOD_PROMPT.format(
            mood_tag=mood_tag(rel.mood),
            stage=rel.relation_stage,
            conversation=text,
        )
        res = await self.provider.chat(
            prompt,
            umo=umo,
            purpose="mood",
            provider_name=self.config.get_str("life_llm_provider_id").strip(),
        )
        if not res.ok:
            return {}
        data = parse_json_object(res.text)
        if not data:
            return {}
        try:
            raw_mood = float(data.get("mood_delta", 0) or 0)
            raw_aff = float(data.get("affinity_delta", 0) or 0)
        except (TypeError, ValueError):
            return {}
        sensitivity = clamp(self.config.get_float("mood_sensitivity", 60.0) / 60.0, 0.2, 2.0)
        d_mood = clamp(raw_mood * sensitivity, -10.0, 10.0)
        cap = self.config.get_float("mood_affection_delta_cap", 2.0) or 2.0
        d_aff = clamp(raw_aff, -cap, cap)
        if not self.config.get_bool("enable_affection", True):
            d_aff = 0.0
        if is_group:
            d_mood *= 0.5
            d_aff *= 0.5
        reason = str(data.get("reason", "") or "")[:40]
        ts = self.clock.ts()
        if d_mood:
            rel.mood = clamp(rel.mood + d_mood, -100.0, 100.0)
            if self.config.get_bool("mood_log_enabled", True):
                self.db.add_mood_log(rel.role_id, rel.user_id, d_mood, reason or "llm", ts)
        if d_aff:
            rel.affinity = clamp(rel.affinity + d_aff, 0.0, 100.0)
        return {"mood_delta": d_mood, "affinity_delta": d_aff, "reason": reason}

    # ------------------------------------------------------------------ 衰减与描述
    def decay(self, rel: Relation, now: int | None = None) -> float:
        """情绪向平静回落：每 mood_decay_hours 小时回落 10%。"""
        if not self.config.get_bool("mood_enabled", True):
            return 0.0
        ts = int(now if now is not None else self.clock.ts())
        hours = self.config.get_float("mood_decay_hours", 6.0) or 6.0
        last = rel.last_talk_at or rel.updated_at or ts
        elapsed = max(0.0, (ts - last) / 3600.0)
        if elapsed < hours or abs(rel.mood) < 0.5:
            return 0.0
        steps = elapsed / hours
        new_mood = rel.mood * (0.9 ** steps)
        if abs(new_mood - rel.mood) < 0.05:
            new_mood = 0.0 if abs(rel.mood) < 5 else new_mood
        delta = new_mood - rel.mood
        rel.mood = clamp(new_mood, -100.0, 100.0)
        return round(delta, 3)

    def tag(self, rel: Relation) -> str:
        if not self.config.get_bool("mood_tag_enabled", True):
            return ""
        return mood_tag(rel.mood)

    def tone_style(self, rel: Relation) -> str:
        """先把心情翻译成语气倾向，给角色一个可执行的说话基调。"""
        if rel.mood >= 60:
            return "你会更主动一些，愿意多聊几句，语气热络。"
        if rel.mood >= 20:
            return "语气自然放松，愿意接话。"
        if rel.mood > -20:
            return "语气平和，正常聊。"
        if rel.mood > -60:
            return "回复会偏简短，带点敷衍。"
        return "不太想理人，能少说就少说。"

    def describe(self, rel: Relation) -> str:
        if not self.config.get_bool("mood_enabled", True):
            return ""
        tag = self.tag(rel)
        if not tag:
            return ""
        extra = ""
        if rel.aggression >= 70:
            extra = "，而且有点烦躁"
        elif rel.aggression >= 45:
            extra = "，带着点小脾气"
        if rel.mood > 20:
            extra = "，情绪很积极"
        tone = self.tone_style(rel)
        lines = [f"你现在的心情：{tag}{extra}。"]
        if tone:
            lines.append(tone)
        return "\n".join(lines)
