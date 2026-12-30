"""裁决交付链路的准出用例：校验→渲染→收尾共用同一份结构化裁决。

来源：1037802 轮复盘。该轮的裁决记录只有分类与等级，缺陷现象/复现步骤/预期/实际
整块缺失，报告只给计数，交付后被外部追问补出；台账还引用了与本轮采集无关的证据
截图（错账）。本文件锁定四类准出场景：

1. 真实交付入口——adjudicate 阶段 complete --findings：结构违规拒绝收尾，
   干净条目放行并留痕；
2. 字段与证据缺失——确认缺陷缺四要素/证据等级逐项拦截；空等级不再被
   `if grade and grade != "E1"` 放过；
3. 旧格式读取——完全缺四要素字段的条目按 notice 兼容披露，不静默放行也不阻断；
4. 证据归因回放——evidence_refs 引用与本轮采集无关的文件必须被
   evidence_unattributed 拦截。

渲染侧（render_report_html.py --adjudication）：确认缺陷逐条呈现四要素与证据，
缺字段显式标注「未提供」，不静默省略；未提供裁决文件时该节不出现。
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase_gate as pg  # noqa: E402

RENDER_SCRIPT = ROOT / "scripts" / "render_report_html.py"


def finding(**overrides):
    base = {"id": "BUG-1", "classification": "product_defect",
            "evidence_refs": ["evidence/shot-01.png"],
            "basis": ["observed_ui"], "source": "observed",
            "evidence_grade": "E1", "page_observed": True,
            "symptom": "提交后列表出现重复行",
            "reproduction_steps": ["打开列表页", "提交一次表单", "观察列表"],
            "expected": "列表新增 1 行",
            "actual": "列表新增 2 行"}
    base.update(overrides)
    return base


def codes(violations):
    return [v["code"] for v in violations]


class AdjudicationRuleTests(unittest.TestCase):
    def test_missing_evidence_grade_is_blocked(self):
        """空等级不得按缺陷放行：旧写法 `if grade and grade != "E1"` 会绕过本条。"""
        violations = pg.check_adjudications([finding(evidence_grade=None)])
        self.assertIn("defect_grade_missing", codes(violations))
        violations = pg.check_adjudications([finding(evidence_grade="")])
        self.assertIn("defect_grade_missing", codes(violations))
        field_absent = {k: v for k, v in finding().items() if k != "evidence_grade"}
        self.assertIn("defect_grade_missing", codes(pg.check_adjudications([field_absent])))

    def test_low_grade_still_blocked(self):
        self.assertIn("defect_grade_too_low",
                      codes(pg.check_adjudications([finding(evidence_grade="E2")])))

    def test_partial_narrative_fields_are_blocked_per_field(self):
        """只缺一部分 = 新格式没填完，逐缺字段拦截，不按旧格式放过。"""
        incomplete = {k: v for k, v in finding().items()
                      if k not in ("expected", "actual")}
        violations = pg.check_adjudications([incomplete])
        self.assertIn("defect_missing_field", codes(violations))
        self.assertEqual({v["field"] for v in violations
                          if v["code"] == "defect_missing_field"},
                         {"expected", "actual"})

    def test_empty_narrative_values_are_blocked(self):
        violations = pg.check_adjudications([finding(expected="  ", symptom=None)])
        fields = {v["field"] for v in violations
                  if v["code"] == "defect_missing_field"}
        self.assertEqual(fields, {"symptom", "expected"})

    def test_empty_reproduction_steps_are_blocked(self):
        violations = pg.check_adjudications([finding(reproduction_steps=[])])
        self.assertIn("defect_missing_field", codes(violations))

    def test_legacy_format_is_notice_not_blocking(self):
        """完全不含四要素字段的条目按旧格式披露（notice），不阻断也不静默。"""
        legacy = {k: v for k, v in finding().items()
                  if k not in pg.DEFECT_NARRATIVE_FIELDS}
        violations = pg.check_adjudications([legacy])
        self.assertIn("legacy_adjudication_format", codes(violations))
        notice = [v for v in violations if v["code"] == "legacy_adjudication_format"][0]
        self.assertTrue(notice.get("notice"))

    def test_clean_defect_passes(self):
        self.assertEqual(pg.check_adjudications([finding()]), [])

    def test_non_defect_without_narrative_is_untouched(self):
        record = {k: v for k, v in finding().items()
                  if k not in pg.DEFECT_NARRATIVE_FIELDS}
        record["classification"] = "not_a_defect"
        self.assertEqual(pg.check_adjudications([record]), [])


class EvidenceAttributionTests(unittest.TestCase):
    """1037802 证据归因回放：引用与本轮采集无关的证据必须被拦下。"""

    COLLECTION = [
        {"id": "OBS-1", "collection_state": "collected",
         "evidence_paths": ["evidence/kaoqing-pdf.png", "evidence/docx-render.png"]},
    ]

    def test_unrelated_evidence_ref_is_blocked(self):
        """引用另一任务的截图（如 SQL 错误截图）——台账会带着不属于自己的证据过门。"""
        bad = finding(id="BUG-X",
                      evidence_refs=["evidence/other-task-sql-error.png"])
        violations = pg.check_adjudications([bad], collection_records=self.COLLECTION)
        self.assertIn("evidence_unattributed", codes(violations))

    def test_record_id_and_registered_paths_are_attributable(self):
        refs_ok = finding(evidence_refs=["OBS-1", "evidence/kaoqing-pdf.png",
                                         "docx-render.png"])
        self.assertEqual(pg.check_adjudications([refs_ok],
                                                collection_records=self.COLLECTION), [])

    def test_attribution_skipped_without_collection(self):
        """未提供采集记录时归因通道不运行（不能凭空判错账）。"""
        bad = finding(evidence_refs=["evidence/anywhere.png"])
        self.assertEqual(pg.check_adjudications([bad]), [])


class AdjudicateCompleteWiringTests(unittest.TestCase):
    """裁决收尾消费结构化裁决：违规拒绝收尾、干净条目放行留痕、缺失记 not_provided。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.handoff_dir = self.folder / "handoff"
        self.handoff_dir.mkdir()
        self.state_path = self.folder / "phase-state.json"
        self.state = pg.init_state(self.state_path, "TASK-1", "SESS-1",
                                   pg.ROUTING["plan"]["model_class"],
                                   pg.ROUTING["plan"]["model_hint"])
        self.collection_file = self.folder / "collection.jsonl"
        self.collection_file.write_text(
            json.dumps({"id": "OBS-1", "collection_state": "collected",
                        "action_sequence": [{"step": 1, "action": "click", "target": "提交"}],
                        "evidence_paths": ["evidence/shot-01.png"],
                        "observed": {"page": "提示已保存"}}, ensure_ascii=False),
            encoding="utf-8")

    def _write_findings(self, name, findings):
        path = self.folder / name
        path.write_text("\n".join(json.dumps(item, ensure_ascii=False)
                                  for item in findings), encoding="utf-8")
        return str(path)

    def _reach_adjudicate(self):
        session_plan = "SESS-1"
        pg.start(self.state, "plan", session_plan)
        pg.complete(self.state, "plan", session=session_plan)
        artifacts = []
        for name in ("review-result.json", "cases-demo.json", "adversarial-plan.json"):
            path = self.folder / name
            path.write_text("{}", encoding="utf-8")
            artifacts.append(str(path))
        pg.submit(self.state, "execute", session=session_plan,
                  artifacts=artifacts, model_class=pg.ROUTING["execute"]["model_class"],
                  model_name=pg.ROUTING["execute"]["model_hint"])
        pg.checkpoint(self.state, "plan", self.handoff_dir, session=session_plan)
        exec_session = f"SESS-{pg.PHASES.index('execute') + 1}"
        token = self.state["phases"]["plan"]["handoff"]["token"]
        confirm = json.loads(Path(self.state["phases"]["plan"]["handoff"]["json"]).read_text(
            encoding="utf-8"))["confirm_text"]
        pg.resume(self.state, "execute", exec_session, confirm,
                  pg.ROUTING["execute"]["model_class"], pg.ROUTING["execute"]["model_hint"])
        pg.start(self.state, "execute", exec_session)
        pg.complete(self.state, "execute", session=exec_session,
                    attack_coverage={"verdict_ceiling": "通过", "gaps": [],
                                     "attack_density": 0.4},
                    exploration={"verdict_ceiling": "通过", "ready_pending": 0,
                                 "missing_views": [], "failed_items": [],
                                 "traversal_recorded": True,
                                 "mandatory_attributes": {"security": "covered",
                                                          "compatibility": "covered",
                                                          "copy": "covered"},
                                 "message": "夹具"},
                    collection=str(self.collection_file), ui_handoff="not_applicable")
        pg.submit(self.state, "adjudicate", session=exec_session,
                  model_class=pg.ROUTING["adjudicate"]["model_class"],
                  model_name=pg.ROUTING["adjudicate"]["model_hint"])
        pg.checkpoint(self.state, "execute", self.handoff_dir, session=exec_session)
        adj_session = f"SESS-{pg.PHASES.index('adjudicate') + 1}"
        token = self.state["phases"]["execute"]["handoff"]["token"]
        confirm = json.loads(Path(self.state["phases"]["execute"]["handoff"]["json"]).read_text(
            encoding="utf-8"))["confirm_text"]
        pg.resume(self.state, "adjudicate", adj_session, confirm,
                  pg.ROUTING["adjudicate"]["model_class"], pg.ROUTING["adjudicate"]["model_hint"])
        pg.start(self.state, "adjudicate", adj_session)
        return adj_session

    def test_violating_findings_block_complete(self):
        session = self._reach_adjudicate()
        bad_path = self._write_findings("bad.jsonl", [
            finding(),  # 干净
            {k: v for k, v in finding(id="BUG-2").items() if k != "expected"},
        ])
        with self.assertRaises(ValueError) as ctx:
            pg.complete(self.state, "adjudicate", session=session,
                        findings=bad_path)
        self.assertIn("结构违规", str(ctx.exception))
        self.assertIn("defect_missing_field", str(ctx.exception))
        self.assertEqual(self.state["phases"]["adjudicate"]["status"], "in_progress",
                         "拒绝收尾不得改变阶段状态")

    def test_clean_findings_complete_and_leave_trace(self):
        session = self._reach_adjudicate()
        good_path = self._write_findings("good.jsonl", [finding()])
        pg.complete(self.state, "adjudicate", session=session, findings=good_path,
                    collection=str(self.collection_file))
        entry = self.state["phases"]["adjudicate"]["findings"]
        self.assertEqual(entry["state"], "provided")
        self.assertEqual(entry["records"], 1)
        self.assertEqual(entry["evidence_attribution"], "checked")
        self.assertEqual(entry["notices"], [])

    def test_findings_without_collection_record_attribution_not_run(self):
        session = self._reach_adjudicate()
        good_path = self._write_findings("good.jsonl", [finding()])
        pg.complete(self.state, "adjudicate", session=session, findings=good_path)
        entry = self.state["phases"]["adjudicate"]["findings"]
        self.assertEqual(entry["state"], "provided")
        self.assertEqual(entry["evidence_attribution"], "not_run")

    def test_missing_findings_recorded_not_provided(self):
        session = self._reach_adjudicate()
        pg.complete(self.state, "adjudicate", session=session)
        entry = self.state["phases"]["adjudicate"]["findings"]
        self.assertEqual(entry["state"], "not_provided")

    def test_collection_without_findings_is_rejected(self):
        session = self._reach_adjudicate()
        with self.assertRaises(ValueError) as ctx:
            pg.complete(self.state, "adjudicate", session=session,
                        collection=str(self.collection_file))
        self.assertIn("--collection", str(ctx.exception))

    def test_execute_only_args_rejected_on_adjudicate(self):
        session = self._reach_adjudicate()
        with self.assertRaises(ValueError):
            pg.complete(self.state, "adjudicate", session=session, ui_handoff="not_applicable")


