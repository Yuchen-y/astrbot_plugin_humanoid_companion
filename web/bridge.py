"""插件间桥接（M4，DESIGN §9.4）。

其他插件/工具可通过两种方式拿到本插件实例：
1. `context.get_registered_star("astrbot_plugin_humanoid_companion").star_cls`
2. 本模块的 `get_bridge(context)` / `get_plugin(context)` 辅助函数

拿到实例后调用 `plugin.bridge.<方法>`，或直接调用 `plugin.bridge.dispatch(name, **kwargs)`。
所有方法返回纯 JSON 可序列化 dict，不抛异常（失败返回 `{"ok": False, "error": ...}`）。

桥接方法：
- `get_state(umo)`            关系/状态/情绪/日程摘要
- `get_relation(umo)`         关系数值
- `get_schedule(umo)`         今日日程
- `get_memories(umo, query, top_k)`  可见记忆检索
- `add_memory(umo, content, ...)`    写入一条外部记忆
- `proactive_pause(umo, reason)`     暂停主动消息
- `proactive_resume(umo)`            恢复主动消息
- `on_event(payload)`         外部事件接入（写事件 + 可选触发记忆）
- `dispatch(name, **kwargs)`  按方法名分发
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

PLUGIN_NAME = "astrbot_plugin_humanoid_companion"


def run_sync(coro: Any) -> Any:
    """同步上下文里跑一个协程（已有事件循环时用临时线程）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")

BRIDGE_METHODS = (
    "get_state",
    "get_relation",
    "get_schedule",
    "get_memories",
    "add_memory",
    "proactive_pause",
    "proactive_resume",
    "on_event",
    "dispatch",
    "list_methods",
)


def _ok(**data: Any) -> dict[str, Any]:
    out = {"ok": True}
    out.update(data)
    return out


def _err(message: str, **data: Any) -> dict[str, Any]:
    out = {"ok": False, "error": str(message)}
    out.update(data)
    return out


def _split_umo(umo: str) -> tuple[str, str, str]:
    """把 unified_msg_origin 拆成 (platform, msg_type, session_id)。"""
    parts = str(umo or "").split(":")
    if len(parts) >= 3:
        return parts[0], parts[1], ":".join(parts[2:])
    if len(parts) == 2:
        return parts[0], "FriendMessage", parts[1]
    return "", "", str(umo or "")


def get_plugin(context: Any) -> Any:
    """从 AstrBot context 解析本插件实例（拿不到返回 None）。"""
    if context is None:
        return None
    getter = getattr(context, "get_registered_star", None)
    if not callable(getter):
        return None
    try:
        meta = getter(PLUGIN_NAME)
    except Exception:
        return None
    if meta is None:
        return None
    return getattr(meta, "star_cls", None)


def get_bridge(context: Any) -> Any:
    """解析本插件的桥接对象（拿不到返回 None）。"""
    plugin = get_plugin(context)
    if plugin is None:
        return None
    return getattr(plugin, "bridge", None)


