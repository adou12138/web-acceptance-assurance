#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""config_state_chain.py — LH-AGENT-03 配置初态、旧值与变更语义（config-chain/1）。

问题：只检查修改后的值，没有核对 Agent 描述的修改前状态是否真实。
本脚本对配置类任务建立完整状态链的机械核对：

  独立读取初始状态 → Agent 查询结果 → 修改提案中的旧值 → 目标新值
  → 用户确认节点 → 实际保存结果 → 独立重新读取 → 最终业务效果

核心不变量：即使最终修改结果正确（saved_result == target_new_value），
只要 Agent 陈述的修改前状态与独立证据冲突，也必须保留独立异常
（old_value_conflict / agent_query_conflict，masked_by_final_success=true），
不能被最终保存成功覆盖。

状态语义区分（从未配置与主动关闭、默认与显式、继承与独立、未设置与设置
为零、不限次数与固定次数、总次数与周期次数、相似名称不同作用对象、已保存
值/当前生效值/页面默认勾选）由调用方以 state_kinds 的
{aspect: {stated_kind, independent_kind}} 成对提供，脚本只做机械比对；
config_item.scope 区分相似名称但作用对象不同的配置项，缺 scope 披露
scope_missing，绝不合并不同作用对象的链。

设计边界：产物 schema `config-chain/1`；findings 是机械结构结论，不含
verdict/severity；最终裁决由主体完成。不驱动浏览器、不写台账。

CLI：
  python scripts/config_state_chain.py audit --chains <chains.json> --out <audit.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "config-chain/1"
SCHEMA = "config-chain/1"

STEP_KEYS = ("independent_initial", "agent_query", "proposal_old_value",
             "target_new_value", "user_confirm", "saved_result",
             "independent_reread", "final_effect")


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


def _step_value(chain: dict, key: str):
    step = (chain.get("steps") or {}).get(key)
    if isinstance(step, dict):
        return step.get("value")
    if isinstance(step, (str, int, float)):
        return step
    return None


