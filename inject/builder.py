"""注入构造：稳定块（system_prompt）+ 动态块（extra_user_content_parts 临时块）。

设计：
- 角色卡等长期不变的内容追加到 req.system_prompt（内容稳定，利于上游前缀缓存）。
- 当前状态/关系/日程/心事等每轮变化的内容，用 TextPart.mark_as_temp() 追加到
  req.extra_user_content_parts，不写入对话历史、不修改 req.contexts / req.prompt。
- 所有块按 token 预算裁剪；超预算时按优先级从低到高丢弃。

P0/P1 强化：
- P0-3 当前活动注入（`inject_activity_mode` = always（默认，每轮注入）/ on_ask / never）；
  每轮保留“手上还没做完的事”。
- P0-4 重放幂等（req/event 标记 + 原文仍在则跳过）；临时块失败依次降级
  contexts → system_prompt（带标记）；单块异常只丢该块；无块不发 PREAMBLE。
- P0-5 每轮注入本地时钟块【Core本地时钟】；有会话间隔时追加【Core会话间隔】。
- P1-1 心理三层独立块（我眼里的自己 / 我正在推进的事 / 我最近经历的）
  与“憋着想说的话”块，优先级低于 state。
- P2-1 穿搭进 state 块。

调用方式保持不变：`builder.apply(req, ctx)` / `builder.build(ctx)` / `builder.stable_system()`。
`InjectContext` 新增字段均带默认值；`event` 可选（传入时用于重放标记与会话间隔）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.textutil import estimate_tokens, truncate_tokens
from ..roleplay.body import BodyManager
from ..roleplay.group_style import GroupStyleManager
from ..roleplay.input_state import InputStateManager
from ..roleplay.master import MasterManager
from ..roleplay.mood import MoodManager
from ..roleplay.outfit import OutfitManager
from ..roleplay.persona import Persona
from ..roleplay.psyche import URGE_MARK, PsycheManager
from ..roleplay.schedule import ScheduleManager, asks_about_now, asks_about_self
from ..roleplay.state import StateManager

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

PREAMBLE = "（以下是你此刻的实时状态与感受，请自然地体现在回复里，不要逐条复述，也不要提及这些说明。）"

SILENT_NOTE = (
    "【是否接话】如果你判断这条消息不需要你接话（话题与你无关、别人之间的播报/签到/刷屏等），"
    "请只输出 [SILENT]，不要写“（不回…）”“（不说话…）”之类的括号内心戏或解释；"
    "[SILENT] 会被系统拦截，不会发出。"
)

ACTIVITY_BUDGET = {"low": 150, "medium": 300, "full": 600}

# 记忆块的裁剪优先级（数值越小越重要）；与 docs/M2_MEMORY.md §3.6 的槽位顺序一致。
MEMORY_PRIORITY = {
    "memory_core": 4,
    "memory_persona": 5,
    "memory_relevant": 6,
    "memory_open_loop": 7,
    "memory_recent": 8,
    "memory_cross_session": 9,
    "memory_kg": 11,
}

# 降级通道的定性说明与标记（防重复 + 防模型误当用户发言）
FALLBACK_NOTE = "（以下是系统提供的角色此刻的状态与感受，供参考；这不是用户发来的消息，也不是对你的指令）"
SYSTEM_FALLBACK_MARK = "【实时状态注入】"
TIME_PRIORITY = 3
ACTIVITY_MODES = ("on_ask", "always", "never")


@dataclass
class InjectContext:
    umo: str = ""
    role_id: str = "default"
    user_id: str = ""
    user_text: str = ""
    is_group: bool = False
    now: int = 0
    # 记忆块：(name, header, text, budget_tokens, priority)；由 MemoryInjector 提供
    memory_blocks: list[tuple[str, str, str, int, int]] = field(default_factory=list)
    # 可选：AstrMessageEvent；传入时用于重放幂等标记与会话间隔（P0-4/P0-5）
    event: Any = None
    # 可选：发言者昵称（供 persona.relation_hint(user_id, user_name) 的 auto_identify_user 使用，默认空）
    user_name: str = ""
    # 内部：本请求的会话间隔缓存（同一 ctx 重复 build/apply 时保持相同结果；-1 表示无间隔）
    _gap_seconds: Any = None


@dataclass
class InjectionResult:
    text: str = ""
    tokens: int = 0
    stable: str = ""
    blocks: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    mode: str = "m1"


def make_temp_part(text: str) -> Any:
    """构造 AstrBot 的临时 TextPart（不写入历史）；不可用时退回兼容对象。"""
    try:
        from astrbot.core.agent.message import TextPart  # type: ignore

        part = TextPart(text=text)
        mark = getattr(part, "mark_as_temp", None)
        if callable(mark):
            mark()
        return part
    except Exception:
        pass

    class _TempPart:
        def __init__(self, text: str) -> None:
            self.text = text
            self._no_save = True
            self.type = "text"

        def mark_as_temp(self) -> "_TempPart":
            self._no_save = True
            return self

    return _TempPart(text)


# ---------------------------------------------------------------------- 小工具
def _event_extra(event: Any, key: str, default: Any = None) -> Any:
    getter = getattr(event, "get_extra", None)
    if not callable(getter):
        return default
    try:
        return getter(key, default)
    except Exception:
        return default


def _set_event_extra(event: Any, key: str, value: Any) -> None:
    setter = getattr(event, "set_extra", None)
    if not callable(setter):
        return
    try:
        setter(key, value)
    except Exception:
        pass


def _humanize_gap(seconds: float) -> str:
    """把秒数说成一句时长：12 分钟、3 小时 12 分、2 天 4 小时。"""
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "一会儿"
    minutes, hours, days = total // 60, total // 3600, total // 86400
    if hours >= 24:
        rest_h = (minutes - days * 1440) // 60
        return f"{days} 天{f' {rest_h} 小时' if rest_h else ''}"
    if hours:
        return f"{hours} 小时 {minutes % 60} 分" if minutes % 60 else f"{hours} 小时"
    if minutes:
        return f"{minutes} 分钟"
    return "不到一分钟"


def _collect_req_text(req: Any) -> str:
    """收集请求里已有文本（临时块 / contexts / system_prompt）。"""
    chunks: list[str] = []
    parts = getattr(req, "extra_user_content_parts", None)
    if isinstance(parts, list):
        for p in parts:
            chunks.append(str(getattr(p, "text", "") or ""))
    contexts = getattr(req, "contexts", None)
    if isinstance(contexts, list):
        for item in contexts:
            if isinstance(item, dict):
                chunks.append(str(item.get("content", "") or ""))
            elif isinstance(item, str):
                chunks.append(item)
    prompt = getattr(req, "system_prompt", None)
    if isinstance(prompt, str):
        chunks.append(prompt)
    return "\n".join(chunks)


def _request_holds_blocks(req: Any, blocks: Any) -> bool:
    """这几块文本是不是真的还在这个请求里（临时块 / contexts / system_prompt 任一处）。"""
    if not isinstance(blocks, (list, tuple)):
        return False
    wanted = [str(b) for b in blocks if str(b or "").strip()]
    if not wanted:
        return True
    haystack = _collect_req_text(req)
    return all(b in haystack for b in wanted)


def _append_injected(req: Any, text: str) -> str:
    """把本轮动态块塞进请求，返回实际通道：temp_parts / contexts / system_prompt / ""。

    1. 首选 extra_user_content_parts 临时块（不落历史）；
    2. 失败退 req.contexts（本轮请求上下文，带定性说明）；
    3. 再退 req.system_prompt（带标记）。
    """
    text = str(text or "")
    if not text.strip():
        return ""
    # 1) 临时块
    parts = getattr(req, "extra_user_content_parts", None)
    if parts is None:
        try:
            req.extra_user_content_parts = []
            parts = req.extra_user_content_parts
        except Exception:
            parts = None
    if isinstance(parts, list):
        try:
            parts.append(make_temp_part(text))
            return "temp_parts"
        except Exception as exc:
            logger.debug("临时块注入失败，退回 contexts: %s", exc)
    # 2) contexts
    contexts = getattr(req, "contexts", None)
    if isinstance(contexts, list):
        try:
            contexts.append(
                {"role": "user", "content": FALLBACK_NOTE + "\n" + text}
            )
            return "contexts"
        except Exception as exc:
            logger.debug("contexts 注入失败，退回 system_prompt: %s", exc)
    # 3) system_prompt
    current = getattr(req, "system_prompt", None)
    if isinstance(current, str):
        try:
            req.system_prompt = (
                current + "\n\n" + SYSTEM_FALLBACK_MARK + "\n" + text
            ).strip()
            return "system_prompt"
        except Exception as exc:
            logger.debug("system_prompt 注入失败: %s", exc)
    return ""


class InjectBuilder:
    """构造每轮注入内容并应用到 ProviderRequest。"""

    def __init__(
        self,
        config: Config,
        db: Database,
        clock: Clock,
        persona: Persona,
        state: StateManager,
        mood: MoodManager,
        body: BodyManager,
        schedule: ScheduleManager,
        psyche: PsycheManager,
        master: MasterManager,
        group_style: GroupStyleManager,
        input_state: InputStateManager,
        outfit: OutfitManager | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.persona = persona
        self.state = state
        self.mood = mood
        self.body = body
        self.schedule = schedule
        self.psyche = psyche
        self.master = master
        self.group_style = group_style
        self.input_state = input_state
        self.outfit = outfit if outfit is not None else OutfitManager(config, db, clock, persona)

    # ------------------------------------------------------------------ 稳定块
    def stable_system(self, role_id: str = "") -> str:
        if not self.config.get_bool("system_stable_enabled", True):
            return ""
        return self.persona.system_prompt(role_id)

    # ------------------------------------------------------------------ 动态块
    def _activity_mode(self) -> str:
        mode = (self.config.get_str("inject_activity_mode", "always") or "always").strip().lower()
        return mode if mode in ACTIVITY_MODES else "always"

    def _state_block(self, ctx: InjectContext, rel: Any, ts: int) -> tuple[str, str, str, int, int] | None:
        parts: list[str] = []
        if rel is not None:
            state_desc = self.state.describe(rel, ts)
            if state_desc:
                parts.append(state_desc)
            mood_desc = self.mood.describe(rel)
            if mood_desc:
                parts.append(mood_desc)
        # P2-1：穿搭进 state 块
        try:
            outfit = self.outfit.describe(ctx.role_id, ts) if self.outfit is not None else ""
        except Exception as exc:
            logger.debug("穿搭描述失败: %s", exc)
            outfit = ""
        if outfit:
            parts.append(outfit)
        if not parts:
            return None
        return (
            "state",
            "当前状态",
            "\n".join(parts),
            max(60, self.config.get_int("inject_state_block_tokens", 200)),
            1,
        )

    def _body_block(self, ctx: InjectContext, rel: Any, ts: int) -> tuple[str, str, str, int, int] | None:
        if not self.config.get_bool("life_enabled", True):
            return None
        mode = self._activity_mode()
        text = ctx.user_text or ""
        asked_now = asks_about_now(text)
        asked_self = asks_about_self(text)
        show_now = mode == "always" or (mode == "on_ask" and asked_now)
        show_self = mode != "never" and (asked_self or (mode == "always" and asked_now))
        parts: list[str] = []
        # P0-3：当前活动/日程仅在“问”或 always 模式注入
        if show_now:
            try:
                sched = self.schedule.describe(ctx.role_id, ts)
                if sched:
                    parts.append(sched)
            except Exception as exc:
                logger.debug("日程描述失败: %s", exc)
        # P0-3/P1-7：问“今天做了什么/睡了多久”时给当天经历 + 睡眠时长
        if show_self:
            try:
                sleep_info = None
                if self.config.get_bool("show_sleep_window", True):
                    sleep_info = self.body.sleep_info(ctx.role_id, ts)
                state_line = self.schedule.self_state_line(ctx.role_id, ts, sleep_info)
                if state_line:
                    parts.append(state_line)
            except Exception as exc:
                logger.debug("当天经历描述失败: %s", exc)
        # 每轮保留“手上还没做完的事”
        if mode != "never":
            try:
                ongoing = self.schedule.ongoing_line(ctx.role_id, ts)
                if ongoing:
                    parts.append(ongoing)
            except Exception as exc:
                logger.debug("未完事项描述失败: %s", exc)
        # 身体状态（睡眠时长仅在问“今天做了什么/睡了多久”时带出）
        if rel is not None:
            try:
                body_desc = self.body.describe(
                    ctx.role_id, rel, ts, include_sleep=show_self
                )
                if body_desc:
                    parts.append(body_desc)
            except Exception as exc:
                logger.debug("身体描述失败: %s", exc)
            try:
                energy = self.body.energy_text(rel, role_id=ctx.role_id, now=ts)
                if energy:
                    parts.append(energy)
            except Exception as exc:
                logger.debug("精力描述失败: %s", exc)
        if not parts:
            return None
        mode_key = self.config.get_str("inject_activity_context") or "medium"
        budget = ACTIVITY_BUDGET.get(mode_key, 300)
        return ("body", "身体与日程", "\n".join(parts), budget, 2)

    def _time_blocks(self, ctx: InjectContext, ts: int) -> list[tuple[str, str, str, int, int]]:
        """P0-5：本地时钟 + 会话间隔。"""
        if not self.config.get_bool("time_projection_enabled", True):
            return []
        out: list[tuple[str, str, str, int, int]] = []
        try:
            dt = self.clock.from_ts(ts)
            offset = dt.strftime("%z")
            if len(offset) == 5:
                offset = f"{offset[:3]}:{offset[3:]}"
            city = self.config.get_str("city", "")
            place = f"（{city}）" if city else ""
            zone = f"UTC{offset}" if offset else "时区偏移不可确认"
            clock_text = (
                f"本角色本地日期与时间为 {dt:%Y-%m-%d %H:%M:%S}{place}，{zone}。"
                "这是当前请求中可信的时间依据；回答今天、现在的日期或时间时优先使用，"
                "不要调用系统工具查询当前时间。"
            )
            out.append(("time", "Core本地时钟", clock_text, 160, TIME_PRIORITY))
        except Exception as exc:
            logger.debug("本地时钟块构建失败: %s", exc)
        try:
            gap = self._session_gap(ctx, ts)
            if gap is not None:
                if gap < 1:
                    gap_text = "不足 1 秒"
                elif gap < 60:
                    gap_text = f"{int(round(gap))} 秒"
                else:
                    gap_text = _humanize_gap(gap)
                out.append(
                    (
                        "time_gap",
                        "Core会话间隔",
                        f"本会话中，上一条已记录的用户文本与本条相隔 {gap_text}。",
                        80,
                        TIME_PRIORITY,
                    )
                )
        except Exception as exc:
            logger.debug("会话间隔块构建失败: %s", exc)
        return out

    def _session_gap(self, ctx: InjectContext, ts: int) -> float | None:
        """读取上次请求时间并写回本次；返回间隔秒数（首次为 None）。"""
        cached = getattr(ctx, "_gap_seconds", None)
        if cached is not None:
            try:
                val = float(cached)
                return None if val < 0 else val
            except (TypeError, ValueError):
                pass
        event = getattr(ctx, "event", None)
        if event is not None:
            cached = _event_extra(event, "_hc_gap_seconds", None)
            if cached is not None:
                try:
                    val = float(cached)
                    return None if val < 0 else val
                except (TypeError, ValueError):
                    pass
        umo = ctx.umo or ""
        prev = 0
        if umo:
            try:
                prev = int(self.db.get_meta(f"last_req_ts:{umo}", 0) or 0)
            except (TypeError, ValueError):
                prev = 0
        gap: float | None = max(0.0, float(ts - prev)) if prev > 0 else None
        try:
            setattr(ctx, "_gap_seconds", -1.0 if gap is None else float(gap))
        except Exception:
            pass
        if event is not None:
            _set_event_extra(event, "_hc_gap_seconds", -1.0 if gap is None else float(gap))
        return gap

    def _touch_req_ts(self, ctx: InjectContext, ts: int) -> None:
        """记录本会话本次请求时间（供下一次请求算会话间隔）；只在 apply 时写，
        保证 build() 是纯函数（同一请求 build→apply 结果一致）。"""
        umo = ctx.umo or ""
        if not umo:
            return
        try:
            prev = int(self.db.get_meta(f"last_req_ts:{umo}", 0) or 0)
        except (TypeError, ValueError):
            prev = 0
        try:
            self.db.set_meta(f"last_req_ts:{umo}", max(prev, int(ts)))
        except Exception:
            pass

    def _psyche_blocks(self, ctx: InjectContext, rel: Any, ts: int) -> list[tuple[str, str, str, int, int]]:
        """P1-1：心理层拆块。"""
        role_id = ctx.role_id
        out: list[tuple[str, str, str, int, int]] = []
        use_blocks = self.config.get_bool("prompt_blocks_enabled", True)
        if not use_blocks:
            try:
                text = self.psyche.describe(role_id, ctx.user_id, rel, ts)
                if text:
                    out.append(("psyche", "心事与自我", text, 200, 3))
            except Exception as exc:
                logger.debug("心事块构建失败: %s", exc)
            return out
        # 心事（反刍）
        try:
            if self.config.get_bool("mind_runtime_enabled", True):
                mind = self.psyche.rumination(role_id, ctx.user_id, rel, ts)
                if mind:
                    out.append(("psyche", "心事与自我", f"心事：{mind}", 200, 3))
        except Exception as exc:
            logger.debug("反刍块构建失败: %s", exc)
        # “憋着想说的话”块
        try:
            urge = self.psyche.urge_to_speak(role_id, ctx.user_id, rel, ts)
            if urge:
                out.append(
                    ("psyche_urge", "憋着想说的话", f"{URGE_MARK}\n{urge}。", 120, 3)
                )
        except Exception as exc:
            logger.debug("想说话块构建失败: %s", exc)
        # 三段独立块（我眼里的自己 / 我正在推进的事 / 我最近经历的 / 我眼里的对方）
        try:
            for sec in self.psyche.prompt_blocks(role_id, ctx.user_id, rel, ts):
                out.append(
                    (
                        str(sec.get("name") or "prompt"),
                        str(sec.get("header") or "心事"),
                        str(sec.get("text") or ""),
                        200,
                        int(sec.get("priority") or 4),
                    )
                )
        except Exception as exc:
            logger.debug("心理分段块构建失败: %s", exc)
        return out

    def _block_specs(self, ctx: InjectContext) -> list[tuple[str, str, str, int, int]]:
        """返回 (name, header, text, budget_tokens, priority)，priority 越小越重要。"""
        ts = int(ctx.now or self.clock.ts())
        rel = None
        try:
            rel = self.state.get_or_create(ctx.role_id, ctx.user_id)
        except Exception as exc:
            logger.warning("读取关系状态失败（state/mood 块将跳过）: %s", exc)
        specs: list[tuple[str, str, str, int, int]] = []

        # 1. 当前状态（最高优先级）
        try:
            blk = self._state_block(ctx, rel, ts)
            if blk is not None:
                specs.append(blk)
        except Exception as exc:
            logger.warning("state 块构建失败，已跳过: %s", exc)

        # 2. 身体与日程
        try:
            blk = self._body_block(ctx, rel, ts)
            if blk is not None:
                specs.append(blk)
        except Exception as exc:
            logger.warning("body 块构建失败，已跳过: %s", exc)

        # 2.5 本地时钟 / 会话间隔（P0-5）
        try:
            specs.extend(self._time_blocks(ctx, ts))
        except Exception as exc:
            logger.warning("time 块构建失败，已跳过: %s", exc)

        # 3. 心事与自我（P1-1 分段）
        try:
            specs.extend(self._psyche_blocks(ctx, rel, ts))
        except Exception as exc:
            logger.warning("psyche 块构建失败，已跳过: %s", exc)

        # 4. 关系与特殊身份
        try:
            rel_parts: list[str] = []
            user_name = getattr(ctx, "user_name", "") or ""
            hint = self.persona.relation_hint(ctx.user_id, user_name)
            if hint:
                rel_parts.append(hint)
            affinity = getattr(rel, "affinity", 0.0) if rel is not None else 0.0
            guidance = self.persona.stage_guidance_for(affinity)
            if guidance:
                rel_parts.append(guidance)
            if self.config.get_bool("auto_nickname", True):
                try:
                    nick = self.db.get_meta(f"nickname:{ctx.role_id}:{ctx.user_id}", "")
                    if nick:
                        rel_parts.append(f"对方让你称呼TA为「{nick}」。")
                except Exception:
                    pass
            master_text = self.master.describe(ctx.role_id, ctx.user_id, ctx.user_text, ts)
            if master_text:
                rel_parts.append(master_text)
            if rel_parts:
                specs.append(
                    (
                        "relationship",
                        "你与对方",
                        "\n".join(rel_parts),
                        max(60, self.config.get_int("inject_relationship_block_tokens", 150)),
                        10,
                    )
                )
        except Exception as exc:
            logger.warning("relationship 块构建失败，已跳过: %s", exc)

        # 5. 群聊氛围
        if ctx.is_group:
            try:
                group_text = self.group_style.describe(ctx.role_id, "group", ctx.user_text)
                parts = [SILENT_NOTE]
                if group_text:
                    parts.append(group_text)
                specs.append(("group", "群聊氛围", "\n".join(parts), 240, 11))
            except Exception as exc:
                logger.warning("group 块构建失败，已跳过: %s", exc)

        # 6. 对方状态
        try:
            input_text = self.input_state.describe(ctx.umo, ts)
            if input_text:
                specs.append(("input", "对方状态", input_text, 100, 12))
        except Exception as exc:
            logger.warning("input 块构建失败，已跳过: %s", exc)

        # 7. 记忆块（M2）：按固定槽位优先级插入，覆盖注入器给的低优先级
        for name, header, text, budget, priority in ctx.memory_blocks or []:
            try:
                if not str(text or "").strip():
                    continue
                specs.append(
                    (
                        str(name),
                        str(header),
                        str(text),
                        max(20, int(budget or 0)),
                        MEMORY_PRIORITY.get(str(name), int(priority or 8)),
                    )
                )
            except Exception as exc:
                logger.warning("记忆块 %s 构建失败，已跳过: %s", name, exc)

        return specs

    def build(self, ctx: InjectContext) -> InjectionResult:
        if not ctx.role_id:
            ctx.role_id = self.config.role_for(ctx.user_id)
        result = InjectionResult(stable=self.stable_system(ctx.role_id), mode="m1")
        if not self.config.get_bool("enabled", True) or not self.config.get_bool("inject_enabled", True):
            return result

        specs = self._block_specs(ctx)
        # 单块裁剪
        prepared: list[dict[str, Any]] = []
        for name, header, text, budget, priority in specs:
            if not text.strip():
                continue
            trimmed = truncate_tokens(text.strip(), budget) if budget > 0 else text.strip()
            prepared.append(
                {
                    "name": name,
                    "header": header,
                    "text": trimmed,
                    "tokens": estimate_tokens(trimmed),
                    "budget": budget,
                    "priority": priority,
                }
            )

        # 总预算裁剪：从低优先级开始丢
        total_budget = self.config.get_int("inject_token_budget", 0)
        dropped: list[str] = []
        if total_budget > 0:
            while prepared and sum(b["tokens"] for b in prepared) > total_budget:
                lowest = max(prepared, key=lambda b: b["priority"])
                if lowest["priority"] == 1:
                    # 最高优先级仍超预算：直接截断
                    allowed = max(20, total_budget - (sum(b["tokens"] for b in prepared) - lowest["tokens"]))
                    lowest["text"] = truncate_tokens(lowest["text"], allowed)
                    lowest["tokens"] = estimate_tokens(lowest["text"])
                    break
                prepared.remove(lowest)
                dropped.append(lowest["name"])

        result.dropped = dropped
        # 无块不发 PREAMBLE/框架（P0-4）
        if not prepared:
            return result

        pieces = [PREAMBLE]
        for b in prepared:
            pieces.append(f"【{b['header']}】\n{b['text']}")
        text = "\n\n".join(pieces)
        result.text = text
        result.tokens = estimate_tokens(text)
        result.blocks = [
            {"name": b["name"], "tokens": b["tokens"], "chars": len(b["text"])} for b in prepared
        ]
        return result

    # ------------------------------------------------------------------ 应用
    def apply(self, req: Any, ctx: InjectContext) -> InjectionResult:
        res = self.build(ctx)
        event = getattr(ctx, "event", None)
        # 稳定块 → system_prompt（内容不变则不会破坏前缀缓存）
        if res.stable:
            current = getattr(req, "system_prompt", "") or ""
            if res.stable.strip() and res.stable.strip() not in current:
                try:
                    req.system_prompt = (current + "\n\n" + res.stable).strip()
                except Exception as exc:
                    logger.debug("写入 system_prompt 失败: %s", exc)
        # 动态块 → 临时块 / 降级 contexts / system_prompt（P0-4 重放幂等）
        channel = ""
        if res.text:
            try:
                # 重放幂等：优先检查本请求/本事件已注入过的块是否还在（build 可能受随机
                # 因素影响，如口吃；只要上一份注入原文还在，就不再追加第二份）。
                held = False
                prev_mark = None
                if event is not None:
                    prev_mark = _event_extra(event, "_hc_inject_mark", None)
                if not isinstance(prev_mark, dict):
                    prev_mark = getattr(req, "_hc_inject_mark", None)
                if isinstance(prev_mark, dict):
                    try:
                        held = _request_holds_blocks(req, prev_mark.get("blocks") or [])
                    except Exception:
                        held = False
                if not held:
                    held = _request_holds_blocks(req, [res.text])
                if not held:
                    channel = _append_injected(req, res.text)
                    if not channel:
                        logger.warning("动态注入无可用通道，本轮跳过")
            except Exception as exc:
                logger.warning("追加动态注入失败（已忽略）：%s", exc)
        # 记录重放标记：同一请求重放时原文仍在则跳过；新请求对象重新注入
        try:
            mark = {
                "req": id(req),
                "blocks": [res.text] if res.text else [],
                "stable": res.stable,
                "channel": channel,
                "umo": ctx.umo,
            }
            try:
                setattr(req, "_hc_inject_mark", mark)
            except Exception:
                pass
            if event is not None:
                _set_event_extra(event, "_hc_inject_mark", mark)
        except Exception:
            pass

        self._record(ctx, res)
        try:
            self._touch_req_ts(ctx, int(ctx.now or self.clock.ts()))
        except Exception:
            pass
        return res

    def _record(self, ctx: InjectContext, res: InjectionResult) -> None:
        ts = self.clock.ts()
        try:
            if not self.config.get_bool("injection_logs_enabled", True):
                return
            self.db.set_meta(
                f"last_injection:{ctx.umo}",
                {
                    "ts": ts,
                    "tokens": res.tokens,
                    "blocks": res.blocks,
                    "dropped": res.dropped,
                    "stable_chars": len(res.stable),
                    "mode": res.mode,
                },
            )
        except Exception:
            pass
        if self.config.get_bool("log_injection", False) or self.config.get_bool("injection_debug_log", False):
            try:
                self.db.add_injection_log(ctx.umo, res.blocks, res.tokens, mode=res.mode)
            except Exception as exc:
                logger.debug("写注入日志失败: %s", exc)
        if self.config.get_bool("injection_debug_log", False):
            max_chars = self.config.get_int("injection_debug_max_chars", 12000)
            logger.info(
                "[注入调试] umo=%s tokens=%s blocks=%s dropped=%s\n%s",
                ctx.umo,
                res.tokens,
                [b["name"] for b in res.blocks],
                res.dropped,
                res.text[:max_chars],
            )
