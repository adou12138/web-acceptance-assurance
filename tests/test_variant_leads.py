"""variant_leads.py 专项测试：执行反馈→输入变体候选（第二阶段有界探索的生成端）。

守住六件事：
  1. 变体规则机械可复核：数值 ±1/取负、字符串 ±1 字符/空串、bool/None 跳过；
  2. FAIL 源优先、历史去重（打过的输入不再生成）、候选间去重；
  3. 三重有界：每轮总数 / 每签名数 / 每候选变体数，超出截断并披露；
  4. 候选无判定字段（过 scan_loop_products），只产记录不执行不入队不判定；
  5. 计划外面/计划外 ADV 照常生成但留痕披露，不静默、不入队；
  6. 台账必须验链；篡改即拒绝。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import iteration_delta as delta  # noqa: E402
import variant_leads as vl  # noqa: E402
from test_exploration_runner import chain  # noqa: E402  复用哈希链夹具


def begin(attempt_id, case_id, action):
    return {"kind": "BEGIN", "attempt_id": attempt_id, "case_id": case_id,
            "intended_action": action}


def finish(attempt_id, case_id, status, seq, surf_id="SURF-01", adv_id="ADV-01",
           actual_inputs=None):
    event = {"kind": "FINISH", "attempt_id": attempt_id, "case_id": case_id,
             "status": status, "seq": seq, "surf_id": surf_id, "adv_id": adv_id,
             "evidence": [{"path": f"/e/{attempt_id}.png", "sha256": "a" * 64}]}
    if actual_inputs is not None:
        event["actual_inputs"] = actual_inputs
    return event


class VariantRules(unittest.TestCase):
    def test_numeric_increment_decrement_and_negate(self):
        options = vl.variants_for("delta_cents", 100)
        self.assertEqual([transform for transform, _ in options],
                         ["increment", "decrement", "negate"])
        self.assertIn(("negate", -100), options)

    def test_negate_only_for_quantity_fields(self):
        self.assertEqual([t for t, _ in vl.variants_for("name", 100)],
                         ["increment", "decrement"])

    def test_string_extend_trim_empty(self):
        options = vl.variants_for("name", "A" * 20)
        self.assertEqual(options, [("extend", "A" * 21), ("trim", "A" * 19),
                                   ("empty", "")])
        # 单字符：trim 与 empty 同值，去重后不重复生成
        self.assertEqual(vl.variants_for("name", "A"),
                         [("extend", "AA"), ("trim", "")])

    def test_bool_none_and_containers_skipped(self):
        self.assertEqual(vl.variants_for("flag", True), [])
        self.assertEqual(vl.variants_for("flag", None), [])
        self.assertEqual(vl.variants_for("rows", [1, 2]), [])
        self.assertEqual(vl.variants_for("body", {"a": 1}), [])
        self.assertEqual(vl.variants_for("name", ""), [])


class Generation(unittest.TestCase):
    EVENTS = [
        begin("A1", "TC-1", "打上界"),
        finish("A1", "TC-1", "FAIL", 2, actual_inputs=[{"field": "name",
                                                        "value": "A" * 21}]),
    ]

    def test_fail_source_generates_variants_with_provenance(self):
        leads, summary = vl.generate(self.EVENTS)
        self.assertEqual(summary["generated"], 1)
        lead = leads[0]
        self.assertEqual(lead["kind"], "input_variant_lead")
        self.assertEqual(lead["source_attempt_id"], "A1")
        self.assertEqual(lead["surf_id"], "SURF-01")
        self.assertEqual(lead["adv_id"], "ADV-01")
        self.assertEqual(lead["case_id"], "TC-1")
        transforms = [v["transform"] for v in lead["variants"]]
        self.assertEqual(transforms, ["extend", "trim", "empty"])
        extended = lead["variants"][0]["proposed_inputs"]
        self.assertEqual(extended, [{"field": "name", "value": "A" * 22}])
        self.assertTrue(lead["basis"])
        self.assertTrue(lead["falsify_action"])

    def test_blocked_and_inputless_attempts_generate_nothing(self):
        events = [begin("A2", "TC-2", "被阻塞"),
                  finish("A2", "TC-2", "BLOCKED", 2, actual_inputs=[{"field": "x",
                                                                     "value": 1}]),
                  begin("A3", "TC-3", "无输入"),
                  finish("A3", "TC-3", "FAIL", 4)]
        leads, summary = vl.generate(events)
        self.assertEqual(summary["generated"], 0)
        self.assertEqual(leads, [])

    def test_history_dedup_skips_already_executed_inputs(self):
        """源输入 + 已执行过的变体都不再生成：避免原地打转。"""
        events = self.EVENTS + [
            begin("A2", "TC-1", "换 22 字符再打"),
            finish("A2", "TC-1", "FAIL", 4,
                   actual_inputs=[{"field": "name", "value": "A" * 22}]),
        ]
        leads, summary = vl.generate(events)
        # 两个源各自产一条候选；已打过的输入（21/22 字符）不再出现在变体里
        self.assertEqual(summary["generated"], 2)
        values = [v["value"] for lead in leads for v in lead["variants"]]
        self.assertNotIn("A" * 21, values)
        self.assertNotIn("A" * 22, values)
        self.assertIn("A" * 23, values)          # A2 的 extend（新值）
        self.assertIn("A" * 20, values)          # A1 的 trim（新值）
        self.assertGreaterEqual(summary["skipped_duplicates"], 2)

    def test_fail_sources_ordered_before_pass(self):
        events = [
            begin("P1", "TC-2", "通过面"),
            finish("P1", "TC-2", "PASS", 2, surf_id="SURF-02",
                   actual_inputs=[{"field": "page_size", "value": 10}]),
            begin("F1", "TC-1", "失败面"),
            finish("F1", "TC-1", "FAIL", 4,
                   actual_inputs=[{"field": "name", "value": "A" * 21}]),
        ]
        leads, _ = vl.generate(events, max_leads=1)
        self.assertEqual(leads[0]["source_attempt_id"], "F1")

    def test_fail_without_inputs_disclosed_not_silent(self):
        """FAIL 源缺 actual_inputs 无法派生变体：必须显式披露，不假装没有探索空间。"""
        events = [begin("A1", "TC-1", "失败但没记输入"),
                  finish("A1", "TC-1", "FAIL", 2)]
        leads, summary = vl.generate(events)
        self.assertEqual(leads, [])
        self.assertEqual(summary["fail_without_inputs"], 1)

    def test_fail_with_inputs_not_counted_in_missing(self):
        _, summary = vl.generate(self.EVENTS)
        self.assertEqual(summary["fail_without_inputs"], 0)

    def test_pass_source_leads_disclosed_separately(self):
        """PASS 源候选单独计数：假设已 held 的面，裁决可据此停止入队其递进变体。"""
        events = [
            begin("F1", "TC-1", "失败面"),
            finish("F1", "TC-1", "FAIL", 2,
                   actual_inputs=[{"field": "name", "value": "A" * 21}]),
            begin("P1", "TC-2", "通过面"),
            finish("P1", "TC-2", "PASS", 4, surf_id="SURF-02",
                   actual_inputs=[{"field": "page_size", "value": 10}]),
        ]
        _, summary = vl.generate(events)
        self.assertEqual(summary["generated"], 2)
        self.assertEqual(summary["pass_source_leads"], 1)
        _, summary_fail_only = vl.generate(self.EVENTS)
        self.assertEqual(summary_fail_only["pass_source_leads"], 0)

    def test_candidates_carry_no_judgement_fields(self):
        leads, _ = vl.generate(self.EVENTS + [
            begin("P1", "TC-2", "通过面"),
            finish("P1", "TC-2", "PASS", 4, surf_id="SURF-02", adv_id="ADV-02",
                   actual_inputs=[{"field": "page_size", "value": 10}]),
        ])
        self.assertEqual(delta.scan_loop_products(leads), [])


class Bounds(unittest.TestCase):
    def _many_events(self, count):
        events = []
        for index in range(1, count + 1):
            events.append(begin(f"A{index}", f"TC-{index}", "打面"))
            events.append(finish(f"A{index}", f"TC-{index}", "FAIL", index * 2,
                                 surf_id=f"SURF-{index % 3 + 1:02d}",
                                 actual_inputs=[{"field": "name",
                                                 "value": f"N{index}"}]))
        return events

    def test_max_leads_truncates_and_discloses(self):
        leads, summary = vl.generate(self._many_events(8), max_leads=3)
        self.assertEqual(summary["generated"], 3)
        self.assertTrue(summary["truncated"])

    def test_per_signature_cap_disclosed(self):
        events = []
        for index in range(1, 7):
            events.append(begin(f"A{index}", "TC-1", "打同面"))
            events.append(finish(f"A{index}", "TC-1", "FAIL", index * 2,
                                 actual_inputs=[{"field": "name",
                                                 "value": f"N{index}"}]))
        leads, summary = vl.generate(events, max_per_signature=2, max_leads=10)
        self.assertEqual(summary["generated"], 2)
        self.assertEqual(summary["per_signature_capped"], 4)

    def test_variants_per_lead_caps_variants(self):
        events = [begin("A1", "TC-1", "多字段"),
                  finish("A1", "TC-1", "FAIL", 2,
                         actual_inputs=[{"field": "amount_cents", "value": 100},
                                        {"field": "note", "value": "备注"}])]
        leads, _ = vl.generate(events, variants_per_lead=2)
        self.assertEqual(len(leads[0]["variants"]), 2)


class PlanDisclosure(unittest.TestCase):
    def test_unregistered_surface_and_unknown_adv_flagged_not_silent(self):
        leads, summary = vl.generate(
            [begin("A1", "TC-1", "打计划外面"),
             finish("A1", "TC-1", "FAIL", 2, surf_id="SURF-99", adv_id="ADV-GHOST",
                    actual_inputs=[{"field": "name", "value": "X"}])],
            plan_surfaces={"SURF-01"}, plan_adv_ids={"ADV-01"})
        self.assertEqual(summary["generated"], 1)
        self.assertTrue(leads[0]["unregistered_surface"])
        self.assertTrue(leads[0]["unknown_adv"])
        self.assertEqual(summary["unregistered_surface"], 1)
        self.assertEqual(summary["unknown_adv"], 1)

    def test_registered_surface_not_flagged(self):
        leads, _ = vl.generate(
            [begin("A1", "TC-1", "打计划内面"),
             finish("A1", "TC-1", "FAIL", 2,
                    actual_inputs=[{"field": "name", "value": "X"}])],
            plan_surfaces={"SURF-01"}, plan_adv_ids={"ADV-01"})
        self.assertFalse(leads[0]["unregistered_surface"])
        self.assertFalse(leads[0]["unknown_adv"])


class Cli(unittest.TestCase):
    def _events_file(self, tmp, rows=None):
        rows = rows if rows is not None else chain([
            begin("A1", "TC-1", "打上界"),
            finish("A1", "TC-1", "FAIL", 2,
                   actual_inputs=[{"field": "name", "value": "A" * 21}]),
        ])
        path = Path(tmp) / "events.jsonl"
        path.write_text("\n".join(json.dumps(row, ensure_ascii=False)
                                  for row in rows), encoding="utf-8")
        return path

    def test_cli_generates_and_writes_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = self._events_file(tmp)
            out = Path(tmp) / "leads.jsonl"
            proc = self._run(events, out, iteration_id="ITER-001")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["generated"], 1)
            self.assertEqual(summary["product_violations"], 0)
            rows = [json.loads(line) for line in
                    out.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["iteration_id"], "ITER-001")
            self.assertEqual(delta.scan_loop_products(rows), [])

    def test_cli_rejects_tampered_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = chain([begin("A1", "TC-1", "打上界"),
                          finish("A1", "TC-1", "FAIL", 2,
                                 actual_inputs=[{"field": "name", "value": "A"}])])
            rows[1]["status"] = "PASS"  # 改内容不改 digest
            proc = self._run(self._events_file(tmp, rows), None)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("digest", proc.stderr)

    def test_cli_zero_caps_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run(self._events_file(tmp), None, extra=["--max-leads", "0"])
            self.assertEqual(proc.returncode, 2)

    def _run(self, events, out, iteration_id=None, extra=None):
        argv = ["--events", str(events)]
        if out is not None:
            argv += ["--out", str(out)]
        if iteration_id:
            argv += ["--iteration-id", iteration_id]
        argv += list(extra or [])
        import subprocess
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "variant_leads.py"), *argv],
            capture_output=True, text=True, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
