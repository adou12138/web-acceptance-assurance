# -*- coding: utf-8 -*-
"""LH-GOAL-REVIEW S3b：现场采集补接（生产观察器可选局部观察接口 → observation_to_lead → 既有 S3 流程到报告）。

真实浏览器（本机 Edge + Playwright）打开本地临时页面，仅通过生产
`scripts/browser_observer.js` 的 `snapshotLocalField` / `observeLocalField`
读取显式局部范围的 DOM 事实（不点击、不注入业务逻辑）；宿主只做真实操作和
显式声明动作语义/期望字段/实测复跑计数。测试不手写 before/after 选择数、
hint_text 或 readback 字段替代采集。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for _p in (str(SCRIPTS), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import adjudication_semantics as sem  # noqa: E402
import delivery_bundle as db  # noqa: E402
import field_signals as fs  # noqa: E402
import observation_to_lead as otl  # noqa: E402
import phase_gate as pg  # noqa: E402
from test_usability_delivery import minimal_inputs  # noqa: E402

OBSERVER_PATH = SCRIPTS / "browser_observer.js"
FIELD_SIGNALS_CLI = SCRIPTS / "field_signals.py"
PHASE_GATE_CLI = SCRIPTS / "phase_gate.py"
OTL_CLI = SCRIPTS / "observation_to_lead.py"

HTML_LOST = """<!doctype html><meta charset='utf-8'>
<div id='scope' data-object-id='LIST-A'>
 <div id='summary'>已勾选 0 项</div>
 <ul id='list'>
  <li><label><input type='checkbox'>项目甲</label></li>
  <li><label><input type='checkbox'>项目乙</label></li>
  <li><label><input type='checkbox'>项目丙</label></li>
 </ul>
 <input type='password' id='secret-password' value='SECRET-INPUT-A-999'>
 <button id='run'>执行汇总</button>
 <div id='result'>待执行</div>
</div>
<script>
const boxes = [...document.querySelectorAll('#scope input[type=checkbox]')];
function sync(){ document.getElementById('summary').textContent = '已勾选 ' + boxes.filter(b=>b.checked).length + ' 项'; }
boxes.forEach(b=>b.addEventListener('change', sync));
let runs = 0;
document.getElementById('run').addEventListener('click', ()=>{
  document.getElementById('result').textContent = '汇总中';
  setTimeout(()=>{
    boxes.forEach(b=>{ b.checked = false; });
    sync();
    runs += 1;
    document.getElementById('result').textContent = '汇总完成';
    document.body.dataset.settled = String(runs);
  }, 70);
});
sync();
</script>"""

HTML_NORMAL_DELAY = """<!doctype html><meta charset='utf-8'>
<div id='scope' data-object-id='LIST-B'>
 <div id='summary'>Selected 0 of 3</div>
 <ul>
  <li><label><input type='checkbox'>Alpha</label></li>
  <li><label><input type='checkbox'>Beta</label></li>
  <li><label><input type='checkbox'>Gamma</label></li>
 </ul>
 <button id='reload'>Refresh totals</button>
</div>
<script>
const boxes = [...document.querySelectorAll('#scope input[type=checkbox]')];
const chosen = new Set();
function sync(){ boxes.forEach((b,i)=>{ b.checked = chosen.has(i); });
  document.getElementById('summary').textContent = 'Selected ' + chosen.size + ' of 3'; }
boxes.forEach((b,i)=>b.addEventListener('change', ()=>{ b.checked ? chosen.add(i) : chosen.delete(i); sync(); }));
document.getElementById('reload').addEventListener('click', ()=>{
  const keep = new Set(chosen);
  boxes.forEach(b=>{ b.checked = false; });
  document.getElementById('summary').textContent = 'Loading…';
  setTimeout(()=>{ chosen.clear(); keep.forEach(i=>chosen.add(i)); sync(); document.body.dataset.settled = '1'; }, 120);
});
sync();
</script>"""

HTML_LEGAL_CLEAR = """<!doctype html><meta charset='utf-8'>
<div id='scope' data-object-id='LIST-C'>
 <div id='summary'>当前选中 0 行</div>
 <table>
  <tr><td><input type='checkbox'>行A</td></tr>
  <tr><td><input type='checkbox'>行B</td></tr>
 </table>
 <button id='clear-all'>取消全部选择</button>
