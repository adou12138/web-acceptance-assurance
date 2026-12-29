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
    def __init__(self, value=None, where=None, state=None, reason=None, meta=None):
        self.value = value
        self.where = where
        self.state = state      # None 表示定位成功
        self.reason = reason
        # 内部定位证据（文件内作用域/实际数据行/键列等），不直接写入 CLI 输出
        self.meta = meta or {}


def _table_context(doc: Doc, locator: dict):
    """返回 (header, body, context, scope) 或 (None, None, LocateResult, None) 失败。"""
    if doc.kind != "table":
        return None, None, LocateResult(state=AMBIGUOUS,
                                        reason="表格定位器不适用于该产物类型"), None
    if "sheets" in doc.data:                       # xlsx
        sheets = doc.data["sheets"]
        sheet_name = locator.get("sheet")
        if sheet_name is None:
            sheet_name = next(iter(sheets))
        if sheet_name not in sheets:
            return None, None, LocateResult(
                state=AMBIGUOUS,
                reason=f"工作表 {sheet_name!r} 不存在（现有：{sorted(sheets)}）；可能是模板变更或定位器不支持"), None
        rows = sheets[sheet_name]
        context = f"工作表 {sheet_name}"
        scope_head = ("xlsx", sheet_name)
    else:                                          # csv
        rows = doc.data["rows"]
        context = "CSV"
        scope_head = ("csv", None)
    header_row = locator.get("header_row")
    header_row = 0 if header_row is None else int(header_row)
    if header_row >= len(rows):
        return None, None, LocateResult(
            state=AMBIGUOUS, reason=f"表头行号 {header_row} 超出实际行数 {len(rows)}（非首行表头？模板变更？）"), None
    header = rows[header_row]
    body = rows[header_row + 1:]
    return header, body, context, (scope_head[0], scope_head[1], header_row)


def _find_column(header, name):
    if not isinstance(name, str):
        return None
    for index, cell in enumerate(header):
        if cell is not None and cell.strip() == name.strip():
            return index
    return None


def _match_rows(body, key_col, key):
    matched = []
    for row_index, row in enumerate(body):
        if key_col < len(row) and row[key_col] == str(key):
            matched.append((row_index, row))
    return matched


