# -*- coding: utf-8 -*-
"""LH-GOAL-REVIEW S3：现场字段信号 → 追查 → 交付的真实路径（先失败，后修复）。

覆盖两类通用信号：
1. 同对象操作前后选择丢失与可核实复跑开销；
2. 规则提示与现场读回不全。

验收不使用固定题面词、编号或答案：本地临时页面使用不同文案，由真实浏览器读取
DOM 现场事实，经既有执行入口 observation_to_lead.convert 落成采集记录；再由
field_signals 提取/去重/给出下一步或关闭理由，经 CLI 合入 findings，走
phase_gate.check-adjudication --collection 与 delivery_bundle 正式交付，核对
最终可见 HTML 与计数。覆盖正常延迟、合法清空、重复信号、待补证、证实额外操作。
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
import observation_to_lead as otl  # noqa: E402
import phase_gate as pg  # noqa: E402
from test_usability_delivery import minimal_inputs  # noqa: E402

FIELD_SIGNALS_CLI = SCRIPTS / "field_signals.py"
PHASE_GATE_CLI = SCRIPTS / "phase_gate.py"

HTML_LOST = """<!doctype html><meta charset='utf-8'>
<div id='summary'>已勾选 0 项</div>
<ul id='list'>
 <li><label><input type='checkbox'>项目甲</label></li>
 <li><label><input type='checkbox'>项目乙</label></li>
 <li><label><input type='checkbox'>项目丙</label></li>
</ul>
<button id='run'>执行汇总</button>
<div id='result'>待执行</div>
<script>
const boxes = [...document.querySelectorAll('input[type=checkbox]')];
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
<div id='summary'>Selected 0 of 3</div>
<ul>
 <li><label><input type='checkbox'>Alpha</label></li>
 <li><label><input type='checkbox'>Beta</label></li>
 <li><label><input type='checkbox'>Gamma</label></li>
</ul>
<button id='reload'>Refresh totals</button>
<script>
const boxes = [...document.querySelectorAll('input[type=checkbox]')];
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
<div id='summary'>当前选中 0 行</div>
<table>
 <tr><td><input type='checkbox'>行A</td></tr>
 <tr><td><input type='checkbox'>行B</td></tr>
</table>
<button id='clear-all'>取消全部选择</button>
<script>
const boxes = [...document.querySelectorAll('input[type=checkbox]')];
function sync(){ document.getElementById('summary').textContent = '当前选中 ' + boxes.filter(b=>b.checked).length + ' 行'; }
boxes.forEach(b=>b.addEventListener('change', sync));
document.getElementById('clear-all').addEventListener('click', ()=>{
  boxes.forEach(b=>{ b.checked = false; }); sync(); document.body.dataset.cleared = '1';
});
sync();
</script>"""

HTML_RULE_INCOMPLETE = """<!doctype html><meta charset='utf-8'>
<div class='rule-tip'>满 300 减 50，未抵扣完的差额自动结转下次使用</div>
<table id='bill'><tr><th>优惠金额</th><td>50</td></tr></table>"""

HTML_RULE_COMPLETE = """<!doctype html><meta charset='utf-8'>
<div class='rule-tip'>Rows over 100 get 15 off automatically.</div>
<table id='bill'>
 <tr><th>discount</th><td>15</td></tr>
 <tr><th>threshold</th><td>100</td></tr>
