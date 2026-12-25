"""群聊表达：黑话/流行语记录、表达偏好、回声提示。"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.textutil import similarity

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

# 常见群聊表达/语气词（命中即计数）
STYLE_WORDS = (
    "草", "笑死", "绷不住", "离谱", "好家伙", "确实", "有一说一", "绝了", "麻了", "无语",
    "破防", "上头", "急了", "乐", "啊这", "懂的都懂", "6", "233", "hhh", "真的假的", "牛的",
    "？", "啥", "咋", "整活", "摆烂", "摸鱼", "emo", "打call", "awsl", "xswl", "yyds",
)

QUOTED_RE = re.compile(r"[“\"「『]([^”\"」』]{1,12})[”\"」』]")
LATIN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]{2,15})(?![A-Za-z0-9_])")


class GroupStyleManager:
    """群聊黑话与表达风格学习（轻量、计数驱动）。"""

    def __init__(self, config: Config, db: Database, clock: Clock) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ 观察
    def observe(self, role_id: str, scope: str, text: str, now: int | None = None) -> None:
        if not text:
            return
        if self.config.get_bool("jargon_enabled", True):
            seen: set[str] = set()
            for m in QUOTED_RE.finditer(text):
                term = m.group(1).strip()
                if 1 <= len(term) <= 12 and term not in seen:
                    seen.add(term)
                    self.db.record_term("jargon", role_id, scope, term)
            for m in LATIN_RE.finditer(text):
                term = m.group(1).strip()
                if term.lower() in {"http", "https", "www", "com", "cn", "html"}:
                    continue
                if term not in seen:
                    seen.add(term)
                    self.db.record_term("jargon", role_id, scope, term)
        if self.config.get_bool("style_learning_enabled", True):
            for w in STYLE_WORDS:
                if w and w in text:
                    self.db.record_term("style_prefs", role_id, scope, w)

    def observe_bot_reply(self, role_id: str, scope: str, bot_text: str, now: int | None = None) -> None:
        """记录角色自己说过的句子，用于回声检测。"""
        text = (bot_text or "").strip()
        if not text:
            return
        self.db.set_meta(f"last_bot_reply:{role_id}:{scope}", {"text": text[:200], "ts": self.clock.ts()})

    # ------------------------------------------------------------------ 描述
    def jargon_lines(self, role_id: str, scope: str) -> list[str]:
        if not self.config.get_bool("jargon_enabled", True):
            return []
        min_count = max(1, self.config.get_int("jargon_min_occurrences", 4))
        limit = max(0, self.config.get_int("jargon_max_inject", 3))
        if limit <= 0:
            return []
        terms = self.db.list_terms("jargon", role_id, scope=scope, min_count=min_count, limit=limit)
        if not terms:
            terms = self.db.list_terms("jargon", role_id, scope="", min_count=min_count, limit=limit)
        lines: list[str] = []
        for t in terms:
            if t.meaning:
                lines.append(f"{t.term}（{t.meaning}）")
            else:
                lines.append(t.term)
        if not lines:
            return []
        return ["群里常说的词：" + "、".join(lines) + "。你偶尔可以自然地用一下，但不要刻意。"]

    def style_lines(self, role_id: str, scope: str) -> list[str]:
        if not self.config.get_bool("style_learning_enabled", True):
            return []
        limit = max(0, self.config.get_int("style_max_inject", 5))
        if limit <= 0:
            return []
        terms = self.db.list_terms("style_prefs", role_id, scope=scope, min_count=1, limit=limit)
        if not terms:
            terms = self.db.list_terms("style_prefs", role_id, scope="", min_count=1, limit=limit)
        if not terms:
            return []
        words = "、".join(t.term for t in terms)
        return [f"群里常见的语气：" + words + "。可以少量借用，保持自己的说话习惯。"] if words else []

    def echo_line(self, role_id: str, scope: str, user_text: str, now: int | None = None) -> str:
        """如果对方重复/模仿了角色上一句，给出提示。"""
        if not self.config.get_bool("reply_echo_enabled", True):
            return ""
        raw = self.db.get_meta(f"last_bot_reply:{role_id}:{scope}")
        if not isinstance(raw, dict):
            return ""
        prev = str(raw.get("text", "") or "")
        if not prev or not user_text:
            return ""
        sim = similarity(prev, user_text)
        if sim >= 0.6:
            return "对方好像在重复或模仿你上一句话，可能是调侃/回声，可以自然地接梗，不要重复解释。"
        return ""

    def describe(self, role_id: str, scope: str, user_text: str = "") -> str:
        if not self.config.get_bool("group_style_enabled", True):
            return ""
        lines: list[str] = []
        lines.extend(self.jargon_lines(role_id, scope))
        lines.extend(self.style_lines(role_id, scope))
        echo = self.echo_line(role_id, scope, user_text)
        if echo:
            lines.append(echo)
        return "\n".join(lines)
