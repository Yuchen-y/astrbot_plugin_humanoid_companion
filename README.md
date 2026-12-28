# astrbot_plugin_humanoid_companion（拟人陪伴）

> 本项目的开发代码均由 **DeepSeek V4.1 Flash 1214** 编写（模型驱动开发，人工仅做需求与验收）。

AstrBot 的拟人化陪伴插件：角色扮演 + 生活状态 + 关系与情绪 + 心理层 + 状态注入 + 跨会话记忆 + 主动消息与群聊 + Web 面板与桥接 API。当前版本 **1.0.0-beta.22（群聊读空气与和风天气）**。

> 配置建议先看 **[docs/DEFAULTS_REVIEW.md](docs/DEFAULTS_REVIEW.md)**（内置默认 / 推荐值 / 推荐理由 / 「你的填写」列）。

> 设计文档：[docs/DESIGN.md](docs/DESIGN.md)；记忆方案：[docs/M2_MEMORY.md](docs/M2_MEMORY.md)；主动消息：[docs/M3_PROACTIVE.md](docs/M3_PROACTIVE.md)；面板与桥接：[docs/M4_PANEL_BRIDGE.md](docs/M4_PANEL_BRIDGE.md)；变更记录：[CHANGELOG.md](CHANGELOG.md)

## 阶段路线

| 阶段 | 版本 | 内容 | 状态 |
| --- | --- | --- | --- |
| M1 | `1.0.0-beta.1` | 插件骨架、角色卡/关系/情绪/精力/身体/日程/心理层、状态注入、命令组、lili_state 迁移 | ✅ 已完成 |
| M2 | `1.0.0-beta.2` | 记忆子系统：跨会话记忆（跨群聊/群私互通/显式披露）、捕获/守卫/总结/断言/检索/注入/核心/人物卡/画像/未完成/维护/工具/历史导入/知识图谱（默认关） | ✅ 已完成 |
| M3 | `1.0.0-beta.3` | 主动消息与群聊（冲动/候选/闸门/预算/节奏/校验/投递账本/wake 驱动/群聊 flow/icebreak/topic/诊断） | ✅ 已完成 |
| M4 | `1.0.0-beta.4` | Web 面板、桥接 API、导入导出、预设、发布文档 | ✅ 已完成 |
| 默认值 | `1.0.0-beta.5` | 统一设置 518 项正式默认值（按推荐值写入 schema 与 `INTERNAL_DEFAULTS`） | ✅ 已完成 |
| 修复 | `1.0.0-beta.6` | Web 面板视图等待宿主桥接 SDK 就绪（`type="module"` + 轮询 + `bridge.ready()`） | ⚠️ 已被 beta.7 取代 |
| 修复 | `1.0.0-beta.7` | 移除脚本内误写的 body 结束标签（宿主注入 bridge 标签时会插进 `<script>` 内导致整页 JS 变文本）；面板恢复正常渲染与配置 | ✅ 已完成 |
| 优化 | `1.0.0-beta.8` | 配置页键名后显示中文说明（可搜中文）；模型/供应商配置改为 AstrBot 已接入模型的下拉选择（未接入时回退输入） | ✅ 已完成 |
| 优化 | `1.0.0-beta.9` | Web 面板整体美化；模型下拉默认项改为「未选择」（实际调用跟随 AstrBot 当前对话模型）；Embedding / Rerank 模型说明；未接入的模型类型也保留下拉框 | ✅ 已完成 |
| 优化 | `1.0.0-beta.10` | 「迁移与备份」页签新增「立即备份」与「导入 JSON…」按钮（支持仅预演）；README 移除 lili_state 迁移章节（数据已迁移完成） | ✅ 已完成 |
| 合并 | `1.0.0-beta.11` | 合并 lili_state / humanoid_life / memory_companion / proactive_social 主要能力：角色域（人际规则/思考引导/衣装/认主纪念/昵称）、记忆域（归档恢复/审计/新工具/重排熔断/衰减）、主动域（observe/note 事件接入、dry_run、LLM 闸门、收尾提示、平台熔断、群读空气）、生活域（LLM 日程开关/经历注入）；配置 543 项，28 个未生效键标注预留 | ✅ 已完成 |
| 调优 | `1.0.0-beta.12` | 默认值按审查结论调整（好感 35 / 情欲 10 / 穿搭默认关 / 经历上限 5 / 5 个人设文本默认用当前 live 配置 / 移除无效的 `last_interaction_mode`）；天气支持高德 Web服务（`weather_provider`）；新增 `schedule_custom_slots` 自定义日程；`/companion` 参数修复；`_is_admin` 回退 AstrBot 全局管理员；无记忆时注入诚实提示；配置 544 项 | ✅ 已完成 |
| 角色 | `1.0.0-beta.13` | 新增「角色」面板页签与 `/companion role` 命令：创建/删除角色、绑定/解绑 QQ→角色（写入 `role_bindings`）；修复概览「记忆条数 / 事件 / 总结」恒显示 `-`；移除仓库与 schema 示例中的个人信息 | ✅ 已完成 |
| 多角色 | `1.0.0-beta.14` | 人设文案（`bot_name`/`persona_*`/`reply_rules`）可按角色覆盖（`roles.persona_json`，未覆盖回退全局）；default 角色可改名、角色可设为默认；配置页分「通用配置项 / 角色配置项」；备份可在 Web 下载、导入支持 `.db` 备份、按钮改为「立即导入」；概览卡片跳转对应页签、主动/群聊/记忆类卡片跳转并高亮配置行；`/companion` 改为 AstrBot 指令组（19 个子指令，管理行为可见） | ✅ 已完成 |
| 修复 | `1.0.0-beta.15` | 面板「改名」「删除角色」改用页内弹窗（`askText`/`askConfirm`），不再使用被沙箱 iframe 拦截的 `window.prompt`/`confirm` | ✅ 已完成 |
| 角色 | `1.0.0-beta.16` | 角色可改 ID（`/companion role change-id` 与面板「改 ID」按钮，自动迁移关系/事件/记忆/meta 与绑定，内置角色改 ID 后重启仍记住）；删除被设为默认的角色会自动解除绑定并回退到内置角色（有数据需确认 `--force`）；概览关系表点击数值即可修改（含新增的「情欲」列）；`/companion` 指令组及 19 个子命令默认仅管理员触发；README 顶部声明代码由 DeepSeek V4.1 Flash 1214 编写 | ✅ 已完成 |
| 日常 | `1.0.0-beta.17` | Web 面板新增「日程」页签：可按角色查看今日日程（各时段活动/地点/状态、当前/下一个活动、手头未完的事、临时事件、生成时间），概览新增「今日日程」卡片点击跳转；新增 `GET /panel/schedule` 接口 | ✅ 已完成 |
| 主动消息 | `1.0.0-beta.18` | 「主动消息」页新增「等待触发」视图：可视化待发送消息数（在途 wake 消息 + 已到点/未到点的由头）、各目标冲动值与最近一次尝试/跳过原因；`/panel/proactive` 的 `waiting` 结构 | ✅ 已完成 |
| 修复 | `1.0.0-beta.19` | 群聊不再发出「（不回…）」括号内心戏：群聊提示改为要求只输出 `[SILENT]`，响应阶段识别沉默/整句括号内心戏并清空回复（不发也不记事件）；活动改为默认每轮注入（`inject_activity_mode=always`），让她知道自己在干嘛；记忆摘要用昵称/「用户」而非 QQ 号，并说明不写号码；live 旧记忆中的 `[号码]` 占位已清理 | ✅ 已完成 |
| 修复 | `1.0.0-beta.20` | 修复 Web「记忆」页「人物」栏恒显示「暂无数据」：面板读取 `memory_people`（`sqlite3.Row`）误用属性访问导致异常被吞；同时摘要写入人物卡时填入 `confidence`/`evidence_count`，live 历史人物行已回填 | ✅ 已完成 |
| 修复 | `1.0.0-beta.21` | 人物卡归属修正：`relation_hints` 的 `target` 按昵称/QQ 号解析到真实用户，指向角色（角色/你/bot/小鲸鱼）的线索忽略，无法归属的群聊路人跳过，不再全部挂到 primary_user；`primary_user` 改为确定性取最后一位发言人；live 人物卡从关系记忆重建（17 张，备份 `companion_2026-12-28_pre_people_rebuild.db`） | ✅ 已完成 |
| 修复 | `1.0.0-beta.22` | 群聊不再把 `[SILENT]` 发到群里：新增 `on_waiting_llm_request` 钩子对群聊关闭流式输出（`group_streaming_enabled` 默认 false），使 `on_llm_response` 的沉默拦截能在发送前生效（流式会把文本先发给平台）；天气新增和风天气（QWeather）支持（`weather_provider=qweather` + `weather_api_key` + `weather_api_host`，GeoAPI 城市转经纬度并缓存） | ✅ 当前 |

