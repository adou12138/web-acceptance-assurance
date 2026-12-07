"""用例资产基线契约（M10）：固定输入与版本、差异定位到条目。

三件事：
1. **输入与版本固定**：基线记下输入指纹与工具版本。换一份用例来比时，
   机械指标口径可能已变——此时必须标「不可比」，不得把「换题了」说成「退化���。
2. **旧基线保留可用**：`fixture-12.json` 是历史口径锚点，仍要能读。
3. **差异定位到条目**：指标级差异只说哪一项变差，定位要落到具体用例、
   具体结构错误、具体覆盖缺口、具体断言数变化。
"""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "eval_cases.py"
FIXTURE = ROOT / "skills" / "case-generator" / "tests" / "fixtures" / "cases-sample-12.json"
POLICY = ROOT / "skills" / "case-generator" / "config" / "policy.json"
LEGACY_BASELINE = ROOT / "docs" / "evals-baseline" / "fixture-12.json"
V2_BASELINE = ROOT / "docs" / "evals-baseline" / "fixture-12-v2.json"
SAMPLE = ROOT / "docs" / "evals-baseline" / "samples" / "requirement-sample-desensitized.json"


def load_module():
    spec = importlib.util.spec_from_file_location("eval_cases", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EvalBaselineContract(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()
        self.cases = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
        self.policy = json.loads(POLICY.read_text(encoding="utf-8-sig"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, encoding="utf-8")

    # —— 固定输入与版本 ——

    def test_saved_baseline_records_input_fingerprint_and_version(self):
        out = self.folder / "baseline.json"
        result = self.run_cli("--cases", FIXTURE, "--save-baseline", out)
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "case-eval-baseline/2")
        self.assertTrue(doc["tool_version"])
        self.assertTrue(doc["input"]["sha256"])
        self.assertIn("metrics", doc)
        self.assertIn("detail", doc)

    def test_same_question_with_changed_testcases_is_still_comparable(self):
        """用例本身发生退化导致整文件 hash 变化，不等于换题；仍按原阈值返回 1。"""
        baseline = self.folder / "baseline.json"
        saved = self.run_cli("--cases", FIXTURE, "--save-baseline", baseline)
        self.assertEqual(saved.returncode, 0, saved.stderr)

        degraded_cases = copy.deepcopy(self.cases)
        degraded_cases["testcases"][0]["assertions"] = \
            list(degraded_cases["testcases"][0]["assertions"])[:-1]
        degraded = self.folder / "same-question-degraded.json"
        degraded.write_text(json.dumps(degraded_cases, ensure_ascii=False), encoding="utf-8")

        result = self.run_cli("--cases", degraded, "--baseline", baseline)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "matched")
        self.assertIn("assertion_density", payload["degraded"])

    def test_different_question_is_incomparable_exit_3_not_degradation(self):
        """跨题只给差异参考，专用退出码 3，不能返回回归退出码 1。"""
        baseline = self.folder / "baseline.json"
        self.run_cli("--cases", FIXTURE, "--save-baseline", baseline)
        result = self.run_cli("--cases", SAMPLE, "--baseline", baseline)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "different")
        self.assertIn("question_identity_mismatch", payload["incomparable_reasons"])
        self.assertEqual(payload["degraded"], {})
        self.assertTrue(payload["unconfirmed_differences"])
        self.assertTrue(any("题目" in note for note in payload["comparability_notes"]))

    def test_question_hash_ignores_generated_links_and_stats(self):
        baseline = self.folder / "baseline.json"
        self.run_cli("--cases", FIXTURE, "--save-baseline", baseline)
        changed = copy.deepcopy(self.cases)
        changed["meta"]["stats"] = {"testcases": 999}
        for acceptance in changed.get("acceptance") or []:
            acceptance["case_ids"] = ["TC-GENERATED-LINK"]
        for obligation in changed.get("coverage_obligations") or []:
            obligation["tc_ids"] = ["TC-GENERATED-LINK"]
        changed["testcases"].reverse()
        path = self.folder / "same-question-links-changed.json"
        path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", path, "--baseline", baseline)
        payload = json.loads(result.stdout)
        # 伪造回链和错误 stats 会被结构校验真实检出；它们不得导致“换题/不可比”。
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "matched")
        self.assertIn("structural_errors", payload["degraded"])

    def test_generated_design_changes_do_not_change_question_identity(self):
        """验收拆解、功能设计和适用范围是评分对象，不是题目本身。"""
        baseline = self.folder / "baseline.json"
        self.run_cli("--cases", FIXTURE, "--save-baseline", baseline)
        changed = copy.deepcopy(self.cases)
        changed["meta"]["application_version"] = "v9.9.9"
        changed["requirements"][0]["source"] = "另一份来源说明"
        changed["requirements"][0]["confirmation"] = "ambiguous"
        changed["features"][0]["children"][0]["description"] += "（设计表述调整）"
        changed["acceptance"][0]["reason"] += "（评审表述调整）"
        changed["applicability"]["performance"]["reason"] += "（适用范围说明调整）"
        path = self.folder / "same-question-design-changed.json"
        path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", path, "--baseline", baseline)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "matched")

    def test_requirement_text_change_is_different_question(self):
        changed = copy.deepcopy(self.cases)
        changed["requirements"][0]["description"] = "另一个完全不同的业务需求"
        self.assertNotEqual(self.mod.question_fingerprint(self.cases),
                            self.mod.question_fingerprint(changed))

    def test_tool_version_mismatch_is_reported(self):
        doc = json.loads(V2_BASELINE.read_text(encoding="utf-8"))
        doc["tool_version"] = "0"
        out = self.folder / "baseline.json"
        out.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(payload["comparable"])
        self.assertIn("tool_version_mismatch", payload["incomparable_reasons"])
        self.assertTrue(any("工具" in note or "v0" in note
                            for note in payload["comparability_notes"]))

    def test_structured_baseline_without_tool_version_is_incomparable(self):
        doc = json.loads(V2_BASELINE.read_text(encoding="utf-8"))
        doc.pop("tool_version", None)
        out = self.folder / "baseline.json"
        out.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["comparable"])
        self.assertIn("tool_version_mismatch", payload["incomparable_reasons"])

    def test_non_numeric_baseline_metric_is_incomparable_not_crash(self):
        doc = json.loads(V2_BASELINE.read_text(encoding="utf-8"))
        doc["metrics"]["assertion_density"] = "1.5"
        out = self.folder / "baseline.json"
        out.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["comparable"])
        self.assertIn("baseline_metrics_invalid", payload["incomparable_reasons"])

    def test_metrics_schema_mismatch_is_incomparable_exit_3(self):
        doc = json.loads(V2_BASELINE.read_text(encoding="utf-8"))
        doc["metrics_schema"] = "case-eval-metrics/0"
        out = self.folder / "baseline.json"
        out.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(payload["comparable"])
        self.assertIn("metrics_schema_mismatch", payload["incomparable_reasons"])

    def test_question_identity_schema_mismatch_is_incomparable(self):
        doc = json.loads(V2_BASELINE.read_text(encoding="utf-8"))
        doc["question_identity"] = {
            "schema": "case-question-identity/0",
            "sha256": self.mod.question_fingerprint(self.cases),
        }
        out = self.folder / "baseline.json"
        out.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(payload["comparable"])
        self.assertIn("question_identity_schema_mismatch",
                      payload["incomparable_reasons"])

    def test_non_object_baseline_is_schema_incomparable_not_crash(self):
        for raw in ("[]", "null"):
            with self.subTest(raw=raw):
                out = self.folder / f"baseline-{raw}.json"
                out.write_text(raw, encoding="utf-8")
                result = self.run_cli("--cases", FIXTURE, "--baseline", out)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                payload = json.loads(result.stdout)
                self.assertFalse(payload["comparable"])
                self.assertIn("baseline_schema_invalid",
                              payload["incomparable_reasons"])

    def test_same_input_is_comparable(self):
        result = self.run_cli("--cases", FIXTURE, "--baseline", V2_BASELINE)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["degraded"], {})

    # —— 旧基线兼容 ——

    def test_legacy_baseline_without_identity_is_unknown_and_incomparable(self):
        """旧指标基线仍可读，但缺题目身份时不得默认同题或给出回归码 1。"""
        legacy = json.loads(LEGACY_BASELINE.read_text(encoding="utf-8-sig"))
        metrics, detail, doc = self.mod._read_baseline(legacy)
        self.assertEqual(metrics, legacy)
        self.assertIsNone(detail)
        self.assertIsNone(doc)
        result = self.run_cli("--cases", FIXTURE, "--baseline", LEGACY_BASELINE)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "unknown")
        self.assertIn("question_identity_missing", payload["incomparable_reasons"])
        self.assertTrue(any("unknown" in note or "无法证明同题" in note
                            for note in payload["comparability_notes"]))
        self.assertFalse(payload["detail"]["comparable"])
        self.assertIn("条目级", payload["detail"]["reason"])

    def test_byte_identical_legacy_input_remains_comparable(self):
        """旧基线虽无身份字段，但当前输入与历史整文件指纹完全一致时可证明同题。"""
        legacy = json.loads(LEGACY_BASELINE.read_text(encoding="utf-8-sig"))
        legacy["input"] = {"sha256": hashlib.sha256(
            FIXTURE.read_text(encoding="utf-8-sig").encode("utf-8")).hexdigest()}
        out = self.folder / "legacy-with-input.json"
        out.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "matched_exact_input")

    def test_existing_v2_baseline_with_exact_input_stays_comparable(self):
        """兼容已发布的 v2：整文件 sha256 相同是强身份，即使没有题目身份字段。"""
        result = self.run_cli("--cases", FIXTURE, "--baseline", V2_BASELINE)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "matched_exact_input")

    def test_changed_question_hash_in_old_v2_baseline_is_not_identity(self):
        """旧 input.sha256 只能证明字节相同，不能在文件改变后据此断定换题。"""
        doc = json.loads(V2_BASELINE.read_text(encoding="utf-8"))
        doc["input"]["sha256"] = "0" * 64
        out = self.folder / "v2-changed.json"
        out.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", FIXTURE, "--baseline", out)
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(payload["comparable"])
        self.assertEqual(payload["case_identity"]["status"], "unknown")
        self.assertIn("question_identity_missing", payload["incomparable_reasons"])

    # —— 差异定位到条目 ——

    def test_thinned_assertion_is_located_to_case(self):
        baseline_detail = self.mod.detail(self.cases, self.policy)
        degraded = copy.deepcopy(self.cases)
        target = degraded["testcases"][0]
        target["assertions"] = list(target["assertions"])[:-1]
        current_detail = self.mod.detail(degraded, self.policy)
        located = self.mod.diff_detail(current_detail, baseline_detail)
        self.assertTrue(located["comparable"])
        thinner = located["assertions"]["thinner"]
        self.assertTrue(thinner)
        self.assertEqual(thinner[0]["id"], target["id"])
        self.assertEqual(thinner[0]["now"], len(target["assertions"]))

    def test_new_structural_error_is_located(self):
        baseline_detail = self.mod.detail(self.cases, self.policy)
        degraded = copy.deepcopy(self.cases)
        degraded["testcases"][0].pop("priority", None)
        current_detail = self.mod.detail(degraded, self.policy)
        located = self.mod.diff_detail(current_detail, baseline_detail)
        self.assertTrue(located["structural"]["added"])
        self.assertTrue(any("priority" in item for item in located["structural"]["added"]))

    def test_new_coverage_gap_is_located(self):
        baseline_detail = self.mod.detail(self.cases, self.policy)
        degraded = copy.deepcopy(self.cases)
        degraded["coverage_gaps"] = [{"id": "GAP-01", "target": "FP-01",
                                       "reason": "权限路径未覆盖"}]
        current_detail = self.mod.detail(degraded, self.policy)
        located = self.mod.diff_detail(current_detail, baseline_detail)
        added = located["coverage"]["gaps_added"]
        self.assertTrue(added)
        self.assertEqual(added[0]["id"], "GAP-01")

    def test_added_and_removed_cases_are_located(self):
        baseline_detail = self.mod.detail(self.cases, self.policy)
        degraded = copy.deepcopy(self.cases)
        removed = degraded["testcases"].pop()
        current_detail = self.mod.detail(degraded, self.policy)
        located = self.mod.diff_detail(current_detail, baseline_detail)
        self.assertIn(removed["id"], located["cases"]["removed"])

    def test_diff_csv_is_written_with_bom_and_entries(self):
        out = self.folder / "baseline.json"
        diff_csv = self.folder / "diff.csv"
        self.run_cli("--cases", FIXTURE, "--save-baseline", out)
        degraded = self.folder / "degraded.json"
        cases = copy.deepcopy(self.cases)
        cases["testcases"][0]["assertions"] = list(cases["testcases"][0]["assertions"])[:-1]
        degraded.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli("--cases", degraded, "--baseline", out,
                              "--out-diff", diff_csv)
        # 退出码 1 = 检测到退化（断言变稀），这是正确行为，不是工具失败
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(diff_csv.is_file(), "退化时也必须产出条目级差异明细")
        raw = diff_csv.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        self.assertIn("断言", text)
        self.assertIn(cases["testcases"][0]["id"], text)

    # —— 样本可复跑 ——

    def test_desensitized_sample_scores_reproducibly(self):
        """脱敏样本存在且可复跑打分（两次结果一致）。"""
        self.assertTrue(SAMPLE.is_file(), "缺少脱敏样本")
        first = self.run_cli("--cases", SAMPLE)
        second = self.run_cli("--cases", SAMPLE)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["metrics"],
                         json.loads(second.stdout)["metrics"])

    def test_sample_baseline_is_published(self):
        baseline = SAMPLE.with_name("requirement-sample-desensitized-baseline.json")
        self.assertTrue(baseline.is_file(), "脱敏样本缺已发布基线")
        doc = json.loads(baseline.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "case-eval-baseline/2")
        result = self.run_cli("--cases", SAMPLE, "--baseline", baseline)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["comparable"])
        self.assertEqual(payload["degraded"], {})


if __name__ == "__main__":
    unittest.main()
