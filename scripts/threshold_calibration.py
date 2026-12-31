#!/usr/bin/env python3
"""杀伤率门槛定值校准（借鉴清单 G3 / 参数表，只产候选不代定）。

方案 4.1 待定参数表：「杀伤率门槛 X%，定值时点＝G3 第一批上线前，定值依据＝
`assertion_mutation.py` 现有基线校准」。本脚本把"校准"变成可机械执行的步骤：

- 输入：一次或多次 `assertion_mutation.py` 的**真实运行结果**（`--result` 可重复）；
- 输出：kill_rate 分布＋**候选门槛**（中位数向下取整到 0.05 粒度）；
- **候选只是候选**：写入参数表必须经用户确认，本工具不代定、不落参数表；
- `example_only` 结果（教学/演示数据）参与统计但候选标记 `example_only=true`，
  **禁止写入参数表**——示例数据定出来的门槛没有校准效力；
- `kill_rate` 缺失（verified=0）或断言未验证（missing>0）的结果**不参与**统计，
  并单独披露——污染样本定出来的门槛是假校准。

用法：
    python scripts/threshold_calibration.py --result run1.json --result run2.json \
        [--out threshold-candidates.json]

退出码：0=正常（无可用样本只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import statistics
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "threshold_calibration/1.0"
GRID = 0.05  # 候选门槛粒度
CURRENT_DEFAULT = 0.8  # assertion_mutation.DEFAULT_MIN_KILL_RATE，仅作对照


def _load(path):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"结果文件不存在: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"结果解析失败 {p}: {exc}") from exc


def _quantile(sorted_values, q):
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, max(0, round(q * (len(sorted_values) - 1))))
    return sorted_values[index]


def _grid_floor(value):
    return round(int(value / GRID) * GRID, 4)


def build(results):
    samples, excluded = [], []
    for index, (label, doc) in enumerate(results):
        if not isinstance(doc, dict) or "kill_rate" not in doc:
            excluded.append({"source": label, "reason": "缺少 kill_rate 字段（非 assertion_mutation 输出）"})
            continue
        rate = doc.get("kill_rate")
        example_only = bool(doc.get("example_only"))
        if rate is None:
            excluded.append({"source": label, "reason": "kill_rate 为 null（verified=0）"})
            continue
        if doc.get("missing"):
            excluded.append({"source": label,
                             "reason": f"存在未验证断言 {len(doc['missing'])} 条（污染样本）"})
            continue
        if doc.get("unverified"):
            excluded.append({"source": label,
                             "reason": f"存在无证据/对象不符/冲突的变异声明 {len(doc['unverified'])} 条（污染样本）"})
            continue
        if not isinstance(rate, (int, float)) or isinstance(rate, bool) or not 0 <= rate <= 1:
            excluded.append({"source": label, "reason": f"kill_rate 非法值 {rate!r}"})
            continue
        samples.append({"source": label, "kill_rate": float(rate),
                        "example_only": example_only, "killed": doc.get("killed"),
                        "verified": doc.get("verified")})
    real = [s for s in samples if not s["example_only"]]
    pooled = real or samples
    rates = sorted(s["kill_rate"] for s in pooled)
    disclosure = []
    if not rates:
        disclosure.append("无可用 kill_rate 样本：无法定值，门槛维持现值 "
                          f"{CURRENT_DEFAULT} 并保持【待定】登记")
    else:
        median = statistics.median(rates)
        candidate = _grid_floor(median)
        if real:
            disclosure.append(
                f"候选门槛 {candidate}（中位数 {median} 向下取整到 {GRID} 粒度）："
                "**写入参数表前须经用户确认**，本工具不代定")
        if samples and not real:
            disclosure.append(
                "全部样本均为 example_only：候选**禁止写入参数表**，"
                "须以真实运行结果重新校准")
        if len(rates) < 3:
            disclosure.append(
                f"样本仅 {len(rates)} 个（建议 ≥3）：候选置信度不足，"
                "定值前应补真实运行")
    candidates = None
    if rates:
        candidates = {
            "candidate_min_kill_rate": _grid_floor(statistics.median(rates)),
            "observed_min": min(rates),
            "observed_median": statistics.median(rates),
            "observed_p25": _quantile(rates, 0.25),
            "observed_p75": _quantile(rates, 0.75),
            "observed_max": max(rates),
            "grid": GRID,
            "example_only": not real,
            "needs_human_confirmation": True,
            "current_default_for_reference": CURRENT_DEFAULT,
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": {"inputs": len(results), "samples": len(samples),
                   "real": len(real), "example_only": len(samples) - len(real),
                   "excluded": len(excluded)},
        "samples": samples,
        "excluded": excluded,
        "candidates": candidates,
        "disclosure": disclosure,
        "note": ("校准只产候选：数值进入参数表（4.1）须经用户确认；"
                 "example_only 样本的候选禁止进入参数表"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="杀伤率门槛定值校准（只产候选）")
    ap.add_argument("--result", dest="results", action="append", required=True,
                    help="assertion_mutation.py 输出 JSON（可重复）")
    ap.add_argument("--out", help="输出 threshold-candidates.json（缺省只打印摘要）")
    args = ap.parse_args(argv)

    results = []
    try:
        for path in args.results:
            results.append((str(path), _load(path)))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(results)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"校准：输入 {c['inputs']} · 有效样本 {c['samples']}"
          f"（真实 {c['real']} / 示例 {c['example_only']}）· 剔除 {c['excluded']}")
    if view["candidates"]:
        cd = view["candidates"]
        print(f"候选门槛：{cd['candidate_min_kill_rate']}"
              f"（观测 {cd['observed_min']}–{cd['observed_max']}，"
              f"中位数 {cd['observed_median']}；现默认 {CURRENT_DEFAULT} 仅对照）")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
