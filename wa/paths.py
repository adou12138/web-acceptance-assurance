"""路径与受管状态位置。

期望值、epoch、绑定和幂等标记都不能落进任何锁白名单，也不能落到全局
人格载体黑名单。默认使用用户级受管目录；测试与便携安装可用
``WAA_STATE_FILE`` 显式覆盖（该覆盖属于安装期信任边界，doctor 会披露）。
"""
from __future__ import annotations

import os
from pathlib import Path


def repo_root() -> Path:
    # wa/paths.py -> 包目录 -> 仓库根（解压/插件目录同样成立）。
    return Path(__file__).resolve().parent.parent


def state_file() -> Path:
    override = os.environ.get("WAA_STATE_FILE")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "web-acceptance-assurance" / "state" / "install.json"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "web-acceptance-assurance" / "state" / "install.json"


def artifact_dir() -> Path:
    return state_file().parent / "artifacts"


def managed_paths() -> list[Path]:
    return [state_file(), artifact_dir()]
