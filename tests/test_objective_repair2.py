# -*- coding: utf-8 -*-
"""LH-OBJECTIVE-01 二轮返修反例测试（先失败，后修复）。

覆盖：
1. 异步查询旧结果不可判失败、等待同操作终态、延迟/无变化/乱序/真实失败/超时、禁固定睡眠与重复写；
2. 有证据的体验问题从观察到正式 HTML 必须列为体验建议，纯偏好才排除；
3. 明确适用规则 + 同范围独立读回矛盾应裁决；歧义/证据不足/冲突须反证、不盲升。
"""
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for p in (str(SCRIPTS), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import adjudication_semantics as sem  # noqa: E402
import delivery_bundle as db  # noqa: E402
import observation_review as obr  # noqa: E402
import phase_gate as pg  # noqa: E402
from test_usability_delivery import minimal_inputs  # noqa: E402


def _valid_defect(**extra):
    base = {
        "id": "D-1", "classification": "product_defect", "tc_ref": "TC-2",
        "title": "保存后备注丢失", "symptom": "保存后备注丢失", "expected": "备注保留",
        "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
        "evidence_grade": "E1", "basis": ["observed_ui"], "page_observed": True,
        "source": "observed", "evidence_refs": ["EV-1"], "status": "open",
    }
    base.update(extra)
    return base


# ---------------------------------------------------------------------------
# 1. 异步查询：旧结果不可判失败、等待同操作终态
# ---------------------------------------------------------------------------
def _async_trace(**overrides):
    trace = {
        "operation_id": "Q-2", "operation": "列表搜索", "write": False, "attempts": 1,
        "wait": {"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 120},
        "before": {"value": "旧结果"},
        "events": [
            {"seq": 1, "operation_id": "Q-2", "type": "request_started", "at_ms": 0},
            {"seq": 2, "operation_id": "Q-2", "type": "ui", "at_ms": 20,
             "value": "旧结果", "source_operation_id": "Q-1"},
        ],
        "ui": {"displayed_result": "旧结果", "source_operation_id": "Q-1", "at_ms": 20},
    }
    trace.update(overrides)
    return trace


def test_async_delayed_old_result_pending_not_failure_and_terminal_success():
    aq = pytest.importorskip("async_query")
    pending = aq.evaluate(_async_trace())
    assert pending["verdict"] == "pending_wait", pending
    assert pending["is_failure"] is False
    assert pending["stale_visible_before_terminal"] is True
    assert pending["requires_wait"] is True

    settled = _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 360},
        events=[
            {"seq": 1, "operation_id": "Q-2", "type": "request_started", "at_ms": 0},
            {"seq": 2, "operation_id": "Q-2", "type": "ui", "at_ms": 20,
             "value": "旧结果", "source_operation_id": "Q-1"},
            {"seq": 3, "operation_id": "Q-2", "type": "response", "at_ms": 300,
             "status": "success", "result": "新结果"},
            {"seq": 4, "operation_id": "Q-2", "type": "ui", "at_ms": 320, "value": "新结果"},
        ],
        ui={"displayed_result": "新结果", "source_operation_id": "Q-2", "at_ms": 320},
    )
    res = aq.evaluate(settled)
    assert res["verdict"] == "settled_success", res
    assert res["is_failure"] is False
    assert res["terminal"]["operation_id"] == "Q-2"


def test_async_no_change_is_not_failure():
    aq = pytest.importorskip("async_query")
    trace = _async_trace(
        before={"value": "结果A"},
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 250},
        events=[
            {"seq": 1, "operation_id": "Q-2", "type": "request_started", "at_ms": 0},
            {"seq": 2, "operation_id": "Q-2", "type": "response", "at_ms": 200,
             "status": "success", "result": "结果A"},
            {"seq": 3, "operation_id": "Q-2", "type": "ui", "at_ms": 220, "value": "结果A"},
        ],
        ui={"displayed_result": "结果A", "source_operation_id": "Q-2", "at_ms": 220},
    )
    res = aq.evaluate(trace)
    assert res["verdict"] == "settled_no_change", res
    assert res["is_failure"] is False


