"""gate_checks.py 门禁测试（阶段 2 验收 + 各检查项触发验证）。"""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CASES_12, SCRIPTS, load  # noqa: E402

import gate_checks as gc  # noqa: E402

POLICY = json.loads((Path(gc.DEFAULT_POLICY)).read_text(encoding="utf-8-sig"))


def run_gate(cases, policy=None):
    return gc.GateRunner(policy or copy.deepcopy(POLICY)).run(cases)


def failed_ids(report):
    return {c["id"] for c in report["checks"] if c["status"] == "failed"}


def make_pair_cases(mutate=None, dst_title="对照用例（不同标题）", src_mutate=None):
    """把 TC-M01-004 改成 TC-M01-003 的执行副本，再按需改动单维度。"""
    cases = load(CASES_12)
    src = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
    if src_mutate:
        src_mutate(src)
    dst = copy.deepcopy(src)
    dst["id"] = "TC-M01-004"
    if dst_title is not None:
        dst["title"] = dst_title
    if mutate:
        mutate(dst)
    idx = next(i for i, t in enumerate(cases["testcases"]) if t["id"] == "TC-M01-004")
    cases["testcases"][idx] = dst
    return cases


class TestFullGate(unittest.TestCase):
    def test_sample12_all_blocks_pass(self):
        report = run_gate(load(CASES_12))
        self.assertEqual(failed_ids(report), set(), json.dumps(report, ensure_ascii=False)[:2000])
        self.assertEqual(report["counts"], {"testcases": 12, "smoke": 2, "p0": 2})

    def test_cov_ui_zero_without_ruling_is_blocked(self):
        cases = load(CASES_12)
        cases["applicability"].pop("visual")
        cases["applicability"].pop("accessibility")
        report = run_gate(cases)
        self.assertIn("COV-UI", failed_ids(report))
        issues = next(c["issues"] for c in report["checks"] if c["id"] == "COV-UI")
        self.assertEqual({i["why"].split()[0] for i in issues}, {"visual", "accessibility"})

    def test_cov_ui_zero_with_exempt_ruling_passes(self):
        report = run_gate(load(CASES_12))
        self.assertNotIn("COV-UI", failed_ids(report))
        self.assertIn("COV-UI", [c["id"] for c in report["checks"]])

    def test_cov_ui_present_case_needs_no_ruling(self):
        cases = load(CASES_12)
        cases["testcases"][0]["attributes"] = ["functional", "visual", "accessibility"]
        cases["applicability"].pop("visual")
        cases["applicability"].pop("accessibility")
        self.assertNotIn("COV-UI", failed_ids(run_gate(cases)))

    def test_cov_ui_legacy_set_without_applicability_warns_not_blocks(self):
        """未声明 applicability 的存量用例集降为告警，报告仍可见覆盖缺口。"""
        cases = load(CASES_12)
        cases.pop("applicability")
        report = run_gate(cases)
        self.assertNotIn("COV-UI", failed_ids(report))
        check = next(c for c in report["checks"] if c["id"] == "COV-UI")
        self.assertEqual(check["status"], "warning")
        self.assertTrue(check["issues"], "存量缺口必须在报告中可见，不得静默通过")

    def test_s0_blocks_downstream(self):
        cases = load(CASES_12)
        del cases["testcases"][0]["assertions"]
        report = run_gate(cases)
        self.assertIn("S0", failed_ids(report))
        block_checks = [c["id"] for c in report["checks"]]
        self.assertEqual(block_checks, ["S0"], "S0 失败时不得计算后续门禁")

    def test_report_has_elapsed_ms(self):
        """D1 校准机制：门禁耗时自动采集。"""
        report = run_gate(load(CASES_12))
        self.assertIsInstance(report.get("elapsed_ms"), int)
        self.assertGreaterEqual(report["elapsed_ms"], 0)

    def test_g1_rules_configurable(self):
        """D3 方案 §12：G1 规则集由 policy.gate_rules.g1 覆盖。"""
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        tc["steps"][1]["action"] = "点击「下一页」按钮后进入相关页面"
        policy = copy.deepcopy(POLICY)
        policy["gate_rules"] = {"g1": {"banned_step_patterns": [
            {"pattern": "进入相关页面", "hint": "测试自定义提示"}]}}
        report = run_gate(cases, policy)
        g1 = next(c for c in report["checks"] if c["id"] == "G1")
        self.assertEqual(g1["status"], "failed")
        self.assertIn("测试自定义提示", g1["issues"][0]["why"])


