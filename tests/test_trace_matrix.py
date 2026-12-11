"""双向追溯矩阵（trace_matrix.py）专项测试。

借鉴清单改进方案 G4 完成标志守四件事：
  1. 需求↔AC↔TC↔方向 四级链路派生正确（正向与反向引用都收）；
  2. 五类结构孤岛显式披露：无 AC 的需求 / 无用例的需求 / 无用例的 AC /
     无验收的 TC / 引用不存在的目标（AC↔TC、AC→REQ、covered 方向→TC）；
  3. 孤岛只披露退出码 0——「无孤岛」是会话验收判据，工具不代判、不压档；
  4. 用法/输入错误退出码 2；--out 回读一致；tool_version 稳定。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import trace_matrix as tm  # noqa: E402

SCRIPT = ROOT / "scripts" / "trace_matrix.py"


def _cases(**kw):
    base = {
        "requirements": [{"id": "REQ-1"}, {"id": "REQ-2"}],
        "acceptance": [{"id": "AC-1", "requirement_id": "REQ-1",
                        "case_ids": ["TC-1", "TC-2"]}],
        "testcases": [
            {"id": "TC-1", "acceptance_ids": ["AC-1"]},
            {"id": "TC-2", "acceptance_ids": ["AC-1"]},
        ],
        "coverage_directions": [
            {"id": "C01", "state": "covered", "tc_ids": ["TC-1"]},
            {"id": "C02", "state": "pending", "reason": "待排期"},
        ],
    }
    base.update(kw)
    return base


class TraceMatrixTests(unittest.TestCase):
    def test_happy_path_no_orphans(self):
        view = tm.build(_cases())
        # REQ-1 链路完整；REQ-2 无 AC → 唯一孤岛
        self.assertEqual(view["counts"]["orphans"], 1)
        row = view["matrix"][0]
        self.assertEqual(row["requirement_id"], "REQ-1")
        self.assertEqual(row["acceptance_ids"], ["AC-1"])
        self.assertEqual(row["case_ids"], ["TC-1", "TC-2"])
        self.assertEqual(row["direction_ids"], ["C01"])
        self.assertFalse(row["orphan"])
        # REQ-2 无 AC → 孤岛
        self.assertEqual(view["orphans"]["requirements_without_ac"], ["REQ-2"])
        self.assertTrue(view["matrix"][1]["orphan"])

    def test_orphan_families(self):
        cases = _cases(
            acceptance=[{"id": "AC-1", "requirement_id": "REQ-1", "case_ids": ["TC-1"]},
                        {"id": "AC-2", "requirement_id": "REQ-X", "case_ids": []},
                        {"id": "AC-3", "requirement_id": "REQ-1",
                         "case_ids": ["TC-GHOST"]}],
            testcases=[{"id": "TC-1", "acceptance_ids": ["AC-1", "AC-GHOST"]},
                       {"id": "TC-9", "acceptance_ids": []}],
            coverage_directions=[
                {"id": "C01", "state": "covered", "tc_ids": ["TC-GHOST"]},
                {"id": "C02", "state": "pending"},
                {"id": "C03", "state": "weird"},
            ])
        view = tm.build(cases)
        o = view["orphans"]
        self.assertIn({"acceptance_id": "AC-3", "case_id": "TC-GHOST"},
                      o["acceptance_case_missing"])
        self.assertEqual(o["acceptance_without_cases"], ["AC-2"])
        self.assertIn({"acceptance_id": "AC-2", "requirement_id": "REQ-X"},
                      o["acceptance_requirement_missing"])
        self.assertEqual(o["testcases_without_acceptance"], ["TC-9"])
        self.assertIn({"case_id": "TC-1", "acceptance_id": "AC-GHOST"},
                      o["testcase_acceptance_missing"])
        self.assertIn({"direction_id": "C01", "case_id": "TC-GHOST"},
                      o["direction_covered_tc_missing"])
        self.assertEqual(o["direction_pending_without_reason"], ["C02"])
        self.assertIn({"direction_id": "C03", "state": "weird"},
                      o["direction_state_invalid"])

    def test_reverse_edges_collected(self):
        # 反向引用（TC.acceptance_ids）也能把 AC 挂回需求链
        cases = _cases(
            acceptance=[{"id": "AC-1", "requirement_id": "REQ-1", "case_ids": []}],
            testcases=[{"id": "TC-1", "acceptance_ids": ["AC-1"]}])
        view = tm.build(cases)
        row = view["matrix"][0]
        self.assertEqual(row["acceptance_ids"], ["AC-1"])
        self.assertEqual(row["case_ids"], ["TC-1"])

    def test_orphans_disclosed_exit_zero_not_gate(self):
        # 孤岛是披露不是错误：CLI 退出码必须为 0
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cases.json"
            p.write_text(json.dumps(_cases(), ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), "--cases", str(p)],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("孤岛", proc.stdout)
            self.assertIn("方向缺口", proc.stdout)

    def test_cli_usage_and_input_errors_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run([sys.executable, str(SCRIPT)],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)
            missing = subprocess.run(
                [sys.executable, str(SCRIPT), "--cases",
                 str(Path(tmp) / "nope.json")],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(missing.returncode, 2)
            bad = Path(tmp) / "bad.json"
            bad.write_text("{oops", encoding="utf-8")
            proc2 = subprocess.run([sys.executable, str(SCRIPT), "--cases", str(bad)],
                                   capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc2.returncode, 2)

    def test_out_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cases.json"
            src.write_text(json.dumps(_cases(), ensure_ascii=False), encoding="utf-8")
            out = Path(tmp) / "trace-matrix.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--cases", str(src), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["tool_version"], tm.TOOL_VERSION)
            self.assertEqual(view["schema_version"], tm.SCHEMA_VERSION)
            self.assertEqual(len(view["matrix"]), 2)

    def test_unknown_requirement_disclosed_once(self):
        # 同一未知需求 id 不得重复披露（requirement_id 逐 AC 报过，requirement_ids 兜底不再重复）
        cases = _cases(
            acceptance=[{"id": "AC-1", "requirement_id": "REQ-1", "case_ids": ["TC-1"]},
                        {"id": "AC-2", "requirement_id": "REQ-X", "case_ids": ["TC-1"]},
                        {"id": "AC-3", "requirement_ids": ["REQ-X"], "case_ids": []}],
            testcases=[{"id": "TC-1", "acceptance_ids": ["AC-1"]}])
        view = tm.build(cases)
        rows = view["orphans"]["acceptance_requirement_missing"]
        self.assertEqual([r["requirement_id"] for r in rows], ["REQ-X"])

    def test_zero_directions_not_silently_clean(self):
        # 零方向登记时不得因 orphans=0 就声明方向已覆盖：未登记方向必须显式列出
        view = tm.build(_cases(coverage_directions=[]))
        self.assertEqual(view["direction_gaps"]["registered"], 0)
        self.assertEqual(len(view["direction_gaps"]["unregistered"]), 14)
        self.assertFalse(view["direction_gaps"]["universe_unverified"])
        # 方向缺失不影响结构孤岛判定（REQ-2 无 AC 仍报）
        self.assertEqual(view["counts"]["orphans"], 1)

    def test_covered_without_tc_and_unknown_direction(self):
        view = tm.build(_cases(coverage_directions=[
            {"id": "C01", "state": "covered", "tc_ids": []},
            {"id": "C99", "state": "pending", "reason": "待排期"},
        ]))
        # covered 未绑用例：与"绑了不存在的用例"分开披露
        self.assertEqual(view["orphans"]["direction_covered_without_tc"], ["C01"])
        self.assertEqual(view["direction_gaps"]["unknown_ids"], ["C99"])
        self.assertIn("C02", view["direction_gaps"]["unregistered"])
        self.assertNotIn("C01", view["direction_gaps"]["unregistered"])

    def test_malformed_rows_not_fatal(self):
        cases = _cases(
            requirements=[{"id": "REQ-1"}, "junk", {}],
            acceptance=["junk", {"id": "AC-1", "requirement_id": "REQ-1",
                                 "case_ids": ["TC-1"]}],
            testcases=[{"id": "TC-1", "acceptance_ids": ["AC-1"]}])
        view = tm.build(cases)
        self.assertEqual(view["counts"]["requirements"], 1)
        self.assertEqual(view["counts"]["acceptance"], 1)


if __name__ == "__main__":
    unittest.main()
