#!/usr/bin/env python3
"""exploration_expand.py —— 探索候选机械展开器（Z1，⑩ 逐行改判表定案新建）。

核心职责（2026-12-14 终裁：既有四落点 variant_leads／observation_bridge／
probe_kit／state_matrix 均不覆盖"方向×格点×风险面机械展开＋差集披露"）：

    规则展开（方向×L1–L4 覆盖层，未登记层成候选）
    → B6 汇流（ordered 全量必选、只排序不剔除——exploration_state 的 ordered
      基线原样保留；候选池按上限补充在后）
    → 差集双比例披露（已覆盖比例／未覆盖比例带分母；闭合判据与候选展开
      同粒度＝方向×层槽位全登记且无未覆盖格点；未覆盖比例≠0 时
      coverage_closed=false，不得声明覆盖闭合）

范围写死（终裁）：采样并入 T05-b（默认关闭，本脚本不做）；格点消费既有
state_matrix 产物（--state-matrix 传 uncovered 格点，本脚本不重造展开器）；
探针集走既有纪律（attack_coverage／probe_kit，本脚本不接管）——三个来源零新建。

纪律（实施条件四条＋终裁配套）：
- 只产候选／不自动入清单／不执行／不判定——本脚本新增产物零判定字段
  （severity/verdict/status/bucket/outcome 一律不出现；ordered_baseline 为
  必选基线原样回显，非本脚本新增）；
- 三重上限 --max-per-source／--max-total／--max-per-direction：未设＝全量并披露
  "未设上限"，不预设数字（数字入参数表须用户确认）；
- 历史哈希去重（--seen-hashes 传历史 runs 输出的 candidates[].hash）；
- 冷启动降级：未提供 gate-report（无历史基线）→ 纯规则展开、按方向清单顺序
  逐层深度优先，并披露；N 入参数表待定值。

输入契约：
- --directions（必填）：目标域方向清单（车市目标域模型的机械形态），形如
  {"directions": [{"id": "C01", "name": "…", "covered_layers": ["L1"]}, …]}
- --gate-report（可选）：exploration_state 报告 JSON（取 gate.next_actions.ordered
  作必选基线、gate.next_actions.frontier 供指纹参照）
- --state-matrix（可选）：state_matrix 报告 JSON（取 uncovered 格点作格点来源）
- --seen-hashes（可选）：历史候选哈希数组（去重）
"""
from __future__ import annotations

import datetime
import hashlib
import json
import sys
from pathlib import Path

TOOL_VERSION = 1
LAYERS = ("L1", "L2", "L3", "L4")
JUDGMENT_FIELDS = ("severity", "verdict", "status", "bucket", "outcome")