def _locate_table(doc: Doc, locator: dict) -> LocateResult:
    header, body, context, scope = _table_context(doc, locator)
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
    base_meta = {"table": True, "scope": scope, "header_row": scope[2],
                 "header": header, "body": body, "context": context,
                 "key_column": key_column, "key": str(key),
                 "column": column if column is not None else key_column,
                 "key_idx": key_idx, "col_idx": col_idx}
    matched = _match_rows(body, key_idx, key)
    if not matched:
        # 完整读取 + 结构存在 + 明确要求存在的目标记录确实缺失 → 业务结论 mismatch
        return LocateResult(state=MISMATCH,
                            where=f"{context} 键 {key!r}",
                            reason=f"{context}中键列 {key_column!r} 无值为 {key!r} 的记录"
                            "（读取范围完整，确定不存在）",
                            meta=dict(base_meta, row_index=None))
    occurrence_used = False
    if len(matched) > 1:
        occurrence = locator.get("occurrence")
        if occurrence is None:
            return LocateResult(
                state=AMBIGUOUS,
                where=f"{context} 键 {key!r}",
                reason=f"键 {key!r} 命中 {len(matched)} 行且未给 occurrence 消歧，对象不唯一",
                meta=dict(base_meta, row_index=None))
        index = int(occurrence) - 1
        if index < 0 or index >= len(matched):
            return LocateResult(state=AMBIGUOUS,
                                reason=f"occurrence={occurrence} 超出命中行数 {len(matched)}",
                                meta=dict(base_meta, row_index=None))
        matched = [matched[index]]
        occurrence_used = True
    row_index, row = matched[0]
    value = row[col_idx] if col_idx < len(row) else ""
    where = f"{context} 键 {key!r} 列 {column!r}"
    return LocateResult(value=value, where=where,
                        meta=dict(base_meta, row_index=row_index, row=row,
                                  occurrence_used=occurrence_used))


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
        if anchor is not None:
            matched_tables = [(idx, t) for idx, t in enumerate(tables)
                              if any(anchor in cell for row in t for cell in row)]
            if not matched_tables:
                return LocateResult(state=AMBIGUOUS,
                                    reason=f"未找到包含锚点 {anchor!r} 的表格；可能是模板变更")
            if len(matched_tables) > 1 and spec.get("table_index") is None:
                return LocateResult(state=AMBIGUOUS,
                                    reason=f"锚点命中 {len(matched_tables)} 个表格且未给 table_index，位置不唯一")
            table_index = int(spec.get("table_index", 0))
            if table_index < 0 or table_index >= len(matched_tables):
                return LocateResult(state=AMBIGUOUS,
                                    reason=f"table_index={table_index} 超出命中表格数 {len(matched_tables)}")
            table_pos, table = matched_tables[table_index]
        else:
            table_index = int(spec.get("table_index", 0))
            if table_index < 0 or table_index >= len(tables):
                return LocateResult(state=AMBIGUOUS,
                                    reason=f"table_index={table_index} 超出表格数 {len(tables)}")
            table_pos, table = table_index, tables[table_index]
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
        body = table[1:]
        base_meta = {"table": True, "scope": ("docx-table", table_pos, 0),
                     "header_row": 0, "header": header, "body": body,
                     "context": "DOCX 表格", "key_column": key_column,
                     "key": str(key), "column": column,
                     "key_idx": key_idx, "col_idx": col_idx}
        matched = [(idx, row) for idx, row in enumerate(body)
                   if key_idx < len(row) and row[key_idx] == str(key)]
        if not matched:
            return LocateResult(state=MISMATCH,
                                where=f"DOCX 表格 键 {key!r}",
                                reason=f"表格键列 {key_column!r} 无值为 {key!r} 的行（读取范围完整，确定不存在）",
                                meta=dict(base_meta, row_index=None))
        occurrence_used = False
        if len(matched) > 1:
            if spec.get("row_occurrence") is None:
                return LocateResult(state=AMBIGUOUS,
                                    reason=f"键 {key!r} 命中 {len(matched)} 行且未给 row_occurrence，对象不唯一",
                                    meta=dict(base_meta, row_index=None))
            occurrence_used = True
        occurrence_index = int(spec.get("row_occurrence", 1)) - 1
        if occurrence_index < 0 or occurrence_index >= len(matched):
            return LocateResult(state=AMBIGUOUS,
                                reason=f"row_occurrence={spec.get('row_occurrence')} 超出命中行数 {len(matched)}",
                                meta=dict(base_meta, row_index=None))
        row_index, row = matched[occurrence_index]
        value = row[col_idx] if col_idx < len(row) else ""
        return LocateResult(value=value, where=f"DOCX 表格 键 {key!r} 列 {column!r}",
                            meta=dict(base_meta, row_index=row_index, row=row,
                                      occurrence_used=occurrence_used))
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

def _scalar_id_text(value):
    """只接受声明层标量标识（str/int/float）；bool/None/容器不充当 ID。"""
    if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    text = str(value).strip()
    return text or None


def _declared_object_ids(spec: dict) -> list:
    """spec 声明的目标对象身份：object_id 优先；仅其缺失时兼容使用 basis.key。

    basis.key 仍是来源记录键，不能与 object_id 自动互为别名；字段 expected 值不是身份声明。
    """
    basis = spec.get("basis")
    obj = _scalar_id_text(spec.get("object_id"))
    if obj:
        return [obj]
    key = _scalar_id_text(basis.get("key")) if isinstance(basis, dict) else None
    return [key] if key else []


