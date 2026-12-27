"""SQLite WAL 存储层：schema、单写连接、常用 CRUD、备份与维护。

M1 只使用其中的角色/用户/关系/事件/日程/过程/自我模型/目标/决策/黑话/注入日志/审计，
其余表（记忆、核心记忆、人物卡、画像、未完成话题、主动消息账本等）先建好，
供 M2/M3 直接使用，避免后续反复迁移。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from .models import (
    Decision,
    Goal,
    JargonTerm,
    MoodLog,
    ProcessEntry,
    Relation,
    Role,
    ScheduleSlot,
    SelfTrait,
)

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);

CREATE TABLE IF NOT EXISTS roles (
    id TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    persona_json TEXT DEFAULT '{}',
    version INTEGER DEFAULT 1,
    created_at INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    platform TEXT DEFAULT '',
    user_id TEXT DEFAULT '',
    nickname TEXT DEFAULT '',
    tz TEXT DEFAULT '',
    first_seen INTEGER DEFAULT 0,
    last_seen INTEGER DEFAULT 0,
    flags TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS relations (
    role_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    affinity REAL DEFAULT 0,
    trust REAL DEFAULT 0,
    intimacy REAL DEFAULT 0,
    libido REAL DEFAULT 0,
    aggression REAL DEFAULT 0,
    mood REAL DEFAULT 0,
    energy REAL DEFAULT 0,
    social_energy REAL DEFAULT 0,
    lewdness REAL DEFAULT 0,
    depravity REAL DEFAULT 0,
    relation_stage TEXT DEFAULT '陌生',
    last_talk_at INTEGER DEFAULT 0,
    last_proactive_at INTEGER DEFAULT 0,
    no_reply_streak INTEGER DEFAULT 0,
    cooling_until INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0,
    PRIMARY KEY (role_id, user_id)
);

CREATE TABLE IF NOT EXISTS relation_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    target TEXT DEFAULT '',
    strength REAL DEFAULT 0,
    evidence TEXT DEFAULT '',
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    scope TEXT DEFAULT '',
    kind TEXT DEFAULT 'fact',
    content TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    importance REAL DEFAULT 0.3,
    confidence REAL DEFAULT 0.5,
    durability TEXT DEFAULT 'normal',
    salience REAL DEFAULT 0.3,
    source TEXT DEFAULT '',
    evidence TEXT DEFAULT '',
    occurred_at INTEGER DEFAULT 0,
    created_at INTEGER DEFAULT 0,
    last_recalled_at INTEGER DEFAULT 0,
    recall_count INTEGER DEFAULT 0,
    reinforcement REAL DEFAULT 0,
    status TEXT DEFAULT 'active',
    fingerprint TEXT UNIQUE,
    supersedes_id INTEGER DEFAULT 0,
    meta_json TEXT DEFAULT '{}',
    origin_umo TEXT DEFAULT '',
    origin_channel TEXT DEFAULT '',
    origin_peer_id TEXT DEFAULT '',
    origin_platform TEXT DEFAULT '',
    audience TEXT DEFAULT 'group',
    subject_user_id TEXT DEFAULT '',
    sensitivity TEXT DEFAULT 'normal',
    cross_scene_safe INTEGER DEFAULT 0,
    canonical_key TEXT DEFAULT '',
    merged_count INTEGER DEFAULT 0,
    evidence_event_ids TEXT DEFAULT '[]',
    last_seen_at INTEGER DEFAULT 0,
    archived_at INTEGER DEFAULT 0,
    valid_from INTEGER DEFAULT 0,
    valid_to INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS memory_assertions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    statement TEXT DEFAULT '',
    confidence REAL DEFAULT 0.5,
    evidence TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    updated_at INTEGER DEFAULT 0,
    kind TEXT DEFAULT 'fact',
    sensitivity TEXT DEFAULT 'normal',
    last_seen_at INTEGER DEFAULT 0,
    meta_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    scope TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    text TEXT DEFAULT '',
    ts INTEGER DEFAULT 0,
    meta_json TEXT DEFAULT '{}',
    channel TEXT DEFAULT '',
    peer_id TEXT DEFAULT '',
    msg_id TEXT DEFAULT '',
    sender_name TEXT DEFAULT '',
    is_bot INTEGER DEFAULT 0,
    summarized_at INTEGER DEFAULT 0,
    summary_id INTEGER DEFAULT 0,
    imported INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    from_ts INTEGER DEFAULT 0,
    to_ts INTEGER DEFAULT 0,
    text TEXT DEFAULT '',
    assertions_json TEXT DEFAULT '[]',
    tokens INTEGER DEFAULT 0,
    model TEXT DEFAULT '',
    created_at INTEGER DEFAULT 0,
    umo TEXT DEFAULT '',
    channel TEXT DEFAULT '',
    peer_id TEXT DEFAULT '',
    event_count INTEGER DEFAULT 0,
    self_experience TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS core_memory_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    label TEXT DEFAULT '',
    content TEXT DEFAULT '',
    salience REAL DEFAULT 0.5,
    updated_at INTEGER DEFAULT 0,
    pinned INTEGER DEFAULT 0,
    sensitivity TEXT DEFAULT 'normal',
    meta_json TEXT DEFAULT '{}',
    created_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS persona_cards (
    role_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    imprint TEXT DEFAULT '',
    traits_json TEXT DEFAULT '[]',
    weight REAL DEFAULT 1,
    updated_at INTEGER DEFAULT 0,
    sensitivity TEXT DEFAULT 'normal',
    meta_json TEXT DEFAULT '{}',
    created_at INTEGER DEFAULT 0,
    PRIMARY KEY (role_id, user_id)
);

CREATE TABLE IF NOT EXISTS portrait (
    role_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    summary TEXT DEFAULT '',
    confidence REAL DEFAULT 0,
    evidence_count INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0,
    sensitivity TEXT DEFAULT 'normal',
    meta_json TEXT DEFAULT '{}',
    PRIMARY KEY (role_id, user_id)
);

CREATE TABLE IF NOT EXISTS open_loops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    topic TEXT DEFAULT '',
    kind TEXT DEFAULT 'topic',
    due_at INTEGER DEFAULT 0,
    status TEXT DEFAULT 'open',
    source_event_id INTEGER DEFAULT 0,
    created_at INTEGER DEFAULT 0,
    resolved_at INTEGER DEFAULT 0,
    audience TEXT DEFAULT 'group',
    subject_user_id TEXT DEFAULT '',
    sensitivity TEXT DEFAULT 'normal',
    cross_scene_safe INTEGER DEFAULT 0,
    origin_umo TEXT DEFAULT '',
    origin_channel TEXT DEFAULT '',
    origin_peer_id TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mood_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    delta REAL DEFAULT 0,
    reason TEXT DEFAULT '',
    ts INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS schedule_slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    start_ts INTEGER NOT NULL,
    end_ts INTEGER NOT NULL,
    activity TEXT DEFAULT '',
    place TEXT DEFAULT '',
    status TEXT DEFAULT 'planned',
    meta_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS process_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    activity TEXT DEFAULT '',
    started_at INTEGER DEFAULT 0,
    ended_at INTEGER DEFAULT 0,
    meta_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS self_model (
    role_id TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    trait TEXT NOT NULL,
    confidence REAL DEFAULT 0.5,
    evidence_count INTEGER DEFAULT 1,
    first_seen INTEGER DEFAULT 0,
    last_seen INTEGER DEFAULT 0,
    PRIMARY KEY (role_id, user_id, trait)
);

CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    text TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    created_at INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    text TEXT DEFAULT '',
    status TEXT DEFAULT 'open',
    created_at INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS jargon (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    scope TEXT DEFAULT '',
    term TEXT DEFAULT '',
    meaning TEXT DEFAULT '',
    count INTEGER DEFAULT 1,
    updated_at INTEGER DEFAULT 0,
    UNIQUE (role_id, scope, term)
);

CREATE TABLE IF NOT EXISTS style_prefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    scope TEXT DEFAULT '',
    term TEXT DEFAULT '',
    meaning TEXT DEFAULT '',
    count INTEGER DEFAULT 1,
    updated_at INTEGER DEFAULT 0,
    UNIQUE (role_id, scope, term)
);

CREATE TABLE IF NOT EXISTS proactive_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    umo TEXT NOT NULL,
    user_id TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    intent TEXT DEFAULT '',
    text TEXT DEFAULT '',
    state TEXT DEFAULT 'pending',
    idempotency_key TEXT UNIQUE,
    created_at INTEGER DEFAULT 0,
    sent_at INTEGER DEFAULT 0,
    error TEXT DEFAULT '',
    meta_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS proactive_budget (
    umo TEXT PRIMARY KEY,
    hour_key TEXT DEFAULT '',
    day_key TEXT DEFAULT '',
    count INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS proactive_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    umo TEXT NOT NULL,
    kind TEXT DEFAULT '',
    payload_json TEXT DEFAULT '{}',
    due_at INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS group_state (
    umo TEXT PRIMARY KEY,
    last_message_at INTEGER DEFAULT 0,
    last_bot_at INTEGER DEFAULT 0,
    flow_until INTEGER DEFAULT 0,
    ignored_streak INTEGER DEFAULT 0,
    topic_last_at INTEGER DEFAULT 0,
    icebreak_last_at INTEGER DEFAULT 0,
    meta_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS injection_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    umo TEXT DEFAULT '',
    ts INTEGER DEFAULT 0,
    blocks_json TEXT DEFAULT '[]',
    tokens INTEGER DEFAULT 0,
    mode TEXT DEFAULT '',
    role_id TEXT DEFAULT '',
    channel TEXT DEFAULT '',
    memory_ids_json TEXT DEFAULT '[]',
    rejected_json TEXT DEFAULT '[]',
    scope_summary TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS memory_sessions (
    memory_id INTEGER NOT NULL,
    role_id TEXT DEFAULT '',
    umo TEXT NOT NULL,
    channel TEXT DEFAULT '',
    peer_id TEXT DEFAULT '',
    via TEXT DEFAULT 'said',
    seen_count INTEGER DEFAULT 1,
    first_seen_at INTEGER DEFAULT 0,
    last_seen_at INTEGER DEFAULT 0,
    PRIMARY KEY (memory_id, umo)
);

CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id INTEGER PRIMARY KEY,
    role_id TEXT DEFAULT '',
    model TEXT DEFAULT '',
    dim INTEGER DEFAULT 0,
    vector TEXT DEFAULT '[]',
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS memory_people (
    role_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    nickname TEXT DEFAULT '',
    platform TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    facts_json TEXT DEFAULT '[]',
    sensitivity TEXT DEFAULT 'normal',
    confidence REAL DEFAULT 0.0,
    evidence_count INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0,
    PRIMARY KEY (role_id, user_id)
);

CREATE TABLE IF NOT EXISTS memory_groups (
    role_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    members_json TEXT DEFAULT '{}',
    updated_at INTEGER DEFAULT 0,
    PRIMARY KEY (role_id, group_id)
);

CREATE TABLE IF NOT EXISTS memory_acl_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT DEFAULT '',
    when_channel TEXT DEFAULT '',
    when_umo TEXT DEFAULT '',
    target_audience TEXT DEFAULT '',
    effect TEXT DEFAULT 'allow',
    priority INTEGER DEFAULT 0,
    created_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS knowledge_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT DEFAULT 'entity',
    weight REAL DEFAULT 1.0,
    created_at INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0,
    UNIQUE(role_id, name)
);

CREATE TABLE IF NOT EXISTS knowledge_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    relation TEXT NOT NULL,
    object TEXT NOT NULL,
    weight REAL DEFAULT 1.0,
    created_at INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0,
    UNIQUE(role_id, subject, relation, object)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER DEFAULT 0,
    actor TEXT DEFAULT '',
    action TEXT DEFAULT '',
    detail TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_events_lookup ON events (role_id, user_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts);
CREATE INDEX IF NOT EXISTS idx_mood_log_lookup ON mood_log (role_id, user_id, ts);
CREATE INDEX IF NOT EXISTS idx_schedule_lookup ON schedule_slots (role_id, start_ts, end_ts);
CREATE INDEX IF NOT EXISTS idx_memories_lookup ON memories (role_id, user_id, status);
CREATE INDEX IF NOT EXISTS idx_injection_ts ON injection_log (ts);
CREATE INDEX IF NOT EXISTS idx_memories_audience ON memories (role_id, audience, status);
CREATE INDEX IF NOT EXISTS idx_memories_canonical ON memories (role_id, canonical_key);
CREATE INDEX IF NOT EXISTS idx_memory_sessions_umo ON memory_sessions (umo, memory_id);
CREATE INDEX IF NOT EXISTS idx_events_scope ON events (scope, ts);
"""

_FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content, content='memories', content_rowid='id', tokenize='unicode61'
);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    tokens, tokenize='unicode61'
);
"""


class Database:
    """单连接 + 可重入锁的 SQLite 封装（WAL）。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self.fts_enabled = False
        self.connect()
        self.init_schema()

    # ------------------------------------------------------------------ 连接
    def connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("PRAGMA busy_timeout=15000")
        except Exception as exc:  # pragma: no cover
            logger.warning("SQLite PRAGMA 设置失败: %s", exc)
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                except Exception:
                    pass
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        with self._lock:
            try:
                yield conn
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        conn = self.connect()
        with self._lock:
            cur = conn.execute(sql, tuple(params))
            conn.commit()
            return cur

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        conn = self.connect()
        with self._lock:
            cur = conn.execute(sql, tuple(params))
            return cur.fetchall()

    def _one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        rows = self._query(sql, params)
        return rows[0] if rows else None

    # ------------------------------------------------------------------ 初始化
    def _table_columns(self, conn: sqlite3.Connection, table: str) -> set[str]:
        try:
            return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        except Exception:
            return set()

    def _migrate_v2(self, conn: sqlite3.Connection) -> None:
        """schema v1 → v2：补齐 M2 记忆字段（幂等；已有列跳过）。"""
        additions: dict[str, list[tuple[str, str]]] = {
            "memories": [
                ("origin_umo", "TEXT DEFAULT ''"),
                ("origin_channel", "TEXT DEFAULT ''"),
                ("origin_peer_id", "TEXT DEFAULT ''"),
                ("origin_platform", "TEXT DEFAULT ''"),
                ("audience", "TEXT DEFAULT 'group'"),
                ("subject_user_id", "TEXT DEFAULT ''"),
                ("sensitivity", "TEXT DEFAULT 'normal'"),
                ("cross_scene_safe", "INTEGER DEFAULT 0"),
                ("canonical_key", "TEXT DEFAULT ''"),
                ("merged_count", "INTEGER DEFAULT 0"),
                ("evidence_event_ids", "TEXT DEFAULT '[]'"),
                ("last_seen_at", "INTEGER DEFAULT 0"),
                ("archived_at", "INTEGER DEFAULT 0"),
                ("valid_from", "INTEGER DEFAULT 0"),
                ("valid_to", "INTEGER DEFAULT 0"),
            ],
            "memory_assertions": [
                ("kind", "TEXT DEFAULT 'fact'"),
                ("sensitivity", "TEXT DEFAULT 'normal'"),
                ("last_seen_at", "INTEGER DEFAULT 0"),
                ("meta_json", "TEXT DEFAULT '{}'"),
            ],
            "events": [
                ("channel", "TEXT DEFAULT ''"),
                ("peer_id", "TEXT DEFAULT ''"),
                ("msg_id", "TEXT DEFAULT ''"),
                ("sender_name", "TEXT DEFAULT ''"),
                ("is_bot", "INTEGER DEFAULT 0"),
                ("summarized_at", "INTEGER DEFAULT 0"),
                ("summary_id", "INTEGER DEFAULT 0"),
                ("imported", "INTEGER DEFAULT 0"),
            ],
            "summaries": [
                ("umo", "TEXT DEFAULT ''"),
                ("channel", "TEXT DEFAULT ''"),
                ("peer_id", "TEXT DEFAULT ''"),
                ("event_count", "INTEGER DEFAULT 0"),
                ("self_experience", "TEXT DEFAULT ''"),
            ],
            "core_memory_blocks": [
                ("sensitivity", "TEXT DEFAULT 'normal'"),
                ("meta_json", "TEXT DEFAULT '{}'"),
                ("created_at", "INTEGER DEFAULT 0"),
            ],
            "persona_cards": [
                ("sensitivity", "TEXT DEFAULT 'normal'"),
                ("meta_json", "TEXT DEFAULT '{}'"),
                ("created_at", "INTEGER DEFAULT 0"),
            ],
            "portrait": [
                ("sensitivity", "TEXT DEFAULT 'normal'"),
                ("meta_json", "TEXT DEFAULT '{}'"),
            ],
            "open_loops": [
                ("audience", "TEXT DEFAULT 'group'"),
                ("subject_user_id", "TEXT DEFAULT ''"),
                ("sensitivity", "TEXT DEFAULT 'normal'"),
                ("cross_scene_safe", "INTEGER DEFAULT 0"),
                ("origin_umo", "TEXT DEFAULT ''"),
                ("origin_channel", "TEXT DEFAULT ''"),
                ("origin_peer_id", "TEXT DEFAULT ''"),
            ],
            "injection_log": [
                ("role_id", "TEXT DEFAULT ''"),
                ("channel", "TEXT DEFAULT ''"),
                ("memory_ids_json", "TEXT DEFAULT '[]'"),
                ("rejected_json", "TEXT DEFAULT '[]'"),
                ("scope_summary", "TEXT DEFAULT ''"),
            ],
            "users": [
                ("alias_json", "TEXT DEFAULT '[]'"),
                ("last_channel", "TEXT DEFAULT ''"),
            ],
        }
        for table, cols in additions.items():
            existing = self._table_columns(conn, table)
            if not existing:
                continue
            for name, ddl in cols:
                if name not in existing:
                    try:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                    except Exception as exc:  # pragma: no cover - 防御
                        logger.debug("迁移列 %s.%s 失败: %s", table, name, exc)

    def init_schema(self) -> None:
        with self.tx() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_v2(conn)
            try:
                conn.executescript(_FTS_SQL)
                self.fts_enabled = True
            except Exception:
                self.fts_enabled = False
            row = conn.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO meta(k, v) VALUES('schema_version', ?)",
                    (json.dumps(SCHEMA_VERSION),),
                )
            else:
                try:
                    current = int(json.loads(row["v"]))
                except Exception:
                    current = 0
                if current < SCHEMA_VERSION:
                    conn.execute(
                        "UPDATE meta SET v=? WHERE k='schema_version'",
                        (json.dumps(SCHEMA_VERSION),),
                    )
        self.set_meta("db_path", str(self.path))

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT v FROM meta WHERE k=?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["v"])
        except Exception:
            return row["v"]

    def set_meta(self, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def delete_meta(self, key: str) -> None:
        self._exec("DELETE FROM meta WHERE k=?", (key,))

    # ------------------------------------------------------------------ 角色
    def ensure_role(self, role_id: str, name: str = "", persona_json: str = "{}") -> Role:
        row = self.get_role(role_id)
        now = int(time.time())
        if row is None:
            self._exec(
                "INSERT INTO roles(id, name, persona_json, version, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                (role_id, name, persona_json, 1, now, now),
            )
            row = self.get_role(role_id)
        return row  # type: ignore[return-value]

    def get_role(self, role_id: str) -> Role | None:
        row = self._one("SELECT * FROM roles WHERE id=?", (role_id,))
        return Role.from_row(row) if row else None

    def update_role(self, role_id: str, name: str | None = None, persona_json: str | None = None) -> None:
        now = int(time.time())
        if name is not None and persona_json is not None:
            self._exec(
                "UPDATE roles SET name=?, persona_json=?, version=version+1, updated_at=? WHERE id=?",
                (name, persona_json, now, role_id),
            )
        elif name is not None:
            self._exec("UPDATE roles SET name=?, updated_at=? WHERE id=?", (name, now, role_id))
        elif persona_json is not None:
            self._exec(
                "UPDATE roles SET persona_json=?, version=version+1, updated_at=? WHERE id=?",
                (persona_json, now, role_id),
            )

    def list_roles(self) -> list[Role]:
        return [Role.from_row(r) for r in self._query("SELECT * FROM roles ORDER BY id")]

    def delete_role(self, role_id: str) -> bool:
        cur = self._exec("DELETE FROM roles WHERE id=?", (str(role_id),))
        return bool(cur.rowcount)

    def role_counts(self, role_id: str) -> dict[str, int]:
        """单个角色下的数据量（关系 / 事件 / 记忆），用于面板角色管理。"""
        rid = str(role_id)

        def _c(sql: str) -> int:
            row = self._one(sql, (rid,))
            return int(row["c"]) if row else 0

        return {
            "relations": _c("SELECT COUNT(*) AS c FROM relations WHERE role_id=?"),
            "events": _c("SELECT COUNT(*) AS c FROM events WHERE role_id=?"),
            "memories": _c("SELECT COUNT(*) AS c FROM memories WHERE role_id=?"),
            "memories_active": _c("SELECT COUNT(*) AS c FROM memories WHERE role_id=? AND status='active'"),
        }

    # ------------------------------------------------------------------ 角色 ID 迁移 / 清除
    def _role_scoped_tables(self) -> list[str]:
        """返回所有带 role_id 列的表（跳过 SQLite 内部表与 FTS 表）。"""
        try:
            rows = self._query("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        except Exception:
            return []
        out: list[str] = []
        for row in rows:
            name = str(row["name"])
            if name.startswith("sqlite_") or "_fts" in name:
                continue
            try:
                cols = {c["name"] for c in self._query(f"PRAGMA table_info({name})")}
            except Exception:
                continue
            if "role_id" in cols:
                out.append(name)
        return out

    @staticmethod
    def _swap_role_in_meta_key(key: str, old: str, new: str) -> str:
        """把 meta 键里作为独立段（`:` 或 `.` 分隔）出现的角色 ID 换成新值。"""
        if not old or old == new:
            return key
        pattern = re.compile(r"(^|[:.])" + re.escape(old) + r"(?=$|[:.])")
        return pattern.sub(lambda m: m.group(1) + new, key)

    def migrate_role_id(self, old_id: str, new_id: str) -> dict[str, Any]:
        """把旧角色 ID 下的全部角色数据（表 + meta 键）迁到新角色 ID。"""
        old, new = str(old_id), str(new_id)
        tables_moved: dict[str, int] = {}
        meta_moved = 0
        conn = self.connect()
        with self._lock:
            try:
                for table in self._role_scoped_tables():
                    cur = conn.execute(f"UPDATE {table} SET role_id=? WHERE role_id=?", (new, old))
                    if cur.rowcount:
                        tables_moved[table] = int(cur.rowcount)
                rows = conn.execute("SELECT k, v FROM meta").fetchall()
                for row in rows:
                    key = str(row["k"])
                    new_key = self._swap_role_in_meta_key(key, old, new)
                    if new_key == key:
                        continue
                    conn.execute("DELETE FROM meta WHERE k=?", (new_key,))
                    conn.execute("INSERT INTO meta(k, v) VALUES(?, ?)", (new_key, row["v"]))
                    conn.execute("DELETE FROM meta WHERE k=?", (key,))
                    meta_moved += 1
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
        return {"tables": tables_moved, "meta": meta_moved}

    def purge_role(self, role_id: str) -> dict[str, Any]:
        """删除某角色下的全部数据（表行 + meta 键 + FTS 行），用于强制删除角色。"""
        rid = str(role_id)
        deleted: dict[str, int] = {}
        conn = self.connect()
        with self._lock:
            try:
                mem_ids = [int(r["id"]) for r in conn.execute("SELECT id FROM memories WHERE role_id=?", (rid,)).fetchall()]
                if mem_ids:
                    placeholders = ",".join("?" for _ in mem_ids)
                    conn.execute(f"DELETE FROM memory_fts WHERE rowid IN ({placeholders})", tuple(mem_ids))
                    conn.execute(f"DELETE FROM memories_fts WHERE rowid IN ({placeholders})", tuple(mem_ids))
                for table in self._role_scoped_tables():
                    cur = conn.execute(f"DELETE FROM {table} WHERE role_id=?", (rid,))
                    if cur.rowcount:
                        deleted[table] = int(cur.rowcount)
                rows = conn.execute("SELECT k FROM meta").fetchall()
                for row in rows:
                    key = str(row["k"])
                    if self._swap_role_in_meta_key(key, rid, "\x00") != key:
                        conn.execute("DELETE FROM meta WHERE k=?", (key,))
                        deleted["meta"] = deleted.get("meta", 0) + 1
                conn.execute("DELETE FROM roles WHERE id=?", (rid,))
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
        return deleted

    # ------------------------------------------------------------------ 用户
    def ensure_user(self, platform: str, user_id: str, nickname: str = "") -> None:
        uid = f"{platform}:{user_id}"
        now = int(time.time())
        self._exec(
            "INSERT INTO users(id, platform, user_id, nickname, first_seen, last_seen) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET nickname=CASE WHEN excluded.nickname!='' THEN excluded.nickname ELSE users.nickname END, "
            "last_seen=excluded.last_seen",
            (uid, platform, str(user_id), nickname, now, now),
        )

    def get_user(self, platform: str, user_id: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM users WHERE id=?", (f"{platform}:{user_id}",))

    def touch_user(self, platform: str, user_id: str, nickname: str = "") -> None:
        self.ensure_user(platform, user_id, nickname)

    # ------------------------------------------------------------------ 关系
    def get_relation(self, role_id: str, user_id: str) -> Relation | None:
        row = self._one("SELECT * FROM relations WHERE role_id=? AND user_id=?", (role_id, str(user_id)))
        return Relation.from_row(row) if row else None

    def save_relation(self, rel: Relation) -> None:
        rel.updated_at = int(time.time())
        self._exec(
            """INSERT INTO relations(role_id, user_id, affinity, trust, intimacy, libido, aggression,
                   mood, energy, social_energy, lewdness, depravity, relation_stage,
                   last_talk_at, last_proactive_at, no_reply_streak, cooling_until, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(role_id, user_id) DO UPDATE SET
                   affinity=excluded.affinity, trust=excluded.trust, intimacy=excluded.intimacy,
                   libido=excluded.libido, aggression=excluded.aggression, mood=excluded.mood,
                   energy=excluded.energy, social_energy=excluded.social_energy,
                   lewdness=excluded.lewdness, depravity=excluded.depravity,
                   relation_stage=excluded.relation_stage, last_talk_at=excluded.last_talk_at,
                   last_proactive_at=excluded.last_proactive_at, no_reply_streak=excluded.no_reply_streak,
                   cooling_until=excluded.cooling_until, updated_at=excluded.updated_at""",
            (
                rel.role_id,
                str(rel.user_id),
                rel.affinity,
                rel.trust,
                rel.intimacy,
                rel.libido,
                rel.aggression,
                rel.mood,
                rel.energy,
                rel.social_energy,
                rel.lewdness,
                rel.depravity,
                rel.relation_stage,
                rel.last_talk_at,
                rel.last_proactive_at,
                rel.no_reply_streak,
                rel.cooling_until,
                rel.updated_at,
            ),
        )

    def list_relations(self, role_id: str) -> list[Relation]:
        rows = self._query("SELECT * FROM relations WHERE role_id=? ORDER BY affinity DESC", (role_id,))
        return [Relation.from_row(r) for r in rows]

    # ------------------------------------------------------------------ 事件
    def add_event(
        self,
        role_id: str,
        user_id: str,
        kind: str,
        text: str,
        scope: str = "",
        ts: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> int:
        cur = self._exec(
            "INSERT INTO events(role_id, user_id, scope, kind, text, ts, meta_json) VALUES(?,?,?,?,?,?,?)",
            (
                role_id,
                str(user_id),
                scope,
                kind,
                text or "",
                int(ts if ts is not None else time.time()),
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )
        return int(cur.lastrowid or 0)

    def recent_events(
        self,
        role_id: str,
        user_id: str,
        limit: int = 20,
        kinds: Iterable[str] | None = None,
        since_ts: int = 0,
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM events WHERE role_id=? AND user_id=? AND ts>=?"
        params: list[Any] = [role_id, str(user_id), int(since_ts)]
        if kinds:
            ks = list(kinds)
            sql += f" AND kind IN ({','.join('?' for _ in ks)})"
            params.extend(ks)
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(int(limit))
        return self._query(sql, params)

    def count_events(self, role_id: str, user_id: str, since_ts: int = 0, kinds: Iterable[str] | None = None) -> int:
        sql = "SELECT COUNT(*) AS c FROM events WHERE role_id=? AND user_id=? AND ts>=?"
        params: list[Any] = [role_id, str(user_id), int(since_ts)]
        if kinds:
            ks = list(kinds)
            sql += f" AND kind IN ({','.join('?' for _ in ks)})"
            params.extend(ks)
        row = self._one(sql, params)
        return int(row["c"]) if row else 0

    # ------------------------------------------------------------------ 情绪日志
    def add_mood_log(self, role_id: str, user_id: str, delta: float, reason: str = "", ts: int | None = None) -> int:
        cur = self._exec(
            "INSERT INTO mood_log(role_id, user_id, delta, reason, ts) VALUES(?,?,?,?,?)",
            (role_id, str(user_id), float(delta), reason or "", int(ts if ts is not None else time.time())),
        )
        return int(cur.lastrowid or 0)

    def recent_mood_logs(self, role_id: str, user_id: str, limit: int = 20) -> list[MoodLog]:
        rows = self._query(
            "SELECT * FROM mood_log WHERE role_id=? AND user_id=? ORDER BY ts DESC, id DESC LIMIT ?",
            (role_id, str(user_id), int(limit)),
        )
        return [MoodLog.from_row(r) for r in rows]

    # ------------------------------------------------------------------ 日程
    def replace_schedule(self, role_id: str, day_start: int, day_end: int, slots: list[dict[str, Any]]) -> int:
        with self.tx() as conn:
            conn.execute(
                "DELETE FROM schedule_slots WHERE role_id=? AND start_ts>=? AND start_ts<?",
                (role_id, int(day_start), int(day_end)),
            )
            n = 0
            for s in slots:
                conn.execute(
                    "INSERT INTO schedule_slots(role_id, start_ts, end_ts, activity, place, status, meta_json) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (
                        role_id,
                        int(s.get("start_ts", 0)),
                        int(s.get("end_ts", 0)),
                        s.get("activity", ""),
                        s.get("place", ""),
                        s.get("status", "planned"),
                        json.dumps(s.get("meta", {}), ensure_ascii=False),
                    ),
                )
                n += 1
        return n

    def schedule_slots(self, role_id: str, start_ts: int = 0, end_ts: int = 0) -> list[ScheduleSlot]:
        sql = "SELECT * FROM schedule_slots WHERE role_id=? AND start_ts>=? AND start_ts<? ORDER BY start_ts"
        rows = self._query(sql, (role_id, int(start_ts), int(end_ts) if end_ts else 10**12))
        return [ScheduleSlot.from_row(r) for r in rows]

    def current_slot(self, role_id: str, ts: int) -> ScheduleSlot | None:
        row = self._one(
            "SELECT * FROM schedule_slots WHERE role_id=? AND start_ts<=? AND end_ts>? "
            "ORDER BY start_ts DESC LIMIT 1",
            (role_id, int(ts), int(ts)),
        )
        return ScheduleSlot.from_row(row) if row else None

    def next_slot(self, role_id: str, ts: int) -> ScheduleSlot | None:
        row = self._one(
            "SELECT * FROM schedule_slots WHERE role_id=? AND start_ts>? ORDER BY start_ts ASC LIMIT 1",
            (role_id, int(ts)),
        )
        return ScheduleSlot.from_row(row) if row else None

    def clear_schedule(self, role_id: str, from_ts: int = 0) -> None:
        self._exec("DELETE FROM schedule_slots WHERE role_id=? AND start_ts>=?", (role_id, int(from_ts)))

    # ------------------------------------------------------------------ 过程日志
    def start_process(self, role_id: str, activity: str, ts: int | None = None, meta: dict[str, Any] | None = None) -> int:
        now = int(ts if ts is not None else time.time())
        with self.tx() as conn:
            conn.execute(
                "UPDATE process_log SET ended_at=? WHERE role_id=? AND ended_at=0",
                (now, role_id),
            )
            cur = conn.execute(
                "INSERT INTO process_log(role_id, activity, started_at, ended_at, meta_json) VALUES(?,?,?,0,?)",
                (role_id, activity, now, json.dumps(meta or {}, ensure_ascii=False)),
            )
            return int(cur.lastrowid or 0)

    def end_current_process(self, role_id: str, ts: int | None = None) -> None:
        self._exec(
            "UPDATE process_log SET ended_at=? WHERE role_id=? AND ended_at=0",
            (int(ts if ts is not None else time.time()), role_id),
        )

    def current_process(self, role_id: str) -> ProcessEntry | None:
        row = self._one(
            "SELECT * FROM process_log WHERE role_id=? AND ended_at=0 ORDER BY started_at DESC LIMIT 1",
            (role_id,),
        )
        return ProcessEntry.from_row(row) if row else None

    def recent_processes(self, role_id: str, limit: int = 20) -> list[ProcessEntry]:
        rows = self._query(
            "SELECT * FROM process_log WHERE role_id=? ORDER BY started_at DESC LIMIT ?",
            (role_id, int(limit)),
        )
        return [ProcessEntry.from_row(r) for r in rows]

    def prune_processes(self, role_id: str, keep: int = 20) -> None:
        rows = self._query(
            "SELECT id FROM process_log WHERE role_id=? ORDER BY started_at DESC, id DESC LIMIT -1 OFFSET ?",
            (role_id, int(keep)),
        )
        ids = [r["id"] for r in rows]
        if ids:
            with self.tx() as conn:
                conn.executemany("DELETE FROM process_log WHERE id=?", [(i,) for i in ids])

    # ------------------------------------------------------------------ 自我模型
    def upsert_trait(
        self,
        role_id: str,
        user_id: str,
        trait: str,
        confidence: float = 0.5,
        ts: int | None = None,
    ) -> None:
        now = int(ts if ts is not None else time.time())
        self._exec(
            """INSERT INTO self_model(role_id, user_id, trait, confidence, evidence_count, first_seen, last_seen)
               VALUES(?,?,?,?,1,?,?)
               ON CONFLICT(role_id, user_id, trait) DO UPDATE SET
                   confidence=excluded.confidence,
                   evidence_count=self_model.evidence_count+1,
                   last_seen=excluded.last_seen""",
            (role_id, str(user_id), trait, float(confidence), now, now),
        )

    def list_traits(self, role_id: str, user_id: str = "", limit: int = 20) -> list[SelfTrait]:
        rows = self._query(
            "SELECT * FROM self_model WHERE role_id=? AND user_id=? ORDER BY confidence DESC, evidence_count DESC LIMIT ?",
            (role_id, str(user_id), int(limit)),
        )
        return [SelfTrait.from_row(r) for r in rows]

    # ------------------------------------------------------------------ 目标 / 决策
    def add_goal(self, role_id: str, text: str) -> int:
        now = int(time.time())
        cur = self._exec(
            "INSERT INTO goals(role_id, text, status, created_at, updated_at) VALUES(?,?,'active',?,?)",
            (role_id, text, now, now),
        )
        return int(cur.lastrowid or 0)

    def list_goals(self, role_id: str, status: str = "active", limit: int = 20) -> list[Goal]:
        rows = self._query(
            "SELECT * FROM goals WHERE role_id=? AND status=? ORDER BY updated_at DESC LIMIT ?",
            (role_id, status, int(limit)),
        )
        return [Goal.from_row(r) for r in rows]

    def count_goals(self, role_id: str, status: str = "active") -> int:
        row = self._one("SELECT COUNT(*) AS c FROM goals WHERE role_id=? AND status=?", (role_id, status))
        return int(row["c"]) if row else 0

    def update_goal(self, goal_id: int, status: str) -> None:
        self._exec("UPDATE goals SET status=?, updated_at=? WHERE id=?", (status, int(time.time()), int(goal_id)))

    def add_decision(self, role_id: str, text: str) -> int:
        now = int(time.time())
        cur = self._exec(
            "INSERT INTO decisions(role_id, text, status, created_at, updated_at) VALUES(?,?,'open',?,?)",
            (role_id, text, now, now),
        )
        return int(cur.lastrowid or 0)

    def list_decisions(self, role_id: str, limit: int = 20) -> list[Decision]:
        rows = self._query(
            "SELECT * FROM decisions WHERE role_id=? ORDER BY updated_at DESC, id DESC LIMIT ?",
            (role_id, int(limit)),
        )
        return [Decision.from_row(r) for r in rows]

    def prune_decisions(self, role_id: str, max_items: int = 120) -> None:
        if max_items <= 0:
            return
        rows = self._query(
            "SELECT id FROM decisions WHERE role_id=? ORDER BY updated_at DESC, id DESC LIMIT -1 OFFSET ?",
            (role_id, int(max_items)),
        )
        ids = [r["id"] for r in rows]
        if ids:
            with self.tx() as conn:
                conn.executemany("DELETE FROM decisions WHERE id=?", [(i,) for i in ids])

    # ------------------------------------------------------------------ 黑话 / 表达偏好
    def record_term(self, table: str, role_id: str, scope: str, term: str, meaning: str = "") -> None:
        if table not in ("jargon", "style_prefs"):
            raise ValueError(table)
        term = (term or "").strip()
        if not term:
            return
        now = int(time.time())
        self._exec(
            f"""INSERT INTO {table}(role_id, scope, term, meaning, count, updated_at)
                VALUES(?,?,?,?,1,?)
                ON CONFLICT(role_id, scope, term) DO UPDATE SET
                    count={table}.count+1,
                    meaning=CASE WHEN excluded.meaning!='' THEN excluded.meaning ELSE {table}.meaning END,
                    updated_at=excluded.updated_at""",
            (role_id, scope, term, meaning, now),
        )

    def list_terms(self, table: str, role_id: str, scope: str = "", min_count: int = 1, limit: int = 20) -> list[JargonTerm]:
        if table not in ("jargon", "style_prefs"):
            raise ValueError(table)
        sql = f"SELECT * FROM {table} WHERE role_id=? AND count>=?"
        params: list[Any] = [role_id, int(min_count)]
        if scope:
            sql += " AND scope=?"
            params.append(scope)
        sql += " ORDER BY count DESC, updated_at DESC LIMIT ?"
        params.append(int(limit))
        rows = self._query(sql, params)
        return [JargonTerm.from_row(r) for r in rows]

    # ------------------------------------------------------------------ 注入日志
    def add_injection_log(self, umo: str, blocks: list[dict[str, Any]], tokens: int, mode: str = "") -> int:
        cur = self._exec(
            "INSERT INTO injection_log(umo, ts, blocks_json, tokens, mode) VALUES(?,?,?,?,?)",
            (umo, int(time.time()), json.dumps(blocks, ensure_ascii=False), int(tokens), mode),
        )
        return int(cur.lastrowid or 0)

    def recent_injection_logs(self, umo: str = "", limit: int = 5) -> list[sqlite3.Row]:
        if umo:
            return self._query(
                "SELECT * FROM injection_log WHERE umo=? ORDER BY ts DESC, id DESC LIMIT ?",
                (umo, int(limit)),
            )
        return self._query("SELECT * FROM injection_log ORDER BY ts DESC, id DESC LIMIT ?", (int(limit),))

    # ------------------------------------------------------------------ 审计
    def add_audit(self, actor: str, action: str, detail: str = "") -> None:
        self._exec(
            "INSERT INTO audit_log(ts, actor, action, detail) VALUES(?,?,?,?)",
            (int(time.time()), actor, action, detail),
        )

    def recent_audit(self, limit: int = 20) -> list[sqlite3.Row]:
        return self._query("SELECT * FROM audit_log ORDER BY ts DESC, id DESC LIMIT ?", (int(limit),))

    # ------------------------------------------------------------------ 主动消息预算（M3 使用，M1 预留）
    def get_budget(self, umo: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM proactive_budget WHERE umo=?", (umo,))

    def set_budget(self, umo: str, hour_key: str, day_key: str, count: int) -> None:
        self._exec(
            "INSERT INTO proactive_budget(umo, hour_key, day_key, count, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(umo) DO UPDATE SET hour_key=excluded.hour_key, day_key=excluded.day_key, "
            "count=excluded.count, updated_at=excluded.updated_at",
            (umo, hour_key, day_key, int(count), int(time.time())),
        )

    # ------------------------------------------------------------------ 主动消息账本 / 候选 / 群状态（M3）
    def add_ledger(
        self,
        umo: str,
        *,
        user_id: str = "",
        kind: str = "",
        intent: str = "",
        text: str = "",
        state: str = "pending",
        idempotency_key: str = "",
        meta: dict[str, Any] | None = None,
        ts: int | None = None,
    ) -> int:
        """写入一条主动消息账本记录，返回 id；同 idempotency_key 已存在时返回 0。"""
        now = int(ts if ts is not None else time.time())
        try:
            cur = self._exec(
                "INSERT INTO proactive_ledger(umo, user_id, kind, intent, text, state, idempotency_key, created_at, meta_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    umo,
                    user_id,
                    kind,
                    intent,
                    text[:2000],
                    state,
                    idempotency_key or None,
                    now,
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid or 0)
        except sqlite3.IntegrityError:
            return 0

    def update_ledger(
        self,
        ledger_id: int,
        *,
        state: str | None = None,
        text: str | None = None,
        error: str | None = None,
        sent_at: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if state is not None:
            sets.append("state=?")
            params.append(state)
        if text is not None:
            sets.append("text=?")
            params.append(text[:2000])
        if error is not None:
            sets.append("error=?")
            params.append(error[:500])
        if sent_at is not None:
            sets.append("sent_at=?")
            params.append(int(sent_at))
        if meta is not None:
            sets.append("meta_json=?")
            params.append(json.dumps(meta, ensure_ascii=False))
        if not sets:
            return
        params.append(int(ledger_id))
        self._exec(f"UPDATE proactive_ledger SET {', '.join(sets)} WHERE id=?", params)

    def get_ledger(self, ledger_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM proactive_ledger WHERE id=?", (int(ledger_id),))

    def find_ledger_by_key(self, idempotency_key: str) -> sqlite3.Row | None:
        if not idempotency_key:
            return None
        return self._one("SELECT * FROM proactive_ledger WHERE idempotency_key=?", (idempotency_key,))

    def recent_ledger(
        self,
        umo: str = "",
        *,
        limit: int = 20,
        states: Iterable[str] | None = None,
        since_ts: int = 0,
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM proactive_ledger WHERE 1=1"
        params: list[Any] = []
        if umo:
            sql += " AND umo=?"
            params.append(umo)
        if states:
            st = list(states)
            if st:
                sql += " AND state IN (" + ",".join("?" for _ in st) + ")"
                params.extend(st)
        if since_ts:
            sql += " AND created_at>=?"
            params.append(int(since_ts))
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        return self._query(sql, params)

    def count_ledger(
        self,
        umo: str = "",
        *,
        since_ts: int = 0,
        states: Iterable[str] | None = None,
    ) -> int:
        sql = "SELECT COUNT(*) AS c FROM proactive_ledger WHERE 1=1"
        params: list[Any] = []
        if umo:
            sql += " AND umo=?"
            params.append(umo)
        if since_ts:
            sql += " AND created_at>=?"
            params.append(int(since_ts))
        if states:
            st = list(states)
            if st:
                sql += " AND state IN (" + ",".join("?" for _ in st) + ")"
                params.extend(st)
        row = self._one(sql, params)
        return int(row["c"]) if row else 0

    def failed_ledger_count(self, since_ts: int = 0) -> int:
        return self.count_ledger("", since_ts=since_ts, states=("failed", "unknown"))

    def add_candidate(
        self,
        umo: str,
        *,
        kind: str = "",
        payload: dict[str, Any] | None = None,
        due_at: int = 0,
        status: str = "pending",
    ) -> int:
        cur = self._exec(
            "INSERT INTO proactive_candidates(umo, kind, payload_json, due_at, status) VALUES(?,?,?,?,?)",
            (umo, kind, json.dumps(payload or {}, ensure_ascii=False), int(due_at), status),
        )
        return int(cur.lastrowid or 0)

    def list_candidates(self, umo: str = "", status: str = "pending", limit: int = 50) -> list[sqlite3.Row]:
        if umo:
            return self._query(
                "SELECT * FROM proactive_candidates WHERE umo=? AND status=? ORDER BY due_at ASC, id ASC LIMIT ?",
                (umo, status, int(limit)),
            )
        return self._query(
            "SELECT * FROM proactive_candidates WHERE status=? ORDER BY due_at ASC, id ASC LIMIT ?",
            (status, int(limit)),
        )

    def update_candidate(self, candidate_id: int, status: str) -> None:
        self._exec("UPDATE proactive_candidates SET status=? WHERE id=?", (status, int(candidate_id)))

    def get_group_state(self, umo: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM group_state WHERE umo=?", (umo,))

    def save_group_state(self, umo: str, **fields: Any) -> None:
        row = self.get_group_state(umo)
        if row is None:
            self._exec(
                "INSERT INTO group_state(umo, last_message_at, last_bot_at, flow_until, ignored_streak, "
                "topic_last_at, icebreak_last_at, meta_json) VALUES(?,?,?,?,?,?,?,?)",
                (
                    umo,
                    int(fields.get("last_message_at", 0)),
                    int(fields.get("last_bot_at", 0)),
                    int(fields.get("flow_until", 0)),
                    int(fields.get("ignored_streak", 0)),
                    int(fields.get("topic_last_at", 0)),
                    int(fields.get("icebreak_last_at", 0)),
                    json.dumps(fields.get("meta", {}), ensure_ascii=False),
                ),
            )
            return
        sets: list[str] = []
        params: list[Any] = []
        for col in (
            "last_message_at",
            "last_bot_at",
            "flow_until",
            "ignored_streak",
            "topic_last_at",
            "icebreak_last_at",
        ):
            if col in fields:
                sets.append(f"{col}=?")
                params.append(int(fields[col]))
        if "meta" in fields:
            sets.append("meta_json=?")
            params.append(json.dumps(fields["meta"], ensure_ascii=False))
        if not sets:
            return
        params.append(umo)
        self._exec(f"UPDATE group_state SET {', '.join(sets)} WHERE umo=?", params)

    def list_group_states(self, limit: int = 100) -> list[sqlite3.Row]:
        return self._query("SELECT * FROM group_state ORDER BY last_message_at DESC LIMIT ?", (int(limit),))

    # ------------------------------------------------------------------ 维护
    def checkpoint(self) -> None:
        try:
            self._exec("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as exc:  # pragma: no cover
            logger.debug("WAL checkpoint 失败: %s", exc)

    def integrity_check(self) -> bool:
        try:
            row = self._one("PRAGMA integrity_check")
            return bool(row and str(row[0]).lower() == "ok")
        except Exception:
            return False

    def backup(self, dest: str | Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            conn = self.connect()
            conn.commit()
            target = sqlite3.connect(str(dest))
            try:
                conn.backup(target)
            finally:
                target.close()
        return dest

    def stats(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for table in (
            "roles",
            "users",
            "relations",
            "events",
            "schedule_slots",
            "process_log",
            "self_model",
            "goals",
            "decisions",
            "jargon",
            "style_prefs",
            "injection_log",
            "audit_log",
        ):
            try:
                row = self._one(f"SELECT COUNT(*) AS c FROM {table}")
                out[table] = int(row["c"]) if row else 0
            except Exception:
                out[table] = 0
        try:
            out["size_bytes"] = self.path.stat().st_size if self.path.exists() else 0
        except Exception:
            out["size_bytes"] = 0
        return out

    def purge_older_than(self, days: int) -> int:
        """按保留期清理事件/注入日志/审计（M1 基础实现）。"""
        if days <= 0:
            return 0
        cutoff = int(time.time()) - int(days) * 86400
        removed = 0
        with self.tx() as conn:
            for table, col in (
                ("events", "ts"),
                ("mood_log", "ts"),
                ("injection_log", "ts"),
                ("audit_log", "ts"),
            ):
                cur = conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (cutoff,))
                removed += cur.rowcount or 0
        return removed

    def copy_from(self, src: str | Path) -> None:
        """用备份文件覆盖当前数据库（恢复）。"""
        src = Path(src)
        if not src.exists():
            raise FileNotFoundError(str(src))
        self.close()
        shutil.copy2(str(src), str(self.path))
        for suffix in ("-wal", "-shm"):
            side = Path(str(self.path) + suffix)
            if side.exists():
                side.unlink()
        self.connect()
        self.init_schema()
