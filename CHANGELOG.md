# Changelog

本项目遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/) 的预发布节奏：
M1 = `1.0.0-beta.1`，M2 = `1.0.0-beta.2`，M3 = `1.0.0-beta.3`，M4 = `1.0.0-beta.4`，默认值 = `1.0.0-beta.5`，桥接修复 = `1.0.0-beta.6`，桥接注入修复 = `1.0.0-beta.7`，配置页中文说明与模型下拉 = `1.0.0-beta.8`，界面美化与模型下拉默认项 = `1.0.0-beta.9`，面板备份/导入按钮 = `1.0.0-beta.10`，合并补全与配置诚实化 = `1.0.0-beta.11`，默认值调优与高德天气 = `1.0.0-beta.12`，角色管理与概览修复 = `1.0.0-beta.13`，按角色人设与配置分域 = `1.0.0-beta.14`，面板弹窗修复 = `1.0.0-beta.15`，角色改 ID 与指令组权限 = `1.0.0-beta.16`，Web 日程页签 = `1.0.0-beta.17`，主动消息等待触发视图 = `1.0.0-beta.18`，沉默判定与活动注入修复 = `1.0.0-beta.19`，人物栏修复 = `1.0.0-beta.20`，人物卡归属修复 = `1.0.0-beta.21`，群聊流式关闭与和风天气 = `1.0.0-beta.22`。

## 1.0.0-beta.22 — 群聊读空气（流式关闭）与和风天气（2026-12-28）

> 需求（m11666）：读空气还是有点问题，会发送 `[SILENT]`，群聊 139571769 有案例；另外天气 API 支持一下和风天气的 API Key。

### 修复

- **群聊仍发出 `[SILENT]`**：根因不在沉默判定本身，而在宿主开启了流式输出（大肥鱼 profile `provider_settings.streaming_response=true`）。群聊文本在模型生成过程中就通过 `TextDelta` 流式发给平台，插件的 `on_llm_response` 清空要等整轮生成结束（`_complete_with_assistant_response` 之后）才执行，此时 `[SILENT]` 早已发出；且 `ResultDecorateStage` 遇到 `STREAMING_RESULT` 直接返回，`on_decorating_result` 也无法拦截。
  - 新增 `@filter.on_waiting_llm_request()` 钩子：在 `prepare_agent_input` 阶段（`run_turn` 之前、消息确定要调用 LLM 时）对群聊事件写 `enable_streaming=False`；AstrBot 随后的 `input.streaming` 与 `MainAgentSession._build_config` 的 `streaming_response` 会按该覆盖值生效，模型不再流式输出，`on_llm_response` 的沉默判定即可在发送前清空回复。
  - 新增配置 `group_streaming_enabled`（bool，默认 `false`，E 组）：设为 `true` 可恢复群聊流式，但沉默回复可能被发出；私聊不受影响（仍跟随宿主流式设置）。
  - `_FilterStub` 补 `on_waiting_llm_request` 测试桩。

### 新增

- **和风天气（QWeather）**：`weather_provider` 新增取值 `qweather`；`weather_api_key` 填和风 API KEY；新增配置 `weather_api_host`（string，默认空，C 组）填控制台分配的 API Host（如 `abcxyz.qweatherapi.com`；旧 `devapi.qweather.com` 已返回 403 invalid-host）。
  - 城市名经 GeoAPI `GET https://{host}/geo/v2/city/lookup?location=...&number=1&lang=zh` 转经纬度并缓存到 meta `weather_qgeo:{地点}`（也支持直接填 `经度,纬度`）；实时天气 `GET https://{host}/weather/v1/current/{lat}/{lon}?lang=zh`，请求头 `X-QW-Api-Key`；
  - 解析 `condition.text`、`temperature.value`、`feelsLike.value`、`humidity`（新版为 0~1 小数，自动换算百分比），输出如「少云，32°C，体感34°C，湿度69%」；
  - `weather_provider=qweather` 但缺 Key 或 API Host 时回退 wttr.in；`weather_provider` 的枚举约束同步加入 `qweather`；`scripts/gen_defaults_review.py` 与 `docs/DEFAULTS_REVIEW.md` / `docs/defaults_review.json` 重新生成（546 键）。

### 变更

- 配置项 544 → 546（`weather_api_host`、`group_streaming_enabled`）；`tests/test_core.py` 分组数断言更新；版本 `1.0.0-beta.22`；README 版本行/路线表/配置数量/已知限制/测试数（404）。

### 测试

- 新增 `tests/test_v22_ext.py`（11 个）：群聊钩子关闭流式、私聊不变、`group_streaming_enabled=true` 恢复、插件禁用不动事件；和风 provider 选择与回退、API Host 归一化、坐标解析、实时天气解析（含体感去重/湿度换算）、GeoAPI 查询与缓存、完整 refresh 流程、直接经纬度跳过 GeoAPI。
- 全套 `404 passed`；`python3 scripts/check_config_keys.py` 通过（546 声明键、未接线 34 项均在白名单）。

## 1.0.0-beta.21 — 人物卡归属修复（2026-12-28）

> 跟进 m11456：人物栏可见后，发现 live `memory_people` 的人物卡归属错位——所有 `relation_hints` 都被挂到 `primary_user` 名下，且把指向角色（「角色（小鲸鱼）」「角色鱼鱼」等）的线索也写成了人物卡。

### 修复

- `memory/summarizer.py` 新增 `resolve_person_target()`：先按昵称匹配本窗口发言人，再按文本里的 QQ 号（`用户2956558598`、`清清(3499132069)`）；`about=user` 或泛称（用户/对方/TA/群友…）回落 `primary_user`；指向角色（`你`/`bot`/`AI`/`助手`/`自己`/`角色…`/`bot_name`）一律忽略；无法归属的群聊路人跳过。
- `primary_user` 改为确定性取「最后一位非 bot 发言人」（原 `next(iter(set))` 顺序不稳定）。
- `upsert_person` 写入 `confidence=0.5`、`evidence_count`；人物卡昵称取发言人的常用昵称，过滤空白与 `System`。

### 数据修复

- live DB 备份 `backups/companion_2026-12-28_pre_people_rebuild.db`，清掉 29 条错位人物卡，按 `memories` 的 `relation` 类记忆重建 17 条（16 个小鲸鱼 + 1 个主人；群号 859524696 不作为人物）。

### 测试

- 新增 `tests/test_people_ext.py`（3 个）：`resolve_person_target` 各分支、群聊摘要按 target 归属到三位发言人且角色目标不建卡、私聊 `about=user` 回落 `primary_user`。
- 全套 `393 passed`；`python3 scripts/check_config_keys.py` 通过。

## 1.0.0-beta.20 — 人物栏修复（2026-12-28）

> 需求（m11456）：Web 端「记忆」页的「人物」栏显示「暂无数据」，问是干什么的、是否 bug。

### 修复

- **人物栏恒为空**：`web/panel.py` 的 `memories()` 用 `p.user_id` 等属性读取 `store.list_people()` 返回的 `sqlite3.Row`，触发 `AttributeError` 被 `except` 吞掉，导致 `people` 恒为 `[]`；改为按键索引 `p["user_id"]` 等。live DB 中 `memory_people` 实际有 29 行（`stats.people=29`），修复后可见。
- **人物卡置信度/证据数恒为 0**：`memory/summarizer.py` 调用 `store.upsert_person()` 时未传 `confidence`/`evidence_count`；改为每次关系线索写入 `confidence=0.5`、`evidence_count=1`（更新累加）。

### 变更

- live DB 备份 `backups/companion_2026-12-28_pre_people_backfill.db`，并把 29 条历史人物行的 `confidence` 补为 0.5、`evidence_count` 按 `facts_json` 条数回填。
- 版本 `1.0.0-beta.20`；README 版本行/路线表；`tests/test_panel_bridge.py` 增加人物栏断言。

### 测试

- `pytest tests/test_panel_bridge.py` 28 passed；全套 `390 passed`；`python3 scripts/check_config_keys.py` 通过。

## 1.0.0-beta.19 — 沉默判定与活动注入修复（2026-12-28）

> 需求（m10924）：①记忆里出现「用户[号码]」是不是没获取到号码；②日程表成摆设、她不知道自己在干嘛；③心情程序如何处理（只回答不改）；④读空气有问题，仍向群聊 139571769 发消息。

### 修复

