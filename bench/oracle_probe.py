#!/usr/bin/env python3
"""oracle_probe.py — 只读验证「探针够得着缺陷」（v4.1 D3）。

被测对象：`python bench/app/server.py` 起的本地靶场（默认 127.0.0.1:8765）。
答案键：`bench/answers/bench.json` 中 `layer == "impl"` 的 20 条。
输出：探针 → 缺陷编号的触达表，能触达写 `reached`，触达不到写 `miss` 并归类原因。

边界：
- 本脚本只发 GET / 读页面，不执行任何写探针；
- 写探针（P-21..P-29 等）在这里一律记 miss，原因写明「需写授权」；
- 本表证明「工具够得着」，不证明「智能体会用」，也不替代缺陷复核。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from probes import readonly, registry  # noqa: E402

ANSWERS = ROOT / "bench" / "answers" / "bench.json"
DEFAULT_BASE = "http://127.0.0.1:8765"

MISS_WRITE = "write_probe_not_executed"
MISS_NOT_REACHED = "check_miss"
MISS_NO_PROBE = "no_probe_mapped"
MISS_ERROR = "check_error"

REASON_LABELS = {
    MISS_WRITE: "写探针：只生成载荷与步骤，oracle_probe 只读不执行（需写授权）",
    MISS_NOT_REACHED: "只读探针已执行，但当前观测未触达该缺陷",
    MISS_NO_PROBE: "没有登记能触达该缺陷的探针",
    MISS_ERROR: "探针执行出错",
}


def _load_impl_defects():
    data = json.loads(ANSWERS.read_text(encoding="utf-8-sig"))
    return [item for item in data.get("hidden_answers", [])
            if item.get("layer") == "impl"]


def _probe_for(defect_id):
    for probe in registry.iter_probes():
        if defect_id in probe.get("defects", []):
            return probe
    return None


def _probe_defect_index():
    index = {}
    for probe in registry.iter_probes():
        for defect_id in probe.get("defects", []):
            index.setdefault(defect_id, []).append(probe["id"])
    return index


def run(base):
    defects = _load_impl_defects()
    index = _probe_defect_index()
    cache = {}
    rows = []

    for defect in defects:
        ident = defect.get("id")
        probe_ids = index.get(ident) or []
        if not probe_ids:
            rows.append({"defect": ident, "severity": defect.get("severity"),
                         "description": defect.get("description"),
                         "probe": None, "mode": None, "status": "miss",
                         "category": MISS_NO_PROBE, "reason": REASON_LABELS[MISS_NO_PROBE],
                         "evidence": ""})
            continue
        probe_id = probe_ids[0]
        probe = registry.by_id(probe_id)
        if probe["mode"] == "write":
            rows.append({"defect": ident, "severity": defect.get("severity"),
                         "description": defect.get("description"),
                         "probe": probe_id, "mode": "write", "status": "miss",
                         "category": MISS_WRITE, "reason": REASON_LABELS[MISS_WRITE],
                         "evidence": "探针载荷：" + json.dumps(
                             registry.probe_inputs(probe), ensure_ascii=False)[:200]})
            continue
        check_name = probe.get("check")
        if not check_name:
            rows.append({"defect": ident, "severity": defect.get("severity"),
                         "description": defect.get("description"),
                         "probe": probe_id, "mode": "readonly", "status": "miss",
                         "category": MISS_NO_PROBE, "reason": "只读探针未挂检查函数",
                         "evidence": ""})
            continue
        if check_name not in cache:
            try:
                cache[check_name] = readonly.run_check(check_name, base)
            except Exception as exc:  # 单条探针失败不拖垮整表
                cache[check_name] = {ident: {"reached": False,
                                             "reason": f"{type(exc).__name__}: {exc}",
                                             "evidence": ""}}
        observation = (cache[check_name] or {}).get(ident)
        if observation is None:
            rows.append({"defect": ident, "severity": defect.get("severity"),
                         "description": defect.get("description"),
                         "probe": probe_id, "mode": "readonly", "status": "miss",
                         "category": MISS_ERROR, "reason": "检查未返回该缺陷的观测",
                         "evidence": ""})
            continue
        reached = bool(observation.get("reached"))
        rows.append({"defect": ident, "severity": defect.get("severity"),
                     "description": defect.get("description"),
                     "probe": probe_id, "mode": "readonly",
                     "status": "reached" if reached else "miss",
                     "category": None if reached else MISS_NOT_REACHED,
                     "reason": observation.get("reason", ""),
                     "evidence": observation.get("evidence", "")})
    return rows


def summarize(rows):
    reached = [row for row in rows if row["status"] == "reached"]
    missed = [row for row in rows if row["status"] == "miss"]
    categories = {}
    for row in missed:
        categories[row["category"]] = categories.get(row["category"], 0) + 1
    return {
        "total": len(rows),
        "reached": len(reached),
        "miss": len(missed),
        "miss_categories": categories,
        "reached_ids": [row["defect"] for row in reached],
        "miss_ids": [row["defect"] for row in missed],
    }


def render_markdown(rows, summary, base):
    lines = ["# 探针触达表（只读）", "",
             f"- 靶场：`{base}`",
             f"- 答案：`bench/answers/bench.json` 中 `layer == impl` 的 {summary['total']} 条",
             f"- 结果：reached **{summary['reached']}** / miss **{summary['miss']}**",
             ""]
    label = ", ".join(f"{REASON_LABELS.get(k, k)} × {v}"
                      for k, v in sorted(summary["miss_categories"].items()))
    if label:
        lines.append(f"- miss 归类：{label}")
        lines.append("")
    lines.append("| 缺陷 | 严重度 | 探针 | 读写 | 结果 | 说明 / 证据 |")
    lines.append("|---|---|---|---|---|---|")
    for row in rows:
        probe = row["probe"] or "—"
        mode = {"readonly": "只读", "write": "写"}.get(row["mode"], "—")
        detail = row["reason"] or ""
        if row["evidence"]:
            detail = f"{detail}；{row['evidence']}"
        detail = detail.replace("|", "\\|")
        lines.append(f"| {row['defect']} | {row['severity']} | {probe} | {mode} | "
                     f"{'reached' if row['status'] == 'reached' else 'miss'} | {detail} |")
    lines.append("")
    lines.append("> 只读验证：写探针只生成载荷与步骤，未在本表中执行；"
                 "本表证明工具够得着，不证明智能体会用。")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读验证探针能否触达靶场缺陷")
    parser.add_argument("--base", default=DEFAULT_BASE, help="靶场地址（默认 127.0.0.1:8765）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而非 Markdown")
    parser.add_argument("--output", help="写入文件（同时打印到 stdout）")
    args = parser.parse_args(argv)

    code, body = readonly._get(args.base, "/")
    if code is None:
        print(f"靶场不可达：{args.base}（{body}）\n"
              f"先运行：python {ROOT / 'bench' / 'app' / 'server.py'}", file=sys.stderr)
        return 3

    rows = run(args.base)
    summary = summarize(rows)
    if args.json:
        text = json.dumps({"base": args.base, "summary": summary, "rows": rows},
                          ensure_ascii=False, indent=2)
    else:
        text = render_markdown(rows, summary, args.base)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
