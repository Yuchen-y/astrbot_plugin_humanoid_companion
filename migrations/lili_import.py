"""lili_state 迁移：把 lili_state 的配置与状态导入本插件。

来源（AstrBot data 目录下）：
- config/astrbot_plugin_lili_state_config.json（注意可能带 UTF-8 BOM）
- plugin_data/lili_state/<platform>_<MessageType>_<session>.json

状态文件结构：
{
  "affection": 65, "lewdness": 20, "depravity": 0, "emotion": 60,
  "stutter_done": false,
  "conversation_log": [{"role":"user","user_id":"...","content":"...","time":1794780211},
                        {"role":"assistant","time":...,"lili_thought":"..."}],
  "_last_date": "2026-11-16",
  "per_user": {"<uid>": {"affection":65,"lewdness":20,"depravity":0}}
}
群聊按 per_user 分人；私聊用文件级数值。

迁移原则：
- 只填空值：本插件配置项已有非空值时不覆盖。
- 状态写入 relations（affinity/lewdness/depravity/mood）；情绪映射 mood=(emotion-60)*2.5。
- conversation_log 截取最近 N 条写入 events（kind="lili_history"），供 M2 记忆总结使用。
- 迁移前自动备份数据库；记录 meta 与审计。
- 迁移完成后提示用户停用 lili_state（本插件不直接改 AstrBot 配置）。
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database
from ..core.errors import MIGRATION_ERROR, MIGRATION_NO_SOURCE
from ..core.models import Relation
from ..core.textutil import safe_name

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

LILI_CONFIG_NAME = "astrbot_plugin_lili_state_config.json"
LILI_STATE_DIRNAME = "lili_state"

# 直接同名的配置项（lili_state 配置 → 本插件配置）
SAME_NAME_KEYS = (
    "bot_name",
    "persona_core",
    "persona_emotion_rules",
    "persona_interests",
    "persona_background",
    "persona_oral_habits",
    "persona_taboos",
    "persona_style_extra",
    "persona_time_rules",
    "persona_interaction_styles",
    "persona_memory_rules",
    "reply_rules",
    "allow_erotic_content",
    "enable_lewdness",
    "enable_affection",
    "initial_affection",
    "initial_lewdness",
    "initial_depravity",
    "lewd_strong_keywords",
    "lewd_weak_keywords",
    "lewd_weak_keyword_min",
    "lewd_weak_min_chars",
    "lewd_long_reply_chars",
    "friend_list",
    "neighbor_classmate_list",
    "enemy_list",
    "nemesis_list",
    "unrestricted_list",
    "stutter_probability",
)

# 布尔值：即使本插件默认是 True/False 也允许迁移覆盖（因为默认值留空，只有用户显式设置才不覆盖）
BOOL_KEYS = ("allow_erotic_content", "enable_lewdness", "enable_affection")


def _split_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        raw = value.replace("，", ",").replace(";", ",").replace("；", ",")
        return [p.strip() for p in raw.split(",") if p.strip()]
    return []


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


class LiliImporter:
    """从 lili_state 导入配置与关系状态。"""

    def __init__(
        self,
        config: Config,
        db: Database,
        clock: Clock,
        data_root: str | Path | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self._data_root = Path(data_root) if data_root else None

    # ------------------------------------------------------------------ 路径
    def data_root(self) -> Path | None:
        if self._data_root is not None:
            return self._data_root
        candidates: list[Path] = [Path.cwd() / "data"]
        # <data>/plugins/<plugin>/migrations/lili_import.py → parents[3] = <data>
        here = Path(__file__).resolve()
        if len(here.parents) >= 4:
            candidates.append(here.parents[3])
        for c in candidates:
            if (c / "plugin_data" / LILI_STATE_DIRNAME).exists() or (
                c / "config" / LILI_CONFIG_NAME
            ).exists():
                return c
        return candidates[0]

    def config_path(self) -> Path:
        root = self.data_root()
        return (root / "config" / LILI_CONFIG_NAME) if root else Path(LILI_CONFIG_NAME)

    def state_dir(self) -> Path:
        root = self.data_root()
        return (root / "plugin_data" / LILI_STATE_DIRNAME) if root else Path(LILI_STATE_DIRNAME)

    def available(self) -> bool:
        return self.config_path().exists() or self.state_dir().is_dir()

    # ------------------------------------------------------------------ 读取
    def load_lili_config(self) -> dict[str, Any]:
        path = self.config_path()
        if not path.exists():
            return {}
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                with open(path, "r", encoding=enc) as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except Exception:
                continue
        logger.warning("读取 lili_state 配置失败: %s", path)
        return {}

    def state_files(self) -> list[Path]:
        d = self.state_dir()
        if not d.is_dir():
            return []
        return sorted(p for p in d.glob("*.json") if p.is_file())

    @staticmethod
    def parse_umo(filename: str) -> str:
        """default_FriendMessage_10001.json → default:FriendMessage:10001。"""
        stem = Path(filename).stem
        parts = stem.split("_", 2)
        if len(parts) == 3:
            return f"{parts[0]}:{parts[1]}:{parts[2]}"
        return stem

    @staticmethod
    def is_group_umo(umo: str) -> bool:
        return "GroupMessage" in umo

    @staticmethod
    def session_of(umo: str) -> str:
        parts = umo.split(":", 2)
        return parts[2] if len(parts) == 3 else umo

    # ------------------------------------------------------------------ 配置迁移
    def migrate_config(self, lili_cfg: dict[str, Any], dry_run: bool = False) -> list[str]:
        applied: list[str] = []
        # 已经迁移过的键不再重复处理：布尔键的“内部默认 True”与用户显式 True 无法区分，
        # 靠 meta 记录来保证重跑迁移的幂等性。
        migrated_meta = self.db.get_meta("lili_config_migrated") or []
        migrated = set(migrated_meta) if isinstance(migrated_meta, list) else set()
        for key in SAME_NAME_KEYS:
            if key in migrated:
                continue
            if key not in lili_cfg:
                continue
            value = lili_cfg.get(key)
            if value is None:
                continue
            # 列表/文本：空白不迁移
            if isinstance(value, str) and not value.strip():
                continue
            if isinstance(value, (list, tuple)) and not list(value):
                continue
            if self.config.is_explicit(key):
                continue  # 用户已显式设置，不覆盖
            if key in BOOL_KEYS:
                # 布尔项：lili_state 显式值优先（本插件布尔默认取内部默认，False 即“关闭”）
                if not dry_run:
                    self.config.set(key, bool(value), persist=True)
                applied.append(key)
                continue
            if key in ("friend_list", "neighbor_classmate_list", "enemy_list", "nemesis_list", "unrestricted_list"):
                if not dry_run:
                    self.config.set(key, _split_list(value), persist=True)
                applied.append(key)
                continue
            if key in (
                "initial_affection",
                "initial_lewdness",
                "initial_depravity",
                "lewd_weak_keyword_min",
                "lewd_weak_min_chars",
                "lewd_long_reply_chars",
                "stutter_probability",
            ):
                if not dry_run:
                    self.config.set(key, value, persist=True)
                applied.append(key)
                continue
            if not dry_run:
                self.config.set(key, value, persist=True)
            applied.append(key)
        if applied and not dry_run:
            try:
                self.db.set_meta("lili_config_migrated", sorted(migrated | set(applied)))
            except Exception as exc:  # pragma: no cover - 防御
                logger.debug("记录迁移配置键失败: %s", exc)
            try:
                self.config.save()
            except Exception as exc:
                logger.warning("保存迁移后的配置失败: %s", exc)
        return applied

    # ------------------------------------------------------------------ 状态迁移
    def migrate_states(self, dry_run: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "files": 0,
            "relations": 0,
            "events": 0,
            "skipped": [],
            "errors": [],
        }
        max_log = max(0, self.config.get_int("lili_history_max_events", 30))
        for path in self.state_files():
            try:
                with open(path, "r", encoding="utf-8-sig") as f:
                    state = json.load(f)
                if not isinstance(state, dict):
                    continue
                umo = self.parse_umo(path.name)
                is_group = self.is_group_umo(umo)
                result["files"] += 1
                now = int(state.get("_last_date_ts") or self.clock.ts())

                # 关系数值
                per_user = state.get("per_user") or {}
                if is_group and isinstance(per_user, dict) and per_user:
                    for uid, bucket in per_user.items():
                        if not isinstance(bucket, dict):
                            continue
                        rel = self._apply_relation(
                            str(uid), bucket, state, now, dry_run=dry_run, is_group=True
                        )
                        if rel:
                            result["relations"] += 1
                else:
                    uid = self.session_of(umo)
                    # 群聊无 per_user 时以会话 id 作为 key（兼容旧文件）
                    bucket = {
                        "affection": state.get("affection"),
                        "lewdness": state.get("lewdness"),
                        "depravity": state.get("depravity"),
                    }
                    rel = self._apply_relation(uid, bucket, state, now, dry_run=dry_run, is_group=is_group)
                    if rel:
                        result["relations"] += 1

                # 对话日志 → events（M2 记忆总结素材）
                log = state.get("conversation_log") or []
                if isinstance(log, list) and max_log > 0 and not dry_run:
                    entries = log[-max_log:]
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        role = str(entry.get("role", "") or "")
                        if role == "user":
                            text = str(entry.get("content", "") or "").strip()
                            uid = str(entry.get("user_id", "") or self.session_of(umo))
                            kind = "lili_user"
                        elif role == "assistant":
                            text = str(entry.get("lili_thought", "") or "").strip()
                            uid = str(entry.get("user_id", "") or self.session_of(umo))
                            kind = "lili_bot"
                        else:
                            continue
                        if not text:
                            continue
                        ts = _to_int(entry.get("time"), now) or now
                        role_id = self.config.role_for(uid)
                        # 幂等：同一文件重复迁移时不重复写入相同事件
                        exists = any(
                            int(row["ts"]) == ts and str(row["text"]) == text[:500]
                            for row in self.db.recent_events(
                                role_id, uid, limit=100, kinds=[kind], since_ts=ts - 1
                            )
                        )
                        if exists:
                            continue
                        self.db.add_event(
                            role_id,
                            uid,
                            kind=kind,
                            text=text[:500],
                            scope="group" if is_group else "private",
                            ts=ts,
                            meta={"source": "lili_state", "umo": umo},
                        )
                        result["events"] += 1
            except Exception as exc:
                result["errors"].append(f"{path.name}: {exc}")
                logger.warning("迁移 %s 失败: %s", path.name, exc)
        return result

    def _apply_relation(
        self,
        uid: str,
        bucket: dict[str, Any],
        state: dict[str, Any],
        now: int,
        dry_run: bool = False,
        is_group: bool = False,
    ) -> Relation | None:
        uid = str(uid).strip()
        if not uid:
            return None
        role_id = self.config.role_for(uid)
        rel = self.db.get_relation(role_id, uid)
        is_new = rel is None
        if rel is None:
            rel = Relation(role_id=role_id, user_id=uid)
        aff = bucket.get("affection")
        lew = bucket.get("lewdness")
        dep = bucket.get("depravity")
        changed = False
        # 已有关系且非默认值时不覆盖；否则写入
        init_aff = self.config.get_float("initial_affection", 65.0)
        if aff is not None and (is_new or rel.affinity in (0, init_aff)):
            rel.affinity = max(0.0, min(100.0, float(aff)))
            changed = True
        if lew is not None:
            rel.lewdness = max(0.0, min(100.0, float(lew)))
            changed = True
        if dep is not None:
            rel.depravity = max(0.0, min(100.0, float(dep)))
            changed = True
        # 情绪（emotion 60 为平静；群聊情绪是群级，私聊取文件级）
        emotion = state.get("emotion")
        if not is_group and emotion is not None:
            rel.mood = max(-100.0, min(100.0, (float(emotion) - 60.0) * 2.5))
            changed = True
        if not changed:
            return None
        rel.updated_at = now
        if not dry_run:
            self.db.save_relation(rel)
        return rel

    # ------------------------------------------------------------------ 入口
    async def run(self, dry_run: bool = False, umo: str = "") -> dict[str, Any]:
        if not self.available():
            return {
                "ok": False,
                "reason": MIGRATION_NO_SOURCE,
                "detail": f"未找到 lili_state 数据：{self.config_path()} / {self.state_dir()}",
            }
        ts = self.clock.ts()
        backup_path = ""
        if not dry_run and self.config.get_bool("migration_backup", True):
            try:
                backup_dir = self.db.path.parent / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                dest = backup_dir / f"pre_lili_migration_{ts}.db"
                self.db.backup(str(dest))
                backup_path = str(dest)
            except Exception as exc:
                logger.warning("迁移前备份失败: %s", exc)
        lili_cfg = self.load_lili_config()
        applied = self.migrate_config(lili_cfg, dry_run=dry_run)
        states = self.migrate_states(dry_run=dry_run)
        result: dict[str, Any] = {
            "ok": not states.get("errors"),
            "reason": "" if not states.get("errors") else MIGRATION_ERROR,
            "dry_run": dry_run,
            "config_applied": applied,
            "files": states.get("files", 0),
            "relations": states.get("relations", 0),
            "events": states.get("events", 0),
            "errors": states.get("errors", []),
            "backup": backup_path,
            "source_config": str(self.config_path()),
            "source_states": str(self.state_dir()),
            "disable_hint": "迁移完成后请在 AstrBot 面板或配置中停用 astrbot_plugin_lili_state，避免两套状态同时注入。",
        }
        if not dry_run:
            self.db.set_meta(
                "lili_migration",
                {
                    "ts": ts,
                    "config_applied": applied,
                    "files": result["files"],
                    "relations": result["relations"],
                    "events": result["events"],
                    "backup": backup_path,
                },
            )
            self.db.add_audit("migration", "lili_state", json.dumps(result, ensure_ascii=False)[:1000])
        return result

    def summary_text(self, result: dict[str, Any]) -> str:
        if not result.get("ok"):
            return f"迁移未完成：{result.get('detail') or result.get('reason') or '未知错误'}"
        lines = [
            "lili_state 迁移完成" + ("（预演）" if result.get("dry_run") else ""),
            f"配置文件：{result.get('source_config')}",
            f"状态目录：{result.get('source_states')}",
            f"状态文件 {result.get('files', 0)} 个，关系 {result.get('relations', 0)} 条，历史事件 {result.get('events', 0)} 条",
        ]
        applied = result.get("config_applied") or []
        if applied:
            lines.append("已填充配置项：" + "、".join(applied))
        if result.get("backup"):
            lines.append(f"迁移前备份：{result['backup']}")
        if result.get("errors"):
            lines.append("错误：" + "；".join(result["errors"][:3]))
        lines.append(result.get("disable_hint", ""))
        return "\n".join(l for l in lines if l)
