"""v2.2.0 外部方法五项采纳（2026-12-07 综合复核结论落地）：

1. C01–C14 覆盖方向地图（coverage_directions，与 L1–L4 正交的定向查漏）
2. V 层验证建议（verification_suggestions，F/V/O 三分）
3. pending 闭环字段贯通（owner/status/resolution，生产端契约补齐）
4. 用例五字段补强（failure_impact / assertions[].basis，可选非空）
5. 探索必逛清单（must_visit，PASS/FAIL 才算走查）

设计纪律：全部为可选增量，存量资产零破坏；只查漏不定指标；"去过不算测过"。
"""

import copy
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASE_DATA = ROOT / "scripts" / "case_data.py"
GAP_VIEW = ROOT / "scripts" / "gap_view.py"
EXPLORATION = ROOT / "scripts" / "exploration_state.py"
PHASE_GATE = ROOT / "scripts" / "phase_gate.py"
REVIEW_CHECK = ROOT / "skills" / "requirement-review" / "scripts" / "review_check.py"
RENDER_REVIEW = ROOT / "skills" / "requirement-review" / "scripts" / "render_review.py"
REVIEW_BRIDGE = ROOT / "skills" / "case-generator" / "scripts" / "review_bridge.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- cases JSON 侧

def minimal_cases():
    """最小合法 cases：1 需求 / 1 功能点 / 1 必选 AC / 1 required TC。"""
    return {
        "meta": {"schema_version": "1.0", "id": "D-1", "title": "示例",
                 "flow_kind": "simple"},
        "requirements": [{"id": "REQ-01", "name": "需求一", "source": "产品文档",
                          "description": "编辑者可保存名称", "confirmation": "confirmed"}],
        "features": [{"id": "FP-01", "name": "功能一", "description": "示例",
                      "children": [{"id": "FP-01-01", "name": "叶子一",
                                    "description": "示例",
                                    "requirement_ids": ["REQ-01"]}],
                      "requirement_ids": ["REQ-01"]}],
        "acceptance": [{"id": "AC-01", "requirement_id": "REQ-01",
                        "feature_id": "FP-01-01", "required": True,
                        "confirmation": "confirmed", "case_mode": "AND",
                        "reason": "必选：核心读回验收",
                        "description": "保存后读回同名",
                        "oracle": "刷新后列表第一行显示新名称",
                        "elements": {"scene": "编辑页", "object": "名称输入框",
                                     "condition": "已登录编辑者", "focus": "保存后读回一致"},
                        "case_ids": ["TC-M01-001"]}],
        "testcases": [{"id": "TC-M01-001", "title": "保存名称后读回一致",
                       "feature_ids": ["FP-01-01"], "acceptance_ids": ["AC-01"],
                       "layer": "ui", "attributes": ["functional"],
                       "suites": ["feature"], "classification_reason": "主流程读回验证",
                       "priority": "P0", "required": True, "role": "编辑者",
                       "preconditions": ["已登录"], "data": {"name": "示例名"},
                       "steps": [{"action": "点击「保存」", "expected": "提示成功"}],
                       "assertions": [{"check": "刷新后名称为新值",
                                       "oracle": "列表第一行文本", "expect": "示例名"}],
                       "dependency_mode": "real", "cleanup": "删除本轮记录"}],
    }


