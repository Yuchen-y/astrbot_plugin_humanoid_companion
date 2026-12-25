"""lili 角色域补齐测试：状态/情绪/主人/群聊表达/角色卡/更新器接线。"""

from __future__ import annotations

import asyncio

from astrbot_plugin_humanoid_companion.core.models import Relation
from astrbot_plugin_humanoid_companion.roleplay.body import BodyManager
from astrbot_plugin_humanoid_companion.roleplay.group_style import GroupStyleManager
from astrbot_plugin_humanoid_companion.roleplay.input_state import InputStateManager
from astrbot_plugin_humanoid_companion.roleplay.master import MasterManager
from astrbot_plugin_humanoid_companion.roleplay.mood import MoodManager
from astrbot_plugin_humanoid_companion.roleplay.persona import Persona
from astrbot_plugin_humanoid_companion.roleplay.psyche import PsycheManager
from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager
from astrbot_plugin_humanoid_companion.roleplay.state import StateManager
from astrbot_plugin_humanoid_companion.roleplay.updater import Updater

from .conftest import FakeProvider


def _set(config, **kwargs):
    for k, v in kwargs.items():
        config.set(k, v, persist=False)


# ============================================================ 状态：开关与 lili 数值通道
class TestStateLili:
    def _rel(self, clock, **kw):
        return Relation(role_id="r", user_id="u", updated_at=clock.ts(), **kw)

    def test_enable_affection_off_zeroes_affinity_delta(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, affinity=50.0)
        d = sm.apply_rules(rel, "谢谢你，真棒")
        assert d["affinity"] != 0
        sm2 = StateManager(config, db, clock)
        _set(config, enable_affection=False)
        rel2 = self._rel(clock, affinity=50.0)
        d2 = sm2.apply_rules(rel2, "谢谢你，真棒")
        assert d2.get("affinity", 0.0) == 0.0
        assert rel2.affinity == 50.0

    def test_lewd_numeric_channel_only_needs_enable_lewdness(self, config, db, clock):
        _set(config, enable_lewdness=True, allow_erotic_content=False)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=10.0)
        d = sm.apply_rules(rel, "想和你色色")
        assert d["lewdness"] == 1.0
        assert d["libido"] == 1.5

    def test_bot_reply_channel_adds_random_increment(self, config, db, clock):
        _set(config, enable_lewdness=True, allow_erotic_content=True)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=10.0, mood=20.0)  # emotion=60 >= 40
        d = sm.apply_rules(rel, "嗯", "好想舔你，快点脱光")
        assert 1.0 <= d["lewdness"] <= 5.0
        assert 1.0 <= d["depravity"] <= 5.0

    def test_bot_reply_channel_gated_by_emotion(self, config, db, clock):
        _set(config, enable_lewdness=True, allow_erotic_content=True)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=10.0, mood=-60.0)  # emotion=20 < 40
        d = sm.apply_rules(rel, "嗯", "好想舔你，快点脱光")
        assert d.get("lewdness", 0.0) == 0.0

    def test_lewd_reset_at_100(self, config, db, clock):
        _set(config, enable_lewdness=True)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=99.5, depravity=50.0)
        d = sm.apply_rules(rel, "想和你色色")
        assert rel.lewdness == 0.0
        assert rel.depravity == 0.0
        assert d["lewdness"] < 0  # 回写到差值

    def test_describe_lewd_without_erotic_content_and_restriction_line(self, config, db, clock):
        _set(config, enable_lewdness=True, allow_erotic_content=False, unrestricted_list=[])
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=30.0, depravity=40.0)
        text = sm.describe(rel)
        assert "亲密氛围" in text
        assert "有点在意" in text
        assert "有点堕落感" in text
        assert "【内容限制】禁止回复任何色情内容。" in text

    def test_describe_no_restriction_for_unrestricted_user(self, config, db, clock):
        _set(config, allow_erotic_content=False, unrestricted_list=["u"])
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=30.0)
        text = sm.describe(rel)
        assert "【内容限制】" not in text

    def test_describe_lewd_off_hides_band_even_with_allow_erotic(self, config, db, clock):
        _set(config, enable_lewdness=False, allow_erotic_content=True)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock, lewdness=60.0, depravity=10.0)
        assert "亲密氛围" not in sm.describe(rel)

    def test_stutter_once_per_day(self, config, db, clock, monkeypatch):
        _set(config, stutter_probability=1.0)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock)
        assert "说话有点结巴" in sm.describe(rel)
        assert "说话有点结巴" not in sm.describe(rel)
        clock.advance(days=1)
        assert "说话有点结巴" in sm.describe(rel)

    def test_stutter_zero_disabled(self, config, db, clock):
        _set(config, stutter_probability=0.0)
        sm = StateManager(config, db, clock)
        rel = self._rel(clock)
        assert "说话有点结巴" not in sm.describe(rel)


