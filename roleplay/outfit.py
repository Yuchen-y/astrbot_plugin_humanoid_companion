"""穿搭：最小可用版（P2-1）。

根据配置/人设与当前日程场景、季节，给出一条简短的穿搭描述，供身体与日程块注入。
不建表、不做图像；所有信息从现有配置、日程与角色卡推导。
"""

from __future__ import annotations

import re
from typing import Any

from ..core.clock import Clock
from ..core.config import Config
from ..core.db import Database

# 场景 → 基础穿搭（{season} 占位由季节映射替换）
SCENE_OUTFIT: dict[str, dict[str, str]] = {
    "sleep": {
        "春": "宽松的棉质睡衣",
        "夏": "轻薄的短袖睡裙",
        "秋": "长袖睡衣",
        "冬": "厚实的珊瑚绒睡衣",
    },
    "home": {
        "春": "针织开衫配休闲裤",
        "夏": "短袖T恤配短裤",
        "秋": "卫衣配牛仔裤",
        "冬": "毛衣配加绒家居裤",
    },
    "work": {
        "春": "衬衫配西装裤",
        "夏": "短袖衬衫配半身裙",
        "秋": "风衣配长裤",
        "冬": "大衣配毛衣长裤",
    },
    "out": {
        "春": "薄外套配长裙",
        "夏": "连衣裙配遮阳帽",
        "秋": "毛衣外套配牛仔裤",
        "冬": "羽绒服配围巾",
    },
    "sport": {
        "春": "运动外套配运动裤",
        "夏": "速干T恤配运动短裤",
        "秋": "薄卫衣配运动裤",
        "冬": "加绒运动套装",
    },
}

SCENE_TEXT = {
    "sleep": "准备睡了",
    "home": "在家",
    "work": "学习/工作",
    "out": "出门",
    "sport": "运动",
}

# 从人设里抽取衣物关键词，抽不到则用场景默认
_CLOTHING_WORDS = (
    "连衣裙", "半身裙", "长裙", "短裙", "裙子", "衬衫", "T恤", "卫衣", "毛衣", "针织",
    "外套", "风衣", "大衣", "羽绒服", "制服", "睡衣", "校服", "牛仔裤", "休闲裤", "短裤",
)
_CLOTHING_SPLIT = re.compile(r"[，,。；;、\n]")

# 季节 + 场景的体感提醒
COMFORT_HINT = {
    ("冬", "out"): "外面挺冷的，注意保暖。",
    ("冬", "home"): "屋里还算暖和。",
    ("夏", "out"): "太阳有点晒，记得防晒。",
    ("夏", "home"): "空调房里还算舒服。",
    ("春", "out"): "早晚有点凉，带件薄外套。",
    ("秋", "out"): "风有点凉，别着凉。",
}


def season_for(month: int) -> str:
    if month in (3, 4, 5):
        return "春"
    if month in (6, 7, 8):
        return "夏"
    if month in (9, 10, 11):
        return "秋"
    return "冬"


def scene_of(activity: str, place: str = "") -> str:
    """根据活动/地点粗略归类场景。"""
    act = activity or ""
    loc = place or ""
    if any(w in act for w in ("睡", "赖床", "午休")):
        return "sleep"
    if any(w in act for w in ("运动", "跑步", "健身", "散步", "打球", "瑜伽", "锻炼")):
        return "sport"
    if any(w in act for w in ("学习", "工作", "上课", "开会", "办公", "写作业", "通勤", "上班", "出差")):
        return "work"
    if any(w in act for w in ("出门", "逛街", "约会", "购物", "聚餐", "买菜", "旅行", "玩")) or any(
        w in loc for w in ("路上", "公园", "商场", "公司", "学校", "便利店", "餐厅", "外面")
    ):
        return "out"
    return "home"


class OutfitManager:
    """最小穿搭：配置 → 人设 → 场景/季节默认，失效时静默返回空串。"""

    def __init__(
        self,
        config: Config,
        db: Database,
        clock: Clock,
        persona: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.clock = clock
        self.persona = persona

    # ------------------------------------------------------------------ 判定
    def enabled(self) -> bool:
        return self.config.get_bool("outfit_enabled", True)

    def preset(self) -> str:
        return self.config.get_str("outfit_preset").strip()

    def scene_variation(self) -> bool:
        return self.config.get_bool("outfit_scene_variation", True)

    def season(self, now: int | None = None) -> str:
        ts = int(now if now is not None else self.clock.ts())
        return season_for(self.clock.from_ts(ts).month)

    def scene(self, role_id: str, now: int | None = None) -> str:
        ts = int(now if now is not None else self.clock.ts())
        try:
            slot = self.db.current_slot(role_id, ts)
        except Exception:
            slot = None
        if slot is None:
            if self.is_sleeping(role_id, ts):
                return "sleep"
            return "home"
        return scene_of(slot.activity or "", slot.place or "")

    def is_sleeping(self, role_id: str, now: int | None = None) -> bool:
        ts = int(now if now is not None else self.clock.ts())
        try:
            slot = self.db.current_slot(role_id, ts)
        except Exception:
            slot = None
        if slot is not None and "睡" in (slot.activity or ""):
            return True
        if self.config.get_bool("night_mode_enabled", True):
            return self.clock.in_sleep_window(
                self.config.get_int("night_start_hour", 23),
                self.config.get_int("night_end_hour", 6),
                self.config.get_float("sleep_need_hours", 8.0),
                self.config.get_float("max_sleep_hours", 0.0),
                ts,
            )
        return False

    def persona_clothing(self, role_id: str = "") -> str:
        """从角色卡文本里抽取一段衣物描述（可能为空）。"""
        if self.persona is None:
            return ""
        texts: list[str] = []
        for key in ("persona_core", "persona_style_extra", "persona_background"):
            try:
                val = self.persona.get_field(key, role_id)
            except Exception:
                val = ""
            if val:
                texts.append(val)
        for text in texts:
            for clause in _CLOTHING_SPLIT.split(text):
                clause = clause.strip()
                if 2 <= len(clause) <= 30 and any(w in clause for w in _CLOTHING_WORDS):
                    return clause
        return ""

    # ------------------------------------------------------------------ 描述
    def clothing(self, role_id: str, now: int | None = None) -> str:
        """返回穿搭短语（不含前缀）。"""
        preset = self.preset()
        season = self.season(now)
        scene = self.scene(role_id, now)
        if preset:
            base = preset
        else:
            base = self.persona_clothing(role_id) or SCENE_OUTFIT.get(scene, SCENE_OUTFIT["home"]).get(season, "日常便装")
        if self.scene_variation() and not preset:
            if scene == "sleep":
                return base
            hint = COMFORT_HINT.get((season, scene), "")
            return f"{base}（{SCENE_TEXT.get(scene, '日常')}{'，' + hint if hint else ''}）"
        return base

    def describe(self, role_id: str, now: int | None = None) -> str:
        if not self.enabled():
            return ""
        try:
            clothing = self.clothing(role_id, now)
        except Exception:
            return ""
        if not clothing:
            return ""
        return f"你今天的穿搭：{clothing}。"
