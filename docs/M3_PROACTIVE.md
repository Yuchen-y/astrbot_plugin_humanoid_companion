# M3 主动消息与群聊（1.0.0-beta.3）

> 状态：**已实现**（v1.0.0-beta.3，2026-12-25）。
> 对应设计：[docs/DESIGN.md](DESIGN.md) §6（主动消息系统）、§9.1（命令）、§12（风险清单）。
> 配置组：E 组 130 项（`core/defaults.py` `_M3_*`，`_conf_schema.json` 分组 `E. 主动消息与群聊`）。

## 1. 目标与验收

- 主动消息**按闸门触发**：节奏（间隔/冷却/预算/安静/睡眠/精力/静默放弃）、可暂停、可手动触发与预览；
- **不重复**：账本幂等键 + pending 防重 + 内容去重（近 5 条相似度 ≥0.72）；
- **重启不重置**：冲动值、账本、预算、群状态、目标、pending 全部持久化在 SQLite / `meta`；
- **失败熔断**：账本 `failed/unknown` 计数 ≥2（10 分钟内）→ `BREAKER_OPEN`；
- **`/companion why` 可读**：`last_proactive:{umo}` 记录 `code/detail/kind/intent/via/parts/text/gates`，用 `core/errors.py` 的中文原因码解释。

## 2. 模块（`proactive/` 新包，约 2.9k 行）

| 文件 | 职责 |
| --- | --- |
| `desire.py` | 冲动（urge）惰性积分：`UrgeState` + `UrgeManager`（`settle/should_fire/consume/reset/summary`）；`FIRE_THRESHOLD=2.10`、`URGE_CEILING=4.0`、`MAX_CATCHUP_HOURS=6.0`、`BASE_RATE=0.25`、`INTEREST_RATE=1.10`、`RATE_SCALE=2.5`；状态持久化在 meta `proactive_urge:{umo}` |
| `intents.py` | 17 种意图（greeting/followup/continue/impulse/loop/closer/promise/intimacy/share/check_in/special_care/warm_small + group_icebreak/group_topic/group_flow/group_closeout）与中文标签/提示 |
| `verify.py` | 发送前校验 `verify_text`（空/纯标点/纯动作/意图泄露/模板句/括号不成对/超长/重复）与分条 `split_burst`（`min_chars=26`、最多 4 段） |
| `guards.py` | 闸门链 `GuardChain.check`：scope（私聊/群聊总开关）→ 暂停 → 安静时段 → 睡眠 → 精力 → 冷却 → 间隔 → 预算/熔断 → 静默放弃；`GateResult` 记录每道闸门；`can_trigger` 权限判定 |
| `candidates.py` | 候选生成 `CandidateBuilder`（私聊 followup/continue/greeting/impulse/loop/check_in/closer/intimacy/share/special_care/warm_small；群聊 group_flow/group_silence_followup/group_icebreak/group_topic/group_closeout/group_warm）与提示词/唤醒 cue 构造；`PRIORITY` 排序 |
| `delivery.py` | 投递 `Delivery`：`send_text`（`context.send_message` + `MessageChain`，可注入 sender 便于测试）、`send_burst`（分段与间隔）、账本 `record_sent/record_failure/record_skipped`、历史写回 `write_history`、wake 去污染 `cleanup_wake_history`、`capture_memory` |
| `group.py` | 群状态 `GroupManager`：`observe`（最近消息、flow 窗口、忽略计数）、`on_bot_message`、`mark_ignored/reset_ignored`、`mark_topic/mark_icebreak`、`recent_lines`、`list_groups`、`prune`（`group_message_retention_days`） |
| `engine.py` | 引擎 `ProactiveEngine`：心跳循环 `start/stop/_heartbeat_loop`、`tick`（`max_sends_per_round`、`batch_send_concurrency`）、`try_once`（闸门→冲动→候选→生成→校验→补救重试→投递→记账→收尾）、`_try_wake`/`on_wake_request`/`on_wake_response`/`after_wake_sent`（wake 模式）、`hint_block`（普通轮「此刻的念头」）、`explain`/`status` |

