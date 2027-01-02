#!/usr/bin/env python3
"""裁决条目的展示语义与计数口径（校验、渲染、门面、manifest、对账共用）。

只做确定性的语义归类，不改写裁决条目、不新增分类枚举：
- 确认缺陷：classification=product_defect 且 evidence_grade=E1（门禁另行要求
  page_observed 与四要素齐备，未达条件的条目在展示层归入「未达确认条件」）；
  确认/未确认缺陷优先判定，不因 preference_only/risk/disposition 等展示标记降级；
- 体验建议：非缺陷条目中有观察依据/观察/证据支撑且写明用户影响（有证据的体验问题），
  即使不构成产品缺陷也单列展示；建议/验证方法缺失只如实标“未提供”，不改判排除；
  显式待补证风险不靠“有影响文字+观察+证据”自动抬成体验建议，只有另有实际影响/
  操作负担已观察证实的结构化依据（impact_observed=true 等，见 impact_observed）
  且事实支撑成立时，才按有证据的体验问题单列；
- 风险：显式待补证（disposition/suggestion_kind=risk 或 risk=true）且只有潜在影响
  （缺实际影响已观察证实的结构化依据），或有建议诉求但依据不足（缺影响/缺观察/
  缺证据引用等），保留为风险待补证；展示层同时给出补证动作（只取条目已有内容，
  缺失如实标“未提供”，不编造）；
- 纯偏好：显式标注 preference_only=true 或 disposition=preference 的条目，排除出建议与风险；
- 其余（需求问题/环境故障/步骤错误/未归类非缺陷）沿用原分类。
体验建议与风险都不计入确认缺陷数，不影响业务裁决。
确认缺陷支撑（R2）：条目若显式声明 `defect_support`（或顶层 inference_only 等结构化标记），
只接受明确规则（原文+来源/适用）或业务必要性（说明+证据）；明确仅推断或支撑不全时
不按确认缺陷计数/展示，转待确认且保留事实观察与证据；旧记录未声明该字段保持兼容。
新任务门禁传 `require=True`（`--require-defect-support`）时，未声明支撑（缺失）同样
按待确认拦截；建议与风险不受影响。
"""
from __future__ import annotations

OBSERVATION_BASES = {
    "observed_ui", "observed_network", "observed_dom", "observed_console",
    "observed_api", "observed_state", "observed_behavior", "observed_screenshot",
    "observed_log", "observed_readback", "observed_trace",
}
CONFIRMED_GRADE = "E1"

FIELD_LABELS = (
    ("location", "位置"),
    ("observation", "观察"),
    ("basis", "依据"),
    ("impact", "影响"),
    ("suggestion", "建议"),
    ("priority", "优先级"),
    ("verification_method", "验证方法"),
    ("evidence_refs", "证据引用"),
)

_PREFERENCE_VALUES = {"preference", "pure_preference", "纯偏好", "偏好"}
_SUGGESTION_VALUES = {"experience_suggestion", "suggestion", "建议", "体验建议"}
_RISK_VALUES = {"risk", "风险"}
# 实际影响/操作负担“已观察证实”的结构化标记：只接受布尔 true，缺失/false/字符串不推断。
# 用于区分“实际发生的操作负担”与“仅推测的潜在影响”，避免显式待补证风险被误归类。
_OBSERVED_IMPACT_KEYS = ("impact_observed", "observed_impact", "impact_verified",
                         "actual_impact_observed")
# 补证/复核动作来源：只读条目已有字段，找不到为空，不生成新动作。
_FOLLOW_UP_KEYS = ("follow_up_action", "next_action", "follow_up",
                   "verification_method", "verification", "retest", "retest_criteria")
# 确认缺陷支撑（R2）：仅消费显式结构化声明，旧记录缺该字段完全沿用原行为。
_SUPPORT_BLOCK_KEYS = ("defect_support", "confirmation_support", "support_basis")
_SUPPORT_RULE_KINDS = {"explicit_rule", "rule", "requirement", "requirement_rule",
                       "contract", "standard", "spec", "明确规则", "规则", "需求", "标准"}
_SUPPORT_NECESSITY_KINDS = {"business_necessity", "business", "necessity",
                            "business_need", "业务必要性", "业务必要"}
_SUPPORT_INFERENCE_KINDS = {"inference", "inferred", "inference_only", "only_inferred",
                            "assumption", "guess", "speculation", "推断", "仅推断",
                            "推测", "假设"}
