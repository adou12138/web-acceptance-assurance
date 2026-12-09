"""会话级激活与绑定。

安全边界：
- 只有宿主显式选择事件携带有效 grant 才输出正文；wa 不自行推断激活；
- grant 可伪造（同权限域），因此只用于决定是否输出，不提升 verified / 隔离等级；
- 绑定、幂等标记、期望值都在受管状态文件，不写全局人格载体；
- 可恢复异常 fail-open（空 stdout、exit 0）；状态不可写时优先留 FATAL。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

from . import guide, locks
from .paths import state_file

GRANT_VALUES = {"granted", "selected", "active", "true", "1"}
SUBAGENT_KEYS = ("agent_type", "subagent", "is_subagent", "subagent_type")


class RecoverableActivationError(ValueError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _envelope(content: bytes, event_name: str = "SessionStart") -> bytes:
    """与 adapters/workbuddy.yaml 的 activation_output_format 对齐。

    JSON 字符串由 json.dumps 转义，避免 70 KB 正文里的引号/换行破坏 hook 协议；
    宿主解析后放入模型上下文的是 content 原文（含 marker 与内容哈希）。
    """
    payload = {"hookSpecificOutput": {
        "hookEventName": event_name,
        "additionalContext": content.decode("utf-8")}}
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def valid_grant(event: dict[str, Any]) -> bool:
    if not isinstance(event, dict):
        return False
    grant = event.get("activation_grant", event.get("grant"))
    if isinstance(grant, dict):
        grant = grant.get("value") or grant.get("status")
    return isinstance(grant, str) and grant.strip().lower() in GRANT_VALUES


def is_subagent(event: dict[str, Any]) -> bool:
    if event.get("is_subagent") is True:
        return True
    for key in ("agent_type", "subagent_type"):
        value = str(event.get(key) or "").strip().lower()
        if value and value not in {"main", "main_agent", "root", "session"}:
            return True
    return bool(event.get("subagent")) and event.get("subagent") not in (False, "false", "")


def _binding_id(session: str, grant_id: str, core_sha: str) -> str:
    raw = "\0".join([session, grant_id, core_sha, guide.MARKER])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _read_state_for_activation(path: Path) -> dict[str, Any]:
    state, error = locks.read_state(path)
    if state is None:
        # 未 install 不应阻断方法论激活：建立最小运行态，但没有双锁期望值。
        if error == "install_missing":
            return {"schema": "wa-runtime-state/1", "epoch": None,
                    "bindings": [], "artifacts": [], "fatal_records": []}
        raise OSError(error or "state_invalid")
    return state


def _save_state(path: Path, state: dict[str, Any]) -> None:
    locks.atomic_write_state(path, state)


def _record_artifact(state: dict[str, Any], path: Path, digest: str) -> None:
    items = [x for x in state.get("artifacts", []) if x.get("path") != str(path)]
    items.append({"path": str(path), "sha256": digest, "created_at": _now(),
                  "complete": True})
    state["artifacts"] = items[-50:]


def activate(event: Any, host: dict[str, Any], root: Path,
             path: Path | None = None) -> tuple[int, bytes, bytes]:
    """串行化激活状态读改写；锁故障按系统性异常 fail-open + FATAL。"""
    path = path or state_file()
    try:
        with locks.state_lock(path):
            return _activate_locked(event, host, root, path)
    except OSError as exc:
        return 0, b"", (
            f"FATAL state_lock_unavailable: {type(exc).__name__}: {exc}\n"
        ).encode("utf-8")


def _activate_locked(event: Any, host: dict[str, Any], root: Path,
                     path: Path) -> tuple[int, bytes, bytes]:
    """返回 (exit_code, stdout_bytes, stderr_bytes)。永不因输入异常非零退出。"""
    try:
        if not isinstance(event, dict):
            raise RecoverableActivationError("hook input must be an object")
        if not valid_grant(event):
            return 0, b"", b""
        session = str(event.get("session_id") or "").strip()
        workspace = str(event.get("workspace") or event.get("cwd") or os.getcwd()).strip()
        if not session:
            raise RecoverableActivationError("session_id missing")
        # root 是 wa 所在的插件/方法论点，workspace 是被测业务项目；后者通常
        # 根本不包含 agents/ 或 scripts/。不得据此拒绝注入，也不向 A 层注入
        # --workspace 或改写调用方路径。是否注入只由明确 grant 决定。
        core_sha = guide.current_core_sha(root)
        grant_id = str(event.get("grant_id") or event.get("activation_grant") or "granted")
        binding_id = _binding_id(session, grant_id, core_sha)
        subagent_policy = str(host.get("subagent_policy") or "")
        if is_subagent(event):
            # 正面门禁：即使 grant 有效，子代理也只出索引，不灌 N×正文。
            return 0, _envelope(guide.render_list(root, core_sha)), b""

        try:
            state = _read_state_for_activation(path)
        except OSError as exc:
            # 系统性异常：优先追加 FATAL；失败则 stderr FATAL 前缀兜底。
            try:
                locks.append_fatal(path, f"activate state unavailable: {exc}")
            except Exception:
                return 0, b"", f"FATAL state_file_unreachable: {exc}\n".encode("utf-8")
            return 0, b"", b""

        bindings = state.setdefault("bindings", [])
        same_session = [b for b in bindings if b.get("session_id") == session]
        # session id 可能被宿主复用；workspace 变化视为新绑定，不能把 A 项目
        # 的交付/grant/幂等记录带到 B 项目。
        workspace_key = str(Path(workspace).expanduser().resolve())
        for old in same_session:
            if old.get("active"):
                try:
                    old_workspace = str(Path(str(old.get("workspace") or "")).resolve())
                except OSError:
                    old_workspace = str(old.get("workspace") or "")
                if old_workspace != workspace_key:
                    old["active"] = False
                    old["replaced_at"] = _now()
                    old["replacement_reason"] = "workspace_changed"
        active = [b for b in same_session if b.get("active")]
        persistence = str(host.get("injection_persistence") or "unverified")
        disclosures: list[str] = []
        replaced = False
        duplicate_call = False
        call_id = str(event.get("call_id") or "").strip()
        if not call_id:
            disclosures.append("call_id_missing")
        if persistence == "unverified":
            disclosures.append("persistence_unverified")

        if active and active[-1].get("binding_id") != binding_id:
            for old in active:
                old["active"] = False
                old["replaced_at"] = _now()
            replaced = True
            disclosures.append("grant_replaced")

        current = next((b for b in same_session
                         if b.get("binding_id") == binding_id and b.get("active")), None)
        if current is not None:
            if persistence == "accumulating" and not replaced:
                return 0, b"", b""
            if persistence == "ephemeral_per_call" and call_id:
                seen = current.setdefault("seen_call_ids", [])
                if call_id in seen:
                    duplicate_call = True
                    return 0, b"", b"call_id_duplicate\n"
                seen.append(call_id)
                current["seen_call_ids"] = seen[-200:]
            elif persistence == "unverified":
                # persistence_unverified 在进入绑定分支前统一披露，保证
                # 首次与第 N 次同内容输出字节稳定。
                pass

        if current is None:
            current = {
                "binding_id": binding_id, "session_id": session,
                "workspace": workspace, "core_context_sha": core_sha,
                "activation_grant": "present", "grant_trust": "L1_equivalent",
                "grant_source": event.get("grant_source") or host.get("activation_grant_source"),
                "grant_scope": event.get("grant_scope") or host.get("grant_scope"),
                "marker": guide.MARKER, "created_at": _now(), "active": True,
                "resumed_from": event.get("resumed_from"),
                "grant_inherited": bool(event.get("grant_inherited")),
                "seen_call_ids": [],
            }
            bindings.append(current)
            if persistence == "ephemeral_per_call" and call_id:
                current["seen_call_ids"].append(call_id)
        current["last_seen_at"] = _now()
        current["disclosures"] = sorted(set(disclosures))
        state["bindings"] = bindings[-500:]

        fidelity = str(host.get("injection_fidelity") or "full")
        resident = fidelity == "full"
        rendered = guide.render_required(root, core_sha, session_id=session,
                                         fidelity=fidelity)
        max_bytes = host.get("max_injection_bytes")
        # 切换判定按“最终 stdout 字节”还是“正文 bytes”？方案比较的是首次
        # 全量交付正文；envelope 转义会增加少量字节，因此先构造 envelope，
        # 以实际将写入 stdout 的总字节与上限比较，避免边界处被宿主截断。
        full_envelope = _envelope(rendered, str(event.get("hook_event_name")
                                                or "SessionStart"))
        use_artifact = (isinstance(max_bytes, int) and max_bytes > 0
                        and len(full_envelope) > max_bytes)
        if use_artifact:
            # (b) 的落盘对象是“渲染后产物（含 envelope）”：完整 JSON envelope
            # 原样写入 .json，哈希基准就是该文件的最终字节。
            artifact_envelope = _envelope(
                rendered, str(event.get("hook_event_name") or "SessionStart"))
            digest = hashlib.sha256(artifact_envelope).hexdigest()
            out_dir = path.parent / "artifacts"
            out_dir.mkdir(parents=True, exist_ok=True)
            safe_session = "".join(c if c.isalnum() or c in "-_." else "_"
                                   for c in session)[:80]
            artifact = out_dir / f"{digest[:16]}-{safe_session}.json"
            if artifact.exists() and artifact.read_bytes() != artifact_envelope:
                raise OSError(f"artifact 哈希前缀冲突或内容已变：{artifact}")
            if not artifact.exists():
                temp = artifact.with_suffix(".tmp")
                temp.write_bytes(artifact_envelope)
                os.replace(temp, artifact)
            _record_artifact(state, artifact, digest)
            current["last_delivery"] = {
                "mode": "artifact_only", "artifact": str(artifact),
                "artifact_sha256": digest,
                "hash_basis": "rendered_artifact_with_envelope_bytes",
                "artifact_complete": True,
                "injection_complete": False, "code": "core_context_incomplete",
                "resident_within_session": False,
                "resident_scope": "derived_from_artifact_only_fidelity",
                "persists_across_sessions": False,
            }
            disclosures.extend(["GUIDE_BUDGET_EXCEEDED", "core_context_incomplete",
                                "artifact_complete"])
            output = _envelope(
                (f"{guide.MARKER} core_sha256={core_sha} "
                 f"artifact_sha256={digest} artifact_complete=true\n"
                 f"GUIDE_BUDGET_EXCEEDED: 完整①②已落盘 {artifact}\n"
                 "请读取该文件全文；模型未实际收到全文，结论须披露 "
                 "core_context_incomplete。\n").encode("utf-8"))
        else:
            output = rendered
            stable_disclosures = sorted(set(disclosures) - {"grant_replaced"})
            if replaced:
                stable_disclosures.append("grant_replaced")
            if stable_disclosures:
                output += ("\n<!-- wa-disclosures: " +
                            ",".join(sorted(set(stable_disclosures))) + " -->\n").encode("utf-8")
            output = _envelope(output, str(event.get("hook_event_name") or "SessionStart"))
        if not use_artifact:
            delivery_digest = hashlib.sha256(output).hexdigest()
            current["last_delivery"] = {
                "mode": "stdout_full", "artifact_sha256": delivery_digest,
                "hash_basis": "final_stdout_envelope_bytes",
                "artifact_complete": True, "injection_complete": True,
                # CLI 只能确认已写 stdout，不能证明宿主模型已读；
                # 该派生值描述“同会话内预计驻留”，不是实测上下文。
                "resident_within_session": resident,
                "resident_scope": "derived_from_fidelity_not_context_readback",
                "persists_across_sessions": False,
            }
        try:
            _save_state(path, state)
        except OSError as exc:
            # 系统性异常：按 §4.1 不输出正文、不写绑定终态；优先留 FATAL。
            try:
                locks.append_fatal(path, f"activate state write failed: {exc}")
            except Exception:
                return 0, b"", (
                    f"FATAL state_file_unreachable: {type(exc).__name__}: {exc}\n"
                ).encode("utf-8")
            return 0, b"", f"FATAL activate_state_write_failed: {exc}\n".encode("utf-8")
        return 0, output, b""
    except RecoverableActivationError as exc:
        return 0, b"", f"wa activate: {exc}\n".encode("utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        try:
            locks.append_fatal(path, f"activate failure: {type(exc).__name__}: {exc}")
        except Exception:
            return 0, b"", f"FATAL state_file_unreachable: {type(exc).__name__}: {exc}\n".encode("utf-8")
        return 0, b"", b""
    except Exception as exc:  # hook 绝不能因未预期异常阻断宿主会话
        return 0, b"", f"wa activate recovered: {type(exc).__name__}: {exc}\n".encode("utf-8")
