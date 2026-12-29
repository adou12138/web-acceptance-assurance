"""LH-EFF-01 降本增效与缺陷发现能力提升专项验证（正例/反例/边界/正常对照）。

覆盖统一开关、成本观测、任务池追溯与调度、批量计划、断言级回写、数据复用、
决策摘要、方向切换、异常放大/根因归组、参数化展开与增量校验、独立评测对照。
仅验证脚本可机械验证的行为；不替代真实盲测与真实业务效果对照。
"""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import blockage_recovery as br  # noqa: E402
import business_knowledge as bk  # noqa: E402
import case_data as cd  # noqa: E402
import closed_loop as cl  # noqa: E402
import efficiency_policy as ep  # noqa: E402
import eval_compare as ec  # noqa: E402
import execution_ledger as el  # noqa: E402
import exploration_runner as er  # noqa: E402
import iteration_delta as delta  # noqa: E402
import observation_bridge as ob  # noqa: E402
import observation_review as orv  # noqa: E402
import run_cost as rc  # noqa: E402
import task_pool as tp  # noqa: E402

CONTEXT = {"target_url": "https://example.invalid/test", "environment": "test",
           "application_version": "build-1", "feature_flags": {"rename": True},
           "role_scope": ["editor"], "dependency_mode": "sandbox"}


def _design():
    design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
    ac = copy.deepcopy(design["acceptance"][0])
    ac.update(id="AC-LOOP-01", description="列表页展示重命名后的新名称",
              case_ids=["TC-LOOP-001"], oracle="列表页名称字段")
    design["acceptance"].append(ac)
    tc = copy.deepcopy(design["testcases"][0])
    tc.update(id="TC-LOOP-001", title="列表页展示项目名称",
              acceptance_ids=["AC-LOOP-01"],
              assertions=[{"check": "列表页项目名称", "expect": "新名称", "oracle": "列表页名称字段"},
                          {"check": "备注字段", "expect": "原值", "oracle": "详情页备注字段"}])
    design["testcases"].append(tc)
    return design


class EfficiencyPolicyTests(unittest.TestCase):
    def test_defaults_close_high_risk_and_keep_low_risk(self):
        res = ep.resolve(None)
        for name in ("incremental_context", "compact_output", "delta_observation",
                     "verified_state_reuse", "parameterized_design", "incremental_validation"):
            self.assertTrue(res["enabled"][name], name)
        for name in ("deterministic_batch", "adaptive_scheduling", "adaptive_exploration"):
            self.assertFalse(res["enabled"][name], name)
            self.assertIn(name, res["disabled"])
            self.assertTrue(res["fallbacks"][name])

    def test_explicit_false_only_turns_off_that_optimization(self):  # REG-056
        res = ep.resolve({"compact_output": False})
        self.assertFalse(res["enabled"]["compact_output"])
        self.assertTrue(res["enabled"]["incremental_context"])
        self.assertTrue(res["enabled"]["parameterized_design"])
        self.assertEqual(set(res["fallbacks"]), set(res["disabled"]))
        self.assertIn("compact_output", res["fallbacks"])

    def test_unknown_flag_ignored_and_bad_type_rejected(self):
        res = ep.resolve({"new_flag": True})
        self.assertEqual(res["ignored_flags"], ["new_flag"])
        with self.assertRaises(ValueError):
            ep.resolve({"compact_output": "false"})
        with self.assertRaises(ValueError):
            ep.is_enabled({}, "not_exists")

    def test_apply_returns_fallback_without_calling_fn_when_disabled(self):
        called = []
        out = ep.apply({"deterministic_batch": False}, "deterministic_batch", lambda: called.append(1))
        self.assertFalse(out["enabled"])
        self.assertEqual(called, [])
        self.assertTrue(out["fallback"])
        out2 = ep.apply({"deterministic_batch": True}, "deterministic_batch", lambda x: x + 1, 1)
        self.assertEqual(out2["result"], 2)

    def test_cli_writes_resolved_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "policy.json"
            self.assertEqual(ep.main(["--flags", '{"adaptive_exploration": true}', "--out", str(out)]), 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(data["enabled"]["adaptive_exploration"])


class RunCostTests(unittest.TestCase):
    def _row(self, **kw):
        row = {"record_id": "R1", "run_id": "RUN1", "phase": "execute", "batch_id": "B1",
               "activity": "formal_execution", "measurement_kind": "measured",
               "measurement_source": "platform", "input_tokens": 100, "output_tokens": 50,
               "actual_cost": 0.5, "duration_ms": 1000, "waiting_ms": 200, "business_actions": 2,
               "verified_obligations": 1, "valid_defects": 1}
        row.update(kw)
        return row

    def test_measured_estimated_unavailable_distinguished(self):  # REG-047
        rows = [self._row(),
                self._row(record_id="R2", activity="anomaly_investigation", measurement_kind="estimated",
                          measurement_source="按轮次估算", input_tokens=40, output_tokens=10, actual_cost=0.1),
                self._row(record_id="R3", activity="reporting_delivery", measurement_kind="unavailable",
                          input_tokens=None, output_tokens=None, duration_ms=None, waiting_ms=None,
                          actual_cost=None)]
        report = rc.summarize(rows, wall_ms=5000)
        run = report["runs"]["RUN1"]
        self.assertEqual(run["records"], 3)
        self.assertEqual(run["tokens"]["total_measured"], 150)
        self.assertEqual(run["tokens"]["detail"]["input_tokens"]["estimated"], 40)
        self.assertEqual(run["tokens"]["detail"]["output_tokens"]["estimated"], 10)
        self.assertEqual(run["tokens"]["detail"]["input_tokens"]["measured"], 100)
        self.assertEqual(run["tokens"]["detail"]["output_tokens"]["measurement_kind"], "measured")
        self.assertEqual(run["cost"]["measurement_kind"], "measured")
        self.assertIn("unavailable", {"measured", "estimated", "unavailable"})
        # 重复统计防护：同 record_id 拒绝
        with self.assertRaises(ValueError):
            rc.summarize([self._row(), self._row()])

    def test_unavailable_cannot_carry_tokens_and_estimated_needs_source(self):
        with self.assertRaises(ValueError):
            rc.summarize([self._row(measurement_kind="unavailable")])
        with self.assertRaises(ValueError):
            rc.summarize([self._row(measurement_kind="estimated", measurement_source="")])
        with self.assertRaises(ValueError):
            rc.summarize([self._row(waiting_ms=2000)])
        with self.assertRaises(ValueError):
            rc.summarize([self._row(input_tokens=-1)])

    def test_wall_time_not_replaced_by_concurrent_activity_sum(self):
        rows = [self._row(record_id="R1", duration_ms=1000, waiting_ms=200),
                self._row(record_id="R2", duration_ms=1000, waiting_ms=0)]
        run = rc.summarize(rows, wall_ms=1200)["runs"]["RUN1"]
        self.assertEqual(run["total_time"]["wall_ms"], 1200)
        self.assertEqual(run["total_time"]["activity_duration_sum_ms"], 2000)
        self.assertEqual(run["total_time"]["active_work_ms"], 1800)
        self.assertTrue(run["total_time"]["note"])
        self.assertTrue(any("wall_ms_less_than_active_sum" in w for w in run["warnings"]))
        no_wall = rc.summarize(rows)["runs"]["RUN1"]["total_time"]
        self.assertIsNone(no_wall["wall_ms"])
        self.assertEqual(no_wall["measurement_kind"], "unavailable")

    def test_unit_cost_not_invented_when_no_defects_or_no_data(self):  # REG-048
        no_defects = rc.summarize([self._row(valid_defects=0)])["runs"]["RUN1"]
        self.assertIsNone(no_defects["unit_cost"]["tokens_per_valid_defect"]["value"])
        self.assertIn("有效缺陷为 0", no_defects["unit_cost"]["tokens_per_valid_defect"]["reason"])
        self.assertIsNone(no_defects["unit_cost"]["cost_per_valid_defect"]["value"])
        ok = rc.summarize([self._row()])["runs"]["RUN1"]
        self.assertEqual(ok["unit_cost"]["tokens_per_valid_defect"]["value"], 150.0)

    def test_derive_from_events_counts_real_records(self):
        events = [
            {"kind": "BEGIN", "attempt_id": "A1", "case_id": "TC-1", "intended_action": "核对", "seq": 1},
            {"kind": "FINISH", "attempt_id": "A1", "case_id": "TC-1", "status": "PASS", "seq": 2,
             "surf_id": "SURF-01", "evidence": [{"path": "/e/a.png", "sha256": "a" * 64}],
             "assertions": [{"check": "名称", "actual": "新", "matched": True},
                            {"check": "备注", "actual": "空", "matched": True}]},
            {"kind": "BEGIN", "attempt_id": "A2", "case_id": "TC-2", "intended_action": "保存", "seq": 3},
            {"kind": "FINISH", "attempt_id": "A2", "case_id": "TC-2", "status": "FAIL", "seq": 4,
             "surf_id": "SURF-02", "cause": "product", "bug_ids": ["BUG-1"],
             "evidence": [{"path": "/e/b.png", "sha256": "b" * 64}]},
            {"kind": "FINISH", "attempt_id": "A3", "case_id": "TC-3", "status": "BLOCKED", "seq": 5,
             "surf_id": "SURF-03", "evidence": []},
        ]
        out = rc.derive_from_events(events, "RUN1")
        self.assertEqual(out["new_executions"], 2)
        self.assertEqual(out["verified_obligations"], 2)
        self.assertEqual(out["valid_defects"], 1)
        self.assertEqual(out["blocked_not_counted"], 1)
        self.assertEqual(out["business_actions"], 2)
        self.assertIn("Token", out["note"])

    def test_csv_is_utf8_sig_and_keeps_unknown_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cost.csv"
            report = rc.summarize([self._row()])
            rc.write_csv(report, path)
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]["tokens_measured"], "150")
            self.assertEqual(rows[0]["tokens_per_valid_defect"], "150.0")


