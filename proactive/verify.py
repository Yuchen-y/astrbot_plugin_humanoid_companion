"""主动消息内容校验与分条。

校验在发送前执行（direct 模式在生成后；wake 模式在 on_llm_response 中改写响应文本前）。
任何一道校验失败都会给出原因码，便于 `/companion why` 与自检解释。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from ..core import errors as E
from ..core.textutil import (
    clean_reply,
    looks_like_template,
    normalize,
    similarity,
    strip_actions,
)

# 泄露提示词/意图的敏感词（命中即拒绝）
_LEAK_PATTERNS = (
    "主动消息",
    "主动发送",
    "主动触发",
    "意图：",
    "意图:",
    "【主动",
    "system prompt",
    "system_prompt",
    "user_prompt",
    "唤醒主代理",
    "作为AI",
    "作为 AI",
    "作为人工智能",
    "作为一个AI",
    "作为一个 AI",
    "语言模型",
    "提示词",
)

_PUNCT_ONLY = re.compile(r"^[\s\W_]+$", re.UNICODE)
_ACTION_ONLY = re.compile(r"^[\s（()）*＊]+$")

# 重复判定阈值（与记忆检索的相似度口径一致）
REPEAT_SIMILARITY = 0.72


@dataclass
class VerifyResult:
    ok: bool = True
    code: str = E.OK
    detail: str = ""
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "code": self.code, "detail": self.detail, "text": self.text}


def clean_text(text: str) -> str:
    """清理模型输出：去首尾空白、去包裹引号、压缩多余空行。"""
    if not text:
        return ""
    s = str(text).strip()
    try:
        s = clean_reply(s)
    except Exception:
        pass
    return s.strip()


def split_burst(text: str, *, max_parts: int = 4, min_chars: int = 26) -> list[str]:
    """把较长的主动消息拆成多条短消息（模拟真人分条发送）。

    - 短于 `min_chars` 不拆；
    - 最多拆 `max_parts` 条；
    - 按句末标点切分，合并过短的片段；
    - 拆出的每段不少于 4 个字符。
    """
    s = (text or "").strip()
    if not s:
        return []
    try:
        max_parts = int(max_parts)
    except Exception:
        max_parts = 4
    if max_parts <= 1 or len(s) < max(4, min_chars):
        return [s]

    pieces = re.split(r"(?<=[。！？!?~～…])", s)
    pieces = [p.strip() for p in pieces if p and p.strip()]
    if len(pieces) <= 1:
        return [s]

    merged: list[str] = []
    for piece in pieces:
        if merged and len(merged[-1]) < 6:
            merged[-1] = merged[-1] + piece
        else:
            merged.append(piece)
    if len(merged) == 1:
        return merged
    if len(merged) > max_parts:
        head = merged[: max_parts - 1]
        tail = "".join(merged[max_parts - 1 :])
        merged = head + [tail]
    return [p for p in merged if p.strip()]


def _unbalanced(text: str) -> bool:
    pairs = (("（", "）"), ("(", ")"), ("【", "】"), ("*", "*"))
    for left, right in pairs:
        if left == right:
            if text.count(left) % 2 != 0:
                return True
        elif text.count(left) != text.count(right):
            return True
    return False


def verify_text(
    text: str,
    config: Any = None,
    *,
    recent_texts: Iterable[str] = (),
    intent: str = "",
    max_len: int | None = None,
) -> VerifyResult:
    """校验一条主动消息文本，返回清理后的文本与原因码。"""
    cleaned = clean_text(text)
    if not cleaned:
        return VerifyResult(False, E.VERIFY_EMPTY, "内容为空", "")

    # 纯标点 / 纯动作
    if _PUNCT_ONLY.match(cleaned):
        return VerifyResult(False, E.VERIFY_EMPTY, "只有标点", "")
    body = strip_actions(cleaned)
    if _ACTION_ONLY.match(cleaned) or not body.strip() or _PUNCT_ONLY.match(body.strip()):
        return VerifyResult(False, E.VERIFY_ACTION_ONLY, "只有动作描写", cleaned)

    # 泄露提示词/意图
    low = cleaned.lower()
    for pat in _LEAK_PATTERNS:
        if pat.lower() in low:
            return VerifyResult(False, E.VERIFY_INTENT_LEAK, f"包含「{pat}」", cleaned)

    # 模板/客服话术
    if looks_like_template(cleaned):
        return VerifyResult(False, E.VERIFY_TEMPLATE, "像模板或客服话术", cleaned)

    # 括号/动作符号不成对
    if _unbalanced(cleaned):
        return VerifyResult(False, E.VERIFY_UNBALANCED, "括号或动作符号不成对", cleaned)

    # 长度
    limit = max_len
    if limit is None and config is not None:
        try:
            limit = int(config.get_int("max_message_length", 120))
        except Exception:
            limit = 120
    if limit and len(cleaned) > max(10, int(limit)):
        return VerifyResult(False, E.VERIFY_TOO_LONG, f"{len(cleaned)} 字 > {limit}", cleaned)

    # 重复
    norm = normalize(cleaned)
    for old in recent_texts or ():
        if not old:
            continue
        if normalize(str(old)) == norm:
            return VerifyResult(False, E.VERIFY_REPEAT, "与最近发过的一致", cleaned)
        try:
            if similarity(cleaned, str(old)) >= REPEAT_SIMILARITY:
                return VerifyResult(False, E.VERIFY_REPEAT, "与最近发过的过于相似", cleaned)
        except Exception:
            continue

    return VerifyResult(True, E.OK, "", cleaned)
