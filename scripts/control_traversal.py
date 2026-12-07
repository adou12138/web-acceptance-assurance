#!/usr/bin/env python3
"""control_traversal.py — 控件遍历覆盖：逐个可交互元素追踪"有没有人碰过它"。

为什么需要它：用例写的是"业务路径"，而用户点的是"控件"。死按钮、点了没反应、
禁用态其实可点、重复提交无防护——这类问题不在任何一条用例的预期里，只能靠
"把控件清点一遍并逐个确认有过观察"来发现。

`EXP-TRAV-` 那条记录只能证明"点了一批控件"，证明不了"每个控件都被点过"。
本脚本把清点结果（inventory）与被观察结果（observations）对账，把没碰过的控件摊出来。

用法：
    python scripts/control_traversal.py --inventory inv.json --observed obs.json
    python scripts/control_traversal.py --inventory inv.json --observed obs.json --enforce

输入：
    inv.json  = {"page": "https://...", "controls": [{"control_id": "CTL-01",
                 "element": "button#save", "kind": "button"}, ...]}
    obs.json  = [{"control_id": "CTL-01", "action": "click", "effect": "保存成功提示",
                  "evidence": "/abs/path.png"}, ...]

`effect` 为空或 "none" 记为**无反馈**候选，需要人工复核（可能是死控件，也可能是
异步完成但没有可见反馈）。
"""

import argparse
import json
import sys
from pathlib import Path

NO_EFFECT_TOKENS = {"none", "noop", "nothing", "无", "无反应", "无变化"}


def _text(value, name, required=True):
    if not isinstance(value, str):
        raise ValueError(f"{name}: 必须为字符串")
    text = value.strip()
    if required and not text:
        raise ValueError(f"{name}: 不能为空")
    return text


def _nonnegative_int(value):
    return value if type(value) is int and value >= 0 else None


def _inventory_completeness(inventory, surface=None):
    """旧 inventory 无采集元数据时为 unspecified；攻击面缺总量必须是 unknown。"""
    surface = surface if isinstance(surface, dict) else {}
    candidates = [inventory.get("coverage"), inventory.get("scan"), inventory,
                  surface.get("coverage"), surface.get("scan"), surface]
    total = scanned = None
    truncated = None
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if total is None:
            total = _nonnegative_int(candidate.get("totalNodes", candidate.get("totalElements")))
        if scanned is None:
            scanned = _nonnegative_int(candidate.get("scannedNodes", candidate.get("scannedElements")))
        if truncated is None and isinstance(candidate.get("truncated"), bool):
            truncated = candidate["truncated"]
    if truncated is None and surface.get("status") == "incomplete":
        truncated = True
    if truncated is True or (total is not None and scanned is not None and scanned < total):
        state = "truncated"
    elif total is None or scanned is None:
        state = "unknown" if surface or inventory.get("source") == "attack_surface" else "unspecified"
    elif truncated is False and scanned == total:
        state = "complete"
    else:
        state = "unknown"
    controls_total = _nonnegative_int(inventory.get("controls_total"))
    return {"state": state, "basis": "dom_nodes", "total_nodes": total,
            "scanned_nodes": scanned, "truncated": truncated,
            "listed_controls": len(inventory.get("controls") or []),
            "controls_total": controls_total, "coverage_scope": "listed_controls_only"}