- **群聊括号内心戏**：AstrBot 对 @/唤醒消息会进主 LLM 调用；模型按角色卡「不关我就安静」输出了「（不回，这波是伊蕾娜的猪猪播报，没点我名）」「（不说话，继续潜水刷图）」这类整句括号文字并被真实发送。
  - 群聊提示块改为要求只输出 `[SILENT]`（不再写括号内心戏/解释），且即使群风格未启用也注入该提示；
  - `on_llm_response` 识别沉默/整句括号内心戏（`[SILENT]`/`【沉默】`/沉默词/整句括号 ≥4 字等）后清空响应（`result_chain`/`completion_text`/`reasoning_*`），不发送、不记录回合与事件，仅写 debug 日志；`（笑）` 这类短括号保留。
- **活动注入默认开启**：`inject_activity_mode` 默认由 `on_ask` 改为 `always`（每轮注入当前正在做的事与手头未完的事）；live 配置已改为 `always`。
- **记忆说话人标签**：`memory/summarizer.py` 会话行不再写 `umo`（含 QQ/群号），summary prompt 增加「用昵称（或「用户」「对方」）指代聊天对象，不要写 QQ 号、群号等长数字」；事件与跨窗上下文用 `sender_name` 渲染（「用户「昵称」」/「你(角色)」/「用户」），`memory/guards.py` 的 `cross_window_context` 补充 `sender_name`。
- **脱敏占位清理**：脱敏中间件把 QQ 号替换为 `[号码]` 后，历史记忆里留下了「用户[号码]」「群成员[号码]」等文本；live DB 已备份（`backups/pre_redaction_fix_*.db`）并批量替换为「用户」「群成员」「某群友」并重建 FTS 索引（memories 329、assertions 329、summaries 103、core_memory_blocks 1）。

### 变更

- `core/defaults.py` `inject_activity_mode` 默认 `always`；`_conf_schema.json` hint/default 同步；`inject/builder.py` 活动模式回退值改 `always`。
- 版本 `1.0.0-beta.19`；README 版本行/路线表/测试数（378→390）；CHANGELOG 同步。

### 测试

- 新增 `tests/test_v19_ext.py`（11 个测试）：沉默回复识别、`_clear_llm_response`、群聊沉默拦截不发送不记事件、普通回复照常记录、沉默提示块、记忆说话人标签与摘要提示、活动默认 `always`。
- `tests/test_life_ext.py` 活动相关断言更新为默认 always；全套 `390 passed`；`python3 scripts/check_config_keys.py` 通过。

## 1.0.0-beta.18 — 主动消息「等待触发」视图（2026-12-27）

> 需求（m10827）：主动消息添加一个等待触发的界面，可视化有多少个待发送消息。

### 新增

- **面板「等待触发」视图**：「主动消息」页签顶部新增卡片，显示**待发送消息总数**（= 在途消息 + 待触发由头）、在途 wake 消息、待触发由头、各目标冲动值与就绪状态、已登记目标（角色/用户/类型/暂停/最近一次尝试与原因码）。
  - **在途消息**：wake 模式已写入账本但仍等主模型回写的消息（`proactive_pending:{umo}`，TTL 600s），显示会话、类型、意图、已等待/剩余秒数、由头提示、手动/自动。
  - **待触发由头**：`proactive_anchors:{umo}` 中未消费、未过期的由头（`loop` 未完成话题 / `time` 时间约定），按 `due_at` 分为「到点（可触发）」与「等待（约 N 分钟后）」，显示到点/过期时间。
  - **冲动值**：`UrgeManager.summary` 的 value/threshold/ready/fires_today。
  - **目标**：`proactive_targets` 登记会话 + `last_proactive` 最近一次尝试（如 `GAP_TOO_SHORT` / `LOW_URGE`）与暂停状态。
  - 指定 `umo` 时只看该会话（即使该 umo 未登记目标，也能看到其 pending/anchors/urge）；`umo` 为空时按全部已登记目标汇总。
- **接口**：`GET /panel/proactive` 新增 `waiting` 字段（`count/pending_count/anchor_count/pending/anchors/urges/targets`）；`PanelService._proactive_waiting()` 纯数据快照，异常 fail-open 返回空结构 + `error`。接口数仍为 25（在既有 `/panel/proactive` 上扩展）。

### 变更

- 版本 `1.0.0-beta.18`；README 版本行/路线表/接口说明/测试数（376→378）；CHANGELOG 同步。

### 测试

- `tests/test_panel_bridge.py` 新增 `test_panel_proactive_waiting_view`（空库结构、在途消息与过期过滤、由头到点/等待/过期/已消费、冲动值、目标与最近尝试、按 umo 与全量汇总）与 `test_panel_view_html_has_proactive_waiting_view`（HTML 控件/JS/文案）。
- 全套 `378 passed`；`python3 scripts/check_config_keys.py` 通过。

## 1.0.0-beta.17 — Web 日程页签（2026-12-27）

> 需求（m10651）：Web 页面新增日程表，用于查看角色的日程。

### 新增

- **面板「日程」页签**：导航新增「日程」；可按角色查看今日日程——日期/星期、当前是否在睡觉、生活/日程开关状态、当前活动与下一个活动、生成时间，以及今日各时段列表（时间、活动、地点、状态、阶段徽标：进行中/下一个/已结束/待开始）；另显示「临时事件」与「手头未完的事」。无日程时给出提示（可 `/companion schedule refresh` 重新生成）。
- **接口**：`GET /panel/schedule`（参数 `role_id` 可选，默认当前角色），返回 `PanelService.schedule_view()` 结构（`items/current/next/ongoing/event/has_day/sleeping/generated_at/...`）；未就绪或异常时 fail-open 返回 `ok=false` + 错误信息。
- **概览**：新增「今日日程」卡片（显示睡觉中/当前活动），点击跳转到日程页签。

### 变更

- 面板接口 24→25；页面页签 8→9；`README` 同步（版本行、路线表、接口列表、测试数 374→376）；版本 `1.0.0-beta.17`。

### 测试

- `tests/test_panel_bridge.py` 新增 `test_panel_schedule_view`（空日程、生成后各段与阶段、当前/下一个、未就绪 fail-open）与 `test_panel_view_html_has_schedule_tab`（页签/控件/JS/接口引用）；路由数断言 24→25 并含 `/panel/schedule`。
- 全套 `376 passed`；`python3 scripts/check_config_keys.py` 通过。

## 1.0.0-beta.16 — 角色改 ID / 删除回退 / 概览关系可点改 / 指令组仅管理员（2026-12-27）

> 目标（m10353）：角色改名只改显示名、不能改 ID，需支持改角色 ID（改 ID 后默认角色指到新 ID）；设为默认后的角色删不掉，删除应自动回退到内置角色；Web 概览关系栏点击即可改数值；`/companion` 指令组默认仅管理员触发并写入 README；README 顶部声明代码由 DeepSeek V4.1 Flash 1214 编写。

### 新增

- **角色改 ID**：`PanelService.role_change_id(old_id, new_id, name="")` + `POST /panel/roles/change-id`（面板角色行「改 ID」按钮）；命令 `/companion role change-id <旧ID> <新ID>`。`Database.migrate_role_id(old, new)` 在单事务内迁移 `roles` 表与所有带 `role_id` 的表（关系/事件/记忆/会话/心理/特质/目标/心情/群状态等），并改写含角色段的 meta 键（`cycle_start:旧`、`nickname:旧:uid` 等，按 `:`/`.` 边界匹配）；`role_bindings` 中的显式绑定与 `*` 一并迁到新 ID；内置角色改 ID 时写 `db.meta["builtin_role_id"]`（`Config.builtin_role_id()/set_builtin_role_id()`），重启/重载后 `role_for("")` 与 `main.role_id()` 仍指向新 ID。改回内置 ID 仅内置角色自身可行；普通角色不可改成 `default`/内置 ID，也不可改成已存在 ID。
- **删除角色自动回退**：`role_delete(role_id, force=False)` 先自动解除所有指向该角色的绑定（含 `*`），再删除角色；未绑定用户回退到内置角色（`role_bindings["*"]` 不存在时即内置角色，若非内置则回退到内置角色）。有数据时默认拒绝并返回 `has_data`，面板二次确认后传 `force=1`，命令用 `role delete <ID> --force`（`Database.purge_role()` 清理该角色全部数据，含 FTS）。内置角色永远不可删除。
- **概览关系栏点击改数值**：`GET /panel/overview` 关系项新增 `libido`（情欲）列；面板关系行每格为可点击的 `.rel-val`，点击弹出输入框 → `POST /panel/relation/update {role_id, user_id, field, value}` → `PanelService.relation_update()` 校验字段（10 个数值字段）/数值并 clamp 到合法范围、同步更新关系阶段、落库并刷新概览。
- **`/companion` 默认仅管理员**：`@filter.command_group("companion", alias={"伴侣"})` 及全部 19 个叶子均加 `@filter.permission_type(filter.PermissionType.ADMIN)`。README 命令表上方注明「指令组及全部子命令默认仅管理员可用」；测试环境桩的 `_CmdGroupStub` 透传被装饰函数。

