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

    def test_cli_rejects_ambiguous_input(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE),
                              "--inventory", str(FIXTURE)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 2)


if __name__ == "__main__":
    unittest.main()
