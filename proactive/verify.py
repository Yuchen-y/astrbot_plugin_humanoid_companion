"""主动消息内容校验与分条。

校验在发送前执行（direct 模式在生成后；wake 模式在 on_llm_response 中改写响应文本前）。
任何一道校验失败都会给出原因码，便于 `/companion why` 与自检解释。

P1 增强（见 review/ref_proactive_social.md P1-3）：
- 同事件 / 跨用户 / 在途重复（都用 VERIFY_REPEAT，detail 区分）；
- 拒答话术（VERIFY_TEMPLATE）；
- 无依据的「当下活动/刚看到/刚做完」宣称（VERIFY_FAILED，需要调用方传入证据）；
- 分段校验：先按句末标点分段，逐段查空段/纯动作/纯称呼/长度/泄露，坏段丢弃后再重组；
- 标题行/echo 标签清理（`我：`、`回复：`、`### ...`）。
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

# 拒答/客服兜底话术（P1-3）
_REFUSAL_RE = re.compile(
    r"(?:我(?:不能|无法|没法)(?:帮你|帮助|提供|完成|继续|参与|生成|回答|满足|透露|告诉|讨论|支持|处理|这样做|回答这)"
    r"|(?:很|十分|非常)?(?:抱歉|对不起)[，,]?\s*我(?:不能|无法|没法)"
    r"|作为(?:一个)?(?:AI|人工智能|语言模型|助手)"
    r"|请(?:您|你)?(?:咨询|联系|寻求)(?:专业|相关|其他))",
    re.IGNORECASE,
)

# 无依据的「当下活动/刚看到/刚做完」宣称（P1-3 的证据闸简化版）
_UNGROUNDED_RES = (
    re.compile(
        r"(?:我)?(?:刚|刚刚|刚才)(?:看|听|吃|喝|做|写|买|刷|路|回|醒|起|出门|到|收|拿|完|弄|搞|聊|见|洗|睡|下班|上课|开会|打|玩|逛|读|学|试|拍|剪|修|整理|准备|开始|在)[^，。！？!?\n]{0,16}"
    ),
    re.compile(r"(?:我)?现在(?:正在|在)[^，。！？!?\n]{0,12}"),
    re.compile(r"(?:我)?正在[^，。！？!?\n]{0,12}"),
    re.compile(r"(?:我)?(?:看到|刷到|听说|读到|网上说|新闻说)[^，。！？!?\n]{0,16}"),
)

# 标题行 / echo 标签（P1-3）
_HEADING_LINE = re.compile(r"^\s*(?:#{1,6}\s+.*|\*\*[^*\n]{1,24}\*\*\s*)$")
_BOLD_TITLE = re.compile(r"^\s*\*\*[^*\n]{1,24}\*\*\s*\n+", re.MULTILINE)
_ECHO_LABEL = re.compile(
    r"^\s*(?:我|你|对方|用户|助手|机器人|AI|bot|回复|消息|输出|主动消息)\s*[:：]\s*",
    re.IGNORECASE,
)
_SHORT_HEADER = re.compile(r"^[^\n]{1,14}[:：]\s*\n+")

# 纯称呼/语气词段（分段时直接丢弃，不整条作废）
_VOCATIVE_RE = re.compile(
    r"^(?:[A-Za-z0-9_\u4e00-\u9fff]{1,8})?[，,。.!！~～…\s]*(?:喂|嗯|诶|哎|哈|嗨|嘿|哟|在吗|早|晚安)[，,。.!！~～…\s]*$"
)
_SHORT_VOCATIVE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{1,6}[，,。.!！~～…\s]*$")

# 重复判定阈值（与记忆检索的相似度口径一致）
REPEAT_SIMILARITY = 0.72
CROSS_USER_SIMILARITY = 0.86
SAME_EVENT_SIMILARITY = 0.55
INFLIGHT_SIMILARITY = 0.72
# 单段长度上限：分段后逐段判，整条最多 max_parts 段
DEFAULT_MAX_PARTS = 4


@dataclass
class VerifyResult:
    ok: bool = True
    code: str = E.OK
    detail: str = ""
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "code": self.code, "detail": self.detail, "text": self.text}


def clean_text(text: str) -> str:
    """清理模型输出：去首尾空白、去包裹引号、压缩多余空行、去标题行/echo 标签。"""
    if not text:
        return ""
    s = str(text).strip()
    try:
        s = clean_reply(s)
    except Exception:
        pass
    s = s.strip()
    # 去掉 markdown 标题行 / 单独成行的粗体标题
    if s:
        lines = [ln for ln in s.splitlines() if not _HEADING_LINE.match(ln)]
        s = "\n".join(lines).strip()
    s = _BOLD_TITLE.sub("", s).strip()
    # echo 标签（「我：」「回复：」等），可能连着多层
    for _ in range(3):
        m = _ECHO_LABEL.match(s)
        if not m:
            break
        rest = s[m.end():].strip()
        if not rest:
            break
        s = rest
    # 形如「早安问候：\n正文」的短标题行
    m = _SHORT_HEADER.match(s)
    if m and len(s.splitlines()) > 1:
        rest = s[m.end():].strip()
        if rest:
            s = rest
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


def _is_degenerate_segment(seg: str) -> bool:
    """纯动作/纯标点/纯称呼/过短语气词段：丢弃但不让整条作废。"""
    s = (seg or "").strip()
    if not s:
        return True
    if _PUNCT_ONLY.match(s) or _ACTION_ONLY.match(s):
        return True
    if _VOCATIVE_RE.match(s) or _SHORT_VOCATIVE.match(s):
        return True
    body = strip_actions(s).strip()
    return not body or bool(_PUNCT_ONLY.match(body))


def _repeated_action(text: str) -> str:
    """同一动作描写在一段里重复出现（如「（笑）（笑）」）。"""
    actions = re.findall(r"（[^（）\n]{1,12}）|\([^()\n]{1,12}\)|\*[^*\n]{1,12}\*", text)
    seen: set[str] = set()
    for a in actions:
        key = normalize(a)
        if not key:
            continue
        if key in seen:
            return a
        seen.add(key)
    return ""


def _topic_tokens(text: str) -> set[str]:
    """事件/话题比较用的 2-gram 集合（去标点与常见虚词）。"""
    n = normalize(text)
    n = re.sub(r"[的了呢吧啊呀哦嘛么哈]", "", n)
    if len(n) < 2:
        return {n} if n else set()
    return {n[i : i + 2] for i in range(len(n) - 1)}


def _same_event(cleaned: str, others: Iterable[str]) -> str:
    """同一事件近期说过：2-gram Jaccard 达到阈值即视为同一件事。"""
    mine = _topic_tokens(cleaned)
    if len(mine) < 2:
        return ""
    for old in others or ():
        if not old:
            continue
        if normalize(str(old)) == normalize(cleaned):
            return str(old)
        theirs = _topic_tokens(str(old))
        if len(theirs) < 2:
            continue
        inter = len(mine & theirs)
        union = len(mine | theirs)
        if union and inter / union >= SAME_EVENT_SIMILARITY and inter >= 3:
            return str(old)
    return ""


def _ungrounded_claim(cleaned: str, evidence: Iterable[str]) -> str:
    """找出没有证据支持的「刚…/正在…/看到…」宣称。"""
    ev = " ".join(str(x) for x in (evidence or ()) if x)
    if not ev.strip():
        # 没有任何证据文本 → 任何当下活动宣称都算无依据
        for pat in _UNGROUNDED_RES:
            m = pat.search(cleaned)
            if m:
                return m.group(0)
        return ""
    ev_norm = normalize(ev)
    ev_grams = _topic_tokens(ev)
    for pat in _UNGROUNDED_RES:
        for m in pat.finditer(cleaned):
            claim = m.group(0)
            grams = _topic_tokens(claim)
            # 去掉泛化动词/时间词后看是否有实词与证据重合
            content = {g for g in grams if g not in {"我刚", "刚刚", "刚才", "现在", "正在", "我正", "我在", "我现", "我刚", "看到", "刷到", "听说", "听到"}}
            if content and (content & ev_grams):
                continue
            if normalize(claim) and normalize(claim) in ev_norm:
                continue
            return claim
    return ""


def _max_parts_from_config(config: Any) -> int:
    if config is None:
        return DEFAULT_MAX_PARTS
    try:
        return max(1, int(config.get_int("max_burst_parts", DEFAULT_MAX_PARTS)))
    except Exception:
        return DEFAULT_MAX_PARTS


def _max_len_from_config(config: Any, max_len: int | None) -> int:
    limit = max_len
    if limit is None and config is not None:
        try:
            limit = int(config.get_int("max_message_length", 120))
        except Exception:
            limit = 120
    return max(10, int(limit)) if limit else 120


def verify_text(
    text: str,
    config: Any = None,
    *,
    recent_texts: Iterable[str] = (),
    intent: str = "",
    max_len: int | None = None,
    cross_user_texts: Iterable[str] = (),
    same_event_texts: Iterable[str] = (),
    inflight_texts: Iterable[str] = (),
    evidence: Iterable[str] | None = None,
) -> VerifyResult:
    """校验一条主动消息文本，返回清理后的文本与原因码。

    新增关键字参数均为可选，旧调用方不受影响：
    - `cross_user_texts`：近期发给其他用户的消息（防串台）；
    - `same_event_texts`：近期主动消息事件文本（防同一事件反复说）；
    - `inflight_texts`：同会话在途（pending/unknown）消息文本（防并发重复）；
    - `evidence`：可核验事实来源（日程/状态/最近对话）；传空列表表示「没有任何依据」。
    """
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

    # 拒答/客服兜底话术
    m = _REFUSAL_RE.search(cleaned)
    if m:
        return VerifyResult(False, E.VERIFY_TEMPLATE, f"像拒答话术「{m.group(0)[:16]}」", cleaned)

    # 模板/客服话术
    if looks_like_template(cleaned):
        return VerifyResult(False, E.VERIFY_TEMPLATE, "像模板或客服话术", cleaned)

    # 动作重复（同一动作描写一段里出现两次以上）
    repeated = _repeated_action(cleaned)
    if repeated:
        return VerifyResult(False, E.VERIFY_ACTION_ONLY, f"动作重复「{repeated[:12]}」", cleaned)

    # 括号/动作符号不成对
    if _unbalanced(cleaned):
        return VerifyResult(False, E.VERIFY_UNBALANCED, "括号或动作符号不成对", cleaned)

    # 分段：逐段长度/空段/纯称呼丢弃；整条按「单段上限 × 最大段数」兜底
    limit = _max_len_from_config(config, max_len)
    max_parts = _max_parts_from_config(config)
    segments = split_burst(cleaned, max_parts=max_parts)
    valid = [seg for seg in segments if not _is_degenerate_segment(seg)]
    if not valid:
        # 整条只有一个纯称呼/语气词段（如单独一句「早」「在吗」）时保留它；
        # 只有在多段消息里才把纯称呼段当噪声丢弃。
        valid = [seg for seg in segments if seg.strip()]
    kept: list[str] = []
    for seg in valid:
        if len(seg) > limit:
            return VerifyResult(False, E.VERIFY_TOO_LONG, f"{len(seg)} 字 > {limit}", cleaned)
        kept.append(seg)
    if not kept:
        return VerifyResult(False, E.VERIFY_EMPTY, "分段后没有有效内容", cleaned)
    if len(cleaned) > limit * max_parts:
        return VerifyResult(False, E.VERIFY_TOO_LONG, f"{len(cleaned)} 字 > {limit}×{max_parts}", cleaned)
    final = "".join(kept).strip() or cleaned

    # 重复：最近发过 / 在途 / 跨用户 / 同一事件
    norm = normalize(final)
    for old in recent_texts or ():
        if not old:
            continue
        if normalize(str(old)) == norm:
            return VerifyResult(False, E.VERIFY_REPEAT, "与最近发过的一致", final)
        try:
            if similarity(final, str(old)) >= REPEAT_SIMILARITY:
                return VerifyResult(False, E.VERIFY_REPEAT, "与最近发过的过于相似", final)
        except Exception:
            continue
    for old in inflight_texts or ():
        if not old:
            continue
        if normalize(str(old)) == norm:
            return VerifyResult(False, E.VERIFY_REPEAT, "与在途消息重复", final)
        try:
            if similarity(final, str(old)) >= INFLIGHT_SIMILARITY:
                return VerifyResult(False, E.VERIFY_REPEAT, "与在途消息过于相似", final)
        except Exception:
            continue
    for old in cross_user_texts or ():
        if not old:
            continue
        # 很短的通用句（如「在干嘛呀」「早安」）天然会撞车，不算串台
        if len(norm) < 6:
            continue
        if normalize(str(old)) == norm:
            return VerifyResult(False, E.VERIFY_REPEAT, "与发给其他用户的内容重复", final)
        try:
            if similarity(final, str(old)) >= CROSS_USER_SIMILARITY:
                return VerifyResult(False, E.VERIFY_REPEAT, "与发给其他用户的内容过于相似", final)
        except Exception:
            continue
    hit = _same_event(final, same_event_texts or ())
    if hit:
        return VerifyResult(False, E.VERIFY_REPEAT, "同一事件近期已经说过", final)

    # 无依据的当下活动/见闻宣称（evidence=None 表示调用方没有提供证据语境，跳过）
    if evidence is not None:
        claim = _ungrounded_claim(final, evidence)
        if claim:
            return VerifyResult(False, E.VERIFY_FAILED, f"无依据的当下活动「{claim[:16]}」", final)

    return VerifyResult(True, E.OK, "", final)
