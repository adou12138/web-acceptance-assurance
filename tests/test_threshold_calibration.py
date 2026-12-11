"""杀伤率门槛定值校准（threshold_calibration.py）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import threshold_calibration as tc  # noqa: E402

SCRIPT = ROOT / "scripts" / "threshold_calibration.py"


def _result(rate, **kw):
    doc = {"kill_rate": rate, "killed": 8, "verified": 10, "missing": [],
           "sampled_ids": ["A", "B"]}
    doc.update(kw)
    return doc


class CalibrationTests(unittest.TestCase):
    def test_real_results_produce_candidate(self):
        view = tc.build([("r1", _result(0.8)), ("r2", _result(0.9)),
                         ("r3", _result(0.7))])
        self.assertEqual(view["counts"]["samples"], 3)
        cd = view["candidates"]
        self.assertEqual(cd["candidate_min_kill_rate"], 0.8)
        self.assertTrue(cd["needs_human_confirmation"])
        self.assertFalse(cd["example_only"])

    def test_example_only_flagged_and_excluded_from_real(self):
        view = tc.build([("demo", _result(0.4, example_only=True)),
                         ("r1", _result(0.9))])
        self.assertEqual(view["counts"]["example_only"], 1)
        self.assertFalse(view["candidates"]["example_only"])
        self.assertEqual(view["candidates"]["observed_min"], 0.9)

    def test_all_example_only_forbidden_for_param_table(self):
        view = tc.build([("demo", _result(0.4, example_only=True))])
        self.assertTrue(view["candidates"]["example_only"])
        self.assertTrue(any("禁止写入参数表" in line for line in view["disclosure"]))

    def test_polluted_results_excluded(self):
        view = tc.build([("r1", _result(0.8, missing=["A"])),
                         ("r2", _result(None)),
                         ("r3", _result(1.5))])
        self.assertEqual(view["counts"]["samples"], 0)
        self.assertEqual(len(view["excluded"]), 3)
        self.assertIsNone(view["candidates"])
        self.assertTrue(any("无法定值" in line for line in view["disclosure"]))

    def test_small_sample_warns(self):
        view = tc.build([("r1", _result(0.8))])
        self.assertTrue(any("建议 ≥3" in line for line in view["disclosure"]))

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "r1.json"
            src.write_text(json.dumps(_result(0.9)), encoding="utf-8")
            out = tmp / "cand.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--result", str(src), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("候选门槛", proc.stdout)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))
                             ["tool_version"], tc.TOOL_VERSION)

    def test_cli_missing_file_exit_two(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--result", "nope.json"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