_SUPPORT_INFERENCE_FLAGS = ("inference_only", "only_inferred", "inferred_only")
_TOP_SUPPORT_KEYS = ("support_kind", "defect_support_kind", "rule_text", "rule_source",
                     "rule_applicable", "necessity", "necessity_text",
                     "business_necessity", "necessity_evidence")
_SUPPORT_GAP_LABELS = {
    "support_missing": "未声明确认缺陷支撑（缺 defect_support）",
    "inference_only": "仅推断，无明确规则或业务必要性支撑",
    "support_empty": "支撑声明为空",
    "support_basis_missing": "未提供明确规则或业务必要性依据",
    "unknown_support_kind": "支撑类型无法识别",
    "rule_text_missing": "缺规则原文",
    "rule_source_missing": "缺规则来源",
    "rule_not_explicitly_applicable": "规则未明确适用",
    "rule_ambiguous": "规则存在歧义",
    "rule_conflict": "规则存在冲突",
    "necessity_text_missing": "缺业务必要性说明",
    "necessity_evidence_missing": "缺业务必要性证据",
}
_FACT_SNAPSHOT_FIELDS = ("location", "observation", "symptom", "actual", "basis",
                         "evidence_refs", "screenshots")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip()


def _refs(finding):
    raw = finding.get("evidence_refs")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(r).strip() for r in raw if str(r).strip()]


def _first_text(mapping, keys):
    if not isinstance(mapping, dict):
        return ""
    for key in keys:
        value = _text(mapping.get(key))
        if value:
            return value
    return ""


def _norm_support_kind(value):
    if isinstance(value, (list, tuple)):
        for item in value:
            norm = _norm_support_kind(item)
            if norm in _SUPPORT_INFERENCE_KINDS:
                return norm
        for item in value:
            norm = _norm_support_kind(item)
            if norm:
                return norm
        return ""
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _support_block(finding):
    """取显式支撑声明；返回 (block, declared)。仅结构化字段，不读自然语言推断。"""
    for key in _SUPPORT_BLOCK_KEYS:
        if key in finding and finding.get(key) is not None:
            value = finding.get(key)
            if isinstance(value, dict):
                return dict(value), True
            if isinstance(value, str):
                return {"kind": value}, True
            return {"kind": value}, True
    top = {k: finding[k] for k in _TOP_SUPPORT_KEYS if finding.get(k) is not None}
    if top:
        if "defect_support_kind" in top:
            top.setdefault("kind", top["defect_support_kind"])
        if "support_kind" in top:
            top.setdefault("kind", top["support_kind"])
        if "rule_applicable" in top:
            top.setdefault("applicable", top["rule_applicable"])
        if "necessity_evidence" in top:
            top.setdefault("evidence", top["necessity_evidence"])
        return top, True
    return {}, False


def _rule_support(block):
    rule = block.get("rule")
    rule_dict = rule if isinstance(rule, dict) else {}
    text = _first_text(block, ("rule_text", "requirement_text", "standard_text",
                               "requirement", "standard", "text"))
    if not text and isinstance(rule, str):
        text = rule.strip()
    if not text:
        text = _first_text(rule_dict, ("text", "rule_text", "requirement", "standard"))
    source = _first_text(block, ("rule_source", "requirement_source", "source_ref",
                                 "source", "source_refs"))
    if not source:
        source = _first_text(rule_dict, ("source", "source_ref", "source_refs",
                                         "requirement_source"))
    applicable = block.get("applicable", block.get("rule_applicable",
                                                   rule_dict.get("applicable")))
    ambiguous = block.get("ambiguous") is True or rule_dict.get("ambiguous") is True
    interpretations = block.get("interpretations", rule_dict.get("interpretations"))
    if isinstance(interpretations, list) and len(interpretations) > 1:
        ambiguous = True
    conflicts = (block.get("conflicting_rules") or block.get("conflicts")
                 or rule_dict.get("conflicting_rules") or rule_dict.get("conflicts"))
    gaps = []
    if not text:
        gaps.append("rule_text_missing")
    if not source:
        gaps.append("rule_source_missing")
    if applicable is False or (applicable is not None and applicable is not True):
        gaps.append("rule_not_explicitly_applicable")
    if ambiguous:
        gaps.append("rule_ambiguous")
    if conflicts:
        gaps.append("rule_conflict")
    return {"valid": not gaps, "gaps": gaps, "text": text, "source": source}


