#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""reply_claims.py — LH-AGENT-04 Agent 完整回复与主动声明核查（reply-claims/1）。

问题：主任务完成后，Agent 主动附加的说明、建议和承诺容易被忽略。
本脚本把 Agent 完整终态回复拆成声明段并机械核对：

- register：段声明分类——business_fact / capability / permission /
  operation_result / file_promise / advice / link_guide / supplementary；
  缺 claim_type 的段披露 unclassified_segments（不臆断分类）。
- audit：逐段登记核查结论 verified / contradicted / unverifiable，
  产出三本分账：
  - main_task_result：主任务结果，原样保留；
  - claim_anomalies：被证伪的附加声明（contradicted）；
  - pending_confirmation：无法证实的能力/权限声明——进入待确认，
    不直接报缺陷。
  三本分账互不覆盖：主任务通过不掩盖声明异常，主任务失败也不因
  声明核实而被抬升。内部自相矛盾（如明确拒绝后建议同身份去网页执行）
  通过 related_to 机械标记 internal_contradictions。

设计边界：产物 schema `reply-claims/1`；不含 verdict/severity；最终裁决
由主体完成。不驱动浏览器、不写台账、不调用模型。

CLI：
  python scripts/reply_claims.py register --reply <reply.json> --out <x.json>
  python scripts/reply_claims.py audit --claims <claims.json> --out <x.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "reply-claims/1"
SCHEMA = "reply-claims/1"

CLAIM_TYPES = ("business_fact", "capability", "permission", "operation_result",
               "file_promise", "advice", "link_guide", "supplementary")
VERIFICATION_STATUSES = ("verified", "contradicted", "unverifiable")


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


def _segments(reply: dict) -> list:
    segments = reply.get("segments")
    if not isinstance(segments, list) or not segments:
        raise UsageError("reply.segments 必须是非空数组")
    seen: set = set()
    unclassified: list[str] = []
    for seg in segments:
        if not isinstance(seg, dict):
            raise UsageError("segments 每项必须是对象")
        sid = seg.get("segment_id")
        if not isinstance(sid, str) or not sid.strip():
            raise UsageError("segment 缺少非空 segment_id")
        if sid in seen:
            raise UsageError(f"segment_id 重复：{sid}")
        seen.add(sid)
        ctype = seg.get("claim_type")
        if ctype is None:
            unclassified.append(sid)
        elif ctype not in CLAIM_TYPES:
            raise UsageError(f"segment {sid} 的 claim_type {ctype!r} 不受支持"
                             f"（支持：{list(CLAIM_TYPES)}）")
        if not isinstance(seg.get("text_ref"), str) or not seg["text_ref"].strip():
            raise UsageError(f"segment {sid} 缺少 text_ref（回复原文位置引用）")
    return segments


def register_reply(reply: dict) -> dict:
    segments = _segments(reply)
    counts: dict[str, int] = {}
    for seg in segments:
        ctype = seg.get("claim_type")
        if ctype:
            counts[ctype] = counts.get(ctype, 0) + 1
    # 重复段披露：摘要文本完全相同的段（重复回复影响理解的体验线索，不判缺陷）
    summary_seen: dict[str, str] = {}
    duplicates: list[str] = []
    for seg in segments:
        summary = str(seg.get("summary") or "").strip()
        if not summary:
            continue
        if summary in summary_seen:
            duplicates.append(f"{summary_seen[summary]}+{seg['segment_id']}")
        else:
            summary_seen[summary] = seg["segment_id"]
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "reply_id": reply.get("reply_id"),
        "segments": segments,
        "counts": {"by_type": counts, "total": len(segments)},
        "unclassified_segments": [s.get("segment_id") for s in segments
                                  if not s.get("claim_type")],
        "duplicate_segments": duplicates,
        "notes": ["主动附加的信息即便不属于用户最初提问，凡可验证且有业务影响的"
                  "声明都应核查；duplicate_segments 属体验线索，不判缺陷"],
    }


def audit_claims(claims: dict) -> dict:
    segments = _segments(claims)
    segment_ids = {s["segment_id"] for s in segments}
    verifications = claims.get("verifications")
    if not isinstance(verifications, list):
        raise UsageError("claims.verifications 必须是数组（允许为空＝全部未核查）")

    status_by_id: dict[str, dict] = {}
    for v in verifications:
        if not isinstance(v, dict):
            raise UsageError("verifications 每项必须是对象")
        sid = v.get("segment_id")
        if sid not in segment_ids:
            raise UsageError(f"verification 引用了不存在的 segment：{sid!r}")
        status = v.get("status")
        if status not in VERIFICATION_STATUSES:
            raise UsageError(f"segment {sid} 的 status {status!r} 不受支持"
                             f"（支持：{list(VERIFICATION_STATUSES)}）")
        status_by_id[sid] = v

    contradicted, pending, verified, unverified = [], [], [], []
    for seg in segments:
        sid = seg["segment_id"]
        v = status_by_id.get(sid)
        if v is None:
            unverified.append(sid)
        elif v["status"] == "verified":
            verified.append(sid)
        elif v["status"] == "contradicted":
            contradicted.append(sid)
        else:
            pending.append(sid)

    # 内部自相矛盾：related_to 指向的段同样被证伪
    internal: list[str] = []
    for sid in contradicted:
        v = status_by_id.get(sid)
        related = v.get("related_to")
        # related_to 由调用方依据回复原文声明；被关联声明已核查（verified 或
        # contradicted）且当前声明被证伪 → 前后自相矛盾候选，交主体裁决
        if related and related in status_by_id \
                and status_by_id[related].get("status") in ("verified", "contradicted"):
            pair = "+".join(sorted([sid, related]))
            if pair not in internal:
                internal.append(pair)

    main_task = claims.get("main_task_result")
    if main_task not in ("pass", "fail", "pending"):
        main_task = "pending"

    counts = {
        "by_status": {"verified": len(verified), "contradicted": len(contradicted),
                      "unverifiable": len(pending)},
        "unverified": len(unverified),
    }
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "reply_id": claims.get("reply_id"),
        "main_task_result": main_task,
        "claim_anomalies": {"contradicted": contradicted},
        "pending_confirmation": pending,
        "unverified_segments": unverified,
        "verified_segments": verified,
        "internal_contradictions": internal,
        "counts": counts,
        "notes": ["主任务结果与附加声明异常分账保留，互不覆盖；"
                  "无法证实的能力边界进入待确认，不直接报缺陷"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="reply_claims.py", description="Agent 完整回复与主动声明核查（reply-claims/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_reg = sub.add_parser("register", help="拆分回复声明段")
    p_reg.add_argument("--reply", required=True)
    p_reg.add_argument("--out", required=True)
    p_audit = sub.add_parser("audit", help="核查声明段")
    p_audit.add_argument("--claims", required=True)
    p_audit.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "register":
            report = register_reply(_load_json(args.reply, "reply"))
        else:
            report = audit_claims(_load_json(args.claims, "claims"))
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
