"""C1 开发自测：WCAG 1.4.3 对比度从真实测量到建议分账与最终可见 HTML。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import adjudication_semantics as sem  # noqa: E402
import delivery_bundle as db  # noqa: E402
import execution_ledger as el  # noqa: E402
import ui_metrics  # noqa: E402

CTX = {"target_url": "https://example.invalid/test", "environment": "test",
       "application_version": "build-1", "feature_flags": {},
       "role_scope": ["editor"], "dependency_mode": "sandbox"}

HTML = """<!doctype html><meta charset="utf-8"><style>
html,body{background:#ffffff;margin:0;padding:24px;font-family:sans-serif}
p{margin:8px 0}
#fail-normal{color:#777777;font-size:14px;font-weight:400}
#pass-normal{color:#111111;font-size:14px;font-weight:400}
#large-ok{color:#888888;font-size:24px;font-weight:400}
#exception-rule{color:#999999;font-size:14px;font-weight:400}
#gradient-bg{color:#555555;font-size:14px;font-weight:400;
  background-image:linear-gradient(90deg,#fff,#eee);display:inline-block}
#rgba-bg{color:#555555;font-size:14px;font-weight:400;
  background-color:rgba(255,255,255,0.5);display:inline-block}
</style>
<p id="fail-normal">低对比度正文需要复核</p>
<p id="pass-normal">高对比度正文正常可读</p>
<p id="large-ok">大号文字按三点零阈值判定</p>
<p id="exception-rule">人工例外裁定不应升为缺陷</p>
<p id="gradient-bg">渐变背景文字不可自动判定</p>
<p id="rgba-bg">半透明背景文字不可自动判定</p>
"""


def _write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _minimal_workspace(root):
    """合成一轮最小正式交付输入，供最终 HTML 可见性核验使用。"""
    root = Path(root)
    plan, execute, adj = root / "01-plan", root / "02-execute", root / "03-adjudicate"
    for folder in (plan, execute, adj):
        folder.mkdir(parents=True, exist_ok=True)
    _write_json(plan / "review-result.json", {"task": "合成任务", "verdict": "pass"})
    design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
    design["meta"]["id"] = "DESIGN-SYNTH-CAP-C1"
    design["meta"].pop("example_only", None)
    design = json.loads(json.dumps(design, ensure_ascii=False)
                        .replace("TC-NAME-001", "TC-1").replace("TC-NAME-002", "TC-2"))
    design["testcases"][0]["title"] = "合法名称保存后重开读回"
    design["testcases"][1]["title"] = "空名称拒绝且原名称不变"
    _write_json(plan / "cases-合成.json", design)
    ledger_dir = execute / "runs" / "R-1"
    ledger_dir.parent.mkdir(parents=True, exist_ok=True)
    el.initialize(str(ledger_dir), design, CTX, "R-1", [])
    evidence = execute / "ev-page.txt"
    evidence.write_text("页面打开成功（合成证据）", encoding="utf-8")
    el.begin(str(ledger_dir), design, CTX, "ATT-1", "TC-1", "修改项目名称")
    el.finish(str(ledger_dir), design, CTX, "ATT-1", "PASS", "已显示新名称",
              [str(evidence)], [{"check": "项目重新打开后的名称", "actual": "新名称",
                                 "matched": True, "evidence_verified": True}],
              "none", [], "无")
    _write_json(plan / "adversarial-plan.json", {"surfaces": []})
    (execute / "attack-coverage.csv").write_text("surf_id,status\nSURF-1,covered\n",
                                                  encoding="utf-8")
    _write_json(execute / "exploration-gate.json", {
        "gate": {"planned": 2, "ready_pending": 0, "ready_high_risk": 0,
                 "missing_views": [], "thin_views": [], "verdict_ceiling": "待核实",
                 "view_cells": {"功能": ["PASS", "FAIL"]}}})
    _write_json(execute / "ledger-summary.json", {
        "round_id": "R-1", "planned": 2, "executed": 2,
        "counts": {"PASS": 1, "FAIL": 1, "BLOCKED": 0, "NOT_RUN": 0, "SKIPPED": 0},
        "outcomes": {
            "TC-1": {"status": "PASS", "attempt_ids": ["ATT-1"], "unfinished_attempts": []},
            "TC-2": {"status": "FAIL", "attempt_ids": ["ATT-2"], "unfinished_attempts": []},
        },
        "ready": [], "needs_reconcile": [], "verdict_ceiling": "不通过"})
    (adj / "findings.jsonl").write_text(json.dumps({
        "id": "F-1", "classification": "product_defect", "tc_ref": "TC-2",
        "title": "备注保存后丢失", "symptom": "备注保存后丢失", "expected": "备注保留",
        "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
        "steps": ["打开", "填写备注", "提交"], "evidence_grade": "E1",
        "basis": ["observed_ui"], "page_observed": True,
        "source": "observed", "evidence_refs": ["02-execute/ev-page.txt", "EV-1"],
        "status": "open"}, ensure_ascii=False) + "\n", encoding="utf-8")
    (adj / "裁决结果.csv").write_text("id,classification\nF-1,product_defect\n",
                                       encoding="utf-8")
    (adj / "验收报告.md").write_text("# 验收报告\n\n本轮共 2 条用例。\n", encoding="utf-8")
    return root


def _browser_contrast_records(testcase):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        testcase.skipTest("playwright 未安装")
    source = (SCRIPTS / "ui_measure.js").read_text(encoding="utf-8")
    js_source = "\n".join(line for line in source.splitlines()
                          if not line.strip().startswith("module.exports"))
    executable = None
    for candidate in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                      r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                      r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if Path(candidate).is_file():
            executable = candidate
            break
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(
            headless=True, executable_path=executable) if executable else \
            playwright.chromium.launch(headless=True)
    except Exception as exc:  # noqa: BLE001
        testcase.skipTest(f"无法启动真实浏览器：{exc}")
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 600})
        page.set_content(HTML)
        page.add_script_tag(content=js_source)
        interactive = ('a[href],button,input,select,textarea,summary,[role="button"],'
                       '[role="tab"],[role="link"],[role="menuitem"],[onclick],'
                       '[tabindex]:not([tabindex="-1"])')
        records = page.evaluate(
            "(arg) => collectInDocument({pageName: 'https://example.invalid/ui-contrast', "
            "limit: 100, INTERACTIVE: arg.inter, spacingCss: 'body, body * {line-height: 1.5 "
            "!important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; }'})",
            {"inter": interactive})
    finally:
        browser.close()
        playwright.stop()
    return records


class ContrastFindingTests(unittest.TestCase):
    def _record(self, **changes):
        record = {"id": "X1", "page": "https://example.invalid/a", "element": "p#a",
                  "kind": "text_normal", "foreground": "#777777", "background": "#ffffff",
                  "background_source": "solid", "font_size_px": 14, "font_weight": 400,
                  "evidence": ["02-execute/wcag.json"]}
        record.update(changes)
        return record

    def test_filters_pass_and_maps_fail_risk_exception_preference_without_defect(self):
        records = [
            self._record(id="FAIL"),
            self._record(id="PASS", element="p#pass", foreground="#111111"),
            self._record(id="LARGE", element="p#large", foreground="#888888",
                         kind="text_large", font_size_px=24),
            self._record(id="GRADIENT", element="p#gradient", background=None,
                         background_source="gradient"),
            self._record(id="NOBG", element="p#nobg", background_source=None),
            self._record(id="NOEV", element="p#noev", evidence=[]),
            self._record(id="EXC", element="p#exception"),
            self._record(id="PREF", element="p#preference", preference_only=True),
            {"id": "T1", "page": "https://example.invalid/a", "element": "button#tiny",
             "kind": "target", "target_width_px": 16, "target_height_px": 16,
             "spacing_clear": True, "evidence": ["02-execute/wcag.json"]},
        ]
        report = ui_metrics.evaluate(records, {"EXC": "exception"})
        by_id = {item["id"]: item for item in report["results"]}
        self.assertEqual(by_id["PASS"]["status"], "pass")
        self.assertEqual(by_id["LARGE"]["status"], "pass")
        self.assertEqual(by_id["LARGE"]["threshold"], 3.0)
        self.assertEqual(by_id["EXC"]["status"], "advisory")
        drafts = ui_metrics.contrast_finding_drafts(report)
        by_element = {item["observation"].split(" ")[0].split("：")[0]: item
                      for item in drafts}
        self.assertNotIn("p#pass", by_element)
        self.assertNotIn("p#large", by_element)
        self.assertNotIn("button#tiny", by_element)
        for item in drafts:
            self.assertEqual(item["classification"], "not_a_defect",
                             "工具只产建议/风险，不得自动升级产品缺陷")

        fail = by_element["p#a"]
        self.assertEqual(sem.disposition(fail), "experience_suggestion")
        self.assertEqual(fail["measured"]["ratio"], 4.48)
        self.assertEqual(fail["measured"]["foreground"], "#777777")
        fields = sem.display_fields(fail)
        for key in ("location", "observation", "basis", "impact", "suggestion",
                    "priority", "verification_method", "evidence_refs"):
            self.assertTrue(fields[key], f"建议条目缺可见字段 {key}")
        self.assertIn("WCAG", fail["basis"][1])
        self.assertIn("1.4.3", fail["basis"][1])
        self.assertIn("4.48", fail["observation"])
        self.assertIn("4.5", fail["suggestion"])
        self.assertIn("ui_measure.js", fail["verification_method"])
        self.assertIn("ui_metrics.py", fail["verification_method"])
        self.assertIn(fail["priority"], ("P1", "P2"))

        for element in ("p#gradient", "p#nobg", "p#noev"):
            item = by_element[element]
            self.assertEqual(sem.disposition(item), "risk")
            self.assertEqual(item["disposition"], "risk")
            self.assertTrue(item.get("follow_up_action"), "风险项须带补证动作")
        self.assertTrue(by_element["p#gradient"]["manual_review_required"])
        self.assertIn("background_source", by_element["p#nobg"]["observation"])
        self.assertIsNone(by_element["p#exception"].get("disposition"))
        self.assertEqual(sem.disposition(by_element["p#exception"]), "non_defect")
        self.assertEqual(sem.disposition(by_element["p#preference"]),
                         "excluded_preference")

        summary = sem.summarize_findings(drafts)
        counts = summary["counts"]
        self.assertEqual(counts["confirmed_defects"], 0)
        self.assertEqual(counts["unconfirmed_defects"], 0)
        self.assertEqual(counts["experience_suggestions"], 1)
        self.assertEqual(counts["risks"], 3)
        self.assertEqual(counts["excluded_preferences"], 1)
        self.assertEqual(counts["other_non_defects"], 1)

    def test_duplicate_measurements_dedupe_and_merge_occurrences_evidence(self):
        records = [
            self._record(id="D1", evidence=["a.json"]),
            self._record(id="D2", evidence=["b.json"]),
            self._record(id="D3", evidence=[]),
        ]
        report = ui_metrics.evaluate(records)
        drafts = ui_metrics.contrast_finding_drafts(report)
        self.assertEqual(len(drafts), 1)
        item = drafts[0]
        self.assertEqual(item["disposition"], "experience_suggestion")
        self.assertEqual(item["occurrences"], 3)
        self.assertEqual(item["record_ids"], ["D1", "D2", "D3"])
        self.assertEqual(item["evidence_refs"], ["a.json", "b.json"])
        again = ui_metrics.contrast_finding_drafts(
            ui_metrics.evaluate([self._record(id="D9", evidence=["c.json"])]))
        self.assertEqual(again[0]["id"], item["id"], "重复测量应生成稳定同一 ID")

    def test_cli_emit_findings_runs_without_site_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            payload = folder / "measurements.json"
            payload.write_text(json.dumps([
                self._record(id="CF", evidence=["ev.json"]),
                self._record(id="CP", element="p#pass", foreground="#111111"),
                self._record(id="CG", element="p#gradient", background=None,
                             background_source="gradient"),
            ], ensure_ascii=False), encoding="utf-8")
            output = folder / "findings.jsonl"
            proc = subprocess.run(
                [sys.executable, "-S", str(SCRIPTS / "ui_metrics.py"),
                 "--input", str(payload), "--emit-findings", str(output)],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            rows = [json.loads(line) for line in
                    output.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(rows), 2)
            self.assertEqual([sem.disposition(row) for row in rows],
                             ["experience_suggestion", "risk"])
            self.assertIn("1.4.3", rows[0]["basis"][1])
            self.assertIn("4.48", rows[0]["observation"])

    def test_real_browser_measure_to_final_visible_html(self):
        records = _browser_contrast_records(self)
        by_element = {r["element"].split()[0]: r for r in records
                      if r.get("kind") in ("text_normal", "text_large")}
        self.assertEqual(set(by_element), {"p#fail-normal", "p#pass-normal", "p#large-ok",
                                           "p#exception-rule", "p#gradient-bg", "p#rgba-bg"})
        with tempfile.TemporaryDirectory() as tmp:
            root = _minimal_workspace(Path(tmp) / "任务")
            evidence_rel = "02-execute/wcag-contrast-measure.json"
            evidence_path = root / evidence_rel
            evidence_path.parent.mkdir(parents=True, exist_ok=True)
            for record in records:
                record["evidence"] = [evidence_rel]
            evidence_path.write_text(json.dumps(records, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
            rulings = {by_element["p#exception-rule"]["id"]: "exception"}
            report = ui_metrics.evaluate(records, rulings)
            by_result = {item["id"]: item for item in report["results"]}
            self.assertEqual(by_result[by_element["p#fail-normal"]["id"]]["status"], "fail")
            self.assertEqual(by_result[by_element["p#pass-normal"]["id"]]["status"], "pass")
            large = by_result[by_element["p#large-ok"]["id"]]
            self.assertEqual(large["status"], "pass", "24px 大号文本应适用 3:1 阈值")
            self.assertEqual(large["threshold"], 3.0)
            self.assertEqual(by_result[by_element["p#exception-rule"]["id"]]["status"],
                             "advisory")
            gradient = by_result[by_element["p#gradient-bg"]["id"]]
            self.assertEqual(gradient["status"], "not_evaluable")
            self.assertTrue(gradient["manual_review"])
            rgba = by_result[by_element["p#rgba-bg"]["id"]]
            self.assertEqual(rgba["status"], "not_evaluable")
            self.assertTrue(rgba["manual_review"])

            drafts = ui_metrics.contrast_finding_drafts(report)
            draft_by_element = {item["observation"].split(" ")[0].split("：")[0]: item
                                for item in drafts}
            self.assertEqual(set(draft_by_element),
                             {"p#fail-normal", "p#exception-rule",
                              "p#gradient-bg", "p#rgba-bg"})
            clean = [item for item in drafts if item["classification"] == "product_defect"]
            self.assertEqual(clean, [])
            self.assertEqual(sem.disposition(draft_by_element["p#fail-normal"]),
                             "experience_suggestion")
            self.assertEqual(draft_by_element["p#fail-normal"]["measured"]["ratio"], 4.48)
            for element in ("p#gradient-bg", "p#rgba-bg"):
                item = draft_by_element[element]
                self.assertEqual(sem.disposition(item), "risk")
                self.assertTrue(item.get("manual_review_required"))
            self.assertEqual(sem.disposition(draft_by_element["p#exception-rule"]),
                             "non_defect")

            findings_path = root / "03-adjudicate" / "findings.jsonl"
            existing = [json.loads(line) for line in
                        findings_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            findings_path.write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n"
                        for item in existing + drafts),
                encoding="utf-8")
            manifest = db.build(str(root), explore_report=True)
            html = manifest["html_report"]
            self.assertEqual(html["state"], "ok", html)
            report_path = Path(html["path"])
            text = report_path.read_text(encoding="utf-8")
            standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
            for doc in (text, standalone):
                self.assertIn("体验建议 1 条", doc)
                self.assertIn("风险待补证 2 条", doc)
                self.assertIn("对比度不足", doc)
                self.assertIn("WCAG 2.2 SC 1.4.3 AA", doc)
                self.assertIn("p#fail-normal", doc)
                self.assertIn("4.48:1", doc)
                self.assertIn("低视力", doc)
                self.assertIn("调整文字或背景颜色", doc)
                self.assertIn("重跑 ui_measure.js", doc)
                self.assertIn("对比度不可判定", doc)
                self.assertIn("人工裁定属规范例外", doc)
                self.assertNotIn("<script>alert", doc)
            self.assertIn('href="../02-execute/wcag-contrast-measure.json"', text)
            counts = manifest["adjudication_summary"]["counts"]
            self.assertEqual(counts["confirmed_defects"], 1, "既有确认缺陷保留；对比度不新增缺陷")
            self.assertEqual(counts["experience_suggestions"], 1)
            self.assertEqual(counts["risks"], 2)
            self.assertEqual(counts["excluded_preferences"], 0)
            self.assertEqual(counts["other_non_defects"], 1)
            verdict = db.verify(manifest["manifest_path"])
            self.assertTrue(verdict["ok"], verdict["gaps"])


if __name__ == "__main__":
    unittest.main()
