"""天气：可选外部接口（wttr.in），带缓存与超时；失败静默。"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
from typing import Any

from ..core.config import Config
from ..core.db import Database

logger = logging.getLogger("astrbot_plugin_humanoid_companion")


class WeatherManager:
    """天气信息（可选）。不配置 weather_location 时只使用 city/时区，不发起网络请求。"""

    def __init__(self, config: Config, db: Database, clock: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock

    def location(self) -> str:
        loc = self.config.get_str("weather_location").strip()
        if loc:
            return loc
        return self.config.get_str("city").strip()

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

    async def refresh(self, role_id: str, now: int | None = None) -> str:
        """调用 wttr.in 获取当前天气；失败保留旧缓存并返回空。"""
        if not self.should_refresh(role_id, now):
            return self.text(role_id)
        loc = self.location()
        if not loc:
            return ""
        ts = int(now if now is not None else self.clock.ts())
        url = "https://wttr.in/" + urllib.parse.quote(loc) + "?format=j1&lang=zh"
        timeout = 8.0
        proxy = self.config.get_str("weather_proxy").strip()
        try:
            import asyncio

            import aiohttp

            kwargs: dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=timeout)}
            if proxy:
                kwargs["proxy"] = proxy
            async with aiohttp.ClientSession() as session:
                async with session.get(url, **kwargs) as resp:
                    if resp.status != 200:
                        logger.debug("天气接口返回 %s", resp.status)
                        return self.text(role_id)
                    payload = await resp.json(content_type=None)
            text = self._parse(payload)
            if text:
                self.db.set_meta(f"weather:{role_id}", {"text": text, "ts": ts, "location": loc})
                return text
        except ImportError:
            logger.debug("aiohttp 不可用，跳过天气")
        except Exception as exc:
            logger.debug("天气获取失败: %s", exc)
        return self.text(role_id)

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

    async def tick(self, role_id: str) -> None:
        try:
            await self.refresh(role_id)
        except Exception:
            pass
