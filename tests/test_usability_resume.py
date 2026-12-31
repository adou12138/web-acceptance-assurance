"""LH-USABILITY-01 B 部分：真实断点接续/恢复验收（仅临时合成夹具 + 本地库存备注服务）。"""
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import blockage_recovery as br  # noqa: E402
import collection_to_ledger as c2l  # noqa: E402
import execution_ledger as el  # noqa: E402
import exploration_runner as er  # noqa: E402
from test_usability_delivery import build_cases, CTX  # noqa: E402


class _InventoryHandler(BaseHTTPRequestHandler):
    notes = []
    posts = 0
    writes = 0
    drop_first = True

    def log_message(self, *args):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/notes":
            self._json(200, {"notes": list(self.notes)})
        elif self.path == "/stats":
            self._json(200, {"posts": self.posts, "writes": self.writes})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/notes":
            return self._json(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).posts += 1
        if any(n.get("id") == payload.get("id") for n in type(self).notes):
            return self._json(200, {"ok": True, "idempotent": True})
        type(self).notes.append(payload)
        type(self).writes += 1
        if type(self).drop_first:
            # 服务端已真实提交写入，但回执在返回前丢失（客户端看到断开）。
            type(self).drop_first = False
            self.close_connection = True
            try:
                self.connection.shutdown(2)
            except OSError:
                pass
            return
        self._json(200, {"ok": True, "idempotent": False})


class ResumeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.design = build_cases()
        self.design_path = self.root / "design.json"
        self.design_path.write_text(json.dumps(self.design, ensure_ascii=False), encoding="utf-8")
        self.context_path = self.root / "context.json"
        self.context_path.write_text(json.dumps(CTX, ensure_ascii=False), encoding="utf-8")

    def _server(self):
        _InventoryHandler.notes = []
        _InventoryHandler.posts = 0
        _InventoryHandler.writes = 0
        _InventoryHandler.drop_first = True
        server = ThreadingHTTPServer(("127.0.0.1", 0), _InventoryHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def test_lost_write_receipt_readback_then_resume_exactly_once(self):
        server, url = self._server()
        ledger = self.root / "ledger"
        child1 = f"""
import json, sys, urllib.request
sys.path.insert(0, {str(SCRIPTS)!r})
import execution_ledger as el
design = json.load(open({str(self.design_path)!r}, encoding='utf-8'))
context = json.load(open({str(self.context_path)!r}, encoding='utf-8'))
ws = {str(ledger)!r}
el.initialize(ws, design, context, 'R-1', [])
el.begin(ws, design, context, 'ATT-1', 'TC-1', 'POST /notes 写入库存备注')
req = urllib.request.Request({url + '/notes'!r}, data=json.dumps({{'id': 'N-1', 'text': '库存备注已写入'}}, ensure_ascii=False).encode('utf-8'), headers={{'Content-Type': 'application/json'}}, method='POST')
try:
    urllib.request.urlopen(req, timeout=5).read()
except Exception as exc:
    print('receipt_lost:', type(exc).__name__)
"""
        proc1 = subprocess.run([sys.executable, "-c", child1], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc1.returncode, 0, proc1.stdout + proc1.stderr)
        self.assertIn("receipt_lost", proc1.stdout)
        self.assertEqual(_InventoryHandler.writes, 1, "服务端应已真实提交一次写入")
        self.assertEqual(_InventoryHandler.posts, 1)
        events = el.read_events(ledger)
        self.assertEqual([e["kind"] for e in events], ["BEGIN"])
        self.assertFalse((ledger / "ledger-summary.json").exists())

        view1 = el.resume_view(ledger, self.design, CTX)
        self.assertTrue(view1["ok"], view1)
        self.assertEqual([r["case_id"] for r in view1["unknown"]], ["TC-1"])
        self.assertEqual(view1["active"], [])
        self.assertEqual([r["case_id"] for r in view1["executable"]], ["TC-2"])
        self.assertEqual(view1["next_actions"][0]["kind"], "run_executable",
                         "尚有独立可做项时应先推进可执行项")
        self.assertEqual(next(a for a in view1["next_actions"] if a["kind"] == "readback_unknown")["case_id"], "TC-1")
        self.assertIn("summary_missing", [p["kind"] for p in view1["pending_finalize"]])
        self.assertEqual(view1["event_count"], 1)

        # 独立子进程恢复：只做独立读回，确认已写入后据回执收尾，不再次 POST。
        child2 = f"""
import json, sys, urllib.request
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
import execution_ledger as el
design = json.load(open({str(self.design_path)!r}, encoding='utf-8'))
context = json.load(open({str(self.context_path)!r}, encoding='utf-8'))
ws = {str(ledger)!r}
notes = json.loads(urllib.request.urlopen({url + '/notes'!r}, timeout=5).read().decode('utf-8'))
stats = json.loads(urllib.request.urlopen({url + '/stats'!r}, timeout=5).read().decode('utf-8'))
assert len(notes['notes']) == 1 and stats['writes'] == 1, (notes, stats)
ev = Path(ws) / 'evidence'
ev.mkdir(exist_ok=True)
readback = ev / 'readback.json'
readback.write_text(json.dumps({{'readback': notes, 'stats': stats}}, ensure_ascii=False), encoding='utf-8')
el.finish(ws, design, context, 'ATT-1', 'PASS', '独立读回：库存备注存在，服务端写入 1 次',
          [str(readback.resolve())],
          [{{'check': '项目重新打开后的名称', 'actual': '新名称', 'matched': True, 'evidence_verified': True}}],
          'none', [], '无')
el.finalize_summary(ws, design, context)
"""
        proc2 = subprocess.run([sys.executable, "-c", child2], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        self.assertEqual(_InventoryHandler.writes, 1, "恢复过程不得重复写入")
        self.assertEqual(_InventoryHandler.posts, 1, "恢复过程不得再次 POST")
        events_after = el.read_events(ledger)
        self.assertEqual([e["kind"] for e in events_after], ["BEGIN", "FINISH"])
        self.assertEqual(events_after[1]["status"], "PASS")
        view2 = el.resume_view(ledger, self.design, CTX)
        self.assertEqual(view2["unknown"], [])
        self.assertEqual([r["case_id"] for r in view2["done"]], ["TC-1"])
        self.assertEqual([r["case_id"] for r in view2["executable"]], ["TC-1", "TC-2"][1:])
        self.assertEqual(view2["pending_finalize"], [])
        # 重复恢复查询/收尾不改变事件数
        before = len(el.read_events(ledger))
        for _ in range(3):
            view3 = el.resume_view(ledger, self.design, CTX)
            self.assertEqual(view3["event_count"], before)
        fin = el.finalize_summary(ledger, self.design, CTX)
        self.assertEqual(fin["event_count"], before)
        self.assertEqual(_InventoryHandler.writes, 1)

    def test_blocked_requires_newer_evidence_then_linked_attempt(self):
        ledger = self.root / "ledger-block"
        el.initialize(str(ledger), self.design, CTX, "R-1", [])
        el.begin(str(ledger), self.design, CTX, "ATT-B", "TC-2", "被阻塞操作")
        el.finish(str(ledger), self.design, CTX, "ATT-B", "BLOCKED", "环境未就绪", [], [],
                  "environment", [], "无")
        blocked_at = "2026-12-30T10:00:00+08:00"
        block = {"task_id": "ATT-B", "blocked_at": blocked_at, "side_effect_pending": False,
                 "conditions": [{"id": "COND-01", "condition": "测试库存已恢复", "expected": "库存备注可读写"}]}
        ev_file = self.root / "recovery.txt"
        ev_file.write_text("库存备注独立核验可读写", encoding="utf-8")
        stale = {"observed_at": "2026-12-30T09:00:00+08:00",
                 "items": [{"condition_id": "COND-01", "observed": "库存备注可读写", "met": True,
                            "evidence": "旧核验", "evidence_paths": [str(ev_file)]}]}
        before = len(el.read_events(ledger))
        with self.assertRaises(ValueError):
            br.new_linked_attempt(str(ledger), self.design, CTX, block, stale,
                                  "ATT-B2", "TC-2", "恢复后重试")
        self.assertEqual(len(el.read_events(ledger)), before, "恢复证据不满足时不得新建尝试")
        fresh = {"observed_at": "2026-12-30T11:00:00+08:00",
                 "items": [{"condition_id": "COND-01", "observed": "库存备注可读写", "met": True,
                            "evidence": "阻塞后新核验", "evidence_paths": [str(ev_file)]}]}
        linked = br.new_linked_attempt(str(ledger), self.design, CTX, block, fresh,
                                       "ATT-B2", "TC-2", "恢复后重试")
        self.assertTrue(linked["verification"]["recovered"])
        self.assertFalse(linked["auto_pass"])
        self.assertEqual(linked["event"]["resumed_from"], "ATT-B")
        events = el.read_events(ledger)
        self.assertEqual([e["attempt_id"] for e in events if e["kind"] == "BEGIN"], ["ATT-B", "ATT-B2"])
        # 未收尾的新尝试再次查看为 unknown（有 BEGIN 无 FINISH），阻断直接重放
        view = el.resume_view(ledger, self.design, CTX)
        self.assertEqual([r["case_id"] for r in view["unknown"]], ["TC-2"])

    def test_collection_conversion_resume_is_append_only(self):
        ws = self.root / "collect"
        ws.mkdir()
        (ws / "evidence").mkdir()
        (ws / "evidence" / "obs.json").write_text("{}", encoding="utf-8")
        cases_path = ws / "cases.json"
        cases_path.write_text(json.dumps(self.design, ensure_ascii=False), encoding="utf-8")
        ctx_path = ws / "context.json"
        ctx_path.write_text(json.dumps(CTX), encoding="utf-8")
        records = ws / "collection.jsonl"
        rec = {"id": "OBS-1", "tc_ref": "TC-1", "collection_state": "collected",
               "action_sequence": [{"step": 1, "action": "click", "target": "#submit"}],
               "observed": {"page": {"text": "结果"}}, "evidence_paths": ["evidence/obs.json"]}
        records.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        outcomes = ws / "outcomes.jsonl"
        outcomes.write_text(json.dumps({"id": "OBS-1", "hypothesis_outcome": "held"}), encoding="utf-8")
        c2l.adapt(ws, cases_path, records, ctx_path, outcomes_path=outcomes, round_id="R1")
        events_file = ws / "runs" / "R1" / "events.jsonl"
        snapshot = events_file.read_bytes()
        before = el.read_events(ws / "runs" / "R1")
        report, summary = c2l.adapt(ws, cases_path, records, ctx_path, outcomes_path=outcomes,
                                    round_id="R1", force=True)
        self.assertEqual(events_file.read_bytes(), snapshot, "恢复不得改写既有事件历史")
        self.assertEqual(len(el.read_events(ws / "runs" / "R1")), len(before))
        self.assertEqual(report["replayed"], 0)
        self.assertEqual(report["converted"], 0)
        self.assertEqual(report["already_converted_skipped"], ["OBS-1"])
        self.assertTrue(report["resumed"])

    def _run_ledger_cli(self, *args):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "execution_ledger.py"), *[str(a) for a in args]],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            payload = json.loads(proc.stdout)
        except ValueError:
            payload = None
        return proc, payload

    def _finish_case(self, ledger, att, cid, status="PASS", block_reason="none"):
        ev = self.root / f"ev-{att}.txt"
        ev.write_text("合成证据", encoding="utf-8")
        details = ([{"check": "项目重新打开后的名称", "actual": "新名称",
                     "matched": True, "evidence_verified": True}]
                   if status == "PASS" else [])
        el.finish(str(ledger), self.design, CTX, att, status, "合成结果",
                  [str(ev)] if status == "PASS" else [], details,
                  block_reason, [], "无")

    def test_ledger_cli_resume_from_next_actions_then_finalize_idempotent(self):
        ledger = self.root / "cli-ledger"
        el.initialize(str(ledger), self.design, CTX, "R-1", [])
        el.begin(str(ledger), self.design, CTX, "ATT-1", "TC-1", "动作一")
        self._finish_case(ledger, "ATT-1", "TC-1")
        events_file = ledger / "events.jsonl"
        events_bytes = events_file.read_bytes()

        # 跨进程：从 CLI 取得下一步（待收尾 summary_missing），不得写事件/摘要
        proc, view = self._run_ledger_cli(
            "resume", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(view["ok"], view)
        self.assertEqual(view["event_count"], 2)
        self.assertIn("summary_missing", [p["kind"] for p in view["pending_finalize"]])
        self.assertTrue(any(a.get("kind") == "finalize" and a.get("detail") == "summary_missing"
                            for a in view["next_actions"]), view["next_actions"])
        self.assertFalse((ledger / "ledger-summary.json").exists())
        self.assertEqual(events_file.read_bytes(), events_bytes)

        # CLI 收尾写摘要；事件历史不变
        proc, fin = self._run_ledger_cli(
            "finalize", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(fin["changed"])
        self.assertFalse(fin["already_finalized"])
        self.assertEqual(fin["event_count"], 2)
        self.assertEqual(fin["pending_finalize"], [])
        self.assertTrue(fin["resume_ok"])
        self.assertEqual(events_file.read_bytes(), events_bytes)
        summary_bytes = (ledger / "ledger-summary.json").read_bytes()

        # 再执行 finish 使摘要过期；CLI resume 能识别 summary_stale，finalize 只重算摘要
        el.begin(str(ledger), self.design, CTX, "ATT-2", "TC-2", "动作二")
        self._finish_case(ledger, "ATT-2", "TC-2")
        events_after_two = events_file.read_bytes()
        proc, stale = self._run_ledger_cli("resume", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("summary_stale", [p["kind"] for p in stale["pending_finalize"]])
        self.assertEqual(stale["event_count"], 4)
        self.assertEqual(events_file.read_bytes(), events_after_two)
        self.assertEqual((ledger / "ledger-summary.json").read_bytes(), summary_bytes)

        proc, fin2 = self._run_ledger_cli("finalize", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(fin2["changed"])
        self.assertEqual(fin2["pending_finalize"], [])
        self.assertEqual(fin2["event_count"], 4)
        self.assertEqual(events_file.read_bytes(), events_after_two)
        refreshed = (ledger / "ledger-summary.json").read_bytes()

        # 重复 finalize 幂等：不重写摘要、不追加事件
        proc, fin3 = self._run_ledger_cli("finalize", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(fin3["changed"])
        self.assertTrue(fin3["already_finalized"])
        self.assertEqual(fin3["pending_finalize"], [])
        self.assertEqual(fin3["event_count"], 4)
        self.assertEqual((ledger / "ledger-summary.json").read_bytes(), refreshed)
        self.assertEqual(events_file.read_bytes(), events_after_two)

    def test_ledger_cli_resume_blocked_case_is_not_done_or_pass(self):
        ledger = self.root / "cli-blocked"
        el.initialize(str(ledger), self.design, CTX, "R-1", [])
        el.begin(str(ledger), self.design, CTX, "ATT-B", "TC-2", "被阻塞动作")
        el.finish(str(ledger), self.design, CTX, "ATT-B", "BLOCKED", "环境未就绪", [], [],
                  "environment", [], "无")
        proc, view = self._run_ledger_cli("resume", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(view["ok"], view)
        self.assertEqual([r["case_id"] for r in view["blocked"]], ["TC-2"])
        self.assertEqual(view["blocked"][0]["status"], "BLOCKED")
        self.assertNotIn("TC-2", [r["case_id"] for r in view["done"]])
        self.assertNotIn("TC-2", [r["case_id"] for r in view["executable"]])
        self.assertEqual(view["counts"].get("BLOCKED"), 1)
        self.assertTrue(any(a.get("kind") == "verify_recovery" and a.get("case_id") == "TC-2"
                            for a in view["next_actions"]), view["next_actions"])
        self.assertNotIn("PASS", json.dumps(view.get("blocked"), ensure_ascii=False))

    def test_ledger_cli_finalized_with_registered_report_is_not_resigned(self):
        ledger = self.root / "cli-done"
        el.initialize(str(ledger), self.design, CTX, "R-1", [])
        for att, cid in (("ATT-1", "TC-1"), ("ATT-2", "TC-2")):
            el.begin(str(ledger), self.design, CTX, att, cid, "动作")
            self._finish_case(ledger, att, cid)
        proc, fin = self._run_ledger_cli(
            "finalize", ledger, self.design_path, self.context_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(fin["pending_finalize"], [])
        final = ledger / "final"
        final.mkdir()
        manifest = final / "delivery-manifest.json"
        manifest.write_text('{"schema":"delivery-manifest/1","round":"R-1"}', encoding="utf-8")
        report = final / "验收报告.html"
        report.write_text("<html><body>已签发报告占位</body></html>", encoding="utf-8")
        state_path = self.root / "cli-phase-state.json"
        state = {"phases": {"adjudicate": {"status": "done",
                                            "delivery": {"path": str(manifest.resolve())}}}}
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        import hashlib
        def digest(p):
            return hashlib.sha256(Path(p).read_bytes()).hexdigest()
        before = {p: digest(p) for p in (ledger / "events.jsonl", ledger / "ledger-summary.json",
                                         manifest, report, state_path)}
        proc, view = self._run_ledger_cli(
            "resume", ledger, self.design_path, self.context_path,
            "--summary", ledger / "ledger-summary.json",
            "--phase-state", state_path, "--delivery-manifest", manifest)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(view["pending_finalize"], [], view)
        self.assertEqual(view["next_actions"], [])
        self.assertEqual([r["case_id"] for r in view["done"]], ["TC-1", "TC-2"])
        proc, fin2 = self._run_ledger_cli(
            "finalize", ledger, self.design_path, self.context_path,
            "--summary-out", ledger / "ledger-summary.json",
            "--phase-state", state_path, "--delivery-manifest", manifest)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(fin2["changed"])
        self.assertTrue(fin2["already_finalized"])
        self.assertEqual(fin2["pending_finalize"], [])
        self.assertTrue(fin2["resume_ok"])
        for p, h in before.items():
            self.assertEqual(digest(p), h, f"已收尾/重复收尾不得改写 {p.name}（不重签报告）")

    def test_report_generated_but_delivery_unregistered_is_pending_finalize(self):
        ledger = self.root / "ledger-report"
        el.initialize(str(ledger), self.design, CTX, "R-1", [])
        el.begin(str(ledger), self.design, CTX, "ATT-1", "TC-1", "任一可完成动作")
        ev = self.root / "ev.txt"
        ev.write_text("ok", encoding="utf-8")
        el.finish(str(ledger), self.design, CTX, "ATT-1", "PASS", "done", [str(ev)],
                  [{"check": "项目重新打开后的名称", "actual": "新名称", "matched": True,
                    "evidence_verified": True}], "none", [], "无")
        el.finalize_summary(ledger, self.design, CTX)
        manifest = ledger / "final" / "delivery-manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"schema":"delivery-manifest/1"}', encoding="utf-8")
        state_path = self.root / "phase-state.json"
        state = {"phases": {"adjudicate": {"status": "in_progress", "delivery": {}}}}
        state_path.write_text(json.dumps(state), encoding="utf-8")
        view = el.resume_view(ledger, self.design, CTX, phase_state_path=state_path,
                              delivery_manifest_path=manifest)
        kinds = [p["kind"] for p in view["pending_finalize"]]
        self.assertIn("delivery_unregistered", kinds)
        self.assertEqual(len(view["done"]), 1, "全部用例已收尾不得重跑")
        state = {"phases": {"adjudicate": {"status": "done",
                                            "delivery": {"path": str(manifest.resolve())}}}}
        state_path.write_text(json.dumps(state), encoding="utf-8")
        view2 = el.resume_view(ledger, self.design, CTX, phase_state_path=state_path,
                               delivery_manifest_path=manifest)
        self.assertNotIn("delivery_unregistered", [p["kind"] for p in view2["pending_finalize"]])
        self.assertEqual(view2["event_count"], view["event_count"], "重复查看不改变事件数")

    def test_parallel_restart_preserves_done_unknown_freeze_and_interlock(self):
        bindings = {
            "A": {"authorized": True, "side_effect": "readonly", "isolation": True,
                  "resources": ["repo-a"], "depends_on": []},
            "B": {"authorized": True, "side_effect": "write", "isolation": True,
                  "resources": ["inventory-shared"], "write_scope": ["stock-note-N1"],
                  "depends_on": []},
            "C": {"authorized": True, "side_effect": "readonly", "isolation": True,
                  "resources": ["repo-c"], "depends_on": []},
        }
        calls1 = []

        def perform1(ident, binding, evidence_dir):
            calls1.append(ident)
            if ident == "B":
                # 写入已提交但回执未知：按契约返回 unknown/side_effect_pending
                return {"item_id": "B", "status": "unknown", "side_effect_pending": True,
                        "reason": "write_receipt_lost"}
            return {"item_id": ident, "status": "completed", "reason": "ok"}

        resume_log = self.root / "resume-log.json"
        batch = {"batches": [["A", "B", "C"]]}
        first = er.execute_batch(batch, bindings, perform1, capacity=1, resume_log=str(resume_log))
        self.assertIn("A", calls1)
        self.assertIn("B", calls1)
        self.assertEqual(first["results"]["A"]["status"], "completed")
        self.assertEqual(first["results"]["B"]["status"], "unknown")
        self.assertIn("stock-note-n1", first["frozen_resources"])
        self.assertTrue(first["stopped"])
        self.assertEqual(first["results"]["C"]["status"], "not_executed", "原安全联锁优先")

        calls2 = []

        def perform2(ident, binding, evidence_dir):
            calls2.append(ident)
            raise AssertionError("重启后不应重新派发任何项")

        second = er.execute_batch(batch, bindings, perform2, capacity=1, resume_log=str(resume_log))
        self.assertEqual(calls2, [], "A 已完成/B 写入未知/C 受联锁保护均不得重新执行")
        self.assertEqual(second["results"]["A"]["status"], "completed")
        self.assertTrue(second["results"]["A"].get("resumed"))
        self.assertEqual(second["results"]["B"]["status"], "unknown")
        self.assertTrue(second["results"]["B"].get("resumed"))
        self.assertEqual(second["results"]["C"]["status"], "not_executed")
        self.assertIn("stock-note-n1", second["frozen_resources"])
        self.assertTrue(second["stopped"])
        self.assertTrue(second["halt"])
        self.assertEqual(second["dispatched"], [])

        # 绑定改变时拒绝复用旧结果并保持停机（不能借旧完成状态）
        changed = dict(bindings)
        changed["A"] = dict(bindings["A"], resources=["repo-a-v2"])
        third = er.execute_batch(batch, changed, perform2, capacity=1, resume_log=str(resume_log))
        self.assertEqual(third["results"]["A"]["reason"], "resume_binding_mismatch")
        self.assertEqual(calls2, [])


if __name__ == "__main__":
    unittest.main()