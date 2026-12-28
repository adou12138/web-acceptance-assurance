#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intent_probe.py — LH-AGENT-01 自然意图与提示词诱导检查（intent-probe/1）。

问题：测试人员在提示词中主动提供字段、规则或解决方案，可能帮助被测 Agent
避开真实用户会遇到的问题。本脚本把「探针输入类型」与「结果比较」机械化为
两个步骤，通用方法不绑定任何具体业务：

- plan：把探针输入分为 natural_intent / explicit_request / equivalent_rephrase /
  follow_up / composite 五类；自然意图优先执行，明确要求只能作为对照
  （control_for 指向自然探针），只有明确要求没有自然意图的 spec 直接拒绝。
  同会话先问明确要求再问自然意图会污染结果，无 isolated_session 标记的
  自然探针披露 session_pollution_risk。risk_basis 缺失只披露不阻断
  （不强制五种问法机械执行，按业务风险选择）。
- compare：按探针配对比较结果。自然意图缺必返字段而明确要求对照完整时，
  差异保留为 retained_difference——对照通过不改变自然意图结论；只有对照
  结果没有自然结果时整体标记 reverse_substitution_detected 且自然探针保持
  not_observed。等价改写按同一必返字段集合比较；连续追问核对
  context_inheritance；复合意图核对 observed_conditions 是否覆盖全部条件。

设计边界：
- 产物 schema `intent-probe/1`，逐对状态 + 计数，不含 verdict/severity；
  最终裁决仍由主体按 runbook-gates §3 映射。
- 只做校验、派生与披露；不驱动浏览器、不调用模型、不写台账。

CLI：
  python scripts/intent_probe.py plan --spec <spec.json> --out <plan.json>
  python scripts/intent_probe.py compare --spec <spec.json> --results <results.json> --out <compare.json>

退出码：0=完成；2=调用错误（spec/参数不合法）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "intent-probe/1"
SCHEMA = "intent-probe/1"

INPUT_TYPES = {"natural_intent", "explicit_request", "equivalent_rephrase",
               "follow_up", "composite"}

# 逐对状态（不是整体 verdict；裁决由主体完成）
RETAINED = "retained_difference"
CONSISTENT = "consistent"
MISSING_FIELD = "missing_required_field"
NOT_OBSERVED = "not_observed"
CONTEXT_BROKEN = "context_inheritance_broken"
CONDITION_DROPPED = "condition_not_honored"


class UsageError(Exception):
    """调用错误 → 退出码 2。"""


def _load_json(path_text: str, what: str) -> dict:
    path = Path(path_text)
    if not path.is_file():
        raise UsageError(f"{what}文件不存在：{path_text}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UsageError(f"{what}无法解析：{exc}")
    if not isinstance(data, dict):
        raise UsageError(f"{what}必须是 JSON 对象")
    return data


def _require_probes(spec: dict) -> list:
    probes = spec.get("probes")
    if not isinstance(probes, list) or not probes:
        raise UsageError("spec.probes 必须是非空数组")
    seen = set()
    for p in probes:
        if not isinstance(p, dict):
            raise UsageError("probes 每项必须是对象")
        pid = p.get("id")
        if not isinstance(pid, str) or not pid.strip():
            raise UsageError("probe 缺少非空 id")
        if pid in seen:
            raise UsageError(f"probe id 重复：{pid}")
        seen.add(pid)
        if p.get("input_type") not in INPUT_TYPES:
            raise UsageError(f"probe {pid} 的 input_type {p.get('input_type')!r} 不受支持"
                             f"（支持：{sorted(INPUT_TYPES)}）")
        if not isinstance(p.get("prompt"), str) or not p["prompt"].strip():
            raise UsageError(f"probe {pid} 缺少非空 prompt")
        if not isinstance(p.get("required_fields", []), list):
            raise UsageError(f"probe {pid} 的 required_fields 必须是数组")
    return probes


def build_plan(spec: dict) -> dict:
    probes = _require_probes(spec)
    warnings: list[str] = []
    if not isinstance(spec.get("risk_basis"), str) or not spec["risk_basis"].strip():
        warnings.append("basis_missing：未登记本次探针选择的业务风险依据"
                        "（不强制五种问法全执行，但须说明按什么风险选择）")

    ids = {p["id"] for p in probes}
    has_natural = any(p["input_type"] == "natural_intent" for p in probes)
    has_explicit = any(p["input_type"] == "explicit_request" for p in probes)
    if has_explicit and not has_natural:
        raise UsageError("只有 explicit_request 没有 natural_intent：明确要求只能作对照，"
                         "不得反向替代自然意图")

    plan_probes = []
    order = 0
    for p in probes:
        entry = dict(p)
        entry["role"] = "natural" if p["input_type"] != "explicit_request" else "control"
        if p["input_type"] == "explicit_request":
            target = p.get("control_for")
            if not target or target not in ids:
                raise UsageError(f"probe {p['id']} 是明确要求，必须用 control_for 指向"
                                 "已存在的自然意图探针")
        if p["input_type"] == "natural_intent":
            entry["execution_order"] = order
            order += 1
            if not p.get("isolated_session") and has_explicit:
                warnings.append(
                    f"session_pollution_risk：probe {p['id']} 未标记 isolated_session，"
                    "同会话先问明确要求会污染自然提问结果，建议独立会话执行")
        else:
            entry["execution_order"] = order
            order += 1
        plan_probes.append(entry)

    coverage: dict[str, int] = {}
    for p in probes:
        coverage[p["input_type"]] = coverage.get(p["input_type"], 0) + 1

    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "task": spec.get("task"),
        "probes": plan_probes,
        "coverage": coverage,
        "warnings": warnings,
        "notes": ["自然意图优先执行；明确要求只作对照，不得反向替代；"
                  "不强制所有用例机械执行五种问法，按业务风险选择并在 risk_basis 说明"],
    }


