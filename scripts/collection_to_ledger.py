#!/usr/bin/env python3
"""把动作级采集记录机械适配为正式事件流台账（BEGIN/FINISH 哈希链 + ledger-summary）。

存在目的：采集阶段产出 `collection-records.jsonl`，交付门面与 `delivery_reconcile` 只认
`execution_ledger.py` 的 `events.jsonl`；两条记录体系不连通时，交付清单必然报缺台账、
缺统计、执行结果 CSV 无法绑定，人工补救只能手写事件流（等于造假）。

适配原则（只转换、不补造）：
- 输入仅为已存在的采集记录，逐条按 `attempt_id = record.id`、`case_id = record.tc_ref`
  写入 BEGIN/FINISH；`collection_state=not_run` 的记录不写任何事件（在摘要里如实保留
  NOT_RUN 结果），不得写成 PASS；`collected` 但缺少证据或观察的记录直接报错。
- 判定状态只从外部既有结论读取，不由本脚本推断：读取 `hypothesis_outcome`
  （`held→PASS` / `broken→FAIL` / `blocked→BLOCKED`）。没有结论的 collected 记录
  记为 BLOCKED（cause=unknown）并登记缺口 `outcome_missing`，绝不计 PASS。
- 多断言通过须在 --outcomes 同 id 条目的 assertions 中逐项给出 check、actual 文本和
  matched=true；缺失、重复或冲突按 BLOCKED 处理。单断言可沿用结果级映射。
  evidence_grade 取采集和结果中较弱的等级，不补造 E1。
- 所有证据路径按工作区解析为绝对路径，文件必须存在；事件写入沿用 execution_ledger
  的校验与哈希链（initialize/begin/finish），不手写 digest。

用法：
    python scripts/collection_to_ledger.py --workspace <任务目录> \\
        --cases <cases.json> --context <context.json> \\
        [--records <collection-records.jsonl>] [--outcomes <攻击台账.jsonl>] \\
        [--out <runs/ROUND-1>] [--summary-out <ledger-summary.json>] \\
        [--round-id ROUND-1] [--force] [--out-report adapter-report.json]

退出码：0=完成；2=输入/校验错误（不落半成品）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import execution_ledger as el  # noqa: E402

STATE_TO_OUTCOME = {
    "held": "PASS",
    "broken": "FAIL",
    "blocked": "BLOCKED",
}
OBSERVED_TEXT_LIMIT = 600
OUTCOME_PRIORITY = {"PASS": 0, "FAIL": 1, "BLOCKED": 2}


def _load_json(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label}不存在：{p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}不是合法 JSON：{p} ({exc})") from exc


def _load_records(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label}不存在：{p}")
    text = p.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise ValueError(f"{label}为空：{p}")
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError(f"{label}须为 JSON 数组或 JSONL")
        return data
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label} 第 {number} 行不是合法 JSON：{exc}") from exc
    return rows


def _outcomes_from_attack(path):
    """读取攻击台账里的 hypothesis_outcome；兼容 JSON 数组与 JSONL。"""
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        return {}
    text = p.read_text(encoding="utf-8-sig").strip()
    if not text:
        return {}
    try:
        data = json.loads(text) if text.startswith("[") else [
            json.loads(line) for line in text.splitlines() if line.strip()]
    except json.JSONDecodeError:
        return {}
    out = {}
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("id") and item.get("hypothesis_outcome"):
            out[str(item["id"])] = str(item["hypothesis_outcome"]).strip().lower()
    return out


def _attack_record_map(path):
    """同源读取攻击台账中的 ATTACK_FIELDS，供 finish(attack=...) 保留路径/判据声明。"""
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        return {}
    text = p.read_text(encoding="utf-8-sig").strip()
    if not text:
        return {}
    try:
        data = json.loads(text) if text.startswith("[") else [
            json.loads(line) for line in text.splitlines() if line.strip()]
    except json.JSONDecodeError:
        return {}
    out = {}
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("id"):
            out[str(item["id"])] = item
    return out


def _evidence_paths(workspace, record):
    root = Path(workspace).resolve()
    raw = record.get("evidence_paths") or []
    if not isinstance(raw, list):
        raise ValueError(f"{record.get('id')}: evidence_paths 须为数组")
    resolved = []
    for value in raw:
        text = str(value or "").strip()
        if not text:
            continue
        path = Path(text)
        if not path.is_absolute():
            path = root / path
        resolved.append(str(path.resolve()))
    return resolved


def _observed_text(record):
    observed = record.get("observed")
    if isinstance(observed, dict):
        parts = []
        for key, value in observed.items():
            if value in (None, "", [], {}):
                continue
            parts.append(f"{key}={json.dumps(value, ensure_ascii=False)}")
        text = "；".join(parts)
    else:
        text = str(observed or "")
    return text[:OBSERVED_TEXT_LIMIT] or "（采集记录未提供观察原文）"


def _case_intended_action(case, record):
    """同一用例的多次观察共用用例标题作为 intended_action。

    采集记录是同一用例下的多次观察（每条一个 attempt），逐条写各自动作会让
    delivery_reconcile 把它们误判为「计划外场景覆盖既有用例成绩」；具体动作序列
    已在 actual 文本里保留，这里保持用例级动作稳定。
    """
    title = str(case.get("title") or "").strip()
    if title:
        return title[:300]
    sequence = record.get("action_sequence") or []
    bits = []
    for step in sequence if isinstance(sequence, list) else []:
        if isinstance(step, dict):
            action = str(step.get("action") or "").strip()
            if action:
                bits.append(action)
    return " ".join(bits)[:300] or f"采集记录 {record.get('id')}"


def _assertions_for(case, status, actual):
    """适配层断言级结果只能是结果级映射：PASS 全 matched，FAIL 全不 matched。

    不猜哪一条断言失败——具体动作序列与原始观察在 actual 文本中保留，适配报告
    逐条披露 assertion_mapping=outcome_level。
    """
    checks = [str(item.get("check") or "").strip()
              for item in (case.get("assertions") or []) if isinstance(item, dict)]
    checks = [check for check in checks if check]
    matched = status == "PASS"
    return [{"check": check, "actual": actual, "matched": matched}
            for check in checks]


def _validate_records(records, workspace):
    """采集记录入口校验：collected 必须真有观察与证据；不允许未采集冒充已采集。"""
    problems = []
    seen = set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            problems.append(f"#{index}: 记录不是对象")
            continue
        ident = str(record.get("id") or "").strip()
        if not ident:
            problems.append(f"#{index}: 缺少 id")
            continue
        if ident in seen:
            problems.append(f"{ident}: id 在采集记录中重复")
        seen.add(ident)
        state = str(record.get("collection_state") or "").strip()
        if state not in {"collected", "blocked", "not_run", "skipped", "partial"}:
            problems.append(f"{ident}: collection_state 非法或缺失（{state or '空'}）")
            continue
        if not str(record.get("tc_ref") or "").strip():
            problems.append(f"{ident}: 缺少 tc_ref（无法挂到用例）")
        if state == "collected":
            observed = record.get("observed")
            if not observed or (isinstance(observed, dict) and not any(
                    value not in (None, "", [], {}) for value in observed.values())):
                problems.append(f"{ident}: collected 但没有 observed 观察内容")
            try:
                paths = _evidence_paths(workspace, record)
            except ValueError as exc:
                problems.append(str(exc))
                continue
            if not paths:
                problems.append(f"{ident}: collected 但没有 evidence_paths")
            for path in paths:
                if not Path(path).is_file():
                    problems.append(f"{ident}: 证据文件不存在 {path}")
    if problems:
        raise ValueError("采集记录结构校验失败（不落台账）：" + "；".join(problems[:8])
                         + (f" 等 {len(problems)} 项" if len(problems) > 8 else ""))
    return records


def adapt(workspace, cases_path, records_path, context_path, outcomes_path=None,
          out_dir=None, summary_out=None, round_id="ROUND-1", force=False,
          findings_path=None, attack_coverage_path=None, phase_state_path=None,
          exec_csv_out=None):
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise ValueError(f"工作区不存在：{workspace}")
    design = _load_json(cases_path, "用例设计")
    context = _load_json(context_path, "执行上下文")
    records = _load_records(records_path, "采集记录")
    _validate_records(records, workspace)
    cases_by_id = {}
    for case in design.get("testcases") or []:
        if isinstance(case, dict) and case.get("id"):
            cases_by_id[str(case["id"])] = case
    if not cases_by_id:
        raise ValueError("用例设计缺少 testcases")
    outcomes = _outcomes_from_attack(outcomes_path)
    attack_map = _attack_record_map(outcomes_path)
    findings = []
    if findings_path and Path(findings_path).is_file():
        findings = _load_records(findings_path, "裁决条目")

    out = Path(out_dir) if out_dir else workspace / "runs" / round_id
    out = out.resolve()
    resuming = out.exists()
    if resuming and not force:
        raise ValueError(f"台账工作区已存在：{out}（确认重建请加 --force）")
    if resuming and force:
        # 恢复语义为只追加：已有合法台账绝不 rmtree 改写历史。只有空目录才当作新建；
        # 非空目录缺基线/链损坏直接拒绝，由人工核对后另建新轮次。
        if not any(out.iterdir()):
            resuming = False
            out.rmdir()
        elif not (out / "baseline.json").is_file() or not (out / "events.jsonl").is_file():
            raise ValueError(f"台账目录非空但缺少基线或事件文件，拒绝覆盖 {out}")
        else:
            _, _, _, same = el._compatible(str(out), design, context)
            if not same:
                raise ValueError("已有台账与当前 design/context 不兼容：只追加恢复，禁止覆盖旧轮次")
            el.read_events(str(out))
    out.parent.mkdir(parents=True, exist_ok=True)

    # 先做全量规划与校验，再落盘（失败不留半成品）
    prepared = []
    skipped_not_run = []
    pairs_dropped = []
    for record in records:
        ident = str(record.get("id") or "").strip()
        case_id = str(record.get("tc_ref") or "").strip()
        state = str(record.get("collection_state") or "").strip()
        if state == "not_run":
            note = record.get("observed", {})
            if isinstance(note, dict):
                note = note.get("note") or "not_run"
            skipped_not_run.append({"id": ident, "case_id": case_id, "reason": str(note)})
            continue
        if case_id not in cases_by_id:
            raise ValueError(f"{ident}: tc_ref {case_id} 不在用例设计内")
        attack_row = attack_map.get(ident, {})
        outcome = outcomes.get(ident)
        gap = None
        if state != "collected":
            status = "BLOCKED"
            cause = "environment"
            gap = f"collection_state={state}，无执行结论按阻塞记账"
        elif outcome == "held":
            status, cause = "PASS", "none"
        elif outcome == "broken":
            status = "FAIL"
            bug_ids = sorted({str(f.get("id") or "").strip() for f in findings
                              if isinstance(f, dict)
                              and f.get("classification") == "product_defect"
                              and str(f.get("tc_ref") or "").strip() == case_id
                              and str(f.get("id") or "").strip()})
            cause = "product" if bug_ids else "unknown"
            gap = None if bug_ids else "FAIL 未关联产品缺陷，cause 记 unknown"
        elif outcome == "blocked":
            status, cause = "BLOCKED", "environment"
        elif outcome:
            raise ValueError(f"{ident}: 未知 hypothesis_outcome={outcome}（合法 held/broken/blocked）")
        else:
            status, cause = "BLOCKED", "unknown"
            gap = "collected 但无 hypothesis_outcome：不得计 PASS，按阻塞记账"
        evidence = _evidence_paths(workspace, record)
        actual = _observed_text(record)
        grades = [row.get("evidence_grade") for row in (record, attack_row)
                  if row.get("evidence_grade") is not None]
        if any(g not in ("E1", "E2", "E3") for g in grades):
            raise ValueError(f"{ident}: evidence_grade 须为 E1/E2/E3")
        grade = max(grades, default=None)
        checks = cases_by_id[case_id].get("assertions") or []
        details = attack_row.get("assertions")
        if status == "PASS" and grade in ("E2", "E3"):
            status, cause, gap = "BLOCKED", "unknown", f"{grade} 不能代替 E1"
        if status == "PASS" and (len(checks) > 1 or details is not None):
            expected = [c["check"] for c in checks]
            if not (isinstance(details, list) and len(details) == len(expected)
                    and all(isinstance(d, dict) and d.get("matched") is True
                            and isinstance(d.get("actual"), str) and d["actual"].strip()
                            and d.get("check") in expected for d in details)
                    and len({d["check"] for d in details}) == len(expected)):
                status, cause, gap = "BLOCKED", "unknown", "缺完整且逐项匹配的断言结果"
        assertions = (details if status == "PASS" and details else
                      _assertions_for(cases_by_id[case_id], status, actual))
        # attack 字段必须成对带 hypothesis + hypothesis_outcome（台账 finish 校验），
        # 来源台账只给了结果没给预测文本时，只保留不需要成对的声明字段并披露。
        attack = {k: attack_row[k] for k in el.ATTACK_FIELDS if k in attack_row}
        if "hypothesis_outcome" in attack and not attack.get("hypothesis"):
            attack.pop("hypothesis_outcome", None)
            pairs_dropped.append(ident)
        if "hypothesis" in attack and not attack.get("hypothesis_outcome"):
            attack.pop("hypothesis", None)
        prepared.append({
            "record": record, "id": ident, "case_id": case_id, "status": status,
            "cause": cause, "gap": gap, "evidence": evidence, "actual": actual,
            "assertions": assertions, "attack": attack, "grade": grade,
            "mapping": "per_check" if assertions is details else "outcome_level",
            "bug_ids": bug_ids if status == "FAIL" else [],
            "intended_action": _case_intended_action(cases_by_id[case_id], record),
        })

    if resuming:
        # 幂等恢复：已 BEGIN+FINISH 的记录跳过（不重放、不改事件）；半途仅 BEGIN 的补 FINISH。
        existing = el.read_events(str(out))
        finished = {(e["attempt_id"]) for e in existing if e["kind"] == "FINISH"}
    else:
        el.initialize(str(out), design, context, round_id, [])
        finished = set()
    skipped_already = []
    for item in prepared:
        if item["id"] in finished:
            skipped_already.append(item["id"])
            continue
        if not any(e["kind"] == "BEGIN" and e["attempt_id"] == item["id"]
               for e in el.read_events(str(out))):
            el.begin(str(out), design, context, item["id"], item["case_id"], item["intended_action"])
        payload = {
            "attempt_id": item["id"],
            "status": item["status"],
            "actual": item["actual"],
            "evidence_paths": item["evidence"],
            "assertions": item["assertions"],
            "cause": item["cause"],
            "bug_ids": item["bug_ids"],
            "cleanup": "采集阶段未创建需清理的数据，或已在采集记录注明" if item["status"] != "PASS"
                       else "按采集记录既有状态，无额外清理动作",
        }
        if item["grade"] is not None:
            payload["evidence_grade"] = item["grade"]
        if item["attack"]:
            payload["attack"] = item["attack"]
        try:
            el.finish(str(out), design, context, **payload)
        except Exception as exc:
            raise ValueError(f"{item['id']}: 写入 FINISH 失败：{exc}") from exc

    # 重新验链，确保落盘事件链完好
    events = el.read_events(str(out))
    phase_state = _load_json(phase_state_path, "阶段状态") if phase_state_path else None
    attack_coverage = _load_json(attack_coverage_path, "攻击覆盖结论") if attack_coverage_path else None
    summary = el.summarize(
        str(out), design, context,
        phase_state=phase_state, attack_coverage=attack_coverage)
    summary_path = Path(summary_out) if summary_out else workspace / "ledger-summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    if summary_path.exists() and not force:
        raise ValueError(f"摘要已存在：{summary_path}（确认覆盖请加 --force）")
    tmp = summary_path.with_suffix(summary_path.suffix + ".tmp")
    tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(summary_path)

    report = {
        "schema": "collection-to-ledger/1",
        "workspace": str(workspace),
        "ledger_dir": str(out),
        "summary": str(summary_path),
        "round_id": summary.get("round_id"),
        "events": len(events),
        "records_total": len(records),
        "converted": len(prepared) - len(skipped_already),
        "already_converted_skipped": sorted(skipped_already),
        "resumed": bool(resuming),
        "replayed": 0,
        "not_run_skipped": skipped_not_run,
        "assertion_mapping": ("mixed" if len({i["mapping"] for i in prepared}) > 1 else
                              prepared[0]["mapping"] if prepared else "outcome_level"),
        "gaps": [{"id": item["id"], "gap": item["gap"]} for item in prepared if item["gap"]],
        "attack_pairs_dropped": sorted(set(pairs_dropped)),
        "segments": [
            {"id": item["id"], "case_id": item["case_id"], "status": item["status"],
             "cause": item["cause"], "bug_ids": item["bug_ids"],
             "assertion_count": len(item["assertions"]), "assertion_mapping": item["mapping"],
             "evidence_grade": item["grade"],
             "derived_from": "collection-records"}
            for item in prepared
        ],
    }
    return report, summary


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", required=True, help="任务工作区（含采集记录与证据）")
    parser.add_argument("--cases", required=True, help="用例设计 JSON（case_data schema 1.0）")
    parser.add_argument("--context", required=True, help="执行上下文 JSON（execution_ledger.context）")
    parser.add_argument("--records", help="采集记录 JSONL/JSON 数组；缺省按工作区 collection.jsonl 或 collection-records.jsonl")
    parser.add_argument("--outcomes", help="含 hypothesis_outcome 的攻击台账 JSONL；缺省工作区 execution-ledger.jsonl")
    parser.add_argument("--findings", help="裁决条目 JSONL；缺省工作区 findings.jsonl（用于 FAIL 关联缺陷）")
    parser.add_argument("--out", help="台账工作区目录；缺省 <workspace>/runs/<round-id>")
    parser.add_argument("--summary-out", help="ledger-summary.json 输出路径；缺省 <workspace>/ledger-summary.json")
    parser.add_argument("--round-id", default="ROUND-1")
    parser.add_argument("--attack-coverage", help="可选：同轮攻击覆盖结论输出")
    parser.add_argument("--phase-state", help="可选：同轮 phase-state.json")
    parser.add_argument("--out-report", help="适配报告输出路径（可选）")
    parser.add_argument("--force", action="store_true", help="允许覆盖已有台账目录/摘要")
    args = parser.parse_args(argv)
    ws = Path(args.workspace).resolve()
    records = args.records
    if not records:
        for candidate in ("collection.jsonl", "collection-records.jsonl"):
            if (ws / candidate).is_file():
                records = str(ws / candidate)
                break
    if not records:
        print("采集记录不存在（collection.jsonl / collection-records.jsonl）", file=sys.stderr)
        return 2
    outcomes = args.outcomes
    if outcomes is None and (ws / "execution-ledger.jsonl").is_file():
        outcomes = str(ws / "execution-ledger.jsonl")
    findings = args.findings
    if findings is None and (ws / "findings.jsonl").is_file():
        findings = str(ws / "findings.jsonl")
    try:
        report, summary = adapt(
            ws, args.cases, records, args.context, outcomes_path=outcomes,
            out_dir=args.out, summary_out=args.summary_out, round_id=args.round_id,
            force=args.force, findings_path=findings,
            attack_coverage_path=args.attack_coverage, phase_state_path=args.phase_state,
            )
    except (ValueError, OSError) as exc:
        print(f"采集记录适配失败：{exc}", file=sys.stderr)
        return 2
    if args.out_report:
        Path(args.out_report).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"events": report["events"], "converted": report["converted"],
                      "not_run_skipped": len(report["not_run_skipped"]),
                      "counts": summary.get("counts"),
                      "verdict_ceiling": summary.get("verdict_ceiling"),
                      "gaps": report["gaps"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