def _necessity_support(block, finding):
    text = _first_text(block, ("necessity", "necessity_text", "business_necessity",
                               "business_need", "reason", "text", "impact"))
    raw_evidence = (block.get("evidence") or block.get("evidence_refs")
                    or block.get("proof") or block.get("source_refs")
                    or block.get("references"))
    evidence_ok = bool(_text(raw_evidence))
    if not evidence_ok and (block.get("impact_observed") is True
                            or finding.get("impact_observed") is True
                            or finding.get("observed_impact") is True):
        evidence_ok = True
    if not evidence_ok and _refs(finding):
        evidence_ok = True
    gaps = []
    if not text:
        gaps.append("necessity_text_missing")
    if not evidence_ok:
        gaps.append("necessity_evidence_missing")
    return {"valid": not gaps, "gaps": gaps, "text": text,
            "evidence_ok": evidence_ok}


def defect_support(finding):
    """评估确认缺陷的规则/业务必要性支撑（仅显式结构化字段，兼容旧记录）。

    status: absent（未声明 = 旧记录，保持原行为）/ supported（明确规则或业务必要性）/
    inference_only（明确仅推断）/ incomplete（声明了支撑但缺必要依据）。
    """
    base = {"declared": False, "status": "absent", "kind": "", "gaps": [], "reason": ""}
    if not isinstance(finding, dict):
        return base
    block, declared = _support_block(finding)
    raw_kind = block.get("kind", block.get("type", block.get("support_kind",
                                                           block.get("basis_kind"))))
    kind = _norm_support_kind(raw_kind)
    inferred_flag = (any(finding.get(k) is True for k in _SUPPORT_INFERENCE_FLAGS)
                     or any(block.get(k) is True for k in
                            _SUPPORT_INFERENCE_FLAGS + ("inferred",)))
    if not declared and not inferred_flag:
        return base
    if inferred_flag or kind in _SUPPORT_INFERENCE_KINDS:
        info = {"declared": True, "status": "inference_only",
                "kind": kind or "inference", "gaps": ["inference_only"],
                "reason": "显式声明仅推断、无明确规则或业务必要性支撑"}
        return info
    rule = _rule_support(block)
    necessity = _necessity_support(block, finding)
    rule_declared = (kind in _SUPPORT_RULE_KINDS
                     or any(k in block for k in ("rule", "rule_text", "rule_source",
                                                 "rule_applicable", "requirement",
                                                 "requirement_text", "requirement_source",
                                                 "standard", "standard_text"))
                     or (bool(block) and kind not in _SUPPORT_NECESSITY_KINDS
                         and any(k in block for k in ("text", "source", "applicable"))))
    necessity_declared = (kind in _SUPPORT_NECESSITY_KINDS
                          or any(k in block for k in ("necessity", "necessity_text",
                                                      "business_necessity", "business_need",
                                                      "necessity_evidence", "proof")))
    if kind in _SUPPORT_RULE_KINDS:
        if rule["valid"]:
            return {"declared": True, "status": "supported", "kind": kind,
                    "gaps": [], "reason": "明确规则支撑（含原文与来源）"}
        return {"declared": True, "status": "incomplete", "kind": kind,
                "gaps": rule["gaps"], "reason": "规则支撑不完整"}
    if kind in _SUPPORT_NECESSITY_KINDS:
        if necessity["valid"]:
            return {"declared": True, "status": "supported", "kind": kind,
                    "gaps": [], "reason": "业务必要性支撑（含说明与证据）"}
        return {"declared": True, "status": "incomplete", "kind": kind,
                "gaps": necessity["gaps"], "reason": "业务必要性支撑不完整"}
    if kind:
        gaps = ["unknown_support_kind"]
        if rule_declared or (block.get("text") or block.get("source")):
            gaps.extend(g for g in rule["gaps"] if g not in gaps)
        if necessity_declared:
            gaps.extend(g for g in necessity["gaps"] if g not in gaps)
        return {"declared": True, "status": "incomplete", "kind": kind,
                "gaps": gaps, "reason": "支撑类型无法识别或依据不全"}
    if rule_declared and rule["valid"]:
        return {"declared": True, "status": "supported", "kind": "explicit_rule",
                "gaps": [], "reason": "明确规则支撑（含原文与来源）"}
    if necessity_declared and necessity["valid"]:
        return {"declared": True, "status": "supported", "kind": "business_necessity",
                "gaps": [], "reason": "业务必要性支撑（含说明与证据）"}
    gaps = []
    if rule_declared:
        gaps.extend(rule["gaps"])
    if necessity_declared:
        gaps.extend(g for g in necessity["gaps"] if g not in gaps)
    if not gaps:
        gaps = ["support_basis_missing"]
    status = "incomplete"
    return {"declared": True, "status": status, "kind": kind or "unspecified",
            "gaps": gaps, "reason": "支撑声明缺少明确规则或业务必要性依据"}