class TestSingleChecks(unittest.TestCase):
    def test_g2_vague_expect(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        tc["assertions"][0]["expect"] = "验证成功"
        report = run_gate(cases)
        self.assertIn("G2", failed_ids(report))

    def test_s0_catches_placeholder(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        tc["assertions"][0]["expect"] = "TODO"
        report = run_gate(cases)
        self.assertIn("S0", failed_ids(report))

    def test_g3_b_class_smoke(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-002")
        tc["suites"].append("smoke")
        report = run_gate(cases)
        self.assertIn("G3", failed_ids(report))

    def test_g6_merged_action(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        tc["steps"][1]["action"] = "点击「下一页」按钮并验证内容"
        report = run_gate(cases)
        self.assertIn("G6", failed_ids(report))

    def test_g5_duplicate_pair(self):
        """实质相同的执行副本（仅 ID/标题不同）仍由 G5 阻断。"""
        cases = make_pair_cases(dst_title="不同标题的执行副本")
        report = run_gate(cases)
        self.assertIn("G5", failed_ids(report))
        g5 = next(c for c in report["checks"] if c["id"] == "G5")
        self.assertTrue(any("执行签名相同" in issue["why"] for issue in g5["issues"]))

    def test_v05_short_description(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        tc["title"] = "短"
        tc["steps"] = [{"action": "a", "expected": "b"}]
        tc["assertions"] = [{"check": "c", "oracle": "o", "expect": 1}]
        report = run_gate(cases)
        self.assertIn("V05", failed_ids(report))

    def test_cov_method_without_witness(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-006")
        tc["method_evidence"] = {"boundary": None}
        report = run_gate(cases)
        self.assertIn("COV", failed_ids(report))

    def test_delivery_ratio_gate_over_threshold(self):
        """默认策略：冒烟交付占比越界仅 WARN 可见；必测冒烟义务仍 BLOCK。"""
        cases = load(CASES_12)
        for tc in cases["testcases"][4:10]:
            if "smoke" not in tc["suites"]:
                tc["suites"].append("smoke")
                tc["smoke_source"] = "A"
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 5
        report = run_gate(cases, policy)
        self.assertNotIn("RATIO-SMOKE", failed_ids(report))
        smoke_warn = next(c for c in report["checks"] if c["id"] == "RATIO-SMOKE-W")
        self.assertEqual(smoke_warn["status"], "warning")
        self.assertTrue(any("高于上限" in i["why"] and "纯统计" in i["why"]
                            for i in smoke_warn["issues"]))
        # 旧固定策略缺 level 仍按 BLOCK 兼容
        legacy = copy.deepcopy(policy)
        legacy["thresholds"]["smoke"]["delivery_ratio"].pop("level", None)
        self.assertIn("RATIO-SMOKE", failed_ids(run_gate(cases, legacy)))
        # 下限方向同样只是 WARN
        low_policy = copy.deepcopy(policy)
        low_policy["thresholds"]["smoke"]["delivery_ratio"]["min"] = 0.8
        low_report = run_gate(cases, low_policy)
        self.assertNotIn("RATIO-SMOKE", failed_ids(low_report))
        self.assertTrue(any("低于下限" in i["why"] for c in low_report["checks"]
                            if c["id"] == "RATIO-SMOKE-W" for i in c["issues"]))

    def test_invalid_smoke_delivery_level_raises(self):
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["smoke"]["delivery_ratio"]["level"] = "IGNORE"
        with self.assertRaises(ValueError):
            run_gate(load(CASES_12), policy)

    def test_smoke_stat_warn_does_not_mask_required_smoke_obligation(self):
        """统计 WARN 不削弱必测冒烟义务：小样本某需求零冒烟仍 BLOCK。"""
        cases = load(CASES_12)
        cases["requirements"].append({
            "id": "REQ-02", "name": "彻底删除", "source": "需求正文",
            "description": "二次确认后彻底删除", "confirmation": "confirmed"})
        for feature in cases["features"][0]["children"]:
            if feature["id"] == "FP-03":
                feature["requirement_ids"] = ["REQ-02"]
        for ac in cases["acceptance"]:
            if ac["id"] == "AC-03":
                ac["requirement_id"] = "REQ-02"
        report = run_gate(cases)
        self.assertIn("RATIO-SMOKE", failed_ids(report))
        self.assertTrue(any("REQ-02" in i["why"] for c in report["checks"]
                            if c["id"] == "RATIO-SMOKE" for i in c["issues"]))

    def test_small_sample_smoke_per_requirement(self):
        """小样本绝对规则按需求生效：一个需求零冒烟也必须 BLOCK，不能只看全集为 0。"""
        cases = load(CASES_12)
        cases["requirements"].append({
            "id": "REQ-02", "name": "彻底删除", "source": "需求正文第4节",
            "description": "二次确认后彻底删除且不可恢复", "confirmation": "confirmed",
        })
        for feature in cases["features"][0]["children"]:
            if feature["id"] == "FP-03":
                feature["requirement_ids"] = ["REQ-02"]
        for ac in cases["acceptance"]:
            if ac["id"] == "AC-03":
                ac["requirement_id"] = "REQ-02"
        report = run_gate(cases)
        check = next(c for c in report["checks"] if c["id"] == "RATIO-SMOKE")
        self.assertEqual(check["status"], "failed")
        self.assertTrue(any("REQ-02" in issue["why"] for issue in check["issues"]))

    def test_p0_delivery_gate(self):
        """旧策略（缺 distribution_level）保留原 BLOCK 兼容行为。"""
        cases = load(CASES_12)
        for tc in cases["testcases"][6:12]:
            tc["priority"] = "P0"
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 5
        policy["thresholds"]["p0"].pop("distribution_level", None)
        report = run_gate(cases, policy)
        self.assertIn("RATIO-P0", failed_ids(report))

    def test_p0_delivery_warns_not_blocks_by_default(self):
        """默认策略：大样本 P0 超阈值只出分布告警，列明分子/分母与业务提醒。"""
        cases = load(CASES_12)
        for tc in cases["testcases"][6:12]:
            tc["priority"] = "P0"
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 5
        report = run_gate(cases, policy)
        self.assertNotIn("RATIO-P0", failed_ids(report))
        p0_check = next(c for c in report["checks"] if c["id"] == "RATIO-P0")
        self.assertEqual(p0_check["status"], "passed")
        self.assertIn("复核线索", p0_check["passed_msg"])
        self.assertNotIn("P0 占比符合", p0_check["passed_msg"])
        p0_warn = next(c for c in report["checks"] if c["id"] == "RATIO-P0-W")
        self.assertEqual(p0_warn["status"], "warning")
        self.assertTrue(any(
            "P0 分布信号" in issue["why"] and "8/12" in issue["why"]
            and "业务损失" in issue["why"] and "不得" in issue["why"]
            for issue in p0_warn["issues"]))
        self.assertTrue(any("批内 P0 浓度" in issue["why"] and "8/12" in issue["why"]
                            for issue in p0_warn["issues"]))

    def test_p0_distribution_at_threshold_not_warning(self):
        """恰好等于上限（3/12=25%）不产生告警，验证比较为严格大于。"""
        cases = load(CASES_12)
        cases["testcases"][6]["priority"] = "P0"
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 0
        policy["thresholds"]["p0"]["delivery_max_ratio"]["max"] = 0.25
        report = run_gate(cases, policy)
        self.assertNotIn("RATIO-P0", failed_ids(report))
        p0_warn = next(c for c in report["checks"] if c["id"] == "RATIO-P0-W")
        self.assertFalse(any("交付占比" in issue["why"] for issue in p0_warn["issues"]))

    def test_small_sample_missing_p0_warns_by_default_and_legacy_blocks(self):
        """小样本模块无 P0 是分布告警；旧策略缺字段仍阻断。"""
        cases = load(CASES_12)
        for tc in cases["testcases"]:
            if tc.get("priority") == "P0":
                tc["priority"] = "P1"
        report = run_gate(cases)
        self.assertNotIn("RATIO-P0", failed_ids(report))
        p0_warn = next(c for c in report["checks"] if c["id"] == "RATIO-P0-W")
        self.assertEqual(p0_warn["status"], "warning")
        self.assertTrue(any("M01" in issue["why"] and "无 P0" in issue["why"]
                            and "业务损失" in issue["why"] for issue in p0_warn["issues"]))
        legacy = copy.deepcopy(POLICY)
        legacy["thresholds"]["p0"].pop("distribution_level", None)
        self.assertIn("RATIO-P0", failed_ids(run_gate(cases, legacy)))

    def test_p0_distribution_warning_does_not_mask_missing_required_obligation(self):
        """P0 降为告警不削弱真实必测义务：覆盖义务缺失仍阻断。"""
        cases = load(CASES_12)
        for tc in cases["testcases"][6:12]:
            tc["priority"] = "P0"
        cases["coverage_obligations"][0]["tc_ids"] = []
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 5
        report = run_gate(cases, policy)
        self.assertNotIn("RATIO-P0", failed_ids(report))
        self.assertTrue({"COV-LAYERS", "S0"} & failed_ids(report),
                        f"缺少必测义务时仍应阻断，实际 failed={failed_ids(report)}")
        self.assertNotEqual(report["status"], "pass")

    def test_invalid_p0_distribution_level_raises(self):
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["p0"]["distribution_level"] = "IGNORE"
        with self.assertRaises(ValueError):
            run_gate(load(CASES_12), policy)

    def test_g5_legacy_similarity_policy_blocks_high_similarity_contrast(self):
        """缺 dedupe.mode 的旧策略仍按文本相似度阻断，语义不打折扣。"""
        def mutate(dst):
            dst["role"] = "只读访客"
            dst["assertions"][0]["expect"] = "无权限访问并被拒绝"
        cases = make_pair_cases(mutate=mutate)
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["dedupe"].pop("mode", None)
        report = run_gate(cases, policy)
        self.assertIn("G5", failed_ids(report))

    def test_g5_legal_contrasts_warn_with_diff_dimensions(self):
        """签名不同但文本高相似：仅 G5-W 提示差异维度，不再误阻断。"""
        def role_mutate(dst):
            dst["role"] = "只读访客"
            dst["assertions"][0]["expect"] = "无权限访问并被拒绝"

        def condition_mutate(dst):
            dst["data"]["independent_page"] = False
            dst["assertions"][0]["check"] = "独立页面打开后的列表条目数"
            dst["assertions"][0]["expect"] = "当前页内展示 1 条"

        def data_mutate(dst):
            dst["data"] = {"per_page": 0}

        scenarios = [
            ("role/expect", role_mutate, ("role", "assertions.expect")),
            ("single condition", condition_mutate, ("data", "assertions.check", "assertions.expect")),
            ("data type", data_mutate, ("data",)),
        ]
        for name, mutate, expected_dims in scenarios:
            with self.subTest(name=name):
                cases = make_pair_cases(mutate=mutate)
                report = run_gate(cases)
                self.assertNotIn("G5", failed_ids(report))
                g5w = next(c for c in report["checks"] if c["id"] == "G5-W")
                self.assertEqual(g5w["status"], "warning")
                issue = next(i for i in g5w["issues"]
                             if i["case_id"] == "TC-M01-003~TC-M01-004")
                self.assertIn("高相似但执行语义不同", issue["why"])
                self.assertIn("差异维度", issue["why"])
                for dim in expected_dims:
                    self.assertIn(dim, issue["why"])

    def test_g5_placeholder_still_blocks(self):
        cases = load(CASES_12)
        cases["testcases"][0]["remarks"] = "TODO"
        report = run_gate(cases)
        self.assertIn("G5", failed_ids(report))
        g5 = next(c for c in report["checks"] if c["id"] == "G5")
        self.assertTrue(any("TODO" in issue["why"] for issue in g5["issues"]))

    def test_g5_data_types_0_empty_false_null_are_distinct(self):
        values = [0, "", False, None]
        keys = {gc.execution_key({"data": {"value": v}}) for v in values}
        self.assertEqual(len(keys), 4, "0/空串/false/null 的类型差异必须保留")
        for a, b in [(0, ""), (0, False), (False, None), ("", None)]:
            with self.subTest(a=a, b=b):
                cases = make_pair_cases(
                    src_mutate=lambda tc, a=a: tc.update({"data": {"value": a}}),
                    mutate=lambda tc, b=b: tc.update({"data": {"value": b}}),
                )
                report = run_gate(cases)
                self.assertNotIn("G5", failed_ids(report))
                g5w = next(c for c in report["checks"] if c["id"] == "G5-W")
                issue = next(i for i in g5w["issues"]
                             if i["case_id"] == "TC-M01-003~TC-M01-004")
                self.assertIn("data", issue["why"])

    def test_g5_origin_is_business_data_and_nested_kept(self):
        a = {"data": {"input": "same", "origin": "K01"}}
        b = {"data": {"input": "same", "origin": "新增假设"}}
        self.assertNotEqual(gc.execution_key(a), gc.execution_key(b))
        nested_a = {"data": {"input": {"origin": "A"}}}
        nested_b = {"data": {"input": {"origin": "B"}}}
        self.assertNotEqual(gc.execution_key(nested_a), gc.execution_key(nested_b))
        cases = make_pair_cases(
            src_mutate=lambda tc: tc.update(data={"origin": "Shanghai"}),
            mutate=lambda tc: tc.update(data={"origin": "Shanghai"}),
            dst_title="不同标题的真实复制")
        self.assertIn("G5", failed_ids(run_gate(cases)))

    def test_g5_origin_is_business_input(self):
        for left, right in [("Shanghai", "Beijing"), ("K01", "K02"), (False, 0)]:
            with self.subTest(left=left, right=right):
                cases = make_pair_cases(
                    src_mutate=lambda tc: tc.update(data={"origin": left}),
                    mutate=lambda tc: tc.update(data={"origin": right}),
                    dst_title="仅改变出发地")
                self.assertEqual(failed_ids(run_gate(cases)), set())
                self.assertNotEqual(gc.execution_key({"data": {"origin": left}}),
                                    gc.execution_key({"data": {"origin": right}}))

    def test_g5_business_controls_preserved(self):
        """报名/调查/投票/已有问卷/独立报名及非问卷星订单场景独立保留。"""
        scenarios = [
            ("报名", "报名活动输入"),
            ("调查", "问卷调查输入"),
            ("投票", "投票活动输入"),
            ("已有问卷", "使用已有问卷输入"),
            ("独立报名", "独立报名输入"),
            ("订单", "非问卷星订单输入"),
        ]
        for label, value in scenarios:
            with self.subTest(label=label):
                cases = make_pair_cases(
                    src_mutate=lambda tc, label=label, value=value: tc.update({
                        "title": f"{label}对照", "data": {"input": value}}),
                    mutate=lambda tc, value=value: tc.update({
                        "data": {"input": value + "-不同业务条件"}}),
                    dst_title=f"{label}独立保留",
                )
                report = run_gate(cases)
                self.assertNotIn("G5", failed_ids(report))
                g5w = next(c for c in report["checks"] if c["id"] == "G5-W")
                issue = next(i for i in g5w["issues"]
                             if i["case_id"] == "TC-M01-003~TC-M01-004")
                self.assertIn("data", issue["why"])

    def test_invalid_dedupe_mode_raises(self):
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["dedupe"]["mode"] = "bogus"
        with self.assertRaises(ValueError):
            run_gate(load(CASES_12), policy)

    def test_batch_warn_smoke(self):
        cases = load(CASES_12)
        for tc in cases["testcases"][6:10]:
            if "smoke" not in tc["suites"]:
                tc["suites"].append("smoke")
                tc["smoke_source"] = "A"
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 5
        report = run_gate(cases, policy)
        g5w = next(c for c in report["checks"] if c["id"] == "RATIO-SMOKE-W")
        self.assertEqual(g5w["status"], "warning")

    def test_g1_5_accepts_table_quantifiers(self):
        """审核补充：行/列/页 等表格类量词是可观测信号（导出/表格类断言常用）。"""
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        tc["steps"][-1] = {"action": "打开导出文件并核对首列问卷标题行数", "expected": "文件含 3 行问卷记录"}
        report = run_gate(cases)
        self.assertNotIn("G1.5", failed_ids(report))

    def test_g7_out_of_scope_feature(self):
        cases = load(CASES_12)
        scope = {"leaf_ids": ["FP-01", "FP-02"]}
        report = gc.GateRunner(copy.deepcopy(POLICY)).run(cases, set(scope["leaf_ids"]))
        self.assertIn("G7", failed_ids(report))


class PolicySeverityAndGapTests(unittest.TestCase):
    """B：纯统计指标默认 WARN 可见；旧策略缺级别保持 BLOCK；非法级别拒绝；真实义务/证据仍阻断。"""

    def test_l3_method_count_warns_by_default_and_legacy_blocks(self):
        cases = load(CASES_12)
        for tc in cases["testcases"]:
            if tc["id"] != "TC-M01-001":
                tc.pop("method_evidence", None)
        report = run_gate(cases)
        self.assertNotIn("COV-LAYERS", failed_ids(report))
        warn = next(c for c in report["checks"] if c["id"] == "COV-LAYERS-W")
        self.assertEqual(warn["status"], "warning")
        self.assertTrue(any("L3" in i["why"] and "低于下限" in i["why"] for i in warn["issues"]))
        legacy = copy.deepcopy(POLICY)
        for layer in legacy["structure"]["coverage_layers"]:
            if layer["id"] == "L3":
                layer.pop("min_witnessed_methods_level", None)
        self.assertIn("COV-LAYERS", failed_ids(run_gate(cases, legacy)))

    def test_l3_fake_or_missing_witness_still_blocks_by_default(self):
        cases = load(CASES_12)
        tc = next(t for t in cases["testcases"] if t["id"] == "TC-M01-006")
        tc["method_evidence"] = {"boundary": {}}
        report = run_gate(cases)
        self.assertIn("COV-LAYERS", failed_ids(report))

    def test_invalid_l3_method_level_raises(self):
        policy = copy.deepcopy(POLICY)
        for layer in policy["structure"]["coverage_layers"]:
            if layer["id"] == "L3":
                layer["min_witnessed_methods_level"] = "OFF"
        with self.assertRaises(ValueError):
            run_gate(load(CASES_12), policy)

    def test_path_ratio_warns_by_default_but_hard_path_gaps_block(self):
        cases = make_workflow_cases(
            na_exception=[{"reason": f"场景{i}无失败重试入口：无重试按钮", "business_object": "失败重试",
                           "checked_at": "2026-11-17"} for i in (1, 2)],
            na_permission=[{"reason": f"场景{i}仅单角色可用", "business_object": "角色",
                            "checked_at": "2026-11-17"} for i in (1, 2)])
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = 0
        report = run_gate(cases, policy)
        self.assertNotIn("COV-PATH", failed_ids(report))
        warn = next(c for c in report["checks"] if c["id"] == "COV-PATH-W")
        self.assertEqual(warn["status"], "warning")
        self.assertTrue(any("exception_coverage" in i["why"] and "纯统计" in i["why"]
                            for i in warn["issues"]))
        # 必选异常/权限路径无 TC/无合法豁免仍硬阻断（即使比例 WARN）
        hard = make_workflow_cases(na_exception="字符串豁免", na_permission="字符串豁免", n=1)
        self.assertIn("COV-PATH", failed_ids(run_gate(hard, policy)))
        # 非法等级拒绝
        bad = copy.deepcopy(policy)
        bad["thresholds"]["path_coverage"]["ratio_level"] = "SKIP"
        with self.assertRaises(ValueError):
            run_gate(cases, bad)

    def _with_gap(self, gap):
        cases = load(CASES_12)
        cases["coverage_gaps"] = [gap]
        return cases

    def test_non_required_material_gap_advisory_plan_continues_and_visible(self):
        gap = {"gap_id": "GAP-01", "kind": "data_unavailable", "target": "成本实测",
               "reason": "需执行阶段实测成本与耗时", "obligation": "执行阶段采集实测成本",
               "required": False, "status": "open"}
        report = run_gate(self._with_gap(gap))
        self.assertNotIn("COV-LAYERS", failed_ids(report))
        warn = next(c for c in report["checks"] if c["id"] == "COV-LAYERS-W")
        self.assertEqual(warn["status"], "warning")
        self.assertTrue(any(i.get("case_id") == "GAP-01" and "非必需材料缺口" in i["why"]
                            for i in warn["issues"] if isinstance(i, dict)))
        entry = report["coverage_matrix"]["open_registered_gaps"][0]
        self.assertTrue(entry["advisory"])
        self.assertFalse(entry["verified"])
        self.assertEqual(entry["state"], "open")

    def test_unclear_or_required_or_design_gap_blocks(self):
        base = {"gap_id": "GAP-02", "kind": "data_unavailable", "target": "成本实测",
                "reason": "原因", "obligation": "补齐动作"}
        for label, extra in [
            ("unmarked", {}),
            ("required_true", {"required": True}),
            ("required_string", {"required": "false"}),
            ("design_gap", {"required": False, "kind": "element_uncovered"}),
            ("critical", {"required": False, "severity": "critical"}),
        ]:
            with self.subTest(label=label):
                gap = dict(base, **extra)
                if label == "design_gap":
                    gap["gap_id"] = "GAP-02"
                report = run_gate(self._with_gap(gap))
                if label == "required_string":
                    self.assertIn("S0", failed_ids(report))
                    self.assertEqual(report["status"], "fail")
                    continue
                self.assertIn("COV-LAYERS", failed_ids(report), label)

    def test_shell_closed_by_not_evidence_and_real_evidence_closes(self):
        advisory = {"gap_id": "GAP-03", "kind": "data_unavailable", "target": "成本实测",
                    "reason": "执行阶段实测", "obligation": "执行阶段采集", "required": False,
                    "status": "closed", "closed_by": {"testcase": "TC-M01-002",
                                                      "tc_ids": ["TC-M01-002"]}}
        report = run_gate(self._with_gap(advisory))
        entry = report["coverage_matrix"]["open_registered_gaps"][0]
        self.assertEqual(entry["gap_id"], "GAP-03")
        self.assertTrue(entry["closed_by_rejected"], "空壳/仅挂用例不得冒充关闭证据")
        self.assertFalse(entry["verified"])
        self.assertTrue(any(c["id"] == "COV-LAYERS-W" and c["status"] == "warning"
                            for c in report["checks"]))
        # 必测缺口挂用例空壳 closed_by 也不得关闭
        blocking = {"gap_id": "GAP-04", "kind": "element_uncovered", "target": "FP-01",
                    "reason": "缺设计", "obligation": "补设计", "closed_by": {"testcase": "TC-M01-002"}}
        self.assertIn("COV-LAYERS", failed_ids(run_gate(self._with_gap(blocking))))
        # 真实证据载荷才关闭
        real = dict(advisory, closed_by={"evidence_refs": ["evidence/cost-actual.json"],
                                         "checked_at": "2026-12-30"})
        report = run_gate(self._with_gap(real))
        self.assertEqual(report["coverage_matrix"]["open_registered_gaps"], [])
        self.assertFalse(any(c["id"] == "COV-LAYERS-W" for c in report["checks"]))

    def test_g5w_digest_aggregates_human_view_but_json_keeps_all_pairs(self):
        cases = load(CASES_12)
        src = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        for i in range(8):
            clone = copy.deepcopy(src)
            clone["id"] = f"TC-M01-{13 + i:03d}"
            clone["data"] = {"input": f"样例值{i}"}
            cases["testcases"].append(clone)
        report = run_gate(cases)
        g5w = next(c for c in report["checks"] if c["id"] == "G5-W")
        self.assertEqual(g5w["status"], "warning")
        self.assertGreater(len(g5w["issues"]), 50, "原始 JSON 保留完整配对且不截断")
        self.assertTrue(all(isinstance(i, dict) for i in g5w["issues"]))
        digest = gc.format_g5w_digest(g5w["issues"])
        self.assertIn(f"共 {len(g5w['issues'])} 对", digest)
        self.assertIn("代表对", digest)
        self.assertIn("等", digest)
        self.assertIn("data×", digest)
        self.assertEqual(len(gc.format_g5w_digest(g5w["issues"]).split("代表对：")[1].split("；")[0].split("、")), 5)
        # 真实执行签名重复仍 BLOCK，不因聚合降级
        dup = make_pair_cases(dst_title="执行副本")
        self.assertIn("G5", failed_ids(run_gate(dup)))

    def _smoke_56(self, smoke_count):
        cases = load(CASES_12)
        src = cases["testcases"]
        out = []
        for n in range(1, 57):
            base = src[(n - 1) % len(src)]
            tc = copy.deepcopy(base)
            tc["id"] = f"TC-M01-{n:03d}"
            tc["data"] = dict(base.get("data") or {}, input=f"样本{n}")
            suites = [s for s in (tc.get("suites") or []) if s != "smoke"]
            if n <= smoke_count:
                suites.append("smoke")
            tc["suites"] = suites
            out.append(tc)
        cases["testcases"] = out
        for ac in cases["acceptance"]:
            ac["case_ids"] = [t["id"] for t in out
                              if t.get("required") is True and ac["id"] in t.get("acceptance_ids", [])]
        return cases

    def test_56_sample_smoke_11_and_12_default_warn_legacy_block(self):
        """11/56 在默认与旧策略均可交付；12/56 默认仅 RATIO-SMOKE-W，旧固定策略仍阻断。"""
        for count in (11, 12):
            with self.subTest(smoke=count, mode="default"):
                rep = run_gate(self._smoke_56(count))
                self.assertNotIn("RATIO-SMOKE", failed_ids(rep))
                warn = next(c for c in rep["checks"] if c["id"] == "RATIO-SMOKE-W")
                self.assertEqual(warn["status"], "warning" if count == 12 else "passed")
            legacy = copy.deepcopy(POLICY)
            legacy["thresholds"]["smoke"]["delivery_ratio"].pop("level", None)
            rep = run_gate(self._smoke_56(count), legacy)
            if count == 12:
                self.assertIn("RATIO-SMOKE", failed_ids(rep))
            else:
                self.assertNotIn("RATIO-SMOKE", failed_ids(rep))

    def test_cli_warning_exit_zero_and_visible(self):
        """CLI 下游不把 WARN 当 BLOCK：状态 warning、退出码 0、提示可见。"""
        import subprocess
        cases = self._with_gap({"gap_id": "GAP-05", "kind": "data_unavailable",
                                "target": "成本实测", "reason": "执行阶段实测",
                                "obligation": "执行阶段采集", "required": False, "status": "open"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
            p = subprocess.run([sys.executable, str(SCRIPTS / "gate_checks.py"),
                                "--cases", str(path), "--json"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            report = json.loads(p.stdout)
            self.assertEqual(report["status"], "warning")
            warn = next(c for c in report["checks"] if c["id"] == "COV-LAYERS-W")
            self.assertEqual(warn["status"], "warning")
            p2 = subprocess.run([sys.executable, str(SCRIPTS / "gate_checks.py"),
                                 "--cases", str(path)], capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            self.assertIn("GAP-05", p2.stdout)
            self.assertIn("COV-LAYERS-W", p2.stdout)


def _cov_tc(i, scn_id, path_id):
    return {"id": f"TC-M01-{i:03d}", "title": f"场景{i}正向提交并读回", "feature_ids": ["FP-01"], "acceptance_ids": ["AC-01"],
            "scenario_id": scn_id, "path_id": path_id, "layer": "ui", "attributes": ["functional"], "suites": ["feature"],
            "classification_reason": "验证主流程提交与读回行为", "priority": "P1", "required": True, "role": "测试账号",
            "preconditions": ["测试环境已部署本次版本", "账号已登录数据处理后台", "预置一条可提交的业务数据"], "data": {"input": "样例值"},
            "steps": [{"action": "进入「数据处理」页面并点击「提交」", "expected": "提交成功且提示「已保存」"},
                      {"action": "刷新页面后核对结果区", "expected": "结果区显示 1 条已保存记录"}],
            "assertions": [{"check": "保存后结果区条数", "oracle": "结果区列表分页统计", "expect": 1}],
            "dependency_mode": "real", "cleanup": "删除本次提交的业务数据", "project": "异常路径门禁测试", "menu_path": "数据处理→提交"}


def make_workflow_cases(exception_map=None, na_exception=None, na_permission=None, n=2):
    """E7 测试用最小 workflow 样本（过 S0：required AC 双向、场景路径引用有效）。"""
    exception_map = exception_map or {}
    scenarios, tcs, pid = [], [], 0
    for i in range(1, n + 1):
        paths = {"positive": [], "boundary": [], "exception": [], "permission": []}
        pid += 1
        paths["positive"].append({"id": f"PATH-{pid:03d}", "description": f"场景{i}正向提交并读回"})
        if exception_map.get(i):
            pid += 1
            paths["exception"].append({"id": f"PATH-{pid:03d}", "description": f"场景{i}提交失败后的错误反馈与恢复"})
        na = {}
        if na_exception is not None and not paths["exception"]:
            entry = na_exception[i - 1] if isinstance(na_exception, list) else na_exception
            if entry is not None:
                na["exception"] = entry
        if na_permission is not None:
            entry = na_permission[i - 1] if isinstance(na_permission, list) else na_permission
            if entry is not None:
                na["permission"] = entry
        scenarios.append({"id": f"SCN-{i:02d}", "name": f"业务场景{i}的数据处理旅程", "goal": "验证主流程与异常反馈",
                          "feature_ids": ["FP-01"], "paths": paths, "not_applicable": na})
        tcs.append(_cov_tc(i, f"SCN-{i:02d}", paths["positive"][0]["id"]))
        # v3 G05：声明的异常路径必须有真实关联用例，不能“有声明即覆盖”
        for ep in paths["exception"]:
            et = _cov_tc(i, f"SCN-{i:02d}", ep["id"])
            et["id"] = f"TC-M01-{i:03d}-EX"
            et["title"] = f"场景{i}异常路径用例"
            et["required"] = False
            tcs.append(et)
    return {
        "meta": {"schema_version": "1.0", "id": "REQ-01", "title": "异常路径门禁测试", "flow_kind": "workflow"},
        "requirements": [{"id": "REQ-01", "name": "数据处理", "source": "门禁测试需求", "description": "数据提交与异常反馈", "confirmation": "confirmed"}],
        "features": [{"id": "M01", "name": "数据处理", "description": "数据处理功能组", "children": [
            {"id": "FP-01", "name": "数据处理提交", "description": "提交并读回结果", "requirement_ids": ["REQ-01"]},
            {"id": "FP-02", "name": "异常反馈", "description": "失败时的反馈与恢复", "requirement_ids": ["REQ-01"]},
        ]}],
        "acceptance": [{"id": "AC-01", "requirement_id": "REQ-01", "description": "提交后结果区条数与提交内容可核对", "reason": "核心业务规则",
                        "required": True, "confirmation": "confirmed", "oracle": "结果页数据与提交内容一致",
                        "elements": {"scene": "数据处理页面", "object": "提交按钮与结果区", "condition": "已登录且有一条可提交数据", "focus": "提交后读回一致"},
                        "case_mode": "OR", "alternative_reason": "每场景一条必要正向用例登记", "case_ids": [f"TC-M01-{i:03d}" for i in range(1, n + 1)]}],
        "scenarios": scenarios,
        "testcases": tcs,
    }


class TestCovPath(unittest.TestCase):
    """E7：异常/权限路径配比与豁免举证门禁（COV-PATH）。"""

    def policy_with(self, small_below=0, min_ratio=0.5):
        policy = copy.deepcopy(POLICY)
        policy["thresholds"]["small_sample"]["case_count_below"] = small_below
        policy["thresholds"]["path_coverage"] = {"exception_coverage_min": min_ratio}
        return policy

    def cov(self, report):
        return next(c for c in report["checks"] if c["id"] == "COV-PATH")

    def test_simple_flow_not_applicable(self):
        report = run_gate(load(CASES_12), self.policy_with())
        cov = self.cov(report)
        self.assertEqual(cov["status"], "passed")
        self.assertIn("不适用", cov["passed_msg"])

    def test_blocks_zero_exception_with_object_evidence(self):
        cases = make_workflow_cases(
            na_exception=[{"reason": f"场景{i}无失败重试入口：无重试按钮与错误码提示", "business_object": "失败重试", "checked_at": "2026-11-17"} for i in (1, 2)],
            na_permission=[{"reason": f"场景{i}仅单角色可用，无权限分支可举证", "business_object": "角色", "checked_at": "2026-11-17"} for i in (1, 2)])
        report = run_gate(cases, self.policy_with(small_below=0))
        cov = self.cov(report)
        self.assertEqual(cov["status"], "failed")
        self.assertTrue(any("exception_coverage" in i["why"] for i in cov["issues"]))

    def test_blocks_string_exemption(self):
        cases = make_workflow_cases(n=1, na_exception="场景无失败重试入口可举证", na_permission="仅单角色可用")
        report = run_gate(cases, self.policy_with(small_below=0))
        cov = self.cov(report)
        self.assertEqual(cov["status"], "failed")
        self.assertTrue(any("字符串形态" in i["why"] for i in cov["issues"]))

    def test_warn_on_small_sample(self):
        cases = make_workflow_cases(
            na_exception=[{"reason": f"场景{i}无失败重试入口：无重试按钮与错误码提示", "business_object": "失败重试", "checked_at": "2026-11-17"} for i in (1, 2)],
            na_permission=[{"reason": f"场景{i}仅单角色可用，无权限分支可举证", "business_object": "角色", "checked_at": "2026-11-17"} for i in (1, 2)])
        report = run_gate(cases, self.policy_with(small_below=20))
        cov = self.cov(report)
        self.assertEqual(cov["status"], "warning")
        self.assertTrue(any("小样本例外" in i["why"] for i in cov["issues"]))

    def test_pass_with_mixed_exception_paths(self):
        cases = make_workflow_cases(
            exception_map={1: True, 2: True},
            na_exception=[None, None, {"reason": "纯查询旅程无写入失败面：页面无提交与重试入口", "business_object": "纯查询", "checked_at": "2026-11-17"}],
            na_permission=[{"reason": f"场景{i}仅单角色可用，无权限分支可举证", "business_object": "角色", "checked_at": "2026-11-17"} for i in (1, 2, 3)],
            n=3)
        report = run_gate(cases, self.policy_with(small_below=0))
        cov = self.cov(report)
        self.assertEqual(cov["status"], "passed")
        self.assertEqual(cov["issues"], [])


class TestGateCli(unittest.TestCase):
    def test_cli_warning_exit_0(self):
        import subprocess
        p = subprocess.run(
            [sys.executable, str(SCRIPTS / "gate_checks.py"), "--cases", str(CASES_12)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_cli_missing_input_exit_2(self):
        import subprocess
        p = subprocess.run(
            [sys.executable, str(SCRIPTS / "gate_checks.py"), "--cases", "Z:/none.json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()