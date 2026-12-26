"""闭环六阶段（阶段 0–5）的回归测试：正例、反例与边界。

对应审核结论中的通过条件：
- 阶段 0：基线冻结与可比条件，已知答案样本不得冒充盲测；
- 阶段 1：授权分档、恢复语义（已完成/执行中/结果未知/未执行）、任务审计、局部阻塞不拖停；
- 阶段 2：观察→候选→任务→真实台账→证据回写→追查 的完整链路与绕过拒绝；
- 阶段 3：原文义务与同对象结论绑定、跨对象拼词不算覆盖、推断待确认、异常未结案保留；
- 阶段 4：前置数据处置、恢复需新状态证据且只重排不判通过、清理需恢复证据；
- 阶段 5：同条件对照指标、样本不足/泄露/缺对照固定“尚未证明”。
"""
from __future__ import annotations

import copy
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import baseline_freeze as bf  # noqa: E402
import blockage_recovery as br  # noqa: E402
import closed_loop as cl  # noqa: E402
import eval_compare as ec  # noqa: E402
import execution_ledger as el  # noqa: E402
import obligation_audit as oa  # noqa: E402
import task_pool as tp  # noqa: E402

CONTEXT = {"target_url": "https://example.invalid/test", "environment": "test",
           "application_version": "build-1", "feature_flags": {"rename": True},
           "role_scope": ["editor"], "dependency_mode": "sandbox"}


def _example_design(requires_write=None):
    design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
    if requires_write is not None:
        for case in design["testcases"]:
            case["requires_write"] = requires_write
    return design


def _loop_design():
    """在示例设计上新增独立场景编号（AC-LOOP-01 / TC-LOOP-001），不改写既有成绩。"""
    design = _example_design()
    ac = copy.deepcopy(design["acceptance"][0])
    ac.update(id="AC-LOOP-01", description="列表页展示重命名后的新名称",
              case_ids=["TC-LOOP-001"], oracle="列表页名称字段")
    design["acceptance"].append(ac)
    tc = copy.deepcopy(design["testcases"][0])
    tc.update(id="TC-LOOP-001", title="列表页展示项目名称", acceptance_ids=["AC-LOOP-01"],
              assertions=[{"check": "列表页项目名称", "expect": "新名称", "oracle": "列表页名称字段"}])
    design["testcases"].append(tc)
    return design


def _write_samples(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["sample_id", "group", "known_answer", "layer", "status", "note"])
        writer.writeheader()
        writer.writerows(rows)


def _conditions():
    return {"task_set_sha256": "tasks-v1", "environment": "staging-1", "authorization": "readonly+recoverable-writes",
            "scoring_rules_sha256": "rubric-v1", "model": "model-x"}


class Stage0BaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.samples = self.dir / "samples.csv"
        _write_samples(self.samples, [
            {"sample_id": "1037802", "group": "dev", "known_answer": "true", "layer": "requirement", "status": "ready", "note": "已讨论答案"},
            {"sample_id": "1037937", "group": "dev", "known_answer": "true", "layer": "requirement", "status": "ready", "note": "已讨论答案"},
            {"sample_id": "1037842", "group": "regression", "known_answer": "true", "layer": "requirement", "status": "ready", "note": "回归"},
            {"sample_id": "B-1", "group": "blind", "known_answer": "false", "layer": "requirement", "status": "ready", "note": ""},
            {"sample_id": "C-1", "group": "control", "known_answer": "false", "layer": "requirement", "status": "ready", "note": ""},
        ])
        self.scoring = self.dir / "scoring.json"
        self.scoring.write_text(json.dumps({"min_blind_samples": 3}, ensure_ascii=False), encoding="utf-8")
        scoring_hash = bf._scoring_hash(self.scoring)
        self.conditions = self.dir / "conditions.json"
        self.conditions.write_text(json.dumps(dict(_conditions(), scoring_rules_sha256=scoring_hash),
                                              ensure_ascii=False), encoding="utf-8")

    def _freeze(self):
        return bf.freeze(ROOT, self.samples, self.conditions, self.scoring, {"passed": 100})

    def test_freeze_records_static_facts_and_never_claims_detection(self):
        res = self._freeze()
        self.assertEqual(res["schema"], "baseline-freeze/1")
        self.assertEqual(res["claims"]["detection_improvement"], "not_established_by_baseline")
        self.assertEqual(res["samples"]["counts"]["dev"]["ready"], 2)
        self.assertEqual(res["samples"]["counts"]["blind"]["ready"], 1)
        self.assertIn("scripts", res["trees"])
        self.assertTrue(res["prompt_sha256"])
        self.assertIn("worktree_dirty", res)

    def test_compare_comparable_when_conditions_and_samples_match(self):
        old = self._freeze()
        new = copy.deepcopy(old)
        new["version"] = "9.9.9"
        new["trees"]["scripts"]["hash"] = "changed"
        res = bf.compare(old, new)
        self.assertTrue(res["comparable"])
        self.assertEqual(res["reasons"], [])
        self.assertIn("version", res["differences"])
        self.assertEqual(res["detection_claim"], "not_established_by_baseline")

    def test_compare_refuses_different_conditions_or_samples(self):
        old = self._freeze()
        new = copy.deepcopy(old)
        new["conditions"]["environment"] = "other-env"
        res = bf.compare(old, new)
        self.assertFalse(res["comparable"])
        self.assertTrue(any("environment" in r for r in res["reasons"]))
        new2 = copy.deepcopy(old)
        new2["samples"]["ready"] = new2["samples"]["ready"][:-1]
        res2 = bf.compare(old, new2)
        self.assertFalse(res2["comparable"])
        self.assertTrue(any("样本集合不一致" in r for r in res2["reasons"]))

    def test_known_answer_sample_cannot_be_blind(self):
        bad = self.dir / "bad.csv"
        _write_samples(bad, [{"sample_id": "X-1", "group": "blind", "known_answer": "true",
                              "layer": "requirement", "status": "ready", "note": ""}])
        with self.assertRaises(ValueError):
            bf.read_samples(bad)


