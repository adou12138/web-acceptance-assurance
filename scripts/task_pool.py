#!/usr/bin/env python3
"""统一测试任务池（只读派生视图）：正式用例、关联候选、动态探索、异常线索、阻塞恢复与补漏任务。

不新建正式台账：执行事实仍以 execution_ledger/探索清单/候选文件为来源，本脚本只生成
统一待办视图与候选去向检查，防止“生成了候选却没有任何处理记录”。
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
from pathlib import Path

SCHEMA = "task-pool/1"
TOOL_VERSION = "1.2"
DISPOSITIONS = ("ready", "merged", "prepare", "blocked", "approval_required", "not_applicable", "deferred")
SOURCES = ("formal", "related", "exploration", "lead", "recovery", "gap_fill")
# 授权语义分档：只读 / 已授权且可恢复的写 / 不可逆或高影响写 / 属性或授权不明。
AUTH_TIERS = ("readonly", "write_recoverable", "write_irreversible", "unknown")
AUTH_DECISIONS = ("allowed", "approval_required", "denied")
# 执行许可状态（与授权判断分离）：未评估 / 允许规划 / 授权满足 / 可执行 / 明确禁止 / 状态未知。
# 任务池只派生待办，不签发执行许可；`executable` 仍由闭环登记结合阶段凭据决定。
PERMIT_STATES = ("not_assessed", "planning_only", "authorized", "executable", "denied", "state_unknown")
PERMIT_TEXT = {
    "not_assessed": "未评估：缺少授权判断，不得执行，也不等同明确禁止",
    "planning_only": "允许规划：可以形成执行意图，但授权尚未放行",
    "authorized": "授权满足：授权在范围内，仍须阶段闸门与前置条件满足才可执行",
    "executable": "可执行：授权、阶段闸门、前置条件与副作用条件均满足",
    "denied": "明确禁止：超范围或存在明确禁止条件，任何来源不得覆盖",
    "state_unknown": "状态未知：存在结果未知或未核副作用，须先核实当前状态",
}
# 恢复语义：已完成的旧任务不再排队；未完成先区分正在执行、结果未知与未执行。
RECOVERY_STATES = ("done", "in_progress", "result_unknown", "not_executed")
TRACE_FIELDS = ("source", "object", "entry", "operation", "expected", "authorization",
                "precondition", "status")


def _text(value):
    return str(value).strip() if value is not None else ""


def _scope_matches(operation, policy):
    """范围核对：环境与角色必须双向声明一致，缺一项即视为未核实。"""
    env, role = _text(operation.get("environment")), _text(operation.get("role"))
    penv, prole = _text(policy.get("environment")), _text(policy.get("role"))
    return bool(env and role and env == penv and role == prole)


def classify_authorization(operation, policy):
    """判定一项操作在当前授权声明下的档位与决定。

    operation: {object, action, requires_write(bool|None), recoverable(bool|None), environment, role}
    policy: {environment, role, readonly(bool), writes:[{object, action, recoverable, recovery}],
             approvals:[{object, action, approval_ref}]}
    缺声明或属性不明一律 approval_required，不默认放行。
    """
    if not isinstance(operation, dict):
        raise ValueError("operation 必须是对象")
    policy = policy if isinstance(policy, dict) else {}
    obj, action = _text(operation.get("object")), _text(operation.get("action"))
    write = operation.get("requires_write")
    if not isinstance(write, bool):
        tier = "unknown"
    elif write is False:
        tier = "readonly"
    elif operation.get("recoverable") is True:
        tier = "write_recoverable"
    elif operation.get("recoverable") is False:
        tier = "write_irreversible"
    else:
        tier = "unknown"
    result = {"tier": tier, "decision": "approval_required", "reason": "", "object": obj, "action": action}

    def need(reason):
        result["reason"] = reason
        return result

    if tier == "unknown":
        if operation.get("prohibited") is True:
            result.update(decision="denied", reason="操作被明确禁止")
            return result
        return need("动作属性不明（未声明是否写入或是否可恢复），需先分类")
    if operation.get("prohibited") is True:
        result.update(decision="denied", reason="操作被明确禁止")
        return result
    for deny in (policy.get("denies") or []):
        if not isinstance(deny, dict):
            continue
        d_obj, d_action = _text(deny.get("object")), _text(deny.get("action"))
        if (not d_obj or d_obj in ("*", obj)) and (not d_action or d_action in ("*", action)):
            result.update(decision="denied", reason="授权声明明确禁止：" + (_text(deny.get("reason")) or "超出允许范围"))
            return result
    if not obj or not action:
        return need("业务对象或动作未声明，无法核对授权范围")
    if not _scope_matches(operation, policy):
        return need("环境/角色与授权声明范围不一致或未声明")
    approvals = [a for a in (policy.get("approvals") or []) if isinstance(a, dict)]
    approval = next((a for a in approvals if _text(a.get("object")) == obj and _text(a.get("action")) == action
                     and _text(a.get("approval_ref"))), None)
    if tier == "readonly":
        if policy.get("readonly") is True:
            result.update(decision="allowed", reason="已声明只读授权且在范围内")
        else:
            need("未声明只读授权")
        return result
    if policy.get('writes_allowed') is False:
        result.update(decision="denied", reason="当前授权明确禁止写入")
        return result
    if tier == "write_recoverable":
        if approval:
            result.update(decision="allowed", reason=f"逐次确认已提供：{_text(approval.get('approval_ref'))}")
            return result
        entry = next((w for w in (policy.get("writes") or []) if isinstance(w, dict)
                      and _text(w.get("object")) == obj and _text(w.get("action")) == action
                      and w.get("recoverable") is True and _text(w.get("recovery"))), None)
        if entry and policy.get("writes_allowed") is not False:
            result.update(decision="allowed", reason=f"已授权可恢复写入，恢复：{_text(entry.get('recovery'))}")
        else:
            need("可恢复写入未在授权清单内（需给出对象、动作与恢复方式）")
        return result
    # write_irreversible
    if approval:
        result.update(decision="allowed", reason=f"不可逆/高影响写入已逐次确认：{_text(approval.get('approval_ref'))}")
    else:
        need("不可逆或高影响写入必须逐次确认，授权声明不能替代")
    return result


def classify_permit(task):
    """把授权判断、结果状态与执行条件合成为单一许可状态；明确禁止不可被来源或后续转换覆盖。"""
    if not isinstance(task, dict):
        raise ValueError("task 必须是对象")
    auth = task.get("authorization")
    decision = (auth.get("decision") if isinstance(auth, dict)
                else _text(auth) if isinstance(auth, str) else None)
    if decision == "denied" or task.get("prohibited") is True or task.get("execution_allowed") is False:
        reason = (auth.get("reason") if isinstance(auth, dict) else None) or "存在明确禁止执行条件"
        return {"state": "denied", "reason": reason, "source": "authorization"}
    recovery = task.get("recovery")
    if (task.get("result_unknown") is True
            or (isinstance(recovery, dict) and recovery.get("state") == "result_unknown")
            or task.get("side_effect_pending") is True):
        return {"state": "state_unknown",
                "reason": "存在结果未知或未核副作用，须先核对当前状态，不能直接执行或重放",
                "source": "result_state"}
    if not decision:
        return {"state": "not_assessed", "reason": "尚未完成授权判断（缺少 authorization.decision）",
                "source": "authorization"}
    if decision != "allowed":
        return {"state": "planning_only",
                "reason": (_text(auth.get("reason")) if isinstance(auth, dict) else None)
                or "授权未放行，只能规划不能执行",
                "source": "authorization"}
    gate = task.get("gate") if isinstance(task.get("gate"), dict) else None
    precondition = task.get("precondition")
    gate_ok = isinstance(gate, dict) and gate.get("passed") is True
    precondition_ok = (isinstance(precondition, dict) and precondition.get("satisfied") is True) \
        or task.get("precondition_satisfied") is True
    if task.get("disposition") == "ready" and gate_ok and precondition_ok:
        return {"state": "executable", "reason": "授权、阶段闸门与前置条件均满足",
                "source": "combined"}
    missing = []
    if task.get("disposition") != "ready":
        missing.append("disposition")
    if not gate_ok:
        missing.append("gate")
    if not precondition_ok:
        missing.append("precondition")
    labels = {"gate": "阶段闸门未通过", "precondition": "前置条件未满足",
              "disposition": "任务未处于 ready"}
    detail = "、".join(labels[item] for item in missing)
    return {"state": "authorized",
            "reason": "授权在范围内；仍须阶段闸门、前置条件与 ready 状态核实后才可执行"
                      + (f"（未满足：{detail}）" if detail else ""),
            "missing": missing, "source": "authorization"}


def classify_recovery(outcome=None, live_attempts=()):
    """从执行事实判定任务恢复语义；结果未知时禁止直接重放。"""
    outcome = outcome if isinstance(outcome, dict) else {}
    pending = [str(a) for a in (outcome.get("unfinished_attempts") or []) if _text(a)]
    live = {str(a) for a in live_attempts}
    base = {"outcome_status": outcome.get("status"), "unfinished_attempts": pending,
            "attempt_ids": list(outcome.get("attempt_ids") or [])}
    if pending:
        if all(a in live for a in pending):
            return {**base, "state": "in_progress", "replay_allowed": False,
                    "next_action": "wait_or_stop", "reason": "执行中，等待收尾或停止，不另起重复尝试"}
        return {**base, "state": "result_unknown", "replay_allowed": False,
                "next_action": "reconcile_state_first",
                "reason": "已有 BEGIN 无 FINISH：副作用未知，必须先核对对象当前状态，不能直接重放"}
    if outcome.get("status") in ("PASS", "FAIL", "SKIPPED"):
        return {**base, "state": "done", "replay_allowed": False, "next_action": "none",
                "result": outcome.get("status"), "reason": "已有终态结果，不重复排队"}
    return {**base, "state": "not_executed", "replay_allowed": True,
            "next_action": "queue_if_authorized", "reason": "尚未执行，可在授权与闸门满足时排队"}


def audit_tasks(tasks):
    """检查任务闭环不变量：来源可追、越权不执行、已完成不重排、未知结果不重放、阻塞不冒充通过。"""
    problems = []
    for task in _rows(tasks):
        tid = str(task.get("id") or "")
        if not tid:
            problems.append({"task_id": "", "kind": "missing_id", "detail": "任务缺少编号"})
            continue
        auth = task.get("authorization")
        tier = auth.get("tier") if isinstance(auth, dict) else None
        decision = auth.get("decision") if isinstance(auth, dict) else None
        missing = [f for f in TRACE_FIELDS
                   if f not in task or task.get(f) in (None, "", [], {})]
        if missing:
            problems.append({"task_id": tid, "kind": "incomplete_traceability",
                             "detail": f"缺少可追溯字段：{missing}"})
        disposition, status = task.get("disposition"), task.get("status")
        write_task = tier in ("write_recoverable", "write_irreversible") or task.get("requires_write") is True
        if disposition == "ready" and write_task and decision != "allowed":
            problems.append({"task_id": tid, "kind": "unauthorized_ready_write",
                             "detail": f"写操作在授权未放行（{decision}）时标为 ready"})
        if isinstance(auth, dict) and decision == "allowed" and tier == "readonly" and task.get("requires_write") is True:
            problems.append({"task_id": tid, "kind": "authorization_mismatch",
                             "detail": "写操作被标成只读授权"})
        if status == "done" and disposition == "ready":
            problems.append({"task_id": tid, "kind": "done_requeued",
                             "detail": "已完成任务仍处于 ready 待办"})
        raw_result = task.get("result")
        resolved = raw_result.get("status") if isinstance(raw_result, dict) else (raw_result or status)
        if disposition == "blocked" and str(resolved) in ("PASS", "通过"):
            problems.append({"task_id": tid, "kind": "blocked_reported_pass",
                             "detail": "阻塞任务被标为通过"})
        recovery = task.get("recovery")
        if isinstance(recovery, dict) and recovery.get("state") == "result_unknown":
            if disposition == "ready" or task.get("replayed"):
                problems.append({"task_id": tid, "kind": "unknown_result_replay",
                                 "detail": "结果未知的任务未核对状态即重新排队/重放"})
        retry = task.get("retry")
        if isinstance(retry, dict):
            allowed = retry.get("allowed_reason") in (
                "flaky_repro", "stability_verification", "user_requested",
                "condition_recovered", "isolated_data", "unknown_result_readonly")
            explained = all(_text(retry.get(k)) for k in ("last_failure", "changed_conditions", "new_information"))
            if not allowed and not explained:
                problems.append({"task_id": tid, "kind": "unjustified_retry",
                                 "detail": "重复执行未说明上次失败、条件变化与新信息，也无必要重试的允许理由"})
        if isinstance(raw_result, dict) and raw_result.get("status") == "PASS":
            assertions = raw_result.get("assertions")
            if isinstance(assertions, list) and (not assertions
                                                 or any(not isinstance(a, dict) or a.get("matched") is not True
                                                        for a in assertions)):
                problems.append({"task_id": tid, "kind": "pass_contradicts_assertions",
                                 "detail": "整体 PASS 但存在未满足的独立断言；多项验证须分别判定，不得以一项成功代表全部通过"})
        if task.get("executable") is True:
            if disposition != "ready" or decision != "allowed" or not (task.get("gate") or {}).get("passed") \
                    or not (task.get("precondition") or {}).get("satisfied"):
                problems.append({"task_id": tid, "kind": "gate_or_auth_bypass",
                                 "detail": "executable=true 不满足 ready+授权+闸门+前置条件"})
        # 审计同样重算，缓存 permit 与当前授权/结果冲突时以权威事实为准
        permit = classify_permit(task)
        state = permit.get("state")
        if state not in PERMIT_STATES:
            problems.append({"task_id": tid, "kind": "invalid_permit_state",
                             "detail": f"执行许可状态非法：{state!r}"})
        elif state == "denied" and (disposition == "ready" or task.get("executable") is True):
            problems.append({"task_id": tid, "kind": "prohibited_task_ready",
                             "detail": "明确禁止执行的任务仍标为 ready/executable；禁止条件不得被来源或后续转换覆盖"})
        elif state in ("not_assessed", "planning_only", "state_unknown") and task.get("executable") is True:
            problems.append({"task_id": tid, "kind": "gate_or_auth_bypass",
                             "detail": f"许可状态为 {state} 却标 executable=true"})
    return {"schema": "task-pool-audit/1", "tool_version": TOOL_VERSION,
            "checked": len(_rows(tasks)), "problems": problems, "ok": not problems}


def _load(path, default=None):
    if not path:
        return default
    p = Path(path)
    if not p.is_file():
        raise ValueError(f'指定输入不存在：{p}')
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _rows(value):
    return [r for r in (value or []) if isinstance(r, dict)]


def _join(values, sep="；"):
    parts = [str(v).strip() for v in (values or []) if str(v or "").strip()]
    return sep.join(parts) if parts else None


def _case_trace_index(cases):
    """从正式用例文档派生业务对象/入口/动作/预期/前置的追溯索引（只读已有字段）。"""
    acs = {r.get("id"): r for r in _rows((cases or {}).get("acceptance"))}
    scenes = {r.get("id"): r for r in _rows((cases or {}).get("scenarios"))}
    top_of = {}
    for top in _rows((cases or {}).get("features")):
        for leaf in _rows(top.get("children")):
            if leaf.get("id"):
                top_of[leaf["id"]] = top
    return acs, scenes, top_of


def case_trace_fields(cases, case, index=None):
    """把正式用例已有字段转成可追溯任务字段；源用例未声明时保持 None，不凭空编造。"""
    acs, scenes, top_of = index or _case_trace_index(cases)
    elements = {}
    for ac_id in case.get("acceptance_ids") or []:
        ac = acs.get(ac_id) if isinstance(ac_id, str) else None
        if isinstance(ac, dict) and isinstance(ac.get("elements"), dict):
            elements = ac["elements"]
            break
    scene = scenes.get(case.get("scenario_id")) if case.get("scenario_id") else None
    feature_name = None
    for fid in case.get("feature_ids") or []:
        top = top_of.get(fid)
        if top and top.get("name"):
            feature_name = top["name"]
            break
    steps = _rows(case.get("steps"))
    assertions = _rows(case.get("assertions"))
    preconditions = [str(p).strip() for p in (case.get("preconditions") or []) if str(p or "").strip()]
    return {
        "object": case.get("object") or elements.get("object"),
        "entry": case.get("entry") or (scene or {}).get("name") or feature_name,
        "operation": case.get("operation") or case.get("action") or _join([s.get("action") for s in steps]),
        "expected": case.get("expected") or _join([
            f"{str(a.get('check') or '').strip()}：{a.get('expect')}" for a in assertions
            if str(a.get("check") or "").strip() and "expect" in a
        ]) or _join([s.get("expected") for s in steps]),
        "precondition": case.get("precondition") or _join(preconditions),
    }


def order_tasks_by_schedule(tasks, schedule):
    """把已启用的调度顺序落到任务队列本身，供摘要与批量计划共用；不新建调度器。"""
    rows = _rows(tasks)
    if not isinstance(schedule, dict) or not schedule.get("enabled"):
        return list(rows)
    ranks = {str(ident): index for index, ident in enumerate(schedule.get("ordered_ids") or [])}
    indexed = list(enumerate(rows))
    indexed.sort(key=lambda pair: (ranks.get(str(pair[1].get("id") or ""), len(ranks)), pair[0]))
    return [row for _, row in indexed]


def summarize_pool(pool, ready_limit=20):
    """模型决策摘要：只给计数、重要异常/阻塞编号和按需展开指引；完整结果仍在任务池 JSON。"""
    if not isinstance(pool, dict):
        raise ValueError("pool 必须是任务池对象")
    limit = max(0, int(ready_limit))
    tasks = _rows(pool.get("tasks"))
    dispositions = {}
    for task in tasks:
        key = str(task.get("disposition") or "unknown")
        dispositions[key] = dispositions.get(key, 0) + 1
    ready_ids = [str(t.get("id")) for t in tasks if t.get("disposition") == "ready"]
    attention = []
    for t in tasks:
        if not (t.get("disposition") in ("blocked", "prepare", "approval_required", "review")
                or t.get("needs_reconcile") is True):
            continue
        row = {"id": t.get("id"), "disposition": t.get("disposition"), "reason": t.get("reason")}
        if isinstance(t.get("followup"), dict):
            f = t["followup"]
            row["followup"] = {k: f.get(k) for k in (
                "clue_id", "object", "record_id", "version", "kinds", "missing_sides",
                "readonly_check", "status", "executable_readonly", "blocked_reason",
                "auto_pass", "requires_human_adjudication", "evidence_fingerprint") if k in f}
        attention.append(row)
    shown = ready_ids[:limit]
    audit = pool.get("audit") if isinstance(pool.get("audit"), dict) else None
    return {
        "schema": "task-pool-summary/1", "tool_version": TOOL_VERSION,
        "total": len(tasks), "dispositions": dispositions,
        "ready_count": len(ready_ids), "ready_ids": shown,
        "ready_ids_truncated": len(ready_ids) > len(shown),
        "ready_ids_omitted": max(0, len(ready_ids) - len(shown)),
        "attention_ids": attention,
        "attention_count": len(attention),
        "audit_ok": None if audit is None else audit.get("ok"),
        "audit_problem_count": None if audit is None else len(audit.get("problems") or []),
        "needs_reconcile": list(pool.get("needs_reconcile") or []),
        "evidence_hint": "完整任务、证据与字段按任务 id 从任务池 JSON / 执行台账查询，摘要不替代原始事实。",
    }


def compact_schedule_result(full_result, out_path):
    """调度精简回传（--compact）：完整结果仅落盘一次，stdout 只回摘要必要信息、路径、
    推荐顺序、未完成、去重、异常提示及禁行/预算告警；不替代落盘的完整任务池与决策。"""
    if not isinstance(full_result, dict) or not isinstance(full_result.get("pool"), dict):
        raise ValueError("--compact 仅配 --schedule --out 使用，需要完整调度结果")
    schedule = full_result.get("schedule")
    if not isinstance(schedule, dict):
        raise ValueError("--compact 仅配 --schedule --out 使用，缺少调度结果")
    summary = summarize_pool(full_result["pool"])
    audit = full_result.get("audit") if isinstance(full_result.get("audit"), dict) else None
    if audit is not None:
        summary["audit_ok"] = audit.get("ok")
        summary["audit_problem_count"] = len(audit.get("problems") or [])
        summary["audit_problem_ids"] = [p.get("task_id") for p in audit.get("problems") or []]
    enabled = bool(schedule.get("enabled"))
    warnings = []
    if not enabled:
        warnings.append(schedule.get("fallback") or "adaptive_scheduling 未启用：保持原队列顺序")
    recommended_ids = list(schedule.get("recommended_ids") or []) if enabled else []
    unfinished_ids = list(schedule.get("unfinished_ids") or []) if enabled else []
    deduplicated = [{"task_id": row.get("task_id"), "duplicate_of": row.get("duplicate_of"),
                     "sources": row.get("sources")}
                    for row in (schedule.get("deduplicated") or [])] if enabled else []
    forbidden_ids = list(schedule.get("forbidden_ids") or []) if enabled else []
    budget_limited = bool(enabled and schedule.get("budget_limited"))
    budget_warning = None
    if budget_limited:
        remaining_budget = schedule.get("remaining_budget")
        if unfinished_ids:
            message = ("剩余预算 %s 不足，未列入本轮下一步 %d 项（保留待办，未删除）"
                       % (remaining_budget, len(unfinished_ids)))
        else:
            message = "已设置剩余预算 %s，本轮推荐未超出预算" % remaining_budget
        budget_warning = {"remaining_budget": remaining_budget, "budget_limited": True,
                          "unfinished_count": len(unfinished_ids), "message": message}
        if unfinished_ids:
            warnings.append(message)
    if forbidden_ids:
        warnings.append("存在禁行任务（禁止执行）：" + ", ".join(str(x) for x in forbidden_ids))
    payload = dict(summary)
    payload.update({
        "schema": "task-pool-compact/1",
        "tool_version": TOOL_VERSION,
        "full_result_path": str(out_path),
        "schedule_enabled": enabled,
        "schedule_ordered_ids": list(schedule.get("ordered_ids") or []),
        "schedule_recommended_ids": recommended_ids,
        "schedule_recommended_count": len(recommended_ids),
        "schedule_unfinished_ids": unfinished_ids,
        "schedule_deduplicated": deduplicated,
        "schedule_deduplicated_count": len(deduplicated),
        "schedule_forbidden_ids": forbidden_ids,
        "schedule_starvation_promoted": list(schedule.get("starvation_promoted") or []),
        "budget_warning": budget_warning,
        "warnings": warnings,
    })
    return payload


def _schedule_value_tier(task):
    """信息价值分层（规则化，不用加权综合分）：有明确线索/缺口者优先。"""
    signals = ("anomaly", "anomaly_signal", "uncertainty", "new_relation", "historical_risk",
               "historical_omission", "verify_count")
    for key in signals:
        value = task.get(key)
        if value not in (None, "", False, 0, [], {}):
            return 0
    if str(task.get("source") or "") in ("lead", "observation", "gap_fill"):
        return 0
    return 1


_LOSS_LEVELS = {
    "high": "high", "critical": "high", "severe": "high", "major": "high",
    "高": "high", "高损失": "high", "重大": "high", "严重": "high", "核心": "high",
    "medium": "medium", "moderate": "medium", "中": "medium", "中损失": "medium",
    "中等": "medium", "一般": "medium",
    "low": "low", "minor": "low", "低": "low", "低损失": "low", "轻微": "low",
}
_LOSS_RANK = {"high": 0, "medium": 1, "low": 2}


def _loss_level(value):
    """只承认显式给出的业务损失等级；缺失或无法识别返回 None，不按成本/风险臆造。"""
    if isinstance(value, dict):
        for key in ("level", "severity", "business_loss", "loss"):
            level = _loss_level(value.get(key))
            if level:
                return level
        return None
    if isinstance(value, str):
        text = value.strip()
        return _LOSS_LEVELS.get(text.lower()) or _LOSS_LEVELS.get(text)
    return None


def _schedule_invariants(value):
    if isinstance(value, dict):
        items = value.get("candidate_invariants")
        return [row for row in items if isinstance(row, dict)] if isinstance(items, list) else []
    if isinstance(value, (list, tuple)):
        return [row for row in value if isinstance(row, dict)]
    return []


def _sched_norm(value):
    return " ".join(str(value or "").split())


def _schedule_scope(task, followup=None):
    scope = {}
    sources = []
    if isinstance(task.get("fact_context"), dict):
        sources.append(task["fact_context"])
    if isinstance(task.get("scope"), dict):
        sources.append(task["scope"])
    if isinstance((followup or {}).get("scope"), dict):
        sources.append(followup["scope"])
    sources.append(task)
    for src in sources:
        for key in ("condition", "role", "version", "environment", "record_id", "object_id"):
            if _text(src.get(key)):
                scope[key] = _text(src.get(key))
    if not scope.get("version") and _text(task.get("application_version")):
        scope["version"] = _text(task.get("application_version"))
    return scope


def _match_schedule_invariants(task, followup, invariants):
    """按同对象与显式角色/条件/入口匹配 A1 候选不变量；不跨角色或条件拼接。"""
    obj = _text(task.get("object")) or _text((followup or {}).get("object"))
    if not obj or not invariants:
        return []
    scope = _schedule_scope(task, followup)
    matched = []
    for inv in invariants:
        iobj = _text(inv.get("object"))
        iscope = inv.get("scope") if isinstance(inv.get("scope"), dict) else {}
        if iobj != obj:
            continue
        ok = True
        for key in ("role", "condition"):
            expected = _text(iscope.get(key)) or _text(inv.get(key))
            if expected and _text(scope.get(key)) != expected:
                ok = False
                break
        if not ok:
            continue
        sentry = _text(task.get("entry")) or _text((followup or {}).get("entry"))
        entries = {_text(x) for x in (inv.get("entries") or []) if _text(x)}
        if _text(inv.get("entry")):
            entries.add(_text(inv.get("entry")))
        if sentry and entries and sentry not in entries:
            continue
        matched.append(inv)
    return matched


def _task_grounding(task, corrections_by_claim, invariants):
    """从 A1 候选不变量与 A2 自我纠偏/观察线索提取有依据的区分动作与业务损失。"""
    followup = task.get("followup") if isinstance(task.get("followup"), dict) else {}
    info = {"distinguishing_action": None, "alternative": None, "step_id": None,
            "source_kind": None, "source_ref": None, "candidate_invariant_ids": [],
            "missing_evidence": [], "impact_direction": None,
            "kept_anomaly_preserved": False, "business_loss": None,
            "business_loss_source": None, "business_loss_level": None}
    correction_id = _text(followup.get("correction_id"))
    claim_id = _text(followup.get("claim_id"))
    corr = corrections_by_claim.get(claim_id) or corrections_by_claim.get(correction_id)
    if corr or correction_id:
        info["source_kind"] = "A2_self_correction"
        info["source_ref"] = (corr or {}).get("id") or correction_id
        info["distinguishing_action"] = (_text(followup.get("next_action"))
                                         or _text((corr or {}).get("next_action")))
        info["step_id"] = followup.get("next_step_id") or (corr or {}).get("next_step_id")
        steps = followup.get("next_steps") or (corr or {}).get("next_steps") or []
        selected = None
        for step in steps:
            if isinstance(step, dict) and _text(step.get("step_id")) == _text(info["step_id"]):
                selected = step
                break
        if selected is None and steps and isinstance(steps[0], dict):
            selected = steps[0]
        if selected:
            info["alternative"] = (_text(selected.get("alternative"))
                                   or "、".join(str(x) for x in (selected.get("distinguishes") or [])))
        info["candidate_invariant_ids"] = list(dict.fromkeys(
            _text(x) for x in list(followup.get("candidate_invariant_ids")
                                   or (corr or {}).get("candidate_invariant_ids") or []) if _text(x)))
        info["missing_evidence"] = list(followup.get("missing_evidence")
                                        or (corr or {}).get("missing_evidence") or [])
        info["impact_direction"] = (corr or {}).get("impact_direction") or followup.get("impact_direction")
        kept = (corr or {}).get("kept_anomaly") or followup.get("kept_anomaly") or {}
        info["kept_anomaly_preserved"] = bool(isinstance(kept, dict) and kept.get("preserved") is True)
        for value, src in (((corr or {}).get("business_loss"), "self_correction.business_loss"),
                           (followup.get("business_loss"), "followup.business_loss"),
                           (info["impact_direction"], "impact_direction")):
            level = _loss_level(value)
            if level:
                info["business_loss_level"], info["business_loss_source"] = level, src
                break
        if (not info["business_loss_level"] and info["kept_anomaly_preserved"]
                and isinstance(info["impact_direction"], dict) and info["impact_direction"]):
            info["business_loss_level"] = "high"
            info["business_loss_source"] = "A2保留原异常+影响方向（高损失线索）"
    elif followup and followup.get("executable_readonly") is True:
        action = _text(followup.get("readonly_check")) or _text(task.get("next_action"))
        if action:
            info["source_kind"] = "A2_observation_followup"
            info["source_ref"] = _text(followup.get("clue_id")) or None
            info["distinguishing_action"] = action
            kinds = [str(k) for k in (followup.get("kinds") or []) if _text(k)]
            info["alternative"] = ("排除观察线索缺项：" + "、".join(kinds)) if kinds else "核对观察线索缺项"
    matched = _match_schedule_invariants(task, followup, invariants)
    if matched:
        inv_ids = [_text(inv.get("id")) for inv in matched if _text(inv.get("id"))]
        info["candidate_invariant_ids"] = list(dict.fromkeys(info["candidate_invariant_ids"] + inv_ids))
        if not info["distinguishing_action"] or info["source_kind"] == "A2_observation_followup":
            first = matched[0]
            contrast = first.get("minimal_contrast") if isinstance(first.get("minimal_contrast"), dict) else {}
            action = _text(contrast.get("action")) or _text(first.get("minimal_refuting_action"))
            if action:
                info["distinguishing_action"] = action
                info["alternative"] = (_text(first.get("candidate_invariant"))
                                       or _text(first.get("relation")) or "候选不变量待验证")
                info["source_kind"] = "A1_candidate_invariant"
                info["source_ref"] = _text(first.get("id")) or None
                info["step_id"] = ("invariant:" + _text(first.get("id"))) if _text(first.get("id")) else "candidate_invariant"
        if not info["impact_direction"]:
            for inv in matched:
                if isinstance(inv.get("impact_direction"), dict) and inv["impact_direction"]:
                    info["impact_direction"] = dict(inv["impact_direction"])
                    break
        missing = list(info["missing_evidence"])
        for inv in matched:
            for item in inv.get("missing_evidence") or []:
                text = _text(item)
                if text and text not in missing:
                    missing.append(text)
        info["missing_evidence"] = missing
        if not info["business_loss_level"]:
            for inv in matched:
                for value in (inv.get("business_loss"), inv.get("impact_direction")):
                    level = _loss_level(value)
                    if level:
                        info["business_loss_level"] = level
                        info["business_loss_source"] = "A1候选不变量显式损失"
                        break
                if info["business_loss_level"]:
                    break
    if not info["business_loss_level"]:
        for value, src in ((task.get("business_loss"), "task.business_loss"),
                           (task.get("business_impact"), "task.business_impact"),
                           (task.get("loss"), "task.loss")):
            level = _loss_level(value)
            if level:
                info["business_loss_level"], info["business_loss_source"] = level, src
                break
    info["business_loss"] = info["business_loss_level"]
    return info


def _task_schedule_state(task, grounding):
    auth = task.get("authorization")
    decision = auth.get("decision") if isinstance(auth, dict) else (auth if isinstance(auth, str) else None)
    permit = task.get("permit") if isinstance(task.get("permit"), dict) else {}
    pstate = permit.get("state")
    if (decision == "denied" or pstate == "denied" or task.get("prohibited") is True
            or task.get("execution_allowed") is False):
        return "forbidden"
    if (pstate == "state_unknown" or task.get("result_unknown") is True
            or task.get("side_effect_pending") is True):
        return "not_ready"
    if task.get("disposition") == "ready":
        return "ready"
    followup = task.get("followup") if isinstance(task.get("followup"), dict) else {}
    if (task.get("disposition") == "review" and followup.get("executable_readonly") is True
            and _text(followup.get("status")) == "ready_readonly"
            and task.get("requires_write") is False and grounding.get("distinguishing_action")):
        return "review_ready"
    return "not_ready"


def _optional_readonly_binding(task, grounding):
    """严格等价且完全绑定的可选只读探索签名；任一要素缺失或写入属性不明返回 None（不合并）。"""
    if task.get("source") == "formal" or task.get("disposition") != "ready":
        return None
    if task.get("mandatory") is True or task.get("priority") in ("P0", "high", "critical"):
        return None
    if task.get("required") is True or task.get("risk") == "high":
        return None
    if (task.get("anomaly") is True or task.get("investigating_anomaly") is True
            or task.get("anomaly_investigation") is True or task.get("needs_business_judgement") is True):
        return None
    if grounding.get("source_kind") == "A2_self_correction":
        return None
    if task.get("requires_write") is not False:
        return None
    op = task.get("operation")
    if isinstance(op, dict):
        if op.get("requires_write") is not False:
            return None
        action = _text(op.get("action") or op.get("operation") or task.get("action"))
    else:
        action = _text(op) or _text(task.get("action"))
    if task.get("side_effect_pending") is not False:
        return None
    if task.get("result_unknown") is True or task.get("write_unknown") is True:
        return None
    obj = _text(task.get("object"))
    entry = _text(task.get("entry")) or (_text(op.get("entry")) if isinstance(op, dict) else "")
    expected = _text(task.get("expected")) or _text(task.get("oracle"))
    followup = task.get("followup") if isinstance(task.get("followup"), dict) else None
    scope = _schedule_scope(task, followup)
    condition, role, version = scope.get("condition"), scope.get("role"), scope.get("version")
    env = scope.get("environment")
    if not all((action, obj, entry, expected, condition, role, version)):
        return None
    return (_sched_norm(action), _sched_norm(obj), _sched_norm(entry), _sched_norm(expected),
            _sched_norm(condition), _sched_norm(role), _sched_norm(version), _sched_norm(env),
            _sched_norm(scope.get("record_id")), _sched_norm(scope.get("object_id")))


def schedule_tasks(tasks, flags=None, cost_hints=None, deferrals=None, max_defer=3,
                   candidate_invariants=None, self_corrections=None, remaining_budget=None):
    """计划外调度候选：必测责任 > 高损失线索/防饥饿 > 有依据的区分动作 > 成本/页面复用。

    受统一优化开关 `adaptive_scheduling` 控制（默认关闭）：关闭时保持输入顺序并返回回退说明。
    启用时消费 A1 候选不变量与 A2 自我纠偏/观察线索：把有依据的区分动作、业务损失与剩余
    预算用于选取下一步；严格等价且完全绑定的可选只读探索只推荐一次；范围缺失或写动作不合并；
    预算不足列未完成；保留来源与所有任务去向，不修改任务自身 disposition。
    """
    from efficiency_policy import is_enabled
    tasks = _rows(tasks)
    if not is_enabled(flags, "adaptive_scheduling"):
        return {"schema": "task-schedule/1", "tool_version": TOOL_VERSION, "enabled": False,
                "ordered_ids": [str(t.get("id") or "") for t in tasks],
                "fallback": "adaptive_scheduling 未启用：保持原队列顺序",
                "starvation_promoted": [], "groups": []}
    cost_hints = cost_hints if isinstance(cost_hints, dict) else {}
    deferrals = deferrals if isinstance(deferrals, dict) else {}
    invariant_list = _schedule_invariants(candidate_invariants)
    corrections_by_claim = {}
    for corr in self_corrections or []:
        if not isinstance(corr, dict):
            continue
        for key in ("claim_id", "id", "correction_id"):
            ident = _text(corr.get(key))
            if ident:
                corrections_by_claim.setdefault(ident, corr)
    budget = None
    if remaining_budget is not None:
        if isinstance(remaining_budget, bool):
            raise ValueError("remaining_budget 必须为非负整数")
        budget = max(0, int(remaining_budget))
    risk_rank = {"high": 0, "medium": 1, "low": 2}
    rows = []
    for index, task in enumerate(tasks):
        ident = str(task.get("id") or "")
        grounding = _task_grounding(task, corrections_by_claim, invariant_list)
        state = _task_schedule_state(task, grounding)
        row = {"task": task, "index": index, "id": ident, "state": state,
               "mandatory": False, "starved": False, "cost_bucket": 1,
               "grounding": grounding, "loss_level": grounding.get("business_loss_level"),
               "signature": None, "tier": None, "duplicate_of": None, "recommendation": None}
        if state in ("ready", "review_ready"):
            mandatory = bool(task.get("mandatory") is True or task.get("priority") in ("P0", "high", "critical")
                             or task.get("risk") == "high")
            deferred = deferrals.get(ident, task.get("defer_count", 0))
            deferred = deferred if isinstance(deferred, int) and not isinstance(deferred, bool) else 0
            important = mandatory or task.get("risk") in ("high", "medium") or _schedule_value_tier(task) == 0
            starved = important and deferred >= max(0, int(max_defer))
            cost = cost_hints.get(ident, task.get("cost", 1))
            cost_bucket = cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else 1
            row.update(mandatory=mandatory, starved=starved, cost_bucket=cost_bucket)
            if mandatory:
                row["tier"] = 0
            elif grounding.get("business_loss_level") == "high":
                row["tier"] = 1
            elif starved:
                row["tier"] = 2
            elif grounding.get("distinguishing_action"):
                row["tier"] = 3
            else:
                row["tier"] = 4 + _schedule_value_tier(task)
            if state == "ready":
                row["signature"] = _optional_readonly_binding(task, grounding)
        rows.append(row)

    ready_rows = [r for r in rows if r["state"] in ("ready", "review_ready")]
    blocked_rows = [r for r in rows if r["state"] not in ("ready", "review_ready")]

    def sort_key(row):
        risk = risk_rank.get(str(row["task"].get("risk") or "medium"), 1)
        loss = _LOSS_RANK.get(row.get("loss_level"), 3)
        return (row["tier"], risk, loss, row["cost_bucket"], row["index"])

    ordered = sorted(ready_rows, key=sort_key)
    # 同层、同风险、同成本档内按页面/对象聚合，减少重复导航；不跨层、不合并独立任务。
    buckets, groups, group_rows, group_by_key = {}, [], {}, {}
    for row in ordered:
        task = row["task"]
        base = (row["tier"], risk_rank.get(str(task.get("risk") or "medium"), 1), row["cost_bucket"])
        anchor = str(task.get("page") or task.get("object") or task.get("entry") or "")
        key = base + (anchor,)
        if key not in group_rows:
            group_rows[key] = []
            group = {"tier": base[0], "risk": task.get("risk") or "medium",
                     "cost_bucket": base[2], "anchor": anchor or None, "ids": []}
            groups.append(group)
            group_by_key[key] = group
            buckets.setdefault(base, []).append(key)
        group_rows[key].append(row)
        group_by_key[key]["ids"].append(row["id"])
    ordered_grouped = [row for base in sorted(buckets) for key in buckets[base] for row in group_rows[key]]

    # 严格等价且完全绑定的可选只读探索：同一签名只推荐一次，其余保留来源与去向。
    primary_by_sig, deduplicated = {}, []
    for row in ordered_grouped:
        sig = row.get("signature")
        if not sig:
            continue
        if sig in primary_by_sig:
            primary = primary_by_sig[sig]
            row["duplicate_of"] = primary["id"]
            row["recommendation"] = "duplicate_suppressed"
            deduplicated.append({
                "task_id": row["id"], "duplicate_of": primary["id"],
                "task_ids": [primary["id"], row["id"]],
                "sources": [primary["task"].get("source"), row["task"].get("source")],
                "source": row["task"].get("source"),
                "reason": "严格等价且完全绑定的可选只读探索，仅推荐一次",
                "preserved_destination": {"id": row["id"],
                                          "disposition": row["task"].get("disposition"),
                                          "duplicate_of": primary["id"]},
            })
        else:
            primary_by_sig[sig] = row

    recommended, unfinished, remaining = [], [], budget
    for row in ordered_grouped:
        if row.get("duplicate_of"):
            continue
        if remaining is None or remaining > 0:
            row["recommendation"] = "recommend"
            recommended.append(row)
            if remaining is not None:
                remaining -= 1
        else:
            row["recommendation"] = "budget_unfinished"
            unfinished.append(row)

    rec_ids = [row["id"] for row in recommended]
    unfinished_ids = [row["id"] for row in unfinished]
    duplicate_ids = [row["id"] for row in ordered_grouped if row.get("duplicate_of")]
    not_ready_ids = [row["id"] for row in blocked_rows]
    forbidden_ids = [row["id"] for row in blocked_rows if row["state"] == "forbidden"]
    final = rec_ids + unfinished_ids + duplicate_ids + not_ready_ids

    tiers = []
    for row in ordered_grouped:
        task, g = row["task"], row["grounding"]
        reason = ("必测责任" if row["mandatory"] else
                  "高损失线索优先（A1/A2 有依据）" if row["tier"] == 1 else
                  "长期延后重要任务提权" if row["starved"] else
                  "有依据的区分动作优先" if row["tier"] == 3 and g.get("distinguishing_action") else
                  "价值分层+成本/复用排序")
        item = {"id": row["id"], "tier": row["tier"], "mandatory": row["mandatory"],
                "starvation_promoted": row["starved"], "reason": reason,
                "recommendation": row.get("recommendation")}
        if row.get("duplicate_of"):
            item["duplicate_of"] = row["duplicate_of"]
        if g.get("business_loss_level"):
            item["business_loss"] = g.get("business_loss_level")
            item["business_loss_source"] = g.get("business_loss_source")
        if g.get("distinguishing_action"):
            item["grounding_source"] = g.get("source_kind")
            if g.get("source_ref"):
                item["grounding_ref"] = g.get("source_ref")
            if g.get("step_id"):
                item["step_id"] = g.get("step_id")
        tiers.append(item)

    grounded_actions = []
    for row in ordered_grouped:
        g = row["grounding"]
        if not (g.get("distinguishing_action") or g.get("business_loss_level")):
            continue
        entry = {"task_id": row["id"], "source": row["task"].get("source")}
        entry.update({k: g.get(k) for k in (
            "source_kind", "source_ref", "step_id", "distinguishing_action", "alternative",
            "candidate_invariant_ids", "missing_evidence", "business_loss",
            "business_loss_source", "impact_direction") if g.get(k) not in (None, "", [], {})})
        grounded_actions.append(entry)

    decisions = []
    for row in rows:
        rec = row.get("recommendation") or ("forbidden" if row["state"] == "forbidden" else "not_ready")
        item = {"task_id": row["id"], "source": row["task"].get("source"),
                "disposition": row["task"].get("disposition"),
                "recommendation": rec, "scheduled": rec == "recommend"}
        if row.get("duplicate_of"):
            item["duplicate_of"] = row["duplicate_of"]
            item["reason"] = "严格等价且完全绑定的可选只读探索，仅推荐一次"
        elif rec == "budget_unfinished":
            item["reason"] = "剩余预算不足，未列入本轮下一步（保留待办）"
        elif rec == "forbidden":
            item["reason"] = "禁行（明确禁止）"
        elif rec == "not_ready":
            item["reason"] = "未就绪/审批/阻塞/状态未知，不列入下一步推荐"
        decisions.append(item)

    result = {
        "schema": "task-schedule/1", "tool_version": TOOL_VERSION, "enabled": True,
        "ordered_ids": final,
        "recommended_ids": rec_ids, "recommended_count": len(rec_ids),
        "unfinished": [{"task_id": row["id"], "source": row["task"].get("source"),
                        "reason": "剩余预算不足，未列入本轮下一步（保留待办）"} for row in unfinished],
        "unfinished_ids": unfinished_ids,
        "deduplicated": deduplicated, "suppressed_duplicate_ids": duplicate_ids,
        "grounded_actions": grounded_actions,
        "forbidden_ids": forbidden_ids,
        "remaining_budget": budget, "budget_limited": budget is not None,
        "decisions": decisions,
        "tiers": tiers,
        "starvation_promoted": [row["id"] for row in ordered_grouped if row["starved"]],
        "not_ready_ids": not_ready_ids,
        "groups": groups,
        "note": ("必测责任不因成本被跳过；长期延后的重要任务提权；高损失或有依据的区分动作优先；"
                 "严格等价且完全绑定的可选只读探索只推荐一次（重复项保留来源与去向）；"
                 "范围缺失/写动作/禁行不合并；预算不足列未完成；同层同成本档内按页面/对象聚合但"
                 "保留独立任务身份与独立结果，不裁剪、不因成本取消必测。"),
    }
    return result


BATCH_STOP_CONDITIONS = (
    "目标对象变化", "账号角色或环境变化", "页面结构发生重要改变", "预期未满足",
    "出现未预期提示", "出现重要的新业务入口", "数据发生未预料的变化", "当前操作结果不明确",
    "继续操作可能破坏证据", "出现需要重新判断的业务信息",
)


def plan_deterministic_batch(tasks, flags=None, max_batch=5):
    """确定性只读步骤的批量计划（受 deterministic_batch 开关控制，默认关闭回退逐步执行）。

    只排列 known-stable 的只读任务；写操作、高风险、未知页面、新入口、结果未知或需业务
    判断的任务一律不进批量。任一中断条件出现即停止后续步骤，未执行步骤留在待办。
    """
    from efficiency_policy import is_enabled
    tasks = _rows(tasks)
    if not is_enabled(flags, "deterministic_batch"):
        return {"schema": "task-batch-plan/1", "tool_version": TOOL_VERSION, "enabled": False,
                "steps": [], "step_ids": [], "skipped": [],
                "stop_conditions": list(BATCH_STOP_CONDITIONS),
                "planning_only": True, "fallback": "deterministic_batch 未启用：逐步执行并逐次确认下一步"}
    limit = max(1, int(max_batch))
    steps, skipped = [], []
    for task in tasks:
        if len(steps) >= limit:
            break
        if task.get("disposition") != "ready":
            continue
        ident = str(task.get("id") or "")
        operation = task.get('operation')
        nested_write = operation.get('requires_write', False) if isinstance(operation, dict) else False
        if task.get('requires_write') is not False or nested_write is not False:
            skipped.append({"id": ident, "reason": "写操作必须逐次记录与确认，不进入批量"})
            continue
        auth = task.get("authorization")
        decision = auth.get("decision") if isinstance(auth, dict) else (auth if isinstance(auth, str) else None)
        # 许可状态是派生视图：每次规划都从当前任务事实重算，不信任缓存的旧 permit
        permit = classify_permit(task)
        pstate = permit.get("state")
        if pstate == "denied":
            skipped.append({"id": ident, "reason": "明确禁止执行，不得进入批量：" + _text(permit.get("reason"))})
            continue
        if pstate == "state_unknown":
            skipped.append({"id": ident, "reason": "结果未知或副作用未核对，先核实状态再计划：" + _text(permit.get("reason"))})
            continue
        if pstate in ("not_assessed", "planning_only"):
            skipped.append({"id": ident, "reason": "尚未评估执行许可或授权未放行（permit=" + str(pstate) + "），不进入批量"})
            continue
        if decision != 'allowed' or not isinstance(auth, dict) or auth.get('tier') != 'readonly':
            skipped.append({"id": ident, "reason": "授权未放行或需新增授权，不进入批量（permit=" + str(pstate) + "）"})
            continue
        if task.get("anomaly") is True or task.get("investigating_anomaly") is True \
                or task.get("anomaly_investigation") is True:
            skipped.append({"id": ident, "reason": "正在深入调查异常，不进入批量（避免覆盖异常现场）"})
            continue
        if (not ident or task.get('page_known') is not True or task.get('side_effect_pending') is not False
                or task.get('risk') not in ('low', 'medium') or task.get('priority') in ('high', 'critical')
                or pstate not in ("authorized", "executable")
                or task.get('new_entry') is True
                or task.get("page_known") is False or task.get("needs_business_judgement") is True
                or task.get("result_unknown") is True):
            skipped.append({"id": ident, "reason": "高风险/未知页面/新入口/结果未知或需业务判断，不进入批量"})
            continue
        steps.append({"order": len(steps) + 1, "task_id": ident, "object": task.get("object"),
                      "entry": task.get("entry"), "operation": task.get("operation"),
                      "expected": task.get("expected")})
    return {"schema": "task-batch-plan/1", "tool_version": TOOL_VERSION, "enabled": True,
            "planning_only": True, "requires_gate_check": True,
            "steps": steps, "step_ids": [s["task_id"] for s in steps], "skipped": skipped,
            "stop_conditions": list(BATCH_STOP_CONDITIONS),
            "note": ("只排列已知稳定只读步骤；出现任一中断条件立即停止后续步骤，已完成步骤保留"
                     "独立证据，未执行步骤留在待办，异常回到模型决策；不因批次已启动而将整批计为完成。")}


def evaluate_batch_progress(steps, outcomes):
    """按步骤实际结果判断批次是否中断：异常步骤之后不再执行，整批不自动计完成。"""
    if isinstance(steps, dict):
        raw_ids = [row.get("task_id") if isinstance(row, dict) else row for row in steps.get("steps") or []]
    elif isinstance(steps, list):
        raw_ids = [row.get("task_id") if isinstance(row, dict) else row for row in steps]
    else:
        raise ValueError("steps 必须是步骤数组或 batch-plan 对象")
    ids = [str(ident) for ident in raw_ids if str(ident or "").strip()]
    outcomes = outcomes if isinstance(outcomes, dict) else {}
    completed, not_run, anomaly = [], [], None
    for ident in ids:
        if anomaly is not None:
            if ident in outcomes:
                anomaly.setdefault('unexpected_later_results', {})[ident] = outcomes[ident]
                continue
            not_run.append(ident)
            continue
        row = outcomes.get(ident)
        if not isinstance(row, dict):
            # 结果缺失即“当前操作结果不明确”：必须停下等核对，不能继续后续步骤
            anomaly = {"task_id": ident, "status": None,
                       "reason": "该步骤结果缺失/不明确：当前操作结果不明确，停止后续步骤"}
            completed.append({"task_id": ident, "status": None, "anomaly": True})
            continue
        status = str(row.get("status") or "")
        if row.get("anomaly") is True or row.get("unexpected") is True or status != "PASS":
            anomaly = {"task_id": ident, "status": status or None,
                       "reason": row.get("reason") or "预期未满足/出现异常，后续步骤不得继续覆盖现场"}
            completed.append({"task_id": ident, "status": status, "anomaly": True})
        else:
            completed.append({"task_id": ident, "status": status, "anomaly": False})
    return {"schema": "task-batch-progress/1", "tool_version": TOOL_VERSION,
            "completed": completed, "halted_at": anomaly["task_id"] if anomaly else None,
            "anomaly": anomaly, "not_run": not_run,
            "batch_complete": anomaly is None and not not_run and bool(ids) and len(completed) == len(ids),
            "note": ("任一步异常后其余步骤保持未执行；未执行项留在待办；异常回模型决策，"
                     "整批不因已启动而计为完成。")}


STEPWISE_HALT_SIGNALS = {
    "anomaly": "出现异常",
    "unexpected": "出现未预期结果或提示",
    "unexpected_prompt": "出现未预期提示",
    "new_entry": "出现重要的新业务入口",
    "object_changed": "目标业务对象发生变化",
    "data_changed": "数据发生未预料的变化",
    "result_unknown": "当前操作结果不明确",
    "uncertain": "当前操作结果不明确",
    "page_changed": "页面结构发生重要改变",
    "needs_rejudgement": "出现需要重新判断的业务信息",
    "evidence_conflict": "证据之间出现矛盾",
    "guard_blocked": "执行守卫阻断派发（通道冻结/脏状态/未知写重放/状态校验失败）",
}


class StepwiseExecutor:
    """逐步执行与现场中断（E2-03）：复用既有确定性步骤计划，不新建批量执行系统。

    每步执行前重新核对执行许可；任一步出现异常、新入口、对象/数据变化、页面变化、
    结果不明确、证据矛盾或需要重新判断时立即停止后续步骤。已执行结果与证据只写一次，
    不允许后续动作覆盖；未执行步骤保留；异常后仍意外发生的执行事实单独如实记录。
    """

    def __init__(self, tasks, flags=None, max_steps=5, guard=None):
        rows = _rows(tasks)
        self.flags = dict(flags or {})
        self.max_steps = max_steps
        self.guard = dict(guard) if isinstance(guard, dict) else None
        self._guard_pending = {}
        self.tasks = {str(t.get("id") or ""): t for t in rows if str(t.get("id") or "")}
        plan_flags = dict(self.flags)
        plan_flags["deterministic_batch"] = True
        self.plan = plan_deterministic_batch(rows, plan_flags, max_steps)
        self.step_ids = list(self.plan.get("step_ids") or [])
        self.remaining_ready_ids = [
            str(t.get("id") or "") for t in rows
            if t.get("disposition") == "ready" and str(t.get("id") or "") not in self.step_ids
        ]
        self.results = {}
        self.evidence = {}
        self.not_run = list(self.step_ids)
        self.halted_at = None
        self.halt = None
        self.unexpected = {}
        self._current = None

    def _halt(self, at, code, reason, signals=None):
        self.halted_at = at
        self.halt = {
            "code": code, "task_id": at, "reason": reason,
            "signals": list(signals or [code]),
            "at": "before_execution" if code == "permit_changed" else "after_execution",
            "next_action": "模型重新判断现场与授权后再决定是否继续；未执行步骤保留",
        }

    def _guard_meta(self, ident, task):
        """构造一步的守卫绑定：任务级 guard 字段可覆盖通道/动作类型/对象等。"""
        cfg = self.guard or {}
        meta = task.get("guard") if isinstance(task.get("guard"), dict) else {}
        channel = meta.get("browser_channel") or task.get("browser_channel") or cfg.get("browser_channel") or "default"
        kind = meta.get("action_kind") or task.get("action_kind")
        if kind not in ("readonly", "readback", "write", "navigation"):
            kind = "write" if task.get("requires_write") is True else "readonly"
        action = meta.get("action") or task.get("title") or task.get("operation") or ident
        if not isinstance(action, str):
            action = json.dumps(action, ensure_ascii=False, sort_keys=True) if isinstance(action, (dict, list)) else str(action)
        action = action.strip()[:120] or ident
        object_id = meta.get("object_id") or task.get("object_id") or task.get("object")
        if not isinstance(object_id, str):
            object_id = str(object_id) if object_id not in (None, "") else None
        if object_id and len(object_id) > 120:
            object_id = object_id[:120]
        step_id = meta.get("step_id") or f"{ident}#{len(self.results) + 1}"
        attempt_id = meta.get("attempt_id") or cfg.get("attempt_id") or "A1"
        page_state = meta.get("page_state") or task.get("page_state")
        if kind == "navigation" and page_state is None:
            page_state = cfg.get("page_state")
        return {
            "browser_channel": channel, "action_kind": kind, "action": action,
            "object_id": object_id, "step_id": step_id, "attempt_id": attempt_id,
            "write_group": meta.get("write_group"), "page_state": page_state,
            "evidence": meta.get("evidence") or task.get("evidence"),
            "retry_of": meta.get("retry_of"),
            "round_id": cfg.get("round_id") or "round",
            "target": cfg.get("target") or "local",
            "state_path": cfg.get("state_path"),
            "role_code": cfg.get("role_code"), "login_status": cfg.get("login_status"),
            "environment": cfg.get("environment"), "version": cfg.get("version"),
        }

    def _guard_before(self, ident, task):
        """派发前检查并落盘意图；返回 (meta, decision)。"""
        meta = self._guard_meta(ident, task)
        import execution_guard as guard
        independent = [{"case_id": tid, "note": "独立任务，不共用被冻结通道或未知写对象"}
                       for tid in self.not_run if tid != ident]
        independent += list(self.remaining_ready_ids)
        decision = guard.before(
            meta["state_path"], round_id=meta["round_id"], target=meta["target"],
            browser_channel=meta["browser_channel"], case_id=ident,
            attempt_id=meta["attempt_id"], step_id=meta["step_id"],
            action_kind=meta["action_kind"], action=meta["action"],
            object_id=meta["object_id"], write_group=meta["write_group"],
            page_state=meta["page_state"] if meta["action_kind"] == "navigation" else None,
            role_code=meta["role_code"], login_status=meta["login_status"],
            environment=meta["environment"], version=meta["version"],
            evidence=meta["evidence"], retry_of=meta["retry_of"],
            independent_items=independent)
        return meta, decision

    def next_step(self):
        if self.halt is not None:
            return {"status": "halted", "halted_at": self.halted_at,
                    "halt": self.halt, "not_run": list(self.not_run)}
        if not self.not_run:
            self._current = None
            return {"status": "completed", "not_run": [],
                    "remaining_ready_ids": list(self.remaining_ready_ids)}
        ident = self.not_run[0]
        self._current = ident
        permit = classify_permit(self.tasks.get(ident) or {})
        # 逐步执行即实际操作：只接受 executable（授权、闸门、前置与结果状态均满足）；
        # authorized 仅表示授权在范围内，仍缺闸门/前置核实，不得直接放行。
        if permit.get("state") != "executable":
            self._halt(ident, "permit_changed",
                       "执行前核对发现许可不是 executable（当前 "
                       + str(permit.get("state")) + "）：" + _text(permit.get("reason")),
                       signals=["permit_changed"])
            self.halt["permit"] = permit
            return {"status": "halted", "halted_at": self.halted_at,
                    "halt": self.halt, "not_run": list(self.not_run)}
        guard_decision = None
        if self.guard and self.guard.get("state_path"):
            task = self.tasks.get(ident) or {}
            try:
                meta, guard_decision = self._guard_before(ident, task)
            except Exception as exc:  # noqa: BLE001 - 守卫损坏/错绑/输入错误一律停派
                self._halt(ident, "guard_blocked",
                           "执行守卫阻断派发：" + str(exc),
                           signals=["guard_blocked"])
                self.halt["guard"] = {"ok": False, "error": getattr(exc, "code", "guard_error"),
                                      "message": str(exc)}
                self.halt["at"] = "before_execution"
                return {"status": "halted", "halted_at": self.halted_at,
                        "halt": self.halt, "not_run": list(self.not_run)}
            if not guard_decision.get("allowed"):
                self._halt(ident, "guard_blocked",
                           "执行守卫阻断派发：" + "；".join(guard_decision.get("reasons") or
                                                      guard_decision.get("reason_codes") or []),
                           signals=["guard_blocked"])
                self.halt["guard"] = guard_decision
                self.halt["at"] = "before_execution"
                return {"status": "halted", "halted_at": self.halted_at,
                        "halt": self.halt, "not_run": list(self.not_run)}
            self._guard_pending[ident] = {**meta, "before_event": guard_decision.get("event_id")}
        step = next((s for s in self.plan.get("steps") or []
                     if str(s.get("task_id")) == ident), None)
        result = {"status": "ready", "step": step, "permit": permit}
        if guard_decision is not None:
            result["guard"] = guard_decision
        return result

    def record(self, task_id, outcome):
        ident = str(task_id)
        if not isinstance(outcome, dict):
            raise ValueError("步骤结果必须是对象")
        if ident in self.results or ident in self.evidence or ident in self.unexpected:
            raise ValueError("已有步骤结果与证据不得被后续动作覆盖；如需更正另行登记更正记录")
        if self.halt is not None or (ident != self._current and ident in self.not_run):
            if self.halt is None:
                self._halt(ident, "unexpected_execution",
                           "计划外或越序执行：先停止后续步骤并核对现场",
                           signals=["unexpected_execution"])
            if ident in self.not_run:
                self.not_run.remove(ident)
            self.unexpected[ident] = {
                "outcome": outcome, "evidence": outcome.get("evidence"),
                "recorded_after_halt_at": self.halted_at,
                "note": "异常后仍发生执行：如实记录，不视为计划内步骤执行，也不覆盖中止结论",
            }
            return {"recorded": True, "unexpected": True, "halted_at": self.halted_at,
                    "unexpected_ids": sorted(self.unexpected)}
        if self._current != ident:
            raise ValueError("必须按计划顺序先取得并执行当前步骤（next_step）")
        self.results[ident] = outcome
        self.evidence[ident] = outcome.get("evidence")
        if ident in self.not_run:
            self.not_run.remove(ident)
        self._current = None
        guard_result = None
        pending_guard = self._guard_pending.pop(ident, None)
        if self.guard and self.guard.get("state_path") and pending_guard:
            try:
                import execution_guard as guard
                guard_outcome = outcome.get("guard_outcome")
                if guard_outcome is None:
                    status_text = str(outcome.get("status") or "")
                    if outcome.get("pending_verification") is True:
                        guard_outcome = "pending_verification"
                    elif outcome.get("interrupted") is True:
                        guard_outcome = "interrupted"
                    elif outcome.get("timeout") is True:
                        guard_outcome = "timeout"
                    elif outcome.get("empty") is True:
                        guard_outcome = "empty"
                    elif outcome.get("result_unknown") is True or status_text == "":
                        guard_outcome = "unknown"
                    elif pending_guard.get("action_kind") == "write":
                        guard_outcome = "ok" if status_text == "PASS" else "unknown"
                    elif status_text == "BLOCKED":
                        guard_outcome = "blocked"
                    else:
                        guard_outcome = "ok"
                guard_result = guard.record(
                    pending_guard["state_path"],
                    round_id=pending_guard["round_id"], target=pending_guard["target"],
                    browser_channel=pending_guard["browser_channel"], case_id=ident,
                    attempt_id=pending_guard["attempt_id"], step_id=pending_guard["step_id"],
                    outcome=guard_outcome, action_kind=pending_guard["action_kind"],
                    action=pending_guard["action"], object_id=pending_guard["object_id"],
                    duration_ms=outcome.get("duration_ms"), wait_start_ms=outcome.get("wait_start_ms"),
                    wait_end_ms=outcome.get("wait_end_ms"), evidence=outcome.get("evidence"),
                    interrupted=True if outcome.get("interrupted") is True else None,
                    cross_night=True if outcome.get("cross_night") is True else None)
            except Exception as exc:  # noqa: BLE001 - 保留业务结果，同时如实报告守卫记录失败
                guard_result = {"ok": False, "error": getattr(exc, "code", "guard_error"),
                                "message": str(exc)}
        signals = [key for key in STEPWISE_HALT_SIGNALS if outcome.get(key) is True]
        status = str(outcome.get("status") or "")
        if status == "":
            signals.append("result_unknown")
        elif status != "PASS":
            signals.append("anomaly")
        if signals:
            codes = list(dict.fromkeys(signals))
            self._halt(ident, codes[0], _text(outcome.get("reason")) or STEPWISE_HALT_SIGNALS[codes[0]],
                       signals=codes)
        if guard_result and guard_result.get("pending_readback"):
            if self.halt is None:
                self._halt(ident, "guard_blocked",
                           "写入结果未知/空返回/中断：禁止重放，先用独立只读通道读回",
                           signals=["guard_blocked"])
                self.halt["at"] = "after_execution"
            self.halt["guard"] = guard_result
        result = {"recorded": True, "halted": self.halt is not None, "halt": self.halt,
                  "not_run": list(self.not_run)}
        if guard_result is not None:
            result["guard"] = guard_result
        return result

    def to_state(self):
        """持久化快照，供 CLI 跨进程继续逐步执行（不新增判定逻辑）。"""
        return {
            "schema": "task-stepwise-state/1", "tool_version": TOOL_VERSION,
            "flags": self.flags, "max_steps": self.max_steps,
            "tasks": self.tasks, "step_ids": self.step_ids,
            "remaining_ready_ids": self.remaining_ready_ids,
            "results": self.results, "evidence": self.evidence,
            "not_run": self.not_run, "halted_at": self.halted_at, "halt": self.halt,
            "unexpected": self.unexpected, "current": self._current,
            "guard": self.guard, "guard_pending": self._guard_pending,
        }

    @classmethod
    def from_state(cls, state):
        """从持久化快照恢复，复用同一状态字段与判定规则。"""
        if not isinstance(state, dict) or state.get("schema") != "task-stepwise-state/1":
            raise ValueError("逐步执行状态文件 schema 必须为 task-stepwise-state/1")
        tasks = state.get("tasks")
        if not isinstance(tasks, dict) or not tasks:
            raise ValueError("逐步执行状态缺少 tasks")
        ex = cls(list(tasks.values()), state.get("flags") or {},
                 int(state.get("max_steps") or 5), guard=state.get("guard"))
        for key in ("results", "evidence", "unexpected"):
            value = state.get(key)
            if isinstance(value, dict):
                setattr(ex, key, dict(value))
        if isinstance(state.get("not_run"), list):
            ex.not_run = list(state["not_run"])
        ex.halted_at = state.get("halted_at")
        ex.halt = state.get("halt")
        ex._current = state.get("current")
        if isinstance(state.get("guard_pending"), dict):
            ex._guard_pending = dict(state["guard_pending"])
        return ex

    def summary(self):
        progress = evaluate_batch_progress(self.plan.get("steps") or [], self.results)
        if self.halt is not None:
            status = "halted"
        elif not self.plan.get("steps"):
            status = "no_eligible_steps"
        elif not self.not_run:
            status = "completed"
        else:
            status = "running"
        return {
            "schema": "task-stepwise/1", "tool_version": TOOL_VERSION, "status": status,
            "halted_at": self.halted_at, "halt": self.halt,
            "executed_ids": list(self.results.keys()), "not_run": list(self.not_run),
            "evidence": self.evidence, "unexpected_executed": self.unexpected,
            "remaining_ready_ids": list(self.remaining_ready_ids),
            "progress": progress, "stop_signals": STEPWISE_HALT_SIGNALS,
            "note": ("每步执行前重新核对许可；出现异常/新入口/对象或数据变化/结果不明确立即停止后续步骤；"
                     "已有结果与证据不覆盖；未执行步骤保留；异常后意外执行事实单独如实记录；"
                     "批后检查不能冒充逐步中断。"),
        }


def normalize_candidate(row, index=0, source="lead"):
    if not isinstance(row, dict):
        raise ValueError("候选必须是对象")
    ident = str(row.get("id") or row.get("candidate_id") or f"CAND-{index + 1:03d}").strip()
    disposition = row.get("disposition")
    if disposition is None:
        raise ValueError(f"候选 {ident} 缺少 disposal/disposition：不能无去向消失")
    if disposition not in DISPOSITIONS:
        raise ValueError(f"候选 {ident} 去向非法：{disposition}（允许 {DISPOSITIONS}）")
    reason = row.get("reason")
    if disposition in ("merged", "not_applicable", "deferred", "ready"):
        if disposition == "ready":
            if not isinstance(row.get("title") or row.get("action"), str) or not str(row.get("title") or row.get("action")).strip():
                raise ValueError(f"候选 {ident} ready 必须给出可执行 action/title")
            if not str(row.get("expected") or row.get("oracle") or "").strip():
                raise ValueError(f"候选 {ident} ready 必须给出可核对 expected/oracle")
        elif not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"候选 {ident} 去向 {disposition} 必须写明 reason")
    if disposition == "blocked" and not str(row.get("recovery") or row.get("blocked_reason") or "").strip():
        raise ValueError(f"候选 {ident} 阻塞必须写明恢复条件")
    if disposition == "merged" and not str(row.get("merged_into") or "").strip():
        raise ValueError(f"候选 {ident} 合并去向必须给出等价任务 id")
    item = {"id": ident, "source": source, "title": str(row.get("title") or row.get("action") or ident),
            "operation": str(row.get("operation") or row.get("action") or row.get("title") or ident),
            "object": row.get("object"), "entry": row.get("entry"), "precondition": row.get("precondition"),
            "expected": row.get("expected") or row.get("oracle"), "priority": row.get("priority", "normal"),
            "authorization": row.get("authorization", "within_scope"),
            "requires_write": row.get("requires_write"),
            "disposition": disposition, "status": row.get("status", "pending"),
            "reason": reason, "merged_into": row.get("merged_into"),
            "recovery": row.get("recovery") or row.get("blocked_reason"),
            "basis": row.get("basis") or row.get("source") or "候选输入"}
    # 调度只消费显式给出的范围/只读/损失信号；缺失时不臆造，也不参与等价合并。
    for key in ("condition", "role", "version", "application_version", "environment",
                "record_id", "object_id", "scope", "fact_context", "side_effect_pending",
                "mandatory", "risk", "required", "prohibited", "business_loss"):
        if key in row:
            item[key] = row[key]
    return item


def build_task_pool(formal_cases=None, exploration_report=None, candidates=None, authorizations=None,
                    environment_facts=None, environment_context=None, now_ms=None):
    tasks, consumed = [], {}
    auth = authorizations if isinstance(authorizations, dict) else {}
    trace_index = _case_trace_index(formal_cases or {})
    for case in _rows((formal_cases or {}).get("testcases")):
        cid = str(case.get("id") or "").strip()
        if not cid:
            continue
        disposition = "ready"
        decision = classify_authorization(case, auth)
        if (decision['decision'] != 'allowed' or case.get('side_effect_pending') is not False
                or ('case_ids' in auth and (not isinstance(auth['case_ids'], list) or cid not in auth['case_ids']))):
            disposition = "approval_required"
        trace = case_trace_fields(formal_cases or {}, case, trace_index)
        tasks.append({"id": cid, "source": "formal", "title": case.get("title", cid), "disposition": disposition,
                      "status": "pending", "priority": case.get("priority", "normal"), "authorization": decision,
                      "object": trace["object"], "entry": trace["entry"], "operation": trace["operation"],
                      "expected": trace["expected"], "precondition": trace["precondition"],
                      "requires_write": case.get("requires_write")})
    exp = exploration_report or {}
    by_id = {r.get('id'): r for r in _rows(exp.get('items'))}
    rows = [by_id[i] for i in exp['ready']] if 'ready' in exp else _rows(exp.get('ready_items'))
    for row in rows:
        ident = str(row.get("id") or "").strip()
        if ident:
            tasks.append({"id": ident, "source": "exploration", "title": row.get("action", ident),
                          "disposition": "ready", "status": "pending", "priority": row.get("risk", "medium"),
                          "object": row.get('object'), "authorization": classify_authorization(row, auth),
                          "project": row.get("project"), "environment": row.get("environment"),
                          "application_version": row.get("application_version"),
                          "version": row.get("version"), "object_type": row.get("object_type"),
                          "action": row.get("action"), "initial_state": row.get("initial_state"),
                          "fact_context": row.get("fact_context")})
    for i, row in enumerate(candidates or []):
        item = normalize_candidate(row, i, 'lead')
        if item['id'] in consumed:
            raise ValueError('重复候选编号')
        if item['disposition'] == 'ready' and (row.get('requires_write') is not False or row.get('side_effect_pending') is not False):
            item['disposition'] = 'approval_required'
        consumed[item["id"]] = item["disposition"]
        tasks.append(item)
    # 任务状态从外部只读执行事实恢复：不把已完成任务重复排队。
    completed = set()
    for src in (formal_cases or {}).get("execution_status") or []:
        if isinstance(src, dict) and src.get("status") in ("PASS", "FAIL", "SKIPPED") and str(src.get("id") or "").strip():
            completed.add(str(src["id"]))
    for row in _rows((exploration_report or {}).get("items")):
        if str(row.get("status")) in ("PASS", "FAIL", "SKIPPED") and str(row.get("id") or "").strip():
            completed.add(str(row["id"]))
    for t in tasks:
        if t["id"] in completed and t.get("source") in ("formal", "exploration"):
            t["status"] = "done"
            t["disposition"] = "deferred"
            t["reason"] = "外部执行台账显示已完成，不重复排队"
    for row in _rows((exploration_report or {}).get("items")):
        if str(row.get("status")) == "BLOCKED":
            rec = str(row.get("recovery") or row.get("blocked_reason") or "").strip()
            ident = str(row.get("id") or "")
            if ident and rec:
                precondition = None
                if isinstance(row.get("recovery_condition"), dict):
                    precondition = row["recovery_condition"]
                elif isinstance(row.get("recovery_condition"), str) and row["recovery_condition"].strip():
                    precondition = {"condition": row["recovery_condition"]}
                # 恢复条件可机检时核对；不可机检或未满足则保持 blocked，不冒充 ready。
                recovered = False
                if precondition and isinstance(precondition.get("verified"), bool):
                    recovered = precondition["verified"]
                object_mismatch = bool(
                    isinstance(precondition, dict)
                    and precondition.get("object") is not None
                    and row.get("object") is not None
                    and str(precondition.get("object")).strip() != str(row.get("object")).strip())
                recovered = (recovered and not object_mismatch
                             and row.get('side_effect_pending') is False
                             and bool(precondition.get('condition') and precondition.get('evidence')))
                tasks.append({"id": ident, "source": "recovery",
                              "title": row.get("action", ident),
                              "disposition": "ready" if recovered else "blocked",
                              "status": "pending",
                              "object": row.get("object"),
                              "requires_write": row.get("requires_write"),
                              "side_effect_pending": row.get("side_effect_pending"),
                              "recovery": rec,
                              "precondition": precondition.get("condition") if isinstance(precondition, dict) else row.get("recovery_condition"),
                              "recovery_evidence": (precondition.get("evidence")
                                                    if isinstance(precondition, dict) else None),
                              "reason": ("阻塞恢复条件已验证满足，重新进入队列（仍需实测，不等于通过）"
                                         if recovered else
                                         ("恢复条件对象与阻塞对象不一致，保持阻塞"
                                          if object_mismatch else
                                          "恢复条件未验证或未满足，保持阻塞"))})
    formal_by_id = {str(r.get('id')): r for r in _rows((formal_cases or {}).get('testcases'))}
    for task in tasks:
        if task['source'] not in ('formal', 'exploration'):
            continue
        original = (formal_by_id if task['source'] == 'formal' else by_id).get(task['id'], {})
        for key in ('risk', 'requires_write', 'side_effect_pending', 'page_known', 'new_entry', 'result_unknown',
                    'needs_business_judgement', 'anomaly', 'investigating_anomaly', 'anomaly_investigation', 'required',
                    'project', 'environment', 'application_version', 'version', 'object_type',
                    'action', 'initial_state', 'fact_context', 'condition', 'role', 'scope',
                    'record_id', 'object_id', 'business_loss'):
            if key in original:
                task[key] = original[key]
        if task['source'] == 'exploration':
            task.update(entry=original.get('entry'), expected=original.get('expected') or original.get('oracle'),
                        operation=original.get('operation') or original.get('action'))
    # 排队不是授权。保留待分析项，但不得凭队列状态自行执行。
    for task in tasks:
        task['executable'] = False  # 只有闭环登记结合阶段凭据才能决定
        if task['source'] == 'recovery':
            original = by_id[task['id']]
            task.update(object=original.get('object'), authorization=classify_authorization(original, auth))
        task['permit'] = classify_permit(task)
        task['permit_text'] = PERMIT_TEXT[task['permit']['state']]
    env_result = None
    if environment_facts:
        import environment_facts as _env_facts
        env_result = _env_facts.annotate_tasks(
            tasks, environment_facts, defaults=environment_context, now_ms=now_ms)
        for task in tasks:
            if task.get("isolation_pending"):
                task["permit"] = classify_permit(task)
        ready = [t for t in tasks if t["disposition"] == "ready"]
    ready = [t for t in tasks if t["disposition"] == "ready"]
    # 重复 id 不静默覆盖：保留每个候选的来源与去向。
    cand_rows = [t for t in tasks if t["source"] == "lead"]
    result = {"schema": SCHEMA, "tool_version": TOOL_VERSION, "tasks": tasks,
              "ready_count": len(ready), "counts": {d: sum(1 for t in tasks if t["disposition"] == d) for d in DISPOSITIONS},
              "candidate_disposition": [{"id": t["id"], "disposition": t["disposition"]} for t in cand_rows],
              "stop_allowed_only_after_candidates_disposed": True,
              "limits": "任务池是派生待办视图，不替代正式台账；未授权写入保留审批，不自行放行。"}
    if env_result is not None:
        result["environment_facts"] = env_result
    return result


def check_candidates(candidates, ready_ids=()):
    """独立校验：返回无去向或非法去向候选，供 loop 停机前强制检查。"""
    problems = []
    if candidates is None:
        return {"checked": 0, "problems": [], "ok": True}
    if not isinstance(candidates, list):
        return {"checked": 0, "problems": ["candidates 必须为数组"], "ok": False}
    ids = set(str(r.get("id") or r.get("candidate_id") or "") for r in candidates if isinstance(r, dict))
    for i, row in enumerate(candidates):
        try:
            item = normalize_candidate(row, i)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if not row.get('id') or sum(isinstance(r, dict) and r.get('id') == row.get('id') for r in candidates) != 1:
            problems.append('缺少稳定编号或编号重复')
        if item['disposition'] == 'ready' and (item['id'] not in ready_ids or row.get('requires_write') is not False or row.get('side_effect_pending') is not False):
            problems.append(item['id'] + ' 未登记或未核实只读及副作用')
        if item['disposition'] == 'merged' and (item['merged_into'] not in ready_ids or item['merged_into'] == item['id']):
            problems.append(item['id'] + ' 合并目标未核实')
    return {"checked": len(candidates), "problems": problems, "ok": not problems, "ids": sorted(x for x in ids if x)}


def _readonly_followup_action(kind):
    base_kind = str(kind or "")
    for suffix in ("_binding_unverified", "_version_mismatch", "_cross_layer"):
        if base_kind.endswith(suffix):
            base_kind = base_kind[:-len(suffix)]
            break
    mapping = {
        "saved_shown": "只读重新打开同一对象同版本的保存详情/页面显示，比对同一字段；不写入",
        "reread": "只读独立重新读取同一对象同版本的持久化值，与保存结果比对；不写入",
        "page_consistency": "只读打开同对象另一页面/入口核对同一字段，保持同版本同记录；不写入",
        "before_after": "只读核对同对象操作前后快照或持久化读回，确认实际变化方向；不写入",
        "actual_expected": "只读核对需求依据原文与同一对象实际取值，区分预期缺失与实现差异；不写入",
        "observed_anomaly_unverified": "只读复现同一对象同一操作并采集页面/入口证据；不写入",
        "missing_required_semantic": "只读补取声明的必需语义/缺失侧事实，不推断未观察层；不写入",
    }
    return mapping.get(base_kind, "只读核对同一对象、同版本、同记录的缺失侧事实或对照；不写入")


def _followup_clue_id(object_ref, record_ref, version, kinds, missing_sides):
    raw = "|".join([str(object_ref or ""), str(record_ref or ""), str(version or ""),
                    ",".join(sorted(str(k) for k in kinds)),
                    ",".join(sorted(str(m) for m in missing_sides))])
    return "FOLLOWUP-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _followup_fingerprint(payload):
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _correction_clue_id(claim_id, scope):
    raw = "self_correction|" + str(claim_id or "") + "|" + json.dumps(
        scope or {}, ensure_ascii=False, sort_keys=True)
    return "FOLLOWUP-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _select_correction_step(steps, completed, prior=None):
    candidates = []
    for step in steps or []:
        if not isinstance(step, dict) or not _text(step.get("action")):
            continue
        sid = _text(step.get("step_id"))
        if sid and sid in (completed or set()):
            continue
        candidates.append(step)
    if isinstance(prior, dict):
        prior_completed = {str(x) for x in (prior.get("completed_step_ids") or [])}
        candidates = [s for s in candidates
                      if not (_text(s.get("step_id")) and _text(s.get("step_id")) in prior_completed)]
    prior_id = _text(prior.get("next_step_id")) if isinstance(prior, dict) else ""
    if prior and len(candidates) > 1:
        alt = next((s for s in candidates if _text(s.get("step_id")) != prior_id), None)
        if alt is not None:
            return alt, True, prior_id
    if candidates:
        chosen = candidates[0]
        return chosen, bool(prior and prior_id and _text(chosen.get("step_id")) != prior_id), prior_id
    return None, False, prior_id


def _correction_evidence(corr):
    claim_ev = list((corr.get("kept_anomaly") or {}).get("evidence") or [])
    control_ev = []
    for row in corr.get("counterexamples") or []:
        if isinstance(row, dict):
            for ref in row.get("evidence") or []:
                text = str(ref).strip()
                if text and text not in control_ev:
                    control_ev.append(text)
    return claim_ev, control_ev


def resume_pool(cases, report, candidates, auth, workspace, context, observations, rules,
                live_attempts=None, previous_followups=None, environment_facts=None,
                environment_context=None, now_ms=None, candidate_invariants=None):
    """只派生业务待办。每次从当前设计、事件链和观察重算，不签发授权。

    live_attempts 仅在调用方能证明对应尝试仍由存活进程持有写锁时传入；未传时
    未收尾尝试一律按 result_unknown 处理（禁止重放），不得按日志时间猜测存活。
    """
    import execution_ledger as ledger
    from observation_review import (review, extract_observations_from_records,
                                    reconcile_claims, abnormal_controls_for_claim)
    if 'execution_status' in cases:
        raise ValueError('续测不能用手填状态替代事件链')
    summary = ledger.summarize(workspace, cases, context)
    if summary['compatible'] is not True or summary['baseline']['design_hash'] != ledger.fingerprint(cases):
        raise ValueError('设计或环境已变化，请重新核对基线')
    pool = build_task_pool(cases, report, candidates, auth,
                           environment_facts=environment_facts,
                           environment_context=environment_context, now_ms=now_ms)
    pending = set(summary['needs_reconcile']) | set((report or {}).get('needs_reconcile', []))
    for task in pool['tasks']:
        if task['source'] != 'formal':
            continue
        ident = task['id']
        result = summary['outcomes'][ident]
        task['attempts'] = result['attempt_ids']
        if result['unfinished_attempts'] or ident in pending:
            pending.add(ident)
        elif result['status'] in ('PASS','FAIL'):
            task.update(status='done', disposition='done', last_result=result['status'])
        elif ident not in summary['ready']:
            task.update(disposition='blocked', reason=result['status'])
    seen = set()
    followup_by_id = {}
    followup_order = []
    clean_observations = []
    for obs in observations:
        oid = obs['id']
        if not oid or oid in seen:
            raise ValueError('观察编号缺失或重复')
        seen.add(oid)
        rule = rules.get(oid, {})
        actual = obs.get('actual', obs.get('observed_behavior', obs.get('observed')))
        fact_keys = ('saved', 'reread', 'before', 'after', 'shown', 'page_a', 'page_b',
                     'anomaly', 'object', 'object_id', 'record_id', 'answer_id', 'version',
                     'layer', 'cross_layer', 'required_comparisons', 'comparisons_required',
                     'checks', 'declared_comparisons', 'expect_consistency', 'require_reread',
                     'require_saved_shown', 'require_page_consistency', 'require_expected',
                     'not_applicable_comparisons', 'comparisons_not_applicable',
                     'required_semantics', 'required_facts')
        facts = {k: obs[k] for k in fact_keys if k in obs}
        facts.update({k: rule[k] for k in ('expected', 'reference', 'basis', 'expect_change')
                      if k in rule})
        evidence_value = obs.get('evidence_paths') or obs.get('evidence')
        facts.update(id=oid, actual=actual, evidence=evidence_value)
        check = review([facts])
        reasons = [r.get('kind') for r in check['findings'] + check['pending_confirmation']
                   if r.get('kind')]
        for r in check['not_checked']:
            if r.get('kind') and r['kind'] not in reasons:
                reasons.append(r['kind'])
        if not facts['evidence'] or actual is None or check['not_checked']:
            reasons.append('补取观察或判据')
        if not rule.get('basis') or 'expected' not in rule:
            reasons.append('独立复核业务预期')
        if obs.get('lead') or obs.get('blind_spot'):
            reasons.append('追查原始线索或盲区')
        obj_ref = obs.get('object') or obs.get('object_id') or rule.get('object')
        record_ref = obs.get('record_id') or obs.get('answer_id')
        version = obs.get('version')
        if not reasons:
            clean_observations.append({"object": obj_ref, "object_id": obs.get('object_id'),
                                       "record_id": record_ref, "version": version,
                                       "evidence": evidence_value})
            continue
        clue_kinds = []
        missing_sides = []
        for entry in (check['findings'] + check['pending_confirmation']
                      + check['not_checked']):
            kind = entry.get('kind')
            if kind and kind not in clue_kinds:
                clue_kinds.append(kind)
            for side in entry.get('missing_sides') or []:
                if side not in missing_sides:
                    missing_sides.append(side)
        if not clue_kinds:
            clue_kinds = ['needs_readonly_verification']
        clue_id = _followup_clue_id(obj_ref, record_ref, version, clue_kinds, missing_sides)
        readonly_action = _readonly_followup_action(clue_kinds[0])
        policy = auth if isinstance(auth, dict) else {}
        ctx = context if isinstance(context, dict) else {}
        env = obs.get('environment') or policy.get('environment') or ctx.get('environment')
        role = obs.get('role') or policy.get('role')
        if not role:
            roles = ctx.get('role_scope') or ctx.get('roles')
            if isinstance(roles, list) and roles:
                role = roles[0]
        operation = {"object": obj_ref or oid, "action": readonly_action,
                     "requires_write": False, "environment": env, "role": role}
        auth_decision = classify_authorization(operation, policy)
        budget_exhausted = bool(obs.get('budget_exhausted') or ctx.get('budget_exhausted'))
        side_pending = obs.get('side_effect_pending') is True
        result_unknown = obs.get('result_unknown') is True or side_pending
        write_unknown = (obs.get('write_unknown') is True
                         or str(obs.get('write_state') or '').lower() == 'unknown')
        if auth_decision.get('decision') != 'allowed':
            clue_status, block_reason = 'approval_required', auth_decision.get('reason')
        elif side_pending or result_unknown or write_unknown:
            clue_status = 'blocked'
            block_reason = '存在结果未知/未核副作用/写属性未知：先核实状态，不直接重放'
        elif budget_exhausted:
            clue_status, block_reason = 'blocked', '预算耗尽：保留线索与下一步，不继续执行'
        else:
            clue_status, block_reason = 'ready_readonly', None
        ev_list = evidence_value if isinstance(evidence_value, list) else (
            [evidence_value] if evidence_value else [])
        initial_evidence = obs.get('initial_evidence') or ev_list
        new_evidence = obs.get('new_evidence') or (ev_list if obs.get('is_followup') else [])
        fp_payload = {"facts": {k: v for k, v in facts.items() if k != 'id'},
                      "evidence": evidence_value}
        fingerprint = _followup_fingerprint(fp_payload)
        clue = {
            "clue_id": clue_id, "object": obj_ref, "object_id": obs.get('object_id'),
            "record_id": record_ref, "version": version, "observation_id": oid,
            "observation_ids": [oid], "kinds": clue_kinds,
            "missing_sides": sorted(set(missing_sides)),
            "readonly_check": readonly_action, "requires_write": False,
            "auto_pass": False, "requires_human_adjudication": True,
            "authorization": auth_decision, "status": clue_status,
            "executable_readonly": clue_status == 'ready_readonly',
            "blocked_reason": block_reason, "evidence_fingerprint": fingerprint,
            "initial_evidence": initial_evidence, "new_evidence": new_evidence,
            "evidence_history": list(obs.get('evidence_history') or []),
            "updated": False,
        }
        if clue_id in followup_by_id:
            existing = followup_by_id[clue_id]
            if existing["evidence_fingerprint"] == fingerprint:
                existing["observation_ids"].append(oid)
            else:
                # 同一线索仅在新证据/新事实到达时更新，并保留旧证据指纹
                existing["evidence_history"].append({
                    "fingerprint": existing["evidence_fingerprint"],
                    "evidence": existing.get("new_evidence") or existing.get("initial_evidence")})
                existing["kinds"] = clue_kinds
                existing["missing_sides"] = clue["missing_sides"]
                existing["new_evidence"] = new_evidence or ev_list
                existing["evidence_fingerprint"] = fingerprint
                existing["status"] = clue_status
                existing["executable_readonly"] = clue_status == 'ready_readonly'
                existing["blocked_reason"] = block_reason
                existing["authorization"] = auth_decision
                existing["updated"] = True
            continue
        followup_by_id[clue_id] = clue
        followup_order.append(clue_id)
        task = dict(id='review:'+oid, source='observation', disposition='review',
                    case_id=obs.get('case_id'), reason=reasons, evidence=facts['evidence'],
                    object=obj_ref, entry=obs.get('entry'), operation=readonly_action,
                    expected=rule.get('expected'), authorization=auth_decision,
                    requires_write=False, side_effect_pending=obs.get('side_effect_pending'),
                    next_action=readonly_action, followup=clue)
        task['permit'] = classify_permit(task)
        pool['tasks'].append(task)
    if set(rules)-seen:
        raise ValueError('判据存在未绑定观察')
    self_obs = extract_observations_from_records(observations or [])
    corrections, excluded_controls = reconcile_claims(self_obs, candidate_invariants)
    for corr in corrections:
        clue_id = _correction_clue_id(corr.get("claim_id"), corr.get("claim_scope"))
        scope = corr.get("claim_scope") or {}
        related_ids = {str(corr.get("claim_id") or "")} | {
            str(x) for x in (corr.get("control_ids") or [])}
        related_obs = [o for o in self_obs if _text(o.get("id")) in related_ids]
        policy = auth if isinstance(auth, dict) else {}
        ctx = context if isinstance(context, dict) else {}
        env = scope.get("environment") or policy.get("environment") or ctx.get("environment")
        role = scope.get("role") or policy.get("role")
        if not role:
            roles = ctx.get("role_scope") or ctx.get("roles")
            if isinstance(roles, list) and roles:
                role = roles[0]
        next_action_default = _text(corr.get("next_action"))
        operation = {"object": scope.get("object") or corr.get("claim_id") or "原异常对象",
                     "action": next_action_default, "requires_write": False,
                     "environment": env, "role": role}
        auth_decision = classify_authorization(operation, policy)
        budget_exhausted = (any(o.get("budget_exhausted") is True for o in related_obs)
                            or bool(ctx.get("budget_exhausted")))
        side_pending = any(o.get("side_effect_pending") is True for o in related_obs)
        result_unknown = side_pending or any(o.get("result_unknown") is True for o in related_obs)
        write_unknown = any(o.get("write_unknown") is True
                            or str(o.get("write_state") or "").lower() == "unknown"
                            for o in related_obs)
        if auth_decision.get("decision") != "allowed":
            clue_status, block_reason = "approval_required", auth_decision.get("reason")
        elif side_pending or result_unknown or write_unknown:
            clue_status, block_reason = "blocked", "存在结果未知/未核副作用/写属性未知：先核实状态，不重复执行"
        elif budget_exhausted:
            clue_status, block_reason = "blocked", "预算耗尽：保留纠偏线索与下一步，不继续执行"
        else:
            clue_status, block_reason = "ready_readonly", None
        claim_ev, control_ev = _correction_evidence(corr)
        fp_payload = {"claim_id": corr.get("claim_id"), "scope": scope,
                      "control_ids": corr.get("control_ids"),
                      "counterexample_refs": corr.get("counterexample_refs"),
                      "completed_steps_skipped": corr.get("completed_steps_skipped"),
                      "next_step_ids": [s.get("step_id") for s in corr.get("next_steps") or []
                                        if isinstance(s, dict)],
                      "narrowed_scope_text": corr.get("narrowed_scope_text")}
        fingerprint = _followup_fingerprint(fp_payload)
        completed_ids = list(corr.get("completed_steps_skipped") or [])
        step, _adjusted, _prior_id = _select_correction_step(
            corr.get("next_steps") or [], set(completed_ids))
        next_action = step["action"] if step else next_action_default
        clue = {
            "clue_id": clue_id, "object": scope.get("object"),
            "object_id": scope.get("object_id") or scope.get("object"),
            "record_id": scope.get("record_id"), "version": scope.get("version"),
            "observation_id": corr.get("claim_id"),
            "observation_ids": [corr.get("claim_id")] + list(corr.get("control_ids") or []),
            "kinds": ["self_correction_scope_narrowed"] + (
                ["candidate_invariant_unverified"] if corr.get("candidate_invariant_ids") else []),
            "missing_sides": [],
            "readonly_check": next_action,
            "next_action": next_action,
            "next_step_id": _text(step.get("step_id")) if step else None,
            "next_steps": list(corr.get("next_steps") or []),
            "completed_step_ids": completed_ids,
            "direction_adjusted": False,
            "correction_id": corr.get("id"), "claim_id": corr.get("claim_id"),
            "scope": dict(scope), "control_ids": list(corr.get("control_ids") or []),
            "counterexample_refs": list(corr.get("counterexample_refs") or []),
            "scope_narrowed": corr.get("narrowed_scope"),
            "narrowed_scope_text": corr.get("narrowed_scope_text"),
            "kept_anomaly": corr.get("kept_anomaly"),
            "candidate_invariant_ids": list(corr.get("candidate_invariant_ids") or []),
            "missing_evidence": list(corr.get("missing_evidence") or []),
            "impact_direction": corr.get("impact_direction"),
            "requires_write": False, "auto_pass": False,
            "requires_human_adjudication": True,
            "authorization": auth_decision, "status": clue_status,
            "executable_readonly": clue_status == "ready_readonly",
            "blocked_reason": block_reason, "evidence_fingerprint": fingerprint,
            "initial_evidence": claim_ev, "new_evidence": control_ev,
            "evidence_history": [], "updated": False,
        }
        if clue_id in followup_by_id:
            existing = followup_by_id[clue_id]
            if existing.get("evidence_fingerprint") == fingerprint:
                existing["observation_ids"].append(corr.get("claim_id"))
                existing["updated"] = False
                existing["deduplicated_in_call"] = True
            else:
                existing["evidence_history"].append({
                    "fingerprint": existing.get("evidence_fingerprint"),
                    "evidence": existing.get("new_evidence") or existing.get("initial_evidence")})
                existing["new_evidence"] = control_ev or existing.get("new_evidence")
                existing["evidence_fingerprint"] = fingerprint
                existing["updated"] = True
                step2, adj2, prev2 = _select_correction_step(
                    clue["next_steps"], set(clue["completed_step_ids"]), prior=existing)
                if step2:
                    existing["next_action"] = step2["action"]
                    existing["next_step_id"] = _text(step2.get("step_id"))
                    existing["direction_adjusted"] = bool(adj2)
                    existing["previous_next_step_id"] = prev2 or None
                existing["next_steps"] = clue["next_steps"]
                existing["completed_step_ids"] = clue["completed_step_ids"]
                existing["status"] = clue_status
                existing["executable_readonly"] = clue_status == "ready_readonly"
                existing["blocked_reason"] = block_reason
                existing["authorization"] = auth_decision
            continue
        followup_by_id[clue_id] = clue
        followup_order.append(clue_id)
        task = dict(id="correction:" + str(corr.get("claim_id")), source="observation",
                    disposition="review",
                    reason=["self_correction_scope_narrowed", "保留原异常并区分替代解释",
                            "正常对照不否定原异常"],
                    evidence=corr.get("counterexample_refs") or claim_ev,
                    object=scope.get("object"), entry=scope.get("entry"),
                    operation=next_action,
                    expected="收窄范围内保留原异常并完成区分替代解释的下一步；不代表产品通过",
                    authorization=auth_decision, requires_write=False,
                    side_effect_pending=side_pending,
                    next_action=next_action, followup=clue,
                    scope_narrowed=corr.get("narrowed_scope"),
                    kept_anomaly=corr.get("kept_anomaly"))
        task["permit"] = classify_permit(task)
        pool["tasks"].append(task)
    if corrections or excluded_controls:
        pool["self_corrections"] = corrections
        pool["excluded_counterexamples"] = excluded_controls
    previous_list = previous_followups if isinstance(previous_followups, list) else []
    resolved_followups, not_reobserved = [], []
    for prior in previous_list:
        if not isinstance(prior, dict):
            continue
        cid = prior.get('clue_id')
        if cid in followup_by_id:
            current = followup_by_id[cid]
            if prior.get('evidence_fingerprint') and prior['evidence_fingerprint'] != current['evidence_fingerprint']:
                current["updated"] = True
                if not current["initial_evidence"]:
                    current["initial_evidence"] = prior.get("initial_evidence") or prior.get("new_evidence") or []
                current["evidence_history"].append({
                    "fingerprint": prior.get("evidence_fingerprint"),
                    "evidence": prior.get("new_evidence") or prior.get("initial_evidence")})
                if current.get("correction_id"):
                    step, adjusted, prev_step = _select_correction_step(
                        current.get("next_steps") or [],
                        set(current.get("completed_step_ids") or []), prior=prior)
                    if step:
                        current["previous_next_step_id"] = prev_step or prior.get("next_step_id")
                        current["next_action"] = step["action"]
                        current["next_step_id"] = _text(step.get("step_id"))
                        current["direction_adjusted"] = bool(
                            adjusted or (prev_step and prev_step != _text(step.get("step_id"))))
            elif prior.get('evidence_fingerprint') == current['evidence_fingerprint']:
                current["updated"] = False
                current["deduplicated_from_previous"] = True
            continue
        if prior.get("correction_id"):
            abnormal = abnormal_controls_for_claim(self_obs, prior.get("claim_id"), prior.get("scope"))
            if abnormal:
                resolved_followups.append({
                    "clue_id": cid, "status": "resolved", "object": prior.get("object"),
                    "record_id": prior.get("record_id"), "version": prior.get("version"),
                    "previous_evidence": prior.get("new_evidence") or prior.get("initial_evidence"),
                    "counter_evidence": abnormal[0].get("evidence"),
                    "control_id": abnormal[0].get("control_id"),
                    "reason": "新证据显示同范围对照不再正常，原反例不成立；原异常仍保留待核实，不代表产品通过",
                })
            else:
                not_reobserved.append({**prior, "status": "not_reobserved_open",
                                       "reason": "本轮未重观察或重观察仍有缺项，原线索保持未解决"})
            continue
        def _same_scope(clean, prior):
            """只有同对象标识/记录/版本的新观察才允许关闭旧线索；缺绑定或错对象保持未解决。"""
            def norm(value):
                text = str(value).strip() if value is not None else ""
                return text or None
            if not any(norm(prior.get(key)) for key in ("object_id", "record_id",
                                                        "answer_id")):
                return False
            if norm(prior.get("version")) != norm(clean.get("version")):
                return False
            for key in ("object", "object_id", "record_id", "answer_id"):
                expected = norm(prior.get(key))
                if expected is not None and expected != norm(clean.get(key)):
                    return False
            return True

        matched_clean = [c for c in clean_observations if _same_scope(c, prior)]
        if matched_clean:
            resolved_followups.append({
                "clue_id": cid, "status": "resolved", "object": prior.get("object"),
                "record_id": prior.get("record_id"), "version": prior.get("version"),
                "previous_evidence": prior.get("new_evidence") or prior.get("initial_evidence"),
                "counter_evidence": matched_clean[0].get("evidence"),
                "reason": "新证据下同对象/同版本观察一致，原复核线索关闭；不代表产品通过",
            })
        else:
            not_reobserved.append({**prior, "status": "not_reobserved_open",
                                   "reason": "本轮未重观察或重观察仍有缺项，原线索保持未解决"})
    # 未决操作只拦住相关任务（自身或同一业务对象），其他独立任务继续，不局部阻塞拖停全部测试。
    pending_objects = {_text(t.get("object")) for t in pool['tasks']
                       if t['id'] in pending and _text(t.get("object"))}
    blocked_local = []
    if pending:
        for task in pool['tasks']:
            if task['id'] not in pending and task['disposition'] != 'ready':
                continue
            related = task['id'] in pending or (_text(task.get("object")) and task.get("object") in pending_objects)
            if related:
                task.update(disposition='blocked', reason='先核对相关未决操作的状态')
                blocked_local.append(task['id'])
    for task in pool['tasks']:
        if task['source'] == 'formal' and task['id'] in summary['outcomes']:
            task['recovery'] = classify_recovery(summary['outcomes'][task['id']],
                                                 live_attempts or ())
    # 衔接执行守卫恢复视图：台账终态/审批优先；辅助状态只把未终态的相关项标为待读回，
    # 不覆盖 done、不改变 outcomes/verdict_ceiling，也不生成 PASS。
    guard_path = Path(workspace) / "execution-guard.json"
    guard_section = {"ok": True, "state": "absent", "compatible": True,
                     "next_actions": [], "unknowns": [], "forbidden": []}
    if guard_path.exists():
        try:
            import execution_guard as _guard
            guard_target = context.get("target_url") if isinstance(context, dict) else None
            guard_section = _guard.resume(guard_path, round_id=summary.get("round_id"),
                                          target=guard_target)
        except Exception as exc:  # noqa: BLE001
            guard_section = {"ok": False, "state": "error",
                             "error": getattr(exc, "code", "guard_invalid"),
                             "message": str(exc), "next_actions": [], "unknowns": [],
                             "forbidden": [{"kind": "all_writes", "why": "守卫状态不可用，写操作不得放行"}]}
    guarded_blocked = []
    if guard_path.exists():
        for task in pool["tasks"]:
            if task.get("status") == "done" or task.get("disposition") in ("done", "deferred"):
                continue
            if not guard_section.get("ok"):
                if task.get("disposition") == "ready":
                    task.update(disposition="blocked", reason="执行守卫状态损坏或错绑：修复前暂停派发")
                    guarded_blocked.append(task["id"])
                continue
            unknown_ids = {row.get("case_id") for row in guard_section.get("unknowns") or []}
            unknown_objs = {row.get("object_id") for row in guard_section.get("unknowns") or []
                            if row.get("object_id")}
            if task["id"] in unknown_ids or (task.get("object") and task.get("object") in unknown_objs):
                if task.get("disposition") == "ready":
                    task.update(disposition="blocked",
                                reason="执行守卫：存在未核实写入，先只读读回当前状态，禁止重放")
                    guarded_blocked.append(task["id"])
        pool["guard_next_actions"] = list(guard_section.get("next_actions") or [])
        pool["guard_forbidden"] = list(guard_section.get("forbidden") or [])
    pool["execution_guard"] = guard_section
    pool["guard_blocked_ids"] = guarded_blocked
    from collections import Counter
    counts = Counter(t['disposition'] for t in pool['tasks'])
    recovery_states = {}
    for task in pool['tasks']:
        state = (task.get('recovery') or {}).get('state')
        if state:
            recovery_states.setdefault(state, []).append(task['id'])
    pool.update(counts=dict(counts), ready_count=counts['ready'], needs_reconcile=sorted(pending),
                round_id=summary['round_id'], retest_candidates=summary['retest_candidates'],
                observations_checked=len(seen), verdict_ceiling=summary['verdict_ceiling'],
                recovery_states=recovery_states,
                followups=[followup_by_id[cid] for cid in followup_order],
                resolved_followups=resolved_followups,
                not_reobserved_followups=not_reobserved,
                writer_lock=ledger._writer_lock_state(workspace))
    return pool


def _json_or_file(value):
    path = Path(value)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return json.loads(value)


def stepwise_main(argv=None):
    """逐步执行台 CLI：持久化 StepwiseExecutor 状态，供纯提示词宿主跨进程使用。"""
    parser = argparse.ArgumentParser(
        prog="task_pool.py stepwise",
        description="逐步执行：init / next / record / summary（复用 StepwiseExecutor，不新建第二套状态机）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_init = sub.add_parser("init", help="初始化逐步执行状态（已有状态文件默认拒绝覆盖）")
    p_init.add_argument("--tasks", required=True, help="任务数组 JSON 文件或 JSON 字符串")
    p_init.add_argument("--state", required=True, help="状态文件路径（新建）")
    p_init.add_argument("--max-steps", dest="max_steps", type=int, default=5)
    p_init.add_argument("--force", action="store_true", help="确认覆盖已有状态文件")
    p_init.add_argument("--guard-state", help="execution-guard.json 路径（启用派发前/返回后守卫）")
    p_init.add_argument("--round-id")
    p_init.add_argument("--target")
    p_init.add_argument("--browser-channel")
    p_init.add_argument("--attempt-id", dest="attempt_id")
    p_init.add_argument("--role-code")
    p_init.add_argument("--login-status")
    p_init.add_argument("--environment")
    p_init.add_argument("--version")
    p_init.add_argument("--out")
    p_next = sub.add_parser("next", help="取得下一步（每步前重核许可；halted 后返回 halted）")
    p_next.add_argument("--state", required=True)
    p_next.add_argument("--out")
    p_rec = sub.add_parser("record", help="记录当前步骤结果（已有结果不得覆盖；异常即停后续）")
    p_rec.add_argument("--state", required=True)
    p_rec.add_argument("--task-id", dest="task_id", required=True)
    p_rec.add_argument("--outcome", required=True, help="结果 JSON 文件或 JSON 字符串")
    p_rec.add_argument("--out")
    p_sum = sub.add_parser("summary", help="输出当前状态汇总")
    p_sum.add_argument("--state", required=True)
    p_sum.add_argument("--out")
    args = parser.parse_args(argv)

    def emit(obj, out):
        text = json.dumps(obj, ensure_ascii=False, indent=2)
        if out:
            Path(out).write_text(text + "\n", encoding="utf-8")
        print(text)

    try:
        state_path = Path(args.state)
        if args.cmd == "init":
            if state_path.exists() and not args.force:
                print(json.dumps({"error": "状态文件已存在；确认重新开始请加 --force"},
                                 ensure_ascii=False), file=sys.stderr)
                return 2
            loaded = _json_or_file(args.tasks)
            if isinstance(loaded, dict) and isinstance(loaded.get("tasks"), list):
                tasks = loaded["tasks"]
            elif isinstance(loaded, list):
                tasks = loaded
            else:
                raise ValueError("--tasks 必须为任务数组或含 tasks 数组的对象")
            guard_cfg = None
            if getattr(args, "guard_state", None):
                guard_cfg = {
                    "state_path": args.guard_state,
                    "round_id": args.round_id, "target": args.target,
                    "browser_channel": args.browser_channel or "default",
                    "attempt_id": args.attempt_id, "role_code": args.role_code,
                    "login_status": args.login_status,
                    "environment": args.environment, "version": args.version,
                }
            ex = StepwiseExecutor(tasks, None, args.max_steps, guard=guard_cfg)
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(ex.to_state(), ensure_ascii=False, indent=2),
                                  encoding="utf-8")
            emit(ex.summary(), args.out)
            return 0
        ex = StepwiseExecutor.from_state(json.loads(state_path.read_text(encoding="utf-8-sig")))
        if args.cmd == "next":
            result = ex.next_step()
        elif args.cmd == "record":
            outcome = _json_or_file(args.outcome)
            if not isinstance(outcome, dict):
                raise ValueError("--outcome 必须为 JSON 对象")
            result = ex.record(args.task_id, outcome)
        else:
            result = ex.summary()
        state_path.write_text(json.dumps(ex.to_state(), ensure_ascii=False, indent=2),
                              encoding="utf-8")
        emit(result, args.out)
        return 0
    except (ValueError, OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "stepwise":
        return stepwise_main(argv[1:])
    ap = argparse.ArgumentParser(description="统一测试任务池与候选去向检查（只读派生）")
    ap.add_argument("--cases", help="结构化用例 JSON")
    ap.add_argument("--exploration", help="exploration_state summarize 报告 JSON")
    ap.add_argument("--candidates", help="动态候选 JSON 数组")
    ap.add_argument("--authorizations", help="任务级授权 JSON")
    ap.add_argument("--check-only", action="store_true", help="只检查候选去向是否完整")
    ap.add_argument("--audit", action="store_true", help="对任务池跑闭环不变量检查（越权/重排/重放/阻塞冒充）")
    ap.add_argument("--summary", action="store_true", help="只输出供模型消费的决策摘要（完整结果仍可用原模式获取）")
    ap.add_argument("--schedule", action="store_true", help="按必测责任/业务价值/成本分层给出调度顺序（启用 adaptive_scheduling）")
    ap.add_argument("--compact", action="store_true",
                    help="仅配 --schedule --out：完整结果落盘一次，stdout 只回摘要、路径、推荐顺序、未完成、去重与禁行/预算告警")
    ap.add_argument("--feature-flags", dest="feature_flags", help="feature_flags JSON 字符串或文件")
    ap.add_argument("--cost-hints", dest="cost_hints", help="成本提示 JSON：{任务id: 数值}")
    ap.add_argument("--deferrals", help="延后计数 JSON：{任务id: 次数}")
    ap.add_argument("--remaining-budget", dest="remaining_budget", type=int,
                    help="本轮剩余下一步预算（推荐条数）；不足时未推荐任务列入 unfinished，不删除待办")
    ap.add_argument("--batch-plan", action="store_true", help="输出确定性只读步骤的批量计划（启用 deterministic_batch）")
    ap.add_argument("--batch-size", type=int, default=5, help="批量计划最多包含的步骤数")
    ap.add_argument('--ledger')
    ap.add_argument('--context')
    ap.add_argument('--collection')
    ap.add_argument('--rules')
    ap.add_argument('--invariants',
                    help="A1 candidate_invariants/relations 输出或数组（续测时用于全称结论纠偏下一步）")
    ap.add_argument('--env-facts', dest='env_facts',
                    help="环境事实库 JSON 路径（剩余任务预检：过期/冲突/缺证据/跨项目不自动采纳）")
    ap.add_argument('--env-context', dest='env_context',
                    help="环境事实查询默认上下文 JSON 字符串或文件（project/environment/version 等）")
    ap.add_argument('--now-ms', dest='now_ms', type=int,
                    help="固定模拟时钟毫秒（环境事实过期判断测试用）")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    if args.compact:
        if args.summary:
            ap.error("--compact 不能与 --summary 同时使用")
        if not args.schedule or not args.out or args.check_only:
            ap.error("--compact 仅配 --schedule --out 使用")
    try:
        from exploration_state import summarize
        exp = _load(args.exploration, {})
        if 'schema_version' in exp and 'context' in exp:
            exp = summarize(exp)
        cand = _load(args.candidates)
        if args.check_only:
            if cand is None:
                ap.error('需要候选文件')
            res = check_candidates(cand, exp.get('ready', []))
            if not res["ok"]:
                print(json.dumps(res, ensure_ascii=False, indent=2), file=sys.stderr)
                return 1
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        inputs = (_load(args.cases), exp, cand, _load(args.authorizations))
        env_context = _load(args.env_context, None) if args.env_context else None
        invariants_input = _load(args.invariants) if args.invariants else None
        ctx_loaded = _load(args.context, None) if args.context else None
        if args.ledger or args.context or args.collection or args.rules:
            if not (args.cases and args.context and args.ledger):
                ap.error('续测需同时提供 cases、context 和 ledger')
            observations = []
            if args.collection:
                with Path(args.collection).open(encoding='utf-8-sig') as stream:
                    observations = [json.loads(line) for line in stream if line.strip()]
            res = resume_pool(*inputs, args.ledger, ctx_loaded, observations, _load(args.rules, {}),
                              environment_facts=args.env_facts, environment_context=env_context,
                              now_ms=args.now_ms, candidate_invariants=invariants_input)
        else:
            res = build_task_pool(*inputs, environment_facts=args.env_facts,
                                  environment_context=env_context, now_ms=args.now_ms)
        flags = None
        if args.feature_flags:
            fp = Path(args.feature_flags)
            flags = json.loads(fp.read_text(encoding="utf-8-sig") if fp.is_file() else args.feature_flags)
        if args.schedule:
            flags = dict(flags or {})
            flags.setdefault("adaptive_scheduling", True)
        mode_flags = dict(flags or {})
        if args.batch_plan:
            mode_flags.setdefault("deterministic_batch", True)
        pool_obj = res
        extra = {}
        if args.audit:
            extra["audit"] = audit_tasks(pool_obj.get("tasks"))
        if args.schedule:
            remaining_budget = args.remaining_budget
            if remaining_budget is None and isinstance(ctx_loaded, dict):
                ctx_budget = ctx_loaded.get("remaining_budget")
                if isinstance(ctx_budget, int) and not isinstance(ctx_budget, bool):
                    remaining_budget = ctx_budget
                elif ctx_loaded.get("budget_exhausted") is True:
                    remaining_budget = 0
            extra["schedule"] = schedule_tasks(
                pool_obj.get("tasks"), mode_flags, _load(args.cost_hints, None), _load(args.deferrals, None),
                candidate_invariants=invariants_input,
                self_corrections=pool_obj.get("self_corrections") if isinstance(pool_obj, dict) else None,
                remaining_budget=remaining_budget)
            if isinstance(pool_obj, dict) and isinstance(pool_obj.get("tasks"), list):
                pool_obj["tasks"] = order_tasks_by_schedule(pool_obj["tasks"], extra["schedule"])
        if args.batch_plan:
            batch_tasks = pool_obj.get('tasks') or []
            schedule = extra.get('schedule', {})
            if schedule.get('enabled'):
                ranks = {key: i for i, key in enumerate(schedule['ordered_ids'])}
                batch_tasks = sorted(batch_tasks, key=lambda t: ranks.get(str(t.get('id')), len(ranks)))
            extra["batch_plan"] = plan_deterministic_batch(batch_tasks, mode_flags,
                                                           args.batch_size)
        if args.summary:
            summary = summarize_pool(pool_obj)
            if "audit" in extra:
                summary["audit_ok"] = extra["audit"].get("ok")
                summary["audit_problem_count"] = len(extra["audit"].get("problems") or [])
                summary["audit_problem_ids"] = [p.get("task_id") for p in extra["audit"].get("problems") or []]
            if "schedule" in extra:
                summary["schedule_ordered_ids"] = extra["schedule"].get("ordered_ids")
                summary["schedule_starvation_promoted"] = extra["schedule"].get("starvation_promoted")
                if extra["schedule"].get("enabled"):
                    summary["schedule_recommended_ids"] = extra["schedule"].get("recommended_ids")
                    summary["schedule_recommended_count"] = extra["schedule"].get("recommended_count")
                    summary["schedule_unfinished_ids"] = extra["schedule"].get("unfinished_ids")
                    summary["schedule_deduplicated_count"] = len(extra["schedule"].get("deduplicated") or [])
            if "batch_plan" in extra:
                summary["batch_plan_ids"] = extra["batch_plan"].get("step_ids")
                summary["batch_plan_enabled"] = extra["batch_plan"].get("enabled")
            res = summary
        elif extra:
            res = {"pool": pool_obj, **extra}
    except (ValueError, OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    if args.compact:
        print(json.dumps(compact_schedule_result(res, args.out), ensure_ascii=False, indent=2))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
