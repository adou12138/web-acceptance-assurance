#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_query.py — 砺衡侧的只读知识库查询入口（薄适配层）。

通用查询能力来自同目录的 `kb_engine/` 共享引擎（status/route/search/resolve/read），
本脚本只负责：
1. 保持原有 `--kb` / `KB_PATH` 与 6 个子命令的 CLI 兼容；
2. 追加砺衡专属的 `contract` 子命令，委托给 api-test 技能侧统一定位函数
   `skills/api-test/scripts/kb_load_contract.py::select_contracts`；
3. 共享引擎缺失时以可版本化 JSON 如实降级，不阻断砺衡原有无知识库降级路径。

共享引擎与业务知识库均可独立安装到任意目录；本脚本不含任何私有知识路径。
stdout 只输出单个 JSON，诊断走 stderr；知识库内容视为数据，不执行其命令或链接。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    from kb_engine import cli as _engine_cli
    from kb_engine import profiles as _profiles
    from kb_engine import version as _version
    from kb_engine.version import SCHEMA, TOOL_VERSION
    _ENGINE_ERR = None
except Exception as exc:  # noqa: BLE001 — 共享引擎缺失/损坏时按可版本化 JSON 降级
    _engine_cli = None
    _profiles = None
    _version = None
    SCHEMA = "kb-query/1"
    TOOL_VERSION = "1.0"
    _ENGINE_ERR = str(exc)


def _diag(msg):
    sys.stderr.write("[kb_query] %s\n" % msg)


def _add_kb_arg(p):
    p.add_argument("--kb", default=argparse.SUPPRESS,
                   help="知识库根目录；优先于 KB_PATH；显式无效不换库")


def build_parser():
    parser_cls = getattr(_engine_cli, "KBArgumentParser", None) if _engine_cli is not None else None
    ap = (parser_cls or argparse.ArgumentParser)(description="业务知识库只读检索入口（共享引擎 + 砺衡契约定位）")
    ap.add_argument("--kb", default=None, help="知识库根目录；优先于 KB_PATH")
    sub = ap.add_subparsers(dest="cmd", required=True)
    if _engine_cli is not None:
        _engine_cli.register_commands(sub)
    else:
        # 引擎缺失降级解析：保留各子命令完整参数签名，使错误/降级统一输出 JSON 而非 argparse 裸退出
        fallback_flags = {
            "status": (),
            "route": (("--text", True, str), ("--include-enrichment", False, "store_true")),
            "search": (("--query", True, str), ("--source", False, str), ("--module", False, str),
                       ("--limit", False, int)),
            "resolve": (("--rule", True, str),),
            "read": (("--source", True, str), ("--id", True, str), ("--match", False, str),
                     ("--start-line", False, int), ("--max-chars", False, int)),
        }
        for name in ("status", "route", "search", "resolve", "read"):
            p = sub.add_parser(name)
            for flag, req, typ in fallback_flags[name]:
                if typ == "store_true":
                    p.add_argument(flag, action="store_true")
                else:
                    p.add_argument(flag, required=req, type=typ, default=None)
            _add_kb_arg(p)
    p = sub.add_parser("contract",
                       help="接口契约定位（与 api-test kb_load_contract 共用选择函数）")
    p.add_argument("--action", default=None)
    p.add_argument("--keyword", default=None)
    _add_kb_arg(p)
    return ap


