#!/usr/bin/env python3
"""ego(lite) / ego-browser 可选能力探测与接入（LH-HYBRID-01 S5）。

边界：
- 仅做可选能力探测与受控接入；不安装、不升级、不修改全局默认、不访问真实网站/个人资料；
- Windows 优先用 `where.exe ego-browser` 核实当前会话可见性，再核对已知安装位置；
- 所有子进程调用均为参数数组、`shell=False`、带超时；输出只保留脱敏状态，不泄漏本机路径；
- 未安装、同名冲突、超时、版本不明、指南不完整或管理员终端均回退现有 Playwright 通道；
- 回退只发生在派发之前；ego 通道动作 timeout/未知只记录一次并转 AI，不切换通道重试；
- 可用时在专用 Space 调用 S3 同一只读模板（固定四步）并核对对象、证据与清理状态；
- 结果不构成业务 PASS/FAIL。

用法：
    python scripts/ego_browser_channel.py probe [--timeout-ms 5000] [--out probe.json]
    python scripts/ego_browser_channel.py run --base-url http://127.0.0.1:<port> \
        --questionnaire-id Q-1002 --run-id RUN-1 --round-id ROUND-1 --out-dir <新目录>
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

PROBE_SCHEMA = "ego-browser-probe/1"
REPORT_SCHEMA = "ego-browser-channel-report/1"
CHANNEL_EGO = "ego-browser"
CHANNEL_LOCAL = "local-playwright"
CHANNELS = ("auto", CHANNEL_EGO, CHANNEL_LOCAL)
DEFAULT_PROBE_TIMEOUT_S = 5.0
MAX_PROBE_TIMEOUT_S = 30.0
RESULT_MARKER = "__LH_CHANNEL_RESULT__"
SPACE_PREFIX = "lh-s5-"
INSTALL_REL = Path("Citro Labs") / "ego lite" / "Application"
GUIDE_REL_DEFAULT = (
    Path(".agents") / "skills" / "ego-browser",
    Path("Doubao") / "skills" / "ego-browser",
    Path(".claude") / "skills" / "ego-browser",
)
GUIDE_REQUIRED_FILES = (
    "SKILL.md",
    "references/install.md",
    "references/install-windows.md",
    "references/mcp.md",
    "references/clearing-state.md",
    "scripts/install.ps1",
)
GUIDE_MARKERS = {
    "SKILL.md": ("name: ego-browser", "ego-browser skill", "ego-browser nodejs",
                 "[ego-browser:skill] end of guide", "references/install-windows.md"),
    "references/install.md": ("install-windows.md", "ego-browser upgrade", "Onboarding"),
    "references/install-windows.md": ("Get-Command ego-browser", "where ego-browser",
                                      "ego-browser nodejs", "ego-browser skill",
                                      "Administrator terminals"),
    "references/mcp.md": ("ego-browser MCP", "MCP"),
    "references/clearing-state.md": ("Clearing cookies, cache, and storage",),
    "scripts/install.ps1": ("ego-browser.exe", "ego lite"),
}
RUNTIME_GUIDE_MARKERS = (
    "createTaskSpace",
    "useTaskSpace",
    "task.finish",
    "page.evaluate",
    "page.goto",
    "page.snapshot",
    "Script input and runtime",
)
_VERSION_LINE_RE = re.compile(r"(?m)^\s*version:\s*\"?(\d+\.\d+\.\d+)\"?\s*$")
_CLI_VERSION_RE = re.compile(r"(?m)^ego-browser\s+(\d+(?:\.\d+){2,3}(?:[-+][0-9A-Za-z.-]+)?)\s*$")
_GUIDE_HEADER_RE = re.compile(
    r"^\[ego-browser:skill\] ego-browser usage guide v(\d+\.\d+\.\d+) \((windows)\)$"
)
_GUIDE_END_MARKER = "[ego-browser:skill] end of guide"
_SEMVER_DIR_RE = re.compile(r"^\d+(?:\.\d+){2,3}$")
_SPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

_NEXT_STEPS = {
    "not_installed": [
        "由用户按本机 ego-browser 指南的 Windows 安装步骤安装 ego lite 并完成 onboarding（本工具不安装）",
        "新开终端用 where.exe ego-browser 确认唯一命中 ego-browser.exe",
        "确认 ego-browser --version 与 ego-browser skill 指南完整且版本一致",
        "在专用 Space 用 S3 本地只读模板复验对象/证据/清理后再启用",
    ],
    "name_conflict": [
        "检查 PATH 与已知安装目录是否存在多个或不同来源的 ego-browser",
        "仅保留官方安装的单一 ego-browser.exe，移除同名冲突项后重试探测",
        "探测通过前继续使用现有本地 Playwright 通道",
    ],
    "timeout": [
        "检查 ego-browser --version / ego-browser skill 是否被挂起或弹窗阻塞",
        "确认终端未处于管理员模式后重试探测",
        "探测超时期间继续使用现有本地 Playwright 通道",
    ],
    "version_unknown": [
        "确认 ego-browser --version 输出 ego-browser <语义化版本>",
        "核对安装目录版本与 CLI 输出一致，必要时由用户按本机指南升级",
        "版本明确前继续使用现有本地 Playwright 通道",
    ],
    "guide_incomplete": [
        "核对本机 ego-browser Skill 目录文件齐全（SKILL.md、install/mcp/clearing-state 参考、install.ps1）",
        "重新运行 ego-browser skill 确认输出以结束标记收尾且与本机指南版本一致",
        "指南完整前继续使用现有本地 Playwright 通道",
    ],
    "elevated_terminal": [
        "由用户从非管理员终端重新启动 Agent（不要在本进程内绕过升降权）",
        "重新探测确认非管理员终端可用",
        "期间继续使用现有本地 Playwright 通道",
    ],
    "probe_error": [
        "检查系统 where.exe 与 ego-browser 安装状态后重试探测",
        "期间继续使用现有本地 Playwright 通道",
    ],
    "unsupported_platform": [
        "本步仅覆盖 Windows；其他平台继续使用现有本地 Playwright 通道",
    ],
}


class ChannelInputError(ValueError):
    """S5 输入/通道错误；CLI 统一退出码 2。"""


class EgoDriverError(RuntimeError):
    """ego-browser 驱动错误；消息已脱敏，不含本机路径或页面原文。"""


@dataclass(frozen=True)
class CommandResult:
    returncode: int | None
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False
    error: str | None = None


@dataclass(frozen=True)
class ProbeOutcome:
    report: dict
    executable_path: str | None


def _decode(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ("utf-8", "mbcs", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def run_command(args, timeout_s):
    """以参数数组、无 shell、限时执行子进程；超时或启动失败返回结构化结果。"""
    if isinstance(args, (str, bytes)) or not isinstance(args, (list, tuple)):
        raise TypeError("args 必须是参数数组")
    argv = [str(item) for item in args]
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout_s,
            shell=False,
            check=False,
        )
        return CommandResult(
            returncode=completed.returncode,
            stdout=completed.stdout or b"",
            stderr=completed.stderr or b"",
        )
    except subprocess.TimeoutExpired:
        return CommandResult(returncode=None, timed_out=True)
    except OSError as exc:
        return CommandResult(returncode=None, error=type(exc).__name__)


def _call_runner(runner, args, timeout_s):
    try:
        result = runner(args, timeout_s)
    except subprocess.TimeoutExpired:
        return CommandResult(returncode=None, timed_out=True)
    except OSError as exc:
        return CommandResult(returncode=None, error=type(exc).__name__)
    if not isinstance(result, CommandResult):
        raise TypeError("runner 必须返回 CommandResult")
    return result


def _is_elevated_windows():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _env_get(env, name):
    if name in env:
        return env[name]
    target = name.lower()
    for key, value in env.items():
        if str(key).lower() == target:
            return value
    return None


def _default_where_exe(env):
    system_root = _env_get(env, "SystemRoot") or _env_get(env, "windir") or r"C:\Windows"
    return Path(system_root) / "System32" / "where.exe"


def _location_class(path, env):
    text = os.path.normcase(str(path))
    roots = [
        ("program_files", _env_get(env, "ProgramW6432")),
        ("program_files", _env_get(env, "ProgramFiles")),
        ("program_files_x86", _env_get(env, "ProgramFiles(x86)") or _env_get(env, "ProgramFilesX86")),
        ("local_app_data", _env_get(env, "LOCALAPPDATA") or _env_get(env, "LocalApplicationData")),
    ]
    for label, root in roots:
        if not root:
            continue
        norm_root = os.path.normcase(str(Path(root)))
        try:
            if os.path.commonpath([text, norm_root]) == norm_root:
                return label
        except ValueError:
            continue
    return "configured_root"


def _valid_where_candidate(path_text):
    path = Path(path_text.strip().strip('"'))
    if not path.is_file():
        return None
    if path.stem.lower() != "ego-browser":
        return None
    if path.suffix.lower() not in (".exe", ".cmd", ".bat"):
        return None
    return path.resolve()


def _find_known_installs(roots):
    found = []
    seen = set()
    for root in roots:
        base = Path(root) / INSTALL_REL
        if not base.is_dir():
            continue
        try:
            children = sorted(base.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            exe = child / "ego-browser.exe"
            if not exe.is_file():
                continue
            try:
                resolved = exe.resolve()
            except OSError:
                continue
            key = os.path.normcase(str(resolved))
            if key in seen:
                continue
            seen.add(key)
            found.append((resolved, child.name))
    return found


def _validate_local_guide(root):
    guide = Path(root)
    if not guide.is_dir():
        return {"complete": False, "version": None, "issues": ["guide_directory_missing"]}
    issues = []
    texts = {}
    for rel in GUIDE_REQUIRED_FILES:
        path = guide / rel
        if not path.is_file():
            issues.append(f"missing:{rel}")
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            issues.append(f"unreadable:{rel}")
            continue
        if len(text.strip()) < 20:
            issues.append(f"too_short:{rel}")
            continue
        texts[rel] = text
        for marker in GUIDE_MARKERS.get(rel, ()):
            if marker not in text:
                issues.append(f"marker_missing:{rel}:{marker}")
    version = None
    skill_text = texts.get("SKILL.md")
    if skill_text:
        match = _VERSION_LINE_RE.search(skill_text)
        if match:
            version = match.group(1)
        else:
            issues.append("skill_version_missing")
        first_lines = "\n".join(skill_text.splitlines()[:12])
        if "name: ego-browser" not in first_lines or "metadata:" not in first_lines:
            issues.append("skill_frontmatter_invalid")
    if issues:
        return {"complete": False, "version": version, "issues": issues}
    return {"complete": True, "version": version, "issues": []}


def _validate_runtime_guide(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return {"complete": False, "version": None, "issues": ["runtime_guide_empty"]}
    header = _GUIDE_HEADER_RE.fullmatch(lines[0])
    issues = []
    version = header.group(1) if header else None
    if not header:
        issues.append("runtime_guide_header_invalid")
    if not lines[-1].startswith(_GUIDE_END_MARKER):
        issues.append("runtime_guide_truncated")
    for marker in RUNTIME_GUIDE_MARKERS:
        if marker not in text:
            issues.append(f"runtime_guide_marker_missing:{marker}")
    if issues:
        return {"complete": False, "version": version, "issues": issues}
    return {"complete": True, "version": version, "issues": []}


def _safe_issues(issues, limit=6):
    return [str(item)[:96] for item in issues[:limit]]


def _finalize_report(report, checks, *, status, available, resolution=None,
                     session_visible=False, full_path_required=False,
                     cli_version=None, guide_version=None, location_class=None,
                     detail=None):
    report.update({
        "available": bool(available),
        "status": status,
        "resolution": resolution,
        "session_visible_on_path": bool(session_visible),
        "full_path_required": bool(full_path_required),
        "location_class": location_class,
        "cli_version": cli_version,
        "guide_version": guide_version,
        "fallback_channel": None if available else CHANNEL_LOCAL,
        "fallback_reason": None if available else status,
        "checks": checks,
        "next_steps": [] if available else list(_NEXT_STEPS.get(status, _NEXT_STEPS["probe_error"])),
        "detail": detail,
    })
    return report


def probe_ego_browser(*, timeout_s=DEFAULT_PROBE_TIMEOUT_S, where_exe=None,
                      install_roots=None, guide_roots=None, user_home=None,
                      env=None, runner=None, admin_check=None):
    """探测 ego-browser 可选通道；返回脱敏报告与内部可执行路径。"""
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) \
            or not (0.05 <= float(timeout_s) <= MAX_PROBE_TIMEOUT_S):
        raise ValueError("probe timeout_s 超出允许范围")
    timeout_s = float(timeout_s)
    env = dict(os.environ) if env is None else dict(env)
    runner = run_command if runner is None else runner
    admin_check = _is_elevated_windows if admin_check is None else admin_check
    checks = []
    report = {
        "schema": PROBE_SCHEMA,
        "channel": CHANNEL_EGO,
        "platform": "windows" if os.name == "nt" else os.name,
        "probe_policy": {
            "shell": False,
            "args_mode": "argv_list",
            "timeout_s": timeout_s,
            "install_or_upgrade_performed": False,
            "browser_started_by_probe": False,
        },
        "available": False,
        "status": "probe_error",
        "fallback_channel": CHANNEL_LOCAL,
        "fallback_reason": "probe_error",
        "resolution": None,
        "session_visible_on_path": False,
        "full_path_required": False,
        "location_class": None,
        "cli_version": None,
        "guide_version": None,
        "next_steps": [],
        "checks": checks,
        "detail": None,
    }

    if os.name != "nt":
        _finalize_report(report, checks, status="unsupported_platform", available=False,
                         detail="windows_only")
        return ProbeOutcome(report, None)

    try:
        elevated = bool(admin_check())
    except Exception:
        elevated = False
    checks.append({
        "name": "terminal_elevation",
        "status": "fail" if elevated else "pass",
        "detail": "elevated_terminal" if elevated else "not_elevated",
    })
    if elevated:
        _finalize_report(report, checks, status="elevated_terminal", available=False,
                         detail="windows_guide_requires_non_elevated_terminal")
        return ProbeOutcome(report, None)

    where_path = Path(where_exe) if where_exe is not None else _default_where_exe(env)
    where_res = _call_runner(runner, [str(where_path), "ego-browser"], timeout_s)
    if where_res.timed_out:
        checks.append({"name": "where_exe_visibility", "status": "timeout",
                       "detail": "where_exe_timeout"})
        _finalize_report(report, checks, status="timeout", available=False,
                         detail="where_exe_timeout")
        return ProbeOutcome(report, None)
    if where_res.error or where_res.returncode not in (0, 1):
        checks.append({"name": "where_exe_visibility", "status": "fail",
                       "detail": "where_exe_failed"})
        _finalize_report(report, checks, status="probe_error", available=False,
                         detail="where_exe_failed")
        return ProbeOutcome(report, None)
    where_lines = [
        line.strip() for line in _decode(where_res.stdout).splitlines() if line.strip()
    ]
    if where_res.returncode == 1:
        where_candidates = []
    else:
        where_candidates = [_valid_where_candidate(line) for line in where_lines]
        if len(where_candidates) > 1:
            checks.append({"name": "where_exe_visibility", "status": "fail",
                           "detail": "multiple_ego_browser_matches"})
            _finalize_report(report, checks, status="name_conflict", available=False,
                             detail="multiple_ego_browser_matches")
            return ProbeOutcome(report, None)
        if where_candidates and where_candidates[0] is None:
            checks.append({"name": "where_exe_visibility", "status": "fail",
                           "detail": "where_match_not_ego_browser_file"})
            _finalize_report(report, checks, status="name_conflict", available=False,
                             detail="where_match_not_ego_browser_file")
            return ProbeOutcome(report, None)
    where_candidate = where_candidates[0] if where_candidates else None
    checks.append({
        "name": "where_exe_visibility",
        "status": "pass" if where_candidate else "fail",
        "detail": "single_visible_candidate" if where_candidate else "not_visible_on_path",
    })

    if install_roots is None:
        roots = [
            _env_get(env, "ProgramW6432"), _env_get(env, "ProgramFiles"),
            _env_get(env, "ProgramFiles(x86)") or _env_get(env, "ProgramFilesX86"),
            _env_get(env, "LOCALAPPDATA") or _env_get(env, "LocalApplicationData"),
        ]
        seen_roots = set()
        clean_roots = []
        for item in roots:
            if not item:
                continue
            key = os.path.normcase(os.path.abspath(item))
            if key in seen_roots:
                continue
            seen_roots.add(key)
            clean_roots.append(Path(item))
    else:
        clean_roots = [Path(item) for item in install_roots]
    known = _find_known_installs(clean_roots)
    if len(known) > 1:
        checks.append({"name": "known_install_location", "status": "fail",
                       "detail": "multiple_known_installs"})
        _finalize_report(report, checks, status="name_conflict", available=False,
                         detail="multiple_known_installs")
        return ProbeOutcome(report, None)
    known_candidate, known_version_dir = known[0] if known else (None, None)
    checks.append({
        "name": "known_install_location",
        "status": "pass" if known_candidate else "fail",
        "detail": "single_known_install" if known_candidate else "not_found_in_known_locations",
    })
    if where_candidate and known_candidate:
        if os.path.normcase(str(where_candidate)) != os.path.normcase(str(known_candidate)):
            checks.append({"name": "candidate_consistency", "status": "fail",
                           "detail": "where_candidate_differs_from_known_install"})
            _finalize_report(report, checks, status="name_conflict", available=False,
                             detail="where_candidate_differs_from_known_install")
            return ProbeOutcome(report, None)
    candidate = where_candidate or known_candidate
    if candidate is None:
        _finalize_report(report, checks, status="not_installed", available=False,
                         detail="ego_browser_not_found")
        return ProbeOutcome(report, None)
    resolution = "where_exe" if where_candidate else "known_install_location"
    session_visible = bool(where_candidate)
    loc_class = "path" if where_candidate else _location_class(candidate, env)
    checks.append({
        "name": "candidate_consistency",
        "status": "pass",
        "detail": "single_candidate" if not (where_candidate and known_candidate)
        else "where_matches_known_install",
    })

    version_res = _call_runner(runner, [str(candidate), "--version"], timeout_s)
    if version_res.timed_out:
        checks.append({"name": "cli_version", "status": "timeout", "detail": "version_timeout"})
        _finalize_report(report, checks, status="timeout", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         detail="version_timeout")
        return ProbeOutcome(report, None)
    if version_res.error or version_res.returncode != 0:
        checks.append({"name": "cli_version", "status": "fail", "detail": "version_probe_failed"})
        _finalize_report(report, checks, status="version_unknown", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         detail="version_probe_failed")
        return ProbeOutcome(report, None)
    version_text = _decode(version_res.stdout) + "\n" + _decode(version_res.stderr)
    match = _CLI_VERSION_RE.search(version_text)
    cli_version = match.group(1) if match else None
    if not cli_version:
        checks.append({"name": "cli_version", "status": "fail", "detail": "version_unparsed"})
        _finalize_report(report, checks, status="version_unknown", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         detail="version_unparsed")
        return ProbeOutcome(report, None)
    if (known_version_dir and _SEMVER_DIR_RE.fullmatch(known_version_dir)
            and known_version_dir != cli_version):
        checks.append({"name": "cli_version", "status": "fail",
                       "detail": "version_dir_mismatch"})
        _finalize_report(report, checks, status="version_unknown", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail="version_dir_mismatch")
        return ProbeOutcome(report, None)
    checks.append({"name": "cli_version", "status": "pass", "detail": "semver_parsed"})

    if guide_roots is None:
        home = Path(user_home) if user_home is not None else Path.home()
        roots = [home / rel for rel in GUIDE_REL_DEFAULT]
    else:
        roots = [Path(item) for item in guide_roots]
    complete_guides = []
    incomplete_guides = []
    for root in roots:
        result = _validate_local_guide(root)
        if result["complete"]:
            complete_guides.append(result)
        elif (root / "SKILL.md").is_file():
            incomplete_guides.append(result)
    if not complete_guides:
        detail = "local_guide_missing_or_incomplete"
        if incomplete_guides:
            detail = "local_guide_incomplete:" + ",".join(_safe_issues(incomplete_guides[0]["issues"]))
        checks.append({"name": "local_guide", "status": "fail", "detail": detail})
        _finalize_report(report, checks, status="guide_incomplete", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail=detail)
        return ProbeOutcome(report, None)
    local_versions = {item["version"] for item in complete_guides}
    if len(local_versions) != 1 or None in local_versions:
        checks.append({"name": "local_guide", "status": "fail",
                       "detail": "local_guide_version_conflict"})
        _finalize_report(report, checks, status="guide_incomplete", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail="local_guide_version_conflict")
        return ProbeOutcome(report, None)
    local_guide_version = next(iter(local_versions))
    checks.append({"name": "local_guide", "status": "pass", "detail": "local_guide_complete"})

    skill_res = _call_runner(runner, [str(candidate), "skill"], timeout_s)
    if skill_res.timed_out:
        checks.append({"name": "runtime_guide", "status": "timeout", "detail": "skill_timeout"})
        _finalize_report(report, checks, status="timeout", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail="skill_timeout")
        return ProbeOutcome(report, None)
    if skill_res.error or skill_res.returncode != 0:
        checks.append({"name": "runtime_guide", "status": "fail", "detail": "skill_command_failed"})
        _finalize_report(report, checks, status="guide_incomplete", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail="skill_command_failed")
        return ProbeOutcome(report, None)
    runtime = _validate_runtime_guide(_decode(skill_res.stdout))
    if not runtime["complete"]:
        detail = "runtime_guide_incomplete:" + ",".join(_safe_issues(runtime["issues"]))
        checks.append({"name": "runtime_guide", "status": "fail", "detail": detail})
        _finalize_report(report, checks, status="guide_incomplete", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail=detail)
        return ProbeOutcome(report, None)
    runtime_version = runtime["version"]
    if runtime_version != local_guide_version:
        checks.append({"name": "runtime_guide", "status": "fail",
                       "detail": "guide_version_mismatch"})
        _finalize_report(report, checks, status="guide_incomplete", available=False,
                         resolution=resolution, session_visible=session_visible,
                         full_path_required=not session_visible, location_class=loc_class,
                         cli_version=cli_version, detail="guide_version_mismatch")
        return ProbeOutcome(report, None)
    checks.append({"name": "runtime_guide", "status": "pass", "detail": "runtime_guide_complete"})
    checks.append({"name": "guide_version_match", "status": "pass", "detail": "versions_match"})

    _finalize_report(report, checks, status="available", available=True,
                     resolution=resolution, session_visible=session_visible,
                     full_path_required=not session_visible, cli_version=cli_version,
                     guide_version=runtime_version, location_class=loc_class)
    return ProbeOutcome(report, str(candidate))


def _js(value):
    return json.dumps(value, ensure_ascii=False)


_PRELUDE_OWNED = """
const SPACE = __SPACE__;
const entry = (await listTaskSpaces()).find((s) => s.name === SPACE);
if (!entry) { throw new Error("dedicated_space_missing"); }
if (entry.ownership === "user" || entry.ownership === "agentDelegatedToUser") {
  throw new Error("dedicated_space_not_owned");
}
const task = await useTaskSpace(SPACE);
const page = task.page("p1");
"""

_JS_NAV_STATUS = """
const entries = performance.getEntriesByType("navigation");
const navEntry = entries && entries.length ? entries[0] : null;
return navEntry && typeof navEntry.responseStatus === "number" ? navEntry.responseStatus : null;
"""


def _open_list_script(space, url, timeout_ms):
    script = """
