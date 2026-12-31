"""LH-USABILITY-01 A 部分：真实接入自动 HTML 交付与交付缺口/冲突/边界验收（仅新合成夹具）。"""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import delivery_bundle as db  # noqa: E402
import execution_ledger as el  # noqa: E402

def build_cases():
    import copy
    design = copy.deepcopy(json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8")))
    design["meta"]["id"] = "DESIGN-SYNTH-USABILITY"
    design["meta"].pop("example_only", None)
    text = json.dumps(design, ensure_ascii=False)
    text = text.replace("TC-NAME-001", "TC-1").replace("TC-NAME-002", "TC-2")
    design = json.loads(text)
    design["testcases"][0]["title"] = "合法名称保存后重开读回"
    design["testcases"][1]["title"] = "空名称拒绝且原名称不变"
    return design


CTX = {"target_url": "https://example.invalid/test", "environment": "test",
       "application_version": "build-1", "feature_flags": {},
       "role_scope": ["editor"], "dependency_mode": "sandbox"}


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def minimal_inputs(root, layout="flat"):
    """合成一轮最小但真实的交付输入；layout=phase 时放到 01/02/03 阶段目录。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if layout == "phase":
        plan, execute, adj = root / "01-plan", root / "02-execute", root / "03-adjudicate"
    else:
        plan = execute = adj = root
    for d in (plan, execute, adj):
        d.mkdir(parents=True, exist_ok=True)
    _write_json(plan / "review-result.json", {"task": "合成任务", "verdict": "pass"})
    cases_payload = build_cases()
    _write_json(plan / "cases-合成.json", cases_payload)
    ledger_dir = execute / "runs" / "R-1"
    ledger_dir.parent.mkdir(parents=True, exist_ok=True)
    el.initialize(str(ledger_dir), cases_payload, CTX, "R-1", [])
    evidence = execute / "ev-page.txt"
    evidence.write_text("页面打开成功（合成证据）", encoding="utf-8")
    el.begin(str(ledger_dir), cases_payload, CTX, "ATT-1", "TC-1", "修改项目名称")
    el.finish(str(ledger_dir), cases_payload, CTX, "ATT-1", "PASS", "已显示新名称",
              [str(evidence)], [{"check": "项目重新打开后的名称", "actual": "新名称",
                                 "matched": True, "evidence_verified": True}],
              "none", [], "无")
    _write_json(plan / "adversarial-plan.json", {"surfaces": []})
    (execute / "attack-coverage.csv").write_text("surf_id,status\nSURF-1,covered\n", encoding="utf-8")
    _write_json(execute / "exploration-gate.json", {
        "gate": {"planned": 2, "ready_pending": 0, "ready_high_risk": 0,
                 "missing_views": [], "thin_views": [], "verdict_ceiling": "待核实",
                 "view_cells": {"功能": ["PASS", "FAIL"]}}})
    summary = {
        "round_id": "R-1", "planned": 2, "executed": 2,
        "counts": {"PASS": 1, "FAIL": 1, "BLOCKED": 0, "NOT_RUN": 0, "SKIPPED": 0},
        "outcomes": {
            "TC-1": {"status": "PASS", "attempt_ids": ["ATT-1"], "unfinished_attempts": []},
            "TC-2": {"status": "FAIL", "attempt_ids": ["ATT-2"], "unfinished_attempts": []},
        },
        "ready": [], "needs_reconcile": [], "verdict_ceiling": "不通过",
    }
    _write_json(execute / "ledger-summary.json", summary)
    (adj / "findings.jsonl").write_text(json.dumps({
        "id": "F-1", "classification": "product_defect", "tc_ref": "TC-2",
        "title": "备注保存后丢失", "symptom": "备注保存后丢失", "expected": "备注保留",
        "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
        "steps": ["打开", "填写备注", "提交"], "evidence_grade": "E1",
        "basis": ["observed_ui"], "page_observed": True,
        "source": "observed", "evidence_refs": ["02-execute/ev-page.txt", "EV-1"],
        "status": "open"}, ensure_ascii=False) + "\n", encoding="utf-8")
    (adj / "裁决结果.csv").write_text("id,classification\nF-1,product_defect\n", encoding="utf-8")
    (adj / "验收报告.md").write_text("# 验收报告\n\n本轮共 2 条用例。\n", encoding="utf-8")
    return root


class AutoDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_auto_mapping_renders_verified_formal_html_without_manual_render(self):
        root = minimal_inputs(self.base / "任务 空格 样本", layout="phase")
        # 深层诱饵 JSON：不允许全盘 rglob 猜最新/猜唯一。
        _write_json(root / "misc" / "deep" / "fake.json",
                    {"gate": {"planned": 999, "verdict_ceiling": "通过"}})
        manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        self.assertEqual(html["state"], "ok", html)
        path = Path(html["path"])
        self.assertTrue(path.is_file() and path.stat().st_size > 200)
        text = path.read_text(encoding="utf-8")
        for needle in ("验收报告", "TC-1", "TC-2", "F-1", "EV-1", "备注保存后丢失"):
            self.assertIn(needle, text)
        self.assertNotIn("999", text)
        self.assertTrue(html["report_inputs"]["derived_csv"], "无生产者时应标明由用例+摘要派生")
        self.assertTrue(html["report_inputs"]["formally_signed"])
        self.assertIn("exploration-gate.json", html["report_inputs"]["sources"]["gate"])
        self.assertNotIn("fake.json", html["report_inputs"]["sources"]["gate"])
        verdict = db.verify(manifest["manifest_path"])
        self.assertTrue(verdict["ok"], verdict["gaps"])
        self.assertEqual(manifest["missing_required"], [])

    def test_stale_report_archived_before_atomic_replace_and_source_change_detected(self):
        root = minimal_inputs(self.base / "stale")
        stale = root / "final" / "验收报告.html"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("OLD REPORT 旧内容占位", encoding="utf-8")
        old_bytes = stale.read_bytes()
        old_sha = __import__("hashlib").sha256(old_bytes).hexdigest()
        manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        text = Path(html["path"]).read_text(encoding="utf-8")
        self.assertNotIn("OLD REPORT", text, "旧报告必须被新生成覆盖，不能冒充当前报告")
        self.assertNotEqual(html["sha256"], old_sha)
        prev = html.get("previous_report") or {}
        self.assertEqual(prev.get("sha256"), old_sha)
        archived = Path(str(prev.get("archived_to") or ""))
        self.assertTrue(archived.is_file(), "成功替换前必须保全旧报告原件副本")
        self.assertEqual(archived.read_bytes(), old_bytes, "历史归档原件必须逐字节一致")
        self.assertEqual(archived.parent.name, "history")
        self.assertEqual(html["report_inputs"]["previous_report_archive"]["sha256"], old_sha)
        self.assertTrue(db.verify(manifest["manifest_path"])["ok"])
        # 上游 summary 改了但报告没重生成 → verify 必须发现来源变化（过期报告）
        summary_path = root / "ledger-summary.json"
        changed = json.loads(summary_path.read_text(encoding="utf-8"))
        changed["counts"]["PASS"] = 2
        changed["counts"]["FAIL"] = 0
        summary_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        verdict = db.verify(manifest["manifest_path"])
        self.assertFalse(verdict["ok"])
        self.assertTrue(any(g["code"] == "source_changed_after_report"
                            for g in verdict["gaps"]), verdict["gaps"])

    def test_empty_file_is_evidence_invalid_not_delivered(self):
        root = minimal_inputs(self.base / "empty")
        (root / "findings.jsonl").write_text("", encoding="utf-8")
        entries = db.discover(str(root))
        findings = [e for e in entries if e["role"] == "findings"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["status"], "invalid")
        self.assertEqual(findings[0]["problem"], "evidence_invalid")
        self.assertTrue(findings[0]["next_action"])
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "rejected")
        self.assertFalse(db.verify(manifest["manifest_path"])["ok"])

    def test_multiple_candidates_conflict_not_silently_chosen(self):
        root = minimal_inputs(self.base / "conflict")
        (root / "03-adjudicate").mkdir(exist_ok=True)
        (root / "03-adjudicate" / "findings.jsonl").write_text(
            json.dumps({"id": "F-2", "classification": "product_defect"}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        entries = db.discover(str(root))
        findings = [e for e in entries if e["role"] == "findings"][0]
        self.assertEqual(findings["status"], "conflict")
        self.assertEqual(len(findings["candidates"]), 2)
        manifest = db.build(str(root))
        gap = next(g for g in manifest["delivery_gaps"] if g["role"] == "findings")
        self.assertEqual(gap["category"], "reference_conflict")
        self.assertTrue(gap["next_action"])
        verdict = db.verify(manifest["manifest_path"])
        self.assertFalse(verdict["ok"])
        self.assertTrue(any(g["code"] == "role_reference_conflict" for g in verdict["gaps"]))

    def test_adjacent_old_task_same_name_not_borrowed(self):
        old = minimal_inputs(self.base / "旧任务-完整")
        target = self.base / "新任务-缺输入"
        target.mkdir()
        _write_json(target / "ledger-summary.json", {"round_id": "R-2", "counts": {"PASS": 1},
                                                      "outcomes": {"TC-1": {"status": "PASS"}}})
        entries = db.discover(str(target))
        for role in ("review", "cases", "findings", "gate"):
            found = [e for e in entries if e["role"] == role]
            self.assertTrue(all(e["path"] is None for e in found), f"不得借用相邻旧任务 {role}")
        manifest = db.build(str(target), explore_report=True)
        missing = {g["role"] for g in manifest["delivery_gaps"]}
        self.assertIn("findings", missing)
        self.assertTrue(all(Path(p).resolve().is_relative_to(target.resolve())
                            for p in (target / "final").iterdir()))
        self.assertNotEqual(target.resolve(), old.resolve())

    def test_missing_optional_material_is_not_applicable_and_wrong_schema_rejected(self):
        root = minimal_inputs(self.base / "optional")
        entries = db.discover(str(root))
        collection = [e for e in entries if e["role"] == "collection"][0]
        self.assertEqual(collection["status"], "missing")
        self.assertEqual(collection["problem"], "not_applicable")
        manifest = db.build(str(root))
        self.assertFalse(any(g["role"] == "collection" for g in manifest["delivery_gaps"]))
        data = json.loads(Path(manifest["manifest_path"]).read_text(encoding="utf-8"))
        data["schema"] = "delivery-manifest/0.1"
        Path(manifest["manifest_path"]).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        verdict = db.verify(manifest["manifest_path"])
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict.get("code"), "bad_schema")

    def test_build_without_gate_produces_honest_degraded_stage_html(self):
        root = minimal_inputs(self.base / "no-gate")
        for p in (root / "exploration-gate.json", root / "02-execute" / "exploration-gate.json"):
            if p.exists():
                p.unlink()
        manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        self.assertEqual(html["state"], "degraded", html)
        text = Path(html["path"]).read_text(encoding="utf-8")
        self.assertIn("阶段性报告（非完整验收报告）", text)
        self.assertIn("探索门禁", text)
        self.assertFalse(html["report_inputs"]["formally_signed"])
        verdict = db.verify(manifest["manifest_path"])
        self.assertTrue(verdict["ok"], verdict["gaps"])
        self.assertTrue(any(n["code"] == "html_degraded_stage" for n in verdict["notices"]))

    def test_explicit_dataset_conflict_with_discovered_csv_rejects_signing(self):
        root = minimal_inputs(self.base / "manual-conflict")
        auto = db.build(str(root), explore_report=True)
        # 再造一份不同的真实 CSV 放进确定路径，同时手工指定另一份数据集 → 冲突拒签。
        manual = root / "手工结果表.csv"
        manual.write_text("view,id,action,risk,status\n功能,TC-X,手工,medium,PASS\n",
                          encoding="utf-8")
        ledger = root / "执行结果表.csv"
        ledger.write_text("view,id,action,risk,status\n功能,TC-1,自动,medium,PASS\n",
                          encoding="utf-8")
        gate = root / "exploration-gate.json"
        manifest = db.build(str(root), explore_report=True,
                            dataset=[f"手工::{manual}::{gate}"])
        self.assertEqual(manifest["html_report"]["state"], "rejected")
        self.assertIn("不一致", manifest["html_report"]["reason"])
        self.assertFalse(db.verify(manifest["manifest_path"])["ok"])
        self.assertTrue(auto["html_report"]["state"] == "ok")

    def test_rejected_conflict_keeps_old_original_hash_and_standalone_says_unsigned(self):
        root = minimal_inputs(self.base / "stale-rejected")
        alt = root / "03-adjudicate" / "exploration-gate.json"
        _write_json(alt, {"gate": {"planned": 0, "verdict_ceiling": "通过"}})
        final = root / "final"
        final.mkdir(exist_ok=True)
        stale = final / "验收报告.html"
        old_bytes = b"<html><body><h1>OLD_REPORT_MARKER</h1></body></html>"
        stale.write_bytes(old_bytes)
        manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        self.assertEqual(html["state"], "rejected")
        self.assertIsNone(html.get("path"), "拒签不得把旧报告路径作为本轮报告返回")
        self.assertEqual(stale.read_bytes(), old_bytes, "拒签/冲突时旧原件必须保留且哈希不变")
        self.assertFalse((final / "history").exists() and list((final / "history").iterdir()),
                         "未签发不得制造历史归档副本")
        leftovers = [p.name for p in final.iterdir() if p.name.startswith(".验收报告.")]
        self.assertEqual(leftovers, [], "拒签/失败不得残留临时报告")
        csv_text = (final / "交付清单.csv").read_text(encoding="utf-8-sig")
        self.assertNotIn("验收报告.html", csv_text, "交付清单不得把旧报告写成当前统一入口")
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("正式验收报告未签发", standalone)
        self.assertIn("探索门禁存在多个不同候选", standalone)
        self.assertIn("本页仅为交付索引", standalone)
        self.assertNotIn("OLD_REPORT_MARKER", standalone)
        self.assertNotIn('class="big pass">通过', standalone, "拒签时门面不得继续展示通过结论")

    def test_archive_failure_keeps_old_original_and_does_not_claim_new_report(self):
        root = minimal_inputs(self.base / "archive-fail")
        final = root / "final"
        final.mkdir(exist_ok=True)
        stale = final / "验收报告.html"
        old_bytes = b"<html><body><h1>OLD_ARCHIVE_FAIL_MARKER</h1></body></html>"
        stale.write_bytes(old_bytes)
        blocker = final / "history"
        blocker.write_bytes(b"not a directory")
        manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        self.assertEqual(html["state"], "failed", html)
        self.assertIn("旧报告归档失败", html.get("reason") or "")
        self.assertIsNone(html.get("path"))
        self.assertEqual(stale.read_bytes(), old_bytes, "归档失败不得删除或改写旧原件")
        self.assertEqual(blocker.read_bytes(), b"not a directory")
        leftovers = [p.name for p in final.iterdir() if p.name.startswith(".验收报告.")]
        self.assertEqual(leftovers, [], "归档失败必须清理临时报告")
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("正式验收报告未签发", standalone)
        self.assertIn("旧报告归档失败", standalone)
        self.assertNotIn("OLD_ARCHIVE_FAIL_MARKER", standalone)
        self.assertNotIn('class="big pass">通过', standalone)

    def test_atomic_replace_failure_keeps_old_original_and_no_temp_left(self):
        import unittest.mock as mock
        root = minimal_inputs(self.base / "replace-fail")
        final = root / "final"
        final.mkdir(exist_ok=True)
        stale = final / "验收报告.html"
        old_bytes = b"<html><body><h1>OLD_REPLACE_FAIL_MARKER</h1></body></html>"
        stale.write_bytes(old_bytes)
        real_replace = db.os.replace

        def flaky_replace(src, dst):
            if Path(dst) == stale:
                raise OSError("合成替换失败")
            return real_replace(src, dst)

        with mock.patch.object(db.os, "replace", side_effect=flaky_replace):
            manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        self.assertEqual(html["state"], "failed", html)
        self.assertIn("原子替换失败", html.get("reason") or "")
        self.assertIsNone(html.get("path"))
        self.assertEqual(stale.read_bytes(), old_bytes, "原子替换失败不得丢旧原件")
        leftovers = [p.name for p in final.iterdir() if p.name.startswith(".验收报告.")]
        self.assertEqual(leftovers, [], "替换失败必须清理临时报告")
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("正式验收报告未签发", standalone)
        self.assertNotIn("OLD_REPLACE_FAIL_MARKER", standalone)

    def test_renderer_failure_keeps_old_original_hash_and_clean_temp(self):
        root = minimal_inputs(self.base / "render-fail")
        final = root / "final"
        final.mkdir(exist_ok=True)
        stale = final / "验收报告.html"
        old_bytes = b"<html><body><h1>OLD_RENDER_FAIL_MARKER</h1></body></html>"
        stale.write_bytes(old_bytes)
        manifest = db.build(str(root), explore_report=True,
                            renderer=root / "missing_renderer.py")
        html = manifest["html_report"]
        self.assertEqual(html["state"], "failed", html)
        self.assertIsNone(html.get("path"))
        self.assertEqual(stale.read_bytes(), old_bytes)
        leftovers = [p.name for p in final.iterdir() if p.name.startswith(".验收报告.")]
        self.assertEqual(leftovers, [])
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("正式验收报告未签发", standalone)
        self.assertNotIn("OLD_RENDER_FAIL_MARKER", standalone)

    def test_file_evidence_refs_render_as_safe_relative_links_and_nonfiles_stay_text(self):
        root = minimal_inputs(self.base / "evidence-links", layout="phase")
        (root / "03-adjudicate" / "findings.jsonl").write_text(json.dumps({
            "id": "F-1", "classification": "product_defect", "tc_ref": "TC-2",
            "title": "备注保存后丢失", "symptom": "备注保存后丢失", "expected": "备注保留",
            "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
            "steps": ["打开", "填写备注", "提交"], "evidence_grade": "E1",
            "basis": ["observed_ui"], "page_observed": True, "source": "observed",
            "evidence_refs": ["02-execute/ev-page.txt", "EV-1", "../../Windows/win.ini"],
            "status": "open"}, ensure_ascii=False) + "\n", encoding="utf-8")
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "ok", manifest["html_report"])
        report = Path(manifest["html_report"]["path"]).read_text(encoding="utf-8")
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        for text in (report, standalone):
            self.assertIn('href="../02-execute/ev-page.txt"', text)
            self.assertIn(">02-execute/ev-page.txt</a>", text)
            self.assertIn("EV-1", text)
            self.assertNotIn('href="../../Windows', text)
            self.assertNotIn('href="C:', text)
            self.assertNotIn('href="' + str(root.resolve()), text)
        self.assertIn("<code>EV-1</code>", report)
        self.assertIn("<code>../../Windows/win.ini</code>", report, "越界路径只作原文展示，不得变成链接")

    def test_non_defect_findings_summary_does_not_fail_html_core_check(self):
        root = minimal_inputs(self.base / "non-defect")
        (root / "findings.jsonl").write_text(json.dumps({
            "id": "F-9", "classification": "not_a_defect", "status": "closed",
            "title": "合成观察", "note": "预期设计，不计缺陷",
            "basis": ["observed_ui"], "page_observed": True,
            "evidence_refs": ["EV-9"]}, ensure_ascii=False) + "\n", encoding="utf-8")
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "ok", manifest["html_report"])
        text = Path(manifest["html_report"]["path"]).read_text(encoding="utf-8")
        self.assertIn("F-9", text)
        self.assertIn("非缺陷裁决条目", text)


class AutoDeliveryPhaseGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import phase_gate as pg
        self.pg = pg

    def test_adjudicate_complete_auto_builds_html_and_records_actual_artifacts(self):
        pg = self.pg
        minimal_inputs(self.root)
        state_path = self.root / "phase-state.json"
        state = pg.init_state(state_path, "TASK-AUTO-HTML", "SESS-A",
                              pg.ROUTING["plan"]["model_class"],
                              pg.ROUTING["plan"]["model_hint"])
        # 直接准备裁决阶段 in_progress（本用例只验收裁决收尾自动交付调用链）
        for name in pg.PHASES:
            state["phases"][name]["status"] = "done" if name != "adjudicate" else "in_progress"
        state["phases"]["adjudicate"]["session"] = "SESS-A"
        pg.save(state_path, state)
        proc = __import__("subprocess").run(
            [sys.executable, str(SCRIPTS / "phase_gate.py"), "complete", str(state_path),
             "--phase", "adjudicate", "--session", "SESS-A"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        entry = saved["phases"]["adjudicate"]
        delivery = entry["delivery"]
        self.assertEqual(delivery["state"], "provided", delivery.get("gaps"))
        self.assertTrue(delivery["auto_built"])
        report_path = Path(delivery["open_path"])
        self.assertTrue(report_path.is_file())
        self.assertEqual(report_path.name, "验收报告.html")
        self.assertIn(str(report_path.resolve()), [str(Path(a).resolve()) for a in entry["artifacts"]])
        text = report_path.read_text(encoding="utf-8")
        self.assertIn("TC-2", text)
        self.assertIn("F-1", text)

    def test_auto_build_archive_failure_keeps_phase_in_progress_and_old_report_intact(self):
        pg = self.pg
        minimal_inputs(self.root)
        final = self.root / "final"
        final.mkdir(exist_ok=True)
        old = final / "验收报告.html"
        old_bytes = b"<html><body><h1>OLD_PHASE_ARCHIVE_FAIL</h1></body></html>"
        old.write_bytes(old_bytes)
        (final / "history").write_bytes(b"blocker")
        state_path = self.root / "phase-state.json"
        state = pg.init_state(state_path, "TASK-ARCHIVE-FAIL", "SESS-A",
                              pg.ROUTING["plan"]["model_class"],
                              pg.ROUTING["plan"]["model_hint"])
        for name in pg.PHASES:
            state["phases"][name]["status"] = "done" if name != "adjudicate" else "in_progress"
        state["phases"]["adjudicate"]["session"] = "SESS-A"
        with self.assertRaises(ValueError) as ctx:
            pg.complete(state, "adjudicate", session="SESS-A", workspace=str(self.root))
        self.assertIn("旧报告归档失败", str(ctx.exception))
        self.assertIn("可重试", str(ctx.exception))
        self.assertEqual(state["phases"]["adjudicate"]["status"], "in_progress")
        self.assertNotIn("delivery", state["phases"]["adjudicate"])
        self.assertEqual(old.read_bytes(), old_bytes, "归档失败时旧报告原件必须保持哈希不变")
        standalone = final / "最终交付.html"
        self.assertTrue(standalone.is_file())
        text = standalone.read_text(encoding="utf-8")
        self.assertIn("正式验收报告未签发", text)
        self.assertNotIn("OLD_PHASE_ARCHIVE_FAIL", text)

    def test_auto_build_technical_failure_keeps_phase_in_progress(self):
        pg = self.pg
        minimal_inputs(self.root)
        state_path = self.root / "phase-state.json"
        state = pg.init_state(state_path, "TASK-FAIL", "SESS-A",
                              pg.ROUTING["plan"]["model_class"],
                              pg.ROUTING["plan"]["model_hint"])
        for name in pg.PHASES:
            state["phases"][name]["status"] = "done" if name != "adjudicate" else "in_progress"
        state["phases"]["adjudicate"]["session"] = "SESS-A"
        orig_build = db.build

        def boom(*args, **kwargs):
            raise OSError("磁盘只读（合成故障）")
        db.build = boom
        try:
            with self.assertRaises(ValueError) as ctx:
                pg.complete(state, "adjudicate", session="SESS-A", workspace=str(self.root))
            self.assertIn("可重试", str(ctx.exception))
        finally:
            db.build = orig_build
        self.assertEqual(state["phases"]["adjudicate"]["status"], "in_progress")
        self.assertNotIn("delivery", state["phases"]["adjudicate"])


class Objective01AdjudicationGateTests(unittest.TestCase):
    """LH-OBJECTIVE-01 P0/P1：单一裁决输入校验、分账语义与可重试路径。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import phase_gate as pg
        self.pg = pg

    def _write(self, root, records, name="findings.jsonl"):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
                        encoding="utf-8")
        return path

    def _defect(self, ident="D-1", grade="E1", **extra):
        base = {"id": ident, "classification": "product_defect", "tc_ref": "TC-2",
                "title": "备注保存后丢失", "symptom": "备注保存后丢失", "expected": "备注保留",
                "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
                "evidence_grade": grade, "basis": ["observed_ui"], "page_observed": True,
                "source": "observed", "evidence_refs": ["EV-1"], "status": "open"}
        base.update(extra)
        return base

    def _state(self, root):
        state_path = Path(root) / "phase-state.json"
        state = self.pg.init_state(state_path, "TASK-OBJ01", "SESS-A",
                                   self.pg.ROUTING["plan"]["model_class"],
                                   self.pg.ROUTING["plan"]["model_hint"])
        for name in self.pg.PHASES:
            state["phases"][name]["status"] = "done" if name != "adjudicate" else "in_progress"
        state["phases"]["adjudicate"]["session"] = "SESS-A"
        return state_path, state

    def test_auto_discovered_e2_rejected_then_retry_after_fix_signs(self):
        root = minimal_inputs(self.base / "e2-retry")
        self._write(root, [self._defect(grade="E2")])
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "rejected")
        self.assertIn("defect_grade_too_low", manifest["html_report"]["reason"])
        state_path, state = self._state(root)
        with self.assertRaises(ValueError) as ctx:
            self.pg.complete(state, "adjudicate", session="SESS-A", workspace=str(root))
        self.assertIn("可重试", str(ctx.exception))
        self.assertEqual(state["phases"]["adjudicate"]["status"], "in_progress")
        self.assertNotIn("delivery", state["phases"]["adjudicate"])
        # 修正后原状态可重试签发
        self._write(root, [self._defect(grade="E1")])
        self.pg.complete(state, "adjudicate", session="SESS-A", workspace=str(root))
        self.assertEqual(state["phases"]["adjudicate"]["status"], "done")
        recorded = state["phases"]["adjudicate"]["delivery"]
        self.assertEqual(recorded["state"], "provided", recorded)
        self.assertTrue(recorded["report_html"]["formally_signed"])
        self.assertEqual(state["phases"]["adjudicate"]["findings"]["selection_source"],
                         "auto_discovered")

    def test_unknown_classification_and_missing_input_rejected(self):
        root = minimal_inputs(self.base / "bad-class")
        self._write(root, [{"id": "F-X", "classification": "mystery", "basis": ["observed_ui"],
                            "page_observed": True, "evidence_refs": ["EV-1"]}])
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "rejected")
        self.assertIn("bad_classification", manifest["html_report"]["reason"])
        (root / "findings.jsonl").unlink()
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "rejected")
        self.assertIn("缺少裁决输入", manifest["html_report"]["reason"])
        state_path, state = self._state(root)
        with self.assertRaises(ValueError) as ctx:
            self.pg.complete(state, "adjudicate", session="SESS-A", workspace=str(root))
        self.assertIn("裁决输入不可用", str(ctx.exception))

    def test_explicit_vs_auto_conflict_rejected_matching_explicit_signs(self):
        root = minimal_inputs(self.base / "explicit-conflict")
        other = self._write(root, [self._defect("D-2")], name="alt.jsonl")
        state_path, state = self._state(root)
        with self.assertRaises(ValueError) as ctx:
            self.pg.complete(state, "adjudicate", session="SESS-A",
                             findings=str(other), workspace=str(root))
        self.assertIn("冲突", str(ctx.exception))
        self.assertEqual(state["phases"]["adjudicate"]["status"], "in_progress")
        self.pg.complete(state, "adjudicate", session="SESS-A",
                         findings=str(root / "findings.jsonl"), workspace=str(root))
        self.assertEqual(state["phases"]["adjudicate"]["status"], "done")
        self.assertTrue(state["phases"]["adjudicate"]["delivery"]["report_html"]["formally_signed"])
        self.assertEqual(state["phases"]["adjudicate"]["findings"]["selection_source"],
                         "explicit_matches_auto")

    def test_legacy_manifest_and_not_a_defect_without_suggestion_still_work(self):
        root = minimal_inputs(self.base / "legacy")
        self._write(root, [{
            "id": "F-9", "classification": "not_a_defect", "status": "closed",
            "title": "合成观察", "note": "预期设计，不计缺陷", "basis": ["observed_ui"],
            "page_observed": True, "evidence_refs": ["EV-9"]}])
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "ok", manifest["html_report"])
        self.assertEqual(manifest["adjudication_summary"]["counts"]["confirmed_defects"], 0)
        # 旧 manifest 无新分账字段仍可校验
        p = Path(manifest["manifest_path"])
        payload = json.loads(p.read_text(encoding="utf-8"))
        payload.pop("adjudication_summary", None)
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(db.verify(str(p))["ok"])

    def test_mixed_findings_separate_suggestion_risk_preference_and_escape(self):
        root = minimal_inputs(self.base / "mixed", layout="phase")
        records = [
            self._defect("D-1", evidence_refs=["02-execute/ev-page.txt", "EV-1"]),
            {"id": "E-1", "classification": "environment_failure", "note": "测试机证书过期",
             "basis": ["observed_ui"], "page_observed": True, "evidence_refs": ["EV-2"]},
            {"id": "R-1", "classification": "requirement_issue", "note": "需求未定义空态",
             "basis": ["observed_ui"], "page_observed": True, "evidence_refs": ["EV-3"]},
            {"id": "S-1", "classification": "not_a_defect", "status": "closed",
             "title": "列表图标偏小 <script>alert(1)</script>",
             "location": "列表页工具条", "observation": "按钮 16×16 <b>实测</b>",
             "basis": ["observed_ui"], "page_observed": True, "impact": "手指误触相邻项",
             "suggestion": "命中区放大到 24×24 <img src=x onerror=alert(2)>", "priority": "P2",
             "verification_method": "重跑 ui_measure + ui_metrics 目标尺寸",
             "evidence_refs": ["02-execute/ev-page.txt", "missing/nope.png"]},
            {"id": "K-1", "classification": "not_a_defect", "status": "closed",
             "title": "空态提示不醒目", "location": "空列表", "observation": "提示为浅灰小字",
             "basis": ["observed_ui"], "page_observed": True, "suggestion": "加深对比度",
             "verification_method": "对比度复测", "evidence_refs": ["EV-5"]},
            {"id": "P-1", "classification": "not_a_defect", "status": "closed",
             "title": "希望主题更蓝", "preference_only": True, "suggestion": "改成蓝色",
             "basis": ["observed_ui"], "page_observed": True, "evidence_refs": ["EV-6"]},
            {"id": "L-1", "classification": "not_a_defect", "status": "closed",
             "title": "旧非缺陷", "note": "预期设计，不计缺陷",
             "basis": ["observed_ui"], "page_observed": True, "evidence_refs": ["EV-7"]},
        ]
        self._write(root, records, name="03-adjudicate/findings.jsonl")
        manifest = db.build(str(root), explore_report=True)
        html = manifest["html_report"]
        self.assertEqual(html["state"], "ok", html)
        text = Path(html["path"]).read_text(encoding="utf-8")
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        counts = manifest["adjudication_summary"]["counts"]
        self.assertEqual(counts["confirmed_defects"], 1)
        self.assertEqual(counts["experience_suggestions"], 1)
        self.assertEqual(counts["risks"], 1)
        self.assertEqual(counts["excluded_preferences"], 1)
        self.assertEqual(counts["other_non_defects"], 3)
        for doc in (text, standalone):
            self.assertIn("体验建议 1 条", doc)
            self.assertIn("风险待补证 1 条", doc)
            self.assertIn("列表页工具条", doc)
            self.assertIn("命中区放大到 24×24", doc)
            self.assertIn("重跑 ui_measure + ui_metrics 目标尺寸", doc)
            self.assertNotIn("<script>alert(1)</script>", doc)
            self.assertNotIn("<img src=x onerror=alert(2)>", doc)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", doc)
            self.assertIn("缺影响说明", doc)  # 风险理由显式呈现
            self.assertIn("纯偏好条目 1 条已排除", doc)
        self.assertIn('href="../02-execute/ev-page.txt"', text)
        self.assertIn("<code>missing/nope.png</code>", text)
        self.assertTrue("K-1" in text and "P-1" in text)
        # 门面首屏/明细/manifest 计数一致
        self.assertIn("裁决条目共 7 条，其中确认缺陷 1 条", text)
        self.assertIn("确认产品缺陷 1 条", standalone)
        self.assertTrue(db.verify(manifest["manifest_path"])["ok"],
                        db.verify(manifest["manifest_path"])["gaps"])
        import report_consistency as rc
        consistency = rc.check(str(root), report_html=html["path"],
                               findings_path=str(root / "03-adjudicate" / "findings.jsonl"),
                               standalone_html=manifest["standalone_html"]["path"])
        self.assertTrue(consistency["ok"], consistency["mismatches"])
        # 篡改 manifest 分账计数 → verify 必须检出漂移
        p = Path(manifest["manifest_path"])
        payload = json.loads(p.read_text(encoding="utf-8"))
        payload["adjudication_summary"]["counts"]["confirmed_defects"] = 99
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        verdict = db.verify(str(p))
        self.assertFalse(verdict["ok"])
        self.assertIn("adjudication_summary_drift", [g["code"] for g in verdict["gaps"]])

    def test_suggestion_only_report_has_zero_confirmed_defects_and_no_fake_fields(self):
        root = minimal_inputs(self.base / "suggestion-only")
        self._write(root, [{
            "id": "S-ONLY", "classification": "not_a_defect", "status": "closed",
            "title": "仅体验建议", "location": "工具栏", "observation": "图标 18×18",
            "basis": ["observed_ui"], "page_observed": True, "impact": "易误触",
            "suggestion": "扩大到 24×24", "verification_method": "复测目标尺寸",
            "evidence_refs": ["EV-1"]}])
        manifest = db.build(str(root), explore_report=True)
        self.assertEqual(manifest["html_report"]["state"], "ok", manifest["html_report"])
        text = Path(manifest["html_report"]["path"]).read_text(encoding="utf-8")
        # 缺失的可选字段如实标注未提供，不编造
        self.assertIn("<th>优先级</th>", text)
        self.assertIn("未提供", text)
        counts = manifest["adjudication_summary"]["counts"]
        self.assertEqual(counts["confirmed_defects"], 0)
        self.assertEqual(counts["experience_suggestions"], 1)
        standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("确认产品缺陷 0 条", standalone)
        self.assertIn("体验建议 1 条（不计缺陷）", standalone)
        self.assertTrue(db.verify(manifest["manifest_path"])["ok"])


if __name__ == "__main__":
    unittest.main()