### 变更

- **README**：最顶部新增声明「本项目的开发代码均由 **DeepSeek V4.1 Flash 1214** 编写」；命令表 `role` 行补 `change-id` 与 `delete [--force]`；权限说明改为指令组仅管理员；面板接口 22→24（新增 `/panel/roles/change-id`、`/panel/relation/update`）；测试数 364→374；已知限制补角色改 ID/删除回退说明。
- **版本**：`1.0.0-beta.16`。

### 测试

- 新增 `tests/test_v14_ext.py`（10 个测试）：角色改 ID 迁移数据/绑定/meta、改内置角色 ID 后回退与持久化、改 ID 校验、关系改数值与 clamp/非法值、内置角色改名后改关系、指令组与叶子管理员过滤（真实 AstrBot 下检查 `PermissionTypeFilter`）、`role change-id` 命令、help 含 `change-id`/`--force`、README 声明。
- 更新 `tests/test_panel_bridge.py`：路由 22→24、删除角色自动解绑与回退、`force=True` 清理数据。
- 全套 `374 passed`；`python3 scripts/check_config_keys.py` 通过（544 声明键、未接线 34 项均在白名单）。

## 1.0.0-beta.15 — 修复角色改名在面板沙箱内无反应（2026-12-27）

> 问题（m10310）：面板「角色」页签点击「改名」没有任何反应。

### 修复

- **根因**：AstrBot 插件视图 iframe 的 `sandbox="allow-scripts allow-forms allow-downloads"` **没有 `allow-modals`**，`window.prompt()` 被静默拦截（直接返回 `null`），所以 `renameRole()` 在 `if (next == null) return;` 处直接退出，看起来就是「点了没反应」。
- **修复**：面板新增页内弹窗（HTML `#modal` + CSS `.modal-mask/.modal-box` + JS `askText(title, default, opts)` / `askConfirm(title, message, okText)`，支持 Enter 确认 / Esc 取消 / 点击遮罩取消，不依赖任何原生对话框）。`renameRole` 改用 `askText`；`deleteRole` 改用 `askConfirm` 二次确认。页面内已无 `window.prompt(` / `window.confirm(` 调用。
- **测试**：`tests/test_v13_ext.py::test_panel_view_html_has_jump_and_role_controls` 增加 `#modal`、`askText`/`askConfirm` 存在且无 `window.prompt(`/`window.confirm(` 的断言；全套 `364 passed`。

## 1.0.0-beta.14 — 按角色人设 + 配置分域 + 备份下载/导入 .db + 指令组（2026-12-27）

> 目标（m09426）：人设文案按角色切换；角色面板增加「设为默认」、`default` 可改名；配置分「通用配置项 / 角色配置项」；备份可下载、导入支持 `.db`、按钮改「立即导入」；概览卡片跳转对应页签，主动/群聊/记忆类卡片跳转并高亮配置行；`/companion` 指令改为 AstrBot 指令组（管理行为可见）。

### 新增

- **按角色人设**：`roleplay/persona.py` 新增 `ROLE_SCOPED_KEYS`（`bot_name`、`persona_*` 12 项、`reply_rules`）与 `get_field(key, role_id)` / `set_field(key, value, role_id)` / `role_has_override()`。非 `default` 角色的覆盖写入 `roles.persona_json`（`Database.set_role_persona()`），空值清除覆盖；未覆盖字段回退全局配置；`default` 角色即全局配置。`system_prompt(role_id)`、`name(role_id)` 及所有调用点（`inject/builder`、`schedule`、`psyche`、`outfit`、`proactive/engine`、`main`、`commands`、`web/panel`）已传入当前角色。
- **角色设为默认 / default 改名**：`PanelService.role_rename(role_id, name)`（`default` 可改名）、`role_set_default(role_id)`（写/删 `role_bindings["*"]`）、`role_create(..., make_default=True)`；新路由 `/panel/roles/rename`、`/panel/roles/default`（面板 API 18→22 条）。命令 `/companion role rename <ID> <名称>`、`/companion role default <ID>`、`role create --default`。
- **`/companion` 指令组**：`main.py` 改为 `@filter.command_group("companion", alias={"伴侣"})` + 19 个独立叶子（`companion status/why/state/schedule/persona/import_lili/self_check/export/import/backup/bridge/config/memory/proactive/group/role/history/debug/help`），每个叶子带 docstring 作为管理行为描述；每个叶子用 `GreedyStr` 捕获其余参数后转交 `commands.handle`。AstrBot WebUI 指令管理可按组显示。
- **事件面板页签**：`PanelService.events(role_id, limit, kind)` + `GET /panel/events`；页面新增「事件」页签（最近事件列表，含用户/机器人标记与总结标记）。
- **备份下载与 `.db` 导入**：`PanelService.backup_download(name)`（`GET /panel/backup/download`，base64 返回 `backups/*.db`，仅允许该目录下 `.db`）；`PanelService.import_db(data_b64, dry_run, name)` 支持上传 `.db` 备份（校验 SQLite 头 → 落盘 `backups/` → `verify_backup` → 可选 `restore_backup`），`_import` 路由支持 `db_b64`/`file_b64`/`data_b64`。前端「导入 JSON…」改「立即导入」，文件选择接受 `.json,.db`，备份列表每行有「下载」。
- **配置分域**：`PanelService.config_view(..., scope="general"|"role", role_id)` 与 `config_update(values, scope=..., role_id=...)`；通用视图隐藏角色作用域键，角色视图只显示 `ROLE_SCOPED_KEYS` 并显示当前覆盖值/是否显式；写入角色视图走 `persona.set_field(role_id)`，清空即清除覆盖。
- **概览跳转与高亮**：概览卡片 `data-go="roles|memories|events"`；主动消息/群聊主动/跨群记忆/群私互通/显式披露/桥接卡片 `data-go="config" data-cfg-key="..."` → 切到配置页、定位到「通用配置项」并 `highlightCfgRow(key)` 滚动高亮。

### 变更

- **README / CHANGELOG / 文档**：版本行、路线表、常用项默认数值（好感 35 / 情欲 10 / 情绪敏感度 60）、命令表（指令组说明、`persona ... [角色ID]`、`role rename|default`）、面板 22 接口与按钮说明、测试数 364、已知限制（人设可按角色覆盖）；`docs/CONFIG_UNWIRED.md` 版本号更新。
- **`role_bindings` 说明**：`*` 为未绑定用户的兜底角色（即面板「默认角色」）。
- **版本**：`1.0.0-beta.14`。

### 测试

- 新增 `tests/test_v13_ext.py`（10 个测试）：按角色人设覆盖/回退/清除/非作用域键拒绝、default 改名与设为默认、显式绑定优先、配置分域读写、备份下载 base64/SQLite 头、无效文件拒绝、预演与正式 `.db` 导入、事件列表、指令组叶子与 docstring、面板 HTML 跳转/角色控件/导入下载断言。
- 全套 `364 passed`；`python3 scripts/check_config_keys.py` 通过（544 声明键、未接线 34 项均在白名单）。

## 1.0.0-beta.13 — 角色管理 + 概览统计修复 + 隐私清理（2026-12-27）

> 目标（m09265）：清理仓库与 schema 示例中的个人信息；解释并补齐 `role_bindings`（多角色绑定）的创建/绑定入口；修复面板概览「记忆条数 / 事件 / 总结」恒为 `-`。

### 新增

- **角色管理**（面板「角色」页签 + API）：`PanelService.roles()` / `role_create()` / `role_bind()` / `role_unbind()` / `role_delete()`；新路由 `/panel/roles`（GET）、`/panel/roles/create|bind|unbind|delete`（POST），面板 API 13→18 条。页签内可查看每个角色绑定的 QQ 与数据量（关系/事件/记忆），创建角色、绑定/解绑 QQ、删除空角色（绑定中或有数据的角色拒绝删除）。
- **角色命令**（与面板等价，管理员）：`/companion role [list|create <角色ID> [显示名]|bind <QQ> <角色ID>|unbind <QQ>|delete <角色ID>]`。
- **数据库辅助**：`Database.delete_role(role_id)`、`Database.role_counts(role_id)`（按角色统计关系/事件/记忆数）。
- **版本**：`1.0.0-beta.13`。

