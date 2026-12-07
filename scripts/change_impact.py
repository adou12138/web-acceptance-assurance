"""Trace sourced requirement dependencies to regression candidates, never execute tests."""
import argparse
from collections import deque
import csv
import importlib.util
import json
from pathlib import Path
import sys

_spec = importlib.util.spec_from_file_location("impact_case_data", Path(__file__).with_name("case_data.py"))
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

_fingerprint_spec = importlib.util.spec_from_file_location(
    "impact_design_fingerprint", Path(__file__).with_name("design_fingerprint.py"))
_fingerprint_module = importlib.util.module_from_spec(_fingerprint_spec)
_fingerprint_spec.loader.exec_module(_fingerprint_module)


def _need(condition, message):
    if not condition:
        raise ValueError(message)


def _references(value, known, label):
    _need(isinstance(value, list) and bool(value), label + ": nonempty list required")
    _need(all(isinstance(item, str) and item in known for item in value), label + ": unknown requirement")
    _need(len(value) == len(set(value)), label + ": duplicate reference")


def analyze(design, changes):
    errors, warnings = _module.validate(design)
    _need(not errors, "Invalid design: " + "; ".join(errors))
    _need(isinstance(changes, dict) and set(changes) == {"schema_version", "changed_requirements", "dependencies"}, "Invalid changes fields")
    _need(changes["schema_version"] == "1.0", "Unsupported changes version")
    requirements = {row["id"]: row for row in design["requirements"]}
    _references(changes["changed_requirements"], requirements, "changed_requirements")
    _need(isinstance(changes["dependencies"], list), "dependencies: list required")
    reverse = {ident: [] for ident in requirements}
    seen = set()
    for edge in changes["dependencies"]:
        _need(isinstance(edge, dict) and set(edge) == {"requirement", "depends_on", "source"}, "Invalid dependency fields")
        child = edge["requirement"]
        _need(isinstance(child, str) and child in requirements and child not in seen, "Unknown or duplicate dependent requirement")
        seen.add(child)
        _references(edge["depends_on"], requirements, "depends_on")
        _need(child not in edge["depends_on"], "Direct self dependency is not allowed")
        _need(isinstance(edge["source"], str) and bool(edge["source"].strip()), "Dependency source required")
        for parent in edge["depends_on"]:
            reverse[parent].append(child)
    paths = {}
    for changed in sorted(changes["changed_requirements"]):
        visited = {changed: [changed]}
        queue = deque([changed])
        while queue:
            current = queue.popleft()
            for dependent in sorted(reverse[current]):
                if dependent not in visited:
                    visited[dependent] = visited[current] + [dependent]
                    queue.append(dependent)
        for ident, path in visited.items():
            paths.setdefault(ident, []).append({"changed": changed, "path": path})
    feature_requirements = {leaf["id"]: leaf["requirement_ids"] for group in design["features"] for leaf in group["children"]}
    acceptance_requirements = {row["id"]: row["requirement_id"] for row in design["acceptance"]}
    impacted = [{"id": ident, "name": requirements[ident]["name"], "paths": paths[ident], "case_ids": []} for ident in sorted(paths)]
    impacted_map = {row["id"]: row for row in impacted}
    candidates = []
    for case in sorted(design["testcases"], key=lambda item: (item["priority"], item["id"])):
        related = {req for feature in case["feature_ids"] for req in feature_requirements[feature]}
        related.update(acceptance_requirements[ac] for ac in case["acceptance_ids"])
        triggers = sorted(related & set(paths))
        if triggers:
            candidates.append({"id": case["id"], "title": case["title"], "priority": case["priority"],
                               "trigger_requirements": triggers, "rerun_candidate": True,
                               "dirty": True})
            for ident in triggers:
                impacted_map[ident]["case_ids"].append(case["id"])
    return {
        "design_id": design["meta"]["id"],
        # 标脏所依据的精确设计内容版本。gap_view 只有在执行台账绑定同一哈希时，
        # 才认可 PASS/FAIL 是本次变更后的重跑；design_id 相同不足以证明版本相同。
        "design_hash": _fingerprint_module.fingerprint(design),
        "changed_requirements": sorted(changes["changed_requirements"]),
        "impacted_requirements": impacted,
        "selected_cases": candidates,
        "dirty_case_ids": [case["id"] for case in candidates],
        "uncovered_impacted_requirements": [row["id"] for row in impacted if not row["case_ids"]],
        "dependencies": changes["dependencies"],
        "design_warnings": warnings,
        "gaps": (["No dependency edges supplied; indirect effects require investigation."] if not changes["dependencies"] else []),
        "limits": "Candidates from the supplied dependency graph only; graph completeness is unverified. No software execution, status change, acceptance decision or evidence retrieval. A shortest path per change source is shown, not every possible path."
    }


