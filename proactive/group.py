"""群聊状态与气氛追踪（group_state 表 + 近期消息参考库 + 读空气状态）。

负责：
- 记录群消息、机器人发言、被无视次数、话题流动窗口；
- 维护近期消息样本（`group_ref_sample_size`），供群聊 prompt / 参考库使用；
- 「读空气」：`air_decision` 根据被 @/点名/问句/刷屏强度给出是否接话的建议（事件驱动）；
- 隐私：`group_store_message_text=false` 时不保存/清空正文；
- 被无视计数：`observe` 不清零，bot 发言后第一条别人消息 `mark_ignored` 一次，
  `on_bot_message`（主动或普通回复）重置。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

_QUESTION_RE = re.compile(r"[?？]|吗[。.!！~～]?$|呢[。.!！~～]?$|怎么|为什么|为啥|谁|有没有|有人|咋|如何|几点|哪里|哪儿")
_AIR_WINDOW_SECONDS = 90


class GroupManager:
    """群聊状态管理器。"""

    def __init__(self, config: Any, db: Any, clock: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ 工具
    def _int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.config.get_int(key, default))
        except Exception:
            return default

    def _flag(self, key: str, default: bool = False) -> bool:
        try:
            return bool(self.config.get_bool(key, default))
        except Exception:
            return default

    def store_text(self) -> bool:
        """群聊是否允许保存消息正文（`group_store_message_text`）。"""
        return self._flag("group_store_message_text", True)

    def _meta(self, umo: str) -> dict[str, Any]:
        try:
            st = self.db.get_group_state(umo)
            if st is None:
                return {}
            raw = st["meta_json"]
            return json.loads(raw) if isinstance(raw, str) and raw else (raw or {})
        except Exception:
            return {}

    def _save_meta(self, umo: str, meta: dict[str, Any], **fields: Any) -> None:
        try:
            self.db.save_group_state(umo, meta=meta, **fields)
        except Exception as exc:
            logger.debug("保存群 meta 失败: %s", exc)

    def state(self, umo: str) -> dict[str, Any]:
        try:
            st = self.db.get_group_state(umo)
        except Exception:
            st = None
        if st is None:
            return {
                "umo": umo,
                "last_message_at": 0,
                "last_bot_at": 0,
                "flow_until": 0,
                "ignored_streak": 0,
                "topic_last_at": 0,
                "icebreak_last_at": 0,
            }
        return {
            "umo": umo,
            "last_message_at": int(st["last_message_at"] or 0),
            "last_bot_at": int(st["last_bot_at"] or 0),
            "flow_until": int(st["flow_until"] or 0),
            "ignored_streak": int(st["ignored_streak"] or 0),
            "topic_last_at": int(st["topic_last_at"] or 0),
            "icebreak_last_at": int(st["icebreak_last_at"] or 0),
        }

    # ------------------------------------------------------------------ 写入
    def observe(
        self,
        umo: str,
        user_id: str,
        name: str,
        text: str,
        now: int | None = None,
        *,
        is_at: bool = False,
        bot_names: tuple[str, ...] | list[str] = (),
    ) -> None:
        """收到一条群消息。

        - 不再清零 `ignored_streak`：bot 发言后若别人消息没有 @/点名 bot，则计一次被无视
          （同一条 bot 发言只计一次，靠 meta `ignored_ack_at` 防重复）；
        - `is_at=True` 或消息点名 bot（`bot_names`）视为回应，清零被无视计数；
        - `group_store_message_text=false` 时不保存正文（已有样本正文一并清空）。
        """
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        store = self.store_text()
        raw_text = str(text or "")
        if not store:
            raw_text = ""
        recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
        if not store:
            for item in recent:
                if isinstance(item, dict):
                    item["text"] = ""
        recent.append(
            {
                "user_id": str(user_id or ""),
                "name": str(name or user_id or "群友")[:40],
                "text": raw_text[:200],
                "ts": ts,
            }
        )
        sample = max(5, self._int("group_ref_sample_size", 30))
        meta["recent"] = recent[-sample:]

        hold = max(0, self._int("flow_hold_seconds", 120))
        fields: dict[str, Any] = {
            "last_message_at": ts,
            "flow_until": ts + hold,
        }
        st = self.state(umo)
        last_bot_at = int(st.get("last_bot_at", 0) or 0)
        ack = int(meta.get("ignored_ack_at", 0) or 0)
        mentioned = bool(is_at)
        if not mentioned and bot_names:
            low = str(text or "").lower()
            mentioned = any(str(n).strip() and str(n).strip().lower() in low for n in bot_names)
        if mentioned:
            # 有回应：清零并记 ack，避免后续同一 bot 发言再计
            fields["ignored_streak"] = 0
            meta["ignored_ack_at"] = ts
        elif last_bot_at > 0 and last_bot_at > ack:
            # bot 说完后第一条别人消息且没 @/点名 bot → 被无视 +1（每条 bot 发言只计一次）
            streak = int(st.get("ignored_streak", 0) or 0) + 1
            meta["ignored_ack_at"] = ts
            fields["ignored_streak"] = streak
        self._save_meta(umo, meta, **fields)

    def on_bot_message(
        self,
        umo: str,
        now: int | None = None,
        *,
        proactive: bool = False,
        text: str = "",
        bot_name: str = "",
    ) -> None:
        """记录 bot 在群里发言（主动或普通回复）：重置被无视计数，更新 last_bot_at。"""
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        st = self.state(umo)
        hold = max(0, self._int("flow_hold_seconds", 120))
        in_flow = int(st.get("flow_until", 0) or 0) > ts
        fields: dict[str, Any] = {"last_bot_at": ts, "ignored_streak": 0}
        if proactive or in_flow:
            fields["flow_until"] = ts + hold
        # 关键：不能把 ignored_ack_at 设成 ts，否则下一条别人的消息会因 last_bot_at > ack
        # 不成立而无法计一次“被无视”。清零后，bot 发言后的第一条非 @/点名消息计 +1。
        meta["ignored_ack_at"] = 0
        if self.store_text() and (text or "").strip():
            bot_recent = meta.get("bot_recent") if isinstance(meta.get("bot_recent"), list) else []
            bot_recent.append({"name": str(bot_name or "bot")[:40], "text": str(text)[:200], "ts": ts})
            meta["bot_recent"] = bot_recent[-10:]
        self._save_meta(umo, meta, **fields)

    def mark_ignored(self, umo: str) -> int:
        st = self.state(umo)
        streak = int(st.get("ignored_streak", 0)) + 1
        try:
            self.db.save_group_state(umo, ignored_streak=streak)
        except Exception:
            pass
        return streak

    def reset_ignored(self, umo: str) -> None:
        try:
            self.db.save_group_state(umo, ignored_streak=0)
        except Exception:
            pass

    def mark_topic(self, umo: str, now: int | None = None, key: str = "") -> None:
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        meta["topic_key"] = str(key or "")
        meta["topic_at"] = ts
        try:
            self._save_meta(umo, meta, topic_last_at=ts)
        except Exception:
            pass

    def mark_icebreak(self, umo: str, now: int | None = None, key: str = "") -> None:
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        meta["icebreak_key"] = str(key or "")
        meta["icebreak_at"] = ts
        try:
            self._save_meta(umo, meta, icebreak_last_at=ts)
        except Exception:
            pass

    def mark_proactive(self, umo: str, now: int | None = None) -> None:
        """记录本群最近一次主动消息时间（`group_proactive_gap_seconds` 用）。"""
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        meta["last_proactive_at"] = ts
        try:
            self._save_meta(umo, meta)
        except Exception:
            pass
        try:
            self.db.set_meta("proactive_group_last_bot_at", ts)
        except Exception:
            pass

    def last_proactive_at(self, umo: str) -> int:
        meta = self._meta(umo)
        return int(meta.get("last_proactive_at", 0) or 0)

    def mark_closeout(self, umo: str, now: int | None = None) -> None:
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        meta["closeout_last_at"] = ts
        try:
            self._save_meta(umo, meta)
        except Exception:
            pass

    def last_closeout_at(self, umo: str) -> int:
        meta = self._meta(umo)
        return int(meta.get("closeout_last_at", 0) or 0)

    # ------------------------------------------------------------------ 读空气
    def air_decision(
        self,
        umo: str,
        user_id: str,
        name: str,
        text: str,
        now: int | None = None,
        *,
        is_at: bool = False,
        bot_names: tuple[str, ...] | list[str] = (),
    ) -> dict[str, Any]:
        """事件驱动的「读空气」决策：这条群消息值不值得 bot 接话。

        只给出决策与理由，不自己写台词；接入方（main.py）在 `join=True` 时把
        `event.is_wake=True` 交回正常回复链路即可。评估频率由 `group_air_gap_seconds`
        控制（每条消息只评估一次），每小时最多 `AIR_MAX_PER_HOUR` 次接话（常量 6）。
        """
        ts = int(now if now is not None else self.clock.ts())
        out: dict[str, Any] = {"join": False, "score": 0.0, "reason": "", "signals": {}}
        if not self._flag("group_air_enabled", True):
            out["reason"] = "group_air_enabled=false"
            return out
        meta = self._meta(umo)
        air = meta.get("air") if isinstance(meta.get("air"), dict) else {}
        gap = max(0, self._int("group_air_gap_seconds", 60))
        last_eval = int(air.get("last_eval_at", 0) or 0)
        if gap and last_eval and ts - last_eval < gap:
            out["reason"] = "air_gap"
            return out
        actions = [int(x) for x in (air.get("actions") or []) if int(x or 0)]
        actions = [a for a in actions if a > ts - 3600]
        if len(actions) >= 6:
            out["reason"] = "air_hourly_cap"
            return out
        recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
        window = [
            m
            for m in recent
            if isinstance(m, dict) and ts - int(m.get("ts", 0) or 0) <= _AIR_WINDOW_SECONDS
        ]
        raw_text = str(text or "")
        low = raw_text.lower()
        mentioned = bool(is_at) or any(
            str(n).strip() and str(n).strip().lower() in low for n in (bot_names or ())
        )
        question = bool(_QUESTION_RE.search(raw_text))
        burst = len(window)
        from_others = sum(1 for m in window if str(m.get("user_id", "")) == str(user_id or ""))
        score = 0.0
        signals: dict[str, Any] = {
            "at": bool(is_at),
            "mention": mentioned,
            "question": question,
            "burst": burst,
            "same_user": from_others,
        }
        if is_at:
            score += 3.0
        if mentioned:
            score += 2.0
        if question:
            score += 1.0
        if burst >= 3:
            score += 1.5
        elif burst == 2:
            score += 0.5
        if from_others >= 2:
            score += 0.5
        if "!" in raw_text or "！" in raw_text:
            score += 0.5
        if len(raw_text) >= 20:
            score += 0.5
        out["signals"] = signals
        out["score"] = round(score, 2)

        # 不许插嘴别人对话时：只有被 @/点名或仍在 flow 窗口内才考虑接话
        if not self._flag("group_interject_others", True):
            st = self.state(umo)
            in_flow = int(st.get("flow_until", 0) or 0) > ts
            if not mentioned and not is_at and not in_flow:
                out["reason"] = "interject_disabled"
                air["last_eval_at"] = ts
                meta["air"] = air
                self._save_meta(umo, meta)
                return out

        threshold = 2.0
        join = score >= threshold
        if join:
            actions.append(ts)
            air["last_join_at"] = ts
        air["last_eval_at"] = ts
        air["actions"] = actions[-12:]
        meta["air"] = air
        self._save_meta(umo, meta)
        out["join"] = join
        out["reason"] = "join" if join else "low_air"
        if mentioned and self._flag("group_mention_member", False):
            out["mention_name"] = str(name or user_id or "")[:20]
        return out

    # ------------------------------------------------------------------ 读取
    def recent_lines(self, umo: str, limit: int = 0) -> list[str]:
        meta = self._meta(umo)
        recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
        n = limit or self._int("group_ref_prompt_count", 8)
        lines: list[str] = []
        for item in recent[-max(1, n):]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("user_id") or "群友")
            text = str(item.get("text") or "").strip()
            if text:
                lines.append(f"{name}：{text[:100]}")
        return lines

    def recent_messages(self, umo: str, limit: int = 20) -> list[dict[str, Any]]:
        meta = self._meta(umo)
        recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
        return [m for m in recent[-max(1, limit):] if isinstance(m, dict)]

    def bot_recent_texts(self, umo: str, limit: int = 10) -> list[str]:
        meta = self._meta(umo)
        rows = meta.get("bot_recent") if isinstance(meta.get("bot_recent"), list) else []
        out = [str(m.get("text") or "") for m in rows[-max(1, limit):] if isinstance(m, dict)]
        return [t for t in out if t.strip()]

    def list_groups(self, limit: int = 50) -> list[dict[str, Any]]:
        try:
            rows = self.db.list_group_states(limit=limit)
        except Exception:
            rows = []
        out: list[dict[str, Any]] = []
        for row in rows:
            out.append(
                {
                    "umo": row["umo"],
                    "last_message_at": int(row["last_message_at"] or 0),
                    "last_bot_at": int(row["last_bot_at"] or 0),
                    "ignored_streak": int(row["ignored_streak"] or 0),
                }
            )
        return out

    def prune(self, now: int | None = None) -> int:
        """清理超过保留天数的群消息样本。"""
        ts = int(now if now is not None else self.clock.ts())
        days = self._int("group_message_retention_days", 30)
        if days <= 0:
            return 0
        cutoff = ts - days * 86400
        removed = 0
        try:
            rows = self.db.list_group_states(limit=200)
        except Exception:
            return 0
        for row in rows:
            umo = row["umo"]
            meta = self._meta(umo)
            recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
            kept = [m for m in recent if int((m or {}).get("ts", 0) or 0) >= cutoff]
            bot_recent = meta.get("bot_recent") if isinstance(meta.get("bot_recent"), list) else []
            kept_bot = [m for m in bot_recent if int((m or {}).get("ts", 0) or 0) >= cutoff]
            if len(kept) != len(recent) or len(kept_bot) != len(bot_recent):
                removed += (len(recent) - len(kept)) + (len(bot_recent) - len(kept_bot))
                meta["recent"] = kept
                meta["bot_recent"] = kept_bot
                try:
                    self.db.save_group_state(umo, meta=meta)
                except Exception:
                    pass
        return removed
