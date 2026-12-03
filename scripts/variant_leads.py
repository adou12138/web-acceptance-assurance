#!/usr/bin/env python3
"""variant_leads.py — 执行反馈 → 新输入变体候选（第二阶段：有界探索的生成端）。

从执行台账（events.jsonl）的 FINISH 记录机械派生**输入变体候选**：同签名
（case×surf×adv）下换邻近输入重打是否仍得到同样台账结果，是可证伪的探索动作。
候选只产记录，不执行、不入队、不判定——裁决确认后才经人工进入 exploration
清单或 plan 义务，成为下一轮真正的新签名执行。

边界（红线，逐条对应）：
- 增量键不变：变体候选不是执行；实际重打同签名仍按重放处理（iteration_delta
  只做 input_variant_retries 披露），不靠刷输入维持增量；
- 不新增停机条件：本脚本产物不进 evaluate_stop，不影响任何门禁；
- 有界：每签名候选数（--max-per-signature）、每轮候选总数（--max-leads）、
  每候选变体数（--variants-per-lead）三重上限，超出截断并披露 truncated；
- 无判定字段：候选顶层与嵌套层不含 verdict/status/result/outcome 等
  （过 iteration_delta.scan_loop_products 与 phase_gate 采集口径）；
- 历史去重：proposed_inputs 规范哈希与该签名全部历史取值比对，打过的不再生成；
- 库外照常：变体从台账实际执行派生，不查探针登记表——登记表不是探索白名单；
- 计划外面留痕：surf 不在 plan surfaces 时照常生成但标 unregistered_surface，
  不静默、不入队。

变体规则（机械，可复核）：
- 数值：+1（递进）/ -1（回退）；字段名含量纲提示（cents/amount/count/…）且
  值 > 0 时加取负（下界）；
- 字符串：长度 +1（递进）/ 长度 -1 或空串（回退）；
- bool/None/列表/字典：跳过（记 skipped_fields，不静默）。

用法：
    python scripts/variant_leads.py --events <workspace>/events.jsonl \
        [--plan adversarial-plan.json] [--out variant-leads.jsonl] \
        [--iteration-id ITER-002] [--max-leads 10] [--max-per-signature 4] \
        [--variants-per-lead 3]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import iteration_delta as _DELTA  # noqa: E402
from exploration_runner import verify_event_chain  # noqa: E402  # 循环导入安全：
# exploration_runner 对本脚本只在 loop_main 内延迟导入。

DEFAULT_MAX_LEADS = 10
DEFAULT_MAX_PER_SIGNATURE = 4
DEFAULT_VARIANTS_PER_LEAD = 3
# 字段名含这些量纲提示且值为正数时，追加取负变体（下界方向）。
NUMERIC_HINTS = ("cents", "amount", "count", "qty", "quota", "delta",
                 "price", "balance", "size", "limit")
LEAD_KIND = "input_variant_lead"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def variants_for(field, value, cap=DEFAULT_VARIANTS_PER_LEAD):
    """单字段机械变体：返回 [(transform, new_value), ...]，最多 cap 个，去重。"""
    out = []
    if isinstance(value, bool) or value is None:
        return out
    if isinstance(value, (int, float)):
        out.append(("increment", value + 1))
        out.append(("decrement", value - 1))
        if value > 0 and any(hint in str(field).lower() for hint in NUMERIC_HINTS):
            out.append(("negate", -value))
    elif isinstance(value, str) and value:
        out.append(("extend", value + value[0]))
        out.append(("trim", value[:-1] if len(value) > 1 else ""))
        if out[-1][1] != "":
            out.append(("empty", ""))
    seen = set()
    deduped = []
    for transform, new_value in out:
        key = json.dumps(new_value, ensure_ascii=False, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        deduped.append((transform, new_value))
        if len(deduped) >= cap:
            break
    return deduped


def _raw_inputs(events):
    """FINISH 事件的原始 actual_inputs（attempts() 只带哈希不带值）。"""
    raw = {}
    for event in events or []:
        if isinstance(event, dict) and event.get("kind") == "FINISH" and event.get("attempt_id"):
            inputs = event.get("actual_inputs")
            if isinstance(inputs, list) and inputs:
                raw[event["attempt_id"]] = inputs
    return raw


def generate(events, plan_surfaces=None, plan_adv_ids=None, max_leads=DEFAULT_MAX_LEADS,
             max_per_signature=DEFAULT_MAX_PER_SIGNATURE,
             variants_per_lead=DEFAULT_VARIANTS_PER_LEAD, iteration_id=None):
    """从执行反馈生成变体候选。返回 (leads, summary)；不改输入。

    有界性：max_leads（全局）> max_per_signature（每签名）> variants_per_lead
    （每候选变体数）三重截断；truncated/per_signature_capped 显式披露。
    """
    records = _DELTA.attempts(events)
    raw = _raw_inputs(events)
    # 签名 → 历史输入哈希集：打过的输入组合不再生成（避免原地打转）。
    history = {}
    for record in records.values():
        if record["input_digest"]:
            history.setdefault(_DELTA.signature(record), set()).add(record["input_digest"])
    # 源候选排序：FAIL 优先（复测未过的面最有探索价值），同状态按 seq。
    sources = [r for r in records.values()
               if r["status"] in _DELTA.EXECUTED_STATUSES and r["attempt_id"] in raw]
    sources.sort(key=lambda r: (0 if r["status"] == "FAIL" else 1, r["seq"] or 0))
    # 无 actual_inputs 的 FAIL 无法派生变体，必须显式披露——静默跳过等于假装
    # 这个失败面没有探索空间。
    fail_without_inputs = sum(
        1 for r in records.values()
        if r["status"] == "FAIL" and r["attempt_id"] not in raw)

    leads, generated_digests = [], set()
    per_signature_count = {}
    skipped_duplicates = skipped_fields = 0
    truncated = per_signature_capped = unregistered_surface = unknown_adv = 0
    pass_source_leads = 0
    allowed_surfaces = ({str(s) for s in plan_surfaces}
                        if plan_surfaces is not None else None)
    allowed_advs = ({str(a) for a in plan_adv_ids}
                    if plan_adv_ids is not None else None)

    for record in sources:
        if len(leads) >= max_leads:
            truncated = True
            break
        token = _DELTA.signature(record)
        if per_signature_count.get(token, 0) >= max_per_signature:
            per_signature_capped += 1
            continue
        variants = []
        for item in raw[record["attempt_id"]]:
            field = str(item.get("field") or "")
            value = item.get("value")
            options = variants_for(field, value, cap=variants_per_lead)
            if not options:
                skipped_fields += 1
                continue
            for transform, new_value in options:
                if len(variants) >= variants_per_lead:
                    break
                proposed = [dict(other) for other in raw[record["attempt_id"]]]
                for probe in proposed:
                    if str(probe.get("field") or "") == field:
                        probe["value"] = new_value
                digest = _DELTA.input_digest(proposed)
                if digest and (digest in history.get(token, set())
                               or digest in generated_digests):
                    skipped_duplicates += 1
                    continue
                generated_digests.add(digest)
                variants.append({"field": field, "transform": transform,
                                 "value": new_value, "proposed_inputs": proposed})
        if not variants:
            continue
        in_plan = (allowed_surfaces is None
                   or (record.get("surf_id") and str(record["surf_id"]) in allowed_surfaces))
        adv_known = (allowed_advs is None
                     or (record.get("adv_id") and str(record["adv_id"]) in allowed_advs))
        if not in_plan:
            unregistered_surface += 1
        if not adv_known:
            unknown_adv += 1
        leads.append({
            "id": f"VAR-{len(leads) + 1:04d}",
            "kind": LEAD_KIND,
            "iteration_id": iteration_id,
            "source_attempt_id": record["attempt_id"],
            "source_seq": record["seq"],
            "case_id": record.get("case_id"),
            "surf_id": record.get("surf_id"),
            "adv_id": record.get("adv_id"),
            "method": record.get("method"),
            "intended_action": record.get("intended_action"),
            "base_inputs": raw[record["attempt_id"]],
            "variants": variants,
            "unregistered_surface": not in_plan,
            "unknown_adv": not adv_known,
            "basis": "执行反馈：同签名（case×surf×adv）下换邻近输入重打是可证伪探索；"
                     "候选仅供裁决确认，不入队不执行，确认后经人工进入清单或义务",
            "falsify_action": "以 proposed_inputs 重打同面同义务：台账结果与源 attempt "
                              "记录一致则假设保持，不同则原判据需复核",
            "generated_at": _now(),
        })
        per_signature_count[token] = per_signature_count.get(token, 0) + 1
        if record["status"] == "PASS":
            # PASS 源候选单独披露：假设已 held 的面，裁决可据此停止入队其递进变体，
            # 避免变体链每轮 +1 持续消耗预算。
            pass_source_leads += 1

    summary = {
        "generated": len(leads),
        "truncated": truncated,
        "per_signature_capped": per_signature_capped,
        "skipped_duplicates": skipped_duplicates,
        "skipped_fields": skipped_fields,
        # FAIL 源缺 actual_inputs：无法派生变体，显式披露而非静默。
        "fail_without_inputs": fail_without_inputs,
        "pass_source_leads": pass_source_leads,
        "unregistered_surface": unregistered_surface,
        "unknown_adv": unknown_adv,
        "max_leads": max_leads,
        "max_per_signature": max_per_signature,
    }
    return leads, summary


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="执行反馈→输入变体候选（有界、无判定字段；裁决确认后才可入队）")
    parser.add_argument("--events", required=True, help="执行台账 events.jsonl")
    parser.add_argument("--plan", help="adversarial-plan.json（surfaces/obligations 用于留痕披露）")
    parser.add_argument("--out", help="候选 JSONL 输出路径（缺省只打印摘要）")
    parser.add_argument("--iteration-id", dest="iteration_id", help="关联轮次（如 ITER-002）")
    parser.add_argument("--max-leads", dest="max_leads", type=int, default=DEFAULT_MAX_LEADS)
    parser.add_argument("--max-per-signature", dest="max_per_signature", type=int,
                        default=DEFAULT_MAX_PER_SIGNATURE)
    parser.add_argument("--variants-per-lead", dest="variants_per_lead", type=int,
                        default=DEFAULT_VARIANTS_PER_LEAD)
    args = parser.parse_args(argv)
    if min(args.max_leads, args.max_per_signature, args.variants_per_lead) < 1:
        print(json.dumps({"error": "三个上限参数都必须 >= 1"}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    try:
        events = [json.loads(line) for line in
                  Path(args.events).read_text(encoding="utf-8-sig").splitlines()
                  if line.strip()]
        ok, reason = verify_event_chain(events)
        if not ok:
            print(json.dumps({"error": reason}, ensure_ascii=False), file=sys.stderr)
            return 2
        plan = None
        if args.plan:
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
        surfaces = _DELTA.plan_surface_ids(plan) if plan is not None else None
        advs = _DELTA.plan_adv_ids(plan) if plan is not None else None
        leads, summary = generate(events, surfaces, advs,
                                  max_leads=args.max_leads,
                                  max_per_signature=args.max_per_signature,
                                  variants_per_lead=args.variants_per_lead,
                                  iteration_id=args.iteration_id)
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    if args.out:
        with Path(args.out).open("a", encoding="utf-8", newline="\n") as stream:
            for lead in leads:
                stream.write(json.dumps(lead, ensure_ascii=False) + "\n")
        summary["out"] = args.out
    # 产物自检：候选不得含判定字段（与 loop 的 scan_loop_products 同口径）。
    violations = _DELTA.scan_loop_products(leads)
    summary["product_violations"] = len(violations)
    print(json.dumps(summary, ensure_ascii=False))
    return 2 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
