"""registry.yaml 的只读加载与分类助手。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .paths import repo_root

_CACHE: dict[str, Any] | None = None


def load_registry(root: Path | None = None) -> dict[str, Any]:
    global _CACHE
    root = root or repo_root()
    path = root / "wa" / "registry.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("a_commands"), list):
        raise ValueError("registry.yaml 结构非法：缺 a_commands")
    return data


def command_map(root: Path | None = None) -> dict[str, dict[str, Any]]:
    return {x["cmd"]: x for x in load_registry(root)["a_commands"]}


def effect_suspects(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """read_only 却登记易变字段 = 分类可疑：A2 实际必须按写状态比对。"""
    return [x for x in entries
            if x.get("effect_class") == "read_only" and x.get("volatile_fields")]
