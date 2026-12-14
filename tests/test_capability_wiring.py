"""发现能力接线守卫：脚本进了 README 文件清单，但执行期 agents/references 不路由＝能力空转。

历史（2026-12-14 全项目审核）：gap_audit/mutation_relations/pair_execution/
independence_register/resource_leak/exploration_expand/variant_leads 七脚本有 README 登记
+单测，却在 agents/references 运行时指令面零命中、门禁零消费——专家按手册跑时根本不知道
它们存在。本守卫断言这 7 项能力在"单一索引 + 各自专业落点"被执行期指向，防再次脱节。
（test_reference_links 只覆盖 reference 文件路由，不覆盖脚本路由。）
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 能力脚本 → 必须出现在这些执行期文档（首项为单一索引，其余为专业落点/等价物处）
WIRING = {
    "gap_audit": ["references/discovery-capabilities.md", "references/bug-detection-map.md"],
    "mutation_relations": ["references/discovery-capabilities.md", "references/bug-detection-map.md"],
    "pair_execution": ["references/discovery-capabilities.md", "references/bug-detection-map.md"],
    "independence_register": ["references/discovery-capabilities.md", "references/oracle-contract.md"],
    "resource_leak": ["references/discovery-capabilities.md", "references/browser-connection.md"],
    "exploration_expand": ["references/discovery-capabilities.md", "references/exploration-runtime.md"],
    "variant_leads": ["references/discovery-capabilities.md", "references/exploration-runtime.md"],
}


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="ignore")


class CapabilityWiringTests(unittest.TestCase):
    def test_scripts_exist(self):
        for name in WIRING:
            with self.subTest(script=name):
                self.assertTrue((ROOT / "scripts" / f"{name}.py").is_file(),
                                f"索引登记的能力脚本 scripts/{name}.py 不存在")

    def test_index_lists_all_capabilities(self):
        index = read("references/discovery-capabilities.md")
        for name in WIRING:
            with self.subTest(script=name):
                self.assertIn(f"{name}.py", index, f"{name} 未在单一索引登记")

    def test_each_capability_routed_to_specialty_doc(self):
        for name, docs in WIRING.items():
            for rel in docs:
                with self.subTest(script=name, doc=rel):
                    self.assertIn(name, read(rel), f"{name} 未在 {rel} 执行期指向（能力空转）")

    def test_index_is_routed_from_agent(self):
        agent = read("agents/web-acceptance-assurance.md")
        self.assertIn("references/discovery-capabilities.md", agent,
                      "agents 读取契约未指向 discovery-capabilities.md")


if __name__ == "__main__":
    unittest.main()