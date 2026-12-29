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