"""pytest 共享夹具：固定时钟、临时数据库、可注入的假 Provider / 假事件。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
PARENT = ROOT.parent
for _p in (str(PARENT), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from astrbot_plugin_humanoid_companion.core.clock import Clock  # noqa: E402
from astrbot_plugin_humanoid_companion.core.config import Config  # noqa: E402
from astrbot_plugin_humanoid_companion.core.db import Database  # noqa: E402
from astrbot_plugin_humanoid_companion.core.provider import LLMResult  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")


class FakeClock(Clock):
    """可控时钟：默认 2026-12-25（周五）10:00（上午）。"""

    def __init__(self, when: datetime | None = None) -> None:
        self.when = when or datetime(2026, 12, 25, 10, 0, tzinfo=TZ)
        super().__init__("Asia/Shanghai", now_fn=lambda: self.when)

    def advance(self, *, seconds: float = 0, minutes: float = 0, hours: float = 0, days: float = 0) -> None:
        self.when = self.when + timedelta(seconds=seconds, minutes=minutes, hours=hours, days=days)


class FakeProvider:
    """最小 Provider 替身：记录调用并返回预设响应。"""

    def __init__(self, response: str = "", fail: bool = False) -> None:
        self.response = response
        self.fail = fail
        self.calls: list[dict] = []

    async def chat(self, prompt: str, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        if self.fail:
            return LLMResult(ok=False, reason="LLM_FAILED", detail="fake failure")
        return LLMResult(ok=True, text=self.response)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def config(tmp_path) -> Config:
    return Config({"data_dir": str(tmp_path)})


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "companion.db")
    yield database
    database.close()
