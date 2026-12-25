"""主动消息候选（由头）生成与提示词构造。

私聊候选：问候 / 追话 / 接话 / 突然想起 / 未完成话题（anchor）/ 约定到点（anchor）/
收尾（告别触发）/ 亲密 / 分享此刻 / 关心 / 特别关心 / 轻轻一句。
群聊候选：群接话 / 冷场接话 / 群破冰 / 群话题 / 群收尾。

每个候选都带 `priority` 与可读 `reason`，由 `ProactiveEngine` 排序后尝试。

P1 增强（见 review/ref_proactive_social.md P1-4 / P1-6）：
- `followup` / `continue` 按「最后一条消息是 user-only / bot-only」的事件状态判定；
- `closer` 由对方告别语（晚安/拜拜/谢谢…）触发，而不是聊满 3 小时；
- `loop` 与「约定/时间」升级为持久化 anchor（`{id, about, kind, due_at, consumed_at}`），
  发送成功后由引擎 `consume_anchor` 消费，同人冷却 `anchor_repeat_cooldown_hours`；
- 群聊：去掉 `group_warm` 永在兜底；`group_icebreak` / `group_topic` 计数分离；
  `group_daily_total_cap` / `group_targets` 生效；`group_closeout` 用阈值+静默+冷却；
  话题/破冰按最近主题去重；参考库按 `group_ref_lib_enabled` / `group_ref_prompt_count` 注入。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..core.textutil import normalize
from .intents import FALLBACK_INTENT, intent_hint, intent_label

# 候选优先级
PRIORITY = {
    "special_care": 90,
    "followup": 82,
    "group_flow": 80,
    "anchor": 78,
    "continue": 72,
    "group_silence_followup": 70,
    "loop": 66,
    "greeting": 62,
    "group_icebreak": 60,
    "group_topic": 56,
    "check_in": 54,
    "group_closeout": 52,
    "impulse": 50,
    "intimacy": 46,
    "closer": 42,
    "share": 36,
    "warm_small": 10,
    "group_warm": 8,
}

# 计入「已发送」的账本状态（待发送/失败不算，避免熔断/额度误判）
SENT_STATES = ("delivered", "unknown")

# 对方告别/道谢：触发 closer（并供 closing_guard 使用）
FAREWELL_RE = re.compile(
    r"(晚安|拜拜|再见|我睡了|先睡了?|去睡了?|先这样|先忙|去忙|下了|下线|回头聊|明天见|先走了|告辞|谢谢|感谢|辛苦|bye)",
    re.IGNORECASE,
)

# 群收口：窗口内消息数达到阈值后，静默至少这么多秒再收尾
CLOSEOUT_QUIET_SECONDS = 60

# 约定 anchor 的默认有效期（到点后多久内还值得提）
ANCHOR_GRACE_SECONDS = 6 * 3600

# 时间表达 → 约定 anchor
_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _row_meta(row: Any) -> dict[str, Any]:
    try:
        meta = row["meta_json"]
    except Exception:
        meta = None
    if isinstance(meta, str) and meta:
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    return meta if isinstance(meta, dict) else {}


def _rows_to_lines(rows: list[Any], limit: int = 8) -> list[str]:
    """把 events 行转成“对方：…/你：…”的对话摘要行。"""
    lines: list[str] = []
    for row in rows[-limit:]:
        try:
            text = str(row["text"] or "").strip()
            meta = _row_meta(row)
        except Exception:
            continue
        if not text:
            continue
        if str(row["kind"] or "") in ("lili_user",):
            lines.append(f"对方：{text[:120]}")
            continue
        bot = str(meta.get("bot_text") or "").strip()
        lines.append(f"对方：{text[:120]}")
        if bot:
            lines.append(f"你：{bot[:120]}")
    return lines


def is_farewell(text: str) -> bool:
    """对方这句话是不是告别/道谢（晚安、拜拜、谢谢…）。"""
    if not text:
        return False
    return bool(FAREWELL_RE.search(str(text)))


def extract_time_anchor(text: str, base_ts: int, clock: Any) -> dict[str, Any] | None:
    """从用户消息里抽取一个「约定/时间」anchor（简化版 timeintent）。

    返回 `{about, kind, due_at, expire_at, created_at}`；没有可识别的时间表达返回 None。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        base = clock.as_dt(base_ts)
    except Exception:
        return None
    if not isinstance(base, datetime):
        return None
    try:
        def _at(day_offset: int = 0, hour: int = 10) -> int:
            d = (base + timedelta(days=day_offset)).replace(hour=hour, minute=0, second=0, microsecond=0)
            return int(d.timestamp())

        def _next_weekday(target: int, hour: int = 10) -> int:
            days = (target - int(base.weekday())) % 7
            if days == 0:
                days = 7
            d = (base + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
            return int(d.timestamp())

        due: int | None = None
        m = re.search(r"后天", raw)
        if m:
            due = _at(2, 10)
        if due is None:
            m = re.search(r"明天(早上|上午|一早)?", raw)
            if m:
                due = _at(1, 8 if m.group(1) else 10)
        if due is None:
            m = re.search(r"今晚|今天晚上|(?<!昨)晚上", raw)
            if m:
                due = _at(0, 20) if base.hour < 20 else _at(1, 20)
        if due is None:
            m = re.search(r"周末|周六|星期六", raw)
            if m:
                due = _next_weekday(5, 10)
        if due is None:
            m = re.search(r"周日|周天|星期日|星期天", raw)
            if m:
                due = _next_weekday(6, 10)
        if due is None:
            m = re.search(r"周([一二三四五六])|星期([一二三四五六])", raw)
            if m:
                ch = m.group(1) or m.group(2)
                due = _next_weekday(_WEEKDAYS[ch], 10)
        if due is None:
            m = re.search(r"待会|待会儿|一会|等会|等下|稍后|马上|过会", raw)
            if m:
                due = int(base_ts) + 3600
        if due is None:
            return None
        return {
            "about": raw[:80],
            "kind": "time",
            "due_at": int(due),
            "expire_at": int(due) + ANCHOR_GRACE_SECONDS,
            "created_at": int(base_ts),
        }
    except Exception:
        return None


@dataclass
class Candidate:
    kind: str
    intent: str
    priority: int = 10
    reason: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "intent": self.intent,
            "priority": self.priority,
            "reason": self.reason,
        }


