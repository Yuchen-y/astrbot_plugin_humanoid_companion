"""关系与状态：好感/信任/亲密/libido/攻击性/情绪/精力/社交能量/淫乱度/恶堕。

规则即时更新（关键词、负向连击、单次上限、回温）+ 数值带描述（不暴露内部数字）。
"""

from __future__ import annotations

import logging
import random
import re
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import Relation
from .persona import Persona, stage_for

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

# 关键词表（规则层，LLM 批量更新在 mood.py）
POSITIVE_WORDS = (
    "谢谢", "感谢", "喜欢你", "爱你", "想你", "抱抱", "亲亲", "贴贴", "可爱", "好棒", "真棒",
    "厉害", "辛苦了", "晚安", "早安", "哈哈", "开心", "高兴", "太好了", "么么", "宝贝",
    "乖", "摸摸", "加油", "想你啦", "好想你", "最喜欢",
)
NEGATIVE_WORDS = (
    "讨厌", "烦人", "滚", "闭嘴", "笨蛋", "傻", "蠢", "垃圾", "恶心", "生气", "愤怒",
    "不理你", "别烦我", "走开", "去死", "废物", "神经病", "难过", "伤心", "委屈", "哭",
)
INSULT_WORDS = ("滚", "闭嘴", "去死", "废物", "神经病", "垃圾", "恶心")
PERSONAL_WORDS = ("我", "我的", "今天", "昨天", "明天", "最近", "其实", "因为", "觉得", "希望")
THANKS_WORDS = ("谢谢", "感谢", "辛苦了", "麻烦你")
LEWD_STRONG_DEFAULT = ("色色", "涩涩", "做爱", "上床", "裸", "脱", "亲我", "摸", "舔", "c我", "涩图")
LEWD_WEAK_DEFAULT = ("抱", "亲", "贴", "想你了", "一起睡", "腿", "胸", "腰", "身材", "好看")

MOOD_TAGS: list[tuple[float, str]] = [
    (50.0, "很开心"),
    (20.0, "心情不错"),
    (-20.0, "平静"),
    (-50.0, "有点低落"),
    (-101.0, "心情很糟"),
]

FIELD_LIMITS: dict[str, tuple[float, float]] = {
    "affinity": (0.0, 100.0),
    "trust": (0.0, 100.0),
    "intimacy": (0.0, 100.0),
    "libido": (0.0, 100.0),
    "aggression": (0.0, 100.0),
    "mood": (-100.0, 100.0),
    "energy": (0.0, 100.0),
    "social_energy": (0.0, 100.0),
    "lewdness": (0.0, 100.0),
    "depravity": (0.0, 100.0),
}

STATE_FIELDS = tuple(FIELD_LIMITS.keys())


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def mood_tag(mood: float) -> str:
    for threshold, tag in MOOD_TAGS:
        if float(mood) >= threshold:
            return tag
    return "平静"


def energy_band(energy: float) -> str:
    if energy < 20:
        return "很累"
    if energy < 40:
        return "有点累"
    if energy < 70:
        return "还行"
    return "精神不错"


def social_band(value: float) -> str:
    if value < 15:
        return "不太想说话"
    if value < 40:
        return "有点社交疲惫"
    if value < 70:
        return "正常"
    return "很想聊天"


def affinity_band(value: float) -> str:
    return stage_for(value)


def trust_band(value: float) -> str:
    if value < 20:
        return "戒备"
    if value < 40:
        return "半信半疑"
    if value < 60:
        return "信任"
    return "很信任"


def lewd_band(value: float) -> str:
    if value < 20:
        return "没什么感觉"
    if value < 50:
        return "有点在意"
    if value < 75:
        return "被撩到了"
    return "很想要"


def depravity_band(value: float) -> str:
    if value >= 70:
        return "堕落感很重"
    if value >= 30:
        return "有点堕落感"
    if value > 0:
        return "轻微堕落感"
    return ""


