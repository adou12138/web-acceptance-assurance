"""阶段 2 守卫：waa-core 完整专家入口契约（V14 防降级路由的静态下限）。

- waa-core SKILL.md 八项启动契约锚点齐全；
- 四个单项 skill 的 description 均含 waa-core 边界声明（防单项抢综合、防综合被单项吞）；
- route-prompts-core.json 结构合法且覆盖总入口/歧义/综合/协同四类；
- route-prompts.json 历史 10 条基线未被动，expected_skill 枚举未扩值；
- agents 主文件"四个 skill"声明与老清单一致性保持。
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WAA_CORE = ROOT / "skills" / "waa-core" / "SKILL.md"
SINGLE_SKILLS = ("requirement-review", "case-generator", "api-test", "figma-ui-parity")
BASELINE_ENUM = {"main", "requirement-review", "case-generator", "api-test", "figma-ui-parity", "pipeline"}
CORE_ROUTING_ENUM = {"waa-core"} | set(SINGLE_SKILLS)


class WaaCoreContractTests(unittest.TestCase):
    def setUp(self):
        self.text = WAA_CORE.read_text(encoding="utf-8")

    def test_waa_core_skill_exists_with_contract(self):
        self.assertTrue(WAA_CORE.is_file(), "waa-core 入口 SKILL.md 不存在")
        front = self.text.split("---", 2)
        self.assertGreaterEqual(len(front), 3, "SKILL.md 缺 frontmatter")
        self.assertIn("name: waa-core", front[1])
        for i in range(1, 9):
            self.assertIn(f"契约 {i}", self.text, f"SKILL.md 缺八项启动契约锚点：契约 {i}")

    def test_single_skills_boundary_declarations(self):
        for name in SINGLE_SKILLS:
            md = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            m = re.search(r"^description:\s*(.+?)(?=\n\w|\n---)", md, re.S | re.M)
            self.assertIsNotNone(m, f"{name} frontmatter 无 description")
            self.assertIn("waa-core 入口", m.group(1), f"{name} description 缺 waa-core 边界声明")

    def test_route_prompts_core_structure(self):
        data = json.loads((ROOT / "references" / "route-prompts-core.json").read_text(encoding="utf-8-sig"))
        prompts = data["prompts"]
        self.assertGreaterEqual(len(prompts), 8, "route-prompts-core 至少 8 条样本")
        categories = {p["category"] for p in prompts}
        self.assertEqual(
            categories, {"ambiguous", "comprehensive", "single", "collaboration"},
            f"样本必须覆盖歧义/综合/单项/协同四类，实际 {categories}",
        )
        for p in prompts:
            self.assertIn(p["expected_routing"], CORE_ROUTING_ENUM,
                          f"expected_routing 越界：{p['expected_routing']}")
            self.assertTrue(p.get("note"), f"样本 {p.get('prompt', '')!r} 缺 note（回归依据必须留痕）")
        self.assertIn("不并入 route-prompts.json", data["_comment"],
                      "_comment 必须声明不入四 skill 枚举的约束")

    def test_route_prompts_baseline_untouched(self):
        data = json.loads((ROOT / "references" / "route-prompts.json").read_text(encoding="utf-8-sig"))
        prompts = data["prompts"]
        self.assertEqual(len(prompts), 10, "历史 10 条路由基线不得增删")
        for p in prompts:
            self.assertIn(p["expected_skill"], BASELINE_ENUM,
                          f"expected_skill 枚举未按方案扩值，出现越界值：{p['expected_skill']}")

    def test_agent_statement_consistency(self):
        plugin = json.loads((ROOT / ".codebuddy-plugin" / "plugin.json").read_text(encoding="utf-8"))
        listed = {Path(p).name for p in plugin["skills"]}
        self.assertEqual(listed, set(SINGLE_SKILLS))
        agent = (ROOT / "agents" / "web-acceptance-assurance.md").read_text(encoding="utf-8")
        self.assertIn("自带四个可独立调用的能力 skill", agent)


if __name__ == "__main__":
    unittest.main()