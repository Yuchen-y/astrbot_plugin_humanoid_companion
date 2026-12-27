"""记忆守卫：低信息、话题切换、近期事实、群相关性、跨窗口连续性。

对应 docs/M2_MEMORY.md §3.3。所有函数返回可写入 `events.meta_json` 的标记或判定结果。
"""

from __future__ import annotations

from typing import Any, Iterable

from ..core.textutil import normalize, similarity
from .audience import cfg_flag, cfg_int, cfg_str, parse_umo
from .store import bigram_tokens

LOW_INFO_WORDS = {
    "嗯",
    "嗯嗯",
    "哦",
    "哦哦",
    "啊",
    "啊这",
    "好",
    "好的",
    "好吧",
    "行",
    "可以",
    "对",
    "对的",
    "是的",
    "收到",
    "ok",
    "okay",
    "哈哈",
    "哈哈哈",
    "哈哈哈哈",
    "在吗",
    "在不在",
    "在",
    "1",
    "6",
    "草",
    "？",
    "?",
    "。",
    "...",
    "…",
    "谢谢",
    "晚安",
    "早安",
}

_REPLY_OR_AT_KEYS = ("at_bot", "reply_bot", "mention_bot", "is_at")


def is_low_information(text: str) -> bool:
    s = normalize(text)
    if not s:
        return True
    if s in LOW_INFO_WORDS:
        return True
    if len(s) <= 2 and not any(ch.isalnum() and ch.isascii() for ch in s):
        # 单个/两个汉字（如“嗯嗯”“好的”）且无实义
        if s in LOW_INFO_WORDS or len(s) == 1:
            return True
    return False


def low_info_decision(store: Any, role_id: str, umo: str, text: str, cfg: Any, now: int) -> dict[str, Any]:
    """返回 {"low_info": bool, "suppress": bool}。"""
    if not cfg_flag(cfg, "low_information_guard_enabled", True):
        return {"low_info": False, "suppress": False}
    low = is_low_information(text)
    suppress = bool(low and cfg_flag(cfg, "suppress_memory_on_low_information", False))
    return {"low_info": low, "suppress": suppress}


def topic_shift_decision(
    store: Any, role_id: str, umo: str, text: str, cfg: Any, now: int
) -> dict[str, Any]:
    """与最近 N 条事件比较；相似度低于阈值视为换话题。"""
    if not cfg_flag(cfg, "topic_shift_guard_enabled", True):
        return {"topic_shift": False, "topic_sim": 0.0}
    n = max(1, cfg_int(cfg, "topic_shift_guard_recent_events", 6))
    rows = store.recent_events(role_id, umo, limit=n, since_ts=now - 3600)
    if not rows:
        return {"topic_shift": False, "topic_sim": 0.0}
    cur = normalize(text)
    if not cur:
        return {"topic_shift": False, "topic_sim": 0.0}
    cur_tokens = set(bigram_tokens(cur))
    if not cur_tokens:
        return {"topic_shift": False, "topic_sim": 0.0}
    best = 0.0
    for row in rows:
        prev = normalize(str(row["text"] or ""))
        if not prev:
            continue
        prev_tokens = set(bigram_tokens(prev))
        if not prev_tokens:
            continue
        overlap = len(cur_tokens & prev_tokens) / max(1, min(len(cur_tokens), len(prev_tokens)))
        best = max(best, overlap)
    # 与最近事件完全无重叠 → 话题切换
    shift = best < 0.12
    return {"topic_shift": bool(shift), "topic_sim": round(best, 3)}


def recent_facts(
    store: Any,
    role_id: str,
    *,
    subject_user_id: str = "",
    cfg: Any = None,
    now: int = 0,
    limit: int | None = None,
) -> list[str]:
    """近期已提取断言（供总结时避免重复抽取）。"""
    if not cfg_flag(cfg, "recent_fact_guard_enabled", True):
        return []
    hours = cfg_int(cfg, "recent_fact_guard_hours", 3)
    max_items = int(limit if limit is not None else cfg_int(cfg, "recent_fact_guard_max_items", 4))
    event_limit = cfg_int(cfg, "recent_fact_guard_event_limit", 24)
    since = int(now) - max(1, hours) * 3600
    rows = store.db._query(
        """SELECT statement, user_id, updated_at FROM memory_assertions
           WHERE role_id=? AND status='active' AND updated_at>=?
           ORDER BY updated_at DESC LIMIT ?""",
        (role_id, since, max(event_limit, max_items) * 4),
    )
    out: list[str] = []
    for r in rows:
        stmt = str(r["statement"] or "").strip()
        if not stmt:
            continue
        if subject_user_id and str(r["user_id"] or "") not in ("", subject_user_id):
            continue
        if stmt not in out:
            out.append(stmt)
        if len(out) >= max_items:
            break
    return out


