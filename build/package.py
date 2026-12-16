"""分发包构建器：白名单打包 + SHA256 清单 + 离库独立验证（V11）。

发布制品共享同一套内核与协议源（绝不维护多份业务代码）。
白名单 = 发布包允许包含的全部内容；开发态专有目录（tests/bench/docs/
reports/examples/parity-test 等）一律不入包。

用法：
    python build/package.py --out <目录>            # 构建分发包 + SHA256SUMS.txt
    python build/package.py --out <目录> --verify   # 构建后复制到独立的临时目录，
                                                    # 在"无法访问原仓库"语义下复核
                                                    # 完整性并实际执行包内关键脚本
                                                    # （防"偷读原仓库假绿"）

纯标准库，无第三方依赖。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 发布包白名单（相对包根）。目录整体收录；未列出的开发态内容一律排除。
WHITELIST_DIRS = [
    "agents",
    "skills",
    "scripts",
    "references",
    ".codebuddy-plugin",
]
WHITELIST_FILES = [
    "plugin.json",
    "README.md",
]

# 打包后必须存在的关键入口（独立验证的最低集合）。
REQUIRED_IN_PACKAGE = [
    "plugin.json",
    "README.md",
    ".codebuddy-plugin/plugin.json",
    "agents/web-acceptance-assurance.md",
    "skills/waa-core/SKILL.md",
    "skills/requirement-review/SKILL.md",
    "skills/case-generator/SKILL.md",
    "skills/api-test/SKILL.md",
    "skills/figma-ui-parity/SKILL.md",
    "scripts/case_data.py",
    "scripts/coverage_matrix.py",
    "scripts/phase_gate.py",
]

# 离库验证时实际执行的包内关键脚本（V7：关键命令实际执行成功）。
RUN_SMOKE = [
    [sys.executable, "scripts/case_data.py", "--help"],
    [sys.executable, "scripts/coverage_matrix.py", "--help"],
]

EXCLUDED_DIR_NAMES = {"__pycache__", ".pytest_cache"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_package(dest: Path) -> list[Path]:
    copied: list[Path] = []
    for name in WHITELIST_DIRS:
        src = ROOT / name
        if not src.is_dir():
            print(f"package: 警告：白名单目录不存在，跳过 {name}", file=sys.stderr)
            continue
        for item in src.rglob("*"):
            if item.is_dir():
                continue
            if EXCLUDED_DIR_NAMES & set(item.parts):
                continue
            rel = item.relative_to(ROOT)
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied.append(rel)
    for name in WHITELIST_FILES:
        src = ROOT / name
        if not src.is_file():
            print(f"package: 致命：白名单文件缺失，拒绝构建（发布完整性优先）：{name}", file=sys.stderr)
            sys.exit(1)
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        copied.append(Path(name))
    return copied


def write_sums(dest: Path, copied: list[Path]) -> Path:
    lines = [f"{sha256(dest / rel)}  {rel.as_posix()}" for rel in sorted(copied)]
    sums = dest / "SHA256SUMS.txt"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return sums


def verify_sums(dest: Path) -> None:
    sums = dest / "SHA256SUMS.txt"
    for line in sums.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, rel = line.split("  ", 1)
        actual = sha256(dest / rel)
        if actual != expected:
            print(f"package --verify: SHA256 不符：{rel}", file=sys.stderr)
            sys.exit(1)


def verify_independent(dest: Path, workdir: Path) -> None:
    """独立环境验证：把包复制到另一个临时目录（模拟脱离源码仓库），
    复核 SHA256、关键入口存在性，并实际执行包内关键脚本。"""
    isolated = workdir / "isolated-copy"
    shutil.copytree(dest, isolated)
    verify_sums(isolated)

    for rel in REQUIRED_IN_PACKAGE:
        if not (isolated / rel).is_file():
            print(f"package --verify: 包内缺少关键入口：{rel}", file=sys.stderr)
            sys.exit(1)

    # 防偷读探针：隔离副本所在路径不含源码仓库路径，进程 cwd 也在隔离目录。
    for cmd in RUN_SMOKE:
        proc = subprocess.run(
            cmd, cwd=isolated, capture_output=True, text=True, timeout=120,
            env={**os.environ, "PYTHONHASHSEED": "0"},
        )
        if proc.returncode != 0:
            print(
                f"package --verify: 包内脚本执行失败 rc={proc.returncode}: {' '.join(cmd)}\n{proc.stderr}",
                file=sys.stderr,
            )
            sys.exit(1)
    print(f"verify ok: 隔离副本 {isolated} 完整性与关键脚本执行全部通过")


def main() -> None:
    args = sys.argv[1:]
    if "--out" not in args:
        print("用法：python build/package.py --out <目录> [--verify]", file=sys.stderr)
        sys.exit(2)
    out = Path(args[args.index("--out") + 1]).resolve()
    do_verify = "--verify" in args

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    copied = copy_package(out)
    sums = write_sums(out, copied)
    print(f"packaged: {len(copied)} 个文件 -> {out}")
    print(f"checksums: {sums}")

    verify_sums(out)
    if do_verify:
        with tempfile.TemporaryDirectory(prefix="waa-pkg-verify-") as tmp:
            verify_independent(out, Path(tmp))
    print("package: 完成")


if __name__ == "__main__":
    main()