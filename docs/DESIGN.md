# AstrBot 拟人陪伴插件方案 v2（完整功能版）

> 状态：设计文档（随 M1 实现同步更新）。**本稿替代 v1**（v1 的 4–6k 行 / 40 配置项目标作废）。
> 配置默认值说明：M1–M4 阶段 `_conf_schema.json` 中的 `default` 曾按约定留空、由 `core/defaults.py` 的 `INTERNAL_DEFAULTS` 兜底；**v1.0.0-beta.5 起已按推荐值统一写入全部 518 项默认值**（`SCHEMA_DEFAULTS_FILLED = True`），清单见 `docs/DEFAULTS_REVIEW.md`。
> 目标环境：AstrBot 4.30.4，QQ（aiocqhttp），启用 `streaming_response` 的配置档案。
> 参考仓库：`astrbot_plugin_humanoid_life`（174 配置项）、`astrbot_plugin_proactive_social`（154 项）、`astrbot_plugin_memory_companion`（33 组约 370 项）、`astrbot_plugin_lili_state`（41 项）。

---

## 0. 版本说明（相对 v1 的变化）

1. **不再做过度减法**：三个参考仓库 + lili_state 的核心功能全部纳入，以「功能完整度与可用性」优先。
2. **配置项合并去重**：四个来源合计约 740 项配置，合并重复的模型/时间/作用域/预算/注入/维护类配置，删除「兼容旧配置」和内部实现调优项，预计保留约 **330–380 项**（常用约 90 项，其余为高级项，全部有默认值、开箱即用）。
3. **规模**：目标约 **20–26k 行（含测试）**，按子系统拆模块，分 4 个里程碑交付；不写 200k 行的巨石。
4. **可用性**：默认配置即可运行；提供 `/companion` 命令组、Web 面板、`/companion why` 诊断、自检、预览、一键暂停、导入导出、lili_state 迁移。

## 1. 功能范围（全量对齐三个参考仓库）

| 能力域 | 来源 | 新插件 |
|---|---|---|
| 角色卡（13 个中文字段 + reply_rules） | lili_state | 全量保留 |
| 好感/信任/亲密/libido/攻击性/情绪/精力/社交能量/淫乱度/恶堕 | lili_state + humanoid_life | 全量（淫乱度/恶堕可关） |
| 情绪模拟（LLM + 规则、批处理、单次上限、负向连击、回温、衰减、标签、日志、群聊开关） | humanoid_life | 全量 |
| 精力 / 社交能量 / 多轴身体（饿、久坐、生理周期）/ 天气影响 | humanoid_life | 全量 |
| 日程（LLM 生成、刷新、打断、继续、夜间窗口、深睡、穿搭） | humanoid_life | 全量 |
| 心理层（心事 rumination、自我模型、目标、决策、经历、反思、认知转正） | humanoid_life | 全量 |
| 主人/称呼/暗号/久别/纪念日/护短/防冒充 | humanoid_life | 全量 |
| 群黑话学习、表达偏好学习、回复避重、群聊「有人看着」意识 | humanoid_life | 全量 |
| 输入状态「正在输入」 | humanoid_life + proactive_social | 合并为一套 |
| 记忆捕获（私聊/群聊、低信息守卫、话题切换守卫、近期事实守卫、跨窗口连续性） | memory_companion | 全量 |
| 长期总结 + 断言层（stable facts） | memory_companion | 全量 |
| 记忆模型（kind/importance/confidence/durability/salience/衰减/指纹/强化） | memory_companion | 全量 |
| 检索（embedding / rerank / hybrid / MMR / 阈值 / 超时 / 关键词降级 / recall gate） | memory_companion | 全量（embedding 无 provider 自动降级） |
| 注入（分槽、预算、top_k、拟人化新鲜度表达、核心记忆冻结、语气抽象） | memory_companion + humanoid_life | 全量 |
| 核心记忆（blocks、auto distill、LLM 管理、consolidator） | memory_companion | 全量 |
| 人物卡（persona memory、群常客、权重、吸收） | memory_companion | 全量 |
| 用户画像（统一画像、证据门槛、每日限额、更新窗口） | memory_companion | 全量 |
| 知识图谱 / 关系边 | memory_companion | 可选（默认关） |
| 未完成话题 / 承诺（open loops） | memory_companion + proactive_social | 合并 |
| 维护（衰减、归档、备份、保留期、WAL checkpoint、强化热衰减） | memory_companion | 全量 |
| 可见性 / ACL / 私聊群聊作用域 | memory_companion | 全量 |
| 记忆工具（remember/recall/notes/people/reconstruction） | memory_companion | 全量（部分默认关） |
| 历史会话导入 | memory_companion + proactive_social | 合并 |
| 外部记忆接口 / 桥接 API | memory_companion + proactive_social | 内置 + 对外桥接（默认关） |
| 主动消息（心跳、urge、候选意图、规划、裁决、闸门、LLM gate、重写、校验） | proactive_social | 全量 |
| 主动消息触发源（问候、追话、接话、由头、冲动、回访、收尾、承诺、亲密） | proactive_social | 全量 |
| 节奏/预算（活跃度、间隔、抖动、每小时/每日、特别关心、周末、自适应降温、静默放弃、熔断） | proactive_social | 全量 |
| 群聊行为（flow 接话、读空气、冷场破冰、起话头、收口、跨群/跨 bot 错峰、参考库、去重） | proactive_social | 全量（默认部分关） |
| 主动消息投递（账本、重试、unknown、历史写回、模拟消息模式） | proactive_social | 全量 |
| 诊断（/why、状态、预览、自检、暂停） | proactive_social | 全量 |

## 2. 总体架构

```
astrbot_plugin_humanoid_companion/
  main.py                  # Star 入口：hook、命令注册、生命周期、后台任务编排
  metadata.yaml            # name 与目录同名；astrbot_version ">=4.30.4"
  _conf_schema.json        # 分组配置（约 330–380 项，含默认值）
  core/
    config.py              # 配置加载、校验、默认值、迁移、常用/高级分级
    clock.py               # 唯一时间源：时区、本地日、作息阶段、夜间窗口
    db.py                  # SQLite WAL、迁移、单写队列、备份/恢复、WAL checkpoint
    models.py              # dataclass：Role/Relation/Memory/Event/Summary/Loop/Delivery...
    bus.py                 # 内部异步队列（捕获、总结、主动触发、维护）
    textutil.py            # 指纹、归一化、中文分词/bigram、相似度、模板句检测
    provider.py            # LLM/embedding/rerank 统一封装（provider/fallback/超时/重试/预算/熔断）
    errors.py              # 原因码与中文解释
  roleplay/
    persona.py             # 角色卡、口癖、禁忌、关系阶段、称呼
    state.py               # 好感/信任/亲密/libido/攻击性/淫乱度/恶堕/情绪/精力/社交能量
    mood.py                # 情绪模拟：规则 + LLM 批处理、负向连击、回温、冷却、日志
    body.py                # 多轴身体：饿、久坐、生理周期、天气影响
    schedule.py            # LLM 日程生成/刷新/打断/继续/夜间/深睡/穿搭
    psyche.py              # 心事、自我模型、目标、决策、经历、反思、认知转正
    master.py              # 主人/暗号/久别/纪念日/护短/防冒充
    group_style.py         # 黑话学习、表达偏好、避重、群聊意识
    input_state.py         # 「正在输入」状态
    updater.py             # 对话后状态更新编排（规则即时 + 批量 LLM）
  memory/
    store.py               # 表 CRUD、FTS5、指纹去重、强化、衰减、归档
    capture.py             # 事件捕获、守卫（低信息/话题切换/近期事实/跨窗口/群相关性）
    summarizer.py          # 批量总结、断言层、coalesce、重试/隔离/预算/熔断
    retriever.py           # 检索：embedding/rerank/hybrid/FTS/MMR/阈值/超时/降级
    injector.py            # 分槽注入、预算、拟人化、核心记忆冻结、语气抽象
    core_memory.py         # 核心记忆 blocks、auto distill、LLM 管理、consolidator
    persona_memory.py      # 人物卡、群常客、权重、吸收
    loops.py               # 未完成话题 / 承诺
    portrait.py            # 统一用户画像
    graph.py               # 知识图谱 / 关系边（可选）
    maintenance.py         # 衰减、归档、备份、保留期、WAL、强化热衰减
    tools.py               # LLM 记忆工具
    history_import.py      # 历史会话导入
  proactive/
    scheduler.py           # tick、静默计时、到期事件、心跳
    urge.py                # 惰性积分
    candidates.py          # 候选意图生成（问候/追话/接话/由头/冲动/回访/收尾/承诺/亲密）
    gates.py               # 硬闸、预算、冷却、安静、特别关心、熔断
    planner.py             # 先规划再写（planning_enabled）
    arbiter.py             # 意图裁决（intent_layer）
    generator.py           # wake_main_agent / direct / simulated 三种模式
    verifier.py            # 长度/去重/模板/意图泄露/括号/证据校验 + 重写
    delivery.py            # 账本、发送、重试、unknown、历史写回、记忆写回
    group_flow.py          # 群聊 flow/air/icebreak/topic/closeout/错峰/参考库
    diagnostics.py         # why/status/preview/self-check
  commands.py              # /companion 命令组
  web/
    api.py                 # Web API（面板）
    static/                # 前端页面（M4）
  bridge.py                # 对外桥接 API / 事件（供其他插件/面板调用）
  migrations/
  tests/
```

