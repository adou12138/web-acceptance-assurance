"""rework_plans.py 专项测试：受限复跑与最小化计划（第三阶段）。

守住六件事：
  1. 只对被丢弃（rejected）/未定（unresolved）候选生成复跑计划；accepted 不生成；
  2. 回放"被丢弃"≠通过：计划固化三态结果枚举与不翻案声明；
  3. 复现条件缺失显式披露，不静默；计划总数有界截断；
  4. 缩小前硬门槛：未复现/前置不满足拒绝生成缩减计划、不撤销首败；
  5. 单变量缩减：必要前置不进缩减集合，超限截断披露，证据绑定要求在案；
  6. 产物无判定字段（过 scan_loop_products），CLI 验证与错误路径。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import iteration_delta as delta  # noqa: E402
import rework_plans as rw  # noqa: E402


def event(eid, finding_id, **extra):
    base = {"event_id": eid, "type": "probe", "probe_ref": "ADV-1", "observation": "现象",
            "evidence_paths": ["evidence/a.png"], "injected": False, "finding_id": finding_id}
    base.update(extra)
    return base


def review(fid, verdict, reviewer="r"):
    return {"finding_id": fid, "verdict": verdict, "reviewer": reviewer,
            "rationale": "理由"}


class ReplayPlans(unittest.TestCase):
    EVENTS = [
        event("EVT-1", "FIND-1", version="v1", environment="staging",
              data_initial_state="空表", step_conditions="step1", reproduced=True),
        event("EVT-2", "FIND-1", version="v1", environment="staging",
              data_initial_state="空表", step_conditions="step1", reproduced=False),
    ]

    def test_rejected_and_unresolved_get_plans_accepted_not(self):
        events = self.EVENTS + [event("EVT-3", "FIND-2", version="v1"),
                                event("EVT-4", "FIND-3", version="v1")]
        reviews = [review("FIND-1", "rejected"), review("FIND-2", "accepted"),
                   review("FIND-3", "unresolved")]
        plans, summary = rw.replay_plans(events, reviews)
        ids = {plan["finding_id"] for plan in plans}
        self.assertEqual(ids, {"FIND-1", "FIND-3"})
        self.assertEqual(summary["generated"], 2)

    def test_plan_carries_replay_not_pass_and_outcome_enum(self):
        plans, _ = rw.replay_plans(self.EVENTS, [review("FIND-1", "rejected")])
        plan = plans[0]
        self.assertEqual(plan["kind"], "restricted_replay_plan")
        self.assertEqual(plan["reruns_allowed"], 2)
        self.assertEqual(plan["outcome_enum"],
                         ["reproduced", "not_reproduced", "precondition_unmet"])
        self.assertIn("不自动翻案", plan["replay_not_pass"])
        self.assertEqual(plan["isolation"]["mode"], "readonly_isolated")
        self.assertIn("EVT-1", plan["original_samples"])

    def test_reproduction_conditions_from_groups(self):
        plans, _ = rw.replay_plans(self.EVENTS, [review("FIND-1", "rejected")])
        conditions = plans[0]["reproduction_conditions"]
        self.assertEqual(len(conditions), 1)
        self.assertEqual(conditions[0]["environment"], "staging")
        self.assertEqual(conditions[0]["data_initial_state"], "空表")
        self.assertEqual(conditions[0]["step_conditions"], "step1")

    def test_missing_conditions_disclosed_not_silent(self):
        plans, summary = rw.replay_plans([event("EVT-1", "FIND-1")],
                                         [review("FIND-1", "unresolved")])
        self.assertTrue(plans[0]["reproduction_conditions_missing"])
        self.assertEqual(summary["reproduction_conditions_missing"], 1)

    def test_max_plans_truncates(self):
        events = [event(f"EVT-{i}", f"FIND-{i}") for i in range(1, 6)]
        reviews = [review(f"FIND-{i}", "unresolved") for i in range(1, 6)]
        plans, summary = rw.replay_plans(events, reviews, max_plans=3)
        self.assertEqual(len(plans), 3)
        self.assertTrue(summary["truncated"])

    def test_last_review_wins_consistent(self):
        reviews = [review("FIND-1", "accepted"), review("FIND-1", "rejected")]
        plans, _ = rw.replay_plans(self.EVENTS, reviews)
        self.assertEqual(len(plans), 1)  # 末条 rejected → 生成计划

    def test_plan_warns_environment_false_positive_not_auto_vindication(self):
        """rejected 口径含环境类误报：计划必须区分"现象再现≠产品缺陷重现"。"""
        plans, _ = rw.replay_plans(self.EVENTS, [review("FIND-1", "rejected")])
        self.assertIn("环境", plans[0]["basis"])
        self.assertIn("不得直接作翻案依据", plans[0]["basis"])
        self.assertIn("由裁决裁定", plans[0]["basis"])

    def test_plans_carry_no_judgement_fields(self):
        plans, _ = rw.replay_plans(self.EVENTS, [review("FIND-1", "rejected")])
        self.assertEqual(delta.scan_loop_products(plans), [])


class ShrinkPlan(unittest.TestCase):
    EVENTS = [event("EVT-1", "FIND-1", version="v1", reproduced=True),
              event("EVT-2", "FIND-1", version="v1", reproduced=False)]
    CONDITIONS = [
        {"id": "C1", "kind": "step", "desc": "先置 rejected"},
        {"id": "C2", "kind": "input", "desc": "21 字符名称"},
        {"id": "C3", "kind": "precondition", "desc": "已登录 u_bob"},
        {"id": "C4", "kind": "step", "desc": "并发双开", "required": True},
    ]

    def test_not_reproduced_refuses_without_retracting_first_failure(self):
        for state in ("not_reproduced", "precondition_unmet"):
            with self.subTest(state=state):
                plan, reason = rw.shrink_plan(self.EVENTS, "FIND-1", state, "EVT-9",
                                              self.CONDITIONS)
                self.assertIsNone(plan)
                self.assertIn("不撤销首败", reason)
                self.assertIn("可复现", reason)

    def test_invalid_repro_status_rejected(self):
        with self.assertRaises(ValueError):
            rw.shrink_plan(self.EVENTS, "FIND-1", "passed", "EVT-9", self.CONDITIONS)

    def test_reproduced_generates_single_variable_plan(self):
        plan, reason = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                                      self.CONDITIONS)
        self.assertIsNone(reason)
        self.assertEqual(plan["base_reproduction_confirmed"],
                         {"status": "reproduced", "ref": "EVT-9",
                          "ref_found_in_events": False})
        self.assertEqual(plan["original_samples"], ["EVT-1", "EVT-2"])
        # 单变量：C1/C2 各一个移除候选；C3（precondition）与 C4（required）保留
        self.assertEqual([c["remove"] for c in plan["removal_candidates"]],
                         ["C1", "C2"])
        self.assertTrue(all(c["verify_rerun_required"] for c in plan["removal_candidates"]))
        self.assertEqual(plan["required_preconditions_kept"], ["C3", "C4"])
        self.assertIn("minimization_evidence", plan["evidence_binding_required"])
        self.assertIn("reduce_failed", plan["reduce_failed_semantics"])
        self.assertFalse(plan["removal_truncated"])

    def test_max_removals_truncates_and_discloses(self):
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                                 self.CONDITIONS, max_removals=1)
        self.assertEqual(len(plan["removal_candidates"]), 1)
        self.assertTrue(plan["removal_truncated"])

    def test_unknown_finding_rejected(self):
        with self.assertRaises(ValueError):
            rw.shrink_plan(self.EVENTS, "FIND-9", "reproduced", "EVT-9",
                           self.CONDITIONS)

    def test_seed_fixed_policy_recorded(self):
        """E 项定案补残差：seed 固定须留痕，输入重放核验必须进计划。"""
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                                 self.CONDITIONS, seed="20261211")
        self.assertTrue(plan["seed_policy"]["fixed"])
        self.assertEqual(plan["seed_policy"]["seed"], "20261211")
        self.assertIn("同一固定 seed", plan["seed_policy"]["requirement"])
        residual = plan["input_replay_residual"]
        self.assertEqual(residual["sample_event_ids"], ["EVT-1", "EVT-2"])
        self.assertEqual([item["sample_event_id"] for item in residual["replay_inputs"]],
                         ["EVT-1", "EVT-2"])
        self.assertFalse(residual["all_inputs_replayable"])
        self.assertEqual(residual["unplayable_samples"], 2)
        self.assertFalse(plan["seed_policy"]["input_replay_ready"])
        self.assertIn("input_replay_not_reproduced", residual["outcome_enum"])
        self.assertIn("verified_minimal", residual["requirement"])

    def test_actual_inputs_are_replay_payload_not_event_ids(self):
        events = [event("EVT-1", "FIND-1", reproduced=True,
                        actual_inputs=[{"field": "name", "value": "x" * 21}])]
        plan, _ = rw.shrink_plan(events, "FIND-1", "reproduced", "EVT-1",
                                 self.CONDITIONS, seed="20261211")
        item = plan["input_replay_residual"]["replay_inputs"][0]
        self.assertTrue(item["replayable"])
        self.assertIsNone(item["reason"])
        self.assertEqual(item["actual_inputs"], [{"field": "name", "value": "x" * 21}])
        self.assertTrue(plan["input_replay_residual"]["all_inputs_replayable"])
        self.assertTrue(plan["seed_policy"]["input_replay_ready"])

    def test_blank_seed_rejected(self):
        with self.assertRaises(ValueError):
            rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-1",
                           self.CONDITIONS, seed="   ")

    def test_seed_absent_marks_unfixed_and_forbids_execution(self):
        """seed 缺省＝未固定：计划不得默认可执行，声明先固定 seed。"""
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                                 self.CONDITIONS)
        self.assertFalse(plan["seed_policy"]["fixed"])
        self.assertIsNone(plan["seed_policy"]["seed"])
        self.assertIn("不得执行缩减验证", plan["seed_policy"]["requirement"])
        self.assertIn("非 Node 环境降级另落", plan["seed_policy"]["requirement"])

    def test_bad_conditions_rejected(self):
        with self.assertRaises(ValueError):
            rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                           [{"id": "C1", "kind": "mystery"}])
        with self.assertRaises(ValueError):
            rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                           [{"kind": "step"}])

    def test_repro_ref_auditability_flagged(self):
        """--repro-ref 人工传入：台账里找不到时照常出计划但显式标未核验。"""
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-1",
                                 self.CONDITIONS)
        self.assertTrue(plan["base_reproduction_confirmed"]["ref_found_in_events"])
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-999",
                                 self.CONDITIONS)
        self.assertFalse(plan["base_reproduction_confirmed"]["ref_found_in_events"])

    def test_no_removable_conditions_disclosed(self):
        """条件全是必要前置：照常出计划但显式标无缩减候选，不让人误以为有候选。"""
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-1",
                                 [{"id": "C3", "kind": "precondition", "desc": "登录态"},
                                  {"id": "C4", "kind": "step", "desc": "并发", "required": True}])
        self.assertEqual(plan["removal_candidates"], [])
        self.assertTrue(plan["removal_candidates_empty"])
        self.assertEqual(plan["required_preconditions_kept"], ["C3", "C4"])

    def test_plan_carries_no_judgement_fields(self):
        plan, _ = rw.shrink_plan(self.EVENTS, "FIND-1", "reproduced", "EVT-9",
                                 self.CONDITIONS)
        self.assertEqual(delta.scan_loop_products([plan]), [])


class Cli(unittest.TestCase):
    def _files(self, tmp):
        events = Path(tmp) / "events.jsonl"
        events.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n"
                                  for e in [event("EVT-1", "FIND-1", version="v1",
                                                  reproduced=True)]), encoding="utf-8")
        reviews = Path(tmp) / "reviews.jsonl"
        reviews.write_text(json.dumps(review("FIND-1", "rejected"), ensure_ascii=False) + "\n",
                           encoding="utf-8")
        conditions = Path(tmp) / "conditions.json"
        conditions.write_text(json.dumps(
            [{"id": "C1", "kind": "step", "desc": "步骤一"},
             {"id": "C2", "kind": "precondition", "desc": "登录态"}], ensure_ascii=False),
            encoding="utf-8")
        return events, reviews, conditions

    def test_replay_cli_writes_jsonl_and_passes_scan(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            events, reviews, _ = self._files(tmp)
            out = Path(tmp) / "replay-plans.jsonl"
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "rework_plans.py"),
                 "replay", "--events", str(events), "--reviews", str(reviews),
                 "--out", str(out)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["generated"], 1)
            self.assertEqual(summary["product_violations"], 0)
            rows = [json.loads(line) for line in
                    out.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(rows[0]["finding_id"], "FIND-1")

    def test_shrink_cli_refuses_when_not_reproduced(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            events, _, conditions = self._files(tmp)
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "rework_plans.py"),
                 "shrink", "--events", str(events), "--finding", "FIND-1",
                 "--repro-status", "not_reproduced", "--repro-ref", "EVT-9",
                 "--conditions", str(conditions)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0)
            payload = json.loads(proc.stdout)
            self.assertIsNone(payload["plan"])
            self.assertIn("不撤销首败", payload["refused_reason"])

    def test_shrink_cli_generates_plan_when_reproduced(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            events, _, conditions = self._files(tmp)
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "rework_plans.py"),
                 "shrink", "--events", str(events), "--finding", "FIND-1",
                 "--repro-status", "reproduced", "--repro-ref", "EVT-1",
                 "--conditions", str(conditions)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["plan"]["removal_candidates"][0]["remove"], "C1")
            self.assertEqual(payload["plan"]["required_preconditions_kept"], ["C2"])

    def test_shrink_cli_bad_conditions_exit_2(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            events, _, _ = self._files(tmp)
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps([{"id": "C1", "kind": "mystery"}]),
                           encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "rework_plans.py"),
                 "shrink", "--events", str(events), "--finding", "FIND-1",
                 "--repro-status", "reproduced", "--repro-ref", "EVT-1",
                 "--conditions", str(bad)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
