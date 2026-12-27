# -*- coding: utf-8 -*-
"""措辞门禁：禁止词 + 具体性信号的双条件判定。

单条件（只查禁止词）会误杀「提示『保存成功』」这类合格描述；
所以除「命中禁止词」外，还必须验证「没有任何可核对的具体性信号」。
"""
import importlib.util
import json
import subprocess
import unittest.mock as mock
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import wording_gate as WG  # noqa: E402


class TestCheckText(unittest.TestCase):
    def test_hollow_text_is_flagged(self):
        self.assertEqual(WG.check_text("弹窗关闭后页面正常展示"), "正常展示")

    def test_quoted_literal_is_exempt(self):
        """「保存成功」是字面量，可核对——命中禁止词也应放过。"""
        self.assertIsNone(WG.check_text("点击后提示「保存成功」，弹窗关闭"))

    def test_numeric_signal_is_exempt(self):
        self.assertIsNone(WG.check_text("列表从 3 条变为 4 条，操作成功"))

    def test_color_plus_element_is_exempt(self):
        self.assertIsNone(WG.check_text("输入框出现红色边框，校验失败"))

    def test_two_ui_words_is_exempt(self):
        self.assertIsNone(WG.check_text("按钮置灰，弹窗不再出现，操作成功"))

    def test_plain_text_without_banned_word_passes(self):
        self.assertIsNone(WG.check_text("首屏外出现保存按钮"))


class TestScan(unittest.TestCase):
    def test_scans_defects(self):
        report = {"defects": [{"dimension": "7.13", "status": "pending",
                               "symptom": "页面正常展示",
                               "element": {"selector": "label.x"}}]}
        got = WG.scan(report)
        self.assertFalse(got["pass"])
        self.assertEqual(got["flagged"][0]["dimension"], "7.13")
        self.assertEqual(got["flagged"][0]["selector"], "label.x")

    def test_clean_report_passes(self):
        report = {"defects": [{"dimension": "7.13", "status": "confirmed",
                               "symptom": "星号中心比标签低 5px",
                               "element": {"selector": "label.x"}}]}
        self.assertTrue(WG.scan(report)["pass"])

    def test_empty_report_is_not_error(self):
        self.assertEqual(WG.scan({}), {"checked": 0, "flagged": [], "pass": True})


