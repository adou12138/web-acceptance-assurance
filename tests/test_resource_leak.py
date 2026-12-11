"""资源泄漏检测机制（resource_leak.py）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import resource_leak as rl  # noqa: E402

SCRIPT = ROOT / "scripts" / "resource_leak.py"


def _samples(**kw):
    base = {"ref": "OBS-ACT-1", "samples": [
        {"at": 1, "memory_bytes": 1.0e8, "handles": 10, "listeners": 5, "connections": 2},
        {"at": 2, "memory_bytes": 1.6e8, "handles": 20, "listeners": 9, "connections": 3},
    ]}
    base.update(kw)
    return base


class ResourceLeakTests(unittest.TestCase):
    def test_no_thresholds_discloses_only(self):
        view = rl.build(_samples(), None)
        self.assertEqual(view["counts"]["unconfigured"], 4)
        self.assertEqual(view["candidates"], [])
        self.assertTrue(any("阈值未定值" in line for line in view["disclosure"]))

    def test_over_threshold_yields_pending_candidate(self):
        view = rl.build(_samples(), {"memory_bytes_growth": 1.0e7})
        self.assertEqual(view["counts"]["over_threshold"], 1)
        self.assertEqual(view["candidates"][0]["verdict"], "pending")
        self.assertIn("memory_bytes", view["candidates"][0]["id"])

    def test_within_threshold_no_candidate(self):
        view = rl.build(_samples(), {"memory_bytes_growth": 1.0e9})
        self.assertEqual(view["counts"]["within_threshold"], 1)
        self.assertEqual(view["candidates"], [])

    def test_insufficient_samples_inconclusive(self):
        view = rl.build({"samples": [{"at": 1, "memory_bytes": 1.0}]}, None)
        self.assertEqual(view["counts"]["inconclusive"], 4)
        self.assertTrue(any("不得当作无泄漏" in line for line in view["disclosure"]))

    def test_missing_metric_inconclusive(self):
        view = rl.build({"samples": [{"at": 1, "memory_bytes": 1}, {"at": 2}]},
                        {"memory_bytes_growth": 1})
        rows = {r["metric"]: r for r in view["metrics"]}
        self.assertEqual(rows["memory_bytes"]["status"], "inconclusive")
        self.assertEqual(rows["handles"]["status"], "inconclusive")

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "samples.json"
            src.write_text(json.dumps(_samples(), ensure_ascii=False), encoding="utf-8")
            thr = tmp / "thresholds.json"
            thr.write_text(json.dumps({"handles_growth": 5}), encoding="utf-8")
            out = tmp / "resource-leak.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--samples", str(src),
                 "--thresholds", str(thr), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["tool_version"], rl.TOOL_VERSION)
            self.assertEqual(view["counts"]["over_threshold"], 1)


if __name__ == "__main__":
    unittest.main()