def group_relevance(
    store: Any,
    role_id: str,
    umo: str,
    text: str,
    cfg: Any,
    now: int,
    *,
    is_bot: bool = False,
    flags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """群聊相关性守卫：返回 {"relevant": bool, "reason": str}。"""
    if is_bot:
        return {"relevant": True, "reason": "bot"}
    fl = flags or {}
    if any(bool(fl.get(k)) for k in _REPLY_OR_AT_KEYS):
        return {"relevant": True, "reason": "addressed"}
    keywords = cfg_str(cfg, "capture_group_keywords", "")
    kws = [k.strip() for k in keywords.replace("，", ",").replace("、", ",").replace(";", ",").split(",") if k.strip()]
    if kws and any(k in str(text or "") for k in kws):
        return {"relevant": True, "reason": "keyword"}
    window = cfg_int(cfg, "capture_group_window_minutes", 30)
    since = int(now) - max(1, window) * 60
    row = store.db._one(
        "SELECT id FROM events WHERE role_id=? AND scope=? AND is_bot=1 AND ts>=? LIMIT 1",
        (role_id, str(umo), since),
    )
    if row is not None:
        return {"relevant": True, "reason": "engaged"}
    return {"relevant": False, "reason": "unrelated"}


def group_capture_allowed(
    store: Any,
    role_id: str,
    umo: str,
    text: str,
    cfg: Any,
    now: int,
    *,
    is_bot: bool = False,
    flags: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """群聊捕获模式判定（capture_group_mode）。"""
    if is_bot:
        return True, "bot"
    mode = cfg_str(cfg, "capture_group_mode", "auto") or "auto"
    rel = group_relevance(store, role_id, umo, text, cfg, now, is_bot=is_bot, flags=flags)
    if mode == "keywords":
        return rel["reason"] in ("addressed", "keyword", "bot"), rel["reason"]
    if mode == "engagement_only":
        return rel["reason"] in ("engaged", "addressed", "bot"), rel["reason"]
    # auto
    return bool(rel["relevant"]), rel["reason"]


def cross_window_context(
    store: Any,
    role_id: str,
    umo: str,
    cfg: Any,
    now: int,
    *,
    channel: str = "",
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """取邻近其它会话事件作为总结语境（不写入摘要正文）。"""
    if not cfg_flag(cfg, "cross_window_recent_continuity_enabled", True):
        return []
    ch = channel or ("group" if "Group" in str(umo) else "private")
    cross_group = cfg_flag(cfg, "memory_cross_group_enabled", True)
    cross_cpg = cfg_flag(cfg, "memory_cross_private_group_enabled", True)
    excluded = set(
        x.strip()
        for x in cfg_str(cfg, "cross_window_excluded_groups", "").replace("，", ",").split(",")
        if x.strip()
    )
    minutes = cfg_int(cfg, "cross_window_recent_minutes", 120)
    max_events = int(limit if limit is not None else cfg_int(cfg, "cross_window_recent_event_limit", 6))
    since = int(now) - max(1, minutes) * 60
    rows = store.recent_events_all(role_id, since_ts=since, limit=120, exclude_umo=umo)
    out: list[dict[str, Any]] = []
    for r in rows:
        r_ch = str(r["channel"] or ("group" if "Group" in str(r["scope"] or "") else "private"))
        peer = str(r["peer_id"] or "")
        if r_ch == "group":
            if ch == "group":
                if not (cross_group and cfg_flag(cfg, "cross_window_group_to_group_enabled", True)):
                    continue
            else:
                if not (cross_cpg and cfg_flag(cfg, "cross_window_group_to_private_enabled", True)):
                    continue
            if peer and peer in excluded:
                continue
        else:
            if ch == "group":
                if not (cross_cpg and cfg_flag(cfg, "cross_window_private_to_group_enabled", True)):
                    continue
            else:
                # 私聊 ↔ 私聊不取（不同主体）
                continue
        out.append(
            {
                "id": int(r["id"]),
                "umo": str(r["scope"] or ""),
                "channel": r_ch,
                "peer_id": peer,
                "sender_id": str(r["user_id"] or ""),
                "sender_name": str(r["sender_name"] or ""),
                "is_bot": bool(r["is_bot"]),
                "text": str(r["text"] or ""),
                "ts": int(r["ts"] or 0),
            }
        )
        if len(out) >= max_events:
            break
    return out
