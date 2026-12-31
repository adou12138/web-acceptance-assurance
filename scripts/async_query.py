#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""异步查询/操作观察的确定性判读（async-query/1）。

核心规则：
- 异步动作进行中看到的旧结果（上一次操作残留）不可判失败；必须等到**同一 operation_id**
  的终态响应，再读回页面显示值。
- 覆盖：延迟（等待中→终态成功）、无变化（终态结果与操作前一致，不算失败）、乱序
  （旧操作响应晚到：页面保留目标终态值则忽略；旧结果覆盖终态值则判失败）、真实失败
  （目标操作终态失败）、超时（到期限仍无终态 → pending_verification 待核实，不判失败）。
- 禁止固定睡眠与重复写：等待策略必须是条件等待；写操作只能触发一次。违反时判 invalid，
  不把这类观察当通过或失败证据。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCHEMA = "async-query/1"
VALID_WAIT_METHODS = {
    "condition_wait", "condition", "raf_condition", "mutation_observer",
    "event_wait", "playwright_wait_for", "wait_for_condition",
}
TERMINAL_TYPES = {
    "response", "result", "terminal", "completed", "complete", "done",
    "failed", "failure", "error", "cancelled", "canceled",
}
FAILURE_STATUSES = {"failed", "failure", "error", "rejected", "cancelled", "canceled"}
SUCCESS_STATUSES = {"success", "succeeded", "done", "completed", "complete", "ok"}
UI_TYPES = {"ui", "display", "displayed", "rendered", "dom"}


def _norm(value):
    return str(value or "").strip().lower()


def _same(left, right):
    return str(left).strip() == str(right).strip()


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _ordered_events(trace):
    events = trace.get("events")
    if not isinstance(events, list):
        events = []
    rows = [(i, e) for i, e in enumerate(events) if isinstance(e, dict)]
    if rows and all(isinstance(e.get("seq"), (int, float)) for _, e in rows):
        rows.sort(key=lambda pair: (pair[1].get("seq"), pair[0]))
    return rows


def _is_terminal_event(event):
    etype = _norm(event.get("type") or event.get("phase") or event.get("kind"))
    status = _norm(event.get("status") or event.get("state"))
    return (etype in TERMINAL_TYPES or status in SUCCESS_STATUSES | FAILURE_STATUSES
            or event.get("terminal") is True)


def _event_value(event, *keys):
    for key in keys:
        if key in event and event.get(key) is not None:
            return event.get(key)
    return None


def _terminal_result(event):
    return _event_value(event, "result", "value", "data", "displayed_result", "output")


def _ui_value_from_event(event):
    return _event_value(event, "value", "result", "displayed_result", "text", "output")


