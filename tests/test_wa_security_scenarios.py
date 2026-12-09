"""A6.5/A6.6/A6.8：伪造、篡改、幂等、核心目标零损失。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

from tests.wa_helpers import ROOT, make_sandbox

FROZEN_SIX = [
    "scripts/phase_gate.py",
    "scripts/attack_coverage.py",
    "scripts/exploration_runner.py",
    "scripts/exploration_state.py",
    "scripts/gap_view.py",
    "scripts/execution_ledger.py",
]
DISCOVERY_SCRIPTS = [
    "adversarial_data", "adversarial_gate", "assertion_mutation", "blind_eval",
    "case_data", "challenge_summary", "change_impact", "control_traversal",
    "copy_consistency", "coverage_matrix", "delivery_ledger_binding", "eval_cases",
    "finding_summary", "input_inventory", "legacy_scan", "observation_bridge",
    "observation_to_lead", "oracle_cross", "pairwise", "perf_matrix", "probe_kit",
    "rework_plans", "runtime_probe", "state_matrix", "ui_metrics", "variant_leads",
]


class SecurityScenarioTests(unittest.TestCase):
    def setUp(self):
        self.s = make_sandbox()
        self.assertEqual(self.s.install().returncode, 0)

    def test_forged_hook_env_does_not_upgrade_trust(self):
        done = self.s.run("verdict", "--state", "x", "--findings", "y",
                          "--ledger", "z", "--out", "o.json",
                          env={"WA_APPROVER_EVIDENCE": "forged"})
        self.assertNotEqual(done.returncode, 0)  # 先被双锁/输入拒绝
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        self.assertFalse(state["expected_anchor"]["verified"])

    def test_modified_registry_without_reinstall_blocks_verdict(self):
        path = self.s.root / "wa" / "registry.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "\n# forged\n",
                        encoding="utf-8")
        done = self.s.run("verdict", "--state", "x", "--findings", "y",
                          "--ledger", "z", "--out", "o.json")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.s.root / "o.json").exists())

    def test_old_epoch_conclusions_not_rewritten_on_reinstall(self):
        signed = self.s.root / "old-signed.json"
        signed.write_text(json.dumps({"wa_sign": {"install_epoch": "old"}}),
                          encoding="utf-8")
        before = signed.read_bytes()
        self.s.install()
        self.assertEqual(signed.read_bytes(), before)

    def test_fatal_records_survive_reinstall_and_do_not_block(self):
        state_path = self.s.state_file
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["fatal_records"].append({"summary": "boom", "at": "test"})
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.s.install()
        new_state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(new_state["fatal_records"][-1]["summary"], "boom")
        _, report = self.s.json("doctor")
        self.assertEqual(report["fatal_records"][-1]["summary"], "boom")

    def test_concurrent_activation_keeps_valid_json(self):
        import concurrent.futures
        payload_base = {"workspace": str(self.s.root), "activation_grant": "granted"}

        def one(i):
            return self.s.run("activate", payload={
                **payload_base, "session_id": f"S-{i % 3}", "call_id": f"C-{i}"})

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(one, range(6)))
        for done in results:
            self.assertEqual(done.returncode, 0, done.stderr[:500])
            if done.stdout:
                envelope = json.loads(done.stdout.decode("utf-8"))
                self.assertIn("additionalContext",
                              envelope["hookSpecificOutput"])
        state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        self.assertLessEqual(len([b for b in state["bindings"] if b["active"]]), 3)

    def test_frozen_scripts_match_baseline_commit_bytes(self):
        """与实施前 HEAD 对比：本任务不得修改六份关键脚本与其余 A 层。"""
        import subprocess
        for rel in FROZEN_SIX + [f"scripts/{x}.py" for x in DISCOVERY_SCRIPTS]:
            base = subprocess.run(["git", "rev-parse", f"HEAD:{rel}"], cwd=ROOT,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8")
            if base.returncode != 0:
                self.skipTest(f"基线无 {rel}（非 git 发布包）")
            current = subprocess.run(["git", "hash-object", rel], cwd=ROOT,
                                     stdout=subprocess.PIPE, check=True,
                                     text=True, encoding="utf-8").stdout.strip()
            self.assertEqual(current, base.stdout.strip(),
                             f"上游脚本被修改：{rel}")

    def test_no_new_discovery_budget_or_stop_fields(self):
        forbidden = ["budget_exhausted", "max_probes", "probe_budget",
                     "discovery_budget", "stop_when", "verdict_ceiling_override"]
        for path in (ROOT / "wa").rglob("*.py"):
            if "tools" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for field in forbidden:
                self.assertNotIn(field, text, f"{path}: {field}")

    def test_any_wa_include_tamper_blocks_before_gate_and_writes_nothing(self):
        targets = [p for p in (self.s.root / "wa").rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts
                   and p.suffix in {".py", ".yaml"}]
        # 每个生产文件逐一篡改；每次都从干净沙箱重置期望，避免叠加。
        for target in targets:
            with self.subTest(file=target.relative_to(self.s.root).as_posix()):
                original = target.read_bytes()
                try:
                    if target.suffix == ".py":
                        target.write_bytes(original + b"\n# mutation\n")
                    else:
                        target.write_bytes(original + b"\n# mutation\n")
                    out = self.s.root / "must-not-exist.json"
                    done = self.s.run("verdict", "--state", "x", "--findings", "y",
                                      "--ledger", "z", "--out", str(out))
                    self.assertNotEqual(done.returncode, 0)
                    refusal = (done.stdout + done.stderr).decode("utf-8", "replace")
                    self.assertIn("expected_sha_stale", refusal)
                    self.assertFalse(out.exists())
                finally:
                    target.write_bytes(original)

    def test_injection_failure_does_not_reduce_discovery_outputs(self):
        # 同一非空事件输入下，未激活、完整激活、artifact 降级都必须生成同样
        # 数量与内容的候选；wa 不在 A 层链路上，不能因注入失败剪枝。
        import subprocess, sys, os
        from tests.test_exploration_runner import chain
        events = [
            {"kind": "BEGIN", "attempt_id": "A1", "case_id": "TC-1",
             "intended_action": "打上界"},
            {"kind": "FINISH", "attempt_id": "A1", "case_id": "TC-1",
             "status": "FAIL", "seq": 2, "surf_id": "SURF-01", "adv_id": "ADV-01",
             "evidence": [{"path": "/e/a.png", "sha256": "a" * 64}],
             "actual_inputs": [{"field": "name", "value": "A" * 21}]},
        ]
        events_path = self.s.root / "events.jsonl"
        events_path.write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in chain(events)),
            encoding="utf-8")
        results = []
        for mode in ("unactivated", "full", "artifact"):
            if mode != "unactivated":
                if mode == "artifact":
                    state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
                    wb = state  # 仅用于确保状态可写；宿主上限在下方临时配置修改
                    host_path = self.s.root / "wa" / "adapters" / "workbuddy.yaml"
                    host_text = host_path.read_text(encoding="utf-8")
                    host_path.write_text(
                        host_text.replace("max_injection_bytes: unknown",
                                          "max_injection_bytes: 1024"),
                        encoding="utf-8")
                    # host.yaml 属于 wa_include，改后必须重跑 install 才能激活。
                    self.assertEqual(self.s.install().returncode, 0)
                done = self.s.run("activate", payload={
                    "session_id": f"DISC-{mode}", "workspace": str(self.s.root),
                    "activation_grant": "granted"})
                self.assertEqual(done.returncode, 0)
            out = self.s.root / f"leads-{mode}.json"
            run = self.s.run("variant_leads", "--events", str(events_path),
                             "--out", str(out))
            self.assertEqual(run.returncode, 0,
                             run.stderr.decode("utf-8", "replace")[:2000])
            payload = json.loads(out.read_text(encoding="utf-8"))
            leads = payload.get("leads") if isinstance(payload, dict) else payload
            if leads is None and isinstance(payload, dict) and payload.get("kind"):
                leads = [payload]
            self.assertGreaterEqual(len(leads or []), 1, payload)

            def strip_volatile(value):
                if isinstance(value, dict):
                    return {k: strip_volatile(v) for k, v in value.items()
                            if k != "generated_at"}
                if isinstance(value, list):
                    return [strip_volatile(v) for v in value]
                return value

            results.append((run.returncode, run.stdout, run.stderr,
                             strip_volatile(payload)))
        self.assertEqual(results[0][0], results[1][0])
        self.assertEqual(results[0][3], results[1][3])
        self.assertEqual(results[0][3], results[2][3])

    def test_verdict_is_not_registered_as_mcp_or_js(self):
        # 本仓没有 MCP 注册文件；明确不存在把 verdict 暴露为工具的清单。
        for path in (ROOT / "wa").rglob("*"):
            if path.is_file() and path.suffix in {".json", ".yaml", ".py"}:
                text = path.read_text(encoding="utf-8")
                self.assertNotIn('"mcp_tool": "wa_verdict"', text)


if __name__ == "__main__":
    unittest.main()