## 3. 生成模式

| `generate_mode` | 流程 |
| --- | --- |
| `wake`（默认） | `wake_main_agent(ctx, umo=..., user_prompt=cue, source="plugin", source_id=PLUGIN_ID)` 走完整主代理管道：`on_llm_request` 注入 `【主动消息任务】` 临时块（`_no_save`，不写历史）、`on_llm_response` 校验并改写 `resp.result_chain`/`completion_text`、`after_message_sent` 清理 wake 合成 user 消息（`wake_history_mode=strip`）并写回记忆 |
| `direct` | `Provider.chat` 直接生成 → 校验 → `send_burst` → 手动写历史（`persist_proactive_history`） |
| `simulated` | 只记账不发送（`simulated_message_enabled` 也可强制模拟） |

- 校验失败按 `remedy_retry_enabled` / `remedy_retry_attempts`（默认 2）追加“上次不合格”提示重试；
- 账本状态：`pending → delivered / failed`；`unknown` 不重试；
- `store_message_text=false` 时账本/事件/`last_proactive` 不保存正文；
- `proactive_llm_provider_id` 指定主动消息使用的 provider。

## 4. 群聊

- `group_proactive_enabled`（**默认关**）是群聊主动总开关，且需 `allow_group_chat=true`；`group_targets` 可限定群；
- `group_flow_enabled`：群内被 @/发言后关注窗口（`flow_window_minutes=8`、`flow_min_gap_seconds=90`、`flow_hold_seconds=120`、`flow_max_replies_per_window=3`、`flow_hourly_cap=6`、`flow_ignored_exit=2`）；
- `group_icebreak_enabled`（群安静 `group_idle_hours=1.0`，每日 `icebreak_daily_cap=2`）、`group_topic_enabled`（`group_topic_gap_hours=2.5`，每日 `group_topic_daily_cap=1`，最多 `group_topic_max_segments=2`）、`group_silence_followup_enabled`（`group_silence_followup_after_minutes=10`）、`group_closeout_enabled`（`group_closeout_window_seconds=300`、阈值 3、冷却 900s）；
- 错峰：`group_proactive_gap_seconds`、`group_cross_bot_gap_seconds=120`、`group_event_dedup_hours=12`、`group_topic_dedup_hours=6`、`group_daily_total_cap`；
- 参考库：`group_ref_lib_enabled`、`group_ref_sample_size=30`、`group_ref_prompt_count=8`（`group_state.meta.recent` 保留最近消息，按 `group_message_retention_days=30` 清理）。

## 5. 诊断与命令

- `/companion why`：`last_injection:{umo}`（token/块/丢弃）+ `last_proactive:{umo}`（原因码中文解释 + 闸门列表）；
- `/companion proactive [status|on|off|trigger|preview|budget]`：`status` 显示冲动/阈值/暂停/模式/目标数；`preview` 强制跑一次（不发送、不扣额度）；`trigger` 真发（需权限）；`on/off` 暂停/恢复（持久化 meta `proactive_paused`）；
- `/companion group [status|on|off|list]`：群聊主动开关与群状态；
- `/companion debug on|off`：切换 `injection_debug_log` / `log_injection` / `log_proactive`；
- `/companion history import [--dry-run]`：历史会话导入（复用 `HistoryImporter`）。

## 6. 数据与持久化

- 复用 schema v2 既有表：`proactive_ledger`、`proactive_budget`、`proactive_candidates`、`group_state`；
- 新增 DB 方法：`add_ledger/update_ledger/get_ledger/find_ledger_by_key/recent_ledger/count_ledger/failed_ledger_count`、`add_candidate/list_candidates/update_candidate`、`get_group_state/save_group_state/list_group_states`；
- meta 约定：`proactive_urge:{umo}`、`proactive_pending:{umo}`、`proactive_paused`、`proactive_paused_map`、`proactive_targets`、`last_proactive:{umo}`、`greeting_last:{umo}`、`proactive_hint:{umo}`。