class CandidateBuilder:
    """根据事件、账本、日程、未完成话题生成候选。"""

    def __init__(
        self,
        config: Any,
        db: Any,
        clock: Any,
        *,
        schedule: Any = None,
        store: Any = None,
        persona: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.schedule = schedule
        self.store = store
        self.persona = persona

    # ------------------------------------------------------------------ 工具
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

    def _meta(self, key: str, default: Any = None) -> Any:
        try:
            val = self.db.get_meta(key)
        except Exception:
            return default
        return default if val is None else val

    def _ledger_today(self, umo: str, kind: str, now: int) -> int:
        try:
            start, _ = self.clock.local_day_bounds(now)
        except Exception:
            start = now - 86400
        rows = self.db.recent_ledger(umo=umo, limit=200, since_ts=start)
        return sum(
            1
            for r in rows
            if str(r["kind"] or "") == kind and str(r["state"] or "") in SENT_STATES
        )

    def _last_ledger_ts(self, umo: str, kind: str = "") -> int:
        rows = self.db.recent_ledger(umo=umo, limit=10, states=SENT_STATES)
        for r in rows:
            if kind and str(r["kind"] or "") != kind:
                continue
            return int(r["sent_at"] or r["created_at"] or 0)
        return 0

    def _recent_turns(self, role_id: str, user_id: str, now: int, limit: int = 20) -> list[Any]:
        since = now - 7 * 86400
        try:
            return self.db.recent_events(role_id, user_id, limit=limit, kinds=["turn"], since_ts=since)
        except Exception:
            return []

    def _greeted_today(self, umo: str, now: int) -> bool:
        try:
            last = int(self._meta(f"greeting_last:{umo}", 0) or 0)
            start, _ = self.clock.local_day_bounds(now)
            return last >= start
        except Exception:
            return False

    # ------------------------------------------------------------------ 事件状态
    def event_state(self, umo: str, role_id: str, user_id: str, now: int) -> dict[str, Any]:
        """由 turn 事件 + 主动账本 + 记账 meta 推导「最后一条是 user-only / bot-only」。"""
        turns = self._recent_turns(role_id, user_id, now)
        last_turn_ts = int(turns[-1]["ts"] or 0) if turns else 0
        last_user_text = ""
        user_ts = 0
        bot_ts_turns = 0
        for row in turns:
            try:
                ts = int(row["ts"] or 0)
            except Exception:
                continue
            text = str(row["text"] or "").strip()
            if text:
                user_ts = max(user_ts, ts)
                last_user_text = text
            meta = _row_meta(row)
            if str(meta.get("bot_text") or "").strip():
                bot_ts_turns = max(bot_ts_turns, ts)
        try:
            meta_user = int(self._meta(f"last_user_at:{umo}", 0) or 0)
        except Exception:
            meta_user = 0
        try:
            meta_bot = int(self._meta(f"last_bot_at:{umo}", 0) or 0)
        except Exception:
            meta_bot = 0
        proactive_ts = self._last_ledger_ts(umo)
        last_user_ts = max(ts for ts in (user_ts, meta_user, 0))
        last_bot_ts = max(bot_ts_turns, meta_bot, proactive_ts)
        last_is_user_only = bool(last_user_ts and last_user_ts > last_bot_ts)
        last_is_bot_only = bool(last_bot_ts and not last_is_user_only)
        continue_ts = self._last_ledger_ts(umo, "continue")
        return {
            "turns": turns,
            "turns_count": len(turns),
            "last_turn_ts": last_turn_ts,
            "last_ts": last_turn_ts,
            "last_user_ts": last_user_ts,
            "last_bot_ts": last_bot_ts,
            "last_user_text": last_user_text,
            "last_is_user_only": last_is_user_only,
            "last_is_bot_only": last_is_bot_only,
            "proactive_ts": proactive_ts,
            "continue_ts": continue_ts,
            "farewell": is_farewell(last_user_text),
        }

    # ------------------------------------------------------------------ anchor
    def _anchors_key(self, umo: str) -> str:
        return f"proactive_anchors:{umo}"

    def anchors(self, umo: str) -> list[dict[str, Any]]:
        raw = self._meta(self._anchors_key(umo), [])
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("id"):
                out.append(item)
        return out

    def _save_anchors(self, umo: str, anchors: list[dict[str, Any]]) -> None:
        try:
            self.db.set_meta(self._anchors_key(umo), anchors[-40:])
        except Exception:
            pass

    def sync_anchors(self, umo: str, role_id: str, user_id: str, now: int) -> list[dict[str, Any]]:
        """同步 anchor：open_loops → loop anchor；用户近 48h 时间表达 → time anchor。"""
        anchors = self.anchors(umo)
        by_id = {str(a.get("id")): a for a in anchors}
        changed = False
        # 1) 未完成话题
        if self._flag("loop_enabled", True) and self.store is not None:
            try:
                loops = self.store.list_open_loops(role_id, status="open", user_id=user_id, limit=10)
            except Exception:
                loops = []
            min_h = float(self._int("loop_min_hours", 2) or 2)
            max_h = float(self._int("loop_max_hours", 20) or 20)
            for loop in loops:
                lid = int(getattr(loop, "id", 0) or 0)
                if lid <= 0:
                    continue
                aid = f"loop:{lid}"
                if aid in by_id:
                    continue
                created = int(getattr(loop, "created_at", 0) or 0)
                anchors.append(
                    {
                        "id": aid,
                        "kind": "loop",
                        "about": str(getattr(loop, "topic", "") or "")[:80],
                        "loop_id": lid,
                        "due_at": created + int(min_h * 3600),
                        "expire_at": created + int(max_h * 3600),
                        "created_at": created,
                        "consumed_at": 0,
                    }
                )
                by_id[aid] = anchors[-1]
                changed = True
        # 2) 约定/时间（仅最近 48h 的用户消息）
        for row in self._recent_turns(role_id, user_id, now, limit=40):
            try:
                ts = int(row["ts"] or 0)
                text = str(row["text"] or "").strip()
            except Exception:
                continue
            if not text or ts <= 0 or (now - ts) > 48 * 3600:
                continue
            extra = extract_time_anchor(text, ts, self.clock)
            if not extra:
                continue
            aid = f"time:{ts}:{hashlib.md5(normalize(text).encode('utf-8')).hexdigest()[:8]}"
            if aid in by_id:
                continue
            item = {"id": aid, **extra, "consumed_at": 0}
            anchors.append(item)
            by_id[aid] = item
            changed = True
        if changed:
            self._save_anchors(umo, anchors)
        return anchors

    def _anchor_cooldown_ok(self, umo: str, now: int) -> bool:
        """同人 anchor 冷却：`anchor_repeat_cooldown_hours` 内不再提由头。"""
        cd = float(self._float("anchor_repeat_cooldown_hours", 2.0) or 2.0) * 3600
        try:
            last = int(self._meta(f"anchor_last_at:{umo}", 0) or 0)
        except Exception:
            last = 0
        return (now - last) >= cd

    def consume_anchor(self, umo: str, anchor_id: str, now: int) -> bool:
        """发送成功后消费 anchor；loop 类型同时把 open_loop 标为 done。"""
        anchors = self.anchors(umo)
        found: dict[str, Any] | None = None
        for a in anchors:
            if str(a.get("id")) == str(anchor_id) and not int(a.get("consumed_at") or 0):
                a["consumed_at"] = int(now)
                found = a
                break
        if found is None:
            return False
        self._save_anchors(umo, anchors)
        try:
            self.db.set_meta(f"anchor_last_at:{umo}", int(now))
        except Exception:
            pass
        if found.get("kind") == "loop" and self.store is not None:
            try:
                self.store.resolve_open_loop(int(found.get("loop_id", 0) or 0), "done", int(now))
            except Exception:
                pass
        return True

    # ------------------------------------------------------------------ 私聊候选
    def private_candidates(self, umo: str, role_id: str, user_id: str, rel: Any, now: int) -> list[Candidate]:
        out: list[Candidate] = []
        es = self.event_state(umo, role_id, user_id, now)
        turns = es["turns"]
        last_ts = es["last_user_ts"]
        last_user_text = es["last_user_text"]
        last_bot_ts = es["last_bot_ts"]
        last_is_user_only = es["last_is_user_only"]
        last_is_bot_only = es["last_is_bot_only"]
        turns_count = es["turns_count"]
        farewell = bool(es["farewell"])

        # 收尾保护（默认关）：对方刚告别后的一段时间内不发任何主动消息
        if self._flag("closing_guard_enabled", False) and farewell and last_ts:
            try:
                win = self._int("closing_guard_window_seconds", 1800)
                if (now - last_ts) <= win:
                    return []
            except Exception:
                return []

        affinity = float(getattr(rel, "affinity", 50.0) or 0.0)
        libido = float(getattr(rel, "libido", 0.0) or 0.0)

        # 1) 追话：对方最后一句没被接住（告别语交给 closer）
        if self._flag("followup_enabled", True) and last_is_user_only and not farewell:
            after = self._int("followup_after_minutes", 5) * 60
            max_after = self._int("followup_max_minutes", 180) * 60
            cd = self._int("followup_cooldown_minutes", 20) * 60
            since = now - last_ts
            if after <= since <= max_after and (now - self._last_ledger_ts(umo, "followup")) >= cd:
                out.append(
                    Candidate(
                        "followup",
                        "followup",
                        PRIORITY["followup"],
                        "对方上一句话还没有被接住",
                        {"last_user_text": str(last_user_text or "")[:200]},
                    )
                )

        # 2) 接话：你最后一句对方没回（bot-only 事件状态；主动消息之后不算）
        if (
            self._flag("continue_enabled", True)
            and last_is_bot_only
            and last_bot_ts > int(es["proactive_ts"] or 0)
            and last_bot_ts > int(es["continue_ts"] or 0)
        ):
            after = self._int("continue_after_minutes", 2) * 60
            window = self._int("continue_window_hours", 12) * 3600
            since = now - last_bot_ts
            if after <= since <= window:
                out.append(
                    Candidate(
                        "continue",
                        "continue",
                        PRIORITY["continue"],
                        "你上一句发出去后对方还没回",
                        {"last_bot_ts": last_bot_ts},
                    )
                )

        # 3) 问候：落在问候时段且今天还没问候过
        if self._flag("greeting_enabled", True) and not self._greeted_today(umo, now):
            hour = self.clock.as_dt(now).hour
            win = self._greeting_window(hour)
            if win:
                out.append(
                    Candidate("greeting", "greeting", PRIORITY["greeting"], f"现在是{win}，适合打个招呼", {"period": win})
                )

        # 4) 突然想起
        if self._flag("impulse_enabled", True):
            daily_max = self._int("impulse_daily_max", 2)
            cd = self._int("impulse_cooldown_minutes", 180) * 60
            if (
                self._ledger_today(umo, "impulse", now) < max(0, daily_max)
                and (now - self._last_ledger_ts(umo, "impulse")) >= cd
            ):
                out.append(Candidate("impulse", "impulse", PRIORITY["impulse"], "突然想起对方，没什么正事"))

        # 5) 未完成话题 / 约定到点（anchor）
        anchors = self.sync_anchors(umo, role_id, user_id, now)
        if self._anchor_cooldown_ok(umo, now):
            # 5a) loop anchor
            if self._flag("loop_enabled", True) and self.store is not None:
                for a in anchors:
                    if str(a.get("kind")) != "loop" or int(a.get("consumed_at") or 0):
                        continue
                    due = int(a.get("due_at") or 0)
                    expire = int(a.get("expire_at") or 0)
                    if due <= now <= expire:
                        out.append(
                            Candidate(
                                "loop",
                                "loop",
                                PRIORITY["loop"],
                                f"之前聊到一半的话题：{str(a.get('about') or '')[:40]}",
                                {
                                    "topic": str(a.get("about") or ""),
                                    "loop_id": int(a.get("loop_id", 0) or 0),
                                    "anchor_id": str(a.get("id") or ""),
                                },
                            )
                        )
                        break
            # 5b) time anchor（约定/承诺到点）
            if self._flag("cue_followup", True):
                for a in anchors:
                    if str(a.get("kind")) != "time" or int(a.get("consumed_at") or 0):
                        continue
                    due = int(a.get("due_at") or 0)
                    expire = int(a.get("expire_at") or 0)
                    if due <= now <= expire:
                        out.append(
                            Candidate(
                                "anchor",
                                "promise",
                                PRIORITY["anchor"],
                                f"约好的事到点了：{str(a.get('about') or '')[:40]}",
                                {
                                    "about": str(a.get("about") or ""),
                                    "due_at": due,
                                    "anchor_id": str(a.get("id") or ""),
                                },
                            )
                        )
                        break

        # 6) 关心：很久没聊了
        if last_ts and (now - last_ts) >= 12 * 3600:
            out.append(Candidate("check_in", "check_in", PRIORITY["check_in"], "有一阵没聊了，想问问对方怎么样"))

        # 7) 收尾：由对方告别/道谢触发（不再是聊满 3h）
        if self._flag("closer_enabled", True) and last_is_user_only and farewell and last_ts:
            hours = float(self._int("closer_after_hours", 3) or 3)
            cd = float(self._float("anchor_repeat_cooldown_hours", 2.0) or 2.0) * 3600
            if (now - last_ts) <= hours * 3600 and (now - self._last_ledger_ts(umo, "closer")) >= cd:
                out.append(
                    Candidate(
                        "closer",
                        "closer",
                        PRIORITY["closer"],
                        "对方刚刚道别/道谢，想好好收个尾",
                        {"farewell": True, "last_user_text": str(last_user_text or "")[:100]},
                    )
                )

        # 8) 亲密
        if affinity >= float(self._int("intimacy_affection_min", 70)) and libido >= 35:
            cd = float(self._int("intimacy_cooldown_hours", 24) or 24) * 3600
            if (now - self._last_ledger_ts(umo, "intimacy")) >= cd:
                out.append(Candidate("intimacy", "intimacy", PRIORITY["intimacy"], "很想亲近对方"))

        # 9) 分享此刻
        if self.schedule is not None:
            try:
                slot = self.schedule.current(role_id, now)
            except Exception:
                slot = None
            if slot is not None:
                activity = str(getattr(slot, "activity", "") or "")
                if activity and "睡" not in activity:
                    out.append(
                        Candidate("share", "share", PRIORITY["share"], f"此刻正在{activity}", {"activity": activity})
                    )

        # 10) 特别关心
        if self._flag("special_care_enabled", True) and self._is_special_care(user_id, rel, role_id):
            try:
                start, _ = self.clock.local_day_bounds(now)
                hourly = self.db.count_ledger(umo=umo, since_ts=now - 3600, states=("pending", "delivered", "unknown"))
                daily = self.db.count_ledger(umo=umo, since_ts=start, states=("pending", "delivered", "unknown"))
            except Exception:
                hourly = daily = 0
            if (
                hourly < self._int("special_care_hourly_cap", 6)
                and daily < self._int("special_care_daily_cap", 15)
            ):
                out.append(
                    Candidate("special_care", "special_care", PRIORITY["special_care"], "特别关心对方，想问问近况")
                )

        # 11) 兜底
        out.append(Candidate("warm_small", FALLBACK_INTENT, PRIORITY["warm_small"], "轻轻跟对方说一句"))

        out.sort(key=lambda c: c.priority, reverse=True)
        return out

    def _greeting_window(self, hour: int) -> str:
        def _in(start: int, end: int) -> bool:
            return start <= hour < end

        if _in(self._int("greeting_morning_start", 7), self._int("greeting_morning_end", 11)):
            return "早上"
        if _in(self._int("greeting_midday_start", 12), self._int("greeting_midday_end", 14)):
            return "中午"
        if _in(self._int("greeting_night_start", 21), self._int("greeting_night_end", 24)):
            return "晚上"
        return ""

    def _is_special_care(self, user_id: str, rel: Any, role_id: str = "", umo: str = "") -> bool:
        try:
            uids = [str(x) for x in (self.config.get_list("special_care_uids") or [])]
            targets = [str(x) for x in (self.config.get_list("special_care_targets") or [])]
        except Exception:
            uids, targets = [], []
        if user_id and (user_id in uids or user_id in targets):
            return True
        for t in targets:
            if not t:
                continue
            if umo and (t == umo or t in umo):
                return True
            if user_id and (t == user_id or t.endswith(":" + user_id)):
                return True
        if not self._flag("special_care_auto", True):
            return False
        try:
            aff = float(getattr(rel, "affinity", 0.0) or 0.0)
        except Exception:
            aff = 0.0
        if aff < float(self._int("special_care_min_affection", 55)):
            return False
        min_turns = max(0, self._int("special_care_min_turns", 100))
        min_msgs = max(0, self._int("special_care_min_messages", 60))
        if min_turns <= 0 and min_msgs <= 0:
            return True
        try:
            rows = self.db.recent_events(role_id or "default", user_id, limit=max(min_turns, min_msgs) + 5, kinds=["turn"])
        except Exception:
            rows = []
        if len(rows) < min_turns:
            return False
        msgs = sum(1 for r in rows if str(r["text"] or "").strip())
        return msgs >= min_msgs

    # ------------------------------------------------------------------ 群聊候选
    def _group_target_allowed(self, umo: str) -> bool:
        try:
            targets = [str(x) for x in (self.config.get_list("group_targets") or []) if str(x)]
        except Exception:
            targets = []
        if not targets:
            return True
        u = str(umo or "")
        gid = u.rsplit(":", 1)[-1] if ":" in u else u
        for t in targets:
            if t == u or (gid and (t == gid or t.endswith(f":{gid}") or t in u)):
                return True
        return False

    def _group_meta(self, umo: str) -> dict[str, Any]:
        try:
            st = self.db.get_group_state(umo)
        except Exception:
            st = None
        if st is None:
            return {}
        try:
            meta = json.loads(st["meta_json"]) if st["meta_json"] else {}
        except Exception:
            meta = {}
        return meta if isinstance(meta, dict) else {}

    def _group_key(self, meta: dict[str, Any]) -> str:
        """最近一条群消息的归一化指纹，用于话题/事件去重。"""
        recent = meta.get("recent") if isinstance(meta, dict) else None
        if not isinstance(recent, list):
            return ""
        for item in reversed(recent):
            if isinstance(item, dict) and str(item.get("text") or "").strip():
                return normalize(str(item.get("text") or ""))[:80]
        return ""

    def group_candidates(self, umo: str, now: int) -> list[Candidate]:
        out: list[Candidate] = []
        if not self._group_target_allowed(umo):
            return []
        try:
            st = self.db.get_group_state(umo)
        except Exception:
            st = None
        meta = self._group_meta(umo)
        last_msg = int(st["last_message_at"] or 0) if st is not None else 0
        last_bot = int(st["last_bot_at"] or 0) if st is not None else 0
        flow_until = int(st["flow_until"] or 0) if st is not None else 0
        ignored = int(st["ignored_streak"] or 0) if st is not None else 0
        day_start = self._group_day_start(now)

        # 0) 群聊每日总上限（0=不限）：所有已发送的群主动消息
        daily_cap = self._int("group_daily_total_cap", 0)
        if daily_cap > 0:
            try:
                used = self.db.count_ledger(umo=umo, since_ts=day_start, states=("pending", "delivered", "unknown"))
            except Exception:
                used = 0
            if used >= daily_cap:
                return []
        cur_key = self._group_key(meta)

        # 1) 群接话：话题还在流动
        if self._flag("group_flow_enabled", True):
            min_gap = self._int("flow_min_gap_seconds", 90)
            window = self._int("flow_window_minutes", 8) * 60
            max_replies = self._int("flow_max_replies_per_window", 3)
            hourly_cap = self._int("flow_hourly_cap", 6)
            in_flow = (flow_until > now) or (last_msg and (now - last_msg) <= window)
            if in_flow and (now - last_bot) >= min_gap and ignored < self._int("flow_ignored_exit", 2):
                recent = self.db.count_ledger(
                    umo=umo,
                    since_ts=max(0, now - window),
                    states=("pending", "delivered", "unknown"),
                )
                hourly = self.db.count_ledger(
                    umo=umo, since_ts=now - 3600, states=("pending", "delivered", "unknown")
                )
                if recent < max_replies and hourly < hourly_cap:
                    out.append(
                        Candidate("group_flow", "group_flow", PRIORITY["group_flow"], "群里正聊着，可以顺着接一句")
                    )

        # 2) 冷场接话：你最后一句没人接
        if self._flag("group_silence_followup_enabled", True) and last_bot and last_msg <= last_bot:
            after = self._int("group_silence_followup_after_minutes", 10) * 60
            if (now - last_bot) >= after and ignored < self._int("flow_ignored_exit", 2):
                out.append(
                    Candidate(
                        "group_silence_followup",
                        "group_flow",
                        PRIORITY["group_silence_followup"],
                        "你上一句在群里没人接，想轻轻补一句",
                    )
                )

        # 3) 群破冰：群里安静很久；只数 group_icebreak；按最近主题去重
        if self._flag("group_icebreak_enabled", True):
            idle = float(self._int("group_idle_hours", 1) or 1) * 3600
            if last_msg == 0 or (now - last_msg) >= idle:
                sent = self._ledger_today(umo, "group_icebreak", now)
                dedup = cur_key and cur_key == str(meta.get("icebreak_key") or "")
                dedup_hours = float(self._float("group_event_dedup_hours", 12.0) or 12.0) * 3600
                if dedup and (now - int(meta.get("icebreak_at", 0) or 0)) < dedup_hours:
                    dedup = True
                else:
                    dedup = False
                if sent < self._int("icebreak_daily_cap", 2) and not dedup:
                    out.append(
                        Candidate(
                            "group_icebreak",
                            "group_icebreak",
                            PRIORITY["group_icebreak"],
                            "群里安静好一阵了",
                            {"topic_key": cur_key, "max_parts": self._int("group_topic_max_segments", 2)},
                        )
                    )

        # 4) 群话题；只数 group_topic；按最近主题去重
        if self._flag("group_topic_enabled", True):
            gap = float(self._int("group_topic_gap_hours", 2.5) or 2.5) * 3600
            last_topic = int(st["topic_last_at"] or 0) if st is not None else 0
            if last_topic == 0 or (now - last_topic) >= gap:
                sent = self._ledger_today(umo, "group_topic", now)
                dedup_hours = float(self._float("group_topic_dedup_hours", 6.0) or 6.0) * 3600
                dedup = bool(
                    cur_key
                    and cur_key == str(meta.get("topic_key") or "")
                    and (now - int(meta.get("topic_at", 0) or 0)) < dedup_hours
                )
                if sent < self._int("group_topic_daily_cap", 1) and not dedup:
                    out.append(
                        Candidate(
                            "group_topic",
                            "group_topic",
                            PRIORITY["group_topic"],
                            "可以抛一个大家感兴趣的话题",
                            {"topic_key": cur_key, "max_parts": self._int("group_topic_max_segments", 2)},
                        )
                    )

        # 5) 群收尾：窗口内消息数 ≥ 阈值 且 已静默 N 秒，且不在冷却内
        if self._flag("group_closeout_enabled", True) and last_msg:
            win = max(1, self._int("group_closeout_window_seconds", 300))
            threshold = max(1, self._int("group_closeout_threshold", 3))
            cooldown = max(0, self._int("group_closeout_cooldown_seconds", 900))
            recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
            msgs = 0
            for item in recent:
                if isinstance(item, dict):
                    try:
                        if int(item.get("ts", 0) or 0) >= now - win:
                            msgs += 1
                    except Exception:
                        continue
            quiet = now - last_msg
            last_close = int(meta.get("closeout_last_at", 0) or 0)
            if (
                msgs >= threshold
                and quiet >= CLOSEOUT_QUIET_SECONDS
                and quiet <= win
                and (now - last_close) >= cooldown
            ):
                out.append(
                    Candidate(
                        "group_closeout",
                        "group_closeout",
                        PRIORITY["group_closeout"],
                        "群里聊得差不多了",
                        {"msg_count": msgs},
                    )
                )

        # 不再有 group_warm 永在兜底：没有合适由头就不发
        out.sort(key=lambda c: c.priority, reverse=True)
        return out

    def _group_day_start(self, now: int) -> int:
        try:
            start, _ = self.clock.local_day_bounds(now)
            return start
        except Exception:
            return now - 86400

    # ------------------------------------------------------------------ 提示词
    def recent_context(self, role_id: str, user_id: str, now: int, limit: int = 0) -> list[str]:
        n = limit or self._int("context_inject_count", 8)
        rows = self._recent_turns(role_id, user_id, now, limit=max(10, n * 2))
        return _rows_to_lines(rows, limit=max(1, n))

    def group_context(self, umo: str, limit: int = 0) -> list[str]:
        """群聊参考消息：`group_ref_lib_enabled` 开启时，按 `group_ref_prompt_count` 取最近消息。"""
        if not self._flag("group_ref_lib_enabled", True):
            return []
        n = int(limit or self._int("group_ref_prompt_count", 8) or 8)
        meta = self._group_meta(umo)
        items: list[tuple[int, str]] = []
        for key, prefix in (("recent", "recent"), ("bot_recent", "bot")):
            arr = meta.get(key) if isinstance(meta.get(key), list) else []
            for it in arr:
                if not isinstance(it, dict):
                    continue
                text = str(it.get("text") or "").strip()
                if not text:
                    continue
                ts = int(it.get("ts", 0) or 0)
                if prefix == "recent":
                    who = str(it.get("name") or it.get("user_id") or "群友")
                    items.append((ts, f"{who}：{text[:100]}"))
                else:
                    items.append((ts, f"你：{text[:100]}"))
        items.sort(key=lambda x: x[0])
        return [line for _, line in items[-max(1, n):]]

    def build_prompt(
        self,
        candidate: Candidate,
        *,
        is_group: bool,
        recent_lines: list[str],
        state_lines: list[str],
        activity: str = "",
        period: str = "",
        persona_name: str = "",
        max_len: int | None = None,
    ) -> str:
        """生成 direct 模式用的 prompt（system_prompt 另传 persona）。"""
        limit = max_len or self._int("max_message_length", 120)
        hint = intent_hint(candidate.intent, activity=activity or "发呆", period=period or "现在")
        lines: list[str] = []
        lines.append(f"你是{persona_name or '角色'}。现在没有人给你发消息，你想主动发一条消息。")
        lines.append(f"意图：{intent_label(candidate.intent)}——{hint}")
        lines.append(f"由头：{candidate.reason}")
        if state_lines:
            lines.append("你此刻的状态：")
            lines.extend(f"- {s}" for s in state_lines)
        if recent_lines:
            lines.append("最近的对话：")
            lines.extend(f"- {s}" for s in recent_lines)
        if is_group and recent_lines:
            lines.append("这是群聊，可以自然地插一句话。")
        lines.append(
            f"要求：只输出你要发的那条消息本身，不要解释、不要加引号、不要提“主动消息”或“系统”。"
            f"像真人发消息那样自然、口语化，不超过 {limit} 字。"
        )
        return "\n".join(lines)

    def build_cue(
        self,
        candidate: Candidate,
        *,
        is_group: bool,
        recent_lines: list[str],
        state_lines: list[str],
        activity: str = "",
        period: str = "",
        persona_name: str = "",
        max_len: int | None = None,
    ) -> str:
        """生成 wake 模式的 user_prompt（会进入主代理管道）。"""
        limit = max_len or self._int("max_message_length", 120)
        hint = intent_hint(candidate.intent, activity=activity or "发呆", period=period or "现在")
        lines = [
            "【主动消息任务】现在没有人给你发消息，你想主动给对方发一条消息。",
            f"意图：{intent_label(candidate.intent)}——{hint}",
            f"由头：{candidate.reason}",
        ]
        if state_lines:
            lines.append("你此刻的状态：" + "；".join(s for s in state_lines if s))
        if recent_lines:
            lines.append("最近的对话：")
            lines.extend(f"- {s}" for s in recent_lines)
        if is_group:
            lines.append("这是群聊，自然地插一句话即可。")
        lines.append(
            f"只输出你要发的那条消息本身（不要解释、不要加引号、不要写“主动消息”），不超过 {limit} 字，口语化、自然。"
        )
        return "\n".join(lines)
