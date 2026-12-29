# -*- coding: utf-8 -*-
"""tests/test_result_check.py — 业务产物核对器回归与 W5 反例 A–I。

合成业务数据独立构造预期与产物；禁止从实际值反填预期。
"""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))

import result_check as rc  # noqa: E402

SCRIPT = ROOT / "scripts" / "result_check.py"

XLS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
XLS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
WML = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
AML = "http://schemas.openxmlformats.org/drawingml/2006/main"


# ---------------------------------------------------------------------------
# 合成 OOXML 构造器（只包含读取器所需的成员）
# ---------------------------------------------------------------------------

def make_xlsx(path: Path, sheets: dict, strings: list | None = None,
              formula_cells: dict | None = None):
    """sheets: {name: rows}；rows 为二维表（首行即表头行）。formula_cells:
    {(sheet_name, r_ref): (formula, cached_value)}。"""
    strings = strings if strings is not None else []
    formula_cells = formula_cells or {}
    string_index = {}
    for value in strings:
        string_index.setdefault(value, len(string_index))

    def cell_xml(ref, value, formula=None):
        if formula is not None:
            formula_text, cached = formula
            return f'<c r="{ref}"><f>{formula_text}</f><v>{cached}</v></c>'
        if value is None:
            return f'<c r="{ref}"/>'
        if value in string_index and value != "":
            return f'<c r="{ref}" t="s"><x:v>{string_index[value]}</x:v></c>'
        if value == "":
            return f'<c r="{ref}"/>'
        return f'<c r="{ref}"><x:v>{value}</x:v></c>'

    sheet_files = {}
    sheet_entries = []
    rels_entries = []
    for index, (name, rows) in enumerate(sheets.items(), start=1):
        member = f"xl/worksheets/sheet{index}.xml"
        sheet_files[member] = (
            '<?xml version="1.0"?>\n'
            f'<x:worksheet xmlns:x="{XLS_MAIN}"><x:sheetData>'
            + "".join(
                f'<x:row r="{r}">'
                + "".join(cell_xml(f"{chr(ord('A') + c)}{r}", v,
                                   formula_cells.get((name, f"{chr(ord('A') + c)}{r}")))
                          for c, v in enumerate(row))
                + "</x:row>"
                for r, row in enumerate(rows, start=1))
            + "</x:sheetData></x:worksheet>")
        sheet_entries.append(
            f'<x:sheet name="{name}" sheetId="{index}" r:id="rId{index}"/>')
        rels_entries.append(
            f'<Relationship Id="rId{index}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            f'relationships/worksheet" Target="worksheets/sheet{index}.xml"/>')
    all_strings = sorted(string_index, key=string_index.get)
    members = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        "xl/workbook.xml": (
            '<?xml version="1.0"?>\n'
            f'<x:workbook xmlns:x="{XLS_MAIN}" xmlns:r="{XLS_REL}">'
            f'<x:sheets>{"".join(sheet_entries)}</x:sheets></x:workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0"?>\n'
            f'<Relationships xmlns="{PKG_REL}">{"".join(rels_entries)}</Relationships>'),
        "xl/sharedStrings.xml": (
            '<?xml version="1.0"?>\n'
            f'<x:sst xmlns:x="{XLS_MAIN}">'
            + "".join(f"<x:si><x:t>{v}</x:t></x:si>" for v in all_strings)
            + "</x:sst>"),
        **sheet_files,
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)


def make_docx(path: Path, paragraphs: list, tables: list):
    """paragraphs: 每项为若干 run 文本（跨段拆分字段用子列表表示）。"""
    body = []
    for para in paragraphs:
        runs = para if isinstance(para, list) else [para]
        body.append("<w:p>" + "".join(f"<w:r><w:t>{t}</w:t></w:r>" for t in runs) + "</w:p>")
    for table in tables:
        rows = []
        for row in table:
            rows.append("<w:tr>" + "".join(
                f'<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>'
                for cell in row) + "</w:tr>")
        body.append("<w:tbl>" + "".join(rows) + "</w:tbl>")
    doc = (
        '<?xml version="1.0"?>\n'
        f'<w:document xmlns:w="{WML}"><w:body>' + "".join(body) + "</w:body></w:document>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc)


def make_pptx(path: Path, slides: list):
    """slides: 每项 {"title": str|None, "texts": [...]}。title 走占位符，
    其余为普通文本框。"""
    members = {}
    for index, slide in enumerate(slides, start=1):
        shapes = []
        if slide.get("title") is not None:
            shapes.append(
                f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                f'<p:txBody><a:p><a:r><a:t>{slide["title"]}</a:t></a:r></a:p></p:txBody></p:sp>')
        for text in slide.get("texts", []):
            shapes.append(
                f'<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>'
                f'<p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>')
        members[f"ppt/slides/slide{index}.xml"] = (
            '<?xml version="1.0"?>\n'
            f'<p:sld xmlns:p="{PML}" xmlns:a="{AML}"><p:cSld><p:spTree>'
            + "".join(shapes) + "</p:spTree></p:cSld></p:sld>")
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)


def base_spec(tmp: Path, checks, artifact=None, basis=None, **overrides):
    spec = {
        "case_id": "TC-DEMO-1", "attempt_id": "DEMO-1", "object_id": "ROW-07",
        "artifact": artifact or {"path": "downloads/report.xlsx",
                                 "format": "xlsx", "template": "detail-v1"},
        "basis": basis or {"path": "evidence/source.json",
                           "scope": "本轮同一批次", "key": "ROW-07"},
        "checks": checks,
    }
    spec.update(overrides)
    return spec


SOURCE_RECORDS = [
    {"记录号": "ROW-07", "名称": "春季调查", "份数": "12"},
    {"记录号": "ROW-08", "名称": "秋季普查", "份数": "0"},
]


def write_source(tmp: Path):
    evidence = tmp / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "source.json").write_text(
        json.dumps(SOURCE_RECORDS, ensure_ascii=False), encoding="utf-8")


def run_check(spec, tmp: Path, extra_args=()):
    spec_path = tmp / "spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    out = tmp / "result.json"
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "check", "--spec", str(spec_path),
         "--root", str(tmp), "--out", str(out), *extra_args],
        capture_output=True, text=True, encoding="utf-8")
    return proc, out


def items_by_id(report):
    return {item["id"]: item for item in report["checks"]}


# ---------------------------------------------------------------------------
# 能力披露
# ---------------------------------------------------------------------------

class CapabilitiesTests(unittest.TestCase):
    def test_capabilities_formats_and_states(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "capabilities"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0)
        caps = json.loads(proc.stdout)
        self.assertEqual(caps["tool_version"], "result-check/1")
        for fmt in ("csv", "xlsx", "docx", "pptx"):
            self.assertEqual(caps["formats"][fmt]["status"], "ok", fmt)
        self.assertEqual(caps["formats"]["pdf"]["status"], "unavailable")
        for legacy in ("doc", "xls", "ppt"):
            self.assertEqual(caps["formats"][legacy]["status"], "unsupported", legacy)
        self.assertEqual(set(caps["states"]),
                         {"matched", "mismatch", "unavailable", "unreadable",
                          "ambiguous", "no_basis"})


# ---------------------------------------------------------------------------
# A：Word 封面 + 表格定位；相同值出现在别处不得通过
# ---------------------------------------------------------------------------

