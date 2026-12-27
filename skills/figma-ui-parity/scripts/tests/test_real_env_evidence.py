# -*- coding: utf-8 -*-
"""真实环境端到端证据采集：元数据布尔边界。

fullCoverage / designProvided 只有严格布尔 true 才成立；缺失、null、字符串
"false"/"true" 都不得写出「显著增益（已查证）」。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]


def run_capture(payload):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rp = root / "report.json"
        rp.write_text(json.dumps(payload), encoding="utf-8")
        smoke = root / "smoke_ok.py"
        smoke.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        out = root / "real-env-evidence.json"
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "capture_real_env_evidence.py"),
             "--report", str(rp), "--out", str(out), "--smoke", str(smoke)],
            capture_output=True, text=True, encoding="utf-8")
        evidence = json.loads(out.read_text(encoding="utf-8")) if out.exists() else None
        return proc, evidence


class TestRealEnvEvidenceMetadataBoundary(unittest.TestCase):
    def test_string_false_full_coverage_is_not_verified(self):
        proc, ev = run_capture({"meta": {
            "designProvided": True,
            "coverage": {"fullCoverage": "false", "coverageRate": 0.9},
        }, "defects": []})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(ev["pipeline"]["gatesPassed"])
        self.assertEqual(ev["e4Status"], "推断（未满足全部证据条件）")

    def test_null_full_coverage_is_not_verified(self):
        proc, ev = run_capture({"meta": {
            "designProvided": True,
            "coverage": {"fullCoverage": None, "coverageRate": 0.9},
        }, "defects": []})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(ev["e4Status"], "推断（未满足全部证据条件）")

    def test_missing_design_flag_is_not_verified(self):
        proc, ev = run_capture({"meta": {
            "coverage": {"fullCoverage": True, "coverageRate": 0.9},
        }, "defects": []})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(ev["pipeline"]["designExtracted"])
        self.assertFalse(ev["pipeline"]["gatesPassed"])
        self.assertEqual(ev["e4Status"], "推断（未满足全部证据条件）")

    def test_strict_bool_true_is_verified(self):
        proc, ev = run_capture({"meta": {
            "designProvided": True,
            "coverage": {"fullCoverage": True, "coverageRate": 0.8},
        }, "defects": []})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(ev["pipeline"]["gatesPassed"])
        self.assertTrue(ev["pipeline"]["compareRan"])
        self.assertEqual(ev["e4Status"], "显著增益（已查证）")


if __name__ == "__main__":
    unittest.main()
