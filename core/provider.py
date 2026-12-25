"""LLM 调用封装：统一超时、重试、日预算、JSON 解析与失败原因码。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import Config
from .errors import (
    LLM_BUDGET_EXHAUSTED,
    LLM_FAILED,
    LLM_TIMEOUT,
    NO_PROVIDER,
    PARSE_FAILED,
)
from .textutil import first_json_object

logger = logging.getLogger("astrbot_plugin_humanoid_companion")


@dataclass
class LLMResult:
    ok: bool
    text: str = ""
    reason: str = ""
    detail: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    raw: Any = None
    latency_ms: int = 0


class Provider:
    """对 AstrBot Context 的 LLM 能力做一层薄封装。

    `context` 可以是真实 AstrBot Context，也可以是测试注入的假对象；
    `chat_fn` 可直接注入一个 `async (prompt, system_prompt, model) -> str` 用于单测。
    """

    def __init__(
        self,
        config: Config,
        db: Any = None,
        context: Any = None,
        chat_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.context = context
        self._chat_fn = chat_fn
        self._daily_calls: dict[str, int] = {}

    # ------------------------------------------------------------------ 预算
    def _day_key(self) -> str:
        return time.strftime("%Y-%m-%d")

    def calls_today(self) -> int:
        if self.db is not None:
            try:
                stored = self.db.get_meta(f"llm_calls:{self._day_key()}", 0)
                return int(stored or 0)
            except Exception:
                pass
        return self._daily_calls.get(self._day_key(), 0)

    def _inc_calls(self) -> None:
        key = f"llm_calls:{self._day_key()}"
        n = self.calls_today() + 1
        self._daily_calls[self._day_key()] = n
        if self.db is not None:
            try:
                self.db.set_meta(key, n)
            except Exception:
                pass

    def budget_ok(self) -> tuple[bool, int, int]:
        budget = self.config.get_int("llm_daily_call_budget", 0)
        used = self.calls_today()
        if budget <= 0:
            return True, used, budget
        return used < budget, used, budget

    # ------------------------------------------------------------------ 解析 provider
    def _resolve_provider(self, umo: str = "", provider_name: str = "") -> Any:
        if self.context is None:
            return None
        try:
            if provider_name:
                getter = getattr(self.context, "get_provider_by_id", None)
                if callable(getter):
                    p = getter(provider_name)
                    if p is not None:
                        return p
            getter = getattr(self.context, "get_using_provider", None)
            if callable(getter):
                return getter(umo or None)
        except Exception as exc:
            logger.debug("获取 provider 失败: %s", exc)
        return None

    def _fallback_name(self) -> str:
        return self.config.get_str("llm_fallback_provider_name").strip()

    def _resolve_model(self, provider: Any, provider_name: str = "") -> str | None:
        model = self.config.get_str("llm_model").strip()
        if model:
            return model
        try:
            name = provider_name or getattr(provider, "meta", None)
            if name is None:
                return None
        except Exception:
            return None
        return None

    # ------------------------------------------------------------------ 调用
    async def chat(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        umo: str = "",
        provider_name: str = "",
        purpose: str = "general",
        timeout: float | None = None,
        max_tokens: int = 0,
        temperature: float | None = None,
    ) -> LLMResult:
        ok, used, budget = self.budget_ok()
        if not ok:
            return LLMResult(
                ok=False,
                reason=LLM_BUDGET_EXHAUSTED,
                detail=f"今日 LLM 调用已达上限（{used}/{budget}）",
            )

        started = time.time()
        timeout_s = float(timeout if timeout is not None else self.config.get_float("llm_timeout_seconds", 60.0) or 60.0)
        retries = max(0, self.config.get_int("llm_max_retries", 1))

        # 测试注入路径
        if self._chat_fn is not None:
            try:
                text = await asyncio.wait_for(
                    self._chat_fn(prompt, system_prompt=system_prompt, model=self.config.get_str("llm_model")),
                    timeout=timeout_s,
                )
                self._inc_calls()
                return LLMResult(ok=True, text=str(text or ""), latency_ms=int((time.time() - started) * 1000))
            except asyncio.TimeoutError:
                return LLMResult(ok=False, reason=LLM_TIMEOUT, detail=f"LLM 调用超时（{timeout_s:.0f}s）")
            except Exception as exc:
                return LLMResult(ok=False, reason=LLM_FAILED, detail=f"{type(exc).__name__}: {exc}")

        # 子系统覆盖（provider_name）→ 后台任务模型（llm_provider_id）→ 当前会话模型
        effective_name = provider_name or self.config.get_str("llm_provider_id").strip()
        provider = self._resolve_provider(umo, effective_name)
        if provider is None and effective_name:
            provider = self._resolve_provider(umo, "")
        fallback_name = self.config.get_str("llm_fallback_provider_id").strip()
        fallback = None
        if fallback_name and fallback_name != effective_name:
            fallback = self._resolve_provider(umo, fallback_name)
        if provider is None:
            provider, effective_name = fallback, fallback_name
            fallback = None
        if provider is None:
            return LLMResult(ok=False, reason=NO_PROVIDER, detail="未找到可用的 LLM Provider")

        last_err = ""
        # 主模型失败（或未配置）时，用「备用模型 ID」再试一轮
        for use_provider, use_name in ((provider, effective_name), (fallback, fallback_name)):
            if use_provider is None:
                continue
            for attempt in range(retries + 1):
                try:
                    kwargs: dict[str, Any] = {
                        "prompt": prompt,
                        "system_prompt": system_prompt or None,
                        "session_id": umo or None,
                    }
                    model = self._resolve_model(use_provider, use_name)
                    if model:
                        kwargs["model"] = model
                    if max_tokens and max_tokens > 0:
                        kwargs["max_tokens"] = max_tokens
                    if temperature is not None:
                        kwargs["temperature"] = temperature
                    resp = await asyncio.wait_for(use_provider.text_chat(**kwargs), timeout=timeout_s)
                    self._inc_calls()
                    text = ""
                    if isinstance(resp, str):
                        text = resp
                    elif resp is not None:
                        text = str(getattr(resp, "completion_text", "") or "")
                    usage: dict[str, Any] = {}
                    try:
                        u = getattr(resp, "usage", None)
                        if u is not None:
                            for field_name in ("input_other", "input_cached", "output"):
                                val = getattr(u, field_name, None)
                                if val is not None:
                                    usage[field_name] = int(val)
                    except Exception:
                        pass
                    if not text.strip():
                        last_err = "模型返回为空"
                        continue
                    return LLMResult(
                        ok=True,
                        text=text,
                        usage=usage,
                        raw=resp,
                        latency_ms=int((time.time() - started) * 1000),
                    )
                except asyncio.TimeoutError:
                    last_err = f"LLM 调用超时（{timeout_s:.0f}s）"
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                    logger.debug("LLM 调用失败（第 %d 次，provider=%s）: %s", attempt + 1, use_name or "current", exc)
            if use_provider is provider and fallback is None:
                break
        return LLMResult(
            ok=False,
            reason=LLM_TIMEOUT if "超时" in last_err else LLM_FAILED,
            detail=last_err,
            latency_ms=int((time.time() - started) * 1000),
        )

    async def chat_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        umo: str = "",
        provider_name: str = "",
        purpose: str = "json",
        timeout: float | None = None,
    ) -> tuple[dict[str, Any] | None, LLMResult]:
        result = await self.chat(
            prompt,
            system_prompt=system_prompt,
            umo=umo,
            provider_name=provider_name,
            purpose=purpose,
            timeout=timeout,
        )
        if not result.ok:
            return None, result
        data = parse_json_object(result.text)
        if data is None:
            return None, LLMResult(
                ok=False,
                text=result.text,
                reason=PARSE_FAILED,
                detail="模型输出不是合法 JSON 对象",
                usage=result.usage,
                latency_ms=result.latency_ms,
            )
        return data, result


def parse_json_object(text: str) -> dict[str, Any] | None:
    """从模型输出中提取 JSON 对象，容忍 ```json 代码块与前后缀文字。"""
    if not text:
        return None
    raw = text.strip()
    # 去掉 markdown 代码块
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, flags=re.S | re.I)
    if m:
        raw = m.group(1).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    obj = first_json_object(raw)
    if isinstance(obj, dict):
        return obj
    # 再尝试从任意 { 开始截取到最后一个 }
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            data = json.loads(raw[start : end + 1])
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return None
