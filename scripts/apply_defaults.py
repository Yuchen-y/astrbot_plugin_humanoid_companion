#!/usr/bin/env python3
"""把填写好的正式默认值应用到 `_conf_schema.json` 与 `core/defaults.py`。

数据来源（二选一）：
  - `--from-json docs/defaults_review.json`（默认）：键 → 值 的 JSON；
  - `--from-md docs/DEFAULTS_REVIEW.md`：读取表格「你的填写」列（留空 = 跳过，沿用推荐值）。

应用内容（统一设置，全量 518 键）：
  1. 用户填写的键取填写值，未填写的键沿用推荐值（当前内置默认）；
  2. `_conf_schema.json`：把每个键的 `default` 写为最终值；
  3. `core/defaults.py`：在末尾写入 `_USER_DEFAULTS`（全量）并 `INTERNAL_DEFAULTS.update(...)`，
     同时把 `SCHEMA_DEFAULTS_FILLED` 置为 `True`。

用法：
    TZ=Asia/Shanghai python scripts/apply_defaults.py --dry-run
    TZ=Asia/Shanghai python scripts/apply_defaults.py
    TZ=Asia/Shanghai python scripts/apply_defaults.py --from-md docs/DEFAULTS_REVIEW.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.defaults import INTERNAL_DEFAULTS, TYPES  # noqa: E402

SCHEMA_PATH = ROOT / "_conf_schema.json"
DEFAULTS_PATH = ROOT / "core" / "defaults.py"
JSON_PATH = ROOT / "docs" / "defaults_review.json"
MD_PATH = ROOT / "docs" / "DEFAULTS_REVIEW.md"

BEGIN_MARK = "# >>> 用户确认的正式默认值（由 scripts/apply_defaults.py 生成；不要手改） >>>"
END_MARK = "# <<< 用户确认的正式默认值 <<<"

_SKIP_FILL = {"", "（空）", "-", "—", "留空"}


def _strip_ticks(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == "`" and text[-1] == "`":
        return text[1:-1].strip()
    return text


def parse_value(key: str, raw: Any) -> Any:
    """把用户填写的值按 TYPES 规整成目标类型。"""
    typ = TYPES.get(key, "string")
    if isinstance(raw, str):
        raw = _strip_ticks(raw)
    if typ == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        text = str(raw).strip().lower()
        if text in ("true", "1", "yes", "y", "on", "是", "开"):
            return True
        if text in ("false", "0", "no", "n", "off", "否", "关"):
            return False
        raise ValueError(f"{key}: 无法解析为布尔值：{raw!r}")
    if typ in ("int", "float"):
        if isinstance(raw, bool):
            raise ValueError(f"{key}: 布尔值不能用于数字：{raw!r}")
        if isinstance(raw, (int, float)):
            return int(raw) if typ == "int" else float(raw)
        text = str(raw).strip()
        try:
            return int(float(text)) if typ == "int" else float(text)
        except ValueError as exc:
            raise ValueError(f"{key}: 无法解析为数字：{raw!r}") from exc
    if typ == "list":
        if isinstance(raw, list):
            return raw
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return []
            if text.startswith("["):
                try:
                    data = json.loads(text)
                except Exception as exc:
                    raise ValueError(f"{key}: 无法解析为列表：{raw!r}") from exc
                if not isinstance(data, list):
                    raise ValueError(f"{key}: 不是列表：{raw!r}")
                return data
            return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]
        raise ValueError(f"{key}: 无法解析为列表：{raw!r}")
    # string / text
    if raw is None:
        return ""
    if isinstance(raw, (list, dict)):
        return json.dumps(raw, ensure_ascii=False)
    return str(raw)


def load_from_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} 顶层必须是 JSON 对象（键 → 值）")
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key not in TYPES:
            print(f"[跳过] 未知键：{key}")
            continue
        out[key] = parse_value(key, value)
    return out


def load_from_md(path: Path) -> dict[str, Any]:
    """读取表格「你的填写」列（第 5 列，索引 4）。"""
    out: dict[str, Any] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text.startswith("|") or "`" not in text:
            continue
        cells = [c.strip() for c in text.strip("|").split("|")]
        if len(cells) < 6:
            continue
        first = cells[0]
        if not (first.startswith("`") and first.endswith("`")):
            continue
        key = first.strip("`").strip()
        if key not in TYPES:
            continue
        fill = cells[4].strip()
        if fill in _SKIP_FILL:
            continue
        out[key] = parse_value(key, fill)
    return out


def _schema_default(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str, list)):
        return value
    return "" if value is None else str(value)


def apply(schema_path: Path, defaults_path: Path, values: dict[str, Any], *, dry_run: bool) -> int:
    # 统一设置：用户填写的值优先，其余键沿用推荐值（当前内置默认），保证 schema 全量有默认值。
    recommended = {key: INTERNAL_DEFAULTS[key] for key in TYPES}
    filled = {key: value for key, value in values.items() if key in TYPES}
    final = dict(recommended)
    final.update(filled)

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    changed: list[str] = []
    for key, value in final.items():
        if key not in schema:
            print(f"[警告] _conf_schema.json 中没有键：{key}")
            continue
        target = _schema_default(value)
        if schema[key].get("default") != target:
            changed.append(key)
            schema[key]["default"] = target

    source = defaults_path.read_text(encoding="utf-8")
    # 去掉旧的 _USER_DEFAULTS 块
    if BEGIN_MARK in source and END_MARK in source:
        start = source.index(BEGIN_MARK)
        end = source.index(END_MARK) + len(END_MARK)
        source = (source[:start] + source[end:]).rstrip("\n") + "\n"

    lines = [
        BEGIN_MARK,
        "_USER_DEFAULTS: dict[str, object] = {",
    ]
    for key in sorted(final):
        lines.append(f"    {key!r}: {final[key]!r},")
    lines += [
        "}",
        "INTERNAL_DEFAULTS.update(_USER_DEFAULTS)",
        END_MARK,
        "",
    ]
    block = "\n".join(lines)
    new_source = source.rstrip("\n") + "\n\n" + block
    new_source = new_source.replace("SCHEMA_DEFAULTS_FILLED = False", "SCHEMA_DEFAULTS_FILLED = True")

    print(
        f"统一设置 {len(final)} 个键（用户填写 {len(filled)} 个，其余沿用推荐值）；"
        f"其中 schema 默认值发生变化 {len(changed)} 个"
    )
    for key in changed[:40]:
        print(f"  {key}: {schema[key]['default']!r}")
    if len(changed) > 40:
        print(f"  ... 其余 {len(changed) - 40} 个略")
    if dry_run:
        print("--dry-run：未写入文件")
        return 0

    schema_path.write_text(
        json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    defaults_path.write_text(new_source, encoding="utf-8")
    print(f"已写入 {schema_path.relative_to(ROOT)} 与 {defaults_path.relative_to(ROOT)}（SCHEMA_DEFAULTS_FILLED = True）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="应用正式默认值到 _conf_schema.json 与 core/defaults.py")
    parser.add_argument("--from-json", default=str(JSON_PATH), help="默认值 JSON（键 → 值）")
    parser.add_argument("--from-md", default="", help="从 DEFAULTS_REVIEW.md 的「你的填写」列读取")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    args = parser.parse_args()

    try:
        if args.from_md:
            values = load_from_md(Path(args.from_md))
        else:
            values = load_from_json(Path(args.from_json))
    except Exception as exc:  # noqa: BLE001
        print(f"读取失败：{type(exc).__name__}: {exc}")
        return 1

    if not values:
        print("没有可应用的填写（留空 = 沿用推荐值，无需应用）。")
        return 0
    return apply(SCHEMA_PATH, DEFAULTS_PATH, values, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
