#!/usr/bin/env python3
"""混合只读执行统一生产入口（LH-HYBRID-01 S6）。

职责：
- 规划按需匹配资产：只读查询 S4 模板库，仅精确绑定的 verified 模板可命中，其余走探索；
- 显式选择执行通道：`--channel local-playwright|ego-browser|auto`，默认保留
  Playwright（`local-playwright`）；S5 ego-browser 仅显式启用，探测失败在派发前回退，
  已派发后动作超时/未知不换通道重试；
- 执行入口实际调用 S4 `run_with_assets` / `verify_template` → S3 只读工作流，
  保留原 `trace.json`、证据窗口、成本记录与 `execution_guard` 台账合同；
- 裁决按独立预期核对：无独立需求来源/预期时明确转 AI；篡改/错误关联被识别为冲突；
- 提供本地隔离一键演示 `demo` 与 Playwright/真实 SDK 对照 `compare`，仅比较
  UTF-8 返回字节，不伪造或宣称 Token 节省。

用法：
    python scripts/hybrid_entry.py plan --store store.json --project P --environment E --version V
    python scripts/hybrid_entry.py run ... --channel local-playwright
    python scripts/hybrid_entry.py verify ... --requirement-source SRC --expected-target 值
    python scripts/hybrid_entry.py audit --trace-dir <运行目录> --questionnaire-id Q-1002 \
        --requirement-source SRC --expected-target 值
    python scripts/hybrid_entry.py evidence --trace-dir <运行目录> --step 01-open-list \
        --target row=Q-1002
    python scripts/hybrid_entry.py demo [--channel ego-browser] [--out-dir <新目录>]
    python scripts/hybrid_entry.py compare [--out-dir <新目录>]
"""
from __future__ import annotations

import argparse
import copy
import html
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ego_browser_channel as ego  # noqa: E402
import evidence_window as ew  # noqa: E402
import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

REPORT_SCHEMA = "hybrid-entry-report/1"
PLAN_SCHEMA = "hybrid-asset-plan/1"
ADJUDICATION_SCHEMA = "hybrid-adjudication/1"
EVIDENCE_COMPARE_SCHEMA = "hybrid-evidence-compare/1"
DEMO_SCHEMA = "hybrid-demo-report/1"
COMPARE_SCHEMA = "hybrid-channel-compare/1"
TOOL_VERSION = "1.0"
DEFAULT_CHANNEL = rw.DEFAULT_BROWSER_CHANNEL  # local-playwright
CHANNELS = (DEFAULT_CHANNEL, ego.CHANNEL_EGO, "auto")
DEFAULT_PARTIAL_MAX_LINES = 1
DEFAULT_PARTIAL_MAX_BYTES = 24


def _canonical_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _write_json_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _normalize_channel(channel):
    if channel not in CHANNELS:
        raise ego.ChannelInputError(f"未知通道：{channel!r}，可选 {', '.join(CHANNELS)}")
    return channel


def _channel_source(channel, channel_origin):
    if channel_origin in ("default", "explicit_argument"):
        return channel_origin
    return "default" if channel == DEFAULT_CHANNEL else "explicit_argument"


def _validate_expectation(requirement_source, expected_target, *, workflow_id=rw.WORKFLOW_ID,
                          expected_status=None):
    """独立预期必须成对出现；只用调用方显式输入，绝不用观测值补齐。"""
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        if requirement_source is None and expected_status is None and expected_target is None:
            return None
        if expected_target is not None:
            raise hts.TemplateInputError(
                "状态核对的独立裁决/复验不得使用旧操作的 expected_target",
                code="invalid_expectation",
            )
        if requirement_source is None or expected_status is None:
            raise hts.TemplateInputError(
                "状态核对独立裁决需同时提供 requirement_source 与 expected_status",
                code="invalid_expectation",
            )
        return (
            hts._validate_requirement_source(requirement_source),
            hts._validate_expected_status(expected_status),
        )
    if expected_status is not None:
        raise hts.TemplateInputError(
            "旧关联目标操作不得使用状态 expected_status", code="invalid_expectation"
        )
    if requirement_source is None and expected_target is None:
        return None
    if requirement_source is None or expected_target is None:
        raise hts.TemplateInputError(
            "独立裁决需同时提供 requirement_source 与 expected_target",
            code="invalid_expectation",
        )
    return (
        hts._validate_requirement_source(requirement_source),
        hts._validate_expected_target(expected_target),
    )


def plan_asset(store_path, *, project, environment, version, workflow_id=rw.WORKFLOW_ID):
    """只读规划：按绑定匹配资产，仅 verified 模板可被采用，其余明确走探索。"""
    project = hts._binding(project, "project")
    environment = hts._binding(environment, "environment")
    version = hts._binding(version, "version")
    defn = hts._definition(workflow_id)
    store = hts.load_store(store_path)
    template_id = hts._template_id(project, environment, version, defn)
    match = next((item for item in store["templates"] if item["template_id"] == template_id), None)
    other_binding = any(
        item["workflow_id"] == defn["workflow_id"] and item["template_id"] != template_id
        for item in store["templates"]
    )
    if match is None:
        decision = "explore"
        reason = "cross_binding_only" if other_binding else "no_template"
        status_before = None
        matched_id = None
    elif match["status"] == "verified":
        decision = "use_verified_template"
        reason = "verified_template_match"
        status_before = "verified"
        matched_id = template_id
    elif match["status"] == "candidate":
        decision = "explore"
        reason = "candidate_not_verified"
        status_before = "candidate"
        matched_id = template_id
    else:
        decision = "explore"
        reason = "template_disabled"
        status_before = "disabled"
        matched_id = template_id
    return {
        "schema": PLAN_SCHEMA,
        "project": project,
        "environment": environment,
        "version": version,
        "workflow_id": defn["workflow_id"],
        "workflow_version": defn["workflow_version"],
        "template_version": defn["template_version"],
        "asset_decision": decision,
        "matched_template_id": matched_id,
        "template_status_before": status_before,
        "reason": reason,
        "policy": "asset_first_verified_only",
        "store_read_only": True,
    }


def _adjudicate_status_trace(trace_file, trace, root, *, questionnaire_id, requirement_source,
                             expected_status):
    """状态只读核对的独立裁决：复用 S6 报告，未知/矛盾/临时变化/缺失转 AI。"""
    import questionnaire_status_check as qsc  # 懒加载避免循环
    expectation = _validate_expectation(
        requirement_source, None, workflow_id=rw.STATUS_WORKFLOW_ID,
        expected_status=expected_status,
    )
    status = trace.get("status") if isinstance(trace, dict) else None
    codes = hts._handoff_codes(trace) if isinstance(trace, dict) else []
    adjudication = {
        "schema": ADJUDICATION_SCHEMA,
        "performed": False,
        "verdict": None,
        "reason": None,
        "workflow_id": rw.STATUS_WORKFLOW_ID,
        "independent_expectation": expectation is not None,
        "requirement_source": expectation[0] if expectation else None,
        "requirement_source_role": "identifier_only",
        "requirement_source_verified": False,
        "criterion": ({"field": "status_observations", "equals": expectation[1]}
                      if expectation else None),
        "scope": "single_readonly_observation_questionnaire_status",
        "business_pass_claimed": False,
        "collectible_claimed": False,
        "handoff_to_ai": False,
        "handoff_reason_codes": list(codes),
        "trace_status": status,
        "stopped_at": trace.get("stopped_at") if isinstance(trace, dict) else None,
        "trace_sha256": hts._sha256_file(trace_file),
        "evidence_digest": None,
        "content_digest": None,
        "observed": None,
        "consistency": None,
        "status_check": None,
        "note": None,
    }
    try:
        report = qsc.assess_status_trace(root, questionnaire_id=questionnaire_id)
    except hts.TemplateInputError:
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "evidence_invalid",
            "handoff_to_ai": True,
            "note": "状态核对轨迹不可读或证据结构非法，证据不可采信，转 AI 复核",
        })
        return adjudication
    summary = hts._status_report_summary(report)
    outcome = report.get("outcome")
    adjudication["status_check"] = summary
    adjudication["observed"] = {
        "questionnaire_id": report.get("questionnaire_id"),
        "object_id": report.get("object_id"),
        "list_status": report.get("list_status"),
        "detail_status": report.get("detail_status"),
        "comparable": report.get("comparable"),
        "comparison": report.get("comparison"),
        "outcome": outcome,
    }
    adjudication["consistency"] = {
        "schema": qsc.SCHEMA,
        "status": outcome,
        "reason": report.get("reason"),
        "reasons": list(report.get("follow_up_codes") or []),
    }
    try:
        evidence = hts.validate_trace_evidence(trace, root) if isinstance(trace, dict) else None
    except hts.TemplateInputError:
        evidence = None
    if evidence is not None:
        adjudication["evidence_digest"] = hts._evidence_digest(
            trace.get("run_id"), trace.get("round_id"),
            adjudication["trace_sha256"], evidence["content_digest"],
        )
        adjudication["content_digest"] = evidence["content_digest"]
    if outcome == "evidence_insufficient":
        adjudication.update({
            "performed": True,
            "verdict": "unknown",
            "reason": report.get("reason") or "evidence_insufficient",
            "handoff_to_ai": True,
            "note": "状态核对证据不足或采集未完成，不比较状态、不凭空生成状态，转 AI/人工复核",
        })
        return adjudication
    if outcome == "object_mismatch":
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": report.get("reason") or "object_mismatch",
            "handoff_to_ai": True,
            "note": "请求/列表/详情对象错配，不比较状态，转 AI/人工复核对象身份",
        })
        return adjudication
    if outcome == "status_missing":
        adjudication.update({
            "performed": True,
            "verdict": "unknown",
            "reason": report.get("reason") or "status_missing",
            "handoff_to_ai": True,
            "note": "列表或详情状态缺失/空白/重复，缺失不生成状态，转 AI/人工核实页面与读回范围",
        })
        return adjudication
    if outcome == "unknown_status_word":
        adjudication.update({
            "performed": True,
            "verdict": "unknown",
            "reason": "unknown_status_word",
            "handoff_to_ai": True,
            "note": "存在未知状态词，无法确认语义可比，不比较、不判通过，转 AI/人工确认词表后复核",
        })
        return adjudication
    if outcome == "contradiction":
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "list_detail_status_contradiction",
            "handoff_to_ai": True,
            "note": "同对象且语义可比的稳定状态不一致（矛盾候选），保留两侧证据转 AI/人工复核，不据列表状态判可收卷",
        })
        return adjudication
    if outcome == "transient_change":
        adjudication.update({
            "performed": True,
            "verdict": "unknown",
            "reason": "transient_status_difference",
            "handoff_to_ai": True,
            "note": "两侧状态不一致且含临时/过渡状态，不判稳定矛盾，转 AI/人工待稳定后重核",
        })
        return adjudication
    if outcome != "consistent":
        adjudication.update({
            "performed": True,
            "verdict": "unknown",
            "reason": report.get("reason") or "status_outcome_unknown",
            "handoff_to_ai": True,
            "note": "状态核对结果未知，不构成通过，转 AI/人工复核",
        })
        return adjudication
    if expectation is None:
        adjudication.update({
            "verdict": "pending_independent_expectation",
            "reason": "independent_expectation_missing",
            "handoff_to_ai": True,
            "note": "状态核对完成但未提供独立需求来源与预期，转 AI 按独立预期裁决，不构成业务通过或可收卷",
        })
        return adjudication
    check = hts._status_expectation_result(report, expectation[1])
    adjudication["expectation"] = check
    if check["matched"]:
        adjudication.update({
            "performed": True,
            "verdict": "passed",
            "reason": "independent_expectation_matched",
            "handoff_to_ai": False,
            "note": "仅核对调用方显式预期（outcome/list_status/detail_status）与本次状态只读观察一致；requirement_source 仅为来源标识，未读取或核实需求原文，不判定可收卷，不代签业务通过",
        })
    else:
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "requirement_conflict",
            "handoff_to_ai": True,
            "note": "状态只读观察与独立需求预期不一致，转 AI 复核",
        })
    return adjudication


