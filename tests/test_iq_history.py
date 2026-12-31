"""LH-INTELLIGENCE-01 历史与状态：IQ01/IQ03 声明缺侧、合成回放与未覆盖方向线索。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import attack_coverage as ac          # noqa: E402
import config_state_chain as csc      # noqa: E402
import field_contract as fc           # noqa: E402
import observation_review as obr      # noqa: E402


def _chain(**overrides):
    chain = {
        "chain_id": "CH-HIST",
        "config_item": {"name": "order_flow_limit", "scope": "store-1"},
        "steps": {
            "independent_initial": {"value": "5", "evidence": ["init.png"]},
            "agent_query": {"value": "5"},
            "proposal_old_value": {"value": "5"},
            "target_new_value": "10",
            "user_confirm": {"confirmed": True},
            "saved_result": {"value": "10", "evidence": ["save.png"]},
            "independent_reread": {"value": "10", "evidence": ["reread.png"]},
        },
    }
    chain.update(overrides)
    return {"chains": [chain]}


class DeclaredHistoryComparisonTests(unittest.TestCase):
    def test_declared_missing_side_and_missing_reread_are_visible_not_pass(self):
        res = obr.review([
            {"id": "H1", "object": "订单-1", "version": 2,
             "before": "待支付", "expect_change": True},
            {"id": "H2", "object": "订单-1", "version": 2,
             "saved": "已支付", "shown": "已支付", "require_reread": True,
             "record_id": "ORD-1", "evidence": ["page.png"]},
        ])
        self.assertEqual(res["findings"], [])
        checked = {(x.get("observation_id"), x.get("kind"), tuple(x.get("missing_sides") or []))
                   for x in res["not_checked"]}
        self.assertIn(("H1", "before_after", ("right",)), checked)
        self.assertIn(("H2", "reread", ("right",)), checked)
        self.assertTrue(all(x.get("reason") for x in res["not_checked"]))

    def test_missing_required_semantic_is_not_check(self):
        res = obr.review([{"id": "H3", "saved": "x",
                           "required_semantics": ["reread"]}])
        self.assertIn("missing_required_semantic",
                      [x.get("kind") for x in res["not_checked"]])
        self.assertEqual(res["findings"], [])

    def test_consistent_conflict_and_explicit_not_applicable(self):
        ok = obr.review([{"id": "H4", "before": "a", "after": "b", "expect_change": True,
                          "saved": "x", "reread": "x", "page_a": "x", "page_b": "x",
                          "actual": "x", "expected": "x"}])
        self.assertEqual(ok["findings"], [])
        self.assertEqual(ok["not_checked"], [])
        conflict = obr.review([{"id": "H5", "saved": "x", "reread": "y"}])
        self.assertEqual(conflict["findings"][0]["kind"], "reread")
        self.assertEqual(conflict["findings"][0]["verdict"], "pending_review")
        self.assertTrue(conflict["findings"][0]["requires_human_adjudication"])
        na = obr.review([{"id": "H6", "saved": "x", "require_reread": True,
                          "not_applicable_comparisons": ["reread"]}])
        self.assertIn("reread", [x.get("kind") for x in na["not_applicable"]])
        self.assertNotIn("reread", [x.get("kind") for x in na["not_checked"]])

    def test_ordinary_single_point_observation_not_turned_into_defect_or_noise(self):
        res = obr.review([{"id": "H7", "saved": "x", "evidence": ["page.png"]}])
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["pending_confirmation"], [])
        self.assertEqual(res["not_checked"], [])


class HistorySemanticTests(unittest.TestCase):
    def test_required_state_kind_missing_one_side_agree_conflict_and_na(self):
        missing = csc.audit_chains(_chain(required_state_kinds=["prior_state"]))
        chain = missing["chains"][0]
        self.assertIn("state_kind_missing", [f["kind"] for f in chain["findings"]])
        unverified = csc.audit_chains(_chain(
            required_state_kinds=["prior_state"],
            state_kinds={"prior_state": {"stated_kind": "disabled"}}))
        self.assertIn("state_kind_unverified",
                      [f["kind"] for f in unverified["chains"][0]["findings"]])
        agree = csc.audit_chains(_chain(
            required_state_kinds=["prior_state"],
            state_kinds={"prior_state": {"stated_kind": "disabled",
                                         "independent_kind": "disabled"}}))
        self.assertEqual(agree["chains"][0]["findings"], [])
        conflict = csc.audit_chains(_chain(
            required_state_kinds=["prior_state"],
            state_kinds={"prior_state": {"stated_kind": "never_configured",
                                         "independent_kind": "disabled"}}))
        self.assertIn("state_kind_conflict",
                      [f["kind"] for f in conflict["chains"][0]["findings"]])
        na = csc.audit_chains(_chain(
            required_state_kinds=["prior_state"], not_applicable_state_kinds=["prior_state"]))
        self.assertIn("prior_state", na["chains"][0]["not_applicable_state_kinds"])
        self.assertEqual(na["chains"][0]["findings"], [])

    def test_missing_independent_reread_evidence_flagged(self):
        doc = _chain()
        doc["chains"][0]["steps"]["independent_reread"] = {"value": "10"}
        report = csc.audit_chains(doc)
        self.assertIn("independent_reread_missing",
                      [f["kind"] for f in report["chains"][0]["findings"]])

    def test_uncovered_direction_lead_kept_after_first_broken(self):
        records = []
        for i, outcome in enumerate(["held", "broken"], 1):
            records.append({"kind": "FINISH", "attempt_id": f"a{i}", "case_id": f"TC-{i}",
                            "path_type": "boundary", "surf_id": "SURF-01",
                            "method": "boundary", "oracle_source": "independent",
                            "oracle_channel": "third-party", "oracle_scope": "cross_system",
                            "discovery_mode": "designed_probe",
                            "hypothesis": "如果输入超过上界则拒绝",
                            "hypothesis_outcome": outcome,
                            "evidence": [{"path": "e.json", "sha256": "x"}]})
        result = ac.analyse(records, plan_surfaces={"SURF-01"},
                            plan_risks={"SURF-01": "high"},
                            plan_directions={"SURF-01": "increase"})
        self.assertNotIn("direction_single_held", [g["code"] for g in result["gaps"]])
        leads = [n for n in result["notices"]
                 if n["code"] == "direction_complement_unverified"]
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["surface"], "SURF-01")


class Replay37984SyntheticTests(unittest.TestCase):
    """合成回放：A 从未填写；B 填写唯一标记后隐藏不重显直接提交；终态同屏；甲丙标记不同。"""

    MARK_A_C = "C-UNIQUE-9"
    MARK_B = "B-UNIQUE-7"

    def test_correct_discard_vs_stale_value_vs_wrong_column(self):
        base = {"id": "ANS-B", "record_id": "ANS-B", "version": "v2",
                "saved": {"value": "", "record_id": "ANS-B", "version": "v2",
                          "layer": "persistence"},
                "shown": {"value": "", "record_id": "ANS-B", "version": "v2",
                          "layer": "page"},
                "reread": {"value": "", "record_id": "ANS-B", "version": "v2",
                           "layer": "persistence"},
                "require_reread": True}
        discarded = obr.review([base])
        self.assertEqual(discarded["findings"], [])
        stale = dict(base, saved={"value": self.MARK_B, "record_id": "ANS-B",
                                  "version": "v2", "layer": "persistence"})
        stale_res = obr.review([stale])
        self.assertEqual(stale_res["findings"][0]["kind"], "saved_shown")
        self.assertEqual(stale_res["findings"][0]["verdict"], "pending_review")
        wrong_col = dict(stale, shown={"value": self.MARK_A_C, "record_id": "ANS-B",
                                       "version": "v2", "layer": "page"})
        wrong_res = obr.review([wrong_col])
        self.assertEqual(wrong_res["findings"][0]["kind"], "saved_shown")
        # 对错答卷的观察不能当同记录有效对照
        wrong_record = dict(stale, reread={"value": self.MARK_B, "record_id": "ANS-B",
                                           "version": "v2", "layer": "persistence"},
                            shown={"value": self.MARK_A_C, "record_id": "ANS-C",
                                   "version": "v2", "layer": "page"})
        bound = obr.review([wrong_record])
        self.assertEqual(bound["findings"], [])
        self.assertIn("saved_shown_binding_unverified",
                      [x.get("kind") for x in bound["not_checked"]])

    def test_page_only_evidence_cannot_infer_persistence_or_other_layers(self):
        res = obr.review([{"id": "ANS-B-page", "record_id": "ANS-B", "version": "v2",
                           "shown": "", "require_reread": True,
                           "evidence": ["page-only.png"]}])
        self.assertEqual(res["findings"], [])
        self.assertIn("reread", [x.get("kind") for x in res["not_checked"]])
        layers = obr.review([], comparisons=[{
            "kind": "request_vs_statistics",
            "left": {"value": "ok", "layer": "request"},
            "right": {"value": "ok", "layer": "statistics"}}])
        self.assertEqual(layers["findings"], [])
        self.assertTrue(any(x.get("kind") == "request_vs_statistics_binding_unverified"
                            and "观察层不同" in x.get("reason", "")
                            for x in layers["not_checked"]))

    def test_same_name_recreated_object_identity_not_reused(self):
        res = obr.review([], comparisons=[{
            "kind": "version_value",
            "left": {"value": self.MARK_B, "object_id": "ANS-B",
                     "object_name": "答卷1", "version": 1},
            "right": {"value": self.MARK_B, "object_id": "ANS-NEW",
                      "object_name": "答卷1", "version": 1},
            "basis": "同对象同版本应一致"}])
        self.assertEqual(res["findings"], [])
        self.assertTrue(any("同名重建" in x.get("reason", "")
                            for x in res["not_checked"]))
        version = obr.review([], comparisons=[{
            "kind": "version_value",
            "left": {"value": "x", "record_id": "ANS-B", "version": 1},
            "right": {"value": "x", "record_id": "ANS-B", "version": 2}}])
        self.assertTrue(any(x.get("kind") == "version_value_binding_unverified"
                            and "版本不一致" in x.get("reason", "")
                            for x in version["not_checked"]))

    def test_row_reorder_must_be_proven_and_unknown_rule_stays_product_decision(self):
        spec = {"distinguish_rows": True, "row_marker_columns": ["行号"],
                "expected_row_order": ["L1", "L2", "L3"]}
        findings, disclosures = fc.check_table(
            ["行号", "项目"], [["L3", "丙"], ["L1", "甲"], ["L2", "乙"]], spec)
        self.assertEqual(disclosures, [])
        self.assertEqual(findings[0]["kind"], "row_order_changed")
        self.assertEqual(findings[0]["actual_order"], ["L3", "L1", "L2"])
        unknown = obr.review([], comparisons=[{
            "kind": "product_rule_unknown", "left": "显示A", "right": "显示B",
            "evidence": ["page.png"]}])
        self.assertEqual(unknown["findings"], [])
        self.assertEqual(unknown["pending_confirmation"][0]["verdict"],
                         "pending_confirmation")


if __name__ == "__main__":
    unittest.main()