### 数据流

**普通对话**
`on_llm_request`（priority=-10）→ 读取角色/关系/状态/日程/记忆 → 稳定块（hash 变化才改 `system_prompt`）+ 动态 temp part → 模型回复 → `on_llm_response`（priority=-10）→ 入队：事件捕获、规则状态更新、触发总结/画像/维护。

**主动消息**
`tick`（默认 10 分钟）→ 心跳/到期事件 → `urge` → `candidates` → `gates`（+预算/安静/冷却/熔断）→ `planner` → `arbiter` → `generator`（wake/direct/simulated）→ `verifier`（+重写）→ `delivery`（账本 + 写回历史/记忆）→ 更新节奏状态。

**记忆**
捕获（守卫过滤）→ 事件表 → 满阈值/静默 → 总结（JSON：摘要 + 断言 + 承诺 + 关系）→ 门控 → 记忆/核心记忆/人物卡/画像/未完成 → 检索（FTS + embedding + rerank + MMR）→ 分槽注入 → 维护（衰减/归档/备份）。

## 3. 数据模型（SQLite WAL）

路径：`data/plugin_data/astrbot_plugin_humanoid_companion/companion.db`；`meta.schema_version` + `migrations/`；单写队列；每日备份。

| 表 | 关键字段 | 说明 |
|---|---|---|
| `meta` | k, v | schema_version、迁移状态、运行标记、暂停状态 |
| `roles` | id, name, persona_json, version, created_at, updated_at | 角色卡（单角色默认，支持多角色绑定） |
| `users` | id, platform, user_id, nickname, tz, first_seen, last_seen, flags | 用户维度 |
| `relations` | role_id, user_id, affinity, trust, intimacy, libido, aggression, mood, energy, social_energy, lewdness, depravity, relation_stage, last_talk_at, last_proactive_at, no_reply_streak, cooling_until, updated_at | 每 (role, user) 一行 |
| `relation_edges` | id, role_id, user_id, kind, target, strength, evidence, updated_at | 关系边（可选图谱） |
| `memories` | id, role_id, user_id, scope, kind, content, summary, importance, confidence, durability, salience, source, evidence, occurred_at, created_at, last_recalled_at, recall_count, reinforcement, status, fingerprint UNIQUE, supersedes_id, meta_json | 核心表；kind ∈ fact/preference/event/emotion/promise/relationship/self_experience |
| `memory_assertions` | id, role_id, user_id, statement, confidence, evidence, status, updated_at | 断言层（关于这个人什么是真的） |
| `memories_fts` | FTS5(content) | 中文 bigram / unicode61 关键词检索 |
| `events` | id, role_id, user_id, scope, kind, text, ts, meta_json | 时间线：对话事件、主动消息、状态变化 |
| `summaries` | id, role_id, user_id, from_ts, to_ts, text, assertions_json, tokens, model, created_at | 会话摘要 |
| `core_memory_blocks` | id, role_id, user_id, label, content, salience, updated_at, pinned | 核心记忆块 |
| `persona_cards` | role_id, user_id, imprint, traits_json, weight, updated_at | 人物卡（记得这个人） |
| `portrait` | role_id, user_id, summary, confidence, evidence_count, updated_at | 统一用户画像 |
| `open_loops` | id, role_id, user_id, topic, kind, due_at, status, source_event_id, created_at, resolved_at | 未完成话题/承诺 |
| `mood_log` | id, role_id, user_id, delta, reason, ts | 情绪日志 |
| `schedule_slots` | id, role_id, start_ts, end_ts, activity, place, status, meta_json | 日程 |
| `process_log` | id, role_id, activity, started_at, ended_at, meta_json | 当前/最近在做的事 |
| `self_model` | role_id, user_id, trait, confidence, evidence_count, first_seen, last_seen | 自我认知 |
| `goals` / `decisions` | id, role_id, text, status, created_at, updated_at | 目标 / 决策记录 |
| `jargon` / `style_prefs` | id, role_id, scope, term, meaning, count, updated_at | 群黑话 / 表达偏好 |
| `proactive_ledger` | id, umo, user_id, kind, intent, text, state, idempotency_key UNIQUE, created_at, sent_at, error, meta_json | 投递账本：pending/delivered/failed/unknown |
| `proactive_budget` | umo, hour_key, day_key, count, updated_at | 每小时/每日预算 |
| `proactive_candidates` | id, umo, kind, payload_json, due_at, status | 候选/到期事件 |
| `group_state` | umo, last_message_at, last_bot_at, flow_until, ignored_streak, topic_last_at, icebreak_last_at, meta_json | 群聊节奏 |
| `injection_log` | id, umo, ts, blocks_json, tokens, mode | 调试 |
| `audit_log` | id, ts, actor, action, detail | 记忆删除/修改审计（可回滚） |

**衰减**：`freshness = 0.22 + 0.78 * 0.5^(age_days / half_life)`；`half_life`：ephemeral 1d / short 14d / normal 120d / durable 730d / pinned ∞；打分 = `0.45*相关 + 0.20*新鲜 + 0.20*重要 + 0.15*未完成/情绪`；每日衰减任务按 `decay_*` 参数归档低分记忆并生成衰减摘要。

## 4. 角色扮演与生活状态

### 4.1 角色卡
- 13 个中文字段（`bot_name`、`persona_core`、`persona_personality`、`persona_interests`、`persona_oral_habits`、`persona_taboos`、`persona_background`、`persona_style_extra`、`persona_emotion_rules`、`persona_time_rules`、`persona_interaction_styles`、`persona_memory_rules`、`reply_rules`），与 lili_state 同名同义，迁移零成本。
- 关系列表：`friend_list` / `neighbor_classmate_list` / `enemy_list` / `nemesis_list` / `unrestricted_list`（沿用 lili_state 语义，用于初始关系档与「不受制约」判定）。
- 主人模块：`master_ids`、称呼、暗号、久别、纪念日、护短、防冒充、群里 @ 主人。

### 4.2 关系与数值
- `affinity` 0–100（关系阶段：陌生<20 / 熟悉<40 / 亲近<60 / 暧昧<80 / 恋人≥80）、`trust`、`intimacy`、`libido`、`aggression`、`mood` -100..100、`energy`、`social_energy`、可选 `lewdness`/`depravity`。
- 更新：规则即时（关键词/事件/负向连击/单次上限/回温）+ 批量 LLM（每 N 条或群聊每 N 条触发，JSON 输出、低温、失败降级为规则）；`cooling` 冷静期（好感低触发，期间语气变冷、不主动）。
- 初始值：`initial_affection`（沿用 lili_state 65）、`initial_trust`、`initial_libido`、`initial_aggression`、`initial_energy`、`initial_social_energy`、`initial_lewdness`、`initial_depravity`。