class RenderAdjudicationSectionTests(unittest.TestCase):
    """渲染侧：--adjudication 逐条呈现缺陷详情；缺字段显式标注；不提供时节缺席。"""

    COLUMNS = ["view", "id", "action", "risk", "status"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def _dataset(self):
        import csv
        ledger = self.folder / "ledger.csv"
        with ledger.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.COLUMNS)
            writer.writeheader()
            writer.writerow({"view": "功能", "id": "OBS-1", "action": "复核",
                             "risk": "high", "status": "PASS"})
        gate = self.folder / "gate.json"
        gate.write_text(json.dumps({"gate": {"verdict_ceiling": "通过",
                                             "ready_pending": 0,
                                             "missing_views": []}},
                                   ensure_ascii=False), encoding="utf-8")
        return f"桌面::{ledger}::{gate}"

    def _run(self, output, *extra):
        cmd = [sys.executable, str(RENDER_SCRIPT), "--output", str(output),
               "--title", "验收报告", "--dataset", self._dataset(), *extra]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")

    def _write_findings(self, name, findings):
        path = self.folder / name
        path.write_text("\n".join(json.dumps(item, ensure_ascii=False)
                                  for item in findings), encoding="utf-8")
        return str(path)

    def test_defect_details_rendered_per_finding(self):
        path = self._write_findings("findings.jsonl", [finding()])
        output = self.folder / "report.html"
        result = self._run(output, "--adjudication", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        page = output.read_text(encoding="utf-8")
        self.assertIn("裁决条目与缺陷详情", page)
        self.assertIn("提交后列表出现重复行", page)
        self.assertIn("打开列表页", page)
        self.assertIn("列表新增 1 行", page)
        self.assertIn("列表新增 2 行", page)
        self.assertIn("evidence/shot-01.png", page)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["adjudication_records"], 1)

    def test_missing_field_marked_not_silently_omitted(self):
        incomplete = {k: v for k, v in finding(id="BUG-2").items() if k != "actual"}
        path = self._write_findings("partial.jsonl", [incomplete])
        output = self.folder / "report.html"
        result = self._run(output, "--adjudication", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        page = output.read_text(encoding="utf-8")
        self.assertIn("裁决条目未提供该字段", page)

    def test_section_absent_without_adjudication(self):
        output = self.folder / "report.html"
        result = self._run(output)
        self.assertEqual(result.returncode, 0, result.stderr)
        page = output.read_text(encoding="utf-8")
        self.assertNotIn("裁决条目与缺陷详情", page)
        summary = json.loads(result.stdout)
        self.assertIsNone(summary["adjudication_records"])

    def test_jsonl_and_json_array_both_accepted(self):
        array_path = self.folder / "findings.json"
        array_path.write_text(json.dumps([finding()], ensure_ascii=False),
                              encoding="utf-8")
        output = self.folder / "report.html"
        result = self._run(output, "--adjudication", str(array_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("裁决条目与缺陷详情", output.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
