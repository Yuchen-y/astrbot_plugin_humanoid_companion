"""M3：主动消息与群聊（心跳、冲动、候选、闸门、校验、投递、群聊、诊断）。"""

from __future__ import annotations

from .desire import FIRE_THRESHOLD, UrgeManager, UrgeState
from .engine import ProactiveEngine
from .guards import GuardChain, GateResult
from .verify import VerifyResult, split_burst, verify_text

__all__ = [
    "FIRE_THRESHOLD",
    "UrgeManager",
    "UrgeState",
    "ProactiveEngine",
    "GuardChain",
    "GateResult",
    "VerifyResult",
    "split_burst",
    "verify_text",
]
