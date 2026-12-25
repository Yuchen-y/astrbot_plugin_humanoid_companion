"""数据模型（dataclass）。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any


def _json_loads(text: Any, default: Any) -> Any:
    if text is None or text == "":
        return default
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except Exception:
        return default


@dataclass
class Role:
    id: str = "default"
    name: str = ""
    persona_json: str = "{}"
    version: int = 1
    created_at: int = 0
    updated_at: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "Role":
        return cls(
            id=row["id"],
            name=row["name"] or "",
            persona_json=row["persona_json"] or "{}",
            version=int(row["version"] or 1),
            created_at=int(row["created_at"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )

    def persona(self) -> dict[str, Any]:
        return _json_loads(self.persona_json, {})


@dataclass
class Relation:
    role_id: str = "default"
    user_id: str = ""
    affinity: float = 65.0
    trust: float = 30.0
    intimacy: float = 0.0
    libido: float = 34.0
    aggression: float = 28.0
    mood: float = 0.0
    energy: float = 80.0
    social_energy: float = 100.0
    lewdness: float = 20.0
    depravity: float = 0.0
    relation_stage: str = "亲近"
    last_talk_at: int = 0
    last_proactive_at: int = 0
    no_reply_streak: int = 0
    cooling_until: int = 0
    updated_at: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "Relation":
        return cls(
            role_id=row["role_id"],
            user_id=row["user_id"],
            affinity=float(row["affinity"] or 0),
            trust=float(row["trust"] or 0),
            intimacy=float(row["intimacy"] or 0),
            libido=float(row["libido"] or 0),
            aggression=float(row["aggression"] or 0),
            mood=float(row["mood"] or 0),
            energy=float(row["energy"] or 0),
            social_energy=float(row["social_energy"] or 0),
            lewdness=float(row["lewdness"] or 0),
            depravity=float(row["depravity"] or 0),
            relation_stage=row["relation_stage"] or "陌生",
            last_talk_at=int(row["last_talk_at"] or 0),
            last_proactive_at=int(row["last_proactive_at"] or 0),
            no_reply_streak=int(row["no_reply_streak"] or 0),
            cooling_until=int(row["cooling_until"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScheduleSlot:
    id: int = 0
    role_id: str = "default"
    start_ts: int = 0
    end_ts: int = 0
    activity: str = ""
    place: str = ""
    status: str = "planned"
    meta_json: str = "{}"

    @classmethod
    def from_row(cls, row: Any) -> "ScheduleSlot":
        return cls(
            id=int(row["id"]),
            role_id=row["role_id"],
            start_ts=int(row["start_ts"] or 0),
            end_ts=int(row["end_ts"] or 0),
            activity=row["activity"] or "",
            place=row["place"] or "",
            status=row["status"] or "planned",
            meta_json=row["meta_json"] or "{}",
        )

    def meta(self) -> dict[str, Any]:
        return _json_loads(self.meta_json, {})


@dataclass
class ProcessEntry:
    id: int = 0
    role_id: str = "default"
    activity: str = ""
    started_at: int = 0
    ended_at: int = 0
    meta_json: str = "{}"

    @classmethod
    def from_row(cls, row: Any) -> "ProcessEntry":
        return cls(
            id=int(row["id"]),
            role_id=row["role_id"],
            activity=row["activity"] or "",
            started_at=int(row["started_at"] or 0),
            ended_at=int(row["ended_at"] or 0),
            meta_json=row["meta_json"] or "{}",
        )


@dataclass
class SelfTrait:
    role_id: str = "default"
    user_id: str = ""
    trait: str = ""
    confidence: float = 0.5
    evidence_count: int = 1
    first_seen: int = 0
    last_seen: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "SelfTrait":
        return cls(
            role_id=row["role_id"],
            user_id=row["user_id"],
            trait=row["trait"] or "",
            confidence=float(row["confidence"] or 0),
            evidence_count=int(row["evidence_count"] or 0),
            first_seen=int(row["first_seen"] or 0),
            last_seen=int(row["last_seen"] or 0),
        )


@dataclass
class Goal:
    id: int = 0
    role_id: str = "default"
    text: str = ""
    status: str = "active"
    created_at: int = 0
    updated_at: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "Goal":
        return cls(
            id=int(row["id"]),
            role_id=row["role_id"],
            text=row["text"] or "",
            status=row["status"] or "active",
            created_at=int(row["created_at"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )


@dataclass
class Decision:
    id: int = 0
    role_id: str = "default"
    text: str = ""
    status: str = "open"
    created_at: int = 0
    updated_at: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "Decision":
        return cls(
            id=int(row["id"]),
            role_id=row["role_id"],
            text=row["text"] or "",
            status=row["status"] or "open",
            created_at=int(row["created_at"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )


@dataclass
class MoodLog:
    id: int = 0
    role_id: str = "default"
    user_id: str = ""
    delta: float = 0.0
    reason: str = ""
    ts: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "MoodLog":
        return cls(
            id=int(row["id"]),
            role_id=row["role_id"],
            user_id=row["user_id"] or "",
            delta=float(row["delta"] or 0),
            reason=row["reason"] or "",
            ts=int(row["ts"] or 0),
        )


@dataclass
class JargonTerm:
    id: int = 0
    role_id: str = "default"
    scope: str = ""
    term: str = ""
    meaning: str = ""
    count: int = 0
    updated_at: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "JargonTerm":
        return cls(
            id=int(row["id"]),
            role_id=row["role_id"],
            scope=row["scope"] or "",
            term=row["term"] or "",
            meaning=row["meaning"] or "",
            count=int(row["count"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )


@dataclass
class InjectionRecord:
    id: int = 0
    umo: str = ""
    ts: int = 0
    blocks_json: str = "[]"
    tokens: int = 0
    mode: str = ""

    @classmethod
    def from_row(cls, row: Any) -> "InjectionRecord":
        return cls(
            id=int(row["id"]),
            umo=row["umo"] or "",
            ts=int(row["ts"] or 0),
            blocks_json=row["blocks_json"] or "[]",
            tokens=int(row["tokens"] or 0),
            mode=row["mode"] or "",
        )


@dataclass
class Turn:
    """一次对话回合的聚合结果，供 updater 返回与调试使用。"""

    umo: str = ""
    role_id: str = "default"
    user_id: str = ""
    user_text: str = ""
    bot_text: str = ""
    is_group: bool = False
    deltas: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    ts: int = 0
