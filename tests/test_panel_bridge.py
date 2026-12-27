"""M4 测试：桥接 API、面板数据/注册、外部 HTTP API、导出导入、命令集成。"""

from __future__ import annotations

import asyncio
import json
import os
import time
import types
import urllib.request

import pytest

if not os.environ.get("TZ"):
    os.environ["TZ"] = "Asia/Shanghai"
    time.tzset()

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.db import Database
from astrbot_plugin_humanoid_companion.main import HumanoidCompanionPlugin
from astrbot_plugin_humanoid_companion.memory.store import Memory
from astrbot_plugin_humanoid_companion.web.bridge import CompanionBridge, get_bridge, get_plugin
from astrbot_plugin_humanoid_companion.web.external import ExternalApi
from astrbot_plugin_humanoid_companion.web.panel import PanelService
from astrbot_plugin_humanoid_companion.web.transfer import (
    EXPORT_SCHEMA,
    export_bundle,
    import_bundle,
    import_file,
    list_exports,
    write_export,
)

UID = "10001"
UMO = f"aiocqhttp:FriendMessage:{UID}"
GUMO = "aiocqhttp:GroupMessage:999999"


class FakeContext:
    """记录 register_web_api 调用。"""

    def __init__(self) -> None:
        self.registered: list[tuple] = []

    def register_web_api(self, route, handler, methods, desc):
        self.registered.append((route, handler, list(methods), desc))

    def get_registered_star(self, name):
        return getattr(self, "_meta", None)


def _make_plugin(tmp_path):
    return HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)


def _panel_html() -> str:
    from pathlib import Path

    return (Path(__file__).resolve().parents[1] / "views" / "panel" / "index.html").read_text(
        encoding="utf-8"
    )


def _add_memory(plugin, content="阿明喜欢草莓蛋糕", **kw):
    store = plugin.memory.store
    mem = Memory(
        role_id="default",
        user_id=UID,
        subject_user_id=UID,
        kind=kw.get("kind", "preference"),
        content=content,
        audience=kw.get("audience", "user"),
        sensitivity=kw.get("sensitivity", "normal"),
        cross_scene_safe=kw.get("cross_scene_safe", False),
        origin_umo=kw.get("origin_umo", UMO),
        origin_channel=kw.get("origin_channel", "private"),
        origin_peer_id=kw.get("origin_peer_id", UID),
        origin_platform="aiocqhttp",
    )
    mid = store.insert_memory(mem)
    store.add_session(mid, "default", mem.origin_umo, channel=mem.origin_channel, peer_id=mem.origin_peer_id)
    return mid


