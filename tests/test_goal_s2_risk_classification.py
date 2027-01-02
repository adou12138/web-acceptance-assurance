# -*- coding: utf-8 -*-
"""LH-GOAL-REVIEW S2：显式待补证风险不得被误归类为体验建议（先失败，后修复）。

覆盖：
1. 明确 risk 且只有潜在影响（无实际影响已观察证实的结构化依据）→ 保持 risk；
2. 有实际操作负担（实际影响已观察证实）且有事实支撑的非缺陷 → 继续单列体验建议；
3. 缺信息不伪造（缺失补证动作如实“未提供”，不猜测）；
4. 纯偏好排除优先于 risk；已确认/未确认缺陷不被 preference/risk 降级；
5. 计数分账、正式 HTML 与独立交付 HTML 的风险/建议分列及补证动作可见、报告对账一致。
"""
import json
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
from test_usability_delivery import minimal_inputs  # noqa: E402

EVIDENCE = "02-execute/ev-page.txt"


def _potential_risk(**extra):
    """复现审查 P1 最小样例：显式 risk，观察/依据/证据引用齐全，impact 仅为潜在影响。"""
    base = {
        "id": "R-1", "classification": "not_a_defect", "status": "closed",
        "title": "筛选后复跑成本可能偏高", "location": "项目列表筛选区",
        "observation": "切换筛选条件后列表回到第一页（页面实测）",
        "basis": ["observed_ui"], "page_observed": True, "source": "observed",
        "disposition": "risk",
        "impact": "可能导致用户重复翻页，实际额外操作次数尚未复核",
        "suggestion": "保留筛选后的分页位置",
        "verification_method": "对同一筛选对象复跑并计数额外点击",
        "evidence_refs": [EVIDENCE],
    }
    base.update(extra)
    return base


def _observed_burden(**extra):
    """显式待补证标记之外另有实际影响/操作负担已观察证实的结构化依据。"""
    base = {
        "id": "S-1", "classification": "not_a_defect", "status": "closed",
        "title": "复跑同一筛选需额外点击", "location": "项目列表筛选区",
        "observation": "复跑同一筛选，实测需额外点击 6 次才回到原列表位置",
        "basis": ["observed_ui"], "page_observed": True, "source": "observed",
        "disposition": "risk", "impact_observed": True,
        "impact": "复跑同一筛选需额外点击 6 次（已实测计数）",
        "suggestion": "保留筛选后的分页位置",
        "verification_method": "重跑并计数复测",
        "evidence_refs": [EVIDENCE],
    }
    base.update(extra)
    return base


def _valid_defect(**extra):
    base = {
        "id": "D-1", "classification": "product_defect", "tc_ref": "TC-2",
        "title": "保存后备注丢失", "symptom": "保存后备注丢失", "expected": "备注保留",
        "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
        "evidence_grade": "E1", "basis": ["observed_ui"], "page_observed": True,
        "source": "observed", "evidence_refs": [EVIDENCE], "status": "open",
    }
    base.update(extra)
    return base


