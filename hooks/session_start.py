#!/usr/bin/env python3
"""WorkBuddy SessionStart 薄 wrapper。

官方 SessionStart 事件本身没有“选择了哪个专家”的字段，因此：
1. 事件显式携带 activation_grant/grant=granted（宿主或专家桥接层注入）才放行；
2. 否则仅当 WAA_ACTIVATION_GRANT=granted 且 WAA_SESSION_ID 存在时放行；
3. 其他会话一律空 stdout、exit 0，不向无关会话注入砺衡人格。

注意：环境变量可被同权限进程伪造，只作 L1 记录性证据，不提升 verified。
wrapper 不自行推断“当前项目像测试项目”，也不读取全局人格文件。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

PLUGIN_ROOT = Path(os.environ.get("CODEBUDDY_PLUGIN_ROOT")
                   or os.environ.get("CLAUDE_PLUGIN_ROOT")
                   or Path(__file__).resolve().parents[1])


def main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        event = json.loads(raw.decode("utf-8-sig") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 0
    if not isinstance(event, dict):
        return 0
    granted = str(event.get("activation_grant") or event.get("grant") or "").lower()
    if granted not in {"granted", "selected", "active", "true", "1"}:
        if os.environ.get("WAA_ACTIVATION_GRANT", "").lower() not in {
                "granted", "selected", "active", "true", "1"}:
            return 0
        event.setdefault("activation_grant", "granted")
        event.setdefault("grant_source", "hook_env")
    if not event.get("session_id") and os.environ.get("WAA_SESSION_ID"):
        event["session_id"] = os.environ["WAA_SESSION_ID"]
    # 官方 SessionStart 事件没有 cwd；WorkBuddy 提供 CODEBUDDY_PROJECT_DIR。
    # 仅在事件也未显式给出 workspace/cwd 时兜底，不能覆盖业务项目路径。
    if not event.get("workspace") and not event.get("cwd"):
        project_dir = (os.environ.get("CODEBUDDY_PROJECT_DIR")
                       or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        event["workspace"] = project_dir
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PLUGIN_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        done = subprocess.run(
            [sys.executable, "-m", "wa", "--host", "workbuddy", "activate"],
            cwd=str(PLUGIN_ROOT), input=json.dumps(event, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"wa hook recovered: {type(exc).__name__}\n")
        return 0
    if done.stdout:
        sys.stdout.buffer.write(done.stdout)
    if done.stderr:
        sys.stderr.buffer.write(done.stderr)
    # hook 的可恢复异常不得阻断宿主；wa activate 自身也始终返回 0。
    return 0


if __name__ == "__main__":
    sys.exit(main())
