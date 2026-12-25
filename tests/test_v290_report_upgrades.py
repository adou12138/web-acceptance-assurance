"""IMP-02/03/04/05/06/07/08/10 回归测试。

逐项锁住本轮改进的行为边界：
- IMP-03 同源裁决条目缺 dedup_note 报 notice；派生分账挂 product_defect 阻断；
- IMP-04 报告数字与上游 JSON 对账，假设结果变异必须报不一致；
- IMP-05 首屏同时出现门禁上限与实测业务裁决两个字段；
- IMP-06 截图按条目 ID 归位到裁决条目下方，交付门面预算随缺陷数增长；
- IMP-07 假设理由显式区分原始假设陈述与阶段三清算结果；
- IMP-08 评审 spec_conflicts 校验与摘要渲染；
- IMP-10 渲染器缺列/三段式参数报错点名字段。
"""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import delivery_bundle as db  # noqa: E402
import phase_gate as pg  # noqa: E402
import render_report_html as rrh  # noqa: E402
import report_consistency as rc  # noqa: E402


def _finding(**overrides):
    base = {"id": "BUG-1", "classification": "product_defect",
            "evidence_refs": ["OBS-1"], "basis": ["observed_ui"],
            "source": "observed", "evidence_grade": "E1", "page_observed": True,
            "symptom": "现象描述", "reproduction_steps": ["打开页面", "提交表单"],
            "expected": "预期结果", "actual": "实际结果"}
    base.update(overrides)
    return base


class DedupNoteTests(unittest.TestCase):
    def test_same_lead_without_dedup_note_is_notice(self):
        violations = pg.check_adjudications([
            _finding(id="BUG-1", lead_ref="LEAD-01"),
            _finding(id="BUG-2", lead_ref="LEAD-01"),
        ])
        missing = [v for v in violations if v["code"] == "missing_dedup_note"]
        self.assertEqual(len(missing), 2)
        self.assertTrue(all(v.get("notice") for v in missing))

    def test_same_lead_with_relation_type_passes(self):
        self.assertEqual(pg.check_adjudications([
            _finding(id="BUG-1", lead_ref="LEAD-01",
                     dedup_note="与 BUG-2 同源不同入口，不重复计数"),
            _finding(id="BUG-2", lead_ref="LEAD-01",
                     dedup_note="与 BUG-1 同源不同入口，不重复计数"),
        ]), [])

    def test_shared_observation_ref_triggers_but_shared_file_does_not(self):
        violations = pg.check_adjudications([
            _finding(id="BUG-1", evidence_refs=["OBS-X"]),
            _finding(id="BUG-2", evidence_refs=["OBS-X"]),
        ])
        self.assertEqual(len([v for v in violations
                              if v["code"] == "missing_dedup_note"]), 2)
        # 共享证据文件路径不算同源
        self.assertEqual(pg.check_adjudications([
            _finding(id="BUG-1", evidence_refs=["evidence/shared.json"]),
            _finding(id="BUG-2", evidence_refs=["evidence/shared.json"]),
        ]), [])

    def test_derived_allocation_counted_as_defect_is_blocked(self):
        violations = pg.check_adjudications([
            _finding(id="BUG-1", classification="product_defect",
                     dedup_note="派生分账：与另一条同源")])
        self.assertIn("derived_allocation_counted_as_defect",
                      [v["code"] for v in violations])

    def test_derived_allocation_on_requirement_issue_passes(self):
        record = _finding(id="REQ-1", classification="requirement_issue",
                          evidence_grade="E1", dedup_note="派生分账：按需求问题分账")
        self.assertEqual(pg.check_adjudications([record]), [])


class AssumptionReasonTests(unittest.TestCase):
    def test_open_reason_separates_original_assumption_and_resolution(self):
        payload = {"reviewed": True, "items": [{
            "id": "ASM-1", "assumption": "原始假设陈述内容", "basis": "依据",
            "falsify_action": "动作", "result": "open",
            "resolution": "未证伪：环境不可达"}]}
        reasons = pg._assumption_reasons(payload)
        self.assertEqual(len(reasons), 1)
        text = reasons[0]
        self.assertIn("仍未证伪", text)
        self.assertIn("原始假设陈述：原始假设陈述内容", text)
        self.assertIn("阶段三清算结果：未证伪：环境不可达", text)

    def test_without_resolution_states_not_provided(self):
        payload = {"reviewed": True, "items": [{
            "id": "ASM-2", "assumption": "a", "basis": "b",
            "falsify_action": "c", "result": "open"}]}
        self.assertIn("未提供清算说明", pg._assumption_reasons(payload)[0])


class ReportConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        (self.ws / "findings.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in [
            _finding(id="BUG-1"), _finding(id="BUG-2"),
            _finding(id="REQ-1", classification="requirement_issue"),
        ]), encoding="utf-8")
        (self.ws / "attack_coverage.json").write_text(json.dumps(
            {"hypotheses": {"declared": 3, "broken": 1, "held": 1, "blocked": 1}}), encoding="utf-8")
        (self.ws / "assumptions-adjudicate.json").write_text(json.dumps(
            {"reviewed": True, "items": [
                {"id": "ASM-1", "result": "confirmed", "assumption": "a", "basis": "b",
                 "falsify_action": "c", "resolution": "r"},
                {"id": "ASM-2", "result": "open", "assumption": "a", "basis": "b",
                 "falsify_action": "c", "resolution": "r"}]}), encoding="utf-8")
        (self.ws / "regression-adjudicate.json").write_text(json.dumps(
            {"changed_areas": ["x"], "candidates": [
                {"id": "RG-1", "status": "executed", "basis": "b"},
                {"id": "RG-2", "status": "partially_executed", "basis": "b"},
                {"id": "RG-3", "status": "not_executed", "basis": "b"}]}), encoding="utf-8")
        (self.ws / "verdict-check.json").write_text(json.dumps(
            {"phase_ceiling": "待核实", "limitations": [], "verdict_allowed": True}), encoding="utf-8")
        (self.ws / "验收报告.md").write_text(
            "共 2 条未闭环产品缺陷\n需求问题（1 条\n3 条裁决条目\n"
            "1 open / 1 结算\n回归影响面 | 1 已执行 / 1 部分执行 / 1 未执行\n"
            "broken 1 / held 1 / blocked 1\n可证伪假设（3 条已采集记录）\n",
            encoding="utf-8")
        (self.ws / "验收报告.html").write_text(
            "裁决条目共 3 条，其中确认缺陷 2 条。2 条产品缺陷", encoding="utf-8")

    def test_current_reports_are_consistent(self):
        result = rc.check(self.ws)
        self.assertTrue(result["ok"], result["mismatches"])
        self.assertEqual(result["checked"], 9)

    def test_mutating_assumption_result_reports_mismatch(self):
        payload = json.loads((self.ws / "assumptions-adjudicate.json").read_text(encoding="utf-8"))
        payload["items"][0]["result"] = "open"
        (self.ws / "assumptions-adjudicate.json").write_text(json.dumps(payload), encoding="utf-8")
        result = rc.check(self.ws)
        self.assertFalse(result["ok"])
        self.assertTrue(any(m["key"] == "assumption_split_md" for m in result["mismatches"]))


class RendererFirstScreenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.ledger = self.folder / "ledger.csv"
        with self.ledger.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["view", "id", "action", "risk", "status"])
            w.writeheader()
            w.writerow({"view": "功能", "id": "OBS-1", "action": "复核",
                        "risk": "high", "status": "FAIL"})
        self.gate = self.folder / "gate.json"
        self.gate.write_text(json.dumps({"gate": {"verdict_ceiling": "待核实",
                                                  "ready_pending": 0,
                                                  "missing_views": []}}, ensure_ascii=False),
                             encoding="utf-8")
        self.findings = self.folder / "findings.jsonl"
        self.findings.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in [
            _finding(id="BUG-1", ac_ref="AC-03"),
            _finding(id="BUG-2", ac_ref="AC-04"),
        ]), encoding="utf-8")

    def _render(self, output, **extra):
        args = type("Args", (), {
            "output": str(output), "title": "验收报告", "subject": "站",
            "dataset": [f"桌面::{self.ledger}::{self.gate}"],
            "screenshot": [], "performance": [], "lighthouse": [],
            "evidence_dir": None, "summary": None,
            "adjudication": str(self.findings), "screenshot_placement": "section",
            "note": [],
        })()
        for key, value in extra.items():
            setattr(args, key, value)
        document, count, findings = rrh.build(args)
        Path(output).write_text(document, encoding="utf-8")
        return document

    def test_first_screen_has_gate_ceiling_and_business_verdict(self):
        page = self._render(self.folder / "report.html")
        self.assertIn("门禁技术结论上限", page)
        self.assertIn("实测范围业务裁决", page)
        self.assertIn("不通过（已证伪必选验收 2 项（AC-03、AC-04） / E1 产品缺陷 2 条）", page)
        self.assertIn("两者口径不同", page)

    def test_per_finding_screenshot_is_placed_under_defect(self):
        shot = self.folder / "BUG-1.png"
        import base64
        shot.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8AAAwAB/AL+2QAAAABJRU5ErkJggg=="))
        page = self._render(
            self.folder / "report2.html",
            screenshot=[f"{shot}::BUG-1 证据截图::说明", f"{shot}::未编号截图::说明"],
            screenshot_placement="per_finding")
        self.assertNotIn("<h2>三、视觉证据</h2>", page)
        self.assertIn("三、视觉证据（未匹配条目的截图）", page)
        before_bug2 = page.split("<h3>BUG-2")[0]
        self.assertIn("class='shot'", before_bug2.split("<h3>BUG-1")[-1])
        self.assertIn("裁决条目共 2 条，其中确认缺陷 2 条", page)

    def test_missing_dataset_column_error_names_field(self):
        bad = self.folder / "bad.csv"
        bad.write_text("view,id,action\n功能,OBS-1,复核\n", encoding="utf-8-sig")
        with self.assertRaises(ValueError) as ctx:
            rrh.read_ledger(bad, "台账")
        self.assertIn("缺少列", str(ctx.exception))
        self.assertIn("risk", str(ctx.exception))
        self.assertIn("status", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx2:
            rrh.parse_triple("a::b", "--dataset")
        self.assertIn("3 段", str(ctx2.exception))
        self.assertIn("示例", str(ctx2.exception))


class ScreenshotBudgetTests(unittest.TestCase):
    def test_budget_grows_with_defects_and_keeps_floor(self):
        self.assertEqual(db.shot_budget(0), 8)
        self.assertEqual(db.shot_budget(11), 13)
        self.assertEqual(db.shot_budget(20), 22)

    def test_total_bytes_still_rejected(self):
        budget = {"count": 0, "bytes": db.MAX_SHOTS_TOTAL, "limit": 100}
        import base64
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8AAAwAB/AL+2QAAAABJRU5ErkJggg==")
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.write(png)
        tmp.close()
        src, why = db._image_uri(tmp.name, Path(tmp.name).parent, budget)
        self.assertIsNone(src)
        self.assertIn("总字节", why)
        Path(tmp.name).unlink()


class DeliveryBindingAttemptLevelTests(unittest.TestCase):
    def test_observation_table_binds_by_attempt_id(self):
        import delivery_ledger_binding as s10
        import execution_ledger as el
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
            ctx = {"target_url": "https://example.invalid/test", "environment": "test",
                   "application_version": "v1", "role_scope": ["tester"],
                   "feature_flags": {}, "dependency_mode": "sandbox"}
            ws = root / "ledger-r1"
            el.initialize(str(ws), design, ctx, "R1", [])
            evidence = root / "ev.txt"
            evidence.write_text("evidence", encoding="utf-8")
            el.begin(str(ws), design, ctx, "OBS-1", "TC-NAME-001", "fixture action")
            el.finish(str(ws), design, ctx, "OBS-1", "PASS", "ok", [str(evidence)],
                      [{"check": "项目重新打开后的名称", "actual": "ok", "matched": True}],
                      "none", [], "cleanup")
            csv_path = root / "执行结果表.csv"
            csv_path.write_text("view,id,action,risk,status\nTC-NAME-001,OBS-1,打开,high,PASS\n"
                                "TC-NAME-002,OBS-2,打开,high,NOT_RUN\n", encoding="utf-8-sig")
            result = s10.check(str(csv_path), str(ws / "events.jsonl"))
            self.assertEqual(result.get("binding_scope"), "attempt")
            self.assertEqual(result.get("missing"), [])
            self.assertEqual(result.get("status_mismatched"), [])

    def test_observation_table_status_mismatch_detected(self):
        import delivery_ledger_binding as s10
        import execution_ledger as el
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
            ctx = {"target_url": "https://example.invalid/test", "environment": "test",
                   "application_version": "v1", "role_scope": ["tester"],
                   "feature_flags": {}, "dependency_mode": "sandbox"}
            ws = root / "ledger-r1"
            el.initialize(str(ws), design, ctx, "R1", [])
            evidence = root / "ev.txt"
            evidence.write_text("evidence", encoding="utf-8")
            el.begin(str(ws), design, ctx, "OBS-1", "TC-NAME-001", "fixture action")
            el.finish(str(ws), design, ctx, "OBS-1", "FAIL", "bad", [str(evidence)],
                      [{"check": "项目重新打开后的名称", "actual": "bad", "matched": False}],
                      "unknown", [], "cleanup")
            csv_path = root / "执行结果表.csv"
            csv_path.write_text("view,id,status\nTC-NAME-001,OBS-1,PASS\n", encoding="utf-8-sig")
            result = s10.check(str(csv_path), str(ws / "events.jsonl"))
            self.assertTrue(result.get("status_mismatched"))


class SpecConflictTests(unittest.TestCase):
    def test_review_check_accepts_and_rejects_spec_conflicts(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "review_check", ROOT / "skills" / "requirement-review" / "scripts" / "review_check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        errors, _ = module.check_spec_conflicts([
            {"id": "SC-01", "type": "spec_conflict", "area": "§2.6 vs §2.1",
             "conflict": "字符保真与统一拦截边界冲突", "priority": "high"}])
        self.assertEqual(errors, [])
        bad, _ = module.check_spec_conflicts([{"id": "SC-01", "type": "other",
                                               "area": "a", "conflict": "c", "priority": "high"}])
        self.assertTrue(bad)

    def test_render_review_outputs_spec_conflicts_section(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "render_review", ROOT / "skills" / "requirement-review" / "scripts" / "render_review.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        data = {"requirement": {"id": "REQ-01", "title": "T"},
                "requirements": [], "features": [], "acceptance": [], "modules": [],
                "blocking": [], "pending": [], "verification_suggestions": [],
                "coverage_gaps": [], "go_ahead": [], "not_reviewed": [],
                "spec_conflicts": [{"id": "SC-01", "type": "spec_conflict",
                                    "area": "a", "conflict": "c", "priority": "high"}]}
        text = module.render(data)
        self.assertIn("规格冲突（1）", text)
        self.assertIn("SC-01", text)


if __name__ == "__main__":
    unittest.main()