class CompanionBridge:
    """插件对外桥接对象。"""

    def __init__(self, plugin: Any):
        self.plugin = plugin

    # ── 内部辅助 ──────────────────────────────────────────────
    @property
    def config(self) -> Any:
        return getattr(self.plugin, "config", None)

    @property
    def db(self) -> Any:
        return getattr(self.plugin, "db", None)

    @property
    def clock(self) -> Any:
        return getattr(self.plugin, "clock", None)

    def _now(self) -> int:
        clock = self.clock
        if clock is not None:
            try:
                return int(clock.ts())
            except Exception:
                pass
        return int(time.time())

    def _enabled(self) -> bool:
        cfg = self.config
        if cfg is None:
            return True
        try:
            return bool(cfg.get_bool("bridge_enabled", True))
        except Exception:
            return True

    def _role_id(self, role_id: str = "") -> str:
        if role_id:
            return role_id
        try:
            return str(self.plugin.role_id() or "default")
        except Exception:
            return "default"

    def _user_id_for(self, umo: str) -> str:
        platform, msg_type, session_id = _split_umo(umo)
        if "Group" in msg_type:
            return ""
        return session_id

    def _is_group(self, umo: str) -> bool:
        _, msg_type, _ = _split_umo(umo)
        return "Group" in msg_type

    def _guard(self, fn, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if not self._enabled():
            return _err("桥接已关闭（bridge_enabled=false）")
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 桥接不向外抛
            return _err(f"{type(exc).__name__}: {exc}")

    # ── 状态 / 关系 / 日程 ─────────────────────────────────────
    def get_relation(self, umo: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            db = self.db
            if db is None:
                return _err("数据库未就绪")
            role_id = self._role_id()
            user_id = self._user_id_for(umo)
            if not user_id:
                return _err("群聊会话没有单一关系对象，请传私聊 umo")
            rel = db.get_relation(role_id, user_id)
            if rel is None:
                state = getattr(self.plugin, "state", None)
                if state is not None:
                    try:
                        rel = state.get_or_create(role_id, user_id)
                    except Exception:
                        rel = None
            if rel is None:
                return _err("没有找到关系记录")
            return _ok(
                role_id=role_id,
                user_id=user_id,
                affinity=rel.affinity,
                trust=rel.trust,
                intimacy=rel.intimacy,
                libido=rel.libido,
                aggression=rel.aggression,
                mood=rel.mood,
                energy=rel.energy,
                social_energy=rel.social_energy,
                relation_stage=rel.relation_stage,
                last_talk_at=rel.last_talk_at,
                last_proactive_at=getattr(rel, "last_proactive_at", 0),
                no_reply_streak=getattr(rel, "no_reply_streak", 0),
            )

        return self._guard(_run)

    def get_state(self, umo: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            role_id = self._role_id()
            user_id = self._user_id_for(umo)
            now = self._now()
            out: dict[str, Any] = {
                "role_id": role_id,
                "user_id": user_id,
                "umo": umo,
                "is_group": self._is_group(umo),
                "now": now,
            }
            plugin = self.plugin
            state = getattr(plugin, "state", None)
            if state is not None and user_id:
                try:
                    rel = state.get_or_create(role_id, user_id)
                    out["state"] = state.summary(rel)
                except Exception as exc:
                    out["state_error"] = str(exc)
            mood = getattr(plugin, "mood", None)
            if mood is not None and user_id:
                try:
                    rel = self.db.get_relation(role_id, user_id) if self.db is not None else None
                    if rel is not None:
                        out["mood"] = mood.describe(rel)
                        out["mood_tag"] = mood.tag(rel)
                except Exception as exc:
                    out["mood_error"] = str(exc)
            schedule = getattr(plugin, "schedule", None)
            if schedule is not None:
                try:
                    cur = schedule.current(role_id, now)
                    nxt = schedule.next(role_id, now)
                    out["schedule"] = {
                        "current": cur.activity if cur is not None else "",
                        "next": nxt.activity if nxt is not None else "",
                        "sleeping": bool(schedule.is_sleeping(role_id, now)),
                    }
                except Exception as exc:
                    out["schedule_error"] = str(exc)
            proactive = getattr(plugin, "proactive", None)
            if proactive is not None:
                try:
                    out["proactive_paused"] = bool(proactive.paused(umo))
                except Exception:
                    pass
            memory = getattr(plugin, "memory", None)
            if memory is not None:
                try:
                    out["memory_enabled"] = bool(memory.enabled())
                except Exception:
                    pass
            return _ok(**out)

        return self._guard(_run)

    def get_schedule(self, umo: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            schedule = getattr(self.plugin, "schedule", None)
            if schedule is None:
                return _err("日程模块未就绪")
            role_id = self._role_id()
            now = self._now()
            slots = []
            try:
                for s in schedule.today_slots(role_id, now) or []:
                    slots.append(
                        {
                            "start": s.start_minute,
                            "end": s.end_minute,
                            "activity": s.activity,
                            "kind": s.kind,
                            "energy": s.energy,
                        }
                    )
            except Exception as exc:
                return _err(str(exc))
            cur = None
            nxt = None
            try:
                c = schedule.current(role_id, now)
                n = schedule.next(role_id, now)
                cur = c.activity if c is not None else ""
                nxt = n.activity if n is not None else ""
            except Exception:
                pass
            return _ok(role_id=role_id, now=now, current=cur, next=nxt, slots=slots)

        return self._guard(_run)

    # ── 记忆 ──────────────────────────────────────────────────
    def get_memories(self, umo: str, query: str = "", top_k: int = 5) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            memory = getattr(self.plugin, "memory", None)
            if memory is None or not memory.enabled():
                return _err("记忆系统未启用")
            role_id = self._role_id()
            user_id = self._user_id_for(umo) or ""
            res = run_sync(memory.search(role_id, str(query or ""), umo=umo, user_id=user_id))
            hits = []
            for h in (res or {}).get("hits") or []:
                hits.append(
                    {
                        "id": h.get("memory_id", 0),
                        "content": h.get("content", ""),
                        "kind": h.get("kind", ""),
                        "audience": h.get("audience", ""),
                        "sensitivity": h.get("sensitivity", ""),
                        "score": round(float(h.get("score", 0.0) or 0.0), 4),
                        "reason": h.get("reason", ""),
                    }
                )
                if len(hits) >= max(1, int(top_k or 5)):
                    break
            return _ok(role_id=role_id, query=str(query or ""), hits=hits, count=len(hits))

        return self._guard(_run)

    def add_memory(
        self,
        umo: str,
        content: str,
        *,
        about: str = "user",
        audience: str = "",
        sensitivity: str = "",
        kind: str = "fact",
        idempotency_key: str = "",
        role_id: str = "",
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            memory = getattr(self.plugin, "memory", None)
            if memory is None or not memory.enabled():
                return _err("记忆系统未启用")
            text = str(content or "").strip()
            if not text:
                return _err("content 不能为空")
            platform, _, session_id = _split_umo(umo)
            channel = "group" if self._is_group(umo) else "private"
            peer_id = session_id if channel == "private" else session_id
            subject = self._user_id_for(umo) or ""
            if about == "bot":
                subject = ""
            res = memory.writer.remember(
                self._role_id(role_id),
                text,
                umo=umo,
                channel=channel,
                peer_id=peer_id,
                platform=platform,
                subject_user_id=subject,
                about=about,
                audience=audience,
                sensitivity=sensitivity,
                kind=kind,
                source="bridge",
                idempotency_key=idempotency_key,
                ts=self._now(),
            )
            return _ok(**res)

        return self._guard(_run)

    # ── 主动消息 ──────────────────────────────────────────────
    def proactive_pause(self, umo: str = "", reason: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            proactive = getattr(self.plugin, "proactive", None)
            if proactive is None:
                return _err("主动消息模块未就绪")
            proactive.pause(umo or "", True)
            db = self.db
            if db is not None:
                try:
                    db.add_audit("bridge", "proactive_pause", f"{umo}: {reason}"[:500])
                except Exception:
                    pass
            return _ok(umo=umo, paused=True, reason=str(reason or ""))

        return self._guard(_run)

    def proactive_resume(self, umo: str = "") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            proactive = getattr(self.plugin, "proactive", None)
            if proactive is None:
                return _err("主动消息模块未就绪")
            proactive.pause(umo or "", False)
            return _ok(umo=umo, paused=False)

        return self._guard(_run)

    # ── 外部事件 ──────────────────────────────────────────────
    def on_event(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """外部事件接入：写入一条记忆事件（可选触发总结）。

        payload: `{umo, text, kind?, sender_id?, is_bot?, ts?, source?, summarize?}`
        """

        def _run() -> dict[str, Any]:
            data = payload if isinstance(payload, dict) else {}
            umo = str(data.get("umo") or "").strip()
            text = str(data.get("text") or "").strip()
            if not umo or not text:
                return _err("payload 需要 umo 与 text")
            memory = getattr(self.plugin, "memory", None)
            store = getattr(memory, "store", None) if memory is not None else None
            if store is None:
                return _err("记忆存储未就绪")
            role_id = self._role_id(str(data.get("role_id") or ""))
            channel = "group" if self._is_group(umo) else "private"
            _, _, session_id = _split_umo(umo)
            sender_id = str(data.get("sender_id") or self._user_id_for(umo) or "")
            is_bot = bool(data.get("is_bot"))
            ts = int(data.get("ts") or self._now())
            event_id = store.insert_event(
                role_id,
                umo,
                sender_id=sender_id,
                text=text,
                is_bot=is_bot,
                channel=channel,
                peer_id=session_id,
                msg_id=str(data.get("msg_id") or ""),
                sender_name=str(data.get("sender_name") or ""),
                ts=ts,
                kind=str(data.get("kind") or "external_event"),
                meta={"source": str(data.get("source") or "bridge")},
            )
            out: dict[str, Any] = {"event_id": event_id, "role_id": role_id, "umo": umo}
            if data.get("summarize") and memory is not None:
                try:
                    out["summarize"] = bool(memory.should_summarize(role_id, umo)[0])
                except Exception:
                    out["summarize"] = False
            return _ok(**out)

        return self._guard(_run)

    # ── 分发 ──────────────────────────────────────────────────
    def list_methods(self) -> dict[str, Any]:
        return _ok(methods=[m for m in BRIDGE_METHODS if m not in ("dispatch", "list_methods")])

    def dispatch(self, name: str, **kwargs: Any) -> dict[str, Any]:
        fn = getattr(self, str(name or ""), None)
        if fn is None or str(name) in ("dispatch", "list_methods", "plugin"):
            return _err(f"未知桥接方法：{name}")
        if not callable(fn):
            return _err(f"桥接方法不可调用：{name}")
        try:
            res = fn(**kwargs)
        except TypeError as exc:
            return _err(f"参数不匹配：{exc}")
        except Exception as exc:  # noqa: BLE001
            return _err(f"{type(exc).__name__}: {exc}")
        return res if isinstance(res, dict) else _ok(result=res)
