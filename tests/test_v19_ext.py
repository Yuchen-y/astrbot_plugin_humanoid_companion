"""1.0.0-beta.19 新增行为测试：
- 读空气：模型「不接话」时输出的括号内心戏 / [SILENT] 被拦截，不发送、不记账；
- 群聊注入带「是否接话」提示；
- 记忆摘要提示用昵称指代聊天对象，不再把 QQ 号写进摘要（从而不再出现「用户[号码]」）；
- 默认 inject_activity_mode=always（当前活动每轮注入）。
"""

from __future__ import annotations

import asyncio

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.db import Database
from astrbot_plugin_humanoid_companion.inject.builder import SILENT_NOTE
from astrbot_plugin_humanoid_companion.main import (
    HumanoidCompanionPlugin,
    _clear_llm_response,
    _is_silent_reply,
)
from astrbot_plugin_humanoid_companion.memory.store import MemoryStore
from astrbot_plugin_humanoid_companion.memory.summarizer import (
    Summarizer,
    _speaker_label,
)

UID = "10001"
GUMO = "aiocqhttp:GroupMessage:999999"


class _Ev:
    def __init__(self, text: str = "", umo: str = GUMO, uid: str = UID, group_id: str = "999999"):
        self.message_str = text
        self.unified_msg_origin = umo
        self._uid = uid
        self._group_id = group_id
        self._extras: dict = {}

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
        return False

    def plain_result(self, text):
        return text


class _Resp:
    def __init__(self, text: str = "") -> None:
        self.completion_text = text
        self.result_chain = None
        self.reasoning_content = "内心思考"
        self.reasoning_signature = "sig"


class _Req:
    def __init__(self) -> None:
        self.system_prompt = "基础系统提示"
        self.extra_user_content_parts: list = []
        self.prompt = ""
        self.contexts: list = []


# ---------------------------------------------------------------------- 沉默回复识别
class TestSilentReply:
    def test_bracket_inner_monologue_in_group(self):
        assert _is_silent_reply("（不回，这波是伊蕾娜的猪猪播报，没点我名）", True) is True
        assert _is_silent_reply("（不说话，继续潜水刷图）", True) is True
        assert _is_silent_reply("(不回)", True) is True
        assert _is_silent_reply("【沉默】", True) is True

    def test_silent_markers(self):
        assert _is_silent_reply("[SILENT]", True) is True
        assert _is_silent_reply(" [silent] ", True) is True
        assert _is_silent_reply("", True) is True

    def test_normal_reply_not_silent(self):
        assert _is_silent_reply("有人看番吗，最近不知道追什么", True) is False
        assert _is_silent_reply("bv号记下了，等会儿去瞄两眼", True) is False
        assert _is_silent_reply("（笑）", True) is False  # 短括号动作保留
        assert _is_silent_reply("（内心：不想插话）", True) is True

    def test_private_bracket_only_silence_words(self):
        assert _is_silent_reply("（不回，太晚了）", False) is True
        assert _is_silent_reply("（笑）", False) is False
        assert _is_silent_reply("[SILENT]", False) is True

    def test_clear_response(self):
        resp = _Resp("（不回）")
        _clear_llm_response(resp)
        assert resp.result_chain is None
        assert resp.completion_text == ""
        assert resp.reasoning_content is None
        assert resp.reasoning_signature is None


# ---------------------------------------------------------------------- 钩子拦截
class TestHookIntercept:
    def test_group_silent_reply_not_sent_and_not_recorded(self, tmp_path, clock):
        plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
        plugin.clock = clock

        async def scenario():
            ev = _Ev(text="@大肥鱼 播报一下")
            await plugin.observe_message(ev)
            req = _Req()
            await plugin.on_llm_request(ev, req)
            assert req.extra_user_content_parts, "应注入动态块"
            assert "是否接话" in req.extra_user_content_parts[0].text
            assert "[SILENT]" in req.extra_user_content_parts[0].text

            before = plugin.db.count_events("default", UID)
            resp = _Resp("（不回，这波是伊蕾娜的猪猪播报，没点我名）")
            await plugin.on_llm_response(ev, resp)
            await asyncio.sleep(0)
            assert resp.result_chain is None
            assert resp.completion_text == ""
            assert resp.reasoning_content is None
            assert plugin.db.count_events("default", UID) == before, "沉默回复不应记账"

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(plugin.terminate())

    def test_normal_reply_still_recorded(self, tmp_path, clock):
        plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
        plugin.clock = clock

        async def scenario():
            ev = _Ev(text="@大肥鱼 推荐看番")
            await plugin.observe_message(ev)
            await plugin.on_llm_request(ev, _Req())
            resp = _Resp("诶，这部啊……好看吗")
            await plugin.on_llm_response(ev, resp)
            await asyncio.sleep(0)
            assert resp.completion_text == "诶，这部啊……好看吗"
            rel = plugin.db.get_relation("default", UID)
            assert rel is not None
            events = plugin.db.recent_events("default", UID, limit=5)
            assert any(r["kind"] == "turn" for r in events)

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(plugin.terminate())


