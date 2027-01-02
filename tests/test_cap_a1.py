# -*- coding: utf-8 -*-
"""LH-CAPABILITY-01 A1：关系到反证（纯合成样本、离线、无知识库）。"""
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


def _by_kind(out, kind):
    return [x for x in out.get("candidate_invariants", []) if x.get("kind") == kind]


class FalsifiableInvariantTests(unittest.TestCase):
    def test_two_industries_and_unrelated_object_counterexample(self):
        # 行业一：电商订单（同对象变更 + 不同入口）
        retail = bk.discover_relations({
            "data_changes": [{
                "object": "订单", "field": "收货地址", "before": "旧地址", "after": "新地址",
                "entry": "订单详情", "condition": "已支付订单修改地址", "role": "买家",
                "source_refs": ["local:retail-1"],
            }],
            "product_knowledge": [{
                "object": "订单", "action": "查询", "condition": "已支付订单", "role": "买家",
                "related_entries": ["订单列表", "订单详情"],
                "checkable_result": "同一订单的金额与状态在各入口一致显示",
                "source_refs": ["local:retail-2"],
            }],
            "requirement": [{
                "object": "订单", "action": "修改", "entry": "订单详情",
                "condition": "已支付订单", "role": "买家",
                "checkable_result": "修改后详情与列表都显示新地址",
                "source_refs": ["local:retail-3"],
            }],
        })
        self.assertGreaterEqual(retail["candidate_invariant_count"], 3)
        change = _by_kind(retail, "change_consistency")
        self.assertEqual(len(change), 1)
        self.assertEqual(change[0]["object"], "订单")
        self.assertEqual(change[0]["scope"], {"condition": "已支付订单修改地址", "role": "买家"})
        self.assertEqual(change[0]["sources"], ["data_changes"])
        self.assertIn("新地址", change[0]["candidate_invariant"])
        self.assertIn("订单详情", change[0]["minimal_refuting_action"])
        self.assertTrue(change[0]["missing_evidence"])
        self.assertEqual(change[0]["impact_direction"]["to"], "订单详情")
        self.assertEqual(change[0]["impact_direction"]["direction"], "same_object_change→readback")
        cross = _by_kind(retail, "cross_entry_consistency")
        self.assertEqual(len(cross), 1)
        self.assertEqual(set(cross[0]["entries"]), {"订单列表", "订单详情"})
        self.assertIn("只切换读取入口", cross[0]["minimal_contrast"]["changes_one_factor"])
        self.assertEqual(cross[0]["impact_direction"]["direction"], "cross_entry_consistency")
        src_claim = _by_kind(retail, "source_invariant")
        self.assertTrue(any("修改后详情与列表都显示新地址" in x["candidate_invariant"] for x in src_claim))
        # 无关对象（天气挂件）没有显式声明/变更/多入口联系，不得硬造候选
        self.assertFalse(any("天气挂件" in json.dumps(x, ensure_ascii=False)
                             for x in retail["candidate_invariants"]))

        # 行业二：医疗预约（相邻对象联系 + 观察状态）
        health = bk.discover_relations({
            "observed_states": [{
                "object": "预约号", "state": "已取消", "entry": "预约详情",
                "condition": "就诊前取消", "role": "患者", "source_refs": ["local:health-1"],
            }],
            "product_knowledge": [{
                "object": "预约号", "action": "取消", "entry": "预约详情",
                "condition": "就诊前取消", "role": "患者",
                "adjacent_object": "医生排班号源",
                "expected": "取消预约号后相邻医生排班号源释放同一时段，不得重复占用",
                "source_refs": ["local:health-2"],
                "counterexamples": [{"condition": "就诊开始后取消", "expected": "号源不释放"}],
            }],
        })
        self.assertEqual(health["candidate_invariant_count"], 2)
        adj = _by_kind(health, "adjacent_object")
        self.assertEqual(len(adj), 1)
        self.assertEqual(adj[0]["object"], "预约号")
        self.assertIn("医生排班号源", adj[0]["candidate_invariant"])
        self.assertEqual(adj[0]["impact_direction"]["from"], "预约号")
        self.assertEqual(adj[0]["impact_direction"]["to"], "医生排班号源")
        self.assertEqual(adj[0]["impact_direction"]["direction"], "adjacent_object_link")
        self.assertIn("就诊开始后取消", adj[0]["minimal_refuting_action"])
        state = _by_kind(health, "observed_state")
        self.assertEqual(len(state), 1)
        self.assertEqual(state[0]["scope"], {"condition": "就诊前取消", "role": "患者"})
        self.assertEqual(state[0]["impact_direction"]["direction"], "state→entry_visibility")

    def test_unrelated_object_alone_emits_nothing(self):
        out = bk.discover_relations({
            "requirement": [{"object": "天气挂件", "action": "展示", "entry": "首页"}],
            "page_entries": [{"object": "天气挂件", "entry": "首页"}],
            "product_knowledge": [{"object": "天气挂件", "action": "展示"}],
            "change": "天气挂件颜色修改",
        })
        self.assertEqual(out["candidate_invariants"], [])
        self.assertEqual(out["candidate_invariant_count"], 0)

    def test_conflicts_parallel_and_no_cross_role_or_condition_stitching(self):
        out = bk.discover_relations({
            "product_knowledge": [
                {"object": "报销单", "action": "审批", "entry": "审批详情",
                 "condition": "金额≤500", "role": "主管",
                 "claim": "仅显示本人负责的审批记录", "source_refs": ["local:fin-1"]},
                {"object": "报销单", "action": "审批", "entry": "审批详情",
                 "condition": "金额≤500", "role": "主管",
                 "claim": "显示全部审批记录", "source_refs": ["local:fin-2"]},
                {"object": "报销单", "action": "审批", "entry": "审批详情",
                 "condition": "金额≤500", "role": "财务",
                 "claim": "仅显示本人负责的审批记录", "source_refs": ["local:fin-3"]},
                {"object": "报销单", "action": "审批", "entry": "批量审批页",
                 "condition": "金额>500", "role": "主管",
                 "claim": "仅显示本人负责的审批记录", "source_refs": ["local:fin-4"]},
            ],
        })
        invs = out["candidate_invariants"]
        self.assertEqual(len(invs), 4)
        # 同对象/动作/入口/显式范围的两条互斥声明并列保留，不覆盖、不合并
        same = [x for x in invs if x["scope"] == {"condition": "金额≤500", "role": "主管"}
                and x["entry"] == "审批详情"]
        self.assertEqual(len(same), 2)
        self.assertTrue(all(x["conflict"] for x in same))
        self.assertEqual(set(same[0]["conflicts_with"]), {same[1]["id"]})
        self.assertEqual(set(same[1]["conflicts_with"]), {same[0]["id"]})
        self.assertEqual(same[0]["conflict_group"], same[1]["conflict_group"])
        self.assertEqual({x["candidate_invariant"] for x in same},
                         {"仅显示本人负责的审批记录", "显示全部审批记录"})
        # 不跨角色或条件拼接：不同角色/条件的同文案不进入同一冲突组，也不合并成跨入口候选
        finance = next(x for x in invs if x["scope"]["role"] == "财务")
        other_cond = next(x for x in invs if x["scope"]["condition"] == "金额>500")
        self.assertEqual(finance["conflicts_with"], [])
        self.assertFalse(finance["conflict"])
        self.assertEqual(other_cond["conflicts_with"], [])
        self.assertEqual(_by_kind(out, "cross_entry_consistency"), [])
        for x in invs:
            self.assertEqual(x["status"], "candidate")
            self.assertEqual(x["applicability"], "to_confirm")
            self.assertFalse(x["verified_dependency"])
            self.assertIn("scope", x)

    def test_hypothesis_only_not_treated_as_evidence_and_missing_items(self):
        out = bk.discover_relations({
            "product_knowledge": [{
                "object": "发票", "action": "红冲", "entry": "发票详情",
                "hypothesis": "红冲后原发票状态可能未同步",
            }],
        })
        invs = _by_kind(out, "source_invariant")
        self.assertEqual(len(invs), 1)
        self.assertEqual(invs[0]["basis_type"], "hypothesis_only")
        miss = "\n".join(invs[0]["missing_evidence"])
        self.assertIn("仅有待验证假设", miss)
        self.assertIn("显式适用角色", miss)
        self.assertIn("显式触发条件", miss)
        self.assertIn("来源引用", miss)
        self.assertFalse(invs[0]["verified_dependency"])

    def test_cli_invariants_and_existing_relations_path_work_without_kb(self):
        facts = {
            "data_changes": [{
                "object": "课程班次", "field": "上课时间", "before": "周一",
                "after": "周二", "entry": "课表页", "condition": "开课前调课", "role": "教务",
                "source_refs": ["local:edu-1"],
            }],
        }
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "facts.json"
            fp.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bk.main(["invariants", "--input", str(fp)])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["schema"], "business-invariants/1")
            self.assertEqual(payload["count"], 1)
            inv = payload["candidate_invariants"][0]
            for key in ("object", "condition", "sources", "candidate_invariant",
                        "minimal_contrast", "missing_evidence", "impact_direction"):
                self.assertIn(key, inv)
            # --object 过滤：无关对象不返回
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = bk.main(["invariants", "--input", str(fp), "--object", "无关对象"])
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(buf2.getvalue())["count"], 0)
            # 现有 relations / disabled KB 路径都带同一候选字段
            rel = bk.discover_relations(facts)
            self.assertEqual(rel["candidate_invariant_count"], 1)
            buf_rel = io.StringIO()
            with contextlib.redirect_stdout(buf_rel):
                rc_rel = bk.main(["relations", "--input", str(fp)])
            self.assertEqual(rc_rel, 0)
            rel_payload = json.loads(buf_rel.getvalue())
            self.assertEqual(rel_payload["candidate_invariant_count"], 1)
            self.assertEqual(rel_payload["candidate_invariants"][0]["kind"], "change_consistency")
            disabled = bk.discover_from_related("课程班次", optional=True, disabled=True, facts=facts)
            self.assertEqual(disabled["candidate_invariant_count"], 1)
            self.assertEqual(disabled["candidate_invariants"][0]["object"], "课程班次")
            # 旧调用无显式联系时不输出空泛多项且不破坏旧行键
            legacy = bk.discover_relations({"product_knowledge": [{"object": "旧接口对象", "action": "复制"}]})
            self.assertEqual(legacy["candidate_invariants"], [])
            row = legacy["relations"][0]
            for key in ("counterexamples", "normal_controls", "knowledge_signals"):
                self.assertNotIn(key, row)

    def test_kb_enriched_conflicts_stay_parallel_and_unverified(self):
        env = {
            "status": "ok", "dataset_id": "ds-syn", "generation": "g1",
            "items": [
                {"id": "kb-a", "kind": "invariant", "object": "退款单", "action": "审核",
                 "entry": "退款详情", "claim": "退款审核通过后原支付渠道自动退回",
                 "basis_type": "explicit_raw", "source_refs": ["local:kb-a"],
                 "relation_type": "conflicts_with", "scope": {"role": "客服", "platform": "PC"}},
                {"id": "kb-b", "kind": "invariant", "object": "退款单", "action": "审核",
                 "entry": "退款详情", "claim": "退款审核通过后需财务二次放款",
                 "basis_type": "explicit_raw", "source_refs": ["local:kb-b"],
                 "relation_type": "conflicts_with", "scope": {"role": "客服", "platform": "PC"}},
            ],
        }
        out = bk.discover_from_related("退款单", related_envelope=env)
        invs = out["candidate_invariants"]
        self.assertEqual(len(invs), 2)
        self.assertTrue(all(x["conflict"] and len(x["conflicts_with"]) == 1 for x in invs))
        self.assertEqual(invs[0]["scope"].get("role"), "客服")
        self.assertEqual(invs[0]["scope"].get("platform"), "PC")
        self.assertTrue(all(x["verified_dependency"] is False and x["applicability"] == "to_confirm" for x in invs))
        self.assertNotEqual(invs[0]["candidate_invariant"], invs[1]["candidate_invariant"])


if __name__ == "__main__":
    unittest.main()
