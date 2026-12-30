import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "phase_gate.py"


class PhaseGateTestBase(unittest.TestCase):
    def setUp(self):
        if not SCRIPT.exists():
            self.fail("Missing three-phase execution gate: scripts/phase_gate.py")
        spec = importlib.util.spec_from_file_location("phase_gate", SCRIPT)
        self.pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pg)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.handoff_dir = self.folder / "handoff"
        self.handoff_dir.mkdir()
        self.state_path = self.folder / "phase-state.json"
        self.state = self.pg.init_state(self.state_path, "TASK-1", "SESS-1",
                                        self.pg.ROUTING["plan"]["model_class"],
                                        self.pg.ROUTING["plan"]["model_hint"])
        self.artifacts = self._write_artifacts()

    def _write_artifacts(self):
        """plan→execute 交接的三件真实产物：评审结论、用例集、对抗 plan。"""
        made = {}
        for name in ("review-result.json", "cases-demo.json", "adversarial-plan.json"):
            path = self.folder / name
            path.write_text("{}", encoding="utf-8")
            made[name.split("-")[0]] = str(path)
        return [made["review"], made["cases"], made["adversarial"]]

    def submit_phase(self, phase, session="SESS-1", **kwargs):
        kwargs.setdefault("artifacts", self.artifacts if phase == "execute" else None)
        kwargs.setdefault("model_class", self.pg.ROUTING[phase]["model_class"])
        return self.pg.submit(self.state, phase, session=session, **kwargs)

    def clean_collection_file(self):
        """新契约：完整 happy path 的 execute 收尾包含合规采集记录。"""
        folder = Path(self.tmp.name) / "collection"
        folder.mkdir(exist_ok=True)
        record = {"id": "OBS-1", "tc_ref": "TC-1", "collection_state": "collected",
                  "action_sequence": [{"step": 1, "action": "click", "target": "提交"}],
                  "evidence_paths": ["evidence/step1.png"],
                  "observed": {"page": "提示已保存"}}
        path = folder / "clean.jsonl"
        if not path.exists():
            path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def check(self, **kwargs):
        """带齐风险假设与回归影响面的裁决前置检查（缺任一项都该被压上限）。"""
        kwargs.setdefault("assumptions", {"reviewed": True, "items": []})
        kwargs.setdefault("regression", {"changed_areas": ["AI 主页整页替换"],
                                         "candidates": [{"id": "RG-01", "basis": "旧会话列表渲染"}]})
        return self.pg.check_verdict(self.state, **kwargs)

    def session_for(self, phase):
        return f"SESS-{self.pg.PHASES.index(phase) + 1}"

    def resume(self, phase, model_class=None, user_confirm=None, session=None):
        """模拟用户在新会话里粘回交接包原确认文本（或显式传入文本）。"""
        prior = self.pg.PHASES[self.pg.PHASES.index(phase) - 1]
        handoff = self.state["phases"][prior]["handoff"]
        if user_confirm is None:
            data = json.loads(Path(handoff["json"]).read_text(encoding="utf-8"))
            user_confirm = data["confirm_text"]
        return self.pg.resume(self.state, phase, session or self.session_for(phase),
                              user_confirm,
                              model_class or self.pg.ROUTING[phase]["model_class"],
                              self.pg.ROUTING[phase]["model_hint"])

    def finish_phase(self, phase, model_classes=None):
        """跨会话走完一个阶段：resume → start → complete → submit 下一阶段 → checkpoint。"""
        model_classes = model_classes or {}
        session = self.session_for(phase)
        if phase == "plan":
            # 规划阶段的模型来自起始会话：用会话记录模拟“这一阶段实际用的模型”
            if model_classes.get("plan"):
                self.state["sessions"][0]["model_class"] = model_classes["plan"]
        else:
            self.resume(phase, model_classes.get(phase))
        self.pg.start(self.state, phase, session)
        # 执行阶段收尾必须交攻击覆盖结论，否则“铺得全”会当成“打得深”过门
        coverage = ({"verdict_ceiling": "通过", "gaps": [], "attack_density": 0.4}
                    if phase == "execute" else None)
        # 探索清单 gate 与攻击覆盖同级：SKILL 把它写成批次结论硬前置
        exploration = ({
            "verdict_ceiling": "通过",
            "ready_pending": 0,
            "missing_views": [],
            "failed_items": [],
            "traversal_recorded": True,
            "mandatory_attributes": {"security": "covered", "compatibility": "covered",
                                     "copy": "covered"},
            "message": "无未消费候选、必查视角均有记录且含控件遍历条目",
        } if phase == "execute" else None)
        # 统一交付清单：完整 happy path 的 adjudicate 收尾包含真实 manifest，
        # 否则「所有门禁都齐了」的夹具会变成「漏交统一交付」而压待核实。
        delivery = None
        if phase == "adjudicate":
            # 统一交付角色表共 12 项；夹具补齐真实文件，避免"完整路径"被交付缺口压档。
            (self.folder / "ledger-r1").mkdir(exist_ok=True)
            for name, content in (
                    ("findings.jsonl", "[]\n"),
                    ("裁决结果.csv", "id,classification\n"),
                    ("验收报告.md", "# 验收报告\n"),
                    ("ledger-summary.json", "{}"),
                    ("attack-coverage.csv", "surf_id,status\n"),
                    ("ledger-r1/events.jsonl", "{}\n")):
                path = self.folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            spec = importlib.util.spec_from_file_location(
                "delivery_bundle", ROOT / "scripts" / "delivery_bundle.py")
            delivery_bundle = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(delivery_bundle)
            bundle = delivery_bundle.build(str(self.folder))
            delivery = bundle["manifest_path"]
        self.pg.complete(self.state, phase, session=session, attack_coverage=coverage,
                         exploration=exploration,
                         collection=self.clean_collection_file() if phase == "execute" else None,
                         ui_handoff="not_applicable" if phase == "execute" else None,
                         delivery=delivery)
        nxt = self.pg.NEXT_PHASE[phase]
        if nxt:
            self.pg.submit(self.state, nxt, session=session,
                           artifacts=self.artifacts if nxt == "execute" else None,
                           model_class=model_classes.get(nxt, self.pg.ROUTING[nxt]["model_class"]),
                           model_name=self.pg.ROUTING[nxt]["model_hint"])
        self.pg.checkpoint(self.state, phase, self.handoff_dir, session=session)
        return self.state

    def finish_all(self, model_classes=None):
        for phase in self.pg.PHASES:
            self.finish_phase(phase, model_classes)


