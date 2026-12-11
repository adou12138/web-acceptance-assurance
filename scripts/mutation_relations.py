#!/usr/bin/env python3
"""变形关系编译＋关键路径标记（借鉴清单 G3 第一批 / AMoRE，只读派生）。

方案要求"四族变形关系编译＋成对执行＋确定性引擎裁决＋非法输入双向规则"。
落点经 J1 裁定走 B：本模块独立存在，消费 cases JSON（与可选 oracle_cross /
state / plan 既有产物），**不触碰 oracle_cross 本体**（其不变字段清单见执行定稿 1.2）。

四族口径（方案只写"四族"未逐族列名，本实现按可机械编译的四类落地并在此登记；
换族定义须改本段并留痕，不得默默改语义）：

  F1 equivalence  等价改写：字段等价变换（首尾空白/大小写/全角半角）后期望不变
  F2 monotonicity 单调/边界：输入量级变化期望单调；越界应被契约拒绝
  F3 idempotence  幂等重复：同一动作重复执行，终态与首次一致
  F4 inverse      逆操作/回滚：拒绝路径不得产生副作用（状态保持原值）

纪律：
- 只编译**候选关系**，不判定、不压档、不写 verdict/severity——是否成立交成对执行与裁决；
- 不新增事实源：全部由 requirement/AC/TC 的既有字段派生，读不到就进 `missing`，不猜；
- 编不出机械可判关系时标 `needs_manual_input` 并写明缺哪个字段——
  **不得**用"没编出来"当作"没有变形风险"；
- 关键路径标记只用既有登记字段（需求/AC/TC 文本 + 可选 must_visit / SURF plan），
  做不到的规则进 `unverified_rules` 披露，不得静默当作"非关键路径"。

用法：
    python scripts/mutation_relations.py --cases cases-*.json [--out mutation-relations.json]
    python scripts/mutation_relations.py --cases cases-*.json \
        --state exploration-state.json --plan adversarial-plan.json

退出码：0=正常（缺输入只披露）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "mutation_relations/1.0"

FAMILIES = {
    "equivalence": "等价改写",
    "monotonicity": "单调/边界",
    "idempotence": "幂等重复",
    "inverse": "逆操作/回滚",
}

# 非法输入双向规则（与 observation_to_lead 同口径）
INVALID_INPUT_RULE = ("被契约拒绝(4xx)→不计问题（滤噪）；"
                      "被契约接受(2xx/3xx)→必报（契约违反是高价值信号）")

# 关键路径自动标记规则（方案阶段 1 §八）：只匹配既有文本字段
CRITICAL_RULES = {
    "funds": ("资金", ("支付", "余额", "退款", "额度", "金额", "结算", "扣款", "提现")),
    "auth": ("鉴权", ("登录", "鉴权", "权限", "越权", "角色", "认证", "会话")),
    "core_data_flow": ("核心数据流转", ("创建", "保存", "删除", "读回", "持久化", "提交")),
}
HOLD_PATTERN = ("原", "不变", "保持", "不生效", "不被修改")


def _load(path, label):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{label} 不存在: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} 解析失败 {p}: {exc}") from exc


def _rows(value):
    return [row for row in (value or []) if isinstance(row, dict)]


def _id_list(value):
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value
            if isinstance(item, str) and str(item).strip()]


def _first_assertion(tc):
    for assertion in _rows(tc.get("assertions")):
        if str(assertion.get("expect") or "").strip():
            return assertion
    return None


def _data_items(tc):
    data = tc.get("data")
    if not isinstance(data, dict):
        return []
    return [(str(k), v) for k, v in data.items() if v not in (None, "")]


def _ac_text(ac):
    elements = ac.get("elements") if isinstance(ac.get("elements"), dict) else {}
    return " ".join(str(part) for part in (
        ac.get("description"), ac.get("oracle"),
        elements.get("scene"), elements.get("object"),
        elements.get("condition"), elements.get("focus"),
    ) if part)


def _tc_text(tc):
    steps = " ".join(str(s.get("action") or "") + " " + str(s.get("expected") or "")
                     for s in _rows(tc.get("steps")))
    return " ".join(str(part) for part in (
        tc.get("title"), steps, " ".join(_id_list(tc.get("preconditions")))) if part)


def _compile_family(family, ac, tcs, requirement):
    """按族编译候选关系；返回 dict（含 status/missing），不判定成立与否。"""
    base = {
        "family": family,
        "family_label": FAMILIES[family],
        "acceptance_id": ac.get("id"),
        "requirement_id": ac.get("requirement_id") or requirement.get("id"),
        "oracle": ac.get("oracle") or "",
        "tc_ids": [tc.get("id") for tc in tcs if tc.get("id")],
    }
    if family == "equivalence":
        for tc in tcs:
            assertion = _first_assertion(tc)
            values = [(k, v) for k, v in _data_items(tc) if isinstance(v, str)]
            if assertion and values:
                field, original = values[0]
                base.update({
                    "status": "compiled",
                    "transform": {"operator": "equivalent_rewrite",
                                  "operators": ["trim_whitespace", "case_swap"],
                                  "field": field, "original": original},
                    "expected_relation": (
                        f"对 {field} 做等价改写后，{assertion.get('check')} 仍应为"
                        f"「{assertion.get('expect')}」"),
                    "basis": f"TC {tc.get('id')} 的 data.{field} 与 assertions[].expect",
                })
                return base
        base.update({"status": "needs_manual_input",
                     "missing": ["testcase.data 中的非空字符串字段",
                                 "testcase.assertions[].expect"],
                     "expected_relation": "期望：等价改写输入后判据结果不变"})
        return base
    if family == "monotonicity":
        for tc in tcs:
            assertion = _first_assertion(tc)
            numerics = [(k, v) for k, v in _data_items(tc)
                        if isinstance(v, (int, float)) and not isinstance(v, bool)]
            expect_text = str((assertion or {}).get("expect") or "")
            if numerics or any(ch.isdigit() for ch in expect_text):
                field = numerics[0][0] if numerics else "（阈值字段待定）"
                base.update({
                    "status": "compiled",
                    "transform": {"operator": "boundary_step", "field": field, "step": 1},
                    "expected_relation": (
                        f"对 {field} 取边界±1：越界应被契约拒绝；"
                        "若越界仍被接受则契约违反，必报"),
                    "invalid_input_rule": INVALID_INPUT_RULE,
                    "basis": f"TC {tc.get('id')} 的数值输入或可量化预期阈值",
                })
                return base
        base.update({"status": "needs_manual_input",
                     "missing": ["testcase.data 中的数值字段或 assertions[].expect 的量化阈值"],
                     "expected_relation": "期望：输入量级单调变化时判据单调；越界被拒绝"})
        return base
    if family == "idempotence":
        for tc in tcs:
            steps = _rows(tc.get("steps"))
            if steps:
                base.update({
                    "status": "compiled",
                    "transform": {"operator": "repeat_action", "times": 2},
                    "expected_relation": "同一动作重复执行后，终态与首次执行后一致（幂等）",
                    "basis": f"TC {tc.get('id')} 的 steps（{len(steps)} 步可重放）",
                })
                return base
        base.update({"status": "needs_manual_input",
                     "missing": ["testcase.steps（可重放动作序列）"],
                     "expected_relation": "期望：重复执行不产生额外副作用"})
        return base
    # inverse：拒绝路径不得产生副作用
    holders = []
    for tc in tcs:
        for assertion in _rows(tc.get("assertions")):
            expect = str(assertion.get("expect") or "")
            if any(token in expect for token in HOLD_PATTERN):
                holders.append((tc.get("id"), expect))
                break
    if holders:
        base.update({
            "status": "compiled",
            "transform": {"operator": "reject_no_side_effect"},
            "expected_relation": (
                f"拒绝路径执行后状态应保持原值（{holders[0][0]} 期望「{holders[0][1]}」）："
                "无副作用，与变换前状态等价"),
            "basis": "TC 断言中含「原/不变/保持」类终态期望",
        })
        return base
    base.update({"status": "needs_manual_input",
                 "missing": ["testcase.assertions[].expect 中声明「拒绝后状态不变」的断言"],
                 "expected_relation": "期望：逆操作或拒绝路径后回到变换前状态"})
    return base


def _critical_flags(cases, state, plan):
    """关键路径标记：只用既有登记字段；缺输入的规则进 unverified_rules。"""
    unverified = []
    must_visit = set()
    if state:
        must_visit = {str(i).strip() for i in _id_list(state.get("must_visit"))}
    else:
        unverified.append("must_visit（未提供 exploration-state.json）")
    high_risk = set()
    if plan:
        for scenario in _rows((plan.get("adversarial") or plan).get("scenarios")):
            if str(scenario.get("risk") or "").lower() == "high":
                for surface in _id_list(scenario.get("surface_ids")) or _id_list(
                        scenario.get("surfaces")):
                    high_risk.add(surface)
    else:
        unverified.append("SURF 高风险面（未提供 adversarial-plan.json）")
    requirements = {str(r.get("id")): r for r in _rows(cases.get("requirements")) if r.get("id")}
    items = []
    for ac in _rows(cases.get("acceptance")):
        ac_id = ac.get("id")
        requirement = requirements.get(str(ac.get("requirement_id") or ""), {})
        tcs = [tc for tc in _rows(cases.get("testcases"))
               if ac_id in _id_list(tc.get("acceptance_ids"))]
        text = " ".join(filter(None, [
            str(requirement.get("name") or ""), str(requirement.get("description") or ""),
            _ac_text(ac), " ".join(_tc_text(tc) for tc in tcs)]))
        marked = [key for key, (_, words) in CRITICAL_RULES.items()
                  if any(word in text for word in words)]
        if ac_id in must_visit:
            marked.append("must_visit")
        surface_ids = set()
        for tc in tcs:
            surface_ids.update(_id_list(tc.get("surface_ids")))
        if surface_ids & high_risk:
            marked.append("surf_high_risk")
        items.append({
            "scope": ac_id,
            "requirement_id": ac.get("requirement_id"),
            "critical": bool(marked),
            "marked_by": marked,
            "tc_ids": [tc.get("id") for tc in tcs if tc.get("id")],
        })
    return items, unverified


def build(cases, state=None, plan=None):
    requirements = {str(r.get("id")): r for r in _rows(cases.get("requirements")) if r.get("id")}
    testcases = _rows(cases.get("testcases"))
    relations = []
    for ac in _rows(cases.get("acceptance")):
        ac_id = ac.get("id")
        tcs = [tc for tc in testcases if ac_id in _id_list(tc.get("acceptance_ids"))]
        requirement = requirements.get(str(ac.get("requirement_id") or ""), {})
        for family in FAMILIES:
            record = _compile_family(family, ac, tcs, requirement)
            record["mr_id"] = f"MR-{ac_id}-{family[:4].upper()}"
            relations.append(record)
    compiled = sum(1 for r in relations if r["status"] == "compiled")
    by_family = {fam: {"compiled": sum(1 for r in relations
                                       if r["family"] == fam and r["status"] == "compiled"),
                       "total": sum(1 for r in relations if r["family"] == fam)}
                 for fam in FAMILIES}
    critical_items, unverified_rules = _critical_flags(cases, state, plan)
    critical = [item for item in critical_items if item["critical"]]
    disclosure = []
    if not relations:
        disclosure.append("cases 中无 acceptance：未编译出任何变形关系（不得据此认为无变形风险）")
    manual = [r["mr_id"] for r in relations if r["status"] == "needs_manual_input"]
    if manual:
        disclosure.append(
            f"{len(manual)} 条族关系需人工补输入后才可编译："
            "未编译不等于无风险，须登记 blind_spot 或补数据")
    if unverified_rules:
        disclosure.append("关键路径规则未执行：" + "、".join(unverified_rules)
                          + "（不得据此判为非关键路径）")
    if critical:
        missing_rel = [item["scope"] for item in critical
                       if not any(r["acceptance_id"] == item["scope"]
                                  and r["status"] == "compiled" for r in relations)]
        if missing_rel:
            disclosure.append(
                f"关键路径 {len(missing_rel)} 个 AC 尚无 compiled 变形关系："
                + "、".join(missing_rel) + "（5.2 条件 2 要求关键路径 100% 变形复核）")
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "counts": {
            "acceptance": len(_rows(cases.get("acceptance"))),
            "relations": len(relations),
            "compiled": compiled,
            "needs_manual_input": len(relations) - compiled,
            "by_family": by_family,
            "critical_acceptance": len(critical),
        },
        "invalid_input_rule": INVALID_INPUT_RULE,
        "relations": relations,
        "critical_path": {
            "items": critical_items,
            "critical_count": len(critical),
            "unverified_rules": unverified_rules,
        },
        "disclosure": disclosure,
        "note": ("变形关系为**候选**，成对执行后交裁决；本工具不判定、不压档、不写 "
                 "verdict。needs_manual_input 表示缺输入而非无风险；"
                 "关键路径标记供 5.2 条件 2 的 100% 变形复核使用"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="变形关系编译＋关键路径标记（只读派生）")
    ap.add_argument("--cases", required=True, help="cases-*.json（设计唯一事实源）")
    ap.add_argument("--state", help="可选：exploration-state.json（must_visit 标记）")
    ap.add_argument("--plan", help="可选：adversarial-plan.json（SURF 高风险标记）")
    ap.add_argument("--out", help="输出 mutation-relations.json 路径（缺省只打印摘要）")
    args = ap.parse_args(argv)

    try:
        cases = _load(args.cases, "cases")
        state = _load(args.state, "state") if args.state else None
        plan = _load(args.plan, "plan") if args.plan else None
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    view = build(cases, state, plan)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    fam = "、".join(f"{FAMILIES[k]}{v['compiled']}/{v['total']}"
                   for k, v in c["by_family"].items())
    print(f"变形关系：AC {c['acceptance']} · 关系 {c['relations']} · compiled {c['compiled']}"
          f" · 待补输入 {c['needs_manual_input']} ｜ {fam}")
    print(f"关键路径：{c['critical_acceptance']} 个 AC 命中自动标记；"
          f"未执行规则 {len(view['critical_path']['unverified_rules'])} 项")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
