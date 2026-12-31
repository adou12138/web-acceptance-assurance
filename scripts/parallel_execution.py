#!/usr/bin/env python3
"""执行阶段安全并发控制器（LH-PARALLEL-01；单主控、多条受限执行线）。

本模块只做确定性冲突检查、派发与收回，不理解业务语义：
- `batch` 是当前可执行批次（`build_batch_plan()["batches"][0]` 或直接传入条目 ID 列表）；
- `bindings` 是主控按真实条目 ID 绑定的本轮临时执行信息（不修改原用例/台账 schema）；
- `perform(entry_id, binding, evidence_dir)` 是宿主可信动作回调，必须在工作线程内独立
  创建并销毁浏览器驱动/上下文，不得跨线程共享同步 Playwright 对象；返回结构化结果；
- `on_result(record)` 仅在主线程按完成顺序串行调用，用于处理证据与停机信号，不得在
  worker 中写共享台账、阶段状态或裁决。

binding 字段（缺任何必需项都不默认放行）：
    authorized:     严格 bool；True=本轮明确授权，False=未授权，缺失/非 bool 拒绝执行
    side_effect:    "readonly" | "write"；其他或缺失一律按未知副作用拒绝执行
    isolation:      True=已确认独立上下文/存储/会话；False/None=隔离未知（只能独占串行）；
                    非 bool 拒绝执行
    resources:      完整资源键集合（非空字符串列表）；规范化（NFKC、裁剪折叠空白、
                    大小写折叠）后按集合交集判冲突，任何共享单键都不得重叠；主控仍须
                    主动声明完整资源（含账号/会话/对象/租户配额/证据输出等）
    depends_on:     依赖条目 ID 列表；依赖必须是本批次条目，且前置真实 completed 才放行
    write_scope:    side_effect="write" 必填，非空字符串或字符串列表；每一项都按 resource
                    键同口径规范化（NFKC/去空白/折叠空白/大小写折叠），并合并进占用、
                    冲突与冻结集合；含非法/空键（含混杂在合法键中）拒绝执行，不静默丢弃

perform 返回值契约（执行完成不等于验证通过，本模块不写 verdict/PASS/FAIL 裁决）：
    返回 dict；必须携带 `item_id` 且等于当前条目 ID（缺 item_id 按 rejected/identity_missing
    拒绝，绝不释放依赖后继）；若带 entry_id 也必须等于当前条目 ID；status 取 "completed"
    （动作完成且结果已知）或 "failed"（动作失败且结果已知）；其他/缺失按 unknown 处理；
    `result_unknown: true` / `side_effect_pending: true` 触发安全联锁停机。
    证据路径（evidence）必须是字符串或字符串列表，启用 evidence_root 时必须位于本条目
    专属证据目录内；evidence_id 重复视为覆盖并拒绝。

返回 summary（schema=parallel-execution/1）：
    entries / dispatched / order / results / not_executed / stopped / halt /
    frozen_resources / controller_errors。未执行项均带 reason；逐项记录含 resources、
    write_scope 与合并后的 conflict_keys，便于追溯占用/冲突/冻结集合。

边界：只支持本地宿主显式传入容量与可信回调；不自动跨批次、不自动重试、不承诺任意宿主
自动并行，也不把普通浏览器单页驱动当作两个隔离上下文。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

SCHEMA = "parallel-execution/1"
TOOL_VERSION = "parallel-execution/1.0"
READONLY = "readonly"
WRITE = "write"
SAFE_EVIDENCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def normalize_resource_key(key):
    """规范化资源键：NFKC + 去首尾空白 + 折叠内部空白 + 大小写折叠；空键非法。"""
    if not isinstance(key, str):
        raise ValueError("资源键必须是字符串")
    text = unicodedata.normalize("NFKC", key).strip()
    if not text:
        raise ValueError("资源键不能为空")
    text = " ".join(text.split()).casefold()
    if not text:
        raise ValueError("资源键不能为空")
    return text


def _extract_entries(batch):
    """仅提取当前可执行批次的条目 ID；plan 只取第一段 batches[0]，不从 blocked 或 bindings 扩充。"""
    if isinstance(batch, dict):
        if batch.get("schema") == "batch-plan/1" or "batches" in batch:
            batches = batch.get("batches")
            if not isinstance(batches, list):
                raise ValueError("batch.batches 必须是数组")
            raw = batches[0] if batches else []
        elif "entries" in batch:
            raw = batch.get("entries")
        elif "ids" in batch:
            raw = batch.get("ids")
        else:
            raise ValueError("无法从 batch 对象提取批次条目（需要 batches/entries/ids）")
        if not isinstance(raw, (list, tuple)):
            raise ValueError("批次条目必须是数组")
    elif isinstance(batch, (list, tuple)):
        raw = batch
    else:
        raise ValueError("batch 必须是批次计划对象或条目数组")
    entries, seen = [], set()
    for item in raw:
        if isinstance(item, str):
            ident = item
        elif isinstance(item, dict):
            ident = item.get("id")
        else:
            ident = None
        if not isinstance(ident, str) or not ident or ident != ident.strip() or any(
                ord(ch) < 32 for ch in ident):
            raise ValueError(f"非法条目 ID：{item!r}")
        if ident in seen:
            raise ValueError(f"重复条目 ID，任何动作前拒绝：{ident}")
        seen.add(ident)
        entries.append(ident)
    return entries


def _invalid(reason, detail="", raw=None, side_effect=None, resources=None):
    return {"valid": False, "reason": reason, "detail": detail, "raw": raw,
            "side_effect": side_effect, "resources": tuple(resources or ()),
            "depends_on": (), "exclusive": False, "write_scope": (),
            "conflict_keys": tuple(resources or ())}


def _normalize_binding(ident, binding):
    if not isinstance(binding, dict):
        return _invalid("missing_binding", "绑定的本轮临时执行信息必须为对象")
    side = binding.get("side_effect")
    side_norm = side if side in (READONLY, WRITE) else None
    # 先归一已有资源便于失败记录保留（非法资源不进入冲突集合）
    raw_resources = binding.get("resources")
    resources = ()
    if isinstance(raw_resources, (list, tuple, set, frozenset)):
        try:
            resources = tuple(dict.fromkeys(normalize_resource_key(k) for k in raw_resources))
        except ValueError:
            resources = ()

    if "authorized" not in binding or binding.get("authorized") is None:
        return _invalid("missing_authorization", "缺少明确授权 authorized", binding, side_norm, resources)
    if not isinstance(binding.get("authorized"), bool):
        return _invalid("invalid_boolean", "authorized 必须是严格布尔值", binding, side_norm, resources)
    if binding.get("authorized") is not True:
        return _invalid("unauthorized", "本轮未授权执行", binding, side_norm, resources)

    if side is None:
        return _invalid("unknown_side_effect", "未声明动作副作用", binding, None, resources)
    if side not in (READONLY, WRITE):
        return _invalid("unknown_side_effect", f"未知副作用：{side!r}", binding, None, resources)

    isolation_raw = binding.get("isolation", None) if "isolation" in binding else None
    if isolation_raw is True:
        exclusive = False
    elif isolation_raw is False or isolation_raw is None:
        # 授权明确的只读/写但隔离未知：允许执行但只能独占串行，不得与其他条目重叠
        exclusive = True
    else:
        return _invalid("invalid_boolean", "isolation 必须是严格布尔值；未知请缺省或 false",
                        binding, side, resources)

    if raw_resources is None:
        return _invalid("missing_resources", "缺少完整资源键集合 resources", binding, side, resources)
    if not isinstance(raw_resources, (list, tuple, set, frozenset)):
        return _invalid("invalid_resources", "resources 必须是资源键数组", binding, side, resources)
    if not resources:
        return _invalid("invalid_resources", "resources 不能为空或含空键", binding, side, resources)

    deps_raw = binding.get("depends_on", [])
    if deps_raw is None:
        deps_raw = []
    if not isinstance(deps_raw, (list, tuple)):
        return _invalid("invalid_depends_on", "depends_on 必须是条目 ID 数组", binding, side, resources)
    deps = []
    for dep in deps_raw:
        if not isinstance(dep, str) or not dep or dep != dep.strip():
            return _invalid("invalid_depends_on", "depends_on 含非法条目 ID", binding, side, resources)
        if dep not in deps:
            deps.append(dep)

    write_scope = ()
    if side == WRITE:
        raw_scope = binding.get("write_scope")
        if isinstance(raw_scope, str):
            scope_items = [raw_scope]
        elif isinstance(raw_scope, (list, tuple)):
            scope_items = list(raw_scope)
        else:
            return _invalid("write_scope_unclear", "写操作缺少明确的 write_scope", binding, side, resources)
        cleaned, invalid_scope = [], False
        for entry in scope_items:
            if not isinstance(entry, str):
                invalid_scope = True
                continue
            try:
                cleaned.append(normalize_resource_key(entry))
            except ValueError:
                invalid_scope = True
        if invalid_scope:
            if not cleaned:
                return _invalid("write_scope_unclear", "write_scope 为空或仅有空白",
                                binding, side, resources)
            return _invalid("invalid_write_scope", "write_scope 含非法或空键，拒绝静默丢弃",
                            binding, side, resources)
        if not cleaned:
            return _invalid("write_scope_unclear", "write_scope 为空或仅有空白",
                            binding, side, resources)
        write_scope = tuple(dict.fromkeys(cleaned))

    conflict_keys = tuple(sorted(set(resources) | set(write_scope)))
    return {"valid": True, "reason": "", "detail": "", "raw": binding,
            "side_effect": side, "resources": resources, "depends_on": tuple(deps),
            "exclusive": exclusive, "write_scope": write_scope,
            "conflict_keys": conflict_keys}


def _cycle_nodes(nodes, deps):
    """返回位于依赖环中的节点集合（含自环）。"""
    color = {node: 0 for node in nodes}
    stack = []
    cycles = set()

    def visit(node):
        color[node] = 1
        stack.append(node)
        for dep in deps.get(node, ()):
            if dep not in color:
                continue
            if color[dep] == 0:
                visit(dep)
            elif color[dep] == 1:
                idx = stack.index(dep)
                cycles.update(stack[idx:])
        stack.pop()
        color[node] = 2

    for node in nodes:
        if color[node] == 0:
            visit(node)
    return cycles


def _base_record(ident, status, reason="", *, info=None, **extra):
    record = {
        "item_id": ident,
        "status": status,
        "reason": reason,
        "result": None,
        "side_effect": (info or {}).get("side_effect"),
        "resources": list((info or {}).get("resources") or ()),
        "write_scope": list((info or {}).get("write_scope") or ()),
        "conflict_keys": list((info or {}).get("conflict_keys") or ()),
        "evidence_dir": None,
        "exclusive": bool((info or {}).get("exclusive")),
        "completion_index": None,
        "worker_finished": False,
    }
    record.update(extra)
    return record


def _normalize_scope_list(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ValueError("frozen_resources 必须是字符串或数组")
    out = []
    for item in value:
        out.append(normalize_resource_key(item))
    return out


def _binding_sig(raw):
    try:
        return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True,
                                         default=str).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        return hashlib.sha256(repr(raw).encode("utf-8")).hexdigest()


def _load_resume_log(path):
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        payload = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"resume_log 不可读或损坏：{p}（{exc}）") from exc
    if not isinstance(payload, dict) or payload.get("schema") != "parallel-resume/1":
        raise ValueError(f"resume_log schema 不受支持：{p}")
    return payload


def _save_resume_log(path, entries, results, frozen, halt, bindings):
    if not path:
        return
    records = {}
    for ident in entries:
        rec = results.get(ident)
        if not isinstance(rec, dict):
            continue
        status = rec.get("status")
        # 只持久化影响续跑的终态/未知态；not_executed/timeout 下次仍按原闸门重算。
        if status not in {"completed", "failed", "unknown", "rejected"}:
            continue
        records[ident] = {"status": status, "reason": rec.get("reason") or "",
                          "detail": rec.get("detail") or "",
                          "resumed": bool(rec.get("resumed")),
                          "binding_sig": _binding_sig(bindings.get(ident))}
    payload = {"schema": "parallel-resume/1", "records": records,
               "frozen": sorted(frozen), "halt": halt}
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)


def run_ready(batch, bindings, perform, *, capacity=1, on_result=None,
              evidence_root=None, timeout=None, resume_log=None):
    """在当前可执行批次内按原优先级做受限并发派发与收回。

    capacity 默认 1；主控确认宿主有多路隔离上下文且授权/预算允许时主动传入更大容量
    （取宿主可用上下文、授权额度、剩余预算等上限中的小值）。timeout 为单项等待上限
    （秒），超时仅停止派发并冻结资源，仍会等待已提交工作线程真实结束才返回。
    """
    if not isinstance(bindings, dict):
        raise ValueError("bindings 必须是条目 ID -> 绑定信息 的映射")
    if not callable(perform):
        raise ValueError("perform 必须是可调用动作回调")
    if on_result is not None and not callable(on_result):
        raise ValueError("on_result 必须可调用或为 None")
    if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
        raise ValueError("capacity 必须为正整数")
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout 必须为正数或 None")

    entries = _extract_entries(batch)
    root = Path(evidence_root) if evidence_root is not None else None
    if root is not None:
        for ident in entries:
            if not SAFE_EVIDENCE_ID.match(ident) or ident in (".", ".."):
                raise ValueError(f"条目 ID 不能安全绑定证据目录：{ident!r}")
        root.mkdir(parents=True, exist_ok=True)

    batch_set = set(entries)
    states = {}
    results = {}
    for ident in entries:
        if ident not in bindings:
            info = _invalid("missing_binding", "未绑定本轮临时执行信息")
        else:
            info = _normalize_binding(ident, bindings.get(ident))
        states[ident] = info
        if not info["valid"]:
            results[ident] = _base_record(ident, "not_executed", info["reason"], info=info,
                                          detail=info["detail"])

    # 依赖校验：未知依赖（含绑定里存在但不在批次内的 ID）/ 环
    for ident in entries:
        info = states[ident]
        if not info["valid"]:
            continue
        unknown = [d for d in info["depends_on"] if d not in batch_set]
        if unknown:
            results[ident] = _base_record(
                ident, "not_executed", "unknown_dependency", info=info,
                detail=f"依赖不在当前可执行批次内：{unknown}")
    cycle_candidates = [ident for ident in entries if ident not in results]
    deps_map = {ident: tuple(d for d in states[ident]["depends_on"] if d in batch_set)
                for ident in cycle_candidates}
    for ident in _cycle_nodes(cycle_candidates, deps_map):
        results[ident] = _base_record(ident, "not_executed", "dependency_cycle",
                                      info=states[ident], detail="依赖成环")

    order = []
    dispatched = []
    frozen = set()
    reserved = set()
    active_ids = set()
    futures = {}
    dispatched_set = set()
    stop_dispatch = False
    halt = None
    controller_errors = []
    seen_evidence_ids = set()
    seq_lock = threading.Lock()
    seq_counter = [0]

    # 进程重启恢复：复用原绑定签名、终态结果与冻结键；不重跑已完成/失败项，
    # 不重放 unknown 写入，且原安全联锁（halt/frozen）优先于任何新派发。
    prior = _load_resume_log(resume_log)
    prior_records = prior.get("records") or {}
    prior_frozen = prior.get("frozen") or []
    if prior_frozen:
        try:
            frozen.update(_normalize_scope_list(prior_frozen))
        except ValueError:
            pass
    if isinstance(prior.get("halt"), dict):
        stop_dispatch = True
        halt = dict(prior["halt"])
    for ident in entries:
        rec = prior_records.get(ident)
        if not isinstance(rec, dict):
            continue
        info = states[ident]
        if rec.get("binding_sig") != _binding_sig(bindings.get(ident)):
            results[ident] = _base_record(ident, "not_executed", "resume_binding_mismatch",
                                          info=info, detail="绑定与上一进程不一致，拒绝复用")
            stop_dispatch = True
            if halt is None:
                halt = {"reason": "resume_binding_mismatch", "trigger_id": ident}
            continue
        status = rec.get("status")
        if status in {"completed", "failed"}:
            restored = _base_record(ident, status, rec.get("reason") or "", info=info,
                                    detail=rec.get("detail") or "")
            restored["resumed"] = True
            results[ident] = restored
            order.append(ident)
            restored["completion_index"] = len(order)
        elif status in {"unknown", "rejected"}:
            restored = _base_record(ident, status, rec.get("reason") or "resumed_unknown",
                                    info=info, detail=rec.get("detail") or "")
            restored["resumed"] = True
            results[ident] = restored
            order.append(ident)
            restored["completion_index"] = len(order)
            if status == "unknown" or info["side_effect"] == WRITE:
                frozen.update(info["conflict_keys"])
            stop_dispatch = True
            if halt is None:
                halt = {"reason": f"resumed_unresolved_write:{restored['reason']}",
                        "trigger_id": ident}

    def set_halt(reason, trigger_id):
        nonlocal stop_dispatch, halt
        stop_dispatch = True
        if halt is None:
            halt = {"reason": str(reason), "trigger_id": trigger_id}

    def settle_dependencies():
        changed = True
        while changed:
            changed = False
            for ident in entries:
                if ident in results or ident not in states or not states[ident]["valid"]:
                    continue
                for dep in states[ident]["depends_on"]:
                    if dep in results and results[dep]["status"] != "completed":
                        results[ident] = _base_record(
                            ident, "not_executed", "dependency_failed",
                            info=states[ident],
                            detail=f"前置 {dep} 状态为 {results[dep]['status']}")
                        changed = True
                        break

    def validate_result_identity(raw, ident, info, evidence_dir):
        """返回拒绝原因或空串；不通过的结果不进入 on_result。"""
        if not isinstance(raw, dict):
            return ""
        if "item_id" not in raw or raw.get("item_id") is None:
            return "identity_missing"
        if raw.get("item_id") != ident:
            return "identity_mismatch"
        if "entry_id" in raw and raw.get("entry_id") != ident:
            return "identity_mismatch"
        if "evidence_id" in raw:
            ev_id = raw.get("evidence_id")
            if not isinstance(ev_id, str) or not ev_id.strip():
                return "evidence_identity_mismatch"
            if ev_id in seen_evidence_ids:
                return "evidence_overwrite"
        evidence = raw.get("evidence")
        if evidence is not None:
            paths = [evidence] if isinstance(evidence, str) else evidence
            if not isinstance(paths, (list, tuple)):
                return "evidence_identity_mismatch"
            if evidence_dir is not None:
                base = Path(evidence_dir).resolve()
                for item in paths:
                    if not isinstance(item, str) or not item.strip():
                        return "evidence_identity_mismatch"
                    try:
                        resolved = Path(item).resolve()
                    except OSError:
                        return "evidence_identity_mismatch"
                    if resolved != base and base not in resolved.parents:
                        return "evidence_identity_mismatch"
        return ""

    def build_record(ident, runinfo, wrapped, seq):
        info = runinfo["info"]
        evidence_dir = runinfo["evidence_dir"]
        extra = {
            "evidence_dir": str(evidence_dir) if evidence_dir is not None else None,
            "worker_finished": True,
        }
        if wrapped.get("kind") == "raised":
            reason = f"exception:{wrapped.get('error_type')}:{wrapped.get('error')}"
            return _base_record(ident, "error", reason, info=info, **extra), True
        raw = wrapped.get("value")
        if not isinstance(raw, dict):
            return _base_record(ident, "unknown", "invalid_return", info=info, result=raw, **extra), True
        rejected = validate_result_identity(raw, ident, info, evidence_dir)
        if rejected:
            if rejected != "evidence_overwrite" and "evidence_id" in raw:
                pass
            return _base_record(ident, "rejected", rejected, info=info, result=raw, **extra), False
        if isinstance(raw.get("evidence_id"), str) and raw["evidence_id"].strip():
            seen_evidence_ids.add(raw["evidence_id"])
        status_raw = raw.get("status")
        reason = ""
        if status_raw == "completed":
            status = "completed"
        elif status_raw == "failed":
            status = "failed"
            reason = str(raw.get("reason") or "failed")
        else:
            status = "unknown"
            reason = f"unknown_status:{status_raw!r}"
        if raw.get("result_unknown") is True:
            status, reason = "unknown", "result_unknown"
        if raw.get("side_effect_pending") is True:
            status, reason = "unknown", "side_effect_pending"
        rec = _base_record(ident, status, reason, info=info, result=raw, **extra)
        stop_signal = raw.get("stop") is True or raw.get("halt") is True
        if stop_signal:
            rec["_stop_reason"] = str(raw.get("reason") or "result_stop")
        if raw.get("side_effect_pending") is True or raw.get("result_unknown") is True:
            rec["_freeze"] = True
        return rec, True

    def process_record(ident, rec, raw_for_evidence_check=True):
        results[ident] = rec
        order.append(ident)
        rec["completion_index"] = len(order)
        info = states[ident]
        status = rec["status"]
        freeze = bool(rec.pop("_freeze", False))
        stop_reason = rec.pop("_stop_reason", None)
        if info["side_effect"] == WRITE and status not in ("completed", "failed"):
            freeze = True
        if freeze:
            frozen.update(info["conflict_keys"])
            set_halt(f"unresolved_write:{rec['reason']}", ident)
        if stop_reason:
            set_halt(stop_reason, ident)
        if status == "rejected":
            # 身份/证据错配结果不交给主线程证据处理回调
            return
        if on_result is None:
            return
        try:
            ret = on_result(rec)
        except Exception as exc:  # noqa: BLE001 - 宿主回调异常必须如实记录并停派
            controller_errors.append({"item_id": ident,
                                      "error": f"{type(exc).__name__}: {exc}"})
            set_halt(f"on_result_exception:{type(exc).__name__}", ident)
            rec["callback_error"] = f"{type(exc).__name__}: {exc}"
            return
        if ret is None:
            return
        if not isinstance(ret, dict):
            controller_errors.append({"item_id": ident, "error": "on_result 返回非对象"})
            set_halt("on_result_invalid_return", ident)
            return
        if "item_id" in ret and ret["item_id"] != ident:
            rec["status"] = "rejected"
            rec["reason"] = "on_result_identity_mismatch"
            return
        if "evidence_id" in ret:
            ev_id = ret.get("evidence_id")
            if not isinstance(ev_id, str) or not ev_id.strip() or ev_id in seen_evidence_ids:
                rec["status"] = "rejected"
                rec["reason"] = "evidence_overwrite"
                return
            seen_evidence_ids.add(ev_id)
        if ret.get("frozen_resources"):
            try:
                frozen.update(_normalize_scope_list(ret.get("frozen_resources")))
            except ValueError as exc:
                controller_errors.append({"item_id": ident, "error": str(exc)})
                set_halt("on_result_invalid_frozen_resources", ident)
        if (ret.get("stop") is True or ret.get("halt") is True
                or ret.get("side_effect_pending") is True or ret.get("result_unknown") is True):
            if ret.get("side_effect_pending") is True or (
                    ret.get("result_unknown") is True and info["side_effect"] == WRITE):
                frozen.update(info["conflict_keys"])
            set_halt(ret.get("reason") or "on_result_stop", ident)

    def worker(ident, binding_copy, evidence_dir):
        try:
            raw = perform(ident, binding_copy, evidence_dir)
            wrapped = {"kind": "returned", "value": raw}
        except BaseException as exc:  # noqa: BLE001 - 线程内异常转结果，不自动重试
            wrapped = {"kind": "raised", "error_type": type(exc).__name__, "error": str(exc)}
        with seq_lock:
            seq_counter[0] += 1
            seq = seq_counter[0]
        return seq, wrapped

    def submit_one(pool, ident):
        info = states[ident]
        evidence_dir = None
        if root is not None:
            evidence_dir = root / ident
            try:
                evidence_dir.mkdir()
            except FileExistsError:
                results[ident] = _base_record(
                    ident, "not_executed", "evidence_dir_exists", info=info,
                    detail="证据目录已存在，拒绝复用或覆盖")
                return False
            except OSError as exc:
                results[ident] = _base_record(
                    ident, "not_executed", "evidence_dir_error", info=info,
                    detail=str(exc))
                return False
        reserved.update(info["conflict_keys"])
        active_ids.add(ident)
        dispatched.append(ident)
        dispatched_set.add(ident)
        binding_copy = copy.deepcopy(info["raw"])
        runinfo = {"ident": ident, "info": info,
                   "evidence_dir": evidence_dir,
                   "started": time.monotonic(),
                   "deadline": (time.monotonic() + timeout) if timeout is not None else None,
                   "timed_out": False}
        try:
            future = pool.submit(worker, ident, binding_copy, evidence_dir)
        except Exception as exc:  # noqa: BLE001 - 提交失败如实记录，释放已占资源
            reserved.difference_update(info["conflict_keys"])
            active_ids.discard(ident)
            results[ident] = _base_record(ident, "error", f"submit_error:{type(exc).__name__}: {exc}",
                                          info=info)
            return False
        runinfo["future"] = future
        futures[future] = runinfo
        return True

    with ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="lh-parallel") as pool:
        while True:
            settle_dependencies()
            if not stop_dispatch:
                while len(active_ids) < capacity and not stop_dispatch:
                    if any(states[rid]["exclusive"] for rid in active_ids):
                        break
                    chosen = None
                    for ident in entries:
                        if ident in results or ident in active_ids or ident in dispatched_set:
                            continue
                        info = states[ident]
                        if not info["valid"]:
                            continue
                        deps = info["depends_on"]
                        if any(dep not in results or results[dep]["status"] != "completed"
                               for dep in deps):
                            continue
                        if info["conflict_keys"] and (set(info["conflict_keys"]) & (reserved | frozen)):
                            continue
                        if info["exclusive"] and active_ids:
                            continue
                        chosen = ident
                        break
                    if chosen is None:
                        break
                    if not submit_one(pool, chosen):
                        continue
            if not futures:
                settle_dependencies()
                break

            wait_timeout = None
            if timeout is not None:
                now = time.monotonic()
                deadlines = [ri["deadline"] for ri in futures.values() if not ri["timed_out"]]
                if deadlines:
                    wait_timeout = max(0.0, min(deadlines) - now)
            done, _ = wait(list(futures.keys()), timeout=wait_timeout,
                           return_when=FIRST_COMPLETED)
            if done:
                finished = []
                for future in done:
                    runinfo = futures.pop(future)
                    reserved.difference_update(runinfo["info"]["conflict_keys"])
                    active_ids.discard(runinfo["ident"])
                    try:
                        seq, wrapped = future.result()
                    except BaseException as exc:  # noqa: BLE001 - 理论上 worker 已捕获
                        seq = 10 ** 12
                        wrapped = {"kind": "raised", "error_type": type(exc).__name__,
                                   "error": str(exc)}
                    finished.append((seq, runinfo, wrapped))
                finished.sort(key=lambda row: row[0])
                for seq, runinfo, wrapped in finished:
                    ident = runinfo["ident"]
                    if runinfo["timed_out"]:
                        # 迟到完成：仅标记线程已真实收回，不把迟到返回改判成功、不重复回调
                        if ident in results:
                            results[ident]["worker_finished"] = True
                        continue
                    rec, deliver = build_record(ident, runinfo, wrapped, seq)
                    if deliver:
                        process_record(ident, rec)
                    else:
                        results[ident] = rec
                        order.append(ident)
                        rec["completion_index"] = len(order)
                        if states[ident]["side_effect"] == WRITE:
                            frozen.update(states[ident]["conflict_keys"])
                            set_halt(f"unresolved_write:{rec['reason']}", ident)

            if timeout is not None:
                now = time.monotonic()
                expired = [ri for ri in futures.values()
                           if not ri["timed_out"] and ri["deadline"] <= now]
                expired.sort(key=lambda ri: (ri["deadline"], entries.index(ri["ident"])))
                for runinfo in expired:
                    runinfo["timed_out"] = True
                    ident = runinfo["ident"]
                    active_ids.discard(ident)
                    info = runinfo["info"]
                    rec = _base_record(
                        ident, "timeout", f"timeout_after_{timeout}s", info=info,
                        evidence_dir=(str(runinfo["evidence_dir"])
                                      if runinfo["evidence_dir"] is not None else None),
                        worker_finished=False)
                    if info["side_effect"] == WRITE:
                        frozen.update(info["conflict_keys"])
                    set_halt("timeout", ident)
                    process_record(ident, rec)
        # ThreadPoolExecutor 上下文退出前已等待所有已提交动作结束；如仍有迟到完成记录标记
        for runinfo in futures.values():
            if runinfo["timed_out"]:
                ident = runinfo["ident"]
                if ident in results:
                    results[ident]["worker_finished"] = True

    settle_dependencies()
    for ident in entries:
        if ident in results:
            continue
        info = states[ident]
        if stop_dispatch and halt:
            reason = f"stopped:{halt['reason']}"
        else:
            reason = "not_dispatched"
        results[ident] = _base_record(ident, "not_executed", reason, info=info)

    ordered_results = {ident: results[ident] for ident in entries if ident in results}
    not_executed = {ident: rec["reason"] for ident, rec in ordered_results.items()
                    if rec["status"] == "not_executed"}
    _save_resume_log(resume_log, entries, ordered_results, frozen, halt, bindings)
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "capacity": capacity,
        "entries": entries,
        "dispatched": dispatched,
        "order": order,
        "results": ordered_results,
        "not_executed": not_executed,
        "stopped": bool(stop_dispatch),
        "halt": halt,
        "frozen_resources": sorted(frozen),
        "controller_errors": controller_errors,
        "resumed_from_log": bool(prior_records),
    }