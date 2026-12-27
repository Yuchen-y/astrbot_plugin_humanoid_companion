"""记忆总结：把一段会话事件交给 LLM 产出摘要、断言、承诺、未完成话题与自身体验。

对应 docs/M2_MEMORY.md §3.4。可靠性：重试/退避、每小时/每日限额、并发、熔断、隔离。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..core.provider import parse_json_object
from ..core.textutil import estimate_tokens, truncate
from .audience import cfg_flag, cfg_int, cfg_str, derive_audience, parse_umo
from .classify import (
    classify_assertion,
    redact_sensitive,
    user_allows_public,
)

SUMMARY_SYSTEM = """你是一个长期记忆整理器。把给定的一段对话整理成结构化记忆。
只输出 JSON，不要输出任何解释或代码块标记。格式：
{
  "summary": "本段摘要（中文，≤1200 字，按时间顺序，保留关键事实与情绪）",
  "assertions": [{
    "about": "user|bot|group|other",
    "subject_id": "该条关于谁（用户ID，不知道就留空）",
    "dimension": "preference|experience|relation|plan|trait|boundary|promise|other",
    "statement": "一条清晰的事实陈述（第三人称或明确主语）",
    "polarity": "positive|negative",
    "confidence": 0.0-1.0,
    "durability": "ephemeral|short|normal|durable|pinned",
    "sensitivity": "normal|private|secret",
    "audience": "global|user|group|private",
    "cross_scene_safe": false,
    "epistemic": "direct_fact|joke_or_sarcasm|roleplay|hypothetical|third_party_report|fleeting_mood"
  }],
  "promises": [{"text": "承诺/约定内容", "due_at": "ISO8601 或 null", "about": "user|bot|group"}],
  "topics": ["话题关键词"],
  "self_experience": "你（角色）在这段对话里自身的感受/体验，≤200字",
  "relation_hints": [{"about": "user|other", "target": "对象", "kind": "friend|family|colleague|...", "note": "说明"}]
}
要求：
- 只记录对话中真实出现的信息，不要编造；
- 敏感/亲密/明确要求保密的内容 sensitivity 设为 private 或 secret；
- 用户明确说“可以公开/可以跟大家说”的才设 cross_scene_safe=true；
- 玩笑/假设/角色扮演/转述他人要标对 epistemic；
- assertions 最多 6 条，宁缺毋滥。"""


def _row_keys(ev: Any) -> tuple[str, ...]:
    """兼容 sqlite3.Row / dict / 对象的字段名集合。"""
    try:
        return tuple(ev.keys())  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        return tuple(vars(ev).keys())
    except Exception:
        return ()


def _row_get(ev: Any, key: str, default: Any = "") -> Any:
    try:
        return ev[key]
    except Exception:
        pass
    try:
        return ev.get(key, default)  # type: ignore[attr-defined]
    except Exception:
        pass
    return getattr(ev, key, default)


def _speaker_label(is_bot: Any, sender_name: Any, user_id: Any = "") -> str:
    """事件说话人标签：用昵称，不把 QQ 号写进摘要提示（避免明文/被脱敏成[号码]）。"""
    try:
        bot = int(is_bot or 0)
    except Exception:
        bot = 0
    if bot:
        return "你(角色)"
    name = str(sender_name or "").strip()
    if name:
        return f"用户「{name}」"
    return "用户"


@dataclass
class SummaryOutcome:
    ok: bool = False
    reason: str = ""
    summary_id: int = 0
    summary: str = ""
    assertions: list[dict[str, Any]] = field(default_factory=list)
    promises: list[dict[str, Any]] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    self_experience: str = ""
    relation_hints: list[dict[str, Any]] = field(default_factory=list)
    event_count: int = 0
    tokens: int = 0
    model: str = ""
    raw_text: str = ""


_PERSON_PREFIXES = ("群内其他成员", "群内成员", "群成员", "群友", "用户", "成员")
_PERSON_GENERIC = {"用户", "对方", "ta", "TA", "他", "她", "群友", "大家", "群成员", "群内其他成员", "成员"}
_BOT_TARGET_WORDS = {"你", "bot", "AI", "助手", "自己"}


def resolve_person_target(
    target: str,
    about: str,
    *,
    user_ids: set[str],
    user_names: dict[str, str],
    primary_user: str,
    bot_name: str = "",
) -> tuple[str, str]:
    """把 relation_hints 的 target 解析成 (user_id, nickname)。

    - 指向角色（“角色…/你/bot/助手/自己”或 bot_name）的一律忽略；
    - 先按昵称匹配本窗口发言人，再按文本里的 QQ 号匹配（“用户2956558598”“清清(3499132069)”）；
    - about=user 或泛称（“用户/对方/TA/群友…”）回落到 primary_user；
    - 其余无法归属的目标（多为群聊里的路人昵称）跳过，避免全部挂到 primary_user 名下。
    """
    t = str(target or "").strip()
    if not t:
        return "", ""
    bot = str(bot_name or "").strip()
    if t in _BOT_TARGET_WORDS or t.startswith("角色") or (bot and (t == bot or t.startswith(bot))):
        return "", ""
    name = t
    for pref in _PERSON_PREFIXES:
        if name.startswith(pref):
            name = name[len(pref):].strip()
            break
    name = re.split(r"[（(]", name, 1)[0].strip()
    uid = ""
    # 1) 昵称匹配（精确优先，其次包含）
    if name and name not in _PERSON_GENERIC and len(name) >= 2:
        for cand, nm in user_names.items():
            if nm and nm == name:
                uid = cand
                break
        if not uid:
            for cand, nm in user_names.items():
                if nm and (nm in name or name in nm):
                    uid = cand
                    break
    # 2) 文本中的 QQ 号（优先本窗口发言人，其次任意显式号码）
    if not uid:
        nums = re.findall(r"\d{5,12}", t)
        for n in nums:
            if n in user_ids:
                uid = n
                break
        if not uid and nums:
            uid = nums[0]
    if not uid and about == "user":
        uid = primary_user
    if not uid and name in _PERSON_GENERIC:
        uid = primary_user
    if not uid:
        return "", ""
    nickname = user_names.get(uid, "") or name
    if nickname in _PERSON_GENERIC:
        nickname = ""
    return uid, nickname


class Summarizer:
    """按会话总结事件 → 写 summaries / 断言 / 未完成话题 / 人物卡线索。"""

    def __init__(self, config: Any, db: Any, clock: Any, provider: Any, store: Any) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.provider = provider
        self.store = store
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ 配置
    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def _str(self, key: str, default: str = "") -> str:
        return cfg_str(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    # ------------------------------------------------------------------ 触发判定
    def _coalesce_ready(self, role_id: str, umo: str) -> tuple[bool, str]:
        """静默合并：会话仍在持续时等待 quiet 秒；超过 max_wait 则强制触发。"""
        quiet = max(0, self._int("summary_coalesce_quiet_seconds", 0))
        if quiet <= 0:
            return True, "ok"
        t = self.now()
        try:
            rows = self.store.recent_events(role_id, umo, limit=1, unsummarized=False)
        except Exception:
            rows = []
        last_ts = int(rows[-1]["ts"] or 0) if rows else 0
        if not last_ts or (t - last_ts) >= quiet:
            return True, "ok"
        max_wait = max(0, self._int("summary_coalesce_max_wait_seconds", 600))
        if max_wait > 0:
            try:
                pending = self.store.recent_events(role_id, umo, limit=500, unsummarized=True)
            except Exception:
                pending = []
            first_ts = int(pending[0]["ts"] or 0) if pending else 0
            if first_ts and (t - first_ts) >= max_wait:
                return True, "ok"
        return False, "COALESCING"

    def _day_key(self) -> str:
        return self.clock.day_key(self.now()) if hasattr(self.clock, "day_key") else str(self.now() // 86400)

    def _token_budget_ok(self) -> bool:
        limit = max(0, self._int("summary_daily_max_tokens", 0))
        if limit <= 0:
            return True
        return self._day_budget_used() < limit

    def _day_budget_used(self) -> int:
        meta = self.db.get_meta(f"memory.summary_tokens.{self._day_key()}", {}) or {}
        return int(meta.get("tokens", 0) or 0) if isinstance(meta, dict) else 0

    def _bump_tokens(self, tokens: int, prompt_tokens: int = 0) -> None:
        total = max(0, int(tokens or 0)) + max(0, int(prompt_tokens or 0))
        if total <= 0:
            return
        try:
            key = f"memory.summary_tokens.{self._day_key()}"
            meta = self.db.get_meta(key, {}) or {}
            if not isinstance(meta, dict):
                meta = {}
            meta["tokens"] = int(meta.get("tokens", 0) or 0) + total
            self.db.set_meta(key, meta)
        except Exception:
            pass

    def _worthwhile(self, events: list[Any]) -> bool:
        """价值门控：全是低信息寒暄时不做总结（force 或关闭开关时跳过）。"""
        if not self._flag("summary_worthiness_gate_enabled", True):
            return True
        from .guards import is_low_information

        for ev in events:
            text = str(ev["text"] or "").strip()
            if not text:
                continue
            if len(text) >= 2 and not is_low_information(text):
                return True
        return False

    def should_summarize(self, role_id: str, umo: str) -> tuple[bool, str]:
        if not self._flag("memory_enabled", True):
            return False, "DISABLED"
        if not self._flag("summary_enabled", True):
            return False, "DISABLED"
        unsummarized = self.store.count_unsummarized(role_id, umo)
        min_events = max(1, self._int("summary_min_events", 8))
        if unsummarized >= min_events:
            ok, why = self._coalesce_ready(role_id, umo)
            return (True, "min_events") if ok else (False, why)
        if unsummarized <= 0:
            return False, "NO_EVENTS"
        interval = max(1, self._int("summary_trigger_interval_minutes", 30)) * 60
        last = self.store.last_summary(role_id, umo)
        last_ts = int(last["created_at"]) if last is not None else 0
        if self.now() - last_ts >= interval:
            ok, why = self._coalesce_ready(role_id, umo)
            return (True, "interval") if ok else (False, why)
        return False, "NOT_ENOUGH"

    # ------------------------------------------------------------------ 熔断/隔离
    def circuit_open(self, umo: str) -> bool:
        meta = self.db.get_meta(f"memory.circuit.{umo}", {}) or {}
        fails = int(meta.get("fails", 0))
        opened_at = int(meta.get("opened_at", 0))
        threshold = max(1, self._int("summary_failure_circuit_threshold", 5))
        if fails < threshold:
            return False
        # 熔断 30 分钟后自动半开重试
        return (self.now() - opened_at) < 1800

    def _record_failure(self, umo: str) -> None:
        meta = self.db.get_meta(f"memory.circuit.{umo}", {}) or {}
        meta["fails"] = int(meta.get("fails", 0)) + 1
        meta["opened_at"] = self.now()
        self.db.set_meta(f"memory.circuit.{umo}", meta)

    def _reset_failure(self, umo: str) -> None:
        self.db.delete_meta(f"memory.circuit.{umo}")

    def _quarantine(self, role_id: str, umo: str, error: str) -> None:
        items = self.db.get_meta("memory.quarantine", []) or []
        items.append({"role_id": role_id, "umo": umo, "error": error[:200], "ts": self.now()})
        self.db.set_meta("memory.quarantine", items[-50:])

    # ------------------------------------------------------------------ 限额
    def _rate_ok(self, umo: str) -> bool:
        hour_key = self.clock.hour_key(self.now()) if hasattr(self.clock, "hour_key") else str(self.now() // 3600)
        day_key = self.clock.day_key(self.now()) if hasattr(self.clock, "day_key") else str(self.now() // 86400)
        meta = self.db.get_meta(f"memory.summary_calls.{umo}", {}) or {}
        hour_calls = int(meta.get(hour_key, 0))
        per_hour = self._int("summary_max_calls_per_session_hour", 24)
        if per_hour > 0 and hour_calls >= per_hour:
            return False
        daily_calls = int(meta.get(f"day:{day_key}", 0))
        daily_max = self._int("summary_daily_max_calls", 0)
        if daily_max > 0 and daily_calls >= daily_max:
            return False
        return True

    def _bump_calls(self, umo: str) -> None:
        hour_key = self.clock.hour_key(self.now()) if hasattr(self.clock, "hour_key") else str(self.now() // 3600)
        day_key = self.clock.day_key(self.now()) if hasattr(self.clock, "day_key") else str(self.now() // 86400)
        meta = self.db.get_meta(f"memory.summary_calls.{umo}", {}) or {}
        # 只保留最近 24 个小时键
        for k in list(meta.keys()):
            if k not in (hour_key, f"day:{day_key}") and not str(k).startswith("day:"):
                if str(k) != hour_key:
                    meta.pop(k, None)
        meta[hour_key] = int(meta.get(hour_key, 0)) + 1
        meta[f"day:{day_key}"] = int(meta.get(f"day:{day_key}", 0)) + 1
        self.db.set_meta(f"memory.summary_calls.{umo}", meta)

    # ------------------------------------------------------------------ 组装输入
    def build_prompt(
        self,
        role_id: str,
        umo: str,
        events: list[Any],
        *,
        cross_ctx: list[dict[str, Any]] | None = None,
        recent: list[str] | None = None,
        segments: list[list[Any]] | None = None,
    ) -> str:
        _p, _mt, sid = parse_umo(umo)
        channel = "group" if "Group" in str(umo) else "private"
        lines: list[str] = []
        lines.append(f"会话类型：{'群聊' if channel == 'group' else '私聊'}")
        lines.append(f"当前时间：{self.clock.time_text(self.now()) if hasattr(self.clock, 'time_text') else self.now()}")
        lines.append("说明：用昵称（或「用户」「对方」）指代聊天对象，不要在摘要里写 QQ 号、群号等长数字。")
        if recent:
            lines.append("近期已提取的事实（避免重复）：")
            for r in recent[:8]:
                lines.append(f"- {r}")
        if cross_ctx:
            lines.append("邻近会话的语境（只作参考，不要把别处的内容写成当前会话发生的事）：")
            for c in cross_ctx[:6]:
                who = _speaker_label(c.get("is_bot"), c.get("sender_name"), c.get("sender_id"))
                lines.append(f"- [{c.get('channel')}] {who}: {truncate(str(c.get('text') or ''), 120)}")
        lines.append("待整理的事件（按时间顺序）：")
        segs = segments if segments else [events]
        for idx, seg in enumerate(segs):
            if len(segs) > 1:
                lines.append(f"—— 话题段 {idx + 1} ——")
            for ev in seg:
                who = _speaker_label(
                    ev["is_bot"] if "is_bot" in _row_keys(ev) else 0,
                    _row_get(ev, "sender_name", ""),
                    _row_get(ev, "user_id", ""),
                )
                t = int(ev["ts"] or 0)
                text = truncate(str(ev["text"] or ""), 300)
                lines.append(f"[{t}] {who}: {text}")
        return "\n".join(lines)

    def _segment_events(self, events: list[Any]) -> list[list[Any]]:
        """话题分段：时间间隔 >= 30 分钟或出现换话题提示词时切段。"""
        if not events:
            return []
        cues = ("另外", "对了", "还有一件事", "换个话题", "再说一个", "顺便", "话说")
        segs: list[list[Any]] = []
        cur: list[Any] = []
        for ev in events:
            text = str(ev["text"] or "")
            ts = int(ev["ts"] or 0)
            new_seg = False
            if cur:
                prev_ts = int(cur[-1]["ts"] or 0)
                if ts and prev_ts and (ts - prev_ts) >= 1800:
                    new_seg = True
                if any(c in text for c in cues):
                    new_seg = True
            if new_seg and cur:
                segs.append(cur)
                cur = []
            cur.append(ev)
        if cur:
            segs.append(cur)
        return segs or [events]

    # ------------------------------------------------------------------ 解析
    def _parse(self, text: str) -> dict[str, Any]:
        data = parse_json_object(text)
        if isinstance(data, dict):
            return data
        # 兜底：只拿到文本摘要
        max_summary = max(50, self._int("summary_max_summary_chars", 1200))
        return {"summary": str(text or "").strip()[:max_summary], "assertions": []}

    # ------------------------------------------------------------------ 主流程
    async def summarize(
        self,
        role_id: str,
        umo: str,
        *,
        force: bool = False,
        only_unsummarized: bool = True,
        drain_imported: bool = False,
    ) -> SummaryOutcome:
        out = SummaryOutcome()
        if not self._flag("memory_enabled", True):
            out.reason = "DISABLED"
            return out
        if not self._flag("summary_enabled", True) and not force:
            out.reason = "DISABLED"
            return out
        if self.provider is None:
            out.reason = "NO_PROVIDER"
            return out
        if self.circuit_open(umo):
            out.reason = "CIRCUIT_OPEN"
            return out
        if not force and not self._rate_ok(umo):
            out.reason = "RATE_LIMITED"
            return out
        if not force and not self._token_budget_ok():
            out.reason = "DAILY_TOKEN_LIMIT"
            return out
        if not force:
            ok, why = self.should_summarize(role_id, umo)
            if not ok:
                out.reason = why
                return out

        max_events = max(1, self._int("summary_max_events_per_summary", 40))
        rows = self.store.recent_events(
            role_id, umo, limit=max_events, unsummarized=only_unsummarized
        )
        if not rows:
            out.reason = "NO_EVENTS"
            return out
        # 排除低信息且被抑制的事件
        events = [r for r in rows if not _event_suppressed(r)]
        if not events:
            # 全部被抑制：直接标记为已总结，避免卡住
            self.store.mark_events_summarized([int(r["id"]) for r in rows], 0, self.now())
            out.reason = "ALL_SUPPRESSED"
            return out

        # 输入字符上限：从最早事件开始截
        max_chars = max(500, self._int("summary_max_input_chars", 6000))
        total = 0
        selected: list[Any] = []
        for ev in events:
            total += len(str(ev["text"] or ""))
            if selected and total > max_chars:
                break
            selected.append(ev)
        events = selected

        if not force and not self._worthwhile(events):
            out.reason = "NOT_WORTHY"
            return out

        cross_ctx: list[dict[str, Any]] = []
        if self._flag("cross_window_recent_continuity_enabled", True):
            try:
                from .guards import cross_window_context

                cross_ctx = cross_window_context(
                    self.store, role_id, umo, self.config, self.now(),
                    channel="group" if "Group" in str(umo) else "private",
                )
            except Exception:
                cross_ctx = []
        recent: list[str] = []
        if self._flag("recent_fact_guard_enabled", True):
            try:
                from .guards import recent_facts

                recent = recent_facts(self.store, role_id, cfg=self.config, now=self.now())
            except Exception:
                recent = []

        segments: list[list[Any]] | None = None
        if self._flag("summary_topic_segmentation_enabled", True):
            try:
                segments = self._segment_events(events)
            except Exception:
                segments = None
        prompt = self.build_prompt(role_id, umo, events, cross_ctx=cross_ctx, recent=recent, segments=segments)
        if len(prompt) > max_chars + 2000:
            prompt = prompt[: max_chars + 2000]

        max_retries = max(0, self._int("summary_max_retries", 3))
        backoff = max(0, self._int("summary_retry_backoff_seconds", 60))
        last_err = ""
        raw_text = ""
        tokens = 0
        model = ""
        day_budget_before = self._day_budget_used()
        prompt_tokens = int(estimate_tokens(prompt) or 0)
        for attempt in range(max_retries + 1):
            self._bump_calls(umo)
            try:
                res = await self.provider.chat(
                    prompt,
                    system_prompt=SUMMARY_SYSTEM,
                    umo=umo,
                    provider_name=self._str("memory_llm_provider_id", ""),
                    purpose="memory_summary",
                )
            except Exception as exc:  # pragma: no cover - provider 内部已捕获
                res = None
                last_err = f"{type(exc).__name__}: {exc}"
            if res is not None and getattr(res, "ok", False) and str(getattr(res, "text", "") or "").strip():
                raw_text = str(res.text or "")
                usage = getattr(res, "usage", {}) or {}
                tokens = int(usage.get("input_other", 0) or 0) + int(usage.get("output", 0) or 0)
                model = str(getattr(res, "model", "") or "")
                break
            last_err = str(getattr(res, "detail", "") or getattr(res, "reason", "") or last_err)
            if attempt < max_retries and backoff > 0:
                await asyncio.sleep(min(backoff, 5))

        if not raw_text:
            self._record_failure(umo)
            if self._flag("summary_quarantine_auto_retry_days", 7) is not None:
                self._quarantine(role_id, umo, last_err)
            out.reason = "LLM_FAILED"
            out.raw_text = last_err
            return out

        self._reset_failure(umo)
        try:
            self._bump_tokens(tokens, prompt_tokens)
        except Exception:
            pass
        parsed = self._parse(raw_text)
        max_summary = max(50, self._int("summary_max_summary_chars", 1200))
        max_self = max(20, self._int("summary_self_experience_max_chars", 200))
        summary_text = redact_sensitive(str(parsed.get("summary") or "").strip(), self.config)[:max_summary]
        self_exp = redact_sensitive(str(parsed.get("self_experience") or "").strip(), self.config)[:max_self]
        topics = [str(t) for t in (parsed.get("topics") or []) if str(t).strip()][:10]

        channel = "group" if "Group" in str(umo) else "private"
        _p, _mt, sid = parse_umo(umo)
        peer_id = sid
        from_ts = int(events[0]["ts"] or 0)
        to_ts = int(events[-1]["ts"] or 0)
        user_ids = {str(e["user_id"] or "") for e in events if not int(e["is_bot"] or 0)}
        user_ids.discard("")
        # 确定性取「最后一位发言人」作为 primary_user（set 顺序不稳定，旧逻辑随机）
        primary_user = ""
        for e in events:
            if not int(e["is_bot"] or 0) and str(e["user_id"] or ""):
                primary_user = str(e["user_id"])
        user_names: dict[str, str] = {}
        for e in events:
            uid = str(e["user_id"] or "")
            if not uid or uid not in user_ids:
                continue
            nm = str(e["sender_name"] or "").strip()
            if nm and uid not in user_names:
                user_names[uid] = nm

        # 先写 summary 记录（事件还没标记）
        sid_summary = self.store.insert_summary(
            role_id,
            umo,
            from_ts=from_ts,
            to_ts=to_ts,
            text=summary_text,
            assertions=[],
            tokens=tokens,
            model=model,
            channel=channel,
            peer_id=peer_id,
            event_count=len(events),
            self_experience=self_exp,
            user_id=primary_user,
        )

        # 断言 → 写记忆（走统一写入/合并）
        from .writer import MemoryWriter

        writer = MemoryWriter(self.config, self.db, self.clock, self.store)
        written: list[dict[str, Any]] = []
        raw_assertions = parsed.get("assertions") or []
        if not isinstance(raw_assertions, list):
            raw_assertions = []
        max_per_batch = max(1, self._int("assertions_max_per_batch", 6))
        source_text = "\n".join(str(e["text"] or "") for e in events)
        evidence_n = max(0, self._int("summary_evidence_events", 12))
        evidence_ids = [int(e["id"]) for e in (events[-evidence_n:] if evidence_n > 0 else events)]
        min_conf = float(self._int("write_min_confidence", 0) or 0)
        try:
            min_conf = float(self._str("write_min_confidence", "0.55") or 0.55)
        except Exception:
            min_conf = 0.55
        assertions_on = self._flag("assertions_enabled", True)
        for item in (raw_assertions if assertions_on else [])[:max_per_batch]:
            if not isinstance(item, dict):
                continue
            item = dict(item)
            if not item.get("subject_id"):
                about = str(item.get("about") or "user")
                if about == "user" and primary_user:
                    item["subject_id"] = primary_user
                elif about == "bot":
                    item["subject_id"] = ""
            item = classify_assertion(item, source_text=source_text, channel=channel, cfg=self.config)
            if not item.get("statement"):
                continue
            if item["confidence"] < min_conf:
                continue
            try:
                res_write = writer.write_assertion(
                    role_id,
                    item,
                    umo=umo,
                    channel=channel,
                    peer_id=peer_id,
                    platform=_p,
                    sender_id=item.get("subject_id") or primary_user,
                    event_ids=evidence_ids,
                    source="summary",
                    ts=self.now(),
                )
            except Exception:
                res_write = {}
            written.append({"assertion": item, "write": res_write})

        # 承诺 / 未完成话题
        for p in (parsed.get("promises") or [])[:6]:
            if not isinstance(p, dict):
                continue
            text_p = str(p.get("text") or "").strip()
            if not text_p:
                continue
            due_at = _parse_due(p.get("due_at"))
            about = str(p.get("about") or "user")
            subject = primary_user if about == "user" else ""
            aud, sens = derive_audience(
                sensitivity="normal",
                provenance_channels=[channel],
                has_subject=bool(subject),
            ), "normal"
            if channel == "group":
                aud = "group"
            else:
                aud = "user" if subject else "global"
            self.store.add_open_loop(
                role_id,
                topic=text_p,
                kind="promise",
                due_at=due_at,
                user_id=subject,
                audience=aud,
                subject_user_id=subject,
                sensitivity=sens,
                cross_scene_safe=(channel == "group"),
                origin_umo=umo,
                origin_channel=channel,
                origin_peer_id=peer_id,
                source_event_id=int(events[-1]["id"]),
                ts=self.now(),
            )
        for t in topics[:4]:
            self.store.add_open_loop(
                role_id,
                topic=t,
                kind="topic",
                user_id=primary_user if channel == "private" else "",
                audience="user" if (channel == "private" and primary_user) else "group",
                subject_user_id=primary_user if channel == "private" else "",
                sensitivity="normal",
                cross_scene_safe=(channel == "group"),
                origin_umo=umo,
                origin_channel=channel,
                origin_peer_id=peer_id,
                source_event_id=int(events[-1]["id"]),
                ts=self.now(),
            )

        # 人物线索：按 target 归属到真实 QQ；指向角色/无法归属的跳过
        for hint in (parsed.get("relation_hints") or [])[:4]:
            if not isinstance(hint, dict):
                continue
            target = str(hint.get("target") or "").strip()
            if not target:
                continue
            about = str(hint.get("about") or "").strip().lower()
            person_id, nickname = resolve_person_target(
                target,
                about,
                user_ids=user_ids,
                user_names=user_names,
                primary_user=primary_user,
                bot_name=self._str("bot_name", ""),
            )
            if not person_id:
                continue
            self.store.upsert_person(
                role_id,
                person_id,
                nickname=nickname,
                summary=str(hint.get("note") or "")[:200],
                facts=[f"{hint.get('kind', '')}:{target}"],
                confidence=0.5,
                evidence_count=1,
                ts=self.now(),
            )

        # 自身体验 → 一条 global 记忆（摘要）
        if self_exp and self._flag("summary_self_experience_enabled", True):
            try:
                writer.write_assertion(
                    role_id,
                    {
                        "about": "bot",
                        "subject_id": "",
                        "dimension": "experience",
                        "statement": self_exp,
                        "polarity": "positive",
                        "confidence": 0.6,
                        "durability": "short",
                        "sensitivity": "normal",
                        "audience": "global",
                        "cross_scene_safe": True,
                        "epistemic": "direct_fact",
                    },
                    umo=umo,
                    channel=channel,
                    peer_id=peer_id,
                    platform=_p,
                    sender_id="",
                    event_ids=evidence_ids,
                    source="self_experience",
                    ts=self.now(),
                )
            except Exception:
                pass

        # 标记事件已总结
        self.store.mark_events_summarized([int(e["id"]) for e in events], sid_summary, self.now())
        # 回填 summary 的断言列表
        try:
            self.db._exec(
                "UPDATE summaries SET assertions_json=? WHERE id=?",
                (json.dumps([w["assertion"] for w in written], ensure_ascii=False), sid_summary),
            )
        except Exception:
            pass

        out.ok = True
        out.reason = "OK"
        out.summary_id = sid_summary
        out.summary = summary_text
        out.assertions = [w["assertion"] for w in written]
        out.promises = [p for p in (parsed.get("promises") or []) if isinstance(p, dict)]
        out.topics = topics
        out.self_experience = self_exp
        out.relation_hints = [h for h in (parsed.get("relation_hints") or []) if isinstance(h, dict)]
        out.event_count = len(events)
        out.tokens = tokens
        out.model = model
        out.raw_text = raw_text
        return out


def _event_suppressed(row: Any) -> bool:
    try:
        meta = json.loads(row["meta_json"] or "{}")
    except Exception:
        meta = {}
    if not isinstance(meta, dict):
        return False
    return bool(meta.get("suppress")) or bool(meta.get("relevance") == "low")


def _parse_due(value: Any) -> int:
    """把 ISO8601 / 时间戳 / 中文“明天”等转成 unix 秒；失败返回 0。"""
    if value in (None, "", 0, "null"):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    if s.isdigit():
        return int(s)
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except Exception:
        pass
    import time as _t

    now = _t.time()
    if "明天" in s:
        return int(now + 86400)
    if "后天" in s:
        return int(now + 2 * 86400)
    if "下周" in s:
        return int(now + 7 * 86400)
    return 0
