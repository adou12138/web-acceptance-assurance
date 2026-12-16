"""阶段 1/4 守卫：分发包独立验证（V11 文件级自动化，防"偷读原仓库假绿"）。

subprocess 执行 build/package.py --out <tmp> --verify 一次（setUpClass），
三个用例分别断言不同侧面：
- 构建与离库独立验证整体 rc=0（SHA256 复核 + 关键入口存在 + 包内关键脚本
  在隔离目录中实际执行）；
- 白名单外开发态目录不入包；
- SHA256SUMS.txt 覆盖包内全部文件。
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEV_DIRS = ("tests", "bench", "docs", "reports", "examples", "parity-test", "avatars", "build")


class PackageIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="waa-pkg-test-")
        cls.out = Path(cls._tmp.name) / "pkg"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "build" / "package.py"), "--out", str(cls.out), "--verify"],
            capture_output=True, text=True, timeout=600, cwd=str(ROOT),
        )
        cls.proc = proc


    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_package_build_and_off_repo_verify(self):
        self.assertEqual(
            self.proc.returncode, 0,
            f"package.py --verify 失败（V11 离库独立验证）\nstdout:\n{self.proc.stdout}\nstderr:\n{self.proc.stderr}",
        )
        self.assertIn("verify ok", self.proc.stdout, "未执行离库独立验证分支")

    def test_dev_dirs_excluded_from_package(self):
        for name in DEV_DIRS:
            self.assertFalse((self.out / name).exists(), f"开发态目录不应入包：{name}")

    def test_sums_cover_every_package_file(self):
        sums = self.out / "SHA256SUMS.txt"
        self.assertTrue(sums.is_file())
        listed = {line.split("  ", 1)[1] for line in sums.read_text(encoding="utf-8").splitlines() if line.strip()}
        actual = set()
        for item in self.out.rglob("*"):
            if item.is_file() and item.name != "SHA256SUMS.txt":
                actual.add(item.relative_to(self.out).as_posix())
        self.assertEqual(listed, actual, "SHA256SUMS.txt 必须覆盖包内全部文件（除自身）")


if __name__ == "__main__":
    unittest.main()