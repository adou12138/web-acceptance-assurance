"""激活 grant、幂等矩阵、(a)/(b) 交付、异常分级与会话隔离契约。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.wa_helpers import ROOT, make_sandbox

CORE_REL = "agents/web-acceptance-assurance.md"
RUNBOOK_REL = "references/runbook-gates.md"
SELFCHECK_REL = "references/self-check.md"
MARKER = "WAA_CORE_CONTEXT_V1"


def body(rel: str) -> str:
    text = (ROOT / rel).read_text(encoding="utf-8")
    if rel.startswith("agents/") and text.startswith("---"):
        text = text.split("---", 2)[2].lstrip("\n")
    return text


class ActivationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_sandbox()
        self.assertEqual(self.s.install().returncode, 0)
        self.grant = {"grant_source": "expert_picker", "grant_scope": "session",
                      "activation_grant": "granted"}

    def activate(self, session="S-1", grant=True, host="workbuddy", **extra):
        env = extra.pop("env", None)
        payload = {"session_id": session, "workspace": str(self.s.root),
                   "hook_event_name": "SessionStart"}
        if grant:
            payload.update(self.grant)
        payload.update(extra)
        return self.s.run("--host", host, "activate", payload=payload, env=env)

    def test_missing_or_invalid_grant_outputs_empty_context_and_zero(self):
        for payload in (
            {"session_id": "S-1", "workspace": str(self.s.root)},
            {"session_id": "S-1", "workspace": str(self.s.root),
             "activation_grant": "forged"},
            {"workspace": str(self.s.root), **self.grant},
        ):
            done = self.s.run("activate", payload=payload)
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stdout, b"")

    def test_external_business_workspace_without_core_files_still_activates(self):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="wa-business-") as td:
            business = Path(td) / "business"
            (business / "src").mkdir(parents=True)
            (business / "src" / "app.py").write_text("pass\n", encoding="utf-8")
            done = self.activate(workspace=str(business))
            self.assertEqual(done.returncode, 0,
                             done.stderr.decode("utf-8", "replace"))
            self.assertIn(MARKER, self.s.context(done))
            state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
            binding = [b for b in state["bindings"] if b["active"]][-1]
            self.assertEqual(binding["workspace"], str(business))

    def test_real_session_start_shape_without_cwd_uses_process_cwd(self):
        # 官方 SessionStart 输入无 cwd；进程 cwd 是当前项目目录。
        done = self.s.run("activate", payload={
            "session_id": "S-REAL", "transcript_path": "/tmp/x.jsonl",
            "permission_mode": "default", "hook_event_name": "SessionStart",
            "source": "startup", **self.grant})
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        self.assertIn("WAA_CORE_CONTEXT_V1", self.s.context(done))

    def test_real_workbuddy_hook_uses_official_root_and_project_dir(self):
        manifest = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        command = manifest["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertIn("${CODEBUDDY_PLUGIN_ROOT}", command)
        self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", command)
        with tempfile.TemporaryDirectory(prefix="wa-hook-project-") as td:
            business = Path(td) / "business"
            business.mkdir()
            env = dict(os.environ)
            env.update({
                "CODEBUDDY_PLUGIN_ROOT": str(ROOT),
                "CLAUDE_PLUGIN_ROOT": str(self.s.root / "must-not-win"),
                "CODEBUDDY_PROJECT_DIR": str(business),
                "WAA_STATE_FILE": str(self.s.state_file),
                "PYTHONPATH": str(ROOT),
            })
            payload = {"session_id": "S-HOOK", "source": "startup",
                       "hook_event_name": "SessionStart",
                       "activation_grant": "granted"}
            done = subprocess.run(
                [sys.executable, str(ROOT / "hooks" / "session_start.py")],
                input=json.dumps(payload).encode("utf-8"), capture_output=True,
                env=env, timeout=120)
            self.assertEqual(done.returncode, 0,
                             done.stderr.decode("utf-8", "replace"))
            envelope = json.loads(done.stdout.decode("utf-8"))
            self.assertIn(MARKER, envelope["hookSpecificOutput"]["additionalContext"])
            state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
            binding = [b for b in state["bindings"]
                       if b["session_id"] == "S-HOOK" and b["active"]][-1]
            self.assertEqual(Path(binding["workspace"]), business.resolve())

    def test_valid_grant_outputs_full_core_and_required_docs_envelope(self):
        done = self.activate()
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        envelope = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(envelope["hookSpecificOutput"]["hookEventName"], "SessionStart")
        raw = self.s.context(done)
        self.assertIn(MARKER, raw)
        self.assertIn(body(CORE_REL).strip(), raw)
        self.assertIn(body(RUNBOOK_REL).strip(), raw)
        self.assertIn(body(SELFCHECK_REL).strip(), raw)
        self.assertNotIn("GUIDE_BUDGET_EXCEEDED", raw)
        self.assertIn("core_context_sha256", raw)

    def test_repeat_unverified_outputs_again_with_disclosure(self):
        first = self.activate()
        second = self.activate()
        self.assertEqual(first.returncode, 0)
        self.assertEqual(second.returncode, 0)
        self.assertIn(MARKER, self.s.context(second))
        self.assertIn("persistence_unverified", self.s.context(second))

    def test_same_call_id_dedup_only_for_ephemeral_mode(self):
        # unverified 默认不去重，即使 call_id 相同也如实再输出。
        a = self.activate(call_id="call-1")
        b = self.activate(call_id="call-1")
        self.assertEqual(a.stdout, b.stdout)
        self.assertIn("call_id_missing", self.s.context(self.activate()))

    def test_grant_replacement_overwrites_binding_and_does_not_stack(self):
        self.activate()
        second = self.activate(activation_grant="granted", grant_id="grant-2")
        text = self.s.context(second)
        self.assertEqual(text.count(MARKER), 1)
        self.assertIn("grant_replaced", text)
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        bindings = state["bindings"]
        self.assertEqual(len([b for b in bindings if b["session_id"] == "S-1" and b["active"]]), 1)

    def test_resume_new_id_with_inherited_grant_does_not_silently_stack(self):
        self.activate(session="S-1")
        resumed = self.activate(session="S-2", resumed_from="S-1", grant_inherited=True)
        self.assertEqual(resumed.returncode, 0)
        # 新 session 是新绑定；不得把旧 session 的正文拼进同一份输出两次。
        self.assertEqual(self.s.context(resumed).count(MARKER), 1)
        report = json.loads(self.s.run("doctor", "--context").stdout.decode("utf-8"))
        self.assertIn("session_identity", report["context"])

    def test_artifact_only_switch_returns_zero_and_records_incomplete(self):
        host_file = self.s.root / "wa" / "adapters" / "workbuddy.yaml"
        text = host_file.read_text(encoding="utf-8")
        text = text.replace("max_injection_bytes: unknown", "max_injection_bytes: 1024")
        host_file.write_text(text, encoding="utf-8")
        self.s.install()
        done = self.activate()
        self.assertEqual(done.returncode, 0)
        out = self.s.context(done)
        self.assertIn("GUIDE_BUDGET_EXCEEDED", out)
        self.assertIn("artifact_complete", out)
        self.assertNotIn(body(RUNBOOK_REL)[:200], out)
        report = json.loads(self.s.run("doctor", "--context").stdout.decode("utf-8"))
        self.assertIn("core_context_incomplete", report["context"]["disclosures"])
        artifacts = list((self.s.state_file.parent / "artifacts").glob("*.json"))
        self.assertEqual(len(artifacts), 1)
        artifact_bytes = artifacts[0].read_bytes()
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        binding = [b for b in state["bindings"] if b["active"]][-1]
        delivery = binding["last_delivery"]
        self.assertEqual(delivery["artifact_sha256"],
                         hashlib.sha256(artifact_bytes).hexdigest())
        self.assertEqual(delivery["hash_basis"],
                         "rendered_artifact_with_envelope_bytes")
        self.assertFalse(delivery["resident_within_session"])
        self.assertFalse(delivery["persists_across_sessions"])
        # 落盘本身就是最终 envelope，而不是未包装正文。
        envelope = json.loads(artifact_bytes.decode("utf-8"))
        rendered = envelope["hookSpecificOutput"]["additionalContext"]
        self.assertIn(body(CORE_REL).strip(), rendered)
        self.assertIn(body(RUNBOOK_REL).strip(), rendered)
        self.assertIn(body(SELFCHECK_REL).strip(), rendered)
        self.assertNotIn("GUIDE_BUDGET_EXCEEDED", rendered)

    def test_recoverable_error_fail_open_empty_stdout_zero(self):
        done = self.s.run("activate", payload=["not", "an", "object"])
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, b"")

    def test_systematic_state_write_failure_records_fatal_and_exits_zero(self):
        # 把受管状态目录变成普通文件：追加 FATAL 与绑定都不可写。
        self.s.state_file.parent.mkdir(parents=True, exist_ok=True)
        blocker = self.s.state_file.parent / "blocked"
        blocker.write_text("x", encoding="utf-8")
        env = {"WAA_STATE_FILE": str(blocker / "install.json")}
        done = self.s.run(
            "activate", payload={"session_id": "S-1", "workspace": str(self.s.root),
                                 **self.grant}, env=env)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, b"")
        self.assertIn(b"FATAL", done.stderr)
        # doctor 自身不能因同一路径不可达而崩溃。
        doc = self.s.run("doctor", env=env)
        self.assertEqual(doc.returncode, 0)
        self.assertIn(b"state_file_unreachable", doc.stdout)

    def test_subagent_with_valid_grant_gets_only_list(self):
        done = self.activate(agent_type="subagent", subagent="Explore")
        self.assertEqual(done.returncode, 0)
        text = self.s.context(done)
        self.assertNotIn(body(CORE_REL).strip(), text)
        self.assertIn("wa guide --list", text)
        self.assertLessEqual(len(done.stdout), 4096)

    def test_resident_within_session_is_derived_and_not_readback(self):
        self.activate(call_id="resident-1")
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        binding = [b for b in state["bindings"]
                   if b["session_id"] == "S-1" and b["active"]][-1]
        delivery = binding["last_delivery"]
        self.assertTrue(delivery["resident_within_session"])
        self.assertIn("derived", delivery["resident_scope"])
        self.assertNotEqual(delivery["resident_within_session"], "verified")

    def test_session_binding_is_not_verified_by_simulation(self):
        _, report = self.s.json("doctor", "--context", "--all-hosts")
        self.assertEqual(report["context"]["wa_binding_logic"], "verified")
        self.assertEqual(report["context"]["multi_session_isolation"], "unverified")
        self.assertNotEqual(report["context"]["isolation_level"], "session_bound")


if __name__ == "__main__":
    unittest.main()