class CoverageDirectionsTests(unittest.TestCase):
    def setUp(self):
        self.cd = load_module("case_data", CASE_DATA)

    def test_valid_map_passes(self):
        data = minimal_cases()
        data["coverage_directions"] = [
            {"id": "C01", "state": "covered", "tc_ids": ["TC-M01-001"]},
            {"id": "C08", "state": "pending",
             "reason": "重复保存场景待补用例（V-01 建议核验）"},
            {"id": "C13", "state": "not_applicable",
             "reason": "本轮为纯表单改动，无容量相关变更"},
        ]
        errors, warnings = self.cd.validate(data)
        self.assertEqual([e for e in errors if "coverage_directions" in e], [])

    def test_unknown_and_duplicate_direction_rejected(self):
        data = minimal_cases()
        data["coverage_directions"] = [
            {"id": "C99", "state": "pending", "reason": "x"},
            {"id": "C01", "state": "pending", "reason": "a"},
            {"id": "C01", "state": "pending", "reason": "b"},
        ]
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("unknown direction" in e for e in errors))
        self.assertTrue(any("duplicate C01" in e for e in errors))

    def test_pending_without_reason_rejected(self):
        data = minimal_cases()
        data["coverage_directions"] = [{"id": "C08", "state": "pending"}]
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("coverage_directions[0].reason" in e for e in errors))

    def test_covered_without_tc_rejected(self):
        """covered 不绑 TC = 去过算测过，正是本地图要堵的假覆盖。"""
        data = minimal_cases()
        data["coverage_directions"] = [{"id": "C01", "state": "covered"}]
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("covered 须绑定" in e for e in errors))
        data["coverage_directions"] = [{"id": "C01", "state": "covered",
                                        "tc_ids": ["TC-NOPE-001"]}]
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("unknown testcase TC-NOPE-001" in e for e in errors))

    def test_missing_directions_warn_not_error(self):
        """查漏地图只补披露不设硬门禁：缺方向 warning，不阻断存量交付。"""
        data = minimal_cases()
        data["coverage_directions"] = [{"id": "C01", "state": "covered",
                                        "tc_ids": ["TC-M01-001"]}]
        errors, warnings = self.cd.validate(data)
        self.assertEqual([e for e in errors if "coverage_directions" in e], [])
        self.assertTrue(any("未登记方向" in w for w in warnings))

    def test_legacy_assets_untouched(self):
        errors, _ = self.cd.validate(minimal_cases())
        self.assertEqual(errors, [])


class CaseFieldAdditionsTests(unittest.TestCase):
    def setUp(self):
        self.cd = load_module("case_data", CASE_DATA)

    def _with_case(self, **changes):
        data = minimal_cases()
        data["testcases"][0].update(changes)
        return data

    def test_failure_impact_valid(self):
        data = self._with_case(failure_impact="保存失败导致编辑内容丢失")
        errors, _ = self.cd.validate(data)
        self.assertEqual([e for e in errors if "failure_impact" in e], [])

    def test_failure_impact_empty_or_placeholder_rejected(self):
        data = self._with_case(failure_impact="  ")
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("failure_impact" in e for e in errors))
        data = self._with_case(failure_impact="待补充")
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("failure_impact" in e for e in errors))

    def test_assertion_basis_valid_and_placeholder_rejected(self):
        data = minimal_cases()
        data["testcases"][0]["assertions"][0]["basis"] = "AC-01：刷新后读回一致"
        errors, _ = self.cd.validate(data)
        self.assertEqual([e for e in errors if "basis" in e], [])
        data["testcases"][0]["assertions"][0]["basis"] = "TODO"
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("assertions.basis" in e for e in errors))

    def test_verification_suggestions_passthrough_validated(self):
        data = minimal_cases()
        data["verification_suggestions"] = [
            {"id": "V-01", "feature_id": "FP-01-01",
             "suggestion": "建议核验连续保存是否产生重复记录",
             "basis": "行业惯例：表单重复提交为高发缺陷（C08 方向）"}]
        errors, _ = self.cd.validate(data)
        self.assertEqual([e for e in errors if "verification_suggestions" in e], [])
        data["verification_suggestions"][0]["id"] = "V1"
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("V1" in e for e in errors))
        data["verification_suggestions"][0] = {
            "id": "V-01", "feature_id": "FP-NOPE",
            "suggestion": "x", "basis": "y"}
        errors, _ = self.cd.validate(data)
        self.assertTrue(any("unknown reference FP-NOPE" in e for e in errors))


