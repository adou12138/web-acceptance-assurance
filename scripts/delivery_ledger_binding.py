#!/usr/bin/env python3
"""交付-台账绑定检查（v1.56 S10，不产生新检出）。

背景：M9 审核指出"文件存在 + design_hash 一致"判台账有效可以被空台账绕过——
建一个台账然后照旧手写交付物，存在性检查毫无判别力。真正的绑定判据是集合
包含关系：交付 CSV 的每条执行记录必须能在台账 events.jsonl 里找到对应 FINISH。

只读检查，不改任何文件；--enforce 时缺失或交付/台账状态不一致则退出码 1
（供收尾脚本门禁）。

用法：
    python scripts/delivery_ledger_binding.py --delivery <执行结果.csv> \
        --ledger <workspace 或 events.jsonl> [--enforce] [--out <report.json>]

交付 CSV 的用例 ID 列按序识别：用例ID / 用例编号 / case_id / id
（TAPD 导出的用例表列名是"用例编号"，执行状态列名是"执行结果"——
真实批次直接喂导出表也会命中，不必先手工改列名）。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ID_COLUMNS = ("用例ID", "用例编号", "case_id", "view", "id")
STATUS_COLUMNS = ("执行状态", "执行结果", "状态", "status", "verdict")
# 逐条观察式执行表：每行对应一次执行尝试（attempt），列 id/status 同时出现时
# 优先按 attempt 级绑定：每个非 NOT_RUN 的 attempt 都必须有同 attempt_id 的 FINISH。
ATTEMPT_ID_COLUMNS = ("attempt_id", "记录ID", "record_id")
ATTEMPT_STATUS_COLUMNS = ("status", "执行状态")
NOT_RUN_STATUSES = {"NOT_RUN", "未执行", "未运行"}
STATUS_ALIASES = {"通过": "PASS", "成功": "PASS", "失败": "FAIL",
                  "阻塞": "BLOCKED", "已阻塞": "BLOCKED",
                  "跳过": "SKIPPED", "已跳过": "SKIPPED",
                  "未执行": "NOT_RUN", "未运行": "NOT_RUN"}


def _normalize_status(value):
    text = str(value or "").strip().upper()
    return STATUS_ALIASES.get(text, text) or None


def _delivered_ids(csv_path):
    rows, error = _delivered_rows(csv_path)
    if error:
        return [], error
    return [row["case_id"] for row in rows], None


def _delivered_rows(csv_path):
    with open(csv_path, encoding="utf-8-sig", newline="") as fh:
        raw_rows = list(csv.DictReader(fh))
    if not raw_rows:
        return [], "empty"
    columns = list(raw_rows[0].keys())
    id_col = next((c for c in ID_COLUMNS if c in columns), None)
    if id_col is None:
        return [], f"no_id_column（现有列：{columns[:8]}）"
    status_col = next((c for c in STATUS_COLUMNS if c in columns), None)
    # 同时存在用例列与记录/尝试列（如 view/用例ID + id/attempt_id）时，若 id 列与用例列
    # 不同名且呈记录形态，按 attempt 级处理，避免把几千行观察误当成重复用例。
    attempt_col = next((c for c in ("id", "attempt_id", "记录ID", "record_id") if c in columns
                        and c != id_col), None)
    rows = []
    for raw in raw_rows:
        case_id = str(raw.get(id_col) or "").strip()
        if not case_id:
            continue
        status = _normalize_status(raw.get(status_col)) if status_col else None
        attempt_id = str(raw.get(attempt_col) or "").strip() if attempt_col else ""
        rows.append({"case_id": case_id, "status": status, "attempt_id": attempt_id})
    return rows, None


def _ledger_path(ledger_path):
    path = Path(ledger_path)
    return path / "events.jsonl" if path.is_dir() else path


def _ledger_finish_ids(ledger_path):
    ids, error, _ = _read_finish_events(ledger_path)
    return ids, error


def _read_finish_events(ledger_path):
    """返回 (finish_ids, fatal_error, details)。

    完整链有效时 chain_verified=true；无 digest/seq/previous 的旧最小事件只允许
    做 case_id 出现性绑定。只要出现链字段或坏行，就必须通过正式 read_events 校验，
    不能因校验失败而降级为旧格式，从而绕开篡改检测。
    """
    path = _ledger_path(ledger_path)
    if not path.is_file():
        return None, f"ledger not found: {path}", {"chain_verified": False}
    try:
        raw_events = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()
                      if line.strip()]
    except (json.JSONDecodeError, OSError) as exc:
        return None, f"ledger JSON 解析失败：{exc}", {
            "chain_verified": False, "ledger_errors": [str(exc)]}
    if any(not isinstance(event, dict) for event in raw_events):
        return None, "ledger 存在非对象事件", {"chain_verified": False}
    chained = [event for event in raw_events
               if any(key in event for key in ("digest", "seq", "previous"))]
    details = {"chain_verified": False, "ledger_errors": []}
    if chained:
        try:
            import execution_ledger as el
        except ImportError:  # 支持从其他工作目录按文件路径加载
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "execution_ledger", Path(__file__).with_name("execution_ledger.py"))
            el = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(el)
        try:
            events = el.read_events(path)
        except Exception as exc:
            details["ledger_errors"] = [str(exc)]
            return None, f"ledger 事件链校验失败：{exc}", details
        details["chain_verified"] = True
        raw_events = events
    ids, finish_status = set(), {}
    attempts = {}
    attempt_ids, attempt_status = set(), {}
    for event in raw_events:
        if event.get("kind") != "FINISH" or not event.get("case_id"):
            continue
        if event.get("attempt_id"):
            aid = str(event["attempt_id"]).strip()
            attempt_ids.add(aid)
            attempt_status[aid] = _normalize_status(event.get("status"))
        case_id = str(event["case_id"]).strip()
        ids.add(case_id)
        status = _normalize_status(event.get("status"))
        # 末条 FINISH 仅表示最后一次尝试，不能覆盖首败或把波动洗成 PASS。
        finish_status[case_id] = status
        if status in {"PASS", "FAIL"}:
            attempts.setdefault(case_id, []).append(event)
    case_status = dict(finish_status)
    flaky_cases = []
    for case_id, events in attempts.items():
        statuses = {_normalize_status(event.get("status")) for event in events}
        if any(_normalize_status(event.get("status")) == "FAIL"
               and event.get("cause") == "product" for event in events):
            # 与 execution_ledger.summarize 同序：产品 FAIL 优先于 flaky/末次 PASS。
            case_status[case_id] = "FAIL"
        elif statuses == {"PASS", "FAIL"}:
            flaky_cases.append(case_id)
            case_status[case_id] = "BLOCKED"
        elif "FAIL" in statuses:
            case_status[case_id] = "FAIL"
    details.update({
        "finish_status": finish_status,
        "case_status": case_status,
        "attempt_ids": sorted(attempt_ids),
        "attempt_status": attempt_status,
        "flaky_cases": sorted(flaky_cases),
        "status_semantics": ("finish_status=最后一条 FINISH；case_status=绑定核对用的"
                             "案例汇总（PASS+FAIL 波动记 BLOCKED，任一 FAIL 记 FAIL）"),
    })
    return ids, None, details


def check(delivery_csv, ledger):
    """检查交付行的 case_id 是否有 FINISH；不重算执行统计或证据文件。

    NOT_RUN 是如实登记的未执行状态，不要求伪造 FINISH；BLOCKED/SKIPPED/PASS/FAIL
    以及状态未知的行仍要求完成事件。链校验只覆盖 events.jsonl 的 digest/seq/previous，
    evidence_reverified 恒为 false，证据完整性以 execution_ledger summary 为准。
    """
    rows, id_err = _delivered_rows(delivery_csv)
    if id_err:
        return {"error": f"delivery 解析失败：{id_err}", "missing": None,
                "chain_verified": False, "evidence_reverified": False,
                "verdict_ceiling_suggestion": "待核实"}
    finish_ids, led_err, details = _read_finish_events(ledger)
    if led_err:
        return {"error": led_err, "missing": None, **details,
                "evidence_reverified": False,
                "verdict_ceiling_suggestion": "待核实"}
    attempt_level = any(row.get("attempt_id") for row in rows) and bool(details.get("attempt_ids"))
    if attempt_level:
        not_run = sorted({row.get("attempt_id") or row["case_id"] for row in rows
                          if row["status"] in NOT_RUN_STATUSES})
        required = sorted({row.get("attempt_id") for row in rows
                           if row["status"] not in NOT_RUN_STATUSES and row.get("attempt_id")})
        missing = sorted({aid for aid in required
                          if aid not in set(details.get("attempt_ids") or [])})
        attempt_status = details.get("attempt_status") or {}
        status_mismatched, status_unverified = [], []
        for row in rows:
            aid, status = row.get("attempt_id"), row["status"]
            if not aid or status in NOT_RUN_STATUSES or aid in missing or not status:
                continue
            ledger_status = attempt_status.get(aid)
            if not ledger_status:
                status_unverified.append(aid)
            elif status != ledger_status:
                status_mismatched.append({"case_id": row["case_id"], "attempt_id": aid,
                                          "delivery": status, "ledger": ledger_status,
                                          "reason": "逐条观察执行表 status 与台账 FINISH 不一致"})
        finish_ids = set(details.get("attempt_ids") or [])
        not_run_cases = sorted({row["case_id"] for row in rows
                                if row["status"] in NOT_RUN_STATUSES})
        mode_note = "逐条观察执行表按 attempt_id 绑定"
    else:
        not_run = sorted({row["case_id"] for row in rows
                          if row["status"] in NOT_RUN_STATUSES})
        required = sorted({row["case_id"] for row in rows
                           if row["status"] not in NOT_RUN_STATUSES})
        missing = sorted({case_id for case_id in required if case_id not in finish_ids})
        not_run_cases = not_run
        mode_note = "用例级执行表按 case_id 绑定"
        case_status = details.get("case_status") or {}
        status_mismatched, status_unverified = [], []
        for row in rows:
            case_id, status = row["case_id"], row["status"]
            if status in NOT_RUN_STATUSES or case_id in missing or not status:
                continue
            ledger_status = case_status.get(case_id)
            if not ledger_status:
                # 旧 FINISH 没有状态字段：不能证明状态一致，但也无法证明造假。
                status_unverified.append(case_id)
            elif status != ledger_status:
                item = {"case_id": case_id, "delivery": status, "ledger": ledger_status}
                if case_id in (details.get("flaky_cases") or []):
                    item["last_finish_status"] = (details.get("finish_status") or {}).get(case_id)
                    item["reason"] = "同一用例既有 PASS 又有 FAIL，按 flaky 记 BLOCKED；末次 PASS 不撤销首败"
                status_mismatched.append(item)
    chain_verified = bool(details["chain_verified"])
    needs_ceiling = bool(missing or not chain_verified
                         or (chain_verified and status_mismatched))
    if missing:
        note = ("交付记录未绑定台账：以下非 NOT_RUN 用例在台账 events 中没有对应 FINISH——"
                "属「未走台账门禁」形态，报告须明写并压结论上限")
    elif status_mismatched:
        pairs = "、".join(f"{i['case_id']} 交付 {i['delivery']} / 台账 {i['ledger']}"
                          for i in status_mismatched[:10])
        note = ("交付状态与台账 FINISH 状态不一致，不能声称交付表已绑定执行结果："
                + pairs)
    elif not chain_verified:
        note = ("仅完成 case_id 出现性绑定：旧/最小事件没有可校验的 digest/seq/previous 链，"
                "不能据此声称执行台账已验真；须以正式 execution_ledger 生成的 summary 为准")
    else:
        note = ("事件 digest/seq/previous 链有效，且需完成的交付行均有 FINISH；"
                "本工具未重算证据哈希、断言或 summary 统计")
    return {
        "missing": missing,
        "delivered_count": len(rows),
        "required_finish_ids": required,
        "not_run_ids": not_run,
        "status_mismatched": status_mismatched,
        "status_unverified": sorted(set(status_unverified)),
        "ledger_finish_count": len(finish_ids),
        **details,
        "binding_mode": ("event_chain_and_attempt_id" if attempt_level and chain_verified
                         else ("event_chain_and_case_id" if chain_verified
                               else "case_id_presence_only")),
        "binding_scope": "attempt" if attempt_level else "case",
        "binding_note": mode_note,
        "status_checked": bool(chain_verified and not status_unverified),
        "evidence_reverified": False,
        "evidence_boundary": "未重算证据文件哈希/断言/执行统计；以 ledger-summary 的 evidence_issues 与 outcomes 为准",
        "verdict_ceiling_suggestion": "待核实" if needs_ceiling else None,
        "note": note,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="交付-台账绑定检查（S10）")
    parser.add_argument("--delivery", required=True, help="交付的执行结果 CSV")
    parser.add_argument("--ledger", required=True, help="台账工作区目录或 events.jsonl")
    parser.add_argument("--enforce", action="store_true",
                        help="发现缺失时退出码 1")
    parser.add_argument("--out", help="结果 JSON 落盘路径")
    args = parser.parse_args(argv)
    result = check(args.delivery, args.ledger)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                                  encoding="utf-8")
    if args.enforce and (result.get("missing") or result.get("error")
                         or result.get("status_mismatched")):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
