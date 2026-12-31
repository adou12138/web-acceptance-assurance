#!/usr/bin/env python3
"""执行期止损与恢复守卫（execution-guard/1）。

用途（LH-EFF-R3 EFF-01/02/06）：
- `before`：在宿主实际派发浏览器/接口调用之前检查并落盘意图。检查内容包括：
  通道冻结/降级止损、离开编辑页的脏状态、写操作未知/已确认的禁止重放、路径与绑定校验。
- `record`：调用返回后记录确认、未知、超时、空返回、中断或业务等待 pending_verification，
  并记录独立只读读回结果、通道恢复确认、知识命中与前置返工事件。
- `resume`：跨进程恢复视图：列出未知项、禁止动作、下一步只读动作、独立可推进项与脱敏交接摘要。
- `summary`：按轮次汇总唯一事件的调用次数、重试、停派、恢复、等待（累计/区间并集/未知/跨夜单列）、
  前置返工与知识命中；只输出机器可读摘要，不改变任何交付成绩。

状态单独保存在轮次目录内的 `execution-guard.json`（版本化 schema，原子替换写入，单协调者锁）。
旧工作区缺少该文件时 `resume` 兼容返回 absent；已存在但损坏或错绑时拒绝放行写入，不自动重置。

退出码：0 表示命令执行成功（`before` 被策略阻断仍返回 0，以 JSON 的 allowed/status 为准）；
2 表示输入非法、状态损坏、绑定不一致、并发写冲突或敏感值被拒绝。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

SCHEMA = "execution-guard/1"
DECISION_SCHEMA = "execution-guard-decision/1"
RESUME_SCHEMA = "execution-guard-resume/1"
METRICS_SCHEMA = "execution-metrics/1"
TOOL_VERSION = "1.0"
STATE_FILENAME = "execution-guard.json"

ACTION_KINDS = ("readonly", "readback", "write", "navigation")
RECORD_KINDS = ("outcome", "recovery", "knowledge_hit", "rework")
OUTCOMES = (
    "ok", "timeout", "empty", "error", "unknown", "interrupted",
    "pending_verification", "confirmed_effect", "confirmed_not_applied",
    "unconfirmed", "recovered", "blocked",
)
PAGE_STATES = ("clean", "dirty", "unknown")
WRITE_GROUPS = ("create", "save", "publish", "delete", "reorder", "write")
CHANNEL_AFFECTING = ("readonly", "readback")

REASON_TEXT = {
    "channel_frozen": "同轮同通道同目标连续只读超时达上限，通道已冻结；须确认恢复后解除",
    "channel_degraded_readonly_only": "通道首次只读超时后仅允许一次有界只读诊断/重等，写与导航保持停派",
    "channel_diagnostic_in_flight": "通道首次只读超时后已有一项在途诊断：等待其记录结果，不得并行再派发只读/读回，写与导航保持停派",
    "duplicate_event_id": "重复 event_id 请求不得再次派发：同一意图只允许派发一次，重复调用按阻断处理",
    "dirty_state_paused": "编辑页存在未保存修改：暂停导航，不自动保存/丢弃/强关",
    "page_state_unknown": "编辑页脏状态未知：暂停导航，不自动保存/丢弃/强关",
    "write_unknown_readback_required": "同一用例/对象存在结果未知或未收尾的写入：禁止重放，先用独立只读通道读回",
    "write_already_confirmed_no_replay": "该写入/对象已确认生效：禁止重复新增或再次发布，转只读验证",
    "write_not_applied_needs_linked_attempt": "读回确认未生效：需带 retry_of 与恢复证据新建关联尝试",
    "state_corrupt": "守卫状态文件损坏",
    "binding_mismatch": "守卫状态绑定不一致",
    "sensitive_value_rejected": "输入包含敏感值模式或带查询参数的地址，拒绝落盘",
}

SENSITIVE_RE = re.compile(
    r"(?i)(?:^|[^a-z])pass(?:word|wd)?\s*[:：=]"
    r"|密码\s*[:：=]"
    r"|(?<![a-z])pwd\s*[:：=]"
    r"|(?<![a-z])(?:set-)?cookie\s*[:：=]"
    r"|(?<![a-z])cookie\s*[:：]\s*\S"
    r"|(?<![a-z])authorization\s*[:：]\s*\S"
    r"|(?<![a-z])(?:access_token|refresh_token|csrf_token|xsrf_token|token|sessionid|session_id|jsessionid)\s*[:：=]"
    r"|(?<![a-z])sid\s*[:：=]\s*\S"
    r"|raw[_-]?response|原始响应\s*[:：=]"
)
QUERY_URL_RE = re.compile(r"https?://[^\s]*\?[^\s]*", re.I)
CREDENTIAL_URL_RE = re.compile(r"https?://[^/\s@]+:[^/\s@]+@", re.I)
FIELD_RE = re.compile(r"^[^\r\n\x00-\x1f]{1,200}$")


class GuardError(ValueError):
    """守卫输入/状态/绑定错误；code 供机器判定。"""

    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def _fail(code, message):
    raise GuardError(code, message)


def _contains_sensitive(value):
    text = str(value or "")
    return bool(SENSITIVE_RE.search(text) or QUERY_URL_RE.search(text)
                or CREDENTIAL_URL_RE.search(text))


def _text(value, field, *, required=True, max_len=200):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            _fail("invalid_type", f"{field} 必须是非空字符串")
        return None
    if not isinstance(value, str):
        _fail("invalid_type", f"{field} 必须是字符串")
    text = value.strip()
    if len(text) > max_len or not FIELD_RE.match(text):
        _fail("invalid_value", f"{field} 长度或字符非法")
    if _contains_sensitive(text):
        _fail("sensitive_value_rejected", f"{field} 包含密码/Cookie/令牌/原始响应或带查询参数的地址")
    return text


def _enum(value, field, allowed, *, required=True):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            _fail("invalid_type", f"{field} 必须是 {allowed} 之一")
        return None
    if not isinstance(value, str):
        _fail("invalid_type", f"{field} 必须是字符串枚举")
    text = value.strip().lower()
    if text not in allowed:
        _fail("invalid_value", f"{field} 非法：{text!r}（允许 {allowed}）")
    return text


def _int_value(value, field, *, required=False, minimum=None):
    if value is None:
        if required:
            _fail("invalid_type", f"{field} 必须是非负整数")
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("invalid_type", f"{field} 必须是整数")
    if minimum is not None and value < minimum:
        _fail("invalid_value", f"{field} 不能小于 {minimum}")
    return value


def _bool_value(value, field):
    if value is None:
        return None
    if not isinstance(value, bool):
        _fail("invalid_type", f"{field} 必须是布尔值")
    return value


def _evidence(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        _fail("invalid_type", "evidence 必须是字符串数组")
    out = []
    for i, item in enumerate(value):
        text = _text(item, f"evidence[{i}]", max_len=400)
        if text not in out:
            out.append(text)
    return out


def _safe_for_handoff(value):
    """交接白名单输出前的兜底：字符串含敏感模式或查询参数则丢弃。"""
    if isinstance(value, str):
        return None if _contains_sensitive(value) else value
    if isinstance(value, list):
        return [v for v in (_safe_for_handoff(x) for x in value) if v is not None]
    if isinstance(value, dict):
        return {k: _safe_for_handoff(v) for k, v in value.items()
                if str(k) not in ("password", "cookie", "token", "raw_response")}
    return value


def _now_ms(now_ms=None):
    if now_ms is None:
        return int(time.time() * 1000)
    if isinstance(now_ms, bool) or not isinstance(now_ms, (int, float)):
        _fail("invalid_type", "now_ms 必须是数字（模拟时钟毫秒）")
    return int(now_ms)


def _write_group(action, write_group):
    if write_group is not None:
        return _enum(write_group, "write_group", WRITE_GROUPS)
    low = str(action or "").lower()
    for key, words in (
        ("create", ("add", "create", "new", "新增", "创建", "复制副本")),
        ("publish", ("publish", "发布", "上线")),
        ("delete", ("delete", "remove", "删除", "清理")),
        ("reorder", ("reorder", "move", "重排", "排序", "移动")),
        ("save", ("save", "保存", "提交")),
    ):
        if any(word in low for word in words):
            return key
    return "write"


def _write_key(case_id, object_id, group):
    return f"{case_id}:{object_id or 'object'}:{group}"


BINDING_FIELDS = ("role_code", "login_status", "environment", "version", "object_id")


def _binding_of(ev):
    return {field: ev.get(field) for field in BINDING_FIELDS}


def _binding_matches(entry, readback_before):
    """读回必须与原写意图的绑定逐项完全一致（原先已知维度缺失或任一维度不同均不匹配）。"""
    original = entry.get("binding")
    if not isinstance(original, dict):
        original = {field: entry.get(field) for field in BINDING_FIELDS}
    for field in BINDING_FIELDS:
        if original.get(field) != readback_before.get(field):
            return False
    return True


def _record_request_conflict(ev, *, record_kind, round_id, target, browser_channel,
                             case_id, attempt_id, step_id, outcome, action_kind,
                             action_name, object_id, write_key, duration_ms,
                             wait_start_ms, wait_end_ms, cross_night, interrupted,
                             retry_of, evidence, knowledge_id, note):
    """幂等重复 record 的 event_id 冲突判定：同一 ID 不允许携带不同请求内容。"""
    kinds = {"outcome": "record", "recovery": "recovery",
             "knowledge_hit": "knowledge_hit", "rework": "rework"}
    if ev.get("kind") != kinds.get(record_kind):
        return True
    for field, value in (("round_id", round_id), ("target", target),
                         ("browser_channel", browser_channel),
                         ("case_id", case_id), ("attempt_id", attempt_id)):
        if ev.get(field) != value:
            return True
    expected_step = step_id or (f"recovery:{browser_channel}" if record_kind == "recovery" else None)
    if ev.get("step_id") != expected_step:
        return True
    expected_outcome = ("ok" if record_kind == "knowledge_hit"
                        else ("recovered" if record_kind == "recovery" else outcome))
    if ev.get("outcome") != expected_outcome:
        return True
    if ev.get("evidence") != list(evidence or []):
        return True
    for field, value in (("action_kind", action_kind), ("action", action_name),
                         ("object_id", object_id), ("write_key", write_key),
                         ("retry_of", retry_of)):
        if value is not None and ev.get(field) != value:
            return True
    if duration_ms is not None and ev.get("duration_ms") != duration_ms:
        return True
    if wait_start_ms is not None and ev.get("wait_start_ms") != wait_start_ms:
        return True
    if wait_end_ms is not None and ev.get("wait_end_ms") != wait_end_ms:
        return True
    if cross_night is not None and ev.get("cross_night") != cross_night:
        return True
    if interrupted is not None and ev.get("interrupted") != interrupted:
        return True
    if record_kind == "knowledge_hit" and ev.get("knowledge_id") != knowledge_id:
        return True
    if ev.get("note") != note:
        return True
    return False


def _validate_state_path(state_path):
    path = Path(state_path)
    if path.exists() and not path.is_file():
        _fail("invalid_state_path", f"守卫状态路径不是普通文件：{path.name}")
    if not path.parent.exists():
        _fail("invalid_state_path", "守卫状态所在轮次目录不存在")
    return path


def _state_dir_ok(state_path):
    return Path(state_path).parent


def _new_state(round_id, target):
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "round_id": round_id,
        "target": target,
        "seq": 0,
        "events": [],
    }


def _validate_events(events):
    seen = set()
    for index, ev in enumerate(events):
        if not isinstance(ev, dict):
            _fail("state_corrupt", f"events[{index}] 不是对象")
        if ev.get("seq") != index + 1:
            _fail("state_corrupt", f"events[{index}].seq 不连续")
        eid = ev.get("event_id")
        if not isinstance(eid, str) or not eid or eid in seen:
            _fail("state_corrupt", "事件编号缺失或重复")
        seen.add(eid)
        kind = ev.get("kind")
        if kind not in ("before", "record", "recovery", "knowledge_hit", "rework", "note"):
            _fail("state_corrupt", f"未知事件类型：{kind!r}")
        at = ev.get("at_ms")
        if isinstance(at, bool) or not isinstance(at, int):
            _fail("state_corrupt", "事件时间必须为整数毫秒")
        if ev.get("round_id") != ev.get("_seen_round", ev.get("round_id")):
            _fail("state_corrupt", "事件轮次不一致")
        if kind == "before":
            if ev.get("action_kind") not in ACTION_KINDS:
                _fail("state_corrupt", "before 事件 action_kind 非法")
            if ev.get("decision") not in ("allowed", "blocked"):
                _fail("state_corrupt", "before 事件 decision 非法")
            if not isinstance(ev.get("reason_codes"), list):
                _fail("state_corrupt", "before 事件 reason_codes 必须为数组")
            for field in ("browser_channel", "case_id", "attempt_id", "step_id", "action"):
                if not isinstance(ev.get(field), str) or not ev[field].strip():
                    _fail("state_corrupt", f"before 事件缺少 {field}")
        elif kind == "record":
            if ev.get("outcome") not in OUTCOMES:
                _fail("state_corrupt", "record 事件 outcome 非法")
            if ev.get("action_kind") not in ACTION_KINDS:
                _fail("state_corrupt", "record 事件 action_kind 非法")
            if not isinstance(ev.get("browser_channel"), str) or not ev["browser_channel"].strip():
                _fail("state_corrupt", "record 事件缺少 browser_channel")
            if not isinstance(ev.get("before_event"), str) or not ev["before_event"].strip():
                _fail("state_corrupt", "record 事件缺少 before_event")
        elif kind == "recovery":
            if ev.get("outcome") not in OUTCOMES:
                _fail("state_corrupt", "recovery 事件 outcome 非法")
            if not isinstance(ev.get("browser_channel"), str) or not ev["browser_channel"].strip():
                _fail("state_corrupt", "recovery 事件缺少 browser_channel")
            if not isinstance(ev.get("evidence"), list) or not ev["evidence"]:
                _fail("state_corrupt", "recovery 事件缺少确认恢复证据")
        elif kind == "knowledge_hit":
            if not isinstance(ev.get("knowledge_id"), str) or not ev["knowledge_id"].strip():
                _fail("state_corrupt", "knowledge_hit 事件缺少 knowledge_id")
        elif kind == "rework":
            if not isinstance(ev.get("step_id"), str) or not ev["step_id"].strip():
                _fail("state_corrupt", "rework 事件缺少 step_id")


def _validate_state(obj):
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        _fail("state_corrupt", "守卫状态 schema 不匹配或结构损坏")
    if not isinstance(obj.get("tool_version"), str) or not obj["tool_version"]:
        _fail("state_corrupt", "守卫状态缺少 tool_version")
    for field in ("round_id", "target"):
        if not isinstance(obj.get(field), str) or not obj[field].strip():
            _fail("state_corrupt", f"守卫状态缺少绑定字段 {field}")
    seq = obj.get("seq")
    events = obj.get("events")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0 or not isinstance(events, list):
        _fail("state_corrupt", "守卫状态 seq/events 非法")
    if len(events) != seq:
        _fail("state_corrupt", f"守卫状态事件计数不一致：seq={seq} events={len(events)}")
    _validate_events(events)
    for ev in events:
        if ev.get("round_id") != obj["round_id"] or ev.get("target") != obj["target"]:
            _fail("state_corrupt", "事件与轮次/目标绑定不一致")
    return obj


def _load_state(state_path):
    path = _validate_state_path(state_path)
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8-sig")
        obj = json.loads(raw)
    except (OSError, ValueError) as exc:
        _fail("state_corrupt", f"守卫状态文件无法读取或 JSON 损坏：{type(exc).__name__}")
    return _validate_state(obj)


def _save_state(state_path, state):
    path = Path(state_path)
    text = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class _StateLock:
    """批内单协调者互斥锁：原子独占创建锁文件，有界等待，不删除他人持有的锁。"""

    def __init__(self, state_path, timeout=3.0):
        self.lock_path = Path(state_path).with_name(Path(state_path).name + ".lock")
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
                    _fail("concurrent_write", "守卫状态正被其他进程写入，拒绝并发覆盖")
                time.sleep(0.005)
            except OSError as exc:
                _fail("invalid_state_path", f"无法创建守卫锁：{type(exc).__name__}")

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


def _check_binding(state, round_id=None, target=None):
    if state is None:
        return
    if round_id is not None and round_id != state["round_id"]:
        _fail("binding_mismatch", "轮次不一致：守卫状态只属于原轮次，不能跨轮次复用或放行")
    if target is not None and target != state["target"]:
        _fail("binding_mismatch", "目标不一致：守卫状态绑定的目标不同，拒绝放行写入")


def _project(events):
    """从唯一事件流确定性派生通道状态、写意图、待核实项与最后成功步骤。"""
    channels = {}
    writes = []
    write_by_before = {}
    before_by_id = {}
    pending_verification = []
    records_by_before = {}
    last_success_step = None
    last_confirmed_step = None
    last_object_id = None
    role_code = "unknown"
    login_status = "unknown"

    def channel(name):
        if name not in channels:
            channels[name] = {
                "browser_channel": name, "status": "healthy",
                "consecutive_readonly_timeouts": 0,
                "diagnostic_in_flight": None,
                "last_success_step": None, "last_recovery": None,
            }
        return channels[name]

    for ev in events:
        kind = ev["kind"]
        if kind == "before":
            before_by_id[ev["event_id"]] = ev
            context_trusted = (ev.get("action_kind") != "readback"
                               or any(_binding_matches(w, ev) for w in writes))
            if context_trusted:
                if ev.get("role_code"):
                    role_code = ev["role_code"]
                if ev.get("login_status"):
                    login_status = ev["login_status"]
                if ev.get("object_id"):
                    last_object_id = ev["object_id"]
            ch = channel(ev["browser_channel"])
            if (ev.get("action_kind") in CHANNEL_AFFECTING
                    and ev.get("decision") == "allowed" and ev.get("bounded_retry") is True
                    and ch["status"] == "degraded" and not ch.get("diagnostic_in_flight")):
                ch["diagnostic_in_flight"] = ev["event_id"]
            if ev.get("action_kind") == "write" and ev.get("decision") == "allowed":
                entry = {
                    "write_id": ev["event_id"], "write_key": ev.get("write_key"),
                    "write_group": ev.get("write_group"), "case_id": ev["case_id"],
                    "attempt_id": ev["attempt_id"], "object_id": ev.get("object_id"),
                    "action": ev["action"], "browser_channel": ev["browser_channel"],
                    "role_code": ev.get("role_code"), "login_status": ev.get("login_status"),
                    "environment": ev.get("environment"), "version": ev.get("version"),
                    "binding": _binding_of(ev),
                    "seq": ev["seq"], "state": "intent_recorded_unknown",
                    "evidence": list(ev.get("evidence") or []),
                    "recorded_step": None, "last_update_seq": ev["seq"],
                }
                writes.append(entry)
                write_by_before[ev["event_id"]] = entry
        elif kind == "record":
            before = before_by_id.get(ev.get("before_event")) or {}
            action_kind = ev.get("action_kind") or before.get("action_kind")
            ch = channel(ev["browser_channel"])
            records_by_before.setdefault(ev.get("before_event"), []).append(ev)
            outcome = ev.get("outcome")
            step = before.get("step_id") or ev.get("step_id")
            context_trusted = (action_kind != "readback"
                               or any(_binding_matches(w, before) for w in writes))
            if context_trusted:
                if ev.get("role_code"):
                    role_code = ev["role_code"]
                if ev.get("login_status"):
                    login_status = ev["login_status"]
                if before.get("object_id"):
                    last_object_id = before["object_id"]
            if action_kind in CHANNEL_AFFECTING:
                if (ch.get("diagnostic_in_flight")
                        and ev.get("before_event") == ch["diagnostic_in_flight"]):
                    ch["diagnostic_in_flight"] = None
                if outcome == "timeout":
                    ch["consecutive_readonly_timeouts"] += 1
                    ch["status"] = ("frozen" if ch["consecutive_readonly_timeouts"] >= 2
                                    else "degraded")
                elif outcome in ("ok", "confirmed_effect", "confirmed_not_applied"):
                    ch["consecutive_readonly_timeouts"] = 0
                    ch["status"] = "healthy"
                    if step:
                        ch["last_success_step"] = step
                        last_success_step = step
                    if outcome in ("ok", "confirmed_effect") and step:
                        last_confirmed_step = step
                elif outcome in ("pending_verification", "unconfirmed"):
                    pending_verification.append({
                        "kind": "business_wait_pending" if outcome == "pending_verification"
                        else "readback_unconfirmed",
                        "step_id": step, "case_id": before.get("case_id"),
                        "attempt_id": before.get("attempt_id"),
                        "object_id": before.get("object_id"),
                        "action": before.get("action"),
                        "browser_channel": ev["browser_channel"],
                        "event_id": ev["event_id"],
                        "why": ("业务查询/操作等待无终态：保持 pending_verification，不判产品失败"
                                if outcome == "pending_verification" else
                                "读回未证实：保持待核实，不改写为已生效或未生效"),
                    })
            elif action_kind == "write":
                entry = write_by_before.get(ev.get("before_event"))
                if entry is not None:
                    entry["last_update_seq"] = ev["seq"]
                    entry["recorded_step"] = step
                    if outcome in ("ok", "confirmed_effect"):
                        entry["state"] = "confirmed"
                        last_success_step = step
                        last_confirmed_step = step
                        if step:
                            ch["last_success_step"] = step
                    elif outcome == "confirmed_not_applied":
                        entry["state"] = "not_applied"
                    else:
                        entry["state"] = "unknown"
                    if ev.get("evidence"):
                        entry["evidence"] = list(dict.fromkeys(entry["evidence"] + list(ev["evidence"])))
            elif action_kind == "navigation":
                if outcome == "ok":
                    last_success_step = step
                    last_confirmed_step = step
                    ch["last_success_step"] = step
            if action_kind == "readback" and outcome in ("confirmed_effect", "confirmed_not_applied"):
                for entry in writes:
                    if entry["seq"] >= ev["seq"]:
                        continue
                    if entry["state"] in ("unknown", "intent_recorded_unknown", "confirmed"):
                        same_case = entry["case_id"] == before.get("case_id")
                        binding_ok = _binding_matches(entry, before)
                        same_key = (entry.get("write_key") is not None
                                    and entry["write_key"] == before.get("write_key"))
                        same_obj = (entry.get("object_id") is not None
                                    and entry["object_id"] == before.get("object_id"))
                        same_unanchored = (entry.get("object_id") is None
                                           and before.get("object_id") is None)
                        if same_case and binding_ok and (same_key or same_obj or same_unanchored):
                            entry["state"] = ("effect_confirmed" if outcome == "confirmed_effect"
                                              else "not_applied")
                            entry["last_update_seq"] = ev["seq"]
                            entry["readback_step"] = step
                            entry["readback_event"] = ev["event_id"]
        elif kind == "recovery":
            ch = channel(ev["browser_channel"])
            if ev.get("outcome") == "recovered":
                ch["status"] = "healthy"
                ch["consecutive_readonly_timeouts"] = 0
                ch["diagnostic_in_flight"] = None
                ch["last_recovery"] = {"event_id": ev["event_id"], "at_ms": ev["at_ms"],
                                       "evidence": list(ev.get("evidence") or [])}
            if ev.get("role_code"):
                role_code = ev["role_code"]
            if ev.get("login_status"):
                login_status = ev["login_status"]
    return {
        "channels": channels, "writes": writes,
        "pending_verification": pending_verification,
        "last_success_step": last_success_step,
        "last_confirmed_step": last_confirmed_step,
        "last_object_id": last_object_id,
        "role_code": role_code, "login_status": login_status,
        "records_by_before": records_by_before,
    }


def _channel_view(proj, name):
    ch = proj["channels"].get(name)
    if ch is None:
        return {"browser_channel": name, "status": "healthy",
                "consecutive_readonly_timeouts": 0,
                "diagnostic_in_flight": None,
                "last_success_step": None, "last_recovery": None}
    return dict(ch)


def _unresolved_writes(proj, case_id=None, object_id=None, write_key=None):
    rows = []
    for entry in proj["writes"]:
        if entry["state"] not in ("unknown", "intent_recorded_unknown"):
            continue
        if write_key and entry["write_key"] == write_key:
            rows.append(entry)
            continue
        if case_id and entry["case_id"] == case_id:
            rows.append(entry)
            continue
        if object_id and entry.get("object_id") == object_id:
            rows.append(entry)
    return rows


def _blocked_report(proj, channel_name, independent_items=None):
    unknowns = [
        {"write_key": w["write_key"], "write_group": w["write_group"],
         "case_id": w["case_id"], "attempt_id": w["attempt_id"],
         "object_id": w.get("object_id"), "action": w["action"],
         "role_code": w.get("role_code"), "login_status": w.get("login_status"),
         "environment": w.get("environment"), "version": w.get("version"),
         "binding": dict(w.get("binding") or {}),
         "state": w["state"], "evidence": list(w.get("evidence") or []),
         "why": "写前已落盘但没有确认回执或回执未知：禁止重放，先独立只读读回"}
        for w in proj["writes"] if w["state"] in ("unknown", "intent_recorded_unknown")
    ]
    recovery_actions = []
    if unknowns:
        recovery_actions.append(
            "使用独立只读通道读回对象当前状态；确认已生效记 confirmed_effect，"
            "确认未生效且有恢复证据记 confirmed_not_applied，未证实记 unconfirmed 保持待核实")
    ch = proj["channels"].get(channel_name)
    if ch and ch["status"] == "frozen":
        recovery_actions.append(
            "通道冻结只在确认恢复后解除：record --record-kind recovery --outcome recovered "
            "--evidence <本地脱敏证据>；换命令或重启 CLI 不清零")
    if proj["pending_verification"]:
        recovery_actions.append("业务等待无终态保持 pending_verification：继续等待同一操作终态或只读核实，不判产品失败")
    progressable = []
    blocked_cases = {w["case_id"] for w in proj["writes"]
                     if w["state"] in ("unknown", "intent_recorded_unknown")}
    for item in independent_items or []:
        if isinstance(item, dict):
            ch_name = item.get("browser_channel") or item.get("channel")
            if ch_name and ch_name == channel_name:
                continue
            if item.get("case_id") in blocked_cases:
                continue
            progressable.append(item)
        elif isinstance(item, str):
            if item != channel_name:
                progressable.append(item)
    return {
        "last_success_step": proj["last_success_step"],
        "last_confirmed_step": proj["last_confirmed_step"],
        "unknowns": unknowns,
        "pending_verification": list(proj["pending_verification"]),
        "recovery_actions": recovery_actions,
        "independent_progressable": progressable,
    }


def before(state_path, *, round_id, target, browser_channel, case_id, attempt_id,
           step_id, action_kind, action, object_id=None, resource=None,
           write_key=None, write_group=None, page_state=None, role_code=None,
           login_status=None, environment=None, version=None, evidence=None,
           retry_of=None, event_id=None, now_ms=None, independent_items=None):
    """派发前检查并落盘意图；返回 allowed/status/reason_codes 与阻断报告。"""
    state_path = _validate_state_path(state_path)
    round_id = _text(round_id, "round_id")
    target = _text(target, "target", max_len=400)
    browser_channel = _text(browser_channel, "browser_channel")
    case_id = _text(case_id, "case_id")
    attempt_id = _text(attempt_id, "attempt_id")
    step_id = _text(step_id, "step_id")
    action_kind = _enum(action_kind, "action_kind", ACTION_KINDS)
    action_name = _text(action, "action")
    object_id = _text(object_id, "object_id", required=False)
    resource = _text(resource, "resource", required=False)
    write_key = _text(write_key, "write_key", required=False)
    page_state = _enum(page_state, "page_state", PAGE_STATES, required=False)
    role_code = _text(role_code, "role_code", required=False, max_len=80)
    login_status = _text(login_status, "login_status", required=False, max_len=80)
    environment = _text(environment, "environment", required=False)
    version = _text(version, "version", required=False)
    retry_of = _text(retry_of, "retry_of", required=False)
    event_id = _text(event_id, "event_id", required=False, max_len=80)
    evidence_list = _evidence(evidence)
    now = _now_ms(now_ms)
    group = _write_group(action_name, write_group) if action_kind == "write" else None
    key = write_key or (_write_key(case_id, object_id, group) if action_kind == "write" else None)

    with _StateLock(state_path):
        state = _load_state(state_path)
        if state is None:
            state = _new_state(round_id, target)
        else:
            _check_binding(state, round_id, target)
        events = state["events"]
        if event_id:
            request_fields = {
                "round_id": round_id, "target": target,
                "browser_channel": browser_channel, "case_id": case_id,
                "attempt_id": attempt_id, "step_id": step_id,
                "action_kind": action_kind, "action": action_name,
                "object_id": object_id, "resource": resource,
                "write_key": key, "write_group": group,
                "page_state": page_state, "role_code": role_code,
                "login_status": login_status, "environment": environment,
                "version": version, "retry_of": retry_of,
                "evidence": evidence_list,
            }
            for ev in events:
                if ev["event_id"] == event_id:
                    if ev.get("kind") != "before" or any(
                            ev.get(field) != value for field, value in request_fields.items()):
                        _fail("event_id_conflict",
                              "event_id 已被不同请求占用：拒绝复用同一 event_id 派发不同动作")
                    proj = _project(events)
                    ch = _channel_view(proj, ev["browser_channel"])
                    codes = ["duplicate_event_id"]
                    if ch["status"] == "frozen":
                        codes.append("channel_frozen")
                    return {
                        "ok": True, "schema": DECISION_SCHEMA, "duplicate": True,
                        "allowed": False, "status": "blocked", "decision": "blocked",
                        "reason_codes": codes,
                        "reasons": [REASON_TEXT.get(c, c) for c in codes],
                        "event_id": event_id, "bounded_retry": False, "channel": ch,
                        "report": _blocked_report(proj, ev["browser_channel"], independent_items),
                    }
        proj = _project(events)
        ch = _channel_view(proj, browser_channel)
        codes = []
        bounded_retry = False
        if ch["status"] == "frozen":
            codes.append("channel_frozen")
        elif ch["status"] == "degraded":
            if action_kind in CHANNEL_AFFECTING:
                if ch.get("diagnostic_in_flight"):
                    codes.append("channel_diagnostic_in_flight")
                else:
                    bounded_retry = True
            else:
                codes.append("channel_degraded_readonly_only")
        if action_kind == "navigation":
            if page_state == "dirty":
                codes.append("dirty_state_paused")
            elif page_state in (None, "unknown"):
                codes.append("page_state_unknown")
        if action_kind == "write":
            unresolved = _unresolved_writes(proj, case_id, object_id, key)
            if unresolved:
                codes.append("write_unknown_readback_required")
            else:
                confirmed_same = [
                    w for w in proj["writes"]
                    if w["state"] in ("confirmed", "effect_confirmed")
                    and (w["write_key"] == key
                         or (object_id and w.get("object_id") == object_id
                             and w.get("write_group") == group and w["state"] == "effect_confirmed"))
                ]
                confirmed_any = [
                    w for w in proj["writes"]
                    if w["state"] in ("confirmed", "effect_confirmed")
                    and (w["case_id"] == case_id or (object_id and w.get("object_id") == object_id))
                ]
                if confirmed_same or (group == "create" and confirmed_any):
                    codes.append("write_already_confirmed_no_replay")
                else:
                    not_applied = [w for w in proj["writes"]
                                   if w["state"] == "not_applied"
                                   and (w["write_key"] == key or (object_id and w.get("object_id") == object_id)
                                        or w["case_id"] == case_id)]
                    if not_applied and not (retry_of and evidence_list):
                        codes.append("write_not_applied_needs_linked_attempt")
        codes = list(dict.fromkeys(codes))
        allowed = not codes
        seq = state["seq"] + 1
        eid = event_id or f"EV-{seq}-{uuid.uuid4().hex[:6]}"
        event = {
            "seq": seq, "event_id": eid, "kind": "before", "at_ms": now,
            "round_id": round_id, "target": target,
            "browser_channel": browser_channel, "case_id": case_id,
            "attempt_id": attempt_id, "step_id": step_id,
            "action_kind": action_kind, "action": action_name,
            "object_id": object_id, "resource": resource,
            "write_key": key, "write_group": group,
            "page_state": page_state,
            "role_code": role_code, "login_status": login_status,
            "environment": environment, "version": version,
            "evidence": evidence_list, "retry_of": retry_of,
            "bounded_retry": bounded_retry,
            "decision": "allowed" if allowed else "blocked",
            "reason_codes": codes,
        }
        events.append(event)
        state["seq"] = seq
        _save_state(state_path, state)
        proj = _project(events)
        ch = _channel_view(proj, browser_channel)
        return {
            "ok": True, "schema": DECISION_SCHEMA, "duplicate": False,
            "allowed": allowed, "status": "ready" if allowed else "blocked",
            "decision": event["decision"], "reason_codes": codes,
            "reasons": [REASON_TEXT.get(c, c) for c in codes],
            "event_id": eid, "bounded_retry": bounded_retry, "channel": ch,
            "write_key": key,
            "report": None if allowed else _blocked_report(proj, browser_channel, independent_items),
        }


def record(state_path, *, round_id, target, browser_channel, case_id=None,
           attempt_id=None, step_id=None, outcome, record_kind="outcome",
           action_kind=None, action=None, object_id=None, write_key=None,
           duration_ms=None, wait_start_ms=None, wait_end_ms=None, evidence=None,
           event_id=None, now_ms=None, retry_of=None, cross_night=None,
           interrupted=None, knowledge_id=None, metadata_note=None):
    """调用返回后记录确认/未知/超时/空返回/中断、读回结果、恢复确认、知识命中或前置返工。"""
    state_path = _validate_state_path(state_path)
    round_id = _text(round_id, "round_id")
    target = _text(target, "target", max_len=400)
    browser_channel = _text(browser_channel, "browser_channel", required=(record_kind != "knowledge_hit"))
    record_kind = _enum(record_kind, "record_kind", RECORD_KINDS)
    outcome = _enum(outcome, "outcome", OUTCOMES)
    case_id = _text(case_id, "case_id", required=(record_kind == "outcome"))
    attempt_id = _text(attempt_id, "attempt_id", required=(record_kind == "outcome"))
    step_id = _text(step_id, "step_id", required=(record_kind in ("outcome", "rework")))
    action_kind = _enum(action_kind, "action_kind", ACTION_KINDS, required=False)
    action_name = _text(action, "action", required=False)
    object_id = _text(object_id, "object_id", required=False)
    write_key = _text(write_key, "write_key", required=False)
    retry_of = _text(retry_of, "retry_of", required=False)
    event_id = _text(event_id, "event_id", required=False, max_len=80)
    duration_ms = _int_value(duration_ms, "duration_ms", minimum=0)
    wait_start_ms = _int_value(wait_start_ms, "wait_start_ms", minimum=0)
    wait_end_ms = _int_value(wait_end_ms, "wait_end_ms", minimum=0)
    if wait_start_ms is not None and wait_end_ms is not None and wait_end_ms < wait_start_ms:
        _fail("invalid_value", "wait_end_ms 不能早于 wait_start_ms")
    cross_night = _bool_value(cross_night, "cross_night")
    interrupted = _bool_value(interrupted, "interrupted")
    evidence_list = _evidence(evidence)
    note_text = _text(metadata_note, "note", required=False, max_len=300)
    now = _now_ms(now_ms)
    if record_kind == "knowledge_hit":
        knowledge_id = _text(knowledge_id, "knowledge_id", max_len=160)
    if record_kind == "recovery":
        if outcome != "recovered":
            _fail("invalid_value", "通道恢复确认的 outcome 必须为 recovered")
        if not evidence_list:
            _fail("invalid_value", "通道恢复确认必须提供本地证据 evidence")

    with _StateLock(state_path):
        state = _load_state(state_path)
        if state is None:
            _fail("state_missing", "守卫状态不存在：record 必须先有 before 落盘的意图")
        _check_binding(state, round_id, target)
        events = state["events"]
        if event_id:
            for ev in events:
                if ev["event_id"] == event_id:
                    if _record_request_conflict(
                            ev, record_kind=record_kind, round_id=round_id, target=target,
                            browser_channel=browser_channel, case_id=case_id,
                            attempt_id=attempt_id, step_id=step_id, outcome=outcome,
                            action_kind=action_kind, action_name=action_name,
                            object_id=object_id, write_key=write_key,
                            duration_ms=duration_ms, wait_start_ms=wait_start_ms,
                            wait_end_ms=wait_end_ms, cross_night=cross_night,
                            interrupted=interrupted, retry_of=retry_of,
                            evidence=evidence_list, knowledge_id=knowledge_id,
                            note=note_text):
                        _fail("event_id_conflict",
                              "event_id 已被不同请求占用：拒绝复用同一 event_id 记录不同结果")
                    return {"ok": True, "recorded": True, "duplicate": True,
                            "event_id": event_id, "outcome": ev.get("outcome")}
        seq = state["seq"] + 1
        eid = event_id or f"EV-{seq}-{uuid.uuid4().hex[:6]}"
        if record_kind == "recovery":
            event = {
                "seq": seq, "event_id": eid, "kind": "recovery", "at_ms": now,
                "round_id": round_id, "target": target,
                "browser_channel": browser_channel, "case_id": case_id,
                "attempt_id": attempt_id, "step_id": step_id or f"recovery:{browser_channel}",
                "outcome": "recovered", "evidence": evidence_list,
            }
        elif record_kind == "knowledge_hit":
            event = {
                "seq": seq, "event_id": eid, "kind": "knowledge_hit", "at_ms": now,
                "round_id": round_id, "target": target,
                "browser_channel": browser_channel, "case_id": case_id,
                "attempt_id": attempt_id, "step_id": step_id,
                "knowledge_id": knowledge_id, "outcome": "ok",
                "evidence": evidence_list, "note": note_text,
            }
        elif record_kind == "rework":
            event = {
                "seq": seq, "event_id": eid, "kind": "rework", "at_ms": now,
                "round_id": round_id, "target": target,
                "browser_channel": browser_channel, "case_id": case_id,
                "attempt_id": attempt_id, "step_id": step_id,
                "action": action_name, "outcome": outcome,
                "duration_ms": duration_ms, "cross_night": cross_night,
                "interrupted": interrupted, "evidence": evidence_list,
                "note": note_text,
            }
        else:
            before_ev = None
            for ev in events:
                if ev["kind"] != "before" or ev.get("decision") != "allowed":
                    continue
                if ev.get("step_id") != step_id or ev.get("case_id") != case_id:
                    continue
                if ev.get("attempt_id") != attempt_id or ev.get("browser_channel") != browser_channel:
                    continue
                if action_kind and ev.get("action_kind") != action_kind:
                    continue
                if any(e.get("before_event") == ev["event_id"] for e in events if e["kind"] == "record"):
                    continue
                before_ev = ev
            if before_ev is None:
                _fail("order_violation", "record 找不到对应的已放行 before 意图（顺序错误、重复记录或错绑尝试）")
            if action_kind and action_kind != before_ev["action_kind"]:
                _fail("order_violation", "record 的 action_kind 与 before 意图不一致")
            action_kind = before_ev["action_kind"]
            event = {
                "seq": seq, "event_id": eid, "kind": "record", "at_ms": now,
                "round_id": round_id, "target": target,
                "browser_channel": browser_channel, "case_id": case_id,
                "attempt_id": attempt_id, "step_id": step_id,
                "action_kind": action_kind,
                "action": action_name or before_ev.get("action"),
                "object_id": object_id or before_ev.get("object_id"),
                "write_key": write_key or before_ev.get("write_key"),
                "before_event": before_ev["event_id"],
                "outcome": outcome, "duration_ms": duration_ms,
                "wait_start_ms": wait_start_ms, "wait_end_ms": wait_end_ms,
                "cross_night": cross_night, "interrupted": interrupted,
                "retry_of": retry_of, "evidence": evidence_list,
                "note": note_text,
            }
        events.append(event)
        state["seq"] = seq
        _save_state(state_path, state)
        proj = _project(events)
        ch = _channel_view(proj, browser_channel)
        write_state = None
        if event.get("kind") == "record" and event.get("action_kind") == "write":
            entry = next((w for w in proj["writes"] if w["write_id"] == event.get("before_event")), None)
            write_state = dict(entry) if entry else None
        pending_readback = bool(event.get("kind") == "record" and event.get("action_kind") == "write"
                                and write_state and write_state["state"] in ("unknown", "intent_recorded_unknown"))
        return {
            "ok": True, "recorded": True, "duplicate": False, "event_id": eid,
            "kind": event["kind"], "outcome": outcome, "channel": ch,
            "write_state": write_state, "pending_readback": pending_readback,
            "replay_forbidden": bool(pending_readback or (
                event.get("kind") == "record" and event.get("action_kind") == "write"
                and write_state and write_state["state"] in ("confirmed", "effect_confirmed"))),
            "next_action": ("readonly_readback" if pending_readback else None),
        }


def handoff_view(view):
    """严格白名单交接摘要：角色代号/登录状态/恢复入口代号/对象标识/最后确认步骤/待核实动作/下一步/证据引用。"""
    if not isinstance(view, dict):
        return {}
    pending_actions = []
    for item in view.get("next_actions") or []:
        if isinstance(item, dict):
            kind = item.get("kind")
            obj = item.get("object_id") or item.get("browser_channel") or ""
            pending_actions.append(f"{kind}:{obj}" if obj else str(kind))
    next_step = None
    if view.get("next_actions"):
        first = view["next_actions"][0]
        next_step = first.get("why") if isinstance(first, dict) else str(first)
    if view.get("unknowns"):
        recovery_entry = "ENTRY-READBACK-" + str(view["unknowns"][0].get("object_id") or "OBJECT")
    elif view.get("effect_confirmed"):
        recovery_entry = "ENTRY-FILL-READONLY-" + str(view["effect_confirmed"][0].get("object_id") or "OBJECT")
    else:
        recovery_entry = "ENTRY-READONLY"
    evidence_refs = []
    for ref in view.get("last_evidence") or []:
        safe = _safe_for_handoff(ref)
        if safe and safe not in evidence_refs:
            evidence_refs.append(safe)
    handoff = {
        "role_code": view.get("role_code") or "unknown",
        "login_status": view.get("login_status") or "unknown",
        "recovery_entry": recovery_entry,
        "object_id": view.get("last_object_id") or "unknown",
        "last_confirmed_step": view.get("last_confirmed_step") or "unknown",
        "pending_actions": pending_actions,
        "next_step": next_step or "按台账下一步继续；写入前先调用 execution_guard.py before",
        "evidence_refs": evidence_refs[:20],
    }
    return _safe_for_handoff(handoff)


def resume(state_path, *, round_id=None, target=None, independent_items=None):
    """只读恢复视图：不写事件、不改终态；缺失旧工作区兼容，损坏/错绑拒绝放行。"""
    state_path = _validate_state_path(state_path)
    if round_id is not None:
        round_id = _text(round_id, "round_id")
    if target is not None:
        target = _text(target, "target", max_len=400)
    state = _load_state(state_path)
    if state is None:
        view = {
            "ok": True, "schema": RESUME_SCHEMA, "state": "absent", "compatible": True,
            "round_id": round_id, "target": target,
            "channels": {}, "writes": [], "unknowns": [], "effect_confirmed": [],
            "not_applied": [], "pending_verification": [],
            "last_success_step": None, "last_confirmed_step": None,
            "last_object_id": None, "role_code": "unknown", "login_status": "unknown",
            "last_evidence": [], "next_actions": [], "forbidden": [],
            "handoff": {},
            "note": "旧工作区/未启用守卫：兼容空状态；写操作与导航仍须先调用 before 落盘意图",
        }
        view["handoff"] = handoff_view(view)
        return view
    _check_binding(state, round_id, target)
    proj = _project(state["events"])
    unknowns = []
    effect_confirmed = []
    not_applied = []
    forbidden = []
    next_actions = []
    for w in proj["writes"]:
        item = {k: w.get(k) for k in ("write_key", "write_group", "case_id", "attempt_id",
                                      "object_id", "action", "browser_channel", "state", "evidence",
                                      "role_code", "login_status", "environment", "version")}
        item["binding"] = dict(w.get("binding") or {})
        if w["state"] in ("unknown", "intent_recorded_unknown"):
            unknowns.append(item)
            next_actions.append({
                "kind": "readonly_readback", "object_id": w.get("object_id"),
                "case_id": w["case_id"], "write_key": w["write_key"],
                "why": "写入结果未知：首次恢复只允许独立只读读回，禁止重复新增或再次写入/发布",
                "suggested_action_kind": "readback",
                "suggested_outcomes": ["confirmed_effect", "confirmed_not_applied", "unconfirmed"],
            })
            forbidden.append({
                "kind": "write_replay", "object_id": w.get("object_id"),
                "write_group": w["write_group"], "write_key": w["write_key"],
                "why": "结果未知的写入禁止重放；只有独立读回确认后才能决定下一步",
            })
        elif w["state"] == "effect_confirmed":
            effect_confirmed.append(item)
            next_actions.append({
                "kind": "readonly_verify_fill_page", "object_id": w.get("object_id"),
                "case_id": w["case_id"], "write_key": w["write_key"],
                "why": "读回已确认生效：转只读验证填写页/详情，不再重复新增或发布",
            })
            forbidden.append({
                "kind": "write_replay", "object_id": w.get("object_id"),
                "write_group": w["write_group"], "write_key": w["write_key"],
                "why": "写入已确认生效：禁止重复新增或再次发布",
            })
        elif w["state"] == "not_applied":
            not_applied.append(item)
        elif w["state"] == "confirmed":
            forbidden.append({
                "kind": "write_replay", "object_id": w.get("object_id"),
                "write_group": w["write_group"], "write_key": w["write_key"],
                "why": "写入已确认：同一轮内禁止重放；需要新事实时新建轮次或走关联尝试",
            })
    for item in proj["pending_verification"]:
        next_actions.append({
            "kind": "pending_verification", "step_id": item.get("step_id"),
            "object_id": item.get("object_id"),
            "why": "业务查询/操作无终态：保持 pending_verification 待核实，不判产品失败；等待同一操作终态或独立只读核实",
        })
    channels = {}
    for name, ch in proj["channels"].items():
        channels[name] = dict(ch)
        if ch["status"] == "frozen":
            next_actions.append({
                "kind": "confirm_channel_recovery", "browser_channel": name,
                "why": "通道已冻结：只有确认恢复后 record --record-kind recovery --outcome recovered --evidence <本地证据> 才解除",
            })
        elif ch["status"] == "degraded":
            in_flight = ch.get("diagnostic_in_flight")
            next_actions.append({
                "kind": ("await_inflight_diagnostic" if in_flight else "bounded_readonly_diagnostic"),
                "browser_channel": name,
                "diagnostic_event_id": in_flight,
                "why": ("通道降级后已有唯一在途诊断：等其记录结果，不得并行再派发只读/读回"
                        if in_flight else
                        "通道首次只读超时：只允许一次有界只读诊断/重等；在途期间不得并行再派发，再次超时即冻结停派"),
            })
    for item in independent_items or []:
        if isinstance(item, dict):
            next_actions.append({"kind": "run_independent", **item})
        else:
            next_actions.append({"kind": "run_independent", "item": str(item), "why": "独立资源可继续，不受冻结通道或未知写影响"})
    last_evidence = []
    for ev in state["events"]:
        if ev.get("kind") in ("record", "recovery", "readback") or ev.get("evidence"):
            for ref in ev.get("evidence") or []:
                if isinstance(ref, str) and ref not in last_evidence:
                    last_evidence.append(ref)
    view = {
        "ok": True, "schema": RESUME_SCHEMA, "state": "present", "compatible": True,
        "round_id": state["round_id"], "target": state["target"],
        "channels": channels, "writes": proj["writes"],
        "unknowns": unknowns, "effect_confirmed": effect_confirmed,
        "not_applied": not_applied,
        "pending_verification": proj["pending_verification"],
        "last_success_step": proj["last_success_step"],
        "last_confirmed_step": proj["last_confirmed_step"],
        "last_object_id": proj["last_object_id"],
        "role_code": proj["role_code"], "login_status": proj["login_status"],
        "last_evidence": last_evidence,
        "next_actions": next_actions, "forbidden": forbidden,
        "event_count": len(state["events"]),
        "note": "只读恢复视图；不生成 PASS、不改台账终态与签名；台账及审批优先",
    }
    view["handoff"] = handoff_view(view)
    return view


def _merge_intervals(intervals):
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda row: (row[0], row[1]))
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def summarize(states, *, now_ms=None):
    """按轮次汇总唯一事件指标（固定模拟时钟可测，不读取实时 sleep）。"""
    if isinstance(states, (str, Path)):
        states = [states]
    rounds = {}
    errors = []
    for state_path in states or []:
        path = _validate_state_path(state_path)
        try:
            state = _load_state(path)
        except GuardError as exc:
            errors.append({"state": str(path), "error": exc.code, "message": exc.message})
            continue
        if state is None:
            continue
        round_id = state["round_id"]
        bucket = rounds.setdefault(round_id, {"round_id": round_id, "events": {}})
        for ev in state["events"]:
            bucket["events"].setdefault(ev["event_id"], ev)
    out_rounds = {}
    for round_id, bucket in sorted(rounds.items()):
        events = sorted(bucket["events"].values(), key=lambda e: (e.get("at_ms", 0), e.get("seq", 0)))
        before_events = [e for e in events if e["kind"] == "before"]
        record_events = [e for e in events if e["kind"] == "record"]
        recovery_events = [e for e in events if e["kind"] == "recovery"]
        knowledge_events = [e for e in events if e["kind"] == "knowledge_hit"]
        rework_events = [e for e in events if e["kind"] == "rework"]
        blocked_by_code = {}
        for ev in before_events:
            for code in ev.get("reason_codes") or []:
                blocked_by_code[code] = blocked_by_code.get(code, 0) + 1
        seen_calls = set()
        retry_ids = []
        for ev in before_events:
            signature = (ev.get("case_id"), ev.get("step_id"), ev.get("action_kind"), ev.get("action"))
            if ev.get("retry_of") or signature in seen_calls:
                retry_ids.append(ev["event_id"])
            seen_calls.add(signature)
        waits = []
        unknown_time = []
        cross_night = []
        for ev in record_events:
            ws, we = ev.get("wait_start_ms"), ev.get("wait_end_ms")
            is_cross = ev.get("cross_night") is True or ev.get("interrupted") is True
            if ws is not None and we is not None and we >= ws:
                row = {"event_id": ev["event_id"], "start_ms": ws, "end_ms": we,
                       "duration_ms": we - ws, "cross_night": is_cross}
                if is_cross:
                    cross_night.append(row)
                else:
                    waits.append(row)
            elif ev.get("outcome") == "timeout":
                unknown_time.append(ev["event_id"])
            elif ev.get("wait_start_ms") is not None or ev.get("wait_end_ms") is not None:
                unknown_time.append(ev["event_id"])
        known_intervals = [(w["start_ms"], w["end_ms"]) for w in waits]
        union = _merge_intervals(known_intervals)
        union_ms = sum(end - start for start, end in union)
        cumulative_ms = sum(end - start for start, end in known_intervals)
        summary = {
            "round_id": round_id,
            "unique_event_count": len(events),
            "calls": {
                "before_total": len(before_events),
                "dispatched": sum(1 for e in before_events if e.get("decision") == "allowed"),
                "blocked": sum(1 for e in before_events if e.get("decision") == "blocked"),
            },
            "retries": {
                "count": len(retry_ids), "event_ids": retry_ids,
                "note": "同一步骤/动作重复调用或带 retry_of 的再次派发；换命令/重启不清零",
            },
            "halts": {
                "dispatch_blocked": sum(1 for e in before_events if e.get("decision") == "blocked"),
                "by_reason": blocked_by_code,
            },
            "recoveries": {
                "confirmed": sum(1 for e in recovery_events if e.get("outcome") == "recovered"),
                "event_ids": [e["event_id"] for e in recovery_events if e.get("outcome") == "recovered"],
            },
            "waits": {
                "intervals": waits,
                "cumulative_ms": cumulative_ms,
                "union_ms": union_ms,
                "merged_intervals": [{"start_ms": s, "end_ms": e} for s, e in union],
                "unknown_time_event_ids": unknown_time,
                "unknown_time_count": len(unknown_time),
                "cross_night_interruptions": cross_night,
                "cross_night_count": len(cross_night),
                "note": "缺时间标未知不记零；累计为各区间之和，并集为区间合并；跨夜中断单列且不计入累计/并集",
            },
            "pre_rework": {
                "count": len(rework_events),
                "event_ids": [e["event_id"] for e in rework_events],
            },
            "knowledge_hits": {
                "count": len(knowledge_events),
                "knowledge_ids": [e.get("knowledge_id") for e in knowledge_events],
            },
            "pending_verification": sum(1 for e in record_events
                                        if e.get("outcome") == "pending_verification"),
        }
        out_rounds[round_id] = summary
    return {
        "schema": METRICS_SCHEMA, "tool_version": TOOL_VERSION,
        "rounds": out_rounds,
        "errors": errors,
        "note": "机器可读执行度量；不改变交付成绩或业务裁决；时间来自事件记录，缺时间标未知",
    }


def _parse_json_arg(value):
    if value is None:
        return None
    path = Path(value)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return json.loads(value)


def _emit(obj, out=None):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text + "\n", encoding="utf-8")
    print(text)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="execution_guard.py",
        description="执行期止损与恢复守卫（execution-guard/1）：before / record / resume / summary")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_before = sub.add_parser("before", help="派发前检查并落盘意图（通道/脏状态/写重放/绑定）")
    p_before.add_argument("--state", required=True, help="轮次目录内 execution-guard.json 路径")
    p_before.add_argument("--round-id", required=True)
    p_before.add_argument("--target", required=True)
    p_before.add_argument("--browser-channel", required=True)
    p_before.add_argument("--case-id", required=True)
    p_before.add_argument("--attempt-id", required=True)
    p_before.add_argument("--step-id", required=True)
    p_before.add_argument("--action-kind", required=True, choices=list(ACTION_KINDS))
    p_before.add_argument("--action", required=True, help="动作/命令短名（不含敏感值或查询参数）")
    p_before.add_argument("--object-id")
    p_before.add_argument("--resource")
    p_before.add_argument("--write-key")
    p_before.add_argument("--write-group", choices=list(WRITE_GROUPS))
    p_before.add_argument("--page-state", choices=list(PAGE_STATES),
                          help="navigation 必填：clean/dirty/unknown；dirty 或 unknown 时暂停导航")
    p_before.add_argument("--role-code")
    p_before.add_argument("--login-status")
    p_before.add_argument("--environment")
    p_before.add_argument("--version")
    p_before.add_argument("--evidence", action="append", default=[])
    p_before.add_argument("--retry-of")
    p_before.add_argument("--event-id")
    p_before.add_argument("--now-ms", type=int, help="固定模拟时钟毫秒（测试用）")
    p_before.add_argument("--independent-items", help="独立可推进项 JSON 数组或文件")
    p_before.add_argument("--out")

    p_record = sub.add_parser("record", help="返回后记录确认/未知/超时/空返回/中断或恢复/知识/返工")
    p_record.add_argument("--state", required=True)
    p_record.add_argument("--round-id", required=True)
    p_record.add_argument("--target", required=True)
    p_record.add_argument("--browser-channel", required=True)
    p_record.add_argument("--case-id")
    p_record.add_argument("--attempt-id")
    p_record.add_argument("--step-id")
    p_record.add_argument("--outcome", required=True, choices=list(OUTCOMES))
    p_record.add_argument("--record-kind", default="outcome", choices=list(RECORD_KINDS))
    p_record.add_argument("--action-kind", choices=list(ACTION_KINDS))
    p_record.add_argument("--action")
    p_record.add_argument("--object-id")
    p_record.add_argument("--write-key")
    p_record.add_argument("--duration-ms", type=int)
    p_record.add_argument("--wait-start-ms", type=int)
    p_record.add_argument("--wait-end-ms", type=int)
    p_record.add_argument("--evidence", action="append", default=[])
    p_record.add_argument("--retry-of")
    p_record.add_argument("--cross-night", action="store_true")
    p_record.add_argument("--interrupted", action="store_true")
    p_record.add_argument("--knowledge-id")
    p_record.add_argument("--note")
    p_record.add_argument("--event-id")
    p_record.add_argument("--now-ms", type=int)
    p_record.add_argument("--out")

    p_resume = sub.add_parser("resume", help="跨进程只读恢复视图（未知写入先只读读回）")
    p_resume.add_argument("--state", required=True)
    p_resume.add_argument("--round-id")
    p_resume.add_argument("--target")
    p_resume.add_argument("--independent-items")
    p_resume.add_argument("--out")

    p_sum = sub.add_parser("summary", help="按轮次汇总执行度量（唯一事件、累计/并集、未知/跨夜单列）")
    p_sum.add_argument("--state", required=True, action="append", help="可重复传多个轮次状态文件")
    p_sum.add_argument("--out")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "before":
            independent = None
            if args.independent_items:
                raw = args.independent_items
                independent = _parse_json_arg(raw) if (Path(raw).is_file() or raw.lstrip().startswith("[")) else [raw]
            res = before(
                args.state, round_id=args.round_id, target=args.target,
                browser_channel=args.browser_channel, case_id=args.case_id,
                attempt_id=args.attempt_id, step_id=args.step_id,
                action_kind=args.action_kind, action=args.action,
                object_id=args.object_id, resource=args.resource,
                write_key=args.write_key, write_group=args.write_group,
                page_state=args.page_state, role_code=args.role_code,
                login_status=args.login_status, environment=args.environment,
                version=args.version, evidence=args.evidence or None,
                retry_of=args.retry_of, event_id=args.event_id,
                now_ms=args.now_ms, independent_items=independent)
        elif args.cmd == "record":
            res = record(
                args.state, round_id=args.round_id, target=args.target,
                browser_channel=args.browser_channel, case_id=args.case_id,
                attempt_id=args.attempt_id, step_id=args.step_id,
                outcome=args.outcome, record_kind=args.record_kind,
                action_kind=args.action_kind, action=args.action,
                object_id=args.object_id, write_key=args.write_key,
                duration_ms=args.duration_ms, wait_start_ms=args.wait_start_ms,
                wait_end_ms=args.wait_end_ms, evidence=args.evidence or None,
                event_id=args.event_id, now_ms=args.now_ms, retry_of=args.retry_of,
                cross_night=True if args.cross_night else None,
                interrupted=True if args.interrupted else None,
                knowledge_id=args.knowledge_id, metadata_note=args.note)
        elif args.cmd == "resume":
            independent = _parse_json_arg(args.independent_items) if args.independent_items else None
            res = resume(args.state, round_id=args.round_id, target=args.target,
                         independent_items=independent)
        else:
            res = summarize(args.state)
    except GuardError as exc:
        payload = {"ok": False, "error": exc.code, "message": exc.message}
        payload.update(exc.extra)
        _emit(payload, getattr(args, "out", None))
        return 2
    except (ValueError, OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        _emit({"ok": False, "error": "invalid_input", "message": f"{type(exc).__name__}: {exc}"})
        return 2
    _emit(res, getattr(args, "out", None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