### 变更

- **隐私清理**：`role_bindings` 示例 QQ、`weather_location` 示例城市、测试中的城市/角色名注释改为通用示例（`10001=角色A`、`杭州` 等）；重新生成 `docs/DEFAULTS_REVIEW.md` 与 `docs/defaults_review.json`；`docs/defaults_review.json` 与仓库内已无个人 QQ/城市/角色名残留。
- **文档**：README 版本行/路线表/命令表/面板接口数/测试数更新；已知限制补充「多角色只隔离数据，人设文案全局一份」。

### 修复

- **面板概览统计**：`views/panel/index.html` 的 `loadOverview()` 读取 `mem.store`，而后端 `memory.stats()` 将 `memories_active/events/summaries` 平铺在顶层（无 `store` 子对象），导致记忆条数与事件/总结恒显示 `-`；改为 `const store = mem.store || mem;`。
- **测试**：新增角色 CRUD/绑定/删除保护、命令 `role` 流程、面板 HTML 角色页签与 store 回退断言。

### 测试

- 全套 `354 passed`（新增 `tests/test_panel_bridge.py::test_panel_roles_create_bind_and_delete`、`test_panel_role_delete_protects_data`、`test_panel_view_html_has_roles_tab_and_overview_stats_fallback`；`tests/test_integration.py::test_commands_basic` 增加 `role` 命令流程）。

## 1.0.0-beta.12 — 默认值调优 + 高德天气 + 自定义日程 + 管理权限回退（2026-12-27）

> 目标（m08852）：按配置项审查结论调整默认值、补齐高德天气与自定义日程、修 `/companion` 参数解析与管理员权限回退、清理 live 数据中非指定 QQ 的记录；`lewd_strong_keywords` / `lewd_weak_keywords` 保持当前 live 值不动（用户 m08995 指定）。

### 新增

- **高德天气**：`roleplay/weather.py` 新增 `weather_provider`（`auto/amap/owm/wttr`，默认 `auto`：有 Key 用高德、否则 wttr.in）；高德通道先用 `restapi.amap.com/v3/geocode/geo` 把城市名转 adcode（缓存 meta `weather_adcode:{city}`），再查 `restapi.amap.com/v3/weather/weatherInfo?extensions=base`；`auto`/`amap` 无 Key 时回退 wttr.in。
- **自定义日程**：新增 `schedule_custom_slots`（如 `["08:00-12:00 上课 | 教学楼", "12:00-13:00 吃饭"]`）；`schedule._generate` 优先用自定义日程，空/全非法时回退 LLM 日程或内置模板；空档自动补齐、时间连续覆盖 00:00-24:00。
- **无记忆诚实提示**：`main.py` 记忆注入为空且 `inject_empty_recall_notice` 或 `no_recall_hint_enabled` 开启时，追加 memory 块「（这轮没想起什么相关的记忆；如果对方提起以前的事而你没印象，就老实说记不清了，别硬编。）」。
- **与审查确认的配置文案**：`admin_ids`、`role_bindings`、`weather_location`、`weather_api_key`、`cycle_description_style`、`friend_list` 的 hint/description 改为准确说明（含「AstrBot 人设卡默认即可、本插件角色设定自带」提示写入 `docs/DEFAULTS_REVIEW.md` 顶部）。

### 变更

- **默认值调整**（`core/defaults.py` + `_conf_schema.json` 同步，544 项）：`initial_affection` 65→35（新用户从「熟悉」起步，不再默认「暧昧」）；`initial_libido` 34→10（低于亲密候选阈值 35）；`outfit_enabled` true→false（不默认注入穿搭模板）；`experience_max_lines` 4000→5；`reply_rules` / `persona_emotion_rules` / `persona_time_rules` / `persona_interaction_styles` / `persona_memory_rules` 的默认值改为当前 live 配置文本；`lewd_strong_keywords` / `lewd_weak_keywords` 默认保持当前 live 配置不动。
- **删除无效键**：移除 `last_interaction_mode`（代码从未读取，schema hint 与 ENUMS 也不一致），保留实际生效的 `last_interaction_threshold_minutes`。
- **周期随机起点**：`roleplay/body.py` 首次写 `cycle_start:{role}` 时随机取 0..cycle_length-1 的偏移，避免所有角色一上来都是「经期第 1 天」（`CYCLE_PHASES` 仍为 经期5/卵泡期8/排卵期3/黄体期12，默认周期 28 天）。
- **管理员权限回退**：`commands._is_admin` 在 `admin_ids` 为空时改为回退 `event.is_admin()`（AstrBot 全局管理员），不再默认放行私聊与非管理群。
- **修复 `/companion` 参数解析**：`main.companion_command` 的 `args: GreedyStr` 去掉默认值 `""`（AstrBot 只有在参数无默认值时才按 GreedyStr 收集剩余文本，原写法会把 `state set affinity 40` 截成 `state`）。
- **配置键一致性检查增强**：`scripts/check_config_keys.py` 不再把 `core/config.py` 的校验表（ENUMS/RANGES）当作「已接线」证据；`role_bindings` 作为配置层自消费键特殊放行；白名单更新为 34 项（`docs/unwired_keys.json`），新增 `docs/CONFIG_UNWIRED.md` 记录 6 个预留键。
- **文档**：README 增加「配置建议先看 docs/DEFAULTS_REVIEW.md」提示、版本/计数/天气说明更新；`docs/DEFAULTS_REVIEW.md` 与 `docs/defaults_review.json` 重新生成（544 键）；`scripts/gen_defaults_review.py` 的计数/文案同步。

### 测试

- 全套 `351 passed`（含新增 `tests/test_v12_ext.py`：高德 provider 解析 / source_url / parse / adcode+缓存 / 自定义日程解析与回退 / 新默认值；`tests/test_integration.py` 新增：`admin_ids` 留空的 admin 回退、无记忆诚实提示、`companion_command` GreedyStr 签名）。
- 同步更新受默认值变更影响的旧测试（好感 35/情欲 10、周期随机起点、outfit 显式开启、system_prompt 非空默认）。

## 1.0.0-beta.11 — 合并补全（角色/记忆/主动/生活）+ 配置诚实化（2026-12-26）

> 目标（m06749）：把 lili_state / humanoid_life / memory_companion / proactive_social 参考插件的主要能力合并进本插件，「一个插件涵盖另外几个插件的主要功能」。本版本按四个域的 P0/P1 清单补齐实现、接入主流程并补充测试。

### 新增（合并能力）

**角色扮演域（lili_state 合并）**（`roleplay/`）
- `persona.py`：新增 `interaction_rules()`（人际列表规则：朋友/邻居同学/敌人/死对头/不受制约，含 `friend_list`、`neighbor_classmate_list`、`enemy_list`、`nemesis_list`、`unrestricted_list` 读取，`stage_guidance_enabled` 开启时按关系阶段追加引导、`auto_identify_user` 自动识别用户）；`thinking_enabled()/thinking_guide()`（`thinking_mode` 思考过程引导）；`lewd_numbers_enabled()` 与 `erotic_content_allowed(user_id)`（`enable_lewdness` / `allow_erotic_content` 语义分离）；`detect_nickname(text)` 识别「叫我 X / 以后叫我 X」并写入 `nickname:<role_id>:<user_id>`。
- `state.py`：`apply_rules`/`describe` 按 `enable_lewdness` 与 `allow_erotic_content(or unrestricted)` 分层门控（`lewd_band` 仅 `enable_lewdness`；色情氛围还需 `allow_erotic_content` 或不受制约名单）；`cooling_band` 描述冷静期；`stutter_probability` 结巴效果。
- `mood.py`：新增 `tone` / `mood_tag_enabled` / `mood_log_enabled` / `mood_llm_batch_max`（LLM 情绪批量上限）；`affinity_delta` 上限 `mood_affection_delta_cap`、群聊减半（沿用）。
- `master.py`：`master_since` 首次认主写入 meta；`anniversary_days()` 读取认主纪念日；`master_defend_note` 护短追加提示。
- `schedule.py`：`use_llm_schedule` 控制是否用 LLM 生成日程（默认 true，无 provider 回退模板）；`life_enabled`/`schedule_enabled` 门控。
- `outfit.py`（新文件）+ `outfit_enabled`/`outfit_preset`/`outfit_scene_variation`：按场景/时段选择穿着描述并注入。
- `group_style.py`：`group_style_enabled` 总开关（原 `jargon_enabled` 兼容）；黑话/表达学习继续。
- `input_state.py` / `body.py` / `psyche.py` / `weather.py`：接入 `input_state_interval_seconds`、`social_energy_enabled`、`mind_runtime_enabled`、`weather_enabled` 等既有键；`weather_api_key` 未配置时跳过。

