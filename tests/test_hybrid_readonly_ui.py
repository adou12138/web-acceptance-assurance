"""LH-HYBRID-01 S3：首个可复用、参数化的只读 UI 工作流。

真实浏览器（既有 Playwright + 本地隔离 HTTP fixture）覆盖：
- 同名不同编号：唯一编号定位，不按名称猜；
- 缺失对象、缺失目标字段、重复目标字段、重复编号；
- 静默改绑：详情页对象编号与请求不一致时保留现场并转 AI；
- 外站链接不点击、被 origin 策略阻断；503 详情不重试；
- 逐步调用 execution_guard.before/record，阻断时零派发；动作未知/timeout 不重试；
- 脱敏结构化轨迹、S2 证据窗口（原件指纹/UTF-8 字节/行范围）与 S1 三阶段成本数据；
- 程序成功不等于 PASS；CLI 实际入口可用；拒绝资产里的 URL/代码/通用选择器。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "hybrid_ui_site"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(FIXTURE_DIR))

import execution_guard as guard  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402
import run_cost as rc  # noqa: E402
from server import HybridFixtureServer  # noqa: E402

SCRIPT = SCRIPTS / "readonly_ui_workflow.py"


def _child_env():
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


class _TempRunBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-ui-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def out_dir(self, name):
        return self.root / name


class RealBrowserWorkflowTests(_TempRunBase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = HybridFixtureServer()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def setUp(self):
        super().setUp()
        self.fixture.reset_requests()

    def _run(self, questionnaire_id, *, run_id="RUN-UI", round_id="ROUND-UI", **kwargs):
        out = kwargs.pop("out_dir", self.out_dir(run_id.lower()))
        return rw.run_workflow(
            base_url=self.fixture.base_url,
            questionnaire_id=questionnaire_id,
            target_label=kwargs.pop("target_label", "关联目标"),
            run_id=run_id,
            round_id=round_id,
            out_dir=out,
            **kwargs,
        ), out

    def _assert_evidence_and_cost(self, trace, out, expected_steps):
        cost_records = []
        returned_bytes = 0
        for step in trace["steps"]:
            if "evidence" not in step:
                continue
            ev = step["evidence"]
            snapshot_path = out / ev["snapshot_ref"]
            self.assertTrue(snapshot_path.is_file(), f"证据快照不存在：{ev['snapshot_ref']}")
            raw = snapshot_path.read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), ev["snapshot_sha256"])
            self.assertEqual(len(raw), ev["input_bytes"])
            window_path = out / ev["window_ref"]
            window = json.loads(window_path.read_text(encoding="utf-8"))
            self.assertEqual(window["schema"], "evidence-window/1")
            self.assertEqual(window["snapshot"]["sha256"], ev["snapshot_sha256"])
            self.assertEqual(window["output_bytes"], ev["output_bytes"])
            returned_bytes += ev["output_bytes"]
            self.assertEqual(ev["coverage"], window["coverage"]["status"])
            self.assertTrue(ev["line_range"] is None or len(ev["line_range"]) == 2)
            cost_records.append(step)

        records_path = out / trace["artifacts"]["cost_records_ref"]
        self.assertTrue(records_path.is_file())
        rows = _read_jsonl(records_path)
        self.assertEqual(len(rows), len(cost_records))
        self.assertEqual(len(rows), expected_steps)
        phase_report = json.loads((out / trace["artifacts"]["cost_phase_summary_ref"]).read_text(encoding="utf-8"))
        self.assertEqual(phase_report["schema"], "run-cost-phase/1")
        self.assertEqual(phase_report["phases"]["execute"]["records"], expected_steps)
        self.assertEqual(phase_report["phases"]["execute"]["tokens"]["measurement_kind"], "unavailable")
        run_summary = json.loads((out / trace["artifacts"]["cost_summary_ref"]).read_text(encoding="utf-8"))
        run_data = run_summary["runs"][trace["run_id"]]
        self.assertEqual(run_data["counters"]["tool_calls"], expected_steps)
        self.assertEqual(run_data["counters"]["returned_bytes"], returned_bytes)
        self.assertEqual(run_data["tokens"]["measurement_kind"], "unavailable")
        self.assertEqual(trace["cost"]["records"], expected_steps)
        self.assertEqual(trace["cost"]["phase_summary"]["phases"]["execute"]["records"], expected_steps)
        return rows

    def test_cli_entry_unique_id_same_name_and_s1_s2_artifacts(self):
        out = self.out_dir("cli-ok")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "run",
             "--base-url", self.fixture.base_url,
             "--questionnaire-id", "Q-1002",
             "--target-label", "关联目标",
             "--run-id", "RUN-CLI",
             "--round-id", "ROUND-CLI",
             "--out-dir", str(out)],
            capture_output=True, text=True, encoding="utf-8",
            timeout=90, cwd=str(ROOT), env=_child_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        trace = json.loads(proc.stdout)
        saved = json.loads((out / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace, saved)
        self.assertEqual(trace["schema"], "hybrid-readonly-trace/1")
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(trace["workflow"]["id"], "questionnaire_target_lookup")
        self.assertEqual(trace["result"]["questionnaire_id"], "Q-1002")
        self.assertEqual(trace["result"]["linked_target"], "项目乙")
        self.assertEqual([s["step_id"] for s in trace["steps"]],
                         ["01-open-list", "02-locate-object", "03-open-detail", "04-read-linked-target"])
        self.assertTrue(all(s["status"] == "ok" for s in trace["steps"]))
        self.assertEqual([s["action"] for s in trace["steps"]], list(rw.ALLOWED_ACTIONS))

        # 唯一编号定位，不按同名文本选第一条；只打开 Q-1002 详情。
        self.assertEqual(trace["steps"][1]["actual"]["selected_id"], "Q-1002")
        self.assertEqual(trace["steps"][1]["actual"]["same_name_other_ids"], ["Q-1001"])
        self.assertEqual(self.fixture.detail_requests(), ["/questionnaires/Q-1002"])

        # 程序成功不是业务 PASS。
        self.assertFalse(trace["adjudication"]["performed"])
        self.assertIsNone(trace["adjudication"]["business_verdict"])
        serialized = json.dumps(trace, ensure_ascii=False)
        self.assertNotIn("PASS", serialized)
        self.assertNotIn("http://", serialized)
        self.assertNotIn("https://", serialized)
        self.assertNotIn(str(self.root), serialized)
        self.assertFalse(trace["sanitization"]["raw_html_persisted"])
        self.assertFalse(trace["sanitization"]["cookies_persisted"])
        self.assertFalse(trace["sanitization"]["screenshots_persisted"])
        self.assertEqual(trace["network_policy"]["off_origin_attempts_blocked"], 0)
        self.assertFalse(trace["network_policy"]["persistent_profile"])

        rows = self._assert_evidence_and_cost(trace, out, expected_steps=4)
        self.assertTrue(all(row["measurement_source"] == "evidence_window" for row in rows))
        self.assertTrue(all(row["phase"] == "execute" for row in rows))

        # execution_guard 逐步 before/record，证据引用存在且不含主机/路径。
        state = json.loads((out / "execution-guard.json").read_text(encoding="utf-8"))
        self.assertEqual(state["schema"], "execution-guard/1")
        befores = [e for e in state["events"] if e["kind"] == "before"]
        records = [e for e in state["events"] if e["kind"] == "record"]
        self.assertEqual(len(befores), 4)
        self.assertEqual(len(records), 4)
        self.assertTrue(all(e["decision"] == "allowed" for e in befores))
        self.assertTrue({e["action_kind"] for e in befores} <= {"readonly", "navigation"})
        self.assertEqual([e["step_id"] for e in befores],
                         [s["step_id"] for s in trace["steps"]])
        for rec in records:
            self.assertTrue(rec["evidence"])
            self.assertTrue((out / rec["evidence"][0]).is_file())
        summary = guard.summarize([out / "execution-guard.json"])
        round_summary = summary["rounds"]["ROUND-CLI"]
        self.assertEqual(round_summary["calls"], {"before_total": 4, "dispatched": 4, "blocked": 0})

    def test_missing_object_handoff_zero_detail_dispatch_and_scene_preserved(self):
        trace, out = self._run("Q-404", run_id="RUN-MISSING", round_id="ROUND-MISSING")
        self.assertEqual(trace["status"], "handoff")
        self.assertIn("object_missing", trace["handoff"]["reason_codes"])
        self.assertEqual(trace["stopped_at"], "02-locate-object")
        self.assertEqual([s["step_id"] for s in trace["steps"]],
                         ["01-open-list", "02-locate-object"])
        last = trace["steps"][-1]
        self.assertEqual(last["status"], "handoff")
        self.assertEqual(last["guard"]["outcome"], "empty")
        self.assertEqual(last["actual"]["match_count"], 0)
        self.assertEqual(self.fixture.detail_requests(), [])
        scene = (out / last["evidence"]["snapshot_ref"]).read_text(encoding="utf-8")
        self.assertIn("page=questionnaire_list", scene)
        self.assertIn("row=Q-1002", scene)
        self.assertIsNone(trace["result"]["linked_target"])
        self._assert_evidence_and_cost(trace, out, expected_steps=2)

    def test_silent_rebind_detected_after_single_click_no_retry(self):
        trace, out = self._run("Q-2001", run_id="RUN-REBIND", round_id="ROUND-REBIND")
        self.assertEqual(trace["status"], "handoff")
        self.assertIn("object_rebind_detected", trace["handoff"]["reason_codes"])
        self.assertEqual(trace["stopped_at"], "03-open-detail")
        self.assertEqual([s["step_id"] for s in trace["steps"]],
                         ["01-open-list", "02-locate-object", "03-open-detail"])
        last = trace["steps"][-1]
        self.assertEqual(last["guard"]["outcome"], "error")
        self.assertEqual(last["actual"]["requested_object_id"], "Q-2001")
        self.assertEqual(last["actual"]["object_id"], "Q-2002")
        self.assertEqual(self.fixture.detail_requests(), ["/questionnaires/Q-2001"])
        scene = (out / last["evidence"]["snapshot_ref"]).read_text(encoding="utf-8")
        self.assertIn("route=/questionnaires/Q-2001", scene)
        self.assertIn("object_id=Q-2002", scene)
        self.assertIsNone(trace["result"]["linked_target"])
        self.assertNotIn("04-read-linked-target", [s["step_id"] for s in trace["steps"]])
        self._assert_evidence_and_cost(trace, out, expected_steps=3)

    def test_missing_target_field_and_ambiguous_target_values_handoff(self):
        for qid, reason in (("Q-3001", "target_missing"), ("Q-4001", "target_ambiguous")):
            with self.subTest(qid=qid):
                self.fixture.reset_requests()
                trace, out = self._run(qid, run_id=f"RUN-{qid}", round_id=f"ROUND-{qid}")
                self.assertEqual(trace["status"], "handoff")
                self.assertIn(reason, trace["handoff"]["reason_codes"])
                self.assertEqual(trace["stopped_at"], "04-read-linked-target")
                last = trace["steps"][-1]
                if qid == "Q-3001":
                    self.assertEqual(last["actual"]["match_count"], 0)
                    self.assertEqual(last["guard"]["outcome"], "empty")
                    self.assertEqual(last["evidence"]["targets"][0]["status"], "missing")
                    self.assertEqual(last["evidence"]["output_bytes"], 0)
                else:
                    self.assertEqual(last["actual"]["match_count"], 2)
                    self.assertEqual(last["actual"]["values"], ["项目甲", "项目乙"])
                    self.assertEqual(last["guard"]["outcome"], "error")
                    self.assertEqual(last["evidence"]["targets"][0]["status"], "ambiguous")
                self.assertEqual(self.fixture.detail_requests(), [f"/questionnaires/{qid}"])
                self.assertIsNone(trace["result"]["linked_target"])
                self._assert_evidence_and_cost(trace, out, expected_steps=4)

    def test_duplicate_id_ambiguity_does_not_click(self):
        trace, out = self._run("Q-7001", run_id="RUN-DUPID", round_id="ROUND-DUPID")
        self.assertEqual(trace["status"], "handoff")
        self.assertIn("object_ambiguous", trace["handoff"]["reason_codes"])
        self.assertEqual(trace["stopped_at"], "02-locate-object")
        self.assertEqual(trace["steps"][-1]["actual"]["match_count"], 2)
        self.assertEqual(trace["steps"][-1]["guard"]["outcome"], "error")
        self.assertEqual(self.fixture.detail_requests(), [])
        self._assert_evidence_and_cost(trace, out, expected_steps=2)

    def test_external_link_rejected_before_click_and_never_requested(self):
        trace, out = self._run("Q-6001", run_id="RUN-EXTERNAL", round_id="ROUND-EXTERNAL")
        self.assertEqual(trace["status"], "handoff")
        self.assertIn("link_outside_allowlist", trace["handoff"]["reason_codes"])
        self.assertEqual(trace["stopped_at"], "02-locate-object")
        self.assertFalse(trace["steps"][-1]["actual"]["link_same_origin"])
        self.assertEqual(self.fixture.detail_requests(), [])
        self.assertEqual(trace["network_policy"]["off_origin_attempts_blocked"], 0)
        self.assertNotIn("example.invalid", json.dumps(trace, ensure_ascii=False))
        self.assertNotIn("example.invalid", self.fixture.requests)
        self._assert_evidence_and_cost(trace, out, expected_steps=2)

    def test_detail_http_503_handoff_without_retry(self):
        trace, out = self._run("Q-5001", run_id="RUN-503", round_id="ROUND-503")
        self.assertEqual(trace["status"], "handoff")
        self.assertIn("detail_http_error", trace["handoff"]["reason_codes"])
        self.assertEqual(trace["stopped_at"], "03-open-detail")
        last = trace["steps"][-1]
        self.assertEqual(last["actual"]["http_status"], 503)
        self.assertEqual(last["guard"]["outcome"], "error")
        self.assertEqual(self.fixture.detail_requests(), ["/questionnaires/Q-5001"])
        scene = (out / last["evidence"]["snapshot_ref"]).read_text(encoding="utf-8")
        self.assertIn("http_status=503", scene)
        self.assertIn("page=error", scene)
        self._assert_evidence_and_cost(trace, out, expected_steps=3)


class _ExplodingDriver:
    def __init__(self, exc):
        self.exc = exc
        self.open_calls = 0
        self.detail_calls = 0

    def open_list(self):
        self.open_calls += 1
        raise self.exc

    def snapshot(self):
        return {"route": "/questionnaires", "page_marker": None, "object_id": None,
                "list_rows": [], "detail_fields": []}

    def open_detail(self, questionnaire_id):
        self.detail_calls += 1
        raise AssertionError("动作未知后不得重试或继续派发详情")

    def close(self):
        return None


class GuardAndFailureBoundaryTests(_TempRunBase):
    def test_guard_block_dispatches_zero_actions_and_no_browser_launch(self):
        state_path = self.root / "round-guard.json"
        for i in range(2):
            dec = guard.before(
                state_path, round_id="ROUND-BLOCK", target=rw.GUARD_TARGET,
                browser_channel=rw.DEFAULT_BROWSER_CHANNEL, case_id="SEED", attempt_id="A1",
                step_id=f"seed-{i}", action_kind="readonly", action="snapshot",
                now_ms=1000 + i,
            )
            self.assertTrue(dec["allowed"])
            guard.record(
                state_path, round_id="ROUND-BLOCK", target=rw.GUARD_TARGET,
                browser_channel=rw.DEFAULT_BROWSER_CHANNEL, case_id="SEED", attempt_id="A1",
                step_id=f"seed-{i}", outcome="timeout", now_ms=1100 + i,
            )
        factory_calls = []

        def factory(_config):
            factory_calls.append(1)
            raise AssertionError("守卫阻断时不得创建浏览器驱动/派发页面动作")

        out = self.out_dir("blocked")
        trace = rw.run_workflow(
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-BLOCK", round_id="ROUND-BLOCK", out_dir=out,
            guard_state=state_path, driver_factory=factory,
        )
        self.assertEqual(factory_calls, [])
        self.assertEqual(trace["status"], "blocked")
        self.assertIn("guard_blocked", trace["handoff"]["reason_codes"])
        self.assertIn("channel_frozen", trace["handoff"]["guard_reason_codes"])
        self.assertEqual(len(trace["steps"]), 1)
        self.assertEqual(trace["steps"][0]["status"], "blocked")
        self.assertEqual(trace["steps"][0]["guard"]["decision"], "blocked")
        self.assertFalse((out / "cost-records.jsonl").exists())
        self.assertIsNone(trace["artifacts"]["cost_records_ref"])
        self.assertEqual(trace["cost"]["records"], 0)
        post = guard.resume(state_path, round_id="ROUND-BLOCK", target=rw.GUARD_TARGET)
        self.assertEqual(post["channels"][rw.DEFAULT_BROWSER_CHANNEL]["status"], "frozen")
        self.assertEqual(post["event_count"], 5)  # 4 seed + 1 blocked before，无派发 record

    def test_timeout_and_unknown_action_record_once_and_never_retry(self):
        for exc, expected_reason, expected_outcome in (
            (TimeoutError("local timeout"), "action_timeout", "timeout"),
            (RuntimeError("unexpected local failure"), "action_unknown", "unknown"),
        ):
            with self.subTest(exc=type(exc).__name__):
                driver = _ExplodingDriver(exc)
                out = self.out_dir(f"explode-{expected_outcome}")
                trace = rw.run_workflow(
                    base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                    target_label="关联目标", run_id=f"RUN-{expected_outcome}",
                    round_id=f"ROUND-{expected_outcome}", out_dir=out,
                    driver_factory=lambda _config, d=driver: d,
                )
                self.assertEqual(trace["status"], "handoff")
                self.assertIn(expected_reason, trace["handoff"]["reason_codes"])
                self.assertEqual(driver.open_calls, 1)
                self.assertEqual(driver.detail_calls, 0)
                self.assertEqual(trace["steps"][0]["guard"]["outcome"], expected_outcome)
                guard_state = json.loads((out / "execution-guard.json").read_text(encoding="utf-8"))
                records = [e for e in guard_state["events"] if e["kind"] == "record"]
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["outcome"], expected_outcome)
                self.assertEqual(len(trace["steps"]), 1)
                self.assertTrue((out / trace["steps"][0]["evidence"]["snapshot_ref"]).is_file())

    def test_input_rejects_asset_urls_code_selectors_and_unlisted_origins(self):
        bad_params = [
            {"questionnaire_id": "Q-1001", "target_label": "关联目标", "url": "https://example.com"},
            {"questionnaire_id": "Q-1001", "target_label": "关联目标", "script": "return document.cookie"},
            {"questionnaire_id": "Q-1001", "target_label": "关联目标", "selector": "#any .button"},
            {"questionnaire_id": "Q-1001", "target_label": "关联目标", "steps": [{"click": "#submit"}]},
            {"questionnaire_id": "../Q-1001", "target_label": "关联目标"},
            {"questionnaire_id": "Q-1001?x=1", "target_label": "关联目标"},
            {"questionnaire_id": "Q-1001", "target_label": "关联目标\" > <script>"},
        ]
        for params in bad_params:
            with self.subTest(params=params):
                with self.assertRaises(rw.WorkflowInputError):
                    rw.validate_parameters(params)

        normalized = rw.validate_parameters({"questionnaire_id": "Q-1001", "target_label": "关联目标"})
        self.assertEqual(normalized, {"questionnaire_id": "Q-1001", "target_label": "关联目标"})

        for bad_url in (
            "https://example.com",
            "http://127.0.0.1:8765/questionnaires",
            "http://127.0.0.1:8765/?x=1",
            "http://127.0.0.1:8765/#frag",
            "http://user:pass@127.0.0.1:8765",
            "javascript:alert(1)",
            "file:///C:/tmp/a.html",
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(rw.WorkflowInputError):
                    rw.validate_base_url(bad_url, allowed_origins=None)

        self.assertEqual(
            rw.validate_base_url("http://127.0.0.1:8765/", allowed_origins=None),
            "http://127.0.0.1:8765",
        )
        # 显式白名单扩展接口（仅做参数校验，不访问站点）
        self.assertEqual(
            rw.validate_base_url("https://qa.example", allowed_origins=["https://qa.example"]),
            "https://qa.example",
        )
        for bad_allow in (["*"], ["https://qa.example/path"], ["https://qa.example?x=1"], ["javascript:1"]):
            with self.subTest(bad_allow=bad_allow):
                with self.assertRaises(rw.WorkflowInputError):
                    rw.validate_base_url("https://qa.example", allowed_origins=bad_allow)

    def test_cli_rejects_external_url_and_generic_selector_before_creating_output(self):
        out = self.out_dir("invalid-external")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "run",
             "--base-url", "https://example.com",
             "--questionnaire-id", "Q-1001",
             "--run-id", "RUN-BAD", "--round-id", "ROUND-BAD",
             "--out-dir", str(out)],
            capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(ROOT), env=_child_env(),
        )
        self.assertEqual(proc.returncode, 2)
        error = json.loads(proc.stderr)
        self.assertIn("error", error)
        self.assertFalse(out.exists())

        proc_args = subprocess.run(
            [sys.executable, str(SCRIPT), "run",
             "--base-url", "http://127.0.0.1:8765",
             "--questionnaire-id", "Q-1001",
             "--selector", "#any-button",
             "--run-id", "RUN-BAD", "--round-id", "ROUND-BAD",
             "--out-dir", str(self.out_dir("invalid-arg"))],
            capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(ROOT), env=_child_env(),
        )
        self.assertNotEqual(proc_args.returncode, 0)
        self.assertIn("unrecognized arguments", proc_args.stderr)

        help_proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(ROOT), env=_child_env(),
        )
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("readonly_ui_workflow.py", help_proc.stdout)
        self.assertIn("run", help_proc.stdout)

    def test_output_dir_refuses_overwrite_of_existing_artifacts(self):
        out = self.out_dir("existing")
        out.mkdir()
        (out / "keep.txt").write_text("用户文件", encoding="utf-8")
        with self.assertRaises(rw.WorkflowInputError):
            rw.run_workflow(
                base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                target_label="关联目标", run_id="RUN-EXIST", round_id="ROUND-EXIST",
                out_dir=out,
            )
        self.assertEqual((out / "keep.txt").read_text(encoding="utf-8"), "用户文件")
        self.assertFalse((out / "trace.json").exists())


if __name__ == "__main__":
    unittest.main()
