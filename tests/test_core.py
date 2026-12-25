"""core 层测试：配置、时钟、文本工具、数据库。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from astrbot_plugin_humanoid_companion.core.clock import Clock, in_hour_window, window_length_hours
from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.db import Database
from astrbot_plugin_humanoid_companion.core.models import Relation
from astrbot_plugin_humanoid_companion.core.textutil import (
    clean_reply,
    contains_any,
    estimate_tokens,
    fingerprint,
    first_json_object,
    jaccard,
    looks_like_template,
    normalize,
    parse_keywords,
    safe_name,
    similarity,
    split_sentences,
    strip_actions,
    truncate,
    truncate_tokens,
)

from .conftest import TZ, FakeClock


# ---------------------------------------------------------------------- 配置
class TestConfig:
    def test_blank_defaults_fall_back_to_internal(self):
        cfg = Config({})
        assert cfg.get_int("night_start_hour") == 23
        assert cfg.get_int("night_end_hour") == 6
        assert cfg.get_bool("life_enabled") is True
        assert cfg.get_float("initial_affection") == 65.0
        assert cfg.get_str("bot_name") == ""
        assert cfg.get_str("timezone") == "Asia/Shanghai"
        assert cfg.get_list("friend_list") == []

    def test_explicit_raw_values_override_internal(self):
        cfg = Config({"night_start_hour": 22, "bot_name": "小伴", "initial_affection": 40})
        assert cfg.get_int("night_start_hour") == 22
        assert cfg.get_str("bot_name") == "小伴"
        assert cfg.get_float("initial_affection") == 40.0

    def test_non_persistent_override_can_disable_true_switch(self):
        cfg = Config({})
        assert cfg.get_bool("life_enabled") is True
        cfg.set("life_enabled", False, persist=False)
        assert cfg.get_bool("life_enabled") is False
        # 可被再次覆盖
        cfg.set("life_enabled", True, persist=False)
        assert cfg.get_bool("life_enabled") is True

    def test_persistent_set_writes_raw(self):
        raw: dict = {}
        cfg = Config(raw)
        cfg.set("night_start_hour", 21)
        assert raw["night_start_hour"] == 21
        assert cfg.get_int("night_start_hour") == 21

    def test_save_calls_raw_save_config(self):
        class Raw(dict):
            saved = 0

            def save_config(self):
                Raw.saved += 1

        raw = Raw()
        cfg = Config(raw)
        cfg.set("bot_name", "鱼")
        cfg.save()
        assert Raw.saved == 1

    def test_list_coercion_from_string_json_and_list(self):
        cfg = Config({"friend_list": "123, 456，789;000", "enemy_list": '["111","222"]', "unrestricted_list": ["333"]})
        assert cfg.get_list("friend_list") == ["123", "456", "789", "000"]
        assert cfg.get_list("enemy_list") == ["111", "222"]
        assert cfg.get_list("unrestricted_list") == ["333"]

    def test_bool_string_coercion(self):
        cfg = Config({"life_enabled": "false"})
        assert cfg.get_bool("life_enabled") is False
        cfg2 = Config({"life_enabled": "开"})
        assert cfg2.get_bool("life_enabled") is True

    def test_role_bindings(self):
        cfg = Config({"role_bindings": "111=role_a;222=role_b,333=role_c"})
        bindings = cfg.role_bindings()
        assert bindings["111"] == "role_a"
        assert bindings["222"] == "role_b"
        assert bindings["333"] == "role_c"
        assert cfg.role_for("111") == "role_a"
        assert cfg.role_for("999") == "default"
        assert cfg.role_for("999", default="r0") == "r0"
        assert cfg.role_for("999", default="r0") in ("r0", "default")

    def test_role_bindings_json_and_wildcard(self):
        cfg = Config({"role_bindings": '{"111": "r1", "*": "fallback"}'})
        assert cfg.role_for("111") == "r1"
        assert cfg.role_for("222") == "fallback"

    def test_validate_reports_bad_enum_and_range(self):
        cfg = Config({"scope_mode": "nonsense", "initial_affection": 500, "night_start_hour": 30})
        errors = cfg.validate()
        keys = {k for k, _ in errors}
        assert "scope_mode" in keys
        assert "initial_affection" in keys
        assert "night_start_hour" in keys
        assert Config({}).validate() == []

    def test_presets_apply_overrides(self):
        cfg = Config({})
        assert cfg.get_bool("schedule_enabled") is True
        cfg.apply_preset("low", persist=False)
        assert cfg.get_bool("schedule_enabled") is False
        assert cfg.get_bool("mood_use_llm_for_delta") is False
        assert cfg.get_bool("weather_enabled") is False
        cfg.apply_preset("high", persist=False)
        assert cfg.get_bool("weather_enabled") is True
        cfg.apply_preset("default", persist=False)
        assert cfg.get_bool("schedule_enabled") is True

    def test_export_import_and_reset(self):
        cfg = Config({"bot_name": "旧"})
        cfg.set("bot_name", "新", persist=False)
        exported = cfg.effective()
        assert exported["bot_name"] == "新"
        raw: dict = {}
        cfg2 = Config(raw)
        n = cfg2.import_values({"bot_name": "导入", "night_start_hour": 20, "unknown_key": 1})
        assert n == 2
        assert cfg2.get_str("bot_name") == "导入"
        assert cfg2.get_int("night_start_hour") == 20
        assert "unknown_key" not in raw
        cfg2.reset()
        assert cfg2.get_str("bot_name") == ""

    def test_unknown_key_default(self):
        cfg = Config({})
        assert cfg.get("not_a_key", "fallback") == "fallback"
        assert cfg.get_str("not_a_key") == ""

    def test_groups_cover_all_types(self):
        from astrbot_plugin_humanoid_companion.core.defaults import GROUPS, TYPES

        assert set(GROUPS) == set(TYPES)
        assert len(GROUPS) == 518
        titles = set(GROUPS.values())
        assert "A. 基础与模型" in titles
        assert "B. 角色与人设" in titles
        assert "C. 生活与状态" in titles
        assert "F. 注入与编排" in titles
        assert "G. 桥接 / 面板 / 日志" in titles


# ---------------------------------------------------------------------- 时钟
class TestClock:
    def test_in_hour_window(self):
        assert in_hour_window(23, 23, 6) is True
        assert in_hour_window(0, 23, 6) is True
        assert in_hour_window(5, 23, 6) is True
        assert in_hour_window(6, 23, 6) is False
        assert in_hour_window(12, 23, 6) is False
        assert in_hour_window(2, 2, 2) is False
        assert window_length_hours(23, 6) == 7.0
        assert window_length_hours(6, 23) == 17.0
        assert window_length_hours(2, 2) == 0.0

    def test_fixed_clock_basics(self):
        c = FakeClock(datetime(2026, 12, 25, 10, 30, tzinfo=TZ))
        assert c.hour() == 10
        assert c.minute() == 30
        assert c.today_str() == "2026-12-25"
        assert c.date_str(c.ts()) == "2026-12-25"
        assert c.day_key() == "2026-12-25"
        assert c.hour_key() == "2026-12-25-10"
        assert "周五" in c.time_text()

    def test_time_text_contains_period(self):
        c = FakeClock(datetime(2026, 12, 25, 10, 30, tzinfo=TZ))
        text = c.time_text()
        assert text.startswith("2026-12-25 周五 10:30")
        assert "上午" in text
        assert c.day_period(23) == "深夜"
        assert c.day_period(1) == "凌晨"
        assert c.day_period(7) == "早上"
        assert c.day_period(12) == "中午"
        assert c.day_period(16) == "下午"
        assert c.day_period(17) == "傍晚"
        assert c.day_period(19) == "晚上"
        assert c.day_period(22) == "晚上"

    def test_is_quiet_and_is_night(self):
        c = FakeClock(datetime(2026, 12, 25, 2, 0, tzinfo=TZ))
        assert c.is_night(23, 6) is True
        assert c.is_quiet(23, 7) is True
        c.when = datetime(2026, 12, 25, 12, 0, tzinfo=TZ)
        assert c.is_night(23, 6) is False

    def test_sleep_window(self):
        c = FakeClock(datetime(2026, 12, 25, 2, 0, tzinfo=TZ))
        start, end = c.sleep_window(23, 6, 8)
        assert end - start == 8 * 3600
        assert c.in_sleep_window(23, 6, 8) is True
        # 上限约束
        start2, end2 = c.sleep_window(23, 6, 8, max_sleep_hours=4)
        assert end2 - start2 == 4 * 3600
        # 不短于夜窗 50%
        start3, end3 = c.sleep_window(23, 6, 1)
        assert end3 - start3 >= 3.5 * 3600
        # 白天不在睡眠窗口
        c.when = datetime(2026, 12, 25, 12, 0, tzinfo=TZ)
        assert c.in_sleep_window(23, 6, 8) is False

    def test_phase_index_and_day_bounds(self):
        c = FakeClock(datetime(2026, 12, 25, 10, 0, tzinfo=TZ))
        assert c.phase_index(0) == 0
        assert c.phase_index(9) == 3
        assert c.phase_index(23) == 7
        start, end = c.local_day_bounds()
        assert end - start == 86400
        assert c.from_ts(start).strftime("%Y-%m-%d") == "2026-12-25"

    def test_as_dt_accepts_none_datetime_and_ts(self):
        c = FakeClock(datetime(2026, 12, 25, 10, 0, tzinfo=TZ))
        assert c.as_dt(0) == datetime.fromtimestamp(0, tz=c.tz)
        same = datetime(2026, 12, 25, 8, 0, tzinfo=TZ)
        assert c.as_dt(same) == same
        assert c.as_dt().hour == 10


# ---------------------------------------------------------------------- 文本工具
class TestTextUtil:
    def test_estimate_tokens_chinese_and_ascii(self):
        assert estimate_tokens("你好世界") == 4
        assert estimate_tokens("abcdefgh") == 2
        assert estimate_tokens("") == 0
        assert estimate_tokens("你好abcdefgh") == 4

    def test_truncate_and_tokens(self):
        assert truncate("你好世界", 3) == "你好…"
        assert truncate("abc", 10) == "abc"
        assert truncate_tokens("你好世界你好世界", 4) == "你好世…"
        assert truncate_tokens("abcdefgh", 2) == "abcdefgh"  # 8 个 ASCII = 2 token，不截断
        assert truncate_tokens("abcdefghi", 2) == "abcd…"
        assert truncate_tokens("", 10) == ""

    def test_fingerprint_and_similarity(self):
        assert fingerprint("a", "b") == fingerprint("a", "b")
        assert fingerprint("a") != fingerprint("b")
        assert jaccard("abcd", "abce") == 0.5
        assert jaccard("abcd", "abcd") == 1.0
        assert similarity("你好呀", "你好啊") > 0.3
        assert similarity("你好呀", "你好呀") == 1.0
        assert similarity("abc", "xyz") == 0.0
        assert normalize("你好， 世界！") == "你好世界"

    def test_strip_actions_and_clean_reply(self):
        assert strip_actions("（摸头）你好呀") == "你好呀"
        assert strip_actions("*抱抱* 晚安") == "晚安"
        assert clean_reply("  你好  ") == "你好"
        assert clean_reply('"你好"') == "你好"
        assert clean_reply("a\n\n\n\nb") == "a\n\nb"
        assert clean_reply("") == ""

    def test_split_sentences(self):
        assert split_sentences("你好。今天开心吗？") == ["你好。", "今天开心吗？"]
        assert split_sentences("") == []

    def test_contains_any_and_keywords(self):
        assert contains_any("谢谢你啦", ["谢谢", "讨厌"]) == 1
        assert contains_any("今天天气不错", ["谢谢"]) == 0
        assert parse_keywords("色色,涩涩；贴贴") == ["色色", "涩涩", "贴贴"]
        assert parse_keywords(["a", "b"]) == ["a", "b"]
        assert parse_keywords("") == []

    def test_first_json_object(self):
        assert first_json_object('前缀 {"a": 1, "b": "x}y"} 后缀') == '{"a": 1, "b": "x}y"}'
        assert first_json_object("```json\n{\"a\": 2}\n```") == '{"a": 2}'
        assert first_json_object("[1,2,3] 文本") == "[1,2,3]"
        assert first_json_object("没有 json") is None
        assert first_json_object("") is None

    def test_safe_name(self):
        assert safe_name("aiocqhttp:GroupMessage:999") == "aiocqhttp_GroupMessage_999"
        assert safe_name("") == "x"
        assert safe_name("a b/c*d", max_len=3) == "a_b"

    def test_looks_like_template(self):
        assert looks_like_template("作为一个人工智能，我无法回答") is True
        assert looks_like_template("如果你还有其他问题，欢迎继续问我") is True
        assert looks_like_template("好的，我来帮你看看") is True
        assert looks_like_template("你好呀") is False
        assert looks_like_template("") is True


# ---------------------------------------------------------------------- 数据库
class TestDatabase:
    def test_schema_and_declared_tables_exist(self, db: Database):
        names = {r[0] for r in db.connect().execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in (
            "roles",
            "users",
            "relations",
            "events",
            "mood_log",
            "schedule_slots",
            "process_log",
            "self_model",
            "goals",
            "decisions",
            "jargon",
            "style_prefs",
            "injection_log",
            "audit_log",
            "proactive_budget",
            "meta",
            # M2/M3 预留表
            "memories",
            "memory_assertions",
            "summaries",
            "core_memory_blocks",
            "persona_cards",
            "portrait",
            "open_loops",
            "proactive_ledger",
            "proactive_candidates",
            "group_state",
        ):
            assert table in names, table
        assert db.integrity_check() is True
        assert db.path.exists()

    def test_meta_roundtrip(self, db: Database):
        assert db.get_meta("missing", "def") == "def"
        db.set_meta("k1", "v1")
        assert db.get_meta("k1") == "v1"
        db.set_meta("k1", "v2")
        assert db.get_meta("k1") == "v2"
        db.delete_meta("k1")
        assert db.get_meta("k1") is None

    def test_role_ensure_and_update(self, db: Database):
        role = db.ensure_role("default")
        assert role.id == "default"
        assert db.get_role("default") is not None
        db.update_role("default", name="小鱼", persona_json='{"bot_name": "x"}')
        role = db.get_role("default")
        assert role.name == "小鱼"
        assert role.version >= 2
        assert role.persona() == {"bot_name": "x"}
        assert [r.id for r in db.list_roles()] == ["default"]

    def test_users(self, db: Database):
        db.ensure_user("aiocqhttp", "123", "阿明")
        row = db.get_user("aiocqhttp", "123")
        assert row is not None and row["nickname"] == "阿明"
        db.touch_user("aiocqhttp", "123", "")
        assert db.get_user("aiocqhttp", "123")["nickname"] == "阿明"

    def test_relation_roundtrip_and_list(self, db: Database):
        assert db.get_relation("default", "1") is None
        rel = Relation(user_id="1", affinity=70.0, mood=5.5, energy=50.0)
        db.save_relation(rel)
        got = db.get_relation("default", "1")
        assert got is not None
        assert got.affinity == 70.0 and got.mood == 5.5 and got.relation_stage
        db.save_relation(Relation(user_id="2", affinity=90.0))
        db.save_relation(Relation(user_id="3", affinity=10.0))
        ordered = [r.user_id for r in db.list_relations("default")]
        assert ordered == ["2", "1", "3"]

    def test_events_and_mood_logs(self, db: Database):
        db.add_event("default", "1", "turn", "你好", scope="private", ts=100, meta={"a": 1})
        db.add_event("default", "1", "lili_user", "旧消息", scope="private", ts=50)
        db.add_event("default", "2", "turn", "别人的", scope="group", ts=120)
        assert db.count_events("default", "1") == 2
        assert db.count_events("default", "1", kinds=["turn"]) == 1
        rows = db.recent_events("default", "1", limit=10)
        assert [r["kind"] for r in rows] == ["turn", "lili_user"]
        assert rows[0]["meta_json"] == '{"a": 1}'
        assert db.count_events("default", "2", since_ts=110) == 1

        db.add_mood_log("default", "1", 2.5, "开心", ts=100)
        db.add_mood_log("default", "1", -1.0, "低落", ts=200)
        logs = db.recent_mood_logs("default", "1", limit=10)
        assert [l.delta for l in logs] == [-1.0, 2.5]
        assert logs[0].reason == "低落"

    def test_schedule_slots_and_process(self, db: Database):
        day_start, day_end = 1000, 1000 + 86400
        slots = [
            {"start_ts": 1000, "end_ts": 4600, "activity": "睡觉", "place": "家", "status": "planned"},
            {"start_ts": 4600, "end_ts": 8200, "activity": "吃早饭", "place": "家", "status": "planned"},
        ]
        n = db.replace_schedule("default", day_start, day_end, slots)
        assert n == 2
        all_slots = db.schedule_slots("default", day_start, day_end)
        assert [s.activity for s in all_slots] == ["睡觉", "吃早饭"]
        assert db.current_slot("default", 2000).activity == "睡觉"
        assert db.next_slot("default", 2000).activity == "吃早饭"
        assert db.next_slot("default", 9999) is None
        # 替换会清空当天旧槽
        db.replace_schedule("default", day_start, day_end, [slots[1]])
        assert len(db.schedule_slots("default", day_start, day_end)) == 1

        pid = db.start_process("default", "工作", 4600)
        assert pid > 0
        cur = db.current_process("default")
        assert cur is not None and cur.activity == "工作"
        db.end_current_process("default", 5000)
        assert db.current_process("default") is None
        assert len(db.recent_processes("default", limit=10)) == 1
        db.start_process("default", "看书", 6000)
        db.start_process("default", "工作", 7000)
        db.prune_processes("default", keep=1)
        assert len(db.recent_processes("default", limit=10)) == 1

    def test_traits_goals_decisions(self, db: Database):
        db.upsert_trait("default", "user:1", "嘴硬", confidence=0.8)
        db.upsert_trait("default", "user:1", "嘴硬", confidence=0.9)
        traits = db.list_traits("default", "user:1")
        assert len(traits) == 1
        assert traits[0].trait == "嘴硬" and traits[0].confidence == 0.9
        assert traits[0].evidence_count == 2

        gid = db.add_goal("default", "今天想去看海")
        assert db.count_goals("default", "active") == 1
        db.update_goal(gid, "done")
        assert db.count_goals("default", "active") == 0
        assert [g.text for g in db.list_goals("default", status="done")] == ["今天想去看海"]

        db.add_decision("default", "回绝了朋友的邀约")
        db.add_decision("default", "决定早点睡")
        assert len(db.list_decisions("default")) == 2
        db.prune_decisions("default", max_items=1)
        assert len(db.list_decisions("default")) == 1
        assert db.list_decisions("default")[0].text == "决定早点睡"

    def test_terms_injection_audit_budget(self, db: Database):
        db.record_term("jargon", "default", "group", "yyds", meaning="永远的神")
        db.record_term("jargon", "default", "group", "yyds")
        db.record_term("jargon", "default", "group", "绝了")
        db.record_term("style_prefs", "default", "group", "小伴", meaning="口头禅")
        terms = db.list_terms("jargon", "default", scope="group")
        assert [t.term for t in terms] == ["yyds", "绝了"]
        assert terms[0].count == 2
        assert terms[0].meaning == "永远的神"
        assert [t.term for t in db.list_terms("jargon", "default", min_count=2)] == ["yyds"]
        assert db.list_terms("style_prefs", "default")[0].term == "小伴"
        with pytest.raises(ValueError):
            db.record_term("bad", "default", "group", "x")

        db.add_injection_log("aiocqhttp:GroupMessage:999", [{"name": "state"}], 42, mode="m1")
        logs = db.recent_injection_logs("aiocqhttp:GroupMessage:999", limit=5)
        assert len(logs) == 1
        assert logs[0]["tokens"] == 42
        assert '"name": "state"' in logs[0]["blocks_json"]
        assert len(db.recent_injection_logs(limit=5)) == 1

        db.add_audit("admin", "migration", "完成")
        assert db.recent_audit(limit=5)[0]["action"] == "migration"

        assert db.get_budget("u1") is None
        db.set_budget("u1", "2026-12-25-10", "2026-12-25", 3)
        row = db.get_budget("u1")
        assert row is not None and row["count"] == 3
        db.set_budget("u1", "2026-12-25-11", "2026-12-25", 5)
        assert db.get_budget("u1")["count"] == 5

    def test_stats_purge_backup_copy(self, db: Database, tmp_path):
        db.save_relation(Relation(user_id="1", affinity=50.0))
        db.add_event("default", "1", "turn", "hi", ts=100)
        stats = db.stats()
        assert stats["relations"] == 1
        assert stats["events"] == 1
        assert stats["size_bytes"] > 0
        assert db.purge_older_than(30) >= 1  # 测试事件时间戳远早于保留期
        assert db.purge_older_than(0) == 0

        dest = db.backup(tmp_path / "backup.db")
        assert dest.exists() and dest.stat().st_size > 0
        db.add_event("default", "1", "turn", "after-backup", ts=200)
        # copy_from 用备份覆盖当前库（会丢掉备份后的新事件）
        db.copy_from(dest)
        assert db.count_events("default", "1") == 0
        assert db.get_relation("default", "1").affinity == 50.0
        assert db.integrity_check() is True


def test_config_bool_false_explicit_against_true_internal():
    """AstrBot 按 schema 填充 raw 后：布尔键 raw True = 未设置/默认，raw False = 显式关闭。"""
    raw = {"enabled": True, "allow_erotic_content": True, "bot_name": ""}
    c = Config(raw)
    assert c.get_bool("enabled") is True
    assert c.is_explicit("enabled") is False
    raw["enabled"] = False
    assert c.get_bool("enabled") is False
    assert c.is_explicit("enabled") is True
    c.set("allow_erotic_content", False)
    assert c.get_bool("allow_erotic_content") is False
    assert c.is_explicit("allow_erotic_content") is True
    # 内部默认 True 的布尔项写空值不会误关闭
    c.reset()
    assert c.get_bool("enabled") is True
    assert c.get_bool("allow_erotic_content") is True
