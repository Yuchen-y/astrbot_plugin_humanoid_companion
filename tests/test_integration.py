"""集成测试：注入构造、插件钩子、命令组、lili_state 迁移。"""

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
from astrbot_plugin_humanoid_companion.inject.builder import PREAMBLE, InjectBuilder, InjectContext
from astrbot_plugin_humanoid_companion.main import HumanoidCompanionPlugin
from astrbot_plugin_humanoid_companion.migrations.lili_import import (
    MIGRATION_NO_SOURCE,
    LiliImporter,
)
from astrbot_plugin_humanoid_companion.roleplay.body import BodyManager
from astrbot_plugin_humanoid_companion.roleplay.group_style import GroupStyleManager
from astrbot_plugin_humanoid_companion.roleplay.input_state import InputStateManager
from astrbot_plugin_humanoid_companion.roleplay.master import MasterManager
from astrbot_plugin_humanoid_companion.roleplay.mood import MoodManager
from astrbot_plugin_humanoid_companion.roleplay.persona import Persona
from astrbot_plugin_humanoid_companion.roleplay.psyche import PsycheManager
from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager
from astrbot_plugin_humanoid_companion.roleplay.state import StateManager

UID = "10001"
UMO = f"aiocqhttp:FriendMessage:{UID}"
GUMO = "aiocqhttp:GroupMessage:999999"


class FakeEvent:
    """最小 AstrMessageEvent 形状，供插件钩子与命令直接调用。"""

    def __init__(
        self,
        text: str = "",
        umo: str = UMO,
        uid: str = UID,
        group_id: str = "",
        admin: bool = False,
    ) -> None:
        self.message_str = text
        self.unified_msg_origin = umo
        self._uid = uid
        self._group_id = group_id
        self._admin = admin
        self._extras: dict = {}
        self.stopped = False
        self.message_obj = types.SimpleNamespace(
            sender=types.SimpleNamespace(user_id=uid),
            message=[],
            group_id=group_id,
        )

    def get_sender_id(self) -> str:
        return self._uid

    def get_group_id(self) -> str:
        return self._group_id

    def get_message_str(self) -> str:
        return self.message_str

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def set_extra(self, key, value) -> None:
        self._extras[key] = value

    def is_admin(self) -> bool:
        return self._admin

    def plain_result(self, text: str):
        return text

    def stop_event(self) -> None:
        self.stopped = True


class FakeReq:
    def __init__(self) -> None:
        self.system_prompt = "基础系统提示"
        self.extra_user_content_parts: list = []
        self.prompt = "用户消息"
        self.contexts: list = []


class FakeResp:
    def __init__(self, text: str) -> None:
        self.completion_text = text
        self.result_chain = None


def _make_builder(config: Config, db: Database, clock: FakeClock):
    persona = Persona(config)
    state = StateManager(config, db, clock)
    mood = MoodManager(config, db, clock, None)
    body = BodyManager(config, db, clock)
    schedule = ScheduleManager(config, db, clock, persona, None)
    psyche = PsycheManager(config, db, clock, persona, None)
    master = MasterManager(config, db, clock, persona)
    gs = GroupStyleManager(config, db, clock)
    inp = InputStateManager(config, db, clock)
    builder = InjectBuilder(
        config, db, clock, persona, state, mood, body, schedule, psyche, master, gs, inp
    )
    return builder, persona


