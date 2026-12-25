"""主动消息闸门链：所有“现在能不能主动发”的判断集中在这里。

顺序（与 DESIGN §6.4 一致，先便宜后昂贵）：
  开关/作用域 → 暂停 → 安静时段 → 睡眠 → 作息 → 精力/社交能量 → 冷却 → 间隔
  → 小时/日额度 → 熔断 → 无回应静默。

每次检查都返回可读的 `GateResult`，`/companion why` 与 `/companion self-check` 直接展示。

补充语义（proactive_social 对齐）：
- 间隔不是固定值：关系档位 × 抖动 × 无回复放大 × 自适应回复率，均可配置关闭。
- 特别关心档：更短的间隔、独立的额度、可忽略安静时段。
- 熔断只统计“发送失败”（`failed` / `unknown`，且 meta.error_kind 为发送类），
  LLM 生成失败 / 校验失败 / 唤醒失败不计入；且按目标/角色归属。
- 硬间隔对群聊同样生效（防重复刷屏）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from ..core import errors as E

# 计入“已发送”的账本状态
SENT_STATES = ("pending", "delivered", "unknown")
# 熔断：窗口内“发送失败”次数
BREAKER_WINDOW_SECONDS = 600
BREAKER_FAILED_THRESHOLD = 2
# 非发送类失败（LLM/校验/唤醒等）不计入平台熔断
NON_SEND_ERROR_KINDS = ("llm", "generate", "verify", "wake", "remedy", "other")
# 关系档位 → 最小间隔倍率（affinity 越高越克制）
GAP_TIERS: tuple[tuple[float, float], ...] = (
    (80.0, 0.75),
    (60.0, 1.0),
    (35.0, 1.2),
    (15.0, 1.5),
    (-1.0, 1.8),
)
# 无回复放大：连续无回复时逐步拉长间隔
NO_REPLY_STEP = 0.5
NO_REPLY_MAX = 3.0


def _stable_frac(seed: str) -> float:
    """稳定伪随机 [0,1)：同一 seed 在同一进程/不同进程结果一致。"""
    try:
        digest = hashlib.md5(seed.encode("utf-8")).hexdigest()[:8]
        return int(digest, 16) / float(0xFFFFFFFF)
    except Exception:
        return 0.5


def _tier_factor(affinity: float) -> float:
    for floor, factor in GAP_TIERS:
        if affinity >= floor:
            return factor
    return GAP_TIERS[-1][1]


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

    def _flag(self, key: str, default: bool = False) -> bool:
        try:
            return bool(self.config.get_bool(key, default))
        except Exception:
            return default

    def _int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.config.get_int(key, default))
        except Exception:
            return default

    def _float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.config.get_float(key, default))
        except Exception:
            return default

    def _group_state(self, umo: str) -> dict[str, Any]:
        try:
            row = self.db.get_group_state(umo)
        except Exception:
            row = None
        if row is None:
            return {}
        try:
            meta = json.loads(row["meta_json"] or "{}")
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        out: dict[str, Any] = {
            "last_message_at": int(row["last_message_at"] or 0),
            "last_bot_at": int(row["last_bot_at"] or 0),
            "flow_until": int(row["flow_until"] or 0),
            "ignored_streak": int(row["ignored_streak"] or 0),
            "topic_last_at": int(row["topic_last_at"] or 0),
            "icebreak_last_at": int(row["icebreak_last_at"] or 0),
            "meta": meta,
        }
        return out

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

    # ------------------------------------------------------------------ 特别关心 / 群体白名单
    def is_special_care(
        self,
        rel: Any = None,
        umo: str = "",
        user_id: str = "",
        role_id: str = "",
    ) -> bool:
        """是否“特别关心”对象：显式名单优先，自动档需关系与互动量达标。"""
        if not self._flag("special_care_enabled", True):
            return False
        if rel is not None:
            user_id = user_id or str(getattr(rel, "user_id", "") or "")
            role_id = role_id or str(getattr(rel, "role_id", "") or "")
        uids: list[str] = []
        try:
            uids = [str(x) for x in (self.config.get_list("special_care_uids") or [])]
        except Exception:
            uids = []
        if user_id and user_id in uids:
            return True
        targets: list[str] = []
        try:
            targets = [str(x) for x in (self.config.get_list("special_care_targets") or [])]
        except Exception:
            targets = []
        for t in targets:
            if not t:
                continue
            if umo and (t == umo or t in umo):
                return True
            if user_id and (t == user_id or t.endswith(":" + user_id) or t == f"{role_id}:{user_id}"):
                return True
        if not self._flag("special_care_auto", True):
            return False
        if rel is None:
            return False
        try:
            if float(getattr(rel, "affinity", 0) or 0) < float(self._int("special_care_min_affection", 55)):
                return False
        except Exception:
            return False
        min_turns = max(0, self._int("special_care_min_turns", 100))
        min_msgs = max(0, self._int("special_care_min_messages", 60))
        if min_turns <= 0 and min_msgs <= 0:
            return True
        try:
            rows = self.db.recent_events(role_id, user_id, limit=max(min_turns, min_msgs) + 5, kinds=["turn"])
        except Exception:
            rows = []
        if len(rows) < min_turns:
            return False
        msgs = sum(1 for r in rows if str(r["text"] or "").strip())
        return msgs >= min_msgs

    def _group_target_allowed(self, group_id: str = "", umo: str = "") -> bool:
        """group_targets 白名单；空列表表示不限制。"""
        try:
            targets = [str(x) for x in (self.config.get_list("group_targets") or []) if str(x)]
        except Exception:
            targets = []
        if not targets:
            return True
        gid = str(group_id or "")
        u = str(umo or "")
        for t in targets:
            if t == gid or (u and t == u):
                return True
            if gid and (t.endswith(f":{gid}") or f":{gid}:" in t or t == f"group:{gid}"):
                return True
            if u and (t in u or u.endswith(t)):
                return True
        return False

    # ------------------------------------------------------------------ 各项检查
    def check_scope(self, is_group: bool, umo: str = "") -> tuple[bool, str, str]:
        if is_group:
            if not self._flag("allow_group_chat", True):
                return False, E.DISABLED, "allow_group_chat=false"
            if not self._flag("group_proactive_enabled", False):
                return False, E.DISABLED, "group_proactive_enabled=false"
            if umo and not self._group_target_allowed(umo=umo):
                return False, E.DISABLED, "不在 group_targets 白名单"
            return True, E.OK, ""
        if not self._flag("allow_private_chat", True):
            return False, E.DISABLED, "allow_private_chat=false"
        return True, E.OK, ""

    def check_quiet(self, now: int, ignore_quiet: bool = False) -> tuple[bool, str, str]:
        if ignore_quiet:
            return True, E.OK, ""
        start = self._int("quiet_start", 23)
        end = self._int("quiet_end", 7)
        try:
            if self.clock.is_quiet(start, end, now):
                return False, E.QUIET_HOURS, f"安静时段 {start:02d}:00-{end:02d}:00"
        except Exception:
            pass
        return True, E.OK, ""

    def check_sleep(self, now: int, asleep: bool = False) -> tuple[bool, str, str]:
        if asleep:
            return False, E.NIGHT_SLEEP, "角色正在睡觉"
        if not self._flag("night_mode_enabled", True):
            return True, E.OK, ""
        try:
            if self.clock.in_sleep_window(
                self._int("night_start_hour", 23),
                self._int("night_end_hour", 6),
                self._int("sleep_need_hours", 8),
                self._int("max_sleep_hours", 0),
                now,
            ):
                return False, E.NIGHT_SLEEP, "处于夜间睡眠窗口"
        except Exception:
            pass
        return True, E.OK, ""

    def _user_active_hours(self, role_id: str, user_id: str, now: int) -> set[int] | None:
        """按近 14 天入站消息统计用户活跃小时；样本不足返回 None（不拦）。"""
        try:
            rows = self.db.recent_events(role_id, user_id, limit=200, kinds=["turn"], since_ts=now - 14 * 86400)
        except Exception:
            return None
        hours: list[int] = []
        for r in rows:
            try:
                if not str(r["text"] or "").strip():
                    continue
                hours.append(int(self.clock.from_ts(int(r["ts"] or 0)).hour))
            except Exception:
                continue
        if len(hours) < 5:
            return None
        counts: dict[int, int] = {}
        for h in hours:
            counts[h] = counts.get(h, 0) + 1
        threshold = max(1.0, len(hours) / 24.0)
        return {h for h, c in counts.items() if c >= threshold}

    def check_rhythm(self, umo: str, rel: Any, now: int) -> tuple[bool, str, str]:
        """respect_user_rhythm：只在用户通常活跃的时段发。"""
        if not self._flag("respect_user_rhythm", False):
            return True, E.OK, ""
        if rel is None:
            return True, E.OK, ""
        role_id = str(getattr(rel, "role_id", "") or "")
        user_id = str(getattr(rel, "user_id", "") or "")
        active = self._user_active_hours(role_id, user_id, now)
        if active is None:
            return True, E.OK, ""
        try:
            hour = int(self.clock.from_ts(now).hour)
        except Exception:
            return True, E.OK, ""
        if hour not in active:
            return False, E.QUIET_HOURS, f"当前 {hour:02d}:00 不在用户活跃时段（respect_user_rhythm）"
        return True, E.OK, ""

    def check_cooling(self, rel: Any, now: int) -> tuple[bool, str, str]:
        """`cooling_no_proactive_days`：冷静期结束后 N 天内不主动（自 cooling_until 起算）。"""
        if rel is None:
            return True, E.OK, ""
        days = self._int("cooling_no_proactive_days", 3)
        if days <= 0:
            return True, E.OK, ""
        try:
            until = int(getattr(rel, "cooling_until", 0) or 0)
        except Exception:
            return True, E.OK, ""
        if not until:
            return True, E.OK, ""
        deadline = until + days * 86400
        if now < deadline:
            left_h = max(1, int((deadline - now + 3599) // 3600))
            return False, E.COOLDOWN, f"冷静期内不主动（约剩 {left_h} 小时，cooling_no_proactive_days={days}）"
        return True, E.OK, ""

    def check_energy(self, rel: Any) -> tuple[bool, str, str]:
        if rel is None:
            return True, E.OK, ""
        floor = self._int("gate_energy_floor", 10)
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

    def _adaptive_factor(self, umo: str, rel: Any, now: int) -> float:
        """自适应回复率：最近窗口内主动发得多而对方回得少 → 拉长间隔。"""
        if not self._flag("adaptive_reply_rate", True):
            return 1.0
        if rel is None:
            return 1.0
        window = max(60, self._int("reply_window_hours", 2) * 3600)
        since = now - window
        try:
            sends = int(self.db.count_ledger(umo=umo, since_ts=since, states=SENT_STATES))
        except Exception:
            return 1.0
        if sends < 2:
            return 1.0
        role_id = str(getattr(rel, "role_id", "") or "")
        user_id = str(getattr(rel, "user_id", "") or "")
        try:
            turns = int(self.db.count_events(role_id, user_id, since_ts=since, kinds=["turn"]))
        except Exception:
            return 1.0
        rate = turns / float(max(1, sends))
        if rate < 0.33:
            return 1.5
        if rate > 0.7:
            return 0.85
        return 1.0

    def check_gap(
        self, umo: str, rel: Any, now: int, *, is_group: bool = False, persist: bool = True
    ) -> tuple[bool, str, str]:
        user_id = str(getattr(rel, "user_id", "") or "") if rel is not None else ""
        hard = max(0, self._int("hard_gap_minutes", 5)) * 60
        last = self.last_bot_ts(umo, user_id)
        if hard and last and (now - last) < hard:
            return False, E.GAP_TOO_SHORT, f"距上次主动 {int((now - last) / 60)} 分钟 < 硬间隔 {hard // 60} 分钟"
        if is_group:
            state = self._group_state(umo)
            meta = state.get("meta") or {}
            gap = max(0, self._int("group_proactive_gap_seconds", 0))
            last_pro = int(meta.get("last_proactive_at", 0) or 0)
            if gap and last_pro and (now - last_pro) < gap:
                return False, E.GAP_TOO_SHORT, f"群主动间隔 {int(now - last_pro)} 秒 < {gap} 秒"
            cross = max(0, self._int("group_cross_bot_gap_seconds", 0))
            last_bot = int(state.get("last_bot_at", 0) or 0)
            if cross and last_bot and (now - last_bot) < cross:
                return False, E.GAP_TOO_SHORT, f"跨 bot 错峰 {int(now - last_bot)} 秒 < {cross} 秒"
            return True, E.OK, ""
        if rel is not None:
            last_talk = int(getattr(rel, "last_talk_at", 0) or 0)
            special = self.is_special_care(rel, umo)
            if special:
                eff = float(max(0, self._int("special_care_gap_minutes", 20)) * 60)
            else:
                min_gap = max(0, self._int("min_gap_minutes", 20)) * 60
                low = self._float("gap_jitter_low", 0.5)
                high = self._float("gap_jitter_high", 3.0)
                if high < low:
                    low, high = high, low
                try:
                    day_key = self.clock.day_key(now)
                except Exception:
                    day_key = str(now // 86400)
                frac = _stable_frac(f"{umo}:{user_id}:{last_talk}:{day_key}")
                jitter = low + (high - low) * frac
                tier = _tier_factor(float(getattr(rel, "affinity", 50.0) or 50.0))
                streak = max(0, int(getattr(rel, "no_reply_streak", 0) or 0))
                # 对方在上次主动之后发过消息 → 无回复计数清零（未显式接线 observe 时的自愈路径）
                if streak:
                    last_pro = int(getattr(rel, "last_proactive_at", 0) or 0)
                    if last_talk > last_pro:
                        # 对方在上次主动之后发过消息 → 本次按 0 计；只有非干跑才落盘（预览不改状态）
                        streak = 0
                        if persist:
                            try:
                                rel.no_reply_streak = 0
                                self.db.save_relation(rel)
                            except Exception:
                                pass
                no_reply = min(NO_REPLY_MAX, 1.0 + NO_REPLY_STEP * streak)
                adaptive = self._adaptive_factor(umo, rel, now)
                eff = float(min_gap) * tier * jitter * no_reply * adaptive
                # 周末加成：周末（周六/周日）缩短有效间隔（`weekend_boost=False` 关闭）
                if self._flag("weekend_boost", True):
                    try:
                        weekend = int(self.clock.from_ts(now).weekday()) >= 5
                    except Exception:
                        weekend = False
                    if weekend:
                        eff *= 0.8
            if eff and last_talk and (now - last_talk) < eff:
                return False, E.GAP_TOO_SHORT, (
                    f"距上次互动 {int((now - last_talk) / 60)} 分钟 < 有效间隔 {max(1, int(eff // 60))} 分钟"
                )
        return True, E.OK, ""

    def check_cooldown(self, rel: Any, now: int) -> tuple[bool, str, str]:
        if rel is None:
            return True, E.OK, ""
        cd = max(0, self._int("user_cooldown_minutes", 15)) * 60
        last = int(getattr(rel, "last_proactive_at", 0) or 0)
        if cd and last and (now - last) < cd:
            return False, E.COOLDOWN, f"距上次主动 {int((now - last) / 60)} 分钟 < 冷却 {cd // 60} 分钟"
        return True, E.OK, ""

    def _send_failure_rows(self, umo: str, rel: Any, now: int) -> list[Any]:
        """窗口内属于本目标/角色的发送失败账本行（不含 LLM/校验等失败）。"""
        since = now - BREAKER_WINDOW_SECONDS
        try:
            rows = self.db.recent_ledger(umo=umo, limit=50, states=("failed", "unknown"), since_ts=since)
        except Exception:
            rows = []
        role_id = str(getattr(rel, "role_id", "") or "") if rel is not None else ""
        out: list[Any] = []
        for row in rows:
            try:
                meta = json.loads(row["meta_json"] or "{}")
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            kind = str(meta.get("error_kind") or "").lower()
            if kind and kind in NON_SEND_ERROR_KINDS:
                continue
            row_role = str(meta.get("role_id") or "")
            if role_id and row_role and row_role != role_id:
                continue
            out.append(row)
        return out

    def check_budget(self, umo: str, now: int, rel: Any = None, *, is_group: bool = False) -> tuple[bool, str, str]:
        special = bool(rel is not None and not is_group and self.is_special_care(rel, umo))
        # 小时额度
        try:
            if is_group:
                hourly_cap = 0
            elif special:
                hourly_cap = self._int("special_care_hourly_cap", 6)
            else:
                hourly_cap = self._int("hourly_sends_cap", 16)
            if hourly_cap > 0:
                used = self.db.count_ledger(umo=umo, since_ts=now - 3600, states=SENT_STATES)
                if used >= hourly_cap:
                    return False, E.BUDGET_EXHAUSTED, f"小时额度 {used}/{hourly_cap}"
        except Exception:
            pass
        # 日额度
        try:
            if is_group:
                daily_cap = self._int("group_daily_total_cap", 0)
            elif special:
                daily_cap = self._int("special_care_daily_cap", 15)
            else:
                daily_cap = self._int("daily_sends_cap", 30)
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
        # 熔断：只看发送失败（按目标/角色归属）
        try:
            failed = len(self._send_failure_rows(umo, rel, now))
            if failed >= BREAKER_FAILED_THRESHOLD:
                return False, E.BREAKER_OPEN, f"近 {BREAKER_WINDOW_SECONDS // 60} 分钟发送失败 {failed} 次"
        except Exception:
            pass
        return True, E.OK, ""

    def check_silent(self, rel: Any, now: int) -> tuple[bool, str, str]:
        if rel is None:
            return True, E.OK, ""
        days = self._int("silent_giveup_days", 0)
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
        persist: bool = True,
    ) -> GateResult:
        """跑完整闸门链，返回第一个失败原因。"""
        res = GateResult()
        ok, code, detail = self.check_scope(is_group, umo)
        if not res.add("scope", ok, code, detail):
            return res
        if self.is_paused(umo):
            res.add("paused", False, E.PAUSED, "主动消息已暂停")
            return res
        if not self._flag("proactive_enabled", True) and kind == "private":
            res.add("enabled", False, E.DISABLED, "proactive_enabled=false")
            return res
        special = bool(rel is not None and not is_group and self.is_special_care(rel, umo))
        ignore_q = bool(ignore_quiet or (special and self._flag("special_care_ignore_quiet", False)))
        ok, code, detail = self.check_quiet(now, ignore_q)
        if not res.add("quiet", ok, code, detail):
            return res
        ok, code, detail = self.check_sleep(now, asleep)
        if not res.add("sleep", ok, code, detail):
            return res
        if not is_group:
            ok, code, detail = self.check_rhythm(umo, rel, now)
            if not res.add("rhythm", ok, code, detail):
                return res
        ok, code, detail = self.check_energy(rel)
        if not res.add("energy", ok, code, detail):
            return res
        ok, code, detail = self.check_cooldown(rel, now)
        if not res.add("cooldown", ok, code, detail):
            return res
        if not is_group:
            ok, code, detail = self.check_cooling(rel, now)
            if not res.add("cooling", ok, code, detail):
                return res
        ok, code, detail = self.check_gap(umo, rel, now, is_group=is_group, persist=persist)
        if not res.add("gap", ok, code, detail):
            return res
        ok, code, detail = self.check_budget(umo, now, rel, is_group=is_group)
        if not res.add("budget", ok, code, detail):
            return res
        ok, code, detail = self.check_silent(rel, now)
        if not res.add("silent", ok, code, detail):
            return res
        return res

    # ------------------------------------------------------------------ 触发权限
    def _event_at_bot(self, event: Any) -> bool:
        """事件是否 @ 了机器人 / 是唤醒词触发。"""
        try:
            if bool(getattr(event, "is_at_or_wake_command", False)):
                return True
        except Exception:
            pass
        try:
            self_id = ""
            fn = getattr(event, "get_self_id", None)
            if callable(fn):
                self_id = str(fn() or "")
            if not self_id:
                return False
            try:
                comps = list(event.message_obj.message or [])
            except Exception:
                comps = []
            for comp in comps:
                if getattr(comp, "type", "") == "At" and str(getattr(comp, "qq", "")) == self_id:
                    return True
        except Exception:
            pass
        return False

    def can_trigger(self, event: Any) -> tuple[bool, str]:
        """命令手动触发权限（/companion proactive trigger）。

        群聊额外检查：`group_targets` 白名单 + `trigger_group_requires_at`
        （非 @ 且非管理员/允许用户则拒绝）。
        """
        gid = ""
        try:
            gid = str(event.get_group_id() or "")
        except Exception:
            gid = ""
        umo = ""
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
        except Exception:
            umo = ""
        if gid and not self._group_target_allowed(group_id=gid, umo=umo):
            return False, "该群不在 group_targets 白名单"
        if not self._flag("owner_only_commands", True):
            if gid and self._flag("trigger_group_requires_at", True) and not self._event_at_bot(event):
                return False, "群聊触发需 @ 我 或由管理员/允许用户触发"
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
        if not gid:
            return True, ""
        if self._flag("trigger_group_requires_at", True) and not self._event_at_bot(event):
            return False, "群聊触发需 @ 我 或由管理员/允许用户触发"
        return False, "仅主人或允许的用户可手动触发"