M4 已接入**Web 面板、桥接 API、外部 HTTP API 与导出导入**（`/companion export|import|bridge`、`/companion memory export`、AstrBot 插件页「拟人陪伴面板」可用）；M1–M4 全部完成。`1.0.0-beta.5` 按 `docs/DEFAULTS_REVIEW.md` 的推荐值统一设置全部 518 项默认值（`SCHEMA_DEFAULTS_FILLED = True`）。

## 环境要求

- AstrBot `>= 4.30.4`（在本机 AstrBot 4.30.4 + aiocqhttp / QQ 上验证）
- 平台：`aiocqhttp`（OneBot v11）
- 依赖：仅标准库与 AstrBot 自带模块，**无额外 pip 依赖**
- 测试：`pytest`（可选，仅开发用）

> 说明：钩子与 `wake_main_agent` 等接口按 AstrBot 4.30.4 实测签名编写；更低版本可能不兼容。

## 安装

1. 把本仓库放到 AstrBot 的 `data/plugins/astrbot_plugin_humanoid_companion/`（目录名须与 `metadata.yaml` 的 `name` 一致）。
2. 在该 AstrBot 配置档案（profile）的插件白名单里加入 `astrbot_plugin_humanoid_companion`，或在 WebUI「插件」页启用。
3. 重载/重启 AstrBot。控制台应出现：`[astrbot_plugin_humanoid_companion] 已加载（M4）：数据目录 ...`。

首次启用时 AstrBot 会按 `_conf_schema.json` 生成配置。**插件会把关键状态写入** `data/plugin_data/astrbot_plugin_humanoid_companion/`：

- `companion.db`：关系、事件、日程、心理层、群聊词汇、预算、迁移记录（SQLite WAL）
- `backups/`、`exports/`：`/companion backup`、`/companion export` 输出

