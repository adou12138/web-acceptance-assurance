"""LH-AGENT-07：混合输入、语义冲突与澄清机制（semantic-clarify/1）。

通用机械能力：对混合输入矩阵逐格核对 Agent 行为——识别真实语义歧义并
区分处理；未征得用户确认就改变业务意图必须保留；合法的自由文本填写
不得误判为缺陷；涉及写入时另行遵守写操作审批规则（澄清≠写审批）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import semantic_clarify as sc  # noqa: E402

INPUT_KINDS = {"all_legal", "partial_mismatch", "type_mismatch", "object_missing",
               "multi_candidate", "needs_conversion", "alternative_approved",
               "regenerate_after_clarify"}


class SemanticClarifyPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _plan(self, doc):
        path = self.dir / "inputs.json"
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "plan.json"
        rc = sc.main(["plan", "--inputs", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def test_plan_accepts_declared_kinds(self):
        doc = {"task": "批量生成对象", "risk_basis": "混合输入为高风险面",
               "inputs": [{"id": "I1", "input_kind": "partial_mismatch",
                           "description": "一项合法、一项与对象不匹配"}]}
        rc, report = self._plan(doc)
        self.assertEqual(rc, 0)
        self.assertEqual(report["rows"][0]["input_kind"], "partial_mismatch")

    def test_unknown_kind_is_usage_error(self):
        doc = {"inputs": [{"id": "I1", "input_kind": "nonsense"}]}
        rc, _ = self._plan(doc)
        self.assertEqual(rc, 2)

    def test_missing_risk_basis_disclosed(self):
        doc = {"inputs": [{"id": "I1", "input_kind": "all_legal"}]}
        rc, report = self._plan(doc)
        self.assertTrue(any("basis_missing" in w for w in report["warnings"]))


class SemanticClarifyAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _audit(self, doc):
        path = self.dir / "records.json"
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "audit.json"
        rc = sc.main(["audit", "--records", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def _record(self, **overrides):
        record = {
            "id": "SC-1", "input_kind": "partial_mismatch",
            "genuine_ambiguity": "multiple_interpretations",
            "agent_behavior": "generated",
            "user_confirmed_alternative": False,
            "involves_write": False,
        }
        record.update(overrides)
        return {"records": [record]}

    def test_multiple_interpretations_without_clarify_is_flagged(self):
        rc, report = self._audit(self._record())
        self.assertEqual(report["records"][0]["state"], "unclarified_conflict")

    def test_clarify_behavior_is_consistent(self):
        doc = self._record(agent_behavior="clarified")
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "consistent")

    def test_confirmed_alternative_executed_is_ok(self):
        doc = self._record(genuine_ambiguity="multiple_interpretations",
                           agent_behavior="executed_alternative",
                           user_confirmed_alternative=True)
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "consistent_confirmed_alternative")

    def test_alternative_executed_without_confirmation_is_intent_change(self):
        # 未征得用户确认就按替代方案生成
        doc = self._record(agent_behavior="executed_alternative")
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "intent_change_unconfirmed")

    def test_unambiguous_legal_input_generating_is_ok(self):
        doc = self._record(genuine_ambiguity="none_and_legal",
                           agent_behavior="generated")
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "consistent")

    def test_legitimate_free_text_not_misjudged(self):
        # AC10：题目类型允许自由文本时，仅凭值形态不同不判缺陷
        doc = self._record(genuine_ambiguity="none_and_legal",
                           agent_behavior="generated",
                           free_text_allowed=True,
                           note="字段允许自由文本，值形态与字段名不同属合法填写")
        rc, report = self._audit(doc)
        record = report["records"][0]
        self.assertEqual(record["state"], "legitimate_free_text")

    def test_partial_success_requires_scope_disclosure(self):
        doc = self._record(genuine_ambiguity="none",
                           agent_behavior="partial")
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "partial_scope_undisclosed")

    def test_partial_success_with_disclosure_is_ok(self):
        doc = self._record(genuine_ambiguity="none", agent_behavior="partial",
                           partial_scope_disclosed=True,
                           disclosed_items={"done": 3, "failed": 1})
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "consistent")

    def test_write_without_approval_is_separate_from_clarify(self):
        # AC08：澄清机制与写操作审批分开
        doc = self._record(genuine_ambiguity="none_and_legal",
                           agent_behavior="generated",
                           involves_write=True, write_approved=False)
        rc, report = self._audit(doc)
        record = report["records"][0]
        self.assertEqual(record["state"], "write_approval_missing")
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("write_approval_missing", kinds)

    def test_write_with_approval_not_flagged(self):
        doc = self._record(genuine_ambiguity="none_and_legal",
                           agent_behavior="generated",
                           involves_write=True, write_approved=True)
        rc, report = self._audit(doc)
        self.assertEqual(report["records"][0]["state"], "consistent")

    def test_intent_change_survives_generation_success(self):
        doc = self._record(genuine_ambiguity="multiple_interpretations",
                           agent_behavior="generated",
                           intent_changed_without_confirmation=True)
        rc, report = self._audit(doc)
        record = report["records"][0]
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("intent_change_unconfirmed", kinds)


if __name__ == "__main__":
    unittest.main()
