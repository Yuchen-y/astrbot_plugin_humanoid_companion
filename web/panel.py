"""Web 面板服务（M4，DESIGN §9.3）。

- 所有 `*_view` / `*_data` 方法是纯数据快照（可直接单测，不依赖 HTTP）。
- `register(context)` 通过 `context.register_web_api(route, handler, methods, desc)` 注册
  `/astrbot_plugin_humanoid_companion/panel/...` 路由；页面在 `views/panel/index.html`。
- 未启用面板（`panel_enabled=false`）时仍注册 API（返回 `panel_enabled: false`），页面只显示提示。
"""

from __future__ import annotations

import base64
import json
import logging
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

PLUGIN_NAME = "astrbot_plugin_humanoid_companion"

# 配置里这些片段视为敏感，读接口一律打码
_SECRET_PARTS = ("token", "secret", "password", "api_key", "cookie")

_VERSION = "1.0.0-beta.20"

# 这些配置键的值是 AstrBot 的 provider id，面板里应渲染成下拉框而不是手动输入
_PROVIDER_KEY_KINDS = {
    "llm_provider_id": "chat",
    "llm_fallback_provider_id": "chat",
    "life_llm_provider_id": "chat",
    "memory_llm_provider_id": "chat",
    "proactive_llm_provider_id": "chat",
    "embedding_provider_id": "embedding",
    "memory_embedding_provider_id": "embedding",
    "rerank_provider_id": "rerank",
    "memory_rerank_provider_id": "rerank",
}

_SCHEMA_META_CACHE: dict[str, Any] = {"path": "", "mtime": 0.0, "data": {}}


def _schema_meta() -> dict[str, dict[str, str]]:
    """读取 `_conf_schema.json`，返回 {key: {"description": 中文说明, "hint": 提示}}（按 mtime 缓存）。"""
    path = Path(__file__).resolve().parent.parent / "_conf_schema.json"
    try:
        st = path.stat()
    except Exception:
        return {}
    cache = _SCHEMA_META_CACHE
    if cache.get("path") == str(path) and cache.get("mtime") == st.st_mtime and cache.get("data"):
        return cache["data"]
    out: dict[str, dict[str, str]] = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if str(k).startswith("__group__") or not isinstance(v, dict):
                continue
            out[str(k)] = {
                "description": str(v.get("description") or ""),
                "hint": str(v.get("hint") or ""),
            }
    cache.update({"path": str(path), "mtime": st.st_mtime, "data": out})
    return out


def _provider_entry(provider: Any) -> dict[str, str]:
    """把一个 AstrBot provider 实例转成下拉框用的条目。"""
    pid = model = typ = ptype = ""
    try:
        meta_fn = getattr(provider, "meta", None)
        if callable(meta_fn):
            m = meta_fn()
            pid = str(getattr(m, "id", "") or "")
            model = str(getattr(m, "model", "") or "")
            typ = str(getattr(m, "type", "") or "")
            ptype = str(getattr(m, "provider_type", "") or "")
    except Exception:
        pass
    pcfg = getattr(provider, "provider_config", None)
    if not isinstance(pcfg, dict):
        pcfg = {}
    if not pid:
        pid = str(pcfg.get("id") or "")
    if not model:
        try:
            getter = getattr(provider, "get_model", None)
            if callable(getter):
                model = str(getter() or "")
        except Exception:
            pass
        if not model:
            model = str(pcfg.get("model") or "")
    if not typ:
        typ = str(pcfg.get("type") or "") or ptype
    label = pid
    if model and model != pid:
        label = f"{pid}（{model}）"
    return {"id": pid, "model": model, "type": typ, "label": label}


def _known_keys() -> set[str]:
    try:
        from ..core.defaults import TYPES  # type: ignore

        return set(TYPES)
    except Exception:
        try:
            from core.defaults import TYPES  # type: ignore

            return set(TYPES)
        except Exception:
            return set()


def _is_secret_key(key: str) -> bool:
    k = str(key or "").lower()
    return any(part in k for part in _SECRET_PARTS)


def _mask(value: Any) -> Any:
    if isinstance(value, str):
        if not value:
            return ""
        return "***" if len(value) <= 6 else f"{value[:2]}***{value[-2:]}"
    return "***"


def _coerce(key: str, value: Any, typ: str) -> Any:
    """按 TYPES 声明的类型把前端传来的值转换好。"""
    try:
        from ..core.defaults import TYPES  # type: ignore

        typ = TYPES.get(key, typ)
    except Exception:
        pass
    if typ == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        s = str(value).strip().lower()
        if s in ("1", "true", "yes", "on", "是", "开"):
            return True
        if s in ("0", "false", "no", "off", "否", "关", ""):
            return False
        return bool(value)
    if typ == "int":
        if isinstance(value, bool):
            return int(value)
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0
    if typ == "float":
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    if typ == "list":
        if isinstance(value, list):
            return value
        if isinstance(value, tuple):
            return list(value)
        if isinstance(value, str):
            s = value.strip()
            if not s:
                return []
            if s.startswith("["):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, list):
                        return parsed
                except Exception:
                    pass
            return [x.strip() for x in s.replace("，", ",").split(",") if x.strip()]
        return []
    if typ in ("object", "dict"):
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return {}
    return "" if value is None else str(value)


