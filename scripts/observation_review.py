#!/usr/bin/env python3
"""从实际观察出发的多来源对照检查（需求预期、参考功能、页面与页面、操作前后、保存与读取）。

只产出线索：有明确判据的差异标记为待复核候选；无依据只登记待确认，不编造缺陷。
不是缺陷判定器，也不替代人工/证据复核。
"""
from __future__ import annotations
import argparse
import difflib
import hashlib
import json
import sys
from pathlib import Path

SCHEMA = "observation-review/1"
TOOL_VERSION = "1.0"


def _similar(a, b):
    return difflib.SequenceMatcher(None, str(a), str(b)).ratio()


_SIDE_META_KEYS = {"value", "object_id", "object_name", "record_id", "answer_id",
                   "version", "layer", "evidence", "source"}


def _side_value_and_meta(side):
    """拆出取值与绑定元数据；仅包装字典才拆，普通字典值原样比较。"""
    if isinstance(side, dict) and "value" in side and set(side) <= _SIDE_META_KEYS:
        meta = {k: side[k] for k in _SIDE_META_KEYS - {"value"} if k in side}
        return side.get("value"), meta
    return side, {}


def _binding_problem(left_meta, right_meta, cross_layer=False):
    """同对象/同版本/同记录绑定核对；不一致只标未检查，不拿错配对照判缺陷。"""
    for key, label in (("object_id", "对象 ID"), ("record_id", "记录 ID"),
                       ("answer_id", "答卷 ID")):
        a, b = left_meta.get(key), right_meta.get(key)
        if a is not None and b is not None and str(a) != str(b):
            same_name = (left_meta.get("object_name") and right_meta.get("object_name")
                         and str(left_meta["object_name"]) == str(right_meta["object_name"]))
            return (f"{label}不一致：{a!r} ≠ {b!r}，不能作为同一对象的有效对照"
                    + ("（同名重建不能复用已删除对象身份）" if same_name else ""))
    va, vb = left_meta.get("version"), right_meta.get("version")
    if va is not None and vb is not None and str(va) != str(vb):
        return f"版本不一致：{va!r} ≠ {vb!r}，不能作为同版本对照"
    la, lb = left_meta.get("layer"), right_meta.get("layer")
    if la is not None and lb is not None and str(la) != str(lb) and not cross_layer:
        return (f"观察层不同（{la} ≠ {lb}）：不能直接作为同层一致性判据，"
                "未观察层不可据此推断")
    return None


RULE_COUNTER_CHECKS = {
    "rule_not_explicitly_applicable": "核对规则原文的适用对象、版本与场景，写明适用依据；未明确适用不得升级",
    "rule_not_applicable": "规则明确不适用当前对象/场景，停止按该规则升级并换适用规则或只记观察",
    "rule_text_missing": "补齐规则原文与条款位置，禁止用测试者推断冒称明确规则",
    "rule_source_missing": "补齐规则来源与版本；无来源的预期只能作为假设继续取证",
    "rule_ambiguous": "列出全部歧义解释并回查需求/契约原文或取得需求方澄清；未消歧前不得升级",
    "rule_conflict": "核对冲突规则的来源、生效版本与优先级，解释为何适用当前规则；未解决不得升级",
    "rule_expected_missing": "给出由适用规则推导的可比较预期值/条件，并写明推导依据",
    "rule_scope_missing": "补齐规则适用范围（对象/字段/版本等），确保与读回同范围",
    "readback_scope_missing": "补齐独立读回的对象/字段/版本范围，确保与规则同范围",
    "scope_mismatch": "在同一对象、字段、版本范围重新独立读回；跨对象/跨版本/跨字段对照不得裁决",
    "readback_value_missing": "补取同范围独立读回值并附原始证据",
    "readback_not_independent": "换独立通道（独立 API/重开会话/独立页面读回）取同范围值，不能拿被测对象自述当独立读回",
    "readback_evidence_missing": "补齐独立读回的原始证据路径/标识，确保可回链核对",
    "readback_conflict": "核查读回通道间冲突，排除缓存、旧版本、旧操作残留、错对象后再裁决",
}


def adjudicate_rule_readback(packet):
    """明确适用规则 vs 同范围独立读回的确定性裁决。

    只有规则明确适用、无歧义、无冲突、有可比较预期，且读回独立/同范围/有证据时，双方矛盾才
    裁决为 confirmed_conflict（upgraded=True）。任一条件不足或存在歧义/冲突时返回
    pending_counter_evidence，列出缺口与反证/澄清动作，不盲目升级。
    """
    if not isinstance(packet, dict):
        raise ValueError("rule/readback packet 必须是对象")
    rule = packet.get("rule") if isinstance(packet.get("rule"), dict) else {}
    readback = packet.get("readback") if isinstance(packet.get("readback"), dict) else {}
    gaps = []

    def gap(code):
        if code not in gaps:
            gaps.append(code)

    applicable = rule.get("applicable")
    if applicable is False:
        gap("rule_not_applicable")
    elif applicable is not True:
        gap("rule_not_explicitly_applicable")
    if not str(rule.get("text") or "").strip():
        gap("rule_text_missing")
    if not str(rule.get("source") or "").strip():
        gap("rule_source_missing")
    interpretations = rule.get("interpretations")
    if rule.get("ambiguous") is True or (isinstance(interpretations, list) and len(interpretations) > 1):
        gap("rule_ambiguous")
    conflicts = rule.get("conflicting_rules") or rule.get("conflicts") or packet.get("conflicting_rules")
    if conflicts:
        gap("rule_conflict")
    expected = rule.get("expected", rule.get("expected_value"))
    if expected is None or (isinstance(expected, str) and not expected.strip()):
        gap("rule_expected_missing")

    rule_scope = rule.get("scope") if isinstance(rule.get("scope"), dict) else {}
    readback_scope = readback.get("scope") if isinstance(readback.get("scope"), dict) else {}
    if not rule_scope:
        gap("rule_scope_missing")
    if not readback_scope:
        gap("readback_scope_missing")
    if rule_scope and readback_scope:
        keys = set(rule_scope) | set(readback_scope)
        for key in sorted(keys):
            if key not in rule_scope or key not in readback_scope or str(rule_scope.get(key)) != str(readback_scope.get(key)):
                gap("scope_mismatch")
                break

    value = readback.get("value")
    if value is None or (isinstance(value, str) and not value.strip()):
        gap("readback_value_missing")
    source_text = str(readback.get("source") or "").strip()
    independent = readback.get("independent")
    independent_ok = (independent is True or (independent is None and (
        "independent" in source_text.lower() or "独立" in source_text)))
    if not independent_ok:
        gap("readback_not_independent")
    evidence = readback.get("evidence")
    if isinstance(evidence, str):
        evidence_ok = bool(evidence.strip())
    else:
        evidence_ok = isinstance(evidence, list) and any(str(e).strip() for e in evidence)
    if not evidence_ok:
        gap("readback_evidence_missing")
    if readback.get("conflict") is True or readback.get("conflicts") or str(readback.get("consistent", "")).lower() == "false":
        gap("readback_conflict")

    counter = [RULE_COUNTER_CHECKS[code] for code in gaps]
    base = {
        "schema": "rule-readback/1",
        "rule": {"id": rule.get("id"), "text": rule.get("text"), "source": rule.get("source"),
                 "applicable": applicable, "scope": rule_scope or None,
                 "expected": expected},
        "readback": {"source": source_text or None, "independent": independent_ok,
                     "value": value, "scope": readback_scope or None,
                     "evidence": evidence if isinstance(evidence, list) else ([evidence] if evidence_ok else [])},
        "gaps": gaps, "counter_evidence": counter,
    }
    if gaps:
        base.update({"decision": "pending_counter_evidence", "upgraded": False,
                     "requires_counter_evidence": True,
                     "reason": "规则适用性/明确性、同范围独立读回或证据不足，需按反证动作补齐；不升级"})
        return base
    if str(value).strip() == str(expected).strip():
        base.update({"decision": "no_conflict", "upgraded": False,
                     "requires_counter_evidence": False,
                     "reason": "同范围独立读回与明确规则预期一致"})
        return base
    base.update({"decision": "confirmed_conflict", "upgraded": True,
                 "requires_counter_evidence": False,
                 "reason": f"明确适用规则预期 {expected!r} 与同范围独立读回 {value!r} 矛盾"})
    return base


