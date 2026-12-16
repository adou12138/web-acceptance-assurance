"""Hermes skills 适配包生成器（确定性：从仓库源产出，不改源、不手工双写）。

背景：Agent Plugins v1 包在 Hermes 只完成"插件注册"，包内 skills/ 不会进入
对话 skills 系统（官方 schema 顶层无 skills 字段，required 仅 $schema/name；
skills 发现走固定目录根约定，plugins/<slug>/ 不在其中；原生 plugin.yaml 插件
须 register(ctx) 显式 register_skill，v1 纯数据包无此通道——2026-12-16 以
运行时源码 + schema + plugins doctor 实证，详见 references/portability.md §七）。
要让 /skills 出现 waa 五 skill，需按 Hermes skill 规范
（bundled-skills/software-development/hermes-agent-skill-authoring）把
skill 直装到 <hermes home>/skills/。

本生成器从仓库源产出"包根平铺"形态的适配包：
    <out>/
      waa-core/ requirement-review/ case-generator/ api-test/ figma-ui-parity/
      scripts/  references/  agents/   [config/]
部署时把 <out>/* 平铺/链接到 <hermes home> 下（skills/<name>、根下共享层目录），
使仓库既有 `../../scripts`、`../../references` 相对引用与脚本内 parents[3]
包根定位全部成立——**脚本零改动**。

SKILL.md 适配（仅生成件，WorkBuddy 源不动）：
- frontmatter：description 替换为 ≤60 字符硬线短句（Hermes 系统提示 57 字符
  截断会导致触发失效）；保留原 name/version；补 author/license/platforms/
  metadata.hermes；
- 正文引用按"skill 自带存在则保留、包根存在则加 ../../"判定改写；跨 skill
  `skills/<other>/...` → `../<other>/...`；`<专家包>` → `<Hermes 根目录>`。

用法：
    python build/hermes_skills.py --out D:/Users/personal_plugins/waa-hermes
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ["waa-core", "requirement-review", "case-generator", "api-test", "figma-ui-parity"]
DEFAULT_OUT = Path("D:/Users/personal_plugins/waa-hermes")

# Hermes 侧 description（≤60 字符硬线；四单项须含 waa-core 指引；生成时 len 断言）
DESCRIPTIONS = {
    "waa-core": "砺衡测试·Web 新需求完整验收测试：自主探索、实际执行、证据裁决三阶段流程",
    "requirement-review": "仅需求评审单项：PRD 八维度定性评审产出 review-result.json；完整验收用 waa-core",
    "case-generator": "仅用例生成单项：cases JSON 唯一事实源，过门禁渲染交付视图；完整验收用 waa-core",
    "api-test": "仅接口测试单项：契约审查、契约驱动生成、批量冒烟、16 列问题单；完整验收用 waa-core",
    "figma-ui-parity": "仅 UI 一致性单项：设计稿 vs 页面 50 维还原深查；完整验收用 waa-core",
}

# 裸包根引用（前面不能是字母/数字/点/斜杠/连字符，避免误匹配 ../../ 与词中）
REF_RE = re.compile(
    r"(?<![\w./\-])((?:references|scripts|agents|config)/[A-Za-z0-9_\-./]+\.(?:md|py|json|cjs|js))"
)
CROSS_RE = re.compile(
    r"(?<![\w./\-])skills/((?:waa-core|requirement-review|case-generator|api-test|figma-ui-parity)/[A-Za-z0-9_\-./]+)"
)

# 权限异常的缓存目录不入适配包（实测 .pytest_cache 拒绝访问会令 copytree 整体失败）
IGNORE = shutil.ignore_patterns(".pytest_cache", "__pycache__")


def _exists(p: Path) -> bool:
    return p.is_file()


def rewrite_body(body: str, skill: str) -> tuple[str, list[str]]:
    """按存在性判定改写正文引用；返回 (新正文, 改写记录)。"""
    notes: list[str] = []
    skill_dir = ROOT / "skills" / skill

    def sub_ref(m: re.Match) -> str:
        rel = m.group(1)
        if _exists(skill_dir / rel):
            return rel  # skill 自带，保留
        if _exists(ROOT / rel):
            notes.append(f"{rel} -> ../../{rel}")
            return f"../../{rel}"
        return rel  # 描述性/两处都不存在，保留原文

    def sub_cross(m: re.Match) -> str:
        rel = m.group(1)
        notes.append(f"skills/{rel} -> ../{rel}")
        return f"../{rel}"

    body = REF_RE.sub(sub_ref, body)
    body = CROSS_RE.sub(sub_cross, body)
    body = body.replace("<专家包>", "<Hermes 根目录（HERMES_HOME）>")
    return body, notes


def build_file(skill: str, desc: str) -> str:
    """生成适配版 SKILL.md 全文（frontmatter 重写 + 正文改写）。"""
    src = (ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    if not src.startswith("---"):
        raise SystemExit(f"{skill}: 源 SKILL.md 缺 frontmatter")
    fm_raw = src.split("---", 2)[1]
    m = re.search(r"^version:\s*(.+)$", fm_raw, re.M)
    version = m.group(1).strip() if m else "2.8.0"
    body, _ = rewrite_body(src.split("---", 2)[2].strip("\n"), skill)
    lines = [
        "---",
        f"name: {skill}",
        f"description: {desc}",
        f"version: {version}",
        "author: wjx-234, Hermes Agent",
        "license: UNLICENSED",
        "platforms: [windows]",
        "metadata:",
        "  hermes:",
        "    tags: [waa, web-acceptance, testing]",
        "---",
    ]
    return "\n".join(lines) + "\n\n" + body + "\n"


def generate(out_dir: Path) -> dict:
    out_dir = Path(out_dir)
    stats: dict = {"skills": {}, "shared": []}
    for s in SKILLS:
        src = ROOT / "skills" / s
        dst = out_dir / s
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, ignore=IGNORE)  # 自带 references/scripts/schemas/assets 等原样
        (dst / "SKILL.md").write_text(build_file(s, DESCRIPTIONS[s]), encoding="utf-8", newline="\n")
        stats["skills"][s] = True
    for d in ("scripts", "references", "agents", "config"):
        src = ROOT / d
        if src.is_dir():
            dst = out_dir / d
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst, ignore=IGNORE)
            stats["shared"].append(d)
    # 插件身份壳：plugins 层只注册 Agent Plugins 身份（manifest），不暴露整包内容
    identity_dir = out_dir / "identity"
    identity_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "plugin.json", identity_dir / "plugin.json")
    stats["shared"].append("identity")
    return stats


def verify_pack(out_dir: Path) -> list[str]:
    problems: list[str] = []
    out_dir = Path(out_dir)
    for s in SKILLS:
        md = out_dir / s / "SKILL.md"
        if not md.is_file():
            problems.append(f"缺少 {s}/SKILL.md")
            continue
        text = md.read_text(encoding="utf-8")
        m = re.search(r"^description:\s*(.+)$", text, re.M)
        if not m:
            problems.append(f"{s}: 缺 description")
        elif len(m.group(1)) > 60:
            problems.append(f"{s}: description {len(m.group(1))} 字符 > 60")
        skill_src = ROOT / "skills" / s
        for mm in REF_RE.finditer(text):
            rel = mm.group(1)
            if _exists(ROOT / rel) and not _exists(skill_src / rel):
                problems.append(f"{s}: 残留未改写包根引用 {rel}")
    for d in ("scripts", "references", "agents"):
        if not (out_dir / d).is_dir():
            problems.append(f"缺少共享层 {d}/")
    if not (out_dir / "identity" / "plugin.json").is_file():
        problems.append("缺少 identity/plugin.json（插件身份壳）")
    return problems


def main() -> None:
    global ROOT
    ap = argparse.ArgumentParser(description="生成 Hermes skills 适配包")
    ap.add_argument("--root", default=str(ROOT),
                    help="仓库根（本脚本被复制到 workspace 外执行时必须显式传入）")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    ROOT = Path(args.root)
    out = Path(args.out)
    for s in SKILLS:
        if len(DESCRIPTIONS[s]) > 60:
            print(f"description 超 60：{s} = {len(DESCRIPTIONS[s])}", file=sys.stderr)
            sys.exit(1)
    stats = generate(out)
    problems = verify_pack(out)
    if problems:
        for p in problems:
            print("INVALID: " + p, file=sys.stderr)
        sys.exit(1)
    print(f"generated: {out}")
    print(f"skills: {', '.join(SKILLS)}")
    print(f"shared: {', '.join(stats['shared'])}")
    print("verify: OK（5 SKILL + description<=60 + 残留 0 + 共享层齐全）")


if __name__ == "__main__":
    main()