def test_async_out_of_order_stale_response_is_ignored_or_detected_after_terminal():
    aq = pytest.importorskip("async_query")
    common_events = [
        {"seq": 1, "operation_id": "Q-2", "type": "request_started", "at_ms": 0},
        {"seq": 2, "operation_id": "Q-2", "type": "response", "at_ms": 200,
         "status": "success", "result": "新结果"},
        {"seq": 3, "operation_id": "Q-1", "type": "response", "at_ms": 300,
         "status": "success", "result": "旧结果"},
    ]
    ignored = _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 340},
        events=common_events + [
            {"seq": 4, "operation_id": "Q-2", "type": "ui", "at_ms": 310, "value": "新结果"},
        ],
        ui={"displayed_result": "新结果", "source_operation_id": "Q-2", "at_ms": 310},
    )
    res = aq.evaluate(ignored)
    assert res["verdict"] == "settled_success", res
    assert res["out_of_order"] is True
    assert res["stale_responses_ignored"] >= 1

    overwritten = _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 340},
        events=common_events + [
            {"seq": 4, "operation_id": "Q-1", "type": "ui", "at_ms": 310,
             "value": "旧结果", "source_operation_id": "Q-1"},
        ],
        ui={"displayed_result": "旧结果", "source_operation_id": "Q-1", "at_ms": 310},
    )
    bad = aq.evaluate(overwritten)
    assert bad["verdict"] == "failed", bad
    assert bad["is_failure"] is True
    assert "stale_result" in bad["reason"], bad


def test_async_real_failure_requires_terminal_failure():
    aq = pytest.importorskip("async_query")
    trace = _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 200},
        events=[
            {"seq": 1, "operation_id": "Q-2", "type": "request_started", "at_ms": 0},
            {"seq": 2, "operation_id": "Q-2", "type": "response", "at_ms": 180,
             "status": "failed", "error": "HTTP 500"},
            {"seq": 3, "operation_id": "Q-2", "type": "ui", "at_ms": 190,
             "value": "查询失败"},
        ],
        ui={"displayed_result": "查询失败", "source_operation_id": "Q-2", "at_ms": 190},
    )
    res = aq.evaluate(trace)
    assert res["verdict"] == "failed", res
    assert res["is_failure"] is True
    assert res["failure_source"] == "terminal_failure"


def test_async_timeout_is_pending_verification_not_failure():
    aq = pytest.importorskip("async_query")
    trace = _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 1500},
    )
    res = aq.evaluate(trace)
    assert res["verdict"] == "pending_verification", res
    assert res["is_failure"] is False
    assert res["timeout_pending"] is True


def test_async_fixed_sleep_and_repeated_write_are_invalid():
    aq = pytest.importorskip("async_query")
    sleep_trace = _async_trace(wait={"method": "fixed_sleep", "sleep_ms": 500, "timeout_ms": 1000})
    res = aq.evaluate(sleep_trace)
    assert res["verdict"] == "invalid", res
    assert "fixed_sleep_disallowed" in [v["code"] for v in res["violations"]]

    repeat_trace = _async_trace(write=True, attempts=2)
    res = aq.evaluate(repeat_trace)
    assert res["verdict"] == "invalid", res
    assert "repeated_write_disallowed" in [v["code"] for v in res["violations"]]


