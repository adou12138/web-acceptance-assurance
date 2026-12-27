# -*- coding: utf-8 -*-
"""可版本化结构化输出约定（共享知识引擎，独立于任何宿主项目）。"""
SCHEMA = "kb-query/1"
SCHEMA_VERSION = 1
ENGINE_NAME = "kb_engine"
ENGINE_VERSION = "1.0.1"
TOOL_VERSION = "1.0"  # 兼容既有消费者字段名


def envelope(command, kb_root, business_root):
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "engine_name": ENGINE_NAME,
        "engine_version": ENGINE_VERSION,
        "command": command,
        "kb_root": str(kb_root),
        "business_root": str(business_root),
        "status": "ok",
        "items": [],
        "warnings": [],
        "truncated": False,
    }
