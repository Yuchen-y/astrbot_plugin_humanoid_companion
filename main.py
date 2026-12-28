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
import re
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
        PermissionType = type("PermissionType", (), {"ADMIN": 1, "MEMBER": 2, "GROUP_ADMIN": 4, "SHARED_GROUP_ADMIN": 8})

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
        def on_waiting_llm_request(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def command(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def command_group(*args: Any, **kwargs: Any):
            def deco(fn):
                grp = _CmdGroupStub(*args, **kwargs)
                grp._wrapped = fn
                return grp

            return deco

        @staticmethod
        def after_message_sent(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def llm_tool(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def permission_type(*args: Any, **kwargs: Any):
            def deco(fn):
                return fn

            return deco

    class _CmdGroupStub:  # type: ignore
        """测试环境下的指令组桩：支持 `.group()` / `.command()` 级联装饰。"""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._wrapped = None

        def group(self, *args: Any, **kwargs: Any):
            def deco(fn):
                return _CmdGroupStub()

            return deco

        def command(self, *args: Any, **kwargs: Any):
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
    from .memory.service import MemoryService
    from .migrations.lili_import import LiliImporter
    from .proactive import ProactiveEngine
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
    from .web.bridge import CompanionBridge
    from .web.external import ExternalApi
    from .web.panel import PanelService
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
    from astrbot_plugin_humanoid_companion.memory.service import MemoryService  # type: ignore
    from astrbot_plugin_humanoid_companion.migrations.lili_import import LiliImporter  # type: ignore
    from astrbot_plugin_humanoid_companion.proactive import ProactiveEngine  # type: ignore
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
    from astrbot_plugin_humanoid_companion.web.bridge import CompanionBridge  # type: ignore
    from astrbot_plugin_humanoid_companion.web.external import ExternalApi  # type: ignore
    from astrbot_plugin_humanoid_companion.web.panel import PanelService  # type: ignore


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


# 读空气：模型决定不接话时可能输出「（不回…）」这类括号内心戏，AstrBot 会把它
# 当作正文发出去。这里识别并拦截「沉默回复」，清空响应链（使其不发送、不记账）。
_SILENT_MARKERS = (
    "[silent]",
    "【silent】",
    "[沉默]",
    "【沉默】",
    "[不回]",
    "[不说话]",
    "（沉默）",
    "(silent)",
)
_BRACKET_ONLY_RE = re.compile(r"^[（(【\[].{0,240}[）)】\]]$", re.S)
_SILENCE_WORDS = (
    "不回",
    "不说话",
    "沉默",
    "潜水",
    "不接话",
    "不插话",
    "不参与",
    "不回复",
    "忽略",
    "没点我",
    "没叫我",
    "不必回",
    "不宜回",
    "不打扰",
    "不吭声",
    "不发言",
    "不吱声",
)


def _is_silent_reply(text: str, is_group: bool) -> bool:
    """判断模型输出是否为「决定不说话」的标记/括号内心戏。"""
    t = str(text or "").strip()
    if not t:
        return True
    low = t.lower()
    if any(m in low for m in _SILENT_MARKERS):
        return True
    m = _BRACKET_ONLY_RE.match(t)
    if m:
        inner = m.group(0)[1:-1].strip()
        if any(w in inner for w in _SILENCE_WORDS):
            return True
        # 群聊里较长的整句括号通常是内心戏/动作旁白（如「（内心：…）」），一并拦截；
        # 短括号如「（笑）」保留为正常回复。
        if is_group and len(inner) >= 4:
            return True
    return False


def _clear_llm_response(resp: Any) -> None:
    """清空响应链与文本，使 AstrBot 不发送本条回复（也不触发 after_message_sent）。"""
    for attr, val in (
        ("result_chain", None),
        ("completion_text", ""),
        ("reasoning_content", None),
        ("reasoning_signature", None),
    ):
        try:
            setattr(resp, attr, val)
        except Exception:
            pass


def _sender_name(event: Any) -> str:
    fn = getattr(event, "get_sender_name", None)
    if callable(fn):
        try:
            name = fn()
            if name:
                return str(name)
        except Exception:
            pass
    try:
        return str(event.message_obj.sender.nickname or "")
    except Exception:
        return ""


def _msg_id(event: Any) -> str:
    try:
        mid = event.message_obj.message_id
        return str(mid) if mid is not None else ""
    except Exception:
        return ""


def _self_id(event: Any) -> str:
    fn = getattr(event, "get_self_id", None)
    if callable(fn):
        try:
            return str(fn() or "")
        except Exception:
            pass
    return ""


def _components(event: Any) -> list[Any]:
    try:
        fn = getattr(event, "get_messages", None)
        if callable(fn):
            return list(fn() or [])
    except Exception:
        pass
    try:
        msg = event.message_obj.message
        return list(msg or [])
    except Exception:
        return []


def _at_bot(event: Any) -> bool:
    """群聊中是否主动 @ 了机器人（或唤醒词触发）。"""
    try:
        if getattr(event, "is_at_or_wake_command", False):
            return True
    except Exception:
        pass
    self_id = _self_id(event)
    if not self_id:
        return False
    for comp in _components(event):
        if getattr(comp, "type", "") == "At" and str(getattr(comp, "qq", "")) == self_id:
            return True
    return False


def _mentioned_ids(event: Any) -> list[str]:
    """本轮消息里被 @ 的其他用户 id（不含机器人自己）。"""
    self_id = _self_id(event)
    out: list[str] = []
    for comp in _components(event):
        if getattr(comp, "type", "") != "At":
            continue
        qq = str(getattr(comp, "qq", "") or "")
        if qq and qq != self_id and qq not in out:
            out.append(qq)
    return out


def _is_reply(event: Any) -> bool:
    for comp in _components(event):
        if getattr(comp, "type", "") == "Reply" or type(comp).__name__ == "Reply":
            return True
    return False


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
            logger.info("[%s] 已加载（v1.0.0-beta.22）：数据目录 %s", PLUGIN_NAME, self.data_dir)
        except Exception as exc:  # 初始化失败不抛出，插件保持可查看错误
            self._error = f"{type(exc).__name__}: {exc}"
            logger.error("[%s] 初始化失败：%s", PLUGIN_NAME, self._error, exc_info=True)
            # 构造最小可用占位，避免命令与钩子访问属性时报错
            self.config = Config(config)
            self.clock = Clock("Asia/Shanghai")
            self.db = None  # type: ignore[assignment]
            self.persona = Persona(self.config)
            self.provider = Provider(self.config, None, context)
            self.memory = None
            self.proactive = None
            self.bridge = None
            self.panel = None
            self.external = None
            self.commands = CompanionCommands(self)

    # ------------------------------------------------------------------ 组装
    def _build(self, config: Any) -> None:
        self.config = Config(config)
        tz = self.config.get_str("timezone", "Asia/Shanghai") or "Asia/Shanghai"
        self.clock = Clock(tz)
        self.db = Database(self.data_dir / "companion.db")
        try:
            self.config.set_builtin_role_id(str(self.db.get_meta("builtin_role_id", "default") or "default"))
        except Exception:
            pass
        self.persona = Persona(self.config, self.db)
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
        self.memory = MemoryService(
            self.config,
            self.db,
            self.clock,
            provider=self.provider,
            context=self.context,
            data_dir=self.data_dir,
        )
        self.proactive = ProactiveEngine(
            self.config,
            self.db,
            self.clock,
            persona=self.persona,
            state=self.state,
            mood=self.mood,
            schedule=self.schedule,
            body=self.body,
            master=self.master,
            memory=self.memory,
            provider=self.provider,
            context=self.context,
        )
        self.bridge = CompanionBridge(self)
        self.panel = PanelService(self)
        self.external = ExternalApi(self)
        self.commands = CompanionCommands(self)

    def role_id(self) -> str:
        """面板/桥接使用的默认角色（未绑定 QQ 的兜底角色；可由角色页改默认/改 ID）。"""
        try:
            bindings = self.config.role_bindings()
            star = str(bindings.get("*") or "").strip()
            if star:
                return star
            return self.config.builtin_role_id()
        except Exception:
            return "default"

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
            self.persona = Persona(self.config, self.db)
            if self._ready and self.db is not None:
                self.schedule.persona = self.persona
                self.psyche.persona = self.persona
                self.master.persona = self.persona
                self.updater.persona = self.persona
                self.builder.persona = self.persona
        except Exception as exc:
            logger.debug("reload_persona 失败: %s", exc)

    # ------------------------------------------------------------------ 生命周期
    async def initialize(self) -> None:
        """AstrBot 生命周期钩子：启动主动消息心跳（M3）与面板/外部 API（M4）。"""
        if self._error or not self._ready or self.db is None:
            return
        try:
            if not self.config.get_bool("enabled", True):
                return
            if self.proactive is not None:
                await self.proactive.start()
        except Exception as exc:
            logger.debug("主动消息心跳启动失败: %s", exc)
        try:
            if self.panel is not None:
                routes = self.panel.register(self.context)
                logger.debug("面板 API 已注册 %d 条", len(routes or []))
        except Exception as exc:
            logger.debug("面板 API 注册失败: %s", exc)
        try:
            if self.external is not None:
                self.external.start()
        except Exception as exc:
            logger.debug("外部 API 启动失败: %s", exc)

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
        try:
            if getattr(self, "proactive", None) is not None:
                await self.proactive.stop()
        except Exception:
            pass
        try:
            if getattr(self, "external", None) is not None:
                self.external.stop()
        except Exception:
            pass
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
    async def _capture_memory(self, event: Any, role_id: str, umo: str, uid: str, text: str, is_group: bool, now: int) -> None:
        """把用户消息写入记忆事件表（同一事件只捕获一次）。"""
        if self.memory is None or _extra(event, "_hc_mem_captured", False):
            return
        try:
            bot_name = self.persona.name(role_id=role_id)
            await self.memory.capture_user(
                role_id,
                umo,
                uid,
                text,
                is_group=is_group,
                sender_name=_sender_name(event),
                msg_id=_msg_id(event),
                at_bot=_at_bot(event),
                is_reply=_is_reply(event),
                flags={
                    "mentioned_ids": _mentioned_ids(event),
                    "bot_names": [bot_name] if bot_name else [],
                },
                now=now,
            )
            _set_extra(event, "_hc_mem_captured", True)
        except Exception as exc:
            logger.debug("记忆捕获失败: %s", exc)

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
            await self._capture_memory(event, role_id, umo, uid, text, is_group, now)
            # M3：登记主动消息目标与会话状态（心跳只会考虑登记过的会话）
            # P1：交给 engine.observe_message 统一记账（无回复清零/群读空气/被无视/事件状态）
            if getattr(self, "proactive", None) is not None:
                try:
                    bot_name = str(self.persona.name(role_id=role_id) or "")
                    self.proactive.observe_message(
                        umo,
                        role_id=role_id,
                        user_id=uid,
                        is_group=is_group,
                        text=text,
                        sender_name=_sender_name(event),
                        now=now,
                        is_at=_at_bot(event),
                        bot_names=(bot_name,) if bot_name else (),
                    )
                    if is_group:
                        if self.config.get_bool("group_proactive_enabled", False):
                            self.proactive.register_target(umo, uid, role_id, True, now)
                    else:
                        self.proactive.register_target(umo, uid, role_id, False, now)
                except Exception as exc:
                    logger.debug("主动消息目标登记失败: %s", exc)
            # 标记已观察，on_llm_response 不再重复计数
            _set_extra(event, "_hc_observed", True)
            _set_extra(event, "_hc_meta", {"umo": umo, "uid": uid, "role_id": role_id, "is_group": is_group})
        except Exception as exc:
            logger.debug("消息观察失败: %s", exc)

    # ------------------------------------------------------------------ 注入
    @filter.on_waiting_llm_request()
    async def on_waiting_llm_request(self, event: Any) -> None:
        """群聊关闭流式输出：流式会在 on_llm_response 之前就把文本发给平台，
        导致 [SILENT]/括号内心戏等「不发送」判定失效；群聊改用非流式，
        由 on_llm_response 在发送前统一清空。
        """
        try:
            if self._error or not self._ready:
                return
            if not self.config.get_bool("enabled", True):
                return
            if self.config.get_bool("group_streaming_enabled", False):
                return
            if _is_group(event):
                _set_extra(event, "enable_streaming", False)
        except Exception as exc:
            logger.debug("等待 LLM 钩子处理失败（已忽略）：%s", exc)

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

            # M3：主动消息 wake 事件走专用分支（不当作对方发来的消息）
            if getattr(self, "proactive", None) is not None and self.proactive.is_wake_event(event):
                try:
                    ctx = InjectContext(
                        umo=umo,
                        role_id=role_id,
                        user_id=uid,
                        user_text="",
                        is_group=is_group,
                        now=now,
                        event=event,
                        user_name=_sender_name(event),
                    )
                    self.builder.apply(req, ctx)
                except Exception as exc:
                    logger.debug("wake 状态注入失败: %s", exc)
                await self.proactive.on_wake_request(event, req)
                _set_extra(
                    event,
                    "_hc_ctx",
                    {"umo": umo, "uid": uid, "role_id": role_id, "is_group": is_group, "ts": now},
                )
                return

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

            await self._capture_memory(event, role_id, umo, uid, text, is_group, now)

            memory_blocks: list[tuple[str, str, str, int, int]] = []
            memory_meta: dict[str, Any] = {}
            if self.memory is not None:
                try:
                    bot_name = self.persona.name(role_id=role_id)
                    mem_inj = await self.memory.build_injection(
                        role_id,
                        umo,
                        uid,
                        text,
                        is_group=is_group,
                        at_bot=_at_bot(event),
                        is_reply=_is_reply(event),
                        mentioned_ids=_mentioned_ids(event),
                        bot_names=[bot_name] if bot_name else [],
                        now=now,
                    )
                    memory_blocks = mem_inj.to_tuples()
                    if bool(getattr(mem_inj, "empty_notice", False)) and not mem_inj.blocks:
                        memory_blocks.append(
                            (
                                "memory_empty",
                                "记忆",
                                "（这轮没想起什么相关的记忆；如果对方提起以前的事而你没印象，就老实说记不清了，别硬编。）",
                                48,
                                12,
                            )
                        )
                    memory_meta = {
                        "blocks": [b.name for b in mem_inj.blocks],
                        "tokens": mem_inj.tokens,
                        "dropped": list(mem_inj.dropped),
                        "disclosure": bool(mem_inj.disclosure),
                        "empty_notice": bool(getattr(mem_inj, "empty_notice", False)),
                    }
                    _set_extra(event, "_hc_memory_meta", memory_meta)
                except Exception as exc:
                    logger.debug("记忆注入构建失败: %s", exc)

            # M3：普通轮里给一点“此刻的念头”（冲动接近阈值时才出现）
            if getattr(self, "proactive", None) is not None:
                try:
                    hint = self.proactive.hint_block(umo, role_id, uid, is_group, now)
                    if hint:
                        memory_blocks.append(("proactive_hint", "此刻的念头", hint, 60, 13))
                except Exception as exc:
                    logger.debug("主动念头提示失败: %s", exc)

            ctx = InjectContext(
                umo=umo,
                role_id=role_id,
                user_id=uid,
                user_text=text,
                is_group=is_group,
                now=now,
                memory_blocks=memory_blocks,
                event=event,
                user_name=_sender_name(event),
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
            # M3：主动消息 wake 事件：校验/补救改写响应并记账，不做普通回合结算
            if _extra(event, "_hc_proactive", False) and getattr(self, "proactive", None) is not None:
                await self.proactive.on_wake_response(event, resp)
                return
            bot_text = _response_text(resp).strip()
            if not bot_text:
                return
            umo = str(ctx.get("umo") or "")
            uid = str(ctx.get("uid") or "")
            role_id = str(ctx.get("role_id") or self.config.role_for(uid))
            is_group = bool(ctx.get("is_group"))
            # 读空气：模型判断不接话时可能输出括号内心戏；拦截并清空，避免发到群里
            if _is_silent_reply(bot_text, is_group):
                _clear_llm_response(resp)
                logger.debug("判定为沉默/内心戏回复，已拦截不发送: %s", bot_text[:60])
                return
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

            # 记忆：记录 bot 回复，并后台执行总结/蒸馏/人物卡/维护
            if self.memory is not None:
                try:
                    await self.memory.capture_bot(role_id, umo, bot_text, is_group=is_group, now=self.clock.ts())
                    _set_extra(event, "_hc_mem_bot_captured", True)
                except Exception as exc:
                    logger.debug("bot 回复记忆捕获失败: %s", exc)
                self._spawn(self.memory.after_turn(role_id, umo, is_group=is_group))

            # 周期任务（后台执行，不阻塞回复发送）
            self._spawn(self.updater.maybe_reflect(role_id, umo))
            if self.config.get_bool("life_enabled", True) and self.config.get_bool("schedule_enabled", True):
                self._spawn(self.updater.maybe_schedule(role_id, umo))
        except Exception as exc:
            logger.warning("[%s] 回合结算失败（已忽略）：%s", PLUGIN_NAME, exc)

    # ------------------------------------------------------------------ 主动消息写回
    @filter.after_message_sent(priority=-10)
    async def after_message_sent(self, event: Any) -> None:
        """消息发送后：若为主动消息（M3）则补记记忆事件。"""
        if self._error or not self._ready or self.db is None or self.memory is None:
            return
        try:
            if not self.config.get_bool("enabled", True):
                return
            if not _extra(event, "_hc_proactive", False):
                # P1：普通（非主动）bot 发言记账，供群读空气/被无视统计与事件状态使用
                if getattr(self, "proactive", None) is not None:
                    try:
                        _umo0 = _umo(event)
                        _uid0 = _sender_id(event)
                        if _umo0:
                            _text0 = ""
                            try:
                                _res0 = event.get_result()
                                if _res0 is not None:
                                    _text0 = str(_res0.get_plain_text() or "")
                            except Exception:
                                _text0 = ""
                            _text0 = (_text0 or _user_text(event)).strip()
                            self.proactive.note_bot_message(
                                _umo0,
                                role_id=self.config.role_for(_uid0),
                                user_id=_uid0,
                                text=_text0,
                                is_group=_is_group(event),
                                sender_name=_sender_name(event),
                                now=self.clock.ts(),
                            )
                    except Exception as exc:
                        logger.debug("普通发言记账失败: %s", exc)
                return
            if getattr(self, "proactive", None) is not None:
                try:
                    await self.proactive.after_wake_sent(event)
                except Exception as exc:
                    logger.debug("主动消息收尾失败: %s", exc)
            if _extra(event, "_hc_mem_bot_captured", False):
                return
            umo = _umo(event)
            uid = _sender_id(event)
            if not umo:
                return
            text = ""
            try:
                res = event.get_result()
                if res is not None:
                    text = str(res.get_plain_text() or "")
            except Exception:
                text = ""
            text = (text or _user_text(event)).strip()
            if not text:
                return
            role_id = self.config.role_for(uid)
            is_group = _is_group(event)
            await self.memory.capture_bot(role_id, umo, text, is_group=is_group, now=self.clock.ts())
            _set_extra(event, "_hc_mem_bot_captured", True)
        except Exception as exc:
            logger.debug("主动消息记忆写回失败: %s", exc)

    # ------------------------------------------------------------------ 记忆工具
    def _tool_ctx(self, event: Any) -> tuple[str, str, str, str, bool]:
        umo = _umo(event)
        uid = _sender_id(event)
        text = _user_text(event)
        role_id = self.config.role_for(uid)
        return umo, uid, text, role_id, _is_group(event)

    @filter.llm_tool(name="memory_search")
    async def tool_memory_search(self, event: Any, query: str = "") -> str:
        """按关键词搜索记忆（仅在需要回忆对方之前说过的话时使用）。

        Args:
            query(string): 要搜索的关键词或问题
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_recall_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return await self.memory.tools.recall(umo, uid, query)
        except Exception as exc:
            logger.debug("memory_search 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_remember")
    async def tool_memory_remember(self, event: Any, content: str = "", about: str = "user") -> str:
        """把一条值得长期记住的信息写入记忆。

        Args:
            content(string): 要记住的内容
            about(string): 关于谁：user（对方）/bot（你自己）/global（通用）
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_remember_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.remember(umo, uid, content, about=about)
        except Exception as exc:
            logger.debug("memory_remember 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_note")
    async def tool_memory_note(self, event: Any, status: str = "open") -> str:
        """查看未完成的话题/承诺（open 或 all）。

        Args:
            status(string): open（未完成）或 all（全部）
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_notes_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.notes(umo, uid, status=status)
        except Exception as exc:
            logger.debug("memory_note 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_people")
    async def tool_memory_people(self, event: Any, limit: int = 8) -> str:
        """查看当前会话里你记得的人（人物卡）。

        Args:
            limit(number): 最多返回几个人
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_people_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.people(umo, uid, limit=int(limit or 8))
        except Exception as exc:
            logger.debug("memory_people 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_reconstruction")
    async def tool_memory_reconstruction(self, event: Any, query: str = "", limit: int = 6) -> str:
        """按时间线重建一段过去对话的记忆（默认关闭）。

        Args:
            query(string): 想回忆的主题
            limit(number): 最多返回几条
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_reconstruction_enabled", False):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.reconstruction(umo, uid, query=query, limit=int(limit or 6))
        except Exception as exc:
            logger.debug("memory_reconstruction 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_query")
    async def tool_memory_query(
        self, event: Any, query: str = "", kind: str = "", include_archived: bool = True, limit: int = 8
    ) -> str:
        """按条件查询记忆（带编号/受众/状态，含归档）。

        Args:
            query(string): 关键词，可留空
            kind(string): 记忆类型过滤，可留空
            include_archived(bool): 是否包含已归档记忆
            limit(number): 最多返回几条
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_query_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.query(
                umo, uid, query=query, kind=kind, include_archived=bool(include_archived), limit=int(limit or 8)
            )
        except Exception as exc:
            logger.debug("memory_query 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_correct")
    async def tool_memory_correct(
        self,
        event: Any,
        memory_id: int = 0,
        content: str = "",
        importance: float = 0,
        audience: str = "",
        sensitivity: str = "",
    ) -> str:
        """更正一条记忆的内容/重要度/受众（内容变更会生成新版本并保留旧版本）。

        Args:
            memory_id(number): 记忆编号
            content(string): 更正后的内容，留空表示不改内容
            importance(number): 新的重要度 0-1，传 0 表示不改
            audience(string): 新的受众（private/person/role/global），留空不改
            sensitivity(string): 新的敏感度（public/normal/private/secret），留空不改
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_correct_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.correct(
                umo,
                uid,
                int(memory_id),
                content=content,
                importance=(float(importance) if importance else None),
                audience=audience,
                sensitivity=sensitivity,
            )
        except Exception as exc:
            logger.debug("memory_correct 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_core_memory")
    async def tool_memory_core_memory(
        self,
        event: Any,
        action: str = "list",
        label: str = "",
        content: str = "",
        block_id: int = 0,
        pinned: bool = False,
        salience: float = 0,
    ) -> str:
        """查看/新增/删除/置顶核心记忆（action: list/add/delete/pin/unpin）。

        Args:
            action(string): list / add / delete / pin / unpin
            label(string): 记忆块标签（add 时用）
            content(string): 记忆块内容（add 时用）
            block_id(number): 记忆块编号（delete/pin/unpin 时用）
            pinned(bool): 是否置顶（add 时用）
            salience(number): 显著度 0-1（add 时用）
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_core_memory_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.core_memory(
                umo,
                uid,
                action=action,
                label=label,
                content=content,
                block_id=int(block_id or 0),
                pinned=(True if pinned else None),
                salience=(float(salience) if salience else None),
            )
        except Exception as exc:
            logger.debug("memory_core_memory 工具失败: %s", exc)
            return ""

    @filter.llm_tool(name="memory_person_weight")
    async def tool_memory_person_weight(
        self, event: Any, target_user_id: str = "", set_value: float = 0
    ) -> str:
        """查询或设置某人的记忆分量（0-100）。

        Args:
            target_user_id(string): 目标用户 ID，留空表示当前用户
            set_value(number): 要设置的值 0-100，传 0 表示只查询
        """
        if self._error or not self._ready or self.memory is None:
            return ""
        try:
            if not self.memory.tools.enabled() or not self.config.get_bool("tool_person_weight_enabled", True):
                return ""
            umo, uid, _text, _role, _grp = self._tool_ctx(event)
            return self.memory.tools.person_weight(
                umo, uid, target_user_id=target_user_id, set_value=(float(set_value) if set_value else None)
            )
        except Exception as exc:
            logger.debug("memory_person_weight 工具失败: %s", exc)
            return ""

    # ------------------------------------------------------------------ 命令
    @filter.command_group("companion", alias={"伴侣"})
    @filter.permission_type(filter.PermissionType.ADMIN)
    def companion_commands(self) -> None:
        """伴侣插件命令组（默认仅管理员可用）：/companion <子命令> 或 /伴侣 <子命令>。"""
        pass

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("status")
    async def companion_status(self, event: Any, args: GreedyStr) -> Any:
        """查看角色/关系/情绪/精力/日程。"""
        yield event.plain_result(await self.commands.handle(event, f"status {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("why")
    async def companion_why(self, event: Any) -> Any:
        """查看上次注入与最近一次主动消息判定。"""
        yield event.plain_result(await self.commands.handle(event, "why"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("state")
    async def companion_state(self, event: Any, args: GreedyStr) -> Any:
        """查看关系数值；state set <字段> <值> 修正数值（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"state {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("schedule")
    async def companion_schedule(self, event: Any, args: GreedyStr) -> Any:
        """查看今日日程；schedule refresh 重新生成（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"schedule {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("persona")
    async def companion_persona(self, event: Any, args: GreedyStr) -> Any:
        """角色卡：show / edit <字段> <内容> [角色ID] / reload。"""
        yield event.plain_result(await self.commands.handle(event, f"persona {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("import-lili")
    async def companion_import_lili(self, event: Any, args: GreedyStr) -> Any:
        """迁移 lili_state 配置与状态（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"import-lili {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("self-check")
    async def companion_self_check(self, event: Any) -> Any:
        """配置/数据库/模型/目录自检。"""
        yield event.plain_result(await self.commands.handle(event, "self-check"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("export")
    async def companion_export(self, event: Any, args: GreedyStr) -> Any:
        """导出配置/记忆/核心记忆/未完成话题（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"export {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("import")
    async def companion_import(self, event: Any, args: GreedyStr) -> Any:
        """导入导出包（管理员；自动先备份）。"""
        yield event.plain_result(await self.commands.handle(event, f"import {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("backup")
    async def companion_backup(self, event: Any) -> Any:
        """备份数据库（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, "backup"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("bridge")
    async def companion_bridge(self, event: Any, args: GreedyStr) -> Any:
        """桥接 API 调试：methods|state|relation|memories|pause|resume（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"bridge {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("config")
    async def companion_config(self, event: Any, args: GreedyStr) -> Any:
        """配置：export|import|reset|preset <名称>（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"config {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("memory")
    async def companion_memory(self, event: Any, args: GreedyStr) -> Any:
        """记忆：search/list/explain/stats/core/restore/archived/audit/backup/drain…"""
        yield event.plain_result(await self.commands.handle(event, f"memory {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("proactive", alias={"主动"})
    async def companion_proactive(self, event: Any, args: GreedyStr) -> Any:
        """主动消息：status|on|off|trigger|preview|budget|explain（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"proactive {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("group", alias={"群聊"})
    async def companion_group(self, event: Any, args: GreedyStr) -> Any:
        """群聊主动：status|on|off|list（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"group {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("role", alias={"角色"})
    async def companion_role(self, event: Any, args: GreedyStr) -> Any:
        """角色：list|create|rename|default|bind|unbind|delete（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"role {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("history")
    async def companion_history(self, event: Any, args: GreedyStr) -> Any:
        """导入宿主历史会话（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"history {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("debug")
    async def companion_debug(self, event: Any, args: GreedyStr) -> Any:
        """开关调试日志：on|off（管理员）。"""
        yield event.plain_result(await self.commands.handle(event, f"debug {args}".strip()))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @companion_commands.command("help")
    async def companion_help(self, event: Any) -> Any:
        """查看伴侣插件全部命令。"""
        yield event.plain_result(await self.commands.handle(event, "help"))
