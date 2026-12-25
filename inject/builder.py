"""注入构造：稳定块（system_prompt）+ 动态块（extra_user_content_parts 临时块）。

设计：
- 角色卡等长期不变的内容追加到 req.system_prompt（内容稳定，利于上游前缀缓存）。
- 当前状态/关系/日程/心事等每轮变化的内容，用 TextPart.mark_as_temp() 追加到
  req.extra_user_content_parts，不写入对话历史、不修改 req.contexts / req.prompt。
- 所有块按 token 预算裁剪；超预算时按优先级从低到高丢弃。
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
from ..roleplay.persona import Persona
from ..roleplay.psyche import PsycheManager
from ..roleplay.schedule import ScheduleManager
from ..roleplay.state import StateManager

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

PREAMBLE = "（以下是你此刻的实时状态与感受，请自然地体现在回复里，不要逐条复述，也不要提及这些说明。）"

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

    # ------------------------------------------------------------------ 稳定块
    def stable_system(self) -> str:
        if not self.config.get_bool("system_stable_enabled", True):
            return ""
        return self.persona.system_prompt()

    # ------------------------------------------------------------------ 动态块
    def _block_specs(self, ctx: InjectContext) -> list[tuple[str, str, str, int, int]]:
        """返回 (name, header, text, budget_tokens, priority)，priority 越小越重要。"""
        ts = int(ctx.now or self.clock.ts())
        rel = self.state.get_or_create(ctx.role_id, ctx.user_id)
        specs: list[tuple[str, str, str, int, int]] = []

        # 1. 当前状态（最高优先级）
        state_parts: list[str] = []
        state_desc = self.state.describe(rel, ts)
        if state_desc:
            state_parts.append(state_desc)
        mood_desc = self.mood.describe(rel)
        if mood_desc:
            state_parts.append(mood_desc)
        if state_parts:
            specs.append(
                (
                    "state",
                    "当前状态",
                    "\n".join(state_parts),
                    max(60, self.config.get_int("inject_state_block_tokens", 200)),
                    1,
                )
            )

        # 2. 身体与日程
        body_parts: list[str] = []
        if self.config.get_bool("life_enabled", True):
            sched = self.schedule.describe(ctx.role_id, ts)
            if sched:
                body_parts.append(sched)
            body_desc = self.body.describe(ctx.role_id, rel, ts)
            if body_desc:
                body_parts.append(body_desc)
            energy = self.body.energy_text(rel)
            if energy:
                body_parts.append(energy)
        if body_parts:
            mode = self.config.get_str("inject_activity_context") or "medium"
            budget = ACTIVITY_BUDGET.get(mode, 300)
            specs.append(("body", "身体与日程", "\n".join(body_parts), budget, 2))

        # 3. 心事与自我
        psyche_text = self.psyche.describe(ctx.role_id, ctx.user_id, rel, ts)
        if psyche_text:
            specs.append(("psyche", "心事与自我", psyche_text, 200, 3))

        # 4. 关系与特殊身份
        rel_parts: list[str] = []
        hint = self.persona.relation_hint(ctx.user_id)
        if hint:
            rel_parts.append(hint)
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

        # 5. 群聊氛围
        if ctx.is_group:
            group_text = self.group_style.describe(ctx.role_id, "group", ctx.user_text)
            if group_text:
                specs.append(("group", "群聊氛围", group_text, 200, 11))

        # 6. 对方状态
        input_text = self.input_state.describe(ctx.umo, ts)
        if input_text:
            specs.append(("input", "对方状态", input_text, 100, 12))

        # 7. 记忆块（M2）：按固定槽位优先级插入，覆盖注入器给的低优先级
        for name, header, text, budget, priority in ctx.memory_blocks or []:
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

        return specs

    def build(self, ctx: InjectContext) -> InjectionResult:
        result = InjectionResult(stable=self.stable_system(), mode="m1")
        if not self.config.get_bool("enabled", True) or not self.config.get_bool("inject_enabled", True):
            return result
        if not ctx.role_id:
            ctx.role_id = self.config.role_for(ctx.user_id)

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

        if not prepared:
            result.dropped = dropped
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
        result.dropped = dropped
        return result

    # ------------------------------------------------------------------ 应用
    def apply(self, req: Any, ctx: InjectContext) -> InjectionResult:
        res = self.build(ctx)
        # 稳定块 → system_prompt（内容不变则不会破坏前缀缓存）
        if res.stable:
            current = getattr(req, "system_prompt", "") or ""
            if res.stable.strip() and res.stable.strip() not in current:
                try:
                    req.system_prompt = (current + "\n\n" + res.stable).strip()
                except Exception as exc:
                    logger.debug("写入 system_prompt 失败: %s", exc)
        # 动态块 → extra_user_content_parts 临时块
        if res.text:
            try:
                part = make_temp_part(res.text)
                parts = getattr(req, "extra_user_content_parts", None)
                if parts is None:
                    parts = []
                    try:
                        req.extra_user_content_parts = parts
                    except Exception:
                        parts = None
                if parts is not None:
                    parts.append(part)
            except Exception as exc:
                logger.warning("追加动态注入失败: %s", exc)

        self._record(ctx, res)
        return res

    def _record(self, ctx: InjectContext, res: InjectionResult) -> None:
        ts = self.clock.ts()
        try:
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
