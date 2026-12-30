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
import subprocess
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
        # 旧 excluded_cells 只有理由，没有人工批准：保留为未确认，不能直接记已批准豁免。
        self.assertEqual(view["counts"]["not_applicable"], 0)
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertTrue(all(g["bucket"] == "uncovered" for g in view["uncovered"]))
        self.assertTrue(all(g["bucket"] == "not_applicable"
                            for g in view["not_applicable"]))

    def test_uncovered_remediation_guard_counts_missing(self):
        """口径②：真缺口两者皆缺计待补计划数；字段归一为空串。"""
        coverage = {"gaps": [{"kind": "feature_uncovered", "layer": "L1",
                              "target": "FP-1", "reason": "无用例"}]}
        view = gv.build(coverage=coverage)
        self.assertEqual(view["counts"]["uncovered_without_remediation"], 1)
        entry = view["uncovered"][0]
        self.assertEqual(entry["next_action"], "")
        self.assertEqual(entry["deadline"], "")
        self.assertNotIn("remediation_field_issue", entry)
        self.assertEqual(view["remediation_guard"]["field_issue_gap_ids"], [])

    def test_uncovered_remediation_field_issues(self):
        """口径②字段级守卫：只给其一/期限非法均计字段问题，不阻断。"""
        coverage = {"gaps": [
            {"kind": "a", "layer": "L1", "target": "T1", "reason": "r",
             "next_action": "补一条负向用例"},
            {"kind": "b", "layer": "L1", "target": "T2", "reason": "r",
             "next_action": "补测", "deadline": "2026/13/40"},
        ]}
        view = gv.build(coverage=coverage)
        self.assertEqual(view["counts"]["uncovered_remediation_field_issues"], 2)
        self.assertEqual(view["counts"]["uncovered_without_remediation"], 0)
        reasons = " ".join(e["remediation_field_issue"] for e in view["uncovered"])
        self.assertIn("成对登记", reasons)
        self.assertIn("非法日期", reasons)
        self.assertEqual(view["remediation_guard"]["field_issue_gap_ids"],
                         sorted(g["gap_id"] for g in view["uncovered"]))

    def test_uncovered_remediation_complete_pair_passes(self):
        coverage = {"gaps": [{"kind": "a", "layer": "L1", "target": "T1", "reason": "r",
                              "next_action": "补一条负向用例", "deadline": "2026-12-20"}]}
        view = gv.build(coverage=coverage)
        self.assertEqual(view["counts"]["uncovered_without_remediation"], 0)
        self.assertEqual(view["counts"]["uncovered_remediation_field_issues"], 0)
        self.assertEqual(view["uncovered"][0]["deadline"], "2026-12-20")

    def test_approved_state_exclusion_and_pending_legacy_exclusion(self):
        approved = {"excluded_cells": [{
            "cell_id": "MAT-2", "reason": "该角色无此入口",
            "approved_by": "product-owner", "approval_status": "approved",
            "approval_ref": "AMD-7"}],
            "value_gaps": []}
        view = gv.build(state=approved)
        self.assertEqual(view["counts"]["not_applicable"], 1)
        self.assertEqual(view["counts"]["unconfirmed"], 0)

        agent = {"excluded_cells": [{
            "cell_id": "MAT-3", "reason": "我认为不需要", "approved_by": "agent"}],
            "value_gaps": []}
        view = gv.build(state=agent)
        self.assertEqual(view["counts"]["not_applicable"], 0)
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertEqual(view["unconfirmed"][0]["kind"], "cell_exclusion_pending_approval")

        executor = {"excluded_cells": [{
            "cell_id": "MAT-5", "reason": "执行人自批", "approved_by": "executor",
            "approval_status": "approved"}], "value_gaps": []}
        view = gv.build(state=executor)
        self.assertEqual(view["counts"]["not_applicable"], 0)
        self.assertEqual(view["counts"]["unconfirmed"], 1)

        mixed = {"excluded_cells": [
            {"cell_id": "MAT-4", "reason": "已批准", "approved_by": "owner",
             "approval_status": "approved"},
            {"cell_id": "MAT-4", "reason": "仍有异议", "approved_by": "agent"},
        ], "value_gaps": []}
        view = gv.build(state=mixed)
        self.assertEqual(view["counts"]["not_applicable"], 0)
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertTrue(view["unconfirmed"][0]["duplicate_exclusion_conflict"])

    def test_pending_exclusions_are_not_lost_if_uncovered_list_omitted(self):
        view = gv.build(state={
            "uncovered_cells": [], "excluded_cells": [],
            "pending_exclusions": [{"cell_id": "MAT-P", "reason": "只有理由"}],
            "value_gaps": []})
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertEqual(view["unconfirmed"][0]["target"], "MAT-P")

    def test_exclusion_rows_without_ids_are_not_merged_as_empty_id(self):
        view = gv.build(state={
            "uncovered_cells": [], "value_gaps": [],
            "pending_exclusions": [{"reason": "异常 pending 1"}, {"reason": "异常 pending 2"}],
            "excluded_cells": [{"reason": "异常 excluded 1"}, {"reason": "异常 excluded 2"}]})
        self.assertEqual(view["counts"]["unconfirmed"], 4)

    def test_invalid_cell_execution_evidence_is_unconfirmed(self):
        view = gv.build(state={
            "uncovered_cells": [], "value_gaps": [],
            "evidence_issues": [{"cell": "MAT-1", "case_id": "TC-1",
                                  "attempt_id": "ATT-FAKE",
                                  "reason": "attempt_not_in_pass_fail_outcomes"}]})
        row = next(item for item in view["unconfirmed"]
                   if item["kind"] == "cell_execution_evidence_invalid")
        self.assertEqual(row["target"], "MAT-1")
        self.assertIn("ATT-FAKE", str(row["evidence_issue"]))

    def test_incompatible_execution_summary_is_disclosed(self):
        view = gv.build(state={
            "uncovered_cells": [], "value_gaps": [],
            "gaps": [{"code": "execution_summary_incompatible", "message": "不可比"}]})
        self.assertTrue(any(item["kind"] == "execution_summary_incompatible"
                            for item in view["unconfirmed"]))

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

    def test_same_requirement_across_attributes_merges_sources(self):
        cases = {"applicability": {
            "concurrency": {"state": "deferred", "reason": "并发上限需求未定义",
                            "requirement_ids": ["REQ-7"]},
            "reliability": {"state": "insufficient_evidence", "reason": "恢复时长需求未明确",
                            "requirement_ids": ["REQ-7"]},
        }}
        view = gv.build(cases=cases)
        self.assertEqual(view["counts"]["unconfirmed"], 2)
        self.assertEqual(view["counts"]["req_issue_candidates"], 1)
        cand = view["req_issue_candidates"][0]
        self.assertEqual(cand["requirement_refs"], ["REQ-7"])
        self.assertFalse(cand["requirement_unlinked"])
        self.assertEqual(cand["attributes"], ["concurrency", "reliability"])
        self.assertEqual(cand["reasons"], ["并发上限需求未定义", "恢复时长需求未明确"])
        self.assertEqual(len(cand["sources"]), 2)
        source_gap_ids = {source["gap_id"] for source in cand["sources"]}
        self.assertEqual(source_gap_ids,
                         {entry["gap_id"] for entry in view["unconfirmed"]
                          if entry["source_gate"] == "applicability"})
        self.assertTrue(all(source["gap_id"] for source in cand["sources"]))
        self.assertFalse(any("不属需求未定义" in line for line in view["disclosure"]))

    def test_unlinked_requirement_candidate_is_retained_and_disclosed_separately(self):
        cases = {"applicability": {
            "concurrency": {"state": "deferred", "reason": "并发上限需求未定义",
                            "requirement_ids": []},
        }}
        view = gv.build(cases=cases)
        self.assertEqual(view["counts"]["req_issue_candidates"], 1)
        cand = view["req_issue_candidates"][0]
        self.assertEqual(cand["requirement_refs"], [])
        self.assertTrue(cand["requirement_unlinked"])
        self.assertEqual(cand["attributes"], ["concurrency"])
        self.assertEqual(cand["reasons"], ["并发上限需求未定义"])
        self.assertEqual(len(cand["sources"]), 1)
        self.assertEqual(view["unlinked_req_issue_candidates"], [cand])
        self.assertEqual(view["req_issue_candidate_groups"]["unlinked"], [cand])
        self.assertTrue(any("未提供 requirement_ids" in line and "未伪造需求关联" in line
                            for line in view["disclosure"]))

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