def _contains(text: str, words: tuple[str, ...]) -> int:
    return sum(1 for w in words if w and w in text)


class StateManager:
    """关系的创建、读取、规则更新、衰减与描述。"""

    def __init__(self, config: Config, db: Database, clock: Clock) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ 创建/读取
    def get_or_create(self, role_id: str, user_id: str) -> Relation:
        rel = self.db.get_relation(role_id, str(user_id))
        if rel is not None:
            return rel
        rel = Relation(
            role_id=role_id,
            user_id=str(user_id),
            affinity=self.config.get_float("initial_affection", 65.0),
            trust=self.config.get_float("initial_trust", 30.0),
            intimacy=0.0,
            libido=self.config.get_float("initial_libido", 34.0),
            aggression=self.config.get_float("initial_aggression", 28.0),
            mood=0.0,
            energy=self.config.get_float("initial_energy", 80.0),
            social_energy=self.config.get_float("initial_social_energy", 100.0),
            lewdness=self.config.get_float("initial_lewdness", 20.0),
            depravity=self.config.get_float("initial_depravity", 0.0),
            relation_stage=stage_for(self.config.get_float("initial_affection", 65.0)),
            updated_at=self.clock.ts(),
        )
        self.db.save_relation(rel)
        return rel

    def save(self, rel: Relation) -> None:
        rel.relation_stage = stage_for(rel.affinity)
        rel.updated_at = self.clock.ts()
        self.db.save_relation(rel)

    def set_field(self, rel: Relation, field: str, value: Any) -> bool:
        if field not in FIELD_LIMITS:
            return False
        lo, hi = FIELD_LIMITS[field]
        try:
            val = float(value)
        except (TypeError, ValueError):
            return False
        setattr(rel, field, clamp(val, lo, hi))
        rel.relation_stage = stage_for(rel.affinity)
        self.save(rel)
        return True

    # ------------------------------------------------------------------ 规则更新
    def _lewd_words(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        strong = self.config.get_list("lewd_strong_keywords")
        weak = self.config.get_list("lewd_weak_keywords")
        return (tuple(strong) or LEWD_STRONG_DEFAULT, tuple(weak) or LEWD_WEAK_DEFAULT)

    def lewd_explicit(self, text: str, *, long_channel: bool = True) -> bool:
        """色情内容判定（lili 三通道）：强词 / 弱词扎堆 / 长回复保底。"""
        body = (text or "").strip()
        if not body:
            return False
        strong_words, weak_words = self._lewd_words()
        s_hits = _contains(body, strong_words)
        w_hits = _contains(body, weak_words)
        if s_hits >= 1:
            return True
        min_weak = self.config.get_int("lewd_weak_keyword_min", 3)
        min_chars = self.config.get_int("lewd_weak_min_chars", 10)
        if w_hits >= min_weak and len(body) >= min_chars:
            return True
        long_chars = self.config.get_int("lewd_long_reply_chars", 100)
        if long_channel and long_chars > 0 and len(body) > long_chars and (s_hits + w_hits) >= 1:
            return True
        return False

    def emotion_scale(self, rel: Relation) -> float:
        """把 mood(-100..100) 映射到 lili 的 emotion(0..100) 刻度。"""
        return clamp((rel.mood + 100.0) / 2.0, 0.0, 100.0)

    def apply_rules(
        self,
        rel: Relation,
        user_text: str,
        bot_text: str = "",
        is_group: bool = False,
        now: int | None = None,
    ) -> dict[str, float]:
        """根据关键词做即时状态更新，返回实际增量。"""
        ts = int(now if now is not None else self.clock.ts())
        text = (user_text or "").strip()
        deltas: dict[str, float] = {}
        if not text:
            return deltas

        cap = self.config.get_float("mood_affection_delta_cap", 2.0) or 2.0
        affection_enabled = self.config.get_bool("enable_affection", True)
        lewd_enabled = self.config.get_bool("enable_lewdness", True)
        pos = _contains(text, POSITIVE_WORDS)
        neg = _contains(text, NEGATIVE_WORDS)
        insult = _contains(text, INSULT_WORDS)
        personal = _contains(text, PERSONAL_WORDS)
        thanks = _contains(text, THANKS_WORDS)

        # 负向连击：连续负面消息达到阈值后，软化本次负向影响（情绪稳定机制）
        streak_key = f"neg_streak:{rel.role_id}:{rel.user_id}"
        streak = int(self.db.get_meta(streak_key, 0) or 0)
        required = max(1, self.config.get_int("mood_negative_streak_required", 2))
        softening = self.config.get_bool("mood_negative_softening", True)

        def _scale(v: float) -> float:
            if neg > pos and softening and streak >= required:
                return v * 0.5
            return v

        d_aff = 0.0
        d_trust = 0.0
        d_agg = 0.0
        d_mood = 0.0
        d_libido = 0.0
        d_lewd = 0.0
        d_dep = 0.0

        if pos:
            d_aff += 0.4 * min(pos, 2)
            d_mood += 3.0 * min(pos, 2)
            d_trust += 0.2
        if thanks:
            d_aff += 0.3
            d_trust += 0.2
        if neg:
            d_aff -= _scale(0.6 * min(neg, 2))
            d_mood -= _scale(4.0 * min(neg, 2))
            d_agg += _scale(0.8 * min(neg, 2))
            if insult:
                d_trust -= _scale(0.6)
        if personal and not neg:
            d_trust += 0.25
            d_aff += 0.15
        if insult:
            d_agg += 0.5

        if not affection_enabled:
            d_aff = 0.0

        # 回温加成：刚从负面里缓过来
        recovery = self.config.get_bool("mood_recovery_bonus", True)
        if recovery and pos and not neg and streak >= required:
            d_aff += 0.3
            d_mood += 2.0

        # 淫乱度 / 恶堕（数值通道只看 enable_lewdness；内容通道 allow_erotic_content 见 describe 的内容限制）
        if lewd_enabled:
            strong_words, weak_words = self._lewd_words()
            s_hits = _contains(text, strong_words)
            w_hits = _contains(text, weak_words)
            min_weak = self.config.get_int("lewd_weak_keyword_min", 3)
            min_chars = self.config.get_int("lewd_weak_min_chars", 10)
            if s_hits:
                d_lewd += 1.0 * min(s_hits, 2)
                d_libido += 1.5 * min(s_hits, 2)
                if rel.lewdness >= 60:
                    d_dep += 0.5
            elif w_hits >= min_weak and len(text) >= min_chars:
                d_lewd += 0.4
                d_libido += 0.6
            # 回复侧三通道 + 情绪闸 + 随机增量（lili 规则）
            if bot_text and self.lewd_explicit(bot_text):
                if self.emotion_scale(rel) >= 40.0:
                    d_lewd += float(random.randint(1, 5))
                    d_dep += float(random.randint(1, 5))

        # 单次好感变化上限
        d_aff = clamp(d_aff, -cap, cap)
        # 群聊里情绪/关系变化减半
        if is_group:
            d_aff *= 0.5
            d_mood *= 0.5
            d_trust *= 0.5

        # 应用
        if d_aff:
            rel.affinity = clamp(rel.affinity + d_aff, 0, 100)
            deltas["affinity"] = round(d_aff, 3)
        if d_trust:
            rel.trust = clamp(rel.trust + d_trust, 0, 100)
            deltas["trust"] = round(d_trust, 3)
        if d_agg:
            rel.aggression = clamp(rel.aggression + d_agg, 0, 100)
            deltas["aggression"] = round(d_agg, 3)
        if d_mood:
            rel.mood = clamp(rel.mood + d_mood, -100, 100)
            deltas["mood"] = round(d_mood, 3)
        if d_libido:
            rel.libido = clamp(rel.libido + d_libido, 0, 100)
            deltas["libido"] = round(d_libido, 3)
        if d_lewd:
            rel.lewdness = clamp(rel.lewdness + d_lewd, 0, 100)
            deltas["lewdness"] = round(d_lewd, 3)
        if d_dep:
            rel.depravity = clamp(rel.depravity + d_dep, 0, 100)
            deltas["depravity"] = round(d_dep, 3)
        # 满 100 归零（lili：淫乱度到顶后清空淫乱度/恶堕值）
        if lewd_enabled and rel.lewdness >= 100.0:
            prev_lewd = rel.lewdness - (deltas.get("lewdness", 0.0) or 0.0)
            prev_dep = rel.depravity - (deltas.get("depravity", 0.0) or 0.0)
            rel.lewdness = 0.0
            rel.depravity = 0.0
            deltas["lewdness"] = round(-prev_lewd, 3)
            deltas["depravity"] = round(-prev_dep, 3)

        # 负向连击计数
        if neg > pos:
            streak += 1
        elif pos:
            streak = 0
        self.db.set_meta(streak_key, streak)

        # 互动时间与冷却
        rel.last_talk_at = ts
        if bot_text:
            rel.no_reply_streak = 0
        if self.config.get_bool("cooling_enabled"):
            threshold = self.config.get_float("cooling_affection", 10.0)
            if rel.affinity < threshold:
                rel.cooling_until = ts + self.config.get_int("cooling_minutes", 15) * 60
        rel.relation_stage = stage_for(rel.affinity)
        return deltas

    # ------------------------------------------------------------------ 精力 / 社交能量
    def tick(self, rel: Relation, now: int | None = None, asleep: bool = False) -> dict[str, float]:
        """按时间推进精力与社交能量（惰性结算）。"""
        ts = int(now if now is not None else self.clock.ts())
        deltas: dict[str, float] = {}
        last = rel.updated_at or ts
        elapsed_min = max(0.0, (ts - last) / 60.0)
        if elapsed_min <= 0:
            return deltas

        max_energy = self.config.get_float("max_energy", 100.0) or 100.0
        if self.config.get_bool("energy_natural_recovery", True):
            rate = self.config.get_float("energy_natural_recovery_per_minute", 0.15)
            multipliers = self.config.get_list("energy_recovery_phase_multipliers") or ["0.5", "1", "1.6", "1.9", "2", "1.1", "0.9", "0.7"]
            idx = self.clock.phase_index(self.clock.from_ts(ts).hour)
            try:
                mult = float(multipliers[idx])
            except Exception:
                mult = 1.0
            if asleep:
                mult = max(mult, 1.5)
            gain = rate * elapsed_min * mult
            decay = 0.0 if asleep else self.config.get_float("energy_decay_rate", 0.5) * (elapsed_min / 60.0)
            new_energy = clamp(rel.energy + gain - decay, 0, max_energy)
            if abs(new_energy - rel.energy) > 1e-6:
                deltas["energy"] = round(new_energy - rel.energy, 3)
                rel.energy = new_energy

        if self.config.get_bool("social_energy_enabled", True):
            rate_s = self.config.get_float("social_energy_recovery_per_minute", 3.0)
            reset_hour = self.config.get_int("social_energy_reset_hour", 0)
            if self._crossed_hour(last, ts, reset_hour):
                new_s = 100.0
            else:
                new_s = clamp(rel.social_energy + rate_s * elapsed_min, 0, 100)
            if abs(new_s - rel.social_energy) > 1e-6:
                deltas["social_energy"] = round(new_s - rel.social_energy, 3)
                rel.social_energy = new_s

        if deltas:
            rel.updated_at = ts
        return deltas

    def _crossed_hour(self, last_ts: int, now_ts: int, hour: int) -> bool:
        if now_ts - last_ts >= 86400:
            return True
        try:
            d1 = self.clock.from_ts(last_ts)
            d2 = self.clock.from_ts(now_ts)
        except Exception:
            return False
        if d1.date() == d2.date():
            return False
        boundary = d2.replace(hour=int(hour) % 24, minute=0, second=0, microsecond=0)
        return last_ts < boundary.timestamp() <= now_ts

    def consume_message(self, rel: Relation, now: int | None = None) -> None:
        ts = int(now if now is not None else self.clock.ts())
        rel.energy = clamp(rel.energy - self.config.get_float("energy_consumption_per_msg", 0.04), 0, 100)
        if self.config.get_bool("social_energy_enabled", True):
            rel.social_energy = clamp(
                rel.social_energy - self.config.get_float("social_energy_consumption_per_msg", 0.1), 0, 100
            )
        rel.updated_at = ts

    # ------------------------------------------------------------------ 描述
    def describe(self, rel: Relation, now: int | None = None) -> str:
        """关系/状态描述（注入用，定性、不含分数）。"""
        ts = int(now if now is not None else self.clock.ts())
        lines: list[str] = []
        lines.append(
            f"你和对方的关系：{stage_for(rel.affinity)}；你对对方的信任感：{trust_band(rel.trust)}。"
        )
        lines.append(f"你现在的心情：{mood_tag(rel.mood)}；精力：{energy_band(rel.energy)}；社交意愿：{social_band(rel.social_energy)}。")
        if self.config.get_bool("enable_lewdness", True):
            if rel.lewdness >= 20 or rel.depravity > 0:
                line = f"亲密氛围：{lewd_band(rel.lewdness)}"
                dep = depravity_band(rel.depravity)
                if dep:
                    line += f"；{dep}"
                lines.append(line + "。")
        if self.is_content_restricted(rel):
            lines.append("【内容限制】禁止回复任何色情内容。")
        if self.maybe_stutter(rel, ts):
            lines.append("说话有点结巴。")
        if rel.cooling_until and ts < rel.cooling_until:
            lines.append("你正在冷静期，语气会偏冷，不太想主动。")
        return "\n".join(lines)

    def is_content_restricted(self, rel: Relation) -> bool:
        """内容限制：allow_erotic_content 关闭且对方不在不受制约名单。"""
        return not Persona(self.config).erotic_content_allowed(rel.user_id)

    def maybe_stutter(self, rel: Relation, now: int | None = None) -> bool:
        """口吃（lili stutter_probability）：每人每天最多一次，用 db meta 记日期。"""
        try:
            prob = self.config.get_float("stutter_probability", 0.3)
        except Exception:
            prob = 0.3
        if prob <= 0:
            return False
        ts = int(now if now is not None else self.clock.ts())
        try:
            day = self.clock.from_ts(ts).date().isoformat()
        except Exception:
            return False
        key = f"stutter_day:{rel.role_id}:{rel.user_id}"
        if str(self.db.get_meta(key, "") or "") == day:
            return False
        if random.random() >= prob:
            return False
        self.db.set_meta(key, day)
        return True

    def is_cooling(self, rel: Relation, now: int | None = None) -> bool:
        ts = int(now if now is not None else self.clock.ts())
        return bool(rel.cooling_until and ts < rel.cooling_until)

    def summary(self, rel: Relation) -> dict[str, Any]:
        return {
            "user_id": rel.user_id,
            "stage": stage_for(rel.affinity),
            "affinity": round(rel.affinity, 1),
            "trust": round(rel.trust, 1),
            "intimacy": round(rel.intimacy, 1),
            "libido": round(rel.libido, 1),
            "aggression": round(rel.aggression, 1),
            "mood": round(rel.mood, 1),
            "energy": round(rel.energy, 1),
            "social_energy": round(rel.social_energy, 1),
            "lewdness": round(rel.lewdness, 1),
            "depravity": round(rel.depravity, 1),
            "cooling": self.is_cooling(rel),
            "last_talk_at": rel.last_talk_at,
        }
