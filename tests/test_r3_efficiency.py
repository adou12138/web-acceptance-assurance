"""LH-EFF-R3 效率与止损专项验收测试（T01-T07）。

覆盖：
- T01 同轮同通道同目标 12 次连续只读超时最多派发 2 次，第 3 次起阻断；换命令/重启不清零；
  独立通道继续；仅确认恢复后解除；业务等待 pending_verification 不判失败。
- T02 编辑页脏/未知状态暂停导航，不自动保存/丢弃/强关；仅 clean 放行一次。
- T03 已保存副本发布空返回/重启：首次恢复只读读回；重复新增/再次发布为 0；读回已发布才转填写页验证；
  未证实保持待核实；读回确认未生效需关联尝试。
- T04 并发重复事件不重复计数；写前落盘后崩溃恢复未知；旧轮次/错绑/损坏拒绝；假敏感值不泄密；
  宿主 StepwiseExecutor 派发前/返回后真实接线；execution_ledger.resume_view 台账优先。
- T05 环境事实登记后跨进程查询受影响未执行用例；仅相关剩余用例提示/暂停隔离；过期/冲突/缺证据/
  跨项目/未确认不自动采纳；已发布态测试例外；冲突不自动执行。
- T06 固定模拟时钟等待度量：累计 vs 区间并集、唯一事件去重、缺时间标未知、跨夜单列，无真实 sleep。
- T07 宿主入口文档与规范包含可执行命令、返回值处理与回归兼容（旧交接格式、旧握手门禁）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import environment_facts as ef  # noqa: E402
import execution_guard as guard  # noqa: E402

TARGET = "https://example.invalid/app"
ROUND = "ROUND-R3"


def _utf8_child_env():
    """显式为子进程指定 UTF-8 输出，与父进程读取编码一致，并保留其余环境变量。"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _new_dir():
    tmp = tempfile.TemporaryDirectory()
    return tmp, Path(tmp.name)


class T01ChannelStopLossTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "execution-guard.json"

    def _before(self, step, channel="ctx-A", action="snapshot", case="TC-01", **kw):
        return guard.before(
            self.state, round_id=ROUND, target=TARGET, browser_channel=channel,
            case_id=case, attempt_id="A1", step_id=step, action_kind="readonly",
            action=action, **kw)

    def _record(self, step, outcome, channel="ctx-A", case="TC-01", **kw):
        return guard.record(
            self.state, round_id=ROUND, target=TARGET, browser_channel=channel,
            case_id=case, attempt_id="A1", step_id=step, outcome=outcome, **kw)

    def test_t01_12_consecutive_readonly_timeouts_dispatch_at_most_2(self):
        dispatched, blocked = 0, 0
        for i in range(12):
            # 换命令名（不同 action）不能绕过计数
            dec = self._before(f"s{i}", action=f"snapshot-v{i}", now_ms=1000 + i)
            if dec["allowed"]:
                dispatched += 1
                rec = self._record(f"s{i}", "timeout", now_ms=1100 + i)
                self.assertIn(rec["channel"]["status"], ("degraded", "frozen"))
            else:
                blocked += 1
                self.assertEqual(dec["status"], "blocked")
                self.assertIn("channel_frozen", dec["reason_codes"])
        self.assertEqual(dispatched, 2)
        self.assertEqual(blocked, 10)
        view = guard.resume(self.state, round_id=ROUND, target=TARGET,
                            independent_items=[{"id": "TC-02", "browser_channel": "ctx-B"},
                                               {"id": "TC-03", "browser_channel": "ctx-A"}])
        report = self._before("s12", action="snapshot", now_ms=5000, independent_items=[
            {"id": "TC-02", "browser_channel": "ctx-B"},
            {"id": "TC-03", "browser_channel": "ctx-A"}])["report"]
        self.assertEqual(report["last_success_step"], None)
        self.assertEqual(report["unknowns"], [])
        self.assertTrue(any("通道冻结" in a for a in report["recovery_actions"]))
        self.assertEqual([x["id"] for x in report["independent_progressable"]], ["TC-02"])
        self.assertEqual(view["channels"]["ctx-A"]["status"], "frozen")
        # 独立通道继续
        other = self._before("b1", channel="ctx-B", action="snapshot", case="TC-02", now_ms=5001)
        self.assertTrue(other["allowed"])
        # 仅确认恢复后解除：无证据的恢复被拒
        with self.assertRaises(guard.GuardError) as ctx_err:
            guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                         outcome="recovered", record_kind="recovery", now_ms=5100)
        self.assertEqual(ctx_err.exception.code, "invalid_value")
        # 伪造恢复也不行：必须有本地证据
        guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                     outcome="recovered", record_kind="recovery",
                     evidence=["evidence/recovery/session-restored.txt"], now_ms=5200)
        after = self._before("s13", action="snapshot", now_ms=5300)
        self.assertTrue(after["allowed"])
        self.assertEqual(after["channel"]["status"], "healthy")

    def test_t01_restart_new_process_does_not_reset_counter(self):
        for i in range(2):
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "execution_guard.py"), "before",
                 "--state", str(self.state), "--round-id", ROUND, "--target", TARGET,
                 "--browser-channel", "ctx-A", "--case-id", "TC-01", "--attempt-id", "A1",
                 "--step-id", f"cli-{i}", "--action-kind", "readonly", "--action", f"cmd-{i}",
                 "--now-ms", str(1000 + i)],
                capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            dec = json.loads(proc.stdout)
            self.assertTrue(dec["allowed"])
            rec = subprocess.run(
                [sys.executable, str(SCRIPTS / "execution_guard.py"), "record",
                 "--state", str(self.state), "--round-id", ROUND, "--target", TARGET,
                 "--browser-channel", "ctx-A", "--case-id", "TC-01", "--attempt-id", "A1",
                 "--step-id", f"cli-{i}", "--outcome", "timeout", "--now-ms", str(1100 + i)],
                capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
            self.assertEqual(rec.returncode, 0, rec.stdout + rec.stderr)
        third = self._before("cli-2", action="different-command", now_ms=2000)
        self.assertFalse(third["allowed"])
        self.assertIn("channel_frozen", third["reason_codes"])

    def test_t01_degraded_allows_at_most_one_inflight_diagnostic(self):
        first = self._before("ro-1", action="snapshot", now_ms=1000)
        self.assertTrue(first["allowed"])
        rec = self._record("ro-1", "timeout", now_ms=1100)
        self.assertEqual(rec["channel"]["status"], "degraded")
        diag = self._before("diag-1", action="diagnostic-read", now_ms=1200)
        self.assertTrue(diag["allowed"])
        self.assertTrue(diag["bounded_retry"])
        # 在途诊断未记录结果前，同通道不得再派发第二项只读/读回；写与导航仍停派
        second = self._before("diag-2", action="diagnostic-read-2", now_ms=1300)
        self.assertFalse(second["allowed"])
        self.assertEqual(second["reason_codes"], ["channel_diagnostic_in_flight"])
        rb = guard.before(
            self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
            case_id="TC-01", attempt_id="A1", step_id="diag-rb", action_kind="readback",
            action="readonly-readback", now_ms=1310)
        self.assertFalse(rb["allowed"])
        self.assertIn("channel_diagnostic_in_flight", rb["reason_codes"])
        wr = guard.before(
            self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
            case_id="TC-01", attempt_id="A1", step_id="diag-wr", action_kind="write",
            action="publish", write_group="publish", object_id="OBJ-1", now_ms=1320)
        self.assertFalse(wr["allowed"])
        self.assertIn("channel_degraded_readonly_only", wr["reason_codes"])
        # 跨进程视图持久化在途诊断，且只提示等待该诊断
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "execution_guard.py"), "resume",
             "--state", str(self.state), "--round-id", ROUND, "--target", TARGET],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        view = json.loads(proc.stdout)
        self.assertEqual(view["channels"]["ctx-A"]["diagnostic_in_flight"], diag["event_id"])
        self.assertEqual([a["kind"] for a in view["next_actions"] if a.get("browser_channel") == "ctx-A"],
                         ["await_inflight_diagnostic"])
        # 该诊断明确记录成功后通道恢复健康，才允许后续只读
        done = self._record("diag-1", "ok", now_ms=1400)
        self.assertEqual(done["channel"]["status"], "healthy")
        self.assertIsNone(done["channel"]["diagnostic_in_flight"])
        after = self._before("ro-2", action="snapshot", now_ms=1500)
        self.assertTrue(after["allowed"])

    def test_t01_business_pending_verification_not_product_failure(self):
        dec = self._before("async-1", action="查询导出任务")
        self.assertTrue(dec["allowed"])
        rec = self._record("async-1", "pending_verification", now_ms=1500)
        self.assertEqual(rec["channel"]["status"], "healthy")
        self.assertEqual(rec["channel"]["consecutive_readonly_timeouts"], 0)
        nxt = self._before("async-wait-2", action="条件等待终态", now_ms=1600)
        self.assertTrue(nxt["allowed"])
        view = guard.resume(self.state)
        self.assertEqual(len(view["pending_verification"]), 1)
        self.assertEqual(view["pending_verification"][0]["kind"], "business_wait_pending")
        self.assertTrue(any(a["kind"] == "pending_verification" for a in view["next_actions"]))
        self.assertEqual(view["forbidden"], [])