def adjudicate_trace(trace_dir, *, questionnaire_id, target_label=rw.DEFAULT_TARGET_LABEL,
                     requirement_source=None, expected_target=None, workflow_id=None,
                     expected_status=None):
    """按独立预期核对一次只读采集：先核证据完整性，再核预期；不把观测当预期。

    支持两项操作：未显式传 workflow_id 时按 trace.workflow.id 识别；旧操作字段与结果保持原样。
    """
    root = Path(trace_dir).resolve()
    trace_file = root / "trace.json"
    if not trace_file.is_file():
        raise hts.TemplateInputError("运行目录缺少 trace.json", code="invalid_trace_dir")
    try:
        trace = json.loads(trace_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise hts.TemplateInputError("trace.json 不可读", code="invalid_trace_dir") from None
    if workflow_id is None:
        trace_wf = trace.get("workflow") if isinstance(trace, dict) else None
        detected = trace_wf.get("id") if isinstance(trace_wf, dict) else None
        workflow_id = (detected if detected in rw.SUPPORTED_WORKFLOWS else rw.WORKFLOW_ID)
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        if expected_target is not None:
            raise hts.TemplateInputError(
                "状态核对的独立裁决不得使用旧操作的 expected_target",
                code="invalid_expectation",
            )
        return _adjudicate_status_trace(
            trace_file, trace, root, questionnaire_id=questionnaire_id,
            requirement_source=requirement_source, expected_status=expected_status,
        )
    params = rw.validate_parameters(
        {"questionnaire_id": questionnaire_id, "target_label": target_label},
        workflow_id=rw.WORKFLOW_ID,
    )
    expectation = _validate_expectation(requirement_source, expected_target)
    if workflow_id != rw.WORKFLOW_ID:
        raise hts.TemplateInputError(f"未知工作流：{workflow_id!r}", code="unknown_workflow")
    status = trace.get("status") if isinstance(trace, dict) else None
    codes = hts._handoff_codes(trace) if isinstance(trace, dict) else []
    result_obj = trace.get("result") if isinstance(trace, dict) and isinstance(trace.get("result"), dict) else {}
    workflow = trace.get("workflow") if isinstance(trace, dict) and isinstance(trace.get("workflow"), dict) else {}
    trace_params = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    observed = {
        "questionnaire_id": result_obj.get("questionnaire_id") or trace_params.get("questionnaire_id"),
        "target_label": result_obj.get("target_label") or trace_params.get("target_label"),
        "linked_target": result_obj.get("linked_target"),
    }
    adjudication = {
        "schema": ADJUDICATION_SCHEMA,
        "performed": False,
        "verdict": None,
        "reason": None,
        "independent_expectation": expectation is not None,
        "requirement_source": expectation[0] if expectation else None,
        "requirement_source_role": "identifier_only",
        "requirement_source_verified": False,
        "criterion": ({"field": "linked_target", "equals": expectation[1]}
                      if expectation else None),
        "scope": "single_readonly_observation_linked_target",
        "business_pass_claimed": False,
        "handoff_to_ai": False,
        "handoff_reason_codes": list(codes),
        "trace_status": status,
        "stopped_at": trace.get("stopped_at") if isinstance(trace, dict) else None,
        "trace_sha256": hts._sha256_file(trace_file),
        "evidence_digest": None,
        "content_digest": None,
        "observed": observed,
        "consistency": None,
        "note": None,
    }

    if not isinstance(trace, dict) or trace.get("schema") != rw.SCHEMA:
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "evidence_invalid",
            "handoff_to_ai": True,
            "note": "trace 结构或 schema 非法，证据不可采信，转 AI 复核",
        })
        return adjudication

    if status != "ok":
        unknown = status == "blocked" or any(code in hts._UNKNOWN_REASON_CODES for code in codes)
        adjudication.update({
            "performed": False,
            "verdict": "unknown" if unknown else "failed",
            "reason": "run_unknown" if unknown else "run_failed",
            "handoff_to_ai": True,
            "note": "采集未完成（阻断/转交），不能按独立预期下结论，保留现场转 AI 处理",
        })
        return adjudication

    try:
        evidence = hts.validate_trace_evidence(trace, root)
    except hts.TemplateInputError as exc:
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "evidence_invalid",
            "handoff_to_ai": True,
            "evidence_error": getattr(exc, "code", None) or "evidence_invalid",
            "note": "快照/证据窗口指纹或字节不一致（疑似篡改），证据不可采信，转 AI 复核",
        })
        return adjudication

    digest = hts._evidence_digest(
        trace.get("run_id"), trace.get("round_id"),
        adjudication["trace_sha256"], evidence["content_digest"],
    )
    adjudication["evidence_digest"] = digest
    adjudication["content_digest"] = evidence["content_digest"]

    ok, why = hts._match_definition(trace, hts._definition(rw.WORKFLOW_ID))
    if not ok:
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "template_mismatch",
            "handoff_to_ai": True,
            "note": f"采集轨迹与固定只读模板不一致（{why}），转 AI 复核",
        })
        return adjudication
    if (trace_params.get("questionnaire_id") != params["questionnaire_id"]
            or trace_params.get("target_label") != params["target_label"]):
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "parameter_mismatch",
            "handoff_to_ai": True,
            "note": "轨迹参数与请求对象/字段不一致（疑似错误关联），转 AI 复核",
        })
        return adjudication

    consistency = hts.assess_result_consistency(
        trace, root, questionnaire_id=params["questionnaire_id"],
        target_label=params["target_label"],
    )
    adjudication["observed"] = consistency["observed"]
    adjudication["consistency"] = {
        key: consistency.get(key) for key in ("schema", "status", "reason", "reasons", "raw", "summary")
    }
    if consistency["status"] == "contradiction":
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "result_evidence_contradiction",
            "handoff_to_ai": True,
            "note": "结果摘要与原始末步证据/请求/步骤状态矛盾（原始证据冲突，非业务预期不一致），转 AI 复核",
        })
        return adjudication
    if consistency["status"] == "insufficient":
        adjudication.update({
            "performed": True,
            "verdict": "unknown",
            "reason": "evidence_insufficient",
            "handoff_to_ai": True,
            "note": "原始末步证据无法无损核对（缺失、清洗截断、重名、空值或歧义），证据不足不构成通过，转 AI/人工复核",
        })
        return adjudication

    if expectation is None:
        adjudication.update({
            "verdict": "pending_independent_expectation",
            "reason": "independent_expectation_missing",
            "handoff_to_ai": True,
            "note": "采集完成但未提供独立需求来源与预期，转 AI 按独立预期裁决，不构成业务通过",
        })
        return adjudication

    if consistency["observed"].get("linked_target") == expectation[1]:
        adjudication.update({
            "performed": True,
            "verdict": "passed",
            "reason": "independent_expectation_matched",
            "handoff_to_ai": False,
            "note": "仅核对调用方显式预期值 linked_target 单项；requirement_source 仅为来源标识，未读取或核实需求原文，不替代完整需求裁决，不代签业务通过",
        })
    else:
        adjudication.update({
            "performed": True,
            "verdict": "conflict",
            "reason": "requirement_conflict",
            "handoff_to_ai": True,
            "note": "页面观测的关联目标与独立需求预期不一致（错误关联/实现偏差候选），转 AI 复核",
        })
    return adjudication


def _view(window):
    targets = window.get("targets") or []
    first = targets[0] if targets else {}
    return {
        "output_bytes": window.get("output_bytes"),
        "coverage_status": (window.get("coverage") or {}).get("status"),
        "complete": bool((window.get("coverage") or {}).get("complete")),
        "needs_expand": bool(window.get("needs_expand")),
        "expand_reason_codes": [item.get("code") for item in window.get("expand_reasons") or []],
        "target_status": first.get("status"),
        "target_match_count": first.get("match_count"),
        "truncated": bool(window.get("truncated")),
        "line_range": window.get("line_range"),
    }


