"""历史需求 1038027 回归回放（名称复制、备注持久化、数据与入口组合）。

基于样本登记（docs/samples/20261225/sample-groups.csv）中的已知场景说明构造的机制回放：
验证复制问卷同一操作下“名称”与“备注”两项独立义务分别保留预期、实际、证据与结果，
并用数据×入口矩阵保留未观察组合。本文件不引用原始历史资料，也不得作为独立盲测证据。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import baseline_freeze as bf  # noqa: E402
import business_knowledge as bk  # noqa: E402
import collection_to_ledger as c2l  # noqa: E402
import execution_ledger as el  # noqa: E402

CONTEXT = {"target_url": "https://example.invalid/test", "environment": "test",
           "application_version": "build-1", "role_scope": ["editor"],
           "feature_flags": {}, "dependency_mode": "sandbox"}


class History1038027ReplayTests(unittest.TestCase):
    def test_copy_name_and_remark_persistence_are_independent_obligations(self):
        impacts = bk.derive_impacts("复制问卷名称", "问卷", "复制入口")
        entries = {candidate["entry"] for candidate in impacts["candidates"]}
        self.assertTrue(any("复制" in entry or "克隆" in entry for entry in entries))
        self.assertTrue(any("非目标对象" in entry or "其他字段" in entry for entry in entries))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name)
        (ws / "evidence").mkdir()
        (ws / "evidence" / "obs.json").write_text("{}", encoding="utf-8")
        design = json.loads((ROOT / "examples" / "cases-example.json").read_text(encoding="utf-8-sig"))
        case = design["testcases"][0]
        case["title"] = "复制问卷后核对名称与备注"
        checks = ["复制后的问卷名称符合预期", "原问卷备注持久化未被清空"]
        case["assertions"] = [dict(case["assertions"][0], check=check) for check in checks]
        (ws / "cases.json").write_text(json.dumps(design, ensure_ascii=False), encoding="utf-8")
        (ws / "context.json").write_text(json.dumps(CONTEXT), encoding="utf-8")
        record = {"id": "OBS-1038027-COPY", "tc_ref": case["id"], "collection_state": "collected",
                  "action_sequence": [{"step": 1, "action": "click", "target": "#copy"},
                                      {"step": 2, "action": "click", "target": "#save-remark"}],
                  "observed": {"name": "新名称-副本", "remark": "原备注", "entries": ["列表", "复制"]},
                  "evidence_paths": ["evidence/obs.json"]}
        outcomes = {"id": record["id"], "hypothesis_outcome": "held", "evidence_grade": "E1",
                    "assertions": [{"check": checks[0], "actual": "新名称-副本", "matched": True},
                                   {"check": checks[1], "actual": "原备注", "matched": True}]}
        rec_path = ws / "collection.jsonl"
        rec_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        out_path = ws / "outcomes.jsonl"
        out_path.write_text(json.dumps(outcomes, ensure_ascii=False), encoding="utf-8")
        report, summary = c2l.adapt(ws, ws / "cases.json", rec_path, ws / "context.json",
                                    outcomes_path=out_path, round_id="R1")
        self.assertEqual(report["converted"], 1)
        self.assertEqual(summary["counts"]["PASS"], 1)
        finish = [e for e in el.read_events(ws / "runs" / "R1") if e["kind"] == "FINISH"][-1]
        self.assertEqual([a["check"] for a in finish["assertions"]], checks)
        self.assertEqual([a["actual"] for a in finish["assertions"]], ["新名称-副本", "原备注"])

    def test_data_and_entry_combination_matrix_keeps_unobserved_not_defect(self):
        matrix = bk.combine_matrix(["中英文混合", "常用标点符号", "长名称"],
                                   ["列表", "复制", "统计", "导出"],
                                   {"中英文混合|列表": "PASS"})
        self.assertEqual(matrix["counts"]["total"], 12)
        self.assertEqual(matrix["counts"]["observed"], 1)
        self.assertEqual(matrix["counts"]["unobserved"], 11)
        self.assertEqual(len([r for r in matrix["rows"] if r["state"] == "未观察"]), 11)
        self.assertTrue([r for r in matrix["rows"] if r["priority"] == "high"])

    def test_1038027_is_marked_known_answer_regression_not_blind(self):
        samples = bf.read_samples(ROOT / "docs" / "samples" / "20261225" / "sample-groups.csv")
        row = next(item for item in samples if item["sample_id"] == "1038027")
        self.assertEqual(row["group"], "regression")
        self.assertTrue(row["known_answer"])
        self.assertEqual(row["status"], "ready")


if __name__ == "__main__":
    unittest.main()