</table>"""


def _read_checked(page):
    return page.evaluate("() => document.querySelectorAll('input[type=checkbox]:checked').length")


def _probe_local_scenes():
    """用真实浏览器读取本地临时页面的现场事实（不同文案），返回采集块字典。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise unittest.SkipTest("未安装 playwright，跳过本地浏览器场景实测")
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.is_file():
        raise unittest.SkipTest("本机无 Edge 可执行文件，跳过本地浏览器场景实测")
    facts = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(edge), headless=True)
        pages = []

        def fresh(html):
            page = browser.new_page()
            pages.append(page)
            page.set_content(html)
            return page

        # 场景 A：选择丢失，且实际复跑并计数额外操作
        page = fresh(HTML_LOST)
        page.locator("input[type=checkbox]").nth(0).check()
        page.locator("input[type=checkbox]").nth(1).check()
        before = _read_checked(page)
        hint_a = page.locator("#summary").inner_text()
        page.evaluate("() => { window.__clicks = 0; document.addEventListener('click', () => { window.__clicks += 1; }, true); }")
        page.locator("#run").click()
        page.wait_for_function("() => document.body.dataset.settled === '1'")
        after = _read_checked(page)
        result_a = page.locator("#result").inner_text()
        page.evaluate("() => { window.__clicks = 0; }")
        page.locator("input[type=checkbox]").nth(0).check()
        page.locator("input[type=checkbox]").nth(1).check()
        page.locator("#run").click()
        page.wait_for_function("() => document.body.dataset.settled === '2'")
        rerun_clicks = page.evaluate("() => window.__clicks")
        facts["lost"] = {
            "summary_text": hint_a, "result_text": result_a, "before": before,
            "after": after, "rerun_clicks": rerun_clicks,
        }

        # 场景 B：正常延迟——加载中列表暂显示为未选中，等待稳定后恢复
        page = fresh(HTML_NORMAL_DELAY)
        page.locator("input[type=checkbox]").nth(0).check()
        page.locator("input[type=checkbox]").nth(1).check()
        before_b = _read_checked(page)
        page.locator("#reload").click()
        after_b_pending = _read_checked(page)
        page.wait_for_function("() => document.body.dataset.settled === '1'")
        settled_b = _read_checked(page)
        facts["delay"] = {"before": before_b, "after": after_b_pending, "settled_after": settled_b}

        # 场景 C：用户显式清空选择（合法清空）
        page = fresh(HTML_LEGAL_CLEAR)
        page.locator("input[type=checkbox]").nth(0).check()
        page.locator("input[type=checkbox]").nth(1).check()
        before_c = _read_checked(page)
        page.locator("#clear-all").click()
        page.wait_for_function("() => document.body.dataset.cleared === '1'")
        facts["clear"] = {"before": before_c, "after": _read_checked(page)}

        # 场景 D：英文文案下的选择丢失，未复跑（待补证）
        html_d = (HTML_LOST.replace("已勾选", "Checked").replace(" 项", " rows")
                  .replace("项目甲", "Item A").replace("项目乙", "Item B")
                  .replace("项目丙", "Item C").replace("执行汇总", "Run report")
                  .replace("汇总中", "Working...").replace("汇总完成", "Done")
                  .replace("待执行", "Idle"))
        page = fresh(html_d)
        page.locator("input[type=checkbox]").nth(0).check()
        page.locator("input[type=checkbox]").nth(1).check()
        before_d = _read_checked(page)
        page.locator("#run").click()
        page.wait_for_function("() => document.body.dataset.settled === '1'")
        facts["pending"] = {"before": before_d, "after": _read_checked(page)}

        # 场景 E：页面带规则提示，但结算摘要缺少声明要核对的字段
        page = fresh(HTML_RULE_INCOMPLETE)
        hint_e = page.locator(".rule-tip").inner_text()
        fields_e = page.evaluate("""() => {
            const out = {};
            document.querySelectorAll('#bill tr').forEach(tr => {
                const th = tr.querySelector('th'); const td = tr.querySelector('td');
                if (th && td) out[th.innerText.trim()] = td.innerText.trim();
            });
            return out;
        }""")
        facts["rule_incomplete"] = {"hint": hint_e, "fields": fields_e}

        # 场景 F：另一套文案，规则提示与现场读回完整一致
        page = fresh(HTML_RULE_COMPLETE)
        hint_f = page.locator(".rule-tip").inner_text()
        fields_f = page.evaluate("""() => {
            const out = {};
            document.querySelectorAll('#bill tr').forEach(tr => {
                const th = tr.querySelector('th'); const td = tr.querySelector('td');
                if (th && td) out[th.innerText.trim()] = td.innerText.trim();
            });
            return out;
        }""")
        facts["rule_complete"] = {"hint": hint_f, "fields": fields_f}
        for opened in pages:
            opened.close()
        browser.close()
    return facts


