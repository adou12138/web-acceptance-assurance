"""统一缺口视图（gap_view.py）专项测试。

守住五件事：
  1. 三类分账计数正确，且 not_applicable 不进"应覆盖未覆盖"；
  2. 四态汇入 req_issue：deferred/insufficient_evidence + 需求未定义原因才产候选，
     环境/授权原因不产候选（两账不混）；
  3. gap_id 由来源门禁+种类+目标稳定派生，可复算；
  4. attack 的 notices（披露）不进三类缺口；
  5. 缺来源产物只披露不报错；DELIVERY_ROLES 已登记 gap_view 角色。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import gap_view as gv  # noqa: E402
import delivery_bundle as db  # noqa: E402

SCRIPT = ROOT / "scripts" / "gap_view.py"


class CoverageStateTests(unittest.TestCase):
    def test_three_buckets_and_counts(self):
        coverage = {
            "missing_layers": ["L2"],
            "gaps": [{"kind": "feature_uncovered", "layer": "L1", "target": "FP-1",
                      "reason": "无用例"}],
        }
        state = {
            "uncovered_cells": [{"cell_id": "MAT-1", "values": {"role": "guest"}}],
            "value_gaps": [{"dimension": "role", "value": "admin"}],
            "excluded_cells": [{"cell_id": "MAT-2", "reason": "该角色无此入口"}],
        }
        view = gv.build(coverage=coverage, state=state)
        self.assertEqual(view["counts"]["uncovered"], 4)  # missing_layer + 2 gaps + cell? 见下
        # 明确逐项：missing_layer(1) + feature_uncovered(1) + cell(1) + value(1)
        self.assertEqual(view["counts"]["not_applicable"], 1)
        self.assertEqual(view["counts"]["unconfirmed"], 0)
        # not_applicable 不得混入真缺口
        self.assertTrue(all(g["bucket"] == "uncovered" for g in view["uncovered"]))
        self.assertTrue(all(g["bucket"] == "not_applicable"
                            for g in view["not_applicable"]))

    def test_registered_gap_deferred_goes_unconfirmed(self):
        coverage = {"gaps": [{"kind": "registered_gap", "layer": "L2", "target": "FP-9",
                              "reason": "需求未定", "state": "deferred",
                              "gap_id": "GAP-X"}]}
        view = gv.build(coverage=coverage)
        self.assertEqual(view["counts"]["uncovered"], 0)
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertEqual(view["unconfirmed"][0]["registered_gap_id"], "GAP-X")


class ExplorationAttackTests(unittest.TestCase):
    def test_exploration_ready_and_acknowledged(self):
        gate = {"gate": {"ready": ["EXP-1", "EXP-2"], "missing_views": ["keyboard"],
                         "acknowledged_unexplored": [
                             {"id": "EXP-9", "next_action": "下轮补", "owner": "砺衡",
                              "risk": "high"}]}}
        view = gv.build(exploration=gate)
        self.assertEqual(view["counts"]["uncovered"], 3)     # 2 ready + 1 missing_view
        self.assertEqual(view["counts"]["unconfirmed"], 1)   # acknowledged

    def test_attack_notices_not_counted_as_gap(self):
        attack = {"gaps": [{"code": "no_attack_paths", "message": "无攻击路径"}],
                  "notices": [{"code": "single_method_surface", "message": "披露"}],
                  "verdict_ceiling": "待核实"}
        view = gv.build(attack=attack)
        self.assertEqual(view["counts"]["uncovered"], 1)
        self.assertTrue(any("披露" in line for line in view["disclosure"]))


class ApplicabilityAndReqIssueTests(unittest.TestCase):
    def _cases(self, state, reason):
        return {"applicability": {"concurrency": {"state": state, "reason": reason,
                                                  "requirement_ids": ["REQ-7"]}}}

    def test_req_issue_triggered_by_requirement_reason(self):
        view = gv.build(cases=self._cases("deferred", "并发上限需求未定义"))
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertEqual(view["counts"]["req_issue_candidates"], 1)
        cand = view["req_issue_candidates"][0]
        self.assertEqual(cand["source"], "req_issue")
        self.assertEqual(cand["attribute"], "concurrency")
        self.assertEqual(cand["requirement_refs"], ["REQ-7"])
        self.assertIn("不判产品缺陷", cand["note"])

    def test_env_reason_not_req_issue(self):
        view = gv.build(cases=self._cases("insufficient_evidence", "无多账号数据入口"))
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertEqual(view["counts"]["req_issue_candidates"], 0)
        self.assertTrue(any("不属需求未定义" in line for line in view["disclosure"]))

    def test_no_reason_unconfirmed_explicitly_listed(self):
        """无原因的 insufficient_evidence 不得静默跳过：显式列示、不产 req_issue。"""
        cases = {"applicability": {"timing": {"state": "insufficient_evidence", "reason": ""},
                                   "concurrency": {"state": "deferred"}}}
        view = gv.build(cases=cases)
        self.assertEqual(view["counts"]["unconfirmed"], 2)
        self.assertEqual(view["counts"]["req_issue_candidates"], 0)
        no_reason = [e for e in view["unconfirmed"] if e.get("no_reason")]
        self.assertEqual(len(no_reason), 2)
        self.assertEqual(no_reason[0]["disposition"], "未确认（无原因，未汇入 req_issue）")
        self.assertTrue(any("无原因" in line and "timing" in line
                            for line in view["disclosure"]))

    def test_not_applicable_keeps_reason(self):
        view = gv.build(cases=self._cases("not_applicable", "该功能点无并发写入口"))
        self.assertEqual(view["counts"]["not_applicable"], 1)
        self.assertEqual(view["not_applicable"][0]["reason"], "该功能点无并发写入口")


class ChangeImpactTests(unittest.TestCase):
    def test_dirty_cases_unconfirmed_and_impacted_uncovered(self):
        payload = {"design_id": "DSN-1",
                   "dirty_case_ids": ["TC-01", "TC-02"],
                   "uncovered_impacted_requirements": ["REQ-09"]}
        view = gv.build(change_impact=payload)
        self.assertEqual(view["counts"]["unconfirmed"], 2)   # dirty 待重跑
        self.assertEqual(view["counts"]["uncovered"], 1)     # 影响需求无用例
        self.assertEqual(view["design_basis"], "DSN-1")
        self.assertTrue(all("change_impact" == e["source_gate"]
                            for e in view["unconfirmed"] + view["uncovered"]))


class AttributionTests(unittest.TestCase):
    def test_valid_gap_reference_resolved(self):
        state = {"uncovered_cells": [{"cell_id": "MAT-1", "values": {}}]}
        gap_id = gv.build(state=state)["uncovered"][0]["gap_id"]
        view = gv.build(state=state, attribution={"attributions": [
            {"defect_id": "BUG-1", "missed_by": f"gap:{gap_id}"}]})
        self.assertEqual(view["counts"]["attributions"], 1)
        self.assertEqual(view["counts"]["attribution_gaps"], 0)
        self.assertEqual(view["attributions"][0]["kind"], "gap")

    def test_unknown_gap_reference_disclosed(self):
        view = gv.build(attribution={"attributions": [
            {"defect_id": "BUG-1", "missed_by": "gap:GAP-nope"}]})
        self.assertEqual(view["counts"]["attributions"], 0)
        self.assertEqual(view["counts"]["attribution_gaps"], 1)
        self.assertTrue(any("反查" in line for line in view["disclosure"]))

    def test_weak_assertion_prefix_and_unreachable(self):
        view = gv.build(attribution={"attributions": [
            {"defect_id": "BUG-1", "missed_by": "weak_assertion:AS-07"},
            {"defect_id": "BUG-2", "missed_by": "weak_assertion:7"},
            {"defect_id": "BUG-3", "missed_by": "unreachable:授权"},
            {"defect_id": "BUG-4", "missed_by": "unknown:X"}]})
        self.assertEqual(view["counts"]["attributions"], 2)      # AS-07 + unreachable
        self.assertEqual(view["counts"]["attribution_gaps"], 2)  # 7 + unknown


class OracleCrossEmbedTests(unittest.TestCase):
    def test_oracle_cross_embedded_as_disclosure(self):
        cross = {"matrix": [{"method": "boundary", "oracle_source": "independent",
                             "orc_source": "REQ", "count": 2}]}
        view = gv.build(oracle_cross=cross)
        self.assertEqual(view["oracle_cross"], cross)
        self.assertTrue(any("判据形式交叉表" in line for line in view["disclosure"]))


class FrontierAndBackfillTests(unittest.TestCase):
    def test_frontier_extracted_from_exploration_gate(self):
        gate = {"gate": {"ready": [], "next_actions": {"frontier": {
            "seen_fingerprints": ["FP-a"], "novel_fingerprints": ["FP-b"],
            "units_by_fingerprint": {"FP-a": ["EXP-1"], "FP-b": ["EXP-2"]}}}}}
        view = gv.build(exploration=gate)
        self.assertEqual(view["frontier"]["novel_fingerprints"], ["FP-b"])
        self.assertTrue(any("前沿指纹" in line for line in view["disclosure"]))

    def test_attributed_gap_gets_linked_defects(self):
        state = {"uncovered_cells": [{"cell_id": "MAT-1", "values": {}}]}
        gap_id = gv.build(state=state)["uncovered"][0]["gap_id"]
        view = gv.build(state=state, attribution={"attributions": [
            {"defect_id": "BUG-7", "missed_by": f"gap:{gap_id}"}]})
        self.assertEqual(view["uncovered"][0]["linked_defects"], ["BUG-7"])
        self.assertIn("reclassification_suggestion", view["uncovered"][0])

    def test_every_entry_carries_version(self):
        view = gv.build(state={"uncovered_cells": [{"cell_id": "MAT-1", "values": {}}]})
        self.assertTrue(all(e["tool_version"] == gv.TOOL_VERSION
                            for e in view["uncovered"] + view["unconfirmed"]
                            + view["not_applicable"]))


class StabilityAndCliTests(unittest.TestCase):
    def test_gap_id_stable(self):
        a = gv.build(state={"uncovered_cells": [{"cell_id": "MAT-1", "values": {}}]})
        b = gv.build(state={"uncovered_cells": [{"cell_id": "MAT-1", "values": {}}]})
        self.assertEqual(a["uncovered"][0]["gap_id"], b["uncovered"][0]["gap_id"])
        self.assertTrue(a["uncovered"][0]["gap_id"].startswith("GAP-"))

    def test_missing_sources_disclosed_not_error(self):
        view = gv.build()
        self.assertEqual(view["counts"]["total"], 0)
        self.assertTrue(any("缺失" in line for line in view["disclosure"]))

    def test_cli_workspace_and_emit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "coverage-matrix.json").write_text(json.dumps(
                {"missing_layers": ["L2"], "gaps": []}), encoding="utf-8")
            (root / "cases-demo.json").write_text(json.dumps(
                {"applicability": {"timing": {"state": "deferred",
                                              "reason": "超时需求未明确"}}}),
                encoding="utf-8")
            out = root / "gap-view.json"
            req = root / "req-issue.json"
            rc = gv.main(["--workspace", str(root), "--out", str(out),
                          "--emit-req-issues", str(req)])
            self.assertEqual(rc, 0)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["counts"]["uncovered"], 1)
            self.assertEqual(view["counts"]["req_issue_candidates"], 1)
            issues = json.loads(req.read_text(encoding="utf-8"))
            self.assertEqual(len(issues["candidates"]), 1)

    def test_cli_no_input_returns_2(self):
        self.assertEqual(gv.main([]), 2)


class DeliveryRegistrationTests(unittest.TestCase):
    def test_gap_view_role_registered_optional(self):
        spec = next((r for r in db.DELIVERY_ROLES if r["role"] == "gap_view"), None)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["glob"], "gap-view.json")
        self.assertFalse(spec["required"])

    def test_manifest_includes_gap_view_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "gap-view.json").write_text(json.dumps({"counts": {}}), encoding="utf-8")
            roles = {item["role"]: item for item in db.discover(root)}
            self.assertIn("gap_view", roles)
            self.assertEqual(roles["gap_view"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
