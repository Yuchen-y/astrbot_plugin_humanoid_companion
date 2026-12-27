"""生活域扩展测试（任务 task-6）：P0-3/P0-4/P0-5、P1-1/P1-4/P1-5/P1-7、P2-1。

每个用例都验证“真正生效”：不仅调用方法，还检查注入文本/DB 状态/配置开关。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from .conftest import FakeClock, FakeProvider

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.db import Database
from astrbot_plugin_humanoid_companion.inject.builder import (
    FALLBACK_NOTE,
    PREAMBLE,
    SYSTEM_FALLBACK_MARK,
    InjectBuilder,
    InjectContext,
    _humanize_gap,
)
from astrbot_plugin_humanoid_companion.roleplay.body import BodyManager
from astrbot_plugin_humanoid_companion.roleplay.group_style import GroupStyleManager
from astrbot_plugin_humanoid_companion.roleplay.input_state import InputStateManager
from astrbot_plugin_humanoid_companion.roleplay.master import MasterManager
from astrbot_plugin_humanoid_companion.roleplay.mood import MoodManager
from astrbot_plugin_humanoid_companion.roleplay.outfit import OutfitManager
from astrbot_plugin_humanoid_companion.roleplay.persona import Persona
from astrbot_plugin_humanoid_companion.roleplay.psyche import URGE_MARK, PsycheManager
from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager
from astrbot_plugin_humanoid_companion.roleplay.state import StateManager
from astrbot_plugin_humanoid_companion.roleplay.weather import WeatherManager

UID = "10001"
UMO = f"aiocqhttp:FriendMessage:{UID}"


class FakeReq:
    def __init__(self, system_prompt: str = "基础系统提示") -> None:
        self.system_prompt = system_prompt
        self.extra_user_content_parts: list = []
        self.prompt = "用户消息"
        self.contexts: list = []


class SlotsNoPartsReq:
    """不能挂 extra_user_content_parts 的请求对象：用于验证降级到 contexts。"""

    __slots__ = ("system_prompt", "contexts", "prompt")

    def __init__(self) -> None:
        self.system_prompt = "基础系统提示"
        self.contexts: list = []
        self.prompt = "用户消息"


class SlotsOnlySystemReq:
    """只有 system_prompt 的请求对象：用于验证再降级到 system_prompt。"""

    __slots__ = ("system_prompt",)

    def __init__(self) -> None:
        self.system_prompt = "基础系统提示"


class FakeEvent:
    def __init__(self, text: str = "") -> None:
        self.message_str = text
        self.unified_msg_origin = UMO
        self._extras: dict = {}

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def set_extra(self, key, value) -> None:
        self._extras[key] = value


def _make_all(config: Config, db: Database, clock: FakeClock):
    persona = Persona(config)
    state = StateManager(config, db, clock)
    mood = MoodManager(config, db, clock, None)
    weather = WeatherManager(config, db, clock)
    body = BodyManager(config, db, clock, weather=weather)
    schedule = ScheduleManager(config, db, clock, persona, None)
    psyche = PsycheManager(config, db, clock, persona, None)
    master = MasterManager(config, db, clock, persona)
    gs = GroupStyleManager(config, db, clock)
    inp = InputStateManager(config, db, clock)
    outfit = OutfitManager(config, db, clock, persona)
    builder = InjectBuilder(
        config, db, clock, persona, state, mood, body, schedule, psyche, master, gs, inp, outfit
    )
    return {
        "config": config,
        "db": db,
        "clock": clock,
        "persona": persona,
        "state": state,
        "mood": mood,
        "weather": weather,
        "body": body,
        "schedule": schedule,
        "psyche": psyche,
        "master": master,
        "gs": gs,
        "inp": inp,
        "outfit": outfit,
        "builder": builder,
    }


def _ensure(sched, role_id: str = "default", umo: str = UMO, now: int | None = None):
    """同步包装异步的 ScheduleManager.ensure_today（测试里统一用）。"""
    return asyncio.run(sched.ensure_today(role_id, umo, now=now))


def _ctx(text: str, **kw) -> InjectContext:
    kw.setdefault("umo", UMO)
    kw.setdefault("role_id", "default")
    kw.setdefault("user_id", UID)
    kw.setdefault("user_text", text)
    return InjectContext(**kw)


def _block(res, name: str) -> str:
    """拼接结果里某块文本（按块名从 blocks 元数据无法还原文本，这里用名称映射）。"""
    mapping = {
        "state": "【当前状态】",
        "body": "【身体与日程】",
        "time": "【Core本地时钟】",
        "time_gap": "【Core会话间隔】",
        "psyche": "【心事与自我】",
        "psyche_urge": "【憋着想说的话】",
        "prompt_self": "【我眼里的自己】",
        "prompt_goals": "【我正在推进的事】",
        "prompt_journal": "【我最近经历的】",
        "prompt_peer": "【我眼里的对方】",
        "relationship": "【你与对方】",
        "input": "【对方状态】",
    }
    marker = mapping.get(name)
    if not marker or marker not in res.text:
        return ""
    tail = res.text.split(marker, 1)[1]
    nxt = tail.find("\n\n【")
    return tail if nxt < 0 else tail[:nxt]


# ====================================================================== P0-3 活动注入策略（默认 always；on_ask 可选）
def test_activity_default_always_injects_current_activity(tmp_path, clock, db):
    """默认 inject_activity_mode=always：普通闲聊也带当前活动/日程（修复「日程是摆设」）。"""
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])

    plain = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    body = _block(plain, "body")
    assert "你正在学习/工作" in body
    assert "接下来 12:00 你打算吃午饭" in body
    # 当天经历/睡眠仍只在被问时注入
    assert "今天到现在做过的事" not in body


def test_activity_on_ask_only_when_asked(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("inject_activity_mode", "on_ask")
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])

    # 显式 on_ask：普通闲聊不带当前活动/当天经历
    plain = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    body = _block(plain, "body")
    assert "你正在" not in body
    assert "今天到现在做过的事" not in body
    assert "你正在睡觉" not in body

    # 问「在干嘛」才报当前活动
    asked = m["builder"].build(_ctx("你在干嘛呢", now=clock.ts()))
    body2 = _block(asked, "body")
    assert "你正在学习/工作" in body2
    assert "（学校/公司）" in body2
    assert "接下来 12:00 你打算吃午饭" in body2

    # 问「今天做了什么」才报当天经历 + 睡眠时长
    asked2 = m["builder"].build(_ctx("你今天都做了什么", now=clock.ts()))
    body3 = _block(asked2, "body")
    assert "今天到现在做过的事：" in body3
    assert "昨夜睡了" in body3
    assert "通勤" in body3


def test_activity_mode_always_and_never(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("inject_activity_mode", "always")
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    always = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    assert "你正在学习/工作" in _block(always, "body")

    config.set("inject_activity_mode", "never")
    never = m["builder"].build(_ctx("你在干嘛", now=clock.ts()))
    body = _block(never, "body")
    assert "你正在" not in body
    assert "今天到现在做过的事" not in body


def test_never_mode_still_injects_schedule_only_if_configured(tmp_path, clock, db):
    """never 模式：活动/日程/当天经历都不注入，但状态与时钟照常。"""
    config = Config({"data_dir": str(tmp_path)})
    config.set("inject_activity_mode", "never")
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    res = m["builder"].build(_ctx("你在干嘛，今天做了什么", now=clock.ts()))
    assert "state" in [b["name"] for b in res.blocks]
    assert "time" in [b["name"] for b in res.blocks]
    names = [b["name"] for b in res.blocks]
    assert "psyche" not in names or "心事" not in res.text  # 未达阈值时无心事
    assert "你正在" not in res.text


def test_ongoing_kept_every_round(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    m["schedule"].note_ongoing("default", "写完报告", now=clock.ts())
    res = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    assert "你手上还没做完的事：写完报告" in res.text

    # never 模式也不丢“手上还没做完的事”？never 表示完全不注入活动/日程/未完事项
    config.set("inject_activity_mode", "never")
    res2 = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    assert "你手上还没做完的事" not in res2.text


def test_activity_ask_word_lists(tmp_path, clock, db):
    from astrbot_plugin_humanoid_companion.roleplay.schedule import (
        asks_about_now,
        asks_about_self,
    )

    assert asks_about_now("你在干嘛")
    assert asks_about_now("在忙吗")
    assert not asks_about_now("今天天气不错")
    assert asks_about_self("你今天累不累")
    assert asks_about_self("睡得怎么样")
    assert asks_about_self("昨晚睡了多久")
    assert not asks_about_self("你好呀")


# ====================================================================== P0-4 注入健壮性
def test_apply_replay_idempotent_same_req(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    req = FakeReq()
    event = FakeEvent("你好")
    ctx = _ctx("你好", now=clock.ts(), event=event)
    r1 = m["builder"].apply(req, ctx)
    assert len(req.extra_user_content_parts) == 1
    assert req.extra_user_content_parts[0].text == r1.text
    assert event.get_extra("_hc_inject_mark")["blocks"] == [r1.text]

    # 同一请求+同一事件重放：不再追加第二份
    m["builder"].apply(req, ctx)
    assert len(req.extra_user_content_parts) == 1

    # 新请求对象（新的 round）：仍会注入一次
    req2 = FakeReq()
    r2 = m["builder"].apply(req2, _ctx("你好", now=clock.ts(), event=FakeEvent("你好")))
    assert len(req2.extra_user_content_parts) == 1
    assert r2.text


def test_apply_replay_no_event_still_idempotent(tmp_path, clock, db):
    """不传 event 时：同一 req 重放不重复追加；contexts 被清空后才会重新注入。"""
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    req = FakeReq()
    ctx = _ctx("你好", now=clock.ts())
    r1 = m["builder"].apply(req, ctx)
    assert len(req.extra_user_content_parts) == 1
    m["builder"].apply(req, ctx)
    assert len(req.extra_user_content_parts) == 1
    # 模拟宿主重建请求：临时块没了，重新注入
    req2 = FakeReq()
    r2 = m["builder"].apply(req2, ctx)
    assert len(req2.extra_user_content_parts) == 1
    assert r2.tokens > 0
    assert r2.text


def test_apply_fallback_to_contexts_when_temp_part_unavailable(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    req = SlotsNoPartsReq()
    ctx = _ctx("你好", now=clock.ts())
    res = m["builder"].apply(req, ctx)
    assert req.system_prompt.startswith("基础系统提示")
    assert len(req.contexts) == 1
    content = req.contexts[0]["content"]
    assert FALLBACK_NOTE in content
    assert "【当前状态】" in content
    assert res.text in content


def test_apply_fallback_to_system_prompt_last_resort(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    req = SlotsOnlySystemReq()
    ctx = _ctx("你好", now=clock.ts())
    res = m["builder"].apply(req, ctx)
    assert SYSTEM_FALLBACK_MARK in req.system_prompt
    assert "【当前状态】" in req.system_prompt
    assert res.text in req.system_prompt
    # 稳定块也进了 system_prompt
    assert "猫娘" in req.system_prompt or "角色名" in req.system_prompt or res.stable in req.system_prompt


def test_single_block_failure_isolated(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])

    def boom(*a, **k):
        raise RuntimeError("boom")

    m["state"].describe = boom
    m["body"].describe = boom
    m["psyche"].prompt_blocks = boom
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    names = [b["name"] for b in res.blocks]
    # state/body/prompt 块挂了，但 time 块仍在，且没有抛异常
    assert "time" in names
    assert "【Core本地时钟】" in res.text
    # 只有正常块，无空块
    assert "【当前状态】" not in res.text


def test_no_blocks_means_no_preamble(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("time_projection_enabled", False)
    config.set("soma_enabled", False)
    config.set("life_enabled", False)
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    # 把所有会产出内容的来源都置空（关系阶段引导/穿搭/天气/睡眠/群聊/输入状态）
    config.set("stage_guidance_enabled", False)
    config.set("outfit_enabled", False)
    config.set("weather_enabled", False)
    config.set("sleep_need_hours", 8.0)  # 默认 23-6 + 需求 8h → 无睡眠债
    for mgr in (m["state"], m["mood"]):
        mgr.describe = lambda *a, **k: ""
    m["body"].describe = lambda *a, **k: ""
    m["psyche"].describe = lambda *a, **k: ""
    m["psyche"].prompt_blocks = lambda *a, **k: []
    m["persona"].relation_hint = lambda *a, **k: ""
    m["persona"].stage_guidance_for = lambda *a, **k: ""
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert res.text == ""
    assert res.tokens == 0
    assert res.blocks == []
    assert not res.text.startswith(PREAMBLE)

    # 关闭 inject_enabled 同样不发
    config.set("inject_enabled", False)
    req = FakeReq()
    m["builder"].apply(req, _ctx("你好", now=clock.ts()))
    assert req.extra_user_content_parts == []
    assert req.contexts == []


def test_budget_drop_keeps_highest_priority_state(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("inject_token_budget", 100)
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    names = [b["name"] for b in res.blocks]
    assert "state" in names
    assert res.dropped, "超预算时应丢弃低优先级块"
    assert "body" in res.dropped or "time" in res.dropped
    assert res.text.startswith(PREAMBLE)
    assert res.tokens <= 100 + 60  # PREAMBLE 不参与预算，允许小误差


# ====================================================================== P0-5 本地时钟/会话间隔
def test_local_clock_block_every_round(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    text = _block(res, "time")
    assert "2026-12-25 10:00:00" in text
    assert "UTC+08:00" in text
    assert "不要调用系统工具查询当前时间" in text
    assert "可信的时间依据" in text
    assert "time" in [b["name"] for b in res.blocks]


def test_local_clock_disabled(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("time_projection_enabled", False)
    m = _make_all(config, db, clock)
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "【Core本地时钟】" not in res.text
    assert "【Core会话间隔】" not in res.text


def test_session_gap_between_requests(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])

    # 第一次请求：无间隔块
    e1 = FakeEvent("你好")
    r1 = m["builder"].apply(FakeReq(), _ctx("你好", now=clock.ts(), event=e1))
    assert "【Core会话间隔】" not in r1.text

    # 12 分钟后第二次请求：出现“12 分钟”
    clock.advance(minutes=12)
    e2 = FakeEvent("还在吗")
    r2 = m["builder"].apply(FakeReq(), _ctx("还在吗", now=clock.ts(), event=e2))
    gap = _block(r2, "time_gap")
    assert "上一条已记录的用户文本与本条相隔 12 分钟" in gap
    assert "time_gap" in [b["name"] for b in r2.blocks]

    # 跨越 3 小时 12 分
    clock.advance(hours=3, minutes=12)
    e3 = FakeEvent("我回来了")
    r3 = m["builder"].apply(FakeReq(), _ctx("我回来了", now=clock.ts(), event=e3))
    assert "3 小时 12 分" in _block(r3, "time_gap")


def test_humanize_gap_units():
    assert _humanize_gap(0) == "不到一分钟"
    assert _humanize_gap(45) == "不到一分钟"
    assert _humanize_gap(12 * 60) == "12 分钟"
    assert _humanize_gap(3 * 3600 + 12 * 60) == "3 小时 12 分"
    assert _humanize_gap(2 * 3600) == "2 小时"
    assert _humanize_gap(2 * 86400 + 4 * 3600) == "2 天 4 小时"
    assert _humanize_gap(86400) == "1 天"


# ====================================================================== P1-1 心理三层 / 憋着想说的话
def _make_trait(db: Database, role_id: str, trait: str, evidence: int, span_days: float, t0: int):
    db.upsert_trait(role_id, "", trait, confidence=0.8, ts=t0)
    for i in range(evidence - 1):
        db.upsert_trait(role_id, "", trait, confidence=0.8, ts=int(t0 + span_days * 86400) + i)


def test_prompt_blocks_three_layers(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("prompt_blocks_enabled", True)
    m = _make_all(config, db, clock)
    t0 = clock.ts() - 10 * 86400
    # 稳定特质：3 条证据、跨 4 天 → 进 prompt_self
    _make_trait(db, "default", "温柔", evidence=3, span_days=4, t0=t0)
    # 未晋升：只有 1 条证据 → 不进 prompt_self
    db.upsert_trait("default", "", "敏感", confidence=0.6, ts=t0)
    # 目标 + 当天事件（日记）
    db.add_goal("default", "学会做蛋糕")
    db.add_event("default", UID, "turn", "今天一起讨论了周末计划", ts=clock.ts() - 3600)
    m["psyche"].maybe_journal("default", UMO, now=clock.ts(), force=True)

    res = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    names = [b["name"] for b in res.blocks]
    assert "prompt_self" in names
    assert "prompt_goals" in names
    assert "prompt_journal" in names
    self_blk = _block(res, "prompt_self")
    assert "你稳定下来的特质：温柔" in self_blk
    assert "敏感" not in self_blk
    assert "你正在推进的事：学会做蛋糕" in _block(res, "prompt_goals")
    assert "周末计划" in _block(res, "prompt_journal")
    # 独立 header，不再挤在“心事与自我”里
    assert "【我眼里的自己】" in res.text
    assert "【我正在推进的事】" in res.text
    assert "【我最近经历的】" in res.text
    # 优先级低于 state
    prio = {b["name"]: i for i, b in enumerate(res.blocks)}
    assert prio["state"] < prio["prompt_self"]


def test_prompt_blocks_disabled_uses_old_describe(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("prompt_blocks_enabled", False)
    m = _make_all(config, db, clock)
    db.upsert_trait("default", "", "温柔", confidence=0.8, ts=clock.ts() - 10 * 86400)
    res = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    names = [b["name"] for b in res.blocks]
    assert "psyche" in names
    assert "prompt_self" not in names
    assert "你对自己的认识：温柔" in res.text


def test_urge_mark_and_concerns(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    psyche = m["psyche"]
    assert psyche.urge_to_speak("default", UID, now=clock.ts()) == ""

    psyche.add_concern("default", UID, "你今天是不是不开心", key="k0", significance=0.8, now=clock.ts())
    assert psyche.urge_to_speak("default", UID, now=clock.ts()) == "你今天是不是不开心"
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    names = [b["name"] for b in res.blocks]
    assert "psyche_urge" in names
    blk = _block(res, "psyche_urge")
    assert URGE_MARK in blk
    assert "你今天是不是不开心" in blk

    # 衰减：3 天后 0.8 * 0.88^3 ≈ 0.545 < 0.55 → 不再注入
    later = clock.ts() + 3 * 86400
    assert psyche.urge_to_speak("default", UID, now=later) == ""
    res2 = m["builder"].build(_ctx("你好", now=later))
    assert "psyche_urge" not in [b["name"] for b in res2.blocks]

    # 解决后也不再提示
    psyche.add_concern("default", UID, "另一件事", key="k1", significance=0.9, now=clock.ts())
    assert psyche.resolve_concern("default", UID, "k1") is True
    assert psyche.resolve_concern("default", UID, "k0") is True
    assert psyche.urge_to_speak("default", UID, now=clock.ts()) == ""


def test_peer_view_only_with_evidence(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    m = _make_all(config, db, clock)
    psyche = m["psyche"]
    # 无原文依据不记
    assert psyche.note_peer_trait("default", UID, "话少", evidence="") is False
    assert psyche.view_line("default", UID) == ""
    # 有依据才记，且注入里带“不是事实”的提示
    assert psyche.note_peer_trait("default", UID, "喜欢猫", evidence="我家猫今天又拆家了") is True
    line = psyche.view_line("default", UID)
    assert "你眼里的对方：喜欢猫" in line
    assert "别当成事实" in line
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "prompt_peer" in [b["name"] for b in res.blocks]
    assert "喜欢猫" in _block(res, "prompt_peer")


def test_journal_interval_and_daily_cap(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("psyche_min_interval_seconds", 600)
    config.set("psyche_daily_cap", 2)
    m = _make_all(config, db, clock)
    psyche = m["psyche"]
    db.add_event("default", UID, "turn", "上午一起看了电影", ts=clock.ts() - 600)
    first = psyche.maybe_journal("default", UMO, now=clock.ts())
    assert "上午一起看了电影" in first
    # 间隔内不重复写
    assert psyche.maybe_journal("default", UMO, now=clock.ts() + 100) == ""
    # 间隔后写第二篇
    second = psyche.maybe_journal("default", UMO, now=clock.ts() + 700)
    assert second != ""
    # 每日达上限（2）后不再写
    assert psyche.maybe_journal("default", UMO, now=clock.ts() + 1400) == ""
    # force 可以无视间隔/上限
    assert psyche.maybe_journal("default", UMO, now=clock.ts() + 1500, force=True) != ""


def test_reflect_adds_journal(tmp_path, clock, db):
    import asyncio

    config = Config({"data_dir": str(tmp_path)})
    provider = FakeProvider(
        response='{"traits":[{"trait":"温柔","confidence":0.8}],"goals":["学会做蛋糕"],"decisions":[]}'
    )
    m = _make_all(config, db, clock)
    psyche = PsycheManager(config, db, clock, m["persona"], provider)
    db.add_event("default", UID, "turn", "用户说喜欢我", ts=clock.ts() - 600)
    out = asyncio.run(psyche.reflect("default", UMO, now=clock.ts()))
    assert out["ok"] is True
    assert out["added"]["journal"] == 1
    assert psyche.journal_entries("default")
    # 反思本身也受 same 事件影响：特质已入库
    assert "温柔" in psyche.traits("default")


# ====================================================================== P1-4 过程时长 / 切换冷却
def test_process_durations_and_cooldown(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("process_min_duration", 20)
    config.set("process_max_duration", 180)
    config.set("last_interaction_threshold_minutes", 5)
    m = _make_all(config, db, clock)
    sched = m["schedule"]
    _ensure(sched)

    # 10:00 → 同步出「学习/工作」过程，预计时长 180 分钟（当前段 09:00-12:00，剩余 120 → 取 120）
    sched.sync_process("default", now=clock.ts())
    proc = db.current_process("default")
    assert proc is not None and proc.activity == "学习/工作"
    meta = __import__("json").loads(proc.meta_json or "{}")
    assert meta["duration_minutes"] == 120
    assert meta["expected_end"] == clock.ts() + 120 * 60

    # 到 12:00 切到「吃午饭」，但刚和用户交互过（冷却中）→ 过程不被切走
    clock.advance(hours=2)
    sched.note_user_interaction("default", now=clock.ts())
    sched.sync_process("default", now=clock.ts())
    proc2 = db.current_process("default")
    assert proc2 is not None and proc2.id == proc.id

    # 冷却结束后再同步 → 切成「吃午饭」，且至少 process_min_duration
    clock.advance(minutes=6)
    sched.sync_process("default", now=clock.ts())
    proc3 = db.current_process("default")
    assert proc3 is not None and proc3.activity == "吃午饭"
    meta3 = __import__("json").loads(proc3.meta_json or "{}")
    # 12:06 切到「吃午饭」（12:00-13:00），剩余 54 分钟：min(max(20,54),180) = 54
    assert meta3["duration_minutes"] == 54
    assert 20 <= meta3["duration_minutes"] <= 180


def test_process_cooldown_falls_back_to_turn_events(tmp_path, clock, db):
    """未接线 note_user_interaction 时，用最近带用户文本的 turn 事件推导上次交互时间。"""
    config = Config({"data_dir": str(tmp_path)})
    config.set("process_min_duration", 20)
    config.set("process_max_duration", 180)
    config.set("last_interaction_threshold_minutes", 5)
    m = _make_all(config, db, clock)
    sched = m["schedule"]
    _ensure(sched)
    sched.sync_process("default", now=clock.ts())
    proc = db.current_process("default")
    assert proc is not None and proc.activity == "学习/工作"

    # 11:59:50 用户刚发过消息（updater.record_turn 写入的 turn 事件）
    clock.advance(minutes=119, seconds=50)
    db.add_event("default", "u1", kind="turn", text="在吗", ts=clock.ts())
    clock.advance(seconds=10)  # 12:00，日程切到「吃午饭」
    sched.sync_process("default", now=clock.ts())
    proc2 = db.current_process("default")
    assert proc2 is not None and proc2.id == proc.id, "距上次交互 10 秒 < 5 分钟，应保持原过程"
    # 冷却结束（+6 分钟）后再同步 → 才切到吃午饭
    clock.advance(minutes=6)
    sched.sync_process("default", now=clock.ts())
    proc3 = db.current_process("default")
    assert proc3 is not None and proc3.activity == "吃午饭"


def test_process_max_duration_reopens(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("process_min_duration", 20)
    config.set("process_max_duration", 30)
    config.set("last_interaction_threshold_minutes", 0)
    m = _make_all(config, db, clock)
    sched = m["schedule"]
    _ensure(sched)
    sched.sync_process("default", now=clock.ts())
    first = db.current_process("default")
    meta = __import__("json").loads(first.meta_json or "{}")
    assert meta["duration_minutes"] == 30
    # 到点后重开一段（同活动），而不是一直维持同一过程
    clock.advance(minutes=31)
    sched.sync_process("default", now=clock.ts())
    second = db.current_process("default")
    assert second is not None and second.id != first.id
    assert second.activity == "学习/工作"


# ====================================================================== P1-5 日程间隔 / 人设 / 事件 / 顺延
def test_schedule_min_interval_and_persona_and_free_planning(tmp_path, clock, db):
    import asyncio

    config = Config({"data_dir": str(tmp_path)})
    config.set("schedule_min_interval_minutes", 30)
    config.set("schedule_max_interval_minutes", 60)
    config.set("schedule_use_persona", True)
    config.set("schedule_free_planning", False)
    config.set("persona_core", "你是小伴，一只爱撒娇的猫娘。")
    provider = FakeProvider(
        response='{"slots":[{"start":"00:00","end":"07:00","activity":"睡觉","place":"家"},'
        '{"start":"09:00","end":"12:00","activity":"写代码","place":"书房"},'
        '{"start":"12:00","end":"24:00","activity":"摸鱼","place":"家"}]}'
    )
    m = _make_all(config, db, clock)
    sched = ScheduleManager(config, db, clock, m["persona"], provider)

    out = asyncio.run(sched.ensure_today("default", UMO, now=clock.ts()))
    slots = sched.today_slots("default", now=clock.ts())
    # 07:00-09:00 空档被补成「发呆/休息」
    assert len(slots) == 4
    assert slots[1].activity == "发呆/休息"
    assert slots[2].activity == "写代码"
    call = provider.calls[0]
    assert call["purpose"] == "schedule"
    prompt = call.get("prompt", "")
    blob = str(call.get("system_prompt", "")) + str(prompt)
    assert "角色设定" in blob or "你是" in blob
    assert "自由安排" not in blob  # free_planning=False 时提示词不同

    # 冷却内不重复生成
    calls_before = len(provider.calls)
    m2 = ScheduleManager(config, db, clock, m["persona"], provider)
    asyncio.run(m2.ensure_today("default", UMO, now=clock.ts()))
    assert len(provider.calls) == calls_before

    # 冷却后（>30 分钟，未到 60 分钟上限）但当前仍在日程段内 → 不触发重排
    clock.advance(minutes=31)
    assert sched.refresh_due("default", now=clock.ts()) is False
    # 过了最大间隔且当前日程断档（当天只保留早上的段，11:11 落在空档里）→ 才需要重排
    clock.advance(minutes=40)
    ds, de = sched.day_bounds(clock.ts())
    db.replace_schedule(
        "default", ds, de,
        [{"start_ts": ds, "end_ts": ds + 9 * 3600, "activity": "睡觉", "place": "家"}],
    )
    assert sched.has_day("default", now=clock.ts()) is True
    assert sched.current("default", now=clock.ts()) is None
    assert sched.refresh_due("default", now=clock.ts()) is True


def test_schedule_free_planning_prompt(tmp_path, clock, db):
    import asyncio

    config = Config({"data_dir": str(tmp_path)})
    config.set("schedule_free_planning", True)
    config.set("schedule_use_persona", False)
    provider = FakeProvider(response="")
    m = _make_all(config, db, clock)
    sched = ScheduleManager(config, db, clock, m["persona"], provider)
    asyncio.run(sched.ensure_today("default", UMO, now=clock.ts()))
    blob = str(provider.calls[0].get("system_prompt", "")) + str(provider.calls[0].get("prompt", ""))
    assert "自由" in blob or "自己安排" in blob or "自行" in blob
    # 失败回退模板（12 段）
    assert len(sched.today_slots("default", now=clock.ts())) == 12


def test_schedule_event_ttl_continue_and_override(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("schedule_event_ttl_minutes", 30)
    config.set("schedule_continue_minutes", 45)
    m = _make_all(config, db, clock)
    sched = m["schedule"]
    _ensure(sched)
    before = db.current_slot("default", clock.ts())
    assert before is not None and before.activity == "学习/工作"

    # 插一件临时事（默认 TTL 30 分钟），顺延原日程
    ev = sched.push_event("default", "去楼下买咖啡", place="楼下咖啡店", now=clock.ts())
    assert ev and ev["activity"] == "去楼下买咖啡"
    cur = sched.current("default", now=clock.ts())
    assert cur is not None and cur.activity == "去楼下买咖啡" and cur.status == "event"
    assert "你去楼下买咖啡" in sched.describe_now("default", now=clock.ts()) or "楼下买咖啡" in sched.describe_now("default", now=clock.ts())
    # 顺延：原日程段 end_ts 增加了 schedule_continue_minutes=45 分钟
    slot_after = db.current_slot("default", clock.ts() + 31 * 60)
    assert slot_after is not None and slot_after.activity == "学习/工作"
    assert slot_after.end_ts == before.end_ts + 45 * 60

    # TTL 到期自动回到原日程
    clock.advance(minutes=31)
    assert sched.temp_event("default", now=clock.ts()) == {}
    cur2 = sched.current("default", now=clock.ts())
    assert cur2 is not None and cur2.activity == "学习/工作"

    # 手动延长当前段
    new_end = sched.continue_current("default", minutes=15, now=clock.ts())
    assert new_end == int(cur2.end_ts) + 15 * 60


# ====================================================================== P1-7 睡眠 / 深睡 / 天气
def test_sleep_info_deep_sleep_and_debt(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("night_start_hour", 23)
    config.set("night_end_hour", 7)
    config.set("sleep_need_hours", 8.0)
    config.set("night_deep_sleep_ratio", 0.5)
    config.set("show_sleep_window", True)
    m = _make_all(config, db, clock)
    info = m["body"].sleep_info("default", now=clock.ts())
    # 昨夜 23:00-07:00 = 8 小时；深睡 50% = 4 小时；无债
    assert info["last_sleep_hours"] == 8.0
    assert info["deep_sleep_hours"] == 4.0
    assert info["effective_hours"] == 8.0
    assert info["sleep_debt_hours"] == 0.0
    summary = m["body"].sleep_summary("default", now=clock.ts())
    assert "昨夜睡了 8.0 小时" in summary
    assert "深睡约 4.0 小时" in summary

    # 睡眠债：需求 10h 但最多只睡 8h（max_sleep_hours=8），差 2h → 债 2.0；再结算不重复累加
    config.set("sleep_need_hours", 10.0)
    config.set("max_sleep_hours", 8.0)
    # 模拟新一夜的结算（清掉已结算标记，让新需求重新入账）
    db.set_meta("sleep_checked:default", 0)
    info2 = m["body"].sleep_info("default", now=clock.ts())
    assert info2["sleep_debt_hours"] == 2.0
    assert m["body"].sleep_info("default", now=clock.ts())["sleep_debt_hours"] == 2.0
    assert m["body"].sleep_penalty("default", now=clock.ts()) == 6.0
    assert "这两天睡得不太够" in m["body"].describe("default", m["state"].get_or_create("default", UID), clock.ts(), include_sleep=False)

    # show_sleep_window=False 时不输出睡眠说明
    config.set("show_sleep_window", False)
    assert m["body"].sleep_summary("default", now=clock.ts()) == ""
    res = m["builder"].build(_ctx("你今天睡得怎么样", now=clock.ts()))
    assert "昨夜睡了" not in res.text


def test_weather_affects_body_and_consumption(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("weather_affects_body", True)
    config.set("weather_enabled", True)
    m = _make_all(config, db, clock)
    # 未缓存天气时中性：不改变 consume 默认值（旧测试断言 49.96/49.9 依赖此）
    rel = m["state"].get_or_create("default", UID)
    rel.energy = 50.0
    rel.social_energy = 50.0
    m["body"].consume(rel, now=clock.ts())
    assert abs(rel.energy - 49.96) < 1e-6
    assert abs(rel.social_energy - 49.9) < 1e-6
    assert m["body"]._energy_adjust("default", clock.ts())[0] == 0.0

    # 缓存下雨/低温天气 → 有体感提示、消耗系数改变、精力有折扣
    db.set_meta(
        "weather:default",
        {"text": "小雨，8°C，有点冷", "ts": clock.ts()},
    )
    eff = m["weather"].effect("default", now=clock.ts())
    assert eff["kind"] == "cold" or eff["kind"] == "rain"
    assert eff["energy_factor"] != 1.0
    assert eff["line"]
    assert "带伞" in m["weather"].body_line("default", now=clock.ts()) or "加" in m["weather"].body_line("default", now=clock.ts())
    rel2 = m["state"].get_or_create("default", "20002")
    rel2.energy = 50.0
    rel2.social_energy = 50.0
    m["body"].consume(rel2, now=clock.ts())
    assert abs(rel2.energy - (50.0 - 0.04 * eff["energy_factor"])) < 1e-6
    desc = m["body"].describe("default", rel, clock.ts(), include_sleep=False)
    assert "天气：小雨，8°C" in desc
    penalty, lines = m["body"]._energy_adjust("default", clock.ts())
    assert penalty > 0
    assert "雨" in "".join(lines)
    # 注入也体现（无 sleep 阻塞）
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "天气：小雨" in res.text

    # weather_affects_body=False：只显示天气，不影响消耗/精力/体感提示
    config.set("weather_affects_body", False)
    eff2 = m["weather"].effect("default", now=clock.ts())
    assert eff2["energy_factor"] == 1.0 and eff2["energy_penalty"] == 0.0
    assert eff2["line"] == ""
    assert m["body"]._energy_adjust("default", clock.ts())[0] == 0.0
    rel3 = m["state"].get_or_create("default", "30003")
    rel3.energy = 50.0
    rel3.social_energy = 50.0
    m["body"].consume(rel3, now=clock.ts())
    assert abs(rel3.energy - 49.96) < 1e-6


def test_sleep_penalty_hidden_from_injection_when_window_off(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("sleep_need_hours", 10.0)
    config.set("max_sleep_hours", 8.0)
    config.set("show_sleep_window", False)
    m = _make_all(config, db, clock)
    # 睡眠债带来的“睡得不太够”属于身体描述，不受 show_sleep_window 控制
    body = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "这两天睡得不太够" in _block(body, "body")
    assert "昨夜睡了" not in body.text
    # 但问“今天做了什么”也不带“昨夜睡了”
    asked = m["builder"].build(_ctx("你今天都做了什么", now=clock.ts()))
    assert "昨夜睡了" not in asked.text


# ====================================================================== P2-1 穿搭
def test_outfit_in_state_block(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("outfit_enabled", True)
    config.set("outfit_preset", "")
    config.set("outfit_scene_variation", True)
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "【当前状态】" in res.text
    state_blk = _block(res, "state")
    assert "你今天的穿搭：" in state_blk
    assert "【你今天的穿搭】" not in res.text  # 不是独立块

    # 显式 preset 覆盖
    config.set("outfit_preset", "白色卫衣配牛仔裤")
    config.set("outfit_scene_variation", False)
    res2 = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "你今天的穿搭：白色卫衣配牛仔裤。" in _block(res2, "state")

    # 关闭穿搭 → 不出现
    config.set("outfit_enabled", False)
    res3 = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "你今天的穿搭" not in res3.text


def test_outfit_from_persona_clothing(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("outfit_enabled", True)
    config.set("persona_core", "你是小伴，平时爱穿米色针织开衫和格子裙，喜欢撒娇。")
    config.set("outfit_preset", "")
    config.set("outfit_scene_variation", False)
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    outfit = m["outfit"]
    assert "米色针织开衫和格子裙" in outfit.persona_clothing()
    res = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "米色针织开衫和格子裙" in _block(res, "state")


# ====================================================================== 关系块接线（lead 提醒）
def test_relationship_block_stage_guidance_and_auto_identify(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("auto_identify_user", True)
    config.set("stage_guidance_enabled", True)
    m = _make_all(config, db, clock)
    rel = m["state"].get_or_create("default", UID)
    rel.affinity = 80.0  # 恋人/亲近阶段
    m["state"].save(rel)
    ctx = _ctx("你好", now=clock.ts(), user_name="小美")
    res = m["builder"].build(ctx)
    rel_blk = _block(res, "relationship")
    assert "对方是 小美（QQ 10001）" in rel_blk
    assert "【你与对方】" in res.text
    assert m["persona"].stage_guidance_for(80.0) in rel_blk

    # 关闭阶段引导后只剩身份提示
    config.set("stage_guidance_enabled", False)
    res2 = m["builder"].build(ctx)
    rel_blk2 = _block(res2, "relationship")
    assert "对方是 小美" in rel_blk2
    assert "若眼下有自然共同话题" not in rel_blk2

    # 无昵称/无特殊关系/无引导时不产生空关系块
    config.set("auto_identify_user", False)
    config.set("stage_guidance_enabled", False)
    res3 = m["builder"].build(_ctx("你好", now=clock.ts()))
    assert "relationship" not in [b["name"] for b in res3.blocks]


# ====================================================================== 输入状态节流（P1-7 配套 / 旧行为兼容）
def test_input_state_throttle_and_typing(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("input_state_interval_seconds", 5)
    config.set("input_state_min_interval_seconds", 0.3)
    inp = InputStateManager(config, db, clock)
    t0 = clock.ts()
    assert inp.observe(UMO, "在吗", t0)["frames"]
    # 0.1 秒内的重复观察被节流（帧数不增）
    st = inp.observe(UMO, "在吗", t0 + 0.1)
    assert len(st["frames"]) == 1
    # 新的有效观察清缓存；描述在 interval 内复用缓存
    clock.advance(seconds=70)
    t1 = clock.ts()
    inp.observe(UMO, "我想和你说个事", t1)
    d1 = inp.describe(UMO, t1)
    assert "停顿了一下" in d1
    # 正在输入状态：清缓存后立即重算能看到“对方正在输入”；随后 interval 内复用缓存
    inp.record_typing(UMO, t1 + 1)
    d_typing = inp.describe(UMO, t1 + 1)
    assert "对方正在输入" in d_typing
    assert inp.describe(UMO, t1 + 2) == d_typing
    # interval 后再描述，仍能看到“对方正在输入”（typing 未过期）
    clock.advance(seconds=10)
    d2 = inp.describe(UMO, clock.ts())
    assert "对方正在输入" in d2


# ====================================================================== 兼容：on_ask 模式下的旧断言
def test_old_prompt_expectation_on_ask_note(tmp_path, clock, db):
    """显式 on_ask 时：普通闲聊不带当前活动，但身体状态块照常。

    （默认已改为 always；需要「问才报备」的用户可设 inject_activity_mode=on_ask。）
    """
    config = Config({"data_dir": str(tmp_path)})
    config.set("inject_activity_mode", "on_ask")
    m = _make_all(config, db, clock)
    _ensure(m["schedule"])
    plain = m["builder"].build(_ctx("你好呀", now=clock.ts()))
    names = [b["name"] for b in plain.blocks]
    assert "state" in names and "body" in names  # 块仍在（身体状态照常），只是不带活动
    assert "你正在" not in plain.text