class GapViewNewEntriesTests(unittest.TestCase):
    def setUp(self):
        self.gv = load_module("gap_view", GAP_VIEW)

    def test_pending_direction_lands_in_unconfirmed(self):
        cases = {"coverage_directions": [
            {"id": "C08", "state": "pending", "reason": "重复保存待补"},
            {"id": "C13", "state": "not_applicable", "reason": "无容量变更"}]}
        entries = self.gv._coverage_direction_entries(cases)
        registered = [e for e in entries if e["kind"] != "coverage_direction_unregistered"]
        self.assertEqual([e["bucket"] for e in registered], ["unconfirmed", "not_applicable"])
        self.assertEqual(registered[0]["kind"], "coverage_direction_pending")

    def test_covered_direction_emits_no_entry(self):
        cases = {"coverage_directions": [{"id": "C01", "state": "covered",
                                          "tc_ids": ["TC-1"]}]}
        entries = self.gv._coverage_direction_entries(cases)
        self.assertEqual([e for e in entries if e["kind"] != "coverage_direction_unregistered"], [])

    def test_missing_directions_are_disclosed_as_uncovered(self):
        """地图只登记一个方向时，其余 13 个方向必须显式入表，不能静默当作已看。"""
        cases = {"coverage_directions": [{"id": "C01", "state": "covered",
                                          "tc_ids": ["TC-1"]}]}
        entries = self.gv._coverage_direction_entries(cases)
        unregistered = [e for e in entries
                        if e["kind"] == "coverage_direction_unregistered"]
        self.assertEqual(len(unregistered), 13)
        self.assertEqual({e["bucket"] for e in unregistered}, {"uncovered"})
        self.assertIn("C02", [e["direction_id"] for e in unregistered])

    def test_absent_direction_field_stays_backward_compatible(self):
        """字段整体缺失按可选字段处理：旧资产不因缺地图凭空多出 14 条缺口。"""
        self.assertEqual(self.gv._coverage_direction_entries({}), [])

    def test_verification_suggestion_disclosed_as_unconfirmed(self):
        cases = {"verification_suggestions": [
            {"id": "V-01", "feature_id": "FP-01", "suggestion": "核验验证码重用",
             "basis": "行业惯例"}]}
        entries = self.gv._verification_suggestion_entries(cases)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["bucket"], "unconfirmed")
        self.assertEqual(entries[0]["kind"], "verification_suggestion_unresolved")
        self.assertEqual(entries[0]["verification_id"], "V-01")


# ---------------------------------------------------------------- 评审侧

def base_review():
    return {
        "schema_version": "1.0",
        "requirement": {"id": "REQ-00", "title": "示例需求", "version": "v1",
                        "fingerprint": "sha256:" + "a" * 64,
                        "reviewed_at": "2026-12-07T10:00:00+08:00"},
        "requirements": [{"id": "REQ-01", "name": "需求一", "source": "产品文档",
                          "description": "示例", "confirmation": "confirmed"}],
        "features": [{"feature_id": "FP-01", "module_code": "M01", "name": "功能一",
                      "description": "示例", "source": "需求文档"}],
        "acceptance": [{"acceptance_id": "AC-01", "requirement_id": "REQ-01",
                        "feature_id": "FP-01", "required": True,
                        "confirmation": "confirmed",
                        "elements": {"scene": "设置页", "object": "手机号输入框",
                                     "condition": "已登录", "focus": "修改后读回"},
                        "oracle": "设置页显示新手机号"}],
        "modules": [{"module_code": "M01", "name": "模块一",
                     "feature_ids": ["FP-01"], "estimated_case_count": 3}],
        "confirmed_rules": [], "blocking": [], "pending": [],
        "go_ahead": ["FP-01"], "coverage_gaps": [], "not_reviewed": [],
    }


