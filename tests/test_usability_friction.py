"""LH-USABILITY-01 C3：既有命令摩擦实测回归（只固化明确报错/状态区分，不放宽门禁）。"""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for p in (str(SCRIPTS), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from test_review_source_type import base_review  # noqa: E402
from test_usability_delivery import CTX, minimal_inputs  # noqa: E402


def _run(script, *args):
    return subprocess.run([sys.executable, str(script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


class FrictionRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_review_legacy_keys_error_names_expected_schema_and_valid_keys_succeed(self):
        bad = base_review()
        rev = self.root / "review_bad.json"
        rev.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        p = _run(ROOT / "skills" / "case-generator" / "scripts" / "batch.py", "plan",
                 "--review", rev, "--workdir", self.root / "wb1", "--task-id", "T-1")
        self.assertNotEqual(p.returncode, 0)
        out = p.stdout + p.stderr
        self.assertIn("feature_id", out)
        self.assertIn("module_code", out)
        self.assertNotIn("go_ahead 为空", out, "不得把字段名不符误报为可生成范围为空")
        good = copy.deepcopy(bad)
        good["features"][0].pop("id")
        good["features"][0]["feature_id"] = "FP-01"
        good["modules"][0].pop("code")
        good["modules"][0].update({"module_code": "M01", "feature_ids": ["FP-01"], "estimated_case_count": 3})
        rev2 = self.root / "review_good.json"
        rev2.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
        p2 = _run(ROOT / "skills" / "case-generator" / "scripts" / "batch.py", "plan",
                  "--review", rev2, "--workdir", self.root / "wb2", "--task-id", "T-1")
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertTrue((self.root / "wb2" / "batches.json").is_file())

    def test_ledger_rejects_wrong_phase_or_coverage_file_and_distinguishes_missing_state(self):
        root = self.root / "ws"
        minimal_inputs(root)
        ctx = self.root / "ctx.json"
        ctx.write_text(json.dumps(CTX), encoding="utf-8")
        ledger = root / "runs" / "R-1"
        cases = root / "cases-合成.json"
        gate = root / "exploration-gate.json"
        p_phase = _run(SCRIPTS / "execution_ledger.py", "summary", ledger, cases, ctx,
                       "--phase-state", gate)
        self.assertEqual(p_phase.returncode, 2)
        self.assertIn("phase_state 格式不符", p_phase.stdout + p_phase.stderr)
        p_cov = _run(SCRIPTS / "execution_ledger.py", "summary", ledger, cases, ctx,
                     "--attack-coverage", gate)
        self.assertEqual(p_cov.returncode, 2)
        self.assertIn("attack_coverage.py 的结论 JSON", p_cov.stdout + p_cov.stderr)
        p_none = _run(SCRIPTS / "execution_ledger.py", "summary", ledger, cases, ctx)
        self.assertEqual(p_none.returncode, 0, p_none.stdout + p_none.stderr)
        data = json.loads(p_none.stdout)
        check = next(r for r in data["headline"]["required_checks"] if r["id"] == "phase_state")
        self.assertIn("未提供阶段状态文件", check["detail"])
        self.assertIn("无法区分", check["detail"])
        reason = next(r for r in data["missing_input_reasons"] if "阶段状态文件" in r)
        self.assertIn("流程未走", reason)
        self.assertIn("漏传状态文件", reason)

    def test_duplicate_case_id_rejected_not_silently_accepted(self):
        cases = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
        cases["testcases"][1]["id"] = cases["testcases"][0]["id"]
        p = self.root / "dup.json"
        p.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        r = _run(SCRIPTS / "case_data.py", "validate", p)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("duplicate id", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()