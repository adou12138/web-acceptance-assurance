"""LH-CAPABILITY-01 B1：既有 --schedule 路径消费 A1/A2 有依据的区分动作、业务损失与剩余预算。

覆盖：默认关闭兼容；必测/高损失线索/防饥饿/禁行优先；严格等价且完全绑定的
可选只读探索只推荐一次（范围缺失/写动作/正式义务不合并）；预算不足列未完成；
真实 CLI 入口顺序与来源/去向保留。
"""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import business_knowledge as bk  # noqa: E402
import execution_ledger as el  # noqa: E402
import task_pool as tp  # noqa: E402
from tests.test_usability_delivery import build_cases  # noqa: E402


def _scope(**overrides):
    scope = {"condition": "批量导出", "role": "操作员", "version": "local-1"}
    scope.update(overrides)
    return scope


def _optional(ident, source="exploration", **overrides):
    task = {
        "id": ident, "source": source, "disposition": "ready", "status": "pending",
        "title": "只读打开页面核对字段", "operation": "只读打开页面核对字段",
        "object": "导出任务", "entry": "任务详情", "expected": "显示字段一致",
        "requires_write": False, "side_effect_pending": False, "risk": "low",
        "priority": "normal", "scope": _scope(),
    }
    task.update(overrides)
    return task


def _correction_task(ident="correction:CL-B1", loss=None, preserved=True, executable=True):
    followup = {
        "clue_id": "FOLLOWUP-B1", "correction_id": "SC-B1", "claim_id": "CL-B1",
        "kinds": ["self_correction_scope_narrowed", "candidate_invariant_unverified"],
        "status": "ready_readonly" if executable else "approval_required",
        "executable_readonly": executable, "requires_write": False, "auto_pass": False,
        "requires_human_adjudication": True,
        "next_action": "固定对象执行最小单变量对照并读回",
        "next_step_id": "invariant:INV-01",
        "next_steps": [{
            "step_id": "invariant:INV-01",
            "alternative": "候选不变量/预期差异：导出结果应体现变更后的值",
            "action": "固定对象执行最小单变量对照并读回",
            "candidate_invariant_id": "INV-01",
        }],
        "candidate_invariant_ids": ["INV-01"],
        "missing_evidence": ["同对象同条件实测读回证据"],
        "scope": {"object": "导出任务", **(_scope())},
        "kept_anomaly": {"observation_id": "CL-B1", "anomaly": "任务甲导出后为空文件",
                         "preserved": preserved, "needs_verification": True,
                         "evidence": ["evidence/claim-b1.txt"]},
        "impact_direction": {"from": "导出任务.导出结果", "to": "任务详情",
                             "direction": "same_object_change→readback",
                             "expect": "应体现变更后值"},
    }
    if loss is not None:
        followup["business_loss"] = loss
    task = {
        "id": ident, "source": "observation", "disposition": "review",
        "title": "收窄范围并区分替代解释", "operation": followup["next_action"],
        "object": "导出任务", "entry": "任务详情", "expected": "保留原异常并核实",
        "requires_write": False, "side_effect_pending": False, "risk": "medium",
        "followup": followup,
        "authorization": {"decision": "allowed", "tier": "readonly"},
        "permit": {"state": "authorized"},
    }
    return task


def _a1_invariants():
    facts = {"data_changes": [{
        "object": "导出任务", "field": "导出结果", "before": "有数据", "after": "空文件",
        "entry": "任务详情", "condition": "批量导出", "role": "操作员",
        "source_refs": ["local:page-b1"],
    }]}
    return bk.discover_relations(facts)