### 4.3 生活状态
- **日程**：LLM 生成当日日程（段起点对齐、最小/最大间隔、最多 96 段、继续延长、事件保鲜、来访/打断、打断冷却、按人设、自由规划、夜间跟随），日程模型用 base 的 `life_llm_provider_id`。
- **夜间/睡眠**：`night_mode_enabled`、`night_start_hour=23`、`night_end_hour=6`、`sleep_need_hours=8`、`max_sleep_hours`、`night_deep_sleep_ratio`、`show_sleep_window`；主动消息安静时段与夜间窗口统一取并集。
- **天气**：真实天气（API key、城市、刷新、代理）、影响身体。
- **精力**：`max_energy=100`、`energy_decay_rate`、自然恢复、聊天消耗、周期各段恢复倍率。
- **社交能量**：每条消息消耗、每分钟恢复、每日重置、恢复检查间隔。
- **多轴身体**：饿（`meal_interval_hours=4.5`）、久坐（`sitting_discomfort_minutes=90`）、生理周期（28 天、描述风格）、`soma_enabled`。
- **穿搭**：`outfit_enabled`、`outfit_preset`、`outfit_scene_variation`。
- **当前在做的事**：`process_min/max_duration`、`process_history_limit`、`last_interaction_threshold_minutes`、`last_interaction_mode`。
- **输入状态**：`input_state_*` 5 项（上报间隔、超时、最小间隔、最大帧数）。

### 4.4 情绪与心理
- 情绪：规则 + LLM 批处理（`mood_llm_interval_messages=4`、群聊 20 条、批最多 10 条、每条 300 字、超时 120s）、敏感度、单次好感变化上限 2、负向连击 2、负向软化、回温加成、6h 衰减、标签、群聊开关、日志（阈值/条数）。
- 心事/心智运行时：`mind_runtime_enabled`、`psyche_rumination_threshold=0.55`、`psyche_inject_max_lines=2`、`psyche_min_interval_seconds=180`、`psyche_daily_cap=40`。
- 自我模型：`self_model_enabled`、注入行数、反思间隔 1800s、每日 6 次、认知转正证据 ≥3 / 跨 3 天、目标上限 5、经历 4000 条、决策 120 条。
- 冷却期：`cooling_affection=10`、`cooling_minutes=15`、`cooling_no_proactive_days=3`。

### 4.5 群聊角色行为
- `enable_chat_awareness`（「有人看着」）、黑话学习（`jargon_min_occurrences=4`、`jargon_min_users=2`、`jargon_max_inject=3`、`jargon_daily_limit=6`）、表达偏好学习（`style_max_inject=5`）、回复避重（`reply_echo_enabled`）、兄弟 bot 互聊上限（`sibling_window_seconds=600`、`sibling_max_turns=3`）。

### 4.6 注入
- 稳定块（角色卡、规则、核心记忆快照）→ `system_prompt`（hash 变化才改）。
- 动态块（时间/作息阶段、情绪/精力/社交能量、关系阶段、当前在做的事、穿搭、心事、相关记忆、未完成话题、最近事件）→ `extra_user_content_parts` 的 temp part，追加在用户消息末尾；每块独立 fail-open、独立 token 上限、按优先级裁剪。

## 5. 记忆系统

### 5.1 捕获
- 私聊/群聊开关、用户/机器人消息开关、最小字数 2、群聊模式（auto / engagement_only / keywords）、稳定事实抽取、关系边记录、`relax_mention_policy`、原文保留 7 天。
- 守卫：低信息守卫（间隔 20 分钟）、话题切换守卫（最近 6 条）、近期事实守卫（3h / 24 条 / 最多 4 条）、群成员相关性守卫、跨窗口连续性（120 分钟 / 6 条；群→私聊、私聊→群、群→群；排除群列表）。

### 5.2 总结与断言
- 触发：`summary_min_events=8` 或 `summary_trigger_interval_minutes=30`；每批最多 40 条事件、输入 6000 字、摘要 1200 字、证据 12 条。
- 群聊合并窗口（静默 180s / 最长 600s）、话题分段。
- 可靠性：重试 3 次、退避 60s、每会话每小时最多 24 次、并发 1、每日调用/Token 上限、失败熔断 5 次、隔离自动重试（7 天 / 10 次）、worthiness 门控、自身体验（200 字）、自动 drain（10 分钟 / 5 会话）。
- 断言层：每批最多 6 条「关于这个人什么是真的」，与摘要并列存储。
- 承诺/约定 → `open_loops`（带 `due_at`）。

### 5.3 检索
- 模式 `auto`：embedding（provider、权重 0.55、top_k 32、阈值 0.3、超时 2s）+ 关键词（FTS5/中文 bigram）混合；可选 rerank（候选 32、超时 2s）；MMR 去冗余 0.35；内容去重 0.85；作用域加成 0.2；关键词回退最少 80 候选；延迟预算；模糊纠错；时间推理 LLM 回退（默认关）；多轮窗口。
- recall gate（`auto`，超时 1.2s）：先判断本轮是否值得召回。
- 降级：无 embedding provider → 纯关键词；embedding/rerank 失败冷却后回退；永不阻塞回复。

### 5.4 注入
- `top_k=8`、总 4000 字、单条 240 字、原始事件开关、时间聚合 3600 字、语气抽象、空召回提示、拟人化新鲜度（180 天内鲜明 / 540 天内模糊 / 最多 2 条模糊印象 160 字）、无召回提示、注入日志。
- 分槽顺序：核心记忆（稳定）→ 人物卡 → 相关记忆 → 未完成话题 → 最近事件；每槽独立预算（由 `inject.*_block_tokens` 控制）。
- 核心记忆冻结：会话内冻结快照（`core_session_freeze_idle_seconds=1800`），变更才追加 delta，保前缀缓存。
- 作用域：私聊/群聊召回开关、群公开信息可用于私聊、自我时间线全场景、ACL 规则、隐藏待审。

### 5.5 核心记忆 / 人物卡 / 画像
- 核心记忆：最多 12 块 / 1200 字、auto distill（最多 6 块、salience ≥0.45）、LLM 管理（explicit_only）、consolidator（默认关，间隔/回看 48h）、内容过滤。
- 人物卡：420 字 / 6 条 / 单条 90 字、印记永久、权重、吸收、群常客（12 人）。
- 画像：独立证据 ≥2、每日成功 3 / 尝试 6、更新窗口 3–5 点、使用置信度 0.75、推断新鲜度 90 天。

### 5.6 维护
- 衰减（90 天后 / 闲置 45 天 / 阈值 65% / 重要度 74% / 下限 25% / 可无摘要归档 / 摘要 900 字 / 扫描 2000 / 每 24h）、强化热衰减（半衰期 30 天）。
- 备份（每日、保留 7 天、上限 512MB）、保留期（原始事件 30 天、已总结时间线 30 天、注入日志 14 天）、WAL checkpoint（1800s）。
- 审计日志（删除/修改可回滚）、`/companion memory forget` 软删+审计。

### 5.7 工具与导入
- LLM 工具：`remember`、`recall`、`notes`、`people`、`reconstruction`（默认关）、`allow_group_remember`（默认关）。
- 历史导入：AstrBot 会话历史导入（仅私聊、最大会话数、起始天数）。

## 6. 主动消息系统

### 6.1 触发与候选
- 心跳：`heartbeat_min_minutes=6`、`heartbeat_max_minutes=18`；tick 每 10 分钟检查；`urge_refill_hours=1.0`、`recent_talk_minutes`、`activity_level=42`。
- 候选类型：`greet`（早安/午间/晚安窗口）、`followup`（话没说完）、`continue`（自己说完对方没声）、`cue_followup`（约定到点）、`impulse`（没事想找你）、`loop`（回访）、`closer`（没人回收尾）、`promise_due`、`intimacy`（好感 ≥70 且 libido 涨）、`open_loop`、`share`（分享日常）、`check_in`（关心情绪）。
- 规划与裁决：`planning_enabled`（先规划再写）、`intent_layer`（16 意图裁决）、`llm_gate`（先让模型判断该不该发）、`remedy_retry`（被拦后带原因重写，最多 2 次）。

### 6.2 节奏与预算
- 间隔：`min_gap_minutes=20`（按关系档缩放）、`hard_gap_minutes=5`（不可豁免）、`max_gap_minutes=1440`、抖动 0.5–3.0、`user_cooldown_minutes=15`。
- 预算：`hourly_sends_cap=16`、`daily_sends_cap=30`、`max_sends_per_round=4`、`batch_send_concurrency=3`；特别关心：`special_care_gap_minutes=20`、`special_care_daily_cap=15`、`special_care_hourly_cap=6`、`special_care_ignore_quiet`、自动认定（好感 55 / 100 轮 / 60 条）。
- 节奏自适应：`weekend_boost`、`adaptive_reply_rate`（2h 窗口）、`silent_giveup_days`（连续不回到点降频）、`no_reply_streak` 冷却、`closer_after_hours=3`、`closing_guard`（默认关）。
- 安静：`quiet_start=23`、`quiet_end=7`（与夜间窗口并集）、`respect_user_rhythm`（按对方作息挑时间）。