def _table_locator_meta(located):
    """表格定位器携带的内部证据（含确定缺失/歧义的键列信息）；非表格返回 None。"""
    if located is None:
        return None
    meta = getattr(located, "meta", None)
    if not isinstance(meta, dict) or not meta.get("table"):
        return None
    return meta


def _table_meta(located):
    """成功定位的表格结果才提供行级证据；非表格/失败返回 None。"""
    if located is None or located.state is not None:
        return None
    return _table_locator_meta(located)


def _row_cell(meta: dict, column_name):
    header = meta.get("header") or []
    row = meta.get("row") or []
    idx = _find_column(header, column_name)
    if idx is None or idx >= len(row):
        return None
    value = row[idx]
    return "" if value is None else str(value).strip()


def _location_key(artifact_path: str, meta: dict):
    """文件 + 工作表/表格 + 实际数据行 + 表头位置，不能只比行号。"""
    return (artifact_path, meta.get("scope"), meta.get("row_index"))


def _resolve_identity_anchor(artifact: dict, artifact_path: str, artifact_meta: dict,
                             spec: dict, checks: list, located_results: list,
                             object_ids) -> dict:
    """解析可信目标行（不依赖 checks 排序）。

    - expected_sha256 仅实际哈希相等时证明文件身份；不替代行归属。
    - 表格优先用显式身份列（basis.identity_column）值、读回身份列的身份检查，或按目标 ID
      显式键定位的成功行；不把普通 expected/列序号/页码/文件名等碰巧相等当锚点。
    - 作用域为文件内工作表/表格 + 表头 + 实际数据行；可多键定位同一行，不默认取重复首行。
    """
    info = {
        "object_ids": list(object_ids),
        "identity_columns": set(),
        "anchor_key_columns": set(),
        "trusted_locations": set(),
        "trusted_by_scope": {},
        "hash_valid": False,
        "ambiguous": False,
        "ambiguity_reasons": [],
        "has_anchor": False,
    }
    expected_sha = artifact.get("expected_sha256")
    actual_sha = artifact_meta.get("sha256")
    if expected_sha and actual_sha is not None:
        info["hash_valid"] = str(expected_sha).lower() == str(actual_sha).lower()
    if not object_ids:
        info["has_anchor"] = info["hash_valid"]
        return info
    wanted = set(object_ids)
    basis = spec.get("basis") if isinstance(spec.get("basis"), dict) else {}
    declared_col = basis.get("identity_column")
    declared_col = declared_col.strip() if isinstance(declared_col, str) and declared_col.strip() else None
    if declared_col:
        info["identity_columns"].add(declared_col)

    successes = []
    for check, res in zip(checks, located_results):
        meta = _table_meta(res)
        if meta is not None:
            successes.append((check, res, meta))

    # 读回身份列本身且值与预期都指向已声明目标的检查，可确认该键列是身份列。
    for check, res, meta in successes:
        if meta.get("column") == meta.get("key_column"):
            exp = _scalar_id_text(check.get("expected"))
            val = _scalar_id_text(res.value)
            if exp in wanted and val in wanted:
                info["identity_columns"].add(meta.get("key_column"))

    # 向后兼容：旧 spec 没有 identity_column/身份读回时，按 locator 的显式键 key=目标 ID
    # 识别锚点键列（只认 key/key_column 语义键，不认任意叶子或字段 expected）。
    # 注意：这只是显式定位目标行，不等于把该列声明为跨检查的全局身份列。
    if not info["identity_columns"]:
        for _check, _res, meta in successes:
            if str(meta.get("key")) in wanted:
                info["anchor_key_columns"].add(meta.get("key_column"))

    for _check, _res, meta in successes:
        row_matches = False
        if declared_col:
            row_matches = _row_cell(meta, declared_col) in wanted
        elif info["identity_columns"]:
            row_matches = any(_row_cell(meta, col) in wanted
                              for col in info["identity_columns"] if col)
        elif info["anchor_key_columns"]:
            row_matches = (meta.get("key_column") in info["anchor_key_columns"]
                           and str(meta.get("key")) in wanted)
        else:
            row_matches = str(meta.get("key")) in wanted
        if not row_matches:
            continue
        # 同名/同身份多行且未以 occurrence 明示消歧 → 身份不唯一，不静默取首行。
        if info["identity_columns"] and not meta.get("occurrence_used"):
            header = meta.get("header") or []
            body = meta.get("body") or []
            duplicate = False
            for col in info["identity_columns"]:
                idx = _find_column(header, col)
                if idx is None:
                    continue
                hits = sum(1 for row in body
                           if idx < len(row) and str(row[idx]).strip() in wanted)
                if hits > 1:
                    duplicate = True
                    break
            if duplicate:
                info["ambiguous"] = True
                info["ambiguity_reasons"].append(
                    f"{meta.get('context')}身份列命中多行目标值，无法唯一判定目标行")
                continue
        loc = _location_key(artifact_path, meta)
        info["trusted_locations"].add(loc)
        scope = meta.get("scope")
        info["trusted_by_scope"].setdefault(scope, set()).add(meta.get("row_index"))

    for scope, rows in list(info["trusted_by_scope"].items()):
        if len(rows) > 1:
            info["ambiguous"] = True
            info["ambiguity_reasons"].append(
                f"作用域 {scope!r} 命中多个不同目标行：{sorted(rows)}")
    if info["ambiguous"]:
        info["trusted_locations"] = set()
        info["trusted_by_scope"] = {}
    info["has_anchor"] = info["hash_valid"] or bool(info["trusted_locations"])
    return info


