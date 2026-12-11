"""变形成对执行记录（pair_execution.py）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pair_execution as pe  # noqa: E402

SCRIPT = ROOT / "scripts" / "pair_execution.py"


def _relations(**kw):
    base = {"relations": [
        {"mr_id": "MR-1", "family": "equivalence", "status": "compiled",
         "acceptance_id": "AC-1", "expected_relation": "等价改写后判据不变"},
        {"mr_id": "MR-2", "family": "monotonicity", "status": "compiled",
         "acceptance_id": "AC-1", "expected_relation": "单调不减"},
        {"mr_id": "MR-3", "family": "idempotence", "status": "compiled",
         "acceptance_id": "AC-2", "expected_relation": "幂等"},
    ]}
    base.update(kw)
    return base


class PairExecutionTests(unittest.TestCase):
    def test_consistent_equality(self):
        view = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-1", "baseline": {"value": "新名称"},
             "mutant": {"value": "新名称"}}]})
        self.assertEqual(view["pairs"][0]["status"], "consistent")
        self.assertEqual(view["candidates"], [])

    def test_inconsistent_yields_pending_candidate(self):
        view = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-1", "baseline": {"value": "新名称"},
             "mutant": {"value": "旧名称"}, "evidence": ["a.png"]}]})
        self.assertEqual(view["pairs"][0]["status"], "inconsistent")
        self.assertEqual(view["candidates"][0]["verdict"], "pending")
        self.assertEqual(view["candidates"][0]["evidence"], ["a.png"])

    def test_monotonic_numeric(self):
        ok = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-2", "baseline": {"value": 10},
             "mutant": {"value": 20}}]})
        bad = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-2", "baseline": {"value": 20},
             "mutant": {"value": 10}}]})
        non_num = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-2", "baseline": {"value": "多"},
             "mutant": {"value": "少"}}]})
        self.assertEqual(ok["pairs"][0]["status"], "consistent")
        self.assertEqual(bad["pairs"][0]["status"], "inconsistent")
        self.assertEqual(non_num["pairs"][0]["status"], "inconclusive")

    def test_missing_value_is_inconclusive_not_pass(self):
        view = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-1", "baseline": {"value": ""}, "mutant": {"value": "x"}}]})
        self.assertEqual(view["pairs"][0]["status"], "inconclusive")
        self.assertEqual(view["candidates"], [])

    def test_unknown_mr_id_not_guessed(self):
        view = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-X", "baseline": {"value": 1}, "mutant": {"value": 1}}]})
        self.assertEqual(view["pairs"][0]["status"], "inconclusive")
        self.assertIn("不在", view["pairs"][0]["reason"])

    def test_unexecuted_relations_disclosed(self):
        view = pe.build(_relations(), {"pairs": [
            {"mr_id": "MR-1", "baseline": {"value": 1}, "mutant": {"value": 1}}]})
        self.assertEqual(view["compiled_unexecuted"], ["MR-2", "MR-3"])
        self.assertTrue(any("未执行不等于通过" in line for line in view["disclosure"]))

    def test_empty_pairs_disclosed(self):
        view = pe.build(_relations(), {"pairs": []})
        self.assertTrue(any("不得当作已复核" in line for line in view["disclosure"]))

    def test_cli_roundtrip_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            rel = tmp / "rel.json"
            rel.write_text(json.dumps(_relations(), ensure_ascii=False), encoding="utf-8")
            pairs = tmp / "pairs.json"
            pairs.write_text(json.dumps({"pairs": [
                {"mr_id": "MR-1", "baseline": {"value": 1},
                 "mutant": {"value": 2}}]}), encoding="utf-8")
            out = tmp / "pair-execution.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--relations", str(rel),
                 "--pairs", str(pairs), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["tool_version"], pe.TOOL_VERSION)
            self.assertEqual(view["pairs"][0]["status"], "inconsistent")
            missing = subprocess.run(
                [sys.executable, str(SCRIPT), "--relations", str(tmp / "no.json"),
                 "--pairs", str(pairs)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(missing.returncode, 2)


if __name__ == "__main__":
    unittest.main()
