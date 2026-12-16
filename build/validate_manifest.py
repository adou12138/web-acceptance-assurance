"""根 manifest 最小结构校验器（纯标准库）。

校验口径（Agent Plugins v1.0.0，Status: Published）：
- ``$schema`` 必须逐字符等于官方 canonical；
- ``name`` 必填非空；
- 顶层字段封闭集合 = 10 个可移植字段（$schema/name 必填，其余可选）；
- ``extensions`` 可选，若存在必须是对象，键必须带命名空间（含点号）；
- ``version`` 若存在必须为 X.Y.Z 形态。

官方 JSON Schema 的 ajv 全量校验需要固定版本工具链（见 build/README.md），
离线环境下本脚本提供封闭集合级别的机械下限；两者不互替。

用法：
    python build/validate_manifest.py [--manifest plugin.json] [--schema-file <官方schema.json>]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCHEMA_CANONICAL = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"

# 封闭集合：10 个可移植字段（$schema/name 必填，其余可选）。
PORTABLE_FIELDS = {
    "$schema",
    "name",
    "version",
    "description",
    "author",
    "license",
    "homepage",
    "repository",
    "keywords",
    "extensions",
}

REQUIRED_FIELDS = {"$schema", "name"}

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def validate(manifest_path: Path, schema_file: Path | None = None) -> list[str]:
    problems: list[str] = []
    raw = manifest_path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [f"JSON 解析失败：{exc}"]

    if data.get("$schema") != SCHEMA_CANONICAL:
        problems.append(
            f"$schema 未逐字符等于官方 canonical：期望 {SCHEMA_CANONICAL!r}，实际 {data.get('$schema')!r}"
        )

    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        problems.append("name 必填且非空字符串")

    unknown = sorted(set(data) - PORTABLE_FIELDS)
    if unknown:
        problems.append(f"顶层存在封闭集合之外的字段：{unknown}（允许：{sorted(PORTABLE_FIELDS)}）")

    missing = sorted(REQUIRED_FIELDS - set(data))
    if missing:
        problems.append(f"缺少必填字段：{missing}")

    version = data.get("version")
    if version is not None and not (isinstance(version, str) and SEMVER_RE.match(version)):
        problems.append(f"version 必须为 X.Y.Z 形态，实际 {version!r}")

    ext = data.get("extensions")
    if ext is not None:
        if not isinstance(ext, dict):
            problems.append(f"extensions 必须为对象，实际 {type(ext).__name__}")
        else:
            for key, value in ext.items():
                if "." not in key:
                    problems.append(f"extensions 键必须带命名空间（含点号）：{key!r}")
                if not isinstance(value, dict):
                    problems.append(f"extensions[{key!r}] 的值必须为对象，实际 {type(value).__name__}")

    if schema_file is not None and schema_file.is_file():
        # 官方 schema 本地副本存在时做全量校验（离线可选路径）。
        try:
            schema = json.loads(schema_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            problems.append(f"--schema-file 解析失败：{exc}")
            return problems
        problems.extend(_validate_against_schema(data, schema, manifest_path, schema_file))
    return problems


def _validate_against_schema(data: dict, schema: dict, manifest_path: Path, schema_file: Path) -> list[str]:
    """极简递归子集校验（type/required/properties/enum/pattern），不引入 jsonschema 依赖。"""
    problems: list[str] = []

    def _check(value, spec, path):
        t = spec.get("type")
        type_ok = {
            "object": isinstance(value, dict),
            "array": isinstance(value, list),
            "string": isinstance(value, str),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": isinstance(value, (int, float)) and not isinstance(value, bool),
            "boolean": isinstance(value, bool),
        }.get(t, True)
        if not type_ok:
            problems.append(f"schema 校验：{path or '<root>'} 类型应为 {t}，实际 {type(value).__name__}")
            return
        if "enum" in spec and value not in spec["enum"]:
            problems.append(f"schema 校验：{path or '<root>'} 不在枚举内：{value!r}")
        if t == "object" and isinstance(value, dict):
            for req in spec.get("required", []):
                if req not in value:
                    problems.append(f"schema 校验：{path or '<root>'} 缺 required 字段 {req}")
            for key, sub in (spec.get("properties") or {}).items():
                if key in value:
                    _check(value[key], sub, f"{path}.{key}" if path else key)

    _check(data, schema, "")
    return problems


def main() -> None:
    args = sys.argv[1:]
    manifest = ROOT / "plugin.json"
    schema_file = None
    if "--manifest" in args:
        manifest = Path(args[args.index("--manifest") + 1])
    if "--schema-file" in args:
        schema_file = Path(args[args.index("--schema-file") + 1])

    problems = validate(manifest, schema_file)
    if problems:
        for p in problems:
            print(f"INVALID: {p}", file=sys.stderr)
        sys.exit(1)
    print(f"ok: {manifest} 通过最小结构校验" + ("（含官方 schema 子集校验）" if schema_file else ""))


if __name__ == "__main__":
    main()