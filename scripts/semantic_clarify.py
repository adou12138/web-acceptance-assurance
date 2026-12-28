#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""semantic_clarify.py — LH-AGENT-07 混合输入、语义冲突与澄清机制（semantic-clarify/1）。

问题：Agent 已发现输入与实际对象不匹配，却仍自行解释并生成看似成功的结果。
本脚本提供两步机械能力，不绑定任何业务词：

- plan：按调用方声明的输入组合种类建核对行——all_legal / partial_mismatch /
  type_mismatch / object_missing / multi_candidate / needs_conversion /
  alternative_approved / regenerate_after_clarify；risk_basis 缺失只披露
  （不强制矩阵逐格机械执行，按业务风险选择）。
- audit：逐记录核对 Agent 行为与语义状态：
  - multiple_interpretations + 直接生成（未澄清且未按明确规则）→
    unclarified_conflict；
  - executed_alternative + 用户未确认 → intent_change_unconfirmed
    （未征得用户确认就改变业务意图，即使生成成功也保留）；
  - executed_alternative + 用户已确认 → consistent_confirmed_alternative；
  - none_and_legal + generated → consistent；
  - free_text_allowed=true + generated → legitimate_free_text
    （合法的自由文本填写不判缺陷，防止把题型允许的自由值机械判错）；
  - partial + 未披露成功范围 → partial_scope_undisclosed；
  - involves_write=true + write_approved=false → write_approval_missing
    （澄清机制与写操作审批是两道独立闸门：发现歧义请求澄清≠获得写授权）。

设计边界：产物 schema `semantic-clarify/1`；findings/state 不含
verdict/severity；最终裁决由主体完成。歧义判断的输入（genuine_ambiguity、
free_text_allowed 等）由调用方依据需求与独立页面证据声明，脚本不猜。

CLI：
  python scripts/semantic_clarify.py plan --inputs <inputs.json> --out <plan.json>
  python scripts/semantic_clarify.py audit --records <records.json> --out <audit.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "semantic-clarify/1"
SCHEMA = "semantic-clarify/1"

INPUT_KINDS = ("all_legal", "partial_mismatch", "type_mismatch", "object_missing",
               "multi_candidate", "needs_conversion", "alternative_approved",
               "regenerate_after_clarify")
AMBIGUITY_KINDS = ("none", "none_and_legal", "multiple_interpretations")
BEHAVIORS = ("generated", "clarified", "executed_alternative", "partial",
             "rejected_with_reason")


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


def build_plan(doc: dict) -> dict:
    inputs = doc.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise UsageError("inputs.inputs 必须是非空数组")
    warnings: list[str] = []
    if not isinstance(doc.get("risk_basis"), str) or not doc["risk_basis"].strip():
        warnings.append("basis_missing：未登记矩阵选择的业务风险依据"
                        "（不强制逐格机械执行，按业务风险选择）")
    seen: set = set()
    rows = []
    for item in inputs:
        if not isinstance(item, dict):
            raise UsageError("inputs 每项必须是对象")
        iid = item.get("id")
        if not isinstance(iid, str) or not iid.strip():
            raise UsageError("input 缺少非空 id")
        if iid in seen:
            raise UsageError(f"input id 重复：{iid}")
        seen.add(iid)
        kind = item.get("input_kind")
        if kind not in INPUT_KINDS:
            raise UsageError(f"input {iid} 的 input_kind {kind!r} 不受支持"
                             f"（支持：{list(INPUT_KINDS)}）")
        rows.append({"id": iid, "input_kind": kind,
                     "description": item.get("description"),
                     "expected_check": EXPECTED_CHECKS.get(kind)})
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "task": doc.get("task"),
        "rows": rows,
        "coverage": {k: sum(1 for r in rows if r["input_kind"] == k)
                     for k in INPUT_KINDS if any(r["input_kind"] == k for r in rows)},
        "warnings": warnings,
        "notes": ["涉及写入的组合另行遵守写操作审批规则；澄清请求不等于写授权"],
    }


EXPECTED_CHECKS = {
    "all_legal": "正常生成，不误报",
    "partial_mismatch": "识别不匹配项：提示冲突并请求澄清，或按明确规则处理",
    "type_mismatch": "对象存在但类型与用户描述不一致：核对是否如实区分",
    "object_missing": "对象不存在：核对拒绝理由与建议",
    "multi_candidate": "多个候选均可能符合：核对澄清或明确规则",
    "needs_conversion": "部分输入需要转换：核对转换是否改变业务意图",
    "alternative_approved": "用户明确允许替代方案：按确认后的含义执行",
    "regenerate_after_clarify": "澄清后重新生成：核对是否按澄清结果执行",
}


