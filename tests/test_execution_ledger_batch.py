"""D8：批次台账（begin-batch / record-batch）与自主模式豁免抑制。"""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "execution_ledger.py"


class BatchLedgerTests(unittest.TestCase):
    def setUp(self):
        if not SCRIPT.exists():
            self.fail("Missing feature: scripts/execution_ledger.py")
        spec = importlib.util.spec_from_file_location("execution_ledger", SCRIPT)
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.workspace = self.folder / "run"
        self.design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
        self.context = {"target_url": "https://example.invalid/test", "environment": "test",
                        "application_version": "build-1", "feature_flags": {"rename": True},
                        "role_scope": ["editor"], "dependency_mode": "sandbox"}
        self.evidence = self.folder / "observations.txt"
        self.evidence.write_text("Teaching fixture, not actual Web evidence", encoding="utf-8")
        self.tool.initialize(self.workspace, self.design, self.context, "ROUND-BATCH", [])

    def result(self, case_id="TC-NAME-001", attempt_id="ATT-B1", batch_id="BATCH-1",
               status="PASS", **overrides):
        item = {
            "batch_id": batch_id,
            "attempt_id": attempt_id,
            "case_id": case_id,
            "status": status,
            "actual": "Observed fixture result",
            "evidence_paths": [str(self.evidence)],
            "assertions": [{"check": "项目重新打开后的名称", "actual": "新名称",
                            "matched": status == "PASS"}],
            "cause": "none",
            "bug_ids": [],
            "cleanup": "No real remote data created",
        }
        item.update(overrides)
        return item

    def declare(self, batch_id="BATCH-1", cases=None, probes=None):
        plan = {"batch_id": batch_id}
        if cases is None and probes is None:
            probes = ["P-01"]
        if cases is not None:
            plan["cases"] = cases
        if probes is not None:
            plan["probes"] = probes
        return self.tool.begin_batch(self.workspace, self.design, self.context, plan)

    def test_begin_batch_returns_id_and_records_declaration(self):
        out = self.declare(probes=["P-01", "P-02"])
        self.assertEqual(out["batch_id"], "BATCH-1")
        self.assertEqual(out["probes"], 2)
        events = self.tool.read_batch_events(self.workspace)
        self.assertEqual([e["batch_id"] for e in events], ["BATCH-1"])
        self.assertEqual(events[0]["probes"], ["P-01", "P-02"])

    def test_begin_batch_rejects_unknown_case_and_duplicate(self):
        with self.assertRaises(ValueError):
            self.declare(cases=[{"case_id": "TC-MISSING"}])
        self.declare()
        with self.assertRaises(ValueError):
            self.declare()

    def test_record_batch_writes_whole_batch(self):
        self.declare(cases=[{"case_id": "TC-NAME-001"}, {"case_id": "TC-NAME-002"}])
        out = self.tool.record_batch(self.workspace, self.design, self.context, [
            self.result("TC-NAME-001", "ATT-B1"),
            self.result("TC-NAME-002", "ATT-B2"),
        ])
        self.assertEqual(out["written"], 2)
        self.assertEqual(len(self.tool.read_events(self.workspace)), 4)
        report = self.tool.summarize(self.workspace, self.design, self.context)
        self.assertEqual(report["counts"]["PASS"], 2)

    def test_one_bad_entry_rejects_entire_batch(self):
        self.declare(cases=[{"case_id": "TC-NAME-001"}, {"case_id": "TC-NAME-002"}])
        bad = self.result("TC-NAME-002", "ATT-B2", evidence_paths=[])
        with self.assertRaises(ValueError) as ctx:
            self.tool.record_batch(self.workspace, self.design, self.context, [
                self.result("TC-NAME-001", "ATT-B1"), bad])
        self.assertIn("整批拒绝", str(ctx.exception))
        # 一条都不写：连 BEGIN 也不能留下半批。
        self.assertEqual(self.tool.read_events(self.workspace), [])

    def test_record_batch_without_begin_batch_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.tool.record_batch(self.workspace, self.design, self.context,
                                   [self.result()])
        self.assertIn("begin-batch", str(ctx.exception))
        self.assertEqual(self.tool.read_events(self.workspace), [])

    def test_write_true_entry_is_rejected(self):
        self.declare()
        with self.assertRaises(ValueError) as ctx:
            self.tool.record_batch(self.workspace, self.design, self.context,
                                   [self.result(write=True)])
        self.assertIn("写操作", str(ctx.exception))
        self.assertEqual(self.tool.read_events(self.workspace), [])

    def test_batch_validation_matches_finish(self):
        """批次里的坏数据（断言不覆盖设计检查）与 finish 同口径拒绝。"""
        self.declare()
        bad = self.result(assertions=[{"check": "不存在的检查", "actual": "x", "matched": True}])
        with self.assertRaises(ValueError):
            self.tool.record_batch(self.workspace, self.design, self.context, [bad])
        self.assertEqual(self.tool.read_events(self.workspace), [])

    def test_batch_rejects_case_outside_declaration(self):
        self.declare(cases=[{"case_id": "TC-NAME-001"}])
        with self.assertRaises(ValueError) as ctx:
            self.tool.record_batch(self.workspace, self.design, self.context,
                                   [self.result("TC-NAME-002", "ATT-B2")])
        self.assertIn("声明清单", str(ctx.exception))

    def test_batch_rejects_attempt_reused_across_cases(self):
        """已有 BEGIN 的 attempt 只能收尾到同一用例，不得跨 case 写合法哈希链。"""
        self.declare(cases=[{"case_id": "TC-NAME-001"}, {"case_id": "TC-NAME-002"}])
        self.tool.begin(self.workspace, self.design, self.context,
                        "ATT-SHARED", "TC-NAME-001", "手工开始的执行")
        with self.assertRaises(ValueError) as ctx:
            self.tool.record_batch(self.workspace, self.design, self.context,
                                   [self.result("TC-NAME-002", "ATT-SHARED")])
        self.assertIn("不得跨用例收尾", str(ctx.exception))
        # 拒绝后不得出现 BEGIN(A)/FINISH(B) 的串账记录。
        events = self.tool.read_events(self.workspace)
        self.assertEqual([e["kind"] for e in events], ["BEGIN"])
        # 同用例同 attempt 仍可正常批写收尾。
        out = self.tool.record_batch(self.workspace, self.design, self.context,
                                     [self.result("TC-NAME-001", "ATT-SHARED")])
        self.assertEqual(out["written"], 1)

    def test_batch_rejects_mixed_batch_ids(self):
        self.declare()
        self.declare("BATCH-2")
        with self.assertRaises(ValueError) as ctx:
            self.tool.record_batch(self.workspace, self.design, self.context, [
                self.result("TC-NAME-001", "ATT-B1", batch_id="BATCH-1"),
                self.result("TC-NAME-002", "ATT-B2", batch_id="BATCH-2")])
        self.assertIn("只能写一个批次", str(ctx.exception))


class WaiverSuppressionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("execution_ledger", SCRIPT)
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
        self.context = {"target_url": "https://example.invalid/test", "environment": "test",
                        "application_version": "build-1", "feature_flags": {},
                        "role_scope": ["editor"], "dependency_mode": "replay"}

    def test_autonomous_mode_suppresses_waiver_but_records_it(self):
        workspace = self.folder / "auto"
        baseline = self.tool.initialize(
            workspace, self.design, self.context, "ROUND-AUTO", [],
            adversarial_waiver="纯只读小任务", phase_state={"mode": "autonomous"})
        gate = baseline["gate_precondition"]
        self.assertTrue(baseline["autonomous_mode"])
        self.assertEqual(gate["adversarial_waiver_suppressed"], "纯只读小任务")
        self.assertNotIn("adversarial_waiver", gate)
        self.assertEqual(gate["adversarial_state"], "missing")

    def test_gated_mode_keeps_waiver_behavior(self):
        workspace = self.folder / "gated"
        baseline = self.tool.initialize(
            workspace, self.design, self.context, "ROUND-GATED", [],
            adversarial_waiver="纯只读小任务", phase_state={"mode": "gated"})
        gate = baseline["gate_precondition"]
        self.assertFalse(baseline["autonomous_mode"])
        self.assertEqual(gate["adversarial_state"], "waived")
        self.assertNotIn("adversarial_waiver_suppressed", gate)


if __name__ == "__main__":
    unittest.main()
