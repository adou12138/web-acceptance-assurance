#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共享知识引擎 CLI（通用能力，不依赖砺衡项目或任何业务目录）。"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import core, profiles as P, wiki
from .version import envelope


class CLIUsageError(ValueError):
    """CLI 参数解析失败（用于统一输出 kb-query/1 JSON 错误信封，rc=2）。"""


class KBArgumentParser(argparse.ArgumentParser):
    """重写 error()，避免 argparse 默认向 stderr 打印 usage 并非 JSON 退出。"""

    def error(self, message):
        raise CLIUsageError(message)


def _add_kb_arg(p):
    p.add_argument("--kb", default=argparse.SUPPRESS,
                   help="知识库根目录；优先于 KB_PATH；显式无效不换库")


def register_commands(sub):
    """向已有 subparsers 注册通用命令，返回 {命令名: parser} 供宿主扩展。"""
    parsers = {}

    p = sub.add_parser("status", help="各来源可读性/条目数/时间/失败数")
    _add_kb_arg(p)
    parsers["status"] = p

    p = sub.add_parser("route", help="按需求文本给最多 3 个模块起点及理由（排序偏好，不是围栏）")
    p.add_argument("--text", required=True)
    p.add_argument("--include-enrichment", action="store_true",
                   help="仅共享增强引擎支持；本地纯 kb_engine 无增强层时忽略并告警")
    _add_kb_arg(p)
    parsers["route"] = p

    p = sub.add_parser("search", help="按关键词检索标题与全文")
    p.add_argument("--query", required=True)
    p.add_argument("--source", default=None)
    p.add_argument("--module", default=None)
    p.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    _add_kb_arg(p)
    parsers["search"] = p

    p = sub.add_parser("resolve", help="解析蒸馏规则来源段：保留全部引用")
    p.add_argument("--rule", required=True)
    _add_kb_arg(p)
    parsers["resolve"] = p

    p = sub.add_parser("read", help="按清单 ID 读取原文片段（带行号、可续读、默认屏蔽个人信息）")
    p.add_argument("--source", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--match", default=None)
    p.add_argument("--start-line", type=int, default=1)
    p.add_argument("--max-chars", type=int, default=core.DEFAULT_MAX_CHARS)
    _add_kb_arg(p)
    parsers["read"] = p
    return parsers


def build_parser():
    ap = KBArgumentParser(description="通用只读知识库查询引擎（标准库，可独立提取）")
    ap.add_argument("--kb", default=None, help="知识库根目录；优先于 KB_PATH")
    sub = ap.add_subparsers(dest="cmd", required=True)
    register_commands(sub)
    return ap


def run_command(args):
    """执行通用命令，返回 (envelope, exit_code)。宿主扩展命令由调用方自行分派。"""
    kb_root = P.resolve_kb_root(getattr(args, "kb", None))
    if args.cmd == "status":
        return core.cmd_status(kb_root)
    if args.cmd == "route":
        env, code = wiki.cmd_route(kb_root, args.text)
        if getattr(args, "include_enrichment", False):
            env.setdefault("warnings", []).append(
                "本地 05 共享引擎无增强层，--include-enrichment 未生效；增强检索需配置 QA_KB_HOME 使用共享增强引擎")
        return env, code
    if args.cmd == "search":
        return core.cmd_search(kb_root, args.query, source=args.source,
                               module=args.module, limit=args.limit,
                               module_filter=wiki.module_filter_docs)
    if args.cmd == "resolve":
        return wiki.cmd_resolve(kb_root, args.rule)
    if args.cmd == "read":
        return core.cmd_read(kb_root, args.source, args.id, match=args.match,
                             start_line=args.start_line, max_chars=args.max_chars)
    raise P.KBError("共享引擎不支持子命令：%s" % args.cmd)


def emit(env, code=0):
    print(json.dumps(env, ensure_ascii=False, indent=2))
    return code


def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def error_envelope(command, err):
    env = envelope(command, getattr(err, "kb_root", None) or
                   os.environ.get("KB_PATH") or "", None)
    env["status"] = "unavailable"
    env["warnings"] = [str(err)]
    env["error"] = str(err)
    return env


def main(argv=None):
    configure_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    try:
        args = ap.parse_args(raw)
    except CLIUsageError as exc:
        known = {"status", "route", "search", "resolve", "read"}
        cmd = next((t for t in raw if t in known), None)
        env = error_envelope(cmd, exc)
        env["error_code"] = "invalid_arguments"
        core.diag("参数错误：%s" % exc)
        return emit(env, 2)
    try:
        env, code = run_command(args)
    except P.KBError as exc:
        core.diag(str(exc))
        return emit(error_envelope(args.cmd, exc), 2)
    except Exception as exc:  # noqa: BLE001 — 统一结构化错误信封，不裸崩
        core.diag("%s: %s" % (type(exc).__name__, exc))
        env = error_envelope(args.cmd, exc)
        env["error_code"] = "internal_error"
        return emit(env, 2)
    return emit(env, code)
