"""配置键双向一致性测试：schema/TYPES/GROUPS/INTERNAL_DEFAULTS 一致 + 源码引用对账。

- 正向：每个已声明键都有中文 description，schema default 与 INTERNAL_DEFAULTS 一致；
- 反向：源码里 `config.get_*("key")` 读取的键必须已声明（防止「反向死键」）；
- 未接线键：运行时源码从未引用的键必须收敛在 `docs/unwired_keys.json` 白名单中，
  且 schema 描述标了「（预留」/「未生效」，避免用户配了以为生效。

扫描逻辑在 `scripts/check_config_keys.py`，本文件只做断言。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_scanner():
    path = ROOT / "scripts" / "check_config_keys.py"
    spec = importlib.util.spec_from_file_location("hc_check_config_keys", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("hc_check_config_keys", mod)
    spec.loader.exec_module(mod)
    return mod


def test_config_keys_consistent_and_wired():
    scanner = _load_scanner()
    res = scanner.scan()
    assert res["problems"] == [], res["problems"]
    assert res["undeclared_read"] == [], f"源码读取了未声明的配置键: {res['undeclared_read']}"
    assert res["unlisted"] == [], (
        f"以下未接线键不在 docs/unwired_keys.json 白名单中（请接线或登记）: {res['unlisted']}"
    )
    assert res["stale_allowlist"] == [], (
        f"白名单里已接线的过期项（请移除）: {res['stale_allowlist']}"
    )
    assert res["unmarked"] == [], (
        f"未接线键的 schema 描述未标「预留/未生效」: {res['unmarked']}"
    )
    assert res["ok"] is True


def test_config_keys_allowlist_is_small():
    scanner = _load_scanner()
    res = scanner.scan()
    # 未接线键应保持收敛；若数量明显变多说明新增了未声明/未接线的配置
    assert len(res["unwired"]) <= 80, (
        f"未接线键过多（{len(res['unwired'])}），请检查是否新增了未接线的配置键"
    )
