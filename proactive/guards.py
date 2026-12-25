"""主动消息闸门链：所有“现在能不能主动发”的判断集中在这里。

顺序（与 DESIGN §6.4 一致，先便宜后昂贵）：
  开关/作用域 → 暂停 → 安静时段 → 睡眠 → 精力/社交能量 → 冷却 → 间隔
  → 小时/日额度 → 熔断 → 无回应静默。

每次检查都返回可读的 `GateResult`，`/companion why` 与 `/companion self-check` 直接展示。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core import errors as E

# 计入“已发送”的账本状态
SENT_STATES = ("pending", "delivered", "unknown")
# 熔断：窗口内失败次数
BREAKER_WINDOW_SECONDS = 600
BREAKER_FAILED_THRESHOLD = 2


@dataclass
class GateResult:
    allowed: bool = True
    code: str = E.OK
    detail: str = ""
    checks: list[dict[str, Any]] = field(default_factory=list)

    def add(self, name: str, ok: bool, code: str = E.OK, detail: str = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "code": code, "detail": detail})
        if not ok and self.allowed:
            self.allowed = False
            self.code = code
            self.detail = detail
        return ok

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "code": self.code,
            "detail": self.detail,
            "checks": self.checks,
        }


class GuardChain:
    """主动消息发送前闸门。"""

    def __init__(self, config: Any, db: Any, clock: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ 小工具
    def _meta(self, key: str, default: Any = None) -> Any:
        try:
            val = self.db.get_meta(key)
        except Exception:
            return default
        return default if val is None else val

    def is_paused(self, umo: str = "") -> bool:
        """全局或单会话暂停。"""
        try:
            if self._meta("proactive_paused", False):
                return True
            paused = self._meta("proactive_paused_map", {}) or {}
            if isinstance(paused, dict) and umo and paused.get(umo):
                return True
        except Exception:
            pass
        return False

    def set_paused(self, umo: str = "", paused: bool = True) -> None:
        if not umo:
            self.db.set_meta("proactive_paused", bool(paused))
            return
        m = self._meta("proactive_paused_map", {}) or {}
        if not isinstance(m, dict):
            m = {}
        if paused:
            m[umo] = True
        else:
            m.pop(umo, None)
        self.db.set_meta("proactive_paused_map", m)

    # ------------------------------------------------------------------ 各项检查
    def check_scope(self, is_group: bool) -> tuple[bool, str, str]:
        if is_group:
            if not self.config.get_bool("allow_group_chat", True):
                return False, E.DISABLED, "allow_group_chat=false"
            if not self.config.get_bool("group_proactive_enabled", False):
                return False, E.DISABLED, "group_proactive_enabled=false"
            return True, E.OK, ""
        if not self.config.get_bool("allow_private_chat", True):
            return False, E.DISABLED, "allow_private_chat=false"
        return True, E.OK, ""

    def check_quiet(self, now: int, ignore_quiet: bool = False) -> tuple[bool, str, str]:
        if ignore_quiet:
            return True, E.OK, ""
        start = self.config.get_int("quiet_start", 23)
        end = self.config.get_int("quiet_end", 7)
        try:
            if self.clock.is_quiet(start, end, now):
                return False, E.QUIET_HOURS, f"安静时段 {start:02d}:00-{end:02d}:00"
        except Exception:
            pass
        return True, E.OK, ""

    def check_sleep(self, now: int, asleep: bool = False) -> tuple[bool, str, str]:
        if asleep:
            return False, E.NIGHT_SLEEP, "角色正在睡觉"
        if not self.config.get_bool("night_mode_enabled", True):
            return True, E.OK, ""
        try:
            if self.clock.in_sleep_window(
                self.config.get_int("night_start_hour", 23),
                self.config.get_int("night_end_hour", 6),
                self.config.get_int("sleep_need_hours", 8),
                self.config.get_int("max_sleep_hours", 0),
                now,
            ):
                return False, E.NIGHT_SLEEP, "处于夜间睡眠窗口"
        except Exception:
            pass
        return True, E.OK, ""

    def check_energy(self, rel: Any) -> tuple[bool, str, str]:
        if rel is None:
            return True, E.OK, ""
        floor = self.config.get_int("gate_energy_floor", 10)
        try:
            if float(rel.energy) < float(floor):
                return False, E.LOW_ENERGY, f"精力 {rel.energy:.0f} < {floor}"
        except Exception:
            pass
        social_floor = max(5, int(floor))
        try:
            if float(rel.social_energy) < float(social_floor):
                return False, E.LOW_SOCIAL_ENERGY, f"社交能量 {rel.social_energy:.0f} < {social_floor}"
        except Exception:
            pass
        return True, E.OK, ""

    def last_bot_ts(self, umo: str, user_id: str = "") -> int:
        """最近一次“机器人发出”的时间（账本或事件）。"""
        ts = 0
        try:
            rows = self.db.recent_ledger(umo=umo, limit=1, states=("delivered", "unknown"))
            if rows:
                ts = max(ts, int(rows[0]["sent_at"] or rows[0]["created_at"] or 0))
        except Exception:
            pass
        try:
            events = self.db.recent_events("", user_id or "", limit=5, kinds=["proactive"])
            for row in events:
                if umo and str(row["scope"] or "") and umo not in str(row["scope"] or ""):
                    continue
                ts = max(ts, int(row["ts"] or 0))
        except Exception:
            pass
        return ts

    def check_gap(self, umo: str, rel: Any, now: int) -> tuple[bool, str, str]:
        hard = max(0, int(self.config.get_int("hard_gap_minutes", 5))) * 60
        last = self.last_bot_ts(umo, getattr(rel, "user_id", "") if rel is not None else "")
        if hard and last and (now - last) < hard:
            return False, E.GAP_TOO_SHORT, f"距上次主动 {int((now - last) / 60)} 分钟 < 硬间隔 {hard // 60} 分钟"
        if rel is not None:
            min_gap = max(0, int(self.config.get_int("min_gap_minutes", 20))) * 60
            last_talk = int(getattr(rel, "last_talk_at", 0) or 0)
            if min_gap and last_talk and (now - last_talk) < min_gap:
                return False, E.GAP_TOO_SHORT, f"距上次互动 {int((now - last_talk) / 60)} 分钟 < {min_gap // 60} 分钟"
        return True, E.OK, ""

    def check_cooldown(self, rel: Any, now: int) -> tuple[bool, str, str]:
        if rel is None:
            return True, E.OK, ""
        cd = max(0, int(self.config.get_int("user_cooldown_minutes", 15))) * 60
        last = int(getattr(rel, "last_proactive_at", 0) or 0)
        if cd and last and (now - last) < cd:
            return False, E.COOLDOWN, f"距上次主动 {int((now - last) / 60)} 分钟 < 冷却 {cd // 60} 分钟"
        return True, E.OK, ""

    def check_budget(self, umo: str, now: int) -> tuple[bool, str, str]:
        # 小时额度
        try:
            hourly_cap = int(self.config.get_int("hourly_sends_cap", 16))
            if hourly_cap > 0:
                used = self.db.count_ledger(umo=umo, since_ts=now - 3600, states=SENT_STATES)
                if used >= hourly_cap:
                    return False, E.BUDGET_EXHAUSTED, f"小时额度 {used}/{hourly_cap}"
        except Exception:
            pass
        # 日额度
        try:
            daily_cap = int(self.config.get_int("daily_sends_cap", 30))
            if daily_cap > 0:
                start = 0
                try:
                    start, _ = self.clock.local_day_bounds(now)
                except Exception:
                    start = now - 86400
                used = self.db.count_ledger(umo=umo, since_ts=start, states=SENT_STATES)
                if used >= daily_cap:
                    return False, E.BUDGET_EXHAUSTED, f"日额度 {used}/{daily_cap}"
        except Exception:
            pass
        # 熔断
        try:
            failed = self.db.failed_ledger_count(since_ts=now - BREAKER_WINDOW_SECONDS)
            if failed >= BREAKER_FAILED_THRESHOLD:
                return False, E.BREAKER_OPEN, f"近 {BREAKER_WINDOW_SECONDS // 60} 分钟失败 {failed} 次"
        except Exception:
            pass
        return True, E.OK, ""

    def check_silent(self, rel: Any, now: int) -> tuple[bool, str, str]:
        if rel is None:
            return True, E.OK, ""
        days = int(self.config.get_int("silent_giveup_days", 0))
        if days <= 0:
            return True, E.OK, ""
        try:
            streak = int(getattr(rel, "no_reply_streak", 0) or 0)
            last_talk = int(getattr(rel, "last_talk_at", 0) or 0)
            if streak >= 3 and last_talk and (now - last_talk) > days * 86400:
                return False, E.SILENT_GIVEUP, f"连续 {streak} 次无回应且超过 {days} 天"
        except Exception:
            pass
        return True, E.OK, ""

    # ------------------------------------------------------------------ 总入口
    def check(
        self,
        umo: str,
        rel: Any,
        now: int,
        *,
        is_group: bool = False,
        asleep: bool = False,
        ignore_quiet: bool = False,
        kind: str = "private",
    ) -> GateResult:
        """跑完整闸门链，返回第一个失败原因。"""
        res = GateResult()
        ok, code, detail = self.check_scope(is_group)
        if not res.add("scope", ok, code, detail):
            return res
        if self.is_paused(umo):
            res.add("paused", False, E.PAUSED, "主动消息已暂停")
            return res
        if not self.config.get_bool("proactive_enabled", True) and kind == "private":
            res.add("enabled", False, E.DISABLED, "proactive_enabled=false")
            return res
        ok, code, detail = self.check_quiet(now, ignore_quiet)
        if not res.add("quiet", ok, code, detail):
            return res
        ok, code, detail = self.check_sleep(now, asleep)
        if not res.add("sleep", ok, code, detail):
            return res
        ok, code, detail = self.check_energy(rel)
        if not res.add("energy", ok, code, detail):
            return res
        ok, code, detail = self.check_cooldown(rel, now)
        if not res.add("cooldown", ok, code, detail):
            return res
        ok, code, detail = self.check_gap(umo, rel, now)
        if not res.add("gap", ok, code, detail):
            return res
        ok, code, detail = self.check_budget(umo, now)
        if not res.add("budget", ok, code, detail):
            return res
        ok, code, detail = self.check_silent(rel, now)
        if not res.add("silent", ok, code, detail):
            return res
        return res

    # ------------------------------------------------------------------ 触发权限
    def can_trigger(self, event: Any) -> tuple[bool, str]:
        """命令手动触发权限（/companion proactive trigger）。"""
        if not self.config.get_bool("owner_only_commands", True):
            return True, ""
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:
            uid = ""
        try:
            allowed = [str(x) for x in (self.config.get_list("allowed_trigger_uids") or [])]
        except Exception:
            allowed = []
        if uid and uid in allowed:
            return True, ""
        try:
            if event.is_admin():
                return True, ""
        except Exception:
            pass
        if not getattr(event, "get_group_id", lambda: None)():
            return True, ""
        return False, "仅主人或允许的用户可手动触发"