_SELF_CORRECTION_SCHEMA = "self-correction/1"
_ALL_QUANTIFIERS = {"all", "全部", "every", "all_objects", "all_items"}
_FAIL_OUTCOMES = {"failed", "fail", "failure", "all_failed", "失败", "全部失败"}
_NORMAL_OUTCOMES = {"normal", "succeeded", "success", "ok", "passed", "正常", "成功"}
_ABNORMAL_OUTCOMES = {"failed", "fail", "failure", "abnormal", "异常", "失败"}
_NON_TERMINAL_STATES = {
    "pending", "running", "in_progress", "queued", "waiting", "awaiting",
    "not_final", "unknown", "timeout", "pending_verification", "pending_wait",
    "未终态", "进行中", "等待中",
}
_FINAL_TERMINAL_STATES = {
    "final", "settled", "terminal", "done", "completed", "finished",
    "终态", "已完成", "已稳定",
}
_EVIDENCE_KEYS = ("evidence", "evidence_refs", "evidence_paths")


def _sc_text(value):
    return str(value).strip() if value is not None else ""


def _sc_evidence(item):
    values = []
    if not isinstance(item, dict):
        return values
    for key in _EVIDENCE_KEYS:
        raw = item.get(key)
        if isinstance(raw, str):
            raw = [raw]
        if isinstance(raw, (list, tuple)):
            for value in raw:
                text = _sc_text(value)
                if text and text not in values:
                    values.append(text)
    return values


def _sc_scope(item, explicit_keys=("claim_scope", "scope")):
    """只接受显式范围（对象/条件/角色/入口/版本/环境等）；缺失返回空。"""
    if not isinstance(item, dict):
        return {}
    for key in explicit_keys:
        value = item.get(key)
        if isinstance(value, dict):
            norm = {str(k): _sc_text(v) for k, v in value.items() if _sc_text(v)}
            if norm:
                return norm
    norm = {}
    for key in ("object", "object_id", "condition", "role", "entry", "version", "environment"):
        value = _sc_text(item.get(key))
        if value:
            norm[key] = value
    return norm


def _claim_signal(obs):
    if not isinstance(obs, dict):
        return None
    quantifier = _sc_text(obs.get("claim_quantifier", obs.get("quantifier"))).lower()
    behavior = _sc_text(obs.get("claim_behavior", obs.get("claim_outcome",
                                                          obs.get("claim_state")))).lower()
    if quantifier not in _ALL_QUANTIFIERS or behavior not in _FAIL_OUTCOMES:
        return None
    return {"quantifier": quantifier, "behavior": behavior,
            "scope": _sc_scope(obs, ("claim_scope", "scope")),
            "id": _sc_text(obs.get("id"))}


def _sc_terminal_state(obs):
    """异步/终态判断：任何显式未终态信号都不能当反证；同步无异步标记视为已稳定。"""
    saw_final = False
    if obs.get("terminal") is True or obs.get("settled") is True or obs.get("is_final") is True:
        saw_final = True
    if obs.get("terminal") is False or obs.get("settled") is False or obs.get("is_final") is False:
        return "nonfinal"
    if obs.get("pending") is True or obs.get("in_progress") is True or obs.get("pending_result") is True:
        return "nonfinal"
    for key in ("terminal", "terminal_state", "async_state", "async_status", "operation_state"):
        value = obs.get(key)
        if isinstance(value, str):
            text = value.strip().lower()
            if text in _NON_TERMINAL_STATES:
                return "nonfinal"
            if text in _FINAL_TERMINAL_STATES:
                saw_final = True
    if saw_final:
        return "final"
    if obs.get("is_async") is True or any(k in obs for k in ("async_state", "async_status")):
        return "nonfinal"
    return "sync"


def _control_signal(obs):
    if not isinstance(obs, dict):
        return None
    raw_outcome = obs.get("control_observation")
    if raw_outcome is None:
        raw_outcome = obs.get("control_result", obs.get("observed_behavior"))
    outcome_text = _sc_text(raw_outcome).lower()
    normal = outcome_text in _NORMAL_OUTCOMES or obs.get("is_normal_control") is True
    abnormal = outcome_text in _ABNORMAL_OUTCOMES and not normal
    if not (normal or abnormal):
        return None
    return {"outcome": "normal" if normal else "abnormal",
            "scope": _sc_scope(obs, ("control_scope", "scope")),
            "evidence": _sc_evidence(obs),
            "terminal_state": _sc_terminal_state(obs),
            "id": _sc_text(obs.get("id"))}


def _is_sc_observation(obs):
    return _claim_signal(obs) is not None or _control_signal(obs) is not None


def _as_invariant_list(value):
    if isinstance(value, dict):
        if isinstance(value.get("candidate_invariants"), list):
            return [x for x in value["candidate_invariants"] if isinstance(x, dict)]
        return []
    if isinstance(value, (list, tuple)):
        return [x for x in value if isinstance(x, dict)]
    return []