`data/`、`*.db`、`backups/`、`exports/` 已在 `.gitignore` 中忽略，不会进入仓库。

## 配置默认值策略

**`1.0.0-beta.5` 起：`_conf_schema.json` 已按推荐值写入全部默认值（当前 546 项）**（`SCHEMA_DEFAULTS_FILLED = True`，`core/defaults.py` 末尾 `_USER_DEFAULTS` 同步 `INTERNAL_DEFAULTS`），WebUI 里直接可见并修改，开箱即用。

- **填写/复核清单**：[docs/DEFAULTS_REVIEW.md](docs/DEFAULTS_REVIEW.md)（或 `docs/defaults_review.json`）列出配置项的内置默认、推荐值、推荐理由与「你的填写」列。
- **改默认值**：编辑清单或 JSON，然后运行 `TZ=Asia/Shanghai python scripts/apply_defaults.py`（或 `--from-md docs/DEFAULTS_REVIEW.md`）即可统一重写 `_conf_schema.json` + `core/defaults.py`（`--dry-run` 可先预览）。清单由 `scripts/gen_defaults_review.py` 生成。
- 历史阶段（M1–M4）：schema 默认值曾按约定留空、由 `INTERNAL_DEFAULTS` 兜底；布尔开关当时先在 schema 填 `true` 以便在 WebUI 关闭。现在两者已一致。

完整 546 个配置项见 `_conf_schema.json`，分组为：A 基础与模型（21）、B 角色与人设（65）、C 生活与状态（99）、D 记忆与知识（189）、E 主动消息与群聊（138）、F 注入与编排（20）、G 桥接/面板/日志（14）（实际分组以 `core/defaults.py` 的 `GROUPS` 为准）。其中 34 个「声明但无运行时代码读取」的键已在 schema 描述里标注「（预留）/（未生效）」，清单见 [docs/CONFIG_UNWIRED.md](docs/CONFIG_UNWIRED.md)；`python scripts/check_config_keys.py` 可校验声明/默认值/接线三方一致。

常用项：

| 配置键 | 说明 | 内置默认 |
| --- | --- | --- |
| `bot_name` | 角色名（显示名） | 空（显示"角色"） |
| `persona_core` / `persona_oral_habits` / `reply_rules` | 角色卡核心设定 / 口癖 / 回复规则 | 空 |
| `timezone` | 时区（影响日程/安静时段/睡眠） | `Asia/Shanghai` |
| `initial_affection` / `initial_trust` / `initial_libido` | 初见关系数值 | 35 / 30 / 10 |
| `mood_sensitivity` | 情绪敏感度（0-100，60 为基准） | 60 |
| `allow_erotic_content` / `enable_lewdness` | NSFW 可开关模块总开关与淫乱度模块 | `true` / `true` |
| `inject_enabled` / `inject_token_budget` | 是否注入状态、总 token 预算（0=不限） | `true` / 3500 |
| `schedule_enabled` / `schedule_llm_enabled` | 今日日程（模板/LLM 生成） | `true` / `false` |
| `night_mode_enabled` / `night_start_hour` / `night_end_hour` | 夜间睡眠窗口 | `true` / 23 / 6 |
| `admin_ids` | 插件内部管理员 QQ 列表（面板/桥接等内部判断用；空=按 AstrBot 管理员判断）；`/companion` 命令组的触发权限由 AstrBot `PermissionType.ADMIN` 控制 | 空 |
| `role_bindings` | 多角色绑定：`QQ=角色ID`（分号或逗号分隔），`*` 为未绑定兜底/默认角色，如 `10001=role_a;*=default`；留空 = 全部走 `default` 角色 | 空 |
| `memory_enabled` | 记忆子系统总开关 | `true` |
| `memory_cross_group_enabled` | 跨群聊记忆（群 A 记忆在群 B 可见） | `true` |
| `memory_cross_private_group_enabled` | 群私互通（私聊与群聊记忆互通） | `true` |
| `private_disclosure_enabled` / `private_disclosure_require_at` | 群内显式披露通道 / 是否要求主动 @ | `true` / `true` |
| `memory_cross_platform_enabled` | 跨平台记忆（默认关，仅同 role+platform 共享） | `false` |
| `capture_group_mode` | 群聊捕获模式：`auto` / `always` / `keywords` / `off` | `auto` |
| `inject_max_chars` / `inject_top_k` | 记忆注入硬上限（4000 字）/ 相关记忆条数 | 4000 / 8 |
| `proactive_enabled` / `allow_private_chat` / `allow_group_chat` | 主动消息总开关 / 私聊允许 / 群聊允许 | `true` / `true` / `true` |
| `group_proactive_enabled` | 群聊主动总开关（默认关） | `false` |
| `generate_mode` / `wake_history_mode` | 生成模式（wake/direct/simulated）/ wake 历史处理 | `wake` / `strip` |
| `activity_level` / `min_gap_minutes` / `hourly_sends_cap` / `daily_sends_cap` | 活跃度 / 最小间隔 / 每小时上限 / 每日上限 | 42 / 20 / 16 / 30 |
| `quiet_start` / `quiet_end` | 安静时段（跨天） | 23 / 7 |

### 模型选择说明（对话模型 / Embedding / Rerank）

