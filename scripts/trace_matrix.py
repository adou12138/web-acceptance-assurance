#!/usr/bin/env python3
"""需求↔判据↔探索方向 双向追溯矩阵（借鉴清单改进方案 G4，只读派生）。

方案依据（借鉴清单改进方案 v1.1）：G4 完成标志为「需求条目编号↔判据编号↔探索
方向编号**双向矩阵**，落点【⑪定案】；无孤岛条目」。⑪ 定案：落点为**新建只读
派生脚本**（不扩 gap_view 既有契约——gap_view 的 requirement_refs 已覆盖
"候选→需求"单向关联，双向矩阵需要独立视图）。

- **不判定、不压档**：孤岛（无 AC 的需求、无用例的 AC、无验收的用例、绑不存在
  目标的引用、缺理由的方向）只作披露，退出码 0——孤岛清单是验收输入
  （5.2 条件"双向矩阵无孤岛"），不是门禁失败；
- **不新增第二事实源**：矩阵完全由 cases JSON 派生（requirements/acceptance/
  testcases/coverage_directions），不改写任何来源字段；
- 与 `gap_view.py --cases` 的关系：gap_view 查"执行缺口"，本脚本查"结构孤岛"；
  两者互补，不互相替代。

用法：
    python scripts/trace_matrix.py --cases cases-*.json [--out trace-matrix.json]

退出码：0=正常（孤岛只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import case_data as _CD
except Exception:  # noqa: BLE001
    # 拿不到方向全集时只能披露"未核对"，不得静默当成方向齐全
    _CD = None

SCHEMA_VERSION = "1.1"
TOOL_VERSION = "trace_matrix/1.1"

DIRECTION_STATES = {"covered", "pending", "not_applicable"}


def _load_cases(path):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"cases 文件不存在: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cases 解析失败 {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"cases 顶层必须为对象: {p}")
    return data


def _id_list(value):
    """规范化引用列表：保留字符串顺序，忽略空值与非字符串；不猜测关联。"""
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value
            if isinstance(item, str) and str(item).strip()]


def _rows(value):
    return [row for row in (value or []) if isinstance(row, dict)]


def build(cases):
    """从 cases JSON 派生双向矩阵与孤岛清单（只读，不改写来源）。"""
    requirements = {}
    for row in _rows(cases.get("requirements")):
        rid = str(row.get("id") or "").strip()
        if rid:
            requirements[rid] = row

    acceptance = {}
    for row in _rows(cases.get("acceptance")):
        ac_id = str(row.get("id") or "").strip()
        if ac_id:
            acceptance[ac_id] = row

    testcases = {}
    for row in _rows(cases.get("testcases")):
        tc_id = str(row.get("id") or "").strip()
        if tc_id:
            testcases[tc_id] = row

    directions = {}
    for row in _rows(cases.get("coverage_directions")):
        dir_id = str(row.get("id") or "").strip()
        if dir_id:
            directions[dir_id] = row

    # 正向：AC → TC；反向：TC → AC。两边都收，交叉复核引用一致性。
    ac_to_tc = {}
    for ac_id, row in acceptance.items():
        ac_to_tc[ac_id] = _id_list(row.get("case_ids"))
    tc_to_ac = {}
    for tc_id, row in testcases.items():
        tc_to_ac[tc_id] = _id_list(row.get("acceptance_ids"))

    # TC → 方向（covered 方向绑定 tc_ids；方向借 TC 间接挂到需求）
    tc_to_dirs = {}
    for dir_id, row in directions.items():
        for tc_id in _id_list(row.get("tc_ids")):
            tc_to_dirs.setdefault(tc_id, [])
            if dir_id not in tc_to_dirs[tc_id]:
                tc_to_dirs[tc_id].append(dir_id)

    orphans = {
        "requirements_without_ac": [],
        "requirements_without_tc": [],
        "acceptance_without_cases": [],
        "acceptance_case_missing": [],
        "acceptance_requirement_missing": [],
        "testcases_without_acceptance": [],
        "testcase_acceptance_missing": [],
        "direction_state_invalid": [],
        "direction_pending_without_reason": [],
        "direction_covered_without_tc": [],
        "direction_covered_tc_missing": [],
    }

    # 需求层孤岛：无 AC / 终态无用例
    req_to_ac = {}
    for ac_id, row in acceptance.items():
        for rid in _id_list([row.get("requirement_id")]):
            req_to_ac.setdefault(rid, []).append(ac_id)
        for rid in _id_list(row.get("requirement_ids")):
            req_to_ac.setdefault(rid, []).append(ac_id)
    # AC 引用了 requirements 里不存在的需求 id → 单独披露（引用缺失，不猜测归属）；
    # 已披露的 id 记入集合，下方 requirement_ids 兜底不再重复报同一条
    disclosed_unknown_reqs = set()
    for ac_id, row in acceptance.items():
        rid = str(row.get("requirement_id") or "").strip()
        if rid and rid not in requirements:
            orphans["acceptance_requirement_missing"].append(
                {"acceptance_id": ac_id, "requirement_id": rid})
            disclosed_unknown_reqs.add(rid)
    req_to_tc = {}
    for ac_id, tc_ids in ac_to_tc.items():
        req_ids = _id_list([acceptance[ac_id].get("requirement_id")]) \
            + _id_list(acceptance[ac_id].get("requirement_ids"))
        for rid in req_ids:
            req_to_tc.setdefault(rid, [])
            for tc_id in tc_ids:
                if tc_id not in req_to_tc[rid]:
                    req_to_tc[rid].append(tc_id)

    for rid in requirements:
        if not req_to_ac.get(rid):
            orphans["requirements_without_ac"].append(rid)
        elif not req_to_tc.get(rid):
            orphans["requirements_without_tc"].append(rid)
    for rid in req_to_ac:
        # requirement_id 单值入口已逐 AC 披露；此处只兜底"仅经 requirement_ids
        # 多引用出现、没有任何 requirement_id 入口"的未知 id，避免重复报同一条
        if rid not in requirements and rid not in disclosed_unknown_reqs:
            orphans["acceptance_requirement_missing"].append(
                {"acceptance_id": "（多个 AC 引用）", "requirement_id": rid})
            disclosed_unknown_reqs.add(rid)

    # 反向边：TC.acceptance_ids → AC → 需求。双向矩阵要求反向引用同样入链
    # （正向 case_ids 缺登记但反向 acceptance_ids 完整时，链路仍然成立）。
    for tc_id, ac_ids in tc_to_ac.items():
        for ac_id in ac_ids:
            row = acceptance.get(ac_id)
            if not row:
                continue
            for rid in _id_list([row.get("requirement_id")]) \
                    + _id_list(row.get("requirement_ids")):
                req_to_tc.setdefault(rid, [])
                if tc_id not in req_to_tc[rid]:
                    req_to_tc[rid].append(tc_id)

    # AC 层孤岛：无用例 / 引用不存在的 TC
    for ac_id, row in acceptance.items():
        tc_ids = ac_to_tc[ac_id]
        if not tc_ids:
            orphans["acceptance_without_cases"].append(ac_id)
        for tc_id in tc_ids:
            if tc_id not in testcases:
                orphans["acceptance_case_missing"].append(
                    {"acceptance_id": ac_id, "case_id": tc_id})

    # TC 层孤岛：无验收 / 引用不存在的 AC
    for tc_id, row in testcases.items():
        ac_ids = tc_to_ac[tc_id]
        if not ac_ids:
            orphans["testcases_without_acceptance"].append(tc_id)
        for ac_id in ac_ids:
            if ac_id not in acceptance:
                orphans["testcase_acceptance_missing"].append(
                    {"case_id": tc_id, "acceptance_id": ac_id})

    # 方向地图缺口：未登记方向不静默视为已看（case-data-contract §coverage_directions）。
    # 方向全集以 case_data.COVERAGE_DIRECTIONS 为权威源；取不到时只能披露未核对。
    universe = dict(getattr(_CD, "COVERAGE_DIRECTIONS", {}) or {}) if _CD else {}
    direction_gaps = {
        "universe_unverified": not universe,
        "unregistered": sorted(set(universe) - set(directions)) if universe else [],
        "unknown_ids": [],
        "registered": len(directions),
    }
    if universe:
        direction_gaps["unknown_ids"] = sorted(
            dir_id for dir_id in directions if dir_id not in universe)

    # 方向层：状态合法性、pending 理由、covered 绑定存在性
    for dir_id, row in directions.items():
        state = row.get("state")
        if state not in DIRECTION_STATES:
            orphans["direction_state_invalid"].append(
                {"direction_id": dir_id, "state": state})
            continue
        if state == "pending" and not str(row.get("reason") or "").strip():
            orphans["direction_pending_without_reason"].append(dir_id)
        if state == "covered":
            bound = _id_list(row.get("tc_ids"))
            # covered 必须真的绑定至少一条用例："没绑"与"绑了不存在的"分别披露
            if not bound:
                orphans["direction_covered_without_tc"].append(dir_id)
            for tc_id in bound:
                if tc_id not in testcases:
                    orphans["direction_covered_tc_missing"].append(
                        {"direction_id": dir_id, "case_id": tc_id})

    # 矩阵行：需求 → AC → TC → 方向
    matrix = []
    for rid in sorted(requirements):
        ac_ids = sorted(set(req_to_ac.get(rid) or []))
        tc_ids = sorted(set(req_to_tc.get(rid) or []))
        dir_ids = sorted({d for tc in tc_ids for d in tc_to_dirs.get(tc, [])})
        matrix.append({
            "requirement_id": rid,
            "acceptance_ids": ac_ids,
            "case_ids": tc_ids,
            "direction_ids": dir_ids,
            "orphan": not ac_ids or not tc_ids,
            "has_direction": bool(dir_ids),
        })

    orphan_total = sum(len(v) for v in orphans.values())
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": {
            "requirements": len(requirements),
            "acceptance": len(acceptance),
            "testcases": len(testcases),
            "directions": len(directions),
            "directions_unregistered": len(direction_gaps["unregistered"]),
            "matrix_rows": len(matrix),
            "orphans": orphan_total,
        },
        "matrix": matrix,
        "orphans": orphans,
        "direction_gaps": direction_gaps,
        "note": ("双向追溯矩阵：需求条目编号↔判据(AC/TC)编号↔探索方向(C01–C14)编号；"
                 "孤岛只披露不判定——「无孤岛条目」是 G4 验收判据，"
                 "由会话对本清单逐项消解后在报告中声明，本工具不代判。"
                 "未登记方向按契约不静默视为已看，单列 direction_gaps；"
                 "零方向登记时不得据 orphans=0 声明方向已覆盖"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="需求↔判据↔探索方向双向追溯矩阵（只读派生）")
    ap.add_argument("--cases", required=True, help="cases-*.json（REQ/AC/TC/coverage_directions 单源）")
    ap.add_argument("--out", help="输出 trace-matrix.json 路径（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        cases = _load_cases(args.cases)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(cases)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"追溯矩阵：需求 {c['requirements']} · 验收 {c['acceptance']} · "
          f"用例 {c['testcases']} · 方向 {c['directions']} · 孤岛 {c['orphans']}")
    gaps = view["direction_gaps"]
    if gaps["universe_unverified"]:
        print("方向缺口：未核对（取不到 case_data.COVERAGE_DIRECTIONS，"
              "不得声明方向齐全）")
    elif gaps["unregistered"]:
        print(f"方向缺口：未登记 {len(gaps['unregistered'])} 个 —— "
              f"{'、'.join(gaps['unregistered'])}（未登记不静默视为已看）")
    if gaps["unknown_ids"]:
        print(f"方向缺口：未知方向编号 {'、'.join(gaps['unknown_ids'])}")
    for kind, rows in view["orphans"].items():
        if rows:
            preview = "、".join(
                r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
                for r in rows[:5])
            more = f"（另 {len(rows) - 5} 条）" if len(rows) > 5 else ""
            print(f"孤岛[{kind}]：{preview}{more}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
