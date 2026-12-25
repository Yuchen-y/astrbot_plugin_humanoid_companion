"""日程：每日生成、当前活动、过程日志同步、睡觉判定、描述。"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import ScheduleSlot
from ..core.provider import Provider
from ..core.provider import parse_json_object
from .persona import Persona

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

SCHEDULE_SYSTEM = """你是一个生活日程规划器。根据角色设定与日期，为角色安排一天的生活日程。
输出 JSON：{"slots": [{"start": "HH:MM", "end": "HH:MM", "activity": "活动", "place": "地点"}]}
要求：
1. 覆盖 00:00 到 24:00，首尾相接，不重叠、不留空档；每段 30~180 分钟。
2. 夜间 23:00-07:00 安排睡觉（除非角色设定是夜猫子）。
3. 活动要具体、生活化（如：赖床、吃早餐、通勤、上课、写作业、打游戏、追剧、散步、洗澡、刷手机）。
4. 地点简短（如：家、学校、公司、路上、便利店、公园）。
5. 只输出 JSON，不要解释。
"""

GRANULARITY_HINT = {
    "fixed": "时间按 30 分钟对齐。",
    "hourly": "时间按整点对齐。",
    "flexible": "时间可以灵活安排。",
}

DEFAULT_SLOTS: list[tuple[str, str, str, str]] = [
    ("00:00", "07:00", "睡觉", "家"),
    ("07:00", "07:40", "起床洗漱", "家"),
    ("07:40", "08:20", "吃早餐", "家"),
    ("08:20", "09:00", "通勤", "路上"),
    ("09:00", "12:00", "学习/工作", "学校/公司"),
    ("12:00", "13:00", "吃午饭", "食堂/家"),
    ("13:00", "14:00", "午休", "家"),
    ("14:00", "18:00", "学习/工作", "学校/公司"),
    ("18:00", "19:00", "吃晚饭", "家"),
    ("19:00", "22:00", "自由活动", "家"),
    ("22:00", "23:00", "洗漱放松", "家"),
    ("23:00", "24:00", "刷手机准备睡觉", "家"),
]


def _hm_to_min(hm: str) -> int | None:
    try:
        parts = str(hm).strip().split(":")
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        if not (0 <= h <= 24 and 0 <= m < 60):
            return None
        return h * 60 + m
    except Exception:
        return None


def _min_to_hm(minutes: int) -> str:
    minutes = max(0, min(24 * 60, int(minutes)))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


class ScheduleManager:
    """每日日程生成与当前活动描述。"""

    def __init__(
        self,
        config: Config,
        db: Database,
        clock: Clock,
        persona: Persona,
        provider: Provider | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.persona = persona
        self.provider = provider
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, role_id: str) -> asyncio.Lock:
        if role_id not in self._locks:
            self._locks[role_id] = asyncio.Lock()
        return self._locks[role_id]

    # ------------------------------------------------------------------ 生成
    def day_bounds(self, now: int | None = None) -> tuple[int, int]:
        ts = int(now if now is not None else self.clock.ts())
        return self.clock.local_day_bounds(ts)

    def has_day(self, role_id: str, now: int | None = None) -> bool:
        start, end = self.day_bounds(now)
        return bool(self.db.schedule_slots(role_id, start, end))

    async def ensure_today(self, role_id: str, umo: str = "", now: int | None = None) -> bool:
        """确保当天有日程；没有则生成。返回是否新生成。"""
        if not self.config.get_bool("schedule_enabled", True):
            return False
        if self.has_day(role_id, now):
            return False
        async with self._lock(role_id):
            if self.has_day(role_id, now):
                return False
            return await self._generate(role_id, umo, now)

    async def regenerate(self, role_id: str, umo: str = "", now: int | None = None) -> bool:
        start, end = self.day_bounds(now)
        self.db.clear_schedule(role_id, from_ts=start)
        return await self._generate(role_id, umo, now)

    async def _generate(self, role_id: str, umo: str, now: int | None = None) -> bool:
        start, end = self.day_bounds(now)
        ts = int(now if now is not None else self.clock.ts())
        date = self.clock.from_ts(ts).strftime("%Y-%m-%d")
        weekday = self.clock.from_ts(ts).strftime("%A")
        slots: list[dict[str, Any]] = []
        if self.provider is not None and self.config.get_bool("use_llm_schedule", True):
            slots = await self._generate_llm(role_id, umo, date, weekday, start, end)
        if not slots:
            slots = self._template_slots(start)
        saved = self.db.replace_schedule(role_id, start, end, slots)
        if saved:
            self.db.set_meta(f"schedule_date:{role_id}", date)
            self.db.add_audit("schedule", "generate", f"{role_id} {date} {saved} slots")
        return bool(saved)

    async def _generate_llm(
        self, role_id: str, umo: str, date: str, weekday: str, start: int, end: int
    ) -> list[dict[str, Any]]:
        if self.provider is None:
            return []
        granularity = self.config.get_str("schedule_time_granularity") or "flexible"
        extra = self.config.get_text("schedule_prompt_extra").strip()
        prompt = (
            f"日期：{date}（{weekday}）。\n"
            f"请为角色安排这一天的日程。{GRANULARITY_HINT.get(granularity, '')}\n"
            f"活动段数不超过 {max(4, self.config.get_int('schedule_max_slots', 96))} 段。"
        )
        if extra:
            prompt += f"\n补充要求：{extra}"
        res = await self.provider.chat(
            prompt,
            system_prompt=SCHEDULE_SYSTEM + "\n" + self.persona.system_prompt(),
            umo=umo,
            purpose="schedule",
            provider_name=self.config.get_str("life_llm_provider_id").strip(),
        )
        if not res.ok:
            return []
        data = parse_json_object(res.text)
        if not data:
            return []
        raw_slots = data.get("slots")
        if not isinstance(raw_slots, list):
            return []
        parsed = self._normalize_slots(raw_slots, start)
        return parsed

    def _normalize_slots(self, raw_slots: list[Any], day_start: int) -> list[dict[str, Any]]:
        """把 HH:MM 槽位转成绝对时间并补齐空档。"""
        day_end = day_start + 86400
        items: list[tuple[int, int, str, str]] = []
        for item in raw_slots:
            if not isinstance(item, dict):
                continue
            s = _hm_to_min(str(item.get("start", "")))
            e = _hm_to_min(str(item.get("end", "")))
            if s is None or e is None or e <= s:
                continue
            activity = str(item.get("activity", "") or "").strip()[:80]
            place = str(item.get("place", "") or "").strip()[:40]
            if not activity:
                continue
            items.append((s, e, activity, place))
        if not items:
            return []
        items.sort(key=lambda x: x[0])
        # 限制最大段数
        max_slots = max(4, self.config.get_int("schedule_max_slots", 96))
        if len(items) > max_slots:
            items = items[:max_slots]
        # 去掉重叠，补齐空档
        filled: list[tuple[int, int, str, str]] = []
        cursor = 0
        for s, e, activity, place in items:
            s = max(s, cursor)
            if s >= e:
                continue
            if s > cursor:
                filled.append((cursor, s, "发呆/休息", ""))
            filled.append((s, e, activity, place))
            cursor = e
        if cursor < 24 * 60:
            filled.append((cursor, 24 * 60, "休息", ""))
        result: list[dict[str, Any]] = []
        for s, e, activity, place in filled:
            result.append(
                {
                    "start_ts": day_start + s * 60,
                    "end_ts": day_start + e * 60,
                    "activity": activity,
                    "place": place,
                    "status": "planned",
                }
            )
        return result

    def _template_slots(self, day_start: int) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for s, e, activity, place in DEFAULT_SLOTS:
            s_min = _hm_to_min(s)
            e_min = _hm_to_min(e)
            if s_min is None or e_min is None:
                continue
            result.append(
                {
                    "start_ts": day_start + s_min * 60,
                    "end_ts": day_start + e_min * 60,
                    "activity": activity,
                    "place": place,
                    "status": "planned",
                }
            )
        return result

    # ------------------------------------------------------------------ 当前/下一个
    def current(self, role_id: str, now: int | None = None) -> ScheduleSlot | None:
        ts = int(now if now is not None else self.clock.ts())
        return self.db.current_slot(role_id, ts)

    def next(self, role_id: str, now: int | None = None) -> ScheduleSlot | None:
        ts = int(now if now is not None else self.clock.ts())
        return self.db.next_slot(role_id, ts)

    def is_sleeping(self, role_id: str, now: int | None = None) -> bool:
        ts = int(now if now is not None else self.clock.ts())
        slot = self.current(role_id, ts)
        if slot is not None and "睡" in (slot.activity or ""):
            return True
        if self.config.get_bool("night_mode_enabled", True):
            ns = self.config.get_int("night_start_hour", 23)
            ne = self.config.get_int("night_end_hour", 6)
            return self.clock.in_sleep_window(
                ns,
                ne,
                self.config.get_float("sleep_need_hours", 8.0),
                self.config.get_float("max_sleep_hours", 0.0),
                ts,
            )
        return False

    # ------------------------------------------------------------------ 过程同步
    def sync_process(self, role_id: str, now: int | None = None) -> None:
        """把当前日程同步到过程日志（用于久坐/当前活动统计）。"""
        ts = int(now if now is not None else self.clock.ts())
        slot = self.current(role_id, ts)
        proc = self.db.current_process(role_id)
        if slot is None:
            if proc is not None:
                self.db.end_current_process(role_id, ts)
            return
        if self.is_sleeping(role_id, ts):
            if proc is not None:
                self.db.end_current_process(role_id, ts)
            return
        if proc is not None and (proc.activity or "") == (slot.activity or ""):
            return
        if proc is not None:
            self.db.end_current_process(role_id, ts)
        self.db.start_process(role_id, slot.activity or "", ts)
        self.db.prune_processes(role_id, max(1, self.config.get_int("process_history_limit", 20)))

    # ------------------------------------------------------------------ 描述
    def describe_current(self, role_id: str, now: int | None = None) -> str:
        if not self.config.get_bool("life_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        slot = self.current(role_id, ts)
        time_text = self.clock.time_text(ts)
        if slot is None:
            return f"现在是{time_text}。"
        activity = slot.activity or "休息"
        place = slot.place or ""
        if self.is_sleeping(role_id, ts):
            return f"现在是{time_text}，你正在睡觉。"
        line = f"现在是{time_text}，你正在{activity}"
        if place:
            line += f"（{place}）"
        line += "。"
        return line

    def describe_next(self, role_id: str, now: int | None = None) -> str:
        if not self.config.get_bool("life_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        slot = self.next(role_id, ts)
        if slot is None:
            return ""
        start = self.clock.from_ts(slot.start_ts).strftime("%H:%M")
        return f"接下来 {start} 你打算{slot.activity or '休息'}。"

    def describe(self, role_id: str, now: int | None = None) -> str:
        parts = [self.describe_current(role_id, now), self.describe_next(role_id, now)]
        return "\n".join(p for p in parts if p)

    def today_slots(self, role_id: str, now: int | None = None) -> list[ScheduleSlot]:
        start, end = self.day_bounds(now)
        return self.db.schedule_slots(role_id, start, end)

    def format_slots(self, role_id: str, now: int | None = None) -> str:
        slots = self.today_slots(role_id, now)
        if not slots:
            return "今天还没有日程。"
        lines: list[str] = []
        for s in slots:
            st = self.clock.from_ts(s.start_ts).strftime("%H:%M")
            et = self.clock.from_ts(s.end_ts).strftime("%H:%M")
            place = f"（{s.place}）" if s.place else ""
            lines.append(f"{st}-{et} {s.activity}{place}")
        return "\n".join(lines)
