#!/usr/bin/env python3
"""发现→操作→证据→追查 闭环状态机（阶段 1/2 的运行时契约）。

把一条“页面观察 → 关联候选 → 任务登记 → 实际操作 → 证据回写 → 后续追查”的链路
落成可追踪状态，并强制三条边界：

1. `ready` 不等于已授权，也不等于通过了阶段闸门：任务只有在授权判定为 allowed、
   前置条件有证据、且闸门凭据通过时才 `executable`；
2. 执行结果只从执行台账（BEGIN/FINISH + 证据哈希）回写，不凭自述写“通过”；
3. 已完成任务绑定后续追查去向；未处置观察、未登记候选、未回写证据都算缺口。

本脚本不执行页面操作，也不签发授权或放行。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_pool  # noqa: E402

SCHEMA = "closed-loop/1"
AUDIT_SCHEMA = "closed-loop-audit/1"
TOOL_VERSION = "1.1"
FOLLOWUP_ACTIONS = ("close", "verify", "defer")
TASK_FIELDS = ("id", "source", "candidate_id", "observation_id", "case_id", "object", "entry",
               "operation", "expected", "authorization", "precondition", "gate", "status")


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _text(value):
    return str(value).strip() if value is not None else ""


def _parse_time(value):
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _evidence_list(value):
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list) and all(isinstance(x, str) and x.strip() for x in value):
        return [x.strip() for x in value]
    return []


def _rows(state, key):
    rows = state.get(key)
    if not isinstance(rows, list):
        raise ValueError(f"状态文件缺少 {key} 数组")
    return rows


def _get(state, key, ident):
    for row in _rows(state, key):
        if isinstance(row, dict) and row.get("id") == ident:
            return row
    raise ValueError(f"找不到 {key} 编号：{ident}")


def _sha_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def new_state(requirement="", context=None):
    if context is not None and not isinstance(context, dict):
        raise ValueError("context 必须是对象")
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "requirement": _text(requirement),
            "context": dict(context or {}), "observations": [], "candidates": [], "tasks": []}


def add_observation(state, observation, triage_reason=None):
    """登记一条实际观察；不判定缺陷，只记录对象、入口、现象与证据。"""
    if not isinstance(observation, dict):
        raise ValueError("观察必须是对象")
    ident = _text(observation.get("id"))
    if not ident:
        raise ValueError("观察缺少编号")
    if any(r.get("id") == ident for r in _rows(state, "observations")):
        raise ValueError(f"观察编号重复：{ident}")
    for field in ("object", "entry", "phenomenon"):
        if not _text(observation.get(field)):
            raise ValueError(f"观察 {ident} 缺少 {field}")
    evidence = _evidence_list(observation.get("evidence"))
    if not evidence:
        raise ValueError(f"观察 {ident} 缺少证据")
    record = {"id": ident, "object": _text(observation["object"]), "entry": _text(observation["entry"]),
              "phenomenon": _text(observation["phenomenon"]), "evidence": evidence,
              "anomaly": bool(observation.get("anomaly")), "at": _now(),
              "triage_reason": _text(triage_reason) or _text(observation.get("triage_reason")) or None,
              "candidate_ids": [], "attempts": [], "verdicts": []}
    _rows(state, "observations").append(record)
    return record


def propose_candidate(state, candidate):
    """把观察转成带去向的关联候选；stop 的候选不得是 ready，continue 的必须可执行或可排队。"""
    if not isinstance(candidate, dict):
        raise ValueError("候选必须是对象")
    ident = _text(candidate.get("id"))
    if not ident:
        raise ValueError("候选缺少编号")
    if any(r.get("id") == ident for r in _rows(state, "candidates")):
        raise ValueError(f"候选编号重复：{ident}")
    observation = _get(state, "observations", _text(candidate.get("observation_id")))
    triage = candidate.get("triage")
    if not isinstance(triage, dict) or triage.get("decision") not in ("continue", "stop") \
            or not _text(triage.get("reason")):
        raise ValueError(f"候选 {ident} 必须给出 triage.decision(continue/stop) 与 reason")
    if not isinstance(candidate.get("requires_write"), bool):
        raise ValueError(f"候选 {ident} 必须声明 requires_write 布尔值（动作属性不明不能排队）")
    disposition = candidate.get("disposition")
    if triage["decision"] == "stop":
        if disposition not in ("not_applicable", "deferred", "merged"):
            raise ValueError(f"候选 {ident} triage=stop 时去向只能是 not_applicable/deferred/merged")
    elif disposition not in ("ready", "prepare", "blocked", "approval_required"):
        raise ValueError(f"候选 {ident} triage=continue 时去向只能是 ready/prepare/blocked/approval_required")
    obj = _text(candidate.get("object")) or observation["object"]
    if obj != observation["object"] and not _text(candidate.get("cross_object_basis")):
        raise ValueError(f"候选 {ident} 对象与观察对象不同，必须给出 cross_object_basis（跨对象依据）")
    row = dict(candidate)
    row.setdefault("object", obj)
    row.setdefault("entry", observation["entry"])
    row.setdefault("reason", _text(triage.get("reason")))
    normalized = task_pool.normalize_candidate(row, len(_rows(state, "candidates")), "lead")
    normalized.update({
        "id": ident, "observation_id": observation["id"], "object": obj,
        "entry": _text(candidate.get("entry")) or observation["entry"],
        "triage": {"decision": triage["decision"], "reason": _text(triage["reason"])},
        "requires_write": candidate["requires_write"],
        "side_effect_pending": candidate.get("side_effect_pending") is not False,
        "recoverable": candidate.get("recoverable"),
        "case_id": _text(candidate.get("case_id")) or None,
        "cross_object_basis": _text(candidate.get("cross_object_basis")) or None,
        "environment": _text(candidate.get("environment")) or None,
        "role": _text(candidate.get("role")) or None,
        "precondition_satisfied": candidate.get("precondition_satisfied") is True,
        "precondition_evidence": _evidence_list(candidate.get("precondition_evidence")),
        "task_id": None,
    })
    _rows(state, "candidates").append(normalized)
    observation["candidate_ids"].append(ident)
    return normalized


def register_task(state, candidate_id, policy, gate=None):
    """把候选登记为可追踪任务；`ready` 不自动等于可执行，需授权、前置证据与闸门同时满足。"""
    candidate = _get(state, "candidates", candidate_id)
    if candidate["triage"]["decision"] != "continue":
        raise ValueError(f"候选 {candidate_id} 已判定停止，不得登记执行任务")
    if candidate.get("task_id"):
        raise ValueError(f"候选 {candidate_id} 已登记任务 {candidate['task_id']}，不重复登记")
    case_id = _text(candidate.get("case_id"))
    if not case_id:
        raise ValueError("登记任务必须给出独立 case_id（新增场景独立编号，不改写既有用例成绩）")
    precondition_satisfied = candidate.get("precondition_satisfied") is True
    precondition_evidence = _evidence_list(candidate.get("precondition_evidence"))
    if precondition_satisfied and not precondition_evidence:
        raise ValueError("前置条件声明已满足时必须附证据")
    operation = {"object": candidate.get("object"), "action": candidate.get("action") or candidate.get("title"),
                 "requires_write": candidate.get("requires_write"), "recoverable": candidate.get("recoverable"),
                 "environment": _text(candidate.get("environment")) or _text(state.get("context", {}).get("environment")),
                 "role": _text(candidate.get("role")) or _text(state.get("context", {}).get("role"))}
    auth = task_pool.classify_authorization(operation, policy)
    gate_info = {"required": True, "passed": bool(isinstance(gate, dict) and gate.get("passed") is True
                                                  and _text(gate.get("ref"))),
                 "ref": _text((gate or {}).get("ref")) if isinstance(gate, dict) else ""}
    precondition = {"description": _text(candidate.get("precondition")) or "未声明额外前置条件",
                    "satisfied": precondition_satisfied, "evidence": precondition_evidence}
    disposition = candidate["disposition"]
    unresolved_side_effect = candidate.get("side_effect_pending") is not False
    reasons = []
    if disposition != "ready":
        reasons.append(f"候选去向为 {disposition}")
    if auth["decision"] != "allowed":
        reasons.append(f"授权未放行：{auth['reason']}")
    if not precondition["satisfied"]:
        reasons.append("前置条件未满足或未附证据")
    if unresolved_side_effect:
        reasons.append("前次操作副作用未核对（side_effect_pending 不是 false），先核对状态")
    if not gate_info["passed"]:
        reasons.append("阶段闸门未通过（缺放行凭据）")
    executable = not reasons
    task_id = f"TASK-{candidate_id}"
    if any(t.get("id") == task_id for t in _rows(state, "tasks")):
        raise ValueError(f"任务编号重复：{task_id}")
    task = {"id": task_id, "source": "closed_loop", "candidate_id": candidate_id,
            "observation_id": candidate["observation_id"], "case_id": case_id,
            "object": candidate.get("object"), "entry": candidate.get("entry"),
            "operation": operation, "expected": candidate.get("expected"),
            "authorization": auth, "precondition": precondition, "gate": gate_info,
            "side_effect_pending": unresolved_side_effect,
            "disposition": disposition, "status": "pending", "executable": executable,
            "blocked_reason": "；".join(reasons) or None, "attempt": None, "result": None,
            "evidence": [], "follow_up": None, "registered_at": _now()}
    _rows(state, "tasks").append(task)
    candidate["task_id"] = task_id
    return task


def bind_attempt(state, task_id, workspace, attempt_id):
    """用执行台账里的 BEGIN/FINISH 与证据哈希回写结果；不满足条件不得执行、不得重复执行。"""
    import execution_ledger
    task = _get(state, "tasks", task_id)
    if task.get("executable") is not True:
        raise ValueError(f"任务 {task_id} 未同时满足授权、闸门与前置条件，不能执行：{task.get('blocked_reason')}")
    if task.get("attempt"):
        raise ValueError(f"任务 {task_id} 已绑定执行结果 {task['attempt']}，不得重复执行")
    events = execution_ledger.read_events(workspace)
    begun = next((e for e in events if e.get("kind") == "BEGIN" and e.get("attempt_id") == attempt_id), None)
    finish = next((e for e in events if e.get("kind") == "FINISH" and e.get("attempt_id") == attempt_id), None)
    if begun is None:
        raise ValueError(f"台账中没有 {attempt_id} 的 BEGIN，不能回写结果")
    registered_at = _parse_time(task.get("registered_at"))
    begun_at = _parse_time(begun.get("timestamp"))
    if registered_at is None or begun_at is None:
        raise ValueError("任务登记时间或台账 BEGIN 时间缺失/非法，不能确认这次执行发生在本任务登记之后")
    if begun_at < registered_at:
        raise ValueError(f"台账 {attempt_id} 的 BEGIN（{begun.get('timestamp')}）早于任务登记时间"
                         f"（{task.get('registered_at')}），不能用既有结果回写新任务")
    if finish is None:
        raise ValueError(f"台账中没有 {attempt_id} 的 FINISH：结果未知，先核对状态，不能按通过回写")
    if finish.get("case_id") != task["case_id"]:
        raise ValueError(f"执行记录 case_id={finish.get('case_id')} 与任务登记的 {task['case_id']} 不一致")
    evidence = []
    for item in finish.get("evidence") or []:
        path = Path(str(item.get("path") or ""))
        if not path.is_file():
            raise ValueError(f"证据文件不存在：{path}")
        actual = _sha_file(path)
        if actual != item.get("sha256"):
            raise ValueError(f"证据文件哈希不匹配（登记后被改动）：{path}")
        evidence.append({"path": str(path), "sha256": actual})
    if not evidence and finish.get("status") in ("PASS", "FAIL"):
        raise ValueError("PASS/FAIL 结果缺少可核对证据")
    raw_assertions = finish.get("assertions")
    if raw_assertions is not None and not isinstance(raw_assertions, list):
        raise ValueError("执行台账 assertions 必须是数组")
    assertions = []
    for assertion in raw_assertions or []:
        if not isinstance(assertion, dict) or not _text(assertion.get("check")) \
                or assertion.get("matched") is not True and assertion.get("matched") is not False:
            raise ValueError("执行台账断言缺少 check 或 matched 布尔值，不能回写独立结论")
        assertions.append({
            "check": _text(assertion.get("check")),
            "object": _text(assertion.get("object")) or _text(task.get("object")),
            "actual": assertion.get("actual"),
            "matched": assertion.get("matched"),
            "verdict": "PASS" if assertion.get("matched") is True else "FAIL",
        })
    if finish.get("status") == "PASS" and not assertions:
        raise ValueError("整体 PASS 缺少独立断言：多项验证必须分别判定，不得凭整体状态回写通过")
    if finish.get("status") == "PASS" and any(a["verdict"] != "PASS" for a in assertions):
        raise ValueError("整体 PASS 含未满足的独立断言：一个操作的多项验证必须分别判定")
    task.update({"status": "done", "attempt": attempt_id, "evidence": evidence,
                 "result": {"status": finish.get("status"), "actual": finish.get("actual"),
                            "cause": finish.get("cause"), "bug_ids": list(finish.get("bug_ids") or []),
                            "case_id": finish.get("case_id"), "attempt_id": attempt_id,
                            "assertions": assertions}})
    observation = next((o for o in _rows(state, "observations") if o.get("id") == task["observation_id"]), None)
    if observation is not None:
        observation["attempts"].append(attempt_id)
        # 一次操作的多项结论分别回写，不合并成一个整体 verdict。
        for assertion in assertions or [{"check": None, "verdict": finish.get("status")}]:
            observation["verdicts"].append({"task_id": task_id, "attempt_id": attempt_id,
                                            "check": assertion.get("check"),
                                            "status": assertion.get("verdict") if assertions else finish.get("status")})
    return task


def record_followup(state, task_id, action, detail=None, reason=None, issue_ref=None):
    """登记结果之后的追查去向；不提供去向的已完成任务在审计中记为缺口。"""
    task = _get(state, "tasks", task_id)
    if not task.get("result"):
        raise ValueError(f"任务 {task_id} 尚无执行结果，不能登记后续追查")
    if action not in FOLLOWUP_ACTIONS:
        raise ValueError(f"后续动作非法：{action}（允许 {FOLLOWUP_ACTIONS}）")
    if action == "defer" and not _text(reason):
        raise ValueError("defer 必须写明原因")
    if action == "verify" and not _text(detail):
        raise ValueError("verify 必须写明复验/追查内容")
    if action == "close" and not _text(reason):
        raise ValueError("close 必须写明关闭理由")
    status = task["result"].get("status")
    issue_ref = _text(issue_ref)
    if action == "close" and status == "FAIL" and task["result"].get("cause") == "product" and not issue_ref:
        issue_ref = ",".join(task["result"].get("bug_ids") or [])
        if not issue_ref:
            raise ValueError("产品类失败关闭前必须关联缺陷编号")
    follow = {"action": action, "detail": _text(detail) or None, "reason": _text(reason) or None,
              "issue_ref": issue_ref or None, "status": "closed" if action == "close" else "open",
              "at": _now()}
    task["follow_up"] = follow
    return follow


def audit_chain(state):
    """核对闭环不变量：观察有去向、候选有登记、可执行条件不被绕过、证据可核、追查不缺失。"""
    problems = []
    observations = _rows(state, "observations")
    candidates = _rows(state, "candidates")
    tasks = _rows(state, "tasks")
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        if obs.get("candidate_ids") or _text(obs.get("triage_reason")):
            continue
        problems.append({"kind": "observation_without_disposition", "id": obs.get("id"),
                         "detail": "观察没有任何候选去向，也没有写明为何不继续"})
    for cand in candidates:
        if cand.get("triage", {}).get("decision") == "continue" and not cand.get("task_id"):
            problems.append({"kind": "candidate_not_registered", "id": cand.get("id"),
                             "detail": "继续类候选没有登记为任务，去向停在建议层"})
        if cand.get("triage", {}).get("decision") == "stop" and any(t.get("candidate_id") == cand.get("id") for t in tasks):
            problems.append({"kind": "stopped_candidate_executed", "id": cand.get("id"),
                             "detail": "已判定停止的候选仍被登记执行"})
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = task.get("id")
        missing = [f for f in TASK_FIELDS if f not in task or task.get(f) in (None, "", [], {})]
        if missing:
            problems.append({"kind": "incomplete_provenance", "id": tid, "detail": f"缺少字段：{missing}"})
        auth = task.get("authorization") if isinstance(task.get("authorization"), dict) else {}
        expected_exec = bool(task.get("disposition") == "ready" and auth.get("decision") == "allowed"
                             and (task.get("precondition") or {}).get("satisfied") is True
                             and task.get("side_effect_pending") is not True
                             and (task.get("gate") or {}).get("passed") is True)
        if task.get("executable") is not expected_exec:
            problems.append({"kind": "executable_mismatch", "id": tid,
                             "detail": f"executable={task.get('executable')} 与授权/前置/副作用/闸门条件不一致"})
        if task.get("status") == "done":
            result = task.get("result") if isinstance(task.get("result"), dict) else {}
            if not task.get("attempt") or not result:
                problems.append({"kind": "done_without_attempt", "id": tid,
                                 "detail": "任务标完成但没有绑定台账尝试与结果"})
            assertions = result.get("assertions")
            if result.get("status") == "PASS" and (
                    not isinstance(assertions, list) or not assertions
                    or any(not isinstance(a, dict) or a.get("verdict") != "PASS" for a in assertions)):
                problems.append({"kind": "pass_contradicts_assertions", "id": tid,
                                 "detail": "整体 PASS 缺少独立断言或含未满足断言，多项验证必须分别成立"})
            for item in task.get("evidence") or []:
                path = Path(str(item.get("path") or ""))
                if not path.is_file() or _sha_file(path) != item.get("sha256"):
                    problems.append({"kind": "evidence_broken", "id": tid,
                                     "detail": f"证据缺失或被改动：{path}"})
                    break
            follow = task.get("follow_up")
            if not isinstance(follow, dict) or not follow.get("action"):
                problems.append({"kind": "followup_missing", "id": tid,
                                 "detail": "已完成任务没有后续追查去向"})
            elif follow.get('action') != 'close' or follow.get('status') != 'closed' or not _text(follow.get('reason')):
                problems.append({"kind": "followup_open", "id": tid,
                                 "detail": f"后续追查未收口：{follow.get('action')}"})
        elif task.get("executable") is True and task.get("authorization", {}).get("decision") != "allowed":
            problems.append({"kind": "authorization_bypass", "id": tid,
                             "detail": "未授权任务被标为可执行"})
    chain = [{"observation_id": t.get("observation_id"), "candidate_id": t.get("candidate_id"),
              "task_id": t.get("id"), "case_id": t.get("case_id"), "attempt_id": t.get("attempt"),
              "result": (t.get("result") or {}).get("status"),
              "follow_up": (t.get("follow_up") or {}).get("action")} for t in tasks if isinstance(t, dict)]
    return {"schema": AUDIT_SCHEMA, "tool_version": TOOL_VERSION, "ok": not problems,
            "problems": problems, "chain": chain,
            "note": "闭环审计只核对结构、授权、闸门与证据绑定，不判定业务结论是否正确。"}


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _dump(state, path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description="发现→操作→证据→追查 闭环状态机")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("init")
    a.add_argument("--requirement", default="")
    a.add_argument("--context")
    a.add_argument("--out", required=True)
    b = sub.add_parser("observe")
    b.add_argument("--state", required=True)
    b.add_argument("--observation", required=True)
    b.add_argument("--triage-reason")
    c = sub.add_parser("propose")
    c.add_argument("--state", required=True)
    c.add_argument("--candidate", required=True)
    d = sub.add_parser("register")
    d.add_argument("--state", required=True)
    d.add_argument("--candidate-id", required=True)
    d.add_argument("--policy", required=True)
    d.add_argument("--gate")
    e = sub.add_parser("bind")
    e.add_argument("--state", required=True)
    e.add_argument("--task-id", required=True)
    e.add_argument("--workspace", required=True)
    e.add_argument("--attempt-id", required=True)
    f = sub.add_parser("followup")
    f.add_argument("--state", required=True)
    f.add_argument("--task-id", required=True)
    f.add_argument("--action", required=True)
    f.add_argument("--detail")
    f.add_argument("--reason")
    f.add_argument("--issue-ref")
    g = sub.add_parser("audit")
    g.add_argument("--state", required=True)
    g.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "init":
            state = new_state(args.requirement, _load(args.context) if args.context else None)
            _dump(state, args.out)
            res = {"state": args.out, "observations": 0}
        elif args.cmd == "observe":
            state = _load(args.state)
            res = add_observation(state, _load(args.observation), args.triage_reason)
            _dump(state, args.state)
        elif args.cmd == "propose":
            state = _load(args.state)
            res = propose_candidate(state, _load(args.candidate))
            _dump(state, args.state)
        elif args.cmd == "register":
            state = _load(args.state)
            res = register_task(state, args.candidate_id, _load(args.policy),
                                _load(args.gate) if args.gate else None)
            _dump(state, args.state)
        elif args.cmd == "bind":
            state = _load(args.state)
            res = bind_attempt(state, args.task_id, args.workspace, args.attempt_id)
            _dump(state, args.state)
        elif args.cmd == "followup":
            state = _load(args.state)
            res = record_followup(state, args.task_id, args.action, args.detail, args.reason, args.issue_ref)
            _dump(state, args.state)
        elif args.cmd == "audit":
            res = audit_chain(_load(args.state))
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            ap.print_help()
            return 2
    except (ValueError, OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
