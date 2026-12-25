"""AstrBot 拟人陪伴插件（M1：角色扮演 + 生活状态 + 状态注入 + lili_state 迁移）。

钩子：
- event_message_type(ALL)  被动观察群聊表达与输入状态
- on_llm_request          稳定块（角色卡）→ system_prompt；动态块 → extra_user_content_parts（临时）
- on_llm_response         回合结算：关系/情绪/精力规则更新、情绪 LLM 批处理、事件记录
- 命令 /companion（别名 /伴侣）

所有钩子 fail-open：任何异常都只记录日志，不阻断正常对话。
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

PLUGIN_NAME = "astrbot_plugin_humanoid_companion"
logger = logging.getLogger(PLUGIN_NAME)

try:  # 真实 AstrBot 环境
    from astrbot.api import AstrBotConfig, logger as _ab_logger  # type: ignore
    from astrbot.api.event import AstrMessageEvent, filter  # type: ignore
    from astrbot.api.star import Context, Star, StarTools  # type: ignore
    from astrbot.core.star.filter.command import GreedyStr  # type: ignore

    logger = _ab_logger
    _HAS_ASTRBOT = True
except Exception:  # 独立测试环境：提供最小桩
    _HAS_ASTRBOT = False
    AstrBotConfig = dict  # type: ignore
    Context = object  # type: ignore
    Star = object  # type: ignore
    AstrMessageEvent = Any  # type: ignore
    GreedyStr = str  # type: ignore

    class StarTools:  # type: ignore
        @classmethod
        def get_data_dir(cls, plugin_name: str | None = None) -> Path:
            return Path("data/plugin_data") / (plugin_name or PLUGIN_NAME)

    class _FilterStub:  # type: ignore
        EventMessageType = type("EventMessageType", (), {"ALL": 0})

        @staticmethod
        def event_message_type(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def on_llm_request(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def on_llm_response(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def command(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

    filter = _FilterStub()  # type: ignore

import sys

# 相对导入：AstrBot 以包方式加载 data/plugins/astrbot_plugin_humanoid_companion/main.py
try:
    from .commands import CompanionCommands
    from .core.clock import Clock
    from .core.config import Config
    from .core.db import Database
    from .core.provider import Provider
    from .inject.builder import InjectBuilder, InjectContext
    from .migrations.lili_import import LiliImporter
    from .roleplay.body import BodyManager
    from .roleplay.group_style import GroupStyleManager
    from .roleplay.input_state import InputStateManager
    from .roleplay.master import MasterManager
    from .roleplay.mood import MoodManager
    from .roleplay.persona import Persona
    from .roleplay.psyche import PsycheManager
    from .roleplay.schedule import ScheduleManager
    from .roleplay.state import StateManager
    from .roleplay.updater import Updater
    from .roleplay.weather import WeatherManager
except ImportError:  # 以顶层模块方式导入（单测直接 import main）
    _root = str(Path(__file__).resolve().parent.parent)
    if _root not in sys.path:
        sys.path.insert(0, _root)
    _pkg = "astrbot_plugin_humanoid_companion"
    from astrbot_plugin_humanoid_companion.commands import CompanionCommands  # type: ignore
    from astrbot_plugin_humanoid_companion.core.clock import Clock  # type: ignore
    from astrbot_plugin_humanoid_companion.core.config import Config  # type: ignore
    from astrbot_plugin_humanoid_companion.core.db import Database  # type: ignore
    from astrbot_plugin_humanoid_companion.core.provider import Provider  # type: ignore
    from astrbot_plugin_humanoid_companion.inject.builder import InjectBuilder, InjectContext  # type: ignore
    from astrbot_plugin_humanoid_companion.migrations.lili_import import LiliImporter  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.body import BodyManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.group_style import GroupStyleManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.input_state import InputStateManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.master import MasterManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.mood import MoodManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.persona import Persona  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.psyche import PsycheManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.schedule import ScheduleManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.state import StateManager  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.updater import Updater  # type: ignore
    from astrbot_plugin_humanoid_companion.roleplay.weather import WeatherManager  # type: ignore


# ---------------------------------------------------------------------- 工具
def _sender_id(event: Any) -> str:
    fn = getattr(event, "get_sender_id", None)
    if callable(fn):
        try:
            val = fn()
            if val:
                return str(val)
        except Exception:
            pass
    try:
        return str(event.message_obj.sender.user_id)
    except Exception:
        return ""


def _umo(event: Any) -> str:
    try:
        return str(event.unified_msg_origin)
    except Exception:
        return ""


def _is_group(event: Any) -> bool:
    try:
        if event.get_group_id():
            return True
    except Exception:
        pass
    return "GroupMessage" in _umo(event)


def _user_text(event: Any) -> str:
    for attr in ("message_str",):
        val = getattr(event, attr, None)
        if val:
            return str(val)
    fn = getattr(event, "get_message_str", None)
    if callable(fn):
        try:
            return str(fn() or "")
        except Exception:
            pass
    return ""


def _extra(event: Any, key: str, default: Any = None) -> Any:
    fn = getattr(event, "get_extra", None)
    if callable(fn):
        try:
            val = fn(key)
            return default if val is None else val
        except TypeError:
            try:
                return fn(key, default)
            except Exception:
                return default
        except Exception:
            return default
    return default


def _set_extra(event: Any, key: str, value: Any) -> None:
    fn = getattr(event, "set_extra", None)
    if callable(fn):
        try:
            fn(key, value)
        except Exception:
            pass


def _response_text(resp: Any) -> str:
    if resp is None:
        return ""
    try:
        chain = getattr(resp, "result_chain", None)
        if chain is not None:
            text = chain.get_plain_text()
            if text:
                return str(text)
    except Exception:
        pass
    try:
        return str(getattr(resp, "completion_text", "") or "")
    except Exception:
        return ""


class HumanoidCompanionPlugin(Star):
    """拟人陪伴插件主类。"""

    def __init__(self, context: Any = None, config: Any = None, **kwargs: Any) -> None:
        try:
            super().__init__(context, config)  # type: ignore[arg-type]
        except Exception:
            try:
                super().__init__(context)
            except Exception:
                pass
        self.context = context
        self._astrbot_config = config
        self._error = ""
        self._tasks: set[asyncio.Task] = set()
        self._ready = False

        # 允许测试注入 data_dir
        data_root = kwargs.get("data_dir")
        try:
            if data_root is None:
                data_root = StarTools.get_data_dir(PLUGIN_NAME)
            self.data_dir = Path(data_root)
        except Exception:
            self.data_dir = Path("data/plugin_data") / PLUGIN_NAME
        self.data_dir.mkdir(parents=True, exist_ok=True)

        try:
            self._build(config)
            self._ready = True
            logger.info("[%s] 已加载（M1）：数据目录 %s", PLUGIN_NAME, self.data_dir)
        except Exception as exc:  # 初始化失败不抛出，插件保持可查看错误
            self._error = f"{type(exc).__name__}: {exc}"
            logger.error("[%s] 初始化失败：%s", PLUGIN_NAME, self._error, exc_info=True)
            # 构造最小可用占位，避免命令与钩子访问属性时报错
            self.config = Config(config)
            self.clock = Clock("Asia/Shanghai")
            self.db = None  # type: ignore[assignment]
            self.persona = Persona(self.config)
            self.provider = Provider(self.config, None, context)
            self.commands = CompanionCommands(self)

    # ------------------------------------------------------------------ 组装
    def _build(self, config: Any) -> None:
        self.config = Config(config)
        tz = self.config.get_str("timezone", "Asia/Shanghai") or "Asia/Shanghai"
        self.clock = Clock(tz)
        self.db = Database(self.data_dir / "companion.db")
        self.persona = Persona(self.config)
        self.provider = Provider(self.config, self.db, self.context)

        self.state = StateManager(self.config, self.db, self.clock)
        self.mood = MoodManager(self.config, self.db, self.clock, self.provider)
        self.weather = WeatherManager(self.config, self.db, self.clock)
        self.body = BodyManager(self.config, self.db, self.clock, self.weather)
        self.schedule = ScheduleManager(self.config, self.db, self.clock, self.persona, self.provider)
        self.psyche = PsycheManager(self.config, self.db, self.clock, self.persona, self.provider)
        self.master = MasterManager(self.config, self.db, self.clock, self.persona)
        self.group_style = GroupStyleManager(self.config, self.db, self.clock)
        self.input_state = InputStateManager(self.config, self.db, self.clock)

        self.updater = Updater(
            self.config,
            self.db,
            self.clock,
            self.persona,
            self.state,
            self.mood,
            self.body,
            self.schedule,
            self.psyche,
            self.master,
            self.group_style,
            self.input_state,
            self.provider,
        )
        self.builder = InjectBuilder(
            self.config,
            self.db,
            self.clock,
            self.persona,
            self.state,
            self.mood,
            self.body,
            self.schedule,
            self.psyche,
            self.master,
            self.group_style,
            self.input_state,
        )
        self.importer = LiliImporter(self.config, self.db, self.clock, data_root=self._data_root_for_migration())
        self.commands = CompanionCommands(self)

    def _data_root_for_migration(self) -> Path | None:
        """推断 AstrBot 的 data 目录（本插件数据目录的上一级）。"""
        try:
            if self.data_dir.name == PLUGIN_NAME and self.data_dir.parent.name == "plugin_data":
                return self.data_dir.parent.parent
        except Exception:
            pass
        return None

    def reload_persona(self) -> None:
        """配置变更后刷新角色与相关组件（Persona 读取 Config 实时值，重复赋值无害）。"""
        try:
            self.persona = Persona(self.config)
            if self._ready and self.db is not None:
                self.schedule.persona = self.persona
                self.psyche.persona = self.persona
                self.master.persona = self.persona
                self.updater.persona = self.persona
                self.builder.persona = self.persona
        except Exception as exc:
            logger.debug("reload_persona 失败: %s", exc)

    # ------------------------------------------------------------------ 生命周期
    def _spawn(self, coro: Any) -> None:
        try:
            task = asyncio.create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._on_task_done)
        except RuntimeError:
            try:
                coro.close()
            except Exception:
                pass
        except Exception as exc:
            logger.debug("后台任务启动失败: %s", exc)

    def _on_task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        try:
            exc = task.exception()
            if exc is not None:
                logger.debug("后台任务异常: %s", exc)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def terminate(self) -> None:
        """插件卸载/重载时清理任务与数据库连接。"""
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        try:
            if self.db is not None:
                self.db.close()
        except Exception:
            pass
        self._ready = False

    # ------------------------------------------------------------------ 消息观察
    @filter.event_message_type(filter.EventMessageType.ALL, priority=100)
    async def observe_message(self, event: Any) -> None:
        """被动观察：群聊黑话/表达、输入状态（不打断消息，不触发回复）。"""
        try:
            if self._error or not self._ready:
                return
            if not self.config.get_bool("enabled", True):
                return
            umo = _umo(event)
            uid = _sender_id(event)
            text = _user_text(event).strip()
            if not umo or not text:
                return
            now = self.clock.ts()
            role_id = self.config.role_for(uid)
            is_group = _is_group(event)
            if is_group and self.config.get_bool("jargon_enabled", True):
                self.group_style.observe(role_id, "group", text, now)
            if self.config.get_bool("input_state_enabled", True):
                self.input_state.observe(umo, text, now)
            # 标记已观察，on_llm_response 不再重复计数
            _set_extra(event, "_hc_observed", True)
            _set_extra(event, "_hc_meta", {"umo": umo, "uid": uid, "role_id": role_id, "is_group": is_group})
        except Exception as exc:
            logger.debug("消息观察失败: %s", exc)

    # ------------------------------------------------------------------ 注入
    @filter.on_llm_request(priority=-10)
    async def on_llm_request(self, event: Any, req: Any) -> None:
        """注入角色卡（稳定块）与动态状态（临时块）。"""
        if self._error or not self._ready or self.db is None:
            return
        try:
            if not self.config.get_bool("enabled", True):
                return
            umo = _umo(event)
            uid = _sender_id(event)
            if not umo or not uid:
                return
            text = _user_text(event)
            now = self.clock.ts()
            role_id = self.config.role_for(uid)
            is_group = _is_group(event)

            self.updater.prepare(role_id, uid, now)

            # 若消息观察钩子未运行（如测试/其它入口），这里补一次观察
            if not _extra(event, "_hc_observed", False):
                if is_group and self.config.get_bool("jargon_enabled", True):
                    self.group_style.observe(role_id, "group", text, now)
                if self.config.get_bool("input_state_enabled", True):
                    self.input_state.observe(umo, text, now)
                _set_extra(event, "_hc_observed", True)

            # 日程：已有则同步当前活动，没有则后台生成（不阻塞本轮）
            if self.config.get_bool("life_enabled", True) and self.config.get_bool("schedule_enabled", True):
                if self.schedule.has_day(role_id, now):
                    try:
                        self.schedule.sync_process(role_id, now)
                    except Exception:
                        pass
                else:
                    self._spawn(self.updater.maybe_schedule(role_id, umo, now))

            ctx = InjectContext(
                umo=umo,
                role_id=role_id,
                user_id=uid,
                user_text=text,
                is_group=is_group,
                now=now,
            )
            res = self.builder.apply(req, ctx)
            _set_extra(
                event,
                "_hc_ctx",
                {"umo": umo, "uid": uid, "role_id": role_id, "is_group": is_group, "ts": now},
            )
            _set_extra(event, "_hc_inject_tokens", res.tokens)
        except Exception as exc:
            logger.warning("[%s] 状态注入失败（已忽略）：%s", PLUGIN_NAME, exc)

    # ------------------------------------------------------------------ 回合结算
    @filter.on_llm_response(priority=-10)
    async def on_llm_response(self, event: Any, resp: Any) -> None:
        """LLM 回复后更新关系/情绪/精力，记录事件，并触发反思/日程。"""
        if self._error or not self._ready or self.db is None:
            return
        try:
            if not self.config.get_bool("enabled", True):
                return
            ctx = _extra(event, "_hc_ctx")
            if not isinstance(ctx, dict):
                return  # 非本插件参与的对话，不结算
            bot_text = _response_text(resp).strip()
            if not bot_text:
                return
            umo = str(ctx.get("umo") or "")
            uid = str(ctx.get("uid") or "")
            role_id = str(ctx.get("role_id") or self.config.role_for(uid))
            is_group = bool(ctx.get("is_group"))
            user_text = _user_text(event)

            # 同一事件的重复 on_llm_response（工具循环等）只结算一次
            key = f"{umo}|{user_text[:80]}|{bot_text[:80]}"
            if _extra(event, "_hc_resp_key") == key:
                return
            _set_extra(event, "_hc_resp_key", key)

            observed = bool(_extra(event, "_hc_observed", False))
            turn = await self.updater.record_turn(
                umo,
                role_id,
                uid,
                user_text,
                bot_text,
                is_group=is_group,
                allow_llm=True,
                observe=not observed,
            )
            _set_extra(event, "_hc_turn_deltas", turn.deltas)

            # 周期任务（后台执行，不阻塞回复发送）
            self._spawn(self.updater.maybe_reflect(role_id, umo))
            if self.config.get_bool("life_enabled", True) and self.config.get_bool("schedule_enabled", True):
                self._spawn(self.updater.maybe_schedule(role_id, umo))
        except Exception as exc:
            logger.warning("[%s] 回合结算失败（已忽略）：%s", PLUGIN_NAME, exc)

    # ------------------------------------------------------------------ 命令
    @filter.command("companion", alias={"伴侣"})
    async def companion_command(self, event: Any, args: GreedyStr = "") -> Any:
        """插件命令入口：/companion <子命令> 或 /伴侣 <子命令>。"""
        text = await self.commands.handle(event, str(args or ""))
        yield event.plain_result(text)