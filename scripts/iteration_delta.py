"""迭代增量与循环产物边界：只从执行台账派生，不读可编辑清单。

口径（S2/S3 修订版）：

- **本轮新增执行数**：`events.jsonl` 中 `seq` 大于水位线、`status ∈ {PASS, FAIL}`、
  `attempt_id` 未在历史出现、且执行签名 `(case_id, surf_id, adv_id)` 未在历史出现的
  FINISH 数；无 ADV 关联的执行按 `(case_id, surf_id)` 判重放（同面曾打过即重放，
  堵「摘掉 adv_id 重跑」绕过）。BLOCKED/NOT_RUN/SKIPPED 不计；只有 BEGIN 没有
  FINISH 的不在此计（属于 side_effect_pending 安全联锁）。
- **证据 sha256 只披露、不排除**：截图/带时间戳日志每轮哈希都不同，用它排除会把
  同一探针的重跑永远算新执行；用它计入又会把确定性响应（哈希稳定）误判成零增量。
  执行签名才是跨证据类型稳定的口径。
- **oracle_source=independent 单列披露**：`execution_ledger._attack_fields` 只校验
  「给了通道 + 有证据文件」，不能证明通道真的独立，因此不作为停机判据。
- **计划外风险面**：FINISH 的 `attack.surf_id` 不在 plan 的 surfaces 清单内时记
  `unregistered_expansion`，**照常计入执行增量**（与 attack_coverage「计划外计为产出」
  同口径），只标记不阻断、不丢弃。
- **计划外 ADV 披露**：`adv_id` 不在 plan 的 obligations 清单时记 `unknown_adv_ids`
  （照常计入增量，只标记不阻断）——堵「现造 ADV 号维持增量」的绕过；
  plan 无 obligations 字段时由 loop 侧记 `obligations_missing`，不得静默为零。
- **输入变体重打（第二阶段披露）**：同一执行签名（case×surf×adv）下换新输入重打
  （`actual_inputs` 规范哈希不同于该签名全部历史取值）记 `input_variant_retries`，
  **照常按重放处理、不计入 new_executions**——增量键保持 case_id×surf_id×adv_id
  不变（红线：actual_inputs 是自由结构，进增量键等于措辞刷增量；失败签名只作聚类，
  也不作增量键）。披露只让有界探索的变体产物可见，不改变任何停机判定。
- **循环产物**：只允许 raw 候选（现象/引用/证据/iteration_id），出现判定字段即视为
  该轮产物无效；禁用键集在采集阶段口径上补 accepted/accepted_by/triage_state。
"""
import hashlib
import json

import phase_gate as _PG

# 采集阶段禁判定口径的扩展：loop 候选同样不得携带裁决字段。
# `accepted` 不在 COLLECTION_FORBIDDEN_KEYS 里，单列补齐（否则方案 2.5 会漏检）。
LOOP_FORBIDDEN_KEYS = frozenset(_PG.COLLECTION_FORBIDDEN_KEYS) | {
    "accepted", "accepted_by", "triage_state"}
# 嵌套层与采集阶段同口径：HTTP status、查询结果集是可观测事实，不是裁决字段；
# 顶层仍用全量集合（顶层 status 冒充判定通道必须拦）。
LOOP_NESTED_FORBIDDEN_KEYS = frozenset(_PG.NESTED_JUDGEMENT_KEYS) | {
    "accepted", "accepted_by", "triage_state"}

EXECUTED_STATUSES = {"PASS", "FAIL"}


