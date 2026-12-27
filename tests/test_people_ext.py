"""人物卡（memory_people）归属修复测试：relation_hints 的 target 不再全部挂到 primary_user。"""

from __future__ import annotations

import asyncio
import json

from astrbot_plugin_humanoid_companion.core.config import Config
from astrbot_plugin_humanoid_companion.core.db import Database
from astrbot_plugin_humanoid_companion.core.provider import LLMResult
from astrbot_plugin_humanoid_companion.memory.store import MemoryStore
from astrbot_plugin_humanoid_companion.memory.summarizer import Summarizer, resolve_person_target

UMO_GROUP = "aiocqhttp:GroupMessage:1107263668"
UMO_PRIV = "aiocqhttp:FriendMessage:2956558598"


class _Provider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls: list[dict] = []

    async def chat(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        return LLMResult(ok=True, text=json.dumps(self.payload, ensure_ascii=False))


def _mk(tmp_path, clock, payload: dict):
    db = Database(tmp_path / "companion.db")
    cfg = Config({"data_dir": str(tmp_path), "bot_name": "小鲸鱼", "summary_min_events": 2,
                  "summary_trigger_interval_minutes": 0})
    store = MemoryStore(db, cfg, clock)
    return db, cfg, store, _Provider(payload)


def test_resolve_person_target_cases():
    user_ids = {"2956558598", "250829622", "1319609949"}
    user_names = {"2956558598": "大肥鱼", "250829622": "露米娅", "1319609949": "浅墨"}
    kw = dict(user_ids=user_ids, user_names=user_names, primary_user="2956558598", bot_name="小鲸鱼")
    # 指向角色 → 忽略
    assert resolve_person_target("角色（小鲸鱼）", "other", **kw) == ("", "")
    assert resolve_person_target("角色鱼鱼", "other", **kw) == ("", "")
    assert resolve_person_target("小鲸鱼", "other", **kw) == ("", "")
    assert resolve_person_target("你", "user", **kw) == ("", "")
    # 昵称匹配发言人
    assert resolve_person_target("浅墨", "other", **kw) == ("1319609949", "浅墨")
    assert resolve_person_target("Lily", "other", **kw) == ("", "")  # 非本窗口发言人 → 跳过
    # 显式 QQ 号
    assert resolve_person_target("用户250829622", "other", **kw) == ("250829622", "露米娅")
    assert resolve_person_target("清清(3499132069)", "other", **kw) == ("3499132069", "清清")
    # 泛称 / about=user 回落 primary_user
    assert resolve_person_target("用户", "user", **kw) == ("2956558598", "大肥鱼")
    assert resolve_person_target("对方", "other", **kw) == ("2956558598", "大肥鱼")
    # 无法归属的群聊路人 → 跳过
    assert resolve_person_target("某个路人", "other", **kw) == ("", "")


def test_summarizer_attributes_people_to_target_not_primary(tmp_path, clock):
    payload = {
        "summary": "群里 Lily 问メ雨辰开播没，角色被吵醒撒娇。",
        "assertions": [],
        "promises": [],
        "topics": [],
        "self_experience": "",
        "relation_hints": [
            {"about": "other", "target": "角色（小鲸鱼）", "kind": "friend", "note": "角色自己撒娇"},
            {"about": "other", "target": "Lily", "kind": "friend", "note": "Lily 关心メ雨辰开播"},
            {"about": "other", "target": "用户250829622", "kind": "friend", "note": "露米娅分享零食"},
            {"about": "user", "target": "用户", "kind": "friend", "note": "大肥鱼和角色亲昵"},
        ],
    }
    db, cfg, store, provider = _mk(tmp_path, clock, payload)
    t = clock.ts()
    store.insert_event("default", UMO_GROUP, sender_id="250829622", text="给你零食", sender_name="露米娅", ts=t - 140)
    store.insert_event("default", UMO_GROUP, sender_id="777777", text="Lily 呢", sender_name="Lily", ts=t - 130)
    store.insert_event("default", UMO_GROUP, sender_id="2956558598", text="鱼鱼在吗", sender_name="大肥鱼", ts=t - 120)
    store.insert_event("default", UMO_GROUP, sender_id="bot", text="呜…被吵醒了", sender_name="小鲸鱼", is_bot=True, ts=t - 80)
    out = asyncio.run(Summarizer(cfg, db, clock, provider, store).summarize("default", UMO_GROUP, force=True))
    assert out.ok is True
    people = {p["user_id"]: p for p in store.list_people("default", limit=10)}
    # 角色目标不建人物卡
    assert "小鲸鱼" not in people
    # 三位发言人各自建卡（旧逻辑会把 4 条全部挂到 primary_user=2956558598）
    assert set(people) == {"2956558598", "250829622", "777777"}
    assert people["250829622"]["nickname"] == "露米娅"
    assert people["777777"]["nickname"] == "Lily"
    assert "Lily" in people["777777"]["summary"]
    assert people["2956558598"]["nickname"] == "大肥鱼"
    assert people["250829622"]["confidence"] == 0.5
    assert people["250829622"]["evidence_count"] == 1


def test_summarizer_private_hint_falls_back_to_primary(tmp_path, clock):
    payload = {
        "summary": "用户喜欢草莓蛋糕。",
        "assertions": [],
        "promises": [],
        "topics": [],
        "self_experience": "",
        "relation_hints": [{"about": "user", "target": "用户", "kind": "friend", "note": "喜欢草莓蛋糕"}],
    }
    db, cfg, store, provider = _mk(tmp_path, clock, payload)
    t = clock.ts()
    store.insert_event("default", UMO_PRIV, sender_id="2956558598", text="我喜欢草莓蛋糕", sender_name="大肥鱼", ts=t - 120)
    store.insert_event("default", UMO_PRIV, sender_id="bot", text="记住啦", sender_name="小鲸鱼", is_bot=True, ts=t - 100)
    out = asyncio.run(Summarizer(cfg, db, clock, provider, store).summarize("default", UMO_PRIV, force=True))
    assert out.ok is True
    people = store.list_people("default", limit=10)
    assert len(people) == 1
    assert people[0]["user_id"] == "2956558598"
    assert people[0]["nickname"] == "大肥鱼"
    assert "草莓蛋糕" in people[0]["summary"]
