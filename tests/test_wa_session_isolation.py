"""A5.3/A5.4/A5.5/A6.5：模拟差分只授绑定逻辑，不授真机隔离。"""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from tests.wa_helpers import make_sandbox


class SessionIsolationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_sandbox()
        self.assertEqual(self.s.install().returncode, 0)

    def grant(self, session, **extra):
        payload = {"session_id": session, "workspace": str(self.s.root),
                   "activation_grant": "granted", "grant_source": "expert_picker",
                   "grant_scope": "session", **extra}
        return self.s.run("activate", payload=payload)

    def test_two_simulated_sessions_have_independent_bindings(self):
        a = self.grant("SESSION-A")
        b = self.grant("SESSION-B")
        self.assertEqual(a.returncode, b.returncode, 0)
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        active = [x for x in state["bindings"] if x["active"]]
        self.assertEqual({x["session_id"] for x in active},
                         {"SESSION-A", "SESSION-B"})
        # 模拟通过只代表绑定算法；不得写 multi_session_isolation=verified。
        _, report = self.s.json("doctor", "--context")
        self.assertEqual(report["context"]["wa_binding_logic"], "verified")
        self.assertEqual(report["context"]["multi_session_isolation"], "unverified")

    def test_same_session_new_workspace_does_not_reuse_delivery_binding(self):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="wa-workspace-switch-") as td:
            other = str(Path(td) / "other-business")
            first = self.grant("REUSED", workspace=str(self.s.root))
            self.assertEqual(first.returncode, 0)
            second = self.grant("REUSED", workspace=other)
            self.assertEqual(second.returncode, 0)
            state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
            active = [b for b in state["bindings"]
                      if b["session_id"] == "REUSED" and b.get("active")]
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["workspace"], other)
            old = [b for b in state["bindings"]
                   if b["session_id"] == "REUSED" and not b.get("active")]
            self.assertTrue(old)
            self.assertTrue(all(b.get("replacement_reason") == "workspace_changed"
                                for b in old))

    def test_concurrent_activations_do_not_lose_session_bindings(self):
        import concurrent.futures
        sessions = [f"CONCURRENT-{i}" for i in range(6)]

        def activate(session):
            return self.grant(session, call_id=session)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(activate, sessions))
        for done in results:
            self.assertEqual(done.returncode, 0,
                             done.stderr.decode("utf-8", "replace")[:1000])
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        active = [x for x in state["bindings"] if x.get("active")]
        self.assertEqual({x["session_id"] for x in active}, set(sessions))

    def test_ephemeral_per_call_matrix_parameterized(self):
        host_file = self.s.root / "wa" / "adapters" / "workbuddy.yaml"
        text = host_file.read_text(encoding="utf-8").replace(
            "injection_persistence: unverified", "injection_persistence: ephemeral_per_call")
        host_file.write_text(text, encoding="utf-8")
        self.s.install()
        first = self.grant("S", call_id="c1")
        second = self.grant("S", call_id="c1")
        third = self.grant("S", call_id="c2")
        self.assertIn("WAA_CORE_CONTEXT_V1", self.s.context(first))
        self.assertEqual(second.stdout, b"")  # 同 call_id 视为同一次调用，去重
        self.assertIn(b"call_id_duplicate", second.stderr + second.stdout)
        self.assertIn("WAA_CORE_CONTEXT_V1", self.s.context(third))  # 新 call 正常再输出

    def test_accumulating_second_call_outputs_empty(self):
        host_file = self.s.root / "wa" / "adapters" / "workbuddy.yaml"
        text = host_file.read_text(encoding="utf-8").replace(
            "injection_persistence: unverified", "injection_persistence: accumulating")
        host_file.write_text(text, encoding="utf-8")
        self.s.install()
        self.assertIn("WAA_CORE_CONTEXT_V1", self.s.context(self.grant("S")))
        second = self.grant("S")
        self.assertEqual(second.returncode, 0)
        self.assertEqual(second.stdout, b"")
        # 换 grant 属于显式重新选择，必须重新注入。
        replaced = self.grant("S", grant_id="new-grant")
        self.assertIn("WAA_CORE_CONTEXT_V1", self.s.context(replaced))
        self.assertIn("grant_replaced", self.s.context(replaced))

    def test_codex_subagent_positive_gate_even_with_valid_grant(self):
        # 直接按 codex 策略构造事件；deferred 不改变安全正面门禁。
        done = self.s.run("--host", "codex", "activate", payload={
            "session_id": "S", "workspace": str(self.s.root),
            "activation_grant": "granted", "grant_source": "session_meta",
            "agent_type": "subagent"})
        self.assertEqual(done.returncode, 0)
        text = json.loads(done.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("# Web 新需求测试专家", text)
        self.assertLessEqual(len(text.encode("utf-8")), 4096)


if __name__ == "__main__":
    unittest.main()
