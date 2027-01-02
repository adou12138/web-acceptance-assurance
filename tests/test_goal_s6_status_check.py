"""LH-GOAL-REVIEW S6：问卷状态只读核对操作。

真实本地 Playwright + 隔离 HTTP fixture 覆盖：
- 正常一致（含同名不同编号按 ID 定位、语义同义词比较）；
- 对象错配（静默改绑 Q-2001→Q-2002）不比较两侧状态；
- 信息不足（详情无状态字段/空状态、列表无状态）不凭空生成状态；
- 临时变化、稳定矛盾、未知词分别给出理由与跟进动作；
- 复用 execution_guard/证据窗口/脱敏轨迹，原关联目标工作流仍可用；
- CLI run/assess/interface 入口与 S7 接口记录可用。
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import questionnaire_status_check as qsc  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

CLI = SCRIPTS / "questionnaire_status_check.py"

ROWS = (
    # 同名不同编号，且状态不同：用于证明只按唯一编号取行，不按名称猜。
    {"id": "Q-1001", "name": "同名问卷", "list_status": "草稿", "detail_status": "草稿",
     "target": "项目甲", "effective_id": "Q-1001"},
    {"id": "Q-1002", "name": "同名问卷", "list_status": "已发布", "detail_status": "已发布",
     "target": "项目乙", "effective_id": "Q-1002"},
    # 静默改绑：入口 Q-2001 实际渲染 Q-2002 的详情，且改绑对象状态与列表不同。
    {"id": "Q-2001", "name": "错对象入口", "list_status": "已发布", "detail_status": "草稿",
     "target": "项目乙", "effective_id": "Q-2002", "effective_name": "改绑后的详情"},
    # 信息不足：详情无状态字段 / 详情状态为空 / 列表无状态。
    {"id": "Q-3001", "name": "详情状态缺失", "list_status": "已发布", "detail_status": None,
     "target": "项目甲", "effective_id": "Q-3001"},
    {"id": "Q-4001", "name": "列表状态缺失", "list_status": None, "detail_status": "已发布",
     "target": "项目甲", "effective_id": "Q-4001"},
    {"id": "Q-9001", "name": "详情状态空白", "list_status": "已发布", "detail_status": "",
     "target": "项目甲", "effective_id": "Q-9001"},
    # 其他状态核对结果。
    {"id": "Q-5001", "name": "稳定状态矛盾", "list_status": "已发布", "detail_status": "草稿",
     "target": "项目甲", "effective_id": "Q-5001"},
    {"id": "Q-6001", "name": "临时变化", "list_status": "已发布", "detail_status": "发布中",
     "target": "项目甲", "effective_id": "Q-6001"},
    {"id": "Q-7001", "name": "未知状态词", "list_status": "已发布", "detail_status": "神秘待定态",
     "target": "项目甲", "effective_id": "Q-7001"},
    {"id": "Q-8001", "name": "语义同义词", "list_status": "发布", "detail_status": "已发布",
     "target": "项目甲", "effective_id": "Q-8001"},
)
ROW_BY_ID = {row["id"]: row for row in ROWS}


def _page(title, body):
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)}</title><link rel=\"icon\" href=\"data:,\">"
        "</head>"
        f"<body>{body}</body></html>"
    )


def render_list():
    items = []
    for row in ROWS:
        rid = html.escape(row["id"], quote=True)
        status_html = ""
        if row["list_status"] is not None:
            status_html = f'<span data-role="questionnaire-status">{html.escape(row["list_status"])}</span> '
        items.append(
            f'<li data-role="questionnaire-row" data-questionnaire-id="{rid}">'
            f'<span data-role="questionnaire-name">{html.escape(row["name"])}</span> '
            f'{status_html}'
            f'<a data-role="questionnaire-open" data-questionnaire-id="{rid}" '
            f'href="/questionnaires/{rid}">打开</a></li>'
        )
    body = (
        '<main data-page="questionnaire_list"><h1>问卷列表</h1>'
        f'<ul data-role="questionnaire-list">{"".join(items)}</ul></main>'
    )
    return _page("问卷列表", body)


def render_detail(requested_id):
    row = ROW_BY_ID[requested_id]
    effective_id = row.get("effective_id") or requested_id
    name = row.get("effective_name") or row["name"]
    fields = [("问卷名称", name)]
    if row["detail_status"] is not None:
        fields.append(("状态", row["detail_status"]))
    fields.append(("关联目标", row["target"]))
    nodes = "".join(
        '<div data-role="detail-field">'
        f'<dt data-role="field-label">{html.escape(label)}</dt>'
        f'<dd data-role="field-value">{html.escape(value)}</dd>'
        '</div>'
        for label, value in fields
    )
    body = (
        f'<main data-page="questionnaire_detail" data-questionnaire-id="{html.escape(effective_id, quote=True)}">'
        f'<h1 data-role="questionnaire-title">{html.escape(name)}</h1>'
        f'<p data-role="requested-id">请求编号：{html.escape(requested_id)}</p>'
        f'<dl data-role="detail-fields">{nodes}</dl>'
        '</main>'
    )
    return _page("问卷详情", body)


class StatusFixtureServer:
    def __init__(self):
        self._lock = threading.Lock()
        self._requests = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                path = urlsplit(self.path).path
                fixture.record(path)
                if path == "/questionnaires":
                    status, body = 200, render_list()
                elif path.startswith("/questionnaires/"):
                    qid = path.rsplit("/", 1)[-1]
                    if qid in ROW_BY_ID:
                        status, body = 200, render_detail(qid)
                    else:
                        status, body = 404, _page("未找到", "<main>未找到</main>")
                else:
                    status, body = 404, _page("未找到", "<main>未找到</main>")
                raw = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def record(self, path):
        with self._lock:
            self._requests.append(path)

    def requests(self):
        with self._lock:
            return list(self._requests)

    def reset_requests(self):
        with self._lock:
            self._requests.clear()

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def _child_env():
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


class StatusCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = StatusFixtureServer()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-s6-status-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fixture.reset_requests()

    def _run(self, qid, name=None):
        out = self.root / (name or qid)
        result = qsc.run_status_check(
            base_url=self.fixture.origin,
            questionnaire_id=qid,
            run_id=f"RUN-{qid}",
            round_id="ROUND-S6",
            out_dir=out,
        )
        return out, result["trace"], result["report"]

    def test_normal_consistent_records_object_statuses_evidence_and_reuses_guard(self):
        out, trace, report = self._run("Q-1002")
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(trace["workflow"]["id"], rw.STATUS_WORKFLOW_ID)
        self.assertEqual(trace["workflow"]["allowed_actions"], list(rw.STATUS_ALLOWED_ACTIONS))
        self.assertEqual([s["step_id"] for s in trace["steps"]],
                         ["01-open-list", "02-locate-object", "03-open-detail", "04-read-status"])
        self.assertEqual(trace["result"]["list_status"], "已发布")
        self.assertEqual(trace["result"]["detail_status"], "已发布")
        self.assertNotIn("linked_target", trace["result"])

        self.assertEqual(report["schema"], qsc.SCHEMA)
        self.assertEqual(report["workflow_id"], qsc.WORKFLOW_ID)
        self.assertEqual(report["object_id"], "Q-1002")
        self.assertEqual(report["object"]["list_row_id"], "Q-1002")
        self.assertEqual(report["object"]["selected_id"], "Q-1002")
        self.assertEqual(report["object"]["detail_object_id"], "Q-1002")
        self.assertTrue(report["object"]["matched"])
        self.assertEqual(report["list_status"], "已发布")
        self.assertEqual(report["detail_status"], "已发布")
        self.assertTrue(report["comparable"])
        self.assertEqual(report["comparison"], "equal")
        self.assertEqual(report["outcome"], "consistent")
        self.assertEqual(report["reason"], "list_detail_status_consistent")
        # 证据引用：列表原始行 + 详情末步原始状态行 + 指纹。
        self.assertTrue(report["evidence"]["list"]["snapshot_ref"].startswith("evidence/"))
        self.assertIn("status=已发布", report["evidence"]["list"]["row_line"])
        self.assertTrue(report["evidence"]["detail"]["snapshot_ref"].startswith("evidence/"))
        self.assertIn("field=状态=已发布", report["evidence"]["detail"]["status_line"])
        self.assertEqual(report["evidence"]["trace_sha256"],
                         hashlib.sha256((out / "trace.json").read_bytes()).hexdigest())
        for ref in (report["evidence"]["list"]["snapshot_ref"],
                    report["evidence"]["detail"]["snapshot_ref"]):
            self.assertTrue((out / ref).is_file())
        # 不判定可收卷。
        self.assertFalse(report["collectible_claimed"])
        self.assertEqual(report["collectible_judgement"], "not_supported")
        self.assertTrue(report["policy"]["list_status_cannot_determine_collectible"])
        self.assertIn("不判定可收卷", report["follow_up"])
        # 报告落盘与返回值一致。
        self.assertEqual(json.loads((out / "status-report.json").read_text(encoding="utf-8")), report)
        # 既有 execution_guard / 成本 / 证据窗口合同被复用。
        state = json.loads((out / "execution-guard.json").read_text(encoding="utf-8"))
        self.assertEqual(state["schema"], "execution-guard/1")
        self.assertEqual(state["target"], rw.STATUS_WORKFLOW_ID)
        befores = [e for e in state["events"] if e["kind"] == "before"]
        records = [e for e in state["events"] if e["kind"] == "record"]
        self.assertEqual(len(befores), 4)
        self.assertEqual(len(records), 4)
        self.assertTrue(all(e["target"] == rw.STATUS_WORKFLOW_ID for e in befores + records))
        self.assertTrue(all(e["action_kind"] in ("readonly", "navigation") for e in befores))
        self.assertTrue((out / "cost-records.jsonl").is_file())
        self.assertEqual(trace["cost"]["records"], 4)
        for step in trace["steps"]:
            self.assertTrue((out / step["evidence"]["window_ref"]).is_file())
        self.assertEqual(self.fixture.requests(), ["/questionnaires", "/questionnaires/Q-1002"])

    def test_same_name_selects_by_unique_id_and_only_reads_that_object(self):
        out, trace, report = self._run("Q-1002", "same-name")
        step2 = next(s for s in trace["steps"] if s["step_id"] == "02-locate-object")
        self.assertEqual(step2["actual"]["selected_id"], "Q-1002")
        self.assertEqual(step2["actual"]["same_name_other_ids"], ["Q-1001"])
        self.assertEqual(step2["actual"]["list_status"], "已发布")
        self.assertEqual(report["object"]["selected_id"], "Q-1002")
        self.assertEqual(report["object"]["list_row_id"], "Q-1002")
        self.assertEqual(report["list_status"], "已发布")
        self.assertEqual(report["detail_status"], "已发布")
        self.assertEqual(report["outcome"], "consistent")
        self.assertNotIn("草稿", [report["list_status"], report["detail_status"]])
        self.assertEqual(self.fixture.requests(), ["/questionnaires", "/questionnaires/Q-1002"])
        self.assertIn("status=已发布", report["evidence"]["list"]["row_line"])
        self.assertNotIn("Q-1001", report["evidence"]["list"]["row_line"])

    def test_wrong_object_rebind_is_object_mismatch_and_not_compared(self):
        out, trace, report = self._run("Q-2001")
        self.assertEqual(trace["status"], "handoff")
        self.assertIn("object_rebind_detected", trace["handoff"]["reason_codes"])
        self.assertEqual(report["outcome"], "object_mismatch")
        self.assertEqual(report["reason"], "object_rebind_detected")
        self.assertFalse(report["object"]["matched"])
        self.assertEqual(report["questionnaire_id"], "Q-2001")
        self.assertEqual(report["object"]["requested_id"], "Q-2001")
        self.assertEqual(report["object"]["detail_requested_id"], "Q-2001")
        self.assertEqual(report["object"]["detail_object_id"], "Q-2002")
        self.assertEqual(report["object_id"], "Q-2002")
        self.assertEqual(report["list_status"], "已发布")
        self.assertEqual(report["detail_status"], "草稿")
        self.assertFalse(report["comparable"])
        self.assertEqual(report["comparison"], "not_compared")
        self.assertIn("对象错配", report["reason_text"])
        self.assertTrue(report["follow_up"])
        self.assertIn("object_identity", " ".join(report["follow_up_codes"]))
        self.assertTrue(report["evidence"]["list"]["snapshot_ref"])
        self.assertTrue(report["evidence"]["detail_open"]["snapshot_ref"])
        self.assertEqual(self.fixture.requests(), ["/questionnaires", "/questionnaires/Q-2001"])

    def test_missing_detail_status_is_not_fabricated_from_list_or_summary(self):
        for qid in ("Q-3001", "Q-9001"):
            with self.subTest(qid=qid):
                out, trace, report = self._run(qid)
                self.assertEqual(trace["status"], "handoff")
                self.assertIn("status_missing", trace["handoff"]["reason_codes"])
                self.assertIsNone(trace["result"]["detail_status"])
                self.assertEqual(report["outcome"], "status_missing")
                self.assertEqual(report["reason"], "status_missing")
                self.assertEqual(report["list_status"], "已发布")
                self.assertIsNone(report["detail_status"])
                self.assertIsNone(report["detail_status_canonical"])
                self.assertFalse(report["comparable"])
                self.assertEqual(report["comparison"], "not_compared")
                self.assertIn("不凭空生成", report["reason_text"])
                self.assertTrue(report["follow_up"])
                self.assertFalse(report["collectible_claimed"])
                raw_detail = (out / report["evidence"]["detail"]["snapshot_ref"]).read_text(encoding="utf-8")
                self.assertNotIn("field=状态=已发布", raw_detail)
                self.assertIn("matched_field_count=0" if qid == "Q-3001" else "field=状态=-", raw_detail)

    def test_missing_list_status_records_detail_without_fabricating_list_status(self):
        out, trace, report = self._run("Q-4001")
        self.assertEqual(trace["status"], "ok")
        self.assertIsNone(trace["result"]["list_status"])
        self.assertEqual(trace["result"]["detail_status"], "已发布")
        self.assertEqual(report["outcome"], "status_missing")
        self.assertEqual(report["reason"], "list_status_missing")
        self.assertIsNone(report["list_status"])
        self.assertEqual(report["detail_status"], "已发布")
        self.assertFalse(report["comparable"])
        self.assertEqual(report["comparison"], "not_compared")
        self.assertIn("列表行未提供状态", report["reason_text"])
        self.assertTrue(report["follow_up"])
        raw_list = (out / report["evidence"]["list"]["snapshot_ref"]).read_text(encoding="utf-8")
        line = next(l for l in raw_list.splitlines() if l.startswith("row=Q-4001 "))
        self.assertIn("status=-", line)
        self.assertFalse(report["collectible_claimed"])

    def test_contradiction_transient_unknown_each_have_reason_and_follow_up(self):
        cases = {
            "Q-5001": ("contradiction", "list_detail_status_contradiction", True, "different", True, False),
            "Q-6001": ("transient_change", "transient_status_difference", True, "different", True, True),
            "Q-7001": ("unknown_status_word", "unknown_status_word", False, "not_compared", False, False),
        }
        for qid, (outcome, reason, comparable, comparison, stable, transient) in cases.items():
            with self.subTest(qid=qid):
                out, trace, report = self._run(qid)
                self.assertEqual(trace["status"], "ok")
                self.assertEqual(report["outcome"], outcome)
                self.assertEqual(report["reason"], reason)
                self.assertEqual(report["comparable"], comparable)
                self.assertEqual(report["comparison"], comparison)
                self.assertTrue(report["reason_text"])
                self.assertTrue(report["follow_up"])
                self.assertTrue(report["follow_up_codes"])
                self.assertFalse(report["collectible_claimed"])
                self.assertEqual(report["collectible_judgement"], "not_supported")
                if qid == "Q-5001":
                    self.assertEqual(report["list_status"], "已发布")
                    self.assertEqual(report["detail_status"], "草稿")
                    self.assertEqual(report["list_status_canonical"], "published")
                    self.assertEqual(report["detail_status_canonical"], "draft")
                    self.assertEqual(report["list_stability"], "stable")
                    self.assertEqual(report["detail_stability"], "stable")
                    self.assertIn("矛盾", report["reason_text"])
                    self.assertIn("不据列表状态判可收卷", report["follow_up"])
                elif qid == "Q-6001":
                    self.assertEqual(report["list_status"], "已发布")
                    self.assertEqual(report["detail_status"], "发布中")
                    self.assertEqual(report["detail_stability"], "transient")
                    self.assertIn("临时", report["reason_text"])
                    self.assertIn("wait_for_stable_then_recheck", report["follow_up_codes"])
                    self.assertNotIn("list_detail_status_contradiction", report["reason"])
                else:
                    self.assertEqual(report["detail_status"], "神秘待定态")
                    self.assertIsNone(report["detail_status_canonical"])
                    self.assertEqual(report["unknown_sides"], ["detail"])
                    self.assertIn("unknown_status_word", report["reason"])
                    self.assertIn("不比较", report["reason_text"])
                    self.assertIn("confirm_status_word_semantics", report["follow_up_codes"])

    def test_semantic_synonyms_compare_equal(self):
        out, trace, report = self._run("Q-8001")
        self.assertEqual(report["list_status"], "发布")
        self.assertEqual(report["detail_status"], "已发布")
        self.assertEqual(report["list_status_canonical"], "published")
        self.assertEqual(report["detail_status_canonical"], "published")
        self.assertTrue(report["comparable"])
        self.assertEqual(report["comparison"], "equal")
        self.assertEqual(report["outcome"], "consistent")
        self.assertIsNone(qsc.status_semantics("不存在的状态"))
        self.assertIsNone(qsc.status_semantics("  "))
        self.assertEqual(qsc.status_semantics("发布中")["stability"], "transient")

    def test_summary_claim_without_snapshot_status_is_rejected_not_fabricated(self):
        out, trace, report = self._run("Q-3001", "tamper-summary")
        self.assertEqual(report["outcome"], "status_missing")
        trace_file = out / "trace.json"
        tampered = json.loads(trace_file.read_text(encoding="utf-8"))
        tampered["result"]["detail_status"] = "已发布"  # 摘要伪造状态，快照仍无状态字段
        trace_file.write_text(json.dumps(tampered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        check = qsc.assess_status_trace(out, questionnaire_id="Q-3001")
        self.assertEqual(check["outcome"], "evidence_insufficient")
        self.assertEqual(check["reason"], "detail_status_evidence_mismatch")
        self.assertIsNone(check["detail_status"])
        self.assertIsNone(check["detail_status_canonical"])
        self.assertFalse(check["comparable"])
        self.assertEqual(check["comparison"], "not_compared")
        self.assertTrue(check["follow_up"])
        self.assertIn("不凭空生成", check["reason_text"])
        self.assertFalse(check["collectible_claimed"])

    def test_cli_run_assess_interface_and_parameter_boundaries(self):
        out = self.root / "cli-run"
        proc = subprocess.run(
            [sys.executable, str(CLI), "run", "--base-url", self.fixture.origin,
             "--questionnaire-id", "Q-1002", "--run-id", "RUN-CLI", "--round-id", "ROUND-CLI",
             "--out-dir", str(out)],
            capture_output=True, text=True, encoding="utf-8", env=_child_env(), timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        stdout_report = json.loads(proc.stdout)
        self.assertEqual(stdout_report["schema"], qsc.SCHEMA)
        self.assertEqual(stdout_report["outcome"], "consistent")
        self.assertEqual(json.loads((out / "status-report.json").read_text(encoding="utf-8")), stdout_report)

        proc2 = subprocess.run(
            [sys.executable, str(CLI), "assess", "--trace-dir", str(out), "--questionnaire-id", "Q-1002"],
            capture_output=True, text=True, encoding="utf-8", env=_child_env(), timeout=30,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(json.loads(proc2.stdout)["outcome"], "consistent")

        proc3 = subprocess.run(
            [sys.executable, str(CLI), "interface"],
            capture_output=True, text=True, encoding="utf-8", env=_child_env(), timeout=30,
        )
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        iface = json.loads(proc3.stdout)
        self.assertEqual(iface["schema"], qsc.INTERFACE_SCHEMA)
        self.assertEqual(iface["operation_id"], "questionnaire_status_check")
        self.assertEqual(iface["workflow_id"], "questionnaire_status_check")
        self.assertFalse(iface["mutation"])
        self.assertEqual([s["step_id"] for s in iface["fixed_steps"]],
                         ["01-open-list", "02-locate-object", "03-open-detail", "04-read-status"])
        self.assertEqual(iface["allowed_actions"], list(rw.STATUS_ALLOWED_ACTIONS))
        self.assertEqual([p["name"] for p in iface["parameters"]], ["questionnaire_id"])
        self.assertEqual(iface["report_schema"], qsc.SCHEMA)
        self.assertEqual(iface["boundaries"]["collectible_judgement"], "not_supported")
        self.assertIn("python_run", iface["entry_points"])

        # 参数边界：状态操作只接受 questionnaire_id；非法/外站参数在创建输出前拒绝。
        with self.assertRaises(rw.WorkflowInputError):
            rw.validate_parameters({"questionnaire_id": "Q-1002", "target_label": "状态"},
                                   workflow_id=rw.STATUS_WORKFLOW_ID)
        self.assertEqual(rw.validate_parameters({"questionnaire_id": "Q-1002"},
                                                workflow_id=rw.STATUS_WORKFLOW_ID),
                         {"questionnaire_id": "Q-1002"})
        self.assertIn(rw.WORKFLOW_ID, rw.SUPPORTED_WORKFLOWS)
        self.assertIn(rw.STATUS_WORKFLOW_ID, rw.SUPPORTED_WORKFLOWS)
        bad_out = self.root / "external"
        proc4 = subprocess.run(
            [sys.executable, str(CLI), "run", "--base-url", "https://example.invalid",
             "--questionnaire-id", "Q-1002", "--run-id", "RUN-BAD", "--round-id", "ROUND-BAD",
             "--out-dir", str(bad_out)],
            capture_output=True, text=True, encoding="utf-8", env=_child_env(), timeout=30,
        )
        self.assertEqual(proc4.returncode, 2)
        self.assertFalse(bad_out.exists())

    def test_original_linked_target_workflow_still_works_on_same_pages(self):
        out = self.root / "legacy-target"
        trace = rw.run_workflow(
            workflow_id=rw.WORKFLOW_ID,
            base_url=self.fixture.origin,
            questionnaire_id="Q-1002",
            target_label="关联目标",
            run_id="RUN-LEGACY",
            round_id="ROUND-S6",
            out_dir=out,
        )
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(trace["workflow"]["id"], rw.WORKFLOW_ID)
        self.assertEqual(trace["workflow"]["allowed_actions"], list(rw.ALLOWED_ACTIONS))
        self.assertEqual([s["step_id"] for s in trace["steps"]],
                         ["01-open-list", "02-locate-object", "03-open-detail", "04-read-linked-target"])
        self.assertEqual(trace["result"]["linked_target"], "项目乙")
        self.assertNotIn("detail_status", trace["result"])
        self.assertEqual(trace["guard"]["target"], rw.GUARD_TARGET)
        state = json.loads((out / "execution-guard.json").read_text(encoding="utf-8"))
        self.assertEqual(state["target"], rw.GUARD_TARGET)
        self.assertEqual(self.fixture.requests(), ["/questionnaires", "/questionnaires/Q-1002"])
        # 既有模板仍可绑定原工作流的固定步骤（S7 之前不改资产）。
        self.assertEqual([s["step_id"] for s in rw._STEPS_BY_WORKFLOW[rw.WORKFLOW_ID]],
                         ["01-open-list", "02-locate-object", "03-open-detail", "04-read-linked-target"])


if __name__ == "__main__":
    unittest.main()