class ExplicitPendingRiskTests(unittest.TestCase):
    def test_explicit_risk_with_only_potential_impact_stays_risk(self):
        # 审查 P1 最小样例：修复前返回 experience_suggestion
        self.assertEqual(sem.disposition(_potential_risk()), "risk")
        self.assertEqual(sem.disposition(_potential_risk(disposition="", suggestion_kind="risk")),
                         "risk")
        self.assertEqual(sem.disposition(_potential_risk(disposition="", risk=True)), "risk")

    def test_explicit_risk_pushes_back_only_current_decision_not_other_branches(self):
        self.assertEqual(sem.disposition(_potential_risk(disposition="preference")),
                         "excluded_preference")
        self.assertEqual(sem.disposition(_potential_risk(preference_only=True)),
                         "excluded_preference")
        self.assertEqual(sem.disposition(_potential_risk(classification="requirement_issue")),
                         "non_defect")
        self.assertEqual(sem.disposition(_potential_risk(classification="environment_failure")),
                         "non_defect")

    def test_observed_actual_burden_with_evidence_stays_experience_suggestion(self):
        # 显式 risk 之外另有“实际影响已观察证实”的结构化依据 + 事实支撑 → 优化建议
        self.assertEqual(sem.disposition(_observed_burden()), "experience_suggestion")
        for alias in ("observed_impact", "impact_verified", "actual_impact_observed"):
            item = _observed_burden(impact_observed=False, **{alias: True})
            self.assertEqual(sem.disposition(item), "experience_suggestion", alias)

    def test_auto_non_defect_with_real_observed_impact_still_suggestion(self):
        # 未显式标 risk 的历史/自动路径保持原行为（LH-OBJECTIVE-01 回归）
        finding = {
            "id": "S-AUTO", "classification": "not_a_defect", "status": "closed",
            "title": "列表图标命中区过小", "location": "项目列表工具条",
            "observation": "实测按钮命中区 20×20，相邻按钮间距 0",
            "basis": ["observed_ui"], "page_observed": True, "source": "observed",
            "impact": "手指点击易误触相邻按钮", "evidence_refs": [EVIDENCE],
        }
        self.assertEqual(sem.disposition(finding), "experience_suggestion")

    def test_unverified_or_malformed_impact_proof_is_not_promoted(self):
        # 缺信息不伪造：缺字段 / false / 字符串 "true" 都不算已观察证实
        self.assertEqual(sem.disposition(_potential_risk(impact_observed=False)), "risk")
        self.assertEqual(sem.disposition(_potential_risk(impact_observed="true")), "risk")
        self.assertEqual(sem.disposition(_potential_risk(impact_observed=1)), "risk")
        # 声称已观察证实但缺事实支撑（无证据引用/无观察记录/无 observed 依据）→ 仍为风险
        self.assertEqual(sem.disposition(_observed_burden(evidence_refs=[])), "risk")
        self.assertEqual(sem.disposition(_observed_burden(observation="")), "risk")
        self.assertEqual(sem.disposition(_observed_burden(basis=["inferred"])), "risk")
        # 无影响说明 → 风险
        self.assertEqual(sem.disposition(_observed_burden(impact="")), "risk")

    def test_confirmed_and_unconfirmed_defects_never_downgraded(self):
        confirmed = _valid_defect(disposition="risk", preference_only=True,
                                  impact_observed=False)
        self.assertEqual(sem.disposition(confirmed), "confirmed_defect")
        unconfirmed = _valid_defect(evidence_grade="E2", disposition="preference")
        self.assertEqual(sem.disposition(unconfirmed), "unconfirmed_defect")
        self.assertEqual(sem.disposition(_valid_defect(disposition="risk", impact_observed=False)),
                         "confirmed_defect")

    def test_risk_reasons_show_follow_up_action_without_inventing(self):
        reasons = sem.risk_reasons(_potential_risk())
        joined = "；".join(reasons)
        self.assertIn("显式待补证", joined)
        self.assertIn("补证动作：对同一筛选对象复跑并计数额外点击", joined)
        # next_action / follow_up(dict) 中的补证动作也可见
        by_next = _potential_risk(id="R-N", disposition="risk", verification_method="",
                                  next_action="只读读回同一对象两次并对比")
        self.assertIn("补证动作：只读读回同一对象两次并对比", "；".join(sem.risk_reasons(by_next)))
        by_follow = _potential_risk(id="R-F", verification_method="",
                                    follow_up={"action": "verify", "detail": "补测同一筛选的额外点击"})
        self.assertIn("补证动作：补测同一筛选的额外点击", "；".join(sem.risk_reasons(by_follow)))
        # 缺任何补证动作字段：如实标未提供，不编造动作
        bare = {"id": "R-B", "classification": "not_a_defect", "disposition": "risk",
                "basis": ["observed_ui"], "observation": "筛选后列表回到第一页",
                "impact": "可能重复翻页", "evidence_refs": [EVIDENCE]}
        bare_reasons = sem.risk_reasons(bare)
        self.assertIn("补证动作：未提供", "；".join(bare_reasons))
        self.assertEqual(sem.display_fields(bare)["verification_method"], "")
        self.assertEqual(sem.follow_up_actions(bare), [])

    def test_summarize_counts_separate_risk_suggestion_preference_and_defect(self):
        items = [
            _valid_defect(id="D-1"),
            _observed_burden(id="S-1"),
            _potential_risk(id="R-1"),
            _potential_risk(id="R-2", verification_method=""),
            {
                "id": "P-1", "classification": "not_a_defect", "disposition": "preference",
                "preference_only": True, "suggestion": "主色改成蓝色",
                "basis": ["observed_ui"], "evidence_refs": [EVIDENCE],
            },
            {"id": "N-1", "classification": "not_a_defect", "note": "旧格式非缺陷",
             "basis": ["observed_ui"], "evidence_refs": [EVIDENCE]},
        ]
        summary = sem.summarize_findings(items)
        counts = summary["counts"]
        self.assertEqual(counts["confirmed_defects"], 1)
        self.assertEqual(counts["experience_suggestions"], 1)
        self.assertEqual(counts["risks"], 2)
        self.assertEqual(counts["excluded_preferences"], 1)
        self.assertEqual(counts["other_non_defects"], 1)
        self.assertEqual(summary["ids"]["experience_suggestion"], ["S-1"])
        self.assertEqual(summary["ids"]["risk"], ["R-1", "R-2"])
        self.assertEqual(summary["ids"]["excluded_preference"], ["P-1"])
        self.assertEqual(summary["ids"]["confirmed_defect"], ["D-1"])
        self.assertIn("体验建议 1 条（单列，不计缺陷）", sem.count_line(summary))
        self.assertIn("风险待补证 2 条（不计缺陷）", sem.count_line(summary))


