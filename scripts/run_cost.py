#!/usr/bin/env python3
"""运行成本观测：按工作类型记录 Token、耗时与有效产出，并显式区分实测/估算/不可获取。

原则：
- 只记录事实，不修改正式业务结果；读不到的平台 Token/费用必须标 `unavailable`，不得用
  字符数或猜测值填充；
- 活动耗时可求和，但并发/等待时不得把它当作整个需求总耗时：总耗时只在调用方提供
  `wall_ms` 时记为实测，否则 `total_ms=null` 并说明原因；
- 行动计数可由执行台账自动派生（`derive_from_events`），不要求模型逐项手写；
- 同一记录重复提交（相同 record_id）会被拒绝，避免成本翻倍；
- 单位成本只在分子分母都有真实值且分母 > 0 时计算，否则为 null 并给出原因。

用法：
    python scripts/run_cost.py summarize --records records.jsonl --wall-ms 120000 --out report.json --csv report.csv
    python scripts/run_cost.py derive --events events.jsonl --run-id R1 --out derived.json
    python scripts/run_cost.py phases --records host-usage.jsonl --out phases.json --csv phases.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

SCHEMA = "run-cost/1"
DERIVED_SCHEMA = "run-cost-derived/1"
TOOL_VERSION = "1.0"
KINDS = ("measured", "estimated", "unavailable")
ACTIVITIES = (
    "requirement_reading", "knowledge_load", "test_design", "task_prepare",
    "environment_data_prepare", "formal_execution", "autonomous_exploration",
    "anomaly_investigation", "blockage_retry", "independent_review",
    "reporting_delivery", "quality_overhead",
)
MEASUREMENT_FIELDS = ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens", "actual_cost")
COUNTER_FIELDS = ("model_turns", "tool_calls", "returned_bytes", "repeated_bytes", "page_observations",
                  "business_actions", "retries", "verified_obligations", "new_leads", "valid_defects")
NUMERIC_FIELDS = ("duration_ms", "waiting_ms", "overhead_ms") + MEASUREMENT_FIELDS + COUNTER_FIELDS


def _text(value):
    return str(value).strip() if value is not None else ""


def _nonneg_number(value, field, record_id):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"记录 {record_id} 的 {field} 必须是数字：{value!r}")
    if value < 0:
        raise ValueError(f"记录 {record_id} 的 {field} 不能为负：{value!r}")
    return value


def validate_record(record, index=0):
    """校验一条成本记录；缺失/非法直接报错，不猜默认值。"""
    if not isinstance(record, dict):
        raise ValueError(f"records[{index}] 必须是对象")
    rid = _text(record.get("record_id")) or f"R-{index + 1:04d}"
    run_id = _text(record.get("run_id"))
    if not run_id:
        raise ValueError(f"记录 {rid} 缺少 run_id")
    activity = _text(record.get("activity"))
    if activity not in ACTIVITIES:
        raise ValueError(f"记录 {rid} 的 activity 非法：{activity!r}（允许 {ACTIVITIES}）")
    kind = _text(record.get("measurement_kind"))
    if kind not in KINDS:
        raise ValueError(f"记录 {rid} 缺少 measurement_kind（{KINDS}）")
    source = _text(record.get("measurement_source"))
    item = {"record_id": rid, "run_id": run_id, "phase": _text(record.get("phase")) or None,
            "batch_id": _text(record.get("batch_id")) or None, "activity": activity,
            "measurement_kind": kind, "measurement_source": source or None}
    for field in NUMERIC_FIELDS:
        item[field] = _nonneg_number(record.get(field), field, rid)
    if kind == "unavailable":
        for field in MEASUREMENT_FIELDS + ("duration_ms", "waiting_ms"):
            if item[field] is not None:
                raise ValueError(f"记录 {rid} 标为 unavailable 时不得填 {field}")
    if kind != "measured":
        # 估算值必须写清来源；没有来源的近似值不得作为成本数据使用。
        if not source and any(item[f] is not None for f in MEASUREMENT_FIELDS):
            raise ValueError(f"记录 {rid} 的 Token/费用为 {kind}，必须填写 measurement_source")
    if item["waiting_ms"] is not None and item["duration_ms"] is not None and item["waiting_ms"] > item["duration_ms"]:
        raise ValueError(f"记录 {rid} 的 waiting_ms 大于 duration_ms，口径矛盾")
    return item


def _aggregate(rows, wall_ms=None):
    sums = {}
    for field in NUMERIC_FIELDS:
        values = [r[field] for r in rows if r[field] is not None]
        sums[field] = sum(values) if values else None
    measured = [r for r in rows if r["measurement_kind"] == "measured"]
    estimated = [r for r in rows if r["measurement_kind"] == "estimated"]

    def metric(field):
        measured_vals = [r[field] for r in measured if r[field] is not None]
        estimated_vals = [r[field] for r in estimated if r[field] is not None]
        missing_measured = [r["record_id"] for r in measured if r[field] is None]
        missing_other = [r["record_id"] for r in rows if r["measurement_kind"] != "measured"]
        if measured_vals and not missing_measured and not missing_other:
            completeness = "complete"
        elif measured_vals:
            completeness = "partial"
        elif estimated_vals:
            completeness = "estimated"
        else:
            completeness = "unavailable"
        return {
            "measured": sum(measured_vals) if measured_vals else None,
            "estimated": sum(estimated_vals) if estimated_vals else None,
            "measurement_kind": "measured" if measured_vals else ("estimated" if estimated_vals else "unavailable"),
            "completeness": completeness,
            "measured_records": len(measured_vals),
            "estimated_records": len(estimated_vals),
            "missing_measured_records": missing_measured,
            "scope_note": {"complete": None,
                           "partial": "局部测量不得当作整体实测",
                           "estimated": "仅有估算值，与实测分列",
                           "unavailable": "无该字段实测值（不可获取）"}[completeness],
            "available": bool(measured_vals or estimated_vals),
        }

    token_metrics = {f: metric(f) for f in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens")}
    input_metric, output_metric = token_metrics["input_tokens"], token_metrics["output_tokens"]
    tokens_measured = sum(m["measured"] or 0 for m in (input_metric, output_metric))
    tokens_est = sum(m["estimated"] or 0 for m in (input_metric, output_metric))
    tokens_kind = "measured" if any(m["measured"] is not None for m in (input_metric, output_metric)) \
        else ("estimated" if any(m["estimated"] is not None for m in (input_metric, output_metric)) else "unavailable")
    tokens_completeness = ("complete" if input_metric["completeness"] == "complete"
                           and output_metric["completeness"] == "complete"
                           else "partial" if tokens_kind == "measured"
                           else "estimated" if tokens_kind == "estimated" else "unavailable")
    cost = metric("actual_cost")
    waiting = sums["waiting_ms"] or 0
    durations = [r for r in rows if r["duration_ms"] is not None]
    activity_sum = sum(r["duration_ms"] for r in durations) if durations else None
    active = sum(max((r["duration_ms"] or 0) - (r["waiting_ms"] or 0), 0) for r in durations) if durations else None
    flagged = []
    if wall_ms is not None:
        wall_ms = _nonneg_number(wall_ms, "wall_ms", "run")
        if active is not None and wall_ms < active:
            flagged.append("wall_ms_less_than_active_sum：活动存在并发或 wall_ms 不完整，分别保留，不简单求和冒充总耗时")
    total = {
        "wall_ms": wall_ms,
        "measurement_kind": "measured" if wall_ms is not None else "unavailable",
        "activity_duration_sum_ms": activity_sum,
        "active_work_ms": active,
        "waiting_ms": waiting if any(r["waiting_ms"] is not None for r in rows) else None,
        "overhead_ms": sums["overhead_ms"],
        "note": ("总耗时以 wall_ms 为准；activity_duration_sum_ms 只是活动耗时之和，"
                 "并发、环境等待或阻塞时不得当作整个需求耗时"),
    }
    totals = {f: (sum(r[f] for r in rows if r[f] is not None) if any(r[f] is not None for r in rows) else None)
              for f in COUNTER_FIELDS}
    counter_completeness = {}
    for f in COUNTER_FIELDS:
        missing = [r["record_id"] for r in rows if r[f] is None]
        counter_completeness[f] = ("complete" if not missing else
                                   "partial" if len(missing) < len(rows) else "unavailable")
    defects = totals["valid_defects"]
    defects_complete = counter_completeness["valid_defects"] == "complete"
    unit = {}
    for label, numerator, complete in (
            ("cost_per_valid_defect", cost["measured"], cost["completeness"] == "complete"),
            ("tokens_per_valid_defect", tokens_measured if tokens_kind == "measured" else None,
             tokens_completeness == "complete")):
        if numerator is None:
            unit[label] = {"value": None, "reason": "分子不可获取或未实测"}
        elif not complete:
            unit[label] = {"value": None, "reason": "成本/Token 仅部分实测或含估算，不得计算整体单位成本"}
        elif not defects or not defects_complete:
            unit[label] = {"value": None, "reason": "有效缺陷为 0 或未全部记录，分母不适用/不完整"}
        else:
            unit[label] = {"value": round(numerator / defects, 4), "reason": None}
    return {
        "records": len(rows), "activities": sorted({r["activity"] for r in rows}),
        "tokens": {"total_measured": tokens_measured if tokens_kind == "measured" else None,
                   "total_estimated": tokens_est if tokens_kind == "estimated" else None,
                   "measurement_kind": tokens_kind,
                   "completeness": tokens_completeness,
                   "complete_scoped_total": tokens_measured if tokens_completeness == "complete" else None,
                   "detail": {f: metric(f) for f in MEASUREMENT_FIELDS}},
        "cost": {"actual_cost": cost["measured"], "estimated_cost": cost["estimated"],
                 "measurement_kind": cost["measurement_kind"],
                 "completeness": cost["completeness"]},
        "measurement_completeness": {
            "fields": {f: metric(f)["completeness"] for f in MEASUREMENT_FIELDS},
            "tokens": tokens_completeness,
            "cost": cost["completeness"],
            "counters": counter_completeness,
            "note": ("complete=该指标所有记录均为实测且有值；partial=仅部分记录有实测值，不得冒充整体；"
                     "estimated=仅估算且单列；unavailable=不可获取。实测与估算不直接相加。"),
        },
        "total_time": total, "counters": totals, "counter_completeness": counter_completeness,
        "unit_cost": unit,
        "warnings": flagged, "measurement_sources": sorted({r["measurement_source"] for r in rows if r["measurement_source"]}),
    }


def summarize(records, wall_ms=None):
    """按 run_id 汇总；同一 record_id 重复出现直接报错，防止成本重复统计。"""
    if not isinstance(records, list) or not records:
        raise ValueError("records 必须是非空数组")
    rows, seen = [], set()
    for i, raw in enumerate(records):
        row = validate_record(raw, i)
        if row["record_id"] in seen:
            raise ValueError(f"record_id 重复：{row['record_id']}（拒绝重复统计）")
        seen.add(row["record_id"])
        rows.append(row)
    by_run = {}
    for row in rows:
        by_run.setdefault(row["run_id"], []).append(row)
    runs = {}
    for run_id, run_rows in sorted(by_run.items()):
        run_wall = None
        if isinstance(wall_ms, dict):
            run_wall = wall_ms.get(run_id)
        elif wall_ms is not None and len(by_run) == 1:
            run_wall = wall_ms
        runs[run_id] = _aggregate(run_rows, run_wall)
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "runs": runs,
            "limits": ("只记录实际提供的数据；缺平台 Token/费用标 unavailable，估算值单列不冒充实测；"
                       "总耗时以 wall_ms 为准，不把并发活动耗时求和当墙钟。")}


def derive_from_events(events, run_id, since_seq=0):
    """从执行台账派生可机械核对的计数（不填 Token/费用/耗时，避免编造）。"""
    try:
        import iteration_delta as delta_mod
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import iteration_delta as delta_mod
    delta = delta_mod.round_delta(events, since_seq=since_seq)
    verified = 0
    defects = set()
    for event in events or []:
        if not isinstance(event, dict) or event.get("kind") != "FINISH":
            continue
        if isinstance(event.get("seq"), int) and event["seq"] <= int(since_seq or 0):
            continue
        for assertion in event.get("assertions") or []:
            if isinstance(assertion, dict) and assertion.get("matched") is True:
                verified += 1
        if event.get("status") == "FAIL" and event.get("cause") == "product":
            for bug in event.get("bug_ids") or []:
                defects.add(str(bug))
            if not event.get("bug_ids"):
                defects.add(f"{event.get('case_id')}:{event.get('attempt_id') or event.get('seq')}")
    return {"schema": DERIVED_SCHEMA, "tool_version": TOOL_VERSION, "run_id": run_id,
            "new_executions": delta["new_executions"], "replay_not_counted": delta["replay_not_counted"],
            "blocked_not_counted": delta["blocked_not_counted"],
            "input_variant_retries": delta["input_variant_retries"],
            "retries": delta["replay_not_counted"] + delta["input_variant_retries"],
            "business_actions": delta["new_executions"],
            "verified_obligations": verified, "valid_defects": len(defects),
            "new_leads": len(delta["unregistered_expansion"]),
            "note": "计数从 events.jsonl 派生；Token/费用/耗时不可从台账获得，保持 unavailable。"}


PHASES = ("plan", "execute", "adjudicate")
UNKNOWN_PHASE = "unknown"
PHASE_SCHEMA = "run-cost-phase/1"
PHASE_RULES = (
    "仅聚合宿主实测数据；无 usage 的记录标 unavailable，不以 0 或估算值填充。",
    "cached_tokens 是 input_tokens 的子集、reasoning_tokens 是 output_tokens 的子集，仅披露不重复加总。",
    "total_tokens（若有）不参与加总，避免与 input/output 分项重复计数。",
    "phase 缺失或不在 plan/execute/adjudicate 内的历史记录归入 unknown，不摊入三阶段。",
    "同一记录 ID 仅第一次出现生效，重复记录跳过并披露，不重复计数。",
    "部分记录有实测、部分无 usage 或缺输入/输出字段时标 partial，不给出完整口径合计。",
)
_PHASE_NUMERIC_FIELDS = ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens",
                         "cached_tokens", "reasoning_tokens", "total_tokens", "actual_cost")
_PHASE_COUNTER_FIELDS = ("returned_bytes", "tool_calls", "repeated_bytes", "page_observations")


def _phase_number(container, field, rid):
    if field not in container:
        return None
    value = container.get(field)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"记录 {rid} 的 {field} 无效：{value!r}（须为非负有限数字）")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"记录 {rid} 的 {field} 不能为负：{value!r}")
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"记录 {rid} 的 {field} 无效：{value!r}（须为非负有限数字）")
        return value
    raise ValueError(f"记录 {rid} 的 {field} 无效：{value!r}（须为非负有限数字）")


def _normalize_phase_record(raw, index):
    if not isinstance(raw, dict):
        raise ValueError(f"records[{index}] 必须是对象")
    rid = _text(raw.get("record_id")) or _text(raw.get("id"))
    auto_id = False
    if not rid:
        rid = f"AUTO-{index + 1:05d}"
        auto_id = True
    raw_phase = _text(raw.get("phase"))
    canonical_phase = raw_phase.lower()
    bucket = canonical_phase if canonical_phase in PHASES else UNKNOWN_PHASE
    entry = {"record_id": rid, "auto_id": auto_id, "phase_label": raw_phase or "(missing)",
             "bucket": bucket, "status": "unavailable", "reason": None,
             "input_tokens": None, "output_tokens": None, "cached_tokens": None,
             "reasoning_tokens": None, "actual_cost": None, "counters": {}}
    for field in _PHASE_COUNTER_FIELDS:
        value = _phase_number(raw, field, rid)
        if value is not None:
            entry["counters"][field] = value
    if "measurement_kind" in raw:
        # 旧版 run_cost 记录：只采纳 measurement_kind=measured，其余如实计入未实测/不可获取。
        kind = _text(raw.get("measurement_kind"))
        if kind not in KINDS:
            raise ValueError(f"记录 {rid} 的 measurement_kind 非法：{kind!r}（允许 {KINDS}）")
        if kind != "measured":
            if kind == "unavailable":
                entry["reason"] = "旧格式 measurement_kind=unavailable，无实测 usage"
                return entry
            entry["status"] = "non_measured"
            entry["reason"] = f"旧格式 measurement_kind={kind}，非宿主实测"
            return entry
        values = {f: _phase_number(raw, f, rid) for f in
                  ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens", "actual_cost")}
        if all(v is None for v in values.values()):
            entry["reason"] = "旧格式 measured 记录未提供 Token/费用字段"
            return entry
        entry.update(values)
        entry["status"] = "measured"
        return entry
    if "usage" in raw:
        usage = raw.get("usage")
        if usage is None:
            entry["reason"] = "缺少 usage"
            return entry
        if not isinstance(usage, dict):
            raise ValueError(f"记录 {rid} 的 usage 必须是对象或 null：{usage!r}")
    else:
        usage = raw
        if not any(field in raw for field in _PHASE_NUMERIC_FIELDS):
            entry["reason"] = "缺少 usage"
            return entry
    parsed = {f: _phase_number(usage, f, rid) for f in _PHASE_NUMERIC_FIELDS}
    inp = parsed["input_tokens"] if parsed["input_tokens"] is not None else parsed["prompt_tokens"]
    out = parsed["output_tokens"] if parsed["output_tokens"] is not None else parsed["completion_tokens"]
    cached = parsed["cached_tokens"]
    reasoning = parsed["reasoning_tokens"]
    cost = parsed["actual_cost"]
    if all(v is None for v in (inp, out, cached, reasoning, cost)):
        entry["reason"] = "usage 无可用的 Token/费用字段（仅 total_tokens 或空对象不拆分、不冒充）"
        return entry
    entry.update({"input_tokens": inp, "output_tokens": out, "cached_tokens": cached,
                  "reasoning_tokens": reasoning, "actual_cost": cost, "status": "measured"})
    return entry


def _aggregate_phase(entries):
    records = len(entries)
    measured = [e for e in entries if e["status"] == "measured"]
    non_measured = [e for e in entries if e["status"] == "non_measured"]
    no_usage = [e for e in entries if e["status"] == "unavailable"]
    partial = [e for e in measured if e["input_tokens"] is None or e["output_tokens"] is None]
    if records == 0:
        completeness = "unavailable"
    elif len(measured) == records and not partial:
        completeness = "complete"
    elif measured:
        completeness = "partial"
    else:
        completeness = "unavailable"

    def field_metric(field):
        values = [e[field] for e in measured if e[field] is not None]
        missing = [e["record_id"] for e in measured if e[field] is None]
        if not values:
            kind, comp = "unavailable", "unavailable"
        elif len(missing) == 0 and len(measured) == records and records > 0:
            kind, comp = "measured", "complete"
        else:
            kind, comp = "measured", "partial"
        return {"measured": sum(values) if values else None, "measurement_kind": kind,
                "completeness": comp, "records": len(values), "missing_records": missing}

    token_values = []
    for entry in measured:
        if entry["input_tokens"] is not None:
            token_values.append(entry["input_tokens"])
        if entry["output_tokens"] is not None:
            token_values.append(entry["output_tokens"])
    token_complete = (records > 0 and len(measured) == records
                      and all(e["input_tokens"] is not None and e["output_tokens"] is not None for e in measured))
    if token_values:
        total_measured = sum(token_values)
        token_kind = "measured"
        token_completeness = "complete" if token_complete else "partial"
    else:
        total_measured = None
        token_kind = "unavailable"
        token_completeness = "unavailable"
    tokens = {
        "total_measured": total_measured,
        "complete_scoped_total": total_measured if token_completeness == "complete" else None,
        "measurement_kind": token_kind,
        "completeness": token_completeness,
        "input_tokens": field_metric("input_tokens"),
        "output_tokens": field_metric("output_tokens"),
        "cached_tokens": dict(field_metric("cached_tokens"), additive=False,
                              note="input_tokens 的子集，仅披露，不与 input/output 相加"),
        "reasoning_tokens": dict(field_metric("reasoning_tokens"), additive=False,
                                 note="output_tokens 的子集，仅披露，不与 input/output 相加"),
        "note": ("total_measured 只累加实测 input_tokens 与 output_tokens；cached/reasoning 为子集不重复加总；"
                 "complete_scoped_total 仅在全部记录完整实测时给出"),
    }
    cost_values = [e["actual_cost"] for e in measured if e["actual_cost"] is not None]
    cost_missing = [e["record_id"] for e in measured if e["actual_cost"] is None]
    if cost_values:
        cost_kind = "measured"
        cost_completeness = "complete" if (records > 0 and len(cost_values) == records) else "partial"
    else:
        cost_kind, cost_completeness = "unavailable", "unavailable"
    cost = {"actual_cost": sum(cost_values) if cost_values else None,
            "measurement_kind": cost_kind, "completeness": cost_completeness,
            "records": len(cost_values), "missing_records": cost_missing}

    def counter_metric(field):
        values = [e["counters"][field] for e in entries if e["counters"].get(field) is not None]
        missing = [e["record_id"] for e in entries if e["counters"].get(field) is None]
        if not values:
            return {"measured": None, "measurement_kind": "unavailable",
                    "completeness": "unavailable", "records": 0, "missing_records": missing}
        completeness = "complete" if records > 0 and not missing else "partial"
        return {"measured": sum(values), "measurement_kind": "measured",
                "completeness": completeness, "records": len(values),
                "missing_records": missing}

    return {
        "records": records,
        "records_with_usage": len(measured),
        "records_without_usage": len(no_usage),
        "records_non_measured": len(non_measured),
        "partial_usage_records": len(partial),
        "completeness": completeness,
        "tokens": tokens,
        "cost": cost,
        "counters": {field: counter_metric(field) for field in _PHASE_COUNTER_FIELDS},
        "counters_note": ("returned_bytes/tool_calls 等为回传计数实测（来自记录字段），与宿主 Token 用量分账；"
                          "缺该字段的记录不计入其合计并标 partial/unavailable，不伪造为 0。"),
        "missing_usage_record_ids": [e["record_id"] for e in no_usage],
        "partial_usage_record_ids": [e["record_id"] for e in partial],
        "non_measured_record_ids": [e["record_id"] for e in non_measured],
        "reasons": sorted({e["reason"] for e in entries if e["reason"]}),
    }


def summarize_phases(records):
    """按明确 phase（plan/execute/adjudicate）聚合宿主实测记录。

    输入为宿主实测记录数组（JSONL 每行一条）；兼容：
    - 新格式：{record_id|id, phase, usage:{input_tokens, output_tokens, cached_tokens, reasoning_tokens, actual_cost}}；
    - 扁平旧格式：上述字段直接位于记录顶层，支持 prompt_tokens/completion_tokens 别名；
    - 旧版 run_cost 记录：含 activity/measurement_kind，仅 measurement_kind=measured 计入实测。
    phase 缺失或非三阶段的记录进入 unknown 桶；重复 ID 仅首条生效；缺失 usage 标 unavailable。
    """
    if not isinstance(records, list) or not records:
        raise ValueError("records 必须是非空数组")
    entries, seen = [], set()
    duplicate_ids, missing_id_records, unknown_labels = [], 0, {}
    for index, raw in enumerate(records):
        entry = _normalize_phase_record(raw, index)
        if entry["record_id"] in seen:
            duplicate_ids.append(entry["record_id"])
            continue
        seen.add(entry["record_id"])
        if entry["auto_id"]:
            missing_id_records += 1
        if entry["bucket"] == UNKNOWN_PHASE:
            label = entry["phase_label"]
            unknown_labels[label] = unknown_labels.get(label, 0) + 1
        entries.append(entry)
    phases = {}
    for name in PHASES + (UNKNOWN_PHASE,):
        bucket_entries = [e for e in entries if e["bucket"] == name]
        phases[name] = _aggregate_phase(bucket_entries)
        if name == UNKNOWN_PHASE:
            phases[name]["note"] = "历史或未明确阶段的记录单独归入 unknown，不摊入 plan/execute/adjudicate"
    return {
        "schema": PHASE_SCHEMA,
        "tool_version": TOOL_VERSION,
        "phases": phases,
        "totals": _aggregate_phase(entries),
        "dedupe": {"unique_records": len(entries), "duplicates_skipped": len(duplicate_ids),
                   "duplicate_record_ids": duplicate_ids, "missing_id_records": missing_id_records},
        "unknown_phase_labels": unknown_labels,
        "rules": list(PHASE_RULES),
    }


def write_phase_csv(report, path):
    rows = []
    for name in list(report["phases"].keys()) + ["totals"]:
        item = report["totals"] if name == "totals" else report["phases"][name]
        tokens, cost = item["tokens"], item["cost"]
        rows.append({
            "phase": name, "records": item["records"],
            "records_with_usage": item["records_with_usage"],
            "records_without_usage": item["records_without_usage"],
            "records_non_measured": item["records_non_measured"],
            "partial_usage_records": item["partial_usage_records"],
            "completeness": item["completeness"],
            "tokens_measurement_kind": tokens["measurement_kind"],
            "tokens_completeness": tokens["completeness"],
            "total_tokens_measured": tokens["total_measured"],
            "total_tokens_complete": tokens["complete_scoped_total"],
            "input_tokens": tokens["input_tokens"]["measured"],
            "output_tokens": tokens["output_tokens"]["measured"],
            "cached_tokens": tokens["cached_tokens"]["measured"],
            "reasoning_tokens": tokens["reasoning_tokens"]["measured"],
            "actual_cost": cost["actual_cost"],
            "cost_completeness": cost["completeness"],
            "returned_bytes": item["counters"]["returned_bytes"]["measured"],
            "tool_calls": item["counters"]["tool_calls"]["measured"],
        })
    fields = list(rows[0].keys())
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    return len(rows)


def write_csv(report, path):
    rows = []
    for run_id, item in report.get("runs", {}).items():
        base = {"run_id": run_id, "records": item["records"],
                "tokens_measured": item["tokens"]["total_measured"],
                "tokens_estimated": item["tokens"]["total_estimated"],
                "tokens_kind": item["tokens"]["measurement_kind"],
                "actual_cost": item["cost"]["actual_cost"], "cost_kind": item["cost"]["measurement_kind"],
                "wall_ms": item["total_time"]["wall_ms"],
                "wall_kind": item["total_time"]["measurement_kind"],
                "activity_sum_ms": item["total_time"]["activity_duration_sum_ms"],
                "active_work_ms": item["total_time"]["active_work_ms"],
                "waiting_ms": item["total_time"]["waiting_ms"]}
        base.update(item["counters"])
        base["cost_per_valid_defect"] = item["unit_cost"]["cost_per_valid_defect"]["value"]
        base["tokens_per_valid_defect"] = item["unit_cost"]["tokens_per_valid_defect"]["value"]
        rows.append(base)
    fields = list(rows[0].keys()) if rows else ["run_id"]
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description="运行成本观测与汇总")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("summarize")
    a.add_argument("--records", required=True)
    a.add_argument("--wall-ms", type=int)
    a.add_argument("--out")
    a.add_argument("--csv")
    b = sub.add_parser("derive")
    b.add_argument("--events", required=True)
    b.add_argument("--run-id", required=True)
    b.add_argument("--since-seq", type=int, default=0)
    b.add_argument("--out")
    c = sub.add_parser("phases")
    c.add_argument("--records", required=True)
    c.add_argument("--out")
    c.add_argument("--csv")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "summarize":
            records = [json.loads(line) for line in Path(args.records).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            res = summarize(records, args.wall_ms)
        elif args.cmd == "derive":
            events = [json.loads(line) for line in Path(args.events).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            res = derive_from_events(events, args.run_id, args.since_seq)
        elif args.cmd == "phases":
            records = [json.loads(line) for line in Path(args.records).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            res = summarize_phases(records)
        else:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    if getattr(args, "csv", None):
        if args.cmd == "phases":
            write_phase_csv(res, args.csv)
        else:
            write_csv(res, args.csv)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
