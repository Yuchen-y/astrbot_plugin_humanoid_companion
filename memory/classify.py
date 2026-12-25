"""记忆分类、敏感数据脱敏与第一人称校验。

对应 docs/M2_MEMORY.md §2.3 / §3.4 / §2.8。
"""

from __future__ import annotations

import re
from typing import Any

from .audience import cfg_flag, stricter_sensitivity

# ------------------------------------------------------------------ 敏感词/主题
SENSITIVE_KEYWORDS = (
    "密码",
    "银行卡",
    "身份证",
    "手机号",
    "电话号",
    "住址",
    "家庭住址",
    "工资",
    "收入",
    "存款",
    "欠款",
    "借钱",
    "生病",
    "病",
    "不舒服",
    "发烧",
    "感冒",
    "头疼",
    "肚子疼",
    "失眠",
    "医院",
    "抑郁",
    "焦虑",
    "自杀",
    "自残",
    "吃药",
    "怀孕",
    "月经",
    "性",
    "做爱",
    "色色",
    "涩涩",
    "裸",
    "隐私",
    "秘密",
    "别告诉",
    "不要告诉",
    "保密",
    "只告诉你",
    "只跟你说",
    "私密",
    "心里话",
    "家暴",
    "吵架",
    "分手",
    "离婚",
    "出轨",
    "黑历史",
    "羞耻",
)

RELATION_KEYWORDS = (
    "男朋友",
    "女朋友",
    "对象",
    "老公",
    "老婆",
    "喜欢",
    "爱",
    "讨厌",
    "朋友",
    "闺蜜",
    "兄弟",
    "妈妈",
    "爸爸",
    "家人",
    "主人",
)

PLAN_KEYWORDS = ("打算", "计划", "准备", "要去", "明天", "下周", "周末", "待会", "一会儿", "约好", "答应", "记得")
PROMISE_KEYWORDS = ("答应", "约好", "说好", "保证", "承诺", "下次", "改天", "一定", "记得", "别忘了")
BOUNDARY_KEYWORDS = ("不要", "别", "不喜欢", "讨厌", "不能", "禁止", "不许", "雷区", "底线", "过敏")

# ------------------------------------------------------------------ 脱敏正则
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_BANK_RE = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_QQ_RE = re.compile(r"(?<!\d)[1-9]\d{4,11}(?!\d)")


def redact_sensitive(text: str, cfg: Any = None) -> str:
    """对手机号/邮箱/身份证/银行卡/长数字做脱敏。"""
    if cfg is not None and not cfg_flag(cfg, "sensitive_redaction_enabled", True):
        return str(text or "")
    s = str(text or "")
    if not s:
        return s
    s = _IDCARD_RE.sub("[身份证]", s)
    s = _EMAIL_RE.sub("[邮箱]", s)
    s = _PHONE_RE.sub("[手机号]", s)
    s = _BANK_RE.sub("[卡号]", s)
    s = _QQ_RE.sub("[号码]", s)
    return s


def has_sensitive(text: str) -> bool:
    t = str(text or "")
    return any(k in t for k in SENSITIVE_KEYWORDS)


def classify_dimension(text: str, kind: str = "fact") -> str:
    t = str(text or "")
    if kind == "promise":
        return "promise"
    if any(k in t for k in PROMISE_KEYWORDS):
        return "promise"
    if any(k in t for k in BOUNDARY_KEYWORDS):
        return "boundary"
    if any(k in t for k in RELATION_KEYWORDS):
        return "relation"
    if any(k in t for k in PLAN_KEYWORDS):
        return "plan"
    if any(k in t for k in ("喜欢", "爱", "讨厌", "偏好", "最爱", "不喜欢", "习惯")):
        return "preference"
    if any(k in t for k in ("是", "叫", "来自", "住在", "今年", "岁", "工作", "职业", "性格", "总是")):
        return "trait"
    return "experience"


def default_audience_sensitivity(
    text: str,
    *,
    channel: str = "private",
    is_bot: bool = False,
    explicit_secret: bool = False,
    cfg: Any = None,
) -> tuple[str, str]:
    """按 §2.3 默认规则给出 (audience, sensitivity)。"""
    t = str(text or "")
    sens = "normal"
    if explicit_secret or any(k in t for k in ("密码", "身份证", "银行卡", "别告诉", "不要告诉", "保密", "只告诉你", "只跟你说", "秘密")):
        sens = "secret"
    elif has_sensitive(t):
        sens = "private"
    if sens in ("private", "secret"):
        return "private", sens
    if is_bot:
        return "global", "normal"
    if channel == "group":
        return "group", "normal"
    return "user", "normal"