class ReviewVPendingTests(unittest.TestCase):
    def setUp(self):
        self.rc = load_module("review_check", REVIEW_CHECK)

    def _check(self, data):
        errors, warnings, _counts = self.rc.check(data)
        return errors, warnings

    def test_pending_closure_fields_valid(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "验证码有效期几分钟？", "assumption": "暂按 5 分钟",
                            "owner": "", "status": "open"}]
        errors, _ = self._check(data)
        self.assertEqual([e for e in errors if "pending" in e], [])

    def test_resolved_requires_resolution(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "q", "assumption": "a", "status": "resolved"}]
        errors, _ = self._check(data)
        self.assertTrue(any("status=resolved 须附非空 resolution" in e for e in errors))

    def test_resolved_with_resolution_passes(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "q", "assumption": "a", "owner": "产品-张三",
                            "status": "resolved", "resolution": "有效期 5 分钟"}]
        errors, _ = self._check(data)
        self.assertEqual(errors, [])

    def test_pending_unknown_key_rejected(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "q", "assumption": "a", "verdict": "ok"}]
        errors, _ = self._check(data)
        self.assertTrue(any("unknown keys ['verdict']" in e for e in errors))

    def test_resolution_without_status_warns(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "q", "assumption": "a", "resolution": "5 分钟"}]
        _, warnings = self._check(data)
        self.assertTrue(any("闭环状态不明" in w for w in warnings))

    def test_verification_suggestions_valid(self):
        data = base_review()
        data["verification_suggestions"] = [
            {"id": "V-01", "feature_id": "FP-01",
             "suggestion": "验证验证码是否可重复使用",
             "basis": "行业方法：短信验证码重用为常见漏测方向"}]
        errors, warnings, counts = self.rc.check(data)
        self.assertEqual(errors, [])
        self.assertEqual(counts["verification_suggestions"], 1)

    def test_verification_bad_pattern_and_unknown_feature(self):
        data = base_review()
        data["verification_suggestions"] = [
            {"id": "VS-1", "feature_id": "FP-01", "suggestion": "s", "basis": "b"}]
        errors, _ = self._check(data)
        self.assertTrue(any("invalid pattern" in e for e in errors))
        data["verification_suggestions"] = [
            {"id": "V-01", "feature_id": "FP-99", "suggestion": "s", "basis": "b"}]
        errors, _ = self._check(data)
        self.assertTrue(any("unknown reference FP-99" in e for e in errors))


class RenderReviewTests(unittest.TestCase):
    def setUp(self):
        self.rr = load_module("render_review", RENDER_REVIEW)

    def test_renders_closure_columns_and_v_section(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "有效期？", "assumption": "暂按 5 分钟",
                            "owner": "产品-张三", "status": "open"}]
        data["verification_suggestions"] = [
            {"id": "V-01", "feature_id": "FP-01", "suggestion": "核验验证码重用",
             "basis": "行业惯例"}]
        text = self.rr.render(data)
        self.assertIn("## 验证建议·V 层（1）", text)
        self.assertIn("V-01", text)
        self.assertIn("负责人：产品-张三", text)
        self.assertIn("状态：open", text)
        self.assertIn("验证建议 1==verification_suggestions[1]", text)

    def test_missing_owner_shows_placeholder(self):
        data = base_review()
        data["pending"] = [{"issue_id": "P-01", "feature_id": "FP-01",
                            "question": "q", "assumption": "a"}]
        text = self.rr.render(data)
        self.assertIn("负责人：待指定", text)
        self.assertIn("状态：open", text)


class ReviewBridgeClosureTests(unittest.TestCase):
    def setUp(self):
        self.rb = load_module("review_bridge", REVIEW_BRIDGE)

    def _review(self, pending_rows):
        data = base_review()
        data["pending"] = pending_rows
        return data

    def test_resolved_pending_no_longer_flags_confirmation(self):
        """闭环贯通：resolved 的 pending 不再把 AC 压成 needs_confirmation。"""
        review = self._review([{"issue_id": "P-01", "feature_id": "FP-01",
                                "question": "q", "assumption": "a",
                                "status": "resolved", "resolution": "5 分钟"}])
        skeleton, scope = self.rb.build_skeleton(review, "simple")
        self.assertEqual(scope["pending_flagged"], [])
        open_q = [q for q in skeleton["open_questions"] if q.get("issue_id") == "P-01"]
        self.assertTrue(open_q and open_q[0]["unresolved"] is False)
        self.assertEqual(open_q[0].get("resolution"), "5 分钟")

    def test_open_pending_still_flags(self):
        review = self._review([{"issue_id": "P-01", "feature_id": "FP-01",
                                "question": "q", "assumption": "a", "status": "open"}])
        skeleton, scope = self.rb.build_skeleton(review, "simple")
        self.assertEqual(scope["pending_flagged"], ["FP-01"])

    def test_verification_suggestions_passthrough(self):
        review = self._review([])
        review["verification_suggestions"] = [
            {"id": "V-01", "feature_id": "FP-01", "suggestion": "s", "basis": "b"}]
        skeleton, _ = self.rb.build_skeleton(review, "simple")
        self.assertEqual(skeleton["verification_suggestions"][0]["id"], "V-01")


