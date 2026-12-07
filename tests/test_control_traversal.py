"""control_traversal.py 的 --attack-surface 入参契约与向后兼容。

消费 attack-surface.json 的 controls 段生成遍历清单；不给 --attack-surface 时
原有的 --inventory/--observed 行为不变。
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "control_traversal.py"
FIXTURE = ROOT / "tests" / "fixtures" / "attack-surface-sample.json"


def load_module():
    spec = importlib.util.spec_from_file_location("control_traversal", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ControlTraversalAttackSurface(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "缺少 scripts/control_traversal.py")
        self.module = load_module()
        self.surface = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_controls_become_inventory(self):
        inventory = self.module.inventory_from_attack_surface(self.surface)
        self.assertEqual(len(inventory["controls"]), len(self.surface["controls"]))
        self.assertEqual(inventory["page"], self.surface["page"]["url"])
        self.assertEqual(inventory["controls"][0]["control_id"], "CTL-01")
        self.assertEqual(inventory["controls"][0]["element"], "#kw")
        self.assertEqual(inventory["controls"][0]["kind"], "search")
        self.assertEqual([row["control_id"] for row in inventory["controls"]],
                         [f"CTL-{index:02d}" for index in range(1, len(inventory["controls"]) + 1)])

    def test_duplicate_selector_is_collapsed(self):
        surface = {"controls": [{"selector": "#save", "tag": "button"},
                                {"selector": "#save", "tag": "button"},
                                {"selector": "#cancel", "tag": "button"}]}
        inventory = self.module.inventory_from_attack_surface(surface)
        self.assertEqual([row["element"] for row in inventory["controls"]], ["#save", "#cancel"])

    def test_unobserved_controls_are_gaps(self):
        inventory = self.module.inventory_from_attack_surface(self.surface)
        result = self.module.analyse(inventory, [])
        self.assertEqual(result["total_controls"], len(self.surface["controls"]))
        self.assertEqual(result["untouched"], len(self.surface["controls"]))
        self.assertIn("controls_untouched", [gap["code"] for gap in result["gaps"]])
        self.assertEqual(result["verdict_ceiling"], "待核实")

    def test_cli_attack_surface(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["total_controls"], len(self.surface["controls"]))
        self.assertIn("controls_untouched", [gap["code"] for gap in payload["gaps"]])

    def test_cli_legacy_inventory_still_works(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            inventory = work / "inv.json"
            observed = work / "obs.json"
            inventory.write_text(json.dumps({"page": "https://example.invalid/app", "controls": [
                {"control_id": "CTL-01", "element": "button#save"}]}), encoding="utf-8")
            observed.write_text(json.dumps([{"control_id": "CTL-01", "action": "click",
                                             "effect": "保存成功", "evidence": "/tmp/a.png"}]),
                                encoding="utf-8")
            run = subprocess.run([sys.executable, str(SCRIPT), "--inventory", str(inventory),
                                  "--observed", str(observed)],
                                 capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["total_controls"], 1)
        self.assertEqual(payload["gaps"], [])

    def test_empty_action_is_invalid_and_does_not_touch_control(self):
        inventory = {"controls": [{"control_id": "CTL-01", "element": "#save"}]}
        observations = [{"control_id": "CTL-01", "action": "   ", "effect": "none",
                         "evidence": "missing-but-unverified.png"}]
        result = self.module.analyse(inventory, observations)
        self.assertEqual(result["observed"], 0)
        self.assertEqual(result["coverage_rate"], 0)
        self.assertEqual(result["untouched"], 1)
        self.assertEqual(result["no_effect_candidates"], [])
        self.assertEqual(result["invalid_observations"][0]["code"], "action_missing")
        self.assertIn("action_missing", [gap["code"] for gap in result["gaps"]])
        without_id = self.module.analyse(inventory, [{"action": ""}])
        self.assertEqual(without_id["observed"], 0)
        self.assertEqual(without_id["invalid_observations"][0]["code"], "action_missing")

    def test_logical_evidence_without_root_is_explicitly_unverified(self):
        inventory = {"controls": [{"control_id": "CTL-01", "element": "#save"}]}
        observations = [{"control_id": "CTL-01", "action": "click", "effect": "none",
                         "evidence": "relative/not-checked.png"}]
        result = self.module.analyse(inventory, observations)
        self.assertEqual(result["observed"], 1)
        self.assertEqual(result["coverage_rate"], 1)
        self.assertEqual(len(result["no_effect_candidates"]), 1)
        self.assertTrue(result["evidence_unverified"])
        self.assertFalse(result["evidence_verified"])
        self.assertNotIn("evidence_missing", [gap["code"] for gap in result["gaps"]])

    def test_evidence_root_validates_relative_path_and_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inventory = {"controls": [{"control_id": "CTL-01", "element": "#save"}]}
            missing = self.module.analyse(
                inventory, [{"control_id": "CTL-01", "action": "click",
                             "evidence": "screens/missing.png"}], evidence_root=root)
            self.assertIn("evidence_missing", [gap["code"] for gap in missing["gaps"]])
            self.assertTrue(any(row["evidence"] == "screens/missing.png"
                                for row in missing["evidence_missing"]))
            evidence = root / "screens" / "ok.png"
            evidence.parent.mkdir()
            evidence.write_bytes(b"png")
            present = self.module.analyse(
                inventory, [{"control_id": "CTL-01", "action": "click",
                             "evidence": "screens/ok.png"}], evidence_root=root)
            self.assertEqual(present["evidence_missing"], [])
            self.assertTrue(present["evidence_verified"])
            self.assertNotIn("evidence_missing", [gap["code"] for gap in present["gaps"]])

    def test_cli_evidence_root_missing_file_is_input_error(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            inventory = work / "inv.json"
            observed = work / "obs.json"
            inventory.write_text(json.dumps({"controls": [{"control_id": "CTL-01"}]}), encoding="utf-8")
            observed.write_text(json.dumps([{"control_id": "CTL-01", "action": "click",
                                             "evidence": "missing.png"}]), encoding="utf-8")
            run = subprocess.run([sys.executable, str(SCRIPT), "--inventory", str(inventory),
                                  "--observed", str(observed), "--evidence-root", str(work)],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 2)
            self.assertIn("evidence_missing", run.stderr)

    def test_cli_evidence_root_and_normal_action(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            inventory = work / "inv.json"
            observed = work / "obs.json"
            evidence = work / "ok.png"
            evidence.write_bytes(b"png")
            inventory.write_text(json.dumps({"controls": [{"control_id": "CTL-01"}]}), encoding="utf-8")
            observed.write_text(json.dumps([{"control_id": "CTL-01", "action": "click",
                                             "effect": "saved", "evidence": "ok.png"}]),
                                encoding="utf-8")
            run = subprocess.run([sys.executable, str(SCRIPT), "--inventory", str(inventory),
                                  "--observed", str(observed), "--evidence-root", str(work)],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            payload = json.loads(run.stdout)
            self.assertEqual(payload["observed"], 1)
            self.assertEqual(payload["coverage_rate"], 1)
            self.assertEqual(payload["gaps"], [])
            self.assertTrue(payload["evidence_verified"])

    def test_truncated_attack_surface_is_not_full_inventory_coverage(self):
        surface = {"status": "incomplete", "controls": [{"selector": "#save"}],
                   "coverage": {"totalNodes": 100, "scannedNodes": 20, "truncated": True}}
        inventory = self.module.inventory_from_attack_surface(surface)
        self.assertIn("truncated_inventory", [gap["code"] for gap in inventory["gaps"]])
        result = self.module.analyse(inventory, [
            {"control_id": "CTL-01", "action": "click", "effect": "saved", "evidence": "ok.png"}])
        self.assertEqual(result["coverage_rate"], 1)
        self.assertIsNone(result["full_inventory_coverage_rate"])
        self.assertFalse(result["inventory_coverage_complete"])
        self.assertEqual(result["coverage_scope"], "listed_controls_only")
        self.assertIn("truncated_inventory", [gap["code"] for gap in result["gaps"]])

    def test_top_level_total_elements_are_preserved_for_reconciliation(self):
        surface = {"status": "incomplete", "totalElements": 100, "scannedElements": 20,
                   "truncated": True, "controls": [{"selector": "#save"}]}
        inventory = self.module.inventory_from_attack_surface(surface)
        result = self.module.analyse(inventory, [])
        self.assertEqual(result["inventory_completeness"]["total_nodes"], 100)
        self.assertEqual(result["inventory_completeness"]["scanned_nodes"], 20)
        self.assertEqual(result["inventory_completeness"]["state"], "truncated")
        self.assertIn("truncated_inventory", [gap["code"] for gap in result["gaps"]])

    def test_attack_surface_without_total_is_unknown_not_complete(self):
        surface = {"status": "collected", "controls": [{"selector": "#save"}]}
        inventory = self.module.inventory_from_attack_surface(surface)
        result = self.module.analyse(inventory, [])
        self.assertEqual(result["inventory_completeness"]["state"], "unknown")
        self.assertFalse(result["inventory_coverage_complete"])
        self.assertIn("unknown_inventory_total", [gap["code"] for gap in result["gaps"]])

    def test_cli_rejects_ambiguous_input(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE),
                              "--inventory", str(FIXTURE)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 2)


if __name__ == "__main__":
    unittest.main()
