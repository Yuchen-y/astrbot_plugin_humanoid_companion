"""唯一时间源：时区、本地日、作息阶段、夜间窗口、睡眠窗口。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

try:  # pragma: no cover - 标准库
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# (结束小时, 名称)
PERIODS: list[tuple[int, str]] = [
    (5, "凌晨"),
    (8, "早上"),
    (11, "上午"),
    (13, "中午"),
    (17, "下午"),
    (19, "傍晚"),
    (23, "晚上"),
    (24, "深夜"),
]


def resolve_tz(name: str):
    """解析 IANA 时区，失败回退 UTC+8。"""
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            try:
                return ZoneInfo("Asia/Shanghai")
            except Exception:
                pass
    return timezone(timedelta(hours=8))


def in_hour_window(hour: int, start: int, end: int) -> bool:
    """判断 hour 是否落在 [start, end) 窗口内，支持跨天（如 23 → 6）。"""
    start = int(start) % 24
    end = int(end) % 24
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def window_length_hours(start: int, end: int) -> float:
    start = int(start) % 24
    end = int(end) % 24
    if start == end:
        return 0.0
    if start < end:
        return float(end - start)
    return float(24 - start + end)


class Clock:
    """所有时间判断都走这里，便于测试注入 now_fn。"""

    def __init__(self, tz_name: str = "Asia/Shanghai", now_fn: Callable[[], datetime] | None = None) -> None:
        self.tz_name = tz_name or "Asia/Shanghai"
        self.tz = resolve_tz(self.tz_name)
        self._now_fn = now_fn

    # ------------------------------------------------------------------ 基础
    def now(self) -> datetime:
        if self._now_fn is not None:
            return self._now_fn()
        return datetime.now(self.tz)

    def ts(self) -> int:
        return int(self.now().timestamp())

    def from_ts(self, ts: float) -> datetime:
        return datetime.fromtimestamp(float(ts), tz=self.tz)

    def as_dt(self, value: Any = None) -> datetime:
        """接受 None / datetime / 时间戳，统一成带时区的 datetime。"""
        if value is None:
            return self.now()
        if isinstance(value, datetime):
            return value
        if isinstance(value, (int, float)):
            return self.from_ts(value)
        return self.now()

    def today(self) -> date:
        return self.now().date()

    def today_str(self) -> str:
        return self.now().strftime("%Y-%m-%d")

    def hour(self) -> int:
        return self.now().hour

    def minute(self) -> int:
        return self.now().minute

    # ------------------------------------------------------------------ 窗口
    def is_night(self, night_start: int, night_end: int, now: Any = None) -> bool:
        dt = self.as_dt(now)
        return in_hour_window(dt.hour, night_start, night_end)

    def is_quiet(self, quiet_start: int, quiet_end: int, now: Any = None) -> bool:
        return self.is_night(quiet_start, quiet_end, now)

    def sleep_window(
        self,
        night_start: int,
        night_end: int,
        sleep_need_hours: float,
        max_sleep_hours: float = 0.0,
        now: Any = None,
    ) -> tuple[int, int]:
        """返回当前所处夜晚的睡眠窗口 (start_ts, end_ts)。

        睡眠从夜间窗口起点开始，持续 `sleep_need_hours`；若 `max_sleep_hours > 0`
        则作为硬上限。窗口不跨出「夜晚 + 睡眠需求」的合理范围。
        """
        dt = self.as_dt(now)
        start_h = int(night_start) % 24
        end_h = int(night_end) % 24
        night_len = window_length_hours(start_h, end_h)

        # 找到当前所属夜晚的起点（可能在前一天）
        anchor = dt.replace(hour=start_h, minute=0, second=0, microsecond=0)
        if dt < anchor:
            # 若此刻属于「凌晨段」且处于夜间窗口，则夜晚起点是昨天
            if self.is_night(start_h, end_h, dt):
                anchor = anchor - timedelta(days=1)
        else:
            # 若此刻是晚上但已经过了夜间结束点（例如 23:30 且窗口 23-6），仍以今天为起点
            if not self.is_night(start_h, end_h, dt) and dt.hour >= start_h:
                anchor = dt.replace(hour=start_h, minute=0, second=0, microsecond=0)

        duration = float(sleep_need_hours) if sleep_need_hours and sleep_need_hours > 0 else max(night_len, 7.0)
        if max_sleep_hours and max_sleep_hours > 0:
            duration = min(duration, float(max_sleep_hours))
        # 不短于夜间窗口的 50%（避免配置过小导致睡眠窗口退化）
        if night_len > 0:
            duration = max(duration, night_len * 0.5)
        end = anchor + timedelta(hours=duration)
        return int(anchor.timestamp()), int(end.timestamp())

    def in_sleep_window(
        self,
        night_start: int,
        night_end: int,
        sleep_need_hours: float,
        max_sleep_hours: float = 0.0,
        now: Any = None,
    ) -> bool:
        start_ts, end_ts = self.sleep_window(night_start, night_end, sleep_need_hours, max_sleep_hours, now)
        t = self.as_dt(now).timestamp()
        return start_ts <= t < end_ts

    # ------------------------------------------------------------------ 展示
    def phase_index(self, hour: int | None = None) -> int:
        """0..7 的作息阶段，用于精力恢复倍率。"""
        h = self.now().hour if hour is None else int(hour)
        return min(7, max(0, h // 3))

    def day_period(self, hour: int | None = None) -> str:
        h = self.now().hour if hour is None else int(hour)
        for end, name in PERIODS:
            if h < end:
                return name
        return "深夜"

    def time_text(self, now: Any = None, include_period: bool = True) -> str:
        dt = self.as_dt(now)
        base = f"{dt.strftime('%Y-%m-%d')} {WEEKDAYS[dt.weekday()]} {dt.strftime('%H:%M')}"
        if include_period:
            base += f"（{self.day_period(dt.hour)}）"
        return base

    def local_day_bounds(self, now: Any = None) -> tuple[int, int]:
        dt = self.as_dt(now)
        start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())

    def day_key(self, now: Any = None) -> str:
        return self.as_dt(now).strftime("%Y-%m-%d")

    def hour_key(self, now: Any = None) -> str:
        return self.as_dt(now).strftime("%Y-%m-%d-%H")

    def date_str(self, ts: float) -> str:
        return self.from_ts(ts).strftime("%Y-%m-%d")
