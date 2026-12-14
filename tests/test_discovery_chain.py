"""发现能力 CLI/真跑冒烟：文档命令模板必须能真跑，防"文档参数与实现漂移""脚本损坏"。

诚实边界（PARTIAL）：本测试对 7 脚本做 CLI 冒烟（--help 含文档关键参数）＋ 对
exploration_expand 用最小 directions 真跑断言产物。完整 schema 链 e2e（cases→expand→
台账→gap_view→gap_audit→check-verdict 全串联）需构造各脚本完整输入，成本高，暂未建。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

# 文档 discovery-capabilities.md 列出的关键参数（脚本 --help 必须包含，防模板写错）
CLI_PARAMS = {
    "gap_audit": ["--cases", "--gap-view", "--out"],
    "mutation_relations": ["--cases", "--out"],
    "pair_execution": ["--relations", "--pairs", "--out"],
    "independence_register": ["--register", "--out"],
    "resource_leak": ["--samples", "--out"],
    "exploration_expand": ["--directions", "--out"],
    "variant_leads": ["--events", "--out"],
}


class CliSmokeTests(unittest.TestCase):
    def test_help_runs_and_has_documented_params(self):
        for name, params in CLI_PARAMS.items():
            with self.subTest(script=name):
                proc = subprocess.run(
                    [sys.executable, str(SCRIPTS / f"{name}.py"), "--help"],
                    capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(proc.returncode, 0, f"{name}.py --help 失败：{proc.stderr[:200]}")
                out = proc.stdout + proc.stderr
                for p in params:
                    self.assertIn(p, out, f"{name}.py --help 不含文档参数 {p}（文档/实现漂移）")


class ExplorationExpandChainTests(unittest.TestCase):
    def test_min_directions_produces_pool(self):
        """按文档命令真跑：--directions 最小输入 → 候选池产物含 candidates/diff。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            d = tmp / "directions.json"
            d.write_text(json.dumps({"directions": [{"id": "C01", "covered_layers": ["L1"]}]}),
                         encoding="utf-8")
            out = tmp / "candidate-pool.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "exploration_expand.py"),
                 "--directions", str(d), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr[:300])
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertIn("candidates", view)
            self.assertIn("diff", view)
            self.assertFalse(view["diff"]["coverage_closed"])  # 只登记 L1，L2-L4 未覆盖
            self.assertEqual(view["diff"]["slots_uncovered"], 3)


if __name__ == "__main__":
    unittest.main()