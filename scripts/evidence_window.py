#!/usr/bin/env python3
"""证据窗口：读取已脱敏的本地文本快照，按需投递带来源的小窗口并核验断言边界。

原则：
- 路径必须限制在指定证据目录内（拒绝绝对路径、`..`、越界符号链接与目录外读取）；
- 原件只读不删改，计算 SHA-256 指纹与实际 UTF-8 输入字节；输出记录实际 UTF-8 窗口字节；
- 每个窗口带行范围、覆盖状态与需扩读原因，截断/局部覆盖不得冒充完整原件；
- 目标缺失、歧义、截断、负向、全局数量与跨区断言不得据局部窗口判通过；
- 会话内首败一经记录不可被后续通过或重放覆盖；
- 每次窗口投递可生成 run_cost 兼容记录（returned_bytes/tool_calls/page_observations），
  不伪造 Token/费用。

用法：
    python scripts/evidence_window.py window --evidence-dir <证据目录> --path <相对路径> \
        --target <目标文本> [--context 2] [--max-lines 60] [--max-bytes 8192] \
        [--run-id R1 --record-id EW-1 --phase execute --cost-records cost.jsonl] [--out window.json]
    python scripts/evidence_window.py deliver --evidence-dir <证据目录> --path <相对路径> \
        --target <目标文本> [--assertion '<断言 JSON>'] [--require-full] [--compact] \
        [--run-id R1 --phase execute --cost-records cost.jsonl] [--out delivery.json]
    （--compact：Agent 获取正文首选精简输出，stdout 仅一份正文+指纹/定位/覆盖截断/结论/风险/必要理由；
      完整 JSON 仍可用不带 --compact 或 --out 落盘获取。）
    python scripts/evidence_window.py assert --window window.json \
        --assertion '{"assertion_id":"A1","kind":"presence","target":"目标文本"}' \
        [--session session.json] [--out result.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

try:
    import run_cost as rc
except ImportError:  # 允许从其他工作目录以路径方式加载
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_cost as rc

SCHEMA = "evidence-window/1"
DELIVERY_SCHEMA = "evidence-window-delivery/1"
COMPACT_SCHEMA = "evidence-window-compact/1"
SESSION_SCHEMA = "evidence-window-session/1"
TOOL_VERSION = "1.0"
DEFAULT_CONTEXT_LINES = 2
DEFAULT_MAX_LINES = 60
DEFAULT_MAX_BYTES = 8192
ASSERTION_KINDS = ("presence", "negative", "global_count", "cross_region")
GLOBAL_ASSERTION_KINDS = ("negative", "global_count", "cross_region")
RULES = (
    "路径必须位于 --evidence-dir 证据目录内；禁止绝对路径与 .. 上级片段。",
    "原件只读，sha256 与 input_bytes 对应磁盘原始 UTF-8 字节；output_bytes 为实际投递窗口 UTF-8 字节。",
    "截断或局部窗口不得据此判通过；需扩读时按 expand_reasons 扩大范围或完整读取。",
    "证明不存在（negative）、全局数量（global_count）与跨区断言（cross_region）必须完整覆盖原件。",
    "目标缺失且覆盖不完整不得判通过；目标重复出现（ambiguous）不得按唯一目标判通过。",
    "同一断言 ID 首次记录生效，首败一经记录不得被后续通过或重放覆盖。",
)


def _text(value):
    return str(value).strip() if value is not None else ""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _positive_int(value, field):
    if not _is_int(value) or value <= 0:
        raise ValueError(f"{field} 必须为正整数：{value!r}")
    return value


def _nonneg_int(value, field):
    if not _is_int(value) or value < 0:
        raise ValueError(f"{field} 必须为非负整数：{value!r}")
    return value


def _is_within(child, root):
    c = os.path.normcase(str(child))
    r = os.path.normcase(str(root))
    try:
        return os.path.commonpath([c, r]) == r
    except ValueError:  # 不同盘符
        return False


def resolve_snapshot_path(evidence_dir, rel_path):
    """把相对路径解析到证据目录内的真实文件；任何越界都抛 ValueError。"""
    root_raw = _text(evidence_dir)
    if not root_raw:
        raise ValueError("缺少证据目录")
    root = Path(root_raw)
    if not root.exists() or not root.is_dir():
        raise ValueError(f"证据目录不存在或不是目录：{root_raw}")
    root = root.resolve(strict=True)
    raw = rel_path if isinstance(rel_path, str) else ""
    if not raw.strip():
        raise ValueError("快照路径不能为空")
    if "\x00" in raw:
        raise ValueError("快照路径包含非法空字符")
    candidate_rel = Path(raw)
    if candidate_rel.is_absolute() or candidate_rel.drive or candidate_rel.anchor:
        raise ValueError(f"快照路径必须是证据目录内的相对路径：{raw!r}")
    if any(part == ".." for part in candidate_rel.parts):
        raise ValueError(f"快照路径禁止上级目录片段 ..：{raw!r}")
    candidate = root / candidate_rel
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        raise ValueError(f"快照文件不存在：{raw!r}") from None
    if not _is_within(resolved, root):
        raise ValueError(f"快照路径越出证据目录：{raw!r}")
    if not resolved.is_file():
        raise ValueError(f"快照路径不是文件：{raw!r}")
    return root, resolved


def read_snapshot(evidence_dir, rel_path):
    """读取证据目录内已脱敏 UTF-8 文本快照并计算原件指纹与实际输入字节。"""
    root, path = resolve_snapshot_path(evidence_dir, rel_path)
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"快照不是有效 UTF-8 文本：{exc}") from None
    lines = text.splitlines(keepends=True)
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "algorithm": "sha256",
        "input_bytes": len(data),
        "total_lines": len(lines),
        "encoding": "utf-8",
        "input_contract": "已脱敏本地 UTF-8 文本快照（只读）",
        "lines": lines,
    }


def _normalize_targets(targets):
    if targets is None:
        return []
    if isinstance(targets, str) or not isinstance(targets, (list, tuple)):
        raise ValueError("targets 必须是字符串数组")
    result = []
    for raw in targets:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"target 必须是非空字符串：{raw!r}")
        if "\n" in raw or "\r" in raw:
            raise ValueError(f"target 不能包含换行符：{raw!r}")
        if raw not in result:
            result.append(raw)
    return result


def _truncate_utf8(text, max_bytes):
    """按字节上限截取文本前缀并保持合法 UTF-8 边界，返回 (片段, 是否截断)。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    if max_bytes <= 0:
        return "", True
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True


