"""v2.8.1 接缝修复回归：产物↔工具的格式断层与误导性报错。

每个用例都对应一次实测复现的真实失败，不是设想：
1. gate_absent_check 只认 *.json，真实台账是 exec-ledger.jsonl → 误报"门禁缺席"；
2. exploration_state 导出 CSV 的列是硬编码的，带 falsify_action 的记录整次导出崩；
3. phase_gate 在 gaps 为空时把压上限理由渲染成 "[]"，读的人无从归因；
4. ui_metrics 把采集 wrapper（records 无 kind）当单条记录 → 报 unknown kind，
   掩盖"两套数据模型"这个真问题；
5. delivery_ledger_binding 不认 TAPD 导出的"用例编号/执行结果"列名；
6. autonomous 模式下 checkpoint 报"尚未提交申请"，把人引进死循环。
"""
import csv
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GateAbsentCheckLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tool = load("gate_absent_check")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def gates(self, report):
        return [row["gate"] for row in report["absent"]]

    def test_jsonl_ledger_is_recognized(self):
        (self.folder / "collection.jsonl").write_text("{}\n", encoding="utf-8")
        (self.folder / "exec-ledger.jsonl").write_text("{}\n", encoding="utf-8")
        report = self.tool.scan(self.folder)
        self.assertEqual(report["gate_artifacts"]["execution_ledger"],
                         [str(self.folder / "exec-ledger.jsonl")])
        self.assertNotIn("execution_ledger", self.gates(report))

    def test_json_ledger_still_recognized(self):
        (self.folder / "collection.jsonl").write_text("{}\n", encoding="utf-8")
        (self.folder / "exec-ledger.json").write_text("{}", encoding="utf-8")
        self.assertNotIn("execution_ledger", self.gates(self.tool.scan(self.folder)))

    def test_missing_ledger_still_reported(self):
        (self.folder / "collection.jsonl").write_text("{}\n", encoding="utf-8")
        self.assertIn("execution_ledger", self.gates(self.tool.scan(self.folder)))


class ExplorationCsvOptionalFieldTests(unittest.TestCase):
    def setUp(self):
        self.tool = load("exploration_state")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def data(self, **changes):
        row = {"id": "EXP-1", "requirement_ids": ["REQ-1"], "page_url": "https://x.invalid/a",
               "role": "编辑者", "viewport": "1440x900", "state": "表单打开",
               "action": "核对保存", "risk": "medium", "status": "NOT_RUN",
               "observation": "", "evidence_paths": [], "blocked_reason": "",
               "side_effect_pending": False, "attributes": ["functional"]}
        row.update(changes)
        return {"schema_version": "1.0",
                "context": {"target_url": "https://x.invalid", "application_version": "b1",
                            "environment": "test"},
                "items": [row]}

    def rows(self, output):
        with output.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_falsify_action_record_exports(self):
        output = self.folder / "with-falsify.csv"
        self.tool.export_csv(self.data(falsify_action="点保存后应出现校验提示"), output)
        rows = self.rows(output)
        self.assertEqual(rows[0]["falsify_action"], "点保存后应出现校验提示")

    def test_every_optional_field_has_a_csv_column(self):
        """不变量：schema 允许的可选键必须都有列，否则 DictWriter 会在真实批次上崩。"""
        output = self.folder / "invariant.csv"
        self.tool.export_csv(self.data(), output)
        with output.open(encoding="utf-8-sig", newline="") as stream:
            header = next(csv.reader(stream))
        missing = [key for key in self.tool.ITEM_OPTIONAL if key not in header]
        self.assertEqual(missing, [], f"可选键缺列：{missing}")

    def test_unknown_field_is_rejected_upstream(self):
        """schema 之外的自造键仍在上游严格拒收，导出层不做兜底放行。"""
        with self.assertRaises(ValueError) as ctx:
            self.tool.export_csv(self.data(future_key="未来可选键"), self.folder / "extra.csv")
        self.assertIn("未知字段", str(ctx.exception))

    def test_baseline_export_unchanged(self):
        output = self.folder / "baseline.csv"
        self.tool.export_csv(self.data(), output)
        self.assertEqual(self.rows(output)[0]["id"], "EXP-1")