面板与 AstrBot 配置页里的模型项都是**下拉框**，选项来自 AstrBot 已接入的模型；首项是「**未选择**」，含义是「不指定，交给 AstrBot 自己决定」：

| 配置键 | 是什么 | 「未选择」时实际怎么走 |
| --- | --- | --- |
| `llm_provider_id` | 后台任务模型（情绪、日程、心理、记忆总结、主动消息等非主对话调用） | 跟随 **AstrBot 当前对话模型**（`get_using_provider`） |
| `llm_fallback_provider_id` | 备用模型 | 不回退（主模型失败就直接报错） |
| `life_llm_provider_id` | 生活任务覆盖（情绪 / 日程 / 心理） | → `llm_provider_id` → AstrBot 当前对话模型 |
| `memory_llm_provider_id` | 记忆任务覆盖（总结 / 画像 / 核心记忆整理） | → `llm_provider_id` → AstrBot 当前对话模型 |
| `proactive_llm_provider_id` | 主动消息覆盖（`generate_mode=direct` 或补救重试时用） | → `llm_provider_id` → AstrBot 当前对话模型 |
| `embedding_provider_id` | **Embedding 模型**：把文字转成一串数字（向量），用于按「意思相近」而不是「字面相同」找回记忆（例如「胃不舒服」能召回「胃炎」） | 用 AstrBot 已接入的第一个 Embedding 模型；没接入 → 记忆检索只用关键词（`memory_fts`） |
| `memory_embedding_provider_id` | 记忆向量检索的 Embedding 模型覆盖项 | → `embedding_provider_id` → 第一个 Embedding 模型 → 无则只用关键词 |
| `rerank_provider_id` | **Rerank 模型**：给「问题 × 候选记忆」逐对打分，把最相关的排到前面（向量/关键词召回之后的重排） | 用 AstrBot 已接入的第一个 Rerank 模型；没接入 → 不重排 |
| `memory_rerank_provider_id` | 记忆检索重排的 Rerank 模型覆盖项 | → `rerank_provider_id` → 第一个 Rerank 模型 → 无则不重排 |

- **主对话回复不用这些键**：用户发消息后的回复由 AstrBot 自己的对话模型生成，插件只做状态/记忆注入。
- **Embedding / Rerank 不是必须的**：没接入时插件自动退回「关键词检索 + 不重排」，功能仍可用（`retrieval_mode=auto` 会自己选）。
- 相关开关：`retrieval_embedding_enabled`、`retrieval_rerank_enabled`、`retrieval_mode`（`auto`/`keyword`/`embedding`）、`retrieval_embedding_weight`、`retrieval_embedding_top_k`、`retrieval_rerank_candidate_limit` 等。
- 若 AstrBot 里某种模型一个都没接入（例如本机常见的没有 Embedding/Rerank），下拉框仍然显示「未选择」，并在下方提示「AstrBot 当前未接入…，接入后此处会自动出现」；接入后刷新即可选。

## 命令

主命令 `/companion`（别名 `/伴侣`），已改为 **AstrBot 指令组**（`@filter.command_group`）：每个子命令都是独立叶子，会在 AstrBot WebUI 的「管理行为/指令管理」里按指令组列出并带描述；直接发送 `/companion` 会返回该指令组的树状帮助。所有命令也支持直接用 `/companion <子命令>`：

| 命令 | 说明 |
| --- | --- |
| `/companion`、`/companion help` | 帮助 |
| `/companion status` | 角色/关系/身体/日程/NSFW 模块/注入概览 |
| `/companion why` | 上次注入诊断：token、块列表、丢弃项；`last_proactive`（主动消息上次原因码与闸门） |
| `/companion state`、`state set <字段> <值>` | 查看/设置关系数值（affinity、trust、mood、lewdness、depravity、energy 等） |
| `/companion schedule` | 今日日程与当前/下一时段 |
| `/companion persona show [角色ID]`、`persona edit <字段> <内容> [角色ID]`、`persona reload` | 查看/修改/重载角色卡；非 `default` 角色上的修改写入该角色的覆盖（存 `roles.persona_json`），未覆盖字段回退全局，空内容=清除覆盖 |
| `/companion import-lili [--dry-run]` | 从 lili_state 迁移配置与状态（幂等；重复执行不会覆盖已迁移项） |
| `/companion self-check` | 自检：配置校验、数据库完整性、插件就绪状态 |
| `/companion export [--redact]`、`backup` | 导出配置/记忆/统计 JSON（`--redact` 脱敏）、备份数据库 |
| `/companion import <文件\|JSON> [--dry-run]` | 导入配置与记忆（管理员；导入前自动备份） |
| `/companion bridge [methods\|state\|relation\|memories\|pause\|resume]` | 桥接 API 调试（管理员） |
| `/companion config export\|import <json>\|reset\|preset <default\|low\|high>` | 配置导出/导入/重置/一键预设 |
| `/companion memory stats` | 记忆统计（数量 + 开关状态） |
| `/companion memory search <关键词>` | 搜索记忆（管理员；群聊不显示正文） |
| `/companion memory list [N]` | 最近记忆（管理员） |
| `/companion memory explain <id>` | 解释某条记忆的可见性与来源（管理员） |
| `/companion memory core [list\|add <内容>\|del <ID>\|pin <ID>]` | 核心记忆管理（管理员） |
| `/companion memory forget <id>` | 删除一条记忆（管理员） |
| `/companion memory restore <id>` | 恢复已归档/被取代的记忆（管理员） |
| `/companion memory archived [N]` | 查看已归档记忆（管理员） |
| `/companion memory audit [N]` | 查看记忆审计日志（管理员） |
| `/companion memory import-history [--dry-run]` | 导入宿主历史会话（管理员） |
| `/companion memory decay [--dry-run]` / `backup` | 衰减与归档 / 备份记忆数据库（管理员） |
| `/companion memory kg [list\|add <主语> <关系> <宾语>\|clear]` | 知识图谱（默认关；管理员） |
| `/companion memory export [--redact\|--full]` | 导出记忆包（默认脱敏；管理员） |
| `/companion proactive [status\|on\|off\|trigger\|preview\|budget]` | 主动消息状态/暂停/手动触发/预览/额度 |
| `/companion group [status\|on\|off\|list]` | 群聊主动开关与群状态（on/off 需管理员） |
| `/companion role [list\|create <角色ID> [显示名] [--default]\|rename <角色ID> <名称>\|change-id <旧ID> <新ID>\|default <角色ID>\|bind <QQ> <角色ID>\|unbind <QQ>\|delete <角色ID> [--force]]` | 角色管理：创建/改名（显示名）/改 ID（迁移数据与绑定）/设为默认/绑定/解绑/删除（管理员；`default` 可改名与改 ID，删除会自动解绑并回退内置角色，有数据时需 `--force`） |
| `/companion history import [--dry-run]` | 导入宿主历史会话（管理员） |
| `/companion debug on\|off` | 切换注入/主动消息调试日志（管理员） |

