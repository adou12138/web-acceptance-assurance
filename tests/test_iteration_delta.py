"""迭代增量口径（S2）与循环产物边界（S3）专项测试。

验收基准：
- 新增执行只数 status∈{PASS,FAIL} 且执行签名（case_id, surf_id, adv_id）未在历史
  出现的 FINISH（无 ADV 关联按 case×surf 兜底判重放）；BLOCKED 与重放不计；
- 证据 sha256 复用只披露、不排除：确定性证据不会把重跑误判成零增量；
- 计划外 surf_id 计入增量并标记 unregistered_expansion（与 attack_coverage 同口径）；
- 计划外 adv_id 计入增量并披露 unknown_adv_ids（堵现造 ADV 号维持增量）；
- 循环产物扫描覆盖顶层与嵌套判定字段，且包含 accepted。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import iteration_delta as delta


def begin(attempt_id, case_id, action, seq):
    return {"kind": "BEGIN", "attempt_id": attempt_id, "case_id": case_id,
            "intended_action": action, "seq": seq}


def finish(attempt_id, case_id, status, seq, surf_id="SURF-01",
           evidence=("a" * 64,), oracle_source="deterministic", channel=None,
           method=None, adv_id=None, actual_inputs=None):
    event = {"kind": "FINISH", "attempt_id": attempt_id, "case_id": case_id,
             "status": status, "seq": seq, "surf_id": surf_id,
             "oracle_source": oracle_source,
             "evidence": [{"path": f"/e/{attempt_id}.png", "sha256": digest}
                          for digest in evidence]}
    if channel:
        event["oracle_channel"] = channel
    if method:
        event["method"] = method
    if adv_id:
        event["adv_id"] = adv_id
    if actual_inputs is not None:
        event["actual_inputs"] = actual_inputs
    return event


class RoundDeltaTests(unittest.TestCase):
    def test_only_new_pass_fail_counted(self):
        events = [
            begin("A1", "TC-1", "点保存", 1),
            finish("A1", "TC-1", "PASS", 2),
            begin("A2", "TC-2", "点导出", 3),
            finish("A2", "TC-2", "BLOCKED", 4, evidence=()),
            begin("A3", "TC-3", "点审批", 5),
            finish("A3", "TC-3", "FAIL", 6),
            # 同 case × 同 surf × 同动作的重放：签名重复，不计入增量
            begin("A4", "TC-3", "点审批", 7),
            finish("A4", "TC-3", "FAIL", 8, evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 2)
        self.assertEqual(result["new_attempt_ids"], ["A1", "A3"])
        self.assertEqual(result["blocked_not_counted"], 1)
        self.assertEqual(result["replay_not_counted"], 1)

    def test_non_executed_prior_status_does_not_replay_later_pass(self):
        for prior_status in ("BLOCKED", "SKIPPED"):
            with self.subTest(prior_status=prior_status):
                events = [
                    begin("A1", "TC-1", "首次尝试", 1),
                    finish("A1", "TC-1", prior_status, 2, evidence=()),
                    begin("A2", "TC-1", "条件解除后执行", 3),
                    finish("A2", "TC-1", "PASS", 4, evidence=("b" * 64,)),
                ]
                result = delta.round_delta(events, since_seq=2)
                self.assertEqual(result["new_executions"], 1)
                self.assertEqual(result["new_attempt_ids"], ["A2"])
                self.assertEqual(result["replay_not_counted"], 0)

    def test_pass_then_pass_remains_replay_after_watermark(self):
        events = [
            begin("A1", "TC-1", "首次执行", 1),
            finish("A1", "TC-1", "PASS", 2),
            begin("A2", "TC-1", "再次执行", 3),
            finish("A2", "TC-1", "PASS", 4, evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events, since_seq=2)
        self.assertEqual(result["new_executions"], 0)
        self.assertEqual(result["replay_not_counted"], 1)

    def test_non_executed_prior_evidence_and_inputs_do_not_affect_disclosure(self):
        inputs_a = [{"field": "name", "value": "A"}]
        inputs_b = [{"field": "name", "value": "B"}]
        events = [
            begin("A1", "TC-1", "阻塞尝试", 1),
            finish("A1", "TC-1", "BLOCKED", 2,
                   evidence=("a" * 64,), actual_inputs=inputs_b),
            begin("A2", "TC-1", "恢复后执行", 3),
            finish("A2", "TC-1", "PASS", 4,
                   evidence=("a" * 64,), actual_inputs=inputs_a),
            begin("A3", "TC-1", "换输入重打", 5),
            finish("A3", "TC-1", "PASS", 6,
                   evidence=("c" * 64,), actual_inputs=inputs_b),
        ]
        result = delta.round_delta(events, since_seq=2)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["evidence_reused"], 0)
        self.assertEqual(result["input_variant_retries"], 1)
        self.assertEqual(result["input_variant_attempt_ids"], ["A3"])

    def test_action_rewording_does_not_add_increment(self):
        """intended_action 是自由文本：换措辞不能把同一 case×surf 包装成新执行。"""
        events = [
            begin("A1", "TC-1", "点保存", 1), finish("A1", "TC-1", "PASS", 2),
            begin("A2", "TC-1", "点击保存按钮", 3),
            finish("A2", "TC-1", "PASS", 4, evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["replay_not_counted"], 1)

    def test_coverage_expansion_disclosed(self):
        events = [begin("A1", "TC-1", "点保存", 1),
                  finish("A1", "TC-1", "PASS", 2, method="boundary"),
                  begin("A2", "TC-2", "点导出", 3),
                  finish("A2", "TC-2", "PASS", 4, surf_id="SURF-02",
                        method="fault_injection")]
        result = delta.round_delta(events)
        self.assertEqual(result["new_case_ids"], ["TC-1", "TC-2"])
        self.assertEqual(result["new_surf_ids"], ["SURF-01", "SURF-02"])
        self.assertEqual(result["method_counts"],
                         {"boundary": 1, "fault_injection": 1})

    def test_since_seq_watermark(self):
        events = [begin("A1", "TC-1", "点保存", 1), finish("A1", "TC-1", "PASS", 2),
                  begin("A2", "TC-2", "点导出", 3), finish("A2", "TC-2", "PASS", 4)]
        result = delta.round_delta(events, since_seq=2)
        self.assertEqual(result["new_attempt_ids"], ["A2"])
        self.assertEqual(result["through_seq"], 4)

    def test_evidence_reuse_is_disclosure_only(self):
        """证据哈希复用不排除新签名：否则确定性证据会让增量永远为 0。"""
        events = [
            begin("A1", "TC-1", "点保存", 1),
            finish("A1", "TC-1", "PASS", 2, evidence=("a" * 64,)),
            begin("A2", "TC-9", "点导出", 3),
            finish("A2", "TC-9", "PASS", 4, surf_id="SURF-09",
                   evidence=("a" * 64,)),
        ]
        result = delta.round_delta(events, since_seq=2)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["evidence_reused"], 1)

    def test_unregistered_expansion_counted_and_flagged(self):
        events = [begin("A1", "TC-1", "点导出", 1),
                  finish("A1", "TC-1", "PASS", 2, surf_id="SURF-99")]
        result = delta.round_delta(events, plan_surfaces={"SURF-01"})
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["unregistered_expansion"], ["A1"])

    def test_same_face_different_adv_is_new_execution(self):
        """签名含 adv_id：同一 case×surf 换一个 ADV 义务（上界→回收方向）是新执行，
        不再被误判重放——误判会让 increment_zero 提前触发、少打深度。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "PASS", 2, adv_id="ADV-01"),
            begin("A2", "TC-1", "打回收方向", 3),
            finish("A2", "TC-1", "FAIL", 4, adv_id="ADV-02",
                   evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 2)
        self.assertEqual(result["new_attempt_ids"], ["A1", "A2"])
        self.assertEqual(result["replay_not_counted"], 0)

    def test_same_adv_rerun_is_replay(self):
        """同一 ADV 义务重跑：签名重复，不计入增量（截图哈希不同也不豁免）。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "PASS", 2, adv_id="ADV-01"),
            begin("A2", "TC-1", "再打一次", 3),
            finish("A2", "TC-1", "PASS", 4, adv_id="ADV-01",
                   evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["replay_not_counted"], 1)

    def test_no_adv_after_adv_run_is_replay(self):
        """同面曾用 ADV 打过，再补一条无 adv_id 的执行不构成新签名——
        堵「摘掉 adv_id 重跑」把重放包装成新增的绕过。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "PASS", 2, adv_id="ADV-01"),
            begin("A2", "TC-1", "换个说法再跑", 3),
            finish("A2", "TC-1", "PASS", 4, evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["replay_not_counted"], 1)

    def test_unknown_adv_disclosed_against_plan(self):
        """adv_id 不在 plan obligations 里：照常计入增量（计划外计为产出），
        但必须出声——堵「现造 ADV 号维持增量、让 increment_zero 永不触发」。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "PASS", 2, adv_id="ADV-01"),
            begin("A2", "TC-2", "现造义务", 3),
            finish("A2", "TC-2", "PASS", 4, adv_id="ADV-GHOST",
                   evidence=("b" * 64,)),
            begin("A3", "TC-3", "无 ADV 执行", 5),
            finish("A3", "TC-3", "PASS", 6, evidence=("c" * 64,)),
        ]
        result = delta.round_delta(events, plan_adv_ids={"ADV-01"})
        self.assertEqual(result["new_executions"], 3)
        self.assertEqual(result["unknown_adv_ids"], ["ADV-GHOST"])

    def test_plan_adv_ids(self):
        plan = {"obligations": [{"id": "ADV-01"}, {"surface_ref": "无 ID"}]}
        self.assertEqual(delta.plan_adv_ids(plan), {"ADV-01"})
        self.assertIsNone(delta.plan_adv_ids({}))
        with self.assertRaises(ValueError):
            delta.plan_adv_ids({"obligations": "ADV-01"})

    def test_independent_oracle_disclosed_only(self):
        events = [
            begin("A1", "TC-1", "点导出", 1),
            finish("A1", "TC-1", "PASS", 2, oracle_source="independent",
                   channel="数据库只读查询"),
            begin("A2", "TC-2", "点审批", 3),
            finish("A2", "TC-2", "PASS", 4, oracle_source="independent"),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 2)
        # 缺通道的 independent 只披露不计入独立口径
        self.assertEqual(result["oracle_attempt_ids"], ["A1"])

    def test_plan_surface_ids(self):
        plan = {"surfaces": [{"id": "SURF-01"}, {"entry": "无 ID"}]}
        self.assertEqual(delta.plan_surface_ids(plan), {"SURF-01"})
        self.assertIsNone(delta.plan_surface_ids({}))
        with self.assertRaises(ValueError):
            delta.plan_surface_ids({"surfaces": "SURF-01"})


class InputVariantTests(unittest.TestCase):
    """第二阶段：输入变体重打披露——不计增量、不进停机，只让探索变体可见。"""

    INPUTS_A = [{"field": "name", "value": "A" * 21}]
    INPUTS_B = [{"field": "name", "value": "A" * 22}]

    def test_same_signature_new_inputs_is_disclosed_variant_not_increment(self):
        """同签名换新输入重打：仍按重放处理（增量键不变），但必须披露变体。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "FAIL", 2, adv_id="ADV-01",
                   actual_inputs=self.INPUTS_A),
            begin("A2", "TC-1", "换 22 字符再打", 3),
            finish("A2", "TC-1", "FAIL", 4, adv_id="ADV-01",
                   evidence=("b" * 64,), actual_inputs=self.INPUTS_B),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["replay_not_counted"], 1)
        self.assertEqual(result["input_variant_retries"], 1)
        self.assertEqual(result["input_variant_attempt_ids"], ["A2"])

    def test_same_signature_same_inputs_rerun_not_variant(self):
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "FAIL", 2, adv_id="ADV-01",
                   actual_inputs=self.INPUTS_A),
            begin("A2", "TC-1", "原样重跑", 3),
            finish("A2", "TC-1", "FAIL", 4, adv_id="ADV-01",
                   evidence=("b" * 64,), actual_inputs=self.INPUTS_A),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["replay_not_counted"], 1)
        self.assertEqual(result["input_variant_retries"], 0)

    def test_first_execution_with_inputs_not_variant(self):
        events = [begin("A1", "TC-1", "打上界", 1),
                  finish("A1", "TC-1", "PASS", 2, adv_id="ADV-01",
                         actual_inputs=self.INPUTS_A)]
        result = delta.round_delta(events)
        self.assertEqual(result["new_executions"], 1)
        self.assertEqual(result["input_variant_retries"], 0)

    def test_replay_without_inputs_not_variant(self):
        """无 actual_inputs 的重放无法判定输入是否变化：不披露变体。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "PASS", 2, adv_id="ADV-01"),
            begin("A2", "TC-1", "再跑", 3),
            finish("A2", "TC-1", "PASS", 4, adv_id="ADV-01",
                   evidence=("b" * 64,)),
        ]
        result = delta.round_delta(events)
        self.assertEqual(result["replay_not_counted"], 1)
        self.assertEqual(result["input_variant_retries"], 0)

    def test_prior_variant_attempt_not_recounted_after_watermark(self):
        """水位线之前的变体重打属于历史：下一轮不再重复披露。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "FAIL", 2, adv_id="ADV-01",
                   actual_inputs=self.INPUTS_A),
            begin("A2", "TC-1", "换 22 字符再打", 3),
            finish("A2", "TC-1", "FAIL", 4, adv_id="ADV-01",
                   evidence=("b" * 64,), actual_inputs=self.INPUTS_B),
        ]
        result = delta.round_delta(events, since_seq=4)
        self.assertEqual(result["new_executions"], 0)
        self.assertEqual(result["input_variant_retries"], 0)

    def test_variant_retries_do_not_feed_increment(self):
        """纯变体重打的轮次新增执行数为 0：increment_zero 语义不变（不新增停机）。"""
        events = [
            begin("A1", "TC-1", "打上界", 1),
            finish("A1", "TC-1", "FAIL", 2, adv_id="ADV-01",
                   actual_inputs=self.INPUTS_A),
            begin("A2", "TC-1", "换 22 字符再打", 3),
            finish("A2", "TC-1", "FAIL", 4, adv_id="ADV-01",
                   evidence=("b" * 64,), actual_inputs=self.INPUTS_B),
        ]
        result = delta.round_delta(events, since_seq=2)
        self.assertEqual(result["new_executions"], 0)
        self.assertEqual(result["input_variant_retries"], 1)

    def test_input_digest_stable_and_none_for_empty(self):
        self.assertEqual(delta.input_digest(self.INPUTS_A),
                         delta.input_digest([{"value": "A" * 21, "field": "name"}]))
        self.assertIsNone(delta.input_digest(None))
        self.assertIsNone(delta.input_digest([]))
        self.assertIsNone(delta.input_digest("name=A21"))


