"""1.0.0-beta.14 新增行为测试：角色人设覆盖 / 角色改名与默认 / 配置分域 /
备份下载与 .db 导入 / 事件面板 / companion 指令组。"""

from __future__ import annotations

import base64
import inspect
import os
import time

import pytest

if not os.environ.get("TZ"):
    os.environ["TZ"] = "Asia/Shanghai"
    time.tzset()

from astrbot_plugin_humanoid_companion.main import HumanoidCompanionPlugin
from astrbot_plugin_humanoid_companion.roleplay.persona import ROLE_SCOPED_KEYS

UID = "10001"


def _make_plugin(tmp_path, clock):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
    plugin.clock = clock
    return plugin


# ---------------------------------------------------------------------- 人设按角色覆盖
class TestPersonaRoleScoped:
    def test_role_override_and_fallback(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        p = plugin.persona

        # default 角色 = 全局配置
        assert p.set_field("bot_name", "全局名") is True
        assert p.name(role_id="default") == "全局名"
        assert p.role_has_override("default", "bot_name") is False
        assert plugin.panel.role_create("小猫", "小猫角色")["ok"] is True

        # 非 default 角色：覆盖只影响该角色
        assert p.set_field("bot_name", "小猫名", "小猫") is True
        assert p.get_field("bot_name", "小猫") == "小猫名"
        assert p.name(role_id="小猫") == "小猫名"
        assert p.name(role_id="default") == "全局名"
        assert p.role_has_override("小猫", "bot_name") is True
        # 未覆盖字段回退全局
        assert p.set_field("reply_rules", "全局规则") is True
        assert p.get_field("reply_rules", "小猫") == "全局规则"
        assert p.set_field("reply_rules", "小猫规则", "小猫") is True
        prompt_cat = p.system_prompt("小猫")
        assert "你是小猫名" in prompt_cat
        assert "小猫规则" in prompt_cat and "全局规则" not in prompt_cat
        prompt_def = p.system_prompt("default")
        assert "你是全局名" in prompt_def and "全局规则" in prompt_def
        # 空值 = 清除覆盖，回退全局
        assert p.set_field("bot_name", "", "小猫") is True
        assert p.get_field("bot_name", "小猫") == "全局名"
        assert p.role_has_override("小猫", "bot_name") is False
        # 不在 ROLE_SCOPED_KEYS 的键不能按角色写
        assert "initial_affection" not in ROLE_SCOPED_KEYS
        assert p.set_field("initial_affection", "50", "小猫") is False

    def test_persona_fields_role_scoped(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        p = plugin.persona
        assert p.set_field("persona_core", "全局核心设定") is True
        assert p.set_field("persona_core", "小猫核心设定", "小猫") is True
        assert p.set_field("bot_name", "小猫", "小猫") is True
        prompt = p.system_prompt("小猫")
        assert "小猫核心设定" in prompt and "全局核心设定" not in prompt
        assert "你是小猫" in prompt
        # default 仍用全局
        assert "全局核心设定" in p.system_prompt("default")


# ---------------------------------------------------------------------- 角色改名 / 默认
class TestRoleRenameAndDefault:
    def test_default_role_can_be_renamed(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        res = panel.role_rename("default", "小鲸鱼")
        assert res["ok"] is True and res["name"] == "小鲸鱼"
        row = [r for r in panel.roles()["roles"] if r["id"] == "default"][0]
        assert row["name"] == "小鲸鱼" and row["builtin"] is True
        assert panel.role_rename("default", "")["ok"] is False
        assert panel.role_rename("nope", "x")["ok"] is False

    def test_create_make_default_and_set_default(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        created = panel.role_create("小猫", "小猫角色", make_default=True)
        assert created["ok"] is True and created["is_default"] is True
        assert panel.roles()["default_target"] == "小猫"
        assert plugin.config.role_for("99999") == "小猫"
        # 显式绑定优先于默认角色
        assert panel.role_bind(UID, "default")["ok"] is True
        assert plugin.config.role_for(UID) == "default"
        assert plugin.config.role_for("88888") == "小猫"
        # 切回 default
        assert panel.role_set_default("default")["ok"] is True
        assert panel.roles()["default_target"] == "default"
        assert plugin.config.role_for("99999") == "default"
        assert panel.role_set_default("nope")["ok"] is False


# ---------------------------------------------------------------------- 配置分域
class TestConfigScopes:
    def test_general_hides_role_keys_and_role_view_overrides(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        assert panel.role_create("小猫", "小猫")["ok"] is True

        general = panel.config_view(scope="general")
        gkeys = {i["key"] for i in general["items"]}
        assert "bot_name" not in gkeys and "initial_affection" in gkeys
        assert general["scope"] == "general" and general["role_id"] == ""

        role_view = panel.config_view(scope="role", role_id="小猫")
        rkeys = {i["key"] for i in role_view["items"]}
        assert "bot_name" in rkeys and "reply_rules" in rkeys
        assert "initial_affection" not in rkeys
        assert role_view["role_id"] == "小猫" and role_view["scope"] == "role"
        assert any(r["id"] == "小猫" for r in role_view["roles"])

        # 写入角色覆盖：只改该角色，不改全局
        res = panel.config_update({"bot_name": "小猫名", "reply_rules": "小猫规则"}, scope="role", role_id="小猫")
        assert res["ok"] is True and set(res["updated"]) == {"bot_name", "reply_rules"}
        assert res["scope"] == "role" and res["role_id"] == "小猫"
        assert plugin.persona.name(role_id="小猫") == "小猫名"
        assert plugin.config.get_str("bot_name") != "小猫名"

        rv2 = panel.config_view(scope="role", role_id="小猫")
        vals = {i["key"]: (i["value"], i["explicit"]) for i in rv2["items"]}
        assert vals["bot_name"][0] == "小猫名" and vals["bot_name"][1] is True
        assert vals["persona_core"][1] is False

        # 空覆盖清除 → 回退全局；未知角色回落 default
        res2 = panel.config_update({"bot_name": ""}, scope="role", role_id="小猫")
        assert res2["ok"] is True
        assert plugin.persona.role_has_override("小猫", "bot_name") is False
        fallback = panel.config_view(scope="role", role_id="不存在")
        assert fallback["role_id"] == "default"

        # 通用写入不受影响
        res3 = panel.config_update({"initial_affection": 40}, scope="general")
        assert res3["ok"] is True and "initial_affection" in res3["updated"]
        assert plugin.config.get_float("initial_affection") == 40.0


# ---------------------------------------------------------------------- 备份下载 / .db 导入
class TestBackupDownloadAndImportDb:
    def test_backup_download_roundtrip(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        b = panel.backup_now()
        assert b["ok"] is True and b["name"].endswith(".db")

        dl = panel.backup_download(b["name"])
        assert dl["ok"] is True and dl["name"] == b["name"]
        raw = base64.b64decode(dl["data_b64"])
        assert raw[:16] == b"SQLite format 3\x00"
        assert len(raw) == dl["size"] == b["size"]

        assert panel.backup_download("")["ok"] is False
        assert panel.backup_download("nope.db")["ok"] is False
        assert panel.backup_download("../evil.txt")["ok"] is False

        # 预演导入 .db：落盘到 backups/ 并校验，不改当前库
        dry = panel.import_db(dl["data_b64"], dry_run=True, name="upload_test.db")
        assert dry["ok"] is True and dry["dry_run"] is True
        assert dry["tables"]
        assert os.path.isfile(os.path.join(str(tmp_path), "backups", "upload_test.db"))
        assert panel.import_db("not-base64!!")["ok"] is False
        assert panel.import_db(base64.b64encode(b"hello").decode())["ok"] is False

        # 正式导入 .db 恢复当前库
        full = panel.import_db(dl["data_b64"], name="restore_test.db")
        assert full["ok"] is True and full.get("restored") is True
        assert full["tables"]


# ---------------------------------------------------------------------- 事件面板
class TestEventsPanel:
    def test_events_lists_recent(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        plugin.db.add_event("default", UID, "user_message", "今天天气不错", ts=100)
        plugin.db.add_event("default", UID, "bot_message", "是呀", ts=101)
        plugin.db._exec("UPDATE events SET is_bot=1 WHERE kind='bot_message'")
        res = panel.events(limit=10)
        assert res["ok"] is True and res["role_id"] == "default"
        assert res["count"] >= 2
        kinds = [e["kind"] for e in res["items"]]
        assert "user_message" in kinds and "bot_message" in kinds
        assert any(e["is_bot"] for e in res["items"])


# ---------------------------------------------------------------------- 指令组
class TestCompanionCommandGroup:
    def test_command_group_methods_present(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        assert hasattr(HumanoidCompanionPlugin, "companion_commands")
        leaves = sorted(
            n for n in dir(HumanoidCompanionPlugin) if n.startswith("companion_") and n != "companion_commands"
        )
        assert len(leaves) >= 19
        for name in leaves:
            fn = getattr(HumanoidCompanionPlugin, name)
            assert fn.__doc__, f"{name} 缺少 docstring（管理行为描述）"
            sig = inspect.signature(fn)
            assert "event" in sig.parameters
            if "args" in sig.parameters:
                assert sig.parameters["args"].default is inspect.Parameter.empty

    def test_group_leaf_dispatch(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)

        class _Ev:
            message_str = "/companion help"
            unified_msg_origin = "aiocqhttp:FriendMessage:10001"
            _extras: dict = {}

            def get_sender_id(self):
                return "10001"

            def get_group_id(self):
                return ""

            def get_message_str(self):
                return self.message_str

            def get_extra(self, key, default=None):
                return self._extras.get(key, default)

            def set_extra(self, key, value):
                self._extras[key] = value

            def is_admin(self):
                return True

            def plain_result(self, text):
                return text

        async def run():
            out = [x async for x in plugin.companion_help(_Ev())]
            return out

        import asyncio

        got = asyncio.new_event_loop().run_until_complete(run())
        assert got and "【伴侣插件命令】" in got[0]


# ---------------------------------------------------------------------- 面板 HTML 新交互
def test_panel_view_html_has_jump_and_role_controls():
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    # 概览卡片跳转
    assert 'data-go="roles"' in html and 'data-go="memories"' in html and 'data-go="events"' in html
    assert "function switchTile" in html and "highlightCfgRow" in html
    # 配置分域
    assert 'value="general"' in html and 'value="role"' in html and "ROLE_SCOPED" not in html
    assert "/panel/events" in html
    # 角色：设为默认 + 改名
    assert 'id="role-default"' in html and "设为默认" in html
    assert "/panel/roles/rename" in html and "/panel/roles/default" in html
    # 插件视图是 sandbox iframe（无 allow-modals），不能依赖 window.prompt/confirm
    assert 'id="modal"' in html and "function askText" in html and "function askConfirm" in html
    assert "window.prompt(" not in html and "window.confirm(" not in html
    # 备份下载 / 导入 .db
    assert "/panel/backup/download" in html and "立即导入" in html
    assert ".db" in html
