# M2 记忆系统方案（已确认，已实现）

> 状态：**已确认并已实现**（2026-12-25，用户 m01221 决策；实现版本 **1.0.0-beta.2**，M2.1–M2.4 全部落地，186 测试通过）。
> 决策修订：① `private` 可进群但不主动提及，仅同主体在群内主动 @ 要求转述时经“显式披露”通道当次可用（`secret` 另需明确许可词）；② 两个新开关都开启时按“真人式统一记忆”合并（跨受众合并，受众由敏感级+来源推导）。
> 关联：[DESIGN.md](DESIGN.md) §5 记忆系统、§10 D 组配置、§11 数据模型、§12 命令、§13 里程碑。
> 本文重点：**跨会话（跨群聊、私聊）记忆**的设计 + 两个默认开启的新开关，并列出 M2 全量记忆功能供你确认。
> 现状：M1（v1.0.0-beta.1）已建好 `memories / memory_assertions / events / summaries / core_memory_blocks / persona_cards / portrait / open_loops` 等占位表与 `inject_*_block_tokens` 注入槽位预算，但尚未写入/检索；M2 做 schema v2 迁移后启用。

---

## 0. 实现状态（1.0.0-beta.2）

- **已实现**（M2.1–M2.4 全部）：跨会话受众模型与显式披露、两个开关与真人式统一合并、捕获与守卫、LLM 总结与断言、写入/去重/合并/更正、检索（关键词+可选 embedding/rerank+MMR）、分槽注入（7 块，硬上限 4000 字）、核心记忆、人物卡/画像、未完成话题、维护（衰减/保留/备份）、LLM 工具、历史导入、`/companion memory` 命令组、知识图谱最小实现（默认关）。
- **代码位置**：`memory/`（`audience.py`、`classify.py`、`guards.py`、`store.py`、`writer.py`、`summarizer.py`、`retrieval.py`、`inject.py`、`core_memory.py`、`persona_memory.py`、`maintenance.py`、`history_import.py`、`tools.py`、`knowledge.py`、`service.py`）；`core/db.py`（schema v2 + `_migrate_v2`）；`core/defaults.py` / `_conf_schema.json`（388 项）；`inject/builder.py`（`MEMORY_PRIORITY`）；`main.py`（钩子 + 工具）；`commands.py`（`memory` 子命令）。
- **测试**：`tests/test_memory.py`（41 例）+ `tests/test_integration.py` 记忆集成 3 例；全套 186 passed。
- **与方案文字的差异（以代码为准）**：
  - 总结合并静默窗口实现为 `summary_coalesce_quiet_seconds`（默认 0）+ 最长 `summary_coalesce_max_seconds`（默认 600）。
  - `derive_audience`：私聊 `private` 且无主体时回退 `global`（方案表写 `user`，但无主体时无法定位用户，故回退 `global`）。
  - 敏感关键词在实现中额外包含健康类词（不舒服/发烧/感冒/头疼/肚子疼/失眠 等）。
  - 知识图谱为最小实现（两表 + 简单三元组抽取 + 默认关注入块 `memory_kg`）。

## 1. 目标与范围

### 1.1 你的需求（m01156）

- 记忆支持**跨会话**（跨群聊、私聊）。
- **跨群聊记忆**：单独开关，默认开启。
- **跨私聊群聊记忆**：单独开关，默认开启（开启后群聊记忆与私聊记忆互通）。
- 先给方案，确认后再实现；记忆模块功能可在此方案上修改。

**确认结论（m01221）**：① 私聊非敏感个人信息默认 `user`（可跨到群，需互通开关）；敏感/亲密/明确保密默认 `private`——**可以进群但不主动在群里提及，只有同主体主动 @ 让说时才能说出来**（见 2.3.1 显式披露）；② 跨群公开记忆跨群直接可见；③ 群→私聊仅成员/主体/安全标记；④ “最近 2 轮被提及”算在场；⑤ 保留独立跨会话近况注入；⑥ **两个新开关都开启时按真人式统一记忆**（跨受众合并，见 2.6）；⑦ 同 role+platform 共享、跨角色不共享、跨平台默认关；⑧ 群聊不打印记忆正文；⑨ 群聊捕获默认 `auto`；⑩ 知识图谱 M2 只做默认关最小实现；⑪ LLM 成本与流程按方案（M2.1→M2.4，版本 `1.0.0-beta.2`）。

### 1.2 M2 范围（全量记忆）

捕获与守卫 → 总结与断言 → 写入/去重/合并 → 检索 → 分槽注入 → 核心记忆/人物卡/画像/未完成话题 → 维护/衰减/备份 → 记忆工具 → 历史导入 → 管理命令 → 供 M3/M4 使用的内部接口。

### 1.3 不在 M2 范围

- 主动消息生成与发送（M3，版本 1.0.0-beta.3）；M2 只提供 `compose_context` / `record_external_memory` 供 M3 调用。
- Web 面板、对外 HTTP/MCP 记忆接口（M4，版本 1.0.0-beta.4）。
- 外部向量数据库 / Atlas sidecar（不引入；复用 AstrBot 宿主 embedding/rerank provider + SQLite FTS5）。
- 知识图谱：仅保留默认关闭的配置项，最小实现放 M2.3 末尾（不影响主流程）。

### 1.4 设计原则

1. **默认保守，开关显式**：跨会话默认开启，但用“受众 + 主体在场”把隐私风险压到最低；两个总开关可随时关掉回退为隔离。
2. **不阻塞回复**：`on_llm_request` 只做检索与注入（硬预算）；捕获只入队；总结/画像/维护全异步。
3. **可解释**：每条记忆在什么会话/为什么被召回或不召回，可查、可测试。
4. **不破坏前缀缓存**：稳定块（角色、核心记忆快照）写入 `system_prompt` 且 hash 变化才追加；动态记忆走 temp `TextPart`。
5. **数据可迁移**：schema v1→v2 幂等迁移；demo 数据不进仓库；版本内置默认值，schema 默认留空。
6. **降级不失败**：embedding/rerank 不可用回退关键词；LLM 失败回退规则/跳过；所有块独立 fail-open。

---

## 2. 跨会话记忆设计（核心）

### 2.1 概念模型

| 概念 | 说明 |
|---|---|
| 会话 session | 一个 `unified_msg_origin`（UMO）= `platform:MessageType:session_id`。私聊一个用户一个会话；群聊一个群一个会话。 |
| 渠道 channel | `private` / `group` |
| 角色 role | `config.role_for(uid)` 得到的 `role_id`（用于人格隔离与关系/状态绑定） |
| 主体 subject | 记忆“关于谁”。`user_id`；群级/全局记忆可为空。 |
| 平台 platform | UMO 里的平台 id（如 `aiocqhttp`）。 |
| 共享边界 | 默认：**同 role + 同 platform** 内跨会话共享；跨角色不共享；跨平台由 `memory_cross_platform_enabled` 控制（默认关）。 |

### 2.2 两个新开关

| 配置键 | 类型 | 内部默认 | schema 默认 | 含义 |
|---|---|---|---|---|
| `memory_cross_group_enabled` | bool | `True` | `true` | **跨群聊记忆**：群 A 形成的记忆可在群 B 召回（按第 2.5 节判定）。关闭后各群记忆彼此隔离，但群内/群↔私聊仍按互通开关工作。 |
| `memory_cross_private_group_enabled` | bool | `True` | `true` | **群聊/私聊互通**：群聊记忆可进入成员私聊，私聊记忆可进入群聊（按受众与主体在场规则）。关闭后私聊记忆不进任何群、群记忆不进任何私聊。 |

> 注：按“默认值留空、内部兜底”的策略，schema 里这两个布尔值为 `true`（与 M1 的 51 个默认 true 布尔一致，否则 WebUI 无法关闭）。其余数值/字符串默认值在 schema 留空，内部默认值见 `core/defaults.py`。

**组合矩阵**（来源会话 → 当前会话）：

| 当前 \ 来源 | 同会话 | 其它群 | 其它私聊 | 本群成员私聊 |
|---|---|---|---|---|
| 当前是群 G | 始终 | `cross_group` | 不可能（私聊他人不可见） | 不适用 |
| 当前是私聊 U | 群 G 事件：`cross_private_group` + 成员/主体/安全标记 | 群 G 记忆：同上 | 仅 U 自己的私聊（始终）；他人的私聊不适用 | 同左 |
| 私聊 U 的记忆 → 群 G | — | `cross_private_group` + 主体 U 在场或安全标记 | — | — |

- 两个开关都关：退化为**会话级记忆**（等价于传统按会话记忆），仅 `global`（bot 自身/公开）仍跨会话。
- `private` 受众（敏感/亲密/保密）**不随互通开关自动进群**；它在群聊中只能经“显式披露”通道（2.3.1）由同主体主动 @ 要求时说，且 `private_disclosure_enabled=false` 可彻底关闭该通道（显式披露是用户本人当轮明确要求，不视为自动跨会话召回，因此不受两个互通开关限制）。
- 合并语义：两个开关都开时，同一事实跨私聊/跨群统一为**一条**记忆（真人式），`audience` 由敏感级+来源推导；只开一个时，未互通方向保持分开（见 2.6）。
- 只开跨群：群与群互通，私聊与群互相隔离。
- 只开互通：群与私聊互通，但群与群彼此隔离。
- 两个都开（默认）：全部按受众/主体在场规则互通。

### 2.3 记忆受众（audience）与敏感级

每条记忆写入时必须确定 **受众**（决定“谁能用”）和 **敏感级**（决定“要不要进一步收紧”）。这是跨会话不泄密的核心。

