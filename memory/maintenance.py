"""记忆维护：衰减归档、保留期清理、备份、WAL checkpoint。

对应 docs/M2_MEMORY.md §3.8 / §3.9。所有任务都是幂等的，由 meta 记录上次执行时间。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..core.textutil import truncate
from .audience import cfg_flag, cfg_int
from .store import MemoryStore, freshness

DEFAULT_DECAY_AFTER_DAYS = 90
DEFAULT_DECAY_IDLE_DAYS = 45
DEFAULT_DECAY_SCORE_THRESHOLD = 65
DEFAULT_DECAY_MAX_IMPORTANCE = 74
DEFAULT_DECAY_FADE_FLOOR = 25
DEFAULT_DECAY_SCAN_LIMIT = 2000
DEFAULT_DECAY_INTERVAL_HOURS = 24
DEFAULT_DECAY_SUMMARY_CHARS = 900
DEFAULT_BACKUP_RETENTION_DAYS = 7
DEFAULT_BACKUP_MAX_TOTAL_MB = 512
DEFAULT_RETENTION_RAW_EVENT_DAYS = 30
DEFAULT_RETENTION_TIMELINE_DAYS = 30
DEFAULT_RETENTION_INJECTION_LOG_DAYS = 14
DEFAULT_WAL_CHECKPOINT_SECONDS = 1800


class Maintenance:
    def __init__(self, config: Any, db: Any, clock: Any, store: MemoryStore, data_dir: Any = None) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.store = store
        self.data_dir = Path(data_dir) if data_dir else None

    # ------------------------------------------------------------------ 工具
    def _flag(self, key: str, default: bool = False) -> bool:
        return cfg_flag(self.config, key, default)

    def _int(self, key: str, default: int = 0) -> int:
        return cfg_int(self.config, key, default)

    def now(self) -> int:
        return self.store.now()

    def _meta(self, key: str, default: Any = None) -> Any:
        try:
            return self.db.get_meta(key, default)
        except Exception:
            return default

    def _set_meta(self, key: str, value: Any) -> None:
        try:
            self.db.set_meta(key, value)
        except Exception:
            pass

    def _due(self, key: str, interval_seconds: int, now: int) -> bool:
        if interval_seconds <= 0:
            return True
        last = int(self._meta(key, 0) or 0)
        return now - last >= interval_seconds

    # ------------------------------------------------------------------ 衰减
    def score_percent(self, mem: Any, now: int | None = None) -> int:
        """0–100 的「记忆温度」：新鲜度 * 重要度 + 强化加成。"""
        t = int(now if now is not None else self.now())
        fresh = freshness(int(getattr(mem, "occurred_at", 0) or t), t, str(getattr(mem, "durability", "normal") or "normal"))
        try:
            imp = float(getattr(mem, "importance", 0.5) or 0.5)
        except Exception:
            imp = 0.5
        try:
            sal = float(getattr(mem, "salience", 0.3) or 0.3)
        except Exception:
            sal = 0.3
        try:
            reinf = float(getattr(mem, "reinforcement", 0.0) or 0.0)
        except Exception:
            reinf = 0.0
        base = 100.0 * (0.55 * fresh + 0.30 * imp + 0.15 * sal)
        base += min(12.0, max(0.0, reinf) * 12.0)
        return int(max(0, min(100, round(base))))

    def decay(self, role_id: str, *, now: int | None = None, dry_run: bool = False) -> dict[str, Any]:
        """扫描长期未访问且温度低的记忆：归档或降权。"""
        if not self._flag("decay_enabled", True):
            return {"ok": True, "reason": "DISABLED", "scanned": 0, "archived": 0, "faded": 0}
        t = int(now if now is not None else self.now())
        after_days = max(1, self._int("decay_after_days", DEFAULT_DECAY_AFTER_DAYS))
        idle_days = max(1, self._int("decay_idle_days", DEFAULT_DECAY_IDLE_DAYS))
        thresh = self._int("decay_score_threshold_percent", DEFAULT_DECAY_SCORE_THRESHOLD)
        max_imp = self._int("decay_max_importance_percent", DEFAULT_DECAY_MAX_IMPORTANCE)
        floor = self._int("decay_fade_floor_percent", DEFAULT_DECAY_FADE_FLOOR)
        scan = max(1, self._int("decay_scan_limit", DEFAULT_DECAY_SCAN_LIMIT))
        archive_no_summary = self._flag("decay_archive_without_summary", False)
        rows = self.db._query(
            """SELECT * FROM memories WHERE role_id=? AND status='active'
               ORDER BY importance ASC, occurred_at ASC LIMIT ?""",
            (role_id, scan),
        )
        scanned = archived = faded = 0
        for row in rows:
            scanned += 1
            mem = self.store.get_memory(int(row["id"]))
            if mem is None:
                continue
            occurred = int(mem.occurred_at or mem.created_at or t)
            last_seen = int(mem.last_recalled_at or 0) or occurred
            age_days = (t - occurred) / 86400.0
            idle = (t - last_seen) / 86400.0
            if age_days < after_days or idle < idle_days:
                continue
            score = self.score_percent(mem, t)
            if score >= thresh:
                continue
            # 有来源摘要（被总结过）才允许归档；否则降权
            has_summary = False
            try:
                ev = list(mem.evidence_event_ids or [])
                if ev:
                    ph = ",".join("?" for _ in ev)
                    r = self.db._one(
                        f"SELECT COUNT(*) AS c FROM events WHERE id IN ({ph}) AND summary_id IS NOT NULL",
                        tuple(ev),
                    )
                    has_summary = bool(r and int(r["c"]) > 0)
            except Exception:
                has_summary = False
            if archive_no_summary or has_summary:
                if not dry_run:
                    mem.status = "archived"
                    self.store.save_memory(mem)
                archived += 1
            else:
                if not dry_run:
                    try:
                        imp = float(mem.importance or 0.5) * 0.85
                        mem.importance = max(floor / 100.0, min(1.0, imp))
                        self.store.save_memory(mem)
                    except Exception:
                        pass
                faded += 1
        self._set_meta(f"memory.decay.{role_id}", t)
        return {"ok": True, "scanned": scanned, "archived": archived, "faded": faded}

    # ------------------------------------------------------------------ 保留期清理
    def retention(self, *, now: int | None = None, dry_run: bool = False) -> dict[str, Any]:
        t = int(now if now is not None else self.now())
        raw_days = self._int("retention_raw_event_days", DEFAULT_RETENTION_RAW_EVENT_DAYS)
        timeline_days = self._int("retention_summarized_timeline_days", DEFAULT_RETENTION_TIMELINE_DAYS)
        inj_days = self._int("retention_injection_log_days", DEFAULT_RETENTION_INJECTION_LOG_DAYS)
        src_days = self._int("source_retention_days", 7)
        out: dict[str, Any] = {"ok": True, "events": 0, "summaries": 0, "injection_logs": 0, "source_texts": 0}
        if dry_run:
            return out
        # 原始事件：保留期内（未总结的）都留，超期删除
        try:
            if raw_days > 0:
                cutoff = t - raw_days * 86400
                cur = self.db._exec("DELETE FROM events WHERE ts < ? AND summary_id IS NOT NULL", (cutoff,))
                out["events"] = int(getattr(cur, "rowcount", 0) or 0)
        except Exception:
            pass
        try:
            if timeline_days > 0:
                cutoff = t - timeline_days * 86400
                cur = self.db._exec("DELETE FROM summaries WHERE created_at < ?", (cutoff,))
                out["summaries"] = int(getattr(cur, "rowcount", 0) or 0)
        except Exception:
            pass
        try:
            if inj_days > 0:
                cutoff = t - inj_days * 86400
                cur = self.db._exec("DELETE FROM injection_log WHERE ts < ?", (cutoff,))
                out["injection_logs"] = int(getattr(cur, "rowcount", 0) or 0)
        except Exception:
            pass
        try:
            out["source_texts"] = int(self.store.prune_source_texts(src_days) or 0)
        except Exception:
            pass
        try:
            self.store.expire_open_loops("", now=t) if False else None
        except Exception:
            pass
        self._set_meta("memory.retention", t)
        return out

    # ------------------------------------------------------------------ 备份
    def backup(self, *, now: int | None = None, force: bool = False) -> dict[str, Any]:
        if not self._flag("backup_enabled", True) and not force:
            return {"ok": True, "reason": "DISABLED"}
        t = int(now if now is not None else self.now())
        day_key = self.clock.day_key(t) if hasattr(self.clock, "day_key") else time.strftime("%Y-%m-%d", time.localtime(t))
        last_day = str(self._meta("memory.backup_day", "") or "")
        if not force and last_day == day_key:
            return {"ok": True, "reason": "ALREADY_DONE", "day": day_key}
        base = self.data_dir if self.data_dir is not None else Path(getattr(self.db, "path", ".")).parent
        dest_dir = base / "backups"
        dest = dest_dir / f"companion_{day_key}.db"
        try:
            path = self.db.backup(dest)
        except Exception as exc:
            return {"ok": False, "reason": "DB_ERROR", "detail": str(exc)}
        self._set_meta("memory.backup_day", day_key)
        removed = self._prune_backups(dest_dir)
        return {"ok": True, "path": str(path), "removed": removed, "day": day_key}

    def _prune_backups(self, dest_dir: Path) -> int:
        keep_days = self._int("backup_retention_days", DEFAULT_BACKUP_RETENTION_DAYS)
        max_mb = self._int("backup_max_total_mb", DEFAULT_BACKUP_MAX_TOTAL_MB)
        removed = 0
        try:
            files = sorted(dest_dir.glob("companion_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        except Exception:
            return 0
        now = time.time()
        kept: list[Path] = []
        for p in files:
            try:
                age_days = (now - p.stat().st_mtime) / 86400.0
            except Exception:
                age_days = 0.0
            if keep_days > 0 and age_days > keep_days:
                try:
                    p.unlink()
                    removed += 1
                    continue
                except Exception:
                    pass
            kept.append(p)
        # 总大小限制
        if max_mb > 0:
            total = 0
            for p in kept:
                try:
                    total += p.stat().st_size
                except Exception:
                    continue
            limit = max_mb * 1024 * 1024
            for p in reversed(kept):
                if total <= limit:
                    break
                try:
                    size = p.stat().st_size
                    p.unlink()
                    total -= size
                    removed += 1
                except Exception:
                    pass
        return removed

    # ------------------------------------------------------------------ 周期性任务
    def checkpoint(self) -> bool:
        try:
            return bool(self.db.checkpoint())
        except Exception:
            return False

    def run_periodic(self, role_id: str = "", *, now: int | None = None, force: bool = False) -> dict[str, Any]:
        t = int(now if now is not None else self.now())
        out: dict[str, Any] = {"ok": True, "tasks": []}
        # 衰减
        interval = max(1, self._int("decay_interval_hours", DEFAULT_DECAY_INTERVAL_HOURS)) * 3600
        if role_id and (force or self._due(f"memory.decay_due.{role_id}", interval, t)):
            out["decay"] = self.decay(role_id, now=t)
            self._set_meta(f"memory.decay_due.{role_id}", t)
            out["tasks"].append("decay")
        # 保留期清理
        if force or self._due("memory.retention_due", 86400, t):
            out["retention"] = self.retention(now=t)
            self._set_meta("memory.retention_due", t)
            out["tasks"].append("retention")
        # 备份
        if force or self._due("memory.backup_due", 86400, t):
            out["backup"] = self.backup(now=t, force=force)
            self._set_meta("memory.backup_due", t)
            out["tasks"].append("backup")
        # WAL checkpoint
        wal_interval = self._int("wal_checkpoint_interval_seconds", DEFAULT_WAL_CHECKPOINT_SECONDS)
        if force or self._due("memory.wal_due", max(60, wal_interval), t):
            out["checkpoint"] = self.checkpoint()
            self._set_meta("memory.wal_due", t)
            out["tasks"].append("checkpoint")
        return out

    # ------------------------------------------------------------------ 诊断
    def diagnostics(self, role_id: str = "") -> dict[str, Any]:
        mem_stats = self.store.stats()
        out: dict[str, Any] = {"store": mem_stats, "decay": {}, "config": {}}
        if role_id:
            rows = self.db._query(
                "SELECT COUNT(*) AS c, MIN(occurred_at) AS oldest FROM memories WHERE role_id=? AND status='active'",
                (role_id,),
            )
            if rows:
                out["decay"] = {
                    "active": int(rows[0]["c"] or 0),
                    "oldest": int(rows[0]["oldest"] or 0),
                }
            out["config"] = {
                "decay_enabled": self._flag("decay_enabled", True),
                "decay_after_days": self._int("decay_after_days", DEFAULT_DECAY_AFTER_DAYS),
                "decay_idle_days": self._int("decay_idle_days", DEFAULT_DECAY_IDLE_DAYS),
                "cross_group": self._flag("memory_cross_group_enabled", True),
                "cross_private_group": self._flag("memory_cross_private_group_enabled", True),
            }
        return out
