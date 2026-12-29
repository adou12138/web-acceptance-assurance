from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def text(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_parent_owns_continuation():
    agent = text("agents/web-acceptance-assurance.md")
    for clause in ("阶段内连续执行", "评审后直接进入用例设计", "进度消息不是交付", "恢复后不二次询问"):
        assert clause in agent, clause


def test_child_scope_is_explicit():
    for name in ("requirement-review", "case-generator", "api-test", "figma-ui-parity"):
        body = text(f"skills/{name}/SKILL.md")
        assert "单项任务按原范围交付" in body, name
        assert "完整验收返回主流程" in body, name

def test_handoff_delivery_and_nonfunctional_heuristics_synced():
    agent = text("agents/web-acceptance-assurance.md")
    runbook = text("references/runbook-gates.md")
    visual = text("references/visual-usability.md")
    exploration = text("references/exploration-runtime.md")
    assert "必须交五样" in agent
    assert "进入下一阶段仍缺的本轮授权项" in agent
    assert "四样" not in agent
    runbook_tail = runbook.split("## 7. 阶段收尾的固定交付", 1)[1]
    assert "进入下一阶段仍缺的本轮授权项" in runbook_tail
    assert "视觉与布局启发式" in visual
    for item in ("对齐与网格", "间距节奏", "字号与层级", "色彩语义",
                 "信息密度与留白", "状态完整度", "组件与图标风格", "文案语气"):
        assert item in visual, item
    assert "视觉/布局建议档启发式" in agent
    assert "需求外入口扫描" in runbook
    assert "需求外覆盖" in text("references/output-templates.md")
    assert "需求外入口" in exploration and "需求外入口" in agent