def _match_invariants(scope, invariants):
    """只按同对象与显式条件/角色匹配 A1 候选不变量；不跨角色/条件拼接。"""
    obj = _sc_text(scope.get("object") or scope.get("object_id"))
    matched = []
    if not obj:
        return matched
    for inv in invariants or []:
        if _sc_text(inv.get("object")) != obj:
            continue
        iscope = inv.get("scope") if isinstance(inv.get("scope"), dict) else {}
        ok = True
        for key in ("role", "condition"):
            expected = _sc_text(iscope.get(key))
            if expected and _sc_text(scope.get(key)) != expected:
                ok = False
                break
        if not ok:
            continue
        sentry = _sc_text(scope.get("entry"))
        entries = {str(x).strip() for x in (inv.get("entries") or [])
                   if str(x).strip()}
        if _sc_text(inv.get("entry")):
            entries.add(_sc_text(inv.get("entry")))
        if sentry and entries and sentry not in entries:
            continue
        matched.append(inv)
    return matched


def _step_done(completed, step):
    step_id = _sc_text(step.get("step_id"))
    iid = _sc_text(step.get("candidate_invariant_id"))
    keys = {step_id}
    if iid:
        keys.add(f"invariant:{iid}")
    if any(key in completed for key in keys if key):
        return True
    return _sc_text(step.get("action")) in completed


def _scope_text(scope):
    return "，".join(f"{k}={v}" for k, v in sorted((scope or {}).items()))


def _build_correction(claim, matched_controls, invariants):
    obs = claim["obs"]
    scope = claim["scope"]
    cid = claim["id"]
    matched_invs = _match_invariants(scope, invariants)
    completed_raw = obs.get("completed_checks") or obs.get("completed_steps") or []
    if isinstance(completed_raw, str):
        completed_raw = [completed_raw]
    completed = {_sc_text(x) for x in completed_raw if _sc_text(x)}
    scope_text = _scope_text(scope)
    anomaly_text = (obs.get("anomaly") or obs.get("observed_anomaly")
                    or obs.get("observed_value"))
    kept_anomaly = {
        "observation_id": cid,
        "anomaly": anomaly_text,
        "preserved": True,
        "needs_verification": True,
        "evidence": _sc_evidence(obs),
    }
    steps, skipped = [], []
    for inv in matched_invs:
        iid = _sc_text(inv.get("id"))
        step_id = f"invariant:{iid}" if iid else "candidate_invariant"
        contrast = inv.get("minimal_contrast") if isinstance(inv.get("minimal_contrast"), dict) else {}
        action = (_sc_text(contrast.get("action")) or _sc_text(inv.get("minimal_refuting_action"))
                  or f"按候选不变量「{inv.get('candidate_invariant')}」执行最小单变量对照并独立读回")
        step = {
            "step_id": step_id,
            "alternative": f"候选不变量/预期差异：{_sc_text(inv.get('candidate_invariant'))}",
            "action": action,
            "changes_one_factor": contrast.get("changes_one_factor"),
            "expected_if_holds": contrast.get("expected_if_holds") or inv.get("candidate_invariant"),
            "refute_if": contrast.get("refute_if") or inv.get("minimal_refuting_action"),
            "missing_evidence": list(inv.get("missing_evidence") or []),
            "candidate_invariant_id": inv.get("id"),
            "conflict": bool(inv.get("conflict")),
            "conflicts_with": list(inv.get("conflicts_with") or []),
        }
        if _step_done(completed, step):
            skipped.append(step_id)
        else:
            steps.append(step)
    control_ids = [c["id"] for c in matched_controls]
    generic_steps = [
        {
            "step_id": "object_repeat_compare",
            "alternative": "对象/数据特定差异 vs 范围整体失败",
            "action": (f"固定范围「{scope_text}」的版本/入口/条件，对原异常对象与正常对照 "
                       f"{control_ids} 分别重复同一动作并独立读回；仅原异常对象失败则保留原异常并"
                       "缩小为对象/数据特定，对照也失败则复核对照证据并撤回范围收缩"),
            "distinguishes": ["对象/数据特定差异", "范围整体失败"],
        },
        {
            "step_id": "independent_entry_readback",
            "alternative": "入口/缓存/观测时机差异 vs 对象真实异常",
            "action": (f"固定原异常对象、版本与范围「{scope_text}」，换用另一独立读取入口或"
                       "等待稳定后只读读回同一字段；区分入口/缓存/未终态差异与真实对象异常，不写入"),
            "distinguishes": ["入口/缓存/观测时机差异", "对象真实异常"],
        },
    ]
    for step in generic_steps:
        if _step_done(completed, step):
            skipped.append(step["step_id"])
        else:
            steps.append(step)
    counterexamples = [{
        "control_id": c["id"],
        "outcome": "normal",
        "terminal_state": c["terminal_state"],
        "scope": c["scope"],
        "evidence": c["evidence"],
        "observed_value": c["obs"].get("observed_value", c["obs"].get("actual")),
    } for c in matched_controls]
    counterexample_refs = []
    for c in matched_controls:
        for ref in c["evidence"]:
            if ref not in counterexample_refs:
                counterexample_refs.append(ref)
    missing = []
    for inv in matched_invs:
        for item in inv.get("missing_evidence") or []:
            text = _sc_text(item)
            if text and text not in missing:
                missing.append(text)
    for text in ("排除对象/数据特定差异的同范围重复对照证据",
                 "排除入口/缓存/观测时机差异的独立只读读回证据"):
        if text not in missing:
            missing.append(text)
    impact = None
    for inv in matched_invs:
        if isinstance(inv.get("impact_direction"), dict) and inv["impact_direction"]:
            impact = dict(inv["impact_direction"])
            break
    if impact is None:
        impact = (dict(obs["impact_direction"]) if isinstance(obs.get("impact_direction"), dict)
                  else {"from": scope.get("object") or cid, "to": f"同范围正常对照 {control_ids}",
                        "direction": "scope_narrowing", "expect": "原异常保留并区分替代解释"})
    raw_id = "|".join([cid, json.dumps(scope, ensure_ascii=False, sort_keys=True),
                       claim["behavior"]])
    corr_id = "SC-" + hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:10].upper()
    conflict_ids = [inv.get("id") for inv in matched_invs
                    if inv.get("conflict") and inv.get("id")]
    narrowed_text = (f"在范围「{scope_text}」内并非全部失败（同范围正常对照 "
                     f"{'、'.join(control_ids)}）；结论适用范围缩小至原异常对象/条件，"
                     f"原异常「{anomaly_text if anomaly_text is not None else '见原观察'}」仍保留待核实")
    next_step = steps[0] if steps else None
    next_action = (next_step["action"] if next_step else
                   "已完成项不重复；等待新证据并复核原异常是否仍需追查")
    return {
        "schema": _SELF_CORRECTION_SCHEMA,
        "id": corr_id,
        "status": "narrowed",
        "claim_id": cid,
        "control_ids": control_ids,
        "counterexample_refs": counterexample_refs,
        "counterexamples": counterexamples,
        "claim_quantifier": claim["quantifier"],
        "claim_behavior": claim["behavior"],
        "quantifier": claim["quantifier"],
        "behavior": claim["behavior"],
        "claim_scope": dict(scope),
        "original_claim": {
            "quantifier": "all", "behavior": claim["behavior"], "scope": dict(scope),
            "text": _sc_text(obs.get("claim_text")),
            "anomaly": anomaly_text,
        },
        "kept_anomaly": kept_anomaly,
        "narrowed_scope": {
            "quantifier": "some",
            "original_quantifier": "all",
            "scope": dict(scope),
            "excluded_control_ids": list(control_ids),
            "statement": narrowed_text,
        },
        "narrowed_scope_text": narrowed_text,
        "candidate_invariant_ids": [inv.get("id") for inv in matched_invs if inv.get("id")],
        "candidate_invariants": [{
            "id": inv.get("id"), "candidate_invariant": inv.get("candidate_invariant"),
            "minimal_contrast": inv.get("minimal_contrast"),
            "missing_evidence": inv.get("missing_evidence"),
            "impact_direction": inv.get("impact_direction"),
            "conflict": inv.get("conflict"),
        } for inv in matched_invs],
        "conflict_invariant_ids": conflict_ids,
        "missing_evidence": missing,
        "impact_direction": impact,
        "next_steps": steps,
        "completed_steps_skipped": skipped,
        "all_steps_completed": not steps,
        "next_step_id": next_step.get("step_id") if next_step else None,
        "next_action": next_action,
        "evidence": list(dict.fromkeys(
            _sc_evidence(obs) + counterexample_refs)),
        "note": ("原异常保留；全称结论已被同范围正常对照推翻，适用范围收窄；"
                 "异步未终态/错范围/无证据不计反证；正常对照不否定原异常，也不代表产品通过"
                 + ("；候选不变量冲突并列，不择一" if conflict_ids else "")),
    }