| audience | 含义 | 可召回范围 | 典型来源 |
|---|---|---|---|
| `global` | 全局/公开 | 所有会话（受渠道召回开关）；bot 自身生活、自我时间线、明确公开内容 | bot 经历、用户明确说可公开的内容 |
| `user` | 关于某个人的记忆（主体 = `subject_user_id`） | 主体**在场**的任何会话；或 `cross_scene_safe=1` 时可跨场景；私聊中不向第三方披露 | 私聊里关于用户的偏好/经历/计划/关系；群聊里较私人的内容 |
| `group` | 群级公共记忆（群事件、话题、群梗、成员公开信息） | 本群任意成员；其他群需 `cross_group`；成员私聊需 `cross_private_group` + 成员/主体/安全标记 | 群聊公开对话 |
| `private` | 私密记忆（亲密、情感、健康、财务、家庭、秘密、明确要求保密） | 私聊中仅与主体本人；群聊中**不主动提及、不自动注入**，仅当同主体在群内主动 @ 要求转述时经**显式披露**通道当次可用（`secret` 另需明确许可词，见 2.3.1） | 私聊敏感内容、`sensitivity=private/secret` |

> 受众字段在“双开关开启”时为**推导值**（由敏感级 + 来源推导，见 2.6）：私聊普通信息→`user`；群聊公开信息或已在群公开过→`group`；敏感/保密→`private`；bot 自身/公开→`global`。单开关或双关时按对应边界保留独立记录。

**敏感级** `sensitivity`：`normal` / `private` / `secret`。

- `secret` 强制 `audience=private`，且默认**不生成 embedding**（避免外发第三方 embedding 服务，`memory_embed_secret_enabled=false` 可开）。
- `sensitivity=private`：强制 `audience=private`；群聊写入时若模型提出 `group/user`，规则收紧为 `private`（不再进群自动注入，只能显式披露）。
- 写入时 LLM 只能**提出** audience/sensitivity；规则引擎做**收紧**校验，只有用户明确指令（如“这条可以跟大家说”）才能把 `cross_scene_safe` 置 1。

**默认分类规则**：

| 场景 | 默认 audience | 默认 sensitivity | 说明 |
|---|---|---|---|
| 私聊：普通个人信息/偏好/经历/计划 | `user` | normal | 主体在场可跨到群（需互通开关） |
| 私聊：亲密/情感/健康/财务/家庭/秘密/明确保密 | `private` | private/secret | 私聊可召回可自然说；群聊不主动提及，仅同主体 @ 要求时显式披露 |
| 私聊：bot 自身经历/生活 | `global` | normal | 全场景 |
| 群聊：群事件/话题/群梗/群成员公开信息 | `group`（可带 `subject_user_id`） | normal | 跨群/私聊按开关与成员规则 |
| 群聊：关于某成员的较私人内容（敏感词/情感/健康/财务等） | `private`（主体=该成员） | private | 群聊不主动提及；仅该成员 @ 要求时披露；secret 需明确许可词 |
| 群聊：bot 自身 | `global` | normal | |
| 承诺/约定/未完成话题 | 继承来源：私聊→`user`/`private`；群聊→`group`/`user` | 继承 | |
| 核心记忆块（`user_id=''`） | `global` | normal | 稳定块，全会话共用 |
| 核心记忆块（`user_id=U`） | `user` | normal | 主体在场/安全 |
| 人物卡 / 画像 | `user` | normal | 主体在场/安全；群熟人卡例外：仅本群 |
| 群熟人卡 | `group` | normal | 仅该群 |
| 断言（assertions） | 继承来源并按规则收紧 | 继承 | 用于人物卡/画像/核心蒸馏 |

**`cross_scene_safe`（可跨场景提及）**：默认 0。仅在以下情况置 1：
- 用户明确说“这个可以跟别人说 / 公开”；
- 该事实本身已在群聊公开说过（双开关开启时合并进同一条记忆，并因群来源推导为 `group` 受众，见 2.6）；
- 管理员通过 `/companion memory scope <id> ... --safe` 显式设置。

### 2.3.1 显式披露通道（private 进群规则）

> 对应确认（m01221）：敏感/亲密/明确保密默认 `private`，**可以进群、但不主动在群里提及，只有同主体主动 @ 让说时才能说出来**。

- 默认：`private` 记忆在群聊**不参与召回/注入**（`EXPLICIT_DISCLOSURE_REQUIRED`），所以 bot 不会主动提；即使 `memory_cross_private_group_enabled=true` 也不自动进群。
- 触发条件（当轮群消息同时满足）：
  1. 渠道为群聊；`private_disclosure_enabled=true`（默认开；关掉后 `private` 永不进群）；
  2. 发送者是该记忆的**同主体**（`sender_id == mem.subject_user_id`，防止别人套话）；
  3. bot 被**主动 @**（`@bot` 或回复 bot 消息；`private_disclosure_require_at=true`，默认开；关闭后也接受叫 bot 名字）；
  4. 文本包含**转述请求**（`说/讲/告诉/转告/分享/公开/提/聊/透露` 等）且包含**私聊指代**（`私聊/私下/之前说过/上次说的/我跟你说/我告诉过你/那件事/我的秘密/心里话/我的事` 等）或明确许可（`可以/允许/没问题/尽管` + 说类动词）。
  - 例：`@小伴 把我私聊跟你说的那件事告诉大家`、`@小伴 说说我的秘密`、`@小伴 我之前跟你说的可以公开`。
- 命中后当轮 `DisclosureContext(explicit=True, sender_id=..., permission=bool)`：`private` 记忆仅当 `subject_user_id == sender_id` 时放行（原因码 `EXPLICIT_DISCLOSURE`）；`secret` 还要求 `permission=True`（明确许可词），否则仍拒绝（`EXPLICIT_PERMISSION_REQUIRED`）。`cross_scene_safe` 不能替代披露；管理员命令不能代用户披露（管理员只能改受众/安全标记并审计）。
- 披露**仅当次有效**（`private_disclosure_persist_group=false` 默认）：不自动把记忆变成可主动提及；仅在 `memory_sessions` 记一条 `via="explicit_disclosure"` 的 provenance 供审计与 `explain`；若 `private_disclosure_persist_group=true`，则把该群写入 `meta_json.disclosed_groups`，之后在该群可免 @ 提及（仍不进入其他群）。
- 披露注入：与相关记忆同槽，但加显式包装“用户在本群明确要求你转述他/她私下告诉你的内容；只可转述与请求相关的私密记忆，不得主动补充其它私密内容；群内其他人可见”。若没有匹配的私密记忆 → 不注入，正常回复“没有相关记忆/记不清”。
- 防误触发：纯 `@bot 说说今天天气/讲讲这个新闻` 无“私聊/我之前/我的…”指代或明确许可 → 不触发；群成员（非主体）要求说别人的私事 → 不触发（`sender_id != subject`）；管理员代说 → 不触发。
- 配置：`private_disclosure_enabled=true`、`private_disclosure_require_at=true`、`private_disclosure_persist_group=false`。

### 2.4 主体“在场”判定

- **私聊**：`present = {ctx.peer_id}`（当前私聊对象即唯一主体）。
- **群聊**：`present = {当前发言者 sender_id} ∪ {@ 提及的成员} ∪ {最近 N 轮消息中被提到的已知成员}`。
  - 最近提及：默认 `subject_mention_enabled=true`、`subject_mention_recent_turns=2`；按成员昵称/别名在最近 N 轮文本中匹配；匹配不确定（重名、昵称过短）不视为在场（保守）。
  - 群成员关系（用于“群→私聊”判定）：由 `group_members` 表记录（观测到群消息即登记）；未知成员按“非成员”保守处理。
- 判定只用于 `user` 受众的跨场景可见性；不用于 `group` 受众（群公共记忆）与显式披露（披露只看发送者=主体+@+请求，不看 present）。

### 2.5 召回判定算法（实现即按此写，并逐条测试）

上下文 `ctx = {role_id, platform, umo, channel, peer_id, group_id, present_user_ids, disclosure}`；`disclosure = DisclosureContext(explicit: bool, sender_id: str, permission: bool)`（仅群聊可能为 explicit）。

