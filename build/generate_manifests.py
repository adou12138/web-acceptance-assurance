"""确定性双清单生成器（P3：单权威源 + 守卫比对）。

权威源：仓库根 ``plugin.json``（Agent Plugins 标准 manifest）。
派生物：``.codebuddy-plugin/plugin.json``（WorkBuddy 兼容清单）。

映射规则（按老清单现状定死，不得照抄其他形态）：
- ``name`` / ``version`` / ``description`` 取根 manifest 顶层同名字段；
- 其余全部专有键取自 ``extensions["com.liheng.workbuddy"]`` 原样展开；
- ``skills`` 必须是 ``./`` 开头的目录路径数组、``plugin`` 必须是字符串
  （权威源里就按老清单形态存储，生成器做形态断言，防止误写名称数组/对象）；
- 输出键序固定为老清单现行键序，保证生成结果与仓库文件逐字节可比。

用法：
    python build/generate_manifests.py            # 生成并覆写老清单
    python build/generate_manifests.py --check    # 只比对，不一致 rc=1（守卫测试与 CI 用）

纯标准库，无第三方依赖。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROOT_MANIFEST = ROOT / "plugin.json"
LEGACY_MANIFEST = ROOT / ".codebuddy-plugin" / "plugin.json"

WORKBUDDY_EXT = "com.liheng.workbuddy"

# 老清单现行键序（v2.7.2 实测）。新增专有键按字母序追加在末尾。
LEGACY_KEY_ORDER = [
    "name",
    "version",
    "description",
    "expertType",
    "agentName",
    "agents",
    "skills",
    "displayName",
    "profession",
    "displayDescription",
    "categoryId",
    "defaultInitPrompt",
    "plugin",
    "tags",
    "quickPrompts",
]


def _fail(msg: str) -> None:
    print(f"generate_manifests: {msg}", file=sys.stderr)
    sys.exit(1)


def load_root_manifest() -> dict:
    if not ROOT_MANIFEST.is_file():
        _fail(f"权威源不存在：{ROOT_MANIFEST}")
    return json.loads(ROOT_MANIFEST.read_text(encoding="utf-8"))


def build_legacy_manifest(root: dict) -> dict:
    wb = root.get("extensions", {}).get(WORKBUDDY_EXT)
    if not isinstance(wb, dict):
        _fail(f"根 manifest 缺少 extensions.{WORKBUDDY_EXT} 对象块")

    for field in ("name", "version", "description"):
        if field not in root:
            _fail(f"根 manifest 顶层缺少必选字段 {field}")

    skills = wb.get("skills")
    if not isinstance(skills, list) or not skills or not all(
        isinstance(p, str) and p.startswith("./") for p in skills
    ):
        _fail("extensions 块内 skills 必须为 './' 开头的目录路径数组（老清单现状形态）")
    if not isinstance(wb.get("plugin"), str):
        _fail("extensions 块内 plugin 必须为字符串（老清单现状形态）")

    merged = {
        "name": root["name"],
        "version": root["version"],
        "description": root["description"],
    }
    merged.update(wb)

    unknown = sorted(set(wb) - set(LEGACY_KEY_ORDER))
    if unknown:
        _fail(f"extensions 块内存在键序表未登记的专有键，请先登记 LEGACY_KEY_ORDER：{unknown}")

    return {key: merged[key] for key in LEGACY_KEY_ORDER}


def render(manifest: dict) -> str:
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    root = load_root_manifest()
    legacy = build_legacy_manifest(root)
    text = render(legacy)

    if "--check" in sys.argv[1:]:
        if not LEGACY_MANIFEST.is_file():
            _fail(f"老清单不存在：{LEGACY_MANIFEST}")
        actual = LEGACY_MANIFEST.read_text(encoding="utf-8")
        if actual != text:
            print("generate_manifests: 老清单与权威源重生成结果不一致（--check）", file=sys.stderr)
            sys.exit(1)
        print("check ok: .codebuddy-plugin/plugin.json 与权威源重生成结果逐字节一致")
        return

    LEGACY_MANIFEST.write_text(text, encoding="utf-8", newline="\n")
    print(f"written: {LEGACY_MANIFEST} (version {root['version']})")


if __name__ == "__main__":
    main()