def build_window(
    evidence_dir,
    rel_path,
    targets=None,
    start_line=None,
    end_line=None,
    context_lines=DEFAULT_CONTEXT_LINES,
    max_lines=DEFAULT_MAX_LINES,
    max_bytes=DEFAULT_MAX_BYTES,
):
    """读取快照并构造带指纹、行范围、覆盖状态和需扩读原因的证据窗口。"""
    target_list = _normalize_targets(targets)
    if not _is_int(context_lines) or context_lines < 0:
        raise ValueError(f"context_lines 必须为非负整数：{context_lines!r}")
    if max_lines is not None:
        _positive_int(max_lines, "max_lines")
    if max_bytes is not None:
        _positive_int(max_bytes, "max_bytes")

    snap = read_snapshot(evidence_dir, rel_path)
    lines = snap.pop("lines")
    total_lines = snap["total_lines"]

    explicit = start_line is not None or end_line is not None
    if explicit:
        if start_line is None:
            raise ValueError("给出 end_line 时必须同时给出 start_line")
        if not _is_int(start_line) or start_line < 1:
            raise ValueError(f"start_line 必须为 >=1 的整数：{start_line!r}")
        end_value = start_line if end_line is None else end_line
        if not _is_int(end_value) or end_value < 1:
            raise ValueError(f"end_line 必须为 >=1 的整数：{end_line!r}")
        if start_line > end_value:
            raise ValueError(f"start_line 不能大于 end_line：{start_line} > {end_value}")
        if end_value > total_lines or start_line > total_lines:
            raise ValueError(f"行范围越界：请求 {start_line}-{end_value}，快照共 {total_lines} 行")

    # 先在全量快照行上计算目标匹配（只返回统计，不返回未投递全文）
    target_stats = []
    matches_by_target = {}
    for target in target_list:
        match_lines = [idx for idx, line in enumerate(lines, 1) if target in line]
        occurrences = sum(line.count(target) for line in lines)
        matches_by_target[target] = (match_lines, occurrences)

    if explicit:
        req_start, req_end = start_line, start_line if end_line is None else end_line
    elif target_list:
        all_matches = [ln for t in target_list for ln in matches_by_target[t][0]]
        if all_matches:
            req_start = max(1, min(all_matches) - context_lines)
            req_end = min(total_lines, max(all_matches) + context_lines)
        else:
            req_start = req_end = None
    elif total_lines > 0:
        req_start, req_end = 1, total_lines
    else:
        req_start = req_end = None

    delivered = {}  # 行号 -> 实际投递文本（整行或 UTF-8 前缀）
    text_parts = []
    current_bytes = 0
    truncated_by_lines = False
    truncated_by_bytes = False
    partial_last_line = False

    if req_start is not None:
        for lineno in range(req_start, req_end + 1):
            if max_lines is not None and len(delivered) >= max_lines:
                truncated_by_lines = True
                break
            line_text = lines[lineno - 1]
            line_encoded = line_text.encode("utf-8")
            if max_bytes is not None:
                remaining = max_bytes - current_bytes
                if len(line_encoded) > remaining:
                    if not delivered:
                        seg, was_truncated = _truncate_utf8(line_text, remaining)
                        if seg:
                            delivered[lineno] = seg
                            text_parts.append(seg)
                            current_bytes += len(seg.encode("utf-8"))
                            partial_last_line = was_truncated
                    truncated_by_bytes = True
                    break
            delivered[lineno] = line_text
            text_parts.append(line_text)
            current_bytes += len(line_encoded)

    window_text = "".join(text_parts)
    output_bytes = len(window_text.encode("utf-8"))
    delivered_lines = sorted(delivered.keys())
    lines_delivered = len(delivered_lines)
    start_out = delivered_lines[0] if delivered_lines else None
    end_out = delivered_lines[-1] if delivered_lines else None
    truncated = truncated_by_lines or truncated_by_bytes

    if total_lines == 0:
        complete = req_start is None and not truncated
    else:
        complete = (
            not truncated
            and not partial_last_line
            and start_out == 1
            and end_out == total_lines
            and lines_delivered == total_lines
        )
    if truncated:
        coverage_status = "truncated"
    elif complete:
        coverage_status = "full"
    else:
        coverage_status = "partial"

    for target in target_list:
        match_lines, occurrences = matches_by_target[target]
        delivered_match_lines = [
            ln for ln in match_lines
            if ln in delivered and target in delivered[ln]
        ]
        if not match_lines:
            status = "missing"
        elif len(match_lines) > 1:
            status = "ambiguous"
        elif delivered_match_lines:
            status = "present"
        else:
            status = "outside_window"
        target_stats.append({
            "target": target,
            "match_lines": match_lines,
            "match_count": len(match_lines),
            "occurrences": occurrences,
            "delivered_match_lines": delivered_match_lines,
            "delivered": bool(delivered_match_lines),
            "status": status,
        })

    expand_reasons = []
    if truncated:
        expand_reasons.append({
            "code": "window_truncated",
            "detail": "窗口受 max_lines/max_bytes 限制被截断，未投递的原件内容仍存在",
            "by_lines": truncated_by_lines,
            "by_bytes": truncated_by_bytes,
        })
    if not complete:
        range_text = (f"{start_out}-{end_out}" if lines_delivered else "无")
        expand_reasons.append({
            "code": "partial_window",
            "detail": f"窗口投递 {range_text} 行，快照共 {total_lines} 行，整体覆盖不完整",
        })
    for item in target_stats:
        if item["status"] == "outside_window":
            expand_reasons.append({
                "code": "target_outside_window",
                "target": item["target"],
                "match_lines": item["match_lines"],
                "detail": "目标在快照中存在，但命中行未落入本次投递窗口",
            })
        elif item["status"] == "missing" and not complete:
            expand_reasons.append({
                "code": "target_missing_in_partial_scan",
                "target": item["target"],
                "detail": "局部覆盖下未匹配到目标，不能据此判定目标缺失或负向成立",
            })
        elif item["status"] == "ambiguous" and lines_delivered and item["delivered_match_lines"] != item["match_lines"]:
            expand_reasons.append({
                "code": "target_multi_match_partial_delivery",
                "target": item["target"],
                "detail": "目标多次命中且仅部分命中行已投递，需扩读或澄清对象",
            })

    rules_note = (
        "证明不存在、全局数量与跨区断言必须完整覆盖原件；截断、缺失、歧义不得据局部窗口判通过。"
    )
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "snapshot": snap,
        "query": {
            "targets": target_list,
            "start_line": start_line,
            "end_line": end_line,
            "context_lines": context_lines,
            "max_lines": max_lines,
            "max_bytes": max_bytes,
        },
        "start_line": start_out,
        "end_line": end_out,
        "line_range": [start_out, end_out] if lines_delivered else None,
        "requested_line_range": [req_start, req_end] if req_start is not None else None,
        "lines_delivered": lines_delivered,
        "partial_last_line": partial_last_line,
        "text": window_text,
        "output_bytes": output_bytes,
        "coverage": {
            "status": coverage_status,
            "complete": complete,
            "total_lines": total_lines,
            "lines_delivered": lines_delivered,
            "uncovered_lines": max(total_lines - lines_delivered, 0),
            "note": rules_note,
        },
        "truncated": truncated,
        "truncation": {
            "by_lines": truncated_by_lines,
            "by_bytes": truncated_by_bytes,
            "partial_last_line": partial_last_line,
        } if truncated else None,
        "targets": target_stats,
        "needs_expand": bool(expand_reasons),
        "expand_reasons": expand_reasons,
        "rules": list(RULES),
    }