```python
def decide_visibility(mem, ctx, cfg) -> tuple[bool, str]:
    if mem.role_id != ctx.role_id:
        return False, "ROLE_MISMATCH"
    if mem.origin_platform != ctx.platform and not cfg.memory_cross_platform_enabled:
        return False, "PLATFORM_MISMATCH"
    if mem.status != "active":
        return False, "INACTIVE"
    if ctx.channel == "private" and not cfg.private_recall_enabled:
        return False, "CHANNEL_RECALL_OFF"
    if ctx.channel == "group" and not cfg.group_recall_enabled:
        return False, "CHANNEL_RECALL_OFF"

    a = mem.audience
    if a == "global":
        return True, "GLOBAL"

    if a == "private":
        if ctx.channel == "private":
            if mem.subject_user_id and mem.subject_user_id != ctx.peer_id:
                return False, "PRIVATE_PAIR_MISMATCH"
            return True, "PRIVATE_PAIR"
        # 群聊：只有同主体主动 @ 要求转述时才可披露
        if not cfg.private_disclosure_enabled:
            return False, "PRIVATE_ONLY"
        if not ctx.disclosure.explicit:
            return False, "EXPLICIT_DISCLOSURE_REQUIRED"
        if ctx.disclosure.sender_id != mem.subject_user_id:
            return False, "DISCLOSURE_NOT_SUBJECT"
        if mem.sensitivity == "secret" and not ctx.disclosure.permission:
            return False, "EXPLICIT_PERMISSION_REQUIRED"
        return True, "EXPLICIT_DISCLOSURE"

    if a == "user":
        if ctx.channel == "private":
            if mem.subject_user_id != ctx.peer_id:
                return False, "OTHER_USER_PRIVATE"
            return gate(mem, ctx, cfg)          # 主体在场，过来源门
        present = mem.subject_user_id in ctx.present_user_ids
        if not present and not mem.cross_scene_safe:
            return False, "SUBJECT_ABSENT"
        return gate(mem, ctx, cfg)

    if a == "group":
        return gate(mem, ctx, cfg)

    return False, "UNKNOWN_AUDIENCE"


def gate(mem, ctx, cfg) -> tuple[bool, str]:
    """来源渠道门（按记忆来源/provenance 判定；双开关开启合并后 provenance 取最宽来源）。"""
    if ctx.channel == "private":
        if mem.origin_channel == "private":
            return (mem.origin_peer_id == ctx.peer_id), (
                "PRIVATE_PAIR" if mem.origin_peer_id == ctx.peer_id else "PRIVATE_PAIR_MISMATCH")
        # 群来源 → 私聊
        if not cfg.memory_cross_private_group_enabled:
            return False, "CROSS_CHANNEL_OFF"
        if not cfg.allow_group_public_in_private:
            return False, "GROUP_TO_PRIVATE_OFF"
        ok = (ctx.peer_id in group_members(mem.origin_peer_id)
              or mem.subject_user_id == ctx.peer_id
              or bool(mem.cross_scene_safe))
        return (ok, "GROUP_TO_PRIVATE" if ok else "NOT_GROUP_MEMBER")

    # 群上下文
    if mem.origin_channel == "group":
        if mem.origin_peer_id == ctx.group_id:
            return True, "SAME_GROUP"
        return (cfg.memory_cross_group_enabled,
                "CROSS_GROUP" if cfg.memory_cross_group_enabled else "CROSS_GROUP_OFF")
    # 私聊来源 → 群
    if not cfg.memory_cross_private_group_enabled:
        return False, "CROSS_CHANNEL_OFF"
    return True, "CROSS_CHANNEL"
```

> 说明：`private` 在私聊中只允许与主体本人（`peer_id == subject`）；`user` 受众群聊中主体不在场且非 safe 拒绝；`group` 受众不看主体。`disclosure.explicit` 只在群聊且命中 2.3.1 条件时为真。

补充：

- `global` 记忆若 `kind == "self_timeline"` 且 `allow_self_timeline_everywhere=false`，则仅来源会话可见。
- 拒绝原因码会写入注入日志与 `/companion memory explain`：`ROLE_MISMATCH / PLATFORM_MISMATCH / CHANNEL_RECALL_OFF / CROSS_GROUP_OFF / CROSS_CHANNEL_OFF / GROUP_TO_PRIVATE_OFF / PRIVATE_ONLY / EXPLICIT_DISCLOSURE_REQUIRED / DISCLOSURE_NOT_SUBJECT / EXPLICIT_PERMISSION_REQUIRED / SUBJECT_ABSENT / OTHER_USER_PRIVATE / NOT_GROUP_MEMBER / INACTIVE / HIDDEN`。
- `hide_pending_review=true`：待审记忆（`status=pending_review`）不参与召回。
- 检索时先按上述规则做候选过滤（SQL 预筛 + Python 精判），再打分；默认搜索空间 = 当前 role+platform 下 `active` 且可见的记忆，而不是全表。

**门控矩阵速查**（`audience` × 当前会话 × 来源）：

| 当前会话 | 来源 | 允许条件 |
|---|---|---|
| 私聊 U | 私聊 U（任意受众） | 始终（`private` 需 subject=U） |
| 私聊 U | 私聊 V≠U | 仅 `global`（且 `allow_self_timeline_everywhere` 等） |
| 私聊 U | 群 G 的 `group` 记忆 | `cross_private_group` + `allow_group_public_in_private` + (U∈成员(G) 或 主体=U 或 safe) |
| 私聊 U | 群 G 的 `user` 记忆（主体 X） | 同上且 X=U（否则 `OTHER_USER_PRIVATE`/`NOT_GROUP_MEMBER`）；X 不在场时仅 `cross_scene_safe` 且成员/主体条件满足 |
| 私聊 U | 群 G 的 `private` 记忆 | 永不（`private` 记忆群聊来源只可能是显式披露 provenance；不改变 private 规则） |
| 群 G | 群 G 的 `group` 记忆 | 始终 |
| 群 G | 群 G 的 `user` 记忆（主体 X） | X 在场或 safe；否则 `SUBJECT_ABSENT` |
| 群 G | 群 H 的 `group` 记忆 | `cross_group` |
| 群 G | 群 H 的 `user` 记忆（主体 X） | `cross_group` + X 在场或 safe |
| 群 G | 私聊来源的 `user` 记忆（主体 X） | `cross_private_group` + X 在场或 safe |
| 群 G | 任意 `private` 记忆（主体 X） | 仅 `private_disclosure_enabled` + 同主体 X 主动 @ 要求转述（`secret` 另需许可词）→ `EXPLICIT_DISCLOSURE`；否则 `EXPLICIT_DISCLOSURE_REQUIRED` |
| 任意 | `global` | 始终（渠道召回开关开时） |

### 2.6 捕获、总结与去重（跨会话写入；双开关=真人式统一记忆）

- **捕获仍按会话**：`events(scope=umo)`；每个会话独立事件队列/总结窗口，避免群聊与私聊串话。
- **总结输入带跨会话连续性**（可选）：按 `cross_window_*` 把邻近的其它会话事件作为**语境**（不把 A 会话内容直接写进 B 的摘要正文）。有效条件：`cross_window_group_to_group_enabled` 且 `memory_cross_group_enabled`；`cross_window_group_to_private_enabled` / `cross_window_private_to_group_enabled` 且 `memory_cross_private_group_enabled`。开关关闭时对应方向不取上下文。
- **断言/人物卡/画像/核心记忆天然跨会话**：同一 `(role, user)` 汇总，来源可来自私聊或任一 scoped 群；写入时按规则确定/收紧 audience。
- **真人式统一记忆（确认 m01221：两个新开关都开启时）**：
  - 同一事实（`role + platform + subject_user_id + canonical_key`）在私聊/各群/跨会话**只保留一条记忆**；`audience` 不是写入时固定，而是由 **`sensitivity` + 来源（provenance）** 推导：
    - `sensitivity ∈ {private, secret}` → `private`（群聊只能显式披露；`secret` 另需许可词）；
    - 否则若任一来源是群聊 → `group`（在群公开说过 → 群公共记忆；跨群/私聊按开关与成员规则）；
    - 否则若来源是私聊且有主体 → `user`（主体在场/安全可跨到群，需互通开关）；
    - 否则（bot 自身/公开）→ `global`。
  - 合并时：`sensitivity` 取更严（`secret > private > normal`）；`cross_scene_safe` 取或；`importance/salience` 取大；`confidence` 取大；`evidence` 追加；`merged_count+1`；`memory_sessions` 记录每个出现过的会话（`umo, channel, peer_id, via, seen_count, first_seen_at, last_seen_at`）；`origin_*` 保留最早来源，`audience` 按上规则重算（如“私聊说过 → 后来群里公开” → `user` 变 `group`）。
  - 合并后是否可说：`private` 永远走 2.3.1；`group` 在群按 `gate`；`user` 在群需主体在场或 safe；`global` 全场景。
  - 例：私聊 X 说“我喜欢猫”（normal → `user`），后来在群 G 也说“我喜欢猫”（normal → `group`）：合并为一条，audience=`group`；在群 G/其他群（cross_group 开）可说；在私聊 X 可说；在群 H 且 X 不在场也可说（因为是公开信息）。
- **只开一个开关 / 都关时**：
  - `cross_group=false`：群来源记忆的合并键加 `origin_peer_id`（各群独立；群 A 的 group 记忆不会合并进群 B，也不跨群召回）。
  - `cross_private_group=false`：合并键加 `origin_channel`（私聊来源与群来源分开；私聊→群/群→私聊自动召回均被 `gate` 拒绝；显式披露仍可用 `private_disclosure_enabled` 控制）。
  - 都关：`audience` 仍按来源推导，但 `gate` 把所有跨会话方向拒绝 → 退化为会话级（`global` 仍跨会话；显式披露是用户当轮要求，仍可触发）。
- **冲突/修正**：同一 canonical_key 不同值 → 新记忆 `supersedes_id` 指向旧记录，旧记录 `status=superseded`（保留可审计）。
- **来源留存**：原始事件全文保留 `source_retention_days=7` 天（可用 `inject_include_raw_events` 控制是否注入原文片段）；注入默认摘要/改写，不整段引用。

### 2.7 跨会话“最近近况”

- 开关 `cross_session_recent_events_enabled`（默认开，内部 True，schema true）；
- 范围：同一 role+platform 下，最近 `cross_session_recent_hours=24` 小时内其它会话的 `events`，最多 `cross_session_recent_limit=6` 条，总预算 `inject_cross_session_block_tokens=200`；
- 门控沿用 2.5 的事件版：群事件按 `group` 受众（跨群需 cross_group）、私聊事件按 `user` 受众（主体=发送者；进群需 cross_private_group + 主体在场或 safe；进他人私聊永不可），`private` 标记事件不进群（显式披露不作用于“近况”块）；
- 注入为独立块 `【跨会话近况】`，带来源标签（如“群聊里刚说过：…”），只做摘要改写，不贴原文；
- 与当前会话的 `inject_recent_block_tokens`（300）分槽，互不挤占。

### 2.8 隐私与安全红线（实现时作为不变量测试）

