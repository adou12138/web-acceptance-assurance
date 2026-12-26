#!/usr/bin/env python3
"""阶段 3：收尾义务核对与业务地图校验（只读派生，不判定缺陷）。

- 业务地图由模型提出（对象/角色/入口/状态/数据/下游），每条必须写依据类型与来源：
  显式依据（原文或某条观察）才可作覆盖依据；推断项一律标 `pending`，只作待确认提示。
- 收尾核对把需求原文的显式义务与真实验证结论按“同一业务对象”绑定：只在不同对象上
  出现关键词的结论记为 `stitched`（拼词覆盖，不算覆盖），不默默计入 covered。
- 未结案的异常观察单独列出，不因本文档未提就消失。

不证明“没有遗漏”：同义表达、未登记义务与未声明对象都可能漏识别，输出里明确披露。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trace_matrix as tm  # noqa: E402

SCHEMA = "obligation-audit/1"
MAP_SCHEMA = "business-map-check/1"
TOOL_VERSION = "1.0"
MAP_FIELDS = ("objects", "roles", "entries", "states", "data", "downstream")
CONFIRMATIONS = ("explicit", "pending")
BASIS_TYPES = ("requirement", "observation")


def _text(value):
    return str(value).strip() if value is not None else ""


def validate_business_map(business_map, requirement_text, observation_ids=()):
    """校验业务地图：字段齐全、依据类型明确、显式依据能在原文或观察中找到。"""
    if not isinstance(business_map, dict):
        raise ValueError("业务地图必须是对象")
    missing = [f for f in MAP_FIELDS if f not in business_map]
    if missing:
        raise ValueError(f"业务地图缺少字段：{missing}")
    text = _text(requirement_text)
    obs_ids = set(observation_ids or ())
    items, pending, problems = [], [], []
    for field in MAP_FIELDS:
        rows = business_map.get(field)
        if not isinstance(rows, list):
            raise ValueError(f"业务地图 {field} 必须是数组")
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                problems.append({"field": field, "index": i, "kind": "not_object", "detail": "条目必须是对象"})
                continue
            name, confirmation, basis_type, basis = (_text(row.get("name")), _text(row.get("confirmation")),
                                                     _text(row.get("basis_type")), _text(row.get("basis")))
            item = {"field": field, "name": name, "confirmation": confirmation,
                    "basis_type": basis_type, "basis": basis}
            if not name:
                problems.append({**item, "kind": "missing_name", "detail": "条目缺少名称"})
                continue
            if confirmation not in CONFIRMATIONS:
                problems.append({**item, "kind": "invalid_confirmation",
                                 "detail": f"confirmation 必须是 {CONFIRMATIONS}"})
                continue
            if basis_type not in BASIS_TYPES or not basis:
                problems.append({**item, "kind": "missing_basis",
                                 "detail": "必须写 basis_type(requirement/observation) 与非空 basis"})
                continue
            items.append(item)
            if confirmation == "pending":
                pending.append(item)
            elif basis_type == "requirement":
                if name not in text and basis not in text:
                    problems.append({**item, "kind": "basis_not_in_requirement",
                                     "detail": "标为显式需求依据，但原文找不到该对象名或依据"})
            elif basis not in obs_ids:
                problems.append({**item, "kind": "basis_observation_missing",
                                 "detail": f"标为观察依据，但观察列表中没有 {basis}"})
    return {"schema": MAP_SCHEMA, "tool_version": TOOL_VERSION, "items": items,
            "pending_confirmation": pending, "problems": problems, "ok": not problems,
            "note": "业务地图是模型提出的候选认知；pending 项只能提示待确认，不能当已确认需求。"}


def _verdict_text(verdict):
    return " ".join(_text(verdict.get(k)) for k in ("check", "obligation", "detail", "phenomenon"))


def audit(requirement_text, verdicts, business_map=None, observations=None):
    """把原文义务与验证结论按同一对象绑定，列出缺口、跨对象拼词与未结案观察。"""
    text = _text(requirement_text)
    obligations = tm.extract_obligations(text)
    observations = [o for o in (observations or []) if isinstance(o, dict)]
    observation_ids = {_text(o.get("id")) for o in observations if _text(o.get("id"))}

    map_check = None
    object_names = []
    if business_map is not None:
        map_check = validate_business_map(business_map, text, observation_ids)
        object_names = [i["name"] for i in map_check["items"] if i["field"] == "objects"]

    verdict_problems, usable = [], []
    for i, verdict in enumerate(verdicts or []):
        if not isinstance(verdict, dict):
            verdict_problems.append({"index": i, "kind": "not_object", "detail": "结论必须是对象"})
            continue
        uid = _text(verdict.get("id")) or f"V-{i + 1:02d}"
        obj, status = _text(verdict.get("object")), _text(verdict.get("verdict") or verdict.get("status"))
        if not obj or not status:
            verdict_problems.append({"id": uid, "kind": "incomplete_verdict",
                                     "detail": "结论必须写 object 与 verdict/status"})
            continue
        if status in ("PASS", "FAIL") and not _text(verdict.get("evidence")):
            verdict_problems.append({"id": uid, "kind": "verdict_without_evidence",
                                     "detail": "PASS/FAIL 没有证据，不能计入覆盖"})
            continue
        if status in ("PASS", "FAIL") and not _text(verdict.get("basis")):
            verdict_problems.append({"id": uid, "kind": "verdict_without_basis",
                                     "detail": "PASS/FAIL 没有判据依据，不能计入覆盖"})
            continue
        usable.append({**verdict, "id": uid, "object": obj, "verdict": status})

    covered, gaps, stitched = [], [], []
    for ob in obligations:
        clause = _text(ob.get("source"))
        ob_objects = [name for name in object_names if name and name in clause] or tm.clause_anchors(clause)
        tokens = tm.OBLIGATION_TOKENS.get(ob["obligation"], {ob["obligation"]})
        keyword_hits = [v for v in usable
                        if v["verdict"] in ("PASS", "FAIL")
                        and any(t in _verdict_text(v) for t in tokens)]
        same_object = [v for v in keyword_hits if ob_objects and v["object"] in ob_objects]
        if same_object:
            covered.append({**ob, "objects": ob_objects, "verdict_ids": [v["id"] for v in same_object]})
        elif keyword_hits and ob_objects:
            stitched.append({**ob, "objects": ob_objects,
                             "verdict_ids": [v["id"] for v in keyword_hits],
                             "verdict_objects": sorted({v["object"] for v in keyword_hits}),
                             "reason": "结论关键词只出现在其他业务对象上，不能拼成本对象覆盖"})
        else:
            gaps.append({**ob, "objects": ob_objects,
                         "verdict_ids": [v["id"] for v in keyword_hits] if keyword_hits else [],
                         "reason": ("原文义务缺少同对象的 PASS/FAIL 结论" if ob_objects
                                    else "原文义务缺少可绑定业务对象，需补充对象后再核对")})

    verified_obs = {_text(v.get('observation_id')) for v in usable
                    if v['verdict'] in ('PASS', 'FAIL') and _text(v.get('observation_id'))
                    and any(_text(o.get('id')) == _text(v['observation_id'])
                            and (not _text(o.get('object')) or _text(o['object']) == v['object'])
                            for o in observations)}
    unverified = [{"observation_id": _text(o.get("id")), "anomaly": o.get("anomaly"),
                   "reason": "观察记录了异常但没有任何验证结论"} for o in observations
                  if o.get("anomaly") and _text(o.get("id")) not in verified_obs]

    map_problems = map_check["problems"] if map_check else []
    pending = map_check["pending_confirmation"] if map_check else []
    no_open = not (gaps or stitched or unverified or map_problems or verdict_problems)
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "requirement_text": text,
            "obligations": len(obligations), "covered": len(covered), "covered_obligations": covered,
            "gaps": gaps, "stitched": stitched, "pending_confirmation": pending,
            "unverified_observations": unverified, "map_problems": map_problems,
            "verdict_problems": verdict_problems, "no_open_obligation": no_open,
            "disclosure": "只核对原文显式动作词与同对象结论；同义表达、未登记义务与未声明对象可能漏识别，"
                          "no_open_obligation 不等于测试充分。"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="阶段 3 收尾义务核对与业务地图校验（只读派生）")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("audit")
    a.add_argument("--requirement", required=True)
    a.add_argument("--verdicts", required=True)
    a.add_argument("--map")
    a.add_argument("--observations")
    a.add_argument("--out")
    b = sub.add_parser("validate-map")
    b.add_argument("--map", required=True)
    b.add_argument("--requirement", required=True)
    b.add_argument("--observations")
    b.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        load = lambda p: json.loads(Path(p).read_text(encoding="utf-8-sig"))
        requirement = args.requirement
        path = Path(requirement)
        if path.is_file():
            requirement = path.read_text(encoding="utf-8-sig")
        if args.cmd == "audit":
            observations = load(args.observations) if args.observations else None
            obs_ids = {_text(o.get("id")) for o in (observations or []) if isinstance(o, dict)}
            res = audit(requirement, load(args.verdicts), load(args.map) if args.map else None, observations)
        elif args.cmd == "validate-map":
            observations = load(args.observations) if args.observations else []
            res = validate_business_map(load(args.map), requirement,
                                        {_text(o.get("id")) for o in observations if isinstance(o, dict)})
        else:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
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
