"""方法论按需渲染：主提示词 + 必载两件 + references 分节。

渲染哈希以**最终产物（含 envelope）**为基准；同一产物同时用于 stdout (a)
与整件落盘 (b)，避免两个“完整”口径不一致。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from .locks import content_tree_hash
from .paths import repo_root

MARKER = "WAA_CORE_CONTEXT_V1"
CORE_REL = "agents/web-acceptance-assurance.md"
REQUIRED_DOCS = ["references/runbook-gates.md", "references/self-check.md"]
INDEX_TABLE_HEADER = "| 时机 | 读什么 | 关键约定 |"


def strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].lstrip("\r\n")
    return text


def read_doc(root: Path, rel: str) -> str:
    raw = (root / rel).read_text(encoding="utf-8")
    return strip_frontmatter(raw) if rel.startswith("agents/") else raw


def render_required(root: Path, core_sha: str, session_id: str = "",
                    fidelity: str = "full") -> bytes:
    chunks = [
        f"<!-- {MARKER} core_context_sha256={core_sha} core_sha256={core_sha} "
        f"session={session_id} fidelity={fidelity} -->\n",
        f"\n===== {CORE_REL} (core) =====\n\n",
        read_doc(root, CORE_REL).rstrip(),
        "\n",
    ]
    for rel in REQUIRED_DOCS:
        chunks.extend([
            f"\n===== {rel} (required) core_sha256={core_sha} =====\n\n",
            read_doc(root, rel).rstrip(),
            "\n",
        ])
    return "".join(chunks).encode("utf-8")


def content_hash(rendered: bytes) -> str:
    return hashlib.sha256(rendered).hexdigest()


def _anchor_table(root: Path) -> list[str]:
    """主提示词“时机 | 读什么 | 关键约定”表内的显式路径。"""
    text = (root / CORE_REL).read_text(encoding="utf-8")
    if INDEX_TABLE_HEADER not in text:
        return []
    table = text.split(INDEX_TABLE_HEADER, 1)[1].split("\n\n", 1)[0]
    paths = re.findall(r"`((?:references|skills|scripts)/[^`]+?\.(?:md|py))", table)
    return sorted(set(paths))


def _supplemental_reads(root: Path) -> list[str]:
    """主提示词表外“补充按需读取”段落中显式登记的 references。"""
    text = (root / CORE_REL).read_text(encoding="utf-8")
    marker = "补充按需读取："
    if marker not in text:
        return []
    tail = text.split(marker, 1)[1].split("\n\n", 1)[0]
    return sorted(set(re.findall(r"`(references/[^`]+?\.md)`", tail)))


def routing_sources(root: Path) -> dict[str, Any]:
    """索引与主提示词按需表 + route-prompts 同源；不按行号定位。"""
    anchor_paths = sorted(set(_anchor_table(root)) | set(_supplemental_reads(root)))
    route_doc = json.loads((root / "references" / "route-prompts.json").read_text("utf-8"))
    route_ids = [x["id"] for x in route_doc.get("prompts", [])]
    # 索引集合 = 主提示词按需表 + 补充按需读取 + references 实际可 section
    # 的文件。route-prompts 的 expected_path 是自然语言判路描述（不是文件
    # 路径），只校验 id 与非空 expected_path，不能伪装成文件集合差。
    reference_paths = sorted(p.relative_to(root).as_posix()
                             for p in (root / "references").glob("*.md"))
    indexed_refs = {p for p in anchor_paths if p.startswith("references/")}
    unindexed = sorted(set(reference_paths) - indexed_refs)
    missing_on_disk = sorted(p for p in anchor_paths if not (root / p).is_file())
    sections = sorted(p.stem for p in (root / "references").glob("*.md"))
    skill_descriptions = {}
    for path in sorted((root / "skills").glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        match = re.search(r'^description:\s*["\']?(.*?)["\']?\s*$', text, re.M)
        if match:
            skill_descriptions[path.parent.name] = match.group(1)
    return {"anchor_paths": anchor_paths, "route_ids": route_ids,
            "sections": sections, "reference_paths": reference_paths,
            "unindexed_references": unindexed,
            "missing_anchor_files": missing_on_disk,
            "route_expected_paths_nonempty": all(
                bool(x.get("expected_path")) for x in route_doc.get("prompts", [])),
            "skill_descriptions": skill_descriptions}


def render_list(root: Path, core_sha: str) -> bytes:
    source = routing_sources(root)
    lines = [f"{MARKER} core_sha256={core_sha}",
             "用法: wa guide --list（本索引）或 wa guide --section=<符号名>",
             "首次激活已交付主提示词 + runbook-gates + self-check；本列表仅供后续按需查阅。",
             "[references]"]
    for section in source["sections"]:
        lines.append(f"- {section}")
    lines.append("[路由锚点]")
    for path in source["anchor_paths"]:
        lines.append(f"- {path}")
    lines.append("[route-prompts] " + ", ".join(source["route_ids"]))
    for name, desc in source["skill_descriptions"].items():
        lines.append(f"[skill:{name}] {desc[:180]}")
    text = "\n".join(lines) + "\n"
    if len(text.encode("utf-8")) > 4096:
        # 索引硬上限：只保留符号名与锚点路径，描述可省略；不得扩成第二套正文。
        lines = lines[:4 + len(source["sections"])] + [
            "[route-prompts] " + ", ".join(source["route_ids"])]
        text = "\n".join(lines) + "\n"
    return text.encode("utf-8")


def section_path(root: Path, symbol: str) -> Path:
    symbol = symbol.removesuffix(".md")
    candidate = root / "references" / f"{symbol}.md"
    if candidate.is_file():
        return candidate
    if symbol in {"core", "agent-core"}:
        return root / CORE_REL
    raise KeyError(symbol)


def render_section(root: Path, symbol: str, core_sha: str) -> bytes:
    path = section_path(root, symbol)
    rel = path.relative_to(root).as_posix()
    header = f"<!-- core_sha256: {core_sha} source: {rel} -->\n"
    return (header + read_doc(root, rel).rstrip() + "\n").encode("utf-8")


def render_all(root: Path, core_sha: str) -> bytes:
    chunks = [render_required(root, core_sha).decode("utf-8")]
    for path in sorted((root / "references").glob("*.md")):
        if path.name in {Path(x).name for x in REQUIRED_DOCS}:
            continue
        chunks.append(render_section(root, path.stem, core_sha).decode("utf-8"))
    return "\n".join(chunks).encode("utf-8")


def current_core_sha(root: Path) -> str:
    return content_tree_hash(root, "core")[0]