const SPACE = __SPACE__;
const task = await createTaskSpace(SPACE);
const page = task.page("p1");
await page.goto(__URL__, { waitUntil: "domcontentloaded", timeout: __TIMEOUT__ });
const status = await page.evaluate(() => {
__NAV_STATUS__
});
console.log(__MARK__ + JSON.stringify({ status: status }));
"""
    return (script.replace("__SPACE__", _js(space))
            .replace("__URL__", _js(url))
            .replace("__TIMEOUT__", _js(int(timeout_ms)))
            .replace("__NAV_STATUS__", _JS_NAV_STATUS)
            .replace("__MARK__", _js(RESULT_MARKER)))


def _open_detail_script(space, selector, timeout_ms):
    script = _PRELUDE_OWNED + """
const selector = __SELECTOR__;
await page.click(selector, { timeout: __TIMEOUT__, label: "open questionnaire detail" });
await page.waitForLoadState("domcontentloaded", { timeout: __TIMEOUT__ });
const status = await page.evaluate(() => {
__NAV_STATUS__
});
console.log(__MARK__ + JSON.stringify({ status: status }));
"""
    return (script.replace("__SPACE__", _js(space))
            .replace("__SELECTOR__", _js(selector))
            .replace("__TIMEOUT__", _js(int(timeout_ms)))
            .replace("__NAV_STATUS__", _JS_NAV_STATUS)
            .replace("__MARK__", _js(RESULT_MARKER)))


def _snapshot_script(space):
    script = _PRELUDE_OWNED + """
