"""输入状态：根据消息间隔/长度/连续发言粗略判断对方状态，供注入提示。

P1-5 增强：
- 节流：`observe` 相邻两次间隔 < `input_state_min_interval_seconds` 时不重复记录；
  `describe` 结果在 `input_state_interval_seconds` 内复用缓存，避免高频注入抖动。
- 输入中提示：`record_typing` 记录"对方正在输入"的时刻（由 main 侧轮询/事件驱动；
  AstrBot 里没有 OneBot set_input_status 的统一入口，无法直接上报，只能本地提示）。
"""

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

    def _cache_key(self, umo: str) -> str:
        return f"input_describe:{umo}"

    def min_interval(self) -> float:
        """两次 observe 的最小间隔（秒）。"""
        try:
            return max(0.0, float(self.config.get_float("input_state_min_interval_seconds", 0.3) or 0.0))
        except (TypeError, ValueError):
            return 0.3

    def poll_interval(self) -> float:
        """describe 的刷新间隔（秒），供 main 侧节流轮询。"""
        try:
            return max(0.0, float(self.config.get_float("input_state_interval_seconds", 0.5) or 0.0))
        except (TypeError, ValueError):
            return 0.5

    def state(self, umo: str) -> dict[str, Any]:
        raw = self.db.get_meta(self._key(umo))
        if isinstance(raw, dict):
            raw.setdefault("frames", [])
            raw.setdefault("last_ts", 0)
            raw.setdefault("last_len", 0)
            raw.setdefault("streak", 0)
            raw.setdefault("typing_ts", 0)
            return raw
        return {"frames": [], "last_ts": 0, "last_len": 0, "streak": 0, "typing_ts": 0}

    def observe(self, umo: str, text: str, now: int | None = None) -> dict[str, Any]:
        if not self.config.get_bool("input_state_enabled", True):
            return {}
        ts = int(now if now is not None else self.clock.ts())
        st = self.state(umo)
        last_ts = int(st.get("last_ts", 0) or 0)
        # 节流：间隔过近不重复记录，避免连发/重复 hook 抖动
        min_gap = self.min_interval()
        if last_ts and min_gap > 0 and 0 <= ts - last_ts < min_gap:
            return st
        frames: list[dict[str, Any]] = list(st.get("frames") or [])
        gap = max(0, ts - last_ts) if last_ts else 0
        length = len((text or "").strip())
        frames.append({"ts": ts, "gap": gap, "len": length})
        max_frames = max(1, self.config.get_int("input_state_max_frames", 60))
        frames = frames[-max_frames:]
        streak = int(st.get("streak", 0) or 0) + 1 if gap and gap <= 60 else 1
        st = {
            "frames": frames,
            "last_ts": ts,
            "last_len": length,
            "streak": streak,
            "typing_ts": 0,
        }
        self.db.set_meta(self._key(umo), st)
        # 新帧到达：清掉描述缓存，确保下一次 describe 反映最新状态
        self.db.set_meta(self._cache_key(umo), {})
        return st

    def record_typing(self, umo: str, now: int | None = None) -> dict[str, Any]:
        """记录"对方正在输入"的时刻；下次 describe 在超时内会提示。"""
        if not self.config.get_bool("input_state_enabled", True):
            return {}
        ts = int(now if now is not None else self.clock.ts())
        st = self.state(umo)
        st["typing_ts"] = ts
        self.db.set_meta(self._key(umo), st)
        self.db.set_meta(self._cache_key(umo), {})
        return st

    def describe(self, umo: str, now: int | None = None) -> str:
        if not self.config.get_bool("input_state_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        # 节流：短时间重复调用复用上次结果
        interval = self.poll_interval()
        cache = self.db.get_meta(self._cache_key(umo))
        if interval > 0 and isinstance(cache, dict):
            try:
                cts = int(cache.get("ts", 0) or 0)
            except (TypeError, ValueError):
                cts = 0
            if cts and 0 <= ts - cts < interval:
                return str(cache.get("text", "") or "")
        st = self.state(umo)
        last_ts = int(st.get("last_ts", 0) or 0)
        typing_ts = int(st.get("typing_ts", 0) or 0)
        timeout = max(5, self.config.get_int("input_state_timeout_seconds", 120))
        fresh_last = bool(last_ts) and ts - last_ts <= timeout
        fresh_typing = bool(typing_ts) and ts - typing_ts <= timeout
        if not fresh_last and not fresh_typing:
            self.db.set_meta(self._cache_key(umo), {"ts": ts, "text": ""})
            return ""
        frames = st.get("frames") or []
        last = frames[-1] if frames else {}
        gap = int(last.get("gap", 0) or 0)
        length = int(last.get("len", 0) or 0)
        streak = int(st.get("streak", 0) or 0)
        bits: list[str] = []
        if fresh_typing and (not fresh_last or typing_ts >= last_ts):
            bits.append("对方正在输入…")
        if fresh_last:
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
            self.db.set_meta(self._cache_key(umo), {"ts": ts, "text": ""})
            return ""
        text = "、".join(bits) + "。回应时顺着对方的节奏来。"
        self.db.set_meta(self._cache_key(umo), {"ts": ts, "text": text})
        return text
