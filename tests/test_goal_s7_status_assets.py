# -*- coding: utf-8 -*-
"""LH-GOAL-REVIEW S7：第二项标准操作（状态核对）接入资产与正式入口。

单条命令终验（两通道全流程 + 同轮证据复用零重复导航）：
    python -m unittest tests.test_goal_s7_status_assets -v
"""
import contextlib
import html
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for _path in (SCRIPTS, TESTS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import ego_browser_channel as ego  # noqa: E402
import hybrid_entry as he  # noqa: E402
import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402
from test_goal_s6_status_check import ROWS  # noqa: E402

STATUS = rw.STATUS_WORKFLOW_ID
OLD = rw.WORKFLOW_ID
PROJECT = "s7-status-proj"
ENV = "local"
VERSION = "v1"


def _page(title, body):
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{html.escape(title)}</title><link rel="icon" href="data:,">'
        '</head>'
        f'<body>{body}</body></html>'
    )


class MutableStatusFixture:
    """仅 127.0.0.1 的可变本地夹具：可隐藏指定对象详情状态以触发资产失效停止。"""

    def __init__(self):
        self.rows = [dict(row) for row in ROWS]
        self.hide_detail_status = set()
        self._requests = []
        self._lock = threading.Lock()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                path = urlsplit(self.path).path
                fixture._record(path)
                if path == "/questionnaires":
                    status, body = 200, fixture._render_list()
                elif path.startswith("/questionnaires/"):
                    qid = path.rsplit("/", 1)[-1]
                    if any(row["id"] == qid for row in fixture.rows):
                        status, body = 200, fixture._render_detail(qid)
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

    def _record(self, path):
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

    def _render_list(self):
        items = []
        for row in self.rows:
            rid = html.escape(row["id"], quote=True)
            status_html = ""
            if row["list_status"] is not None:
                status_html = (
                    '<span data-role="questionnaire-status">'
                    f'{html.escape(row["list_status"])}</span> '
                )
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

    def _render_detail(self, requested_id):
        row = next(item for item in self.rows if item["id"] == requested_id)
        effective_id = row.get("effective_id") or requested_id
        name = row.get("effective_name") or row["name"]
        fields = [("问卷名称", name)]
        if row["detail_status"] is not None and requested_id not in self.hide_detail_status:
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
            '<main data-page="questionnaire_detail" '
            f'data-questionnaire-id="{html.escape(effective_id, quote=True)}">'
            f'<h1 data-role="questionnaire-title">{html.escape(name)}</h1>'
            f'<p data-role="requested-id">请求编号：{html.escape(requested_id)}</p>'
            f'<dl data-role="detail-fields">{nodes}</dl>'
            '</main>'
        )
        return _page("问卷详情", body)


@contextlib.contextmanager
def fixture_server():
    fixture = MutableStatusFixture()
    try:
        yield fixture
    finally:
        fixture.close()


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _run(base, store, out, *, qid, run_id, round_id, channel="local-playwright",
         workflow_id=STATUS, **extra):
    return he.run_entry(
        store, project=PROJECT, environment=ENV, version=VERSION, base_url=base,
        questionnaire_id=qid, run_id=run_id, round_id=round_id, out_dir=out,
        workflow_id=workflow_id, channel=channel, channel_origin="explicit_argument",
        **extra,
    )


def _verify(base, store, out, *, qid, run_id, round_id, channel="local-playwright",
            workflow_id=STATUS, **extra):
    return he.verify_entry(
        store, project=PROJECT, environment=ENV, version=VERSION, base_url=base,
        questionnaire_id=qid, run_id=run_id, round_id=round_id, out_dir=out,
        workflow_id=workflow_id, channel=channel, channel_origin="explicit_argument",
        **extra,
    )


