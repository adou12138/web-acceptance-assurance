#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""result_check.py — 砺衡正常业务产物核对器（result-check/1）。

目标：用户要求拿到某份业务结果（下载/导出/统计/打印）时，逐字段核对用户最终
取得的产物内容、范围与归属。下载成功只是中间事实；本脚本只做只读核对，
不写台账、不调用 execution_ledger.finish，结论由主体按 runbook-gates §3 映射回填。

设计边界：
- 独立分层：read_artifact → locate → compare → summarize；读取、定位、业务比较
  不合成一个布尔值。
- 六态分账：matched / mismatch / unavailable / unreadable / ambiguous / no_basis。
  mismatch 仅在「适用模板与完整读取范围已核实、明确要求存在的目标确实缺失或
  值确定不符」时给出；定位器不支持、范围不完整、模板变更、识别失败一律不给
  业务失败结论。
- 工具限制不是产品缺陷：缺依赖、格式不支持、超限归 unreadable/unavailable，
  在 capabilities 与逐项 reason 中如实区分。
- 安全：spec 内路径必须相对 --root 且解析后不越界；不执行产物内容。
- 值只保留最小片段（截断 200 字符），不倾倒整表。

CLI：
  python scripts/result_check.py capabilities
  python scripts/result_check.py check --spec <spec.json> --root <工作目录> [--out <结果.json>]

退出码：0=完成判定（至少一项 matched/mismatch）；2=调用错误（spec/参数不合法）；
3=无法完成核验（全部未判定）。调用方必须解析业务结果 JSON，不以进程码判业务通过。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import zipfile
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

TOOL_VERSION = "result-check/1"
SCHEMA = "result-check/1"

# 六态
MATCHED = "matched"
MISMATCH = "mismatch"
UNAVAILABLE = "unavailable"   # 未取得/范围未核实
UNREADABLE = "unreadable"     # 读取失败/格式不支持/超限（工具限制）
AMBIGUOUS = "ambiguous"       # 位置或对象不唯一/定位器不支持
NO_BASIS = "no_basis"         # 依据不足

COMPARE_TYPES = {"text_exact", "number_eq", "count_eq", "date_eq", "set_eq"}

# 读取限额（防解压炸弹与失控范围；超限给未完成范围，不宣称完整读取）
LIMITS = {
    "max_artifact_bytes": 20_000_000,
    "max_member_uncompressed_bytes": 50_000_000,
    "max_total_uncompressed_bytes": 200_000_000,
    "max_cells_per_sheet": 200_000,
    "max_rows_per_table": 50_000,
    "max_paragraphs": 50_000,
    "max_slides": 1_000,
    "max_cell_chars": 10_000,
}

SNIPPET_MAX = 200


class UsageError(Exception):
    """调用错误 → 退出码 2。"""


