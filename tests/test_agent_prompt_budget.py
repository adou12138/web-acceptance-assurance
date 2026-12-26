"""主提示词可读性守卫（由字节上限改为体积披露）。

背景：主提示词曾经 71 KB、单行 2296 字符，读取工具在 2000 字符处截断，尾部规则实际读不到。
现在保留两项有效守卫：单行长度、操作手册可达性。
字节数不再作阻断：25,600 字节是项目自定预算，不是宿主已证实的限制；字节数只作披露，
改动时对照上一版差异与语义保真清单，不做压缩目标，也不靠"压掉测试能力"换体积。
"""

import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_MD = ROOT / "agents" / "web-acceptance-assurance.md"
RUNBOOK = ROOT / "references" / "runbook-gates.md"

MAX_LINE_CHARS = 1500


class AgentPromptBudgetTests(unittest.TestCase):
    def setUp(self):
        self.text = AGENT_MD.read_text(encoding="utf-8")

    def test_size_is_disclosed_not_blocking(self):
        """只披露字节数与行数，不设阻断阈值（与上一版对比由 git diff 呈现）。"""
        size = len(self.text.encode("utf-8"))
        self.assertGreater(size, 0, "主提示词为空")
        warnings.warn(
            "[prompt-size] %s: %d bytes (LF), %d lines（仅披露，不阻断；变化请对比上一版）"
            % (AGENT_MD.name, size, len(self.text.split("\n"))),
            UserWarning, stacklevel=1)

    def test_no_line_exceeds_read_limit(self):
        offenders = [
            (i + 1, len(line))
            for i, line in enumerate(self.text.split("\n"))
            if len(line) > MAX_LINE_CHARS
        ]
        self.assertEqual(
            offenders, [],
            "以下行超过 %d 字符，会被读取工具截断：%s" % (MAX_LINE_CHARS, offenders),
        )

    def test_runbook_exists_and_is_reachable(self):
        self.assertTrue(RUNBOOK.is_file(), "操作手册 references/runbook-gates.md 缺失")
        self.assertIn("references/runbook-gates.md", self.text, "主提示词未指向操作手册")

    def test_runbook_covers_three_phases(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        for phase in ("plan", "execute", "adjudicate"):
            self.assertIn(phase, text, "操作手册缺阶段 %s 的说明" % phase)


if __name__ == "__main__":
    unittest.main()
