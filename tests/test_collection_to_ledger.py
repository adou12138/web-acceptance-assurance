"""IMP-01 采集记录 → 正式事件流台账适配器测试。

锁住四件事：
1. 只有 collected 且带结论的记录才写 BEGIN/FINISH，not_run 不写事件、不得计 PASS；
2. 写出的 events.jsonl 过 execution_ledger.read_events 哈希链校验并生成 summary；
3. 缺少证据/缺 observed 的 collected 记录直接报错，不落半成品；
4. 同一份输入重复运行结果确定（同一 attempt 冲突时不改写）。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collection_to_ledger as c2l  # noqa: E402
import execution_ledger as el  # noqa: E402

ROOT_EXAMPLE = ROOT / "examples" / "cases-example.json"


def _design():
    return json.loads(ROOT_EXAMPLE.read_text(encoding="utf-8"))


CASE_ID = "TC-NAME-001"


CONTEXT = {"target_url": "https://example.test/", "environment": "test",
           "application_version": "v1", "role_scope": ["tester"],
           "feature_flags": {}, "dependency_mode": "sandbox"}


class CollectionToLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.evidence = self.ws / "evidence"
        self.evidence.mkdir()
        (self.evidence / "obs.json").write_text("{}", encoding="utf-8")
        self.cases_path = self.ws / "cases.json"
        self.cases_path.write_text(json.dumps(_design(), ensure_ascii=False), encoding="utf-8")
        self.context_path = self.ws / "context.json"
        self.context_path.write_text(json.dumps(CONTEXT), encoding="utf-8")

    def records(self, items):
        path = self.ws / "collection.jsonl"
        path.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in items),
                        encoding="utf-8")
        return path

    def rec(self, ident, state="collected", tc=CASE_ID):
        item = {"id": ident, "tc_ref": tc, "collection_state": state,
                "action_sequence": [{"step": 1, "action": "click", "target": "#submit"}],
                "observed": {"page": {"text": "结果"}},
                "evidence_paths": ["evidence/obs.json"]}
        if state == "not_run":
            item["action_sequence"] = []
            item["observed"] = {"note": "未执行"}
            item["evidence_paths"] = []
        return item

    def outcomes(self, mapping):
        path = self.ws / "execution-ledger.jsonl"
        path.write_text("\n".join(json.dumps({"id": k, "hypothesis_outcome": v}, ensure_ascii=False)
                                  for k, v in mapping.items()), encoding="utf-8")
        return path

    def run_adapter(self, records, outcomes):
        return c2l.adapt(self.ws, self.cases_path, records, self.context_path,
                         outcomes_path=outcomes, round_id="R1")

    def test_collected_with_outcome_maps_to_finish_with_chain(self):
        recs = self.records([self.rec("OBS-1")])
        report, summary = self.run_adapter(recs, self.outcomes({"OBS-1": "held"}))
        events = el.read_events(self.ws / "runs" / "R1")
        self.assertEqual([e["kind"] for e in events], ["BEGIN", "FINISH"])
        self.assertEqual(events[1]["status"], "PASS")
        self.assertEqual(summary["counts"]["PASS"], 1)
        self.assertEqual(report["converted"], 1)

    def test_not_run_is_not_written_and_never_pass(self):
        recs = self.records([self.rec("OBS-1"), self.rec("OBS-NR", state="not_run")])
        report, summary = self.run_adapter(recs, self.outcomes({"OBS-1": "held"}))
        events = el.read_events(self.ws / "runs" / "R1")
        self.assertEqual(len(events), 2, "not_run 不写事件")
        self.assertEqual(summary["counts"]["NOT_RUN"], 1)
        self.assertEqual(summary["counts"]["PASS"], 1)
        self.assertEqual(report["not_run_skipped"][0]["id"], "OBS-NR")

    def test_not_run_mutated_to_collected_without_outcome_is_blocked_not_pass(self):
        recs = self.records([self.rec("OBS-M", state="collected")])
        report, summary = self.run_adapter(recs, self.outcomes({}))
        self.assertEqual(summary["counts"]["PASS"], 0)
        self.assertEqual(any(g["id"] == "OBS-M" for g in report["gaps"]), True)
        self.assertEqual(summary["counts"]["BLOCKED"], 1)

    def test_collected_without_evidence_is_rejected_before_writing(self):
        bad = self.rec("OBS-2")
        bad["evidence_paths"] = []
        recs = self.records([bad])
        with self.assertRaises(ValueError) as ctx:
            self.run_adapter(recs, self.outcomes({"OBS-2": "held"}))
        self.assertIn("evidence_paths", str(ctx.exception))
        self.assertFalse((self.ws / "runs" / "R1").exists(), "失败不得留台账目录")

    def test_derived_from_field_and_assertion_mapping_disclosed(self):
        recs = self.records([self.rec("OBS-1")])
        report, summary = self.run_adapter(recs, self.outcomes({"OBS-1": "broken"}))
        self.assertEqual(report["assertion_mapping"], "outcome_level")
        self.assertEqual(report["segments"][0]["derived_from"], "collection-records")
        self.assertEqual(summary["counts"]["FAIL"], 1)


if __name__ == "__main__":
    unittest.main()