class PhaseMachineTests(PhaseGateTestBase):
    def test_init_approves_plan_and_leaves_others_pending(self):
        """用户下达任务即视为放行规划阶段，其余阶段仍须交接放行。"""
        self.assertEqual(list(self.state["phases"]), list(self.pg.PHASES))
        self.assertEqual(self.state["phases"]["plan"]["status"], "approved")
        self.assertEqual(self.state["phases"]["plan"]["approval"]["mode"], "task_start")
        for phase in ("execute", "adjudicate"):
            self.assertEqual(self.state["phases"][phase]["status"], "pending")
        check = self.check()
        self.assertFalse(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "待核实")

    def test_execute_completion_without_attack_coverage_blocks_verdict(self):
        # 真实教训：154 项执行里 143 项走正向、风险面关联 0，却一路进到裁决
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file())
        entry = self.state["phases"]["execute"]["attack_coverage"]
        self.assertEqual(entry["state"], "missing")
        check = self.check()
        self.assertFalse(check["verdict_allowed"])
        self.assertTrue(any("attack_coverage" in r for r in check["reasons"]))

    def test_low_attack_density_blocks_verdict(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file(),
                         attack_coverage={"verdict_ceiling": "待核实", "attack_density": 0.078,
                                          "gaps": [{"code": "attack_density_low",
                                                    "message": "密度 0.078 低于门槛 0.3"}]})
        check = self.check()
        self.assertFalse(check["verdict_allowed"])
        self.assertTrue(any("攻击覆盖不达标" in r for r in check["reasons"]))

    def test_execute_cannot_start_before_cross_session_resume(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        # 只 submit 申请，不得开始——必须新会话 resume
        with self.assertRaises(ValueError):
            self.pg.start(self.state, "execute", "SESS-1")

    def test_execute_requires_plan_done(self):
        with self.assertRaises(ValueError):
            self.submit_phase("execute")

    def test_happy_path_across_three_sessions_unlocks_verdict(self):
        self.finish_all()
        check = self.check()
        self.assertTrue(check["verdict_allowed"], check["reasons"])
        self.assertIsNone(check["phase_ceiling"])
        ids = [item["id"] for item in self.state["sessions"]]
        self.assertEqual(ids, ["SESS-1", "SESS-2", "SESS-3"])

    def test_fail_ceiling_from_upstream_propagates_not_downgraded_to_pending(self):
        """上游已算出「不通过」时，phase_ceiling 必须保留「不通过」，不得恒压成待核实。

        B1 后该缺口属 downgrade 档：允许出具结论，但档位仍取上游更严的「不通过」。
        """
        self.finish_all()
        self.state["phases"]["execute"]["attack_coverage"]["ceiling"] = "不通过"
        check = self.check()
        self.assertTrue(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "不通过")
        self.assertTrue(any(l["code"] == "attack_coverage_not_met"
                            for l in check["limitations"]))

    def test_explore_fail_ceiling_propagates_not_downgraded_to_pending(self):
        """探索清单上游判「不通过」时，档位同样保留，不被恒压成待核实。"""
        self.finish_all()
        self.state["phases"]["execute"]["exploration"]["ceiling"] = "不通过"
        check = self.check()
        self.assertTrue(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "不通过")
        self.assertTrue(any(l["code"] == "exploration_not_met"
                            for l in check["limitations"]))

    def test_sessions_record_actual_models(self):
        self.finish_all()
        models = {item["id"]: item["model_name"] for item in self.state["sessions"]}
        self.assertEqual(models["SESS-1"], self.pg.ROUTING["plan"]["model_hint"])
        self.assertEqual(models["SESS-2"], self.pg.ROUTING["execute"]["model_hint"])
        self.assertEqual(models["SESS-3"], self.pg.ROUTING["adjudicate"]["model_hint"])

    def test_reject_then_resubmit(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.reject(self.state, "execute", "user", "缺少异常路径")
        self.assertEqual(self.state["phases"]["execute"]["status"], "rejected")
        self.assertEqual(self.state["phases"]["execute"]["rejections"][0]["reason"], "缺少异常路径")
        self.submit_phase("execute")
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")

    def test_complete_requires_in_progress(self):
        with self.assertRaises(ValueError):
            self.pg.complete(self.state, "plan", session="SESS-1")

    def test_open_amendment_blocks_start_and_verdict(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.request_amendment(self.state, "plan", "agent", "采集期发现新风险面需补设计",
                                  session="SESS-1")
        check = self.check()
        self.assertFalse(check["verdict_allowed"])
        self.assertTrue(any("修订" in reason for reason in check["reasons"]))
        self.pg.approve_amendment(self.state, "AMD-1", "user", "同意补充设计")
        self.assertEqual(self.state["amendments"][0]["status"], "approved")

    def test_routing_mismatch_blocks_until_acknowledged(self):
        """模型路由仅效率建议：不同模型不阻断、不压上限，只在 warnings 可见。"""
        self.finish_all(model_classes={"plan": self.pg.ROUTING["execute"]["model_class"]})
        check = self.check()
        self.assertTrue(check["verdict_allowed"])
        self.assertIsNone(check["phase_ceiling"], "模型差异不得压结论上限")
        self.assertFalse(any(l["code"] == "routing_mismatch" for l in check["limitations"]))
        self.assertTrue(any(w["code"] == "routing_mismatch" for w in check["warnings"]))
        self.pg.acknowledge_routing(self.state, "plan", "本会话仅有快模型可用，已在报告中披露")
        check = self.check()
        self.assertTrue(check["verdict_allowed"], check["reasons"])
        self.assertIsNone(check["phase_ceiling"])
        self.assertTrue(any(w["code"] == "routing_mismatch_acknowledged" for w in check["warnings"]))

    def test_routing_undeclared_is_advisory_only(self):
        """不填模型/思考强度：不伪造实际模型，不阻断、不压上限。"""
        self.finish_all(model_classes={"plan": None})
        self.state["sessions"][0]["model_class"] = None
        for phase in self.pg.PHASES:
            entry = self.state["phases"][phase]
            if isinstance(entry.get("routing"), dict):
                entry["routing"]["declared_class"] = None
        check = self.check()
        self.assertTrue(check["verdict_allowed"], check["reasons"])
        self.assertIsNone(check["phase_ceiling"])
        self.assertTrue(any(w["code"] == "routing_undeclared" for w in check["warnings"]))

    def test_state_persists_and_reloads(self):
        self.finish_all()
        self.pg.save(self.state_path, self.state)
        reloaded = self.pg.load(self.state_path)
        self.assertEqual(reloaded["phases"]["adjudicate"]["status"], "done")
        self.assertTrue(self.pg.check_verdict(reloaded, assumptions={"reviewed": True, "items": []}, regression={"changed_areas": [], "candidates": [], "no_impact_reason": "重载校验"})["verdict_allowed"])
        self.assertGreaterEqual(len(reloaded["history"]), len(self.pg.PHASES) * 4)

    def test_init_refuses_existing_state(self):
        with self.assertRaises(ValueError):
            self.pg.init_state(self.state_path, "TASK-2")


class CrossSessionHandoffTests(PhaseGateTestBase):
    """阶段之间必须停会话、新会话续跑——同会话推进一律不给过。"""

    def to_handoff(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        return self.state["phases"]["plan"]["handoff"]

    def test_checkpoint_requires_next_phase_application(self):
        self.pg.start(self.state, "plan", "SESS-1")
        with self.assertRaises(ValueError) as ctx:
            self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self.assertIn("submit", str(ctx.exception))

    def test_checkpoint_requires_phase_started(self):
        with self.assertRaises(ValueError):
            self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")

    def test_mixed_handoff_fails_without_consuming(self):
        record = self.to_handoff()
        self.assertIn('resume execute', self.pg.status(self.state)['next_action'])
        for key, invalid in [('json', '{}'), ('markdown', 'other task')]:
            path = Path(record[key])
            original = path.read_bytes()
            path.write_text(invalid, encoding='utf8')
            self.assertNotIn('resume execute', self.pg.status(self.state)['next_action'])
            with self.assertRaisesRegex(ValueError, '未消费交接'):
                self.pg.resume(self.state, 'execute', 'SESS-2', record['token'], 'fast')
            self.assertFalse(record['consumed'])
            path.write_bytes(original)
        self.assertIn('resume execute', self.pg.status(self.state)['next_action'])

    def test_checkpoint_writes_handoff_with_confirm_text(self):
        handoff = self.to_handoff()
        md = Path(handoff["markdown"])
        self.assertTrue(md.is_file())
        text = md.read_text(encoding="utf-8")
        self.assertIn(handoff["token"], text)
        self.assertIn(self.pg.ROUTING["execute"]["model_hint"], text)
        self.assertEqual(self.state["awaiting_session_for"], "execute")
        self.assertFalse(handoff["consumed"])

    def test_old_session_cannot_advance_after_checkpoint(self):
        handoff = self.to_handoff()
        with self.assertRaises(ValueError):
            self.pg.start(self.state, "execute", "SESS-1")
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")
        self.assertFalse(handoff["consumed"])

    def test_resume_requires_confirm_token(self):
        self.to_handoff()
        with self.assertRaises(ValueError) as ctx:
            self.pg.resume(self.state, "execute", "SESS-2", "继续", "fast")
        self.assertIn("确认码", str(ctx.exception))
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")

    def test_resume_rejects_same_session(self):
        """同会话仅给确认码/泛泛继续不给过；须绑定当前待接任务的明确用户指令。"""
        self.to_handoff()
        token = self.state["phases"]["plan"]["handoff"]["token"]
        for bad in (f"确认码 {token}", "继续", "是否确认进入第2阶段？", "不要进入第2阶段",
                    "示例：我授权在本会话执行第2阶段", "确认进入第3阶段"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.pg.resume(self.state, "execute", "SESS-1", bad, "fast")
                self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")
                self.assertFalse(self.state["phases"]["plan"]["handoff"]["consumed"])
        self.pg.resume(self.state, "execute", "SESS-1", "我授权在本会话执行第2阶段", "fast")
        self.assertEqual(self.state["phases"]["execute"]["status"], "approved")
        self.assertEqual([s["id"] for s in self.state["sessions"]], ["SESS-1"])
        self.assertEqual(self.state["active_session"], "SESS-1")

    def test_resume_rejects_reused_session_id(self):
        """跨会话复用已用会话拒绝；同会话明确授权走当前已绑定会话而非新造会话。"""
        self.to_handoff()
        self.resume("execute", "fast", session="SESS-2")
        self.pg.start(self.state, "execute", "SESS-2")
        self.pg.complete(self.state, "execute", session="SESS-2",
                         collection=self.clean_collection_file(),
                         ui_handoff="not_applicable")
        self.submit_phase("adjudicate", session="SESS-2")
        self.pg.checkpoint(self.state, "execute", self.handoff_dir, session="SESS-2")
        # 跨会话复用更早阶段用过的会话标识：拒绝（必须未使用过的新会话）
        with self.assertRaises(ValueError) as ctx:
            self.resume("adjudicate", session="SESS-1")
        self.assertIn("已使用过", str(ctx.exception))
        # 同会话仅给确认码：拒绝且不改状态
        token2 = self.state["phases"]["execute"]["handoff"]["token"]
        with self.assertRaises(ValueError):
            self.pg.resume(self.state, "adjudicate", "SESS-2", f"确认码 {token2}", "strong-reasoning")
        self.assertEqual(self.state["phases"]["adjudicate"]["status"], "awaiting_approval")
        # 同会话明确授权：沿用 SESS-2，无重复会话ID
        self.pg.resume(self.state, "adjudicate", "SESS-2", "确认进入第三阶段", "strong-reasoning")
        self.assertEqual([s["id"] for s in self.state["sessions"]], ["SESS-1", "SESS-2"])
        self.assertEqual(self.state["active_session"], "SESS-2")

    def test_resume_cannot_double_consume_handoff(self):
        self.to_handoff()
        self.resume("execute")
        with self.assertRaises(ValueError):
            self.resume("execute", session="SESS-3")

    def test_resume_records_cross_session_approval(self):
        self.to_handoff()
        token = self.state["phases"]["plan"]["handoff"]["token"]
        self.resume("execute", "fast", session="SESS-2")
        approval = self.state["phases"]["execute"]["approval"]
        self.assertEqual(approval["mode"], "cross_session")
        self.assertEqual(approval["from_session"], "SESS-1")
        self.assertEqual(approval["to_session"], "SESS-2")
        self.assertEqual(approval["confirm_token"], token)
        self.assertEqual(self.state["active_session"], "SESS-2")
        self.assertIsNone(self.state["awaiting_session_for"])

    def test_foreign_session_cannot_operate_state(self):
        self.to_handoff()
        with self.assertRaises(ValueError) as ctx:
            self.submit_phase("adjudicate", session="SESS-9")
        self.assertIn("无权操作", str(ctx.exception))

    def test_handoff_reject_from_new_session(self):
        self.to_handoff()
        self.pg.reject(self.state, "execute", "user", "交接产物缺用例追溯", session="SESS-2")
        self.assertEqual(self.state["phases"]["execute"]["status"], "rejected")

    def test_handoff_runtime_diagnostics_derived_and_rendered(self):
        """D3：checkpoint 提供两派生源 → 交接包 runtime_diagnostics 独立字段 + 只读段。

        X-06 三不边界：不落 state 顶层、不进 pending_inputs、phase-handoff/1 不升版。
        """
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        budget = self.folder / "budget-consumption.json"
        budget.write_text(json.dumps(
            {"schema": "budget-consumption/1", "declared_budget": {"probes": 20},
             "batches": [{"batch_id": "B1"}], "probes_consumed": 8,
             "minutes_consumed": 10, "writes_consumed": 0}), encoding="utf-8")
        caps = self.folder / "runtime-capabilities.json"
        caps.write_text(json.dumps(
            {"schema": "runtime-capabilities/1",
             "channels": {"browser_selfhost": {"state": "missing", "recovery": "rec-x"},
                          "http_contract": {"state": "unprobed", "recovery": ""}}}),
            encoding="utf-8")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1",
                           budget_ledger=str(budget), capabilities=str(caps))
        handoff = json.loads(
            (self.handoff_dir / "handoff-plan.json").read_text(encoding="utf-8"))
        diag = handoff["runtime_diagnostics"]
        self.assertEqual(diag["batch_count"], 1)
        self.assertEqual(diag["probes_consumed"], 8)
        self.assertEqual(diag["budget_remaining"], 12)
        self.assertEqual(diag["blocked_by_capability"][0]["channel"], "browser_selfhost")
        self.assertEqual(handoff["schema"], "phase-handoff/1")  # 不升版
        md_path = self.state["phases"]["plan"]["handoff"]["markdown"]
        md = Path(md_path).read_text(encoding="utf-8")
        self.assertIn("运行时诊断", md)
        self.assertIn("rec-x", md)
        self.assertIn("不自动 resume", md)
        self.assertNotIn("runtime_diagnostics", json.dumps(self.state))  # 不落 state
        self.assertFalse(any("运行时诊断" in item
                             for item in handoff["pending_inputs"]))  # 不进 pending_inputs

    def test_handoff_runtime_diagnostics_absent_by_default(self):
        """D3：未提供派生源 → runtime_diagnostics 为 None、诊断段不渲染，其余字段原样。"""
        self.to_handoff()
        handoff = json.loads(
            (self.handoff_dir / "handoff-plan.json").read_text(encoding="utf-8"))
        self.assertIsNone(handoff["runtime_diagnostics"])
        md_path = self.state["phases"]["plan"]["handoff"]["markdown"]
        md = Path(md_path).read_text(encoding="utf-8")
        self.assertNotIn("运行时诊断", md)
        self.assertEqual(handoff["schema"], "phase-handoff/1")


    def test_same_session_approve_caps_verdict(self):
        """同会话放行是兼容路径：能走完流程，但结论上限只能待核实（B1 downgrade 档）。"""
        for phase in self.pg.PHASES:
            if phase != "plan":
                self.submit_phase(phase)
                self.pg.approve(self.state, phase, "user", "同会话同意")
            self.pg.start(self.state, phase, self.session_for("plan"))
            self.pg.complete(self.state, phase, session=self.session_for("plan"))
        check = self.check()
        self.assertTrue(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "待核实")
        self.assertTrue(any("同会话放行" in reason for reason in check["reasons"]))
        items = [l for l in check["limitations"] if l["code"] == "same_session_approval"]
        self.assertTrue(items)
        self.assertTrue(items[0]["needs_human"], "重走跨会话放行需要人，remedy 须指向人工动作")


class CollectionRecordTests(PhaseGateTestBase):
    def clean(self, **overrides):
        record = {"id": "OBS-1", "tc_ref": "TC-1", "collection_state": "collected",
                  "action_sequence": [{"step": 1, "action": "click", "target": "提交"}],
                  "evidence_paths": ["evidence/step1.png"],
                  "observed": {"page": "提示已保存", "console": [], "network": []}}
        record.update(overrides)
        return record

    def test_clean_record_passes(self):
        self.assertEqual(self.pg.scan_collection_records([self.clean()]), [])

    def test_verdict_field_in_collection_is_rejected(self):
        violations = self.pg.scan_collection_records([self.clean(verdict="PASS")])
        self.assertEqual(violations[0]["code"], "judgement_key")

    def test_severity_and_classification_rejected(self):
        for key in ("severity", "classification", "conclusion"):
            with self.subTest(key=key):
                violations = self.pg.scan_collection_records([self.clean(**{key: "major"})])
                self.assertTrue(any(v["code"] == "judgement_key" for v in violations))

    def test_pass_fail_state_rejected(self):
        for value in ("PASS", "FAIL", "通过"):
            with self.subTest(value=value):
                violations = self.pg.scan_collection_records(
                    [self.clean(collection_state=value)])
                self.assertTrue(any(v["code"] == "judgement_state" for v in violations))

    def test_missing_state_and_missing_evidence(self):
        record = self.clean()
        record.pop("collection_state")
        self.assertTrue(any(v["code"] == "missing_state"
                            for v in self.pg.scan_collection_records([record])))
        record = self.clean(evidence_paths=[])
        self.assertTrue(any(v["code"] == "no_evidence"
                            for v in self.pg.scan_collection_records([record])))

    def test_blocked_record_needs_no_evidence(self):
        self.assertEqual(self.pg.scan_collection_records(
            [self.clean(collection_state="blocked", evidence_paths=[])]), [])

    def test_status_is_treated_like_verdict(self):
        """实测漏洞：verdict 被拦、status 不拦——想绕的绕得过去，老实写的被拦。"""
        for key in ("status", "result", "outcome", "assessment", "score"):
            with self.subTest(key=key):
                violations = self.pg.scan_collection_records([self.clean(**{key: "PASS"})])
                self.assertTrue(any(v["code"] == "judgement_key" for v in violations))

    def test_lead_channel_records_suspicion_without_verdict(self):
        record = self.clean(lead={"suspicion": "审批卡片按钮顺序可疑",
                                  "basis": "与同页其他弹窗的按钮顺序相反",
                                  "where": "审批卡片"})
        self.assertEqual(self.pg.scan_collection_records([record]), [])

    def test_nested_severity_in_observed_is_rejected(self):
        """R1-1 封堵：把 severity 塞进 observed 嵌套对象，门禁必须拒绝（旧实现只扫顶层会放行）。"""
        record = self.clean(observed={"console": [], "severity": "P1"})
        violations = self.pg.scan_collection_records([record])
        hits = [v for v in violations if v["code"] == "judgement_key_nested"]
        self.assertTrue(hits, violations)
        self.assertEqual(hits[0]["key"], "observed.severity")

    def test_nested_verdict_in_lead_value_is_rejected(self):
        """R1-1 封堵：lead 三键的**值**里藏嵌套裁决对象同样被递归拦截。"""
        record = self.clean(lead={"suspicion": {"verdict": "FAIL", "note": "x"},
                                  "basis": "独立通道", "where": "表单"})
        violations = self.pg.scan_collection_records([record])
        hits = [v for v in violations if v["code"] == "judgement_key_nested"]
        self.assertTrue(hits, violations)
        self.assertEqual(hits[0]["key"], "lead.suspicion.verdict")

    def test_deep_nested_verdict_in_action_sequence_is_rejected(self):
        """列表嵌套同样拦截：action_sequence[0].verdict 命中，路径逐级可定位。"""
        record = self.clean(action_sequence=[
            {"step": 1, "action": "click", "target": "提交", "verdict": "PASS"}])
        violations = self.pg.scan_collection_records([record])
        hits = [v for v in violations if v["code"] == "judgement_key_nested"]
        self.assertTrue(hits, violations)
        self.assertEqual(hits[0]["key"], "action_sequence[0].verdict")

    def test_action_observation_sample_passes_scan(self):
        """补充方案 M1 的动作级观察样例必须零违规通过 scan-collection：
        observed.network[].status=500 是可观测事实，嵌套禁词表不含 status，不得误报。"""
        record = {
            "id": "OBS-ACT-001", "collection_state": "collected", "tc_ref": "TC-001",
            "action_id": "ACT-004", "page_url": "https://test.example/form",
            "action_sequence": [{"step": 4, "action": "click", "target": "提交"}],
            "before": {"page_url": "https://test.example/form", "client_state": "filled"},
            "after": {"page_url": "https://test.example/form", "client_state": "submitted"},
            "observed": {"console": [],
                         "network": [{"method": "POST", "path": "/api/submit",
                                      "status": 500, "duration_ms": 812}],
                         "dom": "evidence/dom/OBS-ACT-001.json",
                         "screenshot": "evidence/screens/OBS-ACT-001.png"},
            "evidence_paths": ["evidence/screens/OBS-ACT-001.png",
                               "evidence/dom/OBS-ACT-001.json"],
            "lead": {"suspicion": "提交返回 500，疑未落库",
                     "basis": "独立通道：POST /api/submit 非 2xx；非页面回显",
                     "where": "https://test.example/form"},
            "blind_spot": ["页面加载期 hook 未安装，初始加载异常未采集"],
        }
        self.assertEqual(self.pg.scan_collection_records([record]), [])

    def test_lead_without_basis_is_rejected(self):
        record = self.clean(lead={"suspicion": "看着不对"})
        codes = [v["code"] for v in self.pg.scan_collection_records([record])]
        self.assertIn("lead_missing_basis", codes)

    def test_lead_cannot_smuggle_a_verdict(self):
        record = self.clean(lead={"suspicion": "x", "basis": "y", "verdict": "FAIL"})
        codes = [v["code"] for v in self.pg.scan_collection_records([record])]
        self.assertIn("lead_unknown_field", codes)

    def test_very_deep_nested_verdict_is_rejected(self):
        """S6（用户裁定）：第 9 层及更深的裁决字段同样必须拦截——递归深度上限会
        静默漏报，"零违规"无法证明被跳过的子树合规。迭代遍历不得截断深度。"""
        node = {"verdict": "FAIL"}
        for _ in range(12):
            node = {"nested": node}
        record = self.clean(observed=node)
        hits = [v for v in self.pg.scan_collection_records([record])
                if v["code"] == "judgement_key_nested"]
        self.assertTrue(hits, "12 层深嵌套的 verdict 必须被拦截（旧 depth>8 实现会漏报）")
        self.assertIn(".verdict", hits[0]["key"])

    def test_cyclic_reference_does_not_hang(self):
        """S6：循环引用结构（采集侧畸形输入）不得卡死——迭代遍历用对象身份去重
        防环（只防环、不截断深度），合法内容仍零违规。"""
        loop = {"tag": "loop"}
        loop["self"] = loop
        record = self.clean(observed=loop)
        self.assertEqual(self.pg.scan_collection_records([record]), [])


class CollectionClosureTests(PhaseGateTestBase):
    """v1.48.4：complete(execute) 消费采集记录——脏数据拒收尾、缺失/空清单压待核实。"""

    def _reach_execute(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))

    def _finish_execute(self, collection="__clean__"):
        """复刻 finish_phase("execute") 但 collection 可控（"__clean__"/None/路径）。"""
        session = self.session_for("execute")
        self.resume("execute")
        self.pg.start(self.state, "execute", session)
        coverage = {"verdict_ceiling": "通过", "gaps": [], "attack_density": 0.4}
        exploration = {"verdict_ceiling": "通过", "ready_pending": 0,
                       "missing_views": [], "failed_items": [],
                       "traversal_recorded": True,
                       "mandatory_attributes": {"security": "covered",
                                                "compatibility": "covered",
                                                "copy": "covered"},
                       "message": "夹具"}
        kwargs = {}
        if collection != "__clean__":
            kwargs["collection"] = collection
        else:
            kwargs["collection"] = self.clean_collection_file()
        kwargs["ui_handoff"] = "not_applicable"  # v1.55 R4：无 UI 范围批次显式豁免
        self.pg.complete(self.state, "execute", session=session,
                         attack_coverage=coverage, exploration=exploration, **kwargs)
        self.pg.submit(self.state, "adjudicate", session=session,
                       model_class=self.pg.ROUTING["adjudicate"]["model_class"],
                       model_name=self.pg.ROUTING["adjudicate"]["model_hint"])
        self.pg.checkpoint(self.state, "execute", self.handoff_dir, session=session)

    def _close_all_after_execute(self, collection="__clean__"):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self._finish_execute(collection)
        self.resume("adjudicate")
        self.pg.start(self.state, "adjudicate", self.session_for("adjudicate"))
        self.pg.complete(self.state, "adjudicate", session=self.session_for("adjudicate"))
        return self.check()

    def _dirty_file(self):
        path = self.folder / "dirty.jsonl"
        path.write_text(json.dumps({"id": "OBS-1", "collection_state": "collected",
                                    "verdict": "PASS",
                                    "evidence_paths": ["a.png"]}), encoding="utf-8")
        return str(path)

    def test_dirty_collection_blocks_complete(self):
        """判定字段混进采集 = 采集事实不成立：必须先修正，不能带病收尾。"""
        self._reach_execute()
        with self.assertRaises(ValueError) as ctx:
            self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                             collection=self._dirty_file())
        self.assertIn("结构违规", str(ctx.exception))
        self.assertEqual(self.state["phases"]["execute"]["status"], "in_progress")

    def test_clean_collection_recorded_as_provided(self):
        self._reach_execute()
        self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file())
        self.assertEqual(self.state["phases"]["execute"]["collection"]["state"],
                         "provided")

    def test_missing_collection_closes_and_presses_ceiling(self):
        """收尾不交采集 = 受限交付（B1 downgrade 档）：可出具结论，压待核实并给补正入口。"""
        check = self._close_all_after_execute(collection=None)
        self.assertEqual(self.state["phases"]["execute"]["collection"]["state"],
                         "not_provided")
        self.assertTrue(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "待核实")
        self.assertTrue(any("未提供采集记录" in r for r in check["reasons"]))
        items = [l for l in check["limitations"] if l["code"] == "collection_not_provided"]
        self.assertTrue(items)
        self.assertIn("revise execute --collection", items[0]["remedy"])

    def test_empty_collection_file_not_disguised_as_provided(self):
        """空清单登记 empty：拿 0 条记录冒充"已校验通过"必须可区分。"""
        empty = self.folder / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        check = self._close_all_after_execute(collection=str(empty))
        entry = self.state["phases"]["execute"]["collection"]
        self.assertEqual(entry["state"], "empty")
        self.assertEqual(entry["records"], 0)
        self.assertTrue(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "待核实")
        self.assertTrue(any("采集记录为空" in r for r in check["reasons"]))
        self.assertTrue(any(l["code"] == "collection_empty"
                            for l in check["limitations"]))

    def test_legacy_state_without_collection_field_disclosed(self):
        """旧批次状态文件没有 collection 字段：不拒绝，但按原契约披露留痕。"""
        check = self._close_all_after_execute(collection=self.clean_collection_file())
        del self.state["phases"]["execute"]["collection"]
        legacy = self.check()
        self.assertTrue(any("旧批次状态文件" in r for r in legacy["reasons"]))
        self.assertNotIn("旧批次状态文件", " ".join(check["reasons"]))

    def test_collection_on_other_phase_rejected(self):
        """--collection 只对 execute 有意义：传给 plan 收尾必须显式报错而非静默丢弃。"""
        self.pg.start(self.state, "plan", "SESS-1")
        with self.assertRaises(ValueError) as ctx:
            self.pg.complete(self.state, "plan", session="SESS-1",
                             collection=self.clean_collection_file())
        self.assertIn("--collection", str(ctx.exception))

    def test_revise_collection_unblocks_verdict(self):
        """漏交采集是死路：complete 只能调一次，必须有 revise --collection 补正入口。

        复审实测坐实：旧版 revise 只认 attack_coverage/exploration，execute 收尾漏交采集后
        check_verdict 因 collection!=provided 无条件 allowed=False，永久无法补正。
        """
        self._close_all_after_execute(collection=None)
        blocked = self.check()
        self.assertTrue(blocked["verdict_allowed"], "B1 后漏交采集允许受限交付")
        self.assertEqual(blocked["phase_ceiling"], "待核实")
        self.assertTrue(any("未提供采集记录" in r for r in blocked["reasons"]))
        self.assertTrue(any(l["code"] == "collection_not_provided"
                            for l in blocked["limitations"]))
        adjudicate_session = self.session_for("adjudicate")
        self.pg.revise(self.state, "execute",
                       collection=self.clean_collection_file(),
                       note="补齐上一会话漏交的采集记录", session=adjudicate_session)
        self.assertEqual(self.state["phases"]["execute"]["collection"]["state"], "provided")
        unblocked = self.check()
        self.assertNotIn("未提供采集记录", " ".join(unblocked["reasons"]))

    def test_revise_collection_rejects_dirty_records(self):
        """补正不是后门：脏采集照样拒收。"""
        self._close_all_after_execute(collection=None)
        with self.assertRaises(ValueError) as ctx:
            self.pg.revise(self.state, "execute", collection=self._dirty_file(),
                           note="补正", session=self.session_for("adjudicate"))
        self.assertIn("结构违规", str(ctx.exception))

    def test_revise_collection_empty_not_disguised(self):
        """空文件补正同样登记 empty，不得洗成 provided。"""
        empty = self.folder / "empty2.jsonl"
        empty.write_text("", encoding="utf-8")
        self._close_all_after_execute(collection=None)
        self.pg.revise(self.state, "execute", collection=str(empty),
                       note="补正空采集", session=self.session_for("adjudicate"))
        self.assertEqual(self.state["phases"]["execute"]["collection"]["state"], "empty")
        self.assertTrue(any("采集记录为空" in r for r in self.check()["reasons"]))

    def test_revise_collection_requires_note(self):
        """B3/F-07：--collection 补正无需人工放行即可解除缺口，必须 --note 留痕。

        note 校验先于记录校验（缺 note 连脏记录都进不了补正流程）；
        脏记录 + 带 note 的拒绝理由属结构违规，由 test_revise_collection_rejects_dirty_records 覆盖。
        """
        self._close_all_after_execute(collection=None)
        with self.assertRaises(ValueError) as ctx:
            self.pg.revise(self.state, "execute",
                           collection=self.clean_collection_file(),
                           session=self.session_for("adjudicate"))
        self.assertIn("--note", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx2:
            self.pg.revise(self.state, "execute",
                           collection=self._dirty_file(), note=None,
                           session=self.session_for("adjudicate"))
        self.assertIn("--note", str(ctx2.exception),
                      "note 缺失的拦截先于记录内容校验，一视同仁")

    def test_revise_collection_records_auto_basis(self):
        """B3：collection 补正事件记 auto=true + basis=note 原文，供人工核对识别自动解除。"""
        self._close_all_after_execute(collection=None)
        note = "补齐上一会话漏交的采集记录（依据：交接包 pending_inputs 点名）"
        self.pg.revise(self.state, "execute", collection=self.clean_collection_file(),
                       note=note, session=self.session_for("adjudicate"))
        events = [h for h in self.state["history"] if h.get("action") == "revise"]
        self.assertEqual(len(events), 1)
        detail = events[0]["detail"]
        self.assertTrue(detail["auto"])
        self.assertEqual(detail["basis"], note)
        self.assertIn("collection", detail["fields"])

    def test_handoff_lists_collection_gap_as_pending_input(self):
        """交接包必须点名采集缺口，否则下一会话开工即撞墙。"""
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self._finish_execute(collection=None)
        handoff = json.loads(
            (self.handoff_dir / "handoff-execute.json").read_text(encoding="utf-8"))
        self.assertTrue(any("采集" in item for item in handoff["pending_inputs"]))

    def test_handoff_omits_collection_gap_when_provided(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self._finish_execute(collection=self.clean_collection_file())
        handoff = json.loads(
            (self.handoff_dir / "handoff-execute.json").read_text(encoding="utf-8"))
        self.assertFalse(any("采集" in item for item in handoff["pending_inputs"]))

    def test_pending_inputs_cover_legacy_state_without_collection_key(self):
        """B2/F-06：旧批次状态文件没有 collection 键时，交接包同样点名并给 revise 补正命令。

        v1.48.6 的 `is not None` 判断让旧状态文件逃过点名——下一会话开工即撞墙。
        B2 改为「字段缺失或 state != provided」一视同仁；remedy 取 REASON_POLICY 单一来源。
        """
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.submit_phase("execute")
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1")
        self._finish_execute(collection=self.clean_collection_file())
        del self.state["phases"]["execute"]["collection"]
        pending = self.pg._pending_verdict_inputs(self.state)
        self.assertTrue(any("采集" in item for item in pending), pending)
        self.assertTrue(any("revise execute --collection" in item for item in pending))
        # 补正后采集条目消失（assumptions/regression 本场景未登记，按既有语义保留）
        self.pg.revise(self.state, "execute", collection=self.clean_collection_file(),
                       note="补齐旧批次缺口", session=self.session_for("execute"))
        pending = self.pg._pending_verdict_inputs(self.state)
        self.assertFalse(any("采集" in item for item in pending), pending)


class AdjudicationHonestyTests(PhaseGateTestBase):
    def valid(self, **overrides):
        # 四要素是 v1.57.2 起判缺陷的必填字段；完整缺陷夹具 = 结构 + 叙事 + 证据三组都齐。
        finding = {"id": "BUG-1", "classification": "product_defect",
                   "evidence_refs": ["evidence/step1.png"],
                   "basis": ["observed_ui", "observed_network"],
                   "source": "observed", "evidence_grade": "E1",
                   "page_observed": True,
                   "symptom": "提交后列表出现重复行",
                   "reproduction_steps": ["打开列表页", "提交一次表单", "观察列表"],
                   "expected": "列表新增 1 行",
                   "actual": "列表新增 2 行"}
        finding.update(overrides)
        return finding

    def test_valid_finding_passes(self):
        self.assertEqual(self.pg.check_adjudications([self.valid()]), [])

    def test_missing_evidence_refs_rejected(self):
        violations = self.pg.check_adjudications([self.valid(evidence_refs=[])])
        self.assertTrue(any(v["code"] == "no_evidence_refs" for v in violations))

    def test_inferred_basis_rejected(self):
        violations = self.pg.check_adjudications(
            [self.valid(basis=["assumed"], source="assumed")])
        codes = {v["code"] for v in violations}
        self.assertIn("no_observed_basis", codes)
        self.assertIn("forbidden_source", codes)

    def test_script_completed_behavior_rejected(self):
        violations = self.pg.check_adjudications(
            [self.valid(page_behavior_completed_by_script=True)])
        self.assertTrue(any(v["code"] == "script_completed_behavior" for v in violations))

    def test_defect_requires_e1_and_page_observed(self):
        violations = self.pg.check_adjudications(
            [self.valid(evidence_grade="E2", page_observed=False)])
        codes = {v["code"] for v in violations}
        self.assertIn("defect_grade_too_low", codes)
        self.assertIn("defect_not_observed", codes)

    def test_environment_failure_may_be_simulated(self):
        self.assertEqual(self.pg.check_adjudications(
            [self.valid(classification="environment_failure", evidence_grade="E2",
                        page_observed=False)]), [])

    def test_bad_classification_rejected(self):
        violations = self.pg.check_adjudications([self.valid(classification="looks_wrong")])
        self.assertTrue(any(v["code"] == "bad_classification" for v in violations))


class IdentityAttributionTests(PhaseGateTestBase):
    """身份键归因：id 为当前契约，record_id 为历史兼容输入；引用依赖重复身份键必须拒收。

    采集入口（scan-collection / revise）的放行行为不在本层变化：身份键诊断只存在
    于裁决归因（check_adjudications），采集校验不新增违规类型。
    """

    def valid(self, **overrides):
        # 与 AdjudicationHonestyTests 同一缺陷夹具形状：结构 + 叙事 + 证据三组都齐。
        finding = {"id": "BUG-1", "classification": "product_defect",
                   "evidence_refs": ["evidence/step1.png"],
                   "basis": ["observed_ui", "observed_network"],
                   "source": "observed", "evidence_grade": "E1",
                   "page_observed": True,
                   "symptom": "提交后列表出现重复行",
                   "reproduction_steps": ["打开列表页", "提交一次表单", "观察列表"],
                   "expected": "列表新增 1 行",
                   "actual": "列表新增 2 行"}
        finding.update(overrides)
        return finding

    def collected(self, **overrides):
        record = {"id": "OBS-ACT-1", "collection_state": "collected",
                  "evidence_paths": ["evidence/step1.png"],
                  "observed": {"page": "占位页面"}}
        record.update(overrides)
        return record

    def test_record_id_historical_shape_attributable(self):
        """历史批次以 record_id 命名且不含 id：按身份键可归因，引用记录 ID 不报错。"""
        record = self.collected()
        del record["id"]
        record["record_id"] = "OBS-ACT-1"
        findings = [self.valid(evidence_refs=["OBS-ACT-1"])]
        self.assertEqual(self.pg.check_adjudications(
            findings, collection_records=[record]), [])

    def test_duplicate_identity_cited_is_blocked(self):
        """两条记录共用同一身份键且被引用：歧义引用无法唯一回链，必须拒收。"""
        records = [self.collected(evidence_paths=["evidence/a.png"]),
                   self.collected(evidence_paths=["evidence/b.png"])]
        findings = [self.valid(evidence_refs=["OBS-ACT-1"])]
        violations = self.pg.check_adjudications(
            findings, collection_records=records)
        ambiguous = [v for v in violations if v["code"] == "evidence_ambiguous_id"]
        self.assertEqual(len(ambiguous), 1)
        self.assertNotIn("notice", ambiguous[0], "歧义引用属阻断级，不是提示")
        self.assertEqual(ambiguous[0]["positions"], [0, 1])

    def test_duplicate_identity_uncited_shared_evidence_passes(self):
        """重复身份键未被引用、两条记录共用已登记截图：不得误伤合法证据引用。"""
        records = [self.collected(evidence_paths=["evidence/step1.png"]),
                   self.collected(evidence_paths=["evidence/step1.png"])]
        findings = [self.valid()]  # 引用 evidence/step1.png（登记文件，非身份键）
        self.assertEqual(self.pg.check_adjudications(
            findings, collection_records=records), [])

    def test_duplicate_id_not_rescued_by_registered_filename(self):
        """引用命中重复身份键时不得靠同名登记文件回退放行：要求明确引用。"""
        records = [self.collected(id="report", evidence_paths=[]),
                   self.collected(id="report", evidence_paths=["report"])]
        findings = [self.valid(evidence_refs=["report"])]
        violations = self.pg.check_adjudications(
            findings, collection_records=records)
        self.assertTrue(any(v["code"] == "evidence_ambiguous_id" for v in violations),
                        "同时命中重复 ID 与登记文件名时必须要求明确引用")

    def test_identity_whitespace_normalized_consistently(self):
        """重复检测与归因索引用同一套归一：带空白的键与裸键视为同一个身份键。"""
        records = [self.collected(id=" X1 "),
                   self.collected(id="X1", evidence_paths=["evidence/step1.png"])]
        findings = [self.valid(evidence_refs=["X1"])]
        violations = self.pg.check_adjudications(
            findings, collection_records=records)
        self.assertTrue(any(v["code"] == "evidence_ambiguous_id" for v in violations))

    def test_unique_record_id_with_space_still_attributable(self):
        """历史形状键值带首尾空白：归一后仍可归因，不因空白差异误拒。"""
        record = self.collected()
        del record["id"]
        record["record_id"] = " OBS-ACT-1 "
        findings = [self.valid(evidence_refs=["OBS-ACT-1"])]
        self.assertEqual(self.pg.check_adjudications(
            findings, collection_records=[record]), [])


class PhaseGateCliTests(PhaseGateTestBase):
    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, encoding="utf-8")

    def test_cli_cross_session_flow(self):
        state = self.folder / "cli-state.json"
        handoff = self.folder / "cli-handoff"
        handoff.mkdir()
        self.assertEqual(self.cli("init", str(state), "--task", "TASK-CLI",
                                  "--session", "SESS-1",
                                  "--model-class", "strong-reasoning").returncode, 0)
        blocked = self.cli("check-verdict", str(state))
        self.assertEqual(blocked.returncode, 1)
        self.assertEqual(json.loads(blocked.stdout)["phase_ceiling"], "待核实")

        # 规划阶段由 init 放行；execute 未交接前不得开始
        self.assertEqual(self.cli("start", str(state), "--phase", "plan",
                                  "--session", "SESS-1").returncode, 0)
        self.assertEqual(self.cli("complete", str(state), "--phase", "plan",
                                  "--session", "SESS-1").returncode, 0)
        cmd = ["submit", str(state), "--phase", "execute", "--session", "SESS-1"]
        for artifact in self.artifacts:
            cmd += ["--artifact", artifact]
        self.assertEqual(self.cli(*cmd).returncode, 0)
        premature = self.cli("start", str(state), "--phase", "execute", "--session", "SESS-1")
        self.assertEqual(premature.returncode, 2, "未交接不得开始")

        self.assertEqual(self.cli("checkpoint", str(state), "--phase", "plan",
                                  "--handoff-dir", str(handoff), "--session", "SESS-1").returncode, 0)
        handoff_data = json.loads((handoff / "handoff-plan.json").read_text(encoding="utf-8"))
        token = handoff_data["token"]
        # 同会话仅给确认码必须被拒
        same = self.cli("resume", str(state), "--phase", "execute", "--session", "SESS-1",
                        "--user-confirm", f"确认码 {token}", "--model-class", "fast")
        self.assertEqual(same.returncode, 2)
        ok = self.cli("resume", str(state), "--phase", "execute", "--session", "SESS-2",
                      "--user-confirm", handoff_data["confirm_text"], "--model-class", "fast")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        status = json.loads(self.cli("status", str(state)).stdout)
        self.assertEqual(status["phases"]["execute"]["status"], "approved")
        self.assertEqual(status["active_session"], "SESS-2")

    def test_cli_same_session_full_chain_without_model(self):
        """真实 CLI 临时文件：同会话明确授权两跳走完三阶段（不声明模型），裁决可出。"""
        state = self.folder / "same-cli-state.json"
        handoff = self.folder / "same-cli-handoff"
        handoff.mkdir()
        self.assertEqual(self.cli("init", str(state), "--task", "TASK-CLI",
                                  "--session", "SESS-1").returncode, 0)
        self.assertEqual(self.cli("start", str(state), "--phase", "plan",
                                  "--session", "SESS-1").returncode, 0)
        self.assertEqual(self.cli("complete", str(state), "--phase", "plan",
                                  "--session", "SESS-1").returncode, 0)
        cmd = ["submit", str(state), "--phase", "execute", "--session", "SESS-1"]
        for artifact in self.artifacts:
            cmd += ["--artifact", artifact]
        self.assertEqual(self.cli(*cmd).returncode, 0)
        self.assertEqual(self.cli("checkpoint", str(state), "--phase", "plan",
                                  "--handoff-dir", str(handoff), "--session", "SESS-1").returncode, 0)
        before = state.read_bytes()
        for bad_args in (["--user-confirm", "继续执行第二阶段"],
                         ["--session", "SESS-1", "--user-confirm", "确认2阶"]):
            bad = self.cli("resume", str(state), "--phase", "execute", *bad_args)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(state.read_bytes(), before)
        self.assertEqual(self.cli("resume", str(state), "--phase", "execute",
                                  "--session", "SESS-1",
                                  "--user-confirm", "继续执行第二阶段").returncode, 0)
        self.assertEqual(self.cli("start", str(state), "--phase", "execute",
                                  "--session", "SESS-1").returncode, 0)
        coverage = self.folder / "coverage.json"
        coverage.write_text(json.dumps({"verdict_ceiling": "通过", "gaps": [],
                                        "attack_density": 0.4}, ensure_ascii=False), encoding="utf-8")
        exploration = self.folder / "exploration.json"
        exploration.write_text(json.dumps({
            "verdict_ceiling": "通过", "ready_pending": 0, "missing_views": [],
            "failed_items": [], "traversal_recorded": True,
            "mandatory_attributes": {"security": "covered", "compatibility": "covered",
                                     "copy": "covered"}, "message": "ok"}, ensure_ascii=False),
            encoding="utf-8")
        self.assertEqual(self.cli("complete", str(state), "--phase", "execute",
                                  "--session", "SESS-1", "--attack-coverage", str(coverage),
                                  "--exploration", str(exploration),
                                  "--collection", self.clean_collection_file(),
                                  "--ui-handoff", "not_applicable").returncode, 0)
        self.assertEqual(self.cli("submit", str(state), "--phase", "adjudicate",
                                  "--session", "SESS-1").returncode, 0)
        self.assertEqual(self.cli("checkpoint", str(state), "--phase", "execute",
                                  "--handoff-dir", str(handoff), "--session", "SESS-1").returncode, 0)
        self.assertEqual(self.cli("resume", str(state), "--phase", "adjudicate",
                                  "--session", "SESS-1",
                                  "--user-confirm", "确认进入第三阶段").returncode, 0)
        self.assertEqual(self.cli("start", str(state), "--phase", "adjudicate",
                                  "--session", "SESS-1").returncode, 0)
        (self.folder / "ledger-r1").mkdir(exist_ok=True)
        for name, content in (
                ("findings.jsonl", "[]\n"), ("裁决结果.csv", "id,classification\n"),
                ("验收报告.md", "# 验收报告\n"), ("ledger-summary.json", "{}"),
                ("attack-coverage.csv", "surf_id,status\n"), ("ledger-r1/events.jsonl", "{}\n")):
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(
            "delivery_bundle", ROOT / "scripts" / "delivery_bundle.py")
        delivery_bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(delivery_bundle)
        manifest = delivery_bundle.build(str(self.folder))["manifest_path"]
        self.assertEqual(self.cli("complete", str(state), "--phase", "adjudicate",
                                  "--session", "SESS-1", "--delivery", manifest).returncode, 0)
        assumptions = self.folder / "assumptions.json"
        assumptions.write_text(json.dumps({"reviewed": True, "items": []}), encoding="utf-8")
        regression = self.folder / "regression.json"
        regression.write_text(json.dumps({"changed_areas": [], "candidates": [],
                                          "no_impact_reason": "同会话 CLI 链"}), encoding="utf-8")
        verdict = self.cli("check-verdict", str(state), "--assumptions", str(assumptions),
                           "--regression", str(regression))
        self.assertEqual(verdict.returncode, 0, verdict.stderr + verdict.stdout)
        result = json.loads(verdict.stdout)
        self.assertTrue(result["verdict_allowed"])
        self.assertIsNone(result["phase_ceiling"])
        status = json.loads(self.cli("status", str(state)).stdout)
        self.assertEqual([s["id"] for s in status["sessions"]], ["SESS-1"])

    def test_cli_scan_collection_rc(self):
        bad = self.folder / "records.jsonl"
        bad.write_text(json.dumps({"id": "OBS-1", "collection_state": "collected",
                                   "verdict": "PASS", "evidence_paths": ["a.png"]}) + "\n",
                       encoding="utf-8")
        run = self.cli("scan-collection", str(bad))
        self.assertEqual(run.returncode, 1)
        self.assertFalse(json.loads(run.stdout)["ok"])

    def test_cli_check_adjudication_rc(self):
        bad = self.folder / "findings.json"
        bad.write_text(json.dumps([{"id": "BUG-1", "classification": "product_defect",
                                    "basis": ["assumed"], "source": "assumed"}]), encoding="utf-8")
        run = self.cli("check-adjudication", str(bad))
        self.assertEqual(run.returncode, 1)


class TamperResistanceTests(PhaseGateTestBase):
    """自攻验证：自我放行、手改状态文件、伪造会话都必须被拦。"""

    def test_agent_cannot_self_approve(self):
        for ident in ("agent", "assistant", "system", "砺衡"):
            with self.subTest(identity=ident), self.assertRaises(ValueError):
                self.pg.approve(self.state, "plan", ident, "我自己同意")

    def test_agent_cannot_approve_amendment(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.request_amendment(self.state, "plan", "agent", "补充风险面", session="SESS-1")
        with self.assertRaises(ValueError):
            self.pg.approve_amendment(self.state, "AMD-1", "agent", "自行批准")

    def test_hand_edited_phase_status_is_detected(self):
        self.pg.save(self.state_path, self.state)
        raw = self.state_path.read_text(encoding="utf-8")
        tampered = raw.replace('"status": "pending"', '"status": "done"', 1)
        self.assertNotEqual(raw, tampered)
        self.state_path.write_text(tampered, encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self.pg.load(self.state_path)
        self.assertIn("不可信", str(ctx.exception))

    def test_removing_digest_does_not_launder_phase_tampering(self):
        self.pg.save(self.state_path, self.state)
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        data["phases"]["plan"]["status"] = "done"
        data["phases"]["plan"]["approval"] = {
            "by": "forged", "verified": True, "via": "tampered", "at": "2026-01-01T00:00:00Z"}
        data.pop("digest", None)
        self.state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self.pg.load(self.state_path)
        self.assertIn("摘要", str(ctx.exception))

    def test_missing_digest_is_rejected_even_without_tampering(self):
        self.pg.save(self.state_path, self.state)
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        data.pop("digest", None)
        self.state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        ok, reason = self.pg.verify_chain(data)
        self.assertFalse(ok)
        self.assertIn("摘要", reason)

    def test_hand_edited_history_entry_is_detected(self):
        self.pg.save(self.state_path, self.state)
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        data["history"][0]["action"] = "resume"
        self.state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.pg.load(self.state_path)

    def test_hand_edited_active_session_is_detected(self):
        self.pg.save(self.state_path, self.state)
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        data["active_session"] = "SESS-9"
        self.state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.pg.load(self.state_path)

    def test_untampered_state_round_trips(self):
        self.finish_all()
        self.pg.save(self.state_path, self.state)
        reloaded = self.pg.load(self.state_path)
        self.assertTrue(self.pg.check_verdict(reloaded, assumptions={"reviewed": True, "items": []}, regression={"changed_areas": [], "candidates": [], "no_impact_reason": "重载校验"})["verdict_allowed"])


class PhaseLedgerIntegrationTests(PhaseGateTestBase):
    """阶段闸门必须真的压住台账结论上限——只造开关不接线等于没做。"""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("execution_ledger",
                                                      ROOT / "scripts" / "execution_ledger.py")
        self.ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ledger)
        self.design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
        self.context = {"target_url": "https://example.invalid/test", "environment": "test",
                        "application_version": "build-1", "feature_flags": {}, "role_scope": ["editor"],
                        "dependency_mode": "sandbox"}
        self.evidence = self.folder / "observations.txt"
        self.evidence.write_text("Teaching fixture, not actual Web evidence", encoding="utf-8")
        self.adversarial = {"adversarial_enabled": True, "verdict_ceiling": "通过", "reasons": []}

    def run_all_cases(self, workspace):
        for index, case in enumerate(self.design["testcases"]):
            attempt = f"ATT-{index}"
            self.ledger.begin(workspace, self.design, self.context, attempt, case["id"], "动作")
            checks = [{"check": item["check"], "actual": "观察值", "matched": True}
                      for item in case["assertions"]]
            self.ledger.finish(workspace, self.design, self.context, attempt, "PASS",
                               "观察结果", [str(self.evidence)], checks, "none", [], "无真实远端数据")

    def test_without_phase_state_baseline_shape_unchanged(self):
        workspace = self.folder / "no-phase"
        baseline = self.ledger.initialize(workspace, self.design, self.context, "R1",
                                          [], None, None, self.adversarial, None)
        self.assertNotIn("phase_ceiling", baseline["gate_precondition"])

    def test_incomplete_phase_state_caps_verdict_to_pending(self):
        self.pg.start(self.state, "plan", "SESS-1")
        workspace = self.folder / "incomplete"
        baseline = self.ledger.initialize(workspace, self.design, self.context, "R1",
                                          [], None, None, self.adversarial, None, self.state)
        self.assertEqual(baseline["gate_precondition"]["phase_state"], "incomplete")
        self.assertEqual(baseline["gate_precondition"]["phase_ceiling"], "待核实")
        self.run_all_cases(workspace)
        summary = self.ledger.summarize(workspace, self.design, self.context, [])
        self.assertEqual(summary["counts"]["PASS"], len(self.design["testcases"]))
        self.assertEqual(summary["verdict_ceiling"], "待核实",
                         "阶段未走完时即使全 PASS 也不得给通过")

    def test_complete_phase_state_allows_pass(self):
        self.finish_all()
        workspace = self.folder / "complete"
        baseline = self.ledger.initialize(workspace, self.design, self.context, "R1",
                                          [], None, None, self.adversarial, None, self.state)
        self.assertEqual(baseline["gate_precondition"]["phase_state"], "complete")
        self.assertIsNone(baseline["gate_precondition"]["phase_ceiling"])
        self.run_all_cases(workspace)
        summary = self.ledger.summarize(workspace, self.design, self.context, [])
        self.assertEqual(summary["verdict_ceiling"], "通过")

    def test_same_session_approval_caps_ledger_verdict(self):
        """同会话放行虽走完流程，台账侧也必须压住结论。"""
        for phase in self.pg.PHASES:
            if phase != "plan":
                self.submit_phase(phase)
                self.pg.approve(self.state, phase, "user", "同会话同意")
            self.pg.start(self.state, phase, "SESS-1")
            self.pg.complete(self.state, phase, session="SESS-1")
        workspace = self.folder / "same-session"
        baseline = self.ledger.initialize(workspace, self.design, self.context, "R1",
                                          [], None, None, self.adversarial, None, self.state)
        self.assertEqual(baseline["gate_precondition"]["phase_ceiling"], "待核实")
        self.assertTrue(any("同会话" in reason
                            for reason in baseline["gate_precondition"]["phase_reasons"]))
        self.run_all_cases(workspace)
        self.assertEqual(self.ledger.summarize(workspace, self.design, self.context, [])["verdict_ceiling"],
                         "待核实")

    def test_routing_mismatch_is_advisory_not_capped(self):
        """模型路由差异仅建议：台账前置不压结论上限、不写 phase_reasons。"""
        self.finish_all(model_classes={"adjudicate": self.pg.ROUTING["execute"]["model_class"]})
        workspace = self.folder / "routing"
        baseline = self.ledger.initialize(workspace, self.design, self.context, "R1",
                                          [], None, None, self.adversarial, None, self.state)
        self.assertEqual(baseline["gate_precondition"]["phase_state"], "complete")
        reasons = baseline["gate_precondition"]["phase_reasons"]
        self.assertFalse(any("路由误配" in reason for reason in reasons), reasons)
        self.run_all_cases(workspace)
        self.assertEqual(self.ledger.summarize(workspace, self.design, self.context, [])["verdict_ceiling"], "通过")

    def test_cli_init_accepts_phase_state(self):
        state_file = self.folder / "cli-phase.json"
        self.pg.save(state_file, self.state)
        design_file = self.folder / "cases.json"
        context_file = self.folder / "context.json"
        design_file.write_text(json.dumps(self.design, ensure_ascii=False), encoding="utf-8")
        context_file.write_text(json.dumps(self.context, ensure_ascii=False), encoding="utf-8")
        workspace = self.folder / "cli-ledger"
        run = subprocess.run([sys.executable, str(ROOT / "scripts" / "execution_ledger.py"),
                              "init", str(workspace), str(design_file), str(context_file),
                              "R-CLI", "--phase-state", str(state_file)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        baseline = json.loads((workspace / "baseline.json").read_text(encoding="utf-8"))
        self.assertEqual(baseline["gate_precondition"]["phase_state"], "incomplete")


class HandoffArtifactValidation(PhaseGateTestBase):
    """交接产物必须是真实文件：状态流转不能代替评审/用例/对抗 plan。"""

    def complete_plan(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")

    def test_nonexistent_artifact_rejected(self):
        self.complete_plan()
        ghost = self.folder / "ghost"
        with self.assertRaises(ValueError) as ctx:
            self.pg.submit(self.state, "execute", session="SESS-1",
                           artifacts=[str(ghost / "review-result.json"),
                                      str(ghost / "cases-demo.json"),
                                      str(ghost / "adversarial-plan.json")])
        self.assertIn("不存在", str(ctx.exception))

    def test_relative_artifact_rejected(self):
        self.complete_plan()
        with self.assertRaises(ValueError):
            self.pg.submit(self.state, "execute", session="SESS-1",
                           artifacts=["review-result.json", "cases-demo.json",
                                      "adversarial-plan.json"])

    def test_plan_handoff_requires_three_artifacts(self):
        self.complete_plan()
        for artifacts in (None, [], [self.artifacts[0]],
                          self.artifacts[:2], [self.artifacts[0], self.artifacts[2]]):
            with self.subTest(count=0 if not artifacts else len(artifacts)):
                with self.assertRaises(ValueError):
                    self.pg.submit(self.state, "execute", session="SESS-1",
                                   artifacts=artifacts)

    def test_complete_plan_with_three_real_artifacts_passes(self):
        self.complete_plan()
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")
        self.assertEqual(len(self.state["phases"]["execute"]["artifacts"]), 3)

    def test_unresolved_blocking_question_blocks_execute_handoff(self):
        review = Path(self.artifacts[0])
        review.write_text(json.dumps({"blocking": [
            {"issue_id": "B-01", "question": "删除后保留多久？"}]}), encoding="utf-8")
        self.complete_plan()
        with self.assertRaises(ValueError) as ctx:
            self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertIn("B-01", str(ctx.exception))
        self.assertIn("blocking", str(ctx.exception))

    def test_pending_question_does_not_block_handoff_but_is_disclosed(self):
        review = Path(self.artifacts[0])
        review.write_text(json.dumps({"pending": [
            {"issue_id": "P-01", "question": "导出上限待确认"}]}), encoding="utf-8")
        self.complete_plan()
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")
        check = self.pg.check_verdict(self.state)
        self.assertTrue(any(w["code"] == "open_questions_pending"
                            for w in check["warnings"]))

    def test_resolved_or_approved_blocking_question_can_proceed(self):
        review = Path(self.artifacts[0])
        review.write_text(json.dumps({"blocking": [
            {"issue_id": "B-01", "question": "保留期？", "status": "resolved",
             "unresolved": False},
            {"issue_id": "B-02", "question": "是否允许跨区？"}]}), encoding="utf-8")
        self.state["amendments"].append({
            "id": "AMD-Q1", "phase": "plan", "kind": "scope_change",
            "status": "approved", "note": "批准缩小范围",
            "reason": "跨区本期不做，已确认",
            "open_question_ids": ["B-02"],
            "approval": {"by": "product-owner", "at": "2026-12-06T00:00:00+00:00"}})
        self.complete_plan()
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")

    def test_adversarial_plan_blocking_field_is_not_requirement_question(self):
        plan = Path(self.artifacts[2])
        plan.write_text(json.dumps({"risks": [], "blocking": [
            {"issue_id": "ADV-1", "question": "对抗计划自身的阻断标记，不是需求问题"}]}),
            encoding="utf-8")
        self.complete_plan()
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")

    def test_malformed_or_missing_question_source_is_not_treated_as_clear(self):
        review = Path(self.artifacts[0])
        review.write_text("{broken", encoding="utf-8")
        self.complete_plan()
        with self.assertRaises(ValueError) as ctx:
            self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertIn("未决问题来源不可读", str(ctx.exception))

    def test_agent_cannot_approve_away_blocking_question(self):
        review = Path(self.artifacts[0])
        review.write_text(json.dumps({"blocking": [
            {"issue_id": "B-AGENT", "question": "Agent 不得自批"}]}), encoding="utf-8")
        self.state["amendments"].append({
            "id": "AMD-AGENT-Q", "status": "approved", "kind": "scope_change",
            "reason": "自行批准", "open_question_ids": ["B-AGENT"],
            "approval": {"by": "executor", "at": "2026-12-06T00:00:00+00:00"}})
        self.complete_plan()
        with self.assertRaises(ValueError) as ctx:
            self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        self.assertIn("B-AGENT", str(ctx.exception))

    def _two_review_files(self):
        """两份评审文件使用同一题号但指向不同问题。"""
        first = Path(self.artifacts[0])
        second = self.folder / "review-extra.json"
        first.write_text(json.dumps({"blocking": [
            {"issue_id": "B-01", "question": "删除后保留多久？"}]}), encoding="utf-8")
        second.write_text(json.dumps({"blocking": [
            {"issue_id": "B-01", "question": "另一个模块的 B-01"}]}), encoding="utf-8")
        return first, second

    def test_unscoped_approval_is_ambiguous_across_review_files(self):
        first, second = self._two_review_files()
        result = self.pg._collect_open_questions(
            [str(first), str(second)], {"B-01": None})
        self.assertEqual(len(result["blocking"]), 2)
        self.assertEqual(len(result["ambiguous_approvals"]), 2)
        self.state["amendments"].append({
            "id": "AMD-Q1", "kind": "scope_change", "status": "approved",
            "reason": "批准 B-01", "open_question_ids": ["B-01"],
            "approval": {"by": "product-owner", "at": "2026-12-06T00:00:00+00:00"}})
        self.complete_plan()
        with self.assertRaises(ValueError) as ctx:
            self.pg.submit(self.state, "execute", session="SESS-1",
                           artifacts=self.artifacts + [str(self.folder / "review-extra.json")])
        self.assertIn("歧义", str(ctx.exception))

    def test_source_scoped_approval_only_lifts_named_file(self):
        first, second = self._two_review_files()
        approved = {"B-01": {self.pg._norm_source(first)}}
        result = self.pg._collect_open_questions([str(first), str(second)], approved)
        self.assertEqual([item["source"] for item in result["blocking"]], [str(second)])
        self.assertEqual(result["ambiguous_approvals"], [])
        # 带来源的批准经 state 端到端生效：只解除被点名文件里的 B-01
        self.state["amendments"].append({
            "id": "AMD-Q2", "kind": "scope_change", "status": "approved",
            "reason": "仅批准第一份评审的 B-01", "open_question_ids": ["B-01"],
            "source_path": str(first),
            "approval": {"by": "product-owner", "at": "2026-12-06T00:00:00+00:00"}})
        scoped = self.pg._approved_question_ids(self.state)
        self.assertEqual(scoped, {"B-01": {self.pg._norm_source(first)}})

    def test_final_verdict_rereads_cases_and_blocks_new_unresolved_blocking(self):
        self.complete_plan()
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts)
        cases = Path(self.artifacts[1])
        cases.write_text(json.dumps({"open_questions": [
            {"issue_id": "B-NEW", "status": "blocking", "question": "放行后新增的阻断问题"}]}),
            encoding="utf-8")
        check = self.pg.check_verdict(self.state)
        self.assertFalse(check["verdict_allowed"])
        self.assertIn("open_questions_unresolved",
                      [item["code"] for item in check["limitations"]])
        self.assertIn("B-NEW", "；".join(check["blocking_reasons"]))


class AssumptionAndRegressionGate(PhaseGateTestBase):
    """风险假设必须逐条证伪，回归影响面必须被评估——两者缺一即压上限。

    B1（phase-verdict-check/2）：以下缺口均属 downgrade 档——允许出具结论
    （verdict_allowed=True），但 phase_ceiling 压「待核实」，limitations[].code
    逐条可定位且必须带 remedy 补正入口。
    """

    def finished(self):
        self.finish_all()
        return self.check()

    def assert_downgraded(self, check, code):
        self.assertTrue(check["verdict_allowed"])
        self.assertEqual(check["phase_ceiling"], "待核实")
        items = [l for l in check["limitations"] if l["code"] == code]
        self.assertTrue(items, check["limitations"])
        self.assertTrue(all(l["remedy"] for l in items))

    def test_missing_assumptions_blocks(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state, assumptions=None,
            regression={"changed_areas": [], "candidates": [], "no_impact_reason": "夹具"})
        self.assert_downgraded(check, "assumptions_missing")
        self.assertTrue(any("风险假设" in reason for reason in check["reasons"]))

    def test_empty_assumptions_need_reviewed_flag(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state, assumptions={"items": []},
            regression={"changed_areas": [], "candidates": [], "no_impact_reason": "夹具"})
        self.assert_downgraded(check, "assumptions_not_reviewed")
        self.assertTrue(any("reviewed" in reason for reason in check["reasons"]))

    def test_open_assumption_blocks(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state,
            assumptions={"reviewed": True, "items": [{
                "id": "ASM-01", "assumption": "发布后立即可见",
                "basis": "产品口头说明", "falsify_action": "发布后刷新列表核对",
                "result": "open"}]},
            regression={"changed_areas": [], "candidates": [], "no_impact_reason": "夹具"})
        self.assert_downgraded(check, "assumptions_gap")
        self.assertTrue(any("ASM-01" in reason for reason in check["reasons"]))

    def test_missing_regression_blocks(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state, assumptions={"reviewed": True, "items": []}, regression=None)
        self.assert_downgraded(check, "regression_missing")
        self.assertTrue(any("回归影响面" in reason for reason in check["reasons"]))

    def test_changed_area_without_candidates_blocks(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state, assumptions={"reviewed": True, "items": []},
            regression={"changed_areas": ["主页整页替换"], "candidates": []})
        self.assert_downgraded(check, "regression_gap")
        self.assertTrue(any("回归候选" in reason for reason in check["reasons"]))

    def test_candidate_without_basis_blocks(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state, assumptions={"reviewed": True, "items": []},
            regression={"changed_areas": ["主页"], "candidates": [{"id": "RG-01"}]})
        self.assert_downgraded(check, "regression_gap")
        self.assertTrue(any("basis" in reason for reason in check["reasons"]))

    def test_full_declaration_allows_verdict(self):
        self.finish_all()
        check = self.pg.check_verdict(
            self.state,
            assumptions={"reviewed": True, "items": [{
                "id": "ASM-01", "assumption": "发布后立即可见",
                "basis": "产品说明", "falsify_action": "发布后刷新列表核对",
                "result": "refuted"}]},
            regression={"changed_areas": ["主页整页替换"],
                        "candidates": [{"id": "RG-01", "basis": "旧会话列表渲染依赖主页配置"}]})
        self.assertTrue(check["verdict_allowed"], check["reasons"])
        self.assertEqual(check["schema"], "phase-verdict-check/2")
        self.assertIsNone(check["phase_ceiling"])
        self.assertEqual(check["blocking_reasons"], [])
        self.assertEqual(check["limitations"], [])

    def test_delivery_manifest_is_reread_at_final_verdict(self):
        """交付登记后文件被换掉：结算必须按当前磁盘重跑 verify，不能只读旧 state。"""
        self.finish_all()
        check = self.check()
        self.assertNotIn("delivery_incomplete",
                         [item["code"] for item in check["limitations"]])
        manifest = Path(self.state["phases"]["adjudicate"]["delivery"]["path"])
        self.assertTrue(manifest.is_file())
        manifest.unlink()
        self.assert_downgraded(self.check(), "delivery_incomplete")


class ExplorationGateWiringTests(PhaseGateTestBase):
    """DEV-1119-08：探索清单 gate 曾只写在文档里，phase_gate 里 grep 不到 exploration。

    实测代价：一轮完整验收从未生成 exploration.json，complete/submit/checkpoint
    三步全过零告警，missing_views / mandatory_attributes / EXP-TRAV- 从未被核对。
    """

    GATE_OK = {"verdict_ceiling": "通过", "ready_pending": 0, "missing_views": [],
               "failed_items": [], "traversal_recorded": True,
               "mandatory_attributes": {"security": "covered", "compatibility": "covered",
                                        "copy": "covered"},
               "message": "无未消费候选"}

    def _run_to_execute_done(self, exploration):
        self.finish_phase("plan")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file(),
                         attack_coverage={"verdict_ceiling": "通过", "gaps": []},
                         exploration=exploration)

    def test_missing_exploration_blocks_verdict(self):
        """未交探索清单 → 结论上限压待核实（缺失与「做了且通过」必须可区分）。"""
        self._run_to_execute_done(None)
        entry = self.state["phases"]["execute"]["exploration"]
        self.assertEqual(entry["state"], "missing")
        self.assertEqual(entry["ceiling"], "待核实")
        check = self.pg.check_verdict(self.state)
        self.assertTrue(any("探索清单" in r for r in check["reasons"]), check["reasons"])

    def test_provided_gate_clears_reason(self):
        """交出达标的 gate → 不再因探索清单压上限。"""
        self._run_to_execute_done(self.GATE_OK)
        entry = self.state["phases"]["execute"]["exploration"]
        self.assertEqual(entry["state"], "provided")
        self.assertEqual(entry["ceiling"], "通过")
        check = self.pg.check_verdict(self.state)
        self.assertFalse([r for r in check["reasons"] if "探索清单" in r], check["reasons"])

    def test_gate_gaps_are_surfaced(self):
        """gate 不达标时，具体缺口要原样透出，不能只说一句「不达标」。"""
        gate = {"verdict_ceiling": "待核实", "ready_pending": 3,
                "missing_views": ["usability"], "thin_views": ["performance"],
                "failed_items": ["EXP-1"], "traversal_recorded": False,
                "mandatory_attributes": {"security": "undeclared"},
                "message": "仍有3项可执行未执行"}
        self._run_to_execute_done(gate)
        entry = self.state["phases"]["execute"]["exploration"]
        joined = "；".join(entry["gaps"])
        # failed_items 透出条目 ID 而非条数：条数只说"有几条"，ID 才能顺着清单回查是哪条
        for token in ("ready_pending=3", "missing_views=usability", "thin_views=performance",
                      "failed_items=EXP-1", "EXP-TRAV-", "mandatory_attributes 未闭合=security"):
            self.assertIn(token, joined)

    def test_bad_ceiling_rejected(self):
        with self.assertRaises(ValueError):
            self._run_to_execute_done({"verdict_ceiling": "大概没问题"})


class CompleteArtifactTests(PhaseGateTestBase):
    """DEV-1119-07：complete 不接受 --artifact，plan.artifacts 恒空，交接包输出
    「（未登记产物路径）」——交接包让下一会话看不到上一阶段交了什么。"""

    def test_artifacts_recorded_and_reach_handoff(self):
        self.finish_phase("plan")
        # finish_phase 已 complete 过 plan；这里验证 complete 阶段能把产物写进 entry
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        extra = [self.folder / "a.json", self.folder / "b.jsonl"]
        for path in extra:
            path.write_text("{}", encoding="utf-8")
        self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file(),
                         attack_coverage={"verdict_ceiling": "通过", "gaps": []},
                         exploration=ExplorationGateWiringTests.GATE_OK,
                         artifacts=[str(p) for p in extra])
        arts = self.state["phases"]["execute"]["artifacts"]
        # complete 是**追加**：submit 阶段登记的产物不应被覆盖掉
        for path in extra:
            self.assertIn(str(path), arts)
        self.assertGreaterEqual(len(arts), 2)

    def test_complete_rejects_placeholder_artifact(self):
        """收尾产物与交接产物同一强度：只认真实存在的绝对路径。

        允许占位路径会让交接包「本阶段产物」列出一堆不存在的文件，比空着更误导。
        """
        self.finish_phase("plan")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        for bad in (str(self.folder / "ghost.json"), "relative.json"):
            with self.subTest(artifact=bad):
                with self.assertRaises(ValueError):
                    self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file(),
                                     attack_coverage={"verdict_ceiling": "通过", "gaps": []},
                                     exploration=ExplorationGateWiringTests.GATE_OK,
                                     artifacts=[bad])

    def test_no_artifact_keeps_previous(self):
        """不传 --artifact 时不把已有登记清空（向后兼容）。"""
        self.finish_phase("plan")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        before = list(self.state["phases"]["execute"]["artifacts"])
        self.pg.complete(self.state, "execute", session=self.session_for("execute"),
                         collection=self.clean_collection_file(),
                         attack_coverage={"verdict_ceiling": "通过", "gaps": []},
                         exploration=ExplorationGateWiringTests.GATE_OK)
        self.assertEqual(self.state["phases"]["execute"]["artifacts"], before)


class ReviseTests(PhaseGateTestBase):
    """DEV-1119-13：execute 在 S2 冻结快照，S3 补齐后重跑得「通过」却无法回写——
    check-verdict 永远读过期快照，报「不达标」而实际已达标。"""

    def _execute_done_with_gap(self):
        self.finish_phase("plan")
        self.resume("execute")
        self.pg.start(self.state, "execute", self.session_for("execute"))
        self.pg.complete(
            self.state, "execute", session=self.session_for("execute"),
            attack_coverage={"verdict_ceiling": "待核实", "gaps": [{"code": "x"}]},
            exploration=ExplorationGateWiringTests.GATE_OK)

    def test_revise_updates_ceiling_without_changing_status(self):
        self._execute_done_with_gap()
        self.assertEqual(self.state["phases"]["execute"]["status"], "done")
        self.pg.revise(self.state, "execute",
                       attack_coverage={"verdict_ceiling": "通过", "gaps": []},
                       note="S3 补齐后回写", session=self.session_for("execute"),
                       allow_relax=True)   # 待核实→通过属解锁验收，须显式放行
        entry = self.state["phases"]["execute"]
        self.assertEqual(entry["status"], "done")                 # 状态不动
        self.assertEqual(entry["attack_coverage"]["ceiling"], "通过")
        self.assertTrue(entry["attack_coverage"]["revised"])       # 留痕
        self.assertEqual(self.state["history"][-1]["action"], "revise")
        # 迁移本身也要留痕，事后能查到"谁把待核实改成了通过"
        self.assertEqual(
            self.state["history"][-1]["detail"]["transitions"]["attack_coverage"],
            "待核实 -> 通过")

    def test_revise_refuses_to_unlock_pass_without_allow_relax(self):
        """补正不得自行把未通过结论改成通过——那是给门禁开后门。"""
        self._execute_done_with_gap()
        with self.assertRaises(ValueError) as ctx:
            self.pg.revise(self.state, "execute",
                           attack_coverage={"verdict_ceiling": "通过", "gaps": []},
                           note="悄悄变绿", session=self.session_for("execute"))
        self.assertIn("升级为「通过」", str(ctx.exception))
        self.assertEqual(self.state["phases"]["execute"]["attack_coverage"]["ceiling"], "待核实")

    def test_revise_allows_tightening_and_sideways(self):
        """收紧（待核实→不通过）与平移（不通过→待核实）都是重跑门禁的正常产物，不该被拦。"""
        self._execute_done_with_gap()
        self.pg.revise(self.state, "execute",
                       attack_coverage={"verdict_ceiling": "不通过", "gaps": [{"code": "y"}]},
                       note="复测仍失败", session=self.session_for("execute"))
        self.assertEqual(self.state["phases"]["execute"]["attack_coverage"]["ceiling"], "不通过")
        self.pg.revise(self.state, "execute",
                       attack_coverage={"verdict_ceiling": "待核实", "gaps": []},
                       note="缺陷归因到环境", session=self.session_for("execute"))
        self.assertEqual(self.state["phases"]["execute"]["attack_coverage"]["ceiling"], "待核实")

    def test_revise_rejects_non_execute_phase(self):
        """check_verdict 只读 execute：写别的阶段是门禁看不见的死数据。"""
        self.finish_phase("plan")
        with self.assertRaises(ValueError) as ctx:
            self.pg.revise(self.state, "plan",
                           attack_coverage={"verdict_ceiling": "待核实", "gaps": []},
                           session=self.session_for("plan"))
        self.assertIn("只支持 execute", str(ctx.exception))
        self.assertNotIn("attack_coverage", self.state["phases"]["plan"])

    def test_revise_requires_done_phase(self):
        self.finish_phase("plan")
        with self.assertRaises(ValueError):
            self.pg.revise(self.state, "execute", attack_coverage={"verdict_ceiling": "通过"},
                           session=self.session_for("plan"))

    def test_revise_requires_at_least_one_field(self):
        self._execute_done_with_gap()
        with self.assertRaises(ValueError):
            self.pg.revise(self.state, "execute", session=self.session_for("execute"))


class ContradictoryCeilingTests(PhaseGateTestBase):
    """上游自相矛盾（ceiling=通过 却带非空 gaps）时按缺口从严。

    「通过」只是一个词，gaps 才是机械可核对的东西。若信任那个词，缺口就会被一个
    字符串抹掉——这正是本装置反复要防的「用自述代替证据」。
    """

    def test_attack_coverage_downgrades_on_contradiction(self):
        entry = self.pg._attack_check({"verdict_ceiling": "通过",
                                       "gaps": [{"code": "surface_without_hypothesis"}],
                                       "attack_density": 0.1})
        self.assertEqual(entry["ceiling"], "待核实")
        self.assertTrue(entry["reasons"], "降级后必须给出可核对理由")

    def test_exploration_downgrades_on_contradiction(self):
        entry = self.pg._exploration_check({
            "verdict_ceiling": "通过", "ready_pending": 0, "missing_views": [],
            "failed_items": [], "traversal_recorded": True,
            "mandatory_attributes": {"security": "undeclared"}})
        self.assertEqual(entry["ceiling"], "待核实")
        self.assertIn("security", "；".join(entry["gaps"]))

    def test_consistent_pass_is_not_downgraded(self):
        """没有缺口时不许误降——过严的门禁会让人绕过门禁。"""
        entry = self.pg._exploration_check({
            "verdict_ceiling": "通过", "ready_pending": 0, "missing_views": [],
            "thin_views": [], "failed_items": [], "traversal_recorded": True,
            "mandatory_attributes": {"security": "covered", "compatibility": "not_applicable",
                                     "copy": "covered"}})
        self.assertEqual(entry["ceiling"], "通过")
        self.assertEqual(entry["gaps"], [])


class ResultFieldScopeTests(PhaseGateTestBase):
    """attack_coverage / exploration 只对 execute 有意义，check_verdict 也只读它。"""

    def test_complete_rejects_conclusion_fields_on_plan(self):
        """静默丢弃会让调用方以为"交了、被记录了"，实际没进任何门禁。"""
        self.pg.start(self.state, "plan", "SESS-1")
        for kwargs in ({"attack_coverage": {"verdict_ceiling": "待核实", "gaps": []}},
                       {"exploration": {"verdict_ceiling": "通过"}}):
            with self.subTest(**{k: v for k, v in kwargs.items()}):
                with self.assertRaises(ValueError) as ctx:
                    self.pg.complete(self.state, "plan", session="SESS-1", **kwargs)
                self.assertIn("只对 execute 阶段生效", str(ctx.exception))


class HandoffMdRendering(PhaseGateTestBase):
    """交接包 md 渲染：相对路径、压缩步骤、上游指针（v1.61.0）。"""

    def _plan_checkpoint(self, artifacts=None):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1", artifacts=self.artifacts,
                       model_class=self.pg.ROUTING["execute"]["model_class"],
                       model_name=self.pg.ROUTING["execute"]["model_hint"])
        self.pg.checkpoint(self.state, "plan", self.handoff_dir, session="SESS-1",
                           artifacts=artifacts)
        return (self.handoff_dir / "handoff-plan.md").read_text(encoding="utf-8")

    def test_artifacts_shown_relative_to_workspace(self):
        inner = self.folder / "results" / "ledger.json"
        inner.parent.mkdir()
        inner.write_text("{}", encoding="utf-8")
        text = self._plan_checkpoint(artifacts=[str(inner)])
        self.assertIn("results", text, "工作区内产物应以相对路径呈现")
        self.assertNotIn(str(self.folder / "results"), text, "不得再泄露绝对路径")
        self.assertIn("全量机器清单", text, "登记视图应指到 final/交付清单.csv")

    def test_artifacts_outside_workspace_kept_absolute(self):
        outer_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: outer_dir.joinpath("shared.json").unlink(missing_ok=True))
        outer = outer_dir / "shared.json"
        outer.write_text("{}", encoding="utf-8")
        text = self._plan_checkpoint(artifacts=[str(outer)])
        self.assertIn(str(outer), text, "工作区外路径保留原样，不做有损缩写")

    def test_operation_steps_compressed_but_confirm_intact(self):
        text = self._plan_checkpoint()
        self.assertIn("1. 同会话续跑", text)
        self.assertIn("2. 跨会话续跑", text)
        self.assertIn("phase-state.json", text)
        self.assertNotIn("plan-state", text, "命令示例须指向实际 phase-state.json")
        self.assertIn("```text", text)
        self.assertIn("确认码", text)
        self.assertIn("不强制", text, "模型与思考强度只作建议")

    def test_workspace_recorded_in_handoff_json(self):
        self._plan_checkpoint()
        data = json.loads((self.handoff_dir / "handoff-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(data.get("workspace"), str(self.folder),
                         "交接包应记录工作区根作为相对化基准")

    def test_no_next_phase_renders_readable_text(self):
        """末阶段交接不得渲染 Python 字面量 None。"""
        text = self.pg._render_handoff_md({
            "task": "T", "from_phase": "adjudicate", "from_session": "S",
            "next_phase": None, "next_phase_label": None, "next_routing": None,
            "token": "ABCD1234", "confirm_text": None, "created_at": "t",
            "artifacts": [], "extra_artifacts": [], "pending_inputs": [],
            "note": None, "runtime_diagnostics": None, "workspace": str(self.folder),
        })
        self.assertNotIn("None", text, "None 是 Python 字面量，不是给人看的")
        self.assertIn("本任务三阶段已结束", text)


class AuthorizedHandoffTests(PhaseGateTestBase):
    """LH-LEAN-02 A：明确授权后可同会话/跨会话推进；模型只建议；旧包兼容。"""

    def _to_handoff(self, phase="plan"):
        session = self.state.get("active_session", "SESS-1")
        if phase == "plan":
            self.pg.start(self.state, phase, session)
        self.pg.complete(self.state, phase, session=session,
                         attack_coverage=({"verdict_ceiling": "通过", "gaps": [],
                                           "attack_density": 0.4} if phase == "execute" else None),
                         exploration=({"verdict_ceiling": "通过", "ready_pending": 0,
                                       "missing_views": [], "failed_items": [],
                                       "traversal_recorded": True,
                                       "mandatory_attributes": {"security": "covered",
                                                                "compatibility": "covered",
                                                                "copy": "covered"},
                                       "message": "ok"} if phase == "execute" else None),
                         collection=self.clean_collection_file() if phase == "execute" else None,
                         ui_handoff="not_applicable" if phase == "execute" else None)
        nxt = self.pg.NEXT_PHASE[phase]
        if nxt:
            self.pg.submit(self.state, nxt, session=session,
                           artifacts=self.artifacts if nxt == "execute" else None)
        self.pg.checkpoint(self.state, phase, self.handoff_dir, session=session)
        return self.state["phases"][phase]["handoff"]

    def _delivery(self):
        (self.folder / "ledger-r1").mkdir(exist_ok=True)
        for name, content in (
                ("findings.jsonl", "[]\n"), ("裁决结果.csv", "id,classification\n"),
                ("验收报告.md", "# 验收报告\n"), ("ledger-summary.json", "{}"),
                ("attack-coverage.csv", "surf_id,status\n"), ("ledger-r1/events.jsonl", "{}\n")):
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(
            "delivery_bundle", ROOT / "scripts" / "delivery_bundle.py")
        delivery_bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(delivery_bundle)
        return delivery_bundle.build(str(self.folder))["manifest_path"]

    def _finish_same_session_chain(self, confirm_execute="我授权在本会话执行第2阶段",
                                   confirm_adjudicate="确认进入第三阶段",
                                   execute_session=None):
        self._to_handoff("plan")
        self.pg.save(self.state_path, self.state)
        self.state = self.pg.load(self.state_path)
        self.pg.resume(self.state, "execute", execute_session, confirm_execute)
        self.assertEqual(self.state["phases"]["execute"]["approval"]["mode"],
                         "same_session_authorized")
        self.pg.save(self.state_path, self.state)
        self.state = self.pg.load(self.state_path)
        self.pg.start(self.state, "execute", "SESS-1")
        self._to_handoff("execute")
        self.pg.resume(self.state, "adjudicate", "SESS-1", confirm_adjudicate)
        self.pg.start(self.state, "adjudicate", "SESS-1")
        self.pg.complete(self.state, "adjudicate", session="SESS-1", delivery=self._delivery())
        self.assertEqual(self.state["phases"]["adjudicate"]["status"], "done")

    def _fresh_demo_handoff(self, name, task="DEMO", token="1234ABCD"):
        """临时样例：任务 DEMO + 阶段 execute + 确认码 1234ABCD，强制重算交接包双文件。"""
        self.state_path = self.folder / f"{name}.json"
        self.handoff_dir = self.folder / f"handoff-{name}"
        self.handoff_dir.mkdir()
        self.state = self.pg.init_state(self.state_path, task, "SESS-1",
                                        self.pg.ROUTING["plan"]["model_class"],
                                        self.pg.ROUTING["plan"]["model_hint"])
        self._to_handoff("plan")
        record = self.state["phases"]["plan"]["handoff"]
        json_path, md_path = Path(record["json"]), Path(record["markdown"])
        data = json.loads(json_path.read_text(encoding="utf-8"))
        data["token"] = token
        data["confirm_text"] = self.pg.HANDOFF_CONFIRM_TEMPLATE.format(
            task=task, phase="execute", token=token)
        json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(self.pg._render_handoff_md(data), encoding="utf-8")
        record["token"] = token
        return self.state

    def test_same_session_sentences_and_session_omission_matrix(self):
        matrix = [
            ("SESS-1", "我授权你在当前会话执行第二阶段", True),
            ("SESS-1", "继续执行第二阶段", True),
            ("SESS-1", "确认进入第2阶段", True),
            ("SESS-1", "确认2阶", False),
            ("SESS-1", "确认2阶段", False),
            ("SESS-1", "我授权你在当前会话执行第二阶", False),
            (None, "我授权你在当前会话执行第二阶段", True),
            (None, "我授权你在本会话执行第2阶段", True),
            (None, "继续执行第二阶段", False),
            (None, "确认进入第2阶段", False),
        ]
        for index, (session, text, accepted) in enumerate(matrix):
            with self.subTest(session=session, text=text):
                state = self._fresh_demo_handoff(f"matrix-{index}")
                before = json.dumps(state, sort_keys=True, ensure_ascii=False)
                if accepted:
                    self.pg.resume(state, "execute", session, text)
                    self.assertEqual(state["phases"]["execute"]["status"], "approved")
                    self.assertEqual(state["phases"]["execute"]["approval"]["mode"],
                                     "same_session_authorized")
                    self.assertEqual(state["phases"]["execute"]["approval"]["to_session"], "SESS-1")
                    self.assertEqual([s["id"] for s in state["sessions"]], ["SESS-1"])
                else:
                    with self.assertRaises(ValueError):
                        self.pg.resume(state, "execute", session, text)
                    self.assertEqual(json.dumps(state, sort_keys=True, ensure_ascii=False), before)
                    self.assertEqual(state["phases"]["execute"]["status"], "awaiting_approval")

    def test_same_session_missing_session_requires_unique_current_binding(self):
        state = self._fresh_demo_handoff("nobind")
        state["sessions"] = []
        with self.assertRaises(ValueError) as ctx:
            self.pg.resume(state, "execute", None, "我授权你在当前会话执行第二阶段")
        self.assertIn("会话记录缺失", str(ctx.exception))
        self.assertEqual(state["phases"]["execute"]["status"], "awaiting_approval")
        state = self._fresh_demo_handoff("ambig")
        state["active_session"] = "SESS-OTHER"
        before = json.dumps(state, sort_keys=True, ensure_ascii=False)
        with self.assertRaises(ValueError) as ctx:
            self.pg.resume(state, "execute", None, "我授权你在当前会话执行第二阶段")
        self.assertIn("绑定不唯一", str(ctx.exception))
        self.assertEqual(json.dumps(state, sort_keys=True, ensure_ascii=False), before)
        state = self._fresh_demo_handoff("nobind-active")
        state["active_session"] = None
        before = json.dumps(state, sort_keys=True, ensure_ascii=False)
        with self.assertRaises(ValueError) as ctx:
            self.pg.resume(state, "execute", None, "我授权你在当前会话执行第二阶段")
        self.assertIn("缺少唯一当前会话绑定", str(ctx.exception))
        self.assertEqual(json.dumps(state, sort_keys=True, ensure_ascii=False), before)
        # 显式传入原会话时仍可推进（不依赖缺失的宿主表示）
        self.pg.resume(state, "execute", "SESS-1", "继续执行第二阶段")
        self.assertEqual(state["phases"]["execute"]["status"], "approved")

    def test_same_session_full_original_sentence_strict_sample_match(self):
        good = "作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」execute，确认码 1234ABCD，"
        for index, session in enumerate((None, "SESS-1")):
            with self.subTest(session=session):
                state = self._fresh_demo_handoff(f"full-ok-{index}")
                self.pg.resume(state, "execute", session, good)
                self.assertEqual(state["phases"]["execute"]["approval"]["mode"],
                                 "same_session_authorized")
                self.assertEqual(state["phases"]["execute"]["approval"]["to_session"], "SESS-1")
        bads = [
            "作为授权者 我授权你在本会话执行第2阶段：续跑「OTHER」execute，确认码 1234ABCD，",
            "作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」adjudicate，确认码 1234ABCD，",
            "作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」execute，确认码 1234ABCE，",
            "作为授权者 我授权你在本会话执行第3阶段：续跑「DEMO」execute，确认码 1234ABCD，",
            "作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」execute",
        ]
        for index, bad in enumerate(bads):
            with self.subTest(bad=bad):
                state = self._fresh_demo_handoff(f"full-bad-{index}")
                before = json.dumps(state, sort_keys=True, ensure_ascii=False)
                with self.assertRaises(ValueError):
                    self.pg.resume(state, "execute", None, bad)
                self.assertEqual(json.dumps(state, sort_keys=True, ensure_ascii=False), before)
                self.assertEqual(state["phases"]["execute"]["status"], "awaiting_approval")
        # 任务样例也必须严格匹配：状态任务非 DEMO 时同一原话拒绝
        state = self._fresh_demo_handoff("full-task-mismatch", task="TASK-1")
        with self.assertRaises(ValueError):
            self.pg.resume(state, "execute", None, good)
        self.assertEqual(state["phases"]["execute"]["status"], "awaiting_approval")

    def test_cross_session_standard_sentence_with_trailing_comma_new_and_legacy(self):
        standard = "续跑「DEMO」execute，确认码 1234ABCD，"
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                state = self._fresh_demo_handoff(f"cross-standard-{legacy}")
                json_path = md_path = None
                before_json = before_md = None
                if legacy:
                    record = state["phases"]["plan"]["handoff"]
                    json_path, md_path = Path(record["json"]), Path(record["markdown"])
                    data = json.loads(json_path.read_text(encoding="utf-8"))
                    data.pop("auth_policy", None)
                    data["confirm_text"] = self.pg.LEGACY_HANDOFF_CONFIRM_TEMPLATE.format(
                        task="DEMO", phase="execute", label="批量执行与状态采集", token="1234ABCD",
                        model_hint=self.pg.ROUTING["execute"]["model_hint"],
                        model_class=self.pg.ROUTING["execute"]["model_class"])
                    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
                    md_path.write_text(self.pg._render_handoff_md(data), encoding="utf-8")
                    before_json, before_md = json_path.read_bytes(), md_path.read_bytes()
                self.pg.resume(state, "execute", "SESS-2", standard)
                self.assertEqual(state["phases"]["execute"]["approval"]["mode"], "cross_session")
                self.assertEqual(state["phases"]["execute"]["approval"]["authorization"],
                                 "original_confirm_text")
                self.assertEqual(state["active_session"], "SESS-2")
                if legacy:
                    self.assertEqual(json_path.read_bytes(), before_json, "旧包不因接受标准句而改写")
                    self.assertEqual(md_path.read_bytes(), before_md)

    def test_cross_session_standard_sentence_rejects_wrong_task_phase_or_code(self):
        state = self._fresh_demo_handoff("cross-standard-bad")
        before = json.dumps(state, sort_keys=True, ensure_ascii=False)
        bads = [
            "续跑「OTHER」execute，确认码 1234ABCD，",
            "续跑「DEMO」adjudicate，确认码 1234ABCD，",
            "续跑「DEMO」execute，确认码 1234ABCE，",
            "续跑「DEMO」execute，确认码 1234ABCD，模型多余",
        ]
        for bad in bads:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.pg.resume(state, "execute", "SESS-2", bad)
                self.assertEqual(json.dumps(state, sort_keys=True, ensure_ascii=False), before)
                self.assertEqual(state["phases"]["execute"]["status"], "awaiting_approval")

    def test_same_session_two_hops_reach_verdict_without_duplicate_or_fake_model(self):
        self._finish_same_session_chain()
        self.assertEqual([s["id"] for s in self.state["sessions"]], ["SESS-1"])
        self.assertIsNone(self.state["sessions"][0].get("closed_at"))
        self.assertEqual(self.state["active_session"], "SESS-1")
        self.assertIsNone(self.state["phases"]["execute"]["routing"]["declared_class"])
        self.assertIsNone(self.state["phases"]["adjudicate"]["routing"]["declared_class"])
        plan_history = [h for h in self.state["history"] if h["phase"] == "plan"]
        self.assertTrue(any(h["action"] == "complete" and h["detail"].get("session") == "SESS-1"
                            for h in plan_history), "原阶段完成留痕须保留")
        self.assertTrue(any(h["action"] == "resume" and h["phase"] == "execute"
                            for h in self.state["history"]))
        self.assertFalse(self.state["phases"]["plan"]["handoff"]["consumed"] is False)
        check = self.check()
        self.assertTrue(check["verdict_allowed"], check["reasons"])
        self.assertIsNone(check["phase_ceiling"], check["limitations"])
        self.assertTrue(any(w["code"] == "routing_undeclared" for w in check["warnings"]))

    def test_same_session_missing_host_id_uses_bound_session_and_reopen_not_conflict(self):
        self._to_handoff("plan")
        self.state["sessions"][0]["closed_at"] = "2026-01-01T00:00:00+00:00"
        self.pg.resume(self.state, "execute", None, "我授权在本会话执行第2阶段")
        self.assertEqual([s["id"] for s in self.state["sessions"]], ["SESS-1"])
        self.assertIsNone(self.state["sessions"][0]["closed_at"])
        self.assertIn("reopened_at", self.state["sessions"][0])
        self.assertEqual(self.state["active_session"], "SESS-1")
        self.assertEqual(self.state["phases"]["plan"]["handoff"]["consumed_by_session"], "SESS-1")
        self.assertTrue(self.state["phases"]["plan"]["handoff"]["consumed"])

    def test_same_session_bad_confirmations_rejected_without_state_change(self):
        self._to_handoff("plan")
        before = json.dumps(self.state, sort_keys=True, ensure_ascii=False)
        token = self.state["phases"]["plan"]["handoff"]["token"]
        bads = [
            "继续", f"确认码 {token}", "确认进入第三阶段", "确认2阶", "确认2阶段",
            "我授权你在当前会话执行第二阶", "确认进入第2阶", "我授权在本会话执行第3阶段",
            "我不授权在本会话执行第2阶段", "是否确认进入第2阶段？", "不要进入第2阶段",
            "示例：我授权在本会话执行第2阶段", "“我授权在本会话执行第2阶段”",
            f"我授权在本会话执行第2阶段，确认码 DEADBEEF",
        ]
        for bad in bads:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.pg.resume(self.state, "execute", "SESS-1", bad)
                self.assertEqual(json.dumps(self.state, sort_keys=True, ensure_ascii=False), before)
                self.assertEqual(self.state["phases"]["execute"]["status"], "awaiting_approval")
        # 跨会话位置只给同会话授权句：不能把未知跨会话假定为原会话
        with self.assertRaises(ValueError):
            self.pg.resume(self.state, "execute", "SESS-2", "我授权在本会话执行第2阶段")
        self.assertEqual(json.dumps(self.state, sort_keys=True, ensure_ascii=False), before)

    def test_cross_session_original_text_and_short_form_and_once_only(self):
        self._to_handoff("plan")
        data = json.loads(Path(self.state["phases"]["plan"]["handoff"]["json"]).read_text(
            encoding="utf-8"))
        token = data["token"]
        # 原确认文本
        self.pg.resume(self.state, "execute", "SESS-2", data["confirm_text"])
        self.assertEqual(self.state["phases"]["execute"]["approval"]["authorization"],
                         "original_confirm_text")
        self.assertIsNone(self.state["phases"]["execute"]["routing"]["declared_class"],
                          "未声明模型时不得伪造实际模型")
        before = json.dumps(self.state, sort_keys=True, ensure_ascii=False)
        with self.assertRaises(ValueError):
            self.pg.resume(self.state, "execute", "SESS-3", data["confirm_text"])
        self.assertEqual(json.dumps(self.state, sort_keys=True, ensure_ascii=False), before)

        fresh = self.pg.init_state(self.folder / "short.json", "TASK-1", "SESS-1")
        self.pg.start(fresh, "plan", "SESS-1")
        self.pg.complete(fresh, "plan", session="SESS-1")
        self.pg.submit(fresh, "execute", session="SESS-1", artifacts=self.artifacts)
        (self.folder / "short-handoff").mkdir()
        self.pg.checkpoint(fresh, "plan", self.folder / "short-handoff", session="SESS-1")
        token = fresh["phases"]["plan"]["handoff"]["token"]
        short = f"TASK-1 execute {token}"
        self.pg.resume(fresh, "execute", "SESS-2", short, model_class="fast")
        self.assertEqual(fresh["phases"]["execute"]["approval"]["authorization"],
                         "task_phase_code")

    def test_cross_session_rejects_wrong_or_malformed_confirmations(self):
        self._to_handoff("plan")
        token = self.state["phases"]["plan"]["handoff"]["token"]
        before = json.dumps(self.state, sort_keys=True, ensure_ascii=False)
        bads = [
            f"确认码 {token}", f"TASK-1 execute DEADBEEF", f"TASK-2 execute {token}",
            f"TASK-1 adjudicate {token}", f"不续跑 TASK-1 execute {token}",
            f"TASK-1 execute {token}？", f"示例：TASK-1 execute {token}",
        ]
        for bad in bads:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.pg.resume(self.state, "execute", "SESS-2", bad)
                self.assertEqual(json.dumps(self.state, sort_keys=True, ensure_ascii=False), before)

    def test_legacy_handoff_preserved_and_original_confirm_text_works(self):
        self._to_handoff("plan")
        record = self.state["phases"]["plan"]["handoff"]
        json_path, md_path = Path(record["json"]), Path(record["markdown"])
        data = json.loads(json_path.read_text(encoding="utf-8"))
        data.pop("auth_policy", None)
        data["confirm_text"] = self.pg.LEGACY_HANDOFF_CONFIRM_TEMPLATE.format(
            task="TASK-1", phase="execute", label="批量执行与状态采集", token=data["token"],
            model_hint=self.pg.ROUTING["execute"]["model_hint"],
            model_class=self.pg.ROUTING["execute"]["model_class"])
        legacy_json = json.dumps(data, ensure_ascii=False, indent=2)
        legacy_md = self.pg._render_handoff_md(data)
        json_path.write_text(legacy_json, encoding="utf-8")
        md_path.write_text(legacy_md, encoding="utf-8")
        self.assertIsNone(self.pg._handoff_problem(self.state, "plan"))
        self.assertIn("1. 结束当前会话", legacy_md)
        js_before, md_before = json_path.read_bytes(), md_path.read_bytes()
        self.pg.resume(self.state, "execute", "SESS-2", data["confirm_text"])
        self.assertEqual(self.state["phases"]["execute"]["status"], "approved")
        self.assertEqual(json_path.read_bytes(), js_before, "旧包确认文本不得改写或重算")
        self.assertEqual(md_path.read_bytes(), md_before)

    def test_package_inconsistency_and_incomplete_phase_rejected(self):
        self._to_handoff("plan")
        md_path = Path(self.state["phases"]["plan"]["handoff"]["markdown"])
        original = md_path.read_text(encoding="utf-8")
        md_path.write_text(original + "\n篡改\n", encoding="utf-8")
        before = json.dumps(self.state, sort_keys=True, ensure_ascii=False)
        with self.assertRaises(ValueError):
            self.pg.resume(self.state, "execute", "SESS-1", "我授权在本会话执行第2阶段")
        self.assertEqual(json.dumps(self.state, sort_keys=True, ensure_ascii=False), before)
        md_path.write_text(original, encoding="utf-8")
        # 阶段未 complete 时不能 checkpoint/resume 下一阶段
        fresh = self.pg.init_state(self.folder / "fresh.json", "TASK-2", "SESS-1")
        self.pg.start(fresh, "plan", "SESS-1")
        before_fresh = json.dumps(fresh, sort_keys=True, ensure_ascii=False)
        with self.assertRaises(ValueError):
            self.pg.checkpoint(fresh, "plan", self.folder / "fresh-handoff", session="SESS-1")
        with self.assertRaises(ValueError):
            self.pg.resume(fresh, "execute", "SESS-1", "我授权在本会话执行第2阶段")
        self.assertEqual(json.dumps(fresh, sort_keys=True, ensure_ascii=False), before_fresh)


if __name__ == "__main__":
    unittest.main()
