#!/usr/bin/env python3
"""裁决条目的展示语义与计数口径（校验、渲染、门面、manifest、对账共用）。

只做确定性的语义归类，不改写裁决条目、不新增分类枚举：
- 确认缺陷：classification=product_defect 且 evidence_grade=E1（门禁另行要求
  page_observed 与四要素齐备，未达条件的条目在展示层归入「未达确认条件」）；
- 体验建议：非缺陷条目中有观察依据/观察/证据支撑且写明用户影响（有证据的体验问题），
  即使不构成产品缺陷也单列展示；建议/验证方法缺失只如实标“未提供”，不改判排除；
- 风险：有建议诉求但依据不足（缺影响/缺观察/缺证据引用等），保留为风险待补证；
- 纯偏好：显式标注 preference_only=true 或 disposition=preference 的条目，排除出建议与风险；
- 其余（需求问题/环境故障/步骤错误/未归类非缺陷）沿用原分类。
体验建议与风险都不计入确认缺陷数，不影响业务裁决。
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


def is_confirmed_defect(finding):
    return (isinstance(finding, dict)
            and finding.get("classification") == "product_defect"
            and str(finding.get("evidence_grade") or "").strip().upper() == CONFIRMED_GRADE)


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


def risk_reasons(finding):
    """说明为何只能留作风险/不能单列为有支撑的建议（供报告显示，不判缺陷）。"""
    fields = display_fields(finding)
    basis = _basis_list(finding)
    reasons = []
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
    return reasons


def disposition(finding):
    """返回展示分账：confirmed_defect/unconfirmed_defect/experience_suggestion/risk/excluded_preference/non_defect。"""
    if not isinstance(finding, dict):
        return "non_defect"
    if finding.get("classification") == "product_defect":
        return "confirmed_defect" if is_confirmed_defect(finding) else "unconfirmed_defect"
    if finding.get("classification") != "not_a_defect":
        return "non_defect"
    explicit = str(finding.get("disposition") or finding.get("suggestion_kind") or "").strip().lower()
    if finding.get("preference_only") is True or explicit in _PREFERENCE_VALUES:
        return "excluded_preference"
    fields = display_fields(finding)
    wants_suggestion = (bool(fields["suggestion"]) or explicit in _SUGGESTION_VALUES
                        or bool(fields["impact"]))
    if wants_suggestion or explicit in _RISK_VALUES:
        # 有证据的体验问题（事实支撑 + 用户影响）即使不算缺陷也必须单列为体验建议，
        # 不能只留在排除/非缺陷项；建议与验证方法缺失由展示层如实标“未提供”。
        # 缺影响或事实依据不足才留作风险待补证，不丢弃也不冒充建议成立。
        if fields["impact"] and has_factual_support(finding):
            return "experience_suggestion"
        return "risk"
    if explicit in _RISK_VALUES or finding.get("risk") is True:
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