### 6.3 生成与发送
- 模式：`generate_mode` = `wake`（默认，`wake_main_agent` 全管道、禁流式、自动发送、自动写历史；cue 去污染 `strip`/`inworld`/`keep`）/ `direct`（`provider.text_chat` + `context.send_message` + 手动写历史）/ `simulated`（模型读模拟用户上下文后正常回复，`simulated_message_enabled`）。
- 长度：`max_message_length=120`、`max_output_tokens_enabled`、`allow_burst` 分段（最多 4 段、间隔 1.2–4s、26 字以上自动断句）。
- 发送前校验：长度、去重（近 5 条相似度 ≥0.72）、模板句黑名单、意图泄露、括号平衡、证据/活动一致性、与最后一条重复；失败重写或放弃。
- 投递：账本（pending→delivered/failed/unknown）、`unknown` 不重试、失败熔断（3 次→30min，指数到 2h）、平台跳过（WebChat）、`persist_proactive_history`、`store_message_text`（私聊/群聊分开）、`history_ingest`（导入历史仅私聊）。
- 写回：`events(kind=proactive)`、记忆抽取入队、`last_proactive_at`、`proactive_budget`、冷却。
- 记录：`context_inject_count=8`（上下文带几条对方发言）、`topic_memory_count=8`（记住多少话题）。

### 6.4 群聊主动
- 模式：`group_flow_enabled`（说过话后关注 8 分钟、最小间隔 90s、自己说完静 120s、窗口最多 3 次、每小时 6 次、连续被忽略 2 次退出）、`group_air_enabled`（读空气走正常回复链路，插话间隔 60s）、`group_interject_others`、`group_mention_member`。
- 冷场/起话头：`group_icebreak_enabled`（群安静 1h 算冷场、每群每日 2 次）、`group_topic_enabled`（同群 2.5h 间隔、每日 1 次、最多 2 段）、`group_silence_followup`（10 分钟）、`group_daily_total_cap`。
- 错峰/去重：`group_proactive_gap_seconds`、`group_cross_bot_gap_seconds=120`、`group_event_dedup_hours=12`、`group_topic_dedup_hours=6`、`group_targets`（角色绑定）、`group_message_retention_days=30`。
- 收口：`group_closeout`（窗口 300s、阈值 3、冷却 900s）；参考库（30 条样本、引用 8 条）。

### 6.5 诊断
- `/companion why`：上次主动消息为何发/没发（原因码+中文解释+各闸门结果）。
- `/companion status`、`/companion proactive preview`（不发送不扣额度）、`/companion proactive trigger`（真发）、`/companion self-check`（配置/DB/模型/平台/权限）、`/companion proactive off`（暂停，持久化）。

## 7. 注入与 KV 缓存策略

| 类型 | 位置 | 频率 | 内容 |
|---|---|---|---|
| 稳定块 | `req.system_prompt`（追加，hash 变化才改） | 极少 | 角色卡、回复规则、核心记忆快照、稳定人物卡 |
| 动态块 | `req.extra_user_content_parts`（temp part，追加在用户消息末尾） | 每轮 | 时间/作息、情绪/精力/社交能量、关系阶段、当前在做的事、穿搭、心事、相关记忆、未完成话题、最近事件、证据卡 |

- 预算：`inject_token_budget=3500`；分块上限（状态 200 / 关系 150 / 核心记忆 600 / 相关记忆 800 / 未完成 200 / 最近事件 300），超预算按「状态 > 相关记忆 > 核心记忆 > 未完成 > 最近事件 > 关系」裁剪。
- 不改 `req.contexts`；不改 `req.prompt`（wake 去污染除外）；不写历史。
- 注入风格：事实陈述、短句；不暴露内部字段/分数/id；不写硬指令；每块 fail-open。
- 核心记忆冻结 + 稳定块 hash 检测，保证 DeepSeek 前缀缓存不被每轮破坏。

## 8. 配置项设计

### 8.1 合并原则
1. **同类只留一份**：模型 provider/fallback/超时/重试/预算合并到「基础与模型」；时间/时区合并为 `timezone`；作用域合并为 `scope_mode` + 各模块开关。
2. **按「语义」保留，按「实现」删除**：删除内部调优项（向量精度、缓存 TTL、backfill 批量、候选上限、drain 轮数、provider 冷却等），保留影响行为与成本的项。
3. **旧兼容项删除**：humanoid 的 `schedule_refresh_minutes` / `schedule_change_chance` 等标注「兼容旧配置」的项。
4. **默认值开箱即用**：所有项都有默认值；常用约 90 项，其余放「高级」分组（面板折叠）。
5. **预算/上限统一命名**：`*_cap`（每小时/每日/每轮）、`*_budget`（token/调用）、`*_minutes`、`*_seconds`、`*_hours`、`*_days`。
6. **单角色为主、多角色可扩展**：`role_bindings` 保留多角色能力；`care_policy`、`tier_override` 等单角色无意义的项删除。

### 8.2 合并对照表（重复项 → 合并后）

| 重复项（来源） | 合并为 |
|---|---|
| schedule/mood/jargon/summary 的 provider、fallback、timeout、retry、cooldown（humanoid 7 + memory 6 + proactive 2） | `base.llm_provider_id` / `llm_fallback_provider_id` / `llm_timeout_seconds` / `llm_max_retries` / `llm_daily_call_budget`；按子系统可覆盖：`life_llm_provider_id`、`memory_llm_provider_id`、`proactive_llm_provider_id`；embedding/rerank 单独 `embedding_provider_id` / `rerank_provider_id` |
| `timezone_city`、`timezone_offset`、`quiet_clock`、`use_core_clock` | `base.timezone`（IANA）+ `base.city` |
| `quiet_start/end`、`night_start/end`、`night_mode`、`quiet_use_core_night`、`schedule_follow_night_window` | `life.night_*` 统一夜间窗口；主动消息安静时段 = `quiet_*` 与夜间窗口并集 |
| `environment_mode`、`allow_private_chat/allow_group_chat/private_only/group_only`、`scope_control` 6 项 | `base.scope_mode`（both/private/group）+ `proactive.allow_private_chat/allow_group_chat` + `memory.visibility` |
| `initial_affection`（lili 65 / humanoid 55）、`mood_initial_*` | `persona.initial_*`（affection 65、libido 34、aggression 28、trust 30、energy 80、social_energy 100） |
| `admin_qq`、`master_qq` | `base.admin_ids`（命令权限）+ `persona.master_ids`（角色关系） |
| `energy_threshold`、`social_energy_threshold`、`gate_energy_floor` | `proactive.gate_energy_floor`（主动闸门）+ `life.energy` / `life.social_energy` 参数 |
| `inject_token_budget`(3500)、`memory_injection.max_chars`(4000)、`INJECT_MAX_CHARS`、`max_item_chars` | `inject.inject_token_budget` + `inject.*_block_tokens` + `memory.inject_max_chars` / `inject_max_item_chars` |
| 总结触发 `min_events` / `trigger_event_count` / `trigger_interval_minutes` / `max_events_per_summary` / coalesce 6 项 | `summary_min_events` / `summary_trigger_interval_minutes` / `summary_max_events_per_summary` / `summary_coalesce_quiet_seconds` / `summary_coalesce_max_wait_seconds` |
| 存储 `store_message_text`、`group_store_message_text`、`capture_user/bot`、`group_message_retention_days`、`source_retention_days` | `memory.capture_*` + `proactive.store_message_text` / `group_store_message_text` + `group_message_retention_days` |
| 调试 `debug`、`debug_mode`、`mood_log_enabled`、`debug_log_*` | `base.debug` + `bridge.log_*` + `inject.injection_debug_*` |
| 备份/保留 `backup_*`、`retention_*`、`mood_data_retention_days`、`user_retention_days`、`stale_user_retention_days` | `memory.maintenance.*` + `base.data_retention_days` |
| 输入状态（humanoid 5 项 + proactive 3 项） | `life.input_state_*` 5 项 |
| 特殊关心 3 组（special_care 名单/定向/自动） | `proactive.special_care_*` 11 项 |

