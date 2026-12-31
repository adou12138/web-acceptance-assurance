#!/usr/bin/env python3
"""环境事实登记、受影响未执行用例查询与隔离条件核验（LH-EFF-R3 EFF-03/04/05）。

- 规则以（项目、环境、版本、对象类型、动作、适用初态、证据引用、确认状态）记录在独立 JSON 库中；
- 查询/预检只自动采纳：确认状态=confirmed、未过期、证据存在、无同键冲突、项目/环境/版本/动作/初态全部匹配的事实；
  过期、冲突、缺证据、跨项目、未确认事实只作为候选或跳过，不自动采纳；
- 缺外部知识库（business_knowledge/外部 KB）时本模块独立运行，不依赖网络或真实业务环境；
- 提供 `demo` 单命令：子进程登记事实后再以另一子进程查询受影响的未执行用例；
- `isolation-check` 按副作用与目标状态核验隔离对象、授权、清理方式：已发布卷禁删，仅保留隔离的已发布副本例外；
  普通删除优先未发布副本；条件不满足暂停；新增写入/越权走既有 scope_change；禁止自动复制、发布、改动原卷或历史结果。

退出码：0 成功；2 输入/路径/格式错误。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SCHEMA = "environment-facts/1"
QUERY_SCHEMA = "environment-facts-query/1"
ISOLATION_SCHEMA = "isolation-assessment/1"
TOOL_VERSION = "1.0"
CONFIRMATION = ("confirmed", "candidate")
PAUSE_CLAIMS = {
    "published_delete_forbidden",
    "original_survey_modification_forbidden",
    "history_results_modification_forbidden",
}
MATCH_FIELDS = ("project", "environment", "version", "object_type", "action", "initial_state")
GUARDRAILS = {
    "auto_copy": False,
    "auto_publish": False,
    "modify_original": False,
    "modify_history_results": False,
}


class FactError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code, message):
    raise FactError(code, message)


def _text(value, field, *, required=True, max_len=300):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            _fail("invalid_type", f"{field} 必须是非空字符串")
        return None
    if not isinstance(value, str):
        _fail("invalid_type", f"{field} 必须是字符串")
    text = value.strip()
    if len(text) > max_len or "\n" in text or "\r" in text:
        _fail("invalid_value", f"{field} 长度或字符非法")
    return text


def _now_ms(now_ms=None):
    if now_ms is None:
        return int(time.time() * 1000)
    if isinstance(now_ms, bool) or not isinstance(now_ms, (int, float)):
        _fail("invalid_type", "now_ms 必须是数字（模拟时钟毫秒）")
    return int(now_ms)


def _validate_store_path(store_path):
    path = Path(store_path)
    if path.exists() and not path.is_file():
        _fail("invalid_store_path", "事实库路径不是普通文件")
    if not path.parent.exists():
        _fail("invalid_store_path", "事实库所在目录不存在")
    return path


def _resolve_evidence(store_path, ref):
    candidates = []
    p = Path(ref)
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.append(Path(store_path).parent / p)
        candidates.append(Path.cwd() / p)
    for cand in candidates:
        if cand.is_file():
            return str(cand.resolve())
    return None


def _load_store(store_path):
    path = _validate_store_path(store_path)
    if not path.exists():
        return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "facts": []}
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        _fail("store_corrupt", f"事实库损坏或无法读取：{type(exc).__name__}")
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA or not isinstance(obj.get("facts"), list):
        _fail("store_corrupt", "事实库 schema 不匹配")
    for fact in obj["facts"]:
        if not isinstance(fact, dict) or not isinstance(fact.get("fact_id"), str) or not fact["fact_id"]:
            _fail("store_corrupt", "事实条目结构损坏")
    return obj


def _save_store(store_path, store):
    path = Path(store_path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    text = json.dumps(store, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def register_fact(store_path, *, project, environment, version, object_type,
                  action, initial_state, claim, guidance, evidence_refs=None,
                  confirmation_status="confirmed", expires_at_ms=None,
                  now_ms=None, source=None, fact_id=None):
    """登记一条环境事实；不要求证据当下存在，查询阶段会标记 missing_evidence 不采纳。"""
    store_path = _validate_store_path(store_path)
    now = _now_ms(now_ms)
    evidence_list = []
    if evidence_refs is not None:
        if isinstance(evidence_refs, str):
            evidence_refs = [evidence_refs]
        if not isinstance(evidence_refs, (list, tuple)):
            _fail("invalid_type", "evidence_refs 必须是字符串数组")
        for i, ref in enumerate(evidence_refs):
            evidence_list.append(_text(ref, f"evidence_refs[{i}]", max_len=400))
    if confirmation_status not in CONFIRMATION:
        _fail("invalid_value", f"confirmation_status 必须为 {CONFIRMATION} 之一")
    if expires_at_ms is not None:
        if isinstance(expires_at_ms, bool) or not isinstance(expires_at_ms, int):
            _fail("invalid_type", "expires_at_ms 必须是整数毫秒")
    fact = {
        "fact_id": _text(fact_id, "fact_id", required=False, max_len=80) or f"ENV-{uuid.uuid4().hex[:8]}",
        "project": _text(project, "project"),
        "environment": _text(environment, "environment"),
        "version": _text(version, "version"),
        "object_type": _text(object_type, "object_type"),
        "action": _text(action, "action"),
        "initial_state": _text(initial_state, "initial_state"),
        "claim": _text(claim, "claim", max_len=120),
        "guidance": _text(guidance, "guidance", max_len=500),
        "evidence_refs": evidence_list,
        "confirmation_status": confirmation_status,
        "expires_at_ms": expires_at_ms,
        "recorded_at_ms": now,
        "source": _text(source, "source", required=False, max_len=120),
    }
    with _StoreLock(store_path):
        store = _load_store(store_path)
        existing = next((f for f in store["facts"] if f["fact_id"] == fact["fact_id"]), None)
        if existing is not None:
            same = all(existing.get(k) == fact.get(k) for k in (
                "project", "environment", "version", "object_type", "action",
                "initial_state", "claim", "guidance", "evidence_refs",
                "confirmation_status", "expires_at_ms"))
            if not same:
                _fail("fact_conflict_overwrite", "同编号事实内容不同，拒绝覆盖")
            return {"ok": True, "schema": SCHEMA, "duplicate": True, "fact": existing}
        store["facts"].append(fact)
        _save_store(store_path, store)
    return {"ok": True, "schema": SCHEMA, "duplicate": False, "fact": fact,
            "candidates": to_relation_candidates([fact])}


class _StoreLock:
    def __init__(self, store_path, timeout=3.0):
        self.lock_path = Path(store_path).with_name(Path(store_path).name + ".lock")
        self.timeout = timeout
        self.fd = None

    def __enter__(self):
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, str(os.getpid()).encode("ascii", "replace"))
                return self
            except FileExistsError:
                if time.monotonic() > deadline:
                    _fail("concurrent_write", "事实库正被其他进程写入，拒绝并发覆盖")
                time.sleep(0.005)
            except OSError as exc:
                _fail("invalid_store_path", f"无法创建事实库锁：{type(exc).__name__}")

    def __exit__(self, exc_type, exc, tb):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        try:
            os.unlink(self.lock_path)
        except OSError:
            pass
        return False


def to_relation_candidates(facts):
    """复用 business_knowledge.discover_relations 的候选机制产出关系候选（不自动确认跨项目规则）。"""
    try:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import business_knowledge as bk
    except Exception:
        return []
    rows = []
    for fact in facts or []:
        if fact.get("confirmation_status") != "confirmed":
            continue
        rows.append({
            "object": fact["object_type"],
            "action": f"{fact['environment']}@{fact['version']} {fact['action']}",
            "entry": fact["project"],
            "condition": fact["initial_state"],
            "basis": "; ".join(fact.get("evidence_refs") or []) or "environment-fact",
            "confirmed": True,
            "checkable_result": fact["guidance"],
            "expected": fact["claim"],
        })
    if not rows:
        return []
    try:
        result = bk.discover_relations({"product_knowledge": rows})
    except Exception:
        return []
    candidates = result.get("relations") if isinstance(result, dict) else None
    return candidates if isinstance(candidates, list) else []


def _fact_state(fact, store_path, ctx, now_ms, conflict_ids):
    """返回 (valid, skip_reason)。"""
    if fact.get("confirmation_status") != "confirmed":
        return False, "unconfirmed"
    expires = fact.get("expires_at_ms")
    if isinstance(expires, int) and now_ms >= expires:
        return False, "expired"
    refs = fact.get("evidence_refs") or []
    if not refs or any(_resolve_evidence(store_path, ref) is None for ref in refs):
        return False, "missing_evidence"
    if fact.get("fact_id") in conflict_ids:
        return False, "conflict"
    for field in ("project", "environment", "version"):
        if fact.get(field) != ctx.get(field):
            if field == "project":
                return False, "cross_project"
            return False, f"{field}_mismatch"
    for field in ("object_type", "action", "initial_state"):
        expected = fact.get(field)
        actual = ctx.get(field)
        if expected != "*" and expected != actual:
            return False, f"{field}_mismatch"
    return True, None


def _normalize_ctx(defaults=None, overrides=None):
    ctx = {k: defaults.get(k) for k in MATCH_FIELDS} if isinstance(defaults, dict) else {k: None for k in MATCH_FIELDS}
    for k, v in (overrides or {}).items():
        if k in MATCH_FIELDS and v not in (None, ""):
            ctx[k] = v
    for k in MATCH_FIELDS:
        val = ctx.get(k)
        if isinstance(val, dict):
            val = val.get("action") or val.get("name") or json.dumps(val, ensure_ascii=False, sort_keys=True)
        if isinstance(val, list):
            val = ",".join(str(x) for x in val)
        if val is not None:
            val = str(val).strip() or None
        ctx[k] = val
    return ctx


def _task_context(task, defaults=None):
    fc = task.get("fact_context") if isinstance(task.get("fact_context"), dict) else {}
    overrides = dict(fc)
    for key, aliases in (
        ("project", ("project",)),
        ("environment", ("environment",)),
        ("version", ("version", "application_version")),
        ("object_type", ("object_type",)),
        ("action", ("action", "operation")),
        ("initial_state", ("initial_state", "state", "precondition")),
    ):
        if overrides.get(key) is None:
            for alias in aliases:
                if task.get(alias) not in (None, ""):
                    overrides[key] = task.get(alias)
                    break
    return _normalize_ctx(defaults, overrides)


def _is_executed(task):
    status = str(task.get("status") or "").strip().upper()
    if status in ("DONE", "PASS", "FAIL", "SKIPPED"):
        return True
    if str(task.get("disposition") or "").strip().lower() in ("done", "deferred"):
        return True
    return False


def _conflict_ids(facts):
    groups = {}
    for fact in facts:
        if fact.get("confirmation_status") != "confirmed":
            continue
        key = tuple(fact.get(k) for k in MATCH_FIELDS)
        groups.setdefault(key, set()).add(fact.get("claim"))
    conflicted_keys = {k for k, claims in groups.items() if len(claims) > 1}
    return {f["fact_id"] for f in facts
            if f.get("confirmation_status") == "confirmed"
            and tuple(f.get(k) for k in MATCH_FIELDS) in conflicted_keys}


def evaluate_facts(facts, store_path, ctx, now_ms):
    conflict_ids = _conflict_ids(facts)
    adopted, skipped = [], []
    for fact in facts:
        valid, reason = _fact_state(fact, store_path, ctx, now_ms, conflict_ids)
        if valid:
            adopted.append({
                "fact_id": fact["fact_id"], "project": fact["project"],
                "environment": fact["environment"], "version": fact["version"],
                "object_type": fact["object_type"], "action": fact["action"],
                "initial_state": fact["initial_state"], "claim": fact["claim"],
                "guidance": fact["guidance"], "evidence_refs": list(fact.get("evidence_refs") or []),
                "confirmation_status": fact["confirmation_status"],
            })
        elif reason not in ("cross_project",):
            # 只汇报与当前对象/动作/初态或项目相关的跳过项，避免无关事实噪声
            if (fact.get("object_type") in ("*", ctx.get("object_type"))
                    and fact.get("action") in ("*", ctx.get("action"))):
                skipped.append({"fact_id": fact["fact_id"], "reason": reason,
                                "claim": fact.get("claim")})
    return adopted, skipped


def query_facts(store_path, *, project=None, environment=None, version=None,
                object_type=None, action=None, initial_state=None, tasks=None,
                defaults=None, now_ms=None):
    store = _load_store(store_path)
    facts = store["facts"]
    now = _now_ms(now_ms)
    base_ctx = _normalize_ctx(defaults, {
        "project": project, "environment": environment, "version": version,
        "object_type": object_type, "action": action, "initial_state": initial_state,
    })
    result = {
        "ok": True, "schema": QUERY_SCHEMA, "tool_version": TOOL_VERSION,
        "store_fact_count": len(facts), "query": base_ctx,
        "adopted": [], "skipped": [], "affected_tasks": [],
        "unaffected_task_ids": [], "executed_task_ids": [],
        "paused_task_ids": [], "notes": [
            "仅 confirmed+未过期+证据存在+无冲突+全字段匹配的事实自动采纳；"
            "过期/冲突/缺证据/跨项目/未确认只跳过或作候选，不自动采纳",
            "缺外部知识库时本工具仍可独立运行",
        ],
    }
    if tasks is None:
        result["adopted"], result["skipped"] = evaluate_facts(facts, store_path, base_ctx, now)
        return result
    if isinstance(tasks, dict):
        tasks = tasks.get("tasks") or tasks.get("testcases") or []
    if not isinstance(tasks, list):
        _fail("invalid_type", "tasks 必须是任务数组或含 tasks/testcases 的对象")
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or task.get("case_id") or "").strip()
        if _is_executed(task):
            result["executed_task_ids"].append(tid)
            continue
        ctx = _task_context(task, defaults or {k: base_ctx.get(k) for k in MATCH_FIELDS
                                               if base_ctx.get(k) is not None})
        adopted, skipped = evaluate_facts(facts, store_path, ctx, now)
        if adopted:
            result["affected_tasks"].append({
                "task_id": tid, "context": ctx,
                "facts": [{"fact_id": f["fact_id"], "claim": f["claim"],
                           "guidance": f["guidance"], "evidence_refs": f["evidence_refs"]}
                          for f in adopted],
                "claims": sorted({f["claim"] for f in adopted}),
                "isolation_required": any(f["claim"] in PAUSE_CLAIMS or "forbidden" in f["claim"]
                                          for f in adopted),
            })
        else:
            result["unaffected_task_ids"].append(tid)
        for row in skipped:
            if row not in result["skipped"]:
                result["skipped"].append({**row, "task_id": tid})
    return result


def annotate_tasks(tasks, store_path, defaults=None, now_ms=None):
    """把环境事实预检接到任务池：仅命中相关剩余用例，命中禁删类事实且无隔离例外则暂停。"""
    result = query_facts(store_path, tasks=tasks, defaults=defaults, now_ms=now_ms)
    affected = {row["task_id"]: row for row in result["affected_tasks"]}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or task.get("case_id") or "").strip()
        row = affected.get(tid)
        if not row:
            continue
        task["fact_hints"] = row["facts"]
        task["isolation_required"] = row["isolation_required"]
        if row["isolation_required"] and task.get("isolation_exception") is not True:
            task["isolation_pending"] = True
            task["environment_fact_blocked"] = True
            if task.get("disposition") == "ready":
                task["disposition"] = "blocked"
            task["reason"] = ("环境事实命中：已发布卷禁止删除/改动原卷或历史结果；"
                              "需改用隔离对象并核实授权与清理方式，条件不满足暂停")
            result["paused_task_ids"].append(tid)
    return result


def assess_isolation(request):
    """按副作用和目标状态核验隔离对象、授权与清理方式；条件不满足暂停或走 scope_change。"""
    if not isinstance(request, dict):
        _fail("invalid_type", "隔离核验输入必须为 JSON 对象")
    action = _text(request.get("action"), "action", max_len=80).lower()
    obj = request.get("object")
    if not isinstance(obj, dict):
        _fail("invalid_type", "object 必须为对象")
    obj_id = _text(obj.get("id") or obj.get("object_id"), "object.id")
    state = str(obj.get("state") or "").strip().lower()
    published_field = obj.get("published")
    if published_field is not None and not isinstance(published_field, bool):
        _fail("invalid_type", "object.published 必须是布尔值")
    published = published_field is True or state in ("published", "已发布", "发布")
    isolated = obj.get("isolated") is True
    is_copy = obj.get("is_copy") is True or bool(obj.get("copy_of"))
    is_original = obj.get("is_original")
    if is_original is None:
        is_original = not isolated and not is_copy
    if not isinstance(is_original, bool):
        _fail("invalid_type", "object.is_original 必须是布尔值")
    has_responses = obj.get("has_responses") is True
    auth = request.get("authorization") if isinstance(request.get("authorization"), dict) else {}
    auth_decision = str(auth.get("decision") or "").strip().lower()
    cleanup = request.get("cleanup") if isinstance(request.get("cleanup"), dict) else {}
    cleanup_method = _text(cleanup.get("method"), "cleanup.method", required=False, max_len=300)
    cleanup_evidence = cleanup.get("evidence_refs") or []
    if isinstance(cleanup_evidence, str):
        cleanup_evidence = [cleanup_evidence]
    escalation = (request.get("requires_new_write") is True
                  or request.get("privilege_escalation") is True
                  or request.get("scope_change") is True
                  or auth_decision in ("scope_change", "escalate", "out_of_scope"))
    conflicts = []
    if isolated and is_original:
        conflicts.append("isolated_and_original_conflict")
    if is_copy and is_original:
        conflicts.append("copy_and_original_conflict")
    if published_field is True and state in ("draft", "未发布", "unpublished"):
        conflicts.append("published_flag_and_state_conflict")
    result = {
        "ok": True, "schema": ISOLATION_SCHEMA, "tool_version": TOOL_VERSION,
        "action": action, "object_id": obj_id,
        "object": {"published": published, "state": state or "unknown",
                   "isolated": isolated, "is_copy": is_copy,
                   "is_original": is_original, "has_responses": has_responses},
        "guardrails": dict(GUARDRAILS),
        "conflicts": conflicts, "auto_execute": False,
        "decision": "paused", "reasons": [], "recommended": None,
        "route": None, "forbidden_actions": [],
    }
    if escalation:
        result.update(
            decision="scope_change_required",
            reasons=["新增写入或越权不在原授权范围：走既有 scope_change，不自动扩权"],
            route="phase_gate.request_amendment(scope_change)",
            forbidden_actions=["auto_escalate", "auto_copy", "auto_publish", "modify_original"],
        )
        return result
    if conflicts:
        result.update(
            decision="paused_conflict",
            reasons=["隔离对象声明自相矛盾，冲突不自动执行"] + conflicts,
            recommended="人工核实对象身份与状态后再发 before",
            forbidden_actions=["auto_execute", "auto_copy", "auto_publish",
                               "modify_original", "modify_history_results"],
        )
        return result
    if auth_decision != "allowed":
        result.update(
            decision="paused",
            reasons=[f"授权未放行（{auth_decision or 'missing'}）：暂停相关项，不自动执行"],
            recommended="补齐授权或改走 scope_change",
            forbidden_actions=["execute_without_authorization"] + list(GUARDRAILS),
        )
        return result
    destructive = action in ("delete", "remove", "reorder", "move", "sort", "update", "edit")
    if published and (is_original or not isolated):
        result.update(
            decision="paused", isolation_required=True,
            reasons=["已发布原卷禁止删除/重排/改动：只保留隔离的已发布副本测试例外，禁止自动复制或发布"],
            recommended="使用未发布副本；如必须测试已发布态，另建隔离的已发布副本并核实授权与清理方式",
            forbidden_actions=["delete_published_original", "reorder_published_original",
                               "modify_original", "modify_history_results",
                               "auto_copy", "auto_publish"],
        )
        return result
    if published and isolated and is_copy and not is_original:
        if not cleanup_method:
            result.update(
                decision="paused",
                reasons=["隔离的已发布副本测试例外缺清理方式，暂停"],
                recommended="补充 cleanup.method 与证据",
                forbidden_actions=list(GUARDRAILS),
            )
            return result
        result.update(
            decision="allowed_isolated_published_exception",
            reasons=["对象是隔离的已发布副本（非原卷）、已获授权且登记清理方式，允许在该隔离对象上测试"],
            recommended="仅操作该隔离副本并留存前后证据；禁止改动原卷与历史结果",
            auto_execute=True, forbidden_actions=["modify_original", "modify_history_results",
                                                  "auto_copy", "auto_publish"],
        )
        return result
    if destructive:
        if has_responses:
            result.update(
                decision="paused",
                reasons=["对象含历史结果/答卷：禁止改动原卷或历史结果，改用未发布副本"],
                recommended="使用未发布副本并在副本上执行",
                forbidden_actions=["modify_original", "modify_history_results", "auto_copy"],
            )
            return result
        if not is_copy and not isolated and is_original and request.get("prefer_unpublished_copy") is not False:
            # 普通删除优先未发布副本：原对象为草稿/未发布时提示优先副本，但不自动复制
            result.update(
                decision="paused",
                reasons=["普通删除优先未发布副本；当前指向原对象，未提供未发布副本时暂停"],
                recommended="改用未发布副本（手动建立或由授权方提供），禁止自动复制",
                forbidden_actions=["delete_original_without_copy", "auto_copy"],
            )
            return result
        if not cleanup_method:
            result.update(
                decision="paused",
                reasons=["解除/删除操作缺清理方式说明，暂停"],
                recommended="补充 cleanup.method 与清理证据要求",
                forbidden_actions=list(GUARDRAILS),
            )
            return result
        result.update(
            decision="allowed_unpublished_copy",
            reasons=["未发布副本 + 已授权 + 清理方式明确：允许在该隔离对象上执行"],
            auto_execute=True, forbidden_actions=["modify_original", "modify_history_results",
                                                  "auto_copy", "auto_publish"],
        )
        return result
    if action == "publish" and is_original:
        result.update(
            decision="paused",
            reasons=["禁止自动发布原卷：发布动作仅可在隔离对象上经授权执行"],
            recommended="使用隔离副本并走 scope_change 授权",
            forbidden_actions=["auto_publish", "modify_original"],
        )
        return result
    result.update(
        decision="allowed",
        reasons=["只读或普通动作；已授权且不含越权写入"],
        auto_execute=True, forbidden_actions=list(GUARDRAILS),
    )
    return result


def _load_json_file(path):
    p = Path(path)
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        _fail("invalid_input", f"无法读取 JSON 文件 {p.name}: {type(exc).__name__}")


def run_demo(workdir=None):
    """一条命令演示：子进程登记 → 另一子进程查询受影响的未执行用例。"""
    base = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="env-facts-demo-"))
    base.mkdir(parents=True, exist_ok=True)
    store = base / "environment-facts.json"
    evidence = base / "evidence-published-delete-ban.txt"
    evidence.write_text("脱敏示例：已发布问卷删除按钮/AJAX 被拒绝，原卷与历史结果不可改动。\n", encoding="utf-8")
    tasks = {
        "tasks": [
            {"id": "TC-DONE", "status": "PASS", "disposition": "done",
             "project": "wjx", "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "delete", "initial_state": "published"},
            {"id": "TC-DELETE-PUBLISHED", "status": "pending", "disposition": "ready",
             "project": "wjx", "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "delete", "initial_state": "published"},
            {"id": "TC-REORDER-PUBLISHED", "status": "pending", "disposition": "ready",
             "project": "wjx", "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "reorder", "initial_state": "published"},
            {"id": "TC-OTHER-PROJECT", "status": "pending", "disposition": "ready",
             "project": "other-project", "environment": "test", "application_version": "v1.2.3",
             "object_type": "published_survey", "action": "delete", "initial_state": "published"},
        ]
    }
    tasks_path = base / "remaining-tasks.json"
    tasks_path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
    py = sys.executable
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    reg = subprocess.run(
        [py, str(Path(__file__).resolve()), "register", "--store", str(store),
         "--fact-id", "ENV-DEMO-PUBLISHED-DELETE", "--project", "wjx",
         "--environment", "test", "--version", "v1.2.3",
         "--object-type", "published_survey", "--action", "delete",
         "--initial-state", "published", "--claim", "published_delete_forbidden",
         "--guidance", "已发布问卷禁止删除/重排/改动原卷与历史结果；改用未发布副本或隔离的已发布副本",
         "--evidence", str(evidence), "--now-ms", "1000"],
        capture_output=True, text=True, encoding="utf-8", env=child_env)
    if reg.returncode != 0:
        return {"ok": False, "stage": "register", "returncode": reg.returncode,
                "stdout": reg.stdout, "stderr": reg.stderr}
    qry = subprocess.run(
        [py, str(Path(__file__).resolve()), "query", "--store", str(store),
         "--tasks", str(tasks_path), "--now-ms", "2000", "--apply-task-pool"],
        capture_output=True, text=True, encoding="utf-8", env=child_env)
    if qry.returncode != 0:
        return {"ok": False, "stage": "query", "returncode": qry.returncode,
                "stdout": qry.stdout, "stderr": qry.stderr}
    return {
        "ok": True, "schema": "environment-facts-demo/1",
        "workdir": str(base), "store": str(store),
        "register": json.loads(reg.stdout), "query": json.loads(qry.stdout),
        "note": "register 与 query 分别在独立子进程执行；仅相关未执行用例受影响，已完成与跨项目不命中",
    }


def _emit(obj, out=None):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text + "\n", encoding="utf-8")
    print(text)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="environment_facts.py",
        description="环境事实登记/受影响未执行用例查询/隔离条件核验（EFF-03/04/05）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_reg = sub.add_parser("register", help="登记一条环境事实")
    p_reg.add_argument("--store", required=True)
    p_reg.add_argument("--fact-id")
    p_reg.add_argument("--project", required=True)
    p_reg.add_argument("--environment", required=True)
    p_reg.add_argument("--version", required=True)
    p_reg.add_argument("--object-type", required=True)
    p_reg.add_argument("--action", required=True)
    p_reg.add_argument("--initial-state", required=True)
    p_reg.add_argument("--claim", required=True)
    p_reg.add_argument("--guidance", required=True)
    p_reg.add_argument("--evidence", action="append", default=[])
    p_reg.add_argument("--confirmation", default="confirmed", choices=list(CONFIRMATION))
    p_reg.add_argument("--expires-at-ms", type=int)
    p_reg.add_argument("--source")
    p_reg.add_argument("--now-ms", type=int)
    p_reg.add_argument("--out")

    p_q = sub.add_parser("query", help="查询受影响的未执行用例（过期/冲突/缺证据/跨项目不自动采纳）")
    p_q.add_argument("--store", required=True)
    p_q.add_argument("--projects", "--project", dest="project")
    p_q.add_argument("--environment")
    p_q.add_argument("--version")
    p_q.add_argument("--object-type")
    p_q.add_argument("--action")
    p_q.add_argument("--initial-state")
    p_q.add_argument("--defaults", help="默认查询上下文 JSON 字符串或文件")
    p_q.add_argument("--tasks", help="任务/用例池 JSON 文件（只查询未执行用例）")
    p_q.add_argument("--apply-task-pool", action="store_true",
                     help="按任务池预检口径标注并暂停命中禁删事实的相关项")
    p_q.add_argument("--now-ms", type=int)
    p_q.add_argument("--out")

    p_iso = sub.add_parser("isolation-check", help="按副作用/目标状态核验隔离对象、授权与清理方式")
    p_iso.add_argument("--input", required=True, help="隔离核验请求 JSON 文件或内联 JSON")
    p_iso.add_argument("--out")

    p_demo = sub.add_parser("demo", help="一条命令演示：子进程登记后跨进程查询受影响未执行用例")
    p_demo.add_argument("--workdir", help="演示目录（缺省使用临时目录）")
    p_demo.add_argument("--out")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "register":
            res = register_fact(
                args.store, project=args.project, environment=args.environment,
                version=args.version, object_type=args.object_type,
                action=args.action, initial_state=args.initial_state,
                claim=args.claim, guidance=args.guidance,
                evidence_refs=args.evidence or None,
                confirmation_status=args.confirmation,
                expires_at_ms=args.expires_at_ms, now_ms=args.now_ms,
                source=args.source, fact_id=args.fact_id)
        elif args.cmd == "query":
            defaults = None
            if args.defaults:
                defaults = (_load_json_file(args.defaults) if Path(args.defaults).is_file()
                            else json.loads(args.defaults))
            tasks = _load_json_file(args.tasks) if args.tasks else None
            if args.apply_task_pool and tasks is not None:
                task_list = tasks.get("tasks") if isinstance(tasks, dict) else tasks
                res = annotate_tasks(task_list, args.store, defaults=defaults, now_ms=args.now_ms)
            else:
                res = query_facts(
                    args.store, project=args.project, environment=args.environment,
                    version=args.version, object_type=args.object_type,
                    action=args.action, initial_state=args.initial_state,
                    tasks=tasks, defaults=defaults, now_ms=args.now_ms)
        elif args.cmd == "isolation-check":
            raw = args.input
            if Path(raw).is_file():
                request = _load_json_file(raw)
            else:
                request = json.loads(raw)
            res = assess_isolation(request)
        else:
            res = run_demo(args.workdir)
    except FactError as exc:
        _emit({"ok": False, "error": exc.code, "message": exc.message},
              getattr(args, "out", None))
        return 2
    except (ValueError, OSError, TypeError, KeyError, json.JSONDecodeError) as exc:
        _emit({"ok": False, "error": "invalid_input", "message": f"{type(exc).__name__}: {exc}"})
        return 2
    _emit(res, getattr(args, "out", None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
