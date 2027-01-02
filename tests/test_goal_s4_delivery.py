"""LH-GOAL-REVIEW S4：实际模型回传入口（程序内决定是否扩读、单次最终正文、成本记账）。

覆盖：小页一次返回完整正文（复现历史 1238/24/1262 字节对照）、大页唯一可靠命中只返回
有定位的局部、必需全局断言一次返回全文、歧义/未命中/截断/否定断言覆盖不足不得判通过、
中文 UTF-8 边界、原件只读与路径限制、单正文约束、默认/诊断 CLI 入口、三阶段成本计数
（缺宿主用量 unavailable，缓存/推理不重复加总）。
"""
from __future__ import annotations

import hashlib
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
import hybrid_entry as he  # noqa: E402
import run_cost as rc  # noqa: E402


def _count_key(obj, key):
    if isinstance(obj, dict):
        return sum((1 if k == key else 0) + _count_key(v, key) for k, v in obj.items())
    if isinstance(obj, list):
        return sum(_count_key(item, key) for item in obj)
    return 0


def _small_page_1238():
    """构造与历史示例同量级的 1238 字节中文小页，首行为 24 字节 ASCII 行。"""
    lines = [
        "page=questionnaire_list\n",  # 24 字节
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


class _DeliveryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-s4-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()

    def write_snapshot(self, rel, text):
        path = self.evidence / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def big_page(self, target_line_no=2500, duplicate_lines=None):
        lines = [f"第 {i} 行 普通列表内容 {i % 7}\n" for i in range(1, 3001)]
        lines[target_line_no - 1] = "第 2500 行 唯一编号：Q-778899\n"
        for lineno in duplicate_lines or ():
            lines[lineno - 1] = "第 %d 行 重复目标 ABC\n" % lineno
        return "".join(lines)


class DeliveryDecisionTests(_DeliveryBase):
    def test_small_page_returns_full_body_once_and_exact_byte_delta(self):
        text = _small_page_1238()
        snap = self.write_snapshot("small.txt", text)
        raw_hash = hashlib.sha256(snap.read_bytes()).hexdigest()

        # 旧诊断流程：先 24 字节局部（未命中目标）再展开 1238 字节全文，两次正文合计 1262。
        old = he.expand_evidence(self.evidence, "small.txt", "row=Q-1002",
                                 partial_max_lines=1, partial_max_bytes=24)
        self.assertEqual(old["partial"]["output_bytes"], 24)
        self.assertNotEqual(old["partial"]["target_status"], "present")
        self.assertTrue(old["partial"]["needs_expand"])
        self.assertEqual(old["expanded"]["output_bytes"], 1238)
        old_two_bodies_bytes = old["partial"]["output_bytes"] + old["expanded"]["output_bytes"]
        self.assertEqual(old_two_bodies_bytes, 1262)

        delivery = ew.deliver_snapshot(
            str(self.evidence), "small.txt", targets=["row=Q-1002"],
            assertions=[{"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"}],
        )
        self.assertEqual(delivery["schema"], ew.DELIVERY_SCHEMA)
        self.assertEqual(delivery["decision"]["strategy"], "full_once")
        self.assertEqual(delivery["decision"]["reason"], "small_page_fits_budget")
        self.assertEqual(delivery["body"]["text"], text)
        self.assertEqual(delivery["body"]["returned_bytes"], 1238)
        self.assertEqual(delivery["body"]["returned_bytes"], len(delivery["body"]["text"].encode("utf-8")))
        self.assertEqual(delivery["decision"]["return_count"], 1)
        self.assertEqual(delivery["decision"]["body_copies"], 1)
        self.assertTrue(delivery["coverage"]["complete"])
        self.assertEqual(delivery["coverage"]["status"], "full")
        self.assertTrue(delivery["allowed_as_pass"])
        self.assertEqual(delivery["verdict"], "pass")
        self.assertFalse(delivery["needs_expand"])
        self.assertFalse(delivery["window_needs_expand"])
        # 新值：1262 字节/2 次且首局部未命中 -> 1238 字节/1 次且直接完整命中
        self.assertLess(delivery["body"]["returned_bytes"], old_two_bodies_bytes)
        self.assertEqual(_count_key(delivery, "text"), 1)
        encoded = json.dumps(delivery, ensure_ascii=False)
        self.assertEqual(encoded.count(json.dumps(text, ensure_ascii=False)[1:-1]), 1)
        # 原件只读落盘、指纹不变
        self.assertEqual(hashlib.sha256(snap.read_bytes()).hexdigest(), raw_hash)
        self.assertTrue(delivery["snapshot"]["on_disk"])
        self.assertTrue(delivery["snapshot"]["original_read_only"])
        self.assertEqual(delivery["snapshot"]["sha256"], raw_hash)

    def test_large_page_unique_reliable_hit_returns_located_partial_only(self):
        text = self.big_page()
        self.write_snapshot("big.txt", text)
        delivery = ew.deliver_snapshot(
            str(self.evidence), "big.txt", targets=["Q-778899"],
            assertions=[{"assertion_id": "A1", "kind": "presence", "target": "Q-778899"}],
        )
        self.assertEqual(delivery["decision"]["strategy"], "located_partial")
        self.assertEqual(delivery["decision"]["reason"], "unique_located_hit")
        self.assertEqual(delivery["body"]["text"], "第 2498 行 普通列表内容 6\n第 2499 行 普通列表内容 0\n"
                         "第 2500 行 唯一编号：Q-778899\n第 2501 行 普通列表内容 2\n第 2502 行 普通列表内容 3\n")
        self.assertEqual(delivery["body"]["line_range"], [2498, 2502])
        self.assertEqual(delivery["body"]["returned_bytes"], len(delivery["body"]["text"].encode("utf-8")))
        self.assertLess(delivery["body"]["returned_bytes"], delivery["snapshot"]["input_bytes"] // 100)
        self.assertNotIn("第 1 行 普通列表内容", delivery["body"]["text"])
        self.assertEqual(delivery["decision"]["return_count"], 1)
        self.assertEqual(delivery["decision"]["body_copies"], 1)
        self.assertEqual(_count_key(delivery, "text"), 1)
        self.assertEqual(delivery["verdict"], "pass")
        self.assertTrue(delivery["allowed_as_pass"])
        self.assertFalse(delivery["needs_expand"])
        self.assertTrue(delivery["window_needs_expand"])  # 窗口本身是局部，但已足够判定，不再让模型扩读
        self.assertEqual(delivery["targets"][0]["match_lines"], [2500])

    def test_required_global_returns_full_once_and_truncated_insufficient_not_pass(self):
        text = self.big_page()
        self.write_snapshot("big.txt", text)
        neg = {"assertion_id": "N1", "kind": "negative", "target": "阻断性错误"}
        full = ew.deliver_snapshot(str(self.evidence), "big.txt", assertions=[neg])
        self.assertEqual(full["decision"]["strategy"], "full_once")
        self.assertEqual(full["decision"]["reason"], "global_coverage_required")
        self.assertEqual(full["body"]["text"], text)
        self.assertEqual(full["body"]["returned_bytes"], len(text.encode("utf-8")))
        self.assertEqual(full["decision"]["return_count"], 1)
        self.assertTrue(full["coverage"]["complete"])
        self.assertEqual(full["verdict"], "pass")
        self.assertTrue(full["allowed_as_pass"])
        self.assertFalse(full["needs_expand"])
        self.assertEqual(_count_key(full, "text"), 1)

        # 显式字节预算不足 -> 截断，否定断言不得判通过
        truncated = ew.deliver_snapshot(str(self.evidence), "big.txt", assertions=[neg], max_bytes=200)
        self.assertEqual(truncated["decision"]["strategy"], "full_once")
        self.assertTrue(truncated["truncated"])
        self.assertLessEqual(truncated["body"]["returned_bytes"], 200)
        self.assertEqual(truncated["body"]["returned_bytes"],
                         len(truncated["body"]["text"].encode("utf-8")))
        self.assertEqual(truncated["verdict"], "not_proven")
        self.assertFalse(truncated["allowed_as_pass"])
        self.assertTrue(truncated["needs_expand"])
        self.assertIn("negative_requires_full_coverage",
                      [r["code"] for r in truncated["assertions"][0]["reasons"]])

        # 否定目标实际存在 -> 完整返回后判 fail，但仍是单次完整正文
        exists = ew.deliver_snapshot(
            str(self.evidence), "big.txt",
            assertions=[{"assertion_id": "N2", "kind": "negative", "target": "Q-778899"}])
        self.assertEqual(exists["verdict"], "fail")
        self.assertFalse(exists["allowed_as_pass"])
        self.assertEqual(exists["body"]["returned_bytes"], len(text.encode("utf-8")))
        self.assertFalse(exists["needs_expand"])

        # 全局数量断言同样必需完整覆盖，预算不足不得判通过
        count_trunc = ew.deliver_snapshot(
            str(self.evidence), "big.txt",
            assertions=[{"assertion_id": "G1", "kind": "global_count",
                         "target": "唯一编号", "expected_count": 1}], max_bytes=200)
        self.assertEqual(count_trunc["verdict"], "not_proven")
        self.assertFalse(count_trunc["allowed_as_pass"])

    def test_ambiguous_and_missing_target_never_pass(self):
        big = self.big_page(duplicate_lines=(100, 102))
        self.write_snapshot("dup.txt", big)
        dup = ew.deliver_snapshot(
            str(self.evidence), "dup.txt", targets=["重复目标 ABC"],
            assertions=[{"assertion_id": "A-DUP", "kind": "presence", "target": "重复目标 ABC"}])
        self.assertEqual(dup["decision"]["strategy"], "ambiguous")
        self.assertEqual(dup["decision"]["reason"], "target_ambiguous")
        self.assertEqual(dup["verdict"], "inconclusive")
        self.assertFalse(dup["allowed_as_pass"])
        self.assertFalse(dup["needs_expand"])
        self.assertEqual(dup["next_action"], "clarify_target_or_handoff_ai")
        self.assertEqual(dup["targets"][0]["match_lines"], [100, 102])
        self.assertEqual(_count_key(dup, "text"), 1)

        # 重复对象相隔很远导致窗口被截断时同样不得判通过，且不诱导再次扩读
        self.write_snapshot("dup_far.txt", self.big_page(duplicate_lines=(100, 2000)))
        far_dup = ew.deliver_snapshot(
            str(self.evidence), "dup_far.txt", targets=["重复目标 ABC"],
            assertions=[{"assertion_id": "A-FAR", "kind": "presence", "target": "重复目标 ABC"}])
        self.assertEqual(far_dup["decision"]["strategy"], "ambiguous")
        self.assertFalse(far_dup["allowed_as_pass"])
        self.assertNotEqual(far_dup["verdict"], "pass")
        self.assertFalse(far_dup["needs_expand"])

        self.write_snapshot("small_dup.txt", "标题\n重复目标 ABC\n中间\n重复目标 ABC 再次出现\n结尾\n")
        small_dup = ew.deliver_snapshot(
            str(self.evidence), "small_dup.txt", targets=["重复目标 ABC"],
            assertions=[{"assertion_id": "A-SDUP", "kind": "presence", "target": "重复目标 ABC"}])
        # 小页窗口完整返回，但重复目标仍不得判通过
        self.assertEqual(small_dup["decision"]["strategy"], "full_once")
        self.assertTrue(small_dup["coverage"]["complete"])
        self.assertEqual(small_dup["verdict"], "inconclusive")
        self.assertFalse(small_dup["allowed_as_pass"])

        miss = ew.deliver_snapshot(
            str(self.evidence), "dup.txt", targets=["不存在的目标"],
            assertions=[{"assertion_id": "A-MISS", "kind": "presence", "target": "不存在的目标"}])
        self.assertEqual(miss["decision"]["strategy"], "missing")
        self.assertEqual(miss["decision"]["reason"], "target_missing")
        self.assertEqual(miss["verdict"], "not_proven")
        self.assertFalse(miss["allowed_as_pass"])
        self.assertEqual(miss["body"]["text"], "")
        self.assertEqual(miss["body"]["returned_bytes"], 0)
        self.assertTrue(miss["needs_expand"])

        # 小页完整未命中：presence 判 fail（不是 pass）
        self.write_snapshot("small_miss.txt", "第一行\n第二行\n")
        small_miss = ew.deliver_snapshot(
            str(self.evidence), "small_miss.txt", targets=["不存在"],
            assertions=[{"assertion_id": "A-SM", "kind": "presence", "target": "不存在"}])
        self.assertEqual(small_miss["decision"]["strategy"], "full_once")
        self.assertEqual(small_miss["verdict"], "fail")
        self.assertFalse(small_miss["allowed_as_pass"])

    def test_truncated_chinese_and_presence_cannot_pass(self):
        self.write_snapshot("cn.txt", "中文中文中文\n")
        delivery = ew.deliver_snapshot(
            str(self.evidence), "cn.txt", targets=["中文"], max_bytes=10,
            assertions=[{"assertion_id": "A-CN", "kind": "presence", "target": "中文"}])
        self.assertEqual(delivery["decision"]["strategy"], "truncated")
        self.assertEqual(delivery["decision"]["reason"], "window_truncated")
        self.assertEqual(delivery["body"]["text"], "中文中")
        self.assertEqual(delivery["body"]["returned_bytes"], 9)
        self.assertEqual(delivery["body"]["returned_bytes"],
                         len(delivery["body"]["text"].encode("utf-8")))
        self.assertTrue(delivery["truncated"])
        self.assertTrue(delivery["truncation"]["by_bytes"])
        self.assertTrue(delivery["truncation"]["partial_last_line"])
        self.assertEqual(delivery["verdict"], "not_proven")
        self.assertFalse(delivery["allowed_as_pass"])
        self.assertTrue(delivery["needs_expand"])
        self.assertEqual(delivery["targets"][0]["status"], "present")

        # 小页默认预算下中文完整返回一次，声明出现次数可核对
        self.write_snapshot("cn_full.txt", "标题\n中文目标：订单 123\n页脚\n")
        full = ew.deliver_snapshot(
            str(self.evidence), "cn_full.txt", targets=["中文目标"],
            assertions=[{"assertion_id": "A-CNF", "kind": "presence", "target": "中文目标"}])
        self.assertEqual(full["decision"]["strategy"], "full_once")
        self.assertEqual(full["body"]["returned_bytes"],
                         len("标题\n中文目标：订单 123\n页脚\n".encode("utf-8")))
        self.assertEqual(full["verdict"], "pass")
        self.assertTrue(full["allowed_as_pass"])

    def test_path_restricted_and_original_read_only(self):
        self.write_snapshot("ok.txt", "甲\n乙\n")
        (self.root / "outside.txt").write_bytes("外部秘密\n".encode("utf-8"))
        for rel in ("../outside.txt", str((self.root / "outside.txt").resolve()), "", "missing.txt"):
            with self.subTest(rel=rel):
                with self.assertRaises(ValueError):
                    ew.deliver_snapshot(str(self.evidence), rel, targets=["甲"])
        before = {p.name: p.read_bytes() for p in self.evidence.iterdir()}
        ew.deliver_snapshot(str(self.evidence), "ok.txt", targets=["甲"])
        after = {p.name: p.read_bytes() for p in self.evidence.iterdir()}
        self.assertEqual(before, after)


class DeliveryCostTests(_DeliveryBase):
    def test_cost_record_accounting_without_host_usage_is_unavailable(self):
        text = _small_page_1238()
        self.write_snapshot("small.txt", text)
        delivery = ew.deliver_snapshot(
            str(self.evidence), "small.txt", targets=["row=Q-1002"],
            assertions=[{"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"}],
        )
        record = ew.build_delivery_cost_record(delivery, run_id="R1", record_id="EWD-1", phase="execute")
        self.assertEqual(record["returned_bytes"], 1238)
        self.assertEqual(record["tool_calls"], 1)
        self.assertEqual(record["repeated_bytes"], 0)
        self.assertEqual(record["phase"], "execute")
        self.assertEqual(record["measurement_source"], "evidence_window_delivery")
        self.assertIsNone(record["input_tokens"])
        self.assertIsNone(record["output_tokens"])

        phases = rc.summarize_phases([
            record,
            ew.build_delivery_cost_record(delivery, run_id="R1", record_id="EWD-P", phase="plan"),
            ew.build_delivery_cost_record(delivery, run_id="R1", record_id="EWD-A", phase="adjudicate"),
        ])
        for name in ("plan", "execute", "adjudicate"):
            phase = phases["phases"][name]
            self.assertEqual(phase["completeness"], "unavailable")
            self.assertIsNone(phase["tokens"]["total_measured"])
            self.assertEqual(phase["tokens"]["measurement_kind"], "unavailable")
            self.assertEqual(phase["counters"]["returned_bytes"]["measured"], 1238)
            self.assertEqual(phase["counters"]["returned_bytes"]["completeness"], "complete")
            self.assertEqual(phase["counters"]["tool_calls"]["measured"], 1)
        self.assertEqual(phases["totals"]["counters"]["returned_bytes"]["measured"], 3714)
        self.assertEqual(phases["totals"]["counters"]["tool_calls"]["measured"], 3)
        legacy = rc.summarize([record])
        self.assertEqual(legacy["runs"]["R1"]["counters"]["returned_bytes"], 1238)
        self.assertEqual(legacy["runs"]["R1"]["counters"]["tool_calls"], 1)
        self.assertIsNone(legacy["runs"]["R1"]["tokens"]["total_measured"])
        self.assertEqual(legacy["runs"]["R1"]["tokens"]["measurement_kind"], "unavailable")

    def test_host_usage_cached_and_reasoning_not_double_added(self):
        self.write_snapshot("small.txt", "甲\n乙\n")
        delivery = ew.deliver_snapshot(str(self.evidence), "small.txt", targets=["甲"])
        usage = {"input_tokens": 1000, "output_tokens": 200,
                 "cached_tokens": 600, "reasoning_tokens": 50, "actual_cost": 0.1}
        record = ew.build_delivery_cost_record(
            delivery, run_id="R2", record_id="EWD-U1", phase="execute", host_usage=usage)
        self.assertEqual(record["input_tokens"], 1000)
        self.assertEqual(record["cached_tokens"], 600)
        phases = rc.summarize_phases([record])
        execute = phases["phases"]["execute"]
        self.assertEqual(execute["completeness"], "complete")
        self.assertEqual(execute["tokens"]["total_measured"], 1200)  # 不是 1000+200+600+50
        self.assertEqual(execute["tokens"]["cached_tokens"]["measured"], 600)
        self.assertFalse(execute["tokens"]["cached_tokens"]["additive"])
        self.assertEqual(execute["tokens"]["reasoning_tokens"]["measured"], 50)
        self.assertFalse(execute["tokens"]["reasoning_tokens"]["additive"])
        self.assertAlmostEqual(execute["cost"]["actual_cost"], 0.1)
        self.assertEqual(execute["counters"]["returned_bytes"]["measured"], delivery["body"]["returned_bytes"])
        legacy = rc.summarize([record])
        self.assertEqual(legacy["runs"]["R2"]["tokens"]["total_measured"], 1200)
        self.assertEqual(legacy["runs"]["R2"]["counters"]["returned_bytes"],
                         delivery["body"]["returned_bytes"])
        with self.assertRaises(ValueError):
            ew.build_delivery_cost_record(
                delivery, run_id="R2", host_usage={"input_tokens": -1})
        # total_tokens 只是 input/output 汇总别名：接受但不落盘、不参与加总
        total_only = ew.build_delivery_cost_record(
            delivery, run_id="R2", record_id="EWD-T", host_usage={"total_tokens": 1200})
        self.assertIsNone(total_only["input_tokens"])
        self.assertIsNone(total_only["output_tokens"])
        total_phase = rc.summarize_phases([total_only])["phases"]["execute"]
        self.assertEqual(total_phase["tokens"]["measurement_kind"], "unavailable")
        self.assertIsNone(total_phase["tokens"]["total_measured"])
        both = ew.build_delivery_cost_record(
            delivery, run_id="R2", record_id="EWD-T2",
            host_usage={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})
        self.assertEqual(rc.summarize_phases([both])["phases"]["execute"]["tokens"]["total_measured"], 120)
        with self.assertRaises(ValueError):
            ew.build_delivery_cost_record(delivery, run_id="R2", host_usage={"bogus_tokens": 1})


class DeliveryCliTests(_DeliveryBase):
    def _env(self):
        env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PATH": str(Path(sys.executable).parent)}
        return env

    def test_evidence_window_deliver_cli_single_body_and_phase_cost(self):
        text = _small_page_1238()
        self.write_snapshot("small.txt", text)
        cost_jsonl = self.root / "out" / "cost.jsonl"
        out_json = self.root / "out" / "delivery.json"
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "evidence_window.py"), "deliver",
             "--evidence-dir", str(self.evidence), "--path", "small.txt",
             "--target", "row=Q-1002",
             "--assertion", json.dumps({"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"}),
             "--run-id", "R3", "--record-id", "EWD-CLI-1", "--phase", "execute",
             "--cost-records", str(cost_jsonl), "--out", str(out_json)],
            capture_output=True, text=True, encoding="utf-8", env=self._env(), cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload, json.loads(out_json.read_text(encoding="utf-8")))
        self.assertEqual(payload["body"]["returned_bytes"], 1238)
        self.assertEqual(payload["decision"]["strategy"], "full_once")
        self.assertEqual(payload["verdict"], "pass")
        self.assertEqual(proc.stdout.count(json.dumps(text, ensure_ascii=False)[1:-1]), 1)
        self.assertEqual(_count_key(payload, "text"), 1)
        lines = [json.loads(line) for line in cost_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["returned_bytes"], 1238)
        self.assertEqual(lines[0]["tool_calls"], 1)
        # 既有三阶段成本入口可直接消费
        phase_proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "run_cost.py"), "phases", "--records", str(cost_jsonl)],
            capture_output=True, text=True, encoding="utf-8", env=self._env(), cwd=str(ROOT),
        )
        self.assertEqual(phase_proc.returncode, 0, phase_proc.stderr)
        phases = json.loads(phase_proc.stdout)
        execute = phases["phases"]["execute"]
        self.assertEqual(execute["counters"]["returned_bytes"]["measured"], 1238)
        self.assertEqual(execute["counters"]["tool_calls"]["measured"], 1)
        self.assertEqual(execute["tokens"]["measurement_kind"], "unavailable")
        self.assertIsNone(execute["tokens"]["total_measured"])

    def test_hybrid_entry_evidence_default_single_body_and_diagnostic_preserved(self):
        self.write_snapshot("01-open-list.txt", _small_page_1238())
        assertion = json.dumps({"assertion_id": "A1", "kind": "presence", "target": "row=Q-1002"})
        normal = subprocess.run(
            [sys.executable, str(SCRIPTS / "hybrid_entry.py"), "evidence",
             "--trace-dir", str(self.root), "--step", "01-open-list",
             "--target", "row=Q-1002", "--assertion", assertion],
            capture_output=True, text=True, encoding="utf-8", env=self._env(), cwd=str(ROOT),
        )
        self.assertEqual(normal.returncode, 0, normal.stderr)
        payload = json.loads(normal.stdout)
        self.assertEqual(payload["schema"], ew.DELIVERY_SCHEMA)
        self.assertEqual(payload["decision"]["strategy"], "full_once")
        self.assertEqual(payload["body"]["returned_bytes"], 1238)
        self.assertEqual(payload["verdict"], "pass")
        self.assertEqual(_count_key(payload, "text"), 1)
        self.assertNotIn("byte_comparison", payload)

        diagnostic = subprocess.run(
            [sys.executable, str(SCRIPTS / "hybrid_entry.py"), "evidence",
             "--trace-dir", str(self.root), "--step", "01-open-list",
             "--target", "row=Q-1002", "--diagnostic"],
            capture_output=True, text=True, encoding="utf-8", env=self._env(), cwd=str(ROOT),
        )
        self.assertEqual(diagnostic.returncode, 0, diagnostic.stderr)
        old = json.loads(diagnostic.stdout)
        self.assertEqual(old["schema"], he.EVIDENCE_COMPARE_SCHEMA)
        self.assertEqual(old["full"]["output_bytes"], 1238)
        self.assertEqual(old["partial"]["output_bytes"], 24)
        self.assertFalse(old["model_usage"]["available"])
        self.assertEqual(_count_key(old, "text"), 0)
        # 原诊断模式只给字节视图，不把正文回送给模型
        self.assertNotIn("row=Q-1002 | name=目标问卷", diagnostic.stdout)
        self.assertNotIn("说明：中文页脚与筛选提示", diagnostic.stdout)


if __name__ == "__main__":
    unittest.main()