**删除项（附理由）**
- humanoid：`schedule_refresh_minutes`、`schedule_change_chance`（旧兼容）；`schedule_provider_name`、`schedule_fallback_provider_name`、`schedule_allow_global_fallback`、`schedule_retry_interval_seconds`、`schedule_llm_timeout_seconds`、`schedule_generation_max_attempts`、`schedule_provider_cooldown_minutes`、`schedule_persona_max_chars`（并入模型/注入）；`mood_provider_name`、`mood_provider_cooldown_minutes`、`mood_update_timeout`（并入模型）；`jargon_provider_name`、`jargon_fallback_provider_name`、`jargon_allow_global_fallback`、`jargon_llm_timeout_seconds`（并入模型）。
- memory：向量内部调优（`vector_precision`、`vector_snapshot_cache_mb`、`startup_vector_warmup_enabled`、`query_vector_cache_ttl_seconds`、`embedding_backfill_*` 3 项、`materialize_candidate_limit`、`fts_candidate_limit`、`current_window_candidate_limit`、`embedding_candidate_limit`、`embedding_index_pending`、`csls_hubness_enabled`、`anchor_floor_enabled`、`source_surface_*` 3 项、`rerank/embedding_failure_cooldown_*` 4 项、`short_message_embedding_cache_ttl_seconds`）；总结内部（`recovery_*` 3 项、`auto_drain_*` 3 项、`thinking_mode`、`private/group provider` 拆分、`enable_style_repair`、`max_total_attempts_per_run`、`run_total_budget_seconds`、`max_transient_retries`、`quarantine_max_auto_requeues`、`candidate_valid_days`、`structured_output_mode`、`group_coalesce_*` 单独项）；捕获内部（`proposal_mode`、`write_gate_engine`、`write_gate_async_timeout_seconds`、`hybrid_demote_regex_to_candidate`、`source_surfaces`）；维护内部（`backup_before_import`、`sleep_backup_enabled`、`pending_review_max_age_days`、`retention_raw_event_limit`、`retention_tombstone_days`、`prune_archived_knowledge_edges_enabled`、`retention_cleanup_limit`、`auto_schedule_enabled`、`auto_startup_delay_seconds`、`wal_checkpoint_enabled`、`wal_checkpoint_min_bytes`、`decay_max_candidates/groups/min_items/max_items/summary_input_chars/timeout/include_bot_self/include_tool_memories`、`gradual/fade_ratio/interval`）；画像 `daily_dispatch_enabled`、`portrait_allow_owner_sensitivity_override`；`scope_control` 拓扑 2 项；`external_api` 7→4；`atlas`/`appearance` → 面板；`livingmemory_migration` → 命令；`source_semantic` 13 → 可选 3；`memory_reconstruction` 8 → 工具 2；`knowledge_graph` 4 → 3；`historical_chat_import` 14 → 4；`startup`/`identity`/`performance` 删除。
- proactive：`mode`、`private_only`、`group_only`（并入 scope）；`proactive_provider_ids`（并入 base）；`timezone_offset`、`quiet_clock`、`use_core_clock`、`quiet_use_core_night`（并入 timezone/night）；`care_policy`、`tier_override`（单角色）；`max_sends_per_round` 保留；`simulated_message_enabled` 保留。
- lili_state：`inject_conversation_context`、`conversation_context_entries`、`user_msg_max_chars`、`user_msg_store_mode`、`bot_thought_mode`、`save_bot_state_to_history`、`save_conversation_log`、`max_history_count`、`history_timeout_seconds`、`thinking_mode`（AstrBot 历史/配置已覆盖；新 DB 模型替代）。

### 8.3 配置分组清单（键: 默认值）

> 说明：`[]` 空列表、`""` 空字符串、`true/false` 布尔；标注「高级」的项可在面板折叠显示。常用项约 90 个（带 ★）。

#### A. 基础与模型（base，20 项）
```
★ enabled: true                      # 总开关
★ scope_mode: "both"                 # both / private / group（合并 environment_mode 与各 allow_*）
★ timezone: "Asia/Shanghai"          # 统一时区（合并 timezone_city/timezone_offset/quiet_clock/use_core_clock）
★ city: "河源"                        # 所在城市（天气/作息）
★ admin_ids: []                      # 管理员 QQ（命令权限）
  role_bindings: ""                  # 角色-QQ 绑定（多角色）
  auto_nickname: true                # 自动认定称呼
  auto_identify_user: false          # 自动识别用户
★ data_retention_days: 30            # 用户数据保留（合并 user_retention/stale_user/mood_data）
★ debug: false
★ llm_provider_id: ""                # 后台任务模型（空=当前会话模型）
  llm_fallback_provider_id: ""
  life_llm_provider_id: ""           # 日程/情绪等生活任务覆盖
  memory_llm_provider_id: ""         # 记忆总结覆盖
  proactive_llm_provider_id: ""      # 主动消息覆盖
★ embedding_provider_id: ""          # 空=用宿主默认/禁用 embedding
★ rerank_provider_id: ""
★ llm_timeout_seconds: 60
★ llm_max_retries: 2
★ llm_daily_call_budget: 500
```

#### B. 角色与人设（persona，61 项）
```
★ bot_name: "莉莉"
★ persona_core / persona_personality / persona_interests / persona_oral_habits / persona_taboos
★ persona_background / persona_style_extra
  persona_emotion_rules / persona_time_rules / persona_interaction_styles / persona_memory_rules
★ reply_rules
★ allow_erotic_content: true
★ enable_lewdness: true
  lewd_strong_keywords / lewd_weak_keywords / lewd_weak_keyword_min: 3 / lewd_weak_min_chars: 10 / lewd_long_reply_chars: 100
★ enable_affection: true
★ initial_affection: 65 / initial_trust: 30 / initial_libido: 34 / initial_aggression: 28 / initial_energy: 80 / initial_social_energy: 100 / initial_lewdness: 20 / initial_depravity: 0
★ friend_list / neighbor_classmate_list / enemy_list / nemesis_list / unrestricted_list
★ master_enabled: false / master_ids: [] / master_title: "主人"
  master_impersonation_guard: true / master_deny_claim: true / master_answer_question: true
  master_alias_enable: false / master_alias_pool: [] / master_absence_enable: true / master_absence_days: 3 / master_anniversary_enable: true
  master_password_enable: false / master_password_word: "" / master_password_note: ""
  master_defend_enable: false / master_defend_probability: 0.1 / master_defend_cooldown_minutes: 30 / master_mention_in_group: true
★ enable_chat_awareness: true
★ jargon_enabled: true / jargon_min_occurrences: 4 / jargon_min_users: 2 / jargon_max_inject: 3 / jargon_daily_limit: 6
★ style_learning_enabled: true / style_max_inject: 5
★ reply_echo_enabled: true
```
（persona_* 与 reply_rules 为长文本字段，默认沿用 lili_state 当前配置，迁移后直接带入。）

