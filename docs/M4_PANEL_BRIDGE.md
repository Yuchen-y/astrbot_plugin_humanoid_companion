# M4 Web 面板、桥接 API 与导出导入（1.0.0-beta.4）

> 状态：**已实现**（v1.0.0-beta.4，2026-12-25）。
> 对应设计：[docs/DESIGN.md](DESIGN.md) §9.3（Web 面板）、§9.4（桥接 API）、§10.4（数据目录/备份/迁移）、§11（里程碑 M4）。
> 配置组：G 组 14 项（`bridge_enabled`、`external_api_*`、`panel_*`、`log_*`、`why_enabled`、`self_check_enabled`、`migration_backup`）。

## 1. 模块（`web/` 新包 + `views/panel/`）

| 文件 | 职责 |
| --- | --- |
| `web/transfer.py` | 导出/导入：`export_bundle(plugin, redact=...)`、`write_export`、`import_bundle`、`import_file`、`list_exports`；`EXPORT_SCHEMA="humanoid_companion.export.v1"` |
| `web/bridge.py` | 插件间桥接：`CompanionBridge`（`get_state/get_relation/get_schedule/get_memories/add_memory/proactive_pause/proactive_resume/on_event/dispatch/list_methods`）、`get_plugin(context)`、`get_bridge(context)`、`run_sync` |
| `web/panel.py` | 面板服务：`PanelService`（`overview/memories/memory_search/proactive_view/proactive_action/config_view/config_update/transfer_view/diagnostics`）+ `register(context)` 注册 9 条 Web API |
| `web/external.py` | 外部 HTTP API（默认关）：`ExternalApi.dispatch/start/stop/status`，可选本地监听（`external_api_port>0`），token 校验 |
| `views/panel/index.html` | AstrBot 插件页面（`metadata.yaml` `views:` 声明，`target: plugin_page`）：概览/记忆/主动消息/事件/角色/配置/迁移与备份/自检 八个标签页 |
| `web/__init__.py` | 统一导出 |

`main.py` 在 `_build` 末尾创建 `plugin.bridge`、`plugin.panel`、`plugin.external`；`initialize()` 启动心跳后注册面板 API 并启动外部 API；`terminate()` 停止外部 API。

## 2. 桥接 API（`plugin.bridge`，默认开）

其他插件/工具获取实例的方式：

```python
star = context.get_registered_star("astrbot_plugin_humanoid_companion")
plugin = star.star_cls          # 或 web.bridge.get_plugin(context)
result = plugin.bridge.get_state("aiocqhttp:FriendMessage:10001")
```

| 方法 | 说明 | 返回 |
| --- | --- | --- |
| `get_state(umo)` | 关系/状态/情绪/日程/主动消息暂停/记忆开关摘要 | `{ok, role_id, user_id, umo, is_group, now, state, mood, schedule, ...}` |
| `get_relation(umo)` | 关系数值（私聊 umo；不存在时按默认值创建） | `{ok, user_id, affinity, trust, intimacy, libido, aggression, mood, energy, social_energy, relation_stage, last_talk_at, last_proactive_at, no_reply_streak}` |
| `get_schedule(umo)` | 今日日程与当前/下一时段 | `{ok, role_id, now, current, next, slots}` |
| `get_memories(umo, query, top_k=5)` | 经可见性门控的检索（走 `MemoryService.search`） | `{ok, role_id, query, hits:[{id, content, kind, audience, sensitivity, score, reason}], count}` |
| `add_memory(umo, content, about="user", audience="", sensitivity="", kind="fact", idempotency_key="")` | 写入一条外部记忆（`source="bridge"`，经 `MemoryWriter.remember` 去重/收紧受众） | `{ok, memory_id, action, reason}` |
| `proactive_pause(umo, reason)` / `proactive_resume(umo)` | 暂停/恢复主动消息（持久化在 `meta.proactive_paused_map`，写审计日志） | `{ok, umo, paused, reason}` |
| `on_event(payload)` | 外部事件接入：写 `events`（`source="bridge"`） | `{ok, event_id}` |
| `dispatch(name, **kwargs)` | 按方法名分发 | 同上 |
| `list_methods()` | 列出方法名 | `{ok, methods}` |

- 所有方法 **不抛异常**：失败返回 `{"ok": False, "error": "..."}`。
- `bridge_enabled=false` 时全部返回 `{"ok": False, "error": "桥接已关闭（bridge_enabled=false）"}`。

## 3. 外部 HTTP API（`plugin.external`，默认关）

`external_api_enabled=false` 时 `dispatch` 一律 `403`；启用后若配置了 `external_api_token`，请求头需带 `Authorization: Bearer <token>`（否则 `401`）。

