#!/usr/bin/env python3
"""统一缺口视图（v1.62 增量1，只读派生）。

把四处门禁的缺口输出聚合成**一份派生视图**，按三类分账呈现：

- ``uncovered``    应覆盖未覆盖（真缺口）：coverage 的 missing_layers/dimension_gaps/gaps、
                   state 的 uncovered_cells/value_gaps、exploration 的 ready/missing_views、
                   attack 的 gaps；
- ``unconfirmed``  未确认：applicability 的 deferred/insufficient_evidence、
                   exploration 的 acknowledged_unexplored（承认未探索）；
- ``not_applicable`` 不适用：state 的 excluded_cells、applicability 的 not_applicable，
                    各自附既有举证理由。

**只读聚合**：本脚本不判缺陷、不设结论上限、不改任何门禁判定；它只是把既有单源
投影成一张表，避免"缺口散在四处、无人能一眼看全"。所有条目的 ``gap_id`` 稳定
（由来源门禁 + 种类 + 目标派生），可复算、可追溯。

req_issue 机械汇入（增量1-1）：applicability 中裁定为 deferred/insufficient_evidence
且原因属"需求未定义"类时，生成**需求问题候选**（``--emit-req-issues`` 落盘）。
候选只是"需求评审待确认事项"，不判产品缺陷——两账不混。

用法：
    python scripts/gap_view.py --workspace <dir> [--out gap-view.json]
    python scripts/gap_view.py --coverage coverage-matrix.json --state state-matrix.json \\
        --exploration exploration-gate.json --attack attack-coverage.json \\
        --cases cases-xxx.json [--emit-req-issues req-issue-candidates.json]

退出码：0=正常（缺产物只披露不报错）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "gap_view/1.0"

# 缺产物时在 workspace 中查找的默认文件名（与既有单源产物同名，不另造）
DEFAULT_FILES = {
    "coverage": "coverage-matrix.json",
    "state": "state-matrix.json",
    "exploration": "exploration-gate.json",
    "attack": "attack-coverage.json",
    "change_impact": "change-impact.json",
}

# "原因属需求未定义"的关键词。只认这些措辞，避免把环境/授权原因误记成需求问题。
DEFAULT_REQ_ISSUE_KEYWORDS = (
    "需求未定义", "需求未明确", "需求缺失", "需求未说明", "需求矛盾",
    "需求未规定", "未提供需求", "需求空白", "需求含糊",
)


def _load(path):
    """读 JSON；缺失返回 None（缺产物属披露项，不是错误）。"""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"输入解析失败 {p}: {exc}") from exc


def _gap_id(gate, kind, target):
    """稳定 id：同一门禁、同一类、同一目标永远得到同一 id，便于跨轮对账。"""
    raw = f"{gate}\x00{kind}\x00{target}".encode("utf-8")
    return "GAP-" + hashlib.sha256(raw).hexdigest()[:12]


def _entry(bucket, gate, kind, target, reason, **extra):
    return {
        "gap_id": _gap_id(gate, kind, target),
        "bucket": bucket,
        "source_gate": gate,
        "kind": kind,
        "target": str(target),
        "reason": str(reason or ""),
        "tool_version": TOOL_VERSION,
        **extra,
    }


def _coverage_entries(matrix):
    """coverage_matrix 缺口 → uncovered。L4 探索层不计（missing_layers 只含 L1-L3）。"""
    if not matrix:
        return []
    out = []
    for lid in matrix.get("missing_layers") or []:
        out.append(_entry("uncovered", "coverage", "missing_layer", lid,
                          f"覆盖层 {lid} 未达见证要求"))
    for gap in matrix.get("gaps") or []:
        if gap.get("state") in {"deferred", "insufficient_evidence"}:
            # 已登记为"未确认"的登记缺口不进真缺口，归未确认（避免两类混账）
            out.append(_entry("unconfirmed", "coverage", gap.get("kind") or "registered_gap",
                              gap.get("target"), gap.get("reason"),
                              layer=gap.get("layer"), registered_gap_id=gap.get("gap_id")))
        else:
            out.append(_entry("uncovered", "coverage", gap.get("kind") or "gap",
                              gap.get("target"), gap.get("reason"),
                              layer=gap.get("layer")))
    return out


def _state_entries(matrix):
    if not matrix:
        return []
    out = []
    for cell in matrix.get("uncovered_cells") or []:
        out.append(_entry("uncovered", "state", "cell_uncovered", cell.get("cell_id"),
                          "状态格点未执行且未豁免", values=cell.get("values")))
    for gap in matrix.get("value_gaps") or []:
        out.append(_entry("uncovered", "state", "value_never_exercised",
                          f"{gap.get('dimension')}={gap.get('value')}",
                          "该取值从未出现在已覆盖/已豁免格点"))
    for cell in matrix.get("excluded_cells") or []:
        out.append(_entry("not_applicable", "state", "cell_excluded", cell.get("cell_id"),
                          cell.get("reason") or "", values=cell.get("values")))
    return out


def _exploration_entries(gate_payload):
    """exploration-gate.json 形如 {"gate": {...}}；兼容直接给 gate 对象。"""
    if not gate_payload:
        return []
    gate = gate_payload.get("gate") if isinstance(gate_payload.get("gate"), dict) else gate_payload
    out = []
    for ident in gate.get("ready") or []:
        out.append(_entry("uncovered", "exploration", "ready_not_run", ident,
                          "候选未执行且未登记承认项"))
    for view in gate.get("missing_views") or []:
        out.append(_entry("uncovered", "exploration", "missing_view", view,
                          "必查视角没有执行条目"))
    for item in gate.get("acknowledged_unexplored") or []:
        out.append(_entry("unconfirmed", "exploration", "acknowledged_unexplored",
                          item.get("id"), item.get("next_action") or "已承认未探索",
                          owner=item.get("owner"), risk=item.get("risk")))
    return out


def _attack_entries(payload):
    if not payload:
        return []
    out = []
    for gap in payload.get("gaps") or []:
        out.append(_entry("uncovered", "attack", gap.get("code") or "gap",
                          gap.get("surface") or gap.get("target") or gap.get("role") or "",
                          gap.get("message") or ""))
    # notices 是披露（不弱化结论），不进三类缺口；计入披露计数即可
    return out


def _change_impact_entries(payload):
    """change_impact 的 dirty 待重跑与"影响需求无用例"。

    两条口径（与 gate/台账既有语义一致，不新增规则）：
    - dirty 只是标记 + 既有 rerun_candidate 义务输入，重跑 PASS 不覆盖未闭环首败；
    - 同签名重跑按 iteration_delta 规则计重放、不计新增，标脏不是刷增量通道。
    """
    if not payload:
        return []
    out = []
    for cid in payload.get("dirty_case_ids") or []:
        out.append(_entry("unconfirmed", "change_impact", "dirty_case_rerun_pending", cid,
                          "需求变更标脏，重跑义务尚未确认处置"))
    for rid in payload.get("uncovered_impacted_requirements") or []:
        out.append(_entry("uncovered", "change_impact", "impacted_requirement_without_case", rid,
                          "变更影响到的需求没有任何用例承接"))
    return out


def _applicability_entries(cases, keywords):
    """四态适用性分账 + req_issue 候选。

    not_applicable → not_applicable（附 reason）；
    deferred/insufficient_evidence → unconfirmed；
    其中 reason 命中"需求未定义"关键词的，额外产出需求问题候选。
    """
    if not cases:
        return [], []
    applicability = cases.get("applicability")
    if not isinstance(applicability, dict):
        return [], []
    entries, candidates = [], []
    for key, value in applicability.items():
        if not isinstance(value, dict):
            continue
        state = value.get("state")
        reason = str(value.get("reason") or "")
        if state == "not_applicable":
            entries.append(_entry("not_applicable", "applicability", "attribute_not_applicable",
                                  key, reason, attribute=key))
        elif state in {"deferred", "insufficient_evidence"}:
            no_reason = not reason.strip()
            if no_reason:
                # 无原因的未确认项不得静默跳过：显式列示，保住"空格可枚举"。
                # 是否收紧 reason 校验属契约口径改动（须升版本），本视图不擅自收紧。
                entries.append(_entry("unconfirmed", "applicability",
                                      f"attribute_{state}_no_reason", key,
                                      "适用性裁定为未确认但未给原因",
                                      attribute=key, no_reason=True,
                                      disposition="未确认（无原因，未汇入 req_issue）"))
            else:
                entries.append(_entry("unconfirmed", "applicability", f"attribute_{state}",
                                      key, reason, attribute=key, no_reason=False))
                hit = next((kw for kw in keywords if kw in reason), None)
                if hit:
                    candidates.append({
                        "id": "REQISSUE-" + hashlib.sha256(
                            f"{key}\x00{reason}".encode("utf-8")).hexdigest()[:10],
                        "source": "req_issue",
                        "attribute": key,
                        "state": state,
                        "reason": reason,
                        "matched_keyword": hit,
                        "requirement_refs": list(value.get("requirement_ids") or []),
                        "note": "需求问题候选：进需求评审待确认，不判产品缺陷",
                    })
    return entries, candidates


ATTR_PREFIXES = ("gap:", "attack_surface:", "weak_assertion:", "unreachable:")


def _frontier_from_exploration(gate_payload):
    """探索门禁 next_actions.frontier：已见/未见状态指纹（增量5 汇入本视图）。"""
    if not gate_payload:
        return None
    gate = gate_payload.get("gate") if isinstance(gate_payload.get("gate"), dict) else gate_payload
    actions = gate.get("next_actions")
    frontier = actions.get("frontier") if isinstance(actions, dict) else None
    return frontier if isinstance(frontier, dict) else None


def _attribution_check(payload, known_gap_ids):
    """校验漏网归因的反查链接（runbook-gates §5「漏网归因」）。

    归因只是补充说明，不是翻案：无效条目进 attribution_gaps 如实披露，不判缺陷。
    """
    if not payload:
        return [], []
    rows = payload.get("attributions") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return [], [{"defect_id": "", "missed_by": "",
                     "reason": "attributions 必须为数组"}]
    resolved, gaps = [], []
    for row in rows:
        if not isinstance(row, dict):
            gaps.append({"defect_id": "", "missed_by": "",
                         "reason": "归因条目必须为对象"})
            continue
        defect = str(row.get("defect_id") or "").strip()
        missed = str(row.get("missed_by") or "").strip()
        if not defect:
            gaps.append({"defect_id": "", "missed_by": missed, "reason": "缺 defect_id"})
            continue
        if not missed.startswith(ATTR_PREFIXES):
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": "missed_by 须为 gap:/attack_surface:/weak_assertion:/unreachable: 之一"})
            continue
        kind, _, ref = missed.partition(":")
        ref = ref.strip()
        if not ref:
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": f"{kind} 归因缺反查值"})
        elif kind == "gap" and ref not in known_gap_ids:
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": "反查失败：统一缺口视图内没有这个 gap_id"})
        elif kind == "weak_assertion" and not ref.startswith("AS-"):
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": "弱断言编号须以 AS- 开头"})
        else:
            resolved.append({**row, "kind": kind, "ref": ref})
    return resolved, gaps


def build(coverage=None, state=None, exploration=None, attack=None, cases=None,
          change_impact=None, attribution=None, oracle_cross=None,
          keywords=DEFAULT_REQ_ISSUE_KEYWORDS):
    entries = []
    entries += _coverage_entries(coverage)
    entries += _state_entries(state)
    entries += _exploration_entries(exploration)
    entries += _attack_entries(attack)
    entries += _change_impact_entries(change_impact)
    app_entries, req_issue_candidates = _applicability_entries(cases, keywords)
    entries += app_entries

    buckets = {"uncovered": [], "unconfirmed": [], "not_applicable": []}
    for item in entries:
        buckets.setdefault(item["bucket"], []).append(item)

    attributions, attribution_gaps = _attribution_check(
        attribution, {item["gap_id"] for item in entries})
    # 归因回填：命中的缺口挂上缺陷 id（只增标注，不改分账类别——分类修正归裁决）
    linked = {}
    for row in attributions:
        if row.get("kind") == "gap":
            linked.setdefault(row["ref"], []).append(row.get("defect_id"))
    for item in entries:
        if item["gap_id"] in linked:
            item["linked_defects"] = linked[item["gap_id"]]
            # 方案"缺口分类修正"的回填形态：只给建议，不自动改分账——分类修正属裁决
            item["reclassification_suggestion"] = (
                "该缺口有漏网缺陷归因，建议裁决复核其应覆盖/未确认/不适用分账")
    frontier = _frontier_from_exploration(exploration)

    sources_present = {
        "coverage": coverage is not None,
        "state": state is not None,
        "exploration": exploration is not None,
        "attack": attack is not None,
        "change_impact": change_impact is not None,
        "cases": cases is not None,
    }
    missing_sources = [name for name, present in sources_present.items() if not present]
    disclosure = []
    if missing_sources:
        disclosure.append("以下来源产物缺失，对应缺口未纳入本视图：" + "、".join(missing_sources))
    if attack and attack.get("notices"):
        disclosure.append(f"attack 门禁另有 {len(attack['notices'])} 条披露（不弱化结论），"
                          "不计入三类缺口")
    unconfirmed_without_req_issue = [
        e for e in buckets["unconfirmed"]
        if e["source_gate"] == "applicability" and not e.get("no_reason")
        and not any(c["attribute"] == e.get("attribute") for c in req_issue_candidates)
    ]
    if unconfirmed_without_req_issue:
        disclosure.append(
            f"{len(unconfirmed_without_req_issue)} 项未确认的适用性裁定原因不属需求未定义"
            "（可能是环境/授权/数据原因），未生成需求问题候选")
    no_reason_items = [e for e in buckets["unconfirmed"] if e.get("no_reason")]
    if no_reason_items:
        disclosure.append(
            f"{len(no_reason_items)} 项适用性裁定为未确认但无原因，已显式列作"
            "「未确认（无原因，未汇入 req_issue）」："
            + "、".join(str(e.get("attribute") or e["target"]) for e in no_reason_items))
    if attribution_gaps:
        disclosure.append(f"{len(attribution_gaps)} 条漏网归因反查不成立，见 attribution_gaps")
    if oracle_cross:
        disclosure.append(
            f"判据形式交叉表：{len(oracle_cross.get('matrix') or [])} 个 method×oracle 组合"
            "（见 oracle_cross 字段，只披露不压档）")
    if frontier and frontier.get("novel_fingerprints"):
        disclosure.append(
            f"前沿指纹：{len(frontier['novel_fingerprints'])} 个未见状态待展开"
            "（见 frontier 字段，只披露不压档）")

    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "sources": sources_present,
        "design_basis": (change_impact or {}).get("design_id") or "",
        "counts": {
            "uncovered": len(buckets["uncovered"]),
            "unconfirmed": len(buckets["unconfirmed"]),
            "not_applicable": len(buckets["not_applicable"]),
            "req_issue_candidates": len(req_issue_candidates),
            "attributions": len(attributions),
            "attribution_gaps": len(attribution_gaps),
            "total": len(entries),
        },
        "uncovered": buckets["uncovered"],
        "unconfirmed": buckets["unconfirmed"],
        "not_applicable": buckets["not_applicable"],
        "req_issue_candidates": req_issue_candidates,
        "attributions": attributions,
        "attribution_gaps": attribution_gaps,
        "oracle_cross": oracle_cross or None,
        "frontier": frontier,
        "disclosure": disclosure,
        "note": ("派生视图：三类分账只做聚合，不判缺陷、不改任何门禁结论上限；"
                 "gap_id 由来源门禁+种类+目标稳定派生，可复算"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="统一缺口视图（只读派生）")
    ap.add_argument("--workspace", help="从中自动发现四类既有产物与 cases-*.json")
    ap.add_argument("--coverage", help="coverage-matrix.json")
    ap.add_argument("--state", help="state-matrix.json")
    ap.add_argument("--exploration", help="exploration-gate.json")
    ap.add_argument("--attack", help="attack-coverage.json")
    ap.add_argument("--change-impact", dest="change_impact", help="change_impact.py 输出 JSON")
    ap.add_argument("--attribution", help="漏网归因表 JSON（missed_by 反查校验）")
    ap.add_argument("--oracle-cross", dest="oracle_cross",
                    help="oracle_cross.py 输出 JSON（挂入缺口视图作披露）")
    ap.add_argument("--cases", help="cases-*.json（用于 applicability 四态与 req_issue 汇入）")
    ap.add_argument("--out", help="输出 gap-view.json 路径（缺省只打印摘要）")
    ap.add_argument("--emit-req-issues", help="把需求问题候选另存为 JSON")
    ap.add_argument("--req-issue-keyword", action="append", dest="keywords",
                    help="追加判定'原因属需求未定义'的关键词")
    args = ap.parse_args(argv)

    paths = {"coverage": args.coverage, "state": args.state,
             "exploration": args.exploration, "attack": args.attack,
             "change_impact": args.change_impact}
    cases_path = args.cases
    if args.workspace:
        root = Path(args.workspace)
        for key, name in DEFAULT_FILES.items():
            if not paths.get(key):
                paths[key] = str(root / name)
        if not cases_path:
            found = sorted(root.glob("cases-*.json"))
            if found:
                cases_path = str(found[0])
    if not any(paths.values()) and not cases_path:
        print("至少提供 --workspace 或一个来源产物路径", file=sys.stderr)
        return 2

    try:
        coverage = _load(paths["coverage"])
        state = _load(paths["state"])
        exploration = _load(paths["exploration"])
        attack = _load(paths["attack"])
        change_impact = _load(paths["change_impact"])
        cases = _load(cases_path)
        attribution = _load(args.attribution)
        oracle_cross = _load(args.oracle_cross)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    keywords = tuple(DEFAULT_REQ_ISSUE_KEYWORDS) + tuple(args.keywords or ())
    view = build(coverage, state, exploration, attack, cases,
                 change_impact=change_impact, attribution=attribution,
                 oracle_cross=oracle_cross, keywords=keywords)

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.emit_req_issues:
        dest = Path(args.emit_req_issues)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({
            "schema_version": SCHEMA_VERSION,
            "tool_version": TOOL_VERSION,
            "generated_at": view["generated_at"],
            "candidates": view["req_issue_candidates"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"缺口视图：应覆盖未覆盖 {c['uncovered']} · 未确认 {c['unconfirmed']} · "
          f"不适用 {c['not_applicable']} · 需求问题候选 {c['req_issue_candidates']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