class VerifyError(Exception):
    """无法完成核验 → 退出码 3。"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _snippet(value):
    """值只保留最小片段，不倾倒整表。"""
    text = "" if value is None else str(value)
    if len(text) > SNIPPET_MAX:
        return text[:SNIPPET_MAX] + "…[截断]"
    return text


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_join(root: Path, rel) -> Path:
    """spec 内路径必须相对 root 且不越界；防绝对路径与 .. 逃逸。"""
    if not isinstance(rel, str) or not rel.strip():
        raise UsageError("路径必须是非空相对字符串")
    candidate = Path(rel)
    if candidate.is_absolute():
        raise UsageError(f"路径必须是相对路径：{rel!r}")
    resolved = (root / candidate).resolve()
    root_resolved = root.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise UsageError(f"路径越界：{rel!r}")
    return resolved


def _require_text(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise UsageError(f"缺少必填字段 {key}（非空字符串）")
    return value


# ---------------------------------------------------------------------------
# 读取层：read_artifact
# ---------------------------------------------------------------------------

class ReaderError(Exception):
    def __init__(self, state, reason):
        super().__init__(reason)
        self.state = state
        self.reason = reason


class Doc:
    """统一中间文档：kind=table | docx | pptx；partial 表示读取范围不完整。"""

    def __init__(self, kind, data, reader, meta=None, partial=False, partial_reason=None):
        self.kind = kind
        self.data = data
        self.reader = reader
        self.meta = meta or {}
        self.partial = partial
        self.partial_reason = partial_reason


def _check_zip_member(zf: zipfile.ZipFile, limits: dict, seen_total: list):
    for info in zf.infolist():
        seen_total[0] += info.file_size
        if info.file_size > limits["max_member_uncompressed_bytes"]:
            raise ReaderError(UNREADABLE,
                              f"压缩包成员过大：{info.filename} 解压后 {info.file_size} 字节超限")
        if seen_total[0] > limits["max_total_uncompressed_bytes"]:
            raise ReaderError(UNREADABLE, "压缩包解压总量超限")


def _ooxml_open(path: Path, limits: dict) -> zipfile.ZipFile:
    if path.stat().st_size == 0:
        raise ReaderError(UNREADABLE, "空文件（0 字节）")
    if path.stat().st_size > limits["max_artifact_bytes"]:
        raise ReaderError(UNREADABLE,
                          f"文件 {path.stat().st_size} 字节超过 max_artifact_bytes 限额")
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ReaderError(UNREADABLE, f"无法按 OOXML 压缩包打开：{exc}") from exc
    _check_zip_member(zf, limits, [0])
    return zf


def _xml_text(elem) -> str:
    return "".join(elem.itertext())


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _iter_elems(elem, local_name: str):
    for node in elem.iter():
        if _strip_ns(node.tag) == local_name:
            yield node


def _child(elem, local_name: str):
    for node in elem:
        if _strip_ns(node.tag) == local_name:
            return node
    return None


def _parse_xml(text: str, what: str) -> ET.Element:
    """XML 解析失败是工具层面的读取失败（文件损坏/格式不符）→ unreadable，
    不让 ParseError 逃逸破坏退出码契约。"""
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ReaderError(UNREADABLE,
                          f"{what} XML 解析失败（文件损坏或格式不符）：{exc}") from exc


def _zip_read(zf: zipfile.ZipFile, member: str, what: str) -> bytes:
    try:
        return zf.read(member)
    except KeyError as exc:
        raise ReaderError(UNREADABLE, f"缺少 {member}，不是有效 {what}") from exc
    except (zipfile.BadZipFile, OSError, EOFError) as exc:
        raise ReaderError(UNREADABLE, f"读取压缩包成员 {member} 失败：{exc}") from exc


def read_csv(path: Path, limits: dict, encoding="utf-8-sig") -> Doc:
    rows = []
    partial = False
    reason = None
    try:
        with path.open("r", encoding=encoding, newline="") as handle:
            for row in csv.reader(handle):
                if len(rows) >= limits["max_rows_per_table"]:
                    partial = True
                    reason = f"行数超过 max_rows_per_table={limits['max_rows_per_table']}，未完整读取"
                    break
                rows.append([_snippet_cell(c, limits) for c in row])
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ReaderError(UNREADABLE,
                          f"CSV 读取失败（编码或格式不符，仅支持 {encoding}）：{exc}") from exc
    if not rows:
        raise ReaderError(UNREADABLE, "CSV 无任何行（空文件或全空行）")
    return Doc("table", {"rows": rows}, "stdlib csv",
               meta={"format": "csv", "encoding": encoding},
               partial=partial, partial_reason=reason)


def _snippet_cell(text: str, limits: dict):
    if text and len(text) > limits["max_cell_chars"]:
        return text[:limits["max_cell_chars"]] + "…[单元格超长截断]"
    return text


_NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NS_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_PRES = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def _col_index(ref: str) -> int:
    """A1 引用 → 0 基列号；无引用属性时由调用方做位置兜底。"""
    letters = re.match(r"([A-Z]+)", ref or "")
    index = 0
    for ch in letters.group(1):
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def _read_shared_strings(zf: zipfile.ZipFile) -> list:
    try:
        root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    strings = []
    for si in _iter_elems(root, "si"):
        parts = [t.text or "" for t in _iter_elems(si, "t")]
        strings.append("".join(parts))
    return strings


def _xlsx_sheet_paths(zf: zipfile.ZipFile) -> dict:
    """工作表名 → 压缩包内路径（经 workbook.xml.rels 解析）。"""
    wb = _parse_xml(_zip_read(zf, "xl/workbook.xml", "XLSX").decode("utf-8"), "workbook.xml")
    rels = _parse_xml(_zip_read(zf, "xl/_rels/workbook.xml.rels", "XLSX").decode("utf-8"),
                      "workbook.xml.rels")
    rel_map = {}
    for rel in rels:
        rel_map[rel.get("Id")] = rel.get("Target")
    sheets = {}
    for sheet in _iter_elems(wb, "sheet"):
        rid = sheet.get(_NS_REL + "id")
        target = rel_map.get(rid)
        if not target:
            continue
        target = target.lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        sheets[sheet.get("name")] = target
    if not sheets:
        raise ReaderError(UNREADABLE, "workbook.xml 中没有工作表")
    return sheets


def _xlsx_cell_value(cell, shared: list) -> tuple:
    """返回 (文本值, 是否公式缓存)。"""
    ctype = cell.get("t")
    formula = _child(cell, "f") is not None
    if ctype == "inlineStr":
        is_el = _child(cell, "is")
        text = "".join(t.text or "" for t in _iter_elems(is_el, "t")) if is_el is not None else ""
        return text, formula
    v = _child(cell, "v")
    raw = v.text or "" if v is not None else ""
    if ctype == "s":
        try:
            return shared[int(raw)], formula
        except (ValueError, IndexError):
            return raw, formula
    if ctype == "str":
        return raw, formula
    if ctype == "b":
        return ("TRUE" if raw.strip() == "1" else "FALSE" if raw.strip() == "0" else raw), formula
    return raw, formula  # 数值/日期：原样返回序列值，不自动转换


def read_xlsx(path: Path, limits: dict) -> Doc:
    zf = _ooxml_open(path, limits)
    try:
        shared = _read_shared_strings(zf)
        sheet_paths = _xlsx_sheet_paths(zf)
        sheets = {}
        formula_cached = False
        partial = False
        partial_reason = None
        total_cells = 0
        for name, member in sheet_paths.items():
            root = _parse_xml(_zip_read(zf, member, "XLSX").decode("utf-8"), f"工作表 {name}")
            grid = {}   # (row_idx, col_idx) -> text
            max_col = -1
            last_row_idx = None   # ECMA-376：行缺 r 属性 = 前一行索引 + 1
            for row in _iter_elems(root, "row"):
                r_attr = row.get("r")
                if (r_attr or "").isdigit():
                    row_idx = int(r_attr) - 1
                elif last_row_idx is not None:
                    row_idx = last_row_idx + 1
                else:
                    row_idx = 0    # 首行即缺 r：按位置 0 兜底，保证行键始终为整数
                last_row_idx = row_idx
                positional = 0
                for cell in list(row):
                    if _strip_ns(cell.tag) != "c":
                        continue
                    ref = cell.get("r")
                    if ref and re.match(r"^[A-Z]+\d+$", ref):
                        col = _col_index(ref)
                        row_idx = int(re.search(r"(\d+)$", ref).group(1)) - 1
                        last_row_idx = row_idx
                    else:
                        col = positional
                    positional += 1
                    value, used_formula = _xlsx_cell_value(cell, shared)
                    formula_cached = formula_cached or used_formula
                    if (row_idx, col) not in grid:
                        total_cells += 1
                        if total_cells > limits["max_cells_per_sheet"]:
                            partial = True
                            partial_reason = (f"单元格总数超过 max_cells_per_sheet="
                                              f"{limits['max_cells_per_sheet']}，未完整读取")
                            break
                    grid[(row_idx, col)] = value
                    max_col = max(max_col, col)
                if partial:
                    break
            if partial:
                break
            row_numbers = sorted({r for (r, _c) in grid})
            rows = []
            for r in row_numbers:
                rows.append([grid.get((r, c), "") for c in range(max_col + 1)])
            sheets[name] = rows
        meta = {
            "format": "xlsx",
            "sheets": {k: len(v) for k, v in sheets.items()},
            "notes": [
                "公式单元格读取的是缓存值（v），不重新计算",
                "日期以存储值原样返回（序列号或文本），不按显示格式转换",
                "合并单元格只有左上角持有值，其余格读到空",
            ],
        }
        if formula_cached:
            meta["notes"].append("检测到公式单元格：实际使用缓存值，模板或数据源变化可能使缓存过期")
        return Doc("table", {"sheets": sheets}, "stdlib ooxml subset",
                   meta=meta, partial=partial, partial_reason=partial_reason)
    finally:
        zf.close()


def read_docx(path: Path, limits: dict) -> Doc:
    zf = _ooxml_open(path, limits)
    try:
        root = _parse_xml(_zip_read(zf, "word/document.xml", "DOCX").decode("utf-8"),
                          "document.xml")
        body = _child(root, "body") or root
        paragraphs = []
        tables = []
        partial = False
        partial_reason = None
        count = 0

        def para_text(p) -> str:
            parts = []
            for node in p.iter():
                local = _strip_ns(node.tag)
                if local == "t" and node.text:
                    parts.append(node.text)
                elif local in ("tab", "br"):
                    parts.append(" ")
            return "".join(parts)

        for child in body:
            local = _strip_ns(child.tag)
            if local == "p":
                count += 1
                if count > limits["max_paragraphs"]:
                    partial = True
                    partial_reason = (f"段落数超过 max_paragraphs={limits['max_paragraphs']}，"
                                      "未完整读取")
                    break
                paragraphs.append(para_text(child))
            elif local == "tbl":
                table_rows = []
                for tr in _iter_elems(child, "tr"):
                    cells = []
                    for tc in _iter_elems(tr, "tc"):
                        cells.append(" ".join(para_text(p) for p in _iter_elems(tc, "p")).strip())
                    if cells:
                        table_rows.append(cells)
                tables.append(table_rows)
        meta = {
            "format": "docx",
            "paragraphs": len(paragraphs),
            "tables": len(tables),
            "notes": [
                "跨文本段（多个 w:t 运行）拆开的字段已按段落拼接",
                "不支持页眉、页脚、文本框、嵌入对象——目标在其中时按未核验处理",
            ],
        }
        return Doc("docx", {"paragraphs": paragraphs, "tables": tables},
                   "stdlib ooxml subset", meta=meta, partial=partial,
                   partial_reason=partial_reason)
    finally:
        zf.close()


_PPTX_TITLE_TYPES = {"title", "ctrTitle"}


def read_pptx(path: Path, limits: dict) -> Doc:
    zf = _ooxml_open(path, limits)
    try:
        slide_names = sorted(
            (n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"(\d+)", n).group(1)))
        if not slide_names:
            raise ReaderError(UNREADABLE, "没有 ppt/slides/slideN.xml，不是有效 PPTX")
        slides = []
        partial = False
        partial_reason = None
        if len(slide_names) > limits["max_slides"]:
            partial = True
            partial_reason = f"页数超过 max_slides={limits['max_slides']}，未完整读取"
            slide_names = slide_names[:limits["max_slides"]]
        for idx, name in enumerate(slide_names, start=1):
            root = _parse_xml(_zip_read(zf, name, "PPTX").decode("utf-8"), f"幻灯片 {name}")
            title = None
            texts = []
            for sp in _iter_elems(root, "sp"):
                ph = None
                for node in sp.iter():
                    if _strip_ns(node.tag) == "ph":
                        ph = node
                        break
                frame_texts = [t.text or "" for t in _iter_elems(sp, "t")]
                frame_text = "".join(frame_texts)
                if ph is not None and ph.get("type") in _PPTX_TITLE_TYPES and title is None:
                    title = frame_text
                texts.append(frame_text)
            slides.append({"page": idx, "title": title, "texts": texts})
        meta = {
            "format": "pptx",
            "slides": len(slides),
            "notes": [
                "标题只认标题占位符（type=title/ctrTitle），普通文本框不充当标题",
                "不支持备注、母版与图形内嵌表格",
            ],
        }
        return Doc("pptx", {"slides": slides}, "stdlib ooxml subset",
                   meta=meta, partial=partial, partial_reason=partial_reason)
    finally:
        zf.close()


REBUILDERS = {
    "csv": read_csv,
    "xlsx": read_xlsx,
    "docx": read_docx,
    "pptx": read_pptx,
}

UNSUPPORTED_FORMATS = {"doc", "xls", "ppt", "rtf", "ods", "odt", "odp"}


def read_artifact(root: Path, artifact: dict, limits: dict) -> Doc:
    fmt = str(artifact.get("format") or "").strip().lower()
    if not fmt:
        raise UsageError("artifact.format 必填（csv/xlsx/docx/pptx/pdf）")
    path = _safe_join(root, artifact["path"])
    if not path.is_file():
        raise ReaderError(UNAVAILABLE, f"产物文件未取得：{artifact['path']}")
    if fmt in REBUILDERS:
        return REBUILDERS[fmt](path, limits)
    if fmt == "pdf":
        raise ReaderError(UNREADABLE,
                          "PDF 文本层读取库（pypdf/pdfminer 等）未安装且不安装全局依赖；"
                          "无法核验 PDF 内容，须人工查看或提供文本层")
    if fmt in UNSUPPORTED_FORMATS:
        raise ReaderError(UNREADABLE,
                          f"旧格式 .{fmt} 无可用转换器，归入 unsupported；"
                          "如需核对须先经授权转换副本（不执行宏、不覆盖原件）")
    raise ReaderError(UNREADABLE, f"未知格式 {fmt!r}，无法读取")


# ---------------------------------------------------------------------------
# 定位层：locate
# ---------------------------------------------------------------------------

class LocateResult:
    def __init__(self, value=None, where=None, state=None, reason=None):
        self.value = value
        self.where = where
        self.state = state      # None 表示定位成功
        self.reason = reason


def _table_context(doc: Doc, locator: dict):
    """返回 (header, rows, 定位上下文名) 或 LocateResult 失败。"""
    if doc.kind != "table":
        return None, None, LocateResult(state=AMBIGUOUS,
                                        reason="表格定位器不适用于该产物类型")
    if "sheets" in doc.data:                       # xlsx
        sheets = doc.data["sheets"]
        sheet_name = locator.get("sheet")
        if sheet_name is None:
            sheet_name = next(iter(sheets))
        if sheet_name not in sheets:
            return None, None, LocateResult(
                state=AMBIGUOUS,
                reason=f"工作表 {sheet_name!r} 不存在（现有：{sorted(sheets)}）；可能是模板变更或定位器不支持")
        rows = sheets[sheet_name]
        context = f"工作表 {sheet_name}"
    else:                                          # csv
        rows = doc.data["rows"]
        context = "CSV"
    header_row = locator.get("header_row")
    header_row = 0 if header_row is None else int(header_row)
    if header_row >= len(rows):
        return None, None, LocateResult(
            state=AMBIGUOUS, reason=f"表头行号 {header_row} 超出实际行数 {len(rows)}（非首行表头？模板变更？）")
    header = rows[header_row]
    body = rows[header_row + 1:]
    return header, body, context


def _find_column(header, name):
    if not isinstance(name, str):
        return None
    for index, cell in enumerate(header):
        if cell is not None and cell.strip() == name.strip():
            return index
    return None


def _match_rows(body, key_col, key):
    matched = []
    for row in body:
        if key_col < len(row) and row[key_col] == str(key):
            matched.append(row)
    return matched


def _locate_table(doc: Doc, locator: dict) -> LocateResult:
    header, body, context = _table_context(doc, locator)
    if isinstance(context, LocateResult):
        return context
    if doc.partial:
        return LocateResult(state=UNAVAILABLE,
                            reason=f"读取范围不完整（{doc.partial_reason}），无法确认目标是否存在")
    key_column = locator.get("key_column")
    key = locator.get("key")
    if key_column is None or key is None:
        return LocateResult(state=AMBIGUOUS, reason="表格定位器需要 key_column 与 key")
    key_idx = _find_column(header, key_column)
    if key_idx is None:
        return LocateResult(state=AMBIGUOUS,
                            reason=f"{context}表头未找到键列 {key_column!r}；可能是模板变更或定位器不支持")
    column = locator.get("column")
    col_idx = _find_column(header, column) if column is not None else key_idx
    if column is not None and col_idx is None:
        return LocateResult(state=AMBIGUOUS,
                            reason=f"{context}表头未找到目标列 {column!r}；可能是模板变更或定位器不支持")
    matched = _match_rows(body, key_idx, key)
    if not matched:
        # 完整读取 + 结构存在 + 明确要求存在的目标记录确实缺失 → 业务结论 mismatch
        return LocateResult(state=MISMATCH,
                            where=f"{context} 键 {key!r}",
                            reason=f"{context}中键列 {key_column!r} 无值为 {key!r} 的记录"
                            "（读取范围完整，确定不存在）")
    if len(matched) > 1:
        occurrence = locator.get("occurrence")
        if occurrence is None:
            return LocateResult(
                state=AMBIGUOUS,
                where=f"{context} 键 {key!r}",
                reason=f"键 {key!r} 命中 {len(matched)} 行且未给 occurrence 消歧，对象不唯一")
        index = int(occurrence) - 1
        if index < 0 or index >= len(matched):
            return LocateResult(state=AMBIGUOUS,
                                reason=f"occurrence={occurrence} 超出命中行数 {len(matched)}")
        matched = [matched[index]]
    row = matched[0]
    value = row[col_idx] if col_idx < len(row) else ""
    where = f"{context} 键 {key!r} 列 {column!r}"
    return LocateResult(value=value, where=where)


def _locate_docx(doc: Doc, locator: dict) -> LocateResult:
    if doc.kind != "docx":
        return LocateResult(state=AMBIGUOUS, reason="DOCX 定位器不适用于该产物类型")
    if doc.partial:
        return LocateResult(state=UNAVAILABLE,
                            reason=f"读取范围不完整（{doc.partial_reason}），无法确认目标是否存在")
    if "table" in locator:
        spec = dict(locator["table"])
        tables = doc.data["tables"]
        anchor = spec.get("anchor")
        candidates = tables
        if anchor is not None:
            candidates = [t for t in tables
                          if any(anchor in cell for row in t for cell in row)]
            if not candidates:
                return LocateResult(state=AMBIGUOUS,
                                    reason=f"未找到包含锚点 {anchor!r} 的表格；可能是模板变更")
        if len(candidates) > 1 and spec.get("table_index") is None:
            return LocateResult(state=AMBIGUOUS,
                                reason=f"锚点命中 {len(candidates)} 个表格且未给 table_index，位置不唯一")
        table = candidates[spec.get("table_index", 0)] if candidates else None
        if not table or len(table) < 1:
            return LocateResult(state=AMBIGUOUS, reason="命中的表格为空")
        header = table[0]
        key_column = spec.get("key_column")
        key = spec.get("key")
        column = spec.get("column", key_column)
        if key_column is None or key is None:
            return LocateResult(state=AMBIGUOUS, reason="DOCX 表格定位器需要 key_column 与 key")
        key_idx = _find_column(header, key_column)
        col_idx = _find_column(header, column)
        if key_idx is None or col_idx is None:
            return LocateResult(state=AMBIGUOUS,
                                reason=f"表头未找到列 {key_column!r}/{column!r}；可能是模板变更")
        matched = [row for row in table[1:]
                   if key_idx < len(row) and row[key_idx] == str(key)]
        if not matched:
            return LocateResult(state=MISMATCH,
                                where=f"DOCX 表格 键 {key!r}",
                                reason=f"表格键列 {key_column!r} 无值为 {key!r} 的行（读取范围完整，确定不存在）")
        if len(matched) > 1 and spec.get("row_occurrence") is None:
            return LocateResult(state=AMBIGUOUS,
                                reason=f"键 {key!r} 命中 {len(matched)} 行且未给 row_occurrence，对象不唯一")
        row = matched[spec.get("row_occurrence", 1) - 1]
        value = row[col_idx] if col_idx < len(row) else ""
        return LocateResult(value=value, where=f"DOCX 表格 键 {key!r} 列 {column!r}")
    anchor = locator.get("anchor")
    if anchor is None:
        return LocateResult(state=AMBIGUOUS,
                            reason="DOCX 定位器需要 anchor（段落锚点）或 table 子对象")
    paragraphs = doc.data["paragraphs"]
    hits = [p for p in paragraphs if anchor in p]
    if not hits:
        return LocateResult(state=MISMATCH,
                            reason=f"全文段落中无锚点 {anchor!r}（读取范围完整，确定不存在）")
    if len(hits) > 1 and locator.get("occurrence") is None:
        return LocateResult(state=AMBIGUOUS,
                            reason=f"锚点 {anchor!r} 命中 {len(hits)} 个段落且未给 occurrence，位置不唯一")
    paragraph = hits[locator.get("occurrence", 1) - 1]
    part = locator.get("part", "after")
    if part == "after":
        pos = paragraph.find(anchor) + len(anchor)
        value = paragraph[pos:].lstrip("：: 　\t")
    else:
        value = paragraph
    return LocateResult(value=value, where=f"DOCX 段落锚点 {anchor!r}")


def _locate_pptx(doc: Doc, locator: dict) -> LocateResult:
    if doc.kind != "pptx":
        return LocateResult(state=AMBIGUOUS, reason="PPTX 定位器不适用于该产物类型")
    slides = doc.data["slides"]
    page = locator.get("page")
    if page is None:
        return LocateResult(state=AMBIGUOUS, reason="PPTX 定位器需要 page（1 基页码）")
    page = int(page)
    if page < 1 or page > len(slides):
        if doc.partial and page > len(slides):
            return LocateResult(state=UNAVAILABLE,
                                reason=f"页码 {page} 超出已读范围 {len(slides)}（读取不完整）")
        return LocateResult(state=AMBIGUOUS,
                            reason=f"页码 {page} 超出实际页数 {len(slides)}")
    slide = slides[page - 1]
    if locator.get("title"):
        title = slide["title"]
        if title is None:
            return LocateResult(state=UNAVAILABLE,
                                reason=f"第 {page} 页没有标题占位符（普通文本框不充当标题），无法按标题核验")
        return LocateResult(value=title, where=f"PPTX 第 {page} 页标题占位符")
    anchor = locator.get("anchor")
    if anchor is None:
        return LocateResult(state=AMBIGUOUS, reason="PPTX 定位器需要 title=true 或 anchor")
    hits = [t for t in slide["texts"] if anchor in t]
    if not hits:
        return LocateResult(state=MISMATCH,
                            reason=f"第 {page} 页文本框中无锚点 {anchor!r}（确定不存在）")
    if len(hits) > 1 and locator.get("occurrence") is None:
        return LocateResult(state=AMBIGUOUS,
                            reason=f"锚点 {anchor!r} 命中 {len(hits)} 个文本框且未给 occurrence，位置不唯一")
    text = hits[locator.get("occurrence", 1) - 1]
    part = locator.get("part", "after")
    if part == "after":
        pos = text.find(anchor) + len(anchor)
        value = text[pos:].lstrip("：: 　\t")
    else:
        value = text
    return LocateResult(value=value, where=f"PPTX 第 {page} 页 锚点 {anchor!r}")


def locate(doc: Doc, locator: dict) -> LocateResult:
    if not isinstance(locator, dict) or not locator:
        return LocateResult(state=AMBIGUOUS, reason="locator 必须是非空对象")
    kind = doc.kind
    if kind == "table":
        return _locate_table(doc, locator)
    if kind == "docx":
        return _locate_docx(doc, locator)
    if kind == "pptx":
        return _locate_pptx(doc, locator)
    return LocateResult(state=AMBIGUOUS, reason=f"未知文档类型 {kind}")


# ---------------------------------------------------------------------------
# 比较层：compare
# ---------------------------------------------------------------------------

_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d",
                 "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S")


def _parse_number(text):
    try:
        return Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        return None


def _parse_int(text):
    try:
        return int(str(text).strip())
    except ValueError:
        return None


def _parse_date(text):
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(str(text).strip(), fmt)
        except ValueError:
            continue
    return None


def compare(expected, actual, compare_type: str, options: dict | None = None):
    """返回 (state, reason)。compare_type 业务语义明确；不做隐藏规范化。"""
    options = options or {}
    if compare_type not in COMPARE_TYPES:
        return AMBIGUOUS, f"未知比较类型 {compare_type!r}（支持：{sorted(COMPARE_TYPES)}）"
    if compare_type == "text_exact":
        exp, act = str(expected), str(actual)
        if options.get("trim"):
            exp, act = exp.strip(), act.strip()
        return (MATCHED, None) if exp == act else (MISMATCH, "文本不一致")
    if compare_type == "number_eq":
        exp_n, act_n = _parse_number(expected), _parse_number(actual)
        if exp_n is None or act_n is None:
            return MISMATCH, ("空值无法按数值比较" if str(actual).strip() == ""
                              else f"无法按数值解析：expected={_snippet(expected)!r} actual={_snippet(actual)!r}")
        tolerance = options.get("tolerance")
        if tolerance is not None:
            ok = abs(exp_n - act_n) <= Decimal(str(tolerance))
        else:
            ok = exp_n == act_n
        return (MATCHED, None) if ok else (MISMATCH, "数值不一致")
    if compare_type == "count_eq":
        exp_i, act_i = _parse_int(expected), _parse_int(actual)
        if exp_i is None or act_i is None:
            return MISMATCH, f"无法按整数计数解析：expected={_snippet(expected)!r} actual={_snippet(actual)!r}"
        return (MATCHED, None) if exp_i == act_i else (MISMATCH, "计数不一致")
    if compare_type == "date_eq":
        exp_d, act_d = _parse_date(expected), _parse_date(actual)
        if exp_d is None or act_d is None:
            return MISMATCH, f"无法按日期解析（支持格式 {_DATE_FORMATS}）：expected={_snippet(expected)!r} actual={_snippet(actual)!r}"
        return (MATCHED, None) if exp_d == act_d else (MISMATCH, "日期不一致")
    if compare_type == "set_eq":
        separator = options.get("separator", "、")
        order_insensitive = bool(options.get("order_insensitive"))
        exp_items = expected if isinstance(expected, list) else [p for p in str(expected).split(separator) if p.strip()]
        act_items = [p for p in str(actual).split(separator) if p.strip()]
        if order_insensitive:
            ok = sorted(map(str, exp_items)) == sorted(act_items)
        else:
            ok = list(map(str, exp_items)) == act_items
        return (MATCHED, None) if ok else (MISMATCH, "集合不一致")
    return AMBIGUOUS, "未实现的比较类型"


# ---------------------------------------------------------------------------
# 依据层
# ---------------------------------------------------------------------------

def load_basis(root: Path, basis: dict, limits: dict) -> dict:
    """读取并核对源依据；不可读或对象键不在依据中 → no_basis。"""
    info = {"path": basis.get("path"), "scope": basis.get("scope"),
            "key": basis.get("key")}
    path = _safe_join(root, basis["path"])
    if not path.is_file():
        info.update({"error": f"依据文件未取得：{basis['path']}", "records": 0})
        return info
    try:
        text = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(text)
            records = data if isinstance(data, list) else data.get("records") if isinstance(data, dict) else None
            if not isinstance(records, list):
                records = [data]
        except json.JSONDecodeError:
            try:
                data = [json.loads(line) for line in text.splitlines() if line.strip()]
                records = data
            except json.JSONDecodeError:
                with path.open("r", encoding="utf-8-sig", newline="") as handle:
                    records = list(csv.reader(handle))
        info["records"] = len(records)
        info["sha256"] = _sha256_of(path)
        key = basis.get("key")
        if key is not None:
            key_text = str(key)
            found = False
            for record in records:
                values = record.values() if isinstance(record, dict) else record
                if any(isinstance(v, str) and v == key_text or v == key
                       for v in (values or [])):
                    found = True
                    break
                if isinstance(record, list) and any(str(v) == key_text for v in record):
                    found = True
                    break
            info["key_found"] = found
            if not found:
                info["error"] = f"依据中未找到对象键 {key_text!r}：预期值无独立来源支撑"
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        info.update({"error": f"依据文件读取失败：{exc}", "records": 0})
    return info


# ---------------------------------------------------------------------------
# 汇总层
# ---------------------------------------------------------------------------

def _iter_identity_scalars(value):
    """产出可作对象标识比较的标量文本（数字/字符串；bool/None 不算标识，容器递归展开）。"""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (str, int, float)):
        yield str(value)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _iter_identity_scalars(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _iter_identity_scalars(v)


def _declared_object_ids(spec: dict) -> list:
    """spec 声明的对象身份：object_id 与 basis.key（文档口径「与 object_id 或 basis 键一致」）。"""
    basis = spec.get("basis")
    candidates = [spec.get("object_id"), basis.get("key") if isinstance(basis, dict) else None]
    ids = []
    for value in candidates:
        if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        text = str(value).strip()
        if text and text not in ids:
            ids.append(text)
    return ids


def _has_identity_anchor(artifact: dict, checks: list, object_ids) -> bool:
    """LH-REASON-13：对象身份锚点判定——expected_sha256，或任一检查的 locator/expected 显式绑定已声明对象标识。

    已声明对象标识 = spec.object_id ∪ spec.basis.key（标量按文本比较，数字 ID 与单元格文本可对齐）；
    两者都没声明时不臆造身份要求（返回 True）；对象标识以产物内 ID 列/键检查或哈希体现。
    """
    if artifact.get("expected_sha256"):
        return True
    wanted = {str(x).strip() for x in (object_ids or []) if str(x).strip()}
    if not wanted:
        return True
    for c in checks:
        if not isinstance(c, dict):
            continue
        for key in ("locator", "expected"):
            for s in _iter_identity_scalars(c.get(key)):
                if s.strip() in wanted:
                    return True
    return False


def summarize(items: list) -> dict:
    mismatches = [it["id"] for it in items if it["state"] == MISMATCH]
    unresolved = [it["id"] for it in items if it["state"] not in (MATCHED, MISMATCH)]
    matched = [it["id"] for it in items if it["state"] == MATCHED]
    states = {}
    for it in items:
        states[it["state"]] = states.get(it["state"], 0) + 1
    if mismatches:
        suggest = "fail"
    elif unresolved:
        suggest = "incomplete"
    elif matched:
        suggest = "pass"
    else:
        suggest = "incomplete"
    return {"total": len(items), "states": states, "matched": matched,
            "mismatches": mismatches, "unresolved": unresolved, "suggest": suggest}


def check_result(spec: dict, root: Path) -> tuple:
    """纯调用入口。返回 (report dict, exit_code)。"""
    if not isinstance(spec, dict):
        raise UsageError("spec 必须是 JSON 对象")
    if not root.is_dir():
        raise UsageError(f"--root 不是存在的目录：{root}")
    artifact = spec.get("artifact")
    if not isinstance(artifact, dict):
        raise UsageError("spec.artifact 必须是对象（path/format/template…）")
    artifact["path"] = _require_text(artifact, "path")
    checks = spec.get("checks")
    if not isinstance(checks, list) or not checks:
        raise UsageError("spec.checks 必须是非空数组（不允许空检查列表通过）")
    seen_ids = set()
    for item in checks:
        if not isinstance(item, dict):
            raise UsageError("checks 每项必须是对象")
        cid = _require_text(item, "id")
        if cid in seen_ids:
            raise UsageError(f"检查 id 重复：{cid}")
        seen_ids.add(cid)
        if not isinstance(item.get("locator"), dict):
            raise UsageError(f"检查 {cid} 缺少 locator 对象")
        if "expected" not in item:
            raise UsageError(f"检查 {cid} 缺少 expected")
        compare_type = item.get("compare", "text_exact")
        if compare_type not in COMPARE_TYPES:
            raise UsageError(f"检查 {cid} 的 compare 类型 {compare_type!r} 不受支持")

    basis_info = None
    basis = spec.get("basis")
    if isinstance(basis, dict) and basis.get("path"):
        basis_info = load_basis(root, basis, LIMITS)
    else:
        basis_info = {"error": "spec 未提供 basis（独立依据）：预期值缺少独立来源核对",
                      "records": 0}

    limits = dict(LIMITS)
    spec_limits = spec.get("limits")
    if isinstance(spec_limits, dict):
        for key, value in spec_limits.items():
            if key in limits and isinstance(value, int) and 0 < value <= limits[key]:
                limits[key] = value

    # 读取产物（整体失败 → 全部 unreadable/unavailable）
    doc = None
    reader_error = None
    try:
        doc = read_artifact(root, artifact, limits)
    except ReaderError as exc:
        reader_error = exc
    except UsageError:
        raise

    artifact_path = _safe_join(root, artifact["path"])
    artifact_meta = {
        "path": artifact["path"], "format": artifact.get("format"),
        "template": artifact.get("template"),
    }
    if artifact_path.is_file():
        artifact_meta["sha256"] = _sha256_of(artifact_path)
        artifact_meta["bytes"] = artifact_path.stat().st_size
    else:
        artifact_meta["sha256"] = None
        artifact_meta["bytes"] = 0

    items = []
    notes = []

    # 归属防冒用：预期 sha256 不符 → 先记一条确定性不符（疑似上一轮/另一对象文件）
    expected_sha = artifact.get("expected_sha256")
    if expected_sha and artifact_meta["sha256"] is not None \
            and expected_sha.lower() != artifact_meta["sha256"]:
        items.append({
            "id": "artifact_identity", "locator": {"type": "file_sha256"},
            "expected": expected_sha, "actual": artifact_meta["sha256"],
            "state": MISMATCH,
            "reason": "产物 sha256 与预期不符：疑似上一轮、另一对象或被替换的文件，"
                      "本文件内容不得冒用为本次结果",
            "evidence_refs": [artifact["path"]],
        })

    # 可选命名核对：不能只凭本机重命名判产品失败
    naming = artifact.get("naming")
    if isinstance(naming, dict) and naming.get("expected_name"):
        actual_name = naming.get("actual_name")
        rule = naming.get("rule")
        if not actual_name:
            items.append({
                "id": "naming", "locator": {"type": "file_name"},
                "expected": naming["expected_name"], "actual": None,
                "state": UNAVAILABLE,
                "reason": "未提供本机实际保存名，命名未核验",
                "evidence_refs": [],
            })
        elif not rule:
            items.append({
                "id": "naming", "locator": {"type": "file_name"},
                "expected": naming["expected_name"], "actual": actual_name,
                "state": UNAVAILABLE,
                "reason": "无已确认命名约定（naming.rule 缺失）：仅记录差异，不判业务失败",
                "evidence_refs": [],
            })
        else:
            state, _ = compare(naming["expected_name"], actual_name, "text_exact",
                               {"trim": True})
            reason = None if state == MATCHED else "按已确认命名约定不符"
            if state == MISMATCH:
                # 系统自动重名（name (1).ext）不算产品失败
                m = re.fullmatch(r"(?P<base>.+) \((?P<n>\d+)\)(?P<ext>\.[^.]+)",
                                 str(actual_name))
                if m and (m.group("base") + m.group("ext")) == str(naming["expected_name"]):
                    state = UNAVAILABLE
                    reason = ("疑似系统自动重命名（同名保存），需人工确认文件归属，"
                              "不判业务失败")
            items.append({
                "id": "naming", "locator": {"type": "file_name", "rule": rule},
                "expected": naming["expected_name"], "actual": actual_name,
                "state": state, "reason": reason, "evidence_refs": [],
            })

    # 身份锚点（LH-REASON-13）：先于字段核验——没有锚点时标题/总数/相同文本不能证明产物属于该对象
    object_ids = _declared_object_ids(spec)
    if not _has_identity_anchor(artifact, checks, object_ids):
        items.append({
            "id": "identity_anchor", "locator": {"type": "object_identity"},
            "expected": object_ids[0] if len(object_ids) == 1 else object_ids, "actual": None,
            "state": NO_BASIS,
            "reason": ("未提供对象身份锚点（expected_sha256，或任一检查的 locator/expected 绑定声明的对象标识 "
                       "object_id/basis.key）：仅凭标题、总数或相同文本不能证明产物属于该对象，字段结论不得当作通过依据；"
                       "请补带对象标识的键/ID 检查或使用可溯源的 expected_sha256"),
            "evidence_refs": [artifact["path"]],
        })

    # 依据不足 → 全部 no_basis
    if basis_info.get("error"):
        for item in checks:
            items.append({
                "id": item["id"], "locator": item["locator"],
                "expected": _snippet(item.get("expected")), "actual": None,
                "state": NO_BASIS, "reason": f"依据不足：{basis_info['error']}",
                "evidence_refs": [p for p in (basis_info.get("path"),) if p],
            })
    elif reader_error is not None:
        for item in checks:
            items.append({
                "id": item["id"], "locator": item["locator"],
                "expected": _snippet(item.get("expected")), "actual": None,
                "state": reader_error.state, "reason": reader_error.reason,
                "evidence_refs": [artifact["path"]],
            })
    else:
        if doc.partial:
            notes.append(f"读取范围不完整：{doc.partial_reason}")
        for item in checks:
            located = locate(doc, item["locator"])
            refs = [artifact["path"]]
            if basis_info.get("path"):
                refs.append(basis_info["path"])
            if located.state is not None:
                items.append({
                    "id": item["id"], "locator": item["locator"],
                    "expected": _snippet(item.get("expected")), "actual": None,
                    "state": located.state,
                    "reason": located.reason or located.state,
                    "evidence_refs": refs, "where": located.where,
                })
                continue
            state, reason = compare(item.get("expected"), located.value,
                                    item.get("compare", "text_exact"),
                                    item.get("options"))
            items.append({
                "id": item["id"], "locator": item["locator"],
                "expected": _snippet(item.get("expected")),
                "actual": _snippet(located.value),
                "state": state, "reason": reason, "evidence_refs": refs,
                "where": located.where,
            })

    if doc is not None:
        reader_meta = dict(doc.meta)
        reader_meta["partial"] = doc.partial
        if doc.partial_reason:
            reader_meta["partial_reason"] = doc.partial_reason
        artifact_meta["reader"] = doc.reader
        artifact_meta["reader_meta"] = reader_meta
    else:
        artifact_meta["reader"] = None
        artifact_meta["reader_meta"] = {"error": reader_error.reason if reader_error else None}

    # LH-AGENT-02：可选表结构检查（重复列/缺列/禁列/行唯一键/分页披露）。
    # 只在 spec 显式给出 table_structure 且产物为表格时执行；不影响上方
    # 逐字段核对的状态语义，findings 单独出账，是否升级为缺陷由主体裁决。
    structure_report = None
    structure_spec = spec.get("table_structure")
    if isinstance(structure_spec, dict) and doc is not None and doc.kind == "table":
        try:
            import field_contract as _fc  # 延迟导入，避免模块级循环依赖
            if "sheets" in doc.data:
                sheet_name = structure_spec.get("sheet") or next(iter(doc.data["sheets"]))
                rows = doc.data["sheets"][sheet_name]
            else:
                rows = doc.data["rows"]
            header_row = int(structure_spec.get("header_row", 0))
            header = rows[header_row]
            body = rows[header_row + 1:]
            findings, disclosures = _fc.check_table(header, body, structure_spec)
            structure_report = {
                "header_row": header_row,
                "columns": header,
                "row_count": len(body),
                "findings": findings,
                "disclosures": disclosures,
            }
            if findings:
                notes.append(f"table_structure：{len(findings)} 项结构发现，"
                             "见 table_structure.findings（不改变字段核对结论）")
        except UsageError as exc:
            structure_report = {"error": f"table_structure 调用错误：{exc}"}
        except Exception as exc:  # noqa: BLE001 — 结构检查失败不破坏主核对
            structure_report = {"error": f"table_structure 未完成：{type(exc).__name__}: {exc}"}

    summary = summarize(items)
    report = {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "case_id": spec.get("case_id"), "attempt_id": spec.get("attempt_id"),
        "object_id": spec.get("object_id"),
        "artifact": artifact_meta,
        "basis": basis_info,
        "checks": items,
        "table_structure": structure_report,
        "summary": summary,
        "limits": limits,
        "notes": notes,
    }
    determined = bool(summary["matched"] or summary["mismatches"])
    return report, (0 if determined else 3)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _capabilities() -> dict:
    optional = {}
    for module in ("openpyxl", "docx", "pptx", "pypdf"):
        try:
            __import__(module)
            optional[module] = True
        except Exception:  # noqa: BLE001 — 模块探测只看可用性
            optional[module] = False
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "formats": {
            "csv": {"status": "ok", "reader": "stdlib csv",
                    "notes": ["支持 UTF-8/UTF-8-sig", "按列名与业务键定位，不靠全文命中"]},
            "xlsx": {"status": "ok", "reader": "stdlib ooxml subset",
                     "notes": ["命名工作表、非首行表头（header_row）",
                               "公式取缓存值并披露", "日期为存储值原样返回",
                               "合并单元格只有左上角持值"]},
            "docx": {"status": "ok", "reader": "stdlib ooxml subset",
                     "notes": ["跨文本段拆开的字段已拼接",
                               "表格定位不从第一段取代",
                               "页眉/页脚/文本框/嵌入对象不支持"]},
            "pptx": {"status": "ok", "reader": "stdlib ooxml subset",
                     "notes": ["标题只认占位符，普通文本框不充当标题"]},
            "pdf": {"status": "unavailable",
                    "reason": "无文本层读取库（不安装全局依赖）；整页文字不作标题"},
            "doc": {"status": "unsupported", "reason": "旧格式无可用转换器；授权转换仅处理副本"},
            "xls": {"status": "unsupported", "reason": "旧格式无可用转换器；授权转换仅处理副本"},
            "ppt": {"status": "unsupported", "reason": "旧格式无可用转换器；授权转换仅处理副本"},
        },
        "limits": LIMITS,
        "optional_dependencies": optional,
        "states": [MATCHED, MISMATCH, UNAVAILABLE, UNREADABLE, AMBIGUOUS, NO_BASIS],
        "exit_codes": {"0": "完成判定（至少一项 matched/mismatch）",
                       "2": "调用错误（spec/参数不合法）",
                       "3": "无法完成核验（全部未判定）"},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="result_check.py", description="正常业务产物核对器（只读）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("capabilities", help="列出格式能力与限额")
    p_check = sub.add_parser("check", help="按 spec 核对产物字段")
    p_check.add_argument("--spec", required=True, help="本轮校验描述 JSON")
    p_check.add_argument("--root", required=True, help="本轮工作目录")
    p_check.add_argument("--out", help="结果 JSON 落盘路径（可选）")

    args = parser.parse_args(argv)
    if args.cmd == "capabilities":
        json.dump(_capabilities(), sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0

    root = Path(args.root)
    spec_path = Path(args.spec)
    if not spec_path.is_file():
        print(f"spec 文件不存在：{args.spec}", file=sys.stderr)
        return 2
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        print(f"spec 无法解析：{exc}", file=sys.stderr)
        return 2
    try:
        report, code = check_result(spec, root)
    except UsageError as exc:
        print(f"调用错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — 顶层安全网：任何未预期异常也不得泄漏
        # traceback 或契约外退出码；调用方必须能拿到 0/2/3 之一并解析结果
        print(f"无法完成核验（未预期异常已按工具限制处理，不判业务结果）："
              f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8", newline="\n")
        except OSError as exc:
            print(f"结果落盘失败（--out {args.out}）：{exc}", file=sys.stderr)
            return 2
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