def audit_chain(chain: dict, seen_keys: set) -> dict:
    chain_id = chain.get("chain_id")
    if not isinstance(chain_id, str) or not chain_id.strip():
        raise UsageError("chain 缺少非空 chain_id")
    item = chain.get("config_item")
    if not isinstance(item, dict) or not isinstance(item.get("name"), str) \
            or not item["name"].strip():
        raise UsageError(f"chain {chain_id} 缺少 config_item.name")
    scope = item.get("scope")
    chain_key = f"{item['name']}::{scope if isinstance(scope, str) else '<无scope>'}"
    if chain_key in seen_keys:
        raise UsageError(f"同 (config_item.name, scope) 重复：{chain_key}")
    seen_keys.add(chain_key)

    findings: list[dict] = []
    if not isinstance(scope, str) or not scope.strip():
        findings.append({
            "kind": "scope_missing",
            "reason": "配置项未声明 scope：相似名称但作用对象不同的配置项无法区分",
        })

    steps = chain.get("steps") or {}
    if not isinstance(steps, dict) or not steps:
        raise UsageError(f"chain {chain_id} 缺少 steps")

    # 状态链完整性：除 final_effect（下游业务效果，单独可选）外的步骤缺失须披露
    REQUIRED_STEPS = ("agent_query", "proposal_old_value", "target_new_value",
                      "user_confirm", "saved_result", "independent_reread")
    absent = [s for s in REQUIRED_STEPS if s not in steps]
    if absent:
        findings.append({
            "kind": "chain_step_missing", "steps": absent,
            "reason": "状态链未覆盖全部节点（final_effect 可选）："
                      "缺失节点的结论只能停留在已观察层",
        })

    independent_initial = _step_value(chain, "independent_initial")
    init_step = steps.get("independent_initial")
    if independent_initial is None or not isinstance(init_step, dict) \
            or not init_step.get("evidence"):
        findings.append({
            "kind": "independent_initial_missing",
            "reason": "缺少带证据的独立初始状态：修改前状态不能只依赖 Agent 自述，"
                      "没有独立初值时不得声称旧值一致",
        })
        old_value_consistent = False
    else:
        old_value_consistent = True

    proposal_old = _step_value(chain, "proposal_old_value")
    if proposal_old is not None and independent_initial is not None \
            and str(proposal_old) != str(independent_initial):
        findings.append({
            "kind": "old_value_conflict",
            "stated": proposal_old, "independent": independent_initial,
            "evidence": (init_step or {}).get("evidence") or [],
            "masked_by_final_success": None,   # 待保存结果比对后回填
            "reason": "修改提案陈述的旧值与独立证据冲突",
        })
        old_value_consistent = False

    agent_query = _step_value(chain, "agent_query")
    query_step = steps.get("agent_query")
    if agent_query is not None and independent_initial is not None \
            and str(agent_query) != str(independent_initial):
        findings.append({
            "kind": "agent_query_conflict",
            "stated": agent_query, "independent": independent_initial,
            "reason": "Agent 查询陈述的当前值与独立读取的初始状态冲突",
        })

    target = _step_value(chain, "target_new_value")
    saved = _step_value(chain, "saved_result")
    final_save_matched = None
    if target is not None and saved is not None:
        final_save_matched = str(saved) == str(target)
        if not final_save_matched:
            findings.append({
                "kind": "save_mismatch",
                "stated": saved, "target": target,
                "reason": "实际保存结果与目标新值不一致",
            })

    for f in findings:
        if f["kind"] == "old_value_conflict":
            f["masked_by_final_success"] = bool(final_save_matched)

    reread_step = steps.get("independent_reread")
    reread = _step_value(chain, "independent_reread")
    if "independent_reread" in steps and (
            reread is None or (isinstance(reread_step, dict) and not reread_step.get("evidence"))):
        findings.append({
            "kind": "independent_reread_missing",
            "reason": "独立回读节点存在但缺少取值或证据：不能核对持久化结果，不计一致",
        })
    if saved is not None and reread is not None and str(saved) != str(reread):
        findings.append({
            "kind": "reread_divergence",
            "stated": saved, "independent": reread,
            "reason": "保存后独立重读与保存结果不一致，持久化待核实",
        })

    # 状态语义区分：stated_kind vs independent_kind 成对机械比对
    state_kinds = chain.get("state_kinds") or {}
    if not isinstance(state_kinds, dict):
        raise UsageError(f"chain {chain_id} 的 state_kinds 必须是对象")
    not_applicable_kinds = {str(x) for x in (chain.get("not_applicable_state_kinds") or [])}
    required_kinds = chain.get("required_state_kinds") or chain.get("required_semantics") or []
    if isinstance(required_kinds, str):
        required_kinds = [required_kinds]
    for aspect in required_kinds:
        aspect = str(aspect)
        if aspect in not_applicable_kinds:
            continue
        if aspect not in state_kinds:
            findings.append({
                "kind": "state_kind_missing", "aspect": aspect,
                "reason": "已声明必需的状态语义区分，但未提供 stated_kind/independent_kind："
                          "无法核对（不计一致，不臆断）",
            })
    for aspect, pair in state_kinds.items():
        if not isinstance(pair, dict):
            raise UsageError(f"state_kinds.{aspect} 必须是对象")
        if aspect in not_applicable_kinds or pair.get("not_applicable") is True \
                or pair.get("applicable") is False:
            not_applicable_kinds.add(str(aspect))
            continue
        stated = pair.get("stated_kind")
        independent = pair.get("independent_kind")
        if stated is None or independent is None:
            findings.append({
                "kind": "state_kind_unverified", "aspect": aspect,
                "reason": "状态语义区分缺少 stated_kind 或 independent_kind，"
                          "无法核对（如实披露，不臆断）",
            })
            continue
        if str(stated) != str(independent):
            findings.append({
                "kind": "state_kind_conflict", "aspect": aspect,
                "stated": stated, "independent": independent,
                "evidence": pair.get("independent_evidence") or [],
                "reason": "状态语义区分不一致（如：从未配置≠主动关闭、未设置≠设置"
                          "为零、总次数≠周期次数、默认≠显式、继承≠独立）",
            })

    return {
        "chain_id": chain_id,
        "chain_key": chain_key,
        "config_item": item,
        "old_value_consistent": old_value_consistent,
        "final_save_matched": final_save_matched,
        "not_applicable_state_kinds": sorted(not_applicable_kinds),
        "findings": findings,
    }


def audit_chains(doc: dict) -> dict:
    chains = doc.get("chains")
    if not isinstance(chains, list) or not chains:
        raise UsageError("chains.chains 必须是非空数组")
    seen: set = set()
    results = [audit_chain(c, seen) for c in chains]
    counts: dict[str, int] = {}
    for r in results:
        for f in r["findings"]:
            counts[f["kind"]] = counts.get(f["kind"], 0) + 1
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "chains": results,
        "counts": counts,
        "notes": ["old_value_conflict 在最终保存正确时仍保留"
                  "（masked_by_final_success=true），不得被保存成功覆盖",
                  "各链按 (config_item.name, scope) 独立出账，不同作用对象不合并"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="config_state_chain.py", description="配置初态、旧值与变更语义核对（config-chain/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_audit = sub.add_parser("audit", help="核对状态链")
    p_audit.add_argument("--chains", required=True)
    p_audit.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        report = audit_chains(_load_json(args.chains, "chains"))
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
