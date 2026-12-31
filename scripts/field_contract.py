#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""field_contract.py — LH-AGENT-02 字段契约与跨载体一致性（field-contract/1）。

问题：「与网页一致」这类总体断言过于宽泛，不能保证逐字段、逐载体检查。
本脚本提供两层通用能力，不绑定任何业务词：

- classify：把字段按契约分类——must_return / conditional / extra_allowed /
  forbidden / intentional_difference / unconfirmed_web_capability；
  未分类字段单独披露（unassigned_fields）。仅存在于主站且未承诺返回的
  字段不自动判缺陷（它只会落在 intentional_difference / extra_allowed /
  unconfirmed_web_capability，或干脆不在 forbidden_columns 里）。
- structure：对同一业务结果的不同载体（preview/export/file/page/table…）
  独立做表结构检查：重复列名（合法多级表头可用 duplicate_headers_allowed
  声明，不误报）、缺必返列、禁列、行唯一键重复、分页差异（声明
  pagination_allowed=true 时只披露 pagination_disclosed，不判缺陷；
  未声明允许且行数不符才记 pagination_gap）。跨载体逐个独立出账，
  预览重复而实际文件干净时能定位到具体载体。

设计边界：
- 产物 schema `field-contract/1`，只做结构核对与披露，不含 verdict/severity；
  findings.kind 是机械结构结论，是否升级为缺陷由主体裁决。
- 被 result_check.py 作为可选 table_structure 检查消费（lazy import，
  避免循环依赖）；单独使用时走 CLI。
- 载体只检查实际存在且与业务相关的项，不要求每项业务具备全部载体。

CLI：
  python scripts/field_contract.py classify --contract <contract.json> --out <x.json>
  python scripts/field_contract.py structure --tables <tables.json> --spec <spec.json> --out <x.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

TOOL_VERSION = "field-contract/1"
SCHEMA = "field-contract/1"

CATEGORIES = ("must_return", "conditional", "extra_allowed", "forbidden",
              "intentional_difference", "unconfirmed_web_capability")


class UsageError(Exception):
    """调用错误 → 退出码 2。"""


def _load_json(path_text: str, what: str) -> dict:
    path = Path(path_text)
    if not path.is_file():
        raise UsageError(f"{what}文件不存在：{path_text}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UsageError(f"{what}无法解析：{exc}")
    if not isinstance(data, dict):
        raise UsageError(f"{what}必须是 JSON 对象")
    return data


# ---------------------------------------------------------------------------
# classify：字段契约分类
# ---------------------------------------------------------------------------

def classify_fields(contract: dict) -> dict:
    fields = contract.get("fields")
    if not isinstance(fields, list) or not fields:
        raise UsageError("contract.fields 必须是非空数组")
    counts = {c: 0 for c in CATEGORIES}
    seen: set[str] = set()
    unassigned: list[str] = []
    for f in fields:
        if not isinstance(f, dict):
            raise UsageError("fields 每项必须是对象")
        name = f.get("name")
        if not isinstance(name, str) or not name.strip():
            raise UsageError("field 缺少非空 name")
        if name in seen:
            raise UsageError(f"字段名重复：{name}")
        seen.add(name)
        category = f.get("category")
        if category is None:
            unassigned.append(name)
            continue
        if category not in CATEGORIES:
            raise UsageError(f"字段 {name} 的 category {category!r} 不受支持"
                             f"（支持：{list(CATEGORIES)}）")
        counts[category] += 1
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "contract_id": contract.get("contract_id"),
        "source": contract.get("source"),
        "counts": counts,
        "unassigned_fields": unassigned,
        "fields": fields,
        "notes": [
            "仅存在于主站且未承诺返回的字段不自动判缺陷；它只能落在 "
            "intentional_difference / extra_allowed / unconfirmed_web_capability",
            "unconfirmed_web_capability 的核对方向是待确认，不直接报缺陷",
        ],
    }


# ---------------------------------------------------------------------------
# structure：表结构检查（按载体独立）
# ---------------------------------------------------------------------------

