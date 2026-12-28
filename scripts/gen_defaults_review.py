#!/usr/bin/env python3
"""生成「默认值确认清单」（docs/DEFAULTS_REVIEW.md + docs/defaults_review.json）。

清单包含三部分：
1. 推荐配置速览：关键配置项的推荐值与理由；
2. 需要你亲自填写/确认的项：留空会退化成通用默认值或功能关闭的键；
3. 全量配置清单：按分组列出全部配置键（键 / 类型 / 内置默认 / 推荐值 / 你的填写 / 说明）。

用法：
    TZ=Asia/Shanghai python scripts/gen_defaults_review.py

填好之后用 `python scripts/apply_defaults.py`（或 `--from-md docs/DEFAULTS_REVIEW.md`）把
正式默认值写进 `_conf_schema.json` 与 `core/defaults.py`。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.defaults import GROUPS, INTERNAL_DEFAULTS, TYPES  # noqa: E402

SCHEMA_PATH = ROOT / "_conf_schema.json"
MD_PATH = ROOT / "docs" / "DEFAULTS_REVIEW.md"
JSON_PATH = ROOT / "docs" / "defaults_review.json"

GROUP_ORDER = ["A.", "B.", "C.", "D.", "E.", "F.", "G."]

# 推荐值与内置默认不同的键（当前没有；后续如有调整在此登记：key -> (value, reason)）
RECOMMEND_OVERRIDE: dict[str, tuple[Any, str]] = {}

# §1 推荐配置速览：键 / 推荐理由
QUICK_REASONS: list[tuple[str, str]] = [
    ("proactive_enabled", "启用主动消息（M3）；不想让它主动找你时设为 false。"),
    ("group_proactive_enabled", "群聊主动默认关；先在测试群开 group_flow_enabled / group_icebreak_enabled 观察，稳定后再开总开关。"),
    ("generate_mode", "wake = 走完整主 Agent 管道（人设/记忆/工具都在），输出最自然；direct 更省调用但上下文少。"),
    ("wake_history_mode", "strip = 去掉 wake 提示词对对话历史的污染。"),
    ("heartbeat_min_minutes", "心跳最小间隔（分钟）；与 activity_level 一起决定主动频率。"),
    ("heartbeat_max_minutes", "心跳最大间隔（分钟）。"),
    ("activity_level", "活跃度 0–100；越高冲动涨得越快、主动越频繁（默认 42 = 中等）。"),
    ("min_gap_minutes", "两次主动的最小间隔（分钟），防止刷屏。"),
    ("hard_gap_minutes", "最短硬间隔（分钟）；低于它绝不发。"),
    ("hourly_sends_cap", "每会话每小时主动上限。"),
    ("daily_sends_cap", "每会话每日主动上限。"),
    ("max_message_length", "单条主动消息字数上限（默认 120）。"),
    ("allow_burst", "允许分段发送（最多 4 段，段间 1.2–4 秒）。"),
    ("quiet_start", "安静时段开始（默认 23 点，不主动）。"),
    ("quiet_end", "安静时段结束（默认 7 点）。"),
    ("memory_enabled", "记忆系统总开关（M2）。"),
    ("inject_enabled", "动态注入总开关（状态/关系/记忆块）。"),
    ("memory_cross_group_enabled", "跨群共享记忆（按你的要求默认开）。"),
    ("memory_cross_private_group_enabled", "群聊↔私聊互通（按你的要求默认开）。"),
    ("private_disclosure_enabled", "private 记忆可进群，但仅同主体主动 @ 要求时显式披露。"),
    ("private_disclosure_require_at", "披露必须主动 @ 才触发（防误触发）。"),
    ("private_disclosure_persist_group", "false = 群内披露仅当次有效，不持久化（更安全）。"),
    ("memory_cross_platform_enabled", "false = 默认不跨平台共享记忆。"),
    ("knowledge_graph_enabled", "知识图谱（M2 最小实现）默认关。"),
    ("capture_group_mode", "auto = 群聊里 bot 参与过 / 被 @ / 命中关键词才捕获。"),
    ("retrieval_mode", "auto = 有 embedding 用 embedding，否则关键词。"),
    ("recall_gate_mode", "auto = 自动判断本轮是否需要检索记忆。"),
    ("humanization_enabled", "拟人化记忆注入（模糊印象 / 语气抽象）。"),
    ("tool_reconstruction_enabled", "记忆重建工具默认关（较耗 token）。"),
    ("allow_group_remember", "false = 群聊里默认不允许 LLM 写长期记忆。"),
    ("panel_enabled", "启用 Web 面板（M4）。"),
    ("bridge_enabled", "启用对外桥接 API（M4）。"),
    ("external_api_enabled", "外部 HTTP 接口默认关；开启时务必设置 external_api_token。"),
    ("backup_enabled", "每日自动备份。"),
    ("migration_backup", "迁移前自动备份。"),
    ("allow_erotic_content", "色情内容开关（按原插件行为默认开；不需要可关）。"),
    ("enable_lewdness", "淫乱度 / 恶堕模块（按原插件行为默认开；不需要可关）。"),
]

# §0 最小必填清单：键 / 推荐或示例 / 说明
MIN_FILL: list[tuple[str, str, str]] = [
    ("bot_name", "你的角色名，如 `小伴`", "留空会退化成通用默认角色。"),
    ("admin_ids", "你的 QQ 号，如 `[10001]`", "管理命令权限；不填时回退 AstrBot 全局管理员（admins_id）判断。"),
    ("seed_users", "你的 QQ 号，如 `[10001]`", "私聊主动消息初始目标；不填则在首次私聊时自动登记。"),
    ("city", "如 `上海`", "天气与生活状态；留空则不查天气。"),
    ("timezone", "`Asia/Shanghai`", "已默认，一般不用改。"),
    ("group_targets", "可选，如 `[\"aiocqhttp:GroupMessage:123456\"]`", "群聊主动消息目标；需先开 group_proactive_enabled。"),
    ("external_api_token", "开 external_api_enabled 时必填，随机长串", "外部 HTTP 接口鉴权；不开外部接口可留空。"),
]

# §2 需要你亲自填写 / 确认的项：分组标题 -> [(key, 推荐/示例)]
MUST_FILL_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "身份与角色（必填，否则仅有AstrBot的人设卡）",
        [
            ("bot_name", "你的角色名，如 `小伴`"),
            ("persona_core", "核心人设（2–4 句）：身份、性格、与你的关系"),
            ("persona_personality", "性格特点，如 `外冷内热、爱吐槽`"),
            ("persona_interests", "兴趣爱好，如 `打游戏、听歌、猫`"),
            ("persona_oral_habits", "口头禅 / 口癖，如 `唉呀、真是的`"),
            ("persona_taboos", "禁忌 / 雷区"),
            ("persona_background", "背景故事"),
            ("persona_style_extra", "表达风格补充（如：短句、少用表情）"),
            ("persona_emotion_rules", "情绪表现规则"),
            ("persona_time_rules", "时段表现规则（早/午/晚/深夜）"),
            ("persona_interaction_styles", "互动风格（对熟人 / 陌生人 / 群聊）"),
            ("persona_memory_rules", "记忆规则（什么该记、什么不该提）"),
            ("reply_rules", "回复规则（长度、语气、禁忌）"),
        ],
    ),
    (
        "管理员与角色绑定（强烈建议填写）",
        [
            ("admin_ids", "你的 QQ 号，如 `[10001]`"),
            ("role_bindings", "多角色绑定：把 QQ 号绑定到独立角色（各自独立的好感/信任/日程/记忆），如 `10001=角色A`；留空 = 所有人共用 default 角色"),
        ],
    ),
    (
        "环境与模型（按需填写；留空 = 自动 / 默认）",
        [
            ("city", "如 `上海`"),
            ("weather_location", "填城市名，如 `杭州`；留空 = 沿用 city"),
            ("weather_api_key", "高德 Web服务 Key / OpenWeatherMap Key / 和风天气 API KEY；留空 = 走 wttr.in（国内不准）"),
            ("weather_provider", "auto / amap / owm / wttr / qweather；auto = 有 Key 用高德，否则 wttr.in；qweather 还需填 weather_api_host"),
            ("weather_api_host", "和风天气控制台分配的 API Host（如 `abcxyz.qweatherapi.com`）；仅 weather_provider=qweather 时需要"),
            ("weather_proxy", "天气请求代理，如 `http://127.0.0.1:7890`"),
            ("llm_provider_id", "后台任务模型 ID；留空 = 用当前对话模型"),
            ("llm_fallback_provider_id", "备用模型 ID"),
            ("life_llm_provider_id", "生活任务模型覆盖"),
            ("memory_llm_provider_id", "记忆总结模型覆盖"),
            ("proactive_llm_provider_id", "主动消息模型覆盖"),
            ("embedding_provider_id", "Embedding 模型 ID"),
            ("rerank_provider_id", "Rerank 模型 ID"),
            ("memory_embedding_provider_id", "空 = 用首个可用 embedding provider"),
            ("memory_rerank_provider_id", "空 = 用首个可用 rerank provider"),
        ],
    ),
    (
        "主动消息目标（按需；留空 = 自动登记私聊目标）",
        [
            ("seed_users", "你的 QQ 号，如 `[10001]`"),
            ("special_care_uids", "特别关心的人 QQ，如 `[10001]`"),
            ("special_care_targets", "会话 umo，如 `[\"aiocqhttp:FriendMessage:10001\"]`"),
            ("group_targets", "群 umo，如 `[\"aiocqhttp:GroupMessage:123456\"]`"),
            ("allowed_trigger_uids", "允许手动触发主动消息的 QQ，如 `[10001]`"),
        ],
    ),
    (
        "内容与人设扩展（可选）",
        [
            ("friend_list", "朋友列表，如 `[\"QQ号\"]`"),
            ("neighbor_classmate_list", "邻居 / 同学列表"),
            ("enemy_list", "敌人列表"),
            ("nemesis_list", "宿敌列表"),
            ("unrestricted_list", "不受制约列表"),
            ("lewd_strong_keywords", "强色情关键词，逗号分隔"),
            ("lewd_weak_keywords", "弱色情关键词，逗号分隔"),
            ("master_ids", "主人 QQ 列表"),
            ("master_alias_pool", "主人别名池，如 `[\"主人\",\"老公\"]`"),
            ("master_password_word", "暗号内容"),
            ("master_password_note", "暗号备注"),
            ("outfit_preset", "穿搭预设"),
        ],
    ),
    (
        "安全与调试（可选）",
        [
            ("external_api_token", "开 external_api_enabled 时必填，随机长串"),
            ("capture_group_keywords", "逗号分隔，如 `记住,记一下,帮我记`（capture_group_mode=keywords 时用）"),
            ("cross_window_excluded_groups", "跨窗口排除的群号或 umo，逗号分隔"),
            ("core_content_filter_patterns", "核心记忆内容过滤，逗号分隔"),
        ],
    ),
]


def fmt(value: Any) -> str:
    if value is None:
        return "（空）"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        if value == "":
            return "（空）"
        return value.replace("|", "\\|").replace("\n", " ")
    return str(value)


def esc(text: Any) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ").strip()


def _norm(text: str) -> str:
    return "".join(ch for ch in text if ch not in " /、，。；：`（）()\n")


def recommend(key: str) -> Any:
    if key in RECOMMEND_OVERRIDE:
        return RECOMMEND_OVERRIDE[key][0]
    return INTERNAL_DEFAULTS[key]


def main() -> int:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    descriptions = {
        k: (v.get("description", "") if isinstance(v, dict) else "")
        for k, v in schema.items()
        if not k.startswith("__group__")
    }

    missing = [k for k in TYPES if k not in INTERNAL_DEFAULTS]
    if missing:
        print(f"缺少内置默认值：{missing}")
        return 1

    lines: list[str] = []
    add = lines.append

    add("# 默认值确认清单（统一设置正式默认值）")
    add("")
    add("> 生成方式：`python scripts/gen_defaults_review.py`（从 `core/defaults.py` 与 `_conf_schema.json` 自动生成）")
    add(
        f"> 共 **{len(TYPES)}** 项配置（A{sum(1 for g in GROUPS.values() if g.startswith('A.'))} / "
        f"B{sum(1 for g in GROUPS.values() if g.startswith('B.'))} / "
        f"C{sum(1 for g in GROUPS.values() if g.startswith('C.'))} / "
        f"D{sum(1 for g in GROUPS.values() if g.startswith('D.'))} / "
        f"E{sum(1 for g in GROUPS.values() if g.startswith('E.'))} / "
        f"F{sum(1 for g in GROUPS.values() if g.startswith('F.'))} / "
        f"G{sum(1 for g in GROUPS.values() if g.startswith('G.'))}）。"
    )
    add("")
    add("> 提示：AstrBot 的人设卡默认即可——本插件的角色设定是自带的，不依赖 AstrBot 人设卡（`系统提示词` 为空也能跑）。")
    add("")
    add(f"**状态**：自 `1.0.0-beta.5` 起，已按本文档的推荐值统一写入全部 {len(TYPES)} 项正式默认值（`_conf_schema.json` 的 `default` 已填、`core/defaults.py` 末尾 `_USER_DEFAULTS` 同步 `INTERNAL_DEFAULTS`、`SCHEMA_DEFAULTS_FILLED = True`）。")
    add("")
    add("本文档用于**复核与后续调整**：")
    add("")
    add("1. 只需关注 **§0 最小必填** 与 **§2 需要你亲自填写** 的项（`bot_name`、`admin_ids`、`seed_users`、`city` 等仍为空，需要你填），其余保持推荐值即可；")
    add("2. 调整方式二选一：")
    add("   - **改 JSON**：编辑 `docs/defaults_review.json`（键 → 值），然后运行 `TZ=Asia/Shanghai python scripts/apply_defaults.py`；")
    add("   - **改本文档**：在 §2 / §3 表格的「你的填写」列填值，然后运行 `TZ=Asia/Shanghai python scripts/apply_defaults.py --from-md docs/DEFAULTS_REVIEW.md`；")
    add("3. 也可以直接把要改的键值发我，我来应用并提交。")
    add("")
    add("填写规则：")
    add("")
    add("- 留空 = 采用「推荐值」（推荐值默认等于当前内置默认，个别调整见 §1）。")
    add("- 布尔写 `true` / `false`；数字写数字；列表写 JSON 数组（如 `[10001, 10002]`）；字符串直接写。")
    add("- 文本类（`text`）可写多行，写入时用 `\\n` 表示换行。")
    add("- `apply_defaults.py` 会先校验键名与类型，再**统一设置**全部 544 键（你填的用填写值，其余沿用推荐值）：写 `_conf_schema.json` 默认值、在 `core/defaults.py` 写入 `_USER_DEFAULTS` 并把 `SCHEMA_DEFAULTS_FILLED` 置为 `True`；`--dry-run` 可先看差异。")
    add("")
    add("## 0. 最小必填清单（建议先填这几项）")
    add("")
    add("| 键 | 推荐 / 示例 | 为什么需要 |")
    add("| --- | --- | --- |")
    for key, example, why in MIN_FILL:
        add(f"| `{key}` | {esc(example)} | {esc(why)} |")
    add("")
    add("> 只填这几项就能跑起来：`bot_name` + `admin_ids` + `seed_users`（你的 QQ），其余保持推荐值。")
    add("")
    add("## 1. 推荐配置速览（关键项推荐值与理由）")
    add("")
    add("| 键 | 推荐值 | 理由 |")
    add("| --- | --- | --- |")
    for key, reason in QUICK_REASONS:
        if key not in TYPES:
            continue
        val = recommend(key)
        extra = ""
        if key in RECOMMEND_OVERRIDE and RECOMMEND_OVERRIDE[key][1]:
            extra = f"（调整理由：{RECOMMEND_OVERRIDE[key][1]}）"
        add(f"| `{key}` | {fmt(val)} | {esc(reason)}{extra} |")
    add("")
    add("## 2. 需要你亲自填写 / 确认的项")
    add("")
    add("> 「推荐值」为当前内置默认；「你的填写」留空 = 采用推荐值。")
    add("")
    for title, items in MUST_FILL_GROUPS:
        add(f"### {title}")
        add("")
        add("| 键 | 类型 | 内置默认 | 推荐值 | 你的填写 | 说明 |")
        add("| --- | --- | --- | --- | --- | --- |")
        for key, example in items:
            if key not in TYPES:
                continue
            desc = esc(descriptions.get(key, "")) or esc(example)
            hint = esc(example)
            if hint and any(t in hint for t in ("如", "示例", "空", "逗号", "随机", "可选", "默认", "格式", "填")):
                if _norm(hint) not in _norm(desc):
                    desc = f"{desc}；示例：{hint}" if desc else f"示例：{hint}"
            add(
                f"| `{key}` | {TYPES[key]} | {fmt(INTERNAL_DEFAULTS[key])} | {fmt(recommend(key))} |  | {desc} |"
            )
        add("")
    add("## 3. 全量配置清单（按分组）")
    add("")
    add("> 「你的填写」列留空 = 采用推荐值。")
    add("")
    grouped: dict[str, list[str]] = {}
    for key, group in GROUPS.items():
        grouped.setdefault(group, []).append(key)
    for prefix in GROUP_ORDER:
        for group in sorted(grouped):
            if not group.startswith(prefix):
                continue
            keys = grouped[group]
            add(f"### {group}（{len(keys)} 项）")
            add("")
            add("| 键 | 类型 | 内置默认 | 推荐值 | 你的填写 | 说明 |")
            add("| --- | --- | --- | --- | --- | --- |")
            for key in keys:
                add(
                    f"| `{key}` | {TYPES[key]} | {fmt(INTERNAL_DEFAULTS[key])} | {fmt(recommend(key))} |  | {esc(descriptions.get(key, ''))} |"
                )
            add("")
    add("## 4. 填好之后")
    add("")
    add("```bash")
    add("# 先预览（不改文件）")
    add("TZ=Asia/Shanghai python scripts/apply_defaults.py --dry-run")
    add("# 正式应用")
    add("TZ=Asia/Shanghai python scripts/apply_defaults.py")
    add("# 或者从本文档「你的填写」列读取")
    add("TZ=Asia/Shanghai python scripts/apply_defaults.py --from-md docs/DEFAULTS_REVIEW.md")
    add("```")
    add("")
    add("应用后可跑一遍测试确认无回归：`TZ=Asia/Shanghai python -m pytest tests/ -o addopts=\"\" -q`。")
    add("")

    MD_PATH.parent.mkdir(parents=True, exist_ok=True)
    MD_PATH.write_text("\n".join(lines), encoding="utf-8")

    template = {key: recommend(key) for key in TYPES}
    JSON_PATH.write_text(
        json.dumps(template, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"已生成 {MD_PATH.relative_to(ROOT)}（{len(lines)} 行）与 {JSON_PATH.relative_to(ROOT)}（{len(template)} 键）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
