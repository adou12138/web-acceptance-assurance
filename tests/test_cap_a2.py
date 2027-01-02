"""LH-CAPABILITY-01 A2：动态探索与自我纠偏（显式结构化信号 → 结论收窄 → 下一步 → 报告可见）。"""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import adjudication_semantics as sem  # noqa: E402
import business_knowledge as bk  # noqa: E402
import delivery_bundle as db  # noqa: E402
import execution_ledger as el  # noqa: E402
import observation_review as obr  # noqa: E402
import observation_to_lead as o2l  # noqa: E402
import phase_gate as pg  # noqa: E402
import task_pool as tp  # noqa: E402
from tests.test_usability_delivery import build_cases, minimal_inputs  # noqa: E402


def _scope(**overrides):
    scope = {"object": "导出任务", "condition": "批量导出", "role": "操作员", "version": "local-1"}
    scope.update(overrides)
    return scope


def _claim(**overrides):
    item = {
        "id": "CL-A2-1",
        "kind": "universal_claim",
        "claim_quantifier": "all",
        "claim_behavior": "failed",
        "claim_text": "同范围全部导出任务失败",
        "claim_scope": _scope(),
        "anomaly": "任务甲导出后为空文件且勾选丢失",
        "evidence": ["evidence/claim-a2.txt"],
    }
    item.update(overrides)
    return item


def _control(**overrides):
    item = {
        "id": "CT-A2-1",
        "kind": "normal_control",
        "control_observation": "normal",
        "terminal": True,
        "control_scope": _scope(),
        "for_claim": "CL-A2-1",
        "evidence": ["evidence/control-a2.txt"],
        "observed_value": "任务乙导出后仍勾选且文件完整",
    }
    item.update(overrides)
    return item


def _a1_invariants():
    facts = {"data_changes": [{
        "object": "导出任务", "field": "导出结果", "before": "有数据", "after": "空文件",
        "entry": "任务详情", "condition": "批量导出", "role": "操作员",
        "source_refs": ["local:page-a2"],
    }]}
    return bk.discover_relations(facts)


DESIGN = build_cases()
CTX = {"target_url": "https://example.invalid/a2", "environment": "test",
       "application_version": "local-1", "feature_flags": {},
       "role_scope": ["操作员"], "dependency_mode": "sandbox"}
READONLY_POLICY = {"environment": "test", "role": "操作员", "readonly": True}