def analyse(inventory, observations, evidence_root=None):
    if not isinstance(inventory, dict):
        raise ValueError("inventory 必须为对象")
    controls = inventory.get("controls")
    if not isinstance(controls, list):
        raise ValueError("inventory.controls 必须为数组")
    if not isinstance(observations, list):
        raise ValueError("observed 必须为数组")

    page = _text(inventory.get("page") or "", "inventory.page", False)
    inventory_map = {}
    for index, item in enumerate(controls):
        if not isinstance(item, dict):
            raise ValueError(f"controls[{index}] 必须为对象")
        ident = _text(item.get("control_id"), f"controls[{index}].control_id")
        if ident in inventory_map:
            raise ValueError(f"controls[{index}].control_id: 重复 {ident}")
        inventory_map[ident] = {"control_id": ident,
                                "element": _text(item.get("element") or "", "element", False),
                                "kind": _text(item.get("kind") or "", "kind", False)}

    observed = {}
    unknown = []
    invalid = []
    evidence_unverified = []
    evidence_missing = []
    evidence_verified = []
    root = Path(evidence_root).expanduser().resolve() if evidence_root else None
    if root is not None and not root.is_dir():
        raise ValueError(f"evidence_root 不是存在的目录: {evidence_root}")
    for index, item in enumerate(observations):
        if not isinstance(item, dict):
            raise ValueError(f"observed[{index}] 必须为对象")
        action = _text(item.get("action") or "", "action", False)
        if not action:
            raw_ident = item.get("control_id")
            invalid.append({"index": index,
                            "control_id": raw_ident.strip() if isinstance(raw_ident, str) else "",
                            "code": "action_missing"})
            continue
        ident = _text(item.get("control_id"), f"observed[{index}].control_id")
        if ident not in inventory_map:
            unknown.append(ident)
            continue
        entry = observed.setdefault(ident, {"actions": [], "evidence": [],
                                           "no_effect": False, "notes": []})
        entry["actions"].append(action)
        effect = str(item.get("effect") or "").strip()
        if effect.lower() in NO_EFFECT_TOKENS or not effect:
            entry["no_effect"] = True
        evidence = item.get("evidence")
        refs = []
        if isinstance(evidence, str) and evidence.strip():
            refs = [evidence.strip()]
        elif isinstance(evidence, list):
            refs = [e.strip() for e in evidence if isinstance(e, str) and e.strip()]
        for ref in refs:
            entry["evidence"].append(ref)
            if root is None:
                evidence_unverified.append({"control_id": ident, "evidence": ref,
                                            "reason": "no_evidence_root"})
                continue
            path = Path(ref).expanduser()
            resolved = path.resolve() if path.is_absolute() else (root / path).resolve()
            if resolved.is_file():
                evidence_verified.append({"control_id": ident, "evidence": ref,
                                         "path": str(resolved)})
            else:
                evidence_missing.append({"control_id": ident, "evidence": ref,
                                         "resolved_path": str(resolved)})

    untouched = [c for cid, c in inventory_map.items() if cid not in observed]
    no_effect = [inventory_map[cid] | {"actions": entry["actions"]}
                 for cid, entry in observed.items() if entry["no_effect"]]
    no_evidence = [inventory_map[cid] for cid, entry in observed.items()
                   if not entry["evidence"]]

    total = len(inventory_map)
    completeness = _inventory_completeness(inventory)
    inventory_state = completeness["state"]
    gaps = []
    if inventory_state == "truncated":
        gaps.append({"code": "truncated_inventory",
                     "message": "攻击面/节点扫描被截断：coverage_rate 只对已列出控件成立，不能宣称完整盘点"})
    elif inventory_state == "unknown":
        gaps.append({"code": "unknown_inventory_total",
                     "message": "攻击面缺少可核对的总量/扫描量：完整性未知，不能把前 maxElements 个控件当完整清单"})
    if not total:
        gaps.append({"code": "empty_inventory", "message": "控件清单为空：无法证明遍历过"})
    if untouched:
        gaps.append({"code": "controls_untouched",
                     "message": f"{len(untouched)}/{total} 个控件没有任何观察记录："
                                + "、".join(c["control_id"] for c in untouched[:8])})
    if unknown:
        gaps.append({"code": "control_not_inventoried",
                     "message": f"观察记录里的控件不在清单中：{sorted(set(unknown))[:5]}"})
    if no_evidence:
        gaps.append({"code": "control_without_evidence",
                     "message": f"{len(no_evidence)} 个控件的观察没有证据路径"})
    if invalid:
        gaps.append({"code": "action_missing",
                     "message": f"{len(invalid)} 条记录缺少非空 action，已列入 invalid_observations，不计为触碰控件"})
    if evidence_missing:
        gaps.append({"code": "evidence_missing",
                     "message": f"{len(evidence_missing)} 个证据路径在 --evidence-root 下不是真实文件"})

    return {
        "page": page,
        "total_controls": total,
        "observed": len(observed),
        "untouched": len(untouched),
        "coverage_rate": round(len(observed) / total, 4) if total else None,
        "full_inventory_coverage_rate": (round(len(observed) / completeness["controls_total"], 4)
                                          if completeness["controls_total"] else None),
        "inventory_coverage_complete": inventory_state == "complete",
        "inventory_completeness": completeness,
        "coverage_scope": "listed_controls_only",
        "untouched_controls": untouched,
        "no_effect_candidates": no_effect,
        "controls_without_evidence": no_evidence,
        "invalid_observations": invalid,
        "evidence_verified": bool(root is not None and evidence_verified and not evidence_missing),
        "evidence_unverified": evidence_unverified,
        "evidence_missing": evidence_missing,
        "evidence_verified_files": evidence_verified,
        "gaps": gaps,
        "verdict_ceiling": "待核实" if gaps else "通过",
        "scope": ("只判控件是否被逐个观察过；no_effect_candidates 是线索不是缺陷，"
                  "须人工复核（可能是死控件，也可能是异步完成但无可见反馈）"),
    }


