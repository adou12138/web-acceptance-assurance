#!/usr/bin/env python3
"""阶段 4：前置数据处置与阻塞恢复判定（只读派生，不执行页面操作、不签发授权）。

原则：
- 先看已有数据是否足够（有证据才算满足），再在授权范围内准备隔离数据或使用等价对象；
- 恢复必须有“阻塞之后”的新状态证据，且副作用已核对；恢复后只是重新排队，`auto_pass` 恒为 False；
- 局部阻塞只影响自身任务，不拖停其他独立任务；无法安全恢复时给出明确限制。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_pool  # noqa: E402

SCHEMA = "blockage-recovery/1"
TOOL_VERSION = "1.1"
PREP_DECISIONS = ("satisfied", "use_existing_isolated", "equivalent_object", "prepare_in_scope",
                  "reorder", "approval_required", "blocked")


def _text(value):
    return str(value).strip() if value is not None else ""


def _paths_ok(paths):
    for value in paths or []:
        if not Path(str(value)).is_file():
            return False, f"证据文件不存在：{value}"
    return True, None


def assess_preparations(preconditions, policy, inventory=None):
    """逐个判断前置条件/测试数据的处置方式；返回计划与限制，不冒充已满足。"""
    if not isinstance(preconditions, list):
        raise ValueError("preconditions 必须是数组")
    policy = policy if isinstance(policy, dict) else {}
    inventory = inventory if isinstance(inventory, dict) else {}
    items, limitations = [], []
    for i, row in enumerate(preconditions):
        if not isinstance(row, dict):
            raise ValueError(f"preconditions[{i}] 必须是对象")
        ident = _text(row.get("id")) or f"PRE-{i + 1:02d}"
        need, obj = _text(row.get("need")), _text(row.get("object"))
        if not need:
            raise ValueError(f"前置条件 {ident} 缺少 need 描述")
        item = {"id": ident, "need": need, "object": obj or None}
        evidence = row.get("evidence")
        if row.get("satisfied") is True:
            if not _text(evidence):
                items.append({**item, "decision": "blocked", "reason": "声称已满足但没有证据，不算满足",
                              "evidence_required": ["读取当前状态的证据"]})
            else:
                items.append({**item, "decision": "satisfied", "reason": "已有数据满足且附证据",
                              "evidence_required": []})
            continue
        if row.get("isolated_available") is True or inventory.get(ident) == "isolated":
            items.append({**item, "decision": "use_existing_isolated",
                          "reason": "已有隔离对象可用（使用前需读回确认仍为隔离数据）",
                          "evidence_required": ["隔离对象当前状态的读回证据"]})
            continue
        equivalent = row.get("equivalent")
        if isinstance(equivalent, dict) and _text(equivalent.get("object")):
            if _text(equivalent.get("equivalence_basis")) and equivalent.get("confirmed") is True:
                items.append({**item, "decision": "equivalent_object",
                              "reason": f"使用等价对象 {_text(equivalent.get('object'))}：{_text(equivalent.get('equivalence_basis'))}",
                              "evidence_required": ["等价性已确认的依据", "等价对象当前状态读回证据"]})
            else:
                items.append({**item, "decision": "approval_required",
                              "reason": "等价对象未确认等价性依据，不能当作同一业务对象",
                              "evidence_required": ["等价性依据与确认"]})
            continue
        prepare = _text(row.get("prepare")) or (_text(row.get("prepare_action")))
        if prepare or row.get("needs_prepare") is True:
            action = prepare or "准备测试数据"
            operation = {"object": obj, "action": action, "requires_write": True, "recoverable": True,
                         "environment": _text(row.get("environment")) or _text(policy.get("environment")),
                         "role": _text(row.get("role")) or _text(policy.get("role"))}
            auth = task_pool.classify_authorization(operation, policy)
            if auth["decision"] == "allowed":
                items.append({**item, "decision": "prepare_in_scope", "reason": f"授权范围内准备：{auth['reason']}",
                              "authorization": auth,
                              "evidence_required": ["准备后的读回证据", "清理/恢复完成证据"]})
            else:
                items.append({**item, "decision": "approval_required", "reason": f"准备数据未获授权：{auth['reason']}",
                              "authorization": auth, "evidence_required": ["数据准备授权"]})
            continue
        if _text(row.get("depends_on_task")):
            items.append({**item, "decision": "reorder",
                          "reason": f"依赖 {_text(row.get('depends_on_task'))} 完成后重排本任务",
                          "evidence_required": ["前置任务完成结果"]})
            continue
        items.append({**item, "decision": "blocked",
                      "reason": _text(row.get("blocked_reason")) or "无可用数据、无等价对象、也不在授权内可准备",
                      "evidence_required": ["外部数据或授权"]})
    counts = {d: sum(1 for it in items if it["decision"] == d) for d in PREP_DECISIONS}
    limitations = [f"{it['id']}：{it['reason']}" for it in items if it["decision"] in ("blocked", "approval_required")]
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "items": items, "counts": counts,
            "ready": all(it["decision"] == "satisfied" for it in items) if items else True,
            "requires_action": [it["id"] for it in items if it["decision"] in
                                ("use_existing_isolated", "equivalent_object", "prepare_in_scope", "reorder")],
            "blocked": bool([it for it in items if it["decision"] in ("blocked", "approval_required")]),
            "limitations": limitations, "local_block_only": True,
            "note": "局部阻塞只影响本任务；其他独立任务继续，不把局部缺数据当整体阻塞。"}


def _parse_time(value, label):
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ValueError(f"{label} 不是合法 ISO 时间：{value!r}")


def verify_recovery(block, new_evidence, policy=None):
    """恢复条件必须由“阻塞之后”的新状态证据证明；恢复只重排，不判通过。"""
    if not isinstance(block, dict):
        raise ValueError("block 必须是对象")
    task_id = _text(block.get("task_id"))
    if not task_id:
        raise ValueError("block 缺少 task_id")
    conditions = block.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        raise ValueError("block.conditions 必须是非空数组")
    evidence = new_evidence if isinstance(new_evidence, dict) else {}
    blocked_at = _parse_time(block.get("blocked_at"), "blocked_at")
    observed_at = _parse_time(evidence.get("observed_at"), "observed_at")
    problems = []
    if observed_at <= blocked_at:
        problems.append({"kind": "stale_evidence", "detail": "恢复证据不晚于阻塞时间，不是新状态证据"})
    items = {(_text(i.get("condition_id"))): i for i in (evidence.get("items") or []) if isinstance(i, dict)}
    block_object = _text(block.get("object_id") or block.get("object"))
    evidence_object = _text(evidence.get("object_id") or evidence.get("object"))
    missing = []
    for i, cond in enumerate(conditions):
        cid = _text(cond.get("id") if isinstance(cond, dict) else cond) or f"COND-{i + 1:02d}"
        item = items.get(cid)
        if not item:
            missing.append(cid)
            continue
        expected = cond.get("expected") if isinstance(cond, dict) else None
        if not _text(expected) or item.get("observed") != expected or item.get("met") is False:
            problems.append({"kind": "condition_not_met", "condition_id": cid,
                             "detail": "恢复条件须预先声明 expected，且与新 observed 一致"})
        expected_object = _text(cond.get("object_id") or cond.get("object")) if isinstance(cond, dict) else ""
        expected_object = expected_object or block_object
        item_object = _text(item.get("object_id") or item.get("object"))
        if evidence_object and item_object and evidence_object != item_object:
            problems.append({"kind": "object_mismatch", "condition_id": cid,
                             "detail": f"证据顶层对象 {evidence_object!r} 与条件项对象 "
                                       f"{item_object!r} 不一致，不能确认同一对象"})
        observed_object = item_object or evidence_object
        if expected_object:
            if not observed_object:
                problems.append({"kind": "object_unverified", "condition_id": cid,
                                 "detail": "阻塞对象已声明，但恢复证据未声明观察对象，不能确认是否同一对象"})
            elif observed_object != expected_object:
                problems.append({"kind": "object_mismatch", "condition_id": cid,
                                 "detail": f"恢复证据对象 {observed_object!r} 与阻塞对象 "
                                           f"{expected_object!r} 不一致，不能恢复原任务"})
        if not _text(item.get("observed")) or not _text(item.get("evidence")):
            problems.append({"kind": "evidence_incomplete", "condition_id": cid,
                             "detail": "恢复证据需要观察到的状态与证据两项"})
        ok, why = _paths_ok(item.get("evidence_paths"))
        if not ok:
            problems.append({"kind": "evidence_missing_file", "condition_id": cid, "detail": why})
    if missing:
        problems.append({"kind": "condition_unverified", "detail": f"恢复条件缺少新证据：{missing}"})
    if block.get("side_effect_pending") is not False:
        problems.append({"kind": "side_effect_pending",
                         "detail": "上次操作副作用未核对，不能恢复执行"})
    if policy is not None and isinstance(block.get("operation"), dict):
        auth = task_pool.classify_authorization(block["operation"], policy)
        if auth["decision"] != "allowed":
            problems.append({"kind": "authorization_not_effective", "detail": auth["reason"]})
    recovered = not problems
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "task_id": task_id,
            "recovered": recovered, "requeue": recovered, "auto_pass": False,
            "problems": problems,
            "reason": "恢复条件已由新证据验证，重新进入待办（不等于通过，需实际补测）" if recovered
                      else "恢复条件未验证通过，保持阻塞",
            "note": "恢复后任务回到队列重新执行并采集证据；不得据恢复条件满足直接写通过。"}


def new_linked_attempt(workspace, design, context, block, new_evidence, attempt_id,
                       case_id, intended_action, policy=None):
    """恢复条件经新证据验证通过后，才追加一条关联新尝试（不覆盖旧尝试/旧事件）。

    verify_recovery 不通过时直接拒绝；BEGIN 写入 resumed_from=<被阻塞任务/尝试>，
    仍只是待执行，不写 PASS。若旧尝试未收尾，execution_ledger.begin 自身会拒绝，
    必须先经独立读回收尾。
    """
    res = verify_recovery(block, new_evidence, policy)
    if not res.get("recovered"):
        raise ValueError("阻塞恢复条件未满足，拒绝新建尝试：" + "；".join(
            str(p.get("detail") or p.get("kind")) for p in res.get("problems") or []))
    import execution_ledger as el
    ref = str(block.get("attempt_id") or block.get("task_id") or "").strip()
    if not ref:
        raise ValueError("block 缺少可关联的 task_id/attempt_id")
    event = el.begin(workspace, design, context, attempt_id, case_id, intended_action,
                     resumed_from=ref)
    return {"verification": res, "event": event, "resumed_from": ref, "auto_pass": False}


def recovery_condition(block, new_evidence, policy=None):
    """产出 task_pool 可消费的恢复条件载荷：仅把原任务重新排队，不写通过。"""
    res = verify_recovery(block, new_evidence, policy)
    conditions = [str(c.get("condition") if isinstance(c, dict) else c)
                  for c in block.get("conditions") or []]
    rows = [i for i in (new_evidence or {}).get("items") or [] if isinstance(i, dict)]
    evidence_text = "；".join(f"{_text(i.get('condition_id'))}:{_text(i.get('observed'))}" for i in rows) or None
    return {"recovered": res["recovered"], "auto_pass": False, "problems": res["problems"],
            "recovery_condition": {"condition": "；".join(conditions), "verified": res["recovered"],
                                   "evidence": evidence_text,
                                   "observed_at": (new_evidence or {}).get("observed_at")
                                   if isinstance(new_evidence, dict) else None,
                                   "object": (_text(block.get("object_id") or block.get("object"))
                                              or None)},
            "note": "verified=true 只表示可重新排队；任务仍需实际执行并回写证据。"}


def cleanup_check(items):
    """清理/恢复必须逐项有证据；缺证据的项列为限制，不默认为已清理。"""
    if not isinstance(items, list):
        raise ValueError("清理清单必须是数组")
    rows, limitations = [], []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"清理项[{i}] 必须是对象")
        what = _text(item.get("what"))
        if not what:
            raise ValueError(f"清理项[{i}] 缺少 what")
        evidence = item.get("restore_evidence")
        ok, why = _paths_ok(item.get("evidence_paths"))
        has_evidence = bool(_text(evidence)) and ok
        verified = item.get("verified") is True and has_evidence
        row = {"what": what, "restore_expected": _text(item.get("restore_expected")) or None,
               "restore_evidence": _text(evidence) or None, "verified": verified}
        rows.append(row)
        if not verified:
            limitations.append(f"{what}：{why or '缺少恢复证据或未核实，不能认定已恢复'}")
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "items": rows,
            "complete": all(r["verified"] for r in rows) if rows else True,
            "limitations": limitations,
            "note": "清理完成需要每项恢复证据；无法验证时如实报告限制，不写“已清理”。"}


def assess_reuse(objects, context=None, flags=None):
    """判断已有隔离测试对象/数据能否复用；任一必需事实未知或已变化即不可复用。"""
    from efficiency_policy import is_enabled
    if not isinstance(objects, list):
        raise ValueError("objects 必须是数组")
    context = context if isinstance(context, dict) else {}
    purpose = _text(context.get("purpose")) or "normal"
    blocked_purposes = {"first_operation", "clean_state", "history_compat",
                        "independent_control", "initial_state"}
    rows, reusable_ids, rejected_ids = [], [], []
    if not is_enabled(flags, "verified_state_reuse"):
        for i, obj in enumerate(objects):
            if not isinstance(obj, dict):
                raise ValueError(f"objects[{i}] 必须是对象")
            ident = _text(obj.get("id")) or f"REUSE-{i + 1:02d}"
            rows.append({"id": ident, "reusable": False,
                         "reasons": ["verified_state_reuse 未启用：回退为每次重新准备并核对测试数据"],
                         "cleanup_responsibility": obj.get("cleanup_responsibility")})
            rejected_ids.append(ident)
        return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "purpose": purpose, "enabled": False,
                "objects": rows, "reusable_ids": [], "rejected_ids": rejected_ids,
                "counts": {"reusable": 0, "rejected": len(rows)},
                "fallback": "每次重新准备并核对测试数据",
                "note": "优化关闭时按回退行为处理，不复用任何既有对象，也不影响其他能力。"}
    name_counts = {}
    for row in objects:
        if isinstance(row, dict) and _text(row.get("object")):
            name = _text(row.get("object"))
            name_counts[name] = name_counts.get(name, 0) + 1
    current_object_id = (_text(context.get("object_id")) or _text(context.get("target_object_id"))
                         or _text(context.get("expected_object_id")))
    for i, obj in enumerate(objects):
        if not isinstance(obj, dict):
            raise ValueError(f"objects[{i}] 必须是对象")
        ident = _text(obj.get("id")) or f"REUSE-{i + 1:02d}"
        reasons = []
        if purpose in blocked_purposes:
            reasons.append(f"目标用途 {purpose} 要求未使用过的初始状态，禁止复用既有对象")
        for field in ("environment", "object", "account", "role", "state", "prepared_source",
                      "last_verified", "scope", "cleanup_responsibility"):
            if not _text(obj.get(field)):
                reasons.append(f"缺少必需事实：{field}")
        for field in ("environment", "account", "role"):
            if _text(context.get(field)) and _text(obj.get(field)) and _text(context.get(field)) != _text(obj.get(field)):
                reasons.append(f"{field} 已变化（对象 {obj.get(field)}，当前 {context.get(field)}）")
        if current_object_id and current_object_id != ident:
            reasons.append(f"对象标识不一致（快照 {ident}，当前 {current_object_id}），不能按名称复用")
        name = _text(obj.get("object"))
        if name and name_counts.get(name, 0) > 1 and not current_object_id:
            reasons.append("存在同名不同标识对象，缺少当前对象 ID，不能按名称复用")
        if _text(context.get("object")) and name and _text(context.get("object")) != name:
            reasons.append(f"业务对象不一致（快照 {name}，当前 {context.get('object')}）")
        live_state = (_text(context.get("current_state")) or _text(context.get("live_state"))
                      or _text(context.get("state")))
        if live_state and _text(obj.get("state")) and live_state != _text(obj.get("state")):
            reasons.append(f"业务状态已变化（快照 {obj.get('state')}，当前 {live_state}）")
        for context_key, object_key, label in (("tenant", "tenant", "租户归属"),
                                                ("application_version", "application_version", "版本")):
            expected = _text(context.get(context_key))
            if expected and (_text(obj.get(object_key)) != expected):
                reasons.append(f"{label}不一致或缺失（对象 {obj.get(object_key)}，当前 {expected}）")
        if context.get("precondition_satisfied") is False or context.get("precondition_ok") is False:
            reasons.append("前置条件未满足，不能复用既有对象")
        state = _text(obj.get("state")).lower()
        if state in ("unknown", "pending", "unverified", "不确定", "待核对", "待确认"):
            reasons.append("当前业务状态未知，不能当作可复用")
        if "affected_by_ops" not in obj:
            reasons.append("缺少必需事实：affected_by_ops（未声明是否受其他操作影响）")
        elif obj.get("affected_by_ops"):
            reasons.append(f"已受到其他操作影响：{obj.get('affected_by_ops')}")
        if obj.get("side_effect_pending") is not False:
            reasons.append("存在未核实副作用，不能复用")
        if obj.get("authorization_changed") is True or obj.get("authorization_valid") is False:
            reasons.append("相关授权已改变或失效")
        if _text(obj.get("invalidated_at")) and _text(obj.get("last_verified")) \
                and _text(obj.get("invalidated_at")) > _text(obj.get("last_verified")):
            reasons.append("对象在最近一次真实核对之后已被标记失效")
        if not isinstance(obj.get("last_verified_evidence"), str) or not obj.get("last_verified_evidence").strip():
            reasons.append("缺少最近一次真实核对的证据")
        row = {"id": ident, "reusable": not reasons, "reasons": reasons,
               "cleanup_responsibility": obj.get("cleanup_responsibility")}
        rows.append(row)
        (reusable_ids if row["reusable"] else rejected_ids).append(ident)
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "purpose": purpose, "enabled": True,
            "objects": rows, "reusable_ids": reusable_ids, "rejected_ids": rejected_ids,
            "counts": {"reusable": len(reusable_ids), "rejected": len(rejected_ids)},
            "note": ("复用只减少重复准备；首次操作、干净初始状态、历史兼容与独立对照不得复用。"
                     "对象状态、账号角色、授权、副作用任一变化或未知即失效。")}


def main(argv=None):
    ap = argparse.ArgumentParser(description="阶段 4 前置数据处置与阻塞恢复判定")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("prepare")
    a.add_argument("--preconditions", required=True)
    a.add_argument("--policy", required=True)
    a.add_argument("--inventory")
    a.add_argument("--out")
    b = sub.add_parser("recover")
    b.add_argument("--block", required=True)
    b.add_argument("--evidence", required=True)
    b.add_argument("--policy")
    b.add_argument("--out")
    c = sub.add_parser("cleanup")
    c.add_argument("--items", required=True)
    c.add_argument("--out")
    d = sub.add_parser("reuse")
    d.add_argument("--objects", required=True)
    d.add_argument("--context")
    d.add_argument("--feature-flags", dest="feature_flags")
    d.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        load = lambda p: json.loads(Path(p).read_text(encoding="utf-8-sig")) if p else None
        if args.cmd == "prepare":
            res = assess_preparations(load(args.preconditions), load(args.policy), load(args.inventory))
        elif args.cmd == "recover":
            res = verify_recovery(load(args.block), load(args.evidence), load(args.policy))
        elif args.cmd == "cleanup":
            res = cleanup_check(load(args.items))
        elif args.cmd == "reuse":
            flags = None
            if args.feature_flags:
                fp = Path(args.feature_flags)
                flags = json.loads(fp.read_text(encoding="utf-8-sig") if fp.is_file()
                                   else args.feature_flags)
            res = assess_reuse(load(args.objects), load(args.context), flags)
        else:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if getattr(args, "out", None):
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