const scene = await page.evaluate(() => {
  const textOf = (el) => (el && typeof el.textContent === "string" ? el.textContent.trim() : "");
  const markerNode = document.querySelector("[data-page]");
  const objectNode = document.querySelector("main[data-questionnaire-id]");
  const rows = Array.from(document.querySelectorAll('[data-role="questionnaire-row"]')).map((node) => {
    const nameNode = node.querySelector('[data-role="questionnaire-name"]');
    const statusNode = node.querySelector('[data-role="questionnaire-status"]');
    const linkNode = node.querySelector('[data-role="questionnaire-open"]');
    return {
      id: node.getAttribute("data-questionnaire-id"),
      name: textOf(nameNode),
      status: textOf(statusNode),
      open_id: linkNode ? linkNode.getAttribute("data-questionnaire-id") : null,
      href: linkNode ? (linkNode.getAttribute("href") || "") : ""
    };
  });
  const fields = Array.from(document.querySelectorAll('[data-role="detail-field"]')).map((node) => {
    const labelNode = node.querySelector('[data-role="field-label"]');
    const valueNode = node.querySelector('[data-role="field-value"]');
    return { label: textOf(labelNode), value: textOf(valueNode) };
  });
  return {
    route: location.pathname,
    page_marker: markerNode ? markerNode.getAttribute("data-page") : null,
    object_id: objectNode ? objectNode.getAttribute("data-questionnaire-id") : null,
    list_rows: rows,
    detail_fields: fields
  };
});
console.log(__MARK__ + JSON.stringify(scene));
"""
    return (script.replace("__SPACE__", _js(space))
            .replace("__MARK__", _js(RESULT_MARKER)))


def _finish_script(space):
    script = """
