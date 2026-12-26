#!/usr/bin/env python3
"""统一测试任务池（只读派生视图）：正式用例、关联候选、动态探索、异常线索、阻塞恢复与补漏任务。

不新建正式台账：执行事实仍以 execution_ledger/探索清单/候选文件为来源，本脚本只生成
统一待办视图与候选去向检查，防止“生成了候选却没有任何处理记录”。
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

SCHEMA = "task-pool/1"
TOOL_VERSION = "1.1"
DISPOSITIONS = ("ready", "merged", "prepare", "blocked", "approval_required", "not_applicable", "deferred")
SOURCES = ("formal", "related", "exploration", "lead", "recovery", "gap_fill")
# 授权语义分档：只读 / 已授权且可恢复的写 / 不可逆或高影响写 / 属性或授权不明。
AUTH_TIERS = ("readonly", "write_recoverable", "write_irreversible", "unknown")
AUTH_DECISIONS = ("allowed", "approval_required", "denied")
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
        return need("动作属性不明（未声明是否写入或是否可恢复），需先分类")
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
        return need('当前授权明确禁止写入')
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
        if task.get("executable") is True:
            if disposition != "ready" or decision != "allowed" or not (task.get("gate") or {}).get("passed") \
                    or not (task.get("precondition") or {}).get("satisfied"):
                problems.append({"task_id": tid, "kind": "gate_or_auth_bypass",
                                 "detail": "executable=true 不满足 ready+授权+闸门+前置条件"})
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
    return {"id": ident, "source": source, "title": str(row.get("title") or row.get("action") or ident),
            "operation": str(row.get("operation") or row.get("action") or row.get("title") or ident),
            "object": row.get("object"), "entry": row.get("entry"), "precondition": row.get("precondition"),
            "expected": row.get("expected") or row.get("oracle"), "priority": row.get("priority", "normal"),
            "authorization": row.get("authorization", "within_scope"),
            "requires_write": row.get("requires_write"),
            "disposition": disposition, "status": row.get("status", "pending"),
            "reason": reason, "merged_into": row.get("merged_into"),
            "recovery": row.get("recovery") or row.get("blocked_reason"),
            "basis": row.get("basis") or row.get("source") or "候选输入"}


def build_task_pool(formal_cases=None, exploration_report=None, candidates=None, authorizations=None):
    tasks, consumed = [], {}
    auth = authorizations if isinstance(authorizations, dict) else {}
    for case in _rows((formal_cases or {}).get("testcases")):
        cid = str(case.get("id") or "").strip()
        if not cid:
            continue
        disposition = "ready"
        decision = classify_authorization(case, auth)
        if (decision['decision'] != 'allowed' or case.get('side_effect_pending') is not False
                or ('case_ids' in auth and (not isinstance(auth['case_ids'], list) or cid not in auth['case_ids']))):
            disposition = "approval_required"
        tasks.append({"id": cid, "source": "formal", "title": case.get("title", cid), "disposition": disposition,
                      "status": "pending", "priority": case.get("priority", "normal"), "authorization": decision, "object": case.get('object'), "action": case.get('action')})
    exp = exploration_report or {}
    by_id = {r.get('id'): r for r in _rows(exp.get('items'))}
    rows = [by_id[i] for i in exp['ready']] if 'ready' in exp else _rows(exp.get('ready_items'))
    for row in rows:
        ident = str(row.get("id") or "").strip()
        if ident:
            tasks.append({"id": ident, "source": "exploration", "title": row.get("action", ident),
                          "disposition": "ready", "status": "pending", "priority": row.get("risk", "medium"),
                          "object": row.get('object'), "authorization": classify_authorization(row, auth)})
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
                recovered = recovered and row.get('side_effect_pending') is False and bool(precondition.get('condition') and precondition.get('evidence'))
                tasks.append({"id": ident, "source": "recovery",
                              "title": row.get("action", ident),
                              "disposition": "ready" if recovered else "blocked",
                              "status": "pending",
                              "recovery": rec,
                              "precondition": precondition.get("condition") if isinstance(precondition, dict) else row.get("recovery_condition"),
                              "reason": "阻塞恢复条件已验证满足，重新进入队列" if recovered else "恢复条件未验证或未满足，保持阻塞"})
    # 排队不是授权。保留待分析项，但不得凭队列状态自行执行。
    for task in tasks:
        task['executable'] = False  # 只有闭环登记结合阶段凭据才能决定
        if task['source'] == 'recovery':
            original = by_id[task['id']]
            task.update(object=original.get('object'), authorization=classify_authorization(original, auth))
    ready = [t for t in tasks if t["disposition"] == "ready"]
    # 重复 id 不静默覆盖：保留每个候选的来源与去向。
    cand_rows = [t for t in tasks if t["source"] == "lead"]
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "tasks": tasks,
            "ready_count": len(ready), "counts": {d: sum(1 for t in tasks if t["disposition"] == d) for d in DISPOSITIONS},
            "candidate_disposition": [{"id": t["id"], "disposition": t["disposition"]} for t in cand_rows],
            "stop_allowed_only_after_candidates_disposed": True,
            "limits": "任务池是派生待办视图，不替代正式台账；未授权写入保留审批，不自行放行。"}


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


def resume_pool(cases, report, candidates, auth, workspace, context, observations, rules):
    """只派生业务待办。每次从当前设计、事件链和观察重算，不签发授权。"""
    import execution_ledger as ledger
    from observation_review import review
    if 'execution_status' in cases:
        raise ValueError('续测不能用手填状态替代事件链')
    summary = ledger.summarize(workspace, cases, context)
    if summary['compatible'] is not True or summary['baseline']['design_hash'] != ledger.fingerprint(cases):
        raise ValueError('设计或环境已变化，请重新核对基线')
    pool = build_task_pool(cases, report, candidates, auth)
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
    for obs in observations:
        oid = obs['id']
        if not oid or oid in seen:
            raise ValueError('观察编号缺失或重复')
        seen.add(oid)
        rule = rules.get(oid, {})
        actual = obs.get('actual', obs.get('observed_behavior', obs.get('observed')))
        facts = {k:obs[k] for k in ('saved','reread','before','after','shown','page_a','page_b','anomaly') if k in obs}
        facts.update({k:rule[k] for k in ('expected','reference','basis','expect_change') if k in rule})
        facts.update(id=oid, actual=actual, evidence=obs.get('evidence_paths') or obs.get('evidence'))
        check = review([facts])
        reasons = [r['kind'] for r in check['findings'] + check['pending_confirmation']]
        if not facts['evidence'] or actual is None or check['not_checked']:
            reasons.append('补取观察或判据')
        if not rule.get('basis') or 'expected' not in rule:
            reasons.append('独立复核业务预期')
        if obs.get('lead') or obs.get('blind_spot'):
            reasons.append('追查原始线索或盲区')
        if reasons:
            pool['tasks'].append(dict(id='review:'+oid, source='observation', disposition='review',
                case_id=obs.get('case_id'), reason=reasons, evidence=facts['evidence'],
                next_action='核实同一对象、入口与判据，必要时补登记关联场景'))
    if set(rules)-seen:
        raise ValueError('判据存在未绑定观察')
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
            task['recovery'] = classify_recovery(summary['outcomes'][task['id']])
    from collections import Counter
    counts = Counter(t['disposition'] for t in pool['tasks'])
    pool.update(counts=dict(counts), ready_count=counts['ready'], needs_reconcile=sorted(pending),
                round_id=summary['round_id'], retest_candidates=summary['retest_candidates'],
                observations_checked=len(seen), verdict_ceiling=summary['verdict_ceiling'])
    return pool


def main(argv=None):
    ap = argparse.ArgumentParser(description="统一测试任务池与候选去向检查（只读派生）")
    ap.add_argument("--cases", help="结构化用例 JSON")
    ap.add_argument("--exploration", help="exploration_state summarize 报告 JSON")
    ap.add_argument("--candidates", help="动态候选 JSON 数组")
    ap.add_argument("--authorizations", help="任务级授权 JSON")
    ap.add_argument("--check-only", action="store_true", help="只检查候选去向是否完整")
    ap.add_argument("--audit", action="store_true", help="对任务池跑闭环不变量检查（越权/重排/重放/阻塞冒充）")
    ap.add_argument('--ledger')
    ap.add_argument('--context')
    ap.add_argument('--collection')
    ap.add_argument('--rules')
    ap.add_argument("--out")
    args = ap.parse_args(argv)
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
        if args.ledger or args.context or args.collection or args.rules:
            if not (args.cases and args.context and args.ledger):
                ap.error('续测需同时提供 cases、context 和 ledger')
            observations = []
            if args.collection:
                with Path(args.collection).open(encoding='utf-8-sig') as stream:
                    observations = [json.loads(line) for line in stream if line.strip()]
            res = resume_pool(*inputs, args.ledger, _load(args.context), observations, _load(args.rules, {}))
        else:
            res = build_task_pool(*inputs)
        if args.audit:
            res = {"pool": res, "audit": audit_tasks(res.get("tasks"))}
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
