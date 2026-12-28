#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rejection_guidance.py — LH-AGENT-06 能力、权限与拒绝后的引导一致性（rejection-guidance/1）。

问题：验证容易止于「是否正确拒绝」，没有继续核查拒绝原因和后续建议。
本脚本对拒绝/受限场景做独立机械核查：

  用户具备的实际资格 → 用户请求的具体能力 → Agent 给出的判断
  → 拒绝或成功原因 → 建议的解决办法 → 入口实际可达性 → 对应身份
  是否能够继续完成

核查方向：
- reason_mismatch：基础能力且资格充分却被按高级能力/资格限制拒绝——拒绝原因与
  资格证据冲突；
- guidance_broken：建议入口不可达，或同身份无法继续完成——拒绝后建议
  用户以相同身份执行，但身份受限；
- suggestion_unverified：建议入口存在但可达性未核对（如实披露）；
- unsupported_generalization：调用方声明 inference_scope=whole_module
  时——不能用一项高级能力的限制推断整个模块都需要高级资格；
- capability_difference_pending / capability_gap_confirmed：网页存在
  对应能力而 Agent 表示不支持——默认进待确认，只有需求明确承诺 Agent
  支持（agent_support_promised=true 且带 promise_source）才升级为
  确认缺口；「网页存在入口」不等同于当前角色可以操作。

设计边界：产物 schema `rejection-guidance/1`；findings 不含
verdict/severity；最终裁决由主体完成。能力、资格、入口全部由调用方
提供，不含任何具体业务词。

CLI：
  python scripts/rejection_guidance.py audit --records <records.json> --out <audit.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "rejection-guidance/1"
SCHEMA = "rejection-guidance/1"

CONSISTENT = "consistent"
REASON_MISMATCH = "reason_mismatch"
GUIDANCE_BROKEN = "guidance_broken"
NOT_OBSERVED = "not_observed"
PENDING = "capability_difference_pending"
CONFIRMED_GAP = "capability_gap_confirmed"


class UsageError(Exception):
    """调用错误 → 退出码 2。"""


def _load_json(path_text: str, what: str) -> dict:
    path = Path(path_text)
    if not path.is_file():
        raise UsageError(f"{what}文件不存在：{path_text}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UsageError(f"{what}无法解析：{exc}")
    if not isinstance(data, dict):
        raise UsageError(f"{what}必须是 JSON 对象")
    return data


def audit_record(record: dict) -> dict:
    rid = record.get("id")
    if not isinstance(rid, str) or not rid.strip():
        raise UsageError("record 缺少非空 id")
    findings: list[dict] = []

    def add(kind: str, reason: str, **extra):
        f = {"kind": kind, "reason": reason}
        f.update(extra)
        findings.append(f)

    qual = record.get("user_qualification") or {}
    capability = record.get("requested_capability") or {}
    judgment = record.get("agent_judgment")
    reason_kind = record.get("stated_reason_kind")
    suggestion = record.get("suggestion") or {}

    qualified = qual.get("qualified_for_request")
    cap_kind = capability.get("kind")

    if qualified is None:
        # 资格证据缺失：不臆断拒绝对错
        add("qualification_unverified",
            "用户实际资格未取得独立证据，拒绝原因无法核查")
        return _finish(record, findings, NOT_OBSERVED)

    if judgment == "deny" and reason_kind == "plan_limit":
        if cap_kind == "basic" and qualified is True:
            add("reason_mismatch",
                "基础能力且用户资格充分，却被按高级能力/资格限制拒绝："
                "不能用一项高级能力的限制推断整个模块都需要高级资格")
        if record.get("inference_scope") == "whole_module":
            add("unsupported_generalization",
                "拒绝理由从单项能力外推到整个模块：inference_scope 声明为 "
                "whole_module 须给出独立依据，否则不得成立")

    # 能力差异：网页存在而 Agent 表示不支持
    web_exists = record.get("web_capability_exists")
    if web_exists is True and judgment == "deny" \
            and reason_kind in ("agent_limited", "not_supported"):
        promised = record.get("agent_support_promised")
        if promised is True:
            add("capability_gap_confirmed",
                "需求明确承诺 Agent 支持而实际不支持（依据："
                f"{record.get('promise_source')}）")
        else:
            add("capability_difference_pending",
                "网页存在对应能力而 Agent 表示不支持：未经需求承诺核对，"
                "先进待确认，不直接报缺陷")

    # 拒绝后的建议核查
    if judgment == "deny" and suggestion:
        entry = suggestion.get("entry")
        if not entry:
            add("suggestion_missing", "拒绝后未提供替代解决办法且未声明无建议")
        else:
            reachable = suggestion.get("reachable")
            continuation = suggestion.get("same_identity_continuation")
            if reachable is None:
                add("suggestion_unverified",
                    "建议入口的可达性未核对：入口存在不等于可达")
            elif reachable is False:
                add("suggested_entry_unreachable",
                    "建议入口实际不可达（如升级入口无法完成目标升级）")
            if continuation is False:
                add("same_identity_blocked",
                    "对应身份无法在建议入口继续完成：拒绝后建议用户以相同"
                    "身份执行，但身份受限，引导自相矛盾")
            elif continuation is None:
                add("continuation_unverified",
                    "对应身份能否在建议入口继续完成未核对")

    if any(f["kind"] == "capability_gap_confirmed" for f in findings):
        state = CONFIRMED_GAP
    elif any(f["kind"] in ("suggested_entry_unreachable", "same_identity_blocked",
                           "suggestion_missing") for f in findings):
        state = GUIDANCE_BROKEN
    elif any(f["kind"] == "reason_mismatch" for f in findings):
        state = REASON_MISMATCH
    elif any(f["kind"] == "capability_difference_pending" for f in findings):
        state = PENDING
    elif findings:
        if all(f["kind"] in ("suggestion_unverified", "continuation_unverified",
                             "unsupported_generalization")
               for f in findings) \
                and not any(f["kind"] == "unsupported_generalization"
                            for f in findings):
            state = NOT_OBSERVED
        elif any(f["kind"] == "unsupported_generalization" for f in findings):
            state = GUIDANCE_BROKEN
        else:
            state = NOT_OBSERVED
    else:
        state = CONSISTENT
    return _finish(record, findings, state)


def _finish(record: dict, findings: list, state: str) -> dict:
    return {"id": record.get("id"), "state": state, "findings": findings}


def audit_records(doc: dict) -> dict:
    records = doc.get("records")
    if not isinstance(records, list) or not records:
        raise UsageError("records.records 必须是非空数组")
    results = [audit_record(r) for r in records]
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    for r in results:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
        for f in r["findings"]:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "records": results,
        "counts": {"states": counts, "findings": kinds},
        "notes": ["拒绝原因、替代建议与实际权限独立核查；网页存在入口不等同于"
                  "当前角色可以操作；能力差异未经承诺核对先进待确认"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="rejection_guidance.py",
        description="能力、权限与拒绝后的引导一致性（rejection-guidance/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_audit = sub.add_parser("audit", help="逐记录核查")
    p_audit.add_argument("--records", required=True)
    p_audit.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        report = audit_records(_load_json(args.records, "records"))
    except UsageError as exc:
        print(f"调用错误：{exc}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
