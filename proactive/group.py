"""群聊状态与气氛追踪（group_state 表 + 近期消息参考库）。

负责：
- 记录群消息、机器人发言、被无视次数、话题流动窗口；
- 维护近期消息样本（`group_ref_sample_size`），供群聊 prompt / 参考库使用；
- 提供群聊候选与闸门需要的只读状态。
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger("astrbot_plugin_humanoid_companion")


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

    def _meta(self, umo: str) -> dict[str, Any]:
        try:
            st = self.db.get_group_state(umo)
            if st is None:
                return {}
            raw = st["meta_json"]
            return json.loads(raw) if isinstance(raw, str) and raw else (raw or {})
        except Exception:
            return {}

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
    def observe(self, umo: str, user_id: str, name: str, text: str, now: int | None = None) -> None:
        """收到一条群消息。"""
        ts = int(now if now is not None else self.clock.ts())
        meta = self._meta(umo)
        recent = meta.get("recent") if isinstance(meta.get("recent"), list) else []
        recent.append(
            {
                "user_id": str(user_id or ""),
                "name": str(name or user_id or "群友")[:40],
                "text": str(text or "")[:200],
                "ts": ts,
            }
        )
        sample = max(5, self._int("group_ref_sample_size", 30))
        meta["recent"] = recent[-sample:]
        hold = max(0, self._int("flow_hold_seconds", 120))
        try:
            self.db.save_group_state(
                umo,
                last_message_at=ts,
                flow_until=ts + hold,
                ignored_streak=0,
                meta=meta,
            )
        except Exception as exc:
            logger.debug("更新群状态失败: %s", exc)

    def on_bot_message(self, umo: str, now: int | None = None, *, proactive: bool = False) -> None:
        ts = int(now if now is not None else self.clock.ts())
        fields: dict[str, Any] = {"last_bot_at": ts}
        if proactive:
            fields["flow_until"] = ts + max(0, self._int("flow_hold_seconds", 120))
        try:
            self.db.save_group_state(umo, **fields)
        except Exception:
            pass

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

    def mark_topic(self, umo: str, now: int | None = None) -> None:
        ts = int(now if now is not None else self.clock.ts())
        try:
            self.db.save_group_state(umo, topic_last_at=ts)
        except Exception:
            pass

    def mark_icebreak(self, umo: str, now: int | None = None) -> None:
        ts = int(now if now is not None else self.clock.ts())
        try:
            self.db.save_group_state(umo, icebreak_last_at=ts)
        except Exception:
            pass

    # ------------------------------------------------------------------ 读取
    def recent_lines(self, umo: str, limit: int = 8) -> list[str]:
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
            if len(kept) != len(recent):
                removed += len(recent) - len(kept)
                meta["recent"] = kept
                try:
                    self.db.save_group_state(umo, meta=meta)
                except Exception:
                    pass
        return removed
