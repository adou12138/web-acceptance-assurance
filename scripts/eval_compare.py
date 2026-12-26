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
TOOL_VERSION = "1.0"
CONDITION_KEYS = bf.CONDITION_KEYS
COUNTER_FIELDS = ("obligations_total", "obligations_missed", "valid_issues_total", "valid_issues_found",
                  "reported_issues", "false_positives", "tasks_total", "tasks_omitted",
                  "candidates_total", "candidates_unresolved", "duplicate_operations", "manual_interventions")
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
        rows.append(item)
    return rows, problems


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
            if not _text(old_c.get(key)) or _text(old_c.get(key)).lower().startswith(('pending', 'unknown', '待定', '待冻结')):
                reasons.append(f"比较条件未冻结：{key}")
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

    improved_metrics, worsened_metrics = [], []
    for row in blind_rows:
        metric, delta = row["metric"], row["delta"]
        if delta is None:
            continue
        if metric == "false_positive_rate":
            if row["old"] is not None and row["new"] is not None:
                if row["new"] - row["old"] > fp_tolerance:
                    worsened_metrics.append(metric)
                elif row["old"] - row["new"] > fp_tolerance:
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
        if row["metric"] == "false_positive_rate" and row["old"] is not None and row["new"] is not None \
                and row["new"] - row["old"] > fp_tolerance:
            worsened_metrics.append("control_false_positive_rate")

    if reasons:
        conclusion = "not_proven"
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
        "reasons": reasons, "problems": problems,
        "blind_samples": {"old": len(blind_old), "new": len(blind_new), "min_required": min_blind},
        "improved_metrics": improved_metrics, "worsened_metrics": worsened_metrics,
        "blind_comparison": blind_rows, "control_comparison": control_rows,
        "groups": by_group,
        "note": ("结论只在同条件、样本就绪且盲测隔离成立时给出；"
                 "样本不足或隔离失效固定写“尚未证明”，历史已知答案样本与回归测试不能替代盲测。"),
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
