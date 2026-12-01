"""pairwise.py 的 --attack-surface 入参契约与向后兼容。

从 attack-surface.json 的 list_params 段生成参数表；不给 --attack-surface 时
原有的输入文件路径行为不变。
"""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "pairwise.py"
FIXTURE = ROOT / "tests" / "fixtures" / "attack-surface-sample.json"


def load_module():
    spec = importlib.util.spec_from_file_location("pairwise", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PairwiseAttackSurface(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "缺少 scripts/pairwise.py")
        self.module = load_module()
        self.surface = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_list_params_become_axes(self):
        parameters = self.module.parameters_from_attack_surface(self.surface)
        names = [row["name"] for row in parameters]
        self.assertEqual(names, ["status", "owner", "sort", "pageSize"])
        status = next(row for row in parameters if row["name"] == "status")
        self.assertEqual(status["values"], ["draft", "published"])

    def test_single_value_axis_is_skipped(self):
        parameters = self.module.parameters_from_attack_surface(self.surface)
        self.assertNotIn("keyword", [row["name"] for row in parameters])
        self.assertNotIn("page", [row["name"] for row in parameters])

    def test_generated_combinations_verify(self):
        parameters = self.module.parameters_from_attack_surface(self.surface)
        result = self.module.generate_and_verify(parameters, [])
        self.assertTrue(result["complete"])
        self.assertTrue(result["verification"]["verified"])
        self.assertGreater(len(result["combinations"]), 0)

    def test_no_enumerable_axis_is_refused(self):
        with self.assertRaises(self.module.PairwiseError):
            self.module.parameters_from_attack_surface(
                {"list_params": [{"name": "page", "value": "1"}]})

    def test_select_options_expand_single_collect_axis(self):
        """观察器单次盘点只有当前值时，select 的 options 值域补齐组合轴。"""
        surface = {"list_params": [
            {"name": "status", "value": "draft", "options": ["draft", "published", "archived"]},
            {"name": "page", "value": "1"},
        ]}
        parameters = self.module.parameters_from_attack_surface(surface)
        self.assertEqual([row["name"] for row in parameters], ["status"])
        self.assertEqual(parameters[0]["values"], ["draft", "published", "archived"])
        # value 与 options 合并去重，不产生重复轴值。
        surface = {"list_params": [
            {"name": "status", "value": "published", "options": ["draft", "published"]}]}
        parameters = self.module.parameters_from_attack_surface(surface)
        self.assertEqual(parameters[0]["values"], ["published", "draft"])

    def test_cli_attack_surface(self):
        run = subprocess.run([sys.executable, str(SCRIPT), "--attack-surface", str(FIXTURE)],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["verified"])
        self.assertGreater(payload["combinations"], 0)

    def test_cli_without_source_returns_error(self):
        run = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                             encoding="utf-8")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(json.loads(run.stdout)["status"], "error")


if __name__ == "__main__":
    unittest.main()