def _hash_token(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _load(path, label):
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 无法读取或非合法 JSON：{exc}") from None


def _directions(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("directions"), list):
        raise ValueError("directions 必须为 {\"directions\": […]}，元素含 id 与 "
                         "covered_layers（目标域方向清单）")
    rows = []
    for row in payload["directions"]:
        if not isinstance(row, dict) or not str(row.get("id") or "").strip():
            raise ValueError("directions 元素必须为对象且含非空 id")
        raw_layers = [str(x).strip() for x in (row.get("covered_layers") or [])]
        bad = [x for x in raw_layers if x not in LAYERS]
        if bad:
            raise ValueError(f"方向 {row['id']} 的 covered_layers 含非法层 {bad}"
                             f"（只收 {list(LAYERS)}）")
        # 去重保序：重复层会让"方向×层槽位"重复计数、进而误判覆盖闭合
        # （如 ["L1","L1","L1","L1"] 计成 4/4 已覆盖，而 L2–L4 仍在候选池，
        # 属"账面宣称闭合、账面外有待探索项"的误导性闭合）。
        layers = list(dict.fromkeys(raw_layers))
        rows.append({"id": str(row["id"]).strip(),
                     "name": str(row.get("name") or "").strip(),
                     "covered_layers": layers})
    return rows


def _uncovered_cells(payload):
    """消费既有 state_matrix 产物：取 uncovered 格点（零新建展开器）。"""
    if payload is None:
        return [], []
    if not isinstance(payload, dict) or not isinstance(payload.get("uncovered"), list):
        raise ValueError("state-matrix 必须为 state_matrix 报告 JSON"
                         "（含 uncovered 格点数组）")
    cells, excluded = [], []
    for cell in payload["uncovered"]:
        if not isinstance(cell, dict) or not str(cell.get("cell_id") or "").strip():
            raise ValueError("state_matrix uncovered 元素必须为对象且含 cell_id")
        if cell.get("exclusion_pending"):
            excluded.append(str(cell["cell_id"]))
            continue
        cells.append(cell)
    return cells, excluded


def _candidate(source, direction, layer, ref, basis):
    key = f"{source}|{direction}|{layer or ''}|{ref or ''}"
    return {"candidate_id": "EXP-" + _hash_token(key), "hash": _hash_token(key),
            "source": source, "direction": direction, "layer": layer,
            "ref": ref, "basis": basis}


def _apply_caps(candidates, per_source, total, per_direction):
    """三重上限：未设＝None（全量并在 caps.applied 披露），不预设数字。"""
    applied = []
    kept = []
    per_dir_counts = {}
    src_counts = {}
    for cand in candidates:
        if per_source is not None and src_counts.get(cand["source"], 0) >= per_source:
            applied.append(f"per_source 触顶：{cand['source']} 停止追加")
            continue
        if per_direction is not None:
            key = cand["direction"]
            if per_dir_counts.get(key, 0) >= per_direction:
                applied.append(f"per_direction 触顶：方向 {key} 停止追加")
                continue
            per_dir_counts[key] = per_dir_counts.get(key, 0) + 1
        if total is not None and len(kept) >= total:
            applied.append("total 触顶：候选池停止追加")
            continue
        src_counts[cand["source"]] = src_counts.get(cand["source"], 0) + 1
        kept.append(cand)
    return kept, sorted(set(applied))


def expand(directions_payload, gate_report=None, state_matrix=None,
           seen_hashes=None, max_per_source=None, max_total=None,
           max_per_direction=None):
    directions = _directions(directions_payload)
    cells, excluded_cells = _uncovered_cells(state_matrix)
    seen = {str(x).strip() for x in (seen_hashes or []) if str(x).strip()}

    ordered = []
    frontier_seen = []
    if gate_report is not None:
        actions = (gate_report.get("gate") or {}).get("next_actions") or {}
        ordered = actions.get("ordered") or []
        frontier_seen = list((actions.get("frontier") or {}).get("seen_fingerprints")
                             or [])
    cold_start = gate_report is None

    # 规则展开：方向×L1–L4，未登记层成候选；冷启动/常态均按方向清单顺序
    # 逐层深度优先（差集账面以方向清单为分母）。
    candidates = []
    for direction in directions:
        for layer in LAYERS:
            if layer in direction["covered_layers"]:
                continue
            candidates.append(_candidate(
                "rule", direction["id"], layer, None,
                f"规则展开：方向 {direction['id']} 未登记 {layer} 层覆盖"
                "（方向×覆盖层机械展开）"))
    # 格点来源：消费既有 state_matrix 产物（uncovered 格点；exclusion_pending
    # 格点只披露不计候选）。
    for cell in cells:
        candidates.append(_candidate(
            "lattice", str(cell.get("cell_id")), None, str(cell.get("cell_id")),
            "state_matrix uncovered 格点（消费既有产物，未重造展开器）"))

    duplicates = 0
    unique = []
    for cand in candidates:
        if cand["hash"] in seen:
            duplicates += 1
            continue
        unique.append(cand)
    kept, caps_applied = _apply_caps(unique, max_per_source, max_total,
                                     max_per_direction)

    covered = [d for d in directions if d["covered_layers"]]
    uncovered_dirs = [d["id"] for d in directions if not d["covered_layers"]]
    total_dirs = len(directions)
    # 覆盖账面必须与候选展开同粒度（方向×层）：方向粒度只回答"方向是否被
    # 触达"，回答不了"层是否补齐"——C01 只登记 L1 时方向比 1/1 已覆盖，
    # 但 L2-L4 仍是候选池里的未探索项；按方向粒度报闭合会让账面外压着
    # 未探索项还宣称"无遗漏"（实测误导：bench 演练 7/7 方向覆盖＋候选池
    # 20 条并存）。闭合判据收敛为：方向×层槽位全登记 AND 无未覆盖格点。
    slots_total = total_dirs * len(LAYERS)
    slots_covered = sum(len(d["covered_layers"]) for d in directions)
    slots_uncovered = slots_total - slots_covered
    lattice_uncovered = len(cells)
    if total_dirs:
        covered_ratio = f"{len(covered)}/{total_dirs}"
        uncovered_ratio = f"{len(uncovered_dirs)}/{total_dirs}"
        covered_slot_ratio = f"{slots_covered}/{slots_total}"
        uncovered_slot_ratio = f"{slots_uncovered}/{slots_total}"
        coverage_closed = (slots_uncovered == 0 and lattice_uncovered == 0)
    else:
        covered_ratio = uncovered_ratio = None
        covered_slot_ratio = uncovered_slot_ratio = None
        coverage_closed = None

    disclosure = []
    if cold_start:
        disclosure.append("冷启动降级：未提供 gate-report（无历史基线）——纯规则"
                          "展开、按方向清单顺序逐层深度优先；历史轮次 N 入参数表"
                          "待定值（数字不预设）")
    if not max_per_source or not max_total or not max_per_direction:
        unset = [name for name, value in (("per_source", max_per_source),
                                          ("total", max_total),
                                          ("per_direction", max_per_direction))
                 if value is None]
        disclosure.append("未设上限：" + "、".join(unset)
                          + "——候选池全量输出，人工复核负担自负；"
                            "数字入参数表须用户确认")
    if duplicates:
        disclosure.append(f"历史哈希去重：跳过 {duplicates} 条已见候选")
    if excluded_cells:
        disclosure.append(f"格点来源排除 exclusion_pending 格点 {len(excluded_cells)}"
                          " 个（豁免在案，不产候选）："
                          + "、".join(excluded_cells))
    if frontier_seen:
        disclosure.append(f"指纹参照：gate 前沿已见指纹 {len(frontier_seen)} 个"
                          "（仅参照，不剔除任何基线条目）")
    if coverage_closed is False:
        pending = len(kept)
        disclosure.append("未覆盖比例≠0：不得声明覆盖闭合（coverage_closed=false）"
                          f"——方向×层账面未覆盖 {slots_uncovered} 槽"
                          + (f"、未覆盖格点 {lattice_uncovered} 个"
                             if lattice_uncovered else "")
                          + f"、候选池 {pending} 条待消费")
    if coverage_closed is None:
        disclosure.append("方向清单为空：差集无从计算，coverage_closed=null"
                          "（未知≠闭合）")

    return {
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(
            timespec="seconds"),
        "merge": {
            "rule": ("B6 汇流：ordered 全量必选、只排序不剔除（基线原样保留）；"
                     "候选池按上限补充在后；不跳过首项对关键路径六类强制、"
                     "非关键路径披露"),
            "ordered_baseline": ordered,
            "ordered_baseline_count": len(ordered),
            "candidate_pool": kept,
        },
        "candidates": kept,
        "diff": {
            "directions_total": total_dirs,
            "directions_covered": len(covered),
            "directions_uncovered": len(uncovered_dirs),
            "covered_ratio": covered_ratio,
            "uncovered_ratio": uncovered_ratio,
            "uncovered_direction_ids": uncovered_dirs,
            "slots_total": slots_total,
            "slots_covered": slots_covered,
            "slots_uncovered": slots_uncovered,
            "covered_slot_ratio": covered_slot_ratio,
            "uncovered_slot_ratio": uncovered_slot_ratio,
            "lattice_uncovered": lattice_uncovered,
            "coverage_closed": coverage_closed,
            "rule": ("差集双比例为带分母的计数，非遍历百分比；闭合判据与候选"
                     "展开同粒度＝方向×层槽位全登记且无未覆盖格点"
                     "（slots_uncovered=0 且 lattice_uncovered=0）；方向粒度"
                     "比例只作触达次级披露；未覆盖比例≠0 不得声明覆盖闭合"),
        },
        "dedup": {"seen_hashes": len(seen), "duplicates_skipped": duplicates},
        "caps": {"per_source": max_per_source, "total": max_total,
                 "per_direction": max_per_direction, "applied": caps_applied},
        "cold_start": {"degraded": cold_start},
        "disclosure": disclosure,
        "note": ("只产候选：不自动入清单、不执行、不判定；本脚本新增产物零判定"
                 "字段（ordered_baseline 为必选基线原样回显）；消费走"
                 "《候选消费契约 v1》候选区（非正式条目）"),
    }


def _self_check(view):
    """产物自检：新增候选零判定字段（机械可查）。"""
    offenders = []
    for cand in view["candidates"]:
        hit = [key for key in JUDGMENT_FIELDS if key in cand]
        if hit:
            offenders.append({"candidate_id": cand.get("candidate_id"),
                              "fields": hit})
    return {"ok": not offenders, "offenders": offenders,
            "rule": "候选条目不得携带判定字段（只产候选纪律）"}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="探索候选机械展开器：规则展开→B6 汇流→差集双比例披露"
                    "（只产候选，不执行不判定）")
    ap.add_argument("--directions", required=True,
                    help="目标域方向清单 JSON（{\"directions\": […]}）")
    ap.add_argument("--gate-report",
                    help="exploration_state 报告 JSON（ordered 必选基线；缺省＝冷启动）")
    ap.add_argument("--state-matrix",
                    help="state_matrix 报告 JSON（uncovered 格点来源，可选）")
    ap.add_argument("--seen-hashes",
                    help="历史候选哈希 JSON 数组（去重，可选）")
    ap.add_argument("--max-per-source", type=int,
                    help="单来源候选上限（不设＝全量并披露）")
    ap.add_argument("--max-total", type=int, help="候选池总量上限")
    ap.add_argument("--max-per-direction", type=int, help="单方向候选上限")
    ap.add_argument("--out", help="输出 JSON（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        directions = _load(args.directions, "directions")
        gate_report = _load(args.gate_report, "gate-report")
        state_matrix = _load(args.state_matrix, "state-matrix")
        seen = _load(args.seen_hashes, "seen-hashes")
        view = expand(directions, gate_report=gate_report,
                      state_matrix=state_matrix, seen_hashes=seen,
                      max_per_source=args.max_per_source,
                      max_total=args.max_total,
                      max_per_direction=args.max_per_direction)
        view["self_check"] = _self_check(view)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not view["self_check"]["ok"]:
        print("自检失败：候选携带判定字段 "
              + json.dumps(view["self_check"]["offenders"], ensure_ascii=False),
              file=sys.stderr)
        return 2

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2),
                       encoding="utf-8")
    d = view["diff"]
    m = view["merge"]
    print(f"候选机械展开：ordered 基线 {m['ordered_baseline_count']} 条全量保留 · "
          f"候选池 {len(m['candidate_pool'])} 条"
          f"（冷启动={'是' if view['cold_start']['degraded'] else '否'}）")
    print(f"差集披露（方向×层）：槽位已覆盖 {d['covered_slot_ratio']} · "
          f"未覆盖 {d['uncovered_slot_ratio']}"
          + (f" · 未覆盖格点 {d['lattice_uncovered']}" if d["lattice_uncovered"] else "")
          + f" · coverage_closed={d['coverage_closed']}")
    print(f"差集披露（方向触达）：{d['covered_ratio']} · 未覆盖 {d['uncovered_ratio']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
