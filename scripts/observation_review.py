#!/usr/bin/env python3
"""从实际观察出发的多来源对照检查（需求预期、参考功能、页面与页面、操作前后、保存与读取）。

只产出线索：有明确判据的差异标记为待复核候选；无依据只登记待确认，不编造缺陷。
不是缺陷判定器，也不替代人工/证据复核。
"""
from __future__ import annotations
import argparse
import difflib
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


def review(observations, comparisons=None, evidence_index=None):
    """observations: [{"id","action","before","after","reread","page_a","page_b","saved","shown","actual","expected","target","reference"}]
    每条仅按显式字段做机械比对；明确声明但缺少一侧/必需语义时登记未检查，
    明确不适用单列；差异只形成待复核线索，不自动判缺陷。
    带 rule + readback 的条目走 adjudicate_rule_readback：明确适用规则与同范围独立读回
    矛盾直接裁决；歧义/证据不足/冲突只列待补反证，不盲目升级。"""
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
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "observations_checked": len(rows),
            "findings": findings, "pending_confirmation": pending, "not_checked": not_checked,
            "not_applicable": not_applicable, "rule_readback": rule_results,
            "limits": "仅比较显式提供的观察字段；明确声明但缺侧/缺必需语义的登记未检查；"
                      "明确不适用单列；差异先形成待复核线索，不替代证据链与缺陷裁决。"
                      "规则-读回仅在规则明确适用且同范围独立读回有证据矛盾时裁决冲突；"
                      "歧义/证据不足/冲突只列反证动作，不盲目升级。"}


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
    args = ap.parse_args(argv)
    try:
        load = lambda p: json.loads(Path(p).read_text(encoding="utf-8-sig")) if p else None
        if args.cmd == "review":
            res = review(load(args.observations), load(args.comparisons))
        elif args.cmd == "challenge":
            res = challenge_views(load(args.observations), load(args.conclusions))
        elif args.cmd == "amplify":
            res = amplify_anomaly(load(args.anomaly), load(args.context))
        elif args.cmd == "group":
            res = group_findings(load(args.findings))
        elif args.cmd == "rule-readback":
            res = adjudicate_rule_readback(load(args.input))
        else:
            res = None
        if res is None:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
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
