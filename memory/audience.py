"""跨会话记忆：受众模型、可见性判定与显式披露检测。

对应 docs/M2_MEMORY.md §2.3–§2.5。
所有函数均为纯函数（不访问数据库），便于表驱动测试。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

AUDIENCES = ("global", "user", "group", "private")
SENSITIVITIES = ("normal", "private", "secret")
SENSITIVITY_RANK = {"normal": 0, "private": 1, "secret": 2}

# ------------------------------------------------------------------ 原因码
R_GLOBAL = "GLOBAL"
R_PRIVATE_PAIR = "PRIVATE_PAIR"
R_PRIVATE_PAIR_MISMATCH = "PRIVATE_PAIR_MISMATCH"
R_PRIVATE_ONLY = "PRIVATE_ONLY"
R_EXPLICIT_DISCLOSURE_REQUIRED = "EXPLICIT_DISCLOSURE_REQUIRED"
R_DISCLOSURE_NOT_SUBJECT = "DISCLOSURE_NOT_SUBJECT"
R_EXPLICIT_PERMISSION_REQUIRED = "EXPLICIT_PERMISSION_REQUIRED"
R_EXPLICIT_DISCLOSURE = "EXPLICIT_DISCLOSURE"
R_OTHER_USER_PRIVATE = "OTHER_USER_PRIVATE"
R_SUBJECT_ABSENT = "SUBJECT_ABSENT"
R_SAME_GROUP = "SAME_GROUP"
R_CROSS_GROUP = "CROSS_GROUP"
R_CROSS_GROUP_OFF = "CROSS_GROUP_OFF"
R_CROSS_CHANNEL = "CROSS_CHANNEL"
R_CROSS_CHANNEL_OFF = "CROSS_CHANNEL_OFF"
R_GROUP_TO_PRIVATE = "GROUP_TO_PRIVATE"
R_GROUP_TO_PRIVATE_OFF = "GROUP_TO_PRIVATE_OFF"
R_NOT_GROUP_MEMBER = "NOT_GROUP_MEMBER"
R_ROLE_MISMATCH = "ROLE_MISMATCH"
R_PLATFORM_MISMATCH = "PLATFORM_MISMATCH"
R_CHANNEL_RECALL_OFF = "CHANNEL_RECALL_OFF"
R_INACTIVE = "INACTIVE"
R_HIDDEN = "HIDDEN"
R_SESSION_ONLY = "SESSION_ONLY"
R_UNKNOWN_AUDIENCE = "UNKNOWN_AUDIENCE"
R_ACL_DENY = "ACL_DENY"

REASON_TEXT = {
    R_GLOBAL: "全局记忆，全场景可用",
    R_PRIVATE_PAIR: "私聊对象就是记忆主体",
    R_PRIVATE_PAIR_MISMATCH: "私聊对象与记忆主体不一致",
    R_PRIVATE_ONLY: "私密记忆仅本人可见",
    R_EXPLICIT_DISCLOSURE_REQUIRED: "私密记忆需本人主动要求披露",
    R_DISCLOSURE_NOT_SUBJECT: "只有记忆主体本人可以要求披露",
    R_EXPLICIT_PERMISSION_REQUIRED: "机密记忆需要明确许可",
    R_EXPLICIT_DISCLOSURE: "本人主动要求披露（当次有效）",
    R_OTHER_USER_PRIVATE: "不能向他人披露别人的私聊记忆",
    R_SUBJECT_ABSENT: "记忆主体不在场",
    R_SAME_GROUP: "同群记忆",
    R_CROSS_GROUP: "跨群记忆（已开启跨群开关）",
    R_CROSS_GROUP_OFF: "跨群记忆已关闭",
    R_CROSS_CHANNEL: "群聊/私聊互通（已开启互通开关）",
    R_CROSS_CHANNEL_OFF: "群聊/私聊互通已关闭",
    R_GROUP_TO_PRIVATE: "群成员/主体/可公开，可在私聊提及",
    R_GROUP_TO_PRIVATE_OFF: "群公开记忆不允许进入私聊",
    R_NOT_GROUP_MEMBER: "不是该群成员且非主体/可公开",
    R_ROLE_MISMATCH: "角色不同，记忆隔离",
    R_PLATFORM_MISMATCH: "平台不同，记忆隔离",
    R_CHANNEL_RECALL_OFF: "该渠道的召回开关已关闭",
    R_INACTIVE: "记忆不在有效状态",
    R_HIDDEN: "待审/隐藏记忆不参与召回",
    R_SESSION_ONLY: "自我时间线仅来源会话可见",
    R_UNKNOWN_AUDIENCE: "未知受众",
    R_ACL_DENY: "被记忆 ACL 规则拒绝",
}

# ------------------------------------------------------------------ 配置读取
def cfg_flag(cfg: Any, key: str, default: bool = False) -> bool:
    """兼容 Config / dict / 对象 的布尔读取。"""
    if cfg is None:
        return default
    try:
        getter = getattr(cfg, "get_bool", None)
        if callable(getter):
            return bool(getter(key, default))
    except Exception:
        pass
    try:
        if isinstance(cfg, dict):
            val = cfg.get(key, default)
            return bool(val) if val is not None else default
        val = getattr(cfg, key, default)
        return bool(val) if val is not None else default
    except Exception:
        return default


def cfg_str(cfg: Any, key: str, default: str = "") -> str:
    if cfg is None:
        return default
    try:
        getter = getattr(cfg, "get_str", None)
        if callable(getter):
            return str(getter(key, default) or default)
    except Exception:
        pass
    try:
        if isinstance(cfg, dict):
            val = cfg.get(key, default)
        else:
            val = getattr(cfg, key, default)
        return str(val if val is not None else default)
    except Exception:
        return default


def cfg_int(cfg: Any, key: str, default: int = 0) -> int:
    if cfg is None:
        return default
    try:
        getter = getattr(cfg, "get_int", None)
        if callable(getter):
            return int(getter(key, default))
    except Exception:
        pass
    try:
        val = cfg.get(key, default) if isinstance(cfg, dict) else getattr(cfg, key, default)
        return int(val if val is not None else default)
    except Exception:
        return default


def cfg_float(cfg: Any, key: str, default: float = 0.0) -> float:
    if cfg is None:
        return default
    try:
        getter = getattr(cfg, "get_float", None)
        if callable(getter):
            return float(getter(key, default))
    except Exception:
        pass
    try:
        val = cfg.get(key, default) if isinstance(cfg, dict) else getattr(cfg, key, default)
        return float(val if val is not None else default)
    except Exception:
        return default


# ------------------------------------------------------------------ UMO 工具
def parse_umo(umo: str) -> tuple[str, str, str]:
    """`platform:MessageType:session_id` → (platform, msg_type, session_id)。"""
    parts = str(umo or "").split(":", 2)
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return "", "", str(umo or "")


def channel_of(umo: str, is_group: bool | None = None) -> str:
    if is_group is not None:
        return "group" if is_group else "private"
    _platform, msg_type, _sid = parse_umo(umo)
    if "Group" in msg_type or "group" in msg_type:
        return "group"
    return "private"


def peer_of(umo: str, channel: str | None = None, sender_id: str = "") -> str:
    """当前会话的对方 id：群聊=群号；私聊=对方用户 id。"""
    _platform, _mt, sid = parse_umo(umo)
    ch = channel or channel_of(umo)
    if ch == "group":
        return sid
    return sid or sender_id


# ------------------------------------------------------------------ 受众推导
def stricter_sensitivity(a: str, b: str) -> str:
    ra = SENSITIVITY_RANK.get(str(a or "normal"), 0)
    rb = SENSITIVITY_RANK.get(str(b or "normal"), 0)
    return str(a or "normal") if ra >= rb else str(b or "normal")


def derive_audience(
    *,
    sensitivity: str = "normal",
    provenance_channels: Iterable[str] = (),
    has_subject: bool = False,
    is_bot_self: bool = False,
    public: bool = False,
) -> str:
    """由敏感级 + 来源推导受众（真人式统一记忆，§2.6）。"""
    sens = str(sensitivity or "normal")
    if sens in ("private", "secret"):
        return "private"
    chans = set(str(c) for c in (provenance_channels or ()) if c)
    if "group" in chans:
        return "group"
    if has_subject and not is_bot_self and not public:
        return "user"
    return "global"


# ------------------------------------------------------------------ 上下文
@dataclass
class DisclosureContext:
    """显式披露上下文：仅群聊且命中 §2.3.1 条件时为 explicit=True。"""

    explicit: bool = False
    sender_id: str = ""
    permission: bool = False
    persist: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "explicit": self.explicit,
            "sender_id": self.sender_id,
            "permission": self.permission,
            "persist": self.persist,
        }


@dataclass
class RecallContext:
    """一次召回/可见性判定的会话上下文。"""

    role_id: str = "default"
    platform: str = ""
    umo: str = ""
    channel: str = "private"
    peer_id: str = ""
    group_id: str = ""
    present_user_ids: set[str] = field(default_factory=set)
    disclosure: DisclosureContext = field(default_factory=DisclosureContext)
    now: int = 0

    @property
    def is_group(self) -> bool:
        return self.channel == "group"


def _m(mem: Any, key: str, default: Any = "") -> Any:
    """从 dataclass / dict / sqlite3.Row 读字段。"""
    if mem is None:
        return default
    if isinstance(mem, dict):
        val = mem.get(key, default)
        return default if val is None else val
    try:
        val = mem[key]  # sqlite3.Row / mapping
        return default if val is None else val
    except Exception:
        pass
    val = getattr(mem, key, default)
    return default if val is None else val


# ------------------------------------------------------------------ 门控
def gate(mem: Any, ctx: RecallContext, cfg: Any, members: Iterable[str] | None = None) -> tuple[bool, str]:
    """来源渠道门（§2.5 gate）。"""
    member_set = set(str(m) for m in (members or ()))
    origin_channel = str(_m(mem, "origin_channel", "") or "")
    origin_peer = str(_m(mem, "origin_peer_id", "") or "")
    subject = str(_m(mem, "subject_user_id", "") or _m(mem, "user_id", "") or "")
    safe = bool(_m(mem, "cross_scene_safe", 0))

    if ctx.channel == "private":
        if origin_channel == "private":
            ok = (not origin_peer) or origin_peer == ctx.peer_id
            return (ok, R_PRIVATE_PAIR if ok else R_PRIVATE_PAIR_MISMATCH)
        if not cfg_flag(cfg, "memory_cross_private_group_enabled", True):
            return False, R_CROSS_CHANNEL_OFF
        if not cfg_flag(cfg, "allow_group_public_in_private", True):
            return False, R_GROUP_TO_PRIVATE_OFF
        ok = (ctx.peer_id in member_set) or (bool(subject) and subject == ctx.peer_id) or safe
        return (ok, R_GROUP_TO_PRIVATE if ok else R_NOT_GROUP_MEMBER)

    # 群聊上下文
    if origin_channel == "group":
        if origin_peer == ctx.group_id or not origin_peer:
            return True, R_SAME_GROUP
        if cfg_flag(cfg, "memory_cross_group_enabled", True):
            return True, R_CROSS_GROUP
        return False, R_CROSS_GROUP_OFF
    if not cfg_flag(cfg, "memory_cross_private_group_enabled", True):
        return False, R_CROSS_CHANNEL_OFF
    return True, R_CROSS_CHANNEL


def decide_visibility(
    mem: Any,
    ctx: RecallContext,
    cfg: Any,
    members: Iterable[str] | None = None,
    *,
    allow_archived: bool = False,
) -> tuple[bool, str]:
    """§2.5 召回判定：返回 (allowed, reason)。"""
    if str(_m(mem, "role_id", "")) != str(ctx.role_id):
        return False, R_ROLE_MISMATCH
    origin_platform = str(_m(mem, "origin_platform", "") or "")
    if origin_platform and ctx.platform and origin_platform != ctx.platform:
        if not cfg_flag(cfg, "memory_cross_platform_enabled", False):
            return False, R_PLATFORM_MISMATCH
    status = str(_m(mem, "status", "active") or "active")
    if status == "pending_review":
        return False, R_HIDDEN
    if status != "active":
        if allow_archived and status == "archived":
            pass
        else:
            return False, R_INACTIVE
    if ctx.channel == "private" and not cfg_flag(cfg, "private_recall_enabled", True):
        return False, R_CHANNEL_RECALL_OFF
    if ctx.channel == "group" and not cfg_flag(cfg, "group_recall_enabled", True):
        return False, R_CHANNEL_RECALL_OFF

    audience = str(_m(mem, "audience", "group") or "group")
    subject = str(_m(mem, "subject_user_id", "") or _m(mem, "user_id", "") or "")
    sensitivity = str(_m(mem, "sensitivity", "normal") or "normal")
    safe = bool(_m(mem, "cross_scene_safe", 0))

    if audience == "global":
        kind = str(_m(mem, "kind", "") or "")
        if kind == "self_timeline" and not cfg_flag(cfg, "allow_self_timeline_everywhere", True):
            origin_umo = str(_m(mem, "origin_umo", "") or "")
            if origin_umo and origin_umo != ctx.umo:
                return False, R_SESSION_ONLY
        return True, R_GLOBAL

    if audience == "private":
        if ctx.channel == "private":
            if subject and subject != ctx.peer_id:
                return False, R_PRIVATE_PAIR_MISMATCH
            return True, R_PRIVATE_PAIR
        # 群聊：只有同主体主动 @ 要求转述时才可披露（§2.3.1）
        if not cfg_flag(cfg, "private_disclosure_enabled", True):
            return False, R_PRIVATE_ONLY
        if not ctx.disclosure.explicit:
            return False, R_EXPLICIT_DISCLOSURE_REQUIRED
        if not subject or ctx.disclosure.sender_id != subject:
            return False, R_DISCLOSURE_NOT_SUBJECT
        if sensitivity == "secret" and not ctx.disclosure.permission:
            return False, R_EXPLICIT_PERMISSION_REQUIRED
        return True, R_EXPLICIT_DISCLOSURE

    if audience == "user":
        if ctx.channel == "private":
            if not subject or subject != ctx.peer_id:
                return False, R_OTHER_USER_PRIVATE
            return gate(mem, ctx, cfg, members)
        present = bool(subject) and subject in set(ctx.present_user_ids or ())
        if not present and not safe:
            return False, R_SUBJECT_ABSENT
        return gate(mem, ctx, cfg, members)

    if audience == "group":
        return gate(mem, ctx, cfg, members)

    return False, R_UNKNOWN_AUDIENCE


def acl_rule_decision(mem: Any, ctx: RecallContext, rules: Iterable[Any]) -> tuple[bool, str]:
    """按 memory_acl_rules 判定（纯函数）：命中优先级最高的规则；无命中默认允许。

    规则按 priority DESC, id ASC 传入；when_* 为空表示通配。
    effect=deny 拒绝，其余（allow）放行。
    """
    rule_list = list(rules or ())
    if not rule_list:
        return True, "ACL_DEFAULT"
    audience = str(_m(mem, "audience", "group") or "group")
    chosen: Any = None
    for r in rule_list:
        r_ch = str(_m(r, "when_channel", "") or "")
        r_umo = str(_m(r, "when_umo", "") or "")
        r_aud = str(_m(r, "target_audience", "") or "")
        if r_ch and r_ch != ctx.channel:
            continue
        if r_umo and r_umo != ctx.umo:
            continue
        if r_aud and r_aud != audience:
            continue
        chosen = r
        break
    if chosen is None:
        return True, "ACL_DEFAULT"
    effect = str(_m(chosen, "effect", "allow") or "allow").lower()
    if effect == "deny":
        return False, R_ACL_DENY
    return True, "ACL_ALLOW"


# ------------------------------------------------------------------ 显式披露检测
REQUEST_VERBS = (
    "说说",
    "讲讲",
    "提提",
    "说",
    "讲",
    "告诉",
    "转告",
    "转述",
    "分享",
    "公开",
    "透露",
    "提",
    "聊",
)
PRIVATE_REFS = (
    "私聊",
    "私下",
    "悄悄话",
    "之前说过",
    "上次说的",
    "我跟你说",
    "我告诉过你",
    "告诉过你",
    "那件事",
    "我的秘密",
    "我的心里话",
    "心里话",
    "我的私事",
    "我的事",
    "私事",
    "秘密",
)
PERMISSION_PREFIX = ("可以", "允许", "没问题", "尽管", "随便", "同意", "能")
PERMISSION_VERBS = ("说", "讲", "告诉", "公开", "提", "聊", "分享", "转述", "透露")


def has_request_verb(text: str) -> bool:
    t = str(text or "")
    return any(v in t for v in REQUEST_VERBS)


def has_private_ref(text: str) -> bool:
    t = str(text or "")
    return any(r in t for r in PRIVATE_REFS)


def has_permission(text: str) -> bool:
    t = str(text or "")
    if not any(p in t for p in PERMISSION_PREFIX):
        return False
    return any(v in t for v in PERMISSION_VERBS)


def detect_disclosure(
    text: str,
    *,
    is_group: bool,
    sender_id: str,
    at_bot: bool = False,
    is_reply: bool = False,
    cfg: Any = None,
    bot_names: Iterable[str] = (),
) -> DisclosureContext:
    """§2.3.1：判断本轮是否触发“显式披露”通道。"""
    ctx = DisclosureContext(explicit=False, sender_id=str(sender_id or ""), permission=False, persist=False)
    if not is_group:
        return ctx
    if not cfg_flag(cfg, "private_disclosure_enabled", True):
        return ctx
    require_at = cfg_flag(cfg, "private_disclosure_require_at", True)
    addressed = bool(at_bot or is_reply)
    if not addressed and not require_at:
        t = str(text or "")
        addressed = any(n and str(n) in t for n in bot_names)
    if not addressed:
        return ctx
    t = str(text or "")
    permission = has_permission(t)
    explicit = has_request_verb(t) and (has_private_ref(t) or permission)
    ctx.explicit = bool(explicit)
    ctx.permission = bool(permission)
    ctx.persist = cfg_flag(cfg, "private_disclosure_persist_group", False)
    return ctx
