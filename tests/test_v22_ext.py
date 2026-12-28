"""1.0.0-beta.22 新增行为测试：
- 群聊流式输出关闭：on_waiting_llm_request 钩子给群聊事件设 enable_streaming=False，
  使 [SILENT]/括号内心戏能在发送前被 on_llm_response 拦截；
- 和风天气（QWeather）数据源：API Host + Key、GeoAPI 城市转经纬度、实时天气解析。
"""

from __future__ import annotations

import asyncio

from astrbot_plugin_humanoid_companion.main import HumanoidCompanionPlugin
from astrbot_plugin_humanoid_companion.roleplay.weather import WeatherManager

UID = "10001"
GUMO = "aiocqhttp:GroupMessage:999999"
UMO = f"aiocqhttp:FriendMessage:{UID}"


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


# ---------------------------------------------------------------------- 群聊流式关闭
class TestGroupStreamingHook:
    def test_group_event_disables_streaming(self, tmp_path, clock):
        plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
        plugin.clock = clock
        try:
            ev = _Ev(text="大家好", umo=GUMO, group_id="999999")
            asyncio.run(plugin.on_waiting_llm_request(ev))
            assert ev.get_extra("enable_streaming") is False
        finally:
            asyncio.run(plugin.terminate())

    def test_private_event_keeps_default_streaming(self, tmp_path, clock):
        plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
        plugin.clock = clock
        try:
            ev = _Ev(text="你好", umo=UMO, group_id="")
            asyncio.run(plugin.on_waiting_llm_request(ev))
            assert ev.get_extra("enable_streaming") is None
        finally:
            asyncio.run(plugin.terminate())

    def test_can_reenable_group_streaming(self, tmp_path, clock):
        plugin = HumanoidCompanionPlugin(
            context=None, config={"group_streaming_enabled": True}, data_dir=tmp_path
        )
        plugin.clock = clock
        try:
            ev = _Ev(text="大家好", umo=GUMO, group_id="999999")
            asyncio.run(plugin.on_waiting_llm_request(ev))
            assert ev.get_extra("enable_streaming") is None
        finally:
            asyncio.run(plugin.terminate())

    def test_disabled_plugin_does_not_touch_streaming(self, tmp_path, clock):
        plugin = HumanoidCompanionPlugin(
            context=None, config={"enabled": False}, data_dir=tmp_path
        )
        plugin.clock = clock
        try:
            ev = _Ev(text="大家好", umo=GUMO, group_id="999999")
            asyncio.run(plugin.on_waiting_llm_request(ev))
            assert ev.get_extra("enable_streaming") is None
        finally:
            asyncio.run(plugin.terminate())


