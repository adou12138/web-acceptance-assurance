"""交付前对账（delivery_reconcile.py）专项测试。

用本轮真实案例的四条验收线驱动：
  1. `360-report`（数字开头子命令）不能从覆盖盘点漏掉；
  2. `bind` 不能凭证据文件名命中判"已测"——必须绑定台账 FINISH/探索记录；
  3. 计划外场景（DSL 专项）不能覆盖既有用例成绩——须独立编号或登记更正；
  4. 翻案后的撤回判据不得继续出现在问题表/报告中。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import delivery_reconcile as dr  # noqa: E402
import execution_ledger as el  # noqa: E402

SCRIPT = ROOT / "scripts" / "delivery_reconcile.py"
DESIGN = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
CONTEXT = {"target_url": "https://example.invalid/test", "environment": "test",
           "application_version": "build-1", "role_scope": ["editor"],
           "feature_flags": {}, "dependency_mode": "sandbox"}


def _assertions():
    return [{"check": "项目重新打开后的名称", "actual": "新名称", "matched": True}]


class DeliveryReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ledger-run1"
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        self.design = json.loads(json.dumps(DESIGN))
        el.initialize(self.ws, self.design, CONTEXT, "ROUND-1", [])
        self.cases = self.root / "cases.json"
        self.cases.write_text(json.dumps(self.design, ensure_ascii=False), encoding="utf-8")

    def _ev(self, name, content="ok"):
        path = self.evidence / name
        path.write_text(content, encoding="utf-8")
        return str(path)

    def _finish(self, attempt_id, case_id, action, evidence, status="PASS", cause="none"):
        el.begin(self.ws, self.design, CONTEXT, attempt_id, case_id, action)
        if status in {"PASS", "FAIL"}:
            assertions = _assertions()
            if status == "FAIL":
                assertions = [{"check": "项目重新打开后的名称", "actual": "旧名称", "matched": False}]
            payload = el.finish(self.ws, self.design, CONTEXT, attempt_id, status,
                                "Observed fixture result", [evidence], assertions,
                                cause, ["BUG-1"] if status == "FAIL" and cause == "product" else [],
                                "No real remote data created")
        else:
            payload = el.finish(self.ws, self.design, CONTEXT, attempt_id, status,
                                "Blocked fixture result", [evidence],
                                [{"check": "项目重新打开后的名称", "actual": "blocked", "matched": False}],
                                "environment", [], "No real remote data created")
        return payload

    def _run(self, **overrides):
        ns = argparse_ns(ledger=str(self.ws), cases=str(self.cases))
        for key, value in overrides.items():
            setattr(ns, key, value)
        return dr.reconcile(ns)

    def test_clean_ledger_has_no_gaps(self):
        ev = self._ev("EV-TC-NAME-001.stdout")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev)
        result = self._run()
        self.assertEqual(result["counts"]["gaps"], 0)
        self.assertTrue(result["chain_verified"])
        self.assertEqual(result["regression"]["reported"]["counts"]["PASS"], 1)

    def test_bind_cannot_be_marked_tested_by_filename_only(self):
        ev = self._ev("EV-COV-bind.stdout", '{"ok":false,"error":"用户体系不存在"}')
        inventory = self.root / "inventory.csv"
        inventory.write_text(
            "命令组,子命令,是否已测,对应用例,备注\n"
            "user-system,bind,是,【补测】,EV-COV-bind\n",
            encoding="utf-8-sig")
        # 只有文件名/文件存在，台账与探索记录都没有执行记录 → 拒绝
        result = self._run(inventory=str(inventory))
        codes = [g["code"] for g in result["gaps"]]
        self.assertIn("coverage_claim_without_ledger_binding", codes)
        # 登记为独立探索记录并绑定证据后 → 通过
        records = self.root / "exploration.jsonl"
        records.write_text(json.dumps({
            "record_id": "EXP-BIND-01", "command": "wjx user-system bind --sysid 1",
            "status": "PASS", "evidence": [ev]}, ensure_ascii=False) + "\n", encoding="utf-8")
        inventory.write_text(
            "命令组,子命令,是否已测,对应用例,备注\n"
            "user-system,bind,是,EXP-BIND-01,EV-COV-bind\n",
            encoding="utf-8-sig")
        result = self._run(inventory=str(inventory), exploration_records=str(records))
        codes = [g["code"] for g in result["gaps"]]
        self.assertNotIn("coverage_claim_without_ledger_binding", codes)

    def test_catalog_includes_numeric_action_360_report(self):
        catalog = {"ok": True, "data": {"actions": [
            {"id": "response.360-report", "service": "default", "action": "1001102", "source": "api"},
            {"id": "completion.install", "service": "default",
             "action": "builtin:completion.install", "source": "builtin"},
        ]}}
        cat_path = self.root / "catalog.json"
        cat_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        inventory = self.root / "inventory.csv"
        inventory.write_text(
            "命令组,子命令,是否已测,对应用例,备注\n"
            "completion,install,是,EXP-COMP-01,\n",
            encoding="utf-8-sig")
        result = self._run(inventory=str(inventory), catalog=str(cat_path))
        missing = [g for g in result["gaps"]
                   if g["code"] == "catalog_http_action_missing_from_inventory"]
        self.assertEqual([g["action"] for g in missing], ["response.360-report"])
        # builtin 条目只披露、不计 HTTP 覆盖分母
        self.assertEqual(result["coverage"]["http_total"], 1)
        self.assertIn("completion.install", result["coverage"]["local_tool_entries"])
        self.assertTrue(any(w["code"] == "local_tool_not_http_coverage"
                            for w in result["warnings"]))
        # 补上 360-report 行后缺口消失
        ev = self._ev("EV-COV-360report.stdout")
        inventory.write_text(
            "命令组,子命令,是否已测,对应用例,备注\n"
            "response,360-report,是,EXP-360-01,EV-COV-360report\n"
            "completion,install,是,EXP-COMP-01,\n",
            encoding="utf-8-sig")
        records = self.root / "exploration.jsonl"
        records.write_text(
            json.dumps({"record_id": "EXP-360-01", "status": "PASS", "evidence": [ev]},
                       ensure_ascii=False) + "\n"
            + json.dumps({"record_id": "EXP-COMP-01", "status": "PASS",
                          "evidence": [self._ev("EV-COV-compinstall.stdout")]},
                         ensure_ascii=False) + "\n",
            encoding="utf-8")
        result = self._run(inventory=str(inventory), catalog=str(cat_path),
                           exploration_records=str(records))
        self.assertFalse([g for g in result["gaps"]
                          if g["code"].startswith("catalog_http_action")])
        self.assertEqual(result["coverage"]["http_covered"], 1)

    def test_scope_overwrite_flagged_and_correction_restores_original(self):
        ev1 = self._ev("EV-SUR005-jsonl.stdout")
        self._finish("A-SUR005", "TC-NAME-001", "批次执行（B2-survey-response）", ev1)
        ev2 = self._ev("EV-R9-SCEN.json")
        # 同用例追加一个不同场景的 attempt，记成 BLOCKED（与原 PASS 冲突）
        self._finish("A-R9-SCEN", "TC-NAME-001", "DSL逻辑场景矩阵自由探索", ev2,
                     status="BLOCKED", cause="environment")
        result = self._run()
        codes = [g["code"] for g in result["gaps"]]
        self.assertIn("case_scope_overwritten", codes)
        # 更正：把该 attempt 归为独立探索（不改写原台账），回归成绩回到原始 PASS
        corrections = self.root / "corrections.json"
        corrections.write_text(json.dumps({"corrections": [{
            "attempt_id": "A-R9-SCEN", "case_id": "TC-NAME-001",
            "to": "EXP-LOGIC-SCEN-01", "reason": "计划外场景应独立编号"}]},
            ensure_ascii=False), encoding="utf-8")
        result = self._run(scope_corrections=str(corrections))
        self.assertNotIn("case_scope_overwritten", [g["code"] for g in result["gaps"]])
        self.assertEqual(result["regression"]["reported"]["counts"]["BLOCKED"], 1)
        self.assertEqual(result["regression"]["corrected"]["counts"]["PASS"], 1)
        self.assertEqual(result["regression"]["corrected"]["outcomes"]["TC-NAME-001"]["attempt_ids"],
                         ["A-SUR005"])
        self.assertEqual(result["regression"]["scope_corrections"][0]["to"], "EXP-LOGIC-SCEN-01")

    def test_stale_retracted_criterion_in_issue_table_flagged(self):
        issue = self.root / "issues.csv"
        issue.write_text(
            "问题编号,问题标题,问题现象,复现步骤,原因分析,归类,当前状态/建议,来源与证据\n"
            "P-01,update 逻辑,现象,步骤,行为探针：提交 Q2≠选项4 且不带第8题答案被服务端拒,服务端缺陷,待修,E-16\n",
            encoding="utf-8-sig")
        retractions = self.root / "retractions.json"
        retractions.write_text(json.dumps({"retractions": [{
            "id": "R-01", "source": "E-16", "finding_ids": ["P-01"],
            "retracted_criteria": ["行为探针：提交 Q2≠选项4 且不带第8题答案被服务端拒"]}]},
            ensure_ascii=False), encoding="utf-8")
        result = self._run(issue_table=str(issue), retractions=str(retractions))
        self.assertTrue(any(g["code"] == "stale_retracted_criterion_cited"
                            for g in result["gaps"]))
        # 改写问题表，撤回说明只在披露标记旁出现 → 不告警
        issue.write_text(
            "问题编号,问题标题,问题现象,复现步骤,原因分析,归类,当前状态/建议,来源与证据\n"
            "P-01,update 逻辑,读回未证明,步骤,update 通道待服务端确认（原行为探针判据已撤回，不再作为依据）,服务端待确认,待确认,E-16\n",
            encoding="utf-8-sig")
        result = self._run(issue_table=str(issue), retractions=str(retractions))
        self.assertNotIn("stale_retracted_criterion_cited", [g["code"] for g in result["gaps"]])

    def test_review_log_requires_disposition_for_every_finding(self):
        review = self.root / "review.csv"
        review.write_text(
            "编号,类别,对象,过程,结论,备注\n"
            "E-16,B,逻辑,现象,结论,\nE-17,B,modify,现象,结论,\n", encoding="utf-8-sig")
        dispositions = self.root / "dispositions.json"
        dispositions.write_text(json.dumps({"dispositions": [
            {"source_id": "E-16", "disposition": "展示", "target": "P-01"}]},
            ensure_ascii=False), encoding="utf-8")
        issue = self.root / "issue.csv"
        issue.write_text("问题编号,问题标题\nP-01,逻辑\n", encoding="utf-8-sig")
        result = self._run(review_log=str(review), dispositions=str(dispositions),
                           issue_table=str(issue))
        missing = [g for g in result["gaps"] if g["code"] == "finding_without_disposition"]
        self.assertEqual([g["source_id"] for g in missing], ["E-17"])

    def test_legitimate_retest_with_designed_command_evidence_not_flagged(self):
        design = json.loads(json.dumps(DESIGN))
        design["testcases"][0]["steps"] = [
            {"action": "在终端执行「wjx response download --vid <vid> --format json」",
             "expected": "返回下载任务"}]
        ws = self.root / "retest-ledger"
        el.initialize(ws, design, CONTEXT, "ROUND-R", [])
        ev1 = self._ev("EV-RSP003-download.stderr", "timeout")
        ev2 = self._ev("EV-RSP3-download4.stdout", '{"ok":true}')
        el.begin(ws, design, CONTEXT, "A-1", "TC-NAME-001", "批次执行（B2）")
        el.finish(ws, design, CONTEXT, "A-1", "BLOCKED", "导出超时", [ev1],
                  [{"check": "项目重新打开后的名称", "actual": "blocked", "matched": False}],
                  "environment", [], "cleanup")
        el.begin(ws, design, CONTEXT, "A-2", "TC-NAME-001", "有答卷问卷导出验证")
        el.finish(ws, design, CONTEXT, "A-2", "PASS", "导出成功", [ev2],
                  _assertions(), "none", [], "cleanup")
        cases_path = self.root / "cases-retest.json"
        cases_path.write_text(json.dumps(design, ensure_ascii=False), encoding="utf-8")
        result = self._run(ledger=str(ws), cases=str(cases_path))
        self.assertNotIn("case_scope_overwritten", [g["code"] for g in result["gaps"]])
        self.assertTrue(any(w["code"] == "case_attempt_scope_differs"
                            for w in result["warnings"]))

    def test_evidence_hash_mismatch_flagged(self):
        ev = self._ev("EV-1.stdout", "original")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev)
        Path(ev).write_text("changed", encoding="utf-8")
        result = self._run()
        self.assertTrue(any(g["code"] == "evidence_hash_mismatch" for g in result["gaps"]))
        self.assertEqual(result["regression"]["reported"]["outcomes"]["TC-NAME-001"]["status"],
                         "BLOCKED")

    def test_cli_enforce_returns_1_on_gaps(self):
        ev = self._ev("EV-1.stdout")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev)
        inventory = self.root / "inventory.csv"
        inventory.write_text(
            "命令组,子命令,是否已测,对应用例,备注\n"
            "user-system,bind,是,【补测】,EV-COV-bind\n", encoding="utf-8-sig")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--ledger", str(self.ws), "--cases", str(self.cases),
             "--inventory", str(inventory), "--out", str(self.root / "out.json"), "--enforce"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 1)
        report = json.loads((self.root / "out.json").read_text(encoding="utf-8"))
        self.assertEqual(report["schema"], "delivery-reconcile/1")
        self.assertGreater(report["counts"]["gaps"], 0)

    # ---- 评审修复（v2.7.2）：混合阻断误报 / 去向强校验 / 链不可验 / 口径对齐 ----

    def test_blocked_first_then_pass_not_warned_as_blocked_only(self):
        ev1 = self._ev("EV-A.stdout")
        ev2 = self._ev("EV-B.stdout")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev1, status="BLOCKED", cause="environment")
        self._finish("A-2", "TC-NAME-001", "保存名称", ev2, status="PASS")
        inventory = self.root / "inventory.csv"
        inventory.write_text(
            "命令组,子命令,是否已测,对应用例,备注,证据\n"
            "survey,save,是,TC-NAME-001,—,\n", encoding="utf-8-sig")
        result = self._run(inventory=str(inventory))
        self.assertNotIn("coverage_claim_bound_blocked_case",
                         [w["code"] for w in result["warnings"]])
        self.assertEqual(
            result["regression"]["reported"]["outcomes"]["TC-NAME-001"]["status"], "PASS")

    def test_disposition_values_targets_and_reasons_validated(self):
        review = self.root / "review.csv"
        review.write_text("编号,类别\nE-16,B\n", encoding="utf-8-sig")
        issue = self.root / "issue.csv"
        issue.write_text("问题编号,问题标题\nP-01,逻辑\n", encoding="utf-8-sig")
        disp = self.root / "disp.json"

        def codes(entries):
            disp.write_text(json.dumps({"dispositions": entries}, ensure_ascii=False),
                            encoding="utf-8")
            result = self._run(review_log=str(review), dispositions=str(disp),
                               issue_table=str(issue))
            return [g["code"] for g in result["gaps"]]

        self.assertIn("disposition_invalid", codes([{"source_id": "E-16"}]))
        self.assertIn("disposition_invalid",
                      codes([{"source_id": "E-16", "disposition": "忽略", "target": "P-01"}]))
        self.assertIn("disposition_target_missing",
                      codes([{"source_id": "E-16", "disposition": "合并"}]))
        self.assertIn("disposition_target_missing",
                      codes([{"source_id": "E-16", "disposition": "展示", "target": "P-99"}]))
        self.assertIn("disposition_reason_missing",
                      codes([{"source_id": "E-16", "disposition": "排除", "note": "  "}]))
        self.assertEqual(codes([{"source_id": "E-16", "disposition": "展示", "target": "P-01"}]), [])
        self.assertEqual(codes([{"source_id": "E-16", "disposition": "排除",
                                 "note": "非独立问题"}]), [])

    def test_tampered_ledger_chain_is_gap_and_enforce_fails(self):
        ev = self._ev("EV-1.stdout")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev)
        events_file = self.ws / "events.jsonl"
        lines = events_file.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["case_id"] = "TC-TAMPERED"
        lines[0] = json.dumps(first, ensure_ascii=False)
        events_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        result = self._run()
        self.assertFalse(result["chain_verified"])
        self.assertIn("ledger_chain_unverified", [g["code"] for g in result["gaps"]])
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--ledger", str(self.ws), "--cases", str(self.cases),
             "--enforce"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 1)

    def test_scope_correction_can_reassign_attempt_to_another_case(self):
        second_id = self.design["testcases"][1]["id"]
        ev1 = self._ev("EV-A.stdout")
        ev2 = self._ev("EV-B.json")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev1)
        self._finish("A-2", "TC-NAME-001", "另一场景探索", ev2)
        raw = self._run()
        self.assertEqual(raw["regression"]["reported"]["outcomes"][second_id]["status"], "NOT_RUN")
        corrections = self.root / "corrections.json"
        corrections.write_text(json.dumps({"corrections": [{
            "attempt_id": "A-2", "case_id": "TC-NAME-001", "to": second_id,
            "reason": "该 attempt 实属第二用例"}]}, ensure_ascii=False), encoding="utf-8")
        result = self._run(scope_corrections=str(corrections))
        corrected = result["regression"]["corrected"]["outcomes"]
        self.assertEqual(corrected["TC-NAME-001"]["attempt_ids"], ["A-1"])
        self.assertEqual(corrected[second_id]["status"], "PASS")
        self.assertEqual(corrected[second_id]["attempt_ids"], ["A-2"])
        self.assertEqual(result["regression"]["corrected"]["counts"], {"PASS": 2})

    def test_outcomes_align_with_ledger_on_product_failure_and_pending(self):
        ev1 = self._ev("EV-A.stdout")
        ev2 = self._ev("EV-B.stdout")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev1, status="PASS")
        self._finish("A-2", "TC-NAME-001", "保存名称", ev2, status="FAIL", cause="product")
        result = self._run()
        self.assertEqual(result["regression"]["reported"]["outcomes"]["TC-NAME-001"]["status"],
                         "FAIL")

        ws2 = self.root / "pending-ledger"
        el.initialize(ws2, self.design, CONTEXT, "ROUND-P", [])
        el.begin(ws2, self.design, CONTEXT, "A-PENDING", "TC-NAME-001", "保存名称")
        result = self._run(ledger=str(ws2))
        self.assertEqual(result["regression"]["reported"]["outcomes"]["TC-NAME-001"]["status"],
                         "BLOCKED")

    def test_retraction_string_and_blank_phrases_kept_aligned(self):
        issue = self.root / "issues.csv"
        issue.write_text(
            "问题编号,问题标题,问题现象,复现步骤,原因分析,归类,当前状态/建议,来源与证据\n"
            "P-01,update 逻辑,现象,步骤,逻辑规则未持久化（仍作为缺陷依据）,服务端缺陷,待修,E-16\n",
            encoding="utf-8-sig")
        retractions = self.root / "retractions.json"
        retractions.write_text(json.dumps({"retractions": [{
            "id": "R-01", "source": "E-16", "finding_ids": "P-01",
            "retracted_criteria": ["  ", "", "逻辑规则未持久化"]}]},
            ensure_ascii=False), encoding="utf-8")
        result = self._run(issue_table=str(issue), retractions=str(retractions))
        stale = [g for g in result["gaps"] if g["code"] == "stale_retracted_criterion_cited"]
        self.assertTrue(stale)
        self.assertEqual(stale[0]["phrase"], "逻辑规则未持久化")

    def test_not_checked_lists_skipped_checks(self):
        ev = self._ev("EV-1.stdout")
        self._finish("A-1", "TC-NAME-001", "保存名称", ev)
        result = self._run()
        self.assertTrue(result["checks"]["evidence"])
        self.assertFalse(result["checks"]["inventory"])
        for name in ("inventory", "catalog", "retractions", "dispositions"):
            self.assertIn(name, result["not_checked"])

    def test_evidence_stem_collision_disclosed(self):
        dir_a = self.root / "a"
        dir_b = self.root / "b"
        dir_a.mkdir()
        dir_b.mkdir()
        ev_a = dir_a / "EV-1.stdout"
        ev_b = dir_b / "EV-1.stdout"
        ev_a.write_text("a", encoding="utf-8")
        ev_b.write_text("b", encoding="utf-8")
        self._finish("A-1", "TC-NAME-001", "保存名称", str(ev_a))
        self._finish("A-2", "TC-NAME-001", "保存名称", str(ev_b))
        result = self._run()
        self.assertTrue(any(w["code"] == "evidence_stem_collision"
                            for w in result["warnings"]))


def argparse_ns(**kwargs):
    import argparse
    names = ["ledger", "cases", "issue_table", "report_html", "restricted", "inventory",
             "catalog", "review_log", "dispositions", "retractions", "scope_corrections",
             "exploration_records", "out", "enforce"]
    ns = argparse.Namespace()
    for name in names:
        setattr(ns, name, kwargs.get(name))
    ns.enforce = False
    return ns


if __name__ == "__main__":
    unittest.main()