class OpenQuestionTests(unittest.TestCase):
    def test_unresolved_questions_survive_into_unconfirmed_gaps(self):
        cases = {
            "acceptance": [{"id": "AC-02", "requirement_id": "REQ-1",
                            "open_question_ids": ["P-01"]}],
            "open_questions": [
                {"issue_id": "P-01", "status": "pending", "unresolved": True,
                 "question": "批量恢复上限是多少？", "feature_id": "FP-2",
                 "owner": "产品甲", "next_step": "确认上限"},
                {"issue_id": "B-01", "status": "blocking", "unresolved": True,
                 "question": "保留期多久？", "feature_id": "FP-4"},
                {"issue_id": "DONE-1", "status": "resolved", "unresolved": False,
                 "question": "已确认问题"},
            ],
        }
        view = gv.build(cases=cases)
        self.assertEqual(view["counts"]["unconfirmed"], 2)
        rows = {row["target"]: row for row in view["unconfirmed"]}
        self.assertEqual(rows["P-01"]["requirement_refs"], ["REQ-1"])
        self.assertEqual(rows["P-01"]["owner"], "产品甲")
        self.assertIn("批量恢复上限", rows["P-01"]["reason"])
        self.assertTrue(rows["P-01"]["open_question"])
        self.assertEqual(rows["B-01"]["requirement_refs"], [])
        self.assertTrue(rows["B-01"]["requirement_unlinked"])
        self.assertNotIn("DONE-1", rows)

    def test_malformed_open_questions_are_disclosed_not_dropped(self):
        view = gv.build(cases={"open_questions": ["bad"]})
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertEqual(view["unconfirmed"][0]["kind"], "open_question_invalid")

    def test_duplicate_question_ids_with_different_text_are_not_silently_merged(self):
        cases = {"open_questions": [
            {"issue_id": "P-01", "question": "上限是多少？"},
            {"issue_id": "P-01", "question": "删除后能否恢复？"},
        ]}
        view = gv.build(cases=cases)
        self.assertEqual(view["counts"]["unconfirmed"], 2)
        self.assertEqual([row["target"] for row in view["unconfirmed"]],
                         ["P-01", "P-01#index-1"])
        self.assertTrue(view["unconfirmed"][1]["duplicate_question_id"])
        self.assertIn("删除后能否恢复", view["unconfirmed"][1]["reason"])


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

    def test_verified_post_change_pass_clears_pending_but_not_dirty_history(self):
        payload = {"design_id": "DSN-1", "design_hash": "sha256:changed",
                   "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "sha256:changed"},
                     "outcomes": {"TC-01": {"status": "PASS", "attempt_ids": ["A-2"]}}}
        view = gv.build(change_impact=payload, execution=execution)
        self.assertEqual(view["dirty_case_ids"], ["TC-01"])
        self.assertEqual(view["pending_dirty_case_ids"], [])
        self.assertEqual(view["counts"]["unconfirmed"], 0)
        self.assertEqual(view["dirty_case_resolutions"]["TC-01"]["status"], "rerun_done")
        self.assertEqual(view["dirty_case_resolutions"]["TC-01"]["result"], "PASS")

    def test_verified_post_change_fail_is_rerun_done_without_erasing_failure(self):
        payload = {"design_hash": "sha256:changed", "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "sha256:changed"},
                     "outcomes": {"TC-01": {"status": "FAIL", "attempt_ids": ["A-2"]}}}
        view = gv.build(change_impact=payload, execution=execution)
        self.assertEqual(view["pending_dirty_case_ids"], [])
        self.assertEqual(view["counts"]["unconfirmed"], 0)
        resolution = view["dirty_case_resolutions"]["TC-01"]
        self.assertEqual(resolution["status"], "rerun_done")
        self.assertEqual(resolution["result"], "FAIL")
        self.assertIn("首败/缺陷历史", resolution["history_note"])

    def test_matching_hash_without_optional_compatible_flag_is_version_basis(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"baseline": {"design_hash": "h1"},
                     "outcomes": {"TC-01": {"status": "PASS", "attempt_ids": ["A-2"]}}}
        view = gv.build(change_impact=payload, execution=execution)
        self.assertEqual(view["pending_dirty_case_ids"], [])
        self.assertEqual(view["dirty_case_resolutions"]["TC-01"]["basis_type"],
                         "design_hash")

    def test_build_accepts_direct_outcomes_mapping(self):
        payload = {"dirty_case_ids": ["TC-01"],
                   "dirty_marked_at": "2026-12-05T10:00:00+00:00"}
        outcomes = {"TC-01": {"status": "PASS", "attempt_ids": ["A-2"],
                              "last_pass_fail_status": "PASS",
                              "last_pass_fail_at": "2026-12-05T10:05:00+00:00"}}
        for kwargs in ({"outcomes": outcomes}, {"execution": outcomes}):
            with self.subTest(kwargs=list(kwargs)):
                view = gv.build(change_impact=payload, **kwargs)
                self.assertEqual(view["pending_dirty_case_ids"], [])
                self.assertTrue(view["execution_basis"]["provided"])

    def test_pass_without_time_or_version_basis_stays_pending(self):
        payload = {"design_id": "DSN-1", "dirty_case_ids": ["TC-01"]}
        execution = {"outcomes": {"TC-01": {"status": "PASS"}}}
        view = gv.build(change_impact=payload, execution=execution)
        self.assertEqual(view["dirty_case_ids"], ["TC-01"])
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertEqual(view["counts"]["unconfirmed"], 1)
        self.assertIn("时间/版本依据不足", view["unconfirmed"][0]["reason"])
        self.assertTrue(any("时间/版本依据不足" in line for line in view["disclosure"]))

    def test_explicit_post_change_timestamp_can_confirm_rerun_without_hash(self):
        payload = {"dirty_case_ids": ["TC-01"], "dirty_marked_at": "2026-12-05T10:00:00+00:00"}
        execution = {"outcomes": {"TC-01": {
            "status": "PASS", "attempt_ids": ["A-2"],
            "last_finish_at": "2026-12-05T10:05:00+00:00"}}}
        view = gv.build(change_impact=payload, execution=execution)
        self.assertEqual(view["pending_dirty_case_ids"], [])
        self.assertEqual(view["dirty_case_resolutions"]["TC-01"]["basis_type"], "timestamp")

    def test_execution_before_change_marker_does_not_clear_pending(self):
        payload = {"dirty_case_ids": ["TC-01"], "dirty_marked_at": "2026-12-05T10:00:00+00:00"}
        execution = {"outcomes": {"TC-01": {
            "status": "PASS", "attempt_ids": ["A-1"],
            "last_finish_at": "2026-12-05T09:55:00+00:00"}}}
        view = gv.build(change_impact=payload, execution=execution)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertIn("早于", "；".join(view["dirty_pending_reasons"]["TC-01"]))

    def test_explicit_rerun_done_requires_attempt_id_not_evidence_alone(self):
        payload = {"dirty_case_ids": ["TC-01", "TC-02"]}
        dispositions = {
            "TC-01": {"status": "rerun_done"},
            "TC-02": {"status": "rerun_done",
                      "evidence": "runs/TC-02/ledger.jsonl"},
        }
        view = gv.build(change_impact=payload, dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01", "TC-02"])
        self.assertNotIn("TC-02", view["dirty_case_resolutions"])
        for cid in ("TC-01", "TC-02"):
            issues = [issue for issue in view["dirty_disposition_issues"] if cid in issue]
            self.assertTrue(any("attempt_id" in issue for issue in issues), issues)
            self.assertTrue(any("attempt_id" in reason
                                for reason in view["dirty_pending_reasons"][cid]))

    def test_forged_attempt_does_not_close_explicit_rerun_done(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "h1"},
                     "outcomes": {"TC-01": {
                         "status": "NOT_RUN", "attempt_ids": [],
                         "pass_fail_attempt_ids": []}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-FAKE",
            "evidence": "runs/TC-01/ledger.jsonl"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertNotIn("TC-01", view["dirty_case_resolutions"])
        self.assertTrue(any("ATT-FAKE" in issue
                            for issue in view["dirty_disposition_issues"]))
        self.assertTrue(any("ATT-FAKE" in reason
                            for reason in view["dirty_pending_reasons"]["TC-01"]))

    def test_forged_attempt_is_not_masked_by_another_valid_attempt_for_same_case(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "h1"},
                     "outcomes": {"TC-01": {
                         "status": "PASS", "attempt_ids": ["ATT-REAL"],
                         "pass_fail_attempt_ids": ["ATT-REAL"],
                         "last_pass_fail_status": "PASS",
                         "last_pass_fail_attempt_id": "ATT-REAL"}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-FAKE"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertTrue(any("ATT-FAKE" in reason
                            for reason in view["dirty_pending_reasons"]["TC-01"]))

    def test_attempt_from_other_case_does_not_close_explicit_rerun_done(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "h1"},
                     "outcomes": {
                         "TC-01": {"status": "NOT_RUN", "attempt_ids": [],
                                   "pass_fail_attempt_ids": []},
                         "TC-02": {"status": "PASS", "attempt_ids": ["ATT-OTHER"],
                                   "pass_fail_attempt_ids": ["ATT-OTHER"],
                                   "last_pass_fail_status": "PASS"}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-OTHER"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertNotIn("TC-01", view["dirty_case_resolutions"])
        self.assertTrue(any("ATT-OTHER" in issue and "TC-01" in issue
                            for issue in view["dirty_disposition_issues"]))
        self.assertTrue(any("ATT-OTHER" in reason
                            for reason in view["dirty_pending_reasons"]["TC-01"]))

    def test_valid_attempt_closes_explicit_rerun_done_and_keeps_evidence_auxiliary(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "h1"},
                     "outcomes": {"TC-01": {
                         "status": "PASS", "attempt_ids": ["ATT-REAL"],
                         "pass_fail_attempt_ids": ["ATT-REAL"],
                         "last_pass_fail_status": "PASS",
                         "last_pass_fail_attempt_id": "ATT-REAL",
                         "last_pass_fail_at": "2026-12-05T10:05:00+00:00"}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-REAL",
            "evidence": "runs/TC-01/finish.jsonl"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], [])
        resolution = view["dirty_case_resolutions"]["TC-01"]
        self.assertEqual(resolution["attempt_id"], "ATT-REAL")
        self.assertEqual(resolution["result"], "PASS")
        self.assertEqual(resolution["evidence"], "runs/TC-01/finish.jsonl")

    def test_begin_only_attempt_does_not_close_explicit_rerun_done(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"compatible": True, "baseline": {"design_hash": "h1"},
                     "outcomes": {"TC-01": {
                         "status": "BLOCKED", "attempt_ids": [],
                         "unfinished_attempts": ["ATT-BEGIN"],
                         "pass_fail_attempt_ids": []}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-BEGIN"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertTrue(any("ATT-BEGIN" in issue
                            for issue in view["dirty_disposition_issues"]))

    def test_legacy_summary_accepts_completed_attempt_with_last_pass_fail_status(self):
        payload = {"design_hash": "h1", "dirty_case_ids": ["TC-01"]}
        execution = {"baseline": {"design_hash": "h1"},
                     "outcomes": {"TC-01": {
                         "status": "PASS", "attempt_ids": ["ATT-OLD"],
                         "last_pass_fail_status": "PASS"}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-OLD"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], [])
        self.assertEqual(view["dirty_case_resolutions"]["TC-01"]["attempt_id"],
                         "ATT-OLD")

    def test_valid_attempt_still_requires_matching_design_basis(self):
        payload = {"design_hash": "changed", "dirty_case_ids": ["TC-01"]}
        execution = {"baseline": {"design_hash": "old"},
                     "outcomes": {"TC-01": {
                         "status": "PASS", "attempt_ids": ["ATT-REAL"],
                         "pass_fail_attempt_ids": ["ATT-REAL"],
                         "last_pass_fail_status": "PASS"}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-REAL"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertTrue(any("不一致" in reason
                            for reason in view["dirty_pending_reasons"]["TC-01"]))

    def test_valid_attempt_still_requires_post_marker_completion_time(self):
        payload = {"dirty_case_ids": ["TC-01"],
                   "dirty_marked_at": "2026-12-05T10:00:00+00:00"}
        execution = {"outcomes": {"TC-01": {
            "status": "PASS", "attempt_ids": ["ATT-REAL"],
            "pass_fail_attempt_ids": ["ATT-REAL"],
            "last_pass_fail_status": "PASS",
            "last_pass_fail_at": "2026-12-05T09:55:00+00:00"}}}
        dispositions = {"TC-01": {
            "status": "rerun_done", "attempt_id": "ATT-REAL"}}
        view = gv.build(change_impact=payload, execution=execution,
                        dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertTrue(any("早于" in reason
                            for reason in view["dirty_pending_reasons"]["TC-01"]))

    def test_deferred_without_reason_or_approval_stays_pending(self):
        payload = {"dirty_case_ids": ["TC-01", "TC-02"]}
        dispositions = {
            "TC-01": {"status": "deferred", "reason": "下轮处理"},  # 未批准
            "TC-02": {"status": "deferred", "approved": True},      # 无原因
        }
        view = gv.build(change_impact=payload, dirty_dispositions=dispositions)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01", "TC-02"])
        self.assertEqual(view["counts"]["unconfirmed"], 2)
        self.assertTrue(all(e["kind"] == "dirty_case_rerun_pending"
                            for e in view["unconfirmed"]))

    def test_reasoned_approved_deferral_and_amendment_resolve_pending_only(self):
        payload = {"dirty_case_ids": ["TC-01", "TC-02", "TC-03"]}
        dispositions = {
            "TC-01": {"status": "deferred", "reason": "授权窗口不足",
                      "approval_status": "approved"},
            "TC-02": {"status": "amended", "reason": "需求已改，用例同步修订",
                      "approval": {"status": "approved", "by": "owner"}},
        }
        phase_state = {"amendments": [{
            "id": "AMD-9", "status": "approved", "note": "TC-03 随需求修订",
            "case_ids": ["TC-03"], "approval": {"by": "owner"}}]}
        view = gv.build(change_impact=payload, dirty_dispositions=dispositions,
                        phase_state=phase_state)
        self.assertEqual(view["pending_dirty_case_ids"], [])
        self.assertEqual(view["counts"]["unconfirmed"], 0)
        self.assertEqual(view["dirty_case_resolutions"]["TC-03"]["status"], "amended")
        self.assertEqual(view["dirty_case_resolutions"]["TC-03"]["amendment_id"], "AMD-9")

    def test_unapproved_phase_amendment_does_not_resolve_and_note_is_not_case_link(self):
        payload = {"dirty_case_ids": ["TC-01", "TC-02"]}
        phase_state = {"amendments": [
            {"id": "AMD-1", "status": "awaiting_approval", "note": "TC-01 延期",
             "case_ids": ["TC-01"]},
            {"id": "AMD-2", "status": "approved", "note": "TC-02 延期"},
        ]}
        view = gv.build(change_impact=payload, phase_state=phase_state)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01", "TC-02"])
        self.assertEqual(view["counts"]["unconfirmed"], 2)

    def test_phase_approved_status_with_empty_approval_detail_does_not_close_dirty(self):
        payload = {"dirty_case_ids": ["TC-01"]}
        phase_state = {"amendments": [{
            "id": "AMD-EMPTY", "status": "approved", "reason": "延期",
            "case_ids": ["TC-01"], "approval": {}}]}
        view = gv.build(change_impact=payload, phase_state=phase_state)
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertEqual(view["counts"]["unconfirmed"], 1)

    def test_missing_execution_ledger_is_disclosed_without_clearing_dirty(self):
        view = gv.build(change_impact={"dirty_case_ids": ["TC-01"]})
        self.assertEqual(view["pending_dirty_case_ids"], ["TC-01"])
        self.assertTrue(any("未提供执行台账" in line for line in view["disclosure"]))


class DirtyLedgerIntegrationTests(unittest.TestCase):
    def test_real_ledger_pass_with_matching_design_hash_closes_only_pending(self):
        import importlib.util
        ledger_path = ROOT / "scripts" / "execution_ledger.py"
        spec = importlib.util.spec_from_file_location("ledger_for_dirty_test", ledger_path)
        ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ledger)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            workspace = folder / "run"
            design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
            context = {"target_url": "https://example.invalid/test", "environment": "test",
                       "application_version": "build-1", "feature_flags": {},
                       "role_scope": ["editor"], "dependency_mode": "sandbox"}
            evidence = folder / "observations.txt"
            evidence.write_text("fixture evidence", encoding="utf-8")
            case_id = design["testcases"][0]["id"]
            designed_case = next(item for item in design["testcases"] if item["id"] == case_id)
            assertions = [{"check": item["check"], "actual": "ok", "matched": True}
                          for item in designed_case["assertions"]]
            ledger.initialize(workspace, design, context, "ROUND-1", [])
            ledger.begin(workspace, design, context, "ATT-DIRTY-1", case_id, "rerun dirty case")
            ledger.finish(workspace, design, context, "ATT-DIRTY-1", "PASS", "none",
                          [str(evidence)], assertions,
                          "none", [], "test only")
            summary = ledger.summarize(workspace, design, context, [])
            design_hash = summary["baseline"]["design_hash"]
            impact = {"design_hash": design_hash, "dirty_case_ids": [case_id]}
            view = gv.build(change_impact=impact, execution=summary)
            self.assertEqual(view["dirty_case_ids"], [case_id])
            self.assertEqual(view["pending_dirty_case_ids"], [])
            self.assertEqual(view["dirty_case_resolutions"][case_id]["status"], "rerun_done")
            self.assertEqual(view["dirty_case_resolutions"][case_id]["result"], "PASS")

            explicit = gv.build(
                change_impact=impact, execution=summary,
                dirty_dispositions={case_id: {
                    "status": "rerun_done", "attempt_id": "ATT-DIRTY-1",
                    "evidence": "auxiliary reference only"}})
            self.assertEqual(explicit["pending_dirty_case_ids"], [])
            self.assertEqual(
                explicit["dirty_case_resolutions"][case_id]["attempt_id"], "ATT-DIRTY-1")

            forged = gv.build(
                change_impact=impact, execution=summary,
                dirty_dispositions={case_id: {
                    "status": "rerun_done", "attempt_id": "ATT-FAKE"}})
            self.assertEqual(forged["pending_dirty_case_ids"], [case_id])
            self.assertTrue(any("ATT-FAKE" in issue
                                for issue in forged["dirty_disposition_issues"]))

            changed = gv.build(change_impact={**impact, "design_hash": "different-design"},
                                execution=summary)
            self.assertEqual(changed["pending_dirty_case_ids"], [case_id])
            self.assertTrue(any("不一致" in reason
                                for reason in changed["dirty_pending_reasons"][case_id]))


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

    def test_all_sources_missing_is_partial_and_unknown_is_not_zero(self):
        view = gv.build()
        self.assertEqual(view.get("coverage_status"), "partial")
        self.assertEqual(view["counts"]["total"], 0)  # 实际条目数，不伪造缺口
        self.assertEqual(set(view["missing_sources"]), {
            "coverage", "state", "exploration", "attack", "change_impact", "cases"})
        self.assertEqual(view["sources_present"], {
            name: False for name in (
                "coverage", "state", "exploration", "attack", "change_impact",
                "cases", "blind_spots")})
        self.assertTrue(any("未知不等于0" in line for line in view["disclosure"]))

    def test_empty_cases_object_is_present_not_missing(self):
        view = gv.build(cases={})
        self.assertTrue(view["sources_present"]["cases"])
        self.assertNotIn("cases", view["missing_sources"])
        self.assertEqual(view["counts"]["total"], 0)

    def test_all_six_base_sources_present_is_complete(self):
        sources = {name: {} for name in (
            "coverage", "state", "exploration", "attack", "change_impact", "cases")}
        view = gv.build(**sources)
        self.assertEqual(view["coverage_status"], "complete")
        self.assertEqual(view["missing_sources"], [])
        # oracle_cross/attribution 是可选增强，不影响六类基础来源完整性。
        self.assertNotIn("oracle_cross", view["sources_present"])
        self.assertNotIn("attribution", view["sources_present"])

    def test_stale_coverage_design_hash_is_disclosed_not_auto_dirty_or_covered(self):
        old_hash = "a" * 64
        new_hash = "b" * 64
        coverage = {"design_basis": {"id": "DSN-1", "design_hash": old_hash}}
        impact = {"design_hash": new_hash, "dirty_case_ids": []}
        view = gv.build(coverage=coverage, change_impact=impact)
        self.assertEqual(view["stale_design_basis"], ["coverage"])
        self.assertEqual(view["design_hash_mismatches"][0]["source"], "coverage")
        self.assertTrue(any("设计哈希不一致" in line for line in view["disclosure"]))

    def test_missing_change_impact_explicitly_asks_for_change_review(self):
        view = gv.build(cases={})
        self.assertTrue(any("变更影响" in line and "重算" in line
                            for line in view["disclosure"]))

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

    def test_cli_reads_execution_and_dirty_dispositions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            impact = root / "impact.json"
            execution = root / "execution.json"
            dispositions = root / "dirty.json"
            out = root / "gap-view.json"
            impact.write_text(json.dumps({"design_hash": "h1", "dirty_case_ids": ["TC-1"]}),
                              encoding="utf-8")
            execution.write_text(json.dumps({
                "compatible": True, "baseline": {"design_hash": "h1"},
                "outcomes": {"TC-1": {"status": "PASS", "attempt_ids": ["A-1"]}}}),
                encoding="utf-8")
            dispositions.write_text(json.dumps({"TC-OTHER": {
                "status": "deferred", "reason": "不在本次标脏集合，不应生效"}}),
                encoding="utf-8")
            run = subprocess.run([sys.executable, str(SCRIPT), "--change-impact", str(impact),
                                  "--execution", str(execution),
                                  "--dirty-dispositions", str(dispositions),
                                  "--out", str(out)], capture_output=True, text=True,
                                 encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["pending_dirty_case_ids"], [])
            self.assertTrue(view["execution_basis"]["provided"])
            self.assertTrue(view["dirty_dispositions_basis"]["provided"])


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


class ReentryCandidatesTests(unittest.TestCase):
    """Z3 回灌链（2026-12-14 终裁）：归因反查下游派生视图，机制级验收三条成条。"""

    def test_hit_invalid_and_missing_each_become_entries(self):
        """机制级验收：一条 gap: 命中（经 weak_assertion 旁证反查链）、
        一条形态非法、一条目标不存在——各成条（候选/拒绝分账）。"""
        attribution = {"attributions": [
            {"defect_id": "BUG-1", "missed_by": "weak_assertion:AS-001"},
            {"defect_id": "BUG-2", "missed_by": "bogus:X"},
            {"defect_id": "BUG-3", "missed_by": "gap:G-999"},
        ]}
        unregistered = ["ATT-9",
                        {"attempt_id": "ATT-10", "surf_id": "SURF-X",
                         "case_id": "TC-2"}]
        view = gv.build(attribution=attribution, unregistered=unregistered)
        reentry = view["reentry_candidates"]
        self.assertEqual(reentry["counts"]["candidates"], 3)
        self.assertEqual(reentry["counts"]["rejected"], 2)
        sources = {c["source"] for c in reentry["candidates"]}
        self.assertEqual(sources, {"attribution_reentry", "unregistered_expansion"})
        hit = next(c for c in reentry["candidates"]
                   if c["defect_id"] == "BUG-1")
        self.assertEqual(hit["kind"], "weak_assertion")
        self.assertEqual(hit["ref"], "AS-001")
        unreg = next(c for c in reentry["candidates"]
                     if c.get("attempt_id") == "ATT-10")
        self.assertEqual(unreg["surf_id"], "SURF-X")
        reasons = {r["reason"] for r in reentry["rejected"]}
        self.assertTrue(any("须为" in r for r in reasons))
        self.assertTrue(any("反查失败" in r for r in reasons))
        # 候选零判定字段（只产候选纪律）
        for cand in reentry["candidates"]:
            self.assertFalse({"severity", "verdict", "status", "bucket",
                              "outcome"} & set(cand))
        self.assertTrue(any("回灌链产出 3 条" in line
                            for line in view["disclosure"]))
        self.assertEqual(view["counts"]["reentry_candidates"], 3)
        self.assertEqual(view["counts"]["reentry_rejected"], 2)

    def test_unregistered_dedup_and_blank_attempt_rejected(self):
        unregistered = ["ATT-9", "ATT-9", {"attempt_id": "  "}, ""]
        view = gv.build(unregistered=unregistered)
        reentry = view["reentry_candidates"]
        self.assertEqual(reentry["counts"]["candidates"], 1)
        self.assertEqual(reentry["counts"]["rejected"], 2)
        self.assertEqual(reentry["candidates"][0]["attempt_id"], "ATT-9")

    def test_candidate_id_matches_contract_format(self):
        """契约 §3：candidate_id 须匹配 ^(EXP|RE)-[0-9a-f]{16}$。
        回归守卫：RE- ID 不得复用剥离 sha256: 前缀的 _hash_token（对任意文本
        原样返回，会产出 `RE-attribution|…` 这类非法 ID，被消费端整批拒绝）。"""
        unregistered = ["ATT-9",
                        {"attempt_id": "ATT-10", "surf_id": "SURF-X",
                         "case_id": "TC-2"}]
        attribution = {"attributions": [
            {"defect_id": "BUG-1", "missed_by": "weak_assertion:AS-001"}]}
        view = gv.build(attribution=attribution, unregistered=unregistered)
        cands = view["reentry_candidates"]["candidates"]
        self.assertTrue(cands)
        hexdigits = set("0123456789abcdef")
        for cand in cands:
            cid = cand["candidate_id"]
            self.assertTrue(cid.startswith("RE-"), cid)
            suffix = cid[3:]
            self.assertEqual(len(suffix), 16, cid)
            self.assertTrue(set(suffix) <= hexdigits, cid)

    def test_no_unregistered_input_leaves_view_unchanged(self):
        view = gv.build()
        self.assertEqual(view["reentry_candidates"]["counts"]["candidates"], 0)
        self.assertEqual(view["reentry_candidates"]["counts"]["rejected"], 0)

    def test_cli_unregistered_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            attr = tmp / "attr.json"
            attr.write_text(json.dumps(
                {"attributions": [{"defect_id": "BUG-1",
                                   "missed_by": "weak_assertion:AS-001"}]}),
                encoding="utf-8")
            unreg = tmp / "unreg.json"
            unreg.write_text(json.dumps(["ATT-9"]), encoding="utf-8")
            cov = tmp / "coverage.json"
            cov.write_text("{}", encoding="utf-8")
            out = tmp / "gap-view.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--coverage", str(cov),
                 "--attribution", str(attr),
                 "--unregistered", str(unreg), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(
                view["reentry_candidates"]["counts"]["candidates"], 2)


class VerificationRoutingTests(unittest.TestCase):
    """缺口 → 验证路径提示：只提示不判定，主体优先、专项有条件升级。"""

    def _view(self):
        coverage = {"gaps": [
            {"kind": "ui_quality_gap", "layer": "L2", "target": "问卷编辑页键盘交互",
             "reason": "无障碍检查未覆盖", "next_action": "补测", "deadline": "2027-01-10"},
            {"kind": "server_gap", "layer": "L2", "target": "保存后服务端持久化",
             "reason": "保存接口返回与最终落库未核对",
             "next_action": "补测", "deadline": "2027-01-10"},
        ]}
        cases = {
            "applicability": {
                "functional": {"state": "deferred", "reason": "次轮补测"},
                "security": {"state": "insufficient_evidence",
                             "reason": "缺少测试账号，无法验证跨账号权限"},
            },
            "open_questions": [
                {"id": "Q-1", "question": "保存失败提示何时出现？", "status": "open"},
            ],
            "verification_suggestions": [
                {"id": "V-1", "suggestion": "可补一轮移动端真机核验",
                 "basis": "行业方法建议"},
            ],
        }
        return gv.build(coverage=coverage, cases=cases)

    def test_routing_maps_gaps_without_changing_accounts(self):
        view = self._view()
        routing = view["verification_routing"]
        self.assertTrue(routing["advisory_only"])
        self.assertEqual(routing["schema"], "gap-verification-routing/1")
        self.assertEqual(view["counts"]["uncovered"], 2)
        self.assertEqual(view["counts"]["unconfirmed"], 4)
        items = {item["target"]: item for item in routing["items"]}
        self.assertEqual(items["问卷编辑页键盘交互"]["evidence_kind"], "ui_quality")
        self.assertEqual(items["问卷编辑页键盘交互"]["route"], "main_then_figma")
        self.assertEqual(items["问卷编辑页键盘交互"]["escalate_to"], "figma-ui-parity")
        self.assertEqual(items["保存后服务端持久化"]["evidence_kind"], "server_side")
        self.assertEqual(items["保存后服务端持久化"]["route"], "main_then_api")
        self.assertEqual(items["保存后服务端持久化"]["escalate_to"], "api-test")
        self.assertEqual(items["security"]["evidence_kind"], "input_or_environment")
        self.assertEqual(items["security"]["routing_basis"], "blocking_fact")
        self.assertIsNone(items["security"]["escalate_to"])
        self.assertEqual(items["Q-1"]["evidence_kind"], "requirement_ambiguity")
        self.assertEqual(items["Q-1"]["route"], "clarify_or_review")
        self.assertEqual(items["functional"]["route"], "main_only")
        self.assertEqual(items["functional"]["routing_basis"], "fallback_main_judgment")
        self.assertEqual(routing["counts"]["advisory_skipped"], 1)
        self.assertNotIn("V-1", items)
        self.assertEqual(routing["counts"]["total"], 5)

    def test_missing_ui_views_route_to_ui_quality(self):
        view = gv.build(exploration={"missing_views": ["界面样式", "基础无障碍", "交互易用性", "性能"]})
        kinds = {item["target"]: item["evidence_kind"]
                 for item in view["verification_routing"]["items"]}
        self.assertEqual(set(kinds), {"界面样式", "基础无障碍", "交互易用性", "性能"})
        self.assertEqual(set(kinds.values()), {"ui_quality"})

    def test_ambiguous_wording_is_not_misrouted(self):
        """审查反例：无设计稿/无数据/待确认不得被误判成环境阻塞或需求歧义。"""
        view = gv.build(
            coverage={"gaps": [
                {"kind": "ui_quality_gap", "layer": "L2", "target": "375宽布局",
                 "reason": "未提供设计稿，要求375宽内容不截断但未测"},
                {"kind": "ui_quality_gap", "layer": "L2", "target": "空状态页面",
                 "reason": "无数据时空状态文案与布局未测"},
                {"kind": "element_uncovered", "layer": "L2", "target": "空列表提交",
                 "reason": "无数据时未测"},
                {"kind": "element_uncovered", "layer": "L2", "target": "页面",
                 "reason": "未提供设计稿，页面质量待查"},
            ]},
            cases={"applicability": {
                "security": {"state": "insufficient_evidence",
                             "reason": "缺少测试账号，恢复时间待确认"},
            }},
        )
        items = {item["target"]: item for item in view["verification_routing"]["items"]}
        self.assertEqual(items["375宽布局"]["evidence_kind"], "ui_quality")
        self.assertEqual(items["375宽布局"]["route"], "main_then_figma")
        self.assertEqual(items["空状态页面"]["evidence_kind"], "ui_quality")
        self.assertEqual(items["空状态页面"]["route"], "main_then_figma")
        # 仅“无数据/未提供设计稿”无明确证据类型时交主体判断，不误判环境阻塞
        self.assertEqual(items["空列表提交"]["evidence_kind"], "general")
        self.assertEqual(items["空列表提交"]["routing_basis"], "fallback_main_judgment")
        self.assertEqual(items["页面"]["evidence_kind"], "general")
        # “缺少测试账号”是真实阻塞，“待确认”不得抢判为需求歧义
        self.assertEqual(items["security"]["evidence_kind"], "input_or_environment")
        self.assertEqual(items["security"]["route"], "recover_or_record_gap")
        self.assertEqual(items["security"]["routing_basis"], "blocking_fact")

    def test_routing_rules_state_both_sides_of_specialist_decision(self):
        view = self._view()
        routing = view["verification_routing"]
        self.assertIn("不因缺口存在而调用专项",
                      routing["rules"]["general"]["do_not_use_specialist_when"])
        self.assertIn("无已审查契约或等价正式依据",
                      routing["rules"]["server_side"]["do_not_use_specialist_when"])
        self.assertIn("不替代契约审查",
                      routing["rules"]["server_side"]["use_specialist_when"])
        self.assertIn("已有充分测量", routing["rules"]["ui_quality"]["do_not_use_specialist_when"])
        self.assertIn("主体已取得充分测量", routing["rules"]["ui_quality"]["do_not_use_specialist_when"])
        self.assertIn("不自动覆盖同一 REQ", routing["after_result"]["pass"])
        self.assertIn("不得只留在附件", routing["after_result"]["new_difference"])
        # 提示字段只是派生标注，不进入三类缺口分账
        for bucket in ("uncovered", "unconfirmed"):
            for entry in view[bucket]:
                self.assertNotIn("verification_routing", entry)

    def test_evidence_reuse_three_groups(self):
        """同对象完整证据 / 缺少独立读回 / 入口或版本不同：只改路由建议，不改分账。"""
        def gap(**reuse):
            return {"gaps": [{"kind": "server_gap", "layer": "L2",
                              "target": "保存后服务端持久化",
                              "reason": "保存接口返回与最终落库未核对",
                              "next_action": "补测", "deadline": "2027-01-10",
                              "evidence_reuse": reuse}]}

        reuse = gv.build(coverage=gap(
            object_relation="same", independent_readback="present",
            evidence_complete=True, independent_required=False))
        item = reuse["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_only")
        self.assertIsNone(item["escalate_to"])
        self.assertEqual(item["routing_basis"], "reuse_same_object_evidence")
        self.assertEqual(item["evidence_reuse_decision"], "reuse_existing_evidence")
        self.assertEqual(reuse["counts"]["uncovered"], 1)

        not_applicable = gv.build(coverage=gap(
            object_relation="same", independent_readback="not_applicable",
            evidence_complete=True, independent_required=False))
        item = not_applicable["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_only")
        self.assertIsNone(item["escalate_to"])
        self.assertEqual(item["routing_basis"], "reuse_same_object_evidence")
        self.assertEqual(item["evidence_reuse_decision"], "reuse_existing_evidence")

        missing_readback = gv.build(coverage=gap(
            object_relation="same", independent_readback="missing",
            evidence_complete=False, independent_required=False))
        item = missing_readback["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_then_api")
        self.assertEqual(item["escalate_to"], "api-test")
        self.assertEqual(item["evidence_reuse_decision"],
                         "not_reusable_missing_independent_readback")

        other_entry = gv.build(coverage=gap(
            object_relation="different_entry_or_version",
            independent_readback="present", evidence_complete=True,
            independent_required=False))
        item = other_entry["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_then_api")
        self.assertEqual(item["evidence_reuse_decision"],
                         "not_reusable_entry_or_version_changed")

        independent = gv.build(coverage=gap(
            object_relation="same", independent_readback="present",
            evidence_complete=True, independent_required=True))
        item = independent["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_then_api")
        self.assertEqual(item["evidence_reuse_decision"],
                         "not_reusable_independent_required")

        incomplete = gv.build(coverage=gap(
            object_relation="same", independent_readback="present",
            evidence_complete=False, independent_required=False))
        item = incomplete["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_then_api")
        self.assertEqual(item["escalate_to"], "api-test")
        self.assertEqual(item["evidence_reuse_decision"],
                         "unverified_scope_check_needed")

        plain = gv.build(coverage=gap())
        item = plain["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_then_api")
        self.assertEqual(item["evidence_reuse_decision"],
                         "unverified_scope_check_needed")
        # 三类分账计数在七组保持一致，路由不变量不变
        for view in (reuse, not_applicable, missing_readback, other_entry,
                     independent, incomplete, plain):
            self.assertEqual(view["counts"]["uncovered"], 1)
            self.assertEqual(view["counts"]["unconfirmed"], 0)
            self.assertTrue(view["verification_routing"]["advisory_only"])

    def test_ui_reuse_requires_explicit_false_and_complete_conditions(self):
        def view(**reuse):
            return gv.build(coverage={"gaps": [{
                "kind": "ui_quality_gap", "layer": "L2",
                "target": "问卷编辑页键盘交互",
                "reason": "无障碍检查未覆盖",
                "next_action": "补测", "deadline": "2027-01-10",
                "evidence_reuse": reuse}]})

        missing_flag = view(object_relation="same", independent_readback="present",
                            evidence_complete=True)
        item = missing_flag["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_then_figma")
        self.assertEqual(item["escalate_to"], "figma-ui-parity")
        self.assertEqual(item["evidence_reuse_decision"],
                         "unverified_scope_check_needed")
        self.assertEqual(missing_flag["counts"]["uncovered"], 1)

        reused = view(object_relation="same", independent_readback="present",
                      evidence_complete=True, independent_required=False)
        item = reused["verification_routing"]["items"][0]
        self.assertEqual(item["route"], "main_only")
        self.assertIsNone(item["escalate_to"])
        self.assertEqual(item["routing_basis"], "reuse_same_object_evidence")
        self.assertEqual(item["evidence_reuse_decision"], "reuse_existing_evidence")
        self.assertEqual(reused["counts"]["uncovered"], 1)
        self.assertTrue(reused["verification_routing"]["advisory_only"])

    def test_reuse_requires_explicit_boolean_false(self):
        for extra in [{}, *[dict(independent_required=v) for v in
                           (None, 0, 1, "true", "false", [], {}, True, False)]]:
            with self.subTest(extra=extra):
                ev = dict(object_relation="same", independent_readback="present",
                          evidence_complete=True, **extra)
                row = dict(kind="server_gap", layer="L2", target="保存后持久化",
                           reason="待核对落库", next_action="补测", deadline="2027-01-10",
                           evidence_reuse=ev)
                report = gv.build(coverage={"gaps": [row]})
                item = report["verification_routing"]["items"][0]
                flag = extra.get("independent_required")
                allowed = flag is False
                self.assertEqual(item["route"], "main_only" if allowed else "main_then_api")
                self.assertEqual(item["escalate_to"] is None, allowed)
                self.assertEqual(report["counts"]["uncovered"], 1)
                self.assertTrue(item["advisory_only"])
                if type(flag) is not bool:
                    self.assertEqual(item["evidence_reuse_decision"], "unverified_scope_check_needed")


if __name__ == "__main__":
    unittest.main()
