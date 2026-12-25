"""M2 记忆系统测试：受众/披露、守卫、分类、存储、写入、总结、检索、注入、核心/人物卡、维护、历史导入、服务。"""

from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.provider import LLMResult
from astrbot_plugin_humanoid_companion.memory.audience import (
    DisclosureContext,
    R_CROSS_CHANNEL,
    R_CROSS_CHANNEL_OFF,
    R_CROSS_GROUP,
    R_CROSS_GROUP_OFF,
    R_DISCLOSURE_NOT_SUBJECT,
    R_EXPLICIT_DISCLOSURE,
    R_EXPLICIT_DISCLOSURE_REQUIRED,
    R_EXPLICIT_PERMISSION_REQUIRED,
    R_GLOBAL,
    R_GROUP_TO_PRIVATE,
    R_PRIVATE_PAIR,
    R_PRIVATE_PAIR_MISMATCH,
    R_SUBJECT_ABSENT,
    RecallContext,
    decide_visibility,
    derive_audience,
    detect_disclosure,
    parse_umo,
    stricter_sensitivity,
)
from astrbot_plugin_humanoid_companion.memory.classify import (
    classify_assertion,
    default_audience_sensitivity,
    first_person_check,
    has_sensitive,
    redact_sensitive,
    tighten,
)
from astrbot_plugin_humanoid_companion.memory.core_memory import CoreMemoryManager
from astrbot_plugin_humanoid_companion.memory.guards import (
    cross_window_context,
    group_capture_allowed,
    is_low_information,
    low_info_decision,
    recent_facts,
    topic_shift_decision,
)
from astrbot_plugin_humanoid_companion.memory.history_import import HistoryImporter
from astrbot_plugin_humanoid_companion.memory.inject import MemoryInjector
from astrbot_plugin_humanoid_companion.memory.maintenance import Maintenance
from astrbot_plugin_humanoid_companion.memory.persona_memory import PersonaMemory
from astrbot_plugin_humanoid_companion.memory.retrieval import Retriever
from astrbot_plugin_humanoid_companion.memory.service import MemoryService
from astrbot_plugin_humanoid_companion.memory.store import Memory, MemoryStore
from astrbot_plugin_humanoid_companion.memory.summarizer import Summarizer
from astrbot_plugin_humanoid_companion.memory.writer import MemoryWriter

from .conftest import FakeClock, FakeProvider

UMO_PRIV = "aiocqhttp:FriendMessage:10001"
UMO_PRIV2 = "aiocqhttp:FriendMessage:20002"
UMO_GROUP = "aiocqhttp:GroupMessage:90001"
UMO_GROUP2 = "aiocqhttp:GroupMessage:90002"


# ---------------------------------------------------------------------- 辅助
def _ctx(channel="private", umo=UMO_PRIV, peer="10001", group="", present=None, disclosure=None):
    return RecallContext(
        role_id="default",
        platform="aiocqhttp",
        umo=umo,
        channel=channel,
        peer_id=peer,
        group_id=group,
        present_user_ids=set(present or ()),
        disclosure=disclosure or DisclosureContext(),
    )


def _mem(**kw):
    base = dict(
        role_id="default",
        audience="user",
        sensitivity="normal",
        subject_user_id="10001",
        origin_channel="private",
        origin_peer_id="10001",
        origin_platform="aiocqhttp",
        origin_umo=UMO_PRIV,
        cross_scene_safe=False,
        status="active",
        kind="fact",
        content="测试记忆",
        created_at=1000,
        occurred_at=1000,
        importance=0.5,
        durability="normal",
        salience=0.5,
        confidence=0.8,
        recall_count=0,
        reinforcement=0.0,
        last_seen_at=1000,
    )
    base.update(kw)
    if "user_id" not in kw:
        base["user_id"] = base.get("subject_user_id") or ""
    return SimpleNamespace(**base)


def _mk_store(tmp_path, clock, raw=None):
    from astrbot_plugin_humanoid_companion.core.db import Database

    db = Database(tmp_path / "companion.db")
    cfg = Config({"data_dir": str(tmp_path), **(raw or {})})
    return db, cfg, MemoryStore(db, cfg, clock)


