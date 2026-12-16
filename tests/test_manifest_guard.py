"""阶段 1 守卫：标准清单与双清单一致性（V1/V2，P3 确定性单源生成）。

- 根 manifest（权威源）通过最小结构校验，$schema 与官方 canonical 逐字符一致；
- generate_manifests 重生成结果与仓库内 .codebuddy-plugin/plugin.json 逐字节一致
  （守卫入 CI，替代人工周检）；
- extensions["com.liheng.workbuddy"] 内 skills 必须为 './' 目录路径数组且恰为四个单项
  skill（4-skill 双耦合断言保持：waa-core 走 SKILL.md 入口，不入 WorkBuddy 老清单）；
- 两份清单 version 同步。
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "build"))

import validate_manifest  # noqa: E402
from generate_manifests import (  # noqa: E402
    LEGACY_MANIFEST,
    ROOT_MANIFEST,
    WORKBUDDY_EXT,
    build_legacy_manifest,
    load_root_manifest,
    render,
)

SINGLE_SKILLS = {"requirement-review", "case-generator", "api-test", "figma-ui-parity"}
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


class ManifestGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = load_root_manifest()
        cls.legacy_text = LEGACY_MANIFEST.read_text(encoding="utf-8")
        cls.legacy = json.loads(cls.legacy_text)

    def test_root_manifest_passes_minimal_validation(self):
        problems = validate_manifest.validate(ROOT_MANIFEST)
        self.assertEqual(problems, [], "根 manifest 未通过最小结构校验")

    def test_schema_canonical_exact(self):
        canonical = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
        self.assertEqual(self.root["$schema"], canonical, "$schema 必须逐字符等于官方 canonical")

    def test_regeneration_byte_identical_with_legacy(self):
        regenerated = render(build_legacy_manifest(self.root))
        self.assertEqual(
            self.legacy_text, regenerated,
            "老清单与权威源重生成结果不一致——禁止手工编辑老清单，请改权威源后重新生成",
        )

    def test_extensions_skills_shape_and_membership(self):
        skills = self.root["extensions"][WORKBUDDY_EXT]["skills"]
        self.assertIsInstance(skills, list)
        self.assertTrue(skills)
        for p in skills:
            self.assertIsInstance(p, str)
            self.assertTrue(p.startswith("./"), f"skills 项必须是 './' 目录路径：{p}")
        self.assertEqual(
            {Path(p).name for p in skills}, SINGLE_SKILLS,
            "WorkBuddy 老清单 skills 恰为四个单项 skill（waa-core 走 SKILL.md 入口）",
        )

    def test_legacy_skills_exactly_four_single(self):
        listed = {Path(p).name for p in self.legacy["skills"]}
        self.assertEqual(listed, SINGLE_SKILLS)

    def test_versions_synced_semver(self):
        self.assertIn("version", self.root)
        self.assertEqual(self.root["version"], self.legacy["version"], "两份清单 version 必须同步")
        self.assertRegex(self.root["version"], SEMVER_RE)

    def test_top_level_fields_within_closed_set(self):
        self.assertTrue(validate_manifest.PORTABLE_FIELDS.issuperset(self.root),
                        f"顶层字段超出封闭集合：{sorted(set(self.root) - validate_manifest.PORTABLE_FIELDS)}")


if __name__ == "__main__":
    unittest.main()