# ---------------------------------------------------------------------- 桥接
def test_bridge_relation_state_schedule(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    bridge = plugin.bridge
    assert isinstance(bridge, CompanionBridge)

    res = bridge.get_relation(UMO)
    assert res["ok"] is True
    assert res["user_id"] == UID
    assert "affinity" in res and "trust" in res

    st = bridge.get_state(UMO)
    assert st["ok"] is True
    assert st["state"]["user_id"] == UID
    assert st["is_group"] is False

    sch = bridge.get_schedule(UMO)
    assert sch["ok"] is True
    assert "slots" in sch

    # 群聊没有单一关系对象
    g = bridge.get_relation(GUMO)
    assert g["ok"] is False

    methods = bridge.list_methods()
    assert "get_state" in methods["methods"]
    assert "add_memory" in methods["methods"]


def test_bridge_memories_and_add_memory(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    bridge = plugin.bridge

    res = bridge.add_memory(UMO, "阿明最喜欢草莓蛋糕", about="user", kind="preference")
    assert res["ok"] is True
    assert res["memory_id"]

    hits = bridge.get_memories(UMO, "草莓", top_k=5)
    assert hits["ok"] is True
    assert hits["count"] >= 1
    assert any("草莓" in h["content"] for h in hits["hits"])

    # 空内容
    bad = bridge.add_memory(UMO, "   ")
    assert bad["ok"] is False

    # dispatch 分发
    d = bridge.dispatch("get_relation", umo=UMO)
    assert d["ok"] is True
    assert bridge.dispatch("nope")["ok"] is False


def test_bridge_proactive_pause_resume_and_event(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    bridge = plugin.bridge

    res = bridge.proactive_pause(UMO, "测试暂停")
    assert res["ok"] is True and res["paused"] is True
    assert plugin.proactive.paused(UMO) is True

    res = bridge.proactive_resume(UMO)
    assert res["ok"] is True and res["paused"] is False
    assert plugin.proactive.paused(UMO) is False

    ev = bridge.on_event({"umo": UMO, "text": "外部事件：今天去了公园", "source": "test"})
    assert ev["ok"] is True and ev["event_id"] > 0
    ev_bad = bridge.on_event({"umo": UMO})
    assert ev_bad["ok"] is False


def test_bridge_disabled_and_lookup(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    plugin.config.set("bridge_enabled", False, persist=False)
    res = plugin.bridge.get_state(UMO)
    assert res["ok"] is False
    assert "bridge_enabled" in res["error"]

    # 通过 context.get_registered_star 解析
    ctx = FakeContext()
    ctx._meta = types.SimpleNamespace(star_cls=plugin)
    assert get_plugin(ctx) is plugin
    assert get_bridge(ctx) is plugin.bridge
    assert get_plugin(None) is None


# ---------------------------------------------------------------------- 面板
def test_panel_overview_memories_config(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    _add_memory(plugin)
    panel = plugin.panel
    assert isinstance(panel, PanelService)

    ov = panel.overview(UMO)
    assert ov["ok"] is True
    assert ov["panel_enabled"] is True
    assert ov["switches"]["memory_enabled"] is True
    assert "db" in ov and "memory" in ov

    mems = panel.memories(query="草莓")
    assert mems["ok"] is True
    assert mems["count"] >= 1
    assert any("草莓" in i["content"] for i in mems["items"])
    assert "core_blocks" in mems and "open_loops" in mems

    # 人物栏：memory_people 为 sqlite3.Row，面板需正确取出（曾因属性访问异常恒为空）
    plugin.memory.store.upsert_person(
        "default", UID, nickname="阿明", summary="喜欢草莓蛋糕", facts=["preference:草莓蛋糕"],
        confidence=0.5, evidence_count=1,
    )
    mems2 = panel.memories()
    assert mems2["ok"] is True
    assert len(mems2["people"]) == 1
    person = mems2["people"][0]
    assert person["user_id"] == UID
    assert person["nickname"] == "阿明"
    assert person["summary"] == "喜欢草莓蛋糕"
    assert person["confidence"] == 0.5
    assert person["evidence_count"] == 1

    sr = panel.memory_search(query="草莓")
    assert sr["ok"] is True

    cfg = panel.config_view(group="F.")
    assert cfg["ok"] is True
    assert cfg["items"]
    assert all(i["group"].startswith("F.") for i in cfg["items"])

    # 配置更新（带类型转换）+ 未知键忽略
    res = panel.config_update({"inject_token_budget": "2600", "not_a_key": 1})
    assert res["ok"] is True
    assert "inject_token_budget" in res["updated"]
    assert "not_a_key" in res["ignored"]
    assert plugin.config.get_int("inject_token_budget") == 2600

    # 敏感键打码
    plugin.config.set("external_api_token", "supersecrettoken", persist=False)
    view = panel.config_view(search="external_api_token")
    tok = [i for i in view["items"] if i["key"] == "external_api_token"][0]
    assert tok["value"] != "supersecrettoken"
    assert "***" in tok["value"]


def test_panel_proactive_transfer_diagnostics(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    panel = plugin.panel

    pv = panel.proactive_view(UMO)
    assert pv["ok"] is True
    assert "ledger" in pv and "groups" in pv

    pa = panel.proactive_action("pause", umo=UMO, reason="panel")
    assert pa["ok"] is True
    assert plugin.proactive.paused(UMO) is True
    panel.proactive_action("resume", umo=UMO)
    assert plugin.proactive.paused(UMO) is False
    assert panel.proactive_action("bogus", umo=UMO)["ok"] is False

    tv = panel.transfer_view()
    assert tv["ok"] is True
    assert tv["data_dir"]

    dg = panel.diagnostics()
    assert dg["ok"] is True
    names = {c["name"] for c in dg["checks"]}
    assert {"config", "database", "integrity", "data_dir", "memory", "proactive"} <= names
    assert all(c["ok"] for c in dg["checks"] if c["name"] in ("database", "data_dir", "integrity"))


def test_panel_proactive_waiting_view(tmp_path, clock):
    """「等待触发」视图：在途 wake、未消费由头、冲动值、目标与最近尝试。"""
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    panel = plugin.panel
    now = int(clock.ts())

    # 空库：结构化返回、计数为 0
    w0 = panel.proactive_view(UMO)["waiting"]
    assert w0["count"] == 0 and w0["pending_count"] == 0 and w0["anchor_count"] == 0
    assert w0["pending"] == [] and w0["anchors"] == [] and w0["targets"] == []

    # 登记目标（空 umo 时按目标汇总）
    plugin.proactive.register_target(UMO, UID, "default", False, now=now)
    # 在途消息（有效）
    plugin.proactive._set_pending(
        UMO,
        {
            "ts": now - 120,
            "ledger_id": 77,
            "cue": "想起你之前提过的事，想问问后来怎样了",
            "kind": "continue",
            "intent": "继续未完话题",
            "user_id": UID,
            "role_id": "default",
            "is_group": False,
            "gates": [{"name": "gap", "ok": True}],
            "payload": {"topic": "x"},
            "manual": False,
        },
    )
    # 过期在途消息不展示
    plugin.db.set_meta(
        "proactive_pending:aiocqhttp:FriendMessage:20002",
        {"ts": now - 3600, "ledger_id": 78, "kind": "impulse", "intent": "x"},
    )
    plugin.proactive.register_target("aiocqhttp:FriendMessage:20002", "20002", "default", False, now=now)
    # 由头：一个到点、一个未到点、一个已过期、一个已消费
    plugin.db.set_meta(
        f"proactive_anchors:{UMO}",
        [
            {"id": "loop:1", "kind": "loop", "about": "时间库偏差", "loop_id": 1,
             "due_at": now - 60, "expire_at": now + 3600, "created_at": now - 7200, "consumed_at": 0},
            {"id": "time:2", "kind": "time", "about": "周末爬山", "due_at": now + 3600,
             "expire_at": now + 7200, "created_at": now - 60, "consumed_at": 0},
            {"id": "time:3", "kind": "time", "about": "旧事", "due_at": now - 7200,
             "expire_at": now - 3600, "created_at": now - 9000, "consumed_at": 0},
            {"id": "loop:4", "kind": "loop", "about": "已消费", "due_at": now - 60,
             "expire_at": now + 3600, "created_at": now - 3600, "consumed_at": now - 30},
        ],
    )
    # 冲动值
    plugin.db.set_meta(
        f"proactive_urge:{UMO}",
        {"value": 3.2, "updated_at": now, "last_fire_at": 0, "fires_today": 1, "day": "2026-12-27"},
    )
    plugin.db.set_meta(
        f"last_proactive:{UMO}",
        {"ts": now - 60, "code": "GAP_TOO_SHORT", "detail": "距上次互动 2 分钟 < 有效间隔 30 分钟", "via": "skipped"},
    )

    w = panel.proactive_view(UMO)["waiting"]
    assert w["pending_count"] == 1 and w["anchor_count"] == 2 and w["count"] == 3
    pend = w["pending"][0]
    assert pend["ledger_id"] == 77 and pend["kind"] == "continue" and pend["age_seconds"] == 120
    assert pend["expires_in_seconds"] == 480 and "想起你" in pend["cue"]
    assert pend["manual"] is False and len(pend["gates"]) == 1
    # 到点的排在前面，过期/已消费的不出现
    ids = [a["id"] for a in w["anchors"]]
    assert ids == ["loop:1", "time:2"]
    assert w["anchors"][0]["status"] == "due" and w["anchors"][1]["status"] == "waiting"
    assert w["anchors"][0]["about"] == "时间库偏差"
    assert w["anchors"][1]["due_in_seconds"] == 3600
    # 冲动值与目标
    urg = [u for u in w["urges"] if u["umo"] == UMO][0]
    assert urg["value"] == 3.2 and urg["threshold"] == 2.1 and urg["ready"] is True
    tmap = {t["umo"]: t for t in w["targets"]}
    assert tmap[UMO]["pending"] is True and tmap[UMO]["pending_ledger_id"] == 77
    assert tmap[UMO]["last_proactive"]["code"] == "GAP_TOO_SHORT"
    # umo 为空：按全部登记目标汇总（含过期 pending 的目标，但不计入 pending）
    wall = panel.proactive_view("")["waiting"]
    assert wall["pending_count"] == 1
    assert {t["umo"] for t in wall["targets"]} == {UMO, "aiocqhttp:FriendMessage:20002"}


def test_panel_register_routes(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    ctx = FakeContext()
    routes = plugin.panel.register(ctx)
    assert len(routes) == 25
    assert all(r.startswith("/astrbot_plugin_humanoid_companion/panel/") for r in routes)
    assert "/astrbot_plugin_humanoid_companion/panel/memory/restore" in routes
    assert "/astrbot_plugin_humanoid_companion/panel/memory/audit" in routes
    assert "/astrbot_plugin_humanoid_companion/panel/events" in routes
    assert "/astrbot_plugin_humanoid_companion/panel/schedule" in routes
    assert "/astrbot_plugin_humanoid_companion/panel/backup/download" in routes
    assert "/astrbot_plugin_humanoid_companion/panel/roles/change-id" in routes
    assert "/astrbot_plugin_humanoid_companion/panel/relation/update" in routes
    for extra in (
        "roles", "roles/create", "roles/rename", "roles/default",
        "roles/bind", "roles/unbind", "roles/delete",
    ):
        assert f"/astrbot_plugin_humanoid_companion/panel/{extra}" in routes
    assert ("/astrbot_plugin_humanoid_companion/panel/overview", ["GET"]) in [
        (r[0], r[2]) for r in ctx.registered
    ]
    assert ("/astrbot_plugin_humanoid_companion/panel/config/update", ["POST"]) in [
        (r[0], r[2]) for r in ctx.registered
    ]
    assert ("/astrbot_plugin_humanoid_companion/panel/backup", ["POST"]) in [
        (r[0], r[2]) for r in ctx.registered
    ]
    assert ("/astrbot_plugin_humanoid_companion/panel/import", ["POST"]) in [
        (r[0], r[2]) for r in ctx.registered
    ]


def test_panel_schedule_view(tmp_path, clock):
    """日程页数据：无日程时空列表；生成后返回各段活动与当前/下一个；未就绪 fail-open。"""
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    empty = plugin.panel.schedule_view(role_id="default")
    assert empty["ok"] is True
    assert empty["role_id"] == "default"
    assert empty["items"] == [] and empty["has_day"] is False
    asyncio.run(plugin.schedule.ensure_today("default", now=clock.ts()))
    view = plugin.panel.schedule_view(role_id="default")
    assert view["ok"] is True and view["has_day"] is True
    assert view["date"] and view["items"]
    for item in view["items"]:
        assert set(("id", "start", "end", "activity", "place", "phase")) <= set(item)
        assert item["phase"] in ("current", "next", "past", "future")
    assert "current" in [i["phase"] for i in view["items"]]
    assert view.get("current") and view.get("next") is not None
    plugin.schedule = None
    off = plugin.panel.schedule_view()
    assert off["ok"] is False and "就绪" in off["error"]


def test_panel_view_html_has_schedule_tab():
    html = _panel_html()
    assert 'data-tab="schedule"' in html and 'id="tab-schedule"' in html
    assert 'id="sch-role"' in html and 'id="sch-load"' in html and 'id="sch-body"' in html
    assert 'data-go="schedule"' in html
    assert "function loadSchedule" in html and "function ensureSchRoles" in html
    assert "/panel/schedule" in html
    assert "loadSchedule()" in html


def test_panel_backup_and_import_buttons(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    panel = plugin.panel
    _add_memory(plugin, "阿明喜欢草莓蛋糕")

    # 立即备份：生成 backups/companion_*.db 且文件存在
    b = panel.backup_now()
    assert b["ok"] is True
    assert b["name"].endswith(".db")
    assert os.path.isfile(b["path"])
    assert b["size"] > 0

    # 导入：预演不写入；正式导入返回统计
    bundle = export_bundle(plugin, redact=False)
    dry = panel.import_data(bundle, dry_run=True)
    assert dry["ok"] is True and dry["dry_run"] is True
    res = panel.import_data(bundle)
    assert res["ok"] is True
    assert res["config"] >= 0 and res["memories"] >= 0
    assert "backup" in res

    # 按导出文件名导入（服务端 exports/ 目录）
    p = write_export(plugin, redact=False)
    named = panel.import_named(p.name)
    assert named["ok"] is True
    assert panel.import_named("nope.json")["ok"] is False
    assert panel.import_data("not-a-dict")["ok"] is False  # type: ignore[arg-type]


def test_panel_view_html_has_backup_and_import_buttons():
    html = _panel_html()
    assert 'id="tr-backup"' in html and "立即备份" in html
    assert 'id="tr-import"' in html and "立即导入" in html
    assert "downloadBackup" in html and "tr-dl" in html and "/panel/backup/download" in html
    assert 'id="tr-file"' in html and 'type="file"' in html
    assert "/panel/backup" in html and "/panel/import" in html
    assert "dry_run" in html


# ---------------------------------------------------------------------- 外部 API
def test_external_api_dispatch_and_auth(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    ext = plugin.external
    assert isinstance(ext, ExternalApi)

    # 默认关闭
    code, payload = ext.dispatch("GET", "/health")
    assert code == 403 and payload["ok"] is False

    plugin.config.set("external_api_enabled", True, persist=False)
    plugin.config.set("external_api_token", "tok123", persist=False)
    code, payload = ext.dispatch("GET", "/health")
    assert code == 401

    code, payload = ext.dispatch("GET", "/health", token_header="Bearer tok123")
    assert code == 200 and payload["ok"] is True

    code, payload = ext.dispatch("GET", "/state", {"umo": [UMO]}, token_header="tok123")
    assert code == 200 and payload["ok"] is True

    code, payload = ext.dispatch(
        "POST", "/remember", body={"umo": UMO, "content": "阿明喜欢年糕"}, token_header="tok123"
    )
    assert code == 200 and payload["ok"] is True

    code, payload = ext.dispatch("GET", "/memories", {"umo": [UMO], "query": ["年糕"]}, token_header="tok123")
    assert code == 200 and payload["ok"] is True

    code, payload = ext.dispatch("GET", "/nope", token_header="tok123")
    assert code == 404

    st = ext.status()
    assert st["enabled"] is True
    assert st["listening"] is False


def test_external_api_http_server(tmp_path, clock):
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    plugin.config.set("external_api_enabled", True, persist=False)
    plugin.config.set("external_api_port", port, persist=False)
    ext = plugin.external
    if not ext.start():
        pytest.skip("无法在本地端口启动 HTTP 服务")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["plugin"] == "astrbot_plugin_humanoid_companion"
    finally:
        ext.stop()


# ---------------------------------------------------------------------- 导出导入
def test_export_import_roundtrip(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    _add_memory(plugin, "阿明喜欢草莓蛋糕")
    store = plugin.memory.store
    store.upsert_core_block("default", label="user", content="阿明是程序员", salience=0.8, pinned=True)
    store.add_open_loop("default", topic="周末去爬山", kind="topic", audience="user")

    # 脱敏导出：记忆正文为空
    red = export_bundle(plugin, redact=True)
    assert red["schema"] == EXPORT_SCHEMA
    assert red["memories"]
    assert all(m["content"] == "" and m["redacted"] for m in red["memories"])
    assert all(b["content"] == "" for b in red["core_blocks"])

    # 完整导出
    full = export_bundle(plugin, redact=False)
    assert any("草莓蛋糕" in m["content"] for m in full["memories"])
    assert any("程序员" in b["content"] for b in full["core_blocks"])
    assert any("爬山" in o["topic"] for o in full["open_loops"])

    path = write_export(plugin, redact=False)
    assert path.exists()
    assert list_exports(plugin)[0]["name"] == path.name

    # 导入到全新插件
    other = _make_plugin(tmp_path / "other")
    other.clock = clock
    res = import_bundle(other, full)
    assert res["ok"] is True
    assert res["memories"] >= 1
    assert res["core_blocks"] >= 1
    assert res["open_loops"] >= 1
    assert res["backup"] and os.path.exists(res["backup"])
    assert other.memory.store.count_memories("default") >= 1
    assert any("程序员" in (b["content"] or "") for b in other.memory.store.list_core_blocks("default"))

    # 幂等：再导入一次不新增记忆
    before = other.memory.store.count_memories("default")
    res2 = import_bundle(other, full)
    assert res2["ok"] is True
    assert other.memory.store.count_memories("default") == before

    # dry-run 不写库
    dry = import_bundle(other, full, dry_run=True)
    assert dry["ok"] is True and dry["dry_run"] is True
    assert dry["backup"] == ""

    # 脱敏包导入：记忆全部跳过
    res3 = import_bundle(other, red)
    assert res3["ok"] is True
    assert res3["skipped"] >= 1

    # 文件导入
    res4 = import_file(other, path, dry_run=True)
    assert res4["ok"] is True and res4["dry_run"] is True
    bad = import_file(other, tmp_path / "missing.json")
    assert bad["ok"] is False


# ---------------------------------------------------------------------- 命令集成
def test_commands_export_import_bridge(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    _add_memory(plugin, "阿明喜欢草莓蛋糕")

    class Ev:
        def __init__(self, admin=True):
            self._admin = admin
            self.unified_msg_origin = UMO
            self.message_str = ""

        def get_sender_id(self):
            return UID

        def get_group_id(self):
            return ""

        def is_admin(self):
            return self._admin

        def plain_result(self, text):
            return text

    ev = Ev(admin=True)
    loop = asyncio.new_event_loop()
    try:
        out = loop.run_until_complete(plugin.commands.handle(ev, "export"))
        assert "已导出配置与统计：" in out
        assert "含正文" in out

        out = loop.run_until_complete(plugin.commands.handle(ev, "export --redact"))
        assert "脱敏" in out

        out = loop.run_until_complete(plugin.commands.handle(ev, "bridge methods"))
        assert "get_state" in out

        out = loop.run_until_complete(plugin.commands.handle(ev, "bridge state"))
        assert "【桥接 state】" in out

        out = loop.run_until_complete(plugin.commands.handle(ev, "bridge relation"))
        assert "【桥接 relation】" in out

        out = loop.run_until_complete(plugin.commands.handle(ev, "memory export"))
        assert "已导出记忆包" in out

        out = loop.run_until_complete(plugin.commands.handle(ev, "import --dry-run"))
        assert "用法" in out

        # 用刚导出的文件导入（预演）
        files = sorted((plugin.data_dir / "exports").glob("export_*.json"))
        assert files
        out = loop.run_until_complete(plugin.commands.handle(ev, f"import {files[-1]} --dry-run"))
        assert "导入（预演）完成" in out

        # 非管理员被拒（群聊 + 非管理员）
        ev2 = Ev(admin=False)
        ev2.unified_msg_origin = GUMO
        ev2.get_group_id = lambda: "999999"
        assert "没有权限" in loop.run_until_complete(plugin.commands.handle(ev2, "export"))
        assert "没有权限" in loop.run_until_complete(plugin.commands.handle(ev2, "import x.json"))
    finally:
        loop.close()


def test_initialize_registers_panel_api(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    ctx = FakeContext()
    plugin.context = ctx
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(plugin.initialize())
        stopped = False
    finally:
        loop.close()
    try:
        routes = [r[0] for r in ctx.registered]
        assert "/astrbot_plugin_humanoid_companion/panel/overview" in routes
        assert plugin.panel is not None
    finally:
        loop2 = asyncio.new_event_loop()
        try:
            loop2.run_until_complete(plugin.proactive.stop())
        finally:
            loop2.close()
        plugin.external.stop()


def test_panel_roles_create_bind_and_delete(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    panel = plugin.panel
    res = panel.roles()
    assert res["ok"] is True
    assert [r["id"] for r in res["roles"]] == ["default"]
    assert res["bindings"] == {}
    assert res["roles"][0]["builtin"] is True

    # 创建角色：校验 + 成功 + 重复
    assert panel.role_create("bad=id")["ok"] is False
    assert panel.role_create("default")["ok"] is False
    created = panel.role_create("小猫", "小猫角色")
    assert created["ok"] is True and created["role_id"] == "小猫"
    assert panel.role_create("小猫")["ok"] is False
    res = panel.roles()
    assert [r["id"] for r in res["roles"]] == ["default", "小猫"]
    cat = [r for r in res["roles"] if r["id"] == "小猫"][0]
    assert cat["name"] == "小猫角色" and cat["users"] == []

    # 绑定：不存在的角色拒绝；成功写入 role_bindings 并可被 role_for 解析
    assert panel.role_bind(UID, "不存在的角色")["ok"] is False
    bound = panel.role_bind(UID, "小猫")
    assert bound["ok"] is True and bound["bindings"] == {UID: "小猫"}
    assert plugin.config.role_for(UID) == "小猫"
    assert plugin.config.role_for("99999") == "default"
    res = panel.roles()
    cat = [r for r in res["roles"] if r["id"] == "小猫"][0]
    assert cat["users"] == [UID]
    # 绑定到 default 相当于改回公共角色
    assert panel.role_bind(UID, "default")["ok"] is True
    assert plugin.config.role_for(UID) == "default"
    # 未绑定用户兜底 *
    assert panel.role_bind("*", "小猫")["ok"] is True
    assert plugin.config.role_for("99999") == "小猫"

    # 删除时自动解除绑定（含默认 *），未绑定用户回退到内置 default
    assert panel.role_unbind("nobody")["ok"] is True and panel.role_unbind("nobody")["removed"] is False
    assert panel.role_delete("default")["ok"] is False
    deleted = panel.role_delete("小猫")
    assert deleted["ok"] is True
    assert deleted["removed_bindings"] == ["*"]
    assert plugin.config.role_for("99999") == "default"
    assert [r["id"] for r in panel.roles()["roles"]] == ["default"]
    # 重新创建空角色后仍可解绑并删除
    assert panel.role_create("小猫")["ok"] is True
    assert panel.role_unbind(UID)["ok"] is True
    assert panel.role_delete("小猫")["ok"] is True
    assert [r["id"] for r in panel.roles()["roles"]] == ["default"]


def test_panel_role_delete_protects_data(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    panel = plugin.panel
    assert panel.role_create("小猫")["ok"] is True
    plugin.db.save_relation(
        __import__("astrbot_plugin_humanoid_companion.core.models", fromlist=["Relation"]).Relation(
            role_id="小猫", user_id=UID
        )
    )
    res = panel.role_delete("小猫")
    assert res["ok"] is False and "仍有数据" in res["error"] and res.get("has_data") is True
    # force=True 时连同数据一起清理
    forced = panel.role_delete("小猫", force=True)
    assert forced["ok"] is True
    assert plugin.db.get_role("小猫") is None
    assert plugin.db.list_relations("小猫") == []
    assert [r["id"] for r in panel.roles()["roles"]] == ["default"]


def test_panel_view_html_has_proactive_waiting_view():
    html = _panel_html()
    assert "等待触发" in html and 'id="pro-waiting-body"' in html and 'id="pro-waiting-count"' in html
    assert "function renderWaiting" in html and "renderWaiting(d.waiting" in html
    assert "待发送" in html and "在途消息" in html and "待触发由头" in html


def test_panel_view_html_has_roles_tab_and_overview_stats_fallback():
    html = _panel_html()
    assert 'data-tab="roles"' in html and 'id="tab-roles"' in html
    assert 'id="role-create"' in html and 'id="bind-save"' in html and 'id="bind-remove"' in html
    for path in ("/panel/roles", "/panel/roles/create", "/panel/roles/bind", "/panel/roles/unbind", "/panel/roles/delete"):
        assert path in html
    # 概览的 store 统计：后端 memory.stats() 平铺返回，HTML 必须兼容无 store 子对象
    assert "const store = mem.store || mem;" in html
    assert "mem.store || {}" not in html
    # 日程页签
    assert 'data-tab="schedule"' in html and 'id="tab-schedule"' in html


def test_panel_view_html_waits_for_bridge_and_normalizes_endpoints():
    """面板视图 HTML：必须等宿主注入的 bridge SDK 就绪（type=module + 轮询），
    并且调用 bridge 时统一去掉 endpoint 前导斜杠。"""
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "views" / "panel" / "index.html").read_text(
        encoding="utf-8"
    )
    assert '<script type="module">' in html
    assert "AstrBotPluginView" in html
    assert "waitForBridge" in html
    assert "bridge.ready()" in html
    # 所有 bridge 调用都经过 ep() 归一化（去掉前导斜杠）
    assert 'bridge.apiGet(ep(path)' in html
    assert 'bridge.apiPost(ep(path)' in html
    assert 'replace(/^\\/+/, "")' in html
    # 宿主在 </body> 前追加 bridge SDK script，故本脚本不能同步假设 bridge 已存在
    assert "if (!bridge)" in html


def test_panel_view_html_has_single_body_and_script_close_tags():
    """宿主用 str.replace("</body>", bridge_tag + "</body>", 1) 注入 bridge SDK。

    页面正文（含 JS 注释/字符串）里一旦出现 body 结束标签或 script 结束标签，
    bridge 标签就会被插进 <script> 内部，其 `</script>` 会提前关闭脚本，
    导致整页 JS 被当成文本渲染。这里锁死：全文件只能各有一个闭合标签，
    且都在脚本之后。
    """
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "views" / "panel" / "index.html").read_text(
        encoding="utf-8"
    )
    assert html.count("</body>") == 1
    assert html.count("</script>") == 1
    assert html.count("<script") == 1
    script_start = html.index('<script type="module">')
    script_end = html.index("</script>")
    body_end = html.index("</body>")
    assert script_start < script_end < body_end
    # 脚本正文内不得出现宿主会匹配的结束标签片段
    script_body = html[script_start:script_end]
    assert "</body" not in script_body
    assert "</script" not in script_body
    assert "<!--" not in script_body


# ---------------------------------------------------------------------- 配置页中文说明 / 模型下拉
class _FakeProvider:
    def __init__(self, pid, model, typ="openai_chat_completion"):
        self.provider_config = {"id": pid, "model": model, "type": typ}
        self._model = model
        self._pid = pid

    def get_model(self):
        return self._model

    def meta(self):
        return types.SimpleNamespace(id=self._pid, model=self._model, type="openai_chat_completion", provider_type="chat")


class _ProviderContext(FakeContext):
    def __init__(self):
        super().__init__()
        self._chat = [_FakeProvider("deepseek/flash", "deepseek-flash"), _FakeProvider("qw/qwen", "qwen3.8")]
        self._embed = [_FakeProvider("emb/bge", "bge-m3", "embedding")]
        self._rerank = [_FakeProvider("rr/bge", "bge-reranker", "rerank")]

    def get_all_providers(self):
        return list(self._chat)

    def get_all_embedding_providers(self):
        return list(self._embed)

    def get_all_rerank_providers(self):
        return list(self._rerank)

    def get_using_provider(self, umo=None):
        return self._chat[0]


def test_panel_config_shows_chinese_description_and_provider_dropdown(tmp_path, clock):
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    plugin.context = _ProviderContext()
    panel = plugin.panel

    cfg = panel.config_view(search="memory_enabled")
    assert cfg["ok"] is True
    item = [i for i in cfg["items"] if i["key"] == "memory_enabled"][0]
    assert item["description"] == "记忆模块总开关"
    assert "hint" in item

    # 用中文说明也能搜到键
    by_cn = panel.config_view(search="记忆模块总开关")
    assert any(i["key"] == "memory_enabled" for i in by_cn["items"])

    # 模型相关键带 provider_kind，并返回 AstrBot 已接入模型列表
    provs = cfg["providers"]
    assert provs["available"] is True
    assert [p["id"] for p in provs["chat"]] == ["deepseek/flash", "qw/qwen"]
    assert provs["chat"][0]["label"].startswith("deepseek/flash")
    assert [p["id"] for p in provs["embedding"]] == ["emb/bge"]
    assert [p["id"] for p in provs["rerank"]] == ["rr/bge"]
    assert provs["current_chat"] == "deepseek/flash"

    pk = panel.config_view(search="proactive_llm_provider_id")
    pit = [i for i in pk["items"] if i["key"] == "proactive_llm_provider_id"][0]
    assert pit["provider_kind"] == "chat"
    emb = [i for i in panel.config_view(search="memory_embedding_provider_id")["items"]
           if i["key"] == "memory_embedding_provider_id"][0]
    assert emb["provider_kind"] == "embedding"
    rr = [i for i in panel.config_view(search="memory_rerank_provider_id")["items"]
          if i["key"] == "memory_rerank_provider_id"][0]
    assert rr["provider_kind"] == "rerank"

    # 没有 AstrBot context 时降级为空列表，不影响配置读取
    plugin.context = None
    cfg2 = panel.config_view(search="memory_enabled")
    assert cfg2["providers"]["available"] is False
    assert cfg2["providers"]["chat"] == []


def test_panel_view_html_renders_description_and_provider_select():
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "views" / "panel" / "index.html").read_text(
        encoding="utf-8"
    )
    # 键名后跟中文说明
    assert 'class="cfg-key"' in html and 'class="cfg-desc"' in html and "it.description" in html
    # 模型/供应商键渲染为下拉框，默认项是「未选择」
    assert "provider_kind" in html
    assert "state.providers" in html
    assert ">未选择</option>" in html
    assert "未选择 = 跟随 AstrBot 当前对话模型" in html
    # 未接入的模型类型也保留下拉框（只有取不到宿主上下文时才回退输入框）
    assert "AstrBot 当前未接入" in html
    assert "providers.available === false" in html
    assert "（自动 / 跟随当前" not in html


def test_panel_config_embedding_rerank_descriptions_explained(tmp_path, clock):
    """Embedding / Rerank 模型键的中文说明要讲清楚「是什么」以及未选择时的行为。"""
    plugin = _make_plugin(tmp_path)
    plugin.clock = clock
    plugin.context = _ProviderContext()
    panel = plugin.panel

    items = {i["key"]: i for i in panel.config_view(group="A. 基础与模型")["items"]}
    assert "Embedding" in items["embedding_provider_id"]["description"]
    assert "向量" in items["embedding_provider_id"]["hint"]
    assert "未选择" in items["embedding_provider_id"]["hint"]
    assert "Rerank" in items["rerank_provider_id"]["description"]
    assert "重排" in items["rerank_provider_id"]["hint"] or "打分" in items["rerank_provider_id"]["hint"]

    mem_items = {i["key"]: i for i in panel.config_view(search="memory_embedding_provider_id")["items"]}
    assert "未选择" in mem_items["memory_embedding_provider_id"]["hint"]
    mem_rr = {i["key"]: i for i in panel.config_view(search="memory_rerank_provider_id")["items"]}
    assert "未选择" in mem_rr["memory_rerank_provider_id"]["hint"]

    # 搜索「向量」或「重排」也能命中
    assert any(i["key"] == "embedding_provider_id" for i in panel.config_view(search="向量")["items"])
    assert any(i["key"] == "rerank_provider_id" for i in panel.config_view(search="重排")["items"])


class _ChatProvider:
    """模拟 AstrBot chat provider：记录被调用时的 provider 与文本。"""

    def __init__(self, pid, text="ok", fail=False):
        self._pid = pid
        self._text = text
        self._fail = fail
        self.calls = 0

    def meta(self):
        return types.SimpleNamespace(id=self._pid, model="m-" + self._pid, type="openai_chat_completion")

    async def text_chat(self, **kwargs):
        self.calls += 1
        if self._fail:
            raise RuntimeError("boom-" + self._pid)
        return types.SimpleNamespace(completion_text=self._text + "|" + self._pid)


class _ChatContext:
    def __init__(self, providers, current):
        self._by_id = {p._pid: p for p in providers}
        self._current = current

    def get_provider_by_id(self, pid):
        return self._by_id.get(pid)

    def get_using_provider(self, umo=None):
        return self._current


def _provider_with(config_values):
    from astrbot_plugin_humanoid_companion.core.provider import Provider

    cfg = Config(dict(config_values))
    return cfg, Provider(cfg)


def test_provider_base_and_fallback_model_ids_wired():
    """未选择覆盖项时走 llm_provider_id；它也没选/失败时用 llm_fallback_provider_id 回退。"""
    import asyncio

    cfg, provider = _provider_with({"llm_provider_id": "base/x", "llm_fallback_provider_id": "fb/y"})
    base = _ChatProvider("base/x")
    fb = _ChatProvider("fb/y")
    cur = _ChatProvider("cur/z")
    provider.context = _ChatContext([base, fb, cur], cur)

    loop = asyncio.new_event_loop()
    try:
        # 1) 子系统覆盖为空 → 用 llm_provider_id（后台任务模型）
        res = loop.run_until_complete(provider.chat("hi"))
        assert res.ok is True
        assert res.text.endswith("|base/x")
        assert base.calls == 1 and cur.calls == 0
        # 2) 子系统覆盖优先
        res2 = loop.run_until_complete(provider.chat("hi", provider_name="cur/z"))
        assert res2.ok is True and res2.text.endswith("|cur/z")
        # 3) 主模型失败 → 用 llm_fallback_provider_id
        base._fail = True
        res3 = loop.run_until_complete(provider.chat("hi"))
        assert res3.ok is True and res3.text.endswith("|fb/y")
        # 4) 都不选 → 跟随 AstrBot 当前对话模型
        cfg.set("llm_provider_id", "", persist=False)
        cfg.set("llm_fallback_provider_id", "", persist=False)
        res4 = loop.run_until_complete(provider.chat("hi"))
        assert res4.ok is True and res4.text.endswith("|cur/z")
    finally:
        loop.close()


class _EmbProv:
    def __init__(self, pid):
        self._pid = pid

    def meta(self):
        return types.SimpleNamespace(id=self._pid)


def test_retrieval_embedding_and_rerank_base_keys(tmp_path, clock):
    """memory_* 覆盖项为空时回落到 embedding_provider_id / rerank_provider_id，再回落到第一个模型。"""
    from astrbot_plugin_humanoid_companion.memory.retrieval import Retriever
    from astrbot_plugin_humanoid_companion.memory.store import MemoryStore

    db = Database(tmp_path / "companion.db")
    db.init_schema()
    cfg = Config({"data_dir": str(tmp_path)})
    store = MemoryStore(db, cfg, clock)
    emb = [_EmbProv("emb/a"), _EmbProv("emb/b")]
    rr = [_EmbProv("rr/a"), _EmbProv("rr/b")]

    class _Ctx:
        def get_all_embedding_providers(self):
            return list(emb)

        def get_all_rerank_providers(self):
            return list(rr)

    r = Retriever(cfg, db, clock, store, context=_Ctx())
    # 默认：第一个已接入模型
    assert r._embedding_provider().meta().id == "emb/a"
    assert r._rerank_provider().meta().id == "rr/a"
    # 基础键生效
    cfg.set("embedding_provider_id", "emb/b", persist=False)
    cfg.set("rerank_provider_id", "rr/b", persist=False)
    assert r._embedding_provider().meta().id == "emb/b"
    assert r._rerank_provider().meta().id == "rr/b"
    # 覆盖项优先于基础键
    cfg.set("memory_embedding_provider_id", "emb/a", persist=False)
    cfg.set("memory_rerank_provider_id", "rr/a", persist=False)
    assert r._embedding_provider().meta().id == "emb/a"
    assert r._rerank_provider().meta().id == "rr/a"
    db.close()