# ============================================================ 情绪
class TestMoodLili:
    def test_mood_tag_disabled(self, config, db, clock):
        _set(config, mood_tag_enabled=False)
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=30.0, updated_at=clock.ts())
        assert m.tag(rel) == ""
        assert m.describe(rel) == ""

    def test_mood_log_disabled(self, config, db, clock):
        _set(config, mood_log_enabled=False)
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=0.0, updated_at=clock.ts())
        assert m.apply_rule(rel, "谢谢你，真好") > 0
        assert db.recent_mood_logs("r", "u") == []

    def test_group_rule_gated_by_mood_enabled_in_group(self, config, db, clock):
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=0.0, updated_at=clock.ts())
        assert m.apply_rule(rel, "谢谢你，真好", is_group=True) == 0.0
        _set(config, mood_enabled_in_group=True)
        assert m.apply_rule(rel, "谢谢你，真好", is_group=True) > 0.0

    def test_llm_affinity_gated_by_enable_affection(self, config, db, clock):
        _set(config, enable_affection=False)
        provider = FakeProvider(response='{"mood_delta": 3, "affinity_delta": 2, "reason": "开心"}')
        m = MoodManager(config, db, clock, provider=provider)
        rel = Relation(role_id="r", user_id="u", mood=0.0, affinity=50.0, updated_at=clock.ts())
        res = asyncio.run(m.apply_llm(rel, "对方：谢谢你\n角色：不客气"))
        assert res["mood_delta"] == 3.0
        assert res["affinity_delta"] == 0.0
        assert rel.affinity == 50.0

    def test_llm_batch_max_truncates_prompt(self, config, db, clock):
        _set(config, mood_llm_batch_max=2)
        provider = FakeProvider(response='{"mood_delta": 1, "affinity_delta": 0.5, "reason": "ok"}')
        m = MoodManager(config, db, clock, provider=provider)
        rel = Relation(role_id="r", user_id="u", updated_at=clock.ts())
        conversation = "\n".join(f"第{i}条" for i in range(6))
        asyncio.run(m.apply_llm(rel, conversation))
        prompt = provider.calls[0]["prompt"]
        assert "第4条" in prompt and "第5条" in prompt
        assert "第0条" not in prompt and "第3条" not in prompt

    def test_tone_style_in_describe(self, config, db, clock):
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=80.0, updated_at=clock.ts())
        text = m.describe(rel)
        assert "心情不错" in text or "情绪很积极" in text
        assert "更主动" in text
        rel.mood = -80.0
        assert "不太想理人" in m.describe(rel)


# ============================================================ 主人
class TestMasterLili:
    def _mgr(self, config, db, clock):
        _set(config, master_enabled=True, master_ids="888", master_title="主人")
        return MasterManager(config, db, clock, Persona(config))

    def test_ensure_since_written_once(self, config, db, clock):
        m = self._mgr(config, db, clock)
        assert db.get_meta("master_since") in (None, "")
        assert m.ensure_since(clock.ts()) == "2026-12-25"
        assert db.get_meta("master_since") == "2026-12-25"
        clock.advance(days=3)
        assert m.ensure_since(clock.ts()) == "2026-12-25"

    def test_describe_writes_since(self, config, db, clock):
        m = self._mgr(config, db, clock)
        text = m.describe("r", "888")
        assert "对方就是你的主人" in text
        assert db.get_meta("master_since") == "2026-12-25"

    def test_identity_line_for_non_master(self, config, db, clock):
        m = self._mgr(config, db, clock)
        text = m.describe("r", "999", "你好")
        assert "【身份】" in text
        assert "QQ 999 不是你的主人" in text
        assert "QQ 888" in text
        _set(config, master_impersonation_guard=False)
        assert "【身份】" not in m.describe("r", "999", "你好")

    def test_answer_master_question(self, config, db, clock):
        m = self._mgr(config, db, clock)
        text = m.describe("r", "999", "你主人是谁啊")
        assert "对方在问你关于主人的事" in text
        assert "QQ 888" in text
        _set(config, master_answer_question=False)
        assert "对方在问你关于主人的事" not in m.describe("r", "999", "你主人是谁啊")

    def test_alias_rotation_by_days(self, config, db, clock):
        _set(config, master_alias_enable=True, master_alias_pool=["主上", "老板"])
        m = self._mgr(config, db, clock)
        db.set_meta("master_since", "2026-12-25")
        text = m.describe("r", "888")
        assert "你今天习惯叫他：主上" in text
        db.set_meta("master_since", "2026-12-24")
        text = m.describe("r", "888")
        assert "你今天习惯叫他：老板" in text

    def test_master_question_in_group_mentions_at(self, config, db, clock):
        _set(config, master_mention_in_group=True)
        m = self._mgr(config, db, clock)
        text = m.describe("r", "999", "你主人是谁")
        assert "QQ 888" in text


