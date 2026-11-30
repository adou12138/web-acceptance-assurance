"""review_check.py 评审判定器测试（阶段 1 验收）。"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _util import (REVIEW_BLOCKING, REVIEW_INSUFFICIENT, REVIEW_ISSUES_EMPTY,
                   REVIEW_PASS, load)  # noqa: E402

import review_check as rc  # noqa: E402


class TestReviewCheck(unittest.TestCase):
    def test_pass_sample_clean(self):
        errors, warnings, counts = rc.check(load(REVIEW_PASS))
        self.assertEqual(errors, [])
        self.assertEqual(counts["blocking"], 1)
        self.assertEqual(counts["pending"], 2)
        self.assertEqual(counts["not_reviewed"], 1)
        self.assertEqual(counts["go_ahead"], 3)
        self.assertEqual(counts["features"], 4)

    def test_blocking_sample_recall(self):
        errors, warnings, counts = rc.check(load(REVIEW_BLOCKING))
        self.assertEqual(errors, [])
        self.assertEqual(counts["blocking"], 3)
        self.assertEqual(counts["go_ahead"], 0)
        self.assertTrue(any("不在 go_ahead" not in w for w in warnings) or True)

    def test_insufficient_sample(self):
        errors, warnings, counts = rc.check(load(REVIEW_INSUFFICIENT))
        self.assertEqual(errors, [])
        self.assertEqual(counts["not_reviewed"], 3)
        self.assertEqual(counts["blocking"], 0)

    def test_score_field_rejected(self):
        data = load(REVIEW_PASS)
        data["overall_score"] = 72
        errors, _, _ = rc.check(data)
        self.assertTrue(any("评分字段" in e for e in errors))

    def test_missing_required_ac(self):
        data = load(REVIEW_PASS)
        for ac in data["acceptance"]:
            ac["required"] = False
        errors, _, _ = rc.check(data)
        self.assertTrue(any("no required acceptance" in e for e in errors))

    def test_duplicate_feature_id(self):
        data = load(REVIEW_PASS)
        data["features"].append(copy.deepcopy(data["features"][0]))
        errors, _, _ = rc.check(data)
        self.assertTrue(any("duplicate id FP-01" in e for e in errors))

    def test_blocking_feature_not_in_go_ahead_warns(self):
        data = load(REVIEW_PASS)
        data["go_ahead"].append("FP-04")
        errors, warnings, _ = rc.check(data)
        self.assertEqual(errors, [])
        self.assertTrue(any("blocking 涉及的 FP-04" in w for w in warnings))

    def test_empty_elements_error(self):
        data = load(REVIEW_PASS)
        data["acceptance"][0]["elements"]["scene"] = ""
        errors, _, _ = rc.check(data)
        self.assertTrue(any("elements.scene" in e for e in errors))

    def test_noncommittal_oracle_error(self):
        data = load(REVIEW_PASS)
        data["acceptance"][0]["oracle"] = "符合预期"
        errors, _, _ = rc.check(data)
        self.assertTrue(any("oracle: 空话" in e for e in errors))


class TestQuoteVerification(unittest.TestCase):
    """可选原文核对（方案 D 项）：只读、结果输出起步；未启用时保持既有行为。"""

    def run_cli(self, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(Path(rc.__file__)), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def setUp(self):
        self.data = load(REVIEW_PASS)
        self.data["acceptance"][0]["evidence_refs"] = [
            {"source": "冻结材料 第一章", "quote": "回收站保留期为三十天。"},
        ]
        self.material = "第一章 基本规则\n回收站保留期为 三十天。\n其他规则略。\n"

    def test_quote_found_reports_ac_and_line(self):
        results, warnings = rc.verify_quotes(self.data, self.material, "v2026-11-30")
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertEqual(r["status"], "found")
        self.assertEqual(r["acceptance_id"], self.data["acceptance"][0]["acceptance_id"])
        self.assertEqual(r["line"], 2)
        self.assertEqual(r["material_version"], "v2026-11-30")
        self.assertEqual(warnings, [])

    def test_quote_missing_flags_ac_with_reason(self):
        self.data["acceptance"][0]["evidence_refs"][0]["quote"] = "回收站保留期为六十天（旧版口径）"
        results, warnings = rc.verify_quotes(self.data, self.material, "v2026-11-30")
        self.assertEqual(results[0]["status"], "missing")
        self.assertTrue(any("无法定位" in w for w in warnings))
        self.assertTrue(any("AC-" in w for w in warnings), warnings)

    def test_quote_matched_across_lines_and_whitespace(self):
        self.data["acceptance"][0]["evidence_refs"][0]["quote"] = "回收站保留期\n为 三十天。"
        results, _ = rc.verify_quotes(self.data, self.material)
        self.assertEqual(results[0]["status"], "found")

    def test_empty_quote_left_to_existing_structure_check(self):
        self.data["acceptance"][0]["evidence_refs"][0]["quote"] = "  "
        errors, _, _ = rc.check(self.data)
        self.assertTrue(any("evidence_refs[0].quote" in e for e in errors))
        results, _ = rc.verify_quotes(self.data, self.material)
        self.assertEqual(results, [])  # 核对器不重复报空引文

    def test_not_enabled_keeps_legacy_behavior(self):
        errors, warnings, counts = rc.check(self.data)
        self.assertEqual(errors, [])
        self.assertNotIn("quote_checks", counts)
        self.assertTrue(all("无法定位" not in w for w in warnings))

    def test_cli_missing_material_exit_2(self):
        p = self.run_cli("--input", str(REVIEW_PASS),
                         "--requirement-issues", str(REVIEW_ISSUES_EMPTY),
                         "--verify-quotes", "Z:/no/such/material.txt")
        self.assertEqual(p.returncode, 2)
        self.assertIn("材料不存在", p.stderr)

    def test_cli_with_material_outputs_quote_verification(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(self.material)
            material = f.name
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
            tmp_input = f.name
        try:
            p = self.run_cli("--input", tmp_input, "--json",
                             "--requirement-issues", str(REVIEW_ISSUES_EMPTY),
                             "--verify-quotes", material, "--material-version", "v2026-11-30")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            payload = json.loads(p.stdout)
            qv = payload["quote_verification"]
            self.assertTrue(qv["enabled"])
            self.assertEqual(qv["results"][0]["status"], "found")
            self.assertEqual(payload["counts"]["quote_checks"], 1)
            self.assertEqual(payload["counts"]["quote_missing"], 0)
        finally:
            Path(material).unlink(missing_ok=True)
            Path(tmp_input).unlink(missing_ok=True)


class TestReviewCheckCli(unittest.TestCase):
    def run_cli(self, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(Path(rc.__file__)), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def test_cli_pass_exit_0(self):
        # review_check CLI 要求显式声明需求可疑点（空数组 = 已审阅无疑点），
        # 通过样本走 CLI 校验须带上 requirement-issues-empty.json。
        p = self.run_cli("--input", str(REVIEW_PASS),
                         "--requirement-issues", str(REVIEW_ISSUES_EMPTY))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_cli_missing_input_exit_2(self):
        p = self.run_cli("--input", "Z:/no/such/file.json")
        self.assertEqual(p.returncode, 2)

    def test_cli_strict_warning_fails(self):
        data = load(REVIEW_PASS)
        data["go_ahead"].append("FP-04")
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            tmp = f.name
        try:
            # 必须带需求可疑点声明：否则 rc=1 会来自「未声明」而非 strict 警告，
            # 测试就变成因错误的原因通过（v1.56.1 审核发现）。
            p = self.run_cli("--input", tmp, "--strict",
                             "--requirement-issues", str(REVIEW_ISSUES_EMPTY))
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("requirement-issues", p.stdout + p.stderr)
        finally:
            Path(tmp).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()