</div>
<script>
const boxes = [...document.querySelectorAll('#scope input[type=checkbox]')];
function sync(){ document.getElementById('summary').textContent = '当前选中 ' + boxes.filter(b=>b.checked).length + ' 行'; }
boxes.forEach(b=>b.addEventListener('change', sync));
document.getElementById('clear-all').addEventListener('click', ()=>{
  boxes.forEach(b=>{ b.checked = false; }); sync(); document.body.dataset.cleared = '1';
});
sync();
</script>"""

HTML_MISSING_SCOPE = """<!doctype html><meta charset='utf-8'>
<div id='scope' data-object-id='LIST-X'>
 <input type='checkbox' checked>甲
 <input type='checkbox' checked>乙
 <button id='go'>刷新</button>
</div>
<script>
document.getElementById('go').addEventListener('click', ()=>{
  document.getElementById('scope').remove();
});
</script>"""

HTML_UNSTABLE = """<!doctype html><meta charset='utf-8'>
<div id='scope' data-object-id='LIST-U'>
 <input type='checkbox' checked>甲
 <input type='checkbox' checked>乙
 <button id='go'>刷新</button>
</div>
<script>
document.getElementById('go').addEventListener('click', ()=>{
  const boxes = [...document.querySelectorAll('#scope input[type=checkbox]')];
  const timer = setInterval(()=>{ boxes[0].checked = !boxes[0].checked; }, 30);
  setTimeout(()=>clearInterval(timer), 700);
});
</script>"""

HTML_RULE_INCOMPLETE = """<!doctype html><meta charset='utf-8'>
<div id='rule-area' data-object-id='BILL-A'>
 <div class='rule-tip'>每满 200 立减 30，剩余抵扣额度在下次结算时继续使用</div>
 <table id='bill'><tr><th>优惠金额</th><td>50</td></tr></table>
 <input type='text' id='secret-rule' value='SECRET-RULE-INPUT-777'>
</div>"""

HTML_RULE_COMPLETE = """<!doctype html><meta charset='utf-8'>
<div id='rule-area' data-object-id='BILL-B'>
 <div class='rule-tip'>Spend 150 or more and save 20 automatically.</div>
 <table id='bill'>
  <tr><th>discount</th><td>20</td></tr>
  <tr><th>threshold</th><td>150</td></tr>
 </table>
 <input type='password' id='secret-rule-b' value='SECRET-RULE-INPUT-888'>