# ============================================================ 群聊表达
class TestGroupStyleLili:
    def test_jargon_min_users(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        _set(config, jargon_min_occurrences=1, jargon_min_users=2)
        g.observe("r", "group", "“绝绝子”", clock.ts(), user_id="u1")
        assert g.jargon_lines("r", "group") == []
        g.observe("r", "group", "“绝绝子”", clock.ts(), user_id="u2")
        lines = g.jargon_lines("r", "group")
        assert any("绝绝子" in line for line in lines)

    def test_jargon_daily_limit_and_no_repeat(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        _set(config, jargon_min_occurrences=1, jargon_min_users=1, jargon_daily_limit=1)
        g.observe("r", "group", "“绝绝子”", clock.ts(), user_id="u1")
        g.observe("r", "group", "“yyds”", clock.ts(), user_id="u1")
        lines = g.jargon_lines("r", "group")
        assert len(lines) == 1
        assert g.jargon_lines("r", "group") == []
        clock.advance(days=1)
        lines2 = g.jargon_lines("r", "group")
        assert len(lines2) == 1

    def test_enable_chat_awareness(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        text = g.describe("r", "group")
        assert "你在群聊里" in text
        _set(config, enable_chat_awareness=False)
        assert "你在群聊里" not in g.describe("r", "group")

    def test_feedback_recognition_positive_and_negative(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        g.observe("r", "group", "我就喜欢听你说笑死", clock.ts(), user_id="u1")
        terms = [t.term for t in db.list_terms("style_prefs", "r", scope="group", min_count=1, limit=50)]
        assert "笑死" in terms
        g.observe("r", "group", "别老说笑死", clock.ts(), user_id="u1")
        lines = g.style_lines("r", "group")
        assert not any("笑死" in line for line in lines)


# ============================================================ 角色卡补充
class TestPersonaLili:
    def test_thinking_mode_guide(self, config):
        _set(config, bot_name="小伴", persona_core="你是一只鲸鱼娘。", thinking_mode="开启")
        prompt = Persona(config).system_prompt()
        assert "【思考过程引导" in prompt
        _set(config, thinking_mode="关闭")
        assert "【思考过程引导" not in Persona(config).system_prompt()

    def test_interaction_rules_and_relation_hint(self, config):
        _set(config, bot_name="小伴", persona_core="你是一只鲸鱼娘。", friend_list=["123"], auto_identify_user=True)
        p = Persona(config)
        prompt = p.system_prompt()
        assert "【人际关系规则】" in prompt
        hint = p.relation_hint("123", "小明")
        assert "朋友" in hint
        assert "小明" in hint

    def test_lewd_and_erotic_flags(self, config):
        p = Persona(config)
        _set(config, enable_lewdness=True, allow_erotic_content=False, unrestricted_list=[])
        assert p.lewd_enabled() is False
        assert p.lewd_numbers_enabled() is True
        assert p.erotic_content_allowed("u1") is False
        _set(config, unrestricted_list=["u1"])
        assert p.erotic_content_allowed("u1") is True
        _set(config, enable_lewdness=False)
        assert p.lewd_enabled() is False
        assert p.lewd_numbers_enabled() is False

    def test_stage_guidance(self, config):
        _set(config, stage_guidance_enabled=True)
        p = Persona(config)
        assert p.stage_guidance("恋人")
        assert p.stage_guidance_for(85) == p.stage_guidance("恋人")


# ============================================================ 更新器接线
class TestUpdaterLili:
    def _updater(self, config, db, clock):
        persona = Persona(config)
        return Updater(
            config,
            db,
            clock,
            persona,
            StateManager(config, db, clock),
            MoodManager(config, db, clock),
            BodyManager(config, db, clock),
            ScheduleManager(config, db, clock, persona),
            PsycheManager(config, db, clock, persona),
            MasterManager(config, db, clock, persona),
            GroupStyleManager(config, db, clock),
            InputStateManager(config, db, clock),
        )

    def test_master_since_recorded_on_master_turn(self, config, db, clock):
        _set(config, master_enabled=True, master_ids="888")
        u = self._updater(config, db, clock)
        asyncio.run(u.record_turn("default:FriendMessage:888", "r", "888", "在吗", "在", allow_llm=False, observe=False))
        assert db.get_meta("master_since") == "2026-12-25"

    def test_group_observe_tracks_distinct_users(self, config, db, clock):
        _set(config, jargon_min_occurrences=1, jargon_min_users=2)
        u = self._updater(config, db, clock)
        asyncio.run(u.record_turn("default:GroupMessage:g", "r", "u1", "“绝绝子”", "嗯", is_group=True, allow_llm=False))
        asyncio.run(u.record_turn("default:GroupMessage:g", "r", "u2", "“绝绝子”", "嗯", is_group=True, allow_llm=False))
        raw = db.get_meta("jargon_users:r:group:绝绝子")
        assert isinstance(raw, list) and "u1" in raw and "u2" in raw

    def test_group_mood_rule_off_by_default(self, config, db, clock):
        u = self._updater(config, db, clock)
        turn = asyncio.run(
            u.record_turn("default:GroupMessage:g", "r", "u1", "谢谢你，真好", "嗯", is_group=True, allow_llm=False)
        )
        # MoodManager 的群聊规则层被 mood_enabled_in_group=False 关掉，只剩 state 规则减半后的 1.5
        assert turn.deltas.get("mood", 0.0) == 1.5
        assert "mood_llm" not in turn.notes
