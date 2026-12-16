"""可选 registry 生成器：只做只读 AST 扫描与黄金样本断言。

调用时机严格限定为 ``wa install`` 与 ``wa doctor --check-registry``；
``wa verdict`` 不导入本模块、不重扫 AST。生成器只落 ``wa/tools/``，
不写 ``scripts/``，不修改上游任何文件。
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
from typing import Any

GOLDEN_PHASE_GATE = {
    "init", "submit", "checkpoint", "resume", "approve", "reject", "start",
    "complete", "revise", "amend", "approve-amendment", "ack-routing", "status",
    "check-verdict", "scan-collection", "check-adjudication",
}
GOLDEN_LEDGER = {"init", "begin", "finish", "summary", "begin-batch", "record-batch"}
GOLDEN_WORKSPACE = {"delivery_bundle", "gap_view", "oracle_cross"}
A_LAYER_COUNT = 45
B_LIBRARIES = {"amendment_class", "design_fingerprint", "iteration_delta",
               "state_fingerprint"}

# 人工语义补全：cwd / 输出 / 确认参数 / 效果分类。argparse 无法推导这些字段。
# volatile_fields 只从上游 _now()/生成点派生；路径用点号后缀匹配 JSON 键。
SEMANTICS: dict[str, dict[str, Any]] = {
    "adversarial_data": dict(cwd_base="caller_cwd", output_target="--scenarios/--material", effect_class="writes_state"),
    "adversarial_gate": dict(cwd_base="caller_cwd", output_target="--gate-summary", effect_class="writes_state", volatile_fields=["checked_at", "generated_at"]),
    "assertion_mutation": dict(cwd_base="caller_cwd", output_target="--emit-json", effect_class="writes_state", volatile_fields=["generated_at"]),
    "attack_coverage": dict(cwd_base="caller_cwd", output_target="--emit-json/--emit-csv", effect_class="writes_state", volatile_fields=["generated_at", "checked_at"]),
    "blind_eval": dict(cwd_base="caller_cwd", output_target="--out/--out-csv", effect_class="writes_state", volatile_fields=["created_at", "scored_at", "adjudicated_at", "archived_at"]),
    "case_data": dict(cwd_base="caller_cwd", output_target="stdout/positional output", effect_class="read_only"),
    "challenge_summary": dict(cwd_base="caller_cwd", output_target="--csv/stdout", effect_class="writes_state", volatile_fields=["generated_at"]),
    "change_impact": dict(cwd_base="caller_cwd", output_target="--output/stdout", effect_class="writes_state", volatile_fields=["generated_at"]),
    "control_traversal": dict(cwd_base="caller_cwd", output_target="--emit-json", effect_class="writes_state", volatile_fields=["checked_at", "generated_at"]),
    "copy_consistency": dict(cwd_base="caller_cwd", output_target="--emit-json", effect_class="writes_state", volatile_fields=["checked_at"]),
    "coverage_matrix": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state", volatile_fields=["generated_at"]),
    "delivery_bundle": dict(cwd_base="workspace", output_target="--out", effect_class="writes_state", volatile_fields=["built_at", "checked_at", "at"]),
    "delivery_ledger_binding": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state", volatile_fields=["checked_at", "generated_at"]),
    "delivery_reconcile": dict(cwd_base="caller_cwd", output_target="--out/--report-html", effect_class="writes_state"),
    "eval_cases": dict(cwd_base="caller_cwd", output_target="--out/--out-diff/--save-baseline", effect_class="writes_state", volatile_fields=["generated_at"]),
    "execution_ledger": dict(cwd_base="caller_cwd", output_target="--file/--out", effect_class="writes_state", volatile_fields=["created_at", "timestamp", "declared_at", "at"]),
    "exploration_expand": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "exploration_runner": dict(cwd_base="caller_cwd", output_target="--out/--leads-out/--log", effect_class="writes_state", cli_confirm_flags=["--resume-after-human"], state_confirm_fields=["side_effect_pending"], volatile_fields=["built_at", "created_at", "recorded_at", "started_at", "updated_at", "at"]),
    "exploration_state": dict(cwd_base="caller_cwd", output_target="--output/stdout", effect_class="writes_state", state_confirm_fields=["side_effect_pending"], volatile_fields=["generated_at", "checked_at"]),
    "finding_summary": dict(cwd_base="caller_cwd", output_target="--csv/stdout", effect_class="read_only", volatile_fields=["generated_at"]),
    "gap_audit": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "gap_view": dict(cwd_base="workspace", output_target="--out/--emit-req-issues", effect_class="writes_state", volatile_fields=["generated_at", "checked_at"]),
    "golden_recall": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "independence_register": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "gate_absent_check": dict(cwd_base="caller_cwd", output_target="stdout", effect_class="read_only"),
    "input_inventory": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state", volatile_fields=["generated_at"]),
    "legacy_scan": dict(cwd_base="caller_cwd", output_target="stdout", effect_class="read_only"),
    "mutation_relations": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "observation_bridge": dict(cwd_base="caller_cwd", output_target="--output", effect_class="writes_state", state_confirm_fields=["side_effect_pending"], volatile_fields=["collected_at", "generated_at", "at"]),
    "observation_to_lead": dict(cwd_base="caller_cwd", output_target="--out-obs/--out-candidates", effect_class="writes_state", volatile_fields=["collected_at", "generated_at"]),
    "oracle_cross": dict(cwd_base="workspace", output_target="--out", effect_class="writes_state", volatile_fields=["generated_at", "checked_at"]),
    "pair_execution": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "pairwise": dict(cwd_base="caller_cwd", output_target="--output-json/-o", effect_class="writes_state", volatile_fields=["generated_at"]),
    "perf_matrix": dict(cwd_base="caller_cwd", output_target="positional output", effect_class="writes_state", volatile_fields=["generated_at"]),
    "phase_gate": dict(cwd_base="caller_cwd", output_target="positional state", effect_class="writes_state", volatile_fields=["created_at", "updated_at", "opened_at", "completed_at", "submitted_at", "started_at", "checked_at", "requested_at", "consumed_at", "closed_at", "at", "token"]),
    "probe_kit": dict(cwd_base="caller_cwd", output_target="stdout", effect_class="read_only"),
    "render_report_html": dict(cwd_base="caller_cwd", output_target="--output", effect_class="writes_state"),
    "resource_leak": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "rework_plans": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state", volatile_fields=["generated_at"]),
    "runtime_probe": dict(cwd_base="caller_cwd", output_target="--out/stdout", effect_class="writes_state", volatile_fields=["probed_at"]),
    "state_matrix": dict(cwd_base="caller_cwd", output_target="--emit-json/--emit-csv", effect_class="writes_state", volatile_fields=["generated_at", "checked_at"]),
    "threshold_calibration": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "trace_matrix": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state"),
    "ui_metrics": dict(cwd_base="caller_cwd", output_target="--emit-json/--emit-csv", effect_class="writes_state", volatile_fields=["generated_at", "checked_at"]),
    "variant_leads": dict(cwd_base="caller_cwd", output_target="--out", effect_class="writes_state", volatile_fields=["generated_at"]),
}


def _parser_calls(tree: ast.AST):
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr == "add_argument":
            opts = [a.value for a in node.args
                    if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if opts:
                yield "argument", opts, node
        elif node.func.attr == "add_parser" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                yield "parser", [first.value], node


def _literal_loop_values(tree: ast.AST, target_name: str) -> list[str]:
    values: list[str] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                and node.target.id == target_name
                and isinstance(node.iter, (ast.Tuple, ast.List))):
            values.extend(x.value for x in node.iter.elts
                          if isinstance(x, ast.Constant) and isinstance(x.value, str))
    return values


def scan(root: Path) -> list[dict[str, Any]]:
    scripts = root / "scripts"
    executable: list[tuple[str, Path, ast.Module]] = []
    for path in sorted(scripts.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        has_main = any(isinstance(n, ast.FunctionDef) and n.name == "main"
                       for n in ast.walk(tree))
        if has_main:
            executable.append((path.stem, path, tree))
    if len(executable) != A_LAYER_COUNT:
        raise ValueError(f"A 层脚本数漂移：期望 {A_LAYER_COUNT}，实际 {len(executable)}")
    names = {name for name, _, _ in executable}
    if names & B_LIBRARIES:
        raise ValueError(f"B 层库被误识别为 A 层：{sorted(names & B_LIBRARIES)}")

    result: list[dict[str, Any]] = []
    actual_volatile = volatile_from_ast(root)
    for name, path, tree in executable:
        options: list[str] = []
        subcommands: list[str] = []
        for kind, values, _ in _parser_calls(tree):
            if kind == "parser":
                subcommands.extend(values)
            # 位置参数也是 argv 契约的一部分（如 phase_gate 的 state、
            # adversarial_data 的 plan），不能只登记 --option。
            if kind == "argument":
                options.extend(values)
        if name == "execution_ledger":
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "add_parser" and node.args
                        and isinstance(node.args[0], ast.Name)
                        and node.args[0].id == "command"):
                    subcommands.extend(_literal_loop_values(tree, "command"))
        if name == "phase_gate" and set(subcommands) != GOLDEN_PHASE_GATE:
            raise ValueError(f"phase_gate 子命令漂移：{sorted(set(subcommands))}")
        if name == "execution_ledger" and set(subcommands) != GOLDEN_LEDGER:
            raise ValueError(f"execution_ledger 子命令漂移：{sorted(set(subcommands))}")
        semantics = SEMANTICS.get(name)
        if semantics is None:
            raise ValueError(f"{name} 缺人工语义补全")
        entry = {
            "cmd": name,
            "script": path.relative_to(root).as_posix(),
            "argv_contract": list(dict.fromkeys(options)),
            "subcommands": sorted(set(subcommands)),
            "cwd_base": semantics["cwd_base"],
            "output_target": semantics["output_target"],
            "exit_codes": "passthrough",
            "cli_confirm_flags": semantics.get("cli_confirm_flags", []),
            "state_confirm_fields": semantics.get("state_confirm_fields", []),
            "effect_class": semantics["effect_class"],
            "volatile_fields": actual_volatile.get(name, []),
            "wa_forwarding": "passthrough",
        }
        result.append(entry)

    by_name = {x["cmd"]: x for x in result}
    resume = [name for name, x in by_name.items()
              if "--resume-after-human" in x["argv_contract"]]
    if resume != ["exploration_runner"]:
        raise ValueError(f"--resume-after-human 分布漂移：{resume}")
    workspace = {name for name, x in by_name.items()
                 if "--workspace" in x["argv_contract"]}
    if workspace != GOLDEN_WORKSPACE:
        raise ValueError(f"--workspace 命中漂移：{sorted(workspace)}")
    if "--out" in by_name["attack_coverage"]["argv_contract"]:
        raise ValueError("attack_coverage 不应有 --out（真实参数为 --emit-json/--emit-csv）")
    return result


def _is_time_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    source = ast.unparse(node.func)
    return (source.endswith("_now") or source.endswith("datetime.now")
            or source.endswith("datetime.utcnow") or source in {"time.time", "time.monotonic"})


def _is_token_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    source = ast.unparse(node.func)
    return ("token" in source.lower() or "secrets." in source
            or source.endswith("uuid4"))


def _key_name(key: ast.AST | None) -> str | None:
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return None


def _scan_function_volatile(fn: ast.AST) -> set[str]:
    """函数内做轻量污点：t = _now(); x = {... "at": t} 也算派生。

    只认本函数内由时间/随机 token 调用直接赋值的局部名，不做跨过程推断，
    以免把输入事件里的 at/token 误判成 wa/上游生成的易变字段。
    """
    time_names: set[str] = set()
    token_names: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                if _is_time_call(node.value):
                    time_names.add(target.id)
                if _is_token_call(node.value):
                    token_names.add(target.id)
                if target.id in {"token", "confirm_token"} and any(
                        _is_time_call(child) or _is_token_call(child)
                        for child in ast.walk(node.value)):
                    token_names.add(target.id)

    def volatile_time_key(key: str) -> bool:
        return key == "at" or key == "timestamp" or key.endswith("_at")

    def volatile_value(key: str, value: ast.AST | None) -> bool:
        if value is None:
            return False
        if _is_time_call(value) and volatile_time_key(key):
            return True
        if isinstance(value, ast.Name) and value.id in time_names \
                and volatile_time_key(key):
            return True
        if key in {"token", "confirm_token"}:
            return _is_token_call(value) or (isinstance(value, ast.Name)
                                             and value.id in token_names)
        return False

    found: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                name = _key_name(key)
                if name and volatile_value(name, value):
                    found.add(name)
        elif isinstance(node, ast.Call) and (
                (isinstance(node.func, ast.Name) and node.func.id == "dict")
                or (isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"update", "setdefault"})):
            for keyword in node.keywords:
                if keyword.arg and volatile_value(keyword.arg, keyword.value):
                    found.add(keyword.arg)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Subscript):
                    name = _key_name(target.slice)
                    if name and volatile_value(name, node.value):
                        found.add(name)
    return found


def volatile_from_ast(root: Path) -> dict[str, list[str]]:
    """供 install / --check-registry 重扫的易变键（按脚本名归并）。

    只包含真实生成点：时间调用写入的 ``at`` / ``*_at``，以及随机确认码
    ``token`` / ``confirm_token``。从输入透传的同名字段不算。
    """
    result: dict[str, set[str]] = {}
    for path in sorted((root / "scripts").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        keys: set[str] = set()
        functions = [n for n in ast.walk(tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for fn in functions:
            keys.update(_scan_function_volatile(fn))
        # HTML/文本报告直接把 datetime.now() 嵌入字符串，没有 JSON 字段可
        # 追踪；仍需登记逻辑字段 generated_at，供双路径对拍归一化。
        if path.stem == "render_report_html" and any(
                _is_time_call(node) for node in ast.walk(tree)
                if isinstance(node, ast.Call)):
            keys.add("generated_at")
        if keys:
            result[path.stem] = sorted(keys)
    return {k: v for k, v in result.items() if k in SEMANTICS}


def main(argv=None) -> int:
    import json
    import sys

    parser = argparse.ArgumentParser(description="生成/校验 wa A 层 registry 事实")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--write", action="store_true",
                        help="合并写入 wa/registry.yaml；install 不会自动调用")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    entries = scan(root)
    target = root / "wa" / "registry.yaml"
    if args.write:
        import yaml
        old_data: dict = {}
        if target.is_file():
            old_data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        old = {x["cmd"]: x for x in old_data.get("a_commands", [])}
        merged = []
        for generated in entries:
            # 人工语义（cwd/output/confirm/effect）以 SEMANTICS 为准；旧文件
            # 中额外的人工披露字段保留，AST 事实字段用新扫描结果替换。
            entry = dict(old.get(generated["cmd"], {}))
            entry.update(generated)
            merged.append(entry)
        # --write 只刷新 a_commands；其余顶层节（b_libraries/c_host_executed/
        # d_resources 等人工维护节）原样保留，不做有损重写。
        doc: dict = {"schema": "wa-registry/1"}
        for key, value in old_data.items():
            if key not in ("schema", "a_commands"):
                doc[key] = value
        doc["a_commands"] = merged
        target.write_text(
            yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=100),
            encoding="utf-8", newline="\n")
        print(f"written {target} ({len(merged)} commands)")
        return 0
    if args.check:
        from ..registry import load_registry
        committed = {x["cmd"]: x for x in load_registry(root)["a_commands"]}
        for generated in entries:
            current = committed.get(generated["cmd"], {})
            for field in ("script", "argv_contract", "subcommands", "volatile_fields"):
                if sorted(current.get(field) or []) != sorted(generated[field] or []):
                    print(f"registry drift: {generated['cmd']}:{field}", file=sys.stderr)
                    return 1
        return 0
    print(json.dumps({"a_commands": entries}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