class T02NavigationDirtyStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "execution-guard.json"

    def _nav(self, step, page_state):
        return guard.before(
            self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
            case_id="TC-EDIT", attempt_id="A1", step_id=step, action_kind="navigation",
            action="click-back-to-list", page_state=page_state, object_id="survey-1")

    def test_t02_dirty_and_unknown_pause_navigation_clean_only(self):
        dirty = self._nav("n1", "dirty")
        unknown = self._nav("n2", "unknown")
        missing = self._nav("n3", None)
        self.assertEqual(dirty["reason_codes"], ["dirty_state_paused"])
        self.assertEqual(unknown["reason_codes"], ["page_state_unknown"])
        self.assertEqual(missing["reason_codes"], ["page_state_unknown"])
        for dec in (dirty, unknown, missing):
            self.assertFalse(dec["allowed"])
        clean = self._nav("n4", "clean")
        self.assertTrue(clean["allowed"])
        guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                     case_id="TC-EDIT", attempt_id="A1", step_id="n4", outcome="ok", now_ms=1200)
        allowed = [e for e in json.loads(self.state.read_text(encoding="utf-8"))["events"]
                   if e["kind"] == "before" and e["decision"] == "allowed"]
        self.assertEqual(len(allowed), 1)


class T03WriteUnknownReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "execution-guard.json"
        base = dict(round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                    case_id="R3-05", attempt_id="A1", object_id="221313")
        self.base = base
        dec = guard.before(self.state, step_id="save-copy", action_kind="write",
                           action="save-copy", write_group="save", **base)
        self.assertTrue(dec["allowed"])
        guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                     case_id="R3-05", attempt_id="A1", step_id="save-copy", outcome="ok", now_ms=1100)

    def test_t03_empty_publish_after_restart_readonly_readback_only(self):
        dec = guard.before(self.state, step_id="publish", action_kind="write",
                           action="publish", write_group="publish", **self.base)
        self.assertTrue(dec["allowed"])
        rec = guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                           case_id="R3-05", attempt_id="A1", step_id="publish",
                           outcome="empty", now_ms=1300)
        self.assertTrue(rec["pending_readback"])
        self.assertTrue(rec["replay_forbidden"])
        # 重启/跨进程恢复
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "execution_guard.py"), "resume",
             "--state", str(self.state), "--round-id", ROUND, "--target", TARGET],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        view = json.loads(proc.stdout)
        self.assertEqual(view["next_actions"][0]["kind"], "readonly_readback")
        self.assertEqual([u["object_id"] for u in view["unknowns"]], ["221313"])
        self.assertTrue(any(f["kind"] == "write_replay" for f in view["forbidden"]))
        # 重复新增与再次发布均为 0
        dup_add = guard.before(self.state, step_id="add-again", action_kind="write",
                               action="add-copy", write_group="create", **self.base)
        republish = guard.before(self.state, step_id="publish-again", action_kind="write",
                                 action="publish", write_group="publish", **self.base)
        self.assertEqual(dup_add["reason_codes"], ["write_unknown_readback_required"])
        self.assertEqual(republish["reason_codes"], ["write_unknown_readback_required"])
        # 同通道重试读回仍被冻结/无关，用独立只读通道读回
        rb_base = dict(round_id=ROUND, target=TARGET, browser_channel="http-readback",
                       case_id="R3-05", attempt_id="A1", object_id="221313")
        rb = guard.before(self.state, step_id="readback-1", action_kind="readback",
                          action="readonly-readback", **rb_base)
        self.assertTrue(rb["allowed"])
        # 未证实：保持待核实，仍禁止写
        guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="http-readback",
                     case_id="R3-05", attempt_id="A1", step_id="readback-1",
                     outcome="unconfirmed", now_ms=1500)
        still = guard.resume(self.state)
        self.assertEqual(still["next_actions"][0]["kind"], "readonly_readback")
        self.assertEqual(len(still["unknowns"]), 1)
        republish2 = guard.before(self.state, step_id="publish-again-2", action_kind="write",
                                  action="publish", write_group="publish", **self.base)
        self.assertFalse(republish2["allowed"])
        # 读回已发布才转填写页验证
        rb2 = guard.before(self.state, step_id="readback-2", action_kind="readback",
                           action="readonly-readback", **rb_base)
        self.assertTrue(rb2["allowed"])
        guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="http-readback",
                     case_id="R3-05", attempt_id="A1", step_id="readback-2",
                     outcome="confirmed_effect", now_ms=1700)
        confirmed = guard.resume(self.state)
        self.assertEqual(confirmed["next_actions"][0]["kind"], "readonly_verify_fill_page")
        self.assertEqual(len(confirmed["unknowns"]), 0)
        # 再次发布/重复新增为 0，只读填写页验证允许
        republish3 = guard.before(self.state, step_id="publish-again-3", action_kind="write",
                                  action="publish", write_group="publish", **self.base)
        add3 = guard.before(self.state, step_id="add-again-3", action_kind="write",
                            action="add-copy", write_group="create", **self.base)
        verify = guard.before(self.state, step_id="fill-verify", action_kind="readonly",
                              action="verify-fill-page", **self.base)
        self.assertEqual(republish3["reason_codes"], ["write_already_confirmed_no_replay"])
        self.assertIn("write_already_confirmed_no_replay", add3["reason_codes"])
        self.assertTrue(verify["allowed"])


    def test_t03_readback_binding_mismatch_or_missing_dimension_keeps_unknown(self):
        state = Path(self.tmp.name) / "binding-guard.json"
        base = dict(round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                    case_id="R3-BIND", attempt_id="A1", object_id="221313",
                    role_code="editor", login_status="logged_in",
                    environment="test", version="v1.2.3")
        dec = guard.before(state, step_id="publish", action_kind="write",
                           action="publish", write_group="publish", **base)
        self.assertTrue(dec["allowed"])
        guard.record(state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                     case_id="R3-BIND", attempt_id="A1", step_id="publish",
                     outcome="empty", now_ms=1200)
        original_binding = {"role_code": "editor", "login_status": "logged_in",
                            "environment": "test", "version": "v1.2.3",
                            "object_id": "221313"}
        view0 = guard.resume(state)
        self.assertEqual(len(view0["unknowns"]), 1)
        self.assertEqual(view0["unknowns"][0]["binding"], original_binding)
        self.assertEqual(view0["unknowns"][0]["role_code"], "editor")
        self.assertEqual(view0["unknowns"][0]["environment"], "test")
        self.assertEqual(view0["unknowns"][0]["version"], "v1.2.3")
        rb_base = dict(base, browser_channel="http-readback")
        negative_cases = [
            ("wrong-role", {"role_code": "viewer"}, "confirmed_effect"),
            ("wrong-object", {"object_id": "999999"}, "confirmed_effect"),
            ("wrong-environment", {"environment": "prod"}, "confirmed_effect"),
            ("wrong-version", {"version": "v9.9.9"}, "confirmed_effect"),
            ("missing-role", {"role_code": None}, "confirmed_effect"),
            ("missing-object", {"object_id": None}, "confirmed_effect"),
            ("missing-environment", {"environment": None}, "confirmed_effect"),
            ("missing-version", {"version": None}, "confirmed_effect"),
            ("missing-login", {"login_status": None}, "confirmed_effect"),
            ("wrong-object-not-applied", {"object_id": "888888"}, "confirmed_not_applied"),
        ]
        for index, (name, overrides, outcome) in enumerate(negative_cases):
            step = f"rb-{name}"
            params = {**rb_base, **overrides}
            rb = guard.before(state, step_id=step, action_kind="readback",
                              action="readonly-readback", **params)
            self.assertTrue(rb["allowed"], name)
            guard.record(state, round_id=ROUND, target=TARGET, browser_channel="http-readback",
                         case_id="R3-BIND", attempt_id="A1", step_id=step,
                         outcome=outcome, now_ms=1300 + index)
            view = guard.resume(state)
            self.assertEqual(len(view["unknowns"]), 1, name)
            self.assertIn(view["writes"][0]["state"], ("unknown", "intent_recorded_unknown"), name)
            self.assertEqual(view["writes"][0]["state"], view["unknowns"][0]["state"], name)
            self.assertEqual(view["writes"][0]["binding"], original_binding, name)
            self.assertEqual(view["unknowns"][0]["binding"], original_binding, name)
            self.assertEqual(view["role_code"], "editor", name)
            self.assertEqual(view["last_object_id"], "221313", name)
            self.assertEqual(view["next_actions"][0]["kind"], "readonly_readback", name)
        # 仅全部维度一致（且原先已知维度不得缺失）的独立读回才能解除未知
        match = guard.before(state, step_id="rb-match", action_kind="readback",
                             action="readonly-readback", **rb_base)
        self.assertTrue(match["allowed"])
        guard.record(state, round_id=ROUND, target=TARGET, browser_channel="http-readback",
                     case_id="R3-BIND", attempt_id="A1", step_id="rb-match",
                     outcome="confirmed_effect", now_ms=1600)
        view_done = guard.resume(state)
        self.assertEqual(view_done["unknowns"], [])
        self.assertEqual(view_done["writes"][0]["state"], "effect_confirmed")
        self.assertEqual(view_done["writes"][0]["binding"], original_binding)


class T04GuardIntegrityAndHooksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "execution-guard.json"

    def _before(self, step="s1", case="TC-01", action_kind="readonly", action="snapshot", **kw):
        return guard.before(
            self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
            case_id=case, attempt_id="A1", step_id=step, action_kind=action_kind,
            action=action, **kw)

    def test_t04_concurrent_duplicate_events_not_double_counted(self):
        dec = self._before("w1", action_kind="write", action="save", object_id="OBJ-1", write_group="save")
        self.assertTrue(dec["allowed"])
        results = []
        errors = []

        def worker():
            try:
                results.append(guard.record(
                    self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                    case_id="TC-01", attempt_id="A1", step_id="w1", outcome="ok",
                    event_id="EV-DUP-1", now_ms=2000))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for r in results if r.get("duplicate")), 3)
        summary = guard.summarize(self.state)
        round_summary = summary["rounds"][ROUND]
        self.assertEqual(round_summary["unique_event_count"], 2)  # 1 before + 1 unique record
        self.assertEqual(round_summary["calls"]["dispatched"], 1)

    def _cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "execution_guard.py"), *args],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())

    def test_t04_duplicate_event_id_blocked_cross_process_and_conflict_rejected(self):
        state = self.dir / "dup-guard.json"
        base = ["--state", str(state), "--round-id", ROUND, "--target", TARGET,
                "--browser-channel", "ctx-A", "--case-id", "R3-PUB", "--attempt-id", "A1",
                "--step-id", "publish", "--action-kind", "write", "--action", "publish",
                "--write-group", "publish", "--object-id", "221313"]
        publish = base + ["--event-id", "EV-PUB-1"]
        first = self._cli("before", *publish)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        d1 = json.loads(first.stdout)
        self.assertTrue(d1["allowed"])
        self.assertFalse(d1["duplicate"])
        # 跨进程重复同一 event_id：必须阻断，不得再次派发
        second = self._cli("before", *publish)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        d2 = json.loads(second.stdout)
        self.assertFalse(d2["allowed"])
        self.assertTrue(d2["duplicate"])
        self.assertEqual(d2["status"], "blocked")
        self.assertIn("duplicate_event_id", d2["reason_codes"])
        saved = json.loads(state.read_text(encoding="utf-8"))
        allowed_writes = [e for e in saved["events"] if e["kind"] == "before"
                          and e["action_kind"] == "write" and e["decision"] == "allowed"]
        self.assertEqual(len(allowed_writes), 1)
        # 同一 event_id 携带不同请求内容：拒绝（退出码 2），状态不变
        before_bytes = state.read_bytes()
        conflict = ["--state", str(state), "--round-id", ROUND, "--target", TARGET,
                    "--browser-channel", "ctx-A", "--case-id", "R3-PUB", "--attempt-id", "A1",
                    "--step-id", "publish-2", "--action-kind", "write", "--action", "publish",
                    "--write-group", "publish", "--object-id", "221313", "--event-id", "EV-PUB-1"]
        p_conflict = self._cli("before", *conflict)
        self.assertEqual(p_conflict.returncode, 2, p_conflict.stdout + p_conflict.stderr)
        self.assertEqual(json.loads(p_conflict.stdout)["error"], "event_id_conflict")
        self.assertEqual(state.read_bytes(), before_bytes)
        # 通道冻结后复用旧的 allowed event_id 也不能绕过
        for i in range(2):
            dec = self._cli("before", "--state", str(state), "--round-id", ROUND,
                            "--target", TARGET, "--browser-channel", "ctx-A",
                            "--case-id", "R3-AUX", "--attempt-id", "A1",
                            "--step-id", f"ro-{i}", "--action-kind", "readonly",
                            "--action", f"snap-{i}", "--now-ms", str(1000 + i))
            self.assertEqual(dec.returncode, 0, dec.stdout + dec.stderr)
            self.assertTrue(json.loads(dec.stdout)["allowed"])
            rec = self._cli("record", "--state", str(state), "--round-id", ROUND,
                            "--target", TARGET, "--browser-channel", "ctx-A",
                            "--case-id", "R3-AUX", "--attempt-id", "A1",
                            "--step-id", f"ro-{i}", "--outcome", "timeout",
                            "--now-ms", str(1100 + i))
            self.assertEqual(rec.returncode, 0, rec.stdout + rec.stderr)
        replay = self._cli("before", *publish)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        d_replay = json.loads(replay.stdout)
        self.assertFalse(d_replay["allowed"])
        self.assertTrue(d_replay["duplicate"])
        self.assertEqual(d_replay["status"], "blocked")
        self.assertIn("duplicate_event_id", d_replay["reason_codes"])
        self.assertIn("channel_frozen", d_replay["reason_codes"])
        saved2 = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(len([e for e in saved2["events"] if e["kind"] == "before"
                              and e["action_kind"] == "write" and e["decision"] == "allowed"]), 1)
        self.assertFalse(any(e.get("event_id") == "EV-PUB-1" and e.get("decision") == "allowed"
                             and e.get("seq") != 1 for e in saved2["events"]))

    def test_t04_write_before_crash_unknown_and_binding_corrupt_reject(self):
        dec = self._before("publish", action_kind="write", action="publish",
                           object_id="221313", write_group="publish")
        self.assertTrue(dec["allowed"])
        # 写前落盘后进程崩溃（无 record）：restart resume 报未知，写入被阻断
        view = guard.resume(self.state, round_id=ROUND, target=TARGET)
        self.assertEqual(view["unknowns"][0]["state"], "intent_recorded_unknown")
        self.assertEqual(view["next_actions"][0]["kind"], "readonly_readback")
        again = self._before("publish2", action_kind="write", action="publish",
                             object_id="221313", write_group="publish")
        self.assertEqual(again["reason_codes"], ["write_unknown_readback_required"])
        # 旧轮次错绑
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "execution_guard.py"), "resume",
             "--state", str(self.state), "--round-id", "OLD-ROUND", "--target", TARGET],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stdout)["error"], "binding_mismatch")
        # 损坏状态拒绝写入且不自动重置
        before_bytes = self.state.read_bytes()
        self.state.write_text("{broken json", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "execution_guard.py"), "before",
             "--state", str(self.state), "--round-id", ROUND, "--target", TARGET,
             "--browser-channel", "ctx-A", "--case-id", "TC-01", "--attempt-id", "A1",
             "--step-id", "x", "--action-kind", "readonly", "--action", "snapshot"],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stdout)["error"], "state_corrupt")
        self.assertEqual(self.state.read_text(encoding="utf-8"), "{broken json")
        self.assertNotEqual(before_bytes, b"")

    def test_t04_fake_sensitive_values_rejected_and_not_persisted(self):
        secret_url = "https://example.invalid/app?token=FAKE_SECRET_123"
        with self.assertRaises(guard.GuardError) as err:
            self._before("s1", evidence=[secret_url])
        self.assertEqual(err.exception.code, "sensitive_value_rejected")
        with self.assertRaises(guard.GuardError) as err2:
            guard.before(self.state, round_id=ROUND,
                         target="https://user:FAKEPASS@example.invalid/app",
                         browser_channel="ctx-A", case_id="TC-01", attempt_id="A1",
                         step_id="s1", action_kind="readonly", action="snapshot")
        self.assertEqual(err2.exception.code, "sensitive_value_rejected")
        with self.assertRaises(guard.GuardError) as err3:
            self._before("s1", action="login password=FAKEPASS")
        self.assertEqual(err3.exception.code, "sensitive_value_rejected")
        # 允许正常步骤后，带 Cookie/令牌/原始响应/查询参数地址的 record 被拒且不落盘
        self.assertTrue(self._before("ok1")["allowed"])
        for bad in ("Cookie: SID=FAKE-COOKIE", "token=FAKE-TOKEN", "raw_response: {...}",
                    "https://example.invalid/x?sid=FAKE-QUERY"):
            with self.assertRaises(guard.GuardError):
                guard.record(self.state, round_id=ROUND, target=TARGET, browser_channel="ctx-A",
                             case_id="TC-01", attempt_id="A1", step_id="ok1",
                             outcome="ok", evidence=[bad], now_ms=2000)
        text = self.state.read_text(encoding="utf-8")
        for fake in ("FAKE_SECRET", "FAKEPASS", "FAKE-COOKIE", "FAKE-TOKEN", "FAKE-QUERY"):
            self.assertNotIn(fake, text)
        # 交接白名单兜底：即便视图混入敏感引用也不会输出
        crafted = {"role_code": "editor", "login_status": "logged_in",
                   "last_confirmed_step": "s1", "last_evidence":
                   ["ok.png", "https://x.invalid/a?token=LEAK", "Cookie: SID=LEAK"],
                   "next_actions": [], "last_object_id": "221313"}
        handoff = guard.handoff_view(crafted)
        dumped = json.dumps(handoff, ensure_ascii=False)
        self.assertNotIn("LEAK", dumped)
        self.assertEqual(handoff["evidence_refs"], ["ok.png"])
        self.assertEqual(set(handoff), {"role_code", "login_status", "recovery_entry",
                                        "object_id", "last_confirmed_step",
                                        "pending_actions", "next_step", "evidence_refs"})

    def test_t04_stepwise_executor_real_dispatch_hook(self):
        import task_pool as tp
        evidence = self.dir / "e.txt"
        evidence.write_text("ok", encoding="utf-8")
        def task(ident, **extra):
            row = {"id": ident, "title": f"快照 {ident}", "object": "OBJ-1",
                   "disposition": "ready", "requires_write": False,
                   "authorization": {"decision": "allowed", "tier": "readonly"},
                   "gate": {"passed": True}, "precondition": {"satisfied": True},
                   "page_known": True, "side_effect_pending": False,
                   "risk": "low", "priority": "normal"}
            row.update(extra)
            return row
        cfg = {"state_path": str(self.state), "round_id": ROUND, "target": TARGET,
               "browser_channel": "ctx-A", "role_code": "editor", "login_status": "logged_in"}
        ex = tp.StepwiseExecutor([task("T1"), task("T2"), task("T3")], None, 5, guard=cfg)
        step1 = ex.next_step()
        self.assertEqual(step1["status"], "ready")
        self.assertTrue(step1["guard"]["allowed"])
        rec1 = ex.record("T1", {"status": "PASS", "actual": "ok", "evidence": [str(evidence)], "timeout": True})
        self.assertEqual(rec1["guard"]["channel"]["status"], "degraded")
        step2 = ex.next_step()
        self.assertEqual(step2["status"], "ready")
        self.assertTrue(step2["guard"]["bounded_retry"])
        rec2 = ex.record("T2", {"status": "PASS", "actual": "ok", "evidence": [str(evidence)], "timeout": True})
        self.assertEqual(rec2["guard"]["channel"]["status"], "frozen")
        step3 = ex.next_step()
        self.assertEqual(step3["status"], "halted")
        self.assertEqual(step3["halt"]["code"], "guard_blocked")
        self.assertEqual(step3["halt"]["at"], "before_execution")
        # 跨进程 snapshot：guard 配置与 pending 被持久化
        ex2 = tp.StepwiseExecutor.from_state(ex.to_state())
        self.assertEqual(ex2.halt["code"], "guard_blocked")
        # 导航脏状态经 StepwiseExecutor 同样被阻断
        ex_nav = tp.StepwiseExecutor(
            [task("N1", guard={"action_kind": "navigation", "page_state": "dirty", "action": "返回列表"})],
            None, 5, guard=cfg)
        nav_res = ex_nav.next_step()
        self.assertEqual(nav_res["status"], "halted")
        self.assertEqual(nav_res["halt"]["code"], "guard_blocked")

    def test_t04_ledger_resume_view_priority_and_corrupt(self):
        import execution_ledger as el
        workspace = self.dir / "run"
        design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
        context = {"target_url": "https://example.invalid/test", "environment": "test",
                   "application_version": "build-1", "feature_flags": {"rename": True},
                   "role_scope": ["editor"], "dependency_mode": "sandbox"}
        el.initialize(workspace, design, context, "ROUND-1", [])
        state = workspace / "execution-guard.json"
        dec = guard.before(state, round_id="ROUND-1", target="https://example.invalid/test",
                           browser_channel="ctx-A", case_id="TC-NAME-001", attempt_id="A1",
                           step_id="publish", action_kind="write", action="publish",
                           object_id="221313", write_group="publish")
        self.assertTrue(dec["allowed"])
        guard.record(state, round_id="ROUND-1", target="https://example.invalid/test",
                     browser_channel="ctx-A", case_id="TC-NAME-001", attempt_id="A1",
                     step_id="publish", outcome="empty", now_ms=1500)
        view = el.resume_view(workspace, design, context)
        self.assertTrue(view["ok"])
        self.assertEqual(view["execution_guard"]["state"], "present")
        guard_actions = [a for a in view["next_actions"] if a.get("source") == "execution_guard"]
        self.assertEqual(guard_actions[0]["kind"], "readonly_readback")
        self.assertEqual(view["counts"], el.summarize(workspace, design, context)["counts"])
        self.assertEqual(view["verdict_ceiling"], el.summarize(workspace, design, context)["verdict_ceiling"])
        # 台账终态优先：已 PASS 的用例不因守卫未知写被改成别的状态或新增执行
        evidence = self.dir / "obs.txt"
        evidence.write_text("ok", encoding="utf-8")
        el.begin(workspace, design, context, "ATT-1", "TC-NAME-001", "rename")
        el.finish(workspace, design, context, "ATT-1", "PASS", "观察结果", [str(evidence)],
                  [{"check": "项目重新打开后的名称", "actual": "新名称", "matched": True}],
                  "none", [], "无")
        view2 = el.resume_view(workspace, design, context)
        self.assertIn({"case_id": "TC-NAME-001", "status": "PASS"}, view2["done"])
        self.assertFalse(any(a.get("source") == "execution_guard" and a.get("case_id") == "TC-NAME-001"
                             for a in view2["next_actions"]))
        self.assertEqual(view2["counts"]["PASS"], 1)
        # 守卫状态损坏：台账事实仍可读，但守卫不可用且暂停写入
        state.write_text("{corrupt", encoding="utf-8")
        view3 = el.resume_view(workspace, design, context)
        self.assertTrue(view3["ok"])
        self.assertFalse(view3["execution_guard"]["ok"])
        self.assertEqual(view3["execution_guard"]["error"], "state_corrupt")
        self.assertEqual(view3["counts"], view2["counts"])


