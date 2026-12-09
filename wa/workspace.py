"""只回答“当前工作区在哪里”，不向任何上游命令注入路径。

cwd_base 语义：
- caller_cwd：调用方当前目录（默认，绝大多数脚本）；
- workspace：由 agent 显式通过 --workspace 传入，wa 不读取、不补默认值；
- repo_root：插件/仓库根（仅 wa 自有资源定位使用）。
"""
from __future__ import annotations

import os
from pathlib import Path


def caller_cwd() -> Path:
    return Path.cwd().resolve()


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_cwd(cwd_base: str, explicit_cwd: str | None = None) -> Path:
    if explicit_cwd:
        return Path(explicit_cwd).expanduser().resolve()
    if cwd_base == "repo_root":
        return repo_root()
    # caller_cwd 与 workspace 都保持调用方 cwd；workspace 的具体值只由
    # 上游命令的显式 --workspace 参数决定，wa 绝不替它推导。
    return caller_cwd()


def current_workspace() -> Path:
    return Path(os.environ.get("WAA_WORKSPACE") or Path.cwd()).expanduser().resolve()
