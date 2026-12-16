"""双锁：运行时内容树哈希 + 带外期望值比对。

- 先 include 展开，再 exclude 过滤，匹配基准为仓库根；
- 路径按 POSIX 形式的 UTF-8 字节排序；按 rb 原始字节哈希，不做 CRLF 归一
  （跨平台一致性由仓库根 .gitattributes 统一 eol=lf 前置保障）；
- 期望值只来自 ``wa install`` 原子写入的受管状态文件，绝不在白名单内；
- L0 没有可用锚点时只披露，不伪装成防篡改。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import time
from typing import Any

CORE_INCLUDE = ["agents/", "references/", "scripts/", "skills/",
                "bench/runtime-capabilities.json"]
CORE_EXCLUDE = ["docs/", "tests/", "bench/scores/", ".eval-runs/", "wa/",
                "adapters/", "ports/", "skills/*/tests/",
                "skills/*/scripts/tests/"]
WA_INCLUDE = ["wa/**/*.py", "wa/registry.yaml", "wa/**/*.yaml"]
WA_EXCLUDE = ["wa/tests/", "wa/**/.workspace/", "wa/**/__pycache__/"]

EXPECTED_KEYS = {
    "core": "expected_core_sha",
    "wa": "expected_wa_self_sha",
}


def _match(path: str, pattern: str) -> bool:
    """白名单匹配：目录前缀 / 精确文件 / fnmatch 递归模式。

    目录模式同样支持 ``skills/*/tests/`` 这类通配前缀；``**/`` 额外允许
    匹配零层目录（``wa/**/*.py`` 必须包含 ``wa/guide.py``）。
    """
    from fnmatch import fnmatch
    variants = [pattern]
    if "**/" in pattern:
        variants.append(pattern.replace("**/", ""))
    if pattern.endswith("/"):
        for item in variants:
            prefix = item.rstrip("/") + "/"
            if path.startswith(prefix) or fnmatch(path, prefix + "*"):
                return True
        return False
    return any(path == item or fnmatch(path, item) for item in variants)


def _excluded(path: str, patterns: list[str]) -> bool:
    return any(_match(path, pattern) for pattern in patterns)


def _included(path: str, patterns: list[str]) -> bool:
    return any(_match(path, pattern) for pattern in patterns)


def _collect(root: Path, includes: list[str], excludes: list[str]) -> list[str]:
    files: list[str] = []
    for base in includes:
        base = base.rstrip("/")
        if any(ch in base for ch in "*?["):
            # 通配 include（如 wa/**/*.py）从其静态前缀目录开始遍历，
            # 再对每个相对路径做完整模式匹配。
            static = base.split("*", 1)[0].rstrip("/")
            candidate = root / (static or ".")
            if not candidate.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(candidate):
                dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
                for name in filenames:
                    full = Path(dirpath) / name
                    if not full.is_file():
                        continue
                    rel = full.relative_to(root).as_posix()
                    if _included(rel, includes) and not _excluded(rel, excludes):
                        files.append(rel)
            continue
        candidate = root / base
        if candidate.is_file():
            rel = candidate.relative_to(root).as_posix()
            if not _excluded(rel, excludes):
                files.append(rel)
            continue
        if not candidate.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(candidate):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for name in filenames:
                full = Path(dirpath) / name
                if not full.is_file():
                    continue
                rel = full.relative_to(root).as_posix()
                if not _excluded(rel, excludes):
                    files.append(rel)
    return sorted(set(files), key=lambda p: p.encode("utf-8"))


def file_bytes(path: Path) -> bytes:
    """按 rb 原始字节读取，不做 CRLF 归一。

    方案 §2 原文：文件按 rb 读、不做 CRLF 归一、checkout 差异如实报漂移。
    跨机器一致性由仓库根 .gitattributes（eol=lf）在 Git 层前置保障，
    运行时哈希层只做诚实字节比对。
    """
    return path.read_bytes()


# 兼容别名，避免一次性改完所有调用点。
normalized_file_bytes = file_bytes


BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf",
                   ".zip", ".gz", ".mp4", ".webm", ".woff", ".woff2", ".ttf"}


def content_tree_hash(root: Path, scope: str) -> tuple[str, list[str]]:
    if scope == "core":
        includes, excludes = CORE_INCLUDE, CORE_EXCLUDE
    elif scope == "wa":
        includes, excludes = WA_INCLUDE, WA_EXCLUDE
    else:  # pragma: no cover - 内部调用约束
        raise ValueError(scope)
    files = _collect(root, includes, excludes)
    digest = hashlib.sha256()
    for rel in files:
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(normalized_file_bytes(root / rel))
        digest.update(b"\0")
    return digest.hexdigest(), files


def is_whitelisted_path(rel: str) -> bool:
    rel = rel.replace("\\", "/")
    return (_included(rel, CORE_INCLUDE) and not _excluded(rel, CORE_EXCLUDE)) or \
           (_included(rel, WA_INCLUDE) and not _excluded(rel, WA_EXCLUDE))


def new_state(core_sha: str, wa_sha: str, volatile: dict[str, list[str]] | None = None,
              previous: dict[str, Any] | None = None) -> dict[str, Any]:
    epoch = hashlib.sha256(
        f"{time.time_ns()}:{os.getpid()}".encode("utf-8")).hexdigest()[:16]
    old_epochs = list((previous or {}).get("previous_epochs") or [])
    if previous and previous.get("epoch"):
        old_epochs.append({"epoch": previous["epoch"],
                           "retired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "expected_core_sha": previous.get("expected_core_sha"),
                           "expected_wa_self_sha": previous.get("expected_wa_self_sha")})
    return {
        "schema": "wa-install-state/1",
        "epoch": epoch,
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "expected_core_sha": core_sha,
        "expected_wa_self_sha": wa_sha,
        "core_include": CORE_INCLUDE,
        "core_exclude": CORE_EXCLUDE,
        "wa_include": WA_INCLUDE,
        "wa_exclude": WA_EXCLUDE,
        "volatile_fields": volatile or {},
        "fatal_records": list((previous or {}).get("fatal_records") or []),
        "bindings": list((previous or {}).get("bindings") or []),
        "artifacts": list((previous or {}).get("artifacts") or []),
        "p0_results": dict((previous or {}).get("p0_results") or {}),
        "previous_epochs": old_epochs[-20:],
    }


def read_state(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        if not path.is_file():
            return None, "install_missing"
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "expected_core_sha" not in data:
            return None, "state_invalid"
        return data, None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, f"state_file_unreachable:{type(exc).__name__}"


def atomic_write_state(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".install-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


@contextlib.contextmanager
def state_lock(path: Path, timeout: float = 30.0):
    """跨进程串行化 install/activate 的 read-modify-write。

    锁文件与状态文件同目录、永不删除（删除锁文件会让两个进程拿到不同
    inode）；它不属于 wa/core 白名单。临时文件 + os.replace 继续负责
    原子发布，文件锁负责避免并发更新互相覆盖 bindings/epochs。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    handle = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            deadline = time.monotonic() + timeout
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
        else:  # pragma: no cover - Windows 沙箱不覆盖
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def append_fatal(path: Path, summary: str) -> None:
    """尽量向状态文件追加 FATAL；不可写时由调用方走 stderr 兜底。"""
    state, _ = read_state(path)
    if state is None:
        raise OSError("state unavailable")
    state.setdefault("fatal_records", []).append({
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "summary": summary[:500],
    })
    atomic_write_state(path, state)


