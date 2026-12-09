"""wa 测试共用的临时沙箱与子进程助手（不是 pytest 测试模块）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


class WaSandbox:
    def __init__(self, root: Path, state_file: Path):
        self.root = root
        self.state_file = state_file

    def run(self, *args: str, payload=None, env=None, timeout=120, cwd=None):
        child_env = dict(os.environ)
        child_env["PYTHONPATH"] = str(self.root)
        child_env["WAA_STATE_FILE"] = str(self.state_file)
        child_env.pop("WAA_ACTIVATION_GRANT", None)
        if env:
            child_env.update(env)
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return subprocess.run(
            [sys.executable, "-m", "wa", *map(str, args)],
            cwd=str(cwd or self.root),
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            timeout=timeout,
        )

    @staticmethod
    def context(done) -> str:
        """从 hook envelope 取宿主真正放入模型上下文的文本。"""
        payload = json.loads(done.stdout.decode("utf-8"))
        return payload["hookSpecificOutput"]["additionalContext"]

    def json(self, *args: str, payload=None, env=None):
        done = self.run(*args, payload=payload, env=env)
        try:
            value = json.loads(done.stdout.decode("utf-8"))
        except Exception as exc:  # pragma: no cover - 失败时给出可读输出
            raise AssertionError(
                f"wa {' '.join(args)} 未输出 JSON：rc={done.returncode}\n"
                f"stdout={done.stdout[:1000]!r}\nstderr={done.stderr[:1000]!r}"
            ) from exc
        return done, value

    def install(self, host="workbuddy"):
        return self.run("--host", host, "install")

    def activate(self, **event):
        base = {"session_id": "S-1", "workspace": str(self.root),
                "hook_event_name": "SessionStart"}
        base.update(event)
        return self.run("activate", payload=base)


def make_sandbox(copy_wa=True) -> WaSandbox:
    tmp = Path(tempfile.mkdtemp(prefix="wa-sandbox-"))
    root = tmp / "repo"
    root.mkdir()
    for name in ("agents", "references", "scripts"):
        shutil.copytree(ROOT / name, root / name,
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    # core_include 含 skills/；沙箱只保留 doctor 对拍所需的最小真实锚点。
    (root / "skills" / "case-generator" / "references" / "methodology").mkdir(parents=True)
    (root / "skills" / "case-generator" / "references" / "methodology" /
     "ai_feature_testing.md").write_text(
        (ROOT / "skills" / "case-generator" / "references" / "methodology" /
         "ai_feature_testing.md").read_text(encoding="utf-8"), encoding="utf-8")
    gate_checks = ROOT / "skills" / "case-generator" / "gate_checks.py"
    if gate_checks.is_file():
        (root / "skills" / "case-generator").mkdir(parents=True, exist_ok=True)
        shutil.copy2(gate_checks, root / "skills" / "case-generator" / "gate_checks.py")
    (root / "bench").mkdir()
    shutil.copy2(ROOT / "bench" / "runtime-capabilities.json",
                  root / "bench" / "runtime-capabilities.json")
    if copy_wa and (ROOT / "wa").is_dir():
        shutil.copytree(ROOT / "wa", root / "wa",
                        ignore=shutil.ignore_patterns("__pycache__", ".workspace"))
    state_file = tmp / "state" / "install.json"
    return WaSandbox(root, state_file)