def _has_identity_anchor(artifact: dict, checks: list, object_ids, artifact_meta=None) -> bool:
    """兼容辅助：只接受实际校验通过的哈希或表格显式对象键定位，不把 expected/任意 locator 叶子当身份。

    运行路径以 _resolve_identity_anchor 核实实际命中行；此函数保留供旧调用/单测检查声明层。
    """
    wanted = {str(x).strip() for x in (object_ids or []) if str(x).strip()}
    if not wanted:
        return True
    expected_sha = artifact.get("expected_sha256")
    if expected_sha and isinstance(artifact_meta, dict) and artifact_meta.get("sha256"):
        return str(expected_sha).lower() == str(artifact_meta.get("sha256")).lower()
    for c in checks:
        if not isinstance(c, dict):
            continue
        loc = c.get("locator")
        if not isinstance(loc, dict):
            continue
        table_loc = loc.get("table") if isinstance(loc.get("table"), dict) else loc
        if table_loc.get("key_column") is not None and table_loc.get("key") is not None \
                and str(table_loc.get("key")).strip() in wanted:
            return True
    return False


def _identity_field_conflict(artifact_path: str, located, anchor_info: dict):
    """F2：单对象字段定位若指向另一对象/另一目标行，返回 no_basis 原因；不制造产品失败。"""
    object_ids = anchor_info.get("object_ids") or []
    if not object_ids:
        return None
    if located is None or located.state not in (None, MISMATCH):
        return None
    meta = _table_locator_meta(located)
    if meta is None:
        return None
    target_ids = set(object_ids)
    identity_cols = set(anchor_info.get("identity_columns") or set())
    if anchor_info.get("hash_valid"):
        # 实际哈希已确认目标文件时，按目标 ID 显式键定位所确认的键列也可用于行归属约束。
        identity_cols.update(anchor_info.get("anchor_key_columns") or set())
    trusted_locs = anchor_info.get("trusted_locations") or set()
    scope_rows = (anchor_info.get("trusted_by_scope") or {}).get(meta.get("scope"))
    key_col = meta.get("key_column")
    loc_key = str(meta.get("key"))

    if scope_rows:
        if key_col not in identity_cols:
            return None
        if loc_key not in target_ids:
            return (f"字段定位键 {loc_key!r} 与目标对象键 {sorted(target_ids)!r} 不一致"
                    f"（身份列 {key_col!r} 指向另一对象）；保留定位证据：{located.where}")
        if located.state is None:
            loc = _location_key(artifact_path, meta)
            if loc not in trusted_locs:
                return (f"字段定位行（{located.where}）与已核实的对象目标行不一致；"
                        f"目标对象键 {sorted(target_ids)!r}，定位键 {loc_key!r}；"
                        "不采信该字段定位")
        return None

    # 其他作用域有可信目标行时，按已声明作用域独立核验（可能是跨对象对照/汇总）；
    # 全文件尚无任何可信目标行时，不能用文件哈希替错误行补对象身份。
    if trusted_locs:
        return None
    if located.state is None and identity_cols:
        if not any(_row_cell(meta, col) in target_ids for col in identity_cols if col):
            return ("定位行身份列值与目标对象不一致，无法证明该字段属于目标对象；"
                    f"目标对象键 {sorted(target_ids)!r}，定位键 {loc_key!r}；"
                    f"保留定位证据：{located.where}")
        return None
    if anchor_info.get("hash_valid") and located.state is None:
        body = meta.get("body") or []
        if len(body) > 1 and loc_key not in target_ids:
            return ("文件哈希仅证明文件身份，未提供可信目标行锚点；多行表中定位键 "
                    f"{loc_key!r} 与目标对象键 {sorted(target_ids)!r} 不一致，"
                    f"不能把该行字段当作目标对象结论；保留定位证据：{located.where}")
    return None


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
    if isinstance(basis, dict) and "identity_column" in basis:
        identity_column = basis.get("identity_column")
        if not isinstance(identity_column, str) or not identity_column.strip():
            raise UsageError("basis.identity_column 必须是非空字符串（表格身份列名）")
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

    located_results = [
        locate(doc, item["locator"]) if doc is not None else None
        for item in checks
    ]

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

    # 身份锚点（LH-REASON-13 + 对象核验整改）：先核实文件/目标行归属，再判定字段。
    # 不把普通 expected、列序号、页码、文件名或任意 locator 叶子碰巧等于 ID 当作身份依据。
    object_ids = _declared_object_ids(spec)
    anchor_info = _resolve_identity_anchor(
        artifact, artifact["path"], artifact_meta, spec, checks,
        located_results, object_ids)
    if object_ids:
        identity_expected = object_ids[0] if len(object_ids) == 1 else object_ids
        if anchor_info.get("ambiguous"):
            items.append({
                "id": "identity_anchor", "locator": {"type": "object_identity"},
                "expected": identity_expected, "actual": None,
                "state": AMBIGUOUS,
                "reason": ("对象身份定位不唯一："
                           + "；".join(anchor_info.get("ambiguity_reasons") or ["身份锚点冲突"])),
                "evidence_refs": [artifact["path"]],
            })
        elif not anchor_info.get("has_anchor"):
            items.append({
                "id": "identity_anchor", "locator": {"type": "object_identity"},
                "expected": identity_expected, "actual": None,
                "state": NO_BASIS,
                "reason": ("未提供可信对象身份锚点（实际校验通过的 expected_sha256，或表格中按 "
                           "object_id/basis.key 显式键/身份列核实到的目标行）：仅凭标题、总数、字段期望值或"
                           "相同文本不能证明产物属于该对象，字段结论不得当作通过依据；请补带对象标识的键/ID "
                           "检查、可选 basis.identity_column 与命中行证据，或使用可溯源的 expected_sha256"),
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
        for item, located in zip(checks, located_results):
            refs = [artifact["path"]]
            if basis_info.get("path"):
                refs.append(basis_info["path"])
            conflict_reason = _identity_field_conflict(
                artifact["path"], located, anchor_info)
            if conflict_reason:
                items.append({
                    "id": item["id"], "locator": item["locator"],
                    "expected": _snippet(item.get("expected")),
                    "actual": _snippet(located.value),
                    "state": NO_BASIS, "reason": conflict_reason,
                    "evidence_refs": refs, "where": located.where,
                })
                continue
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
