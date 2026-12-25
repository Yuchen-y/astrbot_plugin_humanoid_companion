"""输入状态：根据消息间隔/长度/连续发言粗略判断对方状态，供注入提示。"""

from __future__ import annotations

import logging
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database

logger = logging.getLogger("astrbot_plugin_humanoid_companion")


class InputStateManager:
    """记录每个会话的输入节奏（帧序列），推导“对方刚犹豫/打了很多字/很急”等提示。"""

    def __init__(self, config: Config, db: Database, clock: Clock) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    def _key(self, umo: str) -> str:
        return f"input_state:{umo}"

    def state(self, umo: str) -> dict[str, Any]:
        raw = self.db.get_meta(self._key(umo))
        if isinstance(raw, dict):
            return raw
        return {"frames": [], "last_ts": 0, "last_len": 0, "streak": 0}

    def observe(self, umo: str, text: str, now: int | None = None) -> dict[str, Any]:
        if not self.config.get_bool("input_state_enabled", True):
            return {}
        ts = int(now if now is not None else self.clock.ts())
        st = self.state(umo)
        frames: list[dict[str, Any]] = list(st.get("frames") or [])
        last_ts = int(st.get("last_ts", 0) or 0)
        gap = max(0, ts - last_ts) if last_ts else 0
        length = len((text or "").strip())
        frames.append({"ts": ts, "gap": gap, "len": length})
        max_frames = max(1, self.config.get_int("input_state_max_frames", 60))
        frames = frames[-max_frames:]
        streak = int(st.get("streak", 0) or 0) + 1 if gap and gap <= 60 else 1
        st = {"frames": frames, "last_ts": ts, "last_len": length, "streak": streak}
        self.db.set_meta(self._key(umo), st)
        return st

    def describe(self, umo: str, now: int | None = None) -> str:
        if not self.config.get_bool("input_state_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        st = self.state(umo)
        last_ts = int(st.get("last_ts", 0) or 0)
        timeout = max(5, self.config.get_int("input_state_timeout_seconds", 120))
        if not last_ts or ts - last_ts > timeout:
            return ""
        frames = st.get("frames") or []
        last = frames[-1] if frames else {}
        gap = int(last.get("gap", 0) or 0)
        length = int(last.get("len", 0) or 0)
        streak = int(st.get("streak", 0) or 0)
        bits: list[str] = []
        if gap >= 180:
            bits.append("对方隔了好一会儿才发来这条消息")
        elif gap >= 60:
            bits.append("对方停顿了一下才发来这条消息")
        if length >= 80:
            bits.append("对方打了一大段话，可能很认真或情绪很足")
        elif length <= 2 and gap >= 30:
            bits.append("对方只回了很短的一句，可能有点犹豫或在忙")
        if streak >= 3:
            bits.append("对方连续发了好几条消息，似乎很着急或很想说")
        if not bits:
            return ""
        return "、".join(bits) + "。回应时顺着对方的节奏来。"