def _add_mem(
    store,
    content,
    *,
    role_id="default",
    kind="fact",
    audience="user",
    subject_user_id="10001",
    origin_umo=UMO_PRIV,
    origin_channel="private",
    origin_peer_id="10001",
    origin_platform="aiocqhttp",
    ts=0,
    session=True,
    **kw,
):
    mem = Memory(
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
    mid = store.insert_memory(mem)
    if session:
        store.add_session(
            mid, role_id, origin_umo, channel=origin_channel, peer_id=origin_peer_id, via="said", ts=ts
        )
    return mid


# ---------------------------------------------------------------------- 受众/披露
def test_parse_umo_and_derive_audience():
    assert parse_umo(UMO_GROUP) == ("aiocqhttp", "GroupMessage", "90001")
    assert derive_audience(sensitivity="normal", provenance_channels=["private"], has_subject=True) == "user"
    assert derive_audience(sensitivity="normal", provenance_channels=["group"], has_subject=True) == "group"
    assert derive_audience(sensitivity="normal", provenance_channels=["group", "private"], has_subject=True) == "group"
    assert derive_audience(sensitivity="private", provenance_channels=["group"], has_subject=True) == "private"
    assert derive_audience(sensitivity="normal", provenance_channels=["private"], has_subject=False) == "global"
    assert stricter_sensitivity("normal", "private") == "private"
    assert stricter_sensitivity("private", "secret") == "secret"


def test_visibility_global_and_private():
    cfg = Config({})
    m = _mem(audience="global", subject_user_id="", origin_channel="group", origin_peer_id="90001")
    assert decide_visibility(m, _ctx("group", UMO_GROUP, group="90001"), cfg) == (True, R_GLOBAL)

    m = _mem(audience="private", subject_user_id="10001")
    assert decide_visibility(m, _ctx("private", UMO_PRIV, peer="10001"), cfg) == (True, R_PRIVATE_PAIR)
    assert decide_visibility(m, _ctx("private", UMO_PRIV2, peer="20002"), cfg) == (
        False,
        R_PRIVATE_PAIR_MISMATCH,
    )


def test_visibility_private_in_group_needs_explicit_disclosure():
    cfg = Config({})
    m = _mem(audience="private", subject_user_id="10001")
    # 群聊默认不可见
    assert decide_visibility(m, _ctx("group", UMO_GROUP, peer="90001", group="90001", present={"10001"}), cfg) == (
        False,
        R_EXPLICIT_DISCLOSURE_REQUIRED,
    )
    # 非主体要求披露 → 拒绝
    d = DisclosureContext(explicit=True, sender_id="20002", permission=False)
    assert decide_visibility(
        m, _ctx("group", UMO_GROUP, peer="90001", group="90001", present={"10001"}, disclosure=d), cfg
    ) == (False, R_DISCLOSURE_NOT_SUBJECT)
    # 主体主动要求 → 当次披露
    d = DisclosureContext(explicit=True, sender_id="10001", permission=False)
    assert decide_visibility(
        m, _ctx("group", UMO_GROUP, peer="90001", group="90001", present={"10001"}, disclosure=d), cfg
    ) == (True, R_EXPLICIT_DISCLOSURE)


def test_visibility_secret_requires_permission():
    cfg = Config({})
    m = _mem(audience="private", sensitivity="secret", subject_user_id="10001")
    d = DisclosureContext(explicit=True, sender_id="10001", permission=False)
    assert decide_visibility(
        m, _ctx("group", UMO_GROUP, peer="90001", group="90001", present={"10001"}, disclosure=d), cfg
    ) == (False, R_EXPLICIT_PERMISSION_REQUIRED)
    d = DisclosureContext(explicit=True, sender_id="10001", permission=True)
    assert decide_visibility(
        m, _ctx("group", UMO_GROUP, peer="90001", group="90001", present={"10001"}, disclosure=d), cfg
    ) == (True, R_EXPLICIT_DISCLOSURE)


def test_visibility_disclosure_switch_off():
    cfg = Config({})
    cfg.set("private_disclosure_enabled", False, persist=False)
    m = _mem(audience="private", subject_user_id="10001")
    d = DisclosureContext(explicit=True, sender_id="10001", permission=True)
    allowed, reason = decide_visibility(
        m, _ctx("group", UMO_GROUP, peer="90001", group="90001", present={"10001"}, disclosure=d), cfg
    )
    assert allowed is False
    assert reason == "PRIVATE_ONLY"


def test_visibility_user_and_group_cross_flags():
    cfg = Config({})
    # user 记忆：私聊同一人可见；群聊需在场或 cross_scene_safe
    m = _mem(audience="user", subject_user_id="10001", origin_channel="private", origin_peer_id="10001")
    assert decide_visibility(m, _ctx("group", UMO_GROUP, group="90001", present={"10001"}), cfg)[0] is True
    assert decide_visibility(m, _ctx("group", UMO_GROUP, group="90001", present=set()), cfg) == (
        False,
        R_SUBJECT_ABSENT,
    )
    m_safe = _mem(audience="user", subject_user_id="10001", cross_scene_safe=True)
    assert decide_visibility(m_safe, _ctx("group", UMO_GROUP, group="90001", present=set()), cfg)[0] is True

    # 跨群：默认开
    m_group = _mem(audience="group", subject_user_id="", origin_channel="group", origin_peer_id="90001")
    assert decide_visibility(m_group, _ctx("group", UMO_GROUP2, group="90002"), cfg) == (True, R_CROSS_GROUP)
    cfg.set("memory_cross_group_enabled", False, persist=False)
    assert decide_visibility(m_group, _ctx("group", UMO_GROUP2, group="90002"), cfg) == (
        False,
        R_CROSS_GROUP_OFF,
    )


def test_visibility_group_to_private_and_cross_channel_switch():
    cfg = Config({})
    m = _mem(audience="group", subject_user_id="", origin_channel="group", origin_peer_id="90001")
    # 群成员可在私聊提及
    ctx = _ctx("private", UMO_PRIV, peer="10001")
    assert decide_visibility(m, ctx, cfg, members={"10001"}) == (True, R_GROUP_TO_PRIVATE)
    assert decide_visibility(m, ctx, cfg, members={"20002"})[0] is False

    cfg.set("memory_cross_private_group_enabled", False, persist=False)
    assert decide_visibility(m, ctx, cfg, members={"10001"}) == (False, R_CROSS_CHANNEL_OFF)

    # 私聊 → 群聊
    cfg = Config({})
    m_priv = _mem(audience="user", subject_user_id="10001", origin_channel="private", origin_peer_id="10001")
    ctx_group = _ctx("group", UMO_GROUP, group="90001", present={"10001"})
    assert decide_visibility(m_priv, ctx_group, cfg) == (True, R_CROSS_CHANNEL)
    cfg.set("memory_cross_private_group_enabled", False, persist=False)
    assert decide_visibility(m_priv, ctx_group, cfg) == (False, R_CROSS_CHANNEL_OFF)


def test_detect_disclosure_cases():
    cfg = Config({})
    # 群聊 + 主体 @ + 转述请求
    d = detect_disclosure("我私聊跟你说过的那件事，跟大家说说吧", is_group=True, sender_id="10001", at_bot=True, cfg=cfg)
    assert d.explicit is True and d.sender_id == "10001"
    # 无 @（require_at=true）不触发
    d = detect_disclosure("我私聊跟你说过的那件事，跟大家说说吧", is_group=True, sender_id="10001", at_bot=False, cfg=cfg)
    assert d.explicit is False
    # 只是闲聊天气不触发
    d = detect_disclosure("今天天气怎么样", is_group=True, sender_id="10001", at_bot=True, cfg=cfg)
    assert d.explicit is False
    # secret 需要许可词
    d = detect_disclosure("我私聊告诉你的事，可以跟大家说", is_group=True, sender_id="10001", at_bot=True, cfg=cfg)
    assert d.explicit is True and d.permission is True
    # 私聊不触发披露
    d = detect_disclosure("我私聊跟你说过的事，可以公开", is_group=False, sender_id="10001", cfg=cfg)
    assert d.explicit is False


def test_tighten_only_restricts():
    assert tighten("group", "normal", channel="group", text="大家好") == ("group", "normal")
    assert tighten("global", "normal", channel="group", text="我的密码是123456")[0] == "private"
    assert tighten("global", "private", channel="private") == ("private", "private")
    assert tighten("user", "secret", channel="private") == ("private", "secret")
    assert tighten("global", "normal", channel="private", is_bot=True) == ("global", "normal")


def test_default_audience_sensitivity_and_redact():
    assert default_audience_sensitivity("我喜欢草莓", channel="private") == ("user", "normal")
    assert default_audience_sensitivity("我喜欢草莓", channel="group") == ("group", "normal")
    assert default_audience_sensitivity("我的密码是 123456", channel="private") == ("private", "secret")
    assert default_audience_sensitivity("我最近身体不舒服", channel="private") == ("private", "private")
    assert has_sensitive("我最近身体不舒服") is True
    assert redact_sensitive("我的密码是 123456") != "我的密码是 123456"


def test_first_person_and_classify_assertion():
    assert first_person_check("阿明喜欢吃草莓", "我最喜欢吃草莓", about="user")["epistemic"] == "direct_fact"
    assert first_person_check("我朋友说他喜欢草莓", "我朋友说他喜欢草莓", about="user")["epistemic"] != "direct_fact"
    item = classify_assertion(
        {"about": "user", "statement": "阿明喜欢吃草莓蛋糕", "dimension": "preference", "confidence": 0.9, "durability": "durable"},
        source_text="我最喜欢吃草莓蛋糕",
        channel="private",
        cfg=Config({}),
    )
    assert item["audience"] == "user" and item["sensitivity"] == "normal" and item["dimension"] == "preference"
    # 敏感内容被收紧
    item = classify_assertion(
        {"about": "user", "statement": "阿明最近身体不舒服", "confidence": 0.8},
        source_text="我最近身体不舒服",
        channel="private",
        cfg=Config({}),
    )
    assert item["audience"] == "private" and item["sensitivity"] == "private"


# ---------------------------------------------------------------------- 守卫
def test_low_information_and_topic_shift():
    assert is_low_information("嗯") is True
    assert is_low_information("嗯嗯") is True
    assert is_low_information("今天下午三点开会，记得带材料") is False
    assert is_low_information("哈哈哈") is True


def test_guards_low_info_and_topic_shift(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    store.insert_event("default", UMO_PRIV, sender_id="10001", text="嗯", ts=clock.ts() - 30)
    dec = low_info_decision(store, "default", UMO_PRIV, "嗯", cfg, clock.ts())
    assert dec["low_info"] is True and dec["suppress"] is False
    dec = low_info_decision(store, "default", UMO_PRIV, "今天下午三点开会，记得带材料", cfg, clock.ts())
    assert dec["low_info"] is False

    store.insert_event("default", UMO_PRIV, sender_id="10001", text="我最近在学钢琴", ts=clock.ts() - 60)
    ts = topic_shift_decision(store, "default", UMO_PRIV, "我最近在学钢琴，练了很久", cfg, clock.ts())
    assert ts["topic_shift"] is False and ts["topic_sim"] > 0.12
    ts2 = topic_shift_decision(store, "default", UMO_PRIV, "明天去海边看日出", cfg, clock.ts())
    assert ts2["topic_shift"] is True
    assert db is not None


def test_group_capture_modes(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    store.add_group_member("default", "90001", "10001", nickname="阿明")
    allowed, why = group_capture_allowed(
        store, "default", UMO_GROUP, "今天天气不错", cfg, clock.ts(), flags={"at_bot": True}
    )
    assert allowed is True and why == "addressed"
    allowed, why = group_capture_allowed(
        store, "default", UMO_GROUP, "今天天气不错", cfg, clock.ts(), flags={"at_bot": False}
    )
    assert allowed is False
    cfg.set("capture_group_mode", "keywords", persist=False)
    cfg.set("capture_group_keywords", "草莓,蛋糕", persist=False)
    allowed, why = group_capture_allowed(
        store, "default", UMO_GROUP, "我昨天吃了草莓蛋糕", cfg, clock.ts(), flags={"at_bot": False}
    )
    assert allowed is True and why == "keyword"


def test_cross_window_context_respects_switch(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    store.insert_event("default", UMO_PRIV, sender_id="10001", text="我明天要去面试", ts=t - 60)
    rows = cross_window_context(store, "default", UMO_GROUP, cfg, t, channel="group")
    assert any("面试" in str(r["text"]) for r in rows)
    cfg.set("cross_window_recent_continuity_enabled", False, persist=False)
    assert cross_window_context(store, "default", UMO_GROUP, cfg, t, channel="group") == []


def test_recent_facts(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    store.add_assertion("default", user_id="10001", statement="阿明最喜欢草莓蛋糕", confidence=0.9, ts=t - 60)
    facts = recent_facts(store, "default", subject_user_id="10001", cfg=cfg, now=t)
    assert any("草莓" in f for f in facts)


# ---------------------------------------------------------------------- 存储
def test_store_events_and_memories(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    eid = store.insert_event("default", UMO_PRIV, sender_id="10001", text="你好", ts=clock.ts())
    assert eid > 0
    assert store.event_exists("default", UMO_PRIV, "") is False
    assert store.count_unsummarized("default", UMO_PRIV) == 1
    rows = store.recent_events("default", UMO_PRIV, limit=10)
    assert rows and rows[0]["text"] == "你好"

    m = _add_mem(store, "阿明喜欢吃草莓", kind="preference", audience="user", subject_user_id="10001", ts=clock.ts())
    assert m > 0
    got = store.get_memory(m)
    assert got is not None and got.content == "阿明喜欢吃草莓"
    assert got.audience == "user"
    assert store.search_keyword("default", "草莓")
    assert store.stats()["memories"] >= 1


def test_store_merge_and_sessions(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    m1 = _add_mem(store, "阿明喜欢草莓", kind="preference", audience="user", subject_user_id="10001", ts=t)
    store.add_session(m1, "default", UMO_GROUP, channel="group", peer_id="90001", via="said", ts=t)
    got = store.get_memory(m1)
    assert len(got.sessions) == 2
    assert {s["via"] for s in got.sessions} == {"said"}


def test_store_core_blocks_and_open_loops(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    bid = store.upsert_core_block("default", label="user", content="阿明喜欢草莓", salience=0.8, pinned=True, ts=t)
    blocks = store.list_core_blocks("default")
    assert any(int(b["id"]) == bid for b in blocks)
    store.set_core_block_pin(bid, False)
    store.delete_core_block(bid)
    assert not any(int(b["id"]) == bid for b in store.list_core_blocks("default"))

    lid = store.add_open_loop("default", topic="答应帮阿明查资料", kind="promise", user_id="10001",
                              audience="user", subject_user_id="10001", sensitivity="normal",
                              cross_scene_safe=False, origin_umo=UMO_PRIV, origin_channel="private",
                              origin_peer_id="10001", ts=t)
    assert lid > 0
    loops = store.list_open_loops("default", status="open")
    assert any("查资料" in l.topic for l in loops)
    store.resolve_open_loop(lid, ts=t + 10)
    assert not any("查资料" in l.topic for l in store.list_open_loops("default", status="open"))


def test_store_assertions_and_people(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    aid = store.add_assertion("default", user_id="10001", statement="阿明喜欢草莓", kind="preference", confidence=0.8)
    assert aid > 0
    found = store.find_assertion("default", "10001", "阿明喜欢草莓")
    assert found is not None
    store.upsert_person("default", "10001", nickname="阿明", summary="喜欢草莓", facts=["preference:草莓"], ts=t)
    people = store.list_people("default")
    assert any(str(p["user_id"]) == "10001" for p in people)


# ---------------------------------------------------------------------- 写入
def test_writer_write_assertion_and_merge(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    w = MemoryWriter(cfg, db, clock, store)
    item = classify_assertion(
        {"about": "user", "statement": "阿明喜欢吃草莓蛋糕", "dimension": "preference", "confidence": 0.9, "durability": "durable"},
        source_text="我最喜欢吃草莓蛋糕",
        channel="private",
        cfg=cfg,
    )
    r1 = w.write_assertion("default", item, umo=UMO_PRIV, channel="private", peer_id="10001",
                           platform="aiocqhttp", sender_id="10001", ts=clock.ts())
    assert r1["ok"] is True and r1["memory_id"] > 0
    m = store.get_memory(r1["memory_id"])
    assert m.audience == "user" and m.subject_user_id == "10001"

    # 再次写入相同内容：去重合并，不新增
    r2 = w.write_assertion("default", item, umo=UMO_PRIV, channel="private", peer_id="10001",
                           platform="aiocqhttp", sender_id="10001", ts=clock.ts() + 10)
    assert r2["ok"] is True
    assert r2["memory_id"] == r1["memory_id"]
    assert store.get_memory(r1["memory_id"]).merged_count >= 1


def test_writer_remember_and_group_guard(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    w = MemoryWriter(cfg, db, clock, store)
    r = w.remember(
        "default", "阿明养了一只猫", umo=UMO_PRIV, channel="private", peer_id="10001",
        platform="aiocqhttp", subject_user_id="10001", about="user", ts=clock.ts(),
    )
    assert r["ok"] is True
    m = store.get_memory(r["memory_id"])
    assert m is not None and "猫" in m.content

    # 群聊 remember 默认关闭（工具层守卫）
    svc = MemoryService(cfg, db, clock, provider=None, context=None, data_dir=tmp_path)
    r2 = svc.tools.remember(UMO_GROUP, "10001", "阿明养了一只猫", about="user")
    assert "不写入" in r2
    cfg.set("allow_group_remember", True, persist=False)
    r3 = svc.tools.remember(UMO_GROUP, "10001", "阿明养了一只猫", about="user")
    assert "记下了" in r3 or "记得" in r3


def test_writer_private_audience_in_group(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    w = MemoryWriter(cfg, db, clock, store)
    item = classify_assertion(
        {"about": "user", "statement": "阿明最近身体不舒服", "confidence": 0.9},
        source_text="我最近身体不舒服",
        channel="group",
        cfg=cfg,
    )
    r = w.write_assertion("default", item, umo=UMO_GROUP, channel="group", peer_id="90001",
                          platform="aiocqhttp", sender_id="10001", ts=clock.ts())
    assert r["ok"] is True
    m = store.get_memory(r["memory_id"])
    assert m.audience == "private" and m.sensitivity == "private"


# ---------------------------------------------------------------------- 总结
class _SummaryProvider(FakeProvider):
    def __init__(self, payload: dict):
        super().__init__(response=json.dumps(payload, ensure_ascii=False))
        self.payload = payload

    async def chat(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        return LLMResult(ok=True, text=json.dumps(self.payload, ensure_ascii=False))


def test_summarizer_end_to_end(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    cfg.set("summary_min_events", 2, persist=False)
    cfg.set("summary_trigger_interval_minutes", 0, persist=False)
    t = clock.ts()
    store.insert_event("default", UMO_PRIV, sender_id="10001", text="我最喜欢吃草莓蛋糕", ts=t - 120)
    store.insert_event("default", UMO_PRIV, sender_id="10001", text="记住啦，你最喜欢草莓蛋糕", is_bot=True, ts=t - 110)
    provider = _SummaryProvider({
        "summary": "阿明喜欢草莓蛋糕。",
        "assertions": [
            {"about": "user", "statement": "阿明喜欢吃草莓蛋糕", "dimension": "preference",
             "polarity": "positive", "confidence": 0.9, "durability": "durable"},
        ],
        "promises": [{"about": "user", "text": "下次给你带草莓蛋糕"}],
        "topics": ["草莓蛋糕"],
        "relation_hints": [],
        "self_experience": "今天聊得很开心",
    })
    s = Summarizer(cfg, db, clock, provider, store)
    out = asyncio.run(s.summarize("default", UMO_PRIV, force=True))
    assert out.ok is True
    assert "草莓蛋糕" in out.summary
    assert store.count_unsummarized("default", UMO_PRIV) == 0
    mems = store.list_memories("default", limit=10)
    assert any("草莓蛋糕" in m.content for m in mems)
    # 自身体验 → global
    assert any(m.audience == "global" for m in mems)
    # 承诺/话题 → open loops
    loops = store.list_open_loops("default", status="open")
    assert any("草莓蛋糕" in l.topic for l in loops)
    # 重复总结：无未总结事件
    out2 = asyncio.run(s.summarize("default", UMO_PRIV, force=True))
    assert out2.ok is False and out2.reason == "NO_EVENTS"


def test_summarizer_no_provider(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    s = Summarizer(cfg, db, clock, None, store)
    out = asyncio.run(s.summarize("default", UMO_PRIV, force=True))
    assert out.ok is False and out.reason == "NO_PROVIDER"


# ---------------------------------------------------------------------- 检索
def test_retrieval_visibility_and_cross_session(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    w = MemoryWriter(cfg, db, clock, store)

    def write(statement, umo, channel, peer, sender, dim="preference"):
        item = classify_assertion(
            {"about": "user", "statement": statement, "dimension": dim, "confidence": 0.9, "durability": "durable"},
            source_text=statement,
            channel=channel,
            cfg=cfg,
        )
        return w.write_assertion("default", item, umo=umo, channel=channel, peer_id=peer,
                                 platform="aiocqhttp", sender_id=sender, ts=t)

    # 私聊 user 记忆
    r1 = write("阿明喜欢吃草莓蛋糕", UMO_PRIV, "private", "10001", "10001")
    # 群聊 group 记忆
    r2 = write("群里大家喜欢吃火锅", UMO_GROUP, "group", "90001", "10001")
    # 另一个人的私聊 private 记忆
    r3 = write("小红喜欢喝奶茶", UMO_PRIV2, "private", "20002", "20002")
    ret = Retriever(cfg, db, clock, store)

    # 同私聊：能检索到自己的 user 记忆
    res = asyncio.run(ret.recall("default", "草莓", _ctx("private", UMO_PRIV, peer="10001"), record=False))
    assert any(h.memory.id == r1["memory_id"] for h in res.hits)

    # 群聊：user 记忆要求主体在场
    res = asyncio.run(ret.recall("default", "草莓", _ctx("group", UMO_GROUP, group="90001", present={"10001"}), record=False))
    assert any(h.memory.id == r1["memory_id"] for h in res.hits)
    res = asyncio.run(ret.recall("default", "草莓", _ctx("group", UMO_GROUP, group="90001", present=set()), record=False))
    assert not any(h.memory.id == r1["memory_id"] for h in res.hits)

    # 跨群：默认开启，能在另一个群检索到 group 记忆
    res = asyncio.run(ret.recall("default", "火锅", _ctx("group", UMO_GROUP2, group="90002", present={"10001"}), record=False))
    assert any(h.memory.id == r2["memory_id"] for h in res.hits)
    cfg.set("memory_cross_group_enabled", False, persist=False)
    res = asyncio.run(ret.recall("default", "火锅", _ctx("group", UMO_GROUP2, group="90002", present={"10001"}), record=False))
    assert not any(h.memory.id == r2["memory_id"] for h in res.hits)

    # 别人的 private 记忆不可见
    res = asyncio.run(ret.recall("default", "奶茶", _ctx("private", UMO_PRIV, peer="10001"), record=False))
    assert not any(h.memory.id == r3["memory_id"] for h in res.hits)


def test_retrieval_private_disclosure_in_group(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    w = MemoryWriter(cfg, db, clock, store)
    item = classify_assertion(
        {"about": "user", "statement": "阿明最近身体不舒服", "confidence": 0.9},
        source_text="我最近身体不舒服",
        channel="private",
        cfg=cfg,
    )
    r = w.write_assertion("default", item, umo=UMO_PRIV, channel="private", peer_id="10001",
                          platform="aiocqhttp", sender_id="10001", ts=t)
    assert store.get_memory(r["memory_id"]).audience == "private"
    ret = Retriever(cfg, db, clock, store)

    # 常规群聊：不注入 private
    res = asyncio.run(ret.recall("default", "身体", _ctx("group", UMO_GROUP, group="90001", present={"10001"}), record=False))
    assert not any(h.memory.id == r["memory_id"] for h in res.hits)

    # 同主体主动 @ 要求披露 → 当次可见
    d = DisclosureContext(explicit=True, sender_id="10001", permission=False)
    res = asyncio.run(
        ret.recall("default", "身体", _ctx("group", UMO_GROUP, group="90001", present={"10001"}, disclosure=d), record=False)
    )
    assert any(h.memory.id == r["memory_id"] for h in res.hits)


def test_retrieval_gate_empty_and_disabled(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    ret = Retriever(cfg, db, clock, store)
    res = asyncio.run(ret.recall("default", "啊", _ctx("private", UMO_PRIV, peer="10001"), record=False))
    assert res.gate != "ok" or not res.hits
    cfg.set("retrieval_enabled", False, persist=False)
    res = asyncio.run(ret.recall("default", "草莓", _ctx("private", UMO_PRIV, peer="10001"), record=False))
    assert res.gate == "DISABLED"


# ---------------------------------------------------------------------- 注入
def test_memory_injector_blocks_and_disclosure_wrapper(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    w = MemoryWriter(cfg, db, clock, store)
    item = classify_assertion(
        {"about": "user", "statement": "阿明喜欢吃草莓蛋糕", "dimension": "preference", "confidence": 0.9, "durability": "durable"},
        source_text="我最喜欢吃草莓蛋糕",
        channel="private",
        cfg=cfg,
    )
    r = w.write_assertion("default", item, umo=UMO_PRIV, channel="private", peer_id="10001",
                          platform="aiocqhttp", sender_id="10001", ts=t)
    core = CoreMemoryManager(cfg, db, clock, store, None)
    pm = PersonaMemory(cfg, db, clock, store, None)
    ret = Retriever(cfg, db, clock, store)
    inj = MemoryInjector(cfg, db, clock, store, ret, core, pm)
    ctx = inj.make_context("default", UMO_PRIV, "10001", "你还记得我喜欢吃什么吗", is_group=False, now=t)
    out = asyncio.run(inj.build(ctx, "你还记得我喜欢吃什么吗", now=t))
    names = [b.name for b in out.blocks]
    assert "memory_relevant" in names or "memory_core" in names
    text = "\n".join(b.text for b in out.blocks)
    assert "草莓蛋糕" in text
    assert out.tokens > 0

    # 群聊：private 记忆不出现（即使主体在场）
    item_priv = classify_assertion(
        {"about": "user", "statement": "阿明最近身体不舒服", "confidence": 0.9},
        source_text="我最近身体不舒服",
        channel="private",
        cfg=cfg,
    )
    w.write_assertion("default", item_priv, umo=UMO_PRIV, channel="private", peer_id="10001",
                      platform="aiocqhttp", sender_id="10001", ts=t)
    ctx_g = inj.make_context("default", UMO_GROUP, "10001", "你还记得我喜欢吃什么吗", is_group=True, now=t, at_bot=True)
    out_g = asyncio.run(inj.build(ctx_g, "你还记得我喜欢吃什么吗", now=t))
    text_g = "\n".join(b.text for b in out_g.blocks)
    assert "身体" not in text_g

    # 同主体主动 @ 要求披露 → 当次可见，并使用披露专用包装
    ctx_d = inj.make_context(
        "default", UMO_GROUP, "10001", "我私聊跟你说过的身体那件事，跟大家说说吧",
        is_group=True, now=t, at_bot=True,
    )
    out_d = asyncio.run(inj.build(ctx_d, "我私聊跟你说过的身体那件事，跟大家说说吧", now=t))
    text_d = "\n".join(b.text for b in out_d.blocks)
    assert "身体" in text_d
    assert out_d.disclosure is True


def test_memory_injector_budget_and_hard_cap(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    for i in range(8):
        _add_mem(store, f"阿明喜欢草莓蛋糕第{i}次", kind="preference", audience="user", subject_user_id="10001", ts=t)
    core = CoreMemoryManager(cfg, db, clock, store, None)
    pm = PersonaMemory(cfg, db, clock, store, None)
    ret = Retriever(cfg, db, clock, store)
    inj = MemoryInjector(cfg, db, clock, store, ret, core, pm)
    cfg.set("inject_token_budget", 60, persist=False)
    ctx = inj.make_context("default", UMO_PRIV, "10001", "草莓蛋糕", is_group=False, now=t)
    out = asyncio.run(inj.build(ctx, "草莓蛋糕", now=t))
    assert out.tokens <= 4000
    cfg.set("inject_token_budget", 3500, persist=False)
    cfg.set("inject_max_chars", 80, persist=False)
    out = asyncio.run(inj.build(ctx, "草莓蛋糕", now=t))
    total = sum(len(b.text) for b in out.blocks)
    assert total <= 80


# ---------------------------------------------------------------------- 核心记忆 / 人物卡
def test_core_memory_distill_snapshot_and_manage(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    _add_mem(store, "阿明喜欢草莓蛋糕", kind="preference", audience="user", subject_user_id="10001",
             importance=0.9, confidence=0.9, durability="durable", ts=t)
    core = CoreMemoryManager(cfg, db, clock, store, None)
    n = core.auto_distill("default", now=t)
    assert n >= 1
    blocks = store.list_core_blocks("default", "10001")
    assert blocks
    ctx = _ctx("private", UMO_PRIV, peer="10001")
    text = core.snapshot("default", UMO_PRIV, ctx, user_id="10001", max_tokens=600)
    assert "草莓蛋糕" in text
    # 第二次命中缓存
    text2 = core.snapshot("default", UMO_PRIV, ctx, user_id="10001", max_tokens=600)
    assert text2 == text
    # 手写 set_block
    bid = core.set_block("default", "user", "阿明养了猫", salience=0.9, pinned=True)
    assert bid > 0
    core.pin(bid, True)
    core.delete_block(bid)


def test_persona_memory_absorb_render_group_regulars(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    for i in range(3):
        _add_mem(store, f"阿明喜欢草莓蛋糕第{i}次", kind="preference", audience="user", subject_user_id="10001",
                 importance=0.8, confidence=0.9, durability="durable", ts=t + i)
    store.add_assertion("default", user_id="10001", statement="阿明喜欢草莓蛋糕", kind="preference", confidence=0.9, ts=t)
    pm = PersonaMemory(cfg, db, clock, store, None)
    n = pm.absorb("default", "10001", now=t)
    assert n >= 1
    card = store.get_persona_card("default", "10001")
    assert card is not None
    ctx = _ctx("private", UMO_PRIV, peer="10001")
    text = pm.render("default", "10001", ctx, max_tokens=300)
    assert "阿明" in text or "草莓" in text
    # 群常客
    for i in range(3):
        store.insert_event("default", UMO_GROUP, sender_id="10001", text=f"群里聊天{i}", ts=t + i)
        store.add_group_member("default", "90001", "10001", nickname="阿明")
    regs = pm.group_regulars("default", "90001", limit=12)
    assert any("10001" in r or "阿明" in r for r in regs)


# ---------------------------------------------------------------------- 维护
def test_maintenance_decay_retention_backup(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    old = t - 200 * 86400
    mid = _add_mem(store, "很久以前的记忆", kind="fact", audience="user", subject_user_id="10001",
                   importance=0.3, confidence=0.6, durability="normal", salience=0.2, ts=old)
    # 没有 summary 的旧记忆：降权而不是归档
    mnt = Maintenance(cfg, db, clock, store, tmp_path)
    res = mnt.decay("default", now=t)
    assert res["scanned"] >= 1
    m = store.get_memory(mid)
    assert m is not None
    assert m.importance <= 0.3 or m.status != "active"

    # 备份
    res_b = mnt.backup(force=True)
    assert res_b.get("ok") and res_b.get("path")
    assert os.path.exists(res_b["path"])

    # 保留期：旧事件清理
    eid = store.insert_event("default", UMO_PRIV, sender_id="10001", text="很旧的事件", ts=old)
    store.mark_events_summarized([eid], 0, old + 1)
    res_r = mnt.retention(now=t)
    assert res_r.get("ok")


def test_maintenance_run_periodic(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    mnt = Maintenance(cfg, db, clock, store, tmp_path)
    out = mnt.run_periodic("default", now=clock.ts(), force=True)
    assert out.get("ok") is True
    assert "decay" in out or "tasks" in out


# ---------------------------------------------------------------------- 历史导入
class _FakeConv:
    def __init__(self, umo, history):
        self.user_id = umo
        self.cid = "c1"
        self.history = json.dumps(history, ensure_ascii=False)


class _FakeConvMgr:
    def __init__(self, convs):
        self.convs = convs

    async def get_conversations(self, umo=None):
        return list(self.convs)

    async def get_curr_conversation_id(self, umo):
        return "c1"

    async def get_conversation(self, umo, cid, create_if_not_exists=False):
        for c in self.convs:
            if c.user_id == umo:
                return c
        return None


def test_history_import(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    t = clock.ts()
    convs = [
        _FakeConv(UMO_PRIV, [
            {"role": "user", "content": "你好呀", "ts": t - 300},
            {"role": "assistant", "content": "你好，很高兴认识你", "ts": t - 290},
        ]),
        _FakeConv(UMO_GROUP, [
            {"role": "user", "content": "群里好热闹", "ts": t - 200},
        ]),
    ]
    ctx = SimpleNamespace(conversations=_FakeConvMgr(convs))
    hi = HistoryImporter(cfg, db, clock, store, ctx)
    assert hi.available() is True
    res = asyncio.run(hi.run("default", dry_run=False, max_events_per_session=50))
    assert res["ok"] is True
    assert res["events"] == 2  # 默认仅私聊
    assert store.count_unsummarized("default", UMO_PRIV) >= 2
    # 幂等
    res2 = asyncio.run(hi.run("default", dry_run=False, max_events_per_session=50))
    assert res2["events"] == 0


def test_history_import_disabled(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    cfg.set("history_import_enabled", False, persist=False)
    hi = HistoryImporter(cfg, db, clock, store, None)
    assert hi.available() is False
    res = asyncio.run(hi.run("default"))
    assert res["ok"] is False and res["reason"] == "DISABLED"


# ---------------------------------------------------------------------- 服务
def test_memory_service_capture_and_after_turn(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    cfg.set("summary_min_events", 2, persist=False)
    cfg.set("summary_trigger_interval_minutes", 0, persist=False)
    provider = _SummaryProvider({
        "summary": "阿明喜欢草莓蛋糕。",
        "assertions": [
            {"about": "user", "statement": "阿明喜欢吃草莓蛋糕", "dimension": "preference",
             "polarity": "positive", "confidence": 0.9, "durability": "durable"},
        ],
        "promises": [], "topics": [], "relation_hints": [], "self_experience": "",
    })
    svc = MemoryService(cfg, db, clock, provider=provider, context=None, data_dir=tmp_path)
    r = asyncio.run(svc.capture_user("default", UMO_PRIV, "10001", "我最喜欢吃草莓蛋糕", is_group=False, now=clock.ts()))
    assert r["captured"] is True
    r2 = asyncio.run(svc.capture_bot("default", UMO_PRIV, "记住啦", is_group=False, now=clock.ts()))
    assert r2["captured"] is True
    out = asyncio.run(svc.after_turn("default", UMO_PRIV, is_group=False, now=clock.ts()))
    assert out.get("summary") in ("OK", "NO_EVENTS")
    mems = svc.recent("default", limit=10)
    assert any("草莓蛋糕" in m["content"] for m in mems)

    # 注入
    inj = asyncio.run(svc.build_injection("default", UMO_PRIV, "10001", "我喜欢吃什么", is_group=False, now=clock.ts()))
    text = "\n".join(b.text for b in inj.blocks)
    assert "草莓蛋糕" in text


def test_memory_service_disabled_and_stats(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    cfg.set("memory_enabled", False, persist=False)
    svc = MemoryService(cfg, db, clock, provider=None, context=None, data_dir=tmp_path)
    assert svc.enabled() is False
    r = asyncio.run(svc.capture_user("default", UMO_PRIV, "10001", "你好呀", is_group=False))
    assert r["captured"] is False
    inj = asyncio.run(svc.build_injection("default", UMO_PRIV, "10001", "你好", is_group=False))
    assert inj.blocks == []


def test_memory_service_search_explain_forget(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    svc = MemoryService(cfg, db, clock, provider=None, context=None, data_dir=tmp_path)
    r = svc.tools.remember(UMO_PRIV, "10001", "阿明喜欢吃草莓蛋糕", about="user")
    assert "记下了" in r or "记得" in r
    mems = svc.recent("default", limit=5)
    assert mems
    mid = mems[0]["id"]
    res = asyncio.run(svc.search("default", "草莓", umo=UMO_PRIV, user_id="10001"))
    assert res["hits"]
    info = svc.explain("default", mid, umo=UMO_PRIV, user_id="10001")
    assert info["ok"] is True and info["allowed"] is True
    assert svc.forget("default", mid) is True
    assert store.get_memory(mid).status == "deleted"


# ---------------------------------------------------------------------- 知识图谱（默认关最小实现）
def test_knowledge_graph_disabled_by_default(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    from astrbot_plugin_humanoid_companion.memory.knowledge import KnowledgeGraph

    kg = KnowledgeGraph(cfg, db, clock, store)
    assert kg.enabled() is False
    assert kg.ingest("default", "阿明", "喜欢", "草莓") == 0
    assert kg.render("default") == ""
    assert kg.edges("default") == []


def test_knowledge_graph_ingest_render_and_injection(tmp_path, clock):
    db, cfg, store = _mk_store(tmp_path, clock)
    cfg.set("knowledge_graph_enabled", True, persist=False)
    cfg.set("knowledge_graph_inject_limit", 3, persist=False)
    from astrbot_plugin_humanoid_companion.memory.knowledge import KnowledgeGraph

    kg = KnowledgeGraph(cfg, db, clock, store)
    assert kg.enabled() is True
    eid = kg.ingest("default", "阿明", "喜欢", "草莓蛋糕")
    assert eid > 0
    assert kg.ingest("default", "阿明", "喜欢", "草莓蛋糕") > 0  # 幂等累加
    edges = kg.edges("default")
    assert edges and edges[0]["weight"] == pytest.approx(2.0)
    assert "阿明喜欢草莓蛋糕" in kg.render("default")

    # 断言抽取
    store.add_assertion("default", user_id="10001", statement="阿明养了一只猫", kind="fact", confidence=0.9, ts=clock.ts())
    n = kg.extract_from_assertions("default", now=clock.ts())
    assert n >= 1

    # 注入：启用时出现 memory_kg 块
    t = clock.ts()
    ret = Retriever(cfg, db, clock, store)
    core = CoreMemoryManager(cfg, db, clock, store, None)
    pm = PersonaMemory(cfg, db, clock, store, None)
    inj = MemoryInjector(cfg, db, clock, store, ret, core, pm, kg)
    ctx = inj.make_context("default", UMO_PRIV, "10001", "阿明喜欢什么", is_group=False, now=t)
    out = asyncio.run(inj.build(ctx, "阿明喜欢什么", now=t))
    names = [b.name for b in out.blocks]
    assert "memory_kg" in names
    kg_block = [b for b in out.blocks if b.name == "memory_kg"][0]
    assert "草莓蛋糕" in kg_block.text