# ---------------------------------------------------------------------- 注入
def test_builder_build_and_apply(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("persona_core", "你是小伴，一只爱撒娇的猫娘。")
    builder, _ = _make_builder(config, db, clock)
    ctx = InjectContext(umo=UMO, role_id="default", user_id=UID, user_text="你好呀", now=clock.ts())
    res = builder.build(ctx)
    names = [b["name"] for b in res.blocks]
    assert res.text.startswith(PREAMBLE)
    assert res.tokens > 0
    assert "state" in names
    assert "body" in names
    assert res.stable and "猫娘" in res.stable

    req = FakeReq()
    res2 = builder.apply(req, ctx)
    # 稳定块追加到 system_prompt
    assert req.system_prompt.startswith("基础系统提示")
    assert "猫娘" in req.system_prompt
    # 动态块作为临时 TextPart 追加，不写历史
    assert len(req.extra_user_content_parts) == 1
    part = req.extra_user_content_parts[0]
    assert part.text == res2.text
    assert getattr(part, "_no_save", False) is True
    # 记录注入元信息供 /companion why 使用
    meta = db.get_meta(f"last_injection:{UMO}")
    assert meta and meta["tokens"] == res2.tokens
    assert {b["name"] for b in meta["blocks"]} == set(names)


def test_builder_respects_disabled_and_budget(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    builder, _ = _make_builder(config, db, clock)
    ctx = InjectContext(umo=UMO, role_id="default", user_id=UID, user_text="hi", now=clock.ts())

    config.set("inject_enabled", False)
    res = builder.build(ctx)
    assert res.text == ""
    assert res.blocks == []

    config.set("inject_enabled", True)
    config.set("inject_token_budget", 100)
    res = builder.build(ctx)
    assert res.dropped, "超过总预算时应丢弃低优先级块"
    assert res.blocks, "至少保留最高优先级的状态块"
    assert "state" in [b["name"] for b in res.blocks]


def test_builder_debug_meta_records_dropped(tmp_path, clock, db):
    config = Config({"data_dir": str(tmp_path)})
    config.set("inject_token_budget", 100)
    builder, _ = _make_builder(config, db, clock)
    ctx = InjectContext(umo=UMO, role_id="default", user_id=UID, user_text="hi", now=clock.ts())
    builder.apply(FakeReq(), ctx)
    meta = db.get_meta(f"last_injection:{UMO}")
    assert meta and meta["dropped"]


# ---------------------------------------------------------------------- 插件钩子
def test_plugin_hooks_end_to_end(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        assert plugin._ready and plugin._error == ""
        event = FakeEvent(text="谢谢你，好可爱")
        await plugin.observe_message(event)
        assert event.get_extra("_hc_observed") is True

        req = FakeReq()
        await plugin.on_llm_request(event, req)
        assert req.extra_user_content_parts, "应注入动态状态块"
        assert "【当前状态】" in req.extra_user_content_parts[0].text or "【" in req.extra_user_content_parts[0].text
        meta = plugin.db.get_meta(f"last_injection:{UMO}")
        assert meta and meta["tokens"] > 0

        await plugin.on_llm_response(event, FakeResp("不客气呀，最喜欢你了～"))
        await asyncio.sleep(0)

        rel = plugin.db.get_relation("default", UID)
        assert rel is not None
        # 初始好感 65 + 正向规则（谢谢你/好可爱 → 0.8；感谢 → 0.3）
        assert rel.affinity == pytest.approx(36.1, abs=0.3)
        # 初始信任 30 + 正向规则（personal +0.25、感谢 +0.2 等合计 0.4）
        assert rel.trust == pytest.approx(30.4, abs=0.3)
        events = plugin.db.recent_events("default", UID, limit=5)
        assert any(r["kind"] == "turn" for r in events)
        assert plugin.db.get_meta(f"mood_pending:default:{UID}") == 1
        # 重复的 on_llm_response 不重复结算
        await plugin.on_llm_response(event, FakeResp("不客气呀，最喜欢你了～"))
        rel2 = plugin.db.get_relation("default", UID)
        assert rel2.affinity == pytest.approx(rel.affinity, abs=1e-6)

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_group_observation(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        event = FakeEvent(text="哈哈哈哈笑死，确实离谱", umo=GUMO, uid="123456", group_id="999999")
        await plugin.observe_message(event)
        assert event.get_extra("_hc_observed") is True
        # 群聊表达被记录（语气词：笑死/确实/离谱）
        terms = [t.term for t in plugin.db.list_terms("style_prefs", "default", scope="group")]
        assert any(w in terms for w in ("笑死", "确实", "离谱"))
        # 群聊注入包含群聊氛围块
        req = FakeReq()
        event2 = FakeEvent(text="谢谢你，好可爱", umo=GUMO, uid="123456", group_id="999999")
        await plugin.on_llm_request(event2, req)
        meta = plugin.db.get_meta(f"last_injection:{GUMO}")
        names = [b["name"] for b in meta["blocks"]]
        assert "group" in names
        await plugin.on_llm_response(event2, FakeResp("不客气呀"))
        await asyncio.sleep(0)
        rel = plugin.db.get_relation("default", "123456")
        assert rel is not None
        # 群聊按规则减半：2 个正向词 → +0.8，群聊减半 → +0.4
        assert 35.0 < rel.affinity < 36.0

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_command_generator(tmp_path):
    """main.py 的指令叶子（companion_*）是异步生成器：yield plain_result 文本。"""
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        event = FakeEvent(text="/companion help")
        out = [x async for x in plugin.companion_help(event)]
        assert out and "【伴侣插件命令】" in out[0]

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_disabled_skips_hooks(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config={"enabled": False}, data_dir=tmp_path)

    async def scenario():
        event = FakeEvent(text="你好")
        await plugin.observe_message(event)
        assert event.get_extra("_hc_observed") is None
        req = FakeReq()
        await plugin.on_llm_request(event, req)
        assert req.extra_user_content_parts == []
        assert req.system_prompt == "基础系统提示"

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


# ---------------------------------------------------------------------- 命令组
def test_commands_basic(tmp_path):
    plugin = HumanoidCompanionPlugin(
        context=None, config={"data_dir": str(tmp_path)}, data_dir=tmp_path
    )
    event = FakeEvent(text="", admin=True)

    async def call(args: str) -> str:
        return await plugin.commands.handle(event, args)

    async def scenario():
        assert "【伴侣插件命令】" in await call("")
        out = await call("help")
        assert "import-lili" in out

        status = await call("status")
        assert "【伴侣状态】" in status
        assert "角色：" in status
        assert "NSFW 模块：" in status

        why = await call("why")
        assert "【诊断】" in why
        assert "上次注入" in why
        assert "M3 功能" in why

        st = await call("state")
        assert "【关系数值】" in st
        assert "好感（affinity）" in st

        out = await call("state set affinity 80")
        assert "已设置" in out
        rel = plugin.db.get_relation("default", UID)
        assert rel is not None and rel.affinity == 80.0

        out = await call("state set mood -30")
        rel = plugin.db.get_relation("default", UID)
        assert rel.mood == -30.0

        assert "不支持" in await call("state set nope 1")
        assert "设置失败" in await call("state set mood abc")

        # 角色管理命令（创建 → 绑定 → 解绑 → 删除）
        out = await call("role list")
        assert "【角色与绑定】" in out and "default" in out
        out = await call("role create 小猫 小猫角色")
        assert "已创建角色 小猫" in out
        assert "创建失败" in await call("role create 小猫")
        out = await call("role bind 10001 小猫")
        assert "已绑定" in out
        assert plugin.config.role_for("10001") == "小猫"
        out = await call("role bind 10001 不存在")
        assert "绑定失败" in out
        out = await call("role list")
        assert "10001" in out and "小猫" in out
        out = await call("role unbind 10001")
        assert "已解绑" in out
        assert plugin.config.role_for("10001") == "default"
        out = await call("role delete 小猫")
        assert "已删除角色 小猫" in out
        assert "没有权限" in await plugin.commands.handle(FakeEvent(text="", admin=False), "role list")

        out = await call("persona show")
        assert "【角色卡】" in out
        out = await call("persona edit persona_core 你是一只爱睡觉的猫。")
        assert "已更新角色卡字段 persona_core" in out
        assert plugin.persona.get_field("persona_core") == "你是一只爱睡觉的猫。"
        out = await call("persona edit reply_rules 回答简短一点")
        assert "已更新 reply_rules" in out
        assert plugin.config.get_text("reply_rules") == "回答简短一点"
        assert "未知字段" in await call("persona edit nope x")
        assert "已重新加载" in await call("persona reload")

        out = await call("self-check")
        assert "【自检】" in out
        assert "配置校验：" in out
        assert "数据库完整性：" in out
        assert "插件就绪：是" in out

        out = await call("export")
        assert "已导出配置与统计：" in out
        out = await call("backup")
        assert "已备份数据库：" in out
        out = await call("config export")
        assert "已导出配置：" in out
        out = await call("config preset low")
        assert "已应用预设 low" in out
        assert plugin.config.get_bool("jargon_enabled") is False
        out = await call("config preset default")
        assert "已应用预设 default" in out
        assert plugin.config.get_bool("jargon_enabled") is True
        out = await call("config import {\"bot_name\": \"小伴\"}")
        assert "已导入 1 项配置" in out
        assert plugin.config.get_str("bot_name") == "小伴"
        out = await call("config reset")
        assert "已重置全部配置" in out
        assert "未知子命令" in await call("nonsense")

        sched = await call("schedule")
        assert "【今日日程】" in sched

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_commands_admin_gate(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config={"admin_ids": ["111"]}, data_dir=tmp_path)
    event = FakeEvent(text="", uid="222", umo="aiocqhttp:GroupMessage:999999", group_id="999999")

    async def scenario():
        # 群聊非管理员：修改类命令被拒
        assert "没有权限" in await plugin.commands.handle(event, "persona edit persona_core x")
        assert "没有权限" in await plugin.commands.handle(event, "import-lili")
        assert "没有权限" in await plugin.commands.handle(event, "export")
        assert "没有权限" in await plugin.commands.handle(event, "config export")
        assert "没有权限" in await plugin.commands.handle(event, "state set affinity 50")
        # 查看类命令不受限
        assert "【伴侣状态】" in await plugin.commands.handle(event, "status")

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


# ---------------------------------------------------------------------- 迁移
LILI_CONFIG = {
    "bot_name": "小伴",
    "persona_core": "你是小伴，一只黏人的猫娘，喜欢撒娇。",
    "persona_oral_habits": "句尾爱带“喵”。",
    "reply_rules": "回复简短、口语化。",
    "allow_erotic_content": False,
    "enable_lewdness": True,
    "enable_affection": True,
    "initial_affection": 60,
    "initial_lewdness": 10,
    "initial_depravity": 0,
    "lewd_strong_keywords": "强奸,迷奸",
    "lewd_weak_keywords": "亲亲,抱抱,贴贴",
    "lewd_weak_keyword_min": 2,
    "lewd_weak_min_chars": 8,
    "lewd_long_reply_chars": 80,
    "friend_list": "10001",
    "neighbor_classmate_list": "111,222",
    "enemy_list": "",
    "nemesis_list": "",
    "unrestricted_list": "10001",
    "stutter_probability": 0.3,
    "unknown_extra": "x",
}

LILI_PRIVATE_STATE = {
    "affection": 77,
    "lewdness": 33,
    "depravity": 5,
    "emotion": 70,
    "conversation_log": [
        {"role": "user", "content": "早安", "time": 1798100000, "user_id": UID},
        {"role": "assistant", "content": "早呀", "lili_thought": "早安呀～", "time": 1798100010, "user_id": UID},
    ],
}

LILI_GROUP_STATE = {
    "affection": 80,
    "lewdness": 10,
    "depravity": 0,
    "emotion": 60,
    "per_user": {
        "123456": {"affection": 70, "lewdness": 20, "depravity": 0},
        "234567": {"affection": 40, "lewdness": 5, "depravity": 0},
    },
    "conversation_log": [],
}


def _write_lili_data(root):
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "astrbot_plugin_lili_state_config.json").write_text(
        json.dumps(LILI_CONFIG, ensure_ascii=False), encoding="utf-8-sig"
    )
    sd = root / "plugin_data" / "lili_state"
    sd.mkdir(parents=True)
    (sd / f"default_FriendMessage_{UID}.json").write_text(
        json.dumps(LILI_PRIVATE_STATE, ensure_ascii=False), encoding="utf-8"
    )
    (sd / "aiocqhttp_GroupMessage_999999.json").write_text(
        json.dumps(LILI_GROUP_STATE, ensure_ascii=False), encoding="utf-8"
    )


def test_lili_import_dry_run_and_real(tmp_path):
    root = tmp_path / "data_root"
    _write_lili_data(root)
    config = Config({"data_dir": str(tmp_path)})
    db = Database(tmp_path / "companion.db")
    clock = FakeClock()
    imp = LiliImporter(config, db, clock, data_root=root)

    assert imp.available() is True
    assert imp.config_path().exists()
    assert len(imp.state_files()) == 2

    # 路径解析
    assert imp.parse_umo(f"default_FriendMessage_{UID}.json") == f"default:FriendMessage:{UID}"
    assert imp.is_group_umo("aiocqhttp:GroupMessage:999999") is True
    assert imp.session_of(f"default:FriendMessage:{UID}") == UID

    # 预演：不写库、不改配置
    dry = asyncio.run(imp.run(dry_run=True))
    assert dry["ok"] is True and dry["dry_run"] is True
    assert dry["files"] == 2 and dry["relations"] == 3 and dry["events"] == 0
    assert dry["config_applied"], "预演应列出可迁移配置项"
    assert config.get_str("bot_name") == ""
    assert db.get_relation("default", UID) is None
    assert db.stats()["relations"] == 0

    # 正式迁移
    res = asyncio.run(imp.run())
    assert res["ok"] is True
    assert res["files"] == 2 and res["relations"] == 3
    # 私聊 1 条用户 + 1 条助手；群聊无 conversation_log → 2 条
    assert res["events"] == 2
    assert res["backup"], "开启 migration_backup 时应生成迁移前备份"
    from pathlib import Path

    assert Path(res["backup"]).exists()
    st = imp.summary_text(res)
    assert "迁移完成" in st and "关系" in st

    # 配置迁移
    assert config.get_str("bot_name") == "小伴"
    assert "猫娘" in config.get_str("persona_core")
    assert config.get_str("persona_oral_habits") == "句尾爱带“喵”。"
    assert config.get_str("reply_rules") == "回复简短、口语化。"
    # 布尔项：lili_state 的显式 False 必须生效（NSFW 模块关闭）
    assert config.get_bool("allow_erotic_content") is False
    assert config.get_bool("enable_lewdness") is True
    assert plugin_nsfw_enabled(config) is False
    # 数值 / 文本 / 列表
    assert config.get_float("initial_affection") == 60.0
    assert config.get_float("initial_lewdness") == 10.0
    assert config.get_int("lewd_weak_keyword_min") == 2
    assert config.get_float("stutter_probability") == 0.3
    assert config.get_list("friend_list") == [UID]
    assert config.get_list("neighbor_classmate_list") == ["111", "222"]
    assert config.get_list("enemy_list") == []
    assert config.get_list("unrestricted_list") == [UID]

    # 关系迁移
    rel = db.get_relation("default", UID)
    assert rel is not None
    assert rel.affinity == 77.0 and rel.lewdness == 33.0 and rel.depravity == 5.0
    # 私聊 emotion 70 → mood (70-60)*2.5 = 25
    assert rel.mood == pytest.approx(25.0)
    g1 = db.get_relation("default", "123456")
    g2 = db.get_relation("default", "234567")
    assert g1 and g1.affinity == 70.0 and g1.lewdness == 20.0
    assert g2 and g2.affinity == 40.0 and g2.lewdness == 5.0
    # 群聊情绪不写入用户关系（群级情绪）
    assert g1.mood == 0.0

    # 事件迁移（lili_user / lili_bot）
    evs = db.recent_events("default", UID, limit=10, kinds=["lili_user", "lili_bot"])
    kinds = sorted(r["kind"] for r in evs)
    assert kinds == ["lili_bot", "lili_user"]
    by_kind = {r["kind"]: r["text"] for r in evs}
    assert by_kind["lili_user"] == "早安"
    assert by_kind["lili_bot"] == "早安呀～"

    # 迁移元信息
    meta = db.get_meta("lili_migration")
    assert meta and meta["files"] == 2 and meta["relations"] == 3 and meta["events"] == 2

    # 再次迁移：关系不覆盖、事件不重复（幂等）
    again = asyncio.run(imp.run())
    assert again["ok"] is True
    assert again["events"] == 0, "重跑迁移不应重复写入事件"
    assert again["config_applied"] == [], "已迁移的配置项不应再次覆盖"
    rel_again = db.get_relation("default", UID)
    assert rel_again.affinity == 77.0 and rel_again.lewdness == 33.0
    evs2 = db.recent_events("default", UID, limit=10, kinds=["lili_user", "lili_bot"])
    assert len(evs2) == 2
    db.close()


def plugin_nsfw_enabled(config: Config) -> bool:
    """与 Persona.lewd_enabled() 等价：NSFW 模块总开关。"""
    return Persona(config).lewd_enabled()


def test_lili_import_unavailable(tmp_path):
    config = Config({"data_dir": str(tmp_path)})
    db = Database(tmp_path / "companion.db")
    clock = FakeClock()
    imp = LiliImporter(config, db, clock, data_root=tmp_path / "empty")
    assert imp.available() is False
    res = asyncio.run(imp.run())
    assert res["ok"] is False
    assert res["reason"] == MIGRATION_NO_SOURCE
    assert "未找到 lili_state 数据" in imp.summary_text(res)
    db.close()


def test_migrated_config_allows_disable_nsfw_via_plugin(tmp_path):
    """迁移关闭 NSFW 后，插件运行时的 Persona 开关与配置语义一致。"""
    root = tmp_path / "data_root"
    _write_lili_data(root)
    config = Config({"data_dir": str(tmp_path)})
    db = Database(tmp_path / "companion.db")
    clock = FakeClock()
    imp = LiliImporter(config, db, clock, data_root=root)
    asyncio.run(imp.run())
    assert Persona(config).lewd_enabled() is False
    # 用户显式改回打开 → NSFW 恢复；enable_lewdness 保持迁移值 True
    config.set("allow_erotic_content", True)
    assert config.get_bool("enable_lewdness") is True
    assert Persona(config).lewd_enabled() is True
    db.close()


# ---------------------------------------------------------------------- 记忆集成
def test_plugin_memory_capture_and_inject(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        assert plugin._ready and plugin.memory is not None
        # 私聊：观察消息即写入记忆事件
        event = FakeEvent(text="我最喜欢吃草莓蛋糕，你要记住哦")
        await plugin.observe_message(event)
        rows = plugin.memory.store.recent_events("default", UMO, limit=10)
        assert any(r["kind"] == "user_message" for r in rows)

        # 工具 remember 写入一条 user 记忆
        r = plugin.memory.tools.remember(UMO, UID, "阿明最喜欢草莓蛋糕", about="user")
        assert "记" in r
        mems = plugin.memory.recent("default", limit=5)
        assert any("草莓蛋糕" in m["content"] for m in mems)

        # 下一轮：注入应带出相关记忆
        event2 = FakeEvent(text="你还记得我喜欢吃什么吗？")
        req = FakeReq()
        await plugin.on_llm_request(event2, req)
        joined = "\n".join(getattr(p, "text", "") for p in req.extra_user_content_parts)
        assert "草莓蛋糕" in joined
        meta = event2.get_extra("_hc_memory_meta")
        assert meta and meta["tokens"] > 0

        # 响应：写入 bot 事件并结算
        await plugin.on_llm_response(event2, FakeResp("当然记得，你喜欢草莓蛋糕呀～"))
        await asyncio.sleep(0)
        assert event2.get_extra("_hc_mem_bot_captured") is True
        rows = plugin.memory.store.recent_events("default", UMO, limit=20)
        assert any(r["kind"] == "bot_message" for r in rows)

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_memory_disclosure_in_group(tmp_path):
    from astrbot_plugin_humanoid_companion.memory.store import Memory

    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        t = plugin.clock.ts()
        mem = Memory(
            role_id="default",
            user_id="",
            subject_user_id=UID,
            kind="event",
            content="阿明最近胃炎犯了，在吃胃药",
            audience="private",
            sensitivity="private",
            cross_scene_safe=False,
            origin_umo=UMO,
            origin_channel="private",
            origin_peer_id=UID,
            origin_platform="aiocqhttp",
            importance=0.8,
            confidence=0.9,
            created_at=t,
            occurred_at=t,
        )
        mid = plugin.memory.store.insert_memory(mem)
        assert mid > 0
        plugin.memory.store.add_session(
            mid, "default", UMO, channel="private", peer_id=UID, via="said", ts=t
        )

        # 群聊普通轮：private 记忆不出现
        g = FakeEvent(text="大家今天过得怎么样", umo=GUMO, uid=UID, group_id="999999")
        req = FakeReq()
        await plugin.on_llm_request(g, req)
        joined = "\n".join(getattr(p, "text", "") for p in req.extra_user_content_parts)
        assert "胃炎" not in joined

        # 同主体主动 @ 要求转述 → 当次可见，并走披露包装
        g2 = FakeEvent(
            text="我私聊跟你说过的胃炎那件事，跟大家说说吧",
            umo=GUMO,
            uid=UID,
            group_id="999999",
        )
        g2.is_at_or_wake_command = True
        req2 = FakeReq()
        await plugin.on_llm_request(g2, req2)
        joined2 = "\n".join(getattr(p, "text", "") for p in req2.extra_user_content_parts)
        assert "胃炎" in joined2
        meta = g2.get_extra("_hc_memory_meta")
        assert meta and meta["disclosure"] is True

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_plugin_memory_commands_and_tools(tmp_path):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        ev = FakeEvent(text="/companion memory stats", admin=True)
        out = [x async for x in plugin.companion_memory(ev, "stats")]
        assert "【记忆统计】" in out[0]

        # 工具：写入 + 搜索
        ev_remember = FakeEvent(text="阿明养了一只叫年糕的猫")
        r = await plugin.tool_memory_remember(ev_remember, "阿明养了一只叫年糕的猫", about="user")
        assert "记" in r
        ev_search = FakeEvent(text="猫叫什么")
        found = await plugin.tool_memory_search(ev_search, "年糕")
        assert "年糕" in found

        # 列表
        ev2 = FakeEvent(text="/companion memory list", admin=True)
        out2 = [x async for x in plugin.companion_memory(ev2, "list")]
        assert "【最近记忆】" in out2[0]

        # 群聊非管理员不能 list（不显示正文）
        ev3 = FakeEvent(text="/companion memory list", umo=GUMO, uid="22222", group_id="999999", admin=False)
        out3 = [x async for x in plugin.companion_memory(ev3, "list")]
        assert "权限" in out3[0]

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_commands_admin_fallback_without_admin_ids(tmp_path):
    """admin_ids 留空时回退 AstrBot 的 event.is_admin()，不再默认放行私聊/群管。"""
    plugin = HumanoidCompanionPlugin(context=None, config={"data_dir": str(tmp_path)}, data_dir=tmp_path)

    async def scenario():
        guest = FakeEvent(text="", admin=False)
        admin = FakeEvent(text="", admin=True)
        assert "没有权限" in await plugin.commands.handle(guest, "state set affinity 40")
        out = await plugin.commands.handle(admin, "state set affinity 40")
        assert "已设置" in out
        rel = plugin.db.get_relation("default", UID)
        assert rel is not None and rel.affinity == 40.0

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_memory_empty_recall_notice(tmp_path):
    """无相关记忆时注入诚实提示；两个开关都关掉后不再提示。"""
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)

    async def scenario():
        event = FakeEvent(text="你还记得我以前说过什么吗")
        await plugin.observe_message(event)
        req = FakeReq()
        await plugin.on_llm_request(event, req)
        joined = "\n".join(getattr(p, "text", "") for p in req.extra_user_content_parts)
        assert "记不清了" in joined

        plugin.config.set("inject_empty_recall_notice", False)
        plugin.config.set("no_recall_hint_enabled", False)
        event2 = FakeEvent(text="你还记得我以前说过什么吗")
        await plugin.observe_message(event2)
        req2 = FakeReq()
        await plugin.on_llm_request(event2, req2)
        joined2 = "\n".join(getattr(p, "text", "") for p in req2.extra_user_content_parts)
        assert "记不清了" not in joined2

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(plugin.terminate())


def test_companion_command_signature_accepts_greedy_args():
    """args 不能有默认值：AstrBot 只有参数无默认值时才按 GreedyStr 收集剩余文本。"""
    import inspect

    sig = inspect.signature(HumanoidCompanionPlugin.companion_memory)
    assert sig.parameters["args"].default is inspect.Parameter.empty
    leaves = [
        name for name in dir(HumanoidCompanionPlugin)
        if name.startswith("companion_") and name != "companion_commands"
    ]
    assert len(leaves) >= 19
    for name in leaves:
        leaf_sig = inspect.signature(getattr(HumanoidCompanionPlugin, name))
        if "args" in leaf_sig.parameters:
            assert leaf_sig.parameters["args"].default is inspect.Parameter.empty