class S7StatusAssetFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="s7-status-")
        self.root = Path(self.tmp.name)
        self.store = str(self.root / "templates.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_channels_status_asset_full_flow_and_same_round_zero_renavigation(self):
        """本地真实执行：两通道 × 探索→独立复验→换对象命中→同轮复用0请求→未知转AI→失效停止。"""
        with fixture_server() as fx:
            base = fx.origin
            for channel in ("local-playwright", "ego-browser"):
                with self.subTest(channel=channel):
                    fx.hide_detail_status.clear()
                    tag = channel.replace("-", "_")
                    channel_root = self.root / tag
                    channel_root.mkdir(parents=True, exist_ok=True)
                    self.store = str(channel_root / "templates.json")
                    # 1) 探索创建候选：状态操作只按 questionnaire_id 参数化，不串用旧操作 target_label。
                    fx.reset_requests()
                    explore_out = self.root / f"{tag}-explore"
                    report = _run(base, self.store, explore_out, qid="Q-1002",
                                  run_id=f"S7-{tag}-R1", round_id=f"S7-{tag}-RD1",
                                  channel=channel)
                    self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-1002"])
                    self.assertEqual(report["execution"]["mode"], "explore")
                    self.assertFalse(report["execution"]["template_hit"])
                    self.assertEqual(report["binding"]["workflow_id"], STATUS)
                    self.assertEqual(report["channel"]["used"], channel)
                    self.assertEqual(report["adjudication"]["verdict"],
                                     "pending_independent_expectation")
                    self.assertTrue(report["handoff"]["to_ai"])
                    template = hts.load_store(self.store)["templates"]
                    self.assertEqual(len(template), 1)
                    self.assertEqual(template[0]["workflow_id"], STATUS)
                    self.assertEqual([p["name"] for p in template[0]["parameters"]],
                                     ["questionnaire_id"])
                    self.assertEqual(template[0]["status"], "candidate")
                    self.assertEqual(report["execution"]["status_check"]["outcome"],
                                     "consistent")
                    self.assertTrue((explore_out / "status-report.json").is_file())
                    if channel == "ego-browser":
                        self.assertTrue(report["channel"]["ego"]["verification"]["evidence_verified"])
                        self.assertTrue(report["channel"]["ego"]["verification"]["object_matched"])
                        self.assertEqual(report["channel"]["ego"]["verification"]["workflow_id"],
                                         STATUS)

                    # 2) 独立复验晋级：显式独立预期来自调用方，不读观测值。
                    fx.reset_requests()
                    verify_out = self.root / f"{tag}-verify"
                    expected = {"list_status": "已发布", "detail_status": "已发布"}
                    report = _verify(
                        base, self.store, verify_out, qid="Q-1002",
                        run_id=f"S7-{tag}-R2", round_id=f"S7-{tag}-RD2",
                        channel=channel, requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status=expected,
                    )
                    self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-1002"])
                    self.assertTrue(report["execution"]["promoted"])
                    self.assertEqual(report["execution"]["template_status_after"], "verified")
                    self.assertEqual(report["adjudication"]["verdict"], "passed")
                    self.assertEqual(report["execution"]["criterion"],
                                     {"field": "status_observations", "equals": expected})
                    self.assertEqual(report["execution"]["status_check"]["outcome"],
                                     "consistent")
                    self.assertTrue(report["execution"]["status_check"]["expectation"]["matched"])
                    self.assertFalse(report["handoff"]["to_ai"])

                    # 3) 参数化换对象复用：同一 verified 模板命中 Q-8001（列表“发布”/详情“已发布”，语义一致）。
                    fx.reset_requests()
                    hit_out = self.root / f"{tag}-hit"
                    report = _run(
                        base, self.store, hit_out, qid="Q-8001",
                        run_id=f"S7-{tag}-R3", round_id=f"S7-{tag}-RD3",
                        channel=channel, requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status={"outcome": "consistent", "list_status": "发布",
                                         "detail_status": "已发布"},
                    )
                    self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-8001"])
                    self.assertEqual(report["execution"]["mode"], "template_hit")
                    self.assertTrue(report["execution"]["template_hit"])
                    self.assertFalse(report["execution"]["evidence_reused"])
                    self.assertEqual(report["execution"]["template_status_after"], "verified")
                    self.assertEqual(report["execution"]["status_check"]["outcome"], "consistent")
                    self.assertEqual(report["adjudication"]["verdict"], "passed")
                    self.assertFalse(report["handoff"]["to_ai"])
                    self.assertEqual(report["execution"]["hit_savings"]["skipped_page_open_count"], 0)
                    self.assertEqual(report["execution"]["hit_savings"]["page_operations_executed"], 2)
                    self.assertIn("未复用同轮证据时，模板命中仍实际执行固定只读步骤，不跳过页面读取",
                                  report["execution"]["hit_savings"]["boundaries"])
                    tdata = hts.load_store(self.store)["templates"][0]
                    self.assertEqual(len(tdata["hits"]), 1)

                    # 4) 同轮证据复用：同一 run/round/操作/对象/通道，实际零请求、零页面打开。
                    fx.reset_requests()
                    reuse_out = self.root / f"{tag}-reuse"
                    report = _run(
                        base, self.store, reuse_out, qid="Q-8001",
                        run_id=f"S7-{tag}-R3", round_id=f"S7-{tag}-RD3",
                        channel=channel, reuse_trace_dir=str(hit_out),
                        requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status={"outcome": "consistent",
                                         "list_status": "发布", "detail_status": "已发布"},
                    )
                    self.assertEqual(fx.requests(), [],
                                     "同轮复用不得重新打开或导航任何已有/新页面")
                    self.assertEqual(report["execution"]["mode"], "template_hit")
                    self.assertTrue(report["execution"]["evidence_reused"])
                    self.assertTrue(report["execution"]["same_round_evidence"]["reused"])
                    self.assertEqual(
                        report["execution"]["same_round_evidence"]["skipped_steps"],
                        ["01-open-list", "02-locate-object", "03-open-detail", "04-read-status"],
                    )
                    self.assertEqual(
                        report["execution"]["same_round_evidence"]["skipped_navigation_actions"],
                        ["open_questionnaire_list", "open_questionnaire_detail"],
                    )
                    self.assertEqual(report["execution"]["same_round_evidence"]["skipped_page_open_count"], 2)
                    self.assertEqual(report["execution"]["hit_savings"]["page_operations_executed"], 0)
                    self.assertEqual(report["execution"]["trace_sha256"],
                                     hts._sha256_file(hit_out / "trace.json"))
                    self.assertEqual(hts._sha256_file(reuse_out / "trace.json"),
                                     hts._sha256_file(hit_out / "trace.json"))
                    self.assertEqual(len(hts.load_store(self.store)["templates"][0]["hits"]), 1)
                    self.assertTrue((reuse_out / "status-report.json").is_file())
                    self.assertEqual(report["adjudication"]["verdict"], "passed")
                    if channel == "ego-browser":
                        self.assertTrue(report["channel"]["ego"]["verification"]["evidence_verified"])
                        self.assertTrue(report["channel"]["ego"]["verification"]["object_matched"])

                    # 5) 复用边界：错轮/错对象/证据被改动时拒绝且零请求，不偷偷重新打开页面。
                    for label, kwargs in (
                        ("wrong_round", dict(run_id=f"S7-{tag}-R3", round_id=f"S7-{tag}-RD9")),
                        ("wrong_object", dict(run_id=f"S7-{tag}-R3",
                                              round_id=f"S7-{tag}-RD3", qid="Q-7001")),
                    ):
                        fx.reset_requests()
                        with self.assertRaises(hts.TemplateInputError) as ctx:
                            _run(base, self.store, self.root / f"{tag}-reject-{label}",
                                 qid=kwargs.get("qid", "Q-8001"),
                                 run_id=kwargs["run_id"], round_id=kwargs["round_id"],
                                 channel=channel, reuse_trace_dir=str(hit_out),
                                 requirement_source="docs/requirements/S7-STATUS.md#status",
                                 expected_status={"outcome": "consistent"})
                        self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
                        self.assertEqual(fx.requests(), [],
                                         f"{label} 拒绝复用时也不得重新打开页面")
                    fx.reset_requests()
                    tampered = self.root / f"{tag}-tampered"
                    shutil.copytree(hit_out, tampered)
                    ev = next((tampered / "evidence").glob("*.txt"))
                    ev.write_text(ev.read_text(encoding="utf-8") + "tamper\n", encoding="utf-8")
                    with self.assertRaises(hts.TemplateInputError) as ctx:
                        _run(base, self.store, self.root / f"{tag}-reject-tamper",
                             qid="Q-8001", run_id=f"S7-{tag}-R3",
                             round_id=f"S7-{tag}-RD3", channel=channel,
                             reuse_trace_dir=str(tampered),
                             requirement_source="docs/requirements/S7-STATUS.md#status",
                             expected_status={"outcome": "consistent"})
                    self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
                    self.assertEqual(fx.requests(), [])

                    # 6) 未知状态词：模板仍可靠命中，但裁决不判通过、转 AI/人工。
                    fx.reset_requests()
                    unknown_out = self.root / f"{tag}-unknown"
                    report = _run(
                        base, self.store, unknown_out, qid="Q-7001",
                        run_id=f"S7-{tag}-R4", round_id=f"S7-{tag}-RD4",
                        channel=channel, requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status={"outcome": "consistent"},
                    )
                    self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-7001"])
                    self.assertEqual(report["execution"]["mode"], "template_hit")
                    self.assertFalse(report["execution"]["template_invalidated"])
                    self.assertEqual(report["execution"]["template_status_after"], "verified")
                    self.assertEqual(report["execution"]["status_check"]["outcome"],
                                     "unknown_status_word")
                    self.assertEqual(report["adjudication"]["verdict"], "unknown")
                    self.assertEqual(report["adjudication"]["reason"], "unknown_status_word")
                    self.assertTrue(report["adjudication"]["handoff_to_ai"])
                    self.assertTrue(report["handoff"]["to_ai"])
                    self.assertIn("unknown_status_word", report["handoff"]["reason_codes"])
                    self.assertNotEqual(report["adjudication"]["verdict"], "passed")

                    # 7) 失效停止：页面移除详情状态 → 命中失败停用资产并保留首败。
                    fx.hide_detail_status.add("Q-8001")
                    fx.reset_requests()
                    invalid_out = self.root / f"{tag}-invalidate"
                    report = _run(
                        base, self.store, invalid_out, qid="Q-8001",
                        run_id=f"S7-{tag}-R5", round_id=f"S7-{tag}-RD5",
                        channel=channel, requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status={"outcome": "consistent"},
                    )
                    self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-8001"])
                    self.assertTrue(report["execution"]["template_hit"])
                    self.assertTrue(report["execution"]["template_invalidated"])
                    self.assertEqual(report["execution"]["template_status_after"], "disabled")
                    self.assertEqual(report["execution"]["status_check"]["outcome"], "status_missing")
                    self.assertTrue(report["handoff"]["to_ai"])
                    self.assertIn("template_disabled_after_failure", report["handoff"]["reason_codes"])
                    saved = hts.load_store(self.store)["templates"][0]
                    self.assertEqual(saved["status"], "disabled")
                    self.assertIsNotNone(saved["first_failure"])
                    first_failure = dict(saved["first_failure"])

                    # 8) 停用后停止复用旧资产：不再命中，走探索/转 AI；首败不被覆盖。
                    fx.reset_requests()
                    after_out = self.root / f"{tag}-after-disabled"
                    report = _run(
                        base, self.store, after_out, qid="Q-8001",
                        run_id=f"S7-{tag}-R6", round_id=f"S7-{tag}-RD6",
                        channel=channel, requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status={"outcome": "consistent"},
                    )
                    self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-8001"])
                    self.assertEqual(report["plan"]["asset_decision"], "explore")
                    self.assertEqual(report["plan"]["reason"], "template_disabled")
                    self.assertFalse(report["execution"]["template_hit"])
                    self.assertTrue(report["handoff"]["to_ai"])
                    after_saved = hts.load_store(self.store)["templates"][0]
                    self.assertEqual(after_saved["status"], "disabled")
                    self.assertEqual(after_saved["first_failure"], first_failure)

    def test_old_template_compatibility_and_cross_operation_isolation(self):
        """第一条旧模板在混合库中继续可用；状态操作不串用旧资产，旧操作也不串用状态资产。"""
        with fixture_server() as fx:
            base = fx.origin
            # 先建立旧操作 verified 模板
            _run(base, self.store, self.root / "old-explore", qid="Q-1002",
                 run_id="S7-OLD-R1", round_id="S7-OLD-RD1", workflow_id=OLD)
            report = _verify(
                base, self.store, self.root / "old-verify", qid="Q-1002",
                run_id="S7-OLD-R2", round_id="S7-OLD-RD2", workflow_id=OLD,
                requirement_source="docs/requirements/S7-OLD.md#linked-target",
                expected_target="项目乙",
            )
            self.assertTrue(report["execution"]["promoted"])
            self.assertEqual(report["execution"]["criterion"],
                             {"field": "linked_target", "equals": "项目乙"})
            old_id = [t for t in hts.load_store(self.store)["templates"]
                      if t["workflow_id"] == OLD][0]["template_id"]

            plan_old = he.plan_asset(self.store, project=PROJECT, environment=ENV,
                                     version=VERSION, workflow_id=OLD)
            plan_status = he.plan_asset(self.store, project=PROJECT, environment=ENV,
                                        version=VERSION, workflow_id=STATUS)
            self.assertEqual(plan_old["asset_decision"], "use_verified_template")
            self.assertEqual(plan_old["matched_template_id"], old_id)
            self.assertEqual(plan_status["asset_decision"], "explore")
            self.assertIsNone(plan_status["matched_template_id"])

            # 同一绑定下状态操作不得命中旧模板：走探索创建自己的候选。
            fx.reset_requests()
            report = _run(base, self.store, self.root / "status-not-old-hit", qid="Q-1002",
                          run_id="S7-MIX-R1", round_id="S7-MIX-RD1", workflow_id=STATUS)
            self.assertEqual(report["execution"]["mode"], "explore")
            self.assertFalse(report["execution"]["template_hit"])
            self.assertEqual(report["binding"]["workflow_id"], STATUS)
            templates = hts.load_store(self.store)["templates"]
            self.assertEqual(sorted(t["workflow_id"] for t in templates), sorted([OLD, STATUS]))
            self.assertEqual(len({t["template_id"] for t in templates}), 2)

            # 独立预期必须来自调用方且不得用观测值补齐：错误预期不得晋级状态候选。
            fx.reset_requests()
            report = _verify(
                base, self.store, self.root / "status-wrong-expectation", qid="Q-1002",
                run_id="S7-MIX-R2", round_id="S7-MIX-RD2", workflow_id=STATUS,
                requirement_source="docs/requirements/S7-STATUS.md#status",
                expected_status={"detail_status": "草稿"},
            )
            self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-1002"])
            self.assertFalse(report["execution"]["promoted"])
            self.assertEqual(report["execution"]["verdict"], "conflict")
            self.assertEqual(report["execution"]["reason"], "requirement_conflict")
            self.assertEqual(report["execution"]["template_status_after"], "candidate")
            self.assertTrue(report["handoff"]["to_ai"])
            status_template = [t for t in hts.load_store(self.store)["templates"]
                               if t["workflow_id"] == STATUS][0]
            self.assertEqual(status_template["status"], "candidate")
            self.assertEqual(len(status_template["verification_attempts"]), 1)

            # 旧操作独立复验/命中不受状态模板影响，且用旧流程字段仍正常。
            fx.reset_requests()
            report = _run(base, self.store, self.root / "old-hit", qid="Q-1001",
                          run_id="S7-OLD-R3", round_id="S7-OLD-RD3", workflow_id=OLD,
                          requirement_source="docs/requirements/S7-OLD.md#linked-target",
                          expected_target="项目甲")
            self.assertEqual(fx.requests(), ["/questionnaires", "/questionnaires/Q-1001"])
            self.assertEqual(report["execution"]["mode"], "template_hit")
            self.assertTrue(report["execution"]["template_hit"])
            self.assertEqual(report["adjudication"]["verdict"], "passed")
            self.assertEqual(report["adjudication"]["criterion"]["field"], "linked_target")

            # 期望字段禁止串用：状态入口不接受 expected_target，旧入口不接受 expected_status。
            with self.assertRaises(hts.TemplateInputError) as ctx:
                _verify(base, self.store, self.root / "cross-1", qid="Q-1002",
                        run_id="S7-X1", round_id="S7-XRD1", workflow_id=STATUS,
                        requirement_source="docs/requirements/S7-OLD.md#linked-target",
                        expected_target="项目乙")
            self.assertEqual(ctx.exception.code, "invalid_expectation")
            with self.assertRaises(hts.TemplateInputError) as ctx:
                _verify(base, self.store, self.root / "cross-2", qid="Q-1002",
                        run_id="S7-X2", round_id="S7-XRD2", workflow_id=OLD,
                        requirement_source="docs/requirements/S7-STATUS.md#status",
                        expected_status={"outcome": "consistent"})
            self.assertEqual(ctx.exception.code, "invalid_expectation")

    def test_cli_status_plan_verify_expected_json_and_reuse_rejected_on_verify(self):
        """CLI 正式入口参数打通：状态计划识别操作、verify 拒绝同轮复用、audit 自动识别状态操作。"""
        with fixture_server() as fx:
            base = fx.origin
            import io
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                plan_code = he.main(["plan", "--store", self.store, "--project", PROJECT,
                                     "--environment", ENV, "--version", VERSION,
                                     "--workflow", STATUS])
            self.assertEqual(plan_code, 0,
                             "未建立资产前 plan --workflow 状态应输出可规划 JSON")
            self.assertEqual(json.loads(out.getvalue())["workflow_id"], STATUS)
            # 建立候选并通过 CLI 独立复验（唯一一次真实本地运行）
            _run(base, self.store, self.root / "cli-explore", qid="Q-1002",
                 run_id="S7-CLI-R1", round_id="S7-CLI-RD1")
            with contextlib.redirect_stdout(io.StringIO()):
                code = he.main([
                    "verify", "--store", self.store, "--project", PROJECT,
                    "--environment", ENV, "--version", VERSION, "--workflow", STATUS,
                    "--base-url", base, "--questionnaire-id", "Q-1002",
                    "--run-id", "S7-CLI-R2", "--round-id", "S7-CLI-RD2",
                    "--out-dir", str(self.root / "cli-verify"),
                    "--requirement-source", "docs/requirements/S7-STATUS.md#status",
                    "--expected-status-json",
                    '{"list_status":"已发布","detail_status":"已发布"}',
                ])
            self.assertEqual(code, 0)
            verify_dir = self.root / "cli-verify"
            self.assertTrue(_load(verify_dir / "entry-report.json")["execution"]["promoted"])
            self.assertEqual(_load(verify_dir / "entry-report.json")["binding"]["workflow_id"],
                             STATUS)
            # verify 携带 --reuse-trace-dir 必须拒绝（独立复验需新轮次）
            fx.reset_requests()
            with contextlib.redirect_stderr(io.StringIO()):
                code = he.main([
                    "verify", "--store", self.store, "--project", PROJECT,
                    "--environment", ENV, "--version", VERSION, "--workflow", STATUS,
                    "--base-url", base, "--questionnaire-id", "Q-1002",
                    "--run-id", "S7-CLI-R2", "--round-id", "S7-CLI-RD2",
                    "--out-dir", str(self.root / "cli-verify-reuse"),
                    "--requirement-source", "docs/requirements/S7-STATUS.md#status",
                    "--expected-status-json", '{"outcome":"consistent"}',
                    "--reuse-trace-dir", str(verify_dir),
                ])
            self.assertEqual(code, 2)
            self.assertEqual(fx.requests(), [])
            # audit 自动识别 trace 的状态操作，按显式预期裁决
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = he.main([
                    "audit", "--trace-dir", str(verify_dir),
                    "--questionnaire-id", "Q-1002",
                    "--requirement-source", "docs/requirements/S7-STATUS.md#status",
                    "--expected-status-json", '{"outcome":"consistent"}',
                ])
            self.assertEqual(code, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["workflow_id"], STATUS)
            self.assertEqual(payload["verdict"], "passed")
            self.assertEqual(payload["criterion"]["field"], "status_observations")


if __name__ == "__main__":
    unittest.main(verbosity=2)
