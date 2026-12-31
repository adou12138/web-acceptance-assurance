"""LH-INTELLIGENCE-01 生效性：IQ02/IQ04 证据支持、成对对照与数据辨识度。"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import assertion_mutation as am      # noqa: E402
import field_contract as fc          # noqa: E402
import pair_execution as pe          # noqa: E402
import threshold_calibration as tc   # noqa: E402


class AssertionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ev = Path(self.tmp.name) / "observed.txt"
        self.ev.write_text("注入后实际读到异常值，断言失败", encoding="utf-8")
        self.assertion = [{"id": "AS-01", "case_id": "TC-1", "check": "值一致", "required": True}]

    def _rec(self, **kw):
        rec = {"mutation": "把值改为异常值",
               "observed": "注入后页面实际显示异常值，断言判定失败",
               "caught": True, "evidence": str(self.ev)}
        rec.update(kw)
        return rec

    def test_caught_claim_without_observed_or_evidence_is_not_killed(self):
        out = am.analyse(self.assertion, {"AS-01": {"mutation": "故障", "caught": True}}, 1.0)
        self.assertEqual(out["killed"], 0)
        self.assertEqual(out["claimed_killed"], 1)
        self.assertEqual(out["verified"], 0)
        self.assertEqual(out["evaluated"], 1)
        self.assertEqual(out["kill_rate"], 0.0)
        self.assertEqual(out["unverified"], ["AS-01"])
        self.assertIn("assertion_evidence_unverified", [g["code"] for g in out["gaps"]])
        self.assertEqual(out["verdict_ceiling"], "待核实")
        self.assertEqual(out["results"][0]["status"], "unverified")
        self.assertTrue(out["limitations"])

    def test_only_success_prompt_is_rejected(self):
        out = am.analyse(self.assertion,
                         {"AS-01": self._rec(observed="保存成功")}, 1.0)
        self.assertEqual(out["killed"], 0)
        self.assertEqual(out["unverified_reasons"]["AS-01"],
                         "observed_missing_or_only_success_prompt")
        self.assertEqual(out["verdict_ceiling"], "待核实")

    def test_empty_wrong_object_and_conflicting_evidence_rejected(self):
        cases = [
            (self._rec(evidence=[]), "evidence_missing"),
            (self._rec(evidence=str(Path(self.tmp.name) / "no-such.png")),
             "evidence_missing_file"),
            (self._rec(assertion_id="AS-OTHER"), "wrong_object:assertion_id"),
            (self._rec(evidence={"path": str(self.ev), "assertion_id": "AS-OTHER"}),
             "wrong_object:evidence_assertion_id"),
            (self._rec(assertion_matched=True), "explicit_conflict:matched"),
            (self._rec(evidence={"path": str(self.ev), "sha256": "0" * 64}),
             "evidence_hash_mismatch"),
        ]
        for rec, expected in cases:
            with self.subTest(expected=expected):
                out = am.analyse(self.assertion, {"AS-01": rec}, 1.0)
                self.assertEqual(out["killed"], 0)
                self.assertIn(expected, out["unverified_reasons"]["AS-01"])

    def test_unrelated_existing_empty_file_cannot_support_kill(self):
        empty = Path(self.tmp.name) / "unrelated-empty.bin"
        empty.write_bytes(b"")
        out = am.analyse(self.assertion, {"AS-01": self._rec(evidence=str(empty))}, 1.0)
        self.assertEqual(out["killed"], 0)
        self.assertEqual(out["verified"], 0)
        self.assertEqual(out["evaluated"], 1)
        self.assertEqual(out["kill_rate"], 0.0)
        self.assertEqual(out["unverified_reasons"]["AS-01"], "evidence_empty_file")
        self.assertEqual(out["verdict_ceiling"], "待核实")

    def test_real_observation_and_verified_local_evidence_supports_kill(self):
        digest = hashlib.sha256(self.ev.read_bytes()).hexdigest()
        rec = self._rec(evidence={"path": str(self.ev), "sha256": digest})
        out = am.analyse(self.assertion, {"AS-01": rec}, 1.0)
        self.assertEqual(out["killed"], 1)
        self.assertEqual(out["verified"], 1)
        self.assertEqual(out["kill_rate"], 1.0)
        self.assertEqual(out["gaps"], [])
        self.assertEqual(out["verdict_ceiling"], "通过")
        self.assertEqual(out["results"][0]["status"], "killed")

    def test_verified_survived_mutation_remains_false_green(self):
        out = am.analyse(self.assertion, {"AS-01": self._rec(caught=False)}, 1.0)
        self.assertEqual(out["survived"], ["AS-01"])
        self.assertIn("assertion_survived_mutation", [g["code"] for g in out["gaps"]])
        self.assertEqual(out["kill_rate"], 0.0)

    def test_unverified_claim_stays_in_denominator(self):
        assertions = [
            {"id": "AS-01", "case_id": "TC-1", "check": "值一致", "required": True},
            {"id": "AS-02", "case_id": "TC-1", "check": "值非空", "required": True},
        ]
        out = am.analyse(assertions, {
            "AS-01": self._rec(),
            "AS-02": {"mutation": "故障", "caught": True},
        }, 1.0)
        self.assertEqual(out["killed"], 1)
        self.assertEqual(out["evaluated"], 2)
        self.assertEqual(out["kill_rate"], 0.5)
        self.assertEqual(out["unverified"], ["AS-02"])

    def test_threshold_calibration_excludes_unverified_claims(self):
        doc = {"kill_rate": 1.0, "killed": 1, "verified": 1, "missing": [],
               "unverified": ["AS-01"], "sampled_ids": ["AS-01"]}
        view = tc.build([("r1", doc)])
        self.assertEqual(view["counts"]["samples"], 0)
        self.assertIn("无证据", view["excluded"][0]["reason"])


class PairExecutionSufficiencyTests(unittest.TestCase):
    def setUp(self):
        self.rel = {"mr_id": "MR-1", "family": "equivalence", "status": "compiled",
                    "acceptance_id": "AC-1", "expected_relation": "等价改写后一致"}

    def test_same_object_wrong_id_is_unverified(self):
        rec = pe.check_pair(self.rel, {
            "mr_id": "MR-1", "object_relation": "same_object",
            "baseline": {"value": "x", "object_id": "OBJ-A"},
            "mutant": {"value": "x", "object_id": "OBJ-B"},
            "evidence": ["a.png", "b.png"]})
        self.assertEqual(rec["status"], "inconclusive")
        self.assertEqual(rec["verification"], "identity_mismatch")
        self.assertFalse(rec["verified"])

    def test_declared_cross_object_compares_without_inferring_business_equivalence(self):
        pair = {"mr_id": "MR-1", "object_relation": "cross_object",
                "baseline": {"value": "同名", "object_id": "ORD-1"},
                "mutant": {"value": "同名", "object_id": "ORD-2"},
                "evidence": ["a.png", "b.png"]}
        rec = pe.check_pair(self.rel, pair)
        self.assertEqual(rec["status"], "consistent")
        self.assertTrue(rec["verified"])
        self.assertFalse(rec["business_equivalence_inferred"])
        undeclared = pe.check_pair(self.rel, dict(pair, object_relation=None))
        self.assertEqual(undeclared["status"], "inconclusive")
        self.assertEqual(undeclared["verification"], "object_relation_undeclared")

    def test_missing_side_and_insufficient_evidence_are_unverified(self):
        missing = pe.check_pair(self.rel, {"mr_id": "MR-1",
                                           "baseline": {"value": 1}})
        self.assertEqual(missing["status"], "inconclusive")
        self.assertEqual(missing["verification"], "missing_side")
        self.assertEqual(missing["missing_sides"], ["mutant"])
        empty = pe.check_pair(self.rel, {"mr_id": "MR-1",
                                         "baseline": {"value": "新名称"},
                                         "mutant": {"value": "新名称"},
                                         "evidence": []})
        self.assertEqual(empty["status"], "inconclusive")
        self.assertEqual(empty["verification"], "insufficient_evidence")
        self.assertEqual(empty["comparison"], "equal")

    def test_exact_string_comparison_is_not_trimmed(self):
        rec = pe.check_pair(self.rel, {"mr_id": "MR-1",
                                       "baseline": {"value": "新名称"},
                                       "mutant": {"value": " 新名称 "},
                                       "evidence": ["a.png"]})
        self.assertEqual(rec["status"], "inconsistent")
        self.assertEqual(rec["comparison"], "different")

    def test_legacy_pair_without_evidence_is_disclosed_unverified(self):
        view = pe.build({"relations": [self.rel]}, {"pairs": [
            {"mr_id": "MR-1", "baseline": {"value": "x"}, "mutant": {"value": "x"}}]})
        rec = view["pairs"][0]
        self.assertEqual(rec["status"], "consistent")
        self.assertFalse(rec["verified"])
        self.assertEqual(rec["verification"], "legacy_unverified")
        self.assertEqual(view["counts"]["legacy_unverified"], 1)
        self.assertTrue(any("未提供证据字段" in line for line in view["disclosure"]))


class DataDistinguishabilityTests(unittest.TestCase):
    def test_legal_duplicate_values_not_flagged(self):
        findings, disclosures = fc.check_table(
            ["订单号", "状态", "金额"],
            [["O-1", "已完成", "10"], ["O-2", "已完成", "20"]],
            {"unique_key": ["订单号"]})
        self.assertEqual(findings, [])
        self.assertEqual(disclosures, [])

    def test_wrong_column_all_same_values_only_prompts_insufficient_data(self):
        findings, disclosures = fc.check_table(
            ["订单号", "金额", "数量"],
            [["O-1", "10", "10"], ["O-2", "10", "10"]],
            {"distinguish_columns": ["金额", "数量"]})
        self.assertEqual(findings, [])
        self.assertIn("data_insufficient_column_distinction",
                      [d["kind"] for d in disclosures])
        # 未声明目标依赖区分时不提示
        _, plain = fc.check_table(
            ["订单号", "金额", "数量"],
            [["O-1", "10", "10"], ["O-2", "10", "10"]], {})
        self.assertEqual(plain, [])

    def test_unique_markers_prove_row_reorder_and_duplicates_do_not(self):
        spec = {"distinguish_rows": True, "row_marker_columns": ["行号"],
                "expected_row_order": ["L1", "L2"]}
        findings, disclosures = fc.check_table(
            ["行号", "商品"], [["L2", "乙"], ["L1", "甲"]], spec)
        self.assertEqual(disclosures, [])
        self.assertEqual([f["kind"] for f in findings], ["row_order_changed"])
        self.assertEqual(findings[0]["changed_positions"], [0, 1])
        findings2, disclosures2 = fc.check_table(
            ["行号", "商品"], [["L1", "甲"], ["L1", "甲"]], spec)
        self.assertNotIn("row_order_changed", [f["kind"] for f in findings2])
        self.assertIn("data_insufficient_row_distinction",
                      [d["kind"] for d in disclosures2])


if __name__ == "__main__":
    unittest.main()
