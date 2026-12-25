"""导出 / 导入（M4）：把配置、记忆、核心记忆、未完成话题与元数据打包成可回滚的 JSON 包。

约定：
- 导出包 `schema = "humanoid_companion.export.v1"`，含 `config` / `memories` / `core_blocks` /
  `open_loops` / `meta` / `stats`。
- 记忆导出默认脱敏（`redact=True`）：不写原文，只写摘要占位与元数据；显式 `redact=False` 才带正文。
- 导入前默认先做一次数据库备份（`migration_backup`），失败可回滚。
- 导入幂等：记忆按 `fingerprint`（`store.insert_memory` 内置）去重；核心记忆按 `(role_id, label)` 覆盖。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

EXPORT_SCHEMA = "humanoid_companion.export.v1"


def _known_config_keys() -> set[str]:
    try:
        from ..core.defaults import TYPES  # type: ignore

        return set(TYPES)
    except Exception:
        try:
            from core.defaults import TYPES  # type: ignore

            return set(TYPES)
        except Exception:
            return set()


def _ts(plugin: Any) -> int:
    try:
        return int(plugin.clock.ts())
    except Exception:
        return int(time.time())


def _data_dir(plugin: Any) -> Path:
    d = Path(getattr(plugin, "data_dir", ".") or ".")
    d.mkdir(parents=True, exist_ok=True)
    return d


def export_bundle(
    plugin: Any,
    *,
    redact: bool = True,
    include_memories: bool = True,
    include_config: bool = True,
) -> dict[str, Any]:
    """构造导出包（纯数据，不落盘）。"""
    ts = _ts(plugin)
    bundle: dict[str, Any] = {
        "schema": EXPORT_SCHEMA,
        "exported_at": ts,
        "config": {},
        "memories": [],
        "core_blocks": [],
        "open_loops": [],
        "meta": {},
        "stats": {},
    }
    config = getattr(plugin, "config", None)
    if include_config and config is not None:
        try:
            bundle["config"] = config.effective()
        except Exception:
            bundle["config"] = {}
    db = getattr(plugin, "db", None)
    if db is not None:
        try:
            bundle["stats"] = db.stats()
        except Exception:
            bundle["stats"] = {}
        try:
            bundle["meta"] = {
                "lili_migration": db.get_meta("lili_migration"),
                "schema_version": db.get_meta("schema_version"),
            }
        except Exception:
            bundle["meta"] = {}

    memory = getattr(plugin, "memory", None)
    store = getattr(memory, "store", None) if memory is not None else None
    if include_memories and store is not None:
        try:
            rows = store.list_memories("default", limit=5000)
        except Exception:
            rows = []
        for m in rows:
            item = {
                "content": "" if redact else str(m.content or ""),
                "summary": str(m.summary or ""),
                "kind": m.kind,
                "audience": m.audience,
                "sensitivity": m.sensitivity,
                "cross_scene_safe": bool(m.cross_scene_safe),
                "subject_user_id": m.subject_user_id or "",
                "importance": float(m.importance or 0.0),
                "confidence": float(m.confidence or 0.0),
                "durability": m.durability,
                "salience": float(m.salience or 0.0),
                "source": m.source or "",
                "occurred_at": int(m.occurred_at or 0),
                "origin_umo": m.origin_umo or "",
                "origin_channel": m.origin_channel or "",
                "origin_peer_id": m.origin_peer_id or "",
                "origin_platform": m.origin_platform or "",
                "redacted": bool(redact),
            }
            bundle["memories"].append(item)
        try:
            for b in store.list_core_blocks("default"):
                bundle["core_blocks"].append(
                    {
                        "label": b["label"],
                        "content": "" if redact else str(b["content"] or ""),
                        "user_id": b["user_id"] or "",
                        "salience": float(b["salience"] or 0.0),
                        "pinned": bool(b["pinned"]),
                        "sensitivity": b["sensitivity"] or "normal",
                        "redacted": bool(redact),
                    }
                )
        except Exception:
            pass
        try:
            for o in store.list_open_loops("default", status="open", limit=500):
                bundle["open_loops"].append(
                    {
                        "topic": "" if redact else str(getattr(o, "topic", "") or ""),
                        "kind": getattr(o, "kind", "topic") or "topic",
                        "due_at": int(getattr(o, "due_at", 0) or 0),
                        "audience": getattr(o, "audience", "user") or "user",
                        "sensitivity": getattr(o, "sensitivity", "normal") or "normal",
                        "redacted": bool(redact),
                    }
                )
        except Exception:
            pass
    return bundle


def write_export(plugin: Any, *, redact: bool = True) -> Path:
    """把导出包写入 `data_dir/exports/export_<ts>.json`。"""
    bundle = export_bundle(plugin, redact=redact)
    out_dir = _data_dir(plugin) / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"export_{bundle['exported_at']}.json"
    path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _backup_before_import(plugin: Any) -> str:
    """导入前自动备份数据库（受 `migration_backup` 控制）。"""
    config = getattr(plugin, "config", None)
    enabled = True
    if config is not None:
        try:
            enabled = bool(config.get_bool("migration_backup", True))
        except Exception:
            enabled = True
    if not enabled:
        return ""
    db = getattr(plugin, "db", None)
    if db is None:
        return ""
    try:
        out_dir = _data_dir(plugin) / "backups"
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / f"pre_import_{_ts(plugin)}.db"
        db.backup(str(dest))
        return str(dest)
    except Exception:
        return ""


def import_bundle(plugin: Any, data: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    """导入导出包：配置 → 核心记忆 → 未完成话题 → 记忆。

    返回 `{ok, config, memories, core_blocks, open_loops, skipped, backup, errors}`。
    """
    out: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(dry_run),
        "config": 0,
        "memories": 0,
        "core_blocks": 0,
        "open_loops": 0,
        "skipped": 0,
        "backup": "",
        "errors": [],
    }
    if not isinstance(data, dict):
        out["ok"] = False
        out["errors"].append("导入内容必须是 JSON 对象。")
        return out
    schema = str(data.get("schema") or "")
    if schema and schema != EXPORT_SCHEMA:
        out["errors"].append(f"未知导出包 schema：{schema}（仍尝试按字段导入）")

    if not dry_run:
        out["backup"] = _backup_before_import(plugin)

    # 1) 配置
    config = getattr(plugin, "config", None)
    cfg_values = data.get("config")
    if isinstance(cfg_values, dict) and cfg_values and config is not None:
        try:
            if dry_run:
                out["config"] = sum(1 for k in cfg_values if k in _known_config_keys())
            else:
                out["config"] = config.import_values(cfg_values)
                config.save()
                reload_fn = getattr(plugin, "reload_persona", None)
                if callable(reload_fn):
                    reload_fn()
        except Exception as exc:
            out["errors"].append(f"配置导入失败：{exc}")

    memory = getattr(plugin, "memory", None)
    store = getattr(memory, "store", None) if memory is not None else None
    if store is None:
        return out

    # 2) 核心记忆
    for b in data.get("core_blocks") or []:
        if not isinstance(b, dict):
            continue
        label = str(b.get("label") or "").strip()
        content = str(b.get("content") or "").strip()
        if not label or not content:
            out["skipped"] += 1
            continue
        if dry_run:
            out["core_blocks"] += 1
            continue
        try:
            store.upsert_core_block(
                "default",
                label=label,
                content=content,
                user_id=str(b.get("user_id") or ""),
                salience=float(b.get("salience") or 0.5),
                pinned=bool(b.get("pinned")),
                sensitivity=str(b.get("sensitivity") or "normal"),
            )
            out["core_blocks"] += 1
        except Exception as exc:
            out["errors"].append(f"核心记忆导入失败：{exc}")

    # 3) 未完成话题
    for o in data.get("open_loops") or []:
        if not isinstance(o, dict):
            continue
        topic = str(o.get("topic") or "").strip()
        if not topic:
            out["skipped"] += 1
            continue
        if dry_run:
            out["open_loops"] += 1
            continue
        try:
            store.add_open_loop(
                "default",
                topic=topic,
                kind=str(o.get("kind") or "topic"),
                due_at=int(o.get("due_at") or 0),
                audience=str(o.get("audience") or "user"),
                sensitivity=str(o.get("sensitivity") or "normal"),
            )
            out["open_loops"] += 1
        except Exception as exc:
            out["errors"].append(f"未完成话题导入失败：{exc}")

    # 4) 记忆
    from ..memory.store import Memory  # 延迟导入，避免包初始化顺序问题

    for m in data.get("memories") or []:
        if not isinstance(m, dict):
            continue
        content = str(m.get("content") or "").strip()
        if not content or bool(m.get("redacted")):
            out["skipped"] += 1
            continue
        if dry_run:
            out["memories"] += 1
            continue
        try:
            mem = Memory(
                role_id="default",
                user_id=str(m.get("subject_user_id") or ""),
                subject_user_id=str(m.get("subject_user_id") or ""),
                kind=str(m.get("kind") or "fact"),
                content=content,
                summary=str(m.get("summary") or ""),
                importance=float(m.get("importance") or 0.3),
                confidence=float(m.get("confidence") or 0.5),
                durability=str(m.get("durability") or "normal"),
                salience=float(m.get("salience") or 0.3),
                source=str(m.get("source") or "import"),
                occurred_at=int(m.get("occurred_at") or 0),
                audience=str(m.get("audience") or "user"),
                sensitivity=str(m.get("sensitivity") or "normal"),
                cross_scene_safe=bool(m.get("cross_scene_safe")),
                origin_umo=str(m.get("origin_umo") or ""),
                origin_channel=str(m.get("origin_channel") or ""),
                origin_peer_id=str(m.get("origin_peer_id") or ""),
                origin_platform=str(m.get("origin_platform") or ""),
            )
            before = store.count_memories("default")
            store.insert_memory(mem)
            after = store.count_memories("default")
            if after > before:
                out["memories"] += 1
            else:
                out["skipped"] += 1
        except Exception as exc:
            out["errors"].append(f"记忆导入失败：{exc}")

    return out


def import_file(plugin: Any, path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    """从 JSON 文件导入。"""
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "dry_run": bool(dry_run), "errors": [f"文件不存在：{p}"]}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "dry_run": bool(dry_run), "errors": [f"JSON 解析失败：{exc}"]}
    return import_bundle(plugin, data, dry_run=dry_run)


def list_exports(plugin: Any, limit: int = 20) -> list[dict[str, Any]]:
    """列出导出文件（最新在前）。"""
    out_dir = _data_dir(plugin) / "exports"
    if not out_dir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(out_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[: max(1, int(limit))]:
        try:
            items.append({"name": p.name, "path": str(p), "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)})
        except Exception:
            continue
    return items
