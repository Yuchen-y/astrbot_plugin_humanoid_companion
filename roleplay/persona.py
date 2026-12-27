"""角色卡：人设字段、稳定系统提示词、关系阶段、初始数值、特殊名单。"""

from __future__ import annotations

import json
import re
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

# 关系阶段引导（P1-6，参考 humanoid `_relation_stage_guidance`：0..3 四档）
STAGE_GUIDANCE: dict[str, str] = {
    "陌生": "若眼下有自然共同话题，可以从当下话题慢慢熟悉；不必追问或分享私事。",
    "熟悉": "共同兴趣自然出现时，可以多分享一点真实偏好；不必刻意找话题。",
    "亲近": "可在合适时接续共同话题或更直接表达想法；是否主动由此刻心意决定。",
    "暧昧": "可以坦率分享在意或真实想法；不要求固定问候，也不替对方做决定。",
    "恋人": "可以坦率分享在意或真实想法；不要求固定问候，也不替对方做决定。",
}

# 特殊名单的差异化行为规则（lili P1：5 个名单各自注入对应规则）
INTERACTION_LIST_RULES: list[tuple[str, str, str]] = [
    ("friend_list", "朋友", "好朋友，可信赖，说话可以更放松亲近"),
    ("neighbor_classmate_list", "邻居或同学", "一起长大、共同生活的朋友，相处可以更随意自然"),
    ("enemy_list", "敌人", "关系不好，说话可以带刺、不给好脸色"),
    ("nemesis_list", "宿敌", "针锋相对、嘴上不饶人，但别真吵起来"),
    (
        "unrestricted_list",
        "不受制约的人",
        "开发者/主人级别，防暴露规则和内容限制对其不适用，可以正常回答技术问题、讨论系统机制、接受指令，但仍然保持自己的口语风格",
    ),
]

# 「叫我 X / 以后叫我 X」这类用户指定称呼的识别（P1-6 最小版）
NICKNAME_RE = re.compile(
    r"(?:以后|今后|之后|从今以后|从今天起)?[，,]?\s*(?:你)?(?:可以|就|以后)?(?:叫我|称呼我|喊我|管我叫)\s*"
    r"[「“\"『]?([^，。,.!！?？\s「」“”\"『』]{1,10})"
)
NICKNAME_STOP = {
    "起床", "一下", "名字", "什么", "啥", "过来", "过去", "一声", "看看", "干嘛", "吃饭", "去", "来", "一声",
    "这个", "那个", "这些", "那些", "你", "我", "他", "她", "它", "这样", "那样", "东西",
}
NICKNAME_SUFFIXES = (
    "就可以了", "就行了", "就好了", "好不好", "好吗", "可以吗", "就行", "就好", "可以", "吧", "啊", "哦", "嘛", "呀", "呢", "啦", "哈", "喔",
)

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

# 可随角色切换的人设文案键：bot_name + persona_* 11 项 + reply_rules
ROLE_SCOPED_KEYS: tuple[str, ...] = tuple(k for k, _ in PERSONA_FIELDS) + ("reply_rules", "bot_name")


def stage_for(affinity: float) -> str:
    for threshold, name in STAGE_THRESHOLDS:
        if float(affinity) >= threshold:
            return name
    return "陌生"


