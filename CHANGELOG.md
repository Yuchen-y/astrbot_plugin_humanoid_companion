# Changelog

本项目遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/) 的预发布节奏：
M1 = `1.0.0-beta.1`，M2 = `1.0.0-beta.2`，M3 = `1.0.0-beta.3`，M4 = `1.0.0-beta.4`。

## 1.0.0-beta.1 — M1：角色扮演与生活状态（2026-12-25）

### 新增

- **插件骨架**：`main.py` 生命周期、`metadata.yaml`、AstrBot 配置 schema（207 项，分组 A/B/C/F/G，默认值留空）、`/companion`（`/伴侣`）命令组。
- **角色卡**：`persona_*` 11 个角色字段 + `reply_rules` + `bot_name`；关系阶段阈值（陌生/熟悉/亲近/暧昧/恋人，按好感度 20/40/60/80 分段）；特殊关系名单（好友/同学邻居/敌人/宿敌/无限制）；NSFW 可开关模块（`allow_erotic_content` + `enable_lewdness` + 淫乱度/恶堕）。
- **关系与情绪**：
  - SQLite（WAL）持久化：`relations`、`events`、`schedule_slots`、`processes`、`goals`、`decisions`、`mood_log`、`jargon`、`style_prefs`、`injection_log`、`audit`、`budget`、`meta` 等表，自动建表与备份。
  - 规则引擎：感谢/正向/负面/辱骂/亲密词命中 → 好感/信任/情绪/攻击性/淫乱度/恶堕增量（带单次上限 `mood_affection_delta_cap`、负面连击、冷却 `cooling_*`）；情绪 `emotion` 与 `mood` 双轨；`mood_use_llm_for_delta` 时按消息间隔批量调用 LLM 修正（不可用时退回规则）。
  - 五维数值：好感、信任、亲密（`intimacy`）、性欲（`libido`）、攻击性（`aggression`）+ 情绪（`mood`）、精力（`energy`）、社交能量（`social_energy`）、淫乱度（`lewdness`）、恶堕（`depravity`）。
- **生活状态**：
  - 身体：精力随消息消耗/按分钟恢复（受周期相位倍率影响）、饥饿（`meal_interval_hours`）、久坐（`sitting_discomfort_minutes`）、生理周期四级相位（经期/卵泡期/排卵期/黄体期，`cycle_length`/`cycle_start`）、精力与社交能量描述。
  - 天气：可选的天气 API + 缓存，未配置/失败时跳过且不阻塞。
  - 日程：`00:00–07:00` 睡眠 + 模板日程；`schedule_llm_enabled` 时可接触发 LLM 生成并容错回退；按当前时间同步/暂停当前活动，任务/日程级 TTL 与中断语义在 `_ensure_today` / `sync_process` 中实现（M2/M3 复用）。
  - 心理层：心事（rumination，`psyche_rumination_threshold` 触发）、自我模型（traits 由事件/决策/目标沉淀）、目标（`goals`，活跃上限 `goals_max_active`）、决策记录（`decisions`）、夜间反思（`psyche_daily_cap` 限额）。
  - 主人模块：`master_qq` / `master_title`、认主守卫（冒充主人检测 `CLAIM_PATTERNS`、否认 `master_deny_claim`、护短 `master_defend_probability`）、失联与纪念日（`master_absence_days`、`master_since`）、暗号（`master_password_enable`）。
  - 群聊风格：黑话（引号/英文词、出现次数阈值、每日注入上限）、表达偏好（语气词/笑点词）、回声检测（`reply_echo_enabled`）。
  - 对方状态（输入状态）：`input_state_enabled` 时记录最近消息/间隔，注入"对方正在输入"类描述（M3 与流式输入事件复用）。
- **注入与编排**：
  - `InjectBuilder`：稳定块（角色卡/回复规则 → `system_prompt`）+ 动态块（状态/身体日程/心事/关系身份/群聊氛围/对方状态 → 临时 `TextPart`，`_no_save` 不写历史），按优先级与 `inject_token_budget` 裁剪并记录 `last_injection:{umo}`；不修改 `prompt`/`contexts`。
  - 去重与防重复：`observe_message` 只读不拦截；`on_llm_response` 用 `resp_key` 防重复结算；LLM 模板输出清理（`clean_reply`/`looks_like_template`）；`injection_log`/`audit` 可审计。
- **命令**：`status`、`why`、`state [set]`、`schedule`、`persona show|edit|reload`、`import-lili [--dry-run]`、`self-check`、`export`、`backup`、`config export|import|reset|preset`、`help`；管理员门禁。
- **迁移**：`LiliImporter` 从 `astrbot_plugin_lili_state` 迁移同名配置（11 个角色字段 + `reply_rules` + 初始数值/关键词/名单/口吃概率）、私聊与群聊关系（`emotion→mood`、群聊 `per_user`）、`conversation_log`（`lili_user`/`lili_bot` 事件）；迁移前自动备份，配置/事件幂等（`lili_config_migrated` meta），`--dry-run` 预演。
- **文档与测试**：`docs/DESIGN.md`、本 README、`CHANGELOG.md`；`tests/` 141 个用例（core / roleplay / integration）。

### 说明 / 已知限制

- 记忆子系统（M2）与主动消息（M3）、Web 面板/桥接（M4）尚未实现；相关命令为占位。
- 配置项默认值按约定全部留空（内部默认值在 `core/defaults.py`）；51 个内部默认 `true` 的布尔开关在 schema 中先填 `true` 以便能关闭，待整体完成后统一设置正式默认值。
- 仅验证 `aiocqhttp` 平台与 AstrBot 4.30.4。
