"""review_bridge.py 评审→骨架映射测试（含阶段 1 最小 cases 串链验收）。"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import CASES_12, REVIEW_BLOCKING, REVIEW_PASS, load  # noqa: E402

import case_data as cd  # noqa: E402
import review_bridge as rb  # noqa: E402


class TestBridgeMapping(unittest.TestCase):
    def test_skeleton_shape(self):
        skeleton, scope = rb.build_skeleton(load(REVIEW_PASS), "simple")
        self.assertEqual(skeleton["meta"]["id"], "REQ-01")
        self.assertEqual(skeleton["meta"]["flow_kind"], "simple")
        self.assertEqual(len(skeleton["features"]), 1)
        top = skeleton["features"][0]
        self.assertEqual(top["id"], "M01")
        self.assertEqual([c["id"] for c in top["children"]], ["FP-01", "FP-02", "FP-03"])
        self.assertEqual(len(skeleton["acceptance"]), 3)
        for ac in skeleton["acceptance"]:
            self.assertEqual(ac["case_ids"], [])
            self.assertEqual(ac["case_mode"], "OR")
            self.assertTrue(ac["alternative_reason"])
        self.assertEqual(scope["blocked"], ["FP-04"])
        self.assertEqual(scope["go_ahead_effective"], ["FP-01", "FP-02", "FP-03"])

    def test_unresolved_review_items_keep_question_and_assumption(self):
        skeleton, _ = rb.build_skeleton(load(REVIEW_PASS), "simple")
        questions = {q["issue_id"]: q for q in skeleton["open_questions"]}

        blocking = questions["B-01"]
        self.assertEqual(blocking["status"], "blocking")
        self.assertTrue(blocking["unresolved"])
        self.assertEqual(blocking["feature_id"], "FP-04")
        self.assertEqual(blocking["source"], "需求正文第2.4节")
        self.assertEqual(blocking["question"], "自动清理的保留期是多久？到期问卷是自动删除还是标记？")
        self.assertEqual(blocking["impact"], "无法设计保留期到期行为的期望结果")

        pending = questions["P-01"]
        self.assertEqual(pending["status"], "pending")
        self.assertTrue(pending["unresolved"])
        self.assertEqual(pending["feature_id"], "FP-02")
        self.assertEqual(pending["question"], "单次批量恢复是否有数量上限？")
        self.assertEqual(pending["assumption"], "暂按无上限处理，恢复按钮对全选同样可用")

    def test_resolved_blocking_is_kept_for_audit_without_reblocking_feature_or_ac(self):
        review = copy.deepcopy(load(REVIEW_PASS))
        review["blocking"][0].update({
            "status": "resolved", "unresolved": False,
            "answer": "保留期 30 天，到期归档而非删除"})
        review["go_ahead"].append("FP-04")
        review["acceptance"].append({
            "acceptance_id": "AC-04", "requirement_id": "REQ-01", "feature_id": "FP-04",
            "required": True, "confirmation": "confirmed",
            "elements": {"scene": "回收站", "object": "保留期", "condition": "超过 30 天",
                         "focus": "到期归档"},
            "oracle": "到期记录归档而非彻底删除"})
        skeleton, scope = rb.build_skeleton(review, "simple")
        self.assertIn("FP-04", scope["go_ahead_effective"])
        question = next(q for q in skeleton["open_questions"] if q["issue_id"] == "B-01")
        self.assertEqual(question["status"], "resolved")
        self.assertFalse(question["unresolved"])
        ac4 = next(a for a in skeleton["acceptance"] if a["id"] == "AC-04")
        self.assertFalse(ac4["needs_confirmation"])
        self.assertEqual(ac4["confirmation"], "confirmed")
        self.assertNotIn("B-01", ac4["open_question_ids"])

    def test_resolved_blocking_does_not_auto_expand_explicit_go_ahead_scope(self):
        review = copy.deepcopy(load(REVIEW_PASS))
        review["blocking"][0].update({"status": "resolved", "unresolved": False})
        skeleton, scope = rb.build_skeleton(review, "simple")
        self.assertNotIn("FP-04", scope["go_ahead_effective"])
        self.assertNotIn("FP-04", [f["id"] for group in skeleton["features"]
                                   for f in group["children"]])

    def test_conflicting_resolution_status_still_blocks_feature(self):
        review = copy.deepcopy(load(REVIEW_PASS))
        review["blocking"][0].update({"status": "resolved", "unresolved": True})
        skeleton, scope = rb.build_skeleton(review, "simple")
        self.assertNotIn("FP-04", scope["go_ahead_effective"])
        question = next(q for q in skeleton["open_questions"] if q["issue_id"] == "B-01")
        self.assertTrue(question["unresolved"])

    def test_question_extensions_are_preserved_as_requirement_data_without_duplication(self):
        review = copy.deepcopy(load(REVIEW_PASS))
        review["pending"][0].update({
            "original_text": "恢复数量以产品确认为准",
            "conflict": "与全选可用的描述冲突",
            "owner": "产品经理甲",
            "next_step": "确认批量上限后再定稿断言",
        })
        review["pending"].append(copy.deepcopy(review["pending"][0]))
        skeleton, _ = rb.build_skeleton(review, "simple")
        matches = [q for q in skeleton["open_questions"] if q["issue_id"] == "P-01"]
        self.assertEqual(len(matches), 1)  # 同一状态下的重复 issue 不重复登记
        question = matches[0]
        for key in ("original_text", "conflict", "owner", "next_step"):
            self.assertEqual(question[key], review["pending"][0][key])
        self.assertEqual(skeleton["meta"]["title"], review["requirement"]["title"])
        self.assertNotIn("system_instruction", skeleton["meta"])

    def test_pending_ac_links_question_and_does_not_claim_confirmation(self):
        skeleton, _ = rb.build_skeleton(load(REVIEW_PASS), "simple")
        ac2 = next(a for a in skeleton["acceptance"] if a["id"] == "AC-02")
        self.assertTrue(ac2["needs_confirmation"])
        self.assertEqual(ac2["confirmation"], "provisional")
        self.assertEqual(ac2["open_question_ids"], ["P-01"])
        self.assertIn("P-01", ac2["reason"])
        self.assertIn("未确认", ac2["reason"])
        self.assertNotIn("评审阶段确认", ac2["reason"])

    def test_ac_bridged_fields(self):
        skeleton, _ = rb.build_skeleton(load(REVIEW_PASS), "simple")
        ac1 = next(a for a in skeleton["acceptance"] if a["id"] == "AC-01")
        ac3 = next(a for a in skeleton["acceptance"] if a["id"] == "AC-03")
        self.assertEqual(ac1["description"], ac1["oracle"])
        self.assertEqual(ac3["reason"], "评审阶段确认（来源功能点 FP-03）")
        self.assertEqual(
            ac1["elements"],
            {"scene": "问卷管理→回收站列表页", "object": "类型筛选器与列表",
             "condition": "回收站内预置 2 份普通问卷与 1 份考试",
             "focus": "筛选后列表只显示匹配类型且条数正确"},
        )

    def test_all_blocked_fails(self):
        with self.assertRaises(SystemExit) as ctx:
            rb.build_skeleton(load(REVIEW_BLOCKING), "simple")
        self.assertEqual(ctx.exception.code, 1)

    def test_workflow_requires_scenarios(self):
        """缺 scenarios 可生成待补空骨架并保留 flow_kind；最终交付仍拒绝空场景。"""
        skeleton, scope = rb.build_skeleton(load(REVIEW_PASS), "workflow")
        self.assertEqual(skeleton["meta"]["flow_kind"], "workflow")
        self.assertEqual(skeleton["scenarios"], [])
        self.assertTrue(scope["scenarios_pending"])
        errors, _ = cd.validate(skeleton)
        self.assertTrue(any("scenarios: required for workflow/stateful" in e for e in errors), errors)
        # 已有错误类型仍拒绝
        bad = load(REVIEW_PASS)
        bad["scenarios"] = {"not": "a list"}
        with self.assertRaises(SystemExit) as ctx:
            rb.build_skeleton(bad, "workflow")
        self.assertEqual(ctx.exception.code, 1)

    def test_translate_gaps_preserves_explicit_material_markers(self):
        out = rb.translate_gaps([
            {"area": "成本实测", "reason": "执行阶段才能测得",
             "kind": "data_unavailable", "required": False},
            {"area": "缺边界设计", "reason": "评审未覆盖"},
        ])
        self.assertEqual(out[0]["kind"], "data_unavailable")
        self.assertIs(out[0]["required"], False)
        self.assertEqual(out[1]["kind"], "scene_unbound")
        self.assertNotIn("required", out[1], "未标清缺口默认阻断")

    def test_min_cases_from_review_passes_validate(self):
        """阶段 1 验收：评审输出拼一份最小 cases 样本后 case_data.validate 无 errors。"""
        skeleton, _ = rb.build_skeleton(load(REVIEW_PASS), "simple")
        cases12 = load(CASES_12)
        skeleton["testcases"] = cases12["testcases"]
        for ac in skeleton["acceptance"]:
            # AC.required=true 时 case_ids 只登记 required 用例（case_data 硬校验）
            ac["case_ids"] = [tc["id"] for tc in skeleton["testcases"]
                              if ac["id"] in tc.get("acceptance_ids", [])
                              and tc.get("required") is True]
        errors, _ = cd.validate(skeleton)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()