**记忆域（memory_companion 合并）**（`memory/`）
- `service.py`/`web/panel.py`：新增 `restore(role_id, memory_id)`、`archived(role_id, limit)`、`audit(limit)`（记忆审计日志）；对应命令 `/companion memory restore|archived|audit` 与面板接口 `POST /panel/memory/restore`、`GET /panel/memory/audit`。
- `retrieval.py`：归档记忆得分系数 `retrieval_archived_score_factor`；重排熔断 `retrieval_rerank_circuit_threshold` / `retrieval_rerank_circuit_cooldown_seconds`；`retrieval_embedding_top_k`、`retrieval_temporal_llm_fallback_enabled` 等检索键接入。
- `summarizer.py`：`summary_auto_drain_limit_sessions` 限制 `after_turn` 自动补总结的会话数；`persona_weight_decay_half_life_days` 人物卡权重半衰期。
- `tools.py`：新增工具 `memory_query`（`tool_query_enabled`）、`memory_correct`（`tool_correct_enabled`）、`memory_core_memory`（`tool_core_memory_enabled`）、`memory_person_weight`（`tool_person_weight_enabled`）；`memory_tools_enabled` 总开关。
- 会话/受众与审计/归档恢复细节见 `docs/M2_MEMORY.md`。

**主动消息域（proactive_social 合并）**（`proactive/`）
- `engine.py` 新增 `observe_message` / `note_bot_message` / `budget_summary` / `preview` / `trigger`；`try_once(dry_run=)` 全链路干跑（不发送、不记账、不动状态，`generate_mode=simulated` 自动 dry_run）。
- 新接 6 键：`cooling_no_proactive_days`（冷却期无回复放大，`guards.check_cooling`）、`closing_guard_enabled` / `closing_guard_prompt_enabled`（收尾守卫与提示，`engine._closing_window_note`）、`llm_gate`（发前 LLM 闸门 `_llm_gate`）、`strict_proactive_provider`（严格 provider 解析）、`max_output_tokens_enabled`（发送时 max_tokens 上限）、`simulated_message_enabled`（`_mode()` 强制模拟）。
- 群聊读空气事件驱动：`observe_message` 调 `group.observe` + `group.air_decision`，返回 `air/should_join`；`note_bot_message` 记账 `last_bot_at` 与被无视；`delivery.py` 平台熔断 `note_send_result` 接入 `_send_part`/`record_sent`。
- 新键：`group_min_urge`、`max_burst_parts`、`platform_breaker_threshold`、`platform_breaker_cooldown_seconds`、`pre_send_quiet_recheck`、`send_retry_attempts`、`send_retry_interval_seconds`；`history_ingest`、`intent_layer`、`planning_enabled`、`respect_user_rhythm` 等 P2 最小实现已接入。
- 主流程接线：`main.py` `observe_message` 改用 `proactive.observe_message(...)`（统一无回复清零/群读空气/被无视/事件状态）；`after_message_sent` 在 `_hc_proactive` 之前调 `proactive.note_bot_message(...)`；`/companion proactive preview` 与面板 `preview` 改 dry_run；`/companion proactive budget` 与面板 `budget` 改 `budget_summary(umo)`。

**生活域（humanoid_life 合并）**
- `roleplay/schedule.py` 接入 `use_llm_schedule`；`life_enabled`/`schedule_enabled` 生效；`inject/builder.py` 接入 `inject_activity_mode`（on_ask/always/off）、`inject_include_raw_events`、`inject_temporal_aggregate_max_chars`、`experience_max_lines`、`prompt_blocks_enabled`、`tool_notes_enabled` 等；`roleplay/schedule.py` 新增 `self_state_line`（今天做过的事，受 `experience_max_lines` 限制）。
- 新增键：`inject_activity_mode`、`lili_history_max_events`、`llm_model`（后台任务模型覆盖的模型名）、`use_llm_schedule`。

**工具/宿主接入**
- `main.py` 新增 4 个 LLM 工具（`memory_query`/`memory_correct`/`memory_core_memory`/`memory_person_weight`，受 `tool_*_enabled` 控制）；`tool_remember_enabled`/`tool_people_enabled`/`tool_reconstruction_enabled` 既有工具保留。
- `core/provider.py`：修正 `tool_search_enabled` → `tool_recall_enabled`、`tool_note_enabled` → `tool_notes_enabled` 的键名误读；`llm_model` 覆盖模型名；`llm_fallback_provider_name` 兼容。

### 配置诚实化（未生效键）

- 新增 25 个配置键（518 → **543** 项），`core/defaults.py`、`_conf_schema.json` 同步；`SCHEMA_DEFAULTS_FILLED` 保持 `True`。
- 28 个此前「已声明但运行时代码从未读取」的键在 `_conf_schema.json` 的 `description` 中标注「（预留：…）」/「（未生效：…）」，并在新建的 [docs/CONFIG_UNWIRED.md](docs/CONFIG_UNWIRED.md) 列表中逐项说明；`docs/unwired_keys.json` 记录当前未接线键（供 `scripts/check_config_keys.py` 校验）。
- 新增 `scripts/check_config_keys.py`：校验「schema 声明键 ↔ `core/defaults.TYPES` ↔ 运行时字符串出现」三方一致；当前 543/543 声明一致、未声明读取 0、未接线均已在白名单；`tests/test_config_keys.py` 覆盖。
- 部分原本未接线的键已真正接线：`auto_nickname`（注入昵称）、`injection_logs_enabled`（注入记录开关）、`experience_max_lines`（已做经历条数）、`why_enabled`/`self_check_enabled`（命令开关）、`group_style_enabled` 等。

### 面板与命令

- 面板路由 11 → **13** 条：新增 `POST /panel/memory/restore`、`GET /panel/memory/audit`；`/panel/proactive` 的 budget 改为 `budget_summary` 口径；preview 改干跑。
- 记忆面板 `memories` 返回 `archived` 与 `audit` 列表。
- 命令：`/companion memory restore <id>`、`/companion memory archived [N]`、`/companion memory audit [N]`；`/companion proactive` 帮助与行为同步新接口。
- `HELP_TEXT` 更新已同步新增子命令。

### 测试

- 新增 `tests/test_lili_ext.py`（角色域 lili 合并）、`tests/test_life_ext.py`（生活域合并）、`tests/test_memory_ext.py`（记忆域合并）、`tests/test_config_keys.py`（配置键一致性）。
- 扩充 `tests/test_proactive.py`（41 个测试：dry_run/simulated、LLM 闸门、strict/max_tokens、收尾提示、补救重试、冷却/无回复放大/自适应、熔断只计发送失败、anchor/事件状态、群 flow/closeout、平台熔断/重试、quiet recheck、verify 等）、`tests/test_roleplay.py`、`tests/test_core.py`、`tests/test_panel_bridge.py`、`tests/test_integration.py`。
- 全套 **339 passed**（`TZ=Asia/Shanghai python -m pytest tests/ -o addopts="" -q`）。

### 其他

- `metadata.yaml`、`main.py` 日志、`web/panel.py`、`web/external.py` 版本号统一为 `1.0.0-beta.11`。
- 遗留未生效键见 [docs/CONFIG_UNWIRED.md](docs/CONFIG_UNWIRED.md)（均为预留能力，不影响现有功能）。

## 1.0.0-beta.10 — 面板备份/导入按钮 + lili_state 迁移完成（2026-12-25）

> **说明：本版本仅完成功能实现，尚未完成完整测试验证。** 以下功能已通过现有自动化测试与本地冒烟验证，但面向真实用户数据的完整回归测试尚未完成，请谨慎用于生产环境。

### 新增

- **「迁移与备份」页签新增两个按钮**（`views/panel/index.html`）：
  - **立即备份**：调用 `POST /astrbot_plugin_humanoid_companion/panel/backup`，生成 `data_dir/backups/companion_<日期>.db`，结果条显示备份路径与字节数，并刷新备份列表。
  - **导入 JSON…**：选择本地导出文件（`.json`）后调用 `POST /astrbot_plugin_humanoid_companion/panel/import`，请求体 `{bundle, dry_run}`；勾选「仅预演（不写入）」时只校验不落库；导入完成显示「配置 / 核心记忆 / 未完成话题 / 记忆 / 跳过」统计与导入前备份路径。