def defect_support_blocks_confirmation(finding, require=False):
    """显式仅推断或支撑不全时不得按确认缺陷计数；旧记录缺字段默认返回 False。

    require=True（新任务 --require-defect-support 开关）时，未声明支撑（缺失）同样拦截；
    默认 False 保持历史行为。
    """
    status = defect_support(finding)["status"]
    return status in ("inference_only", "incomplete") or (require and status == "absent")


def support_reason(finding, require=False):
    """待确认原因（供正式/独立 HTML 展示）；旧格式或支撑成立返回空串。"""
    info = defect_support(finding)
    if info["status"] == "absent" and require:
        return ("未声明确认缺陷支撑（缺 defect_support）：请补明确规则原文/来源/适用"
                "或可验证业务必要性说明及证据后重交，或转为待确认并保留事实观察与证据")
    if info["status"] == "inference_only":
        return ("确认依据仅为推断（无明确规则或业务必要性支撑）：转为待确认，"
                "保留事实观察与证据；补齐规则原文/来源或业务必要性依据后可再确认")
    if info["status"] == "incomplete":
        missing = "、".join(_SUPPORT_GAP_LABELS.get(g, g) for g in info["gaps"])
        return (f"确认支撑不完整（{missing}）：请补规则原文/来源或业务必要性依据后重交，"
                "或转为待确认并保留事实观察与证据")
    return ""


def factual_snapshot(finding):
    """保留事实证据快照（只读复制已有字段，不改写条目）。"""
    if not isinstance(finding, dict):
        return {}
    snap = {}
    for key in _FACT_SNAPSHOT_FIELDS:
        value = finding.get(key)
        if value not in (None, "", [], {}):
            snap[key] = value
    return snap


def is_confirmed_defect(finding):
    return (isinstance(finding, dict)
            and finding.get("classification") == "product_defect"
            and str(finding.get("evidence_grade") or "").strip().upper() == CONFIRMED_GRADE
            and not defect_support_blocks_confirmation(finding))


def is_unconfirmed_defect(finding):
    return (isinstance(finding, dict)
            and finding.get("classification") == "product_defect"
            and not is_confirmed_defect(finding))


def _basis_list(finding):
    basis = finding.get("basis")
    if isinstance(basis, list):
        return [str(b).strip() for b in basis if str(b).strip()]
    if isinstance(basis, str) and basis.strip():
        return [b.strip() for b in basis.replace(";", ",").split(",") if b.strip()]
    return []


# 字段别名兼容旧记录与不同书写习惯；不编造缺项，找不到返回空串。
_ALIASES = {
    "location": ("location", "suggestion_location", "where", "element"),
    "observation": ("observation", "symptom", "actual", "note", "description"),
    "impact": ("impact", "user_impact"),
    "suggestion": ("suggestion", "recommendation", "advice"),
    "priority": ("priority", "severity"),
    "verification_method": ("verification_method", "verification", "retest", "retest_criteria"),
}


def display_fields(finding):
    """返回展示所需的 8 个字段；缺失字段值为空串/空列表，不填造内容。"""
    out = {}
    for key, aliases in _ALIASES.items():
        value = ""
        for alias in aliases:
            value = _text(finding.get(alias))
            if value:
                break
        out[key] = value
    basis = _basis_list(finding)
    out["basis"] = "、".join(basis) if basis else _text(finding.get("basis"))
    out["evidence_refs"] = _refs(finding)
    return out


def has_factual_support(finding):
    basis = _basis_list(finding)
    fields = display_fields(finding)
    return bool(set(basis) & OBSERVATION_BASES) and bool(fields["observation"]) \
        and bool(fields["evidence_refs"])