class RiskHtmlDeliveryTests(unittest.TestCase):
    def test_formal_and_standalone_html_keep_explicit_risk_out_of_suggestions(self):
        with tempfile.TemporaryDirectory() as d:
            root = minimal_inputs(Path(d) / "s2-html", layout="phase")
            findings = [
                _valid_defect(id="D-1"),
                _observed_burden(id="S-1"),
                _potential_risk(id="R-1"),
                _potential_risk(id="M-1", verification_method="", title="缺补证动作的风险"),
                {
                    "id": "P-1", "classification": "not_a_defect", "status": "closed",
                    "title": "希望主题更蓝", "preference_only": True,
                    "basis": ["observed_ui"], "page_observed": True,
                    "suggestion": "主色改成蓝色", "evidence_refs": [EVIDENCE],
                },
            ]
            path = root / "03-adjudicate" / "findings.jsonl"
            path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in findings),
                            encoding="utf-8")
            manifest = db.build(str(root), explore_report=True)
            html = manifest["html_report"]
            self.assertEqual(html["state"], "ok", html)
            counts = manifest["adjudication_summary"]["counts"]
            self.assertEqual(counts["confirmed_defects"], 1)
            self.assertEqual(counts["experience_suggestions"], 1)
            self.assertEqual(counts["risks"], 2)
            self.assertEqual(counts["excluded_preferences"], 1)

            formal = Path(html["path"]).read_text(encoding="utf-8")
            standalone = Path(manifest["standalone_html"]["path"]).read_text(encoding="utf-8")

            # 正式 HTML：S-1 在体验建议段，R-1/M-1 只在风险段，风险段含原因与补证动作
            self.assertIn("体验建议 1 条", formal)
            self.assertIn("风险待补证 2 条", formal)
            head, tail = formal.split("风险（依据不足", 1)
            self.assertIn("体验建议（单列，不计缺陷，不影响验收结论）", head)
            self.assertIn("S-1", head)
            self.assertNotIn("R-1", head)
            self.assertNotIn("M-1", head)
            self.assertIn("R-1", tail)
            self.assertIn("M-1", tail)
            self.assertNotIn("S-1", tail)
            self.assertIn("显式待补证", tail)
            self.assertIn("补证动作：对同一筛选对象复跑并计数额外点击", tail)
            self.assertIn("补证动作：未提供", tail)
            self.assertIn("纯偏好条目 1 条已排除", tail)

            # 独立交付 HTML：同一分账、同一补证动作可见、不把风险列在建议表
            self.assertIn("确认产品缺陷 1 条", standalone)
            self.assertIn("体验建议 1 条（不计缺陷）", standalone)
            self.assertIn("风险待补证 2 条（不计缺陷）", standalone)
            shead, stail = standalone.split("<h2>风险（依据不足，待补证，不计缺陷）</h2>", 1)
            self.assertIn("体验建议（单列，不计缺陷）", shead)
            self.assertIn("S-1", shead)
            self.assertNotIn("R-1", shead)
            self.assertNotIn("M-1", shead)
            self.assertIn("R-1", stail)
            self.assertIn("M-1", stail)
            self.assertNotIn("S-1", stail)
            self.assertIn("显式待补证", stail)
            self.assertIn("补证动作：对同一筛选对象复跑并计数额外点击", stail)
            self.assertIn("补证动作：未提供", stail)
            self.assertIn("纯偏好条目 1 条已排除", stail)

            self.assertTrue(db.verify(manifest["manifest_path"])["ok"],
                            db.verify(manifest["manifest_path"])["gaps"])
            import report_consistency as rc
            consistency = rc.check(str(root), report_html=html["path"],
                                   findings_path=str(path),
                                   standalone_html=manifest["standalone_html"]["path"])
            self.assertTrue(consistency["ok"], consistency["mismatches"])


if __name__ == "__main__":
    unittest.main()
