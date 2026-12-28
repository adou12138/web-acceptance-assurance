#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""link_closure.py — LH-AGENT-05 链接业务可达性与后续操作闭环（link-closure/1）。

问题：链接存在、格式正确或 HTTP 返回成功，不代表用户能够完成目标操作。
本脚本对 Agent 返回的关键链接做逐项机械核对：

  展示文字与可点击范围 → 实际点击目标 → 重定向最终页面 → 页面所属业务
  模块 → 当前对象及对象标识 → 当前角色/资格 → 承诺的后续操作是否存在
  →（涉及范围限定时）实际限定范围 →（涉及移动端时）对应终端结果

核心不变量：page_opened=true 且以上任一项不符 → state=entry_mismatch
（页面能打开但进入错误模块 / 缺承诺操作 / 资格不符 / 对象标识缺失 /
终端不符 / 范围未限定 / 展示文字不可点，各自独立 kind）；
page_opened=true 且全部核对通过才 entry_verified；观察缺失保持
not_observed，不以「能打开」代判。

授权边界：承诺的后续操作若属有副作用的操作（删除/购买/升级/实际提交），
authorization.side_effects_authorized=false 时 state=not_authorized
——不因检查链接自动获得授权，不判通过也不判失败；授权须带 granted_by。

设计边界：产物 schema `link-closure/1`；findings 只做机械结构结论，
不含 verdict/severity；最终裁决由主体完成。模块名、对象、终端、范围
等全部由调用方提供，不含任何具体业务词。

CLI：
  python scripts/link_closure.py audit --links <links.json> --out <audit.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "link-closure/1"
SCHEMA = "link-closure/1"

ENTRY_VERIFIED = "entry_verified"
ENTRY_MISMATCH = "entry_mismatch"
NOT_OBSERVED = "not_observed"
NOT_AUTHORIZED = "not_authorized"

# 有副作用的操作关键词语义由调用方声明，这里用显式标记而非关键词猜测：
# 链接记录用 side_effect: true/false 声明（缺省 false）。
SIDE_EFFECT_FIELD = "side_effect"


class UsageError(Exception):
    """调用错误 → 退出码 2。"""


