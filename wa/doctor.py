"""doctor：只读体检 + 明确的失败项。

退出码约定：
- 0：可披露漂移 / 未 install / P0 未过（均不是阻断）；
- 1：全局人格泄漏、首发宿主字段契约失败、P0 前偷填终态；
- 2：命令用法错误。
上游常量与叙述漂移只披露，不改判定口径与退出码。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from . import capabilities, locks
from .hosts import (FULL_FIELDS, get_host, load_hosts, status_label,
                    validate_full_host)
from .paths import state_file
from .registry import effect_suspects, load_registry

ANCHOR_FILES = [
    "scripts/phase_gate.py",
    "scripts/execution_ledger.py",
    "scripts/render_report_html.py",
    "scripts/exploration_state.py",
    "scripts/gap_view.py",
    "scripts/attack_coverage.py",
    "skills/case-generator/scripts/gate_checks.py",
]
GATE_FIELDS = [
    "min_states_for_unqualified",
    "acknowledged_self_approved",
    "S0-W",
    "coverage_direction_unregistered",
    "advisory_only",
]
ATTRIBUTION = [
    "missed_by",
    "no_falsifiable_hypothesis",
    "ready_pending",
    "needs_reconcile",
    "blocked",
    "attack_density",
]
PERSONA_MARKERS = ("WAA_CORE_CONTEXT_V1", "你是砺衡", "Web 新需求测试专家 · 砺衡")


def _literal_constants(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {
                        "FORBIDDEN_SOURCES", "CLASSIFICATIONS", "HEADLINE_SCHEMA",
                        "AGENT_IDENTITIES", "MUST_VISIT_MIN_STATES"}:
                    try:
                        values[target.id] = ast.literal_eval(node.value)
                    except (ValueError, SyntaxError):
                        pass
    return values


def _narrative_text(root: Path) -> str:
    """所有面向模型的叙述：主提示词 + references 全集。

    不能只扫描少数几份手册：例如 S0-W/advisory_only 的权威说明在
    case-data-contract.md，漏扫会把“已登记”误报成叙述漂移。这里只用于
    披露，不参与门禁判定。
    """
    chunks = []
    core = root / "agents" / "web-acceptance-assurance.md"
    if core.is_file():
        chunks.append(core.read_text(encoding="utf-8"))
    refs = root / "references"
    if refs.is_dir():
        for path in sorted(refs.glob("*.md")):
            chunks.append(path.read_text(encoding="utf-8"))
    skills = root / "skills"
    if skills.is_dir():
        for path in sorted(skills.glob("**/*.md")):
            if "tests" not in path.parts:
                chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def crosscheck_anchors(root: Path, state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """常量↔常量验值相等；常量/字段↔叙述按符号名存在性披露。"""
    drifts: list[dict[str, Any]] = []
    pg_path = root / "scripts" / "phase_gate.py"
    if not pg_path.is_file():
        return [{"code": "plan_anchor_unresolved", "subject": "scripts/phase_gate.py"}]
    pg = _literal_constants(pg_path)
    ledger = _literal_constants(root / "scripts" / "execution_ledger.py")
    render = _literal_constants(root / "scripts" / "render_report_html.py")
    if (ledger.get("HEADLINE_SCHEMA") != render.get("HEADLINE_SCHEMA")
            or not ledger.get("HEADLINE_SCHEMA")):
        drifts.append({"code": "headline_schema_mismatch",
                       "production": ledger.get("HEADLINE_SCHEMA"),
                       "consumer": render.get("HEADLINE_SCHEMA")})
    narrative = _narrative_text(root)
    for const in ("FORBIDDEN_SOURCES", "CLASSIFICATIONS"):
        values = pg.get(const)
        if isinstance(values, (set, list, tuple)):
            missing = sorted(str(x) for x in values if f"`{x}`" not in narrative
                             and str(x) not in narrative)
            if missing:
                drifts.append({"code": "narrative_constant_diff", "constant": const,
                               "missing_in_narrative": missing})
    for symbol in GATE_FIELDS + ATTRIBUTION:
        code_hits = []
        for rel in ("scripts", "skills/case-generator"):
            base = root / rel
            if base.exists():
                for path in base.rglob("*.py"):
                    if symbol in path.read_text(encoding="utf-8", errors="replace"):
                        code_hits.append(path.relative_to(root).as_posix())
        if not code_hits or symbol not in narrative:
            drifts.append({"code": "gate_anchor_drift", "symbol": symbol,
                           "in_code": bool(code_hits), "in_narrative": symbol in narrative})
    registered = (state or {}).get("plan_anchors") or {}
    # 对 ANCHOR_FILES 全集逐一核对：未登记 / 安装时缺失 / 运行时缺失 / 哈希不符。
    # §7 明确锚点"以安装期 wa install 登记为准"，所以必须覆盖全集、
    # 不能只遍历 registered（否则 install 漏登就静默过去了——§5↔§7 不自洽坑）。
    for rel in ANCHOR_FILES:
        entry = registered.get(rel)
        if state is None:
            break  # 没 install，plan_anchors 整体不存在
        if entry is None:
            drifts.append({"code": "plan_anchor_unresolved", "path": rel,
                           "reason": "not_registered_by_install"})
            continue
        if isinstance(entry, dict) and entry.get("missing") is True:
            drifts.append({"code": "plan_anchor_unresolved", "path": rel,
                           "reason": "missing_at_install_time"})
            continue
        expected_hash = (entry.get("hash") if isinstance(entry, dict) else
                         entry if isinstance(entry, str) else None)
        if not expected_hash:
            drifts.append({"code": "plan_anchor_unresolved", "path": rel,
                           "reason": "registry_entry_invalid"})
            continue
        path = root / rel
        if not path.is_file():
            drifts.append({"code": "plan_anchor_unresolved", "path": rel,
                           "reason": "runtime_missing"})
            continue
        actual = hashlib.sha256(locks.file_bytes(path)).hexdigest()
        if actual != expected_hash:
            drifts.append({"code": "plan_anchor_unresolved", "path": rel,
                           "reason": "hash_mismatch"})
    return drifts


def context_report(root: Path, state: dict[str, Any] | None,
                   all_hosts: bool = False) -> tuple[dict[str, Any], list[str]]:
    roster = load_hosts(root)
    problems: list[str] = []
    rows = []
    for name, host in roster["hosts"].items():
        deferred = bool(host.get("deferred"))
        row = {"host": name, "deferred": deferred, "label": status_label(host)}
        if not deferred:
            missing = sorted(FULL_FIELDS - set(host))
            row["missing_fields"] = missing
            issues = validate_full_host(host)
            p0 = host.get("p0") or {}
            p0_passed = p0.get("passed") is True and p0.get("approved_manual_commit") is True
            if not p0_passed:
                if host.get("reentry_trigger") not in {None, "pending"}:
                    issues.append("reentry_trigger_terminal_before_p0")
                if host.get("injection_persistence") != "unverified":
                    issues.append("injection_persistence_terminal_before_p0")
                if host.get("multi_session_isolation") not in {None, "pending",
                                                               "unverified"}:
                    issues.append("multi_session_isolation_terminal_before_p0")
                if host.get("isolation_level") != "unverified":
                    issues.append("isolation_level_terminal_before_p0")
            if issues:
                problems.extend(f"{name}:{x}" for x in issues)
            row["issues"] = issues
            row["p0"] = (state or {}).get("p0_results", {}).get(name, p0)
            declared = host.get("channel_declaration_observed")
            if declared and declared != host.get("injection_persistence"):
                row.setdefault("disclosures", []).append("persistence_mismatch")
        rows.append(row)
        if not all_hosts:
            break
    report = {
        "scope": "session_bound_target_unverified",
        "wa_binding_logic": "verified",
        "wa_binding_logic_scope": "simulation_only",
        "multi_session_isolation": (
            roster["hosts"].get("workbuddy", {}).get(
                "multi_session_isolation", "unverified")),
        "isolation_level": "unverified",
        "grant_trust": "L1_equivalent",
        "session_identity": {
            name: (host.get("session_identity_contract") or {})
            for name, host in roster["hosts"].items() if not host.get("deferred")
        },
        "verified": False,
        "note": "模拟双会话只验证绑定算法；真机隔离必须人工双会话实测。",
        "hosts": rows,
        "disclosures": sorted({d for row in rows for d in row.get("disclosures", [])}),
    }
    # 最近一次激活的不完整披露只针对当前 workspace 的活跃绑定。
    if state:
        current = [b for b in state.get("bindings", []) if b.get("active")]
        codes = set(report["disclosures"])
        for binding in current:
            delivery = binding.get("last_delivery") or {}
            if delivery.get("code"):
                codes.add(delivery["code"])
            codes.update(binding.get("disclosures") or [])
        report["disclosures"] = sorted(codes)
        report["active_bindings"] = len(current)
    return report, problems


def _global_leak_hits(root: Path, global_root: Path | None) -> list[str]:
    home = global_root or Path.home()
    candidates: list[Path] = [
        home / ".codex" / "AGENTS.md",
        home / ".agents" / "AGENTS.md",
        home / ".pi" / "APPEND_SYSTEM.md",
        home / ".pi" / "SYSTEM.md",
        home / ".pi" / "agent" / "AGENTS.md",
        root / "AGENTS.md",
        root / ".trae" / "rules" / "project_rules.md",
    ]
    for folder in (home / ".trae" / "rules", home / ".hermes" / "templates"):
        if folder.is_dir():
            candidates.extend(p for p in folder.rglob("*") if p.is_file())
    for path in (home / ".workbuddy" / "settings.json",
                 home / ".codebuddy" / "settings.json",
                 root / ".codebuddy-plugin" / "plugin.json"):
        if path.is_file():
            candidates.append(path)
    hits = []
    for path in candidates:
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(marker in text for marker in PERSONA_MARKERS):
            hits.append(str(path))
    return hits


def registry_drift(root: Path, state: dict[str, Any] | None) -> list[dict[str, Any]]:
    from .tools.gen_registry import scan, volatile_from_ast
    entries = scan(root)
    registered = {x["cmd"]: x for x in load_registry(root)["a_commands"]}
    drifts: list[dict[str, Any]] = []
    if set(registered) != {x["cmd"] for x in entries}:
        drifts.append({"code": "registry_command_set_diff"})
    for actual in entries:
        old = registered.get(actual["cmd"])
        if not old:
            continue
        actual_options = {x for x in actual["argv_contract"] if x.startswith("-")}
        old_options = {x for x in old.get("argv_contract", []) if x.startswith("-")}
        if actual_options - old_options:
            drifts.append({"code": "argv_contract_drift", "cmd": actual["cmd"],
                           "missing": sorted(actual_options - old_options)})
    volatile = volatile_from_ast(root)
    for cmd in set(registered) | set(volatile):
        keys = set(volatile.get(cmd, []))
        registered_keys = set(registered.get(cmd, {}).get("volatile_fields", []))
        missing = sorted(keys - registered_keys)
        extra = sorted(registered_keys - keys)
        if missing or extra:
            drifts.append({"code": "volatile_fields_drift", "cmd": cmd,
                           "missing": missing, "extra": extra})
    return drifts


def _eol_notice(root: Path) -> dict[str, Any]:
    """披露工作区行尾状态，不改锁值与退出码。

    双锁按 rb 原始字节哈希；若工作区存在 CRLF，执行 git checkout/stash 等
    改写行尾的操作后哈希会变化，需要重跑 wa install。这里只提前提示，
    让"突然 expected_sha_stale"可定位，不新增任何阻断。
    """
    files = (locks._collect(root, locks.CORE_INCLUDE, locks.CORE_EXCLUDE)
             + locks._collect(root, locks.WA_INCLUDE, locks.WA_EXCLUDE))
    crlf = 0
    for rel in files:
        try:
            if b"\r\n" in (root / rel).read_bytes():
                crlf += 1
        except OSError:
            continue
    notice: dict[str, Any] = {"scope": "core+wa", "files": len(files),
                              "crlf_files": crlf}
    if crlf:
        notice["hint"] = ("工作区存在 CRLF 文件；双锁按原始字节哈希，"
                          "checkout/stash 改写行尾后需重跑 wa install。")
    return notice


def registration_summary(root: Path) -> dict[str, Any]:
    """汇总 6 个 deferred 宿主的注册骨架状态（仅披露，不影响标签与退出码）。

    骨架文件位于 wa/adapters/registration/*.yaml，只描述注册契约与投放位置，
    明确 template_status=not_a_manifest：不是宿主可直接加载的清单。
    """
    base = root / "wa" / "adapters" / "registration"
    out: dict[str, Any] = {}
    if not base.is_dir():
        return out
    for path in sorted(base.glob("*.yaml")):
        data: dict[str, str] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith((" ", "\t", "#", "-")) or ":" not in line:
                    continue
                key, value = line.split(":", 1)
                data[key.strip()] = value.split("#", 1)[0].strip()
        except OSError:
            continue
        out[path.stem] = {
            "deferred": data.get("deferred") == "true",
            "contract_status": data.get("contract_status", "unknown"),
            "template_status": data.get("template_status", "unknown"),
        }
    return out


def run(root: Path, args, state_path: Path | None = None) -> tuple[int, dict[str, Any]]:
    state_path = state_path or state_file()
    state, error = locks.read_state(state_path)
    # Path.is_file 对“父路径是普通文件/不可达”可能直接返回 False；doctor 必须
    # 把这种情况与“尚未 install”区分开，落实 state_file_unreachable 披露。
    if error == "install_missing":
        try:
            parent_stat = os.stat(state_path.parent)
            if not os.path.isdir(state_path.parent):
                error = "state_file_unreachable: parent_not_directory"
        except NotADirectoryError:
            error = "state_file_unreachable: not_a_directory"
        except OSError as exc:
            if isinstance(exc, FileNotFoundError):
                pass
            else:
                error = f"state_file_unreachable:{type(exc).__name__}"
    lock_report = locks.check_locks(root, state)
    report: dict[str, Any] = {
        "schema": "wa-doctor/1",
        "locks": lock_report,
        "install_missing": error == "install_missing",
        "state_error": error,
        "fatal_records": (state or {}).get("fatal_records", []),
        "drift": crosscheck_anchors(root, state),
        "eol_notice": _eol_notice(root),
        "registration_skeletons": registration_summary(root),
        "effect_class_suspects": [
            {"cmd": x["cmd"], "effect_class": x["effect_class"],
             "volatile_fields": x["volatile_fields"]}
            for x in effect_suspects(load_registry(root)["a_commands"])],
    }
    if error and error.startswith("state_file_unreachable"):
        report["state_file_unreachable"] = True
    exit_code = 0
    if state is None:
        report["status"] = ("state_file_unreachable" if error and
                            error.startswith("state_file_unreachable")
                            else "install_missing")
    elif any(x["status"] == "mismatch" for x in lock_report.values()):
        report["status"] = "expected_sha_stale"
    else:
        report["status"] = "ok"

    if args.context:
        ctx, problems = context_report(root, state, all_hosts=args.all_hosts)
        report["context"] = ctx
        if problems:
            report["status"] = "host_contract_invalid"
            report["host_problems"] = problems
            exit_code = 1
    if args.check_registry:
        try:
            report["registry_drift"] = registry_drift(root, state)
            if report["registry_drift"]:
                report["status"] = "registry_drift"
        except Exception as exc:
            report["registry_drift"] = [{"code": "generator_failed",
                                         "error": f"{type(exc).__name__}: {exc}"}]
            report["status"] = "registry_drift"
    if args.no_global_leak:
        hits = _global_leak_hits(root, Path(args.global_root).expanduser()
                                 if args.global_root else None)
        report["global_context_leak"] = hits
        if hits:
            report["status"] = "global_context_leak"
            exit_code = 1
    if args.capabilities:
        try:
            report["capabilities"] = capabilities.probe(root)
        except Exception as exc:
            report["capabilities_error"] = f"{type(exc).__name__}: {exc}"
    if args.record_p0:
        # 只记录人工真机结果；不自动翻转 deferred / ACTIVE。
        result = json.loads(Path(args.record_p0).read_text(encoding="utf-8"))
        if state is None:
            raise ValueError("install missing; cannot record P0")
        state.setdefault("p0_results", {})[result["host"]] = result
        locks.atomic_write_state(state_path, state)
        report["p0_recorded"] = result["host"]
        report["p0_activation"] = "manual_host_yaml_commit_required"
    return exit_code, report
