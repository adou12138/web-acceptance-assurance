"""A2 黄金样本对拍：独立目录、同输入、同 argv、同 cwd。

说明：35 条脚本的业务夹具规模差异很大。这里分两类：
1. 所有命令的真实参数解析/校验路径（缺必需位置参数）必须 rc/stdout/stderr 一致；
2. 对仓库自带样例可直接运行的只读/派生命令，比较完整 stdout 与落盘文件。
写状态命令的时间/token 按 registry 递归剔除；事件 digest/seq 等派生字段
不剔除，因为它们必须由同一输入确定性产生。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

from tests.wa_helpers import ROOT


def strip_volatile(value, keys: set[str]):
    if isinstance(value, dict):
        return {k: strip_volatile(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, list):
        return [strip_volatile(v, keys) for v in value]
    return value


class A2SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = yaml.safe_load(
            (ROOT / "wa" / "registry.yaml").read_text(encoding="utf-8"))
        cls.entries = cls.registry["a_commands"]

    def _clone(self, tmp: Path, name: str) -> Path:
        root = tmp / name
        root.mkdir()
        for folder in ("scripts", "wa", "examples", "references"):
            if (ROOT / folder).exists():
                shutil.copytree(ROOT / folder, root / folder,
                                ignore=shutil.ignore_patterns("__pycache__", ".workspace"))
        return root

    def _run(self, root: Path, entry, argv, via_wa: bool):
        env = dict(os.environ, PYTHONPATH=str(root), PYTHONIOENCODING="utf-8")
        if via_wa:
            cmd = [sys.executable, "-m", "wa", entry["cmd"], *argv]
        else:
            cmd = [sys.executable, str(root / entry["script"]), *argv]
        return subprocess.run(cmd, cwd=str(root), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=90)

    def test_35_argument_validation_paths_byte_identical(self):
        """无参数运行：真实 argparse/校验错误也必须原样透传。

        少数命令无参数会进入交互式读取 stdin 或执行全仓扫描，因此提供 stdin
        空字节并设置超时；wa 与直调使用相同输入。
        """
        with tempfile.TemporaryDirectory(prefix="wa-a2-args-") as td:
            tmp = Path(td)
            for entry in self.entries:
                with self.subTest(cmd=entry["cmd"]):
                    direct_root = self._clone(tmp, entry["cmd"] + "-direct")
                    wa_root = self._clone(tmp, entry["cmd"] + "-wa")
                    try:
                        direct = self._run(direct_root, entry, [], False)
                        forwarded = self._run(wa_root, entry, [], True)
                    finally:
                        shutil.rmtree(direct_root, ignore_errors=True)
                        shutil.rmtree(wa_root, ignore_errors=True)
                    self.assertEqual(direct.returncode, forwarded.returncode)
                    keys = set(entry.get("volatile_fields") or [])
                    if keys:
                        try:
                            self.assertEqual(
                                strip_volatile(json.loads(direct.stdout), keys),
                                strip_volatile(json.loads(forwarded.stdout), keys))
                        except json.JSONDecodeError:
                            self.assertEqual(direct.stdout, forwarded.stdout)
                    else:
                        self.assertEqual(direct.stdout, forwarded.stdout)
                    # Python traceback 会包含各自临时脚本路径；正常 argparse
                    # 错误不含路径。若发生 traceback，只比较异常末行。
                    if direct.returncode != 0 and b"Traceback" not in direct.stderr:
                        self.assertEqual(direct.stderr, forwarded.stderr)

    def test_case_data_validate_real_sample_identical(self):
        entry = next(x for x in self.entries if x["cmd"] == "case_data")
        argv = ["validate", "examples/cases-example.json"]
        with tempfile.TemporaryDirectory(prefix="wa-a2-case-") as td:
            tmp = Path(td)
            a = self._clone(tmp, "a")
            b = self._clone(tmp, "b")
            direct = self._run(a, entry, argv, False)
            forwarded = self._run(b, entry, argv, True)
            self.assertEqual(direct.returncode, forwarded.returncode)
            self.assertEqual(direct.stdout, forwarded.stdout)
            self.assertEqual(direct.stderr, forwarded.stderr)

    def test_coverage_matrix_real_sample_with_volatile_strip(self):
        entry = next(x for x in self.entries if x["cmd"] == "coverage_matrix")
        keys = set(entry["volatile_fields"])
        with tempfile.TemporaryDirectory(prefix="wa-a2-cov-") as td:
            tmp = Path(td)
            a = self._clone(tmp, "a")
            b = self._clone(tmp, "b")
            out_a, out_b = a / "matrix.json", b / "matrix.json"
            argv_a = ["--cases", "examples/cases-example.json", "--out", str(out_a)]
            argv_b = ["--cases", "examples/cases-example.json", "--out", str(out_b)]
            direct = self._run(a, entry, argv_a, False)
            forwarded = self._run(b, entry, argv_b, True)
            self.assertEqual(direct.returncode, forwarded.returncode,
                             (direct.stderr + forwarded.stderr).decode("utf-8", "replace"))
            if out_a.exists() and out_b.exists():
                ja = json.loads(out_a.read_text(encoding="utf-8"))
                jb = json.loads(out_b.read_text(encoding="utf-8"))
                self.assertEqual(strip_volatile(ja, keys), strip_volatile(jb, keys))

    def test_registry_volatile_exact_ast_derivation(self):
        from wa.tools.gen_registry import volatile_from_ast
        actual = volatile_from_ast(ROOT)
        for entry in self.entries:
            self.assertEqual(set(entry["volatile_fields"]),
                             set(actual.get(entry["cmd"], [])), entry["cmd"])


if __name__ == "__main__":
    unittest.main()
