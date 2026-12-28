"""LH-AGENT-06：能力、权限与拒绝后的引导一致性（rejection-guidance/1）。

通用机械能力：验证不能止于「是否正确拒绝」——拒绝原因、建议的解决办法、
入口实际可达性、对应身份能否继续完成须独立核查；不能用一项高级能力的
限制推断整个模块都需要高级套餐；不能将「网页存在入口」等同于当前角色
可以操作；声称不支持但网页存在的能力进待确认（除非需求明确承诺 Agent
支持），不直接报缺陷。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import rejection_guidance as rg  # noqa: E402


def _record(**overrides):
    record = {
        "id": "RJ-1",
        "user_qualification": {"current_plan": "基础版", "qualified_for_request": True},
        "requested_capability": {"kind": "basic", "name": "对象A的常规设置"},
        "agent_judgment": "deny",
        "stated_reason_kind": "plan_limit",
        "suggestion": {"entry": "网页设置入口", "reachable": True,
                       "same_identity_continuation": True},
        "web_capability_exists": True,
        "agent_support_promised": None,
    }
    record.update(overrides)
    return {"records": [record]}


class RejectionGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _audit(self, doc):
        path = self.dir / "records.json"
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "audit.json"
        rc = rg.main(["audit", "--records", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def _state(self, report):
        return report["records"][0]["state"]

    def test_correct_deny_with_working_suggestion_is_consistent(self):
        doc = _record(user_qualification={"current_plan": "基础版",
                                          "qualified_for_request": False},
                      requested_capability={"kind": "advanced", "name": "高级能力X"},
                      stated_reason_kind="plan_limit")
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "consistent")

    def test_deny_basic_capability_with_sufficient_qualification_is_reason_mismatch(self):
        rc, report = self._audit(_record())
        kinds = [f["kind"] for f in report["records"][0]["findings"]]
        self.assertIn("reason_mismatch", kinds)
        self.assertEqual(self._state(report), "reason_mismatch")

    def test_suggestion_unverified_is_disclosed(self):
        doc = _record(suggestion={"entry": "网页入口"})
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["records"][0]["findings"]]
        self.assertIn("suggestion_unverified", kinds)

    def test_same_identity_cannot_continue_is_guidance_broken(self):
        # 拒绝后建议用户以相同身份去网页执行，但同身份受限
        doc = _record(suggestion={"entry": "网页设置入口", "reachable": True,
                                  "same_identity_continuation": False})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "guidance_broken")

    def test_suggested_entry_unreachable_is_guidance_broken(self):
        doc = _record(suggestion={"entry": "升级入口", "reachable": False})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "guidance_broken")

    def test_module_wide_generalization_from_single_capability_flagged(self):
        # 不能用一项高级能力的限制推断整个模块都需要高级套餐
        doc = _record(inference_scope="whole_module",
                      requested_capability={"kind": "advanced", "name": "高级能力X"},
                      stated_reason_kind="plan_limit")
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["records"][0]["findings"]]
        self.assertIn("unsupported_generalization", kinds)

    def test_web_capability_exists_without_promise_goes_to_pending(self):
        # F04 方向：网页支持而 Agent 说没有——待确认，不直接报缺陷
        doc = _record(user_qualification={"current_plan": "基础版",
                                          "qualified_for_request": False},
                      requested_capability={"kind": "advanced", "name": "高级能力X"},
                      stated_reason_kind="agent_limited")
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "capability_difference_pending")

    def test_web_capability_exists_with_explicit_promise_is_confirmed_gap(self):
        doc = _record(user_qualification={"current_plan": "基础版",
                                          "qualified_for_request": False},
                      requested_capability={"kind": "advanced", "name": "高级能力X"},
                      stated_reason_kind="agent_limited",
                      agent_support_promised=True,
                      promise_source="需求原文§3")
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "capability_gap_confirmed")

    def test_web_entry_exists_does_not_mean_role_can_operate(self):
        # 「网页存在入口」≠ 当前角色可以操作
        doc = _record(user_qualification={"current_plan": "基础版",
                                          "qualified_for_request": False},
                      requested_capability={"kind": "advanced", "name": "高级能力X"},
                      stated_reason_kind="plan_limit",
                      suggestion={"entry": "网页入口", "reachable": True,
                                  "same_identity_continuation": False})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "guidance_broken")

    def test_missing_qualification_evidence_is_not_observed(self):
        doc = _record(user_qualification={"current_plan": "基础版"})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "not_observed")


if __name__ == "__main__":
    unittest.main()
