#!/usr/bin/env python3
"""state_matrix.py — 状态组合矩阵展开与未覆盖格点追踪。

为什么需要它：手工列的用例只会覆盖"想到的组合"。角色 × 状态 × 数据条件这类三维
组合，人脑列到第 8 条就开始重复，而状态机规避、跨状态数据残留、越权后的状态不一致
恰好都藏在没列出来的那些格点里。

做法是机械的：按维度做笛卡尔积，每个格点给一个稳定 ID，执行后把没覆盖的点摊出来。
不要求全覆盖（组合爆炸时该排优先级），但**未覆盖格点必须显式存在**——"没列出来"
和"列了但没测"在报告里必须长得不一样。

用法：
    python scripts/state_matrix.py --input matrix.json
    python scripts/state_matrix.py --input matrix.json --emit-json out.json --emit-csv out.csv
    python scripts/state_matrix.py --input matrix.json --execution ledger-summary.json
    python scripts/state_matrix.py --input matrix.json --enforce   # 有未覆盖格点时 rc=2

`--execution` 只核对显式 executed_evidence 的 case/attempt 是否在正式 summary 的
完成名单中；不会自动发现映射、重算证据或把 case 级 PASS 摊到全部格点。

输入：
    {
      "dimensions": {"role": ["owner", "editor"], "state": ["draft", "published"],
                     "data": ["empty", "max"]},
      "executed": ["MAT-1a2b3c4d", ...],
      "executed_evidence": [
        {"cell": "MAT-...", "case_id": "TC-01", "attempt_id": "ATT-..."}
      ],
      "exclude": [{"cell": "MAT-...", "reason": "该角色无此数据入口"}]
    }
"""

import argparse
import csv
import hashlib
import itertools
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import amendment_class as _AMD

MAX_CELLS = 2000
AGENT_APPROVERS = {"agent", "assistant", "bot", "system", "ai", "expert",
                   "executor", "砺衡", "助手", "智能体"}


def cell_id(dimension_names, values):
    """稳定 ID：同一组取值永远得到同一 ID，跨轮次可比。"""
    payload = "|".join(f"{name}={value}" for name, value in zip(dimension_names, values))
    return "MAT-" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:8]


def expand(dimensions):
    if not isinstance(dimensions, dict) or not dimensions:
        raise ValueError("dimensions 必须为非空对象 {维度: [取值...]}")
    names = sorted(dimensions)
    axes = []
    for name in names:
        values = dimensions[name]
        if not isinstance(values, list) or not values:
            raise ValueError(f"dimensions.{name}: 必须为非空数组")
        cleaned = []
        for value in values:
            text = str(value).strip()
            if not text:
                raise ValueError(f"dimensions.{name}: 取值不能为空")
            if text in cleaned:
                raise ValueError(f"dimensions.{name}: 取值重复 {text}")
            cleaned.append(text)
        axes.append(cleaned)
    total = 1
    for axis in axes:
        total *= len(axis)
    if total > MAX_CELLS:
        raise ValueError(f"组合数 {total} 超过上限 {MAX_CELLS}：先按风险裁剪维度再展开，"
                         "不要一次铺满（铺满等于没优先级）")
    cells = []
    for combo in itertools.product(*axes):
        cells.append({"cell_id": cell_id(names, combo),
                      "values": dict(zip(names, combo))})
    return names, cells


def _evidence_key(row):
    if not isinstance(row, dict):
        return json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)
    return "|".join(str(row.get(key) or "").strip()
                    for key in ("cell", "case_id", "attempt_id"))