#### C. 生活与状态（life，90 项）
```
★ life_enabled: true
# 日程
★ schedule_enabled: true / schedule_use_persona: true / schedule_free_planning: true / schedule_prompt_extra: "劳逸结合，有动有静，节奏均衡。"
  schedule_min_interval_minutes: 30 / schedule_max_interval_minutes: 60 / schedule_max_slots: 96 / schedule_continue_minutes: 45
  schedule_event_ttl_minutes: 30 / schedule_interrupt_ttl_minutes: 60 / schedule_interrupt_quiet_minutes: 45 / schedule_interrupt_cooldown_minutes: 60 / schedule_interrupt_on_call: true / schedule_time_granularity: "flexible"
# 夜间/睡眠
★ night_mode_enabled: true / night_start_hour: 23 / night_end_hour: 6 / sleep_need_hours: 8 / max_sleep_hours: 0 / night_deep_sleep_ratio: 0.5 / show_sleep_window: true
# 天气
  weather_enabled: true / weather_api_key: "" / weather_location: "" / weather_refresh_minutes: 60 / weather_proxy: "" / weather_affects_body: true
# 精力
★ max_energy: 100 / energy_decay_rate: 0.5 / energy_natural_recovery: true / energy_natural_recovery_per_minute: 0.15 / energy_consumption_per_msg: 0.04 / energy_recovery_phase_multipliers: [0.5,1,1.6,1.9,2,1.1,0.9,0.7]
# 社交能量
★ social_energy_enabled: true / social_energy_consumption_per_msg: 0.1 / social_energy_recovery_per_minute: 3 / social_energy_reset_hour: 0 / social_energy_recovery_interval_seconds: 60
# 身体
★ soma_enabled: true / meal_interval_hours: 4.5 / sitting_discomfort_minutes: 90 / enable_cycle: true / cycle_length: 28 / cycle_description_style: "default"
# 情绪
★ mood_enabled: true / mood_sensitivity: 60 / mood_use_llm_for_delta: true / mood_llm_interval_messages: 4 / mood_group_llm_interval_messages: 20 / mood_llm_batch_max: 10 / mood_llm_message_chars: 300 / mood_affection_delta_cap: 2 / mood_negative_streak_required: 2 / mood_negative_softening: true / mood_recovery_bonus: true / mood_decay_hours: 6 / mood_tag_enabled: true / mood_enabled_in_group: false / mood_log_enabled: true / mood_log_max_entries: 28
# 冷却期
★ cooling_enabled: true / cooling_affection: 10 / cooling_minutes: 15 / cooling_no_proactive_days: 3
# 心理层
★ mind_runtime_enabled: true / psyche_rumination_threshold: 0.55 / psyche_inject_max_lines: 2 / psyche_min_interval_seconds: 180 / psyche_daily_cap: 40
★ self_model_enabled: true / self_inject_self_lines: 1 / self_inject_goal_lines: 1 / self_reflect_interval_seconds: 1800 / self_reflect_daily_cap: 6 / self_promote_min_evidence: 3 / self_promote_min_days: 3 / goals_max_active: 5 / experience_max_lines: 4000 / decisions_max_items: 120
# 当前在做的事
  process_min_duration: 20 / process_max_duration: 180 / process_history_limit: 20 / last_interaction_threshold_minutes: 1 / last_interaction_mode: "with_last_msg"
# 穿搭
★ outfit_enabled: true / outfit_preset: "" / outfit_scene_variation: true
# 输入状态
★ input_state_enabled: true / input_state_interval_seconds: 0.5 / input_state_timeout_seconds: 120 / input_state_min_interval_seconds: 0.3 / input_state_max_frames: 60
# 兄弟 bot
  sibling_window_seconds: 600 / sibling_max_turns: 3
```

#### D. 记忆（memory，约 145 项）
```
# 捕获
★ memory_enabled: true / capture_user_messages: true / capture_bot_responses: true / capture_min_chars: 2
★ capture_private_enabled: true / capture_group_enabled: true / capture_group_mode: "auto" / capture_group_keywords: ""
★ extract_stable_facts: true / record_relationship_edges: true / relax_mention_policy: false / source_retention_days: 7
# 守卫
★ low_information_guard_enabled: true / low_information_gap_minutes: 20 / suppress_memory_on_low_information: false
★ topic_shift_guard_enabled: true / topic_shift_guard_recent_events: 6 / suppress_memory_on_topic_shift: false
★ recent_fact_guard_enabled: true / recent_fact_guard_hours: 3 / recent_fact_guard_event_limit: 24 / recent_fact_guard_max_items: 4
  group_actor_relevance_guard_enabled: true / cross_window_recent_continuity_enabled: true / cross_window_recent_minutes: 120 / cross_window_recent_event_limit: 6 / cross_window_group_to_private_enabled: true / cross_window_private_to_group_enabled: true / cross_window_group_to_group_enabled: true / cross_window_excluded_groups: ""
# 总结
★ summary_enabled: true / summary_min_events: 8 / summary_trigger_interval_minutes: 30 / summary_max_events_per_summary: 40
  summary_max_input_chars: 6000 / summary_max_summary_chars: 1200 / summary_evidence_events: 12
  summary_coalesce_quiet_seconds: 0 / summary_coalesce_max_wait_seconds: 600
  summary_max_retries: 3 / summary_retry_backoff_seconds: 60 / summary_max_calls_per_session_hour: 24 / summary_max_concurrent_calls: 1
  summary_daily_max_calls: 0 / summary_daily_max_tokens: 0 / summary_failure_circuit_threshold: 5 / summary_quarantine_auto_retry_days: 7
  summary_worthiness_gate_enabled: true / summary_self_experience_enabled: true / summary_self_experience_max_chars: 200 / summary_topic_segmentation_enabled: true / summary_auto_drain_enabled: true
# 断言
★ assertions_enabled: true / assertions_max_per_batch: 6
# 检索
★ retrieval_enabled: true / retrieval_mode: "auto" / retrieval_top_k: 8 / retrieval_max_chars: 4000 / retrieval_max_item_chars: 240
★ retrieval_embedding_enabled: true / retrieval_embedding_weight: 0.55 / retrieval_embedding_top_k: 32 / retrieval_embedding_score_threshold: 0.3 / retrieval_embedding_timeout_ms: 2000
  retrieval_rerank_enabled: true / retrieval_rerank_candidate_limit: 32 / retrieval_rerank_timeout_ms: 2000
  retrieval_mmr_redundancy_weight: 0.35 / retrieval_dedupe_content_ratio: 0.85 / retrieval_scope_bonus_scale: 0.2 / retrieval_keyword_fallback_min_fts_candidates: 80 / retrieval_recall_latency_budget_ms: 0 / retrieval_fuzzy_correction_enabled: true / retrieval_temporal_llm_fallback_enabled: false
  recall_gate_mode: "auto" / recall_gate_timeout_seconds: 1.2
# 核心记忆
★ core_memory_enabled: true / core_max_blocks: 12 / core_max_chars: 1200 / core_max_block_chars: 0 / core_auto_distill_enabled: true / core_auto_distill_max_blocks: 6 / core_auto_distill_min_salience: 0.45
  core_llm_management_enabled: true / core_llm_management_mode: "explicit_only" / core_include_updated_date: false / core_session_freeze_idle_seconds: 1800 / core_consolidator_enabled: false / core_consolidator_interval_minutes: 0 / core_consolidator_lookback_hours: 48 / core_content_filter_patterns: ""
# 人物卡
★ persona_memory_enabled: true / persona_memory_max_chars: 420 / persona_memory_max_items: 6 / persona_memory_max_item_chars: 90 / persona_imprint_keep_forever: true / persona_weight_enabled: true / persona_absorb_enabled: true / group_regulars_enabled: true / group_regulars_limit: 12
# 注入
★ memory_injection_enabled: true / inject_top_k: 8 / inject_max_chars: 4000 / inject_max_item_chars: 240 / inject_include_raw_events: false / inject_temporal_aggregate_max_chars: 3600 / inject_tone_abstraction_enabled: true / inject_empty_recall_notice: false / injection_logs_enabled: true
★ humanization_enabled: true / vivid_full_days: 180 / vivid_fuzzy_days: 540 / fuzzy_impression_max_items: 2 / no_recall_hint_enabled: true
# 维护
★ decay_enabled: true / decay_after_days: 90 / decay_idle_days: 45 / decay_score_threshold_percent: 65 / decay_max_importance_percent: 74 / decay_fade_floor_percent: 25 / decay_archive_without_summary: true / decay_summary_chars: 900 / decay_scan_limit: 2000 / decay_interval_hours: 24
★ backup_enabled: true / backup_retention_days: 7 / backup_max_total_mb: 512
  retention_raw_event_days: 30 / retention_summarized_timeline_days: 30 / retention_injection_log_days: 14 / wal_checkpoint_interval_seconds: 1800
  reinforcement_heat_decay_enabled: true / reinforcement_heat_half_life_days: 30
# 可见性
★ private_recall_enabled: true / group_recall_enabled: true / allow_group_public_in_private: true / allow_self_timeline_everywhere: true / enable_acl_rules: true / hide_pending_review: true
# 工具
★ memory_tools_enabled: true / tool_remember_enabled: true / tool_recall_enabled: true / tool_notes_enabled: true / tool_people_enabled: true / tool_reconstruction_enabled: false / allow_group_remember: false
# 画像
★ portrait_enabled: true / portrait_min_evidence: 2 / portrait_daily_success_limit: 3 / portrait_daily_attempt_limit: 6 / portrait_update_window_start_hour: 3 / portrait_update_window_end_hour: 5 / portrait_usage_min_confidence: 0.75 / portrait_inferred_freshness_days: 90
# 历史导入
★ history_import_enabled: true / history_import_private_only: true / history_import_max_sessions: 0
# 知识图谱（可选）
  knowledge_graph_enabled: false / knowledge_graph_max_nodes: 200 / knowledge_graph_inject_limit: 3
```

