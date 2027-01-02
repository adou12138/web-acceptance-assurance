"""LH-HYBRID-01 S5：ego(lite) / ego-browser 可选能力探测与接入。

覆盖：
- Windows 会话可见性（where.exe ego-browser）与已知安装位置；
- 未安装、同名冲突、超时、版本不明、指南不完整、管理员终端均回退现有通道；
- 无 shell 拼接、限时、脱敏状态输出；
- 可用时在专用 Space 用 S3 本地只读模板实际运行并核对对象/证据/清理；
- 探测失败仅在派发前回退；动作 timeout/未知不回退重试第二通道；
- 专用 Space 清理（含失败路径）；测试替身仅覆盖边界，真实验收走本机 ego-browser。
"""
from __future__ import annotations

import json
import os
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

import ego_browser_channel as ebc  # noqa: E402
import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402
from server import HybridFixtureServer  # noqa: E402

SCRIPT = SCRIPTS / "ego_browser_channel.py"


def _write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def make_guide(root: Path, version="2.3.1") -> Path:
    """生成满足完整性检查的最小本机指南目录树（仅测试夹具）。"""
    guide = root / "ego-browser"
    _write(guide / "SKILL.md", f'''---
name: ego-browser
metadata:
  version: "{version}"
  date: "2026-10-16"
---
# ego-browser
Run `ego-browser skill` and follow it.
`ego-browser nodejs` runs a script.
End marker: [ego-browser:skill] end of guide
Windows: [Windows](references/install-windows.md)
''')
    _write(guide / "references" / "install.md",
           "# Install\nRead install-windows.md for Windows.\n## Upgrade\n`ego-browser upgrade`\n## Onboarding\nFinish it.\n")
    _write(guide / "references" / "install-windows.md",
           "# Install ego lite on Windows\n## Administrator terminals\nNever elevated.\n"
           "## After installing\nGet-Command ego-browser\nwhere ego-browser\n"
           "ego-browser nodejs -e \"1\"\nego-browser skill\n")
    _write(guide / "references" / "mcp.md",
           "# ego-browser MCP\nUse ego-browser MCP only when CLI is blocked.\n")
    _write(guide / "references" / "clearing-state.md",
           "# Clearing cookies, cache, and storage\nRead before clearing storage.\n")
    _write(guide / "scripts" / "install.ps1",
           "# ego-browser installer for ego lite\nego-browser.exe\n")
    return guide


def make_install(root: Path, version="0.6.6.32") -> Path:
    app = root / "Citro Labs" / "ego lite" / "Application" / version
    app.mkdir(parents=True, exist_ok=True)
    cli = app / "ego-browser.exe"
    cli.write_bytes(b"MZ-fake-ego-browser")
    (app.parent / "ego.exe").write_bytes(b"MZ-fake-ego")
    return cli


def complete_guide_text(version="2.3.1") -> str:
    return "\n".join([
        f"[ego-browser:skill] ego-browser usage guide v{version} (windows)",
        "",
        "## Quick start",
        "createTaskSpace() useTaskSpace() task.finish({ keep: [] })",
        "page.goto() page.snapshot() page.evaluate() page.click()",
        "### Script input and runtime",
        "Keep UTF-8.",
        f"[ego-browser:skill] end of guide v{version}",
        "",
    ])


