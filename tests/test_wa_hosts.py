"""7 宿主名册、workbuddy 首发字段、全局泄漏与 P0 升格纪律。"""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from tests.wa_helpers import ROOT, make_sandbox

FULL_FIELDS = {
    "host", "expected_values_ref", "install_command", "context_budget",
    "max_injection_bytes", "capability", "session", "trust_level",
    "expected_anchor", "disclosure", "core_context", "activation_mechanism",
    "activation_grant_source", "grant_scope", "grant_trust",
    "activation_reentrant", "reentry_trigger", "session_identity_contract",
    "activation_output_format", "isolation_level", "injection_fidelity",
    "injection_persistence", "channel_declaration_ref", "docs_status",
    "impl_status", "runtime_status", "multi_session_isolation",
    "activation_exit_contract", "activation_command", "wa_forwarding",
    "gate_mode", "confirm_params", "discovery_autonomy",
}


class HostContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from wa.hosts import load_hosts
        cls.hosts = load_hosts(ROOT)

    def test_roster_and_aliases_v51(self):
        self.assertEqual(self.hosts["host_order"],
                         ["trae", "hermes", "workbuddy", "dsh", "codex", "pi",
                          "doubao_work"])
        self.assertEqual(self.hosts["aliases"]["trea"], "trae")
        self.assertEqual(self.hosts["aliases"]["hernes"], "hermes")
        self.assertEqual(self.hosts["aliases"]["harness"], "dsh")
        self.assertEqual(self.hosts["aliases"]["豆包工作"], "doubao_work")

    def test_only_workbuddy_is_first_release(self):
        for name, host in self.hosts["hosts"].items():
            if name == "workbuddy":
                self.assertFalse(host["deferred"])
                self.assertTrue(FULL_FIELDS <= set(host), FULL_FIELDS - set(host))
                self.assertEqual(host["wa_forwarding"], "passthrough")
                self.assertEqual(host["gate_mode"], "no_default")
                self.assertEqual(host["confirm_params"], "passthrough_only")
                self.assertEqual(host["discovery_autonomy"], "full")
                identity = host["session_identity_contract"]
                self.assertTrue(any("resume" in key for key in identity))
                self.assertTrue(any("fork" in key for key in identity))
            else:
                self.assertTrue(host["deferred"], name)

    def test_p0_before_real_measurement_keeps_pending_values(self):
        wb = self.hosts["hosts"]["workbuddy"]
        self.assertEqual(wb["grant_scope"], "pending")
        self.assertEqual(wb["isolation_level"], "unverified")
        self.assertEqual(wb["injection_persistence"], "unverified")
        self.assertEqual(wb["multi_session_isolation"], "unverified")
        self.assertEqual(wb["wa_binding_logic"], "simulated_only")
        self.assertEqual(wb["reentry_trigger"], "pending")
        self.assertEqual(wb["impl_status"], "pending")
        self.assertEqual(wb["runtime_status"], "unverified")
        self.assertNotEqual(wb["docs_status"], "pending")

    def test_no_exploration_budget_fields(self):
        forbidden = {"exploration_budget", "probe_budget", "max_probes",
                     "attack_budget", "discovery_budget"}

        def walk(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    self.assertNotIn(key, forbidden)
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        for host in self.hosts["hosts"].values():
            walk(host)

    def test_doctor_all_hosts_labels(self):
        s = make_sandbox()
        self.assertEqual(s.install().returncode, 0)
        done, report = s.json("doctor", "--context", "--all-hosts")
        self.assertEqual(done.returncode, 0)
        labels = {x["host"]: x["label"] for x in report["context"]["hosts"]}
        self.assertEqual(labels["workbuddy"], "[PENDING_P0]")
        for name in ("trae", "hermes", "dsh", "codex", "pi", "doubao_work"):
            self.assertEqual(labels[name], "[DEFERRED]")

    def test_doctor_discloses_eol_notice_without_changing_status(self):
        """eol_notice 只披露工作区行尾，不参与锁判定与退出码。"""
        s = make_sandbox()
        self.assertEqual(s.install().returncode, 0)
        done, report = s.json("doctor")
        self.assertEqual(done.returncode, 0)
        notice = report["eol_notice"]
        self.assertEqual(notice["scope"], "core+wa")
        self.assertGreaterEqual(notice["files"], notice["crlf_files"])
        self.assertIn(report["status"], {"ok", "expected_sha_stale"})
        if notice["crlf_files"]:
            self.assertIn("hint", notice)

    def test_deferred_hosts_have_registration_skeletons(self):
        """6 家 deferred 宿主均有注册骨架，且不得提前转正（A5.1 不破）。"""
        s = make_sandbox()
        self.assertEqual(s.install().returncode, 0)
        done, report = s.json("doctor")
        self.assertEqual(done.returncode, 0)
        skeletons = report["registration_skeletons"]
        self.assertEqual(set(skeletons),
                         {"trae", "codex", "pi", "hermes", "dsh", "doubao_work"})
        for host, item in skeletons.items():
            self.assertTrue(item["deferred"], f"{host} 必须保持 deferred")
            self.assertEqual(item["template_status"], "not_a_manifest")
        # Hermes 契约由用户提供，骨架不得臆造
        self.assertEqual(skeletons["hermes"]["contract_status"],
                         "pending_user_supplied")
        # 骨架披露不改变 doctor 结论
        self.assertEqual(report["status"], "ok")

    def test_chinese_alias_and_windows_utf8_paths(self):
        import json
        s = make_sandbox()
        self.assertEqual(s.install().returncode, 0)
        done = s.run("--host", "豆包工作", "doctor")
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        report = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(report["status"], "ok")
        from wa.hosts import normalize_host
        self.assertEqual(normalize_host("trea"), "trae")
        self.assertEqual(normalize_host("hernes"), "hermes")
        self.assertEqual(normalize_host("harness"), "dsh")

    def test_gitattributes_exists_for_cross_platform_line_endings(self):
        """方案 §2 前置保障：.gitattributes 统一 eol=lf，rb 哈希跨机器一致。"""
        root = Path(__file__).resolve().parents[1]
        ga = root / ".gitattributes"
        self.assertTrue(ga.is_file(), ".gitattributes 应存在以保障 rb 哈希跨机器对齐")
        content = ga.read_text(encoding="utf-8")
        self.assertIn("eol=lf", content, ".gitattributes 必须声明 text=auto eol=lf")

    def test_rb_hash_reports_crlf_vs_lf_as_different(self):
        """§2 原文：rb 原始字节哈希，不做运行时 CRLF 归一——checkout 差异如实报漂移。

        跨机器一致性由仓库根 .gitattributes（eol=lf）在 Git 层前置保障，
        运行时哈希层只做诚实字节比对。
        """
        from wa.locks import content_tree_hash, file_bytes
        import tempfile
        from pathlib import Path as P
        with tempfile.TemporaryDirectory(prefix="wa-rb-hash-") as td:
            td = P(td)
            (td / "agents").mkdir()
            (td / "agents" / "test.md").write_bytes(b"hello\nworld")
            h1, _ = content_tree_hash(td, "core")
            (td / "agents" / "test.md").write_bytes(b"hello\r\nworld")
            h2, _ = content_tree_hash(td, "core")
            self.assertNotEqual(h1, h2,
                                "rb 哈希应区分 LF vs CRLF；跨机器一致性由 .gitattributes 前置保障")
            # rb 原始字节：我写的是 CRLF，读到的就应该是 CRLF
            self.assertIn(b"\r\n", file_bytes(td / "agents" / "test.md"),
                          "rb 哈希应如实反映磁盘字节；归一职责在 Git 层（.gitattributes）")

    def test_no_global_leak_blacklist_hit_fails(self):
        s = make_sandbox()
        home = s.root.parent / "fake-home"
        target = home / ".trae" / "rules" / "global.md"
        target.parent.mkdir(parents=True)
        target.write_text("WAA_CORE_CONTEXT_V1 人格正文", encoding="utf-8")
        done = s.run("doctor", "--no-global-leak", "--global-root", str(home))
        self.assertEqual(done.returncode, 1)
        self.assertIn(b"global_context_leak", done.stdout)
        target.unlink()
        clean = s.run("doctor", "--no-global-leak", "--global-root", str(home))
        self.assertEqual(clean.returncode, 0, clean.stdout.decode("utf-8", "replace"))

    def test_project_agents_md_cannot_carry_persona(self):
        s = make_sandbox()
        (s.root / "AGENTS.md").write_text("WAA_CORE_CONTEXT_V1 人格正文", encoding="utf-8")
        done = s.run("doctor", "--no-global-leak", "--global-root",
                     str(s.root.parent / "empty-home"))
        self.assertEqual(done.returncode, 1)


if __name__ == "__main__":
    unittest.main()