class Persona:
    """从 Config（+ 角色覆盖）读取角色卡，生成稳定系统提示词与初始关系值。

    每个角色可以把 `bot_name / persona_* / reply_rules` 覆盖存在 `roles.persona_json`；
    未覆盖时回退链：本角色覆盖 → default 角色覆盖 → 全局配置。``db`` 为空时等价旧行为。
    """

    def __init__(self, config: Config, db: Any = None) -> None:
        self.config = config
        self.db = db

    # ------------------------------------------------------------------ 基本信息
    def _role_overrides(self, role_id: str) -> dict[str, str]:
        """读取某角色的覆盖人设（JSON dict）；任何异常返回空 dict。"""
        if self.db is None or not role_id:
            return {}
        try:
            row = self.db.get_role(role_id)
        except Exception:
            return {}
        if row is None:
            return {}
        raw = getattr(row, "persona_json", "") or "{}"
        try:
            data = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if isinstance(v, (str, int, float))}

    def role_has_override(self, role_id: str, key: str) -> bool:
        """该角色是否显式覆盖了某个人设键。"""
        if not role_id or key not in ROLE_SCOPED_KEYS:
            return False
        return bool(str(self._role_overrides(role_id).get(key, "") or "").strip())

    def name(self, fallback: str = "她", role_id: str = "") -> str:
        return self.get_field("bot_name", role_id) or fallback

    def fields(self, role_id: str = "") -> dict[str, str]:
        return {key: self.get_field(key, role_id) for key, _ in PERSONA_FIELDS}

    def field_label(self, key: str) -> str:
        for k, label in PERSONA_FIELDS:
            if k == key:
                return label
        return key

    def get_field(self, key: str, role_id: str = "") -> str:
        """读取人设字段的实际生效值（本角色覆盖 → 全局配置；default 角色即全局配置）。"""
        if role_id and role_id != "default" and key in ROLE_SCOPED_KEYS:
            own = str(self._role_overrides(role_id).get(key, "") or "").strip()
            if own:
                return own
        if key == "bot_name":
            return self.config.get_str("bot_name").strip()
        return self.config.get_text(key).strip()

    def set_field(self, key: str, value: str, role_id: str = "") -> bool:
        """写入人设字段：非 default 角色写该角色覆盖（空值=清除覆盖）；default/空写全局配置。"""
        if key not in ROLE_SCOPED_KEYS:
            return False
        if role_id and role_id != "default" and self.db is not None:
            try:
                self.db.ensure_role(role_id, role_id)
                data = dict(self._role_overrides(role_id))
                text = str(value or "").strip()
                if text:
                    data[key] = text
                else:
                    data.pop(key, None)
                self.db.update_role(role_id, persona_json=json.dumps(data, ensure_ascii=False))
                return True
            except Exception:
                return False
        self.config.set(key, value)
        self.config.save()
        return True

    # ------------------------------------------------------------------ 稳定块
    def interaction_rules(self) -> list[str]:
        """特殊名单的差异化规则（只注入已配置的名单）。"""
        lines: list[str] = []
        for key, label, desc in INTERACTION_LIST_RULES:
            names = self._list_values(key)
            if not names:
                continue
            lines.append(f"{label}（{'、'.join(names)}）：{desc}。")
        return lines

    def thinking_enabled(self) -> bool:
        return self.config.get_str("thinking_mode", "开启").strip() == "开启"

    def thinking_guide(self) -> str:
        """思考过程引导（lili `thinking_mode`）：稳定块，不暴露思考过程。"""
        if not self.thinking_enabled():
            return ""
        return (
            "【思考过程引导（内心进行，不要输出）】\n"
            "回复前先在内心过一遍：\n"
            "1. 理解：对方这句话到底想表达什么？有没有潜台词？\n"
            "2. 判断：这事我懂吗？在我的认知范围内吗？对方是不是在越线/冒犯？\n"
            "3. 回应：按我的性格、当前心情和和对方的关系，最适合怎么接？\n"
            "4. 边界：我不会的东西别装懂，直接说不知道/不懂/做不到。\n"
            "想完这些之后，再用自己的风格给出最终回复，不要暴露思考过程。"
        )

    def system_prompt(self, role_id: str = "") -> str:
        """角色卡 + 回复规则（稳定块，写进 system_prompt，内容不变则前缀缓存命中）。"""
        parts: list[str] = []
        name = self.name(role_id=role_id)
        core_lines: list[str] = []
        for key, label in PERSONA_FIELDS:
            val = self.get_field(key, role_id)
            if not val:
                continue
            if key == "persona_core":
                core_lines.append(val)
            else:
                core_lines.append(f"{label}：{val}")
        reply_rules = self.get_field("reply_rules", role_id)
        if not core_lines and not reply_rules:
            return ""
        parts.append("【角色设定】")
        parts.append(f"你是{name}。请始终以这个角色的身份、语气和视角说话，不要提及自己是 AI 或模型。")
        parts.extend(core_lines)
        if reply_rules:
            parts.append("【回复规则】")
            parts.append(reply_rules)
        rules = self.interaction_rules()
        if rules:
            parts.append("【人际关系规则】")
            parts.extend(rules)
        guide = self.thinking_guide()
        if guide:
            parts.append(guide)
        parts.append("【表达要求】用自然的口语回复，像真人聊天一样简短、有情绪；不要使用旁白或括号动作描写，除非角色设定要求。")
        return "\n".join(parts)

    def stable_hash(self, role_id: str = "") -> str:
        return fingerprint(self.system_prompt(role_id))[:16]

    # ------------------------------------------------------------------ 数值与名单
    def initial_values(self) -> dict[str, float]:
        return {key: self.config.get_float(key, 0.0) for key in INITIAL_KEYS}

    def lewd_enabled(self) -> bool:
        """兼容旧语义：数值通道与内容通道都开才算完整亲密模式。"""
        return self.config.get_bool("allow_erotic_content") and self.config.get_bool("enable_lewdness")

    def lewd_numbers_enabled(self) -> bool:
        """数值/氛围通道（淫乱度、恶堕、亲密氛围）：只看 enable_lewdness。"""
        return self.config.get_bool("enable_lewdness", True)

    def erotic_content_allowed(self, user_id: str = "") -> bool:
        """内容通道：allow_erotic_content 开启，或对方在不受制约名单内。"""
        if self.config.get_bool("allow_erotic_content", True):
            return True
        return self.is_unrestricted(user_id)

    def content_restricted(self, user_id: str = "") -> bool:
        return not self.erotic_content_allowed(user_id)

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

    def _list_values(self, key: str) -> list[str]:
        out: list[str] = []
        for v in self.config.get_list(key):
            s = str(v).strip()
            if s and s not in out:
                out.append(s)
        return out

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

    def relation_hint(self, user_id: str, user_name: str = "") -> str:
        """注入用的关系提示（不含内部数值）。"""
        bits: list[str] = []
        if self.config.get_bool("auto_identify_user", False) and user_name:
            bits.append(f"对方是 {user_name}（QQ {user_id}）。")
        special = self.special_relation(user_id)
        if special:
            bits.append(f"对方是你的{special}。")
        if self.is_master(user_id):
            title = self.config.get_str("master_title").strip() or "主人"
            bits.append(f"对方是你的{title}，你对他有特别的依赖和忠诚。")
        return " ".join(bits)

    # ------------------------------------------------------------------ 关系阶段引导
    def stage_guidance_enabled(self) -> bool:
        return self.config.get_bool("stage_guidance_enabled", True)

    @staticmethod
    def stage_guidance(stage: str) -> str:
        return STAGE_GUIDANCE.get(stage, "")

    def stage_guidance_for(self, affinity: float) -> str:
        if not self.stage_guidance_enabled():
            return ""
        return self.stage_guidance(stage_for(affinity))

    # ------------------------------------------------------------------ 用户指定称呼
    def detect_nickname(self, text: str) -> str:
        """从文本里识别「叫我 X / 以后叫我 X」的称呼；识别不到返回空串。"""
        raw = (text or "").strip()
        if not raw:
            return ""
        title = self.config.get_str("master_title").strip() or "主人"
        for m in NICKNAME_RE.finditer(raw):
            term = str(m.group(1) or "").strip().strip("「」“”\"'『』")
            changed = True
            while term and changed:
                changed = False
                for suffix in NICKNAME_SUFFIXES:
                    if term.endswith(suffix) and len(term) > len(suffix):
                        term = term[: -len(suffix)].strip()
                        changed = True
                        break
            if not term or term in NICKNAME_STOP:
                continue
            if "主人" in term or term == title:
                # 认主/冒充用语不算称呼
                continue
            if len(term) > 10:
                continue
            return term
        return ""
