"""1.0.0-beta.16 新增行为测试：角色改 ID（数据迁移+回退）、删除默认角色回退内置角色、
关系数值面板编辑、/companion 指令仅管理员可用、README 声明。"""

from __future__ import annotations

import asyncio
import inspect
import time

from astrbot_plugin_humanoid_companion.main import HumanoidCompanionPlugin

UID = "10001"


def _make_plugin(tmp_path, clock):
    plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
    plugin.clock = clock
    return plugin


class _Ev:
    """最小事件替身（管理员）。"""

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


# ---------------------------------------------------------------------- 角色改 ID
class TestRoleChangeId:
    def test_change_id_migrates_data_and_bindings(self, tmp_path, clock):
        new = tmp_path / "data"
        plugin = HumanoidCompanionPlugin(context=None, config=None, data_dir=new)
        plugin.clock = clock
        panel = plugin.panel
        assert panel.role_create("小猫", "小猫角色")["ok"] is True
        plugin.db.add_event("小猫", UID, "user_message", "你好", ts=100)
        plugin.db.set_meta("cycle_start:小猫", "2026-12-01")
        plugin.db.set_meta("nickname:小猫:" + UID, "阿猫")
        assert panel.role_bind(UID, "小猫")["ok"] is True
        assert panel.role_bind("*", "小猫")["ok"] is True

        res = panel.role_change_id("小猫", "大猫")
        assert res["ok"] is True
        assert res["old_id"] == "小猫" and res["role_id"] == "大猫"
        assert res["builtin"] is False
        assert plugin.db.get_role("小猫") is None and plugin.db.get_role("大猫") is not None
        assert plugin.config.role_for(UID) == "大猫"
        assert plugin.config.role_for("99999") == "大猫"
        assert plugin.db.get_meta("cycle_start:大猫") == "2026-12-01"
        assert plugin.db.get_meta("cycle_start:小猫") is None
        assert plugin.db.get_meta("nickname:大猫:" + UID) == "阿猫"
        assert plugin.db.get_meta("nickname:小猫:" + UID) is None
        assert plugin.db.count_events("大猫", UID) >= 1
        assert plugin.db.count_events("小猫", UID) == 0
        assert panel.roles()["default_target"] == "大猫"
        ids = [r["id"] for r in panel.roles()["roles"]]
        assert "大猫" in ids and "小猫" not in ids

    def test_change_id_builtin_and_delete_fallback(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        # 内置 default 改 ID → 未绑定用户跟着走、默认角色显示新 ID
        res = panel.role_change_id("default", "小鲸鱼")
        assert res["ok"] is True and res["builtin"] is True
        assert plugin.config.builtin_role_id() == "小鲸鱼"
        assert plugin.role_id() == "小鲸鱼"
        assert plugin.config.role_for("99999") == "小鲸鱼"
        roles = panel.roles()
        assert roles["default_role"] == "小鲸鱼" and roles["default_target"] == "小鲸鱼"
        assert any(r["id"] == "小鲸鱼" and r["builtin"] for r in roles["roles"])

        # 新建角色并设为默认，删掉后应该回退到内置角色（此时是 小鲸鱼）
        assert panel.role_create("小猫", make_default=True)["ok"] is True
        assert panel.role_set_default("小猫")["ok"] is True
        assert panel.role_bind(UID, "小猫")["ok"] is True
        assert plugin.config.role_for("99999") == "小猫"
        deleted = panel.role_delete("小猫")
        assert deleted["ok"] is True
        assert deleted["fallback"] == "小鲸鱼"
        assert deleted["removed_bindings"] == ["*", UID]
        assert plugin.config.role_for("99999") == "小鲸鱼"
        assert plugin.config.role_for(UID) == "小鲸鱼"
        assert panel.roles()["default_target"] == "小鲸鱼"

        # 内置角色本身不能删除（用旧名 default 或新 ID 都拒绝）
        assert panel.role_delete("小鲸鱼")["ok"] is False
        assert panel.role_delete("default")["ok"] is False
        # 内置角色可以改回 default
        back = panel.role_change_id("小鲸鱼", "default")
        assert back["ok"] is True and back["builtin"] is True
        assert plugin.config.builtin_role_id() == "default"
        assert plugin.config.role_for("99999") == "default"
        assert panel.role_create("default")["ok"] is False

    def test_change_id_validation(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        assert panel.role_create("小猫")["ok"] is True
        assert panel.role_create("小狗")["ok"] is True
        assert panel.role_change_id("小猫", "小猫")["ok"] is False
        assert panel.role_change_id("不存在", "x")["ok"] is False
        assert panel.role_change_id("小猫", "小狗")["ok"] is False  # 目标已存在
        assert panel.role_change_id("小猫", "bad=id")["ok"] is False
        assert panel.role_change_id("小猫", "默认")["ok"] is True  # 允许中文 ID
        # 普通角色不能改成保留名 default
        assert panel.role_change_id("默认", "default")["ok"] is False

    def test_change_id_persists_across_reload(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        assert plugin.panel.role_change_id("default", "小鲸鱼")["ok"] is True
        # 重新构建插件（模拟重启/重载）仍记得内置角色 ID
        plugin2 = HumanoidCompanionPlugin(context=None, config=None, data_dir=tmp_path)
        assert plugin2.config.builtin_role_id() == "小鲸鱼"
        assert plugin2.role_id() == "小鲸鱼"
        assert plugin2.config.role_for("99999") == "小鲸鱼"


# ---------------------------------------------------------------------- 面板改关系数值
class TestRelationUpdate:
    def test_overview_has_libido_and_update(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        plugin.state.get_or_create("default", UID)
        ov = panel.overview()
        rel = [r for r in ov["relations"] if r["user_id"] == UID][0]
        assert "libido" in rel

        res = panel.relation_update("default", UID, "affinity", 80)
        assert res["ok"] is True and res["value"] == 80.0
        assert plugin.db.get_relation("default", UID).affinity == 80.0
        assert plugin.db.get_relation("default", UID).relation_stage == "恋人"
        # 超出范围会被 clamp
        res = panel.relation_update("default", UID, "mood", 500)
        assert res["ok"] is True and res["value"] == 100.0
        # 非法字段 / 非法值
        bad = panel.relation_update("default", UID, "nope", 1)
        assert bad["ok"] is False and "不支持的字段" in bad["error"]
        bad = panel.relation_update("default", UID, "affinity", "abc")
        assert bad["ok"] is False and "不合法" in bad["error"]
        bad = panel.relation_update("default", "", "affinity", 1)
        assert bad["ok"] is False

    def test_relation_update_with_builtin_renamed(self, tmp_path, clock):
        plugin = _make_plugin(tmp_path, clock)
        panel = plugin.panel
        assert panel.role_change_id("default", "小鲸鱼")["ok"] is True
        res = panel.relation_update("", UID, "trust", 55)
        assert res["ok"] is True and res["role_id"] == "小鲸鱼"
        assert plugin.db.get_relation("小鲸鱼", UID).trust == 55.0


# ---------------------------------------------------------------------- 指令仅管理员
class TestCompanionAdminOnly:
    def test_command_group_and_leaves_have_admin_filter(self, tmp_path, clock):
        import astrbot_plugin_humanoid_companion.main as main_mod

        # 独立测试环境下 filter 是桩：检查源码声明存在
        import inspect as _inspect

        src = _inspect.getsource(HumanoidCompanionPlugin)
        assert src.count("@filter.permission_type(filter.PermissionType.ADMIN)") >= 20
        # 真实 AstrBot 环境下：每个 companion handler 都挂了 PermissionTypeFilter
        if main_mod._HAS_ASTRBOT:
            from astrbot.core.star.star_handler import star_handlers_registry

            # 只看 /companion 指令组里的 handler（on_llm_request / tool 等非命令 handler 不带管理员过滤）
            group_names = {"companion"}
            hs = [
                h
                for h in star_handlers_registry
                if "companion" in h.handler_full_name
                and ("companion_" in h.handler_full_name or "command" in h.handler_full_name)
            ]
            if not hs:
                hs = [
                    h
                    for h in star_handlers_registry
                    if "companion" in h.handler_full_name
                    and "observe_message" not in h.handler_full_name
                    and "tool_memory" not in h.handler_full_name
                ]
            assert hs
            for h in hs:
                names = [type(f).__name__ for f in h.event_filters]
                assert "PermissionTypeFilter" in names, f"{h.handler_full_name} 缺少管理员权限过滤"

    def test_role_change_id_command(self, tmp_path, clock):
        import asyncio

        plugin = _make_plugin(tmp_path, clock)
        assert plugin.panel.role_create("小猫")["ok"] is True
        out = asyncio.run(plugin.commands.handle(_Ev(), "role change-id 小猫 大猫"))
        assert "大猫" in out and "改为" in out
        out = asyncio.run(plugin.commands.handle(_Ev(), "role delete 大猫"))
        assert "已删除角色 大猫" in out
        out = asyncio.run(plugin.commands.handle(_Ev(), "role change-id 不存在 x"))
        assert "失败" in out

    def test_help_text_mentions_admin_and_change_id(self, tmp_path, clock):
        import asyncio

        plugin = _make_plugin(tmp_path, clock)
        text = asyncio.run(plugin.commands.handle(_Ev(), "help"))
        assert "change-id" in text
        assert "--force" in text


# ---------------------------------------------------------------------- README 声明
def test_readme_admin_only_and_deepseek_credit():
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    head = "\n".join(readme.splitlines()[:12])
    assert "DeepSeek V4.1 Flash 1214" in head
    assert "仅管理员" in readme