## 7. 集成点（`main.py`）

- `initialize()`：`proactive.start()`（无 `context` 时不启动心跳，测试环境安全）；`terminate()`：`proactive.stop()`；
- `observe_message`：登记目标（私聊总是，群聊需 `group_proactive_enabled`）+ `group.observe(...)`；
- `on_llm_request`：wake 事件（`event_kind == "agent_wakeup"` 且 `source == "plugin"` 且 `source_id ∈ {PLUGIN_ID, "humanoid_companion"}`）→ 只做基础注入 + `on_wake_request`，**不记用户消息**；普通轮 → 若 `hint_block` 非空则追加 `proactive_hint`（priority 13，最低）；
- `on_llm_response`：wake 分支 → `on_wake_response`（校验/改写/记账）后直接返回，不结算普通 turn；
- `after_message_sent`：`_hc_proactive` 时 `after_wake_sent`（去污染历史 + 写回记忆 + 清 pending）。

## 8. 配置（E 组 130 项）

完整清单与默认值见 `_conf_schema.json`（分组 `E. 主动消息与群聊`）与 `core/defaults.py`。关键项：

| 配置键 | 说明 | 内置默认 |
| --- | --- | --- |
| `proactive_enabled` | 主动消息总开关 | `true` |
| `allow_private_chat` / `allow_group_chat` | 私聊 / 群聊允许 | `true` / `true` |
| `group_proactive_enabled` | 群聊主动总开关 | `false` |
| `generate_mode` / `wake_history_mode` | 生成模式 / wake 历史处理 | `wake` / `strip` |
| `activity_level` | 活跃度（影响冲动回填速率） | `42` |
| `heartbeat_min_minutes` / `heartbeat_max_minutes` | 心跳间隔 | `6` / `18` |
| `min_gap_minutes` / `hard_gap_minutes` / `user_cooldown_minutes` | 节奏间隔 / 硬间隔 / 冷却 | `20` / `5` / `15` |
| `hourly_sends_cap` / `daily_sends_cap` / `max_sends_per_round` | 预算 | `16` / `30` / `4` |
| `quiet_start` / `quiet_end` | 安静时段 | `23` / `7` |
| `max_message_length` / `allow_burst` | 长度上限 / 分条 | `120` / `true` |
| `remedy_retry_enabled` / `remedy_retry_attempts` | 校验失败补救重试 | `true` / `2` |
| `persist_proactive_history` / `store_message_text` | 写回历史 / 保存正文 | `true` / `true` |
| `seed_users` / `seed_platform` | 启动时预置目标 | `[]` / `aiocqhttp` |
| `owner_only_commands` / `allowed_trigger_uids` | 命令权限 | `true` / `[]` |

## 9. 测试

`tests/test_proactive.py`（26 例）：冲动结算/上限/持久化、校验规则与分条、闸门（安静/睡眠/间隔/冷却/预算/熔断/暂停/静默放弃/群聊总开关）、候选（followup/greeting/impulse 日上限/群聊 flow/icebreak）、群状态与清理、投递记账与 wake 历史清理、引擎（direct 发送、校验失败记账、闸门拦截、wake 全流程、wake 校验失败、hint/explain、tick 多目标、重启持久化、手动权限）、插件集成（初始化+目标登记、wake 钩子端到端、命令 proactive/group/debug/history、非管理员权限）、配置键与 schema。

全套：**212 passed**（M1 142 + M2 44 + M3 26）。

## 10. 已知限制

- 主动消息的 `wake` 模式依赖宿主 `wake_main_agent`；低版本 AstrBot 可能无该接口（此时回退 `direct` 更稳妥，可设 `generate_mode="direct"`）。
- 流式输出下不依赖 `after_message_sent` 的 `on_decorating_result`（与 M1/M2 一致）。
- 群聊主动默认关闭；平台兼容仅验证 `aiocqhttp`。
- 参考库/群聊收口为轻量实现（未做跨机器人协调，仅 `group_cross_bot_gap_seconds` 节流）。