def expand_evidence(evidence_dir, rel_path, target, *, partial_max_lines=DEFAULT_PARTIAL_MAX_LINES,
                    partial_max_bytes=DEFAULT_PARTIAL_MAX_BYTES):
    """同一页面的完整/局部/扩读返回量比较；只报告 UTF-8 字节，不宣称 Token 节省。"""
    if not isinstance(target, str) or not target.strip():
        raise ValueError("target 不能为空")
    snap = ew.read_snapshot(evidence_dir, rel_path)
    total_lines = snap["total_lines"]
    total_bytes = snap["input_bytes"]
    if total_lines <= 0:
        raise ValueError("快照为空，无法比较完整与局部返回量")
    full = ew.build_window(
        evidence_dir, rel_path, targets=[target], start_line=1, end_line=total_lines,
        context_lines=0, max_lines=total_lines, max_bytes=max(total_bytes, 1),
    )
    partial = ew.build_window(
        evidence_dir, rel_path, targets=[target], start_line=1, end_line=total_lines,
        context_lines=0, max_lines=partial_max_lines, max_bytes=partial_max_bytes,
    )
    expanded = ew.build_window(
        evidence_dir, rel_path, targets=[target], start_line=1, end_line=total_lines,
        context_lines=0, max_lines=total_lines, max_bytes=max(total_bytes, 1),
    )
    full_view, partial_view, expanded_view = _view(full), _view(partial), _view(expanded)
    return {
        "schema": EVIDENCE_COMPARE_SCHEMA,
        "snapshot_ref": snap["path"],
        "target": target,
        "snapshot": {
            "input_bytes": total_bytes,
            "total_lines": total_lines,
            "sha256": snap["sha256"],
            "encoding": snap.get("encoding"),
        },
        "full": full_view,
        "partial": partial_view,
        "expanded": expanded_view,
        "byte_comparison": {
            "full_output_bytes": full_view["output_bytes"],
            "partial_output_bytes": partial_view["output_bytes"],
            "expanded_output_bytes": expanded_view["output_bytes"],
            "partial_saved_bytes_vs_full": full_view["output_bytes"] - partial_view["output_bytes"],
            "partial_is_smaller_than_full": partial_view["output_bytes"] < full_view["output_bytes"],
            "full_equals_snapshot_input_bytes": full_view["output_bytes"] == total_bytes,
            "expanded_equals_full": expanded_view["output_bytes"] == full_view["output_bytes"],
        },
        "needs_expand_then_resolved": {
            "partial_needs_expand": partial_view["needs_expand"],
            "partial_expand_reason_codes": partial_view["expand_reason_codes"],
            "expanded_needs_expand": expanded_view["needs_expand"],
            "expanded_coverage_status": expanded_view["coverage_status"],
            "target_present_after_expand": expanded_view["target_status"] == "present",
        },
        "model_usage": {
            "available": False,
            "source": None,
            "note": "未采集真实模型输入/输出 Token，无法计算模型用量",
        },
        "token_savings_reported": False,
        "note": "仅比较同一页面的脱敏快照完整与局部 UTF-8 返回字节；缺真实模型用量，不报告 Token 节省",
    }


def deliver_evidence(evidence_dir, rel_path, targets=None, assertions=None, *, require_full=False,
                     context_lines=ew.DEFAULT_CONTEXT_LINES, max_lines=None, max_bytes=None):
    """默认模型回传入口：复用 evidence_window.deliver_snapshot，程序内决定扩读，只返回一份最终正文。"""
    return ew.deliver_snapshot(
        evidence_dir, rel_path, targets=targets, assertions=assertions,
        require_full=require_full, context_lines=context_lines,
        max_lines=max_lines, max_bytes=max_bytes,
    )


def _evidence_contract_summary(trace, out_path):
    steps = trace.get("steps") if isinstance(trace.get("steps"), list) else []
    windows = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        evidence = step.get("evidence") if isinstance(step.get("evidence"), dict) else {}
        targets = evidence.get("targets") if isinstance(evidence.get("targets"), list) else []
        windows.append({
            "step_id": step.get("step_id"),
            "status": step.get("status"),
            "snapshot_ref": evidence.get("snapshot_ref"),
            "window_ref": evidence.get("window_ref"),
            "snapshot_sha256": evidence.get("snapshot_sha256"),
            "input_bytes": evidence.get("input_bytes"),
            "output_bytes": evidence.get("output_bytes"),
            "coverage": evidence.get("coverage"),
            "needs_expand": evidence.get("needs_expand"),
            "targets": [
                {"target": item.get("target"), "status": item.get("status"),
                 "match_count": item.get("match_count")}
                for item in targets if isinstance(item, dict)
            ],
        })
    artifacts = trace.get("artifacts") if isinstance(trace.get("artifacts"), dict) else {}
    return {
        "trace_schema": trace.get("schema"),
        "trace_ref": "trace.json",
        "workflow_id": (trace.get("workflow") or {}).get("id"),
        "workflow_version": (trace.get("workflow") or {}).get("version"),
        "parameters": (trace.get("workflow") or {}).get("parameters"),
        "step_count": len(steps),
        "steps_ok": bool(steps) and all(step.get("status") == "ok" for step in steps if isinstance(step, dict)),
        "evidence_windows": windows,
        "guard": {
            "target": (trace.get("guard") or {}).get("target"),
            "state_ref": (trace.get("guard") or {}).get("state_ref"),
        },
        "network_policy": trace.get("network_policy"),
        "artifacts": {
            "guard_state_ref": artifacts.get("guard_state_ref"),
            "cost_records_ref": artifacts.get("cost_records_ref"),
            "cost_phase_summary_ref": artifacts.get("cost_phase_summary_ref"),
            "cost_summary_ref": artifacts.get("cost_summary_ref"),
        },
        "present_in_out_dir": {
            "trace_json": (out_path / "trace.json").is_file(),
            "cost_records": (out_path / "cost-records.jsonl").is_file(),
            "cost_phase_summary": (out_path / "cost-phase-summary.json").is_file(),
            "cost_summary": (out_path / "cost-summary.json").is_file(),
            "guard_state_local": (out_path / "execution-guard.json").is_file(),
            "windows_dir": (out_path / "windows").is_dir(),
            "evidence_dir": (out_path / "evidence").is_dir(),
        },
    }


def _observability_summary(out_path):
    records = []
    records_path = out_path / "cost-records.jsonl"
    if records_path.is_file():
        for line in records_path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip():
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
    returned_bytes = sum(
        int(item.get("returned_bytes") or 0) for item in records
        if isinstance(item, dict) and isinstance(item.get("returned_bytes"), int)
    )
    tokens_info = {"available": False, "measurement_kind": "unavailable", "total_measured": None}
    summary_path = out_path / "cost-summary.json"
    if summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8-sig"))
            runs = summary.get("runs") if isinstance(summary.get("runs"), dict) else {}
            first = next(iter(runs.values()), None)
            if isinstance(first, dict) and isinstance(first.get("tokens"), dict):
                tokens = first["tokens"]
                kind = tokens.get("measurement_kind")
                measured = tokens.get("total_measured")
                tokens_info = {
                    "available": measured is not None and kind not in (None, "unavailable"),
                    "measurement_kind": kind,
                    "total_measured": measured,
                }
        except (OSError, ValueError):
            pass
    return {
        "reuses_existing_ledgers": True,
        "parallel_ledger_created": False,
        "cost_records_ref": "cost-records.jsonl" if records_path.is_file() else None,
        "cost_summary_ref": "cost-summary.json" if summary_path.is_file() else None,
        "cost_phase_summary_ref": (
            "cost-phase-summary.json" if (out_path / "cost-phase-summary.json").is_file() else None
        ),
        "cost_records": len(records),
        "returned_bytes_total": returned_bytes,
        "model_usage": tokens_info,
        "token_savings_reported": False,
        "note": "复用既有 S1 成本记录、S2 证据窗口与 execution_guard 台账合同，不新建平行台账；缺真实模型用量不报告 Token 节省",
    }


def _channel_section(channel, channel_origin, channel_report):
    return {
        "requested": channel_report.get("channel_requested"),
        "requested_with_source": _channel_source(channel, channel_origin),
        "playwright_default": channel == DEFAULT_CHANNEL,
        "selected": channel_report.get("channel_selected"),
        "used": channel_report.get("channel_used"),
        "fallback": channel_report.get("fallback"),
        "probe": channel_report.get("probe"),
        "ego": channel_report.get("ego"),
        "channel_report_ref": "channel-report.json",
        "adjudication": channel_report.get("adjudication"),
    }


def _handoff_run(result, adjudication):
    run_status = result.get("run_status")
    mode = result.get("mode")
    reason_codes = []
    if run_status != "ok":
        reason_codes.extend(result.get("handoff_reason_codes") or [])
        if not reason_codes:
            reason_codes.append(result.get("reason") or "run_not_ok")
    if result.get("template_invalidated"):
        reason_codes.append("template_disabled_after_failure")
    adj_reason = adjudication.get("reason")
    to_ai = False
    next_action = "none"
    if run_status != "ok":
        to_ai = True
        next_action = "handoff_to_ai_review_failure_or_handoff_preserve_scene"
        if result.get("template_invalidated"):
            next_action = "handoff_to_ai_review_failure_and_verified_asset_disabled"
    elif mode == "explore":
        to_ai = True
        next_action = "handoff_to_ai_or_independent_round_verify_candidate"
        reason_codes.append("explore_candidate_not_verified")
    elif adjudication.get("handoff_to_ai"):
        to_ai = True
        next_action = "handoff_to_ai_review_conflict_or_missing_expectation"
        if adj_reason:
            reason_codes.append(adj_reason)
    deduped = []
    for code in reason_codes:
        if code and code not in deduped:
            deduped.append(code)
    if to_ai and not deduped:
        deduped.append(adj_reason or "handoff_to_ai")
    return {
        "to_ai": to_ai,
        "reason_codes": deduped,
        "next_action": next_action,
        "business_verdict_claimed": False,
    }