#### E. 主动消息（proactive，约 115 项）
```
# 开关
★ proactive_enabled: true / allow_private_chat: true / allow_group_chat: true / group_proactive_enabled: false
# 节奏
★ activity_level: 42 / heartbeat_min_minutes: 6 / heartbeat_max_minutes: 18 / urge_refill_hours: 1.0 / recent_talk_minutes: 0
★ min_gap_minutes: 20 / hard_gap_minutes: 5 / max_gap_minutes: 1440 / gap_jitter_low: 0.5 / gap_jitter_high: 3.0
★ hourly_sends_cap: 16 / daily_sends_cap: 30 / user_cooldown_minutes: 15 / max_sends_per_round: 4 / batch_send_concurrency: 3
★ weekend_boost: true / adaptive_reply_rate: true / reply_window_hours: 2 / silent_giveup_days: 0
# 安静
★ quiet_start: 23 / quiet_end: 7 / respect_user_rhythm: false
# 问候
★ greeting_enabled: true / greeting_morning_start: 7 / greeting_morning_end: 11 / greeting_midday_start: 12 / greeting_midday_end: 14 / greeting_night_start: 21 / greeting_night_end: 24
# 追话/接话
★ followup_enabled: true / probe_after_minutes: 3 / followup_after_minutes: 5 / followup_max_minutes: 180 / followup_cooldown_minutes: 20
★ continue_enabled: true / continue_after_minutes: 2 / continue_window_hours: 12
# 由头/冲动/回访/收尾
★ cue_followup: true / impulse_enabled: true / impulse_daily_max: 2 / impulse_cooldown_minutes: 180
★ loop_enabled: true / loop_min_hours: 2.0 / loop_max_hours: 20.0 / closer_enabled: true / closer_after_hours: 3
  closing_guard_enabled: false / closing_guard_window_seconds: 1800 / closing_guard_prompt_enabled: false
# 特别关心
★ special_care_enabled: true / special_care_uids: [] / special_care_targets: [] / special_care_auto: true / special_care_min_affection: 55 / special_care_min_turns: 100 / special_care_min_messages: 60 / special_care_gap_minutes: 20 / special_care_daily_cap: 15 / special_care_hourly_cap: 6 / special_care_ignore_quiet: false
# 亲密
★ intimacy_affection_min: 70 / intimacy_libido_rise: 6.0 / intimacy_cooldown_hours: 24
# 决策
★ planning_enabled: true / intent_layer: true / llm_gate: true / gate_energy_floor: 10 / skip_cooldown_minutes: 5 / remedy_retry_enabled: true / remedy_retry_attempts: 2 / anchor_repeat_cooldown_hours: 2.0
# 生成
★ generate_mode: "wake" / simulated_message_enabled: false / strict_proactive_provider: false / max_output_tokens_enabled: true / max_message_length: 120 / allow_burst: true / part_interval_min_seconds: 1.2 / part_interval_max_seconds: 4.0 / wake_history_mode: "strip"
# 记录
★ persist_proactive_history: true / store_message_text: true / group_store_message_text: true / history_ingest: true / history_private_only: true / context_inject_count: 8 / topic_memory_count: 8
# 群聊
  group_flow_enabled: true / group_air_enabled: true / group_air_gap_seconds: 60 / group_interject_others: true / group_mention_member: false
  flow_window_minutes: 8 / flow_min_gap_seconds: 90 / flow_hold_seconds: 120 / flow_max_replies_per_window: 3 / flow_hourly_cap: 6 / flow_ignored_exit: 2
  group_silence_followup_enabled: true / group_silence_followup_after_minutes: 10 / group_icebreak_enabled: true / group_idle_hours: 1.0 / icebreak_daily_cap: 2
  group_topic_enabled: true / group_topic_gap_hours: 2.5 / group_topic_daily_cap: 1 / group_topic_max_segments: 2 / group_daily_total_cap: 0 / group_targets: []
  group_proactive_gap_seconds: 0 / group_cross_bot_gap_seconds: 120 / group_event_dedup_hours: 12.0 / group_topic_dedup_hours: 6.0 / group_message_retention_days: 30
  group_closeout_enabled: true / group_closeout_window_seconds: 300 / group_closeout_threshold: 3 / group_closeout_cooldown_seconds: 900
  group_ref_lib_enabled: true / group_ref_sample_size: 30 / group_ref_prompt_count: 8
# 命令/权限
★ owner_only_commands: true / allowed_trigger_uids: [] / trigger_group_requires_at: true / seed_users: [] / seed_platform: "aiocqhttp"
```

#### F. 注入与编排（inject，17 项）
```
★ inject_enabled: true / inject_token_budget: 3500
★ inject_state_block_tokens: 200 / inject_relationship_block_tokens: 150 / inject_core_memory_block_tokens: 600 / inject_memory_block_tokens: 800 / inject_open_loop_block_tokens: 200 / inject_recent_block_tokens: 300
★ inject_activity_context: "medium" / prompt_blocks_enabled: true / time_projection_enabled: true
  opportunity_evidence_enabled: true / greeting_opportunity_enabled: true
★ system_stable_enabled: true / hook_request_budget_seconds: 0
  injection_debug_log: false / injection_debug_max_chars: 12000
```

#### G. 桥接 / 面板 / 日志（bridge，14 项）
```
★ bridge_enabled: true                # 对外桥接 API（供其他插件调用）
  external_api_enabled: false / external_api_host: "127.0.0.1" / external_api_port: 0 / external_api_token: ""
★ panel_enabled: true / panel_route_prefix: "/astrbot_plugin_humanoid_companion"
  log_injection: false / log_retrieval: false / log_proactive: false / log_life: false
★ why_enabled: true / self_check_enabled: true / migration_backup: true
```

**合计约 20+61+90+145+115+17+14 = 462 项**（含大量默认即可的高级项；常用约 90 项）。相比来源约 740 项，合并/删除约 280 项，删除的全部是重复的模型/时间/作用域/预算项与内部调优项；**功能项没有减少**。

### 8.4 配置实现要求
- `_conf_schema.json` 使用 `type`、`description`、`hint`、`default`，每组用 `═══ 组名 ═══` 分隔；长文本用 `text` 类型。
- 启动时校验：类型、范围、枚举；非法值回退默认并告警（只告警一次）。
- 配置变更热生效（除 DB/模型类），变更写 `meta` 记录版本。
- 支持 `/companion config export|import|reset` 与 `GET/POST /companion/config` 面板接口。
- 提供 3 套预设：`默认`（平衡）、`低打扰`（主动降频、群聊关）、`高活跃`（主动频繁、群聊开）。

## 9. 命令、工具、面板

### 9.1 命令 `/companion`（别名 `/伴侣`）
| 命令 | 作用 |
|---|---|
| `/companion status` | 角色/关系/情绪/精力/日程/记忆/主动消息状态 |
| `/companion why` | 上次主动消息为何发/没发（闸门+原因码） |
| `/companion memory search <q>` / `add <text>` / `forget <id>` / `list` | 记忆管理 |
| `/companion memory core` / `core add <label> <text>` / `core del <id>` | 核心记忆 |
| `/companion persona show` / `persona edit <field> <text>` / `persona reload` | 角色卡 |
| `/companion state` / `state set <field> <value>` | 关系/状态查看与修正 |
| `/companion schedule` / `schedule refresh` | 日程查看/重生成 |
| `/companion proactive on|off|trigger|preview|budget` | 主动消息控制 |
| `/companion group status|on|off` | 群聊行为控制 |
| `/companion import-lili` | 迁移 lili_state 角色卡+状态 |
| `/companion history import` | 导入 AstrBot 历史会话 |
| `/companion export` / `import` / `backup` | 数据导出/导入/备份 |
| `/companion self-check` | 配置/DB/模型/平台/权限自检 |
| `/companion config export|import|reset|preset <name>` | 配置管理 |
| `/companion debug on|off` | 调试日志 |

### 9.2 LLM 工具
- `remember(content, kind, importance)`、`recall(query, top_k)`、`notes`（人物/关系笔记）、`people`（用户画像查询）、`reconstruction`（默认关）。
- `update_relation(delta, reason)`、`add_open_loop(topic, due)`、`resolve_open_loop(id)`（可选，默认关）。