# ---------------------------------------------------------------- 探索侧

def base_exploration():
    return {
        "schema_version": "1.0",
        "context": {"target_url": "https://example.invalid/app",
                    "application_version": "build-1", "environment": "test"},
        "items": [
            {"id": "EXP-1", "requirement_ids": ["REQ-1"],
             "page_url": "https://example.invalid/app/checkout",
             "role": "买家", "viewport": "1440x900", "state": "下单页",
             "action": "核对支付按钮", "risk": "high", "status": "NOT_RUN",
             "observation": "", "evidence_paths": [], "blocked_reason": "",
             "side_effect_pending": False, "attributes": ["functional"]},
        ],
    }


class MustVisitTests(unittest.TestCase):
    def setUp(self):
        self.es = load_module("exploration_state", EXPLORATION)
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.evidence = Path(self.tmp.name) / "证据.txt"
        self.evidence.write_text("测试夹具证据", encoding="utf-8")

    def _pass_row(self):
        row = copy.deepcopy(base_exploration()["items"][0])
        row.update({"status": "PASS", "observation": "实测下单页可达",
                    "evidence_paths": [str(self.evidence)]})
        return row

    def _clean_gate_inputs(self):
        """让 _gate 除 must_visit 外全部达标的输入（差分验证上限压制）。"""
        rows = [{"id": "EXP-TRAV-1", "requirement_ids": ["REQ-1"],
                 "page_url": "https://example.invalid/app/p1", "state": "s1",
                 "role": "r", "viewport": "v", "action": "遍历控件",
                 "risk": "medium", "status": "PASS", "observation": "遍历",
                 "blocked_reason": "", "side_effect_pending": False,
                 "attributes": ["functional"]}]
        executed_views = {v: ["EXP-TRAV-1"] for v in self.es.REQUIRED_VIEWS}
        executed_cells = {v: {"u1", "u2"} for v in self.es.REQUIRED_VIEWS}
        rulings = {attr: {"state": "not_applicable", "reason": "纯接口批次示例"}
                   for attr in self.es.MANDATORY_ATTRIBUTES}
        return rows, executed_views, executed_cells, rulings

    def test_no_must_visit_field_is_backward_compatible(self):
        report = self.es.summarize(base_exploration())
        self.assertEqual(report["gate"]["must_visit"]["total"], 0)

    def test_unmet_must_visit_presses_ceiling(self):
        """差分：同一份已达标的清单，加上未走查的必逛项即压回待核实。"""
        rows, executed_views, executed_cells, rulings = self._clean_gate_inputs()
        base = self.es._gate(rows, executed_views, executed_cells, rulings, {}, [], False,
                             "https://example.invalid/app", "build-1")
        self.assertEqual(base["verdict_ceiling"], "通过")
        mv = {"total": 1, "met": [],
              "unmet": [{"page_url": "https://example.invalid/app/checkout",
                         "state": None, "reason": "核心下单路径"}]}
        gated = self.es._gate(rows, executed_views, executed_cells, rulings, {}, [], False,
                              "https://example.invalid/app", "build-1", must_visit=mv)
        self.assertEqual(gated["verdict_ceiling"], "待核实")
        self.assertIn("必逛清单", gated["message"])
        self.assertEqual(gated["must_visit"]["unmet"][0]["page_url"],
                         "https://example.invalid/app/checkout")

    def test_summarize_reports_unmet_even_when_other_gaps_exist(self):
        """其他缺口存在时 message 取先因，但 gate.must_visit 仍须显式携带未走查项。"""
        data = base_exploration()
        data["must_visit"] = [{"page_url": "https://example.invalid/app/checkout",
                               "reason": "核心下单路径，防只逛边角料"}]
        report = self.es.summarize(data)
        self.assertEqual(len(report["gate"]["must_visit"]["unmet"]), 1)

    def test_pass_fail_counts_as_visited_but_not_run_does_not(self):
        data = base_exploration()
        data["items"] = [self._pass_row()]
        data["must_visit"] = [{"page_url": "https://example.invalid/app/checkout",
                               "state": "下单页", "reason": "核心下单路径"}]
        report = self.es.summarize(data)
        self.assertEqual(report["gate"]["must_visit"]["unmet"], [])
        self.assertEqual(len(report["gate"]["must_visit"]["met"]), 1)
        # NOT_RUN 不计走查
        data["items"][0]["status"] = "NOT_RUN"
        data["items"][0]["observation"] = ""
        data["items"][0]["evidence_paths"] = []
        report = self.es.summarize(data)
        self.assertEqual(len(report["gate"]["must_visit"]["unmet"]), 1)

    def test_unqualified_must_visit_needs_multiple_states(self):
        """不写 state 声明的是"该页全部核心状态"，单状态一条 PASS 不能清空整页义务。"""
        data = base_exploration()
        data["items"] = [self._pass_row()]
        data["must_visit"] = [{"page_url": "https://example.invalid/app/checkout",
                               "reason": "核心下单路径"}]
        report = self.es.summarize(data)
        self.assertEqual(len(report["gate"]["must_visit"]["unmet"]), 1)
        # 补一个不同状态的实测才达标
        second = copy.deepcopy(data["items"][0])
        second.update({"id": "EXP-2", "state": "支付确认弹窗"})
        data["items"].append(second)
        report = self.es.summarize(data)
        self.assertEqual(report["gate"]["must_visit"]["unmet"], [])

    def test_state_qualified_must_visit_needs_matching_state(self):
        data = base_exploration()
        data["items"] = [self._pass_row()]
        data["must_visit"] = [{"page_url": "https://example.invalid/app/checkout",
                               "state": "支付确认弹窗", "reason": "关键二次确认态"}]
        report = self.es.summarize(data)
        self.assertEqual(len(report["gate"]["must_visit"]["unmet"]), 1)

    def test_cross_origin_must_visit_rejected(self):
        data = base_exploration()
        data["must_visit"] = [{"page_url": "https://other.invalid/x",
                               "reason": "跨域页"}]
        with self.assertRaises(ValueError) as ctx:
            self.es.summarize(data)
        self.assertIn("同源", str(ctx.exception))

    def test_unknown_keys_rejected(self):
        data = base_exploration()
        data["must_visit"] = [{"page_url": "https://example.invalid/app/checkout",
                               "reason": "r", "priority": "high"}]
        with self.assertRaises(ValueError) as ctx:
            self.es.summarize(data)
        self.assertIn("未知字段", str(ctx.exception))


