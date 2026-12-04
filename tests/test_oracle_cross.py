"""oracle 判据形式交叉表（oracle_cross.py）专项测试。

守住四件事：
  1. method × oracle_source × ORC.source 计数与映射正确；
  2. adv_id 映射不到 plan 时如实披露，不静默当已证实；
  3. 全 self_attested 的判据形式给披露（只披露，不压档）；
  4. 空台账/缺 plan 只披露不报错。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_cross as oc  # noqa: E402


def _events(*rows):
    return [{"kind": "FINISH", **row} for row in rows]


PLAN = {
    "adversarial": {
        "oracles": [{"id": "ORC-01", "source": "REQ"},
                    {"id": "ORC-02", "source": "invariant"}],
        "obligations": [{"id": "ADV-01", "oracle_ref": "ORC-01"},
                        {"id": "ADV-02", "oracle_ref": "ORC-02"}],
    }
}


class OracleCrossTests(unittest.TestCase):
    def test_matrix_counts_and_mapping(self):
        events = _events(
            {"adv_id": "ADV-01", "method": "boundary", "oracle_source": "independent"},
            {"adv_id": "ADV-01", "method": "boundary", "oracle_source": "independent"},
            {"adv_id": "ADV-02", "method": "differential", "oracle_source": "independent"},
        )
        result = oc.build(events, PLAN)
        self.assertEqual(result["counts"], {"finish_events": 3, "attributed": 3, "unmapped": 0})
        boundary = next(row for row in result["matrix"] if row["method"] == "boundary")
        self.assertEqual(boundary["orc_source"], "REQ")
        self.assertEqual(boundary["count"], 2)
        differential = next(row for row in result["matrix"] if row["method"] == "differential")
        self.assertEqual(differential["orc_source"], "invariant")

    def test_unmapped_adv_disclosed(self):
        events = _events({"adv_id": "ADV-99", "method": "boundary",
                          "oracle_source": "self_attested"})
        result = oc.build(events, PLAN)
        self.assertEqual(result["counts"]["unmapped"], 1)
        self.assertTrue(any("ADV-99" in line for line in result["observations"]))

    def test_all_self_attested_method_disclosed(self):
        events = _events({"adv_id": "ADV-01", "method": "metamorphic",
                          "oracle_source": "self_attested"})
        result = oc.build(events, PLAN)
        self.assertTrue(any("metamorphic" in line and "self_attested" in line
                            for line in result["observations"]))

    def test_empty_ledger_and_missing_plan_disclosed(self):
        empty = oc.build([], None)
        self.assertEqual(empty["counts"]["finish_events"], 0)
        self.assertTrue(any("没有" in line for line in empty["observations"]))
        self.assertTrue(any("plan" in line for line in empty["observations"]))

    def test_ignores_non_finish_events(self):
        events = [{"kind": "BEGIN", "method": "boundary"},
                  {"kind": "FINISH", "method": "boundary", "oracle_source": "independent",
                   "adv_id": "ADV-01"}]
        result = oc.build(events, PLAN)
        self.assertEqual(result["counts"]["finish_events"], 1)

    def test_cli_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "events.jsonl").write_text(
                json.dumps({"kind": "FINISH", "method": "boundary",
                            "oracle_source": "independent", "adv_id": "ADV-01"},
                           ensure_ascii=False) + "\n", encoding="utf-8")
            (root / "adversarial-plan.json").write_text(
                json.dumps(PLAN, ensure_ascii=False), encoding="utf-8")
            out = root / "oracle-cross.json"
            rc = oc.main(["--workspace", str(root), "--out", str(out)])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["counts"]["attributed"], 1)

    def test_cli_no_input_returns_2(self):
        self.assertEqual(oc.main([]), 2)


if __name__ == "__main__":
    unittest.main()