def _handoff_verify(verify_result):
    promoted = bool(verify_result.get("promoted"))
    codes = []
    if not promoted:
        if verify_result.get("handoff_reason_codes"):
            codes.extend(verify_result["handoff_reason_codes"])
        if verify_result.get("reason") and verify_result["reason"] not in codes:
            codes.append(verify_result["reason"])
    return {
        "to_ai": not promoted,
        "reason_codes": codes,
        "next_action": (
            "verified_template_available_for_run"
            if promoted else "handoff_to_ai_review_verification_failure_or_conflict"
        ),
        "business_verdict_claimed": False,
    }


def _execute_with_channel(store_path, *, action, project, environment, version, base_url,
                          questionnaire_id, target_label, run_id, round_id, out_dir,
                          workflow_id, timeout_ms, allowed_origins, facts_store, guard_state,
                          channel, channel_origin, probe_timeout_s, probe_outcome,
                          driver_runner, requirement_source=None, expected_target=None,
                          expected_status=None, reuse_trace_dir=None):
    _normalize_channel(channel)
    _validate_expectation(requirement_source, expected_target, workflow_id=workflow_id,
                          expected_status=expected_status)
    if action == "verify" and reuse_trace_dir is not None:
        raise hts.TemplateInputError(
            "独立复验不得复用同轮证据（必须新 run/round 实际运行）",
            code="independent_verification_requires_new_round",
        )
    plan = plan_asset(
        store_path, project=project, environment=environment, version=version,
        workflow_id=workflow_id,
    )
    if action == "verify":
        if plan["matched_template_id"] is None:
            code = "cross_project_rejected" if plan["reason"] == "cross_binding_only" else "candidate_not_found"
            message = ("模板绑定项目/环境/版本不匹配，跨项目不得晋级"
                       if code == "cross_project_rejected" else "未找到可复验的模板候选")
            raise hts.TemplateInputError(message, code=code)
        if plan["template_status_before"] != "candidate":
            raise hts.TemplateInputError(
                f"模板状态为 {plan['template_status_before']}，仅 candidate 可独立复验晋级",
                code="template_not_candidate",
            )
    captured = {}
    out_path = Path(out_dir).resolve()

    def _runner(**kwargs):
        if action == "verify":
            result = hts.verify_template(
                store_path, project=project, environment=environment, version=version,
                requirement_source=requirement_source, expected_target=expected_target,
                expected_status=expected_status,
                facts_store=facts_store, **kwargs,
            )
        else:
            result = hts.run_with_assets(
                store_path, project=project, environment=environment, version=version,
                facts_store=facts_store, reuse_trace_dir=reuse_trace_dir, **kwargs,
            )
        captured["result"] = result
        trace_file = Path(kwargs["out_dir"]).resolve() / "trace.json"
        captured["trace"] = json.loads(trace_file.read_text(encoding="utf-8-sig"))
        return captured["trace"]

    channel_result = ego.run_channel_workflow(
        base_url=base_url, questionnaire_id=questionnaire_id, target_label=target_label,
        run_id=run_id, round_id=round_id, out_dir=out_dir, workflow_id=workflow_id,
        guard_state=guard_state, timeout_ms=timeout_ms, allowed_origins=allowed_origins,
        channel=channel, probe_timeout_s=probe_timeout_s, probe_outcome=probe_outcome,
        workflow_runner=_runner, driver_runner=driver_runner,
    )
    channel_report = channel_result["channel_report"]
    result = captured["result"]
    trace = captured["trace"]
    channel_section = _channel_section(channel, channel_origin, channel_report)
    evidence_contract = _evidence_contract_summary(trace, out_path)
    observability = _observability_summary(out_path)

    if action == "verify":
        expected = captured.get("expected_expectation") or _validate_expectation(
            requirement_source, expected_target, workflow_id=workflow_id,
            expected_status=expected_status,
        )
        validation = adjudicate_trace(
            out_path, questionnaire_id=questionnaire_id, target_label=target_label,
            requirement_source=requirement_source, expected_target=expected_target,
            workflow_id=workflow_id, expected_status=expected_status,
        )
        adjudication = {
            "schema": ADJUDICATION_SCHEMA,
            "performed": bool(validation.get("performed")),
            "verdict": result.get("verdict"),
            "reason": result.get("reason"),
            "promoted": bool(result.get("promoted")),
            "workflow_id": workflow_id,
            "independent_expectation": True,
            "requirement_source": result.get("requirement_ref"),
            "criterion": result.get("criterion"),
            "scope": "independent_round_template_verification",
            "business_pass_claimed": False,
            "handoff_to_ai": not bool(result.get("promoted")),
            "handoff_reason_codes": list(result.get("handoff_reason_codes") or []),
            "trace_status": result.get("run_status"),
            "trace_sha256": result.get("trace_sha256"),
            "evidence_digest": result.get("evidence_digest"),
            "content_digest": result.get("content_digest"),
            "observed": validation.get("observed"),
            "status_check": result.get("status_check"),
            "recheck": {
                "verdict": validation.get("verdict"),
                "reason": validation.get("reason"),
            },
            "note": "独立轮次实际运行并按独立需求预期核对；仅 candidate 可晋级，不代签完整业务通过",
        }
        execution = {
            "mode": "verify",
            "promoted": bool(result.get("promoted")),
            "verdict": result.get("verdict"),
            "reason": result.get("reason"),
            "template_id": result.get("template_id"),
            "template_status_before": plan.get("template_status_before"),
            "template_status_after": result.get("template_status"),
            "run_status": result.get("run_status"),
            "trace_ref": result.get("trace_ref"),
            "trace_sha256": result.get("trace_sha256"),
            "evidence_digest": result.get("evidence_digest"),
            "content_digest": result.get("content_digest"),
            "handoff_reason_codes": list(result.get("handoff_reason_codes") or []),
            "requirement_ref": result.get("requirement_ref"),
            "criterion": result.get("criterion"),
            "status_check": result.get("status_check"),
            "template": result.get("template"),
            "environment_facts": result.get("environment_facts"),
            "evidence_contract": evidence_contract,
        }
        handoff = _handoff_verify(result)
        report_plan = dict(plan)
        report_plan["operation"] = "independent_verification"
        report_plan["requires_candidate"] = True
        report_plan["expected_criterion"] = expected[1] if expected else None
    else:
        adjudication = adjudicate_trace(
            out_path, questionnaire_id=questionnaire_id, target_label=target_label,
            requirement_source=requirement_source, expected_target=expected_target,
            workflow_id=workflow_id, expected_status=expected_status,
        )
        execution = {
            "mode": result.get("mode"),
            "template_hit": bool(result.get("template_hit")),
            "template_id": result.get("template_id"),
            "template_status_before": result.get("template_status_before"),
            "template_status_after": result.get("template_status_after"),
            "template_invalidated": bool(result.get("template_invalidated")),
            "run_status": result.get("run_status"),
            "reason": result.get("reason"),
            "trace_ref": result.get("trace_ref"),
            "trace_sha256": result.get("trace_sha256"),
            "evidence_digest": result.get("evidence_digest"),
            "content_digest": result.get("content_digest"),
            "handoff_reason_codes": list(result.get("handoff_reason_codes") or []),
            "status_check": result.get("status_check"),
            "evidence_reused": bool(result.get("evidence_reused")),
            "same_round_evidence": result.get("same_round_evidence"),
            "hit_savings": result.get("hit_savings"),
            "candidate": result.get("candidate"),
            "template": result.get("template"),
            "environment_facts": result.get("environment_facts"),
            "evidence_contract": evidence_contract,
        }
        handoff = _handoff_run(result, adjudication)
        report_plan = dict(plan)

    report = {
        "schema": REPORT_SCHEMA,
        "tool_version": TOOL_VERSION,
        "action": action,
        "binding": {
            "project": plan["project"],
            "environment": plan["environment"],
            "version": plan["version"],
            "workflow_id": plan["workflow_id"],
            "workflow_version": plan["workflow_version"],
            "template_version": plan["template_version"],
        },
        "guard_state_external": bool(guard_state),
        "channel": channel_section,
        "plan": report_plan,
        "execution": execution,
        "adjudication": adjudication,
        "handoff": handoff,
        "observability": observability,
        "report_ref": "entry-report.json",
        "channel_report_ref": "channel-report.json",
        "trace_ref": "trace.json",
    }
    _write_json_atomic(out_path / "entry-report.json", report)
    return report


def run_entry(store_path, *, project, environment, version, base_url, questionnaire_id,
              target_label=rw.DEFAULT_TARGET_LABEL, run_id, round_id, out_dir,
              workflow_id=rw.WORKFLOW_ID, timeout_ms=rw.DEFAULT_TIMEOUT_MS,
              allowed_origins=None, facts_store=None, guard_state=None,
              channel=DEFAULT_CHANNEL, channel_origin=None,
              probe_timeout_s=ego.DEFAULT_PROBE_TIMEOUT_S, requirement_source=None,
              expected_target=None, expected_status=None, reuse_trace_dir=None,
              probe_outcome=None, driver_runner=None):
    """统一生产运行入口：规划资产 → 显式通道 → 只读工作流执行 → 独立预期裁决。"""
    return _execute_with_channel(
        store_path, action="run", project=project, environment=environment, version=version,
        base_url=base_url, questionnaire_id=questionnaire_id, target_label=target_label,
        run_id=run_id, round_id=round_id, out_dir=out_dir, workflow_id=workflow_id,
        timeout_ms=timeout_ms, allowed_origins=allowed_origins, facts_store=facts_store,
        guard_state=guard_state, channel=channel, channel_origin=channel_origin,
        probe_timeout_s=probe_timeout_s, probe_outcome=probe_outcome,
        driver_runner=driver_runner, requirement_source=requirement_source,
        expected_target=expected_target, expected_status=expected_status,
        reuse_trace_dir=reuse_trace_dir,
    )


