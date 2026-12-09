"""唯一 wa_sign 产出出口。

设计要点：
- 每次先全量重算双锁并与带外期望值比对，失配在 gate 之前拒签；
- 不信任 phase-state 里“complete 时已检查”的旧记录，签发前重新执行
  check-adjudication / check-verdict / attack_coverage（三档全跑，L0 不豁免）；
- 三档只改 verified / 结论上限 / trust_level / approver_evidence / wa_sign；
- 未经本通道写出的文件没有 wa_sign，按未签发处理。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

from . import locks
from .paths import state_file


def _strictest_ceiling(*values: Any) -> str | None:
    order = {None: -1, "通过": 0, "待核实": 1, "不通过": 2}
    present = [v for v in values if v in {"通过", "待核实", "不通过"}]
    if not present:
        return None
    return max(present, key=lambda x: order[x])


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run_script(root: Path, script: str, argv: list[str], cwd: Path):
    return subprocess.run([sys.executable, str(root / "scripts" / script), *argv],
                          cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=False)


def _decode_json_output(done) -> Any:
    try:
        return json.loads(done.stdout.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".verdict-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _core_context_status(state: dict[str, Any] | None, cwd: Path,
                         core_sha: str) -> dict[str, Any]:
    """只依据受管绑定记录披露本次任务的核心上下文交付状态。

    CLI 无法读取模型真实上下文，因此 present 仅表示“已完整写入 stdout”，
    不表示模型已读；artifact_only 明确为 incomplete。无记录不阻断测试，
    但签发必须披露 missing，且 verified 不得提升。
    """
    bindings = (state or {}).get("bindings") or []
    candidates = []
    for binding in bindings:
        if not binding.get("active"):
            continue
        workspace = str(binding.get("workspace") or "")
        if workspace:
            try:
                if Path(workspace).resolve() != cwd.resolve():
                    continue
            except OSError:
                continue
        if binding.get("core_context_sha") != core_sha:
            continue
        delivery = binding.get("last_delivery") or {}
        if delivery:
            candidates.append(delivery)
    if not candidates:
        return {"status": "missing", "code": "core_context_missing",
                "verified_context_readback": False}
    last = candidates[-1]
    if last.get("mode") == "artifact_only" or last.get("injection_complete") is False:
        return {"status": "incomplete", "code": "core_context_incomplete",
                "artifact": last.get("artifact"),
                "artifact_sha256": last.get("artifact_sha256"),
                "verified_context_readback": False}
    if last.get("mode") == "stdout_full":
        return {"status": "delivered_not_readback", "code": None,
                "artifact_sha256": last.get("artifact_sha256"),
                "verified_context_readback": False}
    return {"status": "missing", "code": "core_context_missing",
            "verified_context_readback": False}


def _anchor_level(state: dict[str, Any] | None) -> tuple[str, str, list[str]]:
    """按 expected_anchor.source 机械判档；调用方自报不能升格。"""
    source = str(((state or {}).get("expected_anchor") or {}).get("source") or "none")
    if source in {"signature_token", "approver_file"}:
        return "L2", source, []
    if source == "hook_env":
        return "L1", source, []
    if source == "none":
        return "L0", source, []
    return "L0", source, ["anchor_invalid"]


def _evidence(level: str, approver: str | None, evidence_path: str | None,
              signature_token: str | None) -> dict[str, Any]:
    source = "none"
    value: Any = None
    if evidence_path:
        source = "approver_file"
        try:
            value = json.loads(Path(evidence_path).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            value = {"unreadable": True}
    elif signature_token:
        source = "signature_token"
        value = {"provided": True}
    elif approver:
        source = "cli_approver"
        value = approver
    elif os.environ.get("WA_APPROVER_EVIDENCE"):
        source = "hook_env"
        value = {"present": True}
    # 只有 L2 且验签成立才 trusted；本实现没有宿主独占密钥，因此任何 L2
    # 都不能仅凭自报 token/文件升级为 verified:true。
    trusted = False
    return {"source": source, "value": value, "trust_level": level,
            "trusted": trusted, "disclosure": "仅作披露，不完成身份校验"}


def _l2_verify(state: dict[str, Any], evidence: dict[str, Any],
               sign_body: dict[str, Any]) -> tuple[bool, str]:
    """验证宿主带外签发的 HMAC-SHA256 清单。

    这是可选 L2 的最小可测试契约：密钥只从受管状态 ``l2_key`` 或
    ``WA_L2_KEY`` 读取，绝不从 findings / CLI 明文 / 仓库文件读取。
    清单为 JSON：``{...claims, "mac": "<hex>"}``，MAC 覆盖除 mac 外的
    canonical JSON；claims 必须绑定本次 core/wa 与三个 gate 输出哈希。
    同权限用户仍可能读取密钥，因此通过也只表示“清单验签成立”，不宣称
    已实现 OS 级凭据隔离。
    """
    import hmac
    key_text = os.environ.get("WA_L2_KEY") or (state or {}).get("l2_key")
    value = evidence.get("value")
    if not key_text or not isinstance(value, dict):
        return False, "l2_key_or_manifest_missing"
    supplied = value.get("mac")
    if not isinstance(supplied, str):
        return False, "mac_missing"
    claims = {k: v for k, v in value.items() if k != "mac"}
    raw = json.dumps(claims, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    key = str(key_text).encode("utf-8")
    expected = hmac.new(key, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, supplied.lower()):
        return False, "mac_mismatch"
    if claims.get("core_sha") != sign_body["core_sha"]:
        return False, "core_sha_binding_mismatch"
    if claims.get("wa_self_sha") != sign_body["wa_self_sha"]:
        return False, "wa_self_sha_binding_mismatch"
    if claims.get("gate_output_sha256") != sign_body["gate_output_sha256"]:
        return False, "gate_hash_binding_mismatch"
    return True, "verified"


def verdict(root: Path, args) -> tuple[int, dict[str, Any]]:
    path = Path(args.state_file) if getattr(args, "state_file", None) else state_file()
    state, state_error = locks.read_state(path)
    ok, lock_errors, lock_report = locks.assert_verdict_locks(root, state, state_error)
    if not ok:
        return 2, {"ok": False, "stage": "double_lock", "errors": lock_errors,
                   "locks": lock_report}

    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()

    def resolve_input(value: str) -> Path:
        candidate = Path(value).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (cwd / candidate).resolve()

    state_path = resolve_input(args.state)
    findings_path = resolve_input(args.findings)
    ledger_path = resolve_input(args.ledger)
    out_path = resolve_input(args.out)
    for label, candidate in (("state", state_path), ("findings", findings_path),
                             ("ledger", ledger_path)):
        if not candidate.is_file():
            return 2, {"ok": False, "stage": "inputs",
                       "errors": [f"{label} not found: {candidate}"]}
    if out_path in {state_path, findings_path, ledger_path}:
        return 2, {"ok": False, "stage": "inputs",
                   "errors": ["--out 不得覆盖输入文件"]}

    # 可选证据路径也必须以同一 cwd 为基准，否则 wa 自身读到的参数与上游
    # 子进程的相对解析会不一致。
    for attr in ("collection", "assumptions", "regression", "plan", "atk",
                 "atk_prev", "reviews", "evidence_root", "approver_evidence"):
        value = getattr(args, attr, None)
        if value:
            setattr(args, attr, str(resolve_input(value)))
    gate_results: dict[str, Any] = {}

    # 1) check-adjudication：必须针对当前 findings 重跑。
    adjudication_argv = ["check-adjudication", str(findings_path)]
    if args.collection:
        adjudication_argv.extend(["--collection", str(args.collection)])
    done = _run_script(root, "phase_gate.py", adjudication_argv, cwd)
    adjudication = _decode_json_output(done)
    gate_results["check_adjudication"] = {
        "rc": done.returncode,
        "output_sha256": hashlib.sha256(done.stdout).hexdigest(),
        "result": adjudication,
    }
    # 上游该子命令存在“阻断项写入 ok:false 但进程 rc=0”的历史行为，
    # 因此必须同时检查结构化结果，不能只信退出码。
    adjudication_blocked = (
        done.returncode != 0
        or not isinstance(adjudication, dict)
        or adjudication.get("ok") is not True
        or any(not v.get("notice") for v in adjudication.get("violations", [])))
    if adjudication_blocked:
        return 1, {"ok": False, "stage": "check-adjudication",
                   "rc": done.returncode,
                   "result": adjudication,
                   "stdout": done.stdout.decode("utf-8", "replace"),
                   "stderr": done.stderr.decode("utf-8", "replace"),
                   "gates": gate_results}

    # 2) check-verdict：block 档拒签；downgrade 档允许但结论上限由上游决定。
    verdict_argv = ["check-verdict", str(state_path)]
    if args.assumptions:
        verdict_argv.extend(["--assumptions", str(args.assumptions)])
    if args.regression:
        verdict_argv.extend(["--regression", str(args.regression)])
    done = _run_script(root, "phase_gate.py", verdict_argv, cwd)
    verdict_check = _decode_json_output(done)
    gate_results["check_verdict"] = {
        "rc": done.returncode,
        "output_sha256": hashlib.sha256(done.stdout).hexdigest(),
        "result": verdict_check,
    }
    if done.returncode != 0 or not isinstance(verdict_check, dict) \
            or not verdict_check.get("verdict_allowed"):
        return 1, {"ok": False, "stage": "check-verdict", "rc": done.returncode,
                   "result": verdict_check,
                   "stdout": done.stdout.decode("utf-8", "replace"),
                   "stderr": done.stderr.decode("utf-8", "replace"),
                   "gates": gate_results}

    # 3) attack_coverage：强制真实执行；--enforce 沿用上游缺口退出码语义，
    #    但最终能否出具“通过”结论仍由 check-verdict 的上限与既有口径决定。
    coverage_argv = ["--ledger", str(ledger_path)]
    optional = {
        "--plan": args.plan,
        "--atk": args.atk,
        "--reviews": args.reviews,
        "--atk-prev": args.atk_prev,
        "--atk-absent-reason": args.atk_absent_reason,
        "--residual-declaration": args.residual_declaration,
        "--residual-note": args.residual_note,
        "--replay-note": args.replay_note,
        "--evidence-root": args.evidence_root,
    }
    for flag, value in optional.items():
        if value:
            coverage_argv.extend([flag, str(value)])
    if args.enforce_attack_coverage:
        coverage_argv.append("--enforce")
    done = _run_script(root, "attack_coverage.py", coverage_argv, cwd)
    coverage = _decode_json_output(done)
    gate_results["attack_coverage"] = {
        "rc": done.returncode,
        "output_sha256": hashlib.sha256(done.stdout).hexdigest(),
        "result": coverage,
    }
    if done.returncode != 0:
        return 1, {"ok": False, "stage": "attack_coverage", "rc": done.returncode,
                   "stdout": done.stdout.decode("utf-8", "replace"),
                   "stderr": done.stderr.decode("utf-8", "replace"),
                   "gates": gate_results}
    if not isinstance(coverage, dict):
        return 1, {"ok": False, "stage": "attack_coverage",
                   "errors": ["无法解析 attack_coverage 输出"], "gates": gate_results}

    anchored_level, anchor_source, anchor_errors = _anchor_level(state)
    requested = (args.trust_level or anchored_level).upper()
    if requested not in {"L0", "L1", "L2"}:
        return 2, {"ok": False, "stage": "trust_level",
                   "errors": [f"非法 trust_level: {requested}"]}
    level_order = {"L0": 0, "L1": 1, "L2": 2}
    if requested != anchored_level:
        # 自报只能降级披露（例如 L2 锚点下本次按 L1 披露），不能升格。
        if level_order[requested] > level_order[anchored_level]:
            return 2, {"ok": False, "stage": "trust_level",
                       "errors": [f"trust_level {requested} 高于带外锚点 "
                                  f"{anchored_level}({anchor_source})；anchor_invalid"]}
    level = requested
    evidence = _evidence(level, args.approver, args.approver_evidence,
                         args.signature_token)

    try:
        phase_state = json.loads(state_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return 2, {"ok": False, "stage": "inputs",
                   "errors": [f"无法读取 phase state：{type(exc).__name__}: {exc}"]}
    if not isinstance(phase_state, dict) or phase_state.get("mode") not in {
            "gated", "autonomous"}:
        return 2, {"ok": False, "stage": "inputs",
                   "errors": ["phase state 缺少合法 mode=gated|autonomous"]}
    session_fidelity = phase_state["mode"]
    context_status = _core_context_status(
        state, cwd, lock_report["core"]["actual"])

    findings = json.loads(findings_path.read_text(encoding="utf-8-sig"))
    if isinstance(findings, dict):
        findings = findings.get("findings") or findings.get("items") or []
    if not isinstance(findings, list):
        return 2, {"ok": False, "stage": "findings", "errors": ["findings 必须是数组"]}

    upstream_ceiling = verdict_check.get("phase_ceiling")
    coverage_ceiling = coverage.get("verdict_ceiling")
    ceiling = _strictest_ceiling(upstream_ceiling, coverage_ceiling)
    if level in {"L0", "L1"}:
        verified = False
        conclusion_ceiling = "待核实"
    else:
        # L2 也不能越过上游 block/downgrade：只有 verdict_allowed、两个
        # 新鲜结论都允许“通过”、且本次 core 已完整交付时才可 verified。
        # 最后一项是 A6.1 对“有 grant 但注入失败”的要求，不是新增探索门禁；
        # 它不压低结论上限，也不代表模型读回。L0/L1 始终 false，grant 本身
        # 不会提升 verified（A6.5）。
        verified = (bool(verdict_check.get("verdict_allowed"))
                    and ceiling == "通过"
                    and context_status["status"] == "delivered_not_readback")
        conclusion_ceiling = ceiling or "待核实"

    sign_body = {
        "core_sha": lock_report["core"]["actual"],
        "wa_self_sha": lock_report["wa"]["actual"],
        "gate_output_sha256": {k: v["output_sha256"] for k, v in gate_results.items()},
        "gate_input_sha256": {
            "state": _sha256_file(state_path),
            "findings": _sha256_file(findings_path),
            "ledger": _sha256_file(ledger_path),
        },
        "approver_evidence": evidence,
        "session_fidelity": session_fidelity,
        "verified": verified,
        "trust_level": level,
        "anchor_source": anchor_source,
        "anchor_errors": anchor_errors,
        "core_context": context_status,
        "install_epoch": state.get("epoch"),
    }
    if level == "L2":
        trusted, reason = _l2_verify(state, evidence, sign_body)
        evidence["trusted"] = trusted
        evidence["verification"] = reason
        sign_body["approver_evidence"] = evidence
        if not trusted:
            return 1, {"ok": False, "stage": "l2_verification",
                       "errors": [f"L2 验签不成立：{reason}；不得提升 verified"],
                       "gates": gate_results}
    sign_digest = hashlib.sha256(
        json.dumps(sign_body, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")).hexdigest()
    wa_sign = dict(sign_body, sign_digest=sign_digest,
                   signed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   signer="wa-verdict-v1")

    # §5 字段分层定义：顶层只承载判定语义（verified / 结论上限），
    # 其余随档位派生字段（trust_level / approver_evidence / anchor_*）
    # 一律归 wa_sign 聚合，避免"顶层 vs 聚合内部"边界模糊导致派生字段
    # 持续漂进顶层（anchor_source/anchor_errors 不是孤例）。
    payload = {
        "schema": "wa-signed-findings/1",
        "findings": findings,
        "verified": verified,
        "结论上限": conclusion_ceiling,
        "session_fidelity": sign_body["session_fidelity"],
        "core_context": context_status,
        "disclosures": ([context_status["code"]] if context_status["code"] else []),
        "gate_results": {
            name: {"rc": item["rc"], "result": item["result"]}
            for name, item in gate_results.items()
        },
        "verdict_check": verdict_check,
        "attack_coverage": coverage,
        "wa_sign": wa_sign,
    }
    _atomic_write_json(out_path, payload)
    return 0, {"ok": True, "out": str(out_path), "verified": verified,
               "结论上限": conclusion_ceiling, "trust_level": level,
               "wa_sign": wa_sign}
