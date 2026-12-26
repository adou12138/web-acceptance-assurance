"""五批改造的回归测试（正例、反例与边界）。"""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import business_knowledge as bk  # noqa: E402
import feedback_triage as fbt  # noqa: E402
import observation_review as obr  # noqa: E402
import task_pool as tp  # noqa: E402
import trace_matrix as tm  # noqa: E402
import exploration_runner as er  # noqa: E402
import eval_pack as ep  # noqa: E402


def _cases():
    return {
        "meta": {"schema_version": "1.0", "id": "T-1", "title": "备注持久化", "flow_kind": "simple"},
        "requirements": [{"id": "REQ-01", "name": "备注修改", "source": "x", "description": "保存备注并重进仍保留", "confirmation": "confirmed"}],
        "features": [{"id": "FP-01", "name": "备注", "description": "保存", "children": [{"id": "FP-01-A", "name": "备注字段", "description": "可编辑保存", "requirement_ids": ["REQ-01"]}]}],
        "acceptance": [{"id": "AC-01", "requirement_id": "REQ-01", "description": "保存成功后提示成功并保存备注", "reason": "r", "oracle": "页面提示", "required": True, "confirmation": "confirmed", "case_mode": "AND", "case_ids": ["TC-01"]}],
        "testcases": [{"id": "TC-01", "title": "保存备注", "classification_reason": "r", "role": "管理员", "cleanup": "无", "required": True, "feature_ids": ["FP-01-A"], "acceptance_ids": ["AC-01"], "steps": [{"action": "点击保存", "expected": "提示成功"}], "assertions": [{"check": "提示", "oracle": "提示", "expect": "成功"}], "data": {}, "attributes": ["functional"]}],
        "coverage_directions": [{"id": "C10", "state": "covered", "tc_ids": ["TC-01"]}],
    }


class BusinessKnowledgeTests(unittest.TestCase):
    def test_selects_only_relevant_questionnaire_domains(self):
        model = bk.load_model(ROOT / "references" / "wenjuanxing-domain-model.md")
        self.assertIsNotNone(model)
        hits = bk.select(model, "问卷标题修改后在统计报告导出中显示的文案")
        self.assertTrue(hits)
        self.assertTrue(any("分析与下载" in h["title"] or "问卷编辑器" in h["title"] for h in hits))
        self.assertLessEqual(len(hits), 3)

    def test_impact_candidates_cover_lifecycle_and_side_effects(self):
        res = bk.derive_impacts("问卷标题修改", "问卷")
        texts = json.dumps(res, ensure_ascii=False)
        for word in ("编辑", "复制", "统计", "导出", "历史已有数据", "非目标对象"):
            self.assertIn(word, texts)
        self.assertEqual(res["count"], len(res["candidates"]))
        self.assertTrue(all(c["status"] == "candidate" for c in res["candidates"]))

    def test_matrix_combines_data_and_entries_without_claiming_defect(self):
        res = bk.combine_matrix(["普通中文", "常用标点符号"], ["列表", "复制"], {"普通中文|列表": "PASS"})
        self.assertEqual(res["counts"]["total"], 4)
        self.assertEqual(res["counts"]["observed"], 1)
        row = next(r for r in res["rows"] if r["token"] == "常用标点符号" and r["entry"] == "复制")
        self.assertEqual(row["state"], "未观察")
        self.assertEqual(row["priority"], "high")


