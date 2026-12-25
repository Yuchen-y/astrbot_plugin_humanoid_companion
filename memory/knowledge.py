"""知识图谱最小实现（默认关闭，不影响主流程）。

对应 docs/M2_MEMORY.md §10 决策 10：M2 只保留默认关的最小实现。
- 节点/边存在 `knowledge_nodes` / `knowledge_edges` 两张表；
- 从断言中抽取简单三元组（`X 喜欢 Y` 等），否则记成 `user_id -记得-> 断言`；
- 仅在 `knowledge_graph_enabled=true` 时注入（最低优先级块 `memory_kg`）。
"""

from __future__ import annotations

import re
from typing import Any

from ..core.textutil import truncate
from .audience import cfg_flag, cfg_int

# 简单三元组：主语 + 关系词 + 宾语
TRIPLE_RE = re.compile(
    r"^(?P<s>[^，。,.!?！？\s]{1,12}?)"
    r"(?P<r>喜欢|爱吃|爱喝|讨厌|养了|养着|住在|在|是|叫|有)"
    r"(?P<o>[^，。,.!?！？]{1,24})$"
)
MAX_LABEL = 40


def _clean(text: Any, limit: int = MAX_LABEL) -> str:
    return truncate(str(text or "").strip(), limit).strip()


class KnowledgeGraph:
    """最小知识图谱：节点 + 有向边；所有写操作受开关控制。"""

    def __init__(self, config: Any, db: Any, clock: Any, store: Any = None) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store

    # ------------------------------------------------------------------ 开关
    def enabled(self) -> bool:
        return bool(cfg_flag(self.config, "knowledge_graph_enabled", False)) and bool(
            cfg_flag(self.config, "memory_enabled", True)
        )

    def now(self) -> int:
        return int(self.clock.ts())

    def max_nodes(self) -> int:
        return max(10, cfg_int(self.config, "knowledge_graph_max_nodes", 200))

    def inject_limit(self) -> int:
        return max(0, cfg_int(self.config, "knowledge_graph_inject_limit", 3))

    # ------------------------------------------------------------------ 写入
    def upsert_node(self, role_id: str, name: str, *, kind: str = "entity", weight: float = 1.0) -> int:
        label = _clean(name)
        if not label:
            return 0
        t = self.now()
        try:
            self.db._exec(
                """INSERT INTO knowledge_nodes(role_id, name, kind, weight, created_at, updated_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(role_id, name) DO UPDATE SET
                       weight = MAX(weight, excluded.weight), updated_at = excluded.updated_at""",
                (role_id, label, kind, float(weight), t, t),
            )
            row = self.db._one(
                "SELECT id FROM knowledge_nodes WHERE role_id=? AND name=?", (role_id, label)
            )
            return int(row["id"]) if row is not None else 0
        except Exception:
            return 0

    def ingest(
        self,
        role_id: str,
        subject: str,
        relation: str,
        obj: str,
        *,
        weight: float = 1.0,
        ts: int | None = None,
    ) -> int:
        """写入一条三元组（节点自动创建，重复边累加权重）。"""
        if not self.enabled():
            return 0
        s = _clean(subject)
        r = _clean(relation, 20)
        o = _clean(obj)
        if not s or not r or not o:
            return 0
        t = int(ts if ts is not None else self.now())
        self.upsert_node(role_id, s, weight=weight)
        self.upsert_node(role_id, o, weight=weight)
        try:
            self.db._exec(
                """INSERT INTO knowledge_edges(role_id, subject, relation, object, weight, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(role_id, subject, relation, object) DO UPDATE SET
                       weight = weight + excluded.weight, updated_at = excluded.updated_at""",
                (role_id, s, r, o, float(weight), t, t),
            )
            row = self.db._one(
                "SELECT id FROM knowledge_edges WHERE role_id=? AND subject=? AND relation=? AND object=?",
                (role_id, s, r, o),
            )
            self._enforce_limit(role_id)
            return int(row["id"]) if row is not None else 0
        except Exception:
            return 0

    def extract_from_assertions(self, role_id: str, *, limit: int = 50, now: int | None = None) -> int:
        """从最近断言中抽取三元组（开关关闭时直接返回 0）。"""
        if not self.enabled() or self.store is None:
            return 0
        t = int(now if now is not None else self.now())
        added = 0
        try:
            rows = self.store.list_assertions(role_id, limit=limit)
        except Exception:
            return 0
        for row in rows:
            stmt = str(getattr(row, "statement", "") or "").strip()
            if not stmt:
                continue
            m = TRIPLE_RE.match(stmt)
            if m:
                s, r, o = m.group("s"), m.group("r"), m.group("o")
            else:
                s = str(getattr(row, "user_id", "") or "对方")
                r = "记得"
                o = stmt
            if self.ingest(role_id, s, r, o, weight=1.0, ts=t):
                added += 1
        return added

    def _enforce_limit(self, role_id: str) -> None:
        limit = self.max_nodes()
        try:
            rows = self.db._query(
                "SELECT id FROM knowledge_nodes WHERE role_id=? ORDER BY weight DESC, updated_at DESC, id DESC",
                (role_id,),
            )
            if len(rows) <= limit:
                return
            keep = {int(r["id"]) for r in rows[:limit]}
            drop = [int(r["id"]) for r in rows[limit:] if int(r["id"]) not in keep]
            for nid in drop:
                self.db._exec("DELETE FROM knowledge_nodes WHERE id=?", (nid,))
            names = {str(r["name"]) for r in rows[:limit]}
            # 清理引用了被删节点的边
            for edge in self.db._query(
                "SELECT id, subject, object FROM knowledge_edges WHERE role_id=?", (role_id,)
            ):
                if str(edge["subject"]) not in names or str(edge["object"]) not in names:
                    self.db._exec("DELETE FROM knowledge_edges WHERE id=?", (int(edge["id"]),))
        except Exception:
            pass

    # ------------------------------------------------------------------ 读取
    def nodes(self, role_id: str, *, limit: int = 50) -> list[Any]:
        try:
            return self.db._query(
                "SELECT * FROM knowledge_nodes WHERE role_id=? ORDER BY weight DESC, updated_at DESC, id DESC LIMIT ?",
                (role_id, max(1, int(limit))),
            )
        except Exception:
            return []

    def edges(self, role_id: str, *, limit: int = 50) -> list[Any]:
        try:
            return self.db._query(
                "SELECT * FROM knowledge_edges WHERE role_id=? ORDER BY weight DESC, updated_at DESC, id DESC LIMIT ?",
                (role_id, max(1, int(limit))),
            )
        except Exception:
            return []

    def neighbors(self, role_id: str, subject: str, *, limit: int = 10) -> list[Any]:
        s = _clean(subject)
        if not s:
            return []
        try:
            return self.db._query(
                """SELECT * FROM knowledge_edges
                   WHERE role_id=? AND (subject=? OR object=?)
                   ORDER BY weight DESC, updated_at DESC, id DESC LIMIT ?""",
                (role_id, s, s, max(1, int(limit))),
            )
        except Exception:
            return []

    def delete_edge(self, role_id: str, edge_id: int) -> bool:
        if not self.enabled():
            return False
        try:
            self.db._exec("DELETE FROM knowledge_edges WHERE id=? AND role_id=?", (int(edge_id), role_id))
            return True
        except Exception:
            return False

    def clear(self, role_id: str) -> bool:
        if not self.enabled():
            return False
        try:
            self.db._exec("DELETE FROM knowledge_edges WHERE role_id=?", (role_id,))
            self.db._exec("DELETE FROM knowledge_nodes WHERE role_id=?", (role_id,))
            return True
        except Exception:
            return False

    def counts(self, role_id: str = "") -> dict[str, int]:
        out = {"kg_nodes": 0, "kg_edges": 0}
        try:
            if role_id:
                n = self.db._one("SELECT COUNT(*) AS c FROM knowledge_nodes WHERE role_id=?", (role_id,))
                e = self.db._one("SELECT COUNT(*) AS c FROM knowledge_edges WHERE role_id=?", (role_id,))
            else:
                n = self.db._one("SELECT COUNT(*) AS c FROM knowledge_nodes")
                e = self.db._one("SELECT COUNT(*) AS c FROM knowledge_edges")
            out["kg_nodes"] = int(n["c"]) if n is not None else 0
            out["kg_edges"] = int(e["c"]) if e is not None else 0
        except Exception:
            pass
        return out

    def render(self, role_id: str, *, limit: int | None = None) -> str:
        """渲染成注入文本；开关关闭或没有边时返回空串。"""
        if not self.enabled():
            return ""
        lim = self.inject_limit() if limit is None else max(0, int(limit))
        if lim <= 0:
            return ""
        rows = self.edges(role_id, limit=lim)
        if not rows:
            return ""
        parts: list[str] = []
        for row in rows:
            s = str(row["subject"] or "")
            r = str(row["relation"] or "")
            o = str(row["object"] or "")
            if s and r and o:
                parts.append(f"{s}{r}{o}")
        if not parts:
            return ""
        return "；".join(parts) + "。"
