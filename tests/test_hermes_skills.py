"""Hermes skills 适配包生成器守卫（build/hermes_skills.py 的机械下限）。

- 五 skill 生成且 description ≤60（Hermes 硬线）；
- 四单项 description 含 waa-core 指引（防降级路由）；
- 包根引用残留 = 0（verify_pack）；
- 共享层（scripts/references/agents）齐全；
- 生成只读源：重复生成前后源 SKILL.md hash 不变。
"""

import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "build"))

import hermes_skills as hs  # noqa: E402


class HermesSkillsPackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="waa-hermes-test-")
        cls.out = Path(cls._tmp.name) / "pack"
        hs.generate(cls.out)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_five_skills_with_skill_md(self):
        for s in hs.SKILLS:
            self.assertTrue((self.out / s / "SKILL.md").is_file(), s)

    def test_descriptions_within_60_and_routing_hints(self):
        for s in hs.SKILLS:
            text = (self.out / s / "SKILL.md").read_text(encoding="utf-8")
            m = re.search(r"^description:\s*(.+)$", text, re.M)
            self.assertIsNotNone(m, f"{s} 缺 description")
            self.assertLessEqual(len(m.group(1)), 60, f"{s} description 超 60 硬线")
            if s != "waa-core":
                self.assertIn("waa-core", m.group(1), f"{s} description 应含 waa-core 路由指引")

    def test_no_unrewritten_root_refs(self):
        self.assertEqual(hs.verify_pack(self.out), [])

    def test_shared_layers_present(self):
        for d in ("scripts", "references", "agents"):
            self.assertTrue((self.out / d).is_dir(), d)
        self.assertTrue((self.out / "scripts" / "case_data.py").is_file())
        self.assertTrue((self.out / "references" / "portability.md").is_file())
        self.assertTrue((self.out / "agents" / "web-acceptance-assurance.md").is_file())
        # 插件身份壳：仅 manifest，不暴露整包内容（防 hermes-home 内容重复）
        ident = self.out / "identity" / "plugin.json"
        self.assertTrue(ident.is_file())
        import json
        self.assertEqual(
            hashlib.sha256(ident.read_bytes()).hexdigest(),
            hashlib.sha256((ROOT / "plugin.json").read_bytes()).hexdigest(),
            "identity/plugin.json 必须与仓库根 manifest 逐字节一致",
        )
        self.assertEqual(list((self.out / "identity").iterdir()), [ident.parent / "plugin.json"],
                         "identity 壳内不得有 plugin.json 以外的内容")

    def test_generation_is_readonly_on_sources(self):
        for s in hs.SKILLS:
            src = ROOT / "skills" / s / "SKILL.md"
            before = hashlib.sha256(src.read_bytes()).hexdigest()
            hs.generate(self.out)  # 重复生成
            after = hashlib.sha256(src.read_bytes()).hexdigest()
            self.assertEqual(before, after, f"{s} 源 SKILL.md 被生成器改动")


if __name__ == "__main__":
    unittest.main()