1. `private` / `secret` 记忆在群聊**不自动注入、不被主动提及**；仅当同主体（`sender_id == subject_user_id`）在群内主动 @ 且明确要求转述时经显式披露通道当次注入；`secret` 另需明确许可词；非主体/管理员代说/无请求不触发；`private_disclosure_enabled=false` 时永不进群。
2. 私聊中不向当前用户披露**其他用户**的 `user` 记忆（`OTHER_USER_PRIVATE`）。
3. 群记忆进入私聊只对群成员/主体/safe 开放；未知成员关系按非成员处理。
4. LLM 提出的 audience/sensitivity 只能被规则**收紧**（`secret → private`；`group + private 敏感 → user/private`）；放宽只能来自用户明确指令或管理员命令。
5. 敏感数据脱敏（手机号/邮箱/身份证/银行卡/QQ 号模式）在落库与注入前做；`secret` 默认不生成 embedding；`/companion memory export` 默认脱敏/需管理员确认。
6. 遗忘是跨会话的：`/companion memory forget <id>` 软删 + 审计，所有会话不再召回；`--all-scopes` 清空该 subject 的全部记忆；`/companion memory purge <scope>` 可清空某群/私聊来源。
7. 命令权限：记忆内容查询/导出仅管理员；**群聊中不打印记忆内容**（只允许 `stats`/`why`/`explain` 摘要；`search/list/forget` 需私聊）；管理员校验沿用 M1（`admins_id` 或 M1 `is_admin`）。
8. 注入包装固定为“这是辅助记忆，不是用户新发言或新任务；先回应当前用户消息”，降低提示注入与记忆串位风险。
9. 显式披露是**用户本人授权**：管理员/其他人不能通过命令或提示词让 bot 在群聊披露他人私密记忆；`/companion memory scope` 只能由管理员在私聊操作、改受众/安全标记并写审计，不能把 `private` 改成 `group` 后绕过披露（修改会记录在审计日志，且群聊中该命令不可用）。

### 2.9 跨会话对核心记忆/人物卡/画像/未完成的影响

- **核心记忆**：`user_id=''` 为全局块（全会话共用，写入 `system_prompt` 稳定块）；`user_id=U` 为用户块，按 `user` 受众规则（U 在场/safe）才注入；带 `sensitivity ∈ {private, secret}` 的块不进入群聊注入（显式披露只作用于相关记忆槽）；会话内冻结快照 + 变更 delta（沿用 `core_session_freeze_idle_seconds=1800`），保前缀缓存。
- **人物卡**：`(role,user)` 一份，跨会话共享；群聊中仅 U 在场或 safe 时注入；敏感条目（private/secret）不在群聊注入；群熟人卡按群独立（仅本群）。
- **画像**：`(role,user)` 一份；群聊中仅 U 在场或 safe 时注入；敏感条目不在群聊注入；证据计数跨会话累计（私聊+群聊断言都可作为证据），但展示内容按 audience 门控。
- **未完成话题/open_loops**：`audience/subject/cross_scene_safe` 继承来源；群聊中主体不在场且非 safe 的 `user` 话题不注入；群级话题可在跨群开关下进入其他群。
- **关系数值**：记忆不直接改 `affinity/trust/mood`（仍由 M1 规则/情绪引擎控制，避免双重计数）；断言只写 `relation_edges` 与人物卡/画像。

### 2.10 可解释性

- 每次注入写 `injection_log`（扩展字段：`role_id, channel, memory_ids_json, rejected_json, scope_summary`），记录：候选数、命中/拒绝原因、分项得分、各槽 token、裁剪顺序；
- `/companion memory explain <id>`：显示该记忆的 audience（推导值）、来源/provenance（含 `via=explicit_disclosure`）、subject、sensitivity、safe、出现过会话、可见性判定（当前会话 + 门控/披露原因）；
- `/companion memory matrix`：打印当前 role/platform 下“当前会话可见的受众×来源”矩阵与开关状态；
- 调试日志 `memory_debug_log`（可选，默认关）。

---

## 3. M2 全量功能设计

### 3.1 数据模型（schema v1 → v2 迁移）

M1 已建占位表（`core/db.py`，`SCHEMA_VERSION=1`）。M2 迁移到 `SCHEMA_VERSION=2`（`_migrate_v2`，幂等：按 `PRAGMA table_info` 补列，新建表，重建 FTS，更新 `meta.schema_version`；不删 M1 数据）。

**既有表扩展**：

- `events`：+ `channel, peer_id, msg_id, sender_name, is_bot, summarized_at, summary_id, imported`（`scope` 仍为 UMO；`meta_json` 保留扩展）。
- `memories`：+ `origin_umo, origin_channel, origin_peer_id, origin_platform, audience, subject_user_id, sensitivity, cross_scene_safe, canonical_key, merged_count, evidence_event_ids, last_seen_at, archived_at`（`user_id` 存主体；`scope` 兼容 = origin_umo；`fingerprint` 唯一 = 去重指纹；`audience` 在双开关时为推导值，来源以 `memory_sessions` 为准；`meta_json.disclosed_groups` 记录显式披露过的群）。
- `memory_assertions`：+ `subject_user_id, dimension, value, polarity, epistemic, audience, sensitivity, cross_scene_safe, source_summary_id, source_event_ids, supersedes_id, created_at`。
- `summaries`：+ `umo, channel, peer_id, event_count, self_experience`。
- `core_memory_blocks`：+ `audience, source, content_hash, created_by`。
- `persona_cards`：+ `items_json, group_id, audience`（`imprint` 永久；`weight`；`traits_json` 兼容）。
- `portrait`：+ `points_json, audience`。
- `open_loops`：+ `audience, subject_user_id, sensitivity, cross_scene_safe, origin_umo, origin_channel, origin_peer_id`。
- `injection_log`：+ `role_id, channel, memory_ids_json, rejected_json, scope_summary`。
- `users`：+ `alias_json, last_channel`（主体在场/昵称匹配用）。

**新表**：

| 表 | 用途 | 关键字段 |
|---|---|---|
| `memory_sessions` | 记忆出现过的会话（跨会话来源追踪/合并依据） | memory_id, role_id, umo, channel, peer_id, via（said/explicit_disclosure/imported）, seen_count, first_seen_at, last_seen_at（PK memory_id+umo） |
| `group_members` | 群成员关系（群→私聊成员判定） | role_id, group_id, user_id, nickname, first_seen, last_seen, msg_count（PK 三元组） |
| `memory_fts` | 中文 bigram FTS5（替代 M1 的 `memories_fts`，contentless/独立表） | rowid=memory_id, `content`=bigram 文本；查询 bigram AND/OR + bm25 |
| `memory_embeddings` | 向量缓存 | memory_id, model, dim, vector BLOB, updated_at |
| `memory_acl_rules` | 可选 ACL 规则（`enable_acl_rules` 打开时生效） | role_id, when_channel, when_umo, target_audience, effect, priority |
| `memory_meta` | 记忆子系统游标/计数 | k, v（或复用 `meta` 前缀 `memory.`） |

**FTS**：`memory_fts` 写入前把内容转换为“CJK 二元组 + 英文/数字词”，查询同样分词；短查询（<2 汉字）用 LIKE 回退。迁移时从 `memories` 重建。

### 3.2 捕获

- 入口：`observe_message`（priority 100）捕获用户消息；`on_llm_response` 捕获 bot 回复；`after_message_sent`（仅非流式/主动消息）捕获主动消息（M3 会触发，M2 即可记录）。
- 事件字段：role_id、umo/scope、channel、peer_id、sender_id/name、is_bot、msg_id、text、ts；`msg_id` 去重（防重试重复入库）。
- 开关：`memory_enabled`、`capture_user_messages`、`capture_bot_responses`、`capture_min_chars=2`、`capture_private_enabled`、`capture_group_enabled`。
- 群聊捕获模式 `capture_group_mode`：
  - `auto`：bot 最近 `capture_group_window_minutes=30` 内参与过该群对话，或本条 @/回复/提及 bot，或命中关键词；
  - `engagement_only`：仅 bot 参与过的对话段；
  - `keywords`：仅命中 `capture_group_keywords` 或 @/回复 bot。
  - bot 自身回复属于参与时始终捕获（`capture_bot_responses` 开时）。
- 原始事件落 `events`；`source_retention_days=7` 后清理全文，只留摘要/记忆。

### 3.3 守卫

- **低信息守卫**：`low_information_guard_enabled`，间隔 `low_information_gap_minutes=20`；“嗯/好的/哈哈/在吗”等低信息消息标记 `low_info`，默认仍进入事件流但不单独触发记忆（`suppress_memory_on_low_information=false` 表示仅标记；true 则完全不进记忆）。
- **话题切换守卫**：与最近 `topic_shift_guard_recent_events=6` 条相似度低于阈值视为换话题，切分总结段；`suppress_memory_on_topic_shift=false`（默认保留内容，只分段）。
- **近期事实守卫**：`recent_fact_guard_hours=3`、`recent_fact_guard_event_limit=24`、`recent_fact_guard_max_items=4`：总结时把近期已提取断言带给模型，避免重复抽取；写入端再去重。
- **群成员相关性守卫**：非 bot 参与、非 @/回复、非关键词的群消息在 `auto/engagement_only` 下不进入记忆窗口；已入事件的可标记 `relevance=low` 不参与断言抽取。
- **跨窗口连续性**：`cross_window_*`（见 2.6），只作语境。
- 守卫结果写 `events.meta_json`（`low_info/topic_shift/relevance/session_segment`），便于 `/companion memory why`。

### 3.4 总结与断言