def changed_requirements_between(prev_design, curr_design):
    """对比两版 design，机械列出被修订/新增的需求 id（新增也视为变更）。

    只比 requirements 段内容哈希：同一 id 内容有任何差异即计入，避免"改了措辞
    但没改 id"被漏掉。输出可直接作为 changes.changed_requirements。
    """
    def index(design):
        _need(isinstance(design, dict) and isinstance(design.get("requirements"), list),
              "design.requirements: list required")
        out = {}
        for row in design["requirements"]:
            _need(isinstance(row, dict) and isinstance(row.get("id"), str),
                  "requirements entries need string id")
            out[row["id"]] = json.dumps(row, sort_keys=True, ensure_ascii=False)
        return out

    before, after = index(prev_design), index(curr_design)
    return sorted(rid for rid, blob in after.items() if before.get(rid) != blob)


def candidates_from_attack_surface(surface):
    """把 attack-surface.json 的 links 段转成回归候选，只读生成、不执行用例。"""
    if not isinstance(surface, dict):
        raise ValueError("attack-surface must be an object")
    links = surface.get("links") or {}
    if isinstance(links, list):
        edges, apis = links, []
    elif isinstance(links, dict):
        edges = links.get("edges") or []
        apis = links.get("shared_apis") or []
    else:
        raise ValueError("attack-surface.links must be an object or list")
    if not isinstance(edges, list) or not isinstance(apis, list):
        raise ValueError("attack-surface.links.edges/shared_apis must be lists")
    candidates, seen = [], set()

    def add(kind, target, reason, pages=None):
        key = (kind, target)
        if not target or key in seen:
            return
        seen.add(key)
        row = {"kind": kind, "target": target, "reason": reason}
        if pages:
            row["pages"] = pages
        candidates.append(row)

    for api in apis:
        if not isinstance(api, dict):
            continue
        path = str(api.get("path") or "").strip()
        pages = [str(page).strip() for page in (api.get("pages") or []) if str(page).strip()]
        if path:
            add("api", path, "接口被 %d 个页面共用，改动一处需回归全部入口" % len(pages), pages)
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        target = str(edge.get("to") or "").strip()
        source = str(edge.get("from") or "").strip()
        if target:
            add("link", target, "站内链接方向 %s → %s" % (source or "?", target))
    return {"source": "attack-surface", "link_edges": len(edges), "shared_apis": len(apis),
            "regression_candidates": candidates,
            "limits": "只从录制的链接图与共用接口生成回归候选；未执行用例、未判定影响范围。"}


def _safe_cell(value):
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        text = "'" + text
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path, nargs="?")
    parser.add_argument("changes", type=Path, nargs="?")
    parser.add_argument("--attack-surface", type=Path,
                        help="可选：browser_observer 产出的 attack-surface.json，从 links 生成回归候选")
    parser.add_argument("--prev-design", type=Path,
                        help="可选：上一版 design；与 design 对比自动算 changed_requirements（需求修订即标脏）")
    parser.add_argument("--output", type=Path, help="New UTF-8-BOM CSV candidate file; existing paths are never overwritten")
    args = parser.parse_args()
    try:
        surface_result = None
        if args.attack_surface:
            surface_result = candidates_from_attack_surface(
                json.loads(args.attack_surface.read_text(encoding="utf-8-sig")))
        if not args.design or (not args.changes and not args.prev_design):
            if surface_result is not None:
                print(json.dumps(surface_result, ensure_ascii=False, indent=2))
                return 0
            raise ValueError("design and changes (or --prev-design) are required unless --attack-surface is supplied")
        design = json.loads(args.design.read_text(encoding="utf-8-sig"))
        changes = json.loads(args.changes.read_text(encoding="utf-8-sig")) if args.changes else None
        if args.prev_design:
            prev = json.loads(args.prev_design.read_text(encoding="utf-8-sig"))
            changes = {"schema_version": "1.0",
                       "changed_requirements": changed_requirements_between(prev, design),
                       "dependencies": (changes or {}).get("dependencies") or []}
        result = analyze(design, changes)
        if surface_result is not None:
            result["attack_surface_regression"] = surface_result
        if args.output:
            _need(args.output.suffix.lower() == ".csv", "Output must be CSV")
            _need(args.output.parent.is_dir(), "Output parent directory must exist")
            with args.output.open("x", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["TC ID", "Title", "Priority", "Trigger requirements", "Rerun candidate"])
                for case in result["selected_cases"]:
                    writer.writerow([_safe_cell(case["id"]), _safe_cell(case["title"]), case["priority"], ";".join(case["trigger_requirements"]), "yes"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, KeyError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
