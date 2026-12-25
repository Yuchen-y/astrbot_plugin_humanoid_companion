"""记忆存储层：封装 memories / events / summaries / assertions / 人物卡 / 画像 / 未完成话题等表。

只做数据访问与基础去重合并；受众判定见 `memory/audience.py`，检索见 `memory/retrieval.py`。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..core.textutil import fingerprint, normalize, similarity, truncate
from .audience import (
    SENSITIVITY_RANK,
    cfg_flag,
    cfg_int,
    cfg_str,
    derive_audience,
    parse_umo,
    stricter_sensitivity,
)

# ------------------------------------------------------------------ 常量
DURABILITY_HALF_LIFE_DAYS: dict[str, float] = {
    "ephemeral": 1.0,
    "short": 14.0,
    "normal": 120.0,
    "durable": 730.0,
    "pinned": float("inf"),
}
DURABILITIES = tuple(DURABILITY_HALF_LIFE_DAYS)
DIMENSIONS = (
    "preference",
    "experience",
    "relation",
    "plan",
    "trait",
    "boundary",
    "promise",
    "other",
)
EPISTEMICS = (
    "direct_fact",
    "joke_or_sarcasm",
    "roleplay",
    "hypothetical",
    "third_party_report",
    "fleeting_mood",
)
OPEN_LOOP_STATUSES = ("open", "done", "expired")
MEMORY_STATUSES = ("active", "pending_review", "superseded", "archived", "deleted", "quarantined")
SOURCE_RETENTION_DAYS = 7

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_LATIN_RE = re.compile(r"[0-9A-Za-z_]+")


# ------------------------------------------------------------------ 分词
def bigram_tokens(text: str) -> list[str]:
    """把文本转成「CJK 二元组 + 英文/数字词」，用于 FTS5 与关键词重叠。"""
    s = str(text or "")
    out: list[str] = []
    for run in _CJK_RE.findall(s):
        if len(run) == 1:
            out.append(run)
        else:
            for i in range(len(run) - 1):
                out.append(run[i : i + 2])
    for word in _LATIN_RE.findall(s):
        w = word.lower()
        if len(w) >= 2:
            out.append(w)
    # 去重保序
    seen: set[str] = set()
    res: list[str] = []
    for t in out:
        if t not in seen:
            seen.add(t)
            res.append(t)
    return res


def bigram_text(text: str) -> str:
    return " ".join(bigram_tokens(text))


def content_tokens(text: str) -> set[str]:
    return set(bigram_tokens(text))


def freshness(occurred_at: int, now: int, durability: str = "normal") -> float:
    """新鲜度：0.22 + 0.78 * 0.5^(age_days / half_life)。"""
    half = DURABILITY_HALF_LIFE_DAYS.get(str(durability or "normal"), 120.0)
    if half == float("inf"):
        return 1.0
    age_days = max(0.0, (float(now) - float(occurred_at or 0)) / 86400.0)
    return 0.22 + 0.78 * (0.5 ** (age_days / half))


def _loads(text: Any, default: Any) -> Any:
    if text is None or text == "":
        return default
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except Exception:
        return default


def _dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return "{}"


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


# ------------------------------------------------------------------ 模型
@dataclass
class Memory:
    id: int = 0
    role_id: str = "default"
    user_id: str = ""
    subject_user_id: str = ""
    scope: str = ""
    kind: str = "fact"
    content: str = ""
    summary: str = ""
    importance: float = 0.3
    confidence: float = 0.5
    durability: str = "normal"
    salience: float = 0.3
    source: str = ""
    evidence: str = ""
    evidence_event_ids: list[int] = field(default_factory=list)
    occurred_at: int = 0
    created_at: int = 0
    last_recalled_at: int = 0
    recall_count: int = 0
    reinforcement: float = 0.0
    status: str = "active"
    fingerprint: str = ""
    supersedes_id: int = 0
    meta: dict[str, Any] = field(default_factory=dict)
    origin_umo: str = ""
    origin_channel: str = ""
    origin_peer_id: str = ""
    origin_platform: str = ""
    audience: str = "group"
    sensitivity: str = "normal"
    cross_scene_safe: bool = False
    canonical_key: str = ""
    merged_count: int = 0
    last_seen_at: int = 0
    archived_at: int = 0
    valid_from: int = 0
    valid_to: int = 0
    sessions: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_row(cls, row: Any) -> "Memory":
        if row is None:
            return cls()
        d = dict(row) if not isinstance(row, dict) else row
        meta = _loads(d.get("meta_json"), {})
        if not isinstance(meta, dict):
            meta = {}
        subject = str(d.get("subject_user_id") or d.get("user_id") or "")
        return cls(
            id=_i(d.get("id")),
            role_id=str(d.get("role_id") or "default"),
            user_id=str(d.get("user_id") or ""),
            subject_user_id=subject,
            scope=str(d.get("scope") or ""),
            kind=str(d.get("kind") or "fact"),
            content=str(d.get("content") or ""),
            summary=str(d.get("summary") or ""),
            importance=_f(d.get("importance"), 0.3),
            confidence=_f(d.get("confidence"), 0.5),
            durability=str(d.get("durability") or "normal"),
            salience=_f(d.get("salience"), 0.3),
            source=str(d.get("source") or ""),
            evidence=str(d.get("evidence") or ""),
            evidence_event_ids=[_i(x) for x in _loads(d.get("evidence_event_ids"), [])],
            occurred_at=_i(d.get("occurred_at")),
            created_at=_i(d.get("created_at")),
            last_recalled_at=_i(d.get("last_recalled_at")),
            recall_count=_i(d.get("recall_count")),
            reinforcement=_f(d.get("reinforcement")),
            status=str(d.get("status") or "active"),
            fingerprint=str(d.get("fingerprint") or ""),
            supersedes_id=_i(d.get("supersedes_id")),
            meta=meta,
            origin_umo=str(d.get("origin_umo") or d.get("scope") or ""),
            origin_channel=str(d.get("origin_channel") or ""),
            origin_peer_id=str(d.get("origin_peer_id") or ""),
            origin_platform=str(d.get("origin_platform") or ""),
            audience=str(d.get("audience") or "group"),
            sensitivity=str(d.get("sensitivity") or "normal"),
            cross_scene_safe=bool(d.get("cross_scene_safe")),
            canonical_key=str(d.get("canonical_key") or ""),
            merged_count=_i(d.get("merged_count")),
            last_seen_at=_i(d.get("last_seen_at")),
            archived_at=_i(d.get("archived_at")),
            valid_from=_i(d.get("valid_from")),
            valid_to=_i(d.get("valid_to")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role_id": self.role_id,
            "subject_user_id": self.subject_user_id,
            "audience": self.audience,
            "sensitivity": self.sensitivity,
            "kind": self.kind,
            "content": self.content,
            "summary": self.summary,
            "importance": self.importance,
            "confidence": self.confidence,
            "durability": self.durability,
            "salience": self.salience,
            "status": self.status,
            "cross_scene_safe": self.cross_scene_safe,
            "origin_umo": self.origin_umo,
            "origin_channel": self.origin_channel,
            "origin_peer_id": self.origin_peer_id,
            "origin_platform": self.origin_platform,
            "canonical_key": self.canonical_key,
            "merged_count": self.merged_count,
            "evidence": self.evidence,
            "evidence_event_ids": list(self.evidence_event_ids),
            "occurred_at": self.occurred_at,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
            "last_recalled_at": self.last_recalled_at,
            "recall_count": self.recall_count,
            "reinforcement": self.reinforcement,
            "meta": self.meta,
            "sessions": list(self.sessions),
        }


@dataclass
class Assertion:
    id: int = 0
    role_id: str = "default"
    user_id: str = ""
    statement: str = ""
    confidence: float = 0.5
    evidence: str = ""
    status: str = "active"
    updated_at: int = 0
    kind: str = "fact"
    sensitivity: str = "normal"
    last_seen_at: int = 0
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: Any) -> "Assertion":
        d = dict(row) if not isinstance(row, dict) else row
        return cls(
            id=_i(d.get("id")),
            role_id=str(d.get("role_id") or "default"),
            user_id=str(d.get("user_id") or ""),
            statement=str(d.get("statement") or ""),
            confidence=_f(d.get("confidence"), 0.5),
            evidence=str(d.get("evidence") or ""),
            status=str(d.get("status") or "active"),
            updated_at=_i(d.get("updated_at")),
            kind=str(d.get("kind") or "fact"),
            sensitivity=str(d.get("sensitivity") or "normal"),
            last_seen_at=_i(d.get("last_seen_at")),
            meta=_loads(d.get("meta_json"), {}) or {},
        )


@dataclass
class OpenLoop:
    id: int = 0
    role_id: str = "default"
    user_id: str = ""
    topic: str = ""
    kind: str = "topic"
    due_at: int = 0
    status: str = "open"
    source_event_id: int = 0
    created_at: int = 0
    resolved_at: int = 0
    audience: str = "group"
    subject_user_id: str = ""
    sensitivity: str = "normal"
    cross_scene_safe: bool = False
    origin_umo: str = ""
    origin_channel: str = ""
    origin_peer_id: str = ""

    @classmethod
    def from_row(cls, row: Any) -> "OpenLoop":
        d = dict(row) if not isinstance(row, dict) else row
        return cls(
            id=_i(d.get("id")),
            role_id=str(d.get("role_id") or "default"),
            user_id=str(d.get("user_id") or ""),
            topic=str(d.get("topic") or ""),
            kind=str(d.get("kind") or "topic"),
            due_at=_i(d.get("due_at")),
            status=str(d.get("status") or "open"),
            source_event_id=_i(d.get("source_event_id")),
            created_at=_i(d.get("created_at")),
            resolved_at=_i(d.get("resolved_at")),
            audience=str(d.get("audience") or "group"),
            subject_user_id=str(d.get("subject_user_id") or d.get("user_id") or ""),
            sensitivity=str(d.get("sensitivity") or "normal"),
            cross_scene_safe=bool(d.get("cross_scene_safe")),
            origin_umo=str(d.get("origin_umo") or ""),
            origin_channel=str(d.get("origin_channel") or ""),
            origin_peer_id=str(d.get("origin_peer_id") or ""),
        )


@dataclass
class PersonCard:
    role_id: str = "default"
    user_id: str = ""
    imprint: str = ""
    traits: list[str] = field(default_factory=list)
    weight: float = 1.0
    updated_at: int = 0
    sensitivity: str = "normal"
    meta: dict[str, Any] = field(default_factory=dict)
    created_at: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "PersonCard":
        d = dict(row) if not isinstance(row, dict) else row
        traits = _loads(d.get("traits_json"), [])
        if not isinstance(traits, list):
            traits = []
        return cls(
            role_id=str(d.get("role_id") or "default"),
            user_id=str(d.get("user_id") or ""),
            imprint=str(d.get("imprint") or ""),
            traits=[str(t) for t in traits],
            weight=_f(d.get("weight"), 1.0),
            updated_at=_i(d.get("updated_at")),
            sensitivity=str(d.get("sensitivity") or "normal"),
            meta=_loads(d.get("meta_json"), {}) or {},
            created_at=_i(d.get("created_at")),
        )


@dataclass
class Portrait:
    role_id: str = "default"
    user_id: str = ""
    summary: str = ""
    confidence: float = 0.0
    evidence_count: int = 0
    updated_at: int = 0
    sensitivity: str = "normal"
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: Any) -> "Portrait":
        d = dict(row) if not isinstance(row, dict) else row
        return cls(
            role_id=str(d.get("role_id") or "default"),
            user_id=str(d.get("user_id") or ""),
            summary=str(d.get("summary") or ""),
            confidence=_f(d.get("confidence")),
            evidence_count=_i(d.get("evidence_count")),
            updated_at=_i(d.get("updated_at")),
            sensitivity=str(d.get("sensitivity") or "normal"),
            meta=_loads(d.get("meta_json"), {}) or {},
        )


# ------------------------------------------------------------------ Store
class MemoryStore:
    """记忆数据访问层（单例挂在 MemoryService 上）。"""

    def __init__(self, db: Any, config: Any = None, clock: Any = None) -> None:
        self.db = db
        self.config = config
        self.clock = clock

    # ------------------------------------------------------------------ 基础
    def now(self) -> int:
        if self.clock is not None:
            try:
                return int(self.clock.ts())
            except Exception:
                pass
        return int(time.time())

    def _cfg_flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _cfg_int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _cfg_str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    # ------------------------------------------------------------------ 事件
    def insert_event(
        self,
        role_id: str,
        umo: str,
        *,
        sender_id: str,
        text: str,
        is_bot: bool = False,
        channel: str = "",
        peer_id: str = "",
        msg_id: str = "",
        sender_name: str = "",
        ts: int | None = None,
        kind: str = "",
        meta: dict[str, Any] | None = None,
        imported: bool = False,
    ) -> int:
        ch = channel or ("group" if "Group" in str(umo) else "private")
        _p, _mt, sid = parse_umo(umo)
        peer = peer_id or (sid if ch == "group" else sid)
        t = int(ts if ts is not None else self.now())
        cur = self.db._exec(
            """INSERT INTO events(role_id, user_id, scope, kind, text, ts, meta_json,
                   channel, peer_id, msg_id, sender_name, is_bot, imported)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                role_id,
                str(sender_id or ""),
                str(umo or ""),
                kind or ("bot_message" if is_bot else "user_message"),
                str(text or ""),
                t,
                _dumps(meta or {}),
                ch,
                peer,
                str(msg_id or ""),
                str(sender_name or ""),
                1 if is_bot else 0,
                1 if imported else 0,
            ),
        )
        return int(cur.lastrowid or 0)

    def event_exists(self, role_id: str, umo: str, msg_id: str) -> bool:
        if not msg_id:
            return False
        row = self.db._one(
            "SELECT id FROM events WHERE role_id=? AND scope=? AND msg_id=? LIMIT 1",
            (role_id, str(umo), str(msg_id)),
        )
        return row is not None

    def get_event(self, event_id: int) -> sqlite3.Row | None:
        return self.db._one("SELECT * FROM events WHERE id=?", (int(event_id),))

    def recent_events(
        self,
        role_id: str,
        umo: str,
        *,
        limit: int = 30,
        since_ts: int = 0,
        unsummarized: bool = False,
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM events WHERE role_id=? AND scope=? AND ts>=?"
        params: list[Any] = [role_id, str(umo), int(since_ts)]
        if unsummarized:
            sql += " AND summarized_at=0"
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(int(limit))
        rows = self.db._query(sql, params)
        return list(reversed(rows))

    def recent_events_all(
        self,
        role_id: str,
        *,
        since_ts: int = 0,
        limit: int = 60,
        exclude_umo: str = "",
        only_unsummarized: bool = False,
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM events WHERE role_id=? AND ts>=?"
        params: list[Any] = [role_id, int(since_ts)]
        if exclude_umo:
            sql += " AND scope<>?"
            params.append(str(exclude_umo))
        if only_unsummarized:
            sql += " AND summarized_at=0"
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(int(limit))
        return self.db._query(sql, params)

    def count_unsummarized(self, role_id: str, umo: str) -> int:
        row = self.db._one(
            "SELECT COUNT(*) AS c FROM events WHERE role_id=? AND scope=? AND summarized_at=0",
            (role_id, str(umo)),
        )
        return int(row["c"]) if row else 0

    def mark_events_summarized(self, event_ids: Iterable[int], summary_id: int, ts: int | None = None) -> None:
        ids = [int(x) for x in event_ids]
        if not ids:
            return
        t = int(ts if ts is not None else self.now())
        marks = ",".join("?" for _ in ids)
        self.db._exec(
            f"UPDATE events SET summarized_at=?, summary_id=? WHERE id IN ({marks})",
            [t, int(summary_id), *ids],
        )

    def last_summary(self, role_id: str, umo: str) -> sqlite3.Row | None:
        return self.db._one(
            "SELECT * FROM summaries WHERE role_id=? AND umo=? ORDER BY id DESC LIMIT 1",
            (role_id, str(umo)),
        )

    def insert_summary(
        self,
        role_id: str,
        umo: str,
        *,
        from_ts: int = 0,
        to_ts: int = 0,
        text: str = "",
        assertions: list[dict[str, Any]] | None = None,
        tokens: int = 0,
        model: str = "",
        channel: str = "",
        peer_id: str = "",
        event_count: int = 0,
        self_experience: str = "",
        user_id: str = "",
    ) -> int:
        cur = self.db._exec(
            """INSERT INTO summaries(role_id, user_id, from_ts, to_ts, text, assertions_json, tokens, model,
                   created_at, umo, channel, peer_id, event_count, self_experience)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                role_id,
                str(user_id or ""),
                int(from_ts),
                int(to_ts),
                str(text or ""),
                _dumps(assertions or []),
                int(tokens),
                str(model or ""),
                self.now(),
                str(umo or ""),
                str(channel or ""),
                str(peer_id or ""),
                int(event_count),
                str(self_experience or ""),
            ),
        )
        return int(cur.lastrowid or 0)

    def recent_summaries(self, role_id: str, *, limit: int = 10, umo: str = "") -> list[sqlite3.Row]:
        if umo:
            return self.db._query(
                "SELECT * FROM summaries WHERE role_id=? AND umo=? ORDER BY id DESC LIMIT ?",
                (role_id, str(umo), int(limit)),
            )
        return self.db._query(
            "SELECT * FROM summaries WHERE role_id=? ORDER BY id DESC LIMIT ?",
            (role_id, int(limit)),
        )

    # ------------------------------------------------------------------ 合并键
    def merge_boundary(self, origin_channel: str, origin_peer_id: str) -> tuple[bool, bool]:
        return (
            self._cfg_flag("memory_cross_group_enabled", True),
            self._cfg_flag("memory_cross_private_group_enabled", True),
        )

    def _same_boundary(
        self,
        mem: Memory,
        *,
        origin_channel: str,
        origin_peer_id: str,
        platform: str,
    ) -> bool:
        cross_group, cross_cpg = self.merge_boundary(origin_channel, origin_peer_id)
        if not self._cfg_flag("memory_cross_platform_enabled", False):
            if mem.origin_platform and platform and mem.origin_platform != platform:
                return False
        if not cross_group:
            if "group" in (mem.origin_channel, origin_channel):
                if mem.origin_peer_id != origin_peer_id:
                    return False
        if not cross_cpg:
            if mem.origin_channel != origin_channel:
                return False
        return True

    def find_memory_for_merge(
        self,
        role_id: str,
        *,
        canonical_key: str,
        subject_user_id: str,
        origin_channel: str,
        origin_peer_id: str,
        platform: str,
        status: str = "active",
    ) -> Memory | None:
        if not canonical_key:
            return None
        rows = self.db._query(
            "SELECT * FROM memories WHERE role_id=? AND canonical_key=? AND subject_user_id=? AND status=? ORDER BY id ASC",
            (role_id, str(canonical_key), str(subject_user_id or ""), status),
        )
        for row in rows:
            mem = Memory.from_row(row)
            if self._same_boundary(mem, origin_channel=origin_channel, origin_peer_id=origin_peer_id, platform=platform):
                mem.sessions = self.sessions_for(mem.id)
                return mem
        return None

    def find_similar_memory(
        self,
        role_id: str,
        content: str,
        *,
        threshold: float = 0.85,
        subject_user_id: str = "",
        origin_channel: str = "",
        origin_peer_id: str = "",
        platform: str = "",
        limit: int = 200,
    ) -> Memory | None:
        if not content:
            return None
        rows = self.db._query(
            "SELECT * FROM memories WHERE role_id=? AND subject_user_id=? AND status='active' ORDER BY id DESC LIMIT ?",
            (role_id, str(subject_user_id or ""), int(limit)),
        )
        best: Memory | None = None
        best_score = float(threshold)
        for row in rows:
            mem = Memory.from_row(row)
            if not self._same_boundary(mem, origin_channel=origin_channel, origin_peer_id=origin_peer_id, platform=platform):
                continue
            score = similarity(normalize(mem.content), normalize(content))
            if score >= best_score:
                best_score = score
                best = mem
        if best is not None:
            best.sessions = self.sessions_for(best.id)
        return best

    def find_by_fingerprint(self, fp: str) -> Memory | None:
        if not fp:
            return None
        row = self.db._one("SELECT * FROM memories WHERE fingerprint=?", (str(fp),))
        if row is None:
            return None
        mem = Memory.from_row(row)
        mem.sessions = self.sessions_for(mem.id)
        return mem

    # ------------------------------------------------------------------ 记忆 CRUD
    def insert_memory(self, mem: Memory) -> int:
        now = self.now()
        mem.role_id = mem.role_id or "default"
        mem.subject_user_id = mem.subject_user_id or mem.user_id or ""
        mem.user_id = mem.subject_user_id
        mem.scope = mem.scope or mem.origin_umo
        mem.created_at = mem.created_at or now
        mem.occurred_at = mem.occurred_at or mem.created_at
        mem.last_seen_at = mem.last_seen_at or now
        mem.audience = mem.audience or "group"
        mem.sensitivity = mem.sensitivity or "normal"
        mem.durability = mem.durability if mem.durability in DURABILITIES else "normal"
        mem.status = mem.status or "active"
        if not mem.fingerprint:
            mem.fingerprint = self.make_fingerprint(mem)
        if not mem.canonical_key:
            mem.canonical_key = self.make_canonical_key(mem.content, mem.kind)
        try:
            cur = self.db._exec(
                """INSERT INTO memories(role_id, user_id, scope, kind, content, summary, importance, confidence,
                       durability, salience, source, evidence, occurred_at, created_at, last_recalled_at,
                       recall_count, reinforcement, status, fingerprint, supersedes_id, meta_json,
                       origin_umo, origin_channel, origin_peer_id, origin_platform, audience, subject_user_id,
                       sensitivity, cross_scene_safe, canonical_key, merged_count, evidence_event_ids,
                       last_seen_at, archived_at, valid_from, valid_to)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    mem.role_id,
                    mem.user_id,
                    mem.scope,
                    mem.kind,
                    mem.content,
                    mem.summary,
                    float(mem.importance),
                    float(mem.confidence),
                    mem.durability,
                    float(mem.salience),
                    mem.source,
                    mem.evidence,
                    int(mem.occurred_at),
                    int(mem.created_at),
                    int(mem.last_recalled_at),
                    int(mem.recall_count),
                    float(mem.reinforcement),
                    mem.status,
                    mem.fingerprint,
                    int(mem.supersedes_id),
                    _dumps(mem.meta),
                    mem.origin_umo,
                    mem.origin_channel,
                    mem.origin_peer_id,
                    mem.origin_platform,
                    mem.audience,
                    mem.subject_user_id,
                    mem.sensitivity,
                    1 if mem.cross_scene_safe else 0,
                    mem.canonical_key,
                    int(mem.merged_count),
                    _dumps(mem.evidence_event_ids),
                    int(mem.last_seen_at),
                    int(mem.archived_at),
                    int(mem.valid_from),
                    int(mem.valid_to),
                ),
            )
            mem.id = int(cur.lastrowid or 0)
        except sqlite3.IntegrityError:
            existing = self.find_by_fingerprint(mem.fingerprint)
            if existing is None:
                raise
            mem.id = existing.id
            return mem.id
        self.fts_index(mem.id, mem.content, mem.summary)
        return mem.id

    def save_memory(self, mem: Memory) -> None:
        if not mem.id:
            self.insert_memory(mem)
            return
        self.db._exec(
            """UPDATE memories SET user_id=?, scope=?, kind=?, content=?, summary=?, importance=?, confidence=?,
                   durability=?, salience=?, source=?, evidence=?, occurred_at=?, last_recalled_at=?, recall_count=?,
                   reinforcement=?, status=?, supersedes_id=?, meta_json=?, origin_umo=?, origin_channel=?,
                   origin_peer_id=?, origin_platform=?, audience=?, subject_user_id=?, sensitivity=?,
                   cross_scene_safe=?, canonical_key=?, merged_count=?, evidence_event_ids=?, last_seen_at=?,
                   archived_at=?, valid_from=?, valid_to=? WHERE id=?""",
            (
                mem.user_id,
                mem.scope,
                mem.kind,
                mem.content,
                mem.summary,
                float(mem.importance),
                float(mem.confidence),
                mem.durability,
                float(mem.salience),
                mem.source,
                mem.evidence,
                int(mem.occurred_at),
                int(mem.last_recalled_at),
                int(mem.recall_count),
                float(mem.reinforcement),
                mem.status,
                int(mem.supersedes_id),
                _dumps(mem.meta),
                mem.origin_umo,
                mem.origin_channel,
                mem.origin_peer_id,
                mem.origin_platform,
                mem.audience,
                mem.subject_user_id,
                mem.sensitivity,
                1 if mem.cross_scene_safe else 0,
                mem.canonical_key,
                int(mem.merged_count),
                _dumps(mem.evidence_event_ids),
                int(mem.last_seen_at),
                int(mem.archived_at),
                int(mem.valid_from),
                int(mem.valid_to),
                int(mem.id),
            ),
        )
        self.fts_index(mem.id, mem.content, mem.summary)

    def make_fingerprint(self, mem: Memory) -> str:
        return fingerprint(
            mem.role_id,
            mem.origin_platform,
            mem.subject_user_id,
            mem.canonical_key or normalize(mem.content),
            mem.origin_channel if not self._cfg_flag("memory_cross_private_group_enabled", True) else "",
            mem.origin_peer_id if not self._cfg_flag("memory_cross_group_enabled", True) else "",
        )

    @staticmethod
    def make_canonical_key(content: str, kind: str = "fact", dimension: str = "", subject: str = "") -> str:
        norm = normalize(content)
        if not norm:
            return ""
        return hashlib.sha1(f"{kind}|{dimension}|{subject}|{norm}".encode("utf-8")).hexdigest()[:20]

    def get_memory(self, memory_id: int) -> Memory | None:
        row = self.db._one("SELECT * FROM memories WHERE id=?", (int(memory_id),))
        if row is None:
            return None
        mem = Memory.from_row(row)
        mem.sessions = self.sessions_for(mem.id)
        return mem

    def list_memories(
        self,
        role_id: str,
        *,
        status: str | None = "active",
        limit: int = 100,
        audience: str = "",
        subject_user_id: str = "",
        kind: str = "",
        include_archived: bool = False,
    ) -> list[Memory]:
        sql = "SELECT * FROM memories WHERE role_id=?"
        params: list[Any] = [role_id]
        if status and include_archived and status == "active":
            sql += " AND status IN ('active','archived')"
        elif status:
            sql += " AND status=?"
            params.append(status)
        if audience:
            sql += " AND audience=?"
            params.append(audience)
        if subject_user_id:
            sql += " AND subject_user_id=?"
            params.append(subject_user_id)
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        rows = self.db._query(sql, params)
        return [Memory.from_row(r) for r in rows]

    def count_memories(self, role_id: str, *, status: str = "active", include_archived: bool = False) -> int:
        if include_archived and status == "active":
            row = self.db._one(
                "SELECT COUNT(*) AS c FROM memories WHERE role_id=? AND status IN ('active','archived')",
                (role_id,),
            )
            return int(row["c"]) if row else 0
        row = self.db._one(
            "SELECT COUNT(*) AS c FROM memories WHERE role_id=? AND status=?", (role_id, status)
        )
        return int(row["c"]) if row else 0

    def list_archived(self, role_id: str, *, limit: int = 50) -> list[Memory]:
        rows = self.db._query(
            "SELECT * FROM memories WHERE role_id=? AND status='archived' ORDER BY archived_at DESC, id DESC LIMIT ?",
            (role_id, int(limit)),
        )
        return [Memory.from_row(r) for r in rows]

    def restore_memory(
        self,
        memory_id: int,
        *,
        role_id: str = "",
        status: str = "active",
        ts: int | None = None,
        min_importance: float = 0.35,
    ) -> Memory | None:
        """把归档/已删除的记忆恢复为可召回（默认 active）。

        返回恢复后的 Memory；不存在或 role 不匹配返回 None。
        """
        mem = self.get_memory(int(memory_id))
        if mem is None:
            return None
        if role_id and str(mem.role_id) != str(role_id):
            return None
        t = int(ts if ts is not None else self.now())
        mem.status = str(status or "active")
        mem.archived_at = 0
        try:
            mem.importance = max(float(mem.importance or 0.0), float(min_importance))
            mem.salience = max(float(mem.salience or 0.0), float(min_importance))
        except Exception:
            pass
        mem.meta = dict(mem.meta or {})
        mem.meta["restored_at"] = t
        self.save_memory(mem)
        return mem

    def delete_memory_hard(self, memory_id: int) -> None:
        self.db._exec("DELETE FROM memories WHERE id=?", (int(memory_id),))
        self.db._exec("DELETE FROM memory_embeddings WHERE memory_id=?", (int(memory_id),))
        self.db._exec("DELETE FROM memory_sessions WHERE memory_id=?", (int(memory_id),))
        self.fts_delete(memory_id)

    # ------------------------------------------------------------------ FTS
    def fts_index(self, memory_id: int, content: str, summary: str = "") -> None:
        if not getattr(self.db, "fts_enabled", False):
            return
        try:
            self.db._exec("DELETE FROM memory_fts WHERE rowid=?", (int(memory_id),))
            text = bigram_text(f"{content} {summary}".strip())
            if text:
                self.db._exec(
                    "INSERT INTO memory_fts(rowid, tokens) VALUES(?, ?)", (int(memory_id), text)
                )
        except Exception:
            pass

    def fts_delete(self, memory_id: int) -> None:
        if not getattr(self.db, "fts_enabled", False):
            return
        try:
            self.db._exec("DELETE FROM memory_fts WHERE rowid=?", (int(memory_id),))
        except Exception:
            pass

    def fts_rebuild(self) -> int:
        if not getattr(self.db, "fts_enabled", False):
            return 0
        try:
            self.db._exec("DELETE FROM memory_fts")
        except Exception:
            return 0
        rows = self.db._query("SELECT id, content, summary FROM memories")
        n = 0
        for row in rows:
            self.fts_index(int(row["id"]), str(row["content"] or ""), str(row["summary"] or ""))
            n += 1
        return n

    def search_keyword(
        self,
        role_id: str,
        query: str,
        *,
        limit: int = 80,
        status: str = "active",
        include_archived: bool = False,
    ) -> list[tuple[int, float]]:
        """返回 [(memory_id, score)]，按相关度降序。"""
        q = str(query or "").strip()
        if not q:
            return []
        tokens = bigram_tokens(q)
        scores: dict[int, float] = {}
        statuses = ("active", "archived") if (include_archived and status == "active") else (status,)
        status_ph = ",".join("?" for _ in statuses)
        if getattr(self.db, "fts_enabled", False) and tokens:
            match = " OR ".join(f'"{t}"' for t in tokens[:32])
            try:
                rows = self.db._query(
                    """SELECT m.id AS id, bm25(memory_fts) AS rank
                       FROM memory_fts JOIN memories m ON m.id = memory_fts.rowid
                       WHERE memory_fts MATCH ? AND m.role_id=? AND m.status IN (%s)
                       ORDER BY rank LIMIT ?""" % status_ph,
                    (match, role_id, *statuses, int(limit)),
                )
                for r in rows:
                    mid = int(r["id"])
                    rank = _f(r["rank"], 0.0)
                    scores[mid] = max(scores.get(mid, 0.0), 1.0 / (1.0 + abs(rank)))
            except Exception:
                pass
        if len(scores) < min(limit, 10):
            # LIKE 回退（短查询或 FTS 不可用）
            like = f"%{q[:40]}%"
            rows = self.db._query(
                "SELECT id, content FROM memories WHERE role_id=? AND status IN (%s) AND (content LIKE ? OR summary LIKE ?) LIMIT ?"
                % status_ph,
                (role_id, *statuses, like, like, int(limit)),
            )
            for r in rows:
                mid = int(r["id"])
                overlap = len(content_tokens(q) & content_tokens(str(r["content"] or "")))
                score = 0.2 + 0.1 * min(overlap, 5)
                scores[mid] = max(scores.get(mid, 0.0), score)
        return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[: int(limit)]

    # ------------------------------------------------------------------ 会话 provenance
    def add_session(
        self,
        memory_id: int,
        role_id: str,
        umo: str,
        *,
        channel: str = "",
        peer_id: str = "",
        via: str = "said",
        ts: int | None = None,
    ) -> None:
        t = int(ts if ts is not None else self.now())
        row = self.db._one(
            "SELECT memory_id, seen_count, first_seen_at FROM memory_sessions WHERE memory_id=? AND umo=?",
            (int(memory_id), str(umo)),
        )
        if row is None:
            self.db._exec(
                """INSERT INTO memory_sessions(memory_id, role_id, umo, channel, peer_id, via, seen_count,
                       first_seen_at, last_seen_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                (int(memory_id), role_id, str(umo), channel, peer_id, via, 1, t, t),
            )
        else:
            self.db._exec(
                "UPDATE memory_sessions SET seen_count=seen_count+1, last_seen_at=?, via=? WHERE memory_id=? AND umo=?",
                (t, via, int(memory_id), str(umo)),
            )

    def sessions_for(self, memory_id: int) -> list[dict[str, Any]]:
        rows = self.db._query(
            "SELECT * FROM memory_sessions WHERE memory_id=? ORDER BY last_seen_at DESC",
            (int(memory_id),),
        )
        return [dict(r) for r in rows]

    def session_umos(self, memory_id: int) -> list[str]:
        return [str(s.get("umo") or "") for s in self.sessions_for(memory_id)]

    # ------------------------------------------------------------------ 合并（2.6）
    def merge_into(
        self,
        existing: Memory,
        incoming: Memory,
        *,
        via: str = "said",
        ts: int | None = None,
        event_ids: Iterable[int] | None = None,
    ) -> Memory:
        t = int(ts if ts is not None else self.now())
        existing.sensitivity = stricter_sensitivity(existing.sensitivity, incoming.sensitivity)
        existing.cross_scene_safe = bool(existing.cross_scene_safe or incoming.cross_scene_safe)
        existing.importance = max(float(existing.importance), float(incoming.importance))
        existing.salience = max(float(existing.salience), float(incoming.salience))
        existing.confidence = max(float(existing.confidence), float(incoming.confidence))
        if incoming.durability in DURABILITIES:
            existing.durability = incoming.durability
        if incoming.content and incoming.content not in existing.content:
            existing.evidence = (existing.evidence + "；" + incoming.evidence).strip("；")[:1200]
        elif incoming.evidence:
            existing.evidence = (existing.evidence + "；" + incoming.evidence).strip("；")[:1200]
        merged_ids = list(existing.evidence_event_ids)
        for eid in list(event_ids or []) + list(incoming.evidence_event_ids):
            if eid and int(eid) not in merged_ids:
                merged_ids.append(int(eid))
        existing.evidence_event_ids = merged_ids[:200]
        existing.merged_count = int(existing.merged_count) + 1
        existing.last_seen_at = t
        if incoming.meta:
            for k, v in incoming.meta.items():
                if k == "disclosed_groups":
                    groups = set(existing.meta.get("disclosed_groups", []) or [])
                    groups.update(v or [])
                    existing.meta["disclosed_groups"] = sorted(groups)
                elif k not in existing.meta:
                    existing.meta[k] = v
        # 受众按 sensitivity + 来源重算（双开关=真人式统一记忆）
        sessions = self.sessions_for(existing.id)
        chans = {str(s.get("channel") or "") for s in sessions}
        chans.add(incoming.origin_channel)
        if existing.origin_channel:
            chans.add(existing.origin_channel)
        existing.audience = derive_audience(
            sensitivity=existing.sensitivity,
            provenance_channels=chans,
            has_subject=bool(existing.subject_user_id),
            is_bot_self=(existing.kind in ("self_experience", "bot_life")),
        )
        if existing.sensitivity in ("private", "secret"):
            existing.audience = "private"
        self.save_memory(existing)
        self.add_session(
            existing.id,
            existing.role_id,
            incoming.origin_umo,
            channel=incoming.origin_channel,
            peer_id=incoming.origin_peer_id,
            via=via,
            ts=t,
        )
        existing.sessions = self.sessions_for(existing.id)
        return existing

    # ------------------------------------------------------------------ 断言
    def add_assertion(
        self,
        role_id: str,
        *,
        user_id: str = "",
        statement: str = "",
        confidence: float = 0.5,
        evidence: str = "",
        kind: str = "fact",
        sensitivity: str = "normal",
        meta: dict[str, Any] | None = None,
        ts: int | None = None,
    ) -> int:
        t = int(ts if ts is not None else self.now())
        cur = self.db._exec(
            """INSERT INTO memory_assertions(role_id, user_id, statement, confidence, evidence, status,
                   updated_at, kind, sensitivity, last_seen_at, meta_json)
               VALUES(?,?,?,?,?,'active',?,?,?,?,?)""",
            (
                role_id,
                str(user_id or ""),
                str(statement or ""),
                float(confidence),
                str(evidence or ""),
                t,
                str(kind or "fact"),
                str(sensitivity or "normal"),
                t,
                _dumps(meta or {}),
            ),
        )
        return int(cur.lastrowid or 0)

    def find_assertion(self, role_id: str, user_id: str, statement: str) -> Assertion | None:
        norm = normalize(statement)
        if not norm:
            return None
        rows = self.db._query(
            "SELECT * FROM memory_assertions WHERE role_id=? AND user_id=? AND status='active' ORDER BY id DESC LIMIT 300",
            (role_id, str(user_id or "")),
        )
        best: Assertion | None = None
        best_score = 0.85
        for row in rows:
            a = Assertion.from_row(row)
            score = similarity(normalize(a.statement), norm)
            if score >= best_score:
                best_score = score
                best = a
        return best

    def upsert_assertion(
        self,
        role_id: str,
        *,
        user_id: str = "",
        statement: str = "",
        confidence: float = 0.5,
        evidence: str = "",
        kind: str = "fact",
        sensitivity: str = "normal",
        meta: dict[str, Any] | None = None,
        ts: int | None = None,
    ) -> int:
        t = int(ts if ts is not None else self.now())
        existing = self.find_assertion(role_id, user_id, statement)
        if existing is None:
            return self.add_assertion(
                role_id,
                user_id=user_id,
                statement=statement,
                confidence=confidence,
                evidence=evidence,
                kind=kind,
                sensitivity=sensitivity,
                meta=meta,
                ts=t,
            )
        existing.confidence = max(float(existing.confidence), float(confidence))
        existing.sensitivity = stricter_sensitivity(existing.sensitivity, sensitivity)
        if evidence and evidence not in existing.evidence:
            existing.evidence = (existing.evidence + "；" + evidence).strip("；")[:800]
        existing.last_seen_at = t
        existing.updated_at = t
        if meta:
            existing.meta.update(meta)
        self.db._exec(
            """UPDATE memory_assertions SET confidence=?, evidence=?, sensitivity=?, last_seen_at=?, updated_at=?,
                   meta_json=? WHERE id=?""",
            (
                float(existing.confidence),
                existing.evidence,
                existing.sensitivity,
                t,
                t,
                _dumps(existing.meta),
                existing.id,
            ),
        )
        return existing.id

    def list_assertions(
        self,
        role_id: str,
        *,
        user_id: str = "",
        status: str = "active",
        limit: int = 50,
    ) -> list[Assertion]:
        if user_id:
            rows = self.db._query(
                "SELECT * FROM memory_assertions WHERE role_id=? AND user_id=? AND status=? ORDER BY updated_at DESC, id DESC LIMIT ?",
                (role_id, str(user_id), status, int(limit)),
            )
        else:
            rows = self.db._query(
                "SELECT * FROM memory_assertions WHERE role_id=? AND status=? ORDER BY updated_at DESC, id DESC LIMIT ?",
                (role_id, status, int(limit)),
            )
        return [Assertion.from_row(r) for r in rows]

    # ------------------------------------------------------------------ 未完成话题
    def add_open_loop(
        self,
        role_id: str,
        *,
        topic: str,
        kind: str = "topic",
        due_at: int = 0,
        user_id: str = "",
        audience: str = "group",
        subject_user_id: str = "",
        sensitivity: str = "normal",
        cross_scene_safe: bool = False,
        origin_umo: str = "",
        origin_channel: str = "",
        origin_peer_id: str = "",
        source_event_id: int = 0,
        ts: int | None = None,
    ) -> int:
        t = int(ts if ts is not None else self.now())
        cur = self.db._exec(
            """INSERT INTO open_loops(role_id, user_id, topic, kind, due_at, status, source_event_id,
                   created_at, audience, subject_user_id, sensitivity, cross_scene_safe, origin_umo,
                   origin_channel, origin_peer_id)
               VALUES(?,?,?,?,?,'open',?,?,?,?,?,?,?,?,?)""",
            (
                role_id,
                str(subject_user_id or user_id or ""),
                str(topic or "")[:300],
                str(kind or "topic"),
                int(due_at),
                int(source_event_id),
                t,
                str(audience or "group"),
                str(subject_user_id or user_id or ""),
                str(sensitivity or "normal"),
                1 if cross_scene_safe else 0,
                str(origin_umo or ""),
                str(origin_channel or ""),
                str(origin_peer_id or ""),
            ),
        )
        return int(cur.lastrowid or 0)

    def list_open_loops(
        self,
        role_id: str,
        *,
        status: str = "open",
        user_id: str = "",
        limit: int = 20,
    ) -> list[OpenLoop]:
        if user_id:
            rows = self.db._query(
                "SELECT * FROM open_loops WHERE role_id=? AND status=? AND (user_id=? OR user_id='') ORDER BY created_at DESC, id DESC LIMIT ?",
                (role_id, status, str(user_id), int(limit)),
            )
        else:
            rows = self.db._query(
                "SELECT * FROM open_loops WHERE role_id=? AND status=? ORDER BY created_at DESC, id DESC LIMIT ?",
                (role_id, status, int(limit)),
            )
        return [OpenLoop.from_row(r) for r in rows]

    def resolve_open_loop(self, loop_id: int, status: str = "done", ts: int | None = None) -> None:
        t = int(ts if ts is not None else self.now())
        self.db._exec(
            "UPDATE open_loops SET status=?, resolved_at=? WHERE id=?", (status, t, int(loop_id))
        )

    def expire_open_loops(self, role_id: str, now: int | None = None) -> int:
        t = int(now if now is not None else self.now())
        cur = self.db._exec(
            "UPDATE open_loops SET status='expired', resolved_at=? WHERE role_id=? AND status='open' AND due_at>0 AND due_at<?",
            (t, role_id, t),
        )
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 核心记忆块
    def list_core_blocks(self, role_id: str, user_id: str = "") -> list[sqlite3.Row]:
        if user_id:
            return self.db._query(
                "SELECT * FROM core_memory_blocks WHERE role_id=? AND (user_id='' OR user_id=?) ORDER BY pinned DESC, salience DESC, id ASC",
                (role_id, str(user_id)),
            )
        return self.db._query(
            "SELECT * FROM core_memory_blocks WHERE role_id=? AND user_id='' ORDER BY pinned DESC, salience DESC, id ASC",
            (role_id,),
        )

    def upsert_core_block(
        self,
        role_id: str,
        *,
        label: str,
        content: str,
        user_id: str = "",
        salience: float = 0.5,
        pinned: bool = False,
        sensitivity: str = "normal",
        meta: dict[str, Any] | None = None,
        ts: int | None = None,
    ) -> int:
        t = int(ts if ts is not None else self.now())
        row = self.db._one(
            "SELECT id FROM core_memory_blocks WHERE role_id=? AND user_id=? AND label=?",
            (role_id, str(user_id or ""), str(label or "")),
        )
        if row is None:
            cur = self.db._exec(
                """INSERT INTO core_memory_blocks(role_id, user_id, label, content, salience, updated_at,
                       pinned, sensitivity, meta_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    role_id,
                    str(user_id or ""),
                    str(label or "")[:80],
                    str(content or "")[:2000],
                    float(salience),
                    t,
                    1 if pinned else 0,
                    str(sensitivity or "normal"),
                    _dumps(meta or {}),
                    t,
                ),
            )
            return int(cur.lastrowid or 0)
        bid = int(row["id"])
        self.db._exec(
            """UPDATE core_memory_blocks SET content=?, salience=?, pinned=?, sensitivity=?, meta_json=?,
                   updated_at=? WHERE id=?""",
            (
                str(content or "")[:2000],
                float(salience),
                1 if pinned else 0,
                str(sensitivity or "normal"),
                _dumps(meta or {}),
                t,
                bid,
            ),
        )
        return bid

    def delete_core_block(self, block_id: int) -> None:
        self.db._exec("DELETE FROM core_memory_blocks WHERE id=?", (int(block_id),))

    def set_core_block_pin(self, block_id: int, pinned: bool) -> None:
        self.db._exec("UPDATE core_memory_blocks SET pinned=? WHERE id=?", (1 if pinned else 0, int(block_id)))

    # ------------------------------------------------------------------ 人物卡 / 画像
    def get_persona_card(self, role_id: str, user_id: str) -> PersonCard | None:
        row = self.db._one(
            "SELECT * FROM persona_cards WHERE role_id=? AND user_id=?", (role_id, str(user_id or ""))
        )
        return PersonCard.from_row(row) if row is not None else None

    def save_persona_card(self, card: PersonCard) -> None:
        now = self.now()
        card.updated_at = card.updated_at or now
        card.created_at = card.created_at or now
        self.db._exec(
            """INSERT INTO persona_cards(role_id, user_id, imprint, traits_json, weight, updated_at,
                   sensitivity, meta_json, created_at) VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(role_id, user_id) DO UPDATE SET imprint=excluded.imprint,
                   traits_json=excluded.traits_json, weight=excluded.weight, updated_at=excluded.updated_at,
                   sensitivity=excluded.sensitivity, meta_json=excluded.meta_json""",
            (
                card.role_id,
                str(card.user_id or ""),
                str(card.imprint or "")[:500],
                _dumps(list(card.traits or [])),
                float(card.weight),
                int(card.updated_at),
                str(card.sensitivity or "normal"),
                _dumps(card.meta or {}),
                int(card.created_at),
            ),
        )

    def list_persona_cards(self, role_id: str, *, limit: int = 50) -> list[PersonCard]:
        rows = self.db._query(
            "SELECT * FROM persona_cards WHERE role_id=? ORDER BY weight DESC, updated_at DESC LIMIT ?",
            (role_id, int(limit)),
        )
        return [PersonCard.from_row(r) for r in rows]

    def get_portrait(self, role_id: str, user_id: str) -> Portrait | None:
        row = self.db._one(
            "SELECT * FROM portrait WHERE role_id=? AND user_id=?", (role_id, str(user_id or ""))
        )
        return Portrait.from_row(row) if row is not None else None

    def save_portrait(self, portrait: Portrait) -> None:
        portrait.updated_at = portrait.updated_at or self.now()
        self.db._exec(
            """INSERT INTO portrait(role_id, user_id, summary, confidence, evidence_count, updated_at,
                   sensitivity, meta_json) VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(role_id, user_id) DO UPDATE SET summary=excluded.summary,
                   confidence=excluded.confidence, evidence_count=excluded.evidence_count,
                   updated_at=excluded.updated_at, sensitivity=excluded.sensitivity, meta_json=excluded.meta_json""",
            (
                portrait.role_id,
                str(portrait.user_id or ""),
                str(portrait.summary or "")[:1200],
                float(portrait.confidence),
                int(portrait.evidence_count),
                int(portrait.updated_at),
                str(portrait.sensitivity or "normal"),
                _dumps(portrait.meta or {}),
            ),
        )

    # ------------------------------------------------------------------ 人物 / 群成员
    def upsert_person(
        self,
        role_id: str,
        user_id: str,
        *,
        nickname: str = "",
        platform: str = "",
        summary: str = "",
        facts: list[str] | None = None,
        sensitivity: str = "normal",
        confidence: float = 0.0,
        evidence_count: int = 0,
        ts: int | None = None,
    ) -> None:
        t = int(ts if ts is not None else self.now())
        row = self.db._one(
            "SELECT * FROM memory_people WHERE role_id=? AND user_id=?", (role_id, str(user_id))
        )
        if row is None:
            self.db._exec(
                """INSERT INTO memory_people(role_id, user_id, nickname, platform, summary, facts_json,
                       sensitivity, confidence, evidence_count, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    role_id,
                    str(user_id),
                    str(nickname or ""),
                    str(platform or ""),
                    str(summary or ""),
                    _dumps(list(facts or [])),
                    str(sensitivity or "normal"),
                    float(confidence),
                    int(evidence_count),
                    t,
                ),
            )
            return
        old_facts = _loads(row["facts_json"], [])
        merged = list(old_facts or [])
        for f in facts or []:
            if f and f not in merged:
                merged.append(f)
        self.db._exec(
            """UPDATE memory_people SET nickname=?, platform=?, summary=?, facts_json=?, sensitivity=?,
                   confidence=?, evidence_count=?, updated_at=? WHERE role_id=? AND user_id=?""",
            (
                str(nickname or row["nickname"] or ""),
                str(platform or row["platform"] or ""),
                str(summary or row["summary"] or ""),
                _dumps(merged[:100]),
                str(sensitivity or row["sensitivity"] or "normal"),
                max(float(row["confidence"] or 0.0), float(confidence)),
                int(row["evidence_count"] or 0) + int(evidence_count),
                t,
                role_id,
                str(user_id),
            ),
        )

    def get_person(self, role_id: str, user_id: str) -> sqlite3.Row | None:
        return self.db._one(
            "SELECT * FROM memory_people WHERE role_id=? AND user_id=?", (role_id, str(user_id))
        )

    def list_people(self, role_id: str, *, limit: int = 20) -> list[sqlite3.Row]:
        return self.db._query(
            "SELECT * FROM memory_people WHERE role_id=? ORDER BY evidence_count DESC, updated_at DESC LIMIT ?",
            (role_id, int(limit)),
        )

    def add_group_member(
        self, role_id: str, group_id: str, user_id: str, nickname: str = "", ts: int | None = None
    ) -> None:
        if not group_id or not user_id:
            return
        t = int(ts if ts is not None else self.now())
        row = self.db._one(
            "SELECT members_json FROM memory_groups WHERE role_id=? AND group_id=?",
            (role_id, str(group_id)),
        )
        members: dict[str, dict[str, Any]] = {}
        if row is not None:
            members = _loads(row["members_json"], {}) or {}
        cur = members.get(str(user_id)) or {"first_seen": t, "msg_count": 0, "nickname": ""}
        cur["last_seen"] = t
        cur["msg_count"] = int(cur.get("msg_count", 0)) + 1
        if nickname:
            cur["nickname"] = str(nickname)[:60]
        members[str(user_id)] = cur
        self.db._exec(
            """INSERT INTO memory_groups(role_id, group_id, members_json, updated_at) VALUES(?,?,?,?)
               ON CONFLICT(role_id, group_id) DO UPDATE SET members_json=excluded.members_json,
                   updated_at=excluded.updated_at""",
            (role_id, str(group_id), _dumps(members), t),
        )

    def group_members(self, role_id: str, group_id: str) -> dict[str, dict[str, Any]]:
        row = self.db._one(
            "SELECT members_json FROM memory_groups WHERE role_id=? AND group_id=?",
            (role_id, str(group_id)),
        )
        if row is None:
            return {}
        members = _loads(row["members_json"], {})
        return members if isinstance(members, dict) else {}

    def group_member_ids(self, role_id: str, group_id: str) -> set[str]:
        return set(self.group_members(role_id, group_id).keys())

    def groups_for_user(self, role_id: str, user_id: str) -> list[str]:
        rows = self.db._query(
            "SELECT group_id, members_json FROM memory_groups WHERE role_id=?", (role_id,)
        )
        out: list[str] = []
        for r in rows:
            members = _loads(r["members_json"], {}) or {}
            if str(user_id) in members:
                out.append(str(r["group_id"]))
        return out

    # ------------------------------------------------------------------ ACL 规则
    def list_acl_rules(self, role_id: str = "") -> list[sqlite3.Row]:
        if role_id:
            return self.db._query(
                "SELECT * FROM memory_acl_rules WHERE role_id=? OR role_id='' ORDER BY priority DESC, id ASC",
                (role_id,),
            )
        return self.db._query("SELECT * FROM memory_acl_rules ORDER BY priority DESC, id ASC")

    def add_acl_rule(
        self,
        role_id: str,
        *,
        when_channel: str = "",
        when_umo: str = "",
        target_audience: str = "",
        effect: str = "allow",
        priority: int = 0,
    ) -> int:
        cur = self.db._exec(
            """INSERT INTO memory_acl_rules(role_id, when_channel, when_umo, target_audience, effect, priority, created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (role_id, when_channel, when_umo, target_audience, effect, int(priority), self.now()),
        )
        return int(cur.lastrowid or 0)

    # ------------------------------------------------------------------ 向量缓存
    def get_embedding(self, memory_id: int) -> list[float] | None:
        row = self.db._one(
            "SELECT vector FROM memory_embeddings WHERE memory_id=?", (int(memory_id),)
        )
        if row is None:
            return None
        vec = _loads(row["vector"], None)
        return vec if isinstance(vec, list) else None

    def save_embedding(self, memory_id: int, role_id: str, model: str, vector: list[float]) -> None:
        self.db._exec(
            """INSERT INTO memory_embeddings(memory_id, role_id, model, dim, vector, updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(memory_id) DO UPDATE SET model=excluded.model, dim=excluded.dim,
                   vector=excluded.vector, updated_at=excluded.updated_at""",
            (int(memory_id), role_id, str(model or ""), len(vector), _dumps(vector), self.now()),
        )

    def embeddings_for_role(self, role_id: str) -> dict[int, list[float]]:
        rows = self.db._query("SELECT memory_id, vector FROM memory_embeddings WHERE role_id=?", (role_id,))
        out: dict[int, list[float]] = {}
        for r in rows:
            vec = _loads(r["vector"], None)
            if isinstance(vec, list):
                out[int(r["memory_id"])] = vec
        return out

    # ------------------------------------------------------------------ 幂等
    def get_idempotent(self, key: str) -> Any:
        return self.db.get_meta(f"memory.idem.{key}")

    def set_idempotent(self, key: str, value: Any) -> None:
        self.db.set_meta(f"memory.idem.{key}", value)

    # ------------------------------------------------------------------ 统计
    def stats(self) -> dict[str, Any]:
        def _c(sql: str, params: Iterable[Any] = ()) -> int:
            row = self.db._one(sql, params)
            return int(row["c"]) if row else 0

        return {
            "memories": _c("SELECT COUNT(*) AS c FROM memories"),
            "memories_active": _c("SELECT COUNT(*) AS c FROM memories WHERE status='active'"),
            "memories_archived": _c("SELECT COUNT(*) AS c FROM memories WHERE status='archived'"),
            "events": _c("SELECT COUNT(*) AS c FROM events"),
            "events_unsummarized": _c("SELECT COUNT(*) AS c FROM events WHERE summarized_at=0"),
            "summaries": _c("SELECT COUNT(*) AS c FROM summaries"),
            "assertions": _c("SELECT COUNT(*) AS c FROM memory_assertions"),
            "open_loops": _c("SELECT COUNT(*) AS c FROM open_loops WHERE status='open'"),
            "core_blocks": _c("SELECT COUNT(*) AS c FROM core_memory_blocks"),
            "persona_cards": _c("SELECT COUNT(*) AS c FROM persona_cards"),
            "portrait": _c("SELECT COUNT(*) AS c FROM portrait"),
            "people": _c("SELECT COUNT(*) AS c FROM memory_people"),
            "groups": _c("SELECT COUNT(*) AS c FROM memory_groups"),
            "sessions": _c("SELECT COUNT(*) AS c FROM memory_sessions"),
            "embeddings": _c("SELECT COUNT(*) AS c FROM memory_embeddings"),
        }

    # ------------------------------------------------------------------ 清理
    def prune_source_texts(self, days: int | None = None) -> int:
        d = int(days if days is not None else self._cfg_int("source_retention_days", 7))
        if d <= 0:
            return 0
        cutoff = self.now() - d * 86400
        cur = self.db._exec(
            "UPDATE events SET text='' WHERE ts<? AND text<>'' AND summarized_at>0", (cutoff,)
        )
        return int(cur.rowcount or 0)

    def prune_events(self, days: int) -> int:
        if days <= 0:
            return 0
        cutoff = self.now() - days * 86400
        cur = self.db._exec("DELETE FROM events WHERE ts<?", (cutoff,))
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 召回回写
    def mark_recalled(self, memory_id: int, ts: int | None = None) -> None:
        """记录一次召回：recall_count+1、last_recalled_at、reinforcement 微增。"""
        t = int(ts if ts is not None else self.now())
        self.db._exec(
            """UPDATE memories SET recall_count=recall_count+1, last_recalled_at=?,
                   reinforcement=MIN(1.0, reinforcement+0.02) WHERE id=?""",
            (t, int(memory_id)),
        )

    def mark_recalled_many(self, memory_ids: Iterable[int], ts: int | None = None) -> None:
        for mid in memory_ids:
            self.mark_recalled(int(mid), ts)
