#!/usr/bin/env python3
"""报告数字 ↔ 上游事实源机械对账（只读检查，不改报告与任何阶段产物）。

背景：交付前人工复核报告时，最容易漂移的是「数字与口径」——缺陷数、需求问题数、
假设结算数、回归状态分布、攻击假设 broken/held/blocked，这些数字同时出现在
验收报告.md 与 验收报告.html 中，靠人眼抄写必然出错。

本脚本把报告里可机械识别的计数表述抽出来，与上游事实源逐项比对：
  - 事实源：findings.jsonl、attack_coverage.json、assumptions-adjudicate.json、
    regression-adjudicate.json、verdict-check.json、ledger-summary.json
    （缺哪个就跳过对应检查并披露）；
  - 被检对象：验收报告.md 与 验收报告.html；
  - 输出：report-consistency.json（mismatches / not_found / facts / checked）；
  - `--enforce` 时有 mismatch 退出码 1；没有匹配到的表述不算不一致，但会列在
    not_found 里，便于确认对账覆盖范围。

只做「数字对账」，不判断报告的文字表述是否合理。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

SCHEMA = "report-consistency/1"
TOOL_VERSION = "2"

CASE_STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "SKIPPED")
CASE_STATUS_PAIR = r"(\d+)\s+(PASS|FAIL|BLOCKED|NOT_RUN|SKIPPED)\b"
CASE_STATUS_LINE = re.compile(
    rf"^\s*(?:[-*]\s+)?(?:\*\*用例通过率（附注，不作结论依据）\*\*\s*[:：]\s*"
    rf"|整体用例状态[：:]\s*|\|\s*用例通过率（附注，不作结论依据）\s*\|\s*)"
    rf"(?P<counts>{CASE_STATUS_PAIR}(?:\s*/\s*{CASE_STATUS_PAIR})*)"
    rf"(?:\s*=\s*\d+(?:\.\d+)?%)?\s*\|?\s*$"
)

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
          "八": 8, "九": 9, "十": 10}


def _num(text):
    text = str(text).strip()
    if text.isdigit():
        return int(text)
    if len(text) == 1 and text in CN_NUM:
        return CN_NUM[text]
    return None


def _load_json(path):
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _load_jsonl(path):
    p = Path(path)
    if not p.is_file():
        return None
    rows = []
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                return None
    return rows


def _resolve_findings_path(root, findings_path=None):
    """与 delivery_bundle.select_findings 同一选择口径；缺省回退根 findings.jsonl。"""
    if findings_path:
        p = Path(findings_path)
        return p if p.is_file() else None
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import delivery_bundle as db
        selection = db.select_findings(root)
        if selection.get("state") == "ok":
            return Path(selection["path"])
        if selection.get("state") in {"conflict", "invalid"}:
            return None
    except Exception:  # noqa: BLE001 - 独立调用时不让选择器故障掩盖旧默认路径
        pass
    p = root / "findings.jsonl"
    return p if p.is_file() else None


def compute_facts(workspace, findings_path=None):
    """从上游产物计算机械事实；缺失的产物在 missing_sources 里如实列出。"""
    root = Path(workspace)
    findings_file = _resolve_findings_path(root, findings_path)
    findings = _load_jsonl(findings_file) if findings_file else None
    coverage = _load_json(root / "attack_coverage.json")
    assumptions = _load_json(root / "assumptions-adjudicate.json")
    if assumptions is None:
        assumptions = _load_json(root / "assumptions.json")
    regression = _load_json(root / "regression-adjudicate.json")
    if regression is None:
        regression = _load_json(root / "regression.json")
    verdict = _load_json(root / "verdict-check.json")
    facts, missing = {}, []

    class_counts = Counter()
    if findings is not None:
        try:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import adjudication_semantics as sem
            summary = sem.summarize_findings(findings)
            counts = summary["counts"]
        except Exception:  # noqa: BLE001
            counts = {}
        for item in findings:
            if isinstance(item, dict):
                class_counts[str(item.get("classification") or "")] += 1
        facts["findings"] = {
            "total": sum(class_counts.values()),
            "product_defect": class_counts.get("product_defect", 0),
            "confirmed_defects": counts.get("confirmed_defects", class_counts.get("product_defect", 0)),
            "experience_suggestions": counts.get("experience_suggestions", 0),
            "risks": counts.get("risks", 0),
            "excluded_preferences": counts.get("excluded_preferences", 0),
            "other_non_defects": counts.get("other_non_defects", 0),
            "requirement_issue": class_counts.get("requirement_issue", 0),
            "other": sum(v for k, v in class_counts.items()
                         if k not in {"product_defect", "requirement_issue"}),
            "by_classification": dict(class_counts),
        }
    else:
        missing.append("findings.jsonl")

    if isinstance(coverage, dict) and isinstance(coverage.get("hypotheses"), dict):
        hyp = coverage["hypotheses"]
        facts["attack_hypotheses"] = {
            "declared": hyp.get("declared"),
            "broken": hyp.get("broken"),
            "held": hyp.get("held"),
            "blocked": hyp.get("blocked"),
        }
    else:
        missing.append("attack_coverage.json")

    if isinstance(assumptions, dict) and isinstance(assumptions.get("items"), list):
        items = [x for x in assumptions["items"] if isinstance(x, dict)]
        results = Counter(str(x.get("result") or "") for x in items)
        facts["assumptions"] = {
            "total": len(items),
            "open": results.get("open", 0),
            "settled": results.get("confirmed", 0) + results.get("refuted", 0),
            "confirmed": results.get("confirmed", 0),
            "refuted": results.get("refuted", 0),
        }
    else:
        missing.append("assumptions-adjudicate.json")

    if isinstance(regression, dict) and isinstance(regression.get("candidates"), list):
        statuses = Counter(str(c.get("status") or "") for c in regression["candidates"]
                           if isinstance(c, dict))
        facts["regression"] = {
            "executed": statuses.get("executed", 0),
            "partially_executed": statuses.get("partially_executed", 0),
            "not_executed": statuses.get("not_executed", 0),
            "total": sum(statuses.values()),
        }
    else:
        missing.append("regression-adjudicate.json")

    if isinstance(verdict, dict):
        facts["verdict"] = {
            "phase_ceiling": verdict.get("phase_ceiling"),
            "limitations": len(verdict.get("limitations") or []),
            "verdict_allowed": verdict.get("verdict_allowed"),
        }
    else:
        missing.append("verdict-check.json")
    ledger = _load_json(root / "ledger-summary.json")
    counts = ledger.get("counts") if isinstance(ledger, dict) else None
    if isinstance(counts, dict) and all(
        type(counts.get(status)) is int and counts[status] >= 0 for status in CASE_STATUSES
    ):
        facts["case_status_counts"] = {status: counts[status] for status in CASE_STATUSES}
    else:
        missing.append("ledger-summary.json")
    return facts, missing


def _patterns():
    """每条检查：key、正则、从 facts 取期望值、适用范围（md/html/both）。"""
    return [
        {"key": "defect_count_md", "source": "findings.jsonl",
         "regex": r"共\s*(\d+)\s*条未闭环产品缺陷", "apply": "md",
         "expect": lambda f: f["findings"]["product_defect"]},
        {"key": "requirement_issue_count_md", "source": "findings.jsonl",
         "regex": r"需求问题（(\d+)\s*条", "apply": "md",
         "expect": lambda f: f["findings"]["requirement_issue"]},
        {"key": "findings_total_md", "source": "findings.jsonl",
         "regex": r"(\d+)\s*条裁决条目", "apply": "md",
         "expect": lambda f: f["findings"]["total"]},
        {"key": "adjudication_header_html", "source": "findings.jsonl",
         "regex": r"裁决条目共\s*(\d+)\s*条，其中确认缺陷\s*(\d+)\s*条", "apply": "html",
         "multi": True, "expect": lambda f: [f["findings"]["total"],
                                              f["findings"]["confirmed_defects"]]},
        {"key": "suggestion_count_html", "source": "findings.jsonl",
         "regex": r"体验建议\s*(\d+)\s*条（单列，不计缺陷）", "apply": "html",
         "expect": lambda f: f["findings"]["experience_suggestions"]},
        {"key": "risk_count_html", "source": "findings.jsonl",
         "regex": r"风险待补证\s*(\d+)\s*条（不计缺陷）", "apply": "html",
         "expect": lambda f: f["findings"]["risks"]},
        {"key": "defect_count_html", "source": "findings.jsonl",
         "regex": r"(\d+)\s*条产品缺陷", "apply": "html",
         "expect": lambda f: f["findings"]["product_defect"]},
        {"key": "standalone_confirmed", "source": "findings.jsonl",
         "regex": r"确认产品缺陷\s*(\d+)\s*条", "apply": "standalone",
         "expect": lambda f: f["findings"]["confirmed_defects"]},
        {"key": "standalone_suggestions", "source": "findings.jsonl",
         "regex": r"体验建议\s*(\d+)\s*条（不计缺陷）", "apply": "standalone",
         "expect": lambda f: f["findings"]["experience_suggestions"]},
        {"key": "standalone_risks", "source": "findings.jsonl",
         "regex": r"风险待补证\s*(\d+)\s*条（不计缺陷）", "apply": "standalone",
         "expect": lambda f: f["findings"]["risks"]},
        {"key": "assumption_split_md", "source": "assumptions-adjudicate.json",
         "regex": r"(\d+)\s*open\s*/\s*(\d+)\s*结算", "apply": "md", "multi": True,
         "expect": lambda f: [f["assumptions"]["open"], f["assumptions"]["settled"]]},
        {"key": "regression_split_md", "source": "regression-adjudicate.json",
         "regex": r"回归影响面[^\n]*\|\s*(\d+)\s*已执行\s*/\s*(\d+)\s*部分执行\s*/\s*(\d+)\s*未执行",
         "apply": "md", "multi": True,
         "expect": lambda f: [f["regression"]["executed"],
                              f["regression"]["partially_executed"],
                              f["regression"]["not_executed"]]},
        {"key": "attack_hypotheses_md", "source": "attack_coverage.json",
         "regex": r"broken\s*(\d+)\s*/\s*held\s*(\d+)\s*/\s*blocked\s*(\d+)", "apply": "md",
         "multi": True,
         "expect": lambda f: [f["attack_hypotheses"]["broken"],
                              f["attack_hypotheses"]["held"],
                              f["attack_hypotheses"]["blocked"]]},
        {"key": "hypothesis_declared_md", "source": "attack_coverage.json",
         "regex": r"可证伪假设（(\d+)\s*条已采集记录）", "apply": "md",
         "expect": lambda f: f["attack_hypotheses"]["declared"]},
    ]


def _numbers(text, match, multi):
    if multi:
        return [int(x) for x in match.groups()[:match.lastindex or 0]]
    return [int(match.group(1))]


def _check_case_status_lines(path, lines, facts):
    """只核对整体用例计数行；表格与标明专项范围的统计不套用整体分母。"""
    source = "ledger-summary.json"
    expected = facts.get("case_status_counts")
    checked, mismatches, not_found = [], [], []
    for line_no, line in enumerate(lines, 1):
        match = CASE_STATUS_LINE.fullmatch(line)
        if not match:
            continue
        if expected is None:
            not_found.append({"file": path.name, "key": "case_status_counts", "reason": "事实源缺失"})
            break
        pairs = re.findall(CASE_STATUS_PAIR, match.group("counts"))
        seen = set()
        for value, status in pairs:
            entry = {"file": path.name, "line": line_no, "key": f"case_status_{status}",
                     "claim": f"{value} {status}", "expected": [expected[status]],
                     "actual": [int(value)], "source": source}
            checked.append(entry)
            if status in seen or entry["actual"] != entry["expected"]:
                mismatches.append(entry)
            seen.add(status)
        for status in CASE_STATUSES:
            if status not in seen and expected[status]:
                entry = {"file": path.name, "line": line_no, "key": f"case_status_{status}",
                         "claim": f"漏列 {status}", "expected": [expected[status]],
                         "actual": [], "source": source}
                checked.append(entry)
                mismatches.append(entry)
    if not checked and not not_found:
        not_found.append({"file": path.name, "key": "case_status_counts", "reason": "报告未出现对应表述"})
    return checked, mismatches, not_found


def check_document(path, kind, facts, patterns):
    """对单份报告逐条对账；返回 (checked, mismatches, not_found)。"""
    checked, mismatches, not_found = [], [], []
    text = path.read_text(encoding="utf-8-sig", errors="ignore")
    if kind == "md":
        checked, mismatches, not_found = _check_case_status_lines(path, text.splitlines(), facts)
    for spec in patterns:
        if spec["apply"] not in (kind, "both"):
            continue
        key = spec["key"]
        try:
            expected = spec["expect"](facts)
        except (KeyError, TypeError):
            not_found.append({"file": path.name, "key": key, "reason": "事实源缺失"})
            continue
        want = expected if isinstance(expected, list) else [expected]
        found = False
        for match in re.finditer(spec["regex"], text):
            found = True
            got = _numbers(text, match, spec.get("multi"))
            line_no = text.count("\n", 0, match.start()) + 1
            entry = {"file": path.name, "line": line_no, "key": key,
                     "claim": match.group(0)[:120],
                     "expected": want, "actual": got, "source": spec["source"]}
            checked.append(entry)
            if got != want:
                mismatches.append(entry)
        if not found:
            not_found.append({"file": path.name, "key": key, "reason": "报告未出现对应表述"})
    return checked, mismatches, not_found


def check(workspace, report_md=None, report_html=None, findings_path=None,
          standalone_html=None, only=None):
    root = Path(workspace)
    facts, missing_sources = compute_facts(root, findings_path=findings_path)
    patterns = _patterns()
    checked, mismatches, not_found = [], [], []
    targets = []
    md = Path(report_md) if report_md else root / "验收报告.md"
    html = Path(report_html) if report_html else root / "验收报告.html"
    if only != "standalone":
        if md.is_file():
            targets.append((md, "md"))
        if html.is_file():
            targets.append((html, "html"))
    if standalone_html:
        standalone = Path(standalone_html)
        if standalone.is_file():
            targets.append((standalone, "standalone"))
    if not targets:
        missing_sources.extend(["验收报告.md", "验收报告.html"])
    for path, kind in targets:
        c, m, n = check_document(path, kind, facts, patterns)
        checked.extend(c)
        mismatches.extend(m)
        not_found.extend(n)
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "workspace": str(root.resolve()),
        "facts": facts,
        "missing_sources": missing_sources,
        "checked": len(checked),
        "consistent": len(checked) - len(mismatches),
        "mismatches": mismatches,
        "not_found": not_found,
        "ok": not mismatches,
    }


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", required=True, help="任务工作区")
    parser.add_argument("--report-md", help="验收报告.md 路径（缺省 <workspace>/验收报告.md）")
    parser.add_argument("--report-html", help="验收报告.html 路径（缺省 <workspace>/验收报告.html）")
    parser.add_argument("--out", help="对账结果 JSON 输出路径（缺省打印 stdout）")
    parser.add_argument("--enforce", action="store_true", help="存在不一致时退出码 1")
    args = parser.parse_args(argv)
    try:
        result = check(args.workspace, args.report_md, args.report_html)
    except (ValueError, OSError) as exc:
        print(f"报告对账输入/工具错误：{exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(json.dumps({"ok": result["ok"], "checked": result["checked"],
                          "consistent": result["consistent"],
                          "mismatches": len(result["mismatches"]),
                          "missing_sources": result["missing_sources"],
                          "out": str(Path(args.out).resolve())}, ensure_ascii=False))
    else:
        print(text)
    if args.enforce and not result["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