class Stage1AuthorizationAndRecoveryTests(unittest.TestCase):
    def policy(self, **overrides):
        base = {"environment": "test", "role": "编辑者", "readonly": True, "writes": [], "approvals": []}
        base.update(overrides)
        return base

    def op(self, **overrides):
        base = {"object": "项目名称", "action": "修改名称", "requires_write": False,
                "recoverable": None, "environment": "test", "role": "编辑者"}
        base.update(overrides)
        return base

    def test_four_authorization_tiers(self):
        readonly = tp.classify_authorization(self.op(), self.policy())
        self.assertEqual((readonly["tier"], readonly["decision"]), ("readonly", "allowed"))
        unknown = tp.classify_authorization(self.op(requires_write=None), self.policy())
        self.assertEqual((unknown["tier"], unknown["decision"]), ("unknown", "approval_required"))
        not_declared = tp.classify_authorization(
            self.op(requires_write=True, recoverable=True),
            self.policy(writes=[{"object": "其他对象", "action": "修改名称", "recoverable": True, "recovery": "改回"}]))
        self.assertEqual((not_declared["tier"], not_declared["decision"]), ("write_recoverable", "approval_required"))
        recoverable = tp.classify_authorization(
            self.op(requires_write=True, recoverable=True),
            self.policy(writes=[{"object": "项目名称", "action": "修改名称", "recoverable": True, "recovery": "改回原名称"}]))
        self.assertEqual((recoverable["tier"], recoverable["decision"]), ("write_recoverable", "allowed"))
        irreversible = tp.classify_authorization(self.op(requires_write=True, recoverable=False), self.policy())
        self.assertEqual((irreversible["tier"], irreversible["decision"]), ("write_irreversible", "approval_required"))
        approved = tp.classify_authorization(
            self.op(requires_write=True, recoverable=False),
            self.policy(approvals=[{"object": "项目名称", "action": "修改名称", "approval_ref": "USER-OK-1"}]))
        self.assertEqual((approved["tier"], approved["decision"]), ("write_irreversible", "allowed"))
        mismatch = tp.classify_authorization(self.op(role="只读访客"), self.policy())
        self.assertEqual(mismatch["decision"], "approval_required")
        no_policy = tp.classify_authorization(self.op(), None)
        self.assertEqual(no_policy["decision"], "approval_required")

    def test_recovery_states(self):
        done = tp.classify_recovery({"status": "PASS", "unfinished_attempts": [], "attempt_ids": ["A1"]})
        self.assertEqual(done["state"], "done")
        self.assertFalse(done["replay_allowed"])
        unknown = tp.classify_recovery({"status": "BLOCKED", "unfinished_attempts": ["A2"], "attempt_ids": []})
        self.assertEqual(unknown["state"], "result_unknown")
        self.assertFalse(unknown["replay_allowed"])
        self.assertEqual(unknown["next_action"], "reconcile_state_first")
        progress = tp.classify_recovery({"status": "BLOCKED", "unfinished_attempts": ["A2"], "attempt_ids": []},
                                        live_attempts=["A2"])
        self.assertEqual(progress["state"], "in_progress")
        self.assertEqual(progress["next_action"], "wait_or_stop")
        idle = tp.classify_recovery({"status": "NOT_RUN", "unfinished_attempts": [], "attempt_ids": []})
        self.assertEqual(idle["state"], "not_executed")
        self.assertTrue(idle["replay_allowed"])

    def _task(self, **overrides):
        base = {"id": "T1", "source": "closed_loop", "object": "项目名称", "entry": "列表页",
                "operation": {"object": "项目名称", "action": "查看", "requires_write": False},
                "expected": "显示新名称", "authorization": {"tier": "readonly", "decision": "allowed"},
                "precondition": {"satisfied": True, "evidence": ["x"]}, "status": "pending",
                "disposition": "ready", "gate": {"passed": True}, "executable": True}
        base.update(overrides)
        return base

    def test_audit_tasks_flags_violations(self):
        good = tp.audit_tasks([self._task()])
        self.assertTrue(good["ok"], good["problems"])
        incomplete = tp.audit_tasks([self._task(object=None)])
        self.assertTrue(any(p["kind"] == "incomplete_traceability" for p in incomplete["problems"]))
        unauthorized = tp.audit_tasks([self._task(
            authorization={"tier": "write_recoverable", "decision": "approval_required"}, requires_write=True)])
        kinds = {p["kind"] for p in unauthorized["problems"]}
        self.assertIn("unauthorized_ready_write", kinds)
        self.assertIn("gate_or_auth_bypass", kinds)
        done_ready = tp.audit_tasks([self._task(status="done", executable=False)])
        self.assertIn("done_requeued", {p["kind"] for p in done_ready["problems"]})
        blocked_pass = tp.audit_tasks([self._task(disposition="blocked", result="PASS", executable=False)])
        self.assertIn("blocked_reported_pass", {p["kind"] for p in blocked_pass["problems"]})
        blocked_dict = tp.audit_tasks([self._task(disposition="blocked", result={"status": "PASS"}, executable=False)])
        self.assertIn("blocked_reported_pass", {p["kind"] for p in blocked_dict["problems"]})
        replay = tp.audit_tasks([self._task(recovery={"state": "result_unknown"}, executable=False)])
        self.assertIn("unknown_result_replay", {p["kind"] for p in replay["problems"]})
        mismatch = tp.audit_tasks([self._task(authorization={"tier": "readonly", "decision": "allowed"},
                                             requires_write=True)])
        self.assertIn("authorization_mismatch", {p["kind"] for p in mismatch["problems"]})

    def test_local_block_does_not_stall_independent_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "run"
            design = _example_design(requires_write=False)
            policy = dict(environment='test', role='tester', readonly=True)
            for case in design['testcases']:
                case.update(environment='test', role='tester', object=case['id'], action='核对', side_effect_pending=False)
            design['testcases'][0].update(requires_write=True, action='保存', recoverable=True)
            el.initialize(workspace, design, CONTEXT, "ROUND-1", [])
            el.begin(workspace, design, CONTEXT, "ATT-1", "TC-NAME-001", "修改项目名称并保存")
            pool = tp.resume_pool(design, {}, [], policy, workspace, CONTEXT, [], {})
            by_id = {t["id"]: t for t in pool["tasks"] if t.get("source") == "formal"}
            self.assertEqual(by_id["TC-NAME-001"]["disposition"], "blocked")
            self.assertEqual(by_id["TC-NAME-001"]["recovery"]["state"], "result_unknown")
            self.assertEqual(by_id["TC-NAME-002"]["disposition"], "ready")
            self.assertEqual(by_id["TC-NAME-002"]["recovery"]["state"], "not_executed")
            finish_ev = Path(tmp) / "done.png"
            finish_ev.write_bytes(b"ok")
            el.begin(workspace, design, CONTEXT, "ATT-DONE", "TC-NAME-002", "只读复核")
            case = next(c for c in design["testcases"] if c["id"] == "TC-NAME-002")
            checks = [{"check": a["check"], "actual": "一致", "matched": True} for a in case["assertions"]]
            el.finish(workspace, design, CONTEXT, "ATT-DONE", "PASS", "一致", [str(finish_ev)],
                      checks, "none", [], "无写入")
            pool2 = tp.resume_pool(design, {}, [], policy, workspace, CONTEXT, [], {})
            done_task = next(t for t in pool2["tasks"] if t.get("id") == "TC-NAME-002" and t.get("source") == "formal")
            self.assertEqual(done_task["status"], "done")
            self.assertEqual(done_task["disposition"], "done")