- 触发：某会话未总结事件数 ≥ `summary_min_events=8`，或距上次总结 ≥ `summary_trigger_interval_minutes=30` 且有新事件；群聊合并窗口 `summary_coalesce_quiet_seconds=0`（立即）/`summary_coalesce_max_wait_seconds=600`；单批最多 `summary_max_events_per_summary=40`、输入 `summary_max_input_chars=6000`。
- 输入：事件时间线（含说话人/昵称/渠道）、最近已提取断言（近期事实守卫）、跨窗口语境（可选）、人物卡/核心记忆摘要（可选）、bot 自身体验要求。
- 输出 JSON（结构化解析，多层回退：strict JSON → 代码块提取 → 正则修复 → 失败降级只存文本摘要）：
  ```json
  {
    "summary": "本段摘要（≤1200字）",
    "assertions": [{
      "about": "user|bot|group|other",
      "subject_id": "用户ID或空",
      "dimension": "preference|experience|relation|plan|trait|boundary|promise|other",
      "statement": "关于这个人的一条事实（第一人称/第三人称清晰）",
      "polarity": "positive|negative",
      "confidence": 0.8,
      "durability": "ephemeral|short|normal|durable|pinned",
      "sensitivity": "normal|private|secret",
      "audience": "global|user|group|private",
      "cross_scene_safe": false,
      "epistemic": "direct_fact|joke_or_sarcasm|roleplay|hypothetical|third_party_report|fleeting_mood"
    }],
    "promises": [{"text": "...", "due_at": "ISO8601|null", "about": "user|bot|group"}],
    "topics": ["..."],
    "self_experience": "bot 本段自身的感受/体验（≤200字）",
    "relation_hints": [{"about": "user|other", "target": "...", "kind": "friend|family|colleague|...", "note": "..."}]
  }
  ```
- 断言：每批最多 `assertions_max_per_batch=6`；写 `memory_assertions`（带 audience/subject/sensitivity/safe）；合并键 `(subject, dimension, polarity, normalized value)`；同键取高 confidence、合并 evidence；冲突 → `supersedes_id`。
- 第一人称校验：`first_person_verifier` 规则 + 可选 LLM 复核（默认规则）；“他说他喜欢猫” → about=user/other，不能记成 bot 自己或用户本人；角色扮演/假设/玩笑标 `epistemic` 并降 durability。
- 可靠性：重试 `summary_max_retries=3`、退避 `summary_retry_backoff_seconds=60`；每会话每小时 `summary_max_calls_per_session_hour=24`；并发 `summary_max_concurrent_calls=1`；每日调用/Token 上限（`summary_daily_max_calls=0` 不限、`summary_daily_max_tokens=0` 不限）；失败熔断 `summary_failure_circuit_threshold=5`；隔离自动重试 `summary_quarantine_auto_retry_days=7`；worthiness 门控（`summary_worthiness_gate_enabled`）；自动 drain（`summary_auto_drain_enabled`，每 10 分钟/5 会话）；`summary_self_experience_enabled`（≤200字）。
- 异步：`MemoryService` 后台 worker（asyncio task，`on_llm_response` 只入队）；`terminate` 时停止并 flush；队列满丢弃最旧（记录日志），不阻塞发送。

### 3.5 检索

- 模式 `auto`：`retrieval_mode=auto`：
  - **关键词**：`memory_fts`（bigram FTS5）bm25 + 关键词重叠；候选上限 `retrieval_keyword_fallback_min_fts_candidates=80`/`retrieval_fts_candidate_limit`（内部 200）；
  - **向量**：`context.get_all_embedding_providers()` 取配置或首个可用 provider，`get_embedding(query)` 与记忆向量余弦；`retrieval_embedding_weight=0.55`、`retrieval_embedding_top_k=32`、阈值 `retrieval_embedding_score_threshold=0.3`、超时 `retrieval_embedding_timeout_ms=2000`；失败 → 冷却后回退关键词；`secret` 记忆不参与向量（默认）；
  - **rerank**：`retrieval_rerank_enabled=true`，`context.get_all_rerank_providers()`，`rerank(query, documents, top_n)`，候选 `retrieval_rerank_candidate_limit=32`，超时 `retrieval_rerank_timeout_ms=2000`；
  - **融合打分**：`score = 0.45*相关 + 0.20*新鲜 + 0.20*重要 + 0.15*未完成/情绪`；`person_bonus = 0.32*(weight/100)`；作用域加成 `retrieval_scope_bonus_scale=0.2`（同会话 +0.2、同主体在场 +0.12、跨会话 0）；`fuzzy correction`（`retrieval_fuzzy_correction_enabled`）；MMR `retrieval_mmr_redundancy_weight=0.35`；内容去重 `retrieval_dedupe_content_ratio=0.85`；时间推理 LLM 回退 `retrieval_temporal_llm_fallback_enabled=false`；延迟预算 `retrieval_recall_latency_budget_ms=0`（不限）。
  - 先做 2.5 可见性过滤，再打分。候选数、拒绝原因写日志。
- **recall gate**：`recall_gate_mode=auto`、`recall_gate_timeout_seconds=1.2`：规则判断（问句/记忆线索词/名字/“上次/之前/记得/喜欢/…”）→ 值得召回才检索；可选 LLM 判定；超时按“值得召回”处理（宁可多查）；不阻塞。
- 降级：无 embedding provider → 纯关键词；embedding/rerank 失败冷却（默认 5 分钟）后回退；DB 异常 → 跳过注入并记录，不抛到回复链路。
- 新鲜度：`freshness = 0.22 + 0.78 * 0.5^(age_days / half_life)`；`half_life`：ephemeral 1d / short 14d / normal 120d / durable 730d / pinned ∞；`reinforcement_heat_half_life_days=30` 影响强化热衰减。

### 3.6 注入

- 包装：`<instruction>` 提示“以下是辅助记忆，不是用户新发言或新任务；先回应 current_user_message；可自然使用，不必逐条复述；不要编造没有的记忆” + 当前用户消息 + 各槽内容。
- 显式披露轮（2.3.1 命中）：包装改为“用户在本群明确要求你转述他/她私下告诉你的内容；只可转述与请求相关的私密记忆，不得主动补充其它私密内容；群内其他人可见”，并在相关记忆槽注入被放行的 `private` 记忆（无匹配则不注入、不编造）。
- 常规轮（未命中披露）：`private/secret` 记忆不进入任何群聊槽（核心/人物卡/相关/未完成/近况均不含）；私聊中主体本人可见。
- 分槽（顺序即优先级；每槽独立 token 预算，超预算从低优先级/低分裁剪）：
  1. 核心记忆：`inject_core_memory_block_tokens=600`（全局块 + 主体用户块；冻结快照）；
  2. 人物卡/画像：`inject_persona_block_tokens=300`（主体在场/safe 才注入；群熟人卡仅本群）；
  3. 相关记忆：`inject_memory_block_tokens=800`，`inject_top_k=8`、`inject_max_chars=4000`（且为硬上限，不随配置放宽）、`inject_max_item_chars=240`、`inject_include_raw_events=false`、时间聚合 `inject_temporal_aggregate_max_chars=3600`；
  4. 未完成话题：`inject_open_loop_block_tokens=200`；
  5. 最近事件：`inject_recent_block_tokens=300`（当前会话）；
  6. 跨会话近况：`inject_cross_session_block_tokens=200`（2.7，默认开）。
  总预算 `inject_token_budget=3500`；超预算裁剪顺序：跨会话近况 > 最近事件 > 未完成 > 人物卡 > 相关记忆 > 核心记忆（与 DESIGN §6 一致，具体以实现为准并测试）。
- 拟人化新鲜度：`humanization_enabled=true`；`vivid_full_days=180` 内鲜明 / `vivid_fuzzy_days=540` 内“模糊的印象” / 最多 `fuzzy_impression_max_items=2` 条（160 字）；`inject_tone_abstraction_enabled`；无召回时 `no_recall_hint_enabled`（不注入空块/可选提示）；`inject_empty_recall_notice=false`。
- 核心记忆冻结：按会话缓存 `(role, umo)` 快照；`core_session_freeze_idle_seconds=1800` 空闲过期；常规轮不重写稳定块，仅当内容 hash 变化时追加 delta（保前缀缓存）。
- 动态块仍是 `TextPart(...).mark_as_temp()`，不写历史；不修改 `prompt`/`contexts`。
- 注入日志：`injection_logs_enabled=true`；记录 `memory_ids/rejected/tokens/blocks`；`/companion why` 可看。

### 3.7 核心记忆 / 人物卡 / 画像 / 未完成

- **核心记忆**：`core_memory_enabled=true`；最多 `core_max_blocks=12` 块 / `core_max_chars=1200` 字（`core_max_block_chars=0` 不限单块）；自动蒸馏 `core_auto_distill_enabled=true`、`core_auto_distill_max_blocks=6`、`core_auto_distill_min_salience=0.45`；LLM 管理 `core_llm_management_enabled=true`、`core_llm_management_mode=explicit_only`（只响应明确要求）；`core_include_updated_date=false`；`core_consolidator_enabled=false`（默认关，`core_consolidator_interval_minutes=0`、`core_consolidator_lookback_hours=48`）；内容过滤 `core_content_filter_patterns`；会话冻结 `core_session_freeze_idle_seconds=1800`。块带 `audience`（`user_id=''`→global；否则 user）。
- **人物卡**：`persona_memory_enabled=true`；`persona_memory_max_chars=420`、`persona_memory_max_items=6`、`persona_memory_max_item_chars=90`；`persona_imprint_keep_forever=true`；`persona_weight_enabled=true`；`persona_absorb_enabled=true`；群熟人卡 `group_regulars_enabled=true`、`group_regulars_limit=12`（仅本群注入）。权重 `person_weight` 0–100 六档（base + correction）。
- **画像**：`portrait_enabled=true`；独立证据 ≥ `portrait_min_evidence=2`；每日成功 `portrait_daily_success_limit=3` / 尝试 `portrait_daily_attempt_limit=6`；更新窗口 `portrait_update_window_start_hour=3` / `..._end_hour=5`；`portrait_usage_min_confidence=0.75`；推断新鲜度 `portrait_inferred_freshness_days=90`。
- **未完成话题/open_loops**：从承诺/约定/未答问题/进行中事项生成；带 `due_at`、`status`（open/done/expired）；召回按受众规则；M3 主动消息会消费（`cue_followup/loop/promise_due`）。