- **`PanelService` 新增两个 API 与两个方法**（`web/panel.py`）：
  - `POST /panel/backup` → `backup_now()`：优先走 `Maintenance.backup(force=True)`，失败回退 `Database.backup()`。
  - `POST /panel/import` → `import_data(bundle, dry_run=)` / `import_named(name, dry_run=)`：复用 `web.transfer.import_bundle`，支持 `bundle` 字典或服务端 `exports/` 下的文件名；缺少内容返回 `{"ok": false, "errors": ["缺少导入内容（bundle 或 name）。"]}`。
  - 面板路由 9 条 → 11 条。

### 变更

- **lili_state 数据迁移已完成**：将 `astrbot_plugin_lili_state` 的配置（22 个键，如 `bot_name`、`persona_core`、`reply_rules`、关键词列表等）与 82 个会话状态文件（179 条关系、479 条 `conversation_log` 事件）迁移到本插件；迁移前自动备份数据库至 `backups/pre_lili_migration_<ts>.db`，结果写入 `meta.lili_migration` 与审计日志（迁移幂等，重复执行不会覆盖已迁移项）。
- **README 移除「从 lili_state 迁移」章节**：数据迁移已完成，该一次性迁移说明不再保留；`/companion import-lili` 命令仍保留（幂等）。
- README 版本行、路线表、面板 API 数量（9 → 11）、测试数量（224 → 233）、已知限制同步更新。

### 测试

- `tests/test_panel_bridge.py`：`test_panel_register_routes` 断言 11 条路由（含 `/panel/backup`、`/panel/import`）；新增 `test_panel_backup_and_import_buttons`（立即备份文件存在、预演/正式导入、按文件名导入、非法输入拒绝）与 `test_panel_view_html_has_backup_and_import_buttons`（HTML 含两个按钮与 `dry_run`）。
- 全套 233 passed（`tests/test_panel_bridge.py` 21 passed）。

## 1.0.0-beta.9 — Web 界面美化 + 模型下拉「未选择」+ Embedding/Rerank 说明（2026-12-25）

### 改进

- **Web 面板整体美化**（`views/panel/index.html`）：渐变顶栏 + 毛玻璃页签、统计卡片（开关状态带颜色/圆点）、斑马悬浮表格 + 表头吸顶、配置项卡片化（悬停高亮、修改行高亮「已修改」、顶部工具条吸顶、已修改计数与「撤销修改」）、加载动画、空态/错误提示条、徽标（受众/敏感度/投递状态/自检结果）、Toast 成功/失败配色、窄屏响应式；搜索框回车即查、分组下拉切换即查。
- **模型下拉默认项改为「未选择」**：首项文本由「（自动 / 跟随当前：xxx）」改为 `未选择`，下方说明「未选择 = 跟随 AstrBot 当前对话模型（<当前对话模型>）」；Embedding/Rerank 键同理显示「未选择 = 用 AstrBot 已接入的第一个 … 模型」。
- **未接入的模型类型也保留下拉框**：AstrBot 没接入 Embedding / Rerank 时不再回退成文本输入，而是下拉框只有「未选择」（若当前配置已有值则保留为「当前值，未在已接入列表」选项），并提示「AstrBot 当前未接入 …，接入后此处会自动出现」。仅在完全取不到 AstrBot 上下文（`providers.available=false`，如脱离宿主打开）时才回退为输入框。
- **Embedding / Rerank 模型说明**：`_conf_schema.json` 更新 `embedding_provider_id`、`memory_embedding_provider_id`、`rerank_provider_id`、`memory_rerank_provider_id`、`llm_provider_id`、`llm_fallback_provider_id`、`life/memory/proactive_llm_provider_id`、`retrieval_mode`、`retrieval_embedding_enabled`、`retrieval_rerank_enabled` 的中文说明与提示（面板配置页直接显示）；README 新增「模型选择说明（对话模型 / Embedding / Rerank）」表。
- **让基础模型键真正生效**：`Provider.chat` 现在按「子系统覆盖 → `llm_provider_id`（后台任务模型）→ AstrBot 当前对话模型」解析，并在主模型失败/不可用时用 `llm_fallback_provider_id` 再试一轮；`Retriever` 的 embedding/rerank 选择也改为「`memory_*` 覆盖项 → `embedding_provider_id` / `rerank_provider_id` → AstrBot 已接入的第一个模型」。

### 测试

- 更新 `test_panel_view_html_renders_description_and_provider_select`（默认项 `未选择`、始终下拉）；新增 `test_provider_base_and_fallback_model_ids_wired`、`test_retrieval_embedding_and_rerank_base_keys`。
- 全套 231 passed。

## 1.0.0-beta.8 — 配置页中文说明 + 模型下拉（2026-12-25）

### 新增

- **配置页键名后显示中文说明**：`/panel/config` 的每个 item 新增 `description` / `hint`（取自 `_conf_schema.json`，按文件 mtime 缓存），前端在等宽键名后渲染中文说明，并把 `hint` 与分组/类型/范围/是否显式设置一并放在说明行；搜索框现在同时匹配键名、分组名、中文说明与 hint（可以直接搜「记忆模块总开关」）。
- **模型/供应商改为下拉选择**：`/panel/config` 返回 `providers`（`{available, chat[], embedding[], rerank[], current_chat}`，由 AstrBot `context.get_all_providers() / get_all_embedding_providers() / get_all_rerank_providers() / get_using_provider()` 实时读取，条目含 `id/model/type/label`）。`llm_provider_id`、`llm_fallback_provider_id`、`life_llm_provider_id`、`memory_llm_provider_id`、`proactive_llm_provider_id`、`embedding_provider_id`、`memory_embedding_provider_id`、`rerank_provider_id`、`memory_rerank_provider_id` 这 9 个键在配置页渲染为 `<select>`：首项「（自动 / 跟随当前：<当前对话模型>）」值为空，其余为 AstrBot 已接入的模型（显示 `id（model）`）；当前值不在列表里时保留为「（当前值）」选项；某类模型未接入（如未配置 embedding）时自动回退为文本输入，仍可手动填写。

### 测试

- 新增 `tests/test_panel_bridge.py::test_panel_config_shows_chinese_description_and_provider_dropdown`（中文说明/中文搜索/provider_kind/三类 provider 列表/current_chat/无 context 降级）与 `test_panel_view_html_renders_description_and_provider_select`。
- 全套 228 passed。

## 1.0.0-beta.7 — 面板 HTML 注入修复（2026-12-25）

### 修复

- **面板整页 JS 被当成文本渲染（页面全是乱码/无法配置）**：`1.0.0-beta.6` 的脚本注释里写了「追加在 `</body>` 前」，而 AstrBot 宿主是用 `str.replace("</body>", bridge_tag + "</body>", 1)` 注入 bridge SDK 的——第一个 `</body>` 落在注释里，注入的 `<script src=".../bridge-sdk.js"></script>` 被插进了 `<script type="module">` 内部，其 `</script>` 提前关闭了脚本，之后的 JS 全部按 HTML 文本解析。现已把注释里的标签字面量去掉，并在注释中写明约束。
- **回归测试**：新增 `tests/test_panel_bridge.py::test_panel_view_html_has_single_body_and_script_close_tags`，断言面板 HTML 全文件只有一个 `</body>`、一个 `</script>`、一个 `<script`，且脚本正文内不含 `</body`、`</script`、`<!--`。

### 说明

- `1.0.0-beta.6` 的远程 tag 保留原样（已被本版本取代）；请使用 `1.0.0-beta.7`。
- 全套 226 passed。

## 1.0.0-beta.6 — Web 面板桥接修复（2026-12-25）

### 修复

- **面板视图在浏览器里报「未检测到 AstrBotPluginPage 桥接」**：AstrBot 宿主把 bridge SDK 的 `<script src="/api/plugin/page/bridge-sdk.js?asset_token=...">` 追加在 `</body>` 前（位于页面自身脚本之后），原来的内联 `<script>` 同步执行时 `window.AstrBotPluginView/AstrBotPluginPage` 仍是 `undefined`，必然落到「请从 AstrBot 面板的插件页面打开」提示。现改为 `<script type="module">`（延迟到解析结束后执行）+ `waitForBridge()` 轮询等待 SDK（最多 8s）+ `await bridge.ready()`（4s 超时兜底），无论局域网还是本机打开面板都能拿到桥接。
- **bridge endpoint 归一化**：所有 `bridge.apiGet/apiPost` 调用统一经 `ep()` 去掉前导 `/`，endpoint 不带插件名（宿主拼成 `/api/v1/plugins/extensions/<plugin>/<endpoint>`）。
- **版本号修正**：`web/panel.py` / `web/external.py` 的 `_VERSION` 之前停留在 `1.0.0-beta.4`，现统一为 `1.0.0-beta.6`。

