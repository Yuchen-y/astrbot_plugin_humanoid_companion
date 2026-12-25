"""记忆域 P0/P1 扩展测试：归档召回与恢复、ACL、备注/人物受众过滤、衰减/热衰减/审计、
备份校验恢复、同会话加成、模糊纠错、重排熔断与延迟预算、生动记忆/模糊印象、人物卡与画像、
核心记忆字符约束、总结配置接线。

只测试 memory/ 内实现；不依赖 main.py / commands.py 的新接线。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.memory.audience import (
    R_ACL_DENY,
    RecallContext,
    acl_rule_decision,
    decide_visibility,
)
from astrbot_plugin_humanoid_companion.memory.core_memory import CoreMemoryManager
from astrbot_plugin_humanoid_companion.memory.inject import MemoryInjector
from astrbot_plugin_humanoid_companion.memory.maintenance import Maintenance
from astrbot_plugin_humanoid_companion.memory.persona_memory import PersonaMemory
from astrbot_plugin_humanoid_companion.memory.retrieval import Retriever
from astrbot_plugin_humanoid_companion.memory.service import MemoryService
from astrbot_plugin_humanoid_companion.memory.store import Memory, MemoryStore
from astrbot_plugin_humanoid_companion.memory.summarizer import Summarizer

from .conftest import FakeClock, FakeProvider

UMO_PRIV = "aiocqhttp:FriendMessage:10001"
UMO_PRIV2 = "aiocqhttp:FriendMessage:20002"
UMO_GROUP = "aiocqhttp:GroupMessage:90001"
UMO_GROUP2 = "aiocqhttp:GroupMessage:90002"


# ---------------------------------------------------------------------- 辅助
def _mk(tmp_path, clock, raw=None):
    from astrbot_plugin_humanoid_companion.core.db import Database

    db = Database(tmp_path / "companion.db")
    cfg = Config({"data_dir": str(tmp_path), **(raw or {})})
    return db, cfg, MemoryStore(db, cfg, clock)


def _mem(store, content, *, ts, role_id="default", kind="fact", audience="user",
         subject_user_id="10001", origin_umo=UMO_PRIV, origin_channel="private",
         origin_peer_id="10001", origin_platform="aiocqhttp", **kw):
    m = Memory(
        role_id=role_id,
        content=content,
        kind=kind,
        audience=audience,
        subject_user_id=subject_user_id,
        user_id=subject_user_id,
        origin_umo=origin_umo,
        origin_channel=origin_channel,
        origin_peer_id=origin_peer_id,
        origin_platform=origin_platform,
        created_at=ts,
        occurred_at=ts,
        last_seen_at=ts,
        **kw,
    )
    mid = store.insert_memory(m)
    store.add_session(mid, role_id, origin_umo, channel=origin_channel, peer_id=origin_peer_id, via="said", ts=ts)
    return mid


def _ctx(channel="private", umo=UMO_PRIV, peer="10001", group="", present=None):
    return RecallContext(
        role_id="default",
        platform="aiocqhttp",
        umo=umo,
        channel=channel,
        peer_id=peer,
        group_id=group,
        present_user_ids=set(present or ()),
        now=0,
    )


def _svc(tmp_path, clock, raw=None, provider=None):
    db, cfg, store = _mk(tmp_path, clock, raw)
    svc = MemoryService(cfg, db, clock, provider=provider, data_dir=tmp_path)
    return db, cfg, svc


# ---------------------------------------------------------------------- P0-1 归档召回/恢复
def test_archived_memory_recall_and_restore(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    active_id = _mem(store, "阿明喜欢草莓蛋糕", ts=t, canonical_key="active-key")
    arch_id = _mem(store, "阿明小时候喜欢草莓蛋糕", ts=t, canonical_key="arch-key")
    m = store.get_memory(arch_id)
    m.status = "archived"
    m.archived_at = t
    m.summary = "阿明喜欢草莓蛋糕"
    store.save_memory(m)

    # 关键词：默认只查 active；include_archived 才带归档
    assert any(mid == active_id for mid, _ in store.search_keyword("default", "草莓蛋糕"))
    assert not any(mid == arch_id for mid, _ in store.search_keyword("default", "草莓蛋糕"))
    assert any(mid == arch_id for mid, _ in store.search_keyword("default", "草莓蛋糕", include_archived=True))

    # 列表/计数
    assert any(x.id == arch_id for x in store.list_memories("default", include_archived=True))
    assert not any(x.id == arch_id for x in store.list_memories("default"))
    assert store.count_memories("default", include_archived=True) == 2
    assert store.stats()["memories_archived"] == 1

    # 召回：归档仍可检索，但分数打折（breakdown["archived"]）
    ret = Retriever(cfg, db, clock, store)
    res = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False))
    ids = {h.memory.id: h for h in res.hits}
    assert active_id in ids and arch_id in ids
    ah, oh = ids[arch_id], ids[active_id]
    assert ah.breakdown.get("archived") == pytest.approx(0.35, abs=0.01)

    def _raw(h):
        b = h.breakdown
        return 0.45 * b["relevance"] + 0.20 * b["freshness"] + 0.20 * b["importance"] + 0.15 * b["extra"] + b.get("scope", 0.0)

    assert ah.score == pytest.approx(_raw(ah) * 0.35, abs=1e-6)
    assert oh.score == pytest.approx(_raw(oh), abs=1e-6)

    # 归档不参与默认可见性判定；allow_archived=True 放行
    mem = store.get_memory(arch_id)
    assert decide_visibility(mem, _ctx(), cfg) == (False, "INACTIVE")
    assert decide_visibility(mem, _ctx(), cfg, allow_archived=True)[0] is True

    # 恢复：service.restore → active，可被默认检索到；重复恢复幂等
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)
    out = svc.restore("default", arch_id, now=t)
    assert out["ok"] is True and out["status"] == "active" and out["previous"] == "archived"
    restored = store.get_memory(arch_id)
    assert restored.status == "active" and restored.archived_at == 0
    assert restored.importance >= 0.35
    assert any(mid == arch_id for mid, _ in store.search_keyword("default", "草莓蛋糕"))
    out2 = svc.restore("default", arch_id, now=t)
    assert out2["ok"] is True and out2["reason"] == "ALREADY_ACTIVE"
    # 角色不匹配 / 不存在
    assert svc.restore("other", arch_id, now=t)["reason"] == "ROLE_MISMATCH"
    assert svc.restore("default", 999999, now=t)["reason"] == "NOT_FOUND"
    # 审计
    actions = [a["action"] for a in svc.audit(limit=20)]
    assert "restore" in actions
    # 归档列表
    m2 = store.get_memory(active_id)
    m2.status = "archived"
    m2.archived_at = t
    store.save_memory(m2)
    assert [x["id"] for x in svc.archived("default")] == [active_id]


def test_archived_recall_switch_off(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    arch_id = _mem(store, "阿明喜欢草莓蛋糕", ts=t)
    m = store.get_memory(arch_id)
    m.status = "archived"
    store.save_memory(m)
    ret = Retriever(cfg, db, clock, store)
    res = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False, include_archived=False))
    assert not res.hits


# ---------------------------------------------------------------------- P0-2 notes/people 受众过滤
def test_notes_and_people_respect_audience(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    store.add_open_loop("default", topic="周五去爬山", kind="promise", user_id="10001", audience="user",
                        subject_user_id="10001", origin_channel="private", origin_peer_id="10001")
    store.add_open_loop("default", topic="阿明的私密话题", kind="topic", user_id="10001", audience="private",
                        subject_user_id="10001", sensitivity="private", origin_channel="private", origin_peer_id="10001")
    store.add_open_loop("default", topic="群里的公共话题", kind="topic", user_id="", audience="group",
                        subject_user_id="", origin_channel="group", origin_peer_id="90001")
    store.upsert_person("default", "10001", nickname="阿明", summary="阿明喜欢草莓", sensitivity="normal")
    store.upsert_person("default", "20002", nickname="小红", summary="小红的私密摘要", sensitivity="private")
    store.add_group_member("default", "90001", "10001", "阿明", t)
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)

    # 群聊：能看群话题；能看到在场/本群成员 10001 的普通摘要；不能读私有话题/私有摘要/非成员
    notes_g = svc.tools.notes(UMO_GROUP, "10001")
    assert "群里的公共话题" in notes_g
    assert "阿明的私密话题" not in notes_g
    assert "周五去爬山" in notes_g  # 主体在场
    notes_g2 = svc.tools.notes(UMO_GROUP, "20002")
    assert "周五去爬山" not in notes_g2
    people_g = svc.tools.people(UMO_GROUP, "10001")
    assert "阿明" in people_g
    assert "小红" not in people_g
    assert "私密摘要" not in people_g

    # 私聊：能看到自己/全局话题，不能看到别人的
    notes_p = svc.tools.notes(UMO_PRIV, "10001")
    assert "阿明的私密话题" in notes_p and "周五去爬山" in notes_p
    assert "群里的公共话题" in notes_p  # 10001 是群成员，私聊可提及该群话题
    notes_p_other = svc.tools.notes(UMO_PRIV2, "20002")
    assert "群里的公共话题" not in notes_p_other  # 非群成员看不到该群话题
    notes_p2 = svc.tools.notes(UMO_PRIV2, "20002")
    assert "阿明的私密话题" not in notes_p2
    people_p2 = svc.tools.people(UMO_PRIV2, "20002")
    assert "小红的私密摘要" in people_p2


# ---------------------------------------------------------------------- P0-3 记忆 ACL
def test_acl_rule_blocks_recall_and_explain(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    mid = _mem(store, "阿明喜欢草莓蛋糕", ts=t)
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)
    # 规则：私聊里拒绝 audience=user 的记忆（priority 10）
    rid = store.add_acl_rule("default", when_channel="private", target_audience="user", effect="deny", priority=10)
    assert rid > 0
    res = asyncio.run(svc.retriever.recall("default", "草莓蛋糕", _ctx(), record=False))
    assert not res.hits
    assert any(r["reason"] == R_ACL_DENY for r in res.rejected)

    ex = svc.explain("default", mid, umo=UMO_PRIV, user_id="10001")
    assert ex["allowed"] is False and ex["acl_denied"] is True and ex["reason"] == R_ACL_DENY

    # 更高优先级的 allow 规则覆盖 deny
    store.add_acl_rule("default", when_channel="private", target_audience="user", effect="allow", priority=20)
    res2 = asyncio.run(svc.retriever.recall("default", "草莓蛋糕", _ctx(), record=False))
    assert any(h.memory.id == mid for h in res2.hits)

    # 关闭 ACL 开关 → 忽略规则
    cfg.set("enable_acl_rules", False, persist=False)
    res3 = asyncio.run(svc.retriever.recall("default", "草莓蛋糕", _ctx(), record=False))
    assert any(h.memory.id == mid for h in res3.hits)

    # 纯函数：通配 deny 覆盖全部
    rule = {"when_channel": "", "when_umo": "", "target_audience": "", "effect": "deny", "priority": 0}
    assert acl_rule_decision(Memory(role_id="default", audience="user"), _ctx(), [rule]) == (False, R_ACL_DENY)
    assert acl_rule_decision(Memory(role_id="default", audience="user"), _ctx(), []) == (True, "ACL_DEFAULT")


# ---------------------------------------------------------------------- P0-4 衰减/归档/热衰减/审计
def test_decay_archives_with_summary_audit_and_hot_decay(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    old = t - 200 * 86400
    low = _mem(store, "很久以前的一件小事", ts=old, importance=0.2, salience=0.2, durability="normal",
               reinforcement=1.0, last_recalled_at=old)
    high = _mem(store, "非常重要的事", ts=old, importance=0.9, salience=0.9, durability="durable")
    pinned = _mem(store, "被置顶保护的旧事", ts=old, importance=0.2, salience=0.2, durability="normal",
                  meta={"pinned": True})
    imprint = _mem(store, "印记里的旧事", ts=old, importance=0.2, salience=0.2, durability="normal",
                   meta={"imprint": True})
    mnt = Maintenance(cfg, db, clock, store, tmp_path)
    res = mnt.decay("default", now=t)
    assert res["ok"] is True and res["archived"] >= 1
    lm = store.get_memory(low)
    assert lm.status == "archived"
    assert lm.archived_at == t
    assert lm.summary and "很久以前" in lm.summary
    assert len(lm.summary) <= 900
    # 热度衰减：1.0 * 0.5^(200/30) ≈ 0.0098，且不会再被同日重复叠加
    r1 = lm.reinforcement
    assert 0.0 <= r1 < 0.05
    mnt.decay("default", now=t)
    assert store.get_memory(low).reinforcement == pytest.approx(r1, abs=1e-6)
    # 高重要度不衰减
    hm = store.get_memory(high)
    assert hm.status == "active" and hm.importance == pytest.approx(0.9)
    # 置顶/印记保护：即使低重要度也不归档
    assert store.get_memory(pinned).status == "active"
    assert store.get_memory(imprint).status == "active"
    # 审计
    audit = [dict(r) for r in db.recent_audit(20)]
    assert any(a["action"] == "decay" and "archived" in a["detail"] for a in audit)
    # 归档后可检索、可恢复
    res2 = asyncio.run(Retriever(cfg, db, clock, store).recall("default", "很久以前", _ctx(), record=False))
    assert any(h.memory.id == low for h in res2.hits)
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)
    assert svc.restore("default", low, now=t)["ok"] is True

    # 关掉热衰减开关 → 不变
    db, cfg, store = _mk(tmp_path, clock, {"reinforcement_heat_decay_enabled": False})
    old2 = t - 200 * 86400
    mid = _mem(store, "另一件旧事", ts=old2, importance=0.2, reinforcement=1.0, last_recalled_at=old2)
    Maintenance(cfg, db, clock, store, tmp_path).decay("default", now=t)
    assert store.get_memory(mid).reinforcement == pytest.approx(1.0)


# ---------------------------------------------------------------------- P0-5 备份校验/恢复
def test_backup_verify_and_restore(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    _mem(store, "备份里的记忆", ts=t)
    mnt = Maintenance(cfg, db, clock, store, tmp_path)
    b = mnt.backup(force=True)
    assert b["ok"] and b["path"]
    ver = mnt.verify_backup()
    assert ver["ok"] is True
    assert ver["integrity"].lower() == "ok"
    assert "memories" in ver["tables"] and "events" in ver["tables"] and "summaries" in ver["tables"]
    assert ver["missing_tables"] == []
    assert mnt.list_backups()
    # 破坏性改动后，从备份恢复
    store.insert_memory(Memory(role_id="default", content="备份之后写入的", kind="fact",
                               audience="global", created_at=t, occurred_at=t))
    assert any("备份之后" in m.content for m in store.list_memories("default", limit=10))
    restored = mnt.restore_backup()
    assert restored["ok"] is True
    contents = [m.content for m in store.list_memories("default", limit=10)]
    assert "备份里的记忆" in contents
    assert not any("备份之后" in c for c in contents)
    # 不存在的文件 / 损坏文件
    assert mnt.verify_backup("nope.db") == {"ok": False, "reason": "NOT_FOUND", "path": "nope.db"}
    assert mnt.restore_backup("nope.db")["reason"] == "NOT_FOUND"
    bad = tmp_path / "bad.db"
    bad.write_text("not a sqlite file")
    vb = mnt.verify_backup(str(bad))
    assert vb["ok"] is False
    # 服务门面包装
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)
    assert svc.verify_backup(b["path"])["ok"] is True


# ---------------------------------------------------------------------- P1-1 检索同会话加成
def test_retrieval_scope_bonus(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    same = _mem(store, "阿明喜欢草莓蛋糕", ts=t, origin_umo=UMO_PRIV, origin_peer_id="10001",
                canonical_key="same")
    other = _mem(store, "阿明最爱吃草莓蛋糕", ts=t, origin_umo="aiocqhttp:FriendMessage:99999",
                 origin_peer_id="10001", canonical_key="other")
    ret = Retriever(cfg, db, clock, store)
    res = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False))
    hits = {h.memory.id: h for h in res.hits}
    assert same in hits and other in hits
    assert hits[same].breakdown.get("scope") == pytest.approx(0.05, abs=0.01)
    assert "scope" not in hits[other].breakdown
    assert hits[same].score > hits[other].score

    # 加成规模可配：scale=0.4 → 0.10
    cfg.set("retrieval_scope_bonus_scale", 0.4, persist=False)
    res2 = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False))
    same2 = next(h for h in res2.hits if h.memory.id == same)
    assert same2.breakdown.get("scope") == pytest.approx(0.10, abs=0.01)

    # 分级：群聊里跨会话但主体在场 → 半量；主体不在场 → 无加成
    cfg.set("retrieval_scope_bonus_scale", 0.2, persist=False)
    g_present = _mem(store, "阿明说周末想去露营", ts=t, origin_umo=UMO_GROUP2, origin_channel="group",
                     origin_peer_id="10002", origin_platform="aiocqhttp", canonical_key="g-present")
    g_absent = _mem(store, "群公告说周末去露营", ts=t, audience="global", subject_user_id="30003",
                    origin_umo=UMO_GROUP2, origin_channel="group", origin_peer_id="10002",
                    origin_platform="aiocqhttp", canonical_key="g-absent")
    gctx = _ctx(channel="group", umo=UMO_GROUP, peer="20002", group="90001", present={"10001", "20002"})
    res3 = asyncio.run(ret.recall("default", "露营", gctx, record=False))
    g_hits = {h.memory.id: h for h in res3.hits}
    assert g_present in g_hits and g_absent in g_hits
    assert g_hits[g_present].breakdown.get("scope") == pytest.approx(0.025, abs=0.005)
    assert "scope" not in g_hits[g_absent].breakdown


# ---------------------------------------------------------------------- P1-2 模糊纠错
def test_retrieval_fuzzy_correction(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    mid = _mem(store, "阿明最喜欢草莓蛋糕", ts=t)
    ret = Retriever(cfg, db, clock, store)
    # 错字查询“草霉”：无任何二元组命中，靠纠错到“草莓”找回
    res = asyncio.run(ret.recall("default", "草霉", _ctx(), record=False))
    assert any(h.memory.id == mid for h in res.hits)
    assert res.fuzzy_query == "草莓"
    assert all("+fuzzy" in h.reason for h in res.hits)
    # 关闭开关 → 不纠错
    cfg.set("retrieval_fuzzy_correction_enabled", False, persist=False)
    res2 = asyncio.run(ret.recall("default", "草霉", _ctx(), record=False))
    assert not res2.hits and res2.fuzzy_query == ""
    # 正常查询不触发纠错
    cfg.set("retrieval_fuzzy_correction_enabled", True, persist=False)
    res3 = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False))
    assert res3.fuzzy_query == ""


# ---------------------------------------------------------------------- P1-3 重排熔断 + 延迟预算
def test_rerank_circuit_breaker_and_latency_budget(tmp_path, clock, monkeypatch):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    _mem(store, "阿明喜欢草莓蛋糕", ts=t, canonical_key="a")
    _mem(store, "阿明也喜欢草莓奶油蛋糕", ts=t, canonical_key="b")
    ret = Retriever(cfg, db, clock, store)
    cfg.set("retrieval_rerank_enabled", True, persist=False)
    cfg.set("retrieval_rerank_circuit_threshold", 2, persist=False)
    cfg.set("retrieval_rerank_circuit_cooldown_seconds", 300, persist=False)
    calls = {"n": 0}

    async def boom(query, hits):
        calls["n"] += 1
        raise RuntimeError("rerank down")

    monkeypatch.setattr(ret, "_rerank", boom)
    # 第 1 次失败 → fails=1 (< threshold 2)
    r1 = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False, now=t))
    assert calls["n"] == 1 and r1.hits
    # 第 2 次失败 → fails=2 → 熔断打开
    r2 = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False, now=t))
    assert calls["n"] == 2 and r2.hits
    # 熔断期内不再调用 rerank
    r3 = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False, now=t + 10))
    assert calls["n"] == 2 and r3.hits
    # 冷却结束后恢复尝试；成功则重置熔断
    async def ok(query, hits):
        calls["n"] += 1
        return hits

    monkeypatch.setattr(ret, "_rerank", ok)
    r4 = asyncio.run(ret.recall("default", "草莓蛋糕", _ctx(), record=False, now=t + 400))
    assert calls["n"] == 3 and r4.hits
    assert not ret._rerank_circuit_open(t + 400)

    # 延迟预算：0 表示不限；极小预算时跳过 rerank 并标记
    cfg.set("retrieval_recall_latency_budget_ms", 1, persist=False)
    calls["n"] = 0
    ret2 = Retriever(cfg, db, clock, store)
    import time as _time

    orig_monotonic = _time.monotonic
    ticks = iter([0.0, 0.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0])
    try:
        _time.monotonic = lambda: next(ticks, 5.0)
        r5 = asyncio.run(ret2.recall("default", "草莓蛋糕", _ctx(), record=False, now=t + 800))
    finally:
        _time.monotonic = orig_monotonic
    assert calls["n"] == 0
    assert r5.latency_budget_exceeded is True and r5.hits


# ---------------------------------------------------------------------- P1-4 生动记忆/模糊印象/画像注入
def test_inject_vivid_fuzzy_and_portrait(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    # 新记忆（180 天内）、老记忆（>540 天）
    _mem(store, "阿明喜欢草莓蛋糕", ts=t - 5 * 86400, importance=0.6)
    old1 = _mem(store, "很久以前阿明养过一只仓鼠", ts=t - 600 * 86400, importance=0.6, canonical_key="old1")
    old2 = _mem(store, "很久以前阿明去过海边", ts=t - 700 * 86400, importance=0.6, canonical_key="old2")
    core = CoreMemoryManager(cfg, db, clock, store, None)
    pm = PersonaMemory(cfg, db, clock, store, None)
    ret = Retriever(cfg, db, clock, store)
    inj = MemoryInjector(cfg, db, clock, store, ret, core, pm)
    # 让画像生效
    from astrbot_plugin_humanoid_companion.memory.store import Portrait

    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="阿明是个温柔又爱吃甜点的人",
                                 confidence=0.9, evidence_count=5, updated_at=t, sensitivity="normal", meta={"inferred": True}))
    ctx = inj.make_context("default", UMO_PRIV, "10001", "你还记得草莓蛋糕和仓鼠吗", is_group=False, now=t)
    out = asyncio.run(inj.build(ctx, "你还记得草莓蛋糕和仓鼠吗", now=t))
    names = [b.name for b in out.blocks]
    assert "memory_portrait" in names
    text = "\n".join(b.text for b in out.blocks)
    assert "草莓蛋糕" in text
    assert "温柔" in text
    # 久远记忆：最多 fuzzy_impression_max_items 条模糊印象，且带“隐约记得”
    fuzzy_lines = [ln for ln in text.splitlines() if "隐约记得" in ln]
    assert len(fuzzy_lines) <= 2
    assert any("仓鼠" in ln or "海边" in ln for ln in fuzzy_lines) or "仓鼠" not in text

    # 关闭语气抽象 → 用“大约 YYYY-MM-DD”
    cfg.set("inject_tone_abstraction_enabled", False, persist=False)
    cfg.set("fuzzy_impression_max_items", 1, persist=False)
    out2 = asyncio.run(inj.build(ctx, "你还记得草莓蛋糕和仓鼠吗", now=t))
    text2 = "\n".join(b.text for b in out2.blocks)
    assert "大约" in text2
    assert text2.count("大约") <= 1

    # 群聊屏蔽 private 画像
    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="私密画像内容",
                                 confidence=0.9, evidence_count=5, updated_at=t, sensitivity="private", meta={}))
    ctx_g = inj.make_context("default", UMO_GROUP, "10001", "草莓蛋糕", is_group=True, now=t, at_bot=True)
    out_g = asyncio.run(inj.build(ctx_g, "草莓蛋糕", now=t))
    text_g = "\n".join(b.text for b in out_g.blocks)
    assert "私密画像内容" not in text_g

    # 无召回提示：no_recall_hint_enabled 生效
    cfg.set("no_recall_hint_enabled", True, persist=False)
    ctx_e = inj.make_context("default", UMO_PRIV2, "20002", "完全无关的内容", is_group=False, now=t)
    out_e = asyncio.run(inj.build(ctx_e, "完全无关的内容", now=t))
    assert out_e.empty_notice is True
    cfg.set("no_recall_hint_enabled", False, persist=False)
    cfg.set("inject_empty_recall_notice", False, persist=False)
    out_e2 = asyncio.run(inj.build(ctx_e, "完全无关的内容", now=t))
    assert out_e2.empty_notice is False


def test_inject_portrait_confidence_threshold_and_freshness(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    pm = PersonaMemory(cfg, db, clock, store, None)
    from astrbot_plugin_humanoid_companion.memory.store import Portrait

    # 低置信（0.6 < 0.75）不注入
    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="低置信印象", confidence=0.6,
                                 updated_at=t, sensitivity="normal", meta={"inferred": True}))
    assert pm.portrait_line("default", "10001", ctx=_ctx(), now=t) == ""
    # 高置信注入
    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="高置信印象", confidence=0.9,
                                 updated_at=t, sensitivity="normal", meta={"inferred": True}))
    assert "高置信印象" in pm.portrait_line("default", "10001", ctx=_ctx(), now=t)
    # 旧推断画像超过 freshness 天不再注入
    old = t - 120 * 86400
    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="过期的推断", confidence=0.95,
                                 updated_at=old, sensitivity="normal", meta={"inferred": True}))
    assert pm.portrait_line("default", "10001", ctx=_ctx(), now=t) == ""
    # 群聊屏蔽 private
    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="私密画像", confidence=0.95,
                                 updated_at=t, sensitivity="private", meta={}))
    assert pm.portrait_line("default", "10001", ctx=_ctx("group", UMO_GROUP, peer="90001", group="90001"), now=t) == ""
    # 百分比写法兼容（旧配置）
    cfg.set("portrait_usage_min_confidence", 95.0, persist=False)
    store.save_portrait(Portrait(role_id="default", user_id="10001", summary="百分制", confidence=0.9,
                                 updated_at=t, sensitivity="normal", meta={}))
    assert pm.portrait_line("default", "10001", ctx=_ctx(), now=t) == ""


# ---------------------------------------------------------------------- P1-5 人物卡/权重衰减/印记保护
def test_persona_weight_decay_imprint_and_limits(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    pm = PersonaMemory(cfg, db, clock, store, None)
    from astrbot_plugin_humanoid_companion.memory.store import PersonCard

    store.save_persona_card(PersonCard(role_id="default", user_id="10001", imprint="阿明",
                                       traits=["阿明", "喜欢草莓"], weight=80.0, updated_at=t, created_at=t))
    assert pm.weight_for("default", "10001", now=t) == pytest.approx(80.0)
    # 300 天后：80 * 0.5^(300/30) ≈ 0.078
    assert pm.weight_for("default", "10001", now=t + 300 * 86400) == pytest.approx(80.0 * 0.5 ** 10, abs=0.01)

    # 印记保护：新特质不把印记挤出
    for i in range(10):
        store.add_assertion("default", user_id="10001", statement=f"新特质{i}号内容", kind="fact", confidence=0.9, ts=t)
    added = pm.absorb("default", "10001", now=t)
    assert added >= 1
    card = store.get_persona_card("default", "10001")
    assert card.imprint == "阿明"
    assert card.traits[0] == "阿明"
    assert len(card.traits) <= 6
    assert all(len(x) <= 90 for x in card.traits)
    rendered = pm.render("default", "10001", _ctx(), max_tokens=0)
    assert len(rendered) <= 420

    # card_for 每项字符上限
    store.save_persona_card(PersonCard(role_id="default", user_id="10001", imprint="阿明",
                                       traits=["阿明", "超长" * 100], weight=80.0, updated_at=t, created_at=t))
    card2 = pm.card_for("default", "10001", _ctx())
    assert all(len(x) <= 90 for x in card2.traits)
    assert "阿明" in card2.traits


def test_persona_imprint_keep_forever_off(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock, {"persona_imprint_keep_forever": False})
    t = clock.ts()
    pm = PersonaMemory(cfg, db, clock, store, None)
    from astrbot_plugin_humanoid_companion.memory.store import PersonCard

    store.save_persona_card(PersonCard(role_id="default", user_id="10001", imprint="旧印记",
                                       traits=["新特质1", "新特质2", "新特质3", "新特质4", "新特质5", "新特质6"],
                                       weight=10.0, updated_at=t, created_at=t))
    card = pm.card_for("default", "10001", _ctx())
    # 关闭保护后不再强行把旧印记塞回 traits
    assert "旧印记" not in card.traits


# ---------------------------------------------------------------------- P1-6 核心记忆约束
def test_core_memory_chars_filter_and_updated_date(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    _mem(store, "阿明喜欢草莓蛋糕" * 20, ts=t, importance=0.9, confidence=0.9, durability="durable",
         canonical_key="core1")
    cfg.set("core_max_block_chars", 30, persist=False)
    cfg.set("core_max_chars", 80, persist=False)
    cfg.set("core_include_updated_date", True, persist=False)
    cfg.set("core_content_filter_patterns", "秘密,密码", persist=False)
    core = CoreMemoryManager(cfg, db, clock, store, None)
    n = core.auto_distill("default", now=t)
    assert n >= 1
    blocks = store.list_core_blocks("default", "10001")
    assert all(len(b["content"]) <= 30 for b in blocks)
    rendered = core.render("default", _ctx(), user_id="10001", max_tokens=0)
    assert len(rendered) <= 80
    assert "更新于" in rendered
    # 过滤规则：命中正则在 distill / render / set_block 均不写入
    _mem(store, "这是我的秘密内容", ts=t, importance=0.95, confidence=0.9, durability="durable", canonical_key="core2")
    n2 = core.auto_distill("default", now=t)
    blocks2 = store.list_core_blocks("default", "10001")
    assert not any("秘密" in b["content"] for b in blocks2)
    assert core.set_block("default", "秘密", "密码是123", user_id="10001") == 0
    assert core.set_block("default", "正常", "阿明喜欢草莓蛋糕", user_id="10001") > 0
    rendered2 = core.render("default", _ctx(), user_id="10001", max_tokens=0)
    assert "秘密" not in rendered2 and "密码" not in rendered2
    # 关闭日期 → 不附带“更新于”
    cfg.set("core_include_updated_date", False, persist=False)
    rendered3 = core.render("default", _ctx(), user_id="10001", max_tokens=0)
    assert "更新于" not in rendered3


# ---------------------------------------------------------------------- P1-7 总结配置接线
def _summary_provider(payload=None):
    payload = payload or {
        "summary": "阿明喜欢草莓蛋糕" * 400,
        "assertions": [{"about": "user", "statement": "阿明喜欢草莓蛋糕", "kind": "preference", "confidence": 0.9}],
        "self_experience": "今天很开心" * 100,
        "topics": ["草莓蛋糕"],
        "open_loops": [],
    }
    return FakeProvider(response=json.dumps(payload, ensure_ascii=False))


def test_summarizer_chars_evidence_and_assertions_switch(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    for i in range(4):
        store.insert_event("default", UMO_PRIV, sender_id="10001", text=f"阿明说他喜欢草莓蛋糕第{i}次", ts=t + i)
    cfg.set("summary_max_summary_chars", 60, persist=False)
    cfg.set("summary_self_experience_max_chars", 20, persist=False)
    cfg.set("summary_evidence_events", 2, persist=False)
    provider = _summary_provider()
    s = Summarizer(cfg, db, clock, provider, store)
    out = asyncio.run(s.summarize("default", UMO_PRIV, force=True))
    assert out.ok is True
    assert len(out.summary) <= 60
    mems = store.list_memories("default", limit=20)
    self_mems = [m for m in mems if m.audience == "global"]
    assert self_mems and all(len(m.content) <= 20 for m in self_mems)
    # 证据事件只保留最后 summary_evidence_events 个
    used = [m for m in mems if "草莓蛋糕" in m.content and m.audience != "global"]
    assert used
    assert all(len(m.evidence_event_ids) <= 2 for m in used), [m.evidence_event_ids for m in used]

    # assertions_enabled=False：不写断言，但仍写摘要/自身体验
    db2, cfg2, store2 = _mk(tmp_path / "b", clock, {"assertions_enabled": False})
    for i in range(3):
        store2.insert_event("default", UMO_PRIV, sender_id="10001", text=f"阿明说他喜欢草莓蛋糕第{i}次", ts=t + i)
    plain = _summary_provider({
        "summary": "阿明喜欢草莓蛋糕",
        "assertions": [{"about": "user", "statement": "阿明喜欢草莓蛋糕", "kind": "preference", "confidence": 0.9}],
        "self_experience": "",
        "topics": ["草莓蛋糕"],
        "open_loops": [],
    })
    s2 = Summarizer(cfg2, db2, clock, plain, store2)
    out2 = asyncio.run(s2.summarize("default", UMO_PRIV, force=True))
    assert out2.ok is True
    assert out2.assertions == []
    assert store2.db._one("SELECT COUNT(*) AS c FROM memory_assertions")["c"] == 0
    # 摘要文本仍写入 summaries；话题仍记入 open_loops
    row = store2.db._one("SELECT text FROM summaries ORDER BY id DESC LIMIT 1")
    assert row is not None and "草莓蛋糕" in str(row["text"])
    assert any("草莓蛋糕" in lp.topic for lp in store2.list_open_loops("default", status="open"))


def test_summarizer_worthiness_topic_segmentation_and_daily_tokens(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    # 低信息事件 → NOT_WORTHY
    for txt in ("嗯嗯", "哈哈"):
        store.insert_event("default", UMO_PRIV, sender_id="10001", text=txt, ts=t)
    s = Summarizer(cfg, db, clock, _summary_provider(), store)
    out = asyncio.run(s.summarize("default", UMO_PRIV, force=False))
    assert out.reason == "NOT_WORTHY"
    assert len(s.provider.calls) == 0
    # force 跳过门控
    out_force = asyncio.run(s.summarize("default", UMO_PRIV, force=True))
    assert out_force.ok is True

    # 话题分段：换话题提示词切段，prompt 出现“话题段”
    db2, cfg2, store2 = _mk(tmp_path / "t", clock)
    for txt in ("阿明喜欢草莓蛋糕", "另外阿明周末要去爬山"):
        store2.insert_event("default", UMO_PRIV, sender_id="10001", text=txt, ts=t)
    provider = _summary_provider()
    s2 = Summarizer(cfg2, db2, clock, provider, store2)
    prompt = s2.build_prompt("default", UMO_PRIV, store2.recent_events("default", UMO_PRIV, limit=10),
                             segments=s2._segment_events(store2.recent_events("default", UMO_PRIV, limit=10)))
    assert "话题段 1" in prompt and "话题段 2" in prompt
    # 关闭分段 → 无“话题段”
    cfg2.set("summary_topic_segmentation_enabled", False, persist=False)
    out3 = asyncio.run(s2.summarize("default", UMO_PRIV, force=True))
    assert out3.ok is True
    assert "话题段" not in provider.calls[-1]["prompt"]

    # 每日 token 预算：当天已用超限 → DAILY_TOKEN_LIMIT
    db3, cfg3, store3 = _mk(tmp_path / "d", clock)
    for i in range(3):
        store3.insert_event("default", UMO_PRIV, sender_id="10001", text=f"阿明说他喜欢草莓蛋糕第{i}次", ts=t + i)
    cfg3.set("summary_daily_max_tokens", 5, persist=False)
    provider3 = _summary_provider()
    s3 = Summarizer(cfg3, db3, clock, provider3, store3)
    db3.set_meta(f"memory.summary_tokens.{s3._day_key()}", {"tokens": 10})
    out4 = asyncio.run(s3.summarize("default", UMO_PRIV, force=False))
    assert out4.reason == "DAILY_TOKEN_LIMIT"
    assert len(provider3.calls) == 0
    # force 跳过日预算仍可执行，并记账；预算充足时正常触发
    cfg3.set("summary_daily_max_tokens", 5000, persist=False)
    out5 = asyncio.run(s3.summarize("default", UMO_PRIV, force=False))
    assert out5.ok is True
    day_used = s3._day_budget_used()
    assert day_used > 10
    assert db3.get_meta(f"memory.summary_tokens.{s3._day_key()}", {})["tokens"] == day_used
    # 预算为 0 表示不限
    db4, cfg4, store4 = _mk(tmp_path / "e", clock)
    for i in range(2):
        store4.insert_event("default", UMO_PRIV, sender_id="10001", text=f"阿明说他喜欢草莓蛋糕第{i}次", ts=t + i)
    cfg4.set("summary_daily_max_tokens", 0, persist=False)
    s4 = Summarizer(cfg4, db4, clock, _summary_provider(), store4)
    assert asyncio.run(s4.summarize("default", UMO_PRIV, force=False)).ok is True


def test_summarizer_coalesce_quiet_seconds(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    for i in range(2):
        store.insert_event("default", UMO_PRIV, sender_id="10001", text=f"阿明说他喜欢草莓蛋糕第{i}次", ts=t + i)
    cfg.set("summary_min_events", 2, persist=False)
    cfg.set("summary_coalesce_quiet_seconds", 60, persist=False)
    cfg.set("summary_coalesce_max_wait_seconds", 600, persist=False)
    s = Summarizer(cfg, db, clock, _summary_provider(), store)
    # 会话刚结束 10 秒 → 仍在静默合并期，不触发
    ok, why = s.should_summarize("default", UMO_PRIV)
    assert ok is False and why == "COALESCING"
    # 静默满 60 秒 → 触发
    clock.advance(seconds=70)
    ok2, why2 = s.should_summarize("default", UMO_PRIV)
    assert ok2 is True and why2 == "min_events"
    # 持续有新消息但超过 max_wait：强制触发
    db2, cfg2, store2 = _mk(tmp_path / "m", clock)
    now_t = clock.ts()
    store2.insert_event("default", UMO_PRIV, sender_id="10001", text="阿明说他喜欢草莓蛋糕", ts=now_t)
    store2.insert_event("default", UMO_PRIV, sender_id="10001", text="阿明说他喜欢草莓蛋糕呀", ts=now_t + 500)
    cfg2.set("summary_min_events", 2, persist=False)
    cfg2.set("summary_coalesce_quiet_seconds", 3600, persist=False)
    cfg2.set("summary_coalesce_max_wait_seconds", 600, persist=False)
    s2 = Summarizer(cfg2, db2, clock, _summary_provider(), store2)
    # clock 在 now_t+500+10：距最后事件 10 秒（静默期），但距最早未总结事件 510 秒 < 600 → 仍等待
    clock.when = clock.when.replace(microsecond=0)
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    clock.when = datetime.fromtimestamp(now_t + 510, tz)
    ok3, why3 = s2.should_summarize("default", UMO_PRIV)
    assert ok3 is False and why3 == "COALESCING"
    clock.when = datetime.fromtimestamp(now_t + 620, tz)
    ok4, why4 = s2.should_summarize("default", UMO_PRIV)
    assert ok4 is True


# ---------------------------------------------------------------------- P1-8 服务：forget 审计 / tools 新方法
def test_tools_query_correct_core_memory_person_weight(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    mid = _mem(store, "阿明喜欢草莓蛋糕", ts=t, origin_umo=UMO_PRIV, origin_peer_id="10001")
    arch = _mem(store, "阿明以前喜欢草莓蛋糕", ts=t, canonical_key="arch")
    m = store.get_memory(arch)
    m.status = "archived"
    m.archived_at = t
    store.save_memory(m)
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)

    # query：带 id/受众/状态，含归档
    q = svc.tools.query(UMO_PRIV, "10001", query="草莓蛋糕")
    assert "#%d" % mid in q and "active" in q and "#%d" % arch in q and "archived" in q
    q_no_arch = svc.tools.query(UMO_PRIV, "10001", query="草莓蛋糕", include_archived=False)
    assert "#%d" % arch not in q_no_arch
    # 群聊查询：不能读到私聊 user 记忆（主体不在场）
    q_group = svc.tools.query(UMO_GROUP, "20002", query="草莓蛋糕")
    assert "阿明喜欢草莓蛋糕" not in q_group

    # correct：改内容走 supersedes 链（旧记录置 superseded，新记录承载更正），重新可检索
    out = svc.tools.correct(UMO_PRIV, "10001", mid, content="阿明最喜欢草莓蛋糕和奶油", importance=0.9)
    assert "已更正" in out and "superseded" in out
    old = store.get_memory(mid)
    assert old.status == "superseded"
    fresh_id = int(old.supersedes_id)
    assert fresh_id and fresh_id != mid
    fresh = store.get_memory(fresh_id)
    assert "奶油" in fresh.content and "草莓蛋糕" in fresh.content
    assert fresh.importance == pytest.approx(0.9)
    assert fresh.supersedes_id == mid
    assert fresh.meta.get("corrected_at") == t
    assert fresh.meta.get("corrected_from") == mid
    assert any(h.memory.id == fresh_id for h in asyncio.run(
        Retriever(cfg, db, clock, store).recall("default", "奶油", _ctx(), record=False)).hits)
    assert any(a["action"] == "correct" for a in svc.audit(limit=10))
    assert any(a["action"] == "correct" and ("->%d" % fresh_id) in a["detail"] for a in svc.audit(limit=10))
    # 仅改字段（重要度）→ 原地更新同一条记录
    out2 = svc.tools.correct(UMO_PRIV, "10001", fresh_id, importance=0.5)
    assert "已更正" in out2 and ("#%d" % fresh_id) in out2
    assert store.get_memory(fresh_id).importance == pytest.approx(0.5)
    # 无权限（别人的私聊记忆）
    other = _mem(store, "小红的私密事", ts=t, subject_user_id="20002", origin_umo=UMO_PRIV2,
                 origin_peer_id="20002", canonical_key="other")
    out_deny = svc.tools.correct(UMO_PRIV, "10001", other, content="篡改")
    assert "没有权限" in out_deny
    assert store.get_memory(other).content == "小红的私密事"
    # 不存在的 id
    assert "没找到" in svc.tools.correct(UMO_PRIV, "10001", 999999, content="x")

    # core_memory：add/list/pin/delete
    add = svc.tools.core_memory(UMO_PRIV, "10001", action="add", label="喜好", content="阿明喜欢草莓蛋糕")
    assert "已记入" in add
    listed = svc.tools.core_memory(UMO_PRIV, "10001", action="list")
    assert "喜好" in listed and "草莓蛋糕" in listed
    bid = int(listed.split("#")[1].split()[0])
    assert "置顶" in svc.tools.core_memory(UMO_PRIV, "10001", action="pin", block_id=bid)
    assert "[置顶]" in svc.tools.core_memory(UMO_PRIV, "10001", action="list")
    assert "已删除" in svc.tools.core_memory(UMO_PRIV, "10001", action="delete", block_id=bid)
    assert "还没有" in svc.tools.core_memory(UMO_PRIV, "10001", action="list")

    # person_weight：设置后 weight_for 生效
    set_out = svc.tools.person_weight(UMO_PRIV, "10001", set_value=77)
    assert "77" in set_out
    assert svc.persona_memory.weight_for("default", "10001", now=t) == pytest.approx(77.0)
    got = svc.tools.person_weight(UMO_PRIV, "10001")
    assert "77" in got
    # 群聊里需指定对象
    assert "要查谁" in svc.tools.person_weight(UMO_GROUP, "", target_user_id="")
    # 开关关闭
    cfg.set("tool_query_enabled", False, persist=False)
    assert "未启用" in svc.tools.query(UMO_PRIV, "10001", query="草莓")
    cfg.set("tool_correct_enabled", False, persist=False)
    assert "未启用" in svc.tools.correct(UMO_PRIV, "10001", mid, content="x")
    # core_memory 还受 core_llm_management_enabled / mode 约束（工具调用属于显式管理）
    cfg.set("tool_core_memory_enabled", True, persist=False)
    cfg.set("core_llm_management_enabled", False, persist=False)
    assert "未启用" in svc.tools.core_memory(UMO_PRIV, "10001", action="list")
    cfg.set("core_llm_management_enabled", True, persist=False)
    cfg.set("core_llm_management_mode", "disabled", persist=False)
    assert "未启用" in svc.tools.core_memory(UMO_PRIV, "10001", action="list")
    cfg.set("tool_core_memory_enabled", False, persist=False)
    assert "未启用" in svc.tools.core_memory(UMO_PRIV, "10001", action="list")
    cfg.set("tool_person_weight_enabled", False, persist=False)
    assert "未启用" in svc.tools.person_weight(UMO_PRIV, "10001")


# ---------------------------------------------------------------------- 服务 forget 审计 / after_turn drain
def test_service_forget_audit_and_after_turn_drain(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    mid = _mem(store, "阿明喜欢草莓蛋糕", ts=t)
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)
    assert svc.forget("default", mid) is True
    assert store.get_memory(mid).status == "deleted"
    assert any(a["action"] == "forget" for a in svc.audit(limit=10))
    # 别人角色的 id 不能删
    assert svc.forget("other", mid) is False

    # after_turn：本会话总结后，drain 其它会话积压（用 provider 返回合法 JSON）
    db2, cfg2, store2 = _mk(tmp_path / "s", clock, {"summary_min_events": 2, "summary_auto_drain_enabled": True})
    for i in range(2):
        store2.insert_event("default", UMO_PRIV, sender_id="10001", text=f"阿明说他喜欢草莓蛋糕第{i}次", ts=t)
    # 另一个会话只有 1 条事件（低于 min_events，但 interval 已过会触发）
    store2.insert_event("default", UMO_GROUP, sender_id="10001", text="群里有人问周末去哪玩", ts=t)
    provider = _summary_provider()
    svc2 = MemoryService(cfg2, db2, clock, provider=provider, data_dir=tmp_path / "s")
    out = asyncio.run(svc2.after_turn("default", UMO_PRIV, is_group=False, now=t))
    assert out["summary"] == "min_events" or out["summary"] == "OK"
    assert out.get("drain", {}).get("sessions", 0) >= 1
    assert len(provider.calls) >= 2


# ---------------------------------------------------------------------- 自然语言/直接 API 快速冒烟
def test_memory_service_search_includes_archived_and_hint(tmp_path, clock):
    db, cfg, store = _mk(tmp_path, clock)
    t = clock.ts()
    mid = _mem(store, "阿明喜欢草莓蛋糕", ts=t)
    m = store.get_memory(mid)
    m.status = "archived"
    m.archived_at = t
    store.save_memory(m)
    svc = MemoryService(cfg, db, clock, data_dir=tmp_path)
    out = asyncio.run(svc.search("default", "草莓蛋糕", umo=UMO_PRIV, user_id="10001"))
    assert out["hits"] and out["hits"][0]["memory_id"] == mid
    assert out["fuzzy_query"] == ""
    assert "latency_budget_exceeded" in out