class TraceReverseTests(unittest.TestCase):
    def test_detects_missing_obligations_from_original_text(self):
        res = tm.reverse_check("保存备注成功后，重新进入问卷应保留修改内容。", _cases())
        self.assertEqual(res["total"], 4)
        self.assertGreaterEqual(len(res["gaps"]), 3)
        self.assertTrue(any(g["obligation"] == "重新进入" for g in res["gaps"]))

    def test_requires_case_linked_to_matching_acceptance(self):
        cases = _cases()
        cases["acceptance"].append({"id": "AC-02", "requirement_id": "REQ-01", "description": "重新进入保留", "reason": "r", "oracle": "重进读取", "required": True, "confirmation": "confirmed", "case_mode": "AND", "case_ids": ["TC-02"]})
        cases["testcases"].append({"id": "TC-02", "title": "重新进入", "classification_reason": "r", "role": "管理员", "cleanup": "无", "required": True, "feature_ids": ["FP-01-A"], "acceptance_ids": ["AC-01"], "steps": [{"action": "重新进入", "expected": "保留"}], "assertions": [], "data": {}})
        res = tm.reverse_check("保存备注成功后，重新进入问卷应保留修改内容。", cases)
        self.assertTrue(any(g["obligation"] == "重新进入" for g in res["gaps"]))

    def test_complete_chain_has_no_gap(self):
        cases = _cases()
        cases["acceptance"] = [
            {"id": "AC-01", "requirement_id": "REQ-01", "description": "保存备注成功后提示成功", "reason": "r", "oracle": "提示", "required": True, "confirmation": "confirmed", "case_mode": "AND", "case_ids": ["TC-01"]},
            {"id": "AC-02", "requirement_id": "REQ-01", "description": "重新进入问卷应保留修改内容且一致", "reason": "r", "oracle": "重进读取", "required": True, "confirmation": "confirmed", "case_mode": "AND", "case_ids": ["TC-02"]},
        ]
        cases["testcases"] = [
            {"id": "TC-01", "title": "保存备注", "classification_reason": "r", "role": "管理员", "cleanup": "无", "required": True, "feature_ids": ["FP-01-A"], "acceptance_ids": ["AC-01"], "steps": [{"action": "保存", "expected": "提示成功"}], "assertions": [], "data": {}},
            {"id": "TC-02", "title": "重新进入读取", "classification_reason": "r", "role": "管理员", "cleanup": "无", "required": True, "feature_ids": ["FP-01-A"], "acceptance_ids": ["AC-02"], "steps": [{"action": "重新进入", "expected": "保留修改内容且一致"}], "assertions": [], "data": {}},
        ]
        res = tm.reverse_check("保存备注成功后，重新进入问卷应保留修改内容。", cases)
        self.assertEqual(res["gaps"], [])

    def test_cli_returns_gap_count_and_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            cp = Path(tmp) / "cases.json"; cp.write_text(json.dumps(_cases(), ensure_ascii=False), encoding="utf-8")
            out = Path(tmp) / "r.json"
            r = subprocess.run([sys.executable, str(SCRIPTS / "trace_matrix.py"), "--cases", str(cp), "--requirement-text", "保存备注成功后，重新进入问卷应保留修改内容。", "--out", str(out)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0)
            self.assertTrue(out.is_file())


class TaskPoolTests(unittest.TestCase):
    def test_candidate_must_have_disposition(self):
        with self.assertRaises(ValueError):
            tp.normalize_candidate({"id": "C1", "title": "分支"})
        item = tp.normalize_candidate({"id": "C1", "title": "打开只读分支", "expected": "页面显示入口", "disposition": "ready"})
        self.assertEqual(item["disposition"], "ready")

    def test_ready_candidate_requires_action_and_oracle(self):
        with self.assertRaises(ValueError):
            tp.normalize_candidate({"id": "C1", "disposition": "ready"})
        with self.assertRaises(ValueError):
            tp.normalize_candidate({"id": "C1", "title": "打开", "disposition": "ready"})

    def test_merged_and_blocks_require_target_or_recovery(self):
        with self.assertRaises(ValueError):
            tp.normalize_candidate({"id": "C1", "disposition": "merged", "reason": "重复"})
        with self.assertRaises(ValueError):
            tp.normalize_candidate({"id": "C1", "disposition": "blocked"})
        ok = tp.normalize_candidate({"id": "C1", "disposition": "merged", "merged_into": "EXP-1", "reason": "重复"})
        self.assertEqual(ok["merged_into"], "EXP-1")

    def test_pool_merges_formal_exploration_candidates_and_auth(self):
        cases = _cases(); cases["testcases"][0]["requires_write"] = True
        rep = {"ready_items": [{"id": "EXP-1", "action": "只读", "risk": "high"}], "items": []}
        cand = [{"id": "C1", "title": "新入口", "expected": "x", "disposition": "ready"}]
        res = tp.build_task_pool(cases, rep, cand, {"writes_allowed": False})
        self.assertEqual(res['counts']['ready'], 1)
        self.assertEqual(res['counts']['approval_required'], 2)
        self.assertTrue(any(t["source"] == "lead" for t in res["tasks"]))

    def test_blocked_recovery_only_requeues_after_verified_condition(self):
        rep = {"items": [{"id": "EXP-B", "status": "BLOCKED", "action": "必答校验", "blocked_reason": "问卷草稿", "recovery_condition": {"condition": "重新发布", "verified": False}}]}
        res = tp.build_task_pool(None, rep)
        self.assertEqual(res["counts"]["blocked"], 1)
        rep['items'][0]['recovery_condition']['verified'] = True
        self.assertEqual(tp.build_task_pool(None,rep)['ready_count'], 0)
        rep['items'][0].update(side_effect_pending=False)
        rep['items'][0]['recovery_condition']['evidence'] = '重新读取发布状态'
        res = tp.build_task_pool(None, rep)
        self.assertEqual(res["counts"]["ready"], 1)

    def test_completed_task_is_not_requeued(self):
        cases = _cases(); cases["execution_status"] = [{"id": "TC-01", "status": "PASS"}]
        res = tp.build_task_pool(cases, {"items": []})
        self.assertEqual(res["counts"]["ready"], 0)
        t = next(t for t in res["tasks"] if t["id"] == "TC-01")
        self.assertEqual(t["status"], "done")


class ObservationReviewTests(unittest.TestCase):
    def test_consistent_observation_not_flagged(self):
        res = obr.review([{"id": "O1", "before": "A", "after": "B", "saved": "B", "reread": "B", "page_a": "B", "page_b": "B", "actual": "B", "expected": "B"}])
        self.assertEqual(res["findings"], [])

    def test_differences_become_pending_candidates_not_defects(self):
        res = obr.review([{"id": "O1", "saved": "B", "reread": "A", "actual": "下载报告", "expected": "下载报告并保存"}])
        self.assertTrue(any(f["kind"] == "reread" for f in res["findings"]))
        self.assertTrue(all(f["verdict"] == "pending_review" for f in res["findings"]))
        self.assertTrue(any(f["strength"] == "advisory" or f["strength"] == "high" for f in res["findings"]))

    def test_reference_copy_difference_without_requirement_is_pending_not_finding(self):
        res = obr.review([{"id": "O1", "actual": "下载报告", "reference": "下载报告并保存"}])
        self.assertEqual(len(res["findings"]), 0)
        self.assertTrue(any(p["kind"] == "reference_copy_difference" for p in res["pending_confirmation"]))

    def test_observed_anomaly_without_conclusion_is_preserved(self):
        res = obr.review([{"id": "O1", "anomaly": "按钮无响应"}])
        self.assertTrue(any(p["observation_id"] == "O1" for p in res["pending_confirmation"]))

    def test_challenge_has_six_views_and_gaps(self):
        res = obr.challenge_views([], [])
        self.assertEqual(len(res["views"]), 6)
        self.assertEqual(res["gap_count"], 6)
        res2 = obr.challenge_views([{"id": "O1", "expected": "x"}], [v["view"] for v in res["views"]])
        self.assertEqual(res2['gap_count'], 6)  # 只有视角名称，不能证明复核
        linked = [{'view': v['view'], 'observation_id':'O1', 'reason':'已读回'} for v in res['views']]
        self.assertEqual(obr.challenge_views([{'id':'O1','actual':'x','evidence':'shot'}], linked)['gap_count'], 0)


class RunnerIntegrationTests(unittest.TestCase):
    def test_queue_state_merges_ready_candidates_and_blocks_unprocessed(self):
        rep = {"items": [], "ready": [], "gate": {}, "needs_reconcile": []}
        q = er.queue_state(rep)
        self.assertEqual(q["ready"], 0)
        q = er.queue_state({"items": [], "ready": [], "gate": {}, "candidates": [{"id": "C1", "disposition": "ready", "title": "do", "expected": "x"}]})
        self.assertEqual(q['ready'], 0)
        self.assertTrue(q['unprocessed_candidates'])
        rep.update(ready=['C1'], candidates=[dict(id='C1',action='查看',expected='x',disposition='ready',requires_write=False,side_effect_pending=False)])
        self.assertEqual(er.queue_state(rep)['ready_candidate_ids'], ['C1'])
        self.assertEqual(er.queue_state(rep, {})['ready'], 0)
        stop = er.evaluate_stop(er.queue_state({"items": [], "ready": [], "gate": {}, "candidates": [{"id": "C2"}]}), [], 2)
        self.assertFalse(stop["stop"])
        self.assertFalse(stop["convergence"])

    def test_batch_plan_preserves_candidate_ready(self):
        rep = {"items": [], "ready": ["EXP-1"], "gate": {"next_actions": {"ordered": [{"id": "EXP-1"}]}}, "needs_reconcile": []}
        caps = {"channels": {"browser_selfhost": {"state": "available"}}}
        plan = er.build_batch_plan(rep, caps, {}, 1)
        self.assertEqual(plan["ready_queue"], ["EXP-1"])


class AuditRegression(unittest.TestCase):
    def test_foreign_object(self):
        self.assertEqual(tm.reverse_check('保存标题成功后，重新进入应保留修改内容。', _cases())['covered'], 0)

    def test_state_and_reference(self):
        r = obr.review([dict(before=1, after=1, expect_change=True, actual='关闭', reference='导出')])
        self.assertEqual(len(r['findings']), 1)
        self.assertEqual(len(r['pending_confirmation']), 1)

    def test_nested_answer(self):
        with tempfile.TemporaryDirectory() as d:
            task = Path(d)/'input'; task.mkdir()
            (task/'a.jsonl').write_text('{"x":{"hidden_answers":[]}}', encoding='utf8')
            with self.assertRaises(ValueError):
                ep.prepare('design', task, Path(d)/'out')
            self.assertFalse((Path(d)/'out').exists())

    def test_actual_ready_shape(self):
        report = dict(ready=['E'],items=[dict(id='E',status='NOT_RUN')])
        self.assertEqual(tp.build_task_pool(None,report)['ready_count'],1)
        self.assertEqual(tp.build_task_pool(dict(testcases=[dict(id='W',requires_write=True)]))['ready_count'],0)


class FeedbackAndEvalTests(unittest.TestCase):
    def test_triage_requires_valid_primary_or_marks_unconfirmed(self):
        res = fbt.triage({"feedback": [{"id": "F1", "title": "漏了复制", "hint": "M03"}]})
        self.assertEqual(res["feedback"][0]["primary_cause"], "M03")
        self.assertFalse(res["feedback"][0]["cause_confirmed"])
        self.assertEqual(res["unconfirmed"], 1)
        with self.assertRaises(ValueError):
            fbt.triage({"feedback": [{"id": "F1", "primary_cause": "M99"}]})

    def test_triage_capability_change_is_generic_not_answer_copy(self):
        res = fbt.triage({"feedback": [{"id": "F1", "primary_cause": "M02", "sample": "1037802", "title": "富文本下游展示"}]})
        self.assertNotIn("1037802", res["feedback"][0]["capability_change"])

    def test_eval_pack_rejects_answer_files_and_keeps_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task"; task.mkdir(); (task / "requirement.md").write_text("需求", encoding="utf-8")
            (task / "answers.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                ep.prepare("design", task, Path(tmp) / "run")
            (task / "answers.json").unlink()
            manifest = ep.prepare("design", task, Path(tmp) / "run")
            self.assertFalse(manifest["answer_included"])
            self.assertTrue((Path(tmp) / "run" / "eval-manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
