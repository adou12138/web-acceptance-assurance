"""宿主名册与 host.yaml 加载；deferred 与完整字段严格分账。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .paths import repo_root

ROSTER = ["trae", "hermes", "workbuddy", "dsh", "codex", "pi", "doubao_work"]
ALIASES = {"trea": "trae", "hernes": "hermes", "harness": "dsh",
           "豆包工作": "doubao_work"}

FULL_FIELDS = {
    "host", "expected_values_ref", "install_command", "context_budget",
    "max_injection_bytes", "capability", "session", "trust_level",
    "expected_anchor", "disclosure", "core_context", "activation_mechanism",
    "activation_grant_source", "grant_scope", "grant_trust",
    "activation_reentrant", "reentry_trigger", "session_identity_contract",
    "activation_output_format", "isolation_level", "injection_fidelity",
    "injection_persistence", "channel_declaration_ref", "docs_status",
    "impl_status", "runtime_status", "multi_session_isolation",
    "activation_exit_contract", "activation_command", "wa_forwarding",
    "gate_mode", "confirm_params", "discovery_autonomy",
}


def adapters_dir(root: Path | None = None) -> Path:
    return (root or repo_root()) / "wa" / "adapters"


def normalize_host(name: str | None) -> str:
    name = (name or "workbuddy").strip()
    return ALIASES.get(name, name)


def load_hosts(root: Path | None = None) -> dict[str, Any]:
    root = root or repo_root()
    base = adapters_dir(root)
    roster_doc = yaml.safe_load((base / "hosts.yaml").read_text(encoding="utf-8"))
    hosts: dict[str, Any] = {}
    for name in roster_doc["hosts"]:
        path = base / f"{name}.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if data.get("host") != name:
            raise ValueError(f"{path.name} 的 host 字段与名册不一致")
        hosts[name] = data
    return {"hosts": hosts, "host_order": list(roster_doc["hosts"]),
            "aliases": roster_doc.get("aliases", {}),
            "first_release": roster_doc.get("first_release")}


def get_host(name: str | None, root: Path | None = None) -> tuple[str, dict[str, Any]]:
    canonical = normalize_host(name)
    hosts = load_hosts(root)["hosts"]
    if canonical not in hosts:
        raise ValueError(f"未知宿主：{name}")
    return canonical, hosts[canonical]


def status_label(host: dict[str, Any]) -> str:
    if host.get("deferred"):
        return "[DEFERRED]"
    p0 = host.get("p0") or {}
    p0_passed = p0.get("passed") is True and p0.get("approved_manual_commit") is True
    return "[ACTIVE]" if p0_passed else "[PENDING_P0]"


def validate_full_host(host: dict[str, Any]) -> list[str]:
    missing = sorted(FULL_FIELDS - set(host))
    problems = [f"missing:{x}" for x in missing]
    if host.get("wa_forwarding") != "passthrough":
        problems.append("wa_forwarding_must_be_passthrough")
    if host.get("gate_mode") != "no_default":
        problems.append("gate_mode_must_be_no_default")
    if host.get("confirm_params") != "passthrough_only":
        problems.append("confirm_params_must_be_passthrough_only")
    if host.get("discovery_autonomy") != "full":
        problems.append("discovery_autonomy_must_be_full")
    p0 = host.get("p0") or {}
    p0_passed = p0.get("passed") is True and p0.get("approved_manual_commit") is True
    if not p0_passed:
        # P0 前只允许 unverified/pending/unknown；任何 verified、accumulating、
        # session_bound、isolated 等终态宣称都必须失败。
        terminal_values = {
            "isolation_level": {"session_bound", "isolated", "verified"},
            "multi_session_isolation": {"verified", "isolated", "session_bound"},
            "injection_persistence": {"accumulating", "ephemeral_per_call",
                                      "session_bound"},
            "impl_status": {"verified", "active"},
            "runtime_status": {"verified", "active"},
        }
        for field, forbidden in terminal_values.items():
            if host.get(field) in forbidden:
                problems.append(f"{field}_claims_terminal_before_p0")
        core = host.get("core_context") or {}
        if core.get("isolation_level") in {"session_bound", "isolated", "verified"}:
            problems.append("core_context.isolation_level_claims_terminal_before_p0")
        if core.get("injection_persistence") in {
                "accumulating", "ephemeral_per_call", "session_bound"}:
            problems.append("core_context.injection_persistence_claims_terminal_before_p0")
    if host.get("multi_session_isolation") not in {"unverified", "pending", "verified"}:
        problems.append("invalid_multi_session_isolation")
    if host.get("wa_binding_logic") not in {
            "simulated_only", "verified", "unverified"}:
        problems.append("invalid_wa_binding_logic")
    if host.get("grant_scope") not in {"pending", "session", "task", "profile",
                                       "enterprise"}:
        problems.append("invalid_grant_scope")
    persistence = host.get("injection_persistence")
    if persistence not in {"unverified", "accumulating", "ephemeral_per_call"}:
        problems.append("invalid_injection_persistence")
    return problems