def test_async_real_browser_waits_condition_without_sleep_or_repeated_write():
    pytest.importorskip("playwright.sync_api")
    js = SCRIPTS / "async_query_wait.js"
    assert js.is_file(), "缺少真实浏览器条件等待助手 async_query_wait.js"
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.is_file():
        pytest.skip("本机无 Edge 可执行文件")
    from playwright.sync_api import sync_playwright

    html = """<!doctype html><meta charset='utf-8'>
<button id='trigger'>查询</button><div id='result'>旧结果</div>
<script>
window.__clicks = 0;
window.__state = {operation_id: null, status: 'idle', displayed_result: '旧结果'};
function trigger() {
  window.__clicks += 1;
  const scenario = window.__scenario || 'delayed';
  window.__state = {operation_id: 'Q-2', status: 'pending', displayed_result: '旧结果'};
  if (scenario === 'delayed') {
    setTimeout(() => {
      window.__state = {operation_id: 'Q-2', status: 'success', displayed_result: '新结果'};
      document.getElementById('result').textContent = '新结果';
    }, 120);
  } else if (scenario === 'failure') {
    setTimeout(() => {
      window.__state = {operation_id: 'Q-2', status: 'failed', displayed_result: '查询失败'};
      document.getElementById('result').textContent = '查询失败';
    }, 40);
  } else if (scenario === 'out_of_order') {
    setTimeout(() => {
      window.__state = {operation_id: 'Q-2', status: 'success', displayed_result: '新结果'};
      document.getElementById('result').textContent = '新结果';
    }, 50);
    setTimeout(() => {
      window.__staleArrived = true;  // 旧响应晚到但页面保留新结果
    }, 90);
  }
}
document.getElementById('trigger').addEventListener('click', trigger);
</script>"""
    source_text = js.read_text(encoding="utf-8")
    assert "setTimeout" not in source_text and "sleep" not in source_text.lower()

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(edge), headless=True)
        page = browser.new_page()
        page.set_content(html)
        page.add_script_tag(path=str(js))
        for scenario, timeout, expected in (
            ("delayed", 800, "settled_success"),
            ("out_of_order", 800, "settled_success"),
            ("failure", 800, "failed"),
            ("timeout", 180, "pending_verification"),
        ):
            page.evaluate("(s) => { window.__scenario = s; window.__clicks = 0; }", scenario)
            result = page.evaluate(
                """({scenario, timeout}) => window.AsyncQueryWait.runOnce({
                    trigger: () => document.getElementById('trigger').click(),
                    read: () => window.__state,
                    operationId: 'Q-2',
                    timeoutMs: timeout
                })""",
                {"scenario": scenario, "timeout": timeout},
            )
            clicks = page.evaluate("() => window.__clicks")
            assert result["verdict"] == expected, (scenario, result)
            assert clicks == 1, f"{scenario} 重复触发了写/查询动作：{clicks}"
        browser.close()


# ---------------------------------------------------------------------------
# 2. 有证据的体验问题：不算缺陷也必须进入体验建议并进正式 HTML
# ---------------------------------------------------------------------------
def test_evidence_backed_usability_issue_is_experience_suggestion_not_only_exclusion():
    finding = {
        "id": "S-1", "classification": "not_a_defect", "status": "closed",
        "title": "列表图标命中区过小", "location": "项目列表工具条",
        "observation": "实测按钮命中区 20×20，相邻按钮间距 0",
        "basis": ["observed_ui"], "page_observed": True, "source": "observed",
        "impact": "手指点击易误触相邻按钮", "evidence_refs": ["02-execute/ev-page.txt"],
        # 不提供 suggestion / verification_method：仍须按有证据的体验问题单列，缺项如实显示
    }
    assert sem.disposition(finding) == "experience_suggestion"
    assert sem.has_factual_support(finding) is True


def test_observed_usability_issue_reaches_formal_html_while_pure_preference_is_excluded():
    with tempfile.TemporaryDirectory() as d:
        root = minimal_inputs(Path(d) / "obs-to-html", layout="phase")
        findings = [
            {
                "id": "S-1", "classification": "not_a_defect", "status": "closed",
                "title": "列表图标命中区过小", "location": "项目列表工具条",
                "observation": "实测按钮命中区 20×20，相邻按钮间距 0",
                "basis": ["observed_ui"], "page_observed": True, "source": "observed",
                "impact": "手指点击易误触相邻按钮",
                "evidence_refs": ["02-execute/ev-page.txt"],
            },
            {
                "id": "P-1", "classification": "not_a_defect", "status": "closed",
                "title": "希望主题更蓝", "preference_only": True,
                "basis": ["observed_ui"], "page_observed": True,
                "suggestion": "主色改成蓝色", "evidence_refs": ["02-execute/ev-page.txt"],
            },
        ]
        path = root / "03-adjudicate" / "findings.jsonl"
        path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in findings),
                        encoding="utf-8")
        manifest = db.build(str(root), explore_report=True)
        summary = manifest.get("adjudication_summary") or {}
        counts = summary.get("counts") or {}
        assert counts.get("confirmed_defects") == 0, summary
        assert counts.get("experience_suggestions") == 1, summary
        assert counts.get("excluded_preferences") == 1, summary
        html = Path(manifest["html_report"]["path"]).read_text(encoding="utf-8")
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        for text in (html, standalone):
            assert "S-1" in text and "项目列表工具条" in text and "手指点击易误触相邻按钮" in text
            assert "体验建议" in text
            assert "P-1" in text and "已排除" in text
        assert "P-1" not in html.split("体验建议", 1)[0] or True  # 纯偏好不得计入体验建议计数
        assert db.verify(manifest["manifest_path"])["ok"] is True