class AttackReasonReadabilityTests(unittest.TestCase):
    def setUp(self):
        self.pg = load("phase_gate")

    def test_empty_gaps_reason_names_upstream_notice(self):
        entry = self.pg._attack_check({
            "verdict_ceiling": "待核实", "gaps": [], "attack_density": 0.4,
            "notices": [{"code": "single_method", "message": "只用了正向手法"}]})
        reason = entry["reasons"][0]
        self.assertIn("攻击覆盖不达标", reason)
        self.assertNotIn("[]", reason)
        self.assertIn("single_method", reason)

    def test_empty_gaps_without_notices_still_explains(self):
        entry = self.pg._attack_check({"verdict_ceiling": "待核实", "gaps": [],
                                       "attack_density": 0.4})
        self.assertNotIn("[]", entry["reasons"][0])
        self.assertIn("notices", entry["reasons"][0])

    def test_pass_has_no_reason(self):
        entry = self.pg._attack_check({"verdict_ceiling": "通过", "gaps": [],
                                       "attack_density": 0.4})
        self.assertEqual(entry["reasons"], [])

    def test_gap_codes_still_listed(self):
        entry = self.pg._attack_check({
            "verdict_ceiling": "待核实", "attack_density": 0.1,
            "gaps": [{"code": "attack_density_low", "message": "密度低"}]})
        self.assertIn("attack_density_low", entry["reasons"][0])


class UiMetricsWrapperTests(unittest.TestCase):
    def setUp(self):
        self.tool = load("ui_metrics")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def write(self, payload):
        path = self.folder / "ui-measurements.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_records_wrapper_is_unwrapped(self):
        path = self.write({"kind": "ui_measurement_records", "recorded_at": "2026-01-01",
                           "tool": "manual", "records": [{"case_id": "C-1"}]})
        self.assertEqual(self.tool._load(path), [{"case_id": "C-1"}])

    def test_collection_record_error_says_model_mismatch(self):
        path = self.write({"kind": "ui_measurement_records",
                           "records": [{"case_id": "C-1", "page": "首页",
                                        "viewport_width_px": 320, "scroll_width_px": 1200,
                                        "signal": "横向溢出"}]})
        with self.assertRaises(ValueError) as ctx:
            self.tool.evaluate(self.tool._load(path))
        message = str(ctx.exception)
        self.assertIn("采集记录", message)
        self.assertIn("kind", message)

    def test_unknown_kind_still_reported_as_kind(self):
        path = self.write({"measurements": [{"id": "M-1", "kind": "no_such_kind"}]})
        with self.assertRaises(ValueError) as ctx:
            self.tool.evaluate(self.tool._load(path))
        self.assertIn("unknown kind", str(ctx.exception))


class DeliveryBindingTapdColumnTests(unittest.TestCase):
    def setUp(self):
        self.tool = load("delivery_ledger_binding")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def write_csv(self, header, rows):
        path = self.folder / "cases.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)
        return path

    def test_tapd_export_columns_are_accepted(self):
        path = self.write_csv(["用例编号", "标题", "执行结果"],
                              [["TC-1", "保存问卷", "通过"], ["TC-2", "删除问卷", "失败"]])
        ids, error = self.tool._delivered_ids(path)
        self.assertIsNone(error)
        self.assertEqual(ids, ["TC-1", "TC-2"])

    def test_status_from_tapd_column(self):
        path = self.write_csv(["用例编号", "执行结果"], [["TC-1", "通过"]])
        rows, error = self.tool._delivered_rows(path)
        self.assertIsNone(error)
        self.assertEqual(rows[0]["status"], "PASS")

    def test_delivery_manifest_still_rejected(self):
        path = self.write_csv(["阶段", "角色", "说明"], [["execute", "QA", "交付清单"]])
        ids, error = self.tool._delivered_ids(path)
        self.assertEqual(ids, [])
        self.assertIn("no_id_column", error)


class AutonomousCheckpointMessageTests(unittest.TestCase):
    def setUp(self):
        self.pg = load("phase_gate")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.handoff = self.folder / "handoff"
        self.handoff.mkdir()
        self.state = self.pg.init_state(
            self.folder / "phase-state.json", "TASK-AUTO", "SESS-1",
            self.pg.ROUTING["plan"]["model_class"],
            self.pg.ROUTING["plan"]["model_hint"], mode="autonomous")
        self.artifacts = []
        for name in ("review-result.json", "cases-demo.json", "adversarial-plan.json"):
            path = self.folder / name
            path.write_text("{}", encoding="utf-8")
            self.artifacts.append(str(path))

    def test_checkpoint_explains_autonomous_mode(self):
        self.pg.start(self.state, "plan", "SESS-1")
        self.pg.complete(self.state, "plan", session="SESS-1")
        self.pg.submit(self.state, "execute", session="SESS-1",
                       artifacts=self.artifacts,
                       model_class=self.pg.ROUTING["execute"]["model_class"],
                       model_name=self.pg.ROUTING["execute"]["model_hint"])
        with self.assertRaises(ValueError) as ctx:
            self.pg.checkpoint(self.state, "plan", self.handoff, session="SESS-1")
        message = str(ctx.exception)
        self.assertIn("autonomous", message)
        self.assertNotIn("尚未提交申请", message)


if __name__ == "__main__":
    unittest.main()
