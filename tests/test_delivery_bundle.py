"""统一交付总装专项测试。

守住五件事：
  1. 单一来源：phase_gate 真正调用 delivery_bundle.verify，不手抄角色表；
  2. 真产物收拢到 final/：CSV 清单 utf-8-sig、manifest 路径真实存在；
  3. 缺口如实披露：必需角色缺失 exit 3 且 manifest 点名，不静默补齐；
  4. HTML 降级不伪造：缺真实台账 CSV/门禁时不生成假 Input，Markdown 仍是入口；
  5. 接线生效：complete --delivery 登记到阶段状态，check_verdict 按缺口压档。

所有测试驱动真实脚本入口（CLI / phase_gate 函数），断言对外可见产物。
"""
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


def minimal_workspace(folder, *, with_findings=True):
    """搭一个覆盖必需交付角色的最小工作区；返回 (root, manifest_path)。"""
    root = Path(folder)
    (root / "ledger-r1").mkdir(parents=True, exist_ok=True)
    write_json(root / "review-result.json", {"task": "T"})
    (root / "cases-ai-theme.json").write_text("{}", encoding="utf-8")
    write_json(root / "adversarial-plan.json", {"surf": []})
    (root / "ledger-r1" / "events.jsonl").write_text('{"kind":"FINISH","case_id":"TC-1"}\n',
                                                     encoding="utf-8")
    write_json(root / "ledger-summary.json", {"headline": {"counts": {"PASS": 1}}})
    (root / "attack-coverage.csv").write_text("surf_id,status\nSURF-1,covered\n", encoding="utf-8")
    if with_findings:
        (root / "findings.jsonl").write_text('{"id":"F-1","classification":"environment"}\n',
                                             encoding="utf-8")
        (root / "裁决结果.csv").write_text("id,classification\nF-1,environment\n", encoding="utf-8")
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
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["html_report"]["state"], "skipped")
        self.assertIn("台账 CSV", manifest["html_report"]["reason"])
        result = db.verify(manifest_path)
        self.assertTrue(result["ok"], "HTML 如实降级不应压交付完整性")
        self.assertIn("html_degraded", [n["code"] for n in result.get("notices", [])])

    def test_marked_but_gone_file_is_detected(self):
        root, manifest_path = minimal_workspace(self.tmp.name)
        (root / "验收报告.md").unlink()
        result = db.verify(manifest_path)
        self.assertFalse(result["ok"])
        self.assertIn("path_gone", [g["code"] for g in result["gaps"]])

    def test_real_html_rendered_when_dataset_supplied(self):
        root = Path(self.tmp.name)
        _, manifest_path = minimal_workspace(root)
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
                         f"真实 dataset 应生成 HTML，实际：{build['html_report']}")
        self.assertTrue(Path(build["html_report"]["path"]).is_file())

    def test_standalone_html_always_generated_without_dataset(self):
        """缺 dataset 时完整报告跳过，但自包含门面必须照常生成。"""
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["html_report"]["state"], "skipped")
        self.assertEqual(manifest["standalone_html"]["state"], "ok")
        path = Path(manifest["standalone_html"]["path"])
        self.assertTrue(path.is_file())
        text = path.read_text(encoding="utf-8")
        self.assertIn("裁决明细", text)
        self.assertIn("F-1", text)
        self.assertTrue(db.verify(manifest_path)["ok"])

    def test_standalone_html_embeds_counts_and_escapes(self):
        """门面内嵌统计与裁决，且对注入内容做 HTML 转义。"""
        root = Path(self.tmp.name)
        _, manifest_path = minimal_workspace(root)
        write_json(root / "ledger-summary.json",
                   {"verdict_ceiling": "待核实", "headline": {"counts": {"PASS": 2}}})
        (root / "findings.jsonl").write_text(
            json.dumps({"id": "F-1", "classification": "not_a_defect", "status": "closed",
                        "title": "<script>x</script>"}, ensure_ascii=False) + "\n", encoding="utf-8")
        build = db.build(str(root))
        text = Path(build["standalone_html"]["path"]).read_text(encoding="utf-8")
        self.assertIn("待核实", text)
        self.assertIn("PASS", text)
        self.assertNotIn("<script>x</script>", text, "门面必须 HTML 转义，不执行注入")
        self.assertIn("&lt;script&gt;", text)

    def test_standalone_gone_is_detected_by_verify(self):
        root, manifest_path = minimal_workspace(self.tmp.name)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        Path(manifest["standalone_html"]["path"]).unlink()
        result = db.verify(manifest_path)
        self.assertFalse(result["ok"])
        self.assertIn("standalone_gone", [g["code"] for g in result["gaps"]])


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
