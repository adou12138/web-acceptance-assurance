"""runtime_probe 的薄封装：只做显式调用，import 期零探测副作用。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType


def _load_runtime_probe(root: Path) -> ModuleType:
    path = root / "scripts" / "runtime_probe.py"
    spec = importlib.util.spec_from_file_location("wa_runtime_probe", path)
    if spec is None or spec.loader is None:  # pragma: no cover
        raise RuntimeError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def probe(root: Path, manifest=None):
    module = _load_runtime_probe(root)
    return module.probe(manifest)


def validate_manifest(root: Path, payload):
    module = _load_runtime_probe(root)
    return module.validate_manifest(payload)
