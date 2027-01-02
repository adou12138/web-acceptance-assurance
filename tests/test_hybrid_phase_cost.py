"""LH-HYBRID-01 S1：三阶段宿主实测成本度量专项验证。

覆盖 plan/execute/adjudicate 明确阶段、历史未知阶段兼容、重复 ID 防重、
缓存/推理不重复加总、无 usage 标 unavailable、部分采集区分、
零值/缺失/重复/无效值/旧格式，以及 CLI JSON/CSV 入口。
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import run_cost as rc  # noqa: E402


def _rec(rid="H1", phase="execute", **usage):
    record = {"record_id": rid, "phase": phase, "usage": usage,
              "measurement_source": "host:test"}
    return record


class PhaseCostAggregationTests(unittest.TestCase):
    def test_three_phases_explicit_and_cached_reasoning_not_added(self):
        report = rc.summarize_phases([
            _rec("P1", "plan", input_tokens=1000, output_tokens=200, cached_tokens=600,
                 reasoning_tokens=50, actual_cost=0.10),
            _rec("E1", "execute", input_tokens=2000, output_tokens=300, cached_tokens=0,
                 reasoning_tokens=0, actual_cost=0.20),
            _rec("A1", "adjudicate", input_tokens=500, output_tokens=100, cached_tokens=100,
                 reasoning_tokens=20, actual_cost=0.05),
        ])
        self.assertEqual(report["schema"], "run-cost-phase/1")
        self.assertEqual(set(report["phases"]), {"plan", "execute", "adjudicate", "unknown"})
        plan = report["phases"]["plan"]
        self.assertEqual(plan["records"], 1)
        self.assertEqual(plan["completeness"], "complete")
        self.assertEqual(plan["tokens"]["total_measured"], 1200)
        self.assertEqual(plan["tokens"]["complete_scoped_total"], 1200)
        self.assertEqual(plan["tokens"]["input_tokens"]["measured"], 1000)
        self.assertEqual(plan["tokens"]["output_tokens"]["measured"], 200)
        self.assertEqual(plan["tokens"]["cached_tokens"]["measured"], 600)
        self.assertFalse(plan["tokens"]["cached_tokens"]["additive"])
        self.assertEqual(plan["tokens"]["reasoning_tokens"]["measured"], 50)
        self.assertFalse(plan["tokens"]["reasoning_tokens"]["additive"])
        self.assertEqual(plan["tokens"]["total_measured"], 1200)  # 不是 1000+200+600+50
        self.assertEqual(plan["cost"]["actual_cost"], 0.10)
        execute = report["phases"]["execute"]
        self.assertEqual(execute["tokens"]["total_measured"], 2300)
        self.assertEqual(execute["tokens"]["cached_tokens"]["measured"], 0)
        self.assertEqual(execute["tokens"]["reasoning_tokens"]["measured"], 0)
        self.assertEqual(report["phases"]["adjudicate"]["tokens"]["total_measured"], 600)
        totals = report["totals"]
        self.assertEqual(totals["records"], 3)
        self.assertEqual(totals["tokens"]["total_measured"], 4100)
        self.assertEqual(totals["tokens"]["cached_tokens"]["measured"], 700)
        self.assertEqual(totals["tokens"]["reasoning_tokens"]["measured"], 70)
        self.assertAlmostEqual(totals["cost"]["actual_cost"], 0.35)

    def test_prompt_completion_alias_and_total_tokens_not_added(self):
        report = rc.summarize_phases([
            {"id": "L1", "phase": "execute", "prompt_tokens": 100, "completion_tokens": 20,
             "total_tokens": 120, "cached_tokens": 40, "reasoning_tokens": 10},
        ])
        phase = report["phases"]["execute"]
        self.assertEqual(phase["completeness"], "complete")
        self.assertEqual(phase["tokens"]["total_measured"], 120)
        self.assertEqual(phase["tokens"]["input_tokens"]["measured"], 100)
        self.assertEqual(phase["tokens"]["output_tokens"]["measured"], 20)
        self.assertEqual(phase["tokens"]["cached_tokens"]["measured"], 40)
        self.assertEqual(phase["tokens"]["reasoning_tokens"]["measured"], 10)
        # total_tokens=120 已由 prompt+completion 覆盖，不额外加总
        self.assertNotEqual(phase["tokens"]["total_measured"], 240)

    def test_unknown_and_missing_phase_compatibility(self):
        report = rc.summarize_phases([
            {"record_id": "MISS", "usage": {"input_tokens": 10, "output_tokens": 1}},
            {"record_id": "OLD1", "phase": "legacy", "usage": {"input_tokens": 20, "output_tokens": 2}},
            {"record_id": "OLD2", "phase": "review", "usage": {"input_tokens": 30, "output_tokens": 3}},
            _rec("E1", "  Execute  ", input_tokens=100, output_tokens=10),
            _rec("A1", "ADJUDICATE", input_tokens=200, output_tokens=20),
            {"record_id": "N1", "phase": None, "usage": {"input_tokens": 40, "output_tokens": 4}},
        ])
        self.assertEqual(report["phases"]["plan"]["records"], 0)
        self.assertEqual(report["phases"]["execute"]["records"], 1)
        self.assertEqual(report["phases"]["adjudicate"]["records"], 1)
        unknown = report["phases"]["unknown"]
        self.assertEqual(unknown["records"], 4)
        self.assertEqual(unknown["tokens"]["total_measured"], 110)
        self.assertEqual(report["phases"]["execute"]["tokens"]["total_measured"], 110)
        self.assertEqual(report["unknown_phase_labels"],
                         {"(missing)": 2, "legacy": 1, "review": 1})
        self.assertIn("unknown", unknown["note"])
        self.assertEqual(report["totals"]["records"], 6)
        self.assertEqual(report["totals"]["tokens"]["total_measured"], 440)

    def test_duplicate_ids_first_wins_and_not_double_counted_across_phases(self):
        report = rc.summarize_phases([
            _rec("H1", "plan", input_tokens=100, output_tokens=10),
            _rec("H1", "plan", input_tokens=999, output_tokens=999),
            {"id": "H1", "phase": "adjudicate", "usage": {"input_tokens": 888, "output_tokens": 888}},
            _rec("H2", "execute", input_tokens=200, output_tokens=20),
            {"id": "H2", "phase": "plan", "usage": {"input_tokens": 777, "output_tokens": 777}},
            _rec("H3", "adjudicate", input_tokens=300, output_tokens=30),
        ])
        self.assertEqual(report["dedupe"]["unique_records"], 3)
        self.assertEqual(report["dedupe"]["duplicates_skipped"], 3)
        self.assertEqual(report["dedupe"]["duplicate_record_ids"], ["H1", "H1", "H2"])
        self.assertEqual(report["phases"]["plan"]["records"], 1)
        self.assertEqual(report["phases"]["plan"]["tokens"]["total_measured"], 110)
        self.assertEqual(report["phases"]["execute"]["tokens"]["total_measured"], 220)
        self.assertEqual(report["phases"]["adjudicate"]["tokens"]["total_measured"], 330)
        self.assertEqual(report["totals"]["records"], 3)
        self.assertEqual(report["totals"]["tokens"]["total_measured"], 660)

    def test_missing_usage_marks_unavailable_not_zero(self):
        report = rc.summarize_phases([
            {"record_id": "U1", "phase": "plan"},
            {"record_id": "U2", "phase": "plan", "usage": None},
            {"record_id": "U3", "phase": "plan", "usage": {}},
            {"record_id": "U4", "phase": "plan", "usage": {"input_tokens": None, "output_tokens": None}},
            {"record_id": "U5", "phase": "plan", "usage": {"total_tokens": 100}},
        ])
        plan = report["phases"]["plan"]
        self.assertEqual(plan["records"], 5)
        self.assertEqual(plan["records_with_usage"], 0)
        self.assertEqual(plan["records_without_usage"], 5)
        self.assertEqual(plan["completeness"], "unavailable")
        self.assertIsNone(plan["tokens"]["total_measured"])
        self.assertIsNone(plan["tokens"]["complete_scoped_total"])
        self.assertEqual(plan["tokens"]["measurement_kind"], "unavailable")
        self.assertEqual(plan["tokens"]["completeness"], "unavailable")
        self.assertIsNone(plan["tokens"]["input_tokens"]["measured"])
        self.assertIsNone(plan["tokens"]["cached_tokens"]["measured"])
        self.assertIsNone(plan["cost"]["actual_cost"])
        self.assertEqual(plan["cost"]["measurement_kind"], "unavailable")
        self.assertEqual(plan["missing_usage_record_ids"], ["U1", "U2", "U3", "U4", "U5"])
        self.assertTrue(any("total_tokens" in r for r in plan["reasons"]))
        self.assertIsNone(report["totals"]["tokens"]["total_measured"])

    def test_partial_collection_distinguished_from_complete(self):
        report = rc.summarize_phases([
            _rec("P1", "execute", input_tokens=100, output_tokens=20, actual_cost=0.1),
            _rec("P2", "execute", input_tokens=50),
            {"record_id": "P3", "phase": "execute"},
            _rec("Q1", "plan", input_tokens=10, output_tokens=2, actual_cost=0.01),
        ])
        execute = report["phases"]["execute"]
        self.assertEqual(execute["records"], 3)
        self.assertEqual(execute["records_with_usage"], 2)
        self.assertEqual(execute["records_without_usage"], 1)
        self.assertEqual(execute["partial_usage_records"], 1)
        self.assertEqual(execute["completeness"], "partial")
        self.assertEqual(execute["tokens"]["total_measured"], 170)
        self.assertIsNone(execute["tokens"]["complete_scoped_total"])
        self.assertEqual(execute["tokens"]["completeness"], "partial")
        self.assertEqual(execute["tokens"]["measurement_kind"], "measured")
        self.assertEqual(execute["tokens"]["input_tokens"]["measured"], 150)
        self.assertEqual(execute["tokens"]["output_tokens"]["measured"], 20)
        self.assertEqual(execute["tokens"]["output_tokens"]["missing_records"], ["P2"])
        self.assertEqual(execute["partial_usage_record_ids"], ["P2"])
        self.assertEqual(execute["missing_usage_record_ids"], ["P3"])
        self.assertEqual(execute["cost"]["completeness"], "partial")
        self.assertEqual(execute["cost"]["missing_records"], ["P2"])
        plan = report["phases"]["plan"]
        self.assertEqual(plan["completeness"], "complete")
        self.assertEqual(plan["tokens"]["complete_scoped_total"], 12)
        self.assertEqual(report["totals"]["completeness"], "partial")
        self.assertIsNone(report["totals"]["tokens"]["complete_scoped_total"])

    def test_zero_values_are_measured_not_unavailable(self):
        report = rc.summarize_phases([
            _rec("Z1", "plan", input_tokens=0, output_tokens=0, cached_tokens=0,
                 reasoning_tokens=0, actual_cost=0),
        ])
        plan = report["phases"]["plan"]
        self.assertEqual(plan["completeness"], "complete")
        self.assertEqual(plan["records_with_usage"], 1)
        self.assertEqual(plan["records_without_usage"], 0)
        self.assertEqual(plan["tokens"]["measurement_kind"], "measured")
        self.assertEqual(plan["tokens"]["completeness"], "complete")
        self.assertEqual(plan["tokens"]["total_measured"], 0)
        self.assertEqual(plan["tokens"]["complete_scoped_total"], 0)
        self.assertEqual(plan["tokens"]["input_tokens"]["measured"], 0)
        self.assertEqual(plan["tokens"]["output_tokens"]["measured"], 0)
        self.assertEqual(plan["tokens"]["cached_tokens"]["measured"], 0)
        self.assertEqual(plan["tokens"]["reasoning_tokens"]["measured"], 0)
        self.assertEqual(plan["cost"]["measurement_kind"], "measured")
        self.assertEqual(plan["cost"]["completeness"], "complete")
        self.assertEqual(plan["cost"]["actual_cost"], 0)

    def test_cached_only_record_does_not_fabricate_token_total(self):
        report = rc.summarize_phases([
            _rec("C1", "execute", cached_tokens=30),
        ])
        execute = report["phases"]["execute"]
        self.assertEqual(execute["records_with_usage"], 1)
        self.assertEqual(execute["completeness"], "partial")
        self.assertIsNone(execute["tokens"]["total_measured"])
        self.assertIsNone(execute["tokens"]["complete_scoped_total"])
        self.assertEqual(execute["tokens"]["measurement_kind"], "unavailable")
        self.assertEqual(execute["tokens"]["completeness"], "unavailable")
        self.assertEqual(execute["tokens"]["cached_tokens"]["measured"], 30)
        self.assertEqual(execute["tokens"]["cached_tokens"]["completeness"], "complete")
        self.assertEqual(execute["tokens"]["cached_tokens"]["missing_records"], [])
        self.assertEqual(execute["partial_usage_record_ids"], ["C1"])

    def test_invalid_values_rejected(self):
        bad_records = [
            _rec("B1", "plan", input_tokens=-1),
            _rec("B2", "plan", input_tokens=True),
            _rec("B3", "plan", input_tokens="10"),
            _rec("B4", "plan", output_tokens=math.nan),
            _rec("B5", "plan", output_tokens=math.inf),
            _rec("B6", "plan", input_tokens=10, cached_tokens=-5),
            _rec("B7", "plan", reasoning_tokens=False),
            _rec("B8", "plan", actual_cost="0.1"),
            {"record_id": "B9", "phase": "plan", "usage": "oops"},
            {"record_id": "B10", "phase": "plan", "usage": [1, 2]},
            {"record_id": "B11", "phase": "plan", "prompt_tokens": -2},
            {"record_id": "B12", "phase": "plan", "total_tokens": -1},
            {"record_id": "B14", "phase": "plan", "measurement_kind": "bogus",
             "input_tokens": 1, "output_tokens": 1},
            "not-a-dict",
        ]
        for record in bad_records:
            with self.subTest(record=record):
                with self.assertRaises(ValueError):
                    rc.summarize_phases([record])

    def test_legacy_run_cost_record_format(self):
        report = rc.summarize_phases([
            {"record_id": "R1", "run_id": "RUN1", "phase": "execute",
             "activity": "formal_execution", "measurement_kind": "measured",
             "measurement_source": "platform", "input_tokens": 100, "output_tokens": 50,
             "cached_tokens": 30, "reasoning_tokens": 10, "actual_cost": 0.5,
             "duration_ms": 1000},
            {"record_id": "R2", "run_id": "RUN1", "phase": "execute",
             "activity": "anomaly_investigation", "measurement_kind": "estimated",
             "measurement_source": "按轮次估算", "input_tokens": 40, "output_tokens": 10},
            {"record_id": "R3", "run_id": "RUN1", "phase": "execute",
             "activity": "reporting_delivery", "measurement_kind": "unavailable"},
            {"record_id": "R4", "run_id": "RUN1", "activity": "formal_execution",
             "measurement_kind": "measured", "input_tokens": 10, "output_tokens": 5},
        ])
        execute = report["phases"]["execute"]
        self.assertEqual(execute["records"], 3)
        self.assertEqual(execute["records_with_usage"], 1)
        self.assertEqual(execute["records_non_measured"], 1)
        self.assertEqual(execute["records_without_usage"], 1)
        self.assertEqual(execute["completeness"], "partial")
        self.assertEqual(execute["tokens"]["total_measured"], 150)
        self.assertEqual(execute["tokens"]["cached_tokens"]["measured"], 30)
        self.assertEqual(execute["tokens"]["reasoning_tokens"]["measured"], 10)
        self.assertEqual(execute["non_measured_record_ids"], ["R2"])
        self.assertEqual(execute["missing_usage_record_ids"], ["R3"])
        self.assertTrue(any("estimated" in r for r in execute["reasons"]))
        unknown = report["phases"]["unknown"]
        self.assertEqual(unknown["records"], 1)
        self.assertEqual(unknown["tokens"]["total_measured"], 15)
        # 旧 summarize 入口保持原有口径不变
        legacy = rc.summarize([
            {"record_id": "R1", "run_id": "RUN1", "phase": "execute",
             "activity": "formal_execution", "measurement_kind": "measured",
             "measurement_source": "platform", "input_tokens": 100, "output_tokens": 50,
             "cached_tokens": 30, "reasoning_tokens": 10, "actual_cost": 0.5},
        ])
        self.assertEqual(legacy["runs"]["RUN1"]["tokens"]["total_measured"], 150)

    def test_missing_id_records_get_synthetic_ids_and_are_counted(self):
        report = rc.summarize_phases([
            {"phase": "plan", "usage": {"input_tokens": 10, "output_tokens": 1}},
            {"phase": "plan", "usage": {"input_tokens": 20, "output_tokens": 2}},
        ])
        self.assertEqual(report["dedupe"]["missing_id_records"], 2)
        self.assertEqual(report["dedupe"]["unique_records"], 2)
        self.assertEqual(report["phases"]["plan"]["tokens"]["total_measured"], 33)

    def test_empty_or_non_list_rejected(self):
        for value in ([], None, {}, "x"):
            with self.assertRaises(ValueError):
                rc.summarize_phases(value)


class PhaseCostCliTests(unittest.TestCase):
    def _env(self):
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def test_cli_phases_subprocess_writes_json_and_csv(self):
        records = [
            _rec("E1", "execute", input_tokens=1000, output_tokens=200, cached_tokens=600,
                 reasoning_tokens=50, actual_cost=0.5),
            _rec("E2", "execute", input_tokens=500, output_tokens=100),
            {"record_id": "OLD", "usage": {"prompt_tokens": 30, "completion_tokens": 3,
                                            "total_tokens": 33}},
            {"record_id": "MISS", "phase": "plan"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "host-usage.jsonl"
            src.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
                           encoding="utf-8")
            out = tmp / "phases.json"
            csv_path = tmp / "phases.csv"
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "run_cost.py"), "phases",
                 "--records", str(src), "--out", str(out), "--csv", str(csv_path)],
                capture_output=True, text=True, encoding="utf-8", env=self._env(), cwd=str(ROOT))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            printed = json.loads(proc.stdout)
            saved = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(printed["phases"]["execute"]["tokens"]["total_measured"], 1800)
            self.assertEqual(saved["phases"]["execute"]["tokens"]["cached_tokens"]["measured"], 600)
            self.assertEqual(saved["phases"]["unknown"]["tokens"]["total_measured"], 33)
            self.assertEqual(saved["phases"]["plan"]["tokens"]["measurement_kind"], "unavailable")
            raw = csv_path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            with csv_path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([r["phase"] for r in rows],
                             ["plan", "execute", "adjudicate", "unknown", "totals"])
            execute = {r["phase"]: r for r in rows}["execute"]
            self.assertEqual(execute["total_tokens_measured"], "1800")
            self.assertEqual(execute["cached_tokens"], "600")
            self.assertEqual(execute["completeness"], "complete")
            plan = {r["phase"]: r for r in rows}["plan"]
            self.assertEqual(plan["total_tokens_measured"], "")
            self.assertEqual(plan["completeness"], "unavailable")

    def test_cli_invalid_record_exits_2_without_creating_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "bad.jsonl"
            src.write_text(json.dumps(_rec("B1", "plan", input_tokens=-1)) + "\n", encoding="utf-8")
            out = tmp / "phases.json"
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = rc.main(["phases", "--records", str(src), "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn("error", json.loads(stderr.getvalue()))
            self.assertFalse(out.exists())

    def test_cli_empty_records_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "empty.jsonl"
            src.write_text("\n", encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = rc.main(["phases", "--records", str(src)])
            self.assertEqual(code, 2)
            self.assertIn("非空数组", json.loads(stderr.getvalue())["error"])


if __name__ == "__main__":
    unittest.main()
