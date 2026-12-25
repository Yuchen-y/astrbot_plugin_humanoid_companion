"""身体状态：周期、饥饿、久坐、天气影响、精力/社交能量描述。"""

from __future__ import annotations

import logging
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import Relation
from .state import clamp, energy_band, social_band

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

CYCLE_PHASES = (
    ("经期", 5),
    ("卵泡期", 8),
    ("排卵期", 3),
    ("黄体期", 12),
)

CYCLE_DESC = {
    "default": {
        "经期": "肚子有点坠胀，容易犯困，情绪也容易低落。",
        "卵泡期": "身体轻快，心情不错，精力比较足。",
        "排卵期": "身体状态很好，情绪也更敏感、更想靠近人。",
        "黄体期": "容易累，也容易因为小事烦躁，想吃点甜的。",
    },
    "plain": {
        "经期": "身体不太舒服。",
        "卵泡期": "身体状态不错。",
        "排卵期": "身体状态很好。",
        "黄体期": "身体有点乏。",
    },
    "poetic": {
        "经期": "小腹坠着，整个人懒懒的，像被云压着。",
        "卵泡期": "身体轻得像刚晒过太阳的被子。",
        "排卵期": "心绪像被风拨了一下，软软的，有点想黏人。",
        "黄体期": "骨头里泛着困，情绪像潮水一样涨落。",
    },
}

MEAL_WORDS = ("吃", "饭", "餐", "面", "粥", "咖啡", "奶茶", "零食", "外卖", "食堂")
SIT_WORDS = ("坐", "学习", "工作", "看", "写", "读", "办公", "上课", "画", "游戏")


def _phase_for_day(day: int, cycle_length: int) -> str:
    """按周期天数返回阶段名（周期可配置，比例分配）。"""
    total = sum(d for _, d in CYCLE_PHASES)
    scale = max(1.0, cycle_length / total)
    d = day
    for name, length in CYCLE_PHASES:
        span = max(1, int(round(length * scale)))
        if d <= span:
            return name
        d -= span
    return CYCLE_PHASES[-1][0]


class BodyManager:
    """轻量身体状态：周期、饥饿、久坐、天气；数据从日程/配置推导，不单独建表。"""

    def __init__(
        self,
        config: Config,
        db: Database,
        clock: Clock,
        weather: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.weather = weather

    # ------------------------------------------------------------------ 周期
    def cycle_info(self, role_id: str, now: int | None = None) -> dict[str, Any]:
        ts = int(now if now is not None else self.clock.ts())
        if not self.config.get_bool("enable_cycle", True):
            return {}
        cycle_length = max(7, self.config.get_int("cycle_length", 28))
        start_key = f"cycle_start:{role_id}"
        start_str = self.db.get_meta(start_key)
        today = self.clock.date_str(ts)
        if not start_str:
            start_str = today
            self.db.set_meta(start_key, start_str)
        try:
            y, m, d = (int(x) for x in str(start_str).split("-")[:3])
            import datetime as _dt

            start_date = _dt.date(y, m, d)
            cur_date = self.clock.from_ts(ts).date()
            elapsed = (cur_date - start_date).days
        except Exception:
            elapsed = 0
        day = elapsed % cycle_length + 1
        phase = _phase_for_day(day, cycle_length)
        style = self.config.get_str("cycle_description_style") or "default"
        desc = CYCLE_DESC.get(style, CYCLE_DESC["default"]).get(phase, "")
        return {"day": day, "cycle_length": cycle_length, "phase": phase, "desc": desc}

    # ------------------------------------------------------------------ 饥饿 / 久坐
    def note_meal(self, role_id: str, now: int | None = None) -> None:
        """如果当前日程是吃饭，记录最近进食时间。"""
        ts = int(now if now is not None else self.clock.ts())
        slot = self.db.current_slot(role_id, ts)
        if slot is None:
            return
        activity = slot.activity or ""
        if any(w in activity for w in MEAL_WORDS):
            self.db.set_meta(f"last_meal_at:{role_id}", ts)

    def hunger_text(self, role_id: str, now: int | None = None) -> str:
        if not self.config.get_bool("soma_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        interval_h = self.config.get_float("meal_interval_hours", 4.5) or 4.5
        last_meal = self.db.get_meta(f"last_meal_at:{role_id}")
        if not last_meal:
            return ""
        try:
            hours = (ts - int(last_meal)) / 3600.0
        except (TypeError, ValueError):
            return ""
        if hours >= interval_h * 2:
            return "你饿得有点胃疼了，很想吃点东西。"
        if hours >= interval_h:
            return "你有点饿了。"
        return ""

    def sitting_minutes(self, role_id: str, now: int | None = None) -> int:
        ts = int(now if now is not None else self.clock.ts())
        proc = self.db.current_process(role_id)
        if proc is None or not proc.started_at:
            return 0
        if not any(w in (proc.activity or "") for w in SIT_WORDS):
            return 0
        return max(0, int((ts - proc.started_at) // 60))

    def sitting_text(self, role_id: str, now: int | None = None) -> str:
        if not self.config.get_bool("soma_enabled", True):
            return ""
        limit = self.config.get_int("sitting_discomfort_minutes", 90) or 90
        minutes = self.sitting_minutes(role_id, now)
        if minutes >= limit * 2:
            return "你坐得太久了，腰背发酸，很想起来走走。"
        if minutes >= limit:
            return "你坐得有点久，腰有点酸。"
        return ""

    # ------------------------------------------------------------------ 汇总
    def describe(self, role_id: str, rel: Relation, now: int | None = None) -> str:
        if not self.config.get_bool("soma_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        lines: list[str] = []
        cycle = self.cycle_info(role_id, ts)
        if cycle and cycle.get("desc"):
            lines.append(f"身体状态：{cycle['phase']}，{cycle['desc']}")
        hunger = self.hunger_text(role_id, ts)
        if hunger:
            lines.append(hunger)
        sitting = self.sitting_text(role_id, ts)
        if sitting:
            lines.append(sitting)
        if self.weather is not None:
            w = self.weather.text(role_id)
            if w:
                lines.append(f"天气：{w}")
        return "\n".join(lines)

    def energy_text(self, rel: Relation) -> str:
        if not self.config.get_bool("soma_enabled", True):
            return ""
        lines = [f"精力：{energy_band(rel.energy)}。"]
        if self.config.get_bool("social_energy_enabled", True):
            lines.append(f"社交意愿：{social_band(rel.social_energy)}。")
        return "".join(lines)

    # ------------------------------------------------------------------ 推进
    def consume(self, rel: Relation, now: int | None = None) -> None:
        ts = int(now if now is not None else self.clock.ts())
        rel.energy = clamp(rel.energy - self.config.get_float("energy_consumption_per_msg", 0.04), 0, 100)
        if self.config.get_bool("social_energy_enabled", True):
            rel.social_energy = clamp(
                rel.social_energy - self.config.get_float("social_energy_consumption_per_msg", 0.1), 0, 100
            )
        rel.updated_at = ts
