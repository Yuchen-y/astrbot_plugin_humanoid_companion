"""回合更新器：把一次对话的规则更新、事件记录、情绪 LLM、反思、日程/天气同步串起来。"""

from __future__ import annotations

import logging
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.models import Relation, Turn
from ..core.provider import Provider
from .body import BodyManager
from .group_style import GroupStyleManager
from .input_state import InputStateManager
from .master import MasterManager
from .mood import MoodManager
from .persona import Persona
from .psyche import PsycheManager
from .schedule import ScheduleManager
from .state import StateManager

logger = logging.getLogger("astrbot_plugin_humanoid_companion")


class Updater:
    """对话前后的状态维护。所有外部依赖可注入，便于单测。"""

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
        provider: Provider | None = None,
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
        self.provider = provider

    # ------------------------------------------------------------------ 准备
    def prepare(self, role_id: str, user_id: str, now: int | None = None) -> Relation:
        """读取关系并做时间推进（精力/社交能量恢复、情绪回落）。"""
        ts = int(now if now is not None else self.clock.ts())
        rel = self.state.get_or_create(role_id, user_id)
        asleep = False
        try:
            asleep = self.schedule.is_sleeping(role_id, ts)
        except Exception:
            asleep = False
        self.state.tick(rel, ts, asleep=asleep)
        self.mood.decay(rel, ts)
        self.state.save(rel)
        return rel

    # ------------------------------------------------------------------ 回合
    async def record_turn(
        self,
        umo: str,
        role_id: str,
        user_id: str,
        user_text: str,
        bot_text: str,
        is_group: bool = False,
        now: int | None = None,
        allow_llm: bool = True,
        observe: bool = True,
    ) -> Turn:
        ts = int(now if now is not None else self.clock.ts())
        scope = "group" if is_group else "private"
        rel = self.state.get_or_create(role_id, user_id)
        asleep = False
        try:
            asleep = self.schedule.is_sleeping(role_id, ts)
        except Exception:
            asleep = False
        self.state.tick(rel, ts, asleep=asleep)
        deltas = self.state.apply_rules(rel, user_text, bot_text, is_group, ts)
        d_mood = self.mood.apply_rule(rel, user_text, bot_text, ts, is_group=is_group)
        if d_mood:
            deltas["mood"] = round(deltas.get("mood", 0.0) + d_mood, 3)
        self.body.consume(rel, ts)
        self.mood.decay(rel, ts)
        self.state.save(rel)

        notes: list[str] = []
        # 事件记录（供 M2 记忆总结与反思使用）
        try:
            self.db.add_event(
                role_id,
                user_id,
                kind="turn",
                text=(user_text or "").strip()[:500],
                scope=scope,
                ts=ts,
                meta={"bot_text": (bot_text or "").strip()[:500], "is_group": is_group, "umo": umo},
            )
        except Exception as exc:
            logger.debug("写事件失败: %s", exc)

        # 群聊黑话/表达
        if is_group and observe:
            try:
                self.group_style.observe(role_id, scope, user_text, ts, user_id=str(user_id or ""))
                self.group_style.observe_bot_reply(role_id, scope, bot_text, ts)
            except Exception as exc:
                logger.debug("群聊表达记录失败: %s", exc)

        # 输入状态
        if observe:
            try:
                self.input_state.observe(umo, user_text, ts)
            except Exception as exc:
                logger.debug("输入状态记录失败: %s", exc)

        # 记录用户交互时间（供日程切换冷却 / 身体久坐判断）
        try:
            self.schedule.note_user_interaction(role_id, ts)
        except Exception as exc:
            logger.debug("记录用户交互时间失败: %s", exc)

        # 用户指定称呼（auto_nickname）：从文本识别「叫我 X / 以后叫我 X」并记住
        if self.config.get_bool("auto_nickname", True):
            try:
                term = self.persona.detect_nickname(user_text)
                if term:
                    self.db.set_meta(f"nickname:{role_id}:{user_id}", term)
            except Exception as exc:
                logger.debug("称呼识别失败: %s", exc)

        # 主人冒认 / 护短提示
        if self.master.is_master(user_id):
            try:
                self.master.ensure_since(ts)
            except Exception:
                pass
        if self.master.claims_master(user_id, user_text):
            notes.append("master_claim")
        if self.master.should_defend(user_text, ts):
            notes.append("master_defend")

        # 批量 LLM 情绪微调
        if allow_llm and self.mood.should_llm(role_id, user_id, is_group):
            try:
                conversation = f"对方：{user_text}\n角色：{bot_text}"
                res = await self.mood.apply_llm(rel, conversation, umo=umo, is_group=is_group)
                if res:
                    self.state.save(rel)
                    deltas.update({k: v for k, v in res.items() if k in ("mood_delta", "affinity_delta")})
                    notes.append("mood_llm")
            except Exception as exc:
                logger.debug("情绪 LLM 更新失败: %s", exc)

        return Turn(
            umo=umo,
            role_id=role_id,
            user_id=str(user_id),
            user_text=user_text or "",
            bot_text=bot_text or "",
            is_group=is_group,
            deltas=deltas,
            notes=notes,
            ts=ts,
        )

    # ------------------------------------------------------------------ 周期任务
    async def maybe_reflect(self, role_id: str, umo: str = "", now: int | None = None) -> dict[str, Any]:
        if self.provider is None:
            return {}
        try:
            if not self.psyche.should_reflect(role_id, now):
                return {}
            return await self.psyche.reflect(role_id, umo=umo, now=now)
        except Exception as exc:
            logger.debug("反思失败: %s", exc)
            return {}

    async def maybe_schedule(self, role_id: str, umo: str = "", now: int | None = None) -> None:
        try:
            await self.schedule.ensure_today(role_id, umo=umo, now=now)
            try:
                await self.schedule.maybe_refresh(role_id, umo=umo, now=now)
            except Exception as exc:
                logger.debug("日程重排失败: %s", exc)
            self.schedule.sync_process(role_id, now)
            self.body.note_meal(role_id, now)
        except Exception as exc:
            logger.debug("日程同步失败: %s", exc)
        try:
            await self.weather.refresh(role_id, now)
        except Exception as exc:
            logger.debug("天气刷新失败: %s", exc)