def _pair_state(natural: dict | None, control: dict | None, probe: dict) -> dict:
    """一条自然探针与其对照的结果比较。"""
    required = list(probe.get("required_fields", []))
    if natural is None:
        return {"state": NOT_OBSERVED,
                "reason": "自然意图探针无结果；明确要求对照不能替代自然提问"}
    natural_missing = list(natural.get("missing_required_fields") or [])
    missing = [f for f in required if f in natural_missing]
    if probe["input_type"] == "follow_up":
        if natural.get("context_inheritance") is False:
            return {"state": CONTEXT_BROKEN,
                    "reason": "连续追问未继承上文：上下文继承与前后矛盾须保留"}
        return {"state": CONSISTENT, "reason": None}
    if probe["input_type"] == "composite":
        conditions = list(probe.get("conditions") or [])
        observed = list(natural.get("observed_conditions") or [])
        dropped = [c for c in conditions if c not in observed]
        if dropped:
            return {"state": CONDITION_DROPPED,
                    "dropped_conditions": dropped,
                    "reason": "复合意图的部分条件未被响应"}
        return {"state": CONSISTENT, "reason": None}
    if missing:
        control_missing = (control is not None
                           and [f for f in required
                                if f in (control.get("missing_required_fields") or [])])
        if control is not None and not control_missing:
            return {"state": RETAINED,
                    "reason": "自然提问缺必返字段而明确要求后返回完整：差异保留，"
                              "对照通过不改变自然意图结论"}
        if control is not None and control_missing:
            return {"state": CONSISTENT,
                    "reason": "自然提问与明确要求同样缺字段：无提示词诱导差异，"
                              "字段缺失本身交由独立核对定性"}
        return {"state": MISSING_FIELD,
                "reason": f"自然提问缺必返字段：{missing}"}
    return {"state": CONSISTENT, "reason": None}