# ---------------------------------------------------------------------- 群聊注入提示
class TestBuilderSilentNote:
    def test_group_block_has_silent_note(self, tmp_path, clock):
        from astrbot_plugin_humanoid_companion.inject.builder import (
            InjectBuilder,
            InjectContext,
        )
        from astrbot_plugin_humanoid_companion.roleplay.body import BodyManager
        from astrbot_plugin_humanoid_companion.roleplay.group_style import (
            GroupStyleManager,
        )
        from astrbot_plugin_humanoid_companion.roleplay.input_state import (
            InputStateManager,
        )
        from astrbot_plugin_humanoid_companion.roleplay.master import MasterManager
        from astrbot_plugin_humanoid_companion.roleplay.mood import MoodManager
        from astrbot_plugin_humanoid_companion.roleplay.persona import Persona
        from astrbot_plugin_humanoid_companion.roleplay.psyche import PsycheManager
        from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager
        from astrbot_plugin_humanoid_companion.roleplay.state import StateManager

        db = Database(tmp_path / "companion.db")
        cfg = Config({"data_dir": str(tmp_path)})
        persona = Persona(cfg)
        state = StateManager(cfg, db, clock)
        mood = MoodManager(cfg, db, clock, None)
        body = BodyManager(cfg, db, clock)
        sched = ScheduleManager(cfg, db, clock, persona, None)
        psyche = PsycheManager(cfg, db, clock, persona, None)
        master = MasterManager(cfg, db, clock, persona)
        gs = GroupStyleManager(cfg, db, clock)
        inp = InputStateManager(cfg, db, clock)
        builder = InjectBuilder(cfg, db, clock, persona, state, mood, body, sched, psyche, master, gs, inp)
        ctx = InjectContext(umo=GUMO, role_id="default", user_id=UID, user_text="@大肥鱼 你好", is_group=True, now=clock.ts())
        res = builder.build(ctx)
        names = [b["name"] for b in res.blocks]
        assert "group" in names
        assert "是否接话" in res.text
        assert "[SILENT]" in res.text


# ---------------------------------------------------------------------- 记忆摘要脱敏
class TestMemorySpeakerLabels:
    def test_speaker_label(self):
        assert _speaker_label(0, "阿明", "2956558598") == "用户「阿明」"
        assert _speaker_label(0, "", "2956558598") == "用户"
        assert _speaker_label(1, "小鲸鱼", "1") == "你(角色)"

    def test_summarizer_prompt_uses_nickname_not_qq(self, tmp_path, clock):
        db = Database(tmp_path / "companion.db")
        cfg = Config({"data_dir": str(tmp_path)})
        store = MemoryStore(db, cfg, clock)
        t = clock.ts()
        store.insert_event(
            "default",
            GUMO,
            sender_id="2956558598",
            text="今天好累呀",
            ts=t,
            sender_name="阿明",
        )
        store.insert_event(
            "default",
            GUMO,
            sender_id="10001",
            text="摸摸头",
            ts=t + 1,
            sender_name="小鲸鱼",
            is_bot=True,
        )
        s = Summarizer(cfg, db, clock, None, store)
        events = store.recent_events("default", GUMO, limit=10)
        prompt = s.build_prompt("default", GUMO, events)
        assert "阿明" in prompt
        assert "你(角色)" in prompt
        assert "2956558598" not in prompt, "不应把 QQ 号写进摘要提示"
        assert "会话类型：群聊" in prompt
        assert "不要" in prompt and "QQ 号" in prompt
        # 没有昵称的兜底用「用户」，仍不写 QQ 号
        db2 = Database(tmp_path / "b.db")
        store2 = MemoryStore(db2, cfg, clock)
        store2.insert_event("default", GUMO, sender_id="2956558598", text="你好", ts=t)
        s2 = Summarizer(cfg, db2, clock, None, store2)
        prompt2 = s2.build_prompt("default", GUMO, store2.recent_events("default", GUMO, limit=10))
        assert "2956558598" not in prompt2
        assert "用户" in prompt2


# ---------------------------------------------------------------------- 默认活动注入
class TestActivityDefaultAlways:
    def test_default_config_always(self):
        cfg = Config({"data_dir": "/tmp/x"})
        assert cfg.get_str("inject_activity_mode", "") == "always"