**权限：`/companion` 指令组及其全部 19 个子命令默认仅管理员可用**（AstrBot `PermissionType.ADMIN`，每个叶子都挂了管理员过滤；AstrBot 管理员名单见宿主配置 `admins_id`）。不再区分「群聊/私聊默认视为管理员」——私聊非管理员也看不到管理命令。

## 记忆系统（M2）

对应方案与全部判定细节：[docs/M2_MEMORY.md](docs/M2_MEMORY.md)。

### 跨会话受众模型

每条记忆有 `audience`（`global` / `user` / `group` / `private`）、`sensitivity`（`normal` / `sensitive` / `private` / `secret`）、`cross_scene_safe`、`origin_*`（来源会话/渠道/对端）与 `memory_sessions`（出现在哪些会话里）。

| audience | 含义 | 默认来源 |
| --- | --- | --- |
| `global` | 公开/角色自身常识，任何会话可见 | 机器人自我记忆、公开信息 |
| `user` | 关于某人的非敏感信息（`subject_user_id` 指代） | 私聊普通陈述 |
| `group` | 某个群的公开信息 | 群聊公开内容 |
| `private` | 敏感/亲密/明确保密（`sensitivity` 至少 `private`） | 私聊敏感内容、群聊中敏感内容、显式秘密 |

两个独立开关（均默认开启）：

- `memory_cross_group_enabled`：跨群聊——`group` 记忆在同平台的其他群可见（需成员/主体/安全条件）。
- `memory_cross_private_group_enabled`：群私互通——私聊的 `user` 记忆可进群（主体在场时），群聊的 `group` 记忆可进私聊（成员/主体/`cross_scene_safe`）。

**显式披露（`private` 记忆进群）**：`private` 记忆默认**不注入群聊**，也**不随互通开关自动进群**；仅当同主体在群里**主动 @** 机器人并要求转述私聊内容时，经“显式披露”通道**当次**可用（`memory_sessions.via="explicit_disclosure"`，默认不持久化到该群）；`secret` 还需明确许可词（“可以告诉他/可以说”）。非主体、管理员代说、“@bot 说说今天天气”等均不触发。

**真人式统一记忆**：当两个开关都开启时，同一 `role+platform+subject+canonical_key` 的记忆跨受众统一合并（不再按来源会话拆分），`audience` 由敏感级与来源推导（sensitive/private → `private`；有群来源 → `group`；私聊普通 → `user`；bot/公开 → `global`）；合并取更严的敏感级、`cross_scene_safe` 取或、`importance/confidence` 取大、追加证据与 `memory_sessions` 来源。只开一个开关或都关闭时按来源会话/对端分开合并。

隐私红线：群聊命令/注入不打印 `private`/`secret` 正文；敏感条目不进群聊核心记忆、人物卡与画像；跨平台默认关闭；管理员不能代他人披露。

### 功能

