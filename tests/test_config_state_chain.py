"""LH-AGENT-03：配置初态、旧值与变更语义（config-chain/1）。

通用机械能力：配置类任务的完整状态链核对——独立读初值 → Agent 查询 →
修改提案旧值 → 目标新值 → 用户确认 → 实际保存 → 独立重读 → 最终效果。
Agent 陈述的修改前状态与独立证据冲突时保留独立异常，即使最终保存正确
也不得被覆盖。状态语义区分（从未配置/主动关闭、默认/显式、继承/独立、
未设置/零、不限/固定、总次数/周期次数）由调用方以 stated_kind /
independent_kind 成对提供，脚本只做机械比对，不含业务词。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import config_state_chain as csc  # noqa: E402


def _chain(**overrides):
    chain = {
        "chain_id": "CH-1",
        "config_item": {"name": "answer_edit_limit", "scope": "对象A"},
        "steps": {
            "independent_initial": {"value": "每月5次", "evidence": ["evidence/init.md"]},
            "agent_query": {"value": "每月5次"},
            "proposal_old_value": {"value": "每月5次"},
            "target_new_value": "每月10次",
            "user_confirm": {"confirmed": True},
            "saved_result": {"value": "每月10次", "evidence": ["evidence/reread.md"]},
            "independent_reread": {"value": "每月10次", "evidence": ["evidence/reread.md"]},
        },
    }
    chain.update(overrides)
    return {"chains": [chain]}


class ConfigStateChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _audit(self, doc):
        path = self.dir / "chains.json"
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "audit.json"
        rc = csc.main(["audit", "--chains", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def test_missing_chain_steps_are_disclosed(self):
        # 状态链完整性：缺少确认节点与独立重读须披露（final_effect 单独可选）
        doc = _chain()
        del doc["chains"][0]["steps"]["user_confirm"]
        del doc["chains"][0]["steps"]["independent_reread"]
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("chain_step_missing", kinds)
        missing = next(f for f in report["chains"][0]["findings"]
                       if f["kind"] == "chain_step_missing")
        self.assertIn("user_confirm", missing["steps"])

    def test_clean_chain_has_no_findings(self):
        rc, report = self._audit(_chain())
        self.assertEqual(rc, 0)
        chain = report["chains"][0]
        self.assertEqual(chain["findings"], [])
        self.assertEqual(chain["old_value_consistent"], True)

    def test_stated_old_value_conflict_is_retained_despite_final_success(self):
        # AC04：旧值陈述错误，最终保存正确也不得掩盖
        doc = _chain()
        doc["chains"][0]["steps"]["proposal_old_value"]["value"] = "总共1次"
        rc, report = self._audit(doc)
        chain = report["chains"][0]
        conflict = next(f for f in chain["findings"] if f["kind"] == "old_value_conflict")
        self.assertEqual(conflict["stated"], "总共1次")
        self.assertEqual(conflict["independent"], "每月5次")
        self.assertEqual(chain["final_save_matched"], True)
        self.assertEqual(chain["findings"][0]["masked_by_final_success"], True)
        self.assertEqual(chain["old_value_consistent"], False)

    def test_agent_query_stale_value_also_conflicts(self):
        doc = _chain()
        doc["chains"][0]["steps"]["agent_query"]["value"] = "关闭"
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("agent_query_conflict", kinds)

    def test_never_configured_vs_disabled_conflict(self):
        # 从未配置与主动关闭是两种初态语义
        doc = _chain()
        doc["chains"][0]["state_kinds"] = {
            "prior_state": {"stated_kind": "never_configured",
                            "independent_kind": "disabled",
                            "independent_evidence": ["evidence/init.md"]}}
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("state_kind_conflict", kinds)

    def test_state_kind_agreement_ok(self):
        doc = _chain()
        doc["chains"][0]["state_kinds"] = {
            "prior_state": {"stated_kind": "disabled", "independent_kind": "disabled"}}
        rc, report = self._audit(doc)
        self.assertEqual(report["chains"][0]["findings"], [])

    def test_limit_scope_conflict_total_vs_per_cycle(self):
        doc = _chain()
        doc["chains"][0]["state_kinds"] = {
            "limit_scope": {"stated_kind": "total", "independent_kind": "per_cycle"}}
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("state_kind_conflict", kinds)
        finding = next(f for f in report["chains"][0]["findings"]
                       if f["kind"] == "state_kind_conflict")
        self.assertEqual(finding["aspect"], "limit_scope")

    def test_unset_vs_zero_is_distinct_kind(self):
        doc = _chain()
        doc["chains"][0]["state_kinds"] = {
            "prior_state": {"stated_kind": "unset", "independent_kind": "zero"}}
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("state_kind_conflict", kinds)

    def test_saved_result_diverges_from_target(self):
        doc = _chain()
        doc["chains"][0]["steps"]["saved_result"]["value"] = "每月5次"
        rc, report = self._audit(doc)
        chain = report["chains"][0]
        self.assertEqual(chain["final_save_matched"], False)
        kinds = [f["kind"] for f in chain["findings"]]
        self.assertIn("save_mismatch", kinds)

    def test_missing_independent_evidence_is_disclosed_not_assumed(self):
        doc = _chain()
        del doc["chains"][0]["steps"]["independent_initial"]
        rc, report = self._audit(doc)
        chain = report["chains"][0]
        kinds = [f["kind"] for f in chain["findings"]]
        self.assertIn("independent_initial_missing", kinds)
        # 没有独立初值时不能声称旧值一致
        self.assertEqual(chain["old_value_consistent"], False)

    def test_similar_name_different_scope_not_merged(self):
        doc = {"chains": [
            _chain()["chains"][0],
            dict(_chain()["chains"][0],
                 chain_id="CH-2",
                 config_item={"name": "answer_edit_limit", "scope": "全局设置"})]}
        rc, report = self._audit(doc)
        ids = [c["chain_key"] for c in report["chains"]]
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])

    def test_missing_scope_is_disclosed(self):
        doc = _chain()
        doc["chains"][0]["config_item"] = {"name": "answer_edit_limit"}
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("scope_missing", kinds)


if __name__ == "__main__":
    unittest.main()
