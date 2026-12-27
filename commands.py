"""`/companion`（别名 `/伴侣`）命令组。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .core.errors import explain_detail
from .core.textutil import truncate
from .roleplay.persona import PERSONA_FIELDS
from .roleplay.state import energy_band, mood_tag, social_band

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

HELP_TEXT = """【伴侣插件命令】
/companion status [@用户]      查看角色/关系/情绪/精力/日程
/companion why                 查看上次注入与最近一次主动消息判定
/companion state [@用户]       查看关系数值
/companion state set <字段> <值>  修正关系数值（管理员）
/companion schedule            查看今日日程
/companion schedule refresh    重新生成今日日程（管理员）
/companion persona show [角色ID]  查看角色卡（默认当前用户所属角色；default 即全局配置）
/companion persona edit <字段> <内容> [角色ID]  修改角色卡（管理员；非 default 角色写入该角色覆盖）
/companion persona reload      重新加载配置（管理员）
/companion import-lili [--dry-run]  迁移 lili_state 配置与状态（管理员）
/companion self-check          配置/数据库/模型/目录自检
/companion export [--redact]   导出配置/记忆/核心记忆/未完成话题（管理员）
/companion import <文件|JSON> [--dry-run]  导入导出包（管理员；自动先备份）
/companion backup              备份数据库（管理员）
/companion bridge <methods|state|relation|memories|pause|resume>  桥接 API 调试（管理员）
/companion config export|import|reset|preset <名称>（管理员）
/companion memory search <关键词>  搜索记忆（管理员；群聊不显示正文）
/companion memory list [N]     最近记忆（管理员）
/companion memory explain <id> 解释某条记忆的可见性与来源（管理员）
/companion memory stats        记忆统计
/companion memory core [add|del|pin]  核心记忆管理（管理员）
/companion memory forget <id>  删除一条记忆（管理员）
/companion memory restore <id> 恢复归档/被取代的记忆（管理员）
/companion memory archived [N] 查看已归档记忆（管理员）
/companion memory audit [N]    查看记忆审计日志（管理员）
/companion memory import-history [--dry-run]  导入宿主历史会话（管理员）
/companion memory decay [--dry-run]  记忆衰减与归档（管理员）
/companion memory backup       备份记忆数据库（管理员）
/companion memory backup verify|restore [路径]  校验/恢复记忆备份（管理员）
/companion memory drain [N]    立即补做积压会话总结（管理员）
/companion memory export [--redact|--full]  导出记忆包（管理员；默认脱敏）
/companion memory kg [list|add <主语> <关系> <宾语>|clear]  知识图谱（默认关；管理员）
/companion proactive [status|on|off|trigger|preview|budget|explain]  主动消息（管理员）
/companion role [list]         查看角色、默认角色与 QQ 绑定（管理员）
/companion role create <角色ID> [显示名] [--default]  创建角色；--default 同时设为默认（管理员）
/companion role rename <角色ID> <名称>  给角色改显示名（含内置角色；管理员）
/companion role change-id <旧ID> <新ID>  修改角色 ID，迁移该角色全部数据与绑定（管理员）
/companion role default <角色ID>  设为默认角色（未绑定 QQ 使用；管理员）
/companion role bind <QQ> <角色ID>  把 QQ 绑定到角色（管理员）
/companion role unbind <QQ>    解绑 QQ 的角色（管理员）
/companion role delete <角色ID> [--force]  删除角色（自动解绑；--force 连同数据清理；管理员）
/companion group [status|on|off|list]  群聊主动状态（管理员）
/companion history import [--dry-run]  导入宿主历史会话（同 memory import-history）
/companion debug on|off        开关调试日志（管理员）
/companion help                本帮助"""

STATE_FIELDS = {
    "affinity": "好感",
    "trust": "信任",
    "intimacy": "亲密",
    "libido": "性欲",
    "aggression": "攻击性",
    "mood": "心情",
    "energy": "精力",
    "social_energy": "社交能量",
    "lewdness": "淫乱度",
    "depravity": "恶堕值",
    "relation_stage": "关系阶段",
    "no_reply_streak": "未回复计数",
    "cooling_until": "冷静期截止(时间戳)",
}


def _sender_id(event: Any) -> str:
    for getter in ("get_sender_id",):
        fn = getattr(event, getter, None)
        if callable(fn):
            try:
                val = fn()
                if val:
                    return str(val)
            except Exception:
                pass
    try:
        return str(event.message_obj.sender.user_id)
    except Exception:
        return ""


def _umo(event: Any) -> str:
    try:
        return str(event.unified_msg_origin)
    except Exception:
        return ""


def _is_group(event: Any) -> bool:
    try:
        if event.get_group_id():
            return True
    except Exception:
        pass
    return "GroupMessage" in _umo(event)


def _mentioned_ids(event: Any) -> list[str]:
    ids: list[str] = []
    try:
        for comp in event.message_obj.message or []:
            name = comp.__class__.__name__
            if name == "At":
                qq = str(getattr(comp, "qq", "") or "")
                if qq and qq != "all":
                    ids.append(qq)
    except Exception:
        pass
    return ids


class CompanionCommands:
    """命令分发。所有方法返回纯文本。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    # ------------------------------------------------------------------ 工具
    @property
    def config(self):
        return self.plugin.config

    @property
    def db(self):
        return self.plugin.db

    def _is_admin(self, event: Any) -> bool:
        uid = _sender_id(event)
        admins = [str(a).strip() for a in self.config.get_list("admin_ids") if str(a).strip()]
        if admins:
            return uid in admins
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    def _target_uid(self, event: Any, tokens: list[str]) -> str:
        for t in tokens:
            if t.isdigit() and len(t) >= 5:
                return t
        ids = _mentioned_ids(event)
        if ids:
            return ids[0]
        return _sender_id(event)

    # ------------------------------------------------------------------ 入口
    async def handle(self, event: Any, args_text: str) -> str:
        tokens = (args_text or "").split()
        if not tokens:
            return HELP_TEXT
        cmd = tokens[0].lower()
        rest = tokens[1:]
        try:
            if cmd in ("help", "?", "帮助"):
                return HELP_TEXT
            if cmd == "status":
                return self.cmd_status(event, rest)
            if cmd == "why":
                return self.cmd_why(event)
            if cmd == "state":
                return self.cmd_state(event, rest)
            if cmd == "schedule":
                return await self.cmd_schedule(event, rest)
            if cmd == "persona":
                return self.cmd_persona(event, rest)
            if cmd == "import-lili":
                return await self.cmd_import_lili(event, rest)
            if cmd == "self-check":
                return self.cmd_self_check(event)
            if cmd == "export":
                return self.cmd_export(event, rest)
            if cmd == "import":
                return self.cmd_import(event, rest)
            if cmd == "backup":
                return self.cmd_backup(event)
            if cmd == "bridge":
                return self.cmd_bridge(event, rest)
            if cmd == "config":
                return self.cmd_config(event, rest)
            if cmd == "memory":
                return await self.cmd_memory(event, rest)
            if cmd in ("proactive", "主动"):
                return await self.cmd_proactive(event, rest)
            if cmd in ("group", "群聊"):
                return self.cmd_group(event, rest)
            if cmd in ("role", "角色"):
                return self.cmd_role(event, rest)
            if cmd == "history":
                return await self.cmd_history(event, rest)
            if cmd == "debug":
                return self.cmd_debug(event, rest)
            return f"未知子命令：{cmd}\n\n{HELP_TEXT}"
        except Exception as exc:
            logger.warning("命令执行失败 %s: %s", cmd, exc, exc_info=True)
            return f"命令执行失败：{type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------ status
    def cmd_status(self, event: Any, rest: list[str]) -> str:
        uid = self._target_uid(event, rest)
        role_id = self.config.role_for(uid)
        now = self.plugin.clock.ts()
        rel = self.plugin.state.get_or_create(role_id, uid)
        self.plugin.updater.prepare(role_id, uid, now)
        rel = self.plugin.db.get_relation(role_id, uid) or rel
        lines = ["【伴侣状态】"]
        lines.append(f"角色：{self.plugin.persona.name(role_id=role_id)}（{role_id}）· 用户：{uid}")
        lines.append(
            f"关系：{self.plugin.state.describe(rel, now).splitlines()[0]}"
            if self.plugin.state.describe(rel, now)
            else ""
        )
        lines.append(
            f"数值：好感 {rel.affinity:.0f} / 信任 {rel.trust:.0f} / 亲密 {rel.intimacy:.0f} / 性欲 {rel.libido:.0f} / 攻击性 {rel.aggression:.0f}"
        )
        lines.append(
            f"状态：心情 {rel.mood:+.0f}（{mood_tag(rel.mood)}）· 精力 {rel.energy:.0f}/100（{energy_band(rel.energy)}）· 社交 {rel.social_energy:.0f}/100（{social_band(rel.social_energy)}）"
        )
        lewd_on = self.plugin.persona.lewd_enabled()
        lines.append(
            f"NSFW 模块：{'开' if lewd_on else '关'} · 淫乱度 {rel.lewdness:.0f} / 恶堕 {rel.depravity:.0f}"
        )
        lines.append(f"日程：{self.plugin.schedule.describe_current(role_id, now) or '（未启用）'}")
        nxt = self.plugin.schedule.describe_next(role_id, now)
        if nxt:
            lines.append(nxt)
        last = self.db.get_meta(f"last_injection:{_umo(event)}")
        if isinstance(last, dict):
            names = "/".join(b.get("name", "") for b in last.get("blocks", []))
            lines.append(
                f"上次注入：{last.get('tokens', 0)} tokens（块：{names or '无'}；丢弃：{'/'.join(last.get('dropped', [])) or '无'}）"
            )
        return "\n".join(l for l in lines if l)

    # ------------------------------------------------------------------ why
    def cmd_why(self, event: Any) -> str:
        if not self.config.get_bool("why_enabled", True):
            return "诊断功能已关闭（why_enabled=false）。"
        umo = _umo(event)
        lines = ["【诊断】"]
        last = self.db.get_meta(f"last_injection:{umo}")
        if isinstance(last, dict):
            import datetime as _dt

            ts = int(last.get("ts", 0) or 0)
            when = _dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S") if ts else "?"
            names = "、".join(
                f"{b.get('name')}({b.get('tokens')}t)" for b in last.get("blocks", [])
            ) or "无"
            lines.append(f"上次注入：{when}，共 {last.get('tokens', 0)} tokens")
            lines.append(f"注入块：{names}")
            if last.get("dropped"):
                lines.append("因预算丢弃：" + "、".join(last["dropped"]))
        else:
            lines.append("上次注入：暂无记录（尚未触发过对话或注入未启用）")
        proactive = self.db.get_meta(f"last_proactive:{umo}")
        if isinstance(proactive, dict):
            code = str(proactive.get("code", "") or "")
            detail = str(proactive.get("detail", "") or "")
            lines.append(f"最近主动消息：{explain_detail(code, detail) if code else detail or '无'}")
            gates = proactive.get("gates")
            if gates:
                lines.append("闸门：" + json.dumps(gates, ensure_ascii=False)[:500])
        else:
            lines.append("最近主动消息：暂无记录（M3 功能）")
        mig = self.db.get_meta("lili_migration")
        if isinstance(mig, dict):
            lines.append(
                f"lili_state 迁移：{mig.get('relations', 0)} 条关系 / {mig.get('files', 0)} 个文件 / {mig.get('events', 0)} 条历史"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------ state
    def cmd_state(self, event: Any, rest: list[str]) -> str:
        if rest and rest[0].lower() == "set":
            if not self._is_admin(event):
                return "没有权限：state set 需要管理员。"
            if len(rest) < 3:
                return "用法：/companion state set <字段> <值>\n字段：" + "、".join(STATE_FIELDS)
            field = rest[1].strip()
            if field not in STATE_FIELDS:
                return f"不支持的字段：{field}\n可用：" + "、".join(STATE_FIELDS)
            value: Any = " ".join(rest[2:]).strip()
            try:
                value = float(value)
                if value.is_integer():
                    value = int(value)
            except Exception:
                pass
            uid = self._target_uid(event, rest[2:])
            role_id = self.config.role_for(uid)
            rel = self.plugin.state.get_or_create(role_id, uid)
            ok = self.plugin.state.set_field(rel, field, value)
            if not ok:
                return f"设置失败：{field} 值不合法（{value!r}）。"
            self.plugin.state.save(rel)
            return f"已设置 {uid} 的 {STATE_FIELDS[field]}（{field}）= {value}"
        uid = self._target_uid(event, rest)
        role_id = self.config.role_for(uid)
        rel = self.plugin.state.get_or_create(role_id, uid)
        summary = self.plugin.state.summary(rel)
        lines = [f"【关系数值】{uid}（角色 {role_id}）"]
        for k, label in STATE_FIELDS.items():
            v = summary.get(k, getattr(rel, k, ""))
            lines.append(f"{label}（{k}）：{v}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ role
    def cmd_role(self, event: Any, rest: list[str]) -> str:
        if not self._is_admin(event):
            return "没有权限：role 需要管理员。"
        panel = getattr(self.plugin, "panel", None)
        if panel is None:
            return "面板服务未初始化。"
        sub = (rest[0].lower() if rest else "list")
        args = rest[1:]
        if sub in ("list", "列表", "ls"):
            data = panel.roles()
            dflt_target = data.get("default_target") or "default"
            lines = ["【角色与绑定】", f"默认角色（未绑定 QQ 使用）：{dflt_target}"]
            for r in data.get("roles", []):
                users = "、".join(r.get("users") or []) or "（未绑定）"
                c = r.get("counts") or {}
                lines.append(
                    f"· {r['id']}（{r.get('name') or r['id']}）"
                    + ("［内置］" if r.get("builtin") else "")
                    + ("［默认］" if r["id"] == dflt_target else "")
                    + f" 绑定：{users}；关系 {c.get('relations', 0)} / 事件 {c.get('events', 0)} / 记忆 {c.get('memories', 0)}"
                )
            lines.append("提示：/companion role create <角色ID> [显示名] [--default] 创建；/companion role rename <ID> <名称> 改名/改显示名；/companion role change-id <旧ID> <新ID> 改角色 ID（迁移数据）；/companion role default <ID> 设默认；/companion role bind <QQ> <角色ID> 绑定。")
            return "\n".join(lines)
        if sub in ("create", "new", "创建"):
            if not args:
                return "用法：/companion role create <角色ID> [显示名] [--default]"
            make_default = "--default" in args or "默认" in args
            clean = [a for a in args if a not in ("--default", "默认")]
            if not clean:
                return "用法：/companion role create <角色ID> [显示名] [--default]"
            res = panel.role_create(clean[0], " ".join(clean[1:]).strip(), make_default=make_default)
            if not res.get("ok"):
                return f"创建失败：{res.get('error')}"
            return f"已创建角色 {res['role_id']}" + ("，并设为默认角色。" if res.get("is_default") else "。")
        if sub in ("rename", "改名"):
            if len(args) < 2:
                return "用法：/companion role rename <角色ID> <名称>"
            res = panel.role_rename(args[0], " ".join(args[1:]).strip())
            return f"已把角色 {res['role_id']} 改名为「{res['name']}」。" if res.get("ok") else f"改名失败：{res.get('error')}"
        if sub in ("default", "默认"):
            if not args:
                return "用法：/companion role default <角色ID>（传 default 表示恢复为未绑定走 default）"
            res = panel.role_set_default(args[0])
            return f"默认角色已设为 {res['role_id']}。" if res.get("ok") else f"设置失败：{res.get('error')}"
        if sub in ("bind", "绑定"):
            if len(args) < 2:
                return "用法：/companion role bind <QQ> <角色ID>"
            res = panel.role_bind(args[0], args[1])
            return f"已绑定 {res['user_id']} → {res['role_id']}。" if res.get("ok") else f"绑定失败：{res.get('error')}"
        if sub in ("unbind", "解绑"):
            if not args:
                return "用法：/companion role unbind <QQ>"
            res = panel.role_unbind(args[0])
            if not res.get("ok"):
                return f"解绑失败：{res.get('error')}"
            return f"已解绑 {args[0]}。" if res.get("removed") else f"{args[0]} 未绑定任何角色。"
        if sub in ("delete", "del", "删除"):
            if not args:
                return "用法：/companion role delete <角色ID> [--force]"
            force = "--force" in args or "-f" in args or "强制" in args
            rid = [a for a in args if a not in ("--force", "-f", "强制")][0]
            res = panel.role_delete(rid, force=force)
            if not res.get("ok"):
                err = str(res.get("error") or "")
                if res.get("has_data") and "force=1" in err:
                    err = err.replace("传 force=1", "加 --force")
                return f"删除失败：{err}"
            extra = ""
            if res.get("removed_bindings"):
                extra += f"已解绑 {len(res['removed_bindings'])} 个 QQ 绑定；"
            extra += f"未绑定用户回退到 {res.get('fallback') or 'default'}。"
            if res.get("purged"):
                extra += "已清理该角色数据。"
            return f"已删除角色 {res['role_id']}。{extra}"
        if sub in ("change-id", "changeid", "change_id", "id", "改id", "改名id"):
            if len(args) < 2:
                return "用法：/companion role change-id <原角色ID> <新角色ID>（会迁移该角色的全部数据与绑定）"
            res = panel.role_change_id(args[0], args[1])
            if not res.get("ok"):
                return f"修改 ID 失败：{res.get('error')}"
            mig = res.get("migrated") or {}
            tables = mig.get("tables") or {}
            moved = sum(int(v or 0) for v in tables.values())
            extra = f"已迁移 {moved} 行数据"
            if res.get("builtin"):
                extra += "；内置默认角色 ID 已切换"
            if res.get("bindings"):
                extra += f"；绑定已更新"
            return f"已把角色 ID {res.get('old_id')} 改为 {res.get('role_id')}。{extra}。"
        return "用法：/companion role [list|create <ID> [名] [--default]|rename <ID> <名>|change-id <旧ID> <新ID>|default <ID>|bind <QQ> <ID>|unbind <QQ>|delete <ID> [--force]]"

    # ------------------------------------------------------------------ schedule
    async def cmd_schedule(self, event: Any, rest: list[str]) -> str:
        uid = self._target_uid(event, rest)
        role_id = self.config.role_for(uid)
        if rest and rest[0].lower() in ("refresh", "regen", "重生成"):
            if not self._is_admin(event):
                return "没有权限：schedule refresh 需要管理员。"
            ok = await self.plugin.schedule.regenerate(role_id, umo=_umo(event))
            self.plugin.schedule.sync_process(role_id)
            return ("已重新生成今日日程。\n" if ok else "日程生成失败（可能未配置可用 LLM，已使用模板）。\n") + self.plugin.schedule.format_slots(role_id)
        if not self.plugin.schedule.has_day(role_id):
            await self.plugin.schedule.ensure_today(role_id, umo=_umo(event))
            self.plugin.schedule.sync_process(role_id)
        lines = [f"【今日日程】{role_id}"]
        lines.append(self.plugin.schedule.describe_current(role_id) or "")
        lines.append(self.plugin.schedule.format_slots(role_id))
        return "\n".join(l for l in lines if l)

    # ------------------------------------------------------------------ persona
    def _known_role(self, raw: str) -> str:
        """校验并规范化角色 ID；无效或不存在返回空串。"""
        rid = str(raw or "").strip()
        if not rid:
            return ""
        if rid == "default":
            return rid
        panel = getattr(self.plugin, "panel", None)
        if panel is not None:
            try:
                ids = {r.get("id") for r in panel.roles().get("roles", [])}
                return rid if rid in ids else ""
            except Exception:
                pass
        return rid

    def _resolve_persona_role(self, event: Any, args: list[str], *, max_len: int = 99) -> str:
        """取角色参数：尾部一个存在的角色 ID → 用它；否则用发送者所属角色。"""
        if len(args) >= max_len and len(args) > 1:
            cand = self._known_role(args[-1])
            if cand:
                return cand
        return self.config.role_for(_sender_id(event)) or "default"

    def cmd_persona(self, event: Any, rest: list[str]) -> str:
        sub = (rest[0].lower() if rest else "show")
        p = self.plugin.persona
        if sub in ("show", "查看", ""):
            rid = self._resolve_persona_role(event, rest, max_len=1)
            lines = [f"【角色卡】{p.name(role_id=rid)}（角色 {rid}）"]
            for key, label in PERSONA_FIELDS:
                val = p.get_field(key, rid)
                if val:
                    lines.append(f"· {label}（{key}）：{truncate(val, 120)}")
                else:
                    lines.append(f"· {label}（{key}）：（空）")
            rr = p.get_field("reply_rules", rid)
            lines.append(f"· 回复规则（reply_rules）：{truncate(rr, 120) if rr else '（空）'}")
            try:
                from .roleplay.persona import ROLE_SCOPED_KEYS
                marks = [k for k in ROLE_SCOPED_KEYS if p.role_has_override(rid, k)]
                if rid != "default":
                    lines.append(f"· 本角色单独覆盖：{'、'.join(marks) if marks else '无（沿用全局配置）'}")
            except Exception:
                pass
            return "\n".join(lines)
        if not self._is_admin(event):
            return "没有权限：persona 修改需要管理员。"
        if sub == "reload":
            self.plugin.reload_persona()
            return "已重新加载角色卡配置。"
        if sub in ("edit", "set", "修改"):
            if len(rest) < 3:
                return "用法：/companion persona edit <字段> <内容> [角色ID]\n字段：" + "、".join(k for k, _ in PERSONA_FIELDS) + "、reply_rules"
            field = rest[1].strip()
            payload = rest[2:]
            rid = self._resolve_persona_role(event, [rest[0]] + payload, max_len=3)
            if len(payload) > 1:
                cand = self._known_role(payload[-1])
                if cand and len(" ".join(payload[:-1]).strip()) > 0:
                    rid = cand
                    payload = payload[:-1]
            text = " ".join(payload).strip()
            if field not in {k for k, _ in PERSONA_FIELDS} and field != "reply_rules":
                return f"未知字段：{field}\n可用：" + "、".join(k for k, _ in PERSONA_FIELDS) + "、reply_rules"
            if not p.set_field(field, text, rid):
                return f"写入失败：{field}（角色 {rid}）。"
            scope = "全局配置，default" if rid == "default" else f"角色 {rid} 覆盖"
            head = "已更新 reply_rules" if field == "reply_rules" else f"已更新角色卡字段 {field}"
            return f"{head}（{scope}）。"
        return "用法：/companion persona show [角色ID]|edit <字段> <内容> [角色ID]|reload"

    # ------------------------------------------------------------------ import-lili
    async def cmd_import_lili(self, event: Any, rest: list[str]) -> str:
        if not self._is_admin(event):
            return "没有权限：import-lili 需要管理员。"
        dry_run = "--dry-run" in rest or "预演" in rest
        result = await self.plugin.importer.run(dry_run=dry_run, umo=_umo(event))
        return self.plugin.importer.summary_text(result)

    # ------------------------------------------------------------------ self-check
    def cmd_self_check(self, event: Any) -> str:
        if not self.config.get_bool("self_check_enabled", True):
            return "自检功能已关闭（self_check_enabled=false）。"
        lines = ["【自检】"]
        issues = self.config.validate()
        lines.append("配置校验：" + ("通过" if not issues else f"{len(issues)} 项警告"))
        for k, msg in issues[:10]:
            lines.append(f"  · {k}: {msg}")
        try:
            ok = self.db.integrity_check()
            lines.append("数据库完整性：" + ("通过" if ok else "异常"))
        except Exception as exc:
            lines.append(f"数据库完整性：检查失败（{exc}）")
        try:
            stats = self.db.stats()
            lines.append(
                f"数据库：{self.db.path}（{stats.get('size_bytes', 0)} 字节；关系 {stats.get('relations', 0)}，事件 {stats.get('events', 0)}，日程 {stats.get('schedule_slots', 0)}）"
            )
        except Exception as exc:
            lines.append(f"数据库统计失败：{exc}")
        try:
            ok, used, budget = self.plugin.provider.budget_ok()
            lines.append(f"LLM 调用预算：今日 {used}/{budget or '不限'}" + ("" if ok else "（已用尽）"))
        except Exception as exc:
            lines.append(f"LLM 预算检查失败：{exc}")
        try:
            prov = self.plugin.provider._resolve_provider("", "")
            lines.append(f"当前 LLM Provider：{getattr(prov, 'meta', lambda: None)() if prov else '不可用'}")
        except Exception as exc:
            lines.append(f"LLM Provider 检查失败：{exc}")
        try:
            d = self.plugin.data_dir
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            lines.append(f"数据目录：{d}（可写）")
        except Exception as exc:
            lines.append(f"数据目录：不可写（{exc}）")
        lines.append(f"插件就绪：{'是' if not self.plugin._error else '否 - ' + self.plugin._error}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ export / backup
    def cmd_export(self, event: Any, rest: list[str] | None = None) -> str:
        if not self._is_admin(event):
            return "没有权限：export 需要管理员。"
        args = rest or []
        redact = "--redact" in args or "脱敏" in args
        from .web.transfer import write_export

        path = write_export(self.plugin, redact=redact)
        return f"已导出配置与统计：{path}（{'脱敏' if redact else '含正文'}）"

    def cmd_import(self, event: Any, rest: list[str]) -> str:
        if not self._is_admin(event):
            return "没有权限：import 需要管理员。"
        dry = "--dry-run" in rest or "预演" in rest
        parts = [a for a in rest if a not in ("--dry-run", "预演")]
        if not parts:
            return "用法：/companion import <导出文件路径或JSON> [--dry-run]"
        raw = " ".join(parts).strip()
        from .web.transfer import import_bundle, import_file

        p = Path(raw)
        if p.is_file():
            res = import_file(self.plugin, p, dry_run=dry)
        else:
            try:
                data = json.loads(raw)
            except Exception as exc:
                return f"JSON 解析失败：{exc}（也可以传文件路径）"
            res = import_bundle(self.plugin, data, dry_run=dry)
        if not res.get("ok"):
            return "导入失败：" + "；".join(res.get("errors") or ["未知错误"])
        lines = [
            f"导入{'（预演）' if dry else ''}完成：配置 {res.get('config', 0)} 项，"
            f"记忆 {res.get('memories', 0)} 条，核心记忆 {res.get('core_blocks', 0)} 块，"
            f"未完成话题 {res.get('open_loops', 0)} 条，跳过 {res.get('skipped', 0)} 条"
        ]
        if res.get("backup"):
            lines.append(f"导入前备份：{res['backup']}")
        for err in (res.get("errors") or [])[:5]:
            lines.append(f"错误：{err}")
        return "\n".join(lines)

    def cmd_bridge(self, event: Any, rest: list[str]) -> str:
        bridge = getattr(self.plugin, "bridge", None)
        if bridge is None:
            return "桥接不可用（插件未就绪）。"
        if not self.config.get_bool("bridge_enabled", True):
            return "桥接已关闭（bridge_enabled=false）。"
        sub = (rest[0].lower() if rest else "methods")
        umo = _umo(event)
        if sub in ("methods", "方法"):
            res = bridge.list_methods()
            return "桥接方法：" + "、".join(res.get("methods") or [])
        if sub == "state":
            target = rest[1] if len(rest) > 1 else umo
            res = bridge.get_state(target)
            return "【桥接 state】\n" + json.dumps(res, ensure_ascii=False, indent=2)[:1500]
        if sub == "relation":
            target = rest[1] if len(rest) > 1 else umo
            res = bridge.get_relation(target)
            return "【桥接 relation】\n" + json.dumps(res, ensure_ascii=False, indent=2)[:1500]
        if sub == "memories":
            target = rest[1] if len(rest) > 1 else umo
            query = " ".join(rest[2:]) if len(rest) > 2 else ""
            res = bridge.get_memories(target, query, 5)
            return "【桥接 memories】\n" + json.dumps(res, ensure_ascii=False, indent=2)[:1500]
        if sub == "pause":
            if not self._is_admin(event):
                return "没有权限：bridge pause 需要管理员。"
            target = rest[1] if len(rest) > 1 else umo
            return json.dumps(bridge.proactive_pause(target, "command"), ensure_ascii=False)
        if sub == "resume":
            if not self._is_admin(event):
                return "没有权限：bridge resume 需要管理员。"
            target = rest[1] if len(rest) > 1 else umo
            return json.dumps(bridge.proactive_resume(target), ensure_ascii=False)
        return "用法：/companion bridge methods|state|relation|memories|pause|resume [umo]"

    def cmd_backup(self, event: Any) -> str:
        if not self._is_admin(event):
            return "没有权限：backup 需要管理员。"
        out_dir = self.plugin.data_dir / "backups"
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / f"companion_{self.plugin.clock.ts()}.db"
        self.db.backup(str(dest))
        return f"已备份数据库：{dest}"

    # ------------------------------------------------------------------ config
    def cmd_config(self, event: Any, rest: list[str]) -> str:
        if not self._is_admin(event):
            return "没有权限：config 需要管理员。"
        sub = (rest[0].lower() if rest else "export")
        if sub == "export":
            out_dir = self.plugin.data_dir / "exports"
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"config_{self.plugin.clock.ts()}.json"
            path.write_text(self.config.export_json(), encoding="utf-8")
            return f"已导出配置：{path}"
        if sub == "import":
            if len(rest) < 2:
                return "用法：/companion config import <文件路径或JSON>"
            raw = " ".join(rest[1:]).strip()
            p = Path(raw)
            if p.exists():
                raw = p.read_text(encoding="utf-8")
            try:
                values = json.loads(raw)
            except Exception as exc:
                return f"JSON 解析失败：{exc}"
            if not isinstance(values, dict):
                return "导入内容必须是 JSON 对象。"
            n = self.config.import_values(values)
            self.config.save()
            self.plugin.reload_persona()
            return f"已导入 {n} 项配置。"
        if sub == "reset":
            self.config.reset()
            self.plugin.reload_persona()
            return "已重置全部配置为默认值（schema 空白默认；内部默认生效）。"
        if sub == "preset":
            name = rest[1].strip() if len(rest) > 1 else ""
            if not name:
                return "可用预设：" + "、".join(getattr(self.config, "PRESETS", {}) or {})
            ok = self.config.apply_preset(name)
            self.plugin.reload_persona()
            return f"已应用预设 {name}。" if ok else f"未知预设：{name}"
        return "用法：/companion config export|import <json>|reset|preset <名称>"

    # ------------------------------------------------------------------ memory
    async def cmd_memory(self, event: Any, rest: list[str]) -> str:
        memory = getattr(self.plugin, "memory", None)
        if memory is None:
            return "记忆模块未初始化。"
        if not memory.enabled():
            return "记忆模块未启用（memory_enabled=false）。"
        sub = (rest[0].lower() if rest else "stats")
        args = rest[1:]
        umo = _umo(event)
        uid = _sender_id(event)
        is_group = _is_group(event)
        role_id = self.config.role_for(uid)

        if sub in ("stats", "status", "统计"):
            data = memory.stats(role_id)
            lines = ["【记忆统计】"]
            for key in ("memories", "events", "summaries", "core_blocks", "persona_cards", "open_loops", "sessions"):
                if key in data:
                    lines.append(f"{key}：{data[key]}")
            flags = data.get("flags") or {}
            lines.append(
                "开关：记忆 %s · 跨群 %s · 群私互通 %s · 披露 %s · 跨平台 %s"
                % (
                    "开" if flags.get("memory_enabled") else "关",
                    "开" if flags.get("cross_group") else "关",
                    "开" if flags.get("cross_private_group") else "关",
                    "开" if flags.get("disclosure") else "关",
                    "开" if flags.get("cross_platform") else "关",
                )
            )
            return "\n".join(lines)

        if sub in ("search", "查", "搜索"):
            if not self._is_admin(event):
                return "没有权限：memory search 需要管理员。"
            query = " ".join(args).strip()
            if not query:
                return "用法：/companion memory search <关键词>"
            res = await memory.search(role_id, query, umo=umo, user_id=uid)
            hits = res.get("hits") or []
            lines = [f"【记忆搜索】{query}（{len(hits)} 条，模式 {res.get('mode', '')}）"]
            for h in hits[:10]:
                if is_group:
                    lines.append(f"#{h.get('memory_id')} [{h.get('audience')}] 分数 {h.get('score')}")
                else:
                    content = truncate(str(h.get("content") or ""), 120)
                    lines.append(f"#{h.get('memory_id')} [{h.get('audience')}] 分数 {h.get('score')}：{content}")
            if not hits:
                lines.append("（没有命中）")
            return "\n".join(lines)

        if sub in ("list", "ls", "列表"):
            if not self._is_admin(event):
                return "没有权限：memory list 需要管理员。"
            limit = 10
            if args:
                try:
                    limit = max(1, min(50, int(args[0])))
                except Exception:
                    limit = 10
            rows = memory.recent(role_id, limit=limit)
            lines = [f"【最近记忆】{len(rows)} 条"]
            for r in rows:
                if is_group:
                    lines.append(f"#{r['id']} [{r['audience']}/{r['kind']}] 重要度 {r['importance']:.2f}")
                else:
                    lines.append(
                        f"#{r['id']} [{r['audience']}/{r['kind']}] 重要度 {r['importance']:.2f}：{truncate(str(r['content']), 100)}"
                    )
            if not rows:
                lines.append("（暂无记忆）")
            return "\n".join(lines)

        if sub in ("explain", "解释"):
            if not self._is_admin(event):
                return "没有权限：memory explain 需要管理员。"
            if not args or not args[0].isdigit():
                return "用法：/companion memory explain <记忆ID>"
            info = memory.explain(role_id, int(args[0]), umo=umo, user_id=uid)
            if not info.get("ok"):
                return f"未找到记忆 #{args[0]}。"
            lines = [
                f"【记忆解释】#{info['id']}",
                f"可见性：{'可见' if info['allowed'] else '不可见'}（{info['reason']}）",
                f"受众：{info['audience']} · 敏感度：{info['sensitivity']} · 跨场景安全：{info['cross_scene_safe']}",
                f"来源：{info['origin_channel']} / {info['origin_peer_id']} · 合并次数：{info['merged_count']}",
            ]
            if not is_group:
                lines.append("内容：" + truncate(str(info.get("content") or ""), 200))
            return "\n".join(lines)

        if sub in ("core", "核心"):
            if not self._is_admin(event):
                return "没有权限：memory core 需要管理员。"
            action = (args[0].lower() if args else "list")
            if action in ("list", "ls"):
                blocks = memory.store.list_core_blocks(role_id)
                lines = [f"【核心记忆】{len(blocks)} 块"]
                for b in blocks:
                    lines.append(
                        f"#{b['id']} [{b['label']}] {truncate(str(b['content']), 120)}（salience {float(b['salience'] or 0):.2f}）"
                    )
                if not blocks:
                    lines.append("（暂无核心记忆）")
                return "\n".join(lines)
            if action in ("add", "添加"):
                if len(args) < 2:
                    return "用法：/companion memory core add <内容>"
                content = " ".join(args[1:]).strip()
                if not content:
                    return "内容不能为空。"
                bid = memory.store.upsert_core_block(role_id, label="user", content=content, salience=0.8, pinned=True)
                return f"已添加核心记忆 #{bid}。"
            if action in ("del", "delete", "删除"):
                if len(args) < 2 or not args[1].isdigit():
                    return "用法：/companion memory core del <ID>"
                memory.store.delete_core_block(int(args[1]))
                return f"已删除核心记忆 #{args[1]}。"
            if action in ("pin", "置顶"):
                if len(args) < 2 or not args[1].isdigit():
                    return "用法：/companion memory core pin <ID>"
                memory.store.set_core_block_pin(int(args[1]), True)
                return f"已置顶核心记忆 #{args[1]}。"
            return "用法：/companion memory core [list|add <内容>|del <ID>|pin <ID>]"

        if sub in ("forget", "del", "delete", "删除"):
            if not self._is_admin(event):
                return "没有权限：memory forget 需要管理员。"
            if not args or not args[0].isdigit():
                return "用法：/companion memory forget <记忆ID>"
            ok = memory.forget(role_id, int(args[0]))
            return f"已删除记忆 #{args[0]}。" if ok else f"未找到记忆 #{args[0]}。"

        if sub in ("restore", "恢复"):
            if not self._is_admin(event):
                return "没有权限：memory restore 需要管理员。"
            if not args or not args[0].isdigit():
                return "用法：/companion memory restore <记忆ID>"
            res = memory.restore(role_id, int(args[0]))
            if res.get("ok") and res.get("reason") != "ALREADY_ACTIVE":
                return f"已恢复记忆 #{args[0]}（原状态 {res.get('previous', '')}）。"
            if res.get("ok"):
                return f"记忆 #{args[0]} 已是活跃状态，无需恢复。"
            reason = str(res.get("reason", ""))
            reason_text = {
                "NOT_FOUND": "未找到该记忆",
                "ROLE_MISMATCH": "该记忆不属于当前角色",
                "RESTORE_FAILED": "恢复失败",
            }.get(reason, reason or "恢复失败")
            return f"恢复记忆 #{args[0]} 失败：{reason_text}。"

        if sub in ("archived", "归档"):
            if not self._is_admin(event):
                return "没有权限：memory archived 需要管理员。"
            limit = 20
            if args:
                try:
                    limit = max(1, min(100, int(args[0])))
                except Exception:
                    limit = 20
            rows = memory.archived(role_id, limit=limit)
            lines = [f"【已归档记忆】{len(rows)} 条"]
            for r in rows:
                if is_group:
                    lines.append(f"#{r.get('id')} [{r.get('audience')}] 重要度 {float(r.get('importance') or 0):.2f}")
                else:
                    lines.append(
                        f"#{r.get('id')} [{r.get('audience')}] 重要度 {float(r.get('importance') or 0):.2f}："
                        f"{truncate(str(r.get('content') or ''), 100)}"
                    )
            if not rows:
                lines.append("（暂无归档记忆）")
            return "\n".join(lines)

        if sub in ("audit", "审计"):
            if not self._is_admin(event):
                return "没有权限：memory audit 需要管理员。"
            limit = 20
            if args:
                try:
                    limit = max(1, min(100, int(args[0])))
                except Exception:
                    limit = 20
            rows = memory.audit(limit=limit)
            lines = [f"【记忆审计】{len(rows)} 条"]
            for r in rows:
                lines.append(
                    f"{r.get('ts')} {r.get('actor')} {r.get('action')} {truncate(str(r.get('detail') or ''), 80)}"
                )
            if not rows:
                lines.append("（暂无审计日志）")
            return "\n".join(lines)

        if sub in ("drain", "补总结"):
            if not self._is_admin(event):
                return "没有权限：memory drain 需要管理员。"
            limit = 5
            if args:
                try:
                    limit = max(1, min(20, int(args[0])))
                except Exception:
                    limit = 5
            res = await memory.drain(role_id, limit_sessions=limit)
            if not res.get("ok", True):
                return f"补总结未执行：{res.get('reason', '')}".strip()
            return (
                f"补总结完成：会话 {res.get('sessions', 0)} 个，已总结 {res.get('summarized', 0)} 个，"
                f"跳过 {res.get('skipped', 0)} 个"
            )

        if sub in ("import-history", "import", "导入历史"):
            if not self._is_admin(event):
                return "没有权限：memory import-history 需要管理员。"
            dry = "--dry-run" in args or "预演" in args
            res = await memory.history.run(role_id, dry_run=dry, umo=umo)
            if not res.get("ok"):
                return f"历史导入未完成：{res.get('reason', '')} {res.get('detail', '')}".strip()
            lines = [
                f"历史导入{'（预演）' if dry else ''}：会话 {res.get('sessions', 0)} 个，事件 {res.get('events', 0)} 条，跳过 {res.get('skipped', 0)} 条"
            ]
            for err in (res.get("errors") or [])[:5]:
                lines.append(f"错误：{err}")
            return "\n".join(lines)

        if sub in ("decay", "维护"):
            if not self._is_admin(event):
                return "没有权限：memory decay 需要管理员。"
            dry = "--dry-run" in args or "预演" in args
            res = memory.maintenance.decay(role_id, dry_run=dry)
            return (
                f"记忆维护{'（预演）' if dry else ''}：扫描 {res.get('scanned', 0)} 条，"
                f"降权 {res.get('faded', 0)} 条，归档 {res.get('archived', 0)} 条"
            )

        if sub in ("backup", "备份"):
            if not self._is_admin(event):
                return "没有权限：memory backup 需要管理员。"
            action = (args[0].lower() if args else "")
            if action in ("verify", "校验"):
                path = args[1].strip() if len(args) > 1 else ""
                res = memory.verify_backup(path)
                if res.get("ok"):
                    tables = "、".join(res.get("tables") or []) or "无"
                    return f"备份校验通过：{res.get('path', '')}（integrity {res.get('integrity', 'ok')}；表 {tables}）"
                return (
                    f"备份校验失败：{res.get('path', path) or '（未找到备份）'}；"
                    f"原因：{res.get('detail') or res.get('reason') or '未知'}"
                )
            if action in ("restore", "恢复"):
                path = args[1].strip() if len(args) > 1 else ""
                res = memory.restore_backup(path)
                if res.get("ok"):
                    return f"已从备份恢复记忆数据库：{res.get('path', '')}"
                return f"恢复失败：{res.get('detail') or res.get('reason') or '未知'}"
            res = memory.maintenance.backup(force=True)
            path = res.get("path") if isinstance(res, dict) else None
            if not path:
                return f"备份未执行：{res.get('reason', '') if isinstance(res, dict) else res}"
            return f"已备份记忆数据库：{path}"

        if sub in ("kg", "知识图谱"):
            kg = getattr(memory, "kg", None)
            if kg is None:
                return "知识图谱模块未初始化。"
            if not kg.enabled():
                return "知识图谱未启用（knowledge_graph_enabled=false）。"
            action = (args[0].lower() if args else "list")
            if action in ("list", "ls"):
                if not self._is_admin(event):
                    return "没有权限：memory kg list 需要管理员。"
                rows = kg.edges(role_id, limit=20)
                lines = [f"【知识图谱】{len(rows)} 条边"]
                for r in rows:
                    lines.append(f"#{r['id']} {r['subject']} —{r['relation']}→ {r['object']}（权重 {float(r['weight'] or 0):.1f}）")
                if not rows:
                    lines.append("（暂无）")
                return "\n".join(lines)
            if action in ("add", "添加"):
                if not self._is_admin(event):
                    return "没有权限：memory kg add 需要管理员。"
                if len(args) < 4:
                    return "用法：/companion memory kg add <主语> <关系> <宾语>"
                eid = kg.ingest(role_id, args[1], args[2], " ".join(args[3:]))
                return f"已添加知识 #{eid}。" if eid else "添加失败。"
            if action in ("clear", "清空"):
                if not self._is_admin(event):
                    return "没有权限：memory kg clear 需要管理员。"
                return "已清空知识图谱。" if kg.clear(role_id) else "清空失败。"
            return "用法：/companion memory kg [list|add <主语> <关系> <宾语>|clear]"

        if sub in ("why", "诊断"):
            last = self.db.get_meta(f"last_injection:{umo}")
            lines = ["【记忆注入诊断】"]
            if isinstance(last, dict):
                names = [b.get("name") for b in last.get("blocks", []) if str(b.get("name", "")).startswith("memory")]
                lines.append("记忆块：" + ("、".join(names) if names else "无"))
                lines.append(f"总 tokens：{last.get('tokens', 0)}；丢弃：{'、'.join(last.get('dropped', [])) or '无'}")
            else:
                lines.append("暂无注入记录。")
            return "\n".join(lines)

        if sub in ("export", "导出"):
            if not self._is_admin(event):
                return "没有权限：memory export 需要管理员。"
            from .web.transfer import write_export

            redact = "--full" not in args and "--redact" not in args
            if "--full" in args:
                redact = False
            path = write_export(self.plugin, redact=redact)
            return f"已导出记忆包：{path}（{'脱敏' if redact else '含正文'}）"

        return (
            "用法：/companion memory <stats|search|list|explain|core|forget|restore|archived|audit|import-history|decay|backup|drain|export|why>\n"
            "示例：/companion memory search 生日；/companion memory list 20"
        )

    # ------------------------------------------------------------------ proactive（M3）
    async def cmd_proactive(self, event: Any, rest: list[str]) -> str:
        eng = getattr(self.plugin, "proactive", None)
        if eng is None:
            return "主动消息引擎不可用（插件未就绪）。"
        umo = _umo(event)
        uid = _sender_id(event)
        is_group = _is_group(event)
        sub = (rest[0].lower() if rest else "status")
        if sub in ("status", "状态", "why", "explain"):
            return eng.explain(umo)
        if sub in ("on", "off", "pause", "resume", "暂停", "恢复"):
            if not self._is_admin(event):
                return "没有权限：proactive 开关需要管理员。"
            paused = sub in ("off", "pause", "暂停")
            eng.pause(umo if not is_group else "", paused)
            return "已暂停主动消息。" if paused else "已恢复主动消息。"
        if sub in ("preview", "预览"):
            if not self._is_admin(event):
                return "没有权限：proactive preview 需要管理员。"
            res = await eng.try_once(
                umo, user_id=uid, role_id=self.config.role_for(uid), is_group=is_group,
                force=True, manual=True, dry_run=True,
            )
            if res.get("ok"):
                return f"【主动消息预览】\n{res.get('text') or res.get('detail') or ''}"
            return f"【主动消息预览】不会发送：{explain_detail(str(res.get('code') or ''), str(res.get('detail') or ''))}"
        if sub in ("trigger", "触发"):
            if not self._is_admin(event):
                return "没有权限：proactive trigger 需要管理员。"
            ok, why = eng.guards.can_trigger(event)
            if not ok:
                return f"没有权限：{why}"
            res = await eng.try_once(
                umo, user_id=uid, role_id=self.config.role_for(uid), is_group=is_group,
                force=True, manual=True,
            )
            if res.get("ok"):
                return f"已触发主动消息（{res.get('via') or 'direct'}）：{res.get('text') or res.get('detail') or ''}"
            return f"触发失败：{explain_detail(str(res.get('code') or ''), str(res.get('detail') or ''))}"
        if sub in ("budget", "额度"):
            try:
                bs = eng.budget_summary(umo)
            except Exception:
                bs = {}
            if not bs:
                return "【主动消息额度】无法读取。"
            hour_cap = bs.get("hourly_cap")
            day_cap = bs.get("daily_cap")
            rem_h = bs.get("remaining_hourly")
            rem_d = bs.get("remaining_daily")
            return (
                f"【主动消息额度】{umo}\n"
                f"近 1 小时已发 {bs.get('hourly', 0)} / 上限 {hour_cap if hour_cap is not None else '不限'}（剩余 {rem_h if rem_h is not None else '不限'}）\n"
                f"今日已发 {bs.get('daily', 0)} / 上限 {day_cap if day_cap is not None else '不限'}（剩余 {rem_d if rem_d is not None else '不限'}）"
            )
        return "用法：/companion proactive [status|on|off|trigger|preview|budget]"

    def cmd_group(self, event: Any, rest: list[str]) -> str:
        eng = getattr(self.plugin, "proactive", None)
        if eng is None:
            return "主动消息引擎不可用（插件未就绪）。"
        sub = (rest[0].lower() if rest else "status")
        umo = _umo(event)
        if sub in ("status", "状态"):
            lines = ["【群聊主动状态】"]
            lines.append(
                f"群聊主动总开关：{'开' if self.config.get_bool('group_proactive_enabled', False) else '关'}"
                f"；群聊允许：{'开' if self.config.get_bool('allow_group_chat', True) else '关'}"
            )
            lines.append(
                f"flow={'开' if self.config.get_bool('group_flow_enabled', True) else '关'}"
                f" icebreak={'开' if self.config.get_bool('group_icebreak_enabled', True) else '关'}"
                f" topic={'开' if self.config.get_bool('group_topic_enabled', True) else '关'}"
                f" closeout={'开' if self.config.get_bool('group_closeout_enabled', True) else '关'}"
            )
            try:
                st = eng.group.state(umo) if "GroupMessage" in umo else {}
                if st:
                    lines.append(
                        f"本群：最近消息 {st.get('last_message_at') or '-'}，最近发言 {st.get('last_bot_at') or '-'}，"
                        f"被忽略 {st.get('ignored_streak') or 0} 次"
                    )
            except Exception:
                pass
            return "\n".join(lines)
        if not self._is_admin(event):
            return "没有权限：group 开关需要管理员。"
        if sub in ("on", "off", "开", "关"):
            self.config.set("group_proactive_enabled", sub in ("on", "开"))
            self.config.save()
            return f"已{'开启' if sub in ('on', '开') else '关闭'}群聊主动消息（group_proactive_enabled）。"
        if sub in ("list", "列表"):
            groups = eng.group.list_groups()
            if not groups:
                return "暂无群聊记录。"
            lines = ["【群聊列表】"]
            for g in groups[:20]:
                lines.append(f"· {g.get('umo')}（最近消息 {g.get('last_message_at') or '-'}）")
            return "\n".join(lines)
        return "用法：/companion group [status|on|off|list]"

    async def cmd_history(self, event: Any, rest: list[str]) -> str:
        sub = (rest[0].lower() if rest else "import")
        if sub not in ("import", "导入"):
            return "用法：/companion history import [--dry-run]"
        if not self._is_admin(event):
            return "没有权限：history import 需要管理员。"
        if self.plugin.memory is None:
            return "记忆服务不可用。"
        dry = "--dry-run" in rest or "预演" in rest
        res = await self.plugin.memory.history.run("default", dry_run=dry, umo=_umo(event))
        if not res.get("ok"):
            return f"历史导入失败：{res.get('detail') or res.get('code') or '未知原因'}"
        return (
            f"历史导入{'（预演）' if dry else ''}完成：会话 {res.get('sessions', 0)}，"
            f"事件 {res.get('events', 0)}，跳过 {res.get('skipped', 0)}"
        )

    def cmd_debug(self, event: Any, rest: list[str]) -> str:
        if not self._is_admin(event):
            return "没有权限：debug 需要管理员。"
        sub = (rest[0].lower() if rest else "status")
        if sub in ("on", "off", "开", "关"):
            on = sub in ("on", "开")
            self.config.set("injection_debug_log", on)
            self.config.set("log_injection", on)
            self.config.set("log_proactive", on)
            self.config.save()
            return f"已{'开启' if on else '关闭'}调试日志（injection_debug_log/log_injection/log_proactive）。"
        return (
            f"调试日志：injection_debug_log={self.config.get_bool('injection_debug_log', False)}，"
            f"log_injection={self.config.get_bool('log_injection', False)}，"
            f"log_proactive={self.config.get_bool('log_proactive', False)}\n"
            "用法：/companion debug on|off"
        )