def reconcile_claims(observations, candidate_invariants=None):
    """从显式结构化信号中校正全称结论：同范围正常对照 → 保留原异常、收窄范围、给下一步。"""
    items = extract_observations_from_records(observations or [])
    claims, controls = [], []
    for index, obs in enumerate(items):
        claim = _claim_signal(obs)
        if claim:
            claim_id = claim["id"] or f"CLAIM-{index + 1}"
            claims.append({"id": claim_id, "obs": obs, **claim})
            continue
        control = _control_signal(obs)
        if control:
            control_id = control["id"] or f"CONTROL-{index + 1}"
            controls.append({"id": control_id, "obs": obs, **control})
    invariants = _as_invariant_list(candidate_invariants)
    corrections, excluded = [], []
    claim_ids = {c["id"] for c in claims}
    for claim in claims:
        if not claim["scope"]:
            for ctrl in controls:
                fc = _sc_text(ctrl["obs"].get("for_claim"))
                if fc and fc != claim["id"]:
                    continue
                excluded.append({"claim_id": claim["id"], "control_id": ctrl["id"],
                                 "reason": "scope_missing",
                                 "detail": "全称结论缺少显式范围，无法核对同范围对照"})
            continue
        matched = []
        for ctrl in controls:
            fc = _sc_text(ctrl["obs"].get("for_claim"))
            if fc and fc != claim["id"]:
                continue
            if not ctrl["scope"]:
                excluded.append({"claim_id": claim["id"], "control_id": ctrl["id"],
                                 "reason": "scope_mismatch",
                                 "detail": "对照缺少显式范围，不能证明与结论同范围"})
                continue
            if ctrl["scope"] != claim["scope"]:
                excluded.append({"claim_id": claim["id"], "control_id": ctrl["id"],
                                 "reason": "scope_mismatch",
                                 "detail": f"对照范围 {ctrl['scope']} 与结论范围 {claim['scope']} 不一致"})
                continue
            if ctrl["terminal_state"] == "nonfinal":
                excluded.append({"claim_id": claim["id"], "control_id": ctrl["id"],
                                 "reason": "async_not_terminal",
                                 "detail": "对照处于异步未终态，不能作为反证",
                                 "evidence": ctrl["evidence"], "scope": ctrl["scope"]})
                continue
            if not ctrl["evidence"]:
                excluded.append({"claim_id": claim["id"], "control_id": ctrl["id"],
                                 "reason": "no_evidence",
                                 "detail": "对照缺少原始证据，不能作为反证",
                                 "scope": ctrl["scope"]})
                continue
            if ctrl["outcome"] == "normal":
                matched.append(ctrl)
        if matched:
            corrections.append(_build_correction(claim, matched, invariants))
    for ctrl in controls:
        fc = _sc_text(ctrl["obs"].get("for_claim"))
        if fc and fc not in claim_ids:
            excluded.append({"claim_id": fc, "control_id": ctrl["id"],
                             "reason": "claim_mismatch",
                             "detail": "对照声明的结论编号不存在"})
    return corrections, excluded


def abnormal_controls_for_claim(observations, claim_id, scope):
    """新证据：同范围、有证据且已终态的显式异常对照（用于撤销已不成立的反例）。"""
    found = []
    for obs in observations or []:
        if not isinstance(obs, dict):
            continue
        ctrl = _control_signal(obs)
        if not ctrl or ctrl["outcome"] != "abnormal":
            continue
        fc = _sc_text(obs.get("for_claim"))
        if fc and claim_id and fc != claim_id:
            continue
        if ctrl["scope"] != (scope or {}):
            continue
        if ctrl["terminal_state"] == "nonfinal" or not ctrl["evidence"]:
            continue
        found.append({"control_id": ctrl["id"], "evidence": ctrl["evidence"],
                      "outcome": "abnormal", "scope": ctrl["scope"]})
    return found


def extract_observations_from_records(records):
    """从直接观察列表或采集记录（observed.*）中取出显式结构化纠偏观察。"""
    out = []
    if isinstance(records, dict):
        for key in ("observations", "records", "items"):
            if isinstance(records.get(key), list):
                records = records[key]
                break
    if not isinstance(records, (list, tuple)):
        return out
    for index, rec in enumerate(records):
        if not isinstance(rec, dict):
            continue
        if _is_sc_observation(rec):
            out.append(dict(rec))
            continue
        rid = _sc_text(rec.get("id") or rec.get("record_id")) or f"REC-{index + 1}"
        observed = rec.get("observed") if isinstance(rec.get("observed"), dict) else None
        if not observed:
            continue
        for key in ("claim_observations", "self_correction_observations",
                    "field_observations"):
            blocks = observed.get(key)
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if not isinstance(block, dict) or not _is_sc_observation(block):
                    continue
                item = dict(block)
                if not _sc_text(item.get("id")):
                    item["id"] = f"{rid}:{key}:{len(out) + 1}"
                out.append(item)
        for field, kind in (("universal_claim", "universal_claim"),
                            ("normal_control", "normal_control")):
            raw = observed.get(field)
            blocks = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
            for j, block in enumerate(blocks):
                if not isinstance(block, dict):
                    continue
                item = dict(block)
                item.setdefault("kind", kind)
                if not _sc_text(item.get("id")):
                    item["id"] = f"{rid}:{field}" + (f":{j + 1}" if len(blocks) > 1 else "")
                out.append(item)
    return out