def _read_table_rows(table: dict, base_dir: Path) -> tuple[list, list]:
    """返回 (header, rows)；rows 是字符串二维表。"""
    path = table.get("path")
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = base_dir / p
        if not p.is_file():
            raise UsageError(f"载体文件不存在：{path}")
        try:
            with p.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = [list(r) for r in csv.reader(handle)]
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            raise UsageError(f"载体 CSV 读取失败：{exc}")
        if not rows:
            raise UsageError(f"载体文件无任何行：{path}")
        return rows[0], rows[1:]
    header = table.get("header")
    rows = table.get("rows")
    if not isinstance(header, list) or not all(isinstance(h, str) for h in header):
        raise UsageError(f"载体 {table.get('carrier_id')} 缺少 header（字符串数组）"
                         "或未提供 path")
    if not isinstance(rows, list):
        rows = []
    return list(header), [list(r) if isinstance(r, (list, tuple)) else [str(r)]
                          for r in rows]


def check_data_distinguishability(header: list, rows: list, spec: dict) -> tuple[list, list]:
    """数据辨识度与错误可检测性（仅在目标显式依赖区分时提示数据不足）。

    - `distinguish_columns`: 目标需要区分/检测错列的列；若两列在所有行上取值完全
      一致，互换/错列不可检测，提示数据不足（不判产品缺陷）。
    - `distinguish_rows` + `row_marker_columns`/`unique_key`: 检查行是否可由标记
      唯一辨识；合法重复业务值本身不报警，只有标记重复/缺失才披露不足。
    - `expected_row_order`: 用稳定行标记证明顺序是否真的变化；只有实际顺序与声明
      顺序不同且行可唯一定位时输出 row_order_changed，不能靠猜测行身份判重排。
    返回 (findings, disclosures)。
    """
    findings, disclosures = [], []
    if not rows:
        return findings, disclosures
    index_of = {}
    for i, h in enumerate(header):
        index_of.setdefault(h, i)

    def cell(row, col):
        pos = index_of[col]
        return str(row[pos]) if pos < len(row) else ""

    distinguish_cols = [c for c in (spec.get("distinguish_columns") or []) if c in index_of]
    for i, a in enumerate(distinguish_cols):
        for b in distinguish_cols[i + 1:]:
            pairs = [(cell(row, a), cell(row, b)) for row in rows
                     if cell(row, a) or cell(row, b)]
            if pairs and all(x == y for x, y in pairs):
                disclosures.append({
                    "kind": "data_insufficient_column_distinction",
                    "columns": [a, b],
                    "reason": (f"目标依赖区分列「{a}」与「{b}」，但所有行取值一致："
                               "错列/列互换无法从数据中检测，需补充可区分数据或标记"),
                })

    marker_cols = spec.get("row_marker_columns") or spec.get("unique_key") or []
    marker_cols = [c for c in marker_cols if c in index_of]
    if spec.get("distinguish_rows"):
        if not marker_cols:
            disclosures.append({
                "kind": "data_insufficient_row_distinction",
                "reason": "目标依赖区分/追踪行，但未提供 row_marker_columns 或有效 unique_key："
                          "重复值或行交换不可辨识",
            })
        else:
            keys = [tuple(cell(row, c) for c in marker_cols) for row in rows]
            if any(not any(part.strip() for part in key) for key in keys) \
                    or len(set(keys)) != len(keys):
                disclosures.append({
                    "kind": "data_insufficient_row_distinction",
                    "columns": marker_cols,
                    "reason": "行标记存在空值或重复：无法唯一辨识行，行交换/错行不可可靠检测",
                })

    expected_order = spec.get("expected_row_order")
    if isinstance(expected_order, list):
        if not marker_cols or len(marker_cols) != 1:
            disclosures.append({
                "kind": "data_insufficient_row_order",
                "reason": "声明了期望行顺序但缺少单一稳定行标记列（row_marker_columns/unique_key），"
                          "无法证明顺序变化",
            })
        else:
            col = marker_cols[0]
            actual_order = [cell(row, col) for row in rows]
            expected = [str(v) for v in expected_order]
            blanks = [i for i, v in enumerate(actual_order) if not v.strip()]
            duplicated = len(set(actual_order)) != len(actual_order)
            if blanks or duplicated:
                disclosures.append({
                    "kind": "data_insufficient_row_order",
                    "column": col,
                    "reason": "行标记存在空值或重复：无法唯一证明行身份及顺序变化",
                })
            elif len(actual_order) != len(expected):
                disclosures.append({
                    "kind": "expected_order_length_mismatch",
                    "expected": len(expected), "actual": len(actual_order),
                    "reason": "期望顺序与返回行数不一致，暂不能按序列逐位证明顺序变化",
                })
            elif actual_order != expected:
                changed = [i for i, (a, b) in enumerate(zip(expected, actual_order)) if a != b]
                findings.append({
                    "kind": "row_order_changed",
                    "column": col,
                    "expected_order": expected,
                    "actual_order": actual_order,
                    "changed_positions": changed,
                    "reason": (f"行标记顺序与声明顺序不同（位置 {changed}）："
                               "已以唯一行标记证明顺序变化，而非凭行数或猜测判定重排"),
                })
    return findings, disclosures