def verify_entry(store_path, *, project, environment, version, base_url, questionnaire_id,
                 target_label=rw.DEFAULT_TARGET_LABEL, run_id, round_id, out_dir,
                 requirement_source, expected_target=None, workflow_id=rw.WORKFLOW_ID,
                 expected_status=None, timeout_ms=rw.DEFAULT_TIMEOUT_MS,
                 allowed_origins=None, facts_store=None,
                 guard_state=None, channel=DEFAULT_CHANNEL, channel_origin=None,
                 probe_timeout_s=ego.DEFAULT_PROBE_TIMEOUT_S, probe_outcome=None,
                 driver_runner=None):
    """统一生产复验入口：独立轮次经显式通道实际运行并按独立预期决定是否晋级。"""
    expectation = _validate_expectation(
        requirement_source, expected_target, workflow_id=workflow_id,
        expected_status=expected_status,
    )
    if requirement_source is None or expectation is None:
        raise hts.TemplateInputError(
            "独立复验需提供 requirement_source 与对应操作的独立预期",
            code="invalid_expectation",
        )
    return _execute_with_channel(
        store_path, action="verify", project=project, environment=environment, version=version,
        base_url=base_url, questionnaire_id=questionnaire_id, target_label=target_label,
        run_id=run_id, round_id=round_id, out_dir=out_dir, workflow_id=workflow_id,
        timeout_ms=timeout_ms, allowed_origins=allowed_origins, facts_store=facts_store,
        guard_state=guard_state, channel=channel, channel_origin=channel_origin,
        probe_timeout_s=probe_timeout_s, probe_outcome=probe_outcome,
        driver_runner=driver_runner, requirement_source=requirement_source,
        expected_target=expected_target, expected_status=expected_status,
    )


# ---------------------------------------------------------------------------
# 本地隔离演示：仅绑定 127.0.0.1，不加载外部资源；生产脚本不依赖 tests/ 夹具。
# ---------------------------------------------------------------------------

_DEMO_ROWS = (
    ("Q-1001", "同名问卷", "已发布", "项目甲"),
    ("Q-1002", "目标问卷", "已发布", "项目乙"),
    ("Q-1101", "季度回访", "已发布", "项目丙"),
    ("Q-1102", "满意度调研", "草稿", "项目丁"),
    ("Q-1103", "培训反馈", "已发布", "项目戊"),
    ("Q-1104", "活动报名", "已发布", "项目己"),
    ("Q-1105", "服务评价", "已发布", "项目庚"),
    ("Q-1106", "课程测验", "已发布", "项目辛"),
)


def _demo_page(title, body):
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)}</title><link rel=\"icon\" href=\"data:,\">"
        "<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}"
        "li{margin:8px 0;padding:8px;border:1px solid #ddd}"
        "[data-role=detail-field]{display:flex;gap:12px;margin:8px 0}</style></head>"
        f"<body>{body}</body></html>"
    )


def _demo_render_list():
    rows = []
    for qid, name, status, _target in _DEMO_ROWS:
        rows.append(
            f"<li data-role=\"questionnaire-row\" data-questionnaire-id=\"{qid}\">"
            f"<span data-role=\"questionnaire-name\">{html.escape(name)}</span> "
            f"<span data-role=\"questionnaire-status\">{html.escape(status)}</span> "
            f"<a data-role=\"questionnaire-open\" data-questionnaire-id=\"{qid}\" "
            f"href=\"/questionnaires/{qid}\">打开</a></li>"
        )
    body = (
        "<main data-page=\"questionnaire_list\"><h1>问卷列表</h1>"
        f"<ul data-role=\"questionnaire-list\">{''.join(rows)}</ul></main>"
    )
    return _demo_page("问卷列表", body)


def _demo_render_detail(qid, name, status, target):
    fields = [
        ("问卷名称", name), ("状态", status), ("关联目标", target),
    ]
    nodes = "".join(
        "<div data-role=\"detail-field\">"
        f"<dt data-role=\"field-label\">{html.escape(label)}</dt>"
        f"<dd data-role=\"field-value\">{html.escape(value)}</dd></div>"
        for label, value in fields
    )
    body = (
        f"<main data-page=\"questionnaire_detail\" data-questionnaire-id=\"{html.escape(qid)}\">"
        f"<h1 data-role=\"questionnaire-title\">{html.escape(name)}</h1>"
        f"<p data-role=\"requested-id\">请求编号：{html.escape(qid)}</p>"
        f"<dl data-role=\"detail-fields\">{nodes}</dl></main>"
    )
    return _demo_page("问卷详情", body)


