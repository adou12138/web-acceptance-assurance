import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIGMA = ROOT / "skills" / "figma-ui-parity"
START_TEST = FIGMA / "scripts" / "start_test.py"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_ui_safety_authorization_contract():
    skill = read(FIGMA / "SKILL.md")
    assert "每次测试开始前必问" not in skill
    assert "必须当场 `AskUserQuestion`" not in skill
    for clause in (
        "复用本轮有效授权，缺授权按调用形态处理",
        "不新开确认轮次",
        "单项调用",
        "完整验收调用",
        "同一轮、同一任务、同一目标页面/环境",
        "不沿用上一次运行、其他任务、其他环境或历史对话中的选择",
        "不得用 `safe` 默认档、主控只读授权或历史选择兜底",
        "未获得本轮安全策略授权",
    ):
        assert clause in skill, clause

    main = read(ROOT / "agents" / "web-acceptance-assurance.md")
    assert "专项运行的本次确认由该 skill 自己取得" not in main
    assert "专项运行复用本轮有效授权，缺授权按调用形态处理" in main
    assert "完整验收调用不新开确认轮次" in main
    assert "写前逐次核对、不重复询问" in main
    assert "不因交互策略授权而自动获得" in main

    runbook = read(ROOT / "references" / "runbook-gates.md")
    assert "交互安全策略由该 skill 在本轮向用户取得，不沿用主控" not in runbook
    assert "含完整验收当前轮已确认并传入的授权" in runbook
    assert "仅本轮有效授权覆盖 safe 交互时才可直接用 `safe`" in runbook
    assert "完整验收不新开确认轮次" in runbook

    setup = read(FIGMA / "references" / "setup-guide.md")
    assert "测试开始前必须询问并获得用户选择，不得继承历史运行" not in setup
    assert "本轮有效授权" in setup
    assert "单项调用缺少或不足时才询问" in setup
    assert "完整验收不新开确认轮次" in setup
    assert "--user-safety-selection" in setup
    assert "本轮无有效授权时不得启动交互测试" in setup

    workflow = read(FIGMA / "references" / "workflow_steps.md")
    assert "本阶段只能执行第 0 步已取得的用户选择" not in workflow
    assert "无有效授权时按 `unselected` 处理" in workflow
    assert "已有本轮有效授权覆盖所需操作时不重复询问" in workflow
    assert "完整验收不新开确认轮次" in workflow

    audit = read(FIGMA / "references" / "button-audit.md")
    assert "本轮已明确记录的有效授权（含完整验收传入）除外" in audit

    prompts = json.loads(read(FIGMA / "test-prompts.json"))
    prompt_text = "\n".join(item["expected"] for item in prompts)
    assert "本轮有效授权" in prompt_text
    assert "必须用 AskUserQuestion 取得本次交互安全策略选择" not in prompt_text


def test_start_gate_accepts_inherited_authorization_wording():
    """启动门禁仍必须先有策略，但接受完整验收传入的本轮授权原始表述。"""
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(
            [
                sys.executable,
                str(START_TEST),
                "--instruction",
                "开始执行 Figma UI parity 测试",
                "--figma-url",
                "https://www.figma.com/design/abc/x",
                "--page-url",
                "https://devtest.example.test/page",
                "--safety-policy",
                "safe",
                "--user-safety-selection",
                "完整验收当前轮已确认：安全操作",
                "--root",
                tmp,
                "--workdir",
                "parity-test",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode in (0, 3), proc.stderr
        manifest_path = Path(tmp) / "parity-test" / "run-manifest.json"
        assert manifest_path.is_file()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["safetyPolicy"] == "safe"
        assert manifest["userSafetySelection"] == "完整验收当前轮已确认：安全操作"
        assert manifest["userSafetySelectionProvided"] is True