### 测试

- 新增 `tests/test_panel_bridge.py::test_panel_view_html_waits_for_bridge_and_normalizes_endpoints`，锁定视图 HTML 的 `type="module"`、桥接等待与 endpoint 归一化。
- 全套 225 passed。

## 1.0.0-beta.5 — 正式默认值（2026-12-25）

### 变更

- **统一设置 518 项正式默认值**：按 `docs/DEFAULTS_REVIEW.md` 的推荐值（= 各阶段内置默认）写入 `_conf_schema.json` 的 `default` 与 `core/defaults.py` 的 `_USER_DEFAULTS`，并把 `SCHEMA_DEFAULTS_FILLED` 置为 `True`（`Config.get` 直接信任 schema 默认值，缺失时才回退 `INTERNAL_DEFAULTS`）。
- **默认值确认清单**：新增 `docs/DEFAULTS_REVIEW.md`（730 行：最小必填清单、推荐配置速览与理由、需亲自填写的 49 项、A–G 全量 518 行表格）与 `docs/defaults_review.json`（518 键模板）。
- **工具脚本**：`scripts/gen_defaults_review.py`（从 `core/defaults.py` + `_conf_schema.json` 重新生成清单）、`scripts/apply_defaults.py`（读取 JSON 或 Markdown「你的填写」列，统一写回 schema + `defaults.py`，支持 `--dry-run`；未填写项沿用推荐值）。
- **文档**：README「配置默认值策略」改写为已设置状态；`docs/DESIGN.md` 顶部默认值说明更新；`core/config.py`、`core/defaults.py` 注释同步。
- **行为影响**：`bot_name`、`admin_ids`、`seed_users`、`city` 等仍为空（需用户填写）；其余开关按推荐值生效（如 `proactive_enabled=true`、`group_proactive_enabled=false`、`generate_mode=wake`、`external_api_enabled=false`）。
- 测试保持 **224 passed**（默认值填充后全套回归通过）。

## 1.0.0-beta.4 — M4：Web 面板、桥接 API 与导出导入（2026-12-25）

### 新增

- **Web 面板**（`views/panel/index.html` + `web/panel.py`）：`metadata.yaml` 新增 `views:` 声明（`name: panel`、`target: plugin_page`）；`PanelService` 通过 `context.register_web_api` 注册 9 条路由（概览 / 记忆 / 记忆检索 / 主动消息 / 主动消息操作 / 配置 / 配置更新 / 迁移与备份 / 自检）；单文件原生 JS 页面，六个标签页；配置页按分组展示、敏感键打码、保存时类型转换；`panel_enabled=false` 时仍注册 API 但页面只显示关闭提示。
- **插件间桥接 API**（`web/bridge.py`，`bridge_enabled=true` 默认开）：`plugin.bridge` 提供 `get_state / get_relation / get_schedule / get_memories / add_memory / proactive_pause / proactive_resume / on_event / dispatch / list_methods`；全部返回纯 JSON dict、不抛异常；`get_plugin(context)` / `get_bridge(context)` 通过 `context.get_registered_star(...)` 解析实例。
- **外部 HTTP API**（`web/external.py`，`external_api_enabled=false` 默认关）：`ExternalApi.dispatch`（`/health`、`/state`、`/relation`、`/schedule`、`/memories`、`/remember`、`/proactive/pause|resume`，Bearer token 校验）；`external_api_port>0` 时后台 `ThreadingHTTPServer` 监听（默认 `127.0.0.1`）。
- **导出 / 导入**（`web/transfer.py`）：`export_bundle`（`schema=humanoid_companion.export.v1`，配置 + 记忆 + 核心记忆 + 未完成话题 + 统计 + 元数据，`redact` 脱敏）、`write_export`、`import_bundle`（导入前自动备份、配置/核心记忆/未完成话题/记忆顺序恢复、指纹幂等、脱敏条目跳过、`dry_run`）、`import_file`、`list_exports`。
- **命令**：`/companion export [--redact]`、`/companion import <文件|JSON> [--dry-run]`、`/companion bridge [methods|state|relation|memories|pause|resume]`、`/companion memory export [--redact|--full]`（均需管理员；群聊不打印正文）。
- **生命周期**：`main.py` 新增 `initialize()`（启动主动消息心跳 → 注册面板 API → 启动外部 API）与 `terminate()` 停止外部 API；`_build` 创建 `bridge/panel/external`；新增 `role_id()` 辅助。
- **文档与测试**：新增 `docs/M4_PANEL_BRIDGE.md`；README 增补「面板、桥接与导出导入（M4）」章节；`tests/test_panel_bridge.py`（12 例）；全套 **224 passed**。

### 修复

- `web/bridge.py` `get_relation` 在关系尚未创建时按默认值创建（原先返回「没有找到关系记录」）。
- `web/bridge.py` / `web/panel.py` 记忆检索改走 `MemoryService.search`（异步）并提供 `run_sync` 同步桥（原先同步调用协程导致检索结果为空）。
- `web/panel.py` `proactive_view` 的 `umo` 改为可位置传参。

### 说明 / 已知限制

- 面板页面为单文件原生 JS，无构建步骤；外部 HTTP API 无 TLS/限流，默认只监听回环地址。
- 导入仅恢复配置/记忆/核心记忆/未完成话题，不恢复关系数值、日程、账本等运行时状态。
- 未做真机 24h 观察（当前环境无真实 QQ/LLM 凭据）；面板与桥接在本地测试与 AstrBot 配置对象上验证。

## 1.0.0-beta.3 — M3：主动消息与群聊（2026-12-25）

### 新增

- **主动消息子系统**（`proactive/` 新包，约 2.9k 行）：`UrgeManager`（冲动积分）、`CandidateBuilder`（17 种意图候选）、`GuardChain`（闸门链）、`Delivery`（投递/账本/历史写回）、`GroupManager`（群状态）、`ProactiveEngine`（心跳、tick、wake/direct/simulated 三模式、校验与补救重试、诊断）。
- **冲动与节奏**：冲动按活跃度/好感/心情回填（`FIRE_THRESHOLD=2.10`，上限 4.0，最多补 6 小时，近期聊过/安静时段减速）；`heartbeat_min_minutes`/`heartbeat_max_minutes` 心跳；`min_gap_minutes`/`hard_gap_minutes`/`user_cooldown_minutes`；`hourly_sends_cap`/`daily_sends_cap`/`max_sends_per_round`/`batch_send_concurrency`；安静时段 `quiet_start`–`quiet_end`、夜间睡眠、精力下限 `gate_energy_floor`、静默放弃 `silent_giveup_days`；失败熔断（10 分钟内失败 ≥2 → `BREAKER_OPEN`）。
- **候选与意图**：greeting/followup/continue/impulse/loop/closer/promise/intimacy/share/check_in/special_care/warm_small + 群聊 group_flow/group_silence_followup/group_icebreak/group_topic/group_closeout/group_warm；`PRIORITY` 排序与 `intent` 过滤。
- **生成模式**：`generate_mode=wake`（`wake_main_agent` 全管道：`on_llm_request` 注入 `【主动消息任务】` 临时块 → `on_llm_response` 校验/改写响应 → `after_message_sent` 清理合成 user 消息并写回记忆）、`direct`（`Provider.chat` + `send_burst` + 手动写历史）、`simulated`（只记账）。
- **校验与分条**：`verify_text`（空/纯标点/纯动作/意图泄露/模板/括号不成对/超长/与最近发送重复）；`split_burst`（`min_chars=26`、最多 4 段、间隔 `part_interval_*`）；`remedy_retry_enabled`/`remedy_retry_attempts` 补救重试。
- **投递账本**：`proactive_ledger`（`pending/delivered/failed/unknown`，幂等键、`store_message_text`、`persist_proactive_history`）；`record_sent/record_failure/record_skipped` 写 `last_proactive:{umo}`（原因码/闸门/文本）；`events(kind="proactive")` 与关系 `last_proactive_at`。
- **群聊**：`group_proactive_enabled`（默认关）为总开关；flow/icebreak/topic/silence_followup/closeout 五类群聊行为；`group_targets`、`group_proactive_gap_seconds`、`group_cross_bot_gap_seconds`、`group_event_dedup_hours`、`group_topic_dedup_hours`、`group_message_retention_days`、`group_ref_*`；`group_state.meta.recent` 缓存群消息并按保留期清理。
- **诊断与命令**：`/companion proactive [status|on|off|trigger|preview|budget]`、`/companion group [status|on|off|list]`、`/companion history import [--dry-run]`、`/companion debug on|off`；`/companion why` 解释 `last_proactive` 原因码与闸门；普通轮 `hint_block`（`【此刻的念头】`，优先级 13）。
- **配置**：新增 E 组 130 项（`_conf_schema.json` 共 525 项 = 518 键 + 7 分组头）；`core/config.py` 新增枚举 `generate_mode`、`wake_history_mode` 与约 80 项范围校验；`PRESETS` 的 low/high 补充主动消息项。
- **数据层**：`core/db.py` 新增 `add_ledger/update_ledger/get_ledger/find_ledger_by_key/recent_ledger/count_ledger/failed_ledger_count`、`add_candidate/list_candidates/update_candidate`、`get_group_state/save_group_state/list_group_states`。
- **错误码**：`VERIFY_EMPTY/VERIFY_TOO_LONG/VERIFY_TEMPLATE/VERIFY_REPEAT/VERIFY_INTENT_LEAK/VERIFY_UNBALANCED/VERIFY_ACTION_ONLY/GENERATE_FAILED/WAKE_FAILED/ALREADY_PENDING/LOW_URGE/BREAKER_OPEN/SILENT_GIVEUP`（均带中文解释）。
- **文档与测试**：新增 `docs/M3_PROACTIVE.md`；README 增补「主动消息与群聊（M3）」章节；`tests/test_proactive.py`（26 例）；全套 **212 passed**。