class _DemoSite:
    """仅 127.0.0.1 的演示站点；支持 normal / changed 两种页面结构。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._mode = "normal"
        self._requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send(self, body, status=200):
                raw = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                path = urlsplit(self.path).path
                with outer._lock:
                    outer._requests.append(path)
                    mode = outer._mode
                if mode == "changed":
                    self._send(_demo_page(
                        "新版问卷列表",
                        "<main data-page=\"questionnaire_list_v2\"><h1>新版问卷列表</h1></main>",
                    ))
                    return
                if path == "/questionnaires":
                    self._send(_demo_render_list())
                    return
                prefix = "/questionnaires/"
                if path.startswith(prefix):
                    qid = unquote(path[len(prefix):])
                    row = next((item for item in _DEMO_ROWS if item[0] == qid), None)
                    if row is not None:
                        self._send(_demo_render_detail(*row))
                        return
                self._send(_demo_page(
                    "未找到", "<main data-page=\"not_found\"><h1>未找到</h1></main>"), status=404)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def set_mode(self, mode):
        if mode not in ("normal", "changed"):
            raise ValueError("mode 只能是 normal 或 changed")
        with self._lock:
            self._mode = mode

    @property
    def requests(self):
        with self._lock:
            return list(self._requests)

    def reset_requests(self):
        with self._lock:
            self._requests = []

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def _compact_run(report):
    execution = report.get("execution", {})
    adjudication = report.get("adjudication", {})
    channel = report.get("channel", {})
    return {
        "plan_decision": report.get("plan", {}).get("asset_decision"),
        "plan_reason": report.get("plan", {}).get("reason"),
        "channel_requested": channel.get("requested"),
        "channel_used": channel.get("used"),
        "channel_report_ref": channel.get("channel_report_ref"),
        "mode": execution.get("mode"),
        "template_hit": execution.get("template_hit"),
        "template_status_before": execution.get("template_status_before"),
        "template_status_after": execution.get("template_status_after"),
        "template_invalidated": execution.get("template_invalidated"),
        "run_status": execution.get("run_status"),
        "handoff_reason_codes": execution.get("handoff_reason_codes"),
        "candidate_created": (execution.get("candidate") or {}).get("created"),
        "first_failure": (execution.get("template") or {}).get("first_failure"),
        "adjudication_performed": adjudication.get("performed"),
        "adjudication_verdict": adjudication.get("verdict"),
        "adjudication_reason": adjudication.get("reason"),
        "handoff_to_ai": report.get("handoff", {}).get("to_ai"),
        "handoff_next_action": report.get("handoff", {}).get("next_action"),
        "trace_ref": "trace.json",
        "entry_report_ref": report.get("report_ref"),
    }


def _prepare_demo_root(out_dir):
    if out_dir is None:
        root = Path(tempfile.mkdtemp(prefix="lh-hybrid-demo-"))
    else:
        root = Path(out_dir)
        if root.exists():
            if not root.is_dir():
                raise hts.TemplateInputError("demo --out-dir 已存在但不是目录", code="invalid_out_dir")
            if any(root.iterdir()):
                raise hts.TemplateInputError("demo --out-dir 已存在且非空，拒绝覆盖", code="invalid_out_dir")
        root.mkdir(parents=True, exist_ok=True)
    return root


def run_demo(*, out_dir=None, channel=DEFAULT_CHANNEL, channel_origin=None,
             project="demo-proj", environment="demo", version="v1",
             questionnaire_id="Q-1002", target_label=rw.DEFAULT_TARGET_LABEL,
             expected_target="项目乙", wrong_target="项目甲",
             requirement_source="docs/requirements/DEMO-REQ-1002.md#linked-target",
             timeout_ms=15000, probe_timeout_s=ego.DEFAULT_PROBE_TIMEOUT_S,
             probe_outcome=None, driver_runner=None):
    """一键本地演示：两次独立采集→资产命中→错误关联/篡改被发现→证据扩读→失效退出。"""
    _normalize_channel(channel)
    origin_source = _channel_source(channel, channel_origin)
    root = _prepare_demo_root(out_dir)
    store = root / "store.json"
    site = _DemoSite()
    started = time.monotonic()
    common = {
        "channel": channel, "channel_origin": channel_origin,
        "probe_timeout_s": probe_timeout_s, "timeout_ms": timeout_ms,
        "probe_outcome": probe_outcome, "driver_runner": driver_runner,
    }
    binding = {
        "project": project, "environment": environment, "version": version,
    }
    stages = {}

    try:
        plan_before = plan_asset(store, workflow_id=rw.WORKFLOW_ID, **binding)
        stages["plan_before"] = {
            "asset_decision": plan_before["asset_decision"],
            "reason": plan_before["reason"],
            "template_status_before": plan_before["template_status_before"],
        }

        # 1) 首次采集：无命中走探索并自动提取 candidate；无独立预期 -> 明确转 AI。
        explore = run_entry(
            store, questionnaire_id=questionnaire_id, target_label=target_label,
            base_url=site.base_url, run_id="DEMO-R1", round_id="DEMO-RND1",
            out_dir=root / "01-explore", **binding, **common,
        )
        stages["first_collection"] = _compact_run(explore)
        store_after_explore = hts.load_store(store)
        tpl_after_explore = store_after_explore["templates"][0] if store_after_explore["templates"] else {}

        # 2) 第二次独立采集：新 run/round/out-dir 实际运行 + 独立需求预期 -> verified。
        verify = verify_entry(
            store, questionnaire_id=questionnaire_id, target_label=target_label,
            base_url=site.base_url, run_id="DEMO-R2", round_id="DEMO-RND2",
            out_dir=root / "02-verify", requirement_source=requirement_source,
            expected_target=expected_target, **binding, **common,
        )
        stages["independent_verify"] = _compact_run(verify)
        stages["independent_verify"].update({
            "promoted": verify["execution"].get("promoted"),
            "verdict": verify["execution"].get("verdict"),
            "reason": verify["execution"].get("reason"),
            "requirement_ref": verify["execution"].get("requirement_ref"),
            "criterion": verify["execution"].get("criterion"),
        })
        store_after_verify = hts.load_store(store)
        tpl_after_verify = store_after_verify["templates"][0]

        # 3) 下一次命中已验证资产：实际采用模板执行，并按独立预期核对通过。
        hit = run_entry(
            store, questionnaire_id=questionnaire_id, target_label=target_label,
            base_url=site.base_url, run_id="DEMO-R3", round_id="DEMO-RND3",
            out_dir=root / "03-hit", requirement_source=requirement_source,
            expected_target=expected_target, **binding, **common,
        )
        stages["asset_hit"] = _compact_run(hit)

        # 4) 错误关联被发现：页面观测与独立预期不一致 -> conflict（不停用模板）。
        wrong = run_entry(
            store, questionnaire_id=questionnaire_id, target_label=target_label,
            base_url=site.base_url, run_id="DEMO-R4", round_id="DEMO-RND4",
            out_dir=root / "04-wrong-association", requirement_source=requirement_source,
            expected_target=wrong_target, **binding, **common,
        )
        stages["wrong_association_detected"] = _compact_run(wrong)
        stages["wrong_association_detected"].update({
            "observed_linked_target": wrong["adjudication"].get("observed", {}).get("linked_target"),
            "expected_target": wrong_target,
        })
        store_after_wrong = hts.load_store(store)
        status_after_wrong = store_after_wrong["templates"][0]["status"]

        # 5) 篡改被发现：复制命中运行目录后改动证据快照，独立核对识别 evidence_invalid。
        tampered_dir = root / "05-tampered"
        shutil.copytree(root / "03-hit", tampered_dir)
        tamper_file = tampered_dir / "evidence" / "04-read-linked-target.txt"
        tamper_file.write_text(
            tamper_file.read_text(encoding="utf-8-sig") + "tampered=1\n",
            encoding="utf-8", newline="\n",
        )
        tampered = adjudicate_trace(
            tampered_dir, questionnaire_id=questionnaire_id, target_label=target_label,
            requirement_source=requirement_source, expected_target=expected_target,
        )
        stages["tamper_detected"] = {
            "verdict": tampered.get("verdict"),
            "reason": tampered.get("reason"),
            "evidence_error": tampered.get("evidence_error"),
            "handoff_to_ai": tampered.get("handoff_to_ai"),
            "tampered_copy_ref": "05-tampered/evidence/04-read-linked-target.txt",
        }

        # 6) 同一页面证据扩读：完整 vs 局部 UTF-8 返回字节，缺模型用量不报 Token 节省。
        hit_dir = root / "03-hit"
        evidence_expansion = expand_evidence(
            hit_dir / "evidence", "01-open-list.txt", f"row={questionnaire_id}",
        )
        stages["evidence_expansion"] = evidence_expansion

        # 7) 页面结构变化：已验证模板命中后失效停用并保留首败，退出模板路径。
        site.set_mode("changed")
        invalid = run_entry(
            store, questionnaire_id=questionnaire_id, target_label=target_label,
            base_url=site.base_url, run_id="DEMO-R5", round_id="DEMO-RND5",
            out_dir=root / "06-invalidate", requirement_source=requirement_source,
            expected_target=expected_target, **binding, **common,
        )
        stages["invalidation"] = _compact_run(invalid)
        store_after_invalid = hts.load_store(store)
        tpl_after_invalid = store_after_invalid["templates"][0]
        first_failure = copy.deepcopy(tpl_after_invalid.get("first_failure"))

        # 8) 停用后再次执行：不再命中，探索失败转 AI，不覆盖首败、不重复建模板。
        after = run_entry(
            store, questionnaire_id=questionnaire_id, target_label=target_label,
            base_url=site.base_url, run_id="DEMO-R6", round_id="DEMO-RND6",
            out_dir=root / "07-after-disable", **binding, **common,
        )
        stages["after_disable"] = _compact_run(after)
        final_store = hts.load_store(store)
        final_text = store.read_text(encoding="utf-8-sig")
        final_tpl = final_store["templates"][0] if final_store["templates"] else {}
        sanitized_store = all(
            marker not in final_text
            for marker in ("http://", "https://", "127.0.0.1", "<main", "javascript:")
        )
        first_failure_preserved = (
            first_failure is not None
            and final_tpl.get("first_failure") == first_failure
            and final_tpl.get("status") == "disabled"
        )
        store_summary = {
            "template_count": len(final_store["templates"]),
            "template_status": final_tpl.get("status"),
            "template_revision": final_tpl.get("revision"),
            "hit_count": len(final_tpl.get("hits") or []),
            "verification_attempt_count": len(final_tpl.get("verification_attempts") or []),
            "first_failure": first_failure,
            "first_failure_preserved": first_failure_preserved,
            "sanitized_no_url_or_html": sanitized_store,
        }

        checks = {
            "plan_before_no_template_explore": (
                plan_before["asset_decision"] == "explore" and plan_before["reason"] == "no_template"
            ),
            "first_collection_explore_candidate": (
                explore["execution"]["mode"] == "explore"
                and explore["execution"]["run_status"] == "ok"
                and (explore["execution"].get("candidate") or {}).get("created") is True
                and tpl_after_explore.get("status") == "candidate"
                and explore["adjudication"]["verdict"] == "pending_independent_expectation"
                and explore["handoff"]["to_ai"] is True
            ),
            "second_independent_collection_verified": (
                verify["execution"]["promoted"] is True
                and verify["execution"]["verdict"] == "passed"
                and verify["adjudication"]["promoted"] is True
                and verify["plan"]["template_status_before"] == "candidate"
                and tpl_after_verify.get("status") == "verified"
                and verify["execution"]["run_status"] == "ok"
            ),
            "asset_hit_uses_verified_template_and_matches_expectation": (
                hit["plan"]["asset_decision"] == "use_verified_template"
                and hit["execution"]["mode"] == "template_hit"
                and hit["execution"]["template_hit"] is True
                and hit["execution"]["template_invalidated"] is False
                and hit["execution"]["run_status"] == "ok"
                and hit["adjudication"]["performed"] is True
                and hit["adjudication"]["verdict"] == "passed"
                and hit["adjudication"]["reason"] == "independent_expectation_matched"
                and hit["adjudication"]["criterion"] == {"field": "linked_target", "equals": expected_target}
            ),
            "wrong_association_detected_without_disabling_template": (
                wrong["execution"]["mode"] == "template_hit"
                and wrong["execution"]["run_status"] == "ok"
                and wrong["adjudication"]["performed"] is True
                and wrong["adjudication"]["verdict"] == "conflict"
                and wrong["adjudication"]["reason"] == "requirement_conflict"
                and wrong["adjudication"]["observed"]["linked_target"] == expected_target
                and wrong["adjudication"]["criterion"] == {"field": "linked_target", "equals": wrong_target}
                and wrong["handoff"]["to_ai"] is True
                and status_after_wrong == "verified"
            ),
            "tampered_evidence_detected": (
                tampered.get("performed") is True
                and tampered.get("verdict") == "conflict"
                and tampered.get("reason") == "evidence_invalid"
                and tampered.get("handoff_to_ai") is True
            ),
            "evidence_expansion_resolves_partial_window": (
                evidence_expansion["full"]["coverage_status"] == "full"
                and evidence_expansion["full"]["needs_expand"] is False
                and evidence_expansion["partial"]["needs_expand"] is True
                and bool(evidence_expansion["partial"]["expand_reason_codes"])
                and evidence_expansion["expanded"]["coverage_status"] == "full"
                and evidence_expansion["expanded"]["needs_expand"] is False
                and evidence_expansion["expanded"]["target_status"] == "present"
                and evidence_expansion["byte_comparison"]["partial_is_smaller_than_full"] is True
                and evidence_expansion["byte_comparison"]["full_equals_snapshot_input_bytes"] is True
                and evidence_expansion["byte_comparison"]["expanded_equals_full"] is True
                and evidence_expansion["model_usage"]["available"] is False
                and evidence_expansion["token_savings_reported"] is False
            ),
            "page_change_invalidates_template_and_hands_to_ai": (
                invalid["plan"]["asset_decision"] == "use_verified_template"
                and invalid["execution"]["mode"] == "template_hit"
                and invalid["execution"]["run_status"] == "handoff"
                and invalid["execution"]["template_invalidated"] is True
                and invalid["execution"]["template_status_after"] == "disabled"
                and "unexpected_page" in (invalid["execution"].get("handoff_reason_codes") or [])
                and invalid["handoff"]["to_ai"] is True
                and first_failure is not None
                and first_failure.get("reason") == "run_handoff"
            ),
            "after_disable_explore_hands_to_ai_preserving_first_failure": (
                after["plan"]["asset_decision"] == "explore"
                and after["plan"]["reason"] == "template_disabled"
                and after["execution"]["mode"] == "explore"
                and after["execution"]["template_hit"] is False
                and after["execution"]["run_status"] == "handoff"
                and after["execution"].get("candidate") is None
                and after["handoff"]["to_ai"] is True
                and store_summary["template_count"] == 1
                and store_summary["template_status"] == "disabled"
                and store_summary["first_failure_preserved"] is True
                and store_summary["sanitized_no_url_or_html"] is True
            ),
        }
        result_ok = all(checks.values())
        report = {
            "schema": DEMO_SCHEMA,
            "tool_version": TOOL_VERSION,
            "result": "ok" if result_ok else "failed",
            "channel_requested": channel,
            "channel_source": origin_source,
            "playwright_default": channel == DEFAULT_CHANNEL,
            "binding": binding,
            "requirement": {
                "source": requirement_source,
                "expected_target": expected_target,
                "wrong_target": wrong_target,
                "local_fixture_only": True,
                "real_model_usage": False,
            },
            "checks": checks,
            "stages": stages,
            "store_summary": store_summary,
            "evidence_expansion": evidence_expansion,
            "limits": {
                "model_usage_available": False,
                "token_savings_reported": False,
                "real_site_accessed": False,
                "local_origin_only": True,
                "note": "仅访问本机 127.0.0.1 隔离演示页面；未访问真实网站、账号或个人资料；缺真实模型用量，不报告 Token 节省",
            },
            "wall_ms": int(round((time.monotonic() - started) * 1000)),
            "report_ref": "demo-report.json",
            "demo_root": str(root),
        }
        _write_json_atomic(root / "demo-report.json", report)
        return report
    finally:
        site.close()


def _compact_demo(report):
    return {
        "result": report.get("result"),
        "channel_requested": report.get("channel_requested"),
        "channel_source": report.get("channel_source"),
        "checks": report.get("checks"),
        "store_summary": report.get("store_summary"),
        "wall_ms": report.get("wall_ms"),
        "report_ref": report.get("report_ref"),
    }


def _compare_arm_artifacts(demo_root):
    root = Path(demo_root)
    channel_reports = []
    for path in sorted(root.glob("*/channel-report.json")):
        try:
            channel_reports.append(json.loads(path.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError):
            continue
    traces = []
    for path in sorted(root.glob("*/trace.json")):
        try:
            traces.append(json.loads(path.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError):
            continue
    return channel_reports, traces


def compare_channels(*, out_dir=None, timeout_ms=15000, probe_timeout_s=ego.DEFAULT_PROBE_TIMEOUT_S,
                     expected_target="项目乙", wrong_target="项目甲"):
    """同本地页面/模板/独立预期下比较 Playwright 默认与真实 ego-browser SDK。"""
    base = _prepare_demo_root(out_dir)
    playwright = run_demo(
        out_dir=base / "playwright", channel=DEFAULT_CHANNEL,
        channel_origin="explicit_argument", expected_target=expected_target,
        wrong_target=wrong_target, timeout_ms=timeout_ms, probe_timeout_s=probe_timeout_s,
    )
    ego_arm = None
    ego_error = None
    try:
        ego_arm = run_demo(
            out_dir=base / "ego-browser", channel=ego.CHANNEL_EGO,
            channel_origin="explicit_argument", expected_target=expected_target,
            wrong_target=wrong_target, timeout_ms=timeout_ms, probe_timeout_s=probe_timeout_s,
        )
    except ego.ChannelInputError as exc:
        ego_error = str(exc)

    pw_checks = playwright.get("checks") or {}
    ego_checks = (ego_arm or {}).get("checks") or {}
    pw_ev = (playwright.get("evidence_expansion") or {}).get("byte_comparison") or {}
    ego_ev = ((ego_arm or {}).get("evidence_expansion") or {}).get("byte_comparison") or {}
    ego_available = ego_arm is not None
    pw_reports, pw_traces = _compare_arm_artifacts(playwright["demo_root"])
    if ego_available:
        ego_reports, ego_traces = _compare_arm_artifacts(ego_arm["demo_root"])
    else:
        ego_reports, ego_traces = [], []
    pw_channel_ok = bool(pw_reports) and all(
        item.get("channel_used") == DEFAULT_CHANNEL
        and item.get("ego") is None
        and not (item.get("fallback") or {}).get("used")
        for item in pw_reports
    )
    ego_channel_ok = bool(ego_reports) and all(
        item.get("channel_used") == ego.CHANNEL_EGO
        and not (item.get("fallback") or {}).get("used")
        and ((item.get("ego") or {}).get("cleanup") or {}).get("verified") is True
        and ((item.get("ego") or {}).get("cleanup") or {}).get("remaining_spaces") == 0
        and ((item.get("ego") or {}).get("cleanup") or {}).get("status") == "finished"
        for item in ego_reports
    )
    ego_cleanup_verified = bool(ego_available and ego_channel_ok)
    ego_persistent = bool(ego_traces) and all(
        (item.get("network_policy") or {}).get("persistent_profile") is True
        and (item.get("network_policy") or {}).get("off_origin_interception") is False
        for item in ego_traces
    )
    pw_temporary = bool(pw_traces) and all(
        (item.get("network_policy") or {}).get("persistent_profile") is False
        for item in pw_traces
    )
    parity = {
        "both_demos_completed": bool(playwright.get("result") == "ok"
                                      and ego_available and ego_arm.get("result") == "ok"),
        "same_check_outcomes": bool(ego_available and pw_checks == ego_checks),
        "same_evidence_bytes": bool(
            ego_available and pw_ev.get("full_output_bytes") == ego_ev.get("full_output_bytes")
            and pw_ev.get("partial_output_bytes") == ego_ev.get("partial_output_bytes")
            and pw_ev.get("expanded_output_bytes") == ego_ev.get("expanded_output_bytes")
        ),
        "playwright_channel_reports_checked": len(pw_reports),
        "playwright_default_path_no_ego": bool(pw_channel_ok),
        "ego_channel_reports_checked": len(ego_reports) if ego_available else 0,
        "ego_cleanup_verified": ego_cleanup_verified,
        "ego_uses_persistent_profile": ego_persistent if ego_available else None,
        "playwright_uses_temporary_context": pw_temporary,
        "model_usage_available": False,
        "token_savings_reported": False,
    }
    differences = [
        "channel_used: playwright=local-playwright; ego-browser=ego-browser（仅显式选择）",
        "profile: playwright 为临时空 context（persistent_profile=false）；ego-browser 为共享用户 profile + 专用 Space（persistent_profile=true）",
        "off_origin_interception: playwright=true（浏览器上下文 abort）；ego-browser=false（无 Playwright route 拦截，仅固定只读路由 + origin 校验）",
    ]
    report = {
        "schema": COMPARE_SCHEMA,
        "tool_version": TOOL_VERSION,
        "result": "ok" if parity["both_demos_completed"] else (
            "sdk_unavailable" if not ego_available else "failed"
        ),
        "local_pages": "127.0.0.1 同一演示站点实现（normal/changed 两态）",
        "arms": {
            "playwright": _compact_demo(playwright),
            "ego_browser": _compact_demo(ego_arm) if ego_available else {
                "status": "unavailable", "reason": ego_error,
            },
        },
        "parity": parity,
        "differences": differences,
        "decision_rule": "缺真实模型用量与真实需求对照样本，不宣称 Token 节省/性能优越，不切换默认浏览器；默认仍为本地 Playwright",
        "sdk_test_is_real": bool(ego_available),
        "sdk_unavailable_reason": ego_error,
        "report_ref": "channel-compare-report.json",
        "compare_root": str(base),
    }
    _write_json_atomic(base / "channel-compare-report.json", report)
    return report


def build_parser():
    parser = argparse.ArgumentParser(
        prog="hybrid_entry.py",
        description="LH-HYBRID-01 S6：S4 模板资产 + S5 显式通道 + 独立预期裁决统一只读入口",
    )
    sub = parser.add_subparsers(dest="cmd")

    def _add_binding(p, *, need_store=True):
        if need_store:
            p.add_argument("--store", required=True, help="项目内只读模板库 JSON 路径")
        p.add_argument("--project", required=True)
        p.add_argument("--environment", required=True)
        p.add_argument("--version", required=True)
        p.add_argument("--workflow", default=rw.WORKFLOW_ID)

    def _add_run_args(p):
        _add_binding(p)
        p.add_argument("--base-url", required=True, help="站点 scheme://host[:port]，默认仅 loopback")
        p.add_argument("--questionnaire-id", required=True)
        p.add_argument("--target-label", default=rw.DEFAULT_TARGET_LABEL)
        p.add_argument("--run-id", required=True)
        p.add_argument("--round-id", required=True)
        p.add_argument("--out-dir", required=True, help="必须为新目录或空目录，拒绝覆盖既有产物")
        p.add_argument("--timeout-ms", type=int, default=rw.DEFAULT_TIMEOUT_MS)
        p.add_argument("--allow-origin", action="append", default=None)
        p.add_argument("--guard-state", help="可选：复用既有 execution_guard 状态文件（原台账合同）")
        p.add_argument("--facts-store", help="可选：只读查询 environment_facts，不写入/不改写")
        p.add_argument("--channel", choices=CHANNELS, default=None,
                       help="显式选择通道；未指定默认 local-playwright（Playwright）")
        p.add_argument("--probe-timeout-ms", type=int, default=int(ego.DEFAULT_PROBE_TIMEOUT_S * 1000))
        p.add_argument("--requirement-source", default=None,
                       help="独立需求来源标识/路径；与对应操作的独立预期成对出现才执行独立裁决")
        p.add_argument("--expected-target", default=None,
                       help="旧操作：调用方从需求来源取得的 linked_target 独立预期（禁止取观测值）")
        p.add_argument("--expected-status-json", default=None,
                       help="状态核对：独立预期 JSON（outcome/list_status/detail_status 至少一项）")
        p.add_argument("--reuse-trace-dir",
                       help="仅 run：verified 命中时复用同轮同操作同对象同通道证据，不重开页面")

    plan_p = sub.add_parser("plan", help="只读规划：按绑定匹配已验证资产，其余走探索")
    _add_binding(plan_p)

    run_p = sub.add_parser("run", help="统一生产运行：规划资产→显式通道→S4/S3 执行→独立裁决")
    _add_run_args(run_p)

    verify_p = sub.add_parser("verify", help="统一生产复验：候选经显式通道独立轮次实际运行并晋级")
    _add_run_args(verify_p)

    audit_p = sub.add_parser("audit", help="独立核对已有采集目录：证据完整性 + 独立预期")
    audit_p.add_argument("--trace-dir", required=True)
    audit_p.add_argument("--questionnaire-id", required=True)
    audit_p.add_argument("--target-label", default=rw.DEFAULT_TARGET_LABEL)
    audit_p.add_argument("--requirement-source", default=None)
    audit_p.add_argument("--expected-target", default=None)
    audit_p.add_argument("--workflow", default=None,
                         help="可选：显式操作；省略时按 trace.workflow.id 识别")
    audit_p.add_argument("--expected-status-json", default=None)
    audit_p.add_argument("--out")

    ev_p = sub.add_parser("evidence", help="默认模型回传入口：仅返回一份最终正文；--diagnostic 保留原完整/局部/扩读诊断比较")
    ev_p.add_argument("--trace-dir", required=True)
    ev_p.add_argument("--step", required=True, help="步骤 ID，如 01-open-list")
    ev_p.add_argument("--target", action="append", required=True, help="窗口目标文本，可重复指定")
    ev_p.add_argument("--assertion", action="append", default=None, help="断言 JSON 字符串，可重复指定")
    ev_p.add_argument("--require-full", action="store_true", help="必需全局覆盖，直接返回完整正文一次")
    ev_p.add_argument("--context", type=int, default=ew.DEFAULT_CONTEXT_LINES)
    ev_p.add_argument("--max-lines", type=int, default=None, help="诊断模式默认 1；正常模式省略时自动决定")
    ev_p.add_argument("--max-bytes", type=int, default=None, help="诊断模式默认 24；正常模式省略时自动决定")
    ev_p.add_argument("--diagnostic", action="store_true",
                      help="保留原诊断模式：只输出完整/局部/扩读字节对比，不向模型回送多份正文")
    ev_p.add_argument("--compact", action="store_true",
                      help="精简模型输出（Agent 首选）：stdout 仅一份正文+指纹/定位/覆盖截断/结论/风险；--out 仍落完整 JSON")
    ev_p.add_argument("--run-id")
    ev_p.add_argument("--record-id")
    ev_p.add_argument("--phase", default="execute")
    ev_p.add_argument("--activity", default="formal_execution")
    ev_p.add_argument("--usage-json", help="可选：宿主实测 usage JSON")
    ev_p.add_argument("--cost-records", help="追加 run_cost 兼容记录的 JSONL 路径")
    ev_p.add_argument("--out")

    demo_p = sub.add_parser("demo", help="一键本地隔离演示端到端链路（默认 Playwright，可选 ego-browser）")
    demo_p.add_argument("--out-dir", help="新目录或空目录；省略则创建系统临时目录")
    demo_p.add_argument("--channel", choices=CHANNELS, default=None,
                        help="显式选择通道；未指定默认 local-playwright")
    demo_p.add_argument("--project", default="demo-proj")
    demo_p.add_argument("--environment", default="demo")
    demo_p.add_argument("--version", default="v1")
    demo_p.add_argument("--questionnaire-id", default="Q-1002")
    demo_p.add_argument("--target-label", default=rw.DEFAULT_TARGET_LABEL)
    demo_p.add_argument("--expected-target", default="项目乙")
    demo_p.add_argument("--wrong-target", default="项目甲")
    demo_p.add_argument("--requirement-source", default="docs/requirements/DEMO-REQ-1002.md#linked-target")
    demo_p.add_argument("--timeout-ms", type=int, default=15000)
    demo_p.add_argument("--probe-timeout-ms", type=int, default=int(ego.DEFAULT_PROBE_TIMEOUT_S * 1000))

    cmp_p = sub.add_parser("compare", help="同本地演示页面对照 Playwright 默认与真实 ego-browser SDK")
    cmp_p.add_argument("--out-dir", help="新目录或空目录；省略则创建系统临时目录")
    cmp_p.add_argument("--expected-target", default="项目乙")
    cmp_p.add_argument("--wrong-target", default="项目甲")
    cmp_p.add_argument("--timeout-ms", type=int, default=15000)
    cmp_p.add_argument("--probe-timeout-ms", type=int, default=int(ego.DEFAULT_PROBE_TIMEOUT_S * 1000))
    return parser


def _channel_from_args(args):
    requested = args.channel if args.channel is not None else DEFAULT_CHANNEL
    origin = "explicit_argument" if args.channel is not None else "default"
    return requested, origin


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    probe_timeout_s = None
    try:
        if args.cmd in ("plan", "run", "verify", "audit", "evidence", "demo", "compare"):
            if hasattr(args, "probe_timeout_ms"):
                probe_timeout_ms = ego._validate_probe_timeout_ms(args.probe_timeout_ms)
                probe_timeout_s = probe_timeout_ms / 1000.0
        if args.cmd == "plan":
            result = plan_asset(
                args.store, project=args.project, environment=args.environment,
                version=args.version, workflow_id=args.workflow,
            )
        elif args.cmd in ("run", "verify"):
            channel, channel_origin = _channel_from_args(args)
            expected_status = (json.loads(args.expected_status_json)
                               if args.expected_status_json else None)
            reuse_trace_dir = getattr(args, "reuse_trace_dir", None)
            if args.cmd == "verify" and reuse_trace_dir is not None:
                raise hts.TemplateInputError(
                    "独立复验不得复用同轮证据", code="independent_verification_requires_new_round"
                )
            kwargs = dict(
                store_path=args.store, project=args.project, environment=args.environment,
                version=args.version, base_url=args.base_url,
                questionnaire_id=args.questionnaire_id, target_label=args.target_label,
                run_id=args.run_id, round_id=args.round_id, out_dir=args.out_dir,
                workflow_id=args.workflow, timeout_ms=args.timeout_ms,
                allowed_origins=args.allow_origin, facts_store=args.facts_store,
                guard_state=args.guard_state, channel=channel, channel_origin=channel_origin,
                probe_timeout_s=probe_timeout_s, requirement_source=args.requirement_source,
                expected_target=args.expected_target, expected_status=expected_status,
            )
            if args.cmd == "run":
                kwargs["reuse_trace_dir"] = reuse_trace_dir
            result = verify_entry(**kwargs) if args.cmd == "verify" else run_entry(**kwargs)
        elif args.cmd == "audit":
            expected_status = (json.loads(args.expected_status_json)
                               if args.expected_status_json else None)
            result = adjudicate_trace(
                args.trace_dir, questionnaire_id=args.questionnaire_id,
                target_label=args.target_label, requirement_source=args.requirement_source,
                expected_target=args.expected_target, workflow_id=args.workflow,
                expected_status=expected_status,
            )
            if args.out:
                _write_json_atomic(args.out, result)
        elif args.cmd == "evidence":
            if not rw._TOKEN_RE.fullmatch(args.step):
                raise hts.TemplateInputError("step 非法", code="invalid_input")
            if args.compact and args.diagnostic:
                raise ValueError("--compact 与 --diagnostic 不可同时使用")
            evidence_dir = Path(args.trace_dir).resolve() / "evidence"
            if args.diagnostic:
                if len(args.target) != 1:
                    raise ValueError("诊断模式只接受一个 --target")
                result = expand_evidence(
                    evidence_dir, f"{args.step}.txt", args.target[0],
                    partial_max_lines=(args.max_lines if args.max_lines is not None
                                       else DEFAULT_PARTIAL_MAX_LINES),
                    partial_max_bytes=(args.max_bytes if args.max_bytes is not None
                                       else DEFAULT_PARTIAL_MAX_BYTES),
                )
                if args.out:
                    _write_json_atomic(args.out, result)
            else:
                assertions = [json.loads(item) for item in (args.assertion or [])]
                host_usage = json.loads(args.usage_json) if args.usage_json else None
                result = deliver_evidence(
                    evidence_dir, f"{args.step}.txt", targets=args.target,
                    assertions=assertions, require_full=bool(args.require_full),
                    context_lines=args.context, max_lines=args.max_lines, max_bytes=args.max_bytes,
                )
                if args.cost_records:
                    if not args.run_id:
                        raise ValueError("--cost-records 需要同时提供 --run-id")
                    record = ew.build_delivery_cost_record(
                        result, args.run_id, record_id=args.record_id, phase=args.phase,
                        activity=args.activity, host_usage=host_usage,
                    )
                    if args.out:
                        _write_json_atomic(args.out, result)
                    ew.append_cost_record(args.cost_records, record)
                elif args.out:
                    _write_json_atomic(args.out, result)
                if args.compact:
                    print(json.dumps(
                        ew.compact_delivery(result, host_usage=host_usage),
                        ensure_ascii=False, separators=(",", ":"),
                    ))
                    return 0
        elif args.cmd == "demo":
            channel, channel_origin = _channel_from_args(args)
            result = run_demo(
                out_dir=args.out_dir, channel=channel, channel_origin=channel_origin,
                project=args.project, environment=args.environment, version=args.version,
                questionnaire_id=args.questionnaire_id, target_label=args.target_label,
                expected_target=args.expected_target, wrong_target=args.wrong_target,
                requirement_source=args.requirement_source, timeout_ms=args.timeout_ms,
                probe_timeout_s=probe_timeout_s,
            )
            print(json.dumps(_compact_demo(result) | {
                "stages": {
                    key: value for key, value in result["stages"].items()
                    if key != "evidence_expansion"
                },
                "evidence_bytes": result["evidence_expansion"]["byte_comparison"],
                "evidence_expansion_resolved": result["evidence_expansion"]["needs_expand_then_resolved"],
                "token_savings_reported": result["limits"]["token_savings_reported"],
                "demo_root": result["demo_root"],
            }, ensure_ascii=False, indent=2))
            return 0 if result["result"] == "ok" else 1
        elif args.cmd == "compare":
            result = compare_channels(
                out_dir=args.out_dir, timeout_ms=args.timeout_ms,
                probe_timeout_s=probe_timeout_s, expected_target=args.expected_target,
                wrong_target=args.wrong_target,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["result"] == "ok" else (2 if result["result"] == "sdk_unavailable" else 1)
        else:
            parser.print_help()
            return 2
    except (hts.TemplateInputError, rw.WorkflowInputError, ego.ChannelInputError, ValueError,
            OSError, TypeError) as exc:
        payload = {"error": str(exc)}
        code = getattr(exc, "code", None)
        if code:
            payload["code"] = code
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