def _assertion_result(window, assertion_id, kind, verdict, reasons, needs_expand):
    return {
        "assertion_id": assertion_id,
        "kind": kind,
        "verdict": verdict,
        "allowed_as_pass": verdict == "pass",
        "needs_expand": bool(needs_expand),
        "reasons": reasons,
        "snapshot_sha256": window.get("snapshot", {}).get("sha256"),
        "line_range": window.get("line_range"),
        "coverage_status": window.get("coverage", {}).get("status"),
        "window_truncated": bool(window.get("truncated")),
    }


def _target_stat(window, target):
    if not isinstance(target, str) or not target.strip():
        raise ValueError(f"断言缺少有效的 target：{target!r}")
    for item in window.get("targets", []):
        if item.get("target") == target:
            return item
    raise ValueError(f"目标 {target!r} 未在窗口中请求；构造窗口时须将其列入 targets")


def evaluate_assertion(window, assertion):
    """在给定窗口上评估单条断言；不允许从局部窗口推出越界通过结论。"""
    if not isinstance(window, dict) or window.get("schema") != SCHEMA:
        raise ValueError("window 不是 evidence-window/1 产物")
    if not isinstance(assertion, dict):
        raise ValueError("assertion 必须是对象")
    kind = _text(assertion.get("kind"))
    if kind not in ASSERTION_KINDS:
        raise ValueError(f"未知断言类型：{kind!r}（允许 {ASSERTION_KINDS}）")
    assertion_id = _text(assertion.get("assertion_id")) or _text(assertion.get("id")) or f"{kind}-assertion"
    complete = bool(window.get("coverage", {}).get("complete"))
    truncated = bool(window.get("truncated"))
    expand_reasons = []

    if kind == "presence":
        stat = _target_stat(window, assertion.get("target"))
        status = stat["status"]
        reasons = []
        needs_expand = False
        if truncated:
            reasons.append({"code": "window_truncated", "detail": "窗口被截断，存在性断言不得直接判通过"})
            verdict, needs_expand = "not_proven", True
        elif status == "ambiguous":
            reasons.append({"code": "target_ambiguous", "detail": f"目标命中 {stat['match_count']} 行，对象不唯一",
                            "match_lines": stat["match_lines"]})
            verdict = "inconclusive"
        elif status == "missing":
            if complete:
                reasons.append({"code": "target_missing", "detail": "完整快照内未匹配到目标"})
                verdict = "fail"
            else:
                reasons.append({"code": "target_missing_partial", "detail": "局部窗口未匹配到目标，不得判通过或失败"})
                verdict, needs_expand = "not_proven", True
        elif status == "outside_window":
            reasons.append({"code": "target_outside_window", "detail": "目标命中行未在本次投递窗口中",
                            "match_lines": stat["match_lines"]})
            verdict, needs_expand = "not_proven", True
        else:  # present
            verdict = "pass"
        return _assertion_result(window, assertion_id, kind, verdict, reasons, needs_expand)

    if kind == "negative":
        stat = _target_stat(window, assertion.get("target"))
        if not complete:
            expand_reasons.append({"code": "negative_requires_full_coverage",
                                   "detail": "负向断言（证明不存在）必须完整覆盖原件，局部窗口不得判通过"})
            if truncated:
                expand_reasons.append({"code": "window_truncated", "detail": "窗口被截断"})
            return _assertion_result(window, assertion_id, kind, "not_proven", expand_reasons, True)
        if stat["status"] == "missing":
            return _assertion_result(window, assertion_id, kind, "pass", [], False)
        return _assertion_result(
            window, assertion_id, kind, "fail",
            [{"code": "target_found_for_negative", "detail": "完整快照内存在被负向断言排除的目标",
              "match_lines": stat["match_lines"]}], False)

    if kind == "global_count":
        stat = _target_stat(window, assertion.get("target"))
        expected = assertion.get("expected_count")
        _nonneg_int(expected, "expected_count")
        if not complete:
            expand_reasons.append({"code": "global_count_requires_full_coverage",
                                   "detail": "全局数量断言必须完整覆盖原件，局部窗口不得判通过"})
            if truncated:
                expand_reasons.append({"code": "window_truncated", "detail": "窗口被截断"})
            return _assertion_result(window, assertion_id, kind, "not_proven", expand_reasons, True)
        actual = stat["occurrences"]
        if actual == expected:
            return _assertion_result(window, assertion_id, kind, "pass", [], False)
        return _assertion_result(
            window, assertion_id, kind, "fail",
            [{"code": "count_mismatch", "detail": f"全局出现次数 {actual} ≠ 期望 {expected}",
              "actual_count": actual, "expected_count": expected}], False)

    # cross_region
    regions = assertion.get("regions")
    if not isinstance(regions, list) or not regions:
        raise ValueError("cross_region 断言需要非空 regions 数组")
    parsed_regions = []
    for region in regions:
        if not isinstance(region, dict):
            raise ValueError("regions 每项必须是对象")
        target = region.get("target")
        _target_stat(window, target)
        r_start = region.get("start_line")
        r_end = region.get("end_line")
        if not _is_int(r_start) or not _is_int(r_end) or r_start < 1 or r_end < r_start:
            raise ValueError(f"区域行范围非法：{region!r}")
        parsed_regions.append((target, r_start, r_end))
    if not complete:
        expand_reasons.append({"code": "cross_region_requires_full_coverage",
                               "detail": "跨区断言必须完整覆盖涉及区域/原件，局部窗口不得判通过"})
        if truncated:
            expand_reasons.append({"code": "window_truncated", "detail": "窗口被截断"})
        return _assertion_result(window, assertion_id, kind, "not_proven", expand_reasons, True)

    ambiguous_regions = []
    for target, r_start, r_end in parsed_regions:
        stat = _target_stat(window, target)
        in_region = [ln for ln in stat["match_lines"] if r_start <= ln <= r_end]
        if not in_region:
            return _assertion_result(
                window, assertion_id, kind, "fail",
                [{"code": "target_missing_in_region",
                  "detail": f"区域 {r_start}-{r_end} 内未找到目标 {target!r}",
                  "target": target, "region": [r_start, r_end]}], False)
        if len(in_region) > 1:
            ambiguous_regions.append({"target": target, "region": [r_start, r_end], "match_lines": in_region})
    if ambiguous_regions:
        return _assertion_result(
            window, assertion_id, kind, "inconclusive",
            [{"code": "target_ambiguous_in_region", "detail": "区域内有多个匹配，对象不唯一",
              "regions": ambiguous_regions}], False)
    return _assertion_result(window, assertion_id, kind, "pass", [], False)