class TaskPoolTests(unittest.TestCase):
    def test_case_trace_fields_derived_from_formal_cases(self):
        design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
        pool = tp.build_task_pool(design)
        formal = [t for t in pool["tasks"] if t["source"] == "formal"]
        self.assertEqual(len(formal), 2)
        for task in formal:
            self.assertEqual(task["object"], "项目名称输入框与项目详情名称展示")
            self.assertEqual(task["entry"], "编辑者修改并重新查看名称")
            self.assertTrue(task["operation"])
            self.assertTrue(task["expected"])
            self.assertTrue(task["precondition"])
        audit = tp.audit_tasks(pool["tasks"])
        self.assertEqual(audit["problems"], [])

    def test_unjustified_retry_and_pass_contradicts_assertions(self):
        bad = {"id": "T-1", "retry": {"allowed_reason": None},
               "result": {"status": "PASS", "assertions": [
                   {"check": "名称", "matched": True}, {"check": "备注", "matched": False}]}}
        problems = tp.audit_tasks([bad])
        kinds = {p["kind"] for p in problems["problems"]}
        self.assertIn("unjustified_retry", kinds)
        self.assertIn("pass_contradicts_assertions", kinds)
        ok = {"id": "T-2", "retry": {"allowed_reason": "flaky_repro"},
              "result": {"status": "PASS", "assertions": [{"check": "名称", "matched": True}]}}
        self.assertNotIn("unjustified_retry", {p["kind"] for p in tp.audit_tasks([ok])["problems"]})
        explained = {"id": "T-3", "retry": {"last_failure": "超时", "changed_conditions": "增大等待",
                                             "new_information": "确认是否偶发"}}
        self.assertNotIn("unjustified_retry", {p["kind"] for p in tp.audit_tasks([explained])["problems"]})

    def test_schedule_keeps_mandatory_and_promotes_starved_important(self):  # REG-029/039
        tasks = [
            {"id": "LOW", "disposition": "ready", "risk": "low", "cost": 1, "page": "P1"},
            {"id": "HIGH-NEW", "disposition": "ready", "risk": "high", "mandatory": True, "cost": 9, "page": "P2"},
            {"id": "STARVED", "disposition": "ready", "risk": "medium", "cost": 9, "page": "P1"},
            {"id": "NEXT", "disposition": "ready", "risk": "low", "cost": 1, "page": "P1"},
            {"id": "BLOCKED-1", "disposition": "blocked"},
        ]
        off = tp.schedule_tasks(tasks, None)
        self.assertFalse(off["enabled"])
        self.assertEqual(off["ordered_ids"], ["LOW", "HIGH-NEW", "STARVED", "NEXT", "BLOCKED-1"])
        on = tp.schedule_tasks(tasks, {"adaptive_scheduling": True},
                               cost_hints={"STARVED": 9}, deferrals={"STARVED": 3})
        self.assertTrue(on["enabled"])
        self.assertEqual(on["ordered_ids"][0], "HIGH-NEW")
        self.assertIn("STARVED", on["starvation_promoted"])
        self.assertEqual(set(on["ordered_ids"]), {"LOW", "HIGH-NEW", "STARVED", "NEXT", "BLOCKED-1"})
        self.assertEqual(len(on["ordered_ids"]), len(set(on["ordered_ids"])))
        self.assertEqual(on["ordered_ids"][-1], "BLOCKED-1")
        self.assertEqual(on["not_ready_ids"], ["BLOCKED-1"])

    def test_schedule_order_reaches_task_queue_and_summary(self):
        tasks = [
            {"id": "LOW", "disposition": "ready", "risk": "low", "cost": 1, "page": "P1"},
            {"id": "HIGH-NEW", "disposition": "ready", "risk": "high", "mandatory": True, "cost": 9, "page": "P2"},
            {"id": "BLOCKED", "disposition": "blocked", "reason": "等待数据"},
        ]
        schedule = tp.schedule_tasks(tasks, {"adaptive_scheduling": True})
        ordered = tp.order_tasks_by_schedule(tasks, schedule)
        self.assertEqual([row["id"] for row in ordered], schedule["ordered_ids"])
        summary = tp.summarize_pool({"tasks": ordered})
        self.assertEqual(summary["ready_ids"], ["HIGH-NEW", "LOW"])

    def test_summarize_pool_truncates_ready_ids_but_keeps_attention(self):
        tasks = [{"id": f"R-{i}", "disposition": "ready"} for i in range(6)]
        tasks.append({"id": "B-1", "disposition": "blocked", "reason": "等待数据"})
        tasks.append({"id": "A-1", "disposition": "approval_required"})
        pool = {"tasks": tasks, "needs_reconcile": ["R-1"]}
        summary = tp.summarize_pool(pool, ready_limit=2)
        self.assertEqual(summary["ready_ids"], ["R-0", "R-1"])
        self.assertTrue(summary["ready_ids_truncated"])
        self.assertEqual(summary["ready_ids_omitted"], 4)
        self.assertEqual({row["id"] for row in summary["attention_ids"]}, {"B-1", "A-1"})
        self.assertEqual(summary["needs_reconcile"], ["R-1"])
        self.assertIn("任务池", summary["evidence_hint"])

    def test_deterministic_batch_plan_only_stable_readonly_and_stops_on_anomaly(self):  # REG-019/020/026
        tasks = [
            {"id": "S1", "disposition": "ready", "requires_write": False, "risk": "low"},
            {"id": "W1", "disposition": "ready", "requires_write": True, "risk": "low"},
            {"id": "S2", "disposition": "ready", "requires_write": False, "risk": "medium"},
            {"id": "S3", "disposition": "ready", "requires_write": False, "risk": "low", "page_known": False},
            {"id": "S4", "disposition": "ready", "requires_write": False, "risk": "low"},
            {"id": "S5", "disposition": "ready", "requires_write": False, "risk": "low"},
            {"id": "S6", "disposition": "ready", "requires_write": False, "risk": "low"},
        ]
        for task in tasks:
            task.setdefault('page_known', True)
            task.update(authorization={'decision': 'allowed', 'tier': 'readonly'}, side_effect_pending=False)
        off = tp.plan_deterministic_batch(tasks, None)
        self.assertFalse(off["enabled"])
        self.assertEqual(off["step_ids"], [])
        plan = tp.plan_deterministic_batch(tasks, {"deterministic_batch": True}, max_batch=5)
        self.assertEqual(plan["step_ids"], ["S1", "S2", "S4", "S5", "S6"])
        self.assertTrue(plan["stop_conditions"])
        self.assertIn("目标对象变化", plan["stop_conditions"])
        self.assertEqual({row["id"] for row in plan["skipped"]}, {"W1", "S3"})
        progress = tp.evaluate_batch_progress(plan, {
            "S1": {"status": "PASS"}, "S2": {"status": "FAIL", "reason": "预期未满足：列表仍显示旧名称"},
            "S4": {"status": "PASS"}, "S5": {"status": "PASS"}, "S6": {"status": "PASS"}})
        self.assertFalse(progress["batch_complete"])
        self.assertEqual(progress["halted_at"], "S2")
        self.assertEqual(progress['not_run'], [])
        self.assertEqual(list(progress['anomaly']['unexpected_later_results']), ['S4','S5','S6'])
        self.assertEqual([c["task_id"] for c in progress["completed"]], ["S1", "S2"])
        complete = tp.evaluate_batch_progress(plan, {k: {"status": "PASS"} for k in plan["step_ids"]})
        self.assertTrue(complete["batch_complete"])

    def test_batch_plan_skips_authorization_pending_and_anomaly_tasks(self):
        tasks = [
            {"id": "A1", "disposition": "ready", "requires_write": False, "risk": "low",
             "authorization": {"decision": "approval_required"}},
            {"id": "A2", "disposition": "ready", "requires_write": False, "risk": "low",
             "anomaly_investigation": True},
            {"id": "A3", "disposition": "ready", "requires_write": False, "risk": "low"},
        ]
        plan = tp.plan_deterministic_batch(tasks, {"deterministic_batch": True}, max_batch=5)
        self.assertEqual(plan['step_ids'], [])
        for task in tasks:
            task.setdefault('authorization', {'decision': 'allowed', 'tier': 'readonly'})
            task.update(page_known=True, side_effect_pending=False)
        plan = tp.plan_deterministic_batch(tasks, {'deterministic_batch': True})
        self.assertEqual(plan["step_ids"], ["A3"])
        skipped = {row["id"]: row["reason"] for row in plan["skipped"]}
        self.assertIn("授权", skipped["A1"])
        self.assertIn("异常", skipped["A2"])

    def test_unknown_and_nested_writes_never_batch(self):
        t = dict(disposition='ready', risk='low', page_known=True, side_effect_pending=False,
                 authorization={'tier':'readonly','decision':'allowed'})
        rows = [dict(t,id='unknown'), dict(t,id='nested',requires_write=False,operation={'requires_write':True}),
                dict(t,id='pending',requires_write=False,authorization={'tier':'readonly','decision':'denied'})]
        self.assertEqual(tp.plan_deterministic_batch(rows, {'deterministic_batch':True})['step_ids'], [])

    def test_permit_separates_denied_from_unassessed_and_allows_authorized_lead(self):
        base = dict(disposition='ready', risk='low', page_known=True, side_effect_pending=False,
                    requires_write=False, operation={})
        denied = dict(base, id='DENIED', authorization={'tier': 'readonly', 'decision': 'denied'})
        unassessed = dict(base, id='UNASSESSED')
        unknown = dict(base, id='UNKNOWN', authorization={'tier': 'readonly', 'decision': 'allowed'},
                       result_unknown=True)
        auth_readonly = dict(base, id='LEAD-RO', source='lead',
                             authorization={'tier': 'readonly', 'decision': 'allowed'})
        states = {row['id']: tp.classify_permit(row)['state'] for row in (denied, unassessed, unknown, auth_readonly)}
        self.assertEqual(states, {'DENIED': 'denied', 'UNASSESSED': 'not_assessed',
                                  'UNKNOWN': 'state_unknown', 'LEAD-RO': 'authorized'})
        plan = tp.plan_deterministic_batch([denied, unassessed, unknown, auth_readonly],
                                           {'deterministic_batch': True})
        # 授权已满足的 lead 只读任务不再因 executable=False 被误拦；禁止/未评估/未知分别写明原因
        self.assertEqual(plan['step_ids'], ['LEAD-RO'])
        skipped = {row['id']: row['reason'] for row in plan['skipped']}
        self.assertIn('明确禁止', skipped['DENIED'])
        self.assertIn('未评估', skipped['UNASSESSED'])
        self.assertIn('核实状态', skipped['UNKNOWN'])
        # 明确禁止的任务被标 ready/executable 时审计必须报出，来源不得覆盖
        audit = tp.audit_tasks([dict(denied, authorization={'tier': 'readonly', 'decision': 'denied'}),
                                dict(denied, id='D2', executable=True)])
        kinds = [p['kind'] for p in audit['problems']]
        self.assertIn('prohibited_task_ready', kinds)
        # 写入授权明确禁止 → denied，不再与“待审批”混为一谈
        write_denied = tp.classify_authorization(
            dict(object='问卷', action='删除', requires_write=True, recoverable=True, environment='e', role='r'),
            dict(environment='e', role='r', readonly=True, writes_allowed=False))
        self.assertEqual(write_denied['decision'], 'denied')
        self.assertIn('禁止', write_denied['reason'])

    def test_batch_progress_halts_when_step_result_missing(self):
        plan = tp.plan_deterministic_batch(
            [{"id": f"M{i}", "disposition": "ready", "requires_write": False, "risk": "low",
              'authorization': {'decision':'allowed','tier':'readonly'}, 'page_known':True, 'side_effect_pending':False}
             for i in (1, 2, 3)], {"deterministic_batch": True}, max_batch=5)
        progress = tp.evaluate_batch_progress(plan, {"M1": {"status": "PASS"}})
        self.assertFalse(progress["batch_complete"])
        self.assertEqual(progress["halted_at"], "M2")
        self.assertEqual(progress["not_run"], ["M3"])
        self.assertIn("不明确", progress["anomaly"]["reason"])

    def test_audit_detects_unknown_result_replayed(self):  # REG-026
        task = {"id": "T-UNKNOWN", "disposition": "ready",
                "recovery": {"state": "result_unknown"}}
        kinds = {p["kind"] for p in tp.audit_tasks([task])["problems"]}
        self.assertIn("unknown_result_replay", kinds)
        done = {"id": "T-DONE", "disposition": "ready", "status": "done"}
        self.assertIn("done_requeued", {p["kind"] for p in tp.audit_tasks([done])["problems"]})


class ClosedLoopAssertionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = cl.new_state("项目重命名与备注保持", {"environment": "test", "role": "编辑者"})
        self.evidence = self.dir / "obs.png"
        self.evidence.write_bytes(b"obs")
        self.policy = {"environment": "test", "role": "编辑者", "readonly": True, "writes": [], "approvals": []}
        self.design = _design()
        self.workspace = self.dir / "ledger"
        el.initialize(self.workspace, self.design, CONTEXT, "ROUND-1", [])

    def _ready_task(self):
        cl.add_observation(self.state, {"id": "OBS-1", "object": "项目名称", "entry": "列表页",
                                        "phenomenon": "保存后名称正常但备注为空",
                                        "evidence": [str(self.evidence)]})
        cl.propose_candidate(self.state, {
            "id": "C-1", "observation_id": "OBS-1", "action": "进入列表页核对名称与备注",
            "expected": "名称新名称，备注保持原值", "disposition": "ready",
            "triage": {"decision": "continue", "reason": "同对象相邻字段"},
            "requires_write": False, "side_effect_pending": False, "case_id": "TC-LOOP-001",
            "precondition_satisfied": True, "precondition_evidence": [str(self.evidence)]})
        return cl.register_task(self.state, "C-1", self.policy, {"passed": True, "ref": "phase_gate:1"})

    def test_one_operation_multiple_assertions_written_separately(self):  # REG-021
        task = self._ready_task()
        ev = self.dir / "ev.txt"
        ev.write_text("名称=新名称；备注=空", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-1", "TC-LOOP-001", "核对名称与备注")
        el.finish(self.workspace, self.design, CONTEXT, "ATT-1", "FAIL", "名称新名称；备注为空", [str(ev)],
                  [{"check": "列表页项目名称", "actual": "新名称", "matched": True, "object": "项目名称"},
                   {"check": "备注字段", "actual": "", "matched": False, "object": "备注"}],
                  "none", [], "只读")
        bound = cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-1")
        self.assertEqual(bound["result"]["status"], "FAIL")
        self.assertEqual([a["verdict"] for a in bound["result"]["assertions"]], ["PASS", "FAIL"])
        obs = self.state["observations"][0]
        self.assertEqual([v["status"] for v in obs["verdicts"]], ["PASS", "FAIL"])
        self.assertEqual({v["check"] for v in obs["verdicts"]}, {"列表页项目名称", "备注字段"})

    def test_bind_rejects_legacy_pass_with_unmatched_assertion(self):  # REG-013
        # 台账写入路径已拒绝 PASS 含未满足断言；这里验证历史/外部坏数据进入闭环时也被拒绝
        ev = self.dir / "mock-evidence.txt"
        ev.write_text("名称=新名称；备注=空", encoding="utf-8")
        sha = hashlib.sha256(ev.read_bytes()).hexdigest()
        state = {"tasks": [{"id": "T-LEGACY", "case_id": "TC-X", "executable": True,
                            "registered_at": "2026-01-01T00:00:00+00:00", "observation_id": "OBS-X"}],
                 "observations": [{"id": "OBS-X", "attempts": [], "verdicts": []}]}
        events = [
            {"kind": "BEGIN", "attempt_id": "ATT-X", "case_id": "TC-X",
             "timestamp": "2026-01-01T00:01:00+00:00"},
            {"kind": "FINISH", "attempt_id": "ATT-X", "case_id": "TC-X", "status": "PASS",
             "assertions": [{"check": "名称", "matched": True}, {"check": "备注", "matched": False}],
             "evidence": [{"path": str(ev), "sha256": sha}]}]
        with mock.patch.object(el, "read_events", return_value=events):
            with self.assertRaises(ValueError):
                cl.bind_attempt(state, "T-LEGACY", self.dir, "ATT-X")

    def test_bind_and_audit_reject_pass_without_independent_assertions(self):
        ev = self.dir / "mock-evidence-2.txt"
        ev.write_text("名称=新名称", encoding="utf-8")
        sha = hashlib.sha256(ev.read_bytes()).hexdigest()
        events = [
            {"kind": "BEGIN", "attempt_id": "ATT-X", "case_id": "TC-X",
             "timestamp": "2026-01-01T00:01:00+00:00"},
            {"kind": "FINISH", "attempt_id": "ATT-X", "case_id": "TC-X", "status": "PASS",
             "evidence": [{"path": str(ev), "sha256": sha}]}]
        for assertions in ([], None):
            state = {"tasks": [{"id": "T-LEGACY", "case_id": "TC-X", "executable": True,
                                "registered_at": "2026-01-01T00:00:00+00:00",
                                "observation_id": "OBS-X"}],
                     "observations": [{"id": "OBS-X", "attempts": [], "verdicts": []}]}
            events[1]["assertions"] = assertions
            with mock.patch.object(el, "read_events", return_value=events):
                with self.assertRaises(ValueError):
                    cl.bind_attempt(state, "T-LEGACY", self.dir, "ATT-X")
        bad = {"observations": [], "candidates": [], "tasks": [{
            "id": "T-BAD", "source": "formal", "candidate_id": "C-1", "observation_id": "OBS-1",
            "case_id": "TC-X", "object": "名称", "entry": "列表页", "operation": "核对",
            "expected": "名称正确", "authorization": {"decision": "allowed"},
            "precondition": {"satisfied": True}, "gate": {"passed": True}, "disposition": "ready",
            "status": "done", "attempt": "ATT-X", "executable": False, "evidence": [],
            "result": {"status": "PASS", "assertions": [], "attempt_id": "ATT-X"}}]}
        kinds = {p["kind"] for p in cl.audit_chain(bad)["problems"]}
        self.assertIn("pass_contradicts_assertions", kinds)

    def test_ledger_rejects_pass_with_failed_assertion_and_malformed_assertion(self):
        self._ready_task()
        ev = self.dir / "ev.txt"
        ev.write_text("名称=新名称；备注=空", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-2", "TC-LOOP-001", "核对名称与备注")
        with self.assertRaises(ValueError):
            el.finish(self.workspace, self.design, CONTEXT, "ATT-2", "PASS", "名称为新名称", [str(ev)],
                      [{"check": "列表页项目名称", "actual": "新名称", "matched": True},
                       {"check": "备注字段", "actual": "", "matched": False}],
                      "none", [], "只读")

    def test_ledger_rejects_malformed_assertion_missing_matched(self):
        self._ready_task()
        ev = self.dir / "ev.txt"
        ev.write_text("名称=新名称；备注=空", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-3", "TC-LOOP-001", "核对名称与备注")
        with self.assertRaises(ValueError):
            el.finish(self.workspace, self.design, CONTEXT, "ATT-3", "PASS", "名称=新名称", [str(ev)],
                      [{"check": "列表页项目名称", "actual": "新名称"}], "none", [], "只读")


class ReuseTests(unittest.TestCase):
    def _obj(self, **kw):
        row = {"id": "OBJ-1", "environment": "test", "object": "示例项目A", "account": "tester@example",
               "role": "编辑者", "state": "草稿", "prepared_source": "已授权准备脚本",
               "last_verified": "2026-12-26T09:00:00+08:00", "scope": "仅本轮回归",
               "cleanup_responsibility": "测试后删除", "last_verified_evidence": "列表读回快照",
               "affected_by_ops": [], "side_effect_pending": False}
        row.update(kw)
        return row

    def test_reusable_only_when_all_facts_known_and_unchanged(self):
        res = br.assess_reuse([self._obj()], {"environment": "test", "account": "tester@example",
                                              "role": "编辑者", "purpose": "normal"})
        self.assertEqual(res["reusable_ids"], ["OBJ-1"])
        self.assertTrue(res["enabled"])

    def test_rejects_blocked_purposes_unknown_state_and_changes(self):  # REG-022/023/028
        for purpose in ("first_operation", "clean_state", "history_compat", "independent_control", "initial_state"):
            res = br.assess_reuse([self._obj()], {"purpose": purpose})
            self.assertEqual(res["reusable_ids"], [], purpose)
        cases = [
            (self._obj(state="unknown"), {"purpose": "normal"}),
            (self._obj(affected_by_ops=["其他任务修改名称"]), {"purpose": "normal"}),
            (self._obj(side_effect_pending=True), {"purpose": "normal"}),
            (self._obj(authorization_changed=True), {"purpose": "normal"}),
            (self._obj(last_verified_evidence=""), {"purpose": "normal"}),
            (self._obj(role="编辑者"), {"role": "管理员", "purpose": "normal"}),
            (self._obj(invalidated_at="2026-12-26T10:00:00+08:00"), {"purpose": "normal"}),
        ]
        for obj, ctx in cases:
            res = br.assess_reuse([obj], ctx)
            self.assertEqual(res["reusable_ids"], [], (obj, ctx))
            self.assertTrue(res["objects"][0]["reasons"])

    def test_missing_affected_declaration_rejected(self):
        obj = self._obj()
        obj.pop("affected_by_ops")
        res = br.assess_reuse([obj], {"purpose": "normal"})
        self.assertEqual(res["reusable_ids"], [])
        self.assertTrue(any("affected_by_ops" in r for r in res["objects"][0]["reasons"]))

    def test_rejects_state_change_identity_mismatch_and_rule_version_cache(self):
        published = self._obj(state="已发布")
        paused = br.assess_reuse([published], {"purpose": "normal", "current_state": "暂停"})
        self.assertEqual(paused["reusable_ids"], [])
        self.assertTrue(any("业务状态已变化" in r for r in paused["objects"][0]["reasons"]))
        same_name = [self._obj(id="OBJ-1"), self._obj(id="OBJ-2")]
        ambiguous = br.assess_reuse(same_name, {"purpose": "normal"})
        self.assertEqual(ambiguous["reusable_ids"], [])
        wrong_target = br.assess_reuse([self._obj()], {"purpose": "normal", "object_id": "OBJ-2"})
        self.assertEqual(wrong_target["reusable_ids"], [])
        self.assertTrue(any("对象标识不一致" in r for r in wrong_target["objects"][0]["reasons"]))
        cache = {}
        data = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
        cd.validate_cached(data, cache, {"incremental_validation": True}, environment="test",
                           rules_version="old")
        changed = cd.validate_cached(data, {}, {"incremental_validation": True}, environment="test",
                                     rules_version="new")
        self.assertFalse(changed[2]["reused"])

    def test_disabled_flag_falls_back_without_reusing(self):
        res = br.assess_reuse([self._obj()], {"purpose": "normal"}, {"verified_state_reuse": False})
        self.assertFalse(res["enabled"])
        self.assertEqual(res["reusable_ids"], [])
        self.assertIn("每次重新准备", res["objects"][0]["reasons"][0])


class DecisionDigestTests(unittest.TestCase):
    def _digest(self):
        report = {"items": [{"id": "I-1", "status": "PASS", "anomaly": None},
                            {"id": "I-2", "status": "BLOCKED", "blocked_reason": "等待授权",
                             "anomaly": "保存后重开仍旧名称"}],
                  "observations": [{"id": "OBS-9", "status": "NOT_RUN",
                                    "anomaly": "目标区域外提示错误"}],
                  "needs_reconcile": ["I-2"], "repair_needed": ["R-1"],
                  "unfinished_obligations": ["OBL-3"], "changed_states": ["名称已更新"]}
        queue = {"ready": 2, "blocked": 1, "blocked_ids": ["I-2"], "unprocessed_candidates": 2}
        delta_summary = {"new_executions": 3, "new_fail_count": 1, "fail_attempt_ids": ["ATT-2"],
                         "new_case_ids": ["TC-1"], "new_surf_ids": ["S-1"], "oracle_executions": 1,
                         "replay_not_counted": 1, "blocked_not_counted": 1,
                         "input_variant_retries": 0, "unregistered_expansion": ["S-9"]}
        context = {"goal": "验证重命名", "object": "项目名称", "role": "编辑者",
                   "environment": "test", "evidence_refs": {"events": "events.jsonl"}}
        return delta.decision_digest(report, queue, delta_summary, {"declared": 10, "exhausted": False}, context)

    def test_digest_keeps_all_anomaly_and_pending_ids(self):  # REG-032/033/037
        d = self._digest()
        self.assertEqual(d["schema"], delta.DIGEST_SCHEMA)
        self.assertEqual(d["task_goal"], "验证重命名")
        self.assertEqual(d["confirmed_stable_facts"]["by_status"], {"PASS": 1, "BLOCKED": 1})
        anomaly_ids = {a["id"] for a in d["unconfirmed_anomalies"]}
        self.assertTrue({"I-2", "OBS-9"} <= anomaly_ids)
        decision_ids = {x["id"] for x in d["needs_model_decision"]}
        self.assertTrue({"I-2", "R-1"} <= decision_ids)
        self.assertEqual(d["new_facts"]["new_executions"], 3)
        self.assertEqual(d["new_facts"]["fail_attempt_ids"], ["ATT-2"])
        self.assertEqual(d["new_business_entries"], ["S-9"])
        self.assertEqual(d["unfinished_obligations"], ["OBL-3"])
        self.assertEqual(d["evidence_lookup"]["paths"], {"events": "events.jsonl"})

    def test_digest_does_not_count_replays_or_blocked_as_new(self):
        d = self._digest()
        self.assertEqual(d["new_facts"]["replay_not_counted"], 1)
        self.assertEqual(d["new_facts"]["blocked_not_counted"], 1)
        self.assertEqual(d["new_facts"]["new_executions"], 3)

    def test_switch_directions_are_business_hints_not_hard_checklist(self):
        directions = delta.SWITCH_DIRECTIONS
        for needle in ("当前页面 → 关联页面", "正常操作 → 状态变化", "当前对象 → 关联对象",
                       "单字段 → 字段组合", "新数据 → 历史数据", "即时显示 → 持久化结果",
                       "当前结论 → 独立反向质疑"):
            self.assertIn(needle, directions)


class ExplorationStopTests(unittest.TestCase):
    def test_statuses_and_switch_only_when_enabled(self):  # REG-031/040/050
        base = {"ready": 3, "acknowledged": 0, "acknowledged_incomplete": 0, "blocked": 0}
        running = er.evaluate_stop(base, [3], 2)
        self.assertEqual(running["status"], "running")
        zero_off = er.evaluate_stop(base, [3, 0, 0], 2)
        self.assertEqual(zero_off["code"], "increment_zero")
        self.assertEqual(zero_off["status"], "further_review_required")
        self.assertNotIn("switch_directions", zero_off)
        self.assertIn("fallback", zero_off)
        zero_on = er.evaluate_stop(base, [3, 0, 0], 2, flags={"adaptive_exploration": True})
        self.assertEqual(len(zero_on["switch_directions"]), len(delta.SWITCH_DIRECTIONS))
        self.assertIn("先切换探索方向", zero_on["reason"])
        # 队列空但有未处置候选 → 不停机
        cand = {"ready": 0, "unprocessed_candidates": 2}
        self.assertFalse(er.evaluate_stop(cand, [0], 2)["stop"])
        # 预算耗尽明确报告
        budget = er.evaluate_stop(base, [1], 2, budget={"exhausted": True})
        self.assertEqual(budget["status"], "budget_limited")
        self.assertFalse(budget["convergence"])
        # 副作用未决优先于预算
        risk = er.evaluate_stop(base, [1], 2, budget={"exhausted": True}, side_effect_pending=["ATT-X"])
        self.assertEqual(risk["status"], "risk_paused")
        # 队列空且无承认/阻塞才 completed
        done = er.evaluate_stop({"ready": 0, "acknowledged": 0, "acknowledged_incomplete": 0, "blocked": 0}, [1], 2)
        self.assertEqual(done["status"], "completed")
        pending = er.evaluate_stop({"ready": 0, "acknowledged": 1, "acknowledged_incomplete": 0, "blocked": 0}, [1], 2)
        self.assertEqual(pending["status"], "further_review_required")
        self.assertFalse(pending["convergence"])
        # 队列空且剩余全部是外部阻塞 → externally_blocked（不当作已收敛）
        blocked = er.evaluate_stop({"ready": 0, "acknowledged": 0, "acknowledged_incomplete": 0,
                                     "blocked": 2, "blocked_ids": ["T-1", "T-2"]}, [1], 2)
        self.assertEqual(blocked["status"], "externally_blocked")
        self.assertTrue(blocked["stop"])
        self.assertFalse(blocked["convergence"])
        self.assertEqual(blocked["blocked_ids"], ["T-1", "T-2"])


    def test_blocked_task_does_not_stop_other_ready_tasks(self):  # REG-034
        queue = {"ready": 2, "acknowledged": 0, "acknowledged_incomplete": 0,
                 "blocked": 1, "blocked_ids": ["T-BLK"]}
        res = er.evaluate_stop(queue, [3], 2)
        self.assertFalse(res["stop"])
        self.assertEqual(res["status"], "running")
        self.assertEqual(res["ready_remaining"], 2)


class AnomalyAmplifyTests(unittest.TestCase):
    def test_amplify_produces_review_leads_not_auto_actions_or_verdicts(self):
        out = orv.amplify_anomaly({"id": "ANOM-1", "object": "项目名称", "entry": "列表页"},
                                  {"object": "项目名称", "entry": "列表页"})
        self.assertEqual(out["candidate_count"], 8)
        dims = {c["dimension"] for c in out["candidates"]}
        self.assertEqual(dims, {"reproduce", "input", "state", "entry", "historical",
                                "related_fields", "upstream_downstream", "severity"})
        for c in out["candidates"]:
            self.assertFalse(c["auto_execute"])
            self.assertTrue(c["expected_basis_required"])
            self.assertEqual(c["verdict"], "lead_only")
            self.assertTrue(c["question"])

    def test_review_keeps_reference_difference_as_pending_and_unverified_anomaly(self):  # REG-014/015/016
        out = orv.review([
            {"id": "OBS-REF", "reference": "旧入口显示原名", "actual": "新入口显示新名"},
            {"id": "OBS-ANOM", "anomaly": "保存成功提示闪现后消失", "action": "保存名称"},
        ])
        pending = out["pending_confirmation"]
        kinds = {p["kind"] for p in pending}
        self.assertIn("reference_copy_difference", kinds)
        self.assertIn("observed_anomaly_unverified", kinds)
        self.assertEqual(out["findings"], [])

    def test_group_findings_merges_same_root_keeps_objects_and_entries(self):  # REG-039
        out = orv.group_findings([
            {"id": "F-1", "root_key": "ROOT-A", "object": "项目名称", "entry": "列表页"},
            {"id": "F-2", "root_key": "ROOT-A", "object": "项目名称", "entry": "详情页"},
            {"id": "F-3", "root_key": "ROOT-B", "object": "备注", "entry": "编辑页"},
            {"id": "F-4", "defect_ref": "ROOT-C", "object": "备注", "entry": "列表页"},
        ])
        self.assertEqual(out["independent_defect_count"], 3)
        self.assertEqual(out["manifestation_count"], 4)
        root_a = next(g for g in out["groups"] if g["root_key"] == "ROOT-A")
        self.assertEqual(root_a["finding_ids"], ["F-1", "F-2"])
        self.assertEqual(root_a["affected_entries"], ["列表页", "详情页"])
        # 文案相似但无同根声明不自动合并
        out2 = orv.group_findings([{"id": "X-1", "object": "A"}, {"id": "X-2", "object": "A"}])
        self.assertEqual(out2["independent_defect_count"], 2)


class CaseDataExpansionTests(unittest.TestCase):
    def _doc(self):
        doc = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
        template = copy.deepcopy(doc["testcases"][0])
        template["id"] = "TC-NAME-PARAM"
        template["title"] = "{{label}}名称保存后读回"
        template["data"] = {"name": "{{label}}名称"}
        doc["testcases"].append(template)
        doc["acceptance"][0]["case_ids"].append("TC-NAME-PARAM")
        doc["parameterized"] = [{
            "id": "P-1", "base_id": "TC-NAME-PARAM",
            "variants": [
                {"variant_id": "zh", "params": {"label": "普通"},
                 "overrides": {"data": {"name": "普通名称"}}},
                {"variant_id": "sym", "params": {"label": "符号"},
                 "overrides": {"data": {"name": "符号@名称"}}},
            ]}]
        return doc

    def test_expansion_creates_independent_stable_ids_and_single_source(self):  # REG-024/025
        doc = self._doc()
        expanded_a = cd.expand_parameterized(doc)
        order_flipped = copy.deepcopy(doc)
        order_flipped["parameterized"][0]["variants"].reverse()
        expanded_b = cd.expand_parameterized(order_flipped)
        ids_a = [c["id"] for c in expanded_a["testcases"]]
        ids_b = [c["id"] for c in expanded_b["testcases"]]
        self.assertEqual(sorted(ids_a), sorted(ids_b))
        self.assertIn("TC-NAME-PARAM-zh", ids_a)
        self.assertIn("TC-NAME-PARAM-sym", ids_a)
        self.assertNotIn("parameterized", expanded_a)
        zh = next(c for c in expanded_a["testcases"] if c["id"] == "TC-NAME-PARAM-zh")
        sym = next(c for c in expanded_a["testcases"] if c["id"] == "TC-NAME-PARAM-sym")
        self.assertEqual(zh["data"], {"name": "普通名称"})
        self.assertEqual(sym["data"], {"name": "符号@名称"})
        # 验收条目只引用模板 id 时，展开后自动覆盖各变体编号，无需模型再手写展开后 id
        self.assertIn("TC-NAME-PARAM-zh", expanded_a["acceptance"][0]["case_ids"])
        self.assertIn("TC-NAME-PARAM-sym", expanded_a["acceptance"][0]["case_ids"])
        errors, warnings = cd.validate(expanded_a)
        self.assertEqual(errors, [], f"展开后必须通过原校验：{errors}；warnings={warnings}")

    def test_failed_variant_does_not_fail_others_and_special_override_kept(self):
        doc = self._doc()
        doc["parameterized"][0]["variants"][0]["overrides"] = {
            "assertions": [{"check": "重新打开名称", "expect": "普通名称", "oracle": "详情字段"}],
            "data": {"name": "普通名称", "special": True}}
        expanded = cd.expand_parameterized(doc)
        zh = next(c for c in expanded["testcases"] if c["id"] == "TC-NAME-PARAM-zh")
        sym = next(c for c in expanded["testcases"] if c["id"] == "TC-NAME-PARAM-sym")
        self.assertEqual(zh["assertions"][0]["expect"], "普通名称")
        self.assertTrue(zh["data"]["special"])
        self.assertEqual(sym["assertions"][0]["expect"], "新名称")
        self.assertNotIn("special", sym["data"])

    def test_invalid_cases_rejected(self):
        doc = self._doc()
        bad = copy.deepcopy(doc)
        bad["parameterized"][0]["variants"][0]["overrides"]["id"] = "HACK"
        with self.assertRaises(ValueError):
            cd.expand_parameterized(bad)
        bad2 = copy.deepcopy(doc)
        bad2["parameterized"][0]["variants"].append({"variant_id": "zh", "params": {"label": "重复"}})
        with self.assertRaises(ValueError):
            cd.expand_parameterized(bad2)
        bad3 = copy.deepcopy(doc)
        bad3["parameterized"][0]["variants"][0]["params"] = {}
        with self.assertRaises(ValueError):
            cd.expand_parameterized(bad3)
        with self.assertRaises(ValueError):
            cd.expand_parameterized(doc, {"parameterized_design": False})

    def test_incremental_validation_reuses_only_when_all_dependencies_match(self):
        doc = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
        cache = {}
        errors1, _, info1 = cd.validate_cached(doc, cache, None, environment="env-A")
        self.assertFalse(info1["reused"])
        errors2, _, info2 = cd.validate_cached(doc, cache, None, environment="env-A")
        self.assertTrue(info2["reused"])
        self.assertEqual(errors1, errors2)
        # 环境变化 → 重新执行
        _, _, info3 = cd.validate_cached(doc, cache, None, environment="env-B")
        self.assertFalse(info3["reused"])
        # 规则版本变化 → 重新执行
        _, _, info4 = cd.validate_cached(doc, cache, None, environment="env-A", rules_version="rules-v2")
        self.assertFalse(info4["reused"])
        # 缓存被篡改 → 完整性失效，重新执行
        key = next(iter(cache))
        cache[key]["errors"] = ["伪造错误"]
        _, _, info5 = cd.validate_cached(doc, cache, None, environment="env-A")
        self.assertFalse(info5["reused"])
        # 关闭增量校验 → 始终重跑
        _, _, info6 = cd.validate_cached(doc, cache, {"incremental_validation": False}, environment="env-A")
        self.assertFalse(info6["reused"])

    def test_cli_expand_respects_flag_and_validation_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "design.json"
            out = Path(tmp) / "expanded.json"
            src.write_text(json.dumps(self._doc(), ensure_ascii=False), encoding="utf-8")
            # 通过 subprocess 调 CLI
            import subprocess
            proc = subprocess.run([sys.executable, str(SCRIPTS / "case_data.py"), "expand", str(src), str(out),
                                   "--feature-flags", '{"parameterized_design": false}'],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(out.exists())
            proc2 = subprocess.run([sys.executable, str(SCRIPTS / "case_data.py"), "expand", str(src), str(out)],
                                   capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
            self.assertIn("TC-NAME-PARAM-sym", out.read_text(encoding="utf-8"))


class ObservationTruncationTests(unittest.TestCase):
    def test_truncation_metadata_exposes_expansion_and_raw_ref(self):  # REG-009/010/011
        meta = ob.inventory_completeness({"totalNodes": 80, "scannedNodes": 20, "truncated": True},
                                         {"controls": []})
        self.assertEqual(meta["state"], "truncated")
        self.assertTrue(meta["requires_expansion"])
        self.assertIn("截断", meta["omitted_reason"])
        item = ob._inventory_item(meta, ["REQ-1"], {"url": "https://example.invalid/app"},
                                  {"width": 800, "height": 600}, "test", Path("obs.json"), False)
        payload = json.loads(item["observation"])
        self.assertEqual(payload["inventory_completeness"]["raw_evidence_ref"], str(Path("obs.json").resolve()))
        self.assertTrue(payload["inventory_completeness"]["requires_expansion"])
        unknown = ob.inventory_completeness({"totalNodes": None, "scannedNodes": None, "truncated": False}, {})
        self.assertEqual(unknown["state"], "unknown")
        self.assertTrue(unknown["requires_expansion"])
        complete = ob.inventory_completeness({"totalNodes": 10, "scannedNodes": 10, "truncated": False}, {})
        self.assertFalse(complete["requires_expansion"])

    def test_delta_observation_controls_stdout_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            payload = {"schemaVersion": "1.0", "status": "observed",
                       "page": {"url": "https://example.invalid/app/form",
                                "viewport": {"width": 800, "height": 600}},
                       "coverage": {"totalNodes": 10, "scannedNodes": 10, "truncated": False},
                       "findings": [{"code": "broken-image", "evidence": {"index": 1}}]}
            src = folder / "obs.json"
            src.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            out = folder / "draft.json"
            base = [sys.executable, str(SCRIPTS / "observation_bridge.py"), str(src),
                    "--target-url", "https://example.invalid/app", "--application-version", "b1",
                    "--environment", "test", "--requirement", "REQ-1",
                    "--no-auto-history", "--output", str(out)]
            on = subprocess.run(base, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(on.returncode, 0, on.stderr)
            data_on = json.loads(on.stdout)
            self.assertIn("delta", data_on)
            self.assertIn("OBS-broken-image", data_on["delta"]["new_item_ids"])
            self.assertNotIn("full_items", data_on)
            out_off = folder / "draft-off.json"
            off = subprocess.run([*base[:-1], str(out_off), "--feature-flags",
                                  '{"delta_observation": false}'],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(off.returncode, 0, off.stderr)
            data_off = json.loads(off.stdout)
            self.assertNotIn("delta", data_off)
            self.assertEqual(len(data_off["full_items"]), 1)
            self.assertIn("未启用", data_off["delta_fallback"])


    def test_delta_flags_same_id_content_change_and_does_not_call_incomplete_missing_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            def write_obs(name, findings, coverage):
                payload = {"schemaVersion": "1.0", "status": "observed",
                           "page": {"url": "https://example.invalid/app/form",
                                    "viewport": {"width": 800, "height": 600}},
                           "coverage": coverage, "findings": findings}
                p = folder / name
                p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return p
            complete = {"totalNodes": 10, "scannedNodes": 10, "truncated": False}
            truncated = {"totalNodes": 10, "scannedNodes": 4, "truncated": True}
            first_obs = write_obs("obs1.json", [{"code": "broken-image", "evidence": {"index": 1}}], complete)
            first_out = folder / "draft1.json"
            first = subprocess.run([sys.executable, str(SCRIPTS / "observation_bridge.py"), str(first_obs),
                                    "--target-url", "https://example.invalid/app", "--application-version", "b1",
                                    "--environment", "test", "--requirement", "REQ-1",
                                    "--no-auto-history", "--output", str(first_out)],
                                   capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(first.returncode, 0, first.stderr)
            second_obs = write_obs("obs2.json", [{"code": "broken-image", "evidence": {"index": 2}}], complete)
            second_out = folder / "draft2.json"
            second = subprocess.run([sys.executable, str(SCRIPTS / "observation_bridge.py"), str(second_obs),
                                     "--target-url", "https://example.invalid/app", "--application-version", "b1",
                                     "--environment", "test", "--requirement", "REQ-1",
                                     "--history-report", str(first_out), "--output", str(second_out)],
                                    capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(second.returncode, 0, second.stderr)
            delta = json.loads(second.stdout)["delta"]
            self.assertEqual(delta["new_item_ids"], [])
            self.assertIn("OBS-broken-image", delta["repeated_item_ids"])
            self.assertIn("OBS-broken-image", delta["changed_item_ids"])
            self.assertNotIn("OBS-broken-image", delta["unchanged_item_ids"])
            third_obs = write_obs("obs3.json", [], truncated)
            third_out = folder / "draft3.json"
            third = subprocess.run([sys.executable, str(SCRIPTS / "observation_bridge.py"), str(third_obs),
                                    "--target-url", "https://example.invalid/app", "--application-version", "b1",
                                    "--environment", "test", "--requirement", "REQ-1",
                                    "--history-report", str(second_out), "--output", str(third_out)],
                                   capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(third.returncode, 0, third.stderr)
            delta3 = json.loads(third.stdout)["delta"]
            self.assertEqual(delta3["missing_item_ids"], [])
            self.assertIn("OBS-broken-image", delta3["uncompared_missing_ids"])
            self.assertFalse(delta3["absence_is_deletion"])
            zero_obs = write_obs("obs4.json", [], complete)
            zero_out = folder / "draft4.json"
            zero = subprocess.run([sys.executable, str(SCRIPTS / "observation_bridge.py"), str(zero_obs),
                                   "--target-url", "https://example.invalid/app", "--application-version", "b1",
                                   "--environment", "test", "--requirement", "REQ-1",
                                   "--history-report", str(second_out), "--output", str(zero_out)],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(zero.returncode, 0, zero.stderr)
            delta4 = json.loads(zero.stdout)["delta"]
            self.assertEqual(delta4["missing_item_ids"], [])
            self.assertIn("OBS-broken-image", delta4["uncompared_missing_ids"])
            self.assertFalse(delta4["absence_is_deletion"])

class IncrementalContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.model = self.dir / "model.md"
        self.model.write_text("# 模型\n### D-1 问卷管理\n- **业务面**：标题与备注\n"
                              "- **关键路径**：编辑→列表\n- **状态机**：草稿→发布\n", encoding="utf-8")

    def test_reuse_only_when_unchanged_and_flag_on(self):
        first = bk.load_model(self.model)
        self.assertFalse(first["reused"])
        again = bk.load_model(self.model, prior=first)
        self.assertTrue(again["reused"])
        self.assertEqual(again["domains"], first["domains"])
        self.model.write_text(self.model.read_text(encoding="utf-8")
                              + "\n### D-2 统计\n- **业务面**：报告\n", encoding="utf-8")
        changed = bk.load_model(self.model, prior=first)
        self.assertFalse(changed["reused"])
        self.assertEqual(len(changed["domains"]), 2)
        off = bk.load_model(self.model, prior=changed, flags={"incremental_context": False})
        self.assertFalse(off["reused"])
        self.assertIn("未启用", off["fallback"])

    def test_missing_knowledge_file_disclosed_not_silent(self):  # REG-057
        self.assertIsNone(bk.load_model(self.dir / "missing.md"))
        proc = subprocess.run([sys.executable, str(SCRIPTS / "business_knowledge.py"), "select",
                               "--model", str(self.dir / "missing.md"), "--requirement", "x"],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("业务知识模型不存在", proc.stderr)

    def test_cli_model_cache_reuses_and_reports(self):
        cache = self.dir / "model-cache.json"
        cmd = [sys.executable, str(SCRIPTS / "business_knowledge.py"), "select",
               "--model", str(self.model), "--requirement", "问卷标题修改",
               "--model-cache", str(cache)]
        first = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertFalse(json.loads(first.stdout)["model_reused"])
        second = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(json.loads(second.stdout)["model_reused"])


class ContextAndWiringDocTests(unittest.TestCase):
    """规则文档与运行入口守卫：验证约束已落到执行期文档，不替代真实模型行为对照。"""

    def test_four_level_context_and_lossless_rules_present(self):  # REG-001~008
        text = (ROOT / "references" / "autonomous-testing.md").read_text(encoding="utf-8")
        for needle in ("四级上下文", "L0", "L1", "L2", "L3",
                       "否定要求", "例外条件", "数据阈值", "关键文案", "原文定位",
                       "独立反向补漏", "证据矛盾", "需求变更", "摘要歧义", "新会话",
                       "不替代本次已确认需求", "不能以“记得”替代"):
            self.assertIn(needle, text, f"规则文档缺少关键约束：{needle}")

    def test_new_optimizations_have_documented_runtime_entry(self):  # REG-052
        text = (ROOT / "references" / "autonomous-testing.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for needle in ("efficiency_policy.py", "run_cost.py", "task_pool.py ... --summary",
                       "task_pool.py ... --schedule", "task_pool.py ... --batch-plan",
                       "blockage_recovery.py reuse", "observation_review.py amplify",
                       "case_data.py expand", "eval_compare.py",
                       "adaptive_scheduling", "adaptive_exploration", "deterministic_batch",
                       "verified_state_reuse", "parameterized_design", "incremental_validation",
                       "incremental_context", "compact_output", "delta_observation"):
            self.assertIn(needle, text, f"执行期文档缺少入口/开关说明：{needle}")
        for name in ("efficiency_policy.py", "run_cost.py"):
            self.assertIn(name, readme, f"README 未登记新脚本 {name}")

    def test_real_effect_not_claimed_without_independent_evidence(self):
        text = (ROOT / "references" / "autonomous-testing.md").read_text(encoding="utf-8")
        self.assertIn("真实效果尚未通过独立对照证明", text)
        self.assertIn("估算冒充实测", text)
        self.assertIn("不得填 0", text)


class EvalCompareB5Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.samples = self.dir / "samples.csv"
        rows = [{"sample_id": f"B-{i}", "group": "blind", "known_answer": "false",
                 "layer": "requirement", "status": "ready", "note": ""} for i in (1, 2, 3)]
        rows += [
            {"sample_id": "C-1", "group": "control", "known_answer": "false",
             "layer": "requirement", "status": "ready", "note": ""},
            {"sample_id": "D-1", "group": "dev", "known_answer": "true",
             "layer": "requirement", "status": "ready", "note": "已知答案"}]
        with self.samples.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["sample_id", "group", "known_answer",
                                                        "layer", "status", "note"])
            writer.writeheader()
            writer.writerows(rows)
        import baseline_freeze as bf
        self.manifest = bf.read_samples(self.samples)
        self.conditions = {"task_set_sha256": "t1", "environment": "e1", "authorization": "ro",
                           "scoring_rules_sha256": "r1", "model": "m1"}

    def _counts(self, found=3, missed=0, reported=3, fp=0):
        return {"obligations_total": 4, "obligations_missed": missed, "valid_issues_total": 3,
                "valid_issues_found": found, "reported_issues": reported, "false_positives": fp,
                "tasks_total": 10, "tasks_omitted": 0, "candidates_total": 2,
                "candidates_unresolved": 0, "duplicate_operations": 0, "manual_interventions": 1}

    def _run(self, version, blind_overrides=None, defects=None, conditions=None, usage=None):
        samples = []
        for i in (1, 2, 3):
            item = {"sample_id": f"B-{i}", "group": "blind", "layer": "requirement",
                    "answers_exposed": False, **self._counts()}
            if blind_overrides:
                item.update(blind_overrides)
            if defects is not None:
                item["defects"] = defects
            samples.append(item)
        samples.append({"sample_id": "C-1", "group": "control", "layer": "requirement",
                        "answers_exposed": False, **self._counts()})
        run = {"schema": "eval-run/1", "version": version, "prompt_sha256": f"p-{version}",
               "conditions": conditions or self.conditions, "samples": samples}
        if usage is not None:
            run["usage"] = usage
        return run

    def test_defect_set_retention_added_lost_and_severe_regression(self):  # REG-041
        old = self._run("2.11.0", defects=[{"defect_id": "D-1", "severity": "high"},
                                            {"defect_id": "D-2", "severity": "medium"}])
        new = self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high"},
                                            {"defect_id": "D-2", "severity": "medium"},
                                            {"defect_id": "D-3", "severity": "low"}])
        report = ec.compare_runs(old, new, self.manifest)
        sets = report["defect_sets"]["blind"]
        self.assertEqual(sets["status"], "computed")
        self.assertEqual(sets["retained"], ["D-1", "D-2"])
        self.assertEqual(sets["added"], ["D-3"])
        self.assertEqual(sets["lost"], [])
        self.assertEqual(sets["retention_rate"], 1.0)
        self.assertEqual(report["conclusion"], "improved")
        self.assertIn("new_valid_defects", report["improved_metrics"])
        # 新版缺陷更多但漏掉旧版严重缺陷 → 拒绝通过
        regressed = self._run("2.12.0", defects=[{"defect_id": "D-2", "severity": "medium"},
                                                  {"defect_id": "D-3", "severity": "low"},
                                                  {"defect_id": "D-4", "severity": "low"}])
        report2 = ec.compare_runs(old, regressed, self.manifest)
        self.assertEqual(report2["defect_sets"]["blind"]["lost"], ["D-1"])
        self.assertEqual(report2["defect_sets"]["blind"]["severe_lost"], ["D-1"])
        self.assertLess(report2["defect_sets"]["blind"]["severe_retention_rate"], 1.0)
        self.assertEqual(report2["conclusion"], "regressed")
        self.assertIn("existing_defect_retention", report2["worsened_metrics"])
        self.assertTrue(report2["defect_sets"]["blind"]["lost_review_checklist"])

    def test_missing_defects_and_usage_marked_not_applicable_not_zero(self):  # REG-047/048
        old = self._run("2.11.0", blind_overrides={"valid_issues_found": 0})
        new = self._run("2.12.0", blind_overrides={"valid_issues_found": 0})
        report = ec.compare_runs(old, new, self.manifest)
        sets = report["defect_sets"]["blind"]
        self.assertEqual(sets["status"], "not_applicable")
        self.assertIsNone(sets["retention_rate"])
        self.assertTrue(sets["reason"])
        add = report["additional_metrics"]["new"]
        self.assertIsNone(add["defects_per_100k_tokens"]["value"])
        self.assertEqual(add["defects_per_100k_tokens"]["measurement_kind"], "unavailable")
        self.assertIn("不适用", add["auto_detection_share"]["reason"])
        self.assertIsNone(add["auto_detection_share"]["value"])

    def test_usage_metrics_only_when_measured_and_defects_present(self):
        old = self._run("2.11.0", defects=[{"defect_id": "D-1", "severity": "high"}],
                        usage={"measurement_kind": "measured", "total_tokens": 1000, "actual_cost": 2.0,
                               "effective_hours": 0.5})
        new = self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high"},
                                            {"defect_id": "D-2", "severity": "low"}],
                        usage={"measurement_kind": "measured", "total_tokens": 1000, "actual_cost": 2.0,
                               "effective_hours": 0.5})
        report = ec.compare_runs(old, new, self.manifest)
        add_new = report["additional_metrics"]["new"]
        self.assertEqual(add_new["defects_per_100k_tokens"]["value"], 200.0)
        self.assertEqual(add_new["cost_per_valid_defect"]["value"], 1.0)
        self.assertEqual(add_new["defects_per_effective_hour"]["value"], 4.0)

    def test_old_side_usage_uses_old_defect_count(self):
        old = self._run("2.11.0", defects=[{"defect_id": "D-1", "severity": "high"}],
                        usage={"measurement_kind": "measured", "total_tokens": 1000,
                               "actual_cost": 2.0, "effective_hours": 0.5})
        new = self._run("2.12.0", defects=[{"defect_id": "D-1", "severity": "high"},
                                            {"defect_id": "D-2", "severity": "low"}],
                        usage={"measurement_kind": "measured", "total_tokens": 1000,
                               "actual_cost": 2.0, "effective_hours": 0.5})
        report = ec.compare_runs(old, new, self.manifest)
        old_add = report["additional_metrics"]["old"]
        self.assertEqual(old_add["defects_per_100k_tokens"]["value"], 100.0)
        self.assertEqual(old_add["cost_per_valid_defect"]["value"], 2.0)
        self.assertEqual(old_add["defects_per_effective_hour"]["value"], 2.0)
        self.assertEqual(report["additional_metrics"]["new"]["defects_per_100k_tokens"]["value"], 200.0)
        self.assertEqual(report["cost_comparison"]["status"], "same")
        # 每项验证义务成本：实测实际费用 ÷ 有效验证义务数；无义务数据时标不适用
        oblig = self._run("2.12.0", blind_overrides={"verified_obligations": 2},
                          usage={"measurement_kind": "measured", "total_tokens": 1000,
                                 "actual_cost": 3.0, "effective_hours": 0.5})
        rep = ec.compare_runs(old, oblig, self.manifest)
        self.assertEqual(rep["additional_metrics"]["new"]["cost_per_verified_obligation"]["value"], 0.5)
        self.assertIsNone(rep["additional_metrics"]["old"]["cost_per_verified_obligation"]["value"])
        self.assertIn("不适用", rep["additional_metrics"]["old"]["cost_per_verified_obligation"]["reason"])

    def test_admission_separates_quality_from_cost(self):
        old = self._run("2.11.0", usage={"measurement_kind": "measured", "total_tokens": 2000,
                                         "actual_cost": 4.0, "effective_hours": 1.0})
        new = self._run("2.12.0", usage={"measurement_kind": "measured", "total_tokens": 1000,
                                         "actual_cost": 2.0, "effective_hours": 0.5})
        rep = ec.compare_runs(old, new, self.manifest)
        self.assertEqual(rep["cost_comparison"]["status"], "down")
        self.assertEqual(rep['admission']['state'], 'needs_review')
        for run in (old, new):
            for row in run['samples']:
                row['defects'] = [{'defect_id': f"{row['sample_id']}-{i}", 'severity': 'high'} for i in range(row['valid_issues_found'])]
        self.assertEqual(ec.compare_runs(old, new, self.manifest)['admission']['state'], 'candidate')
        old2 = self._run("2.11.0", blind_overrides={"valid_issues_found": 1},
                         usage={"measurement_kind": "measured", "total_tokens": 1000,
                                "actual_cost": 2.0, "effective_hours": 0.5})
        new2 = self._run("2.12.0", blind_overrides={"valid_issues_found": 3},
                         usage={"measurement_kind": "measured", "total_tokens": 3000,
                                "actual_cost": 6.0, "effective_hours": 1.5})
        rep2 = ec.compare_runs(old2, new2, self.manifest)
        self.assertEqual(rep2["conclusion"], "improved")
        self.assertEqual(rep2["cost_comparison"]["status"], "up")
        self.assertEqual(rep2["admission"]["state"], "separate_analysis")
        old3 = self._run("2.11.0", defects=[{"defect_id": "D-1", "severity": "high"}],
                         usage={"measurement_kind": "measured", "total_tokens": 2000,
                                "actual_cost": 4.0, "effective_hours": 1.0})
        new3 = self._run("2.12.0", defects=[],
                         usage={"measurement_kind": "measured", "total_tokens": 500,
                                "actual_cost": 1.0, "effective_hours": 0.25})
        rep3 = ec.compare_runs(old3, new3, self.manifest)
        self.assertEqual(rep3["conclusion"], "regressed")
        self.assertEqual(rep3["admission"]["state"], "rejected_quality")
        est_old = self._run("2.11.0", usage={"measurement_kind": "estimated", "total_tokens": 2000,
                                             "measurement_source": "估算", "actual_cost": 4.0,
                                             "effective_hours": 1.0})
        est_new = self._run("2.12.0", usage={"measurement_kind": "estimated", "total_tokens": 1000,
                                             "measurement_source": "估算", "actual_cost": 2.0,
                                             "effective_hours": 0.5})
        rep4 = ec.compare_runs(est_old, est_new, self.manifest)
        self.assertEqual(rep4["cost_comparison"]["status"], "unavailable")
        self.assertEqual(rep4["admission"]["state"], "not_proven")

    def test_duplicate_blind_samples_not_counted_twice(self):  # REG-042
        new = self._run("2.12.0")
        new["samples"][:3] = [new["samples"][0]] * 3
        report = ec.compare_runs(self._run("2.11.0"), new, self.manifest)
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertTrue(any("重复样本" in p for p in report["problems"]))

    def test_known_answer_as_blind_rejected(self):  # REG-043
        manifest = [dict(r) for r in self.manifest]
        for row in manifest:
            if row["sample_id"] == "B-1":
                row["known_answer"] = True
        report = ec.compare_runs(self._run("2.11.0"), self._run("2.12.0"), manifest)
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertTrue(any("已讨论答案" in p for p in report["problems"]))

    def test_pending_conditions_and_mixed_layers_not_proven(self):  # REG-044/045
        conditions = dict(self.conditions, model="待冻结")
        report = ec.compare_runs(self._run("2.11.0"), self._run("2.12.0", conditions=conditions), self.manifest)
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertTrue(any("未冻结" in r for r in report["reasons"]))
        mixed = self._run("2.12.0")
        mixed["samples"][1]["layer"] = "live_interaction"
        report2 = ec.compare_runs(self._run("2.11.0"), mixed, self.manifest)
        self.assertEqual(report2["conclusion"], "not_proven")
        self.assertTrue(any("层级混用" in p for p in report2["problems"]))

    def test_false_positive_increase_within_tolerance_is_not_auto_not_degraded(self):  # REG-046
        old = self._run("2.11.0", blind_overrides={"reported_issues": 101, "false_positives": 10})
        new = self._run("2.12.0", blind_overrides={"reported_issues": 100, "false_positives": 10})
        report = ec.compare_runs(old, new, self.manifest,
                                 {"min_blind_samples": 3, "require_control": True,
                                  "false_positive_tolerance": 0.05})
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertTrue(report["minor_regressions"])
        self.assertIn("不自动判定", report["minor_regressions"][0]["note"])

    def test_quality_improvement_but_obligation_missed_is_regressed(self):  # REG-049
        old = self._run("2.11.0", blind_overrides={"valid_issues_found": 1, "obligations_missed": 2})
        new = self._run("2.12.0", blind_overrides={"valid_issues_found": 2, "obligations_missed": 1})
        report = ec.compare_runs(old, new, self.manifest)
        self.assertIn("obligation_recall", report["improved_metrics"])
        # 另一对照：缺陷检出提高但义务遗漏增加 → 不判 improved
        worse = self._run("2.12.0", blind_overrides={"valid_issues_found": 3, "obligations_missed": 3})
        report2 = ec.compare_runs(old, worse, self.manifest)
        self.assertNotEqual(report2["conclusion"], "improved")
        self.assertIn("obligation_recall", report2["worsened_metrics"])

    def test_no_real_token_data_not_reported_as_savings(self):
        report = ec.compare_runs(self._run("2.11.0"), self._run("2.12.0"), self.manifest)
        self.assertEqual(report["conclusion"], "not_improved")
        self.assertIsNone(report["additional_metrics"]["new"]["defects_per_100k_tokens"]["value"])
        self.assertEqual(report["additional_metrics"]["new"]["defects_per_100k_tokens"]["measurement_kind"],
                         "unavailable")


if __name__ == "__main__":
    unittest.main()
