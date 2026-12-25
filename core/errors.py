"""原因码与中文解释（诊断 / why / 自检共用）。"""

from __future__ import annotations

OK = "OK"
DISABLED = "DISABLED"
NOT_CONFIGURED = "NOT_CONFIGURED"
INVALID_CONFIG = "INVALID_CONFIG"
NO_PROVIDER = "NO_PROVIDER"
LLM_FAILED = "LLM_FAILED"
LLM_BUDGET_EXHAUSTED = "LLM_BUDGET_EXHAUSTED"
LLM_TIMEOUT = "LLM_TIMEOUT"
PARSE_FAILED = "PARSE_FAILED"

DB_ERROR = "DB_ERROR"
MIGRATION_ERROR = "MIGRATION_ERROR"
MIGRATION_NO_SOURCE = "MIGRATION_NO_SOURCE"

QUIET_HOURS = "QUIET_HOURS"
NIGHT_SLEEP = "NIGHT_SLEEP"
COOLDOWN = "COOLDOWN"
GAP_TOO_SHORT = "GAP_TOO_SHORT"
BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
LOW_ENERGY = "LOW_ENERGY"
LOW_SOCIAL_ENERGY = "LOW_SOCIAL_ENERGY"
NO_CANDIDATE = "NO_CANDIDATE"
VERIFY_FAILED = "VERIFY_FAILED"
VERIFY_EMPTY = "VERIFY_EMPTY"
VERIFY_TOO_LONG = "VERIFY_TOO_LONG"
VERIFY_TEMPLATE = "VERIFY_TEMPLATE"
VERIFY_REPEAT = "VERIFY_REPEAT"
VERIFY_INTENT_LEAK = "VERIFY_INTENT_LEAK"
VERIFY_UNBALANCED = "VERIFY_UNBALANCED"
VERIFY_ACTION_ONLY = "VERIFY_ACTION_ONLY"
GENERATE_FAILED = "GENERATE_FAILED"
WAKE_FAILED = "WAKE_FAILED"
ALREADY_PENDING = "ALREADY_PENDING"
LOW_URGE = "LOW_URGE"
BREAKER_OPEN = "BREAKER_OPEN"
SILENT_GIVEUP = "SILENT_GIVEUP"
SEND_FAILED = "SEND_FAILED"
PLATFORM_UNSUPPORTED = "PLATFORM_UNSUPPORTED"
PAUSED = "PAUSED"
NOT_FOUND = "NOT_FOUND"
FORBIDDEN = "FORBIDDEN"
NOT_SUPPORTED = "NOT_SUPPORTED"

_EXPLAIN: dict[str, str] = {
    OK: "正常",
    DISABLED: "功能已被配置关闭",
    NOT_CONFIGURED: "尚未配置",
    INVALID_CONFIG: "配置非法，已回退默认值",
    NO_PROVIDER: "没有可用的模型提供方",
    LLM_FAILED: "模型调用失败",
    LLM_BUDGET_EXHAUSTED: "已达每日模型调用预算上限",
    LLM_TIMEOUT: "模型调用超时",
    PARSE_FAILED: "模型输出无法解析",
    DB_ERROR: "数据库操作失败",
    MIGRATION_ERROR: "迁移失败",
    MIGRATION_NO_SOURCE: "找不到 lili_state 的配置或状态文件",
    QUIET_HOURS: "处于安静时段",
    NIGHT_SLEEP: "角色正在睡觉",
    COOLDOWN: "处于冷却期",
    GAP_TOO_SHORT: "距上次互动时间太短",
    BUDGET_EXHAUSTED: "本轮/本小时/今日额度已用完",
    LOW_ENERGY: "角色精力不足",
    LOW_SOCIAL_ENERGY: "角色社交能量不足",
    NO_CANDIDATE: "当前没有合适的主动消息由头",
    VERIFY_FAILED: "生成内容未通过校验",
    VERIFY_EMPTY: "生成内容为空或只有标点/动作",
    VERIFY_TOO_LONG: "生成内容过长",
    VERIFY_TEMPLATE: "生成内容像模板/客服话术",
    VERIFY_REPEAT: "生成内容与最近发过的重复",
    VERIFY_INTENT_LEAK: "生成内容泄露了提示词或意图",
    VERIFY_UNBALANCED: "括号/动作符号不成对",
    VERIFY_ACTION_ONLY: "只有动作描写没有实际内容",
    GENERATE_FAILED: "生成主动消息失败",
    WAKE_FAILED: "唤醒主代理失败",
    ALREADY_PENDING: "已有待发送的主动消息",
    LOW_URGE: "想说话的冲动还没攒够",
    BREAKER_OPEN: "发送熔断中",
    SILENT_GIVEUP: "连续无回应，已停止主动",
    SEND_FAILED: "消息发送失败",
    PLATFORM_UNSUPPORTED: "当前平台不支持该操作",
    PAUSED: "主动消息已暂停",
    NOT_FOUND: "未找到对应数据",
    FORBIDDEN: "没有权限执行该操作",
    NOT_SUPPORTED: "当前版本暂未支持",
}


def explain(code: str) -> str:
    return _EXPLAIN.get(code, code or "未知")


def explain_detail(code: str, detail: str = "") -> str:
    base = explain(code)
    return f"{base}（{detail}）" if detail else base