class TestWiring(unittest.TestCase):
    def test_assemble_records_wording_gate(self):
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "report.json"
            rp.write_text(json.dumps({"url": "https://p.test/", "defects": [
                {"dimension": "7.13", "status": "pending", "symptom": "页面正常展示",
                 "element": {"selector": "label"}}]}), encoding="utf-8")
            r = subprocess.run([sys.executable, str(SCRIPTS / "assemble_report.py"),
                                "--report", str(rp), "--write"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            doc = json.loads(rp.read_text(encoding="utf-8"))
        gate = doc["meta"]["wording_gate"]
        self.assertFalse(gate["pass"])
        self.assertEqual(gate["flagged"][0]["pattern"], "正常展示")


class TestRestoreClaimGate(unittest.TestCase):
    """无设计稿时标题/结论不得写「还原度」（机械门禁，不靠 agent 自觉）。"""

    def test_no_design_with_restore_claim_is_flagged(self):
        report = {"title": "首页还原度对比报告",
                  "meta": {"designProvided": False}}
        got = WG.scan_restore_claims(report)
        self.assertFalse(got["pass"])
        self.assertEqual(got["flagged"][0]["field"], "title")

    def test_design_present_allows_restore_claim(self):
        report = {"title": "首页还原度对比报告",
                  "meta": {"designProvided": True}}
        self.assertTrue(WG.scan_restore_claims(report)["pass"])

    def test_unknown_design_state_blocks_restore_claim(self):
        """设计稿状态缺失或非布尔 true 时不允许宣称还原度；普通走查报告不受影响。"""
        for meta in (None, {}, {"designProvided": "false"}, {"designProvided": "true"},
                     {"designProvided": 1}):
            report = {"title": "首页还原度对比报告"}
            if meta is not None:
                report["meta"] = meta
            got = WG.scan_restore_claims(report)
            self.assertFalse(got["pass"], meta)
            self.assertEqual(got["flagged"][0]["field"], "title", meta)
        ordinary = WG.scan_restore_claims({"title": "页面走查报告"})
        self.assertEqual(ordinary["checked"], 1)
        self.assertTrue(ordinary["pass"])

    def test_assemble_accepts_design_provided(self):
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "report.json"
            rp.write_text(json.dumps({"title": "首页还原度对比报告", "defects": []}),
                          encoding="utf-8")
            r = subprocess.run([sys.executable, str(SCRIPTS / "assemble_report.py"),
                                "--report", str(rp), "--design-provided", "false", "--write"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            doc = json.loads(rp.read_text(encoding="utf-8"))
        self.assertIs(doc["meta"]["designProvided"], False)
        self.assertFalse(doc["meta"]["restoreClaimGate"]["pass"])

    def test_generate_reports_blocks_restore_claim_without_design(self):
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "report.json"
            rp.write_text(json.dumps({"title": "x", "meta": {"designProvided": False},
                                      "defects": []}), encoding="utf-8")
            out = Path(td) / "reports"
            r = subprocess.run([sys.executable, str(SCRIPTS / "generate_reports.py"),
                                "--input", str(rp), "--outdir", str(out),
                                "--title", "首页还原度对比报告"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 3, r.stderr[-300:])
            self.assertIn("还原度", r.stderr)
            self.assertFalse((out / "report.html").exists())
            self.assertFalse((out / "report.json").exists())

    def test_generate_reports_blocks_restore_claim_when_design_state_unknown(self):
        """designProvided 缺失或为字符串时不得放行「还原度」结论。"""
        for meta in (None, {}, {"designProvided": "false"}, {"designProvided": "true"}):
            with tempfile.TemporaryDirectory() as td:
                payload = {"title": "x", "defects": []}
                if meta is not None:
                    payload["meta"] = meta
                rp = Path(td) / "report.json"
                rp.write_text(json.dumps(payload), encoding="utf-8")
                out = Path(td) / "reports"
                r = subprocess.run([sys.executable, str(SCRIPTS / "generate_reports.py"),
                                    "--input", str(rp), "--outdir", str(out),
                                    "--title", "首页还原度对比报告"],
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(r.returncode, 3, (meta, r.stderr[-300:]))
                self.assertIn("还原度", r.stderr)
                self.assertFalse((out / "report.html").exists())

    def test_generate_reports_allows_restore_claim_with_design(self):
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "report.json"
            rp.write_text(json.dumps({"title": "x", "meta": {"designProvided": True},
                                      "defects": []}), encoding="utf-8")
            out = Path(td) / "reports"
            r = subprocess.run([sys.executable, str(SCRIPTS / "generate_reports.py"),
                                "--input", str(rp), "--outdir", str(out),
                                "--title", "首页还原度对比报告"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            self.assertTrue((out / "report.html").exists())

    def test_generate_reports_allows_plain_report_when_design_state_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "report.json"
            rp.write_text(json.dumps({"title": "x", "defects": []}), encoding="utf-8")
            out = Path(td) / "reports"
            r = subprocess.run([sys.executable, str(SCRIPTS / "generate_reports.py"),
                                "--input", str(rp), "--outdir", str(out),
                                "--title", "页面走查报告"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            self.assertTrue((out / "report.html").exists())


class TestRestoreClaimGuardFailsClosed(unittest.TestCase):
    def test_guard_unavailable_blocks_report(self):
        """门禁不可用时必须 fail closed，不能把标题里的「还原度」放过去。"""
        path = SCRIPTS / "generate_reports.py"
        spec = importlib.util.spec_from_file_location("generate_reports_guard_test", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
            with mock.patch.dict(sys.modules, {"wording_gate": None}):
                allowed, fields, error = mod.restore_claim_guard(
                    {"meta": {"designProvided": False}, "title": "首页还原度对比报告"})
            self.assertFalse(allowed)
            self.assertEqual(fields, [])
            self.assertIn("措辞门禁不可用", error)
        finally:
            sys.modules.pop(spec.name, None)


if __name__ == "__main__":
    unittest.main()
