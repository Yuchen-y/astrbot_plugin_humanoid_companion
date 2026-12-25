"""主动消息意图库：每种意图给出中文引导语，供候选生成与唤醒提示使用。

意图与 DESIGN §6.3 对齐；`FALLBACK_INTENT` 在无法判断时使用。
"""

from __future__ import annotations

from typing import Any

FALLBACK_INTENT = "warm_small"

# 私聊/通用意图
INTENTS: dict[str, dict[str, str]] = {
    "greeting": {
        "label": "问候",
        "hint": "现在是{period}，你想自然地跟对方打个招呼。可以提一句这个时间点在做什么，别太正式。",
    },
    "followup": {
        "label": "追话",
        "hint": "对方刚才的话好像还没说完，或者你刚才问的事对方没接上，你想轻轻追问一句。",
    },
    "continue": {
        "label": "接话",
        "hint": "你刚才说的话对方还没接，你想顺着自己的话再补一句，像话没说完那样自然。",
    },
    "impulse": {
        "label": "突然想起",
        "hint": "你突然想起对方，没什么正事，就是想主动找对方说句话。",
    },
    "loop": {
        "label": "未完成话题",
        "hint": "之前有个话题没聊完，你还记着，想回去问问结果怎么样。",
    },
    "closer": {
        "label": "收尾",
        "hint": "聊了挺久了，你想自然地收个尾，说句晚安或早点休息之类的话。",
    },
    "promise": {
        "label": "约定提醒",
        "hint": "你之前答应过对方一件事，或者约好了什么，到点了想提一下。",
    },
    "intimacy": {
        "label": "亲密",
        "hint": "你很想亲近对方，想撒个娇、说句软软的话或者表达想念。",
    },
    "share": {
        "label": "分享此刻",
        "hint": "你现在正在{activity}，想跟对方分享一下此刻的状态或心情。",
    },
    "check_in": {
        "label": "关心",
        "hint": "你有点担心对方，想问问对方现在怎么样了、有没有好好吃饭休息。",
    },
    "special_care": {
        "label": "特别关心",
        "hint": "你特别在意对方，想关心一下对方今天过得怎么样，语气可以亲近一点。",
    },
    "warm_small": {
        "label": "轻轻一句",
        "hint": "没什么特别的事，你只是想轻轻跟对方说一句温暖的话。",
    },
    # 群聊意图
    "group_icebreak": {
        "label": "群破冰",
        "hint": "群里安静好一阵了，你想找个轻松的话题起个头，不要太刻意。",
    },
    "group_topic": {
        "label": "群话题",
        "hint": "你想在群里抛一个大家可能感兴趣的话题，一句话就好。",
    },
    "group_flow": {
        "label": "群接话",
        "hint": "群里刚才聊到一半，你想顺着大家的话自然接一句。",
    },
    "group_closeout": {
        "label": "群收尾",
        "hint": "群里聊得差不多了，你想自然地收个尾。",
    },
}

PRIVATE_INTENTS = [
    "greeting",
    "followup",
    "continue",
    "impulse",
    "loop",
    "closer",
    "promise",
    "intimacy",
    "share",
    "check_in",
    "special_care",
    "warm_small",
]
GROUP_INTENTS = ["group_icebreak", "group_topic", "group_flow", "group_closeout"]


def intent_label(intent: str) -> str:
    return INTENTS.get(intent, INTENTS[FALLBACK_INTENT])["label"]


def intent_hint(intent: str, **kwargs: Any) -> str:
    """返回带上下文替换的意图引导语。"""
    item = INTENTS.get(intent) or INTENTS[FALLBACK_INTENT]
    try:
        return item["hint"].format(**kwargs)
    except Exception:
        return item["hint"]


def all_intents() -> list[str]:
    return list(INTENTS.keys())


def is_group_intent(intent: str) -> bool:
    return intent in GROUP_INTENTS
