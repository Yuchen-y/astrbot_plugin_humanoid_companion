"""M3 主动消息与群聊测试：冲动、校验、闸门、候选、投递、群状态、引擎、wake 与命令。"""

from __future__ import annotations

import asyncio
import json
import os
import time
import types

import pytest

if not os.environ.get("TZ"):
    os.environ["TZ"] = "Asia/Shanghai"
    time.tzset()

from .conftest import FakeClock, FakeProvider

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.db import Database
from astrbot_plugin_humanoid_companion.core.provider import LLMResult
from astrbot_plugin_humanoid_companion.core import errors as E
from astrbot_plugin_humanoid_companion.main import HumanoidCompanionPlugin
from astrbot_plugin_humanoid_companion.proactive import (
    FIRE_THRESHOLD,
    GuardChain,
    ProactiveEngine,
    UrgeManager,
    split_burst,
    verify_text,
)
from astrbot_plugin_humanoid_companion.proactive.candidates import Candidate, CandidateBuilder
from astrbot_plugin_humanoid_companion.proactive.delivery import Delivery
from astrbot_plugin_humanoid_companion.proactive.group import GroupManager
from astrbot_plugin_humanoid_companion.roleplay.persona import Persona
from astrbot_plugin_humanoid_companion.roleplay.state import StateManager

UID = "10001"
UMO = f"aiocqhttp:FriendMessage:{UID}"
GUMO = "aiocqhttp:GroupMessage:999999"


def _cfg(tmp_path, **overrides) -> Config:
    cfg = Config({"data_dir": str(tmp_path)})
    for k, v in overrides.items():
        cfg.set(k, v, persist=False)
    return cfg


def _rel(state: StateManager, role_id: str = "default", uid: str = UID):
    return state.get_or_create(role_id, uid)


class _Sender:
    """记录发送文本的假 sender。"""

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, umo: str, text: str) -> bool:
        self.sent.append((umo, text))
        return self.ok


class _WakeRecorder:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, umo: str, cue: str) -> bool:
        self.calls.append((umo, cue))
        return self.ok


class _FakeWakeEvent:
    """最小 wake 事件（AgentWakeupEvent 形状）。"""

    def __init__(self, umo: str = UMO, cue: str = "【主动消息任务】", uid: str = UID) -> None:
        self.event_kind = "agent_wakeup"
        self.source = "plugin"
        self.source_id = "astrbot_plugin_humanoid_companion"
        self.unified_msg_origin = umo
        self.message_str = cue
        self._uid = uid
        self.message_obj = types.SimpleNamespace(
            sender=types.SimpleNamespace(user_id=uid, nickname="System"),
            message=[],
            message_id="wake-1",
        )
        self._extras: dict = {}

    def get_message_str(self) -> str:
        return self.message_str

    def get_sender_id(self) -> str:
        return self._uid

    def get_sender_name(self) -> str:
        return "System"

    def get_self_id(self) -> str:
        return "bot"

    def get_group_id(self) -> str:
        return ""

    def get_messages(self):
        return []

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def set_extra(self, key, value) -> None:
        self._extras[key] = value

    def get_result(self):
        return None


class _FakeResp:
    def __init__(self, text: str) -> None:
        self.completion_text = text
        self.result_chain = None


class _FakeReq:
    def __init__(self) -> None:
        self.system_prompt = "基础系统提示"
        self.extra_user_content_parts: list = []
        self.prompt = "用户消息"
        self.contexts: list = []


