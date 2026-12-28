"""天气：可选外部接口（wttr.in / 高德 / OpenWeatherMap / 和风天气），带缓存与超时；失败静默。

和风天气（QWeather）使用新版个人 API Host（`https://{host}/weather/v1/current/{lat}/{lon}`），
需要同时配置 `weather_provider=qweather`、`weather_api_key`（API KEY）与
`weather_api_host`（控制台分配的 API Host，如 `abcxyz.qweatherapi.com`）。
城市名会先经 GeoAPI `/geo/v2/city/lookup` 转成经纬度并缓存。

P1-7：`weather_affects_body` 让天气真正影响身体——
- `effect()` 把缓存的天气文本归类为 rain/snow/cold/hot/sunny，给出精力消耗倍率、
  精力折扣与一句体感提示；
- 雨天/雪天/冷天/热天消耗更快、显示的精力更低，冷天提示加衣（由 BodyManager 使用）。
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Any

from ..core.config import Config
from ..core.db import Database

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

# 天气类型 → 对身体的影响参数
# energy_factor: 每轮精力消耗倍率（>1 消耗更快 = 恢复更慢）
# energy_penalty: 显示精力时扣掉的数值（体感上的“沉/乏”）
# social_factor: 社交意愿消耗倍率
# line: 注入到身体块的一句体感提示
# advice: 附加在提示后的生活化提醒（可空）
WEATHER_EFFECTS: dict[str, dict[str, Any]] = {
    "rain": {
        "label": "雨",
        "energy_factor": 1.25,
        "energy_penalty": 6.0,
        "social_factor": 1.1,
        "line": "今天在下雨，身体有点发沉，精力恢复得慢一些。",
        "advice": "出门记得带伞。",
    },
    "snow": {
        "label": "雪",
        "energy_factor": 1.3,
        "energy_penalty": 8.0,
        "social_factor": 1.15,
        "line": "外面下雪了，冷得手脚发凉，更想窝在屋里。",
        "advice": "出门要穿厚一点。",
    },
    "cold": {
        "label": "冷",
        "energy_factor": 1.2,
        "energy_penalty": 5.0,
        "social_factor": 1.05,
        "line": "天有点冷，身体懒得动，精力恢复得慢一些。",
        "advice": "记得多穿点，别着凉。",
    },
    "hot": {
        "label": "热",
        "energy_factor": 1.15,
        "energy_penalty": 4.0,
        "social_factor": 0.95,
        "line": "天气挺热的，容易没精神，有点懒洋洋的。",
        "advice": "记得多喝水。",
    },
    "sunny": {
        "label": "晴",
        "energy_factor": 0.9,
        "energy_penalty": -3.0,
        "social_factor": 0.95,
        "line": "天气不错，晒了太阳，精神好了一些。",
        "advice": "",
    },
}

_NEUTRAL: dict[str, Any] = {
    "kind": "",
    "label": "",
    "energy_factor": 1.0,
    "energy_penalty": 0.0,
    "social_factor": 1.0,
    "line": "",
    "advice": "",
    "temp": None,
}

_TEMP_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*°")


def kind_of(text: str) -> str:
    """把天气文本归类为 rain/snow/cold/hot/sunny；认不出返回 ""。"""
    t = str(text or "")
    if not t.strip():
        return ""
    if any(w in t for w in ("雨", "雷", "阵雨", "暴雨")):
        return "rain"
    if any(w in t for w in ("雪", "冰雹", "结冰")):
        return "snow"
    temp: float | None = None
    m = _TEMP_RE.search(t)
    if m:
        try:
            temp = float(m.group(1))
        except ValueError:
            temp = None
    if temp is not None and temp >= 30:
        return "hot"
    if temp is not None and temp <= 5:
        return "cold"
    if any(w in t for w in ("热", "闷", "高温")):
        return "hot"
    if any(w in t for w in ("冷", "寒", "低温")):
        return "cold"
    if "晴" in t:
        return "sunny"
    return ""


def effect_for_text(text: str) -> dict[str, Any]:
    """由天气文本推导对身体的影响参数（纯函数，便于测试）。"""
    kind = kind_of(text)
    if not kind:
        out = dict(_NEUTRAL)
        m = _TEMP_RE.search(str(text or ""))
        if m:
            try:
                out["temp"] = float(m.group(1))
            except ValueError:
                pass
        return out
    base = WEATHER_EFFECTS[kind]
    out = dict(base)
    out["kind"] = kind
    m = _TEMP_RE.search(str(text or ""))
    if m:
        try:
            out["temp"] = float(m.group(1))
        except ValueError:
            pass
    else:
        out["temp"] = None
    return out


class WeatherManager:
    """天气信息（可选）。不配置 weather_location / city 时只使用缓存，不发起网络请求。"""

    def __init__(self, config: Config, db: Database, clock: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    def location(self) -> str:
        loc = self.config.get_str("weather_location").strip()
        if loc:
            return loc
        return self.config.get_str("city").strip()

    def api_key(self) -> str:
        return self.config.get_str("weather_api_key").strip()

    def api_host(self) -> str:
        """和风天气 API Host（去掉协议与结尾斜杠）。"""
        host = self.config.get_str("weather_api_host").strip()
        if not host:
            return ""
        if "://" in host:
            parsed = urllib.parse.urlparse(host)
            host = parsed.netloc or host
        return host.rstrip("/")

    def provider(self) -> str:
        """天气数据源：auto / amap / owm / wttr / qweather。"""
        prov = (self.config.get_str("weather_provider") or "auto").strip().lower()
        if prov not in ("auto", "amap", "owm", "wttr", "qweather"):
            prov = "auto"
        return prov

    def _resolve_provider(self) -> str:
        """auto：填了 Key 用高德（amap），否则 wttr；amap/owm 无 Key 时回退 wttr。"""
        prov = self.provider()
        has_key = bool(self.api_key())
        if prov == "auto":
            return "amap" if has_key else "wttr"
        if prov == "qweather":
            return "qweather" if (has_key and self.api_host()) else "wttr"
        if prov in ("amap", "owm") and not has_key:
            return "wttr"
        return prov

    def cached(self, role_id: str) -> dict[str, Any]:
        raw = self.db.get_meta(f"weather:{role_id}")
        if isinstance(raw, dict):
            return raw
        return {}

    def text(self, role_id: str) -> str:
        if not self.config.get_bool("weather_enabled", True):
            return ""
        data = self.cached(role_id)
        return str(data.get("text", "") or "")

    def should_refresh(self, role_id: str, now: int | None = None) -> bool:
        if not self.config.get_bool("weather_enabled", True):
            return False
        if not self.location():
            return False
        ts = int(now if now is not None else self.clock.ts())
        data = self.cached(role_id)
        last = int(data.get("ts", 0) or 0)
        interval = max(5, self.config.get_int("weather_refresh_minutes", 60)) * 60
        return ts - last >= interval

    # ------------------------------------------------------------------ 对身体的影响（P1-7）
    def effect(self, role_id: str, now: int | None = None) -> dict[str, Any]:
        """当前天气对身体的体感/消耗影响；未启用或天气未知时返回中性值。"""
        out = dict(_NEUTRAL)
        if not self.config.get_bool("weather_enabled", True):
            return out
        txt = self.text(role_id)
        if not txt:
            return out
        eff = effect_for_text(txt)
        if not self.config.get_bool("weather_affects_body", True):
            # 只保留类型/温度，影响归零
            eff["energy_factor"] = 1.0
            eff["energy_penalty"] = 0.0
            eff["social_factor"] = 1.0
            eff["line"] = ""
            eff["advice"] = ""
        out.update(eff)
        return out

    def body_line(self, role_id: str, now: int | None = None) -> str:
        """供身体块追加的一句体感提示（含加衣/带伞提醒）。"""
        eff = self.effect(role_id, now)
        line = str(eff.get("line", "") or "")
        advice = str(eff.get("advice", "") or "")
        if line and advice:
            return line + advice
        return line

    # ------------------------------------------------------------------ 拉取
    def source_url(self, prov: str, loc: str, key: str) -> tuple[str, Any]:
        """返回 (url, parser)。amap/qweather 需要两次请求，由各自的 _refresh_* 处理。"""
        if prov == "owm":
            url = (
                "https://api.openweathermap.org/data/2.5/weather?q="
                + urllib.parse.quote(loc)
                + "&appid="
                + urllib.parse.quote(key)
                + "&units=metric&lang=zh_cn"
            )
            return url, self._parse_owm
        if prov == "amap":
            url = (
                "https://restapi.amap.com/v3/weather/weatherInfo?city="
                + urllib.parse.quote(loc)
                + "&key="
                + urllib.parse.quote(key)
                + "&extensions=base"
            )
            return url, self._parse_amap
        if prov == "qweather":
            host = self.api_host()
            if host:
                base = host if "://" in host else f"https://{host}"
                return f"{base}/weather/v1/current/{loc}", self._parse_qweather
            return "", self._parse_qweather
        url = "https://wttr.in/" + urllib.parse.quote(loc) + "?format=j1&lang=zh"
        return url, self._parse

    async def refresh(self, role_id: str, now: int | None = None) -> str:
        """获取当前天气。数据源由 weather_provider 决定（auto：有 Key 用高德，否则 wttr.in）。

        高德（amap）会先用 geocode 把城市名转成 adcode；失败保留旧缓存并返回旧文本。
        """
        if not self.should_refresh(role_id, now):
            return self.text(role_id)
        loc = self.location()
        if not loc:
            return ""
        ts = int(now if now is not None else self.clock.ts())
        timeout = 8.0
        proxy = self.config.get_str("weather_proxy").strip()
        key = self.api_key()
        prov = self._resolve_provider()
        try:
            import aiohttp
        except ImportError:
            logger.debug("aiohttp 不可用，跳过天气")
            return self.text(role_id)
        kwargs: dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=timeout)}
        if proxy:
            kwargs["proxy"] = proxy
        try:
            async with aiohttp.ClientSession() as session:
                if prov == "amap":
                    text = await self._refresh_amap(session, loc, key, kwargs)
                elif prov == "qweather":
                    text = await self._refresh_qweather(session, loc, key, kwargs)
                else:
                    url, parser = self.source_url(prov, loc, key)
                    payload = await self._fetch_json(session, url, kwargs)
                    text = parser(payload) if payload is not None else ""
            if text:
                self.db.set_meta(f"weather:{role_id}", {"text": text, "ts": ts, "location": loc})
                return text
        except Exception as exc:
            logger.debug("天气获取失败: %s", exc)
        return self.text(role_id)

    @staticmethod
    async def _fetch_json(session: Any, url: str, kwargs: dict[str, Any]) -> Any:
        async with session.get(url, **kwargs) as resp:
            if resp.status != 200:
                logger.debug("天气接口返回 %s", resp.status)
                return None
            return await resp.json(content_type=None)

    # ------------------------------------------------------------------ 和风天气（QWeather）
    @staticmethod
    def _parse_coord(loc: str) -> tuple[float, float] | None:
        """解析 "经度,纬度"（或 "纬度,经度"，按 |值|>90 自动判断）。"""
        parts = [p.strip() for p in str(loc or "").split(",")]
        if len(parts) != 2:
            return None
        try:
            a, b = float(parts[0]), float(parts[1])
        except ValueError:
            return None
        if abs(a) > 90 and abs(b) <= 90:
            lon, lat = a, b
        elif abs(b) > 90 and abs(a) <= 90:
            lat, lon = a, b
        else:
            lon, lat = a, b  # 按和风文档默认顺序：经度,纬度
        if abs(lat) > 90 or abs(lon) > 180:
            return None
        return lat, lon

    async def _qweather_geo(
        self, session: Any, loc: str, key: str, kwargs: dict[str, Any]
    ) -> tuple[float, float] | None:
        """和风 GeoAPI：城市名 / LocationID / 经纬度 → (纬度, 经度)，结果缓存到 meta。"""
        coord = self._parse_coord(loc)
        if coord is not None:
            return coord
        cache_key = f"weather_qgeo:{loc}"
        cached = self.db.get_meta(cache_key)
        if isinstance(cached, dict) and cached.get("lat") is not None and cached.get("lon") is not None:
            try:
                return float(cached["lat"]), float(cached["lon"])
            except (TypeError, ValueError):
                pass
        host = self.api_host()
        if not host:
            return None
        base = host if "://" in host else f"https://{host}"
        url = f"{base}/geo/v2/city/lookup?location={urllib.parse.quote(loc)}&number=1&lang=zh"
        kw = dict(kwargs)
        kw["headers"] = {"X-QW-Api-Key": key}
        payload = await self._fetch_json(session, url, kw)
        if not isinstance(payload, dict) or str(payload.get("code", "")) != "200":
            return None
        locations = payload.get("location") or []
        if not locations or not isinstance(locations[0], dict):
            return None
        try:
            lat = float(locations[0].get("lat"))
            lon = float(locations[0].get("lon"))
        except (TypeError, ValueError):
            return None
        self.db.set_meta(cache_key, {"lat": lat, "lon": lon})
        return lat, lon

    async def _refresh_qweather(self, session: Any, loc: str, key: str, kwargs: dict[str, Any]) -> str:
        host = self.api_host()
        if not host or not key:
            return ""
        geo = await self._qweather_geo(session, loc, key, kwargs)
        if geo is None:
            return ""
        lat, lon = geo
        base = host if "://" in host else f"https://{host}"
        url = f"{base}/weather/v1/current/{lat:.2f}/{lon:.2f}?lang=zh"
        kw = dict(kwargs)
        kw["headers"] = {"X-QW-Api-Key": key}
        payload = await self._fetch_json(session, url, kw)
        if payload is None:
            return ""
        return self._parse_qweather(payload)

    @staticmethod
    def _parse_qweather(payload: Any) -> str:
        """解析和风天气新版实时天气负载（/weather/v1/current）。"""
        try:
            if not isinstance(payload, dict):
                return ""
            condition = payload.get("condition") or {}
            desc = str(condition.get("text", "") or "").strip()
            temp = (payload.get("temperature") or {}).get("value", "")
            feels = (payload.get("feelsLike") or {}).get("value", "")
            humidity = payload.get("humidity", "")
            bits: list[str] = []
            if desc:
                bits.append(desc)
            if temp != "" and temp is not None:
                try:
                    bits.append(f"{round(float(temp))}°C")
                except (TypeError, ValueError):
                    pass
            if feels != "" and feels is not None:
                try:
                    t_val = round(float(temp)) if temp not in ("", None) else None
                    f_val = round(float(feels))
                    if t_val is None or f_val != t_val:
                        bits.append(f"体感{f_val}°C")
                except (TypeError, ValueError):
                    pass
            if humidity != "" and humidity is not None:
                try:
                    # 新版接口湿度是 0~1 小数，换算成百分比
                    pct = float(humidity)
                    if 0 <= pct <= 1:
                        pct *= 100
                    bits.append(f"湿度{round(pct)}%")
                except (TypeError, ValueError):
                    pass
            return "，".join(bits)
        except Exception:
            return ""

    async def _amap_adcode(self, session: Any, loc: str, key: str, kwargs: dict[str, Any]) -> str:
        """高德 geocode：城市名 → adcode（缓存到 meta；失败返回 ""）。"""
        cache_key = f"weather_adcode:{loc}"
        cached = str(self.db.get_meta(cache_key, "") or "").strip()
        if cached:
            return cached
        url = (
            "https://restapi.amap.com/v3/geocode/geo?address="
            + urllib.parse.quote(loc)
            + "&key="
            + urllib.parse.quote(key)
        )
        payload = await self._fetch_json(session, url, kwargs)
        if not isinstance(payload, dict) or str(payload.get("status", "")) != "1":
            return ""
        geocodes = payload.get("geocodes") or []
        if not geocodes or not isinstance(geocodes[0], dict):
            return ""
        adcode = str(geocodes[0].get("adcode", "") or "").strip()
        if adcode:
            self.db.set_meta(cache_key, adcode)
        return adcode

    async def _refresh_amap(self, session: Any, loc: str, key: str, kwargs: dict[str, Any]) -> str:
        adcode = await self._amap_adcode(session, loc, key, kwargs)
        city = adcode or loc
        url, parser = self.source_url("amap", city, key)
        payload = await self._fetch_json(session, url, kwargs)
        if payload is None:
            return ""
        return parser(payload)

    @staticmethod
    def _parse(payload: Any) -> str:
        try:
            current = (payload.get("current_condition") or [{}])[0]
            desc_list = current.get("lang_zh") or current.get("weatherDesc") or []
            desc = ""
            if desc_list:
                desc = str(desc_list[0].get("value", "") or "")
            temp = current.get("temp_C", "")
            feels = current.get("FeelsLikeC", "")
            humidity = current.get("humidity", "")
            bits: list[str] = []
            if desc:
                bits.append(desc)
            if temp != "":
                bits.append(f"{temp}°C")
            if feels != "" and feels != temp:
                bits.append(f"体感{feels}°C")
            if humidity != "":
                bits.append(f"湿度{humidity}%")
            return "，".join(bits)
        except Exception:
            return ""

    @staticmethod
    def _parse_amap(payload: Any) -> str:
        """解析高德天气（extensions=base）负载。"""
        try:
            if not isinstance(payload, dict) or str(payload.get("status", "")) != "1":
                return ""
            lives = payload.get("lives") or []
            if not lives or not isinstance(lives[0], dict):
                return ""
            live = lives[0]
            desc = str(live.get("weather", "") or "").strip()
            temp = str(live.get("temperature", "") or "").strip()
            humidity = str(live.get("humidity", "") or "").strip()
            bits: list[str] = []
            if desc:
                bits.append(desc)
            if temp != "":
                bits.append(f"{temp}°C")
            if humidity != "":
                bits.append(f"湿度{humidity}%")
            return "，".join(bits)
        except Exception:
            return ""

    @staticmethod
    def _parse_owm(payload: Any) -> str:
        """解析 OpenWeatherMap current weather 负载。"""
        try:
            if not isinstance(payload, dict):
                return ""
            weather = (payload.get("weather") or [{}])[0]
            desc = str(weather.get("description", "") or "")
            main = payload.get("main") or {}
            temp = main.get("temp", "")
            feels = main.get("feels_like", "")
            humidity = main.get("humidity", "")
            bits: list[str] = []
            if desc:
                bits.append(desc)
            if temp != "":
                try:
                    bits.append(f"{round(float(temp))}°C")
                except (TypeError, ValueError):
                    pass
            if feels != "" and feels != temp:
                try:
                    bits.append(f"体感{round(float(feels))}°C")
                except (TypeError, ValueError):
                    pass
            if humidity != "":
                bits.append(f"湿度{humidity}%")
            return "，".join(bits)
        except Exception:
            return ""

    async def tick(self, role_id: str) -> None:
        try:
            await self.refresh(role_id)
        except Exception:
            pass
