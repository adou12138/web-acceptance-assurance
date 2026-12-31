"""LH-PARALLEL-01 执行阶段安全并发专项测试。

覆盖：
- 事件/屏障驱动的主控派发：A 等待时 B 完成、B 完成后 C 在 A 仍等待时补位（容量 2 / 容量 1）；
- 严格绑定校验：缺授权、非法布尔、未知副作用、写作用范围不明一律不执行；
- 资源集合交集冲突（单键共享 / 不同元组共享一键）、隔离未知独占串行；
- 依赖链、前置失败、环、未知依赖、重复 ID、异常不重试、未知返回非成功；
- 写入未决冻结资源 + 停派联锁 + 排空在途；超时不伪装线程结束；主线程单写；
- 证据绑定条目 ID、拒绝错配/覆盖/目录复用；
- 串行与并行输出业务事实一致；
- 真实 build_batch_plan 生成的可执行批次；本机双隔离 Chromium 上下文 + 双回环服务因果重叠与隔离验收。
"""
from __future__ import annotations

import http.server
import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import exploration_runner as er
import exploration_state as _EXP

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - 无 playwright 时跳过真实浏览器用例
    sync_playwright = None


CAPS_AVAILABLE = {"schema": "runtime-capabilities/1", "channels": {
    "http_contract": {"state": "unprobed", "reason": "r", "recovery": ""},
    "browser_selfhost": {"state": "available", "reason": "r", "recovery": ""},
    "browser_mcp": {"state": "unprobed", "reason": "r", "recovery": ""},
    "auth_state": {"state": "unprobed", "reason": "r", "recovery": ""},
}}
CAPS_PAGE_MISSING = {"schema": "runtime-capabilities/1", "channels": {
    "browser_selfhost": {"state": "missing", "reason": "r", "recovery": "补运行时"},
    "browser_mcp": {"state": "unprobed", "reason": "r", "recovery": "确认 MCP"},
}}


def make_item(ident, **changes):
    row = {"id": ident, "requirement_ids": ["REQ-1"],
           "page_url": "https://example.invalid/app/form", "role": "编辑者",
           "viewport": "1440x900", "state": "表单打开", "action": "核对保存按钮",
           "risk": "medium", "status": "NOT_RUN", "observation": "",
           "evidence_paths": [], "blocked_reason": "", "side_effect_pending": False,
           "attributes": ["functional"]}
    row.update(changes)
    return row


def make_plan(items, batch_size=10, caps=None):
    data = {"schema_version": "1.0",
            "context": {"target_url": "https://example.invalid/app",
                        "application_version": "build-1", "environment": "test"},
            "items": items}
    report = _EXP.summarize(data)
    return er.build_batch_plan(report, caps or CAPS_AVAILABLE, None, batch_size)


def bind(resources=("acct:a",), *, authorized=True, side_effect="readonly",
         isolation=True, depends_on=(), write_scope=None):
    data = {"authorized": authorized, "side_effect": side_effect,
            "isolation": isolation, "resources": list(resources),
            "depends_on": list(depends_on)}
    if write_scope is not None:
        data["write_scope"] = write_scope
    return data


