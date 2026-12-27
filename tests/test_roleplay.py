"""roleplay 层测试：角色卡、关系状态、情绪、身体、日程、心理、主人、群聊表达、输入节奏、更新器。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest

from astrbot_plugin_humanoid_companion.core.models import Relation
from astrbot_plugin_humanoid_companion.roleplay.body import BodyManager
from astrbot_plugin_humanoid_companion.roleplay.group_style import GroupStyleManager
from astrbot_plugin_humanoid_companion.roleplay.input_state import InputStateManager
from astrbot_plugin_humanoid_companion.roleplay.master import MasterManager
from astrbot_plugin_humanoid_companion.roleplay.mood import MoodManager
from astrbot_plugin_humanoid_companion.roleplay.persona import Persona, stage_for
from astrbot_plugin_humanoid_companion.roleplay.psyche import PsycheManager
from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager
from astrbot_plugin_humanoid_companion.roleplay.state import StateManager
from astrbot_plugin_humanoid_companion.roleplay.updater import Updater
from astrbot_plugin_humanoid_companion.roleplay.weather import WeatherManager

from .conftest import TZ, FakeClock, FakeProvider


def _set(config, **kwargs):
    for k, v in kwargs.items():
        config.set(k, v, persist=False)


# ============================================================ 角色卡
class TestPersona:
    def test_stage_thresholds(self):
        assert stage_for(0) == "陌生"
        assert stage_for(19.9) == "陌生"
        assert stage_for(20) == "熟悉"
        assert stage_for(40) == "亲近"
        assert stage_for(60) == "暧昧"
        assert stage_for(80) == "恋人"
        assert stage_for(100) == "恋人"

    def test_system_prompt_empty_when_all_blank(self, config):
        # 默认 persona 字段（来自 live 配置）已非空；全部清空后才不注入任何角色设定
        for key in (
            "bot_name", "persona_core", "persona_personality", "persona_interests",
            "persona_background", "persona_oral_habits", "persona_taboos",
            "persona_style_extra", "persona_time_rules", "persona_emotion_rules",
            "persona_interaction_styles", "persona_memory_rules", "reply_rules",
        ):
            _set(config, **{key: ""})
        _set(config, thinking_mode="关闭")
        p = Persona(config)
        assert p.system_prompt() == ""
        assert p.stable_hash() == p.stable_hash()

    def test_system_prompt_contains_fields(self, config):
        _set(
            config,
            bot_name="小伴",
            persona_core="你是一只住在海边的鲸鱼娘。",
            persona_personality="温柔、黏人",
            reply_rules="回复要短。",
        )
        p = Persona(config)
        prompt = p.system_prompt()
        assert "【角色设定】" in prompt
        assert "你是小伴。" in prompt
        assert "你是一只住在海边的鲸鱼娘。" in prompt
        assert "性格：温柔、黏人" in prompt
        assert "【回复规则】" in prompt
        assert "回复要短。" in prompt
        assert "【表达要求】" in prompt

    def test_stable_hash_changes_with_field(self, config):
        p = Persona(config)
        _set(config, bot_name="A", persona_core="设定一")
        h1 = p.stable_hash()
        _set(config, persona_core="设定二")
        h2 = p.stable_hash()
        assert h1 != h2
        assert len(h1) == 16

    def test_initial_values(self, config):
        p = Persona(config)
        vals = p.initial_values()
        assert vals["initial_affection"] == 35.0
        assert vals["initial_trust"] == 30.0
        assert vals["initial_libido"] == 10.0
        assert vals["initial_energy"] == 80.0
        _set(config, initial_affection=10)
        assert p.initial_values()["initial_affection"] == 10.0

    def test_lewd_enabled_requires_both_switches(self, config):
        p = Persona(config)
        assert p.lewd_enabled() is True
        _set(config, enable_lewdness=False)
        assert p.lewd_enabled() is False
        _set(config, enable_lewdness=True, allow_erotic_content=False)
        assert p.lewd_enabled() is False

    def test_special_relation_lists(self, config):
        _set(
            config,
            friend_list="111",
            neighbor_classmate_list="222",
            enemy_list="333",
            nemesis_list="444",
            unrestricted_list="555",
        )
        p = Persona(config)
        assert p.special_relation("111") == "朋友"
        assert p.special_relation("222") == "邻居或同学"
        assert p.special_relation("333") == "敌人"
        assert p.special_relation("444") == "宿敌"
        assert p.special_relation("555") == "不受制约的人"
        assert p.special_relation("999") == ""
        assert p.is_unrestricted("555") is True
        assert p.is_unrestricted("999") is False

    def test_special_relation_platform_prefix(self, config):
        _set(config, friend_list="aiocqhttp:111")
        p = Persona(config)
        assert p.special_relation("111") == "朋友"

    def test_is_master_and_relation_hint(self, config):
        _set(config, master_enabled=True, master_ids="888", master_title="主人")
        p = Persona(config)
        assert p.is_master("888") is True
        assert p.is_master("999") is False
        hint = p.relation_hint("888")
        assert "主人" in hint
        assert "依赖和忠诚" in hint
        _set(config, master_enabled=False)
        assert p.is_master("888") is False

    def test_set_field_validation(self, config):
        p = Persona(config)
        assert p.set_field("persona_core", "新设定") is True
        assert p.get_field("persona_core") == "新设定"
        assert p.set_field("not_a_field", "x") is False
        assert p.set_field("bot_name", "阿鲸") is True


# ============================================================ 关系状态
class TestState:
    def test_get_or_create_defaults(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        assert rel.affinity == 35.0
        assert rel.trust == 30.0
        assert rel.intimacy == 0.0
        assert rel.libido == 10.0
        assert rel.aggression == 28.0
        assert rel.mood == 0.0
        assert rel.energy == 80.0
        assert rel.social_energy == 100.0
        assert rel.lewdness == 20.0
        assert rel.depravity == 0.0
        assert rel.relation_stage == "熟悉"
        again = sm.get_or_create("role1", "u1")
        assert again.updated_at == rel.updated_at

    def test_set_field_clamps_and_stage(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        assert sm.set_field(rel, "affinity", 120) is True
        assert rel.affinity == 100.0
        assert rel.relation_stage == "恋人"
        assert sm.set_field(rel, "affinity", -5) is True
        assert rel.affinity == 0.0
        assert rel.relation_stage == "陌生"
        assert sm.set_field(rel, "mood", -200) is True
        assert rel.mood == -100.0
        assert sm.set_field(rel, "unknown", 1) is False
        assert sm.set_field(rel, "affinity", "abc") is False

    def test_apply_rules_positive(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        before_aff = rel.affinity
        d = sm.apply_rules(rel, "谢谢你，好可爱")
        # pos: 谢谢 + 可爱 两个命中 → 0.8；thanks 再 +0.3
        assert d["affinity"] == pytest.approx(0.8 + 0.3, abs=1e-3)
        assert d["trust"] == pytest.approx(0.2 + 0.2, abs=1e-3)
        assert rel.affinity == pytest.approx(before_aff + 1.1, abs=1e-3)
        assert rel.mood > 0
        assert rel.last_talk_at == clock.ts()

    def test_apply_rules_negative(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        d = sm.apply_rules(rel, "你真讨厌，滚")
        assert d["affinity"] == pytest.approx(-1.2, abs=1e-3)
        assert d["mood"] == pytest.approx(-8.0, abs=1e-3)
        assert d["aggression"] == pytest.approx(0.8 * 2 + 0.5, abs=1e-3)
        assert d["trust"] == pytest.approx(-0.6, abs=1e-3)

    def test_apply_rules_group_halves_social(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        d = sm.apply_rules(rel, "好可爱", is_group=True)
        assert d["affinity"] == pytest.approx(0.2, abs=1e-3)
        assert d["mood"] == pytest.approx(1.5, abs=1e-3)

    def test_apply_rules_cap(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        # 大量正向词命中：affinity 受 mood_affection_delta_cap(2.0) 限制
        d = sm.apply_rules(rel, "谢谢 喜欢你 爱你 想你 抱抱 亲亲 贴贴 可爱 好棒 真棒 厉害 辛苦了 晚安 早安 哈哈 开心")
        assert d["affinity"] <= 2.0 + 1e-9
        assert d["mood"] <= 6.0 + 1e-9

    def test_apply_rules_lewd_strong(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        d = sm.apply_rules(rel, "想和你色色")
        assert d["lewdness"] == pytest.approx(1.0, abs=1e-3)
        assert d["libido"] == pytest.approx(1.5, abs=1e-3)
        assert d.get("depravity", 0.0) == 0.0

    def test_apply_rules_lewd_disabled(self, config, db, clock):
        _set(config, enable_lewdness=False)
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        d = sm.apply_rules(rel, "想和你色色")
        assert d.get("lewdness", 0.0) == 0.0
        assert d.get("libido", 0.0) == 0.0

    def test_apply_rules_lewd_weak_requires_min_hits_and_len(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        d1 = sm.apply_rules(rel, "抱抱")  # 弱词 1 个，不满足 min_weak=3
        assert d1.get("lewdness", 0.0) == 0.0
        d2 = sm.apply_rules(rel, "抱抱 亲亲 贴贴")  # 3 个弱词但长度 < min_chars=10
        assert d2.get("lewdness", 0.0) == 0.0
        d3 = sm.apply_rules(rel, "我想抱抱你，亲亲你，贴贴你")  # 3 个弱词且足够长
        assert d3["lewdness"] == pytest.approx(0.4, abs=1e-3)
        assert d3["libido"] == pytest.approx(0.6, abs=1e-3)

    def test_apply_rules_depravity_above_60(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        rel.lewdness = 60.0
        d = sm.apply_rules(rel, "想和你色色")
        assert d["depravity"] == pytest.approx(0.5, abs=1e-3)

    def test_negative_streak_softening(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        sm.apply_rules(rel, "你真讨厌")
        d = sm.apply_rules(rel, "你真讨厌")
        # 第二次负面消息触发软化：-0.6*2*0.5
        assert d["affinity"] == pytest.approx(-0.6, abs=1e-3)
        assert d["mood"] == pytest.approx(-4.0, abs=1e-3)

    def test_recovery_bonus_after_streak(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        sm.apply_rules(rel, "讨厌")
        sm.apply_rules(rel, "讨厌")
        d = sm.apply_rules(rel, "谢谢你")
        # pos(谢谢命中 pos? 谢谢在 POSITIVE_WORDS) + thanks + recovery
        assert d["affinity"] >= 0.4 + 0.3 + 0.3 - 1e-9

    def test_cooling(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        rel.affinity = 5.0
        sm.apply_rules(rel, "讨厌")
        assert rel.cooling_until > clock.ts()
        assert sm.is_cooling(rel) is True
        clock.advance(minutes=20)
        assert sm.is_cooling(rel) is False

    def test_tick_energy_and_social(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        rel.energy = 50.0
        rel.social_energy = 50.0
        rel.updated_at = clock.ts()
        clock.advance(minutes=10)
        d = sm.tick(rel)
        assert d["energy"] > 0
        assert d["social_energy"] == pytest.approx(30.0, abs=1e-3)

    def test_tick_asleep_recovers_faster(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        rel.energy = 50.0
        rel.updated_at = clock.ts()
        clock.advance(minutes=60)
        d = sm.tick(rel, asleep=True)
        assert d["energy"] > 10.0

    def test_consume_message(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        rel.energy = 50.0
        rel.social_energy = 50.0
        sm.consume_message(rel)
        assert rel.energy == pytest.approx(49.96, abs=1e-3)
        assert rel.social_energy == pytest.approx(49.9, abs=1e-3)

    def test_describe(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        text = sm.describe(rel)
        assert "你和对方的关系：熟悉" in text
        assert "信任感" in text
        assert "你现在的心情" in text
        assert "精力" in text
        assert "社交意愿" in text
        assert "亲密氛围" in text  # lewdness 初始 20

    def test_describe_cooling_and_lewd_off(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        rel.cooling_until = clock.ts() + 600
        _set(config, enable_lewdness=False)
        text = sm.describe(rel)
        assert "冷静期" in text
        assert "亲密氛围" not in text

    def test_summary(self, config, db, clock):
        sm = StateManager(config, db, clock)
        rel = sm.get_or_create("role1", "u1")
        s = sm.summary(rel)
        assert s["stage"] == "熟悉"
        assert s["affinity"] == 35.0
        assert s["user_id"] == "u1"


# ============================================================ 情绪
class TestMood:
    def test_rule_delta(self, config, db, clock):
        m = MoodManager(config, db, clock)
        d, reason = m.rule_delta("谢谢你，好开心")
        assert d == pytest.approx(4.0, abs=1e-3)
        assert reason
        d, _ = m.rule_delta("你真讨厌，滚")
        assert d == pytest.approx(-5.0 - 2.0, abs=1e-3)  # neg 2 词 *2.5 + insult
        assert m.rule_delta("")[0] == 0.0
        # 问句 +0.5
        d, _ = m.rule_delta("在吗？")
        assert d == pytest.approx(0.5, abs=1e-3)

    def test_rule_delta_disabled(self, config, db, clock):
        _set(config, mood_enabled=False)
        m = MoodManager(config, db, clock)
        assert m.rule_delta("谢谢你")[0] == 0.0

    def test_apply_rule_writes_mood_log(self, config, db, clock):
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=0.0, updated_at=clock.ts())
        delta = m.apply_rule(rel, "谢谢你，好开心")
        assert delta == 4.0
        assert rel.mood == 4.0
        logs = db.recent_mood_logs("r", "u", limit=5)
        assert logs and logs[0].delta == 4.0

    def test_should_llm_threshold_private(self, config, db, clock):
        p = FakeProvider()
        m = MoodManager(config, db, clock, provider=p)
        assert m.should_llm("r", "u", False) is False
        assert m.should_llm("r", "u", False) is False
        assert m.should_llm("r", "u", False) is False
        assert m.should_llm("r", "u", False) is True  # 第 4 次
        assert m.should_llm("r", "u", False) is False  # 计数已清零

    def test_should_llm_group_needs_switch(self, config, db, clock):
        p = FakeProvider()
        m = MoodManager(config, db, clock, provider=p)
        assert m.should_llm("r", "u", True) is False  # mood_enabled_in_group 默认 False
        _set(config, mood_enabled_in_group=True, mood_group_llm_interval_messages=2)
        assert m.should_llm("r", "u", True) is False
        assert m.should_llm("r", "u", True) is True

    def test_apply_llm(self, config, db, clock):
        p = FakeProvider(response=json.dumps({"mood_delta": 3, "affinity_delta": 1, "reason": "开心"}))
        m = MoodManager(config, db, clock, provider=p)
        rel = Relation(role_id="r", user_id="u", affinity=50.0, mood=0.0, updated_at=clock.ts())
        res = asyncio.run(m.apply_llm(rel, "对方说了开心的话"))
        assert res["mood_delta"] == pytest.approx(3.0, abs=1e-3)
        assert res["affinity_delta"] == pytest.approx(1.0, abs=1e-3)
        assert rel.mood == pytest.approx(3.0, abs=1e-3)
        assert rel.affinity == pytest.approx(51.0, abs=1e-3)
        assert p.calls and p.calls[0]["purpose"] == "mood"

    def test_apply_llm_failure_and_bad_json(self, config, db, clock):
        m = MoodManager(config, db, clock, provider=FakeProvider(fail=True))
        rel = Relation(role_id="r", user_id="u", updated_at=clock.ts())
        assert asyncio.run(m.apply_llm(rel, "文本")) == {}
        m2 = MoodManager(config, db, clock, provider=FakeProvider(response="not json"))
        assert asyncio.run(m2.apply_llm(rel, "文本")) == {}

    def test_decay(self, config, db, clock):
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=40.0, last_talk_at=clock.ts(), updated_at=clock.ts())
        assert m.decay(rel) == 0.0
        clock.advance(hours=6)
        d = m.decay(rel)
        assert d == pytest.approx(-4.0, abs=1e-2)
        assert rel.mood == pytest.approx(36.0, abs=1e-2)

    def test_decay_small_mood_resets(self, config, db, clock):
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=0.4, last_talk_at=clock.ts() - 12 * 3600, updated_at=clock.ts())
        assert m.decay(rel) == 0.0
        assert rel.mood == 0.4

    def test_tag_and_describe(self, config, db, clock):
        m = MoodManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", mood=10.0, aggression=50.0, updated_at=clock.ts())
        assert m.tag(rel) == "平静"
        text = m.describe(rel)
        assert "平静" in text
        assert "小脾气" in text
        rel.mood = 30.0
        assert m.tag(rel) == "心情不错"
        assert "情绪很积极" in m.describe(rel)
        rel.mood = 10.0
        rel.aggression = 80.0
        assert "烦躁" in m.describe(rel)
        _set(config, mood_enabled=False)
        assert m.describe(rel) == ""


# ============================================================ 身体
class TestBody:
    def test_cycle_info(self, config, db, clock):
        b = BodyManager(config, db, clock)
        db.set_meta("cycle_start:r", clock.date_str(clock.ts()))
        info = b.cycle_info("r")
        assert info["day"] == 1
        assert info["phase"] == "经期"
        assert info["desc"]
        clock.advance(days=5)
        info = b.cycle_info("r")
        assert info["day"] == 6
        assert info["phase"] == "卵泡期"

    def _day_slot(self, db, clock, activity, place=""):
        start = clock.local_day_bounds()[0]
        db.replace_schedule(
            "r",
            start,
            start + 86400,
            [{"start_ts": start, "end_ts": start + 86400, "activity": activity, "place": place, "status": "planned"}],
        )

    def test_hunger_text(self, config, db, clock):
        b = BodyManager(config, db, clock)
        assert b.hunger_text("r") == ""
        self._day_slot(db, clock, "吃午饭")
        b.note_meal("r")
        clock.advance(hours=3)
        assert b.hunger_text("r") == ""
        clock.advance(hours=2)
        assert "有点饿" in b.hunger_text("r")
        clock.advance(hours=4)
        assert "胃疼" in b.hunger_text("r")

    def test_note_meal_only_on_meal_activity(self, config, db, clock):
        b = BodyManager(config, db, clock)
        self._day_slot(db, clock, "写作业")
        b.note_meal("r")
        assert db.get_meta("last_meal_at:r", 0) in (0, None)
        self._day_slot(db, clock, "吃午饭")
        b.note_meal("r")
        assert int(db.get_meta("last_meal_at:r", 0)) == clock.ts()

    def test_sitting_text(self, config, db, clock):
        b = BodyManager(config, db, clock)
        db.start_process("r", "学习/工作", clock.ts())
        assert b.sitting_text("r") == ""
        clock.advance(minutes=95)
        assert "腰有点酸" in b.sitting_text("r")
        clock.advance(minutes=95)
        assert "腰背发酸" in b.sitting_text("r")

    def test_describe_and_energy_text(self, config, db, clock):
        db.set_meta("cycle_start:r", clock.date_str(clock.ts()))
        b = BodyManager(config, db, clock, weather=WeatherManager(config, db, clock))
        rel = Relation(role_id="r", user_id="u", energy=80.0, social_energy=100.0, updated_at=clock.ts())
        text = b.describe("r", rel)
        assert "身体状态：经期" in text
        assert "精力" in b.energy_text(rel)
        assert "社交意愿" in b.energy_text(rel)
        _set(config, soma_enabled=False)
        assert b.describe("r", rel) == ""
        assert b.energy_text(rel) == ""

    def test_consume(self, config, db, clock):
        b = BodyManager(config, db, clock)
        rel = Relation(role_id="r", user_id="u", energy=50.0, social_energy=50.0, updated_at=clock.ts())
        b.consume(rel)
        assert rel.energy == pytest.approx(49.96, abs=1e-3)
        assert rel.social_energy == pytest.approx(49.9, abs=1e-3)


# ============================================================ 日程
class TestSchedule:
    def _mgr(self, config, db, clock, provider=None):
        return ScheduleManager(config, db, clock, Persona(config), provider=provider)

    def test_template_fallback_without_provider(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        assert asyncio.run(sm.ensure_today("r")) is True
        assert sm.has_day("r") is True
        slots = sm.today_slots("r")
        assert len(slots) == 12
        assert slots[0].activity == "睡觉"
        assert asyncio.run(sm.ensure_today("r")) is False

    def test_llm_generation(self, config, db, clock):
        payload = {
            "slots": [
                {"start": "00:00", "end": "07:00", "activity": "睡觉", "place": "家"},
                {"start": "07:00", "end": "12:00", "activity": "写代码", "place": "书房"},
                {"start": "12:00", "end": "24:00", "activity": "摸鱼", "place": "家"},
            ]
        }
        p = FakeProvider(response=json.dumps(payload))
        sm = self._mgr(config, db, clock, provider=p)
        assert asyncio.run(sm.ensure_today("r", umo="aiocqhttp:FriendMessage:u1")) is True
        slots = sm.today_slots("r")
        assert [s.activity for s in slots] == ["睡觉", "写代码", "摸鱼"]
        assert p.calls and p.calls[0]["purpose"] == "schedule"
        assert "角色设定" in p.calls[0]["system_prompt"] or "你是" in p.calls[0]["system_prompt"]

    def test_llm_failure_falls_back_to_template(self, config, db, clock):
        sm = self._mgr(config, db, clock, provider=FakeProvider(fail=True))
        assert asyncio.run(sm.ensure_today("r")) is True
        assert len(sm.today_slots("r")) == 12

    def test_normalize_slots_fills_gaps_and_drops_bad(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        start = clock.local_day_bounds()[0]
        raw = [
            {"start": "bad", "end": "01:00", "activity": "x"},
            {"start": "10:00", "end": "09:00", "activity": "倒挂"},
            {"start": "12:00", "end": "13:00", "activity": "吃午饭", "place": "食堂"},
            {"start": "12:30", "end": "14:00", "activity": "重叠"},
        ]
        out = sm._normalize_slots(raw, start)
        acts = [x["activity"] for x in out]
        assert acts[0] == "发呆/休息"
        assert "吃午饭" in acts
        assert "重叠" in acts
        assert out[-1]["activity"] == "休息"
        assert out[-1]["end_ts"] == start + 86400
        # 时间连续
        for a, b in zip(out, out[1:]):
            assert a["end_ts"] == b["start_ts"]

    def test_current_next_sleeping(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        cur = sm.current("r")
        assert cur is not None and cur.activity == "学习/工作"
        nxt = sm.next("r")
        assert nxt is not None and nxt.activity == "吃午饭"
        assert sm.is_sleeping("r") is False
        clock.advance(hours=14)  # 次日 00:00
        assert sm.is_sleeping("r") is True

    def test_describe_current_next(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        text = sm.describe_current("r")
        assert "现在是" in text
        assert "你正在学习/工作（学校/公司）" in text
        nxt = sm.describe_next("r")
        assert "接下来 12:00 你打算吃午饭" in nxt
        assert sm.describe("r") == text + "\n" + nxt

    def test_describe_current_sleeping(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        clock.advance(hours=14)  # 次日 00:00
        asyncio.run(sm.ensure_today("r"))
        assert "你正在睡觉" in sm.describe_current("r")

    def test_describe_without_slots(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        assert sm.describe_current("r").startswith("现在是")
        assert sm.describe_next("r") == ""
        assert sm.format_slots("r") == "今天还没有日程。"

    def test_sync_process(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        sm.sync_process("r")
        proc = db.current_process("r")
        assert proc is not None and proc.activity == "学习/工作"
        sm.sync_process("r")
        assert len(db.recent_processes("r")) == 1
        clock.advance(hours=3)  # 13:00 午休
        sm.sync_process("r")
        assert db.current_process("r").activity == "午休"

    def test_sync_process_ends_when_sleeping(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        sm.sync_process("r")
        clock.advance(hours=14)
        asyncio.run(sm.ensure_today("r"))
        sm.sync_process("r")
        assert db.current_process("r") is None

    def test_format_slots(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        out = sm.format_slots("r")
        assert "00:00-07:00 睡觉（家）" in out
        assert "09:00-12:00 学习/工作（学校/公司）" in out

    def test_regenerate(self, config, db, clock):
        sm = self._mgr(config, db, clock)
        asyncio.run(sm.ensure_today("r"))
        assert asyncio.run(sm.regenerate("r")) is True
        assert len(sm.today_slots("r")) == 12

    def test_schedule_disabled(self, config, db, clock):
        _set(config, schedule_enabled=False)
        sm = self._mgr(config, db, clock)
        assert asyncio.run(sm.ensure_today("r")) is False
        assert sm.today_slots("r") == []


# ============================================================ 心理层
class TestPsyche:
    def test_rumination_threshold(self, config, db, clock):
        p = PsycheManager(config, db, clock, Persona(config))
        rel = Relation(role_id="r", user_id="u", affinity=65.0, mood=0.0, aggression=28.0, updated_at=clock.ts())
        assert p.rumination("r", "u", rel) == ""
        rel.affinity = 10.0
        rel.mood = -60.0
        rel.aggression = 80.0
        text = p.rumination("r", "u", rel)
        assert "不太在意" in text

    def test_rumination_negative_log(self, config, db, clock):
        p = PsycheManager(config, db, clock, Persona(config))
        rel = Relation(role_id="r", user_id="u", affinity=10.0, mood=-20.0, aggression=80.0, updated_at=clock.ts())
        db.add_mood_log("r", "u", -5.0, "对方在冒犯你", clock.ts())
        db.add_mood_log("r", "u", -3.0, "对方在冒犯你", clock.ts() + 1)
        text = p.rumination("r", "u", rel)
        assert "心里还惦记着刚才的事" in text

    def test_rumination_positive(self, config, db, clock):
        p = PsycheManager(config, db, clock, Persona(config))
        rel = Relation(role_id="r", user_id="u", affinity=90.0, mood=90.0, aggression=10.0, updated_at=clock.ts())
        db.add_mood_log("r", "u", 4.0, "开心", clock.ts())
        text = p.rumination("r", "u", rel)
        assert "心情很好" in text or "回味" in text

    def test_traits_goals_decisions(self, config, db, clock):
        p = PsycheManager(config, db, clock, Persona(config))
        assert p.traits("r") == []
        assert p.goals("r") == []
        assert p.decisions("r") == []
        db.upsert_trait("r", "", "温柔", confidence=0.8)
        gid = db.add_goal("r", "学会做蛋糕")
        db.add_decision("r", "决定周末去看海")
        assert p.traits("r") == ["温柔"]
        assert p.goals("r") == ["学会做蛋糕"]
        assert p.decisions("r") == ["决定周末去看海"]
        assert p.complete_goal("r", gid) is True
        assert p.goals("r") == []

    def test_describe(self, config, db, clock):
        p = PsycheManager(config, db, clock, Persona(config))
        db.upsert_trait("r", "", "温柔")
        db.add_goal("r", "学会做蛋糕")
        rel = Relation(role_id="r", user_id="u", affinity=65.0, mood=0.0, aggression=28.0, updated_at=clock.ts())
        text = p.describe("r", "u", rel)
        assert "你对自己的认识：温柔。" in text
        assert "你最近想做的事：学会做蛋糕。" in text
        _set(config, mind_runtime_enabled=False)
        assert p.describe("r", "u", rel) == ""

    def test_should_reflect_and_reflect(self, config, db, clock):
        payload = json.dumps({"traits": ["温柔"], "goals": ["学会做蛋糕"], "decisions": ["周末去看海"]})
        p = PsycheManager(config, db, clock, Persona(config), provider=FakeProvider(response=payload))
        assert p.should_reflect("r") is True
        db.add_event("r", "u1", kind="turn", text="今天好开心", ts=clock.ts())
        res = asyncio.run(p.reflect("r"))
        assert res["ok"] is True
        assert p.traits("r") == ["温柔"]
        assert p.goals("r") == ["学会做蛋糕"]
        assert p.decisions("r") == ["周末去看海"]
        assert p.should_reflect("r") is False  # 间隔未到
        clock.advance(seconds=1800)
        assert p.should_reflect("r") is True

    def test_should_reflect_limits(self, config, db, clock):
        _set(config, self_reflect_daily_cap=1)
        p = PsycheManager(config, db, clock, Persona(config), provider=FakeProvider())
        db.set_meta("last_reflect:r", clock.ts() - 99999)
        db.set_meta(f"reflect_count:r:{clock.date_str(clock.ts())}", 1)
        assert p.should_reflect("r") is False
        assert PsycheManager(config, db, clock, Persona(config)).should_reflect("r") is False


# ============================================================ 主人
class TestMaster:
    def _mgr(self, config, db, clock):
        _set(config, master_enabled=True, master_ids="888", master_title="主人")
        return MasterManager(config, db, clock, Persona(config))

    def test_enabled_and_is_master(self, config, db, clock):
        m = MasterManager(config, db, clock, Persona(config))
        assert m.enabled() is False
        assert m.is_master("888") is False
        m = self._mgr(config, db, clock)
        assert m.enabled() is True
        assert m.is_master("888") is True
        assert m.title() == "主人"
        _set(config, master_title="")
        assert m.title() == "主人"

    def test_claims_master(self, config, db, clock):
        m = self._mgr(config, db, clock)
        assert m.claims_master("999", "我才是你主人") is True
        assert m.claims_master("999", "今天天气不错") is False
        assert m.claims_master("888", "我才是你主人") is False  # 真主人不算声称

    def test_password(self, config, db, clock):
        m = self._mgr(config, db, clock)
        assert m.password_matches("暗号") is False
        _set(config, master_password_enable=True, master_password_word="芝麻开门", master_password_note="口令：芝麻开门")
        assert m.password_matches("口令是芝麻开门") is True
        assert m.password_matches("不对") is False
        assert m.password_note()

    def test_absence(self, config, db, clock):
        m = self._mgr(config, db, clock)
        assert m.absence_text("r") == ""
        db.save_relation(Relation(role_id="r", user_id="888", last_talk_at=clock.ts() - 5 * 86400))
        assert m.is_absent("r") is True
        assert "5 天" in m.absence_text("r")
        assert "有点想他" in m.absence_text("r")

    def test_anniversary(self, config, db, clock):
        m = self._mgr(config, db, clock)
        since = clock.ts() - 100 * 86400
        db.set_meta("master_since", "2026-09-16")
        assert m.anniversary_days() == 100
        text = m.anniversary_text()
        assert "第 100 天" in text
        db.set_meta("master_since", "2026-09-15")
        assert m.anniversary_text() == ""

    def test_defend(self, config, db, clock):
        m = self._mgr(config, db, clock)
        assert m.should_defend("你主人真垃圾") is False  # 默认概率 0.1 且随机
        _set(config, master_defend_enable=True, master_defend_probability=1.0, master_defend_cooldown_minutes=0)
        assert m.should_defend("你主人真垃圾") is True
        assert m.should_defend("你主人真垃圾") is True  # cooldown 0
        assert m.defend_text()

    def test_describe(self, config, db, clock):
        m = self._mgr(config, db, clock)
        text = m.describe("r", "888")
        assert "对方就是你的主人" in text
        text2 = m.describe("r", "999", "我才是你主人")
        assert "不要相信" in text2
        text3 = m.describe("r", "999", "你好")
        assert "记挂着" in text3
        _set(config, master_enabled=False)
        assert m.describe("r", "888") == ""


# ============================================================ 群聊表达
class TestGroupStyle:
    def test_observe_jargon(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        for i in range(5):
            g.observe("r", "group", "今天又“绷不住了”，xswl", clock.ts() + i)
        terms = db.list_terms("jargon", "r", scope="group", min_count=1, limit=20)
        words = [t.term for t in terms]
        assert "绷不住了" in words
        assert "xswl" in words

    def test_jargon_lines(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        _set(config, jargon_min_occurrences=2, jargon_min_users=1)
        for i in range(3):
            g.observe("r", "group", "“绷不住了”", clock.ts() + i)
        lines = g.jargon_lines("r", "group")
        assert lines and "绷不住了" in lines[0]

    def test_style_lines(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        _set(config, style_max_inject=5)
        for i in range(3):
            g.observe("r", "group", "哈哈哈哈笑死", clock.ts() + i)
        lines = g.style_lines("r", "group")
        assert lines and "笑死" in lines[0]

    def test_echo_line(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        assert g.echo_line("r", "group", "随便") == ""
        g.observe_bot_reply("r", "group", "今天天气真好呀", clock.ts())
        echo = g.echo_line("r", "group", "今天天气真好呀", clock.ts())
        assert "重复" in echo or "接梗" in echo
        assert g.echo_line("r", "group", "完全无关的话", clock.ts()) == ""

    def test_describe(self, config, db, clock):
        g = GroupStyleManager(config, db, clock)
        _set(config, jargon_min_occurrences=1, jargon_min_users=1)
        g.observe("r", "group", "“绝绝子”", clock.ts())
        text = g.describe("r", "group")
        assert "绝绝子" in text
        _set(config, group_style_enabled=False)
        assert g.describe("r", "group") == ""


# ============================================================ 输入节奏
class TestInputState:
    def test_observe_and_describe(self, config, db, clock):
        s = InputStateManager(config, db, clock)
        assert s.describe("u1") == ""
        s.observe("u1", "在吗", clock.ts())
        assert s.describe("u1") == ""
        clock.advance(seconds=70)
        s.observe("u1", "我想和你说个事", clock.ts())
        assert "停顿了一下" in s.describe("u1")

    def test_long_and_streak(self, config, db, clock):
        s = InputStateManager(config, db, clock)
        s.observe("u1", "短", clock.ts())
        clock.advance(seconds=5)
        s.observe("u1", "短", clock.ts())
        clock.advance(seconds=5)
        s.observe("u1", "短", clock.ts())
        assert "连续发了好几条" in s.describe("u1")
        s.observe("u1", "很" * 100, clock.ts() + 5)
        assert "一大段话" in s.describe("u1")

    def test_timeout(self, config, db, clock):
        s = InputStateManager(config, db, clock)
        s.observe("u1", "在吗", clock.ts())
        clock.advance(seconds=200)
        assert s.describe("u1") == ""

    def test_disabled(self, config, db, clock):
        _set(config, input_state_enabled=False)
        s = InputStateManager(config, db, clock)
        assert s.observe("u1", "x", clock.ts()) == {}
        assert s.describe("u1") == ""


# ============================================================ 天气
class TestWeather:
    def test_parse(self):
        payload = {
            "current_condition": [
                {
                    "lang_zh": [{"value": "晴"}],
                    "temp_C": "20",
                    "FeelsLikeC": "19",
                    "humidity": "50",
                }
            ]
        }
        text = WeatherManager._parse(payload)
        assert "晴" in text
        assert "20" in text

    def test_parse_empty(self):
        assert WeatherManager._parse({}) == ""

    def test_text_and_refresh(self, config, db, clock):
        w = WeatherManager(config, db, clock)
        assert w.location() == ""
        assert w.should_refresh("r") is False
        assert w.text("r") == ""
        _set(config, weather_location="北京")
        assert w.location() == "北京"
        assert w.should_refresh("r") is True
        db.set_meta("weather:r", {"text": "晴 20℃", "ts": clock.ts()})
        assert w.text("r") == "晴 20℃"
        assert w.should_refresh("r") is False
        clock.advance(hours=2)
        assert w.should_refresh("r") is True
        _set(config, weather_enabled=False)
        assert w.text("r") == ""
        assert w.should_refresh("r") is False


# ============================================================ Updater
class TestUpdater:
    def _updater(self, config, db, clock, provider=None):
        persona = Persona(config)
        state = StateManager(config, db, clock)
        mood = MoodManager(config, db, clock, provider=provider)
        body = BodyManager(config, db, clock)
        schedule = ScheduleManager(config, db, clock, persona, provider=provider)
        psyche = PsycheManager(config, db, clock, persona, provider=provider)
        master = MasterManager(config, db, clock, persona)
        group = GroupStyleManager(config, db, clock)
        inp = InputStateManager(config, db, clock)
        return Updater(config, db, clock, persona, state, mood, body, schedule, psyche, master, group, inp, provider)

    def test_prepare(self, config, db, clock):
        u = self._updater(config, db, clock)
        rel = u.prepare("r", "u1")
        assert rel.user_id == "u1"
        assert db.get_relation("r", "u1") is not None

    def test_record_turn_private(self, config, db, clock):
        u = self._updater(config, db, clock)
        turn = asyncio.run(
            u.record_turn("aiocqhttp:FriendMessage:u1", "r", "u1", "谢谢你，好开心", "不客气呀", allow_llm=False)
        )
        rel = db.get_relation("r", "u1")
        assert rel is not None
        assert rel.affinity > 35.0
        assert rel.mood > 0
        events = db.recent_events("r", "u1", limit=5)
        assert events and events[0]["kind"] == "turn"
        assert turn is not None

    def test_record_turn_group_observes(self, config, db, clock):
        u = self._updater(config, db, clock)
        asyncio.run(
            u.record_turn(
                "aiocqhttp:GroupMessage:100",
                "r",
                "u1",
                "“绷不住了” 哈哈哈哈",
                "确实",
                is_group=True,
                allow_llm=False,
            )
        )
        terms = db.list_terms("jargon", "r", scope="group", min_count=1, limit=20)
        assert any(t.term == "绷不住了" for t in terms)

    def test_record_turn_llm_mood(self, config, db, clock):
        payload = json.dumps({"mood_delta": 2, "affinity_delta": 1, "reason": "开心"})
        u = self._updater(config, db, clock, provider=FakeProvider(response=payload))
        _set(config, mood_llm_interval_messages=1)
        asyncio.run(u.record_turn("umo", "r", "u1", "今天真开心", "是呀", allow_llm=True))
        rel = db.get_relation("r", "u1")
        assert rel is not None and rel.mood > 0
        logs = db.recent_mood_logs("r", "u1", limit=5)
        assert any("开心" in (log.reason or "") for log in logs)

    def test_record_turn_input_state(self, config, db, clock):
        u = self._updater(config, db, clock)
        asyncio.run(u.record_turn("umo", "r", "u1", "在吗", "", allow_llm=False))
        st = db.get_meta("input_state:umo")
        assert isinstance(st, dict) and st.get("frames")