class B1ScheduleTests(unittest.TestCase):
    def test_default_off_is_compatible_and_does_not_add_schedule_keys(self):
        tasks = [
            {"id": "LOW", "disposition": "ready", "risk": "low", "cost": 1, "page": "P1"},
            {"id": "HIGH", "disposition": "ready", "risk": "high", "mandatory": True, "cost": 9},
            {"id": "BLOCKED", "disposition": "blocked"},
        ]
        off = tp.schedule_tasks(tasks, None)
        self.assertFalse(off["enabled"])
        self.assertEqual(off["ordered_ids"], ["LOW", "HIGH", "BLOCKED"])
        self.assertEqual(set(off), {"schema", "tool_version", "enabled", "ordered_ids",
                                    "fallback", "starvation_promoted", "groups"})
        explicit_off = tp.schedule_tasks(tasks, {"adaptive_scheduling": False},
                                         candidate_invariants=_a1_invariants(),
                                         self_corrections=[], remaining_budget=0)
        self.assertEqual(explicit_off, off)
        # 默认队列顺序不受本轮排序/去重影响
        self.assertEqual([row["id"] for row in tasks], ["LOW", "HIGH", "BLOCKED"])

    def test_grounded_actions_and_business_loss_prioritize_without_dropping_obligations(self):
        inv = _a1_invariants()
        inv_id = inv["candidate_invariants"][0]["id"]
        tasks = [
            _optional("OPT-LOW", risk="low", object="其他入口", operation="只读核对其他入口", title="只读核对其他入口"),
            {"id": "STARVED", "disposition": "ready", "risk": "medium", "cost": 9, "page": "P1",
             "source": "lead"},
            {"id": "MANDATORY", "disposition": "ready", "risk": "high", "mandatory": True, "cost": 9},
            _correction_task(),
            _correction_task("correction:CL-LOW", loss="low"),
            _optional("A1-BOUND", source="lead", object="导出任务",
                      entry="任务详情", condition="批量导出", role="操作员", version="local-1"),
        ]
        result = tp.schedule_tasks(tasks, {"adaptive_scheduling": True},
                                   cost_hints={"STARVED": 9}, deferrals={"STARVED": 3},
                                   candidate_invariants=inv, self_corrections=[])
        self.assertTrue(result["enabled"])
        ordered = result["ordered_ids"]
        self.assertEqual(len(ordered), len(tasks))
        self.assertEqual(set(ordered), {t["id"] for t in tasks})
        self.assertEqual(ordered[0], "MANDATORY")
        # 高损失线索（A2 保留原异常 + 影响方向）排在防饥饿与普通可选之前
        self.assertEqual(ordered[1], "correction:CL-B1")
        self.assertLess(ordered.index("correction:CL-B1"), ordered.index("STARVED"))
        self.assertLess(ordered.index("STARVED"), ordered.index("OPT-LOW"))
        self.assertIn("STARVED", result["starvation_promoted"])
        # 显式低损失线索不抢占高损失层，但仍带来源
        self.assertGreater(ordered.index("correction:CL-LOW"), ordered.index("STARVED"))
        self.assertEqual(result["recommended_count"], len(result["recommended_ids"]))
        self.assertEqual(set(result["recommended_ids"]) | set(result["unfinished_ids"]),
                         {t["id"] for t in tasks if t["disposition"] in ("ready", "review")})
        grounded = {row["task_id"]: row for row in result["grounded_actions"]}
        corr = grounded["correction:CL-B1"]
        self.assertEqual(corr["source_kind"], "A2_self_correction")
        self.assertEqual(corr["source_ref"], "SC-B1")
        self.assertEqual(corr["step_id"], "invariant:INV-01")
        self.assertTrue(corr["distinguishing_action"])
        self.assertTrue(corr["alternative"].startswith("候选不变量/预期差异"))
        self.assertEqual(corr["candidate_invariant_ids"], ["INV-01"])
        self.assertEqual(corr["business_loss"], "high")
        self.assertIn("保留原异常", corr["business_loss_source"])
        self.assertEqual(grounded["correction:CL-LOW"]["business_loss"], "low")
        # A1 候选不变量只按同对象与显式条件/角色匹配，不跨范围拼接
        a1 = grounded["A1-BOUND"]
        self.assertEqual(a1["source_kind"], "A1_candidate_invariant")
        self.assertEqual(a1["source_ref"], inv_id)
        self.assertIn(a1["distinguishing_action"], inv["candidate_invariants"][0]["minimal_contrast"]["action"])
        self.assertEqual(a1["missing_evidence"], inv["candidate_invariants"][0]["missing_evidence"])
        # 每个任务都有去向与来源
        decisions = {row["task_id"]: row for row in result["decisions"]}
        self.assertEqual(set(decisions), {t["id"] for t in tasks})
        for row in result["decisions"]:
            self.assertIn("source", row)
            self.assertTrue(row["recommendation"])
        self.assertEqual(decisions["correction:CL-B1"]["disposition"], "review")
        self.assertTrue(decisions["correction:CL-B1"]["scheduled"])
        # 任务自身 disposition 未被调度改写
        for task in tasks:
            self.assertIn(task["disposition"], ("ready", "review"))

    def test_only_strict_equivalent_fully_bound_optional_readonly_recommended_once(self):
        tasks = [
            _optional("DUP-A", source="exploration"),
            _optional("DUP-B", source="lead"),
            _optional("DIFF-VERSION", version="local-2"),
            _optional("DIFF-ROLE", role="复核员", scope=_scope(role="复核员")),
            _optional("DIFF-CONDITION", condition="单条导出", scope=_scope(condition="单条导出")),
            _optional("MISSING-SCOPE", scope={}),
            _optional("WRITE-TRUE", requires_write=True),
            _optional("WRITE-UNKNOWN", requires_write=None),
            _optional("SIDE-UNKNOWN", side_effect_pending=None),
            _optional("FORMAL-SAME", source="formal"),
            _optional("MANDATORY-SAME", mandatory=True),
        ]
        result = tp.schedule_tasks(tasks, {"adaptive_scheduling": True})
        self.assertEqual(result["suppressed_duplicate_ids"], ["DUP-A"])
        self.assertEqual(len(result["deduplicated"]), 1)
        dedup = result["deduplicated"][0]
        self.assertEqual(dedup["task_id"], "DUP-A")
        self.assertEqual(dedup["duplicate_of"], "DUP-B")
        self.assertEqual(dedup["sources"], ["lead", "exploration"])
        self.assertEqual(dedup["preserved_destination"]["disposition"], "ready")
        rec = result["recommended_ids"]
        self.assertIn("DUP-B", rec)
        self.assertNotIn("DUP-A", rec)
        for kept in ("DIFF-VERSION", "DIFF-ROLE", "DIFF-CONDITION", "MISSING-SCOPE",
                     "WRITE-TRUE", "WRITE-UNKNOWN", "SIDE-UNKNOWN",
                     "FORMAL-SAME", "MANDATORY-SAME"):
            self.assertIn(kept, rec, kept)
        # 所有任务保留来源和去向，重复项也仍在 ordered_ids 与 decisions 中
        self.assertEqual(set(result["ordered_ids"]), {t["id"] for t in tasks})
        self.assertEqual(len(result["ordered_ids"]), len(tasks))
        decisions = {row["task_id"]: row for row in result["decisions"]}
        self.assertEqual(decisions["DUP-A"]["recommendation"], "duplicate_suppressed")
        self.assertEqual(decisions["DUP-A"]["duplicate_of"], "DUP-B")
        self.assertEqual(decisions["DUP-A"]["disposition"], "ready")
        self.assertEqual(decisions["DUP-A"]["source"], "exploration")
        # 嵌套 operation 声明写动作也不合并
        nested_a = _optional("NEST-A", operation={"action": "只读打开页面核对字段", "requires_write": False})
        nested_b = _optional("NEST-B", operation={"action": "只读打开页面核对字段", "requires_write": True})
        nested = tp.schedule_tasks([nested_a, nested_b], {"adaptive_scheduling": True})
        self.assertEqual(nested["suppressed_duplicate_ids"], [])
        self.assertEqual(set(nested["recommended_ids"]), {"NEST-A", "NEST-B"})

    def test_budget_shortfall_lists_unfinished_and_duplicates_do_not_consume_budget(self):
        tasks = [
            {"id": "MAND", "disposition": "ready", "risk": "high", "mandatory": True},
            _correction_task(),
            _optional("A"),
            _optional("A-DUP", source="lead"),
            _optional("DIFF", version="local-2"),
        ]
        unlimited = tp.schedule_tasks(tasks, {"adaptive_scheduling": True})
        self.assertIsNone(unlimited["remaining_budget"])
        self.assertFalse(unlimited["budget_limited"])
        self.assertEqual(unlimited["recommended_count"], 4)  # MAND + correction + A + DIFF
        self.assertEqual(unlimited["unfinished_ids"], [])

        one = tp.schedule_tasks(tasks, {"adaptive_scheduling": True}, remaining_budget=1)
        self.assertEqual(one["recommended_ids"], ["MAND"])
        self.assertEqual(one["recommended_count"], 1)
        self.assertEqual(one["remaining_budget"], 1)
        self.assertTrue(one["budget_limited"])
        self.assertIn("correction:CL-B1", one["unfinished_ids"])
        self.assertIn("A-DUP", one["unfinished_ids"])
        self.assertIn("DIFF", one["unfinished_ids"])
        # 重复项列为重复抑制，不算预算未完成，也不消耗预算
        self.assertNotIn("A", one["unfinished_ids"])
        self.assertEqual(one["suppressed_duplicate_ids"], ["A"])
        self.assertEqual(set(one["ordered_ids"]), {t["id"] for t in tasks})
        unfinished = {row["task_id"]: row for row in one["unfinished"]}
        self.assertIn("剩余预算不足", unfinished["A-DUP"]["reason"])
        decisions = {row["task_id"]: row for row in one["decisions"]}
        self.assertEqual(decisions["A-DUP"]["recommendation"], "budget_unfinished")
        self.assertFalse(decisions["A-DUP"]["scheduled"])
        self.assertEqual(decisions["A-DUP"]["reason"], "剩余预算不足，未列入本轮下一步（保留待办）")
        self.assertEqual(decisions["A-DUP"]["disposition"], "ready")
        self.assertEqual(decisions["A"]["recommendation"], "duplicate_suppressed")

        zero = tp.schedule_tasks(tasks, {"adaptive_scheduling": True}, remaining_budget=0)
        self.assertEqual(zero["recommended_ids"], [])
        self.assertEqual(zero["recommended_count"], 0)
        self.assertEqual(set(zero["unfinished_ids"]), {"MAND", "correction:CL-B1", "A-DUP", "DIFF"})
        self.assertEqual(len(zero["ordered_ids"]), len(tasks))
        negative = tp.schedule_tasks(tasks, {"adaptive_scheduling": True}, remaining_budget=-2)
        self.assertEqual(negative["remaining_budget"], 0)
        self.assertEqual(negative["recommended_count"], 0)
        with self.assertRaises(ValueError):
            tp.schedule_tasks(tasks, {"adaptive_scheduling": True}, remaining_budget=True)

    def test_forbidden_and_state_unknown_never_recommended_or_merged(self):
        tasks = [
            _optional("ALLOWED"),
            _optional("DENIED-AUTH", authorization={"decision": "denied", "reason": "禁止"}),
            _optional("DENIED-PERMIT", permit={"state": "denied", "reason": "禁止"}),
            _optional("PROHIBITED", prohibited=True),
            _optional("EXEC-FALSE", execution_allowed=False),
            _optional("UNKNOWN-STATE", permit={"state": "state_unknown", "reason": "副作用未知"}),
            _optional("RESULT-UNKNOWN", result_unknown=True),
        ]
        result = tp.schedule_tasks(tasks, {"adaptive_scheduling": True})
        self.assertEqual(result["recommended_ids"], ["ALLOWED"])
        self.assertEqual(set(result["forbidden_ids"]),
                         {"DENIED-AUTH", "DENIED-PERMIT", "PROHIBITED", "EXEC-FALSE"})
        for ident in ("UNKNOWN-STATE", "RESULT-UNKNOWN"):
            self.assertIn(ident, result["not_ready_ids"])
            self.assertNotIn(ident, result["recommended_ids"])
        self.assertEqual(result["suppressed_duplicate_ids"], [])
        decisions = {row["task_id"]: row for row in result["decisions"]}
        self.assertEqual(decisions["DENIED-AUTH"]["recommendation"], "forbidden")
        self.assertEqual(decisions["UNKNOWN-STATE"]["recommendation"], "not_ready")
        # 禁行项即使与可选探索字段一致也不合并，且保留在 ordered_ids 末尾区域
        self.assertEqual(set(result["ordered_ids"]), {t["id"] for t in tasks})
        for ident in result["forbidden_ids"]:
            self.assertGreater(result["ordered_ids"].index(ident),
                               result["ordered_ids"].index("ALLOWED"))

    def _run_cli(self, args, cwd=None):
        return subprocess.run([sys.executable, str(SCRIPTS / "task_pool.py")] + args,
                              capture_output=True, text=True, encoding="utf-8", cwd=cwd)

    def test_real_cli_schedule_uses_a1_a2_budget_dedupe_and_preserves_order(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        # 1) 构建路径：严格等价去重 + 预算不足列未完成 + 关闭时保持输入顺序
        scope = _scope()
        shared = {"operation": "只读打开页面核对字段", "object": "导出任务", "entry": "任务详情",
                  "expected": "显示字段一致", "requires_write": False, "side_effect_pending": False,
                  "risk": "low", "fact_context": scope, **scope}
        items = [
            {**shared, "id": "EXP-MAND", "action": "打开核心入口核对保存", "operation": "打开核心入口核对保存",
             "risk": "high", "fact_context": scope},
            {**shared, "id": "EXP-A", "action": "只读打开页面核对字段"},
            {**shared, "id": "EXP-B", "action": "只读打开页面核对字段"},
            {**shared, "id": "EXP-C", "action": "只读打开页面核对字段", "version": "local-2"},
            {"id": "EXP-NEED-B", "status": "BLOCKED", "action": "等待数据", "object": "导出任务",
             "requires_write": False, "side_effect_pending": False, "risk": "low",
             "blocked_reason": "等待数据准备", "recovery_condition": {"condition": "数据就绪", "verified": False}},
        ]
        exp = {"ready": ["EXP-MAND", "EXP-A", "EXP-B", "EXP-C"], "items": items}
        (base / "exp.json").write_text(json.dumps(exp, ensure_ascii=False), encoding="utf-8")
        (base / "cases.json").write_text(json.dumps({"testcases": []}), encoding="utf-8")
        (base / "auth.json").write_text("{}", encoding="utf-8")
        common = ["--cases", str(base / "cases.json"), "--exploration", str(base / "exp.json"),
                  "--authorizations", str(base / "auth.json")]
        off = self._run_cli(common)
        self.assertEqual(off.returncode, 0, off.stderr)
        off_payload = json.loads(off.stdout)
        self.assertEqual([t["id"] for t in off_payload["tasks"]],
                         ["EXP-MAND", "EXP-A", "EXP-B", "EXP-C", "EXP-NEED-B"])
        disabled = self._run_cli(common + ["--schedule", "--feature-flags",
                                           json.dumps({"adaptive_scheduling": False})])
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        disabled_sched = json.loads(disabled.stdout)["schedule"]
        self.assertFalse(disabled_sched["enabled"])
        self.assertEqual(disabled_sched["ordered_ids"],
                         ["EXP-MAND", "EXP-A", "EXP-B", "EXP-C", "EXP-NEED-B"])
        on = self._run_cli(common + ["--schedule"])
        self.assertEqual(on.returncode, 0, on.stderr)
        on_payload = json.loads(on.stdout)
        sched = on_payload["schedule"]
        self.assertTrue(sched["enabled"])
        self.assertEqual(sched["suppressed_duplicate_ids"], ["EXP-B"])
        self.assertEqual(sched["deduplicated"][0]["duplicate_of"], "EXP-A")
        self.assertEqual(sched["recommended_ids"], ["EXP-MAND", "EXP-A", "EXP-C"])
        self.assertEqual(sched["unfinished_ids"], [])
        self.assertIn("EXP-NEED-B", sched["not_ready_ids"])
        self.assertEqual([t["id"] for t in on_payload["pool"]["tasks"]], sched["ordered_ids"])
        self.assertEqual(set(sched["ordered_ids"]),
                         {"EXP-MAND", "EXP-A", "EXP-B", "EXP-C", "EXP-NEED-B"})
        budget = self._run_cli(common + ["--schedule", "--remaining-budget", "1", "--summary"])
        self.assertEqual(budget.returncode, 0, budget.stderr)
        b_payload = json.loads(budget.stdout)
        self.assertEqual(b_payload["schedule_recommended_ids"], ["EXP-MAND"])
        self.assertEqual(b_payload["schedule_recommended_count"], 1)
        self.assertEqual(set(b_payload["schedule_unfinished_ids"]), {"EXP-A", "EXP-C"})
        self.assertEqual(b_payload["schedule_deduplicated_count"], 1)

        # 2) 续测路径：A2 纠偏 + A1 不变量真实 CLI 调度，纠偏线索作为高损失下一步排前
        design = build_cases()
        ctx = {"target_url": "https://example.invalid/b1", "environment": "test",
               "application_version": "local-1", "feature_flags": {},
               "role_scope": ["操作员"], "dependency_mode": "sandbox"}
        ws = base / "runs" / "R-B1"
        ws.parent.mkdir(parents=True, exist_ok=True)
        el.initialize(str(ws), design, ctx, "R-B1", [])
        claim_scope = {"object": "导出任务", "condition": "批量导出", "role": "操作员",
                       "version": "local-1"}
        claim = {"id": "CL-B1", "kind": "universal_claim", "claim_quantifier": "all",
                 "claim_behavior": "failed", "claim_text": "同范围全部导出任务失败",
                 "claim_scope": claim_scope, "anomaly": "任务甲导出后为空文件且勾选丢失",
                 "evidence": ["evidence/claim-b1.txt"]}
        control = {"id": "CT-B1", "kind": "normal_control", "control_observation": "normal",
                   "terminal": True, "control_scope": claim_scope, "for_claim": "CL-B1",
                   "evidence": ["evidence/control-b1.txt"],
                   "observed_value": "任务乙导出后仍勾选且文件完整"}
        record = {"id": "OBS-B1", "collection_state": "collected",
                  "evidence_paths": ["evidence/claim-b1.txt"],
                  "observed": {"field_observations": [claim, control]}}
        for name, payload in (("cases-b.json", design), ("context-b.json", ctx),
                              ("invariants-b.json", _a1_invariants()),
                              ("auth-b.json", {"environment": "test", "role": "操作员", "readonly": True})):
            (base / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        (base / "collection-b.jsonl").write_text(
            json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        resume_args = ["--cases", str(base / "cases-b.json"), "--ledger", str(ws),
                       "--context", str(base / "context-b.json"),
                       "--collection", str(base / "collection-b.jsonl"),
                       "--invariants", str(base / "invariants-b.json"),
                       "--authorizations", str(base / "auth-b.json")]
        resume_off = self._run_cli(resume_args)
        self.assertEqual(resume_off.returncode, 0, resume_off.stderr)
        off_order = [t["id"] for t in json.loads(resume_off.stdout)["tasks"]]
        self.assertEqual(off_order, ["TC-1", "TC-2", "review:OBS-B1", "correction:CL-B1"])
        resume_on = self._run_cli(resume_args + ["--schedule"])
        self.assertEqual(resume_on.returncode, 0, resume_on.stderr)
        r_payload = json.loads(resume_on.stdout)
        r_sched = r_payload["schedule"]
        self.assertEqual(r_sched["recommended_ids"][0], "correction:CL-B1")
        self.assertIn("review:OBS-B1", r_sched["recommended_ids"])
        self.assertEqual(r_sched["not_ready_ids"], ["TC-1", "TC-2"])
        self.assertEqual([t["id"] for t in r_payload["pool"]["tasks"]], r_sched["ordered_ids"])
        corr_task = next(t for t in r_payload["pool"]["tasks"] if t["id"] == "correction:CL-B1")
        self.assertEqual(corr_task["disposition"], "review")  # 不吞正式义务/不改任务自身去向
        grounded = {row["task_id"]: row for row in r_sched["grounded_actions"]}
        self.assertEqual(grounded["correction:CL-B1"]["business_loss"], "high")
        self.assertEqual(grounded["correction:CL-B1"]["source_kind"], "A2_self_correction")
        self.assertTrue(grounded["correction:CL-B1"]["candidate_invariant_ids"])
        # 同一输入预算为 0：下一步全列未完成，任务不丢
        resume_zero = self._run_cli(resume_args + ["--schedule", "--remaining-budget", "0"])
        self.assertEqual(resume_zero.returncode, 0, resume_zero.stderr)
        z_sched = json.loads(resume_zero.stdout)["schedule"]
        self.assertEqual(z_sched["recommended_ids"], [])
        self.assertEqual(set(z_sched["unfinished_ids"]), {"correction:CL-B1", "review:OBS-B1"})
        self.assertEqual(set(z_sched["ordered_ids"]),
                         {"TC-1", "TC-2", "review:OBS-B1", "correction:CL-B1"})


if __name__ == "__main__":
    unittest.main()