def _explicit_marker(finding):
    return str(finding.get("disposition") or finding.get("suggestion_kind") or "").strip().lower()


def is_explicit_pending_risk(finding):
    """条目是否被显式标为待补证风险（disposition/suggestion_kind=risk 或 risk=true）。"""
    if not isinstance(finding, dict):
        return False
    return _explicit_marker(finding) in _RISK_VALUES or finding.get("risk") is True


def impact_observed(finding):
    """实际影响/操作负担是否已被观察证实：仅显式结构化布尔标记为 true 才成立。

    缺字段、false、字符串 "true"、数字 1 均不算已证实（缺信息不推断、不伪造）。
    """
    if not isinstance(finding, dict):
        return False
    return any(finding.get(key) is True for key in _OBSERVED_IMPACT_KEYS)


def _follow_up_text(value):
    if isinstance(value, dict):
        for key in ("detail", "text", "why", "reason", "action"):
            text = _text(value.get(key))
            if text:
                return text
        return ""
    return _text(value)


def follow_up_actions(finding):
    """返回条目已写明的补证/复核动作列表（供风险段展示）；缺失返回空列表，不编造。"""
    actions = []
    if not isinstance(finding, dict):
        return actions
    for key in _FOLLOW_UP_KEYS:
        text = _follow_up_text(finding.get(key))
        if text and text not in actions:
            actions.append(text)
    return actions


def self_correction(finding):
    """返回条目的显式反例纠偏信息（收窄范围/保留原异常/正常对照/下一步）；缺材料返回 None。"""
    if not isinstance(finding, dict):
        return None
    sc = finding.get("self_correction")
    if not isinstance(sc, dict):
        return None
    kept = sc.get("kept_anomaly")
    if isinstance(kept, dict):
        kept_text = _text(kept.get("anomaly"))
        if not kept_text:
            kept_text = _text(kept.get("text")) or _text(kept.get("observation_id"))
    else:
        kept_text = _text(kept)
    counterexamples = sc.get("counterexamples")
    counter_text = ""
    if isinstance(counterexamples, list):
        parts = []
        for row in counterexamples:
            if isinstance(row, dict):
                cid = _text(row.get("control_id"))
                ev = _text(row.get("evidence"))
                if cid or ev:
                    parts.append((cid + (f"（证据：{ev}）" if ev else "")))
        counter_text = "；".join(parts)
    if not counter_text:
        counter_text = _text(sc.get("control_ids"))
    narrowed = sc.get("narrowed_scope")
    narrowed_text = _text(sc.get("narrowed_scope_text"))
    if not narrowed_text and isinstance(narrowed, dict):
        narrowed_text = _text(narrowed.get("statement"))
    next_action = _text(sc.get("next_action"))
    if not next_action and isinstance(sc.get("next_steps"), list):
        for step in sc["next_steps"]:
            if isinstance(step, dict) and _text(step.get("action")):
                next_action = _text(step.get("action"))
                break
    return {
        "id": _text(sc.get("id") or sc.get("correction_id")),
        "claim_id": _text(sc.get("claim_id")),
        "status": _text(sc.get("status")),
        "narrowed_scope_text": narrowed_text,
        "kept_anomaly": kept_text,
        "counterexample": counter_text,
        "counterexample_refs": sc.get("counterexample_refs") or [],
        "next_action": next_action,
        "next_step_id": _text(sc.get("next_step_id")),
    }


def self_correction_text(finding):
    """结论纠偏的可见文本；无纠偏返回空串。"""
    info = self_correction(finding)
    if not info:
        return ""
    parts = ["原全称判断已被同范围正常对照推翻，适用范围已收窄"]
    if info["narrowed_scope_text"]:
        parts.append("收窄范围：" + info["narrowed_scope_text"])
    if info["kept_anomaly"]:
        parts.append("保留原异常：" + info["kept_anomaly"])
    if info["counterexample"]:
        parts.append("正常对照：" + info["counterexample"])
    if info["next_action"]:
        parts.append("下一步：" + info["next_action"])
    return "；".join(parts)