class LoopProductScanTests(unittest.TestCase):
    def test_flags_top_level_and_nested_judgement_fields(self):
        products = [
            {"id": "C1", "observation": "候选", "verdict": "PASS"},
            {"id": "C2", "observation": "候选", "accepted": True},
            {"id": "C3", "observation": {"severity": "major"}},
            {"id": "C4", "observation": "候选", "iteration_id": "ITER-001"},
        ]
        violations = delta.scan_loop_products(products)
        keys = {item.get("key") for item in violations}
        self.assertIn("verdict", keys)
        self.assertIn("accepted", keys)
        self.assertIn("observation.severity", keys)
        self.assertEqual({item["id"] for item in violations}, {"C1", "C2", "C3"})

    def test_clean_products_pass(self):
        products = [{"id": "C1", "phenomenon": "保存后无提示",
                     "evidence_paths": ["/e/a.png"], "iteration_id": "ITER-001",
                     # 嵌套 status 是可观测事实（HTTP 500），不是裁决字段
                     "observed": {"network": [{"url": "/save", "status": 500}]}}]
        self.assertEqual(delta.scan_loop_products(products), [])

    def test_nested_accepted_flagged(self):
        products = [{"id": "C1", "observed": {"lead": {"accepted": True}}}]
        violations = delta.scan_loop_products(products)
        self.assertEqual([item["key"] for item in violations], ["observed.lead.accepted"])


if __name__ == "__main__":
    unittest.main()