| 方法 | 路径 | 参数 | 说明 |
| --- | --- | --- | --- |
| GET | `/health` | — | 健康检查 |
| GET | `/state` | `umo` | 同 `bridge.get_state` |
| GET | `/relation` | `umo` | 同 `bridge.get_relation` |
| GET | `/schedule` | `umo` | 同 `bridge.get_schedule` |
| GET | `/memories` | `umo`, `query`, `top_k` | 同 `bridge.get_memories` |
| POST | `/remember` | `{umo, content, about, kind, idempotency_key}` | 同 `bridge.add_memory` |
| POST | `/proactive/pause` | `{umo, reason}` | 暂停主动消息 |
| POST | `/proactive/resume` | `{umo}` | 恢复主动消息 |

- `external_api_host`（默认 `127.0.0.1`）、`external_api_port`（0 = 不监听，仅提供 `dispatch`）。端口 >0 时 `start()` 启动后台 `ThreadingHTTPServer`（守护线程），`stop()` 关闭。
- 默认只监听回环地址；对外暴露时请务必设置 token。

## 4. Web 面板

- 启用 `panel_enabled=true` 时，`initialize()` 通过 `context.register_web_api(route, handler, methods, desc)` 注册 22 条路由（前缀 `panel_route_prefix`，默认 `/astrbot_plugin_humanoid_companion`）：

| 路由 | 方法 | 说明 |
| --- | --- | --- |
| `/panel/overview` | GET | 概览：版本、开关、数据库/关系/记忆/日程/主动消息摘要 |
| `/panel/memories` | GET | 记忆列表（`query`、`limit`、`role_id`）+ 核心记忆 + 未完成话题 + 人物 + 归档/审计 |
| `/panel/memory/search` | GET | 记忆检索（`query`、`top_k`、`role_id`） |
| `/panel/memory/restore` | POST | 恢复归档/被取代的记忆（`id`、`role_id`） |
| `/panel/memory/audit` | GET | 记忆审计日志（`limit`） |
| `/panel/events` | GET | 最近事件（`role_id`、`limit`、`kind`） |
| `/panel/proactive` | GET | 主动消息账本、预算、群状态、暂停状态、上次发送 |
| `/panel/proactive/action` | POST | `{action: pause|resume|preview|trigger, umo, reason}` |
| `/panel/config` | GET | 配置项列表（`group`、`search`、`scope=general|role`、`role_id`；角色视图只显示角色作用域键并显示覆盖值/是否显式；敏感键打码） |
| `/panel/config/update` | POST | `{values: {...}, scope?, role_id?}`：类型转换后写入并保存（角色视图写 `roles.persona_json` 覆盖，未知键进 `ignored`） |
| `/panel/transfer` | GET | 数据目录、导出文件列表、备份状态 |
| `/panel/backup` | POST | 立即备份（`db.backup`） |
| `/panel/backup/download` | POST | 下载备份（`{name}`，仅 `backups/*.db`，返回 base64） |
| `/panel/import` | POST | 导入：`bundle`/`data`/`name`（导出包）、`db_b64`/`file_b64`/`data_b64`（`.db` 备份）、`dry_run` |
| `/panel/roles` | GET | 角色列表、绑定、默认角色、各角色数据量 |
| `/panel/roles/create` | POST | 创建角色（`role_id`、`name`、`make_default`） |
| `/panel/roles/rename` | POST | 角色改名（`default` 可改名） |
| `/panel/roles/default` | POST | 设为默认角色（写 `role_bindings["*"]`） |
| `/panel/roles/bind` | POST | 绑定 QQ→角色 |
| `/panel/roles/unbind` | POST | 解绑 QQ |
| `/panel/roles/delete` | POST | 删除角色（已绑定或有数据拒绝） |
| `/panel/diagnostics` | GET | 自检：配置、数据库、完整性、数据目录、记忆、主动消息、LLM 预算、桥接 |

- 页面文件 `views/panel/index.html`，由 `metadata.yaml` 的 `views:` 声明（`name: panel`、`target: plugin_page`），从 AstrBot 插件页打开；页面通过 `window.AstrBotPluginView.apiGet/apiPost`（`AstrBotPluginPage` 为别名）访问上述接口，未检测到宿主桥接时显示提示。
- **桥接时序（`1.0.0-beta.6` 修复）**：AstrBot 宿主把 `<script src="/api/plugin/page/bridge-sdk.js?asset_token=...">` 追加在 `</body>` 前，位于页面自身脚本之后；因此页面脚本必须是 `<script type="module">`（延迟到解析结束后执行），并在调用前轮询等待 `window.AstrBotPluginView` 就绪 + `await bridge.ready()`。旧的同步内联 `<script>` 会因 `bridge === undefined` 直接落到「未检测到桥接」提示。
- bridge endpoint 不带插件名、不带前导 `/`（宿主拼成 `/api/v1/plugins/extensions/<plugin>/<endpoint>`，并自行去掉前导 `/`）；页面统一经 `ep()` 归一化。
- 局域网访问：面板视图与 API 都走 AstrBot Dashboard 的同源路由，局域网 IP 访问 `http://<host>:6185/#/plugin-view/<plugin>/panel` 与本机行为一致（无需额外放行）；若仍显示桥接提示，先刷新页面（响应头 `Cache-Control: no-store`，不会命中缓存），再检查浏览器控制台。
- `panel_enabled=false` 时仍注册 API（返回 `panel_enabled: false`），页面只显示关闭提示。
- 敏感配置键（含 `token`/`secret`/`password`/`api_key`/`cookie`）读取时打码为 `***已设置***`。