class FakeRunner:
    """记录参数并返回预设命令结果的测试替身；不启动任何进程。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, args, timeout_s):
        self.calls.append((list(args), timeout_s))
        return self.handler(list(args), timeout_s)


def ok(stdout: str = "", rc: int = 0):
    return ebc.CommandResult(returncode=rc, stdout=stdout.encode("utf-8"), stderr=b"")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-ego-probe-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.where_exe = self.root / "where.exe"
        self.where_exe.write_bytes(b"MZ-where")

    def _probe(self, runner, *, install_roots=None, guide_roots=None, admin_check=lambda: False):
        return ebc.probe_ego_browser(
            timeout_s=2.0,
            where_exe=self.where_exe,
            install_roots=install_roots if install_roots is not None else [],
            guide_roots=guide_roots if guide_roots is not None else [],
            runner=runner,
            admin_check=admin_check,
        )

    def _available_setup(self):
        install_root = self.root / "ProgramFiles"
        cli = make_install(install_root)
        guide_root = self.root / "skills"
        guide = make_guide(guide_root)
        return install_root, cli, guide

    def test_not_installed_falls_back_and_where_exe_used_as_argv(self):
        runner = FakeRunner(lambda args, timeout: ok("", rc=1))
        outcome = self._probe(runner)
        report = outcome.report
        self.assertEqual(report["schema"], "ego-browser-probe/1")
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "not_installed")
        self.assertEqual(report["fallback_channel"], "local-playwright")
        self.assertEqual(report["fallback_reason"], "not_installed")
        self.assertIsNone(outcome.executable_path)
        self.assertTrue(report["next_steps"])
        self.assertEqual(runner.calls[0][0], [str(self.where_exe), "ego-browser"])
        self.assertGreater(runner.calls[0][1], 0)
        # 未安装时无需继续调用版本/skill
        self.assertEqual(len(runner.calls), 1)
        blob = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(str(self.root), blob)
        self.assertNotIn("C:\\", blob)

    def test_run_command_has_no_shell_and_bounded_timeout(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"x", stderr=b"")
        with mock.patch.object(ebc.subprocess, "run", return_value=completed) as run:
            result = ebc.run_command(["where.exe", "ego-browser"], 1.5)
        self.assertEqual(result.returncode, 0)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["where.exe", "ego-browser"])
        self.assertIs(kwargs.get("shell"), False)
        self.assertEqual(kwargs.get("timeout"), 1.5)

    def test_available_via_known_location_when_not_visible_on_path(self):
        install_root, cli, guide_root = self._available_setup()

        def handler(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            self.assertEqual(args[0], str(cli))
            if args[1:] == ["--version"]:
                return ok("ego-browser 0.6.6.32\n  chromium 160.0.0.1\n  node v26.15.0\n")
            if args[1:] == ["skill"]:
                return ok(complete_guide_text("2.3.1"))
            raise AssertionError(f"unexpected args: {args}")

        runner = FakeRunner(handler)
        outcome = self._probe(runner, install_roots=[install_root], guide_roots=[guide_root])
        report = outcome.report
        self.assertTrue(report["available"])
        self.assertEqual(report["status"], "available")
        self.assertEqual(report["resolution"], "known_install_location")
        self.assertFalse(report["session_visible_on_path"])
        self.assertTrue(report["full_path_required"])
        self.assertEqual(report["cli_version"], "0.6.6.32")
        self.assertEqual(report["guide_version"], "2.3.1")
        self.assertIsNone(report["fallback_channel"])
        self.assertIsNone(report["fallback_reason"])
        self.assertEqual(outcome.executable_path, str(cli))
        self.assertEqual(report["next_steps"], [])
        blob = json.dumps(report, ensure_ascii=False)
        for forbidden in (str(self.root), "C:\\", "http://", "https://", "wjx"):
            self.assertNotIn(forbidden, blob)

    def test_available_via_where_exe_single_match(self):
        guide_root = self.root / "skills"
        guide = make_guide(guide_root)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        cli = bin_dir / "ego-browser.exe"
        cli.write_bytes(b"MZ")

        def handler(args, timeout):
            if args[0] == str(self.where_exe):
                return ok(str(cli) + "\r\n", rc=0)
            if args[1:] == ["--version"]:
                return ok("ego-browser 0.6.6.32\n")
            if args[1:] == ["skill"]:
                return ok(complete_guide_text("2.3.1"))
            raise AssertionError(args)

        outcome = self._probe(FakeRunner(handler), guide_roots=[guide])
        report = outcome.report
        self.assertTrue(report["available"])
        self.assertEqual(report["resolution"], "where_exe")
        self.assertTrue(report["session_visible_on_path"])
        self.assertFalse(report["full_path_required"])
        self.assertEqual(outcome.executable_path, str(cli))

    def test_name_conflict_multiple_where_matches_falls_back(self):
        a = self.root / "a" / "ego-browser.exe"
        b = self.root / "b" / "ego-browser.exe"
        for p in (a, b):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"MZ")
        runner = FakeRunner(lambda args, timeout: ok(f"{a}\r\n{b}\r\n", rc=0))
        report = self._probe(runner).report
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "name_conflict")
        self.assertEqual(report["fallback_channel"], "local-playwright")
        self.assertEqual(report["fallback_reason"], "name_conflict")
        self.assertEqual(len(runner.calls), 1)

    def test_name_conflict_where_shadow_differs_from_known_install(self):
        install_root, cli, guide_root = self._available_setup()
        shadow = self.root / "shim" / "ego-browser.exe"
        shadow.parent.mkdir(parents=True)
        shadow.write_bytes(b"MZ-other")
        runner = FakeRunner(lambda args, timeout: ok(str(shadow) + "\r\n", rc=0))
        report = self._probe(runner, install_roots=[install_root], guide_roots=[guide_root]).report
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "name_conflict")

    def test_timeout_in_where_or_version_falls_back(self):
        runner = FakeRunner(lambda args, timeout: ebc.CommandResult(
            returncode=None, stdout=b"", stderr=b"", timed_out=True))
        report = self._probe(runner).report
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "timeout")
        self.assertEqual(report["fallback_channel"], "local-playwright")

        install_root, cli, guide_root = self._available_setup()

        def handler(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            return ebc.CommandResult(returncode=None, stdout=b"", stderr=b"", timed_out=True)

        report2 = self._probe(FakeRunner(handler), install_roots=[install_root], guide_roots=[guide_root]).report
        self.assertFalse(report2["available"])
        self.assertEqual(report2["status"], "timeout")

        with mock.patch.object(ebc.subprocess, "run", side_effect=subprocess.TimeoutExpired(
                ["ego-browser", "--version"], 0.2)):
            res = ebc.run_command(["ego-browser", "--version"], 0.2)
        self.assertTrue(res.timed_out)

    def test_version_unknown_or_mismatched_install_dir_falls_back(self):
        install_root, cli, guide_root = self._available_setup()

        def unknown_version(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            return ok("something else\n")

        report = self._probe(FakeRunner(unknown_version), install_roots=[install_root],
                             guide_roots=[guide_root]).report
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "version_unknown")
        self.assertEqual(report["fallback_channel"], "local-playwright")

        # 安装目录版本与 CLI 报版本不一致也视为版本不明
        def mismatch(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            if args[1:] == ["--version"]:
                return ok("ego-browser 9.9.9\n")
            return ok(complete_guide_text("2.3.1"))

        report2 = self._probe(FakeRunner(mismatch), install_roots=[install_root],
                              guide_roots=[guide_root]).report
        self.assertFalse(report2["available"])
        self.assertEqual(report2["status"], "version_unknown")

    def test_guide_incomplete_or_truncated_or_version_mismatch_falls_back(self):
        # 缺 references/install-windows.md
        install_root, cli, guide_root = self._available_setup()
        (guide_root / "references" / "install-windows.md").unlink()

        def good_runtime(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            if args[1:] == ["--version"]:
                return ok("ego-browser 0.6.6.32\n")
            return ok(complete_guide_text("2.3.1"))

        report = self._probe(FakeRunner(good_runtime), install_roots=[install_root],
                             guide_roots=[guide_root]).report
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "guide_incomplete")
        self.assertEqual(report["fallback_reason"], "guide_incomplete")

        # 本机指南完整，但运行时 skill 输出被截断（缺结束标记）
        install_root2, cli2, guide_root2 = self._available_setup2()

        def truncated(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            if args[1:] == ["--version"]:
                return ok("ego-browser 0.6.6.32\n")
            text = complete_guide_text("2.3.1").replace("[ego-browser:skill] end of guide v2.3.1", "")
            return ok(text)

        report2 = self._probe(FakeRunner(truncated), install_roots=[install_root2],
                              guide_roots=[guide_root2]).report
        self.assertFalse(report2["available"])
        self.assertEqual(report2["status"], "guide_incomplete")

        # 本机指南版本与运行时 skill 版本不一致
        def stale_local(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            if args[1:] == ["--version"]:
                return ok("ego-browser 0.6.6.32\n")
            return ok(complete_guide_text("2.3.1"))

        report3 = self._probe(FakeRunner(stale_local), install_roots=[install_root2],
                              guide_roots=[guide_root2], admin_check=lambda: False).report
        self.assertTrue(report3["available"])  # 同为 2.3.1 时通过
        # 另造一个本地版本 2.3.0 与运行时 2.3.1 不一致
        guide_old_root = self.root / "skills-old"
        guide_old = make_guide(guide_old_root, version="2.3.0")
        report4 = self._probe(FakeRunner(stale_local), install_roots=[install_root2],
                              guide_roots=[guide_old]).report
        self.assertFalse(report4["available"])
        self.assertEqual(report4["status"], "guide_incomplete")

    def _available_setup2(self):
        root2 = self.root / "second"
        install_root = root2 / "ProgramFiles"
        cli = make_install(install_root)
        guide_root = root2 / "skills"
        guide = make_guide(guide_root)
        return install_root, cli, guide

    def test_elevated_terminal_falls_back(self):
        install_root, cli, guide_root = self._available_setup()

        def handler(args, timeout):
            if args[0] == str(self.where_exe):
                return ok("", rc=1)
            if args[1:] == ["--version"]:
                return ok("ego-browser 0.6.6.32\n")
            return ok(complete_guide_text("2.3.1"))

        report = self._probe(FakeRunner(handler), install_roots=[install_root],
                             guide_roots=[guide_root], admin_check=lambda: True).report
        self.assertFalse(report["available"])
        self.assertEqual(report["status"], "elevated_terminal")
        self.assertEqual(report["fallback_channel"], "local-playwright")

    def test_real_host_probe_is_sanitized_and_self_consistent(self):
        outcome = ebc.probe_ego_browser(timeout_s=5.0)
        report = outcome.report
        self.assertEqual(report["schema"], "ego-browser-probe/1")
        self.assertIn("available", report)
        if report["available"]:
            self.assertIsNone(report["fallback_channel"])
            self.assertTrue(outcome.executable_path)
        else:
            self.assertEqual(report["fallback_channel"], "local-playwright")
            self.assertEqual(report["fallback_reason"], report["status"])
            self.assertTrue(report["next_steps"])
        blob = json.dumps(report, ensure_ascii=False)
        for forbidden in ("C:\\", "Users\\", "http://", "https://", "wjx-69"):
            self.assertNotIn(forbidden, blob)


class ChannelWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-ego-channel-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _probe_available(self, cli_path="C:/fake/ego-browser.exe"):
        report = {
            "schema": "ego-browser-probe/1",
            "available": True,
            "status": "available",
            "resolution": "known_install_location",
            "session_visible_on_path": False,
            "full_path_required": True,
            "cli_version": "0.6.6.32",
            "guide_version": "2.3.1",
            "fallback_channel": None,
            "fallback_reason": None,
            "checks": [],
            "next_steps": [],
        }
        return ebc.ProbeOutcome(report=report, executable_path=cli_path)

    def _probe_unavailable(self, status="not_installed"):
        report = {
            "schema": "ego-browser-probe/1",
            "available": False,
            "status": status,
            "resolution": None,
            "session_visible_on_path": False,
            "full_path_required": False,
            "cli_version": None,
            "guide_version": None,
            "fallback_channel": "local-playwright",
            "fallback_reason": status,
            "checks": [],
            "next_steps": ["install later"],
        }
        return ebc.ProbeOutcome(report=report, executable_path=None)

    def test_unavailable_probe_falls_back_before_dispatch_without_ego_action(self):
        calls = []

        def fake_runner(**kwargs):
            calls.append(kwargs)
            out = Path(kwargs["out_dir"])
            out.mkdir(parents=True, exist_ok=True)
            trace = {
                "schema": "hybrid-readonly-trace/1", "status": "ok",
                "run_id": kwargs["run_id"], "round_id": kwargs["round_id"],
                "browser_channel": kwargs.get("browser_channel"),
                "steps": [], "result": {}, "artifacts": {},
            }
            (out / "trace.json").write_text(json.dumps(trace, ensure_ascii=False), encoding="utf-8")
            return trace

        result = ebc.run_channel_workflow(
            base_url="http://127.0.0.1:9",
            questionnaire_id="Q-1002",
            run_id="RUN-FB",
            round_id="ROUND-FB",
            out_dir=self.root / "fb",
            probe_outcome=self._probe_unavailable("not_installed"),
            workflow_runner=fake_runner,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["browser_channel"], "local-playwright")
        self.assertIsNone(calls[0].get("driver_factory"))
        report = result["channel_report"]
        self.assertEqual(report["channel_selected"], "local-playwright")
        self.assertEqual(report["channel_used"], "local-playwright")
        self.assertTrue(report["fallback"]["used"])
        self.assertEqual(report["fallback"]["reason"], "not_installed")
        self.assertTrue((self.root / "fb" / "channel-report.json").is_file())

    def test_ego_available_with_simulated_cli_runs_same_s3_template(self):
        state = {"stage": "none"}
        scripts = []

        def cli_runner(args, timeout_s):
            script = args[3]
            scripts.append(script)
            marker = "__LH_CHANNEL_RESULT__"
            if "createTaskSpace" in script:
                state["stage"] = "list"
                payload = {"status": 200}
            elif "task.finish" in script:
                state["stage"] = "finished"
                payload = {"status": "finished",
                           "finish": {"closedSpace": True, "keptManagedLabels": [],
                                      "closedManagedLabels": ["p1"], "preservedUnmanagedCount": 0},
                           "remaining": 0}
            elif "page.click" in script:
                state["stage"] = "detail"
                payload = {"status": 200}
            elif "detail_fields" in script:
                if state["stage"] == "list":
                    payload = {
                        "route": "/questionnaires",
                        "page_marker": "questionnaire_list",
                        "object_id": None,
                        "list_rows": [
                            {"id": "Q-1001", "name": "同名问卷", "status": "已发布",
                             "open_id": "Q-1001", "href": "/questionnaires/Q-1001"},
                            {"id": "Q-1002", "name": "同名问卷", "status": "已发布",
                             "open_id": "Q-1002", "href": "/questionnaires/Q-1002"},
                        ],
                        "detail_fields": [],
                    }
                else:
                    payload = {
                        "route": "/questionnaires/Q-1002",
                        "page_marker": "questionnaire_detail",
                        "object_id": "Q-1002",
                        "list_rows": [],
                        "detail_fields": [
                            {"label": "关联目标", "value": "项目乙"},
                        ],
                    }
            else:
                raise AssertionError(script[:200])
            stdout = (marker + json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            return ebc.CommandResult(returncode=0, stdout=stdout, stderr=b"")

        result = ebc.run_channel_workflow(
            base_url="http://127.0.0.1:9",
            questionnaire_id="Q-1002",
            run_id="RUN-EGO",
            round_id="ROUND-EGO",
            out_dir=self.root / "ego",
            probe_outcome=self._probe_available(),
            driver_runner=cli_runner,
        )
        trace = result["trace"]
        report = result["channel_report"]
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(trace["browser_channel"], "ego-browser")
        self.assertFalse(trace["network_policy"]["off_origin_interception"])
        self.assertTrue(trace["network_policy"]["persistent_profile"])
        self.assertNotIn("直接 abort", trace["network_policy"]["note"])
        self.assertEqual(trace["result"]["linked_target"], "项目乙")
        self.assertEqual(len(trace["steps"]), 4)
        self.assertTrue(all(s["status"] == "ok" for s in trace["steps"]))
        self.assertEqual(trace["steps"][2]["actual"]["requested_object_id"], "Q-1002")
        self.assertEqual(trace["steps"][2]["actual"]["object_id"], "Q-1002")
        self.assertEqual(report["channel_used"], "ego-browser")
        self.assertFalse(report["fallback"]["used"])
        self.assertTrue(report["ego"]["dedicated_space"])
        self.assertTrue(report["ego"]["cleanup"]["verified"])
        self.assertEqual(report["ego"]["cleanup"]["remaining_spaces"], 0)
        self.assertTrue(report["ego"]["verification"]["evidence_verified"])
        self.assertTrue(report["ego"]["verification"]["object_matched"])
        self.assertTrue(any("createTaskSpace" in s for s in scripts))
        self.assertTrue(any("task.finish({ keep: [] })" in s for s in scripts))
        self.assertFalse(any("claimTaskSpace" in s or "takeOverTaskSpace" in s for s in scripts))
        # S3 证据/成本/守卫产物仍落盘且可由 S4 核对
        digest = hts.validate_trace_evidence(trace, self.root / "ego")
        self.assertIn("trace_sha256", digest)

    def test_ego_action_timeout_or_unknown_does_not_retry_on_fallback_channel(self):
        for failure in ("timeout", "unknown"):
            with self.subTest(failure=failure):
                out = self.root / f"fail-{failure}"
                scripts = []

                def cli_runner(args, timeout_s):
                    scripts.append(args[3])
                    if "createTaskSpace" in args[3]:
                        if failure == "timeout":
                            return ebc.CommandResult(returncode=None, stdout=b"", stderr=b"", timed_out=True)
                        return ebc.CommandResult(returncode=2, stdout=b"", stderr=b"boom")
                    if "task.finish" in args[3]:
                        return ok("__LH_CHANNEL_RESULT__" + json.dumps({
                            "status": "finished",
                            "finish": {"closedSpace": True, "keptManagedLabels": [],
                                       "closedManagedLabels": ["p1"], "preservedUnmanagedCount": 0},
                            "remaining": 0,
                        }) + "\n")
                    raise AssertionError(args[3][:100])

                calls = []

                def counting_workflow(**kwargs):
                    calls.append(kwargs)
                    return rw.run_workflow(**kwargs)

                result = ebc.run_channel_workflow(
                    base_url="http://127.0.0.1:9",
                    questionnaire_id="Q-1002",
                    run_id=f"RUN-{failure.upper()}",
                    round_id="ROUND-FAIL",
                    out_dir=out,
                    probe_outcome=self._probe_available(),
                    workflow_runner=counting_workflow,
                    driver_runner=cli_runner,
                )
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["browser_channel"], "ego-browser")
                report = result["channel_report"]
                self.assertEqual(report["channel_used"], "ego-browser")
                self.assertFalse(report["fallback"]["used"])
                trace = result["trace"]
                self.assertEqual(trace["status"], "handoff")
                expected_code = "action_timeout" if failure == "timeout" else "action_unknown"
                self.assertIn(expected_code, trace["handoff"]["reason_codes"])
                # 只派发一次 ego 动作 + 一次清理轮，不切换到 Playwright 重试
                self.assertEqual(sum("createTaskSpace" in s for s in scripts), 1)
                self.assertEqual(sum("task.finish" in s for s in scripts), 1)
                self.assertTrue(report["ego"]["cleanup"]["verified"])
                self.assertFalse(report["ego"]["verification"]["evidence_verified"])

    def test_cleanup_runs_after_error_and_failure_is_reported(self):
        scripts = []

        def cli_runner(args, timeout_s):
            script = args[3]
            scripts.append(script)
            if "createTaskSpace" in script:
                return ebc.CommandResult(returncode=2, stdout=b"", stderr=b"boom")
            if "task.finish" in script:
                return ebc.CommandResult(returncode=2, stdout=b"", stderr=b"finish failed")
            raise AssertionError(script[:100])

        out = self.root / "cleanup-fail"
        result = ebc.run_channel_workflow(
            base_url="http://127.0.0.1:9",
            questionnaire_id="Q-1002",
            run_id="RUN-CLN",
            round_id="ROUND-CLN",
            out_dir=out,
            probe_outcome=self._probe_available(),
            driver_runner=cli_runner,
        )
        cleanup = result["channel_report"]["ego"]["cleanup"]
        self.assertFalse(cleanup["verified"])
        self.assertEqual(cleanup["status"], "failed")
        self.assertTrue(cleanup["attempted"])
        self.assertTrue(any("task.finish({ keep: [] })" in s for s in scripts))
        self.assertFalse(any("claimTaskSpace" in s or "takeOverTaskSpace" in s for s in scripts))

    def test_cli_help_and_invalid_inputs(self):
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        for args in (["--help"], ["probe", "--help"], ["run", "--help"]):
            p = subprocess.run([sys.executable, str(SCRIPT), *args],
                               capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
        p = subprocess.run([sys.executable, str(SCRIPT), "probe", "--timeout-ms", "50"],
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("error", json.loads(p.stderr))
        # 探测子命令实际入口：输出脱敏且退出 0
        p2 = subprocess.run([sys.executable, str(SCRIPT), "probe"],
                            capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        data = json.loads(p2.stdout)
        self.assertEqual(data["schema"], "ego-browser-probe/1")
        blob = json.dumps(data, ensure_ascii=False)
        for forbidden in ("C:\\", "http://", "https://", "wjx-69"):
            self.assertNotIn(forbidden, blob)


class RealEgoBrowserIntegrationTests(unittest.TestCase):
    """真实本机 ego-browser + 专用 Space + 本地 127.0.0.1 fixture（非测试替身）。"""

    @classmethod
    def setUpClass(cls):
        cls.fixture = HybridFixtureServer()
        cls.outcome = ebc.probe_ego_browser(timeout_s=5.0)

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def setUp(self):
        if not self.outcome.report.get("available"):
            self.skipTest(f"本机 ego-browser 不可用：{self.outcome.report.get('status')}")
        self.fixture.reset_requests()
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-ego-real-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_real_ego_dedicated_space_runs_s3_template_and_cleans_up(self):
        out = self.root / "ego-real"
        result = ebc.run_channel_workflow(
            base_url=self.fixture.base_url,
            questionnaire_id="Q-1002",
            target_label="关联目标",
            run_id="RUN-EGO-REAL",
            round_id="ROUND-EGO-REAL",
            out_dir=out,
            channel="auto",
            probe_outcome=self.outcome,
            timeout_ms=15000,
        )
        trace = result["trace"]
        report = result["channel_report"]
        self.assertEqual(report["channel_used"], "ego-browser")
        self.assertFalse(report["fallback"]["used"])
        self.assertEqual(trace["status"], "ok", json.dumps(trace, ensure_ascii=False)[:1500])
        self.assertEqual(trace["browser_channel"], "ego-browser")
        self.assertFalse(trace["network_policy"]["off_origin_interception"])
        self.assertTrue(trace["network_policy"]["persistent_profile"])
        self.assertNotIn("直接 abort", trace["network_policy"]["note"])
        self.assertEqual(trace["result"]["linked_target"], "项目乙")
        self.assertEqual([s["status"] for s in trace["steps"]], ["ok", "ok", "ok", "ok"])
        self.assertEqual(trace["steps"][1]["actual"]["selected_id"], "Q-1002")
        self.assertEqual(trace["steps"][2]["actual"]["requested_object_id"], "Q-1002")
        self.assertEqual(trace["steps"][2]["actual"]["object_id"], "Q-1002")
        self.assertEqual(trace["steps"][3]["actual"]["object_id"], "Q-1002")
        self.assertTrue(report["ego"]["dedicated_space"])
        self.assertTrue(report["ego"]["cleanup"]["verified"])
        self.assertEqual(report["ego"]["cleanup"]["remaining_spaces"], 0)
        self.assertTrue(report["ego"]["verification"]["object_matched"])
        self.assertTrue(report["ego"]["verification"]["evidence_verified"])
        self.assertEqual(self.fixture.detail_requests(), ["/questionnaires/Q-1002"])
        self.assertEqual(self.fixture.requests,
                         ["/questionnaires", "/questionnaires/Q-1002"])
        # S3 成本/守卫/证据产物完整
        self.assertTrue((out / "trace.json").is_file())
        self.assertTrue((out / "cost-records.jsonl").is_file())
        self.assertTrue((out / "execution-guard.json").is_file())
        digest = hts.validate_trace_evidence(trace, out)
        self.assertEqual(len(digest["step_snapshot_sha256"]), 4)
        report_json = json.loads((out / "channel-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report_json["schema"], "ego-browser-channel-report/1")
        blob = json.dumps(report_json, ensure_ascii=False)
        for forbidden in ("http://", "https://", "127.0.0.1", "C:\\"):
            self.assertNotIn(forbidden, blob)

    def test_real_ego_rebind_detected_object_mismatch_and_cleanup(self):
        out = self.root / "ego-rebind"
        result = ebc.run_channel_workflow(
            base_url=self.fixture.base_url,
            questionnaire_id="Q-2001",
            target_label="关联目标",
            run_id="RUN-EGO-REBIND",
            round_id="ROUND-EGO-REBIND",
            out_dir=out,
            channel="auto",
            probe_outcome=self.outcome,
            timeout_ms=15000,
        )
        trace = result["trace"]
        report = result["channel_report"]
        self.assertEqual(report["channel_used"], "ego-browser")
        self.assertEqual(trace["status"], "handoff")
        self.assertEqual(trace["stopped_at"], "03-open-detail")
        self.assertIn("object_rebind_detected", trace["handoff"]["reason_codes"])
        step3 = next(s for s in trace["steps"] if s["step_id"] == "03-open-detail")
        self.assertEqual(step3["actual"]["requested_object_id"], "Q-2001")
        self.assertEqual(step3["actual"]["object_id"], "Q-2002")
        self.assertFalse(report["ego"]["verification"]["object_matched"])
        self.assertEqual(report["ego"]["verification"]["actual_object_id"], "Q-2002")
        self.assertTrue(report["ego"]["cleanup"]["verified"])
        self.assertEqual(report["ego"]["cleanup"]["remaining_spaces"], 0)
        self.assertEqual(self.fixture.requests,
                         ["/questionnaires", "/questionnaires/Q-2001"])

    def test_real_cli_run_entry_in_dedicated_space(self):
        out = self.root / "cli-real"
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run([
            sys.executable, str(SCRIPT), "run",
            "--base-url", self.fixture.base_url,
            "--questionnaire-id", "Q-1002",
            "--target-label", "关联目标",
            "--run-id", "RUN-S5-CLI",
            "--round-id", "ROUND-S5-CLI",
            "--out-dir", str(out),
            "--timeout-ms", "15000",
        ], capture_output=True, text=True, encoding="utf-8", env=env, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr[:1000])
        report = json.loads(proc.stdout)
        self.assertEqual(report["schema"], "ego-browser-channel-report/1")
        self.assertEqual(report["channel_used"], "ego-browser")
        self.assertFalse(report["fallback"]["used"])
        self.assertTrue(report["ego"]["cleanup"]["verified"])
        self.assertTrue(report["ego"]["verification"]["object_matched"])
        self.assertTrue(report["ego"]["verification"]["evidence_verified"])
        trace = json.loads((out / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(trace["result"]["linked_target"], "项目乙")
        self.assertEqual(self.fixture.requests,
                         ["/questionnaires", "/questionnaires/Q-1002"])
        for forbidden in ("http://", "https://", "127.0.0.1", "C:\\"):
            self.assertNotIn(forbidden, proc.stdout)


if __name__ == "__main__":
    unittest.main()
