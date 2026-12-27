"""1.0.0-beta.12 新增行为测试：高德天气 / 自定义日程 / 新默认值。"""

from __future__ import annotations

import asyncio

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.roleplay.persona import Persona
from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager
from astrbot_plugin_humanoid_companion.roleplay.weather import WeatherManager


# ---------------------------------------------------------------------- 天气（高德）
class TestWeatherAmap:
    def test_provider_resolution(self, config, db, clock):
        w = WeatherManager(config, db, clock)
        assert w.provider() == "auto"
        assert w._resolve_provider() == "wttr"  # 无 Key → wttr
        config.set("weather_api_key", "amap-key")
        assert w._resolve_provider() == "amap"  # auto + 有 Key → 高德
        config.set("weather_provider", "owm")
        assert w._resolve_provider() == "owm"
        config.set("weather_provider", "amap")
        assert w._resolve_provider() == "amap"
        config.set("weather_provider", "bogus")
        assert w.provider() == "auto"
        config.set("weather_api_key", "")
        assert w._resolve_provider() == "wttr"  # amap 无 Key 回退 wttr

    def test_source_url_and_parse_amap(self, config, db, clock):
        w = WeatherManager(config, db, clock)
        url, parser = w.source_url("amap", "350782", "k")
        assert "restapi.amap.com/v3/weather/weatherInfo" in url
        assert "city=350782" in url
        assert "extensions=base" in url
        assert "key=k" in url
        payload = {"status": "1", "lives": [{"weather": "多云", "temperature": "26", "humidity": "65"}]}
        assert parser(payload) == "多云，26°C，湿度65%"
        assert WeatherManager._parse_amap({"status": "0"}) == ""
        assert WeatherManager._parse_amap({"status": "1", "lives": []}) == ""
        assert WeatherManager._parse_amap(None) == ""

    def test_refresh_amap_uses_adcode_and_caches(self, config, db, clock):
        config.set("weather_location", "杭州")
        config.set("weather_api_key", "amap-key")
        config.set("weather_provider", "amap")
        w = WeatherManager(config, db, clock)

        calls: list[str] = []

        async def fake_adcode(session, loc, key, kwargs):
            calls.append("adcode")
            return "350782"

        async def fake_fetch(session, url, kwargs):
            calls.append(url)
            return {"status": "1", "lives": [{"weather": "晴", "temperature": "22", "humidity": "50"}]}

        w._amap_adcode = fake_adcode  # type: ignore[method-assign]
        w._fetch_json = fake_fetch  # type: ignore[method-assign]
        text = asyncio.run(w.refresh("r"))
        assert text == "晴，22°C，湿度50%"
        assert calls[0] == "adcode"
        assert "city=350782" in calls[1]
        cached = db.get_meta("weather:r")
        assert cached and cached["text"] == text
        # 冷却期内不重复请求
        assert asyncio.run(w.refresh("r")) == text
        assert len(calls) == 2


# ---------------------------------------------------------------------- 自定义日程
class TestScheduleCustomSlots:
    def test_custom_slots_parsed_and_used(self, config, db, clock):
        config.set("use_llm_schedule", False)
        config.set(
            "schedule_custom_slots",
            ["08:00-12:00 上课 | 教学楼", "12:00-13:00 吃饭", "坏行", "13:00-14:00 "],
        )
        sm = ScheduleManager(config, db, clock, Persona(config), provider=None)
        assert asyncio.run(sm.ensure_today("r")) is True
        slots = sm.today_slots("r")
        acts = [(s.activity, s.place) for s in slots]
        assert ("上课", "教学楼") in acts
        assert ("吃饭", "") in acts
        assert any(a == "休息" for a, _ in acts)
        # 空档被自动补上，时间连续覆盖 00:00-24:00
        assert slots[0].start_ts == clock.local_day_bounds()[0]
        assert slots[-1].end_ts == clock.local_day_bounds()[0] + 86400
        for a, b in zip(slots, slots[1:]):
            assert a.end_ts == b.start_ts

    def test_invalid_custom_slots_fall_back_to_template(self, config, db, clock):
        config.set("use_llm_schedule", False)
        config.set("schedule_custom_slots", ["not a slot", "25:00-26:00 x"])
        sm = ScheduleManager(config, db, clock, Persona(config), provider=None)
        assert asyncio.run(sm.ensure_today("r")) is True
        acts = [s.activity for s in sm.today_slots("r")]
        assert "上课" not in acts
        assert "睡觉" in acts  # 回退内置模板


# ---------------------------------------------------------------------- 新默认值
class TestNewDefaults:
    def test_initial_affection_and_libido(self, config):
        p = Persona(config)
        vals = p.initial_values()
        assert vals["initial_affection"] == 35.0  # 新用户从「熟悉」起步
        assert vals["initial_libido"] == 10.0  # 低于亲密候选阈值 35

    def test_persona_defaults_non_empty_and_reply_rules(self, config):
        p = Persona(config)
        assert p.system_prompt()  # 默认带人设设定（默认值来自 live 配置迁移）
        assert "【回复规则】" in p.system_prompt()

    def test_outfit_off_by_default(self, config, db, clock):
        from astrbot_plugin_humanoid_companion.roleplay.outfit import OutfitManager

        assert config.get_bool("outfit_enabled") is False
        assert OutfitManager(config, db, clock).describe("r") == ""

    def test_last_interaction_mode_removed(self, config):
        # 无效键已从配置表移除，读取只得到空串
        assert config.get_str("last_interaction_mode") == ""
        # 关联有效键仍生效
        assert config.get_int("last_interaction_threshold_minutes") == 1
