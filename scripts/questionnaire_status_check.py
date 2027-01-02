#!/usr/bin/env python3
"""问卷状态只读核对操作（LH-GOAL-REVIEW S6）。

复用既有只读采集程序（readonly_ui_workflow 的列表/详情快照、固定只读步骤与
execution_guard）、既有证据窗口与脱敏落盘合同，只做只读核对：
- 记录请求对象 ID、列表行对象 ID、详情对象 ID、列表状态、详情状态与证据引用；
- 只有两侧状态都在已知词表内、语义可比时才比较；
- 对象错配、状态缺失、临时变化、矛盾、未知词分别给出理由与跟进动作；
- 不判定“可收卷”，不代签业务通过；快照没有状态时绝不凭空生成状态。

用法：
    python scripts/questionnaire_status_check.py run --base-url http://127.0.0.1:<port> \
        --questionnaire-id Q-1002 --run-id RUN-1 --round-id ROUND-1 --out-dir <新目录>
    python scripts/questionnaire_status_check.py assess --trace-dir <运行目录> \
        --questionnaire-id Q-1002
    python scripts/questionnaire_status_check.py interface
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

SCHEMA = "questionnaire-status-check/1"
INTERFACE_SCHEMA = "hybrid-operation-interface/1"
TOOL_VERSION = "1.0"
WORKFLOW_ID = rw.STATUS_WORKFLOW_ID
STATUS_LABEL = rw.STATUS_LABEL
REPORT_FILENAME = "status-report.json"

# 已知状态词 -> 规范语义 + 稳定性。只有两侧都命中此词表才比较；
# 未列出的新词一律按 unknown_status_word 处理，不猜语义。
# transient 表示过渡/进行中的临时状态，两侧不一致时按“临时变化”跟进，
# 不直接判为稳定状态矛盾。
STATUS_VOCABULARY = {
    "草稿": {"canonical": "draft", "stability": "stable"},
    "未发布": {"canonical": "draft", "stability": "stable"},
    "draft": {"canonical": "draft", "stability": "stable"},
    "unpublished": {"canonical": "draft", "stability": "stable"},
    "已发布": {"canonical": "published", "stability": "stable"},
    "published": {"canonical": "published", "stability": "stable"},
    "发布": {"canonical": "published", "stability": "stable"},
    "已暂停": {"canonical": "paused", "stability": "stable"},
    "暂停": {"canonical": "paused", "stability": "stable"},
    "paused": {"canonical": "paused", "stability": "stable"},
    "已下线": {"canonical": "offline", "stability": "stable"},
    "下线": {"canonical": "offline", "stability": "stable"},
    "offline": {"canonical": "offline", "stability": "stable"},
    "已归档": {"canonical": "archived", "stability": "stable"},
    "归档": {"canonical": "archived", "stability": "stable"},
    "archived": {"canonical": "archived", "stability": "stable"},
    "已删除": {"canonical": "deleted", "stability": "stable"},
    "deleted": {"canonical": "deleted", "stability": "stable"},
    "已驳回": {"canonical": "rejected", "stability": "stable"},
    "驳回": {"canonical": "rejected", "stability": "stable"},
    "rejected": {"canonical": "rejected", "stability": "stable"},
    "已完成": {"canonical": "completed", "stability": "stable"},
    "completed": {"canonical": "completed", "stability": "stable"},
    "已关闭": {"canonical": "closed", "stability": "stable"},
    "closed": {"canonical": "closed", "stability": "stable"},
    "失败": {"canonical": "failed", "stability": "stable"},
    "failed": {"canonical": "failed", "stability": "stable"},
    "待审核": {"canonical": "pending_review", "stability": "transient"},
    "待审": {"canonical": "pending_review", "stability": "transient"},
    "审核中": {"canonical": "in_review", "stability": "transient"},
    "处理中": {"canonical": "processing", "stability": "transient"},
    "发布中": {"canonical": "publishing", "stability": "transient"},
    "回收中": {"canonical": "closing", "stability": "transient"},
    "同步中": {"canonical": "syncing", "stability": "transient"},
}

OUTCOMES = (
    "consistent",
    "contradiction",
    "transient_change",
    "object_mismatch",
    "status_missing",
    "unknown_status_word",
    "evidence_insufficient",
)

_LOSS_MARKERS = (
    "…", "[redacted", "[redacted-url-with-query]", "[url]",
    "[redacted-email]", "[redacted-phone]", "https://[redacted]@",
)
_OBJECT_CODES = (
    "object_missing", "object_ambiguous", "object_binding_mismatch",
    "object_rebind_detected", "link_outside_allowlist",
)
_STATUS_STOP_CODES = (
    "target_missing", "target_empty", "target_ambiguous",
    "status_missing", "status_ambiguous",
)


def status_semantics(value):
    """返回 {word, canonical, stability}；空白或不在词表返回 None（未知词不猜）。"""
    if not isinstance(value, str):
        return None
    word = re.sub(r"\s+", " ", value).strip()
    if not word:
        return None
    meta = STATUS_VOCABULARY.get(word) or STATUS_VOCABULARY.get(word.lower())
    if meta is None:
        return None
    return {"word": word, "canonical": meta["canonical"], "stability": meta["stability"]}


def _write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def _split_lines(raw_bytes):
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\r" in text or not text.endswith("\n"):
        return None
    return text[:-1].split("\n")


def _parse_list_snapshot(raw_bytes):
    lines = _split_lines(raw_bytes)
    if lines is None or len(lines) < 2 or not lines[0].startswith("page=") or not lines[1].startswith("route="):
        return None
    keys = ("row=", "name=", "status=", "open_id=", "link_path=",
            "link_same_origin=", "link_has_query=")
    rows = []
    for line in lines[2:]:
        if line == "rows=0":
            continue
        if not line.startswith("row="):
            return None
        parts = line.split(" | ")
        if len(parts) != 7 or any(not parts[i].startswith(keys[i]) for i in range(7)):
            return None
        same = parts[5][len(keys[5]):]
        query = parts[6][len(keys[6]):]
        if same not in ("true", "false") or query not in ("true", "false"):
            return None
        rows.append({
            "id": parts[0][len(keys[0]):],
            "name": parts[1][len(keys[1]):],
            "status": parts[2][len(keys[2]):],
            "open_id": parts[3][len(keys[3]):],
            "line": line,
        })
    return rows


def _parse_detail_snapshot(raw_bytes):
    lines = _split_lines(raw_bytes)
    if (lines is None or len(lines) < 3 or not lines[0].startswith("page=")
            or not lines[1].startswith("route=") or not lines[2].startswith("object_id=")):
        return None
    fields = []
    for line in lines[3:]:
        if line.startswith("http_status=") or line == "fields=0":
            continue
        if not line.startswith("field="):
            return None
        rest = line[len("field="):]
        if "=" not in rest:
            return None
        label, value = rest.split("=", 1)
        fields.append({"label": label, "value": value, "line": line})
    return {
        "object_id": lines[2][len("object_id="):],
        "fields": fields,
        "lines": lines,
    }


def _status_from_detail_fields(fields):
    matched = [item for item in fields if item.get("label") == STATUS_LABEL]
    if len(matched) != 1:
        return None, ("status_ambiguous" if len(matched) > 1 else "status_missing"), matched
    value = matched[0].get("value")
    if value in (None, "", "-"):
        return None, "status_missing", matched
    return value, None, matched


def _evidence_view(step):
    if not isinstance(step, dict):
        return None
    ev = step.get("evidence") if isinstance(step.get("evidence"), dict) else {}
    return {
        "step_id": step.get("step_id"),
        "step_status": step.get("status"),
        "snapshot_ref": ev.get("snapshot_ref"),
        "window_ref": ev.get("window_ref"),
        "snapshot_sha256": ev.get("snapshot_sha256"),
        "input_bytes": ev.get("input_bytes"),
        "output_bytes": ev.get("output_bytes"),
        "coverage": ev.get("coverage"),
        "needs_expand": ev.get("needs_expand"),
    }


def _base_report(qid, trace_file):
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "workflow_id": WORKFLOW_ID,
        "workflow_version": rw.WORKFLOW_VERSION,
        "questionnaire_id": qid,
        "object_id": qid,
        "object": {
            "requested_id": qid,
            "trace_parameter_id": None,
            "list_row_id": None,
            "selected_id": None,
            "detail_requested_id": None,
            "detail_object_id": None,
            "matched": None,
        },
        "status_label": STATUS_LABEL,
        "list_status": None,
        "detail_status": None,
        "list_status_canonical": None,
        "detail_status_canonical": None,
        "list_stability": None,
        "detail_stability": None,
        "comparable": False,
        "comparison": "not_compared",
        "outcome": None,
        "reason": None,
        "reason_text": None,
        "follow_up": None,
        "follow_up_codes": [],
        "unknown_sides": [],
        "evidence": {
            "trace_ref": "trace.json",
            "trace_sha256": None,
            "list": None,
            "detail_open": None,
            "detail": None,
        },
        "trace_status": None,
        "stopped_at": None,
        "handoff_reason_codes": [],
        "collectible_claimed": False,
        "collectible_judgement": "not_supported",
        "business_verdict_claimed": False,
        "adjudication_performed": False,
        "policy": {
            "read_only": True,
            "list_status_cannot_determine_collectible": True,
            "note": "仅记录本次只读观察到的列表/详情状态与差异理由；不根据列表状态判定是否可收卷，不代签业务通过或缺陷结论",
        },
        "trace_ref": "trace.json",
        "report_ref": REPORT_FILENAME,
    }


def _finish(report, outcome, reason, reason_text, follow_up, follow_up_codes=None):
    report["outcome"] = outcome
    report["reason"] = reason
    report["reason_text"] = reason_text
    report["follow_up"] = follow_up
    report["follow_up_codes"] = list(follow_up_codes or [])
    return report


def assess_status_trace(trace_dir, *, questionnaire_id):
    """只读核对既有状态核对轨迹：从脱敏快照取两侧状态，证据/摘要不一致不采信摘要。"""
    qid = rw.validate_parameters(
        {"questionnaire_id": questionnaire_id}, workflow_id=WORKFLOW_ID
    )["questionnaire_id"]
    root = Path(trace_dir).resolve()
    trace_file = root / "trace.json"
    if not trace_file.is_file():
        raise hts.TemplateInputError("运行目录缺少 trace.json", code="invalid_trace_dir")
    try:
        trace = json.loads(trace_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise hts.TemplateInputError("trace.json 不可读", code="invalid_trace_dir") from None

    report = _base_report(qid, trace_file)
    if not isinstance(trace, dict):
        return _finish(
            report, "evidence_insufficient", "evidence_invalid",
            "trace 结构非法，证据不可采信，不比较状态也不判定可收卷",
            "保留现场并转 AI/人工复核，重新执行只读状态核对",
            ["recollect_status_check_or_handoff_ai"],
        )
    report["trace_status"] = trace.get("status")
    report["stopped_at"] = trace.get("stopped_at")
    codes = hts._handoff_codes(trace)
    report["handoff_reason_codes"] = codes
    workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
    tparams = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    report["object"]["trace_parameter_id"] = tparams.get("questionnaire_id")

    if trace.get("schema") != rw.SCHEMA or workflow.get("id") != WORKFLOW_ID:
        return _finish(
            report, "evidence_insufficient", "workflow_mismatch",
            "轨迹 schema/工作流不是问卷状态只读核对操作，不能用于状态比较",
            "使用 questionnaire_status_check 工作流重新只读采集，不混用其他操作轨迹",
            ["recollect_status_check_or_handoff_ai"],
        )
    if tparams.get("questionnaire_id") != qid:
        report["object"]["matched"] = False
        return _finish(
            report, "object_mismatch", "request_parameter_mismatch",
            f"核对请求对象为 {qid}，但轨迹参数对象为 {tparams.get('questionnaire_id')!r}，对象不一致不比较状态",
            "保留现场并转 AI/人工复核对象身份；确认对象 ID 后重新只读核对，不据列表状态判可收卷",
            ["handoff_to_ai_or_human_review_object_identity", "recollect_after_object_binding_check"],
        )
    if trace.get("status") == "blocked":
        return _finish(
            report, "evidence_insufficient", "run_blocked",
            "执行守卫阻断了只读采集（零派发），未取得列表/详情状态证据",
            "核对 execution_guard 阻断原因并解除后，重新执行只读状态核对",
            ["recollect_status_check_or_handoff_ai"],
        )
    try:
        evidence_digest = hts.validate_trace_evidence(trace, root)
    except hts.TemplateInputError as exc:
        return _finish(
            report, "evidence_insufficient", getattr(exc, "code", None) or "evidence_invalid",
            "证据快照/窗口指纹或字节不一致（疑似篡改或证据不完整），不采信摘要、不比较状态",
            "保留现场并转 AI/人工复核证据完整性，重新执行只读状态核对",
            ["recollect_status_check_or_handoff_ai"],
        )
    report["evidence"]["trace_sha256"] = evidence_digest.get("trace_sha256")

    steps = trace.get("steps") if isinstance(trace.get("steps"), list) else []
    expected_ids = [item["step_id"] for item in rw._STEPS_BY_WORKFLOW[WORKFLOW_ID]]
    actual_ids = [step.get("step_id") if isinstance(step, dict) else None for step in steps]
    if actual_ids != expected_ids[:len(actual_ids)] or len(actual_ids) > len(expected_ids):
        return _finish(
            report, "evidence_insufficient", "step_sequence_invalid",
            "轨迹步骤顺序与状态只读工作流固定步骤不一致，证据不完整",
            "重新执行只读状态核对，保留原现场转 AI/人工复核",
            ["recollect_status_check_or_handoff_ai"],
        )
    by_id = {step["step_id"]: step for step in steps if isinstance(step, dict)}

    s1 = by_id.get("01-open-list")
    s2 = by_id.get("02-locate-object")
    s3 = by_id.get("03-open-detail")
    s4 = by_id.get("04-read-status")
    a2 = s2.get("actual") if isinstance(s2, dict) and isinstance(s2.get("actual"), dict) else {}
    a3 = s3.get("actual") if isinstance(s3, dict) and isinstance(s3.get("actual"), dict) else {}
    a4 = s4.get("actual") if isinstance(s4, dict) and isinstance(s4.get("actual"), dict) else {}
    report["evidence"]["list"] = _evidence_view(s2)
    report["evidence"]["detail_open"] = _evidence_view(s3)
    report["evidence"]["detail"] = _evidence_view(s4)
    report["object"].update({
        "selected_id": a2.get("selected_id"),
        "detail_requested_id": a3.get("requested_object_id"),
        "detail_object_id": a3.get("object_id"),
    })

    object_problem = None
    list_problem = None
    detail_problem = None
    false_missing_reason = None

    list_status = None
    list_semantics = None
    detail_status = None
    detail_semantics = None

    # 1) 列表快照：只从原始脱敏快照按对象 ID 取该行状态，并与步骤 actual 核对。
    if s2 is not None and isinstance(s2.get("evidence"), dict):
        list_ev = report["evidence"]["list"]
        try:
            raw_path = hts._resolve_inside(root, list_ev.get("snapshot_ref"), "list.snapshot_ref")
            list_raw = raw_path.read_bytes()
        except (hts.TemplateInputError, OSError):
            list_problem = "list_evidence_missing"
        else:
            rows = _parse_list_snapshot(list_raw)
            if rows is None:
                list_problem = "list_evidence_invalid"
            else:
                matches = [row for row in rows if row["id"] == qid]
                if len(matches) != 1:
                    object_problem = "object_ambiguous" if len(matches) > 1 else "object_missing"
                else:
                    row = matches[0]
                    report["object"]["list_row_id"] = row["id"]
                    list_ev["row_line"] = row["line"]
                    list_ev["row_open_id"] = row["open_id"]
                    list_ev["row_status_text"] = row["status"]
                    if a2.get("selected_id") is not None and a2.get("selected_id") != row["id"]:
                        object_problem = object_problem or "list_selected_mismatch"
                    if row["open_id"] != qid:
                        object_problem = object_problem or "object_binding_mismatch"
                    actual_present = a2.get("list_status_present")
                    actual_status = a2.get("list_status")
                    if actual_present is False:
                        if row["status"] not in ("-", ""):
                            list_problem = "list_status_evidence_mismatch"
                    elif actual_present is True:
                        if actual_status != row["status"]:
                            list_problem = "list_status_evidence_mismatch"
                        elif actual_status not in (None, ""):
                            list_status = actual_status
                    else:
                        # 兼容未带 list_status 标志的轨迹：快照有值才取，缺 "-" 不生成。
                        if row["status"] not in ("-", ""):
                            list_status = row["status"]
                    if list_status is not None:
                        lossless = a2.get("list_status_lossless")
                        if lossless is False:
                            list_problem = list_problem or "status_value_lossy"
                        elif lossless is None and hts._has_legacy_loss_marker(list_status):
                            list_problem = list_problem or "status_value_lossy"

    # 列表摘要也不得脱离快照声称状态（快照无状态时摘要写了状态即不采信摘要）。
    trace_result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
    if "list_status" in trace_result and trace_result.get("list_status") != list_status:
        list_problem = list_problem or "list_status_evidence_mismatch"

    # 2) 详情快照：有第 4 步读状态时以 04 快照为准；只在 03 停下时记录 03 已见状态供错配说明。
    detail_observed_step = None
    if s4 is not None:
        detail_observed_step = "04-read-status"
        detail_ev = report["evidence"]["detail"]
        if not isinstance(s4.get("evidence"), dict):
            detail_problem = "detail_evidence_missing"
        else:
            try:
                raw_path = hts._resolve_inside(root, detail_ev.get("snapshot_ref"), "detail.snapshot_ref")
                detail_raw = raw_path.read_bytes()
            except (hts.TemplateInputError, OSError):
                detail_problem = "detail_evidence_missing"
            else:
                raw, raw_status, raw_reason = hts._parse_last_target_snapshot(detail_raw)
                if raw is None:
                    detail_problem = "detail_evidence_invalid"
                else:
                    detail_ev["status_line"] = raw["lines"][-1] if raw.get("lines") else None
                    detail_ev["requested_label"] = raw.get("requested_label")
                    detail_ev["declared_match_count"] = raw.get("declared_match_count")
                    if raw.get("object_id") != qid:
                        if a3.get("object_id") is not None and raw.get("object_id") == a3.get("object_id"):
                            object_problem = object_problem or "detail_object_mismatch"
                        else:
                            detail_problem = detail_problem or "detail_status_evidence_mismatch"
                    if raw.get("requested_label") != STATUS_LABEL:
                        detail_problem = detail_problem or "detail_status_evidence_mismatch"
                    if s4.get("status") == "ok":
                        if (raw_status != "parsed" or raw.get("field_label") != STATUS_LABEL
                                or raw.get("declared_match_count") != 1
                                or not raw.get("value")):
                            detail_problem = detail_problem or "detail_status_evidence_mismatch"
                        else:
                            values = a4.get("values") if isinstance(a4.get("values"), list) else []
                            if (a4.get("object_id") != qid or a4.get("match_count") != 1
                                    or values != [raw.get("value")]):
                                detail_problem = detail_problem or "detail_status_evidence_mismatch"
                            else:
                                detail_status = raw.get("value")
                            observation = s4.get("observation")
                            if observation is not None:
                                if not isinstance(observation, dict) or (
                                    observation.get("kind") != "questionnaire_status"
                                    or observation.get("object_id") != qid
                                    or observation.get("field_label") != STATUS_LABEL
                                    or observation.get("match_count") != 1
                                    or observation.get("unique_value") != raw.get("value")
                                    or observation.get("values") != [raw.get("value")]
                                ):
                                    detail_problem = detail_problem or "observation_mismatch"
                                if (observation.get("evidence_line_cleaned") is True
                                        or observation.get("evidence_line_truncated") is True
                                        or observation.get("driver_value_lossless") is False):
                                    detail_problem = detail_problem or "status_value_lossy"
                            elif detail_status is not None and hts._has_legacy_loss_marker(detail_status):
                                detail_problem = detail_problem or "status_value_lossy"
                            result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
                            if "detail_status" in result and result.get("detail_status") != raw.get("value"):
                                detail_problem = detail_problem or "detail_status_evidence_mismatch"
                    else:
                        stop_code = next((code for code in codes if code in _STATUS_STOP_CODES), None)
                        if stop_code in ("target_missing", "target_empty", "status_missing"):
                            raw_values = a4.get("values") if isinstance(a4.get("values"), list) else []
                            empty_field_ok = (
                                raw.get("declared_match_count") == 1
                                and raw.get("field_line_count") == 1
                                and raw.get("field_label") == STATUS_LABEL
                                and raw.get("value") in ("", "-")
                                and a4.get("match_count") == 1
                                and len(raw_values) == 1 and raw_values[0] in ("", "-")
                            )
                            if ((raw.get("declared_match_count") == 0 and raw.get("field_line_count") == 0)
                                    or empty_field_ok):
                                false_missing_reason = "status_missing"
                            else:
                                false_missing_reason = "detail_status_evidence_mismatch"
                        elif stop_code in ("target_ambiguous", "status_ambiguous"):
                            if raw.get("declared_match_count", 0) < 2:
                                false_missing_reason = "detail_status_evidence_mismatch"
                            else:
                                false_missing_reason = "status_ambiguous"
                        else:
                            false_missing_reason = "detail_status_evidence_mismatch"
                        if trace_result.get("detail_status") not in (None, ""):
                            false_missing_reason = "detail_status_evidence_mismatch"
    elif s3 is not None and isinstance(s3.get("evidence"), dict):
        detail_observed_step = "03-open-detail"
        detail_ev = report["evidence"]["detail_open"]
        try:
            raw_path = hts._resolve_inside(root, detail_ev.get("snapshot_ref"), "detail_open.snapshot_ref")
            parsed = _parse_detail_snapshot(raw_path.read_bytes())
        except (hts.TemplateInputError, OSError):
            parsed = None
        if parsed is not None:
            value, _why, matched = _status_from_detail_fields(parsed["fields"])
            if matched:
                detail_ev["status_line"] = matched[0].get("line")
            detail_status = value

    if object_problem is not None:
        report["object"]["matched"] = False
    elif (a2.get("selected_id") == qid and a3.get("requested_object_id") == qid
          and a3.get("object_id") == qid and (s4 is None or a4.get("object_id") == qid)):
        report["object"]["matched"] = True
    else:
        report["object"]["matched"] = None
    report["object_id"] = (
        a3.get("object_id") if a3.get("object_id") else
        (a2.get("selected_id") if a2.get("selected_id") else qid)
    )
    report["list_status"] = list_status
    report["detail_status"] = detail_status

    # 3) 对象错配优先：对象不一致不比较两侧状态。
    object_codes = [code for code in codes if code in _OBJECT_CODES]
    if a3.get("requested_object_id") is not None and a3.get("requested_object_id") != qid:
        object_problem = object_problem or "detail_object_mismatch"
    if a3.get("object_id") is not None and a3.get("object_id") != qid:
        object_problem = object_problem or "object_rebind_detected"
    if a2.get("selected_id") is not None and a2.get("selected_id") != qid:
        object_problem = object_problem or "list_selected_mismatch"
    if object_problem is None and object_codes:
        object_problem = object_codes[0]
    if object_problem is not None:
        reason = object_problem or (object_codes[0] if object_codes else "object_mismatch")
        report["object"]["matched"] = False
        report["comparable"] = False
        report["comparison"] = "not_compared"
        side = (
            f"请求对象={qid}，列表行={report['object'].get('list_row_id') or report['object'].get('selected_id')}，"
            f"详情请求={report['object'].get('detail_requested_id')}，详情实际={report['object'].get('detail_object_id')}"
        )
        return _finish(
            report, "object_mismatch", reason,
            f"对象错配（{reason}）：{side}；对象不一致，不比较列表状态与详情状态",
            "保留现场并转 AI/人工复核对象身份与入口绑定；确认同对象后重新只读核对，不据列表状态判可收卷",
            ["handoff_to_ai_or_human_review_object_identity", "recollect_after_object_binding_check"],
        )

    # 4) 采集未完成（非状态缺失类停止）或证据损坏/丢失：不比较、不生成状态。
    if trace.get("status") != "ok" and not (s4 is not None and any(c in _STATUS_STOP_CODES for c in codes)):
        reason = codes[0] if codes else ("run_blocked" if trace.get("status") == "blocked" else "run_incomplete")
        return _finish(
            report, "evidence_insufficient", reason,
            f"只读采集未完成（{reason}），未取得可核对的列表与详情状态证据",
            "保留现场并转 AI/人工复核未完成原因；重新执行只读状态核对，不把缺失当已知状态",
            ["recollect_status_check_or_handoff_ai"],
        )
    for problem in (list_problem, detail_problem, false_missing_reason):
        if problem in ("status_value_lossy", "detail_status_evidence_mismatch", "observation_mismatch",
                       "list_status_evidence_mismatch", "list_evidence_missing", "list_evidence_invalid",
                       "detail_evidence_missing", "detail_evidence_invalid", "detail_status_evidence_mismatch"):
            text = {
                "status_value_lossy": "状态值被脱敏清洗或截断，原始状态可能已丢字，不能无损比较",
                "detail_status_evidence_mismatch": "详情状态快照与轨迹摘要/actual 不一致，或摘要声称的状态在快照中不存在；不采信摘要、不凭空生成状态",
                "observation_mismatch": "详情状态结构化观测与原始快照不一致，证据不可采信",
                "list_status_evidence_mismatch": "列表行原始状态与步骤 actual 不一致，证据不可采信",
                "list_evidence_missing": "缺少列表步骤原始快照，无法核对列表状态",
                "list_evidence_invalid": "列表原始快照格式不可读，无法无损核对状态",
                "detail_evidence_missing": "缺少详情状态步骤原始快照",
                "detail_evidence_invalid": "详情状态原始快照格式不可读",
            }[problem]
            return _finish(
                report, "evidence_insufficient", problem, text,
                "重新执行只读状态核对并保留原现场转 AI/人工复核；证据不可采信时不下矛盾结论、不臆造状态、不判可收卷",
                ["recollect_status_check_or_handoff_ai"],
            )

    # 5) 状态缺失（列表或详情任一缺失/空白/重复）——缺失不生成状态。
    if list_status is None or detail_status is None:
        if false_missing_reason == "status_ambiguous" or a4.get("match_count", 0) > 1:
            reason = "status_ambiguous"
            detail_text = "详情页存在多个“状态”字段，无法唯一读取详情状态"
        elif list_status is None and detail_status is None:
            reason = "status_missing"
            detail_text = "列表状态与详情状态均缺失"
        elif list_status is None:
            reason = "list_status_missing"
            detail_text = "列表行未提供状态（不把缺失当已知状态或默认可收卷）"
        else:
            reason = "detail_status_missing" if false_missing_reason != "status_missing" else "status_missing"
            detail_text = "详情页未提供“状态”字段或为空（快照无状态时不凭空生成）"
        report["comparable"] = False
        report["comparison"] = "not_compared"
        return _finish(
            report, "status_missing", reason,
            f"状态缺失：{detail_text}；列表状态={list_status!r}，详情状态={detail_status!r}，不做比较",
            "先恢复/补齐页面状态展示或读回范围，再重新执行只读状态核对；缺失状态不得当作已知，也不得据此判断可收卷",
            ["restore_or_fix_status_display", "recollect_status_check"],
        )

    # 6) 语义可比才比较：未知词不比较、不猜语义。
    list_semantics = status_semantics(list_status)
    detail_semantics = status_semantics(detail_status)
    report["list_status_canonical"] = list_semantics["canonical"] if list_semantics else None
    report["detail_status_canonical"] = detail_semantics["canonical"] if detail_semantics else None
    report["list_stability"] = list_semantics["stability"] if list_semantics else None
    report["detail_stability"] = detail_semantics["stability"] if detail_semantics else None
    unknown_sides = []
    if list_semantics is None:
        unknown_sides.append("list")
    if detail_semantics is None:
        unknown_sides.append("detail")
    if unknown_sides:
        report["unknown_sides"] = unknown_sides
        report["comparable"] = False
        report["comparison"] = "not_compared"
        report["list_status_canonical"] = None
        report["detail_status_canonical"] = None
        report["list_stability"] = None
        report["detail_stability"] = None
        return _finish(
            report, "unknown_status_word", "unknown_status_word",
            f"存在未知状态词（{'、'.join(unknown_sides)}侧），无法确认语义可比，不比较：列表状态={list_status!r}，详情状态={detail_status!r}",
            "人工确认未知状态词含义并补充状态词表/语义映射后重新只读核对；确认前不比较、不判矛盾、不凭列表状态判可收卷",
            ["confirm_status_word_semantics", "extend_status_vocabulary_and_recheck"],
        )

    report["comparable"] = True
    if list_semantics["canonical"] == detail_semantics["canonical"]:
        report["comparison"] = "equal"
        extra = ""
        if "transient" in (list_semantics["stability"], detail_semantics["stability"]):
            extra = "（两侧均为过渡状态词，仅代表本次采样一致）"
        return _finish(
            report, "consistent", "list_detail_status_consistent",
            f"列表状态与详情状态语义一致（列表={list_status}，详情={detail_status}，规范语义={list_semantics['canonical']}）{extra}",
            "无需跟进；仅表示本次只读观察列表与详情状态一致，不判定可收卷或业务通过",
            [],
        )

    report["comparison"] = "different"
    if "transient" in (list_semantics["stability"], detail_semantics["stability"]):
        transient_side = [
            name for name, sem in (("列表", list_semantics), ("详情", detail_semantics))
            if sem["stability"] == "transient"
        ]
        return _finish(
            report, "transient_change", "transient_status_difference",
            f"两侧状态不一致但含临时/过渡状态（{'、'.join(transient_side)}侧）：列表={list_status}，详情={detail_status}；可能是两次只读采样之间的临时变化，不判为稳定状态矛盾",
            "等待状态稳定后重新执行只读状态核对（新一轮列表→详情）；持续不一致再保留证据转 AI/人工复核，期间不据列表状态判可收卷",
            ["wait_for_stable_then_recheck"],
        )
    return _finish(
        report, "contradiction", "list_detail_status_contradiction",
        f"同一对象且语义可比的稳定状态不一致：列表={list_status}（{list_semantics['canonical']}），详情={detail_status}（{detail_semantics['canonical']}），为矛盾候选",
        "保留两侧脱敏证据并转 AI/人工复核（核对读写一致性/缓存/同步或数据缺陷）；必要时重新独立只读核对，不据列表状态判可收卷",
        ["handoff_to_ai_or_human_review", "independent_readonly_recheck"],
    )


def run_status_check(*, base_url, questionnaire_id, run_id, round_id, out_dir,
                     timeout_ms=rw.DEFAULT_TIMEOUT_MS, allowed_origins=None,
                     guard_state=None, browser_channel=rw.DEFAULT_BROWSER_CHANNEL,
                     driver_factory=None):
    """S6 运行入口：复用 rw.run_workflow 采集并落盘 status-report.json。"""
    trace = rw.run_workflow(
        workflow_id=WORKFLOW_ID,
        base_url=base_url,
        questionnaire_id=questionnaire_id,
        run_id=run_id,
        round_id=round_id,
        out_dir=out_dir,
        guard_state=guard_state,
        browser_channel=browser_channel,
        timeout_ms=timeout_ms,
        allowed_origins=allowed_origins,
        driver_factory=driver_factory,
    )
    report = assess_status_trace(out_dir, questionnaire_id=questionnaire_id)
    _write_json(Path(out_dir) / REPORT_FILENAME, report)
    return {"trace": trace, "report": report}


def interface_record():
    """为 S7 资产/正式入口接入提供的操作接口记录（只读、可 JSON 序列化）。"""
    return {
        "schema": INTERFACE_SCHEMA,
        "tool_version": TOOL_VERSION,
        "operation_id": WORKFLOW_ID,
        "operation_name": "问卷状态只读核对",
        "workflow_id": WORKFLOW_ID,
        "workflow_version": rw.WORKFLOW_VERSION,
        "mutation": False,
        "read_only": True,
        "reuses": {
            "workflow_module": "scripts/readonly_ui_workflow.py",
            "driver_protocol": "open_list/open_detail/snapshot（PlaywrightDriver 与 EgoBrowserDriver 同结构快照）",
            "guard": "execution_guard.before/record（target=questionnaire_status_check）",
            "evidence": "trace.json + evidence/*.txt + windows/*.json + cost-records.jsonl",
        },
        "parameters": [
            {"name": "questionnaire_id", "required": True, "type": "id", "binding": "runtime"},
        ],
        "fixed_steps": [dict(step) for step in rw._STEPS_BY_WORKFLOW[WORKFLOW_ID]],
        "allowed_actions": list(rw.STATUS_ALLOWED_ACTIONS),
        "status_label": STATUS_LABEL,
        "status_vocabulary": {word: dict(meta) for word, meta in STATUS_VOCABULARY.items()},
        "outcomes": list(OUTCOMES),
        "report_schema": SCHEMA,
        "report_file": REPORT_FILENAME,
        "report_fields": [
            "questionnaire_id", "object_id", "object", "status_label", "list_status",
            "detail_status", "list_status_canonical", "detail_status_canonical",
            "list_stability", "detail_stability", "comparable", "comparison",
            "outcome", "reason", "reason_text", "follow_up", "follow_up_codes",
            "unknown_sides", "evidence", "collectible_claimed", "collectible_judgement",
            "business_verdict_claimed", "policy",
        ],
        "evidence_fields": {
            "list": ["snapshot_ref", "window_ref", "snapshot_sha256", "row_line"],
            "detail_open": ["snapshot_ref", "window_ref", "snapshot_sha256"],
            "detail": ["snapshot_ref", "window_ref", "snapshot_sha256", "status_line"],
        },
        "entry_points": {
            "python_run": "scripts.questionnaire_status_check.run_status_check",
            "python_assess": "scripts.questionnaire_status_check.assess_status_trace",
            "python_interface": "scripts.questionnaire_status_check.interface_record",
            "workflow_entry": "scripts.readonly_ui_workflow.run_workflow(workflow_id='questionnaire_status_check', ...)",
            "cli_run": "python scripts/questionnaire_status_check.py run --base-url <origin> --questionnaire-id <id> --run-id <run> --round-id <round> --out-dir <new_dir>",
            "cli_assess": "python scripts/questionnaire_status_check.py assess --trace-dir <run_dir> --questionnaire-id <id>",
            "cli_interface": "python scripts/questionnaire_status_check.py interface",
        },
        "boundaries": {
            "collectible_judgement": "not_supported",
            "list_status_cannot_determine_collectible": True,
            "business_verdict_claimed": False,
            "missing_status_never_fabricated": True,
            "s7_notes": "S7 应按项目/环境/版本/操作绑定资产，operation_id=questionnaire_status_check；不得复用旧 linked_target 模板资产或把本操作结果当作可收卷/业务通过结论",
        },
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="questionnaire_status_check.py",
        description="问卷状态只读核对操作（复用既有只读工作流/快照/守卫；不判定可收卷）",
    )
    sub = parser.add_subparsers(dest="cmd")
    run_p = sub.add_parser("run", help="只读采集列表/详情状态并生成核对报告")
    run_p.add_argument("--base-url", required=True)
    run_p.add_argument("--questionnaire-id", required=True)
    run_p.add_argument("--run-id", required=True)
    run_p.add_argument("--round-id", required=True)
    run_p.add_argument("--out-dir", required=True)
    run_p.add_argument("--guard-state", default=None)
    run_p.add_argument("--browser-channel", default=rw.DEFAULT_BROWSER_CHANNEL)
    run_p.add_argument("--timeout-ms", type=int, default=rw.DEFAULT_TIMEOUT_MS)
    run_p.add_argument("--allow-origin", action="append", default=None)

    assess_p = sub.add_parser("assess", help="对既有状态核对轨迹重新只读核对并输出报告")
    assess_p.add_argument("--trace-dir", required=True)
    assess_p.add_argument("--questionnaire-id", required=True)
    assess_p.add_argument("--out", default=None)

    sub.add_parser("interface", help="输出供 S7 接入的操作接口记录 JSON")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == "run":
            result = run_status_check(
                base_url=args.base_url, questionnaire_id=args.questionnaire_id,
                run_id=args.run_id, round_id=args.round_id, out_dir=args.out_dir,
                timeout_ms=args.timeout_ms, allowed_origins=args.allow_origin,
                guard_state=args.guard_state, browser_channel=args.browser_channel,
            )
            result = result["report"]
        elif args.cmd == "assess":
            result = assess_status_trace(args.trace_dir, questionnaire_id=args.questionnaire_id)
            if args.out:
                _write_json(args.out, result)
        elif args.cmd == "interface":
            result = interface_record()
        else:
            parser.print_help()
            return 2
    except (rw.WorkflowInputError, hts.TemplateInputError, ValueError, OSError, TypeError) as exc:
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