- **捕获与守卫**：用户消息 / 机器人回复入 `events`；低信息守卫、话题切换守卫（`topic_shift_guard_*`）、近期事实守卫（`recent_fact_guard_*`）、跨窗口连续性（`cross_window_*`）；群聊捕获模式 `capture_group_mode`（`auto`/`always`/`keywords`/`off`，`auto` = 被 @/回复/关键词/群内近期活跃才捕获）；私聊捕获 `capture_private_enabled`。
- **总结与断言**：按 `summary_min_events` / `summary_trigger_interval_minutes` 触发 LLM 总结（`summary_*`：事件数、输入/输出上限、重试、退避、每小时调用上限、并发、熔断、隔离重试）；输出 JSON 含 `summary` / `assertions` / `self_experience` / `open_loops` / `resolved_open_loops`；断言层写入 `memory_assertions`（去重、合并、更正 `supersedes`）；无 provider/失败时保留事件并记录原因。
- **写入与合并**：`MemoryWriter` 把断言转成 `memories`（含 `canonical_key`、`fingerprint` 幂等、去重合并 `merge_into`、`supersedes` 更正、敏感分级与受众收紧 `tighten`）；写入受 `write_gate` 门控（第一人称校验、玩笑/假设/转述识别、敏感词脱敏 `redact_sensitive_text`）。
- **检索**：`Retriever.recall` —— 关键词（FTS5 bigram / 相似度）+ 可选 embedding（`embedding_provider_id`，失败降级纯关键词）+ 可选 rerank（`rerank_provider_id`）+ 时间衰减 `freshness` + 重要度/置信度/强化 + 作用域加成 + MMR 去重；召回闸门 `recall_gate_mode`；可见性判定 `decide_visibility`（按受众/在场/开关/披露返回原因码）。
- **分槽注入**：`memory_core`（核心记忆，冻结快照缓存）、`memory_relevant`（相关记忆）、`memory_persona`（人物卡）、`memory_open_loop`（未完成话题）、`memory_recent`（最近事件）、`memory_cross_session`（跨会话近况，不含 `private`）、`memory_kg`（知识图谱，默认关）；各自预算与优先级，总硬上限 `inject_max_chars`（4000 字，不随配置放宽）；全部走 `TextPart.mark_as_temp()` 临时注入，不写历史。
- **核心记忆 / 人物卡 / 画像 / 未完成**：`core_memory_blocks` 自动蒸馏（`core_auto_distill_enabled`）与 `/companion memory core` 管理；`persona_cards` 人物卡（印记、特征、权重、吸收、群常客）；`portrait` 画像（LLM 更新，`portrait_*`）；`open_loops` 未完成话题（总结产出 + 手动）。
- **维护**：衰减/归档（`decay_*`）、保留期清理（`retention_*`）、每日备份（`backup_*`）、WAL checkpoint、周期任务 `run_periodic`。
- **工具**（LLM 工具，受 `tool_*_enabled` 控制）：`memory_search`、`memory_remember`（群聊受 `allow_group_remember` 限制）、`memory_note`、`memory_people`、`memory_reconstruction`（默认关）。
- **历史导入**：`/companion memory import-history` 读取宿主 `conversation_manager` 的私聊历史（`history_import_*`：仅私聊、最大会话数、最大事件数），去重写入 `events`（`imported=1`）。
- **知识图谱**：默认关的最小实现（`knowledge_graph_enabled=false`；`knowledge_nodes`/`knowledge_edges` 两表，从断言抽取简单三元组，启用后注入 `memory_kg` 块）。
- **供 M3/M4 使用的接口**：`MemoryService.capture_user/capture_bot/build_injection/after_turn/drain/stats/search/explain/forget`、`MemoryTools`、`MemoryStore`。


## 注入方式

- 已观察消息：`observe_message`（`event_message_type(ALL, priority=100)`）只读取、不拦截（不调用 `stop_event`）。
- 请求前：`on_llm_request(priority=-10)` 计算状态，**角色卡等稳定块**追加到 `system_prompt`（内容不变时保持前缀缓存命中），**动态状态块**作为临时 `TextPart` 追加到 `extra_user_content_parts`（带 `_no_save`，不写入会话历史）；不修改 `prompt`/`contexts`。
- 回复后：`on_llm_response(priority=-10)` 结算情绪/好感/事件/心理层，耗时的日程/反思/LLM 情绪更新全部放到后台任务（失败只记日志，不影响回复）。
- 所有钩子 fail-open：插件未就绪或报错时只记日志，不影响正常聊天。
- 流式输出（`streaming_response`）下不依赖 `on_decorating_result`；注入在请求构造阶段完成，对流式/非流式都生效。
- **群聊默认关闭流式**：`on_waiting_llm_request` 钩子对群聊事件设 `enable_streaming=False`（`group_streaming_enabled=false` 时），这样 `on_llm_response` 的清空/改写会在发送前生效——流式模式下文本在模型生成时已直接发给平台，`[SILENT]` 等沉默判定无法撤回。私聊仍保持宿主配置的流式设置。

## 主动消息与群聊（M3）

完整说明：[docs/M3_PROACTIVE.md](docs/M3_PROACTIVE.md)。

- **触发**：心跳（`heartbeat_min_minutes`–`heartbeat_max_minutes`）定时 `tick`；私聊按**冲动**（urge，随时间按活跃度/好感/心情回填，阈值 `2.10`，发送后扣减）+ **候选由头**（问候/追话/接话/突然想起/未完成话题/回访/收尾/特别关心/亲密/分享/查岗）触发；群聊按群状态触发（flow/icebreak/topic/silence_followup/closeout）。
- **闸门**（`proactive/guards.py`）：总开关 → 暂停 → 私聊/群聊允许 → 安静时段（`quiet_start`–`quiet_end`）→ 夜间睡眠 → 精力下限 → 冷却（`user_cooldown_minutes`）→ 间隔（`hard_gap_minutes`/`min_gap_minutes`）→ 预算（`hourly_sends_cap`/`daily_sends_cap`）与熔断（10 分钟内失败 ≥2 → `BREAKER_OPEN`）→ 静默放弃（`silent_giveup_days`/`no_reply_streak`）。每次被拦都会写 `last_proactive:{umo}`（原因码 + 闸门），`/companion why` 可读。
- **生成模式** `generate_mode`：
  - `wake`（默认）：`wake_main_agent` 走完整主代理管道；`on_llm_request` 注入 `【主动消息任务】` 临时块（`_no_save`，不写历史）；`on_llm_response` 校验并在需要时改写 `resp.result_chain`/`completion_text`；`after_message_sent` 清理合成 user 消息（`wake_history_mode=strip`）并写回记忆；
  - `direct`：`Provider.chat` 生成 → 校验 → `send_burst` → 手动写历史；
  - `simulated`：只记账不发送（`simulated_message_enabled` 可强制）。