def inventory_from_attack_surface(surface, page=None):
    """把 attack-surface.json 的 controls 段转成 analyse 需要的 inventory。

    只做结构与去重，不推断控件语义：selector 当 element，role/kind/tag 当 kind。
    空 controls 仍返回空清单，由 analyse 的 empty_inventory 缺口显式暴露。
    """
    if not isinstance(surface, dict):
        raise ValueError("attack-surface 必须为对象")
    controls = surface.get("controls")
    if not isinstance(controls, list):
        raise ValueError("attack-surface.controls 必须为数组")
    rows = []
    seen = set()
    for index, item in enumerate(controls):
        if not isinstance(item, dict):
            raise ValueError(f"attack-surface.controls[{index}] 必须为对象")
        selector = str(item.get("selector") or "").strip()
        if not selector or selector in seen:
            continue
        seen.add(selector)
        kind = str(item.get("kind") or item.get("role") or item.get("tag") or "").strip()
        rows.append({"control_id": f"CTL-{len(rows) + 1:02d}", "element": selector, "kind": kind})
    page_value = page
    if not page_value:
        page_object = surface.get("page")
        if isinstance(page_object, dict):
            page_value = str(page_object.get("url") or "")
    inventory = {"page": page_value or "", "controls": rows,
                 "source": "attack_surface"}
    for key in ("coverage", "scan", "controls_total", "totalNodes", "scannedNodes",
                "totalElements", "scannedElements", "truncated"):
        if key in surface:
            inventory[key] = surface[key]
    completeness = _inventory_completeness(inventory)
    if completeness["state"] == "truncated":
        inventory["gaps"] = [{"code": "truncated_inventory", **completeness}]
    elif completeness["state"] == "unknown":
        inventory["gaps"] = [{"code": "unknown_inventory_total", **completeness}]
    else:
        inventory["gaps"] = []
    return inventory


def main(argv=None):
    parser = argparse.ArgumentParser(description="控件遍历覆盖对账")
    parser.add_argument("--inventory")
    parser.add_argument("--observed")
    parser.add_argument("--attack-surface",
                        help="可选：browser_observer 产出的 attack-surface.json，从 controls 段生成清单")
    parser.add_argument("--emit-json")
    parser.add_argument("--evidence-root",
                        help="提供后逐一核实证据文件（相对路径相对此目录）；不提供时只保留逻辑引用")
    parser.add_argument("--enforce", action="store_true")
    args = parser.parse_args(argv)
    if args.attack_surface:
        if args.inventory:
            parser.error("--attack-surface 与 --inventory 不能同时使用")
        surface = json.loads(Path(args.attack_surface).read_text(encoding="utf-8-sig"))
        inventory = inventory_from_attack_surface(surface)
    else:
        if not args.inventory:
            parser.error("缺少 --inventory（或改用 --attack-surface）")
        inventory = json.loads(Path(args.inventory).read_text(encoding="utf-8-sig"))
    if args.observed:
        observations = json.loads(Path(args.observed).read_text(encoding="utf-8-sig"))
    elif args.attack_surface:
        observations = []
    else:
        parser.error("缺少 --observed")
    result = analyse(inventory, observations, evidence_root=args.evidence_root)
    if args.emit_json:
        Path(args.emit_json).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["evidence_missing"]:
        missing = ", ".join(row["evidence"] for row in result["evidence_missing"][:5])
        print(f"证据文件不存在（evidence_missing）: {missing}", file=sys.stderr)
        return 2
    if args.enforce and result["gaps"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
