"""LH-GOAL-REVIEW S4b：精简模型输出（--compact）首选示例、真实 stdout 总字节与风险保留。

覆盖：小页 1,238 字节正文 CLI 完整模式与 --compact 的真实 stdout 总字节对照、正文仅一次、
来源指纹/定位范围/覆盖截断/结论/是否可通过/是否扩读/必要理由、完整 JSON 与 --out 合同保留、
歧义与截断不误通过且风险不省略、无宿主 usage 不虚报 Token/费用（有 usage 才记实测）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import evidence_window as ew  # noqa: E402


def _count_key(obj, key):
    if isinstance(obj, dict):
        return sum((1 if k == key else 0) + _count_key(v, key) for k, v in obj.items())
    if isinstance(obj, list):
        return sum(_count_key(item, key) for item in obj)
    return 0


def _small_page_1238():
    lines = [
        "page=questionnaire_list\n",
        "row=Q-1002 | name=目标问卷 | status=已发布 | 关联目标=项目乙\n",
        "row=Q-1001 | name=同名问卷 | status=已发布 | 关联目标=项目甲\n",
        "说明：中文页脚与筛选提示\n",
    ]
    text = "".join(lines)
    remaining = 1238 - len(text.encode("utf-8"))
    assert remaining > 0, remaining
    text += "note=" + ("x" * (remaining - len("note=\n"))) + "\n"
    assert len(text.encode("utf-8")) == 1238
    return text


class _CompactBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-s4b-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()

    def write_snapshot(self, rel, text):
        path = self.evidence / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def _env(self):
        return {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                "PATH": str(Path(sys.executable).parent)}

    def _run(self, script, args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / script), *args],
            capture_output=True, text=True, encoding="utf-8", env=self._env(), cwd=str(ROOT),
        )

    def big_page(self, duplicate_lines=None):
        lines = [f"第 {i} 行 普通列表内容 {i % 7}\n" for i in range(1, 3001)]
        lines[2499] = "第 2500 行 唯一编号：Q-778899\n"
        for lineno in duplicate_lines or ():
            lines[lineno - 1] = "第 %d 行 重复目标 ABC\n" % lineno
        return "".join(lines)


class CompactCliTests(_CompactBase):
    def test_evidence_window_deliver_compact_stdout_bytes_and_single_body(self):
        text = _small_page_1238()
        snap = self.write_snapshot("small.txt", text)
        assertion = json.dumps({"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"})
        base_args = ["deliver", "--evidence-dir", str(self.evidence), "--path", "small.txt",
                     "--target", "row=Q-1002", "--assertion", assertion]

        full = self._run("evidence_window.py", base_args)
        self.assertEqual(full.returncode, 0, full.stderr)
        full_bytes = len(full.stdout.encode("utf-8"))
        full_payload = json.loads(full.stdout)
        self.assertEqual(full_payload["schema"], ew.DELIVERY_SCHEMA)
        self.assertGreater(full_bytes, 4000)  # 基线：默认完整诊断 stdout 约 4999 字节

        out_json = self.root / "out" / "delivery.json"
        cost_jsonl = self.root / "out" / "cost.jsonl"
        compact_proc = self._run("evidence_window.py", base_args + [
            "--compact", "--run-id", "R4B", "--record-id", "EWD-4B-1", "--phase", "execute",
            "--cost-records", str(cost_jsonl), "--out", str(out_json),
        ])
        self.assertEqual(compact_proc.returncode, 0, compact_proc.stderr)
        compact_bytes = len(compact_proc.stdout.encode("utf-8"))
        compact = json.loads(compact_proc.stdout)
        self.assertEqual(compact["schema"], ew.COMPACT_SCHEMA)
        self.assertLess(compact_bytes, full_bytes)
        self.assertLess(compact_bytes, 1238 + 1200)
        self.assertLess(compact_bytes, full_bytes * 0.55)

        # 仅一次正文；stdout 与解析结果里正文只出现一次
        self.assertEqual(compact["body"], text)
        self.assertEqual(compact["body"].encode("utf-8").__len__(), 1238)
        self.assertEqual(compact_proc.stdout.count(json.dumps(text, ensure_ascii=False)[1:-1]), 1)
        self.assertEqual(compact_proc.stdout.count("说明：中文页脚与筛选提示"), 1)
        self.assertEqual(_count_key(compact, "text"), 0)
        self.assertEqual(_count_key(compact, "body"), 1)

        # 来源指纹、定位范围、覆盖/截断、结论、是否可通过、是否扩读、必要理由
        self.assertEqual(compact["source"]["sha256"], full_payload["snapshot"]["sha256"])
        self.assertEqual(compact["source"]["path"], "small.txt")
        self.assertEqual(compact["source"]["input_bytes"], 1238)
        self.assertTrue(compact["source"]["on_disk"])
        self.assertTrue(compact["source"]["original_read_only"])
        self.assertEqual(compact["located"]["line_range"], [1, full_payload["body"]["line_range"][1]])
        self.assertEqual(compact["located"]["line_range"], full_payload["body"]["line_range"])
        self.assertEqual(compact["coverage"]["status"], "full")
        self.assertTrue(compact["coverage"]["complete"])
        self.assertFalse(compact["truncated"])
        self.assertEqual(compact["verdict"], "pass")
        self.assertTrue(compact["allowed_as_pass"])
        self.assertFalse(compact["needs_expand"])
        self.assertEqual(compact["decision"]["strategy"], "full_once")
        self.assertEqual(compact["decision"]["reason"], "small_page_fits_budget")
        self.assertEqual(compact["decision"]["return_count"], 1)
        self.assertEqual(compact["next_action"], "none")
        self.assertEqual(compact["accounting"]["returned_bytes"], 1238)
        self.assertEqual(compact["accounting"]["tool_calls"], 1)
        self.assertEqual(compact["accounting"]["repeated_bytes"], 0)

        # 无模型用量不虚报
        self.assertFalse(compact["model_usage"]["available"])
        self.assertNotIn("input_tokens", compact["model_usage"])
        self.assertNotIn("output_tokens", compact["model_usage"])
        self.assertNotIn("actual_cost", compact["model_usage"])
        self.assertNotIn("input_tokens", compact)
        self.assertNotIn("total_tokens", compact)

        # 完整 JSON 与 --out 合同保留：--out 落盘完整投递 JSON，成本仍按完整投递记账
        out_payload = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(out_payload["schema"], ew.DELIVERY_SCHEMA)
        self.assertEqual(out_payload["body"]["text"], text)
        self.assertEqual(out_payload["body"]["returned_bytes"], 1238)
        self.assertIn("rules", out_payload)
        self.assertEqual(out_payload["assertions"][0]["verdict"], "pass")
        lines = [json.loads(line) for line in cost_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["returned_bytes"], 1238)
        self.assertEqual(lines[0]["tool_calls"], 1)
        self.assertIsNone(lines[0]["input_tokens"])
        self.assertEqual(snap.read_bytes().decode("utf-8"), text)

    def test_hybrid_entry_evidence_compact_and_default_full_preserved(self):
        self.write_snapshot("01-open-list.txt", _small_page_1238())
        assertion = json.dumps({"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"})
        base = ["evidence", "--trace-dir", str(self.root), "--step", "01-open-list",
                "--target", "row=Q-1002", "--assertion", assertion]
        full = self._run("hybrid_entry.py", base)
        self.assertEqual(full.returncode, 0, full.stderr)
        full_payload = json.loads(full.stdout)
        self.assertEqual(full_payload["schema"], ew.DELIVERY_SCHEMA)
        self.assertIn("rules", full_payload)
        self.assertIn("query", full_payload)

        compact_proc = self._run("hybrid_entry.py", base + ["--compact"])
        self.assertEqual(compact_proc.returncode, 0, compact_proc.stderr)
        compact = json.loads(compact_proc.stdout)
        self.assertEqual(compact["schema"], ew.COMPACT_SCHEMA)
        self.assertLess(len(compact_proc.stdout.encode("utf-8")), 1238 + 1200)
        self.assertLess(len(compact_proc.stdout.encode("utf-8")),
                        len(full.stdout.encode("utf-8")) * 0.55)
        self.assertEqual(compact["body"], full_payload["body"]["text"])
        self.assertEqual(compact_proc.stdout.count(json.dumps(full_payload["body"]["text"],
                                                               ensure_ascii=False)[1:-1]), 1)
        self.assertEqual(compact["verdict"], "pass")
        self.assertTrue(compact["allowed_as_pass"])
        self.assertFalse(compact["needs_expand"])
        self.assertFalse(compact["model_usage"]["available"])

        # --compact 与 --diagnostic 互斥
        clash = self._run("hybrid_entry.py", base + ["--compact", "--diagnostic"])
        self.assertNotEqual(clash.returncode, 0)

    def test_compact_ambiguous_target_keeps_risk_not_pass(self):
        self.write_snapshot("dup.txt", self.big_page(duplicate_lines=(100, 102)))
        assertion = json.dumps({"assertion_id": "A-DUP", "kind": "presence", "target": "重复目标 ABC"})
        proc = self._run("evidence_window.py", [
            "deliver", "--evidence-dir", str(self.evidence), "--path", "dup.txt",
            "--target", "重复目标 ABC", "--assertion", assertion, "--compact",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        compact = json.loads(proc.stdout)
        self.assertEqual(compact["decision"]["strategy"], "ambiguous")
        self.assertEqual(compact["verdict"], "inconclusive")
        self.assertFalse(compact["allowed_as_pass"])
        self.assertFalse(compact["needs_expand"])
        self.assertEqual(compact["next_action"], "clarify_target_or_handoff_ai")
        self.assertEqual(compact["targets"][0]["status"], "ambiguous")
        self.assertEqual(compact["targets"][0]["match_count"], 2)
        self.assertEqual(compact["targets"][0]["match_lines"], [100, 102])
        risks_text = json.dumps(compact["risks"], ensure_ascii=False)
        self.assertIn("target_ambiguous", risks_text)
        self.assertIn("inconclusive", risks_text)
        self.assertEqual(_count_key(compact, "body"), 1)

    def test_compact_truncation_keeps_risk_not_pass(self):
        self.write_snapshot("big.txt", self.big_page())
        neg = json.dumps({"assertion_id": "N1", "kind": "negative", "target": "阻断性错误"})
        proc = self._run("evidence_window.py", [
            "deliver", "--evidence-dir", str(self.evidence), "--path", "big.txt",
            "--assertion", neg, "--max-bytes", "200", "--compact",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        compact = json.loads(proc.stdout)
        self.assertTrue(compact["truncated"])
        self.assertEqual(compact["decision"]["strategy"], "full_once")
        self.assertEqual(compact["verdict"], "not_proven")
        self.assertFalse(compact["allowed_as_pass"])
        self.assertTrue(compact["needs_expand"])
        self.assertLessEqual(compact["accounting"]["returned_bytes"], 200)
        self.assertTrue(compact["truncation"]["by_bytes"])
        self.assertIn("negative_requires_full_coverage",
                      [r["code"] for r in compact["assertions"][0]["reasons"]])
        codes = json.dumps(compact["risks"], ensure_ascii=False)
        self.assertIn("negative_requires_full_coverage", codes)
        self.assertIn("window_truncated", codes)
        self.assertNotEqual(compact["verdict"], "pass")

        # 中文截断：保留风险与 9 字节合法边界
        self.write_snapshot("cn.txt", "中文中文中文\n")
        cn = self._run("evidence_window.py", [
            "deliver", "--evidence-dir", str(self.evidence), "--path", "cn.txt",
            "--target", "中文", "--max-bytes", "10", "--compact",
            "--assertion", json.dumps({"assertion_id": "A-CN", "kind": "presence", "target": "中文"}),
        ])
        self.assertEqual(cn.returncode, 0, cn.stderr)
        cn_compact = json.loads(cn.stdout)
        self.assertEqual(cn_compact["body"], "中文中")
        self.assertEqual(cn_compact["accounting"]["returned_bytes"], 9)
        self.assertTrue(cn_compact["truncated"])
        self.assertEqual(cn_compact["verdict"], "not_proven")
        self.assertFalse(cn_compact["allowed_as_pass"])
        self.assertTrue(cn_compact["needs_expand"])
        self.assertIn("window_truncated", json.dumps(cn_compact["risks"], ensure_ascii=False))


class CompactUnitTests(_CompactBase):
    def test_compact_with_host_usage_reports_measured_values(self):
        text = _small_page_1238()
        self.write_snapshot("small.txt", text)
        delivery = ew.deliver_snapshot(
            str(self.evidence), "small.txt", targets=["row=Q-1002"],
            assertions=[{"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"}],
        )
        compact = ew.compact_delivery(delivery)
        self.assertEqual(compact["schema"], ew.COMPACT_SCHEMA)
        self.assertFalse(compact["model_usage"]["available"])
        usage = {"input_tokens": 1000, "output_tokens": 200,
                 "cached_tokens": 600, "reasoning_tokens": 50, "actual_cost": 0.1}
        with_usage = ew.compact_delivery(delivery, host_usage=usage)
        mu = with_usage["model_usage"]
        self.assertTrue(mu["available"])
        self.assertEqual(mu["input_tokens"], 1000)
        self.assertEqual(mu["output_tokens"], 200)
        self.assertEqual(mu["total_measured"], 1200)
        self.assertEqual(mu["cached_tokens"], 600)
        self.assertFalse(mu["cached_additive"])
        self.assertEqual(mu["reasoning_tokens"], 50)
        self.assertFalse(mu["reasoning_additive"])
        self.assertAlmostEqual(mu["actual_cost"], 0.1)
        # 不双算、不改变正文与字节计数
        self.assertEqual(with_usage["body"], text)
        self.assertEqual(with_usage["accounting"]["returned_bytes"], 1238)
        # 未知 usage 字段拒绝，避免虚报
        with self.assertRaises(ValueError):
            ew.compact_delivery(delivery, host_usage={"bogus_tokens": 1})
        # 非投递产物拒绝
        with self.assertRaises(ValueError):
            ew.compact_delivery({"schema": "other"})


if __name__ == "__main__":
    unittest.main()
