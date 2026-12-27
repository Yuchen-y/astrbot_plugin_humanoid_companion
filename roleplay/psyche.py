"""心理层：心事（反刍）、自我模型（性格特质）、目标、决策；周期反思。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
import hashlib
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import Relation
from ..core.provider import Provider
from ..core.provider import parse_json_object
from ..core.textutil import estimate_tokens, truncate_tokens
from .persona import Persona

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

# 日记表：roleplay 模块自建，避免改 core/db.py
JOURNAL_DDL = """CREATE TABLE IF NOT EXISTS psyche_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    text TEXT DEFAULT '',
    ts INTEGER DEFAULT 0
)"""

# prompt 块分段预算（P1-1）：每段 ≤200 token，合计 ≤600 token，不挤同一块
PROMPT_SECTION_TOKENS = 200
PROMPT_TOTAL_TOKENS = 600

# P1-1：她自己憋着想说的那句，用该标记界定（参考 humanoid/psyche.py 的 URGE_MARK）
URGE_MARK = "〔憋着想跟你说〕"


@dataclass
class Concern:
    """她心里悬着的一件在意的事（最小版：由调用方/测试写入，按天衰减）。"""

    key: str
    text: str
    ts: int = 0
    significance: float = 0.6
    resolved: bool = False


@dataclass
class ViewOfPeer:
    """她眼里的对方（最小版）：带证据的主观印象，不是用户事实。"""

    traits: list[str] = field(default_factory=list)
    evidence: dict[str, str] = field(default_factory=dict)
    updated_at: int = 0
    evidence_count: int = 0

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
    def _ensure_journal(self) -> None:
        try:
            self.db._exec(JOURNAL_DDL)
        except Exception as exc:
            logger.debug("创建日记表失败: %s", exc)

    # ------------------------------------------------------------------ 日记（P1-1）
    def journal_entries(self, role_id: str, limit: int = 3) -> list[dict[str, Any]]:
        """最近几篇日记（新→旧）。"""
        if not self.config.get_bool("mind_runtime_enabled", True):
            return []
        self._ensure_journal()
        try:
            rows = self.db._query(
                "SELECT * FROM psyche_journal WHERE role_id=? ORDER BY ts DESC, id DESC LIMIT ?",
                (role_id, max(1, int(limit))),
            )
        except Exception:
            return []
        return [
            {"id": int(r["id"]), "text": str(r["text"] or ""), "ts": int(r["ts"] or 0)}
            for r in rows
            if str(r["text"] or "").strip()
        ]

    def _journal_text(self, role_id: str, ts: int) -> str:
        """把当天已发生的事件/对话浓缩成一条日记文本。"""
        try:
            start, _end = self.clock.local_day_bounds(ts)
        except Exception:
            start = ts - 86400
        try:
            rows = self.db._query(
                "SELECT * FROM events WHERE role_id=? AND ts>=? AND ts<=? ORDER BY ts DESC, id DESC LIMIT 20",
                (role_id, int(start), int(ts)),
            )
        except Exception:
            rows = []
        snippets: list[str] = []
        for r in rows:
            text = str(r["text"] or "").strip().replace("\n", " ")
            if not text:
                continue
            text = text[:40]
            if text not in snippets:
                snippets.append(text)
            if len(snippets) >= 3:
                break
        if snippets:
            return "今天记下的几件事：" + "；".join(snippets) + "。"
        # 没有事件时退回当天日程
        try:
            acts: list[str] = []
            for s in self.db.schedule_slots(role_id, int(start), int(ts)):
                act = str(s.activity or "").strip()
                if act and "睡" not in act and act not in acts:
                    acts.append(act)
            if acts:
                return "今天大概是这样过的：" + "、".join(acts[:5]) + "。"
        except Exception:
            pass
        return ""

    def maybe_journal(
        self,
        role_id: str,
        umo: str = "",
        now: int | None = None,
        force: bool = False,
    ) -> str:
        """写一篇当天日记：受 psyche_min_interval_seconds 与 psyche_daily_cap 限制。"""
        if not self.config.get_bool("mind_runtime_enabled", True):
            return ""
        ts = int(now if now is not None else self.clock.ts())
        min_interval = max(1, self.config.get_int("psyche_min_interval_seconds", 180))
        last = int(self.db.get_meta(f"last_journal:{role_id}", 0) or 0)
        if not force and last and 0 <= ts - last < min_interval:
            return ""
        day_key = self.clock.date_str(ts)
        ckey = f"journal_count:{role_id}:{day_key}"
        cap = max(1, self.config.get_int("psyche_daily_cap", 40))
        try:
            count = int(self.db.get_meta(ckey, 0) or 0)
        except (TypeError, ValueError):
            count = 0
        if not force and count >= cap:
            return ""
        text = self._journal_text(role_id, ts)
        if not text:
            return ""
        self._ensure_journal()
        try:
            self.db._exec(
                "INSERT INTO psyche_journal(role_id, text, ts) VALUES(?,?,?)",
                (role_id, text, ts),
            )
        except Exception as exc:
            logger.debug("写日记失败: %s", exc)
            return ""
        self.db.set_meta(f"last_journal:{role_id}", ts)
        self.db.set_meta(ckey, count + 1)
        return text

    # ------------------------------------------------------------------ 自我模型
    def stable_traits(self, role_id: str) -> list[str]:
        """已晋升的稳定特质：证据数 ≥ self_promote_min_evidence 且持续 ≥ self_promote_min_days。"""
        if not self.config.get_bool("self_model_enabled", True):
            return []
        min_ev = max(1, self.config.get_int("self_promote_min_evidence", 3))
        min_days = float(self.config.get_float("self_promote_min_days", 3.0) or 0.0)
        try:
            rows = self.db.list_traits(role_id, "", limit=50)
        except Exception:
            return []
        out: list[str] = []
        for r in rows:
            trait = str(r.trait or "").strip()
            if not trait or trait in out:
                continue
            try:
                ev = int(r.evidence_count or 0)
                span = int(r.last_seen or 0) - int(r.first_seen or 0)
            except (TypeError, ValueError):
                continue
            if ev >= min_ev and span >= int(min_days * 86400):
                out.append(trait)
            if len(out) >= 5:
                break
        return out

    def stable_traits_text(self, role_id: str) -> str:
        """进入 stable system prompt 的稳定特质；无则返回 ""。"""
        traits = self.stable_traits(role_id)
        if not traits:
            return ""
        return "你稳定下来的特质：" + "；".join(traits) + "。"

    def traits(self, role_id: str, user_id: str = "", limit: int | None = None) -> list[str]:
        if not self.config.get_bool("self_model_enabled", True):
            return []
        lim = max(1, int(limit) if limit else self.config.get_int("self_inject_self_lines", 1))
        rows = self.db.list_traits(role_id, "", limit=lim)
        if user_id:
            rows += self.db.list_traits(role_id, user_id, limit=lim)
        out: list[str] = []
        for r in rows:
            if r.trait and r.trait not in out:
                out.append(r.trait)
        return out[:lim]

    # ------------------------------------------------------------------ 在意的事 / 想说的话（P1-1 最小版）
    def _concerns_key(self, role_id: str, user_id: str) -> str:
        return f"psyche_concerns:{role_id}:{user_id}"

    def _peer_key(self, role_id: str, user_id: str) -> str:
        return f"peer_view:{role_id}:{user_id}"

    def _load_concerns(self, role_id: str, user_id: str) -> list[Concern]:
        raw = self.db.get_meta(self._concerns_key(role_id, user_id), [])
        out: list[Concern] = []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                try:
                    out.append(
                        Concern(
                            key=str(item.get("key") or ""),
                            text=str(item.get("text") or ""),
                            ts=int(item.get("ts") or 0),
                            significance=float(item.get("significance", 0.6) or 0.0),
                            resolved=bool(item.get("resolved", False)),
                        )
                    )
                except (TypeError, ValueError):
                    continue
        return out

    def _save_concerns(self, role_id: str, user_id: str, items: list[Concern]) -> None:
        self.db.set_meta(
            self._concerns_key(role_id, user_id),
            [
                {
                    "key": c.key,
                    "text": c.text,
                    "ts": c.ts,
                    "significance": round(float(c.significance), 4),
                    "resolved": bool(c.resolved),
                }
                for c in items
            ],
        )

    def add_concern(
        self,
        role_id: str,
        user_id: str,
        text: str,
        key: str = "",
        significance: float = 0.7,
        now: int | None = None,
    ) -> Concern:
        """记下一件她悬着的事；同 key 覆盖，最多留 10 条。"""
        ts = int(now if now is not None else self.clock.ts())
        text = str(text or "").strip()
        key = str(key or "").strip() or hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        items = [c for c in self._load_concerns(role_id, user_id) if c.key != key]
        item = Concern(key=key, text=text, ts=ts, significance=float(significance))
        items.append(item)
        items = items[-10:]
        self._save_concerns(role_id, user_id, items)
        return item

    def resolve_concern(self, role_id: str, user_id: str, key: str) -> bool:
        items = self._load_concerns(role_id, user_id)
        hit = False
        for c in items:
            if c.key == key:
                c.resolved = True
                hit = True
        if hit:
            self._save_concerns(role_id, user_id, items)
        return hit

    def concerns(
        self,
        role_id: str,
        user_id: str = "",
        now: int | None = None,
        unresolved_only: bool = True,
    ) -> list[Concern]:
        """按当前强度从高到低返回悬着的事（强度按 0.88/天 衰减，低于 0.55 的忽略）。"""
        ts = int(now if now is not None else self.clock.ts())
        out: list[Concern] = []
        for c in self._load_concerns(role_id, user_id):
            if c.resolved and unresolved_only:
                continue
            days = max(0.0, (ts - c.ts) / 86400.0)
            sig = c.significance * (0.88 ** days)
            if sig < 0.55:
                continue
            c.significance = sig
            out.append(c)
        out.sort(key=lambda c: c.significance, reverse=True)
        return out

    def urge_to_speak(
        self,
        role_id: str,
        user_id: str = "",
        rel: Relation | None = None,
        now: int | None = None,
    ) -> str:
        """憋着想说的那句：取最强且强度 ≥ 0.65 的悬着的事；没有就返回 ""。"""
        if not self.config.get_bool("mind_runtime_enabled", True):
            return ""
        try:
            items = self.concerns(role_id, user_id, now, unresolved_only=True)
        except Exception:
            return ""
        for c in items:
            if c.significance >= 0.65 and c.text:
                return c.text
        return ""

    # ------------------------------------------------------------------ 她眼里的对方（P1-1 最小版）
    def note_peer_trait(
        self,
        role_id: str,
        user_id: str,
        trait: str,
        evidence: str = "",
        now: int | None = None,
    ) -> bool:
        """记录一条带原文依据的对对方的印象；没有依据不记（不把猜测当事实）。"""
        trait = str(trait or "").strip()
        evidence = str(evidence or "").strip()
        if not trait or not evidence:
            return False
        ts = int(now if now is not None else self.clock.ts())
        raw = self.db.get_meta(self._peer_key(role_id, user_id), {})
        traits: list[str] = []
        evidence_map: dict[str, str] = {}
        count = 0
        if isinstance(raw, dict):
            traits = [str(t) for t in (raw.get("traits") or []) if str(t).strip()]
            evidence_map = {
                str(k): str(v) for k, v in (raw.get("evidence") or {}).items()
            }
            try:
                count = int(raw.get("evidence_count") or 0)
            except (TypeError, ValueError):
                count = 0
        if trait not in traits:
            traits.append(trait)
        evidence_map[trait] = evidence[:120]
        count += 1
        self.db.set_meta(
            self._peer_key(role_id, user_id),
            {
                "traits": traits[-5:],
                "evidence": evidence_map,
                "updated_at": ts,
                "evidence_count": count,
            },
        )
        return True

    def view_of_peer(self, role_id: str, user_id: str = "") -> ViewOfPeer:
        raw = self.db.get_meta(self._peer_key(role_id, user_id), {})
        if not isinstance(raw, dict):
            return ViewOfPeer()
        traits = [str(t) for t in (raw.get("traits") or []) if str(t).strip()]
        evidence = {
            str(k): str(v) for k, v in (raw.get("evidence") or {}).items() if str(v).strip()
        }
        # 只保留有原文依据的印象
        traits = [t for t in traits if t in evidence][:5]
        try:
            updated = int(raw.get("updated_at") or 0)
            count = int(raw.get("evidence_count") or 0)
        except (TypeError, ValueError):
            updated, count = 0, 0
        return ViewOfPeer(traits=traits, evidence=evidence, updated_at=updated, evidence_count=count)

    def view_line(self, role_id: str, user_id: str = "") -> str:
        """她眼里的对方（注入文本）；无依据印象返回 ""。"""
        view = self.view_of_peer(role_id, user_id)
        if not view.traits:
            return ""
        return "你眼里的对方：" + "；".join(view.traits) + "（只是你从聊天里得到的印象，别当成事实）。"

    def goals(self, role_id: str, limit: int | None = None) -> list[str]:
        if not self.config.get_bool("self_model_enabled", True):
            return []
        lim = max(1, int(limit) if limit else self.config.get_int("self_inject_goal_lines", 1))
        rows = self.db.list_goals(role_id, status="active", limit=lim)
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

    def prompt_blocks(
        self,
        role_id: str,
        user_id: str = "",
        rel: Relation | None = None,
        now: int | None = None,
    ) -> list[dict[str, Any]]:
        """P1-1：拆成独立块（我眼里的自己/我正在推进的事/我最近经历的）。

        每段 ≤ PROMPT_SECTION_TOKENS，合计 ≤ PROMPT_TOTAL_TOKENS；超合计时按
        优先级丢弃低优先级段（不挤占别的块）。
        """
        if not self.config.get_bool("mind_runtime_enabled", True):
            return []
        if not self.config.get_bool("prompt_blocks_enabled", True):
            return []
        sections: list[dict[str, Any]] = []
        # P1：只有被验证晋升的稳定特质进注入（未核实的假设不进）
        stable = self.stable_traits(role_id)
        if stable:
            sections.append(
                {
                    "name": "prompt_self",
                    "header": "我眼里的自己",
                    "text": "你稳定下来的特质：" + "；".join(stable) + "。",
                    "priority": 3,
                }
            )
        goals = self.goals(role_id, limit=max(2, self.config.get_int("self_inject_goal_lines", 1)))
        if goals:
            sections.append(
                {
                    "name": "prompt_goals",
                    "header": "我正在推进的事",
                    "text": "你正在推进的事：" + "；".join(goals) + "。",
                    "priority": 4,
                }
            )
        entries = self.journal_entries(role_id, limit=2)
        if entries:
            journal = "；".join(e["text"] for e in entries)
            sections.append(
                {
                    "name": "prompt_journal",
                    "header": "我最近经历的",
                    "text": "你最近经历的：" + journal,
                    "priority": 5,
                }
            )
        peer_line = self.view_line(role_id, user_id)
        if peer_line:
            sections.append(
                {
                    "name": "prompt_peer",
                    "header": "我眼里的对方",
                    "text": peer_line,
                    "priority": 6,
                }
            )
        out: list[dict[str, Any]] = []
        used = 0
        for sec in sections:
            text = truncate_tokens(str(sec["text"]), PROMPT_SECTION_TOKENS)
            if not text.strip():
                continue
            tokens = estimate_tokens(text)
            if used + tokens > PROMPT_TOTAL_TOKENS:
                allowed = PROMPT_TOTAL_TOKENS - used
                if allowed < 30:
                    continue  # 整条丢
                text = truncate_tokens(text, allowed)
                tokens = estimate_tokens(text)
            used += tokens
            out.append(
                {
                    "name": sec["name"],
                    "header": sec["header"],
                    "text": text,
                    "priority": int(sec["priority"]),
                    "tokens": tokens,
                }
            )
        return out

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
        # P1-1：反思时顺手记一篇当天日记（受间隔/每日上限约束）
        journal = ""
        try:
            journal = self.maybe_journal(role_id, umo=umo, now=ts)
        except Exception as exc:
            logger.debug("写日记失败: %s", exc)
        lines = []
        for r in rows[:20]:
            kind = r["kind"]
            text = (r["text"] or "").strip().replace("\n", " ")[:120]
            if text:
                lines.append(f"[{kind}] {text}")
        prompt = "最近的事件：\n" + "\n".join(lines)
        res = await self.provider.chat(
            prompt,
            system_prompt=REFLECT_SYSTEM + "\n" + self.persona.system_prompt(role_id),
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
        added = {"traits": 0, "goals": 0, "decisions": 0, "journal": 1 if journal else 0}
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
