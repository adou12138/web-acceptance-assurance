"""主提示词体积守卫（v4.1 D7）。

背景：主提示词曾经 71 KB、单行 2296 字符，读取工具在 2000 字符处截断，尾部规则实际读不到。
这里把上限钉死，防止后续改动把操作细节又塞回主提示词。

超限时的正确做法：把操作步骤移到 `references/runbook-gates.md`，主提示词只留规则与判路。
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_MD = ROOT / "agents" / "web-acceptance-assurance.md"
RUNBOOK = ROOT / "references" / "runbook-gates.md"

MAX_BYTES = 25 * 1024
MAX_LINE_CHARS = 1500


class AgentPromptBudgetTests(unittest.TestCase):
    def setUp(self):
        self.text = AGENT_MD.read_text(encoding="utf-8")

    def test_under_size_budget(self):
        size = len(self.text.encode("utf-8"))
        self.assertLessEqual(
            size, MAX_BYTES,
            "主提示词 %d 字节，超过 %d 字节上限。请把操作细节移到 references/runbook-gates.md" % (size, MAX_BYTES),
        )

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