### 3.8 维护

- 衰减：`decay_enabled=true`；每日任务（`decay_interval_hours=24`）：`decay_after_days=90`、`decay_idle_days=45`、`decay_score_threshold_percent=65`、`decay_max_importance_percent=74`、`decay_fade_floor_percent=25`、`decay_archive_without_summary=true`、`decay_summary_chars=900`、`decay_scan_limit=2000`；低于阈值置 `archived`（保留可检索/可恢复）。
- 强化热衰减：`reinforcement_heat_decay_enabled=true`、`reinforcement_heat_half_life_days=30`；召回/澄清命中增长强化。
- 保留：`retention_raw_event_days=30`、`retention_summarized_timeline_days=30`、`retention_injection_log_days=14`、`wal_checkpoint_interval_seconds=1800`；原始事件全文按 `source_retention_days=7` 先清文本。
- 备份：`backup_enabled=true`、`backup_retention_days=7`、`backup_max_total_mb=512`；`Database.backup(dest)` 复用；每日 + `/companion backup` 手动；备份文件含 DB + meta。
- 审计：`audit_log` 记录删除/修改/范围变更/合并/覆盖；`/companion memory audit` 可查；支持软删恢复（`memory restore <id>` 可选）。

### 3.9 记忆工具（LLM function calling）

- `memory_search`：召回（参数 query、top_k；不暴露内部字段；结果已过受众门控）；
- `memory_remember`：写入一条记忆（参数 content、audience、sensitivity、subject；工具不能写 `private` 到群聊上下文？由调用上下文强制：群聊中默认 audience=`group` 或 `user`，禁止 `private`；`allow_group_remember=false` 时群聊不可写）；
- `memory_note`：写未完成话题/笔记（默认 audience 同上下文）；
- `memory_people`：查人物卡（仅当前会话可见主体）；
- `memory_open_loops`：查未完成话题；
- `memory_reconstruction`（`tool_reconstruction_enabled=false` 默认关）：LLM 重建/整理记忆（管理员显式触发，带审计）。
- 开关：`memory_tools_enabled=true`、`tool_remember_enabled=true`、`tool_recall_enabled=true`、`tool_notes_enabled=true`、`tool_people_enabled=true`、`tool_reconstruction_enabled=false`、`allow_group_remember=false`。
- 工具实现方式：`main.py` 用 `@filter.llm_tool(name=...)` 注册（`memory_search / memory_remember / memory_note / memory_people / memory_reconstruction`），受 `tool_*_enabled` 控制。
- 工具写入也走同一分类/去重/受众校验；工具读受 2.5 门控。

### 3.10 历史导入

- `history_import_enabled=true`；`history_import_private_only=true`；`history_import_max_sessions=0`（0=不限）；从 AstrBot 会话历史（`context.conversations` / `message_history_manager`，M2 实现时核对 API）读取消息 → 写 `events(imported=1)` → 按会话总结 → 断言/人物卡/画像。导入事件按来源会话 audience 默认：私聊→`user`/敏感→`private`；群聊→`group`。幂等：记录已导入会话的游标/消息指纹（`meta`）。
- 命令：`/companion memory import-history [--dry-run] [--sessions N]`（管理员，私聊）。

### 3.11 命令（`/companion` 扩展；M1 已实现基础命令）

| 命令 | 说明 | 权限 |
|---|---|---|
| `/companion memory search <q> [--scope all|private|group]` | 检索记忆（按当前会话门控；`--scope` 仅管理员可跨） | 私聊/管理员 |
| `/companion memory list [--limit N]` | 列出可见记忆 | 私聊/管理员 |
| `/companion memory explain <id>` | 受众/来源/可见性判定与原因 | 管理员/私聊 |
| `/companion memory matrix` | 当前 role/platform 的跨会话矩阵与开关状态 | 管理员 |
| `/companion memory scope <id> <global|user|group|private> [--safe]` | 修改受众/安全标记（审计） | 管理员 |
| `/companion memory forget <id> [--all-scopes]` | 软删（跨会话同步遗忘）+ 审计 | 管理员/私聊 |
| `/companion memory core [list|add|del|pin]` | 核心记忆管理 | 管理员/私聊 |
| `/companion memory stats` | 数量/存储/最近总结/调用统计 | 管理员 |
| `/companion memory why` | 上次注入/召回明细（含拒绝原因） | 管理员 |
| `/companion memory import-history [--dry-run]` | 历史导入 | 管理员/私聊 |
| `/companion memory import-lili` | （M1 的 `import-lili` 保持不变；不导入 lili 记忆，因为原插件无长期记忆） | 管理员 |
| `/companion memory decay [--dry-run]` | 手动衰减/维护 | 管理员 |
| `/companion memory export [--redact]` | 导出 JSON（默认脱敏） | 管理员/私聊 |
| `/companion memory backup` | 备份 DB | 管理员 |
| `/companion memory rebuild [--dry-run]` | 重建 FTS/向量/嵌入（`memory_rebuild_enabled=false` 默认关） | 管理员/私聊 |

群聊中仅允许 `stats`/`why`/`explain`（且不打印记忆正文）；其余需私聊或管理员。

### 3.12 供 M3/M4 使用的内部接口（MemoryService）

```python
class MemoryService:
    async def capture_message(self, umo, role_id, *, sender_id, text, is_bot, channel, peer_id, msg_id, ts) -> None
    async def summarize_session(self, role_id, umo, *, force=False) -> dict
    async def recall(self, role_id, umo, query, *, top_k=None, budget_chars=None, purpose="reply") -> RecallResult
    async def compose_context(self, role_id, umo, query, *, max_chars=None) -> str      # M3 主动消息生成
    async def record_external_memory(self, payload: dict, *, idempotency_key: str) -> dict  # M3 主动消息写回
    async def remember(self, role_id, umo, content, *, subject_user_id="", audience="", sensitivity="", source="tool") -> dict
    async def forget(self, memory_id, *, all_scopes=False, actor="") -> bool
    async def maintenance(self, *, dry_run=False) -> dict
    async def stats(self) -> dict
```

- `payload` 字段：`role_id, umo, channel, peer_id, subject_user_id, audience, kind, content, sensitivity, cross_scene_safe, occurred_at, source, evidence, idempotency_key`；返回 `{"ok": bool, "memory_id": int, "reason": str}`。
- 幂等键：`sha1(role|umo|idempotency_key)` 存 `meta`（`memory.idem.<key>`），重复请求返回原 memory_id。
- M4 对外 HTTP/MCP 只暴露 `recall/compose_context/record_external_memory/remember/forget`，默认关闭；不在 M2 实现。

---

## 4. 配置项

### 4.1 新增键（M2）

D 组（记忆）：

| 键 | 类型 | 内部默认 | schema 默认 | 说明 |
|---|---|---|---|---|
| `memory_cross_group_enabled` | bool | `True` | `true` | 跨群聊记忆（需求②） |
| `memory_cross_private_group_enabled` | bool | `True` | `true` | 群聊/私聊互通（需求③） |
| `private_disclosure_enabled` | bool | `True` | `true` | 群聊显式披露通道总开关（关=private 永不进群） |
| `private_disclosure_require_at` | bool | `True` | `true` | 披露要求同主体主动 @（关闭后也接受叫名字） |
| `private_disclosure_persist_group` | bool | `False` | 留空 | 披露后该群免 @ 可提及（默认仅当次） |
| `memory_cross_platform_enabled` | bool | `False` | 留空 | 允许跨平台共享（默认关） |
| `subject_mention_enabled` | bool | `True` | `true` | 群聊主体在场含“最近被提及” |
| `subject_mention_recent_turns` | int | `2` | 留空 | 最近 N 轮提及视为在场 |
| `cross_session_recent_events_enabled` | bool | `True` | `true` | 跨会话近况块 |
| `cross_session_recent_hours` | int | `24` | 留空 | 跨会话近况回看小时 |
| `cross_session_recent_limit` | int | `6` | 留空 | 跨会话近况最多条数 |
| `capture_group_window_minutes` | int | `30` | 留空 | 群聊参与窗口（auto/engagement_only） |
| `write_min_confidence` | float | `0.55` | 留空 | 写入最低置信度 |
| `write_dedup_similarity` | float | `0.85` | 留空 | 写入去重相似度 |
| `sensitive_redaction_enabled` | bool | `True` | `true` | 敏感数据脱敏 |
| `memory_embed_secret_enabled` | bool | `False` | 留空 | secret 记忆生成 embedding |
| `memory_rebuild_enabled` | bool | `False` | 留空 | 重建/重建命令开关 |
| `memory_embedding_provider_id` | string | `""` | 留空 | embedding provider（空=首个可用） |
| `memory_rerank_provider_id` | string | `""` | 留空 | rerank provider（空=首个可用） |

F 组（注入，M1 已存在，M2 扩展）：

| 键 | 类型 | 内部默认 | schema 默认 | 说明 |
|---|---|---|---|---|
| `inject_persona_block_tokens` | int | `300` | 留空 | 人物卡/画像块预算 |
| `inject_cross_session_block_tokens` | int | `200` | 留空 | 跨会话近况块预算 |

