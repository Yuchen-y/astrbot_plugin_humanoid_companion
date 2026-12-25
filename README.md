# astrbot_plugin_humanoid_companion（拟人陪伴）

AstrBot 的拟人化陪伴插件：角色扮演 + 生活状态 + 关系与情绪 + 心理层 + 状态注入，按阶段扩展记忆与主动消息。当前版本 **1.0.0-beta.1（M1）**。

> 设计文档：[docs/DESIGN.md](docs/DESIGN.md)；变更记录：[CHANGELOG.md](CHANGELOG.md)

## 阶段路线

| 阶段 | 版本 | 内容 | 状态 |
| --- | --- | --- | --- |
| M1 | `1.0.0-beta.1` | 插件骨架、角色卡/关系/情绪/精力/身体/日程/心理层、状态注入、命令组、lili_state 迁移 | ✅ 当前 |
| M2 | `1.0.0-beta.2` | 记忆子系统（捕获/总结/检索/注入/工具/人物卡/维护） | ⏳ 规划中 |
| M3 | `1.0.0-beta.3` | 主动消息与群聊（wake 驱动、意图/裁决/预算/节奏） | ⏳ 规划中 |
| M4 | `1.0.0-beta.4` | Web 面板、桥接 API、导入导出、预设、发布文档 | ⏳ 规划中 |

M1 只负责**状态与注入**；`/companion proactive`、`/companion memory` 等命令是占位（M2/M3 接入后返回真实数据）。

## 环境要求

- AstrBot `>= 4.30.4`（在本机 AstrBot 4.30.4 + aiocqhttp / QQ 上验证）
- 平台：`aiocqhttp`（OneBot v11）
- 依赖：仅标准库与 AstrBot 自带模块，**无额外 pip 依赖**
- 测试：`pytest`（可选，仅开发用）

> 说明：钩子与 `wake_main_agent` 等接口按 AstrBot 4.30.4 实测签名编写；更低版本可能不兼容。

## 安装

1. 把本仓库放到 AstrBot 的 `data/plugins/astrbot_plugin_humanoid_companion/`（目录名须与 `metadata.yaml` 的 `name` 一致）。
2. 在该 AstrBot 配置档案（profile）的插件白名单里加入 `astrbot_plugin_humanoid_companion`，或在 WebUI「插件」页启用。
3. 重载/重启 AstrBot。控制台应出现：`[astrbot_plugin_humanoid_companion] 已加载（M1）：数据目录 ...`。

首次启用时 AstrBot 会按 `_conf_schema.json` 生成配置。**插件会把关键状态写入** `data/plugin_data/astrbot_plugin_humanoid_companion/`：

- `companion.db`：关系、事件、日程、心理层、群聊词汇、预算、迁移记录（SQLite WAL）
- `backups/`、`exports/`：`/companion backup`、`/companion export` 输出

`data/`、`*.db`、`backups/`、`exports/` 已在 `.gitignore` 中忽略，不会进入仓库。

## 配置默认值策略（当前阶段）

按约定，**所有配置项先留空**（`_conf_schema.json` 中默认值为空），插件内部有一份内置默认值（见 `core/defaults.py`），空值 = 用内置默认值；用户一旦在 WebUI 里填写，就优先生效。

注意两个例外/约定：

- **布尔开关**（`enabled`、`allow_erotic_content`、`enable_lewdness`、`jargon_enabled` 等共 51 个内部默认为 `true` 的键）：schema 默认值先填为 `true`，这样在 WebUI 里关掉才会真正生效（否则 `false` 与空值无法区分）。其余类型（字符串/数字/列表/对象）默认值仍全部为空。
- 等整个版本功能完成后再统一设置正式默认值，届时只需改 `_conf_schema.json` 与 `core/defaults.py` 的 `INTERNAL_DEFAULTS`。

完整 207 个配置项见 `_conf_schema.json`，分组为：A 基础与模型、B 角色与人设、C 生活与状态、F 注入与编排、G 桥接/面板/日志（D 记忆、E 主动消息为 M2/M3 预留）。

常用项：

| 配置键 | 说明 | 内置默认 |
| --- | --- | --- |
| `bot_name` | 角色名（显示名） | 空（显示"角色"） |
| `persona_core` / `persona_oral_habits` / `reply_rules` | 角色卡核心设定 / 口癖 / 回复规则 | 空 |
| `timezone` | 时区（影响日程/安静时段/睡眠） | `Asia/Shanghai` |
| `initial_affection` / `initial_trust` / `initial_libido` | 初见关系数值 | 65 / 30 / 34 |
| `mood_sensitivity` | 情绪敏感度（0-100，50 为基准） | 50 |
| `allow_erotic_content` / `enable_lewdness` | NSFW 可开关模块总开关与淫乱度模块 | `true` / `true` |
| `inject_enabled` / `inject_token_budget` | 是否注入状态、总 token 预算（0=不限） | `true` / 3500 |
| `schedule_enabled` / `schedule_llm_enabled` | 今日日程（模板/LLM 生成） | `true` / `false` |
| `night_mode_enabled` / `night_start_hour` / `night_end_hour` | 夜间睡眠窗口 | `true` / 23 / 6 |
| `admin_ids` | 管理员 QQ 列表（空=按 AstrBot 管理员判断） | 空 |
| `role_bindings` | 多角色绑定，如 `10001=role_a;*=default` | 空 |