class T05EnvironmentFactsAndIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = self.dir / "facts.json"
        self.evidence = self.dir / "evidence.txt"
        self.evidence.write_text("脱敏证据", encoding="utf-8")
        self.base = dict(project="wjx", environment="test", version="v1.2.3",
                         object_type="published_survey", action="delete",
                         initial_state="published", claim="published_delete_forbidden",
                         guidance="已发布原卷禁删，改用未发布副本或隔离已发布副本",
                         evidence_refs=[str(self.evidence)], now_ms=1000)

    def _tasks(self):
        return [
            {"id": "TC-DONE", "status": "PASS", "disposition": "done", "project": "wjx",
             "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "delete", "initial_state": "published"},
            {"id": "TC-DELETE", "status": "pending", "disposition": "ready", "project": "wjx",
             "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "delete", "initial_state": "published"},
            {"id": "TC-OTHER-ACTION", "status": "pending", "disposition": "ready", "project": "wjx",
             "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "publish", "initial_state": "draft"},
            {"id": "TC-OTHER-PROJECT", "status": "pending", "disposition": "ready", "project": "other",
             "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "delete", "initial_state": "published"},
        ]

    def test_t05_cross_process_demo_and_task_pool_precheck_pause_relevant_only(self):
        res = ef.run_demo(self.dir / "demo")
        self.assertTrue(res["ok"])
        self.assertEqual([t["task_id"] for t in res["query"]["affected_tasks"]], ["TC-DELETE-PUBLISHED"])
        self.assertEqual(res["query"]["executed_task_ids"], ["TC-DONE"])
        self.assertNotIn("TC-OTHER-PROJECT", [t["task_id"] for t in res["query"]["affected_tasks"]])
        # 真实 task_pool 预检接线
        ef.register_fact(self.store, **self.base)
        import task_pool as tp
        formal = {"testcases": [
            {"id": "TC-DELETE", "title": "删除已发布问卷", "object": "published_survey",
             "action": "delete", "requires_write": True, "recoverable": True,
             "environment": "test", "role": "editor", "side_effect_pending": False,
             "project": "wjx", "application_version": "v1.2.3",
             "object_type": "published_survey", "initial_state": "published"},
            {"id": "TC-OTHER-PROJECT", "title": "跨项目删除", "object": "published_survey",
             "action": "delete", "requires_write": True, "recoverable": True,
             "environment": "test", "role": "editor", "side_effect_pending": False,
             "project": "other", "application_version": "v1.2.3",
             "object_type": "published_survey", "initial_state": "published"},
        ]}
        auth = {"environment": "test", "role": "editor", "writes_allowed": True,
                "writes": [{"object": "published_survey", "action": "delete",
                            "recoverable": True, "recovery": "restore snapshot"}]}
        pool = tp.build_task_pool(formal, {}, [], auth, environment_facts=str(self.store),
                                  now_ms=2000)
        by_id = {t["id"]: t for t in pool["tasks"]}
        self.assertEqual(by_id["TC-DELETE"]["disposition"], "blocked")
        self.assertTrue(by_id["TC-DELETE"]["isolation_required"])
        self.assertTrue(by_id["TC-DELETE"]["isolation_pending"])
        self.assertIn("TC-DELETE", pool["environment_facts"]["paused_task_ids"])
        self.assertEqual(by_id["TC-OTHER-PROJECT"]["disposition"], "ready")
        self.assertNotIn("TC-OTHER-PROJECT", pool["environment_facts"]["paused_task_ids"])
        # 仅命中相关剩余用例；已完成不动
        tasks = self._tasks()
        ann = ef.annotate_tasks(tasks, str(self.store), now_ms=2000)
        self.assertEqual(ann["paused_task_ids"], ["TC-DELETE"])
        self.assertEqual(tasks[0]["status"], "PASS")
        self.assertEqual(tasks[0]["disposition"], "done")
        self.assertNotIn("fact_hints", tasks[2])
        self.assertNotIn("fact_hints", tasks[3])

    def test_t05_expired_conflict_missing_evidence_candidate_not_adopted(self):
        # 过期
        ef.register_fact(self.store, **{**self.base, "fact_id": "F-EXPIRED",
                                        "expires_at_ms": 1500})
        q = ef.query_facts(self.store, tasks=self._tasks(), now_ms=2000)
        self.assertEqual(q["affected_tasks"], [])
        self.assertTrue(any(s["fact_id"] == "F-EXPIRED" and s["reason"] == "expired"
                            for s in q["skipped"]))
        # 冲突（同键不同 claim，均 confirmed 且证据齐全）
        ef.register_fact(self.store, **{**self.base, "fact_id": "F-CONFLICT-A", "action": "reorder",
                                        "claim": "claim-a", "expires_at_ms": None})
        ef.register_fact(self.store, **{**self.base, "fact_id": "F-CONFLICT-B", "action": "reorder",
                                        "claim": "claim-b", "expires_at_ms": None})
        tasks = [{"id": "TC-REORDER", "project": "wjx", "environment": "test",
                  "application_version": "v1.2.3", "object_type": "published_survey",
                  "action": "reorder", "initial_state": "published"}]
        q2 = ef.query_facts(self.store, tasks=tasks, now_ms=2000)
        self.assertEqual(q2["affected_tasks"], [])
        self.assertTrue(any(s["reason"] == "conflict" for s in q2["skipped"]))
        # 缺证据
        ef.register_fact(self.store, **{**self.base, "fact_id": "F-NO-EVIDENCE",
                                        "action": "publish", "evidence_refs": [],
                                        "expires_at_ms": None})
        tasks2 = [{"id": "TC-PUBLISH", "project": "wjx", "environment": "test",
                   "application_version": "v1.2.3", "object_type": "published_survey",
                   "action": "publish", "initial_state": "published"}]
        q3 = ef.query_facts(self.store, tasks=tasks2, now_ms=2000)
        self.assertEqual(q3["affected_tasks"], [])
        self.assertTrue(any(s["fact_id"] == "F-NO-EVIDENCE" and s["reason"] == "missing_evidence"
                            for s in q3["skipped"]))
        # 未确认候选
        ef.register_fact(self.store, **{**self.base, "fact_id": "F-CANDIDATE",
                                        "action": "export", "confirmation_status": "candidate",
                                        "expires_at_ms": None})
        tasks3 = [{"id": "TC-EXPORT", "project": "wjx", "environment": "test",
                   "application_version": "v1.2.3", "object_type": "published_survey",
                   "action": "export", "initial_state": "published"}]
        q4 = ef.query_facts(self.store, tasks=tasks3, now_ms=2000)
        self.assertEqual(q4["affected_tasks"], [])
        self.assertTrue(any(s["reason"] == "unconfirmed" for s in q4["skipped"]))
        # 版本/环境不匹配不命中
        self.assertEqual(ef.query_facts(self.store, project="wjx", environment="prod",
                                        version="v1.2.3", object_type="published_survey",
                                        action="delete", initial_state="published",
                                        now_ms=2000)["adopted"], [])

    def test_t05_isolation_assessment_exception_conflict_scope_change(self):
        published_original = {
            "action": "delete",
            "object": {"id": "221313", "state": "published", "is_original": True,
                       "published": True, "has_responses": True},
            "authorization": {"decision": "allowed"},
            "cleanup": {"method": "restore snapshot"},
        }
        r = ef.assess_isolation(published_original)
        self.assertEqual(r["decision"], "paused")
        self.assertFalse(r["auto_execute"])
        self.assertTrue(r["isolation_required"])
        self.assertEqual(r["guardrails"], {"auto_copy": False, "auto_publish": False,
                                           "modify_original": False, "modify_history_results": False})
        exception = {
            "action": "delete",
            "object": {"id": "COPY-221313", "state": "published", "is_original": False,
                       "is_copy": True, "isolated": True, "copy_of": "221313"},
            "authorization": {"decision": "allowed"},
            "cleanup": {"method": "删除隔离副本并核对原卷未变"},
        }
        r2 = ef.assess_isolation(exception)
        self.assertEqual(r2["decision"], "allowed_isolated_published_exception")
        self.assertTrue(r2["auto_execute"])
        conflict = {
            "action": "delete",
            "object": {"id": "COPY-X", "state": "published", "is_original": True,
                       "is_copy": True, "isolated": True},
            "authorization": {"decision": "allowed"},
            "cleanup": {"method": "x"},
        }
        r3 = ef.assess_isolation(conflict)
        self.assertEqual(r3["decision"], "paused_conflict")
        self.assertFalse(r3["auto_execute"])
        self.assertTrue(r3["conflicts"])
        escalate = dict(exception, requires_new_write=True)
        r4 = ef.assess_isolation(escalate)
        self.assertEqual(r4["decision"], "scope_change_required")
        self.assertEqual(r4["route"], "phase_gate.request_amendment(scope_change)")
        self.assertFalse(r4["auto_execute"])
        draft_original = {
            "action": "delete",
            "object": {"id": "DRAFT-1", "state": "draft", "is_original": True},
            "authorization": {"decision": "allowed"},
            "cleanup": {"method": "restore"},
        }
        r5 = ef.assess_isolation(draft_original)
        self.assertEqual(r5["decision"], "paused")  # 普通删除优先未发布副本，不自动复制
        self.assertIn("auto_copy", r5["forbidden_actions"])
        draft_copy = {
            "action": "delete",
            "object": {"id": "COPY-DRAFT-1", "state": "draft", "is_original": False,
                       "is_copy": True, "isolated": True},
            "authorization": {"decision": "allowed"},
            "cleanup": {"method": "删除副本"},
        }
        self.assertEqual(ef.assess_isolation(draft_copy)["decision"], "allowed_unpublished_copy")

    def test_t05_relation_candidate_reuses_business_knowledge(self):
        res = ef.register_fact(self.store, **self.base)
        self.assertTrue(res["candidates"])
        self.assertEqual(res["candidates"][0]["sources"], ["product_knowledge"])


class T06MetricsFixedClockTests(unittest.TestCase):
    def test_t06_metrics_union_cumulative_unknown_cross_night_dedupe(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name) / "execution-guard.json"
        base = dict(round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                    case_id="TC-M", attempt_id="A1")

        def before(step, now):
            return guard.before(state, step_id=step, action_kind="readonly", action="snapshot",
                                now_ms=now, **base)

        self.assertTrue(before("s1", 0)["allowed"])
        guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                     case_id="TC-M", attempt_id="A1", step_id="s1", outcome="ok",
                     wait_start_ms=0, wait_end_ms=5000, event_id="REC-W1", now_ms=6000)
        self.assertTrue(before("s2", 6500)["allowed"])
        r2 = guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                           case_id="TC-M", attempt_id="A1", step_id="s2", outcome="ok",
                           wait_start_ms=3000, wait_end_ms=8000, event_id="REC-W2", now_ms=9000)
        self.assertFalse(r2["duplicate"])
        dup = guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                            case_id="TC-M", attempt_id="A1", step_id="s2", outcome="ok",
                            wait_start_ms=3000, wait_end_ms=8000, event_id="REC-W2", now_ms=9100)
        self.assertTrue(dup["duplicate"])
        self.assertTrue(before("s3", 9500)["allowed"])
        guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                     case_id="TC-M", attempt_id="A1", step_id="s3", outcome="timeout",
                     event_id="REC-UNKNOWN", now_ms=10000)
        self.assertTrue(before("s4", 10500)["allowed"])
        guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                     case_id="TC-M", attempt_id="A1", step_id="s4", outcome="ok",
                     wait_start_ms=0, wait_end_ms=1000, cross_night=True,
                     event_id="REC-NIGHT", now_ms=11000)
        guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                     outcome="ok", record_kind="knowledge_hit", knowledge_id="KB-REL-01",
                     now_ms=12000)
        guard.record(state, round_id="ROUND-M", target=TARGET, browser_channel="ctx-A",
                     case_id="TC-M", step_id="s1", outcome="ok", record_kind="rework",
                     now_ms=12500)
        summary = guard.summarize(state)
        row = summary["rounds"]["ROUND-M"]
        waits = row["waits"]
        self.assertEqual(waits["cumulative_ms"], 10000)
        self.assertEqual(waits["union_ms"], 8000)
        self.assertEqual(waits["merged_intervals"], [{"start_ms": 0, "end_ms": 8000}])
        self.assertEqual(waits["unknown_time_count"], 1)
        self.assertEqual(waits["unknown_time_event_ids"], ["REC-UNKNOWN"])
        self.assertEqual(waits["cross_night_count"], 1)
        self.assertEqual(waits["cross_night_interruptions"][0]["event_id"], "REC-NIGHT")
        self.assertEqual(row["knowledge_hits"]["count"], 1)
        self.assertEqual(row["knowledge_hits"]["knowledge_ids"], ["KB-REL-01"])
        self.assertEqual(row["pre_rework"]["count"], 1)
        self.assertEqual(row["calls"]["dispatched"], 4)
        # 唯一事件：s1..s4 before + 5 条唯一 record（REC-W2 重复不计）+ knowledge + rework
        # record 事件：REC-W1, REC-W2, REC-UNKNOWN, REC-NIGHT, KB, rework = 6；before 4 => 10
        self.assertEqual(row["unique_event_count"], 10)


