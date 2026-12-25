"""主动冲动（urge）——惰性积分，避免离线爆量与重启重置。

参考 proactive_social 的 desire.py 思路：
- 冲动值随时间按活跃度/好感/心情回填，上限 `URGE_CEILING`；
- 每次结算只回填自上次结算以来的时间（最多 `MAX_CATCHUP_HOURS`），
  避免机器人离线很久后一次性爆量；
- 达到 `FIRE_THRESHOLD` 才允许触发主动消息，发送成功后扣减；
- 状态持久化在 meta `proactive_urge:{umo}`，重启不丢。
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, asdict
from typing import Any

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

FIRE_THRESHOLD = 2.10
FIRE_GATE_SPAN = 0.65
URGE_CEILING = 4.0
BASE_RATE = 0.25
INTEREST_RATE = 1.10
MAX_CATCHUP_HOURS = 6.0
# 基础回填倍率：activity_level=42 时约 0.78/小时 → 约 2.7 小时攒满阈值
RATE_SCALE = 2.5


@dataclass
class UrgeState:
    """单个会话的冲动状态。"""

    value: float = 0.0
    updated_at: int = 0
    last_fire_at: int = 0
    fires_today: int = 0
    day: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "UrgeState":
        if not isinstance(data, dict):
            return cls()
        try:
            return cls(
                value=float(data.get("value", 0.0) or 0.0),
                updated_at=int(data.get("updated_at", 0) or 0),
                last_fire_at=int(data.get("last_fire_at", 0) or 0),
                fires_today=int(data.get("fires_today", 0) or 0),
                day=str(data.get("day", "") or ""),
            )
        except Exception:
            return cls()


class UrgeManager:
    """冲动积分管理器。"""

    def __init__(self, config: Any, db: Any, clock: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ 存取
    def _key(self, umo: str) -> str:
        return f"proactive_urge:{umo}"

    def load(self, umo: str) -> UrgeState:
        try:
            raw = self.db.get_meta(self._key(umo))
        except Exception:
            raw = None
        return UrgeState.from_dict(raw)

    def save(self, umo: str, state: UrgeState) -> None:
        try:
            self.db.set_meta(self._key(umo), state.to_dict())
        except Exception as exc:  # pragma: no cover - 存储失败只记录
            logger.debug("保存冲动状态失败: %s", exc)

    # ------------------------------------------------------------------ 参数
    def _activity(self) -> float:
        try:
            level = float(self.config.get_int("activity_level", 42))
        except Exception:
            level = 42.0
        return max(0.0, min(100.0, level)) / 42.0

    def _interest(self, affinity: float) -> float:
        """好感越高，越容易想起对方（0.6 ~ 1.6）。"""
        try:
            aff = max(0.0, min(100.0, float(affinity)))
        except Exception:
            aff = 50.0
        return (INTEREST_RATE ** (aff / 100.0 * 4.0)) * 0.55

    def _base_rate(self) -> float:
        """基础回填速率（点/小时）。`urge_refill_hours` > 0 时表示「每 N 小时回 1 点」。"""
        try:
            refill = float(self.config.get_float("urge_refill_hours", 1.0))
        except Exception:
            refill = 1.0
        if refill > 0:
            return 1.0 / max(0.1, refill)
        return BASE_RATE * RATE_SCALE

    def _max_gap_seconds(self) -> int:
        try:
            return max(60, int(self.config.get_int("max_gap_minutes", 1440)) * 60)
        except Exception:
            return 86400

    # ------------------------------------------------------------------ 结算
    def _compute(
        self,
        st: UrgeState,
        now: int,
        *,
        affinity: float = 50.0,
        mood_factor: float = 1.0,
        recent_talk_seconds: float = 0.0,
        quiet: bool = False,
        live_cue: bool = False,
        inner_push: float = 0.0,
    ) -> float:
        """在给定状态上计算回填后的冲动值（就地修改 `st`，不落盘）。"""
        # 跨天清零当日计数
        today = self.clock.day_key(now)
        if st.day != today:
            st.day = today
            st.fires_today = 0

        elapsed_hours = max(0.0, (now - st.updated_at) / 3600.0)
        elapsed_hours = min(elapsed_hours, MAX_CATCHUP_HOURS)

        rate = self._base_rate() * self._activity() * self._interest(affinity)
        try:
            rate *= max(0.2, min(2.0, float(mood_factor)))
        except Exception:
            pass
        gain = rate * elapsed_hours

        # 刚聊过 → 冲动下降；安静时段 → 积累变慢
        if recent_talk_seconds > 0:
            gain *= 0.25
        if quiet:
            gain *= 0.5
        if live_cue:
            gain += 0.35
        gain += max(0.0, float(inner_push))

        # 超过 max_gap 没有任何主动消息 → 轻微推动
        if st.last_fire_at and (now - st.last_fire_at) > self._max_gap_seconds():
            gain += 0.6

        st.value = max(0.0, min(URGE_CEILING, st.value + gain))
        st.updated_at = int(now)
        return st.value

    def settle(
        self,
        umo: str,
        now: int,
        *,
        affinity: float = 50.0,
        mood_factor: float = 1.0,
        recent_talk_seconds: float = 0.0,
        quiet: bool = False,
        live_cue: bool = False,
        inner_push: float = 0.0,
    ) -> float:
        """把冲动值回填到 now，返回新的冲动值。"""
        st = self.load(umo)
        now = int(now)
        if st.updated_at <= 0:
            st.updated_at = now
            st.day = self.clock.day_key(now)
            self.save(umo, st)
            return st.value

        value = self._compute(
            st,
            now,
            affinity=affinity,
            mood_factor=mood_factor,
            recent_talk_seconds=recent_talk_seconds,
            quiet=quiet,
            live_cue=live_cue,
            inner_push=inner_push,
        )
        self.save(umo, st)
        return round(value, 4)

    def preview(
        self,
        umo: str,
        now: int,
        *,
        affinity: float = 50.0,
        mood_factor: float = 1.0,
        recent_talk_seconds: float = 0.0,
        quiet: bool = False,
        live_cue: bool = False,
        inner_push: float = 0.0,
    ) -> float:
        """只读预览：不落盘、不改状态，返回「若现在结算」的冲动值（干跑/预览用）。"""
        st = copy.deepcopy(self.load(umo))
        now = int(now)
        if st.updated_at <= 0:
            return round(st.value, 4)
        value = self._compute(
            st,
            now,
            affinity=affinity,
            mood_factor=mood_factor,
            recent_talk_seconds=recent_talk_seconds,
            quiet=quiet,
            live_cue=live_cue,
            inner_push=inner_push,
        )
        return round(value, 4)

    def should_fire(self, umo: str, now: int | None = None) -> bool:
        st = self.load(umo)
        return st.value >= FIRE_THRESHOLD

    def consume(self, umo: str, now: int, *, amount: float = FIRE_THRESHOLD) -> float:
        """发送成功后扣减冲动并记录时间。"""
        st = self.load(umo)
        st.value = max(0.0, st.value - float(amount))
        st.last_fire_at = int(now)
        st.updated_at = int(now)
        today = self.clock.day_key(now)
        if st.day != today:
            st.day = today
            st.fires_today = 0
        st.fires_today += 1
        self.save(umo, st)
        return round(st.value, 4)

    def reset(self, umo: str) -> None:
        try:
            self.db.set_meta(self._key(umo), None)
        except Exception:
            pass

    def summary(self, umo: str, now: int | None = None) -> dict[str, Any]:
        st = self.load(umo)
        return {
            "value": round(st.value, 2),
            "threshold": FIRE_THRESHOLD,
            "ceiling": URGE_CEILING,
            "last_fire_at": st.last_fire_at,
            "fires_today": st.fires_today,
            "ready": st.value >= FIRE_THRESHOLD,
        }
