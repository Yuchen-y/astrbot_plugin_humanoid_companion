#!/usr/bin/env python3
"""配置键双向一致性检查（schema / TYPES / GROUPS / 源码引用）。

检查项：
1. `_conf_schema.json`、`core/defaults.py` 的 TYPES / GROUPS / INTERNAL_DEFAULTS
   两两键集合一致，数值项默认值一致，每个键都有中文 description；
2. 源码里通过 `config.get_*("key")` 读取的键（反向检查）必须都已在 schema/TYPES 中声明；
3. 已声明但运行时源码（不含 defaults.py / 测试 / 文档）从未引用的「未接线键」
   必须收敛在白名单 `docs/unwired_keys.json` 中，且 schema 描述里标注了
   「（预留」或「未生效」，避免用户配了以为生效。

用法：
    python scripts/check_config_keys.py            # 打印报告，退出码 0/1
    python scripts/check_config_keys.py --json     # 输出 JSON
    python scripts/check_config_keys.py --write-allowlist
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SCHEMA_PATH = ROOT / "_conf_schema.json"
ALLOWLIST_PATH = ROOT / "docs" / "unwired_keys.json"

# 运行时源码：会被插件加载执行的目录/文件
RUNTIME_DIRS = ("core", "roleplay", "memory", "proactive", "inject", "web", "migrations")
RUNTIME_FILES = ("main.py", "commands.py")

# 追加在 schema description 里表示「配置存在但当前不生效」的标记
MARKERS = ("（预留", "未生效", "（仅为兼容")

# 只在 core/config.py 里通过 getter 读取、但实际上由配置层自己消费的键
WIRED_SPECIAL = {"role_bindings"}


def _runtime_sources() -> list[Path]:
    files: list[Path] = []
    for name in RUNTIME_FILES:
        p = ROOT / name
        if p.exists():
            files.append(p)
    for d in RUNTIME_DIRS:
        base = ROOT / d
        if not base.exists():
            continue
        files.extend(sorted(base.rglob("*.py")))
    skipped = {ROOT / "core" / "defaults.py", ROOT / "core" / "config.py"}
    return [p for p in files if "__pycache__" not in p.parts and p not in skipped]


def _code_text() -> str:
    parts: list[str] = []
    for p in _runtime_sources():
        text = p.read_text(encoding="utf-8", errors="ignore")
        # 去掉注释行，避免注释里提到的键名被当成引用
        lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
        parts.append("\n".join(lines))
    return "\n".join(parts)


def _test_text() -> str:
    tests = ROOT / "tests"
    if not tests.exists():
        return ""
    return "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in sorted(tests.rglob("*.py"))
        if "__pycache__" not in p.parts
    )


def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _declared() -> tuple[dict[str, str], dict[str, str], dict[str, object]]:
    from core.defaults import GROUPS, INTERNAL_DEFAULTS, TYPES

    return TYPES, GROUPS, INTERNAL_DEFAULTS


def scan() -> dict:
    from core.defaults import GROUPS, INTERNAL_DEFAULTS, TYPES

    schema = _schema()
    schema_keys = {k: v for k, v in schema.items() if not k.startswith("__group__")}
    code = _code_text()
    tests = _test_text()

    # 1) 键集合一致性
    problems: list[str] = []
    only_schema = sorted(set(schema_keys) - set(TYPES))
    only_types = sorted(set(TYPES) - set(schema_keys))
    if only_schema:
        problems.append("schema 有但 TYPES 没有: " + ", ".join(only_schema))
    if only_types:
        problems.append("TYPES 有但 schema 没有: " + ", ".join(only_types))
    if set(GROUPS) != set(TYPES):
        problems.append(
            "GROUPS 与 TYPES 不一致: " + ", ".join(sorted(set(GROUPS) ^ set(TYPES)))
        )
    if set(INTERNAL_DEFAULTS) != set(TYPES):
        problems.append(
            "INTERNAL_DEFAULTS 与 TYPES 不一致: "
            + ", ".join(sorted(set(INTERNAL_DEFAULTS) ^ set(TYPES)))
        )
    for key in sorted(set(schema_keys) & set(TYPES)):
        desc = str(schema_keys[key].get("description") or "").strip()
        if not desc:
            problems.append(f"{key}: schema 缺少 description")
        if key in INTERNAL_DEFAULTS:
            try:
                if schema_keys[key].get("default") != INTERNAL_DEFAULTS[key]:
                    problems.append(
                        f"{key}: schema default={schema_keys[key].get('default')!r} "
                        f"!= INTERNAL_DEFAULTS={INTERNAL_DEFAULTS[key]!r}"
                    )
            except Exception:  # pragma: no cover
                pass

    # 2) 反向检查：config.get_*("key") / self._str("key") 读到的键必须已声明
    read_patterns = (
        re.compile(
            r"""\b(?:config|cfg)\.get(?:_str|_bool|_int|_float|_list|_dict|_text)?\(\s*["']([a-z][a-z0-9_]{2,})["']"""
        ),
        re.compile(
            r"""\bself\._(?:str|int|bool|float|list|dict|text)\(\s*["']([a-z][a-z0-9_]{2,})["']"""
        ),
    )
    read_keys = sorted({k for pat in read_patterns for k in pat.findall(code)})
    undeclared_read = [k for k in read_keys if k not in TYPES]

    # 3) 未接线键（运行时源码里完全没有出现该键的字符串字面量）
    unwired: list[str] = []
    for key in sorted(TYPES):
        if key in WIRED_SPECIAL:
            continue
        if not re.search(rf"""["']{re.escape(key)}["']""", code):
            unwired.append(key)
    unwired_in_tests = [k for k in unwired if re.search(rf"""["']{re.escape(k)}["']""", tests)]

    allowlist: list[str] = []
    if ALLOWLIST_PATH.exists():
        try:
            allowlist = list(json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8")))
        except Exception as exc:  # pragma: no cover
            problems.append(f"读取白名单失败: {exc}")

    unlisted = [k for k in unwired if k not in allowlist]
    stale = [k for k in allowlist if k not in unwired]
    unmarked = []
    for key in unwired:
        desc = str(schema_keys.get(key, {}).get("description") or "")
        if not any(m in desc for m in MARKERS):
            unmarked.append(key)

    return {
        "ok": not problems and not undeclared_read and not unlisted and not unmarked,
        "declared": len(TYPES),
        "schema_keys": len(schema_keys),
        "problems": problems,
        "read_keys": len(read_keys),
        "undeclared_read": undeclared_read,
        "unwired": unwired,
        "unwired_in_tests": unwired_in_tests,
        "allowlist": allowlist,
        "unlisted": unlisted,
        "stale_allowlist": stale,
        "unmarked": unmarked,
    }


def _print_report(res: dict) -> None:
    print(f"声明键: {res['declared']} 个（schema {res['schema_keys']} 个）")
    print(f"config.get_* 读取键: {res['read_keys']} 个；未声明的读取: {res['undeclared_read'] or '无'}")
    print(f"未接线键: {len(res['unwired'])} 个（白名单 {len(res['allowlist'])} 个）")
    if res["unlisted"]:
        print(f"  不在白名单的未接线键 ({len(res['unlisted'])}): " + ", ".join(res["unlisted"]))
    if res["stale_allowlist"]:
        print(f"  白名单里已接线的过期项: " + ", ".join(res["stale_allowlist"]))
    if res["unmarked"]:
        print(f"  描述未标「预留/未生效」的未接线键 ({len(res['unmarked'])}): " + ", ".join(res["unmarked"]))
    if res["unwired_in_tests"]:
        print(f"  仅测试引用的未接线键: " + ", ".join(res["unwired_in_tests"]))
    for p in res["problems"]:
        print("  [问题] " + p)
    print("结果:", "OK" if res["ok"] else "FAIL")


def main() -> int:
    parser = argparse.ArgumentParser(description="配置键双向一致性检查")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--write-allowlist", action="store_true", help="把当前未接线键写入白名单")
    args = parser.parse_args()
    res = scan()
    if args.write_allowlist:
        ALLOWLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        ALLOWLIST_PATH.write_text(
            json.dumps(res["unwired"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"已写入白名单 {ALLOWLIST_PATH.relative_to(ROOT)}（{len(res['unwired'])} 项）")
        return 0
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_report(res)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