## 5. 导出与导入

### 导出

- `/companion export`：写出 `data_dir/exports/export_<ts>.json`（配置 + 记忆 + 核心记忆 + 未完成话题 + 统计 + 元数据，**含正文**）。
  - `/companion export --redact`：脱敏导出（记忆/核心记忆正文置空并标 `redacted: true`）。
- `/companion memory export [--redact|--full]`：记忆包（默认脱敏）。
- 导出文件结构（`schema: humanoid_companion.export.v1`）：
  - `config`：仅包含已知配置键（`core/defaults.py` `TYPES`）的显式值；
  - `memories[]`：`role_id/user_id/subject_user_id/kind/content/audience/sensitivity/cross_scene_safe/origin_*/canonical_key/fingerprint/importance/confidence/durability/occurred_at/status`；
  - `core_blocks[]`、`open_loops[]`、`meta`（`lili_migration`、`schema_version`）、`stats`。

### 导入

- `/companion import <文件路径|JSON 文本> [--dry-run]`；`/companion memory import` 等。
- `import_bundle(plugin, data, dry_run=False)` 顺序：
  1. 非 dry-run 时先备份数据库（`migration_backup=true` → `backups/pre_import_<ts>.db`）；
  2. 配置：`config.import_values` + `save` + `reload_persona`；
  3. 核心记忆 `store.upsert_core_block`；
  4. 未完成话题 `store.add_open_loop`；
  5. 记忆：`store.insert_memory(Memory(...))`，按 `count_memories` 前后差判断是否新增（指纹幂等）；脱敏/空内容跳过并计入 `skipped`。
- 返回：`{ok, dry_run, config, memories, core_blocks, open_loops, skipped, backup, errors}`。
- 导入是**幂等**的：重复导入同一份导出不会重复写入（指纹/相似度合并）。

## 6. 命令（M4 新增/更新）

| 命令 | 说明 |
| --- | --- |
| `/companion export [--redact]` | 导出配置与统计 JSON（`--redact` 脱敏） |
| `/companion import <文件|JSON> [--dry-run]` | 导入配置与记忆（管理员；导入前自动备份） |
| `/companion bridge [methods|state|relation|memories|pause|resume]` | 桥接 API 调试（管理员） |
| `/companion memory export [--redact|--full]` | 导出记忆包 |

## 7. 数据安全与回滚

- 导入前自动备份（`migration_backup`）；备份位于 `data_dir/backups/`（`/companion backup`、`maintenance.backup` 同一目录）。
- 导出文件在 `data_dir/exports/`，`data/` 已 `.gitignore`，不入库。
- 脱敏导出可用于分享/排障；完整导出请妥善保管。
- 回滚：停用插件 → 用 `backups/pre_import_<ts>.db` 覆盖 `companion.db`（或恢复 `lili_state`）→ 重新启用。

## 8. 已知限制

- 面板页面为单文件原生 JS（无构建步骤），实现上述 22 个接口的可视化：概览卡片可跳转角色/记忆/事件页，主动/群聊/记忆类卡片跳转配置页并高亮配置项，配置页分通用/角色配置项，备份可下载、导入支持 .json 与 .db；复杂交互（图表、分页）从简。
- 外部 HTTP API 为轻量 `ThreadingHTTPServer`，无 TLS、无限流；默认只监听 `127.0.0.1`，不监听时仅 `dispatch` 可用。
- 面板依赖 AstrBot 4.30.4 的 `register_web_api` 与插件页面桥接（`window.AstrBotPluginPage` / `window.AstrBotPluginView`）；低版本宿主可能无法打开页面，但 API 数据与桥接仍可用。
- 导入仅恢复配置/记忆/核心记忆/未完成话题，不恢复关系数值、日程、账本等运行时状态（这些由运行时重建）。
- 未做真机 24h 观察（当前环境无真实 QQ/LLM 凭据），面板与桥接在本地测试与 AstrBot 配置对象上验证。
