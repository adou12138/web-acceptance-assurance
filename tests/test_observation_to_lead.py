"""M2/M4 专项结果 → OBS-ACT- 线索转换的验收测试（验收影响问题 #2）。

验收条件：交付三类样例（预期 4xx / 后台噪声 / 真实业务失败）各自的
OBS、候选及复核记录，并能沿证据引用回查。核心断言：
- 判定字段（status/severity/confidence/raw）被剥离——转换产物过 `scan-collection` 零违规；
- `lead` 只含 suspicion/basis/where，不携带已裁定结论；
- 预期 4xx 与后台噪声只保留观察、不生成候选；真实业务失败生成 pending 候选；
- 证据链：候选 → OBS（obs_id）→ evidence_paths；复核 → 候选（finding_id）。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import observation_to_lead as otl
import phase_gate as pg

SAMPLES = ROOT / "examples" / "obs-samples"


def collect_doc(findings=None, errors=None, requests=None, hooks=True, error=None):
    return {"findings": findings or [], "hooksInstalled": hooks, "collectError": error,
            "newEvents": {"errors": errors or [], "requests": requests or []}}


class ConversionTests(unittest.TestCase):
    def test_window_findings_preferred_over_cumulative(self):
        """审核缺陷修复：有 windowFindings 时只转本窗口判定——历史窗口 finding
        不重复转出线索（否则同一 action_id 每窗口重复候选）。"""
        old = {"dimension": "7.35", "property": "js-error", "symptom": "旧窗口错误",
               "status": "confirmed", "severity": "P1"}
        new = {"dimension": "7.36", "property": "network-failure", "symptom": "新窗口 500",
               "status": "confirmed", "severity": "P1"}
        doc = collect_doc([old, new], requests=[
            {"method": "POST", "url": "https://t.example/api", "status": 500, "ok": False, "at": 9}])
        doc["windowFindings"] = [new]
        record, candidates = otl.convert(doc, "ACT-W", "TC-W", "https://t.example/f",
                                         "e.png", "real-failure")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["finding_key"], "network-failure")
        self.assertIn("新窗口", record["lead"]["suspicion"])
        self.assertNotIn("旧窗口", record["lead"]["suspicion"])

    def test_fallback_to_cumulative_findings_for_old_product(self):
        """旧产物无 windowFindings：回退全量 findings（窗口归属不可核对，须人工核对）。"""
        finding = {"dimension": "7.35", "property": "js-error", "symptom": "旧版产物错误",
                   "status": "confirmed", "severity": "P1"}
        record, candidates = otl.convert(collect_doc([finding]), "ACT-O", "TC-O",
                                         "https://t.example/f", "e.png", "real-failure")
        self.assertEqual(len(candidates), 1)
        self.assertIn("旧版产物错误", record["lead"]["suspicion"])

    def test_legacy_input_discloses_window_attribution(self):
        """受控试点实测缺口回归（2026-11-30）：旧产物只有累计 findings 时，记录必须在
        blind_spot 披露「窗口归属待核对」，不得静默当作本窗口新增。"""
        finding = {"dimension": "7.35", "property": "js-error", "symptom": "归属不明错误",
                   "status": "confirmed"}
        # 旧输入：无 windowFindings 字段 + 有 finding → 必须披露
        record, _ = otl.convert(collect_doc([finding]), "ACT-L1", "TC-L",
                                "https://t.example/f", "e.png", "real-failure")
        self.assertTrue(any("窗口归属待核对" in s for s in record.get("blind_spot", [])))
        # 新输入：windowFindings 存在（哪怕为空）→ 不需要该披露
        doc = collect_doc([finding])
        doc["windowFindings"] = [finding]
        record2, _ = otl.convert(doc, "ACT-L2", "TC-L",
                                 "https://t.example/f", "e.png", "real-failure")
        self.assertFalse(any("窗口归属待核对" in s for s in record2.get("blind_spot", [])))
        # 旧输入但本就无 finding 可归属 → 无归属问题，不披露
        record3, _ = otl.convert(collect_doc([]), "ACT-L3", "TC-L",
                                 "https://t.example/f", "e.png", "background-noise")
        self.assertFalse(any("窗口归属待核对" in s for s in record3.get("blind_spot", [])))

    def test_real_failure_converts_to_lead_and_pending_candidate(self):
        finding = {"dimension": "7.35", "property": "runtime-js-error",
                   "symptom": "未捕获 TypeError", "status": "confirmed",
                   "severity": "P1", "confidence": 0.9, "raw": {"text": "boom"}}
        record, candidates = otl.convert(
            collect_doc([finding], errors=[{"kind": "onerror", "text": "boom", "at": 1}]),
            "ACT-1", "TC-1", "https://t.example/f", "e.png", "real-failure")
        self.assertEqual(record["lead"]["basis"][:5], "独立通道：")
        self.assertEqual(set(record["lead"]), {"suspicion", "basis", "where"})
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["verdict"], "pending")
        self.assertEqual(candidates[0]["obs_id"], record["id"])

    def test_expected_4xx_stays_observation_without_candidate(self):
        """预期校验失败（4xx）：保留观察事实，不生成候选、不升级为缺陷。"""
        req = {"method": "POST", "url": "https://t.example/api/submit",
               "status": 422, "ok": False, "at": 2}
        record, candidates = otl.convert(
            collect_doc(requests=[req]), "ACT-2", "TC-2",
            "https://t.example/f", "e.png", "expected-4xx")
        self.assertEqual(record["observed"]["network"][0]["status"], 422)
        self.assertNotIn("lead", record)
        self.assertEqual(candidates, [])

    def test_background_noise_stays_observation_without_candidate(self):
        """后台噪声（轮询/取消）：只记观察，不候选。"""
        reqs = [{"method": "GET", "url": "https://t.example/api/poll", "status": 499,
                 "ok": False, "at": 3}]
        record, candidates = otl.convert(
            collect_doc(requests=reqs), "ACT-3", "TC-3",
            "https://t.example/f", "e.png", "background-noise")
        self.assertEqual(candidates, [])
        self.assertNotIn("lead", record)

    def test_judgement_fields_stripped_and_passes_gate(self):
        """剥离判定：转换产物过 scan-collection 零违规（status/severity 不落顶层与嵌套）。"""
        finding = {"dimension": "7.36", "property": "business-error-as-200",
                   "symptom": "HTTP200+success:false", "status": "pending",
                   "severity": "P2", "confidence": 0.6}
        record, _ = otl.convert(
            collect_doc([finding], requests=[{"method": "POST", "url": "https://t.example/pay",
                                              "status": 200, "ok": True, "at": 4}]),
            "ACT-4", "TC-4", "https://t.example/pay", "e.png", "real-failure")
        self.assertEqual(pg.scan_collection_records([record]), [])
        text = json.dumps(record, ensure_ascii=False)
        for key in ('"severity"', '"confidence"', '"raw"'):
            self.assertNotIn(key, text)
        # observed.network 的 status 是可观测事实（合法）
        self.assertIn('"status": 200', text)

    def test_blind_spot_when_hook_missing(self):
        record, _ = otl.convert(
            collect_doc(hooks=False, error="evaluate 上下文销毁"),
            "ACT-5", "TC-5", "https://t.example/f", "e.png", "background-noise")
        self.assertTrue(any("钩子未安装" in s for s in record.get("blind_spot", [])))
        self.assertTrue(any("采集异常" in s for s in record.get("blind_spot", [])))

    def test_action_context_passthrough_marks_complete_when_all_fields_present(self):
        before = {"page_url": "https://t.example/f", "role": "审批人", "client_state": "filled"}
        after = {"page_url": "https://t.example/f", "role": "审批人", "client_state": "submitted"}
        record, _ = otl.convert(
            collect_doc([]), "ACT-CTX", "TC-CTX", "https://t.example/f", "e.png",
            "background-noise", action_type="click", target_ref="button#submit",
            before=json.dumps(before), after=json.dumps(after))
        self.assertEqual(record["action_type"], "click")
        self.assertEqual(record["target_ref"], "button#submit")
        self.assertEqual(record["before"], before)
        self.assertEqual(record["after"], after)
        self.assertEqual(record["collection_state"], "collected")
        self.assertNotIn("missing_fields", record)
        self.assertEqual(pg.scan_collection_records([record]), [])

    def test_missing_action_context_is_partial_not_fake_complete(self):
        record, _ = otl.convert(
            collect_doc([]), "ACT-MISS", "TC-MISS", "https://t.example/f", "e.png",
            "background-noise", action_type="click")
        self.assertEqual(record["collection_state"], "partial")
        self.assertEqual(record["missing_fields"], ["target_ref", "before", "after"])
        self.assertTrue(any("动作上下文缺失" in text for text in record["blind_spot"]))
        self.assertEqual(pg.scan_collection_records([record]), [])

    def test_empty_clean_window_notice_does_not_claim_full_coverage(self):
        record, _ = otl.convert(
            collect_doc([]), "ACT-WIN", "TC-WIN", "https://t.example/f", "e.png",
            "background-noise")
        self.assertTrue(any("仅本动作窗口" in text for text in record["collection_notice"]))

    def test_cli_action_context_and_before_after_json_are_passed_through(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            collect_path = work / "collect.json"
            out_obs = work / "obs.jsonl"
            collect_path.write_text(json.dumps(collect_doc([])), encoding="utf-8")
            before = {"page_url": "https://t.example/f", "client_state": "before"}
            after = {"page_url": "https://t.example/f", "client_state": "after"}
            run = subprocess.run([sys.executable, str(ROOT / "scripts" / "observation_to_lead.py"),
                                  "--collect", str(collect_path), "--action-id", "ACT-CLI",
                                  "--tc-ref", "TC-CLI", "--page-url", "https://t.example/f",
                                  "--evidence", "e.png", "--class", "background-noise",
                                  "--action-type", "submit", "--target-ref", "#save",
                                  "--before", json.dumps(before), "--after", json.dumps(after),
                                  "--out-obs", str(out_obs)],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            record = json.loads(out_obs.read_text(encoding="utf-8"))
            self.assertEqual(record["action_type"], "submit")
            self.assertEqual(record["target_ref"], "#save")
            self.assertEqual(record["before"]["client_state"], "before")
            self.assertEqual(record["after"]["client_state"], "after")
            self.assertEqual(record["collection_state"], "collected")

    def test_real_failure_5xx_without_finding_still_candidates(self):
        """无 finding 但出现 5xx：仍生成待复核候选（进入裁决核查，不直接落缺陷）。"""
        record, candidates = otl.convert(
            collect_doc(requests=[{"method": "POST", "url": "https://t.example/api",
                                   "status": 503, "ok": False, "at": 5}]),
            "ACT-6", "TC-6", "https://t.example/f", "e.png", "real-failure")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["finding_key"], "network-5xx")
        self.assertEqual(record["lead"], {"suspicion": record["lead"]["suspicion"],
                                          "basis": record["lead"]["basis"],
                                          "where": "https://t.example/f"})


class SampleArtifactTests(unittest.TestCase):
    """验收条件要求的「三类样例各自的 OBS、候选及复核记录」+ 证据回查。"""

    def load_jsonl(self, path):
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_samples_exist_for_all_three_classes(self):
        for name in ("expected-4xx", "background-noise", "real-failure"):
            with self.subTest(sample=name):
                folder = SAMPLES / name
                self.assertTrue((folder / "obs.jsonl").is_file(), name)
                self.assertTrue((folder / "candidates.jsonl").is_file(), name)
                self.assertTrue((folder / "reviews.jsonl").is_file(), name)

    def test_sample_obs_passes_scan_collection(self):
        for name in ("expected-4xx", "background-noise", "real-failure"):
            with self.subTest(sample=name):
                records = self.load_jsonl(SAMPLES / name / "obs.jsonl")
                self.assertEqual(pg.scan_collection_records(records), [], name)

    def test_sample_candidates_reference_obs(self):
        for name in ("expected-4xx", "background-noise", "real-failure"):
            with self.subTest(sample=name):
                obs_ids = {r["id"] for r in self.load_jsonl(SAMPLES / name / "obs.jsonl")}
                for cand in self.load_jsonl(SAMPLES / name / "candidates.jsonl"):
                    self.assertIn(cand["obs_id"], obs_ids, f"{name}: 候选回链 OBS 断链")

    def test_sample_reviews_reference_candidates(self):
        for name in ("expected-4xx", "background-noise", "real-failure"):
            with self.subTest(sample=name):
                cand_ids = {c["id"] for c in self.load_jsonl(SAMPLES / name / "candidates.jsonl")}
                for review in self.load_jsonl(SAMPLES / name / "reviews.jsonl"):
                    self.assertIn(review["finding_id"], cand_ids, f"{name}: 复核回链候选断链")

    def test_4xx_and_noise_have_no_candidates_real_failure_has_pending(self):
        self.assertEqual(self.load_jsonl(SAMPLES / "expected-4xx" / "candidates.jsonl"), [])
        self.assertEqual(self.load_jsonl(SAMPLES / "background-noise" / "candidates.jsonl"), [])
        real = self.load_jsonl(SAMPLES / "real-failure" / "candidates.jsonl")
        self.assertTrue(real)
        self.assertTrue(all(c["verdict"] == "pending" for c in real))


class DoubleRuleTests(unittest.TestCase):
    """G3 第一批：非法输入双向规则＋4xx 白名单登记（属性网对齐收紧）。"""

    def test_expected_4xx_with_5xx_overridden_to_real_failure(self):
        """5xx 不得被"预期 4xx"滤噪——分类不成立，强制按 real-failure 出候选。"""
        doc = collect_doc(requests=[{"method": "POST", "url": "https://t.example/api",
                                     "status": 500, "ok": False, "at": 1}])
        record, candidates = otl.convert(doc, "ACT-D1", "TC-D", "https://t.example/f",
                                         "e.png", "expected-4xx")
        self.assertEqual(record["report_class"], "real-failure")
        self.assertTrue(any("不成立" in s for s in record["class_override"]))
        self.assertEqual([c["finding_key"] for c in candidates], ["network-5xx"])

    def test_expected_4xx_with_uncaught_overridden(self):
        """未捕获异常与 5xx 同级：同样不得被预期拒绝吞掉。"""
        doc = collect_doc(errors=[{"kind": "pageerror", "text": "boom", "at": 1}])
        record, candidates = otl.convert(doc, "ACT-D2", "TC-D", "https://t.example/f",
                                         "e.png", "expected-4xx")
        self.assertEqual(record["report_class"], "real-failure")
        self.assertIn("uncaught-error", [c["finding_key"] for c in candidates])

    def test_invalid_input_accepted_must_report(self):
        """非法输入被契约接受 → 必报（高价值信号）。"""
        doc = collect_doc(requests=[{"method": "POST", "url": "https://t.example/api",
                                     "status": 200, "ok": True, "at": 1}])
        record, candidates = otl.convert(doc, "ACT-D3", "TC-D", "https://t.example/f",
                                         "e.png", "real-failure", invalid_input=True)
        self.assertIn("invalid-input-accepted", [c["finding_key"] for c in candidates])
        self.assertIn("必报", record["invalid_input_note"])
        self.assertIn("lead", record)

    def test_invalid_input_rejected_is_filtered(self):
        """非法输入被契约拒绝（4xx）→ 不计问题，只留观察。"""
        doc = collect_doc(requests=[{"method": "POST", "url": "https://t.example/api",
                                     "status": 422, "ok": False, "at": 1}])
        record, candidates = otl.convert(doc, "ACT-D4", "TC-D", "https://t.example/f",
                                         "e.png", "real-failure", invalid_input=True)
        self.assertEqual(candidates, [])
        self.assertIn("不计问题", record["invalid_input_note"])

    def test_invalid_input_without_response_disclosed(self):
        """无明确响应时双向规则无从裁定，必须披露，不得判为非问题。"""
        record, candidates = otl.convert(collect_doc(), "ACT-D5", "TC-D",
                                         "https://t.example/f", "e.png",
                                         "real-failure", invalid_input=True)
        self.assertEqual(candidates, [])
        self.assertTrue(any("无法裁定" in s for s in record["blind_spot"]))

    def test_whitelist_registration_required(self):
        """预期 4xx 必须登记具体状态码与理由；白名单外 4xx 一律披露。"""
        doc = collect_doc(requests=[{"method": "POST", "url": "https://t.example/api",
                                     "status": 422, "ok": False, "at": 1}])
        no_list, _ = otl.convert(doc, "ACT-D6", "TC-D", "https://t.example/f",
                                 "e.png", "expected-4xx")
        self.assertTrue(any("未登记状态码白名单" in s for s in no_list["blind_spot"]))
        off_list, _ = otl.convert(doc, "ACT-D7", "TC-D", "https://t.example/f",
                                  "e.png", "expected-4xx",
                                  expected_statuses=[400], whitelist_reason="字段校验")
        self.assertTrue(any("白名单外" in s for s in off_list["blind_spot"]))
        ok, _ = otl.convert(doc, "ACT-D8", "TC-D", "https://t.example/f",
                            "e.png", "expected-4xx", expected_statuses=[422],
                            whitelist_reason="字段校验")
        self.assertFalse(any("白名单" in s for s in ok.get("blind_spot", [])))
        self.assertEqual(ok["expected_statuses"], [422])

    def test_status_list_rejects_non_4xx(self):
        """5xx/2xx 登记为"预期拒绝"等于提前滤掉真问题——CLI 层直接拒绝。"""
        for bad in ("500", "200", 503, "abc", ""):
            with self.assertRaises(Exception, msg=str(bad)):
                otl._status_list(bad)
        self.assertEqual(otl._status_list("400,422"), [400, 422])

    def test_new_fields_pass_collection_gate(self):
        """新增字段（class_override/invalid_input_note/expected_statuses）不得触发采集门禁。"""
        doc = collect_doc(requests=[{"method": "POST", "url": "https://t.example/api",
                                     "status": 500, "ok": False, "at": 1}])
        record, _ = otl.convert(doc, "ACT-D9", "TC-D", "https://t.example/f",
                                "e.png", "expected-4xx", invalid_input=True,
                                expected_statuses=[400], whitelist_reason="字段校验")
        self.assertEqual(pg.scan_collection_records([record]), [])


if __name__ == "__main__":
    unittest.main()