## 命令

主命令 `/companion`（别名 `/伴侣`），所有命令也支持直接用 `/companion <子命令>`：

| 命令 | 说明 |
| --- | --- |
| `/companion`、`/companion help` | 帮助 |
| `/companion status` | 角色/关系/身体/日程/NSFW 模块/注入概览 |
| `/companion why` | 上次注入诊断：token、块列表、丢弃项；`last_proactive`（M3 前为占位） |
| `/companion state`、`state set <字段> <值>` | 查看/设置关系数值（affinity、trust、mood、lewdness、depravity、energy 等） |
| `/companion schedule` | 今日日程与当前/下一时段 |
| `/companion persona show`、`persona edit <字段> <内容>`、`persona reload` | 查看/修改/重载角色卡 |
| `/companion import-lili [--dry-run]` | 从 lili_state 迁移配置与状态（见下） |
| `/companion self-check` | 自检：配置校验、数据库完整性、插件就绪状态 |
| `/companion export`、`backup` | 导出配置与统计 JSON、备份数据库 |
| `/companion config export\|import <json>\|reset\|preset <default\|low\|high>` | 配置导出/导入/重置/一键预设 |
| `/companion memory`、`proactive`、`group`、`history` | 占位（M2/M3 接入） |

群聊中修改类命令需要管理员权限（`admin_ids` 非空时按名单；否则按 AstrBot 管理员；私聊默认视为管理员）。

## 从 lili_state 迁移

1. 先执行 `/companion import-lili --dry-run` 查看将迁移的配置项与数量（不写库、不改配置）。
2. 执行 `/companion import-lili`：迁移角色卡字段（同名 11 项 + `reply_rules`）、初始数值/关键词/列表、私聊与群聊关系、`conversation_log` 事件（迁移前自动备份数据库）。
3. 检查通过后停用 `astrbot_plugin_lili_state`（按约定迁移后停用；插件不会自动改 AstrBot 的插件列表）。
4. 迁移是**幂等**的：已迁移的配置项/事件不会重复覆盖或写入；`lili_state` 中非空值写进本插件，布尔开关以 lili_state 的显式值为准，其余用户已显式设置过的配置不会被覆盖。
5. 若 lili_state 数据默认位置找不到，可在配置 `lili_state_data_root` 指定其 `data` 目录。

## 注入方式

- 已观察消息：`observe_message`（`event_message_type(ALL, priority=100)`）只读取、不拦截（不调用 `stop_event`）。
- 请求前：`on_llm_request(priority=-10)` 计算状态，**角色卡等稳定块**追加到 `system_prompt`（内容不变时保持前缀缓存命中），**动态状态块**作为临时 `TextPart` 追加到 `extra_user_content_parts`（带 `_no_save`，不写入会话历史）；不修改 `prompt`/`contexts`。
- 回复后：`on_llm_response(priority=-10)` 结算情绪/好感/事件/心理层，耗时的日程/反思/LLM 情绪更新全部放到后台任务（失败只记日志，不影响回复）。
- 所有钩子 fail-open：插件未就绪或报错时只记日志，不影响正常聊天。
- 流式输出（`streaming_response`）下不依赖 `on_decorating_result`；注入在请求构造阶段完成，对流式/非流式都生效。

## 测试

```bash
# 在仓库目录（AstrBot 的 Python 环境）
TZ=Asia/Shanghai python -m pytest tests/ -q
```

当前：`142 passed`（`tests/test_core.py`、`tests/test_roleplay.py`、`tests/test_integration.py`）。测试覆盖配置空默认/校验、时钟、数据库、去重与文本工具；角色卡/关系/情绪/身体/日程/心理层/主人/群聊风格/输入状态/更新器；注入构造器、插件钩子、命令组、lili_state 迁移。

## 已知限制（M1）

- 记忆与主动消息尚未实现：`/companion memory|proactive|group|history` 为占位；`why` 的 `last_proactive` 显示"暂无记录（M3 功能）"。
- 日程 LLM 生成（`schedule_llm_enabled=true`）与情绪 LLM 更新（`mood_use_llm_for_delta=true`）在无 provider 时自动退回规则。
- 天气需要配置 `weather_api_key`，未配置时跳过天气。
- 仅验证 `aiocqhttp`；其他平台未测试。

## 许可

[MIT](LICENSE)