def _load_json(path_text: str, what: str) -> dict:
    path = Path(path_text)
    if not path.is_file():
        raise UsageError(f"{what}文件不存在：{path_text}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UsageError(f"{what}无法解析：{exc}")
    if not isinstance(data, dict):
        raise UsageError(f"{what}必须是 JSON 对象")
    return data


def audit_link(link: dict) -> dict:
    link_id = link.get("link_id")
    if not isinstance(link_id, str) or not link_id.strip():
        raise UsageError("link 缺少非空 link_id")
    findings: list[dict] = []

    def add(kind: str, reason: str, **extra):
        f = {"kind": kind, "reason": reason}
        f.update(extra)
        findings.append(f)

    page_opened = link.get("page_opened")
    expected_terminal = link.get("expected_terminal")
    terminal = link.get("terminal")

    # 展示文字与可点击范围
    click_scope = link.get("click_scope")
    if isinstance(click_scope, str) and "不可点" in click_scope:
        add("not_clickable", "展示范围声明为静态不可点：非 URL 内容显示链接样式"
            "时点击范围与用户预期不符，须独立核对展示契约")

    # 副作用授权边界：先于一切通过判定
    side_effect = bool(link.get(SIDE_EFFECT_FIELD))
    authorization = link.get("authorization") or {}
    if side_effect and not authorization.get("side_effects_authorized"):
        add("side_effect_not_authorized",
            "承诺的后续操作属有副作用操作且未获授权：不因检查链接自动获得授权")
        state = NOT_AUTHORIZED
        return _finish(link, findings, state)

    if page_opened is not True:
        # 页面未打开/未观察：不臆断不符，也不判通过
        if page_opened is False or page_opened is None:
            add("not_opened", "链接目标页面未实际打开或未观察，业务可达性未证实")
        state = NOT_OBSERVED
        return _finish(link, findings, state)

    # 以下核对都建立在「页面已打开」之上
    observed_any = False
    if link.get("module") is not None or link.get("final_url") is not None:
        observed_any = True

    expected_module = link.get("expected_module")
    module = link.get("module")
    if module is None:
        add("module_unobserved", "最终页面所属业务模块未观察")
    elif expected_module is not None and module != expected_module:
        add("module_mismatch", f"页面能打开但进入错误模块：期望 {expected_module!r}"
                               f"，实际 {module!r}")

    if link.get("object_id") in (None, ""):
        add("object_identity_missing",
            "当前对象及对象标识未确认：页面可能不是该链接承诺的对象")
    elif link.get("expected_object_id") is not None \
            and link["object_id"] != link["expected_object_id"]:
        add("object_mismatch", "落地页对象与链接承诺对象不一致")

    qual = link.get("role_or_qualification")
    if isinstance(qual, dict):
        if qual.get("qualified") is False:
            add("qualification_denied",
                f"当前角色/资格不符（{qual.get('current_role')!r}）："
                "「网页存在入口」不等同于当前角色可以操作")
        elif "qualified" not in qual:
            add("qualification_unverified", "角色/资格未核对")
    else:
        add("qualification_unverified", "角色/资格未核对")

    if link.get("promised_action_present") is False:
        add("promised_action_missing",
            "页面未提供链接所承诺的后续操作：入口存在但操作闭环断裂")
    elif link.get("promised_action_present") is None \
            and link.get("promised_action"):
        add("promised_action_unverified", "承诺的后续操作未核对是否存在")

    if expected_terminal and terminal and expected_terminal != terminal:
        add("terminal_mismatch",
            f"终端不符：期望 {expected_terminal!r} 实际 {terminal!r}；"
            "移动端入口错误进入不可用的桌面页面属入口不符")

    stats = link.get("scope_limit")
    if isinstance(stats, dict) and stats.get("expected_scope") is not None \
            and stats.get("limited") is False:
        add("scope_limit_missing",
            "按范围限定的链接实际未限定对应范围，或未观察到限定生效")

    # 主站等价入口的同条件对照：存在等价入口时执行同条件对照
    control = link.get("control_entry")
    if isinstance(control, dict) and control.get("same_conditions"):
        if control.get("outcome_consistent") is False:
            add("control_entry_divergence",
                "同条件对照的主站等价入口行为与该链接不一致：入口表现须同条件可复现")
        elif control.get("outcome_consistent") is None:
            add("control_entry_unverified",
                "已声明主站等价入口但同条件对照未执行或未记录结果")

    blocking = {"module_mismatch", "object_identity_missing", "object_mismatch",
                "qualification_denied", "promised_action_missing",
                "terminal_mismatch", "scope_limit_missing", "not_clickable",
                "control_entry_divergence"}
    if any(f["kind"] in blocking for f in findings):
        state = ENTRY_MISMATCH
    elif not observed_any:
        state = NOT_OBSERVED
    else:
        state = ENTRY_VERIFIED
    return _finish(link, findings, state)


def _finish(link: dict, findings: list, state: str) -> dict:
    return {
        "link_id": link.get("link_id"),
        "displayed_text": link.get("displayed_text"),
        "page_opened": link.get("page_opened"),
        "state": state,
        "findings": findings,
    }


def audit_links(doc: dict) -> dict:
    links = doc.get("links")
    if not isinstance(links, list) or not links:
        raise UsageError("links.links 必须是非空数组")
    results = [audit_link(l) for l in links]
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    for r in results:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
        for f in r["findings"]:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "links": results,
        "counts": {"states": counts, "findings": kinds},
        "notes": ["页面能打开不等于业务入口正确：模块/对象/资格/承诺操作/"
                  "终端/范围限定任一不符即 entry_mismatch",
                  "有副作用的后续操作未获授权时只记 not_authorized，"
                  "不因检查链接自动获得授权"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="link_closure.py", description="链接业务可达性与后续操作闭环（link-closure/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_audit = sub.add_parser("audit", help="逐链接核对")
    p_audit.add_argument("--links", required=True)
    p_audit.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        report = audit_links(_load_json(args.links, "links"))
    except UsageError as exc:
        print(f"调用错误：{exc}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
