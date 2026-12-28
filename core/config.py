"""配置访问层。

`Config.get()` 的规则：

- `SCHEMA_DEFAULTS_FILLED = False`（默认留空阶段）：当原始配置值等于该键的
  「空默认值」（布尔项为内部默认值，其余为空字符串/空列表/0/空对象）时，
  回退到 `core/defaults.py` 的 `INTERNAL_DEFAULTS`；
- `SCHEMA_DEFAULTS_FILLED = True`（**v1.0.0-beta.5 起**）：`_conf_schema.json` 已按
  推荐值写入全部 518 项默认值（见 `docs/DEFAULTS_REVIEW.md`），直接使用原始值，
  只有缺失（None）时才回退到 `INTERNAL_DEFAULTS`。

早期 M1–M4 阶段 schema 默认值留空、由 `INTERNAL_DEFAULTS` 兜底；`SCHEMA_DEFAULTS_FILLED`
为 True 后两者一致（`core/defaults.py` 末尾 `_USER_DEFAULTS` 会同步更新 `INTERNAL_DEFAULTS`）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .defaults import (
    GROUPS,
    INTERNAL_DEFAULTS,
    SCHEMA_DEFAULTS_FILLED,
    TYPES,
)

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

_MISSING = object()

_BLANK: dict[str, Any] = {
    "string": "",
    "text": "",
    "bool": False,
    "int": 0,
    "float": 0.0,
    "list": [],
    "object": {},
    "dict": {},
}

# 枚举约束：非法值回退内部默认
ENUMS: dict[str, tuple[str, ...]] = {
    "scope_mode": ("both", "private", "group"),
    "inject_activity_context": ("off", "minimal", "medium", "full"),
    "schedule_time_granularity": ("flexible", "hour", "half_hour"),
    "cycle_description_style": ("default", "poetic", "plain"),
    "weather_provider": ("auto", "amap", "owm", "wttr", "qweather"),
    # M2 记忆模块
    "capture_group_mode": ("auto", "engagement_only", "keywords"),
    "retrieval_mode": ("auto", "keyword", "embedding"),
    "recall_gate_mode": ("auto", "on", "off"),
    "core_llm_management_mode": ("explicit_only", "auto"),
    # M3 主动消息
    "generate_mode": ("wake", "direct", "simulated"),
    "wake_history_mode": ("strip", "inworld", "keep"),
}

# 数值范围约束
RANGES: dict[str, tuple[float, float]] = {
    "initial_affection": (0, 100),
    "initial_trust": (0, 100),
    "initial_libido": (0, 100),
    "initial_aggression": (0, 100),
    "initial_energy": (0, 100),
    "initial_social_energy": (0, 100),
    "initial_lewdness": (0, 100),
    "initial_depravity": (0, 100),
    "mood_sensitivity": (0, 100),
    "mood_affection_delta_cap": (0, 100),
    "max_energy": (1, 1000),
    "night_start_hour": (0, 23),
    "night_end_hour": (0, 23),
    "llm_timeout_seconds": (1, 600),
    "llm_max_retries": (0, 10),
    "llm_daily_call_budget": (0, 100000),
    "inject_token_budget": (100, 100000),
    "mood_log_max_entries": (0, 10000),
    # M3 主动消息
    "activity_level": (0, 100),
    "heartbeat_min_minutes": (1, 1440),
    "heartbeat_max_minutes": (1, 1440),
    "urge_refill_hours": (0.1, 72),
    "recent_talk_minutes": (0, 1440),
    "min_gap_minutes": (0, 10080),
    "hard_gap_minutes": (0, 10080),
    "max_gap_minutes": (1, 43200),
    "gap_jitter_low": (0.0, 10.0),
    "gap_jitter_high": (0.0, 20.0),
    "hourly_sends_cap": (0, 1000),
    "daily_sends_cap": (0, 10000),
    "user_cooldown_minutes": (0, 10080),
    "max_sends_per_round": (1, 50),
    "batch_send_concurrency": (1, 20),
    "reply_window_hours": (1, 72),
    "silent_giveup_days": (0, 365),
    "quiet_start": (0, 23),
    "quiet_end": (0, 23),
    "greeting_morning_start": (0, 23),
    "greeting_morning_end": (0, 24),
    "greeting_midday_start": (0, 23),
    "greeting_midday_end": (0, 24),
    "greeting_night_start": (0, 23),
    "greeting_night_end": (0, 24),
    "probe_after_minutes": (1, 1440),
    "followup_after_minutes": (1, 1440),
    "followup_max_minutes": (1, 10080),
    "followup_cooldown_minutes": (0, 10080),
    "continue_after_minutes": (1, 1440),
    "continue_window_hours": (1, 168),
    "impulse_daily_max": (0, 100),
    "impulse_cooldown_minutes": (0, 10080),
    "loop_min_hours": (0.1, 168),
    "loop_max_hours": (0.1, 720),
    "closer_after_hours": (0, 168),
    "closing_guard_window_seconds": (0, 86400),
    "special_care_min_affection": (0, 100),
    "special_care_min_turns": (0, 100000),
    "special_care_min_messages": (0, 100000),
    "special_care_gap_minutes": (0, 10080),
    "special_care_daily_cap": (0, 1000),
    "special_care_hourly_cap": (0, 1000),
    "intimacy_affection_min": (0, 100),
    "intimacy_libido_rise": (0.0, 100.0),
    "intimacy_cooldown_hours": (0, 720),
    "gate_energy_floor": (0, 100),
    "skip_cooldown_minutes": (0, 1440),
    "remedy_retry_attempts": (0, 5),
    "anchor_repeat_cooldown_hours": (0.0, 168.0),
    "max_message_length": (10, 2000),
    "part_interval_min_seconds": (0.0, 60.0),
    "part_interval_max_seconds": (0.0, 120.0),
    "context_inject_count": (0, 100),
    "topic_memory_count": (0, 100),
    "group_air_gap_seconds": (0, 3600),
    "flow_window_minutes": (1, 120),
    "flow_min_gap_seconds": (0, 3600),
    "flow_hold_seconds": (0, 3600),
    "flow_max_replies_per_window": (0, 50),
    "flow_hourly_cap": (0, 1000),
    "flow_ignored_exit": (0, 100),
    "group_silence_followup_after_minutes": (1, 1440),
    "group_idle_hours": (0.1, 168),
    "icebreak_daily_cap": (0, 100),
    "group_topic_gap_hours": (0.1, 168),
    "group_topic_daily_cap": (0, 100),
    "group_topic_max_segments": (1, 10),
    "group_daily_total_cap": (0, 10000),
    "group_proactive_gap_seconds": (0, 86400),
    "group_cross_bot_gap_seconds": (0, 86400),
    "group_event_dedup_hours": (0.0, 168.0),
    "group_topic_dedup_hours": (0.0, 168.0),
    "group_message_retention_days": (0, 365),
    "group_closeout_window_seconds": (0, 86400),
    "group_closeout_threshold": (0, 100),
    "group_closeout_cooldown_seconds": (0, 86400),
    "group_ref_sample_size": (0, 500),
    "group_ref_prompt_count": (0, 100),
}

# 预设：相对内部默认值的覆盖
PRESETS: dict[str, dict[str, Any]] = {
    "default": {},
    "low": {
        "schedule_enabled": False,
        "mood_use_llm_for_delta": False,
        "mind_runtime_enabled": False,
        "self_model_enabled": False,
        "jargon_enabled": False,
        "style_learning_enabled": False,
        "weather_enabled": False,
        "proactive_enabled": False,
        "group_proactive_enabled": False,
        "group_flow_enabled": False,
        "activity_level": 20,
    },
    "high": {
        "mood_use_llm_for_delta": True,
        "mind_runtime_enabled": True,
        "self_model_enabled": True,
        "jargon_enabled": True,
        "style_learning_enabled": True,
        "weather_enabled": True,
        "proactive_enabled": True,
        "group_proactive_enabled": True,
        "group_flow_enabled": True,
        "activity_level": 65,
    },
}


class Config:
    """AstrBotConfig 的薄封装：类型转换 + 空默认回退 + 校验 + 预设。"""

    def __init__(self, raw: Any = None) -> None:
        self._raw = raw
        self._warned: set[str] = set()
        self._overrides: dict[str, Any] = {}
        # 内置默认角色的当前 ID（随角色改 ID 变化；由插件启动时从 DB meta 同步）
        self._builtin_role_id: str = "default"

    def set_builtin_role_id(self, role_id: str) -> None:
        rid = str(role_id or "").strip()
        self._builtin_role_id = rid or "default"

    def builtin_role_id(self) -> str:
        return self._builtin_role_id or "default"

    # ------------------------------------------------------------------ 原始访问
    def _raw_get(self, key: str) -> Any:
        if self._raw is None:
            return None
        try:
            if isinstance(self._raw, dict):
                return self._raw.get(key)
            getter = getattr(self._raw, "get", None)
            if callable(getter):
                return getter(key)
        except Exception:  # pragma: no cover - 防御
            return None
        return None

    def _raw_set(self, key: str, value: Any) -> None:
        if self._raw is None:
            return
        try:
            self._raw[key] = value
        except Exception:  # pragma: no cover
            pass

    # ------------------------------------------------------------------ 读取
    def get(self, key: str, default: Any = _MISSING) -> Any:
        typ = TYPES.get(key)
        internal = INTERNAL_DEFAULTS.get(key, default if default is not _MISSING else None)
        if key in self._overrides:
            return self._coerce(key, self._overrides[key], internal, typ)

        raw = self._raw_get(key)
        if raw is None:
            return internal

        if not SCHEMA_DEFAULTS_FILLED:
            blank = self._blank_value(key, typ, internal)
            if blank is not _MISSING and self._is_blank_equal(raw, blank):
                return internal
        return self._coerce(key, raw, internal, typ)

    @staticmethod
    def _blank_value(key: str, typ: str | None, internal: Any) -> Any:
        """“未设置”的原始值：布尔项取内部默认（否则 true 开关无法关闭），其余取类型空值。"""
        if typ == "bool" and isinstance(internal, bool):
            return internal
        return _BLANK.get(typ or "", _MISSING)

    def is_explicit(self, key: str) -> bool:
        """用户是否显式设置过该键（非空默认）。用于迁移等“不覆盖用户配置”的场景。"""
        if key in self._overrides:
            return True
        raw = self._raw_get(key)
        if raw is None:
            return False
        typ = TYPES.get(key)
        internal = INTERNAL_DEFAULTS.get(key)
        blank = self._blank_value(key, typ, internal)
        if blank is not _MISSING and self._is_blank_equal(raw, blank):
            return False
        return True

    @staticmethod
    def _is_blank_equal(raw: Any, blank: Any) -> bool:
        if isinstance(blank, bool):
            # 布尔项的“未设置”值取内部默认：
            #   - 内部默认 True（空白值 True）：raw True/1 视为未设置，raw False 视为显式关闭；
            #   - 内部默认 False（空白值 False）：raw False/0/"" 视为未设置。
            if blank:
                if isinstance(raw, str):
                    return raw.strip().lower() in ("1", "true", "yes", "on", "是", "开")
                return raw is True or raw == 1
            return raw is False or raw == 0 or raw == ""
        if isinstance(blank, (int, float)):
            try:
                return float(raw) == 0.0
            except (TypeError, ValueError):
                return False
        if isinstance(blank, (list, dict)):
            return raw == blank or raw == "" or raw is None
        return raw == blank

    def _coerce(self, key: str, value: Any, internal: Any, typ: str | None) -> Any:
        typ = typ or (type(internal).__name__ if internal is not None else None)
        try:
            if typ == "bool":
                if isinstance(value, str):
                    return value.strip().lower() in ("1", "true", "yes", "on", "是", "开")
                return bool(value)
            if typ == "int":
                if isinstance(value, bool):
                    return int(value)
                return int(float(value))
            if typ == "float":
                return float(value)
            if typ in ("list", "object", "dict"):
                return self._coerce_list(value) if typ == "list" else self._coerce_dict(value)
            if typ in ("string", "text"):
                return "" if value is None else str(value)
        except (TypeError, ValueError):
            self._warn(key, f"配置项 {key} 的值 {value!r} 无法解析为 {typ}，已回退默认值")
            return internal
        return value

    @staticmethod
    def _coerce_list(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, (tuple, set)):
            return [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, list):
                        return [str(v).strip() for v in parsed if str(v).strip()]
                except Exception:
                    pass
            parts = text.replace("\n", ",").replace("，", ",").replace(";", ",").split(",")
            return [p.strip() for p in parts if p.strip()]
        return [str(value)]

    @staticmethod
    def _coerce_dict(value: Any) -> dict:
        if isinstance(value, dict):
            return value
        if isinstance(value, str) and value.strip().startswith("{"):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return {}

    def _warn(self, key: str, msg: str) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        logger.warning(msg)

    # ------------------------------------------------------------------ 类型化快捷方法
    def get_str(self, key: str, default: str = "") -> str:
        v = self.get(key, default)
        return "" if v is None else str(v)

    def get_bool(self, key: str, default: bool = False) -> bool:
        v = self.get(key, default)
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on", "是", "开")
        return bool(v)

    def get_int(self, key: str, default: int = 0) -> int:
        v = self.get(key, default)
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return default

    def get_float(self, key: str, default: float = 0.0) -> float:
        v = self.get(key, default)
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    def get_list(self, key: str) -> list[str]:
        return self._coerce_list(self.get(key, []))

    def get_dict(self, key: str) -> dict:
        return self._coerce_dict(self.get(key, {}))

    def get_text(self, key: str) -> str:
        return self.get_str(key)

    # ------------------------------------------------------------------ 写入
    def set(self, key: str, value: Any, persist: bool = True) -> None:
        if persist and self._raw is not None:
            self._overrides.pop(key, None)
            self._raw_set(key, value)
        else:
            self._overrides[key] = value

    def save(self) -> None:  # noqa: F811 - 覆盖占位，保持单一实现
        if self._raw is None:
            return
        save = getattr(self._raw, "save_config", None)
        if callable(save):
            try:
                save()
            except Exception as exc:  # pragma: no cover
                logger.warning("保存配置失败: %s", exc)

    # ------------------------------------------------------------------ 角色绑定
    def role_bindings(self) -> dict[str, str]:
        """解析多角色绑定：`qq1=role_a;qq2=role_b` 或 JSON `{"qq1":"role_a"}`。"""
        raw = self.get_str("role_bindings").strip()
        if not raw:
            return {}
        if raw.startswith("{"):
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except Exception:
                return {}
        out: dict[str, str] = {}
        for part in raw.replace("\n", ";").replace("；", ";").replace(",", ";").split(";"):
            part = part.strip()
            if not part:
                continue
            for sep in ("=", ":", "："):
                if sep in part:
                    k, v = part.split(sep, 1)
                    out[k.strip()] = v.strip()
                    break
        return out

    def role_for(self, user_id: str, default: str = "default") -> str:
        bindings = self.role_bindings()
        uid = str(user_id)
        if uid in bindings:
            return bindings[uid]
        if "*" in bindings:
            return bindings["*"]
        if default and default != "default":
            return default
        return self.builtin_role_id()

    # ------------------------------------------------------------------ 导出 / 导入 / 预设 / 重置
    def effective(self) -> dict[str, Any]:
        return {k: self.get(k) for k in TYPES}

    def export_json(self) -> str:
        return json.dumps(self.effective(), ensure_ascii=False, indent=2)

    def import_values(self, values: dict[str, Any], persist: bool = True) -> int:
        n = 0
        for k, v in values.items():
            if k not in TYPES:
                continue
            self.set(k, v, persist=persist)
            n += 1
        return n

    def apply_preset(self, name: str, persist: bool = True) -> bool:
        preset = PRESETS.get(name)
        if preset is None:
            return False
        all_preset_keys: set[str] = set()
        for p in PRESETS.values():
            all_preset_keys.update(p.keys())
        for k in all_preset_keys:
            if k in preset:
                self.set(k, preset[k], persist=persist)
            elif persist:
                typ = TYPES.get(k, "string")
                blank = self._blank_value(k, typ, INTERNAL_DEFAULTS.get(k))
                if blank is _MISSING:
                    blank = ""
                self._raw_set(k, list(blank) if isinstance(blank, list) else blank)
            else:
                self._overrides.pop(k, None)
        if persist:
            self.save()
        return True

    def reset(self) -> None:
        for k, typ in TYPES.items():
            blank = self._blank_value(k, typ, INTERNAL_DEFAULTS.get(k))
            if blank is _MISSING:
                blank = ""
            self._raw_set(k, list(blank) if isinstance(blank, list) else blank)
        self._overrides.clear()
        self.save()

    # ------------------------------------------------------------------ 校验
    def validate(self) -> list[tuple[str, str]]:
        issues: list[tuple[str, str]] = []
        for key, allowed in ENUMS.items():
            if key not in TYPES:
                continue
            val = self.get_str(key)
            if val not in allowed:
                issues.append((key, f"取值 {val!r} 不在允许范围 {allowed} 内，运行时按 {INTERNAL_DEFAULTS.get(key)!r} 处理"))
        for key, (lo, hi) in RANGES.items():
            if key not in TYPES:
                continue
            val = self.get(key)
            try:
                f = float(val)
            except (TypeError, ValueError):
                issues.append((key, f"不是数值: {val!r}"))
                continue
            if f < lo or f > hi:
                issues.append((key, f"取值 {f} 超出范围 [{lo}, {hi}]"))
        return issues

    def groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for key, group in GROUPS.items():
            out.setdefault(group, []).append(key)
        return out
