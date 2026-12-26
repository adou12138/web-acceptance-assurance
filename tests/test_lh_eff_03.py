"""LH-EFF-03 自主测试能力与降本增效专项验证（REG-101～REG-120 与许可/成本完整性）。

只覆盖可机械验证的行为契约：不把单元测试（T1/T2）当作真实业务效果证明；
真实交互、历史回放与对照实验见对应文档与数据文件。
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import baseline_freeze as bf  # noqa: E402
import business_knowledge as bk  # noqa: E402
import blockage_recovery as br  # noqa: E402
import closed_loop as cl  # noqa: E402
import collection_to_ledger as c2l  # noqa: E402
import efficiency_policy as ep  # noqa: E402
import eval_compare as ec  # noqa: E402
import execution_ledger as el  # noqa: E402
import exploration_runner as er  # noqa: E402
import observation_bridge as ob  # noqa: E402
import run_cost as rc  # noqa: E402
import task_pool as tp  # noqa: E402

CONTEXT = {"target_url": "https://example.invalid/test", "environment": "test",
           "application_version": "build-1", "feature_flags": {}, "role_scope": ["editor"],
           "dependency_mode": "sandbox"}


def _task(**overrides):
    task = {"id": "T-1", "disposition": "ready", "risk": "low", "page_known": True,
            "side_effect_pending": False, "requires_write": False, "operation": {},
            "authorization": {"tier": "readonly", "decision": "allowed"},
            "gate": {"passed": True}, "precondition": {"satisfied": True}}
    task.update(overrides)
    return task


class PermitSemanticsTests(unittest.TestCase):
    def test_unassessed_denied_and_unknown_are_distinct_states(self):  # REG-101
        cases = {
            "DENIED": _task(id="DENIED", authorization={"tier": "readonly", "decision": "denied"}),
            "UNASSESSED": _task(id="UNASSESSED", authorization=None),
            "UNKNOWN": _task(id="UNKNOWN", result_unknown=True),
            "LEAD-RO": _task(id="LEAD-RO", source="lead", gate=None, precondition=None),
            "PLAN": _task(id="PLAN", authorization={"tier": "readonly", "decision": "approval_required"}),
            "EXEC": _task(id="EXEC"),
        }
        got = {k: tp.classify_permit(v)["state"] for k, v in cases.items()}
        self.assertEqual(got, {"DENIED": "denied", "UNASSESSED": "not_assessed", "UNKNOWN": "state_unknown",
                               "LEAD-RO": "authorized", "PLAN": "planning_only", "EXEC": "executable"})
        self.assertTrue(set(tp.PERMIT_TEXT) >= set(tp.PERMIT_STATES))

    def test_authorized_lead_still_schedulable_but_denied_never(self):  # REG-102/103
        rows = [_task(id="LEAD-RO", source="lead"),
                _task(id="DENIED-FORMAL", source="formal",
                      authorization={"tier": "readonly", "decision": "allowed"}, prohibited=True),
                _task(id="PLAN-ONLY", authorization={"tier": "readonly", "decision": "approval_required"})]
        plan = tp.plan_deterministic_batch(rows, {"deterministic_batch": True})
        self.assertEqual(plan["step_ids"], ["LEAD-RO"])
        reasons = {r["id"]: r["reason"] for r in plan["skipped"]}
        self.assertIn("明确禁止", reasons["DENIED-FORMAL"])
        self.assertIn("尚未评估执行许可", reasons["PLAN-ONLY"])

    def test_cached_permit_cannot_override_current_prohibition(self):  # REG-103/101
        stale = _task(id="STALE", permit={"state": "authorized", "reason": "旧缓存"},
                      prohibited=True, authorization={"tier": "readonly", "decision": "allowed"})
        self.assertEqual(tp.classify_permit(stale)["state"], "denied")
        plan = tp.plan_deterministic_batch([stale], {"deterministic_batch": True})
        self.assertEqual(plan["step_ids"], [])
        self.assertIn("明确禁止", plan["skipped"][0]["reason"])
        audit = tp.audit_tasks([stale])
        self.assertIn("prohibited_task_ready", [p["kind"] for p in audit["problems"]])

    def test_conflicting_state_sources_resolved_by_authority_facts(self):  # REG-104
        conflict = _task(id="C-1", result_unknown=True, permit={"state": "executable"})
        self.assertEqual(tp.classify_permit(conflict)["state"], "state_unknown")
        audit = tp.audit_tasks([dict(conflict, executable=True)])
        kinds = [p["kind"] for p in audit["problems"]]
        self.assertIn("gate_or_auth_bypass", kinds)
        # 结果未知且被重新排队/重放必须报 unknown_result_replay
        replay = _task(id="C-2", result_unknown=True, replayed=True,
                       recovery={"state": "result_unknown"})
        self.assertIn("unknown_result_replay", [p["kind"] for p in tp.audit_tasks([replay])["problems"]])

    def test_policy_denies_and_writes_false_are_denied_not_pending(self):  # REG-101
        op = {"object": "问卷", "action": "删除", "requires_write": True, "recoverable": True,
              "environment": "e", "role": "r"}
        denied = tp.classify_authorization(op, {"environment": "e", "role": "r", "readonly": True,
                                                "writes_allowed": False})
        self.assertEqual(denied["decision"], "denied")
        by_policy = tp.classify_authorization(
            {"object": "问卷", "action": "清空回收站", "requires_write": True, "recoverable": False,
             "environment": "e", "role": "r"},
            {"environment": "e", "role": "r", "readonly": False,
             "denies": [{"object": "问卷", "action": "清空回收站", "reason": "批量不可恢复"}]})
        self.assertEqual(by_policy["decision"], "denied")
        self.assertIn("禁止", by_policy["reason"])

    def test_string_authorization_remains_compatible(self):  # 旧任务 authorization 为字符串
        self.assertEqual(tp.classify_permit(_task(id="S-A", authorization="allowed"))["state"],
                         "executable")
        self.assertEqual(tp.classify_permit(_task(id="S-D", authorization="denied"))["state"],
                         "denied")
        self.assertEqual(tp.classify_permit(_task(id="S-P", authorization="approval_required"))["state"],
                         "planning_only")
        self.assertEqual(tp.classify_permit(_task(id="S-N", authorization=None))["state"],
                         "not_assessed")


class CostCompletenessTests(unittest.TestCase):
    def _records(self):
        return [
            {"record_id": "R-1", "run_id": "RUN-1", "activity": "formal_execution",
             "measurement_kind": "measured", "input_tokens": 100, "output_tokens": 20,
             "actual_cost": 0.5, "duration_ms": 1000, "business_actions": 2, "verified_obligations": 4},
            {"record_id": "R-2", "run_id": "RUN-1", "activity": "quality_overhead",
             "measurement_kind": "estimated", "measurement_source": "按字符估算",
             "input_tokens": 10, "output_tokens": 5, "actual_cost": 0.01},
            {"record_id": "R-3", "run_id": "RUN-1", "activity": "anomaly_investigation",
             "measurement_kind": "unavailable"},
        ]

    def test_partial_and_estimated_never_masquerade_as_complete(self):  # REG-110 / 指令11
        report = rc.summarize(self._records(), wall_ms=5000)
        run = report["runs"]["RUN-1"]
        mc = run["measurement_completeness"]
        self.assertEqual(mc["tokens"], "partial")
        self.assertEqual(mc["cost"], "partial")
        self.assertEqual(mc["counters"]["business_actions"], "partial")
        self.assertIsNone(run["tokens"]["complete_scoped_total"])
        self.assertIsNone(run["unit_cost"]["tokens_per_valid_defect"]["value"])
        self.assertIsNone(run["unit_cost"]["cost_per_valid_defect"]["value"])
        self.assertIn("部分实测", run["unit_cost"]["cost_per_valid_defect"]["reason"])
        self.assertEqual(run["tokens"]["total_measured"], 120)

    def test_quantity_overhead_is_tracked_and_no_fake_unit_cost(self):  # REG-110/REG-117
        report = rc.summarize(self._records(), wall_ms=5000)
        run = report["runs"]["RUN-1"]
        self.assertIn("quality_overhead", rc.ACTIVITIES)
        self.assertEqual(run["activities"], ["anomaly_investigation", "formal_execution", "quality_overhead"])
        self.assertEqual(run["tokens"]["measurement_kind"], "measured")
        self.assertEqual(run["tokens"]["completeness"], "partial")
        self.assertIsNone(run["unit_cost"]["tokens_per_valid_defect"]["value"])
        # 复杂优化默认关闭：净收益未被证明前不默认启用
        default = ep.resolve({})
        for name in ("deterministic_batch", "adaptive_scheduling", "adaptive_exploration"):
            self.assertFalse(default["enabled"][name], name)
            self.assertIn(name, default["disabled"])
        off = ep.resolve({"compact_output": False, "adaptive_scheduling": True})
        self.assertFalse(off["enabled"]["compact_output"])
        self.assertTrue(off["enabled"]["adaptive_scheduling"])
        self.assertTrue(off["enabled"]["incremental_context"])
        self.assertTrue(off["enabled"]["delta_observation"])


class EvalScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.samples = self.dir / "samples.csv"
        rows = [{"sample_id": f"B-{i}", "group": "blind", "known_answer": "false",
                 "layer": "requirement", "status": "ready", "note": ""} for i in (1, 2, 3)]
        rows.append({"sample_id": "C-1", "group": "control", "known_answer": "false",
                     "layer": "requirement", "status": "ready", "note": ""})
        with self.samples.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["sample_id", "group", "known_answer",
                                                        "layer", "status", "note"])
            writer.writeheader()
            writer.writerows(rows)
        self.manifest = bf.read_samples(self.samples)
        self.conditions = {"task_set_sha256": "t1", "environment": "e1", "authorization": "ro",
                           "scoring_rules_sha256": "r1", "model": "m1"}

    def _counts(self, found=3, missed=0, reported=3, fp=0, verified=6, actions=2):
        return {"obligations_total": 4, "obligations_missed": missed, "valid_issues_total": 3,
                "valid_issues_found": found, "reported_issues": reported, "false_positives": fp,
                "tasks_total": 10, "tasks_omitted": 0, "candidates_total": 2,
                "candidates_unresolved": 0, "duplicate_operations": 0, "manual_interventions": 1,
                "verified_obligations": verified, "business_actions": actions}

    def _run(self, version, defects=None, overrides=None):
        samples = []
        for i in (1, 2, 3):
            item = {"sample_id": f"B-{i}", "group": "blind", "layer": "requirement",
                    "answers_exposed": False, **self._counts()}
            if overrides:
                item.update(overrides)
            if defects is not None:
                item["defects"] = defects
            samples.append(item)
        samples.append({"sample_id": "C-1", "group": "control", "layer": "requirement",
                        "answers_exposed": False, **self._counts()})
        return {"schema": "eval-run/1", "version": version, "prompt_sha256": f"p-{version}",
                "conditions": self.conditions, "samples": samples}

    def test_scope_reduced_with_same_defect_id_is_regression(self):  # REG-106
        old = self._run("2.11.0", defects=[{"defect_id": "D-1", "severity": "high",
                                            "affected_objects": ["问卷名称", "备注"],
                                            "affected_entries": ["编辑页", "复制问卷"],
                                            "verified_scope": ["列表读回", "重新进入"]}])
        new = self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high",
                                            "affected_objects": ["问卷名称"],
                                            "affected_entries": ["编辑页"]}])
        report = ec.compare_runs(old, new, self.manifest)
        sets = report["defect_sets"]["blind"]
        self.assertEqual(sets["retained"], ["D-1"])
        self.assertEqual(sets["scope_reduced_count"], 3)
        self.assertLess(sets["impact_scope_retention_rate"], 1.0)
        self.assertEqual(report["conclusion"], "regressed")
        self.assertIn("defect_impact_scope", report["worsened_metrics"])
        # 新版完全没给范围字段也不能按“保留”计
        missing = self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high"}])
        report2 = ec.compare_runs(old, missing, self.manifest)
        self.assertEqual(report2["defect_sets"]["blind"]["scope_reduced_count"], 3)
        self.assertIn("defect_impact_scope", report2["worsened_metrics"])

    def test_duplicate_manifestation_merged_and_scope_union_kept(self):  # REG-112
        old = self._run("2.11.0", defects=[
            {"defect_id": "D-1", "severity": "medium", "affected_entries": ["编辑页"]},
            {"defect_id": "D-1", "severity": "high", "affected_entries": ["复制问卷"]}])
        new = self._run("2.12.0", defects=[
            {"defect_id": "D-1", "severity": "high", "affected_entries": ["编辑页", "复制问卷"]}])
        report = ec.compare_runs(old, new, self.manifest)
        sets = report["defect_sets"]["blind"]
        self.assertEqual(sets["old_count"], 1)
        self.assertEqual(sets["retained"], ["D-1"])
        self.assertEqual(sets["scope_reduced_count"], 0)
        self.assertEqual(sets["impact_scope_retention_rate"], 1.0)

    def test_single_operation_multiple_obligations_value_not_inflated(self):  # REG-107
        run = self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high"}],
                        overrides={"verified_obligations": 6, "business_actions": 2})
        other = self._run("2.11.0", defects=[{"defect_id": "D-1", "severity": "high"}],
                          overrides={"verified_obligations": 6, "business_actions": 2})
        report = ec.compare_runs(other, run, self.manifest)
        metric = report["additional_metrics"]["new"]["verified_obligations_per_business_action"]
        self.assertEqual(metric["value"], 3.0)
        self.assertIn("不得通过拆碎断言", metric["note"])
        missing = ec.compare_runs(other, self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high"}],
                                                   overrides={"verified_obligations": None}),
                                  self.manifest)
        self.assertIsNone(missing["additional_metrics"]["new"]
                          ["verified_obligations_per_business_action"]["value"])
        # 正常业务无缺陷：不虚构单缺陷成本与产出
        quiet = ec.compare_runs(self._run("2.11.0", defects=[]), self._run("2.12.0", defects=[]),
                                self.manifest)
        self.assertEqual(quiet["defect_sets"]["blind"]["status"], "not_applicable")
        self.assertNotEqual(quiet["conclusion"], "improved")


class RetryAndReuseTests(unittest.TestCase):
    def test_overblocked_historical_readonly_tasks_can_be_scheduled(self):  # REG-102/E2-02
        lead = _task(id="T-RO", source="lead", authorization={"tier": "readonly", "decision": "allowed"})
        plan = tp.plan_deterministic_batch([lead], {"deterministic_batch": True})
        self.assertEqual(plan["step_ids"], ["T-RO"])
        self.assertTrue(plan["requires_gate_check"])
        self.assertTrue(plan["planning_only"])
        # 高风险/写任务仍受保护，不因“减少阻塞”放行
        write = _task(id="T-W", requires_write=True)
        high = _task(id="T-H", risk="high")
        self.assertEqual(tp.plan_deterministic_batch([write, high], {"deterministic_batch": True})["step_ids"], [])

    def test_necessary_reproduction_not_treated_as_invalid_retry(self):  # REG-113
        ok = _task(id="R-OK", retry={"allowed_reason": "stability_verification",
                                     "last_failure": "偶发保存失败",
                                     "changed_conditions": "无",
                                     "new_information": "需要确认是否稳定复现"})
        bad = _task(id="R-BAD", retry={"last_failure": ""})
        kinds_ok = [p["kind"] for p in tp.audit_tasks([ok])["problems"]]
        self.assertNotIn("unjustified_retry", kinds_ok)
        kinds_bad = [p["kind"] for p in tp.audit_tasks([bad])["problems"]]
        self.assertIn("unjustified_retry", kinds_bad)

    def test_old_authorization_not_reused_across_sessions(self):  # REG-114
        obj = {"id": "OBJ-1", "environment": "test", "object": "示例项目A", "account": "tester@example",
               "role": "编辑者", "state": "草稿", "prepared_source": "已授权准备脚本",
               "last_verified": "2026-12-26T09:00:00+08:00", "scope": "仅本轮回归",
               "cleanup_responsibility": "测试后删除", "last_verified_evidence": "列表读回快照",
               "affected_by_ops": [], "side_effect_pending": False,
               "invalidated_at": "2026-12-26T10:00:00+08:00",
               "invalidated_reason": "授权已过期，新会话需重新核实"}
        res = br.assess_reuse([obj], {"purpose": "normal", "session": "S-2"})
        self.assertEqual(res["reusable_ids"], [])
        self.assertTrue(res["objects"][0]["reasons"])

    def test_stop_condition_does_not_call_zero_defect_rounds_enough(self):  # REG-120
        queue = {"ready": 2, "acknowledged": 0, "acknowledged_incomplete": 0, "blocked": 0}
        stop = er.evaluate_stop(queue, [5, 0, 0], 2)
        self.assertTrue(stop["stop"])
        self.assertFalse(stop["convergence"])
        self.assertEqual(stop["status"], "further_review_required")
        # ready 队列为空但仍有未处置候选 → 不得停机，也不得当完成
        pending = {"ready": 0, "unprocessed_candidates": 1}
        res = er.evaluate_stop(pending, [1], 2)
        self.assertFalse(res["stop"])
        self.assertEqual(res["status"], "further_review_required")


class BusinessReasoningAndHistoryTests(unittest.TestCase):
    def test_risk_hypothesis_prompts_are_business_judgements_not_templates(self):  # REG-119
        text = (ROOT / "references" / "methodology.md").read_text(encoding="utf-8")
        section = text[text.index("## 风险假设驱动与业务推理"):]
        for needle in ("变更目的", "业务对象", "变化内容", "发生入口", "数据生命周期",
                       "原有行为", "异常风险", "关联影响", "真实判据", "未知部分"):
            self.assertIn(needle, section)
        self.assertIn("不要求每个需求", section)
        self.assertIn("业务对象＋操作＋条件＋可核对结果＋产生依据", section)
        # 业务知识选择只返回候选而非结论
        model = __import__("business_knowledge").load_model(ROOT / "references" / "wenjuanxing-domain-model.md")
        self.assertTrue(model and model["domains"])
        hits = __import__("business_knowledge").select(model, "问卷名称修改后复制问卷备注保留")
        self.assertTrue(hits)
        self.assertFalse(hits[0].get("verdict"))

    def test_ledger_can_be_derived_without_model_reentering_observations(self):  # REG-118
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name)
        cases = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
        case_id = cases["testcases"][0]["id"]
        (ws / "cases.json").write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        (ws / "context.json").write_text(json.dumps(CONTEXT), encoding="utf-8")
        (ws / "evidence").mkdir()
        (ws / "evidence" / "obs.json").write_text("{}", encoding="utf-8")
        record = {"id": "OBS-1", "tc_ref": case_id, "collection_state": "collected",
                  "action_sequence": [{"step": 1, "action": "click", "target": "#save"}],
                  "observed": {"page": {"text": "保存成功"}}, "evidence_paths": ["evidence/obs.json"]}
        rec_path = ws / "collection.jsonl"
        rec_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        out_path = ws / "outcomes.jsonl"
        out_path.write_text(json.dumps({"id": "OBS-1", "hypothesis_outcome": "held"}), encoding="utf-8")
        report, summary = c2l.adapt(ws, ws / "cases.json", rec_path, ws / "context.json",
                                    outcomes_path=out_path, round_id="R1")
        self.assertEqual(report["converted"], 1)
        events = el.read_events(ws / "runs" / "R1")
        self.assertEqual([e["kind"] for e in events], ["BEGIN", "FINISH"])
        self.assertEqual(summary["counts"]["PASS"], 1)

    def test_history_1037937_not_tampered_and_has_ledger_evidence(self):  # E5-03
        doc = (ROOT / "docs" / "砺衡-五批改造落地-v2.10.0-20261225.md").read_text(encoding="utf-8")
        self.assertIn("1037937", doc)
        tests_text = (ROOT / "tests" / "test_closed_loop_stages.py").read_text(encoding="utf-8")
        self.assertIn("1037937", tests_text)

    def test_observation_truncation_flagged_before_claiming_absence(self):  # REG-105
        monitor = (ROOT / "scripts" / "browser_observer.js").read_text(encoding="utf-8")
        self.assertIn("observation_limits", monitor)
        self.assertIn("requires_expansion", monitor)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src = Path(tmp.name) / "obs.json"
        src.write_text("{}", encoding="utf-8")
        payload = {"schemaVersion": "1.0", "status": "observed",
                   "page": {"url": "https://example.test/list", "viewport": {"width": 800, "height": 600}},
                   "findings": [],
                   "observation_limits": {"truncated": True, "requires_expansion": True,
                                          "coverage": {"totalNodes": 500, "scannedNodes": 200, "truncated": True},
                                          "observed_scope": "扫描节点 200/500",
                                          "unobserved_scope": "未扫描节点 300；另有文本/列表被上限截断",
                                          "reason": "存在截断", "items": [{"kind": "list", "limit": 60, "occurrences": 1}]}}
        items = ob.build_items(payload, "https://example.test/list", ["REQ-1"], "tester", src)
        limit_items = [item for item in items if item["id"] == "OBS-observation-limits"]
        self.assertEqual(len(limit_items), 1)
        self.assertEqual(limit_items[0]["status"], "NOT_RUN")
        self.assertIn("展开", limit_items[0]["action"])
        self.assertIn("unobserved_scope", limit_items[0]["observation"])
        payload["observation_limits"] = {"truncated": False, "requires_expansion": False}
        items2 = ob.build_items(payload, "https://example.test/list", ["REQ-1"], "tester", src)
        self.assertFalse([item for item in items2 if item["id"] == "OBS-observation-limits"])


class StepwiseExecutionTests(unittest.TestCase):
    def _tasks(self):
        return [_task(id=f"S-{i}") for i in (1, 2, 3)]

    def test_stepwise_halts_on_mid_step_anomaly_and_keeps_remaining(self):  # E2-03
        ex = tp.StepwiseExecutor(self._tasks())
        first = ex.next_step()
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["step"]["task_id"], "S-1")
        res1 = ex.record("S-1", {"status": "PASS", "evidence": {"ref": "ev-1"}})
        self.assertFalse(res1["halted"])
        second = ex.next_step()
        self.assertEqual(second["step"]["task_id"], "S-2")
        res2 = ex.record("S-2", {"status": "FAIL", "anomaly": True, "reason": "目标区域数据异常",
                                 "evidence": {"ref": "ev-2"}})
        self.assertTrue(res2["halted"])
        self.assertEqual(res2["not_run"], ["S-3"])
        halted = ex.next_step()
        self.assertEqual(halted["status"], "halted")
        with self.assertRaises(ValueError):
            ex.record("S-2", {"status": "PASS", "evidence": {"ref": "overwrite"}})
        late = ex.record("S-3", {"status": "PASS", "evidence": {"ref": "ev-3-late"}})
        self.assertTrue(late["unexpected"])
        summary = ex.summary()
        self.assertEqual(summary["status"], "halted")
        self.assertEqual(summary["halted_at"], "S-2")
        self.assertEqual(summary["executed_ids"], ["S-1", "S-2"])
        self.assertEqual(summary["evidence"]["S-1"], {"ref": "ev-1"})
        self.assertEqual(summary["unexpected_executed"]["S-3"]["recorded_after_halt_at"], "S-2")
        self.assertEqual(summary["progress"]["not_run"], ["S-3"])

    def test_stepwise_stops_on_unexpected_signals_and_permit_change(self):  # E2-03
        for key in ("new_entry", "object_changed", "result_unknown", "page_changed",
                    "evidence_conflict"):
            ex = tp.StepwiseExecutor(self._tasks())
            ex.next_step()
            ex.record("S-1", {"status": "PASS", "evidence": {"ref": "a"}})
            ex.next_step()
            if key == "result_unknown":
                outcome = {"reason": "未取得结果"}
            elif key in ("object_changed", "new_entry"):
                outcome = {"status": "PASS", key: True, "reason": "现场信号：" + key,
                           "evidence": {"ref": "b"}}
            else:
                outcome = {"status": "PASS", key: True, "evidence": {"ref": "b"}}
            res = ex.record("S-2", outcome)
            self.assertTrue(res["halted"], key)
            self.assertEqual(ex.summary()["not_run"], ["S-3"], key)
        tasks = self._tasks()
        ex = tp.StepwiseExecutor(tasks)
        ex.next_step()
        tasks[0]["authorization"] = {"tier": "readonly", "decision": "denied"}
        blocked = ex.next_step()
        self.assertEqual(blocked["status"], "halted")
        self.assertEqual(blocked["halt"]["code"], "permit_changed")
        self.assertEqual(blocked["not_run"], ["S-1", "S-2", "S-3"])

    def test_stepwise_same_page_multiple_fields_independent(self):  # E2-03/REG-107
        ex = tp.StepwiseExecutor([_task(id="S-1"), _task(id="S-2")])
        ex.next_step()
        res = ex.record("S-1", {
            "status": "FAIL", "anomaly": True, "reason": "备注被清空",
            "field_checks": [{"field": "名称", "matched": True, "actual": "新名称"},
                             {"field": "备注", "matched": False, "actual": ""}],
            "evidence": {"ref": "ev-fields"}})
        self.assertTrue(res["halted"])
        self.assertEqual([c["field"] for c in ex.results["S-1"]["field_checks"]], ["名称", "备注"])
        self.assertEqual(ex.summary()["not_run"], ["S-2"])

    def test_stepwise_cli_persists_and_halts_across_process_calls(self):  # E2-03
        """运行入口：纯提示词宿主通过 CLI 跨进程逐步执行；异常即停、结果不可覆盖。"""
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tasks_path = tmp / "tasks.json"
            tasks_path.write_text(json.dumps(self._tasks(), ensure_ascii=False), encoding="utf-8")
            state = tmp / "stepwise-state.json"

            def call(argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = tp.main(["stepwise"] + argv)
                return code, (json.loads(out.getvalue()) if code == 0 else json.loads(err.getvalue()))

            code, first = call(["init", "--tasks", str(tasks_path), "--state", str(state)])
            self.assertEqual(code, 0)
            self.assertEqual(first["status"], "running")
            code, dup_init = call(["init", "--tasks", str(tasks_path), "--state", str(state)])
            self.assertEqual(code, 2)
            self.assertIn("error", dup_init)
            code, step1 = call(["next", "--state", str(state)])
            self.assertEqual((code, step1["status"], step1["step"]["task_id"]), (0, "ready", "S-1"))
            code, rec1 = call(["record", "--state", str(state), "--task-id", "S-1",
                               "--outcome", json.dumps({"status": "PASS", "evidence": {"ref": "ev-1"}})])
            self.assertEqual(code, 0)
            self.assertFalse(rec1["halted"])
            code, step2 = call(["next", "--state", str(state)])
            self.assertEqual(step2["step"]["task_id"], "S-2")
            code, rec2 = call(["record", "--state", str(state), "--task-id", "S-2",
                               "--outcome", json.dumps({"status": "FAIL", "anomaly": True,
                                                        "reason": "目标区域数据异常",
                                                        "evidence": {"ref": "ev-2"}})])
            self.assertEqual(code, 0)
            self.assertTrue(rec2["halted"])
            self.assertEqual(rec2["not_run"], ["S-3"])
            code, halted = call(["next", "--state", str(state)])
            self.assertEqual(halted["status"], "halted")
            code, summary = call(["summary", "--state", str(state)])
            self.assertEqual(summary["halted_at"], "S-2")
            self.assertEqual(summary["executed_ids"], ["S-1", "S-2"])
            self.assertEqual(summary["not_run"], ["S-3"])
            code, overwrite = call(["record", "--state", str(state), "--task-id", "S-2",
                                    "--outcome", json.dumps({"status": "PASS"})])
            self.assertEqual(code, 2)
            self.assertIn("覆盖", overwrite["error"])

    def test_stepwise_no_eligible_steps_is_not_completed(self):
        """无步骤进入计划（空任务/全部被筛掉）不得输出 completed 误导宿主停机。"""
        ex = tp.StepwiseExecutor([_task(id="W-1", requires_write=True)])
        summary = ex.summary()
        self.assertEqual(summary["status"], "no_eligible_steps")
        self.assertEqual(summary["executed_ids"], [])
        self.assertIn("W-1", summary["remaining_ready_ids"])
        self.assertFalse(summary["progress"]["batch_complete"])
        empty = tp.StepwiseExecutor([]).summary()
        self.assertEqual(empty["status"], "no_eligible_steps")

    def test_stepwise_refuses_authorized_missing_gate_or_precondition(self):
        """next_step 只为 executable 出步；authorized（缺闸门/前置）必须 halted 并保留未执行。"""
        for label, override, expect in (
                ("gate", {"gate": {"passed": False}}, "阶段闸门未通过"),
                ("precondition", {"precondition": {"satisfied": False}}, "前置条件未满足")):
            with self.subTest(label=label):
                task = _task(id="S-AUTH", **override)
                self.assertEqual(tp.classify_permit(task)["state"], "authorized")
                ex = tp.StepwiseExecutor([task])
                result = ex.next_step()
                self.assertEqual(result["status"], "halted")
                self.assertEqual(result["halt"]["code"], "permit_changed")
                self.assertEqual(result["not_run"], ["S-AUTH"])
                self.assertIn(expect, result["halt"]["reason"])
                self.assertEqual(result["halt"]["permit"]["state"], "authorized")
                self.assertIn(label, result["halt"]["permit"]["missing"])
                summary = ex.summary()
                self.assertEqual(summary["executed_ids"], [])
                self.assertEqual(summary["not_run"], ["S-AUTH"])
                self.assertNotEqual(summary["status"], "completed")


class StrategyReviewTests(unittest.TestCase):
    def _snapshot(self):
        return {
            "requirement_entries": ["编辑页", "列表"],
            "tested_entries": ["编辑页"],
            "planned_tasks": [
                {"id": "T-1", "source": "formal", "risk": "low", "cost": 1, "status": "done"},
                {"id": "T-2", "source": "formal", "risk": "high", "priority": "P0", "cost": 3,
                 "status": "pending", "defer_count": 3}],
            "rounds_run": 3,
            "observed_anomalies": [{"id": "A-1", "investigated": False, "disposition": "open"}],
        }

    def test_five_strategy_gaps_trigger_review_instead_of_finish(self):  # E4-02
        review = er.review_strategy(self._snapshot())
        codes = {item["code"] for item in review["signals"]}
        self.assertEqual(codes, set(er.STRATEGY_SIGNAL_TEXT))
        self.assertTrue(review["strategy_review_required"])
        self.assertTrue(review["inputs_complete"])
        stop = er.evaluate_stop({"ready": 0, "acknowledged": 0, "blocked": 0}, [], strategy=review)
        self.assertFalse(stop["stop"])
        self.assertEqual(stop["code"], "strategy_review_required")
        self.assertEqual(stop["status"], "further_review_required")
        ok_review = er.review_strategy({
            "requirement_entries": ["编辑页", "列表"],
            "tested_entries": ["编辑页", "列表", "统计页"],
            "planned_tasks": [
                {"id": "T-1", "source": "formal", "risk": "low", "status": "done"},
                {"id": "T-2", "source": "exploration", "risk": "medium", "status": "done"}],
            "rounds_run": 5, "observed_anomalies": []})
        self.assertFalse(ok_review["strategy_review_required"])
        stop2 = er.evaluate_stop({"ready": 0, "acknowledged": 0, "blocked": 0}, [],
                                 strategy=ok_review)
        self.assertTrue(stop2["stop"])
        self.assertEqual(stop2["code"], "queue_empty")

    def test_missing_strategy_inputs_are_unchecked_not_clean(self):  # E4-02
        review = er.review_strategy({})
        self.assertFalse(review["strategy_review_required"])
        self.assertFalse(review["inputs_complete"])
        self.assertTrue(review["unchecked"])
        self.assertIn("不完整", review["recommendation"])

    def test_first_strategy_gap_is_review_not_unresolved(self):
        """首次缺口只给一次复盘机会；旧调用不传历史不得按 [0,0] 直接判未解决。"""
        gap = {"strategy_review_required": True,
               "signals": [{"code": "only_direct_entries"}]}
        first = er.evaluate_stop({"ready": 0, "acknowledged": 0, "blocked": 0},
                                 [0, 0], 2, strategy=gap)
        self.assertEqual(first["code"], "strategy_review_required")
        self.assertFalse(first["stop"])
        self.assertEqual(first["zero_rounds"], 1)
        self.assertEqual(first["checked_signals"], ["only_direct_entries"])
        legacy = er.evaluate_stop({"ready": 0}, [0, 0], 2,
                                  strategy={"strategy_review_required": True})
        self.assertEqual(legacy["code"], "strategy_review_required")

    def test_same_signal_streak_switch_progress_and_invalid_boundaries(self):
        """只累计连续、有效、零新增执行的同一信号；A换B或A+B→B+C→C 不拼成连续。"""
        same_code = "no_planned_exploration"
        same = {"strategy_review_required": True, "signals": [{"code": same_code}]}
        prev_same = [{"new_executions": 0, "products_invalid": False,
                      "strategy_codes": [same_code]}]
        unresolved = er.evaluate_stop({"ready": 0}, [0], 2, strategy=same,
                                      previous_rounds=prev_same)
        self.assertTrue(unresolved["stop"])
        self.assertEqual(unresolved["code"], "strategy_review_unresolved")
        self.assertFalse(unresolved["convergence"])
        self.assertEqual(unresolved["unresolved_signals"], [same_code])
        self.assertEqual(unresolved["zero_rounds"], 2)

        switched = {"strategy_review_required": True,
                    "signals": [{"code": "only_direct_entries"}]}
        after_switch = er.evaluate_stop({"ready": 0}, [0], 2, strategy=switched,
                                        previous_rounds=prev_same)
        self.assertEqual(after_switch["code"], "strategy_review_required")
        self.assertFalse(after_switch["stop"])
        self.assertEqual(after_switch["zero_rounds"], 1)

        # A+B → B+C → 当前只有 C：C 实际只连续 2 轮，不得推断为 3 轮
        prev_three = [
            {"new_executions": 0, "products_invalid": False,
             "strategy_codes": ["only_direct_entries", "no_planned_exploration"]},
            {"new_executions": 0, "products_invalid": False,
             "strategy_codes": ["no_planned_exploration", "anomaly_untraced"]},
        ]
        cur_c = {"strategy_review_required": True,
                 "signals": [{"code": "anomaly_untraced"}]}
        three = er.evaluate_stop({"ready": 0}, [0], 3, strategy=cur_c,
                                 previous_rounds=prev_three)
        self.assertEqual(three["code"], "strategy_review_required")
        self.assertEqual(three["zero_rounds"], 2)

        progressed = er.evaluate_stop(
            {"ready": 0}, [0], 2, strategy=same,
            previous_rounds=[{"new_executions": 1, "products_invalid": False,
                              "strategy_codes": [same_code]}])
        self.assertEqual(progressed["code"], "strategy_review_required")
        invalid = er.evaluate_stop(
            {"ready": 0}, [0], 2, strategy=same,
            previous_rounds=[{"new_executions": 0, "products_invalid": True,
                              "strategy_codes": [same_code]}])
        self.assertEqual(invalid["code"], "strategy_review_required")

    def test_missing_strategy_history_not_inherited_and_hard_stops_win(self):
        gap = {"strategy_review_required": True,
               "signals": [{"code": "anomaly_untraced"}]}
        old_record = [{"new_executions": 0, "products_invalid": False}]
        self.assertEqual(er.evaluate_stop({"ready": 0}, [0], 2, strategy=gap,
                                          previous_rounds=old_record)["code"],
                         "strategy_review_required")
        no_snapshot_record = [{"new_executions": 0, "products_invalid": False,
                               "strategy_codes": None}]
        self.assertEqual(er.evaluate_stop({"ready": 0}, [0], 2, strategy=gap,
                                          previous_rounds=no_snapshot_record)["code"],
                         "strategy_review_required")
        same_prev = [{"new_executions": 0, "products_invalid": False,
                      "strategy_codes": ["anomaly_untraced"]}]
        budget = er.evaluate_stop({"ready": 0}, [0], 2, {"exhausted": True},
                                  strategy=gap, previous_rounds=same_prev)
        self.assertEqual(budget["code"], "budget_exhausted")
        threshold_one = er.evaluate_stop({"ready": 0}, [0], 1, strategy=gap)
        self.assertEqual(threshold_one["code"], "strategy_review_unresolved")
        self.assertTrue(threshold_one["stop"])

    def test_unchecked_snapshot_after_history_gap_is_not_completed(self):
        """历史已有未消除缺口：本轮缺快照/输入不完整时不得按 queue_empty 报完成。"""
        history = [{"new_executions": 0, "products_invalid": False,
                    "strategy_codes": ["only_direct_entries"]}]
        queue = {"ready": 0, "acknowledged": 0, "blocked": 0}
        unchecked = er.evaluate_stop(queue, [0], 2, strategy=None, previous_rounds=history)
        self.assertFalse(unchecked["stop"])
        self.assertEqual(unchecked["code"], "strategy_review_required")
        self.assertFalse(unchecked["convergence"])
        self.assertEqual(unchecked["status"], "further_review_required")
        self.assertTrue(unchecked["strategy_unchecked"])
        self.assertEqual(unchecked["unresolved_signals"], ["only_direct_entries"])
        bounded = er.evaluate_stop(queue, [0, 0], 2, strategy=None, previous_rounds=history)
        self.assertTrue(bounded["stop"])
        self.assertEqual(bounded["code"], "strategy_review_unresolved")
        self.assertFalse(bounded["convergence"])
        self.assertNotEqual(bounded["status"], "completed")
        partial = er.evaluate_stop(queue, [0], 2, strategy=er.review_strategy({}),
                                   previous_rounds=history)
        self.assertEqual(partial["code"], "strategy_review_required")
        self.assertFalse(partial["convergence"])
        # 完整核对且无缺口才视为已解决
        clean = er.review_strategy({
            "requirement_entries": ["编辑页", "列表"],
            "tested_entries": ["编辑页", "列表", "统计页"],
            "planned_tasks": [
                {"id": "T-1", "source": "formal", "status": "done"},
                {"id": "T-2", "source": "exploration", "status": "done"}],
            "observed_anomalies": []})
        self.assertTrue(clean["inputs_complete"])
        resolved = er.evaluate_stop(queue, [0], 2, strategy=clean, previous_rounds=history)
        self.assertEqual(resolved["code"], "queue_empty")
        self.assertTrue(resolved["convergence"])
        self.assertEqual(resolved["status"], "completed")

    def test_over_exploration_guard_refuses_cost_and_zero_defect_basis(self):  # E4-03/REG-120
        cost_only = er.assess_deprioritization(
            {"id": "D-1", "mandatory": True, "cost_high": True, "basis": ["cost"]})
        self.assertFalse(cost_only["deprioritize"])
        self.assertIn("cost", [r["code"] for r in cost_only["rejected_basis"]])
        no_defect = er.assess_deprioritization({"id": "D-2", "no_defects_found": True})
        self.assertFalse(no_defect["deprioritize"])
        self.assertIn("no_defects_found", [r["code"] for r in no_defect["rejected_basis"]])
        valid = er.assess_deprioritization({"id": "D-3", "new_info_count": 0, "checked_rounds": 2})
        self.assertTrue(valid["deprioritize"])
        self.assertEqual(valid["accepted_basis"][0]["code"], "no_new_information")
        deferred = er.assess_deprioritization(
            {"id": "D-4", "mandatory": True,
             "higher_priority_risks": [{"id": "R-1", "executable": True}]})
        self.assertTrue(deferred["deprioritize"])
        self.assertTrue(deferred["deferred_not_dropped"])


class BusinessRelationDiscoveryTests(unittest.TestCase):
    def test_relations_keep_all_sources_and_never_claim_verified_dependency(self):  # E1-02
        facts = {
            "requirement": {"object": "问卷", "action": "复制", "entry": "列表",
                            "condition": "复制问卷时", "checkable_result": "复制后的名称与备注符合预期",
                            "basis": "需求原文：复制问卷"},
            "page_entries": [{"object": "问卷", "entry": "列表", "action": "复制",
                              "condition": "复制问卷时", "checkable_result": "复制后的名称与备注符合预期"}],
            "data_changes": [{"object": "问卷备注", "field": "备注", "after": "新备注"}],
            "product_knowledge": [
                {"title": "问卷编辑器", "entries": ["编辑页"], "surface": "题目编辑"},
                {"title": "问卷编辑器", "entries": ["复制入口"], "surface": "复制",
                 "confirmed": True, "evidence": "已确认产品文档 v1"}],
            "historical_defects": [{"pattern": "复制后备注丢失", "object": "问卷备注",
                                    "entry": "复制入口"}],
            "observed_states": [{"object": "问卷", "state": "复制进行中", "entry": "列表"}],
            "change": "问卷名称修改",
        }
        result = bk.discover_relations(facts)
        self.assertTrue(result["relations"])
        for row in result["relations"]:
            self.assertFalse(row["verified_dependency"])
            self.assertTrue(row["sources"])
            self.assertTrue(row["basis"])
            for field in ("object", "action", "condition", "checkable_result", "basis"):
                self.assertTrue(row.get(field) is not None)
        merged = [r for r in result["relations"]
                  if r["object"] == "问卷" and r["action"] == "复制" and r["entry"] == "列表"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(set(merged[0]["sources"]), {"requirement", "page_entries"})
        self.assertGreaterEqual(len(merged[0]["basis"]), 2)
        self.assertTrue(result["generic_reminders"])
        self.assertTrue(all(x["sources"] == ["general_lifecycle"]
                            and x["applicability"] == "reminder_only"
                            for x in result["generic_reminders"]))
        knowledge = [r for r in result["relations"] if "product_knowledge" in r["sources"]]
        self.assertTrue(any(r["applicability"] == "confirmed" for r in knowledge))
        self.assertTrue(any(r["applicability"] == "to_confirm" for r in knowledge))
        self.assertEqual(result["sources_missing"], [])

    def test_missing_sources_disclosed_not_inferred(self):  # E1-02
        partial = bk.discover_relations({"requirement": "修改问卷名称后重新进入应保留"})
        self.assertEqual({m["source"] for m in partial["sources_missing"]},
                         {"page_entries", "data_changes", "product_knowledge",
                          "historical_defects", "observed_states"})
        self.assertTrue(partial["relations"])
        self.assertTrue(all(r["applicability"] == "to_confirm" for r in partial["relations"]))


if __name__ == "__main__":
    unittest.main()
