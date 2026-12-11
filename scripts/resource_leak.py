#!/usr/bin/env python3
"""资源泄漏检测机制（借鉴清单 G3 第一批 / bombadil 默认属性网，阈值待定值）。

检测对象与阈值口径（方案 2.3）：内存 / 句柄 / 监听器 / 连接池。**阈值属"值"，按参数表
在 G3 第一批上线前定值**——因此本模块的默认行为是**只披露不判定**：

- 阈值全部缺失 → 只输出增长量并披露"阈值未定值，不得判为泄漏或正常"；
- 阈值已给且增长超阈 → 出 `verdict=pending` 候选（触发→线索→归因→裁决，不直接 FAIL）；
- 样本不足两点 / 数值缺失 → `inconclusive`，不得当作"无泄漏"。

纪律：不判定缺陷、不写 severity；候选交 finding-triage 复核。

用法：
    python scripts/resource_leak.py --samples leak-samples.json \
        [--thresholds leak-thresholds.json] [--out resource-leak.json]

samples.json：{"ref": "OBS-ACT-004", "samples": [{"at": 1, "memory_bytes": 1e8, ...}, ...]}
thresholds.json：{"memory_bytes_growth": 50000000, "handles_growth": 5, ...}

退出码：0=正常（缺阈值只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "resource_leak/1.0"

METRICS = ("memory_bytes", "handles", "listeners", "connections")


def _load(path, label, required=True):
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        if required:
            raise ValueError(f"{label} 不存在: {p}")
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 解析失败 {p}: {exc}") from exc


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def build(samples_doc, thresholds_doc):
    samples = [s for s in (samples_doc.get("samples") or []) if isinstance(s, dict)]
    thresholds = thresholds_doc or {}
    ref = str(samples_doc.get("ref") or "").strip() or None
    rows, candidates, disclosure = [], [], []
    if len(samples) < 2:
        disclosure.append(
            f"样本 {len(samples)} 个（需 ≥2 才可比较增长）：无法判断泄漏，"
            "不得当作无泄漏")
    for metric in METRICS:
        values = [v for v in (_num(s.get(metric)) for s in samples) if v is not None]
        threshold = _num(thresholds.get(f"{metric}_growth"))
        if len(values) < 2:
            rows.append({"metric": metric, "growth": None, "threshold": threshold,
                         "status": "inconclusive",
                         "reason": f"有效样本 {len(values)} 个，不足以计算增长"})
            continue
        growth = values[-1] - values[0]
        row = {"metric": metric, "samples": len(values), "growth": growth,
               "threshold": threshold}
        if threshold is None:
            row.update({"status": "unconfigured",
                        "reason": "阈值未定值（参数表定值前只披露增长量，不判定）"})
        elif growth > threshold:
            row.update({"status": "over_threshold",
                        "reason": f"增长 {growth} 超过阈值 {threshold}"})
            candidates.append({
                "id": f"CAND-LEAK-{metric}",
                "ref": ref,
                "verdict": "pending",
                "basis": f"资源增长超阈：{metric} +{growth}（阈值 {threshold}）",
                "evidence": [],
            })
        else:
            row.update({"status": "within_threshold",
                        "reason": f"增长 {growth} 未超阈值 {threshold}"})
        rows.append(row)
    unconfigured = [r["metric"] for r in rows if r["status"] == "unconfigured"]
    if unconfigured:
        disclosure.append("阈值未定值的检测对象：" + "、".join(unconfigured)
                          + "（只披露增长量；不得判为泄漏或正常）")
    counts = {
        "samples": len(samples),
        "metrics": len(METRICS),
        "over_threshold": sum(1 for r in rows if r["status"] == "over_threshold"),
        "within_threshold": sum(1 for r in rows if r["status"] == "within_threshold"),
        "unconfigured": len(unconfigured),
        "inconclusive": sum(1 for r in rows if r["status"] == "inconclusive"),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "ref": ref,
        "counts": counts,
        "metrics": rows,
        "candidates": candidates,
        "disclosure": disclosure,
        "note": ("默认属性网机制：触发→线索→候选→归因→裁决，不直接 FAIL；"
                 "阈值未定值前只披露增长量，不得据此判泄漏或正常"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="资源泄漏检测机制（阈值未定值只披露）")
    ap.add_argument("--samples", required=True, help="泄漏指标采样 JSON")
    ap.add_argument("--thresholds", help="阈值 JSON（缺省＝阈值未定值，只披露）")
    ap.add_argument("--out", help="输出 resource-leak.json 路径（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        samples_doc = _load(args.samples, "samples")
        thresholds_doc = _load(args.thresholds, "thresholds", required=False)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(samples_doc, thresholds_doc)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"资源泄漏：样本 {c['samples']} · 超阈 {c['over_threshold']}"
          f" · 阈内 {c['within_threshold']} · 阈值未定 {c['unconfigured']}"
          f" · 不可判定 {c['inconclusive']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