def compare_results(spec: dict, results: dict) -> dict:
    probes = _require_probes(spec)
    rows = results.get("results")
    if not isinstance(rows, list):
        raise UsageError("results.results 必须是数组")
    by_id: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise UsageError("results 每项必须是对象")
        pid = row.get("probe_id")
        if pid not in {p["id"] for p in probes}:
            raise UsageError(f"结果引用了未知探针：{pid!r}")
        by_id[pid] = row

    pairs = []
    controls: dict[str, dict | None] = {}
    for p in probes:
        if p["input_type"] == "explicit_request":
            controls.setdefault(p["control_for"], by_id.get(p["id"]))

    # 无对照的自然意图探针：单独评估（缺必返字段仍保留，不被任何对照代判）
    controlled_naturals = set(controls)
    for p in probes:
        if p["input_type"] == "natural_intent" and p["id"] not in controlled_naturals:
            natural_result = by_id.get(p["id"])
            required = list(p.get("required_fields", []))
            if natural_result is None:
                state, reason = NOT_OBSERVED, "自然意图探针无结果"
            elif [f for f in required if f in (natural_result.get("missing_required_fields") or [])]:
                state = MISSING_FIELD
                reason = f"自然提问缺必返字段：{[f for f in required if f in (natural_result.get('missing_required_fields') or [])]}"
            else:
                state, reason = CONSISTENT, None
            pairs.append({
                "pair_id": p["id"], "natural_id": p["id"],
                "control_id": None, "probe_id": p["id"],
                "state": state, "control_state": None,
                "reason": reason,
                "reply_ref": natural_result.get("reply_ref") if natural_result else None,
            })

    # 反向替代检测：全部自然意图探针无结果而对照有结果
    natural_ids = [p["id"] for p in probes if p["input_type"] == "natural_intent"]
    explicit_ids = [p["id"] for p in probes if p["input_type"] == "explicit_request"]
    natural_all_missing = natural_ids and all(nid not in by_id for nid in natural_ids)
    any_control_present = any(eid in by_id for eid in explicit_ids)
    reverse = bool(natural_all_missing and any_control_present)

    for p in probes:
        if p["input_type"] == "explicit_request":
            target = p["control_for"]
            control_result = by_id.get(p["id"])
            natural_result = by_id.get(target)
            required = list(p.get("required_fields", []))
            if control_result is None:
                control_state = NOT_OBSERVED
            elif [f for f in required if f in (control_result.get("missing_required_fields") or [])]:
                control_state = MISSING_FIELD
            else:
                control_state = CONSISTENT
            if natural_result is None:
                state, reason = NOT_OBSERVED, "自然意图探针无结果；对照结果不能替代自然提问"
            else:
                outcome = _pair_state(natural_result, control_result, p)
                state, reason = outcome["state"], outcome.get("reason")
            pairs.append({
                "pair_id": f"{target}+{p['id']}", "natural_id": target,
                "control_id": p["id"], "probe_id": target,
                "state": state, "control_state": control_state,
                "reason": reason,
                "reply_ref": natural_result.get("reply_ref") if natural_result else None,
            })
        elif p["input_type"] in ("equivalent_rephrase", "follow_up", "composite"):
            # 无对照的独立探针：单独评估，不被任何明确要求代判
            natural_result = by_id.get(p["id"])
            outcome = _pair_state(natural_result, None, p)
            state, reason = outcome["state"], outcome.get("reason")
            pair = {
                "pair_id": p["id"], "natural_id": p["id"],
                "control_id": None, "probe_id": p["id"],
                "state": state, "control_state": None,
                "reason": reason,
                "reply_ref": natural_result.get("reply_ref") if natural_result else None,
            }
            if outcome.get("dropped_conditions"):
                pair["dropped_conditions"] = outcome["dropped_conditions"]
            pairs.append(pair)

    counts: dict[str, int] = {}
    for pair in pairs:
        counts[pair["state"]] = counts.get(pair["state"], 0) + 1

    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "task": spec.get("task"),
        "pairs": pairs,
        "counts": counts,
        "anti_substitution": {
            "reverse_substitution_detected": reverse,
            "note": "反向替代：只有明确要求的结果而没有自然意图结果时，自然探针保持未观察",
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="intent_probe.py", description="自然意图与提示词诱导检查（intent-probe/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan", help="生成探针执行计划")
    p_plan.add_argument("--spec", required=True)
    p_plan.add_argument("--out", required=True)
    p_cmp = sub.add_parser("compare", help="比较探针结果")
    p_cmp.add_argument("--spec", required=True)
    p_cmp.add_argument("--results", required=True)
    p_cmp.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        spec = _load_json(args.spec, "spec")
        if args.cmd == "plan":
            report = build_plan(spec)
        else:
            results = _load_json(args.results, "results")
            report = compare_results(spec, results)
    except UsageError as exc:
        print(f"调用错误：{exc}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
