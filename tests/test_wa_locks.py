"""双锁、安装原子性与签发前重算契约（v5.1 §2/§5/A6.7/A6.9）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import unittest

from tests.wa_helpers import ROOT, make_sandbox


class WaLockTests(unittest.TestCase):
    def setUp(self):
        self.s = make_sandbox()
        done = self.s.install()
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        self.state = json.loads(self.s.state_file.read_text(encoding="utf-8"))

    def test_install_writes_symmetric_expected_values_outside_whitelist(self):
        self.assertTrue(self.state["epoch"])
        self.assertNotEqual(self.state["expected_core_sha"], "")
        self.assertNotEqual(self.state["expected_wa_self_sha"], "")
        self.assertNotEqual(self.state["expected_core_sha"],
                            self.state["expected_wa_self_sha"])
        self.assertEqual(self.state["core_include"], ["agents/", "references/", "scripts/",
                                                       "skills/",
                                                       "bench/runtime-capabilities.json"])
        self.assertFalse(str(self.s.state_file).startswith(str(self.s.root / "wa")))

    def test_doctor_reports_locks_ok(self):
        done, report = self.s.json("doctor")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(report["locks"]["core"]["status"], "ok")
        self.assertEqual(report["locks"]["wa"]["status"], "ok")

    def test_core_tamper_requires_reinstall_and_discloses_stale(self):
        target = self.s.root / "references" / "methodology.md"
        target.write_text(target.read_text(encoding="utf-8") + "\n<!-- tamper -->\n",
                          encoding="utf-8")
        done, report = self.s.json("doctor")
        self.assertEqual(report["locks"]["core"]["status"], "mismatch")
        self.assertIn("expected_sha_stale", report["locks"]["core"]["codes"])
        # verdict 在任何 gate 调用前拒绝，且不创建输出文件。
        out = self.s.root / "findings-signed.json"
        bad = self.s.run("verdict", "--state", str(self.s.root / "no-state.json"),
                         "--findings", str(self.s.root / "no-findings.json"),
                         "--ledger", str(self.s.root / "no-ledger.json"),
                         "--out", str(out))
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(out.exists())
        refusal = (bad.stdout + bad.stderr).decode("utf-8", "replace")
        self.assertIn("expected_sha_stale", refusal)

    def test_wa_tamper_also_blocks_verdict(self):
        target = self.s.root / "wa" / "guide.py"
        target.write_text(target.read_text(encoding="utf-8") + "\n# tamper\n",
                          encoding="utf-8")
        done, report = self.s.json("doctor")
        self.assertEqual(report["locks"]["wa"]["status"], "mismatch")
        self.assertGreaterEqual(report["locks"]["wa"]["files"], 10)
        bad = self.s.run("verdict", "--state", "x", "--findings", "y",
                         "--ledger", "z", "--out", "out.json")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn(b"expected_sha_stale", bad.stdout)
        self.assertFalse((self.s.root / "out.json").exists())

    def test_wa_lock_covers_every_production_module_and_adapter(self):
        from wa.locks import content_tree_hash
        _, files = content_tree_hash(self.s.root, "wa")
        rels = set(files)
        for name in ("__main__.py", "activation.py", "doctor.py", "guide.py",
                     "hosts.py", "locks.py", "registry.yaml", "verdict.py",
                     "adapters/workbuddy.yaml", "tools/gen_registry.py"):
            self.assertIn(f"wa/{name}", rels)
        self.assertFalse(any("__pycache__" in x for x in rels))

    def test_reinstall_refreshes_epoch_without_rewriting_old_conclusions(self):
        old_epoch = self.state["epoch"]
        target = self.s.root / "references" / "methodology.md"
        target.write_text(target.read_text(encoding="utf-8") + "\n<!-- v2 -->\n",
                          encoding="utf-8")
        done = self.s.install()
        self.assertEqual(done.returncode, 0)
        new_state = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        self.assertNotEqual(new_state["epoch"], old_epoch)
        self.assertEqual(new_state["previous_epochs"][0]["epoch"], old_epoch)
        self.assertIn("fatal_records", new_state)

    def test_missing_install_is_disclosed(self):
        self.s.state_file.unlink()
        done, report = self.s.json("doctor")
        self.assertEqual(done.returncode, 0)
        self.assertTrue(report["install_missing"])
        self.assertEqual(report["status"], "install_missing")
        bad = self.s.run("verdict", "--state", "x", "--findings", "y",
                         "--ledger", "z", "--out", "out.json")
        self.assertNotEqual(bad.returncode, 0)

    def test_state_write_is_single_atomic_replace_and_concurrent_safe(self):
        # 并发 install 不得留下半截 JSON；最后一次写入必须是完整、可解析状态。
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.s.install(), range(4)))
        self.assertTrue(all(x.returncode == 0 for x in results))
        payload = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        self.assertIn("expected_core_sha", payload)
        leftovers = list(self.s.state_file.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_epoch_is_not_in_whitelist(self):
        from wa import locks
        self.assertFalse(locks.is_whitelisted_path("wa/install_epoch"))
        self.assertFalse(locks.is_whitelisted_path("wa/state.json"))


if __name__ == "__main__":
    unittest.main()