def evaluate(trace):
    """判读一条 async-query/1 轨迹；返回确定性 verdict 与依据，不替代业务裁决。"""
    if not isinstance(trace, dict):
        raise ValueError("async trace 必须是对象")
    violations = []
    operation_id = trace.get("operation_id") or (trace.get("operation") or {}).get("id")
    if not str(operation_id or "").strip():
        violations.append({"code": "operation_id_missing",
                           "message": "缺少 operation_id，无法确认等待的是同一操作终态"})
    operation_id = str(operation_id or "").strip()
    wait = trace.get("wait") if isinstance(trace.get("wait"), dict) else {}
    method = _norm(wait.get("method") or trace.get("wait_method"))
    if not method:
        violations.append({"code": "wait_method_missing",
                           "message": "未声明等待策略；须使用条件等待并等待同操作终态，不能靠固定睡眠"})
    elif method in {"fixed_sleep", "sleep", "fixed_delay", "blind_wait"} or "sleep" in method:
        violations.append({"code": "fixed_sleep_disallowed",
                           "message": "禁止固定睡眠（sleep/固定延时）作为异步等待策略；须等待同操作终态条件"})
    elif method not in VALID_WAIT_METHODS:
        violations.append({"code": "wait_method_unknown", "method": method,
                           "message": f"等待策略 {method!r} 不是可核验的条件等待"})
    sleep_ms = _as_float(wait.get("sleep_ms") or trace.get("sleep_ms") or trace.get("fixed_sleep_ms"), 0.0)
    if sleep_ms > 0 and not any(v["code"] == "fixed_sleep_disallowed" for v in violations):
        violations.append({"code": "fixed_sleep_disallowed",
                           "message": f"记录到固定睡眠 {sleep_ms}ms；须改为条件等待"})

    attempts = trace.get("attempts", trace.get("write_attempts"))
    is_write = trace.get("write") is True or _norm(trace.get("kind")) in {
        "write", "submit", "create", "update", "delete", "mutate"}
    if attempts is not None and _as_float(attempts, 1.0) > 1 and is_write:
        violations.append({"code": "repeated_write_disallowed", "attempts": attempts,
                           "message": "同一写操作被重复触发；结果未知应先独立读回，禁止重复写"})
    for key in ("write_count", "repeat_writes", "repeated_writes"):
        if _as_float(trace.get(key), 0.0) > 1 and is_write:
            violations.append({"code": "repeated_write_disallowed", "field": key,
                               "value": trace.get(key),
                               "message": "同一写操作重复触发超过一次"})
            break

    rows = _ordered_events(trace)
    action_events = 0
    for _, event in rows:
        etype = _norm(event.get("type") or event.get("phase") or event.get("kind"))
        event_op = str(event.get("operation_id") or "").strip()
        if etype in {"action", "trigger", "write", "click"} and (not event_op or event_op == operation_id):
            action_events += 1
    if is_write and action_events > 1:
        violations.append({"code": "repeated_write_disallowed", "action_events": action_events,
                           "message": f"同一写操作出现 {action_events} 次触发事件；禁止重复写"})

    before_raw = trace.get("before")
    if isinstance(before_raw, dict) and "value" in before_raw:
        before_value = before_raw.get("value")
    elif "before_value" in trace:
        before_value = trace.get("before_value")
    else:
        before_value = before_raw

    terminal = None
    terminal_index = -1
    for index, event in rows:
        event_op = str(event.get("operation_id") or "").strip()
        if event_op == operation_id and _is_terminal_event(event):
            terminal = event
            terminal_index = index
    top_terminal = trace.get("terminal")
    if isinstance(top_terminal, dict):
        top_op = str(top_terminal.get("operation_id") or operation_id).strip()
        status = _norm(top_terminal.get("status") or top_terminal.get("state"))
        if top_op == operation_id and (terminal is None or top_terminal.get("at_ms", 0) >= terminal.get("at_ms", 0)):
            terminal = top_terminal

    stale_responses = []
    out_of_order = False
    for index, event in rows:
        event_op = str(event.get("operation_id") or "").strip()
        if event_op and event_op != operation_id and _is_terminal_event(event):
            stale_responses.append(event)
            if terminal_index >= 0 and index > terminal_index:
                out_of_order = True
            elif terminal is not None and _as_float(event.get("at_ms"), 0) >= _as_float(
                    terminal.get("at_ms"), 0) and terminal_index >= 0:
                out_of_order = True

    ui_rows = []
    for index, event in rows:
        etype = _norm(event.get("type") or event.get("phase") or event.get("kind"))
        if etype in UI_TYPES:
            ui_rows.append((index, event))
    ui_value = None
    ui_source_op = None
    ui_at = None
    if ui_rows:
        _, last_ui = ui_rows[-1]
        ui_value = _ui_value_from_event(last_ui)
        ui_source_op = last_ui.get("source_operation_id")
        if ui_source_op is None and str(last_ui.get("operation_id") or "").strip() not in ("", operation_id):
            ui_source_op = last_ui.get("operation_id")
        ui_at = last_ui.get("at_ms")
    top_ui = trace.get("ui") if isinstance(trace.get("ui"), dict) else {}
    if ui_value is None and "displayed_result" in top_ui:
        ui_value = top_ui.get("displayed_result")
        ui_source_op = top_ui.get("source_operation_id")
        ui_at = top_ui.get("at_ms")
    elif ui_value is None and "value" in top_ui:
        ui_value = top_ui.get("value")
        ui_source_op = top_ui.get("source_operation_id")
        ui_at = top_ui.get("at_ms")
    if ui_value is None and "displayed_result" in trace:
        ui_value = trace.get("displayed_result")
    if ui_value is None and "after" in trace:
        after_raw = trace.get("after")
        ui_value = after_raw.get("value") if isinstance(after_raw, dict) and "value" in after_raw else after_raw

    elapsed = _as_float(wait.get("elapsed_ms"), 0.0)
    if elapsed <= 0:
        times = [_as_float(e.get("at_ms"), 0.0) for _, e in rows]
        if ui_at is not None:
            times.append(_as_float(ui_at, 0.0))
        elapsed = max(times) if times else 0.0
    timeout_ms = _as_float(wait.get("timeout_ms", trace.get("timeout_ms")), 0.0)
    timed_out = bool(trace.get("timed_out") is True or wait.get("timed_out") is True
                     or (timeout_ms > 0 and elapsed >= timeout_ms))
    terminal_status = _norm(terminal.get("status") or terminal.get("state")) if terminal else ""
    terminal_result = _terminal_result(terminal) if terminal else None
    stale_visible = False
    if terminal is None:
        stale_op = str(ui_source_op or "").strip()
        stale_visible = bool((stale_op and stale_op != operation_id)
                             or (before_value is not None and ui_value is not None
                                 and _same(ui_value, before_value)))

    base = {
        "schema": SCHEMA, "operation_id": operation_id,
        "wait_method": method or None, "timeout_ms": timeout_ms or None,
        "elapsed_ms": elapsed, "violations": violations,
        "terminal": terminal, "terminal_status": terminal_status or None,
        "displayed_result": ui_value, "displayed_operation_id": str(ui_source_op) if ui_source_op else None,
        "before_value": before_value,
        "stale_visible_before_terminal": stale_visible,
        "stale_responses": len(stale_responses), "out_of_order": out_of_order,
        "stale_responses_ignored": 0, "is_failure": False,
        "failure_source": None, "requires_wait": False, "timeout_pending": False,
    }
    if violations:
        base.update({"verdict": "invalid", "reason": "invalid_async_evidence"})
        return base
    if terminal is None:
        if timed_out:
            base.update({"verdict": "pending_verification", "timeout_pending": True,
                         "reason": "wait_timeout_without_terminal"})
            return base
        base.update({"verdict": "pending_wait", "requires_wait": True,
                     "reason": "waiting_same_operation_terminal"})
        return base
    if terminal_status in FAILURE_STATUSES:
        base.update({"verdict": "failed", "is_failure": True,
                     "failure_source": "terminal_failure",
                     "reason": f"terminal_failure:{terminal_status or 'failed'}"})
        return base
    if terminal_status and terminal_status not in SUCCESS_STATUSES and not terminal_status.startswith("2"):
        base.update({"verdict": "pending_verification",
                     "reason": f"unrecognized_terminal_status:{terminal_status}"})
        return base
    if ui_value is None:
        base.update({"verdict": "pending_verification",
                     "reason": "missing_ui_readback_after_terminal"})
        return base
    if _same(ui_value, terminal_result):
        if ui_source_op and str(ui_source_op) != operation_id:
            base.update({"verdict": "failed", "is_failure": True,
                         "failure_source": "ui_source_mismatch",
                         "reason": "ui_value_matches_terminal_but_source_operation_mismatch"})
            return base
        base.update({"stale_responses_ignored": len(stale_responses) if out_of_order else 0})
        verdict = ("settled_no_change" if before_value is not None
                   and _same(terminal_result, before_value) else "settled_success")
        base.update({"verdict": verdict, "reason": verdict})
        return base
    stale_values = {str(_terminal_result(e)).strip() for e in stale_responses}
    if str(ui_value).strip() in stale_values and out_of_order:
        base.update({"verdict": "failed", "is_failure": True,
                     "failure_source": "stale_result_overwrite",
                     "reason": "stale_result_visible_after_terminal"})
        return base
    base.update({"verdict": "failed", "is_failure": True,
                 "failure_source": "result_mismatch",
                 "reason": "ui_result_mismatch_after_terminal"})
    return base


def main(argv=None):
    ap = argparse.ArgumentParser(description="异步查询/操作观察判读（async-query/1）")
    ap.add_argument("--input", required=True, help="轨迹 JSON 文件")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    payload = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    trace = payload[0] if isinstance(payload, list) and payload else payload
    result = evaluate(trace)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
