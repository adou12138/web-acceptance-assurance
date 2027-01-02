# -*- coding: utf-8 -*-
"""LH-REVIEW-02 J：check-adjudication 与裁决收尾复用 --require-defect-support 开关。

覆盖（离线、本地合成数据、真实 CLI）：
1. 确认缺陷缺失/空/仅推断/不完整支撑：带开关一律拦截，保留事实快照并提示补依据或转待确认；
2. 明确规则（原文+来源+适用）与可验证业务必要性（说明+证据）允许；
3. 体验建议与风险不受开关影响；
4. 历史无开关保持原行为（缺失支撑旧记录兼容放行）；
5. complete --phase adjudicate 同一开关正反测：拦截保持 in_progress 不改写原文件；
   通过后可正常自动交付；无开关历史任务正常收尾。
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
import phase_gate as pg  # noqa: E402
from test_usability_delivery import minimal_inputs  # noqa: E402

PHASE_GATE = SCRIPTS / "phase_gate.py"
EVIDENCE = "02-execute/ev-page.txt"


def _defect(**extra):
    base = {
        "id": "F-J", "classification": "product_defect", "evidence_grade": "E1",
        "page_observed": True, "tc_ref": "TC-2", "basis": ["observed_ui", "observed_dom"],
        "source": "observed", "status": "open",
        "title": "保存后提示成功但内容未保存",
        "symptom": "备注保存后丢失", "expected": "备注保留",
        "actual": "备注为空", "reproduction_steps": ["打开", "填写备注", "提交"],
        "observation": "提交后提示成功，重新打开备注为空",
        "impact": "用户误以为已保存", "evidence_refs": [EVIDENCE, "EV-1"],
        "screenshots": ["02-execute/evidence/shots/j.png"],
    }
    base.update(extra)
    return base


def _rule_defect(**extra):
    return _defect(id="F-J-RULE", defect_support={
        "kind": "explicit_rule",
        "rule_text": "备注提交成功后重新打开应保留已填写内容",
        "rule_source": "公开需求 §3.2",
        "applicable": True,
    }, **extra)


def _necessity_defect(**extra):
    return _defect(id="F-J-NEC", defect_support={
        "kind": "business_necessity",
        "necessity": "备注丢失会让用户重复录入并遗漏关键信息，直接造成业务数据缺失",
        "evidence_refs": [EVIDENCE],
    }, **extra)


def _write_jsonl(path, items):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items),
                    encoding="utf-8")
    return path


def _run(cmd):
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _check(path, *flags):
    return _run([sys.executable, str(PHASE_GATE), "check-adjudication", str(path), *flags])


class CheckAdjudicationSwitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_missing_support_blocked_with_switch_and_legacy_without(self):
        path = _write_jsonl(self.dir / "missing.jsonl", [_defect()])
        before = path.read_bytes()

        legacy = _check(path)
        self.assertEqual(legacy.returncode, 0, legacy.stdout + legacy.stderr)
        payload_legacy = json.loads(legacy.stdout)
        self.assertTrue(payload_legacy["ok"])
        self.assertEqual(payload_legacy["violations"], [])
        self.assertFalse(payload_legacy["require_defect_support"])

        flagged = _check(path, "--require-defect-support")
        self.assertEqual(flagged.returncode, 1, flagged.stdout + flagged.stderr)
        payload = json.loads(flagged.stdout)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["require_defect_support"])
        v = payload["violations"][0]
        self.assertEqual(v["code"], "defect_support_missing")
        self.assertEqual(v["status"], "absent")
        self.assertEqual(v["gaps"], ["support_missing"])
        self.assertTrue(v["pending_confirmation"])
        self.assertIn("提交后提示成功，重新打开备注为空", v["preserved_facts"]["observation"])
        self.assertIn("备注为空", v["preserved_facts"]["actual"])
        self.assertEqual(v["preserved_facts"]["evidence_refs"], [EVIDENCE, "EV-1"])
        self.assertIn("补", v["message"])
        self.assertIn("待确认", v["message"])
        self.assertEqual(path.read_bytes(), before, "拦截不得改写/丢弃原文件事实")

        legacy_item = _defect()
        self.assertFalse(sem.defect_support_blocks_confirmation(legacy_item))
        self.assertTrue(sem.defect_support_blocks_confirmation(legacy_item, require=True))
        self.assertIn("未声明", sem.support_reason(legacy_item, require=True))
        self.assertEqual(sem.support_reason(legacy_item), "")

    def test_empty_incomplete_inference_blocked_with_switch(self):
        cases = [
            (_defect(id="F-EMPTY", defect_support={}), "defect_support_incomplete",
             "support_basis_missing"),
            (_defect(id="F-RULE-NOSRC", defect_support={
                "kind": "explicit_rule", "rule_text": "应保留备注", "applicable": True}),
             "defect_support_incomplete", "rule_source_missing"),
            (_defect(id="F-RULE-NA", defect_support={
                "kind": "explicit_rule", "rule_text": "应保留备注", "rule_source": "需求 §1",
                "applicable": False}),
             "defect_support_incomplete", "rule_not_explicitly_applicable"),
            (_defect(id="F-INF", defect_support={"kind": "inference",
                                                 "note": "推测应保留"}),
             "defect_support_inference_only", "inference_only"),
            (_defect(id="F-INF-FLAG", inference_only=True),
             "defect_support_inference_only", "inference_only"),
        ]
        for item, code, gap in cases:
            path = _write_jsonl(self.dir / f"{item['id']}.jsonl", [item])
            run = _check(path, "--require-defect-support")
            self.assertEqual(run.returncode, 1, item["id"] + run.stdout + run.stderr)
            payload = json.loads(run.stdout)
            v = payload["violations"][0]
            self.assertEqual(v["code"], code, item["id"])
            self.assertIn(gap, v["gaps"], item["id"])
            self.assertTrue(v["pending_confirmation"], item["id"])
            self.assertIn(EVIDENCE, v["preserved_facts"]["evidence_refs"], item["id"])
            self.assertTrue(v["message"], item["id"])

        bare_nec = _defect(id="F-NEC-BARE", evidence_refs=[],
                           defect_support={"kind": "business_necessity",
                                           "necessity": "会影响体验"})
        # evidence_refs 为空会先命中 no_evidence_refs，支撑侧同样报不完整
        run = _check(_write_jsonl(self.dir / "bare-nec.jsonl", [bare_nec]),
                     "--require-defect-support")
        self.assertEqual(run.returncode, 1)
        payload = json.loads(run.stdout)
        support_v = [v for v in payload["violations"]
                     if v["code"] == "defect_support_incomplete"]
        self.assertTrue(support_v)
        self.assertIn("necessity_evidence_missing", support_v[0]["gaps"])

    def test_explicit_rule_and_verifiable_necessity_allowed_with_switch(self):
        for item in (_rule_defect(), _necessity_defect()):
            path = _write_jsonl(self.dir / f"{item['id']}.jsonl", [item])
            run = _check(path, "--require-defect-support")
            self.assertEqual(run.returncode, 0, item["id"] + run.stdout + run.stderr)
            payload = json.loads(run.stdout)
            self.assertTrue(payload["ok"], item["id"])
            self.assertEqual(payload["violations"], [], item["id"])

        top_rule = _defect(id="F-J-TOP", support_kind="explicit_rule",
                           rule_text="备注提交后应保留", rule_source="公开需求 §3.2",
                           rule_applicable=True)
        run = _check(_write_jsonl(self.dir / "top-rule.jsonl", [top_rule]),
                     "--require-defect-support")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_suggestion_and_risk_unaffected_with_switch(self):
        suggestion = {
            "id": "S-J", "classification": "not_a_defect",
            "disposition": "experience_suggestion", "title": "提示文案可更清晰",
            "location": "保存按钮旁", "observation": "提示文字较浅",
            "basis": ["observed_ui"], "page_observed": True, "source": "observed",
            "impact": "需要仔细辨认", "suggestion": "加深文字颜色", "priority": "P3",
            "verification_method": "复测样式", "evidence_refs": [EVIDENCE],
            "inference_only": True,
        }
        risk = {
            "id": "R-J", "classification": "not_a_defect", "disposition": "risk",
            "title": "刷新后可能需要重新填写", "basis": ["observed_ui"],
            "observation": "刷新后表单为空", "impact": "可能需要重新填写",
            "evidence_refs": [EVIDENCE],
        }
        path = _write_jsonl(self.dir / "non-defects.jsonl", [suggestion, risk])
        run = _check(path, "--require-defect-support")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        payload = json.loads(run.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["violations"], [])
        self.assertEqual(sem.disposition(suggestion), "experience_suggestion")
        self.assertEqual(sem.disposition(risk), "risk")


class CompleteAdjudicateSwitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _workspace(self, name):
        root = minimal_inputs(self.base / name, layout="phase")
        state_path = root / "phase-state.json"
        state = pg.init_state(state_path, f"TASK-{name}", "SESS-J",
                              pg.ROUTING["plan"]["model_class"],
                              pg.ROUTING["plan"]["model_hint"])
        for phase in pg.PHASES:
            state["phases"][phase]["status"] = "done" if phase != "adjudicate" else "in_progress"
        state["phases"]["adjudicate"]["session"] = "SESS-J"
        pg.save(state_path, state)
        return root, state_path

    def _complete(self, root, state_path, *flags):
        return _run([sys.executable, str(PHASE_GATE), "complete", str(state_path),
                     "--phase", "adjudicate", "--session", "SESS-J", *flags])

    def test_complete_blocks_missing_support_with_switch_keeps_facts_and_state(self):
        root, state_path = self._workspace("j-block")
        findings = root / "03-adjudicate" / "findings.jsonl"
        # minimal_inputs 的 F-1 未声明 defect_support
        before = findings.read_bytes()
        run = self._complete(root, state_path, "--findings", str(findings),
                             "--require-defect-support")
        self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
        err = run.stdout + run.stderr
        self.assertIn("defect_support_missing", err)
        self.assertIn("待确认", err)
        self.assertIn("补", err)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["phases"]["adjudicate"]["status"], "in_progress")
        self.assertNotIn("delivery", saved["phases"]["adjudicate"])
        self.assertEqual(findings.read_bytes(), before, "拦截时原裁决事实文件保持不变")
        self.assertFalse((root / "final" / "验收报告.html").exists())

    def test_complete_passes_explicit_rule_with_switch_and_builds_report(self):
        root, state_path = self._workspace("j-pass")
        findings = _write_jsonl(root / "03-adjudicate" / "findings.jsonl",
                                [_rule_defect(), _suggestion()])
        run = self._complete(root, state_path, "--findings", str(findings),
                             "--require-defect-support")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        entry = saved["phases"]["adjudicate"]
        self.assertEqual(entry["status"], "done")
        self.assertTrue(entry["findings"]["require_defect_support"])
        delivery = entry["delivery"]
        self.assertEqual(delivery["state"], "provided", delivery.get("gaps"))
        report = Path(delivery["open_path"])
        self.assertTrue(report.is_file())
        text = report.read_text(encoding="utf-8")
        self.assertIn("F-J-RULE", text)
        self.assertIn("S-J-PASS", text)
        self.assertIn("确认缺陷 1 条", text)
        self.assertEqual(entry["delivery"]["state"], "provided", entry["delivery"].get("gaps"))

    def test_complete_without_switch_keeps_legacy_behavior(self):
        root, state_path = self._workspace("j-legacy")
        findings = root / "03-adjudicate" / "findings.jsonl"
        run = self._complete(root, state_path, "--findings", str(findings))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        entry = saved["phases"]["adjudicate"]
        self.assertEqual(entry["status"], "done")
        self.assertFalse(entry["findings"]["require_defect_support"])
        self.assertTrue(Path(entry["delivery"]["open_path"]).is_file())

    def test_complete_rejects_switch_outside_adjudicate(self):
        root, state_path = self._workspace("j-wrong-phase")
        state = pg.load(state_path)
        state["phases"]["execute"]["status"] = "in_progress"
        state["phases"]["execute"]["session"] = "SESS-J"
        with self.assertRaises(ValueError) as ctx:
            pg.complete(state, "execute", session="SESS-J", require_defect_support=True)
        self.assertIn("require-defect-support", str(ctx.exception))
        self.assertIn("adjudicate", str(ctx.exception))


def _suggestion():
    return {
        "id": "S-J-PASS", "classification": "not_a_defect",
        "disposition": "experience_suggestion", "title": "保存提示可更醒目",
        "location": "保存按钮", "observation": "提示文字较浅", "basis": ["observed_ui"],
        "page_observed": True, "source": "observed", "impact": "需仔细辨认",
        "suggestion": "加深提示颜色", "priority": "P3",
        "verification_method": "复测样式", "evidence_refs": [EVIDENCE],
    }


if __name__ == "__main__":
    unittest.main()