def _verify_executed_evidence(raw_rows, known, executed, execution):
    """核对显式 cell→case/attempt 映射。

    只消费正式 ledger summary 的 pass_fail_attempt_ids；不重算证据文件或统计。
    返回按 cell 分组的证据、issues 和全局问题。未知/非法映射不影响自报 covered，
    但不得标 ledger_verified。
    """
    raw_rows = [] if raw_rows is None else raw_rows
    if not isinstance(raw_rows, list):
        return {}, [{"reason": "executed_evidence_not_array",
                     "message": "executed_evidence 必须为数组"}], [], False
    outcomes = execution.get("outcomes") if isinstance(execution, dict) else None
    summary_usable = isinstance(execution, dict) and isinstance(outcomes, dict)
    incompatible = isinstance(execution, dict) and execution.get("compatible") is False
    by_cell, issues = {}, []
    seen = set()
    for index, row in enumerate(raw_rows):
        key = _evidence_key(row)
        if key in seen:
            continue
        seen.add(key)
        issue = None
        cell_id = case_id = attempt_id = ""
        if not isinstance(row, dict):
            issue = {"index": index, "reason": "evidence_entry_not_object"}
            cell_id = ""
        else:
            cell_id = str(row.get("cell") or row.get("cell_id") or "").strip()
            case_id = str(row.get("case_id") or "").strip()
            attempt_id = str(row.get("attempt_id") or "").strip()
            if not cell_id or not case_id or not attempt_id:
                issue = {"index": index, "cell": cell_id or None,
                         "reason": "evidence_missing_cell_case_or_attempt"}
            elif cell_id not in known:
                issue = {"index": index, "cell": cell_id, "case_id": case_id,
                         "attempt_id": attempt_id, "reason": "evidence_cell_unknown"}
            elif cell_id not in executed:
                issue = {"index": index, "cell": cell_id, "case_id": case_id,
                         "attempt_id": attempt_id, "reason": "evidence_cell_not_in_executed"}
            elif incompatible:
                issue = {"index": index, "cell": cell_id, "case_id": case_id,
                         "attempt_id": attempt_id,
                         "reason": "execution_summary_incompatible"}
            elif not summary_usable:
                issue = {"index": index, "cell": cell_id, "case_id": case_id,
                         "attempt_id": attempt_id,
                         "reason": "execution_summary_outcomes_missing"}
            else:
                outcome = outcomes.get(case_id)
                attempts = outcome.get("pass_fail_attempt_ids") if isinstance(outcome, dict) else None
                if not isinstance(attempts, list) or attempt_id not in attempts:
                    issue = {"index": index, "cell": cell_id, "case_id": case_id,
                             "attempt_id": attempt_id,
                             "reason": "attempt_not_in_pass_fail_outcomes"}
        row_dict = row if isinstance(row, dict) else {}
        outcome = outcomes.get(case_id) if isinstance(outcomes, dict) else None
        result_by_attempt = outcome.get("attempt_results") if isinstance(outcome, dict) else None
        attempt_result = None
        if issue is None and isinstance(result_by_attempt, dict):
            attempt_result = result_by_attempt.get(attempt_id)
        evidence = {
            "cell": cell_id, "case_id": str(row_dict.get("case_id") or "").strip(),
            "attempt_id": str(row_dict.get("attempt_id") or "").strip(),
            "valid": issue is None,
            # 旧 summary 只有 case 级最新状态时，不把它误写成历史 attempt 的结果。
            "result": attempt_result,
            "result_status": "attempt_specific" if attempt_result else "unavailable_in_summary",
        }
        if issue:
            evidence.update({"valid": False, "reason": issue["reason"]})
            issues.append(issue)
        if cell_id:
            by_cell.setdefault(cell_id, []).append(evidence)
    return by_cell, issues, [], summary_usable and not incompatible