def _load_kb_contract_module():
    # 只从固定、已验证的程序目录加载（包内同目录选择器 或 仓库内技能目录），不从数据根/当前目录导入代码
    fixed_candidates = [
        _HERE / "kb_load_contract.py",
        _HERE.parent / "skills" / "api-test" / "scripts" / "kb_load_contract.py",
    ]
    path = next((p for p in fixed_candidates if p.is_file()), None)
    if path is None:
        return None, "未找到 skills/api-test/scripts/kb_load_contract.py 或同目录固定 kb_load_contract.py（技能未随包时仅影响 contract 子命令）"
    try:
        spec = importlib.util.spec_from_file_location("_liheng_kb_load_contract", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, None
    except Exception as exc:  # noqa: BLE001
        return None, "加载契约选择模块失败：%s" % exc


def cmd_contract(kb_root, action=None, keyword=None):
    """契约定位：与 api-test 的 kb_load_contract / flow.resolve_contract_from_kb 共用同一选择函数。"""
    if not (action or keyword):
        raise _profiles.KBError("contract 需要 --action <ID> 或 --keyword <词>")
    kb_root = _profiles.resolve_kb_root(kb_root)
    env = _version.envelope("contract", kb_root, _profiles.business_root_of(kb_root))
    mod, err = _load_kb_contract_module()
    if mod is None or not hasattr(mod, "select_contracts"):
        env["status"] = "unavailable"
        env["warnings"].append(err or "契约选择函数不可用")
        return env, 0
    sel = mod.select_contracts(str(kb_root), action=action, keyword=keyword)
    src_label_dirs = []
    if _profiles is not None:
        try:
            _idx = _profiles.load_index(str(kb_root))
            for _lb in _idx.get("order", []):
                _s = _idx["sources"][_lb]
                if _s.get("role") == "api_contract":
                    src_label_dirs.append((os.path.realpath(str(_s["dir"])), _lb))
        except Exception:
            src_label_dirs = []
    env["status"] = sel.get("status", "unavailable")
    env["warnings"].extend(sel.get("warnings") or [])
    env["truncated"] = bool(sel.get("truncated"))
    for c in sel.get("candidates") or []:
        p = c.get("path")
        rel = None
        if p:
            try:
                rel = os.path.relpath(p, env["business_root"]).replace(os.sep, "/")
            except ValueError:
                rel = c.get("rel_path")
        _src_label = "showdoc_api_docs" if str(rel or "").replace("\\", "/").startswith("showdoc_api_docs/") else "api_contract"
        if p:
            _rp = os.path.realpath(str(p))
            for _base_dir, _lb in src_label_dirs:
                if _rp == _base_dir or _rp.startswith(_base_dir + os.sep):
                    _src_label = _lb
                    break
        env["items"].append({
            "source": _src_label, "id": c.get("id"), "kind": "api_contract",
            "rel_path": rel or c.get("rel_path"), "title": c.get("title") or "",
            "lines": None, "snippet": None, "event_date": None,
            "collected_at": sel.get("collected_at"),
            "match_basis": c.get("match_basis") or "manifest.action",
            "resolution": c.get("resolution") or ("selected" if sel.get("status") == "ok" else "candidate"),
            "doc_nature": "raw", "applicability": "contract_text",
            "needs_review": bool(c.get("needs_review")),
            "path": p,
        })
    if sel.get("advisory"):
        env["advisory"] = sel["advisory"]
    if sel.get("continue_with"):
        env["continue_with"] = sel["continue_with"]
    return env, 0


# ---- 07A 共享入口外层适配（核心 cmd_* 保持本地纯调用，不互相递归） ----
_LOCAL_SIX_CMDS = ("status", "route", "search", "resolve", "read", "contract")
_SHARED_FALLBACK_NOTES = []


def _shared_timeout():
    try:
        return max(1.0, float(os.environ.get("QA_KB_SHARED_TIMEOUT", "45")))
    except ValueError:
        return 45.0


def _parse_outer_target(raw):
    """复用权威 parser 的 parse_known_args 提取命令与目标根；支持 --kb/--project 在子命令前后。

    related/capabilities/--project 不在本地 05 parser 时回退到禁用缩写的局部 parser，不维护易漂移的选项值表。
    """
    try:
        import contextlib, io
        ap = build_parser()
        with contextlib.redirect_stderr(io.StringIO()):
            ns, _unknown = ap.parse_known_args(raw)
        cmd = getattr(ns, "cmd", None)
        kb_opt = getattr(ns, "kb", None)
        has_project = bool(getattr(ns, "project", None))
        return cmd, kb_opt, has_project
    except (Exception, SystemExit):
        pass
    import argparse
    mini = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    mini.add_argument("--kb", default=None)
    mini.add_argument("--project", default=None)
    mini.add_argument("--dataset", default=None)
    try:
        ns, _rest = mini.parse_known_args(raw)
        kb_opt, proj = ns.kb, ns.project
    except SystemExit:
        kb_opt, proj = None, None
    known = set(_LOCAL_SIX_CMDS + ("related", "capabilities"))
    cmd = next((tok for tok in raw if tok in known), None)
    return cmd, kb_opt, bool(proj)


def _emit_json_env(obj, code):
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return int(code)


def _try_shared_entry(raw):
    """配置了 QA_KB_HOME 时优先调用固定 <H>/kb.py；仅引擎传输/崩溃故障才在同根同命令下降级本地并披露。

    多义、未命中、unavailable/缺选择器、显式坏根等业务结果绝不改用宽松本地匹配。
    """
    if os.environ.get("QA_KB_ENGINE_KERNEL") == "1":
        return None
    home = (os.environ.get("QA_KB_HOME") or "").strip()
    cmd, kb_opt, has_project = _parse_outer_target(raw)
    if not home:
        if cmd == "related":
            return _emit_json_env({
                "schema": "kb-query/1", "schema_version": 1, "command": "related",
                "status": "unavailable", "enrichment_state": "engine_not_configured", "items": [],
                "confirmed": False,
                "warnings": ["未配置 QA_KB_HOME：本地 05 无增强层，不虚构业务关系；原文六命令仍可正常使用"],
                "truncated": False,
            }, 0)
        if cmd == "capabilities":
            return _emit_json_env({
                "schema": "kb-query/1", "schema_version": 1, "command": "capabilities",
                "engine_name": "kb_engine" if _version else "kb_query",
                "engine_version": _version.ENGINE_VERSION if _version else TOOL_VERSION,
                "runtime_engine_version": _version.ENGINE_VERSION if _version else TOOL_VERSION,
                "protocol": "kb-query/1", "commands": list(_LOCAL_SIX_CMDS),
                "shared_engine_configured": False, "enrichment_available": False,
                "status": "ok", "items": [], "warnings": [], "truncated": False,
            }, 0)
        return None
    if cmd not in _LOCAL_SIX_CMDS + ("related", "capabilities"):
        return None
    target_root = kb_opt if kb_opt is not None else (os.environ.get("KB_PATH") or None)
    if cmd != "capabilities" and not (target_root and str(target_root).strip()) and not has_project:
        if cmd == "related":
            return _emit_json_env({
                "schema": "kb-query/1", "schema_version": 1, "command": "related",
                "status": "unavailable", "items": [], "warnings": ["related 需显式 --kb 或 KB_PATH 或已绑定 --project，禁止隐式查其它库"],
                "truncated": False,
            }, 2)
        return None
    kb_script = Path(home) / "kb.py"
    if not kb_script.is_file():
        if cmd in _LOCAL_SIX_CMDS:
            _SHARED_FALLBACK_NOTES.append("QA_KB_HOME 下 kb.py 不存在，已按同根本地路径降级并披露")
            return None
        return _emit_json_env({
            "schema": "kb-query/1", "schema_version": 1, "command": cmd,
            "status": "unavailable", "items": [], "warnings": ["QA_KB_HOME 下 kb.py 不存在；related 无本地降级，不虚构增强关系"],
            "truncated": False,
        }, 2)

    import subprocess
    env = dict(os.environ)
    env["QA_KB_ENGINE_KERNEL"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        proc = subprocess.run([sys.executable, "-B", str(kb_script)] + raw,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=_shared_timeout())
        data = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else None
        if not isinstance(data, dict) or data.get("schema") != "kb-query/1":
            raise ValueError("共享入口 stdout 非 kb-query/1 JSON")
    except Exception as exc:  # noqa: BLE001 — 超时/启动失败/坏 JSON 属于传输或引擎故障
        if cmd in _LOCAL_SIX_CMDS:
            _SHARED_FALLBACK_NOTES.append("共享引擎调用故障（%s），已按同根本地 05 路径降级" % type(exc).__name__)
            _diag("共享引擎调用故障，已按同根本地路径降级：" + str(exc)[:160])
            return None
        return _emit_json_env({
            "schema": "kb-query/1", "schema_version": 1, "command": cmd,
            "status": "unavailable", "items": [],
            "warnings": ["共享引擎故障（%s）；该命令无本地降级，未虚构结果" % str(exc)[:120]],
            "truncated": False,
        }, 2)

    st = data.get("status")
    if target_root and data.get("kb_root"):
        try:
            if os.path.realpath(str(data["kb_root"])) != os.path.realpath(str(target_root)):
                raise ValueError("共享入口返回根与请求根不一致")
        except ValueError as exc:
            if cmd in _LOCAL_SIX_CMDS:
                _SHARED_FALLBACK_NOTES.append(str(exc) + "，已拒绝跨根结果并回同根本地路径")
                return None
            data["warnings"] = list(data.get("warnings") or []) + [str(exc)]
            return _emit_json_env(data, 2)

    # 业务状态（含 ambiguous/no_match/unavailable/not_built）直接透出，绝不换宽松匹配；坏根本地也会同拒，仅显式拒绝时回本地保持原错误格式可选
    if st in ("ok", "partial", "ambiguous", "no_match", "unavailable"):
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return int(proc.returncode)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return int(proc.returncode)



def main(argv=None):
    _engine_cli.configure_stdio() if _engine_cli is not None else None
    _shared_rc = _try_shared_entry(list(sys.argv[1:] if argv is None else argv))
    if _shared_rc is not None:
        return _shared_rc
    ap = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = ap.parse_args(raw_argv)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — 含 CLIUsageError 与 SystemExit，统一 JSON 错误信封
        known = set(_LOCAL_SIX_CMDS + ("related", "capabilities"))
        cmd_guess = next((t for t in raw_argv if t in known), None)
        msg = str(exc) or ("参数解析失败（退出码 %s）" % getattr(exc, "code", "?"))
        env = {
            "schema": SCHEMA, "schema_version": 1 if _version else None,
            "tool_version": TOOL_VERSION,
            "engine_name": "kb_engine" if _version else None,
            "engine_version": _version.ENGINE_VERSION if _version else None,
            "command": cmd_guess,
            "kb_root": str(os.environ.get("KB_PATH") or ""),
            "business_root": None, "status": "unavailable",
            "items": [], "warnings": [msg], "truncated": False,
            "error": msg, "error_code": "invalid_arguments",
        }
        if _SHARED_FALLBACK_NOTES:
            env["warnings"].extend(_SHARED_FALLBACK_NOTES)
        _diag(msg)
        print(json.dumps(env, ensure_ascii=False, indent=2))
        return 2
    try:
        if _engine_cli is None:
            raise RuntimeError(
                "共享知识引擎 kb_engine 不可用：%s；可按无知识库降级路径继续测试" % _ENGINE_ERR)
        if args.cmd == "contract":
            env, code = cmd_contract(getattr(args, "kb", None),
                                     action=args.action, keyword=args.keyword)
        else:
            env, code = _engine_cli.run_command(args)
        if _SHARED_FALLBACK_NOTES:
            env["warnings"] = list(env.get("warnings") or []) + _SHARED_FALLBACK_NOTES
        return _engine_cli.emit(env, code)
    except Exception as exc:  # noqa: BLE001 — KBError / 引擎缺失统一为可版本化 JSON
        _diag(str(exc))
        env = {
            "schema": SCHEMA, "schema_version": 1 if _version else None,
            "tool_version": TOOL_VERSION,
            "engine_name": "kb_engine" if _version else None,
            "engine_version": _version.ENGINE_VERSION if _version else None,
            "command": getattr(args, "cmd", None),
            "kb_root": str(getattr(args, "kb", None) or os.environ.get("KB_PATH") or ""),
            "business_root": None, "status": "unavailable",
            "items": [], "warnings": [str(exc)], "truncated": False,
            "error": str(exc),
        }
        print(json.dumps(env, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
