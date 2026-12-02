# -*- coding: utf-8 -*-
"""2026-11-02 整体审查修复的回归锁：安全策略短路、凭据脱敏、warn 严重度。"""
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


class TestProbePolicyContract(unittest.TestCase):
    """run_page_probes 是管线默认必跑驱动，staticOnly 下不得点击或 hover。

    该脚本是页面内注入型 IIFE，无法离线实例化；用源码契约锁住两个短路点。
    """

    def setUp(self):
        self.text = (SCRIPTS / "node" / "run_page_probes.cjs").read_text(encoding="utf-8")

    def test_click_short_circuits_static_only(self):
        self.assertIn("if (SAFETY_POLICY === 'staticOnly') return [];", self.text,
                      "staticOnly 下 clickSafeButtons 必须直接返回空")

    def test_hover_is_guarded_by_policy(self):
        self.assertIn("if (SAFETY_POLICY !== 'staticOnly') {", self.text,
                      "hover 可能打开浮层，staticOnly 下必须跳过")


class TestCredentialRedaction(unittest.TestCase):
    def test_start_test_redacts_url_credentials(self):
        import start_test
        red = start_test._redact("https://p.test/a?token=abc123&theme=dark")
        self.assertIn("token=[REDACTED]", red)
        self.assertIn("theme=dark", red)

    def test_pipeline_redacts_command_credentials(self):
        import run_parity_pipeline as RPP
        out = RPP.redact_text("--url https://p.test/a?sessionid=zzz --x 1")
        self.assertIn("sessionid=[REDACTED]", out)
        self.assertIn("--x 1", out)

    def test_bearer_header_is_redacted(self):
        import start_test
        self.assertIn("[REDACTED]", start_test._redact("Authorization: Bearer abc.def"))


class TestWarnSeverity(unittest.TestCase):
    def test_warn_ranks_above_not_run(self):
        import assemble_report
        order = assemble_report.SEVERITY_ORDER
        self.assertIn("warn", order)
        self.assertLess(order.index("warn"), order.index("notRun"),
                        "已执行的 warn 不得被 notRun 覆盖")


class TestResponsiveTypeLabelContract(unittest.TestCase):
    """responsive_check.js 产出的每个 issue 类型必须在 run_page_probes 的
    TYPE_LABEL 里有中文标签——缺标签时报告以英文原名混入，症状与期望
    成对可读性下降（历史实测：漏配标签不报错、只变难读，易被忽视）。
    """

    TYPE_RE = None  # 在 setUpClass 中编译，避免模块级重复

    @classmethod
    def setUpClass(cls):
        import re
        cls.TYPE_RE = re.compile(r"type:\s*'([a-z_]+)'")
        cls.script = (SCRIPTS / "responsive_check.js").read_text(encoding="utf-8")
        cls.driver = (SCRIPTS / "node" / "run_page_probes.cjs").read_text(encoding="utf-8")

    def test_every_issue_type_has_label(self):
        import re
        types = set(self.TYPE_RE.findall(self.script))
        self.assertTrue(types, "responsive_check.js 未解析到任何 issue 类型")
        for t in sorted(types):
            self.assertRegex(self.driver.split("TYPE_LABEL")[1].split("};")[0],
                             rf"(?m)^\s*{t}:", f"issue 类型 {t} 缺少 TYPE_LABEL 中文标签")

    def test_output_sorts_by_severity_before_truncate(self):
        # 截断上限只保留 50 条：不按严重度排序时，大量 medium 会按 DOM 序
        # 把 high 挤出报告——高严重度静默丢失是可见性倒挂。
        self.assertIn("const ORDER = { high: 0, medium: 1, low: 2 }", self.script)
        self.assertIn("sort((a, b) =>", self.script)
        self.assertIn("truncated:", self.script,
                      "输出必须带 truncated 标记，消费方才能区分全量计数与保留条数")

    def test_overflow_visible_gated_on_geometry(self):
        # 祖先豁免必须看几何事实（溢出是否实际超出祖先裁剪边界），不能单凭
        # 祖先样式豁免——否则祖先 hidden 但溢出仍在可见区内的真遮挡被漏掉。
        self.assertIn("overflowClippedByAncestor", self.script)
        self.assertIn("contentRight > ar.left + a.clientWidth", self.script)
        self.assertIn("nodeType === 3", self.script,
                      "溢出判据只认直属文本节点，容器被子块撑开时由子块上报")


if __name__ == "__main__":
    unittest.main()