- **校验与补救**：`verify_text` 检查空/纯标点/纯动作/意图泄露/模板句/括号不成对/超长/与最近发送重复（相似度 ≥0.72）；失败按 `remedy_retry_enabled`/`remedy_retry_attempts` 重试。
- **投递账本**：`proactive_ledger`（`pending → delivered/failed/unknown`，幂等键防重）；`store_message_text=false` 时不保存正文；`persist_proactive_history=false` 时不写回会话历史。
- **群聊**：`group_proactive_enabled` 默认关（群聊主动总开关，且需 `allow_group_chat`）；`group_flow_*`、`group_icebreak_*`、`group_topic_*`、`group_silence_followup_*`、`group_closeout_*`、`group_targets`、`group_proactive_gap_seconds`、`group_cross_bot_gap_seconds`、`group_message_retention_days` 等 E 组配置；群消息缓存在 `group_state.meta.recent`（按保留期清理）。
- **普通轮提示**：冲动接近阈值时在普通轮注入 `【此刻的念头】`（`proactive_hint`，最低优先级 13）。
- **诊断**：`/companion proactive status|on|off|trigger|preview|budget`、`/companion group status|on|off|list`、`/companion debug on|off`、`/companion why`。
- **接口**：`ProactiveEngine.try_once/tick/on_wake_request/on_wake_response/after_wake_sent/hint_block/explain/status`、`GuardChain`、`UrgeManager`、`CandidateBuilder`、`Delivery`、`GroupManager`。

## 面板、桥接与导出导入（M4）

完整说明：[docs/M4_PANEL_BRIDGE.md](docs/M4_PANEL_BRIDGE.md)。

- **Web 面板**：`metadata.yaml` 声明 `views: panel`（`target: plugin_page`），页面 `views/panel/index.html`（概览 / 记忆 / 事件 / 日程 / 主动消息 / 角色 / 配置 / 迁移与备份 / 自检）；`PanelService.register(context)` 注册 25 条 `/astrbot_plugin_humanoid_companion/panel/...` API（`/panel/overview`、`/panel/memories`、`/panel/memory/search`、`/panel/memory/restore`、`/panel/memory/audit`、`/panel/events`、`/panel/schedule`、`/panel/proactive`、`/panel/proactive/action`、`/panel/config`、`/panel/config/update`、`/panel/transfer`、`/panel/backup`、`/panel/backup/download`、`/panel/import`、`/panel/roles`、`/panel/roles/create`、`/panel/roles/rename`、`/panel/roles/change-id`、`/panel/roles/default`、`/panel/roles/bind`、`/panel/roles/unbind`、`/panel/roles/delete`、`/panel/relation/update`、`/panel/diagnostics`）；「迁移与备份」页签有「立即备份」与「立即导入」按钮（可选「仅预演」；导入 `.json` 导出包或 `.db` 备份文件，备份列表每行有「下载」）；配置页顶部可切「通用配置项 / 角色配置项」并选择角色，敏感键打码、保存做类型转换；概览卡片点击可跳转到角色/记忆/事件页，主动消息/群聊主动/跨群记忆/群私互通/显式披露等卡片点击会跳转到配置页并高亮该配置项；「主动消息」页顶部有「等待触发」视图（待发送消息计数、在途消息、待触发由头、冲动值、目标与最近一次尝试）；`panel_enabled=false` 时页面只显示提示。
- **桥接 API**（`bridge_enabled=true`）：`plugin.bridge.get_state/get_relation/get_schedule/get_memories/add_memory/proactive_pause/proactive_resume/on_event/dispatch/list_methods`；其他插件用 `context.get_registered_star("astrbot_plugin_humanoid_companion").star_cls` 或 `web.bridge.get_plugin(context)` 取实例；失败返回 `{ok: false, error}`，不抛异常。
- **外部 HTTP API**（`external_api_enabled=false` 默认关）：`/health`、`/state`、`/relation`、`/schedule`、`/memories`、`/remember`、`/proactive/pause|resume`；`external_api_token` 走 `Authorization: Bearer`；`external_api_port>0` 才监听（默认 `127.0.0.1`）。
- **导出/导入**：`/companion export [--redact]`（`data_dir/exports/export_<ts>.json`，`schema=humanoid_companion.export.v1`）、`/companion import <文件|JSON> [--dry-run]`（导入前自动备份到 `backups/pre_import_<ts>.db`；配置 → 核心记忆 → 未完成话题 → 记忆，指纹幂等，脱敏条目跳过）、`/companion memory export [--redact|--full]`。
- **命令**：`/companion export|import|bridge`、`/companion memory export`（管理员；群聊不打印正文）。
- **生命周期**：`initialize()` 启动心跳 → 注册面板 API → 启动外部 API；`terminate()` 停止外部 API 并关闭数据库。

