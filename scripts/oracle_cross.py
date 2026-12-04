#!/usr/bin/env python3
"""oracle 判据形式派生交叉表（v1.62 增量4，只读派生）。

从既有单源派生 **method × oracle_source × ORC.source** 交叉表，呈现"判据形式"
与"通道独立性"的组合分布。本脚本：

- **不新增 oracle_kind 字段**——判据形式已能从 `method` + ORC 推出，新字段
  只会成为第二事实源；
- **不判定、不压档**：只输出分布与观察项（observations）作披露；
- 同源守卫不动：同后端不同视图仍属 `same_backend` 非独立，差分信号走
  OBS→候选→复核→裁决既有管线。

数据源（均为既有产物，不另造）：
- 台账 `events.jsonl` 的 `kind=FINISH` 事件：`method` / `oracle_source` / `adv_id`
  （attack 字段在收尾时扁平合并进事件）；
- 对抗 plan：`adversarial.oracles[].source` + `adversarial.obligations[].oracle_ref`，
  用于把 `adv_id` 映射到 ORC 来源类别。

用法：
    python scripts/oracle_cross.py --workspace <dir> [--out oracle-cross.json]
    python scripts/oracle_cross.py --ledger events.jsonl --plan adversarial-plan.json

退出码：0=正常（缺输入只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from collections import Counter
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "oracle_cross/1.0"


def _load_events(path):
    p = Path(path)
    if not p.is_file():
        return None
    events = []
    try:
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line:
                events.append(json.loads(line))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"台账解析失败 {p}: {exc}") from exc
    return events


def _load_json(path):
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"输入解析失败 {p}: {exc}") from exc


def _plan_maps(plan):
    """adv_id → ORC source 的映射；plan 缺段时返回空表（如实披露，不报错）。"""
    adv_to_orc, orc_source = {}, {}
    if not isinstance(plan, dict):
        return adv_to_orc, orc_source
    adversarial = plan.get("adversarial") if isinstance(plan.get("adversarial"), dict) else plan
    for row in adversarial.get("oracles") or []:
        if isinstance(row, dict) and row.get("id"):
            orc_source[str(row["id"])] = str(row.get("source") or "")
    for row in adversarial.get("obligations") or []:
        if isinstance(row, dict) and row.get("id"):
            ref = str(row.get("oracle_ref") or "")
            if ref in orc_source:
                adv_to_orc[str(row["id"])] = orc_source[ref]
    return adv_to_orc, orc_source


def build(events, plan=None):
    adv_to_orc, _ = _plan_maps(plan)
    combos = Counter()
    by_method = Counter()
    by_oracle_source = Counter()
    finish = attributed = unmapped = 0
    unmapped_ids = []
    for event in events or []:
        if event.get("kind") != "FINISH":
            continue
        method = str(event.get("method") or "").strip()
        oracle_source = str(event.get("oracle_source") or "").strip()
        if not method and not oracle_source:
            continue
        finish += 1
        adv_id = str(event.get("adv_id") or "").strip()
        orc = adv_to_orc.get(adv_id, "")
        if adv_id and not orc:
            unmapped += 1
            unmapped_ids.append(adv_id)
        else:
            attributed += 1
        combos[(method or "?", oracle_source or "?", orc or "unmapped")] += 1
        by_method[method or "?"] += 1
        by_oracle_source[oracle_source or "?"] += 1

    observations = []
    if not finish:
        observations.append("台账没有带 method/oracle_source 的 FINISH 记录：交叉表为空")
    if unmapped:
        observations.append(
            f"{unmapped} 条记录的 adv_id 不在 plan obligations 中，"
            f"无法映射 ORC 来源（如 {sorted(set(unmapped_ids))[:5]}）")
    if plan is None:
        observations.append("未提供 plan，ORC.source 一栏全为 unmapped；仅呈现 method×oracle_source")
    for method, count in sorted(by_method.items()):
        sources = {row[1] for row in combos if row[0] == method}
        if sources == {"self_attested"} and count:
            observations.append(
                f"方法 {method} 的 {count} 条记录全部为 self_attested："
                "该判据形式尚无独立通道，结论不得当作已证实（只作披露）")

    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": {"finish_events": finish, "attributed": attributed, "unmapped": unmapped},
        "matrix": [
            {"method": m, "oracle_source": o, "orc_source": s, "count": c}
            for (m, o, s), c in sorted(combos.items())
        ],
        "by_method": dict(sorted(by_method.items())),
        "by_oracle_source": dict(sorted(by_oracle_source.items())),
        "observations": observations,
        "note": ("派生视图：只呈现判据形式×通道独立性组合分布；不新增 oracle_kind 字段、"
                 "不判缺陷、不改任何门禁结论上限。同源守卫不变。"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="oracle 判据形式派生交叉表（只读）")
    ap.add_argument("--workspace", help="自动发现 events.jsonl 与 adversarial-plan.json")
    ap.add_argument("--ledger", help="events.jsonl 路径")
    ap.add_argument("--plan", help="adversarial-plan.json 路径")
    ap.add_argument("--out", help="输出 oracle-cross.json 路径")
    args = ap.parse_args(argv)

    ledger_path = args.ledger
    plan_path = args.plan
    if args.workspace:
        root = Path(args.workspace)
        ledger_path = ledger_path or str(root / "events.jsonl")
        plan_path = plan_path or str(root / "adversarial-plan.json")
    if not ledger_path and not plan_path:
        print("至少提供 --workspace 或 --ledger", file=sys.stderr)
        return 2
    try:
        events = _load_events(ledger_path) if ledger_path else None
        plan = _load_json(plan_path) if plan_path else None
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    result = build(events, plan)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    c = result["counts"]
    print(f"oracle 交叉表：FINISH {c['finish_events']} · 已映射 {c['attributed']} · "
          f"未映射 {c['unmapped']} · 组合 {len(result['matrix'])}")
    for line in result["observations"]:
        print(f"观察：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
