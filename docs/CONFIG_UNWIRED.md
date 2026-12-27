# 预留 / 未生效配置键清单

由 `scripts/check_config_keys.py` 维护（白名单 `docs/unwired_keys.json`）。
这些键保留在 `_conf_schema.json` 里是为了兼容上游参考插件（lili_state / humanoid_life /
memory_companion / proactive_social）的配置，**当前版本（1.0.0-beta.14）不会生效**；
如果某个键后面被接线，请从白名单移除并在 `_conf_schema.json` 的 description 中去掉「预留/未生效」标记。

| 键 | 说明 |
|---|---|
| `core_consolidator_enabled` / `core_consolidator_interval_minutes` / `core_consolidator_lookback_hours` | 核心记忆定期整理任务（预留） |
| `data_retention_days` | 用户数据保留天数（未生效：由事件/日志各自的保留期键控制） |
| `extract_stable_facts` | 稳定事实抽取（预留：由摘要/核心记忆流程统一处理） |
| `greeting_opportunity_enabled` | 问候机会（预留） |
| `group_actor_relevance_guard_enabled` | 群成员相关性守卫（预留） |
| `hide_pending_review` | 待审记忆隐藏（预留） |
| `hook_request_budget_seconds` | hook 请求预算（预留） |
| `humanization_enabled` | 拟人化新鲜度表达（预留） |
| `inject_include_raw_events` | 注入原始事件（预留） |
| `inject_temporal_aggregate_max_chars` | 时间聚合最大字数（预留） |
| `log_life` / `log_retrieval` | 日志开关（预留：当前统一使用 logger） |
| `low_information_gap_minutes` | 低信息间隔（预留） |
| `memory_rebuild_enabled` | 重建命令开关（预留） |
| `recall_gate_timeout_seconds` | 召回门槛超时（预留） |
| `record_relationship_edges` | 关系边记录（预留） |
| `relax_mention_policy` | 放宽提及策略（预留） |
| `retrieval_max_item_chars` | 单条记忆最大字数（未生效：由 `inject_max_item_chars` 控制） |
| `retrieval_temporal_llm_fallback_enabled` | 时间推理 LLM 回退（预留） |
| `schedule_interrupt_cooldown_minutes` / `schedule_interrupt_on_call` / `schedule_interrupt_quiet_minutes` / `schedule_interrupt_ttl_minutes` | 日程被打断机制（预留） |
| `sibling_max_turns` / `sibling_window_seconds` | 多 bot 兄弟对话（预留） |
| `social_energy_recovery_interval_seconds` | 社交能量恢复检查间隔（未生效：当前按每分钟连续恢复） |
| `scope_mode` | 作用域模式（预留：当前按全部会话生效） |
| `mood_log_max_entries` | 情绪日志保留上限（预留：当前未做上限清理） |
| `intimacy_libido_rise` | 亲密候选情欲增量（预留：当前未读取） |
| `probe_after_minutes` | 主动追问间隔（预留） |
| `skip_cooldown_minutes` | 跳过冷却间隔（预留） |
| `topic_memory_count` | 群聊话题记忆条数（预留） |