def _finding_universal_claim(finding):
    if not isinstance(finding, dict):
        return None
    raw = finding.get("universal_claim")
    source = raw if isinstance(raw, dict) else finding
    if isinstance(raw, dict):
        quantifier = _sc_text(source.get("quantifier", source.get("claim_quantifier"))).lower()
        behavior = _sc_text(source.get("behavior", source.get("claim_behavior",
                                                            source.get("claim_outcome")))).lower()
        scope_raw = source.get("scope", source.get("claim_scope"))
    else:
        quantifier = _sc_text(source.get("claim_quantifier", source.get("quantifier"))).lower()
        behavior = _sc_text(source.get("claim_behavior", source.get("claim_outcome",
                                                                    source.get("claim_state")))).lower()
        scope_raw = source.get("claim_scope")
    if quantifier not in _ALL_QUANTIFIERS or behavior not in _FAIL_OUTCOMES:
        return None
    scope = ({str(k): _sc_text(v) for k, v in scope_raw.items() if _sc_text(v)}
             if isinstance(scope_raw, dict) else {})
    if not scope:
        return None
    claim_id = _sc_text(source.get("claim_id") or source.get("observation_id")
                        or finding.get("claim_observation_id"))
    return {"quantifier": quantifier, "behavior": behavior, "scope": scope,
            "claim_id": claim_id}


def _match_correction(claim, corrections):
    if claim.get("claim_id"):
        return next((c for c in corrections
                     if c["claim_id"] == claim["claim_id"]
                     and c["claim_scope"] == claim["scope"]
                     and c["behavior"] == claim.get("behavior")), None)
    return next((c for c in corrections
                 if c["claim_scope"] == claim["scope"]
                 and c["behavior"] == claim.get("behavior")), None)


def _correction_to_finding_sc(corr):
    keys = ("schema", "id", "status", "claim_id", "control_ids", "counterexample_refs",
            "counterexamples", "claim_scope", "original_claim", "kept_anomaly",
            "narrowed_scope", "narrowed_scope_text", "candidate_invariant_ids",
            "candidate_invariants", "conflict_invariant_ids", "missing_evidence",
            "impact_direction", "next_steps", "completed_steps_skipped",
            "all_steps_completed", "next_step_id", "next_action", "evidence", "note")
    out = {k: corr.get(k) for k in keys if k in corr}
    out["correction_id"] = corr.get("id")
    return out


def _self_correction_issues(finding):
    sc = finding.get("self_correction") if isinstance(finding, dict) else None
    if not isinstance(sc, dict):
        return ["missing_self_correction"]
    issues = []
    if sc.get("status") != "narrowed":
        issues.append("status_not_narrowed")
    narrowed = sc.get("narrowed_scope")
    applicable = finding.get("applicable_scope")
    if not (isinstance(narrowed, dict) and narrowed) and not (isinstance(applicable, dict) and applicable):
        issues.append("narrowed_scope_missing")
    kept = sc.get("kept_anomaly")
    if not kept:
        issues.append("kept_anomaly_missing")
    elif isinstance(kept, dict) and not any(kept.get(k) for k in
                                            ("anomaly", "observation_id", "evidence", "preserved")):
        issues.append("kept_anomaly_missing")
    refs = sc.get("counterexample_refs") or sc.get("control_ids") or []
    if not isinstance(refs, list) or not [r for r in refs if _sc_text(r)]:
        issues.append("counterexample_refs_missing")
    steps = sc.get("next_steps")
    has_next = bool(_sc_text(sc.get("next_action"))) or (
        isinstance(steps, list)
        and any(isinstance(s, dict) and _sc_text(s.get("action")) for s in steps))
    if not has_next:
        issues.append("next_action_missing")
    return issues


def apply_corrections_to_findings(findings, observations=None, candidate_invariants=None,
                                   collection_records=None):
    """把显式反例校正写入声明了全称结论的裁决条目（保留原判断/原异常，仅加收窄与下一步）。"""
    items = []
    if observations is not None:
        items.extend(extract_observations_from_records(observations))
    if collection_records is not None:
        items.extend(extract_observations_from_records(collection_records))
    corrections, excluded = reconcile_claims(items, candidate_invariants)
    updated_list, applied = [], []
    for index, finding in enumerate(findings or []):
        if not isinstance(finding, dict):
            updated_list.append(finding)
            continue
        claim = _finding_universal_claim(finding)
        corr = _match_correction(claim, corrections) if claim else None
        if not corr:
            updated_list.append(finding)
            continue
        existing = finding.get("self_correction") if isinstance(finding.get("self_correction"), dict) else None
        if existing and not _self_correction_issues(finding) \
                and (existing.get("correction_id") or existing.get("id")) == corr["id"]:
            updated_list.append(finding)
            continue
        updated = dict(finding)
        sc_obj = _correction_to_finding_sc(corr)
        updated["self_correction"] = sc_obj
        updated["scope_narrowed"] = True
        updated["applicable_scope"] = dict(corr["claim_scope"])
        updated["narrowed_scope"] = corr["narrowed_scope"]
        updated["narrowed_scope_statement"] = corr["narrowed_scope_text"]
        updated["counterexample_refs"] = list(corr["counterexample_refs"])
        updated["kept_anomaly"] = corr["kept_anomaly"]
        updated_list.append(updated)
        applied.append({"finding_id": finding.get("id") or f"#{index + 1}",
                        "correction_id": corr["id"], "claim_id": corr["claim_id"],
                        "control_ids": corr["control_ids"],
                        "narrowed_scope_text": corr["narrowed_scope_text"],
                        "next_action": corr["next_action"]})
    return {"schema": _SELF_CORRECTION_SCHEMA, "applied": len(applied),
            "applied_refs": applied, "corrections": corrections,
            "excluded_counterexamples": excluded, "findings": updated_list}