def new_session(window):
    """创建与原件指纹绑定的断言会话。"""
    if not isinstance(window, dict) or window.get("schema") != SCHEMA:
        raise ValueError("window 不是 evidence-window/1 产物")
    return {
        "schema": SESSION_SCHEMA,
        "tool_version": TOOL_VERSION,
        "snapshot_sha256": window["snapshot"]["sha256"],
        "assertions": [],
        "ignored_replays": [],
        "first_failure": None,
        "passes_after_first_failure": 0,
        "overall": "not_proven",
        "rules": [
            "会话绑定原件 SHA-256，换原件或篡改后的窗口不得写入同一会话。",
            "同一 assertion_id 仅首次记录生效，重放不覆盖首条结果。",
            "首败一经记录永久保留，后续通过不改变 overall=fail。",
        ],
    }


def _session_overall(session):
    if session.get("first_failure") is not None:
        return "fail"
    assertions = session.get("assertions", [])
    if not assertions:
        return "not_proven"
    if all(item.get("verdict") == "pass" for item in assertions):
        return "pass"
    return "not_proven"


def record_assertion(session, window, assertion):
    """评估并记录断言；首败保留，同一断言 ID 首次生效。"""
    if not isinstance(session, dict) or session.get("schema") != SESSION_SCHEMA:
        raise ValueError("session 不是 evidence-window-session/1 产物")
    if not isinstance(window, dict) or window.get("schema") != SCHEMA:
        raise ValueError("window 不是 evidence-window/1 产物")
    snap_sha = window["snapshot"]["sha256"]
    if snap_sha != session.get("snapshot_sha256"):
        raise ValueError("原件指纹不一致：窗口与当前断言会话绑定的快照不同")
    result = evaluate_assertion(window, assertion)
    assertion_id = result["assertion_id"]
    existing_ids = {item["assertion_id"] for item in session["assertions"]}
    duplicate_ignored = assertion_id in existing_ids
    if duplicate_ignored:
        session["ignored_replays"].append({
            "assertion_id": assertion_id,
            "attempted_verdict": result["verdict"],
            "reason": "同一 assertion_id 首次记录生效，不得择优重放",
        })
    else:
        order = len(session["assertions"]) + 1
        session["assertions"].append({
            "assertion_id": assertion_id,
            "kind": result["kind"],
            "verdict": result["verdict"],
            "reasons": result["reasons"],
            "recorded_order": order,
            "snapshot_sha256": snap_sha,
            "line_range": result["line_range"],
            "coverage_status": result["coverage_status"],
        })
        if result["verdict"] == "fail" and session.get("first_failure") is None:
            session["first_failure"] = {
                "assertion_id": assertion_id,
                "kind": result["kind"],
                "verdict": "fail",
                "reasons": result["reasons"],
                "recorded_order": order,
                "snapshot_sha256": snap_sha,
                "line_range": result["line_range"],
                "coverage_status": result["coverage_status"],
            }
        if result["verdict"] == "pass" and session.get("first_failure") is not None:
            session["passes_after_first_failure"] += 1
    session["overall"] = _session_overall(session)
    return {
        "result": result,
        "duplicate_ignored": duplicate_ignored,
        "session": session,
    }


def build_cost_record(window, run_id, record_id=None, phase="execute", activity="formal_execution",
                      repeated_bytes=None):
    """生成 run_cost 兼容的成本计数记录：记录实际输出字节与工具调用，不填 Token。"""
    if not isinstance(window, dict) or window.get("schema") != SCHEMA:
        raise ValueError("window 不是 evidence-window/1 产物")
    run_id = _text(run_id)
    if not run_id:
        raise ValueError("成本记录需要非空 run_id")
    phase = _text(phase).lower()
    if phase not in rc.PHASES:
        raise ValueError(f"phase 非法：{phase!r}（允许 {rc.PHASES}）")
    if activity not in rc.ACTIVITIES:
        raise ValueError(f"activity 非法：{activity!r}（允许 {rc.ACTIVITIES}）")
    if repeated_bytes is not None:
        _nonneg_int(repeated_bytes, "repeated_bytes")
    snap_sha = window["snapshot"]["sha256"]
    if not record_id:
        record_id = (f"EW-{snap_sha[:12]}-L{window.get('start_line') or 0}-"
                     f"{(window.get('end_line') or 0)}-{window['output_bytes']}")
    raw = {
        "record_id": _text(record_id),
        "run_id": run_id,
        "phase": phase,
        "activity": activity,
        "measurement_kind": "measured",
        "measurement_source": "evidence_window",
        "tool_calls": 1,
        "returned_bytes": window["output_bytes"],
        "page_observations": 1,
    }
    if repeated_bytes is not None:
        raw["repeated_bytes"] = repeated_bytes
    return rc.validate_record(raw)


