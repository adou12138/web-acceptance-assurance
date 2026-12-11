"""判据独立性四项登记校验（independence_register.py）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import independence_register as ir  # noqa: E402

SCRIPT = ROOT / "scripts" / "independence_register.py"


def _reg(**override):
    row = {
        "finding_id": "F-1", "pair_id": "P-1",
        "oracle_a": {"source_ref": "REQ-1", "observation_entry": "接口 /orders",
                     "assertion_logic": "数值比较", "killed_by": ["M-1"]},
        "oracle_b": {"source_ref": "AC-3", "observation_entry": "列表页 DOM 取数",
                     "assertion_logic": "结构比对", "killed_by": ["M-2"]},
    }
    row.update(override)
    return {"registrations": [row]}


class IndependenceTests(unittest.TestCase):
    def test_complete_pair(self):
        check = ir.build(_reg())["checks"][0]
        self.assertTrue(check["complete"])
        self.assertEqual(check["status"], "complete")
        self.assertEqual(check["failed"], [])

    def test_same_channel_incomplete(self):
        row = _reg()["registrations"][0]
        row["oracle_b"]["observation_entry"] = "接口 /orders"
        check = ir.build({"registrations": [row]})["checks"][0]
        self.assertFalse(check["items"]["channel_distinct"])
        self.assertEqual(check["status"], "incomplete")

    def test_co_killed_incomplete(self):
        row = _reg()["registrations"][0]
        row["oracle_b"]["killed_by"] = ["M-1"]
        check = ir.build({"registrations": [row]})["checks"][0]
        self.assertFalse(check["items"]["not_co_killed"])
        self.assertFalse(check["complete"])

    def test_unverified_when_kill_record_missing(self):
        row = _reg()["registrations"][0]
        row["oracle_a"] = {"source_ref": "REQ-1", "observation_entry": "接口 /orders",
                           "assertion_logic": "数值比较"}
        check = ir.build({"registrations": [row]})["checks"][0]
        self.assertIsNone(check["items"]["not_co_killed"])
        self.assertEqual(check["status"], "unverified")
        self.assertFalse(check["complete"])

    def test_finding_needs_two_complete_pairs(self):
        view = ir.build(_reg())
        self.assertEqual(view["counts"]["findings_meeting_two_judges"], 0)
        self.assertTrue(any("不足 2 条" in line for line in view["disclosure"]))
        row2 = _reg()["registrations"][0]
        row2["pair_id"] = "P-2"
        row2["oracle_b"] = {"source_ref": "INV-2", "observation_entry": "第三方账单",
                            "assertion_logic": "对账差额", "killed_by": ["M-3"]}
        view2 = ir.build({"registrations": _reg()["registrations"] + [row2]})
        self.assertEqual(view2["counts"]["findings_meeting_two_judges"], 1)

    def test_critical_finding_missing_disclosed(self):
        view = ir.build(_reg(), critical_finding_ids=["F-9"])
        self.assertTrue(any("无独立性登记" in line for line in view["disclosure"]))

    def test_empty_register_disclosed(self):
        view = ir.build({"registrations": []})
        self.assertTrue(any("不得声明" in line for line in view["disclosure"]))

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "reg.json"
            src.write_text(json.dumps(_reg(), ensure_ascii=False), encoding="utf-8")
            out = tmp / "audit.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--register", str(src), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))
                             ["tool_version"], ir.TOOL_VERSION)


if __name__ == "__main__":
    unittest.main()
