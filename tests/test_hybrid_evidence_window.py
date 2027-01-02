"""LH-HYBRID-01 S2：证据窗口（已脱敏本地文本快照 → 带来源的小窗口）。

覆盖：中文 UTF-8 字节、大页小窗口、截断/partial/完整覆盖、重复目标歧义、目标缺失、
负向/全局/跨区断言不得据局部窗口判通过、首败保留、路径限制在证据目录内、
与 run_cost 成本计数联动、CLI 实际入口与浏览器规范接入。
"""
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
import run_cost as rc  # noqa: E402

SCRIPT = SCRIPTS / "evidence_window.py"


class _TempEvidenceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-ew-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()

    def write_snapshot(self, rel, text):
        path = self.evidence / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path


class EvidenceWindowCoreTests(_TempEvidenceBase):
    def test_chinese_utf8_bytes_fingerprint_and_full_line_range(self):
        text = "第一行：普通文本\n中文目标：订单 123\n第三行\n"
        path = self.write_snapshot("snap.txt", text)
        raw = path.read_bytes()
        win = ew.build_window(str(self.evidence), "snap.txt", targets=["中文目标"], context_lines=0)

        self.assertEqual(win["schema"], "evidence-window/1")
        self.assertEqual(win["snapshot"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(win["snapshot"]["input_bytes"], len(raw))
        self.assertEqual(win["snapshot"]["total_lines"], 3)
        self.assertEqual(win["start_line"], 2)
        self.assertEqual(win["end_line"], 2)
        self.assertEqual(win["lines_delivered"], 1)
        self.assertEqual(win["text"], "中文目标：订单 123\n")
        expected_out = len("中文目标：订单 123\n".encode("utf-8"))
        self.assertEqual(win["output_bytes"], expected_out)
        self.assertGreater(win["output_bytes"], len(win["text"]))  # 字节不是字符数
        self.assertEqual(win["coverage"]["status"], "partial")
        self.assertFalse(win["coverage"]["complete"])
        self.assertFalse(win["truncated"])
        target = win["targets"][0]
        self.assertEqual(target["status"], "present")
        self.assertEqual(target["match_lines"], [2])
        self.assertEqual(target["match_count"], 1)
        self.assertTrue(target["delivered"])
        self.assertTrue(win["needs_expand"])  # 局部窗口，整体未完整覆盖
        self.assertIn("partial_window", [r["code"] for r in win["expand_reasons"]])

    def test_large_page_small_window_truncated_and_expand_reason(self):
        lines = [f"第 {i} 行 普通列表内容 {i % 7}\n" for i in range(1, 3001)]
        lines[2499] = "第 2500 行 唯一编号：Q-778899\n"
        text = "".join(lines)
        self.write_snapshot("big.txt", text)

        win = ew.build_window(
            str(self.evidence), "big.txt", targets=["Q-778899"],
            context_lines=3, max_lines=4, max_bytes=400,
        )
        self.assertEqual(win["snapshot"]["input_bytes"], len(text.encode("utf-8")))
        self.assertEqual(win["snapshot"]["total_lines"], 3000)
        self.assertLessEqual(win["output_bytes"], 400)
        self.assertLess(win["output_bytes"], win["snapshot"]["input_bytes"] // 20)
        self.assertEqual(win["requested_line_range"], [2497, 2503])
        self.assertEqual(win["start_line"], 2497)
        self.assertEqual(win["end_line"], 2500)
        self.assertEqual(win["lines_delivered"], 4)
        self.assertTrue(win["truncated"])
        self.assertTrue(win["truncation"]["by_lines"])
        self.assertEqual(win["coverage"]["status"], "truncated")
        codes = [r["code"] for r in win["expand_reasons"]]
        self.assertIn("window_truncated", codes)
        self.assertIn("partial_window", codes)
        self.assertTrue(win["needs_expand"])
        self.assertEqual(win["targets"][0]["status"], "present")
        self.assertIn("Q-778899", win["text"])

        # 截断窗口即使目标已出现，存在性断言也不得直接判通过
        truncated_verdict = ew.evaluate_assertion(
            win, {"assertion_id": "A-TRUNC", "kind": "presence", "target": "Q-778899"})
        self.assertNotEqual(truncated_verdict["verdict"], "pass")
        self.assertFalse(truncated_verdict["allowed_as_pass"])
        self.assertEqual(truncated_verdict["verdict"], "not_proven")
        self.assertTrue(truncated_verdict["needs_expand"])

        # 足够大的窗口完整读出上下文后可判存在，输出仍远小于原件
        wide = ew.build_window(
            str(self.evidence), "big.txt", targets=["Q-778899"],
            context_lines=3, max_lines=10, max_bytes=1200,
        )
        self.assertFalse(wide["truncated"])
        self.assertFalse(wide["coverage"]["complete"])  # 只覆盖 7 行，不是全文
        self.assertEqual(wide["coverage"]["status"], "partial")
        ok = ew.evaluate_assertion(
            wide, {"assertion_id": "A-OK", "kind": "presence", "target": "Q-778899"})
        self.assertEqual(ok["verdict"], "pass")
        self.assertTrue(ok["allowed_as_pass"])

    def test_max_bytes_truncates_chinese_on_utf8_boundary(self):
        self.write_snapshot("one.txt", "中文中文中文\n")
        win = ew.build_window(str(self.evidence), "one.txt", start_line=1, end_line=1, max_bytes=10)
        self.assertLessEqual(win["output_bytes"], 10)
        self.assertEqual(win["text"], "中文中")  # 9 字节，完整字符，不截半个汉字
        self.assertEqual(win["output_bytes"], 9)
        self.assertTrue(win["partial_last_line"])
        self.assertTrue(win["truncated"])
        self.assertTrue(win["truncation"]["by_bytes"])
        self.assertEqual(win["coverage"]["status"], "truncated")
        self.assertIn("window_truncated", [r["code"] for r in win["expand_reasons"]])

    def test_duplicate_target_is_ambiguous_and_cannot_pass(self):
        self.write_snapshot("dup.txt", "标题\n重复目标 ABC\n中间\n重复目标 ABC 再次出现\n结尾\n")
        win = ew.build_window(
            str(self.evidence), "dup.txt", targets=["重复目标 ABC"],
            context_lines=1, max_lines=20, max_bytes=4000,
        )
        target = win["targets"][0]
        self.assertEqual(target["match_lines"], [2, 4])
        self.assertEqual(target["match_count"], 2)
        self.assertEqual(target["occurrences"], 2)
        self.assertEqual(target["status"], "ambiguous")
        self.assertTrue(target["delivered"])
        res = ew.evaluate_assertion(
            win, {"assertion_id": "A-DUP", "kind": "presence", "target": "重复目标 ABC"})
        self.assertEqual(res["verdict"], "inconclusive")
        self.assertFalse(res["allowed_as_pass"])
        self.assertIn("target_ambiguous", [r["code"] for r in res["reasons"]])

        # 即使完整读取全文，重复目标仍歧义，不得判通过
        full = ew.build_window(str(self.evidence), "dup.txt", start_line=1, end_line=5,
                               targets=["重复目标 ABC"])
        self.assertTrue(full["coverage"]["complete"])
        res_full = ew.evaluate_assertion(
            full, {"assertion_id": "A-DUP-FULL", "kind": "presence", "target": "重复目标 ABC"})
        self.assertEqual(res_full["verdict"], "inconclusive")
        self.assertFalse(res_full["allowed_as_pass"])

    def test_target_missing_partial_cannot_pass_full_can_fail(self):
        self.write_snapshot("miss.txt", "甲\n乙\n丙\n丁\n")
        partial = ew.build_window(
            str(self.evidence), "miss.txt", targets=["不存在的目标"],
            context_lines=1, max_lines=3, max_bytes=200,
        )
        self.assertEqual(partial["targets"][0]["status"], "missing")
        self.assertEqual(partial["lines_delivered"], 0)
        self.assertEqual(partial["output_bytes"], 0)
        self.assertFalse(partial["coverage"]["complete"])
        self.assertTrue(partial["needs_expand"])
        res_partial = ew.evaluate_assertion(
            partial, {"assertion_id": "A-MISS-P", "kind": "presence", "target": "不存在的目标"})
        self.assertEqual(res_partial["verdict"], "not_proven")
        self.assertFalse(res_partial["allowed_as_pass"])
        self.assertTrue(res_partial["needs_expand"])

        full = ew.build_window(str(self.evidence), "miss.txt", start_line=1, end_line=4,
                               targets=["不存在的目标"])
        self.assertTrue(full["coverage"]["complete"])
        res_full = ew.evaluate_assertion(
            full, {"assertion_id": "A-MISS-F", "kind": "presence", "target": "不存在的目标"})
        self.assertEqual(res_full["verdict"], "fail")
        self.assertTrue(res_full["needs_expand"] is False)

    def test_line_range_validation_rejects_out_of_bounds(self):
        self.write_snapshot("range.txt", "一\n二\n三\n")
        for kwargs in (
            {"start_line": 0, "end_line": 1},
            {"start_line": 1, "end_line": 4},
            {"start_line": 5, "end_line": 5},
            {"start_line": 3, "end_line": 2},
            {"start_line": -1, "end_line": 1},
            {"start_line": True, "end_line": 1},
            {"max_lines": 0},
            {"max_bytes": 0},
            {"max_lines": -3},
            {"context_lines": -1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    ew.build_window(str(self.evidence), "range.txt", **kwargs)
        with self.assertRaises(ValueError):
            ew.build_window(str(self.evidence), "range.txt", targets=[""], context_lines=0)

    def test_path_restricted_to_evidence_directory(self):
        self.write_snapshot("inside.txt", "证据目录内\n")
        self.write_snapshot("sub/nested.txt", "子目录内\n")
        (self.root / "outside.txt").write_bytes("目录外\n".encode("utf-8"))
        evil = self.root / "evidence_evil"
        evil.mkdir()
        (evil / "secret.txt").write_bytes("同前缀兄弟目录\n".encode("utf-8"))

        ok = ew.build_window(str(self.evidence), "sub/nested.txt", start_line=1, end_line=1)
        self.assertEqual(ok["snapshot"]["path"], "sub/nested.txt")
        self.assertEqual(ok["text"], "子目录内\n")

        attempts = [
            "../outside.txt",
            "sub/../../outside.txt",
            "sub/../inside.txt",
            str((self.root / "outside.txt").resolve()),
            "../evidence_evil/secret.txt",
            "",
            "missing.txt",
            "sub",
        ]
        for rel in attempts:
            with self.subTest(rel=rel):
                with self.assertRaises(ValueError):
                    ew.build_window(str(self.evidence), rel, start_line=1, end_line=1)

    def test_fingerprint_changes_when_snapshot_is_modified(self):
        path = self.write_snapshot("chg.txt", "第一版 内容\n")
        first = ew.build_window(str(self.evidence), "chg.txt", start_line=1, end_line=1)
        path.write_bytes("第二版 内容更长\n".encode("utf-8"))
        second = ew.build_window(str(self.evidence), "chg.txt", start_line=1, end_line=1)
        self.assertNotEqual(first["snapshot"]["sha256"], second["snapshot"]["sha256"])
        self.assertEqual(first["snapshot"]["input_bytes"], len("第一版 内容\n".encode("utf-8")))
        self.assertEqual(second["snapshot"]["input_bytes"], len("第二版 内容更长\n".encode("utf-8")))


class EvidenceWindowAssertionTests(_TempEvidenceBase):
    def test_negative_assertion_requires_full_coverage(self):
        self.write_snapshot("neg.txt", "订单列表\n提交按钮\n提示文案\n结束\n")
        targets = ["阻断性错误", "提交按钮"]
        partial = ew.build_window(str(self.evidence), "neg.txt", start_line=1, end_line=2,
                                  targets=targets)
        res = ew.evaluate_assertion(
            partial, {"assertion_id": "N1", "kind": "negative", "target": "阻断性错误"})
        self.assertEqual(res["verdict"], "not_proven")
        self.assertFalse(res["allowed_as_pass"])
        self.assertTrue(res["needs_expand"])
        self.assertIn("negative_requires_full_coverage",
                      [r["code"] for r in res["reasons"]])

        full = ew.build_window(str(self.evidence), "neg.txt", start_line=1, end_line=4,
                               targets=targets)
        ok = ew.evaluate_assertion(
            full, {"assertion_id": "N2", "kind": "negative", "target": "阻断性错误"})
        self.assertEqual(ok["verdict"], "pass")
        bad = ew.evaluate_assertion(
            full, {"assertion_id": "N3", "kind": "negative", "target": "提交按钮"})
        self.assertEqual(bad["verdict"], "fail")

    def test_global_count_requires_full_coverage(self):
        self.write_snapshot("count.txt", "项目：甲\n项目：乙\n项目：丙\n说明\n")
        partial = ew.build_window(str(self.evidence), "count.txt", start_line=1, end_line=2, targets=["项目："])
        res = ew.evaluate_assertion(
            partial, {"assertion_id": "G1", "kind": "global_count", "target": "项目：", "expected_count": 3})
        self.assertEqual(res["verdict"], "not_proven")
        self.assertFalse(res["allowed_as_pass"])
        self.assertIn("global_count_requires_full_coverage",
                      [r["code"] for r in res["reasons"]])

        full = ew.build_window(str(self.evidence), "count.txt", start_line=1, end_line=4, targets=["项目："])
        self.assertEqual(full["targets"][0]["occurrences"], 3)
        ok = ew.evaluate_assertion(
            full, {"assertion_id": "G2", "kind": "global_count", "target": "项目：", "expected_count": 3})
        self.assertEqual(ok["verdict"], "pass")
        bad = ew.evaluate_assertion(
            full, {"assertion_id": "G3", "kind": "global_count", "target": "项目：", "expected_count": 2})
        self.assertEqual(bad["verdict"], "fail")

    def test_cross_region_requires_full_coverage(self):
        text = "区域A：张三\n区域A说明\n" + "无关\n" * 6 + "区域B：张三\n区域B说明\n"
        self.write_snapshot("cross.txt", text)
        partial = ew.build_window(
            str(self.evidence), "cross.txt", start_line=1, end_line=6,
            targets=["区域A：张三", "区域B：张三"],
        )
        assertion = {
            "assertion_id": "X1", "kind": "cross_region",
            "regions": [
                {"target": "区域A：张三", "start_line": 1, "end_line": 2},
                {"target": "区域B：张三", "start_line": 9, "end_line": 10},
            ],
        }
        res = ew.evaluate_assertion(partial, assertion)
        self.assertEqual(res["verdict"], "not_proven")
        self.assertFalse(res["allowed_as_pass"])
        self.assertIn("cross_region_requires_full_coverage",
                      [r["code"] for r in res["reasons"]])

        full = ew.build_window(
            str(self.evidence), "cross.txt", start_line=1, end_line=10,
            targets=["区域A：张三", "区域B：张三"],
        )
        self.assertTrue(full["coverage"]["complete"])
        ok = ew.evaluate_assertion(full, dict(assertion, assertion_id="X2"))
        self.assertEqual(ok["verdict"], "pass")

        self.write_snapshot("cross_missing.txt", "区域A：张三\n区域A说明\n" + "无关\n" * 6 + "区域B：李四\n区域B说明\n")
        full2 = ew.build_window(
            str(self.evidence), "cross_missing.txt", start_line=1, end_line=10,
            targets=["区域A：张三", "区域B：张三"],
        )
        bad = ew.evaluate_assertion(full2, dict(assertion, assertion_id="X3"))
        self.assertEqual(bad["verdict"], "fail")

    def test_assertion_input_validation(self):
        self.write_snapshot("val.txt", "甲\n乙\n")
        win = ew.build_window(str(self.evidence), "val.txt", start_line=1, end_line=2, targets=["甲"])
        with self.assertRaises(ValueError):
            ew.evaluate_assertion(win, {"kind": "unknown_kind", "target": "甲"})
        with self.assertRaises(ValueError):
            ew.evaluate_assertion(win, {"kind": "presence", "target": "未请求的目标"})
        for bad in (
            {"kind": "global_count", "target": "甲"},
            {"kind": "global_count", "target": "甲", "expected_count": -1},
            {"kind": "global_count", "target": "甲", "expected_count": True},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ew.evaluate_assertion(win, bad)


class EvidenceWindowSessionTests(_TempEvidenceBase):
    def test_first_failure_preserved_after_later_pass_and_replay(self):
        self.write_snapshot("sess.txt", "登录成功\n欢迎 张三\n")
        full = ew.build_window(str(self.evidence), "sess.txt", start_line=1, end_line=2,
                               targets=["登录成功", "欢迎 张三"])
        session = ew.new_session(full)

        first = ew.record_assertion(
            session, full, {"assertion_id": "A1", "kind": "negative", "target": "登录成功"})
        self.assertEqual(first["result"]["verdict"], "fail")
        self.assertEqual(session["overall"], "fail")
        self.assertIsNotNone(session["first_failure"])
        self.assertEqual(session["first_failure"]["assertion_id"], "A1")

        second = ew.record_assertion(
            session, full, {"assertion_id": "A2", "kind": "presence", "target": "欢迎 张三"})
        self.assertEqual(second["result"]["verdict"], "pass")
        self.assertEqual(session["overall"], "fail")  # 后续通过不撤销首败
        self.assertEqual(session["first_failure"]["assertion_id"], "A1")
        self.assertEqual(session["passes_after_first_failure"], 1)

        # 同一断言 ID 重放不得择优覆盖首败
        replay = ew.record_assertion(
            session, full, {"assertion_id": "A1", "kind": "presence", "target": "登录成功"})
        self.assertTrue(replay["duplicate_ignored"])
        self.assertEqual(replay["result"]["verdict"], "pass")
        self.assertEqual(session["overall"], "fail")
        self.assertEqual(session["first_failure"]["assertion_id"], "A1")
        self.assertEqual(len(session["ignored_replays"]), 1)
        self.assertEqual([a["assertion_id"] for a in session["assertions"]], ["A1", "A2"])

        # 换了一份原件（指纹不同）的窗口不得写入原会话
        self.write_snapshot("sess.txt", "登录成功\n欢迎 李四\n")
        changed = ew.build_window(str(self.evidence), "sess.txt", start_line=1, end_line=2,
                                  targets=["登录成功"])
        with self.assertRaises(ValueError):
            ew.record_assertion(session, changed, {"assertion_id": "A3", "kind": "presence", "target": "登录成功"})

    def test_not_proven_keeps_overall_not_pass(self):
        self.write_snapshot("np.txt", "甲\n乙\n丙\n")
        partial = ew.build_window(str(self.evidence), "np.txt", targets=["甲", "不存在词"], context_lines=0)
        session = ew.new_session(partial)
        out = ew.record_assertion(session, partial, {"assertion_id": "P1", "kind": "presence", "target": "甲"})
        self.assertEqual(out["result"]["verdict"], "pass")
        self.assertEqual(session["overall"], "pass")
        out2 = ew.record_assertion(session, partial, {"assertion_id": "P2", "kind": "negative", "target": "不存在词"})
        self.assertEqual(out2["result"]["verdict"], "not_proven")
        self.assertEqual(session["overall"], "not_proven")
        self.assertIsNone(session["first_failure"])


class EvidenceWindowCliCostTests(_TempEvidenceBase):
    def test_cli_window_writes_report_and_run_cost_records(self):
        text = "第一行\n中文目标：订单 123\n第三行\n"
        self.write_snapshot("cli.txt", text)
        out_json = self.root / "out" / "window.json"
        cost_jsonl = self.root / "out" / "cost.jsonl"
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "window",
             "--evidence-dir", str(self.evidence), "--path", "cli.txt",
             "--target", "中文目标", "--context", "0",
             "--run-id", "R1", "--record-id", "EW-1", "--phase", "execute",
             "--cost-records", str(cost_jsonl), "--out", str(out_json)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        win = json.loads(proc.stdout)
        self.assertEqual(win, json.loads(out_json.read_text(encoding="utf-8")))
        self.assertEqual(win["output_bytes"], len("中文目标：订单 123\n".encode("utf-8")))
        self.assertEqual(win["snapshot"]["sha256"], hashlib.sha256(text.encode("utf-8")).hexdigest())

        lines = [json.loads(line) for line in cost_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        report = rc.summarize(lines)
        run = report["runs"]["R1"]
        self.assertEqual(run["records"], 1)
        self.assertEqual(run["counters"]["returned_bytes"], win["output_bytes"])
        self.assertEqual(run["counters"]["tool_calls"], 1)
        self.assertEqual(run["counters"]["page_observations"], 1)
        self.assertEqual(run["activities"], ["formal_execution"])
        self.assertIsNone(run["tokens"]["total_measured"])  # 不伪造 Token

    def test_cli_assert_session_preserves_first_failure(self):
        self.write_snapshot("sess.txt", "登录成功\n欢迎 张三\n")
        win_path = self.root / "win.json"
        session_path = self.root / "session.json"
        p1 = subprocess.run(
            [sys.executable, str(SCRIPT), "window", "--evidence-dir", str(self.evidence),
             "--path", "sess.txt", "--start-line", "1", "--end-line", "2",
             "--target", "登录成功", "--target", "欢迎 张三", "--out", str(win_path)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)

        a1 = subprocess.run(
            [sys.executable, str(SCRIPT), "assert", "--window", str(win_path),
             "--assertion", json.dumps({"assertion_id": "A1", "kind": "negative", "target": "登录成功"}),
             "--session", str(session_path)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(a1.returncode, 0, a1.stderr)
        r1 = json.loads(a1.stdout)
        self.assertEqual(r1["result"]["verdict"], "fail")
        self.assertEqual(r1["session"]["overall"], "fail")
        self.assertEqual(r1["session"]["first_failure"]["assertion_id"], "A1")

        a2 = subprocess.run(
            [sys.executable, str(SCRIPT), "assert", "--window", str(win_path),
             "--assertion", json.dumps({"assertion_id": "A2", "kind": "presence", "target": "欢迎 张三"}),
             "--session", str(session_path)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(a2.returncode, 0, a2.stderr)
        r2 = json.loads(a2.stdout)
        self.assertEqual(r2["result"]["verdict"], "pass")
        self.assertEqual(r2["session"]["overall"], "fail")
        self.assertEqual(r2["session"]["first_failure"]["assertion_id"], "A1")
        on_disk = json.loads(session_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["first_failure"]["assertion_id"], "A1")
        self.assertEqual(on_disk["overall"], "fail")

    def test_cli_errors_exit_2_without_writing_output(self):
        self.write_snapshot("ok.txt", "甲\n")
        (self.root / "outside.txt").write_bytes("外部\n".encode("utf-8"))
        bad_out = self.root / "bad.json"
        bad_cost = self.root / "bad.jsonl"
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "window", "--evidence-dir", str(self.evidence),
             "--path", "../outside.txt", "--out", str(bad_out), "--run-id", "R1",
             "--cost-records", str(bad_cost)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error", json.loads(proc.stderr))
        self.assertFalse(bad_out.exists())
        self.assertFalse(bad_cost.exists())

        win_path = self.root / "ok.json"
        p_ok = subprocess.run(
            [sys.executable, str(SCRIPT), "window", "--evidence-dir", str(self.evidence),
             "--path", "ok.txt", "--start-line", "1", "--end-line", "1", "--out", str(win_path)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        p_bad = subprocess.run(
            [sys.executable, str(SCRIPT), "assert", "--window", str(win_path),
             "--assertion", "{not-json"],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        )
        self.assertEqual(p_bad.returncode, 2)
        self.assertIn("error", json.loads(p_bad.stderr))

    def test_browser_doc_and_readme_wired(self):
        browser = (ROOT / "references" / "browser-connection.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("evidence_window.py", browser)
        self.assertIn("evidence_window.py", readme)
        self.assertNotIn("必须读落盘全文", browser)
        for needle in ("完整脱敏原件", "按需", "不存在", "全局数量", "跨区", "完整覆盖", "首败"):
            self.assertIn(needle, browser, f"浏览器规范缺少证据窗口约束：{needle}")


if __name__ == "__main__":
    unittest.main()
