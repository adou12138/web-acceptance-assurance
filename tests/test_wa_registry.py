"""35 条 A 层参数契约、黄金样本与 AST 扫描边界。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import unittest

from tests.wa_helpers import ROOT, make_sandbox

REQUIRED = {"argv_contract", "cwd_base", "output_target", "exit_codes",
            "cli_confirm_flags", "state_confirm_fields", "effect_class",
            "volatile_fields"}


class RegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from wa.registry import load_registry
        cls.registry = load_registry(ROOT)
        cls.by_cmd = {x["cmd"]: x for x in cls.registry["a_commands"]}

    def test_exactly_35_passthrough_commands_and_four_libraries(self):
        self.assertEqual(len(self.by_cmd), 35)
        self.assertEqual(set(self.registry["b_libraries"]),
                         {"amendment_class", "design_fingerprint",
                          "iteration_delta", "state_fingerprint"})
        self.assertEqual(self.registry["c_host_executed"],
                         ["browser_observer.js", "ui_measure.js"])
        self.assertTrue(self.registry["d_resources"]["mutations"]["never_dispatch"])

    def test_every_entry_has_required_semantic_fields(self):
        for cmd, entry in self.by_cmd.items():
            self.assertTrue(REQUIRED <= set(entry), f"{cmd} 缺 {REQUIRED - set(entry)}")
            self.assertEqual(entry["exit_codes"], "passthrough")
            self.assertEqual(entry["wa_forwarding"], "passthrough")
            self.assertIn(entry["cwd_base"], {"repo_root", "workspace", "caller_cwd"})
            self.assertIn(entry["effect_class"], {"read_only", "writes_state"})
            self.assertIsInstance(entry["volatile_fields"], list)
            self.assertTrue((ROOT / entry["script"]).is_file())

    def test_golden_argparse_facts(self):
        self.assertEqual(len(self._subcommands("phase_gate")), 16)
        self.assertEqual(set(self._subcommands("execution_ledger")),
                         {"init", "begin", "finish", "summary", "begin-batch",
                          "record-batch"})
        resume = [c for c, e in self.by_cmd.items()
                  if "--resume-after-human" in e["argv_contract"]]
        self.assertEqual(resume, ["exploration_runner"])
        workspace = [c for c, e in self.by_cmd.items()
                     if "--workspace" in e["argv_contract"]]
        self.assertEqual(set(workspace), {"delivery_bundle", "gap_view", "oracle_cross"})
        self.assertNotIn("--out", self.by_cmd["attack_coverage"]["argv_contract"])

    def _subcommands(self, cmd):
        tree = ast.parse((ROOT / self.by_cmd[cmd]["script"]).read_text(encoding="utf-8"))
        found = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_parser" and node.args):
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append(arg.value)
            elif isinstance(arg, ast.Name) and arg.id == "command":
                # execution_ledger 用 for command in (...) 循环注册。
                for parent in ast.walk(tree):
                    if (isinstance(parent, ast.For)
                            and isinstance(parent.target, ast.Name)
                            and parent.target.id == "command"):
                        if isinstance(parent.iter, (ast.Tuple, ast.List)):
                            found.extend(x.value for x in parent.iter.elts
                                         if isinstance(x, ast.Constant))
        return sorted(set(found))

    def test_generator_refuses_drift(self):
        from wa.tools.gen_registry import scan
        # 扫描只允许在显式 install / --check-registry 中调用；直接调用返回草稿事实。
        facts = scan(ROOT)
        self.assertEqual(len(facts), 35)

    def test_verdict_does_not_rescan_ast(self):
        import inspect
        from wa import verdict
        source = inspect.getsource(verdict)
        self.assertNotIn("gen_registry", source)
        self.assertNotIn("ast.parse", source)

    def test_read_only_with_volatile_fields_is_disclosed(self):
        from wa.registry import effect_suspects
        suspects = effect_suspects(self.registry["a_commands"])
        for entry in suspects:
            self.assertEqual(entry["effect_class"], "read_only")
            self.assertTrue(entry["volatile_fields"])


if __name__ == "__main__":
    unittest.main()