class PanelService:
    """面板数据与 API 注册。"""

    def __init__(self, plugin: Any):
        self.plugin = plugin

    # ── 基础 ──────────────────────────────────────────────────
    @property
    def config(self) -> Any:
        return getattr(self.plugin, "config", None)

    @property
    def db(self) -> Any:
        return getattr(self.plugin, "db", None)

    @property
    def clock(self) -> Any:
        return getattr(self.plugin, "clock", None)

    @property
    def context(self) -> Any:
        return getattr(self.plugin, "context", None)

    # ── 模型 / 供应商 ─────────────────────────────────────────
    def providers_view(self) -> dict[str, Any]:
        """列出 AstrBot 已接入的模型供应商（chat / embedding / rerank），供配置页下拉框使用。"""
        ctx = self.context
        out: dict[str, Any] = {"available": ctx is not None, "chat": [], "embedding": [], "rerank": []}
        if ctx is None:
            return out
        specs = (
            ("chat", "get_all_providers"),
            ("embedding", "get_all_embedding_providers"),
            ("rerank", "get_all_rerank_providers"),
        )
        for kind, fn_name in specs:
            fn = getattr(ctx, fn_name, None)
            if not callable(fn):
                continue
            items: list[dict[str, str]] = []
            seen: set[str] = set()
            try:
                for p in list(fn() or []):
                    e = _provider_entry(p)
                    pid = e["id"]
                    if not pid or pid in seen:
                        continue
                    seen.add(pid)
                    items.append(e)
            except Exception:
                items = []
            out[kind] = items
        try:
            getter = getattr(ctx, "get_using_provider", None)
            if callable(getter):
                cur = getter()
                if cur is not None:
                    e = _provider_entry(cur)
                    if e["id"]:
                        out["current_chat"] = e["id"]
        except Exception:
            pass
        return out

    def now(self) -> int:
        clock = self.clock
        if clock is not None:
            try:
                return int(clock.ts())
            except Exception:
                pass
        return int(time.time())

    def enabled(self) -> bool:
        cfg = self.config
        if cfg is None:
            return True
        try:
            return bool(cfg.get_bool("panel_enabled", True))
        except Exception:
            return True

    def prefix(self) -> str:
        cfg = self.config
        raw = "/astrbot_plugin_humanoid_companion"
        if cfg is not None:
            try:
                raw = str(cfg.get_str("panel_route_prefix") or raw)
            except Exception:
                pass
        raw = raw.strip() or "/astrbot_plugin_humanoid_companion"
        if not raw.startswith("/"):
            raw = "/" + raw
        return raw.rstrip("/")

    def role_id(self) -> str:
        try:
            return str(self.plugin.role_id() or "default")
        except Exception:
            return "default"

    def _builtin_role_id(self) -> str:
        """内置默认角色的当前 ID（可能被「改 ID」改过，初始为 default）。"""
        try:
            getter = getattr(self.config, "builtin_role_id", None)
            if callable(getter):
                return str(getter() or "default")
        except Exception:
            pass
        return "default"

    def _default_target(self, bindings: dict[str, str] | None = None) -> str:
        """未绑定 QQ 的消息实际走哪个角色：`*` 绑定优先，其次内置角色。"""
        if bindings is None:
            try:
                bindings = (
                    {str(k): str(v) for k, v in self.config.role_bindings().items()}
                    if self.config is not None
                    else {}
                )
            except Exception:
                bindings = {}
        star = str(bindings.get("*") or "").strip()
        return star or self._builtin_role_id()

    # ── 角色（多角色绑定）──────────────────────────────────
    _ROLE_BAD_CHARS = set("=,:;，；{}[]\"'` \t\r\n")

    def _valid_role_id(self, raw: str, *, allow_builtin: bool = False) -> tuple[bool, str]:
        rid = str(raw or "").strip()
        if not rid:
            return False, "角色 ID 不能为空。"
        if len(rid) > 32:
            return False, "角色 ID 不能超过 32 个字符。"
        if rid == "*":
            return False, "角色 ID 不能是 *。"
        if not allow_builtin and (rid.lower() == "default" or rid == self._builtin_role_id()):
            return False, "default 是内置角色，不能重复创建。"
        if any(c in self._ROLE_BAD_CHARS for c in rid):
            return False, "角色 ID 不能包含 = , : ; { } [ ] 引号或空白字符。"
        return True, rid

    def _valid_user_id(self, raw: str) -> tuple[bool, str]:
        uid = str(raw or "").strip()
        if not uid:
            return False, "QQ 号 / user_id 不能为空。"
        if len(uid) > 64:
            return False, "QQ 号 / user_id 太长。"
        if any(c in self._ROLE_BAD_CHARS for c in uid):
            return False, "QQ 号 / user_id 不能包含 = , : ; { } 引号或空白字符。"
        return True, uid

    def _save_bindings(self, bindings: dict[str, str]) -> str:
        cfg = self.config
        text = ";".join(f"{uid}={rid}" for uid, rid in bindings.items())
        cfg.set("role_bindings", text, persist=True)
        try:
            cfg.save()
        except Exception:
            pass
        return text

    def roles(self) -> dict[str, Any]:
        """角色列表 + 绑定关系 + 数据量（供面板「角色」页签）。"""
        cfg = self.config
        builtin = self._builtin_role_id()
        out: dict[str, Any] = {
            "ok": True,
            "roles": [],
            "bindings": {},
            "default_role": builtin,
            "builtin_role": builtin,
            "default_target": builtin,
            "current_role": self.role_id(),
        }
        if cfg is None:
            out["ok"] = False
            out["error"] = "配置未就绪"
            return out
        try:
            bindings = {str(k): str(v) for k, v in cfg.role_bindings().items()}
        except Exception as exc:
            out["error"] = f"解析 role_bindings 失败：{exc}"
            bindings = {}
        out["default_target"] = self._default_target(bindings)
        ordered: list[str] = [builtin]
        for rid in bindings.values():
            if rid and rid not in ordered:
                ordered.append(rid)
        records: dict[str, Any] = {}
        try:
            if self.db is not None:
                for rec in self.db.list_roles():
                    records[str(rec.id)] = rec
                    if str(rec.id) not in ordered:
                        ordered.append(str(rec.id))
        except Exception:
            pass
        users_of: dict[str, list[str]] = {}
        for uid, rid in bindings.items():
            users_of.setdefault(rid, []).append(uid)
        rows = []
        for rid in ordered:
            rec = records.get(rid)
            counts: dict[str, int] = {}
            if self.db is not None:
                try:
                    counts = self.db.role_counts(rid)
                except Exception:
                    counts = {}
            rows.append(
                {
                    "id": rid,
                    "name": (str(getattr(rec, "name", "") or "") or rid) if rec is not None else rid,
                    "builtin": rid == builtin,
                    "exists": rid == builtin or rec is not None,
                    "users": users_of.get(rid, []),
                    "counts": counts,
                    "created_at": int(getattr(rec, "created_at", 0) or 0) if rec is not None else 0,
                }
            )
        out["roles"] = rows
        out["bindings"] = bindings
        return out

    def _audit(self, action: str, detail: str = "") -> None:
        if self.db is None:
            return
        try:
            self.db.add_audit("panel", action, detail)
        except Exception:
            pass

    def role_create(self, role_id: str, name: str = "", *, make_default: bool = False) -> dict[str, Any]:
        if self.config is None or self.db is None:
            return {"ok": False, "error": "插件未就绪"}
        ok, rid = self._valid_role_id(role_id)
        if not ok:
            return {"ok": False, "error": rid}
        try:
            if self.db.get_role(rid) is not None:
                return {"ok": False, "error": f"角色 {rid} 已存在。"}
        except Exception as exc:
            return {"ok": False, "error": f"查询角色失败：{exc}"}
        nm = str(name or "").strip() or rid
        try:
            self.db.ensure_role(rid, nm)
        except Exception as exc:
            return {"ok": False, "error": f"创建角色失败：{exc}"}
        if make_default:
            try:
                bindings = {str(k): str(v) for k, v in self.config.role_bindings().items()}
            except Exception:
                bindings = {}
            bindings["*"] = rid
            try:
                self._save_bindings(bindings)
            except Exception as exc:
                return {"ok": True, "role_id": rid, "name": nm, "is_default": False, "warning": f"设为默认失败：{exc}"}
        self._audit("role_create", f"role={rid} name={nm}" + (" default=1" if make_default else ""))
        return {"ok": True, "role_id": rid, "name": nm, "is_default": bool(make_default)}

    def role_rename(self, role_id: str, name: str) -> dict[str, Any]:
        """给角色改名（包括内置 default）。"""
        if self.db is None:
            return {"ok": False, "error": "数据库未就绪"}
        rid = str(role_id or "").strip()
        nm = str(name or "").strip()
        if not rid:
            return {"ok": False, "error": "角色 ID 不能为空。"}
        if not nm:
            return {"ok": False, "error": "显示名称不能为空。"}
        if len(nm) > 64:
            return {"ok": False, "error": "显示名称不能超过 64 个字符。"}
        builtin = self._builtin_role_id()
        try:
            exists = rid == builtin or rid == "default" or self.db.get_role(rid) is not None
            if not exists:
                return {"ok": False, "error": f"角色 {rid} 不存在。"}
            if rid == "default" and builtin != "default":
                rid = builtin
            self.db.ensure_role(rid, rid)
            self.db.update_role(rid, name=nm)
        except Exception as exc:
            return {"ok": False, "error": f"改名失败：{exc}"}
        self._audit("role_rename", f"role={rid} name={nm}")
        return {"ok": True, "role_id": rid, "name": nm}

    def role_set_default(self, role_id: str) -> dict[str, Any]:
        """把某角色设为默认（未绑定 QQ 的消息走这个角色）。"""
        if self.config is None or self.db is None:
            return {"ok": False, "error": "插件未就绪"}
        builtin = self._builtin_role_id()
        rid = str(role_id or "").strip() or builtin
        if rid == "default" and builtin != "default":
            rid = builtin
        if rid != builtin:
            ok, rid = self._valid_role_id(rid)
            if not ok:
                return {"ok": False, "error": rid}
            try:
                if self.db.get_role(rid) is None:
                    return {"ok": False, "error": f"角色 {rid} 不存在，请先创建。"}
            except Exception as exc:
                return {"ok": False, "error": f"查询角色失败：{exc}"}
        try:
            bindings = {str(k): str(v) for k, v in self.config.role_bindings().items()}
        except Exception:
            bindings = {}
        if rid == builtin:
            bindings.pop("*", None)
        else:
            bindings["*"] = rid
        try:
            self._save_bindings(bindings)
        except Exception as exc:
            return {"ok": False, "error": f"保存失败：{exc}"}
        self._audit("role_default", rid)
        return {"ok": True, "role_id": rid, "default_target": rid, "bindings": bindings}

    def role_bind(self, user_id: str, role_id: str) -> dict[str, Any]:
        cfg = self.config
        if cfg is None:
            return {"ok": False, "error": "插件未就绪"}
        ok, uid = self._valid_user_id(user_id)
        if not ok:
            return {"ok": False, "error": uid}
        builtin = self._builtin_role_id()
        rid = str(role_id or "").strip() or builtin
        if rid == "default":
            rid = builtin
        if rid != builtin:
            ok2, rid = self._valid_role_id(rid)
            if not ok2:
                return {"ok": False, "error": rid}
            if self.db is None or self.db.get_role(rid) is None:
                return {"ok": False, "error": f"角色 {rid} 不存在，请先创建。"}
        elif self.db is not None and rid == builtin:
            # 兼容：内置角色可能还没有 roles 行，绑定/展示时补一行
            try:
                if rid != "default" and self.db.get_role(rid) is None:
                    self.db.ensure_role(rid, rid)
            except Exception:
                pass
        try:
            bindings = {str(k): str(v) for k, v in cfg.role_bindings().items()}
        except Exception:
            bindings = {}
        bindings[uid] = rid
        try:
            self._save_bindings(bindings)
        except Exception as exc:
            return {"ok": False, "error": f"保存绑定失败：{exc}"}
        self._audit("role_bind", f"{uid}={rid}")
        return {"ok": True, "user_id": uid, "role_id": rid, "bindings": bindings}

    def role_unbind(self, user_id: str) -> dict[str, Any]:
        cfg = self.config
        if cfg is None:
            return {"ok": False, "error": "插件未就绪"}
        ok, uid = self._valid_user_id(user_id)
        if not ok:
            return {"ok": False, "error": uid}
        try:
            bindings = {str(k): str(v) for k, v in cfg.role_bindings().items()}
        except Exception:
            bindings = {}
        if uid not in bindings:
            return {"ok": True, "user_id": uid, "removed": False, "bindings": bindings}
        bindings.pop(uid, None)
        try:
            self._save_bindings(bindings)
        except Exception as exc:
            return {"ok": False, "error": f"保存绑定失败：{exc}"}
        self._audit("role_unbind", uid)
        return {"ok": True, "user_id": uid, "removed": True, "bindings": bindings}

    def role_delete(self, role_id: str, *, force: bool = False) -> dict[str, Any]:
        """删除角色：自动解除指向它的 QQ 绑定（含默认 `*`），未绑定用户回退到内置角色。

        角色仍有关系/事件/记忆时默认拒绝；传 `force=True` 会一并清理这些数据。
        """
        cfg = self.config
        if self.db is None:
            return {"ok": False, "error": "数据库未就绪"}
        rid = str(role_id or "").strip()
        if not rid:
            return {"ok": False, "error": "角色 ID 不能为空。"}
        builtin = self._builtin_role_id()
        if rid.lower() == "default" or rid == builtin:
            return {"ok": False, "error": f"{builtin} 是内置默认角色，不能删除。"}
        try:
            if self.db.get_role(rid) is None:
                return {"ok": False, "error": f"角色 {rid} 不存在。"}
        except Exception as exc:
            return {"ok": False, "error": f"查询角色失败：{exc}"}
        bindings: dict[str, str] = {}
        if cfg is not None:
            try:
                bindings = {str(k): str(v) for k, v in cfg.role_bindings().items()}
            except Exception:
                bindings = {}
        bound = [u for u, r in bindings.items() if r == rid]
        try:
            counts = self.db.role_counts(rid)
        except Exception:
            counts = {}
        has_data = any(int(v or 0) for v in counts.values())
        if has_data and not force:
            return {
                "ok": False,
                "error": (
                    f"角色 {rid} 仍有数据（关系 {counts.get('relations', 0)} / 事件 {counts.get('events', 0)}"
                    f" / 记忆 {counts.get('memories', 0)}）；确认要连同数据一起删除请传 force=1。"
                ),
                "has_data": True,
                "counts": counts,
            }
        removed: list[str] = []
        for u in bound:
            bindings.pop(u, None)
            removed.append(u)
        if removed and cfg is not None:
            try:
                self._save_bindings(bindings)
            except Exception as exc:
                return {"ok": False, "error": f"解除绑定失败：{exc}"}
        purged: dict[str, Any] = {}
        try:
            if has_data:
                purged = self.db.purge_role(rid)
                self.db.delete_role(rid)
            else:
                self.db.delete_role(rid)
        except Exception as exc:
            return {"ok": False, "error": f"删除角色失败：{exc}"}
        fallback = self._default_target(bindings)
        self._audit("role_delete", rid + (" force=1" if has_data else ""))
        return {
            "ok": True,
            "role_id": rid,
            "removed_bindings": removed,
            "fallback": fallback,
            "default_target": fallback,
            "purged": purged,
        }

    def role_change_id(self, old_id: str, new_id: str, *, name: str = "") -> dict[str, Any]:
        """修改角色 ID：迁移该角色的全部数据（role_id 表列 + meta 键）并更新绑定。"""
        cfg = self.config
        if cfg is None or self.db is None:
            return {"ok": False, "error": "插件未就绪"}
        old = str(old_id or "").strip()
        if not old:
            return {"ok": False, "error": "原角色 ID 不能为空。"}
        builtin = self._builtin_role_id()
        try:
            exists = old == builtin or old == "default" or self.db.get_role(old) is not None
        except Exception as exc:
            return {"ok": False, "error": f"查询角色失败：{exc}"}
        if not exists:
            return {"ok": False, "error": f"角色 {old} 不存在。"}
        if old == "default" and builtin != "default":
            old = builtin
        ok, nid = self._valid_role_id(new_id, allow_builtin=True)
        if not ok:
            return {"ok": False, "error": nid}
        if nid == old:
            return {"ok": False, "error": "新旧角色 ID 相同，无需修改。"}
        if nid.lower() == "default" and old != builtin:
            return {"ok": False, "error": "default 是内置角色保留名，普通角色不能改成 default。"}
        if nid.lower() != "default" and nid == builtin:
            return {"ok": False, "error": f"角色 ID {nid} 是内置角色，不能重复使用。"}
        try:
            if self.db.get_role(nid) is not None:
                return {"ok": False, "error": f"角色 {nid} 已存在，请换一个 ID。"}
        except Exception as exc:
            return {"ok": False, "error": f"查询角色失败：{exc}"}
        is_builtin = old == builtin
        old_rec = None
        try:
            old_rec = self.db.get_role(old)
        except Exception:
            old_rec = None
        nm = str(name or "").strip() or (str(getattr(old_rec, "name", "") or "") or old)
        try:
            self.db.ensure_role(old, nm)
            self.db.ensure_role(nid, nm)
            migrated = self.db.migrate_role_id(old, nid)
            self.db.delete_role(old)
        except Exception as exc:
            return {"ok": False, "error": f"迁移角色数据失败：{exc}"}
        bindings: dict[str, str] = {}
        try:
            bindings = {str(k): str(v) for k, v in cfg.role_bindings().items()}
        except Exception:
            bindings = {}
        changed = [u for u, r in bindings.items() if r == old]
        for u in changed:
            bindings[u] = nid
        if is_builtin:
            try:
                self.db.set_meta("builtin_role_id", nid)
            except Exception:
                pass
            try:
                cfg.set_builtin_role_id(nid)
            except Exception:
                pass
        try:
            self._save_bindings(bindings)
        except Exception as exc:
            return {"ok": False, "error": f"角色数据已迁移，但保存绑定失败：{exc}", "partial": True}
        self._audit("role_change_id", f"{old} -> {nid}" + (" builtin=1" if is_builtin else ""))
        return {
            "ok": True,
            "old_id": old,
            "role_id": nid,
            "name": nm,
            "builtin": is_builtin,
            "migrated": migrated,
            "bindings": bindings,
            "default_target": self._default_target(bindings),
        }

    def relation_update(self, role_id: str, user_id: str, field: str, value: Any) -> dict[str, Any]:
        """面板直接修改某关系数值（与 `/companion state set` 相同语义）。"""
        state = getattr(self.plugin, "state", None)
        if state is None:
            return {"ok": False, "error": "状态管理器未就绪"}
        rid = str(role_id or "").strip() or self.role_id()
        uid = str(user_id or "").strip()
        if not uid:
            return {"ok": False, "error": "user_id 不能为空。"}
        fld = str(field or "").strip()
        try:
            from ..commands import STATE_FIELDS
        except Exception:
            STATE_FIELDS = {}
        if fld not in STATE_FIELDS:
            return {"ok": False, "error": f"不支持的字段：{fld}。"}
        try:
            num = float(value)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"值不合法：{value!r}。"}
        try:
            rel = state.get_or_create(rid, uid)
            ok = state.set_field(rel, fld, num)
        except Exception as exc:
            return {"ok": False, "error": f"修改失败：{exc}"}
        if not ok:
            return {"ok": False, "error": f"设置失败：{fld} 值不合法或超出范围（{value!r}）。"}
        return {
            "ok": True,
            "role_id": rid,
            "user_id": uid,
            "field": fld,
            "label": STATE_FIELDS.get(fld, fld),
            "value": getattr(rel, fld),
        }

    # ── 概览 ──────────────────────────────────────────────────
    def overview(self, umo: str = "") -> dict[str, Any]:
        role_id = self.role_id()
        now = self.now()
        out: dict[str, Any] = {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": _VERSION,
            "panel_enabled": self.enabled(),
            "role_id": role_id,
            "now": now,
            "umo": umo,
        }
        cfg = self.config
        if cfg is not None:
            try:
                out["config_count"] = len(_known_keys())
                out["switches"] = {
                    "memory_enabled": bool(cfg.get_bool("memory_enabled", True)),
                    "memory_cross_group_enabled": bool(cfg.get_bool("memory_cross_group_enabled", True)),
                    "memory_cross_private_group_enabled": bool(cfg.get_bool("memory_cross_private_group_enabled", True)),
                    "private_disclosure_enabled": bool(cfg.get_bool("private_disclosure_enabled", True)),
                    "proactive_enabled": bool(cfg.get_bool("proactive_enabled", True)),
                    "group_proactive_enabled": bool(cfg.get_bool("group_proactive_enabled", False)),
                    "bridge_enabled": bool(cfg.get_bool("bridge_enabled", True)),
                }
            except Exception:
                pass
        db = self.db
        if db is not None:
            try:
                out["db"] = db.stats()
            except Exception as exc:
                out["db_error"] = str(exc)
            try:
                rels = db.list_relations(role_id)
                out["relations"] = [
                    {
                        "user_id": r.user_id,
                        "affinity": r.affinity,
                        "trust": r.trust,
                        "intimacy": r.intimacy,
                        "libido": getattr(r, "libido", 0.0),
                        "mood": r.mood,
                        "energy": r.energy,
                        "social_energy": r.social_energy,
                        "relation_stage": r.relation_stage,
                        "last_talk_at": r.last_talk_at,
                    }
                    for r in (rels or [])[:50]
                ]
            except Exception as exc:
                out["relations_error"] = str(exc)
        memory = getattr(self.plugin, "memory", None)
        if memory is not None:
            try:
                out["memory"] = memory.stats(role_id)
            except Exception as exc:
                out["memory_error"] = str(exc)
        schedule = getattr(self.plugin, "schedule", None)
        if schedule is not None:
            try:
                cur = schedule.current(role_id, now)
                nxt = schedule.next(role_id, now)
                out["schedule"] = {
                    "current": getattr(cur, "activity", "") if cur is not None else "",
                    "next": getattr(nxt, "activity", "") if nxt is not None else "",
                    "sleeping": bool(schedule.is_sleeping(role_id, now)),
                }
            except Exception as exc:
                out["schedule_error"] = str(exc)
        proactive = getattr(self.plugin, "proactive", None)
        if proactive is not None:
            try:
                out["proactive"] = {
                    "enabled": bool(proactive.enabled()),
                    "paused_all": bool(proactive.paused("")),
                    "status": proactive.status(umo) if umo else "",
                    "targets": len(proactive.targets() or {}),
                }
            except Exception as exc:
                out["proactive_error"] = str(exc)
        return out

    # ── 记忆 ──────────────────────────────────────────────────
    def memories(self, *, query: str = "", limit: int = 20, role_id: str = "") -> dict[str, Any]:
        role_id = role_id or self.role_id()
        out: dict[str, Any] = {"ok": True, "role_id": role_id, "query": query, "items": [], "count": 0}
        memory = getattr(self.plugin, "memory", None)
        store = getattr(memory, "store", None) if memory is not None else None
        if store is None:
            out["error"] = "记忆系统未就绪"
            return out
        try:
            rows = store.list_memories(role_id, limit=max(1, int(limit or 20)))
        except Exception as exc:
            out["error"] = f"读取记忆失败：{exc}"
            return out
        items = []
        q = str(query or "").strip().lower()
        for m in rows:
            content = str(m.content or "")
            if q and q not in content.lower() and q not in str(m.summary or "").lower():
                continue
            items.append(
                {
                    "id": m.id,
                    "content": content,
                    "summary": m.summary or "",
                    "kind": m.kind,
                    "audience": m.audience,
                    "sensitivity": m.sensitivity,
                    "cross_scene_safe": bool(m.cross_scene_safe),
                    "subject_user_id": m.subject_user_id or "",
                    "importance": m.importance,
                    "confidence": m.confidence,
                    "durability": m.durability,
                    "salience": m.salience,
                    "status": m.status,
                    "origin_channel": m.origin_channel or "",
                    "origin_umo": m.origin_umo or "",
                    "origin_peer_id": m.origin_peer_id or "",
                    "merged_count": m.merged_count,
                    "recall_count": m.recall_count,
                    "occurred_at": m.occurred_at,
                    "last_seen_at": m.last_seen_at,
                    "created_at": m.created_at,
                }
            )
        out["items"] = items
        out["count"] = len(items)
        try:
            out["stats"] = store.stats()
        except Exception:
            pass
        try:
            out["core_blocks"] = [
                {
                    "id": b["id"],
                    "label": b["label"],
                    "content": b["content"],
                    "user_id": b["user_id"] or "",
                    "salience": b["salience"],
                    "pinned": bool(b["pinned"]),
                    "sensitivity": b["sensitivity"] or "normal",
                }
                for b in store.list_core_blocks(role_id)
            ]
        except Exception:
            out["core_blocks"] = []
        try:
            out["open_loops"] = [
                {
                    "id": getattr(o, "id", 0),
                    "topic": getattr(o, "topic", ""),
                    "kind": getattr(o, "kind", ""),
                    "due_at": getattr(o, "due_at", 0),
                    "status": getattr(o, "status", ""),
                    "created_at": getattr(o, "created_at", 0),
                }
                for o in store.list_open_loops(role_id, status="open", limit=50)
            ]
        except Exception:
            out["open_loops"] = []
        try:
            out["people"] = [
                {
                    "user_id": p["user_id"],
                    "nickname": p["nickname"] or "",
                    "summary": p["summary"] or "",
                    "confidence": p["confidence"],
                    "evidence_count": p["evidence_count"],
                    "sensitivity": p["sensitivity"],
                }
                for p in store.list_people(role_id, limit=50)
            ]
        except Exception:
            out["people"] = []
        if memory is not None:
            try:
                out["archived"] = memory.archived(role_id, limit=max(1, min(50, int(limit or 20))))
            except Exception:
                out["archived"] = []
            try:
                out["audit"] = memory.audit(limit=max(1, min(50, int(limit or 20))))
            except Exception:
                out["audit"] = []
        return out

    def memory_restore(self, memory_id: int, *, role_id: str = "") -> dict[str, Any]:
        role_id = role_id or self.role_id()
        memory = getattr(self.plugin, "memory", None)
        if memory is None:
            return {"ok": False, "error": "记忆系统未就绪"}
        try:
            return memory.restore(role_id, int(memory_id))
        except Exception as exc:
            return {"ok": False, "error": f"恢复失败：{exc}"}

    def memory_audit(self, *, limit: int = 20) -> dict[str, Any]:
        memory = getattr(self.plugin, "memory", None)
        if memory is None:
            return {"ok": False, "error": "记忆系统未就绪", "items": []}
        try:
            return {"ok": True, "items": memory.audit(limit=max(1, min(200, int(limit or 20))))}
        except Exception as exc:
            return {"ok": False, "error": f"读取审计失败：{exc}", "items": []}

    def events(self, *, role_id: str = "", limit: int = 50, kind: str = "") -> dict[str, Any]:
        """最近事件列表（面板「事件」页）。"""
        db = self.db
        if db is None:
            return {"ok": False, "error": "数据库未就绪", "items": [], "count": 0}
        rid = str(role_id or "").strip() or self.role_id()
        lim = max(1, min(200, int(limit or 50)))
        try:
            rows = db._query(
                "SELECT id, role_id, user_id, scope, kind, text, ts, channel, is_bot, summarized_at "
                "FROM events WHERE role_id=? ORDER BY ts DESC, id DESC LIMIT ?",
                (rid, lim),
            )
            total = db._one("SELECT COUNT(*) AS c FROM events WHERE role_id=?", (rid,))
            items = [
                {
                    "id": int(r["id"]),
                    "user_id": str(r["user_id"] or ""),
                    "kind": str(r["kind"] or ""),
                    "text": str(r["text"] or ""),
                    "ts": int(r["ts"] or 0),
                    "channel": str(r["channel"] or ""),
                    "is_bot": bool(r["is_bot"]),
                    "summarized": bool(r["summarized_at"]),
                }
                for r in rows
            ]
            return {"ok": True, "role_id": rid, "count": int(total["c"]) if total else 0, "items": items}
        except Exception as exc:
            return {"ok": False, "error": f"读取事件失败：{exc}", "items": [], "count": 0}

    # ── 日程 ──────────────────────────────────────────────────
    def schedule_view(self, *, role_id: str = "") -> dict[str, Any]:
        """某角色今日日程（面板「日程」页）：各段活动、当前/下一个、手头未完的事、临时事件。"""
        schedule = getattr(self.plugin, "schedule", None)
        clock = self.clock
        if schedule is None or clock is None or self.db is None:
            return {"ok": False, "error": "日程系统未就绪", "items": []}
        rid = str(role_id or "").strip() or self.role_id()
        try:
            now = int(clock.ts())
            today = clock.from_ts(now)
            slots = schedule.today_slots(rid, now)
            cur = schedule.current(rid, now)
            nxt = schedule.next(rid, now)
            cur_id = int(cur.id) if cur is not None else 0
            nxt_id = int(nxt.id) if nxt is not None else 0
            items: list[dict[str, Any]] = []
            for s in slots:
                start_ts = int(s.start_ts or 0)
                end_ts = int(s.end_ts or 0)
                if int(s.id) == cur_id:
                    phase = "current"
                elif int(s.id) == nxt_id:
                    phase = "next"
                elif end_ts <= now:
                    phase = "past"
                else:
                    phase = "future"
                items.append(
                    {
                        "id": int(s.id),
                        "start_ts": start_ts,
                        "end_ts": end_ts,
                        "start": clock.from_ts(start_ts).strftime("%H:%M"),
                        "end": clock.from_ts(end_ts).strftime("%H:%M"),
                        "activity": str(s.activity or ""),
                        "place": str(s.place or ""),
                        "status": str(s.status or ""),
                        "phase": phase,
                    }
                )
            ongoing = [
                {
                    "what": str(o.get("what") or ""),
                    "at": int(o.get("at", 0) or 0),
                    "at_text": clock.from_ts(int(o.get("at", 0) or 0)).strftime("%Y-%m-%d %H:%M")
                    if o.get("at")
                    else "",
                }
                for o in schedule.ongoing_tasks(rid, now)
            ]
            ev = schedule.temp_event(rid, now)
            event: dict[str, Any] = {}
            if ev:
                event = {
                    "activity": str(ev.get("activity") or ""),
                    "place": str(ev.get("place") or ""),
                    "start": clock.from_ts(int(ev.get("start", 0) or 0)).strftime("%H:%M"),
                    "end": clock.from_ts(int(ev.get("end", 0) or 0)).strftime("%H:%M"),
                    "minutes": int(ev.get("minutes", 0) or 0),
                }

            def _slot_dict(slot: Any) -> dict[str, Any]:
                return {
                    "id": int(slot.id),
                    "activity": str(slot.activity or ""),
                    "place": str(slot.place or ""),
                    "start": clock.from_ts(int(slot.start_ts)).strftime("%H:%M"),
                    "end": clock.from_ts(int(slot.end_ts)).strftime("%H:%M"),
                }

            gen_at = int(self.db.get_meta(f"schedule_generated_at:{rid}", 0) or 0)
            return {
                "ok": True,
                "role_id": rid,
                "now": now,
                "date": today.strftime("%Y-%m-%d"),
                "weekday": today.strftime("%A"),
                "life_enabled": bool(self.config.get_bool("life_enabled", True)) if self.config else True,
                "schedule_enabled": bool(self.config.get_bool("schedule_enabled", True)) if self.config else True,
                "has_day": bool(items),
                "sleeping": bool(schedule.is_sleeping(rid, now)),
                "generated_at": gen_at,
                "generated_at_text": clock.from_ts(gen_at).strftime("%Y-%m-%d %H:%M") if gen_at else "",
                "items": items,
                "current": _slot_dict(cur) if cur is not None else None,
                "next": _slot_dict(nxt) if nxt is not None else None,
                "ongoing": ongoing,
                "event": event,
                "describe_current": schedule.describe_current(rid, now),
            }
        except Exception as exc:
            return {"ok": False, "error": f"读取日程失败：{exc}", "items": []}

    def memory_search(self, query: str = "", *, top_k: int = 8, role_id: str = "") -> dict[str, Any]:
        role_id = role_id or self.role_id()
        memory = getattr(self.plugin, "memory", None)
        if memory is None:
            return {"ok": False, "error": "记忆系统未就绪", "hits": []}
        try:
            from .bridge import run_sync

            res = run_sync(memory.search(role_id, str(query or "")))
        except Exception as exc:
            return {"ok": False, "error": f"检索失败：{exc}", "hits": []}
        if not isinstance(res, dict):
            return {"ok": True, "hits": [], "raw": str(res)}
        if int(top_k or 8) > 0:
            res["hits"] = list(res.get("hits") or [])[: int(top_k or 8)]
        res.setdefault("ok", True)
        return res

    # ── 主动消息 ──────────────────────────────────────────────
    def proactive_view(self, umo: str = "", *, limit: int = 30) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "umo": umo, "ledger": [], "groups": [], "budget": {}}
        db = self.db
        if db is None:
            out["error"] = "数据库未就绪"
            return out
        try:
            out["ledger"] = [
                {
                    "id": r["id"],
                    "umo": r["umo"],
                    "user_id": r["user_id"],
                    "kind": r["kind"],
                    "intent": r["intent"],
                    "text": r["text"],
                    "state": r["state"],
                    "created_at": r["created_at"],
                    "sent_at": r["sent_at"],
                    "error": r["error"],
                }
                for r in db.recent_ledger(umo, limit=max(1, int(limit or 30)))
            ]
        except Exception as exc:
            out["ledger_error"] = str(exc)
        proactive = getattr(self.plugin, "proactive", None)
        try:
            if proactive is not None and hasattr(proactive, "budget_summary"):
                out["budget"] = proactive.budget_summary(umo)
            else:
                out["budget"] = db.get_budget(umo) if umo else {}
        except Exception:
            out["budget"] = {}
        try:
            out["groups"] = [
                {
                    "umo": g["umo"],
                    "last_message_at": g["last_message_at"],
                    "last_bot_at": g["last_bot_at"],
                    "flow_until": g["flow_until"],
                    "ignored_streak": g["ignored_streak"],
                    "topic_last_at": g["topic_last_at"],
                    "icebreak_last_at": g["icebreak_last_at"],
                }
                for g in db.list_group_states(limit=50)
            ]
        except Exception:
            out["groups"] = []
        proactive = getattr(self.plugin, "proactive", None)
        if proactive is not None:
            try:
                out["enabled"] = bool(proactive.enabled())
                out["paused_all"] = bool(proactive.paused(""))
                if umo:
                    out["paused"] = bool(proactive.paused(umo))
                    out["status"] = proactive.status(umo)
            except Exception:
                pass
        if umo:
            try:
                out["last_proactive"] = db.get_meta(f"last_proactive:{umo}") or {}
            except Exception:
                pass
        try:
            out["waiting"] = self._proactive_waiting(proactive, db, umo)
        except Exception as exc:
            out["waiting"] = {
                "count": 0,
                "pending_count": 0,
                "anchor_count": 0,
                "pending": [],
                "anchors": [],
                "urges": [],
                "targets": [],
                "error": str(exc),
            }
        return out

    # 与 proactive.engine.PENDING_TTL_SECONDS 保持一致：wake 在途消息超过该秒数视为失效
    _PENDING_TTL = 600

    def _proactive_waiting(self, proactive: Any, db: Any, umo: str = "") -> dict[str, Any]:
        """「等待触发」视图：在途 wake、到点/未到点的由头（anchor）、各目标冲动值与最近尝试。

        - pending：`proactive_pending:{umo}`（wake 模式已记账但主模型尚未回写的在途消息，TTL 600s）
        - anchors：`proactive_anchors:{umo}` 未消费、未过期的由头（loop 未完成话题 / 时间约定）；
          按 due_at 分 `waiting`（还没到点）与 `due`（到点可触发）
        - urges：`UrgeManager.summary(umo)` 冲动值
        - targets：`proactive_targets` 登记的会话 + 最近一次尝试摘要（`last_proactive`）
        选定 umo 时只看该会话；未指定时汇总全部已登记目标。
        """
        out: dict[str, Any] = {
            "now": 0,
            "count": 0,
            "pending_count": 0,
            "anchor_count": 0,
            "pending": [],
            "anchors": [],
            "urges": [],
            "targets": [],
        }
        try:
            now = int(self.clock.ts()) if self.clock is not None else int(time.time())
        except Exception:
            now = int(time.time())
        out["now"] = now
        targets: list[dict[str, Any]] = []
        try:
            if proactive is not None and hasattr(proactive, "targets"):
                targets = [t for t in proactive.targets() if isinstance(t, dict)]
        except Exception:
            targets = []
        tmap = {str(t.get("umo", "") or ""): t for t in targets}
        umos: list[str] = []
        if umo:
            umos = [umo]
        else:
            for t in targets:
                u = str(t.get("umo", "") or "")
                if u and u not in umos:
                    umos.append(u)
        ttl = int(self._PENDING_TTL)
        pending_items: list[dict[str, Any]] = []
        anchor_items: list[dict[str, Any]] = []
        urge_items: list[dict[str, Any]] = []
        target_rows: list[dict[str, Any]] = []
        for u in umos:
            t = tmap.get(u, {})
            try:
                raw_p = db.get_meta(f"proactive_pending:{u}", None)
            except Exception:
                raw_p = None
            pending = None
            if isinstance(raw_p, dict):
                try:
                    pts = int(raw_p.get("ts", 0) or 0)
                except Exception:
                    pts = 0
                if pts > 0 and (now - pts) <= ttl:
                    pending = raw_p
                    pending_items.append(
                        {
                            "umo": u,
                            "ledger_id": int(raw_p.get("ledger_id", 0) or 0),
                            "kind": str(raw_p.get("kind", "") or ""),
                            "intent": str(raw_p.get("intent", "") or ""),
                            "ts": pts,
                            "age_seconds": max(0, now - pts),
                            "ttl_seconds": ttl,
                            "expires_in_seconds": max(0, ttl - (now - pts)),
                            "user_id": str(raw_p.get("user_id", "") or ""),
                            "role_id": str(raw_p.get("role_id", "") or ""),
                            "is_group": bool(raw_p.get("is_group")),
                            "manual": bool(raw_p.get("manual")),
                            "gates": raw_p.get("gates") if isinstance(raw_p.get("gates"), list) else [],
                            "cue": str(raw_p.get("cue", "") or "")[:300],
                        }
                    )
            try:
                raw_a = db.get_meta(f"proactive_anchors:{u}", [])
            except Exception:
                raw_a = []
            for a in raw_a if isinstance(raw_a, list) else []:
                if not isinstance(a, dict) or not a.get("id"):
                    continue
                if int(a.get("consumed_at", 0) or 0) > 0:
                    continue
                try:
                    due = int(a.get("due_at", 0) or 0)
                    exp = int(a.get("expire_at", 0) or 0)
                except Exception:
                    continue
                if exp and now >= exp:
                    continue
                anchor_items.append(
                    {
                        "umo": u,
                        "id": str(a.get("id", "")),
                        "kind": str(a.get("kind", "") or ""),
                        "about": str(a.get("about", "") or "")[:80],
                        "loop_id": int(a.get("loop_id", 0) or 0),
                        "created_at": int(a.get("created_at", 0) or 0),
                        "due_at": due,
                        "expire_at": exp,
                        "due_in_seconds": max(0, due - now) if due else 0,
                        "expires_in_seconds": max(0, exp - now) if exp else 0,
                        "status": "due" if (due and now >= due) else "waiting",
                    }
                )
            urge: dict[str, Any] = {}
            try:
                if proactive is not None and hasattr(proactive, "urge") and hasattr(proactive.urge, "summary"):
                    urge = proactive.urge.summary(u)
            except Exception:
                urge = {}
            if urge:
                urge_items.append({"umo": u, **urge})
            try:
                last = db.get_meta(f"last_proactive:{u}", None) or {}
            except Exception:
                last = {}
            paused = False
            try:
                if proactive is not None and hasattr(proactive, "paused"):
                    paused = bool(proactive.paused(u))
            except Exception:
                paused = False
            if t:
                target_rows.append(
                    {
                        "umo": u,
                        "user_id": str(t.get("user_id", "") or ""),
                        "role_id": str(t.get("role_id", "") or ""),
                        "is_group": bool(t.get("is_group")),
                        "last_seen": int(t.get("last_seen", 0) or 0),
                        "registered_at": int(t.get("registered_at", 0) or 0),
                        "pending": pending is not None,
                        "pending_ledger_id": int((pending or {}).get("ledger_id", 0) or 0),
                        "paused": paused,
                        "last_proactive": last if isinstance(last, dict) else {},
                    }
                )
        pending_items.sort(key=lambda x: x["ts"])
        anchor_items.sort(key=lambda x: (0 if x["status"] == "due" else 1, x["due_at"] or 0))
        out["pending"] = pending_items
        out["anchors"] = anchor_items
        out["urges"] = urge_items
        out["targets"] = target_rows
        out["pending_count"] = len(pending_items)
        out["anchor_count"] = len(anchor_items)
        out["count"] = len(pending_items) + len(anchor_items)
        return out

    def proactive_action(self, action: str, *, umo: str = "", reason: str = "") -> dict[str, Any]:
        """面板操作：pause / resume / preview / trigger。"""
        proactive = getattr(self.plugin, "proactive", None)
        if proactive is None:
            return {"ok": False, "error": "主动消息模块未就绪"}
        act = str(action or "").strip().lower()
        try:
            if act == "pause":
                proactive.pause(umo or "", True)
                return {"ok": True, "action": "pause", "umo": umo, "reason": reason}
            if act == "resume":
                proactive.pause(umo or "", False)
                return {"ok": True, "action": "resume", "umo": umo}
            if act in ("preview", "trigger"):
                if not umo:
                    return {"ok": False, "error": "需要 umo"}
                from .bridge import run_sync

                res = run_sync(
                    proactive.try_once(
                        umo,
                        manual=True,
                        force=(act == "trigger"),
                        dry_run=(act == "preview"),
                    )
                )
                return {"ok": True, "action": act, "result": res}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": False, "error": f"未知操作：{action}"}

    # ── 配置 ──────────────────────────────────────────────────
    _ROLE_SCOPE_NAME = "角色配置项"

    def config_view(self, *, group: str = "", search: str = "", scope: str = "general", role_id: str = "") -> dict[str, Any]:
        cfg = self.config
        role_view = str(scope or "").strip().lower() == "role"
        out: dict[str, Any] = {
            "ok": True,
            "groups": [],
            "items": [],
            "issues": [],
            "providers": {},
            "scope": "role" if role_view else "general",
            "role_id": "",
            "roles": [],
        }
        if cfg is None:
            out["error"] = "配置未就绪"
            return out
        try:
            from ..roleplay.persona import ROLE_SCOPED_KEYS  # type: ignore
        except Exception:
            ROLE_SCOPED_KEYS = ()  # type: ignore
        rid = ""
        persona = getattr(self.plugin, "persona", None)
        if role_view:
            rid = str(role_id or "").strip() or self.role_id() or "default"
            # 角色不存在时回落 default（只读展示）
            try:
                rows = self.roles().get("roles", [])
                if rid not in {r.get("id") for r in rows}:
                    rid = "default"
                out["roles"] = [{"id": r.get("id"), "name": r.get("name") or r.get("id")} for r in rows]
            except Exception:
                out["roles"] = []
            out["role_id"] = rid
        try:
            out["providers"] = self.providers_view()
        except Exception:
            out["providers"] = {}
        meta = _schema_meta()
        try:
            from ..core.config import ENUMS, RANGES  # type: ignore
            from ..core.defaults import GROUPS, INTERNAL_DEFAULTS, TYPES  # type: ignore
        except Exception:
            try:
                from core.config import ENUMS, RANGES  # type: ignore
                from core.defaults import GROUPS, INTERNAL_DEFAULTS, TYPES  # type: ignore
            except Exception:
                ENUMS, RANGES, GROUPS, INTERNAL_DEFAULTS, TYPES = {}, {}, {}, {}, {}  # type: ignore
        try:
            out["issues"] = [{"key": k, "message": m} for k, m in cfg.validate()]
        except Exception:
            pass
        grouped = {}
        try:
            grouped = cfg.groups()
        except Exception:
            grouped = {}
        out["groups"] = [{"name": name, "count": len(keys)} for name, keys in grouped.items()]
        g = str(group or "").strip()
        s = str(search or "").strip().lower()
        for key in TYPES:
            is_role_key = key in ROLE_SCOPED_KEYS
            if role_view and not is_role_key:
                continue
            if not role_view and is_role_key:
                continue
            gname = self._ROLE_SCOPE_NAME if role_view else GROUPS.get(key, "")
            if g and gname != g and not gname.startswith(g):
                continue
            sm = meta.get(key) or {}
            desc = str(sm.get("description") or "")
            hint = str(sm.get("hint") or "")
            if s and s not in key.lower() and s not in gname.lower() and s not in desc.lower() and s not in hint.lower():
                continue
            explicit = False
            if role_view and persona is not None and rid != "default":
                try:
                    value = persona.get_field(key, rid)
                except Exception:
                    value = ""
                try:
                    explicit = bool(persona.role_has_override(rid, key))
                except Exception:
                    explicit = False
                if not hint:
                    hint = "留空保存 = 清除该角色的覆盖（回退默认角色/全局配置）。"
                else:
                    hint = hint + "（留空保存 = 清除该角色的覆盖，回退默认角色/全局配置）"
            else:
                try:
                    value = cfg.get(key)
                except Exception:
                    value = ""
                explicit = bool(cfg.is_explicit(key)) if hasattr(cfg, "is_explicit") else False
            if _is_secret_key(key):
                value = _mask(value)
            item = {
                "key": key,
                "group": gname,
                "type": TYPES.get(key, "string"),
                "value": value,
                "default": INTERNAL_DEFAULTS.get(key),
                "explicit": explicit,
                "description": desc,
                "hint": hint,
            }
            if key in ENUMS:
                item["enum"] = list(ENUMS[key])
            if key in RANGES:
                item["range"] = list(RANGES[key])
            pkind = _PROVIDER_KEY_KINDS.get(key)
            if pkind:
                item["provider_kind"] = pkind
            out["items"].append(item)
        if role_view:
            out["groups"] = [{"name": self._ROLE_SCOPE_NAME, "count": len(out["items"])}]
        return out

    def config_update(self, values: dict[str, Any], *, role_id: str = "", scope: str = "") -> dict[str, Any]:
        cfg = self.config
        out: dict[str, Any] = {"ok": True, "updated": [], "ignored": [], "issues": [], "role_id": "", "scope": "general"}
        if cfg is None:
            return {"ok": False, "error": "配置未就绪", "updated": [], "ignored": [], "issues": []}
        if not isinstance(values, dict):
            return {"ok": False, "error": "values 必须是对象", "updated": [], "ignored": [], "issues": []}
        known = _known_keys()
        try:
            from ..core.defaults import TYPES  # type: ignore
        except Exception:
            try:
                from core.defaults import TYPES  # type: ignore
            except Exception:
                TYPES = {}  # type: ignore
        try:
            from ..roleplay.persona import ROLE_SCOPED_KEYS  # type: ignore
        except Exception:
            ROLE_SCOPED_KEYS = ()  # type: ignore
        persona = getattr(self.plugin, "persona", None)
        rid = str(role_id or "").strip()
        role_scope = str(scope or "").strip().lower() == "role" and bool(rid)
        out["role_id"] = rid if role_scope else ""
        out["scope"] = "role" if role_scope else "general"
        for k, v in values.items():
            key = str(k)
            if key not in known:
                out["ignored"].append(key)
                continue
            try:
                if role_scope and key in ROLE_SCOPED_KEYS and persona is not None:
                    text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                    if not persona.set_field(key, text, rid):
                        out["issues"].append({"key": key, "message": "写入角色人设失败"})
                        continue
                    out["updated"].append(key)
                    continue
                typ = TYPES.get(key, "string")
                cfg.set(key, _coerce(key, v, typ), persist=True)
                out["updated"].append(key)
            except Exception as exc:
                out["issues"].append({"key": key, "message": str(exc)})
        try:
            cfg.save()
        except Exception:
            pass
        try:
            out["issues"].extend({"key": k, "message": m} for k, m in cfg.validate())
        except Exception:
            pass
        reload_fn = getattr(self.plugin, "reload_persona", None)
        if callable(reload_fn):
            try:
                reload_fn()
            except Exception:
                pass
        return out

    # ── 迁移 / 备份 / 诊断 ────────────────────────────────────
    def transfer_view(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "exports": [], "backups": [], "data_dir": ""}
        data_dir = Path(getattr(self.plugin, "data_dir", ".") or ".")
        out["data_dir"] = str(data_dir)
        exp = data_dir / "exports"
        if exp.is_dir():
            try:
                out["exports"] = [
                    {"name": p.name, "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
                    for p in sorted(exp.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]
                ]
            except Exception:
                pass
        bak = data_dir / "backups"
        if bak.is_dir():
            try:
                out["backups"] = [
                    {"name": p.name, "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
                    for p in sorted(bak.glob("*.db"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]
                ]
            except Exception:
                pass
        db = self.db
        if db is not None:
            try:
                out["stats"] = db.stats()
                out["schema_version"] = db.get_meta("schema_version")
            except Exception:
                pass
        return out

    # ── 备份 / 导入（面板按钮） ────────────────────────────────
    def backup_now(self) -> dict[str, Any]:
        """立即备份数据库（面板「立即备份」按钮）。"""
        ts = self.now()
        out: dict[str, Any] = {"ok": True, "path": "", "name": "", "size": 0, "ts": ts, "detail": ""}
        data_dir = Path(getattr(self.plugin, "data_dir", ".") or ".")
        path = ""
        memory = getattr(self.plugin, "memory", None)
        maintenance = getattr(memory, "maintenance", None) if memory is not None else None
        if maintenance is not None:
            try:
                res = maintenance.backup(now=ts, force=True)
                if res.get("ok") and res.get("path"):
                    path = str(res["path"])
                elif not res.get("ok"):
                    out["detail"] = f"maintenance.backup：{res.get('reason') or res.get('detail') or '失败'}"
            except Exception as exc:
                out["detail"] = f"maintenance.backup 异常：{exc}"
        if not path:
            db = self.db
            if db is None:
                return {"ok": False, "error": "数据库不可用", "path": "", "name": "", "size": 0, "ts": ts}
            try:
                out_dir = data_dir / "backups"
                out_dir.mkdir(parents=True, exist_ok=True)
                dest = out_dir / f"companion_{ts}.db"
                db.backup(str(dest))
                path = str(dest)
            except Exception as exc:
                return {"ok": False, "error": f"备份失败：{exc}", "path": "", "name": "", "size": 0, "ts": ts}
        p = Path(path)
        out["path"] = path
        out["name"] = p.name
        try:
            out["size"] = p.stat().st_size
        except Exception:
            pass
        return out

    def backup_download(self, name: str) -> dict[str, Any]:
        """读取 backups/ 下某个 .db 文件内容（base64），供面板下载。"""
        nm = Path(str(name or "")).name
        if not nm or not nm.endswith(".db"):
            return {"ok": False, "error": "无效的备份文件名（需要 .db）。"}
        data_dir = Path(getattr(self.plugin, "data_dir", ".") or ".")
        p = data_dir / "backups" / nm
        if not p.is_file():
            return {"ok": False, "error": f"备份文件不存在：{nm}"}
        try:
            raw = p.read_bytes()
        except Exception as exc:
            return {"ok": False, "error": f"读取备份失败：{exc}"}
        return {
            "ok": True,
            "name": nm,
            "size": len(raw),
            "data_b64": base64.b64encode(raw).decode("ascii"),
        }

    def import_db(self, data_b64: str, *, dry_run: bool = False, name: str = "") -> dict[str, Any]:
        """导入备份的 .db 文件：先落盘到 backups/ 并校验完整性，再恢复数据库。"""
        data_dir = Path(getattr(self.plugin, "data_dir", ".") or ".")
        out: dict[str, Any] = {"ok": False, "dry_run": bool(dry_run), "errors": [], "file": "", "tables": []}
        text = str(data_b64 or "").strip()
        if text.startswith("data:"):
            text = text.split(",", 1)[-1]
        try:
            raw = base64.b64decode(text, validate=False)
        except Exception as exc:
            out["errors"] = [f"备份内容 base64 解码失败：{exc}"]
            return out
        if len(raw) < 100 or raw[:16] != b"SQLite format 3\x00":
            out["errors"] = ["不是有效的 SQLite 备份文件（缺少 SQLite 文件头）。"]
            return out
        memory = getattr(self.plugin, "memory", None)
        maintenance = getattr(memory, "maintenance", None) if memory is not None else None
        if maintenance is None:
            out["errors"] = ["记忆维护模块不可用，无法恢复数据库。"]
            return out
        bak = data_dir / "backups"
        try:
            bak.mkdir(parents=True, exist_ok=True)
            fn = Path(str(name or "")).name
            if not fn or not fn.endswith(".db"):
                fn = f"upload_{self.now()}.db"
            dest = bak / fn
            if dest.exists() and not str(name or "").strip():
                dest = bak / f"upload_{self.now()}.db"
            if dest.exists():
                stem, suf = dest.stem, dest.suffix
                dest = bak / f"{stem}_{self.now()}{suf}"
            dest.write_bytes(raw)
        except Exception as exc:
            out["errors"] = [f"写入备份文件失败：{exc}"]
            return out
        out["file"] = str(dest)
        try:
            ver = maintenance.verify_backup(str(dest))
            if not ver.get("ok"):
                out["errors"] = [f"备份校验失败：{ver.get('reason') or ver.get('detail') or '未知原因'}"]
                return out
            out["tables"] = list(ver.get("tables") or [])
            if dry_run:
                out["ok"] = True
                return out
            res = maintenance.restore_backup(str(dest))
            if not res.get("ok"):
                out["errors"] = [f"恢复失败：{res.get('reason') or res.get('detail') or '未知原因'}"]
                return out
            out["ok"] = True
            out["restored"] = True
            out["tables"] = list(res.get("tables") or out["tables"])
            self._audit("import_db", f"file={dest.name} tables={len(out['tables'])}")
            return out
        except Exception as exc:
            out["errors"] = [f"恢复失败：{exc}"]
            return out

    def import_data(self, bundle: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
        """导入导出包（面板「导入」按钮）：配置 → 核心记忆 → 未完成话题 → 记忆。"""
        if not isinstance(bundle, dict):
            return {"ok": False, "dry_run": bool(dry_run), "errors": ["导入内容必须是 JSON 对象。"]}
        try:
            from .transfer import import_bundle as _import_bundle
        except Exception:  # pragma: no cover - 绝对导入回退
            from astrbot_plugin_humanoid_companion.web.transfer import import_bundle as _import_bundle
        try:
            return _import_bundle(self.plugin, bundle, dry_run=dry_run)
        except Exception as exc:
            return {"ok": False, "dry_run": bool(dry_run), "errors": [f"导入失败：{exc}"]}

    def import_named(self, name: str, *, dry_run: bool = False) -> dict[str, Any]:
        """按文件名导入：`exports/` 下的 JSON 导出包，或 `backups/` 下的 .db 备份。"""
        data_dir = Path(getattr(self.plugin, "data_dir", ".") or ".")
        fn = Path(str(name)).name
        if fn.endswith(".db"):
            bak = data_dir / "backups" / fn
            if not bak.is_file():
                return {"ok": False, "dry_run": bool(dry_run), "errors": [f"备份文件不存在：{name}"]}
            try:
                raw = bak.read_bytes()
            except Exception as exc:
                return {"ok": False, "dry_run": bool(dry_run), "errors": [f"读取备份失败：{exc}"]}
            return self.import_db(base64.b64encode(raw).decode("ascii"), dry_run=dry_run, name=fn)
        p = data_dir / "exports" / fn
        if not p.is_file():
            return {"ok": False, "dry_run": bool(dry_run), "errors": [f"导出文件不存在：{name}"]}
        try:
            bundle = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "dry_run": bool(dry_run), "errors": [f"JSON 解析失败：{exc}"]}
        return self.import_data(bundle, dry_run=dry_run)

    def diagnostics(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "checks": []}
        checks = out["checks"]

        def add(name: str, ok: bool, detail: str = "") -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

        cfg = self.config
        if cfg is not None:
            try:
                issues = cfg.validate()
                add("config", not issues, f"{len(issues)} 项校验问题" if issues else "配置校验通过")
            except Exception as exc:
                add("config", False, str(exc))
        db = self.db
        if db is not None:
            try:
                add("database", True, f"schema_version={db.get_meta('schema_version')} stats={db.stats()}")
            except Exception as exc:
                add("database", False, str(exc))
            try:
                ok = bool(db.integrity_check())
                add("integrity", ok, "ok" if ok else "integrity_check 失败")
            except Exception as exc:
                add("integrity", False, str(exc))
        data_dir = Path(getattr(self.plugin, "data_dir", ".") or ".")
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            probe = data_dir / ".hc_write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            add("data_dir", True, str(data_dir))
        except Exception as exc:
            add("data_dir", False, str(exc))
        memory = getattr(self.plugin, "memory", None)
        if memory is not None:
            try:
                add("memory", bool(memory.enabled()), f"stats={memory.stats(self.role_id())}")
            except Exception as exc:
                add("memory", False, str(exc))
        proactive = getattr(self.plugin, "proactive", None)
        if proactive is not None:
            try:
                add(
                    "proactive",
                    bool(proactive.enabled()),
                    f"paused_all={proactive.paused('')} targets={len(proactive.targets() or {})}",
                )
            except Exception as exc:
                add("proactive", False, str(exc))
        provider = getattr(self.plugin, "provider", None)
        if provider is not None:
            try:
                ok, used, budget = provider.budget_ok()
                add("llm_budget", bool(ok), f"used={used} budget={budget}")
            except Exception as exc:
                add("llm_budget", False, str(exc))
        add("bridge", True, "enabled" if getattr(self.plugin, "bridge", None) is not None else "missing")
        return out

    # ── HTTP 注册 ─────────────────────────────────────────────
    def _json_response(self, data: dict[str, Any], status: int = 200):
        try:
            from astrbot.api.web import json_response  # type: ignore

            return json_response(data, status_code=status)
        except Exception:
            return data

    async def _read_params(self) -> dict[str, Any]:
        """从 query + JSON body 读取参数。"""
        params: dict[str, Any] = {}
        try:
            from astrbot.api.web import request  # type: ignore

            try:
                q = getattr(request, "query", None)
                if q is not None:
                    for k in list(q.keys()):
                        try:
                            params[k] = q.get(k)
                        except Exception:
                            continue
            except Exception:
                pass
            try:
                body = await request.json(default=None)
                if isinstance(body, dict):
                    params.update(body)
            except Exception:
                pass
        except Exception:
            pass
        return params

    def register(self, context: Any) -> list[str]:
        """向 AstrBot 注册面板 API；返回注册的路由列表。"""
        if context is None or not hasattr(context, "register_web_api"):
            return []
        prefix = self.prefix()
        routes: list[str] = []

        async def _overview(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(self.overview(str(params.get("umo") or "")))

        async def _memories(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.memories(
                    query=str(params.get("query") or ""),
                    limit=int(params.get("limit") or 20),
                    role_id=str(params.get("role_id") or ""),
                )
            )

        async def _search(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.memory_search(
                    query=str(params.get("query") or ""),
                    top_k=int(params.get("top_k") or 8),
                    role_id=str(params.get("role_id") or ""),
                )
            )

        async def _memory_restore(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.memory_restore(
                    int(params.get("id") or params.get("memory_id") or 0),
                    role_id=str(params.get("role_id") or ""),
                )
            )

        async def _memory_audit(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(self.memory_audit(limit=int(params.get("limit") or 20)))

        async def _events(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.events(
                    role_id=str(params.get("role_id") or ""),
                    limit=int(params.get("limit") or 50),
                    kind=str(params.get("kind") or ""),
                )
            )

        async def _schedule(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(self.schedule_view(role_id=str(params.get("role_id") or "")))

        async def _proactive(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.proactive_view(umo=str(params.get("umo") or ""), limit=int(params.get("limit") or 30))
            )

        async def _proactive_action(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.proactive_action(
                    str(params.get("action") or ""),
                    umo=str(params.get("umo") or ""),
                    reason=str(params.get("reason") or ""),
                )
            )

        async def _config(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.config_view(
                    group=str(params.get("group") or ""),
                    search=str(params.get("search") or ""),
                    scope=str(params.get("scope") or "general"),
                    role_id=str(params.get("role_id") or ""),
                )
            )

        async def _config_update(**kwargs: Any):
            params = await self._read_params()
            values = params.get("values") if isinstance(params.get("values"), dict) else params
            return self._json_response(
                self.config_update(
                    values if isinstance(values, dict) else {},
                    role_id=str(params.get("role_id") or ""),
                    scope=str(params.get("scope") or ""),
                )
            )

        async def _transfer(**kwargs: Any):
            return self._json_response(self.transfer_view())

        async def _backup(**kwargs: Any):
            return self._json_response(self.backup_now())

        async def _import(**kwargs: Any):
            params = await self._read_params()
            dry = bool(params.get("dry_run"))
            db_b64 = params.get("db_b64") or params.get("file_b64") or params.get("data_b64")
            if isinstance(db_b64, str) and db_b64.strip():
                return self._json_response(
                    self.import_db(db_b64, dry_run=dry, name=str(params.get("name") or ""))
                )
            bundle = params.get("bundle") if isinstance(params.get("bundle"), dict) else None
            if bundle is None and isinstance(params.get("data"), dict):
                bundle = params.get("data")
            if bundle is None:
                name = str(params.get("name") or "").strip()
                if name:
                    return self._json_response(self.import_named(name, dry_run=dry))
                return self._json_response(
                    {"ok": False, "dry_run": dry, "errors": ["缺少导入内容（bundle、name 或 db_b64）。"]}
                )
            return self._json_response(self.import_data(bundle, dry_run=dry))

        async def _backup_download(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(self.backup_download(str(params.get("name") or "")))

        async def _roles(**kwargs: Any):
            return self._json_response(self.roles())

        async def _role_create(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_create(
                    str(params.get("role_id") or params.get("id") or ""),
                    str(params.get("name") or ""),
                    make_default=bool(params.get("make_default") or params.get("default")),
                )
            )

        async def _role_rename(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_rename(str(params.get("role_id") or params.get("id") or ""), str(params.get("name") or ""))
            )

        async def _role_default(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_set_default(str(params.get("role_id") or params.get("id") or ""))
            )

        async def _role_bind(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_bind(
                    str(params.get("user_id") or params.get("uid") or params.get("qq") or ""),
                    str(params.get("role_id") or params.get("role") or ""),
                )
            )

        async def _role_unbind(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_unbind(str(params.get("user_id") or params.get("uid") or params.get("qq") or ""))
            )

        async def _role_delete(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_delete(
                    str(params.get("role_id") or params.get("id") or ""),
                    force=bool(params.get("force") or params.get("purge")),
                )
            )

        async def _role_change_id(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.role_change_id(
                    str(params.get("old_id") or params.get("role_id") or params.get("id") or ""),
                    str(params.get("new_id") or params.get("new_role_id") or params.get("new") or ""),
                    name=str(params.get("name") or ""),
                )
            )

        async def _relation_update(**kwargs: Any):
            params = await self._read_params()
            return self._json_response(
                self.relation_update(
                    str(params.get("role_id") or ""),
                    str(params.get("user_id") or params.get("uid") or ""),
                    str(params.get("field") or ""),
                    params.get("value"),
                )
            )

        async def _diagnostics(**kwargs: Any):
            return self._json_response(self.diagnostics())

        handlers = [
            ("/panel/overview", _overview, ["GET"], "插件面板概览"),
            ("/panel/memories", _memories, ["GET"], "记忆列表/核心记忆/未完成/人物"),
            ("/panel/memory/search", _search, ["GET"], "记忆检索"),
            ("/panel/memory/restore", _memory_restore, ["POST"], "恢复归档/被取代的记忆"),
            ("/panel/memory/audit", _memory_audit, ["GET"], "记忆审计日志"),
            ("/panel/events", _events, ["GET"], "最近事件列表"),
            ("/panel/schedule", _schedule, ["GET"], "今日日程（当前/下一个/未完事/临时事件）"),
            ("/panel/proactive", _proactive, ["GET"], "主动消息账本与状态"),
            ("/panel/proactive/action", _proactive_action, ["POST"], "暂停/恢复/预览/触发主动消息"),
            ("/panel/config", _config, ["GET"], "配置分组与条目"),
            ("/panel/config/update", _config_update, ["POST"], "更新配置项"),
            ("/panel/transfer", _transfer, ["GET"], "导出与备份文件列表"),
            ("/panel/backup", _backup, ["POST"], "立即备份数据库"),
            ("/panel/backup/download", _backup_download, ["POST"], "下载数据库备份文件"),
            ("/panel/import", _import, ["POST"], "导入导出包或 .db 备份"),
            ("/panel/roles", _roles, ["GET"], "角色列表与 QQ 绑定"),
            ("/panel/roles/create", _role_create, ["POST"], "创建角色（可设为默认）"),
            ("/panel/roles/rename", _role_rename, ["POST"], "角色改名（含 default）"),
            ("/panel/roles/default", _role_default, ["POST"], "把角色设为默认"),
            ("/panel/roles/bind", _role_bind, ["POST"], "绑定 QQ 到角色"),
            ("/panel/roles/unbind", _role_unbind, ["POST"], "解绑 QQ 角色"),
            ("/panel/roles/delete", _role_delete, ["POST"], "删除角色（自动解绑，可 force 清理数据）"),
            ("/panel/roles/change-id", _role_change_id, ["POST"], "修改角色 ID（迁移数据与绑定）"),
            ("/panel/relation/update", _relation_update, ["POST"], "修改关系数值"),
            ("/panel/diagnostics", _diagnostics, ["GET"], "自检诊断"),
        ]
        for sub, handler, methods, desc in handlers:
            route = f"{prefix}{sub}"
            try:
                context.register_web_api(route, handler, methods, desc)
                routes.append(route)
            except Exception as exc:  # pragma: no cover - 由 AstrBot 环境决定
                logger.warning("注册面板 API 失败 %s: %s", route, exc)
        return routes
