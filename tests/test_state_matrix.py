"""state_matrix.py 的 --attack-surface 入参契约与向后兼容。

从 attack-surface.json 的 status_words 段生成状态迁移候选；不给 --attack-surface 时
原有的 --input 行为不变。
"""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "state_matrix.py"
FIXTURE = ROOT / "tests" / "fixtures" / "attack-surface-sample.json"


def load_module():
    spec = importlib.util.spec_from_file_location("state_matrix", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StateMatrixAttackSurface(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "缺少 scripts/state_matrix.py")
        self.module = load_module()
        self.surface = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_status_words_become_transition_candidates(self):
        payload = self.module.payload_from_attack_surface(self.surface)
        words = [item["word"] for item in self.surface["status_words"]]
        self.assertEqual(payload["dimensions"]["state"], words)
        self.assertEqual(len(payload["transitions"]), len(words) * (len(words) - 1))
        self.assertIn(["草稿", "已发布"], payload["transitions"])
        self.assertNotIn(["草稿", "草稿"], payload["transitions"])

    def test_analyse_exposes_transitions(self):
        payload = self.module.payload_from_attack_surface(self.surface)
        result = self.module.analyse(payload)
        self.assertEqual(result["total_cells"], len(self.surface["status_words"]))
        self.assertEqual(len(result["transition_candidates"]), 12)
        self.assertEqual(result["uncovered"], len(self.surface["status_words"]))

    def test_invalid_transition_is_rejected(self):
        payload = {"dimensions": {"state": ["a", "b"]}, "transitions": [["a", "a"]]}
        with self.assertRaises(ValueError):
            self.module.analyse(payload)

    def test_empty_status_words_is_refused(self):
        with self.assertRaises(ValueError):
            self.module.payload_from_attack_surface({"status_words": []})

    def test_cli_attack_surface(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["total_cells"], len(self.surface["status_words"]))
        self.assertEqual(len(payload["transition_candidates"]), 12)

    def test_cli_attack_surface_enforce_still_gates(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE),
                              "--enforce"],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 2)

    def test_cli_requires_a_source(self):
        run = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                             encoding="utf-8")
        self.assertEqual(run.returncode, 2)


if __name__ == "__main__":
    unittest.main()