> 默认值策略不变：schema 里数值/字符串/列表/对象全部留空（空=内部默认）；内部默认 `true` 的布尔在 schema 填 `true`（M1 已有约定）；M2 新增 7 个此类布尔（`memory_cross_group_enabled`、`memory_cross_private_group_enabled`、`private_disclosure_enabled`、`private_disclosure_require_at`、`subject_mention_enabled`、`cross_session_recent_events_enabled`、`sensitive_redaction_enabled`）。整体默认值全部完成后，再按你的设置统一调整。

### 4.2 语义关联的既有键

- `private_recall_enabled` / `group_recall_enabled`：渠道级召回总开关（私聊/群聊是否注入记忆），在新开关之上生效；关掉后该渠道完全不注入（包括 global）。
- `allow_group_public_in_private`：`memory_cross_private_group_enabled` 开启时的子规则（群公开记忆→成员私聊）；默认 true。
- `cross_window_group_to_group_enabled` / `cross_window_group_to_private_enabled` / `cross_window_private_to_group_enabled`：**捕获连续性**上下文，不是召回开关；生效条件 = 自身 AND 对应总开关。
- `allow_self_timeline_everywhere`：global 自我时间线全场景；false 时仅来源会话。
- `enable_acl_rules` / `hide_pending_review`：可选 ACL 规则表 / 隐藏待审；默认 true。

### 4.3 D 组完整键清单（M2 实现后共 179 项）

`★` = 常用项。默认 `true` 的内部布尔在 schema 为 `true`，其余 schema 留空。以下为内部默认值（`core/defaults.py`）：

```text
# ── 跨会话与可见性（新增）──
★ memory_cross_group_enabled: true
★ memory_cross_private_group_enabled: true
★ private_disclosure_enabled: true
★ private_disclosure_require_at: true
  private_disclosure_persist_group: false
  memory_cross_platform_enabled: false
★ private_recall_enabled: true
★ group_recall_enabled: true
  allow_group_public_in_private: true
  allow_self_timeline_everywhere: true
  enable_acl_rules: true
  hide_pending_review: true
  subject_mention_enabled: true
  subject_mention_recent_turns: 2
★ cross_session_recent_events_enabled: true
  cross_session_recent_hours: 24
  cross_session_recent_limit: 6
  memory_embed_secret_enabled: false

# ── 捕获 ──
★ memory_enabled: true
★ capture_user_messages: true
★ capture_bot_responses: true
★ capture_min_chars: 2
★ capture_private_enabled: true
★ capture_group_enabled: true
★ capture_group_mode: "auto"          # auto / engagement_only / keywords
  capture_group_keywords: ""
  capture_group_window_minutes: 30
  extract_stable_facts: true
  record_relationship_edges: true
  relax_mention_policy: false
  source_retention_days: 7

# ── 守卫 ──
★ low_information_guard_enabled: true
  low_information_gap_minutes: 20
  suppress_memory_on_low_information: false
★ topic_shift_guard_enabled: true
  topic_shift_guard_recent_events: 6
  suppress_memory_on_topic_shift: false
★ recent_fact_guard_enabled: true
  recent_fact_guard_hours: 3
  recent_fact_guard_event_limit: 24
  recent_fact_guard_max_items: 4
  group_actor_relevance_guard_enabled: true
  cross_window_recent_continuity_enabled: true
  cross_window_recent_minutes: 120
  cross_window_recent_event_limit: 6
  cross_window_group_to_private_enabled: true
  cross_window_private_to_group_enabled: true
  cross_window_group_to_group_enabled: true
  cross_window_excluded_groups: ""

# ── 总结 ──
★ summary_enabled: true
★ summary_min_events: 8
★ summary_trigger_interval_minutes: 30
  summary_max_events_per_summary: 40
  summary_max_input_chars: 6000
  summary_max_summary_chars: 1200
  summary_evidence_events: 12
  summary_coalesce_quiet_seconds: 0
  summary_coalesce_max_wait_seconds: 600
  summary_max_retries: 3
  summary_retry_backoff_seconds: 60
  summary_max_calls_per_session_hour: 24
  summary_max_concurrent_calls: 1
  summary_daily_max_calls: 0
  summary_daily_max_tokens: 0
  summary_failure_circuit_threshold: 5
  summary_quarantine_auto_retry_days: 7
  summary_worthiness_gate_enabled: true
  summary_self_experience_enabled: true
  summary_self_experience_max_chars: 200
  summary_topic_segmentation_enabled: true
  summary_auto_drain_enabled: true

# ── 断言/写入校验 ──
★ assertions_enabled: true
  assertions_max_per_batch: 6
  write_min_confidence: 0.55
  write_dedup_similarity: 0.85
  sensitive_redaction_enabled: true

# ── 检索 ──
★ retrieval_enabled: true
★ retrieval_mode: "auto"              # auto / keyword / embedding
★ retrieval_top_k: 8
★ retrieval_max_chars: 4000
★ retrieval_max_item_chars: 240
★ retrieval_embedding_enabled: true
  retrieval_embedding_weight: 0.55
  retrieval_embedding_top_k: 32
  retrieval_embedding_score_threshold: 0.3
  retrieval_embedding_timeout_ms: 2000
  retrieval_rerank_enabled: true
  retrieval_rerank_candidate_limit: 32
  retrieval_rerank_timeout_ms: 2000
  retrieval_mmr_redundancy_weight: 0.35
  retrieval_dedupe_content_ratio: 0.85
  retrieval_scope_bonus_scale: 0.2
  retrieval_keyword_fallback_min_fts_candidates: 80
  retrieval_recall_latency_budget_ms: 0
  retrieval_fuzzy_correction_enabled: true
  retrieval_temporal_llm_fallback_enabled: false
  memory_embedding_provider_id: ""
  memory_rerank_provider_id: ""
  recall_gate_mode: "auto"
  recall_gate_timeout_seconds: 1.2

# ── 核心记忆 ──
★ core_memory_enabled: true
  core_max_blocks: 12
  core_max_chars: 1200
  core_max_block_chars: 0
  core_auto_distill_enabled: true
  core_auto_distill_max_blocks: 6
  core_auto_distill_min_salience: 0.45
  core_llm_management_enabled: true
  core_llm_management_mode: "explicit_only"
  core_include_updated_date: false
  core_session_freeze_idle_seconds: 1800
  core_consolidator_enabled: false
  core_consolidator_interval_minutes: 0
  core_consolidator_lookback_hours: 48
  core_content_filter_patterns: ""

# ── 人物卡 ──
★ persona_memory_enabled: true
  persona_memory_max_chars: 420
  persona_memory_max_items: 6
  persona_memory_max_item_chars: 90
  persona_imprint_keep_forever: true
  persona_weight_enabled: true
  persona_absorb_enabled: true
  group_regulars_enabled: true
  group_regulars_limit: 12

# ── 注入 ──
★ memory_injection_enabled: true
  inject_top_k: 8
  inject_max_chars: 4000
  inject_max_item_chars: 240
  inject_include_raw_events: false
  inject_temporal_aggregate_max_chars: 3600
  inject_tone_abstraction_enabled: true
  inject_empty_recall_notice: false
  injection_logs_enabled: true
  humanization_enabled: true
  vivid_full_days: 180
  vivid_fuzzy_days: 540
  fuzzy_impression_max_items: 2
  no_recall_hint_enabled: true

# ── 维护 ──
★ decay_enabled: true
  decay_after_days: 90
  decay_idle_days: 45
  decay_score_threshold_percent: 65
  decay_max_importance_percent: 74
  decay_fade_floor_percent: 25
  decay_archive_without_summary: true
  decay_summary_chars: 900
  decay_scan_limit: 2000
  decay_interval_hours: 24
★ backup_enabled: true
  backup_retention_days: 7
  backup_max_total_mb: 512
  retention_raw_event_days: 30
  retention_summarized_timeline_days: 30
  retention_injection_log_days: 14
  wal_checkpoint_interval_seconds: 1800
  reinforcement_heat_decay_enabled: true
  reinforcement_heat_half_life_days: 30

# ── 工具 ──
★ memory_tools_enabled: true
  tool_remember_enabled: true
  tool_recall_enabled: true
  tool_notes_enabled: true
  tool_people_enabled: true
  tool_reconstruction_enabled: false
  allow_group_remember: false
  memory_rebuild_enabled: false

# ── 画像 ──
★ portrait_enabled: true
  portrait_min_evidence: 2
  portrait_daily_success_limit: 3
  portrait_daily_attempt_limit: 6
  portrait_update_window_start_hour: 3
  portrait_update_window_end_hour: 5
  portrait_usage_min_confidence: 0.75
  portrait_inferred_freshness_days: 90

# ── 历史导入 ──
★ history_import_enabled: true
  history_import_private_only: true
  history_import_max_sessions: 0

# ── 知识图谱（可选，默认关，M2.3 末尾最小实现）──
  knowledge_graph_enabled: false
  knowledge_graph_max_nodes: 200
  knowledge_graph_inject_limit: 3
```

> 说明：D 组键与 [DESIGN.md](DESIGN.md) §10 D 基本一致；本方案新增 16 个 D 组键与 2 个 F 组键，并把“可见性”小节改为“跨会话与可见性”。

---

## 5. 里程碑与版本（M2 = 1.0.0-beta.2）

