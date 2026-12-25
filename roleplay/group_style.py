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
FEEDBACK_POS_RE = re.compile(r"(?:喜欢听你说|喜欢你说|爱听你说|喜欢听你叫|就喜欢听你说|喜欢说|喜欢叫|爱听|爱看|多说|多来点|记住这个|就这样说)(?P<term>[^\s，。！？,.!?]{1,12})")
FEEDBACK_NEG_RE = re.compile(r"(?:别老|别总是|别一直|不要老|不要再|别再说|别说|别总叫|别叫我|别叫|别老叫)(?:说|叫|喊|用)?(?P<term>[^\s，。！？,.!?]{1,12})")


class GroupStyleManager:
    """群聊黑话与表达风格学习（轻量、计数驱动）。"""

    def __init__(self, config: Config, db: Database, clock: Clock) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ 观察
    def observe(
        self,
        role_id: str,
        scope: str,
        text: str,
        now: int | None = None,
        user_id: str = "",
    ) -> None:
        if not text:
            return
        ts = int(now if now is not None else self.clock.ts())
        if self.config.get_bool("jargon_enabled", True):
            seen: set[str] = set()
            for m in QUOTED_RE.finditer(text):
                term = m.group(1).strip()
                if 1 <= len(term) <= 12 and term not in seen:
                    seen.add(term)
                    self.db.record_term("jargon", role_id, scope, term)
                    self._track_user(role_id, scope, term, user_id)
            for m in LATIN_RE.finditer(text):
                term = m.group(1).strip()
                if term.lower() in {"http", "https", "www", "com", "cn", "html"}:
                    continue
                if term not in seen:
                    seen.add(term)
                    self.db.record_term("jargon", role_id, scope, term)
                    self._track_user(role_id, scope, term, user_id)
        if self.config.get_bool("style_learning_enabled", True):
            for w in STYLE_WORDS:
                if w and w in text:
                    self.db.record_term("style_prefs", role_id, scope, w)
        if self.config.get_bool("style_learning_enabled", True):
            self._record_feedback(role_id, scope, text, ts)

    def _track_user(self, role_id: str, scope: str, term: str, user_id: str) -> None:
        """记录说这个词的不同用户，用于 jargon_min_users 门槛。"""
        uid = str(user_id or "").strip() or "?"
        key = f"jargon_users:{role_id}:{scope}:{term}"
        raw = self.db.get_meta(key)
        users = [str(u) for u in raw] if isinstance(raw, list) else []
        if uid not in users:
            users.append(uid)
            if len(users) > 50:
                users = users[-50:]
            self.db.set_meta(key, users)

    def _record_feedback(self, role_id: str, scope: str, text: str, ts: int) -> None:
        """识别用户对表达的直接纠正：喜欢的记入 style_prefs，讨厌的进入避雷列表。"""
        body = (text or "").strip()
        if len(body) < 3 or len(body) > 120:
            return
        for m in FEEDBACK_POS_RE.finditer(body):
            term = m.group("term").strip()
            for prefix in ("说", "叫", "喊", "用"):
                if term.startswith(prefix) and len(term) > 1:
                    term = term[1:]
            if 1 <= len(term) <= 12:
                self.db.record_term("style_prefs", role_id, scope, term)
        avoid_key = f"style_avoid:{role_id}:{scope}"
        raw = self.db.get_meta(avoid_key)
        avoid = [str(x) for x in raw] if isinstance(raw, list) else []
        changed = False
        for m in FEEDBACK_NEG_RE.finditer(body):
            term = m.group("term").strip()
            if 1 <= len(term) <= 12 and term not in avoid:
                avoid.append(term)
                changed = True
        if changed:
            self.db.set_meta(avoid_key, avoid[-30:])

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
        min_users = max(1, self.config.get_int("jargon_min_users", 2))
        limit = max(0, self.config.get_int("jargon_max_inject", 3))
        if limit <= 0:
            return []
        terms = self.db.list_terms("jargon", role_id, scope=scope, min_count=min_count, limit=max(limit * 4, 12))
        if not terms:
            terms = self.db.list_terms("jargon", role_id, scope="", min_count=min_count, limit=max(limit * 4, 12))
        # 过滤：不同用户数达到门槛；当日注入条数受 jargon_daily_limit 限制
        today = self._today()
        injected_key = f"jargon_injected:{role_id}:{scope}:{today}"
        raw_inj = self.db.get_meta(injected_key)
        injected = [str(x) for x in raw_inj] if isinstance(raw_inj, list) else []
        daily_limit = max(0, self.config.get_int("jargon_daily_limit", 6))
        kept = []
        for t in terms:
            if len(kept) >= limit:
                break
            raw_users = self.db.get_meta(f"jargon_users:{role_id}:{scope}:{t.term}")
            user_count = len(raw_users) if isinstance(raw_users, list) else 0
            if user_count < min_users:
                continue
            if t.term in injected:
                continue
            if daily_limit and len(injected) >= daily_limit:
                break
            kept.append(t)
            injected.append(t.term)
        if not kept:
            return []
        if daily_limit:
            self.db.set_meta(injected_key, injected[-max(daily_limit, 1):])
        lines: list[str] = []
        for t in kept:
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
        raw_avoid = self.db.get_meta(f"style_avoid:{role_id}:{scope}")
        avoid = {str(x) for x in raw_avoid} if isinstance(raw_avoid, list) else set()
        if avoid:
            terms = [t for t in terms if t.term not in avoid]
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
        if self.config.get_bool("enable_chat_awareness", True):
            lines.append("你在群聊里，周围还有其他人也在说话；只回应叫你或和你相关的内容，不必每句都接。")
        lines.extend(self.jargon_lines(role_id, scope))
        lines.extend(self.style_lines(role_id, scope))
        echo = self.echo_line(role_id, scope, user_text)
        if echo:
            lines.append(echo)
        return "\n".join(lines)

    def _today(self) -> str:
        try:
            return self.clock.from_ts(self.clock.ts()).date().isoformat()
        except Exception:
            return ""
