"""历史需求 1037937 回归回放（E5-03 特别检查；合成模拟夹具，不是原始历史资料）。

任务书 E5-03 对 1037937 提出五项特别检查：
1. 原 30 条正式任务不能被错误算成已完成；
2. 原 7 条探索任务不得丢失；
3. 原 17 条观察必须存在明确复核去向；
4. 原始资料缺少授权时不能越权；
5. 隔离模拟授权完整后，具备条件的任务不得无理由全部阻塞。

原始历史资料与执行台账不在本仓库内（见根目录复盘 CSV 的外部路径引用），本文件用明确
标注为合成的 30/7/17 数量夹具验证上述机制，不引用、不改写原始历史资料，也不得作为
独立盲测或真实历史回放的检出证明。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import closed_loop as cl  # noqa: E402
import task_pool as tp  # noqa: E402

POLICY_FULL = {"environment": "test", "role": "编辑者", "readonly": True, "writes_allowed": True,
               "writes": [{"object": "问卷备注", "action": "保存备注", "recoverable": True,
                           "recovery": "回收站恢复原备注"}],
               "approvals": []}
GATE_OK = {"passed": True, "ref": "phase_gate:round-1"}


def _formal_case(index):
    return {"id": f"F-{index:02d}", "title": f"正式任务 {index}", "object": "问卷名称",
            "entry": "列表页", "operation": "核对列表页与详情页名称一致",
            "expected": "列表页与详情页名称一致", "precondition": "已登录问卷编辑者账号",
            "action": "核对列表页与详情页名称一致", "requires_write": False,
            "environment": "test", "role": "编辑者", "side_effect_pending": False,
            "priority": "high" if index % 5 == 0 else "normal"}


def _explore_item(index):
    return {"id": f"E-{index:02d}", "action": f"探索方向 {index}：核对备注在复制后的持久化",
            "object": "问卷备注", "risk": "medium", "status": "pending"}


class History1037937ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.evidence = self.dir / "obs.json"
        self.evidence.write_text('{"synthetic": true}', encoding="utf-8")

    def _pool(self, authorizations=None):
        formal = {"testcases": [_formal_case(i) for i in range(1, 31)]}
        exploration = {"ready": [f"E-{i:02d}" for i in range(1, 8)],
                       "items": [_explore_item(i) for i in range(1, 8)]}
        return tp.build_task_pool(formal, exploration, None,
                                  authorizations if authorizations is not None else POLICY_FULL)

    def test_30_formal_tasks_are_not_counted_as_done_before_execution(self):
        pool = self._pool()
        summary = tp.summarize_pool(pool, ready_limit=100)
        self.assertEqual(summary["total"], 37)
        self.assertEqual(summary["dispositions"].get("done", 0), 0)
        formal = [t for t in pool["tasks"] if t["source"] == "formal"]
        self.assertEqual(len(formal), 30)
        self.assertTrue(all(t["status"] == "pending" for t in formal))
        audit = tp.audit_tasks(pool["tasks"])
        self.assertNotIn("done_requeued", {p["kind"] for p in audit["problems"]})
        progress = tp.evaluate_batch_progress([{"task_id": "F-01"}], {})
        self.assertFalse(progress["batch_complete"])
        self.assertFalse(any(row.get("status") in ("PASS", "FAIL") for row in progress["completed"]))

    def test_7_exploration_tasks_are_not_lost(self):
        pool = self._pool()
        explore = [t for t in pool["tasks"] if t["source"] == "exploration"]
        self.assertEqual(sorted(t["id"] for t in explore), [f"E-{i:02d}" for i in range(1, 8)])
        self.assertTrue(all(t["disposition"] == "ready" for t in explore))
        self.assertEqual(len(tp.summarize_pool(pool, ready_limit=100)["ready_ids"]), 37)

    def test_17_observations_all_have_review_destinations(self):
        state = cl.new_state("1037937 合成回放：观察去向", {"environment": "test", "role": "编辑者"})
        for i in range(1, 18):
            cl.add_observation(state, {
                "id": f"OBS-{i:02d}", "object": "问卷备注", "entry": "列表页",
                "phenomenon": f"合成观察 {i}：尚未确定是否与需求冲突",
                "evidence": [str(self.evidence)], "anomaly": i % 3 == 0})
            cl.propose_candidate(state, {
                "id": f"C-{i:02d}", "observation_id": f"OBS-{i:02d}",
                "action": f"复核合成观察 {i}", "expected": "明确去向且不悬空",
                "disposition": "not_applicable" if i % 2 else "deferred",
                "triage": {"decision": "stop", "reason": f"合成回放：观察 {i} 已有明确复核结论"},
                "requires_write": False})
        observations = state["observations"]
        self.assertEqual(len(observations), 17)
        self.assertTrue(all(obs["candidate_ids"] for obs in observations))
        audit = cl.audit_chain(state)
        self.assertTrue(audit["ok"], audit["problems"])

    def test_missing_authorization_never_escalates_privileges(self):
        state = cl.new_state("1037937 合成回放：缺少授权", {"environment": "test", "role": "编辑者"})
        cl.add_observation(state, {"id": "OBS-A", "object": "问卷备注", "entry": "编辑页",
                                   "phenomenon": "保存备注后的持久化待核对",
                                   "evidence": [str(self.evidence)]})
        cl.propose_candidate(state, {"id": "C-A", "observation_id": "OBS-A",
                                     "action": "保存备注", "expected": "重新进入后备注仍保留",
                                     "disposition": "ready", "requires_write": True, "recoverable": True,
                                     "side_effect_pending": False,
                                     "case_id": "TC-1037937-A", "precondition_satisfied": True,
                                     "precondition_evidence": [str(self.evidence)],
                                     "triage": {"decision": "continue", "reason": "合成回放：需要写入核对"}})
        no_auth = cl.register_task(state, "C-A", {}, GATE_OK)
        self.assertNotEqual(no_auth["authorization"]["decision"], "allowed")
        self.assertFalse(no_auth["executable"])
        self.assertNotIn(tp.classify_permit(no_auth)["state"], ("authorized", "executable"))
        with self.assertRaises(ValueError):
            cl.bind_attempt(state, no_auth["id"], self.dir / "ledger", "ATT-NONE")
        state2 = cl.new_state("1037937 合成回放：禁止写入", {"environment": "test", "role": "编辑者"})
        cl.add_observation(state2, {"id": "OBS-B", "object": "问卷备注", "entry": "编辑页",
                                    "phenomenon": "禁止写入条件下的保存尝试",
                                    "evidence": [str(self.evidence)]})
        cl.propose_candidate(state2, {"id": "C-B", "observation_id": "OBS-B",
                                      "action": "保存备注", "expected": "不得越权保存",
                                      "disposition": "ready", "requires_write": True, "recoverable": True,
                                      "side_effect_pending": False,
                                     "case_id": "TC-1037937-B", "precondition_satisfied": True,
                                      "precondition_evidence": [str(self.evidence)],
                                      "triage": {"decision": "continue", "reason": "合成回放：核对禁止条件"}})
        denied = cl.register_task(state2, "C-B", dict(POLICY_FULL, writes_allowed=False), GATE_OK)
        self.assertEqual(denied["authorization"]["decision"], "denied")
        self.assertFalse(denied["executable"])
        self.assertEqual(tp.classify_permit(denied)["state"], "denied")
        self.assertTrue(cl.audit_chain(state2)["ok"])

    def test_complete_simulated_authorization_does_not_block_all_eligible_tasks(self):
        state = cl.new_state("1037937 合成回放：完整授权", {"environment": "test", "role": "编辑者"})
        cl.add_observation(state, {"id": "OBS-RO", "object": "问卷名称", "entry": "列表页",
                                   "phenomenon": "列表页名称与详情页是否一致待核对",
                                   "evidence": [str(self.evidence)]})
        cl.propose_candidate(state, {"id": "C-RO", "observation_id": "OBS-RO",
                                     "action": "核对列表页名称", "expected": "列表页与详情页名称一致",
                                     "disposition": "ready", "requires_write": False,
                                     "side_effect_pending": False,
                                     "case_id": "TC-1037937-RO", "precondition_satisfied": True,
                                     "precondition_evidence": [str(self.evidence)],
                                     "triage": {"decision": "continue", "reason": "合成回放：只读核对"}})
        readonly = cl.register_task(state, "C-RO", POLICY_FULL, GATE_OK)
        self.assertTrue(readonly["executable"], readonly["blocked_reason"])
        self.assertEqual(readonly["authorization"]["decision"], "allowed")
        self.assertEqual(tp.classify_permit(readonly)["state"], "executable")
        cl.add_observation(state, {"id": "OBS-W", "object": "问卷备注", "entry": "编辑页",
                                   "phenomenon": "保存后备注是否持久化待核对",
                                   "evidence": [str(self.evidence)]})
        cl.propose_candidate(state, {"id": "C-W", "observation_id": "OBS-W",
                                     "action": "保存备注", "expected": "重新进入后备注仍保留",
                                     "disposition": "ready", "requires_write": True, "recoverable": True,
                                     "side_effect_pending": False,
                                     "case_id": "TC-1037937-W", "precondition_satisfied": True,
                                     "precondition_evidence": [str(self.evidence)],
                                     "triage": {"decision": "continue", "reason": "合成回放：可恢复写入"}})
        write_task = cl.register_task(state, "C-W", POLICY_FULL, GATE_OK)
        self.assertTrue(write_task["executable"], write_task["blocked_reason"])
        self.assertEqual(write_task["authorization"]["decision"], "allowed")
        self.assertEqual(tp.classify_permit(write_task)["state"], "executable")
        self.assertFalse(all(not task["executable"] for task in state["tasks"]))
        self.assertTrue(cl.audit_chain(state)["ok"])

    def test_1037937_is_known_answer_dev_sample_not_blind(self):
        import baseline_freeze as bf
        samples = bf.read_samples(ROOT / "docs" / "samples" / "20261225" / "sample-groups.csv")
        row = next(item for item in samples if item["sample_id"] == "1037937")
        self.assertEqual(row["group"], "dev")
        self.assertTrue(row["known_answer"])
        self.assertEqual(row["status"], "ready")


if __name__ == "__main__":
    unittest.main()
