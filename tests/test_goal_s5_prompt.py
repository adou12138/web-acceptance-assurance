# -*- coding: utf-8 -*-
"""LH-GOAL-REVIEW S5：常驻提示精简与按需细则落盘回归。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "agents" / "web-acceptance-assurance.md"
EXEC_MGMT = ROOT / "references" / "execution-management.md"

BASELINE_BYTES = 52364


class GoalS5PromptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = AGENT.read_bytes()
        cls.text = cls.raw.decode("utf-8")

    def test_prompt_shorter_and_budget(self):
        self.assertLess(len(self.raw), BASELINE_BYTES * 0.85,
                        "常驻提示应至少较基线缩短 15%")
        self.assertLessEqual(max(len(line) for line in self.text.split("\n")), 1500)
        self.assertNotIn("\r\n", self.text)
        for lineno, line in enumerate(self.text.split("\n"), 1):
            self.assertEqual(line, line.rstrip(), f"第 {lineno} 行存在行尾空白")

    def test_preserves_capability_boundaries(self):
        required = (
            "质疑需求", "质疑实现", "质疑自己的结论",
            "计划外追查", "缺知识库不阻断", "无证据不得写“通过”",
            "WCAG 2.5.8", "对比度 4.5:1", "授权只认本轮用户明确同意",
            "写未知不重放", "confirmed_effect", "references/runbook-gates.md",
            "references/phase-workflow.md", "references/route-prompts.json",
            "hybrid_entry.py plan|run|verify", "缺独立预期/冲突/篡改/错配一律转 AI",
            "显式 `risk` 且仅潜在影响保持**风险**", "preference_only:true",
            "已确认缺陷不降级", "S2 `impact_observed` 口径",
        )
        for needle in required:
            self.assertIn(needle, self.text, needle)

    def test_s3_s3b_on_demand_index_and_s4_trigger(self):
        required = (
            "现场字段信号（S3/S3b，按需触发）", "无相关观察不填字段、不调用接口",
            "snapshotLocalField", "observeLocalField", "observation_to_lead.py --observer",
            "field_signals.py apply", "field_signal_unaddressed",
            "field_signal_not_confirmed_defect", "impact_observed=true",
            "证据回传（S4，按需触发）", "evidence_window.py deliver",
            "hybrid_entry.py evidence", "一次只回一份最终正文", "无回传需求不触发",
        )
        for needle in required:
            self.assertIn(needle, self.text, needle)

    def test_long_params_moved_out_of_resident_prompt(self):
        for moved in ("--duration-ms", "--wait-start-ms", "--cross-night",
                      "--independent-items", "--now-ms", "--write-group"):
            self.assertNotIn(moved, self.text, moved)
        doc = EXEC_MGMT.read_text(encoding="utf-8")
        for detail in ("--event-id", "event_id_conflict", "channel_frozen",
                       "channel_diagnostic_in_flight", "dirty_state_paused",
                       "write_unknown_readback_required",
                       "write_already_confirmed_no_replay",
                       "write_not_applied_needs_linked_attempt",
                       "confirmed_not_applied", "unconfirmed",
                       "role_code/login_status/environment/version/object_id",
                       "handoff", "summary --state"):
            self.assertIn(detail, doc, detail)

    def test_referenced_docs_exist(self):
        refs = set(re.findall(r"references/[A-Za-z0-9._-]+\.md", self.text))
        self.assertTrue(refs)
        for rel in sorted(refs):
            self.assertTrue((ROOT / rel).is_file(), rel)


if __name__ == "__main__":
    unittest.main()