def audit_findings(findings, collection_records=None, observations=None,
                   candidate_invariants=None):
    """正式报告/裁决前校验：已被同范围正常对照推翻的全称判断不得无提示保留。"""
    items = []
    if observations is not None:
        items.extend(extract_observations_from_records(observations))
    if collection_records is not None:
        items.extend(extract_observations_from_records(collection_records))
    corrections, _excluded = reconcile_claims(items, candidate_invariants) if items else ([], [])
    violations = []
    for index, finding in enumerate(findings or []):
        if not isinstance(finding, dict):
            continue
        ident = finding.get("id") or f"#{index}"
        claim = _finding_universal_claim(finding)
        corr = _match_correction(claim, corrections) if claim else None
        sc = finding.get("self_correction")
        if corr:
            issues = _self_correction_issues(finding)
            if isinstance(sc, dict) and sc.get("correction_id") and sc.get("correction_id") != corr["id"]:
                if "correction_mismatch" not in issues:
                    issues.append("correction_mismatch")
            if isinstance(sc, dict) and sc.get("claim_id") and sc.get("claim_id") != corr["claim_id"]:
                if "claim_mismatch" not in issues:
                    issues.append("claim_mismatch")
            if issues:
                violations.append({
                    "index": index, "id": ident, "code": "universal_claim_refuted_unaddressed",
                    "correction_id": corr["id"], "claim_id": corr["claim_id"],
                    "control_ids": corr["control_ids"],
                    "counterexample_refs": corr["counterexample_refs"],
                    "narrowed_scope_text": corr["narrowed_scope_text"],
                    "next_action": corr["next_action"],
                    "kept_anomaly": corr["kept_anomaly"],
                    "missing": issues,
                    "message": ("全称判断已被同范围正常对照推翻，正式报告不得无提示保留原判断；"
                                "须保留原异常、缩小适用范围并给出可区分替代解释的下一步"
                                "（运行 observation_review.py apply-corrections 或补齐 self_correction）"),
                })
        elif isinstance(sc, dict):
            issues = _self_correction_issues(finding)
            if issues:
                violations.append({
                    "index": index, "id": ident, "code": "self_correction_incomplete",
                    "missing": issues,
                    "message": "self_correction 缺少收窄范围/保留原异常/正常对照引用/下一步，"
                               "不得以不完整纠偏呈现",
                })
    return violations