def check_locks(root: Path, state: dict[str, Any] | None) -> dict[str, Any]:
    actual_core, core_files = content_tree_hash(root, "core")
    actual_wa, wa_files = content_tree_hash(root, "wa")
    result: dict[str, Any] = {}
    for scope, actual, count in (("core", actual_core, len(core_files)),
                                 ("wa", actual_wa, len(wa_files))):
        expected = (state or {}).get(EXPECTED_KEYS[scope])
        codes: list[str] = []
        if state is None:
            status = "unverified"
            codes.append("install_missing")
        elif not expected:
            status = "unverified"
            codes.append("expected_anchor_missing")
        elif expected == actual:
            status = "ok"
        else:
            status = "mismatch"
            codes.append("expected_sha_stale")
        result[scope] = {"status": status, "actual": actual, "expected": expected,
                         "files": count, "codes": codes}
    return result


def assert_verdict_locks(root: Path, state: dict[str, Any] | None,
                         state_error: str | None) -> tuple[bool, list[str], dict[str, Any]]:
    """verdict 专用：缺 install / 失配一律拒签；返回 (ok, errors, report)。"""
    locks = check_locks(root, state)
    errors: list[str] = []
    if state_error:
        errors.append(state_error)
    if state is None:
        errors.append("install_missing: 先运行 wa install")
    for scope in ("core", "wa"):
        item = locks[scope]
        if item["status"] != "ok":
            errors.extend(f"{scope}:{code}" for code in item["codes"])
    return not errors, errors, locks