class Tracker:
    """线程安全活动跟踪：记录并发峰值、真实重叠集合与每项调用次数。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = set()
        self.max_active = 0
        self.calls = {}
        self.overlaps = []
        self.worker_threads = {}

    def enter(self, ident):
        with self.lock:
            self.calls[ident] = self.calls.get(ident, 0) + 1
            if self.active:
                self.overlaps.append((tuple(sorted(self.active)), ident))
            self.active.add(ident)
            self.max_active = max(self.max_active, len(self.active))
            self.worker_threads[ident] = threading.get_ident()

    def leave(self, ident):
        with self.lock:
            self.active.discard(ident)


# ---------------------------------------------------------------------------
# 1. 容量 2 重叠与补位；容量 1 串行
# ---------------------------------------------------------------------------

def test_capacity_two_overlap_and_backfill_while_a_still_waiting():
    a_started, b_done, c_started, c_done = (threading.Event() for _ in range(4))
    release_a = threading.Event()
    tracker = Tracker()
    result_events = []

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            if ident == "EXP-A":
                a_started.set()
                assert release_a.wait(5), "A 未被释放"
                return {"status": "completed", "item_id": ident, "observed": "A-value"}
            if ident == "EXP-B":
                # 只有 A 已在等待时才允许 B 完成
                assert a_started.wait(5), "A 未开始"
                b_done.set()
                result_events.append("B-done")
                return {"status": "completed", "item_id": ident, "observed": "B-value"}
            if ident == "EXP-C":
                # C 在 B 完成后补位，而此时 A 仍在等待
                assert b_done.wait(5), "B 未完成"
                assert not release_a.is_set(), "A 不应已经结束"
                c_started.set()
                c_done.set()
                result_events.append("C-done")
                return {"status": "completed", "item_id": ident, "observed": "C-value"}
            raise AssertionError(ident)
        finally:
            tracker.leave(ident)

    plan = make_plan([make_item("EXP-A"), make_item("EXP-B"), make_item("EXP-C")])
    bindings = {i: bind([f"acct:{i}"]) for i in ("EXP-A", "EXP-B", "EXP-C")}

    out_holder = {}

    def runner():
        out_holder["out"] = er.execute_batch(
            plan, bindings, perform, capacity=2,
            on_result=lambda rec: result_events.append(("on_result", rec["item_id"])))

    thread = threading.Thread(target=runner)
    thread.start()
    assert a_started.wait(5), "A 未开始"
    assert b_done.wait(5), "A 等待期间 B 没有完成"
    assert c_done.wait(5), "B 完成后 C 没有补位"
    assert tracker.max_active == 2, f"并发峰值应为 2，实际 {tracker.max_active}"
    # A 仍被屏障挡住，直到显式释放
    assert not release_a.is_set()
    release_a.set()
    thread.join(10)
    assert not thread.is_alive(), "execute_batch 未在 A 释放后结束"

    out = out_holder["out"]
    assert out["results"]["EXP-A"]["status"] == "completed"
    assert out["results"]["EXP-B"]["status"] == "completed"
    assert out["results"]["EXP-C"]["status"] == "completed"
    # B 的完成回调必须发生在 A 返回之前，C 也在 A 释放前提交并由 on_result 收回
    assert ("on_result", "EXP-B") in result_events
    assert ("on_result", "EXP-C") in result_events
    assert result_events.index("B-done") < result_events.index("C-done")
    assert out["results"]["EXP-A"]["result"]["observed"] == "A-value"
    assert out["results"]["EXP-B"]["result"]["observed"] == "B-value"
    assert out["results"]["EXP-C"]["result"]["observed"] == "C-value"
    assert out["dispatched"][0] == "EXP-A"
    assert tracker.calls == {"EXP-A": 1, "EXP-B": 1, "EXP-C": 1}


def test_capacity_one_default_is_serial():
    a_started = threading.Event()
    release_a = threading.Event()
    b_started = threading.Event()
    tracker = Tracker()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            if ident == "EXP-A":
                a_started.set()
                assert release_a.wait(5), "A 未释放"
            else:
                b_started.set()
            return {"status": "completed", "item_id": ident, "observed": ident}
        finally:
            tracker.leave(ident)

    plan = make_plan([make_item("EXP-A"), make_item("EXP-B"), make_item("EXP-C")])
    bindings = {i: bind([f"acct:{i}"]) for i in ("EXP-A", "EXP-B", "EXP-C")}
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform)))  # 默认 capacity=1
    thread.start()
    assert a_started.wait(5)
    # B 在 A 未结束时不得开始
    assert not b_started.wait(0.15), "容量 1 时 B 不应与 A 重叠"
    release_a.set()
    thread.join(10)
    assert not thread.is_alive()
    out = holder["out"]
    assert out["capacity"] == 1
    assert tracker.max_active == 1
    assert all(prev != new for prev, new in tracker.overlaps) or tracker.max_active == 1
    assert [out["results"][i]["status"] for i in ("EXP-A", "EXP-B", "EXP-C")] == [
        "completed", "completed", "completed"]


# ---------------------------------------------------------------------------
# 2. 资源交集冲突（单键共享）与隔离未知独占串行
# ---------------------------------------------------------------------------

def test_shared_single_resource_key_blocks_only_conflicting_item():
    a_started = threading.Event()
    release_a = threading.Event()
    b_started = threading.Event()
    c_done = threading.Event()
    tracker = Tracker()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            if ident == "EXP-A":
                a_started.set()
                assert release_a.wait(5), "A 未释放"
            elif ident == "EXP-B":
                b_started.set()
            elif ident == "EXP-C":
                assert a_started.wait(5)
                c_done.set()
            return {"status": "completed", "item_id": ident}
        finally:
            tracker.leave(ident)

    # A 资源元组 ("Account:Alice", "tenant:t1") 与 B (" account:alice ", "form:9")
    # 元组不等，但有一个规范化后相同的单键 account:alice，必须互斥。
    bindings = {
        "EXP-A": bind(["Account:Alice", "tenant:t1"]),
        "EXP-B": bind([" account:alice ", "form:9"]),
        "EXP-C": bind(["tenant:t2"]),
    }
    plan = make_plan([make_item("EXP-A"), make_item("EXP-B"), make_item("EXP-C")])
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2)))
    thread.start()
    assert a_started.wait(5)
    assert c_done.wait(5), "无冲突的 C 应补位在第二槽完成"
    assert not b_started.is_set(), "共享单键的 B 不得与 A 重叠"
    assert tracker.max_active == 2, "A 与 C 应真实重叠"
    assert not b_started.wait(0.15), "B 在 A 结束前仍不应开始"
    release_a.set()
    thread.join(10)
    assert not thread.is_alive()
    assert b_started.is_set(), "A 释放后 B 应被派发"
    out = holder["out"]
    assert all(out["results"][i]["status"] == "completed" for i in ("EXP-A", "EXP-B", "EXP-C"))
    # B 从未与 A 重叠（overlaps 记录的是已有活动集合与新人）
    assert not any("EXP-A" in active and "EXP-B" in (active + (new,))
                   for active, new in tracker.overlaps)
    assert tracker.calls["EXP-A"] == 1 and tracker.calls["EXP-B"] == 1 and tracker.calls["EXP-C"] == 1


def test_unknown_isolation_is_exclusive_serial_even_with_capacity_two():
    tracker = Tracker()
    order = []
    release_a = threading.Event()
    a_started = threading.Event()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            order.append(("start", ident))
            if ident == "EXP-A":
                a_started.set()
                assert release_a.wait(5)
            order.append(("end", ident))
            return {"status": "completed", "item_id": ident}
        finally:
            tracker.leave(ident)

    bindings = {
        "EXP-A": bind(["acct:a"], isolation=None),   # 授权只读但隔离未知
        "EXP-B": bind(["acct:b"], isolation=True),
    }
    plan = make_plan([make_item("EXP-A"), make_item("EXP-B")])
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2)))
    thread.start()
    assert a_started.wait(5)
    # 即使容量为 2，A 隔离未知也只能独占，B 不得开始
    time.sleep(0.15)
    assert not any(ident == "EXP-B" for _, ident in order), "隔离未知项运行时不得派发其他项"
    release_a.set()
    thread.join(10)
    assert not thread.is_alive()
    out = holder["out"]
    assert tracker.max_active == 1
    assert [o for o in order if o[0] == "end"] == [("end", "EXP-A"), ("end", "EXP-B")]
    assert out["results"]["EXP-A"]["status"] == "completed"
    assert out["results"]["EXP-B"]["status"] == "completed"
    assert out["results"]["EXP-A"]["exclusive"] is True
    assert out["results"]["EXP-B"]["exclusive"] is False


# ---------------------------------------------------------------------------
# 3. 严格校验：缺授权、非法布尔、未知副作用、写作用域不明
# ---------------------------------------------------------------------------

def test_missing_authorization_invalid_boolean_and_unknown_side_effect_never_run():
    called = []

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        return {"status": "completed", "item_id": ident}

    plan = make_plan([make_item(i) for i in (
        "EXP-MISS-AUTH", "EXP-FALSE-AUTH", "EXP-STR-AUTH", "EXP-UNKNOWN-SIDE",
        "EXP-MISS-SIDE", "EXP-BAD-ISOLATION", "EXP-MISS-RES", "EXP-EMPTY-RES")])
    bindings = {
        "EXP-MISS-AUTH": {"side_effect": "readonly", "isolation": True, "resources": ["acct:a"]},
        "EXP-FALSE-AUTH": bind(["acct:a"], authorized=False),
        "EXP-STR-AUTH": bind(["acct:a"], authorized="true"),
        "EXP-UNKNOWN-SIDE": {"authorized": True, "side_effect": "maybe", "isolation": True, "resources": ["acct:a"]},
        "EXP-MISS-SIDE": {"authorized": True, "isolation": True, "resources": ["acct:a"]},
        "EXP-BAD-ISOLATION": bind(["acct:a"], isolation="yes"),
        "EXP-MISS-RES": {"authorized": True, "side_effect": "readonly", "isolation": True},
        "EXP-EMPTY-RES": bind(["  ", ""]),
    }
    out = er.execute_batch(plan, bindings, perform, capacity=2)
    assert called == [], "校验不通过的项不得进入回调"
    results = out["results"]
    assert results["EXP-MISS-AUTH"]["reason"] == "missing_authorization"
    assert results["EXP-FALSE-AUTH"]["reason"] == "unauthorized"
    assert results["EXP-STR-AUTH"]["reason"] == "invalid_boolean"
    assert results["EXP-UNKNOWN-SIDE"]["reason"] == "unknown_side_effect"
    assert results["EXP-MISS-SIDE"]["reason"] == "unknown_side_effect"
    assert results["EXP-BAD-ISOLATION"]["reason"] == "invalid_boolean"
    assert results["EXP-MISS-RES"]["reason"] == "missing_resources"
    assert results["EXP-EMPTY-RES"]["reason"] == "invalid_resources"
    for ident in bindings:
        assert results[ident]["status"] == "not_executed", ident
    assert out["dispatched"] == []


def test_write_requires_explicit_authorization_and_clear_scope():
    called = []
    release = threading.Event()

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        if ident == "EXP-W-OK":
            return {"status": "completed", "item_id": ident}
        return {"status": "completed", "item_id": ident}

    plan = make_plan([make_item(i) for i in (
        "EXP-W-NOAUTH", "EXP-W-NOSCOPE", "EXP-W-BLANK", "EXP-W-OK")])
    bindings = {
        "EXP-W-NOAUTH": {"authorized": False, "side_effect": "write", "isolation": True,
                         "resources": ["form:1"], "write_scope": ["form:1"]},
        "EXP-W-NOSCOPE": {"authorized": True, "side_effect": "write", "isolation": True,
                          "resources": ["form:1"]},
        "EXP-W-BLANK": {"authorized": True, "side_effect": "write", "isolation": True,
                        "resources": ["form:1"], "write_scope": ["   "]},
        "EXP-W-OK": bind(["form:2"], side_effect="write", write_scope=["form:2"]),
    }
    out = er.execute_batch(plan, bindings, perform, capacity=2)
    assert called == ["EXP-W-OK"]
    assert out["results"]["EXP-W-NOAUTH"]["reason"] == "unauthorized"
    assert out["results"]["EXP-W-NOSCOPE"]["reason"] == "write_scope_unclear"
    assert out["results"]["EXP-W-BLANK"]["reason"] == "write_scope_unclear"
    assert out["results"]["EXP-W-OK"]["status"] == "completed"


# ---------------------------------------------------------------------------
# 3.1 B.1 返修：write_scope 作为规范化资源键并入占用/冲突/冻结；缺 item_id 不误放行
# ---------------------------------------------------------------------------

def test_write_same_scope_different_accounts_never_overlap():
    a_started, b_started, release_a = threading.Event(), threading.Event(), threading.Event()
    tracker = Tracker()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            if ident == "EXP-A":
                a_started.set()
                assert release_a.wait(5), "A 未释放"
            else:
                b_started.set()
            return {"status": "completed", "item_id": ident}
        finally:
            tracker.leave(ident)

    plan = make_plan([make_item("EXP-A", risk="high"), make_item("EXP-B")])
    bindings = {
        "EXP-A": bind(["account:A"], side_effect="write", write_scope=["page:123"]),
        "EXP-B": bind(["account:B"], side_effect="write", write_scope=["page:123"]),
    }
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2)))
    thread.start()
    assert a_started.wait(5)
    assert not b_started.wait(0.15), "相同写范围不同账号不得重叠（B.1 反例）"
    release_a.set()
    thread.join(10)
    assert not thread.is_alive()
    out = holder["out"]
    assert tracker.max_active == 1
    assert out["results"]["EXP-A"]["status"] == "completed"
    assert out["results"]["EXP-B"]["status"] == "completed"
    assert out["results"]["EXP-A"]["conflict_keys"] == ["account:a", "page:123"]
    assert out["results"]["EXP-B"]["conflict_keys"] == ["account:b", "page:123"]


def test_write_scope_conflicts_with_read_resource_after_normalization():
    w_started, r_started, release_w = threading.Event(), threading.Event(), threading.Event()
    tracker = Tracker()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            if ident == "EXP-W":
                w_started.set()
                assert release_w.wait(5), "W 未释放"
            else:
                r_started.set()
            return {"status": "completed", "item_id": ident}
        finally:
            tracker.leave(ident)

    plan = make_plan([make_item("EXP-W", risk="high"), make_item("EXP-R")])
    bindings = {
        "EXP-W": bind(["account:A"], side_effect="write", write_scope=["  Page:123  "]),
        "EXP-R": bind([" PAGE:123 "]),
    }
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2)))
    thread.start()
    assert w_started.wait(5)
    assert not r_started.wait(0.15), "写范围与读取资源规范化后共享同一键，不得重叠"
    release_w.set()
    thread.join(10)
    assert not thread.is_alive()
    out = holder["out"]
    assert tracker.max_active == 1
    assert out["results"]["EXP-W"]["status"] == "completed"
    assert out["results"]["EXP-R"]["status"] == "completed"
    assert out["results"]["EXP-W"]["write_scope"] == ["page:123"]
    assert out["results"]["EXP-W"]["conflict_keys"] == ["account:a", "page:123"]
    assert out["results"]["EXP-R"]["conflict_keys"] == ["page:123"]


def test_write_scope_different_targets_can_run_in_parallel():
    started_1, started_2, release = threading.Event(), threading.Event(), threading.Event()
    tracker = Tracker()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            (started_1 if ident == "EXP-W1" else started_2).set()
            assert release.wait(5), "W 未释放"
            return {"status": "completed", "item_id": ident}
        finally:
            tracker.leave(ident)

    plan = make_plan([make_item("EXP-W1", risk="high"), make_item("EXP-W2", risk="high")])
    bindings = {
        "EXP-W1": bind(["account:A"], side_effect="write", write_scope=["page:111"]),
        "EXP-W2": bind(["account:B"], side_effect="write", write_scope=["page:222"]),
    }
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2)))
    thread.start()
    assert started_1.wait(5) and started_2.wait(5), "异写目标应可并行启动"
    assert tracker.max_active == 2
    release.set()
    thread.join(10)
    assert not thread.is_alive()
    out = holder["out"]
    assert out["results"]["EXP-W1"]["status"] == "completed"
    assert out["results"]["EXP-W2"]["status"] == "completed"


def test_mixed_invalid_write_scope_keys_rejected_not_silently_dropped():
    called = []

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        return {"status": "completed", "item_id": ident}

    plan = make_plan([make_item(i) for i in ("EXP-MIX-EMPTY", "EXP-MIX-TYPE", "EXP-MIX-OK")])
    bindings = {
        "EXP-MIX-EMPTY": bind(["account:A"], side_effect="write", write_scope=["page:123", ""]),
        "EXP-MIX-TYPE": bind(["account:B"], side_effect="write", write_scope=["page:123", 123]),
        "EXP-MIX-OK": bind(["account:C"], side_effect="write", write_scope=[" page:456 "]),
    }
    out = er.execute_batch(plan, bindings, perform, capacity=2)
    assert called == ["EXP-MIX-OK"], "混杂非法写范围键不得被静默丢弃或执行"
    assert out["results"]["EXP-MIX-EMPTY"]["status"] == "not_executed"
    assert out["results"]["EXP-MIX-EMPTY"]["reason"] == "invalid_write_scope"
    assert out["results"]["EXP-MIX-TYPE"]["status"] == "not_executed"
    assert out["results"]["EXP-MIX-TYPE"]["reason"] == "invalid_write_scope"
    assert out["results"]["EXP-MIX-OK"]["status"] == "completed"
    assert out["results"]["EXP-MIX-OK"]["write_scope"] == ["page:456"]


def test_completed_without_item_id_is_rejected_and_does_not_release_dependency():
    called, callbacks = [], []

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        if ident == "EXP-A":
            return {"status": "completed", "observed": "缺 item_id 的结果"}
        return {"status": "completed", "item_id": ident}

    plan = make_plan([
        make_item("EXP-A", risk="high"),
        make_item("EXP-B"),
        make_item("EXP-C"),
    ])
    bindings = {
        "EXP-A": bind(["account:A"]),
        "EXP-B": bind(["account:B"], depends_on=["EXP-A"]),
        "EXP-C": bind(["account:C"]),
    }
    out = er.execute_batch(plan, bindings, perform, capacity=2,
                           on_result=lambda rec: callbacks.append(rec["item_id"]))
    assert "EXP-B" not in called, "缺 item_id 的 completed 不得放行依赖后继"
    assert out["results"]["EXP-A"]["status"] == "rejected"
    assert out["results"]["EXP-A"]["reason"] == "identity_missing"
    assert out["results"]["EXP-B"]["status"] == "not_executed"
    assert out["results"]["EXP-B"]["reason"] == "dependency_failed"
    assert out["results"]["EXP-C"]["status"] == "completed"
    assert "EXP-A" not in callbacks, "身份不完整的 rejected 结果不得进入证据回调"
    assert "EXP-B" not in callbacks


# ---------------------------------------------------------------------------
# 4. 依赖链 / 前置失败 / 环 / 未知依赖 / 重复 ID / 范围不扩充
# ---------------------------------------------------------------------------

def test_dependency_chain_only_releases_after_predecessor_completed():
    order = []
    a_started = threading.Event()
    release_a = threading.Event()

    def perform(ident, binding, evidence_dir):
        order.append(("start", ident))
        if ident == "EXP-A":
            a_started.set()
            assert release_a.wait(5)
        order.append(("end", ident))
        return {"status": "completed", "item_id": ident}

    plan = make_plan([make_item("EXP-A"), make_item("EXP-B"), make_item("EXP-C")])
    bindings = {
        "EXP-A": bind(["acct:a"]),
        "EXP-B": bind(["acct:b"], depends_on=["EXP-A"]),
        "EXP-C": bind(["acct:c"], depends_on=["EXP-B"]),
    }
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=3)))
    thread.start()
    assert a_started.wait(5)
    time.sleep(0.15)
    assert order == [("start", "EXP-A")], "依赖未完成时后继不得启动"
    release_a.set()
    thread.join(10)
    assert not thread.is_alive()
    assert order == [("start", "EXP-A"), ("end", "EXP-A"),
                     ("start", "EXP-B"), ("end", "EXP-B"),
                     ("start", "EXP-C"), ("end", "EXP-C")]
    out = holder["out"]
    assert all(out["results"][i]["status"] == "completed" for i in ("EXP-A", "EXP-B", "EXP-C"))


def test_dependency_failed_cycle_unknown_and_duplicate_ids():
    called = []

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        return {"status": "failed", "item_id": ident, "reason": "前置步骤失败"}

    plan = make_plan([make_item(i) for i in (
        "EXP-FAIL", "EXP-AFTER", "EXP-CYC-1", "EXP-CYC-2", "EXP-SELF", "EXP-UNKNOWN-DEP")])
    bindings = {
        "EXP-FAIL": bind(["acct:1"]),
        "EXP-AFTER": bind(["acct:2"], depends_on=["EXP-FAIL"]),
        "EXP-CYC-1": bind(["acct:3"], depends_on=["EXP-CYC-2"]),
        "EXP-CYC-2": bind(["acct:4"], depends_on=["EXP-CYC-1"]),
        "EXP-SELF": bind(["acct:5"], depends_on=["EXP-SELF"]),
        "EXP-UNKNOWN-DEP": bind(["acct:6"], depends_on=["EXP-OUTSIDE"]),
        # bindings 中多出的条目不得被扩充执行
        "EXP-OUTSIDE": bind(["acct:7"]),
    }
    out = er.execute_batch(plan, bindings, perform, capacity=2)
    assert called == ["EXP-FAIL"]
    assert out["results"]["EXP-FAIL"]["status"] == "failed"
    assert out["results"]["EXP-AFTER"]["status"] == "not_executed"
    assert out["results"]["EXP-AFTER"]["reason"] == "dependency_failed"
    assert out["results"]["EXP-CYC-1"]["reason"] == "dependency_cycle"
    assert out["results"]["EXP-CYC-2"]["reason"] == "dependency_cycle"
    assert out["results"]["EXP-SELF"]["reason"] == "dependency_cycle"
    assert out["results"]["EXP-UNKNOWN-DEP"]["reason"] == "unknown_dependency"
    assert "EXP-OUTSIDE" not in out["results"]

    # 重复 ID：任何动作前拒绝
    dup_called = []
    with pytest.raises(ValueError):
        er.execute_batch(["EXP-A", "EXP-A"], {"EXP-A": bind()},
                         lambda *a: dup_called.append(a), capacity=2)
    assert dup_called == []


def test_exception_no_retry_and_unknown_return_is_not_success():
    calls = {}

    def perform(ident, binding, evidence_dir):
        calls[ident] = calls.get(ident, 0) + 1
        if ident == "EXP-RAISE":
            raise RuntimeError("boom")
        if ident == "EXP-UNKNOWN":
            return {"status": "weird", "item_id": ident}
        if ident == "EXP-NONE":
            return "not-a-dict"
        return {"status": "completed", "item_id": ident}

    plan = make_plan([make_item(i) for i in (
        "EXP-RAISE", "EXP-DEP-RAISE", "EXP-UNKNOWN", "EXP-NONE", "EXP-INDEP")])
    bindings = {
        "EXP-RAISE": bind(["acct:1"]),
        "EXP-DEP-RAISE": bind(["acct:2"], depends_on=["EXP-RAISE"]),
        "EXP-UNKNOWN": bind(["acct:3"]),
        "EXP-NONE": bind(["acct:4"]),
        "EXP-INDEP": bind(["acct:5"]),
    }
    out = er.execute_batch(plan, bindings, perform, capacity=2)
    assert calls["EXP-RAISE"] == 1, "异常不得自动重试"
    assert out["results"]["EXP-RAISE"]["status"] == "error"
    assert "boom" in out["results"]["EXP-RAISE"]["reason"]
    assert out["results"]["EXP-DEP-RAISE"]["status"] == "not_executed"
    assert out["results"]["EXP-DEP-RAISE"]["reason"] == "dependency_failed"
    assert out["results"]["EXP-UNKNOWN"]["status"] == "unknown"
    assert out["results"]["EXP-NONE"]["status"] == "unknown"
    assert out["results"]["EXP-INDEP"]["status"] == "completed"


# ---------------------------------------------------------------------------
# 5. 写入未决 / 超时 / 停派但排空 / 主线程单写
# ---------------------------------------------------------------------------

def test_unresolved_write_freezes_resources_stops_dispatch_and_drains_inflight():
    b_started, release_b = threading.Event(), threading.Event()
    c_called = []
    callbacks = []
    tracker = Tracker()

    def perform(ident, binding, evidence_dir):
        tracker.enter(ident)
        try:
            if ident == "EXP-WRITE":
                return {"status": "unknown", "item_id": ident}
            if ident == "EXP-B":
                b_started.set()
                assert release_b.wait(5), "B 未释放"
                return {"status": "completed", "item_id": ident}
            c_called.append(ident)
            return {"status": "completed", "item_id": ident}
        finally:
            tracker.leave(ident)

    plan = make_plan([make_item("EXP-WRITE", risk="high"), make_item("EXP-B"), make_item("EXP-C")])
    bindings = {
        "EXP-WRITE": bind([" Account:Bob ", "form:1"], side_effect="write", write_scope=["form:1"]),
        "EXP-B": bind(["tenant:inflight"]),   # 在途独立动作，写未决后仍需排空
        "EXP-C": bind(["form:1"]),            # 与未决写共享冻结资源，停派后不得执行
    }
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2,
                                on_result=lambda rec: callbacks.append((rec["item_id"], rec["status"])))))
    thread.start()
    assert b_started.wait(5), "EXP-B 应在写未决前进入在途"
    # 让 EXP-WRITE 先完成并触发联锁；B 仍被屏障挡住等待排空
    deadline = time.monotonic() + 5
    while not holder.get("out") and thread.is_alive() and time.monotonic() < deadline:
        if any(cid == "EXP-WRITE" for cid, _ in callbacks):
            break
        time.sleep(0.01)
    assert any(cid == "EXP-WRITE" for cid, _ in callbacks), "写未决结果未在主线程收回"
    assert "EXP-C" not in [c[0] for c in callbacks], "停派后不得再派发 C"
    release_b.set()
    thread.join(10)
    assert not thread.is_alive(), "退出前必须排空在途 B"

    out = holder["out"]
    assert out["stopped"] is True
    assert out["halt"] is not None
    assert "exp-write" not in out["frozen_resources"]  # 冻结的是规范化资源键而不是条目标识
    assert "account:bob" in out["frozen_resources"]
    assert "form:1" in out["frozen_resources"]
    assert out["results"]["EXP-WRITE"]["status"] == "unknown"
    assert out["results"]["EXP-B"]["status"] == "completed"
    assert out["results"]["EXP-C"]["status"] == "not_executed"
    assert "stopped" in out["results"]["EXP-C"]["reason"]
    assert c_called == []
    assert tracker.calls["EXP-WRITE"] == 1 and tracker.calls["EXP-B"] == 1


def test_timeout_does_not_pretend_thread_finished_and_stops_dispatch():
    started, finished, release = threading.Event(), threading.Event(), threading.Event()
    callback_records = []
    c_calls = []

    def perform(ident, binding, evidence_dir):
        if ident == "EXP-SLOW":
            started.set()
            assert release.wait(5), "慢动作未被释放"
            finished.set()
            return {"status": "completed", "item_id": ident, "late": True}
        c_calls.append(ident)
        return {"status": "completed", "item_id": ident}

    def releaser():
        assert started.wait(5)
        time.sleep(0.25)
        release.set()

    plan = make_plan([make_item("EXP-SLOW", risk="high"), make_item("EXP-C")])
    bindings = {
        "EXP-SLOW": bind(["acct:slow"], side_effect="write", write_scope=["acct:slow"]),
        "EXP-C": bind(["acct:c"]),
    }
    threading.Thread(target=releaser, daemon=True).start()
    out = er.execute_batch(plan, bindings, perform, capacity=1, timeout=0.05,
                           on_result=lambda rec: callback_records.append((rec["item_id"], rec["status"])))
    # 返回时慢线程已真实结束（未假装结束）
    assert finished.is_set(), "超时后必须等待已发动作真实收回"
    assert c_calls == [], "超时触发安全联锁后不得再派发"
    rec = out["results"]["EXP-SLOW"]
    assert rec["status"] == "timeout"
    assert rec.get("worker_finished") is True
    assert rec["status"] != "completed", "超时不得伪装成功"
    assert rec.get("result") is None, "迟到返回不得被当作成功结果"
    assert out["results"]["EXP-C"]["status"] == "not_executed"
    assert "timeout" in out["results"]["EXP-C"]["reason"]
    assert out["stopped"] is True
    assert callback_records == [("EXP-SLOW", "timeout")], "超时项只回调一次，迟到返回不重复回调"
    assert "acct:slow" in out["frozen_resources"]


def test_on_result_stop_signal_drains_inflight_and_blocks_pending():
    release_b, b_started = threading.Event(), threading.Event()
    seen = []
    c_calls = []

    def perform(ident, binding, evidence_dir):
        if ident == "EXP-A":
            return {"status": "completed", "item_id": ident}
        if ident == "EXP-B":
            b_started.set()
            assert release_b.wait(5)
            return {"status": "completed", "item_id": ident}
        c_calls.append(ident)
        return {"status": "completed", "item_id": ident}

    def on_result(rec):
        seen.append(rec["item_id"])
        if rec["item_id"] == "EXP-A":
            return {"stop": True, "reason": "发现新入口需重排后续"}
        return None

    plan = make_plan([make_item("EXP-A"), make_item("EXP-B"), make_item("EXP-C")])
    bindings = {i: bind([f"acct:{i}"]) for i in ("EXP-A", "EXP-B", "EXP-C")}
    holder = {}
    thread = threading.Thread(target=lambda: holder.setdefault(
        "out", er.execute_batch(plan, bindings, perform, capacity=2, on_result=on_result)))
    thread.start()
    assert b_started.wait(5)
    deadline = time.monotonic() + 5
    while "EXP-A" not in seen and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == ["EXP-A"]
    release_b.set()
    thread.join(10)
    assert not thread.is_alive()
    out = holder["out"]
    assert seen == ["EXP-A", "EXP-B"], "停派后在途项仍须按完成顺序回调收回"
    assert out["results"]["EXP-B"]["status"] == "completed"
    assert out["results"]["EXP-C"]["status"] == "not_executed"
    assert "stopped" in out["results"]["EXP-C"]["reason"]
    assert c_calls == []
    assert out["stopped"] is True
    assert out["halt"]["reason"] == "发现新入口需重排后续"


def test_callbacks_main_thread_single_writer_and_completion_order():
    main_ident = threading.get_ident()
    callback_threads = []
    callback_order = []
    active_callbacks = 0
    max_callbacks = 0
    lock = threading.Lock()
    worker_idents = {}
    ledger_writes = []  # 由 on_result 在主线程单写

    def perform(ident, binding, evidence_dir):
        worker_idents[ident] = threading.get_ident()
        time.sleep(0.02)
        return {"status": "completed", "item_id": ident}

    def on_result(rec):
        nonlocal active_callbacks, max_callbacks
        callback_threads.append(threading.get_ident())
        with lock:
            active_callbacks += 1
            max_callbacks = max(max_callbacks, active_callbacks)
        time.sleep(0.01)
        ledger_writes.append(rec["item_id"])
        callback_order.append(rec["item_id"])
        with lock:
            active_callbacks -= 1
        return None

    plan = make_plan([make_item("EXP-1"), make_item("EXP-2"), make_item("EXP-3")])
    bindings = {i: bind([f"acct:{i}"]) for i in ("EXP-1", "EXP-2", "EXP-3")}
    out = er.execute_batch(plan, bindings, perform, capacity=3, on_result=on_result)
    assert all(thread_id == main_ident for thread_id in callback_threads), "on_result 必须在主线程调用"
    assert max_callbacks == 1, "on_result 不得并发重入"
    assert all(thread_id != main_ident for thread_id in worker_idents.values()), "动作应在独立工作线程"
    assert callback_order == out["order"], "on_result 顺序应与完成顺序一致"
    assert sorted(ledger_writes) == ["EXP-1", "EXP-2", "EXP-3"]
    assert out["results"]["EXP-1"]["status"] == "completed"
    assert all("verdict" not in rec for rec in out["results"].values()), "完成不得自动等价于验证通过"


# ---------------------------------------------------------------------------
# 6. 证据身份绑定 / 拒绝错配或覆盖 / 分目录
# ---------------------------------------------------------------------------

def test_evidence_bound_per_item_and_rejects_identity_mismatch_overwrite_and_reuse(tmp_path):
    evidence_root = tmp_path / "evidence"
    existing = evidence_root / "EXP-REUSE"
    existing.mkdir(parents=True)
    (existing / "old.txt").write_text("old", encoding="utf-8")
    called = []
    callback_ids = []

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        if ident == "EXP-REUSE":
            return {"status": "completed", "item_id": ident}
        if ident == "EXP-MISMATCH-ID":
            return {"status": "completed", "item_id": "EXP-OTHER"}
        if ident == "EXP-MISMATCH-EVIDENCE":
            wrong = evidence_root / "EXP-GOOD" / "stolen.txt"
            return {"status": "completed", "item_id": ident, "evidence": [str(wrong)]}
        if ident == "EXP-DUP-EVIDENCE":
            return {"status": "completed", "item_id": ident, "evidence_id": "EV-1"}
        if ident == "EXP-DUP-EVIDENCE-2":
            return {"status": "completed", "item_id": ident, "evidence_id": "EV-1"}
        if ident == "EXP-GOOD":
            file = Path(evidence_dir) / "evidence.json"
            file.write_text(json.dumps({"item_id": ident}), encoding="utf-8")
            return {"status": "completed", "item_id": ident, "evidence": [str(file)],
                    "evidence_id": f"EV-{ident}"}
        if ident == "EXP-GOOD-2":
            file = Path(evidence_dir) / "evidence.json"
            file.write_text(json.dumps({"item_id": ident}), encoding="utf-8")
            return {"status": "completed", "item_id": ident, "evidence": [str(file)]}
        raise AssertionError(ident)

    ids = ["EXP-REUSE", "EXP-MISMATCH-ID", "EXP-MISMATCH-EVIDENCE",
           "EXP-DUP-EVIDENCE", "EXP-DUP-EVIDENCE-2", "EXP-GOOD", "EXP-GOOD-2"]
    plan = make_plan([make_item(i) for i in ids])
    bindings = {i: bind([f"acct:{i}"]) for i in ids}
    out = er.execute_batch(plan, bindings, perform, capacity=2, evidence_root=evidence_root,
                           on_result=lambda rec: callback_ids.append(rec["item_id"]))
    assert "EXP-REUSE" not in called, "已有证据目录不得被覆盖复用"
    assert out["results"]["EXP-REUSE"]["status"] == "not_executed"
    assert out["results"]["EXP-REUSE"]["reason"] == "evidence_dir_exists"
    assert (existing / "old.txt").read_text(encoding="utf-8") == "old"
    assert out["results"]["EXP-MISMATCH-ID"]["status"] == "rejected"
    assert out["results"]["EXP-MISMATCH-ID"]["reason"] == "identity_mismatch"
    assert out["results"]["EXP-MISMATCH-EVIDENCE"]["status"] == "rejected"
    assert out["results"]["EXP-MISMATCH-EVIDENCE"]["reason"] == "evidence_identity_mismatch"
    assert out["results"]["EXP-GOOD"]["status"] == "completed"
    assert out["results"]["EXP-GOOD-2"]["status"] == "completed"
    assert out["results"]["EXP-GOOD"]["evidence_dir"] != out["results"]["EXP-GOOD-2"]["evidence_dir"]
    assert Path(out["results"]["EXP-GOOD"]["evidence_dir"]).name == "EXP-GOOD"
    assert Path(out["results"]["EXP-GOOD-2"]["evidence_dir"]).name == "EXP-GOOD-2"
    # 同一 evidence_id 第二次出现被拒绝，不得覆盖已有证据记录
    assert {out["results"]["EXP-DUP-EVIDENCE"]["status"],
            out["results"]["EXP-DUP-EVIDENCE-2"]["status"]} == {"completed", "rejected"}
    assert "evidence_overwrite" in {out["results"]["EXP-DUP-EVIDENCE"]["reason"],
                                    out["results"]["EXP-DUP-EVIDENCE-2"]["reason"]}
    # 错配条目不得进入主线程证据处理回调
    assert "EXP-MISMATCH-ID" not in callback_ids
    assert "EXP-MISMATCH-EVIDENCE" not in callback_ids
    assert "EXP-REUSE" not in callback_ids


# ---------------------------------------------------------------------------
# 7. 串并行业务事实一致
# ---------------------------------------------------------------------------

def test_serial_and_parallel_business_facts_identical():
    def make_perform():
        def perform(ident, binding, evidence_dir):
            time.sleep({"EXP-A": 0.03, "EXP-B": 0.01, "EXP-C": 0.02}[ident])
            return {"status": "completed", "item_id": ident,
                    "business": {"item": ident, "count": len(ident) % 7,
                                 "value": f"值-{ident}"}}
        return perform

    plan = make_plan([make_item("EXP-A"), make_item("EXP-B"), make_item("EXP-C")])
    bindings = {i: bind([f"acct:{i}"]) for i in ("EXP-A", "EXP-B", "EXP-C")}
    captured_serial, captured_parallel = {}, {}

    def capture(target):
        def on_result(rec):
            target[rec["item_id"]] = {"status": rec["status"], "business": rec["result"]["business"],
                                      "result_status": rec["result"]["status"]}
        return on_result

    serial = er.execute_batch(plan, bindings, make_perform(), capacity=1,
                              on_result=capture(captured_serial))
    parallel = er.execute_batch(plan, bindings, make_perform(), capacity=2,
                                on_result=capture(captured_parallel))
    assert captured_serial == captured_parallel
    for ident in ("EXP-A", "EXP-B", "EXP-C"):
        assert serial["results"][ident]["result"]["business"] == \
            parallel["results"][ident]["result"]["business"]
        assert serial["results"][ident]["status"] == parallel["results"][ident]["status"] == "completed"


# ---------------------------------------------------------------------------
# 8. 真实 build_batch_plan 入口：阻塞项/未绑定项不进入回调
# ---------------------------------------------------------------------------

def test_real_batch_plan_blocked_and_unbound_items_never_enter_perform(tmp_path):
    done_evidence = tmp_path / "done.txt"
    done_evidence.write_text("已完成证据", encoding="utf-8")
    plan = make_plan([
        make_item("EXP-READY", risk="high"),
        make_item("EXP-BLOCKED", blocked_reason="等待测试数据"),
        make_item("EXP-SIDE-PENDING", side_effect_pending=True),
        make_item("EXP-DONE", status="PASS", observation="已通过", evidence_paths=[str(done_evidence)]),
    ], batch_size=5)
    assert plan["batches"] == [["EXP-READY"]]
    called = []

    def perform(ident, binding, evidence_dir):
        called.append(ident)
        return {"status": "completed", "item_id": ident}

    bindings = {i: bind([f"acct:{i}"]) for i in (
        "EXP-READY", "EXP-BLOCKED", "EXP-SIDE-PENDING", "EXP-DONE", "EXP-UNBOUND")}
    out = er.execute_batch(plan, bindings, perform, capacity=2)
    assert called == ["EXP-READY"]
    assert list(out["results"].keys()) == ["EXP-READY"]
    assert out["results"]["EXP-READY"]["status"] == "completed"
    for blocked in ("EXP-BLOCKED", "EXP-SIDE-PENDING", "EXP-DONE", "EXP-UNBOUND"):
        assert blocked not in out["results"]

    # 页面通道均不可用：整批转 blocked_with_recovery，可执行批次为空
    blocked_plan = make_plan([make_item("EXP-1"), make_item("EXP-2")], batch_size=5,
                             caps=CAPS_PAGE_MISSING)
    assert blocked_plan["batches"] == []
    assert {b["id"] for b in blocked_plan["blocked_with_recovery"]} == {"EXP-1", "EXP-2"}
    called2 = []
    out2 = er.execute_batch(blocked_plan, {"EXP-1": bind(), "EXP-2": bind()},
                            lambda *a: called2.append(a), capacity=2)
    assert called2 == []
    assert out2["results"] == {} and out2["entries"] == []


# ---------------------------------------------------------------------------
# 9. 真实双 Chromium 上下文 + 双回环服务因果重叠与隔离验收
# ---------------------------------------------------------------------------

class _CausalServer:
    """独立回环服务：记录请求开始/响应，按事件等待另一个服务的请求，不使用固定 sleep。"""

    def __init__(self, name, page_markup, wait_event=None):
        self.name = name
        self.page_markup = page_markup
        self.wait_event = wait_event
        self.timeline = None
        self.lock = None
        self.hits = 0
        self.wait_signal = None
        self.response_waited = False
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):  # noqa: N802
                if self.path.split("?")[0] != f"/{owner.name.lower()}":
                    self.send_response(404)
                    self.end_headers()
                    return
                with owner.lock:
                    owner.hits += 1
                    owner.timeline.append(f"{owner.name}-request-start")
                if owner.wait_signal is not None:
                    owner.wait_signal.set()
                if owner.wait_event is not None:
                    signaled = owner.wait_event.wait(15)
                    owner.response_waited = signaled
                    if not signaled:
                        with owner.lock:
                            owner.timeline.append(f"{owner.name}-wait-timeout")
                with owner.lock:
                    owner.timeline.append(f"{owner.name}-response")
                body = owner.page_markup.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Set-Cookie", f"owner={owner.name}; Path=/")
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/{self.name.lower()}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self, lock, timeline):
        self.lock, self.timeline = lock, timeline
        self.thread.start()


def test_real_two_chromium_contexts_overlap_causal_order_and_isolation(tmp_path):
    if sync_playwright is None:
        pytest.skip("playwright 未安装：跳过真实双浏览器重叠验收")

    lock = threading.Lock()
    timeline = []
    b_seen = threading.Event()
    a_started = threading.Event()
    page_a = ('<!doctype html><html><body><div id="value">页面甲-A</div>'
              '<script>localStorage.setItem("session-owner","A-storage");</script></body></html>')
    page_b = ('<!doctype html><html><body><div id="value">页面乙-B</div>'
              '<script>localStorage.setItem("session-owner","B-storage");</script></body></html>')
    server_a = _CausalServer("A", page_a, wait_event=b_seen)
    server_b = _CausalServer("B", page_b)
    server_a.wait_signal = a_started
    server_b.wait_signal = b_seen
    server_a.start(lock, timeline)
    server_b.start(lock, timeline)

    evidence_root = tmp_path / "browser-evidence"
    plan = make_plan([make_item("EXP-A"), make_item("EXP-B")], batch_size=5)
    assert plan["batches"] == [["EXP-A", "EXP-B"]]
    bindings = {i: bind([f"browser:ctx-{i}"]) for i in ("EXP-A", "EXP-B")}
    callback_records = []
    callback_threads = []

    def perform(ident, binding, evidence_dir):
        # 每个工作线程独立创建/销毁 Playwright 驱动、浏览器与隔离上下文，不跨线程共享同步对象
        pw = sync_playwright().start()
        browser = None
        context = None
        try:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()
            if ident == "EXP-A":
                page.goto(server_a.url, wait_until="load", timeout=20000)
            else:
                # B 等 A 请求开始在因果上先出现，随后 B 的独立服务被请求并唤醒 A 的响应
                assert a_started.wait(10), "A 请求未开始，B 无法形成因果重叠"
                page.goto(server_b.url, wait_until="load", timeout=20000)
            value = page.inner_text("#value")
            storage = page.evaluate("() => ({local: localStorage.getItem('session-owner'), "
                                    "cookie: document.cookie})")
            evidence_file = Path(evidence_dir) / f"{ident}.json"
            payload = {"item_id": ident, "value": value, "storage": storage,
                       "url": page.url}
            evidence_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return {"status": "completed", "item_id": ident,
                    "observed": {"value": value, "storage": storage,
                                 "server_url": page.url},
                    "evidence": [str(evidence_file)]}
        finally:
            if context is not None:
                context.close()
            if browser is not None:
                browser.close()
            pw.stop()

    def on_result(rec):
        callback_threads.append(threading.get_ident())
        if rec["status"] == "completed":
            evidence_path = Path(rec["result"]["evidence"][0])
            assert evidence_path.is_file()
            assert evidence_path.parent.name == rec["item_id"]
            doc = json.loads(evidence_path.read_text(encoding="utf-8"))
            assert doc["item_id"] == rec["item_id"]
            assert rec["result"]["item_id"] == rec["item_id"]
        callback_records.append(rec)

    out = er.execute_batch(plan, bindings, perform, capacity=2,
                           on_result=on_result, evidence_root=evidence_root, timeout=30)

    try:
        assert out["results"]["EXP-A"]["status"] == "completed", out["results"]["EXP-A"]
        assert out["results"]["EXP-B"]["status"] == "completed", out["results"]["EXP-B"]
        # 服务端因果顺序：A 请求开始 → B 请求 → A 返回；A 的响应用带超时事件等 B 被请求
        assert server_a.wait_signal is not None and a_started.is_set()
        assert server_b.wait_signal is not None and server_b.wait_signal.is_set()
        assert server_a.response_waited is True, "A 响应应等待 B 请求事件后才返回"
        assert timeline == ["A-request-start", "B-request-start", "B-response", "A-response"], timeline
        assert server_a.hits == 1 and server_b.hits == 1, "服务端目标各只被请求一次"
        # 页面值与身份/存储隔离，证据互不串
        a_obs = out["results"]["EXP-A"]["result"]["observed"]
        b_obs = out["results"]["EXP-B"]["result"]["observed"]
        assert a_obs["value"] == "页面甲-A"
        assert b_obs["value"] == "页面乙-B"
        assert a_obs["storage"]["local"] == "A-storage"
        assert b_obs["storage"]["local"] == "B-storage"
        assert "owner=A" in a_obs["storage"]["cookie"] and "owner=B" not in a_obs["storage"]["cookie"]
        assert "owner=B" in b_obs["storage"]["cookie"] and "owner=A" not in b_obs["storage"]["cookie"]
        assert a_obs["server_url"] == server_a.url
        assert b_obs["server_url"] == server_b.url
        dir_a = Path(out["results"]["EXP-A"]["evidence_dir"])
        dir_b = Path(out["results"]["EXP-B"]["evidence_dir"])
        assert dir_a != dir_b and dir_a.name == "EXP-A" and dir_b.name == "EXP-B"
        assert sorted(p.name for p in dir_a.iterdir()) == ["EXP-A.json"]
        assert sorted(p.name for p in dir_b.iterdir()) == ["EXP-B.json"]
        assert json.loads((dir_a / "EXP-A.json").read_text(encoding="utf-8"))["value"] == "页面甲-A"
        assert json.loads((dir_b / "EXP-B.json").read_text(encoding="utf-8"))["value"] == "页面乙-B"
        assert len(callback_records) == 2
        assert {rec["item_id"] for rec in callback_records} == {"EXP-A", "EXP-B"}
        assert all(tid == threading.get_ident() for tid in callback_threads)
    finally:
        server_a.server.shutdown()
        server_b.server.shutdown()
        server_a.server.server_close()
        server_b.server.server_close()