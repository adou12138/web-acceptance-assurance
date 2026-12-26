"""E5-02 受控业务功能交互验证（LIVE-01～LIVE-16）。

真实无头 Chrome（Playwright）打开本地受控页面，按场景执行真实点击/输入/悬浮/延迟加载，
用页面独立状态（window.__liveState 与动作日志）判断结果；观察与桥接脚本消费同一份页面
采集结果。浏览器/Playwright 不可用时整模块跳过，不伪造 PASS。
"""
from __future__ import annotations

import functools
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SITE = ROOT / "tests" / "fixtures" / "live_site"
OBSERVER = (SCRIPTS / "browser_observer.js").read_text(encoding="utf-8")
sys.path.insert(0, str(SCRIPTS))

import blockage_recovery as br  # noqa: E402
import exploration_runner as er  # noqa: E402
import observation_bridge as ob  # noqa: E402
import task_pool as tp  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - 无 playwright 时跳过
    sync_playwright = None


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return


class LiveSiteCase(unittest.TestCase):
    playwright = None
    browser = None
    base = ""
    server = None

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("playwright 未安装：跳过真实受控页面交互")
        handler = functools.partial(_QuietHandler, directory=str(SITE))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}/index.html"
        try:
            cls.playwright = sync_playwright().start()
            cls.browser = cls.playwright.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # pragma: no cover
            if cls.playwright:
                cls.playwright.stop()
            cls.server.shutdown()
            raise unittest.SkipTest(f"浏览器不可用，跳过真实交互：{exc}")

    @classmethod
    def tearDownClass(cls):
        if cls.browser:
            cls.browser.close()
        if cls.playwright:
            cls.playwright.stop()
        if cls.server:
            cls.server.shutdown()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 900, "height": 700})
        self.addCleanup(self.context.close)

    def open(self, live, recover=False):
        page = self.context.new_page()
        url = f"{self.base}?live={live}&reset=1" + ("&recover=1" if recover else "")
        page.goto(url)
        return page

    def state(self, page):
        return page.evaluate("() => window.__liveState()")

    def collect(self, page, options=None):
        js = "(opts) => { const api = " + OBSERVER + "; return api.collect(opts || {}); }"
        return page.evaluate(js, options or {})

    def open_editor(self, page):
        page.click(".edit-btn[data-id='Q1']")

    def test_live_01_name_save_normal_no_false_alarm(self):
        page = self.open("01")
        self.open_editor(page)
        page.fill("#name", "新名称甲")
        page.click("#save")
        state = self.state(page)
        item = state["items"][0]
        self.assertEqual(item["name"], "新名称甲")
        self.assertEqual(item["remark"], "季度调研原备注")
        self.assertEqual(page.inner_text("#toast"), "保存成功")
        page.click("#reenter")
        self.assertEqual(page.input_value("#name"), "新名称甲")
        self.assertEqual(page.input_value("#remark"), "季度调研原备注")
        obs = self.collect(page)
        self.assertFalse([f for f in obs["findings"] if f.get("severity") == "high"], "正常结果不误报高严重问题")

    def test_live_02_name_ok_but_remark_cleared_independent_obligations(self):
        page = self.open("02")
        self.open_editor(page)
        page.fill("#name", "新名称乙")
        page.fill("#remark", "应保留的备注")
        page.click("#save")
        state = self.state(page)
        item = state["items"][0]
        obligations = [
            {"check": "名称修改正确", "expected": "新名称乙", "actual": item["name"],
             "matched": item["name"] == "新名称乙"},
            {"check": "备注保持不变", "expected": "应保留的备注", "actual": item["remark"],
             "matched": item["remark"] == "应保留的备注"},
        ]
        self.assertEqual([o["matched"] for o in obligations], [True, False],
                          "同一操作必须分别判定名称正确与备注异常，不得整体通过")
        self.assertEqual(page.inner_text("#toast"), "保存成功")
        # 独立状态变化记录（页面动作日志）也保留输入与落库差异
        saves = [a for a in state["actions"] if a["action"] == "点击保存"]
        self.assertEqual(len(saves), 1)

    def test_live_03_success_toast_but_reenter_restores_old(self):
        page = self.open("03")
        self.open_editor(page)
        page.fill("#name", "临时名称丙")
        page.click("#save")
        self.assertEqual(page.inner_text("#toast"), "保存成功")
        self.assertEqual(page.input_value("#name"), "临时名称丙")
        page.click("#reenter")
        self.assertEqual(page.input_value("#name"), "客户满意度调查",
                         "重新进入后恢复旧值：保存提示与最终结果矛盾")
        self.assertEqual(self.state(page)["items"][0]["name"], "客户满意度调查")

    def test_live_04_long_list_tail_anomaly_and_observation_completeness(self):
        page = self.open("04")
        tail = page.evaluate("() => document.querySelector('#longlist').lastElementChild.textContent")
        self.assertIn("末项异常", tail)
        bounded = self.collect(page, {"maxElements": 60})
        limits = bounded["observation_limits"]
        self.assertTrue(limits["truncated"])
        self.assertTrue(limits["requires_expansion"])
        self.assertTrue(limits["coverage"]["truncated"])
        self.assertLess(limits["coverage"]["scannedNodes"], limits["coverage"]["totalNodes"])
        self.assertTrue(limits["unobserved_scope"])
        # 观察桥接消费同一结果：截断不能静默丢弃，必须生成待展开条目
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "bounded.json"
            src.write_text(json.dumps(bounded, ensure_ascii=False), encoding="utf-8")
            items = ob.build_items(bounded, self.base + "?live=04", ["REQ-LIVE-04"], "tester", src)
        limit_items = [i for i in items if i["id"] == "OBS-observation-limits"]
        self.assertEqual(len(limit_items), 1)
        self.assertEqual(limit_items[0]["status"], "NOT_RUN")
        # 完整重新采集（等异步区加载完成后）覆盖全量节点，证明未观察部分不是不存在
        page.wait_for_timeout(600)
        full = self.collect(page, {"maxElements": 20000})
        self.assertFalse(full["coverage"]["truncated"])
        self.assertFalse(full["observation_limits"]["requires_expansion"])

    def test_live_05_hover_tip_wrong_text(self):
        page = self.open("05")
        self.open_editor(page)
        expected = page.get_attribute("#tip-wrap", "data-expected-tip")
        page.hover("#tip-trigger")
        self.assertTrue(page.is_visible("#tip"))
        actual = page.inner_text("#tip")
        self.assertEqual(expected, "下载 Excel 报表")
        self.assertEqual(actual, "下载 TXT 报表")
        self.assertNotEqual(actual, expected)
        hover = [a for a in self.state(page)["actions"] if a["action"] == "悬浮导出按钮"]
        self.assertEqual(hover[0]["tip"], "下载 TXT 报表")

    def test_live_06_copy_field_inconsistent(self):
        page = self.open("06")
        self.open_editor(page)
        page.click("#copy-btn")
        state = self.state(page)
        self.assertEqual(len(state["items"]), 2)
        src, clone = state["items"]
        self.assertTrue(clone["name"].endswith("（副本）"))
        self.assertEqual(src["remark"], "季度调研原备注")
        self.assertEqual(clone["remark"], "", "复制后备注未继承，字段不一致")
        list_text = page.inner_text("#qlist")
        self.assertIn("备注：（空）", list_text)

    def test_live_07_same_structure_data_changed_no_reuse(self):
        page = self.open("07")
        self.open_editor(page)
        page.fill("#name", "数据已变更")
        page.click("#save")
        self.assertEqual(self.state(page)["items"][0]["name"], "数据已变更")
        obj = {"id": "OBJ-QLIVE", "environment": "test", "object": "问卷Q1", "account": "tester",
               "role": "编辑者", "state": "草稿", "prepared_source": "受控页面初始化",
               "last_verified": "2026-12-26T09:00:00+08:00", "scope": "仅本轮",
               "cleanup_responsibility": "场景结束重置", "last_verified_evidence": "初始名称=客户满意度调查",
               "affected_by_ops": ["保存改名：名称=数据已变更"], "side_effect_pending": True}
        res = br.assess_reuse([obj], {"environment": "test", "account": "tester", "role": "编辑者",
                                      "purpose": "normal"})
        self.assertEqual(res["reusable_ids"], [], "页面结构相同但业务数据已变，不得复用旧状态")

    def test_live_08_five_step_operation_halts_on_second_step_anomaly(self):
        page = self.open("08")
        tasks = [{"id": f"M{i}", "disposition": "ready", "requires_write": False, "risk": "low",
                  "page_known": True, "side_effect_pending": False,
                  "authorization": {"tier": "readonly", "decision": "allowed"}} for i in range(1, 6)]
        plan = tp.plan_deterministic_batch(tasks, {"deterministic_batch": True}, max_batch=5)
        self.assertEqual(plan["step_ids"], ["M1", "M2", "M3", "M4", "M5"])
        page.click("#step-btn")
        page.click("#step-btn")
        self.assertIn("步骤2异常", page.inner_text("#step-msg"))
        self.assertEqual(page.inner_text("#step-reached"), "当前步骤：2")
        progress = tp.evaluate_batch_progress(plan, {"M1": {"status": "PASS"},
                                                     "M2": {"status": "FAIL", "reason": "步骤2异常"}})
        self.assertEqual(progress["halted_at"], "M2")
        self.assertEqual(progress["not_run"], ["M3", "M4", "M5"])
        self.assertFalse(progress["batch_complete"])
        wizard = [a for a in self.state(page)["actions"] if a["action"].startswith(("执行第", "第二步", "完成第"))]
        self.assertEqual(len(wizard), 2, "后续步骤实际未执行，动作日志可独立核对")
        self.assertFalse([a for a in wizard if "第3步" in a["action"] or "第4步" in a["action"]])

    def test_live_09_publish_blocked_then_recovered_and_retested(self):
        page = self.open("09")
        self.assertTrue(page.is_disabled("#publish"))
        self.assertIn("受阻", page.inner_text("#publish-status"))
        blocked_task = {"id": "T-PUB", "disposition": "blocked", "risk": "medium",
                        "requires_write": True, "page_known": True, "side_effect_pending": False,
                        "authorization": {"tier": "write_recoverable", "decision": "allowed"}}
        self.assertEqual(tp.plan_deterministic_batch([blocked_task], {"deterministic_batch": True})["step_ids"], [])
        page.goto(self.base + "?live=09&recover=1")
        self.assertFalse(page.is_disabled("#publish"))
        page.click("#publish")
        state = self.state(page)
        self.assertTrue(state["published"])
        self.assertEqual(page.inner_text("#publish-status"), "已发布")
        self.assertTrue([a for a in state["actions"] if a["action"] == "点击发布"],
                        "恢复后必须实际补测，不得只改状态字段")

    def test_live_10_one_object_blocked_other_task_runs(self):
        page = self.open("10")
        self.assertTrue(page.is_disabled("#publish"))
        self.open_editor(page)
        page.fill("#name", "独立任务成功")
        page.click("#save")
        state = self.state(page)
        self.assertEqual(state["items"][0]["name"], "独立任务成功")
        self.assertFalse(state["published"])
        tasks = [{"id": "T-A", "disposition": "blocked", "risk": "medium", "requires_write": True},
                 {"id": "T-B", "disposition": "ready", "requires_write": False, "risk": "low",
                  "page_known": True, "side_effect_pending": False,
                  "authorization": {"tier": "readonly", "decision": "allowed"}}]
        plan = tp.plan_deterministic_batch(tasks, {"deterministic_batch": True})
        self.assertEqual(plan["step_ids"], ["T-B"])
        actions = [a["action"] for a in state["actions"]]
        self.assertIn("点击保存", actions)
        self.assertNotIn("点击发布", actions)

    def test_live_11_last_operation_new_entry_enters_schedule(self):
        page = self.open("11")
        self.open_editor(page)
        page.fill("#name", "末步保存")
        page.click("#save")
        self.assertTrue(page.is_visible("#new-entry"))
        state = self.state(page)
        self.assertTrue(any(a["action"].startswith("新入口出现") for a in state["actions"]))
        # 原队列空但仍有未处置候选 → 不得停机，也不得判为已收敛
        stop = er.evaluate_stop({"ready": 0, "unprocessed_candidates": 1}, [1], 2)
        self.assertFalse(stop["stop"])
        self.assertEqual(stop["status"], "further_review_required")
        candidate = {"id": "T-STATS", "disposition": "ready", "requires_write": False, "risk": "low",
                     "page_known": True, "side_effect_pending": False,
                     "authorization": {"tier": "readonly", "decision": "allowed"}}
        plan = tp.plan_deterministic_batch([candidate], {"deterministic_batch": True})
        self.assertEqual(plan["step_ids"], ["T-STATS"], "计划外候选可进入实际调度")

    def test_live_12_same_action_different_expectations_not_merged(self):
        page = self.open("12")
        self.open_editor(page)
        page.fill("#name", "统一动作名称")
        page.fill("#remark", "应保留备注")
        page.click("#save")
        item = self.state(page)["items"][0]
        assertions = [{"check": "名称修改", "matched": item["name"] == "统一动作名称"},
                      {"check": "备注保持", "matched": item["remark"] == "应保留备注"}]
        self.assertEqual([a["matched"] for a in assertions], [True, False])
        task = {"id": "T-LIVE12", "disposition": "ready", "result": {"status": "PASS", "assertions": assertions}}
        audit = tp.audit_tasks([task])
        self.assertIn("pass_contradicts_assertions", [p["kind"] for p in audit["problems"]])

    def test_live_13_target_ok_related_region_stale(self):
        page = self.open("13")
        self.open_editor(page)
        page.fill("#name", "目标修改成功")
        page.click("#save")
        self.assertEqual(page.inner_text("#toast"), "保存成功")
        self.assertEqual(self.state(page)["items"][0]["name"], "目标修改成功")
        page.wait_for_timeout(700)
        related = page.inner_text("#related-body")
        self.assertIn("名称=客户满意度调查", related)
        self.assertNotEqual(related.strip(), "", "关联区域不是空态，而是保留了旧值")
        self.assertNotIn("目标修改成功", related)

    def test_live_14_delayed_loading_not_misjudged_absent(self):
        page = self.open("14")
        before = self.collect(page)
        limits = before["observation_limits"]
        kinds = [i["kind"] for i in limits["items"]]
        self.assertIn("pending_region", kinds)
        self.assertTrue(limits["requires_expansion"])
        self.assertIn("加载中", limits["reason"])
        page.wait_for_timeout(700)
        after = self.collect(page)
        self.assertFalse(after["observation_limits"]["requires_expansion"],
                         "加载完成后不应继续标记未观察")
        self.assertIn("关联展示：名称=客户满意度调查", page.inner_text("#related-body"))

    def test_live_15_one_problem_affects_multiple_entries(self):
        page = self.open("15")
        self.open_editor(page)
        page.fill("#name", "影响面名称")
        page.fill("#remark", "受影响备注")
        page.click("#save")
        state = self.state(page)
        affected = []
        if page.input_value("#remark") == "":
            affected.append("编辑页")
        page.click("#reenter")
        if page.input_value("#remark") == "":
            affected.append("列表页")
        page.click("#copy-btn")
        clone = self.state(page)["items"][-1]
        if clone["remark"] == "":
            affected.append("复制问卷")
        self.assertEqual(set(affected), {"编辑页", "列表页", "复制问卷"},
                         "同一问题影响多个入口时保留完整影响范围，不得只记一个入口")
        self.assertEqual(len(set(affected)), 3)

    def test_live_16_core_high_cost_task_not_starved_by_low_cost(self):
        tasks = [{"id": f"LOW-{i}", "disposition": "ready", "risk": "low", "cost": 1} for i in range(1, 9)]
        tasks.append({"id": "CORE", "disposition": "ready", "risk": "high", "cost": 9})
        ordered = tp.schedule_tasks(tasks, {"adaptive_scheduling": True})
        self.assertEqual(ordered["ordered_ids"][0], "CORE",
                         "低风险低成本任务再多也不得挤占核心高风险任务")
        self.assertEqual(ordered["groups"][0]["ids"][0], "CORE")


if __name__ == "__main__":
    unittest.main()