# ---------------------------------------------------------------------- 冲动
def test_urge_settle_consume_and_persistence(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    mgr = UrgeManager(cfg, db, clock)
    st = mgr.load(UMO)
    assert st.value == 0.0
    t0 = clock.ts()
    # 首次结算只记录时间锚点，不凭空涨冲动（避免离线爆量）
    assert mgr.settle(UMO, t0, affinity=80.0, mood_factor=1.2) == 0.0
    v1 = mgr.settle(UMO, t0 + 3600, affinity=80.0, mood_factor=1.2)
    assert v1 > 0
    # 时间前进 1 小时应继续累积
    v2 = mgr.settle(UMO, t0 + 7200, affinity=80.0, mood_factor=1.2)
    assert v2 > v1
    # 新实例（模拟重启）仍能读到同一状态
    mgr2 = UrgeManager(cfg, db, clock)
    assert mgr2.load(UMO).value == pytest.approx(v2, abs=1e-3)
    # consume 扣减并记录 last_fire_at
    left = mgr.consume(UMO, t0 + 7200)
    assert left < v2
    st2 = mgr.load(UMO)
    assert st2.last_fire_at == t0 + 7200
    assert st2.fires_today >= 1
    # 近期刚聊过会压低增速
    mgr.reset(UMO)
    mgr.settle(UMO, t0, affinity=80.0)
    base = mgr.settle(UMO, t0 + 3600, affinity=80.0)
    mgr.reset(UMO)
    mgr.settle(UMO, t0, affinity=80.0)
    talked = mgr.settle(UMO, t0 + 3600, affinity=80.0, recent_talk_seconds=60.0)
    assert talked < base
    # 安静时段减半
    mgr.reset(UMO)
    mgr.settle(UMO, t0, affinity=80.0)
    quiet = mgr.settle(UMO, t0 + 3600, affinity=80.0, quiet=True)
    assert quiet < base
    assert mgr.should_fire(UMO) is False


def test_urge_settle_caps_ceiling(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    mgr = UrgeManager(cfg, db, clock)
    t0 = clock.ts()
    mgr.settle(UMO, t0, affinity=100.0)
    v = mgr.settle(UMO, t0 + 365 * 86400, affinity=100.0, inner_push=100.0)
    assert v <= 4.0 + 1e-6


# ---------------------------------------------------------------------- 校验
def test_verify_text_rules(tmp_path):
    cfg = _cfg(tmp_path)
    assert verify_text("", cfg).code == E.VERIFY_EMPTY
    assert verify_text("   ", cfg).code == E.VERIFY_EMPTY
    assert verify_text("……", cfg).code == E.VERIFY_EMPTY
    assert verify_text("（笑）", cfg).code == E.VERIFY_ACTION_ONLY
    assert verify_text("这是主动消息，请查收", cfg).code == E.VERIFY_INTENT_LEAK
    assert verify_text("作为AI，我不能", cfg).code == E.VERIFY_INTENT_LEAK
    assert verify_text("【主动消息任务】你好", cfg).code == E.VERIFY_INTENT_LEAK
    assert verify_text("（未闭合的括号", cfg).code == E.VERIFY_UNBALANCED
    long_text = "啊" * 200
    assert verify_text(long_text, cfg).code == E.VERIFY_TOO_LONG
    ok = verify_text("在干嘛呀，有点想你了", cfg)
    assert ok.ok and ok.code == E.OK and ok.text == "在干嘛呀，有点想你了"
    # 重复检测（与最近发送相似度过高）
    dup = verify_text("在干嘛呀，有点想你了", cfg, recent_texts=["在干嘛呀，有点想你了"])
    assert dup.code == E.VERIFY_REPEAT
    # 模板句
    tpl = verify_text("你好，有什么可以帮你的吗？", cfg)
    assert tpl.ok or tpl.code == E.VERIFY_TEMPLATE


def test_split_burst():
    parts = split_burst("今天天气真好呀。我刚刚去楼下买了杯奶茶，超好喝！你要不要也来一杯？")
    assert 1 <= len(parts) <= 4
    assert all(p.strip() for p in parts)
    one = split_burst("嗯")
    assert one == ["嗯"]
    many = split_burst(
        "今天下午我去了趟超市，买了好多水果。回来的路上还遇到了邻居家的小狗，特别可爱！"
        "它一直跟着我走到楼下才回去。晚上我打算做点简单的，早点休息。",
        max_parts=4,
    )
    assert len(many) == 4


# ---------------------------------------------------------------------- 闸门
def test_guards_quiet_sleep_gap_cooldown_budget(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    g = GuardChain(cfg, db, clock)

    # 安静时段（23:00–07:00）：默认 10:00 不拦，23:30 拦
    late = int(clock.ts() + 13.5 * 3600)
    res = g.check_quiet(late)
    assert res[0] is False and res[1] == E.QUIET_HOURS
    assert g.check_quiet(late, ignore_quiet=True)[0] is True

    # 睡眠窗口
    asleep = g.check_sleep(clock.ts(), asleep=True)
    assert asleep[0] is False and asleep[1] == E.NIGHT_SLEEP

    # 间隔：刚聊过 → GAP_TOO_SHORT
    rel.last_talk_at = clock.ts() - 60
    gap = g.check_gap(UMO, rel, clock.ts())
    assert gap[0] is False and gap[1] == E.GAP_TOO_SHORT
    rel.last_talk_at = clock.ts() - 60 * 60
    assert g.check_gap(UMO, rel, clock.ts())[0] is True

    # 冷却：刚主动过 → COOLDOWN
    rel.last_proactive_at = clock.ts() - 60
    cd = g.check_cooldown(rel, clock.ts())
    assert cd[0] is False and cd[1] == E.COOLDOWN
    rel.last_proactive_at = clock.ts() - 3600
    assert g.check_cooldown(rel, clock.ts())[0] is True

    # 额度：写满账本后 BUDGET_EXHAUSTED
    for i in range(3):
        db.add_ledger(UMO, user_id=UID, kind="greeting", intent="greeting", text="hi", state="delivered", ts=clock.ts())
    cfg.set("hourly_sends_cap", 2, persist=False)
    b = g.check_budget(UMO, clock.ts())
    assert b[0] is False and b[1] == E.BUDGET_EXHAUSTED

    # 熔断：失败记录 ≥2 → BREAKER_OPEN
    cfg.set("hourly_sends_cap", 100, persist=False)
    for i in range(2):
        db.add_ledger(UMO, user_id=UID, kind="greeting", intent="greeting", text="", state="failed", ts=clock.ts())
    br = g.check_budget(UMO, clock.ts())
    assert br[0] is False and br[1] == E.BREAKER_OPEN

    # 暂停
    g.set_paused(UMO, True)
    assert g.is_paused(UMO) is True
    g.set_paused(UMO, False)
    assert g.is_paused(UMO) is False
    g.set_paused("", True)
    assert g.is_paused(UMO) is True
    g.set_paused("", False)


def test_guards_scope_and_silent(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    g = GuardChain(cfg, db, clock)

    # 群聊默认总开关关 → DISABLED
    res = g.check_scope(True)
    assert res[0] is False and res[1] == E.DISABLED
    cfg.set("group_proactive_enabled", True, persist=False)
    assert g.check_scope(True)[0] is True
    cfg.set("allow_group_chat", False, persist=False)
    assert g.check_scope(True)[0] is False

    cfg.set("allow_private_chat", False, persist=False)
    assert g.check_scope(False)[0] is False
    cfg.set("allow_private_chat", True, persist=False)

    # 无回应静默
    cfg.set("silent_giveup_days", 3, persist=False)
    rel.no_reply_streak = 5
    rel.last_talk_at = clock.ts() - 4 * 86400
    s = g.check_silent(rel, clock.ts())
    assert s[0] is False and s[1] == E.SILENT_GIVEUP
    rel.no_reply_streak = 0
    assert g.check_silent(rel, clock.ts())[0] is True


# ---------------------------------------------------------------------- 候选
def test_candidates_private_followup_and_greeting(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    cb = CandidateBuilder(cfg, db, clock, schedule=None, store=None, persona=Persona(cfg))
    now = clock.ts()
    # 写一条只有用户、没有 bot 的 turn（对方最后一句话没被接住）
    db.add_event("default", UID, "turn", "你明天有空吗", scope=UMO, ts=now - 10 * 60, meta={"bot_text": ""})
    cands = cb.private_candidates(UMO, "default", UID, rel, now)
    kinds = [c.kind for c in cands]
    assert "followup" in kinds
    # 排序：followup 优先级高于 greeting/warm_small
    assert cands[0].priority >= cands[-1].priority

    # 早上窗口 → greeting 候选
    cfg.set("greeting_enabled", True, persist=False)
    morning = now + 22 * 3600  # 次日 08:00
    cands2 = cb.private_candidates(UMO, "default", UID, rel, morning)
    assert any(c.kind == "greeting" for c in cands2)
    # 已经问候过 → 不再出 greeting
    db.set_meta(f"greeting_last:{UMO}", morning)
    cands3 = cb.private_candidates(UMO, "default", UID, rel, morning)
    assert not any(c.kind == "greeting" for c in cands3)


def test_candidates_impulse_daily_cap(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    cb = CandidateBuilder(cfg, db, clock)
    now = clock.ts()
    for i in range(2):
        db.add_ledger(UMO, user_id=UID, kind="impulse", intent="impulse", text="想你了", state="delivered", ts=now - 100 - i)
    cands = cb.private_candidates(UMO, "default", UID, rel, now)
    assert not any(c.kind == "impulse" for c in cands)


def test_candidates_group_flow_and_icebreak(tmp_path, clock, db):
    cfg = _cfg(tmp_path, group_proactive_enabled=True)
    gm = GroupManager(cfg, db, clock)
    now = clock.ts()
    gm.observe(GUMO, "123456", "小明", "今天好冷啊", now)
    cb = CandidateBuilder(cfg, db, clock)
    cands = cb.group_candidates(GUMO, now)
    kinds = [c.kind for c in cands]
    # 群刚安静下来，至少应有 group_flow 或 group_icebreak / group_warm 之一
    assert kinds, "群聊候选不应为空"
    assert any(k in kinds for k in ("group_flow", "group_icebreak", "group_topic", "group_warm"))
    # 群安静超过 1 小时 → icebreak 候选出现
    later = now + 2 * 3600
    cands2 = cb.group_candidates(GUMO, later)
    assert any(c.kind == "group_icebreak" for c in cands2)


# ---------------------------------------------------------------------- 群状态
def test_group_manager_state_and_prune(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    gm = GroupManager(cfg, db, clock)
    now = clock.ts()
    gm.observe(GUMO, "123456", "小明", "今天好冷啊", now)
    st = gm.state(GUMO)
    assert st["last_message_at"] == now
    assert any("小明" in line for line in gm.recent_lines(GUMO))
    gm.on_bot_message(GUMO, now + 10, proactive=True)
    assert gm.state(GUMO)["last_bot_at"] == now + 10
    n = gm.mark_ignored(GUMO)
    assert n == 1
    gm.reset_ignored(GUMO)
    assert gm.state(GUMO)["ignored_streak"] == 0
    gm.mark_topic(GUMO, now)
    gm.mark_icebreak(GUMO, now)
    st = gm.state(GUMO)
    assert st["topic_last_at"] == now and st["icebreak_last_at"] == now
    groups = gm.list_groups()
    assert groups and groups[0]["umo"] == GUMO
    # 清理过期消息
    cfg.set("group_message_retention_days", 1, persist=False)
    removed = gm.prune(now + 3 * 86400)
    assert removed >= 1


# ---------------------------------------------------------------------- 投递
def test_delivery_record_and_history_cleanup(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    sender = _Sender()
    d = Delivery(cfg, db, clock, sender=sender)
    ok, detail = asyncio.run(d.send_text(UMO, "在干嘛呀"))
    assert ok and sender.sent == [(UMO, "在干嘛呀")]

    # 发送成功记账：ledger delivered + events(kind=proactive) + last_proactive meta
    lid = d._ledger_add(UMO, user_id=UID, kind="greeting", intent="greeting", text="在干嘛呀", state="pending", now=clock.ts())
    d.record_sent(UMO, user_id=UID, role_id="default", kind="greeting", intent="greeting", text="在干嘛呀", ledger_id=lid, now=clock.ts())
    row = db.get_ledger(lid)
    assert row["state"] == "delivered"
    assert db.recent_events("default", UID, kinds=["proactive"])
    meta = db.get_meta(f"last_proactive:{UMO}")
    assert meta["code"] == E.OK and meta["kind"] == "greeting"

    # 失败记账
    lid2 = d._ledger_add(UMO, user_id=UID, kind="greeting", intent="greeting", text="", state="pending", now=clock.ts())
    d.record_failure(UMO, user_id=UID, role_id="default", kind="greeting", intent="greeting", code=E.SEND_FAILED, detail="boom", ledger_id=lid2, now=clock.ts())
    assert db.get_ledger(lid2)["state"] == "failed"

    # 跳过只写 meta
    d.record_skipped(UMO, code=E.QUIET_HOURS, detail="安静时段", gates=[{"name": "quiet", "ok": False}], now=clock.ts())
    meta2 = db.get_meta(f"last_proactive:{UMO}")
    assert meta2["code"] == E.QUIET_HOURS and meta2["via"] == "skipped"

    # send_burst 分条发送
    sender2 = _Sender()
    d2 = Delivery(cfg, db, clock, sender=sender2)
    cfg.set("part_interval_min_seconds", 0.0, persist=False)
    cfg.set("part_interval_max_seconds", 0.0, persist=False)
    res = asyncio.run(d2.send_burst(UMO, "今天天气真好呀。我刚刚去楼下买了杯奶茶，超好喝！你要不要也来一杯？"))
    assert res.ok and len(sender2.sent) >= 2

    # 发送失败
    sender3 = _Sender(ok=False)
    d3 = Delivery(cfg, db, clock, sender=sender3)
    res3 = asyncio.run(d3.send_burst(UMO, "你好呀", allow_burst=False))
    assert not res3.ok and res3.code == E.SEND_FAILED


def test_delivery_cleanup_wake_history(tmp_path, clock, db):
    cfg = _cfg(tmp_path)

    class _Conv:
        def __init__(self) -> None:
            self.history = json.dumps(
                [
                    {"role": "user", "content": "普通消息"},
                    {"role": "assistant", "content": "普通回复"},
                    {"role": "user", "content": "【主动消息任务】现在没有人给你发消息"},
                    {"role": "assistant", "content": "在干嘛呀"},
                ],
                ensure_ascii=False,
            )

    class _ConvMgr:
        def __init__(self) -> None:
            self.conv = _Conv()
            self.updated: list = []

        async def get_curr_conversation_id(self, umo):
            return "cid1"

        async def get_conversation(self, umo, cid):
            return self.conv

        async def update_conversation(self, umo, cid, history=None, **kw):
            self.updated.append(history)
            self.conv.history = json.dumps(history, ensure_ascii=False)

    class _Ctx:
        def __init__(self) -> None:
            self.conversations = _ConvMgr()

    ctx = _Ctx()
    d = Delivery(cfg, db, clock, context=ctx)
    changed = asyncio.run(d.cleanup_wake_history(UMO, cue="【主动消息任务】现在没有人给你发消息", bot_text="在干嘛呀", mode="strip"))
    assert changed
    hist = json.loads(ctx.conversations.conv.history)
    # strip 模式：合成 user 消息被移除，assistant 主动消息保留（persist_proactive_history=true）
    assert not any(h["role"] == "user" and "主动消息任务" in h["content"] for h in hist)
    assert any(h["role"] == "assistant" and h["content"] == "在干嘛呀" for h in hist)

    # persist_proactive_history=false 时连 assistant 一起移除
    cfg.set("persist_proactive_history", False, persist=False)
    ctx.conversations.conv.history = json.dumps(
        [
            {"role": "user", "content": "【主动消息任务】x"},
            {"role": "assistant", "content": "在干嘛呀"},
        ],
        ensure_ascii=False,
    )
    changed = asyncio.run(d.cleanup_wake_history(UMO, cue="【主动消息任务】x", bot_text="在干嘛呀", mode="strip"))
    assert changed
    hist = json.loads(ctx.conversations.conv.history)
    assert hist == []


# ---------------------------------------------------------------------- 引擎
def _engine(tmp_path, clock, db, **kwargs):
    cfg = _cfg(tmp_path, **{k: v for k, v in kwargs.items() if k in ("group_proactive_enabled",)})
    state = StateManager(cfg, db, clock)
    persona = Persona(cfg)
    provider = kwargs.get("provider")
    memory = kwargs.get("memory")
    eng = ProactiveEngine(
        cfg,
        db,
        clock,
        persona=persona,
        state=state,
        schedule=None,
        memory=memory,
        provider=provider,
        context=None,
        sender=kwargs.get("sender"),
        wake_fn=kwargs.get("wake_fn"),
    )
    return cfg, eng, state


def test_engine_direct_mode_sends_and_records(tmp_path, clock, db):
    provider = FakeProvider(response="在干嘛呀，有点想你了")
    sender = _Sender()
    cfg, eng, state = _engine(tmp_path, clock, db, provider=provider, sender=sender)
    rel = _rel(state)
    now = clock.ts()
    # 时间上离上次聊天足够远，避免 gap 闸门
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    cfg.set("generate_mode", "direct", persist=False)
    cfg.set("min_gap_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("user_cooldown_minutes", 0, persist=False)
    eng.register_target(UMO, UID, "default", False, now)

    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is True, res
    assert res["via"] == "direct"
    assert sender.sent and sender.sent[0][1] == "在干嘛呀，有点想你了"
    assert provider.calls and "主动" in provider.calls[0]["prompt"]
    # 账本、事件、last_proactive、冲动扣减
    ledger = db.recent_ledger(UMO, limit=5)
    assert ledger and ledger[0]["state"] == "delivered"
    assert db.recent_events("default", UID, kinds=["proactive"])
    assert db.get_meta(f"last_proactive:{UMO}")["code"] == E.OK
    # 再尝试一次：冷却/间隔拦住（同一时间点）
    res2 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=False))
    assert res2["ok"] is False


def test_engine_direct_verify_failure_records_failure(tmp_path, clock, db):
    provider = FakeProvider(response="这是主动消息，请查收")
    sender = _Sender()
    cfg, eng, state = _engine(tmp_path, clock, db, provider=provider, sender=sender)
    rel = _rel(state)
    now = clock.ts()
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    cfg.set("generate_mode", "direct", persist=False)
    cfg.set("min_gap_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("user_cooldown_minutes", 0, persist=False)
    cfg.set("remedy_retry_attempts", 0, persist=False)
    eng.register_target(UMO, UID, "default", False, now)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is False and res["code"] == E.VERIFY_INTENT_LEAK
    assert sender.sent == []
    ledger = db.recent_ledger(UMO, limit=5)
    assert ledger and ledger[0]["state"] == "failed"


def test_engine_gate_blocks_and_records_skip(tmp_path, clock, db):
    provider = FakeProvider(response="在干嘛呀")
    sender = _Sender()
    cfg, eng, state = _engine(tmp_path, clock, db, provider=provider, sender=sender)
    rel = _rel(state)
    now = clock.ts()
    rel.last_talk_at = now - 3600
    state.save(rel)
    eng.register_target(UMO, UID, "default", False, now)
    eng.pause(UMO, True)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is False and res["code"] == E.PAUSED
    assert sender.sent == []
    assert db.get_meta(f"last_proactive:{UMO}")["via"] == "skipped"
    eng.pause(UMO, False)
    # 低冲动（force=False）
    res2 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=False))
    assert res2["ok"] is False


def test_engine_wake_mode_flow(tmp_path, clock, db):
    wake = _WakeRecorder()
    cfg, eng, state = _engine(tmp_path, clock, db, wake_fn=wake)
    rel = _rel(state)
    now = clock.ts()
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    cfg.set("min_gap_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("user_cooldown_minutes", 0, persist=False)
    eng.register_target(UMO, UID, "default", False, now)

    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is True and res["via"] == "wake"
    assert wake.calls and "【主动消息任务】" in wake.calls[0][1]
    pending = db.get_meta(f"proactive_pending:{UMO}")
    assert isinstance(pending, dict) and pending["cue"]

    # 再次尝试：已有 pending → ALREADY_PENDING
    res2 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res2["ok"] is False and res2["code"] == E.ALREADY_PENDING

    # wake 事件：on_llm_request → 注入块 + 设 extra
    event = _FakeWakeEvent(UMO, cue=pending["cue"])
    assert eng.is_wake_event(event) is True
    req = _FakeReq()
    out = asyncio.run(eng.on_wake_request(event, req))
    assert out["cue"] == pending["cue"]
    assert req.extra_user_content_parts, "应追加主动任务临时块"
    assert "【主动消息任务】" in req.extra_user_content_parts[0].text
    assert event.get_extra("_hc_proactive") is True
    meta = db.get_meta(f"last_injection:{UMO}")
    assert meta["mode"] == "proactive_wake"
    assert any(b["name"] == "proactive" for b in meta["blocks"])

    # on_llm_response：校验通过 → 改写响应文本并记账
    resp = _FakeResp("在干嘛呀，有点想你了")
    out2 = asyncio.run(eng.on_wake_response(event, resp))
    assert out2["ok"] is True
    assert db.get_meta(f"last_proactive:{UMO}")["via"] == "wake"
    assert event.get_extra("_hc_mem_bot_captured") is True

    # after_wake_sent：清理 pending
    asyncio.run(eng.after_wake_sent(event))
    assert db.get_meta(f"proactive_pending:{UMO}") is None


def test_engine_wake_response_verify_rewrites(tmp_path, clock, db):
    cfg, eng, state = _engine(tmp_path, clock, db)
    now = clock.ts()
    eng._set_pending(
        UMO,
        {
            "ts": now,
            "ledger_id": 0,
            "cue": "【主动消息任务】x",
            "kind": "impulse",
            "intent": "impulse",
            "user_id": UID,
            "role_id": "default",
            "is_group": False,
            "gates": [],
        },
    )
    event = _FakeWakeEvent(UMO, cue="【主动消息任务】x")
    event.set_extra("_hc_proactive", True)
    resp = _FakeResp("这是主动消息，请查收")
    cfg.set("remedy_retry_attempts", 0, persist=False)
    out = asyncio.run(eng.on_wake_response(event, resp))
    assert out["ok"] is False and out["code"] == E.VERIFY_INTENT_LEAK
    assert db.get_meta(f"proactive_pending:{UMO}") is None
    ledger = db.recent_ledger(UMO, limit=3)
    assert ledger and ledger[0]["state"] == "failed"


def test_engine_hint_block_and_explain(tmp_path, clock, db):
    cfg, eng, state = _engine(tmp_path, clock, db)
    now = clock.ts()
    assert eng.hint_block(UMO, "default", UID, False, now) == ""
    # 把冲动推到阈值附近
    st = eng.urge.load(UMO)
    st.value = FIRE_THRESHOLD * 0.7
    eng.urge.save(UMO, st)
    hint = eng.hint_block(UMO, "default", UID, False, now)
    assert "此刻的念头" in hint
    assert eng.hint_block(UMO, "default", UID, True, now) == ""
    text = eng.explain(UMO)
    assert "【主动消息状态】" in text and "冲动" in text


def test_engine_tick_multiple_targets(tmp_path, clock, db):
    provider = FakeProvider(response="在干嘛呀")
    sender = _Sender()
    cfg, eng, state = _engine(tmp_path, clock, db, provider=provider, sender=sender)
    cfg.set("generate_mode", "direct", persist=False)
    cfg.set("min_gap_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("user_cooldown_minutes", 0, persist=False)
    now = clock.ts()
    for i in range(3):
        uid = f"2000{i}"
        umo = f"aiocqhttp:FriendMessage:{uid}"
        rel = state.get_or_create("default", uid)
        rel.last_talk_at = now - 3600
        state.save(rel)
        eng.register_target(umo, uid, "default", False, now)
        # 把冲动预置到阈值以上（否则首轮结算只记录时间锚点，会被 LOW_URGE 拦下）
        st = eng.urge.load(umo)
        st.value = FIRE_THRESHOLD * 1.2
        st.updated_at = now
        eng.urge.save(umo, st)
    res = asyncio.run(eng.tick(now=now))
    assert res["ok"] is True and res["targets"] == 3
    assert len(res["results"]) == 3
    assert sender.sent, "至少有一个目标应成功发送（低冲动可能被拦）"


def test_engine_restart_persistence(tmp_path, clock, db):
    provider = FakeProvider(response="在干嘛呀")
    sender = _Sender()
    cfg, eng, state = _engine(tmp_path, clock, db, provider=provider, sender=sender)
    now = clock.ts()
    rel = _rel(state)
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    cfg.set("generate_mode", "direct", persist=False)
    cfg.set("min_gap_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("user_cooldown_minutes", 0, persist=False)
    eng.register_target(UMO, UID, "default", False, now)
    asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    # 新引擎实例（模拟重启）：账本/冷却/目标仍在
    cfg2, eng2, _state2 = _engine(tmp_path, clock, db, provider=provider, sender=sender)
    assert any(t["umo"] == UMO for t in eng2.targets())
    assert db.count_ledger(UMO, since_ts=0) >= 1
    # 立即再尝试应被冷却拦住
    res = asyncio.run(eng2.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=False))
    assert res["ok"] is False


def test_engine_can_trigger_manual_permission(tmp_path, clock, db):
    cfg, eng, state = _engine(tmp_path, clock, db)

    class _Ev:
        def __init__(self, uid, admin=False, group=""):
            self._uid = uid
            self._admin = admin
            self._group = group

        def get_sender_id(self):
            return self._uid

        def is_admin(self):
            return self._admin

        def get_group_id(self):
            return self._group

    assert eng.guards.can_trigger(_Ev("999"))[0] is True  # 私聊默认允许
    assert eng.guards.can_trigger(_Ev("999", group="g1"))[0] is False
    assert eng.guards.can_trigger(_Ev("999", admin=True, group="g1"))[0] is True
    cfg.set("allowed_trigger_uids", ["777"], persist=False)
    assert eng.guards.can_trigger(_Ev("777", group="g1"))[0] is True


# ---------------------------------------------------------------------- 插件集成
class _FakePluginEvent:
    def __init__(self, text: str = "", umo: str = UMO, uid: str = UID, group_id: str = "", admin: bool = False):
        self.message_str = text
        self.unified_msg_origin = umo
        self._uid = uid
        self._group_id = group_id
        self._admin = admin
        self._extras: dict = {}
        self.message_obj = types.SimpleNamespace(
            sender=types.SimpleNamespace(user_id=uid), message=[], group_id=group_id
        )

    def get_sender_id(self):
        return self._uid

    def get_group_id(self):
        return self._group_id

    def get_message_str(self):
        return self.message_str

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def set_extra(self, key, value):
        self._extras[key] = value

    def is_admin(self):
        return self._admin

    def plain_result(self, text):
        return text


def test_plugin_initializes_proactive_and_registers_target(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        assert plugin._ready and plugin.proactive is not None
        event = _FakePluginEvent(text="你好呀")
        await plugin.observe_message(event)
        targets = plugin.proactive.targets()
        assert any(t["umo"] == UMO and t["is_group"] is False for t in targets)
        # 心跳启动/停止（无 context 时 start 直接返回，不应抛错）
        await plugin.initialize()
        await plugin.terminate()
        assert plugin.proactive is not None

    try:
        asyncio.run(scenario())
    finally:
        pass


def test_plugin_wake_hooks_end_to_end(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        now = plugin.clock.ts()
        # 制造 pending 并模拟 wake 事件经过插件钩子
        plugin.proactive._set_pending(
            UMO,
            {
                "ts": now,
                "ledger_id": 0,
                "cue": "【主动消息任务】现在没有人给你发消息，你想主动发一条消息。",
                "kind": "impulse",
                "intent": "impulse",
                "user_id": UID,
                "role_id": "default",
                "is_group": False,
                "gates": [],
            },
        )
        event = _FakeWakeEvent(UMO, cue="【主动消息任务】现在没有人给你发消息，你想主动发一条消息。")
        req = _FakeReq()
        await plugin.on_llm_request(event, req)
        assert event.get_extra("_hc_proactive") is True
        assert req.extra_user_content_parts
        assert any("【主动消息任务】" in getattr(p, "text", "") for p in req.extra_user_content_parts)
        # wake 事件不应被记成用户消息
        assert not plugin.memory.store.recent_events("default", UMO, limit=5)

        resp = _FakeResp("在干嘛呀，有点想你了")
        await plugin.on_llm_response(event, resp)
        meta = plugin.db.get_meta(f"last_proactive:{UMO}")
        assert meta and meta["via"] == "wake"
        # 普通回合结算不应发生（没有 turn 事件）
        assert not [r for r in plugin.db.recent_events("default", UID, limit=5) if r["kind"] == "turn"]

        await plugin.after_message_sent(event)
        assert plugin.db.get_meta(f"proactive_pending:{UMO}") is None

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_commands_proactive_group_debug(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
    event = _FakePluginEvent(text="", admin=True)

    async def call(args: str) -> str:
        return await plugin.commands.handle(event, args)

    async def scenario():
        out = await call("proactive status")
        assert "【主动消息状态】" in out
        out = await call("proactive off")
        assert "已暂停" in out
        out = await call("proactive status")
        assert "暂停：是" in out
        out = await call("proactive on")
        assert "已恢复" in out
        out = await call("group status")
        assert "【群聊主动状态】" in out
        out = await call("group on")
        assert "已开启" in out
        assert plugin.config.get_bool("group_proactive_enabled", False) is True
        out = await call("group off")
        assert "已关闭" in out
        out = await call("debug on")
        assert "已开启" in out
        assert plugin.config.get_bool("injection_debug_log", False) is True
        out = await call("debug off")
        assert "已关闭" in out
        out = await call("history import --dry-run")
        assert "历史导入" in out

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_non_admin_cannot_toggle_proactive(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
    # 群聊里非管理员
    event = _FakePluginEvent(text="", umo=GUMO, uid="123456", group_id="999999", admin=False)

    async def scenario():
        out = await plugin.commands.handle(event, "proactive off")
        assert "权限" in out
        out = await plugin.commands.handle(event, "group on")
        assert "权限" in out
        # 群聊 status 仍可看
        out = await plugin.commands.handle(event, "group status")
        assert "【群聊主动状态】" in out

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_proactive_config_keys_and_schema():
    from astrbot_plugin_humanoid_companion.core.defaults import TYPES, INTERNAL_DEFAULTS

    for k in (
        "proactive_enabled",
        "generate_mode",
        "wake_history_mode",
        "heartbeat_min_minutes",
        "max_sends_per_round",
        "group_proactive_enabled",
        "allow_burst",
        "remedy_retry_attempts",
        "seed_users",
        "max_message_length",
    ):
        assert k in TYPES and k in INTERNAL_DEFAULTS
    assert INTERNAL_DEFAULTS["proactive_enabled"] is True
    assert INTERNAL_DEFAULTS["group_proactive_enabled"] is False
    assert INTERNAL_DEFAULTS["generate_mode"] == "wake"


# ---------------------------------------------------------------- P0/P1 与新增键
class _GateProvider(FakeProvider):
    """按 prompt 区分「LLM 闸门」与正文生成的假 Provider。"""

    def __init__(self, gate: str = "YES", response: str = "在干嘛呀，有点想你了") -> None:
        super().__init__(response=response)
        self.gate = gate

    async def chat(self, prompt: str, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        if "【LLM 闸门】" in prompt:
            return LLMResult(ok=True, text=self.gate)
        return LLMResult(ok=True, text=self.response)


class _SeqProvider(FakeProvider):
    """按调用顺序返回预设响应的假 Provider（补救重试测试）。"""

    def __init__(self, responses: list[str]) -> None:
        super().__init__(response="")
        self.responses = list(responses)

    async def chat(self, prompt: str, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        idx = min(len(self.calls) - 1, len(self.responses) - 1)
        return LLMResult(ok=True, text=self.responses[idx])


class _SeqSender:
    """按顺序返回成功/失败的假 sender（重试测试）。"""

    def __init__(self, results: list[bool]) -> None:
        self.results = list(results)
        self.sent: list[tuple[str, str]] = []
        self.calls = 0

    async def __call__(self, umo: str, text: str) -> bool:
        self.sent.append((umo, text))
        idx = min(self.calls, len(self.results) - 1)
        self.calls += 1
        return bool(self.results[idx])


def _prep_direct(tmp_path, clock, db, **kwargs):
    """准备一条可立即发送的私聊：间隔/冷却清零，最后互动在 1 小时前。"""
    provider = kwargs.pop("provider", FakeProvider(response="在干嘛呀，有点想你了"))
    sender = kwargs.pop("sender", _Sender())
    cfg, eng, state = _engine(tmp_path, clock, db, provider=provider, sender=sender, **kwargs)
    now = clock.ts()
    rel = _rel(state)
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    cfg.set("generate_mode", "direct", persist=False)
    cfg.set("min_gap_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("user_cooldown_minutes", 0, persist=False)
    eng.register_target(UMO, UID, "default", False, now)
    return cfg, eng, state, rel, provider, sender, now


def test_engine_preview_dry_run_is_pure(tmp_path, clock, db):
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db)
    before = eng.urge.load(UMO).value
    res = asyncio.run(eng.preview(UMO, user_id=UID, role_id="default", is_group=False, now=now))
    assert res["ok"] is True, res
    assert res["dry_run"] is True
    assert res["detail"] == "预览（未发送，未记账）"
    assert res["text"] == "在干嘛呀，有点想你了"
    assert res["why"]["dry_run"] is True
    assert res["verify"]["ok"] is True
    # 干跑不发送、不记账、不写 last_proactive/pending/why、不扣冲动
    assert sender.sent == []
    assert db.recent_ledger(UMO, limit=5) == []
    assert db.get_meta(f"last_proactive:{UMO}") is None
    assert db.get_meta(f"proactive_pending:{UMO}") is None
    assert db.get_meta(f"proactive_why:{UMO}") is None
    assert int(db.get_relation("default", UID).last_proactive_at or 0) == 0
    assert eng.urge.load(UMO).value == before


def test_engine_simulated_mode_never_sends_or_wakes(tmp_path, clock, db):
    wake = _WakeRecorder()
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db, wake_fn=wake)
    cfg.set("generate_mode", "wake", persist=False)
    cfg.set("simulated_message_enabled", True, persist=False)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["dry_run"] is True and res["ok"] is True, res
    assert "预览" in res["detail"]
    assert sender.sent == [] and wake.calls == []
    assert db.recent_ledger(UMO, limit=5) == []
    assert db.get_meta(f"last_proactive:{UMO}") is None
    assert db.get_meta(f"proactive_pending:{UMO}") is None


def test_engine_llm_gate_blocks_then_allows(tmp_path, clock, db):
    gate_provider = _GateProvider(gate="不，现在不合适")
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db, provider=gate_provider)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is False and res["code"] == E.LOW_URGE
    assert "LLM 闸门" in res["detail"]
    assert sender.sent == [] and db.recent_ledger(UMO, limit=5) == []
    assert db.get_meta(f"last_proactive:{UMO}")["via"] == "skipped"
    assert any("【LLM 闸门】" in c["prompt"] for c in gate_provider.calls)
    # 关掉闸门后同一时刻可发
    cfg.set("llm_gate", False, persist=False)
    res2 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res2["ok"] is True, res2
    assert sender.sent and sender.sent[0][1] == "在干嘛呀，有点想你了"


def test_engine_llm_gate_yes_passes(tmp_path, clock, db):
    gate_provider = _GateProvider(gate="YES")
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db, provider=gate_provider)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is True, res
    assert len(gate_provider.calls) == 2
    assert "【LLM 闸门】" in gate_provider.calls[0]["prompt"]
    assert "【LLM 闸门】" not in gate_provider.calls[1]["prompt"]
    assert sender.sent and sender.sent[0][1] == "在干嘛呀，有点想你了"


def test_engine_strict_provider_and_output_token_keys(tmp_path, clock, db):
    provider = FakeProvider(response="在干嘛呀，有点想你了")
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db, provider=provider)
    # strict_proactive_provider：未配置专用 provider → 失败，且不计入发送熔断
    cfg.set("strict_proactive_provider", True, persist=False)
    cfg.set("proactive_llm_provider_id", "", persist=False)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is False and res["code"] == E.NOT_CONFIGURED
    assert "strict_proactive_provider" in res["detail"]
    assert sender.sent == []
    ledger = db.recent_ledger(UMO, limit=5)
    assert ledger and ledger[0]["state"] == "failed"
    assert eng.guards.check_budget(UMO, now, rel)[0] is True
    # 关掉 strict 后正常发送；max_output_tokens_enabled 控制 max_tokens
    cfg.set("strict_proactive_provider", False, persist=False)
    cfg.set("llm_gate", False, persist=False)
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    res2 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res2["ok"] is True, res2
    assert provider.calls[-1]["max_tokens"] == 240  # max(64, min(2048, 120*2))
    cfg.set("max_output_tokens_enabled", False, persist=False)
    provider.response = "今天天气真不错"
    rel.last_talk_at = now - 3600
    rel.last_proactive_at = 0
    state.save(rel)
    res3 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res3["ok"] is True, res3
    assert provider.calls[-1]["max_tokens"] == 0


def test_engine_closing_guard_prompt_and_farewell_guard(tmp_path, clock, db):
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db)
    cfg.set("closing_guard_prompt_enabled", True, persist=False)
    cfg.set("llm_gate", False, persist=False)
    db.add_event("default", UID, "turn", "我先睡了，晚安", scope=UMO, ts=now - 60)
    rel.last_talk_at = now - 60
    state.save(rel)
    assert "【收尾提示】" in eng.hint_block(UMO, "default", UID, False, now)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is True, res
    assert "【收尾提示】" in provider.calls[-1]["prompt"]
    # closing_guard_enabled：道别窗口内不出候选（硬保护）
    cfg.set("closing_guard_enabled", True, persist=False)
    assert eng.candidates.private_candidates(UMO, "default", UID, rel, now) == []


def test_engine_remedy_retry_recovers(tmp_path, clock, db):
    provider = _SeqProvider(["这是主动消息，请查收", "在干嘛呀，有点想你了"])
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db, provider=provider)
    cfg.set("llm_gate", False, persist=False)
    cfg.set("remedy_retry_attempts", 2, persist=False)
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is True, res
    assert res["text"] == "在干嘛呀，有点想你了"
    assert len(provider.calls) == 2
    assert "【补救】" in provider.calls[1]["prompt"]
    assert sender.sent and sender.sent[0][1] == "在干嘛呀，有点想你了"
    assert db.recent_ledger(UMO, limit=5)[0]["state"] == "delivered"


def test_guards_cooling_no_reply_and_adaptive(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    now = clock.ts()
    g = GuardChain(cfg, db, clock)
    # cooling_no_proactive_days：冷静期结束后 N 天内不主动
    rel.cooling_until = now - 600
    ok, code, detail = g.check_cooling(rel, now)
    assert ok is False and code == E.COOLDOWN
    assert "冷静期" in detail and "cooling_no_proactive_days=3" in detail
    assert g.check_cooling(rel, now + 3 * 86400 + 600)[0] is True
    cfg.set("cooling_no_proactive_days", 0, persist=False)
    assert g.check_cooling(rel, now)[0] is True
    cfg.set("cooling_no_proactive_days", 3, persist=False)
    rel.cooling_until = 0
    assert g.check_cooling(rel, now)[0] is True

    # 无回复放大与自适应（关抖动/周末）
    cfg.set("user_cooldown_minutes", 0, persist=False)
    cfg.set("hard_gap_minutes", 0, persist=False)
    cfg.set("min_gap_minutes", 30, persist=False)
    cfg.set("gap_jitter_low", 1.0, persist=False)
    cfg.set("gap_jitter_high", 1.0, persist=False)
    cfg.set("weekend_boost", False, persist=False)
    cfg.set("adaptive_reply_rate", False, persist=False)
    rel = _rel(state)
    rel.affinity = 60
    rel.last_talk_at = now - 40 * 60
    rel.last_proactive_at = 0
    rel.no_reply_streak = 0
    state.save(rel)
    assert g.check_gap(UMO, rel, now)[0] is True  # 40 分钟 >= 30 分钟
    # 上一次主动在用户最后一句之后（没被回复），无回复计数才保留并放大间隔
    rel.last_proactive_at = now - 35 * 60
    rel.no_reply_streak = 2
    ok, code, detail = g.check_gap(UMO, rel, now)
    assert ok is False and code == E.GAP_TOO_SHORT and "有效间隔 60 分钟" in detail

    # 干跑不落盘：last_talk > last_pro 的自愈清零只在 persist=True 时写
    rel.last_proactive_at = now - 3000
    rel.last_talk_at = now - 2400
    rel.no_reply_streak = 2
    state.save(rel)
    g.check_gap(UMO, rel, now, persist=False)
    assert int(db.get_relation("default", UID).no_reply_streak or 0) == 2
    g.check_gap(UMO, rel, now, persist=True)
    assert int(db.get_relation("default", UID).no_reply_streak or 0) == 0

    # 自适应：近 2h 有 2 次发送、0 次回复 → 间隔 ×1.5
    cfg.set("adaptive_reply_rate", True, persist=False)
    rel.last_talk_at = now - 40 * 60
    rel.last_proactive_at = 0
    rel.no_reply_streak = 0
    state.save(rel)
    for _ in range(2):
        db.add_ledger(
            UMO, user_id=UID, kind="greeting", intent="greeting", text="hi", state="delivered", ts=now - 600
        )
    ok, code, detail = g.check_gap(UMO, rel, now)
    assert ok is False and "有效间隔 45 分钟" in detail


def test_guards_breaker_counts_only_send_failures(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    now = clock.ts()
    g = GuardChain(cfg, db, clock)
    cfg.set("hourly_sends_cap", 100, persist=False)
    cfg.set("daily_sends_cap", 100, persist=False)
    for kind in ("llm", "verify"):
        for _ in range(2):
            db.add_ledger(
                UMO, user_id=UID, kind="impulse", intent="impulse", text="", state="failed",
                ts=now, meta={"error_kind": kind, "role_id": "default"},
            )
    assert g.check_budget(UMO, now, rel)[0] is True
    for _ in range(2):
        db.add_ledger(
            UMO, user_id=UID, kind="impulse", intent="impulse", text="", state="failed",
            ts=now, meta={"error_kind": "send", "role_id": "default"},
        )
    ok, code, detail = g.check_budget(UMO, now, rel)
    assert ok is False and code == E.BREAKER_OPEN and "发送失败 2 次" in detail


def test_candidates_anchors_consume_and_event_state(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    state = StateManager(cfg, db, clock)
    rel = _rel(state)
    now = clock.ts()
    b = CandidateBuilder(cfg, db, clock)
    # 时间锚点到点 → anchor 候选；消费一次后不再出现并进入冷却
    db.set_meta(
        f"proactive_anchors:{UMO}",
        [
            {
                "id": "time:1",
                "kind": "time",
                "about": "明天上午一起看展",
                "due_at": now - 60,
                "expire_at": now + 3600,
                "created_at": now - 3600,
                "consumed_at": 0,
            }
        ],
    )
    rel.affinity = 60
    rel.last_talk_at = now - 3600
    state.save(rel)
    cands = b.private_candidates(UMO, "default", UID, rel, now)
    anchors = [c for c in cands if c.kind == "anchor"]
    assert anchors and anchors[0].payload.get("anchor_id") == "time:1"
    assert anchors[0].priority == 78
    assert b.consume_anchor(UMO, "time:1", now) is True
    assert b.consume_anchor(UMO, "time:1", now) is False
    assert b._anchor_cooldown_ok(UMO, now) is False
    assert [c for c in b.private_candidates(UMO, "default", UID, rel, now) if c.kind == "anchor"] == []

    # followup：最后一条是用户消息且间隔在窗口内
    db.set_meta(f"last_user_at:{UMO}", now - 600)
    ev = b.event_state(UMO, "default", UID, now)
    assert ev["last_is_user_only"] is True and ev["last_bot_ts"] == 0
    kinds = {c.kind for c in b.private_candidates(UMO, "default", UID, rel, now)}
    assert "followup" in kinds

    # continue：最后一条是 bot 消息且之后没有用户消息
    db.set_meta(f"last_user_at:{UMO}", 0)
    db.set_meta(f"last_bot_at:{UMO}", now - 300)
    ev2 = b.event_state(UMO, "default", UID, now)
    assert ev2["last_is_bot_only"] is True and ev2["last_is_user_only"] is False
    kinds2 = {c.kind for c in b.private_candidates(UMO, "default", UID, rel, now)}
    assert "continue" in kinds2


def test_candidates_group_flow_closeout_and_no_warm_fallback(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    gm = GroupManager(cfg, db, clock)
    b = CandidateBuilder(cfg, db, clock)
    now = clock.ts()
    # 群聊进行中（最后一条消息在流窗口内，bot 距上次发言 >= 90s）
    gm.observe(GUMO, "20001", "小明", "有人吗", now - 130)
    gm.observe(GUMO, "20002", "小红", "今天好热", now - 125)
    gm.on_bot_message(GUMO, now - 110, proactive=True, text="在的")
    gm.observe(GUMO, "20001", "小明", "晚上吃啥", now - 80)
    cands = b.group_candidates(GUMO, now)
    kinds = {c.kind for c in cands}
    assert "group_flow" in kinds, cands
    assert "group_warm" not in kinds
    # 群收尾：窗口内 3 条消息 + 静默 60~300 秒
    gm2 = "aiocqhttp:GroupMessage:888888"
    for i in range(3):
        gm.observe(gm2, f"2000{i}", f"成员{i}", f"聊点什么{i}", now - 100 + i * 10)
    cands2 = b.group_candidates(gm2, now)
    closeouts = [c for c in cands2 if c.kind == "group_closeout"]
    assert closeouts and closeouts[0].payload["msg_count"] >= 3, cands2
    # 空群：只有破冰/话题，没有 group_warm 永在兜底
    gm3 = "aiocqhttp:GroupMessage:777777"
    kinds3 = {c.kind for c in b.group_candidates(gm3, now)}
    assert kinds3 == {"group_icebreak", "group_topic"}


def test_engine_observe_message_group_air_and_ignored(tmp_path, clock, db):
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db)
    # 私聊：入站消息清零无回复计数并写 last_user_at
    rel = db.get_relation("default", UID)
    rel.no_reply_streak = 2
    state.save(rel)
    out = eng.observe_message(UMO, role_id="default", user_id=UID, is_group=False, text="我回来了", sender_name="小A", now=now)
    assert out["ok"] is True and out.get("no_reply_streak") == 0
    assert db.get_meta(f"last_user_at:{UMO}") == now
    assert int(db.get_relation("default", UID).no_reply_streak or 0) == 0
    # note_bot_message：写 last_bot_at
    eng.note_bot_message(
        UMO, role_id="default", user_id=UID, text="欢迎回来", is_group=False, sender_name="角色", now=now + 5
    )
    assert db.get_meta(f"last_bot_at:{UMO}") == now + 5
    # 群聊：@/点名 → 读空气同意插话
    g2 = "aiocqhttp:GroupMessage:888888"
    out2 = eng.observe_message(
        g2, role_id="g", user_id="20001", is_group=True, text="在吗？", sender_name="小明",
        now=now, is_at=True, bot_names=("小助手",),
    )
    assert out2["air"]["join"] is True and out2["should_join"] is True
    # 群聊：bot 发言后第一条非 @ 消息计一次被无视
    eng.group.on_bot_message(g2, now - 50, proactive=True, text="大家好呀")
    out3 = eng.observe_message(
        g2, role_id="g", user_id="20002", is_group=True, text="今天好热", sender_name="小红",
        now=now + 1, bot_names=("小助手",),
    )
    assert out3["ignored_streak"] == 1


def test_delivery_retry_and_platform_breaker(tmp_path, clock, db):
    cfg = _cfg(tmp_path)
    now = clock.ts()
    seq = _SeqSender([False, True])
    cfg.set("send_retry_attempts", 1, persist=False)
    cfg.set("send_retry_interval_seconds", 0.0, persist=False)
    cfg.set("allow_burst", False, persist=False)
    d = Delivery(cfg, db, clock, sender=seq)
    res = asyncio.run(d.send_burst(UMO, "在干嘛呀"))
    assert res.ok is True and res.attempts == 2
    assert seq.sent == [(UMO, "在干嘛呀"), (UMO, "在干嘛呀")]
    assert d.platform_breaker_left(UMO, now) == 0
    # 平台熔断：连续 2 次发送失败（阈值 2）→ 冷却 300 秒；其他平台不受影响
    cfg.set("send_retry_attempts", 0, persist=False)
    cfg.set("platform_breaker_threshold", 2, persist=False)
    cfg.set("platform_breaker_cooldown_seconds", 300, persist=False)
    fail_sender = _Sender(ok=False)
    d2 = Delivery(cfg, db, clock, sender=fail_sender)
    for _ in range(2):
        r = asyncio.run(d2.send_burst(UMO, "在干嘛呀"))
        assert r.ok is False and r.code == E.SEND_FAILED
    left = d2.platform_breaker_left(UMO, now)
    assert 0 < left <= 300
    assert d2.platform_breaker_left("telegram:FriendMessage:10001", now) == 0


def test_engine_pre_send_recheck_breaker_and_quiet(tmp_path, clock, db):
    cfg, eng, state, rel, provider, sender, now = _prep_direct(tmp_path, clock, db)
    # 平台熔断：复核拦截且干跑不记账
    db.set_meta("proactive_platform_breaker:aiocqhttp", {"failures": 3, "until": now + 120, "last_fail": now})
    blocked = eng._pre_send_recheck(UMO, now, record=False)
    assert blocked is not None and blocked["code"] == E.BREAKER_OPEN
    assert "平台熔断" in blocked["detail"]
    assert db.get_meta(f"last_proactive:{UMO}") is None
    res = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=now, force=True))
    assert res["ok"] is False and res["code"] == E.BREAKER_OPEN and res["via"] == "recheck"
    assert sender.sent == []
    assert db.get_meta(f"last_proactive:{UMO}")["via"] == "skipped"
    # 安静时段复核：闸门通过时 22:59，生成/耗时跨入 23:01 → 复核拦截
    db.set_meta("proactive_platform_breaker:aiocqhttp", {"failures": 0, "until": 0})
    clock.advance(hours=12, minutes=59)
    t0 = clock.ts()
    clock.advance(minutes=2)
    cfg.set("llm_gate", False, persist=False)
    cfg.set("pre_send_quiet_recheck", True, persist=False)
    res2 = asyncio.run(eng.try_once(UMO, user_id=UID, role_id="default", is_group=False, now=t0, force=True))
    assert res2["ok"] is False and res2["code"] == E.QUIET_HOURS and res2["via"] == "recheck"
    assert sender.sent == []


def test_verify_context_rules(tmp_path):
    cfg = _cfg(tmp_path)
    r = verify_text("今天天气真不错", cfg, cross_user_texts=["今天天气真不错"])
    assert r.ok is False and r.code == E.VERIFY_REPEAT and "其他用户" in r.detail
    r = verify_text("在干嘛呀", cfg, inflight_texts=["在干嘛呀"])
    assert r.ok is False and r.code == E.VERIFY_REPEAT and "在途" in r.detail
    r = verify_text("我在楼下买了杯奶茶", cfg, same_event_texts=["在楼下买了杯奶茶"])
    assert r.ok is False and r.code == E.VERIFY_REPEAT and "同一事件" in r.detail
    r = verify_text("我刚吃完火锅回来", cfg, evidence=["今天天气不错"])
    assert r.ok is False and r.code == E.VERIFY_FAILED and "无依据" in r.detail
    r = verify_text("我刚吃完火锅回来", cfg, evidence=["今天和朋友去吃了火锅"])
    assert r.ok is True, r
    r = verify_text("抱歉，我不能帮你做这个", cfg)
    assert r.ok is False and r.code == E.VERIFY_TEMPLATE and "拒答" in r.detail