def review(observations, comparisons=None, evidence_index=None, candidate_invariants=None):
    """observations: [{"id","action","before","after","reread","page_a","page_b","saved","shown","actual","expected","target","reference"}]
    每条仅按显式字段做机械比对；明确声明但缺少一侧/必需语义时登记未检查，
    明确不适用单列；差异只形成待复核线索，不自动判缺陷。
    带 rule + readback 的条目走 adjudicate_rule_readback：明确适用规则与同范围独立读回
    矛盾直接裁决；歧义/证据不足/冲突只列待补反证，不盲目升级。
    显式结构化全称结论 + 同范围正常对照：输出 self_corrections（保留原异常、收窄范围、给出可区分替代解释的下一步）
    与 excluded_counterexamples（异步未终态/错范围/无证据不得当反证）。"""
    rows, findings, pending, not_checked, not_applicable = [], [], [], [], []
    comparisons = comparisons or []
    rule_results = []
    consistency_kinds = {"saved_shown", "reread", "page_consistency", "actual_expected"}
    for obs in observations or []:
        if not isinstance(obs, dict):
            continue
        oid = str(obs.get("id") or f"OBS-{len(rows) + 1}")
        rows.append(oid)
        trace = {k: obs.get(k) for k in ("object", "object_id", "record_id", "answer_id", "version")
                 if obs.get(k) is not None}
        if "rule" in obs and "readback" in obs:
            adjudicated = adjudicate_rule_readback(obs)
            adjudicated = dict(adjudicated, observation_id=oid)
            rule_results.append(adjudicated)
            if adjudicated["decision"] == "confirmed_conflict":
                findings.append({
                    "id": f"OBR-{len(findings) + 1:02d}", "observation_id": oid,
                    "kind": "rule_readback_conflict", "rule": adjudicated["rule"],
                    "readback": adjudicated["readback"], "strength": "high",
                    "basis": obs.get("basis"), "action": obs.get("action"),
                    "evidence": obs.get("evidence") or adjudicated["readback"].get("evidence"),
                    "verdict": "confirmed_rule_conflict", "requires_human_adjudication": False,
                    "upgraded": True, "missing_sides": [], **trace,
                })
            elif adjudicated["decision"] == "pending_counter_evidence":
                pending.append({
                    "observation_id": oid, "kind": "rule_readback_counter_evidence_required",
                    "verdict": "pending_confirmation", "requires_human_adjudication": True,
                    "gaps": adjudicated["gaps"],
                    "counter_evidence": adjudicated["counter_evidence"],
                    "reason": "规则与读回尚不满足裁决条件（歧义/证据不足/范围或独立性不足/冲突），需反证，不升级",
                    **trace,
                })
        na = set(obs.get("not_applicable_comparisons") or []) | set(
            obs.get("comparisons_not_applicable") or [])
        declared = set()
        for key in ("required_comparisons", "comparisons_required", "checks",
                    "declared_comparisons"):
            if isinstance(obs.get(key), list):
                declared.update(str(x) for x in obs[key])
        exp_cons = obs.get("expect_consistency")
        if exp_cons is True:
            declared.update(consistency_kinds)
        elif isinstance(exp_cons, list):
            declared.update(str(x) for x in exp_cons)
        elif isinstance(exp_cons, dict):
            declared.update(str(k) for k, v in exp_cons.items() if v)
        for flag, kind in (("require_reread", "reread"),
                           ("require_saved_shown", "saved_shown"),
                           ("require_page_consistency", "page_consistency"),
                           ("require_expected", "actual_expected")):
            if obs.get(flag) is True:
                declared.add(kind)
        if obs.get("expect_change") is not None:
            declared.add("before_after")

        required_semantics = obs.get("required_semantics") or obs.get("required_facts") or []
        if isinstance(required_semantics, str):
            required_semantics = [required_semantics]
        for name in required_semantics:
            val = obs.get(name)
            if val is None or (isinstance(val, (str, list, dict)) and not val):
                not_checked.append({"observation_id": oid, "kind": "missing_required_semantic",
                                    "missing": name,
                                    "reason": f"明确声明必需语义「{name}」缺失：不计通过，不推断未观察层",
                                    **trace})

        pairs = [
            ("before_after", obs.get("before"), obs.get("after"), "操作前后应有明确变化"),
            ("saved_shown", obs.get("saved"), obs.get("shown"), "保存内容与页面显示应一致"),
            ("reread", obs.get("saved"), obs.get("reread"), "保存后重新读取应一致"),
            ("page_consistency", obs.get("page_a"), obs.get("page_b"), "同一数据在不同页面应一致"),
            ("actual_expected", obs.get("actual"), obs.get("expected"), "实际与明确需求预期一致"),
        ]
        for kind, left, right, rule in pairs:
            if kind in na:
                not_applicable.append({"observation_id": oid, "kind": kind,
                                       "reason": "已明确声明不适用，未参与比较", **trace})
                continue
            left_val, left_meta = _side_value_and_meta(left)
            right_val, right_meta = _side_value_and_meta(right)
            missing_sides = []
            if left_val is None:
                missing_sides.append("left")
            if right_val is None:
                missing_sides.append("right")
            if left_val is None or right_val is None:
                if kind in declared:
                    not_checked.append({"observation_id": oid, "kind": kind,
                                        "missing_sides": missing_sides,
                                        "reason": "已明确声明该对照但缺少一侧事实，未检查（不计通过）",
                                        **trace})
                continue
            # 包装字典自带的绑定元数据：与观察级元数据合并核对。
            lmeta = {**{k: obs.get(k) for k in ("object_id", "record_id", "answer_id",
                                                "version", "layer") if obs.get(k) is not None},
                     **left_meta}
            rmeta = {**{k: obs.get(k) for k in ("object_id", "record_id", "answer_id",
                                                "version", "layer") if obs.get(k) is not None},
                     **right_meta}
            binding = _binding_problem(
                lmeta, rmeta,
                cross_layer=bool(obs.get("cross_layer")
                                 or kind in {"saved_shown", "reread"}))
            if binding:
                not_checked.append({"observation_id": oid, "kind": f"{kind}_binding_unverified",
                                    "reason": binding, "missing_sides": [], **trace})
                continue
            different = type(left_val) is not type(right_val) or left_val != right_val
            if kind == 'before_after':
                expected = obs.get('expect_change')
                if type(expected) is not bool:
                    not_checked.append({'observation_id': oid, 'kind': kind,
                                        'reason': '未声明是否应改变', **trace})
                    continue
                rule = '应改变' if expected else '不应改变'
                different = different != expected
            if different:
                # 文案相似度只作线索强度，不作为缺陷依据。
                strength = "high" if kind == "actual_expected" and str(obs.get("basis") or "").strip() else "advisory"
                findings.append({"id": f"OBR-{len(findings) + 1:02d}", "observation_id": oid, "kind": kind,
                                 "rule": rule, "left": left_val, "right": right_val, "strength": strength,
                                 "basis": obs.get("basis"), "action": obs.get("action"),
                                 "evidence": obs.get("evidence"), "verdict": "pending_review",
                                 "requires_human_adjudication": True,
                                 "missing_sides": [], **trace})
        # 参考功能与当前功能文案不同：需求未明确要求一致时只登记待确认。
        ref = obs.get("reference")
        actual = obs.get("actual")
        if ref is not None and actual is not None and str(ref) != str(actual):
            pending.append({"observation_id": oid, "kind": "reference_copy_difference",
                                "reference": ref, "actual": actual,
                                "reason": "与参考功能文案不同；若需求未要求一致，仅登记待确认，不判缺陷",
                                **trace})
    for cmp in comparisons:
        if not isinstance(cmp, dict):
            continue
        kind = cmp.get("kind") or "comparison"
        if cmp.get("not_applicable") is True or cmp.get("applicable") is False:
            not_applicable.append({"kind": kind, "reason": "已明确声明不适用，未参与比较"})
            continue
        left, left_meta = _side_value_and_meta(cmp.get("left"))
        right, right_meta = _side_value_and_meta(cmp.get("right"))
        missing_sides = []
        if left is None:
            missing_sides.append("left")
        if right is None:
            missing_sides.append("right")
        if missing_sides:
            not_checked.append({"comparison": kind, "missing_sides": missing_sides,
                                "reason": "缺少一侧事实，未检查"})
            continue
        binding = _binding_problem(
            left_meta, right_meta,
            cross_layer=bool(cmp.get("cross_layer") or cmp.get("allow_cross_layer")
                             or str(kind) in {"saved_shown", "reread"}))
        if binding:
            not_checked.append({"comparison": kind, "kind": f"{kind}_binding_unverified",
                                "missing_sides": [], "reason": binding})
            continue
        if str(left) != str(right):
            has_rule = bool(str(cmp.get("basis") or "").strip())
            item = {"id": f"OBR-{len(findings) + 1:02d}", "kind": kind,
                    "left": left, "right": right, "basis": cmp.get("basis"),
                    "evidence": cmp.get("evidence"), "verdict": "pending_review" if has_rule else "pending_confirmation",
                    "requires_human_adjudication": True, "missing_sides": []}
            (findings if has_rule else pending).append(item)
    # 观察记录里已出现但没有任何验证结论的异常现象（不因所属用例阻塞而丢失）。
    for obs in observations or []:
        if isinstance(obs, dict) and obs.get("anomaly") and not any(f.get("observation_id") == obs.get("id") for f in findings):
            pending.append({"observation_id": obs.get("id"), "kind": "observed_anomaly_unverified",
                            "anomaly": obs.get("anomaly"), "reason": "已观察到异常但无验证结论，需复核"})
    result = {"schema": SCHEMA, "tool_version": TOOL_VERSION, "observations_checked": len(rows),
              "findings": findings, "pending_confirmation": pending, "not_checked": not_checked,
              "not_applicable": not_applicable, "rule_readback": rule_results,
              "limits": "仅比较显式提供的观察字段；明确声明但缺侧/缺必需语义的登记未检查；"
                        "明确不适用单列；差异先形成待复核线索，不替代证据链与缺陷裁决。"
                        "规则-读回仅在规则明确适用且同范围独立读回有证据矛盾时裁决冲突；"
                        "歧义/证据不足/冲突只列反证动作，不盲目升级。"}
    corrections, excluded_controls = reconcile_claims(observations, candidate_invariants)
    if corrections or excluded_controls:
        result["self_corrections"] = corrections
        result["excluded_counterexamples"] = excluded_controls
    return result


def challenge_views(observations=None, existing_conclusions=None):
    """独立遗漏挑战：先看需求和观察，再对照已有结论，输出六个视角的问题清单。"""
    obs_text = "\n".join(json.dumps(o, ensure_ascii=False) for o in (observations or []) if isinstance(o, dict))
    concl = existing_conclusions if isinstance(existing_conclusions, list) else []
    evidence_ids = {o['id'] for o in observations or [] if isinstance(o, dict) and o.get('id') and o.get('evidence') and ('actual' in o or o.get('observation'))}
    covered = {c.get('view') for c in concl if isinstance(c, dict) and c.get('observation_id') in evidence_ids and str(c.get('reason') or '').strip()}
    questions = []
    views = {
        "需求提出者": "业务目的在现有观察中是否真的得到验证？",
        "初次使用者": "入口是否可见、流程能否独立走通？",
        "历史用户": "已有数据和旧操作习惯是否被破坏？",
        "关联业务使用者": "修改内容在其他关联入口是否正确？",
        "测试复核者": "哪些通过结论缺少实际观察证据？",
        "反方审查者": "若现有通过结论是错的，最可能错在哪里？",
    }
    for name, q in views.items():
        missing = [] if name in covered else [q]
        if not missing and not obs_text:
            missing = ["没有实际观察证据，不能给出该视角结论"]
        questions.append({"view": name, "question": q, "gap": bool(missing), "detail": missing})
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "views": questions,
            "gap_count": sum(1 for q in questions if q["gap"]),
            "note": "视角未覆盖是审查输入，需转成任务池任务，不直接判缺陷。"}


