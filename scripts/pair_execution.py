#!/usr/bin/env python3
"""变形关系成对执行记录（借鉴清单 G3 第一批，只出记录与候选）。

与 `mutation_relations.py` 配套：后者编译**候选关系**，本模块把"成对执行"的结果
（基线 / 变形两条观测）按族判定**关系是否成立**，产出：

- `pairs`：逐对记录（mr_id / family / 基线值 / 变形值 / 关系结论 / 依据）；
- `candidates`：关系**不成立**时的候选（`verdict=pending`，交 finding-triage 复核）；
- `unexecuted`：已编译但未提供成对观测的关系——**未执行不等于通过**，必须披露。

纪律（与项目判定权约束一致）：
- **不判定产品缺陷**：关系不成立只出 `verdict=pending` 候选，不含 severity/accepted；
- 关系结论三分：`consistent` / `inconsistent` / `inconclusive`（缺值、非数值、未知 mr_id
  一律 inconclusive，不猜）；
- 不新增事实源：关系来自 `mutation_relations.py` 输出，观测来自执行台账侧的成对记录。

用法：
    python scripts/pair_execution.py --relations mutation-relations.json \
        --pairs pairs.json [--out pair-execution.json]

pairs.json 结构：
    {"pairs": [{"mr_id": "MR-AC-1-EQUI",
                "baseline": {"check": "名称", "value": "新名称"},
                "mutant":   {"check": "名称", "value": "新名称"},
                "evidence": ["screens/a.png", "screens/b.png"]}]}

退出码：0=正常（未执行/不可判定只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "pair_execution/1.0"

# 关系成立口径：等价/幂等/回滚要求两值相等；单调要求不下降
EQUALITY_FAMILIES = {"equivalence", "idempotence", "inverse"}
MONOTONIC_FAMILIES = {"monotonicity"}


def _load(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 解析失败 {p}: {exc}") from exc


def _value_of(side):
    """取观测值；缺失/空串返回 None（不猜、不用 0 顶替）。"""
    if not isinstance(side, dict):
        return None
    value = side.get("value")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return value


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _side_identity(side):
    if not isinstance(side, dict):
        return {}
    obj_id = side.get("object_id") or side.get("record_id") or side.get("answer_id") or side.get("id")
    obj_name = side.get("object_name") or side.get("object") or side.get("name")
    return {"object_id": str(obj_id).strip() if obj_id is not None and str(obj_id).strip() else None,
            "object_name": str(obj_name).strip() if obj_name is not None and str(obj_name).strip() else None,
            "version": side.get("version"),
            "layer": side.get("layer")}


def _evidence_provided(pair, relation):
    """证据字段存在性三态：缺省（旧输入）、显式提供但空、有效提供。"""
    if "evidence" in pair:
        ev = pair.get("evidence")
        if isinstance(ev, str):
            return "provided" if ev.strip() else "insufficient"
        if isinstance(ev, list) and ev and all(isinstance(x, str) and x.strip() for x in ev):
            return "provided"
        return "insufficient"
    if relation.get("require_evidence") or relation.get("evidence_required") \
            or pair.get("require_evidence") or pair.get("evidence_required"):
        return "insufficient"
    return "legacy"


def check_pair(relation, pair):
    """返回单对记录（不判定缺陷）。

    文本比较与验证充分性分开记录：`comparison` 只描述取值关系，`verification`
    说明身份、对照侧与证据是否足以支撑该比较；同对象错 ID、缺对照侧或证据不足
    一律标未核实（inconclusive），合法声明的跨对象对照仍可比较且不推断业务等价。
    """
    family = relation.get("family")
    base = {
        "mr_id": pair.get("mr_id"),
        "family": family,
        "acceptance_id": relation.get("acceptance_id"),
        "expected_relation": relation.get("expected_relation"),
        "baseline": pair.get("baseline"),
        "mutant": pair.get("mutant"),
        "evidence": pair.get("evidence") or [],
        "verified": False,
    }
    if family not in EQUALITY_FAMILIES | MONOTONIC_FAMILIES:
        base.update({"status": "inconclusive", "comparison": "not_computable",
                     "verification": "unknown_family",
                     "reason": f"未知关系族 {family!r}，无法机械比对"})
        return base
    left_side, right_side = pair.get("baseline"), pair.get("mutant")
    missing_sides = []
    if not isinstance(left_side, dict):
        missing_sides.append("baseline")
    if not isinstance(right_side, dict):
        missing_sides.append("mutant")
    left, right = _value_of(left_side), _value_of(right_side)
    if isinstance(left_side, dict) and left is None:
        missing_sides.append("baseline")
    if isinstance(right_side, dict) and right is None:
        missing_sides.append("mutant")
    missing_sides = sorted(set(missing_sides))
    if left is None or right is None:
        base.update({"status": "inconclusive", "comparison": "not_computable",
                     "verification": "missing_side", "missing_sides": missing_sides,
                     "reason": "基线或变形观测缺值或缺少对照侧（缺值不等于关系成立）"})
        return base

    left_id, right_id = _side_identity(left_side), _side_identity(right_side)
    same_required = (relation.get("object_relation") == "same_object"
                     or pair.get("object_relation") == "same_object"
                     or relation.get("same_object") is True or pair.get("same_object") is True
                     or relation.get("require_same_object") is True
                     or pair.get("require_same_object") is True)
    cross_declared = (relation.get("object_relation") == "cross_object"
                      or pair.get("object_relation") == "cross_object"
                      or relation.get("cross_object") is True or pair.get("cross_object") is True
                      or bool(pair.get("correspondence") or pair.get("equivalence_basis")))
    if same_required:
        if not left_id["object_id"] or not right_id["object_id"]:
            base.update({"status": "inconclusive", "comparison": "not_computable",
                         "verification": "object_identity_missing",
                         "reason": "明确要求同对象，但至少一侧缺少对象身份，不能核实为同一对象"})
            return base
        if left_id["object_id"] != right_id["object_id"]:
            reason = ("对象身份不一致：明确同一对象但两侧对象 ID 不同，比较无效"
                      + ("（同名重建对象不能复用已删除对象身份）"
                         if left_id["object_name"] and left_id["object_name"] == right_id["object_name"]
                         else ""))
            base.update({"status": "inconclusive", "comparison": "not_computable",
                         "verification": "identity_mismatch",
                         "reason": reason})
            return base
    elif (left_id["object_id"] and right_id["object_id"]
          and left_id["object_id"] != right_id["object_id"]):
        same_name_recreated = bool(left_id["object_name"] and right_id["object_name"]
                                   and left_id["object_name"] == right_id["object_name"])
        if not cross_declared:
            base.update({"status": "inconclusive", "comparison": "not_computable",
                         "verification": "object_relation_undeclared",
                         "reason": ("两侧对象 ID 不同且未声明跨对象对照/对应关系，"
                                    "不自动推断为可比较或业务等价"
                                    + ("；同名但对象 ID 不同（按重建/不同对象处理）"
                                       if same_name_recreated else ""))})
            return base
        base["object_relation"] = "cross_object"
        base["business_equivalence_inferred"] = False
        base["cross_object_note"] = "跨对象对照仅核对声明关系，不据此推断未声明的业务等价"

    evidence_state = _evidence_provided(pair, relation)
    if family in EQUALITY_FAMILIES:
        same = str(left) == str(right)
        comparison = "equal" if same else "different"
        status = "consistent" if same else "inconsistent"
        reason = ("两值相等，文本关系成立" if same else
                  f"关系不成立：基线 {left!r} ≠ 变形 {right!r}")
    else:
        left_num, right_num = _number(left), _number(right)
        if left_num is None or right_num is None:
            base.update({"status": "inconclusive", "comparison": "not_computable",
                         "verification": "non_numeric",
                         "reason": "单调族需要数值观测，非数值不判定"})
            return base
        okay = right_num >= left_num
        comparison = "monotonic_ok" if okay else "monotonic_violation"
        status = "consistent" if okay else "inconsistent"
        reason = ((f"单调不减成立（{left_num} → {right_num}）" if okay else
                   f"关系不成立：单调下降（{left_num} → {right_num}）"))
    base.update({"comparison": comparison, "status": status, "reason": reason})
    if evidence_state == "insufficient":
        base.update({"status": "inconclusive", "verification": "insufficient_evidence",
                     "text_relation": status,
                     "reason": f"取值比较={comparison}，但提供的证据为空或无效：标未核实（{reason}）"})
        return base
    if evidence_state == "legacy":
        base.update({"verification": "legacy_unverified", "verified": False,
                     "reason": reason + "；未提供证据字段，仅保留文本比较，未核实"})
        return base
    base.update({"verification": "sufficient", "verified": True})
    return base


def build(relations_doc, pairs_doc):
    relations = {str(r.get("mr_id")): r
                 for r in (relations_doc.get("relations") or [])
                 if isinstance(r, dict) and r.get("mr_id")}
    pairs = [p for p in (pairs_doc.get("pairs") or []) if isinstance(p, dict)]
    records, candidates = [], []
    for index, pair in enumerate(pairs):
        mr_id = str(pair.get("mr_id") or "")
        relation = relations.get(mr_id)
        if not relation:
            records.append({"mr_id": mr_id or f"index-{index}", "status": "inconclusive",
                            "reason": "mr_id 不在 mutations-relations 中（不猜测归属）"})
            continue
        record = check_pair(relation, pair)
        records.append(record)
        if record["status"] == "inconsistent":
            candidates.append({
                "id": f"CAND-MR-{index + 1}",
                "mr_id": mr_id,
                "verdict": "pending",
                "basis": f"变形关系不成立（{record['family']}）：{record['reason']}",
                "evidence": record["evidence"],
            })
    executed = {r.get("mr_id") for r in records if r.get("mr_id")}
    unexecuted = sorted(mid for mid in relations if mid not in executed)
    compiled = [mid for mid, rel in relations.items() if rel.get("status") == "compiled"]
    compiled_unexecuted = sorted(mid for mid in compiled if mid in unexecuted)
    counts = {
        "relations": len(relations),
        "pairs": len(pairs),
        "consistent": sum(1 for r in records if r["status"] == "consistent"),
        "inconsistent": sum(1 for r in records if r["status"] == "inconsistent"),
        "inconclusive": sum(1 for r in records if r["status"] == "inconclusive"),
        "unexecuted": len(unexecuted),
        "compiled_unexecuted": len(compiled_unexecuted),
        "legacy_unverified": sum(1 for r in records if r.get("verification") == "legacy_unverified"),
        "evidence_insufficient": sum(1 for r in records
                                     if r.get("verification") == "insufficient_evidence"),
    }
    disclosure = []
    if compiled_unexecuted:
        disclosure.append(
            f"{len(compiled_unexecuted)} 条已编译关系未提供成对观测："
            "未执行不等于通过，须补执行或登记 blind_spot")
    if counts["inconclusive"]:
        disclosure.append(
            f"{counts['inconclusive']} 对不可判定（缺值/非数值/未知 mr_id/身份或证据未核实）："
            "不得据此判为关系成立")
    if counts["legacy_unverified"]:
        disclosure.append(
            f"{counts['legacy_unverified']} 对仅做文本比较、未提供证据字段："
            "关系文本结果不等于已验证，结论不得据此写通过")
    if not pairs:
        disclosure.append("未提供任何成对观测：变形复核结果为空，不得当作已复核")
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": counts,
        "pairs": records,
        "candidates": candidates,
        "unexecuted": unexecuted,
        "compiled_unexecuted": compiled_unexecuted,
        "disclosure": disclosure,
        "note": ("成对执行只记录关系是否成立，不判定产品缺陷；"
                 "inconsistent 出 verdict=pending 候选交复核，"
                 "inconclusive 与未执行一律不得计为通过"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="变形关系成对执行记录（只出记录与候选）")
    ap.add_argument("--relations", required=True, help="mutation_relations.py 输出 JSON")
    ap.add_argument("--pairs", required=True, help="成对观测 JSON（pairs 数组）")
    ap.add_argument("--out", help="输出 pair-execution.json 路径（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        relations_doc = _load(args.relations, "relations")
        pairs_doc = _load(args.pairs, "pairs")
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(relations_doc, pairs_doc)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"成对执行：关系 {c['relations']} · 对 {c['pairs']} · 成立 {c['consistent']}"
          f" · 不成立 {c['inconsistent']} · 不可判定 {c['inconclusive']}"
          f" · 未执行 {c['unexecuted']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