class PhaseGateMustVisitTests(unittest.TestCase):
    def setUp(self):
        self.pg = load_module("phase_gate", PHASE_GATE)

    def test_unmet_must_visit_lands_in_gaps(self):
        gate = {"verdict_ceiling": "待核实", "ready_pending": 0,
                "missing_views": [], "thin_views": [], "failed_items": [],
                "traversal_recorded": True, "mandatory_attributes": {},
                "must_visit": {"total": 1, "met": [],
                               "unmet": [{"page_url": "https://x/checkout",
                                          "state": None, "reason": "核心路径"}]}}
        result = self.pg._exploration_check_one(gate)
        self.assertTrue(any("必逛页面未走查" in g for g in result["gaps"]))

    def test_self_reported_pass_with_unmet_is_pressed_down(self):
        gate = {"verdict_ceiling": "通过", "ready_pending": 0,
                "missing_views": [], "thin_views": [], "failed_items": [],
                "traversal_recorded": True, "mandatory_attributes": {},
                "must_visit": {"total": 1, "met": [],
                               "unmet": [{"page_url": "https://x/checkout",
                                          "state": None, "reason": "核心路径"}]}}
        result = self.pg._exploration_check_one(gate)
        self.assertEqual(result["ceiling"], "待核实")
        self.assertTrue(any("必逛页面未走查" in g for g in result["gaps"]))


if __name__ == "__main__":
    unittest.main()
