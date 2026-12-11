#!/usr/bin/env python3
"""判据独立性四项登记校验（借鉴清单 G3 第一批，登记制，只披露不判定）。

`oracle-contract.md` 已定义独立性四项；本脚本把登记表变成**可机械核查**的记录：
逐对校验四项是否**真的成立**，并把"未登记"与"登记了但不成立"分开披露——
缺项不等于独立，声明多判据交叉前必须先过这一关。

四项（与 oracle-contract.md 同口径）：
1. `source_distinct` 来源契约条款不同（source_ref 不同且非空）；
2. `channel_distinct` 观测通道不同（observation_entry 不同且非空）；
3. `logic_distinct` 断言逻辑不同（assertion_logic 不同且非空）；
4. `not_co_killed` 变异不共杀（两侧 killed_by 集合无交集；任一未登记 → 未核对）。

纪律：不判定缺陷、不压档、不写 verdict/severity；未登记项标 `unverified` 而非"未通过"，
两者都不得计为满足独立性。

用法：
    python scripts/independence_register.py --register independence-register.json \
        [--out independence-audit.json]

退出码：0=正常（不完整只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "independence_audit/1.0"

FIELDS = ("source_ref", "observation_entry", "assertion_logic")
REQUIRED_PAIRS_FOR_CRITICAL = 2


def _load(path):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"登记表不存在: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"登记表解析失败 {p}: {exc}") from exc


def _text(value):
    return str(value or "").strip()


def _kills(side):
    raw = side.get("killed_by") if isinstance(side, dict) else None
    if not isinstance(raw, list):
        return None
    return {str(item).strip() for item in raw if str(item).strip()}


def _side(side):
    side = side if isinstance(side, dict) else {}
    return {field: _text(side.get(field)) for field in FIELDS}


def check_registration(row):
    """逐对校验四项；未登记的项标 unverified，不当作成立。"""
    a, b = _side(row.get("oracle_a")), _side(row.get("oracle_b"))
    items, unverified = {}, []
    for field, key in (("source_ref", "source_distinct"),
                       ("observation_entry", "channel_distinct"),
                       ("assertion_logic", "logic_distinct")):
        if not a[field] or not b[field]:
            items[key] = None
            unverified.append(key)
        else:
            items[key] = a[field] != b[field]
    kills_a, kills_b = _kills(row.get("oracle_a")), _kills(row.get("oracle_b"))
    if kills_a is None or kills_b is None:
        items["not_co_killed"] = None
        unverified.append("not_co_killed")
    else:
        items["not_co_killed"] = not (kills_a & kills_b)
    failed = [key for key, value in items.items() if value is False]
    complete = all(value is True for value in items.values())
    return {
        "pair_id": _text(row.get("pair_id")) or None,
        "finding_id": _text(row.get("finding_id")) or None,
        "items": items,
        "unverified": unverified,
        "failed": failed,
        "complete": complete,
        "status": ("complete" if complete
                   else ("unverified" if unverified else "incomplete")),
    }


def build(register, critical_finding_ids=None):
    rows = [row for row in (register.get("registrations") or [])
            if isinstance(row, dict)]
    checks = [check_registration(row) for row in rows]
    by_finding = {}
    for check in checks:
        if check["finding_id"]:
            by_finding.setdefault(check["finding_id"], []).append(check)
    findings = []
    for finding_id, items in sorted(by_finding.items()):
        complete = [c for c in items if c["complete"]]
        findings.append({
            "finding_id": finding_id,
            "pairs": len(items),
            "complete_pairs": len(complete),
            "meets_two_judges": len(complete) >= REQUIRED_PAIRS_FOR_CRITICAL,
            "unverified_pairs": [c["pair_id"] for c in items
                                 if c["status"] == "unverified"],
            "incomplete_pairs": [c["pair_id"] for c in items
                                 if c["status"] == "incomplete"],
        })
    critical = {str(i).strip() for i in (critical_finding_ids or [])}
    disclosure = []
    if not checks:
        disclosure.append("登记表为空：不得声明任何判据满足独立性四项定义")
    short = [f["finding_id"] for f in findings if not f["meets_two_judges"]]
    if short:
        disclosure.append(
            f"{len(short)} 个问题不足 2 条满足四项定义的判据：" + "、".join(short)
            + "（关键路径每问题须 ≥2 条，未达标不得计为交叉验证）")
    if critical:
        missing = sorted(critical - set(by_finding))
        if missing:
            disclosure.append("关键路径问题无独立性登记：" + "、".join(missing))
    unverified = [c for c in checks if c["status"] == "unverified"]
    if unverified:
        disclosure.append(
            f"{len(unverified)} 对登记不完整：未登记项不等于成立，"
            "须补登记后才能计入独立性")
    counts = {
        "registrations": len(checks),
        "complete": sum(1 for c in checks if c["complete"]),
        "incomplete": sum(1 for c in checks if c["status"] == "incomplete"),
        "unverified": len(unverified),
        "findings": len(findings),
        "findings_meeting_two_judges": sum(1 for f in findings if f["meets_two_judges"]),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": counts,
        "checks": checks,
        "findings": findings,
        "disclosure": disclosure,
        "note": ("独立性四项为登记制核查：complete 才可计入交叉采信；"
                 "unverified（未登记）与 incomplete（登记但不成立）都不算满足；"
                 "本工具不判定缺陷、不压档"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="判据独立性四项登记校验（只披露）")
    ap.add_argument("--register", required=True, help="independence-register.json")
    ap.add_argument("--critical-finding", action="append", default=[],
                    help="关键路径问题 ID（可重复）：未登记将披露")
    ap.add_argument("--out", help="输出 independence-audit.json 路径（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        register = _load(args.register)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(register, args.critical_finding)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"独立性登记：{c['registrations']} 对 · 四项齐 {c['complete']}"
          f" · 不成立 {c['incomplete']} · 未登记完整 {c['unverified']}"
          f" · 达 2 判据的问题 {c['findings_meeting_two_judges']}/{c['findings']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
