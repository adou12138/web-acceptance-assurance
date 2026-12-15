#!/usr/bin/env python3
"""交付前对账：用例 × 证据 × 问题表（v2.7.1 R12，只读检查，不改任何文件）。

背景：评审指出两件既有门禁没接住的事——
  1. 场景/专项被挂到不相关的既有用例上，改写原回归成绩（DSL 专项挂在通用设置
     用例、逻辑场景挂在 JSONL 模板用例）；
  2. 翻案后（判据被撤回）问题表仍引用失效判据；新增覆盖靠文件名命中判"已测"。

本脚本把交付前对账从人工挑选改成机械核对，六类检查：
  - 证据完整性：台账/探索记录引用的证据文件存在且 sha256 一致；PASS/FAIL 必带证据。
  - 用例归属：同一用例的后续 attempt 若 intended_action 变化且证据不重叠，视为
    计划外场景覆盖既有成绩（`case_scope_overwritten`）；须走计划变更/独立编号，
    或在 `--scope-corrections` 里登记更正（原台账不改写，更正后重算成绩）。
  - 命令覆盖：覆盖盘点表声称"已测"的行必须能绑定到台账 FINISH 或探索记录及
    其证据（文件名命中不算数）；提供 `--catalog` 时逐个 HTTP action 核对盘点表，
    命令名按 `[A-Za-z0-9][A-Za-z0-9-]*` 解析（数字开头的 `360-report` 不能漏），
    builtin 本地工具条目不进入 HTTP 接口覆盖分母。
  - 翻案同步：`--retractions` 登记的撤回判据不得再出现在问题表/报告/受限清单
    中（只有紧邻"已撤回/已作废/翻案"等披露标记时允许作为更正说明出现）。
  - 发现去向：给出 `--review-log` 时每条原始发现须在 `--dispositions` 有去向
    （展示/合并/排除），去向值须合法；展示/合并须有存在目标；排除须写理由。
  - 探索记录证据：`--exploration-records` 的每条记录同样核对证据存在与哈希。
  - 台账链不可验（链断裂/无 digest 链）记 gap（`ledger_chain_unverified`），
    不再只作披露——损坏或篡改的台账不得通过 `--enforce`。
  - 成绩口径与 `execution_ledger` 汇总对齐：pending（有 BEGIN 无 FINISH）、
    坏证据、`cause=product` 优先 FAIL、PASS/FAIL 混合（flaky）均按台账口径；
    `--scope-corrections` 的 `to` 若为 cases 内另一用例，attempt 归属转入该用例重算。
  - `not_checked` 列出本次未执行的检查面（对应输入未提供），区分"没查"与"查了没问题"。

所有判定只输出 `gaps`（缺口）与 `warnings`（披露），不产出业务通过/不通过结论；
`--enforce` 时存在 gaps 退出码 1。证据内容仍需人工/工具复核，本脚本只核对绑定。

用法：
    python scripts/delivery_reconcile.py --ledger <workspace|events.jsonl> \
        --cases <cases.json> [--issue-table <问题审核筛选表.csv>] \
        [--report-html <报告.html>] [--restricted <受限清单.csv>] \
        [--inventory <命令覆盖盘点.csv>] [--catalog <schema.json>] \
        [--review-log <复核记录.csv>] [--dispositions <dispositions.json>] \
        [--retractions <retractions.json>] [--scope-corrections <corrections.json>] \
        [--exploration-records <records.jsonl>] [--out <reconcile.json>] [--enforce]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path

SCHEMA = "delivery-reconcile/1"
TOOL_VERSION = "1.1.0"

RETEST_MARKERS = ("复测", "重测", "回归", "retest", "recheck")
DISCLOSURE_MARKERS = ("已撤回", "已作废", "已修正", "翻案", "撤回判据", "retracted", "作废")
TRUE_VALUES = {"是", "y", "yes", "true", "pass", "已测", "covered", "1"}
DISPOSITION_VALUES = ("展示", "合并", "排除")
REASON_KEYS = ("reason", "note", "理由")

CASE_TOKEN_RE = re.compile(r"(?:TC|EXP|EXEC|RUN)-[A-Za-z0-9][A-Za-z0-9_-]*")
EV_TOKEN_RE = re.compile(r"EV-[A-Za-z0-9][A-Za-z0-9_.-]*")

GROUP_COLS = ("命令组", "group", "cmd_group")
SUB_COLS = ("子命令", "subcommand", "sub_command", "sub")
TESTED_COLS = ("是否已测", "已测", "tested", "covered")
EVIDENCE_COLS = ("证据", "证据文件", "evidence", "evidence_names")
REF_COLS = ("对应用例", "用例", "用例ID", "case", "case_id", "关联用例", "备注", "note")

ISSUE_ID_COLS = ("问题编号", "id", "finding_id", "编号")
ISSUE_SOURCE_COLS = ("来源与证据", "来源", "source", "证据")


def _load_sibling(name):
    path = Path(__file__).resolve().with_name(f"{name}.py")
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    return module


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(text):
    """比对用归一化：去空白与中英文引号、统一小写。"""
    text = str(text or "").lower()
    for ch in ('"', "'", "“", "”", "‘", "’", "「", "」", "『", "』"):
        text = text.replace(ch, "")
    return "".join(text.split())


def _strip_html(text):
    return re.sub(r"<[^>]+>", " ", str(text or ""))


def _load_json(path, label):
    if path is None:
        return None
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在：{path}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} 解析失败：{exc}") from exc


def _load_jsonl(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在：{path}")
    records = []
    for number, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label} 第 {number} 行解析失败：{exc}") from exc
    return records


def _read_csv(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在：{path}")
    with open(p, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return [], []
    return rows, list(rows[0].keys())


def _pick_col(columns, candidates):
    for name in candidates:
        if name in columns:
            return name
    return None


def _load_cases(path):
    data = _load_json(path, "cases")
    cases = data.get("testcases") if isinstance(data, dict) else None
    if not isinstance(cases, list):
        raise ValueError("cases 文件缺少 testcases 数组")
    return {str(c.get("id")): c for c in cases if c.get("id")}


def _load_events(ledger):
    """返回 (events, chain_verified, strict_error)。优先走 execution_ledger 验链。"""
    path = Path(ledger)
    file_path = path if path.is_file() else path / "events.jsonl"
    if not file_path.is_file():
        raise ValueError(f"台账事件文件不存在：{file_path}")
    el = _load_sibling("execution_ledger")
    strict_error = None
    if el is not None and hasattr(el, "read_events"):
        try:
            return el.read_events(path), True, None
        except Exception as exc:  # 旧无链台账等降级为披露，不静默
            strict_error = str(exc)
    events = []
    for number, line in enumerate(file_path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"台账第 {number} 行解析失败：{exc}") from exc
        if isinstance(event, dict):
            events.append(event)
    return events, False, strict_error


def _evidence_entries(item):
    out = []
    for entry in item.get("evidence") or []:
        if isinstance(entry, dict):
            out.append((entry.get("path"), entry.get("sha256")))
        elif isinstance(entry, str):
            out.append((entry, None))
    return out


def _stem(path):
    return Path(str(path)).stem


def _as_list(value):
    """字符串按单条处理，避免被逐字符迭代。"""
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [value.decode("utf-8", "ignore") if isinstance(value, bytes) else value]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _disposition_reason(item):
    for key in REASON_KEYS:
        text = str(item.get(key) or "").strip()
        if text:
            return text
    return ""


def _evidence_valid(entries, gaps, scope, attempt_id=None, record_id=None):
    valid = []
    for path, sha in entries:
        if not path:
            gaps.append({"code": "evidence_path_missing", "scope": scope,
                         "attempt_id": attempt_id, "record_id": record_id,
                         "detail": "证据条目缺少 path"})
            continue
        p = Path(str(path))
        if not p.is_file():
            gaps.append({"code": "evidence_file_missing", "scope": scope,
                         "attempt_id": attempt_id, "record_id": record_id,
                         "path": str(p), "detail": "证据文件不存在"})
            continue
        if sha is not None and _sha256(p) != str(sha):
            gaps.append({"code": "evidence_hash_mismatch", "scope": scope,
                         "attempt_id": attempt_id, "record_id": record_id,
                         "path": str(p), "detail": "证据 sha256 与登记不一致"})
            continue
        valid.append(p)
    return valid


def check_evidence(events, exploration_records, gaps, warnings):
    stem_paths = {}

    def _bind(paths):
        for p in paths:
            stem_paths.setdefault(_stem(p), set()).add(str(p.resolve()))

    for event in events:
        if event.get("kind") != "FINISH":
            continue
        entries = _evidence_entries(event)
        if event.get("status") in {"PASS", "FAIL"} and not entries:
            gaps.append({"code": "executed_without_evidence", "scope": "ledger",
                         "attempt_id": event.get("attempt_id"),
                         "detail": f"status={event.get('status')} 但没有证据"})
        valid = _evidence_valid(entries, gaps, "ledger", attempt_id=event.get("attempt_id"))
        _bind(valid)
    for record in exploration_records:
        rid = record.get("record_id") or record.get("id")
        entries = _evidence_entries(record)
        if record.get("status") in {"PASS", "FAIL", "BLOCKED"} and not entries:
            gaps.append({"code": "exploration_record_without_evidence", "scope": "exploration",
                         "record_id": rid, "detail": "探索记录 PASS/FAIL/BLOCKED 但没有证据"})
        valid = _evidence_valid(entries, gaps, "exploration", record_id=rid)
        _bind(valid)
    for stem, paths in sorted(stem_paths.items()):
        if len(paths) > 1:
            warnings.append({"code": "evidence_stem_collision", "scope": "evidence",
                             "stem": stem,
                             "detail": f"证据名首段对应多个不同文件（覆盖绑定可能串线）：{sorted(paths)}"})
    return set(stem_paths)


def _case_action_tokens(case):
    tokens = set()
    for step in (case or {}).get("steps") or []:
        text = str(step.get("action") or "") if isinstance(step, dict) else str(step)
        for match in re.finditer(r"wjx\s+([A-Za-z0-9][A-Za-z0-9_-]*)(?:\s+([A-Za-z0-9][A-Za-z0-9_-]*))?", text):
            for part in match.groups():
                if part and len(part) >= 2:
                    tokens.add(part.lower())
    return tokens


def check_scope(events, cases, gaps, warnings):
    begins = {e.get("attempt_id"): e for e in events if e.get("kind") == "BEGIN"}
    by_case = {}
    for event in events:
        if event.get("kind") == "FINISH":
            by_case.setdefault(event.get("case_id"), []).append(event)
    for case_id, items in by_case.items():
        if len(items) < 2:
            continue
        first = items[0]
        first_action = _norm(begins.get(first.get("attempt_id"), {}).get("intended_action", ""))
        first_stems = {_stem(p) for p, _ in _evidence_entries(first)}
        for later in items[1:]:
            aid = later.get("attempt_id")
            action = _norm(begins.get(aid, {}).get("intended_action", ""))
            if action == first_action:
                continue
            if any(marker in action for marker in RETEST_MARKERS):
                warnings.append({"code": "retest_attempt_scope_differs", "case_id": case_id,
                                 "attempt_id": aid,
                                 "detail": "后续 attempt 的 intended_action 不同但含复测标记，按复测处理"})
                continue
            later_stems = {_stem(p) for p, _ in _evidence_entries(later)}
            action_tokens = _case_action_tokens(cases.get(case_id))
            evidence_blob = " ".join(s.lower() for s in later_stems)
            in_scope_evidence = any(tok in evidence_blob for tok in action_tokens)
            if in_scope_evidence:
                warnings.append({"code": "case_attempt_scope_differs", "case_id": case_id,
                                 "attempt_id": aid,
                                 "detail": "后续 attempt 的 intended_action 不同，但证据名对应用例设计命令，按同用例复测处理"})
            elif later_stems and first_stems and later_stems.isdisjoint(first_stems):
                gaps.append({
                    "code": "case_scope_overwritten", "scope": "ledger",
                    "case_id": case_id, "attempt_id": aid,
                    "detail": ("同一用例出现不同 intended_action 且证据既不对应本用例设计命令、"
                               "又与首次证据不重叠：计划外场景覆盖既有用例成绩；新增场景应走"
                               "计划变更/独立编号并在 --scope-corrections 登记，或删除该 attempt 的用例归属")})
            else:
                warnings.append({"code": "case_attempt_scope_differs", "case_id": case_id,
                                 "attempt_id": aid,
                                 "detail": "同一用例后续 attempt 的 intended_action 不同，请人工确认是否同一断言范围"})


def _resolve_drift(corrections, scope_gaps):
    """把已登记更正从 scope 缺口里消去，并输出更正记录。"""
    corr = {c.get("attempt_id"): c for c in corrections}
    applied, seen = [], set()
    def _record(aid, entry):
        applied.append({"attempt_id": aid, "case_id": entry.get("case_id"),
                        "to": entry.get("to"), "reason": entry.get("reason", "")})
        seen.add(aid)

    kept = []
    for gap in scope_gaps:
        aid = gap.get("attempt_id")
        if gap.get("code") == "case_scope_overwritten" and aid in corr:
            if aid not in seen:
                _record(aid, corr[aid])
            continue
        kept.append(gap)
    for aid, entry in corr.items():
        if aid not in seen:
            _record(aid, entry)
    return kept, applied


def compute_outcomes(cases, events, excluded=None, reassign=None):
    """逐用例成绩，口径对齐 execution_ledger 汇总。

    - `excluded`：从回归归属剔除的 attempt（无目标可归）；
    - `reassign`：{attempt_id: case_id|None}，scope-corrections 的归属更正；
      `to` 在 cases 内时转入目标用例重算，否则按 excluded 处理；
    - pending（有 BEGIN 无 FINISH）、坏证据、PASS/FAIL 混合（flaky）记 BLOCKED；
    - `cause=product` 的 FAIL 优先记 FAIL（与执行台账汇总一致）。
    """
    excluded = set(excluded or ())
    reassign = reassign or {}
    outcomes = {}
    for case_id in cases:
        relevant = []
        for event in events:
            aid = event.get("attempt_id")
            if aid in reassign:
                if reassign[aid] != case_id:
                    continue
            elif aid in excluded or event.get("case_id") != case_id:
                continue
            relevant.append(event)
        completed = [e for e in relevant if e.get("kind") == "FINISH"]
        done = {e.get("attempt_id") for e in completed}
        pending = [e.get("attempt_id") for e in relevant
                   if e.get("kind") == "BEGIN" and e.get("attempt_id") not in done]
        valid, bad_evidence = [], False
        for event in completed:
            entries = _evidence_entries(event)
            status = event.get("status")
            if entries:
                if _evidence_valid(entries, [], "ledger", attempt_id=event.get("attempt_id")):
                    valid.append(event)
                else:
                    bad_evidence = True
            elif status in {"PASS", "FAIL"}:
                bad_evidence = True
            else:
                valid.append(event)
        attempts = [e for e in valid if e.get("status") in {"PASS", "FAIL"}]
        statuses = {e.get("status") for e in attempts}
        flaky = statuses == {"PASS", "FAIL"}
        product_failure = any(e.get("status") == "FAIL" and e.get("cause") == "product"
                              for e in valid)
        if product_failure:
            status = "FAIL"
        elif pending or bad_evidence or flaky:
            status = "BLOCKED"
        elif any(e.get("status") == "FAIL" for e in attempts):
            status = "FAIL"
        elif completed and completed[-1].get("status") in {"BLOCKED", "SKIPPED"}:
            status = completed[-1].get("status")
        elif attempts:
            status = "PASS"
        else:
            status = "NOT_RUN"
        outcomes[case_id] = {"status": status,
                             "attempt_ids": [e.get("attempt_id") for e in completed]}
    return outcomes


def check_inventory(inventory_rows, columns, events, exploration_records,
                    bound_stems, catalog, gaps, warnings):
    group_col = _pick_col(columns, GROUP_COLS)
    sub_col = _pick_col(columns, SUB_COLS)
    tested_col = _pick_col(columns, TESTED_COLS)
    evidence_col = _pick_col(columns, EVIDENCE_COLS)
    ref_cols = [c for c in columns if c in REF_COLS and c not in (group_col, sub_col, tested_col)]

    pass_fail_cases = {}
    statuses_by_case = {}
    for event in events:
        if event.get("kind") == "FINISH" and event.get("status") in {"PASS", "FAIL", "BLOCKED"}:
            pass_fail_cases.setdefault(event.get("case_id"), []).append(event)
            statuses_by_case.setdefault(event.get("case_id"), set()).add(event.get("status"))
    # 只把"有 BLOCKED 且从未 PASS/FAIL"的用例记为仅阻断——后续 PASS 不得被早期 BLOCKED 永久污染
    blocked_cases = {cid for cid, statuses in statuses_by_case.items()
                     if "BLOCKED" in statuses and not ({"PASS", "FAIL"} & statuses)}
    records_ok = {}
    blocked_records = set()
    for record in exploration_records:
        if record.get("status") in {"PASS", "FAIL", "BLOCKED"}:
            rid = record.get("record_id") or record.get("id")
            entries = _evidence_entries(record)
            if entries and all(Path(str(p)).is_file() for p, _ in entries):
                records_ok[str(rid)] = record
                if record.get("status") == "BLOCKED":
                    blocked_records.add(str(rid))

    rows_by_ref = []
    claimed = []
    for row in inventory_rows:
        group = str(row.get(group_col) or "").strip() if group_col else ""
        sub = str(row.get(sub_col) or "").strip() if sub_col else ""
        if group.startswith("【") or sub.startswith("【"):
            continue  # 汇总/声明行不是命令条目
        token = f"{group} {sub}".strip()
        refs_text = " ".join(str(row.get(c) or "") for c in ref_cols)
        if evidence_col:
            refs_text += " " + str(row.get(evidence_col) or "")
        ev_tokens = {m.group(0) for m in EV_TOKEN_RE.finditer(refs_text)}
        case_tokens = {m.group(0) for m in CASE_TOKEN_RE.finditer(refs_text)}
        record_ids = {rid for rid in records_ok if rid and rid in refs_text}
        bound = False
        if ev_tokens & bound_stems:
            bound = True
        matched_cases = {tok for tok in case_tokens if tok in pass_fail_cases}
        if matched_cases:
            bound = True
            if matched_cases <= blocked_cases:
                warnings.append({"code": "coverage_claim_bound_blocked_case",
                                 "command": token,
                                 "detail": "覆盖盘点绑定的用例仅有 BLOCKED 执行记录（已执行但业务未通过）"})
        if record_ids:
            bound = True
            if record_ids <= blocked_records:
                warnings.append({"code": "coverage_claim_bound_blocked_execution",
                                 "command": token,
                                 "detail": "覆盖盘点绑定的探索记录为 BLOCKED（环境/前置受限），已执行但业务未通过"})
        tested_raw = str(row.get(tested_col) or "").strip().lower() if tested_col else ""
        is_claimed = tested_raw in TRUE_VALUES
        rows_by_ref.append((group, sub, token, is_claimed, bound, row))
        if is_claimed:
            claimed.append(token)
            if not bound:
                reasons = []
                if ev_tokens and not (ev_tokens & bound_stems):
                    reasons.append("证据名未绑定任何台账 FINISH/探索记录（文件名命中不算）")
                if not ev_tokens and not (case_tokens & set(pass_fail_cases)) and not record_ids:
                    reasons.append("无用例/探索记录引用且无证据绑定")
                gaps.append({
                    "code": "coverage_claim_without_ledger_binding",
                    "scope": "inventory", "command": token,
                    "detail": "；".join(reasons) or "声称已测但未绑定执行记录与证据"})
        else:
            if bound and tested_raw in {"受限", "blocked", "阻塞"}:
                warnings.append({"code": "coverage_blocked_with_execution_record",
                                 "command": token,
                                 "detail": "标为受限但已存在执行记录，请核对覆盖盘点口径"})

    if catalog is None:
        return {"rows": len(rows_by_ref), "claimed": len(claimed),
                "http": None, "local_tool_entries": []}
    data = catalog.get("data", catalog) if isinstance(catalog, dict) else catalog
    actions = data.get("actions") if isinstance(data, dict) else data
    if isinstance(actions, dict):
        actions = list(actions.values())
    if not isinstance(actions, list):
        raise ValueError("catalog 缺少 actions 列表")
    http_actions, local_actions = [], []
    for action in actions:
        aid = str(action.get("id") or "").strip()
        if not aid:
            continue
        source = str(action.get("source") or "").strip().lower()
        act_field = str(action.get("action") or "")
        is_http = source == "api" or (source not in {"builtin", "shortcut"}
                                      and not act_field.startswith(("builtin:", "shortcut:")))
        (http_actions if is_http else local_actions).append(aid)
    covered_http = 0
    missing = []
    lookup = {}
    for group, sub, token, is_claimed, bound, _ in rows_by_ref:
        lookup[(group, sub)] = {"token": token, "claimed": is_claimed, "bound": bound}
        lookup.setdefault((token, ""), {"token": token, "claimed": is_claimed, "bound": bound})
    for aid in http_actions:
        if "." in aid:
            prefix, sub = aid.split(".", 1)
        else:
            prefix, sub = aid, ""
        entry = lookup.get((prefix, sub)) or lookup.get((aid, ""))
        if entry is None:
            missing.append(aid)
            gaps.append({"code": "catalog_http_action_missing_from_inventory",
                         "scope": "inventory", "action": aid,
                         "detail": "catalog 中的 HTTP action 未出现在覆盖盘点表"})
        elif not entry["claimed"]:
            gaps.append({"code": "catalog_http_action_not_claimed",
                         "scope": "inventory", "action": aid, "command": entry["token"],
                         "detail": "HTTP action 在盘点表中未标为已测"})
        elif entry["bound"]:
            covered_http += 1
    for aid in local_actions:
        if "." in aid:
            prefix, sub = aid.split(".", 1)
        else:
            prefix, sub = aid, ""
        row = lookup.get((prefix, sub)) or lookup.get((aid, ""))
        if row and row["claimed"]:
            warnings.append({"code": "local_tool_not_http_coverage", "action": aid,
                             "detail": "builtin/shortcut 本地工具或快捷条目，不计入 HTTP 接口覆盖"})
    return {"rows": len(rows_by_ref), "claimed": len(claimed),
            "http_total": len(http_actions), "http_covered": covered_http,
            "http_missing": sorted(missing),
            "local_tool_entries": sorted(local_actions)}


def _phrase_cited_without_disclosure(text_norm, phrase_norm):
    start = 0
    while True:
        idx = text_norm.find(phrase_norm, start)
        if idx < 0:
            return False
        window = text_norm[max(0, idx - 160): idx + len(phrase_norm) + 140]
        if not any(marker in window for marker in DISCLOSURE_MARKERS):
            return True
        start = idx + len(phrase_norm)


def check_retractions(retractions, issue_rows, issue_columns, report_texts, gaps, warnings):
    if not retractions:
        return
    id_col = _pick_col(issue_columns, ISSUE_ID_COLS) if issue_columns else None
    issue_ids = {str(r.get(id_col) or "").strip() for r in issue_rows} if id_col else set()
    for item in retractions:
        if not isinstance(item, dict):
            warnings.append({"code": "retraction_entry_invalid",
                             "detail": f"撤回条目不是对象，已跳过：{str(item)[:60]}"})
            continue
        rid = item.get("id") or item.get("source") or "?"
        phrases = [str(p) for p in _as_list(item.get("retracted_criteria")) if str(p).strip()]
        # 先配对再过滤空归一化，避免 phrases 与 norm_phrases 长度不一致导致 zip 错位
        phrase_pairs = [(raw, _norm(raw)) for raw in phrases]
        phrase_pairs = [(raw, norm) for raw, norm in phrase_pairs if norm]
        target_ids = {str(x).strip() for x in _as_list(item.get("finding_ids")) if str(x).strip()}
        for target in target_ids:
            if id_col and target not in issue_ids:
                warnings.append({"code": "retraction_target_missing", "retraction": rid,
                                 "target": target,
                                 "detail": "撤回登记指向的问题编号不存在于问题表（可能已合并/排除）"})
        for row in issue_rows:
            row_id = str(row.get(id_col) or "").strip() if id_col else ""
            if target_ids and row_id not in target_ids:
                continue
            row_text = _norm(" ".join(str(v) for v in row.values()))
            for raw, phrase in phrase_pairs:
                if _phrase_cited_without_disclosure(row_text, phrase):
                    gaps.append({"code": "stale_retracted_criterion_cited",
                                 "scope": "issue_table", "finding_id": row_id,
                                 "retraction": rid, "phrase": raw[:80],
                                 "detail": "问题表仍引用已撤回判据"})
        for label, text in report_texts:
            text_norm = _norm(_strip_html(text))
            for raw, phrase in phrase_pairs:
                if _phrase_cited_without_disclosure(text_norm, phrase):
                    gaps.append({"code": "stale_retracted_criterion_cited",
                                 "scope": label, "retraction": rid, "phrase": raw[:80],
                                 "detail": f"{label} 仍引用已撤回判据（未见撤回/修正披露标记）"})


def check_dispositions(review_rows, review_columns, dispositions, issue_rows,
                       issue_columns, gaps, warnings):
    if not review_rows:
        return
    id_col = review_columns[0] if review_columns else None
    source_ids = [str(r.get(id_col) or "").strip() for r in review_rows if str(r.get(id_col) or "").strip()]
    issue_id_col = _pick_col(issue_columns, ISSUE_ID_COLS) if issue_columns else None
    issue_ids = {str(r.get(issue_id_col) or "").strip() for r in issue_rows} if issue_id_col else set()
    disp_map = {}
    seen_sources = set()
    for entry in dispositions:
        if not isinstance(entry, dict):
            gaps.append({"code": "disposition_invalid", "scope": "dispositions",
                         "detail": f"去向条目不是对象：{str(entry)[:60]}"})
            continue
        source = str(entry.get("source_id") or entry.get("source") or "").strip()
        disposition = str(entry.get("disposition") or "").strip()
        target = str(entry.get("target") or "").strip()
        if not source:
            gaps.append({"code": "disposition_invalid", "scope": "dispositions",
                         "detail": "去向条目缺少 source_id/source"})
            continue
        if source in seen_sources:
            warnings.append({"code": "disposition_duplicate_source",
                             "source_id": source,
                             "detail": "同一来源登记多条去向，按最后一条为准"})
        seen_sources.add(source)
        disp_map[source] = entry
        if disposition not in DISPOSITION_VALUES:
            gaps.append({"code": "disposition_invalid", "scope": "dispositions",
                         "source_id": source, "disposition": disposition,
                         "detail": "去向值须为 展示/合并/排除 之一，缺失或非法视为未登记去向"})
            continue
        if disposition in {"展示", "合并"}:
            if not target:
                gaps.append({"code": "disposition_target_missing", "scope": "dispositions",
                             "source_id": source,
                             "detail": f"去向={disposition} 但未给目标问题编号"})
            elif issue_ids and target not in issue_ids:
                gaps.append({"code": "disposition_target_missing", "scope": "dispositions",
                             "source_id": source, "target": target,
                             "detail": f"去向={disposition} 的目标编号不在问题表中"})
        elif disposition == "排除" and not _disposition_reason(entry):
            gaps.append({"code": "disposition_reason_missing", "scope": "dispositions",
                         "source_id": source,
                         "detail": "去向=排除 但未写理由（reason/note）"})
        if source not in source_ids:
            warnings.append({"code": "disposition_source_not_in_review_log",
                             "source_id": source,
                             "detail": "去向映射的来源编号不在复核台账中"})
    for source in source_ids:
        if source not in disp_map:
            gaps.append({"code": "finding_without_disposition", "scope": "review_log",
                         "source_id": source,
                         "detail": "原始发现未在去向映射登记展示/合并/排除"})


def reconcile(args):
    cases = _load_cases(args.cases)
    events, chain_verified, strict_error = _load_events(args.ledger)
    exploration_records = (_load_jsonl(args.exploration_records, "exploration-records")
                           if args.exploration_records else [])

    corr_data = _load_json(args.scope_corrections, "scope-corrections") if args.scope_corrections else None
    if isinstance(corr_data, dict):
        raw_corrections = corr_data.get("corrections") or []
        if not isinstance(raw_corrections, list):
            raise ValueError("scope-corrections.corrections 须为数组")
        corrections = raw_corrections
    elif isinstance(corr_data, list):
        corrections = corr_data
    else:
        corrections = []
    if args.scope_corrections and not all(isinstance(c, dict) and c.get("attempt_id") for c in corrections):
        raise ValueError("scope-corrections 每条须含 attempt_id")
    corr_ids = {c.get("attempt_id") for c in corrections}
    # `to` 若为 cases 内另一用例则归属转入该用例重算；否则视为移出回归（独立探索/新用例）
    reassign = {c.get("attempt_id"): (c.get("to") if c.get("to") in cases else None)
                for c in corrections}
    known_attempts = {e.get("attempt_id") for e in events}
    missing_corr = sorted(corr_ids - known_attempts)

    gaps, warnings = [], []
    if not chain_verified:
        gaps.append({"code": "ledger_chain_unverified", "scope": "ledger",
                     "detail": (f"台账事件链未验通过/无链：{strict_error or '无 digest 链'}；"
                                "链不可信时对账结论不得作为通过依据")})

    bound_stems = check_evidence(events, exploration_records, gaps, warnings)
    scope_gaps = []
    scope_warnings = []
    check_scope(events, cases, scope_gaps, scope_warnings)
    kept_scope_gaps, applied_corr = _resolve_drift(corrections, scope_gaps)
    gaps.extend(kept_scope_gaps)
    warnings.extend(scope_warnings)
    for cid in missing_corr:
        warnings.append({"code": "scope_correction_attempt_missing", "attempt_id": cid,
                         "detail": "更正登记的 attempt 不在台账中"})

    raw_outcomes = compute_outcomes(cases, events, set(), {})
    corrected_outcomes = compute_outcomes(cases, events, set(), reassign)
    raw_counts = dict(Counter(o["status"] for o in raw_outcomes.values()))
    corrected_counts = dict(Counter(o["status"] for o in corrected_outcomes.values()))

    catalog = _load_json(args.catalog, "catalog") if args.catalog else None
    coverage = {"rows": 0, "claimed": 0, "http": None, "local_tool_entries": []}
    if args.inventory:
        inventory_rows, inventory_columns = _read_csv(args.inventory, "inventory")
        coverage = check_inventory(inventory_rows, inventory_columns, events,
                                   exploration_records, bound_stems, catalog, gaps, warnings)

    issue_rows, issue_columns = [], []
    if args.issue_table:
        issue_rows, issue_columns = _read_csv(args.issue_table, "issue-table")

    report_texts = []
    if args.report_html:
        p = Path(args.report_html)
        if not p.is_file():
            raise ValueError(f"report-html 不存在：{args.report_html}")
        report_texts.append(("report_html", p.read_text(encoding="utf-8", errors="ignore")))
    if args.restricted:
        p = Path(args.restricted)
        if not p.is_file():
            raise ValueError(f"restricted 不存在：{args.restricted}")
        report_texts.append(("restricted", p.read_text(encoding="utf-8", errors="ignore")))

    retr_data = _load_json(args.retractions, "retractions") if args.retractions else None
    if isinstance(retr_data, dict):
        retractions = _as_list(retr_data.get("retractions"))
    else:
        retractions = _as_list(retr_data)
    if retractions:
        check_retractions(retractions, issue_rows, issue_columns, report_texts, gaps, warnings)

    if args.review_log:
        review_rows, review_columns = _read_csv(args.review_log, "review-log")
        disp_data = _load_json(args.dispositions, "dispositions") if args.dispositions else {"dispositions": []}
        dispositions = (_as_list(disp_data.get("dispositions"))
                        if isinstance(disp_data, dict) else _as_list(disp_data))
        check_dispositions(review_rows, review_columns, dispositions, issue_rows,
                           issue_columns, gaps, warnings)
    if args.dispositions and not args.review_log:
        warnings.append({"code": "dispositions_without_review_log",
                         "detail": "提供了去向映射但未提供复核记录，去向校验未执行"})
    if args.catalog and not args.inventory:
        warnings.append({"code": "catalog_without_inventory",
                         "detail": "提供了 catalog 但未提供覆盖盘点，HTTP action 覆盖未核对"})

    checks = {
        "evidence": True,
        "scope": True,
        "inventory": bool(args.inventory),
        "catalog": bool(args.catalog and args.inventory),
        "issue_table": bool(args.issue_table),
        "report_html": bool(args.report_html),
        "restricted": bool(args.restricted),
        "retractions": bool(args.retractions),
        "dispositions": bool(args.review_log),
    }
    not_checked = sorted(name for name, ok in checks.items() if not ok)

    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "inputs": {
            "ledger": str(Path(args.ledger).resolve()),
            "cases": str(Path(args.cases).resolve()),
            "issue_table": str(Path(args.issue_table).resolve()) if args.issue_table else None,
            "inventory": str(Path(args.inventory).resolve()) if args.inventory else None,
            "catalog": str(Path(args.catalog).resolve()) if args.catalog else None,
            "retractions": str(Path(args.retractions).resolve()) if args.retractions else None,
            "review_log": str(Path(args.review_log).resolve()) if args.review_log else None,
            "exploration_records": str(Path(args.exploration_records).resolve()) if args.exploration_records else None,
        },
        "chain_verified": chain_verified,
        "checks": checks,
        "not_checked": not_checked,
        "planned_cases": len(cases),
        "regression": {
            "reported": {"counts": raw_counts, "outcomes": raw_outcomes},
            "corrected": {"counts": corrected_counts, "outcomes": corrected_outcomes},
            "scope_corrections": applied_corr,
        },
        "coverage": coverage,
        "counts": {"gaps": len(gaps), "warnings": len(warnings)},
        "gaps": gaps,
        "warnings": warnings,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="交付前对账：用例 × 证据 × 问题表（只读检查）")
    parser.add_argument("--ledger", required=True, help="台账工作区目录或 events.jsonl")
    parser.add_argument("--cases", required=True, help="cases JSON")
    parser.add_argument("--issue-table", help="问题审核筛选表 CSV")
    parser.add_argument("--report-html", help="交付报告 HTML")
    parser.add_argument("--restricted", help="受限项清单 CSV")
    parser.add_argument("--inventory", help="命令覆盖盘点 CSV")
    parser.add_argument("--catalog", help="schema/catalog 输出 JSON（核对 HTTP action 覆盖）")
    parser.add_argument("--review-log", help="复核记录 CSV（要求每条有去向）")
    parser.add_argument("--dispositions", help="发现去向映射 JSON")
    parser.add_argument("--retractions", help="撤回判据登记 JSON")
    parser.add_argument("--scope-corrections", help="用例归属更正 JSON")
    parser.add_argument("--exploration-records", help="独立探索记录 JSONL")
    parser.add_argument("--out", help="对账结果 JSON 落盘路径")
    parser.add_argument("--enforce", action="store_true", help="存在 gaps 时退出码 1")
    args = parser.parse_args(argv)
    try:
        result = reconcile(args)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": {"type": "INPUT_ERROR", "message": str(exc)}},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)
    if args.out:
        summary = {"gaps": result["counts"]["gaps"], "warnings": result["counts"]["warnings"],
                   "gaps_by_code": dict(Counter(g["code"] for g in result["gaps"])),
                   "warnings_by_code": dict(Counter(w["code"] for w in result["warnings"])),
                   "not_checked": result["not_checked"],
                   "regression_reported": result["regression"]["reported"]["counts"],
                   "regression_corrected": result["regression"]["corrected"]["counts"],
                   "out": str(Path(args.out).resolve())}
        print(json.dumps(summary, ensure_ascii=False))
    return 1 if args.enforce and result["gaps"] else 0


if __name__ == "__main__":
    sys.exit(main())