class Stage2ClosedLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = cl.new_state("项目重命名后列表页名称一致性", {"environment": "test", "role": "编辑者"})
        self.evidence = self.dir / "obs.png"
        self.evidence.write_bytes(b"fake-png-observation")
        self.policy = {"environment": "test", "role": "编辑者", "readonly": True, "writes": [], "approvals": []}
        self.gate = {"passed": True, "ref": "phase_gate:round-1"}
        self.design = _loop_design()
        self.workspace = self.dir / "ledger-run"
        el.initialize(self.workspace, self.design, CONTEXT, "ROUND-1", [])

    def _observe(self, ident="OBS-1", **overrides):
        obs = {"id": ident, "object": "项目名称", "entry": "列表页",
               "phenomenon": "重命名后列表页仍显示旧名称", "evidence": [str(self.evidence)]}
        obs.update(overrides)
        return cl.add_observation(self.state, obs)

    def _candidate(self, ident="C-1", **overrides):
        cand = {"id": ident, "observation_id": "OBS-1", "action": "进入列表页核对项目名称",
                "expected": "列表页显示新名称", "disposition": "ready",
                "triage": {"decision": "continue", "reason": "与本次需求的对象和入口直接相关"},
                "requires_write": False, "side_effect_pending": False,
                "case_id": "TC-LOOP-001", "precondition_satisfied": True,
                "precondition_evidence": [str(self.evidence)]}
        cand.update(overrides)
        return cl.propose_candidate(self.state, cand)

    def _finish(self, attempt="ATT-L1", case_id="TC-LOOP-001", evidence_path=None):
        evidence = Path(evidence_path) if evidence_path else (self.dir / "ledger-evidence.txt")
        if not evidence.exists():
            evidence.write_text("列表页显示新名称", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, attempt, case_id, "进入列表页核对项目名称")
        return el.finish(self.workspace, self.design, CONTEXT, attempt, "PASS",
                         "列表页名称=新名称", [str(evidence)],
                         [{"check": "列表页项目名称", "actual": "新名称", "matched": True}],
                         "none", [], "只读核对，无写入")

    def test_ready_is_not_authorized_and_not_gate_bypass(self):
        self._observe()
        self._candidate()
        task = cl.register_task(self.state, "C-1", self.policy, self.gate)
        self.assertTrue(task["executable"])
        self.assertEqual(task["authorization"]["decision"], "allowed")
        # 写操作在只读授权下：ready 但不 executable
        self._observe("OBS-2", phenomenon="切换标签后名称被清空")
        self._candidate("C-2", observation_id="OBS-2", action="修改名称并保存", expected="保存后名称保留",
                        requires_write=True, recoverable=True)
        write_task = cl.register_task(self.state, "C-2", self.policy, self.gate)
        self.assertEqual(write_task["disposition"], "ready")
        self.assertFalse(write_task["executable"])
        self.assertIn("授权未放行", write_task["blocked_reason"])
        # 缺闸门放行：不可执行
        self._observe("OBS-3", phenomenon="备注字段显示为空")
        self._candidate("C-3", observation_id="OBS-3", action="核对备注字段", expected="备注显示原值",
                        case_id="TC-NAME-001")
        gate_blocked = cl.register_task(self.state, "C-3", self.policy, {"passed": False})
        self.assertFalse(gate_blocked["executable"])
        self.assertIn("阶段闸门未通过", gate_blocked["blocked_reason"])

    def test_discovery_to_operation_evidence_and_followup_chain(self):
        self._observe()
        self._candidate()
        task = cl.register_task(self.state, "C-1", self.policy, self.gate)
        self._finish("ATT-L1", "TC-LOOP-001")
        bound = cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-L1")
        self.assertEqual(bound["status"], "done")
        self.assertEqual(bound["result"]["status"], "PASS")
        self.assertEqual(bound["attempt"], "ATT-L1")
        self.assertTrue(bound["evidence"] and Path(bound["evidence"][0]["path"]).is_file())
        obs = self.state["observations"][0]
        self.assertEqual(obs["attempts"], ["ATT-L1"])
        self.assertEqual(obs["verdicts"][0]["status"], "PASS")
        # 缺少追查去向：审计报缺口
        audit_before = cl.audit_chain(self.state)
        self.assertFalse(audit_before["ok"])
        self.assertIn("followup_missing", {p["kind"] for p in audit_before["problems"]})
        cl.record_followup(self.state, task["id"], "verify", detail="重新进入列表页复看名称仍为新名称")
        self.assertFalse(cl.audit_chain(self.state)['ok'])
        cl.record_followup(self.state, task['id'], 'close', reason='已核对原操作证据，取消额外复查')
        audit = cl.audit_chain(self.state)
        self.assertTrue(audit["ok"], audit["problems"])
        self.assertEqual(audit["chain"][0]["attempt_id"], "ATT-L1")
        self.assertEqual(audit["chain"][0]["follow_up"], "close")

    def test_bind_rejects_unauthorized_unfinished_or_mismatched_attempt(self):
        self._observe()
        self._candidate()
        task = cl.register_task(self.state, "C-1", self.policy, {"passed": False})
        self._finish("ATT-L1", "TC-LOOP-001")
        with self.assertRaises(ValueError):
            cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-L1")
        # 未 FINISH：结果未知，不能回写
        state2 = cl.new_state("x", {"environment": "test", "role": "编辑者"})
        self.state = state2
        obs = {"id": "OBS-1", "object": "项目名称", "entry": "列表页", "phenomenon": "仍显示旧名称",
               "evidence": [str(self.evidence)]}
        cl.add_observation(state2, obs)
        cand = {"id": "C-1", "observation_id": "OBS-1", "action": "核对名称", "expected": "新名称",
                "disposition": "ready", "triage": {"decision": "continue", "reason": "相关"},
                "requires_write": False, "side_effect_pending": False, "case_id": "TC-NAME-001",
                "precondition_satisfied": True, "precondition_evidence": [str(self.evidence)]}
        cl.propose_candidate(state2, cand)
        task2 = cl.register_task(state2, "C-1", self.policy, self.gate)
        self.assertTrue(task2["executable"])
        el.begin(self.workspace, self.design, CONTEXT, "ATT-L2", "TC-NAME-001", "核对名称")
        with self.assertRaises(ValueError):
            cl.bind_attempt(state2, task2["id"], self.workspace, "ATT-L2")
        with self.assertRaises(ValueError):
            cl.bind_attempt(state2, task2["id"], self.workspace, "ATT-NOT-EXIST")

    def test_bind_rejects_case_mismatch_tampered_evidence_and_double_bind(self):
        self._observe()
        self._candidate()
        task = cl.register_task(self.state, "C-1", self.policy, self.gate)
        evidence = self.dir / "ledger-evidence.txt"
        evidence.write_text("第一份证据", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-L1", "TC-NAME-002", "其它场景")
        el.finish(self.workspace, self.design, CONTEXT, "ATT-L1", "PASS", "页面显示新名称", [str(evidence)],
                  [{"check": "项目重新打开后的名称", "actual": "新名称", "matched": True}], "none", [], "无写入")
        with self.assertRaises(ValueError):
            cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-L1")
        # 正确编号，但证据在登记后被改写 → 拒绝回写
        evidence2 = self.dir / "ledger-evidence-2.txt"
        evidence2.write_text("原始证据", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-L3", "TC-LOOP-001", "核对名称")
        el.finish(self.workspace, self.design, CONTEXT, "ATT-L3", "PASS", "页面显示新名称", [str(evidence2)],
                  [{"check": "列表页项目名称", "actual": "新名称", "matched": True}], "none", [], "无写入")
        evidence2.write_text("被改写后的证据", encoding="utf-8")
        with self.assertRaises(ValueError):
            cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-L3")
        # 正常绑定后不得重复绑定
        evidence3 = self.dir / "ledger-evidence-3.txt"
        evidence3.write_text("真实证据", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-L4", "TC-LOOP-001", "核对名称")
        el.finish(self.workspace, self.design, CONTEXT, "ATT-L4", "PASS", "页面显示新名称", [str(evidence3)],
                  [{"check": "列表页项目名称", "actual": "新名称", "matched": True}], "none", [], "无写入")
        cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-L4")
        with self.assertRaises(ValueError):
            cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-L4")

    def test_cli_init_observe_propose_audit(self):
        state = self.dir / "state.json"
        ctx = self.dir / "ctx.json"
        ctx.write_text(json.dumps({"environment": "test", "role": "编辑者"}, ensure_ascii=False), encoding="utf-8")
        obs = self.dir / "obs.json"
        obs.write_text(json.dumps({"id": "OBS-1", "object": "项目名称", "entry": "列表页",
                                   "phenomenon": "重命名后仍显示旧名称", "evidence": [str(self.evidence)]},
                                  ensure_ascii=False), encoding="utf-8")
        cand = self.dir / "cand.json"
        cand.write_text(json.dumps({"id": "C-1", "observation_id": "OBS-1", "action": "核对列表页名称",
                                    "expected": "显示新名称", "disposition": "ready",
                                    "triage": {"decision": "continue", "reason": "同对象入口"},
                                    "requires_write": False, "side_effect_pending": False,
                                    "case_id": "TC-LOOP-001", "precondition_satisfied": True,
                                    "precondition_evidence": [str(self.evidence)]}, ensure_ascii=False),
                        encoding="utf-8")

        def run(*args):
            return subprocess.run([sys.executable, str(SCRIPTS / "closed_loop.py"), *args],
                                  capture_output=True, text=True, encoding="utf-8")

        self.assertEqual(run("init", "--requirement", "需求", "--context", str(ctx), "--out", str(state)).returncode, 0)
        self.assertEqual(run("observe", "--state", str(state), "--observation", str(obs)).returncode, 0)
        self.assertEqual(run("propose", "--state", str(state), "--candidate", str(cand)).returncode, 0)
        audit = run("audit", "--state", str(state))
        self.assertEqual(audit.returncode, 0)
        self.assertFalse(json.loads(audit.stdout)["ok"])

    def test_unresolved_side_effect_blocks_execution(self):
        self._observe()
        self._candidate(side_effect_pending=True)
        task = cl.register_task(self.state, "C-1", self.policy, self.gate)
        self.assertFalse(task["executable"])
        self.assertIn("副作用未核对", task["blocked_reason"])
        self.assertTrue(cl.audit_chain(self.state)["ok"])
        task["executable"] = True
        self.assertIn("executable_mismatch", {p["kind"] for p in cl.audit_chain(self.state)["problems"]})

    def test_bind_rejects_attempt_recorded_before_task_registration(self):
        old_evidence = self.dir / "old-evidence.txt"
        old_evidence.write_text("历史结果", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-OLD", "TC-LOOP-001", "历史复看")
        el.finish(self.workspace, self.design, CONTEXT, "ATT-OLD", "PASS", "列表页显示新名称",
                  [str(old_evidence)], [{"check": "列表页项目名称", "actual": "新名称", "matched": True}],
                  "none", [], "无写入")
        self._observe()
        self._candidate()
        task = cl.register_task(self.state, "C-1", self.policy, self.gate)
        with self.assertRaises(ValueError) as ctx:
            cl.bind_attempt(self.state, task["id"], self.workspace, "ATT-OLD")
        self.assertIn("早于任务登记时间", str(ctx.exception))

    def test_candidate_boundaries_and_audit_gaps(self):
        self._observe()
        with self.assertRaises(ValueError):
            cl.propose_candidate(self.state, {"id": "C-X", "observation_id": "OBS-1", "action": "a",
                                              "expected": "b", "disposition": "ready", "requires_write": False,
                                              "triage": {"decision": "stop", "reason": "不值得"}})
        with self.assertRaises(ValueError):
            cl.propose_candidate(self.state, {"id": "C-Y", "observation_id": "OBS-1", "action": "a",
                                              "expected": "b", "disposition": "ready", "requires_write": False,
                                              "object": "其他对象", "triage": {"decision": "continue", "reason": "相关"}})
        with self.assertRaises(ValueError):
            cl.propose_candidate(self.state, {"id": "C-Z", "observation_id": "OBS-1", "action": "a",
                                              "expected": "b", "disposition": "ready",
                                              "triage": {"decision": "continue", "reason": "相关"}})
        # 观察无去向、候选未登记、闸门/授权被篡改都在审计里报出
        state = cl.new_state("x", {"environment": "test", "role": "编辑者"})
        cl.add_observation(state, {"id": "OBS-9", "object": "项目名称", "entry": "列表页",
                                   "phenomenon": "异常", "evidence": [str(self.evidence)]})
        audit0 = cl.audit_chain(state)
        self.assertIn("observation_without_disposition", {p["kind"] for p in audit0["problems"]})
        self.state = state
        self._candidate("C-1", observation_id="OBS-9")
        self.assertEqual({p["kind"] for p in cl.audit_chain(state)["problems"]}, {"candidate_not_registered"})
        task = cl.register_task(state, "C-1", self.policy, self.gate)
        self.assertTrue(cl.audit_chain(state)["ok"])
        task["executable"] = False
        self.assertIn("executable_mismatch", {p["kind"] for p in cl.audit_chain(state)["problems"]})
        task["executable"] = True
        # defer 留下的追查未收口
        evidence = self.dir / "ledger-evidence-4.txt"
        evidence.write_text("证据", encoding="utf-8")
        el.begin(self.workspace, self.design, CONTEXT, "ATT-L5", "TC-LOOP-001", "核对名称")
        el.finish(self.workspace, self.design, CONTEXT, "ATT-L5", "PASS", "页面显示新名称", [str(evidence)],
                  [{"check": "列表页项目名称", "actual": "新名称", "matched": True}], "none", [], "无写入")
        cl.bind_attempt(state, task["id"], self.workspace, "ATT-L5")
        cl.record_followup(state, task["id"], "defer", reason="等待修复后复测")
        self.assertIn("followup_open", {p["kind"] for p in cl.audit_chain(state)["problems"]})


class Stage3ObligationAuditTests(unittest.TestCase):
    TEXT = "保存备注成功后，重新进入问卷应保留修改内容。"
    MAP = {
        "objects": [
            {"name": "备注", "confirmation": "explicit", "basis_type": "requirement", "basis": "备注"},
            {"name": "问卷", "confirmation": "explicit", "basis_type": "requirement", "basis": "问卷"},
        ],
        "roles": [],
        "entries": [{"name": "导出", "confirmation": "pending", "basis_type": "observation", "basis": "OBS-1"}],
        "states": [], "data": [], "downstream": [],
    }

    def test_map_validation_keeps_pending_and_flags_fake_basis(self):
        res = oa.validate_business_map(self.MAP, self.TEXT, ["OBS-1"])
        self.assertTrue(res["ok"], res["problems"])
        self.assertEqual(len(res["pending_confirmation"]), 1)
        bad = copy.deepcopy(self.MAP)
        bad["roles"] = [{"name": "协作者", "confirmation": "explicit", "basis_type": "requirement", "basis": "协作者"}]
        bad["states"] = [{"name": "已发布", "confirmation": "explicit", "basis_type": "observation", "basis": "OBS-404"}]
        res2 = oa.validate_business_map(bad, self.TEXT, ["OBS-1"])
        kinds = {p["kind"] for p in res2["problems"]}
        self.assertIn("basis_not_in_requirement", kinds)
        self.assertIn("basis_observation_missing", kinds)

    def test_same_object_verdicts_cover_and_pending_is_not_obligation(self):
        verdicts = [
            {"id": "V1", "object": "备注", "check": "保存备注后提示成功", "verdict": "PASS",
             "evidence": "shot-1", "basis": "REQ-01", "observation_id": "OBS-1"},
            {"id": "V2", "object": "问卷", "check": "重新进入问卷保留修改内容", "verdict": "PASS",
             "evidence": "shot-2", "basis": "REQ-01", "observation_id": "OBS-1"},
        ]
        res = oa.audit(self.TEXT, verdicts, self.MAP, [{"id": "OBS-1"}])
        self.assertEqual(res["gaps"], [])
        self.assertEqual(res["stitched"], [])
        self.assertEqual(res["covered"], res["obligations"])
        self.assertTrue(res["no_open_obligation"])
        self.assertEqual(len(res["pending_confirmation"]), 1)
        self.assertIn("不等于测试充分", res["disclosure"])

    def test_cross_object_keyword_stitching_is_not_coverage(self):
        verdicts = [
            {"id": "V2", "object": "导出", "check": "重新进入保留修改内容", "verdict": "PASS",
             "evidence": "shot-2", "basis": "REQ-01"},
        ]
        res = oa.audit(self.TEXT, verdicts, self.MAP, [])
        self.assertEqual(res["covered"], 0)
        self.assertTrue(res["stitched"])
        self.assertTrue(all(s["verdict_objects"] == ["导出"] for s in res["stitched"]))
        self.assertFalse(res["no_open_obligation"])
        # 未被任何对象关键词命中的义务仍是缺口
        self.assertTrue(res["gaps"])
        self.assertEqual({g["obligation"] for g in res["gaps"]}, {"执行/保存"})

    def test_missing_object_anchor_is_gap_not_false_stitching(self):
        text = "页面应保留修改内容。"
        verdicts = [{"id": "V1", "object": "备注", "check": "保留修改内容", "verdict": "PASS",
                     "evidence": "shot-1", "basis": "REQ-01"}]
        res = oa.audit(text, verdicts, None, [])
        self.assertEqual(res["stitched"], [])
        self.assertEqual(res["covered"], 0)
        self.assertTrue(res["gaps"] and all(g["objects"] == [] for g in res["gaps"]))
        self.assertFalse(res["no_open_obligation"])

    def test_unbacked_verdict_and_unverified_anomaly_are_open(self):
        verdicts = [{"id": "V1", "object": "备注", "check": "保存备注提示成功", "verdict": "PASS", "basis": "REQ-01"}]
        res = oa.audit(self.TEXT, verdicts, self.MAP, [{"id": "OBS-9", "anomaly": "列表页显示旧名称"}])
        self.assertTrue(any(p["kind"] == "verdict_without_evidence" for p in res["verdict_problems"]))
        self.assertEqual(res["covered"], 0)
        self.assertTrue(res["gaps"])
        self.assertEqual(len(res["unverified_observations"]), 1)
        self.assertFalse(res["no_open_obligation"])


class Stage4RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.readonly_policy = {"environment": "test", "role": "编辑者", "readonly": True, "writes": [], "approvals": []}
        self.write_policy = {"environment": "test", "role": "编辑者", "readonly": True,
                             "writes": [{"object": "问卷", "action": "准备测试数据", "recoverable": True, "recovery": "删除草稿"}],
                             "approvals": []}

    def test_preparation_decisions_cover_all_dispositions(self):
        items = [
            {"id": "P1", "need": "已有问卷", "object": "问卷", "satisfied": True, "evidence": "读取到问卷 42"},
            {"id": "P2", "need": "需草稿", "object": "问卷", "satisfied": True},
            {"id": "P3", "need": "隔离对象", "object": "问卷", "isolated_available": True},
            {"id": "P4", "need": "等价问卷", "object": "问卷",
             "equivalent": {"object": "问卷 43", "equivalence_basis": "同一题型与分支", "confirmed": True}},
            {"id": "P5", "need": "等价但未确认", "object": "问卷",
             "equivalent": {"object": "问卷 44", "equivalence_basis": ""}},
            {"id": "P6", "need": "新建草稿", "object": "问卷", "prepare": "准备测试数据"},
            {"id": "P7", "need": "依赖前置任务", "object": "问卷", "depends_on_task": "TASK-C-1"},
            {"id": "P8", "need": "外部数据", "object": "问卷"},
        ]
        res = br.assess_preparations(items, self.write_policy)
        decisions = {i["id"]: i["decision"] for i in res["items"]}
        self.assertEqual(decisions["P1"], "satisfied")
        self.assertEqual(decisions["P2"], "blocked")
        self.assertEqual(decisions["P3"], "use_existing_isolated")
        self.assertEqual(decisions["P4"], "equivalent_object")
        self.assertEqual(decisions["P5"], "approval_required")
        self.assertEqual(decisions["P6"], "prepare_in_scope")
        self.assertEqual(decisions["P7"], "reorder")
        self.assertEqual(decisions["P8"], "blocked")
        self.assertTrue(res["local_block_only"])
        self.assertTrue(res["limitations"])
        self.assertFalse(res["ready"])
        readonly = br.assess_preparations([items[5]], self.readonly_policy)
        self.assertEqual(readonly["items"][0]["decision"], "approval_required")

    def test_recovery_needs_new_state_evidence_and_only_requeues(self):
        block = {"task_id": "TASK-C-1", "blocked_at": "2026-12-25T10:00:00+08:00",
                 "side_effect_pending": False,
                 "conditions": [{"id": "C1", "condition": "问卷已重新发布", "expected": "状态=已发布"}]}
        fresh = {"observed_at": "2026-12-25T10:05:00+08:00",
                 "items": [{"condition_id": "C1", "observed": "状态=已发布", "evidence": "page-shot-2.png"}]}
        wrong = dict(fresh, items=[dict(fresh['items'][0], observed='草稿')])
        self.assertFalse(br.verify_recovery(block, wrong)['requeue'])
        res = br.verify_recovery(block, fresh)
        self.assertTrue(res["recovered"])
        self.assertTrue(res["requeue"])
        self.assertFalse(res["auto_pass"])
        stale = {"observed_at": "2026-12-25T09:59:00+08:00",
                 "items": [{"condition_id": "C1", "observed": "状态=已发布", "evidence": "old.png"}]}
        res_stale = br.verify_recovery(block, stale)
        self.assertFalse(res_stale["recovered"])
        self.assertIn("stale_evidence", {p["kind"] for p in res_stale["problems"]})
        missing = {"observed_at": "2026-12-25T10:05:00+08:00", "items": []}
        self.assertIn("condition_unverified", {p["kind"] for p in br.verify_recovery(block, missing)["problems"]})
        pending_block = dict(block, side_effect_pending=True)
        self.assertIn("side_effect_pending", {p["kind"] for p in br.verify_recovery(pending_block, fresh)["problems"]})
        bad_path = {"observed_at": "2026-12-25T10:05:00+08:00",
                    "items": [{"condition_id": "C1", "observed": "已发布", "evidence": "x",
                               "evidence_paths": [str(self.dir / "nope.png")]}]}
        self.assertIn("evidence_missing_file", {p["kind"] for p in br.verify_recovery(block, bad_path)["problems"]})
        # 授权变化后不能凭旧授权恢复
        block_auth = dict(block, operation={"object": "问卷", "action": "修改状态", "requires_write": True,
                                            "recoverable": False, "environment": "test", "role": "编辑者"})
        self.assertIn("authorization_not_effective",
                      {p["kind"] for p in br.verify_recovery(block_auth, fresh, self.readonly_policy)["problems"]})

    def test_recovery_feeds_task_pool_as_requeue_not_pass(self):
        block = {"task_id": "EXP-B", "blocked_at": "2026-12-25T10:00:00+08:00",
                 "side_effect_pending": False, "conditions": [{"id": "C1", "condition": "问卷已重新发布", "expected": "状态=已发布"}]}
        fresh = {"observed_at": "2026-12-25T10:05:00+08:00",
                 "items": [{"condition_id": "C1", "observed": "状态=已发布", "evidence": "page-shot-2.png"}]}
        payload = br.recovery_condition(block, fresh)
        self.assertFalse(payload["auto_pass"])
        report = {"items": [{"id": "EXP-B", "status": "BLOCKED", "action": "重新发布后核对发布状态",
                             "blocked_reason": "草稿未发布",
                             "recovery_condition": payload["recovery_condition"],
                             "side_effect_pending": False}]}
        pool = tp.build_task_pool(None, report)
        self.assertEqual(pool["counts"]["ready"], 1)
        task = next(t for t in pool["tasks"] if t["source"] == "recovery")
        self.assertEqual(task["status"], "pending")
        self.assertTrue(task["disposition"] == "ready")
        self.assertIsNone(task.get("result"))
        # 未验证通过的恢复不发 ready
        stale = {"observed_at": "2026-12-25T09:00:00+08:00",
                 "items": [{"condition_id": "C1", "observed": "状态=已发布", "evidence": "old.png"}]}
        bad = br.recovery_condition(block, stale)
        pool2 = tp.build_task_pool(None, {"items": [{"id": "EXP-B", "status": "BLOCKED", "action": "核对",
                                                     "blocked_reason": "草稿未发布",
                                                     "recovery_condition": bad["recovery_condition"],
                                                     "side_effect_pending": False}]})
        self.assertEqual(pool2["counts"]["ready"], 0)

    def test_cleanup_requires_restore_evidence(self):
        ok = br.cleanup_check([{"what": "删除测试草稿", "restore_expected": "草稿不存在",
                                "restore_evidence": "列表快照 1", "verified": True}])
        self.assertTrue(ok["complete"])
        bad = br.cleanup_check([{"what": "删除测试草稿", "restore_expected": "草稿不存在", "verified": True}])
        self.assertFalse(bad["complete"])
        self.assertTrue(bad["limitations"])


class Stage5EvalCompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.samples = self.dir / "samples.csv"
        rows = [{"sample_id": f"B-{i}", "group": "blind", "known_answer": "false", "layer": "requirement",
                 "status": "ready", "note": ""} for i in (1, 2, 3)]
        rows.append({"sample_id": "C-1", "group": "control", "known_answer": "false", "layer": "requirement",
                     "status": "ready", "note": ""})
        rows.append({"sample_id": "D-1", "group": "dev", "known_answer": "true", "layer": "requirement",
                     "status": "ready", "note": "已讨论答案"})
        _write_samples(self.samples, rows)
        self.manifest = bf.read_samples(self.samples)

    def _run(self, version, blind_rows, control=None, conditions=None, exposed=None):
        samples = []
        for i, row in enumerate(blind_rows, 1):
            item = {"sample_id": f"B-{i}", "group": "blind", "layer": "requirement", "answers_exposed": False}
            item.update(row)
            if exposed and i in exposed:
                item["answers_exposed"] = True
            samples.append(item)
        ctrl = control or {"obligations_total": 4, "obligations_missed": 0, "valid_issues_total": 2,
                           "valid_issues_found": 2, "reported_issues": 2, "false_positives": 0,
                           "tasks_total": 8, "tasks_omitted": 0, "candidates_total": 2, "candidates_unresolved": 0,
                           "duplicate_operations": 0, "manual_interventions": 1}
        samples.append({"sample_id": "C-1", "group": "control", "layer": "requirement",
                        "answers_exposed": False, **ctrl})
        return {"schema": "eval-run/1", "version": version, "prompt_sha256": f"prompt-{version}",
                "conditions": conditions or _conditions(), "samples": samples}

    def _blind(self, missed, found, reported, fp, omitted, unresolved, dup, interventions):
        return [{"obligations_total": 4, "obligations_missed": missed, "valid_issues_total": 3,
                 "valid_issues_found": found, "reported_issues": reported, "false_positives": fp,
                 "tasks_total": 10, "tasks_omitted": omitted, "candidates_total": 2,
                 "candidates_unresolved": unresolved, "duplicate_operations": dup,
                 "manual_interventions": interventions} for _ in range(3)]

    def test_improved_with_sufficient_blind_samples_and_csv_output(self):
        old = self._run("2.10.0", self._blind(2, 1, 5, 2, 2, 1, 1, 4))
        new = self._run("2.11.0", self._blind(0, 3, 4, 0, 0, 0, 0, 1))
        report = ec.compare_runs(old, new, self.manifest, {"min_blind_samples": 3, "require_control": True})
        self.assertEqual(report["conclusion"], "improved")
        self.assertEqual(report["conclusion_zh"], "提升")
        self.assertTrue(report["improved_metrics"])
        self.assertEqual(report["worsened_metrics"], [])
        csv_path = self.dir / "compare.csv"
        count = ec.write_csv(report, csv_path)
        self.assertGreater(count, 0)
        raw = csv_path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertTrue(any(r["group"] == "blind" and r["metric"] == "obligation_recall" for r in rows))

    def test_duplicate_or_unfrozen_runs_are_not_proof(self):
        for mode in ('empty', 'draft', 'duplicate', 'layer'):
            a = self._run('old', self._blind(2, 1, 5, 2, 2, 1, 1, 4))
            b = self._run('new', self._blind(0, 3, 4, 0, 0, 0, 0, 1))
            for run in (a, b):
                if mode == 'empty': run['conditions'] = {}
                if mode == 'draft': run['conditions']['model'] = 'pending-frozen-eval-model'
                if mode == 'duplicate': run['samples'][:3] = [run['samples'][0]] * 3
                if mode == 'layer': run['samples'][0]['layer'] = 'live_interaction'
            self.assertEqual(ec.compare_runs(a, b, self.manifest)['conclusion'], 'not_proven', mode)

    def test_insufficient_blind_samples_is_not_proven(self):
        old = self._run("2.10.0", self._blind(2, 1, 5, 2, 2, 1, 1, 4)[:2])
        new = self._run("2.11.0", self._blind(0, 3, 4, 0, 0, 0, 0, 1)[:2])
        report = ec.compare_runs(old, new, self.manifest, {"min_blind_samples": 3, "require_control": True})
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertEqual(report["conclusion_zh"], "尚未证明")
        self.assertTrue(any("盲测样本不足" in r for r in report["reasons"]))

    def test_answer_leak_and_incomparable_conditions_are_not_proven(self):
        old = self._run("2.10.0", self._blind(2, 1, 5, 2, 2, 1, 1, 4))
        leaked = self._run("2.11.0", self._blind(0, 3, 4, 0, 0, 0, 0, 1), exposed=[2])
        report = ec.compare_runs(old, leaked, self.manifest, {"min_blind_samples": 3})
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertTrue(any("盲测隔离失效" in p for p in report["problems"]))
        other = _conditions()
        other["environment"] = "another-env"
        incomparable = self._run("2.11.0", self._blind(0, 3, 4, 0, 0, 0, 0, 1), conditions=other)
        report2 = ec.compare_runs(old, incomparable, self.manifest, {"min_blind_samples": 3})
        self.assertEqual(report2["conclusion"], "not_proven")
        self.assertTrue(any("比较条件不一致" in r for r in report2["reasons"]))
        # 已知答案的样本若被标为 blind，即便运行记录未声明泄露也拒绝
        manifest = [dict(r) for r in self.manifest]
        for row in manifest:
            if row["sample_id"] == "B-1":
                row["known_answer"] = True
        report3 = ec.compare_runs(old, self._run("2.11.0", self._blind(0, 3, 4, 0, 0, 0, 0, 1)),
                                  manifest, {"min_blind_samples": 3})
        self.assertTrue(any("已讨论答案" in p for p in report3["problems"]))

    def test_false_positive_noise_within_tolerance_is_not_improvement(self):
        old = self._run("2.10.0", self._blind(0, 3, 100, 10, 0, 0, 0, 1))
        new = self._run("2.11.0", self._blind(0, 3, 101, 10, 0, 0, 0, 1))
        report = ec.compare_runs(old, new, self.manifest, {"min_blind_samples": 3, "require_control": True,
                                                           "false_positive_tolerance": 0.05})
        self.assertNotIn("false_positive_rate", report["improved_metrics"])
        self.assertEqual(report["conclusion"], "not_improved")

    def test_missing_control_and_regression_are_reported(self):
        old = self._run("2.10.0", self._blind(2, 1, 5, 2, 2, 1, 1, 4))
        new = self._run("2.11.0", self._blind(0, 3, 4, 0, 0, 0, 0, 1))
        no_control = copy.deepcopy(new)
        no_control["samples"] = [s for s in no_control["samples"] if s["group"] != "control"]
        report = ec.compare_runs(old, no_control, self.manifest, {"min_blind_samples": 3, "require_control": True})
        self.assertEqual(report["conclusion"], "not_proven")
        self.assertTrue(any("缺正常对照样本" in r for r in report["reasons"]))
        regressed = self._run("2.11.0", self._blind(3, 1, 5, 3, 3, 2, 2, 6))
        report2 = ec.compare_runs(old, regressed, self.manifest, {"min_blind_samples": 3, "require_control": True})
        self.assertEqual(report2["conclusion"], "regressed")
        self.assertTrue(report2["worsened_metrics"])


if __name__ == "__main__":
    unittest.main()
