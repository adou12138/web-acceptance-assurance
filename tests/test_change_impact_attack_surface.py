"""change_impact.py 的 --attack-surface 入参契约与向后兼容。

从 attack-surface.json 的 links 段生成回归候选；只给 --attack-surface 时不需要
design/changes，原有 design + changes 行为不变。
"""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "change_impact.py"
FIXTURE = ROOT / "tests" / "fixtures" / "attack-surface-sample.json"


def load_module():
    spec = importlib.util.spec_from_file_location("change_impact", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ChangeImpactAttackSurface(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "缺少 scripts/change_impact.py")
        self.module = load_module()
        self.surface = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_links_become_regression_candidates(self):
        result = self.module.candidates_from_attack_surface(self.surface)
        kinds = [row["kind"] for row in result["regression_candidates"]]
        self.assertEqual(kinds.count("api"), 2)
        self.assertEqual(kinds.count("link"), 2)
        shared = next(row for row in result["regression_candidates"]
                      if row["target"] == "/api/orders")
        self.assertEqual(shared["pages"], ["/orders", "/orders/1024"])
        self.assertIn("共用", shared["reason"])

    def test_duplicate_edges_are_collapsed(self):
        result = self.module.candidates_from_attack_surface(self.surface)
        targets = [row["target"] for row in result["regression_candidates"]]
        self.assertEqual(len(targets), len(set(targets)))

    def test_missing_links_is_explicit_empty(self):
        result = self.module.candidates_from_attack_surface({"controls": []})
        self.assertEqual(result["regression_candidates"], [])
        self.assertEqual(result["link_edges"], 0)

    def test_cli_attack_surface_only(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["source"], "attack-surface")
        self.assertEqual(len(payload["regression_candidates"]), 4)

    def test_cli_without_source_returns_error(self):
        run = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                             encoding="utf-8")
        self.assertEqual(run.returncode, 2)


if __name__ == "__main__":
    unittest.main()
