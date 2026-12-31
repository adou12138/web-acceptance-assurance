"""统一交付总装专项测试。

守住五件事：
  1. 单一来源：phase_gate 真正调用 delivery_bundle.verify，不手抄角色表；
  2. 真产物收拢到 final/：CSV 清单 utf-8-sig、manifest 路径真实存在；
  3. 缺口如实披露：必需角色缺失 exit 3 且 manifest 点名，不静默补齐；
  4. HTML 降级不伪造：缺真实台账 CSV/门禁时不生成假 Input，Markdown 仍是入口；
  5. 接线生效：complete --delivery 登记到阶段状态，check_verdict 按缺口压档。

所有测试驱动真实脚本入口（CLI / phase_gate 函数），断言对外可见产物。
"""
import base64
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import delivery_bundle as db  # noqa: E402
import execution_ledger as el  # noqa: E402
import phase_gate as pg  # noqa: E402

DELIVERY = ROOT / "scripts" / "delivery_bundle.py"
GATE = ROOT / "scripts" / "phase_gate.py"


def write_json(path, payload):
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def phase_artifacts(folder):
    """submit execute 必需的三件交接产物（真实存在，不传占位路径）。"""
    root = Path(folder)
    review = write_json(root / "review-result.json", {"task": "T"})
    cases = write_json(root / "cases-ai-theme.json", {"testcases": []})
    plan = write_json(root / "adversarial-plan.json", {"risks": []})
    return [review, cases, plan]


def minimal_workspace(folder, *, with_findings=True, attack_in_run=False, ledger_in_run=False):
    """搭一个覆盖必需交付角色的最小工作区；返回 (root, manifest_path)。"""
    root = Path(folder)
    ledger_dir = root / "runs" / "ROUND-1" if ledger_in_run else root / "ledger-r1"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    write_json(root / "review-result.json", {"task": "T"})
    (root / "cases-ai-theme.json").write_text("{}", encoding="utf-8")
    write_json(root / "adversarial-plan.json", {"surf": []})
    (ledger_dir / "events.jsonl").write_text('{"kind":"FINISH","case_id":"TC-1"}\n',
                                             encoding="utf-8")
    # 与真实 ledger-summary.json 同形状：counts 在顶层，headline 只放派生视图。
    # 夹具若写成 headline.counts，门面读错层级也照样绿——这正是要防的假通过。
    write_json(root / "ledger-summary.json",
               {"verdict_ceiling": "待核实",
                "counts": {"PASS": 1, "BLOCKED": 0, "FAIL": 0, "NOT_RUN": 0, "SKIPPED": 0},
                "headline": {"verdict_ceiling": "待核实",
                             "completion_scope": {"text": "计划 1 项，已执行 1 项"}}})
    coverage = (root / "runs" / "ROUND-1" / "attack-coverage.csv" if attack_in_run
                else root / "attack-coverage.csv")
    coverage.parent.mkdir(parents=True, exist_ok=True)
    coverage.write_text("surf_id,status\nSURF-1,covered\n", encoding="utf-8")
    if attack_in_run:
        (coverage.parent / "collection.jsonl").write_text(
            '{"id":"OBS-1","tc_ref":"TC-1","collection_state":"collected"}\n', encoding="utf-8")
    if with_findings:
        (root / "findings.jsonl").write_text(
            '{"id":"F-1","classification":"not_a_defect","status":"closed",'
            '"title":"合成观察","note":"预期设计，不计缺陷","basis":["observed_ui"],'
            '"page_observed":true,"evidence_refs":["EV-1"]}\n', encoding="utf-8")
        (root / "裁决结果.csv").write_text("id,classification\nF-1,not_a_defect\n", encoding="utf-8")
        (root / "验收报告.md").write_text("# 验收报告\n", encoding="utf-8")
    build = db.build(str(root), renderer=str(ROOT / "scripts" / "render_report_html.py"))
    return root, build["manifest_path"]


class SingleSourceWiring(unittest.TestCase):
    def test_phase_gate_calls_delivery_bundle_verify_not_a_copy(self):
        self.assertIs(pg._DELIVERY.verify, db.verify,
                      "phase_gate 必须调用 delivery_bundle.verify，不能手抄 verify 口径")
        self.assertEqual(pg.DELIVERY_MANIFEST_SCHEMA, db.MANIFEST_SCHEMA)

    def test_delete_role_from_source_changes_verify_result(self):
        """变异防线：从单一来源删掉一个必需角色，verify 必须报缺。"""
        root = Path(tempfile.mkdtemp())
        _, manifest_path = minimal_workspace(root)
        original = db.DELIVERY_ROLES
        try:
            db.DELIVERY_ROLES = tuple(r for r in original if r["role"] != "cases")
            result = db.verify(manifest_path)
            self.assertFalse(result["ok"], "单一来源删角色后 verify 应检出未登记角色")
            self.assertIn("unknown_role", [g["code"] for g in result["gaps"]])
        finally:
            db.DELIVERY_ROLES = original

    def test_cli_has_delivery_parameter(self):
        out = subprocess.run([sys.executable, str(GATE), "complete", "--help"],
                             capture_output=True, text=True)
        self.assertIn("--delivery", out.stdout)


class BundleBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_full_workspace_produces_index_and_manifest(self):
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], db.MANIFEST_SCHEMA)
        self.assertEqual(manifest["missing_required"], [])
        csv_path = Path(manifest["csv_index"])
        self.assertTrue(csv_path.is_file())
        with csv_path.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        roles = {r["角色"] for r in rows}
        self.assertIn("cases", roles)
        self.assertIn("findings", roles)
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_run_directory_artifacts_are_discovered_without_root_copy(self):
        """轮次目录里的攻击覆盖与采集记录应被直接发现，不靠手抄到根目录。"""
        root, manifest_path = minimal_workspace(self.tmp.name, attack_in_run=True)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["missing_required"], [])
        paths = {item["role"]: Path(item.get("path") or "").as_posix()
                 for item in manifest["roles"]}
        self.assertTrue(paths["attack_coverage"].endswith("runs/ROUND-1/attack-coverage.csv"))
        self.assertTrue(paths["collection"].endswith("runs/ROUND-1/collection.jsonl"))
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_clean_run_layout_needs_no_root_copies(self):
        """干净布局：台账、攻击覆盖、采集记录都在轮次目录，根目录无副本也能总装。"""
        root, manifest_path = minimal_workspace(
            self.tmp.name, attack_in_run=True, ledger_in_run=True)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["missing_required"], [])
        paths = {item["role"]: Path(item["path"]).as_posix()
                 for item in manifest["roles"] if item["role"] in
                 {"ledger", "attack_coverage", "collection"}}
        for role in ("ledger", "attack_coverage", "collection"):
            self.assertIn("runs/ROUND-1/", paths[role])
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_run_directory_ledger_is_discovered_without_legacy_copy(self):
        """干净轮次只有 runs/<轮次>/events.jsonl，不能依赖根目录的 ledger-* 副本。"""
        root, manifest_path = minimal_workspace(self.tmp.name, ledger_in_run=True)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["missing_required"], [])
        ledger = [item for item in manifest["roles"] if item["role"] == "ledger"]
        self.assertEqual(len(ledger), 1)
        self.assertTrue(Path(ledger[0]["path"]).as_posix()
                        .endswith("runs/ROUND-1/events.jsonl"))
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_root_only_roles_do_not_pick_stale_run_copies(self):
        """裁决/计划类产物只认工作区根，轮次目录里的旧副本不得混入交付清单。"""
        root, _ = minimal_workspace(self.tmp.name)
        run_dir = root / "runs" / "ROUND-0"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "findings.jsonl").write_text(
            '{"id":"STALE","classification":"product_defect"}\n', encoding="utf-8")
        entries = [e for e in db.discover(str(root)) if e["role"] == "findings"]
        self.assertEqual(len(entries), 1)
        self.assertTrue(Path(entries[0]["path"]).as_posix().endswith("findings.jsonl"))
        self.assertNotIn("runs/ROUND-0", Path(entries[0]["path"]).as_posix())

    def test_legacy_collection_name_is_fallback_only(self):
        """旧工作区只有 collection-records.jsonl 时仍可发现，不能因改名丢件。"""
        root, _ = minimal_workspace(self.tmp.name)
        run_dir = root / "runs" / "ROUND-1"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "collection-records.jsonl").write_text(
            '{"id":"OBS-legacy","tc_ref":"TC-1","collection_state":"collected"}\n',
            encoding="utf-8")
        entries = [e for e in db.discover(str(root)) if e["role"] == "collection"]
        self.assertTrue(entries)
        self.assertTrue(Path(entries[0]["path"]).as_posix()
                        .endswith("runs/ROUND-1/collection-records.jsonl"))

    def test_missing_required_role_disclosed_not_silently_filled(self):
        root = Path(self.tmp.name)
        (root / "ledger-r1").mkdir(parents=True, exist_ok=True)
        write_json(root / "review-result.json", {"task": "T"})
        (root / "cases-ai-theme.json").write_text("{}", encoding="utf-8")
        write_json(root / "adversarial-plan.json", {})
        (root / "ledger-r1" / "events.jsonl").write_text("{}\n", encoding="utf-8")
        write_json(root / "ledger-summary.json", {})
        build = db.build(str(root))
        self.assertIn("findings", build["missing_required"])
        result = db.verify(build["manifest_path"])
        self.assertFalse(result["ok"])
        self.assertIn("required_missing", [g["code"] for g in result["gaps"]])

    def test_html_skipped_when_no_real_dataset(self):
        """显式要完整报告但缺真实输入时如实跳过，不伪造 dataset。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        build = db.build(str(root), explore_report=True)
        self.assertEqual(build["html_report"]["state"], "skipped")
        self.assertIn("台账 CSV", build["html_report"]["reason"])
        result = db.verify(build["manifest_path"])
        self.assertTrue(result["ok"], "HTML 如实降级不应压交付完整性")
        self.assertIn("html_degraded", [n["code"] for n in result.get("notices", [])])

    def test_explore_report_not_generated_by_default(self):
        """默认只产一个交付入口：不给 --explore-report 就不生成完整报告，也不记降级。"""
        root = Path(self.tmp.name)
        _, manifest_path = minimal_workspace(root)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["html_report"]["state"], "not_requested")
        self.assertFalse((root / "final" / "验收报告.html").exists())
        result = db.verify(manifest_path)
        self.assertTrue(result["ok"])
        self.assertNotIn("html_degraded", [n["code"] for n in result.get("notices", [])])

    def test_default_build_keeps_three_deliverables(self):
        """交付数量是硬约束：final/ 只留 HTML + CSV + manifest 三个文件。"""
        root = Path(self.tmp.name)
        _, manifest_path = minimal_workspace(root)
        names = sorted(p.name for p in (root / "final").iterdir() if p.is_file())
        self.assertEqual(names, ["delivery-manifest.json", "交付清单.csv", "最终交付.html"])
        self.assertTrue(Path(manifest_path).is_file())

    def test_marked_but_gone_file_is_detected(self):
        root, manifest_path = minimal_workspace(self.tmp.name)
        (root / "验收报告.md").unlink()
        result = db.verify(manifest_path)
        self.assertFalse(result["ok"])
        self.assertIn("path_gone", [g["code"] for g in result["gaps"]])

    def test_real_html_rendered_when_dataset_supplied(self):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        cols = ["view", "id", "action", "risk", "status"]
        ledger = root / "执行结果台账.csv"
        with ledger.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            w.writerow({"view": "功能", "id": "TC-1", "action": "登录", "risk": "high",
                        "status": "PASS"})
        gate = write_json(root / "exploration-gate.json", {"gate": {"missing_views": []}})
        build = db.build(str(root), dataset=[f"功能::{ledger}::{gate}"], explore_report=True)
        self.assertEqual(build["html_report"]["state"], "ok",
                         f"真实 dataset 应生成 HTML，实际：{build['html_report']}")
        self.assertTrue(Path(build["html_report"]["path"]).is_file())

    def test_s10_no_csv_is_explicit_not_applicable(self):
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["s10_binding"]["state"], "not_applicable")
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_s10_existing_csv_with_missing_finish_blocks_verify(self):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        (root / "执行结果台账.csv").write_text(
            "用例ID,状态\nTC-1,PASS\nTC-2,FAIL\n", encoding="utf-8-sig")
        manifest = db.build(str(root))
        self.assertEqual(manifest["s10_binding"]["state"], "incomplete")
        result = db.verify(manifest["manifest_path"])
        self.assertFalse(result["ok"])
        self.assertIn("s10_case_finish_missing", [gap["code"] for gap in result["gaps"]])

    def test_s10_not_run_row_is_not_forced_to_have_finish(self):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        (root / "执行结果台账.csv").write_text(
            "用例ID,状态\nTC-1,PASS\nTC-2,NOT_RUN\n", encoding="utf-8-sig")
        manifest = db.build(str(root))
        self.assertEqual(manifest["s10_binding"]["state"], "legacy_id_only")
        self.assertIn("TC-2", manifest["s10_binding"]["result"]["not_run_ids"])

    def test_s10_missing_events_file_is_unbound_not_silently_verified(self):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        (root / "执行结果台账.csv").write_text(
            "用例ID,状态\nTC-1,PASS\n", encoding="utf-8-sig")
        events = root / "ledger-r1" / "events.jsonl"
        if events.exists():
            events.unlink()
        manifest = db.build(str(root))
        self.assertEqual(manifest["s10_binding"]["state"], "unbound")
        result = db.verify(manifest["manifest_path"])
        self.assertIn("s10_ledger_unbound", [gap["code"] for gap in result["gaps"]])

    def test_s10_tampered_event_chain_is_delivery_gap(self):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        event_path = root / "ledger-r1" / "events.jsonl"
        content = {"kind": "FINISH", "attempt_id": "a1", "case_id": "TC-1",
                   "status": "PASS", "seq": 1, "previous": None}
        event = dict(content, digest=el.fingerprint(content))
        event["case_id"] = "TC-9"
        event_path.write_text(json.dumps(event), encoding="utf-8")
        (root / "执行结果台账.csv").write_text(
            "用例ID,状态\nTC-1,PASS\n", encoding="utf-8-sig")
        manifest = db.build(str(root))
        self.assertEqual(manifest["s10_binding"]["state"], "invalid")
        result = db.verify(manifest["manifest_path"])
        self.assertIn("s10_ledger_invalid", [gap["code"] for gap in result["gaps"]])

    def test_csv_added_after_packaging_cannot_bypass_s10(self):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        manifest = db.build(str(root))
        (root / "执行结果台账.csv").write_text(
            "用例ID,状态\nTC-NOT-FINISHED,PASS\n", encoding="utf-8-sig")
        result = db.verify(manifest["manifest_path"])
        codes = [gap["code"] for gap in result["gaps"]]
        self.assertIn("ledger_csv_unregistered", codes)
        self.assertIn("s10_case_finish_missing", codes)

    def test_s10_status_mismatch_blocks_delivery(self):
        """合法链但交付状态与 FINISH 状态不一致：不能只凭 case_id 出现判绑定成功。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        content = {"kind": "FINISH", "attempt_id": "a1", "case_id": "TC-1",
                   "status": "BLOCKED", "seq": 1, "previous": None}
        event = dict(content, digest=el.fingerprint(content))
        (root / "ledger-r1" / "events.jsonl").write_text(
            json.dumps(event), encoding="utf-8")
        (root / "执行结果台账.csv").write_text(
            "用例ID,状态\nTC-1,PASS\n", encoding="utf-8-sig")
        manifest = db.build(str(root))
        self.assertEqual(manifest["s10_binding"]["state"], "incomplete")
        result = db.verify(manifest["manifest_path"])
        self.assertIn("s10_status_mismatch",
                      [gap["code"] for gap in result["gaps"]])

    def test_dataset_csv_is_bound_to_s10_even_outside_glob(self):
        """--dataset 指向的结果表不在固定 glob 内，也必须过 S10 并登记摘要。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        data = root / "外部数据集.csv"
        data.write_text("用例ID,状态\nTC-NOT-FINISHED,PASS\n", encoding="utf-8-sig")
        gate = write_json(root / "exploration-gate.json", {"gate": {"missing_views": []}})
        build = db.build(str(root), dataset=[f"探索::{data}::{gate}"])
        self.assertEqual(build["s10_binding"]["state"], "incomplete")
        self.assertEqual(len(build["dataset_bindings"]), 1)
        rec = build["dataset_bindings"][0]
        self.assertEqual(rec["path"], str(data.resolve()))
        self.assertTrue(rec["sha256"])
        result = db.verify(build["manifest_path"])
        self.assertIn("s10_case_finish_missing", [gap["code"] for gap in result["gaps"]])

    def test_dataset_csv_replacement_after_packaging_is_detected(self):
        """dataset CSV 打包后被换内容：摘要不符要报，且 S10 按新内容重算。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        data = root / "外部数据集.csv"
        data.write_text("用例ID,状态\nTC-1,PASS\n", encoding="utf-8-sig")
        gate = write_json(root / "exploration-gate.json", {"gate": {"missing_views": []}})
        build = db.build(str(root), dataset=[f"探索::{data}::{gate}"])
        data.write_text("用例ID,状态\nTC-1,PASS\nTC-2,FAIL\n", encoding="utf-8-sig")
        result = db.verify(build["manifest_path"])
        codes = [gap["code"] for gap in result["gaps"]]
        self.assertIn("dataset_modified", codes)
        self.assertIn("s10_case_finish_missing", codes)

    def test_standalone_html_always_generated_without_dataset(self):
        """缺 dataset 时完整报告不生成，但自包含门面必须照常生成。"""
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["html_report"]["state"], "not_requested")
        self.assertEqual(manifest["standalone_html"]["state"], "ok")
        path = Path(manifest["standalone_html"]["path"])
        self.assertTrue(path.is_file())
        text = path.read_text(encoding="utf-8")
        self.assertIn("缺陷与线索", text)
        self.assertIn("F-1", text)
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_standalone_html_reads_counts_from_top_level(self):
        """真实产物把 counts 放顶层；读错层级会让统计数字整块消失。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        text = (root / "final" / "最终交付.html").read_text(encoding="utf-8")
        self.assertIn("1 条用例", text)
        self.assertIn("通过 1", text)
        self.assertIn("阻塞 0", text)

    def test_standalone_html_embeds_counts_and_escapes(self):
        """门面内嵌统计与裁决，且对注入内容做 HTML 转义。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        write_json(root / "ledger-summary.json",
                   {"verdict_ceiling": "待核实", "counts": {"PASS": 2},
                    "headline": {"counts": {"PASS": 99}}})
        (root / "findings.jsonl").write_text(
            json.dumps({"id": "F-1", "classification": "not_a_defect", "status": "closed",
                        "title": "<script>x</script>"}, ensure_ascii=False) + "\n", encoding="utf-8")
        build = db.build(str(root))
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("待核实", text)
        self.assertIn("通过 2", text)
        self.assertNotIn("通过 99", text, "两处都有 counts 时以顶层为准")
        self.assertNotIn("<script>x</script>", text, "门面必须 HTML 转义，不执行注入")
        self.assertIn("&lt;script&gt;", text)

    def test_standalone_html_lists_passed_cases_from_outcomes(self):
        """通过用例编号来自 outcomes（真实产物形状），折叠呈现；outcomes 缺失则整段不出现。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        write_json(root / "ledger-summary.json",
                   {"counts": {"PASS": 2},
                    "outcomes": {"TC-B-001": {"status": "PASS"}, "TC-A-002": {"status": "PASS"},
                                 "TC-B-003": {"status": "BLOCKED"}}})
        build = db.build(str(root))
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("已验证通过的用例", text)
        self.assertIn("实测通过 2 条", text)
        self.assertIn("TC-A-002、TC-B-001", text, "通过编号应排序后展示")
        self.assertNotIn("TC-B-003", text, "非通过用例不得混入通过清单")

        root2 = Path(self.tmp.name) / "no-outcomes"
        minimal_workspace(root2)
        text2 = (root2 / "final" / "最终交付.html").read_text(encoding="utf-8")
        self.assertNotIn("已验证通过的用例", text2, "无 outcomes 数据时不渲染空段")

        root3 = Path(self.tmp.name) / "zero-pass"
        minimal_workspace(root3)
        write_json(root3 / "ledger-summary.json", {"counts": {"PASS": 0},
                                                   "outcomes": {"TC-1": {"status": "FAIL"}}})
        build3 = db.build(str(root3))
        text3 = Path(build3["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("本轮无实测通过的用例", text3)

    def test_dataset_alone_implies_explore_report(self):
        """只传 dataset 不传 explore_report 时不得静默丢掉 dataset（参数要有落点）。"""
        root = Path(self.tmp.name)
        minimal_workspace(root)
        cols = ["view", "id", "action", "risk", "status"]
        ledger = root / "执行结果台账.csv"
        with ledger.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            w.writerow({"view": "功能", "id": "TC-1", "action": "登录", "risk": "high",
                        "status": "PASS"})
        gate = write_json(root / "exploration-gate.json", {"gate": {"missing_views": []}})
        build = db.build(str(root), dataset=[f"功能::{ledger}::{gate}"])
        self.assertEqual(build["html_report"]["state"], "ok",
                         f"传 dataset 即应产完整报告，实际：{build['html_report']}")

class LedgerSummaryRoundBinding(unittest.TestCase):
    """根 summary 必须绑定唯一轮次；多轮不得把 A 统计配 B FINISH。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8"))
        self.context = {"target_url": "https://example.invalid/test", "environment": "test",
                        "application_version": "build-1", "feature_flags": {},
                        "role_scope": ["editor"], "dependency_mode": "sandbox"}
        for name in ("review-result.json", "adversarial-plan.json", "findings.jsonl",
                     "裁决结果.csv", "验收报告.md", "attack-coverage.csv"):
            path = self.root / name
            if path.suffix == ".json":
                write_json(path, {})
            elif path.name == "findings.jsonl":
                path.write_text('{"id":"F-1","classification":"product_defect"}\n', encoding="utf-8")
            elif path.name == "裁决结果.csv":
                path.write_text("id,classification\nF-1,product_defect\n", encoding="utf-8")
            elif path.name == "验收报告.md":
                path.write_text("# 验收报告\n", encoding="utf-8")
            else:
                path.write_text("surf_id,status\nSURF-1,covered\n", encoding="utf-8")
        (self.root / "cases-ai-theme.json").write_text("{}", encoding="utf-8")

    def make_round(self, round_id, status):
        run = self.root / "runs" / round_id
        run.parent.mkdir(parents=True, exist_ok=True)
        el.initialize(run, self.design, self.context, round_id, [])
        attempt = "ATT-" + round_id
        el.begin(run, self.design, self.context, attempt, "TC-NAME-001", "fixture")
        evidence = self.root / f"{round_id}.txt"
        evidence.write_text(round_id, encoding="utf-8")
        assertions = [{"check": "项目重新打开后的名称", "actual": "新名称",
                       "matched": True, "evidence_verified": True}] if status == "PASS" else []
        el.finish(run, self.design, self.context, attempt, status, "fixture",
                  [str(evidence)] if status == "PASS" else [], assertions,
                  "none" if status == "PASS" else "environment", [], "fixture")
        summary = el.summarize(run, self.design, self.context)
        write_json(self.root / "ledger-summary.json", summary)
        return run, summary

    def test_matching_round_and_baseline_build_and_verify(self):
        self.make_round("ROUND-A", "PASS")
        manifest = db.build(str(self.root))
        self.assertEqual(manifest["missing_required"], [])
        self.assertTrue(db.verify(manifest["manifest_path"])["ok"])

    def test_summary_round_mismatch_is_gap_at_build_and_verify(self):
        _, summary = self.make_round("ROUND-A", "PASS")
        second = self.root / "runs" / "ROUND-B"
        second.mkdir(parents=True)
        (second / "events.jsonl").write_text(
            json.dumps({"kind": "FINISH", "round_id": "ROUND-B", "case_id": "TC-1"}) + "\n",
            encoding="utf-8")
        summary["round_id"] = "ROUND-B"
        write_json(self.root / "ledger-summary.json", summary)
        manifest = db.build(str(self.root))
        self.assertIn("summary_round_mismatch",
                      [g["code"] for g in manifest["ledger_binding"]["gaps"]])
        result = db.verify(manifest["manifest_path"])
        self.assertFalse(result["ok"])
        self.assertTrue(any(g["code"] == "summary_round_mismatch" for g in result["gaps"]))

    def test_design_hash_and_context_mismatch_are_checked(self):
        _, summary = self.make_round("ROUND-A", "PASS")
        mutations = (
            (("baseline", "round_id"), "ROUND-B", "summary_round_mismatch"),
            (("baseline", "design_hash"), "forged-design", "summary_design_hash_mismatch"),
            (("baseline", "context_hash"), "forged-context", "summary_context_mismatch"),
            (("current_context", "application_version"), "build-2", "summary_context_mismatch"),
        )
        for path, value, code in mutations:
            payload = json.loads(json.dumps(summary))
            target = payload
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            write_json(self.root / "ledger-summary.json", payload)
            result = db.verify(db.build(str(self.root))["manifest_path"])
            self.assertIn(code, [g["code"] for g in result["gaps"]], path)

    def test_multiple_rounds_without_summary_round_are_unbound(self):
        self.make_round("ROUND-A", "PASS")
        second = self.root / "runs" / "ROUND-B"
        second.mkdir(parents=True)
        (second / "events.jsonl").write_text(
            json.dumps({"kind": "FINISH", "round_id": "ROUND-B", "case_id": "TC-1"}) + "\n",
            encoding="utf-8")
        summary = json.loads((self.root / "ledger-summary.json").read_text(encoding="utf-8"))
        summary.pop("round_id")
        summary["baseline"].pop("round_id")
        write_json(self.root / "ledger-summary.json", summary)
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertIn("summary_round_ambiguous", [g["code"] for g in result["gaps"]])

    def test_multiple_rounds_with_selector_but_no_summary_round_still_unbound(self):
        self.make_round("ROUND-A", "PASS")
        self.make_round("ROUND-B", "BLOCKED")
        summary = json.loads((self.root / "ledger-summary.json").read_text(encoding="utf-8"))
        summary.pop("round_id")
        summary["baseline"].pop("round_id")
        write_json(self.root / "ledger-summary.json", summary)
        manifest = db.build(str(self.root), round_selector="ROUND-A")
        self.assertIn("summary_round_missing",
                      [g["code"] for g in manifest["ledger_binding"]["gaps"]])
        self.assertFalse(db.verify(manifest["manifest_path"])["ok"])

    def test_events_containing_multiple_round_ids_are_rejected(self):
        run, _ = self.make_round("ROUND-A", "PASS")
        with (run / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": "FINISH", "round_id": "ROUND-B"}) + "\n")
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertIn("summary_round_mismatch", [g["code"] for g in result["gaps"]])

    def test_legacy_summary_does_not_hide_baseline_event_round_conflict(self):
        run, summary = self.make_round("ROUND-A", "PASS")
        summary.pop("round_id")
        summary["baseline"].pop("round_id")
        write_json(self.root / "ledger-summary.json", summary)
        with (run / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": "FINISH", "round_id": "ROUND-B"}) + "\n")
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertIn("summary_round_mismatch", [g["code"] for g in result["gaps"]])

    def test_malformed_root_summary_is_not_treated_as_legacy_empty_summary(self):
        self.make_round("ROUND-A", "PASS")
        (self.root / "ledger-summary.json").write_text("{broken", encoding="utf-8")
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertIn("summary_unreadable", [g["code"] for g in result["gaps"]])

    def test_multi_round_summary_without_baseline_cannot_claim_binding(self):
        _, summary_a = self.make_round("ROUND-A", "PASS")
        self.make_round("ROUND-B", "BLOCKED")
        summary_a.pop("baseline")
        write_json(self.root / "ledger-summary.json", summary_a)
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertIn("summary_baseline_missing", [g["code"] for g in result["gaps"]])

    def test_duplicate_directories_with_same_round_are_ambiguous(self):
        run, summary = self.make_round("ROUND-A", "PASS")
        duplicate = self.root / "runs" / "ROUND-COPY"
        duplicate.mkdir(parents=True)
        (duplicate / "events.jsonl").write_text((run / "events.jsonl").read_text(encoding="utf-8"),
                                                encoding="utf-8")
        (duplicate / "baseline.json").write_text((run / "baseline.json").read_text(encoding="utf-8"),
                                                 encoding="utf-8")
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertIn("summary_round_ambiguous", [g["code"] for g in result["gaps"]])
        manifest = json.loads(Path(db.build(str(self.root))["manifest_path"]).read_text(encoding="utf-8"))
        self.assertNotEqual(len(manifest["ledger_binding"]["ledger_paths"]), 2)

    def test_declared_round_cannot_use_ledger_without_round_identity(self):
        self.make_round("ROUND-A", "PASS")
        run = self.root / "runs" / "ROUND-A"
        baseline = json.loads((run / "baseline.json").read_text(encoding="utf-8"))
        baseline.pop("round_id")
        write_json(run / "baseline.json", baseline)
        events = [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        for event in events:
            event.pop("round_id", None)
        (run / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n",
                                          encoding="utf-8")
        result = db.verify(db.build(str(self.root))["manifest_path"])
        self.assertFalse(result["ok"])
        self.assertTrue(any(g["code"] in {"summary_round_mismatch", "round_identity_missing"}
                            for g in result["gaps"]))

    def test_summary_named_round_selects_only_that_round(self):
        _, summary_a = self.make_round("ROUND-A", "PASS")
        self.make_round("ROUND-B", "BLOCKED")
        # make_round 会把 B 的 summary 写到根；恢复为 A 的摘要并明确指定 A。
        write_json(self.root / "ledger-summary.json", summary_a)
        manifest = db.build(str(self.root))
        ledgers = [e for e in manifest["roles"] if e["role"] == "ledger"]
        self.assertEqual(len(ledgers), 1)
        self.assertTrue(Path(ledgers[0]["path"]).as_posix().endswith("runs/ROUND-A/events.jsonl"))
        self.assertEqual(manifest["ledger_binding"]["round_id"], "ROUND-A")
        self.assertTrue(db.verify(manifest["manifest_path"])["ok"])

    def test_cli_round_selects_only_named_round(self):
        _, summary_a = self.make_round("ROUND-A", "PASS")
        self.make_round("ROUND-B", "BLOCKED")
        write_json(self.root / "ledger-summary.json", summary_a)
        proc = subprocess.run([sys.executable, str(DELIVERY), "--workspace", str(self.root),
                               "--round", "ROUND-A"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["ledger_binding"]["round_id"], "ROUND-A")
        self.assertEqual(len(result["ledger_binding"]["ledger_paths"]), 1)
        self.assertTrue(Path(result["ledger_binding"]["ledger_paths"][0]).as_posix()
                        .endswith("runs/ROUND-A/events.jsonl"))

    def test_tampering_summary_after_build_is_detected(self):
        self.make_round("ROUND-A", "PASS")
        manifest_path = db.build(str(self.root))["manifest_path"]
        summary_path = self.root / "ledger-summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["round_id"] = "ROUND-B"
        write_json(summary_path, summary)
        result = db.verify(manifest_path)
        self.assertFalse(result["ok"])
        self.assertIn("summary_round_mismatch", [g["code"] for g in result["gaps"]])

    def test_legacy_single_round_summary_without_binding_still_works(self):
        minimal_workspace(self.root / "legacy")
        # minimal_workspace 自身即旧字段夹具；上面的调用已完成 build+verify。
        self.assertTrue((self.root / "legacy" / "final" / "delivery-manifest.json").is_file())


class FindingCardNarrative(unittest.TestCase):
    """缺陷卡片的现象/实际合并：只合渲染层，findings 数据契约不动。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _build(self, symptom, actual):
        root = Path(self.tmp.name)
        minimal_workspace(root)
        finding = {"id": "F-1", "classification": "product_defect", "status": "open",
                   "title": "示例"}
        if symptom is not None:
            finding["symptom"] = symptom
        if actual is not None:
            finding["actual"] = actual
        (root / "findings.jsonl").write_text(
            json.dumps(finding, ensure_ascii=False) + "\n", encoding="utf-8")
        build = db.build(str(root))
        return Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")

    def test_symptom_and_actual_merge_into_one_paragraph(self):
        text = self._build("下拉仍为白底，与深色背景反差强烈。",
                           "下拉白底可观察到，控件仍存在，无失效证据。")
        self.assertIn("<b>现象与实际：</b>", text)
        self.assertIn("反差强烈。下拉白底可观察到", text, "前段有句末标点时直接接后段")
        self.assertNotIn("<b>现象：</b>", text, "合并后不得再出独立现象段")
        self.assertNotIn("<b>实际：</b>", text)

    def test_terminal_punctuation_joins_without_extra_period(self):
        text = self._build("保存后样式丢失。", "样式文件未生效。")
        self.assertIn("保存后样式丢失。样式文件未生效", text)
        self.assertNotIn("。。", text)

    def test_single_field_keeps_own_label(self):
        self.assertIn("<b>现象：</b>只有现象", self._build("只有现象", None))
        self.assertIn("<b>实际：</b>只有实际", self._build(None, "只有实际"))

    def test_expected_stays_separate(self):
        text = self._build("现象文本", "实际文本")
        self.assertNotIn("预期", text, "夹具没写 expected 时不得渲染预期段")
        root = Path(self.tmp.name)
        finding = json.loads((root / "findings.jsonl").read_text(encoding="utf-8"))
        finding["expected"] = "应保留交互"
        (root / "findings.jsonl").write_text(
            json.dumps(finding, ensure_ascii=False) + "\n", encoding="utf-8")
        build = db.build(str(root))
        text2 = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("<b>预期：</b>应保留交互", text2, "预期是判断基线，保持独立段")

    def test_standalone_gone_is_detected_by_verify(self):
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        Path(manifest["standalone_html"]["path"]).unlink()
        result = db.verify(manifest_path)
        self.assertFalse(result["ok"])
        self.assertIn("standalone_gone", [g["code"] for g in result["gaps"]])


PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def defect_workspace(folder, screenshots):
    """产品缺陷条目夹具：只控 findings，其余走最小工作区。"""
    root = Path(folder)
    minimal_workspace(root)
    (root / "findings.jsonl").write_text(
        json.dumps({"id": "F-9", "classification": "product_defect", "status": "open",
                    "title": "保存后样式丢失", "evidence_grade": "E1",
                    "screenshots": screenshots}, ensure_ascii=False) + "\n", encoding="utf-8")
    return db.build(str(root))


class ScreenshotDelivery(unittest.TestCase):
    """缺陷截图：能内嵌就内嵌；拿不到只提示，不把交付完整性判死。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_screenshot_is_embedded_as_data_uri(self):
        root = Path(self.tmp.name)
        shots = root / "evidence" / "shots"
        shots.mkdir(parents=True)
        (shots / "F-9-1.png").write_bytes(PNG_1PX)
        build = defect_workspace(root, ["evidence/shots/F-9-1.png"])
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("data:image/png;base64,", text)
        self.assertEqual(build["standalone_html"]["screenshots"]["embedded"], 1)
        self.assertEqual(build["standalone_html"]["screenshots"]["defects_without_screenshot"], [])
        self.assertTrue(db.verify(build["manifest_path"])["ok"])

    def test_defect_without_screenshot_is_notice_not_gap(self):
        root = Path(self.tmp.name)
        build = defect_workspace(root, [])
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("未附截图", text)
        result = db.verify(build["manifest_path"])
        self.assertTrue(result["ok"], "缺截图不压交付完整性，只提示")
        self.assertIn("defect_screenshot_missing", [n["code"] for n in result["notices"]])

    def test_declared_but_missing_file_is_reported(self):
        root = Path(self.tmp.name)
        build = defect_workspace(root, ["evidence/shots/not-there.png"])
        result = db.verify(build["manifest_path"])
        self.assertTrue(result["ok"])
        self.assertIn("screenshot_unavailable", [n["code"] for n in result["notices"]])
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("文件不存在", text)

    def test_path_outside_workspace_is_refused(self):
        root = Path(self.tmp.name)
        build = defect_workspace(root, ["../../etc/hosts"])
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("不在工作区内", text)
        self.assertEqual(build["standalone_html"]["screenshots"]["embedded"], 0)


class PhaseGateWiring(unittest.TestCase):
    def test_complete_records_delivery_and_check_verdict_downgrades(self):
        """端到端：真实 new_state → start/complete → check-verdict 因缺交付压档。"""
        with tempfile.TemporaryDirectory() as tmp:
            state = pg.init_state(str(Path(tmp) / "state.json"), "T", "SESS-1",
                                  mode="autonomous")
            handoff = phase_artifacts(tmp)
            pg.start(state, "plan", "SESS-1")
            pg.complete(state, "plan", session="SESS-1")
            pg.submit(state, "execute", session="SESS-1", artifacts=handoff)
            pg.start(state, "execute", "SESS-1")
            pg.complete(state, "execute", session="SESS-1")
            pg.submit(state, "adjudicate", session="SESS-1")
            pg.start(state, "adjudicate", "SESS-1")
            # adjudicate 不提供 delivery → 应留下 not_provided
            pg.complete(state, "adjudicate", session="SESS-1")
            self.assertEqual(state["phases"]["adjudicate"]["delivery"]["state"], "not_provided")
            verdict = pg.check_verdict(state)
        codes = [x.get("code") for x in verdict["limitations"]]
        self.assertIn("delivery_not_provided", codes)
        self.assertIn("待核实", str(verdict["phase_ceiling"]))

    def test_complete_with_real_manifest_records_provided(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, manifest_path = minimal_workspace(tmp)
            state = pg.init_state(str(Path(tmp) / "state.json"), "T", "SESS-1",
                                  mode="autonomous")
            handoff = phase_artifacts(tmp)
            pg.start(state, "plan", "SESS-1")
            pg.complete(state, "plan", session="SESS-1")
            pg.submit(state, "execute", session="SESS-1", artifacts=handoff)
            pg.start(state, "execute", "SESS-1")
            pg.complete(state, "execute", session="SESS-1")
            pg.submit(state, "adjudicate", session="SESS-1")
            pg.start(state, "adjudicate", "SESS-1")
            pg.complete(state, "adjudicate", session="SESS-1", delivery=manifest_path)
            self.assertEqual(state["phases"]["adjudicate"]["delivery"]["state"], "provided")
            verdict = pg.check_verdict(state)
            codes = [x.get("code") for x in verdict["limitations"]]
            self.assertNotIn("delivery_not_provided", codes)
            self.assertNotIn("delivery_incomplete", codes)

    def test_reason_policy_has_delivery_codes(self):
        self.assertEqual(pg.REASON_POLICY["delivery_not_provided"]["mode"], "downgrade")
        self.assertEqual(pg.REASON_POLICY["delivery_incomplete"]["mode"], "downgrade")

    def test_revise_adjudicate_can_supply_missing_delivery_with_note(self):
        """漏交交付清单可补正——complete 只能调一次，没有补正入口承诺就落空。"""
        with tempfile.TemporaryDirectory() as tmp:
            root, manifest_path = minimal_workspace(tmp)
            state = pg.init_state(str(Path(tmp) / "state.json"), "T", "SESS-1",
                                  mode="autonomous")
            handoff = phase_artifacts(tmp)
            pg.start(state, "plan", "SESS-1")
            pg.complete(state, "plan", session="SESS-1")
            pg.submit(state, "execute", session="SESS-1", artifacts=handoff)
            pg.start(state, "execute", "SESS-1")
            pg.complete(state, "execute", session="SESS-1")
            pg.submit(state, "adjudicate", session="SESS-1")
            pg.start(state, "adjudicate", "SESS-1")
            pg.complete(state, "adjudicate", session="SESS-1")
            self.assertEqual(state["phases"]["adjudicate"]["delivery"]["state"],
                             "not_provided")
            with self.assertRaises(ValueError) as ctx:
                pg.revise(state, "adjudicate", delivery=manifest_path, session="SESS-1")
            self.assertIn("--note", str(ctx.exception))
            pg.revise(state, "adjudicate", delivery=manifest_path, session="SESS-1",
                      note="补交统一交付清单")
            self.assertEqual(state["phases"]["adjudicate"]["delivery"]["state"], "provided")
            codes = [x.get("code") for x in pg.check_verdict(state)["limitations"]]
            self.assertNotIn("delivery_not_provided", codes)

    def test_revise_adjudicate_rejects_execute_fields(self):
        state = pg.new_state("T", "SESS-1", mode="autonomous")
        with self.assertRaises(ValueError) as ctx:
            pg.revise(state, "adjudicate", collection="x.json", session="SESS-1")
        self.assertIn("execute", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