def risk_reasons(finding):
    """说明为何只能留作风险/不能单列为有支撑的建议，并给出补证动作（供报告显示，不判缺陷）。"""
    fields = display_fields(finding)
    basis = _basis_list(finding)
    reasons = []
    if is_explicit_pending_risk(finding) and not impact_observed(finding):
        reasons.append("显式待补证：影响仅为潜在推断，缺实际影响观察证实")
    if not set(basis) & OBSERVATION_BASES:
        reasons.append("缺 observed_* 观察依据")
    if not fields["observation"]:
        reasons.append("缺观察记录")
    if not fields["impact"]:
        reasons.append("缺影响说明")
    if not fields["evidence_refs"]:
        reasons.append("缺证据引用")
    if not fields["suggestion"]:
        reasons.append("缺修改建议")
    if not fields["verification_method"]:
        reasons.append("缺验证方法")
    actions = follow_up_actions(finding)
    if actions:
        reasons.append("补证动作：" + "；".join(actions))
    else:
        reasons.append("补证动作：未提供（缺验证方法/复核步骤）")
    return reasons


def disposition(finding):
    """返回展示分账：confirmed_defect/unconfirmed_defect/experience_suggestion/risk/excluded_preference/non_defect。"""
    if not isinstance(finding, dict):
        return "non_defect"
    if finding.get("classification") == "product_defect":
        return "confirmed_defect" if is_confirmed_defect(finding) else "unconfirmed_defect"
    if finding.get("classification") != "not_a_defect":
        return "non_defect"
    explicit = _explicit_marker(finding)
    if finding.get("preference_only") is True or explicit in _PREFERENCE_VALUES:
        return "excluded_preference"
    fields = display_fields(finding)
    if is_explicit_pending_risk(finding):
        # 显式待补证优先：只有潜在影响（没有“实际影响已观察证实”的结构化依据）时保持风险，
        # 不因写了 impact 文本、观察与证据引用齐全就自动抬成体验建议；
        # 确有实际影响/操作负担已观察证实且有事实支撑的非缺陷，才单列为体验建议。
        # 缺信息不伪造：无补证动作时展示层如实标“未提供”，不生成动作。
        if impact_observed(finding) and fields["impact"] and has_factual_support(finding):
            return "experience_suggestion"
        return "risk"
    wants_suggestion = (bool(fields["suggestion"]) or explicit in _SUGGESTION_VALUES
                        or bool(fields["impact"]))
    if wants_suggestion:
        # 有证据的体验问题（事实支撑 + 用户影响）即使不算缺陷也必须单列为体验建议，
        # 不能只留在排除/非缺陷项；建议与验证方法缺失由展示层如实标“未提供”。
        # 缺影响或事实依据不足才留作风险待补证，不丢弃也不冒充建议成立。
        if fields["impact"] and has_factual_support(finding):
            return "experience_suggestion"
        return "risk"
    # 只有笔记/观察、没有建议诉求的旧非缺陷条目沿用原分类，不批量改判成风险。
    return "non_defect"


def summarize_findings(findings):
    items = [f for f in (findings or []) if isinstance(f, dict)]
    groups = {"confirmed_defect": [], "unconfirmed_defect": [], "experience_suggestion": [],
              "risk": [], "excluded_preference": [], "non_defect": []}
    by_class = {}
    for finding in items:
        key = disposition(finding)
        groups[key].append(finding)
        cls = str(finding.get("classification") or "unknown")
        by_class[cls] = by_class.get(cls, 0) + 1
    return {
        "total": len(items),
        "counts": {
            "total": len(items),
            "confirmed_defects": len(groups["confirmed_defect"]),
            "unconfirmed_defects": len(groups["unconfirmed_defect"]),
            "experience_suggestions": len(groups["experience_suggestion"]),
            "risks": len(groups["risk"]),
            "excluded_preferences": len(groups["excluded_preference"]),
            "other_non_defects": len(groups["non_defect"]),
            "product_defects": by_class.get("product_defect", 0),
        },
        "ids": {key: [str(f.get("id") or f"#{i + 1}") for i, f in enumerate(items)
                      if disposition(f) == key]
                for key in groups},
        "by_classification": dict(sorted(by_class.items())),
        "groups": groups,
    }


def count_line(summary):
    c = summary["counts"]
    return (f"裁决条目共 {c['total']} 条，其中确认缺陷 {c['confirmed_defects']} 条；"
            f"体验建议 {c['experience_suggestions']} 条（单列，不计缺陷）、"
            f"风险待补证 {c['risks']} 条（不计缺陷）")
