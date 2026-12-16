"""文档引用完整性守卫：agents/SKILL 提到的 references 必须真实存在，且每个 reference 都有回链。"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFERENCES = ROOT / "references"
# 只匹配"裸 references/..."，显式全路径（skills/x/references/y、../references/y）不算裸引用，
# 由路径本身表达层级，避免把跨级资料链接误判为写错目录。
LINK = re.compile(r"(?<![\w/.-])references/([A-Za-z0-9_/-]+\.md)")
# 有意隔离的目录不参与回链检查（legacy-schemas/README 已声明"未实现、仅供参考"）
BACKLINK_EXCLUDED = {"legacy-schemas"}

# 判据单源化：这些参考文档的手动路径加载 scripts/ 下的正式实现，文档不得再内嵌副本
SINGLE_SOURCE_DETECTORS = {
    "skills/figma-ui-parity/references/responsive.md":
        "skills/figma-ui-parity/scripts/responsive_check.js",
}
JS_FENCE = re.compile(r"```javascript\n((?:.|\n)*?)\n```")


def markdown_corpus():
    files = [ROOT / "README.md", ROOT / "agents" / "web-acceptance-assurance.md"]
    files += list((ROOT / "references").rglob("*.md"))
    files += list((ROOT / "skills").rglob("SKILL.md"))
    # v3 G17：skill 级 references 也是可读语料，纳入回链语料与其自身索引检查
    files += [p for skill in (ROOT / "skills").iterdir() if skill.is_dir()
              for p in (skill / "references").rglob("*.md") if p.is_file()]
    files += list((ROOT / "docs").glob("*.md"))
    return [p for p in files if p.is_file()]


def read(path):
    return path.read_text(encoding="utf-8", errors="ignore")


def all_reference_files():
    """包级 + 各 skill 级 references 树下全部文档（含子目录），legacy-schemas 整目录隔离不查。"""
    files = [p for p in REFERENCES.rglob("*.md")
             if not (set(p.relative_to(REFERENCES).parts) & BACKLINK_EXCLUDED)]
    for skill in (ROOT / "skills").iterdir():
        d = skill / "references"
        if d.is_dir():
            files += [p for p in d.rglob("*.md")
                      if not (set(p.relative_to(d).parts) & BACKLINK_EXCLUDED)]
    return files


def corpus_root(path):
    """引用方所属根：skill 文档只在本 skill 内解析，其余按包根解析。

    同名文件在别处存在不算解析成功——那正是"写错层级、执行期加载不到"的典型形态。
    """
    parts = path.relative_to(ROOT).parts
    if parts and parts[0] == "skills" and len(parts) > 1:
        return ROOT / "skills" / parts[1]
    return ROOT


# 跨层引用白名单：资料性链接（如包级对照文档指引 skill 内的维度清单），
# 必须显式登记，不能靠"同目录找不到就去别处找"兜底。
CROSS_LEVEL_LINKS = {
    # 三个 skill 的 SKILL.md 用"专家包 references/..."指向包级检出维度全景图（阅读导向，不参与执行加载）
    ("skills/api-test/SKILL.md", "bug-detection-map.md"),
    ("skills/case-generator/SKILL.md", "bug-detection-map.md"),
    ("skills/figma-ui-parity/SKILL.md", "bug-detection-map.md"),
    # 生成侧方法论指向包级业务坑点库（跨层资料链接：模块坑点不属于单个 skill）
    ("skills/case-generator/references/methodology/defect_patterns.md", "business-pitfalls.md"),
    # figma 内置无障碍规则声明未覆盖项时，指向包级人工审计清单（跨层资料链接）
    ("skills/figma-ui-parity/references/a11y-rules.md", "a11y-audit.md"),
    # waa-core 完整专家入口按需引用包级协议（阶段 2：入口的跨层引用为设计意图，
    # 见《包化改造方案 V2》第三部分"按需引用"；缺失任一项时入口无法加载对应协议）
    ("skills/waa-core/SKILL.md", "phase-workflow.md"),
    ("skills/waa-core/SKILL.md", "self-check.md"),
    ("skills/waa-core/SKILL.md", "runbook-gates.md"),
    ("skills/waa-core/SKILL.md", "execution-evidence.md"),
    ("skills/waa-core/SKILL.md", "execution-management.md"),
    ("skills/waa-core/SKILL.md", "oracle-contract.md"),
    ("skills/waa-core/SKILL.md", "bug-detection-map.md"),
    ("skills/waa-core/SKILL.md", "output-templates.md"),
    ("skills/waa-core/SKILL.md", "discovery-capabilities.md"),
    ("skills/waa-core/SKILL.md", "browser-connection.md"),
    ("skills/waa-core/SKILL.md", "portability.md"),
    # case-generator 命令注释指向包级运行环境契约（阶段 3）
    ("skills/case-generator/SKILL.md", "portability.md"),
}


def resolves(path, rel):
    """按引用方所在目录解析 references/<rel>；白名单条目才允许跨层。"""
    if (corpus_root(path) / "references" / rel).is_file():
        return True
    if (path.relative_to(ROOT).as_posix(), rel) in CROSS_LEVEL_LINKS:
        return any(p.is_file() for p in ROOT.rglob(f"references/{rel}"))
    return False


class ReferenceLinkTests(unittest.TestCase):
    def test_referenced_files_exist(self):
        missing = {}
        for path in markdown_corpus():
            for line in read(path).splitlines():
                # 溯源/外部路径行（缓存目录、绝对盘符、外部开源项目出处）不属于本包引用，跳过
                if "cache/" in line or "C:/" in line or "C:\\" in line:
                    continue
                if "github.com" in line or "出处" in line or "MIT License" in line:
                    continue
                for name in LINK.findall(line):
                    if name.endswith("SKILL.md"):
                        # 指向其它 skill 文档的资料性链接（如 source-comparison.md 的知识来源清单），
                        # 不属于本包 references 树，不做存在性校验
                        continue
                    if not resolves(path, name):
                        missing.setdefault(str(path.relative_to(ROOT)), set()).add(name)
        self.assertEqual(missing, {}, f"引用了不存在的 references 文件：{missing}")

    def test_every_reference_has_a_backlink(self):
        corpus = "\n".join(read(p) for p in markdown_corpus())
        orphans = sorted(str(p.relative_to(ROOT))
                         for p in all_reference_files() if p.name not in corpus)
        self.assertEqual(orphans, [], f"以下 references 没有任何文档指向，模型执行时不会加载：{orphans}")

    def test_a11y_and_security_docs_are_routed(self):
        """人工审计与防护验证清单必须被执行期入口指向，否则模型不会加载。"""
        expects = {
            "references/a11y-audit.md": ["agents/web-acceptance-assurance.md",
                                         "references/bug-detection-map.md",
                                         "references/visual-usability.md",
                                         "references/business-pitfalls.md",
                                         "README.md"],
            "references/security-verification.md": ["agents/web-acceptance-assurance.md",
                                                    "references/bug-detection-map.md",
                                                    "references/business-pitfalls.md",
                                                    "README.md"],
        }
        for doc, carriers in expects.items():
            for rel in carriers:
                with self.subTest(doc=doc, carrier=rel):
                    self.assertIn(doc, read(ROOT / rel))

    def test_business_pitfalls_routed_from_agent_map_and_readme(self):
        """模块坑点库必须被执行期路由到，否则模型不会加载。"""
        for rel in ("agents/web-acceptance-assurance.md", "references/bug-detection-map.md", "README.md"):
            with self.subTest(doc=rel):
                self.assertIn("references/business-pitfalls.md", read(ROOT / rel))

    def test_browser_channel_doc_is_routed_from_agent_and_readme(self):
        agent = read(ROOT / "agents" / "web-acceptance-assurance.md")
        readme = read(ROOT / "README.md")
        for name in ("browser-connection.md", "design-data.md"):
            with self.subTest(doc=name):
                self.assertIn(f"references/{name}", agent, f"agents 必须在执行期指向 {name}")
                self.assertIn(f"references/{name}", readme, f"README 文件清单需登记 {name}")

    def test_design_data_doc_keeps_actionable_rules(self):
        text = read(REFERENCES / "design-data.md")
        for needle in ("dataMissing", "get_figma_data", "FIGMA_API_KEY", "还原度", "nodeId"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text, f"设计数据文档缺少关键约束：{needle}")

    def test_browser_channel_doc_keeps_actionable_rules(self):
        text = read(REFERENCES / "browser-connection.md")
        for needle in ("Chrome DevTools", "Playwright", "pageId", "uid", "ref", "BLOCKED"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text, f"浏览器通道文档缺少关键约束：{needle}")

    def test_readme_inventory_matches_disk(self):
        """README 的文件条目与计数必须与磁盘一致。

        动因：合并 v1.55/v1.56 后磁盘有 34 个脚本、23 份 references 文档，README 仍写
        「28 项」且 `gate_absent_check.py`/`delivery_ledger_binding.py`/`iteration_delta.py`/
        `observation_to_lead.py`/`self-check.md` 五项零提及——按 README 找入口的人不会知道
        门禁缺席检测和双自检清单存在，等于新增能力少一条被用到的通道。

        v1.57 复审补两处漏：
        - 只查 `scripts/` 顶层会放过子目录——`scripts/probes/` 整棵子树当时只在正文被顺带
          提到，若没提到守卫照样通过。现要求每个子目录名都出现在 README。
        - 原先给 `tests/` 固定数字（881→1138→1218，实际已到 1265）：每加一个用例都会失真，
          而收集数没有廉价校验手段。改为锁定"必须指向 `--collect-only`、且不得再固定
          「（N 项）」"，把权威口径留在文档里，而不是留一个必然漂移的数字。
        """
        readme = read(ROOT / "README.md")
        scripts = sorted(p.name for p in (ROOT / "scripts").iterdir() if p.is_file())
        missing_scripts = [name for name in scripts if name not in readme]
        self.assertEqual(missing_scripts, [], f"README scripts 清单需登记：{missing_scripts}")
        self.assertIn(f"**scripts/（{len(scripts)} 项", readme,
                      f"README scripts 标题计数需等于磁盘顶层文件数（磁盘 {len(scripts)}）")
        self.assertIn(f"包级 {len(scripts)} 个脚本", readme,
                      "「发现能力工具箱」条目的脚本数需与磁盘一致")
        self.assertIn(f"的 {len(scripts)} 个脚本不驱动浏览器", readme,
                      "「能力边界」条目的脚本数需与磁盘一致")
        subdirs = sorted(d.name for d in (ROOT / "scripts").iterdir()
                         if d.is_dir() and d.name != "__pycache__")
        for name in subdirs:
            with self.subTest(subdir=name):
                self.assertIn(f"scripts/{name}/", readme,
                              f"README 需登记 scripts/ 子目录 {name}/，否则整棵子树不可见")
        refs = sorted(p.name for p in REFERENCES.iterdir() if p.is_file())
        missing_refs = [name for name in refs if name not in readme]
        self.assertEqual(missing_refs, [], f"README references 清单需登记：{missing_refs}")
        ref_total = sum(1 for p in REFERENCES.rglob("*")
                        if p.is_file() and "__pycache__" not in p.parts)
        self.assertIn(f"**references/（{ref_total} 项）**", readme,
                      f"README references 计数需等于 references/ 下全部文件数（磁盘 {ref_total}）")
        tests_line = next((l for l in readme.splitlines() if l.startswith("**tests/**")), "")
        self.assertIn("--collect-only", tests_line,
                      "tests 条目须给出可核对的收集命令，否则任何数字都无从校验")
        self.assertNotRegex(tests_line, r"（\d+ 项）",
                            "tests 条目不得固定用例数：每加一个用例即失真，改为指向 --collect-only")


class EmbeddedScriptCopyTests(unittest.TestCase):
    """参考文档不得内嵌「第二执行通道」：判据只允许在 scripts/ 存在一份。

    历史：responsive.md 曾内嵌完整检测器副本（可粘贴 browser_evaluate），与
    scripts/ 下的实现构成两条执行通道。副本一旦漂移，同一维度按不同判据出
    结论而报告上看不出差别——脚本单测全绿，因为测的是另一份代码。现已单源
    化：手动路径改为加载正式脚本，文档退化为操作指引；本守卫防止内嵌副本
    回潮。手动/自动两入口的产出一致性靠同一份脚本文件保证，不靠文本比对。
    """

    def _js_blocks(self, path):
        return [b for b in JS_FENCE.findall(read(path)) if "issues.push" in b]

    def test_single_source_script_exists(self):
        for doc_rel, script_rel in SINGLE_SOURCE_DETECTORS.items():
            with self.subTest(doc=doc_rel, script=script_rel):
                self.assertTrue((ROOT / script_rel).is_file(),
                                f"{doc_rel} 指向的正式检测器 {script_rel} 不存在："
                                "手动路径将没有可加载的实现")
                text = read(ROOT / doc_rel)
                self.assertIn(script_rel.split("/")[-1], text,
                              f"{doc_rel} 未引用正式检测器 {script_rel}：单源指引缺失")

    def test_no_embedded_detector_copies(self):
        for doc_rel, script_rel in SINGLE_SOURCE_DETECTORS.items():
            with self.subTest(doc=doc_rel, script=script_rel):
                blocks = self._js_blocks(ROOT / doc_rel)
                self.assertEqual(blocks, [],
                                 f"{doc_rel} 不得内嵌可运行的检测器副本（含 issues.push 的"
                                 f" javascript 块）：判据只允许存在 {script_rel} 一处，"
                                 "手动路径改为加载正式脚本")

    def test_criterion_table_matches_script_types(self):
        """文档判据表登记的类型集合必须与脚本产出的类型集合一致。

        单源化后文档不再内嵌代码，判据表是手动通道使用者理解产出的唯一依据：
        脚本加了新类型而表没跟上，使用者会把新信号当未知字段；表登记了脚本
        已删的类型，则指引指向不存在的行为。
        """
        import re
        for doc_rel, script_rel in SINGLE_SOURCE_DETECTORS.items():
            with self.subTest(doc=doc_rel, script=script_rel):
                script = read(ROOT / script_rel)
                js_types = set(re.findall(r"type:\s*'([a-z_]+)'", script))
                table_types = set(re.findall(
                    r"^\| `([a-z_]+)` \| (?:high|medium|low)",
                    read(ROOT / doc_rel), re.M))
                self.assertTrue(js_types, f"{script_rel} 未解析到任何 issue 类型")
                self.assertEqual(table_types, js_types,
                                 f"{doc_rel} 判据表与 {script_rel} 类型集合同源失败："
                                 f"表独有 {sorted(table_types - js_types)}，"
                                 f"脚本独有 {sorted(js_types - table_types)}")


if __name__ == "__main__":
    unittest.main()
