# -*- coding: utf-8 -*-
"""可独立提取的共享只读知识查询引擎（仅标准库，源目录与安装目录完全分离）。

安装到任意目录后均可直接运行：
    python kb_engine --kb <KB_ROOT> status
    python kb_engine --kb <KB_ROOT> search --query <词>
宿主项目通过导入本包复用 status/route/search/resolve/read，
并可在外层附加专属业务命令（如砺衡的 contract 定位）。
"""
from . import core, profiles, version, wiki
from .profiles import KBError, load_index, resolve_kb_root
from .version import ENGINE_NAME, ENGINE_VERSION, SCHEMA, SCHEMA_VERSION, TOOL_VERSION

__all__ = [
    "core", "profiles", "version", "wiki",
    "KBError", "load_index", "resolve_kb_root",
    "ENGINE_NAME", "ENGINE_VERSION", "SCHEMA", "SCHEMA_VERSION", "TOOL_VERSION",
]
