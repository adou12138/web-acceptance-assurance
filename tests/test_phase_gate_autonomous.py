"""D8：phase_gate 自主模式（--mode autonomous）与放行记录诚实性。"""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "phase_gate.py"


class AutonomousPhaseGateTests(unittest.TestCase):
    def setUp(self):
        if not SCRIPT.exists():
            self.fail("Missing scripts/phase_gate.py")
        spec = importlib.util.spec_from_file_location("phase_gate", SCRIPT)
        self.pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pg)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.state_path = self.folder / "phase-state.json"
        self.state = self.pg.init_state(
            self.state_path, "TASK-AUTO", "SESS-1",
            self.pg.ROUTING["plan"]["model_class"],
            self.pg.ROUTING["plan"]["model_hint"], mode="autonomous")
        self.artifacts = self._artifacts()

    def _artifacts(self):
        made = []
        for name in ("review-result.json", "cases-demo.json", "adversarial-plan.json"):
            path = self.folder / name
            path.write_text("{}", encoding="utf-8")
            made.append(str(path))
        return made

    def clean_collection(self):
        path = self.folder / "collection.jsonl"
        record = {"id": "OBS-1", "collection_state": "collected",
                  "action_sequence": [{"step": 1, "action": "click", "target": "提交"}],
                  "evidence_paths": ["evidence/step1.png"],
                  "observed": {"page": "提示已保存"}}
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def full_delivery_manifest(self):
        """adjudicate 收尾用的真实统一交付清单（12 项角色齐备）。"""
        (self.folder / "ledger-r1").mkdir(exist_ok=True)
        for name, content in (
                ("findings.jsonl", "[]\n"),
                ("裁决结果.csv", "id,classification\n"),
                ("验收报告.md", "# 验收报告\n"),
                ("ledger-summary.json", "{}"),
                ("attack-coverage.csv", "surf_id,status\n"),
                ("ledger-r1/events.jsonl", "{}\n")):
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(
            "delivery_bundle", ROOT / "scripts" / "delivery_bundle.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.build(str(self.folder))["manifest_path"]

    def check(self):
        return self.pg.check_verdict(
            self.state,
            assumptions={"reviewed": True, "items": []},
            regression={"changed_areas": ["AI 主页整页替换"],
                        "candidates": [{"id": "RG-01", "basis": "旧会话列表渲染"}]})

    def test_init_records_autonomous_mode_and_executor_approval(self):
        out = self.pg.status(self.state)
        self.assertEqual(out["mode"], "autonomous")
        approval = self.state["phases"]["plan"]["approval"]
        self.assertEqual(approval["by"], "executor")
        self.assertIs(approval["verified"], False)
        self.assertEqual(approval["mode"], "task_start")

    def test_default_mode_is_gated(self):
        other = self.folder / "gated.json"
        state = self.pg.init_state(other, "TASK-GATED", "SESS-1")
        self.assertEqual(state["mode"], "gated")
        self.assertEqual(self.pg.status(state)["mode"], "gated")

    def test_legacy_state_without_mode_loads_as_gated(self):
        path = self.folder / "legacy.json"
        state = self.pg.init_state(path, "TASK-LEGACY", "SESS-1")
        state.pop("mode")
        self.pg.save(path, state)  # 按旧摘要口径写回
        loaded = self.pg.load(path)
        self.assertEqual(loaded["mode"], "gated")

    def test_hand_editing_mode_is_detected(self):
        path = self.folder / "tampered.json"
        state = self.pg.init_state(path, "TASK-TAMPER", "SESS-1")
        state["mode"] = "autonomous"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self.pg.load(path)
        self.assertIn("不可信", str(ctx.exception))

    def test_autonomous_submit_execute_needs_no_resume_or_checkpoint(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class="fast", model_name="GLM-5.3-Flash high")
        entry = self.state["phases"]["execute"]
        self.assertEqual(entry["status"], "approved")
        self.assertEqual(entry["approval"]["by"], "executor")
        self.assertEqual(entry["approval"]["mode"], "autonomous")
        self.assertIs(entry["approval"]["verified"], False)
        self.assertIsNone(self.state["awaiting_session_for"])
        # 同一会话直接开始，不需要新会话、确认码或 resume。
        self.pg.start(self.state, "execute", "SESS-1")
        self.assertEqual(entry["status"], "in_progress")

    def test_autonomous_can_submit_execute_right_after_init(self):
        """任务字面要求：init 后直接 submit execute，不先跑 plan 的 start/complete。"""
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class="fast")
        self.assertEqual(self.state["phases"]["plan"]["status"], "done")
        self.assertEqual(self.state["phases"]["execute"]["status"], "approved")
        self.assertIsNone(self.state["awaiting_session_for"])
        self.pg.start(self.state, "execute", "SESS-1")

    def test_autonomous_direct_submit_still_requires_plan_artifacts(self):
        with self.assertRaises(ValueError) as ctx:
            self.pg.submit(self.state, "execute", session="SESS-1", model_class="fast")
        self.assertIn("交接产物缺", str(ctx.exception))
        # 拒绝时不留下“plan 已 done”的半截状态。
        self.assertEqual(self.state["phases"]["plan"]["status"], "approved")

    def test_autonomous_full_flow_unlocks_verdict_without_resume(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class="fast")
        self.pg.start(self.state, "execute", "SESS-1")
        self.pg.complete(
            self.state, "execute", session="SESS-1",
            attack_coverage={"verdict_ceiling": "通过", "gaps": [], "attack_density": 0.4},
            exploration={"verdict_ceiling": "通过", "ready_pending": 0, "missing_views": [],
                         "failed_items": [], "traversal_recorded": True,
                         "mandatory_attributes": {"security": "covered",
                                                  "compatibility": "covered",
                                                  "copy": "covered"},
                         "message": "无未消费候选、必查视角均有记录且含控件遍历条目"},
            collection=self.clean_collection(), ui_handoff="not_applicable")
        self.pg.submit(self.state, "adjudicate", session="SESS-1",
                       model_class="strong-reasoning")
        self.pg.start(self.state, "adjudicate", "SESS-1")
        self.pg.complete(self.state, "adjudicate", session="SESS-1",
                         delivery=self.full_delivery_manifest())
        check = self.check()
        self.assertTrue(check["verdict_allowed"], check["reasons"])
        self.assertIsNone(check["phase_ceiling"])
        self.assertEqual(check["mode"], "autonomous")
        # 自主模式只做披露，不压制结论。
        self.assertTrue(any(w["code"] == "autonomous_mode" for w in check["warnings"]))
        self.assertIsNone(self.state["awaiting_session_for"])

    def test_autonomous_still_rejects_judgement_in_collection(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class="fast")
        self.pg.start(self.state, "execute", "SESS-1")
        dirty = self.folder / "dirty.jsonl"
        dirty.write_text(json.dumps({"id": "OBS-1", "collection_state": "collected",
                                     "verdict": "PASS",
                                     "evidence_paths": ["x"]}), encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self.pg.complete(self.state, "execute", session="SESS-1",
                             collection=str(dirty))
        self.assertIn("结构违规", str(ctx.exception))
        self.assertEqual(self.state["phases"]["execute"]["status"], "in_progress")

    def test_adjudication_honesty_check_still_rejects_forbidden_sources(self):
        violations = self.pg.check_adjudications([{
            "id": "F-1", "classification": "product_defect",
            "evidence_refs": ["obs-1"], "basis": ["script_inferred"],
            "source": "script_completed", "page_behavior_completed_by_script": True}])
        codes = {v["code"] for v in violations}
        self.assertIn("no_observed_basis", codes)
        self.assertIn("forbidden_source", codes)
        self.assertIn("script_completed_behavior", codes)


class GatedApprovalRecordTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("phase_gate", SCRIPT)
        self.pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pg)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.state_path = self.folder / "phase-state.json"
        self.handoff_dir = self.folder / "handoff"
        self.handoff_dir.mkdir()
        self.state = self.pg.init_state(self.state_path, "TASK-GATED", "SESS-1")
        self.artifacts = []
        for name in ("review-result.json", "cases-demo.json", "adversarial-plan.json"):
            path = self.folder / name
            path.write_text("{}", encoding="utf-8")
            self.artifacts.append(str(path))

    def test_resume_records_user_declared_unverified(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class="fast")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        token = self.state["phases"]["plan"]["handoff"]["token"]
        handoff_data = json.loads((self.handoff_dir / "handoff-plan.json").read_text(encoding="utf-8"))
        self.pg.resume(self.state, "execute", "SESS-2", handoff_data["confirm_text"], "fast")
        approval = self.state["phases"]["execute"]["approval"]
        self.assertEqual(approval["by"], "user_declared")
        self.assertIs(approval["verified"], False)
        self.assertEqual(approval["mode"], "cross_session")

    def test_gated_submit_still_waits_for_approval(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class="fast")
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")
        with self.assertRaises(ValueError):
            self.pg.start(self.state, "execute", "SESS-1")


if __name__ == "__main__":
    unittest.main()
