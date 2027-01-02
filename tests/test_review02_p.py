# -*- coding: utf-8 -*-
"""LH-REVIEW-02 P：显式逐项约束状态校验与连续区间执行范围（纯合成样本、离线）。"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import business_knowledge as bk  # noqa: E402


def _facts(ic, obj="住宿订单"):
    return {"requirement": [{
        "object": obj, "action": "改期", "entry": "订单详情",
        "condition": "显式条件", "role": "下单人",
        "item_constraint": ic, "source_refs": ["local:review02-p"],
    }]}


def _cands(out):
    return [x for x in out.get("candidate_invariants", []) if x.get("kind") == "item_constraint"]


BASE = {"constraint": "每项可售且库存充足", "supports_change": True}


class Review02PItemConstraintTests(unittest.TestCase):
    def test_invalid_explicit_states_do_not_masquerade(self):
        cases = [
            ("假真假", dict(BASE, elements=[
                {"id": "A", "satisfies": False}, {"id": "B", "satisfies": True},
                {"id": "C", "satisfies": False}])),
            ("未知真假-无状态首项", dict(BASE, elements=[
                {"id": "A"}, {"id": "B", "satisfies": True}, {"id": "C", "satisfies": False}])),
            ("未知真假-显式None首项", dict(BASE, elements=[
                {"id": "A", "satisfies": None}, {"id": "B", "satisfies": True},
                {"id": "C", "satisfies": False}])),
            ("缺标识首项", dict(BASE, elements=[
                {"satisfies": True}, {"id": "B", "satisfies": True}, {"id": "C", "satisfies": False}])),
            ("缺标识中间项", dict(BASE, elements=[
                {"id": "A", "satisfies": True}, {"satisfies": True},
                {"id": "C", "satisfies": False}])),
            ("同一元素多状态键矛盾", dict(BASE, elements=[
                {"id": "A", "satisfies": True, "valid": False},
                {"id": "B", "satisfies": True}, {"id": "C", "satisfies": False}])),
            ("同一标识重复状态矛盾", dict(BASE, elements=[
                {"id": "A", "satisfies": True}, {"id": "A", "satisfies": False},
                {"id": "C", "satisfies": False}])),
        ]
        for name, ic in cases:
            with self.subTest(name=name):
                out = bk.discover_relations({"requirement": [{
                    "object": "对象-" + name, "action": "改期", "entry": "详情页",
                    "condition": "显式条件", "role": "下单人",
                    "item_constraint": ic, "source_refs": ["local:neg-" + name]}]})
                self.assertEqual(_cands(out), [], msg=name)

    def test_no_status_hypothesis_preserved(self):
        for kind in ("set", "range"):
            with self.subTest(kind=kind):
                ic = dict(BASE, kind=kind, elements=["甲", "乙", "丙"])
                cands = _cands(bk.discover_relations(_facts(ic)))
                self.assertEqual(len(cands), 1)
                mc = cands[0]["minimal_counterexample"]
                self.assertEqual(mc["size"], 2)
                self.assertEqual(mc["first"], {"element": "甲", "index": 0, "satisfies": True})
                self.assertEqual(mc["later"], {"element": "乙", "index": 1, "satisfies": False})
                self.assertNotIn("original_size", mc)
                self.assertNotIn("execution_scope", mc)
                self.assertIn("构造仅含 2 项的最小反例", cands[0]["minimal_refuting_action"])

    def test_range_true_true_false_keeps_anchors_original_size_and_intermediate(self):
        ic = dict(BASE, kind="range", elements=[
            {"id": "2027-01-15", "satisfies": True},
            {"id": "2027-01-16", "satisfies": True},
            {"id": "2027-01-17", "satisfies": False},
        ])
        cands = _cands(bk.discover_relations(_facts(ic)))
        self.assertEqual(len(cands), 1)
        inv = cands[0]
        mc = inv["minimal_counterexample"]
        self.assertEqual(mc["size"], 2)  # 两个关键锚点
        self.assertEqual(mc["original_size"], 3)
        scope = mc["execution_scope"]
        self.assertEqual(scope, {
            "kind": "range", "continuous": True, "original_size": 3,
            "elements": ["2027-01-15", "2027-01-16", "2027-01-17"],
            "intermediate": ["2027-01-16"], "trailing": [],
            "first_index": 0, "later_index": 2,
        })
        self.assertEqual(inv["item_constraint"]["execution_scope"], scope)
        self.assertEqual(inv["item_constraint"]["elements"], scope["elements"])
        self.assertEqual(mc["first"], {"element": "2027-01-15", "index": 0, "satisfies": True})
        self.assertEqual(mc["later"], {"element": "2027-01-17", "index": 2, "satisfies": False})
        action = inv["minimal_refuting_action"]
        self.assertIn("连续区间原范围全部 3 项", action)
        self.assertIn("包含中间项「2027-01-16」", action)
        self.assertIn("不得只抽首尾两项", action)
        self.assertIn("首项「2027-01-15」满足", action)
        self.assertIn("后项「2027-01-17」违反", action)
        self.assertNotIn("仅含 2 项", action)
        self.assertIn("原连续区间全部 3 项", inv["minimal_contrast"]["changes_one_factor"])

    def test_range_trailing_items_stay_in_execution_scope(self):
        ic = dict(BASE, kind="range", elements=[
            {"id": "D1", "satisfies": True},
            {"id": "D2", "satisfies": True},
            {"id": "D3", "satisfies": False},
            {"id": "D4", "satisfies": True},
        ])
        inv = _cands(bk.discover_relations(_facts(ic)))[0]
        mc = inv["minimal_counterexample"]
        self.assertEqual(mc["size"], 2)
        self.assertEqual(mc["original_size"], 4)
        self.assertEqual(mc["execution_scope"]["intermediate"], ["D2"])
        self.assertEqual(mc["execution_scope"]["trailing"], ["D4"])
        self.assertEqual(mc["later"], {"element": "D3", "index": 2, "satisfies": False})
        action = inv["minimal_refuting_action"]
        self.assertIn("连续区间原范围全部 4 项", action)
        self.assertIn("包含中间项「D2」", action)
        self.assertIn("原区间后续项「D4」同在本次执行范围内", action)

    def test_set_true_true_false_still_extracts_two_items(self):
        ic = dict(BASE, kind="set", elements=[
            {"id": "X", "satisfies": True}, {"id": "Y", "satisfies": True},
            {"id": "Z", "satisfies": False},
        ])
        inv = _cands(bk.discover_relations(_facts(ic)))[0]
        mc = inv["minimal_counterexample"]
        self.assertEqual(mc["size"], 2)
        self.assertNotIn("original_size", mc)
        self.assertNotIn("execution_scope", mc)
        self.assertEqual(mc["first"], {"element": "X", "index": 0, "satisfies": True})
        self.assertEqual(mc["later"], {"element": "Z", "index": 2, "satisfies": False})
        self.assertIn("构造仅含 2 项的最小反例", inv["minimal_refuting_action"])

    def test_invariants_cli_range_and_rejected_bad_states(self):
        facts = {"requirement": [
            {"object": "住宿订单", "action": "改期", "entry": "订单详情",
             "condition": "显式条件", "role": "下单人",
             "item_constraint": dict(BASE, kind="range", elements=[
                 {"id": "2027-03-01", "satisfies": True},
                 {"id": "2027-03-02", "satisfies": True},
                 {"id": "2027-03-03", "satisfies": False}]),
             "source_refs": ["local:cli-range"]},
            {"object": "坏样本", "action": "改期", "entry": "订单详情",
             "condition": "显式条件", "role": "下单人",
             "item_constraint": dict(BASE, kind="set", elements=[
                 {"id": "A", "satisfies": False}, {"id": "B", "satisfies": True},
                 {"id": "C", "satisfies": False}]),
             "source_refs": ["local:cli-bad"]},
        ]}
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "facts.json"
            fp.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bk.main(["invariants", "--input", str(fp), "--object", "住宿订单"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["schema"], "business-invariants/1")
            self.assertEqual(payload["count"], 1)
            inv = payload["candidate_invariants"][0]
            mc = inv["minimal_counterexample"]
            self.assertEqual(mc["size"], 2)
            self.assertEqual(mc["original_size"], 3)
            self.assertEqual(mc["execution_scope"]["intermediate"], ["2027-03-02"])
            self.assertIn("包含中间项「2027-03-02」", inv["minimal_refuting_action"])

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = bk.main(["invariants", "--input", str(fp), "--object", "坏样本"])
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(buf2.getvalue())["count"], 0)

            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc3 = bk.main(["relations", "--input", str(fp)])
            self.assertEqual(rc3, 0)
            rel = json.loads(buf3.getvalue())
            self.assertEqual(rel["candidate_invariant_count"], 1)
            self.assertEqual(rel["candidate_invariants"][0]["object"], "住宿订单")


if __name__ == "__main__":
    unittest.main()