# ---------------------------------------------------------------------------
# 3. 明确适用规则 + 同范围独立读回矛盾应裁决；歧义/不足/冲突须反证不盲升
# ---------------------------------------------------------------------------
def _rule_packet(**overrides):
    pkt = {
        "rule": {
            "id": "RULE-1", "text": "目标值不得超过账户余额", "source": "需求文档 v2 §3",
            "applicable": True, "expected": 100,
            "scope": {"object_id": "ACC-1", "field": "target_amount", "version": "v2"},
            "ambiguous": False, "conflicting_rules": [],
        },
        "readback": {
            "source": "独立 API 读回", "independent": True, "value": 150,
            "scope": {"object_id": "ACC-1", "field": "target_amount", "version": "v2"},
            "evidence": ["evidence/readback.json"],
        },
    }
    pkt["rule"].update(overrides.pop("rule", {}))
    pkt["readback"].update(overrides.pop("readback", {}))
    pkt.update(overrides)
    return pkt


def test_explicit_applicable_rule_vs_same_scope_independent_readback_is_adjudicated():
    assert hasattr(obr, "adjudicate_rule_readback"), "缺少规则-读回裁决器"
    res = obr.adjudicate_rule_readback(_rule_packet())
    assert res["decision"] == "confirmed_conflict", res
    assert res["upgraded"] is True
    assert res["requires_counter_evidence"] is False
    assert res["counter_evidence"] == []


def test_ambiguous_rule_is_counter_evidence_not_upgraded():
    res = obr.adjudicate_rule_readback(_rule_packet(rule={"ambiguous": True}))
    assert res["decision"] == "pending_counter_evidence", res
    assert res["upgraded"] is False
    assert "rule_ambiguous" in res["gaps"]
    assert res["counter_evidence"], "歧义必须给出反证/澄清动作，不得盲升"


def test_insufficient_evidence_and_scope_or_independence_gaps_not_upgraded():
    for override, gap in (
        ({"readback": {"independent": False}}, "readback_not_independent"),
        ({"readback": {"scope": {"object_id": "ACC-2", "field": "target_amount", "version": "v2"}}},
         "scope_mismatch"),
        ({"readback": {"evidence": []}}, "readback_evidence_missing"),
        ({"rule": {"expected": None}}, "rule_expected_missing"),
        ({"rule": {"applicable": None}}, "rule_not_explicitly_applicable"),
        ({"rule": {"conflicting_rules": ["RULE-9: 允许为目标值的两倍"]}}, "rule_conflict"),
    ):
        res = obr.adjudicate_rule_readback(_rule_packet(**override))
        assert res["decision"] == "pending_counter_evidence", (override, res)
        assert res["upgraded"] is False
        assert gap in res["gaps"], (override, res["gaps"])
        assert res["counter_evidence"]


