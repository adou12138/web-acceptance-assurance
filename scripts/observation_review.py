#!/usr/bin/env python3
"""从实际观察出发的多来源对照检查（需求预期、参考功能、页面与页面、操作前后、保存与读取）。

只产出线索：有明确判据的差异标记为待复核候选；无依据只登记待确认，不编造缺陷。
不是缺陷判定器，也不替代人工/证据复核。
"""
from __future__ import annotations
import argparse
import difflib
import json
import sys
from pathlib import Path

SCHEMA = "observation-review/1"
TOOL_VERSION = "1.0"


def _similar(a, b):
    return difflib.SequenceMatcher(None, str(a), str(b)).ratio()


def review(observations, comparisons=None, evidence_index=None):
    """observations: [{"id","action","before","after","reread","page_a","page_b","saved","shown","actual","expected","target","reference"}]
    每条仅按显式字段做机械比对；缺少两侧数据时披露，不推断。"""
    rows, findings, pending, not_checked = [], [], [], []
    comparisons = comparisons or []
    for obs in observations or []:
        if not isinstance(obs, dict):
            continue
        oid = str(obs.get("id") or f"OBS-{len(rows) + 1}")
        rows.append(oid)
        pairs = [
            ("before_after", obs.get("before"), obs.get("after"), "操作前后应有明确变化"),
            ("saved_shown", obs.get("saved"), obs.get("shown"), "保存内容与页面显示应一致"),
            ("reread", obs.get("saved"), obs.get("reread"), "保存后重新读取应一致"),
            ("page_consistency", obs.get("page_a"), obs.get("page_b"), "同一数据在不同页面应一致"),
            ("actual_expected", obs.get("actual"), obs.get("expected"), "实际与明确需求预期一致"),
        ]
        for kind, left, right, rule in pairs:
            if left is None or right is None:
                continue
            different = type(left) is not type(right) or left != right
            if kind == 'before_after':
                expected = obs.get('expect_change')
                if type(expected) is not bool:
                    not_checked.append({'observation_id': oid, 'reason': '未声明是否应改变'})
                    continue
                rule = '应改变' if expected else '不应改变'
                different = different != expected
            if different:
                # 文案相似度只作线索强度，不作为缺陷依据。
                strength = "high" if kind == "actual_expected" and str(obs.get("basis") or "").strip() else "advisory"
                findings.append({"id": f"OBR-{len(findings) + 1:02d}", "observation_id": oid, "kind": kind,
                                 "rule": rule, "left": left, "right": right, "strength": strength,
                                 "basis": obs.get("basis"), "action": obs.get("action"),
                                 "evidence": obs.get("evidence"), "verdict": "pending_review",
                                 "requires_human_adjudication": True})
        # 参考功能与当前功能文案不同：需求未明确要求一致时只登记待确认。
        ref = obs.get("reference")
        actual = obs.get("actual")
        if ref is not None and actual is not None and str(ref) != str(actual):
            pending.append({"observation_id": oid, "kind": "reference_copy_difference",
                                "reference": ref, "actual": actual,
                                "reason": "与参考功能文案不同；若需求未要求一致，仅登记待确认，不判缺陷"})
    for cmp in comparisons:
        if not isinstance(cmp, dict):
            continue
        kind = cmp.get("kind")
        left, right = cmp.get("left"), cmp.get("right")
        if left is None or right is None:
            not_checked.append({"comparison": kind, "reason": "缺少一侧事实，未检查"})
            continue
        if str(left) != str(right):
            has_rule = bool(str(cmp.get("basis") or "").strip())
            item = {"id": f"OBR-{len(findings) + 1:02d}", "kind": kind or "comparison",
                    "left": left, "right": right, "basis": cmp.get("basis"),
                    "evidence": cmp.get("evidence"), "verdict": "pending_review" if has_rule else "pending_confirmation",
                    "requires_human_adjudication": True}
            (findings if has_rule else pending).append(item)
    # 观察记录里已出现但没有任何验证结论的异常现象（不因所属用例阻塞而丢失）。
    for obs in observations or []:
        if isinstance(obs, dict) and obs.get("anomaly") and not any(f.get("observation_id") == obs.get("id") for f in findings):
            pending.append({"observation_id": obs.get("id"), "kind": "observed_anomaly_unverified",
                            "anomaly": obs.get("anomaly"), "reason": "已观察到异常但无验证结论，需复核"})
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "observations_checked": len(rows),
            "findings": findings, "pending_confirmation": pending, "not_checked": not_checked,
            "limits": "仅比较显式提供的观察字段；差异先形成待复核线索，不替代证据链与缺陷裁决。"}


def challenge_views(observations=None, existing_conclusions=None):
    """独立遗漏挑战：先看需求和观察，再对照已有结论，输出六个视角的问题清单。"""
    obs_text = "\n".join(json.dumps(o, ensure_ascii=False) for o in (observations or []) if isinstance(o, dict))
    concl = existing_conclusions if isinstance(existing_conclusions, list) else []
    evidence_ids = {o['id'] for o in observations or [] if isinstance(o, dict) and o.get('id') and o.get('evidence') and ('actual' in o or o.get('observation'))}
    covered = {c.get('view') for c in concl if isinstance(c, dict) and c.get('observation_id') in evidence_ids and str(c.get('reason') or '').strip()}
    questions = []
    views = {
        "需求提出者": "业务目的在现有观察中是否真的得到验证？",
        "初次使用者": "入口是否可见、流程能否独立走通？",
        "历史用户": "已有数据和旧操作习惯是否被破坏？",
        "关联业务使用者": "修改内容在其他关联入口是否正确？",
        "测试复核者": "哪些通过结论缺少实际观察证据？",
        "反方审查者": "若现有通过结论是错的，最可能错在哪里？",
    }
    for name, q in views.items():
        missing = [] if name in covered else [q]
        if not missing and not obs_text:
            missing = ["没有实际观察证据，不能给出该视角结论"]
        questions.append({"view": name, "question": q, "gap": bool(missing), "detail": missing})
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "views": questions,
            "gap_count": sum(1 for q in questions if q["gap"]),
            "note": "视角未覆盖是审查输入，需转成任务池任务，不直接判缺陷。"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="多来源业务对照与独立遗漏挑战（只读派生）")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("review")
    a.add_argument("--observations", required=True)
    a.add_argument("--comparisons")
    a.add_argument("--out")
    b = sub.add_parser("challenge")
    b.add_argument("--observations")
    b.add_argument("--conclusions")
    b.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        load = lambda p: json.loads(Path(p).read_text(encoding="utf-8-sig")) if p else None
        res = review(load(args.observations), load(args.comparisons)) if args.cmd == "review" else \
            challenge_views(load(args.observations), load(args.conclusions)) if args.cmd == "challenge" else None
        if res is None:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