def tighten(
    audience: str,
    sensitivity: str,
    *,
    channel: str,
    text: str = "",
    is_bot: bool = False,
    cfg: Any = None,
) -> tuple[str, str]:
    """规则收紧：LLM 只能提出，规则只会把受众收得更严。"""
    sens = str(sensitivity or "normal")
    if sens not in ("normal", "private", "secret"):
        sens = "normal"
    aud = str(audience or "")
    if aud not in ("global", "user", "group", "private"):
        aud = "group" if channel == "group" else "user"
    if sens == "secret":
        aud = "private"
    elif sens == "private":
        aud = "private"
    # 群聊中关于个人的私密内容不能放宽为 group/global
    if channel == "group" and has_sensitive(text) and aud in ("global", "group"):
        aud, sens = "private", stricter_sensitivity(sens, "private")
    if is_bot and sens == "normal":
        aud = "global"
    if aud == "private":
        sens = stricter_sensitivity(sens, "private")
    return aud, sens


def user_allows_public(text: str) -> bool:
    t = str(text or "")
    return any(
        k in t
        for k in ("可以跟大家说", "可以跟别人说", "可以说出去", "可以公开", "这个可以公开", "不介意别人知道", "公开说")
    )


# ------------------------------------------------------------------ 第一人称校验
_THIRD_PARTY_RE = re.compile(r"(他说|她说|他们说|朋友说|别人说|同学说|我妈说|我爸说|老板说|同事说)")
_FIRST_PERSON_RE = re.compile(r"(我|我的|我自己|我喜欢|我是)")
_ROLEPLAY_RE = re.compile(r"(假如|如果|假设|想象|角色扮演|来玩|设定|假装)")
_JOKE_RE = re.compile(r"(哈哈|开玩笑|逗你|玩梗|doge|笑死|不是真的)")


def first_person_check(statement: str, source_text: str = "", about: str = "user") -> dict[str, Any]:
    """规则版第一人称校验：返回 {about, epistemic, durability_hint}。"""
    st = str(statement or "")
    src = str(source_text or "")
    epistemic = "direct_fact"
    if _JOKE_RE.search(src) or _JOKE_RE.search(st):
        epistemic = "joke_or_sarcasm"
    if _ROLEPLAY_RE.search(src) or _ROLEPLAY_RE.search(st):
        epistemic = "roleplay"
    if _THIRD_PARTY_RE.search(src):
        epistemic = "third_party_report"
    if any(k in src for k in ("如果", "要是", "假如", "万一")):
        epistemic = "hypothetical"
    dur = "normal"
    if epistemic in ("joke_or_sarcasm", "roleplay", "hypothetical", "fleeting_mood"):
        dur = "ephemeral"
    elif epistemic == "third_party_report":
        dur = "short"
    # “他说他喜欢猫”不能记成 bot 自己
    if epistemic == "third_party_report" and about == "bot":
        about = "other"
    return {"about": about, "epistemic": epistemic, "durability": dur}


def classify_assertion(item: dict[str, Any], *, source_text: str = "", channel: str = "private", cfg: Any = None) -> dict[str, Any]:
    """把 LLM 产出的断言条目规整成落库结构（收紧受众、补字段）。"""
    about = str(item.get("about") or "user")
    statement = str(item.get("statement") or "").strip()
    subject_id = str(item.get("subject_id") or "")
    dim = str(item.get("dimension") or classify_dimension(statement))
    if dim not in (
        "preference",
        "experience",
        "relation",
        "plan",
        "trait",
        "boundary",
        "promise",
        "other",
    ):
        dim = "other"
    polarity = str(item.get("polarity") or "positive")
    if polarity not in ("positive", "negative"):
        polarity = "positive"
    try:
        confidence = float(item.get("confidence", 0.6))
    except Exception:
        confidence = 0.6
    confidence = max(0.0, min(1.0, confidence))
    durability = str(item.get("durability") or "normal")
    if durability not in ("ephemeral", "short", "normal", "durable", "pinned"):
        durability = "normal"
    sens = str(item.get("sensitivity") or "normal")
    aud = str(item.get("audience") or "")
    if not aud:
        aud, sens = default_audience_sensitivity(
            statement, channel=channel, is_bot=(about == "bot"), cfg=cfg
        )
    aud, sens = tighten(aud, sens, channel=channel, text=statement, is_bot=(about == "bot"), cfg=cfg)
    chk = first_person_check(statement, source_text, about=about)
    if chk["epistemic"] != "direct_fact":
        if item.get("epistemic"):
            chk["epistemic"] = str(item["epistemic"])
        durability = str(item.get("durability") or chk["durability"])
    safe = bool(item.get("cross_scene_safe", False))
    if safe and channel == "group":
        # 群聊公开内容：cross_scene_safe 只来自公开来源
        safe = True
    return {
        "about": chk["about"],
        "subject_id": subject_id,
        "dimension": dim,
        "statement": statement,
        "polarity": polarity,
        "confidence": confidence,
        "durability": durability,
        "sensitivity": sens,
        "audience": aud,
        "cross_scene_safe": safe,
        "epistemic": chk["epistemic"],
    }