## 测试

```bash
# 在仓库目录（AstrBot 的 Python 环境）
TZ=Asia/Shanghai python -m pytest tests/ -q
```

当前：`404 passed`（`tests/test_core.py`、`tests/test_roleplay.py`、`tests/test_memory.py`、`tests/test_proactive.py`、`tests/test_panel_bridge.py`、`tests/test_integration.py`、`tests/test_lili_ext.py`、`tests/test_life_ext.py`、`tests/test_memory_ext.py`、`tests/test_config_keys.py`、`tests/test_v12_ext.py`、`tests/test_v13_ext.py`、`tests/test_v14_ext.py`、`tests/test_v19_ext.py`、`tests/test_v22_ext.py`）。测试覆盖配置默认/校验/键一致性、时钟、数据库、去重与文本工具；角色卡/关系/情绪/身体/日程/心理层/主人/群聊风格/输入状态/更新器/衣装/人际规则/思考引导；群聊流式关闭与沉默拦截；记忆受众/可见性/披露/守卫/分类/存储/写入/总结/检索/注入/核心/人物卡/维护/历史导入/服务/知识图谱/归档恢复/审计/新工具；主动消息冲动/校验/分条/闸门/候选/群状态/投递/引擎/wake 钩子/事件接入/dry_run/LLM 闸门/熔断/等待触发视图/命令；沉默回复拦截/活动默认注入/记忆说话人昵称；桥接 API/面板（25 接口，含事件/日程/备份下载/.db 导入/角色管理/角色改 ID/关系改数值/配置分域）/外部 HTTP API/导出导入/命令集成/初始化注册；注入构造器、插件钩子、指令组与叶子派发、按角色人设覆盖、角色改 ID/删除回退、关系改数值、指令组管理员权限、lili_state 迁移、记忆钩子与命令。

## 已知限制（M4）

- 面板页面为单文件原生 JS（无构建步骤），覆盖 25 个面板接口（事件/日程/备份下载/.db 导入/恢复/审计/角色管理/角色改 ID/关系改数值/配置分域）；外部 HTTP API 无 TLS/限流，默认只监听 `127.0.0.1`。
- 导入仅恢复配置/记忆/核心记忆/未完成话题，不恢复关系数值、日程、账本等运行时状态。
- 未做真机 24h 观察（当前环境无真实 QQ/LLM 凭据）；面板与桥接在本地测试与 AstrBot 配置对象上验证。
- 主动消息 `wake` 模式依赖宿主 `wake_main_agent`（AstrBot 4.30.4 已实测）；低版本可改 `generate_mode="direct"`。
- 群聊主动默认关闭；群聊收口/参考库为轻量实现，未做跨机器人协调（仅 `group_cross_bot_gap_seconds` 节流）。
- 多角色（`role_bindings` / 面板「角色」页签）隔离数据（关系、日程、身体/周期、记忆、心理、事件、心情日志、群风格等）；人设文案（`bot_name`、`persona_*`、`reply_rules`）已支持按角色覆盖（存 `roles.persona_json`，未覆盖的字段回退全局；`default` 角色即全局配置）。`role_bindings` 的 `*` 项为未绑定用户的兜底角色（即面板里的「默认角色」）。角色可改 ID（迁移关系/事件/记忆/会话/meta 与绑定）；内置角色改 ID 记录在库 meta `builtin_role_id`，重启后仍生效；删除角色会自动解除其绑定（含 `*`）并回退到内置角色。
- 知识图谱仅最小实现（默认关），不做实体消歧/多跳推理。
- embedding / rerank 依赖宿主 provider；未配置时自动退回关键词检索。
- 记忆总结、画像更新、情绪 LLM 更新需要可用的 LLM provider；不可用时只走规则/模板路径。
- 日程 LLM 生成（`schedule_llm_enabled=true`）与情绪 LLM 更新（`mood_use_llm_for_delta=true`）在无 provider 时自动退回规则。
- 天气支持和风天气（`weather_provider=qweather`，填 `weather_api_key` + `weather_api_host`，API Host 为控制台分配的 `xxx.qweatherapi.com`）、高德 Web服务（`weather_provider=auto/amap` + `weather_api_key`）与 OpenWeatherMap（`weather_provider=owm` + `weather_api_key`）；未配置 Key 时走 wttr.in（国内可能不准）。高德需使用「Web服务」类型 Key（不是 Web端 JS API Key）。
- 群聊默认关闭流式输出（`group_streaming_enabled=false`），以便在发送前拦截 `[SILENT]`/括号内心戏；如需恢复流式可设为 `true`，但沉默回复可能已被发出。
- 合并能力中，`docs/CONFIG_UNWIRED.md` 所列 34 个键为预留/未生效（如日程打断、多 bot 兄弟对话、核心整理定时任务、作用域/群话题记忆等），仅做配置声明与说明，未实现运行时行为。
- 主动消息 `llm_gate` 会额外调用一次 LLM 判定是否发送，费用与延迟随调用量增加；`dry_run` 不会写账本与状态。
- `outfit` 衣装按场景/时段模板生成，未接入图片/换装资源。
- 仅验证 `aiocqhttp`；其他平台未测试。

## 许可

[MIT](LICENSE)