def check_table(header: list, rows: list, spec: dict) -> tuple[list, list]:
    """对一张表做结构检查，返回 (findings, disclosures)。供 result_check 复用。"""
    findings: list[dict] = []
    disclosures: list[dict] = []
    allowed_dupes = set(spec.get("duplicate_headers_allowed") or [])

    counts: dict[str, int] = {}
    for h in header:
        counts[h] = counts.get(h, 0) + 1
    dupes = sorted(name for name, n in counts.items() if n > 1 and name not in allowed_dupes)
    if dupes:
        findings.append({
            "kind": "duplicate_column", "columns": dupes,
            "reason": "表头存在重复列名（未声明为合法多级表头），"
                      "即使字段值完整也会造成读取歧义",
        })

    # 错位：行单元格数与表头不一致（读取歧义或数据错位的机械信号）
    misaligned = [i for i, row in enumerate(rows) if len(row) != len(header)]
    if misaligned:
        findings.append({
            "kind": "misaligned_row", "rows": misaligned,
            "reason": "存在单元格数与表头不一致的行：数据可能错位",
        })

    index_of = {}
    for i, h in enumerate(header):
        index_of.setdefault(h, i)

    for col in spec.get("must_columns") or []:
        if col not in index_of:
            findings.append({
                "kind": "missing_column", "column": col,
                "reason": "契约必返列缺失",
            })
            continue
        # 空值/不可用状态：必返列出现空值逐行披露
        empty_rows = [r for r, row in enumerate(rows)
                      if index_of[col] < len(row)
                      and not str(row[index_of[col]]).strip()]
        if empty_rows:
            findings.append({
                "kind": "empty_required_cell", "column": col, "rows": empty_rows,
                "reason": "必返列存在空值/不可用状态",
            })
    for col in spec.get("forbidden_columns") or []:
        if col in index_of:
            findings.append({
                "kind": "forbidden_column", "column": col,
                "reason": "契约禁止返回的列出现在结果中",
            })

    # 链接与对应记录的关系：声明的链接列须逐行非空（链接指向对应记录）
    for col in spec.get("link_columns") or []:
        if col not in index_of:
            findings.append({
                "kind": "link_column_missing", "column": col,
                "reason": "声明的链接列缺失，链接与记录的对应关系无法核对",
            })
            continue
        empty_links = [r for r, row in enumerate(rows)
                       if index_of[col] < len(row)
                       and not str(row[index_of[col]]).strip()]
        if empty_links:
            findings.append({
                "kind": "link_column_empty", "column": col, "rows": empty_links,
                "reason": "链接列存在空值：该记录缺少对应链接，对应关系断裂",
            })

    key_cols = spec.get("unique_key") or []
    if key_cols:
        missing_key = [k for k in key_cols if k not in index_of]
        if missing_key:
            findings.append({
                "kind": "unique_key_column_missing", "columns": missing_key,
                "reason": "唯一键列缺失，行唯一性无法核对",
            })
        else:
            seen_keys: dict[tuple, list[int]] = {}
            for r_idx, row in enumerate(rows):
                key = tuple(str(row[index_of[k]]) if index_of[k] < len(row) else ""
                            for k in key_cols)
                seen_keys.setdefault(key, []).append(r_idx)
            dup_rows = sorted(r for rs in seen_keys.values() if len(rs) > 1 for r in rs)
            if dup_rows:
                findings.append({
                    "kind": "duplicate_row_key", "rows": dup_rows,
                    "reason": "唯一键列存在重复行记录",
                })

    total = spec.get("declared_row_total")
    if isinstance(total, int) and total >= 0 and len(rows) != total:
        if spec.get("pagination_allowed"):
            disclosures.append({
                "kind": "pagination_disclosed",
                "reason": f"返回 {len(rows)} 行与声明总数 {total} 不一致，"
                          "分页差异已声明允许，只披露不判缺陷",
            })
        else:
            findings.append({
                "kind": "pagination_gap", "returned": len(rows), "declared": total,
                "reason": "返回行数与声明总数不一致且未声明允许分页差异",
            })
    if any(k in spec for k in ("distinguish_columns", "distinguish_rows",
                               "expected_row_order", "row_marker_columns")):
        extra_findings, extra_disclosures = check_data_distinguishability(header, rows, spec)
        findings.extend(extra_findings)
        disclosures.extend(extra_disclosures)
    return findings, disclosures


