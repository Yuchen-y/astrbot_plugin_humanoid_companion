"""主动消息候选（由头）生成与提示词构造。

私聊候选：问候 / 追话 / 接话 / 突然想起 / 未完成话题 / 收尾 / 亲密 / 分享此刻 /
关心 / 特别关心 / 轻轻一句。
群聊候选：群接话 / 冷场接话 / 群破冰 / 群话题 / 群收尾。

每个候选都带 `priority` 与可读 `reason`，由 `ProactiveEngine` 排序后尝试。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .intents import FALLBACK_INTENT, intent_hint, intent_label

# 候选优先级
PRIORITY = {
    "special_care": 90,
    "followup": 82,
    "group_flow": 80,
    "continue": 72,
    "group_silence_followup": 70,
    "loop": 66,
    "greeting": 62,
    "group_icebreak": 60,
    "group_topic": 56,
    "group_closeout": 52,
    "check_in": 54,
    "impulse": 50,
    "intimacy": 46,
    "closer": 42,
    "share": 36,
    "warm_small": 10,
    "group_warm": 8,
}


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


def _rows_to_lines(rows: list[Any], limit: int = 8) -> list[str]:
    """把 events 行转成“对方：…/你：…”的对话摘要行。"""
    lines: list[str] = []
    for row in rows[-limit:]:
        try:
            text = str(row["text"] or "").strip()
            meta = row["meta_json"]
            meta = json.loads(meta) if isinstance(meta, str) and meta else (meta or {})
        except Exception:
            continue
        if not text:
            continue
        if str(row["kind"] or "") in ("lili_user",):
            lines.append(f"对方：{text[:120]}")
            continue
        bot = ""
        if isinstance(meta, dict):
            bot = str(meta.get("bot_text") or "").strip()
        lines.append(f"对方：{text[:120]}")
        if bot:
            lines.append(f"你：{bot[:120]}")
    return lines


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
        return sum(1 for r in rows if str(r["kind"] or "") == kind)

    def _last_ledger_ts(self, umo: str, kind: str = "") -> int:
        rows = self.db.recent_ledger(umo=umo, limit=5)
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

    # ------------------------------------------------------------------ 私聊候选
    def private_candidates(self, umo: str, role_id: str, user_id: str, rel: Any, now: int) -> list[Candidate]:
        out: list[Candidate] = []
        turns = self._recent_turns(role_id, user_id, now)
        last_ts = int(turns[-1]["ts"]) if turns else 0
        last_is_user_only = False
        last_bot_ts = 0
        turns_count = len(turns)
        if turns:
            try:
                meta = turns[-1]["meta_json"]
                meta = json.loads(meta) if isinstance(meta, str) and meta else (meta or {})
            except Exception:
                meta = {}
            bot = str((meta or {}).get("bot_text") or "").strip()
            last_is_user_only = not bot
            for row in reversed(turns):
                try:
                    m = row["meta_json"]
                    m = json.loads(m) if isinstance(m, str) and m else (m or {})
                except Exception:
                    m = {}
                if str((m or {}).get("bot_text") or "").strip():
                    last_bot_ts = int(row["ts"] or 0)
                    break

        affinity = float(getattr(rel, "affinity", 50.0) or 0.0)
        libido = float(getattr(rel, "libido", 0.0) or 0.0)

        # 1) 追话：对方最后一句没被接住
        if self._flag("followup_enabled", True) and last_is_user_only:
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
                        {"last_user_text": str(turns[-1]["text"] or "")[:200]},
                    )
                )

        # 2) 接话：你最后一句对方没回
        if self._flag("continue_enabled", True) and last_bot_ts and last_bot_ts > last_ts:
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

        # 5) 未完成话题
        if self._flag("loop_enabled", True) and self.store is not None:
            try:
                loops = self.store.list_open_loops(role_id, status="open", user_id=user_id, limit=5)
            except Exception:
                loops = []
            min_h = float(self._int("loop_min_hours", 2) or 2)
            max_h = float(self._int("loop_max_hours", 20) or 20)
            for loop in loops:
                age_h = (now - int(getattr(loop, "created_at", 0) or 0)) / 3600.0
                if min_h <= age_h <= max_h:
                    out.append(
                        Candidate(
                            "loop",
                            "loop",
                            PRIORITY["loop"],
                            f"之前聊到一半的话题：{str(getattr(loop, 'topic', '') or '')[:40]}",
                            {"topic": str(getattr(loop, "topic", "") or ""), "loop_id": int(getattr(loop, "id", 0) or 0)},
                        )
                    )
                    break

        # 6) 关心：很久没聊了
        if last_ts and (now - last_ts) >= 12 * 3600:
            out.append(Candidate("check_in", "check_in", PRIORITY["check_in"], "有一阵没聊了，想问问对方怎么样"))

        # 7) 收尾：聊得挺久
        if self._flag("closer_enabled", True) and turns_count >= 3:
            hours = float(self._int("closer_after_hours", 3) or 3)
            if last_ts and (now - last_ts) >= hours * 3600 and not last_is_user_only:
                out.append(Candidate("closer", "closer", PRIORITY["closer"], "聊了挺久了，想自然收个尾"))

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
        if self._flag("special_care_enabled", True) and self._is_special_care(user_id, rel):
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

    def _is_special_care(self, user_id: str, rel: Any) -> bool:
        try:
            uids = [str(x) for x in (self.config.get_list("special_care_uids") or [])]
            targets = [str(x) for x in (self.config.get_list("special_care_targets") or [])]
        except Exception:
            uids, targets = [], []
        if user_id and (user_id in uids or user_id in targets):
            return True
        if not self._flag("special_care_auto", True):
            return False
        try:
            aff = float(getattr(rel, "affinity", 0.0) or 0.0)
        except Exception:
            aff = 0.0
        return aff >= float(self._int("special_care_min_affection", 55))

    # ------------------------------------------------------------------ 群聊候选
    def group_candidates(self, umo: str, now: int) -> list[Candidate]:
        out: list[Candidate] = []
        try:
            st = self.db.get_group_state(umo)
        except Exception:
            st = None
        last_msg = int(st["last_message_at"] or 0) if st is not None else 0
        last_bot = int(st["last_bot_at"] or 0) if st is not None else 0
        flow_until = int(st["flow_until"] or 0) if st is not None else 0
        ignored = int(st["ignored_streak"] or 0) if st is not None else 0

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

        # 3) 群破冰：群里安静很久
        if self._flag("group_icebreak_enabled", True):
            idle = float(self._int("group_idle_hours", 1) or 1) * 3600
            if (last_msg == 0 or (now - last_msg) >= idle):
                day_start = self._group_day_start(now)
                sent = sum(
                    1
                    for r in self.db.recent_ledger(umo=umo, limit=100, since_ts=day_start)
                    if str(r["kind"] or "") in ("group_icebreak", "group_topic")
                )
                if sent < self._int("icebreak_daily_cap", 2):
                    out.append(Candidate("group_icebreak", "group_icebreak", PRIORITY["group_icebreak"], "群里安静好一阵了"))

        # 4) 群话题
        if self._flag("group_topic_enabled", True):
            gap = float(self._int("group_topic_gap_hours", 2.5) or 2.5) * 3600
            last_topic = int(st["topic_last_at"] or 0) if st is not None else 0
            if last_topic == 0 or (now - last_topic) >= gap:
                day_start = self._group_day_start(now)
                sent = sum(
                    1
                    for r in self.db.recent_ledger(umo=umo, limit=100, since_ts=day_start)
                    if str(r["kind"] or "") == "group_topic"
                )
                if sent < self._int("group_topic_daily_cap", 1):
                    out.append(Candidate("group_topic", "group_topic", PRIORITY["group_topic"], "可以抛一个大家感兴趣的话题"))

        # 5) 群收尾
        if self._flag("group_closeout_enabled", True) and last_msg:
            win = self._int("group_closeout_window_seconds", 300)
            since = now - last_msg
            if win <= since <= win * 3:
                out.append(Candidate("group_closeout", "group_closeout", PRIORITY["group_closeout"], "群里聊得差不多了"))

        out.append(Candidate("group_warm", "group_flow", PRIORITY["group_warm"], "在群里轻轻说一句"))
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

    def group_context(self, umo: str, limit: int = 8) -> list[str]:
        """群聊参考消息：从 group_state.meta.recent 里取。"""
        try:
            st = self.db.get_group_state(umo)
            meta = json.loads(st["meta_json"]) if st is not None and st["meta_json"] else {}
        except Exception:
            meta = {}
        recent = (meta or {}).get("recent") if isinstance(meta, dict) else None
        lines: list[str] = []
        if isinstance(recent, list):
            for item in recent[-limit:]:
                if isinstance(item, dict):
                    who = str(item.get("name") or item.get("user_id") or "群友")
                    text = str(item.get("text") or "").strip()
                    if text:
                        lines.append(f"{who}：{text[:100]}")
        return lines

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
