#!/usr/bin/env python3
"""黄金缺陷集回测统计与不可见性校验（借鉴清单 G3 / 5.2 条件 5，只统计不判定）。

条件 5 要求：向隔离环境注入 N 个已知缺陷（含"需求未覆盖"类），自主流程**全数召回**；
种子登记表**对探索流程不可见**、版本化并定期轮换（防过拟合）。

分工（落点争议之外的无争议部分）：
- **注入**属环境侧执行，不在本工具；
- 本工具做协议侧三件事：
  1. **种子表合规**：version/rotation_due/seeds 结构、类型合法、id 唯一、到期提醒；
  2. **不可见性校验**：种子 id 与特征词不得出现在探索/交付产物文本中——
     出现即视为泄题（过拟合风险），回测结果作废并披露；
  3. **召回统计**：found/total、按类型分布、漏召回清单——条件 5 要求全数召回，
     未召回的种子逐一列出（含类型），不粉缩为比例。

种子表**落点不预设**（仓库内/外由用户拍板）：`--seeds` 传路径即用，
本工具不读取包内默认种子文件——包内出现种子表本身就是不可见性违规。

种子类型（条件 5 明示"含需求未覆盖类"）：
    requirement_gap / boundary / permission / state / contract / robustness / other

用法：
    python scripts/golden_recall.py --seeds golden-seeds.json \
        --artifacts <探索产物目录> [--recall recall.json] [--out golden-recall.json]

recall.json（可选）：{"found": ["GOLD-01", ...], "run": "run-id"}——不提供时按
产物目录文本包含种子 id 判召回（弱口径，披露提示）。

退出码：0=正常（问题只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "golden_recall/1.0"

SEED_TYPES = {"requirement_gap", "boundary", "permission", "state",
              "contract", "robustness", "other"}
LEAK_TOKEN_MIN_LEN = 6  # 特征词最短长度（防短词误报）


def _load(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 解析失败 {p}: {exc}") from exc


def _text(value):
    return str(value or "").strip()


def validate_seeds(doc):
    problems = []
    version = _text(doc.get("version"))
    if not version:
        problems.append("种子表缺 version（条件 5 要求版本化）")
    rotation_due = _text(doc.get("rotation_due"))
    rotation_passed = False
    rotation_due_valid = False
    if not rotation_due:
        problems.append("种子表缺 rotation_due（条件 5 要求定期轮换）")
    else:
        try:
            due = datetime.date.fromisoformat(rotation_due)
            rotation_due_valid = True
            rotation_passed = due < datetime.date.today()
        except ValueError:
            problems.append(f"rotation_due 非法日期（须 YYYY-MM-DD）：{rotation_due}")
    seeds = [s for s in (doc.get("seeds") or []) if isinstance(s, dict)]
    if not seeds:
        problems.append("种子表无种子条目")
    ids, types = [], {}
    for index, seed in enumerate(seeds):
        sid = _text(seed.get("id"))
        if not sid:
            problems.append(f"seeds[{index}] 缺 id")
            continue
        if sid in ids:
            problems.append(f"种子 id 重复：{sid}")
        ids.append(sid)
        stype = _text(seed.get("type"))
        if stype not in SEED_TYPES:
            problems.append(f"种子 {sid} 类型非法（{stype!r}，允许 {sorted(SEED_TYPES)}）")
        else:
            types.setdefault(stype, []).append(sid)
        if not _text(seed.get("description")):
            problems.append(f"种子 {sid} 缺 description（召回比对需要特征描述）")
    return {"problems": problems, "ids": ids, "types": types,
            "version": version, "rotation_due": rotation_due,
            "rotation_due_valid": rotation_due_valid,
            "rotation_passed": rotation_passed, "seeds": seeds}


def _collect_texts(artifacts_dir, excluded_paths=()):
    texts = []
    excluded = set()
    for value in excluded_paths:
        if not value:
            continue
        try:
            excluded.add(Path(value).resolve())
        except (OSError, ValueError):
            continue
    for path in Path(artifacts_dir).rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.resolve() in excluded:
                continue
        except OSError:
            continue
        if path.suffix.lower() not in {".json", ".jsonl", ".md", ".txt", ".csv", ".html"}:
            continue
        try:
            texts.append(path.read_text(encoding="utf-8-sig", errors="ignore"))
        except OSError:
            continue
    return texts


def build(seeds_doc, artifacts_dir, recall_doc=None, excluded_paths=()):
    check = validate_seeds(seeds_doc)
    ids = check["ids"]
    artifact_texts = (_collect_texts(artifacts_dir, excluded_paths)
                      if artifacts_dir else [])
    found = None
    weak_inference = False
    if recall_doc is not None:
        found = set(_text(i) for i in (recall_doc.get("found") or []))
    elif artifacts_dir and ids:
        # 弱口径：产物文本出现种子 id 即算"疑似召回"；须披露是弱口径
        blob = "\n".join(artifact_texts)
        found = {sid for sid in ids if sid in blob}
        weak_inference = True
    missing = [sid for sid in ids if found is None or sid not in found]
    observed_recall_rate = round((len(ids) - len(missing)) / len(ids), 4) if ids else None

    # 泄露扫描复用同一份已排除评测侧文件的文本：种子表、召回清单、输出报告
    # 本身含有种子 id，混入扫描会把统计工具自己当成泄题源（观测值自污染）。
    leaks = []
    if artifact_texts and ids:
        blob = "\n".join(artifact_texts).lower()
        for seed in check["seeds"]:
            sid = _text(seed.get("id"))
            if sid and sid.lower() in blob:
                leaks.append({"seed_id": sid, "via": "id"})
                continue
            description = _text(seed.get("description"))
            tokens = [t for t in description.split() if len(t) >= LEAK_TOKEN_MIN_LEN]
            hit = next((t for t in tokens if t.lower() in blob), None)
            if hit:
                leaks.append({"seed_id": sid, "via": f"description:{hit}"})
    # 产物里出现整张种子表文件名也是泄题信号
    if artifact_texts and "golden-seeds" in "\n".join(artifact_texts).lower():
        leaks.append({"seed_id": "（种子表文件名出现）", "via": "filename"})
    # 泄题即作废：正式 recall_rate 置空（不粉饰），观测值保留供排查
    recall_rate = None if leaks else observed_recall_rate

    by_type = [{"type": t, "total": len(sids),
                "found": len([s for s in sids if found and s in found])}
               for t, sids in sorted(check["types"].items())]

    disclosure = []
    disclosure.extend(check["problems"])
    if check["rotation_passed"]:
        disclosure.append(f"种子表已过轮换期（rotation_due {check['rotation_due']}）："
                          "应轮换后再回测，否则有过拟合风险")
    if leaks:
        disclosure.append(f"不可见性违规 {len(leaks)} 处：种子信息出现在探索产物中，"
                          "回测结果作废（防过拟合）——正式 recall_rate 置空，"
                          f"观测值 {observed_recall_rate} 仅留排查")
    if weak_inference:
        disclosure.append("召回为弱口径（按产物文本含种子 id 推断）："
                          "正式回测应提供 --recall 显式召回清单")
    if ids and recall_rate is not None and recall_rate < 1.0:
        disclosure.append(
            f"未全数召回：{len(missing)}/{len(ids)} 条未召回 —— "
            + "、".join(missing) + "（未命中种子**保留**并触发判据修复，不是退役理由）")

    # 轮换原则（2026-12-11 C 项定案）：用满即换／未命中保留触发判据修复／退役只看额度
    run_completed = recall_doc is not None or bool(artifacts_dir)
    rotation_directive = {
        "used_swap": run_completed,
        "directive": ("本表已完成一次回测：按「用满即换」应轮换——换新种子表并 "
                      "version+1；**未命中种子保留**（它们驱动判据修复），"
                      "新表从额度内补入新种子"
                      if run_completed else
                      "种子表尚未用于回测：无需轮换"),
        "keep_unrecalled": missing,
        "retire_rule": ("退役只看额度：仅当种子额度用尽才退役；"
                        "未命中、类型、难度等其它理由均不得退役"),
    }
    if run_completed:
        disclosure.append("轮换提示：用满即换——本表已用于回测，应轮换换新种子；"
                          "未命中种子保留并触发判据修复")
    if not ids:
        disclosure.append("无种子可统计：不得声明召回率")
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": {
            "seeds": len(ids),
            "found": len(ids) - len(missing) if found is not None else None,
            "missing": len(missing) if found is not None else None,
            "recall_rate": recall_rate,
            "observed_recall_rate": observed_recall_rate,
            "leaks": len(leaks),
            "types": len(check["types"]),
        },
        "seed_table": {"version": check["version"],
                       "rotation_due": check["rotation_due"],
                       "rotation_due_valid": check["rotation_due_valid"],
                       "rotation_passed": check["rotation_passed"]},
        "rotation_directive": rotation_directive,
        "recall_rate": recall_rate,
        "found_ids": sorted(found) if found is not None else None,
        "missing_ids": missing,
        "by_type": by_type,
        "invisibility_leaks": leaks,
        "disclosure": disclosure,
        "note": ("协议侧统计：注入属环境侧执行；召回率是回测指标不是产品结论；"
                 "不可见性违规时回测作废；轮换原则＝用满即换／未命中保留触发判据修复／"
                 "退役只看额度；种子表落点由用户拍板，本工具不预设"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="黄金集回测统计与不可见性校验（只统计）")
    ap.add_argument("--seeds", required=True, help="种子表 JSON（落点由调用者给，包内不预置）")
    ap.add_argument("--artifacts", help="探索/交付产物目录（文本扫描）")
    ap.add_argument("--recall", help="显式召回清单 JSON（found 数组；优先于弱口径）")
    ap.add_argument("--out", help="输出 golden-recall.json（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        seeds_doc = _load(args.seeds, "种子表")
        recall_doc = _load(args.recall, "召回清单") if args.recall else None
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not args.artifacts and recall_doc is None:
        print("必须提供 --artifacts 或 --recall 之一（否则无从统计召回）", file=sys.stderr)
        return 2

    # 评测侧文件（种子表/召回清单/本工具输出）不进泄露扫描范围
    view = build(seeds_doc, args.artifacts, recall_doc,
                 excluded_paths=[args.seeds, args.recall, args.out])
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"黄金回测：种子 {c['seeds']} · 召回 {c['found']}/{c['seeds']}"
          f"（{c['recall_rate']}）· 泄题 {c['leaks']} 处")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
