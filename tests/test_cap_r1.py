# -*- coding: utf-8 -*-
"""LH-CAPABILITY-01 R1：逐项约束多元素区间/集合的最小反例规划（纯合成样本、离线）。"""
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


def _item_constraint_candidates(out):
    return [x for x in out.get("candidate_invariants", []) if x.get("kind") == "item_constraint"]


class ItemConstraintCounterexampleTests(unittest.TestCase):
    def test_two_business_samples_and_minimal_later_violation(self):
        # 样本一：住宿订单改期，约束作用于多晚入住区间（range），后一晚违反
        hotel = bk.discover_relations({
            "requirement": [{
                "object": "住宿订单", "action": "改期", "entry": "订单详情",
                "condition": "待入住订单改期", "role": "下单人",
                "item_constraint": {
                    "kind": "range",
                    "constraint": "目标入住区间每一晚可售间数不少于 1",
                    "elements": [
                        {"id": "2027-01-15", "satisfies": True},
                        {"id": "2027-01-16", "satisfies": True},
                        {"id": "2027-01-17", "satisfies": False},
                    ],
                    "supports_change": True,
                    "verify_aspects": ["拒绝改期", "原入住占用与订单金额不变"],
                },
                "source_refs": ["local:hotel-1"],
            }],
        })
        hotel_cands = _item_constraint_candidates(hotel)
        self.assertEqual(len(hotel_cands), 1)
        inv = hotel_cands[0]
        self.assertEqual(inv["object"], "住宿订单")
        self.assertEqual(inv["scope"], {"condition": "待入住订单改期", "role": "下单人"})
        self.assertEqual(inv["status"], "candidate")
        self.assertEqual(inv["applicability"], "to_confirm")
        self.assertFalse(inv["verified_dependency"])
        self.assertIn("目标入住区间每一晚可售间数不少于 1", inv["candidate_invariant"])
        self.assertEqual(inv["item_constraint"]["scope_kind"], "range")
        self.assertTrue(inv["item_constraint"]["supports_change"])
        counter = inv["minimal_counterexample"]
        self.assertEqual(counter["size"], 2)  # 两个关键证据锚点
        self.assertEqual(counter["original_size"], 3)  # 原连续区间大小
        scope = counter["execution_scope"]
        self.assertEqual(scope["kind"], "range")
        self.assertTrue(scope["continuous"])
        self.assertEqual(scope["original_size"], 3)
        self.assertEqual(scope["elements"], ["2027-01-15", "2027-01-16", "2027-01-17"])
        self.assertEqual(scope["intermediate"], ["2027-01-16"])
        self.assertEqual(scope["first_index"], 0)
        self.assertEqual(scope["later_index"], 2)
        self.assertEqual(inv["item_constraint"]["execution_scope"], scope)
        self.assertEqual(counter["first"], {"element": "2027-01-15", "index": 0, "satisfies": True})
        self.assertEqual(counter["later"], {"element": "2027-01-17", "index": 2, "satisfies": False})
        self.assertFalse(counter["all_satisfy"])
        self.assertFalse(counter["first_fails"])
        self.assertEqual(counter["verify_aspects"], ["拒绝改期", "原入住占用与订单金额不变"])
        action = inv["minimal_refuting_action"]
        self.assertIn("首项「2027-01-15」满足", action)
        self.assertIn("后项「2027-01-17」违反", action)
        self.assertNotIn("仅含 2 项", action)  # 连续区间不能缩成首尾两项
        self.assertIn("连续区间原范围全部 3 项", action)
        self.assertIn("包含中间项「2027-01-16」", action)
        self.assertIn("不得只抽首尾两项", action)
        self.assertIn("拒绝改期", action)
        self.assertIn("不得用全部项满足或首项违反替代", action)
        self.assertIn("2027-01-16", action)  # 执行范围包含中间项，保留原范围大小
        self.assertIn("原连续区间全部 3 项", inv["minimal_contrast"]["changes_one_factor"])
        contrast = inv["minimal_contrast"]
        self.assertEqual(contrast["action"], action)
        self.assertIn("首项保持满足", contrast["changes_one_factor"])
        self.assertIn("不全部满足也不让首项先违反", contrast["changes_one_factor"])
        self.assertIn("拒绝", contrast["expected_if_holds"])
        self.assertIn("原状态", contrast["refute_if"])
        self.assertEqual(inv["impact_direction"]["direction"],
                         "per_item_constraint→reject_and_preserve")
        self.assertTrue(any("拒绝" in x for x in inv["missing_evidence"]))
        self.assertTrue(any("原状态" in x for x in inv["missing_evidence"]))

        # 样本二：购物车批量改数量，约束作用于多商品条目（set），未预置状态时构造两项反例
        cart = bk.discover_relations({
            "product_knowledge": [{
                "object": "购物车", "action": "批量修改数量", "entry": "购物车页",
                "condition": "会员批量改数量", "role": "买家",
                "item_constraint": {
                    "kind": "set",
                    "constraint": "每个商品条目的数量不得超过该商品库存",
                    "elements": ["商品甲", "商品乙", "商品丙"],
                    "change_action": "批量修改数量",
                },
                "source_refs": ["local:cart-1"],
            }],
        })
        cart_cands = _item_constraint_candidates(cart)
        self.assertEqual(len(cart_cands), 1)
        cinv = cart_cands[0]
        self.assertEqual(cinv["object"], "购物车")
        self.assertEqual(cinv["item_constraint"]["scope_kind"], "set")
        cc = cinv["minimal_counterexample"]
        self.assertEqual(cc["size"], 2)
        self.assertEqual(cc["first"], {"element": "商品甲", "index": 0, "satisfies": True})
        self.assertEqual(cc["later"], {"element": "商品乙", "index": 1, "satisfies": False})
        self.assertFalse(cc["all_satisfy"])
        self.assertFalse(cc["first_fails"])
        aspects = "\n".join(cc["verify_aspects"])
        for token in ("拒绝", "原状态", "关联对象", "汇总影响"):
            self.assertIn(token, aspects)
        self.assertIn("首项「商品甲」满足", cinv["minimal_refuting_action"])
        self.assertIn("后项「商品乙」违反", cinv["minimal_refuting_action"])
        self.assertIn("拒绝", cinv["minimal_refuting_action"])
        self.assertIn("原状态", cinv["minimal_refuting_action"])
        self.assertIn("关联对象", cinv["minimal_refuting_action"])
        self.assertIn("汇总影响", cinv["minimal_refuting_action"])
        self.assertIn("不得用全部项满足或首项违反替代", cinv["minimal_refuting_action"])
        self.assertIn("每个商品条目的数量不得超过该商品库存", cinv["candidate_invariant"])
        self.assertEqual(cinv["impact_direction"]["direction"],
                         "per_item_constraint→reject_and_preserve")

    def test_unrelated_and_non_minimal_inputs_emit_no_counterexample(self):
        # 无关对象无显式约束
        unrelated = bk.discover_relations({
            "requirement": [{"object": "天气挂件", "action": "展示", "entry": "首页",
                             "condition": "首页加载", "role": "访客"}],
        })
        self.assertEqual(unrelated["candidate_invariants"], [])

        # 以下都不能冒充“首项满足、后项违反”的最小反例
        def one(name, item_constraint):
            return {"requirement": [{
                "object": name, "action": "调整", "entry": "详情页",
                "condition": "显式条件", "role": "操作员",
                "item_constraint": item_constraint,
                "source_refs": ["local:neg-" + name],
            }]}

        cases = [
            one("无变更能力", {
                "constraint": "每项不超过上限", "elements": ["甲", "乙"]}),
            one("全满足", {
                "constraint": "每项不超过上限", "supports_change": True,
                "elements": [{"id": "甲", "satisfies": True}, {"id": "乙", "satisfies": True}]}),
            one("首项失败", {
                "constraint": "每项不超过上限", "supports_change": True,
                "elements": [{"id": "甲", "satisfies": False}, {"id": "乙", "satisfies": True}]}),
            one("后无违反", {
                "constraint": "每项不超过上限", "supports_change": True,
                "elements": [{"id": "甲", "satisfies": True}, {"id": "乙", "satisfies": True},
                             {"id": "丙", "satisfies": True}]}),
            one("单元素", {
                "constraint": "每项不超过上限", "supports_change": True,
                "elements": [{"id": "甲", "satisfies": True}]}),
            one("缺约束文本", {
                "constraint": "", "supports_change": True, "elements": ["甲", "乙"]}),
        ]
        for facts in cases:
            out = bk.discover_relations(facts)
            self.assertEqual(_item_constraint_candidates(out), [],
                             msg=json.dumps(facts, ensure_ascii=False))

    def test_real_entries_cli_relations_and_disabled_kb(self):
        facts = {
            "requirement": [{
                "object": "住宿订单", "action": "改期", "entry": "订单详情",
                "condition": "待入住订单改期", "role": "下单人",
                "item_constraint": {
                    "kind": "range",
                    "constraint": "目标入住区间每一晚可售间数不少于 1",
                    "elements": [
                        {"id": "2027-02-01", "satisfies": True},
                        {"id": "2027-02-02", "satisfies": False},
                    ],
                    "supports_change": True,
                },
                "source_refs": ["local:hotel-cli"],
            }],
        }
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
            self.assertEqual(inv["kind"], "item_constraint")
            self.assertEqual(inv["minimal_counterexample"]["size"], 2)
            self.assertEqual(inv["minimal_counterexample"]["first"]["satisfies"], True)
            self.assertEqual(inv["minimal_counterexample"]["later"]["satisfies"], False)

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = bk.main(["invariants", "--input", str(fp), "--object", "无关对象"])
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(buf2.getvalue())["count"], 0)

            buf_rel = io.StringIO()
            with contextlib.redirect_stdout(buf_rel):
                rc_rel = bk.main(["relations", "--input", str(fp)])
            self.assertEqual(rc_rel, 0)
            rel_payload = json.loads(buf_rel.getvalue())
            self.assertEqual(rel_payload["candidate_invariant_count"], 1)
            self.assertEqual(rel_payload["candidate_invariants"][0]["kind"], "item_constraint")

            disabled = bk.discover_from_related("住宿订单", optional=True, disabled=True, facts=facts)
            self.assertEqual(disabled["candidate_invariant_count"], 1)
            self.assertEqual(disabled["candidate_invariants"][0]["kind"], "item_constraint")
            self.assertEqual(disabled["candidate_invariants"][0]["minimal_counterexample"]["later"],
                             {"element": "2027-02-02", "index": 1, "satisfies": False})


if __name__ == "__main__":
    unittest.main()