const SPACE = __SPACE__;
const entry = (await listTaskSpaces()).find((s) => s.name === SPACE);
if (!entry) {
  console.log(__MARK__ + JSON.stringify({ status: "already_absent", finish: null, remaining: 0 }));
} else if (entry.ownership === "user" || entry.ownership === "agentDelegatedToUser") {
  console.log(__MARK__ + JSON.stringify({ status: "not_owned", finish: null, remaining: 1 }));
} else {
  const task = await useTaskSpace(SPACE);
  const result = await task.finish({ keep: [] });
  const remaining = (await listTaskSpaces()).filter((s) => s.name === SPACE).length;
  console.log(__MARK__ + JSON.stringify({ status: "finished", finish: result, remaining: remaining }));
}
"""
    return (script.replace("__SPACE__", _js(space))
            .replace("__MARK__", _js(RESULT_MARKER)))


def _parse_marked_payload(stdout):
    text = _decode(stdout)
    for line in text.splitlines():
        if RESULT_MARKER in line:
            index = line.find(RESULT_MARKER)
            raw = line[index + len(RESULT_MARKER):].strip()
            try:
                payload = json.loads(raw)
            except ValueError:
                raise EgoDriverError("ego-browser result payload invalid") from None
            if isinstance(payload, dict):
                return payload
            raise EgoDriverError("ego-browser result payload not object")
    raise EgoDriverError("ego-browser result marker missing")


class EgoBrowserDriver:
    """S3 driver 协议的 ego-browser 适配器：仅专用 Space + 固定只读脚本。

    - 首轮 createTaskSpace(专用名)，后续轮只 useTaskSpace(同名) 且不抢占用户 Space；
    - 每轮为独立 `ego-browser nodejs -e <固定脚本>` 调用，参数数组、无 shell、限时；
    - close() 执行 task.finish({keep: []}) 并读回确认专用 Space 不存在；
    - 不持久化页面原文/截图/Cookie，只返回 S3 白名单脱敏字段。
    """

    def __init__(self, config, *, cli_path, space_name=None, runner=None):
        if not cli_path or not isinstance(cli_path, str):
            raise ChannelInputError("ego-browser 可执行路径缺失")
        space = space_name or (SPACE_PREFIX + uuid.uuid4().hex[:12])
        if not _SPACE_RE.fullmatch(space):
            raise ChannelInputError("专用 Space 名称非法")
        self._base_origin = config.base_url
        self._timeout_ms = int(config.timeout_ms)
        self._cli_path = cli_path
        self._space_name = space
        self._runner = run_command if runner is None else runner
        self._space_created = False
        self._closed = False
        self._cleanup_report = {
            "attempted": False,
            "verified": False,
            "status": "not_run",
            "remaining_spaces": None,
            "closed_space": None,
            "closed_managed_labels": [],
            "kept_managed_labels": [],
            "preserved_unmanaged_count": None,
            "reason": None,
        }

    @property
    def space_name(self):
        return self._space_name

    def cleanup_report(self):
        return dict(self._cleanup_report)

    def _round_timeout_s(self):
        return max(1.0, self._timeout_ms / 1000.0 + 5.0)

    def _run_round(self, script):
        result = _call_runner(
            self._runner,
            [self._cli_path, "nodejs", "-e", script],
            self._round_timeout_s(),
        )
        if result.timed_out:
            raise TimeoutError("ego-browser nodejs round timed out")
        if result.error or result.returncode != 0:
            raise EgoDriverError("ego-browser nodejs round failed")
        return _parse_marked_payload(result.stdout)

    def open_list(self):
        if self._closed:
            raise EgoDriverError("ego-browser driver already closed")
        self._space_created = True
        url = self._base_origin + rw.ROUTES["questionnaire_list"]
        payload = self._run_round(_open_list_script(self._space_name, url, self._timeout_ms))
        status = payload.get("status")
        if status is None:
            return None
        if isinstance(status, bool) or not isinstance(status, int):
            raise EgoDriverError("ego-browser navigation status invalid")
        return status

    def open_detail(self, questionnaire_id):
        if not isinstance(questionnaire_id, str) or not rw._ID_RE.fullmatch(questionnaire_id):
            raise rw.WorkflowInputError("内部详情编号非法")
        selector = (
            f'[data-role="questionnaire-row"][data-questionnaire-id="{questionnaire_id}"] '
            f'[data-role="questionnaire-open"]'
        )
        payload = self._run_round(_open_detail_script(self._space_name, selector, self._timeout_ms))
        status = payload.get("status")
        if status is None:
            return None
        if isinstance(status, bool) or not isinstance(status, int):
            raise EgoDriverError("ego-browser navigation status invalid")
        return status

    def snapshot(self):
        raw = self._run_round(_snapshot_script(self._space_name))
        rows = []
        for item in raw.get("list_rows") or []:
            if not isinstance(item, dict):
                continue
            href = item.get("href") or ""
            link_same_origin, link_path, link_has_query = rw._same_origin_href(
                href if isinstance(href, str) else "", self._base_origin
            )
            raw_status = item.get("status")
            status_value, status_flags = rw._sanitize_value_checked(raw_status, 80)
            rows.append({
                "id": rw._sanitize_value(item.get("id"), 80),
                "name": rw._sanitize_value(item.get("name"), 120),
                "status": status_value,
                "status_present": bool(raw_status is not None and str(raw_status).strip() and status_value),
                "status_lossless": bool(status_flags["lossless"]),
                "status_cleaned": bool(status_flags["cleaned"]),
                "status_truncated": bool(status_flags["truncated"]),
                "open_id": rw._sanitize_value(item.get("open_id"), 80),
                "link_same_origin": bool(link_same_origin),
                "link_path": rw._sanitize_value(link_path, 120) if link_same_origin else None,
                "link_has_query": bool(link_has_query),
            })
        fields = []
        for item in raw.get("detail_fields") or []:
            if not isinstance(item, dict):
                continue
            raw_value = item.get("value")
            if raw_value is None:
                raw_value = ""
            field_value, value_status = rw._sanitize_value_checked(raw_value, 300)
            fields.append({
                "label": rw._sanitize_value(item.get("label"), 80),
                "value": field_value,
                "value_lossless": value_status["lossless"],
                "value_cleaned": value_status["cleaned"],
                "value_truncated": value_status["truncated"],
            })
        return {
            "route": rw._sanitize_value(raw.get("route"), 160),
            "page_marker": rw._sanitize_value(raw.get("page_marker"), 80),
            "object_id": rw._sanitize_value(raw.get("object_id"), 80),
            "list_rows": rows,
            "detail_fields": fields,
        }

    def policy_summary(self):
        return {
            "off_origin_attempts_blocked": 0,
            "persistent_profile": True,
            "off_origin_interception": False,
        }

    def close(self):
        if self._closed:
            return
        self._closed = True
        if not self._space_created:
            self._cleanup_report.update({
                "attempted": False,
                "verified": True,
                "status": "not_applicable",
                "remaining_spaces": 0,
                "reason": "space_never_created",
            })
            return
        self._cleanup_report["attempted"] = True
        try:
            payload = self._run_round(_finish_script(self._space_name))
        except Exception as exc:  # noqa: BLE001 - 清理失败必须如实披露
            self._cleanup_report.update({
                "verified": False,
                "status": "failed",
                "reason": type(exc).__name__,
            })
            return
        finish = payload.get("finish") if isinstance(payload.get("finish"), dict) else {}
        closed_labels = finish.get("closedManagedLabels") or []
        kept_labels = finish.get("keptManagedLabels") or []
        remaining = payload.get("remaining")
        status = payload.get("status")
        ok_cleanup = (
            status == "finished"
            and bool(finish.get("closedSpace"))
            and not kept_labels
            and not finish.get("preservedUnmanagedCount")
            and isinstance(remaining, int) and not isinstance(remaining, bool)
            and remaining == 0
        )
        self._cleanup_report.update({
            "verified": bool(ok_cleanup),
            "status": "finished" if ok_cleanup else str(status or "failed"),
            "remaining_spaces": remaining if isinstance(remaining, int) and not isinstance(remaining, bool) else None,
            "closed_space": bool(finish.get("closedSpace")),
            "closed_managed_labels": [str(x)[:20] for x in closed_labels][:10],
            "kept_managed_labels": [str(x)[:20] for x in kept_labels][:10],
            "preserved_unmanaged_count": finish.get("preservedUnmanagedCount"),
            "reason": None if ok_cleanup else "cleanup_not_verified",
        })

    def __del__(self):
        # 不在这里触发外部进程；由 S3 finally 显式 close。
        pass


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_ego_run(trace, out_dir, questionnaire_id):
    verification = {
        "object_matched": False,
        "requested_object_id": None,
        "actual_object_id": None,
        "selected_object_id": None,
        "linked_target": None,
        "trace_status": None,
        "evidence_verified": False,
        "evidence_error": None,
        "trace_sha256": None,
        "step_count": 0,
    }
    if not isinstance(trace, dict):
        verification["evidence_error"] = "trace_missing"
        return verification
    verification["trace_status"] = trace.get("status")
    workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
    workflow_id = workflow.get("id")
    verification["workflow_id"] = workflow_id
    result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
    verification["linked_target"] = result.get("linked_target")
    verification["status_outcome"] = (
        result.get("status_outcome") if workflow_id == rw.STATUS_WORKFLOW_ID else None
    )
    steps = trace.get("steps") if isinstance(trace.get("steps"), list) else []
    verification["step_count"] = len(steps)
    by_id = {item.get("step_id"): item for item in steps if isinstance(item, dict)}
    s2 = by_id.get("02-locate-object") or {}
    s3 = by_id.get("03-open-detail") or {}
    read_step_id = ("04-read-status" if workflow_id == rw.STATUS_WORKFLOW_ID
                    else "04-read-linked-target")
    s4 = by_id.get(read_step_id) or {}
    a2 = s2.get("actual") if isinstance(s2.get("actual"), dict) else {}
    a3 = s3.get("actual") if isinstance(s3.get("actual"), dict) else {}
    a4 = s4.get("actual") if isinstance(s4.get("actual"), dict) else {}
    verification["selected_object_id"] = a2.get("selected_id")
    verification["requested_object_id"] = a3.get("requested_object_id")
    verification["actual_object_id"] = a3.get("object_id")
    verification["object_matched"] = bool(
        trace.get("status") == "ok"
        and result.get("questionnaire_id") == questionnaire_id
        and a2.get("selected_id") == questionnaire_id
        and a3.get("requested_object_id") == questionnaire_id
        and a3.get("object_id") == questionnaire_id
        and a4.get("object_id") == questionnaire_id
        and s3.get("status") == "ok" and s4.get("status") == "ok"
    )
    if trace.get("status") == "ok":
        try:
            digest = hts.validate_trace_evidence(trace, out_dir)
            verification["evidence_verified"] = True
            verification["trace_sha256"] = digest.get("trace_sha256")
        except Exception as exc:  # noqa: BLE001 - 证据核对失败如实披露
            code = getattr(exc, "code", None) or type(exc).__name__
            verification["evidence_error"] = str(code)[:60]
    else:
        verification["evidence_error"] = "trace_not_ok"
    return verification


def _write_json_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def run_channel_workflow(*, base_url, questionnaire_id, target_label=rw.DEFAULT_TARGET_LABEL,
                         run_id, round_id, out_dir, workflow_id=rw.WORKFLOW_ID,
                         guard_state=None, timeout_ms=rw.DEFAULT_TIMEOUT_MS,
                         allowed_origins=None, channel="auto",
                         probe_timeout_s=DEFAULT_PROBE_TIMEOUT_S,
                         probe_outcome=None, workflow_runner=None, driver_runner=None):
    """探测并选择通道；可用时在专用 Space 走 ego-browser，否则派发前回退 Playwright。"""
    if channel not in CHANNELS:
        raise ChannelInputError(f"未知通道：{channel!r}")
    runner_fn = workflow_runner or rw.run_workflow
    out = Path(out_dir)
    if probe_outcome is not None and not isinstance(probe_outcome, ProbeOutcome):
        raise ChannelInputError("probe_outcome 类型非法")

    probe_report = None
    outcome = probe_outcome
    if channel == CHANNEL_LOCAL:
        channel_used = CHANNEL_LOCAL
        fallback_used = False
        fallback_reason = "forced_local_playwright"
        outcome = None
    else:
        if outcome is None:
            outcome = probe_ego_browser(timeout_s=probe_timeout_s)
        probe_report = outcome.report
        if probe_report.get("available"):
            channel_used = CHANNEL_EGO
            fallback_used = False
            fallback_reason = None
        else:
            if channel == CHANNEL_EGO:
                raise ChannelInputError(
                    f"ego-browser 不可用（{probe_report.get('status')}），拒绝强制使用"
                )
            channel_used = CHANNEL_LOCAL
            fallback_used = True
            fallback_reason = probe_report.get("fallback_reason") or probe_report.get("status")

    ego_report = None
    if channel_used == CHANNEL_EGO:
        if not outcome or not outcome.executable_path:
            raise ChannelInputError("ego-browser 可执行路径缺失")
        space_name = SPACE_PREFIX + uuid.uuid4().hex[:12]
        created_drivers = []

        def factory(config):
            driver = EgoBrowserDriver(
                config,
                cli_path=outcome.executable_path,
                space_name=space_name,
                runner=driver_runner,
            )
            created_drivers.append(driver)
            return driver

        trace = runner_fn(
            base_url=base_url,
            questionnaire_id=questionnaire_id,
            target_label=target_label,
            run_id=run_id,
            round_id=round_id,
            out_dir=out,
            workflow_id=workflow_id,
            guard_state=guard_state,
            browser_channel=CHANNEL_EGO,
            timeout_ms=timeout_ms,
            allowed_origins=allowed_origins,
            driver_factory=factory,
        )
        cleanup = (created_drivers[0].cleanup_report() if created_drivers else {
            "attempted": False, "verified": False, "status": "driver_not_created",
            "remaining_spaces": None, "reason": "driver_not_created",
        })
        verification = _verify_ego_run(trace, out, questionnaire_id)
        ego_report = {
            "dedicated_space": space_name.startswith(SPACE_PREFIX),
            "space_prefix": SPACE_PREFIX,
            "space_sha256_prefix": hashlib.sha256(space_name.encode("utf-8")).hexdigest()[:12],
            "rounds_model": "one_ego_browser_nodejs_round_per_driver_call",
            "cleanup": cleanup,
            "verification": verification,
            "network_policy": {
                "navigation_scope": "loopback" if allowed_origins is None else "explicit_allowlist",
                "off_origin_interception": False,
                "note": "ego-browser 官方指南未提供 Playwright route 拦截；仅导航到 S3 校验通过的 origin 的固定只读路由，本地 fixture 无外站子资源，不访问真实网站/个人资料",
            },
        }
    else:
        trace = runner_fn(
            base_url=base_url,
            questionnaire_id=questionnaire_id,
            target_label=target_label,
            run_id=run_id,
            round_id=round_id,
            out_dir=out,
            workflow_id=workflow_id,
            guard_state=guard_state,
            browser_channel=CHANNEL_LOCAL,
            timeout_ms=timeout_ms,
            allowed_origins=allowed_origins,
            driver_factory=None,
        )

    report = {
        "schema": REPORT_SCHEMA,
        "channel_requested": channel,
        "channel_selected": channel_used,
        "channel_used": channel_used,
        "fallback": {
            "used": bool(fallback_used),
            "reason": fallback_reason,
            "only_before_dispatch": True,
            "unknown_action_retried_on_other_channel": False,
        },
        "probe": probe_report,
        "ego": ego_report,
        "trace_ref": "trace.json",
        "trace_status": trace.get("status") if isinstance(trace, dict) else None,
        "adjudication": {"performed": False, "business_verdict": None},
        "report_ref": "channel-report.json",
    }
    out.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(out / "channel-report.json", report)
    return {"trace": trace, "channel_report": report}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="ego_browser_channel.py",
        description="LH-HYBRID-01 S5：ego(lite)/ego-browser 可选能力探测与接入",
    )
    sub = parser.add_subparsers(dest="cmd")
    probe_p = sub.add_parser("probe", help="探测 ego-browser 可用性并输出脱敏状态")
    probe_p.add_argument("--timeout-ms", type=int, default=int(DEFAULT_PROBE_TIMEOUT_S * 1000))
    probe_p.add_argument("--out", help="可选：将探测报告写入 JSON 文件")

    run_p = sub.add_parser("run", help="探测并按可用通道运行 S3 只读工作流")
    run_p.add_argument("--workflow", default=rw.WORKFLOW_ID)
    run_p.add_argument("--base-url", required=True)
    run_p.add_argument("--questionnaire-id", required=True)
    run_p.add_argument("--target-label", default=rw.DEFAULT_TARGET_LABEL)
    run_p.add_argument("--run-id", required=True)
    run_p.add_argument("--round-id", required=True)
    run_p.add_argument("--out-dir", required=True)
    run_p.add_argument("--guard-state")
    run_p.add_argument("--timeout-ms", type=int, default=rw.DEFAULT_TIMEOUT_MS)
    run_p.add_argument("--allow-origin", action="append", default=None)
    run_p.add_argument("--channel", choices=CHANNELS, default="auto")
    run_p.add_argument("--probe-timeout-ms", type=int, default=int(DEFAULT_PROBE_TIMEOUT_S * 1000))
    return parser


def _validate_probe_timeout_ms(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 200 <= value <= MAX_PROBE_TIMEOUT_S * 1000:
        raise ChannelInputError("probe timeout_ms 必须是 200~30000 的整数")
    return value


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "probe":
        try:
            timeout_ms = _validate_probe_timeout_ms(args.timeout_ms)
            outcome = probe_ego_browser(timeout_s=timeout_ms / 1000.0)
        except (ChannelInputError, ValueError, TypeError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
        if args.out:
            try:
                _write_json_atomic(args.out, outcome.report)
            except OSError as exc:
                print(json.dumps({"error": type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
                return 2
        print(json.dumps(outcome.report, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "run":
        try:
            probe_timeout_ms = _validate_probe_timeout_ms(args.probe_timeout_ms)
            result = run_channel_workflow(
                base_url=args.base_url,
                questionnaire_id=args.questionnaire_id,
                target_label=args.target_label,
                run_id=args.run_id,
                round_id=args.round_id,
                out_dir=args.out_dir,
                workflow_id=args.workflow,
                guard_state=args.guard_state,
                timeout_ms=args.timeout_ms,
                allowed_origins=args.allow_origin,
                channel=args.channel,
                probe_timeout_s=probe_timeout_ms / 1000.0,
            )
        except (rw.WorkflowInputError, ChannelInputError, ValueError, OSError, TypeError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
        print(json.dumps(result["channel_report"], ensure_ascii=False, indent=2))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