AMPLIFY_DIMENSIONS = (
    ("reproduce", "同条件重复操作是否仍出现同一异常？"),
    ("input", "是否与特定输入有关：换长度/字符/空值/特殊格式是否仍异常？"),
    ("state", "是否与业务状态有关：换记录状态、步骤顺序或重复提交是否仍异常？"),
    ("entry", "是否只影响当前入口：同一对象在列表、详情或下游页面是否也异常？"),
    ("historical", "是否影响历史对象：旧数据或此前创建的对象是否同样异常？"),
    ("related_fields", "是否同时影响关联字段：备注、状态、归属等未操作字段是否被改变？"),
    ("upstream_downstream", "是否上游显示正常、下游结果异常：保存/提示与重新读取/导出是否不一致？"),
    ("severity", "后果是否放大：是否影响其他角色、共享入口、导出或统计结果？"),
)


def amplify_anomaly(anomaly, context=None):
    """从一个已观察异常提出关联追查候选（只读线索，不自动执行、不判缺陷）。"""
    if not isinstance(anomaly, dict):
        raise ValueError("anomaly 必须是对象")
    ident = str(anomaly.get("id") or "ANOMALY").strip()
    context = context if isinstance(context, dict) else {}
    candidates = []
    for index, (dimension, question) in enumerate(AMPLIFY_DIMENSIONS, 1):
        candidates.append({
            "id": f"AMP-{index:02d}", "dimension": dimension, "question": question,
            "anomaly_id": ident,
            "object": anomaly.get("object") or context.get("object"),
            "entry": anomaly.get("entry") or context.get("entry"),
            "expected_basis_required": True, "auto_execute": False,
            "verdict": "lead_only",
            "root_key": str(anomaly.get("root_key") or ident),
        })
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "anomaly_id": ident,
            "candidates": candidates, "candidate_count": len(candidates),
            "note": ("候选只提示下一步追查方向，是否执行需核对授权与前置条件；"
                     "同一根因的多个表现不得直接计为多个独立缺陷，影响范围以实际验证为准。")}


def group_findings(findings):
    """按显式 root_key 合并同一根因的表现，同时保留全部受影响对象与入口。"""
    if not isinstance(findings, list):
        raise ValueError("findings 必须是数组")
    groups = {}
    for i, row in enumerate(findings):
        if not isinstance(row, dict):
            raise ValueError(f"findings[{i}] 必须是对象")
        fid = str(row.get("id") or "").strip()
        if not fid:
            raise ValueError(f"findings[{i}] 缺少 id")
        root = str(row.get("root_key") or row.get("defect_ref") or fid).strip()
        merged = groups.setdefault(root, {"root_key": root, "finding_ids": [], "affected_objects": set(),
                                          "affected_entries": set()})
        merged["finding_ids"].append(fid)
        if row.get("object"):
            merged["affected_objects"].add(str(row["object"]))
        if row.get("entry"):
            merged["affected_entries"].add(str(row["entry"]))
    rows = [{"root_key": g["root_key"], "finding_ids": g["finding_ids"],
             "manifestations": len(g["finding_ids"]),
             "affected_objects": sorted(g["affected_objects"]),
             "affected_entries": sorted(g["affected_entries"])} for g in groups.values()]
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "groups": rows,
            "independent_defect_count": len(rows),
            "manifestation_count": sum(r["manifestations"] for r in rows),
            "note": "只合并显式声明同一根因的条目；对象与入口全部保留，不按文案相似自动合并。"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="多来源业务对照与独立遗漏挑战（只读派生）")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("review")
    a.add_argument("--observations", required=True)
    a.add_argument("--comparisons")
    a.add_argument("--invariants", help="A1 business_knowledge invariants/relations 输出或候选数组")
    a.add_argument("--out")
    b = sub.add_parser("challenge")
    b.add_argument("--observations")
    b.add_argument("--conclusions")
    b.add_argument("--out")
    c = sub.add_parser("amplify")
    c.add_argument("--anomaly", required=True)
    c.add_argument("--context")
    c.add_argument("--out")
    d = sub.add_parser("group")
    d.add_argument("--findings", required=True)
    d.add_argument("--out")
    e = sub.add_parser("rule-readback")
    e.add_argument("--input", required=True)
    e.add_argument("--out")
    f = sub.add_parser("apply-corrections",
                       help="把显式同范围正常对照的纠偏写入声明全称结论的 findings，保留原异常并收窄范围")
    f.add_argument("--observations", required=True, help="观察 JSON/JSONL，或采集记录文件（含 observed.*）")
    f.add_argument("--findings", required=True, help="findings JSONL/JSON 数组")
    f.add_argument("--invariants", help="可选：A1 candidate_invariants 输出/relations 输出/数组")
    f.add_argument("--out", help="写出更新后的 findings（缺省只回显 JSON）")
    args = ap.parse_args(argv)

    def load(p):
        if not p:
            return None
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))

    def load_records(p):
        path = Path(p)
        text = path.read_text(encoding="utf-8-sig")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            return rows
        if isinstance(parsed, dict):
            for key in ("records", "observations", "findings", "items"):
                if isinstance(parsed.get(key), list):
                    return parsed[key]
            return [parsed]
        return parsed

    try:
        if args.cmd == "review":
            obs = load_records(args.observations)
            if isinstance(obs, dict) and isinstance(obs.get("observations"), list):
                obs = obs["observations"]
            res = review(obs, load(args.comparisons), candidate_invariants=load(args.invariants))
        elif args.cmd == "challenge":
            res = challenge_views(load(args.observations), load(args.conclusions))
        elif args.cmd == "amplify":
            res = amplify_anomaly(load(args.anomaly), load(args.context))
        elif args.cmd == "group":
            res = group_findings(load(args.findings))
        elif args.cmd == "rule-readback":
            res = adjudicate_rule_readback(load(args.input))
        elif args.cmd == "apply-corrections":
            obs = load_records(args.observations)
            if isinstance(obs, dict) and isinstance(obs.get("observations"), list):
                obs = obs["observations"]
            findings = load_records(args.findings)
            if isinstance(findings, dict) and isinstance(findings.get("findings"), list):
                findings = findings["findings"]
            res = apply_corrections_to_findings(findings, observations=obs,
                                                candidate_invariants=load(args.invariants))
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                if out_path.suffix.lower() == ".jsonl":
                    out_path.write_text("".join(
                        json.dumps(row, ensure_ascii=False) + "\n"
                        for row in res["findings"]), encoding="utf-8")
                else:
                    out_path.write_text(json.dumps(res["findings"], ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        else:
            res = None
        if res is None:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out and args.cmd != "apply-corrections":
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
