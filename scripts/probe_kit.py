#!/usr/bin/env python3
"""probe_kit.py — 可执行探针包的命令行入口（v4.1 D3）。

用法：
    python scripts/probe_kit.py list
    python scripts/probe_kit.py list --json
    python scripts/probe_kit.py gen --probe P-21
    python scripts/probe_kit.py gen --probe P-21 --field note --json

约定：
- 只读探针（mode=readonly）可以直接执行；写探针（mode=write）只输出载荷与步骤，
  脚本不替调用方执行写操作。
- `gen` 输出的 inputs 就是执行台账里 `actual_inputs` 应填的值。
- 每个探针都关联 `references/probe-playbook.md` 的模板号；无对应模板时显式写「无模板」。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from probes import registry  # noqa: E402


def _json_out(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_list(args):
    probes = registry.iter_probes()
    if args.json:
        _json_out({
            "count": len(probes),
            "probes": [{
                "id": item["id"],
                "name": item["name"],
                "category": item["category"],
                "mode": item["mode"],
                "template": item["template"],
                "description": item["description"],
                "payload_set": item["payload_set"],
                "snippet": item["snippet"],
                "defects": item["defects"],
            } for item in probes],
        })
        return 0
    print(f"共 {len(probes)} 个探针（只读 / 写 分级；模板号对应 references/probe-playbook.md）")
    print(f"{'ID':<6} {'类别':<16} {'读写':<9} {'模板':<7} 说明")
    print("-" * 92)
    for item in probes:
        mode = "只读" if item["mode"] == "readonly" else "写"
        print(f"{item['id']:<6} {item['category']:<16} {mode:<9} {item['template']:<7} {item['name']}")
        print(f"{'':<6} {item['description']}")
    return 0


def _execute_args(inputs):
    """把登记的 inputs 展开成片段可执行的对象参数。

    片段读的是 args 对象（args.url / args.times / args.body.name），
    不是 [{field, value}] 数组——直接注入数组只会得到 undefined。
    field 按 "." 拆分嵌套（P-31 的 body.name → {body: {name: …}}）。
    file 型载荷无法变成注入参数，单独列出提醒，不静默丢弃。
    返回 (args, skipped_fields)。
    """
    args = {}
    skipped = []
    for item in inputs or []:
        field = str(item.get("field") or "").strip()
        if not field or "file" in item:
            skipped.append(field or "(未命名字段)")
            continue
        keys = field.split(".")
        node = args
        for key in keys[:-1]:
            child = node.get(key)
            if not isinstance(child, dict):
                child = {}
                node[key] = child
            node = child
        node[keys[-1]] = item.get("value")
    return args, skipped


def cmd_gen(args):
    probe = registry.by_id(args.probe)
    if probe is None:
        print(f"未知探针：{args.probe}（用 list 查看可用 ID）", file=sys.stderr)
        return 2
    inputs = registry.probe_inputs(probe, field_override=args.field)
    payload = {
        "probe": probe["id"],
        "name": probe["name"],
        "category": probe["category"],
        "mode": probe["mode"],
        "template": probe["template"],
        "field": args.field or probe["field"],
        "inputs": inputs,
        "steps": probe["steps"],
        "snippet": probe["snippet"],
        "note": ("写探针：仅生成载荷与步骤，须取得写授权后由智能体执行。"
                 if probe["mode"] == "write" else
                 "只读探针：可直接执行，结果可批量落台账。"),
    }
    # 执行参数对所有探针统一输出：片段探针直接可注入；载荷型探针拿到空对象
    # 与被跳过的字段清单（file 型载荷无法变成注入参数，显式列出而非静默丢弃）。
    exec_args, skipped_fields = _execute_args(inputs)
    payload["execute_args"] = exec_args
    if skipped_fields:
        payload["execute_args_skipped_fields"] = skipped_fields
    if probe["snippet"]:
        payload["snippet_source"] = str(registry.SNIPPET_DIR / probe["snippet"])
        payload["inject_hint"] = (
            "读取 snippet_source 后，按 (片段函数)(execute_args_json) 注入；"
            "execute_args_json 即上方 execute_args 的 JSON 对象。"
            "inputs 数组只作台账 actual_inputs 登记，片段读的是对象参数，"
            "直接注入数组会拿到 undefined")
    if probe["payload_set"]:
        payload["payload_set"] = probe["payload_set"]
        payload["payload_set_meta"] = {
            key: value for key, value in registry.get_payload_set(probe["payload_set"]).items()
            if key != "values"
        }
    _json_out(payload)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="可执行探针包：列出探针、生成实际输入")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="列出全部探针")
    p_list.add_argument("--json", action="store_true", default=None, help="机器可读输出")
    p_list.set_defaults(func=cmd_list)

    p_gen = sub.add_parser("gen", help="生成指定探针的实际输入")
    p_gen.add_argument("--probe", required=True, help="探针 ID，如 P-21")
    p_gen.add_argument("--field", help="覆盖载荷字段名")
    p_gen.add_argument("--json", action="store_true", default=None,
                       help="机器可读输出（gen 始终输出 JSON）")
    p_gen.set_defaults(func=cmd_gen)

    raw = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(raw)
    # 顶层 --json 对子命令同样生效（argparse 的父级值不会自动下发）。
    if getattr(args, "json", None) is None:
        args.json = "--json" in raw
    errors = registry.validate()
    if errors:
        for error in errors:
            print(f"探针登记表错误：{error}", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