# ---------------------------------------------------------------------- 和风天气
class TestWeatherQWeather:
    def test_provider_resolution(self, config, db, clock):
        w = WeatherManager(config, db, clock)
        config.set("weather_provider", "qweather")
        assert w.provider() == "qweather"
        # 缺 key / host 时回退 wttr
        assert w._resolve_provider() == "wttr"
        config.set("weather_api_key", "qk")
        assert w._resolve_provider() == "wttr"  # 还缺 host
        config.set("weather_api_host", "https://abc123.qweatherapi.com/")
        assert w.api_host() == "abc123.qweatherapi.com"
        assert w._resolve_provider() == "qweather"

    def test_api_host_normalized(self, config, db, clock):
        w = WeatherManager(config, db, clock)
        config.set("weather_api_host", "abc.qweatherapi.com")
        assert w.api_host() == "abc.qweatherapi.com"
        config.set("weather_api_host", "https://abc.qweatherapi.com")
        assert w.api_host() == "abc.qweatherapi.com"

    def test_parse_coord(self):
        assert WeatherManager._parse_coord("116.41,39.92") == (39.92, 116.41)
        assert WeatherManager._parse_coord("39.92,116.41") == (39.92, 116.41)
        assert WeatherManager._parse_coord("abc") is None
        assert WeatherManager._parse_coord("200,39") is None
        assert WeatherManager._parse_coord("") is None

    def test_parse_qweather(self):
        payload = {
            "condition": {"text": "少云", "code": "102"},
            "temperature": {"value": 31.71, "unit": "°C"},
            "feelsLike": {"value": 33.64, "unit": "°C"},
            "humidity": 0.69,
        }
        assert WeatherManager._parse_qweather(payload) == "少云，32°C，体感34°C，湿度69%"
        # 体感与温度相同则省略
        same = {
            "condition": {"text": "晴"},
            "temperature": {"value": 20},
            "feelsLike": {"value": 20},
            "humidity": 1,
        }
        assert WeatherManager._parse_qweather(same) == "晴，20°C，湿度100%"
        # 已是百分数则不再 ×100
        pct = {"condition": {"text": "雨"}, "temperature": {"value": 12}, "humidity": 85}
        assert WeatherManager._parse_qweather(pct) == "雨，12°C，湿度85%"
        assert WeatherManager._parse_qweather(None) == ""
        assert WeatherManager._parse_qweather({}) == ""

    def test_qweather_geo_lookup_and_cache(self, config, db, clock):
        config.set("weather_provider", "qweather")
        config.set("weather_api_key", "qk")
        config.set("weather_api_host", "abc.qweatherapi.com")
        w = WeatherManager(config, db, clock)

        calls: list[tuple[str, dict]] = []

        async def fake_fetch(session, url, kwargs):
            calls.append((url, kwargs))
            return {
                "code": "200",
                "location": [{"name": "杭州", "id": "101210101", "lat": "30.29", "lon": "120.16"}],
            }

        w._fetch_json = fake_fetch  # type: ignore[method-assign]
        geo = asyncio.run(w._qweather_geo(None, "杭州", "qk", {}))
        assert geo == (30.29, 120.16)
        assert calls[0][0] == "https://abc.qweatherapi.com/geo/v2/city/lookup?location=%E6%9D%AD%E5%B7%9E&number=1&lang=zh"
        assert calls[0][1]["headers"] == {"X-QW-Api-Key": "qk"}
        assert db.get_meta("weather_qgeo:杭州") == {"lat": 30.29, "lon": 120.16}
        # 命中缓存不再请求
        assert asyncio.run(w._qweather_geo(None, "杭州", "qk", {})) == (30.29, 120.16)
        assert len(calls) == 1

    def test_refresh_qweather_full_flow(self, config, db, clock):
        config.set("weather_provider", "qweather")
        config.set("weather_api_key", "qk")
        config.set("weather_api_host", "abc.qweatherapi.com")
        config.set("weather_location", "杭州")
        w = WeatherManager(config, db, clock)

        calls: list[tuple[str, dict]] = []

        async def fake_fetch(session, url, kwargs):
            calls.append((url, kwargs))
            if "/geo/v2/city/lookup" in url:
                return {
                    "code": "200",
                    "location": [{"name": "杭州", "lat": "30.29", "lon": "120.16"}],
                }
            return {
                "condition": {"text": "晴"},
                "temperature": {"value": 22},
                "feelsLike": {"value": 24},
                "humidity": 0.5,
            }

        w._fetch_json = fake_fetch  # type: ignore[method-assign]
        text = asyncio.run(w.refresh("r"))
        assert text == "晴，22°C，体感24°C，湿度50%"
        assert len(calls) == 2
        assert "/weather/v1/current/30.29/120.16" in calls[1][0]
        assert calls[1][1]["headers"] == {"X-QW-Api-Key": "qk"}
        cached = db.get_meta("weather:r")
        assert cached and cached["text"] == text
        # 刷新间隔内不再请求
        assert asyncio.run(w.refresh("r")) == text
        assert len(calls) == 2

    def test_qweather_direct_coord_skips_geo(self, config, db, clock):
        config.set("weather_provider", "qweather")
        config.set("weather_api_key", "qk")
        config.set("weather_api_host", "abc.qweatherapi.com")
        config.set("weather_location", "120.16,30.29")
        w = WeatherManager(config, db, clock)

        seen: list[str] = []

        async def fake_fetch(session, url, kwargs):
            seen.append(url)
            return {"condition": {"text": "多云"}, "temperature": {"value": 18}}

        w._fetch_json = fake_fetch  # type: ignore[method-assign]
        text = asyncio.run(w.refresh("r"))
        assert text == "多云，18°C"
        assert len(seen) == 1
        assert "/weather/v1/current/30.29/120.16" in seen[0]
