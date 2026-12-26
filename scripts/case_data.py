"""Validate design references and convert one JSON source to YAML. Does not run Web tests."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys

PATH_KINDS = ("positive", "boundary", "exception", "permission")
LAYERS = {"ui", "api", "component", "integration", "e2e"}
# 与 exploration_state.ATTRIBUTES 对齐：易用性（usability）与文案（content）此前只在探索域存在，
# 导致需求→用例这一跳可以不需要回答"这两维是否适用"，等于静默豁免。
ATTRIBUTES = {"functional", "security", "performance", "accessibility", "compatibility",
              "visual", "reliability", "usability", "content"}
SUITES = {"feature", "smoke", "regression", "exploratory", "e2e"}
APPLICABILITY_STATES = {"applicable", "not_applicable", "insufficient_evidence", "deferred"}
ELEMENT_KEYS = ("scene", "object", "condition", "focus")
NONCOMMITTAL = ("正常", "成功", "符合预期", "无异常", "功能可用", "正常显示", "功能正常",
                "工作正常", "无问题", "没问题", "ok", "OK")
PLACEHOLDERS = ("TODO", "TBD", "FIXME", "待补充", "待完善", "待落实", "待填写", "占位符", "xxx", "XXX")
METHOD_CLAIMS = ("边界值", "边界条件", "等价类", "状态迁移", "判定表", "组合覆盖", "Pairwise", "pairwise")
GAP_KINDS = {"scene_unbound", "element_uncovered", "capability_unsupported",
             "method_unwitnessed", "budget_exceeded", "data_unavailable"}
# 覆盖义务类型：与 design-spec「义务先行」一致；L3/L4 属方法见证与探索预算，不在此列。
OBLIGATION_KINDS = {"path", "field_boundary", "element", "combination", "state_edge",
                    "permission", "data", "copy", "compatibility", "security"}
OBLIGATION_LAYERS = ("L1", "L2")
GAP_ID_RE = re.compile(r"^GAP-\d{2,}$")

# 覆盖方向地图（C01–C14）：设计期的定向查漏坐标系，与 L1–L4 覆盖深度正交。
# L1–L4 回答"挖了多深"，C01–C14 回答"哪些风险方向看过没有"。来源：外部方法
# （2026-11 文章《2026 测试人最佳 AI Skills》的 14 方向覆盖地图），2026-12-07 采纳。
# 只查漏、不定指标：每个方向标记 covered/pending/not_applicable，pending/not_applicable
# 必须给理由；covered 必须绑定至少一条已存在的 TC（"去过"不算"测过"）。
COVERAGE_DIRECTIONS = {
    "C01": "成功路径", "C02": "失败反馈", "C03": "临界条件", "C04": "访问控制",
    "C05": "数据约束", "C06": "生命周期", "C07": "同时操作", "C08": "重复与重试",
    "C09": "服务契约", "C10": "持久化", "C11": "追溯能力", "C12": "运行环境",
    "C13": "容量指标", "C14": "变更影响",
}
COVERAGE_DIRECTION_STATES = {"covered", "pending", "not_applicable"}
# 验证建议（V 层）ID 规则：与 requirement-review 的 V- 前缀同源
VERIFICATION_ID_RE = re.compile(r"^V-\d{2,}$")
# 参数化设计占位符：{{param_name}}；展开后必须全部替换。
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_-]+)\s*\}\}")


def bare(value):
    """去掉空白与常见标点，用于判断整句是否为纯空话。"""
    return re.sub(r"[\s，。、；;,.:：！!？?（）()【】\[\]\"'“”‘’]+", "", value)


def is_noncommittal(value):
    target = bare(value)
    return bool(target) and any(target == bare(word) for word in NONCOMMITTAL)


def has_placeholder(value):
    return any(word in value for word in PLACEHOLDERS)


def validate(data):
    errors, warnings = [], []
    if not isinstance(data, dict):
        return ["root must be object"], []
    ids = {}
    def text(obj, key, loc):
        value = obj.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{loc}.{key}: nonempty string required")
    def rows(value, loc, nonempty=False):
        if not isinstance(value, list):
            errors.append(f"{loc}: array required")
            return []
        if nonempty and not value:
            errors.append(f"{loc}: nonempty array required")
        result = []
        for i, row in enumerate(value):
            if not isinstance(row, dict):
                errors.append(f"{loc}[{i}]: object required")
            else:
                result.append(row)
        return result
    def indexed(value, loc, nonempty=False):
        result = {}
        for row in rows(value, loc, nonempty):
            text(row, "id", loc)
            ident = row.get("id")
            if isinstance(ident, str) and ident.strip():
                if ident in ids:
                    errors.append(f"duplicate id {ident}: {loc}, {ids[ident]}")
                ids[ident] = loc
                result[ident] = row
        return result
    def strings(obj, key, loc, nonempty=True):
        value = obj.get(key)
        if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
            errors.append(f"{loc}.{key}: string array required")
            return []
        if nonempty and not value:
            errors.append(f"{loc}.{key}: nonempty array required")
        if len(set(value)) != len(value):
            errors.append(f"{loc}.{key}: duplicate reference")
        return value
    def links(obj, key, target, loc, nonempty=True):
        values = strings(obj, key, loc, nonempty)
        for value in values:
            if value not in target:
                errors.append(f"{loc}.{key}: unknown reference {value}")
        return values
    def safe_refs(obj, key):
        value = obj.get(key)
        return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []
    def boolean(obj, key, loc):
        if type(obj.get(key)) is not bool:
            errors.append(f"{loc}.{key}: boolean required")
    meta = data.get("meta")
    if not isinstance(meta, dict):
        errors.append("meta: object required")
        meta = {}
    for key in ("schema_version", "id", "title", "flow_kind"):
        text(meta, key, "meta")
    if meta.get("schema_version") != "1.0":
        errors.append("meta.schema_version: expected 1.0")
    if meta.get("flow_kind") not in {"simple", "workflow", "stateful"}:
        errors.append("meta.flow_kind: expected simple/workflow/stateful")
    if "legacy_source" in meta:
        legacy = meta.get("legacy_source")
        if not isinstance(legacy, dict):
            errors.append("meta.legacy_source: object required")
        else:
            extra = set(legacy) - {"schema_version", "migrated_at", "owner"}
            if extra:
                errors.append(f"meta.legacy_source: unknown keys {sorted(extra)}")
            for key in ("schema_version", "migrated_at", "owner"):
                if not str(legacy.get(key) or "").strip():
                    errors.append(f"meta.legacy_source.{key}: nonempty string required")
            when = str(legacy.get("migrated_at") or "")
            if when and not re.match(r"^\d{4}-\d{2}-\d{2}", when):
                errors.append("meta.legacy_source.migrated_at: expected YYYY-MM-DD（迁移登记的日期）")
    reqs = indexed(data.get("requirements"), "requirements", True)
    tops = indexed(data.get("features"), "features", True)
    leaves = {}
    for ident, top in tops.items():
        for key in ("name", "description"):
            text(top, key, ident)
        children = indexed(top.get("children"), ident + ".children", True)
        leaves.update(children)
    acs = indexed(data.get("acceptance"), "acceptance", True)
    scenes = indexed(data.get("scenarios", []), "scenarios")
    cases = indexed(data.get("testcases"), "testcases", True)
    diagrams = indexed(data.get("diagrams", []), "diagrams")
    obligations = data.get("coverage_obligations")
    if obligations is not None:
        if not isinstance(obligations, list):
            errors.append("coverage_obligations: array required")
        else:
            known_sources = set(reqs) | set(leaves) | set(acs)
            seen_obligations = set()
            for i, ob in enumerate(obligations):
                loc = f"coverage_obligations[{i}]"
                if not isinstance(ob, dict):
                    errors.append(f"{loc}: object required")
                    continue
                extra = set(ob) - {"id", "layer", "kind", "target", "source", "required", "tc_ids", "note"}
                if extra:
                    errors.append(f"{loc}: unknown keys {sorted(extra)}")
                for key in ("id", "layer", "kind", "target", "source"):
                    if not str(ob.get(key) or "").strip():
                        errors.append(f"{loc}.{key}: nonempty string required")
                oid = str(ob.get("id") or "").strip()
                if oid:
                    if oid in seen_obligations:
                        errors.append(f"{loc}.id: duplicate {oid}")
                    seen_obligations.add(oid)
                layer = str(ob.get("layer") or "").strip()
                if layer and layer not in OBLIGATION_LAYERS:
                    errors.append(f"{loc}.layer: expected L1/L2（L3 方法见证、L4 探索预算不属义务）")
                kind = str(ob.get("kind") or "").strip()
                if kind and kind not in OBLIGATION_KINDS:
                    errors.append(f"{loc}.kind: unknown value {kind}（允许 {sorted(OBLIGATION_KINDS)}）")
                target = str(ob.get("target") or "").strip()
                if target and (has_placeholder(target) or is_noncommittal(target)):
                    errors.append(f"{loc}.target: 不得为占位或空泛描述，须落到元素/边界/状态边/条件组合")
                source = str(ob.get("source") or "").strip()
                if source and source not in known_sources:
                    errors.append(f"{loc}.source: unknown reference {source}（须引用存在的 REQ/FP/AC）")
                boolean(ob, "required", loc)
                tc_ids = ob.get("tc_ids", [])
                if not isinstance(tc_ids, list) or any(not isinstance(x, str) for x in tc_ids):
                    errors.append(f"{loc}.tc_ids: string array required")
                    tc_ids = []
                for tid in tc_ids:
                    tc = cases.get(tid)
                    if tc is None:
                        errors.append(f"{loc}.tc_ids: unknown testcase {tid}")
                        continue
                    flags = tc.get("coverage_flags")
                    if isinstance(flags, list) and layer and layer not in flags:
                        errors.append(f"{loc}.tc_ids: {tid} 未声明 {layer}（义务绑定须与该用例声明的层一致）")
    paths, path_scene = {}, {}
    for ident, req in reqs.items():
        for key in ("name", "source", "description", "confirmation"):
            text(req, key, ident)
        if req.get("confirmation") not in {"confirmed", "provisional", "ambiguous"}:
            errors.append(f"{ident}.confirmation: invalid value")
        if not any(ac.get("requirement_id") == ident and ac.get("required") is True for ac in acs.values()):
            errors.append(f"{ident}: no required acceptance")
    for ident, leaf in leaves.items():
        for key in ("name", "description"):
            text(leaf, key, ident)
        links(leaf, "requirement_ids", reqs, ident)
        for api in rows(leaf.get("apis", []), ident + ".apis"):
            for key in ("method", "path", "source"):
                text(api, key, ident + ".apis")
        if not any(ident in tc.get("feature_ids", []) for tc in cases.values() if isinstance(tc.get("feature_ids"), list)):
            warnings.append(f"{ident}: no testcase coverage")
    paths, path_scene = {}, {}
    na_reasons = {kind: [] for kind in PATH_KINDS}
    for ident, scene in scenes.items():
        for key in ("name", "goal"):
            text(scene, key, ident)
        links(scene, "feature_ids", leaves, ident)
        branches = scene.get("paths")
        if not isinstance(branches, dict):
            errors.append(f"{ident}.paths: object required")
            branches = {}
        na = scene.get("not_applicable", {})
        if not isinstance(na, dict):
            errors.append(f"{ident}.not_applicable: object required")
            na = {}
        for kind in PATH_KINDS:
            branch = indexed(branches.get(kind), ident + ".paths." + kind)
            entry = na.get(kind)
            if isinstance(entry, dict):
                extra = set(entry) - {"reason", "business_object", "checked_at"}
                if extra:
                    errors.append(f"{ident}.not_applicable.{kind}: unknown keys {sorted(extra)}")
                reason = entry.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    errors.append(f"{ident}.not_applicable.{kind}.reason: nonempty string required")
                    reason = ""
                else:
                    bo = entry.get("business_object")
                    scene_name = str(scene.get("name") or "")
                    if isinstance(bo, str) and bo.strip():
                        if bo not in reason and not (scene_name and (bo in scene_name or scene_name in bo)):
                            warnings.append(f"{ident}.not_applicable.{kind}.business_object: 未出现在 reason 或场景名「{scene_name}」中，豁免与该场景的关联存疑")
                    else:
                        warnings.append(f"{ident}.not_applicable.{kind}.business_object: 建议给出业务对象以证明豁免针对该场景")
                na_reasons[kind].append((ident, reason))
            elif isinstance(entry, str) and entry.strip():
                warnings.append(f"{ident}.not_applicable.{kind}: 字符串形态已废弃，请升级为对象并补 business_object/checked_at 举证")
                na_reasons[kind].append((ident, entry))
            if not branch and not ((isinstance(entry, dict) and isinstance(entry.get("reason"), str) and entry["reason"].strip()) or (isinstance(entry, str) and entry.strip())):
                warnings.append(f"{ident}.{kind}: no paths or not_applicable reason")
            for path_id, path in branch.items():
                text(path, "description", path_id)
                paths[path_id] = path
                path_scene[path_id] = ident
                if not any(tc.get("path_id") == path_id for tc in cases.values()):
                    warnings.append(f"{path_id}: no testcase coverage")
    for kind in PATH_KINDS:
        entries = na_reasons[kind]
        reasons = [reason for _, reason in entries if reason]
        if len(set(reasons)) < len(reasons):
            duplicated = sorted({reason for reason in reasons if reasons.count(reason) > 1})[0]
            scenes_with = "、".join(sid for sid, reason in entries if reason == duplicated)
            errors.append(f"not_applicable.{kind}: 豁免理由跨场景复用（「{duplicated[:40]}」出现于 {scenes_with}），每场景须独立举证或补真用例，不得用同一句模板批量豁免")
    if meta.get("flow_kind") in {"workflow", "stateful"} and not scenes:
        errors.append("scenarios: required for workflow/stateful design")
    for ident, ac in acs.items():
        for key in ("description", "reason", "oracle", "confirmation"):
            text(ac, key, ident)
        boolean(ac, "required", ident)
        if is_noncommittal(str(ac.get("description") or "")):
            errors.append(f"{ident}.description: 空话，需写出可观测的业务结果")
        if is_noncommittal(str(ac.get("oracle") or "")):
            errors.append(f"{ident}.oracle: 空话，需写出可判定的观测入口或通过标准")
        if has_placeholder(str(ac.get("description") or "")) or has_placeholder(str(ac.get("oracle") or "")):
            errors.append(f"{ident}: description/oracle 含未落实占位内容")
        elements = ac.get("elements")
        if elements is None:
            warnings.append(f"{ident}.elements: 缺少四要素（strict 视为失败）")
        elif not isinstance(elements, dict):
            errors.append(f"{ident}.elements: object required")
        else:
            extra = set(elements) - set(ELEMENT_KEYS)
            if extra:
                errors.append(f"{ident}.elements: unknown keys {sorted(extra)}")
            for key in ELEMENT_KEYS:
                value = elements.get(key)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"{ident}.elements.{key}: nonempty string required")
                elif is_noncommittal(value):
                    errors.append(f"{ident}.elements.{key}: 空话，需具体到可观测对象")
                elif has_placeholder(value):
                    errors.append(f"{ident}.elements.{key}: 含未落实占位内容")
        if ac.get("requirement_id") not in reqs:
            errors.append(f"{ident}.requirement_id: unknown reference")
        if ac.get("confirmation") not in {"confirmed", "provisional", "ambiguous"}:
            errors.append(f"{ident}.confirmation: invalid value")
        if ac.get("case_mode") not in {"AND", "OR"}:
            errors.append(f"{ident}.case_mode: expected AND/OR")
        if ac.get("case_mode") == "OR":
            text(ac, "alternative_reason", ident)
        for case_id in links(ac, "case_ids", cases, ident):
            tc = cases.get(case_id, {})
            if ac.get("required") and tc.get("required") is not True:
                errors.append(f"{ident}: required acceptance uses optional case {case_id}")
            if ident not in safe_refs(tc, "acceptance_ids"):
                errors.append(f"{ident}: acceptance reverse reference missing in {case_id}")
    for ident, tc in cases.items():
        for key in ("title", "classification_reason", "role", "cleanup"):
            text(tc, key, ident)
        boolean(tc, "required", ident)
        if has_placeholder(str(tc.get("classification_reason") or "")):
            errors.append(f"{ident}.classification_reason: 含未落实占位内容")
        if "failure_impact" in tc:
            impact = str(tc.get("failure_impact") or "")
            if not impact.strip():
                errors.append(f"{ident}.failure_impact: 非空字符串 required（写该用例失败时的业务影响；不填则整个字段不写）")
            elif has_placeholder(impact):
                errors.append(f"{ident}.failure_impact: 含未落实占位内容")
        reason_text = str(tc.get("classification_reason") or "")
        if any(word in reason_text for word in METHOD_CLAIMS):
            if not isinstance(tc.get("data"), dict) or not tc.get("data"):
                errors.append(f"{ident}.data: 声称使用设计方法但未给具体取值或状态")
        feature_ids = links(tc, "feature_ids", leaves, ident)
        acceptance_ids = links(tc, "acceptance_ids", acs, ident)
        feature_reqs = {r for fp in feature_ids for r in safe_refs(leaves.get(fp, {}), "requirement_ids")}
        for ac_id in acceptance_ids:
            if ac_id in acs and acs[ac_id].get("requirement_id") not in feature_reqs:
                errors.append(f"{ident}: acceptance requirement does not match feature")
        if tc.get("required"):
            for ac_id in acceptance_ids:
                if ac_id in acs and ident not in safe_refs(acs[ac_id], "case_ids"):
                    errors.append(f"{ident}: required case not in acceptance {ac_id}")
        if tc.get("layer") not in LAYERS:
            errors.append(f"{ident}.layer: invalid value")
        for key, allowed in (("attributes", ATTRIBUTES), ("suites", SUITES)):
            if any(x not in allowed for x in strings(tc, key, ident)):
                errors.append(f"{ident}.{key}: invalid value")
        if tc.get("priority") not in {"P0", "P1", "P2"}:
            errors.append(f"{ident}.priority: invalid value")
        if tc.get("dependency_mode") not in {"real", "sandbox", "mock", "replay"}:
            errors.append(f"{ident}.dependency_mode: invalid value")
        strings(tc, "preconditions", ident)
        if not isinstance(tc.get("data"), dict):
            errors.append(f"{ident}.data: object required")
        for step in rows(tc.get("steps"), ident + ".steps", True):
            for key in ("action", "expected"):
                text(step, key, ident + ".steps")
        for assertion in rows(tc.get("assertions"), ident + ".assertions", True):
            for key in ("check", "oracle"):
                text(assertion, key, ident + ".assertions")
            if "expect" not in assertion:
                errors.append(f"{ident}.assertions.expect: required")
            if is_noncommittal(str(assertion.get("check") or "")):
                errors.append(f"{ident}.assertions.check: 空话，需写出被验证的具体对象或行为")
            if is_noncommittal(str(assertion.get("oracle") or "")):
                errors.append(f"{ident}.assertions.oracle: 空话，需写出观测入口")
            if isinstance(assertion.get("expect"), str) and has_placeholder(assertion["expect"]):
                errors.append(f"{ident}.assertions.expect: 含未落实占位内容")
            if "basis" in assertion:
                basis = str(assertion.get("basis") or "")
                if not basis.strip():
                    errors.append(f"{ident}.assertions.basis: 非空字符串 required（写该断言预期值的独立依据来源；不填则整个字段不写）")
                elif has_placeholder(basis):
                    errors.append(f"{ident}.assertions.basis: 含未落实占位内容")
        scene_id, path_id = tc.get("scenario_id"), tc.get("path_id")
        if scene_id is not None or path_id is not None:
            if not isinstance(scene_id, str) or scene_id not in scenes:
                errors.append(f"{ident}.scenario_id: unknown reference {scene_id}")
            if not isinstance(path_id, str) or path_id not in paths or path_scene.get(path_id) != scene_id:
                errors.append(f"{ident}.path_id: unknown/mismatched reference {path_id}")
            if scene_id in scenes and not set(feature_ids).issubset(set(safe_refs(scenes[scene_id], "feature_ids"))):
                errors.append(f"{ident}: feature not included in scenario")
        elif meta.get("flow_kind") in {"workflow", "stateful"}:
            errors.append(f"{ident}: scenario_id and path_id required")
    for ident, diagram in diagrams.items():
        links(diagram, "scenario_ids", scenes, ident)
        text(diagram, "mermaid", ident)
        if "```" in str(diagram.get("mermaid", "")):
            errors.append(f"{ident}.mermaid: no code fence allowed")
    applicability = data.get("applicability")
    if applicability is None:
        warnings.append("applicability: 缺少逐类裁定矩阵（strict 视为失败）")
    elif not isinstance(applicability, dict):
        errors.append("applicability: object required")
    else:
        for key, entry in applicability.items():
            if key not in ATTRIBUTES:
                errors.append(f"applicability.{key}: unknown test type")
                continue
            if not isinstance(entry, dict):
                errors.append(f"applicability.{key}: object required")
                continue
            state = entry.get("state")
            if state not in APPLICABILITY_STATES:
                errors.append(f"applicability.{key}.state: invalid value")
            if state in {"not_applicable", "deferred"} and not str(entry.get("reason") or "").strip():
                errors.append(f"applicability.{key}.reason: required for {state}")
        missing = sorted(set(ATTRIBUTES) - set(applicability))
        if missing:
            # v1.55 R1：缺类仍是告警（S0 层只管结构与引用合法）；九类全裁的**强制**
            # 在 coverage_matrix 的维度下限层落地（dimension_gaps 计入退出码）——
            # 访谈任务实测"缺 usability/content 仍可交付"，强制点必须在覆盖层而非结构层。
            warnings.append(f"applicability: 未裁定类型 {missing}，九类逐类裁定为交付前置"
                            "（coverage_matrix 将按 dimension_gaps 阻断），每类都要给出 state")
    if cases:
        smoke = sum(1 for tc in cases.values() if "smoke" in safe_refs(tc, "suites"))
        if smoke / len(cases) > 0.5:
            warnings.append(f"suites: smoke 占 {smoke}/{len(cases)}，冒烟应聚焦入口可达与核心展示，不宜过半")
    gaps = data.get("coverage_gaps")
    if gaps is not None:
        if not isinstance(gaps, list):
            errors.append("coverage_gaps: array required")
        else:
            seen_gaps = set()
            for i, gap in enumerate(gaps):
                loc = f"coverage_gaps[{i}]"
                if not isinstance(gap, dict):
                    errors.append(f"{loc}: object required")
                    continue
                for key in ("gap_id", "kind", "target", "reason", "obligation"):
                    if not str(gap.get(key) or "").strip():
                        errors.append(f"{loc}.{key}: nonempty string required")
                gid = str(gap.get("gap_id") or "")
                if gid:
                    if not GAP_ID_RE.match(gid):
                        errors.append(f"{loc}.gap_id: expected GAP-NN")
                    if gid in seen_gaps:
                        errors.append(f"{loc}.gap_id: duplicate {gid}")
                    seen_gaps.add(gid)
                kind = gap.get("kind")
                if kind and kind not in GAP_KINDS:
                    errors.append(f"{loc}.kind: unknown value {kind}（允许 {sorted(GAP_KINDS)}）")
                if has_placeholder(str(gap.get("obligation") or "")):
                    errors.append(f"{loc}.obligation: 含占位词，须写明补齐动作或责任方")
                extra = set(gap) - {"gap_id", "kind", "target", "reason", "obligation",
                                    "severity", "required", "status", "closed_by"}
                if extra:
                    errors.append(f"{loc}: unknown keys {sorted(extra)}")
                if "required" in gap and type(gap["required"]) is not bool:
                    errors.append(f"{loc}.required: boolean required")
                if "status" in gap and gap["status"] not in {"open", "in_progress", "closed"}:
                    errors.append(f"{loc}.status: expected open/in_progress/closed")
                if "closed_by" in gap and not isinstance(gap["closed_by"], dict):
                    errors.append(f"{loc}.closed_by: object required（须给出证据或补测用例）")
    # 覆盖方向地图（C01–C14，可选）：定向查漏，不设条数指标。
    directions = data.get("coverage_directions")
    if directions is not None:
        if not isinstance(directions, list):
            errors.append("coverage_directions: array required")
        else:
            seen_dir = set()
            for i, row in enumerate(directions):
                loc = f"coverage_directions[{i}]"
                if not isinstance(row, dict):
                    errors.append(f"{loc}: object required")
                    continue
                extra = set(row) - {"id", "state", "reason", "tc_ids", "note"}
                if extra:
                    errors.append(f"{loc}: unknown keys {sorted(extra)}")
                cid = str(row.get("id") or "").strip()
                if not cid:
                    errors.append(f"{loc}.id: nonempty string required")
                elif cid not in COVERAGE_DIRECTIONS:
                    errors.append(f"{loc}.id: unknown direction {cid}（允许 {sorted(COVERAGE_DIRECTIONS)}）")
                elif cid in seen_dir:
                    errors.append(f"{loc}.id: duplicate {cid}")
                else:
                    seen_dir.add(cid)
                state = row.get("state")
                if state not in COVERAGE_DIRECTION_STATES:
                    errors.append(f"{loc}.state: expected covered/pending/not_applicable，got {state!r}")
                reason = str(row.get("reason") or "").strip()
                if state in {"pending", "not_applicable"} and not reason:
                    errors.append(f"{loc}.reason: required for {state}（查漏地图的待补充/不适用必须写明原因）")
                if reason and has_placeholder(reason):
                    errors.append(f"{loc}.reason: 含占位词，须写明具体原因")
                tc_ids = row.get("tc_ids")
                if state == "covered":
                    if not isinstance(tc_ids, list) or not tc_ids or any(not isinstance(x, str) or not x.strip() for x in tc_ids):
                        errors.append(f"{loc}.tc_ids: covered 须绑定至少一条已存在的 TC（去过不算测过）")
                    else:
                        for tid in tc_ids:
                            if tid not in cases:
                                errors.append(f"{loc}.tc_ids: unknown testcase {tid}")
                elif tc_ids is not None and (not isinstance(tc_ids, list) or any(not isinstance(x, str) for x in tc_ids)):
                    errors.append(f"{loc}.tc_ids: string array required")
            missing_dirs = sorted(set(COVERAGE_DIRECTIONS) - seen_dir)
            if missing_dirs:
                warnings.append(
                    "coverage_directions: 未登记方向 "
                    + "、".join(missing_dirs)
                    + "；查漏地图不完整，缺方向按未看对待（不强制补全，但缺口须显式存在）")
    # 验证建议（V 层，可选；评审侧经 review_bridge 透传）：行业方法建议、材料未给规则。
    v_sugg = data.get("verification_suggestions")
    if v_sugg is not None:
        if not isinstance(v_sugg, list):
            errors.append("verification_suggestions: array required")
        else:
            seen_v = set()
            for i, row in enumerate(v_sugg):
                loc = f"verification_suggestions[{i}]"
                if not isinstance(row, dict):
                    errors.append(f"{loc}: object required")
                    continue
                extra = set(row) - {"id", "feature_id", "suggestion", "basis", "note"}
                if extra:
                    errors.append(f"{loc}: unknown keys {sorted(extra)}")
                for key in ("id", "feature_id", "suggestion", "basis"):
                    if not str(row.get(key) or "").strip():
                        errors.append(f"{loc}.{key}: nonempty string required")
                vid = str(row.get("id") or "").strip()
                if vid:
                    if not VERIFICATION_ID_RE.match(vid):
                        errors.append(f"{loc}.id: expected ^V-\\d{{2,}}$, got {vid!r}")
                    if vid in seen_v:
                        errors.append(f"{loc}.id: duplicate {vid}")
                    seen_v.add(vid)
                fid = str(row.get("feature_id") or "").strip()
                if fid and fid not in leaves:
                    errors.append(f"{loc}.feature_id: unknown reference {fid}")
    stats = {"requirements": len(reqs), "functions": len(tops), "feature_points": len(leaves), "acceptance": len(acs), "scenarios": len(scenes), "testcases": len(cases)}
    if "stats" in meta and meta["stats"] != stats:
        errors.append(f"meta.stats mismatch; computed {stats}")
    return errors, warnings


VALIDATOR_VERSION = "1.0"
RULES_VERSION = "case-data-rules/1.0"
CONTRACT_VERSION = "case-data-contract/1.0"


def validation_fingerprint(data, environment=None, rules_version=RULES_VERSION,
                            contract_version=CONTRACT_VERSION):
    """增量校验复用键：输入、校验器版本、规则、契约与运行环境任一变化即失效。"""
    payload = {"input": data, "validator_version": VALIDATOR_VERSION,
               "rules_version": rules_version, "contract_version": contract_version,
               "environment": environment}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _cache_integrity(key, errors, warnings):
    raw = json.dumps({"key": key, "errors": errors, "warnings": warnings},
                     ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def validate_cached(data, cache=None, flags=None, environment=None,
                    rules_version=RULES_VERSION, contract_version=CONTRACT_VERSION):
    """确定性结构校验的增量复用：仅当全部依赖未变且缓存完整性成立时复用，否则重跑。"""
    from efficiency_policy import is_enabled
    key = validation_fingerprint(data, environment, rules_version, contract_version)
    if not is_enabled(flags, "incremental_validation") or not isinstance(cache, dict):
        errors, warnings = validate(data)
        return errors, warnings, {"reused": False, "key": key,
                                  "reason": "incremental_validation 未启用或未提供缓存，完整重新校验"}
    record = cache.get(key)
    if isinstance(record, dict) and isinstance(record.get("errors"), list) \
            and isinstance(record.get("warnings"), list) \
            and record.get("integrity") == _cache_integrity(key, record["errors"], record["warnings"]):
        return list(record["errors"]), list(record["warnings"]), {
            "reused": True, "key": key, "reason": "输入/校验器版本/规则/契约/环境均未变化且完整性通过"}
    errors, warnings = validate(data)
    cache[key] = {"errors": list(errors), "warnings": list(warnings),
                  "validator_version": VALIDATOR_VERSION, "rules_version": rules_version,
                  "contract_version": contract_version,
                  "integrity": _cache_integrity(key, errors, warnings)}
    return errors, warnings, {"reused": False, "key": key, "reason": "首次或依赖变化/缓存完整性失效，重新校验"}


def _substitute(value, params, loc):
    if isinstance(value, str):
        def repl(match):
            key = match.group(1)
            if key not in params:
                raise ValueError(f"{loc}: 参数占位符未提供 {key}")
            return str(params[key])
        return PLACEHOLDER_RE.sub(repl, value)
    if isinstance(value, list):
        return [_substitute(item, params, loc) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, params, loc) for key, item in value.items()}
    return value


def _has_unresolved_placeholder(value):
    if isinstance(value, str):
        return bool(PLACEHOLDER_RE.search(value)) or "{{" in value
    if isinstance(value, list):
        return any(_has_unresolved_placeholder(item) for item in value)
    if isinstance(value, dict):
        return any(_has_unresolved_placeholder(item) for item in value.values())
    return False


def expand_parameterized(data, flags=None):
    """把 parameterized 变体定义确定性展开为独立编号的正式用例（唯一事实源仍是展开后的 testcases）。

    parameterized 每项：{id, base_id 或 template(完整 testcase), variants:[{variant_id, params, overrides}]}。
    - 编号由模板 id + variant_id 决定，不受参数声明顺序影响；
    - 每个变体独立克隆、独立预期/断言（overrides 可替换），不合并不同预期；
    - 展开后移除 parameterized，并用原 validate 规则校验展开结果。
    """
    from efficiency_policy import is_enabled
    if not isinstance(data, dict):
        raise ValueError("设计文档必须是对象")
    specs = data.get("parameterized")
    if specs is None:
        return copy.deepcopy(data)
    if not is_enabled(flags, "parameterized_design"):
        raise ValueError("parameterized_design 未启用：回退为逐条书写独立正式用例，不展开参数化设计")
    if not isinstance(specs, list) or not specs:
        raise ValueError("parameterized 必须是非空数组")
    doc = copy.deepcopy(data)
    cases = doc.get("testcases")
    if not isinstance(cases, list):
        raise ValueError("testcases 必须是数组")
    by_id = {c.get("id"): c for c in cases if isinstance(c, dict) and c.get("id")}
    existing = set(by_id)
    for s_i, spec in enumerate(specs):
        loc = f"parameterized[{s_i}]"
        if not isinstance(spec, dict):
            raise ValueError(f"{loc} 必须是对象")
        base_id = str(spec.get("base_id") or "").strip()
        template = spec.get("template")
        if template is None:
            if base_id not in by_id:
                raise ValueError(f"{loc}.base_id 不存在：{base_id!r}")
            template = by_id[base_id]
        if not isinstance(template, dict) or not str(template.get("id") or base_id).strip():
            raise ValueError(f"{loc} 需要 base_id 或带 id 的 template")
        template_id = str(template.get("id") or base_id).strip()
        variants = spec.get("variants")
        if not isinstance(variants, list) or not variants:
            raise ValueError(f"{loc}.variants 必须是非空数组")
        for v_i, variant in enumerate(variants):
            vloc = f"{loc}.variants[{v_i}]"
            if not isinstance(variant, dict):
                raise ValueError(f"{vloc} 必须是对象")
            vid = str(variant.get("variant_id") or "").strip()
            if not vid or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", vid):
                raise ValueError(f"{vloc}.variant_id 必须是 1-40 位字母/数字/下划线/连字符")
            params = variant.get("params") or {}
            overrides = variant.get("overrides") or {}
            if not isinstance(params, dict):
                raise ValueError(f"{vloc}.params 必须是对象")
            if not isinstance(overrides, dict):
                raise ValueError(f"{vloc}.overrides 必须是对象")
            if "id" in overrides:
                raise ValueError(f"{vloc}.overrides 不得覆盖 id（编号由模板与 variant_id 决定）")
            new_id = f"{template_id}-{vid}"
            if new_id in existing:
                raise ValueError(f"{vloc}: 展开后用例编号重复 {new_id}")
            row = _substitute(copy.deepcopy(template), params, vloc)
            for key, value in overrides.items():
                if isinstance(value, dict) and isinstance(row.get(key), dict):
                    merged = dict(row[key])
                    merged.update(value)
                    row[key] = merged
                else:
                    row[key] = copy.deepcopy(value)
            row["id"] = new_id
            if _has_unresolved_placeholder(row):
                raise ValueError(f"{vloc}: 展开后仍有未替换的 {{{{参数}}}} 占位符")
            # 验收条目已引用模板/基用例时，自动把各变体编号纳入同一验收义务，
            # 避免参数化设计再手写一遍展开后的用例编号（不把参数化变成第二套正式用例）。
            ac_rows = doc.get("acceptance")
            anchors = {x for x in (base_id, template_id) if x}
            if isinstance(ac_rows, list):
                for ac_row in ac_rows:
                    if isinstance(ac_row, dict) and isinstance(ac_row.get("case_ids"), list) \
                            and anchors & set(ac_row["case_ids"]) and new_id not in ac_row["case_ids"]:
                        ac_row["case_ids"].append(new_id)
            cases.append(row)
            existing.add(new_id)
    doc.pop("parameterized", None)
    return doc


def load(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    if Path(path).suffix.lower() in {".yaml", ".yml"}:
        import yaml
        return yaml.safe_load(text)
    return json.loads(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("validate")
    check.add_argument("input")
    check.add_argument("--strict", action="store_true")
    check.add_argument("--cache", help="增量结构校验缓存 JSON 路径（仅在依赖未变且完整性成立时复用）")
    check.add_argument("--environment", help="当前运行环境标识（进入增量校验复用键）")
    check.add_argument("--feature-flags", dest="feature_flags", help="feature_flags JSON 字符串或文件")
    convert = sub.add_parser("to-yaml")
    convert.add_argument("input")
    convert.add_argument("output")
    compare = sub.add_parser("diff")
    compare.add_argument("left")
    compare.add_argument("right")
    expand = sub.add_parser("expand")
    expand.add_argument("input")
    expand.add_argument("output")
    expand.add_argument("--feature-flags", dest="feature_flags", help="feature_flags JSON 字符串或文件")
    args = parser.parse_args()
    try:
        def read_flags():
            if not getattr(args, "feature_flags", None):
                return None
            fp = Path(args.feature_flags)
            return json.loads(fp.read_text(encoding="utf-8-sig") if fp.is_file() else args.feature_flags)
        if args.command == "validate":
            flags = read_flags()
            cache = {}
            cache_path = Path(args.cache) if args.cache else None
            if cache_path is not None and cache_path.is_file():
                cache = json.loads(cache_path.read_text(encoding="utf-8-sig"))
                if not isinstance(cache, dict):
                    raise ValueError("校验缓存必须是对象")
            errors, warnings, cache_info = validate_cached(load(args.input), cache, flags, args.environment)
            if cache_path is not None:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"errors": errors, "warnings": warnings, "cache": cache_info,
                              "scope": "design structure only; no execution verdict"}, ensure_ascii=True))
            return int(bool(errors or (args.strict and warnings)))
        if args.command == "diff":
            same = load(args.left) == load(args.right)
            print("SAME" if same else "DIFFERENT")
            return 0 if same else 1
        if args.command == "expand":
            source = load(args.input)
            original = len(source.get("testcases") or []) if isinstance(source, dict) else 0
            expanded = expand_parameterized(source, read_flags())
            errors, warnings = validate(expanded)
            if errors:
                print(json.dumps({"errors": errors}, ensure_ascii=True))
                return 1
            output = Path(args.output)
            if not output.parent.is_dir():
                raise ValueError("output parent directory must exist")
            output.write_text(json.dumps(expanded, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"input_testcases": original,
                              "output_testcases": len(expanded.get("testcases") or []),
                              "warnings": warnings, "scope": "expand only; no execution verdict"}, ensure_ascii=True))
            return 0
        if Path(args.input).suffix.lower() != ".json":
            raise ValueError("to-yaml source must be JSON")
        if Path(args.output).suffix.lower() not in {".yaml", ".yml"}:
            raise ValueError("to-yaml output must be YAML")
        data = load(args.input)
        errors, warnings = validate(data)
        if errors:
            print(json.dumps({"errors": errors}, ensure_ascii=True))
            return 1
        import yaml
        class Dumper(yaml.SafeDumper):
            pass
        def represent_string(dumper, value):
            style = "|" if "\n" in value else '"'
            return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)
        Dumper.add_representer(str, represent_string)
        output = Path(args.output)
        if not output.parent.is_dir():
            raise ValueError("output parent directory must exist")
        with output.open("w", encoding="utf-8", newline="\n") as stream:
            yaml.dump(data, stream, Dumper=Dumper, allow_unicode=True, sort_keys=False)
        print("YAML generated; validate both formats and diff before delivery")
        return 0
    except Exception as exc:
        print(f"Input/tool error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