def input_digest(actual_inputs):
    """actual_inputs 的规范哈希（json sort_keys 后 sha256 前 16 位）。

    只用于「同签名下是否换过输入」的披露与去重——**不是增量键**，也不是失败签名；
    缺省/非数组返回 None（无法判定输入是否变化时不披露变体）。
    """
    if not isinstance(actual_inputs, list) or not actual_inputs:
        return None
    try:
        canonical = json.dumps(actual_inputs, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _seq(event, fallback):
    value = event.get("seq")
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def attempts(events):
    """attempt_id → 归一执行记录（仅 FINISH；BEGIN 提供 intended_action）。"""
    begins, records = {}, {}
    for index, event in enumerate(events or [], 1):
        if not isinstance(event, dict):
            continue
        attempt_id = event.get("attempt_id")
        if not isinstance(attempt_id, str) or not attempt_id:
            continue
        seq = _seq(event, index)
        if event.get("kind") == "BEGIN":
            begins[attempt_id] = {"case_id": event.get("case_id"),
                                  "intended_action": event.get("intended_action"),
                                  "seq": seq}
        elif event.get("kind") == "FINISH":
            begin = begins.get(attempt_id) or {}
            evidence = event.get("evidence") or []
            hashes = sorted({item.get("sha256") for item in evidence
                             if isinstance(item, dict)
                             and isinstance(item.get("sha256"), str)})
            records[attempt_id] = {
                "attempt_id": attempt_id,
                "case_id": event.get("case_id") or begin.get("case_id"),
                "intended_action": begin.get("intended_action"),
                "surf_id": event.get("surf_id"),
                "method": event.get("method"),
                "adv_id": event.get("adv_id"),
                "status": event.get("status"),
                "oracle_source": event.get("oracle_source"),
                "oracle_channel": event.get("oracle_channel"),
                "evidence_sha256": hashes,
                "input_digest": input_digest(event.get("actual_inputs")),
                "seq": seq,
            }
    return records


def signature(record):
    """执行签名：同一 case × 同一风险面 × 同一 ADV 义务只算一次执行。

    `intended_action` 不进签名——它是 BEGIN 时手填的自由文本，换个措辞就能把同一格
    包装成「新执行」，与反标签操纵的初衷冲突。动作文本仍原样留在台账与披露项里。
    `adv_id` 缺省时第三元为空串：同一面上换一个 ADV 义务（如上界→回收方向）是
    新执行，同一义务重跑才是重放；无 ADV 关联的执行之间的重放判定由 round_delta
    按 case×surf 兜底（见 prior_faces）。
    """
    return (record.get("case_id") or "", record.get("surf_id") or "",
            str(record.get("adv_id") or ""))


def plan_surface_ids(plan):
    """adversarial-plan 的 surfaces → 稳定 ID 集合；无 surfaces 字段返回 None。"""
    surfaces = (plan or {}).get("surfaces")
    if surfaces is None:
        return None
    if not isinstance(surfaces, list):
        raise ValueError("plan.surfaces 必须为数组")
    return {str(item.get("id")) for item in surfaces
            if isinstance(item, dict) and item.get("id")}


def plan_adv_ids(plan):
    """adversarial-plan 的 obligations → ADV ID 集合；无 obligations 字段返回 None。

    与 plan_surface_ids 同形：返回 None = 自扩边界检查对该维度静默关闭，
    调用方（loop）必须显式披露 obligations_missing，不得当作空集处理。
    """
    obligations = (plan or {}).get("obligations")
    if obligations is None:
        return None
    if not isinstance(obligations, list):
        raise ValueError("plan.obligations 必须为数组")
    return {str(item.get("id")) for item in obligations
            if isinstance(item, dict) and item.get("id")}


def round_delta(events, plan_surfaces=None, since_seq=0, plan_adv_ids=None):
    """按水位线统计一轮增量；不改输入、不读 exploration.json。"""
    since = int(since_seq or 0)
    records = attempts(events)
    prior = [record for record in records.values() if record["seq"] <= since]
    # attempt_id 去重与 seq 水位线保持原义；只有 PASS/FAIL 是有效完成记录，
    # 才能形成重放签名、case×surf 历史、证据复用与输入变体基线。
    prior_ids = {record["attempt_id"] for record in prior}
    completed_prior = [record for record in prior
                       if record["status"] in EXECUTED_STATUSES]
    prior_signatures = {signature(record) for record in completed_prior}
    # 无 ADV 关联的执行按 case×surf 判重放：同面曾打过（无论带不带 ADV），
    # 再补一条不带 adv_id 的执行不构成新签名——堵「摘掉 adv_id 重跑」绕过。
    prior_faces = {(record["case_id"], record["surf_id"])
                   for record in completed_prior}
    prior_evidence = {digest for record in completed_prior
                      for digest in record["evidence_sha256"]}

    # 同一签名在本轮内也只算一次：两条同签名的 FINISH 是重放，
    # 不能因为其中一条的截图哈希不同就变成两次「新增」。
    new, replays = [], []
    seen_signatures = set(prior_signatures)
    seen_faces = set(prior_faces)
    # 签名 → 已出现过的输入哈希集（历史 + 本轮）：判定「同签名换新输入重打」用。
    signature_inputs = {}
    for record in completed_prior:
        if record["input_digest"]:
            signature_inputs.setdefault(signature(record), set()).add(record["input_digest"])
    variant_retries = []
    for record in sorted(records.values(), key=lambda row: row["seq"]):
        if record["seq"] <= since or record["attempt_id"] in prior_ids:
            continue
        if record["status"] not in EXECUTED_STATUSES:
            continue
        token = signature(record)
        face = (record["case_id"], record["surf_id"])
        if token in seen_signatures or (not token[2] and face in seen_faces):
            replays.append(record)
            # 输入变体重打：签名已见过，但输入组合（规范哈希）是该签名下没打过的。
            # 照常按重放处理（增量键不变），只披露。
            digest = record["input_digest"]
            if digest and digest not in signature_inputs.get(token, set()):
                signature_inputs.setdefault(token, set()).add(digest)
                variant_retries.append(record)
            continue
        seen_signatures.add(token)
        seen_faces.add(face)
        if record["input_digest"]:
            signature_inputs.setdefault(token, set()).add(record["input_digest"])
        new.append(record)

    # 披露项：证据哈希全部在历史出现过的新执行（重跑同一探针），不据此排除。
    evidence_reused = sum(
        1 for record in new
        if record["evidence_sha256"]
        and not (set(record["evidence_sha256"]) - prior_evidence))
    independent = [record for record in new
                   if record.get("oracle_source") == "independent"
                   and record.get("oracle_channel")
                   and record["evidence_sha256"]]
    unregistered = []
    if plan_surfaces is not None:
        allowed = {str(surface) for surface in plan_surfaces}
        unregistered = [record["attempt_id"] for record in new
                        if record.get("surf_id")
                        and str(record["surf_id"]) not in allowed]
    # 计划外 ADV：现造 ADV 号能维持增量、让 increment_zero 永不触发——
    # 与 unregistered_expansion 同口径，照常计入增量、只披露不阻断。
    unknown_advs = []
    if plan_adv_ids is not None:
        allowed_advs = {str(adv) for adv in plan_adv_ids}
        unknown_advs = sorted({str(record["adv_id"]) for record in new
                               if record.get("adv_id")
                               and str(record["adv_id"]) not in allowed_advs})
    blocked = [record for record in records.values()
               if record["seq"] > since and record["status"] == "BLOCKED"]
    through = max([_seq(event, index) for index, event in enumerate(events or [], 1)]
                  or [since])
    # 检出披露（G-C）：终极目标是发现 bug，每轮新增 FAIL 数必须可见；
    # 纯披露、不作门禁与停机判据。
    fails = [record for record in new if record["status"] == "FAIL"]
    new_case_ids = sorted({str(record["case_id"]) for record in new
                           if record.get("case_id")})
    new_surf_ids = sorted({str(record["surf_id"]) for record in new
                           if record.get("surf_id")})
    method_counts = {}
    for record in new:
        method = str(record.get("method") or "unspecified")
        method_counts[method] = method_counts.get(method, 0) + 1
    return {
        "since_seq": since,
        "through_seq": through,
        "new_executions": len(new),
        "new_attempt_ids": [record["attempt_id"] for record in new],
        "new_fail_count": len(fails),
        "fail_attempt_ids": [record["attempt_id"] for record in fails],
        # 输入变体重打（第二阶段披露）：不计增量、不进停机，只让探索变体可见。
        "input_variant_retries": len(variant_retries),
        "input_variant_attempt_ids": [record["attempt_id"] for record in variant_retries],
        "oracle_executions": len(independent),
        "oracle_attempt_ids": [record["attempt_id"] for record in independent],
        "evidence_reused": evidence_reused,
        "replay_not_counted": len(replays),
        "blocked_not_counted": len(blocked),
        "unregistered_expansion": unregistered,
        "unknown_adv_ids": unknown_advs,
        # 覆盖扩张披露（不作门禁）：只有执行数没有「新增了哪些格」时，
        # 无法回答循环到底扩大了覆盖还是只在原地重跑。
        "new_case_ids": new_case_ids,
        "new_surf_ids": new_surf_ids,
        "method_counts": method_counts,
    }


DIGEST_SCHEMA = "decision-digest/1"
# 低收益方向切换提示（业务方向提示，不是固定强制清单）。
SWITCH_DIRECTIONS = ("当前页面 → 关联页面", "正常操作 → 状态变化", "当前对象 → 关联对象",
                     "单字段 → 字段组合", "新数据 → 历史数据", "即时显示 → 持久化结果",
                     "当前结论 → 独立反向质疑")


def decision_digest(report=None, queue=None, delta=None, budget=None, context=None):
    """面向模型决策的紧凑摘要：只给稳定事实计数、本批新增、异常与未决编号及回查方式。

    不重复回传全部用例、历史台账与参考资料；所有异常/阻塞/未决候选保留可追溯编号，
    不以数字掩盖对象；原始事实仍存于上游产物，按编号回查。
    """
    report = report if isinstance(report, dict) else {}
    queue = queue if isinstance(queue, dict) else {}
    delta = delta if isinstance(delta, dict) else {}
    budget = budget if isinstance(budget, dict) else {}
    context = context if isinstance(context, dict) else {}
    items = [row for row in (report.get("items") or []) if isinstance(row, dict)]
    counts = {}
    for row in items:
        status = str(row.get("status") or "NOT_RUN")
        counts[status] = counts.get(status, 0) + 1
    anomalies = []
    for row in items:
        anomaly = row.get("anomaly") or row.get("observed_anomaly") or row.get("unverified_anomaly")
        if anomaly or row.get("status") == "BLOCKED":
            anomalies.append({"id": row.get("id"), "status": row.get("status"),
                              "anomaly": anomaly or None,
                              "reason": row.get("blocked_reason") or "已观察异常/阻塞未结案"})
    for obs in report.get("observations") or []:
        if isinstance(obs, dict) and (obs.get("anomaly") or obs.get("unverified_anomaly")) \
                and not any(a["id"] == obs.get("id") for a in anomalies):
            anomalies.append({"id": obs.get("id"), "status": obs.get("status"),
                              "anomaly": obs.get("anomaly") or obs.get("unverified_anomaly"),
                              "reason": "已观察异常未结案"})
    decisions = []
    for ident in queue.get("blocked_ids") or []:
        decisions.append({"id": ident, "reason": "阻塞或未执行，需判断恢复/替代/披露"})
    for ident in report.get("needs_reconcile") or []:
        decisions.append({"id": ident, "reason": "写入结果未知，先核对状态"})
    for ident in report.get("repair_needed") or report.get("review_ids") or []:
        decisions.append({"id": ident, "reason": "待复核线索"})
    if queue.get("unprocessed_candidates"):
        decisions.append({"id": None, "reason": f"仍有 {queue['unprocessed_candidates']} 条候选未处置去向"})
    ctx = report.get("context") if isinstance(report.get("context"), dict) else {}
    return {
        "schema": DIGEST_SCHEMA,
        "task_goal": context.get("goal") or report.get("goal") or report.get("requirement")
                     or ctx.get("requirement") or ctx.get("goal"),
        "current_object": context.get("object") or report.get("object") or ctx.get("object"),
        "role_environment": {
            "role": context.get("role") or ctx.get("role"),
            "environment": context.get("environment") or ctx.get("environment"),
        },
        "confirmed_stable_facts": {"items_total": len(items), "by_status": counts},
        "new_facts": {
            "new_executions": delta.get("new_executions"),
            "new_fail_count": delta.get("new_fail_count"),
            "fail_attempt_ids": list(delta.get("fail_attempt_ids") or []),
            "new_case_ids": list(delta.get("new_case_ids") or []),
            "new_surf_ids": list(delta.get("new_surf_ids") or []),
            "oracle_executions": delta.get("oracle_executions"),
            "replay_not_counted": delta.get("replay_not_counted"),
            "blocked_not_counted": delta.get("blocked_not_counted"),
            "input_variant_retries": delta.get("input_variant_retries"),
        },
        "changed_business_state": list(context.get("changed_states") or report.get("changed_states") or []),
        "unconfirmed_anomalies": anomalies,
        "new_business_entries": list(delta.get("unregistered_expansion") or context.get("new_entries") or []),
        "unfinished_obligations": list(report.get("unfinished_obligations") or context.get("unfinished_obligations")
                                       or queue.get("ready_ids") or []),
        "needs_model_decision": decisions,
        "budget": {"declared": budget.get("declared"), "exhausted": budget.get("exhausted")},
        "evidence_lookup": {
            "items": "按 item id 从 exploration_state summarize 报告/清单回查原始观察",
            "events": "按 attempt_id 从 events.jsonl 回查 BEGIN/FINISH 与证据路径",
            "paths": context.get("evidence_refs") or {},
        },
        "note": ("摘要只压缩传输，不替代原始事实；所有异常、阻塞与未决候选保留编号，"
                 "模型只补充必要业务判断，不重写完整过程。"),
    }


def scan_loop_products(records):
    """循环产物合规检查：顶层与任意嵌套层出现判定字段即违规（含 accepted）。"""
    violations = []
    for index, record in enumerate(records or []):
        if not isinstance(record, dict):
            violations.append({"index": index, "code": "not_object",
                               "message": "循环候选必须是对象"})
            continue
        ident = record.get("id") or f"#{index}"
        stack, seen = [(record, "")], set()
        while stack:
            current, path = stack.pop()
            if not isinstance(current, (dict, list)):
                continue
            if id(current) in seen:
                continue
            seen.add(id(current))
            if isinstance(current, dict):
                forbidden = LOOP_FORBIDDEN_KEYS if not path else LOOP_NESTED_FORBIDDEN_KEYS
                for key, value in current.items():
                    child = f"{path}.{key}" if path else str(key)
                    if str(key).lower() in forbidden:
                        violations.append({
                            "index": index, "id": ident, "code": "judgement_key",
                            "key": child,
                            "message": f"循环产物不得包含判定字段 {child}；"
                                       "循环内只记现象、引用与证据，判定属裁决阶段"})
                    stack.append((value, child))
            else:
                for position, item in enumerate(current):
                    stack.append((item, f"{path}[{position}]"))
    return violations
