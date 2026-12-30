"""gate_checks 输入边界回归（审核建议补的字符串类型用例）。

缺陷：skills/case-generator/scripts/gate_checks.py 把 --cases 直接当 dict 用，
遇到 JSON 字符串/数组会抛 AttributeError 并打完整 traceback（rc=1），
用户看不到可读的输入错误。修复后应在入口以 rc=2 拒绝，并给出可读原因。

断言要点：
1. 非对象输入（字符串/数组）→ rc=2，stderr 有"输入格式错误"，stdout 无报告，无 traceback；
2. --scope 非对象同样按 rc=2 处理（不静默当空范围）；
3. 文件不存在仍是 rc=2（既有行为，守住不回退）；
4. 合法 JSON 对象但缺字段 → 不崩溃，走正常判据给出 FAIL 报告。
"""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class GateChecksInputValidationTests(unittest.TestCase):
    PKG = Path(__file__).resolve().parents[1]
    SCRIPT = PKG / "skills" / "case-generator" / "scripts" / "gate_checks.py"
    FIXTURES = PKG / "skills" / "case-generator" / "tests" / "fixtures"

    def _run(self, cases_path, scope_path=None):
        cmd = [
            sys.executable,
            str(self.SCRIPT),
            "--cases",
            str(cases_path),
            "--json",
        ]
        if scope_path is not None:
            cmd += ["--scope", str(scope_path)]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    def _write(self, td, name, content):
        p = Path(td) / name
        p.write_text(content, encoding="utf-8")
        return p

    def test_string_cases_input_exits_2_without_traceback(self):
        """cases 是 JSON 字符串：应 rc=2 并给出可读错误，不得抛异常。"""
        with tempfile.TemporaryDirectory() as td:
            cases = self._write(td, "cases-string.json", '"just a string"')
            r = self._run(cases)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("输入格式错误", r.stderr)
            self.assertIn("--cases", r.stderr)
            self.assertEqual(r.stdout.strip(), "", "拒绝输入时不得产出报告")
            self.assertNotIn("Traceback", r.stderr + r.stdout)

    def test_list_cases_input_exits_2_without_traceback(self):
        """cases 是 JSON 数组：同上。"""
        with tempfile.TemporaryDirectory() as td:
            cases = self._write(td, "cases-array.json", "[]")
            r = self._run(cases)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("输入格式错误", r.stderr)
            self.assertNotIn("Traceback", r.stderr + r.stdout)

    def test_scope_non_object_exits_2(self):
        """--scope 是数组：不能静默当空范围，应明确拒绝。"""
        with tempfile.TemporaryDirectory() as td:
            cases = self.FIXTURES / "cases-sample-12.json"
            self.assertTrue(cases.is_file(), f"缺失夹具：{cases}")
            scope = self._write(td, "scope-array.json", "[]")
            r = self._run(cases, scope)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("scope 输入格式错误", r.stderr)
            self.assertNotIn("Traceback", r.stderr + r.stdout)

    def test_missing_cases_file_still_exits_2(self):
        """文件不存在：既有 fail-closed 行为保持。"""
        with tempfile.TemporaryDirectory() as td:
            r = self._run(Path(td) / "does-not-exist.json")
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("输入不存在", r.stderr)
            self.assertNotIn("Traceback", r.stderr + r.stdout)

    def test_dict_without_testcases_does_not_crash(self):
        """合法 JSON 对象但缺字段：走正常判据给报告，不得崩溃。"""
        with tempfile.TemporaryDirectory() as td:
            cases = self._write(td, "cases-empty-object.json", "{}")
            r = self._run(cases)
            self.assertNotIn("Traceback", r.stderr + r.stdout)
            self.assertNotEqual(r.returncode, 2, "对象输入不应被当成格式错误")
            self.assertIn(r.returncode, (0, 1), r.stderr)
            if r.returncode == 1:
                self.assertIn("status", r.stdout.lower() + r.stderr.lower())


    def _run_text(self, cases_path):
        cmd = [sys.executable, str(self.SCRIPT), "--cases", str(cases_path)]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    def test_text_report_formats_string_s0_issues_without_traceback(self):
        """无效验收/场景引用产生字符串 issue：文本模式也不得崩溃。"""
        cases = json.loads((self.FIXTURES / "cases-sample-12.json").read_text(encoding="utf-8-sig"))
        cases["testcases"][0]["acceptance_ids"] = ["AC-999999"]
        cases["testcases"][0]["scenario_id"] = "SCN-UNKNOWN"
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, "bad-refs.json", json.dumps(cases, ensure_ascii=False))
            r = self._run_text(p)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("S0 结构校验", r.stdout)
            self.assertIn("AC-999999", r.stdout)
            self.assertNotIn("Traceback", r.stderr + r.stdout)
            self.assertNotIn("AttributeError", r.stderr + r.stdout)

    def test_text_report_formats_dict_issues_without_traceback(self):
        """G5 等 dict issue 仍按 case_id/why 正常输出。"""
        cases = json.loads((self.FIXTURES / "cases-sample-12.json").read_text(encoding="utf-8-sig"))
        src = next(t for t in cases["testcases"] if t["id"] == "TC-M01-003")
        dst = copy.deepcopy(src)
        dst["id"] = "TC-M01-004"
        dst["title"] = "不同标题的执行副本"
        idx = next(i for i, t in enumerate(cases["testcases"]) if t["id"] == "TC-M01-004")
        cases["testcases"][idx] = dst
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, "dup.json", json.dumps(cases, ensure_ascii=False))
            r = self._run_text(p)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("G5 禁止模式与去重", r.stdout)
            self.assertIn("TC-M01-003~TC-M01-004", r.stdout)
            self.assertNotIn("Traceback", r.stderr + r.stdout)

    def test_json_structure_unchanged_for_s0_string_issues(self):
        """JSON 报告结构不变：S0 issue 仍是字符串列表，binding 等字段齐全。"""
        cases = json.loads((self.FIXTURES / "cases-sample-12.json").read_text(encoding="utf-8-sig"))
        cases["testcases"][0]["acceptance_ids"] = ["AC-999999"]
        cases["testcases"][0]["scenario_id"] = "SCN-UNKNOWN"
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, "bad-refs.json", json.dumps(cases, ensure_ascii=False))
            r = self._run(p)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertNotIn("Traceback", r.stderr + r.stdout)
            report = json.loads(r.stdout)
            self.assertEqual(report["status"], "fail")
            s0 = report["checks"][0]
            self.assertEqual(s0["id"], "S0")
            self.assertEqual(set(s0), {"id", "name", "level", "status", "issues", "passed_msg"})
            self.assertTrue(s0["issues"])
            self.assertTrue(all(isinstance(issue, str) for issue in s0["issues"]))
            self.assertIn("policy_version", report["binding"])


if __name__ == "__main__":
    unittest.main()
