"""指南四层交付、索引同源与能力薄封装契约（v5.1 §4/A5.6/A6.2）。"""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from tests.wa_helpers import ROOT, make_sandbox
from tests.test_wa_activation import body


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.s = make_sandbox()
        self.assertEqual(self.s.install().returncode, 0)

    def test_no_arg_first_delivery_contains_core_and_two_required_docs(self):
        done = self.s.run("guide")
        self.assertEqual(done.returncode, 0)
        text = done.stdout.decode("utf-8")
        for rel in ("agents/web-acceptance-assurance.md",
                    "references/runbook-gates.md", "references/self-check.md"):
            self.assertIn(body(rel).strip(), text)
        self.assertNotIn("GUIDE_BUDGET_EXCEEDED", text)

    def test_section_output_has_source_and_core_sha(self):
        done = self.s.run("guide", "--section=methodology")
        self.assertEqual(done.returncode, 0)
        text = done.stdout.decode("utf-8")
        self.assertIn("references/methodology.md", text)
        self.assertIn("core_sha256:", text)
        self.assertIn(body("references/methodology.md").strip(), text)

    def test_list_is_small_and_routes_are_same_source(self):
        done = self.s.run("guide", "--list")
        self.assertEqual(done.returncode, 0)
        self.assertLessEqual(len(done.stdout), 4096)
        _, listed = self.s.json("guide", "--list", "--json")
        from wa.guide import routing_sources
        expected = routing_sources(self.s.root)
        self.assertEqual(set(listed["anchor_paths"]), set(expected["anchor_paths"]))
        self.assertEqual(set(listed["route_ids"]), set(expected["route_ids"]))
        self.assertEqual(set(listed["sections"]),
                         {p.stem for p in (self.s.root / "references").glob("*.md")})
        # A5.6：references 全集都必须在主提示词按需表或明确的补充读取段中
        # 有路由；锚点不得指向不存在文件；route-prompts 每条都有判路描述。
        self.assertEqual(listed["unindexed_references"], [])
        self.assertEqual(listed["missing_anchor_files"], [])
        self.assertTrue(listed["route_expected_paths_nonempty"])
        # --list 的每个 section 名都必须能真实渲染，不能只是孤儿列表项。
        for section in listed["sections"]:
            rendered = self.s.run("guide", f"--section={section}")
            self.assertEqual(rendered.returncode, 0, section)
            self.assertIn(b"core_sha256:", rendered.stdout)

    def test_all_out_does_not_embed_skill_sources(self):
        out = self.s.root / "all-methodology.md"
        done = self.s.run("guide", "--all", "--out", str(out))
        self.assertEqual(done.returncode, 0)
        text = out.read_text(encoding="utf-8")
        self.assertIn(body("references/methodology.md").strip(), text)
        skill = ROOT / "skills" / "api-test" / "SKILL.md"
        self.assertNotIn(skill.read_text(encoding="utf-8")[:500], text)

    def test_capabilities_wrapper_does_not_probe_at_import(self):
        code = (
            "import sys; import wa.capabilities; "
            "assert 'scripts.runtime_probe' not in sys.modules "
            "and 'runtime_probe' not in sys.modules; print('ok')"
        )
        import os, subprocess, sys
        env = dict(os.environ, PYTHONPATH=str(self.s.root))
        done = subprocess.run([sys.executable, "-c", code], cwd=self.s.root,
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))

    def test_capabilities_explicit_call_has_five_states(self):
        _, report = self.s.json("capabilities")
        self.assertEqual(set(report["channels"]),
                         {"http_contract", "browser_selfhost", "browser_mcp",
                          "auth_state", "design_data"})
        for channel in report["channels"].values():
            self.assertIn(channel["state"], {"available", "missing", "unprobed"})
            self.assertIn("recovery", channel)


if __name__ == "__main__":
    unittest.main()
