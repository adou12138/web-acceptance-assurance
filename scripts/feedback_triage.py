#!/usr/bin/env python3
"""真实遗漏反馈 → M01–M12 归因与能力改进建议（只登记、不把需求答案写进通用规则）。

输入 JSON：{"feedback":[{"id":"FB-01","case":"需求或样本编号","title":"遗漏现象",
 "primary_cause":"M03","secondary_causes":["M02"],"evidence":"证据路径或说明"}]}
未提供 primary_cause 时可给 hint（默认关键词映射只作建议，不自动定性）。
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

SCHEMA = "feedback-triage/1"
TOOL_VERSION = "1.0"
CAUSES = {
    "M01": "需求理解遗漏：原文有要求，没有提取",
    "M02": "业务知识遗漏：不知道相关业务关系",
    "M03": "影响范围遗漏：未想到受影响功能",
    "M04": "数据组合遗漏：数据和入口分别测了，但没有组合验证",
    "M05": "用例设计遗漏：知道场景，但缺少有效判据",
    "M06": "实际执行遗漏：已设计却没有完成",
    "M07": "探索遗漏：有机会进一步探索却没继续",
    "M08": "异常识别遗漏：已观察到差异却没有识别",
    "M09": "裁决遗漏：已发现异常但错误排除或未交付",
    "M10": "解阻遗漏：条件可恢复却没有继续",
    "M11": "客观不可见：版本、环境或条件不同，无法证明当时可发现",
    "M12": "需求待确认：没有充分判据确定是否为缺陷",
}
IMPROVEMENTS = {
    "M01": "反向拆解原文验收义务并增加正反例",
    "M02": "补充业务域知识并验证按需加载",
    "M03": "增加生命周期影响推导与回归候选",
    "M04": "增加数据×入口代表性组合任务",
    "M05": "补充可机检断言与独立判据",
    "M06": "检查执行调度与阻塞恢复",
    "M07": "检查候选回灌与探索停止条件",
    "M08": "增加多来源观察对照与异常敏感度规则",
    "M09": "检查证据等级与交付对账链路",
    "M10": "检查恢复条件验证与重新排队",
    "M11": "记录客观不可见条件，不冒充能力缺陷",
    "M12": "转需求确认，不冒充产品缺陷",
}


def triage(feedback):
    if isinstance(feedback, dict):
        rows = feedback.get("feedback")
    else:
        rows = feedback
    if not isinstance(rows, list):
        raise ValueError("反馈必须为数组或含 feedback 数组的对象")
    out = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"feedback[{i}] 必须为对象")
        fid = str(row.get("id") or f"FB-{i + 1:03d}")
        primary = row.get("primary_cause")
        hint = row.get("hint")
        if primary not in CAUSES:
            # 只给出建议主因，标明待确认，不自动替人定性。
            if hint not in CAUSES:
                raise ValueError(f"反馈 {fid} 的主因非法或缺失；可选 {sorted(CAUSES)}")
            primary = hint
            confirmed = False
        else:
            confirmed = True
        secondary = row.get("secondary_causes") or []
        if not isinstance(secondary, list) or any(c not in CAUSES for c in secondary):
            raise ValueError(f"反馈 {fid} 的次要原因非法")
        out.append({"id": fid, "sample": row.get("sample") or row.get("case"), "title": row.get("title"),
                    "primary_cause": primary, "primary_cause_name": CAUSES[primary],
                    "cause_confirmed": confirmed, "secondary_causes": secondary,
                    "evidence": row.get("evidence"), "capability_change": IMPROVEMENTS[primary],
                    "generality_note": "沉淀为通用能力改进；不得把单个需求编号或缺陷答案写成通用规则"})
    counts = {c: sum(1 for r in out if r["primary_cause"] == c) for c in CAUSES}
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "feedback": out,
            "primary_counts": counts, "total": len(out),
            "unconfirmed": sum(1 for r in out if not r["cause_confirmed"]),
            "limits": "归因分类需要人工确认；未确认项不得据此直接改能力或宣称检出提升。"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="真实遗漏反馈归因（M01–M12，只登记不判定）")
    ap.add_argument("--feedback", required=True, help="反馈 JSON 文件")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        data = json.loads(Path(args.feedback).read_text(encoding="utf-8-sig"))
        res = triage(data)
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
