"""心理层：心事（反刍）、自我模型（性格特质）、目标、决策；周期反思。"""

from __future__ import annotations

import logging
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import Relation
from ..core.provider import Provider
from ..core.provider import parse_json_object
from .persona import Persona

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

REFLECT_SYSTEM = """你是角色自我反思分析器。根据角色最近的经历与对话，总结角色当下的状态。
只输出 JSON：{"traits": [{"trait": "不超过12字的性格/状态描述", "confidence": 0.0-1.0}], "goals": ["不超过20字的目标"], "decisions": ["不超过20字的决定"]}
要求：traits 最多 3 条、goals 最多 2 条、decisions 最多 2 条；没有就给空数组；不要输出其他内容。
"""


class PsycheManager:
    """心理层：心事、自我认知、目标与决策。"""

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

    # ------------------------------------------------------------------ 心事（反刍）
    def rumination(self, role_id: str, user_id: str, rel: Relation | None = None, now: int | None = None) -> str:
        """由最近情绪日志与当前状态推导一条“心事”。"""
        if not self.config.get_bool("mind_runtime_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        logs = self.db.recent_mood_logs(role_id, user_id, limit=6)
        recent_neg = [l for l in logs if l.delta < 0]
        recent_pos = [l for l in logs if l.delta > 0]
        intensity = 0.0
        if rel is not None:
            intensity += abs(rel.mood) / 100.0 * 0.6
            intensity += max(0.0, (50.0 - rel.affinity) / 50.0) * 0.2
            if rel.aggression >= 60:
                intensity += 0.15
        if recent_neg:
            intensity += min(0.3, 0.1 * len(recent_neg))
        if recent_pos and rel is not None and rel.mood > 20:
            intensity += 0.1
        threshold = self.config.get_float("psyche_rumination_threshold", 0.55)
        if intensity < threshold:
            return ""
        if recent_neg and (rel is None or rel.mood <= 0):
            reason = recent_neg[0].reason or "最近的一些话"
            return f"你心里还惦记着刚才的事：{reason}，有点放不下。"
        if rel is not None and rel.mood > 20:
            return "你心里还回味着刚才的对话，心情很好。"
        if rel is not None and rel.affinity < 40:
            return "你在想，对方是不是不太在意你，心里有点没底。"
        return "你心里有些事，安静下来的时候会忍不住想。"

    # ------------------------------------------------------------------ 自我模型
    def traits(self, role_id: str, user_id: str = "") -> list[str]:
        if not self.config.get_bool("self_model_enabled", True):
            return []
        limit = max(1, self.config.get_int("self_inject_self_lines", 1))
        rows = self.db.list_traits(role_id, "", limit=limit)
        if user_id:
            rows += self.db.list_traits(role_id, user_id, limit=limit)
        out: list[str] = []
        for r in rows:
            if r.trait and r.trait not in out:
                out.append(r.trait)
        return out[:limit]

    def goals(self, role_id: str) -> list[str]:
        if not self.config.get_bool("self_model_enabled", True):
            return []
        limit = max(1, self.config.get_int("self_inject_goal_lines", 1))
        rows = self.db.list_goals(role_id, status="active", limit=limit)
        return [g.text for g in rows if g.text]

    def decisions(self, role_id: str, limit: int = 2) -> list[str]:
        if not self.config.get_bool("self_model_enabled", True):
            return []
        rows = self.db.list_decisions(role_id, limit=limit)
        return [d.text for d in rows if d.text]

    def describe(self, role_id: str, user_id: str = "", rel: Relation | None = None, now: int | None = None) -> str:
        if not self.config.get_bool("mind_runtime_enabled", True):
            return ""
        lines: list[str] = []
        max_lines = max(1, self.config.get_int("psyche_inject_max_lines", 2))
        mind = self.rumination(role_id, user_id, rel, now)
        if mind:
            lines.append(f"心事：{mind}")
        traits = self.traits(role_id, user_id)
        if traits:
            lines.append("你对自己的认识：" + "；".join(traits) + "。")
        goals = self.goals(role_id)
        if goals:
            lines.append("你最近想做的事：" + "；".join(goals) + "。")
        if len(lines) > max_lines:
            lines = lines[:max_lines]
        return "\n".join(lines)

    # ------------------------------------------------------------------ 反思
    def should_reflect(self, role_id: str, now: int | None = None) -> bool:
        if not self.config.get_bool("self_model_enabled", True):
            return False
        if self.provider is None:
            return False
        ts = int(now if now is not None else self.clock.ts())
        interval = max(60, self.config.get_int("self_reflect_interval_seconds", 1800))
        last = int(self.db.get_meta(f"last_reflect:{role_id}", 0) or 0)
        if ts - last < interval:
            return False
        day_key = self.clock.date_str(ts)
        count = int(self.db.get_meta(f"reflect_count:{role_id}:{day_key}", 0) or 0)
        if count >= max(1, self.config.get_int("self_reflect_daily_cap", 6)):
            return False
        return True

    async def reflect(self, role_id: str, umo: str = "", now: int | None = None) -> dict[str, Any]:
        """周期反思：从最近事件中提炼特质/目标/决策并入库。"""
        if not self.should_reflect(role_id, now):
            return {"ok": False, "reason": "skip"}
        ts = int(now if now is not None else self.clock.ts())
        events = self.db.recent_events(role_id, "", limit=20) if False else []
        # 事件按用户分散：取所有用户最近事件
        rows: list[Any] = []
        try:
            rows = self.db._query(
                "SELECT * FROM events WHERE role_id=? ORDER BY ts DESC, id DESC LIMIT 30", (role_id,)
            )
        except Exception:
            rows = []
        if not rows:
            self.db.set_meta(f"last_reflect:{role_id}", ts)
            return {"ok": False, "reason": "no_events"}
        lines = []
        for r in rows[:20]:
            kind = r["kind"]
            text = (r["text"] or "").strip().replace("\n", " ")[:120]
            if text:
                lines.append(f"[{kind}] {text}")
        prompt = "最近的事件：\n" + "\n".join(lines)
        res = await self.provider.chat(
            prompt,
            system_prompt=REFLECT_SYSTEM + "\n" + self.persona.system_prompt(),
            umo=umo,
            purpose="reflect",
            provider_name=self.config.get_str("life_llm_provider_id").strip(),
        )
        self.db.set_meta(f"last_reflect:{role_id}", ts)
        day_key = self.clock.date_str(ts)
        ckey = f"reflect_count:{role_id}:{day_key}"
        self.db.set_meta(ckey, int(self.db.get_meta(ckey, 0) or 0) + 1)
        if not res.ok:
            return {"ok": False, "reason": res.reason}
        data = parse_json_object(res.text)
        if not data:
            return {"ok": False, "reason": "parse_failed"}
        added = {"traits": 0, "goals": 0, "decisions": 0}
        for t in (data.get("traits") or [])[:3]:
            if isinstance(t, dict):
                trait = str(t.get("trait", "") or "").strip()[:24]
                conf = float(t.get("confidence", 0.5) or 0.5)
            else:
                trait = str(t or "").strip()[:24]
                conf = 0.5
            if trait:
                self.db.upsert_trait(role_id, "", trait, confidence=max(0.0, min(1.0, conf)), ts=ts)
                added["traits"] += 1
        max_goals = max(1, self.config.get_int("goals_max_active", 5))
        for g in (data.get("goals") or [])[:2]:
            text = str(g or "").strip()[:40]
            if text and self.db.count_goals(role_id, "active") < max_goals:
                self.db.add_goal(role_id, text)
                added["goals"] += 1
        for d in (data.get("decisions") or [])[:2]:
            text = str(d or "").strip()[:40]
            if text:
                self.db.add_decision(role_id, text)
                added["decisions"] += 1
        self.db.prune_decisions(role_id, max(1, self.config.get_int("decisions_max_items", 120)))
        return {"ok": True, "added": added}

    # ------------------------------------------------------------------ 目标操作
    def add_goal(self, role_id: str, text: str) -> int:
        max_goals = max(1, self.config.get_int("goals_max_active", 5))
        if self.db.count_goals(role_id, "active") >= max_goals:
            return 0
        return self.db.add_goal(role_id, text.strip()[:60])

    def complete_goal(self, role_id: str, goal_id: int) -> bool:
        goals = self.db.list_goals(role_id, status="active", limit=100)
        for g in goals:
            if g.id == goal_id:
                self.db.update_goal(goal_id, "done")
                return True
        return False

    def add_trait(self, role_id: str, trait: str, confidence: float = 0.6) -> None:
        self.db.upsert_trait(role_id, "", trait.strip()[:24], confidence=confidence)
