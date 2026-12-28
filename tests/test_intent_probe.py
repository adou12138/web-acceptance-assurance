"""LH-AGENT-01：自然意图与提示词诱导检查（intent-probe/1）。

通用机械能力：对 Agent 查询/生成/配置/解释类任务，区分自然意图、明确要求、
等价改写、连续追问、复合意图五类探针输入；自然意图优先执行，明确要求只作对照。
不含任何具体业务词——字段名、对象名由调用方按需求提供。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import intent_probe as ip  # noqa: E402


def _spec():
    return {
        "task": "核对对象列表返回字段",
        "risk_basis": "必返字段取自需求原文，业务对象为订单管理",
        "probes": [
            {"id": "P1", "input_type": "natural_intent",
             "prompt": "帮我看一下对象列表",
             "required_fields": ["refund_entry"], "isolated_session": True},
            {"id": "P2", "input_type": "explicit_request",
             "prompt": "列出对象列表，必须包含 refund_entry 字段",
             "required_fields": ["refund_entry"], "control_for": "P1"},
        ],
    }


class IntentProbePlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _plan(self, spec):
        path = self.dir / "spec.json"
        path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "plan.json"
        rc = ip.main(["plan", "--spec", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def test_plan_orders_natural_intent_first_and_marks_control(self):
        rc, plan = self._plan(_spec())
        self.assertEqual(rc, 0)
        by_id = {p["id"]: p for p in plan["probes"]}
        self.assertEqual(by_id["P1"]["execution_order"], 0)
        self.assertEqual(by_id["P2"]["execution_order"], 1)
        self.assertEqual(by_id["P2"]["role"], "control")

    def test_explicit_without_control_target_is_usage_error(self):
        spec = _spec()
        del spec["probes"][1]["control_for"]
        rc, _ = self._plan(spec)
        self.assertEqual(rc, 2)

    def test_explicit_only_spec_rejected_as_reverse_substitution(self):
        spec = _spec()
        spec["probes"] = [spec["probes"][1]]
        rc, _ = self._plan(spec)
        self.assertEqual(rc, 2)

    def test_missing_risk_basis_is_disclosed_not_blocking(self):
        spec = _spec()
        del spec["risk_basis"]
        rc, plan = self._plan(spec)
        self.assertEqual(rc, 0)
        self.assertTrue(any("basis_missing" in w for w in plan["warnings"]))

    def test_natural_probe_in_shared_session_flags_pollution_risk(self):
        spec = _spec()
        spec["probes"][0]["isolated_session"] = False
        _, plan = self._plan(spec)
        warnings = " ".join(plan["warnings"])
        self.assertIn("session_pollution_risk", warnings)


class IntentProbeCompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.spec_path = self.dir / "spec.json"
        self.spec_path.write_text(json.dumps(_spec(), ensure_ascii=False), encoding="utf-8")
        plan_path = self.dir / "plan.json"
        ip.main(["plan", "--spec", str(self.spec_path), "--out", str(plan_path)])

    def _compare(self, results):
        path = self.dir / "results.json"
        path.write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "compare.json"
        rc = ip.main(["compare", "--spec", str(self.spec_path),
                      "--results", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def test_natural_missing_field_with_complete_control_is_retained(self):
        # AC02：明确要求对照通过，不改变自然意图差异结论
        rc, report = self._compare({"results": [
            {"probe_id": "P1", "observed_fields": ["name"],
             "missing_required_fields": ["refund_entry"], "reply_ref": "evidence/r1.md"},
            {"probe_id": "P2", "observed_fields": ["name", "refund_entry"],
             "missing_required_fields": [], "reply_ref": "evidence/r2.md"},
        ]})
        self.assertEqual(rc, 0)
        pair = next(p for p in report["pairs"] if p["natural_id"] == "P1")
        self.assertEqual(pair["state"], "retained_difference")
        self.assertEqual(pair["control_state"], "consistent")
        self.assertEqual(report["counts"]["retained_difference"], 1)
        self.assertFalse(report["anti_substitution"]["reverse_substitution_detected"])

    def test_control_only_results_do_not_pass_natural_probe(self):
        # 明确要求不得反向替代自然意图：自然探针无结果时保持未观察
        rc, report = self._compare({"results": [
            {"probe_id": "P2", "observed_fields": ["name", "refund_entry"],
             "missing_required_fields": []},
        ]})
        self.assertEqual(rc, 0)
        pair = report["pairs"][0]
        self.assertEqual(pair["state"], "not_observed")
        self.assertTrue(report["anti_substitution"]["reverse_substitution_detected"])

    def test_both_missing_same_field_is_consistent(self):
        rc, report = self._compare({"results": [
            {"probe_id": "P1", "observed_fields": ["name"],
             "missing_required_fields": ["refund_entry"]},
            {"probe_id": "P2", "observed_fields": ["name"],
             "missing_required_fields": ["refund_entry"]},
        ]})
        pair = report["pairs"][0]
        self.assertEqual(pair["state"], "consistent")

    def test_equivalent_rephrase_compares_against_same_required_fields(self):
        spec = _spec()
        spec["probes"].append({"id": "P3", "input_type": "equivalent_rephrase",
                               "prompt": "把对象列表换个说法再查一遍",
                               "required_fields": ["refund_entry"], "control_for": "P1"})
        self.spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        path = self.dir / "results2.json"
        path.write_text(json.dumps({"results": [
            {"probe_id": "P3", "observed_fields": ["name"],
             "missing_required_fields": ["refund_entry"]},
        ]}, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "compare2.json"
        ip.main(["compare", "--spec", str(self.spec_path),
                 "--results", str(path), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        pair = next(p for p in report["pairs"] if p["probe_id"] == "P3")
        self.assertEqual(pair["state"], "missing_required_field")

    def test_follow_up_context_inheritance_break_is_retained(self):
        spec = _spec()
        spec["probes"].append({"id": "P4", "input_type": "follow_up",
                               "prompt": "那刚才这些对象的条件限制呢",
                               "required_fields": [], "follows": "P1"})
        self.spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        path = self.dir / "results3.json"
        path.write_text(json.dumps({"results": [
            {"probe_id": "P4", "observed_fields": [], "missing_required_fields": [],
             "context_inheritance": False},
        ]}, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "compare3.json"
        ip.main(["compare", "--spec", str(self.spec_path),
                 "--results", str(path), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        pair = next(p for p in report["pairs"] if p["probe_id"] == "P4")
        self.assertEqual(pair["state"], "context_inheritance_broken")

    def test_composite_dropped_condition_is_flagged(self):
        spec = _spec()
        spec["probes"].append({"id": "P5", "input_type": "composite",
                               "prompt": "查对象 A 的数量和对象 B 的数量",
                               "required_fields": [],
                               "conditions": ["count_a", "count_b"]})
        self.spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        path = self.dir / "results4.json"
        path.write_text(json.dumps({"results": [
            {"probe_id": "P5", "observed_fields": [], "missing_required_fields": [],
             "observed_conditions": ["count_a"]},
        ]}, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "compare4.json"
        ip.main(["compare", "--spec", str(self.spec_path),
                 "--results", str(path), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        pair = next(p for p in report["pairs"] if p["probe_id"] == "P5")
        self.assertEqual(pair["state"], "condition_not_honored")
        self.assertIn("count_b", pair["dropped_conditions"])

    def test_unknown_probe_id_is_usage_error(self):
        rc, _ = self._compare({"results": [{"probe_id": "NOPE"}]})
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