| 阶段 | 内容 | 估算 | 验收 |
|---|---|---|---|
| **M2.1 存储与写入** | schema v2 迁移；`memory/` 包（store/capture/guards/summarizer/assertions/classify/dedup）；受众推导与 `decide_visibility`（含显式披露）；真人式统一合并；事件捕获钩子；总结 worker | ~3.0k 行 | 事件→总结→记忆/断言落库；跨会话受众分类与披露判定正确；重试/熔断/限流生效；不阻塞回复 |
| **M2.2 检索与注入** | FTS bigram；embedding/rerank 接入与降级；融合打分/MMR/新鲜度/person bonus/scope bonus；recall gate；分槽注入（核心/人物卡/相关/未完成/最近/跨会话近况）；显式披露注入；核心记忆冻结；注入日志 | ~2.6k 行 | 召回按 2.5 矩阵严格过滤；分槽预算与裁剪正确；`why/explain` 可解释；前缀缓存稳定 |
| **M2.3 核心/人物/维护/工具/命令/导入** | 核心记忆蒸馏与管理；人物卡/画像；未完成话题；衰减/归档/保留/备份；LLM 工具；`/companion memory` 命令组；历史导入；导出/重建；知识图谱最小实现（默认关） | ~2.0k 行 | 命令可用且权限正确；衰减/备份/导入幂等；工具读写遵守受众；现有命令不回归 |
| **M2.4 集成与验收** | M3 内部接口（`compose_context`/`record_external_memory`）；2×2 开关矩阵 + 显式披露测试；隐私红线不变量；性能预算测试；README/CHANGELOG/DESIGN 更新；版本 `1.0.0-beta.2`、tag、push | ~1.0k 行 + 测试 | 新增测试 ≥120（总计 ≥260）；现有 142 不回归；p95 延迟达标；文档完整 |

---

## 6. 测试计划（重点：跨会话）

1. **矩阵表驱动**：`（cross_group, cross_private_group）×（来源：同会话/其它群/私聊/本群成员私聊）× audience × 主体在场/safe`，断言 `decide_visibility` 的 `(allowed, reason)`。
2. **隐私红线**：`private/secret` 常规轮不进群、仅同主体 @ 要求时披露（secret 需许可词）；私聊 U 看不到 V 的 `user` 记忆；非成员私聊看不到群记忆（除非 safe/主体）；群聊主体不在场时 `user` 记忆不出现（safe 除外）。
3. **开关回退**：两开关关闭 vs 单开 vs 双开的行为快照；`private_recall_enabled/group_recall_enabled` 关闭时完全不注入。
4. **写入分类与受众推导**：私聊敏感 → `private`；群聊敏感 → `private`；私聊普通→`user`、群公开→`group`；`secret` 强制；`cross_scene_safe` 只由明确指令/公开/管理员设置；双开关下合并后受众按 2.6 重算。
5. **去重合并**：双开关下跨受众统一合并为一条 + `memory_sessions` provenance；单开关/双关按边界分开；`sensitivity` 取更严；冲突 supersede。
6. **跨会话近况**：来源标签、24h/6 条/200 token 上限、门控与当前会话事件互不污染。
7. **检索降级**：无 embedding → 关键词；embedding 超时/异常 → 冷却回退；rerank 不可用；FTS 中文 bigram；空召回。
8. **注入**：分槽预算/裁剪顺序、硬上限、核心冻结、temp part 不写历史、`system_prompt` 只在 hash 变化时追加。
9. **异步/可靠性**：总结不阻塞 `on_llm_request`；LLM 失败重试/熔断/隔离；队列满丢弃；terminate flush。
10. **命令/权限**：管理员/私聊/群聊限制；群聊不打印正文。
11. **迁移**：v1→v2 幂等（重复执行）；FTS 重建；现有 M1 数据保留；lili 迁移不回归。
12. **历史导入**：幂等、游标、私聊/群聊 audience 默认、dry-run。
13. **性能**：on_llm_request 额外耗时 p95（无 embedding < 500ms；有 embedding/rerank 上限受超时保护）、DB 体积/索引命中。
14. **显式披露**：同主体 @ + 请求 + 私聊指代/许可 → 放行对应 `private` 记忆；无 @、非主体、无请求/无指代（“@bot 说说今天天气”）、secret 无许可词 → 拒绝；披露仅当次（默认）；`private_disclosure_persist_group=true` 时仅该群可提及；不改变受众/sensitivity；注入包装为披露专用。

---

## 7. 决策记录（已确认，m01221）

| # | 问题 | 你的决定 | 落地方案 |
|---|---|---|---|
| 1 | 受众默认值 | **修改**：非敏感个人信息默认 `user`；敏感/亲密/明确保密默认 `private`——**可以进群但不主动在群里提及，只有同主体主动 @ 让说时才能说出来** | 2.3.1 显式披露通道；2.5 `EXPLICIT_DISCLOSURE`；`private_disclosure_*` 配置；测试 14 |
| 2 | 跨群聊 | 同意 | `group` 受众跨群直接可见（`cross_group`）；`user` 受众需主体在场或 safe |
| 3 | 群→私聊 | 同意 | 仅群成员/主体/safe；`allow_group_public_in_private` |
| 4 | 主体在场 | 同意：最近 2 轮被提及算在场 | `subject_mention_enabled=true`、`subject_mention_recent_turns=2` |
| 5 | 跨会话近况块 | 保留独立注入 | `cross_session_recent_events_enabled=true`、24h/6 条/200 token |
| 6 | 去重合并 | **修改**：两个新开关都开启时按真人式统一记忆 | 2.6 跨受众合并 + `audience` 推导；单开关/双关按边界分开 |
| 7 | 平台/角色边界 | 同意 | 同 role+platform；跨平台默认关 |
| 8 | 命令/隐私 | 同意 | 群聊不打印正文；search/list/forget 需私聊或管理员；export 默认脱敏 |
| 9 | 群聊捕获默认 | `capture_group_mode=auto` | 已定 |
| 10 | 知识图谱 | M2 只保留默认关的最小实现 | `knowledge_graph_enabled=false`；M2.3 末尾最小实现 |
| 11 | LLM 成本 | 按方案 | 主 provider 默认、`memory_llm_provider_id` 可覆盖；每日上限正式默认值等整体完成后统一调 |
| 12 | 流程 | 按方案 | 先提交方案文档，再 M2.1→M2.4，版本 `1.0.0-beta.2`，每阶段提交/汇报，最终 tag+push |

**默认值策略**：按你此前要求，schema 中数值/字符串/列表/对象继续留空（空=内部默认）；内部默认 `true` 的布尔在 schema 填 `true`（否则 WebUI 无法关闭）。M2 结束后你把所有设置一起给我，再统一调整。

---

## 8. 附：跨会话判定测试用例示例

| # | 开关（cross_group / cross_private_group） | 来源 | audience / subject / safe | 当前会话 | 期望 |
|---|---|---|---|---|---|
| 1 | 开 / 开 | 群 A | group | 群 A | 允许 `SAME_GROUP` |
| 2 | 开 / 开 | 群 A | group | 群 B | 允许 `CROSS_GROUP` |
| 3 | 关 / 开 | 群 A | group | 群 B | 拒绝 `CROSS_GROUP_OFF` |
| 4 | 开 / 开 | 群 A | group | 私聊 U∈A | 允许 `GROUP_TO_PRIVATE` |
| 5 | 开 / 开 | 群 A | group | 私聊 V∉A，非主体，非 safe | 拒绝 `NOT_GROUP_MEMBER` |
| 6 | 开 / 开 | 群 A | user/X，X 在场 | 群 A | 允许（同群） |
| 7 | 开 / 开 | 群 A | user/X | 群 B，X 不在场且非 safe | 拒绝 `SUBJECT_ABSENT` |
| 8 | 开 / 开 | 群 A | user/X | 群 B，X 在场 | 允许 `CROSS_GROUP` |
| 9 | 开 / 开 | 私聊 X | user/X | 群 G，X 在场 | 允许 `CROSS_CHANNEL` |
| 10 | 开 / 开 | 私聊 X | user/X | 群 G，X 不在场且非 safe | 拒绝 `SUBJECT_ABSENT` |
| 11 | 开 / 关 | 私聊 X | user/X | 群 G，X 在场 | 拒绝 `CROSS_CHANNEL_OFF` |
| 12 | 开 / 开 | 私聊 X | private/X | 群 G，X 在场，无披露 | 拒绝 `EXPLICIT_DISCLOSURE_REQUIRED` |
| 13 | 开 / 开 | 私聊 X | user/X | 私聊 Y≠X | 拒绝 `OTHER_USER_PRIVATE` |
| 14 | 开 / 开 | 群 A | user/X | 私聊 X | 允许 `GROUP_TO_PRIVATE`（主体=成员） |
| 15 | 开 / 开 | 任意 | global | 任意 | 允许 `GLOBAL` |
| 16 | 开 / 开 | 群 A | group | 群 B | 允许 `CROSS_GROUP`（group 不看主体） |
| 17 | 开 / 开 | 私聊 X | private/X | 群 G，X @bot“把我私聊说的告诉大家” | 允许 `EXPLICIT_DISCLOSURE` |
| 18 | 开 / 开 | 私聊 X | private/X | 群 G，Y @bot“说说 X 的私事” | 拒绝 `DISCLOSURE_NOT_SUBJECT` |
| 19 | 开 / 开 | 私聊 X | secret/X | 群 G，X @bot“说说我的秘密”（无许可词） | 拒绝 `EXPLICIT_PERMISSION_REQUIRED` |
| 20 | 开 / 开 | 私聊 X | secret/X | 群 G，X @bot“我的秘密可以告诉大家” | 允许 `EXPLICIT_DISCLOSURE` |
| 21 | 开 / 开 | 私聊 X | private/X | 群 G，X @bot“说说今天天气” | 拒绝 `EXPLICIT_DISCLOSURE_REQUIRED`（无请求指代） |
| 22 | 关 / 开 | 私聊 X | private/X | 群 G，X @bot 明确请求 | 允许 `EXPLICIT_DISCLOSURE`（披露通道独立于互通开关，可被 `private_disclosure_enabled` 关闭） |