def analyse(payload, execution=None):
    if not isinstance(payload, dict):
        raise ValueError("输入必须为对象")
    names, cells = expand(payload.get("dimensions") or {})
    executed = {str(value).strip() for value in (payload.get("executed") or [])}
    excludes, pending_excludes = {}, {}
    raw_excludes = {}
    for item in payload.get("exclude") or []:
        if not isinstance(item, dict):
            raise ValueError("exclude 条目必须为对象")
        ident = str(item.get("cell") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not ident or not reason:
            raise ValueError("exclude 条目必须同时有 cell 与 reason")
        raw_excludes.setdefault(ident, []).append(item)

    for ident, items in raw_excludes.items():
        valid = []
        for item in items:
            approved_by = str(item.get("approved_by") or "").strip()
            if (approved_by and approved_by.lower() not in AGENT_APPROVERS
                    and _AMD.explicit_approval(item)):
                valid.append(item)
        # 同一格点出现冲突记录时不得让后写的批准覆盖先前异议：整组保持待确认。
        if len(valid) == len(items):
            first = valid[0]
            excludes[ident] = {
                "reason": str(first.get("reason") or "").strip(),
                "approved_by": str(first.get("approved_by") or "").strip(),
                "approval_ref": str(first.get("approval_ref") or "").strip() or None,
                "approval_status": "approved",
                "approval_history": valid,
            }
        else:
            first = items[0]
            approved_by = str(first.get("approved_by") or "").strip()
            if len(items) > 1 and valid:
                pending_reason = ("duplicate_exclusion_conflict: 同一格点同时存在"
                                  "已批准与未批准/Agent 自批记录，须人工核对后去重")
            elif not approved_by:
                pending_reason = "缺少非 Agent 的 approved_by 与显式批准状态"
            elif approved_by.lower() in AGENT_APPROVERS:
                pending_reason = "Agent 不得自行批准不适用"
            else:
                pending_reason = "approved_by 不是批准证据；须显式 approved=true/approval_status=approved"
            pending_excludes[ident] = {
                "reason": str(first.get("reason") or "").strip(),
                "approved_by": approved_by or None,
                "approval_ref": str(first.get("approval_ref") or "").strip() or None,
                "approval_status": first.get("approval_status"),
                "pending_reason": pending_reason,
                "records": items,
            }

    known = {cell["cell_id"] for cell in cells}
    evidence_by_cell, evidence_issues, _, summary_usable = _verify_executed_evidence(
        payload.get("executed_evidence"), known, executed, execution)
    all_exclusions = set(excludes) | set(pending_excludes)
    unknown_executed = sorted(executed - known - all_exclusions)
    unknown_excludes = sorted(all_exclusions - known)

    covered, uncovered, excluded, pending_excluded = [], [], [], []
    for cell in cells:
        bucket = {"cell_id": cell["cell_id"], "values": cell["values"]}
        if cell["cell_id"] in executed:
            evidence_rows = evidence_by_cell.get(cell["cell_id"], [])
            verified = bool(evidence_rows) and all(row.get("valid") for row in evidence_rows)
            covered.append({**bucket, "ledger_verified": verified,
                            "evidence": evidence_rows})
        elif cell["cell_id"] in excludes:
            excluded.append({**bucket, **excludes[cell["cell_id"]]})
        elif cell["cell_id"] in pending_excludes:
            row = {**bucket, **pending_excludes[cell["cell_id"]]}
            pending_excluded.append(row)
            # 待确认豁免仍留在未覆盖集合，防止缺口视图直接记 not_applicable。
            uncovered.append({**bucket, "exclusion_pending": True})
        else:
            uncovered.append(bucket)

    # 每个维度的每个取值至少要在一个已覆盖或已豁免的格点里出现，
    # 否则"这个角色整体没测"会被总体覆盖率掩盖掉。
    value_gaps = []
    for name in names:
        for value in (payload["dimensions"][name]):
            text = str(value).strip()
            seen = any(cell["values"][name] == text for cell in covered + excluded)
            if not seen:
                value_gaps.append({"dimension": name, "value": text})

    total = len(cells)
    rate = round(len(covered) / total, 4) if total else None
    gaps = []
    if uncovered:
        gaps.append({"code": "cells_uncovered",
                     "message": f"{len(uncovered)}/{total} 个格点未执行且未豁免："
                                + "、".join(c["cell_id"] for c in uncovered[:6])})
    if value_gaps:
        detail = "、".join(f"{g['dimension']}={g['value']}" for g in value_gaps[:6])
        gaps.append({"code": "value_never_exercised",
                     "message": f"以下取值一次都没出现在已覆盖/已豁免的格点里：{detail}"})
    if unknown_executed:
        gaps.append({"code": "executed_cell_unknown",
                     "message": f"executed 里有不存在的格点 ID：{unknown_executed[:5]}"})
    if unknown_excludes:
        gaps.append({"code": "exclude_cell_unknown",
                     "message": f"exclude 里有不存在的格点 ID：{unknown_excludes[:5]}"})
    if pending_excluded:
        gaps.append({"code": "exclusion_approval_missing",
                     "message": f"{len(pending_excluded)} 个排除项缺少有效人工批准，"
                                "仍按未覆盖/待确认披露，不得直接记 not_applicable："
                                + "、".join(c["cell_id"] for c in pending_excluded[:6])})
    if total and not covered:
        gaps.append({"code": "no_executed_cells",
                     "message": "没有任何自报已执行格点；即使其余格点均已批准排除，"
                                "也只能说明组合范围被排除，不能据此判定实测通过"})
    if evidence_issues:
        gaps.append({"code": "executed_evidence_invalid",
                     "message": f"{len(evidence_issues)} 条格点执行证据无法与正式 ledger summary "
                                "的 case/attempt 完成名单对应；相关格点仍只算自报执行，"
                                "不得声称台账已验证",
                     "issues": evidence_issues})
    if isinstance(execution, dict) and execution.get("compatible") is False:
        gaps.append({"code": "execution_summary_incompatible",
                     "message": "execution summary 的 scorer/题目或身份不可比/不兼容；"
                                "不能用于格点执行证据核验"})

    verified_cells = [cell["cell_id"] for cell in covered if cell["ledger_verified"]]
    unverified_cells = [cell["cell_id"] for cell in covered if not cell["ledger_verified"]]
    has_any_evidence = bool(payload.get("executed_evidence"))
    if has_any_evidence and execution is not None:
        basis = ("mixed_self_report_and_explicit_ledger_evidence"
                 if verified_cells else "self_reported_executed_ids_evidence_unverified")
    else:
        basis = "self_reported_executed_ids_not_ledger_verified"

    result = {
        "dimensions": names,
        "total_cells": total,
        "covered": len(covered),
        "excluded": len(excluded),
        "pending_exclusions": pending_excluded,
        "uncovered": len(uncovered),
        "coverage_rate": rate,
        "coverage_basis": basis,
        "evidence_reverified": False,
        "evidence_boundary": ("只消费 ledger-summary.outcomes 的有效 PASS/FAIL attempt 名单；"
                              "未重算事件链、证据文件哈希、断言或 summary 统计"),
        "ledger_summary_usable": summary_usable,
        "ledger_verified_cells": verified_cells,
        "ledger_unverified_cells": unverified_cells,
        "evidence_issues": evidence_issues,
        "covered_cells": covered,
        "uncovered_cells": uncovered,
        "excluded_cells": excluded,
        "value_gaps": value_gaps,
        "gaps": gaps,
        "verdict_ceiling": "待核实" if gaps else "通过",
        "scope": "只判状态组合的覆盖，不判每个格点的实测结论；未覆盖格点必须进报告",
    }
    transitions = payload.get("transitions")
    if transitions is not None:
        if not isinstance(transitions, list):
            raise ValueError("transitions 必须为数组")
        candidates = []
        for index, item in enumerate(transitions):
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError(f"transitions[{index}] 必须为 [from, to]")
            source, target = str(item[0]).strip(), str(item[1]).strip()
            if not source or not target or source == target:
                raise ValueError(f"transitions[{index}] 的 from/to 不能为空且不能相同")
            candidates.append({"from": source, "to": target})
        result["transition_candidates"] = candidates
    return result


def payload_from_attack_surface(surface):
    """把 attack-surface.json 的 status_words 段转成状态矩阵输入。

    状态词是页面观察到的候选状态，不是需求确认的状态机；迁移对只声明"该测的方向"，
    不声明"允许迁移"，实测结论仍以需求的状态迁移表为准。
    """
    if not isinstance(surface, dict):
        raise ValueError("attack-surface 必须为对象")
    words = surface.get("status_words")
    if not isinstance(words, list):
        raise ValueError("attack-surface.status_words 必须为数组")
    values = []
    for item in words:
        word = item.get("word") if isinstance(item, dict) else item
        text = str(word or "").strip()
        if text and text not in values:
            values.append(text)
    if not values:
        raise ValueError("attack-surface.status_words 为空：无法生成状态迁移候选")
    transitions = [[source, target] for source in values for target in values if source != target]
    return {"dimensions": {"state": values}, "transitions": transitions}


def _emit_csv(result, path):
    fields = ["cell_id", "status", "values", "reason"]
    with Path(path).open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for cell in result["covered_cells"]:
            writer.writerow({"cell_id": cell["cell_id"], "status": "covered",
                             "values": json.dumps(cell["values"], ensure_ascii=False)})
        for cell in result["uncovered_cells"]:
            writer.writerow({"cell_id": cell["cell_id"], "status": "uncovered",
                             "values": json.dumps(cell["values"], ensure_ascii=False)})
        for cell in result["excluded_cells"]:
            writer.writerow({"cell_id": cell["cell_id"], "status": "excluded",
                             "values": json.dumps(cell["values"], ensure_ascii=False),
                             "reason": cell["reason"]})


def main(argv=None):
    parser = argparse.ArgumentParser(description="状态组合矩阵展开与覆盖追踪")
    parser.add_argument("--input")
    parser.add_argument("--attack-surface",
                        help="可选：browser_observer 产出的 attack-surface.json，从 status_words 生成状态迁移候选")
    parser.add_argument("--execution",
                        help="可选：execution_ledger.py summary 路径，用于核对 executed_evidence 的 case/attempt")
    parser.add_argument("--emit-json")
    parser.add_argument("--emit-csv")
    parser.add_argument("--enforce", action="store_true",
                        help="存在未覆盖格点时以退出码 2 结束")
    args = parser.parse_args(argv)
    if args.attack_surface:
        if args.input:
            parser.error("--attack-surface 与 --input 不能同时使用")
        surface = json.loads(Path(args.attack_surface).read_text(encoding="utf-8-sig"))
        payload = payload_from_attack_surface(surface)
    else:
        if not args.input:
            parser.error("缺少 --input（或改用 --attack-surface）")
        payload = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    execution = None
    if args.execution:
        execution = json.loads(Path(args.execution).read_text(encoding="utf-8-sig"))
    result = analyse(payload, execution=execution)
    if args.emit_json:
        Path(args.emit_json).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    if args.emit_csv:
        _emit_csv(result, args.emit_csv)
    print(json.dumps({k: v for k, v in result.items()
                      if k not in ("covered_cells", "excluded_cells")},
                     ensure_ascii=False, indent=2))
    if args.enforce and result["gaps"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
