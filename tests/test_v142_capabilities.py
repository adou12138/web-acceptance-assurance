"""C 组发现能力（状态矩阵 / 控件遍历 / 文案一致性 / 断言杀伤率）的机械行为。

这四项的共同点：它们**增加**发现问题的能力，而不是给既有流程加锁。
上一轮 14 条整改全是加锁，检出数没变——这才是根因。

每个文件守住两条：
1. 必须能报警（已知故障要抓到），不是哑弹；
2. 必须能说清"哪些没覆盖"，而不是用通过率掩盖缺口。
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StateMatrix(unittest.TestCase):
    def setUp(self):
        self.m = load("state_matrix")

    def test_cartesian_expansion_and_stable_ids(self):
        payload = {"dimensions": {"role": ["owner", "viewer"], "state": ["draft", "published"]}}
        first = self.m.analyse(payload)
        second = self.m.analyse(payload)
        self.assertEqual(first["total_cells"], 4)
        self.assertEqual([c["cell_id"] for c in first["uncovered_cells"]],
                         [c["cell_id"] for c in second["uncovered_cells"]])

    def test_uncovered_cells_are_listed_not_hidden(self):
        result = self.m.analyse({"dimensions": {"role": ["a", "b"], "state": ["x", "y"]},
                                 "executed": []})
        self.assertEqual(result["uncovered"], 4)
        self.assertIn("cells_uncovered", [g["code"] for g in result["gaps"]])
        self.assertEqual(result["verdict_ceiling"], "待核实")

    def test_exclude_needs_reason(self):
        payload = {"dimensions": {"role": ["a"]}, "exclude": [{"cell": "MAT-xxxx"}]}
        with self.assertRaises(ValueError):
            self.m.analyse(payload)

    def test_exclusion_without_human_approval_stays_pending_not_applicable(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        legacy = self.m.analyse({**base, "exclude": [{"cell": cell, "reason": "无入口"}]})
        self.assertEqual(legacy["excluded"], 0)
        self.assertEqual(legacy["uncovered"], 1)
        self.assertEqual(legacy["pending_exclusions"][0]["cell_id"], cell)
        self.assertIn("exclusion_approval_missing",
                      [g["code"] for g in legacy["gaps"]])

        owner_only = self.m.analyse({**base, "exclude": [{
            "cell": cell, "reason": "该角色无入口", "approved_by": "product-owner",
            "approval_ref": "AMD-7"}]})
        self.assertEqual(owner_only["excluded"], 0)
        self.assertEqual(owner_only["uncovered"], 1)

        approved = self.m.analyse({**base, "exclude": [{
            "cell": cell, "reason": "该角色无入口", "approved_by": "product-owner",
            "approval_status": "approved", "approval_ref": "AMD-7"}]})
        self.assertEqual(approved["excluded"], 1)
        self.assertEqual(approved["uncovered"], 0)
        self.assertEqual(approved["pending_exclusions"], [])

        agent = self.m.analyse({**base, "exclude": [{
            "cell": cell, "reason": "我认为不适用", "approved_by": "agent"}]})
        self.assertEqual(agent["excluded"], 0)
        self.assertEqual(agent["uncovered"], 1)

        executor = self.m.analyse({**base, "exclude": [{
            "cell": cell, "reason": "执行人自批", "approved_by": "executor",
            "approval_status": "approved"}]})
        self.assertEqual(executor["excluded"], 0)
        self.assertEqual(executor["uncovered"], 1)

        conflict = self.m.analyse({**base, "exclude": [
            {"cell": cell, "reason": "产品批准", "approved_by": "product-owner",
             "approval_status": "approved"},
            {"cell": cell, "reason": "执行人仍有异议", "approved_by": "agent"},
        ]})
        self.assertEqual(conflict["excluded"], 0)
        self.assertEqual(conflict["uncovered"], 1)
        self.assertIn("duplicate_exclusion_conflict",
                      conflict["pending_exclusions"][0]["pending_reason"])

    def test_all_cells_approved_excluded_with_zero_execution_is_not_pass(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        result = self.m.analyse({**base, "exclude": [{
            "cell": cell, "reason": "经确认本期不适用", "approved_by": "product-owner",
            "approval_status": "approved"}]})
        self.assertEqual(result["covered"], 0)
        self.assertEqual(result["excluded"], 1)
        self.assertIn("no_executed_cells", [gap["code"] for gap in result["gaps"]])
        self.assertEqual(result["verdict_ceiling"], "待核实")

    def _ledger_summary(self, case_id="TC-1", attempt_id="ATT-1", status="PASS"):
        return {"compatible": True, "outcomes": {case_id: {
            "status": status, "pass_fail_attempt_ids": [attempt_id],
            "attempt_results": {attempt_id: status},
            "last_pass_fail_attempt_id": attempt_id}}}

    def test_explicit_evidence_binds_cell_to_valid_finish_attempt(self):
        base = {"dimensions": {"role": ["a"]}, "executed": []}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-1"}])
        result = self.m.analyse(base, execution=self._ledger_summary())
        covered = result["covered_cells"][0]
        self.assertTrue(covered["ledger_verified"])
        self.assertEqual(covered["evidence"][0]["result"], "PASS")
        self.assertEqual(result["ledger_verified_cells"], [cell])
        self.assertEqual(result["ledger_unverified_cells"], [])
        self.assertIn("mixed", result["coverage_basis"])

    def test_fail_attempt_counts_as_execution_but_not_pass(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-F"}])
        result = self.m.analyse(base, execution=self._ledger_summary(
            attempt_id="ATT-F", status="FAIL"))
        self.assertTrue(result["covered_cells"][0]["ledger_verified"])
        self.assertEqual(result["covered_cells"][0]["evidence"][0]["result"], "FAIL")

    def test_historical_fail_result_is_not_replaced_by_current_case_pass(self):
        summary = {"compatible": True, "outcomes": {"TC-1": {
            "status": "PASS", "pass_fail_attempt_ids": ["ATT-F", "ATT-P"],
            "attempt_results": {"ATT-F": "FAIL", "ATT-P": "PASS"},
            "last_pass_fail_attempt_id": "ATT-P"}}}
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-F"}])
        result = self.m.analyse(base, execution=summary)
        evidence = result["covered_cells"][0]["evidence"][0]
        self.assertTrue(evidence["valid"])
        self.assertEqual(evidence["result"], "FAIL")

    def test_cross_case_or_unknown_attempt_does_not_verify_cell(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-OTHER", "attempt_id": "ATT-1"}])
        result = self.m.analyse(base, execution=self._ledger_summary())
        self.assertFalse(result["covered_cells"][0]["ledger_verified"])
        self.assertEqual(result["ledger_unverified_cells"], [cell])
        self.assertIn("executed_evidence_invalid", [g["code"] for g in result["gaps"]])
        self.assertEqual(result["verdict_ceiling"], "待核实")

    def test_old_summary_without_attempt_ids_cannot_claim_verification(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-1"}])
        result = self.m.analyse(base, execution={"outcomes": {"TC-1": {"status": "PASS"}}})
        self.assertFalse(result["covered_cells"][0]["ledger_verified"])
        self.assertTrue(any(i["reason"] == "attempt_not_in_pass_fail_outcomes"
                            for i in result["evidence_issues"]))

    def test_incompatible_summary_and_missing_outcomes_are_disclosed(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-1"}])
        result = self.m.analyse(base, execution={"compatible": False, "outcomes": {}})
        self.assertFalse(result["covered_cells"][0]["ledger_verified"])
        self.assertIn("execution_summary_incompatible",
                      [g["code"] for g in result["gaps"]])

    def test_unknown_cell_and_malformed_evidence_are_not_silently_dropped(self):
        base = {"dimensions": {"role": ["a"]}, "executed_evidence": [
            "bad", {"cell": "MAT-NOPE", "case_id": "TC-1", "attempt_id": "ATT-1"}]}
        result = self.m.analyse(base, execution=self._ledger_summary())
        self.assertEqual(len(result["evidence_issues"]), 2)
        self.assertEqual(result["ledger_verified_cells"], [])

    def test_multiple_evidence_links_require_all_valid(self):
        base = {"dimensions": {"role": ["a"]}}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base.update(executed=[cell], executed_evidence=[
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-1"},
            {"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-FAKE"}])
        result = self.m.analyse(base, execution=self._ledger_summary())
        self.assertFalse(result["covered_cells"][0]["ledger_verified"])
        self.assertEqual(len(result["covered_cells"][0]["evidence"]), 2)

    def test_evidence_for_cell_missing_from_executed_is_invalid(self):
        base = {"dimensions": {"role": ["a"]}, "executed": []}
        cell = self.m.analyse(base)["uncovered_cells"][0]["cell_id"]
        base["executed_evidence"] = [{"cell": cell, "case_id": "TC-1",
                                      "attempt_id": "ATT-1"}]
        result = self.m.analyse(base, execution=self._ledger_summary())
        self.assertTrue(any(i["reason"] == "evidence_cell_not_in_executed"
                            for i in result["evidence_issues"]))
        self.assertEqual(result["covered"], 0)

    def test_duplicate_identical_evidence_does_not_duplicate_issue(self):
        base = {"dimensions": {"role": ["a"]}, "executed_evidence": [
            {"cell": "MAT-X", "case_id": "TC-1", "attempt_id": "ATT-1"}] * 2}
        result = self.m.analyse(base, execution=self._ledger_summary())
        self.assertEqual(len(result["evidence_issues"]), 1)

    def test_no_execution_summary_keeps_legacy_self_report_basis(self):
        result = self.m.analyse({"dimensions": {"role": ["a"]}})
        self.assertEqual(result["coverage_basis"],
                         "self_reported_executed_ids_not_ledger_verified")
        self.assertFalse(result["evidence_reverified"])

    def test_value_never_exercised_is_flagged(self):
        """"某个角色整体没测"不能因为总体覆盖率还行就被掩盖。"""
        base = {"dimensions": {"role": ["owner", "editor"], "state": ["draft"]}}
        one = self.m.analyse(base)
        covered = one["uncovered_cells"][0]["cell_id"]
        result = self.m.analyse({**base, "executed": [covered]})
        values = [g["value"] for g in result["value_gaps"]]
        self.assertEqual(len(values), 1)

    def test_combo_explosion_is_refused(self):
        payload = {"dimensions": {"a": [str(i) for i in range(50)],
                                  "b": [str(i) for i in range(50)]}}
        with self.assertRaises(ValueError):
            self.m.analyse(payload)

    def test_cli_execution_summary_binds_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cell = self.m.analyse({"dimensions": {"role": ["a"]}})["uncovered_cells"][0]["cell_id"]
            matrix_path = root / "m.json"
            summary_path = root / "ledger-summary.json"
            matrix_path.write_text(json.dumps({
                "dimensions": {"role": ["a"]}, "executed": [cell],
                "executed_evidence": [{"cell": cell, "case_id": "TC-1", "attempt_id": "ATT-1"}]}),
                encoding="utf-8")
            summary_path.write_text(json.dumps(self._ledger_summary()), encoding="utf-8")
            run = subprocess.run([sys.executable, str(SCRIPTS / "state_matrix.py"),
                                   "--input", str(matrix_path), "--execution", str(summary_path)],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads(run.stdout)
            self.assertEqual(report["ledger_verified_cells"], [cell])
            self.assertFalse(report["evidence_reverified"])

    def test_cli_enforce(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "m.json"
            path.write_text(json.dumps({"dimensions": {"role": ["a"]}}), encoding="utf-8")
            code = subprocess.run([sys.executable, str(SCRIPTS / "state_matrix.py"),
                                   "--input", str(path), "--enforce"], capture_output=True)
            self.assertEqual(code.returncode, 2)


class ControlTraversal(unittest.TestCase):
    def setUp(self):
        self.m = load("control_traversal")
        self.inventory = {"page": "https://example.invalid/app",
                          "controls": [{"control_id": "CTL-01", "element": "button#save"},
                                       {"control_id": "CTL-02", "element": "button#del"}]}

    def test_untouched_control_is_a_gap(self):
        result = self.m.analyse(self.inventory, [
            {"control_id": "CTL-01", "action": "click", "effect": "保存成功",
             "evidence": "/tmp/a.png"}])
        self.assertEqual(result["untouched"], 1)
        self.assertEqual(result["untouched_controls"][0]["control_id"], "CTL-02")
        self.assertEqual(result["verdict_ceiling"], "待核实")

    def test_full_coverage_passes(self):
        result = self.m.analyse(self.inventory, [
            {"control_id": "CTL-01", "action": "click", "effect": "保存成功",
             "evidence": "/tmp/a.png"},
            {"control_id": "CTL-02", "action": "click", "effect": "弹出确认框",
             "evidence": "/tmp/b.png"}])
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["verdict_ceiling"], "通过")

    def test_no_effect_is_a_lead_not_a_defect(self):
        """点完没反应可能是死控件，也可能是异步完成——线索不等于缺陷。"""
        result = self.m.analyse(self.inventory, [
            {"control_id": "CTL-01", "action": "click", "effect": "none",
             "evidence": "/tmp/a.png"},
            {"control_id": "CTL-02", "action": "click", "effect": "弹出确认框",
             "evidence": "/tmp/b.png"}])
        self.assertEqual(result["gaps"], [])
        self.assertEqual(len(result["no_effect_candidates"]), 1)
        self.assertIn("线索不是缺陷", result["scope"])

    def test_control_without_evidence_is_a_gap(self):
        result = self.m.analyse(self.inventory, [
            {"control_id": "CTL-01", "action": "click", "effect": "保存"},
            {"control_id": "CTL-02", "action": "click", "effect": "取消"}])
        self.assertIn("control_without_evidence", [g["code"] for g in result["gaps"]])

    def test_empty_inventory_cannot_claim_traversal(self):
        result = self.m.analyse({"page": "p", "controls": []}, [])
        self.assertIn("empty_inventory", [g["code"] for g in result["gaps"]])


class CopyConsistency(unittest.TestCase):
    def setUp(self):
        self.m = load("copy_consistency")

    def test_unrendered_placeholder_is_a_defect(self):
        result = self.m.analyse([{"id": "S1", "role": "text", "text": "你好 {{name}}"}])
        self.assertEqual(result["defects"], 1)
        self.assertIn("copy_defects", [g["code"] for g in result["gaps"]])

    def test_raw_runtime_value_is_a_defect(self):
        result = self.m.analyse([{"id": "S1", "role": "text", "text": "金额 undefined 元"}])
        codes = [f["code"] for f in result["findings"]]
        self.assertIn("raw_runtime_value", codes)

    def test_duplicate_punctuation_detected(self):
        result = self.m.analyse([{"id": "S1", "role": "text", "text": "保存成功，，请稍候"}])
        self.assertIn("duplicate_punctuation", [f["code"] for f in result["findings"]])

    def test_failure_message_with_success_word_is_flagged(self):
        result = self.m.analyse([{"id": "S1", "role": "error", "text": "保存成功"}])
        self.assertIn("failure_message_says_success",
                      [f["code"] for f in result["findings"]])

    def test_inconsistent_wording_is_advisory(self):
        """删除/移除 这种同一个动作两种叫法，机械上只能给线索，要人确认是否有意区分。"""
        # 相似度按字符重合算，"保存成功/保存成功了"这种才是 0.8 以上
        result = self.m.analyse([{"id": "S1", "role": "toast", "text": "保存成功"},
                                 {"id": "S2", "role": "toast", "text": "保存成功了"}])
        self.assertEqual(result["defects"], 0)
        self.assertIn("inconsistent_wording", [f["code"] for f in result["findings"]])

    def test_glossary_variant_mix(self):
        """只给术语组、没说必须用哪个 → 只能报线索，不能自己定对错。"""
        result = self.m.analyse(
            [{"id": "S1", "role": "button", "text": "删除"},
             {"id": "S2", "role": "button", "text": "移除"}],
            {"term_groups": [["删除", "移除", "清除"]]})
        self.assertEqual(result["defects"], 0)
        self.assertIn("term_variant_mixed", [f["code"] for f in result["findings"]])

    def test_glossary_preferred_deviation_is_a_defect(self):
        """术语表明确了统一写法时，偏离就是可判定的缺陷。"""
        result = self.m.analyse(
            [{"id": "S1", "role": "button", "text": "删除"},
             {"id": "S2", "role": "button", "text": "移除"}],
            {"term_groups": [["删除", "移除"]],
             "preferred": {"删除": "统一用删除"}})
        self.assertGreaterEqual(result["defects"], 1)
        self.assertIn("terminology_deviation", [f["code"] for f in result["findings"]])

    def test_clean_copy_passes(self):
        result = self.m.analyse([{"id": "S1", "role": "button", "text": "保存"},
                                 {"id": "S2", "role": "button", "text": "取消"}])
        self.assertEqual(result["gaps"], [])


class AssertionMutation(unittest.TestCase):
    def setUp(self):
        self.m = load("assertion_mutation")
        self.assertions = [{"id": f"AS-{i:02d}", "case_id": "TC-1", "check": f"断言{i}",
                            "required": True} for i in range(1, 11)]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ev = Path(self.tmp.name) / "mutation-observed.txt"
        self.ev.write_text("注入故障后实际读到异常值，断言未通过", encoding="utf-8")

    def _rec(self, caught=True):
        return {"mutation": "注入故障", "observed": "注入后实际页面显示异常值，断言失败",
                "caught": caught, "evidence": str(self.ev)}

    def test_sampling_is_hash_based_not_chosen(self):
        """抽样由哈希决定：否则会专挑容易验证的断言，等于自证。"""
        first = self.m.select_sample(self.assertions, 0.5)
        second = self.m.select_sample(self.assertions, 0.5)
        self.assertEqual([a["id"] for a in first], [a["id"] for a in second])
        self.assertEqual(len(first), 5)
        other = self.m.select_sample(self.assertions, 0.5, seed="round-2")
        self.assertNotEqual([a["id"] for a in first], [a["id"] for a in other])

    def test_weight_one_matches_legacy_uniform_sampling(self):
        """没有关键事实字段时，加权抽样必须与旧均匀哈希抽样逐条一致。"""
        weights, sources = self.m.derive_weights(self.assertions)
        self.assertTrue(all(w == 1 for w in weights.values()))
        self.assertEqual(sources, {})
        legacy = self.m.select_sample(self.assertions, 0.5)
        weighted = self.m.select_sample(self.assertions, 0.5, weights=weights)
        self.assertEqual([a["id"] for a in legacy], [a["id"] for a in weighted])

    def test_critical_assertion_sampled_first(self):
        """关键事实（permission/data_consistency/high/independent）优先入样。"""
        assertions = [dict(item) for item in self.assertions]
        assertions[7]["path_type"] = "permission"   # AS-08
        sample = self.m.select_sample(assertions, 0.1)
        self.assertEqual([a["id"] for a in sample], ["AS-08"])

    def test_design_case_path_enriches_weight_and_records_source(self):
        assertions = [
            {"id": "AS-01", "case_id": "TC-PLAIN", "check": "普通断言", "required": True},
            {"id": "AS-02", "case_id": "TC-CRIT", "check": "权限断言", "required": True},
        ]
        design = {
            "scenarios": [{"id": "SCN-01", "paths": {
                "positive": [{"id": "PATH-PLAIN"}],
                "permission": [{"id": "PATH-CRIT"}],
            }}],
            "testcases": [
                {"id": "TC-PLAIN", "scenario_id": "SCN-01", "path_id": "PATH-PLAIN"},
                {"id": "TC-CRIT", "scenario_id": "SCN-01", "path_id": "PATH-CRIT"},
            ],
        }
        result = self.m.analyse(assertions, {}, 0.5, context={"design": design})
        self.assertEqual(result["weights"]["AS-02"], 3)
        self.assertEqual(result["sampled_ids"], ["AS-02"])
        fact = next(f for f in result["weight_sources"]["AS-02"]["facts"]
                    if f["field"] == "path_type")
        self.assertEqual(fact["source"], "design")
        self.assertEqual(fact["source_id"], "TC-CRIT")
        self.assertEqual(fact["path_id"], "PATH-CRIT")
        plain_fact = result["weight_sources"]["AS-01"]["facts"][0]
        self.assertEqual(plain_fact["source_id"], "TC-PLAIN")
        self.assertFalse(plain_fact["contribution"])

    def test_finish_and_plan_enrichment_keeps_event_and_surface_provenance(self):
        assertion = {"id": "AS-09", "case_id": "TC-09", "check": "保存后读回一致",
                     "required": True}
        ledger = [{
            "kind": "FINISH", "attempt_id": "ATT-09", "case_id": "TC-09",
            "adv_id": "ADV-09", "surf_id": "SURF-09",
            "path_type": "data_consistency", "oracle_source": "independent",
            "assertions": [{"check": "保存后读回一致", "actual": "一致", "matched": True}],
        }]
        plan = {
            "surfaces": [{"id": "SURF-09", "risk": "high"}],
            "oracles": [{"id": "ORC-09", "source": "contract"}],
            "obligations": [{"id": "ADV-09", "surface_ref": "SURF-09",
                             "oracle_ref": "ORC-09"}],
        }
        result = self.m.analyse([assertion], {}, 1.0,
                                context={"ledger": ledger, "plan": plan})
        self.assertEqual(result["weights"]["AS-09"], 6)  # 1+2+2+1
        facts = {(f["field"], f["source"]): f
                 for f in result["weight_sources"]["AS-09"]["facts"]}
        self.assertEqual(facts[("path_type", "ledger")]["event"], "ATT-09")
        self.assertEqual(facts[("oracle_source", "ledger")]["adv_id"], "ADV-09")
        self.assertEqual(facts[("surface_risk", "plan")]["surf_id"], "SURF-09")

    def test_explicit_fact_wins_but_conflict_is_disclosed(self):
        assertion = {"id": "AS-10", "case_id": "TC-10", "check": "普通检查",
                     "required": True, "path_type": "positive"}
        design = {
            "scenarios": [{"id": "SCN-10", "paths": {
                "permission": [{"id": "PATH-10"}]}}],
            "testcases": [{"id": "TC-10", "scenario_id": "SCN-10",
                            "path_id": "PATH-10"}],
        }
        ledger = [{"kind": "FINISH", "attempt_id": "ATT-10", "case_id": "TC-10",
                   "path_type": "data_consistency"}]
        result = self.m.analyse([assertion], {}, 1.0,
                                context={"design": design, "ledger": ledger})
        self.assertEqual(result["weights"]["AS-10"], 1)
        conflict = next(c for c in result["weight_conflicts"]
                        if c["assertion_id"] == "AS-10" and c["field"] == "path_type")
        self.assertEqual(conflict["selected"], "positive")
        self.assertIn("permission", conflict["alternatives"])
        self.assertIn("data_consistency", conflict["alternatives"])

    def test_single_conflicting_external_fact_is_not_silently_overridden(self):
        assertion = {"id": "AS-12", "case_id": "TC-12", "check": "检查",
                     "required": True, "oracle_source": "self_attested"}
        ledger = [{"kind": "FINISH", "attempt_id": "ATT-12", "case_id": "TC-12",
                   "oracle_source": "independent"}]
        records = {"AS-12": self._rec()}
        result = self.m.analyse([assertion], records, 1.0, context={"ledger": ledger})
        self.assertEqual(result["weights"]["AS-12"], 1)
        conflict = next(c for c in result["weight_conflicts"]
                        if c["assertion_id"] == "AS-12" and c["field"] == "oracle_source")
        self.assertEqual(conflict["selected"], "self_attested")
        self.assertEqual(conflict["alternatives"], ["independent"])
        self.assertEqual(result["gaps"], [])

    def test_oracle_ref_links_to_plan_surface_without_becoming_independent(self):
        assertion = {"id": "AS-13", "oracle_ref": "ORC-13", "check": "读回",
                     "required": True}
        plan = {
            "surfaces": [{"id": "SURF-13", "risk": "high"}],
            "oracles": [{"id": "ORC-13", "source": "contract"}],
            "obligations": [{"id": "ADV-13", "surface_ref": "SURF-13",
                             "oracle_ref": "ORC-13"}],
        }
        result = self.m.analyse([assertion], {}, 1.0, context={"plan": plan})
        self.assertEqual(result["weights"]["AS-13"], 3)
        fact = next(f for f in result["weight_sources"]["AS-13"]["facts"]
                    if f["field"] == "surface_risk")
        self.assertEqual(fact["oracle_ref"], "ORC-13")
        self.assertNotEqual(fact["field"], "oracle_source")

    def test_weight_link_fields_do_not_change_mutation_result_rows(self):
        assertion = {"id": "AS-14", "case_id": "TC-14", "check": "检查",
                     "required": True, "adv_id": "ADV-14", "surf_id": "SURF-14",
                     "oracle_ref": "ORC-14", "attempt_id": "ATT-14"}
        records = {"AS-14": self._rec()}
        plain = self.m.analyse([assertion], records, 1.0)
        enriched = self.m.analyse([assertion], records, 1.0,
                                  context={"plan": {"surfaces": [], "obligations": []}})
        self.assertEqual(plain["results"], enriched["results"])
        self.assertEqual(set(enriched["results"][0]),
                         {"id", "case_id", "check", "required", "status", "mutation",
                          "observed", "evidence"})

    def test_attack_surface_uses_only_explicit_surf_id_and_risk(self):
        rows = [
            {"selector": "#delete", "id": "SURF-NOT-LINKED", "name": "删除", "risk": "high"},
            {"surf_id": "SURF-AS-1", "risk": "high"},
        ]
        assertion = {"id": "AS-AS-RISK", "surf_id": "SURF-AS-1",
                     "check": "删除", "required": True}
        result = self.m.analyse([assertion], {}, 1.0,
                                context={"attack_surface": {"entries": rows}})
        self.assertEqual(result["weights"]["AS-AS-RISK"], 3)
        fact = next(f for f in result["weight_sources"]["AS-AS-RISK"]["facts"]
                    if f["field"] == "surface_risk")
        self.assertEqual(fact["source"], "attack_surface")
        self.assertEqual(fact["source_id"], "SURF-AS-1")
        self.assertEqual(fact["container"], "entries")

    def test_observed_attack_surface_does_not_infer_risk_from_control_names(self):
        assertion = {"id": "AS-AS", "surf_id": "SURF-AS", "check": "批量删除",
                     "required": True}
        surface = json.loads((ROOT / "tests" / "fixtures" /
                              "attack-surface-sample.json").read_text(encoding="utf-8"))
        result = self.m.analyse([assertion], {}, 1.0,
                                context={"attack_surface": surface})
        self.assertEqual(result["weights"]["AS-AS"], 1)
        self.assertTrue(any("attack-surface" in note
                             for note in result["weight_source_notes"]))
        unresolved = [u for u in result["weight_unresolved"]
                      if u["assertion_id"] == "AS-AS" and u["field"] == "surface_risk"]
        self.assertEqual(len(unresolved), 1)

    def test_case_level_design_path_is_not_silently_replaced_by_other_probes(self):
        assertion = {"id": "AS-16", "case_id": "TC-16", "check": "主流程",
                     "required": True}
        design = {
            "scenarios": [{"id": "SCN-16", "paths": {
                "permission": [{"id": "PATH-16"}]}}],
            "testcases": [{"id": "TC-16", "scenario_id": "SCN-16",
                           "path_id": "PATH-16"}],
        }
        ledger = [
            {"kind": "FINISH", "attempt_id": "ATT-16A", "case_id": "TC-16",
             "path_type": "data_consistency"},
            {"kind": "FINISH", "attempt_id": "ATT-16B", "case_id": "TC-16",
             "path_type": "exception"},
        ]
        result = self.m.analyse([assertion], {}, 1.0,
                                context={"design": design, "ledger": ledger})
        self.assertEqual(result["weights"]["AS-16"], 3)
        fact = next(f for f in result["weight_sources"]["AS-16"]["facts"]
                    if f["field"] == "path_type")
        self.assertEqual(fact["source"], "design")
        conflict = next(c for c in result["weight_conflicts"]
                        if c["assertion_id"] == "AS-16" and c["field"] == "path_type")
        self.assertEqual(conflict["selected"], "permission")
        self.assertEqual(set(conflict["alternatives"]), {"data_consistency", "exception"})

    def test_explicit_adv_selects_its_finish_fact_over_case_peers(self):
        assertion = {"id": "AS-17", "case_id": "TC-17", "adv_id": "ADV-17",
                     "check": "对抗检查", "required": True}
        ledger = [
            {"kind": "FINISH", "attempt_id": "ATT-17A", "case_id": "TC-17",
             "adv_id": "ADV-17", "path_type": "data_consistency",
             "oracle_source": "independent"},
            {"kind": "FINISH", "attempt_id": "ATT-17B", "case_id": "TC-17",
             "adv_id": "ADV-OTHER", "path_type": "exception",
             "oracle_source": "self_attested"},
        ]
        result = self.m.analyse([assertion], {}, 1.0, context={"ledger": ledger})
        self.assertEqual(result["weights"]["AS-17"], 4)
        self.assertEqual(result["weight_conflicts"], [])

    def test_unmatched_explicit_attempt_does_not_borrow_case_fact(self):
        assertion = {"id": "AS-15", "case_id": "TC-15", "attempt_id": "ATT-MISSING",
                     "check": "检查", "required": True}
        ledger = [{"kind": "FINISH", "attempt_id": "ATT-OTHER", "case_id": "TC-15",
                   "path_type": "permission", "oracle_source": "independent"}]
        result = self.m.analyse([assertion], {}, 1.0, context={"ledger": ledger})
        self.assertEqual(result["weights"]["AS-15"], 1)
        self.assertEqual(result["weight_conflicts"], [])
        self.assertTrue(all(u["reason"] == "no_reliable_linked_fact"
                            for u in result["weight_unresolved"]))

    def test_unmatched_context_facts_leave_unresolved_and_uniform_order(self):
        assertions = [dict(item) for item in self.assertions[:4]]
        context = {
            "design": {"testcases": [{"id": "TC-OTHER", "path_type": "permission"}]},
            "plan": {"surfaces": [{"id": "SURF-OTHER", "risk": "high"}],
                     "obligations": []},
        }
        result = self.m.analyse(assertions, {}, 0.5, context=context)
        self.assertTrue(all(w == 1 for w in result["weights"].values()))
        legacy = self.m.select_sample(assertions, 0.5)
        self.assertEqual(result["sampled_ids"], [a["id"] for a in legacy])
        self.assertTrue(result["weight_unresolved"])

    def test_cli_loads_real_context_formats_and_keeps_attack_surface_unresolved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assertions = [{"id": "AS-CLI", "case_id": "TC-CLI", "check": "读回名称",
                           "required": True}]
            design = {
                "scenarios": [{"id": "SCN-CLI", "paths": {
                    "permission": [{"id": "PATH-CLI"}]}}],
                "testcases": [{"id": "TC-CLI", "scenario_id": "SCN-CLI",
                               "path_id": "PATH-CLI"}],
            }
            plan = {
                "surfaces": [{"id": "SURF-CLI", "risk": "high"}],
                "oracles": [{"id": "ORC-CLI", "source": "REQ"}],
                "obligations": [{"id": "ADV-CLI", "surface_ref": "SURF-CLI",
                                 "oracle_ref": "ORC-CLI"}],
            }
            events = [{"kind": "FINISH", "attempt_id": "ATT-CLI", "case_id": "TC-CLI",
                       "adv_id": "ADV-CLI", "surf_id": "SURF-CLI",
                       "oracle_source": "independent"}]
            for name, value in (("assertions", assertions), ("design", design),
                                ("plan", plan)):
                (root / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
            (root / "events.jsonl").write_text(
                "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
            run = subprocess.run([
                sys.executable, str(SCRIPTS / "assertion_mutation.py"),
                "--assertions", str(root / "assertions.json"),
                "--design", str(root / "design.json"),
                "--attack-surface", str(ROOT / "tests" / "fixtures" / "attack-surface-sample.json"),
                "--ledger", str(root / "events.jsonl"),
                "--plan", str(root / "plan.json"), "--sample-rate", "1.0",
            ], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual(result["weights"]["AS-CLI"], 6)
            self.assertTrue(any("attack-surface" in note for note in result["weight_source_notes"]))
            self.assertTrue(any("ORC.source" in note for note in result["weight_source_notes"]))

    def test_self_labeled_fields_do_not_influence_weight(self):
        """自由文本自标（importance/criticality）不参与加权，防稀释样本。"""
        assertions = [dict(item) for item in self.assertions]
        assertions[0]["importance"] = "critical"
        assertions[0]["criticality"] = "high"
        weights, sources = self.m.derive_weights(assertions)
        self.assertEqual(weights["AS-01"], 1)
        self.assertEqual(sources, {})

    def test_analyse_discloses_weight_table(self):
        assertions = [dict(item) for item in self.assertions]
        assertions[0].update(path_type="permission", surface_risk="high")
        sample = self.m.select_sample(assertions, 1.0,
                                      weights=self.m.derive_weights(assertions)[0])
        records = {a["id"]: self._rec() for a in sample}
        result = self.m.analyse(assertions, records, 1.0)
        self.assertTrue(result["weighted"])
        self.assertEqual(result["weights"]["AS-01"], 5)  # 1+2+2
        self.assertIn("AS-01", result["weight_sources"])
        self.assertIn("path_type=permission", result["weight_sources"]["AS-01"]["basis"])

    def test_survived_mutation_means_false_green(self):
        sample = self.m.select_sample(self.assertions, 1.0)
        records = {a["id"]: self._rec() for a in sample}
        records[sample[0]["id"]] = self._rec(caught=False)
        result = self.m.analyse(self.assertions, records, 1.0)
        self.assertIn("assertion_survived_mutation", [g["code"] for g in result["gaps"]])
        self.assertEqual(result["survived"], [sample[0]["id"]])

    def test_full_kill_rate_passes(self):
        sample = self.m.select_sample(self.assertions, 1.0)
        records = {a["id"]: self._rec() for a in sample}
        result = self.m.analyse(self.assertions, records, 1.0)
        self.assertEqual(result["kill_rate"], 1.0)
        self.assertEqual(result["gaps"], [])

    def test_missing_record_is_unverified(self):
        result = self.m.analyse(self.assertions, {}, 0.5)
        self.assertIn("assertion_unverified", [g["code"] for g in result["gaps"]])
        self.assertEqual(result["kill_rate"], None)

    def test_mutation_text_is_required(self):
        sample = self.m.select_sample(self.assertions, 1.0)
        records = {a["id"]: {"mutation": "", "caught": True} for a in sample}
        with self.assertRaises(ValueError):
            self.m.analyse(self.assertions, records, 1.0)

    def test_unsampled_required_are_disclosed(self):
        sample = self.m.select_sample(self.assertions, 0.5)
        records = {a["id"]: self._rec() for a in sample}
        result = self.m.analyse(self.assertions, records, 0.5)
        self.assertEqual(len(result["unsampled_required"]), 5)
        self.assertIn("不得写「通过」", result["scope"])


class MeasureEngineContract(unittest.TestCase):
    """取数引擎的契约：背景来源必须显式声明，绝不兜底成白色。"""

    def setUp(self):
        self.text = (SCRIPTS / "ui_measure.js").read_text(encoding="utf-8")

    def test_declares_background_source(self):
        self.assertIn("background_source", self.text)
        for source in ("solid", "image", "gradient", "unknown"):
            self.assertIn(source, self.text)

    def test_returns_unknown_instead_of_white(self):
        self.assertIn("return { source: 'unknown'", self.text)

    def test_implements_target_exceptions(self):
        for field in ("inline_in_text", "spacing_clear", "ua_controlled", "essential"):
            self.assertIn(field, self.text)

    def test_spacing_probe_is_differential(self):
        self.assertIn("before_clipped", self.text)
        self.assertIn("after_clipped", self.text)


if __name__ == "__main__":
    unittest.main()