class WordTableTests(unittest.TestCase):
    DOCX_PARAGRAPHS = [
        "XX 问卷回收情况报告",
        "报告生成日期：2026-12-27",
        "以下为明细。",
        ["题目：", "调查名称", "  （跨段拆分字段示例）"],
    ]
    DOCX_TABLES = [
        [["题目", "记录号", "答案"],
         ["调查名称", "ROW-07", "春季调查"],
         ["回收份数", "ROW-08", "12"],
         ["问卷编号", "ROW-09", "ROW-07"]],
    ]

    def test_table_value_located_not_from_first_paragraph(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            make_docx(dl / "report.docx", self.DOCX_PARAGRAPHS, self.DOCX_TABLES)
            # 相同值"ROW-07"也出现在"问卷编号"行：定位键必须是 记录号=ROW-07
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"table": {"anchor": "题目", "key_column": "记录号",
                                       "key": "ROW-07", "column": "答案"}}},
            ], artifact={"path": "downloads/report.docx", "format": "docx",
                         "template": "detail-v1"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["name"]["state"], "matched")
            self.assertEqual(items["name"]["where"], "DOCX 表格 键 'ROW-07' 列 '答案'")

    def test_same_value_in_other_row_does_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            # 预期来自独立依据：ROW-07 的答案应为 ROW-07 行的值；
            # 若产物把该字段错放到别的行（如回收份数），按键定位会判缺失
            tables = [["题目", "记录号", "答案"],
                      ["回收份数", "ROW-08", "春季调查"]]
            make_docx(tmp / "report.docx", self.DOCX_PARAGRAPHS, [tables])
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"table": {"anchor": "题目", "key_column": "记录号",
                                       "key": "ROW-07", "column": "答案"}}},
            ], artifact={"path": "report.docx", "format": "docx"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["suggest"], "fail")
            self.assertEqual(items_by_id(report)["name"]["state"], "mismatch")

    def test_split_runs_paragraph_anchor(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            make_docx(tmp / "r.docx",
                      [["答题人数：", "1", "234"]], [])
            spec = base_spec(tmp, [
                {"id": "count", "compare": "count_eq", "expected": 1234,
                 "locator": {"anchor": "答题人数", "part": "after"}}],
                artifact={"path": "r.docx", "format": "docx"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["count"]["state"], "matched")


# ---------------------------------------------------------------------------
# B：Excel 第二工作表、非首行表头、重复键
# ---------------------------------------------------------------------------

class ExcelTests(unittest.TestCase):
    SHEETS = {
        "汇总": [["统计", "份数"], ["合计", 100]],
        "明细": [["模板页头说明"], ["记录号", "名称", "份数"],
                 ["ROW-07", "春季调查", 12],
                 ["ROW-08", "秋季普查", 0],
                 ["ROW-07", "同名不同键干扰", 99]],
    }

    def _workspace(self, tmp: Path):
        write_source(tmp)
        dl = tmp / "downloads"
        dl.mkdir()
        make_xlsx(dl / "report.xlsx", self.SHEETS,
                  strings=["模板页头说明", "记录号", "名称", "份数",
                           "ROW-07", "春季调查", "ROW-08", "秋季普查",
                           "同名不同键干扰", "统计", "合计"])

    def test_second_sheet_header_row_and_key(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._workspace(tmp)
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"sheet": "明细", "header_row": 1,
                             "key_column": "记录号", "key": "ROW-07",
                             "column": "名称", "occurrence": 1}},
                {"id": "count", "compare": "number_eq", "expected": 12,
                 "locator": {"sheet": "明细", "header_row": 1,
                             "key_column": "记录号", "key": "ROW-07",
                             "column": "份数", "occurrence": 1}},
            ])
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["name"]["state"], "matched")
            self.assertEqual(items["count"]["state"], "matched")

    def test_duplicate_key_without_disambiguation_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._workspace(tmp)
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"sheet": "明细", "header_row": 1,
                             "key_column": "记录号", "key": "ROW-07",
                             "column": "名称"}}])
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)  # 唯一检查项未判定
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["name"]
            self.assertEqual(item["state"], "ambiguous")
            self.assertIn("不唯一", item["reason"])

    def test_formula_uses_cached_value_and_discloses(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            make_xlsx(dl / "r.xlsx", {"明细": [["项目", "份数"], ["合计", None]]},
                      strings=["项目", "合计", "份数"],
                      formula_cells={("明细", "B2"): ("SUM(1,1)", 2)})
            spec = base_spec(tmp, [
                {"id": "total", "compare": "number_eq", "expected": 2,
                 "locator": {"sheet": "明细", "key_column": "项目",
                             "key": "合计", "column": "份数"}}],
                artifact={"path": "downloads/r.xlsx", "format": "xlsx"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["total"]["state"], "matched")
            self.assertTrue(any("公式" in n for n in
                                report["artifact"]["reader_meta"]["notes"]))

    def test_missing_key_record_is_deterministic_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._workspace(tmp)
            spec = base_spec(tmp, [
                {"id": "gone", "compare": "text_exact", "expected": "X",
                 "locator": {"sheet": "明细", "header_row": 1,
                             "key_column": "记录号", "key": "ROW-99",
                             "column": "名称"}}])
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["gone"]["state"], "mismatch")
            self.assertIn("确定不存在", items_by_id(report)["gone"]["reason"])

    def test_missing_sheet_is_ambiguous_not_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._workspace(tmp)
            spec = base_spec(tmp, [
                {"id": "x", "compare": "text_exact", "expected": "X",
                 "locator": {"sheet": "不存在", "key_column": "a", "key": "b",
                             "column": "c"}}])
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["x"]["state"], "ambiguous")


# ---------------------------------------------------------------------------
# C：CSV 列顺序改变、前导零、空值与 0
# ---------------------------------------------------------------------------