def check_structure(tables_doc: dict, spec: dict, base_dir: Path) -> dict:
    tables = tables_doc.get("tables")
    if not isinstance(tables, list) or not tables:
        raise UsageError("tables.tables 必须是非空数组")
    seen_carriers: set[str] = set()
    carriers = []
    for table in tables:
        if not isinstance(table, dict):
            raise UsageError("tables 每项必须是对象")
        carrier_id = table.get("carrier_id")
        if not isinstance(carrier_id, str) or not carrier_id.strip():
            raise UsageError("table 缺少非空 carrier_id")
        if carrier_id in seen_carriers:
            raise UsageError(f"carrier_id 重复：{carrier_id}")
        seen_carriers.add(carrier_id)
        header, rows = _read_table_rows(table, base_dir)
        findings, disclosures = check_table(header, rows, spec)
        carriers.append({
            "carrier_id": carrier_id,
            "kind": table.get("kind"),
            "columns": header,
            "row_count": len(rows),
            "findings": findings,
            "disclosures": disclosures,
        })
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "carriers": carriers,
        "notes": ["跨载体逐个独立出账；载体只检查实际存在且与业务相关的项，"
                  "不要求每项业务具备全部载体",
                  "预览载体异常而实际文件正常时，差异定位到具体载体"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="field_contract.py", description="字段契约与跨载体一致性（field-contract/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_cls = sub.add_parser("classify", help="字段契约分类")
    p_cls.add_argument("--contract", required=True)
    p_cls.add_argument("--out", required=True)
    p_str = sub.add_parser("structure", help="表结构检查（按载体）")
    p_str.add_argument("--tables", required=True, help="载体表描述 JSON")
    p_str.add_argument("--spec", required=True, help="结构检查期望 JSON")
    p_str.add_argument("--out", required=True)
    p_str.add_argument("--base-dir", help="载体相对路径基准目录（默认当前目录）")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "classify":
            report = classify_fields(_load_json(args.contract, "contract"))
        else:
            report = check_structure(_load_json(args.tables, "tables"),
                                     _load_json(args.spec, "spec"),
                                     Path(args.base_dir) if args.base_dir else Path.cwd())
    except UsageError as exc:
        print(f"调用错误：{exc}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
