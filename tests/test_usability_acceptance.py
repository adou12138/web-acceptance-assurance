"""LH-USABILITY-01 D 部分：全链路验收（新合成输入 → 正式裁决收尾入口 → 离线 HTML 核验）。

所有用例只调用 phase_gate.py complete <state> --phase adjudicate 正式入口，不在测试末尾
补调渲染器；HTML 以离线文本/结构解析打开核验，不声称任何宿主浏览器已验证。
"""
import html.parser
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for p in (str(SCRIPTS), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import delivery_bundle as db  # noqa: E402
import execution_ledger as el  # noqa: E402
import phase_gate as pg  # noqa: E402
from test_usability_delivery import minimal_inputs  # noqa: E402


class _Collector(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)

    def handle_data(self, data):
        if data.strip():
            self.text.append(data.strip())


def _run_cli(state_path):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "phase_gate.py"), "complete", str(state_path),
         "--phase", "adjudicate", "--session", "SESS-A"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")


def _prepare(root, outcomes, findings, gate, verdict="待核实"):
    minimal_inputs(root)
    summary_path = root / "ledger-summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["outcomes"] = outcomes
    counts = {k: 0 for k in ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "SKIPPED")}
    for item in outcomes.values():
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    summary["counts"] = counts
    summary["executed"] = counts["PASS"] + counts["FAIL"]
    summary["ready"] = [cid for cid, o in outcomes.items() if o["status"] == "NOT_RUN"]
    summary["verdict_ceiling"] = verdict
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    gate_path = root / "exploration-gate.json"
    gate_payload = json.loads(gate_path.read_text(encoding="utf-8"))
    gate_payload["gate"].update(gate)
    gate_path.write_text(json.dumps(gate_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if findings:
        (root / "findings.jsonl").write_text(
            "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in findings), encoding="utf-8")
    else:
        (root / "findings.jsonl").write_text("[]\n", encoding="utf-8")
    state_path = root / "phase-state.json"
    state = pg.init_state(state_path, "TASK-ACCEPT", "SESS-A",
                          pg.ROUTING["plan"]["model_class"], pg.ROUTING["plan"]["model_hint"])
    for name in pg.PHASES:
        state["phases"][name]["status"] = "done" if name != "adjudicate" else "in_progress"
    state["phases"]["adjudicate"]["session"] = "SESS-A"
    pg.save(state_path, state)
    return state_path


def _open_html(path):
    text = Path(path).read_text(encoding="utf-8")
    parser = _Collector()
    parser.feed(text)
    parser.close()
    return text, parser


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "合成 验收 任务"
        self.root.mkdir()

    def _assert_formal_delivery(self, state_path, expect_texts, expect_absent=()):
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        entry = saved["phases"]["adjudicate"]
        self.assertEqual(entry["delivery"]["state"], "provided", entry["delivery"].get("gaps"))
        html_path = Path(entry["delivery"]["open_path"])
        self.assertTrue(html_path.is_file() and html_path.stat().st_size > 200)
        text, parser = _open_html(html_path)
        self.assertIn("html", [t.lower() for t in parser.tags])
        self.assertIn("table", parser.tags)
        for needle in expect_texts:
            self.assertIn(needle, text)
        for needle in expect_absent:
            self.assertNotIn(needle, text)
        return html_path, entry

    def test_all_pass_produces_formal_report_via_complete_cli(self):
        outcomes = {"TC-1": {"status": "PASS", "attempt_ids": ["A1"], "unfinished_attempts": []},
                    "TC-2": {"status": "PASS", "attempt_ids": ["A2"], "unfinished_attempts": []}}
        state_path = _prepare(self.root, outcomes, [], {"missing_views": [], "verdict_ceiling": "通过"}, "通过")
        proc = _run_cli(state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        html_path, entry = self._assert_formal_delivery(state_path, ["验收报告", "TC-1", "TC-2"])
        self.assertNotIn("阶段性报告（非完整验收报告）", html_path.read_text(encoding="utf-8"))
        self.assertTrue(entry["delivery"]["report_html"]["formally_signed"])

    def test_product_failure_keeps_finding_and_evidence_in_html(self):
        outcomes = {"TC-1": {"status": "PASS", "attempt_ids": ["A1"], "unfinished_attempts": []},
                    "TC-2": {"status": "FAIL", "attempt_ids": ["A2"], "unfinished_attempts": []}}
        state_path = _prepare(self.root, outcomes, [], {"missing_views": [], "verdict_ceiling": "不通过"}, "不通过")
        # minimal_inputs 已有 F-1 产品缺陷；恢复它（_prepare 传空列表会覆盖，这里补回）
        finding = {"id": "F-1", "classification": "product_defect", "tc_ref": "TC-2",
                   "title": "备注保存后丢失", "symptom": "备注保存后丢失", "expected": "备注保留",
                   "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
                   "steps": ["打开", "填写备注", "提交"],
                   "evidence_grade": "E1", "basis": ["observed_ui"], "page_observed": True,
                   "source": "observed", "evidence_refs": ["EV-1"], "status": "open"}
        (self.root / "findings.jsonl").write_text(json.dumps(finding, ensure_ascii=False) + "\n",
                                                   encoding="utf-8")
        proc = _run_cli(state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        html_path, entry = self._assert_formal_delivery(state_path, ["F-1", "EV-1", "备注保存后丢失"])
        self.assertTrue(entry["delivery"]["report_html"]["formally_signed"])

    def test_partial_blocked_and_not_run_is_explicit_in_html(self):
        outcomes = {"TC-1": {"status": "PASS", "attempt_ids": ["A1"], "unfinished_attempts": []},
                    "TC-2": {"status": "BLOCKED", "attempt_ids": ["A2"], "unfinished_attempts": []}}
        state_path = _prepare(self.root, outcomes, [],
                              {"missing_views": ["性能"], "verdict_ceiling": "待核实"}, "待核实")
        # 明确缺少探索门禁：应出显著标注的阶段性报告，不冒充完整验收
        (self.root / "exploration-gate.json").unlink()
        proc = _run_cli(state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        html_path, entry = self._assert_formal_delivery(state_path, ["阶段性报告（非完整验收报告）", "TC-2"])
        self.assertFalse(entry["delivery"]["report_html"]["formally_signed"])
        self.assertIn("验收报告", html_path.read_text(encoding="utf-8"))

    def test_input_conflict_rejects_formal_sign_and_complete_records_gap(self):
        outcomes = {"TC-1": {"status": "PASS", "attempt_ids": ["A1"], "unfinished_attempts": []},
                    "TC-2": {"status": "PASS", "attempt_ids": ["A2"], "unfinished_attempts": []}}
        state_path = _prepare(self.root, outcomes, [], {"missing_views": [], "verdict_ceiling": "通过"}, "通过")
        # 第二个门禁候选：同轮出现两个不同 gate → 冲突不静默择一，拒绝正式签发
        alt = self.root / "03-adjudicate" / "exploration-gate.json"
        alt.parent.mkdir(exist_ok=True)
        alt.write_text(json.dumps({"gate": {"planned": 0, "verdict_ceiling": "通过"}}), encoding="utf-8")
        proc = _run_cli(state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        entry = saved["phases"]["adjudicate"]
        self.assertEqual(entry["delivery"]["state"], "incomplete")
        self.assertTrue(any(g["code"] == "report_rejected" for g in entry["delivery"]["gaps"]))
        self.assertFalse(entry["delivery"]["report_html"]["formally_signed"])
        open_path = entry["delivery"]["open_path"]
        self.assertTrue(open_path.endswith("最终交付.html"))
        self.assertNotIn("验收报告.html", open_path)

    def test_duplicate_finalize_does_not_repeat_delivery_or_events(self):
        outcomes = {"TC-1": {"status": "PASS", "attempt_ids": ["A1"], "unfinished_attempts": []},
                    "TC-2": {"status": "PASS", "attempt_ids": ["A2"], "unfinished_attempts": []}}
        state_path = _prepare(self.root, outcomes, [], {"missing_views": [], "verdict_ceiling": "通过"}, "通过")
        proc1 = _run_cli(state_path)
        self.assertEqual(proc1.returncode, 0, proc1.stdout + proc1.stderr)
        saved1 = json.loads(state_path.read_text(encoding="utf-8"))
        delivery1 = saved1["phases"]["adjudicate"]["delivery"]
        html1 = Path(delivery1["open_path"])
        manifest1 = Path(delivery1["path"])
        snap = (html1.read_bytes(), manifest1.read_bytes(),
                len(el.read_events(self.root / "runs" / "R-1")))
        proc2 = _run_cli(state_path)
        self.assertNotEqual(proc2.returncode, 0, "重复收尾必须失败，不得重签或重复消费")
        self.assertIn(html1.read_bytes(), [snap[0]])
        self.assertEqual(manifest1.read_bytes(), snap[1])
        self.assertEqual(len(el.read_events(self.root / "runs" / "R-1")), snap[2])

    def test_process_restart_after_last_finish_finalizes_without_new_events(self):
        # 独立子进程：建账 + 最后一次 FINISH 后直接退出（不写摘要/报告）
        ledger = self.root / "runs" / "R-1"
        ledger.parent.mkdir(parents=True)
        # 复用 minimal_inputs 生成完整产物，但替换其台账为“仅执行完的原始事件”状态
        minimal_inputs(self.root)
        # 重新构造一个全新台账工作区模拟崩溃后只缺摘要/报告
        temp_ledger = self.root / "runs" / "R-2"
        cases = json.loads((self.root / "cases-合成.json").read_text(encoding="utf-8"))
        ctx = {"target_url": "https://example.invalid/test", "environment": "test",
               "application_version": "build-1", "feature_flags": {},
               "role_scope": ["editor"], "dependency_mode": "sandbox"}
        child = f"""
import json, sys
sys.path.insert(0, {str(SCRIPTS)!r})
import execution_ledger as el
from pathlib import Path
root = Path({str(self.root)!r})
cases = json.loads((root / 'cases-合成.json').read_text(encoding='utf-8'))
ctx = {json.dumps(ctx, ensure_ascii=False)}
ws = root / 'runs' / 'R-2'
ws.parent.mkdir(parents=True, exist_ok=True)
el.initialize(str(ws), cases, ctx, 'R-2', [])
ev = root / 'runs' / 'ev.txt'
ev.write_text('合成证据', encoding='utf-8')
for i, cid in enumerate(['TC-1', 'TC-2'], 1):
    el.begin(str(ws), cases, ctx, f'ATT-{{i}}', cid, '合成动作')
    check = '项目重新打开后的名称'
    el.finish(str(ws), cases, ctx, f'ATT-{{i}}', 'PASS', '符合预期', [str(ev)],
              [{{'check': check, 'actual': '新名称', 'matched': True, 'evidence_verified': True}}],
              'none', [], '无')
print(len(el.read_events(str(ws))))
"""
        proc = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.strip(), "4")
        self.assertFalse((temp_ledger / "ledger-summary.json").exists(), "崩溃点：FINISH 后未写摘要")
        # 第二个独立进程恢复：先只读视图识别待收尾，再只重算摘要（不新增事件）
        view = el.resume_view(temp_ledger, cases, ctx)
        self.assertEqual(view["event_count"], 4)
        self.assertEqual(len(view["done"]), 2)
        self.assertTrue(any(p["kind"] == "summary_missing" for p in view["pending_finalize"]))
        fin = el.finalize_summary(temp_ledger, cases, ctx)
        self.assertEqual(fin["event_count"], 4)
        # 把恢复摘要作为本轮交付输入，走正式裁决入口自动生成报告
        summary = fin["summary"]
        (self.root / "ledger-summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
        state_path = self.root / "phase-state.json"
        state = pg.init_state(state_path, "TASK-RESUME", "SESS-A",
                              pg.ROUTING["plan"]["model_class"], pg.ROUTING["plan"]["model_hint"])
        for name in pg.PHASES:
            state["phases"][name]["status"] = "done" if name != "adjudicate" else "in_progress"
        state["phases"]["adjudicate"]["session"] = "SESS-A"
        pg.save(state_path, state)
        proc2 = _run_cli(state_path)
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        self.assertEqual(len(el.read_events(temp_ledger)), 4, "恢复后事件数不得变化")
        _, entry = self._assert_formal_delivery(state_path, ["TC-1", "TC-2"])
        self.assertTrue(entry["delivery"]["auto_built"])


if __name__ == "__main__":
    unittest.main()