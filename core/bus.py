"""轻量异步事件总线：解耦 hook 与各子系统，便于测试。"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

Handler = Callable[..., Awaitable[Any] | Any]


class EventBus:
    """按事件名订阅/发布；handler 异常只记日志，不影响主流程。"""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._tasks: set[asyncio.Task] = set()

    def on(self, name: str, handler: Handler) -> None:
        if handler not in self._handlers[name]:
            self._handlers[name].append(handler)

    def off(self, name: str, handler: Handler) -> None:
        try:
            self._handlers[name].remove(handler)
        except ValueError:
            pass

    def handlers(self, name: str) -> list[Handler]:
        return list(self._handlers.get(name, []))

    async def emit(self, name: str, **kwargs: Any) -> list[Any]:
        results: list[Any] = []
        for handler in self.handlers(name):
            try:
                res = handler(**kwargs)
                if asyncio.iscoroutine(res):
                    res = await res
                results.append(res)
            except Exception as exc:  # pragma: no cover - 防御
                logger.warning("事件 %s 处理失败: %s", name, exc)
        return results

    def emit_background(self, name: str, **kwargs: Any) -> None:
        """后台执行，不阻塞当前 hook；保留任务引用避免被 GC。"""
        try:
            task = asyncio.get_running_loop().create_task(self._safe_emit(name, **kwargs))
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _safe_emit(self, name: str, **kwargs: Any) -> None:
        try:
            await self.emit(name, **kwargs)
        except Exception as exc:  # pragma: no cover
            logger.debug("后台事件 %s 失败: %s", name, exc)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def clear(self) -> None:
        self._handlers.clear()
        self._tasks.clear()
