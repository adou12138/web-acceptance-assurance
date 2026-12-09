"""35 条 A 层转发对拍。

判据：同一输入、cwd 一致、独立快照；read_only 比 rc/stderr/stdout 字节，
writes_state 比 rc/stderr 并剔除 registry 登记的易变字段后比较 stdout 与落盘。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.wa_helpers import ROOT

HELP_ARGS = {
    "phase_gate": ["status", "--help"],
    "execution_ledger": ["summary", "--help"],
    "case_data": ["validate", "--help"],
    "probe_kit": ["list", "--help"],
    "blind_eval": ["score", "--help"],
    "rework_plans": ["plan", "--help"],
}


def help_args(cmd: str):
    return HELP_ARGS.get(cmd, ["--help"])


class PassthroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from wa.registry import load_registry
        cls.entries = load_registry(ROOT)["a_commands"]

    def _snapshot(self, tmp: Path, name: str) -> Path:
        target = tmp / name
        target.mkdir()
        shutil.copytree(ROOT / "scripts", target / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "wa", target / "wa",
                        ignore=shutil.ignore_patterns("__pycache__"))
        return target

    def _run(self, root: Path, cmd: str, argv, via_wa: bool, cwd: Path | None = None):
        env = dict(os.environ, PYTHONPATH=str(root), PYTHONIOENCODING="utf-8")
        if via_wa:
            command = [sys.executable, "-m", "wa", cmd, *argv]
        else:
            command = [sys.executable, str(root / "scripts" / f"{cmd}.py"), *argv]
        return subprocess.run(command, cwd=str(cwd or root), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, timeout=90)

    def test_relative_paths_resolve_from_caller_cwd_not_plugin_root(self):
        with tempfile.TemporaryDirectory(prefix="wa-cwd-") as td:
            root = self._snapshot(Path(td), "plugin")
            work = Path(td) / "business"
            work.mkdir()
            # 非法但可解析的最小 JSON：两条路径都应在 caller cwd 找到它，
            # 并返回同一校验错误；若 wa 把 cwd 改到 root，则会变成“文件不存在”。
            (work / "case.json").write_text("{}", encoding="utf-8")
            argv = ["validate", "case.json"]
            direct = self._run(root, "case_data", argv, False, cwd=work)
            forwarded = self._run(root, "case_data", argv, True, cwd=work)
            self.assertEqual(direct.returncode, forwarded.returncode)
            self.assertEqual(direct.stdout, forwarded.stdout)
            self.assertEqual(direct.stderr, forwarded.stderr)
            self.assertNotIn(b"not found", forwarded.stderr.lower())

    def test_help_path_is_byte_identical_for_all_35(self):
        # 所有 A 层都有无副作用的帮助路径；这是 35/35 真实 argv 透传的最低成本对拍。
        with tempfile.TemporaryDirectory(prefix="wa-pass-") as td:
            for entry in self.entries:
                cmd = entry["cmd"]
                with self.subTest(cmd=cmd):
                    root = self._snapshot(Path(td), cmd + "-wa")
                    try:
                        direct = self._run(root, cmd, help_args(cmd), False)
                        forwarded = self._run(root, cmd, help_args(cmd), True)
                    finally:
                        shutil.rmtree(root, ignore_errors=True)
                    self.assertEqual(direct.returncode, forwarded.returncode)
                    self.assertEqual(direct.stdout, forwarded.stdout)
                    self.assertEqual(direct.stderr, forwarded.stderr)

    def test_no_workspace_injection_on_real_command(self):
        # gap_view 显式传 --workspace；wa 不得改写路径或补默认值。
        with tempfile.TemporaryDirectory(prefix="wa-ws-") as td:
            root = Path(td)
            (root / "scripts").mkdir()
            shutil.copy2(ROOT / "scripts" / "gap_view.py", root / "scripts" / "gap_view.py")
            shutil.copytree(ROOT / "wa", root / "wa",
                            ignore=shutil.ignore_patterns("__pycache__"))
            empty = root / "empty-workspace"
            empty.mkdir()
            argv = ["--workspace", str(empty), "--out", str(root / "gap.json")]
            direct = self._run(root, "gap_view", argv, False)
            forwarded = self._run(root, "gap_view", argv, True)
            self.assertEqual(direct.returncode, forwarded.returncode)
            self.assertEqual(direct.stderr, forwarded.stderr)

    def test_mode_has_no_default_and_wa_does_not_judge_write_authorization(self):
        # 冻结条款：上游 DEFAULT_MODE="gated" 一字不改；无默认值约束作用于
        # wa 自有的 `wa gate init` 入口，而不是改写 phase_gate.py。
        upstream = (ROOT / "scripts" / "phase_gate.py").read_text(encoding="utf-8")
        self.assertIn('DEFAULT_MODE = "gated"', upstream)
        wa_main = (ROOT / "wa" / "__main__.py").read_text(encoding="utf-8")
        gate_segment = wa_main.split('if command == "gate":', 1)[1].split(
            'commands = command_map', 1)[0]
        self.assertIn('"--mode"', gate_segment)
        self.assertIn("required=True", gate_segment)
        self.assertNotIn("default=", gate_segment)
        # A3 禁止的是“判定分支”，不是禁止出现披露字段名。
        for path in (ROOT / "wa").rglob("*.py"):
            if "tools" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.If):
                    names = {x.id for x in ast.walk(node.test) if isinstance(x, ast.Name)}
                    self.assertNotIn("write_authorization", names, path)

    def test_wa_gate_init_requires_explicit_mode_and_forwards_all_upstream_args(self):
        with tempfile.TemporaryDirectory(prefix="wa-gate-") as td:
            root = Path(td)
            shutil.copytree(ROOT / "scripts", root / "scripts",
                            ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(ROOT / "wa", root / "wa",
                            ignore=shutil.ignore_patterns("__pycache__"))
            state = root / "state.json"
            missing = self._run(root, "gate", ["init", str(state), "--task", "T"], True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertFalse(state.exists())
            done = self._run(root, "gate", ["init", str(state), "--task", "T",
                                             "--mode=autonomous",
                                             "--note", "forwarded-unchanged"], True)
            self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
            payload = json.loads(done.stdout.decode("utf-8"))
            self.assertNotIn("write_authorization", payload)  # 不改写上游产物
            self.assertEqual(payload["mode"], "autonomous")
            # 与直调逐字节一致：wa 不重新序列化 stdout。
            direct_state = root / "direct-state.json"
            direct = self._run(root, "phase_gate", [
                "init", str(direct_state), "--task", "T", "--mode", "autonomous",
                "--note", "forwarded-unchanged"], False)
            self.assertEqual(done.stdout.replace(str(state).encode(), b"<STATE>"),
                             direct.stdout.replace(str(direct_state).encode(), b"<STATE>"))
            # A3：wa 内不存在“写授权 → 拒绝/改判 autonomous”的比较分支。
            main_tree = ast.parse((ROOT / "wa" / "__main__.py").read_text(encoding="utf-8"))
            for node in ast.walk(main_tree):
                if isinstance(node, ast.Compare):
                    names = {x.id for x in ast.walk(node) if isinstance(x, ast.Name)}
                    self.assertNotIn("write_authorization", names)

    def test_real_write_state_double_path_snapshots_match(self):
        """A2 代表性真实写盘：确定性 CSV/JSON 与带 generated_at 的 lead。"""
        from tests.test_change_impact import ChangeImpactTests
        from tests.test_exploration_runner import chain

        builder = ChangeImpactTests("test_dirty_markers_on_selected_cases")
        builder.setUp()
        try:
            design, changes = builder.design, builder.changes
        finally:
            builder.doCleanups()

        events = [{
            "kind": "FINISH", "attempt_id": "A1", "case_id": "TC-1", "seq": 1,
            "surf_id": "SURF-01", "status": "FAIL",
            "evidence": [{"path": "/e/a.png", "sha256": "a" * 64}],
            "actual_inputs": [{"field": "name", "value": "A" * 21}],
        }]

        with tempfile.TemporaryDirectory(prefix="wa-a2-real-") as td:
            base = Path(td)
            roots = [self._snapshot(base, "direct-plugin"),
                     self._snapshot(base, "wa-plugin")]
            results = []
            for index, (root, via_wa) in enumerate(zip(roots, (False, True))):
                work = base / f"work-{index}"
                work.mkdir()
                (work / "design.json").write_text(json.dumps(design), encoding="utf-8")
                (work / "changes.json").write_text(json.dumps(changes), encoding="utf-8")
                (work / "events.jsonl").write_text(
                    "\n".join(json.dumps(x) for x in chain(events)), encoding="utf-8")
                impact = self._run(root, "change_impact",
                                   ["design.json", "changes.json", "--output", "impact.csv"],
                                   via_wa, cwd=work)
                leads = self._run(root, "variant_leads",
                                  ["--events", "events.jsonl", "--out", "leads.json"],
                                  via_wa, cwd=work)
                results.append((impact, leads, work))

            d_impact, d_leads, dwork = results[0]
            w_impact, w_leads, wwork = results[1]
            self.assertEqual((d_impact.returncode, d_impact.stdout, d_impact.stderr),
                             (w_impact.returncode, w_impact.stdout, w_impact.stderr))
            self.assertEqual(d_impact.returncode, 0, d_impact.stderr.decode("utf-8", "replace"))
            self.assertEqual((dwork / "impact.csv").read_bytes(),
                             (wwork / "impact.csv").read_bytes())

            self.assertEqual(d_leads.returncode, w_leads.returncode)
            self.assertEqual(d_leads.stderr, w_leads.stderr)
            self.assertEqual(d_leads.returncode, 0, d_leads.stderr.decode("utf-8", "replace"))
            direct_leads = json.loads((dwork / "leads.json").read_text(encoding="utf-8"))
            wa_leads = json.loads((wwork / "leads.json").read_text(encoding="utf-8"))

            def strip_generated(value):
                if isinstance(value, dict):
                    return {k: strip_generated(v) for k, v in value.items()
                            if k != "generated_at"}
                if isinstance(value, list):
                    return [strip_generated(v) for v in value]
                return value

            self.assertEqual(strip_generated(direct_leads), strip_generated(wa_leads))
            # 只剔除 registry 已派生的 generated_at；其余字段（含 id/seq）
            # 均参与上面的完整比较。
            entry = next(x for x in self.entries if x["cmd"] == "variant_leads")
            self.assertIn("generated_at", entry["volatile_fields"])
            self.assertIn("generated_at", direct_leads)

    def test_confirmation_fields_are_never_assigned_or_read_for_autofill(self):
        for path in (ROOT / "wa").rglob("*.py"):
            if "tools" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    names = []
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            names.append(target.id)
                        elif isinstance(target, ast.Attribute):
                            names.append(target.attr)
                        elif isinstance(target, ast.Subscript):
                            key = target.slice
                            if isinstance(key, ast.Constant):
                                names.append(str(key.value))
                    self.assertNotIn("side_effect_pending", names, path)
                    self.assertNotIn("confirm_token", names, path)
                if isinstance(node, ast.Dict):
                    for key in node.keys:
                        if isinstance(key, ast.Constant):
                            self.assertNotIn(key.value, {"token", "confirm_token"},
                                             f"{path}: wa 不得生成确认 token")

    def test_side_effect_pending_and_resume_flag_pass_through_unchanged(self):
        from tests.test_exploration_runner import (
            make_data, make_item, CAPS_AVAILABLE, chain)
        with tempfile.TemporaryDirectory(prefix="wa-confirm-") as td:
            root = Path(td)
            shutil.copytree(ROOT / "scripts", root / "scripts",
                            ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(ROOT / "wa", root / "wa",
                            ignore=shutil.ignore_patterns("__pycache__"))
            case = root / "case"
            case.mkdir()
            (case / "exploration.json").write_text(
                json.dumps(make_data([make_item("EXP-1")])), encoding="utf-8")
            (case / "capabilities.json").write_text(
                json.dumps(CAPS_AVAILABLE), encoding="utf-8")
            (case / "plan.json").write_text(json.dumps(
                {"surfaces": [{"id": "SURF-01"}]}), encoding="utf-8")
            events = [
                {"kind": "BEGIN", "attempt_id": "ATT-1", "case_id": "TC-1",
                 "intended_action": "点保存"},
                {"kind": "FINISH", "attempt_id": "ATT-1", "case_id": "TC-1",
                 "status": "PASS", "surf_id": "SURF-01", "method": "boundary",
                 "probes": 4, "evidence": [{"path": "/e/a.png", "sha256": "a" * 64}]},
            ]
            events_path = case / "events.jsonl"
            events_path.write_text(
                "\n".join(json.dumps(x, ensure_ascii=False) for x in chain(events)),
                encoding="utf-8")
            (case / "candidates.json").write_text(json.dumps(
                [{"id": "C1", "observation": "候选", "verdict": "PASS"}]),
                encoding="utf-8")
            argv = ["loop", "--exploration", str(case / "exploration.json"),
                    "--capabilities", str(case / "capabilities.json"),
                    "--plan", str(case / "plan.json"),
                    "--events", str(events_path),
                    "--ledger", str(case / "ledger.json"),
                    "--state", str(case / "state.json"),
                    "--log", str(case / "log.jsonl"),
                    "--candidates", str(case / "candidates.json")]
            first = self._run(root, "exploration_runner", argv, True)
            self.assertEqual(first.returncode, 0, first.stderr.decode("utf-8", "replace"))
            blocked = self._run(root, "exploration_runner", argv, True)
            self.assertEqual(blocked.returncode, 2)  # 未获人工确认，上游拦截
            resumed = self._run(root, "exploration_runner",
                                argv + ["--resume-after-human"], True)
            self.assertEqual(resumed.returncode, 0,
                             resumed.stderr.decode("utf-8", "replace"))
            state = json.loads((case / "state.json").read_text(encoding="utf-8"))
            self.assertFalse(state["stopped"])
            self.assertNotIn("confirm_token", state)
            rows = [json.loads(line) for line in
                    (case / "log.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["products_invalid"] and r["requires_human"]
                                for r in rows))


if __name__ == "__main__":
    unittest.main()