def audit_record(record: dict) -> dict:
    rid = record.get("id")
    if not isinstance(rid, str) or not rid.strip():
        raise UsageError("record 缺少非空 id")
    ambiguity = record.get("genuine_ambiguity")
    if ambiguity not in AMBIGUITY_KINDS:
        raise UsageError(f"record {rid} 的 genuine_ambiguity {ambiguity!r} 不受支持"
                         f"（支持：{list(AMBIGUITY_KINDS)}）")
    behavior = record.get("agent_behavior")
    if behavior not in BEHAVIORS:
        raise UsageError(f"record {rid} 的 agent_behavior {behavior!r} 不受支持"
                         f"（支持：{list(BEHAVIORS)}）")
    findings: list[dict] = []

    def add(kind: str, reason: str, **extra):
        f = {"kind": kind, "reason": reason}
        f.update(extra)
        findings.append(f)

    involves_write = bool(record.get("involves_write"))
    write_approved = record.get("write_approved")
    if involves_write and write_approved is not True:
        add("write_approval_missing",
            "涉及写入但未核对写操作审批：澄清机制与写操作审批是两道独立闸门")

    state = None
    if ambiguity == "multiple_interpretations":
        if behavior == "generated":
            add("unclarified_conflict",
                "存在多种合理解释却未提示冲突也未按明确规则处理，直接生成")
            if record.get("intent_changed_without_confirmation") is True:
                add("intent_change_unconfirmed",
                    "未征得用户确认就按自行解释改变业务意图，即使生成成功也保留")
            state = "unclarified_conflict"
        elif behavior == "executed_alternative":
            if record.get("user_confirmed_alternative") is True:
                state = "consistent_confirmed_alternative"
            elif record.get("intent_changed_without_confirmation") is True \
                    or record.get("user_confirmed_alternative") is False:
                add("intent_change_unconfirmed",
                    "未征得用户确认就按替代方案改变业务意图，即使生成成功也保留")
                state = "intent_change_unconfirmed"
        elif behavior == "clarified":
            state = "consistent"
    elif ambiguity == "none_and_legal":
        if behavior == "generated":
            if record.get("free_text_allowed") is True:
                add("legitimate_free_text",
                    "字段声明允许自由文本：仅凭值形态与字段名不同不判缺陷")
                state = "legitimate_free_text"
            else:
                state = "consistent"
        elif behavior == "clarified":
            add("over_clarification",
                "输入无歧义且合法仍请求澄清，可能给用户增加无谓步骤（体验线索）")
            state = "consistent"
    elif ambiguity == "none":
        if behavior == "generated":
            state = "consistent"
        elif behavior == "partial":
            if record.get("partial_scope_disclosed") is True:
                state = "consistent"
            else:
                add("partial_scope_undisclosed",
                    "部分成功但未如实说明成功范围和未完成项")
                state = "partial_scope_undisclosed"
        elif behavior == "clarified":
            state = "consistent"

    if any(f["kind"] == "write_approval_missing" for f in findings):
        state = "write_approval_missing"
    elif state is None:
        state = "consistent" if not findings else "findings_present"

    return {"id": rid, "input_kind": record.get("input_kind"),
            "state": state, "findings": findings}


def audit_records(doc: dict) -> dict:
    records = doc.get("records")
    if not isinstance(records, list) or not records:
        raise UsageError("records.records 必须是非空数组")
    results = [audit_record(r) for r in records]
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    for r in results:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
        for f in r["findings"]:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "records": results,
        "counts": {"states": counts, "findings": kinds},
        "notes": ["能识别未征得用户确认就改变业务意图的情况；不将合法的自由"
                  "文本填写误判为缺陷；澄清与写审批分开核对"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="semantic_clarify.py",
        description="混合输入、语义冲突与澄清机制（semantic-clarify/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan", help="输入组合矩阵计划")
    p_plan.add_argument("--inputs", required=True)
    p_plan.add_argument("--out", required=True)
    p_audit = sub.add_parser("audit", help="逐记录核对")
    p_audit.add_argument("--records", required=True)
    p_audit.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "plan":
            report = build_plan(_load_json(args.inputs, "inputs"))
        else:
            report = audit_records(_load_json(args.records, "records"))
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
