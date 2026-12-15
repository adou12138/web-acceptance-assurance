#!/usr/bin/env python3
"""新维度与配套能力的不变式测试（7.40–7.45 / 档位 / 清理台账 / 定位可信度）。

锁的是什么：
1. 每个新维度在维度表里登记，且 owner 指向真实存在的 reference（防止"文档没写"）；
2. 页内脚本全文无反斜杠（MCP 传参会吃掉一层反斜杠，静默改语义）；
3. 可访问性产物必须自报覆盖边界，不得让调用方误以为"通过 WCAG AA"；
4. 执行档位引用的维度必须都在维度表里（档位写错编号会让该维度静默不跑）；
5. 清理台账必须拒收"没声明 reversible"的条目（缺省任何一种语义都是错的）；
6. 定位可信度分级与幂等。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"


def _dims():
    data = json.loads((ROOT / "schemas" / "check-dimensions.json").read_text(encoding="utf-8"))
    return {d["id"]: d for d in data["dimensions"]}


class NewDimensionContractTests(unittest.TestCase):
    def test_740_to_745_registered_with_existing_owner(self):
        dims = _dims()
        for dim_id, owner, script in (
                ("7.40", "references/performance.md", "run_performance.cjs"),
                ("7.41", "references/a11y-rules.md", "run_a11y_audit.cjs"),
                ("7.42", "references/design-contrast.md", "design_contrast.py"),
                ("7.43", "references/keyboard-a11y.md", "run_keyboard_order.cjs"),
                ("7.44", "references/performance.md", "response_timer.cjs"),
                ("7.45", "references/runtime-observability.md", "runtime_observability.js")):
            self.assertIn(dim_id, dims, "维度 {} 未登记".format(dim_id))
            self.assertEqual(dims[dim_id]["owner"], owner)
            self.assertTrue((ROOT / owner).exists(), "owner 指向的文档不存在：{}".format(owner))
            self.assertIn(script, dims[dim_id]["script"], "{} 的执行脚本应指向 {}".format(dim_id, script))

    def test_733_scope_covers_network_matrix(self):
        """7.33 的范围声明必须写明三种网络条件：只写"接口异常"会让 code 只实现 500 而不被发现。"""
        dims = _dims()
        scope = dims["7.33"]["scope"]
        for token in ("500", "断网", "弱网"):
            self.assertIn(token, scope, "7.33 scope 缺少网络条件：{}".format(token))
        ref = (ROOT / "references" / "bug-driven-checks.md").read_text(encoding="utf-8")
        self.assertIn("http-500", ref)
        self.assertIn("offline", ref)
        self.assertIn("catch", ref, "必须写明断网走的是 catch 分支，否则会被当成 500 的重复项")

    def test_network_matrix_never_passes_with_unexecuted_condition(self):
        """部分条件没跑成不能判 pass——把"没测过"记成通过是最难发现的一类假通过。"""
        src = (SCRIPTS / "node" / "run_state_scenarios.cjs").read_text(encoding="utf-8")
        self.assertIn("if (skipped.length && status === 'pass') status = 'pending';", src)
        self.assertIn("全部网络条件均未执行", src)

    def test_response_timer_is_not_inp(self):
        """首响应时延不是 INP：文档与实现都必须自己声明这一点。"""
        ref = (ROOT / "references" / "performance.md").read_text(encoding="utf-8")
        self.assertIn("这不是 INP", ref)
        note = (SCRIPTS / "node" / "response_timer.cjs").read_text(encoding="utf-8")
        self.assertIn("不是 INP 数值", note)
        self.assertIn("MutationObserver", note,
                      "必须用真实 DOM 变更事件计时；轮询 + 差值阈值会把小 toast 这类真实响应压掉")
        self.assertIn("单向", note, "必须写明偏差方向，否则读报告的人会当成精确值")

    def test_payload_kind_gate_present(self):
        """非字符串 body（FormData/Blob）不得参与载荷判定：字符串化产物是采集侧造的。"""
        src = (SCRIPTS / "runtime_observability.js").read_text(encoding="utf-8")
        self.assertIn("bodyKind", src)
        self.assertIn("[object FormData]", (ROOT / "references" / "runtime-observability.md").read_text(encoding="utf-8"))

    def test_inpage_scripts_have_no_backslash(self):
        """页内注入脚本全文不得出现反斜杠：MCP 传参吃一层会让正则/转义静默改语义。"""
        for name in ("performance_probe.js", "a11y_audit.js", "keyboard_order.js"):
            src = (SCRIPTS / name).read_text(encoding="utf-8")
            self.assertNotIn("\\", src, "{} 出现了反斜杠".format(name))

    def test_a11y_audit_declares_coverage_boundary(self):
        """内置规则是 WCAG 子集，产物必须写明"不是全量合规结论"——否则等于假合规。"""
        src = (SCRIPTS / "a11y_audit.js").read_text(encoding="utf-8")
        self.assertIn("不是全量合规结论", src)
        self.assertIn("rulesCoveredCount", src)
        ref = (ROOT / "references" / "a11y-rules.md").read_text(encoding="utf-8")
        self.assertIn("不得声称", ref)
        self.assertIn("7.19", ref, "必须写清与 7.19 的分工，否则会被当成重复维度")

    def test_performance_documents_throttling_discipline(self):
        """口径必须写进文档（这里是文档契约检查；**行为**由 performance_probe_smoke.cjs 锁）。

        刻意不做"源码里出现某某字符串"这类断言：注释里写一句就能让它恒真，
        等于没测。真正的行为断言在 Node 冒烟里真跑 install→collect 两阶段。
        """
        ref = (ROOT / "references" / "performance.md").read_text(encoding="utf-8")
        self.assertIn("只记 `warn`", ref)
        self.assertIn("CLS 没有 buffered 入口", ref, "必须写明为什么分两阶段，否则会被合并成一次采集")
        self.assertIn("lcpFinalized", ref, "必须写明 LCP 采集时刻可能未 finalize，判定偏乐观")
        src = (SCRIPTS / "performance_probe.js").read_text(encoding="utf-8")
        self.assertIn("emitVitals", src, "判定入口应集中在一处，便于口径审计")

    def test_run_profiles_only_reference_known_dimensions(self):
        """档位里写错维度编号不会报错，只会让那个维度静默不跑或被凭空排除。"""
        dims = set(_dims())
        profiles = json.loads((ROOT / "assets" / "run_profiles.json").read_text(encoding="utf-8"))
        for name, entry in profiles["profiles"].items():
            raw = entry.get("dimensions")
            if raw == "all":
                continue
            self.assertIsInstance(raw, list, "档位 {} 的 dimensions 必须是数组或 all".format(name))
            unknown = [d for d in raw if d not in dims]
            self.assertEqual(unknown, [], "档位 {} 引用了不存在的维度：{}".format(name, unknown))

    def test_smoke_profile_is_subset_of_standard(self):
        """冒烟档必须被标准档覆盖：否则"先跑冒烟再跑标准"会丢掉冒烟专属的维度。"""
        profiles = json.loads((ROOT / "assets" / "run_profiles.json").read_text(encoding="utf-8"))["profiles"]
        smoke = set(profiles["smoke"]["dimensions"])
        standard = set(profiles["standard"]["dimensions"])
        self.assertTrue(smoke.issubset(standard),
                        "冒烟档有标准档未包含的维度：{}".format(sorted(smoke - standard)))


class LocatorQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0, str(SCRIPTS))
        import locator_quality
        cls.LQ = locator_quality

    def test_grading(self):
        cases = [
            ("[data-testid=submit]", 0, "stable"),
            ("a[role=button]", 0, "stable"),
            ("input[name=phone]", 0, "stable"),
            ("#submitBtn", 0, "semi"),
            ("button.btn-primary", 0, "semi"),
            ("div", 0, "fragile"),
            (".css-1x2y3z", 0, "fragile"),
            ("#:r1:", 0, "fragile"),
            ("", 0, "none"),
        ]
        for selector, nth, expected in cases:
            self.assertEqual(self.LQ.grade(selector, nth)["quality"], expected,
                             "{} 应为 {}".format(selector or "(空)", expected))

    def test_nth_degrades_quality(self):
        """nth>0 靠序号区分同类元素：语义锚点也只能降级。"""
        self.assertEqual(self.LQ.grade("[data-testid=item]", 2)["quality"], "semi")
        self.assertEqual(self.LQ.grade("#btn", 1)["quality"], "fragile")

    def test_enrich_is_idempotent_and_respects_existing(self):
        once = self.LQ.enrich_element({"selector": "div", "nth": 0})
        twice = self.LQ.enrich_element(once)
        self.assertEqual(once, twice, "enrich_element 必须幂等")
        declared = self.LQ.enrich_element({"selector": "div", "nth": 0, "locatorQuality": "stable"})
        self.assertEqual(declared["locatorQuality"], "stable", "producer 已声明的判断不得被覆盖")

    def test_fragile_only_gets_advice(self):
        fragile = self.LQ.grade("div", 0)
        stable = self.LQ.grade("[data-testid=x]", 0)
        self.assertTrue(fragile["advice"])
        self.assertEqual(stable["advice"], "", "稳定定位不该再给建议（噪音）")


class WriteOpsLedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0, str(SCRIPTS))
        import write_ops_ledger
        cls.ledger = write_ops_ledger

    def test_requires_explicit_reversible(self):
        problems = self.ledger.validate({"action": "创建", "target": "/x", "safetyLevel": "danger"})
        self.assertTrue(any("reversible" in p for p in problems), problems)

    def test_reversible_requires_cleanup(self):
        problems = self.ledger.validate({"action": "创建", "target": "/x", "safetyLevel": "danger",
                                         "reversible": True})
        self.assertTrue(any("cleanup" in p for p in problems), problems)

    def test_cleanup_method_must_be_known(self):
        problems = self.ledger.validate({
            "action": "创建", "target": "/x", "safetyLevel": "danger", "reversible": True,
            "cleanup": {"method": "magic", "target": "somewhere"}})
        self.assertTrue(any("cleanup.method" in p for p in problems), problems)

    def test_irreversible_needs_no_cleanup(self):
        problems = self.ledger.validate({"action": "清空回收站", "target": "/recycle",
                                         "safetyLevel": "danger", "reversible": False})
        self.assertEqual(problems, [], "不可恢复项不该被要求提供 cleanup")

    def test_bad_safety_level_rejected(self):
        problems = self.ledger.validate({"action": "x", "target": "/y", "safetyLevel": "safe",
                                         "reversible": False})
        self.assertTrue(any("safetyLevel" in p for p in problems), problems)


class TextLayoutDimensionTests(unittest.TestCase):
    """7.46–7.50 的接线与判据回归。

    这两类事故都不会报错、只会静默发生：
    1. 登记成 auto 却没有任何 stage 产出产物 → pre_assemble_gate 在汇总前熔断整条管线；
    2. 设计行数取 characters 的换行符数 → Figma 自动换行不写 \\n，设计侧恒 1 行，
       任何折行的段落都被判成「页面多了一行」（把要抓的问题淹在误报里）。
    """

    def test_dims_registered_with_real_owner(self):
        dims = _dims()
        for dim_id in ("7.46", "7.47", "7.48", "7.49", "7.50"):
            self.assertIn(dim_id, dims, "维度 {} 未登记".format(dim_id))
            owner = dims[dim_id]["owner"]
            self.assertTrue((ROOT / owner).exists(), "owner 指向的文档不存在：{}".format(owner))
            self.assertIn("text_layout_audit.py", dims[dim_id]["script"])

    def test_pipeline_runs_driver_and_feeds_assemble(self):
        """dry-run 只看计划：驱动必须被排进管线，产物必须接进 assemble 入参。"""
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            page_json = workdir / "page.json"
            page_json.write_text(json.dumps({"url": "https://x/y", "texts": [], "overflow": [],
                                             "hiddenTexts": [], "spacings": [],
                                             "styleSamples": []}), encoding="utf-8")
            report = workdir / "report.json"
            report.write_text(json.dumps({"page": {"url": "https://x/y"}}), encoding="utf-8")
            r = subprocess.run([sys.executable, str(SCRIPTS / "run_parity_pipeline.py"),
                                "--dry-run", "--workdir", str(workdir),
                                "--page-json", str(page_json), "--report", str(report)],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr[-400:])
            self.assertIn("text_layout_audit.py", r.stdout, "管线没有执行文本布局审计")
            self.assertIn(str(workdir / "text_layout.json"), r.stdout,
                          "产物没接进 assemble 入参 → pre_assemble_gate 会判漏传")

    def test_missing_page_json_exempts_dims_instead_of_breaking_gate(self):
        """没有 page.json 时不得仍按 auto 排程：产物永远产不出，门禁必熔断。"""
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run([sys.executable, str(SCRIPTS / "run_parity_pipeline.py"),
                                "--dry-run", "--workdir", td],
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr[-400:])
            for dim in ("7.46", "7.49", "7.50"):
                self.assertIn("--exempt {}=".format(dim), r.stdout,
                              "{} 无输入时必须转豁免".format(dim))

    def _audit_lines(self, design_nodes, page_texts):
        sys.path.insert(0, str(SCRIPTS))
        import text_layout_audit
        design = {"flat": design_nodes}
        texts = [text_layout_audit.normalize_text(t) for t in page_texts]
        return text_layout_audit.audit_lines("https://x/y", 390, texts, design)

    def test_auto_wrapped_paragraph_is_not_a_defect(self):
        """设计稿自动折成 3 行（characters 里没有 \\n）不得被当成「设计只有 1 行」。"""
        design = [{"type": "TEXT", "visible": True, "rect": {"x": 0, "y": 0, "w": 300, "h": 60},
                   "text": {"characters": "数据洞察会实时汇总访谈结果并给出可执行建议",
                            "lineHeight": {"px": 20}}}]
        page = [{"selector": "p", "nth": 0, "text": "数据洞察会实时汇总访谈结果并给出可执行建议",
                 "len": 22, "rect": {"x": 0, "y": 0, "w": 300, "h": 60}, "lines": 3, "clientW": 300}]
        self.assertEqual(self._audit_lines(design, page), [])

    def test_real_line_break_mismatch_still_reported(self):
        design = [{"type": "TEXT", "visible": True, "rect": {"x": 0, "y": 0, "w": 300, "h": 40},
                   "text": {"characters": "标题甲", "lineHeight": {"px": 20}}}]
        page = [{"selector": "p", "nth": 0, "text": "标题甲", "len": 3,
                 "rect": {"x": 0, "y": 0, "w": 300, "h": 60}, "lines": 3, "clientW": 300}]
        findings = self._audit_lines(design, page)
        self.assertEqual(len(findings), 1, "页面 3 行 vs 设计 2 行必须报出")
        self.assertEqual(findings[0]["dimension"], "7.47")
        self.assertEqual(findings[0]["status"], "confirmed")

    def test_no_height_basis_gives_no_conclusion(self):
        """设计侧既无高度也无硬换行时，单段落不出结论（1 行 vs 折行无法区分）。"""
        design = [{"type": "TEXT", "visible": True, "rect": {"x": 0, "y": 0, "w": 300, "h": None},
                   "text": {"characters": "无高度依据", "lineHeight": {"px": 20}}}]
        page = [{"selector": "p", "nth": 0, "text": "无高度依据", "len": 6,
                 "rect": {"x": 0, "y": 0, "w": 300, "h": 20}, "lines": 1, "clientW": 300}]
        self.assertEqual(self._audit_lines(design, page), [])

    def _audit_punct(self, design_nodes, page_texts, hidden=None):
        sys.path.insert(0, str(SCRIPTS))
        import text_layout_audit
        texts = [text_layout_audit.normalize_text(t) for t in page_texts]
        design = {"flat": design_nodes} if design_nodes else None
        return text_layout_audit.audit_punctuation("https://x/y", 390, texts, hidden or [], design)

    def test_punctuation_uses_hidden_sibling_as_evidence(self):
        """同句已有被隐藏的同类标点 → 属漏隐藏，不是设计要求显示，置信度必须更高并留证。"""
        design = [{"type": "TEXT", "visible": True, "rect": {"x": 0, "y": 0, "w": 300, "h": 20},
                   "text": {"characters": "数据洞察", "lineHeight": {"px": 20}}}]
        page = [{"selector": "span.comma", "nth": 0, "text": "，", "len": 1,
                 "rect": {"x": 10, "y": 10, "w": 8, "h": 20}, "parentText": "数据洞察，"}]
        hidden = [{"selector": "span.comma", "nth": 1, "text": "，", "parentText": "数据洞察，",
                   "display": "none"}]

        with_hidden = self._audit_punct(design, page, hidden)
        self.assertEqual(len(with_hidden), 1)
        self.assertEqual(with_hidden[0]["status"], "confirmed")
        self.assertGreater(with_hidden[0]["confidence"], 0.85)
        self.assertEqual(with_hidden[0]["evidence"][0]["result"], "hidden-sibling")

        without = self._audit_punct(design, page)
        self.assertEqual(without[0]["confidence"], 0.85, "没有旁证时不得虚报置信度")
        self.assertNotIn("evidence", without[0])

    def test_background_layering_has_its_own_dimension(self):
        """背景层叠曾借 7.1 的编号产出，会让「7.1 已执行」遮住这条根本没跑。"""
        sys.path.insert(0, str(SCRIPTS))
        import text_layout_audit
        samples = [{"selector": "button.cta", "nth": 0, "text": "创建访谈",
                    "rect": {"x": 0, "y": 0, "w": 120, "h": 40},
                    "backgroundImage": "linear-gradient(a,b), linear-gradient(c,d)",
                    "backgroundColor": "rgba(0, 0, 0, 0)", "backgroundClip": "border-box"}]
        findings = text_layout_audit.audit_background("https://x/y", 390, samples)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["dimension"], "7.50")
        self.assertEqual(findings[0]["category"], "7.50|background-layers")

    def test_gradient_text_is_not_background_layering(self):
        """background-clip:text 是把渐变当文字色（渐变标题），不得算成背景层叠。"""
        sys.path.insert(0, str(SCRIPTS))
        import text_layout_audit
        samples = [{"selector": "h1.grad", "nth": 0, "text": "AI 访谈",
                    "rect": {"x": 0, "y": 0, "w": 300, "h": 40},
                    "backgroundImage": "linear-gradient(a,b), linear-gradient(c,d)",
                    "backgroundColor": "rgba(0, 0, 0, 0)", "backgroundClip": "text"}]
        self.assertEqual(text_layout_audit.audit_background("https://x/y", 390, samples), [])

    def test_long_text_pairs_via_textfull(self):
        """页面 text 被截断到 80 字符：长段落必须靠 textFull 才配得上设计文本。"""
        long_text = ("数据洞察会实时汇总访谈结果并给出可执行建议帮助团队快速定位问题"
                     "发现风险点并及时调整访谈策略提升整体效率")
        design = [{"type": "TEXT", "visible": True, "rect": {"x": 0, "y": 0, "w": 300, "h": 100},
                   "text": {"characters": long_text, "lineHeight": {"px": 20}}}]
        page = [{"selector": "p.insight", "nth": 0, "text": long_text[:80], "textFull": long_text,
                 "len": len(long_text), "rect": {"x": 0, "y": 0, "w": 300, "h": 100},
                 "lines": 5, "clientW": 300}]
        self.assertEqual(self._audit_lines(design, page), [], "5 行对 5 行不得报")
        page[0]["lines"] = 6
        findings = self._audit_lines(design, page)
        self.assertEqual(len(findings), 1, "长段落 6 行对设计 5 行必须报出")
        self.assertEqual(findings[0]["dimension"], "7.47")


if __name__ == "__main__":
    unittest.main()