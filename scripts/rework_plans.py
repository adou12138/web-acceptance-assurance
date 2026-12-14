#!/usr/bin/env python3
"""rework_plans.py — 受限复跑与最小化计划（第三阶段，只产计划不执行不判定）。

两个 Ephyra 锚点的机械化（remember.rs / shrinking.rs 的对应物，作用在计划层）：

**受限复跑（replay 子命令，对应 remember.rs）**
- 对历史复核裁定为放弃（rejected）或未定（unresolved）的候选，生成受限复跑计划：
  在**原复现条件组**（版本+环境+数据初态+步骤条件）下重打，验证裁定是否稳定。
- **回放"被丢弃"≠通过**：复跑结果只作复现证据，三态枚举
  （reproduced / not_reproduced / precondition_unmet）；被丢弃候选复跑再现也
  不自动翻案、不刷新首败、不计为新的 PASS——翻案必须重新走裁决。
- 有界：每候选复跑次数上限（--max-reruns，默认 2）+ 计划总数上限（--max-plans，
  默认 20），超出截断披露。
- 隔离：计划自带只读/隔离声明要求，写操作候选不在复跑范围。

**最小化（shrink 子命令，对应 shrinking.rs）**
- **前置硬门槛：缩小前必须确认原失败可复现**——--repro-status 非 reproduced 时
  拒绝生成缩减计划（not_reproduced / precondition_unmet 都不缩减、不撤销首败）。
- 单变量缩减：每次只删一个非必要条件（步骤/输入），逐候选要求验证复跑；
  必要前置（required=true，角色/并发顺序/前置数据）不进缩减集合——删掉必要
  前置使问题消失等于没有最小化。
- 证据绑定：verified_minimal 必须绑定 minimization_evidence（引用验证复跑的
  样本事件），缺证据不冒充已最小化（与 finding_summary 口径一致）；
  任一缩减候选验证失败记 reduce_failed，不撤销首败。
- **残差核验（E 项定案，fast-check shrink 对齐）**：验证复跑须 seed 固定
  （--seed 留痕），且最小化确认前必须用固定 seed 逐条重放原始输入
  （input_replay_residual）——重放不复现记 input_replay_not_reproduced，
  不撤销首败、由裁决区分。seed 缺省时计划声明未固定、不得执行缩减验证；
  非 Node 环境降级另落。

边界（红线）：产物为计划/候选，无判定字段（过 scan_loop_products 口径）；
不新增停机条件、不改门禁；判定只发生在裁决。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import finding_summary as _FS  # noqa: E402

DEFAULT_MAX_RERUNS = 2
DEFAULT_MAX_PLANS = 20
DEFAULT_MAX_REMOVALS = 5
REPLAY_KIND = "restricted_replay_plan"
SHRINK_KIND = "minimization_plan"
REPRO_STATES = ("reproduced", "not_reproduced", "precondition_unmet")
CONDITION_KINDS = ("step", "input", "precondition")
REPLAY_TARGET_VERDICTS = ("rejected", "unresolved")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def replay_plans(events, reviews, max_reruns=DEFAULT_MAX_RERUNS,
                 max_plans=DEFAULT_MAX_PLANS):
    """对被丢弃/未定候选生成受限复跑计划。返回 (plans, summary)；不改输入。

    复用 finding_summary 的聚类与末条裁定（末条生效口径一致）；
    复现条件取该候选的复现条件分组（不含结果码）；条件缺失时显式披露
    reproduction_conditions_missing，不静默当作"无条件也可复跑"。
    """
    summary = _FS.summarize(events, reviews)
    plans = []
    truncated = conditions_missing = 0
    for cand in summary.get("candidates") or []:
        if len(plans) >= max_plans:
            truncated = True
            break
        if cand.get("verdict") not in REPLAY_TARGET_VERDICTS:
            continue
        groups = cand.get("reproduction_groups") or []
        conditions = [group["key"] for group in groups]
        # 条件缺失 = 没有分组，或分组键全为空串（事件未登记环境/初态/步骤条件）——
        # 此时复跑计划退化为基础重打，必须显式披露，不静默当作"有条件可复现"。
        conditions_meaningful = any(
            str(value or "").strip() for cond in conditions for value in cond.values())
        if not conditions_meaningful:
            conditions_missing += 1
        plans.append({
            "id": f"RREPLAY-{cand['finding_id']}",
            "kind": REPLAY_KIND,
            "finding_id": cand["finding_id"],
            "reproduction_conditions": conditions,
            "reproduction_conditions_missing": not conditions_meaningful,
            "reruns_allowed": max_reruns,
            "isolation": {
                "mode": "readonly_isolated",
                "declaration": "复跑前提交只读声明；写操作候选不在复跑范围",
                "evidence_grade": "复跑产出为 E1 真实执行证据时才可引用",
            },
            "outcome_enum": list(REPRO_STATES),
            "replay_not_pass": "回放被丢弃≠通过：复跑结果只作复现证据，"
                               "被丢弃候选复跑再现也不自动翻案、不刷新首败，"
                               "翻案必须重新走裁决",
            "original_samples": sorted({sample for cluster in cand.get("clusters") or []
                                        for sample in cluster.get("samples") or []}),
            "basis": "历史复核裁定为放弃/未定（finding-reviews 末条）；受限复跑仅验证裁定稳定性。"
                     "注意：rejected 口径含环境类误报——复跑现象再现也可能只是环境/数据初态问题"
                     "重现而非产品缺陷重现，不得直接作翻案依据，区分由裁决裁定",
            "generated_at": _now(),
        })
    summary_out = {
        "generated": len(plans),
        "truncated": truncated,
        "reproduction_conditions_missing": conditions_missing,
        "target_verdicts": list(REPLAY_TARGET_VERDICTS),
        "max_reruns": max_reruns,
        "max_plans": max_plans,
    }
    return plans, summary_out


def shrink_plan(events, finding_id, repro_status, repro_ref,
                conditions, max_removals=DEFAULT_MAX_REMOVALS, seed=None):
    """生成最小化计划。前置硬门槛：原失败必须已确认可复现。

    conditions: [{id, kind(step|input|precondition), desc, required?}]——
    必要前置（required=true 或 kind=precondition）不进缩减集合。
    seed：验证复跑的固定种子（E 项定案补残差）——提供时计划要求全部验证复跑
    使用同一 seed 并在计划中留痕；缺省时计划声明 seed 未固定、验证复跑须先补
    seed 再执行（非 Node 环境的降级方案另落，不在本计划范围）。
    返回 (plan, reason)：未复现/前置不满足时 plan 为 None，reason 说明
    不缩减且不撤销首败。
    """
    if repro_status not in REPRO_STATES:
        raise ValueError(f"--repro-status 必须为 {list(REPRO_STATES)} 之一")
    if seed is not None and not str(seed).strip():
        raise ValueError("--seed 不得为空白字符串；未固定 seed 请省略该参数")
    for cond in conditions or []:
        if not isinstance(cond, dict) or not str(cond.get("id") or "").strip():
            raise ValueError("conditions 每项须为含非空 id 的对象")
        if cond.get("kind") not in CONDITION_KINDS:
            raise ValueError(f"conditions[].kind 必须为 {list(CONDITION_KINDS)} 之一")
    if repro_status != "reproduced":
        return None, (f"原失败复现状态为 {repro_status}：缩小前必须确认原失败可复现，"
                      "未复现/前置不满足都不缩减、不撤销首败（首败样本保留原状）")
    sample_events = sorted(
        (e for e in events if isinstance(e, dict)
         and _FS._field(e, "finding_id") == finding_id and e.get("event_id")),
        key=lambda e: str(e.get("event_id")))
    samples = sorted({str(e.get("event_id")) for e in sample_events})
    if not samples:
        raise ValueError(f"{finding_id} 在事件台账中无样本，无从缩减")
    # 事件 ID 只是证据引用，不是可重放输入。只有 actual_inputs 才是执行时
    # 登记的真实取值；缺失时明确标为不可重放，不能拿 ID 顶替后宣称闭环。
    replay_inputs = []
    for event in sample_events:
        raw_inputs = event.get("actual_inputs")
        valid_inputs = (
            isinstance(raw_inputs, list) and bool(raw_inputs)
            and all(isinstance(item, dict) and str(item.get("field") or "").strip()
                    and "value" in item for item in raw_inputs))
        replay_inputs.append({
            "sample_event_id": str(event.get("event_id")),
            "attempt_id": str(event.get("attempt_id") or "") or None,
            "actual_inputs": raw_inputs if valid_inputs else None,
            "replayable": valid_inputs,
            "reason": (None if valid_inputs else
                       "原事件未登记完整 actual_inputs，不能用事件 ID 代替原始输入；"
                       "须先补齐可核验输入或登记非 Node 降级方案"),
        })
    unplayable = sum(1 for item in replay_inputs if not item["replayable"])
    # 复现引用可审计：--repro-ref 由人工传入，若台账里既无同名 event_id 也无同名
    # attempt_id，照常出计划但显式标记「未在台账中找到」——不假装已核验，
    # 是否采信由裁决裁定（复跑证据可能尚未归档到本次输入)。
    known_ids = {str(e.get("event_id") or "") for e in events if isinstance(e, dict)}
    known_ids |= {str(e.get("attempt_id") or "") for e in events if isinstance(e, dict)}
    repro_ref_found = bool(repro_ref) and str(repro_ref) in known_ids
    removable = [c for c in conditions
                 if not c.get("required") and c.get("kind") != "precondition"]
    removals = []
    for cond in removable[:max_removals]:
        removals.append({
            "remove": str(cond["id"]),
            "kind": cond["kind"],
            "desc": str(cond.get("desc") or ""),
            "verify_rerun_required": True,
        })
    plan = {
        "id": f"SHRINK-{finding_id}",
        "kind": SHRINK_KIND,
        "finding_id": finding_id,
        "base_reproduction_confirmed": {"status": repro_status, "ref": repro_ref,
                                         "ref_found_in_events": repro_ref_found},
        "original_samples": samples,
        "removal_candidates": removals,
        "removal_candidates_empty": not removals,
        "removal_truncated": len(removable) > len(removals),
        "required_preconditions_kept": [str(c["id"]) for c in conditions
                                        if c.get("required") or c.get("kind") == "precondition"],
        "single_variable": True,
        # E 项定案补残差（fast-check shrink 对齐）：seed 固定＋输入重放。
        # 残差核验是计划的执行要求，不判定——结果三态与翻案口径同 replay。
        "seed_policy": {
            "seed": str(seed).strip() if seed is not None else None,
            "fixed": seed is not None,
            "input_replay_ready": seed is not None and unplayable == 0,
            "requirement": ("全部验证复跑必须使用同一固定 seed，"
                            "计划留痕 seed 值；seed 缺省时不得执行缩减验证，"
                            "须先固定 seed（非 Node 环境降级另落，不在本计划）；"
                            "存在不可重放样本时同样不得宣称输入重放条件齐备"),
        },
        "input_replay_residual": {
            "requirement": ("最小化确认前必须用固定 seed 逐条重放 replay_inputs "
                            "中的 actual_inputs：重放仍失败才允许登记 verified_minimal；"
                            "重放不复现记 input_replay_not_reproduced——"
                            "可能是最小化误删条件或复现本身不稳定，"
                            "不撤销首败、由裁决区分；replayable=false 的样本"
                            "不得当作已具备输入重放条件"),
            "sample_event_ids": samples,
            "replay_inputs": replay_inputs,
            "unplayable_samples": unplayable,
            "all_inputs_replayable": unplayable == 0,
            "outcome_enum": list(REPRO_STATES) + ["input_replay_not_reproduced"],
        },
        "evidence_binding_required": "verified_minimal 必须绑定 minimization_evidence"
                                     "（引用验证复跑的样本事件），缺证据不冒充已最小化",
        "reduce_failed_semantics": "任一缩减候选验证失败记 reduce_failed，不撤销首败",
        "basis": "单变量缩减：每次只删一个非必要条件并验证复跑；判定与登记由裁决/台账承担",
        "generated_at": _now(),
    }
    return plan, None


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="受限复跑与最小化计划（只产计划不执行不判定；回放被丢弃≠通过）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_replay = sub.add_parser("replay", help="对被丢弃/未定候选生成受限复跑计划")
    p_replay.add_argument("--events", required=True, help="对抗事件 JSONL")
    p_replay.add_argument("--reviews", help="候选复核 JSONL（末条生效）")
    p_replay.add_argument("--max-reruns", dest="max_reruns", type=int, default=DEFAULT_MAX_RERUNS)
    p_replay.add_argument("--max-plans", dest="max_plans", type=int, default=DEFAULT_MAX_PLANS)
    p_replay.add_argument("--out", help="计划 JSONL 输出路径（缺省只打印摘要）")

    p_shrink = sub.add_parser("shrink", help="生成最小化计划（须先确认原失败可复现）")
    p_shrink.add_argument("--events", required=True, help="对抗事件 JSONL（样本绑定）")
    p_shrink.add_argument("--finding", required=True, help="候选 ID，如 FIND-1")
    p_shrink.add_argument("--repro-status", dest="repro_status", required=True,
                          choices=list(REPRO_STATES),
                          help="原失败复现状态（复跑产出的三态之一）")
    p_shrink.add_argument("--repro-ref", dest="repro_ref", required=True,
                          help="复现证据引用（复跑 attempt/事件 ID）")
    p_shrink.add_argument("--conditions", required=True,
                          help="复现条件 JSON（[{id, kind, desc, required?}]）")
    p_shrink.add_argument("--max-removals", dest="max_removals", type=int,
                          default=DEFAULT_MAX_REMOVALS)
    p_shrink.add_argument("--seed",
                          help="验证复跑固定种子（留痕进计划；缺省＝未固定，"
                               "计划声明不得执行缩减验证）")
    p_shrink.add_argument("--out", help="计划 JSON 输出路径")
    args = parser.parse_args(argv)

    try:
        events = _FS.load_jsonl(args.events) if args.events else []
        if args.command == "replay":
            reviews = _FS.load_jsonl(args.reviews) if args.reviews else []
            plans, summary = replay_plans(events, reviews,
                                          max_reruns=args.max_reruns,
                                          max_plans=args.max_plans)
            if args.out:
                with Path(args.out).open("a", encoding="utf-8", newline="\n") as stream:
                    for plan in plans:
                        stream.write(json.dumps(plan, ensure_ascii=False) + "\n")
                summary["out"] = args.out
            summary["product_violations"] = len(_scan(plans))
            print(json.dumps(summary, ensure_ascii=False))
            return 2 if summary["product_violations"] else 0
        conditions = json.loads(Path(args.conditions).read_text(encoding="utf-8-sig"))
        plan, reason = shrink_plan(events, args.finding, args.repro_status,
                                   args.repro_ref, conditions,
                                   max_removals=args.max_removals,
                                   seed=args.seed)
        if plan is None:
            print(json.dumps({"plan": None, "refused_reason": reason},
                             ensure_ascii=False))
            return 0
        if args.out:
            Path(args.out).write_text(json.dumps(plan, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
        print(json.dumps({"plan": plan, "product_violations": len(_scan([plan]))},
                         ensure_ascii=False))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


def _scan(records):
    """计划自检：不得含判定字段（与 loop 产物同口径，借用 iteration_delta 扫描器）。"""
    import iteration_delta as _DELTA
    return _DELTA.scan_loop_products(records)


if __name__ == "__main__":
    raise SystemExit(main())
