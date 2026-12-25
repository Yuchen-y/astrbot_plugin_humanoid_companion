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
    R_EXPLICIT_DISCLOSURE,
    acl_rule_decision,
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
    fuzzy_query: str = ""
    latency_budget_exceeded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "mode": self.mode,
            "hits": [h.to_dict() for h in self.hits],
            "rejected": self.rejected,
            "candidates": self.candidates,
            "gate": self.gate,
            "elapsed_ms": self.elapsed_ms,
            "fuzzy_query": self.fuzzy_query,
            "latency_budget_exceeded": self.latency_budget_exceeded,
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
        include_archived: bool = True,
    ) -> RecallResult:
        import time as _time

        started = _time.monotonic()
        budget_ms = max(0, self._int("retrieval_recall_latency_budget_ms", 0))

        def _over_budget() -> bool:
            return budget_ms > 0 and (_time.monotonic() - started) * 1000.0 >= budget_ms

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
        # ACL 规则（默认开启；无规则时全部放行）
        acl_rules: list[Any] = []
        if self._flag("enable_acl_rules", True):
            try:
                acl_rules = list(self.store.list_acl_rules(role_id) or [])
            except Exception:
                acl_rules = []
        inc_arch = bool(include_archived)
        # 1) 关键词候选
        kw = self._keyword_candidates(role_id, query, include_archived=inc_arch)
        fuzzy_query = ""
        if not kw and self._flag("retrieval_fuzzy_correction_enabled", True):
            # 关键词零命中时尝试模糊纠错（漏字/近形），再检索一次
            try:
                corrected = self._fuzzy_correct(role_id, query)
            except Exception:
                corrected = ""
            if corrected and corrected != query:
                kw = self._keyword_candidates(role_id, corrected, include_archived=inc_arch)
                if kw:
                    fuzzy_query = corrected
        res.fuzzy_query = fuzzy_query

        # 2) 向量候选（可选）
        emb_scores: dict[int, float] = {}
        emb_used = False
        if self._mode() == MODE_AUTO and self._flag("retrieval_embedding_enabled", True) and not _over_budget():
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
        emb_only: set[int] = set()
        if emb_used:
            # 向量独立召回：高分向量命中的记忆不受关键词候选限制
            top_n = max(1, self._int("retrieval_embedding_top_k", 32))
            for mid, _e in sorted(emb_scores.items(), key=lambda kv: kv[1], reverse=True)[:top_n]:
                if int(mid) not in kw_map:
                    emb_only.add(int(mid))
                    kw_map[int(mid)] = 0.0
        res.candidates = len(kw_map)
        if not kw_map:
            res.elapsed_ms = int((_time.monotonic() - started) * 1000)
            return res
        max_kw = max(kw_map.values()) if kw_map else 1.0
        archived_factor = max(0.0, self._float("retrieval_archived_score_factor", 0.35))
        scope_scale = max(0.0, self._float("retrieval_scope_bonus_scale", 0.2))
        scope_bonus = min(0.2, 0.05 * (scope_scale / 0.2)) if scope_scale > 0 else 0.0
        scored: list[RecallHit] = []
        for mid, raw in kw_map.items():
            mem = self.store.get_memory(mid)
            if mem is None:
                continue
            allowed, reason = decide_visibility(
                mem, ctx, self.config, member_set, allow_archived=inc_arch and mem.status == "archived"
            )
            if allowed and acl_rules:
                acl_ok, acl_why = acl_rule_decision(mem, ctx, acl_rules)
                if not acl_ok:
                    allowed, reason = False, acl_why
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
            same_scope = bool(mem.origin_umo == ctx.umo and ctx.umo)
            # 作用域加成分级：同会话 > 同主体在场（群聊中主体在当前会话） > 跨会话
            scope_val = 0.0
            if scope_bonus > 0:
                if same_scope:
                    scope_val = scope_bonus
                elif ctx.channel == "group":
                    subj = str(mem.subject_user_id or mem.user_id or "")
                    if subj and subj in {str(u) for u in (ctx.present_user_ids or ())}:
                        scope_val = scope_bonus * 0.5
            if scope_val > 0:
                score += scope_val
            breakdown = {
                "relevance": rel,
                "freshness": fresh,
                "importance": imp,
                "extra": extra,
                "embedding": e,
            }
            if scope_val > 0:
                breakdown["scope"] = scope_val
            if mem.status == "archived":
                score *= archived_factor
                breakdown["archived"] = archived_factor
            why = "vector" if mid in emb_only else ("keyword" if not emb_used else "hybrid")
            if fuzzy_query:
                why += "+fuzzy"
            if reason == R_EXPLICIT_DISCLOSURE:
                why += "+" + R_EXPLICIT_DISCLOSURE
            scored.append(RecallHit(memory=mem, score=score, breakdown=breakdown, reason=why))

        if not scored:
            res.elapsed_ms = int((_time.monotonic() - started) * 1000)
            return res

        # 4) 重排（可选）
        scored.sort(key=lambda h: h.score, reverse=True)
        if self._flag("retrieval_rerank_enabled", True) and len(scored) > 1:
            if _over_budget():
                res.latency_budget_exceeded = True
            elif self._rerank_circuit_open(t):
                pass
            else:
                try:
                    scored = await self._rerank(query, scored)
                    self._rerank_reset()
                except Exception:
                    self._rerank_record_failure(t)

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
        elapsed_raw_ms = (_time.monotonic() - started) * 1000.0
        res.elapsed_ms = int(elapsed_raw_ms)
        if budget_ms > 0 and elapsed_raw_ms >= budget_ms:
            res.latency_budget_exceeded = True
        return res

    # ------------------------------------------------------------------ 内部
    def _mode(self) -> str:
        mode = self._str("retrieval_mode", "auto")
        if mode in ("keyword", "fts", "bm25"):
            return MODE_KEYWORD
        return MODE_AUTO

    def _keyword_candidates(self, role_id: str, query: str, *, include_archived: bool = True) -> list[tuple[int, float]]:
        limit = max(10, self._int("retrieval_keyword_fallback_min_fts_candidates", 80))
        try:
            return self.store.search_keyword(role_id, query, limit=limit, include_archived=include_archived)
        except Exception:
            return []

    def _fuzzy_correct(self, role_id: str, query: str) -> str:
        """关键词零命中时的模糊纠错：用近期记忆里的二元词组纠正查询中的错字/近形词。

        FTS 按二元组 OR 检索，零命中意味着查询的每个二元组都不在任何记忆里；
        此时取与查询二元组共享字符最多的记忆二元组（如“草霉”→“草莓”）重查。
        """
        q = str(query or "").strip()
        if len(q) < 2:
            return ""
        limit = max(10, self._int("retrieval_keyword_fallback_min_fts_candidates", 80))
        try:
            rows = self.db._query(
                "SELECT content FROM memories WHERE role_id=? AND status IN ('active','archived') ORDER BY id DESC LIMIT ?",
                (role_id, limit),
            )
        except Exception:
            return ""
        vocab: set[str] = set()
        for r in rows:
            content = str(r["content"] or "").strip()
            if not content:
                continue
            for i in range(len(content) - 1):
                vocab.add(content[i : i + 2])
        if not vocab:
            return ""
        qgrams = {q[i : i + 2] for i in range(len(q) - 1)}
        best = ""
        best_score = 0.0
        for gram in qgrams:
            for cand in vocab:
                if cand == gram:
                    continue
                # 同位置字符命中权重高（“草霉”→“草莓”优于“欢草”）
                score = 0.0
                for i in range(min(len(gram), len(cand))):
                    if gram[i] == cand[i]:
                        score += 1.0
                    elif gram[i] in cand:
                        score += 0.15
                if score <= 0:
                    continue
                if score > best_score or (score == best_score and len(cand) and cand < best):
                    best_score = score
                    best = cand
        return best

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

        def _score(vec: list[float]) -> float | None:
            sim = _cosine(qvec, vec)
            if sim >= threshold:
                return max(0.0, min(1.0, (sim - threshold) / max(1e-6, 1.0 - threshold)))
            return None

        # 1) 已缓存向量：独立召回（不依赖关键词候选）
        for mid, vec in existing.items():
            sc = _score(vec)
            if sc is not None:
                out[int(mid)] = max(out.get(int(mid), 0.0), sc)
        # 2) 关键词候选里还没向量的：补算并缓存
        for mid in candidate_ids:
            if int(mid) in existing:
                continue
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
            sc = _score(vec)
            if sc is not None:
                out[int(mid)] = max(out.get(int(mid), 0.0), sc)
        return out

    # ------------------------------------------------------------------ 重排熔断
    def _rerank_circuit_open(self, now: int) -> bool:
        threshold = max(0, self._int("retrieval_rerank_circuit_threshold", 3))
        if threshold <= 0:
            return False
        try:
            meta = self.db.get_meta("memory.rerank_circuit", {}) or {}
        except Exception:
            return False
        if not isinstance(meta, dict):
            return False
        fails = int(meta.get("fails", 0) or 0)
        if fails < threshold:
            return False
        cooldown = max(1, self._int("retrieval_rerank_circuit_cooldown_seconds", 300))
        opened = int(meta.get("opened_at", 0) or 0)
        return (int(now) - opened) < cooldown

    def _rerank_record_failure(self, now: int) -> None:
        try:
            meta = self.db.get_meta("memory.rerank_circuit", {}) or {}
            if not isinstance(meta, dict):
                meta = {}
            meta["fails"] = int(meta.get("fails", 0) or 0) + 1
            meta["opened_at"] = int(now)
            self.db.set_meta("memory.rerank_circuit", meta)
        except Exception:
            pass

    def _rerank_reset(self) -> None:
        try:
            self.db.delete_meta("memory.rerank_circuit")
        except Exception:
            pass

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


def _longest_common_substring(a: str, b: str) -> str:
    """最长公共连续子串（用于模糊纠错）；输入截断到 80 字符保证 O(n*m) 可控。"""
    a = str(a or "")[:80]
    b = str(b or "")[:80]
    if not a or not b:
        return ""
    best_len = 0
    best_end = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best_len:
                    best_len = cur[j]
                    best_end = i
        prev = cur
    return a[best_end - best_len : best_end] if best_len else ""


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