### 9.3 Web 面板（M4）
- 页面：概览（关系/情绪/精力/日程）、记忆（搜索/编辑/核心记忆/人物卡/未完成）、主动消息（账本/why/预算/暂停）、配置（分组表单+常用/高级）、迁移与备份、日志/自检。
- 通过 `context.register_web_api("/astrbot_plugin_humanoid_companion/...", handler, methods, desc)` 注册；未启用面板时只注册 API 不渲染页面。

### 9.4 桥接 API（bridge）
- 对外方法：`get_state(umo)`、`get_memories(umo, query)`、`add_memory(...)`、`get_relation(umo)`、`get_schedule(umo)`、`proactive_pause(umo, reason)`、`on_event(...)`。
- 其他插件可通过 `context.get_plugin_instance("astrbot_plugin_humanoid_companion")` 或事件总线调用；桥接默认开，外部 HTTP 接口默认关。

## 10. 与现有环境集成

### 10.1 插件挂载
- `metadata.yaml`：`name: astrbot_plugin_humanoid_companion`、`astrbot_version: ">=4.30.4"`、`support_platforms: [aiocqhttp]`、无第三方依赖（SQLite 用标准库 `sqlite3` + 线程池；可选 numpy 不强制）。
- 必须把新插件加入实际使用的配置档案 `plugin_set`；否则 hook 静默不跑。
- Hook 优先级：`on_llm_request` -10（在 AstrNa 1000 / lili_state 1 之后）、`on_llm_response` -10、`on_agent_done` -10、`after_message_sent` -10、`event_message_type(ALL)` 1000（观察消息用于捕获）、`llm_tool`。
- 流式兼容：不依赖 `on_decorating_result`；`after_message_sent` 仅用于主动消息（wake 路径会触发）；记忆捕获用 `on_llm_response` + 消息事件。
- 不修改 `req.contexts`、`req.system_prompt`（仅追加稳定块，hash 变化才改）、`req.prompt`（wake 去污染除外）。

### 10.2 与 lili_state 的迁移
- 冲突：两者都注入人设+状态 → 重复。**推荐迁移后停用 lili_state**。
- `/companion import-lili`：
  - 读 `data/config/astrbot_plugin_lili_state_config.json`：`bot_name`、`persona_core/personality/interests/oral_habits/taboos/background/style_extra/emotion_rules/time_rules/interaction_styles/memory_rules`、`reply_rules`、`initial_*`、`friend/neighbor/enemy/nemesis/unrestricted_list`、`lewd_*` → 角色卡与 persona 配置。
  - 读 `data/plugin_data/astrbot_plugin_lili_state` 的状态（affection/lewdness/depravity/emotion）→ `relations`；`conversation_log` 摘要导入 `events`（可选）。
  - 生成迁移报告（导入多少字段/用户/记忆），原数据保留。
- 过渡：可先并存只读（新插件 `enabled=false` 仅记录）→ 确认后切换 → 停用 lili_state。
- AstrBot 人格保持「默认」，避免双重人设。

### 10.3 与其他插件
- AstrNa（1000，全 hook）：先跑；本插件在其后注入。
- reply_dedupe（-100，on_decorating_result，dry_run=true）：互不干扰；本插件自己做去重。
- context_slim：仅改上下文裁剪；本插件不改 `req.contexts`。
- dsh_bridge / nte / meme_manager：无冲突。
- 主动消息与 AstrNa 的 @/戳一戳等行为：本插件只发文本，不触发命令。

### 10.4 数据与运维
- 数据目录：`data/plugin_data/astrbot_plugin_humanoid_companion/`（`companion.db`、`backups/`、`exports/`）。
- 备份：每日自动 + `/companion backup`；保留 7 天/512MB；恢复命令。
- 迁移：`migrations/` 按 `schema_version` 顺序执行；升级前自动备份。
- 回滚：停用新插件、恢复 lili_state 即可；新插件数据独立。

## 11. 里程碑与工作量（预估）

| 阶段 | 内容 | 预估 | 验收 |
|---|---|---|---|
| M0 | 方案确认（当前） | 0 | 用户确认决策点 |
| M1 | 基础框架（DB/配置/时钟/模型封装）+ 角色卡 + 关系/状态 + 情绪/精力/社交能量/身体 + 日程 + 心理层 + 注入 + 命令/自检 + lili_state 迁移 | 6–8k 行 + 测试 | 默认配置即可对话；状态/日程/注入生效；历史不污染；可停用 lili_state |
| M2 | 记忆全量：捕获/守卫/总结/断言/检索/注入/核心记忆/人物卡/画像/未完成/维护/工具/导入 —— **✅ 已实现（1.0.0-beta.2，见 docs/M2_MEMORY.md）** | 7–9k 行 + 测试 | 记忆可写/召回/遗忘；embedding 可降级；每轮 hook 不阻塞；24h 稳定 |
| M3 | 主动消息：心跳/urge/候选/规划/裁决/闸门/生成/校验/投递/群聊行为/诊断 —— **✅ 已实现（1.0.0-beta.3，见 docs/M3_PROACTIVE.md）** | 6–8k 行 + 测试 | 按闸门触发、不重复、重启不重置、失败熔断、可暂停、`/why` 可读 |
| M4 | 面板/Web API/桥接/导出导入/预设/文档/完整测试与真机验证 —— **✅ 已实现（1.0.0-beta.4，见 docs/M4_PANEL_BRIDGE.md）** | 3–4k 行 | 面板可用；导入导出可回滚；真机私聊+测试群 24h 观察通过 |

合计约 **22–29k 行**（含测试），其中纯功能代码约 15–19k 行。

## 12. 风险与验证清单

- [ ] 流式回复不触发 `after_message_sent`/`on_decorating_result` → 记忆捕获走 `on_llm_response`；主动消息走 wake（禁流式，会触发 `after_message_sent`）。
- [ ] wake cue 污染历史 → 实机验证 `wake_history_mode=strip`；异常时切 `direct`。
- [ ] `plugin_set` 白名单：必须把新插件加入实际使用的配置档案。
- [ ] hook 优先级与 AstrNa/reply_dedupe/context_slim 的交互；每个 hook 设超时/预算。
- [ ] 记忆/总结/画像 LLM 成本：批量 + 上限 + 预算 + 熔断 + 可关；全部异步不阻塞。
- [ ] embedding/rerank provider 不可用：自动降级关键词；启动自检提示。
- [ ] 群聊复杂度：默认关闭群主动；群记忆按作用域；跨群/跨 bot 错峰。
- [ ] 配置面大：默认值 + 常用/高级分级 + 预设 + 校验 + 文档；非法值 fail-safe。
- [ ] 数据安全：软删+审计+备份+导出；`/forget` 生效；DB 损坏自动重建。
- [ ] 时区/安静时段跨天；本地日预算按 `base.timezone`。
- [ ] 平台兼容：WebChat 不发主动；`qq_official` 的 `send_message` 不可用（wake 走适配器，direct 需检查）。
- [ ] 性能：每轮 `on_llm_request` < 100ms（检索异步/缓存）；SQLite WAL 单写队列。
- [ ] 测试：单元（闸门/打分/时间/去重/衰减）、mock provider 集成、真机 24h、缓存命中对比。

## 13. 待确认决策（推荐已标注）

1. **插件名**：推荐 `astrbot_plugin_humanoid_companion`（显示名「拟人陪伴」）；备选 `astrbot_plugin_companion`。
2. **是否替换 lili_state**：推荐迁移后停用（避免双重注入）。
3. **主动消息生成方式**：推荐 `wake_main_agent`（全管道、历史一致、自动发送）；`direct` 作为配置可切。
4. **记忆总结**：推荐「规则即时 + 批量总结（8 条/30 分钟）」；配置可调；保留每条抽取开关（成本高，默认关）。
5. **NSFW/淫乱度/恶堕**：推荐保留为可开关模块，默认沿用 lili_state 现状。
6. **群聊**：推荐记忆按群作用域开、主动默认关；群 flow/air/icebreak 等保留开关。
7. **Web 面板**：纳入 M4（方案已含 API 与页面规划）。
8. **角色卡**：推荐沿用 lili_state 中文字段并迁移。
9. **知识图谱/外部接口/重建工具**：默认关，保留开关。
10. **多角色**：保留 `role_bindings` 与多角色数据结构，首版单角色默认。

---

确认后按 M1 开始实现；实现前先细化表结构与模块接口。