class T07HostEntryAndRegressionTests(unittest.TestCase):
    def test_t07_agent_main_entry_has_copyable_commands_and_return_handling(self):
        text = (ROOT / "agents" / "web-acceptance-assurance.md").read_text(encoding="utf-8")
        for needle in ("execution_guard.py before", "execution_guard.py record --state",
                       "execution_guard.py resume", "execution_guard.py summary",
                       "allowed=false", "退出码 2", "task_pool.py stepwise init",
                       "--guard-state", "environment_facts.py register",
                       "environment_facts.py isolation-check", "--page-state",
                       "pending_verification", "confirmed_effect"):
            self.assertIn(needle, text)
        for ref in ("browser-connection.md", "exploration-runtime.md", "execution-management.md"):
            doc = (ROOT / "references" / ref).read_text(encoding="utf-8")
            self.assertIn("execution_guard.py", doc)
        self.assertIn("isolation-check",
                      (ROOT / "references" / "execution-management.md").read_text(encoding="utf-8"))

    def test_t07_stepwise_cli_guard_args_wired_and_phase_gate_old_format_preserved(self):
        import phase_gate as pg
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        handoff = {
            "schema": "phase-handoff/1", "auth_policy": pg.HANDOFF_AUTH_POLICY,
            "task": "DEMO", "workspace": str(d), "from_phase": "plan",
            "from_session": "S1", "next_phase": None, "next_phase_label": None,
            "token": "ABCD1234", "confirm_text": None, "next_routing": None,
            "artifacts": [], "extra_artifacts": [], "pending_inputs": [],
            "note": None, "created_at": "2026-12-31T00:00:00Z", "resume_command": None,
            "runtime_diagnostics": {},
        }
        md_old = pg._render_handoff_md(handoff)
        self.assertNotIn("执行期交接摘要", md_old)
        with_guard = dict(handoff)
        with_guard["intra_phase_handoff"] = {
            "role_code": "editor", "login_status": "logged_in",
            "recovery_entry": "ENTRY-READBACK-221313", "object_id": "221313",
            "last_confirmed_step": "save-copy", "pending_actions": ["readonly_readback:221313"],
            "next_step": "只读读回发布状态", "evidence_refs": ["evidence/a.png"],
        }
        md_new = pg._render_handoff_md(with_guard)
        self.assertIn("执行期交接摘要（脱敏白名单）", md_new)
        self.assertIn("ENTRY-READBACK-221313", md_new)
        self.assertNotIn("cookie", md_new.lower())
        # stepwise CLI --guard-state 初始化并持久化 guard 配置
        state_file = d / "stepwise.json"
        gstate = d / "execution-guard.json"
        tasks = [{"id": "S1", "title": "只读快照", "object": "OBJ-1", "disposition": "ready",
                  "requires_write": False,
                  "authorization": {"decision": "allowed", "tier": "readonly"},
                  "gate": {"passed": True}, "precondition": {"satisfied": True},
                  "page_known": True, "side_effect_pending": False,
                  "risk": "low", "priority": "normal"}]
        tasks_file = d / "tasks.json"
        tasks_file.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "task_pool.py"), "stepwise", "init",
             "--tasks", str(tasks_file), "--state", str(state_file),
             "--guard-state", str(gstate), "--round-id", "ROUND-CLI",
             "--target", TARGET, "--browser-channel", "ctx-A",
             "--role-code", "editor", "--login-status", "logged_in"],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        persisted = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(persisted["guard"]["state_path"], str(gstate))
        proc2 = subprocess.run(
            [sys.executable, str(SCRIPTS / "task_pool.py"), "stepwise", "next",
             "--state", str(state_file)],
            capture_output=True, text=True, encoding="utf-8", env=_utf8_child_env())
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        nxt = json.loads(proc2.stdout)
        self.assertEqual(nxt["status"], "ready")
        self.assertTrue(nxt["guard"]["allowed"])
        self.assertTrue(gstate.exists())
        seed = json.loads(gstate.read_text(encoding="utf-8"))
        self.assertEqual(seed["round_id"], "ROUND-CLI")
        self.assertEqual(seed["target"], TARGET)

    def test_t07_help_lists_all_subcommands(self):
        for script, cmds in (("execution_guard.py", ("before", "record", "resume", "summary")),
                             ("environment_facts.py", ("register", "query", "isolation-check", "demo"))):
            proc = subprocess.run([sys.executable, str(SCRIPTS / script), "--help"],
                                  capture_output=True, text=True, encoding="utf-8",
                                  env=_utf8_child_env())
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for cmd in cmds:
                self.assertIn(cmd, proc.stdout)


if __name__ == "__main__":
    unittest.main()
