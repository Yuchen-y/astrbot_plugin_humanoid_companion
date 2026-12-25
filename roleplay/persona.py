"""角色卡：人设字段、稳定系统提示词、关系阶段、初始数值、特殊名单。"""

from __future__ import annotations

import hashlib
from typing import Any

from ..core.config import Config
from ..core.textutil import fingerprint

# 与 lili_state 同名同义的中文字段，迁移零成本
PERSONA_FIELDS: list[tuple[str, str]] = [
    ("persona_core", "核心设定"),
    ("persona_personality", "性格"),
    ("persona_interests", "兴趣"),
    ("persona_oral_habits", "口癖"),
    ("persona_taboos", "禁忌"),
    ("persona_background", "背景"),
    ("persona_style_extra", "补充风格"),
    ("persona_emotion_rules", "情绪规则"),
    ("persona_time_rules", "时间规则"),
    ("persona_interaction_styles", "互动风格"),
    ("persona_memory_rules", "记忆规则"),
]

STAGE_THRESHOLDS: list[tuple[float, str]] = [
    (80.0, "恋人"),
    (60.0, "暧昧"),
    (40.0, "亲近"),
    (20.0, "熟悉"),
    (0.0, "陌生"),
]

STAGE_DESC: dict[str, str] = {
    "陌生": "你们还不太熟，你保持着基本的礼貌和距离感。",
    "熟悉": "你们已经认识，说话比较自然，偶尔会开点玩笑。",
    "亲近": "你们关系不错，你愿意主动分享和关心对方。",
    "暧昧": "你们之间有些暧昧的气氛，你会更在意对方的反应。",
    "恋人": "你们像恋人一样亲密，你对他有很深的依赖和占有欲。",
}

INITIAL_KEYS = (
    "initial_affection",
    "initial_trust",
    "initial_libido",
    "initial_aggression",
    "initial_energy",
    "initial_social_energy",
    "initial_lewdness",
    "initial_depravity",
)


def stage_for(affinity: float) -> str:
    for threshold, name in STAGE_THRESHOLDS:
        if float(affinity) >= threshold:
            return name
    return "陌生"


class Persona:
    """从 Config 读取角色卡，生成稳定系统提示词与初始关系值。"""

    def __init__(self, config: Config) -> None:
        self.config = config

    # ------------------------------------------------------------------ 基本信息
    def name(self, fallback: str = "她") -> str:
        return self.config.get_str("bot_name").strip() or fallback

    def fields(self) -> dict[str, str]:
        return {key: self.config.get_text(key).strip() for key, _ in PERSONA_FIELDS}

    def field_label(self, key: str) -> str:
        for k, label in PERSONA_FIELDS:
            if k == key:
                return label
        return key

    def get_field(self, key: str) -> str:
        return self.config.get_text(key).strip()

    def set_field(self, key: str, value: str) -> bool:
        if key not in {k for k, _ in PERSONA_FIELDS} and key not in ("reply_rules", "bot_name"):
            return False
        self.config.set(key, value)
        self.config.save()
        return True

    # ------------------------------------------------------------------ 稳定块
    def system_prompt(self) -> str:
        """角色卡 + 回复规则（稳定块，写进 system_prompt，内容不变则前缀缓存命中）。"""
        parts: list[str] = []
        name = self.name()
        core_lines: list[str] = []
        for key, label in PERSONA_FIELDS:
            val = self.get_field(key)
            if not val:
                continue
            if key == "persona_core":
                core_lines.append(val)
            else:
                core_lines.append(f"{label}：{val}")
        reply_rules = self.config.get_text("reply_rules").strip()
        if not core_lines and not reply_rules:
            return ""
        parts.append("【角色设定】")
        parts.append(f"你是{name}。请始终以这个角色的身份、语气和视角说话，不要提及自己是 AI 或模型。")
        parts.extend(core_lines)
        if reply_rules:
            parts.append("【回复规则】")
            parts.append(reply_rules)
        parts.append("【表达要求】用自然的口语回复，像真人聊天一样简短、有情绪；不要使用旁白或括号动作描写，除非角色设定要求。")
        return "\n".join(parts)

    def stable_hash(self) -> str:
        return fingerprint(self.system_prompt())[:16]

    # ------------------------------------------------------------------ 数值与名单
    def initial_values(self) -> dict[str, float]:
        return {key: self.config.get_float(key, 0.0) for key in INITIAL_KEYS}

    def lewd_enabled(self) -> bool:
        return self.config.get_bool("allow_erotic_content") and self.config.get_bool("enable_lewdness")

    def lewd_keywords(self) -> tuple[list[str], list[str]]:
        strong = self.config.get_list("lewd_strong_keywords")
        weak = self.config.get_list("lewd_weak_keywords")
        return strong, weak

    @staticmethod
    def _match_list(user_id: str, values: list[str]) -> bool:
        uid = str(user_id)
        for v in values:
            v = str(v).strip()
            if not v:
                continue
            if v == uid or v.endswith(f":{uid}") or v.split(":")[-1] == uid:
                return True
        return False

    def special_relation(self, user_id: str) -> str:
        """返回用户在特殊名单中的身份（朋友/邻居同学/敌人/宿敌/不受制约），无则空串。"""
        checks = [
            ("friend_list", "朋友"),
            ("neighbor_classmate_list", "邻居或同学"),
            ("enemy_list", "敌人"),
            ("nemesis_list", "宿敌"),
            ("unrestricted_list", "不受制约的人"),
        ]
        for key, label in checks:
            if self._match_list(user_id, self.config.get_list(key)):
                return label
        return ""

    def is_unrestricted(self, user_id: str) -> bool:
        return self._match_list(user_id, self.config.get_list("unrestricted_list"))

    def is_master(self, user_id: str) -> bool:
        if not self.config.get_bool("master_enabled"):
            return False
        return self._match_list(user_id, self.config.get_list("master_ids"))

    def relation_hint(self, user_id: str) -> str:
        """注入用的关系提示（不含内部数值）。"""
        bits: list[str] = []
        special = self.special_relation(user_id)
        if special:
            bits.append(f"对方是你的{special}。")
        if self.is_master(user_id):
            title = self.config.get_str("master_title").strip() or "主人"
            bits.append(f"对方是你的{title}，你对他有特别的依赖和忠诚。")
        return " ".join(bits)