class A2SelfCorrectionTests(unittest.TestCase):
    def test_same_scope_normal_control_narrows_scope_keeps_anomaly_and_gives_steps(self):
        claim, control = _claim(), _control()
        result = obr.review([claim, control])
        corrections = result.get("self_corrections") or []
        self.assertEqual(len(corrections), 1)
        corr = corrections[0]
        self.assertEqual(corr["status"], "narrowed")
        self.assertEqual(corr["control_ids"], ["CT-A2-1"])
        self.assertEqual(corr["counterexample_refs"], ["evidence/control-a2.txt"])
        self.assertTrue(corr["kept_anomaly"]["preserved"])
        self.assertIn("任务甲导出后为空", corr["kept_anomaly"]["anomaly"])
        self.assertEqual(corr["kept_anomaly"]["observation_id"], "CL-A2-1")
        self.assertEqual(corr["narrowed_scope"]["quantifier"], "some")
        self.assertEqual(corr["narrowed_scope"]["original_quantifier"], "all")
        self.assertEqual(corr["narrowed_scope"]["scope"], _scope())
        self.assertIn("并非全部失败", corr["narrowed_scope_text"])
        self.assertIn("任务甲导出后为空", corr["narrowed_scope_text"])
        step_ids = [s["step_id"] for s in corr["next_steps"]]
        self.assertIn("object_repeat_compare", step_ids)
        self.assertIn("independent_entry_readback", step_ids)
        for step in corr["next_steps"]:
            self.assertTrue(step["action"].strip())
            self.assertTrue(step.get("alternative"))
        self.assertEqual(corr["next_action"], corr["next_steps"][0]["action"])
        self.assertEqual(corr["completed_steps_skipped"], [])
        # 旧记录无显式结构化信号：保持旧结构，不新增纠偏键
        legacy = obr.review([{"id": "LEG-1", "action": "点击保存", "before": "A", "after": "B",
                              "saved": "A", "shown": "A"}])
        self.assertNotIn("self_corrections", legacy)
        self.assertNotIn("excluded_counterexamples", legacy)

    def test_a1_invariants_consumed_without_cross_scope_stitching_and_conflicts_parallel(self):
        facts = _a1_invariants()
        inv = facts.get("candidate_invariants") or []
        self.assertTrue(inv, facts)
        result = obr.review([_claim(), _control()], candidate_invariants=facts)
        corr = result["self_corrections"][0]
        inv_ids = [item["id"] for item in inv]
        self.assertEqual(corr["candidate_invariant_ids"], inv_ids)
        self.assertIn("invariant:" + inv_ids[0],
                      [s["step_id"] for s in corr["next_steps"]])
        inv_step = corr["next_steps"][0]
        self.assertTrue(inv_step["alternative"].startswith("候选不变量/预期差异"))
        self.assertTrue(inv_step["action"].strip())
        self.assertEqual(inv_step["candidate_invariant_id"], inv_ids[0])
        self.assertTrue(inv_step.get("expected_if_holds"))
        self.assertTrue(corr["missing_evidence"])
        self.assertTrue(any("排除对象/数据特定差异" in m for m in corr["missing_evidence"]))
        # 跨角色/条件不拼接：A1 只有财务角色/另一条件，操作员范围的全称判断不得消费它
        other_facts = {"product_knowledge": [{
            "object": "导出任务", "action": "审批", "entry": "审批详情",
            "condition": "财务复核", "role": "财务",
            "claim": "审批通过后显示全部任务", "source_refs": ["doc:r1"],
        }]}
        other = bk.discover_relations(other_facts)
        no_match = obr.review([_claim(), _control()], candidate_invariants=other)
        corr_no = no_match["self_corrections"][0]
        self.assertEqual(corr_no["candidate_invariant_ids"], [])
        self.assertTrue(all(not s["step_id"].startswith("invariant:")
                            for s in corr_no["next_steps"]))
        # 冲突不变量并列，不择一
        conflict_facts = {"product_knowledge": [
            {"object": "报销单", "action": "审批", "entry": "审批详情",
             "condition": "金额≤500", "role": "主管",
             "claim": "审批通过后仅显示本人负责的单据", "source_refs": ["doc:c1"]},
            {"object": "报销单", "action": "审批", "entry": "审批详情",
             "condition": "金额≤500", "role": "主管",
             "claim": "审批通过后显示全部单据", "source_refs": ["doc:c2"]},
        ]}
        conflicts = bk.discover_relations(conflict_facts)
        scope = {"object": "报销单", "condition": "金额≤500", "role": "主管", "version": "local-1"}
        c_obs = [_claim(id="CL-CF", claim_scope=scope, anomaly="单据列表与预期不一致"),
                 _control(id="CT-CF", control_scope=scope, for_claim="CL-CF")]
        corr_cf = obr.review(c_obs, candidate_invariants=conflicts)["self_corrections"][0]
        self.assertEqual(len(corr_cf["conflict_invariant_ids"]), 2)
        inv_steps = [s for s in corr_cf["next_steps"] if s["step_id"].startswith("invariant:")]
        self.assertEqual(len(inv_steps), 2)
        self.assertTrue(all(s["conflict"] for s in inv_steps))
        self.assertIn("冲突并列", corr_cf["note"])

    def test_async_pending_wrong_scope_no_evidence_cannot_refute(self):
        pending = _control(id="CT-PENDING", terminal=False, evidence=["evidence/p.txt"])
        async_pending = _control(id="CT-ASYNC", terminal=False, is_async=True,
                                 async_state="pending", evidence=["evidence/a.txt"])
        wrong_scope = _control(id="CT-SCOPE", control_scope=_scope(version="local-2"),
                               evidence=["evidence/s.txt"])
        no_ev = _control(id="CT-NOEV", evidence=[])
        result = obr.review([_claim(), pending, async_pending, wrong_scope, no_ev])
        self.assertFalse(result.get("self_corrections"))
        excluded = result.get("excluded_counterexamples") or []
        reasons = {row["control_id"]: row["reason"] for row in excluded}
        self.assertEqual(reasons.get("CT-PENDING"), "async_not_terminal")
        self.assertEqual(reasons.get("CT-ASYNC"), "async_not_terminal")
        self.assertEqual(reasons.get("CT-SCOPE"), "scope_mismatch")
        self.assertEqual(reasons.get("CT-NOEV"), "no_evidence")
        # 无效对照不能触发报告阻断；全称判断在无反证时保持原记录兼容
        finding = {"id": "F-A2-X", "classification": "requirement_issue",
                   "evidence_refs": ["evidence/claim-a2.txt"], "basis": ["observed_ui"],
                   "observation": "断言全部失败",
                   "universal_claim": {"quantifier": "all", "claim_behavior": "failed",
                                       "scope": _scope(), "observation_id": "CL-A2-1"}}
        rec = {"id": "COLL-X", "collection_state": "collected",
               "evidence_paths": ["evidence/claim-a2.txt"],
               "observed": {"field_observations": [_claim(), pending, async_pending,
                                                   wrong_scope, no_ev]}}
        self.assertEqual(pg.check_adjudications([finding], collection_records=[rec]), [])
        self.assertEqual(obr.audit_findings([finding], collection_records=[rec]), [])
        # 有合法对照则阻断，补齐纠偏后放行
        valid_rec = {"id": "COLL-V", "collection_state": "collected",
                     "evidence_paths": ["evidence/control-a2.txt"],
                     "observed": {"field_observations": [_claim(), _control()]}}
        violations = obr.audit_findings([finding], collection_records=[valid_rec])
        self.assertEqual([v["code"] for v in violations],
                         ["universal_claim_refuted_unaddressed"])
        self.assertEqual(violations[0]["control_ids"], ["CT-A2-1"])
        self.assertIn("保留原异常", violations[0]["message"])
        self.assertIn("缩小适用范围", violations[0]["message"])
        self.assertTrue(violations[0]["next_action"])

    def test_task_pool_consumes_correction_dedup_new_evidence_and_completed_steps(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name) / "runs" / "R-A2"
        ws.parent.mkdir(parents=True, exist_ok=True)
        el.initialize(str(ws), DESIGN, CTX, "R-A2", [])
        facts = _a1_invariants()
        inv_id = facts["candidate_invariants"][0]["id"]
        claim = _claim(id="CL-TASK", completed_checks=[f"invariant:{inv_id}"])
        rec = {"id": "OBS-ACT-TASK", "collection_state": "collected",
               "evidence_paths": ["evidence/claim-a2.txt"],
               "observed": {"field_observations": [claim, _control(for_claim="CL-TASK")]}}

        def run(records, previous=None):
            return tp.resume_pool(copy.deepcopy(DESIGN), {}, [], READONLY_POLICY, ws, CTX,
                                  records, {}, previous_followups=previous,
                                  candidate_invariants=facts)

        pool1 = run([rec])
        corr = (pool1.get("self_corrections") or [])[0]
        self.assertNotIn(f"invariant:{inv_id}",
                         [s["step_id"] for s in corr["next_steps"]])
        self.assertEqual(corr["completed_steps_skipped"], [f"invariant:{inv_id}"])
        followup = next(c for c in pool1["followups"]
                        if "self_correction_scope_narrowed" in c.get("kinds", []))
        self.assertEqual(followup["status"], "ready_readonly")
        self.assertTrue(followup["executable_readonly"])
        self.assertTrue(followup["requires_human_adjudication"])
        self.assertFalse(followup["auto_pass"])
        self.assertEqual(followup["next_step_id"], "object_repeat_compare")
        self.assertIn("invariant:" + inv_id, followup["completed_step_ids"])
        correction_tasks = [t for t in pool1["tasks"] if t["id"].startswith("correction:")]
        self.assertEqual(len(correction_tasks), 1)
        task = correction_tasks[0]
        self.assertEqual(task["id"], "correction:CL-TASK")
        self.assertEqual(task["disposition"], "review")
        self.assertFalse(task["requires_write"])
        self.assertEqual(task["followup"]["clue_id"], followup["clue_id"])
        self.assertIn("保留原异常", json.dumps(task, ensure_ascii=False))

        # 同一证据重复：不重复任务、不重复已完成项
        pool2 = run([rec], previous=pool1["followups"])
        f2 = next(c for c in pool2["followups"]
                  if c.get("clue_id") == followup["clue_id"])
        self.assertTrue(f2.get("deduplicated_from_previous"))
        self.assertFalse(f2.get("updated"))
        self.assertEqual(f2["next_step_id"], followup["next_step_id"])
        self.assertEqual(len([t for t in pool2["tasks"] if t["id"].startswith("correction:")]), 1)

        # 新证据（证据文件变化）：调整追查方向，不重复任务/已完成项
        new_ctrl = _control(for_claim="CL-TASK", evidence=["evidence/control-a2-new.txt"])
        rec_new = {"id": "OBS-ACT-TASK2", "collection_state": "collected",
                   "evidence_paths": ["evidence/control-a2-new.txt"],
                   "observed": {"field_observations": [claim, new_ctrl]}}
        pool3 = run([rec_new], previous=pool2["followups"])
        f3 = next(c for c in pool3["followups"]
                  if c.get("clue_id") == followup["clue_id"])
        self.assertTrue(f3.get("updated"))
        self.assertTrue(f3.get("direction_adjusted"))
        self.assertEqual(f3.get("previous_next_step_id"), "object_repeat_compare")
        self.assertEqual(f3.get("next_step_id"), "independent_entry_readback")
        self.assertNotEqual(f3["next_action"], f2["next_action"])
        self.assertIn("evidence/control-a2-new.txt", f3["new_evidence"])
        self.assertIn("evidence/claim-a2.txt", f3["initial_evidence"])
        self.assertTrue(f3["evidence_history"])
        self.assertEqual(len([t for t in pool3["tasks"] if t["id"].startswith("correction:")]), 1)

        # 同范围新证据显示对照不再正常：反例不成立，但原异常仍保留待核实，不自动通过
        rec_abnormal = {"id": "OBS-ACT-TASK3", "collection_state": "collected",
                        "evidence_paths": ["evidence/control-a2-abnormal.txt"],
                        "observed": {"field_observations": [
                            claim,
                            _control(for_claim="CL-TASK", control_observation="failed",
                                     terminal=True, evidence=["evidence/control-a2-abnormal.txt"])]}}
        pool4 = run([rec_abnormal], previous=pool3["followups"])
        resolved = next(r for r in pool4["resolved_followups"]
                        if r.get("clue_id") == followup["clue_id"])
        self.assertEqual(resolved["status"], "resolved")
        self.assertIn("原反例不成立", resolved["reason"])
        self.assertIn("原异常仍保留", resolved["reason"])
        self.assertFalse(any("self_correction_scope_narrowed" in c.get("kinds", [])
                             for c in pool4["followups"]))

    def _report_collection(self, root, blocks):
        ev_a = root / "02-execute" / "ev-a2-claim.txt"
        ev_b = root / "02-execute" / "ev-a2-control.txt"
        ev_a.write_text("页面初始勾选：任务甲=已勾选；点击导出后：输出为空文件、勾选丢失", encoding="utf-8")
        ev_b.write_text("页面初始勾选：任务乙=已勾选；点击导出并稳定后：输出完整文件、勾选保留", encoding="utf-8")
        record, candidates = o2l.convert(
            {"newEvents": {"requests": [], "errors": []}},
            "A2SELF", "TC-1", "file:///local-a2", "02-execute/ev-a2-claim.txt",
            "real-failure", action_type="click", target_ref="导出",
            field_observations=blocks)
        (root / "02-execute" / "collection.jsonl").write_text(
            json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        return record, candidates

    def test_formal_cli_and_report_block_until_corrected_then_show_notice(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        root = minimal_inputs(base / "a2-report", layout="phase")
        blocks = [_claim(), _control()]
        record, _candidates = self._report_collection(root, blocks)
        record_id = record["id"]
        findings_path = root / "03-adjudicate" / "findings.jsonl"
        existing_findings = [json.loads(line) for line in findings_path.read_text(
            encoding="utf-8").splitlines() if line.strip()]
        for item in existing_findings:
            if item.get("id") == "F-1":
                item["evidence_refs"] = [record_id, "02-execute/ev-a2-claim.txt"]
        existing_findings.append({
            "id": "F-A2", "classification": "requirement_issue", "tc_ref": "TC-1",
            "title": "同范围导出全部失败？", "observation": "同范围导出任务全部失败",
            "expected": "同范围导出均成功", "basis": ["observed_ui"],
            "source": "observed", "evidence_refs": [record_id, "02-execute/ev-a2-claim.txt"],
            "page_behavior_completed_by_script": False,
            "universal_claim": {"quantifier": "all", "claim_behavior": "failed",
                                "scope": _scope(), "observation_id": "CL-A2-1"},
        })
        findings_path.write_text("".join(
            json.dumps(row, ensure_ascii=False) + "\n" for row in existing_findings),
            encoding="utf-8")
        # 1) 未纠偏前：CLI 裁决检查阻断，报告构建拒绝，不得无提示保留全称判断
        cli = subprocess.run(
            [sys.executable, str(SCRIPTS / "phase_gate.py"), "check-adjudication",
             str(findings_path), "--collection", str(root / "02-execute" / "collection.jsonl")],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(cli.returncode, 1, cli.stdout + cli.stderr)
        payload = json.loads(cli.stdout)
        codes = [v.get("code") for v in payload.get("violations", [])]
        self.assertIn("universal_claim_refuted_unaddressed", codes)
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "rejected", manifest["html_report"])
        detail = json.dumps(manifest, ensure_ascii=False)
        self.assertIn("universal_claim_refuted_unaddressed", detail)
        self.assertIn("保留原异常", detail + json.dumps(payload, ensure_ascii=False))

        # 2) 真实入口 apply-corrections（消费 A1 不变量的最小对照与采集记录）
        a1_path = root / "01-plan" / "a1-invariants.json"
        a1_path.write_text(json.dumps(_a1_invariants(), ensure_ascii=False, indent=2),
                           encoding="utf-8")
        applied = subprocess.run(
            [sys.executable, str(SCRIPTS / "observation_review.py"), "apply-corrections",
             "--observations", str(root / "02-execute" / "collection.jsonl"),
             "--findings", str(findings_path), "--invariants", str(a1_path),
             "--out", str(findings_path)],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        applied_payload = json.loads(applied.stdout)
        self.assertEqual(applied_payload["applied"], 1)
        updated = [json.loads(line) for line in findings_path.read_text(
            encoding="utf-8").splitlines() if line.strip()]
        f_a2 = next(row for row in updated if row["id"] == "F-A2")
        # 保留原始全称文本/异常，只附加可见纠偏
        self.assertEqual(f_a2["observation"], "同范围导出任务全部失败")
        self.assertTrue(f_a2["scope_narrowed"])
        sc = f_a2["self_correction"]
        self.assertEqual(sc["status"], "narrowed")
        self.assertEqual(sc["counterexample_refs"], ["evidence/control-a2.txt"])
        self.assertIn("任务甲导出后为空", sc["kept_anomaly"]["anomaly"])
        self.assertTrue(sc["candidate_invariant_ids"])
        self.assertIn("并非全部失败", sc["narrowed_scope_text"])
        self.assertTrue(sem.self_correction_text(f_a2))

        # 3) 纠偏后：CLI 检查放行，正式报告与独立 HTML 均可见提示、收窄范围、原异常与下一步
        cli2 = subprocess.run(
            [sys.executable, str(SCRIPTS / "phase_gate.py"), "check-adjudication",
             str(findings_path), "--collection", str(root / "02-execute" / "collection.jsonl")],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(cli2.returncode, 0, cli2.stdout + cli2.stderr)
        manifest2 = db.build(str(root), explore_report=True)
        html = manifest2["html_report"]
        self.assertEqual(html["state"], "ok", html)
        formal = Path(html["path"]).read_text(encoding="utf-8")
        standalone_path = Path(manifest2["standalone_html"]["path"])
        standalone = standalone_path.read_text(encoding="utf-8")
        for text in (formal, standalone):
            self.assertIn("结论纠偏", text)
            self.assertIn("原全称判断已被同范围正常对照推翻", text)
            self.assertIn("并非全部失败", text)
            self.assertIn("任务甲导出后为空", text)
            self.assertIn("下一步：", text)
            self.assertIn("重读入口", text)
            self.assertIn(sc["id"], text)
        self.assertEqual(manifest2["adjudication_summary"]["counts"]["confirmed_defects"], 1)
        self.assertTrue(db.verify(manifest2["manifest_path"])["ok"])

    def test_local_browser_before_after_and_legal_control_scene(self):
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"playwright 不可用：{exc}")
        edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        if not edge.is_file():
            self.skipTest("本机 Edge 不可用，跳过本地真实页面实测")
        html = """<!doctype html><html lang="zh"><meta charset="utf-8">
        <body><h1>报表导出</h1>
        <table><tbody>
        <tr data-task="A"><td class="name">任务甲</td><td><input type="checkbox" checked></td>
        <td class="out">待导出</td><td><button type="button">导出</button></td></tr>
        <tr data-task="B"><td class="name">任务乙</td><td><input type="checkbox" checked></td>
        <td class="out">待导出</td><td><button type="button">导出</button></td></tr>
        </tbody></table>
        <script>
        document.querySelectorAll('tr').forEach(function(tr){
          var btn=tr.querySelector('button'), out=tr.querySelector('.out'), cb=tr.querySelector('input');
          btn.addEventListener('click', function(){
            if (tr.dataset.task === 'A') {
              cb.checked=false; out.textContent='已导出：空文件';
            } else {
              setTimeout(function(){ out.textContent='已导出：完整文件'; tr.dataset.settled='1'; }, 30);
            }
          });
        });
        </script></body></html>"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ev_dir = Path(tmp.name)
        evidences = {}
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(edge), headless=True)
            page = browser.new_page()
            page.set_content(html)

            def read(task):
                return page.evaluate("""(task) => {
                  const tr = document.querySelector(`tr[data-task="${task}"]`);
                  return {checked: tr.querySelector('input').checked,
                          out: tr.querySelector('.out').textContent,
                          settled: tr.dataset.settled === '1'};
                }""", task)

            before_a, before_b = read("A"), read("B")
            page.locator('tr[data-task="A"] button').click()
            after_a = read("A")
            page.locator('tr[data-task="B"] button').click()
            pending_b = read("B")  # 真实异步未终态（尚未出现完整文件）
            page.wait_for_function(
                "() => document.querySelector('tr[data-task=\"B\"]').dataset.settled === '1'")
            after_b = read("B")
            browser.close()
        self.assertTrue(before_a["checked"] and before_a["out"] == "待导出")
        self.assertFalse(after_a["checked"])
        self.assertEqual(after_a["out"], "已导出：空文件")
        self.assertTrue(before_b["checked"] and before_b["out"] == "待导出")
        self.assertTrue(after_b["checked"])
        self.assertEqual(after_b["out"], "已导出：完整文件")
        self.assertFalse(pending_b["settled"])
        self.assertEqual(after_b["settled"], True)
        ev_a = ev_dir / "observed-a.txt"
        ev_b = ev_dir / "observed-b.txt"
        ev_pending = ev_dir / "observed-b-pending.txt"
        ev_a.write_text(f"A before={before_a} after={after_a}", encoding="utf-8")
        ev_b.write_text(f"B before={before_b} after={after_b}", encoding="utf-8")
        ev_pending.write_text(f"B pending={pending_b}", encoding="utf-8")
        scope = _scope(object="报表导出", condition="勾选任务后点击导出", version="local-page-1")
        claim = _claim(
            id="CL-PAGE", claim_scope=scope,
            anomaly=f"任务甲导出前{before_a}，导出后{after_a}",
            evidence=[str(ev_a)], claim_text="本地页同范围任务全部导出失败",
            completed_checks=["object_repeat_compare"])
        pending = _control(
            id="CT-PAGE-PENDING", control_scope=scope, for_claim="CL-PAGE",
            control_observation="normal", terminal=False, async_state="pending",
            evidence=[str(ev_pending)], observed_value=f"未终态时任务乙={pending_b}")
        settled = _control(
            id="CT-PAGE-SETTLED", control_scope=scope, for_claim="CL-PAGE",
            control_observation="normal", terminal=True,
            evidence=[str(ev_b)], observed_value=f"终态任务乙导出后{after_b}")
        facts = {"data_changes": [{
            "object": "报表导出", "field": "导出结果", "before": "待导出/已勾选",
            "after": after_a["out"], "entry": "任务列表", "condition": "勾选任务后点击导出",
            "role": "操作员", "source_refs": [str(ev_a)],
        }]}
        result = obr.review([claim, pending, settled],
                            candidate_invariants=bk.discover_relations(facts))
        corr = result["self_corrections"][0]
        self.assertEqual(corr["control_ids"], ["CT-PAGE-SETTLED"])
        self.assertIn("任务甲导出前", corr["kept_anomaly"]["anomaly"])
        self.assertIn("已导出：空文件", corr["kept_anomaly"]["anomaly"])
        self.assertIn("并非全部失败", corr["narrowed_scope_text"])
        self.assertIn("CT-PAGE-SETTLED", corr["narrowed_scope_text"])
        self.assertIn("object_repeat_compare", corr["completed_steps_skipped"])
        self.assertNotIn("object_repeat_compare",
                         [s["step_id"] for s in corr["next_steps"]])
        self.assertTrue(corr["candidate_invariant_ids"])
        self.assertTrue(any(s["step_id"].startswith("invariant:")
                            for s in corr["next_steps"]))
        excluded = {row["control_id"]: row["reason"]
                    for row in result["excluded_counterexamples"]}
        self.assertEqual(excluded.get("CT-PAGE-PENDING"), "async_not_terminal")
        self.assertIn("已导出：完整文件", settled["observed_value"])
        self.assertIn("已导出：完整文件",
                      str(corr["counterexamples"][0]["observed_value"]))


if __name__ == "__main__":
    unittest.main()