</div>"""


def _observer_call(page, method, args):
    source = OBSERVER_PATH.read_text(encoding="utf-8")
    script = "(async (args) => { const api = " + source + "; return await api." + method + "(args); })"
    return page.evaluate(script, args)


def _collect_default(page):
    source = OBSERVER_PATH.read_text(encoding="utf-8")
    return page.evaluate("(opts) => { const api = " + source + "; return api.collect(opts || {}); }", {})


def _capture_scenarios():
    """在生产观察器接口上跑真实本地页面，返回各场景的观察器结果（不手写事实）。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise unittest.SkipTest("未安装 playwright，跳过本地浏览器采集实测")
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.is_file():
        raise unittest.SkipTest("本机无 Edge 可执行文件，跳过本地浏览器采集实测")
    captured = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(edge), headless=True)
        pages = []

        def fresh(html):
            page = browser.new_page()
            pages.append(page)
            page.set_content(html)
            return page

        # 0) 默认 collect 不得新增字段或变重
        page = fresh(HTML_LOST)
        captured["default_collect"] = _collect_default(page)
        captured["default_collect_keys"] = sorted(captured["default_collect"].keys())

        # A/A2：选择丢失 + 宿主真实复跑并计数额外操作（两次同对象同操作，用于去重）
        for key, action_id in (("lost", "A1"), ("lost_dup", "A2")):
            page = fresh(HTML_LOST)
            scope = {"selector": "#scope", "objectId": "LIST-A"}
            page.locator("#scope input[type=checkbox]").nth(0).check()
            page.locator("#scope input[type=checkbox]").nth(1).check()
            before = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
            page.locator("#run").click()
            page.wait_for_function("() => document.body.dataset.settled === '1'")
            immediate = _observer_call(page, "snapshotLocalField", {
                "kind": "selection", "scope": scope, "waitForStable": False})
            settled = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
            # 真实复跑：宿主重新勾选两项并再次执行；按真实宿主操作计数（2 次勾选 + 1 次执行）
            host_actions = {"rerun": 0}

            def counted(locator, method, *a, **kw):
                host_actions["rerun"] += 1
                return getattr(locator, method)(*a, **kw)

            counted(page.locator("#scope input[type=checkbox]").nth(0), "check")
            counted(page.locator("#scope input[type=checkbox]").nth(1), "check")
            counted(page.locator("#run"), "click")
            page.wait_for_function("() => document.body.dataset.settled === '2'")
            result = _observer_call(page, "observeLocalField", {
                "kind": "selection", "scope": scope, "operation": "执行汇总",
                "before": before, "after": immediate, "settledAfter": settled,
                "rerun": {"observed": True, "extra_clicks": host_actions["rerun"]},
            })
            captured[key] = {"observer": result, "before": before, "immediate": immediate,
                             "settled": settled, "rerun_host_actions": host_actions["rerun"]}

        # B：正常延迟——立即快照 0，稳定快照恢复 2（观察器只读采样，不点击）
        page = fresh(HTML_NORMAL_DELAY)
        scope = {"selector": "#scope", "objectId": "LIST-B"}
        page.locator("#scope input[type=checkbox]").nth(0).check()
        page.locator("#scope input[type=checkbox]").nth(1).check()
        before = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        page.locator("#reload").click()
        immediate = _observer_call(page, "snapshotLocalField", {
            "kind": "selection", "scope": scope, "waitForStable": False})
        settled = _observer_call(page, "snapshotLocalField", {
            "kind": "selection", "scope": scope, "quietMs": 220, "timeoutMs": 1200})
        result = _observer_call(page, "observeLocalField", {
            "kind": "selection", "scope": scope, "operation": "Refresh totals",
            "before": before, "after": immediate, "settledAfter": settled,
        })
        captured["delay"] = {"observer": result, "before": before, "immediate": immediate, "settled": settled}

        # C：合法清空——清空语义由宿主显式声明，观察器不读按钮文案/标识猜意图
        page = fresh(HTML_LEGAL_CLEAR)
        scope = {"selector": "#scope", "objectId": "LIST-C"}
        page.locator("#scope input[type=checkbox]").nth(0).check()
        page.locator("#scope input[type=checkbox]").nth(1).check()
        before = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        page.locator("#clear-all").click()
        page.wait_for_function("() => document.body.dataset.cleared === '1'")
        after = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        result = _observer_call(page, "observeLocalField", {
            "kind": "selection", "scope": scope, "operation": "取消全部选择",
            "before": before, "after": after, "clearTrigger": "explicit_clear",
        })
        captured["clear"] = {"observer": result, "before": before, "after": after}

        # D：选择丢失但宿主未实测复跑（待补证）
        page = fresh(HTML_LOST)
        scope = {"selector": "#scope", "objectId": "LIST-D"}
        page.locator("#scope input[type=checkbox]").nth(0).check()
        page.locator("#scope input[type=checkbox]").nth(1).check()
        before = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        page.locator("#run").click()
        page.wait_for_function("() => document.body.dataset.settled === '1'")
        after = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        result = _observer_call(page, "observeLocalField", {
            "kind": "selection", "scope": scope, "operation": "执行汇总",
            "before": before, "after": after,
        })
        captured["pending"] = {"observer": result, "before": before, "after": after}

        # E：规则提示与现场读回不全（中文不同文案；读回表缺声明要核对的字段）
        page = fresh(HTML_RULE_INCOMPLETE)
        result = _observer_call(page, "observeLocalField", {
            "kind": "rule_hint",
            "objectId": "BILL-A",
            "operation": "结算摘要核对",
            "hint": {"selector": ".rule-tip", "source": "页面规则提示条"},
            "expectedFields": ["优惠金额", "剩余额度"],
            "readback": {"selector": "#bill", "source": "同页结算摘要只读"},
        })
        captured["rule_incomplete"] = {"observer": result}

        # F：另一套文案，同页读回字段齐全——但观察器读的是同页 DOM，非独立读回，不能自动关闭
        page = fresh(HTML_RULE_COMPLETE)
        result = _observer_call(page, "observeLocalField", {
            "kind": "rule_hint",
            "objectId": "BILL-B",
            "operation": "discount summary check",
            "hint": {"selector": ".rule-tip", "source": "page rule tip"},
            "expectedFields": ["discount", "threshold"],
            "readback": {"selector": "#bill", "source": "same page summary table"},
        })
        captured["rule_complete"] = {"observer": result}

        # G：操作后对象作用域被页面自身移除——缺失不得当 0，也不得猜成清空
        page = fresh(HTML_MISSING_SCOPE)
        scope = {"selector": "#scope", "objectId": "LIST-X"}
        before = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        page.locator("#go").click()
        after = _observer_call(page, "snapshotLocalField", {
            "kind": "selection", "scope": scope, "waitForStable": False})
        result = _observer_call(page, "observeLocalField", {
            "kind": "selection", "scope": scope, "operation": "刷新",
            "before": before, "after": after,
        })
        captured["missing_scope"] = {"observer": result, "before": before, "after": after}

        # H：页面持续变化，稳定快照超时——保留待核实，不把不稳定读数当终态
        page = fresh(HTML_UNSTABLE)
        scope = {"selector": "#scope", "objectId": "LIST-U"}
        before = _observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
        page.locator("#go").click()
        immediate = _observer_call(page, "snapshotLocalField", {
            "kind": "selection", "scope": scope, "waitForStable": False})
        settled = _observer_call(page, "snapshotLocalField", {
            "kind": "selection", "scope": scope, "quietMs": 80, "timeoutMs": 180})
        result = _observer_call(page, "observeLocalField", {
            "kind": "selection", "scope": scope, "operation": "刷新",
            "before": before, "after": immediate, "settledAfter": settled,
        })
        captured["unstable"] = {"observer": result, "before": before,
                                "immediate": immediate, "settled": settled}

        for opened in pages:
            opened.close()
        browser.close()
    return captured


class ObserverCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenes = _capture_scenarios()

    def test_default_collect_unchanged_and_local_interface_exported(self):
        default = self.scenes["default_collect"]
        self.assertNotIn("fieldObservations", default)
        self.assertEqual(self.scenes["default_collect_keys"], sorted([
            "schemaVersion", "status", "target", "page", "coverage", "observation_limits",
            "attackSurface", "candidates", "focusedInput", "findings", "confirmedBugs",
            "performance", "limitations",
        ]))
        # 默认轻量观察结果与新增局部观察接口互相独立，原有字段与 schema 保持不变
        self.assertEqual(default["schemaVersion"], "1.0")
        source = OBSERVER_PATH.read_text(encoding="utf-8")
        for name in ("snapshotLocalField", "observeLocalField"):
            self.assertIn(name, source)

    def test_observer_results_carry_real_dom_facts_without_input_values(self):
        lost = self.scenes["lost"]
        self.assertEqual(lost["rerun_host_actions"], 3)
        self.assertEqual(lost["before"]["selection"], {"total": 3, "selected": 2})
        self.assertEqual(lost["immediate"]["selection"], {"total": 3, "selected": 0})
        self.assertEqual(lost["settled"]["selection"], {"total": 3, "selected": 0})
        self.assertTrue(lost["before"]["stable"])
        self.assertTrue(lost["settled"]["stable"])
        lost_json = json.dumps(lost["observer"], ensure_ascii=False)
        for secret in ("SECRET-INPUT-A-999", "项目甲", "项目乙", "项目丙"):
            self.assertNotIn(secret, lost_json)

        delay = self.scenes["delay"]
        self.assertEqual(delay["immediate"]["selection"]["selected"], 0)
        self.assertEqual(delay["settled"]["selection"]["selected"], 2)
        self.assertTrue(delay["settled"]["stable"], delay["settled"])
        delay_block = delay["observer"]["fieldObservations"][0]
        self.assertEqual(delay_block["after"]["selected"], 0)
        self.assertEqual(delay_block["settled_after"]["selected"], 2)

        incomplete = self.scenes["rule_incomplete"]["observer"]["fieldObservations"][0]
        self.assertIn("剩余抵扣额度", incomplete["hint_text"])
        self.assertEqual(set(incomplete["readback"]["fields"]), {"优惠金额"})
        self.assertIs(incomplete["readback"]["independent"], False)
        complete = self.scenes["rule_complete"]["observer"]["fieldObservations"][0]
        self.assertIn("Spend 150", complete["hint_text"])
        self.assertEqual(set(complete["readback"]["fields"]), {"discount", "threshold"})
        self.assertIs(complete["readback"]["independent"], False)
        all_rule_json = json.dumps([
            self.scenes["rule_incomplete"]["observer"],
            self.scenes["rule_complete"]["observer"],
        ], ensure_ascii=False)
        for secret in ("SECRET-RULE-INPUT-777", "SECRET-RULE-INPUT-888"):
            self.assertNotIn(secret, all_rule_json)

    def test_uncertain_and_unstable_snapshots_keep_pending_not_zero_or_closed(self):
        missing = self.scenes["missing_scope"]
        self.assertFalse(missing["after"]["found"])
        missing_block = missing["observer"]["fieldObservations"][0]
        self.assertTrue(missing_block.get("uncertainty"), missing_block)
        self.assertIsNone(missing_block.get("after"))
        obs_missing = fs.extract_field_signals([{
            "id": "OBS-ACT-X", "page_url": "about:blank",
            "observed": {"field_observations": [missing_block]},
            "evidence_paths": ["02-execute/evidence/x.json"],
        }])
        self.assertEqual(len(obs_missing), 1)
        self.assertEqual(obs_missing[0]["status"], "pending_verification", obs_missing)
        self.assertIn("保留待核实", obs_missing[0]["observation"])
        self.assertTrue(obs_missing[0]["next_action"])
        draft = fs.finding_drafts(obs_missing)[0]
        self.assertEqual(draft["classification"], "not_a_defect")
        self.assertEqual(sem.disposition(draft), "risk")

        unstable = self.scenes["unstable"]
        self.assertFalse(unstable["settled"]["stable"])
        unstable_block = unstable["observer"]["fieldObservations"][0]
        self.assertTrue(unstable_block.get("uncertainty"), unstable_block)
        obs_unstable = fs.extract_field_signals([{
            "id": "OBS-ACT-U", "page_url": "about:blank",
            "observed": {"field_observations": [unstable_block]},
            "evidence_paths": ["02-execute/evidence/u.json"],
        }])
        self.assertEqual(len(obs_unstable), 1)
        self.assertEqual(obs_unstable[0]["status"], "pending_verification", obs_unstable)
        self.assertNotEqual(obs_unstable[0]["status"], "confirmed_extra_operation")

    def test_real_observer_results_flow_through_s3_to_formal_report(self):
        scenes = self.scenes
        with tempfile.TemporaryDirectory() as d:
            root = minimal_inputs(Path(d) / "s3b-e2e", layout="phase")
            evdir = root / "02-execute" / "evidence"
            evdir.mkdir(parents=True, exist_ok=True)

            def observer_record(action_id, scene_key, tc_ref="TC-1", target_ref=None):
                observer = scenes[scene_key]["observer"]
                rel = f"02-execute/evidence/observer-{action_id}.json"
                (root / rel).write_text(json.dumps(observer, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
                block = observer["fieldObservations"][0]
                collect = {"hooksInstalled": True, "windowFindings": [],
                           "newEvents": {"errors": [], "requests": []}}
                rec, _ = otl.convert(
                    collect, action_id, tc_ref, block.get("page_url") or "about:blank",
                    rel, "background-noise", action_type="click",
                    target_ref=target_ref or block.get("object_id"),
                    observer_result=observer)
                return rec

            records = [{
                "id": "EV-1", "tc_ref": "TC-1", "collection_state": "collected",
                "observed": {"note": "普通观察：与两类现场信号无关，不要求新增字段"},
                "evidence_paths": ["02-execute/ev-page.txt"],
            }]
            records.append(observer_record("A1", "lost"))
            records.append(observer_record("A2", "lost_dup"))
            records.append(observer_record("B1", "delay"))
            records.append(observer_record("C1", "clear"))
            records.append(observer_record("D1", "pending"))
            records.append(observer_record("E1", "rule_incomplete"))
            records.append(observer_record("F1", "rule_complete"))

            # 生产观察器输出经执行入口落成采集记录后必须能过 scan-collection（只记事实与 lead）
            codes = [v.get("code") for v in pg.scan_collection_records(records)
                     if not v.get("notice")]
            self.assertEqual(codes, [], codes)
            for rec in records[1:]:
                self.assertEqual(len(rec["observed"]["field_observations"]), 1)
                self.assertIn("现场采集字段", rec["lead"]["suspicion"])

            collection_path = root / "02-execute" / "collection.jsonl"
            collection_path.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
                encoding="utf-8")
            findings_path = root / "03-adjudicate" / "findings.jsonl"

            old_report = root / "final" / "验收报告.html"
            old_report.parent.mkdir(parents=True, exist_ok=True)
            old_report.write_text("旧版正式报告占位", encoding="utf-8")
            old_bytes = old_report.read_bytes()
            check = subprocess.run(
                [sys.executable, str(PHASE_GATE_CLI), "check-adjudication",
                 str(findings_path), "--collection", str(collection_path)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
            payload = json.loads(check.stdout)
            unaddressed = [v for v in payload["violations"] if not v.get("notice")
                           and v["code"] == "field_signal_unaddressed"]
            self.assertEqual(len(unaddressed), 4, payload["violations"])
            self.assertTrue(all(v.get("next_action") for v in unaddressed), unaddressed)

            rejected = db.build(str(root), explore_report=True)
            self.assertEqual(rejected["html_report"]["state"], "rejected", rejected["html_report"])
            self.assertIn("field_signal_unaddressed", rejected["html_report"]["reason"])
            self.assertEqual(old_report.read_bytes(), old_bytes, "拒签时旧报告原件必须保持不变")

            applied = subprocess.run(
                [sys.executable, str(FIELD_SIGNALS_CLI), "apply",
                 "--collection", str(collection_path),
                 "--findings", str(findings_path), "--out", str(findings_path)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            applied_payload = json.loads(applied.stdout)
            self.assertEqual(applied_payload["added"], 4, applied_payload)
            self.assertEqual(applied_payload["observations"]["total"], 6, applied_payload)
            self.assertEqual(applied_payload["observations"]["closed"], 2, applied_payload)
            self.assertEqual(applied_payload["observations"]["open"], 4, applied_payload)
            merged = db._load_finding_records(findings_path)
            self.assertEqual(len(merged), 5, merged)  # 原 F-1 + 4 个开放信号；重复丢失信号去重
            by_kind = {}
            for item in merged:
                if item.get("signal_kind"):
                    by_kind.setdefault(item["signal_kind"], []).append(item)
            self.assertEqual(len(by_kind.get("selection_lost_on_operation", [])), 2)
            self.assertEqual(len(by_kind.get("rule_hint_readback_incomplete", [])), 2)
            confirmed = [x for x in by_kind["selection_lost_on_operation"] if x.get("impact_observed")][0]
            self.assertEqual(sem.disposition(confirmed), "experience_suggestion")
            self.assertIn("3", confirmed["impact"])
            self.assertIn("OBS-ACT-A1", confirmed["evidence_refs"])
            self.assertIn("OBS-ACT-A2", confirmed["evidence_refs"], "重复信号应合并保留两份证据")
            pending_items = [x for x in merged if x.get("signal_kind") and not x.get("impact_observed")]
            self.assertEqual(len(pending_items), 3)
            for item in pending_items:
                self.assertEqual(item["classification"], "not_a_defect")
                self.assertEqual(sem.disposition(item), "risk")
                self.assertTrue(item.get("verification_method"))
            closed_ids = {x["id"] for x in applied_payload["observations"]["closed_list"]}
            self.assertEqual(len(closed_ids), 2)
            closed_reasons = {x["close_reason"] for x in applied_payload["observations"]["closed_list"]}
            self.assertTrue(any("正常延迟" in r for r in closed_reasons), closed_reasons)
            self.assertTrue(any("合法清空" in r for r in closed_reasons), closed_reasons)

            check2 = subprocess.run(
                [sys.executable, str(PHASE_GATE_CLI), "check-adjudication",
                 str(findings_path), "--collection", str(collection_path)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(check2.returncode, 0, check2.stdout + check2.stderr)

            manifest = db.build(str(root), explore_report=True)
            html = manifest["html_report"]
            self.assertEqual(html["state"], "ok", html)
            counts = manifest["adjudication_summary"]["counts"]
            self.assertEqual(counts["confirmed_defects"], 1)
            self.assertEqual(counts["experience_suggestions"], 1)
            self.assertEqual(counts["risks"], 3)
            self.assertEqual(counts["total"], 5)
            formal = Path(html["path"]).read_text(encoding="utf-8")
            standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
            for text in (formal, standalone):
                self.assertIn(confirmed["id"], text)
                self.assertIn("复跑", text)
                for item in pending_items:
                    self.assertIn(item["id"], text)
                    self.assertIn(item["observation"], text)
                self.assertIn("显式待补证", text)
                self.assertIn("补证动作：", text)
                for closed in closed_ids:
                    self.assertNotIn(closed, text, "已关闭信号不得计入风险/建议段落")
            self.assertIn("体验建议 1 条", formal)
            self.assertIn("风险待补证 3 条", formal)
            self.assertIn("体验建议 1 条（不计缺陷）", standalone)
            self.assertIn("风险待补证 3 条（不计缺陷）", standalone)
            self.assertIn("剩余抵扣额度", formal)
            self.assertIn("补齐现场读回缺失字段：剩余额度", formal)
            for secret in ("SECRET-INPUT-A-999", "SECRET-RULE-INPUT-777", "SECRET-RULE-INPUT-888"):
                self.assertNotIn(secret, formal)
                self.assertNotIn(secret, standalone)
            self.assertTrue(db.verify(manifest["manifest_path"])["ok"],
                            db.verify(manifest["manifest_path"])["gaps"])
            import report_consistency as rc
            consistency = rc.check(str(root), report_html=html["path"],
                                   findings_path=str(findings_path),
                                   standalone_html=manifest["standalone_html"]["path"])
            self.assertTrue(consistency["ok"], consistency["mismatches"])

            # CLI 实际消费观察器结果文件（--observer），不依赖测试手写 --field-observation
            cli_dir = Path(d) / "cli"
            cli_dir.mkdir()
            collect_path = cli_dir / "collect.json"
            collect_path.write_text(json.dumps({
                "hooksInstalled": True, "windowFindings": [],
                "newEvents": {"errors": [], "requests": []},
            }, ensure_ascii=False), encoding="utf-8")
            observer_path = cli_dir / "observer.json"
            observer_path.write_text(json.dumps(
                scenes["rule_incomplete"]["observer"], ensure_ascii=False), encoding="utf-8")
            out_obs = cli_dir / "obs.jsonl"
            cli = subprocess.run(
                [sys.executable, str(OTL_CLI), "--collect", str(collect_path),
                 "--observer", str(observer_path),
                 "--action-id", "CLI1", "--tc-ref", "TC-1", "--page-url", "about:blank",
                 "--evidence", "02-execute/evidence/observer-CLI1.json",
                 "--class", "background-noise", "--out-obs", str(out_obs)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
            cli_record = json.loads(out_obs.read_text(encoding="utf-8").splitlines()[0])
            cli_blocks = cli_record["observed"]["field_observations"]
            self.assertEqual(cli_blocks, scenes["rule_incomplete"]["observer"]["fieldObservations"])
            self.assertIn("规则提示", cli_record["lead"]["suspicion"])
            with self.assertRaises(ValueError):
                otl.convert({"hooksInstalled": True, "windowFindings": [], "newEvents": {}},
                            "BAD", "TC-1", "about:blank", "e.txt", "background-noise",
                            observer_result={"schema": "not-observer/1", "fieldObservations": []})


if __name__ == "__main__":
    unittest.main()