### 修复

- `core/config.py` `Config.set(..., persist=True)` 在无底层配置对象（`raw is None`）时会静默丢失写入 → 改为回退到内存覆盖表，使测试/无宿主环境下配置写入生效。
- `proactive/guards.py` `check_scope` 群聊判定改为以 `group_proactive_enabled` 为总开关（原先任一子开关开启即视为允许）。
- `proactive/candidates.py` 问候时段判断改用 `clock.as_dt(now).hour`（`Clock.hour()` 无参数）。
- `proactive/delivery.py` `record_failure` 在无预设账本（校验失败/wake 失败）时补写一条 `failed` 账本，便于 `/companion why` 与熔断计数。

### 说明 / 已知限制

- Web 面板、桥接 API、导出导入预设（M4）尚未实现；`bridge_enabled`/`external_api_*`/`panel_*` 保留未启用。
- `wake` 模式依赖 AstrBot 4.30.4 的 `wake_main_agent`；低版本可改 `generate_mode=direct`。
- 群聊主动默认关闭；群聊收口/参考库为轻量实现。
- 仅验证 `aiocqhttp` 平台。

## 1.0.0-beta.2 — M2：跨会话记忆（2026-12-25）

### 新增

- **记忆子系统**（`memory/` 新包，约 7.7k 行）：`MemoryStore`（SQLite schema v2：`memories / memory_assertions / memory_sessions / memory_embeddings / memory_people / memory_groups / memory_acl_rules / knowledge_nodes / knowledge_edges` 等）、`MemoryWriter`、`Summarizer`、`Retriever`、`MemoryInjector`、`CoreMemoryManager`、`PersonaMemory`、`Maintenance`、`HistoryImporter`、`MemoryTools`、`MemoryService`、`KnowledgeGraph`、`audience`（受众/可见性/披露）、`classify`（断言分类与敏感分级）、`guards`（低信息/话题切换/近期事实/跨窗口/群聊捕获）。
- **跨会话记忆（核心需求）**：
  - 受众模型 `global / user / group / private` + 敏感级 `normal / sensitive / private / secret` + `cross_scene_safe` + `origin_*` + `memory_sessions`。
  - **跨群聊**（`memory_cross_group_enabled`，默认开）：`group` 记忆在同平台其他群可见。
  - **群私互通**（`memory_cross_private_group_enabled`，默认开）：私聊 `user` 记忆可进群（主体在场时）；群聊 `group` 记忆可进私聊（成员/主体/`cross_scene_safe`）。
  - **显式披露**（`private_disclosure_enabled` / `private_disclosure_require_at`，默认开）：`private` 记忆默认不进群，仅同主体在群内主动 @ 要求转述私聊内容时经披露通道当次可用；`secret` 另需明确许可词；`memory_sessions.via="explicit_disclosure"`；默认不持久化（`private_disclosure_persist_group=false`）。
  - **真人式统一记忆**：两个开关都开启时按 `role+platform+subject+canonical_key` 跨受众合并，受众由敏感级与来源推导；单开关/双关时按来源会话分开。
  - **隐私红线**：群聊命令不打印正文；敏感条目不进群聊核心记忆/人物卡/画像；跨平台默认关（`memory_cross_platform_enabled=false`）；管理员不能代他人披露。
- **捕获与守卫**：用户/机器人消息入 `events`；低信息、话题切换、近期事实、跨窗口连续性守卫；群聊捕获模式 `capture_group_mode=auto/always/keywords/off`；私聊捕获开关；事件去重（`msg_id`）。
- **总结与断言**：LLM 总结（事件数/间隔触发、输入输出上限、重试/退避、每小时调用上限、并发、熔断、隔离重试）；输出断言/未完成话题/自身体验；断言层去重合并与 `supersedes` 更正；写入门控（第一人称校验、玩笑/假设/转述、敏感词脱敏）。
- **检索**：FTS5（bigram）关键词 + 可选 embedding + 可选 rerank + 时间衰减 + 重要度/置信度/强化 + MMR 去重；`recall_gate_mode`；`decide_visibility` 返回原因码（`PRIVATE_ONLY / EXPLICIT_DISCLOSURE_REQUIRED / DISCLOSURE_NOT_SUBJECT / EXPLICIT_PERMISSION_REQUIRED / EXPLICIT_DISCLOSURE` 等）；`/companion memory explain <id>` 可解释。
- **分槽注入**：`memory_core / memory_relevant / memory_persona / memory_open_loop / memory_recent / memory_cross_session / memory_kg` 七块；各自预算与优先级；总硬上限 `inject_max_chars=4000`；走 `TextPart.mark_as_temp()` 不写历史；`_hc_memory_meta` 记录块/token/丢弃/是否披露。
- **核心记忆 / 人物卡 / 画像 / 未完成话题**：自动蒸馏、手动管理（`/companion memory core add|del|pin`）、冻结快照、人物卡吸收与群常客、画像 LLM 更新、未完成话题注入。
- **维护**：衰减/归档、保留期清理、每日备份、WAL checkpoint、周期任务。
- **LLM 工具**：`memory_search`、`memory_remember`（群聊受 `allow_group_remember` 限制）、`memory_note`、`memory_people`、`memory_reconstruction`（默认关）。
- **历史导入**：`/companion memory import-history [--dry-run]`，读取宿主私聊历史并去重写入 `events`（`imported=1`）。
- **命令**：`/companion memory stats|search|list|explain|core|forget|import-history|decay|backup|kg|why`（管理员门禁；群聊不显示正文）。
- **知识图谱**：默认关的最小实现（`knowledge_nodes`/`knowledge_edges`，从断言抽取三元组，启用后注入 `memory_kg` 块；`/companion memory kg list|add|clear`）。
- **配置**：新增 D 组 179 项、F 组 2 项（`inject_persona_block_tokens`、`inject_cross_session_block_tokens`）；`_conf_schema.json` 共 388 项（114 个内部默认 `true` 的布尔在 schema 中填 `true`，其余留空）。
- **数据迁移**：`core/db.py` schema v1→v2（`_migrate_v2` 幂等 ALTER + 新表 + FTS5 bigram）。
- **文档与测试**：`docs/M2_MEMORY.md`（方案 + 确认决策 + 实现状态）、README 记忆章节；`tests/test_memory.py`（41 例）+ 集成测试 3 例；总计 **186 passed**。

### 说明 / 已知限制

- 主动消息与群聊（M3）、Web 面板/桥接/外部接口（M4）尚未实现。
- 知识图谱仅最小实现（默认关），不做实体消歧/多跳推理。
- 记忆总结/画像/情绪 LLM 更新需要可用 provider；不可用时退回规则路径。
- embedding/rerank 依赖宿主 provider；不可用时退回关键词检索。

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
