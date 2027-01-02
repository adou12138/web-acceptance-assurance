"""LH-HYBRID-01 S6：S4 模板资产 + S5 显式通道 + 独立预期裁决统一入口。

覆盖：
- 规划只读匹配 verified 模板，candidate/disabled/跨绑定走探索；
- 默认通道为 local-playwright 且不探测 ego；显式 ego-browser 不可用派发前拒绝；
- auto 探测不可用派发前回退 Playwright；已派发后不换通道重试（沿用 S5 测试与报告）；
- 真实本机 ego-browser SDK 经同一入口执行 S4/S3 并清理专用 Space；
- 独立预期通过/冲突/缺失/参数错误关联/证据篡改的裁决与证据扩读字节比较；
- 本地一键演示 CLI 完整链路（两次独立采集→命中→错误关联→篡改→扩读→失效退出）。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "hybrid_ui_site"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(FIXTURE_DIR))

import ego_browser_channel as ego  # noqa: E402
import hybrid_entry as he  # noqa: E402
import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402
from server import HybridFixtureServer  # noqa: E402

SCRIPT = SCRIPTS / "hybrid_entry.py"


def _child_env():
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_cli(*args, timeout=180):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, cwd=str(ROOT), env=_child_env(),
    )


class _FakeUiDriver:
    """S3 driver 协议测试替身：返回白名单场景，不启动浏览器。"""

    def __init__(self, *, qid="Q-1002", target="项目乙", list_marker="questionnaire_list"):
        self.qid = qid
        self.target = target
        self.list_marker = list_marker
        self._in_detail = False

    def open_list(self):
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self._in_detail = True
        return 200

    def snapshot(self):
        if not self._in_detail:
            rows = []
            for rid, name in (("Q-1001", "同名问卷"), (self.qid, "同名问卷")):
                rows.append({
                    "id": rid, "name": name, "status": "已发布", "open_id": rid,
                    "link_same_origin": True, "link_path": f"/questionnaires/{rid}",
                    "link_has_query": False,
                })
            return {
                "route": "/questionnaires", "page_marker": self.list_marker,
                "object_id": None, "list_rows": rows, "detail_fields": [],
            }
        return {
            "route": f"/questionnaires/{self.qid}", "page_marker": "questionnaire_detail",
            "object_id": self.qid, "list_rows": [],
            "detail_fields": [
                {"label": "问卷名称", "value": "同名问卷"},
                {"label": "关联目标", "value": self.target},
            ],
        }

    def policy_summary(self):
        return {"off_origin_attempts_blocked": 0, "persistent_profile": False}

    def close(self):
        return None


def _fake_factory(**kwargs):
    return lambda _config: _FakeUiDriver(**kwargs)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-s6-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store.json"
        self.base = "http://127.0.0.1:9"
        self.kw = dict(project="proj-a", environment="test", version="v1", base_url=self.base,
                       questionnaire_id="Q-1002", target_label="关联目标")

    def test_plan_asset_states_are_read_only(self):
        plan = he.plan_asset(self.store, project="proj-a", environment="test", version="v1")
        self.assertEqual(plan["asset_decision"], "explore")
        self.assertEqual(plan["reason"], "no_template")
        self.assertFalse(self.store.exists())

        hts.run_with_assets(
            self.store, run_id="R1", round_id="RD1", out_dir=self.root / "r1",
            driver_factory=_fake_factory(), **self.kw,
        )
        before = self.store.read_bytes()
        candidate_plan = he.plan_asset(self.store, project="proj-a", environment="test", version="v1")
        self.assertEqual(candidate_plan["asset_decision"], "explore")
        self.assertEqual(candidate_plan["reason"], "candidate_not_verified")
        self.assertEqual(candidate_plan["template_status_before"], "candidate")
        self.assertEqual(self.store.read_bytes(), before, "plan 必须只读，不得改写模板库")

        verified = hts.verify_template(
            self.store, run_id="R2", round_id="RD2", out_dir=self.root / "r2",
            requirement_source="docs/requirements/REQ-1002.md#linked-target",
            expected_target="项目乙", driver_factory=_fake_factory(), **self.kw,
        )
        self.assertTrue(verified["promoted"])
        before = self.store.read_bytes()
        hit_plan = he.plan_asset(self.store, project="proj-a", environment="test", version="v1")
        self.assertEqual(hit_plan["asset_decision"], "use_verified_template")
        self.assertEqual(hit_plan["reason"], "verified_template_match")
        self.assertEqual(hit_plan["template_status_before"], "verified")
        self.assertEqual(self.store.read_bytes(), before)

        # 跨绑定只读规划不得误命中其他项目资产。
        other = he.plan_asset(self.store, project="proj-b", environment="test", version="v1")
        self.assertEqual(other["asset_decision"], "explore")
        self.assertIn(other["reason"], ("cross_binding_only", "no_template"))

        # 页面结构变化命中失败 -> disabled；规划明确走探索且不改库。
        bad = hts.run_with_assets(
            self.store, run_id="R3", round_id="RD3", out_dir=self.root / "r3",
            driver_factory=_fake_factory(list_marker="questionnaire_list_v2"), **self.kw,
        )
        self.assertTrue(bad["template_invalidated"])
        before = self.store.read_bytes()
        disabled_plan = he.plan_asset(self.store, project="proj-a", environment="test", version="v1")
        self.assertEqual(disabled_plan["asset_decision"], "explore")
        self.assertEqual(disabled_plan["reason"], "template_disabled")
        self.assertEqual(disabled_plan["template_status_before"], "disabled")
        self.assertEqual(self.store.read_bytes(), before)


class AdjudicationAndEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-s6-adj-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run1"
        rw.run_workflow(
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-A1", round_id="R-A1",
            out_dir=self.run_dir, driver_factory=_fake_factory(),
        )

    def test_independent_expectation_pass_conflict_and_missing(self):
        missing = he.adjudicate_trace(self.run_dir, questionnaire_id="Q-1002")
        self.assertFalse(missing["performed"])
        self.assertEqual(missing["verdict"], "pending_independent_expectation")
        self.assertEqual(missing["reason"], "independent_expectation_missing")
        self.assertTrue(missing["handoff_to_ai"])
        self.assertEqual(missing["observed"]["linked_target"], "项目乙")
        self.assertIsNone(missing["criterion"])

        passed = he.adjudicate_trace(
            self.run_dir, questionnaire_id="Q-1002",
            requirement_source="docs/requirements/REQ-1002.md#linked-target",
            expected_target="项目乙",
        )
        self.assertTrue(passed["performed"])
        self.assertEqual(passed["verdict"], "passed")
        self.assertEqual(passed["reason"], "independent_expectation_matched")
        self.assertFalse(passed["handoff_to_ai"])
        self.assertFalse(passed["business_pass_claimed"])
        self.assertTrue(passed["independent_expectation"])
        self.assertEqual(passed["criterion"], {"field": "linked_target", "equals": "项目乙"})
        self.assertRegex(passed["trace_sha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(passed["evidence_digest"], r"^[0-9a-f]{64}$")

        conflict = he.adjudicate_trace(
            self.run_dir, questionnaire_id="Q-1002",
            requirement_source="docs/requirements/REQ-1002.md#linked-target",
            expected_target="项目甲",
        )
        self.assertTrue(conflict["performed"])
        self.assertEqual(conflict["verdict"], "conflict")
        self.assertEqual(conflict["reason"], "requirement_conflict")
        self.assertTrue(conflict["handoff_to_ai"])
        self.assertEqual(conflict["criterion"], {"field": "linked_target", "equals": "项目甲"})

        # 预期必须成对、显式、非 URL；不得用观测补齐。
        with self.assertRaises(hts.TemplateInputError) as ctx:
            he.adjudicate_trace(self.run_dir, questionnaire_id="Q-1002",
                                requirement_source="docs/requirements/REQ-1002.md#linked-target")
        self.assertEqual(ctx.exception.code, "invalid_expectation")
        with self.assertRaises(hts.TemplateInputError) as ctx:
            he.adjudicate_trace(self.run_dir, questionnaire_id="Q-1002", expected_target="项目乙")
        self.assertEqual(ctx.exception.code, "invalid_expectation")
        with self.assertRaises(hts.TemplateInputError):
            he.adjudicate_trace(
                self.run_dir, questionnaire_id="Q-1002",
                requirement_source="https://example.com/requirements/REQ-1",
                expected_target="项目乙",
            )

    def test_tampered_evidence_and_parameter_mismatch_are_detected(self):
        tampered = self.root / "tampered"
        shutil.copytree(self.run_dir, tampered)
        target = tampered / "evidence" / "04-read-linked-target.txt"
        target.write_text(target.read_text(encoding="utf-8") + "tampered=1\n", encoding="utf-8")
        result = he.adjudicate_trace(
            tampered, questionnaire_id="Q-1002",
            requirement_source="docs/requirements/REQ-1002.md#linked-target",
            expected_target="项目乙",
        )
        self.assertTrue(result["performed"])
        self.assertEqual(result["verdict"], "conflict")
        self.assertEqual(result["reason"], "evidence_invalid")
        self.assertTrue(result["handoff_to_ai"])

        # 不改证据、改 trace 中参数对象：证据指纹仍可核，但参数与请求对象不一致应报冲突。
        mismatched = self.root / "mismatched"
        shutil.copytree(self.run_dir, mismatched)
        trace_path = mismatched / "trace.json"
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        trace["workflow"]["parameters"]["questionnaire_id"] = "Q-1001"
        trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
        result = he.adjudicate_trace(
            mismatched, questionnaire_id="Q-1002",
            requirement_source="docs/requirements/REQ-1002.md#linked-target",
            expected_target="项目乙",
        )
        self.assertEqual(result["verdict"], "conflict")
        self.assertEqual(result["reason"], "parameter_mismatch")
        self.assertTrue(result["handoff_to_ai"])

    def test_evidence_expansion_compares_full_partial_and_expanded_bytes(self):
        result = he.expand_evidence(
            self.run_dir / "evidence", "01-open-list.txt", "row=Q-1002",
            partial_max_lines=1, partial_max_bytes=24,
        )
        self.assertEqual(result["schema"], he.EVIDENCE_COMPARE_SCHEMA)
        self.assertEqual(result["full"]["coverage_status"], "full")
        self.assertFalse(result["full"]["needs_expand"])
        self.assertEqual(result["full"]["target_status"], "present")
        self.assertTrue(result["partial"]["needs_expand"])
        self.assertTrue(result["partial"]["expand_reason_codes"])
        self.assertEqual(result["expanded"]["coverage_status"], "full")
        self.assertFalse(result["expanded"]["needs_expand"])
        self.assertEqual(result["expanded"]["target_status"], "present")
        cmp_bytes = result["byte_comparison"]
        self.assertTrue(cmp_bytes["partial_is_smaller_than_full"])
        self.assertTrue(cmp_bytes["full_equals_snapshot_input_bytes"])
        self.assertTrue(cmp_bytes["expanded_equals_full"])
        self.assertEqual(cmp_bytes["full_output_bytes"], result["snapshot"]["input_bytes"])
        self.assertGreater(cmp_bytes["partial_saved_bytes_vs_full"], 0)
        self.assertFalse(result["model_usage"]["available"])
        self.assertFalse(result["token_savings_reported"])
        self.assertIn("Token", result["note"])


class ChannelEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = HybridFixtureServer()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def setUp(self):
        self.fixture.reset_requests()
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-s6-ch-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store.json"

    def _kw(self, name, run_id="RUN-1", round_id="RD-1", **extra):
        kw = dict(
            project="proj-a", environment="test", version="v1",
            base_url=self.fixture.base_url, questionnaire_id="Q-1002",
            target_label="关联目标", run_id=run_id, round_id=round_id,
            out_dir=self.root / name, timeout_ms=15000,
        )
        kw.update(extra)
        return kw

    def test_default_channel_is_playwright_without_probe(self):
        with mock.patch.object(ego, "probe_ego_browser", side_effect=AssertionError("不应探测 ego")):
            report = he.run_entry(self.store, **self._kw("default-run"))
        self.assertEqual(report["schema"], he.REPORT_SCHEMA)
        channel = report["channel"]
        self.assertEqual(channel["requested"], "local-playwright")
        self.assertEqual(channel["requested_with_source"], "default")
        self.assertTrue(channel["playwright_default"])
        self.assertEqual(channel["selected"], "local-playwright")
        self.assertEqual(channel["used"], "local-playwright")
        self.assertIsNone(channel["probe"])
        self.assertFalse(channel["fallback"]["used"])
        self.assertEqual(report["plan"]["asset_decision"], "explore")
        self.assertEqual(report["execution"]["mode"], "explore")
        self.assertEqual(report["execution"]["run_status"], "ok")
        self.assertTrue(report["execution"]["candidate"]["created"])
        self.assertEqual(report["adjudication"]["verdict"], "pending_independent_expectation")
        self.assertTrue(report["handoff"]["to_ai"])
        out = self.root / "default-run"
        for rel in ("trace.json", "entry-report.json", "channel-report.json", "cost-records.jsonl",
                    "cost-phase-summary.json", "cost-summary.json", "execution-guard.json",
                    "evidence/01-open-list.txt", "windows/01-open-list.json"):
            self.assertTrue((out / rel).is_file(), f"缺少产物 {rel}")
        self.assertEqual(report["execution"]["evidence_contract"]["step_count"], 4)
        self.assertTrue(report["execution"]["evidence_contract"]["steps_ok"])
        self.assertEqual(report["observability"]["cost_records"], 4)
        self.assertFalse(report["observability"]["model_usage"]["available"])
        self.assertFalse(report["observability"]["token_savings_reported"])
        self.assertTrue(report["observability"]["reuses_existing_ledgers"])
        self.assertEqual(self.fixture.detail_requests(), ["/questionnaires/Q-1002"])
        for report_name in ("entry-report.json", "channel-report.json"):
            raw = (out / report_name).read_text(encoding="utf-8")
            self.assertNotIn("127.0.0.1", raw)
            self.assertNotIn("http://", raw)

    def test_explicit_ego_unavailable_refuses_before_dispatch(self):
        probe = ego.ProbeOutcome({
            "schema": ego.PROBE_SCHEMA, "channel": ego.CHANNEL_EGO, "available": False,
            "status": "not_installed", "fallback_channel": ego.CHANNEL_LOCAL,
            "fallback_reason": "not_installed",
        }, None)
        with self.assertRaises(ego.ChannelInputError):
            he.run_entry(self.store, channel=ego.CHANNEL_EGO, channel_origin="explicit_argument",
                         probe_outcome=probe, **self._kw("ego-refused"))
        self.assertFalse(self.store.exists())
        self.assertFalse((self.root / "ego-refused").exists())
        self.assertEqual(self.fixture.requests, [])

    def test_auto_channel_falls_back_before_dispatch_to_playwright(self):
        probe = ego.ProbeOutcome({
            "schema": ego.PROBE_SCHEMA, "channel": ego.CHANNEL_EGO, "available": False,
            "status": "not_installed", "fallback_channel": ego.CHANNEL_LOCAL,
            "fallback_reason": "not_installed",
        }, None)
        report = he.run_entry(
            self.store, channel="auto", channel_origin="explicit_argument",
            probe_outcome=probe, **self._kw("auto-run"),
        )
        channel = report["channel"]
        self.assertEqual(channel["requested"], "auto")
        self.assertEqual(channel["selected"], "local-playwright")
        self.assertEqual(channel["used"], "local-playwright")
        self.assertTrue(channel["fallback"]["used"])
        self.assertEqual(channel["fallback"]["reason"], "not_installed")
        self.assertTrue(channel["fallback"]["only_before_dispatch"])
        self.assertFalse(channel["fallback"]["unknown_action_retried_on_other_channel"])
        self.assertEqual(channel["probe"]["status"], "not_installed")
        self.assertEqual(report["execution"]["run_status"], "ok")
        trace = json.loads((self.root / "auto-run" / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace["browser_channel"], "local-playwright")

    def test_real_sdk_explicit_channel_runs_s4_s3_through_same_entry(self):
        site = he._DemoSite()
        self.addCleanup(site.close)
        report = he.run_entry(
            self.store, project="proj-a", environment="test", version="v1",
            base_url=site.base_url, questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-SDK-1", round_id="RD-SDK-1", out_dir=self.root / "sdk-run",
            timeout_ms=15000, channel=ego.CHANNEL_EGO, channel_origin="explicit_argument",
            probe_timeout_s=5.0,
            requirement_source="docs/requirements/DEMO-REQ-1002.md#linked-target",
            expected_target="项目乙",
        )
        channel = report["channel"]
        self.assertEqual(channel["requested"], "ego-browser")
        self.assertEqual(channel["selected"], "ego-browser")
        self.assertEqual(channel["used"], "ego-browser")
        self.assertFalse(channel["fallback"]["used"])
        self.assertFalse(channel["playwright_default"])
        self.assertEqual(channel["probe"]["status"], "available")
        self.assertEqual(channel["ego"]["cleanup"]["status"], "finished")
        self.assertTrue(channel["ego"]["cleanup"]["verified"])
        self.assertEqual(channel["ego"]["cleanup"]["remaining_spaces"], 0)
        self.assertTrue(channel["ego"]["verification"]["object_matched"])
        self.assertTrue(channel["ego"]["verification"]["evidence_verified"])
        self.assertFalse(channel["ego"]["network_policy"]["off_origin_interception"])
        self.assertEqual(report["execution"]["mode"], "explore")
        self.assertEqual(report["execution"]["run_status"], "ok")
        self.assertEqual(report["plan"]["asset_decision"], "explore")
        self.assertTrue(report["adjudication"]["performed"])
        self.assertEqual(report["adjudication"]["verdict"], "passed")
        self.assertEqual(report["adjudication"]["reason"], "independent_expectation_matched")
        self.assertTrue(report["handoff"]["to_ai"])  # explore 候选仍需独立轮次验证/转 AI
        trace = json.loads((self.root / "sdk-run" / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace["browser_channel"], "ego-browser")
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(len(trace["steps"]), 4)
        self.assertFalse(trace["network_policy"]["off_origin_interception"])
        self.assertTrue(trace["network_policy"]["persistent_profile"])
        self.assertEqual(report["execution"]["candidate"]["status"], "candidate")


class DemoAndCliTests(unittest.TestCase):
    def test_cli_demo_one_click_end_to_end(self):
        tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-s6-demo-")
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "demo"
        proc = _run_cli("demo", "--out-dir", str(out), timeout=240)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["result"], "ok")
        self.assertEqual(summary["channel_requested"], "local-playwright")
        self.assertEqual(summary["channel_source"], "default")
        self.assertTrue(all(summary["checks"].values()))
        self.assertIn("plan_before_no_template_explore", summary["checks"])
        self.assertIn("after_disable_explore_hands_to_ai_preserving_first_failure",
                      summary["checks"])
        self.assertFalse(summary["token_savings_reported"])
        bytes_cmp = summary["evidence_bytes"]
        self.assertTrue(bytes_cmp["partial_is_smaller_than_full"])
        self.assertTrue(bytes_cmp["full_equals_snapshot_input_bytes"])
        self.assertTrue(bytes_cmp["expanded_equals_full"])
        self.assertTrue(summary["evidence_expansion_resolved"]["partial_needs_expand"])
        self.assertFalse(summary["evidence_expansion_resolved"]["expanded_needs_expand"])

        report = json.loads((out / "demo-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["schema"], he.DEMO_SCHEMA)
        self.assertEqual(report["result"], "ok")
        self.assertFalse(report["limits"]["model_usage_available"])
        self.assertFalse(report["limits"]["token_savings_reported"])
        self.assertTrue(report["limits"]["local_origin_only"])
        expansion = report["evidence_expansion"]
        self.assertFalse(expansion["model_usage"]["available"])
        self.assertFalse(expansion["token_savings_reported"])
        store = hts.load_store(out / "store.json")
        self.assertEqual(len(store["templates"]), 1)
        self.assertEqual(store["templates"][0]["status"], "disabled")
        self.assertIsNotNone(store["templates"][0]["first_failure"])
        self.assertNotIn("项目乙", json.dumps(store["templates"][0]["fixed_steps"], ensure_ascii=False))
        raw_store = (out / "store.json").read_text(encoding="utf-8")
        for marker in ("http://", "https://", "127.0.0.1", "<main", "PASS"):
            self.assertNotIn(marker, raw_store)
        for rel in ("01-explore/entry-report.json", "02-verify/entry-report.json",
                    "03-hit/entry-report.json", "04-wrong-association/entry-report.json",
                    "06-invalidate/entry-report.json", "07-after-disable/entry-report.json",
                    "01-explore/channel-report.json"):
            self.assertTrue((out / rel).is_file(), f"缺少步骤产物 {rel}")
        hit_report = json.loads((out / "03-hit" / "entry-report.json").read_text(encoding="utf-8"))
        self.assertEqual(hit_report["plan"]["asset_decision"], "use_verified_template")
        self.assertEqual(hit_report["execution"]["mode"], "template_hit")
        self.assertEqual(hit_report["adjudication"]["verdict"], "passed")
        wrong_report = json.loads(
            (out / "04-wrong-association" / "entry-report.json").read_text(encoding="utf-8"))
        self.assertEqual(wrong_report["adjudication"]["verdict"], "conflict")
        self.assertEqual(wrong_report["adjudication"]["reason"], "requirement_conflict")
        invalid_report = json.loads(
            (out / "06-invalidate" / "entry-report.json").read_text(encoding="utf-8"))
        self.assertTrue(invalid_report["execution"]["template_invalidated"])
        self.assertEqual(invalid_report["execution"]["template_status_after"], "disabled")
        self.assertTrue(invalid_report["handoff"]["to_ai"])

    def test_cli_invalid_inputs_exit_2_without_side_effects(self):
        tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-s6-bad-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        store = root / "store.json"
        out = root / "out"
        proc = _run_cli(
            "verify", "--store", str(store), "--project", "p", "--environment", "e",
            "--version", "v", "--base-url", "http://127.0.0.1:9", "--questionnaire-id", "Q-1002",
            "--run-id", "R-BAD", "--round-id", "RD-BAD", "--out-dir", str(out),
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("error", json.loads(proc.stderr))
        self.assertFalse(store.exists())
        self.assertFalse(out.exists())

        proc = _run_cli(
            "run", "--store", str(store), "--project", "p", "--environment", "e",
            "--version", "v", "--base-url", "https://example.com", "--questionnaire-id", "Q-1002",
            "--run-id", "R-BAD", "--round-id", "RD-BAD", "--out-dir", str(out),
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("error", json.loads(proc.stderr))
        self.assertFalse(store.exists())
        self.assertFalse(out.exists())

        proc = _run_cli(
            "run", "--store", str(root / "missing-dir" / "store.json"), "--project", "p",
            "--environment", "e", "--version", "v", "--base-url", "http://127.0.0.1:9",
            "--questionnaire-id", "Q-1002", "--run-id", "R-BAD", "--round-id", "RD-BAD",
            "--out-dir", str(out),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error", json.loads(proc.stderr))

        help_proc = _run_cli("--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("hybrid_entry.py", help_proc.stdout)


if __name__ == "__main__":
    unittest.main()
