"""身体状态：周期、饥饿、久坐、天气影响、精力/社交能量描述。"""

from __future__ import annotations

import datetime as _dt
import logging
import random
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
            # 首次使用随机落点：避免所有人一上来都是「经期第 1 天」
            offset = random.randrange(0, cycle_length)
            start_str = (self.clock.from_ts(ts).date() - _dt.timedelta(days=offset)).strftime("%Y-%m-%d")
            self.db.set_meta(start_key, start_str)
        try:
            y, m, d = (int(x) for x in str(start_str).split("-")[:3])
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

    # ------------------------------------------------------------------ 睡眠（P1-7）
    def _sleep_cfg(self) -> tuple[int, int, float, float, float]:
        """(夜开始小时, 夜结束小时, 需要睡眠小时, 最长睡眠小时, 深睡比例)。"""
        start = self.config.get_int("night_start_hour", 23)
        end = self.config.get_int("night_end_hour", 6)
        need = float(self.config.get_float("sleep_need_hours", 8.0) or 8.0)
        max_h = float(self.config.get_float("max_sleep_hours", 0.0) or 0.0)
        deep_ratio = float(self.config.get_float("night_deep_sleep_ratio", 0.5))
        deep_ratio = max(0.0, min(1.0, deep_ratio))
        return start, end, need, max_h, deep_ratio

    def _last_completed_window(self, now: int) -> tuple[int, int] | None:
        """最近一次已经结束的夜间睡眠窗口；找不到返回 None。"""
        start_h, end_h, need, max_h, _ratio = self._sleep_cfg()
        for back in (12 * 3600, 36 * 3600):
            try:
                win = self.clock.sleep_window(start_h, end_h, need, max_h, now=now - back)
            except Exception:
                continue
            if not win:
                continue
            ws, we = int(win[0]), int(win[1])
            if we <= now:
                return ws, we
        return None

    def in_sleep_window(self, now: int | None = None) -> bool:
        ts = int(now if now is not None else self.clock.ts())
        start_h, end_h, need, max_h, _ratio = self._sleep_cfg()
        try:
            return bool(self.clock.in_sleep_window(start_h, end_h, need, max_h, now=ts))
        except Exception:
            return False

    def sleep_info(self, role_id: str, now: int | None = None) -> dict[str, Any]:
        """昨夜睡眠与睡眠债：按最近一次结束的睡眠窗口结算，写入 meta 累积。

        - `last_sleep_hours`: 昨夜窗口时长（受 max_sleep_hours 上限约束）
        - `deep_sleep_hours`: 深睡时长 = 窗口时长 × night_deep_sleep_ratio
        - `effective_hours`: 恢复有效时长 = 窗口时长 × (0.5 + 深睡比例)
        - `sleep_debt_hours`: 累积睡眠债（有效时长不足 sleep_need_hours 的部分）
        """
        ts = int(now if now is not None else self.clock.ts())
        start_h, end_h, need, max_h, deep_ratio = self._sleep_cfg()
        out: dict[str, Any] = {
            "last_sleep_hours": 0.0,
            "deep_sleep_hours": 0.0,
            "effective_hours": 0.0,
            "sleep_debt_hours": 0.0,
            "window": f"{start_h:02d}:00-{end_h:02d}:00",
            "in_sleep": self.in_sleep_window(ts),
        }
        win = self._last_completed_window(ts)
        if win is None:
            return out
        ws, we = win
        try:
            out["window"] = (
                f"{self.clock.from_ts(ws).strftime('%H:%M')}-{self.clock.from_ts(we).strftime('%H:%M')}"
            )
        except Exception:
            pass
        hours = max(0.0, (we - ws) / 3600.0)
        if max_h and max_h > 0:
            hours = min(hours, max_h)
        deep = hours * deep_ratio
        effective = hours * (0.5 + deep_ratio)
        debt_key = f"sleep_debt:{role_id}"
        checked_key = f"sleep_checked:{role_id}"
        try:
            debt = float(self.db.get_meta(debt_key) or 0.0)
        except (TypeError, ValueError):
            debt = 0.0
        try:
            checked = int(self.db.get_meta(checked_key) or 0)
        except (TypeError, ValueError):
            checked = 0
        if we > checked:
            # 只结算新结束的窗口；睡眠不足累加债务，睡够了偿还。
            delta = need - effective
            debt = max(0.0, min(48.0, debt + delta))
            self.db.set_meta(debt_key, round(debt, 2))
            self.db.set_meta(checked_key, we)
        out.update(
            {
                "last_sleep_hours": round(hours, 2),
                "deep_sleep_hours": round(deep, 2),
                "effective_hours": round(effective, 2),
                "sleep_debt_hours": round(debt, 2),
            }
        )
        return out

    def sleep_penalty(self, role_id: str, now: int | None = None) -> float:
        """睡眠债带来的精力折扣（0~12）。"""
        try:
            info = self.sleep_info(role_id, now)
        except Exception:
            return 0.0
        debt = float(info.get("sleep_debt_hours", 0.0) or 0.0)
        if debt <= 0.5:
            return 0.0
        return min(12.0, round(debt * 3.0, 2))

    def sleep_summary(self, role_id: str, now: int | None = None) -> str:
        """一句睡眠说明（受 show_sleep_window 控制；关闭时返回 ""）。"""
        if not self.config.get_bool("show_sleep_window", True):
            return ""
        if not self.config.get_bool("soma_enabled", True):
            return ""
        info = self.sleep_info(role_id, now)
        hours = float(info.get("last_sleep_hours", 0.0) or 0.0)
        deep = float(info.get("deep_sleep_hours", 0.0) or 0.0)
        debt = float(info.get("sleep_debt_hours", 0.0) or 0.0)
        window = str(info.get("window", "") or "")
        if hours <= 0:
            if info.get("in_sleep") and window:
                return f"你现在正处于睡眠时间（{window}）。"
            return ""
        text = f"昨夜睡了 {hours:.1f} 小时（深睡约 {deep:.1f} 小时）"
        if window:
            text += f"，睡眠窗口 {window}"
        if debt >= 0.5:
            text += f"，这两天还欠着 {debt:.1f} 小时。"
        else:
            text += "。"
        if info.get("in_sleep"):
            text += "你现在应该在睡觉。"
        return text

    def _energy_adjust(self, role_id: str, ts: int) -> tuple[float, list[str]]:
        """天气/睡眠对精力与描述的影响：返回（精力折扣, 追加描述行）。"""
        penalty = 0.0
        lines: list[str] = []
        if self.weather is not None:
            try:
                eff = self.weather.effect(role_id, ts)
            except Exception:
                eff = {}
            try:
                penalty += float(eff.get("energy_penalty", 0.0) or 0.0)
            except (TypeError, ValueError):
                pass
            wline = str(eff.get("line", "") or "")
            advice = str(eff.get("advice", "") or "")
            if wline:
                lines.append(wline + advice)
        sleep_p = self.sleep_penalty(role_id, ts)
        if sleep_p > 0:
            penalty += sleep_p
            lines.append("这两天睡得不太够，精力有点提不起来。")
        return penalty, lines

    # ------------------------------------------------------------------ 汇总
    def describe(
        self,
        role_id: str,
        rel: Relation,
        now: int | None = None,
        include_sleep: bool = True,
    ) -> str:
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
        sleep_line = self.sleep_summary(role_id, ts) if include_sleep else ""
        if sleep_line:
            lines.append(sleep_line)
        _penalty, extra = self._energy_adjust(role_id, ts)
        lines.extend(extra)
        return "\n".join(lines)

    def energy_text(self, rel: Relation, role_id: str | None = None, now: int | None = None) -> str:
        if not self.config.get_bool("soma_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        rid = role_id or getattr(rel, "role_id", None) or "default"
        try:
            penalty, _extra = self._energy_adjust(rid, ts)
        except Exception:
            penalty = 0.0
        energy = clamp(float(getattr(rel, "energy", 50.0)) - penalty, 0, 100)
        lines = [f"精力：{energy_band(energy)}。"]
        if self.config.get_bool("social_energy_enabled", True):
            lines.append(f"社交意愿：{social_band(rel.social_energy)}。")
        return "".join(lines)

    # ------------------------------------------------------------------ 推进
    def consume(self, rel: Relation, now: int | None = None) -> None:
        ts = int(now if now is not None else self.clock.ts())
        rid = getattr(rel, "role_id", None) or "default"
        energy_factor = 1.0
        social_factor = 1.0
        if self.weather is not None:
            try:
                eff = self.weather.effect(rid, ts)
            except Exception:
                eff = {}
            try:
                energy_factor = float(eff.get("energy_factor", 1.0) or 1.0)
                social_factor = float(eff.get("social_factor", 1.0) or 1.0)
            except (TypeError, ValueError):
                energy_factor = 1.0
                social_factor = 1.0
        energy_delta = self.config.get_float("energy_consumption_per_msg", 0.04) * energy_factor
        rel.energy = clamp(rel.energy - energy_delta, 0, 100)
        if self.config.get_bool("social_energy_enabled", True):
            social_delta = self.config.get_float("social_energy_consumption_per_msg", 0.1) * social_factor
            rel.social_energy = clamp(
                rel.social_energy - social_delta, 0, 100
            )
        rel.updated_at = ts