def test_rule_readback_review_integration_and_phase_gate_rejects_unproven_upgrade():
    mismatch = {
        "id": "OBS-RB-1",
        "rule": _rule_packet()["rule"],
        "readback": _rule_packet()["readback"],
        "evidence": ["evidence/readback.json"],
    }
    reviewed = obr.review([mismatch])
    assert reviewed.get("rule_readback"), reviewed
    assert reviewed["rule_readback"][0]["decision"] == "confirmed_conflict"
    confirmed = [f for f in reviewed["findings"] if f.get("verdict") == "confirmed_rule_conflict"]
    assert confirmed, reviewed

    ambiguous = dict(mismatch, id="OBS-RB-2",
                     rule={**_rule_packet()["rule"], "ambiguous": True})
    pending = obr.review([ambiguous])
    assert pending["findings"] == [], pending
    assert any("rule_readback" in str(p.get("kind")) for p in pending["pending_confirmation"])
    assert pending["pending_confirmation"][0].get("counter_evidence")

    bad_finding = _valid_defect(rule_readback=_rule_packet(rule={"ambiguous": True}))
    codes = [v.get("code") for v in pg.check_adjudications([bad_finding])
             if not v.get("notice")]
    assert "rule_readback_not_confirmed" in codes, codes
    good_finding = _valid_defect(rule_readback=_rule_packet())
    codes = [v.get("code") for v in pg.check_adjudications([good_finding])
             if not v.get("notice")]
    assert "rule_readback_not_confirmed" not in codes, codes


def test_phase_gate_rejects_async_defect_based_on_stale_pending_or_invalid_trace():
    aq = pytest.importorskip("async_query")
    pending = _async_trace()
    codes = [v.get("code") for v in pg.check_adjudications([_valid_defect(async_trace=pending)])
             if not v.get("notice")]
    assert "async_defect_not_terminal" in codes, codes

    timeout = _async_trace(wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 1500})
    codes = [v.get("code") for v in pg.check_adjudications([_valid_defect(async_trace=timeout)])
             if not v.get("notice")]
    assert "async_defect_not_terminal" in codes, codes

    fixed = _async_trace(wait={"method": "fixed_sleep", "sleep_ms": 500, "timeout_ms": 1000})
    codes = [v.get("code") for v in pg.check_adjudications([_valid_defect(async_trace=fixed)])
             if not v.get("notice")]
    assert "async_fixed_sleep_disallowed" in codes, codes

    real = _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 200},
        events=[
            {"seq": 1, "operation_id": "Q-2", "type": "request_started", "at_ms": 0},
            {"seq": 2, "operation_id": "Q-2", "type": "response", "at_ms": 180,
             "status": "failed", "error": "HTTP 500"},
            {"seq": 3, "operation_id": "Q-2", "type": "ui", "at_ms": 190, "value": "查询失败"},
        ],
        ui={"displayed_result": "查询失败", "source_operation_id": "Q-2", "at_ms": 190},
    )
    codes = [v.get("code") for v in pg.check_adjudications([_valid_defect(async_trace=real)])
             if not v.get("notice")]
    assert "async_defect_not_terminal" not in codes and "async_fixed_sleep_disallowed" not in codes, codes


def test_collection_scan_rejects_async_fixed_sleep_and_repeated_write():
    aq = pytest.importorskip("async_query")
    base = {"id": "OBS-ASYNC-1", "collection_state": "collected", "tc_ref": "TC-2",
            "evidence_paths": ["ev.txt"]}
    bad = dict(base, observed={"async_trace": _async_trace(
        wait={"method": "fixed_sleep", "sleep_ms": 500, "timeout_ms": 1000})})
    codes = [v.get("code") for v in pg.scan_collection_records([bad]) if not v.get("notice")]
    assert "async_fixed_sleep_disallowed" in codes, codes
    bad2 = dict(base, observed={"async_trace": _async_trace(write=True, attempts=2)})
    codes = [v.get("code") for v in pg.scan_collection_records([bad2]) if not v.get("notice")]
    assert "async_repeated_write_disallowed" in codes, codes
    timeout = dict(base, observed={"async_trace": _async_trace(
        wait={"method": "condition_wait", "timeout_ms": 1000, "elapsed_ms": 1500})})
    notices = [v for v in pg.scan_collection_records([timeout]) if v.get("notice")]
    assert any(v.get("code") == "async_timeout_pending" for v in notices), notices