def append_cost_record(path, record):
    """把已校验的 run_cost 记录追加到 JSONL，供 run_cost.summarize / phases 消费。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return p


def _collect_assertion_targets(assertions):
    """校验断言结构并收集必须纳入窗口的 target，避免 evaluate_assertion 时目标未请求。"""
    if assertions is None:
        return []
    if not isinstance(assertions, (list, tuple)):
        raise ValueError("assertions 必须是断言对象数组")
    targets = []
    for assertion in assertions:
        if not isinstance(assertion, dict):
            raise ValueError("assertion 必须是对象")
        kind = _text(assertion.get("kind"))
        if kind not in ASSERTION_KINDS:
            raise ValueError(f"未知断言类型：{kind!r}（允许 {ASSERTION_KINDS}）")
        if kind == "cross_region":
            regions = assertion.get("regions")
            if not isinstance(regions, list) or not regions:
                raise ValueError("cross_region 断言需要非空 regions 数组")
            for region in regions:
                if not isinstance(region, dict):
                    raise ValueError("regions 每项必须是对象")
                target = region.get("target")
                if not isinstance(target, str) or not target.strip():
                    raise ValueError(f"断言缺少有效的 target：{target!r}")
                if target not in targets:
                    targets.append(target)
        else:
            target = assertion.get("target")
            if not isinstance(target, str) or not target.strip():
                raise ValueError(f"断言缺少有效的 target：{target!r}")
            if target not in targets:
                targets.append(target)
    return targets


def _delivery_verdict(assertion_results):
    if not assertion_results:
        return "not_asserted", False
    verdicts = [item["verdict"] for item in assertion_results]
    allowed = all(bool(item["allowed_as_pass"]) for item in assertion_results)
    if all(v == "pass" for v in verdicts):
        return "pass", allowed
    if any(v == "fail" for v in verdicts):
        return "fail", False
    if any(v == "not_proven" for v in verdicts):
        return "not_proven", False
    return "inconclusive", False


def deliver_snapshot(evidence_dir, rel_path, *, targets=None, assertions=None, require_full=False,
                     context_lines=DEFAULT_CONTEXT_LINES, max_lines=None, max_bytes=None):
    """默认模型回传入口：读取已脱敏落盘原件，内部决定是否扩读，仅生成一份最终正文。

    - 小页（整页落在预算内）或必需全局（require_full 或 negative/global_count/cross_region 断言）
      直接返回完整正文一次；
    - 大页且唯一可靠命中只返回带行定位的局部窗口；
    - 歧义、未命中、越界或截断（含否定断言覆盖不足）不得判通过；
    - max_lines/max_bytes 为 None 时自动取默认预算（小页/必需全局用整页大小，不截断）；
      显式给出时作为硬上限，截断即证据不足。
    原件只读，返回体只包含一份正文（body.text），返回字节按最终正文 UTF-8 计算。
    """
    assertion_list = [] if assertions is None else list(assertions)
    declared = _normalize_targets(targets)
    for target in _collect_assertion_targets(assertion_list):
        if target not in declared:
            declared.append(target)
    declared = _normalize_targets(declared)
    if max_lines is not None:
        _positive_int(max_lines, "max_lines")
    if max_bytes is not None:
        _positive_int(max_bytes, "max_bytes")
    if not _is_int(context_lines) or context_lines < 0:
        raise ValueError(f"context_lines 必须为非负整数：{context_lines!r}")
    if not isinstance(require_full, bool):
        raise ValueError(f"require_full 必须是布尔值：{require_full!r}")

    initial = read_snapshot(evidence_dir, rel_path)
    total_lines = initial["total_lines"]
    input_bytes = initial["input_bytes"]
    initial_sha = initial["sha256"]
    budget_lines = max_lines if max_lines is not None else DEFAULT_MAX_LINES
    budget_bytes = max_bytes if max_bytes is not None else DEFAULT_MAX_BYTES
    small_page = total_lines <= budget_lines and input_bytes <= budget_bytes
    global_required = bool(require_full) or any(
        _text(item.get("kind")) in GLOBAL_ASSERTION_KINDS for item in assertion_list
    )

    if global_required or small_page:
        strategy = "full_once"
        reason = "global_coverage_required" if global_required else "small_page_fits_budget"
        if total_lines == 0:
            window = build_window(
                evidence_dir, rel_path, targets=declared or None, context_lines=context_lines,
                max_lines=max_lines or DEFAULT_MAX_LINES,
                max_bytes=max_bytes or DEFAULT_MAX_BYTES,
            )
        else:
            effective_lines = total_lines if max_lines is None else min(total_lines, max_lines)
            effective_bytes = input_bytes if max_bytes is None else min(input_bytes, max_bytes)
            window = build_window(
                evidence_dir, rel_path, targets=declared or None,
                start_line=1, end_line=total_lines, context_lines=context_lines,
                max_lines=max(effective_lines, 1), max_bytes=max(effective_bytes, 1),
            )
    elif declared:
        window = build_window(
            evidence_dir, rel_path, targets=declared, context_lines=context_lines,
            max_lines=budget_lines, max_bytes=budget_bytes,
        )
        statuses = [item["status"] for item in window["targets"]]
        if any(status == "ambiguous" for status in statuses):
            strategy, reason = "ambiguous", "target_ambiguous"
        elif any(status == "missing" for status in statuses):
            strategy, reason = "missing", "target_missing"
        elif any(status == "outside_window" for status in statuses):
            strategy, reason = "outside_window", "target_outside_window"
        elif window["truncated"]:
            strategy, reason = "truncated", "window_truncated"
        else:
            strategy, reason = "located_partial", "unique_located_hit"
    else:
        window = build_window(
            evidence_dir, rel_path, start_line=1, end_line=total_lines,
            context_lines=context_lines, max_lines=budget_lines, max_bytes=budget_bytes,
        )
        if window["truncated"]:
            strategy, reason = "truncated", "window_truncated"
        else:
            strategy, reason = "generic_partial", "no_target_for_localization"

    if window["snapshot"]["sha256"] != initial_sha or window["snapshot"]["input_bytes"] != input_bytes:
        raise ValueError("快照在读取期间发生变化，拒绝返回不一致的正文")

    assertion_results = [evaluate_assertion(window, item) for item in assertion_list]
    verdict, allowed_as_pass = _delivery_verdict(assertion_results)
    if assertion_results:
        needs_expand = any(bool(item["needs_expand"]) for item in assertion_results)
    elif strategy in ("full_once", "located_partial"):
        needs_expand = bool(window["truncated"])
    elif strategy == "ambiguous":
        needs_expand = False
    else:
        needs_expand = True
    if strategy == "ambiguous":
        # 重复目标扩读全文也无法消歧，交由澄清或转 AI，不诱导模型再次扩读
        needs_expand = False

    if verdict == "pass" or (verdict == "not_asserted" and not needs_expand
                             and strategy in ("full_once", "located_partial")):
        next_action = "none"
    elif verdict == "fail":
        next_action = "handoff_ai_review_failed_assertion"
    elif strategy == "ambiguous" or verdict == "inconclusive":
        next_action = "clarify_target_or_handoff_ai"
    elif strategy in ("missing", "outside_window"):
        next_action = "verify_target_or_expand_full_once_then_handoff_ai"
    elif window["truncated"]:
        next_action = "increase_budget_or_handoff_ai"
    else:
        next_action = "handoff_ai_or_explicit_full_request"

    final_text = window["text"]
    returned_bytes = len(final_text.encode("utf-8"))
    if returned_bytes != window["output_bytes"]:
        raise ValueError("最终正文 UTF-8 字节与窗口计数不一致")
    snapshot = dict(window["snapshot"])
    snapshot["on_disk"] = True
    snapshot["original_read_only"] = True
    return {
        "schema": DELIVERY_SCHEMA,
        "tool_version": TOOL_VERSION,
        "delivery_policy": "auto_single_final_body",
        "snapshot": snapshot,
        "query": {
            "targets": declared,
            "assertions": assertion_list,
            "require_full": require_full,
            "context_lines": context_lines,
            "max_lines": max_lines,
            "max_bytes": max_bytes,
        },
        "decision": {
            "strategy": strategy,
            "reason": reason,
            "return_count": 1,
            "body_copies": 1,
            "single_final_body": True,
            "model_round_trips": 1,
            "note": "程序内决定是否扩读；一次调用只回送一份最终正文，不再先局部后全文回送多份正文",
        },
        "body": {
            "text": final_text,
            "encoding": "utf-8",
            "returned_bytes": returned_bytes,
            "line_range": window["line_range"],
            "lines_delivered": window["lines_delivered"],
            "located": {
                "path": window["snapshot"]["path"],
                "line_range": window["line_range"],
                "match_lines": {item["target"]: item["match_lines"] for item in window["targets"]},
            },
        },
        "coverage": window["coverage"],
        "truncated": window["truncated"],
        "truncation": window["truncation"],
        "targets": window["targets"],
        "window_needs_expand": window["needs_expand"],
        "expand_reasons": window["expand_reasons"],
        "needs_expand": needs_expand,
        "next_action": next_action,
        "verdict": verdict,
        "allowed_as_pass": allowed_as_pass,
        "assertions": assertion_results,
        "accounting": {
            "basis": "final_body_utf8_bytes",
            "returned_bytes": returned_bytes,
            "return_count": 1,
            "tool_calls": 1,
            "repeated_bytes": 0,
            "note": ("只计实际最终正文 UTF-8 字节与回传次数；模型 Token/费用仅采纳宿主 usage，"
                     "缺宿主用量时成本入口标 unavailable，缓存/推理不重复加总"),
        },
        "rules": list(RULES),
    }


def build_delivery_cost_record(delivery, run_id, record_id=None, phase="execute",
                               activity="formal_execution", host_usage=None):
    """把一次实际模型回传记为 run_cost 兼容记录，接入三阶段成本入口。

    returned_bytes 取最终正文 UTF-8 字节，tool_calls 取回传次数；host_usage 仅采纳
    input/output/reasoning/cached/actual_cost 实测值，缺省时不填 Token 字段（成本入口标
    unavailable），cached/reasoning 由 run_cost 按子集披露、不重复加总。
    """
    if not isinstance(delivery, dict) or delivery.get("schema") != DELIVERY_SCHEMA:
        raise ValueError("delivery 不是 evidence-window-delivery/1 产物")
    run_id = _text(run_id)
    if not run_id:
        raise ValueError("成本记录需要非空 run_id")
    phase = _text(phase).lower()
    if phase not in rc.PHASES:
        raise ValueError(f"phase 非法：{phase!r}（允许 {rc.PHASES}）")
    if activity not in rc.ACTIVITIES:
        raise ValueError(f"activity 非法：{activity!r}（允许 {rc.ACTIVITIES}）")
    body = delivery.get("body") if isinstance(delivery.get("body"), dict) else {}
    returned_bytes = body.get("returned_bytes")
    if not _is_int(returned_bytes) or returned_bytes < 0:
        raise ValueError(f"delivery.body.returned_bytes 非法：{returned_bytes!r}")
    snap_sha = _text((delivery.get("snapshot") or {}).get("sha256"))
    if not record_id:
        record_id = f"EWD-{snap_sha[:12]}-{returned_bytes}-1"
    raw = {
        "record_id": _text(record_id),
        "run_id": run_id,
        "phase": phase,
        "activity": activity,
        "measurement_kind": "measured",
        "measurement_source": "evidence_window_delivery",
        "tool_calls": 1,
        "returned_bytes": returned_bytes,
        "repeated_bytes": 0,
        "page_observations": 1,
    }
    if host_usage is not None:
        if not isinstance(host_usage, dict):
            raise ValueError("host_usage 必须是对象或 null")
        allowed = tuple(rc.MEASUREMENT_FIELDS) + ("total_tokens",)
        for key in host_usage:
            if key not in allowed:
                raise ValueError(f"host_usage 含未知字段：{key!r}（允许 {allowed}）")
        for key in rc.MEASUREMENT_FIELDS:
            value = host_usage.get(key)
            if value is not None:
                raw[key] = value
        # total_tokens 是 input/output 的汇总别名，不落盘也不参与加总，避免重复计数。
    return rc.validate_record(raw)


def compact_delivery(delivery, host_usage=None):
    """把完整投递投影为精简模型输出（--compact）：只回一份正文，保留必要结论与全部风险。

    包含：最终正文一次、来源指纹、定位范围、覆盖/截断、结论（verdict）、是否可通过
    （allowed_as_pass）、是否仍需扩读（needs_expand）、决策理由、下一步、非通过断言与
    展开/歧义/缺失/截断风险（不得省略）。完整 JSON 诊断仍由不带 --compact 或 --out 获取。
    宿主 usage 缺省时 model_usage.available=false，不虚报 Token/费用。
    """
    if not isinstance(delivery, dict) or delivery.get("schema") != DELIVERY_SCHEMA:
        raise ValueError("delivery 不是 evidence-window-delivery/1 产物")
    body = delivery.get("body") if isinstance(delivery.get("body"), dict) else {}
    snap = delivery.get("snapshot") if isinstance(delivery.get("snapshot"), dict) else {}
    decision = delivery.get("decision") if isinstance(delivery.get("decision"), dict) else {}
    coverage = delivery.get("coverage") if isinstance(delivery.get("coverage"), dict) else {}
    final_text = body.get("text")
    returned_bytes = body.get("returned_bytes")
    if not isinstance(final_text, str) or not _is_int(returned_bytes) or returned_bytes < 0:
        raise ValueError("delivery 缺少有效的最终正文或字节计数")
    located = body.get("located") if isinstance(body.get("located"), dict) else {}
    assertions = []
    for item in delivery.get("assertions") or []:
        if not isinstance(item, dict):
            continue
        assertions.append({
            "assertion_id": item.get("assertion_id"),
            "kind": item.get("kind"),
            "verdict": item.get("verdict"),
            "allowed_as_pass": bool(item.get("allowed_as_pass")),
            "needs_expand": bool(item.get("needs_expand")),
            "reasons": list(item.get("reasons") or []),
        })
    targets = [
        {"target": item.get("target"), "status": item.get("status"),
         "match_count": item.get("match_count"), "match_lines": item.get("match_lines")}
        for item in (delivery.get("targets") or []) if isinstance(item, dict)
    ]
    expand_reasons = list(delivery.get("expand_reasons") or [])
    risks = []
    for item in assertions:
        if item["verdict"] != "pass" or not item["allowed_as_pass"]:
            risks.append({
                "kind": "assertion_not_passed",
                "assertion_id": item["assertion_id"],
                "assertion_kind": item["kind"],
                "verdict": item["verdict"],
                "allowed_as_pass": item["allowed_as_pass"],
                "needs_expand": item["needs_expand"],
                "reasons": item["reasons"],
            })
    for reason in expand_reasons:
        risks.append({"kind": "expand_reason", "reason": reason})
    for item in targets:
        if item["status"] in ("ambiguous", "missing", "outside_window"):
            risks.append({"kind": "target_risk", "target": item["target"],
                          "status": item["status"], "match_count": item["match_count"],
                          "match_lines": item["match_lines"]})
    if delivery.get("truncated"):
        risks.append({"kind": "truncated", "truncation": delivery.get("truncation")})
    verdict = delivery.get("verdict")
    allowed_as_pass = bool(delivery.get("allowed_as_pass"))
    if verdict in ("fail", "not_proven", "inconclusive") or (verdict == "pass" and not allowed_as_pass):
        risks.append({"kind": "verdict_not_passed", "verdict": verdict,
                      "allowed_as_pass": allowed_as_pass,
                      "strategy": decision.get("strategy"), "reason": decision.get("reason"),
                      "next_action": delivery.get("next_action")})

    if host_usage is None:
        model_usage = {
            "available": False,
            "note": "未提供宿主实测 usage，不虚报 Token/费用；只记最终正文 UTF-8 字节与回传次数",
        }
    else:
        if not isinstance(host_usage, dict):
            raise ValueError("host_usage 必须是对象或 null")
        allowed_keys = tuple(rc.MEASUREMENT_FIELDS) + ("total_tokens",)
        for key in host_usage:
            if key not in allowed_keys:
                raise ValueError(f"host_usage 含未知字段：{key!r}（允许 {allowed_keys}）")
        probe = {"record_id": "compact-usage", "run_id": "compact",
                 "phase": rc.PHASES[0], "activity": rc.ACTIVITIES[0],
                 "measurement_kind": "measured"}
        for key in rc.MEASUREMENT_FIELDS:
            if host_usage.get(key) is not None:
                probe[key] = host_usage[key]
        validated = rc.validate_record(probe)
        model_usage = {"available": True, "source": "host_reported_usage"}
        for key in rc.MEASUREMENT_FIELDS:
            if validated.get(key) is not None:
                model_usage[key] = validated[key]
        tokens_in = validated.get("input_tokens")
        tokens_out = validated.get("output_tokens")
        if tokens_in is not None or tokens_out is not None:
            model_usage["total_measured"] = (tokens_in or 0) + (tokens_out or 0)
        if validated.get("cached_tokens") is not None:
            model_usage["cached_additive"] = False
        if validated.get("reasoning_tokens") is not None:
            model_usage["reasoning_additive"] = False

    return {
        "schema": COMPACT_SCHEMA,
        "body": final_text,
        "source": {
            "path": snap.get("path"),
            "sha256": snap.get("sha256"),
            "input_bytes": snap.get("input_bytes"),
            "on_disk": bool(snap.get("on_disk")),
            "original_read_only": bool(snap.get("original_read_only")),
        },
        "located": {
            "line_range": body.get("line_range"),
            "match_lines": located.get("match_lines") or {},
        },
        "coverage": {
            "status": coverage.get("status"),
            "complete": bool(coverage.get("complete")),
            "total_lines": coverage.get("total_lines"),
            "lines_delivered": coverage.get("lines_delivered"),
        },
        "truncated": bool(delivery.get("truncated")),
        "truncation": delivery.get("truncation"),
        "verdict": verdict,
        "allowed_as_pass": allowed_as_pass,
        "needs_expand": bool(delivery.get("needs_expand")),
        "decision": {
            "strategy": decision.get("strategy"),
            "reason": decision.get("reason"),
            "return_count": 1,
            "body_copies": 1,
        },
        "next_action": delivery.get("next_action"),
        "targets": targets,
        "assertions": assertions,
        "risks": risks,
        "accounting": {
            "basis": "final_body_utf8_bytes",
            "returned_bytes": returned_bytes,
            "return_count": 1,
            "tool_calls": 1,
            "repeated_bytes": 0,
        },
        "model_usage": model_usage,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="证据窗口：已脱敏快照小窗口投递、断言边界与成本计数联动")
    sub = ap.add_subparsers(dest="cmd")

    w = sub.add_parser("window", help="生成带指纹/行范围/字节/覆盖状态的证据窗口")
    w.add_argument("--evidence-dir", required=True)
    w.add_argument("--path", required=True, help="证据目录内的相对路径")
    w.add_argument("--target", action="append", default=None, help="目标文本，可重复指定")
    w.add_argument("--start-line", type=int)
    w.add_argument("--end-line", type=int)
    w.add_argument("--context", type=int, default=DEFAULT_CONTEXT_LINES)
    w.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    w.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    w.add_argument("--run-id")
    w.add_argument("--record-id")
    w.add_argument("--phase", default="execute")
    w.add_argument("--activity", default="formal_execution")
    w.add_argument("--repeated-bytes", type=int)
    w.add_argument("--cost-records", help="追加 run_cost 兼容记录的 JSONL 路径")
    w.add_argument("--out")

    a = sub.add_parser("assert", help="对窗口评估断言并写入会话（保留首败）")
    a.add_argument("--window", required=True)
    a.add_argument("--assertion", required=True, help="断言 JSON 字符串")
    a.add_argument("--session")
    a.add_argument("--out")

    d = sub.add_parser("deliver", help="默认模型回传入口：内部决定扩读，仅返回一份最终正文并记账")
    d.add_argument("--evidence-dir", required=True)
    d.add_argument("--path", required=True, help="证据目录内已脱敏原件的相对路径")
    d.add_argument("--target", action="append", default=None, help="目标文本，可重复指定")
    d.add_argument("--assertion", action="append", default=None, help="断言 JSON 字符串，可重复指定")
    d.add_argument("--require-full", action="store_true", help="必需全局覆盖，直接返回完整正文一次")
    d.add_argument("--context", type=int, default=DEFAULT_CONTEXT_LINES)
    d.add_argument("--max-lines", type=int, default=None, help="显式硬上限；省略时自动决定")
    d.add_argument("--max-bytes", type=int, default=None, help="显式硬上限；省略时自动决定")
    d.add_argument("--run-id")
    d.add_argument("--record-id")
    d.add_argument("--phase", default="execute")
    d.add_argument("--activity", default="formal_execution")
    d.add_argument("--usage-json", help="可选：宿主实测 usage JSON（input/output/cached/reasoning/actual_cost）")
    d.add_argument("--cost-records", help="追加 run_cost 兼容记录的 JSONL 路径")
    d.add_argument("--compact", action="store_true",
                   help="精简模型输出（Agent 首选）：stdout 仅一份正文+指纹/定位/覆盖截断/结论/风险；--out 仍落完整 JSON")
    d.add_argument("--out")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "deliver":
            assertions = [json.loads(item) for item in (args.assertion or [])]
            host_usage = json.loads(args.usage_json) if args.usage_json else None
            delivery = deliver_snapshot(
                args.evidence_dir, args.path, targets=args.target, assertions=assertions,
                require_full=bool(args.require_full), context_lines=args.context,
                max_lines=args.max_lines, max_bytes=args.max_bytes,
            )
            cost_record = None
            if args.cost_records:
                if not args.run_id:
                    raise ValueError("--cost-records 需要同时提供 --run-id")
                cost_record = build_delivery_cost_record(
                    delivery, args.run_id, record_id=args.record_id, phase=args.phase,
                    activity=args.activity, host_usage=host_usage,
                )
            payload = delivery
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(text, encoding="utf-8")
            if cost_record is not None:
                append_cost_record(args.cost_records, cost_record)
            if args.compact:
                print(json.dumps(compact_delivery(delivery, host_usage=host_usage),
                                 ensure_ascii=False, separators=(",", ":")))
            else:
                print(text)
            return 0
        if args.cmd == "window":
            window = build_window(
                args.evidence_dir, args.path, targets=args.target,
                start_line=args.start_line, end_line=args.end_line,
                context_lines=args.context, max_lines=args.max_lines, max_bytes=args.max_bytes,
            )
            cost_record = None
            if args.cost_records:
                if not args.run_id:
                    raise ValueError("--cost-records 需要同时提供 --run-id")
                cost_record = build_cost_record(
                    window, args.run_id, record_id=args.record_id, phase=args.phase,
                    activity=args.activity, repeated_bytes=args.repeated_bytes,
                )
            payload = window
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(text, encoding="utf-8")
            if cost_record is not None:
                append_cost_record(args.cost_records, cost_record)
            print(text)
            return 0
        if args.cmd == "assert":
            window_data = json.loads(Path(args.window).read_text(encoding="utf-8-sig"))
            assertion = json.loads(args.assertion)
            session_path = Path(args.session) if args.session else None
            if session_path is not None and session_path.exists():
                session = json.loads(session_path.read_text(encoding="utf-8-sig"))
            else:
                session = new_session(window_data)
            payload = record_assertion(session, window_data, assertion)
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            if session_path is not None:
                session_path.parent.mkdir(parents=True, exist_ok=True)
                session_path.write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(text, encoding="utf-8")
            print(text)
            return 0
        ap.print_help()
        return 2
    except (ValueError, OSError, json.JSONDecodeError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
