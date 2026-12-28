"""LH-AGENT-02：字段契约与跨载体一致性（field-contract/1）。

通用机械能力：字段契约分类（必返/条件性/允许额外/禁止/有意差异/未确认网页能力）
与表结构检查（重复列、缺列、禁列、行唯一性、分页披露），按载体独立核对。
只做结构核对与披露，不判定业务断言；不含任何具体业务词。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import field_contract as fc  # noqa: E402


CATEGORIES = {"must_return", "conditional", "extra_allowed", "forbidden",
              "intentional_difference", "unconfirmed_web_capability"}


def _contract():
    return {"contract_id": "C1", "source": "需求原文 §2", "fields": [
        {"name": "title", "category": "must_return"},
        {"name": "status", "category": "must_return"},
        {"name": "remark", "category": "conditional", "condition": "已设置备注"},
        {"name": "share_secret", "category": "forbidden"},
        {"name": "operator_note", "category": "extra_allowed"},
        {"name": "web_only_summary", "category": "intentional_difference"},
        {"name": "web_capability_x", "category": "unconfirmed_web_capability"},
    ]}


class FieldContractClassifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _classify(self, contract):
        path = self.dir / "contract.json"
        path.write_text(json.dumps(contract, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "classified.json"
        rc = fc.main(["classify", "--contract", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def test_all_six_categories_classified(self):
        rc, report = self._classify(_contract())
        self.assertEqual(rc, 0)
        self.assertEqual(set(report["counts"]), CATEGORIES)
        self.assertEqual(report["counts"]["must_return"], 2)
        self.assertEqual(report["counts"]["forbidden"], 1)
        self.assertEqual(report["counts"]["unconfirmed_web_capability"], 1)

    def test_unknown_category_is_usage_error(self):
        bad = _contract()
        bad["fields"][0]["category"] = "sometimes"
        rc, _ = self._classify(bad)
        self.assertEqual(rc, 2)

    def test_duplicate_field_name_is_usage_error(self):
        bad = _contract()
        bad["fields"].append({"name": "title", "category": "forbidden"})
        rc, _ = self._classify(bad)
        self.assertEqual(rc, 2)

    def test_field_without_category_is_disclosed_unassigned(self):
        bad = _contract()
        bad["fields"].append({"name": "mystery"})
        rc, report = self._classify(bad)
        self.assertEqual(rc, 0)
        self.assertIn("mystery", report["unassigned_fields"])


class FieldContractStructureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _structure(self, tables, spec):
        tables_path = self.dir / "tables.json"
        tables_path.write_text(json.dumps({"tables": tables}, ensure_ascii=False),
                               encoding="utf-8")
        spec_path = self.dir / "spec.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "structure.json"
        rc = fc.main(["structure", "--tables", str(tables_path), "--spec", str(spec_path),
                      "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def test_duplicate_serial_column_detected_even_when_values_complete(self):
        # 重复序号列即使字段值完整也能被识别
        tables = [{"carrier_id": "preview", "kind": "preview",
                   "header": ["序号", "标题", "序号", "状态"],
                   "rows": [["1", "对象A", "1", "正常"]]}]
        spec = {"must_columns": ["标题", "状态"]}
        rc, report = self._structure(tables, spec)
        self.assertEqual(rc, 0)
        carrier = report["carriers"][0]
        dup = next(f for f in carrier["findings"] if f["kind"] == "duplicate_column")
        self.assertEqual(dup["columns"], ["序号"])

    def test_declared_multilevel_headers_not_misreported(self):
        # 合法多级表头：重复列名已在 duplicate_headers_allowed 声明，不误报
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["姓名", "得分", "姓名"], "rows": [["张三", "90", "姓名"]]}]
        spec = {"duplicate_headers_allowed": ["姓名"], "must_columns": ["得分"]}
        rc, report = self._structure(tables, spec)
        carrier = report["carriers"][0]
        kinds = [f["kind"] for f in carrier["findings"]]
        self.assertNotIn("duplicate_column", kinds)

    def test_preview_duplicate_but_file_clean_locates_problem_to_carrier(self):
        tables = [
            {"carrier_id": "preview", "kind": "preview",
             "header": ["序号", "标题", "序号"], "rows": [["1", "对象A", "1"]]},
            {"carrier_id": "file", "kind": "export",
             "header": ["序号", "标题"], "rows": [["1", "对象A"]]},
        ]
        spec = {"must_columns": ["标题"]}
        rc, report = self._structure(tables, spec)
        by_id = {c["carrier_id"]: c for c in report["carriers"]}
        kinds_preview = [f["kind"] for f in by_id["preview"]["findings"]]
        kinds_file = [f["kind"] for f in by_id["file"]["findings"]]
        self.assertIn("duplicate_column", kinds_preview)
        self.assertNotIn("duplicate_column", kinds_file)

    def test_missing_must_column_and_forbidden_column_flagged(self):
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["标题", "share_secret"], "rows": [["对象A", "x"]]}]
        spec = {"must_columns": ["标题", "状态"], "forbidden_columns": ["share_secret"]}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("missing_column", kinds)
        self.assertIn("forbidden_column", kinds)

    def test_web_only_field_not_automatically_a_defect(self):
        # 仅存在于主站且未承诺返回的字段：不在 forbidden_columns 中就不判缺陷
        tables = [{"carrier_id": "page", "kind": "page",
                   "header": ["标题", "web_only_summary"], "rows": [["A", "x"]]}]
        spec = {"must_columns": ["标题"]}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertNotIn("forbidden_column", kinds)
        self.assertNotIn("extra_column_defect", kinds)

    def test_duplicate_row_key_detected(self):
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["对象ID", "标题"],
                   "rows": [["ID1", "A"], ["ID1", "A复制"]]}]
        spec = {"unique_key": ["对象ID"]}
        rc, report = self._structure(tables, spec)
        dup = next(f for f in report["carriers"][0]["findings"]
                   if f["kind"] == "duplicate_row_key")
        self.assertEqual(dup["rows"], [0, 1])

    def test_allowed_pagination_difference_not_misreported(self):
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["标题"], "rows": [["A"], ["B"]]}]
        spec = {"declared_row_total": 10, "pagination_allowed": True}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertNotIn("pagination_gap", kinds)
        self.assertIn("pagination_disclosed", " ".join(kinds) +
                      str(report["carriers"][0].get("disclosures", [])))

    def test_unallowed_pagination_gap_is_flagged(self):
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["标题"], "rows": [["A"], ["B"]]}]
        spec = {"declared_row_total": 10, "pagination_allowed": False}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("pagination_gap", kinds)

    def test_misaligned_row_detected(self):
        # 错位：行单元格数与表头不一致
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["标题", "状态", "份数"],
                   "rows": [["对象A", "正常"], ["对象B", "正常", "3", "多余格"]]}]
        spec = {"must_columns": ["标题"]}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("misaligned_row", kinds)
        mis = next(f for f in report["carriers"][0]["findings"]
                   if f["kind"] == "misaligned_row")
        self.assertEqual(mis["rows"], [0, 1])

    def test_empty_required_cell_detected(self):
        # 空值/不可用状态：必返列出现空值
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["标题", "状态"],
                   "rows": [["对象A", ""], ["对象B", "正常"]]}]
        spec = {"must_columns": ["标题", "状态"]}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("empty_required_cell", kinds)
        empty = next(f for f in report["carriers"][0]["findings"]
                     if f["kind"] == "empty_required_cell")
        self.assertEqual(empty["column"], "状态")
        self.assertEqual(empty["rows"], [0])

    def test_link_column_relation_checked(self):
        # 链接与对应记录的关系：声明的链接列出现空值即披露
        tables = [{"carrier_id": "file", "kind": "export",
                   "header": ["标题", "详情链接"],
                   "rows": [["对象A", "/d/1"], ["对象B", ""]]}]
        spec = {"must_columns": ["标题"], "link_columns": ["详情链接"]}
        rc, report = self._structure(tables, spec)
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("link_column_empty", kinds)

    def test_csv_carrier_file_is_read(self):
        csv_path = self.dir / "result.csv"
        csv_path.write_text("标题,状态\n对象A,正常\n", encoding="utf-8-sig")
        tables = [{"carrier_id": "file", "kind": "export", "path": str(csv_path)}]
        spec = {"must_columns": ["状态"]}
        rc, report = self._structure(tables, spec)
        self.assertEqual(rc, 0)
        carrier = report["carriers"][0]
        self.assertNotIn("missing_column", [f["kind"] for f in carrier["findings"]])


if __name__ == "__main__":
    unittest.main()
