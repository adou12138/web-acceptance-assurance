#!/usr/bin/env python3
"""阶段 5：旧版/新版独立能力评测对照（只算指标与结论，不替代人工复核与盲测执行）。

在同等题面、环境、授权、模型与评分口径下，对同一批已就绪样本比较：
需求义务召回、有效问题检出、误报率、任务遗漏率、未决候选率、重复操作率、人工介入。
独立盲测样本不足、盲测答案泄露、前后条件不一致或缺正常对照时，结论固定为
“尚未证明”（not_proven），不得用历史已知答案样本或回归测试替代。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline_freeze as bf  # noqa: E402

SCHEMA = "eval-compare/1"
TOOL_VERSION = "1.1"
CONDITION_KEYS = bf.CONDITION_KEYS
COUNTER_FIELDS = ("obligations_total", "obligations_missed", "valid_issues_total", "valid_issues_found",
                  "reported_issues", "false_positives", "tasks_total", "tasks_omitted",
                  "candidates_total", "candidates_unresolved", "duplicate_operations", "manual_interventions")
OPTIONAL_SAMPLE_FIELDS = ("auto_detected_issues", "unnecessary_manual_interventions", "verified_obligations",
                          "business_actions")
SCOPE_FIELDS = ("affected_objects", "affected_entries", "verified_scope")
SEVERE_LEVELS = {"critical", "high", "severe", "严重", "致命", "高"}
DEFECT_CAUSE_CHECKS = ("原版是否真实发现", "新旧环境是否等价", "新版是否存在发现机会", "是否由信息过滤造成",
                       "是否由批量操作覆盖现场造成", "是否因错误的数据复用造成", "是否因排序或停止机制造成",
                       "是否只是缺陷合并方式不同", "是否属于模型自然运行波动")
# 指标定义：合计口径相除；None 表示分母为 0（披露为不可计算，不当作 0）。
METRICS = ("obligation_recall", "valid_issue_detection", "false_positive_rate", "task_omission_rate",
           "candidate_unresolved_rate", "duplicate_operation_rate", "manual_interventions_per_sample")
HIGHER_BETTER = {"obligation_recall": True, "valid_issue_detection": True,
                 "false_positive_rate": False, "task_omission_rate": False,
                 "candidate_unresolved_rate": False, "duplicate_operation_rate": False,
                 "manual_interventions_per_sample": False}
ZH_CONCLUSION = {"improved": "提升", "not_improved": "未提升", "regressed": "退步", "not_proven": "尚未证明"}


def _text(value):
    return str(value).strip() if value is not None else ""


def _num(value, field, sample_id):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"样本 {sample_id} 的 {field} 必须是数字：{value!r}")
    if value < 0:
        raise ValueError(f"样本 {sample_id} 的 {field} 不能为负：{value!r}")
    return value


def _validate_run(run, label):
    if not isinstance(run, dict) or run.get("schema") != "eval-run/1":
        raise ValueError(f"{label} 不是 eval-run/1 运行记录")
    samples = run.get("samples")
    if not isinstance(samples, list) or not samples:
        raise ValueError(f"{label} 缺少样本结果")
    rows, problems = [], []
    for i, row in enumerate(samples):
        if not isinstance(row, dict):
            raise ValueError(f"{label}.samples[{i}] 必须是对象")
        sid = _text(row.get("sample_id"))
        if not sid:
            raise ValueError(f"{label}.samples[{i}] 缺少 sample_id")
        group = _text(row.get("group"))
        if group not in bf.GROUPS:
            raise ValueError(f"{label} 样本 {sid} 分组非法：{group}")
        if any(previous['sample_id'] == sid for previous in rows):
            problems.append(f'{label} 重复样本：{sid}')
            continue
        if group in ('blind', 'control') and row.get('answers_exposed') is not False:
            problems.append(f'{label} {sid} 未明确隔离答案')
        item = {"sample_id": sid, "group": group, "layer": _text(row.get("layer")) or None,
                "answers_exposed": row.get("answers_exposed") is True}
        for field in COUNTER_FIELDS:
            item[field] = _num(row.get(field), f"{label}.{sid}.{field}", sid)
        for left, right in (("obligations_missed", "obligations_total"), ("valid_issues_found", "valid_issues_total"),
                            ("false_positives", "reported_issues"), ("tasks_omitted", "tasks_total"),
                            ("candidates_unresolved", "candidates_total")):
            if item[left] > item[right]:
                problems.append(f"{label} 样本 {sid}：{left} 大于 {right}")
        for field in OPTIONAL_SAMPLE_FIELDS:
            value = row.get(field)
            if value is not None:
                try:
                    item[field] = _num(value, field, sid)
                except ValueError as exc:
                    problems.append(str(exc))
                    item[field] = None
            else:
                item[field] = None
        raw_defects = row.get("defects")
        parsed = []
        if raw_defects is not None:
            if not isinstance(raw_defects, list):
                problems.append(f"{label} 样本 {sid} 的 defects 必须是数组")
            else:
                for j, defect in enumerate(raw_defects):
                    if not isinstance(defect, dict) or not _text(defect.get("defect_id")):
                        problems.append(f"{label} 样本 {sid} defects[{j}] 缺少 defect_id")
                        continue
                    parsed_defect = {"defect_id": _text(defect.get("defect_id")),
                                     "severity": _text(defect.get("severity")).lower() or None}
                    for field in SCOPE_FIELDS:
                        raw_scope = defect.get(field)
                        if raw_scope is not None:
                            if not isinstance(raw_scope, list):
                                problems.append(f"{label} 样本 {sid} 缺陷 {parsed_defect['defect_id']} 的 {field} 必须是数组")
                            else:
                                parsed_defect[field] = sorted({str(v).strip() for v in raw_scope if _text(v)})
                    parsed.append(parsed_defect)
        item["defects"] = parsed
        rows.append(item)
    return rows, problems


def _defect_comparison(old_rows, new_rows):
    """B5-03 缺陷集合对照：保留=A∩B，新增=B-A，丢失=A-B；缺缺陷清单时标不适用不填 0。"""
    old_lists = [r for r in old_rows if r.get("defects")]
    new_lists = [r for r in new_rows if r.get("defects")]
    if not old_lists and not new_lists:
        return {"status": "not_applicable",
                "reason": "样本未提供缺陷集合（defects 数组），保留/新增/丢失缺陷与保留率不适用",
                "retained": [], "added": [], "lost": [], "severe_lost": [],
                "retention_rate": None, "severe_retention_rate": None,
                "lost_review_checklist": []}
    def index_defects(rows):
        """同一缺陷多个表现按 defect_id 归并：保留严重级别并集范围，避免重复计数或覆盖影响范围。"""
        index = {}
        for row in rows:
            for defect in row["defects"]:
                did = defect["defect_id"]
                current = index.get(did)
                if current is None:
                    index[did] = defect
                    continue
                merged = dict(current)
                if defect.get("severity") in SEVERE_LEVELS and merged.get("severity") not in SEVERE_LEVELS:
                    merged["severity"] = defect.get("severity")
                for field in SCOPE_FIELDS:
                    left, right = current.get(field), defect.get(field)
                    if left is not None or right is not None:
                        merged[field] = sorted(set(left or []) | set(right or []))
                index[did] = merged
        return index

    old_index, new_index = index_defects(old_lists), index_defects(new_lists)
    old_ids, new_ids = set(old_index), set(new_index)
    retained = sorted(old_ids & new_ids)
    added = sorted(new_ids - old_ids)
    lost = sorted(old_ids - new_ids)
    old_severe = sorted(d for d in old_ids if old_index[d].get("severity") in SEVERE_LEVELS)
    lost_severe = sorted(d for d in lost if old_index[d].get("severity") in SEVERE_LEVELS)
    # 影响范围独立比较：缺陷编号保留不代表受影响对象/入口/验证范围未缩水。
    scope_reduced, scope_total, scope_kept = [], 0, 0
    for defect_id in retained:
        old_defect, new_defect = old_index[defect_id], new_index[defect_id]
        for field in SCOPE_FIELDS:
            old_scope = old_defect.get(field)
            if not old_scope:
                continue
            scope_total += len(old_scope)
            new_scope = new_defect.get(field)
            if isinstance(new_scope, list):
                kept = sorted(set(old_scope) & set(new_scope))
                scope_kept += len(kept)
                missing = sorted(set(old_scope) - set(new_scope))
                if missing:
                    scope_reduced.append({"defect_id": defect_id, "scope_field": field,
                                          "old_scope": old_scope, "new_scope": new_scope,
                                          "lost_scope": missing,
                                          "reason": "新版未再验证原版已覆盖的影响对象/入口"})
            else:
                scope_reduced.append({"defect_id": defect_id, "scope_field": field,
                                      "old_scope": old_scope, "new_scope": None,
                                      "lost_scope": old_scope,
                                      "reason": "新版未提供该影响范围字段，不能按保留计"})
    return {
        "status": "computed",
        "reason": None,
        "retained": retained, "added": added, "lost": lost, "severe_lost": lost_severe,
        "old_count": len(old_ids), "new_count": len(new_ids),
        "retention_rate": (round(len(retained) / len(old_ids), 4) if old_ids else None),
        "retention_reason": None if old_ids else "旧版无有效缺陷，保留率不适用",
        "severe_retention_rate": (round((len(old_severe) - len(lost_severe)) / len(old_severe), 4)
                                  if old_severe else None),
        "severe_retention_reason": None if old_severe else "旧版无严重缺陷，严重缺陷保留率不适用",
        "scope_reduced": scope_reduced,
        "scope_reduced_count": len(scope_reduced),
        "impact_scope_retention_rate": (round(scope_kept / scope_total, 4) if scope_total else None),
        "impact_scope_reason": (None if scope_total else "样本未提供 affected_objects/affected_entries/verified_scope：影响范围保留率不适用"),
        "lost_review_checklist": [{"defect_id": d, "checks": list(DEFECT_CAUSE_CHECKS)} for d in lost],
    }


def _usage_metric(run, field, defect_count):
    usage = run.get("usage") if isinstance(run, dict) else None
    if not isinstance(usage, dict):
        return {"value": None, "measurement_kind": "unavailable",
                "reason": "未提供 usage 数据，指标不适用/无法计算"}
    kind = _text(usage.get("measurement_kind"))
    value = usage.get(field)
    if kind not in ("measured", "estimated") or isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return {"value": None, "measurement_kind": kind or "unavailable",
                "reason": "实际 Token/费用/耗时未实测或不可获取，不估算冒充"}
    if not defect_count:
        return {"value": None, "measurement_kind": kind,
                "reason": "有效缺陷为 0，分母不适用，不计算单缺陷/单位成本"}
    if field == "total_tokens":
        return {"value": round(defect_count / value * 100000, 4) if value else None,
                "measurement_kind": kind,
                "reason": None if value else "总 Token 为 0，分母不适用",
                "metric": "defects_per_100k_tokens"}
    if field == "actual_cost":
        return {"value": round(value / defect_count, 4), "measurement_kind": kind,
                "reason": None, "metric": "cost_per_valid_defect"}
    if field == "effective_hours":
        return {"value": round(defect_count / value, 4) if value else None,
                "measurement_kind": kind,
                "reason": None if value else "有效测试小时为 0，分母不适用",
                "metric": "defects_per_effective_hour"}
    return {"value": None, "measurement_kind": kind, "reason": f"未知 usage 字段 {field}"}


def _additional_metrics(old_run, new_run, old_rows, new_rows, defect_sets):
    """B5-04 补充指标：缺字段/分母为 0 明确标不适用或不可获取，不填 0 冒充。"""
    def one(run, rows, defect_set, side):
        # 旧版与新版各自用自己的有效缺陷数作分子，不能拿新版缺陷数算旧版指标
        count_key = "old_count" if side == "old" else "new_count"
        defect_count = defect_set.get(count_key) if defect_set.get("status") == "computed" else None
        out = {}
        auto_vals = [r.get("auto_detected_issues") for r in rows]
        found_total = sum(r.get("valid_issues_found") or 0 for r in rows)
        if rows and all(v is not None for v in auto_vals):
            out["auto_detection_share"] = {
                "value": round(sum(auto_vals) / found_total, 4) if found_total else None,
                "reason": None if found_total else "有效检出问题为 0，分母不适用"}
        else:
            out["auto_detection_share"] = {"value": None,
                                           "reason": "样本未提供全部 auto_detected_issues：不适用/无法计算"}
        unnecessary = [r.get("unnecessary_manual_interventions") for r in rows]
        if rows and all(v is not None for v in unnecessary):
            out["unnecessary_manual_interventions"] = {"value": sum(unnecessary), "reason": None}
        else:
            out["unnecessary_manual_interventions"] = {
                "value": None, "reason": "样本未提供全部 unnecessary_manual_interventions：不适用/无法计算"}
        out["defects_per_100k_tokens"] = _usage_metric(run, "total_tokens", defect_count)
        out["cost_per_valid_defect"] = _usage_metric(run, "actual_cost", defect_count)
        out["defects_per_effective_hour"] = _usage_metric(run, "effective_hours", defect_count)
        verified = [r.get("verified_obligations") for r in rows]
        verified_total = (sum(verified) if rows and all(v is not None for v in verified) else None)
        business_actions = [r.get("business_actions") for r in rows]
        if rows and all(v is not None for v in business_actions) and verified_total is not None:
            actions_total = sum(business_actions)
            out["verified_obligations_per_business_action"] = {
                "value": round(verified_total / actions_total, 4) if actions_total else None,
                "reason": None if actions_total else "实际业务操作为 0，分母不适用",
                "note": "单次操作验证价值仅为辅助诊断，不得通过拆碎断言人为提高数字"}
        else:
            out["verified_obligations_per_business_action"] = {
                "value": None,
                "reason": "未提供全部 verified_obligations 与 business_actions：不适用/无法计算"}
        actual_cost = _measured_usage(run, "actual_cost")
        if actual_cost is not None and verified_total:
            out["cost_per_verified_obligation"] = {
                "value": round(actual_cost / verified_total, 4), "measurement_kind": "measured",
                "reason": None, "metric": "cost_per_verified_obligation"}
        else:
            out["cost_per_verified_obligation"] = {
                "value": None,
                "measurement_kind": "measured" if actual_cost is not None else "unavailable",
                "reason": ("实际费用未实测，不可获取" if actual_cost is None
                           else "未提供全部 verified_obligations 或有效验证义务为 0，分母不适用"),
                "metric": "cost_per_verified_obligation"}
        return out
    return {"old": one(old_run, old_rows, defect_sets.get("blind", {}), "old"),
            "new": one(new_run, new_rows, defect_sets.get("blind", {}), "new")}


COST_FIELDS = ("total_tokens", "actual_cost", "effective_hours")
ADMISSION_TEXT = {
    "candidate": "质量不退化且成本下降，可以进入正式候选",
    "separate_analysis": "质量提高但成本未下降或成本未实测，单独分析价值，不自动启用",
    "rejected_quality": "质量退化，拒绝启用（成本下降也不能抵消）",
    "rejected_cost": "质量无改善且成本上升，拒绝启用",
    "no_value": "质量和成本均无改善，不引入无价值复杂度",
    "not_proven": "样本/条件/证据或成本数据不足，尚未证明，保持原行为",
    "needs_review": "存在容差内质量回归或指标互有升降，逐项复核，不自动启用",
}


def _measured_usage(run, field):
    """只有 measurement_kind=measured 的实测字段才可用于成本结论；估算/缺失返回 None。"""
    usage = run.get("usage") if isinstance(run, dict) else None
    if not isinstance(usage, dict) or _text(usage.get("measurement_kind")) != "measured":
        return None
    value = usage.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return value


def _cost_comparison(old_run, new_run):
    """B5-05 成本方向：只比较两侧实测字段；任一字段上升即按成本未下降，缺失不宣布节省。"""
    fields = {}
    for field in COST_FIELDS:
        old_value, new_value = _measured_usage(old_run, field), _measured_usage(new_run, field)
        if old_value is None or new_value is None:
            direction = "unavailable"
        elif new_value < old_value:
            direction = "down"
        elif new_value > old_value:
            direction = "up"
        else:
            direction = "same"
        fields[field] = {"old": old_value, "new": new_value, "direction": direction}
    directions = {item["direction"] for item in fields.values()}
    if "up" in directions:
        status = "up"
    elif "down" in directions:
        status = "down"
    elif directions == {"same"}:
        status = "same"
    else:
        status = "unavailable"
    return {"status": status, "fields": fields,
            "note": "只比较 measurement_kind=measured 的实测字段；估算或不可获取不参与成本节省结论。"}


def _admission(quality, cost_status):
    """B5-05 评测结论与发布准入分离：按质量状态与实测成本方向给出准入建议，不用综合分抵消退化。"""
    if quality["status"] == "not_proven":
        state = "not_proven"
    elif quality["status"] == "unverified":
        state = "needs_review"
    elif quality["status"] == "regressed":
        state = "rejected_quality"
    elif quality["status"] == "improved":
        state = "candidate" if cost_status == "down" else "separate_analysis"
    else:  # unchanged
        if cost_status == "down":
            state = "candidate"
        elif cost_status == "up":
            state = "rejected_cost"
        elif cost_status == "same":
            state = "no_value"
        else:
            state = "not_proven"
    return {"state": state, "decision": ADMISSION_TEXT[state],
            "quality_status": quality["status"], "cost_status": cost_status,
            "basis": "准入由质量集合/回归判定与实测成本方向共同决定；缺数据不得宣布节省或通过"}


def aggregate(rows):
    totals = {f: sum(r[f] for r in rows) for f in COUNTER_FIELDS}
    n = len(rows)

    def ratio(num, den):
        return totals[num] / totals[den] if totals[den] else None

    return {"samples": n, "totals": totals, "metrics": {
        "obligation_recall": 1 - totals["obligations_missed"] / totals["obligations_total"] if totals["obligations_total"] else None,
        "valid_issue_detection": ratio("valid_issues_found", "valid_issues_total"),
        "false_positive_rate": ratio("false_positives", "reported_issues"),
        "task_omission_rate": ratio("tasks_omitted", "tasks_total"),
        "candidate_unresolved_rate": ratio("candidates_unresolved", "candidates_total"),
        "duplicate_operation_rate": ratio("duplicate_operations", "tasks_total"),
        "manual_interventions_per_sample": totals["manual_interventions"] / n if n else None,
    }}


def _compare_metrics(old_metrics, new_metrics):
    rows = []
    for metric in METRICS:
        old, new = old_metrics.get(metric), new_metrics.get(metric)
        delta = (new - old) if isinstance(old, (int, float)) and isinstance(new, (int, float)) else None
        better = None
        if delta is not None:
            better = delta > 0 if HIGHER_BETTER[metric] else delta < 0
        rows.append({"metric": metric, "old": old, "new": new, "delta": delta, "better": better})
    return rows


def compare_runs(old, new, manifest_rows=None, scoring=None):
    scoring = scoring if isinstance(scoring, dict) else {}
    min_blind = scoring.get("min_blind_samples", 3)
    require_control = scoring.get("require_control", True)
    fp_tolerance = scoring.get("false_positive_tolerance", 0.05)
    reasons, problems = [], []
    old_rows, old_problems = _validate_run(old, "旧版")
    new_rows, new_problems = _validate_run(new, "新版")
    problems += old_problems + new_problems

    old_c, new_c = old.get("conditions"), new.get("conditions")
    if not isinstance(old_c, dict) or not isinstance(new_c, dict):
        reasons.append("缺少题面/环境/授权/评分口径条件")
    else:
        for key in CONDITION_KEYS:
            for label, conditions in (("旧版", old_c), ("新版", new_c)):
                value = _text(conditions.get(key))
                if not value or value.lower().startswith(('pending', 'unknown', '待定', '待冻结')):
                    reasons.append(f"{label}比较条件未冻结：{key}")
            if old_c.get(key) != new_c.get(key):
                reasons.append(f"比较条件不一致：{key}")
    old_pairs = {(r["sample_id"], r["group"]) for r in old_rows}
    new_pairs = {(r["sample_id"], r["group"]) for r in new_rows}
    if old_pairs != new_pairs:
        reasons.append(f"前后样本集合不一致（仅旧版 {sorted(old_pairs - new_pairs)}，仅新版 {sorted(new_pairs - old_pairs)}）")

    manifest = {r["sample_id"]: r for r in (manifest_rows or [])}
    if manifest:
        for label, rows in (("旧版", old_rows), ("新版", new_rows)):
            for row in rows:
                info = manifest.get(row["sample_id"])
                if info is None:
                    problems.append(f"{label} 样本 {row['sample_id']} 不在样本清单中")
                    continue
                if not row['layer'] or row['layer'] != info.get('layer'):
                    problems.append(f"{label} 样本层级与清单不符：{row['sample_id']}")
                if info.get("status") != "ready":
                    problems.append(f"{label} 样本 {row['sample_id']} 状态为 {info.get('status')}，不得参与评测")
                if info.get("group") != row["group"]:
                    problems.append(f"{label} 样本 {row['sample_id']} 分组与清单不一致")
                if row["group"] == "blind" and info.get("known_answer"):
                    problems.append(f"盲测隔离失效：样本 {row['sample_id']} 已讨论答案，不得作独立盲测")
                if row["group"] == "blind" and row["answers_exposed"]:
                    problems.append(f"盲测隔离失效：样本 {row['sample_id']} 运行中接触了答案")
    else:
        reasons.append("未提供样本分组清单，无法核对盲测隔离")

    blind_old = [r for r in old_rows if r["group"] == "blind"]
    blind_new = [r for r in new_rows if r["group"] == "blind"]
    control_old = [r for r in old_rows if r["group"] == "control"]
    control_new = [r for r in new_rows if r["group"] == "control"]
    if len(blind_old) < min_blind or len(blind_new) < min_blind:
        reasons.append(f"独立盲测样本不足（就绪 {len(blind_new)} 条，最低要求 {min_blind} 条）")
    if require_control and (not control_old or not control_new):
        reasons.append("缺正常对照样本")
    for label, rows in (("旧版", old_rows), ("新版", new_rows)):
        layers = {r["layer"] for r in rows if r["group"] == "blind"}
        if len(layers) > 1:
            problems.append(f"{label} 盲测样本层级混用：{sorted(str(x or 'unknown') for x in layers)}，"
                            "不得把不同评测层级混在一起计算")
    if problems:
        reasons.append("样本/隔离校验未通过")

    groups = sorted({r["group"] for r in old_rows} & {r["group"] for r in new_rows})
    by_group = {g: {"old": aggregate([r for r in old_rows if r["group"] == g]),
                    "new": aggregate([r for r in new_rows if r["group"] == g])} for g in groups}
    blind_rows = _compare_metrics(by_group.get("blind", {}).get("old", {}).get("metrics", {}),
                                  by_group.get("blind", {}).get("new", {}).get("metrics", {})) \
        if "blind" in by_group else []
    control_rows = _compare_metrics(by_group.get("control", {}).get("old", {}).get("metrics", {}),
                                    by_group.get("control", {}).get("new", {}).get("metrics", {})) \
        if "control" in by_group else []

    defect_sets = {g: _defect_comparison([r for r in old_rows if r["group"] == g],
                                          [r for r in new_rows if r["group"] == g]) for g in groups}

    improved_metrics, worsened_metrics, minor_regressions = [], [], []
    for row in blind_rows:
        metric, delta = row["metric"], row["delta"]
        if delta is None:
            continue
        if metric == "false_positive_rate":
            if row["old"] is not None and row["new"] is not None:
                diff = row["new"] - row["old"]
                if diff > fp_tolerance:
                    worsened_metrics.append(metric)
                elif diff > 0:
                    minor_regressions.append({
                        "group": "blind", "metric": metric, "old": row["old"], "new": row["new"],
                        "delta": diff, "tolerance": fp_tolerance,
                        "note": "误报上升但处于统计容差内：不自动判定质量不退化，需人工复核"})
                elif -diff > fp_tolerance:
                    improved_metrics.append(metric)
            continue
        if HIGHER_BETTER[metric]:
            if delta > 0:
                improved_metrics.append(metric)
            elif delta < 0:
                worsened_metrics.append(metric)
        else:
            if delta < 0:
                improved_metrics.append(metric)
            elif delta > 0:
                worsened_metrics.append(metric)
    for row in control_rows:
        if row["metric"] == "false_positive_rate" and row["old"] is not None and row["new"] is not None:
            diff = row["new"] - row["old"]
            if diff > fp_tolerance:
                worsened_metrics.append("control_false_positive_rate")
            elif diff > 0:
                minor_regressions.append({
                    "group": "control", "metric": row["metric"], "old": row["old"], "new": row["new"],
                    "delta": diff, "tolerance": fp_tolerance,
                    "note": "正常对照误报上升但处于统计容差内：不自动判定不退化，需人工复核"})
    blind_defects = defect_sets.get("blind", {})
    if blind_defects.get("status") == "computed":
        if blind_defects["lost"]:
            worsened_metrics.append("existing_defect_retention")
        if blind_defects.get("scope_reduced"):
            worsened_metrics.append("defect_impact_scope")
        if blind_defects["added"]:
            improved_metrics.append("new_valid_defects")

    insufficient = bool(reasons)
    quality = {
        "status": ("not_proven" if insufficient else
                   "regressed" if worsened_metrics else
                   "unverified" if minor_regressions else
                   "improved" if improved_metrics else "unchanged"),
        "improved_metrics": list(improved_metrics),
        "worsened_metrics": list(worsened_metrics),
        "minor_regressions": len(minor_regressions),
    }
    cost = _cost_comparison(old, new)
    admission = _admission(quality, cost["status"])
    if admission['state'] == 'candidate':
        gaps = []
        for group in ('blind', 'regression'):
            before = {r['sample_id']: r for r in old_rows if r['group'] == group}
            for row in new_rows:
                if row['group'] != group:
                    continue
                previous = before[row['sample_id']]
                ids = lambda r: {d['defect_id'] for d in r.get('defects') or []}
                if ids(previous) - ids(row):
                    gaps.append(f"{row['sample_id']} 丢失旧版缺陷")
                if any(len(ids(r)) != r['valid_issues_found'] for r in (previous, row)):
                    gaps.append(f"{row['sample_id']} 缺陷集合与检出数未对齐")
        if any(v['direction'] == 'unavailable' for v in cost['fields'].values()):
            gaps.append('成本对照缺少完整实测')
        if gaps:
            admission.update(state='needs_review', decision=ADMISSION_TEXT['needs_review'], review_reasons=gaps)
    if reasons:
        conclusion = "not_proven"
    elif minor_regressions and not worsened_metrics:
        conclusion = "not_proven"
        reasons.append("存在质量指标恶化但处于统计容差内（不自动判定不退化），需人工复核后再下结论")
    elif worsened_metrics:
        conclusion = "regressed"
    elif improved_metrics:
        conclusion = "improved"
    else:
        conclusion = "not_improved"

    return {
        "schema": SCHEMA, "tool_version": TOOL_VERSION,
        "old_version": old.get("version"), "new_version": new.get("version"),
        "conclusion": conclusion, "conclusion_zh": ZH_CONCLUSION[conclusion],
        "quality": quality, "cost_comparison": cost, "admission": admission,
        "reasons": reasons, "problems": problems,
        "blind_samples": {"old": len(blind_old), "new": len(blind_new), "min_required": min_blind},
        "improved_metrics": improved_metrics, "worsened_metrics": worsened_metrics,
        "minor_regressions": minor_regressions,
        "defect_sets": defect_sets,
        "additional_metrics": _additional_metrics(old, new, blind_old, blind_new, defect_sets),
        "blind_comparison": blind_rows, "control_comparison": control_rows,
        "groups": by_group,
        "note": ("结论只在同条件、样本就绪且盲测隔离成立时给出；"
                 "样本不足或隔离失效固定写“尚未证明”，历史已知答案样本与回归测试不能替代盲测。"
                 "缺缺陷集合/实际Token/费用/耗时字段的指标标不适用或不可获取，禁止填 0 冒充；"
                 "误报在容差内上升不自动判为不退化。准入 `admission` 与结论分离：质量退化一律拒绝，"
                 "质量提高但成本未下降只做单独分析，成本方向只取实测字段。"),
    }


def write_csv(report, path):
    rows = []
    for group in report.get("groups", {}):
        comp = report["blind_comparison"] if group == "blind" else \
            report["control_comparison"] if group == "control" else None
        if comp is None:
            old = report["groups"][group]["old"]["metrics"]
            new = report["groups"][group]["new"]["metrics"]
            comp = _compare_metrics(old, new)
        for row in comp:
            rows.append({"group": group, "metric": row["metric"],
                         "old": "" if row["old"] is None else round(row["old"], 6),
                         "new": "" if row["new"] is None else round(row["new"], 6),
                         "delta": "" if row["delta"] is None else round(row["delta"], 6),
                         "better": "" if row["better"] is None else str(row["better"]).lower()})
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["group", "metric", "old", "new", "delta", "better"])
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description="阶段 5 新版/旧版独立能力评测对照")
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", required=True)
    ap.add_argument("--samples", help="样本分组 CSV（sample_id,group,known_answer,...）")
    ap.add_argument("--scoring", help="评分口径 JSON（min_blind_samples/require_control/false_positive_tolerance）")
    ap.add_argument("--out", help="对照报告 JSON")
    ap.add_argument("--csv", help="指标对照 CSV（utf-8-sig）")
    args = ap.parse_args(argv)
    try:
        load = lambda p: json.loads(Path(p).read_text(encoding="utf-8-sig"))
        manifest = bf.read_samples(args.samples) if args.samples else None
        report = compare_runs(load(args.old), load(args.new), manifest, load(args.scoring) if args.scoring else None)
    except (ValueError, OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.csv:
        write_csv(report, args.csv)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
