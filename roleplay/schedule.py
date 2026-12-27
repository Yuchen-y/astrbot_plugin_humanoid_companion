"""日程：每日生成、当前活动、过程日志同步、睡觉判定、描述、临时事件与手头未完成的事。"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import re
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
输出 JSON：{"slots": [{"start": "HH:MM", "end": "HH:MM", "activity": "活动", "place": "地点", "ongoing": "跨天未完成的事（没有就空，≤40字）"}]}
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

# ---------------------------------------------------------------------- 问才报备（P0-3）
# 参考 humanoid_life main.py:1244-1281 的问句表；命中后才报“当前在做什么”。
_ASKS_ABOUT_NOW = (
    "干嘛", "干啥", "干什么", "做什么", "做什么呢", "在做什么", "在干什么",
    "忙什么", "忙啥", "忙不忙", "在忙", "忙吗", "在忙吗", "有没有在忙",
    "这会儿在", "现在在", "今天在", "最近在", "在不在忙",
)

# 参考 humanoid_life main.py:1308-1325；问“你今天/身体/睡得怎么样”时给的当天概况。
_ASKS_ABOUT_SELF = (
    "你今天", "今天怎么样", "过得怎么样", "过得如何", "都做了什么", "做了些什么",
    "累不累", "累吗", "困不困", "饿不饿", "睡得好", "睡好没", "睡够", "睡得", "睡了多久", "身体",
    "心情", "感觉怎么样", "还好吗", "难受吗", "不舒服吗", "是不是累了",
)

# 参考 humanoid_life main.py:1243-1261 的活动头部说法
_ACT_HEADS: list[tuple[str, str]] = [
    ("睡", "睡着了"),
    ("吃", "在吃饭"),
    ("学习", "在学习"),
    ("工作", "在工作"),
    ("上课", "在上课"),
    ("通勤", "在路上"),
    ("休息", "在休息"),
    ("自由活动", "在放松"),
]
_NOUN_EVENTS = {"睡眠": "睡着了"}

# 手头未完成的事（参考 humanoid/services/schedule.py:2629-2782）
ONGOING_MAX = 3
ONGOING_TTL_DAYS = 4


def asks_about_now(text: str) -> bool:
    t = str(text or "")
    return any(k in t for k in _ASKS_ABOUT_NOW)


def asks_about_self(text: str) -> bool:
    t = str(text or "")
    return any(k in t for k in _ASKS_ABOUT_SELF)


def _ongoing_stem(text: str) -> str:
    """用于去重：去掉标点/进度数字后取前 12 字。"""
    keep = [ch for ch in str(text or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"]
    return "".join(keep)[:12]


def _load_meta(meta_json: Any) -> dict[str, Any]:
    if isinstance(meta_json, dict):
        return meta_json
    try:
        data = json.loads(str(meta_json or "{}"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _fmt_hours(hours: float) -> str:
    try:
        val = round(float(hours), 1)
    except Exception:
        val = 0.0
    if abs(val - int(val)) < 1e-6:
        return str(int(val))
    return f"{val:.1f}"


def _custom_slot_re() -> re.Pattern[str]:
    return re.compile(
        r"^\s*(\d{1,2}:\d{2})\s*[-~—–至]\s*(\d{1,2}:\d{2})\s*[|｜]?\s*(.*)$"
    )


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

    async def regenerate(
        self,
        role_id: str,
        umo: str = "",
        now: int | None = None,
        force: bool = True,
    ) -> bool:
        """重排当天日程。force=False 时受 schedule_min_interval_minutes 冷却限制。"""
        ts = int(now if now is not None else self.clock.ts())
        if not force:
            gen = int(self.db.get_meta(f"schedule_generated_at:{role_id}", 0) or 0)
            min_interval = max(0, self.config.get_int("schedule_min_interval_minutes", 30)) * 60
            if gen and 0 <= ts - gen < min_interval:
                return False
        start, end = self.day_bounds(ts)
        self.db.clear_schedule(role_id, from_ts=start)
        return await self._generate(role_id, umo, now)

    def planning_window(self, role_id: str, now: int | None = None) -> tuple[int, int]:
        """当天日程的刷新/重排窗口：生成后 [min_interval, max_interval] 分钟。"""
        ts = int(now if now is not None else self.clock.ts())
        gen = int(self.db.get_meta(f"schedule_generated_at:{role_id}", 0) or 0)
        base = gen or ts
        lo = max(0, self.config.get_int("schedule_min_interval_minutes", 30))
        hi = max(lo, self.config.get_int("schedule_max_interval_minutes", 60))
        return base + lo * 60, base + hi * 60

    def refresh_due(self, role_id: str, now: int | None = None) -> bool:
        """当天日程已过重排窗口且当前没有正在进行的段时，才需要重排。"""
        if not self.config.get_bool("schedule_enabled", True):
            return False
        ts = int(now if now is not None else self.clock.ts())
        if not self.has_day(role_id, ts):
            return False
        _lo, hi = self.planning_window(role_id, ts)
        if ts < hi:
            return False
        return self.current(role_id, ts) is None

    async def maybe_refresh(self, role_id: str, umo: str = "", now: int | None = None) -> bool:
        """重排窗口到期且日程断档时自动重排；否则跳过。"""
        if not self.refresh_due(role_id, now):
            return False
        return await self.regenerate(role_id, umo, now, force=True)

    async def _generate(self, role_id: str, umo: str, now: int | None = None) -> bool:
        start, end = self.day_bounds(now)
        ts = int(now if now is not None else self.clock.ts())
        date = self.clock.from_ts(ts).strftime("%Y-%m-%d")
        weekday = self.clock.from_ts(ts).strftime("%A")
        slots: list[dict[str, Any]] = []
        custom = self._custom_slots(start)
        if custom:
            slots = custom
        elif self.provider is not None and self.config.get_bool("use_llm_schedule", True):
            slots = await self._generate_llm(role_id, umo, date, weekday, start, end)
        if not slots:
            slots = self._template_slots(start)
        saved = self.db.replace_schedule(role_id, start, end, slots)
        if saved:
            self.db.set_meta(f"schedule_date:{role_id}", date)
            self.db.set_meta(f"schedule_generated_at:{role_id}", ts)
            self.db.add_audit("schedule", "generate", f"{role_id} {date} {saved} slots")
            # 同步日程里带的“跨天未完成的事”
            cur = self.db.current_slot(role_id, ts)
            if cur is not None:
                self._sync_ongoing_from_slot(role_id, cur, ts)
        return bool(saved)

    async def _generate_llm(
        self, role_id: str, umo: str, date: str, weekday: str, start: int, end: int
    ) -> list[dict[str, Any]]:
        if self.provider is None:
            return []
        granularity = self.config.get_str("schedule_time_granularity") or "flexible"
        extra = self.config.get_text("schedule_prompt_extra").strip()
        free = self.config.get_bool("schedule_free_planning", True)
        min_d = max(5, self.config.get_int("schedule_min_interval_minutes", 30))
        max_d = max(min_d, self.config.get_int("schedule_max_interval_minutes", 60))
        prompt = f"日期：{date}（{weekday}）。\n请为角色安排这一天的日程。"
        if free:
            prompt += "时间可以自由安排，不必整点对齐。"
        else:
            prompt += GRANULARITY_HINT.get(granularity, "")
        prompt += f"\n每段活动时长控制在 {min_d}~{max_d} 分钟之间（睡觉等长段可例外）。"
        prompt += (
            f"\n活动段数不超过 {max(4, self.config.get_int('schedule_max_slots', 96))} 段。"
        )
        if extra:
            prompt += f"\n补充要求：{extra}"
        system = SCHEDULE_SYSTEM
        if self.config.get_bool("schedule_use_persona", True):
            persona_text = self.persona.system_prompt(role_id)
            if persona_text:
                system += "\n" + persona_text
        res = await self.provider.chat(
            prompt,
            system_prompt=system,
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
        items: list[tuple[int, int, str, str, str]] = []
        for item in raw_slots:
            if not isinstance(item, dict):
                continue
            s = _hm_to_min(str(item.get("start", "")))
            e = _hm_to_min(str(item.get("end", "")))
            if s is None or e is None or e <= s:
                continue
            activity = str(item.get("activity", "") or "").strip()[:80]
            place = str(item.get("place", "") or "").strip()[:40]
            ongoing = str(item.get("ongoing", "") or "").strip()[:40]
            if not activity:
                continue
            items.append((s, e, activity, place, ongoing))
        if not items:
            return []
        items.sort(key=lambda x: x[0])
        # 限制最大段数
        max_slots = max(4, self.config.get_int("schedule_max_slots", 96))
        if len(items) > max_slots:
            items = items[:max_slots]
        # 去掉重叠，补齐空档
        filled: list[tuple[int, int, str, str, str]] = []
        cursor = 0
        for s, e, activity, place, ongoing in items:
            s = max(s, cursor)
            if s >= e:
                continue
            if s > cursor:
                filled.append((cursor, s, "发呆/休息", "", ""))
            filled.append((s, e, activity, place, ongoing))
            cursor = e
        if cursor < 24 * 60:
            filled.append((cursor, 24 * 60, "休息", "", ""))
        result: list[dict[str, Any]] = []
        for s, e, activity, place, ongoing in filled:
            slot: dict[str, Any] = {
                "start_ts": day_start + s * 60,
                "end_ts": day_start + e * 60,
                "activity": activity,
                "place": place,
                "status": "planned",
            }
            if ongoing:
                slot["meta"] = {"ongoing": ongoing}
            result.append(slot)
        return result

    def _custom_slots(self, day_start: int) -> list[dict[str, Any]]:
        """从 schedule_custom_slots 解析用户自定义日程；空/全非法时返回 []（回退自动生成）。

        每项形如 `HH:MM-HH:MM 活动` 或 `HH:MM-HH:MM 活动|地点`，按时间排序并自动补齐空档。
        """
        raw = self.config.get_list("schedule_custom_slots")
        items: list[dict[str, Any]] = []
        for entry in raw:
            text = str(entry or "").strip()
            if not text:
                continue
            m = _custom_slot_re().match(text)
            if not m:
                continue
            s_text, e_text, rest = m.group(1), m.group(2), (m.group(3) or "").strip()
            rest = rest.replace("｜", "|")
            activity, _, place = rest.partition("|")
            activity = activity.strip()[:80]
            place = place.strip()[:40]
            if not activity:
                continue
            items.append(
                {
                    "start": s_text,
                    "end": e_text,
                    "activity": activity,
                    "place": place,
                }
            )
        if not items:
            return []
        return self._normalize_slots(items, day_start)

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

    # ------------------------------------------------------------------ 手头未完成的事
    def _ongoing_key(self, role_id: str) -> str:
        return f"ongoing_tasks:{role_id}"

    def _ongoing_raw(self, role_id: str) -> list[dict[str, Any]]:
        raw = self.db.get_meta(self._ongoing_key(role_id))
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict) and str(item.get("what", "") or "").strip():
                out.append({"what": str(item["what"]).strip(), "at": int(item.get("at", 0) or 0)})
        return out

    def note_ongoing(self, role_id: str, text: str, now: int | None = None) -> None:
        """记录一件“跨天未完成的事”；同义条目去重并刷新时间，最多保留 ONGOING_MAX 条。"""
        what = str(text or "").strip()[:40]
        if not what:
            return
        ts = int(now if now is not None else self.clock.ts())
        stem = _ongoing_stem(what)
        items = self._ongoing_raw(role_id)
        hit = False
        for item in items:
            if _ongoing_stem(item["what"]) == stem:
                item["what"] = what
                item["at"] = ts
                hit = True
                break
        if not hit:
            items.append({"what": what, "at": ts})
        items.sort(key=lambda x: int(x.get("at", 0) or 0), reverse=True)
        items = items[:ONGOING_MAX]
        self.db.set_meta(self._ongoing_key(role_id), items)

    def _sync_ongoing_from_slot(self, role_id: str, slot: Any, ts: int) -> None:
        meta = _load_meta(getattr(slot, "meta_json", "{}"))
        ongoing = str(meta.get("ongoing", "") or "").strip()
        if ongoing:
            self.note_ongoing(role_id, ongoing, ts)

    def ongoing_tasks(self, role_id: str, now: int | None = None) -> list[dict[str, Any]]:
        """TTL 内未完成的事，按记录时间新→旧。"""
        ts = int(now if now is not None else self.clock.ts())
        items = self._ongoing_raw(role_id)
        ttl = ONGOING_TTL_DAYS * 86400
        alive = [it for it in items if ts - int(it.get("at", 0) or 0) <= ttl]
        alive.sort(key=lambda x: int(x.get("at", 0) or 0), reverse=True)
        return alive[:ONGOING_MAX]

    def ongoing_line(self, role_id: str, now: int | None = None) -> str:
        tasks = self.ongoing_tasks(role_id, now)
        if not tasks:
            return ""
        return "你手上还没做完的事：" + "、".join(t["what"] for t in tasks) + "。"

    # ------------------------------------------------------------------ 临时事件（P1-4）
    def _event_key(self, role_id: str) -> str:
        return f"temp_event:{role_id}"

    def push_event(
        self,
        role_id: str,
        activity: str,
        place: str = "",
        minutes: int | None = None,
        now: int | None = None,
        continue_after: bool = True,
    ) -> dict[str, Any]:
        """临时插一件事（覆盖当前日程）；TTL 到期自动回到原日程。

        continue_after=True 时按 schedule_continue_minutes 顺延原日程，事件结束后
        原活动还在继续，而不是立刻跳到下一段。
        """
        ts = int(now if now is not None else self.clock.ts())
        act = str(activity or "").strip()[:60]
        if not act:
            return {}
        ttl_min = max(1, self.config.get_int("schedule_event_ttl_minutes", 30))
        dur = int(minutes if minutes is not None else ttl_min)
        dur = max(1, dur)
        if continue_after:
            self.continue_current(role_id, now=ts)
        ev = {
            "activity": act,
            "place": str(place or "").strip()[:40],
            "start": ts,
            "end": ts + dur * 60,
            "minutes": dur,
        }
        self.db.set_meta(self._event_key(role_id), ev)
        self.db.add_audit("schedule", "event", f"{role_id} {act} {dur}m")
        return ev

    def temp_event(self, role_id: str, now: int | None = None) -> dict[str, Any]:
        """当前生效的临时事件；过期自动清理。"""
        ts = int(now if now is not None else self.clock.ts())
        raw = self.db.get_meta(self._event_key(role_id))
        if not isinstance(raw, dict):
            return {}
        try:
            start = int(raw.get("start", 0) or 0)
            end = int(raw.get("end", 0) or 0)
        except (TypeError, ValueError):
            self.db.delete_meta(self._event_key(role_id))
            return {}
        if ts >= end:
            self.db.delete_meta(self._event_key(role_id))
            return {}
        if ts < start:
            return {}
        return raw

    def cancel_event(self, role_id: str) -> None:
        self.db.delete_meta(self._event_key(role_id))

    def continue_current(
        self, role_id: str, minutes: int | None = None, now: int | None = None
    ) -> int:
        """把当前正在进行的日程段延长 schedule_continue_minutes 分钟，返回新的结束时间。"""
        ts = int(now if now is not None else self.clock.ts())
        slot = self.db.current_slot(role_id, ts)
        if slot is None:
            return 0
        extra = minutes if minutes is not None else self.config.get_int("schedule_continue_minutes", 45)
        extra = max(1, int(extra))
        new_end = int(slot.end_ts) + extra * 60
        try:
            self.db._exec("UPDATE schedule_slots SET end_ts=? WHERE id=?", (new_end, int(slot.id)))
        except Exception as exc:
            logger.debug("延长日程失败: %s", exc)
            return 0
        self.db.add_audit("schedule", "continue", f"{role_id} {slot.activity} +{extra}m")
        return new_end

    # ------------------------------------------------------------------ 当前/下一个
    def current(self, role_id: str, now: int | None = None) -> ScheduleSlot | None:
        ts = int(now if now is not None else self.clock.ts())
        ev = self.temp_event(role_id, ts)
        if ev:
            return ScheduleSlot(
                role_id=role_id,
                start_ts=int(ev.get("start", ts) or ts),
                end_ts=int(ev.get("end", ts) or ts),
                activity=str(ev.get("activity", "") or ""),
                place=str(ev.get("place", "") or ""),
                status="event",
            )
        return self.db.current_slot(role_id, ts)

    def next(self, role_id: str, now: int | None = None) -> ScheduleSlot | None:
        ts = int(now if now is not None else self.clock.ts())
        return self.db.next_slot(role_id, ts)

    def is_sleeping(self, role_id: str, now: int | None = None) -> bool:
        ts = int(now if now is not None else self.clock.ts())
        ev = self.temp_event(role_id, ts)
        if ev:
            return "睡" in (ev.get("activity", "") or "")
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
    def _last_interaction(self, role_id: str) -> int:
        """用户最近一次交互时间：优先 meta；未接线 note_user_interaction 时回退到最近 turn 事件。"""
        try:
            val = int(self.db.get_meta(f"last_user_at:{role_id}", 0) or 0)
            if val:
                return val
        except Exception:
            pass
        try:
            rows = self.db._query(
                "SELECT MAX(ts) AS m FROM events WHERE role_id=? AND kind='turn' AND text != ''",
                (role_id,),
            )
            if rows and rows[0]["m"]:
                ts = int(rows[0]["m"])
                self.db.set_meta(f"last_user_at:{role_id}", ts)
                return ts
        except Exception:
            pass
        return 0

    def note_user_interaction(self, role_id: str, now: int | None = None) -> None:
        """记录用户最近一次交互时间；供 `sync_process` 的切换冷却使用。"""
        ts = int(now if now is not None else self.clock.ts())
        try:
            prev = int(self.db.get_meta(f"last_user_at:{role_id}", 0) or 0)
            if ts >= prev:
                self.db.set_meta(f"last_user_at:{role_id}", ts)
        except Exception:
            pass

    def sync_process(self, role_id: str, now: int | None = None) -> None:
        """把当前日程同步到过程日志（用于久坐/当前活动统计）。

        P1-4：过程至少持续 process_min_duration 分钟、最多 process_max_duration 分钟
        （同活动到点后重开一段）；距上次用户交互不足 last_interaction_threshold_minutes
        分钟时处于“切换冷却”，不因日程切换而打断当前过程。
        """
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
        activity = slot.activity or ""
        self._sync_ongoing_from_slot(role_id, slot, ts)

        threshold = max(0, self.config.get_int("last_interaction_threshold_minutes", 1)) * 60
        last_user = self._last_interaction(role_id)
        in_cooldown = bool(threshold > 0 and last_user and 0 <= ts - last_user < threshold)

        if proc is not None and (proc.activity or "") == activity:
            meta = _load_meta(proc.meta_json)
            expected = int(meta.get("expected_end", 0) or 0)
            if expected and ts >= expected and not in_cooldown:
                self.db.end_current_process(role_id, ts)
            else:
                return
        elif proc is not None:
            if in_cooldown:
                return
            self.db.end_current_process(role_id, ts)

        min_d = max(5, self.config.get_int("process_min_duration", 20))
        max_d = max(min_d, self.config.get_int("process_max_duration", 180))
        remaining = max(0, (int(slot.end_ts) - ts) // 60) if slot.end_ts else max_d
        if remaining <= 0:
            duration = min_d
        else:
            duration = min(max_d, max(min_d, remaining))
        self.db.start_process(
            role_id,
            activity,
            ts,
            meta={
                "duration_minutes": duration,
                "expected_end": ts + duration * 60,
                "slot_end": int(slot.end_ts or 0),
                "event": slot.status == "event",
            },
        )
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

    def describe_now(self, role_id: str, now: int | None = None) -> str:
        """P0-3：被问“在干嘛”时的简短回答（不带时钟前缀）。"""
        if not self.config.get_bool("life_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        slot = self.current(role_id, ts)
        if slot is None:
            return f"现在是{self.clock.time_text(ts)}。"
        if self.is_sleeping(role_id, ts):
            return "你现在正在睡觉。"
        activity = slot.activity or "休息"
        place = slot.place or ""
        line = f"你现在正在{activity}"
        if place:
            line += f"（{place}）"
        return line + "。"

    def self_state_line(
        self,
        role_id: str,
        now: int | None = None,
        sleep_info: dict[str, Any] | None = None,
    ) -> str:
        """P0-3/P1-7：被问“今天做了什么/睡得怎么样”时的当天概况。"""
        if not self.config.get_bool("life_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        start, end = self.day_bounds(ts)
        acts: list[str] = []
        try:
            slots = self.db.schedule_slots(role_id, start, end)
        except Exception:
            slots = []
        for s in slots:
            if s.status == "event":
                continue
            if int(s.end_ts or 0) > ts:
                continue
            act = (s.activity or "").strip()
            if not act or "睡" in act:
                continue
            if act not in acts:
                acts.append(act)
        parts: list[str] = []
        if acts:
            try:
                limit = max(1, self.config.get_int("experience_max_lines", 5))
            except Exception:
                limit = 5
            parts.append("今天到现在做过的事：" + "、".join(acts[-min(limit, 10):]))
        if sleep_info:
            try:
                hours = float(sleep_info.get("last_sleep_hours", 0) or 0)
                debt = float(
                    sleep_info.get("sleep_debt", sleep_info.get("sleep_debt_hours", 0)) or 0
                )
            except (TypeError, ValueError):
                hours, debt = 0.0, 0.0
            if hours > 0:
                seg = f"昨夜睡了 {_fmt_hours(hours)} 小时"
                if debt >= 0.5:
                    seg += f"，这两天还欠着 {_fmt_hours(debt)} 小时"
                parts.append(seg)
        if not parts:
            return ""
        return "；".join(parts) + "。"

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
