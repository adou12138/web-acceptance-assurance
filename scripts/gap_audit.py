#!/usr/bin/env python3
"""缺口视图维度完备性审计（借鉴清单 G2 / 5.2 条件 4 前提，只披露不判定）。

对**验收工具自身**做元检验：九类适用性维度逐格核查"是否既未探测、也未登记理由"，
并核查 gap_view 的输入通道是否齐全——维度缺失时"零缺口"只是没看，不是没问题。

格子口径（逐类）：
- `declared`：cases.applicability 是否给出该类结论；
- `state`：applicable / not_applicable / insufficient_evidence / deferred；
- `reason`：not_applicable / deferred / insufficient_evidence 必须有非空理由；
- `evidenced`：是否有用例 attributes 命中该类；
- `registered`：gap_view 是否把该类登记为缺口/未确认/不适用（按类型名与标签匹配）；
- **`silent`**：无证据、无登记、且（无可执行理由）→ "既未探测、也未登记理由"的格子。

通道完备性：gap_view `sources_present` 中缺失的通道逐项披露（缺通道＝该维度未审计）。

用法：
    python scripts/gap_audit.py --cases cases-*.json --gap-view gap-view.json \
        [--out gap-audit.json]

退出码：0=正常（缺口只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "gap_audit/1.0"

DIMENSIONS = ("functional", "security", "performance", "accessibility",
              "compatibility", "visual", "reliability", "usability", "content")
REASON_REQUIRED = {"not_applicable", "deferred", "insufficient_evidence"}
VALID_STATES = {"applicable", "not_applicable", "insufficient_evidence", "deferred"}
# 通道必需项：缺任何一个都意味着该维度没有审计输入
REQUIRED_SOURCES = ("coverage", "state", "exploration", "attack", "change_impact", "cases")


def _load(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 解析失败 {p}: {exc}") from exc


def _rows(value):
    return [row for row in (value or []) if isinstance(row, dict)]


def _ids(value):
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value
            if isinstance(item, str) and str(item).strip()]


def build(cases, gap_view):
    applicability = cases.get("applicability")
    if not isinstance(applicability, dict):
        applicability = {}
    testcases = _rows(cases.get("testcases"))
    entries = []
    for key in ("uncovered", "unconfirmed", "not_applicable"):
        entries.extend(_rows(gap_view.get(key)))
    entry_text = " ".join(
        " ".join(str(e.get(field) or "") for field in ("gate", "kind", "target", "reason"))
        for e in entries).lower()

    cells = []
    for dim in DIMENSIONS:
        row = applicability.get(dim) if isinstance(applicability.get(dim), dict) else {}
        state = row.get("state")
        reason = str(row.get("reason") or "").strip()
        evidenced = any(
            dim in [a for a in _ids(tc.get("attributes"))] for tc in testcases)
        # 登记匹配：类型名或该类型在用例/覆盖旗标里的大写标签
        registered = dim in entry_text or dim.upper() in entry_text
        declared = state in VALID_STATES
        reason_ok = bool(reason) if state in REASON_REQUIRED else declared
        # "登记理由"只对不适用/待定类成立：applicable 写再多理由也不等于测过，
        # 该格必须有证据或登记为缺口，否则就是"既未探测、也未登记理由"。
        justified = state in REASON_REQUIRED and bool(reason)
        silent = (not evidenced) and (not registered) and not justified
        cells.append({
            "dimension": dim,
            "declared": declared,
            "state": state,
            "reason": reason,
            "reason_ok": reason_ok,
            "evidenced": evidenced,
            "registered": registered,
            "silent": silent,
            "problem": (
                "未给结论（applicability 缺该类）" if not declared
                else ("状态非法" if state not in VALID_STATES
                      else ("缺理由（该类状态要求非空理由）" if not reason_ok else ""))),
        })

    sources = gap_view.get("sources_present") if isinstance(
        gap_view.get("sources_present"), dict) else {}
    missing_sources = [name for name in REQUIRED_SOURCES if not sources.get(name)]
    silent_cells = [c["dimension"] for c in cells if c["silent"]]
    problem_cells = [c["dimension"] for c in cells if not c["declared"] or c["problem"]]
    disclosure = []
    if silent_cells:
        disclosure.append(
            f"{len(silent_cells)} 个维度既未探测、也未登记理由："
            + "、".join(silent_cells) + "（不得据此认为该类无问题）")
    if missing_sources:
        disclosure.append(
            "gap_view 输入通道缺失：" + "、".join(missing_sources)
            + "（缺通道＝该维度未审计，零缺口不可信）")
    if not sources:
        disclosure.append("未提供 gap_view 产物：维度完备性只能从 cases 侧核对，"
                          "不得声明审计通过")
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": {
            "dimensions": len(DIMENSIONS),
            "declared": sum(1 for c in cells if c["declared"]),
            "evidenced": sum(1 for c in cells if c["evidenced"]),
            "silent": len(silent_cells),
            "with_problem": len(problem_cells),
            "missing_sources": len(missing_sources),
        },
        "cells": cells,
        "silent_dimensions": silent_cells,
        "problem_dimensions": problem_cells,
        "missing_sources": missing_sources,
        "disclosure": disclosure,
        "note": ("元检验：审计的是缺口视图自身是否看得全，不是产品结论；"
                 "silent/缺通道只披露，判定仍属裁决阶段"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="缺口视图维度完备性审计（只披露）")
    ap.add_argument("--cases", required=True, help="cases-*.json（applicability 九类）")
    ap.add_argument("--gap-view", dest="gap_view", required=True, help="gap-view.json")
    ap.add_argument("--out", help="输出 gap-audit.json 路径（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        cases = _load(args.cases, "cases")
        gap_view = _load(args.gap_view, "gap-view")
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(cases, gap_view)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"维度审计：九类已裁定 {c['declared']} · 有证据 {c['evidenced']}"
          f" · 沉默格 {c['silent']} · 待处理 {c['with_problem']}"
          f" · 缺通道 {c['missing_sources']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
