"""文本工具：token 估算、截断、指纹、归一化、bigram、相似度、模板检测。"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Iterable

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_ACTION_RE = re.compile(r"[（(][^（）()]{0,60}[）)]|\*[^*\n]{1,60}\*")
_PUNCT_RE = re.compile(r"[\s\u3000，。！？、；：,.!?;:~～…—\-_=+*/\\|<>《》「」『』\"'“”‘’\[\]{}()（）]+")
_SENT_RE = re.compile(r"[^。！？!?\n]+[。！？!?]?")

_TEMPLATE_PATTERNS = [
    r"^作为(一个)?(ai|AI|人工智能|语言模型)",
    r"^(好的|好呀|当然|没问题)[，,。!！]?\s*(我|让)",
    r"如果你还有其他问题",
    r"希望这(个|些)(回答|信息|内容)?(对你)?有所帮助",
    r"有什么(我)?可以帮(你|助)",
]


def estimate_tokens(text: str) -> int:
    """粗略 token 估算：中文 1 字 ≈ 1 token，ASCII 4 字符 ≈ 1 token。"""
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return int(cjk + (other + 3) // 4)


def truncate(text: str, max_chars: int, suffix: str = "…") -> str:
    if max_chars <= 0:
        return ""
    text = text or ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)] + suffix


def truncate_tokens(text: str, max_tokens: int, suffix: str = "…") -> str:
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    # 为省略号预留 token（预算允许时），逐字符二分保证估算不超限
    suffix_tokens = estimate_tokens(suffix) if suffix else 0
    budget = max_tokens - suffix_tokens if suffix_tokens < max_tokens else max_tokens
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + (suffix if budget > 0 or not suffix else "")


def fingerprint(*parts: object) -> str:
    h = hashlib.sha1()
    for p in parts:
        h.update(str(p).encode("utf-8", errors="ignore"))
        h.update(b"\x1f")
    return h.hexdigest()


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return _PUNCT_RE.sub("", text)


def bigrams(text: str) -> set[str]:
    norm = normalize(text)
    if len(norm) < 2:
        return {norm} if norm else set()
    return {norm[i : i + 2] for i in range(len(norm) - 1)}


def jaccard(a: str | set[str], b: str | set[str]) -> float:
    sa = a if isinstance(a, set) else bigrams(a)
    sb = b if isinstance(b, set) else bigrams(b)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def similarity(a: str, b: str) -> float:
    """字符 bigram Jaccard + 前缀加权，0..1。"""
    if not a or not b:
        return 0.0
    if a.strip() == b.strip():
        return 1.0
    base = jaccard(a, b)
    if normalize(a).startswith(normalize(b)[:6]) or normalize(b).startswith(normalize(a)[:6]):
        base = min(1.0, base + 0.15)
    return base


def strip_actions(text: str) -> str:
    """去掉 *动作* / （动作） 描述。"""
    return _ACTION_RE.sub("", text or "").strip()


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_RE.findall(text or "") if s.strip()]


def looks_like_template(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    for pat in _TEMPLATE_PATTERNS:
        if re.search(pat, t):
            return True
    return False


def contains_any(text: str, keywords: Iterable[str]) -> bool:
    t = (text or "").lower()
    return any(k and k.lower() in t for k in keywords)


def parse_keywords(raw: str | Iterable[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = (
            raw.replace("\n", ",").replace("，", ",").replace("、", ",").replace("；", ",").replace(";", ",").split(",")
        )
        return [p.strip() for p in parts if p.strip()]
    return [str(p).strip() for p in raw if str(p).strip()]


def clean_reply(text: str) -> str:
    """清理模型输出：去首尾空白、压缩空行、去掉包裹引号。"""
    t = (text or "").strip()
    t = re.sub(r"\n{3,}", "\n\n", t)
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'“”":
        t = t[1:-1].strip()
    return t


def first_json_object(text: str) -> str | None:
    """从文本中提取第一个平衡的 JSON 对象/数组字符串。"""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = t.find(open_ch)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return t[start : i + 1]
    return None


def safe_name(text: str, max_len: int = 120) -> str:
    """把任意字符串转成安全的文件名片段（用于 UMO 等）。"""
    raw = str(text or "").strip()
    out = re.sub(r"[^0-9A-Za-z_.\-]+", "_", raw)
    out = re.sub(r"_+", "_", out).strip("_")
    if not out:
        out = "x"
    return out[:max_len]