class CsvTests(unittest.TestCase):
    def test_column_order_leading_zero_empty_vs_zero(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            # 列顺序与依据不同；编号含前导零；一份空值、一份 0
            (dl / "report.csv").write_text(
                "份数,名称,记录号\n12,春季调查,ROW-07\n,秋季普查,ROW-08\n",
                encoding="utf-8-sig")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}},
                {"id": "count", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}},
            ], artifact={"path": "downloads/report.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["name"]["state"], "matched")
            self.assertEqual(items["count"]["state"], "matched")

    def test_leading_zero_not_normalized(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("编号,值\n007,abc\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "num", "compare": "text_exact", "expected": "abc",
                 "locator": {"key_column": "编号", "key": "007", "column": "值"}},
                # 键不规范化：查 "7" 必须确定不存在，不得命中 "007"
                {"id": "no_normalize", "compare": "text_exact", "expected": "abc",
                 "locator": {"key_column": "编号", "key": "7", "column": "值"}}],
                artifact={"path": "r.csv", "format": "csv"},
                basis={"path": "evidence/source.json", "key": "ROW-07"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["num"]["state"], "matched")
            self.assertEqual(items["no_normalize"]["state"], "mismatch")

    def test_empty_value_number_compare_is_mismatch_with_reason(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("编号,份数\nROW-07,\nROW-08,0\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "empty_as_number", "compare": "number_eq", "expected": 0,
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "份数"}},
                {"id": "zero", "compare": "number_eq", "expected": 0,
                 "locator": {"key_column": "编号", "key": "ROW-08", "column": "份数"}},
            ], artifact={"path": "r.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["empty_as_number"]["state"], "mismatch")
            self.assertIn("空值", items["empty_as_number"]["reason"])
            self.assertEqual(items["zero"]["state"], "matched")


# ---------------------------------------------------------------------------
# D：PPT 标题占位符；PDF 无文字层
# ---------------------------------------------------------------------------

class PptPdfTests(unittest.TestCase):
    def test_title_placeholder_only(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            make_pptx(tmp / "r.pptx", [
                {"title": "回收统计", "texts": ["首文本框不是标题", "标题冒名顶替"]},
            ])
            spec = base_spec(tmp, [
                {"id": "title", "compare": "text_exact", "expected": "回收统计",
                 "locator": {"page": 1, "title": True}}],
                artifact={"path": "r.pptx", "format": "pptx"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["title"]["state"], "matched")

    def test_plain_textbox_cannot_serve_as_title(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            make_pptx(tmp / "r.pptx", [{"title": None, "texts": ["回收统计"]}])
            spec = base_spec(tmp, [
                {"id": "title", "compare": "text_exact", "expected": "回收统计",
                 "locator": {"page": 1, "title": True}}],
                artifact={"path": "r.pptx", "format": "pptx"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["title"]
            self.assertEqual(item["state"], "unavailable")
            self.assertIn("占位符", item["reason"])

    def test_pdf_without_text_layer_is_unreadable_not_product_fail(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            (tmp / "r.pdf").write_bytes(b"%PDF-1.4 fake")
            spec = base_spec(tmp, [
                {"id": "x", "compare": "text_exact", "expected": "x",
                 "locator": {"page": 1, "label": "标题"}}],
                artifact={"path": "r.pdf", "format": "pdf"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["x"]
            self.assertEqual(item["state"], "unreadable")
            self.assertIn("pypdf", item["reason"])


# ---------------------------------------------------------------------------
# E：旧轮文件冒用与系统重命名
# ---------------------------------------------------------------------------

class OwnershipTests(unittest.TestCase):
    def test_wrong_sha256_flags_identity_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            good = "编号,名称\nROW-07,春季调查\n"
            (dl / "report.csv").write_text(good, encoding="utf-8")
            # 上一轮文件的哈希（内容不同的另一个文件）
            old = tmp / "old.csv"
            old.write_text("编号,名称\nROW-07,旧数据\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "downloads/report.csv", "format": "csv",
                          "expected_sha256": hashlib.sha256(old.read_bytes()).hexdigest()})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["artifact_identity"]["state"], "mismatch")
            self.assertIn("冒用", items["artifact_identity"]["reason"])
            # 内容本身核对仍进行：不因身份不符抹去字段结论
            self.assertEqual(items["name"]["state"], "matched")
            self.assertEqual(report["summary"]["suggest"], "fail")

    def test_system_duplicate_rename_not_product_fail(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (dl / "report (1).csv").write_text("编号,名称\nROW-07,春季调查\n",
                                               encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "downloads/report (1).csv", "format": "csv",
                          "naming": {"expected_name": "report.csv",
                                     "actual_name": "report (1).csv",
                                     "rule": "产品建议名"}})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["naming"]
            self.assertEqual(item["state"], "unavailable")
            self.assertIn("重命名", item["reason"])
            self.assertNotIn("naming", report["summary"]["mismatches"])

    def test_naming_without_confirmed_rule_is_not_fail(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("编号,名称\nROW-07,春季调查\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "r.csv", "format": "csv",
                          "naming": {"expected_name": "report.csv",
                                     "actual_name": "r.csv"}})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["naming"]["state"], "unavailable")


# ---------------------------------------------------------------------------
# F：读取器缺失、空文件、超限、未知格式
# ---------------------------------------------------------------------------

class LimitAndFailureTests(unittest.TestCase):
    def test_empty_and_corrupt_and_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            (tmp / "empty.csv").write_text("", encoding="utf-8")
            (tmp / "broken.xlsx").write_bytes(b"PK-corrupt")
            (tmp / "weird.dat").write_bytes(b"\x00\x01")
            for name, fmt, state in (("empty.csv", "csv", "unreadable"),
                                     ("broken.xlsx", "xlsx", "unreadable"),
                                     ("weird.dat", "dat", "unreadable")):
                spec = base_spec(tmp, [
                    {"id": "x", "compare": "text_exact", "expected": "x",
                     "locator": {"key_column": "a", "key": "b", "column": "c"}}],
                    artifact={"path": name, "format": fmt})
                proc, out = run_check(spec, tmp)
                self.assertEqual(proc.returncode, 3, name)
                report = json.loads(out.read_text(encoding="utf-8"))
                self.assertEqual(items_by_id(report)["x"]["state"], state, name)

    def test_legacy_doc_is_unsupported(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            (tmp / "r.doc").write_bytes(b"legacy")
            spec = base_spec(tmp, [
                {"id": "x", "compare": "text_exact", "expected": "x",
                 "locator": {"anchor": "a"}}],
                artifact={"path": "r.doc", "format": "doc"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["x"]["state"], "unreadable")

    def test_row_limit_partial_read_blocks_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            lines = "编号,名称\n" + "".join(
                f"ROW-{i:04d},n{i}\n" for i in range(10))
            (dl / "big.csv").write_text(lines, encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "tail", "compare": "text_exact", "expected": "x",
                 "locator": {"key_column": "编号", "key": "ROW-0009", "column": "名称"}}],
                artifact={"path": "downloads/big.csv", "format": "csv"},
                limits={"max_rows_per_table": 5})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["tail"]
            self.assertEqual(item["state"], "unavailable")
            self.assertIn("不完整", item["reason"])


class MalformedInputTests(unittest.TestCase):
    """畸形输入不得破坏 0/2/3 退出码契约：解析失败归 unreadable（工具限制），
    不判业务结果、不泄漏 traceback。"""

    XLS_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    def _make_raw_xlsx(self, path: Path, sheet_xml: str):
        members = {
            "[Content_Types].xml":
                '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                'package/2006/content-types"/>',
            "xl/workbook.xml": (
                '<?xml version="1.0"?>'
                f'<x:workbook xmlns:x="{self.XLS_NS}" xmlns:r="{self.REL_NS}">'
                '<x:sheets><x:sheet name="S" sheetId="1" r:id="rId1"/></x:sheets>'
                '</x:workbook>'),
            "xl/_rels/workbook.xml.rels": (
                '<?xml version="1.0"?><Relationships '
                'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships/worksheet" '
                'Target="worksheets/sheet1.xml"/></Relationships>'),
            "xl/worksheets/sheet1.xml": sheet_xml,
        }
        with zipfile.ZipFile(path, "w") as zf:
            for name, content in members.items():
                zf.writestr(name, content)

    def _run(self, tmp: Path, artifact_name: str, expect_state: str | None = None):
        write_source(tmp)
        spec = base_spec(tmp, [
            {"id": "x", "compare": "text_exact", "expected": "spring",
             "locator": {"sheet": "S", "key_column": "K", "key": "R1", "column": "V"}}],
            artifact={"path": artifact_name, "format": "xlsx"})
        proc, out = run_check(spec, tmp)
        self.assertIn(proc.returncode, (0, 2, 3), f"退出码契约被破坏：{proc.returncode}")
        report = json.loads(out.read_text(encoding="utf-8"))
        item = items_by_id(report)["x"]
        if expect_state is not None:
            self.assertEqual(item["state"], expect_state)
        return item

    def test_rows_without_r_attr_use_previous_plus_one(self):
        # ECMA-376：行缺 r 属性 = 前一行索引 + 1；不得崩溃、不得多行合并
        sheet_xml = (
            '<?xml version="1.0"?>'
            f'<x:worksheet xmlns:x="{self.XLS_NS}"><x:sheetData>'
            '<x:row r="1">'
            '<x:c r="A1" t="inlineStr"><x:is><x:t>K</x:t></x:is></x:c>'
            '<x:c r="B1" t="inlineStr"><x:is><x:t>V</x:t></x:is></x:c></x:row>'
            '<x:row>'
            '<x:c t="inlineStr"><x:is><x:t>R1</x:t></x:is></x:c>'
            '<x:c t="inlineStr"><x:is><x:t>spring</x:t></x:is></x:c></x:row>'
            '</x:sheetData></x:worksheet>')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._make_raw_xlsx(tmp / "r.xlsx", sheet_xml)
            self._run(tmp, "r.xlsx", "matched")

    def test_all_rows_without_r_attr_are_not_merged(self):
        rows_xml = (
            '<x:row><x:c t="inlineStr"><x:is><x:t>K</x:t></x:is></x:c>'
            '<x:c t="inlineStr"><x:is><x:t>V</x:t></x:is></x:c></x:row>'
            '<x:row><x:c t="inlineStr"><x:is><x:t>R1</x:t></x:is></x:c>'
            '<x:c t="inlineStr"><x:is><x:t>spring</x:t></x:is></x:c></x:row>')
        sheet_xml = ('<?xml version="1.0"?>'
                     f'<x:worksheet xmlns:x="{self.XLS_NS}"><x:sheetData>{rows_xml}'
                     '</x:sheetData></x:worksheet>')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._make_raw_xlsx(tmp / "r.xlsx", sheet_xml)
            # 首行 K/V 充当表头，第二行 R1/spring 按"前行+1"落在第 2 行
            item = self._run(tmp, "r.xlsx", "matched")

    def test_mixed_r_and_missing_r_rows(self):
        rows_xml = (
            '<x:row r="1"><x:c r="A1" t="inlineStr"><x:is><x:t>K</x:t></x:is></x:c>'
            '<x:c r="B1" t="inlineStr"><x:is><x:t>V</x:t></x:is></x:c></x:row>'
            '<x:row><x:c t="inlineStr"><x:is><x:t>R1</x:t></x:is></x:c>'
            '<x:c t="inlineStr"><x:is><x:t>spring</x:t></x:is></x:c></x:row>'
            '<x:row r="5"><x:c r="A5" t="inlineStr"><x:is><x:t>R9</x:t></x:is></x:c>'
            '<x:c r="B5" t="inlineStr"><x:is><x:t>other</x:t></x:is></x:c></x:row>')
        sheet_xml = ('<?xml version="1.0"?>'
                     f'<x:worksheet xmlns:x="{self.XLS_NS}"><x:sheetData>{rows_xml}'
                     '</x:sheetData></x:worksheet>')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._make_raw_xlsx(tmp / "r.xlsx", sheet_xml)
            self._run(tmp, "r.xlsx", "matched")   # 缺 r 行 = 第 2 行，不与 r=5 混淆

    def test_truncated_sheet_xml_is_unreadable_not_crash(self):
        sheet_xml = ('<?xml version="1.0"?>'
                     f'<x:worksheet xmlns:x="{self.XLS_NS}"><x:sheetData>'
                     '<x:row r="1"><x:c r="A1" t="inlineStr"><x:is><x:t>K</x:t>')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._make_raw_xlsx(tmp / "r.xlsx", sheet_xml)
            item = self._run(tmp, "r.xlsx", "unreadable")
            self.assertIn("解析失败", item["reason"])

    def test_truncated_docx_xml_is_unreadable_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with zipfile.ZipFile(tmp / "r.docx", "w") as zf:
                zf.writestr("word/document.xml",
                            '<?xml version="1.0"?><w:document '
                            'xmlns:w="http://schemas.openxmlformats.org/'
                            'wordprocessingml/2006/main"><w:body><w:p>')
            item = self._run_docx(tmp, "r.docx")
            self.assertEqual(item["state"], "unreadable")
            self.assertIn("解析失败", item["reason"])

    def _run_docx(self, tmp: Path, artifact_name: str):
        write_source(tmp)
        spec = base_spec(tmp, [
            {"id": "x", "compare": "text_exact", "expected": "x",
             "locator": {"anchor": "签约日期"}}],
            artifact={"path": artifact_name, "format": "docx"})
        proc, out = run_check(spec, tmp)
        self.assertEqual(proc.returncode, 3)
        report = json.loads(out.read_text(encoding="utf-8"))
        return items_by_id(report)["x"]

    def test_csv_invalid_utf8_is_unreadable_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            (tmp / "gbk.csv").write_bytes("编号,名称\nROW-07,春季\n".encode("gbk"))
            spec = base_spec(tmp, [
                {"id": "x", "compare": "text_exact", "expected": "春季",
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "gbk.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["x"]
            self.assertEqual(item["state"], "unreadable")
            self.assertIn("读取失败", item["reason"])


# ---------------------------------------------------------------------------
# G：部分判定组合与空检查集
# ---------------------------------------------------------------------------

class CombinationTests(unittest.TestCase):
    def _two_checks_spec(self, tmp, second_locator):
        return base_spec(tmp, [
            {"id": "ok", "compare": "text_exact", "expected": "春季调查",
             "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}},
            {"id": "pending", "compare": "text_exact", "expected": "x",
             "locator": second_locator}],
            artifact={"path": "r.csv", "format": "csv"})

    def test_one_matched_one_unresolved_is_incomplete_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("记录号,名称\nROW-07,春季调查\n", encoding="utf-8")
            spec = self._two_checks_spec(
                tmp, {"key_column": "记录号", "key": "ROW-07", "column": "不存在列"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["suggest"], "incomplete")
            self.assertEqual(report["summary"]["matched"], ["ok"])
            self.assertIn("pending", report["summary"]["unresolved"])

    def test_one_failed_one_unresolved_keeps_fail_and_gap(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("记录号,名称\nROW-07,错误值\n", encoding="utf-8")
            spec = self._two_checks_spec(tmp, {"key_column": "记录号",
                                               "key": "ROW-07", "column": "缺失列"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["suggest"], "fail")
            self.assertEqual(report["summary"]["mismatches"], ["ok"])
            self.assertIn("pending", report["summary"]["unresolved"])

    def test_empty_checks_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            spec = base_spec(tmp, [])
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("空检查", proc.stderr)

    def test_all_unjudged_exit_3(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            spec = base_spec(tmp, [
                {"id": "x", "compare": "text_exact", "expected": "x",
                 "locator": {"key_column": "a", "key": "b", "column": "c"}}],
                artifact={"path": "missing.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["x"]["state"], "unavailable")


# ---------------------------------------------------------------------------
# 依据（no_basis）与路径安全
# ---------------------------------------------------------------------------

class BasisTests(unittest.TestCase):
    def test_missing_basis_file_is_no_basis(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("编号,名称\nROW-07,春季调查\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "downloads/r.csv", "format": "csv"},
                basis={"path": "evidence/absent.json", "key": "ROW-07"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["name"]["state"], "no_basis")

    def test_key_absent_in_basis_is_no_basis(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("编号,名称\nROW-07,春季调查\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "编号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "downloads/r.csv", "format": "csv"},
                basis={"path": "evidence/source.json", "key": "ROW-99"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["name"]["state"], "no_basis")
            self.assertIn("对象键", items_by_id(report)["name"]["reason"])

    def test_path_escape_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            spec = base_spec(tmp, [
                {"id": "x", "compare": "text_exact", "expected": "x",
                 "locator": {"key_column": "a", "key": "b", "column": "c"}}],
                artifact={"path": "../outside.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("越界", proc.stderr)


# ---------------------------------------------------------------------------
# H：正式 TC 多字段一次 FINISH；独立后续目标另册（台账映射契约）
# ---------------------------------------------------------------------------

LEDGER_CONTEXT = {"target_url": "https://example.invalid/test",
                  "environment": "test", "application_version": "build-1",
                  "feature_flags": {"export": True},
                  "role_scope": ["editor"], "dependency_mode": "sandbox"}


class LedgerMappingTests(unittest.TestCase):
    def _ledger_env(self, tmp: Path):
        """复用示例设计（case_data schema 1.0），只替换断言为多字段映射。"""
        sys.path.insert(0, str(ROOT / "scripts"))
        import execution_ledger as el
        design = json.loads((ROOT / "examples" / "cases-example.json")
                            .read_text(encoding="utf-8-sig"))
        tc = design["testcases"][0]
        tc["assertions"] = [
            {"check": "名称=春季调查", "expect": "春季调查",
             "oracle": "导出明细 记录号=ROW-07 的名称列"},
            {"check": "份数=12", "expect": "12",
             "oracle": "导出明细 记录号=ROW-07 的份数列"},
        ]
        return el, design, LEDGER_CONTEXT

    def test_multi_field_finish_mapping(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,错误名,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}},
                {"id": "count", "compare": "number_eq", "expected": 12,
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            report, code = rc.check_result(spec, tmp)
            self.assertEqual(code, 0)
            items = items_by_id(report)
            # 映射：matched/mismatch → check/actual/matched:boolean/evidence_verified
            assertions = [
                {"check": "名称=春季调查",
                 "actual": f"{items['name']['state']}:{items['name']['actual']}",
                 "matched": items["name"]["state"] == "matched",
                 "evidence_verified": True},
                {"check": "份数=12",
                 "actual": f"{items['count']['state']}:{items['count']['actual']}",
                 "matched": items["count"]["state"] == "matched",
                 "evidence_verified": True},
            ]
            el, design, context = self._ledger_env(tmp)
            workspace = tmp / "ledger"
            artifact_abs = str((tmp / "downloads" / "report.csv").resolve())
            attempt = "A-H1"
            el.initialize(workspace, design, context, "ROUND-1", [])
            el.begin(workspace, design, context, attempt, "TC-NAME-001", "导出并核对")
            # 确定业务失败 → FAIL；缺口不抹去失败
            payload = el.finish(workspace, design, context, attempt, "FAIL",
                                "报表字段核对：名称不符；份数相符",
                                [artifact_abs], assertions, "product", ["BUG-1"],
                                "无写入")
            self.assertEqual(payload["status"], "FAIL")
            self.assertFalse(payload["assertions"][0]["matched"])
            self.assertTrue(payload["assertions"][1]["matched"])

    def test_required_field_unverified_is_blocked_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("记录号,名称\nROW-07,春季调查\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}},
                {"id": "lost", "compare": "text_exact", "expected": "X",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "不存在列"}}],
                artifact={"path": "r.csv", "format": "csv"})
            report, code = rc.check_result(spec, tmp)
            self.assertEqual(code, 0)
            items = items_by_id(report)
            self.assertEqual(items["lost"]["state"], "ambiguous")
            # 必需项未核 → 不给 PASS；断言只写已核字段，未核项进 actual/缺口说明
            el, design, context = self._ledger_env(tmp)
            workspace = tmp / "ledger"
            attempt = "A-H2"
            el.initialize(workspace, design, context, "ROUND-1", [])
            el.begin(workspace, design, context, attempt, "TC-NAME-001", "导出并核对")
            evidence = str((tmp / "r.csv").resolve())
            with self.assertRaises(ValueError):
                # PASS 需要全部设计断言 matched 且覆盖——缺失份数断言时必须拒绝
                el.finish(workspace, design, context, attempt, "PASS",
                          "名称相符；份数断言未核（产物缺列，定位失败）",
                          [evidence],
                          [{"check": "名称=春季调查", "actual": "matched:春季调查",
                            "matched": True, "evidence_verified": True}],
                          "none", [], "无写入")


# ---------------------------------------------------------------------------
# I：知识场景的降级行为（KB 不可用时按原文与产物继续核验）
# ---------------------------------------------------------------------------

class KnowledgeDegradationTests(unittest.TestCase):
    def test_check_works_without_any_knowledge(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "r.csv").write_text("记录号,名称\nROW-07,春季调查\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "r.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["suggest"], "pass")


# ---------------------------------------------------------------------------
# W4：真实知识样例的离线决策回放（帮助480 / M08_R084 → 定位决策差异）
# ---------------------------------------------------------------------------

class KnowledgeReplayTests(unittest.TestCase):
    """两个真实知识样例如何改变核对动作。

    样例1（wjx_help id=480，Word 自定义模板）：答题结果位置由模板指定，
    评分值与普通回答使用不同域。决策改变：先取当前模板、题序、业务标识与
    所需值类型——不把第一段当标题/答案，不把评分展示值与普通答案混用。
    样例2（M08_R084，占比一致性）：resolve 实测 partial 且引用 unresolved。
    决策：只提核对分母/筛选/时间/舍入的疑问，不据此生成正式相等断言；
    无独立依据时不得把占比差异判成产品缺陷。
    """

    def test_help_480_template_field_in_table_not_first_paragraph(self):
        """评分值展示在正文段落、普通答案在表格：按键定位取普通答案域。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            dl = tmp / "downloads"
            dl.mkdir()
            # 模板产物：第一段是评分展示值（不同域），表格才是普通答案
            make_docx(dl / "report.docx",
                      ["问卷评分：4.5（评分展示域）", "模板导出明细如下"],
                      [[["题目", "记录号", "答案"],
                        ["调查名称", "ROW-07", "春季调查"]]])
            spec = base_spec(tmp, [
                # 错误做法反证：把第一段当答案来源会取到评分域
                {"id": "naive_first_paragraph", "compare": "text_exact",
                 "expected": "春季调查",
                 "locator": {"anchor": "问卷评分", "part": "after"}},
                # 按 480 的决策：取表格中 记录号=ROW-07 的普通答案域
                {"id": "answer_field", "compare": "text_exact",
                 "expected": "春季调查",
                 "locator": {"table": {"anchor": "题目", "key_column": "记录号",
                                       "key": "ROW-07", "column": "答案"}}}],
                artifact={"path": "downloads/report.docx", "format": "docx",
                          "template": "custom-v2"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["naive_first_paragraph"]["state"], "mismatch")
            self.assertEqual(items["answer_field"]["state"], "matched")
            # 两个域分开核对，评分值不与普通答案混用
            self.assertNotEqual(items["naive_first_paragraph"]["actual"],
                                items["answer_field"]["actual"])

    def test_m08_r084_unresolved_rule_does_not_become_product_fail(self):
        """统计规则未确认（partial/unresolved）：无独立依据 → no_basis，不判错。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = tmp / "downloads"
            dl.mkdir()
            (dl / "stat.xlsx").write_bytes(b"placeholder")
            # 依据文件只有"页面展示占比"，没有导出口径的分母/筛选/时间/舍入约定
            (tmp / "evidence").mkdir()
            (tmp / "evidence" / "page-stat.json").write_text(
                json.dumps([{"object": "问卷X", "page_ratio": "66.7%"}],
                           ensure_ascii=False), encoding="utf-8")
            make_xlsx(dl / "stat.xlsx", {"统计": [["对象", "导出占比"], ["问卷X", 66.7]]},
                      strings=["对象", "问卷X", "导出占比"])
            spec = base_spec(tmp, [
                {"id": "ratio", "compare": "number_eq", "expected": 66.7,
                 "locator": {"sheet": "统计", "key_column": "对象", "key": "问卷X",
                             "column": "导出占比"}}],
                artifact={"path": "downloads/stat.xlsx", "format": "xlsx"},
                # 依据缺失口径：预期值只来自未解析规则 → 不构成可靠判据
                basis={"path": "evidence/page-stat.json", "key": "不存在于依据的对象键"})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 3)
            report = json.loads(out.read_text(encoding="utf-8"))
            item = items_by_id(report)["ratio"]
            self.assertEqual(item["state"], "no_basis")
            self.assertNotEqual(item["state"], "mismatch")
            self.assertIn("依据", item["reason"])
            # 疑点保留在 unresolved，不进 mismatches
            self.assertIn("ratio", report["summary"]["unresolved"])
            self.assertEqual(report["summary"]["mismatches"], [])


class IdentityAnchorTests(unittest.TestCase):
    """LH-REASON-13 §3：先验对象身份再验字段/汇总；无身份锚点不得凭标题/总数碰巧相同通过。"""

    def test_count_equal_to_id_does_not_bind_identity(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (tmp / 'evidence/source.json').write_text(
                json.dumps([{'记录号': '12', '份数': 12}]), encoding='utf-8')
            (dl / 'report.csv').write_text(
                '记录号,名称,份数\n08,春季调查,12\n', encoding='utf-8')
            spec = base_spec(tmp, [dict(id='cnt', compare='text_exact', expected='12',
                locator=dict(key_column='名称', key='春季调查', column='份数'))],
                artifact=dict(path='downloads/report.csv', format='csv'))
            spec['object_id'] = spec['basis']['key'] = '12'
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(report['summary']['suggest'], 'incomplete')
            self.assertIn('identity_anchor', report['summary']['unresolved'])

    def test_other_record_cannot_borrow_identity(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / 'report.csv').write_text(
                '记录号,名称,份数\nROW-07,春季调查,0\nROW-08,其他,12\n', encoding='utf-8')
            spec = base_spec(tmp, [
                dict(id='identity', compare='text_exact', expected='ROW-07',
                     locator=dict(key_column='记录号', key='ROW-07', column='记录号')),
                dict(id='cnt', compare='text_exact', expected='12',
                     locator=dict(key_column='记录号', key='ROW-08', column='份数'))],
                artifact=dict(path='downloads/report.csv', format='csv'))
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(report['summary']['suggest'], 'incomplete')
            self.assertIn('cnt', report['summary']['unresolved'])
            self.assertNotIn('cnt', report['summary']['matched'])

    def test_explicit_record_id_row_passes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = tmp / "downloads"
            dl.mkdir()
            (tmp / "evidence").mkdir()
            (tmp / "evidence" / "source.json").write_text(
                json.dumps([{"记录号": "12", "名称": "春季调查", "份数": 12}],
                           ensure_ascii=False), encoding="utf-8")
            (dl / "report.csv").write_text(
                "记录号,名称,份数\n12,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "cnt", "compare": "count_eq", "expected": 12,
                 "locator": {"key_column": "记录号", "key": "12", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            spec["object_id"] = "12"
            spec["basis"] = {"path": "evidence/source.json", "scope": "本轮",
                             "key": "12", "identity_column": "记录号"}
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertNotIn("identity_anchor", items)
            self.assertEqual(items["cnt"]["state"], "matched")
            self.assertEqual(report["summary"]["suggest"], "pass")

    def test_verified_row_value_mismatch_remains_fail(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,春季调查,0\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "cnt", "compare": "number_eq", "expected": 12,
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            spec["basis"] = dict(spec["basis"], identity_column="记录号")
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["cnt"]["state"], "mismatch")
            self.assertEqual(report["summary"]["suggest"], "fail")
            self.assertIn("cnt", report["summary"]["mismatches"])

    def test_other_record_conflict_independent_of_check_order(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,春季调查,0\nROW-08,其他,12\n",
                encoding="utf-8")
            checks = [
                dict(id="cnt", compare="text_exact", expected="12",
                     locator=dict(key_column="记录号", key="ROW-08", column="份数")),
                dict(id="identity", compare="text_exact", expected="ROW-07",
                     locator=dict(key_column="记录号", key="ROW-07", column="记录号")),
            ]
            spec = base_spec(tmp, checks,
                             artifact={"path": "downloads/report.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["identity"]["state"], "matched")
            self.assertEqual(items["cnt"]["state"], "no_basis")
            self.assertEqual(report["summary"]["suggest"], "incomplete")
            self.assertIn("cnt", report["summary"]["unresolved"])
            self.assertNotIn("cnt", report["summary"]["matched"])

    def test_two_keys_same_verified_row_both_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "名称", "key": "春季调查", "column": "名称"}},
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            spec["basis"] = dict(spec["basis"], identity_column="记录号")
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["name"]["state"], "matched")
            self.assertEqual(items["cnt"]["state"], "matched")
            self.assertEqual(report["summary"]["suggest"], "pass")

    def test_same_file_other_sheet_same_row_number_not_reused(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            sheets = {
                "Sheet1": [["记录号", "名称", "份数"], ["ROW-07", "春季调查", "0"]],
                "Sheet2": [["记录号", "名称", "份数"],
                           ["ROW-08", "其他", "12"],
                           ["ROW-07", "春季调查", "0"]],
            }
            make_xlsx(dl / "report.xlsx", sheets, strings=[
                "记录号", "名称", "份数", "ROW-07", "ROW-08",
                "春季调查", "其他", "0", "12"])
            spec = base_spec(tmp, [
                {"id": "identity", "compare": "text_exact", "expected": "ROW-07",
                 "locator": {"sheet": "Sheet1", "key_column": "记录号",
                             "key": "ROW-07", "column": "记录号"}},
                {"id": "own_sheet_target", "compare": "text_exact", "expected": "0",
                 "locator": {"sheet": "Sheet2", "key_column": "记录号",
                             "key": "ROW-07", "column": "份数"}},
                {"id": "other_row_same_index", "compare": "text_exact", "expected": "12",
                 "locator": {"sheet": "Sheet2", "key_column": "记录号",
                             "key": "ROW-08", "column": "份数"}}],
                artifact={"path": "downloads/report.xlsx", "format": "xlsx"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["identity"]["state"], "matched")
            self.assertEqual(items["own_sheet_target"]["state"], "matched")
            self.assertEqual(items["other_row_same_index"]["state"], "no_basis")
            self.assertEqual(report["summary"]["suggest"], "incomplete")
            self.assertIn("other_row_same_index", report["summary"]["unresolved"])
            self.assertNotIn("other_row_same_index", report["summary"]["matched"])

    def test_file_sha256_identity_paths(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._workspace(tmp)
            make_pptx(tmp / "report.pptx", [{"title": "回收统计", "texts": []}])
            make_pptx(tmp / "old.pptx", [{"title": "旧标题", "texts": []}])
            good_hash = hashlib.sha256((tmp / "report.pptx").read_bytes()).hexdigest()
            bad_hash = hashlib.sha256((tmp / "old.pptx").read_bytes()).hexdigest()
            base = [
                {"id": "title", "compare": "text_exact", "expected": "回收统计",
                 "locator": {"page": 1, "title": True}}]
            good_spec = base_spec(
                tmp, base,
                artifact={"path": "report.pptx", "format": "pptx",
                          "expected_sha256": good_hash})
            proc, out = run_check(good_spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertNotIn("identity_anchor", items_by_id(report))
            self.assertEqual(report["summary"]["suggest"], "pass")
            bad_spec = copy.deepcopy(good_spec)
            bad_spec["artifact"]["expected_sha256"] = bad_hash
            proc, out = run_check(bad_spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["artifact_identity"]["state"], "mismatch")
            self.assertEqual(report["summary"]["suggest"], "fail")

    def test_scoped_summary_cross_object_and_no_declared_object(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            make_xlsx(dl / "report.xlsx", {
                "明细": [["记录号", "名称", "项目", "份数"],
                         ["ROW-07", "春季调查", "明细", "12"],
                         ["合计", "汇总", "合计", "12"]],
                "汇总": [["项目", "份数"], ["合计", "12"]],
                "对照": [["记录号", "份数"], ["ROW-08", "12"]],
            }, strings=["记录号", "名称", "项目", "份数", "合计", "汇总",
                        "ROW-07", "ROW-08", "春季调查", "明细", "12"])
            spec = base_spec(tmp, [
                {"id": "identity", "compare": "text_exact", "expected": "ROW-07",
                 "locator": {"sheet": "明细", "key_column": "记录号",
                             "key": "ROW-07", "column": "记录号"}},
                {"id": "detail", "compare": "text_exact", "expected": "12",
                 "locator": {"sheet": "明细", "key_column": "记录号",
                             "key": "ROW-07", "column": "份数"}},
                {"id": "same_sheet_summary", "compare": "text_exact", "expected": "12",
                 "locator": {"sheet": "明细", "key_column": "项目",
                             "key": "合计", "column": "份数"}},
                {"id": "summary", "compare": "text_exact", "expected": "12",
                 "locator": {"sheet": "汇总", "key_column": "项目",
                             "key": "合计", "column": "份数"}},
                {"id": "cross_object", "compare": "text_exact", "expected": "12",
                 "locator": {"sheet": "对照", "key_column": "记录号",
                             "key": "ROW-08", "column": "份数"}}],
                artifact={"path": "downloads/report.xlsx", "format": "xlsx"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["same_sheet_summary"]["state"], "matched")
            self.assertEqual(items["summary"]["state"], "matched")
            self.assertEqual(items["cross_object"]["state"], "matched")
            self.assertEqual(report["summary"]["suggest"], "pass")

            (tmp / "plain.csv").write_text("名称,份数\n春季调查,12\n", encoding="utf-8")
            plain_spec = base_spec(tmp, [
                {"id": "row", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "名称", "key": "春季调查", "column": "份数"}}],
                artifact={"path": "plain.csv", "format": "csv"},
                basis={"path": "evidence/source.json", "scope": "本轮"})
            plain_spec.pop("object_id", None)
            proc, out = run_check(plain_spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertNotIn("identity_anchor", items_by_id(report))
            self.assertEqual(report["summary"]["suggest"], "pass")

    def test_duplicate_identity_rows_not_silently_passed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,春季调查,12\nROW-07,重复,12\n",
                encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "identity", "compare": "text_exact", "expected": "ROW-07",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "记录号"}},
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            spec["basis"] = dict(spec["basis"], identity_column="记录号")
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["cnt"]["state"], "ambiguous")
            self.assertEqual(report["summary"]["suggest"], "incomplete")
            self.assertNotIn("cnt", report["summary"]["matched"])

    def test_identity_column_input_validation(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._workspace(tmp)
            (tmp / "r.csv").write_text("记录号,份数\nROW-07,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}}],
                artifact={"path": "r.csv", "format": "csv"})
            for bad in ("", "   ", 123, None):
                spec["basis"] = dict({"path": "evidence/source.json", "key": "ROW-07"},
                                     identity_column=bad)
                proc, _out = run_check(spec, tmp)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("identity_column", proc.stderr)

    def test_file_hash_does_not_bind_wrong_row_in_multirow_table(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,春季调查,0\nROW-08,其他,12\n",
                encoding="utf-8")
            sha = hashlib.sha256((dl / "report.csv").read_bytes()).hexdigest()
            spec = base_spec(tmp, [
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-08", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv",
                          "expected_sha256": sha})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["artifact_identity"]["state"] if "artifact_identity" in items else "absent",
                             "absent")
            self.assertEqual(items["cnt"]["state"], "no_basis")
            self.assertEqual(report["summary"]["suggest"], "incomplete")
            self.assertIn("cnt", report["summary"]["unresolved"])
            self.assertNotIn("cnt", report["summary"]["matched"])

    def test_missing_other_object_key_is_conflict_not_product_fail(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-07,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "identity", "compare": "text_exact", "expected": "ROW-07",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "记录号"}},
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-99", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            spec["basis"] = dict(spec["basis"], identity_column="记录号")
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["identity"]["state"], "matched")
            self.assertEqual(items["cnt"]["state"], "no_basis")
            self.assertIn("ROW-99", items["cnt"]["reason"])
            self.assertEqual(report["summary"]["suggest"], "incomplete")
            self.assertNotIn("cnt", report["summary"]["mismatches"])

    def test_object_id_and_basis_key_are_not_implicit_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (tmp / "evidence" / "source.json").write_text(
                json.dumps([{"记录号": "ROW-12", "名称": "春季调查", "份数": 12}],
                           ensure_ascii=False), encoding="utf-8")
            (dl / "report.csv").write_text(
                "记录号,名称,份数\nROW-12,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-12", "column": "份数"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            spec["object_id"] = "12"
            spec["basis"] = {"path": "evidence/source.json", "scope": "本轮", "key": "ROW-12"}
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertIn("identity_anchor", report["summary"]["unresolved"])
            self.assertEqual(report["summary"]["suggest"], "incomplete")

    def _workspace(self, tmp):
        write_source(tmp)
        dl = tmp / "downloads"
        dl.mkdir()
        return dl

    def test_wrong_adjacent_object_same_title_and_count_does_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            # 相邻对象导出：名称与份数碰巧与 ROW-07 相同，但记录号是 ROW-08
            (dl / "report.csv").write_text("记录号,名称,份数\nROW-08,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "identity", "compare": "text_exact", "expected": "ROW-07",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "记录号"}},
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}},
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "份数"}},
            ], artifact={"path": "downloads/report.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(items["identity"]["state"], "mismatch")
            self.assertEqual(items["title"]["state"], "mismatch")
            self.assertNotEqual(report["summary"]["suggest"], "pass")
            self.assertEqual(report["summary"]["suggest"], "fail")

    def test_correct_object_with_identity_anchor_passes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text("记录号,名称,份数\nROW-07,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "identity", "compare": "text_exact", "expected": "ROW-07",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "记录号"}},
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}},
            ], artifact={"path": "downloads/report.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertNotIn("identity_anchor", items)
            self.assertEqual(items["identity"]["state"], "matched")
            self.assertEqual(report["summary"]["suggest"], "pass")

    def test_no_identity_anchor_marks_no_basis_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            (dl / "report.csv").write_text("记录号,名称,份数\nROW-07,春季调查,12\n", encoding="utf-8")
            # 检查只绑名称（不含对象标识 ROW-07）且无 expected_sha256 → 无身份锚点
            spec = base_spec(tmp, [
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "名称", "key": "春季调查", "column": "名称"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["title"]["state"], "matched")
            self.assertEqual(items["identity_anchor"]["state"], "no_basis")
            self.assertIn("身份锚点", items["identity_anchor"]["reason"])
            self.assertIn("identity_anchor", report["summary"]["unresolved"])
            self.assertNotEqual(report["summary"]["suggest"], "pass")

    def test_expected_sha256_acts_as_identity_anchor(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            body = "记录号,名称,份数\nROW-07,春季调查,12\n"
            (dl / "report.csv").write_text(body, encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "名称", "key": "春季调查", "column": "名称"}}],
                artifact={"path": "downloads/report.csv", "format": "csv",
                          "expected_sha256": hashlib.sha256((dl / "report.csv").read_bytes()).hexdigest()})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertNotIn("identity_anchor", items)
            self.assertEqual(report["summary"]["suggest"], "pass")

    def test_basis_key_counts_as_declared_identity_when_object_id_absent(self):
        """审核补充：文档口径「object_id 或 basis 键一致」——只声明 basis.key 也要强制身份锚点。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dl = self._workspace(tmp)
            # 相邻对象导出：标题/份数与 ROW-07 相同，记录号是 ROW-08
            (dl / "report.csv").write_text("记录号,名称,份数\nROW-08,春季调查,12\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "名称", "key": "春季调查", "column": "名称"}},
                {"id": "cnt", "compare": "text_exact", "expected": "12",
                 "locator": {"key_column": "份数", "key": "12", "column": "份数"}},
            ], artifact={"path": "downloads/report.csv", "format": "csv"})
            del spec["object_id"]          # 宿主只通过 basis.key=ROW-07 声明对象
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            items = items_by_id(report)
            self.assertEqual(items["identity_anchor"]["state"], "no_basis")
            self.assertEqual(items["identity_anchor"]["expected"], "ROW-07")
            self.assertNotEqual(report["summary"]["suggest"], "pass")
            self.assertIn("identity_anchor", report["summary"]["unresolved"])

    def test_numeric_object_id_requires_anchor_and_matches_string_scalar(self):
        """审核补充：数字对象标识同样需要锚点；锚点标量按文本比较，数字 ID 可与单元格文本对齐。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "evidence").mkdir()
            (tmp / "downloads").mkdir()
            (tmp / "evidence" / "source.json").write_text(json.dumps(
                [{"记录号": "12345", "名称": "春季调查"}], ensure_ascii=False), encoding="utf-8")
            (tmp / "downloads" / "report.csv").write_text(
                "记录号,名称\n12345,春季调查\n", encoding="utf-8")
            spec = base_spec(tmp, [
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "名称", "key": "春季调查", "column": "名称"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"},
                object_id=12345,
                basis={"path": "evidence/source.json", "scope": "本轮", "key": 12345})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(items_by_id(report)["identity_anchor"]["state"], "no_basis")
            self.assertNotEqual(report["summary"]["suggest"], "pass")
            # 检查以字符串 ID 定位 → 视为绑定该对象的锚点
            spec2 = dict(spec, checks=[
                {"id": "title", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "12345", "column": "名称"}}])
            proc2, out2 = run_check(spec2, tmp)
            report2 = json.loads(out2.read_text(encoding="utf-8"))
            self.assertNotIn("identity_anchor", items_by_id(report2))
            self.assertEqual(report2["summary"]["suggest"], "pass")


class TableStructureTests(unittest.TestCase):
    """LH-AGENT-02：可选 table_structure 检查（不影响既有字段核对语义）。"""

    def _csv_spec(self, tmp: Path, structure):
        (tmp / "downloads").mkdir(parents=True, exist_ok=True)
        (tmp / "downloads" / "report.csv").write_text(
            "记录号,名称,记录号,份数\nROW-07,春季调查,ROW-07,12\n",
            encoding="utf-8-sig")
        spec = base_spec(tmp, [
            {"id": "name", "compare": "text_exact", "expected": "春季调查",
             "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}}],
            artifact={"path": "downloads/report.csv", "format": "csv"},
            table_structure=structure)
        return spec

    def test_duplicate_column_detected_via_optional_structure_check(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            spec = self._csv_spec(tmp, {"must_columns": ["名称", "份数"]})
            proc, out = run_check(spec, tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            # 既有字段核对语义不变
            self.assertEqual(items_by_id(report)["name"]["state"], "matched")
            # 结构发现单独出账
            structure = report["table_structure"]
            kinds = [f["kind"] for f in structure["findings"]]
            self.assertIn("duplicate_column", kinds)
            self.assertEqual(structure["findings"][0]["columns"], ["记录号"])
            self.assertTrue(any("table_structure" in n for n in report["notes"]))

    def test_no_structure_key_keeps_output_shape(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            (tmp / "downloads").mkdir(parents=True, exist_ok=True)
            (tmp / "downloads" / "report.csv").write_text(
                "记录号,名称\nROW-07,春季调查\n", encoding="utf-8-sig")
            spec = base_spec(tmp, [
                {"id": "name", "compare": "text_exact", "expected": "春季调查",
                 "locator": {"key_column": "记录号", "key": "ROW-07", "column": "名称"}}],
                artifact={"path": "downloads/report.csv", "format": "csv"})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertIsNone(report["table_structure"])

    def test_pagination_allowed_disclosed_not_flagged(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_source(tmp)
            (tmp / "downloads").mkdir(parents=True, exist_ok=True)
            (tmp / "downloads" / "report.csv").write_text(
                "记录号,名称\nROW-07,春季调查\n", encoding="utf-8-sig")
            spec = self._csv_spec(tmp, {"declared_row_total": 10,
                                        "pagination_allowed": True})
            proc, out = run_check(spec, tmp)
            report = json.loads(out.read_text(encoding="utf-8"))
            kinds = [f["kind"] for f in report["table_structure"]["disclosures"]]
            self.assertIn("pagination_disclosed", kinds)
            self.assertNotIn("pagination_gap",
                             [f["kind"] for f in report["table_structure"]["findings"]])


if __name__ == "__main__":
    unittest.main()
