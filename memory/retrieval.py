"""记忆检索：关键词(FTS) + 向量 + 重排 + MMR，带可解释打分。

对应 docs/M2_MEMORY.md §3.5。任何一步失败都降级到纯关键词，不阻塞主链路。
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..core.textutil import normalize, similarity
from .audience import (
    RecallContext,
    cfg_flag,
    cfg_float,
    cfg_int,
    cfg_str,
    decide_visibility,
)
from .guards import is_low_information
from .store import Memory, MemoryStore, freshness

MODE_KEYWORD = "keyword"
MODE_AUTO = "auto"


@dataclass
class RecallHit:
    memory: Memory
    score: float = 0.0
    breakdown: dict[str, float] = field(default_factory=dict)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory.id,
            "score": round(self.score, 4),
            "breakdown": {k: round(v, 4) for k, v in self.breakdown.items()},
            "reason": self.reason,
            "audience": self.memory.audience,
            "sensitivity": self.memory.sensitivity,
            "kind": self.memory.kind,
            "content": self.memory.content,
            "subject_user_id": self.memory.subject_user_id,
            "origin_channel": self.memory.origin_channel,
            "origin_peer_id": self.memory.origin_peer_id,
        }


@dataclass
class RecallResult:
    query: str = ""
    mode: str = MODE_KEYWORD
    hits: list[RecallHit] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    candidates: int = 0
    gate: str = "ok"
    elapsed_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "mode": self.mode,
            "hits": [h.to_dict() for h in self.hits],
            "rejected": self.rejected,
            "candidates": self.candidates,
            "gate": self.gate,
            "elapsed_ms": self.elapsed_ms,
        }


class Retriever:
    def __init__(
        self,
        config: Any,
        db: Any,
        clock: Any,
        store: MemoryStore,
        *,
        context: Any = None,
        embed_fn: Any = None,
        rerank_fn: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.context = context
        self._embed_fn = embed_fn
        self._rerank_fn = rerank_fn

    # ------------------------------------------------------------------ 配置
    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _float(self, key: str, default: float = 0.0) -> float:
        return cfg_float(self.config, key, default)

    def _str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 召回闸门
    def gate(self, query: str) -> tuple[bool, str]:
        mode = self._str("recall_gate_mode", "auto")
        if mode in ("off", "disabled", "none"):
            return True, "off"
        q = str(query or "").strip()
        if not q:
            return False, "EMPTY"
        if len(q) < 2:
            return False, "TOO_SHORT"
        if is_low_information(q):
            return False, "LOW_INFO"
        return True, "ok"

    # ------------------------------------------------------------------ 主入口
    async def recall(
        self,
        role_id: str,
        query: str,
        ctx: RecallContext,
        *,
        top_k: int | None = None,
        now: int | None = None,
        members: Iterable[str] | None = None,
        record: bool = True,
    ) -> RecallResult:
        import time as _time

        started = _time.monotonic()
        t = int(now if now is not None else self.now())
        res = RecallResult(query=str(query or ""), mode=self._mode())
        if not self._flag("retrieval_enabled", True) or not self._flag("memory_enabled", True):
            res.gate = "DISABLED"
            return res
        ok, why = self.gate(query)
        res.gate = why
        if not ok:
            return res
        if not ctx.now:
            ctx.now = t
        k = int(top_k or self._int("inject_top_k", 8) or 8)
        k = max(1, min(k, 50))
        member_set = set(str(m) for m in (members or ()))
        if not member_set and ctx.channel == "group" and ctx.group_id:
            try:
                member_set = self.store.group_member_ids(role_id, ctx.group_id)
            except Exception:
                member_set = set()
        # 1) 关键词候选
        kw = self._keyword_candidates(role_id, query)
        res.candidates = len(kw)
        if not kw:
            res.elapsed_ms = int((_time.monotonic() - started) * 1000)
            return res

        # 2) 向量候选（可选）
        emb_scores: dict[int, float] = {}
        emb_used = False
        if self._mode() == MODE_AUTO and self._flag("retrieval_embedding_enabled", True):
            try:
                emb_scores = await self._embedding_scores(role_id, query, [mid for mid, _s in kw])
                emb_used = bool(emb_scores)
            except Exception:
                emb_scores = {}
                emb_used = False
        res.mode = MODE_AUTO if emb_used else MODE_KEYWORD

        # 3) 打分 + 可见性门控
        emb_weight = max(0.0, min(1.0, self._float("retrieval_embedding_weight", 0.55)))
        kw_map = {int(mid): float(s) for mid, s in kw}
        max_kw = max(kw_map.values()) if kw_map else 1.0
        scored: list[RecallHit] = []
        for mid, raw in kw_map.items():
            mem = self.store.get_memory(mid)
            if mem is None:
                continue
            allowed, reason = decide_visibility(mem, ctx, self.config, member_set)
            if not allowed:
                res.rejected.append({"memory_id": mid, "reason": reason, "audience": mem.audience, "sensitivity": mem.sensitivity})
                continue
            kw_norm = raw / max_kw if max_kw > 0 else 0.0
            e = emb_scores.get(mid, 0.0)
            if emb_used:
                rel = kw_norm * (1.0 - emb_weight) + max(0.0, min(1.0, e)) * emb_weight
            else:
                rel = kw_norm
            fresh = freshness(mem.occurred_at or mem.created_at, t, mem.durability)
            imp = max(0.0, min(1.0, float(mem.importance)))
            extra = _extra_signal(mem, ctx)
            score = 0.45 * rel + 0.20 * fresh + 0.20 * imp + 0.15 * extra
            # 同会话加成
            if mem.origin_umo == ctx.umo and ctx.umo:
                score += 0.05 * self._float("retrieval_scope_bonus_scale", 0.2) / 0.2 if False else 0.0
            breakdown = {
                "relevance": rel,
                "freshness": fresh,
                "importance": imp,
                "extra": extra,
                "embedding": e,
            }
            scored.append(RecallHit(memory=mem, score=score, breakdown=breakdown, reason="keyword" if not emb_used else "hybrid"))

        if not scored:
            res.elapsed_ms = int((_time.monotonic() - started) * 1000)
            return res

        # 4) 重排（可选）
        scored.sort(key=lambda h: h.score, reverse=True)
        if self._flag("retrieval_rerank_enabled", True) and len(scored) > 1:
            try:
                scored = await self._rerank(query, scored)
            except Exception:
                pass

        # 5) MMR + 去重
        selected = self._mmr(scored, k)
        # 6) 回写召回统计
        if record:
            for hit in selected:
                try:
                    self.store.mark_recalled(hit.memory.id, t)
                except Exception:
                    pass
        res.hits = selected
        res.elapsed_ms = int((_time.monotonic() - started) * 1000)
        return res

    # ------------------------------------------------------------------ 内部
    def _mode(self) -> str:
        mode = self._str("retrieval_mode", "auto")
        if mode in ("keyword", "fts", "bm25"):
            return MODE_KEYWORD
        return MODE_AUTO

    def _keyword_candidates(self, role_id: str, query: str) -> list[tuple[int, float]]:
        limit = max(10, self._int("retrieval_keyword_fallback_min_fts_candidates", 80))
        try:
            return self.store.search_keyword(role_id, query, limit=limit)
        except Exception:
            return []

    async def _embedding_scores(self, role_id: str, query: str, candidate_ids: list[int]) -> dict[int, float]:
        provider = self._embedding_provider()
        if provider is None and self._embed_fn is None:
            return {}
        qvec = await self._embed_text(query)
        if not qvec:
            return {}
        existing = {}
        try:
            existing = self.store.embeddings_for_role(role_id)
        except Exception:
            existing = {}
        out: dict[int, float] = {}
        threshold = self._float("retrieval_embedding_score_threshold", 0.3)
        for mid in candidate_ids:
            vec = existing.get(int(mid))
            if vec is None:
                mem = self.store.get_memory(int(mid))
                if mem is None:
                    continue
                meta = mem.meta or {}
                if meta.get("no_embed") or mem.sensitivity == "secret":
                    continue
                vec = await self._embed_text(mem.content)
                if vec:
                    try:
                        self.store.save_embedding(int(mid), role_id, "default", vec)
                    except Exception:
                        pass
            if not vec:
                continue
            sim = _cosine(qvec, vec)
            if sim >= threshold:
                out[int(mid)] = max(0.0, min(1.0, (sim - threshold) / max(1e-6, 1.0 - threshold)))
        return out

    def _embedding_provider(self) -> Any:
        if self.context is None:
            return None
        # 覆盖项 → 基础项（embedding_provider_id）→ 首个已接入 Embedding 模型
        pid = self._str("memory_embedding_provider_id", "") or self._str("embedding_provider_id", "")
        try:
            getter = getattr(self.context, "get_all_embedding_providers", None)
            if callable(getter):
                providers = list(getter() or [])
                if not providers:
                    return None
                if pid:
                    for p in providers:
                        if _provider_id(p) == pid:
                            return p
                return providers[0]
        except Exception:
            return None
        return None

    async def _embed_text(self, text: str) -> list[float]:
        timeout = max(0.05, self._float("retrieval_embedding_timeout_ms", 2000.0) / 1000.0)
        if self._embed_fn is not None:
            try:
                res = self._embed_fn(text)
                if asyncio.iscoroutine(res):
                    res = await asyncio.wait_for(res, timeout=timeout)
                return [float(x) for x in (res or [])]
            except Exception:
                return []
        provider = self._embedding_provider()
        if provider is None:
            return []
        try:
            fn = getattr(provider, "get_embedding", None)
            if not callable(fn):
                return []
            res = fn(text)
            if asyncio.iscoroutine(res):
                res = await asyncio.wait_for(res, timeout=timeout)
            return [float(x) for x in (res or [])]
        except Exception:
            return []

    async def _rerank(self, query: str, hits: list[RecallHit]) -> list[RecallHit]:
        timeout = max(0.05, self._float("retrieval_rerank_timeout_ms", 2000.0) / 1000.0)
        limit = max(1, self._int("retrieval_rerank_candidate_limit", 32))
        head = hits[:limit]
        tail = hits[limit:]
        if self._rerank_fn is not None:
            res = self._rerank_fn(query, [h.memory.content for h in head])
            if asyncio.iscoroutine(res):
                res = await asyncio.wait_for(res, timeout=timeout)
        else:
            provider = self._rerank_provider()
            if provider is None:
                return hits
            fn = getattr(provider, "rerank", None)
            if not callable(fn):
                return hits
            res = fn(query, [h.memory.content for h in head])
            if asyncio.iscoroutine(res):
                res = await asyncio.wait_for(res, timeout=timeout)
        order: list[tuple[int, float]] = []
        for item in res or []:
            if isinstance(item, dict):
                idx = int(item.get("index", -1))
                score = float(item.get("relevance_score", item.get("score", 0.0)))
            else:
                idx = int(getattr(item, "index", -1))
                score = float(getattr(item, "relevance_score", getattr(item, "score", 0.0)))
            if 0 <= idx < len(head):
                order.append((idx, score))
        if not order:
            return hits
        order.sort(key=lambda x: x[1], reverse=True)
        new_head: list[RecallHit] = []
        for idx, sc in order:
            h = head[idx]
            h.breakdown["rerank"] = sc
            h.score = 0.7 * h.score + 0.3 * max(0.0, min(1.0, sc))
            h.reason += "+rerank"
            new_head.append(h)
        return new_head + tail

    def _rerank_provider(self) -> Any:
        if self.context is None:
            return None
        # 覆盖项 → 基础项（rerank_provider_id）→ 首个已接入 Rerank 模型
        pid = self._str("memory_rerank_provider_id", "") or self._str("rerank_provider_id", "")
        try:
            getter = getattr(self.context, "get_all_rerank_providers", None)
            if callable(getter):
                providers = list(getter() or [])
                if not providers:
                    return None
                if pid:
                    for p in providers:
                        if _provider_id(p) == pid:
                            return p
                return providers[0]
        except Exception:
            return None
        return None

    def _mmr(self, hits: list[RecallHit], k: int) -> list[RecallHit]:
        if not hits:
            return []
        dedupe = self._float("retrieval_dedupe_content_ratio", 0.85)
        lam = 1.0 - max(0.0, min(1.0, self._float("retrieval_mmr_redundancy_weight", 0.35)))
        pool = list(hits)
        selected: list[RecallHit] = []
        while pool and len(selected) < k:
            best_i = 0
            best_val = -1e9
            for i, h in enumerate(pool):
                if selected:
                    sim = max(similarity(normalize(h.memory.content), normalize(s.memory.content)) for s in selected)
                else:
                    sim = 0.0
                val = lam * h.score - (1.0 - lam) * sim
                if val > best_val:
                    best_val = val
                    best_i = i
            cand = pool.pop(best_i)
            if selected and dedupe > 0:
                if any(similarity(normalize(cand.memory.content), normalize(s.memory.content)) >= dedupe for s in selected):
                    continue
            selected.append(cand)
        return selected


def _provider_id(provider: Any) -> str:
    try:
        meta = getattr(provider, "meta", None)
        if callable(meta):
            m = meta()
            return str(getattr(m, "id", "") or "")
    except Exception:
        pass
    return str(getattr(provider, "id", "") or "")


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / math.sqrt(na * nb)


def _extra_signal(mem: Memory, ctx: RecallContext) -> float:
    """情绪/未完成信号：关系类、承诺、近期回忆加分。"""
    kind = str(mem.kind or "")
    score = 0.2
    if kind in ("relation", "boundary", "promise"):
        score = 0.6
    if kind in ("preference", "trait"):
        score = 0.45
    if ctx.channel == "private" and mem.audience == "private" and mem.subject_user_id == ctx.peer_id:
        score = min(1.0, score + 0.15)
    return score
