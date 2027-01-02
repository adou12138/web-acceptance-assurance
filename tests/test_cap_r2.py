# -*- coding: utf-8 -*-
"""LH-CAPABILITY-01 R2：仅推断/缺规则或业务必要性支撑的确认缺陷拦截（离线、本地合成）。

覆盖：
1. 刷新后入口消失但仍可直接访问且需求未规定保留 → 明确仅推断的确认缺陷被裁决/交付入口
   拦截并转待确认（保留事实观察与证据），不得按确认缺陷计数；
2. 明确要求刷新/重登后保留入口 → 明确规则支撑，可判确认缺陷并正常交付；
3. 明确需求约定的对比度不达标 → 仍可判确认缺陷/不通过；纯建议不升缺陷；
4. 支撑声明不完整（缺规则来源/未明确适用/歧义/缺业务必要性证据）要求补依据；
5. 旧记录未声明 defect_support 保持兼容（门禁/分账/交付原行为）。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for _p in (str(SCRIPTS), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import adjudication_semantics as sem  # noqa: E402
import delivery_bundle as db  # noqa: E402
import phase_gate as pg  # noqa: E402
import render_report_html as rr  # noqa: E402
from test_usability_delivery import minimal_inputs  # noqa: E402

EVIDENCE = "02-execute/ev-page.txt"
PHASE_GATE = SCRIPTS / "phase_gate.py"
DELIVERY_BUNDLE = SCRIPTS / "delivery_bundle.py"
RENDERER = SCRIPTS / "render_report_html.py"


def _defect(**extra):
    base = {
        "id": "F-R2", "classification": "product_defect", "evidence_grade": "E1",
        "page_observed": True, "basis": ["observed_ui", "observed_dom"],
        "source": "observed", "status": "open",
        "title": "刷新后详情页丢失已生成账单入口",
        "symptom": "生成账单后刷新或重新登录，详情页不再展示查看账单入口，仅余生成按钮",
        "reproduction_steps": ["生成电子账单并确认成功链接", "刷新详情页观察账单区域"],
        "expected": "刷新及重新登录后详情页仍展示查看入口",
        "actual": "刷新后入口消失（回归生成按钮），但直达已生成账单 URL 仍返回 200 且可读",
        "observation": "刷新后入口消失，直达历史账单 URL 仍返回 200 且内容可读",
        "impact": "刷新后可能找不到入口而重复生成",
        "evidence_refs": [EVIDENCE], "screenshots": ["02-execute/evidence/shots/entry.png"],
    }
    base.update(extra)
    return base


def _inference_defect(**extra):
    """明确仅推断：需求未规定刷新后保留入口，直达 URL 仍可用。"""
    base = _defect(defect_support={
        "kind": "inference",
        "note": "公开需求只写明生成完成后提供查看链接，未规定刷新/重登后入口必须保留；"
                "直达已生成账单 URL 仍返回 200 可读，保留入口属测试者推断",
    })
    base.update(extra)
    return base


def _explicit_rule_defect(**extra):
    base = _defect(defect_support={
        "kind": "explicit_rule",
        "rule_text": "电子账单生成成功后，刷新页面或重新登录仍应在订单详情页展示查看账单入口",
        "rule_source": "公开需求 §4.5",
        "applicable": True,
    })
    base.update(extra)
    return base


def _contrast_defect(**extra):
    base = _defect(
        id="F-CON", title="关键费用说明文字对比度 1.71:1 低于需求约定 4.5:1",
        location="/book 的 p.fee-hint",
        symptom="费用说明文字对比度仅 1.71:1，低于明确约定的 4.5:1",
        expected="文本与背景对比度应满足 WCAG 2.2 AA：普通文本不低于 4.5:1",
        actual="12px 普通文本前景 rgb(184,196,190)、背景 rgb(247,250,248)，实测 1.71:1",
        observation="真实浏览器计算样式与对比度为 1.71:1",
        defect_support={
            "kind": "explicit_rule",
            "rule_text": "文本与其背景的颜色对比度应满足 WCAG 2.2 AA：普通文本不低于 4.5:1",
            "rule_source": "公开需求 §6",
            "applicable": True,
        },
    )
    base.update(extra)
    return base


def _suggestion(**extra):
    base = {
        "id": "S-R2", "classification": "not_a_defect", "disposition": "experience_suggestion",
        "title": "费用说明文字偏浅，建议提高对比度", "location": "/book 的 p.fee-hint",
        "observation": "费用说明文字较浅（页面实测）", "basis": ["observed_ui"],
        "page_observed": True, "source": "observed",
        "impact": "阅读时需更仔细辨认", "suggestion": "加深文字颜色",
        "priority": "P3", "verification_method": "复测计算样式与对比度",
        "evidence_refs": [EVIDENCE],
    }
    base.update(extra)
    return base


def _run(cmd):
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _write_findings(root, findings):
    path = Path(root) / "03-adjudicate" / "findings.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in findings),
                    encoding="utf-8")
    return path


class ConfirmSupportSemanticsTests(unittest.TestCase):
    def test_refresh_entry_two_contrasts(self):
        # 对照一：刷新后入口消失、仍可直达且需求未规定保留 → 仅推断，拦截并转待确认
        inferred = _inference_defect()
        before = json.loads(json.dumps(inferred, ensure_ascii=False))
        violations = pg.check_adjudications([inferred])
        blocking = [v for v in violations if not v.get("notice")]
        self.assertEqual([v["code"] for v in blocking], ["defect_support_inference_only"])
        self.assertTrue(blocking[0].get("pending_confirmation"))
        preserved = blocking[0]["preserved_facts"]
        self.assertIn("直达已生成账单 URL 仍返回 200", preserved["actual"])
        self.assertIn("刷新后入口消失", preserved["observation"])
        self.assertEqual(preserved["evidence_refs"], [EVIDENCE])
        self.assertEqual(inferred, before, "拦截不得改写/丢弃原事实证据")

        self.assertEqual(sem.defect_support(inferred)["status"], "inference_only")
        self.assertFalse(sem.is_confirmed_defect(inferred))
        self.assertEqual(sem.disposition(inferred), "unconfirmed_defect")
        reason = sem.support_reason(inferred)
        for token in ("仅为推断", "待确认", "保留事实观察与证据"):
            self.assertIn(token, reason)
        html = rr.render_adjudication_section([inferred])
        self.assertIn("确认缺陷 0 条", html)
        self.assertIn("确认依据不足（待确认）", html)
        self.assertIn("待确认原因", html)
        self.assertIn("直达已生成账单 URL 仍返回 200", html)
        self.assertIn(EVIDENCE, html)
        self.assertNotIn("确认缺陷 1 条", html)

        # 顶层 inference_only=true 同样被拦截（短提示路径兼容）
        flagged = _defect(inference_only=True)
        codes = [v["code"] for v in pg.check_adjudications([flagged])
                 if not v.get("notice")]
        self.assertIn("defect_support_inference_only", codes)
        self.assertEqual(sem.disposition(flagged), "unconfirmed_defect")

        # 对照二：需求明确要求刷新/重登后保留入口 → 明确规则支撑，可确认缺陷
        explicit = _explicit_rule_defect()
        self.assertEqual(pg.check_adjudications([explicit]), [])
        self.assertEqual(sem.defect_support(explicit)["status"], "supported")
        self.assertTrue(sem.is_confirmed_defect(explicit))
        self.assertEqual(sem.disposition(explicit), "confirmed_defect")
        self.assertEqual(sem.support_reason(explicit), "")

    def test_incomplete_support_requires_basis_and_business_necessity_supported(self):
        missing_source = _defect(defect_support={
            "kind": "explicit_rule", "rule_text": "刷新后应保留入口", "applicable": True})
        codes = [v["code"] for v in pg.check_adjudications([missing_source])]
        self.assertIn("defect_support_incomplete", codes)
        v = [x for x in pg.check_adjudications([missing_source])
             if x["code"] == "defect_support_incomplete"][0]
        self.assertIn("rule_source_missing", v["gaps"])
        self.assertEqual(sem.disposition(missing_source), "unconfirmed_defect")
        self.assertIn("缺规则来源", sem.support_reason(missing_source))

        not_applicable = _defect(defect_support={
            "kind": "explicit_rule", "rule_text": "x", "rule_source": "y",
            "applicable": False})
        v_na = [v for v in pg.check_adjudications([not_applicable])
                if v["code"] == "defect_support_incomplete"][0]
        self.assertIn("rule_not_explicitly_applicable", v_na["gaps"])
        ambiguous = _defect(defect_support={
            "kind": "explicit_rule", "rule_text": "x", "rule_source": "y",
            "ambiguous": True})
        self.assertIn("defect_support_incomplete",
                      [v["code"] for v in pg.check_adjudications([ambiguous])])

        empty = _defect(defect_support={})
        self.assertEqual(sem.defect_support(empty)["status"], "incomplete")
        self.assertIn("defect_support_incomplete",
                      [v["code"] for v in pg.check_adjudications([empty])])

        # 业务必要性：说明+证据可成立；缺证据要求补依据
        necessity_ok = _defect(id="F-NEC", defect_support={
            "kind": "business_necessity",
            "necessity": "真实退款金额漏退押金将直接造成资金损失，不能按提示已完成放行",
            "evidence_refs": [EVIDENCE]})
        self.assertEqual(pg.check_adjudications([necessity_ok]), [])
        self.assertEqual(sem.disposition(necessity_ok), "confirmed_defect")
        necessity_bare = _defect(id="F-NEC2", evidence_refs=[],
                                 defect_support={
                                     "kind": "business_necessity",
                                     "necessity": "会影响体验"})
        codes2 = [v["code"] for v in pg.check_adjudications([necessity_bare])]
        self.assertIn("defect_support_incomplete", codes2)

        # 顶层结构化字段（无需嵌套块）同样识别
        top_rule = _defect(id="F-TOP", support_kind="explicit_rule",
                           rule_text="刷新后仍应展示入口", rule_source="需求 §4.5",
                           rule_applicable=True)
        self.assertEqual(pg.check_adjudications([top_rule]), [])

    def test_explicit_contrast_still_confirmed_and_pure_suggestion_not_upgraded(self):
        contrast = _contrast_defect()
        self.assertEqual(pg.check_adjudications([contrast]), [])
        self.assertTrue(sem.is_confirmed_defect(contrast))
        self.assertEqual(sem.disposition(contrast), "confirmed_defect")
        verdict = rr._business_verdict([contrast])
        self.assertEqual(verdict["state"], "fail")
        self.assertEqual(verdict["defect_count"], 1)

        suggestion = _suggestion()
        self.assertEqual(pg.check_adjudications([suggestion]), [])
        self.assertEqual(sem.disposition(suggestion), "experience_suggestion")
        summary = sem.summarize_findings([suggestion])
        self.assertEqual(summary["counts"]["confirmed_defects"], 0)
        self.assertEqual(summary["counts"]["experience_suggestions"], 1)
        # 即使建议条目带 inference_only 标记，也不会被升级成缺陷或被判违规
        flagged_suggestion = _suggestion(inference_only=True)
        self.assertEqual(pg.check_adjudications([flagged_suggestion]), [])
        self.assertEqual(sem.disposition(flagged_suggestion), "experience_suggestion")

    def test_old_records_compatible_and_existing_rule_readback_kept(self):
        # 旧记录未声明 defect_support：门禁、分账与支撑判断保持原行为
        legacy = _defect()
        self.assertEqual(pg.check_adjudications([legacy]), [])
        self.assertEqual(sem.defect_support(legacy)["status"], "absent")
        self.assertTrue(sem.is_confirmed_defect(legacy))
        self.assertEqual(sem.disposition(legacy), "confirmed_defect")
        self.assertEqual(sem.support_reason(legacy), "")

        # 既有规则-读回未证实仍按原门禁拦截，不受新逻辑影响
        pending_rb = _defect(id="F-RB", rule_readback={
            "rule": {"applicable": True, "text": "规则", "source": "需求", "expected": "A"},
            "readback": {"source": "独立接口", "independent": True, "value": "B",
                         "scope": {}, "evidence": [EVIDENCE]},
        })
        codes = [v["code"] for v in pg.check_adjudications([pending_rb])]
        self.assertIn("rule_readback_not_confirmed", codes)


class RealEntryDeliveryTests(unittest.TestCase):
    def test_check_adjudication_cli_and_delivery_bundle_reject_inference_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = minimal_inputs(Path(d) / "r2-infer", layout="phase")
            fpath = _write_findings(root, [_inference_defect()])
            old_report = root / "final" / "验收报告.html"
            old_report.parent.mkdir(parents=True, exist_ok=True)
            old_report.write_bytes("旧版正式报告占位".encode("utf-8"))
            old_bytes = old_report.read_bytes()

            cli = _run([sys.executable, str(PHASE_GATE), "check-adjudication", str(fpath)])
            self.assertEqual(cli.returncode, 1, cli.stdout + cli.stderr)
            payload = json.loads(cli.stdout)
            self.assertFalse(payload["ok"])
            codes = [v["code"] for v in payload["violations"] if not v.get("notice")]
            self.assertIn("defect_support_inference_only", codes)
            v = [x for x in payload["violations"] if x["code"] == "defect_support_inference_only"][0]
            self.assertIn("直达已生成账单 URL 仍返回 200", v["preserved_facts"]["actual"])
            self.assertTrue(v["pending_confirmation"])

            build = _run([sys.executable, str(DELIVERY_BUNDLE), "--workspace", str(root),
                          "--explore-report"])
            self.assertNotEqual(build.returncode, 0, build.stdout + build.stderr)
            out = json.loads(build.stdout)
            self.assertEqual(out["html_report"]["state"], "rejected", out["html_report"])
            self.assertIn("defect_support_inference_only", out["html_report"]["reason"])
            self.assertEqual(old_report.read_bytes(), old_bytes, "拒签时旧报告原件保持不变")
            manifest = json.loads((root / "final" / "delivery-manifest.json").read_text(
                encoding="utf-8"))
            blocking = manifest["html_report"]["report_inputs"]["adjudication_selection"].get(
                "blocking_violations", [])
            self.assertIn("defect_support_inference_only", [x.get("code") for x in blocking])

    def _build_ok(self, root):
        check = _run([sys.executable, str(PHASE_GATE), "check-adjudication",
                      str(Path(root) / "03-adjudicate" / "findings.jsonl")])
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        build = _run([sys.executable, str(DELIVERY_BUNDLE), "--workspace", str(root),
                      "--explore-report"])
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
        return json.loads((Path(root) / "final" / "delivery-manifest.json").read_text(
            encoding="utf-8"))

    def test_delivery_accepts_explicit_preserve_rule_contrast_and_suggestion(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            # 明确要求保留入口 → 确认缺陷正常交付
            root = minimal_inputs(base / "r2-rule", layout="phase")
            _write_findings(root, [_explicit_rule_defect()])
            manifest = self._build_ok(root)
            html_info = manifest["html_report"]
            self.assertEqual(html_info["state"], "ok", html_info)
            self.assertEqual(manifest["adjudication_summary"]["counts"]["confirmed_defects"], 1)
            formal = Path(html_info["path"]).read_text(encoding="utf-8")
            standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")
            for html in (formal, standalone):
                self.assertIn("F-R2", html)
            self.assertIn("刷新及重新登录后详情页仍展示查看入口", formal)
            self.assertIn("直达已生成账单 URL 仍返回 200", formal)
            self.assertIn("确认缺陷 1 条", formal)
            self.assertIn("确认产品缺陷 1 条", standalone)

            # 明确需求约定的对比度不达标 → 仍可判缺陷/不通过
            root2 = minimal_inputs(base / "r2-contrast", layout="phase")
            _write_findings(root2, [_contrast_defect()])
            manifest2 = self._build_ok(root2)
            self.assertEqual(manifest2["adjudication_summary"]["counts"]["confirmed_defects"], 1)
            formal2 = Path(manifest2["html_report"]["path"]).read_text(encoding="utf-8")
            self.assertIn("不通过", formal2)
            self.assertIn("1.71:1", formal2)
            self.assertIn("4.5:1", formal2)
            self.assertIn("F-CON", formal2)

            # 纯建议不升缺陷 → 确认缺陷 0，体验建议 1
            root3 = minimal_inputs(base / "r2-suggest", layout="phase")
            _write_findings(root3, [_suggestion()])
            manifest3 = self._build_ok(root3)
            counts3 = manifest3["adjudication_summary"]["counts"]
            self.assertEqual(counts3["confirmed_defects"], 0)
            self.assertEqual(counts3["experience_suggestions"], 1)
            formal3 = Path(manifest3["html_report"]["path"]).read_text(encoding="utf-8")
            standalone3 = Path(manifest3["standalone_html"]["path"]).read_text(encoding="utf-8")
            self.assertIn("体验建议 1 条", formal3)
            self.assertIn("确认产品缺陷 0 条", standalone3)
            self.assertIn("S-R2", standalone3)

            # 直接渲染入口：仅推断条目显示为待确认原因并保留事实证据，不按确认缺陷计数
            pending_path = base / "pending-findings.jsonl"
            pending_path.write_text(
                json.dumps(_inference_defect(), ensure_ascii=False) + "\n", encoding="utf-8")
            sources = manifest["html_report"]["report_inputs"]["sources"]
            render_out = base / "pending-report.html"
            render = _run([sys.executable, str(RENDERER), "--output", str(render_out),
                           "--workspace-root", str(root),
                           "--dataset", f"台账::{sources['ledger_csv']}::{sources['gate']}",
                           "--summary", sources["summary"],
                           "--adjudication", str(pending_path)])
            self.assertEqual(render.returncode, 0, render.stdout + render.stderr)
            pending_html = render_out.read_text(encoding="utf-8")
            self.assertIn("确认缺陷 0 条", pending_html)
            self.assertIn("确认依据不足（待确认）", pending_html)
            self.assertIn("待确认原因", pending_html)
            self.assertIn("直达已生成账单 URL 仍返回 200", pending_html)
            self.assertIn(EVIDENCE, pending_html)

            # 旧记录兼容：未声明 defect_support 的既有确认缺陷仍正常通过并交付
            root4 = minimal_inputs(base / "r2-legacy", layout="phase")
            manifest4 = self._build_ok(root4)
            self.assertEqual(manifest4["html_report"]["state"], "ok", manifest4["html_report"])
            self.assertEqual(manifest4["adjudication_summary"]["counts"]["confirmed_defects"], 1)


if __name__ == "__main__":
    unittest.main()