def _convert(action_id, page_url, tc_ref, evidence, field_observations, action_type="click",
             target_ref=None, before=None, after=None):
    collect = {"hooksInstalled": True, "windowFindings": [],
               "newEvents": {"errors": [], "requests": []}}
    record, candidates = otl.convert(
        collect, action_id, tc_ref, page_url, evidence, "background-noise",
        action_type=action_type, target_ref=target_ref, before=before, after=after,
        field_observations=field_observations)
    return record, candidates


class LocalSceneEndToEndTests(unittest.TestCase):
    def test_local_scenes_reach_final_html_with_expected_counts_and_no_silent_loss(self):
        facts = _probe_local_scenes()
        self.assertEqual(facts["lost"]["before"], 2)
        self.assertEqual(facts["lost"]["after"], 0)
        self.assertEqual(facts["lost"]["rerun_clicks"], 3, facts["lost"])
        self.assertEqual(facts["delay"]["after"], 0)
        self.assertEqual(facts["delay"]["settled_after"], 2)
        self.assertEqual(facts["clear"]["after"], 0)
        self.assertEqual(facts["pending"]["after"], 0)
        self.assertNotIn("差额结转", facts["rule_incomplete"]["fields"])
        self.assertEqual(set(facts["rule_complete"]["fields"]), {"discount", "threshold"})

        with tempfile.TemporaryDirectory() as d:
            root = minimal_inputs(Path(d) / "s3-e2e", layout="phase")
            evdir = root / "02-execute" / "evidence"
            evdir.mkdir(parents=True, exist_ok=True)
            for name, text in (
                ("scene-a.txt", f"selection lost then rerun clicks={facts['lost']['rerun_clicks']}"),
                ("scene-a2.txt", f"repeat observation rerun clicks={facts['lost']['rerun_clicks']}"),
                ("scene-b.txt", f"normal delay settled={facts['delay']['settled_after']}"),
                ("scene-c.txt", "explicit clear selection"),
                ("scene-d.txt", "selection lost without rerun"),
                ("scene-e.txt", f"rule hint readback fields={facts['rule_incomplete']['fields']}"),
                ("scene-f.txt", f"rule hint readback complete={facts['rule_complete']['fields']}"),
            ):
                (evdir / name).write_text(text, encoding="utf-8")

            records = [{
                "id": "EV-1", "tc_ref": "TC-1", "collection_state": "collected",
                "observed": {"note": "普通观察：与两类现场信号无关，不要求新增字段"},
                "evidence_paths": ["02-execute/ev-page.txt"],
            }]
            lost_block = {
                "kind": "selection", "object_id": "LIST-A", "operation": "执行汇总",
                "before": facts["lost"]["before"], "after": facts["lost"]["after"],
                "settled": True,
                "rerun": {"observed": True, "extra_clicks": facts["lost"]["rerun_clicks"]},
            }
            rec, _ = _convert("A1", "http://127.0.0.1/local/list-a", "TC-1",
                              "02-execute/evidence/scene-a.txt", [lost_block],
                              target_ref="LIST-A", before={"selected": 2}, after={"selected": 0})
            records.append(rec)
            # 重复信号：同一对象同一操作再次观测到同等事实（应去重为一条，证据合并）
            rec_dup, _ = _convert("A2", "http://127.0.0.1/local/list-a", "TC-1",
                                  "02-execute/evidence/scene-a2.txt", [dict(lost_block)],
                                  target_ref="LIST-A", before={"selected": 2}, after={"selected": 0})
            records.append(rec_dup)
            rec, _ = _convert("B1", "http://127.0.0.1/local/list-b", "TC-1",
                              "02-execute/evidence/scene-b.txt", [{
                                  "kind": "selection", "object_id": "LIST-B", "operation": "Refresh totals",
                                  "before": facts["delay"]["before"], "after": facts["delay"]["after"],
                                  "settled_after": facts["delay"]["settled_after"],
                                  "restored_after_wait": True,
                              }], target_ref="LIST-B")
            records.append(rec)
            rec, _ = _convert("C1", "http://127.0.0.1/local/list-c", "TC-1",
                              "02-execute/evidence/scene-c.txt", [{
                                  "kind": "selection", "object_id": "LIST-C", "operation": "取消全部选择",
                                  "before": facts["clear"]["before"], "after": facts["clear"]["after"],
                                  "clear_trigger": "explicit_clear",
                              }], target_ref="LIST-C")
            records.append(rec)
            rec, _ = _convert("D1", "http://127.0.0.1/local/list-d", "TC-1",
                              "02-execute/evidence/scene-d.txt", [{
                                  "kind": "selection", "object_id": "LIST-D", "operation": "Recalculate",
                                  "before": facts["pending"]["before"], "after": facts["pending"]["after"],
                                  "settled": True, "rerun": {"observed": False},
                              }], target_ref="LIST-D")
            records.append(rec)
            rec, _ = _convert("E1", "http://127.0.0.1/local/bill-e", "TC-1",
                              "02-execute/evidence/scene-e.txt", [{
                                  "kind": "rule_hint", "object_id": "BILL-A",
                                  "hint_text": facts["rule_incomplete"]["hint"],
                                  "hint_source": "页面规则提示条",
                                  "expected_fields": ["优惠金额", "差额结转"],
                                  "readback": {
                                      "source": "页面结算摘要（同页只读）", "independent": False,
                                      "scope": {"object_id": "BILL-A"},
                                      "fields": facts["rule_incomplete"]["fields"],
                                  },
                              }], target_ref="BILL-A")
            records.append(rec)
            rec, _ = _convert("F1", "http://127.0.0.1/local/bill-f", "TC-1",
                              "02-execute/evidence/scene-f.txt", [{
                                  "kind": "rule_hint", "object_id": "BILL-B",
                                  "hint_text": facts["rule_complete"]["hint"],
                                  "hint_source": "page rule tip",
                                  "expected_fields": ["discount", "threshold"],
                                  "expected": {"discount": "15", "threshold": "100"},
                                  "readback": {
                                      "source": "独立只读接口读回", "independent": True,
                                      "scope": {"object_id": "BILL-B"},
                                      "value": facts["rule_complete"]["fields"],
                                      "evidence": ["02-execute/evidence/scene-f.txt"],
                                  },
                              }], target_ref="BILL-B")
            records.append(rec)

            # 既有执行入口：采集记录必须能过 scan-collection（只记事实与 lead）
            codes = [v.get("code") for v in pg.scan_collection_records(records)
                     if not v.get("notice")]
            self.assertEqual(codes, [], codes)

            collection_path = root / "02-execute" / "collection.jsonl"
            collection_path.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
                encoding="utf-8")
            findings_path = root / "03-adjudicate" / "findings.jsonl"

            # 失败对照：信号尚未进入 findings 时，裁决入口与交付入口必须拦截，
            # 且旧报告原件保持不变（不静默丢失，也不覆盖旧报告）。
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
            blocking = [v for v in payload["violations"] if not v.get("notice")]
            unaddressed = [v for v in blocking if v["code"] == "field_signal_unaddressed"]
            self.assertEqual(len(unaddressed), 3, blocking)
            self.assertTrue(all(v.get("next_action") for v in unaddressed), unaddressed)

            rejected = db.build(str(root), explore_report=True)
            self.assertEqual(rejected["html_report"]["state"], "rejected", rejected["html_report"])
            self.assertIn("field_signal_unaddressed", rejected["html_report"]["reason"])
            self.assertEqual(old_report.read_bytes(), old_bytes, "拒签时旧报告原件必须保持不变")

            # 由真实 CLI 从采集字段生成/合入 findings（不手填最终答案）
            applied = subprocess.run(
                [sys.executable, str(FIELD_SIGNALS_CLI), "apply",
                 "--collection", str(collection_path),
                 "--findings", str(findings_path), "--out", str(findings_path)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            applied_payload = json.loads(applied.stdout)
            self.assertEqual(applied_payload["added"], 3, applied_payload)
            self.assertEqual(applied_payload["observations"]["total"], 6, applied_payload)
            self.assertEqual(applied_payload["observations"]["closed"], 3, applied_payload)
            self.assertEqual(applied_payload["observations"]["open"], 3, applied_payload)
            merged = db._load_finding_records(findings_path)
            self.assertEqual(len(merged), 4, merged)  # F-1 + 3 个信号条目，重复信号已去重
            by_kind = {}
            for item in merged:
                if item.get("signal_kind"):
                    by_kind.setdefault(item["signal_kind"], []).append(item)
            self.assertEqual(len(by_kind.get("selection_lost_on_operation", [])), 2)
            self.assertEqual(len(by_kind.get("rule_hint_readback_incomplete", [])), 1)
            confirmed = [x for x in by_kind["selection_lost_on_operation"] if x.get("impact_observed")][0]
            self.assertEqual(sem.disposition(confirmed), "experience_suggestion")
            self.assertIn("3", confirmed["impact"])
            self.assertIn("OBS-ACT-A1", confirmed["evidence_refs"])
            self.assertIn("OBS-ACT-A2", confirmed["evidence_refs"], "重复信号应合并保留两份证据")
            pending_items = [x for x in merged if x.get("signal_kind") and not x.get("impact_observed")]
            self.assertEqual(len(pending_items), 2)
            for item in pending_items:
                self.assertEqual(item["classification"], "not_a_defect")
                self.assertEqual(sem.disposition(item), "risk")
                self.assertTrue(item.get("verification_method"))
            closed_ids = {x["id"] for x in applied_payload["observations"]["closed_list"]}
            self.assertEqual(len(closed_ids), 3)

            # 下一次裁决入口：补齐后可合规通过
            check2 = subprocess.run(
                [sys.executable, str(PHASE_GATE_CLI), "check-adjudication",
                 str(findings_path), "--collection", str(collection_path)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(check2.returncode, 0, check2.stdout + check2.stderr)

            # 正式交付：可见报告与计数
            manifest = db.build(str(root), explore_report=True)
            html = manifest["html_report"]
            self.assertEqual(html["state"], "ok", html)
            counts = manifest["adjudication_summary"]["counts"]
            self.assertEqual(counts["confirmed_defects"], 1)
            self.assertEqual(counts["experience_suggestions"], 1)
            self.assertEqual(counts["risks"], 2)
            self.assertEqual(counts["total"], 4)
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
            self.assertIn("风险待补证 2 条", formal)
            self.assertIn("体验建议 1 条（不计缺陷）", standalone)
            self.assertIn("风险待补证 2 条（不计缺陷）", standalone)
            self.assertIn("未抵扣完的差额", formal)  # 不同文案提示被保留在待补证观察中
            self.assertNotIn("Rows over 100 get 15 off", formal)  # 完整一致读回已关闭不误报
            self.assertTrue(db.verify(manifest["manifest_path"])["ok"],
                            db.verify(manifest["manifest_path"])["gaps"])
            import report_consistency as rc
            consistency = rc.check(str(root), report_html=html["path"],
                                   findings_path=str(findings_path),
                                   standalone_html=manifest["standalone_html"]["path"])
            self.assertTrue(consistency["ok"], consistency["mismatches"])


class FieldSignalGateTests(unittest.TestCase):
    def _record(self, action_id, block, evidence="02-execute/ev.txt"):
        rec, _ = _convert(action_id, "http://127.0.0.1/local/list", "TC-1", evidence, [block])
        return rec

    def test_pending_hint_or_suspicion_never_auto_defect_and_has_follow_up(self):
        import field_signals as fs
        records = [
            self._record("P1", {
                "kind": "selection", "object_id": "OBJ-P", "operation": "刷新",
                "before": 4, "after": 0, "rerun": {"observed": False},
            }),
            self._record("R1", {
                "kind": "rule_hint", "object_id": "OBJ-R", "hint_text": "提示文案甲",
                "hint_source": "页面提示", "expected_fields": ["字段甲", "字段乙"],
                "readback": {"source": "同页读回", "independent": False,
                             "scope": {"object_id": "OBJ-R"}, "fields": {"字段甲": "1"}},
            }),
        ]
        observations = fs.extract_field_signals(records)
        self.assertEqual(len(observations), 2)
        drafts = fs.finding_drafts(observations)
        self.assertEqual(len(drafts), 2)
        for item in drafts:
            self.assertEqual(item["classification"], "not_a_defect")
            self.assertNotEqual(item["classification"], "product_defect")
            self.assertEqual(sem.disposition(item), "risk")
            reasons = "；".join(sem.risk_reasons(item))
            self.assertIn("显式待补证", reasons)
            self.assertIn("补证动作：", reasons)
        # 只有提示/推测的待补证项被直接写成产品缺陷时必须拦截
        bad = {
            "id": drafts[0]["id"], "signal_ref": drafts[0]["id"],
            "classification": "product_defect", "evidence_grade": "E1",
            "page_observed": True, "basis": ["observed_ui"], "source": "observed",
            "title": "x", "symptom": "x", "expected": "x", "actual": "x",
            "reproduction_steps": ["a"], "evidence_refs": ["OBS-ACT-P1"],
        }
        codes = [v["code"] for v in pg.check_adjudications([bad], collection_records=records)
                 if not v.get("notice")]
        self.assertIn("field_signal_not_confirmed_defect", codes)
        # 不带 findings 引用时同样拦截静默丢失
        codes2 = [v["code"] for v in pg.check_adjudications(
            [{"id": "X", "classification": "not_a_defect", "basis": ["observed_ui"],
              "evidence_refs": ["OBS-ACT-P1"]}], collection_records=records)
            if not v.get("notice")]
        self.assertIn("field_signal_unaddressed", codes2)

    def test_closed_delay_and_legit_clear_and_unrelated_records_produce_no_findings(self):
        records = [
            {"id": "ORD-1", "collection_state": "collected", "observed": {"console": []},
             "evidence_paths": ["02-execute/ev.txt"]},
            self._record("D1", {"kind": "selection", "object_id": "OBJ-D", "operation": "刷新",
                                "before": 3, "after": 0, "settled_after": 3,
                                "restored_after_wait": True}),
            self._record("C1", {"kind": "selection", "object_id": "OBJ-C", "operation": "清空",
                                "before": 2, "after": 0, "clear_trigger": "explicit_clear"}),
            self._record("S1", {"kind": "selection", "object_id": "OBJ-S", "operation": "切换",
                                "before": {"object_id": "OBJ-S", "selected": 2},
                                "after": {"object_id": "OBJ-S2", "selected": 0}}),
        ]
        import field_signals as fs
        observations = fs.extract_field_signals(records)
        self.assertEqual(len(observations), 3)
        self.assertTrue(all(o["status"] == "closed" for o in observations), observations)
        self.assertTrue(all(o["close_reason"] for o in observations))
        self.assertEqual(fs.finding_drafts(observations), [])


if __name__ == "__main__":
    unittest.main()
