"""统一记忆写入：受众收紧、去重合并、断言层、来源记录。

对应 docs/M2_MEMORY.md §2.6 / §3.4。
所有写入路径（总结断言、显式 remember、外部桥接、历史导入）都走这里，
保证双开关下的「真人式统一记忆」与单开关下的边界隔离只有一套实现。
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Iterable

from .audience import (
    cfg_flag,
    cfg_int,
    cfg_str,
    channel_of,
    derive_audience,
    parse_umo,
    stricter_sensitivity,
)
from .classify import (
    classify_assertion,
    classify_dimension,
    default_audience_sensitivity,
    has_sensitive,
    redact_sensitive,
    tighten,
    user_allows_public,
)
from .store import Memory, MemoryStore

# dimension -> memory.kind
DIMENSION_KIND = {
    "preference": "preference",
    "experience": "experience",
    "relation": "relation",
    "plan": "plan",
    "trait": "trait",
    "boundary": "boundary",
    "promise": "promise",
    "other": "fact",
}

DURABILITY_BONUS = {
    "ephemeral": 0.0,
    "short": 0.05,
    "normal": 0.1,
    "durable": 0.18,
    "pinned": 0.25,
}


class MemoryWriter:
    """把一条条“事实”写成 Memory，处理合并与边界。"""

    def __init__(self, config: Any, db: Any, clock: Any, store: MemoryStore) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store

    # ------------------------------------------------------------------ 配置
    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 公开入口
    def write_assertion(
        self,
        role_id: str,
        item: dict[str, Any],
        *,
        umo: str = "",
        channel: str = "",
        peer_id: str = "",
        platform: str = "",
        sender_id: str = "",
        event_ids: Iterable[int] | None = None,
        source: str = "summary",
        ts: int | None = None,
        via: str = "said",
    ) -> dict[str, Any]:
        """写入一条断言（来自总结或外部调用）。

        item 需含 statement / about / dimension / polarity / confidence / durability /
        sensitivity / audience / cross_scene_safe / epistemic（classify_assertion 的输出）。
        """
        t = int(ts if ts is not None else self.now())
        if not self._flag("memory_enabled", True):
            return {"ok": False, "reason": "DISABLED", "memory_id": 0, "action": "skipped"}
        if not isinstance(item, dict):
            return {"ok": False, "reason": "INVALID", "memory_id": 0, "action": "skipped"}
        statement = str(item.get("statement") or "").strip()
        if not statement:
            return {"ok": False, "reason": "EMPTY", "memory_id": 0, "action": "skipped"}
        if not channel:
            channel = channel_of(umo) if umo else "private"
        if not peer_id and umo:
            _p, _mt, peer_id = parse_umo(umo)
        if not platform and umo:
            platform, _mt, _sid = parse_umo(umo)

        about = str(item.get("about") or "user")
        subject = str(item.get("subject_id") or "")
        if not subject and about == "user" and sender_id:
            subject = str(sender_id)
        if not subject and about == "bot":
            subject = ""
        # 规则收紧（LLM 只能提议，不能放宽）
        aud_in = str(item.get("audience") or "")
        sens_in = str(item.get("sensitivity") or "normal")
        if not aud_in:
            aud_in, sens_in = default_audience_sensitivity(
                statement, channel=channel, is_bot=(about == "bot"), cfg=self.config
            )
        audience, sensitivity = tighten(
            aud_in,
            sens_in,
            channel=channel,
            text=statement,
            is_bot=(about == "bot"),
            cfg=self.config,
        )
        # 群聊公开内容才可 cross_scene_safe；用户明确允许公开时可放宽
        safe = bool(item.get("cross_scene_safe", False))
        if safe and channel == "private" and not user_allows_public(statement):
            # 私聊内容只有在用户明确说“可以公开”时才跨场景安全
            safe = False
        if channel == "group" and sensitivity == "normal" and audience in ("group", "global"):
            safe = True
        if sensitivity in ("private", "secret"):
            safe = False
        if not self._flag("cross_scene_safe_default", False):
            # 默认不允许；只有上面两种来源才置 True
            pass

        statement_clean = redact_sensitive(statement, self.config)[:500]
        if not statement_clean:
            return {"ok": False, "reason": "EMPTY", "memory_id": 0, "action": "skipped"}

        dimension = str(item.get("dimension") or classify_dimension(statement_clean))
        kind = DIMENSION_KIND.get(dimension, "fact")
        polarity = str(item.get("polarity") or "positive")
        try:
            confidence = float(item.get("confidence", 0.6))
        except Exception:
            confidence = 0.6
        confidence = max(0.0, min(1.0, confidence))
        durability = str(item.get("durability") or "normal")
        epistemic = str(item.get("epistemic") or "direct_fact")
        try:
            importance = float(item.get("importance", 0.0))
        except Exception:
            importance = 0.0
        if importance <= 0:
            importance = _importance_for(kind, confidence, durability)
        importance = max(0.05, min(1.0, importance))
        salience = importance

        # 断言层（先 upsert，独立于 memory 合并）
        assertion_id = 0
        try:
            assertion_id = self.store.upsert_assertion(
                role_id,
                user_id=subject,
                statement=statement_clean,
                confidence=confidence,
                evidence=str(item.get("evidence") or "")[:400],
                kind=dimension,
                sensitivity=sensitivity,
                meta={
                    "about": about,
                    "polarity": polarity,
                    "durability": durability,
                    "epistemic": epistemic,
                    "audience": audience,
                    "cross_scene_safe": bool(safe),
                    "source": source,
                },
                ts=t,
            )
        except Exception:
            assertion_id = 0

        incoming = Memory(
            role_id=role_id,
            user_id=subject,
            subject_user_id=subject,
            scope=umo,
            kind=kind,
            content=statement_clean,
            summary="",
            importance=importance,
            confidence=confidence,
            durability=durability,
            salience=salience,
            source=source,
            evidence=str(item.get("evidence") or statement_clean)[:400],
            evidence_event_ids=[int(e) for e in (event_ids or []) if int(e)],
            occurred_at=t,
            created_at=t,
            last_seen_at=t,
            status="active",
            origin_umo=umo,
            origin_channel=channel,
            origin_peer_id=peer_id,
            origin_platform=platform,
            audience=audience,
            sensitivity=sensitivity,
            cross_scene_safe=bool(safe),
            meta={
                "dimension": dimension,
                "polarity": polarity,
                "epistemic": epistemic,
                "about": about,
                "assertion_id": assertion_id,
                "disclosed_groups": [],
            },
        )
        incoming.canonical_key = self.store.make_canonical_key(
            statement_clean, kind=kind, dimension=dimension, subject=subject
        )
        incoming.fingerprint = ""

        # 查找可合并的已有记忆
        existing = self._find_merge_target(
            role_id,
            incoming,
            channel=channel,
            peer_id=peer_id,
            platform=platform,
        )
        if existing is not None:
            # 去重：内容几乎一致、没有新信息时不重复写
            if existing.content == incoming.content and existing.sensitivity == incoming.sensitivity and existing.audience == incoming.audience:
                # 仍然记一次来源（reinforce）
                try:
                    self.store.merge_into(existing, incoming, via=via, ts=t, event_ids=event_ids)
                except Exception:
                    pass
                return {
                    "ok": True,
                    "memory_id": existing.id,
                    "action": "duplicate",
                    "reason": "OK",
                    "assertion_id": assertion_id,
                }
            try:
                merged = self.store.merge_into(existing, incoming, via=via, ts=t, event_ids=event_ids)
            except Exception:
                merged = existing
            # 合并后重新推导 audience（merge_into 已做）；断言层同步
            return {
                "ok": True,
                "memory_id": merged.id,
                "action": "merged",
                "reason": "OK",
                "assertion_id": assertion_id,
            }

        try:
            mem_id = self.store.insert_memory(incoming)
        except Exception as exc:
            return {"ok": False, "reason": "DB_ERROR", "detail": str(exc)[:200], "memory_id": 0, "action": "error"}
        try:
            self.store.add_session(
                mem_id,
                role_id,
                umo,
                channel=channel,
                peer_id=peer_id,
                via=via,
                ts=t,
            )
        except Exception:
            pass
        # secret 默认不 embedding（写 meta 标记，供向量索引跳过）
        if sensitivity == "secret" and not self._flag("memory_embed_secret_enabled", False):
            mem = self.store.get_memory(mem_id)
            if mem is not None:
                mem.meta["no_embed"] = True
                self.store.save_memory(mem)
        return {
            "ok": True,
            "memory_id": mem_id,
            "action": "inserted",
            "reason": "OK",
            "assertion_id": assertion_id,
        }

    # ------------------------------------------------------------------ 合并目标查找
    def _find_merge_target(
        self,
        role_id: str,
        incoming: Memory,
        *,
        channel: str,
        peer_id: str,
        platform: str,
    ) -> Memory | None:
        # 1) canonical key 精确合并（受边界约束）
        mem = self.store.find_memory_for_merge(
            role_id,
            canonical_key=incoming.canonical_key,
            subject_user_id=incoming.subject_user_id,
            origin_channel=channel,
            origin_peer_id=peer_id,
            platform=platform,
        )
        if mem is not None:
            return mem
        # 2) 相似度合并（同一主体、同边界）
        threshold = 0.85
        try:
            threshold = float(self._str("write_dedup_similarity", "0.85") or 0.85)
        except Exception:
            threshold = 0.85
        if threshold <= 0:
            return None
        return self.store.find_similar_memory(
            role_id,
            incoming.content,
            threshold=threshold,
            subject_user_id=incoming.subject_user_id,
            origin_channel=channel,
            origin_peer_id=peer_id,
            platform=platform,
        )

    # ------------------------------------------------------------------ 显式记住（工具/命令/外部桥接）
    def remember(
        self,
        role_id: str,
        content: str,
        *,
        umo: str = "",
        channel: str = "",
        peer_id: str = "",
        platform: str = "",
        subject_user_id: str = "",
        about: str = "user",
        audience: str = "",
        sensitivity: str = "",
        kind: str = "fact",
        cross_scene_safe: bool | None = None,
        source: str = "remember",
        idempotency_key: str = "",
        occurred_at: int | None = None,
        ts: int | None = None,
    ) -> dict[str, Any]:
        """显式写入一条记忆（/companion memory remember、LLM 工具、外部桥接）。"""
        t = int(ts if ts is not None else self.now())
        content = redact_sensitive(str(content or "").strip(), self.config)[:500]
        if not content:
            return {"ok": False, "reason": "EMPTY", "memory_id": 0, "action": "skipped"}
        if not channel:
            channel = channel_of(umo) if umo else "private"
        if not peer_id and umo:
            _p, _mt, peer_id = parse_umo(umo)
        if not platform and umo:
            platform, _mt, _sid = parse_umo(umo)
        # 幂等键
        if idempotency_key:
            key = hashlib.sha1(f"{role_id}|{umo}|{idempotency_key}".encode("utf-8")).hexdigest()[:24]
            cached = self.store.get_idempotent(key)
            if cached:
                return {"ok": True, "memory_id": int(cached.get("memory_id", 0)), "action": "idempotent", "reason": "OK"}
        if not audience or not sensitivity:
            aud2, sens2 = default_audience_sensitivity(
                content, channel=channel, is_bot=(about == "bot"), cfg=self.config
            )
            audience = audience or aud2
            sensitivity = sensitivity or sens2
        aud, sens = tighten(
            audience,
            sensitivity,
            channel=channel,
            text=content,
            is_bot=(about == "bot"),
            cfg=self.config,
        )
        if cross_scene_safe is None:
            cross_scene_safe = bool(channel == "group" and sens == "normal" and aud in ("group", "global"))
        if sens in ("private", "secret"):
            cross_scene_safe = False
        subject = str(subject_user_id or "")
        if not subject and about == "user":
            subject = str(peer_id or "")
        item = {
            "about": about,
            "subject_id": subject,
            "dimension": classify_dimension(content),
            "statement": content,
            "polarity": "positive",
            "confidence": 0.9,
            "durability": "durable" if kind in ("fact", "preference", "trait") else "normal",
            "sensitivity": sens,
            "audience": aud,
            "cross_scene_safe": bool(cross_scene_safe),
            "epistemic": "direct_fact",
        }
        if kind in ("preference", "relation", "plan", "promise", "trait", "boundary", "experience", "fact"):
            item["dimension"] = kind if kind != "fact" else item["dimension"]
        res = self.write_assertion(
            role_id,
            item,
            umo=umo,
            channel=channel,
            peer_id=peer_id,
            platform=platform,
            sender_id=subject,
            source=source,
            ts=occurred_at or t,
            via="said",
        )
        if res.get("ok") and idempotency_key:
            key = hashlib.sha1(f"{role_id}|{umo}|{idempotency_key}".encode("utf-8")).hexdigest()[:24]
            self.store.set_idempotent(key, {"memory_id": res.get("memory_id", 0), "ts": t})
        return res

    # ------------------------------------------------------------------ 冲突/修正
    def supersede(self, old_id: int, new_id: int) -> None:
        old = self.store.get_memory(old_id)
        if old is None:
            return
        old.status = "superseded"
        old.supersedes_id = int(new_id)
        self.store.save_memory(old)
        new = self.store.get_memory(new_id)
        if new is not None:
            new.supersedes_id = int(old_id)
            self.store.save_memory(new)


def _importance_for(kind: str, confidence: float, durability: str) -> float:
    base = 0.25
    if kind in ("relation", "preference", "boundary", "promise"):
        base = 0.4
    elif kind == "trait":
        base = 0.35
    elif kind in ("plan", "experience"):
        base = 0.3
    value = base + 0.25 * float(confidence) + DURABILITY_BONUS.get(durability, 0.1)
    return max(0.05, min(1.0, round(value, 3)))
