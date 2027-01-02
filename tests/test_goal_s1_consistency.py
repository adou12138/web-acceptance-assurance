"""LH-GOAL-REVIEW S1：原始末步证据、请求、摘要与步骤状态一致性共享判据。

覆盖：
- 两通道（local-playwright / ego-browser）同结构临时证据；
- 正常对照、业务预期不一致（requirement_conflict）、摘要对象/字段/值三类矛盾；
- audit / verify / 命中任一路径都不得在矛盾时通过，且原始冲突与业务预期不一致可区分；
- 清洗/截断、重复字段、空值、歧义不放行；证据不足不晋级；
- 兼容无歧义旧证据、字段值含等号不误拆；
- 来源仅提供标识时不声称已核实需求原文。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import hybrid_entry as he  # noqa: E402
import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

CHANNELS = ("local-playwright", "ego-browser")
REQ = "docs/requirements/REQ-1002.md#linked-target"


class _Driver:
    """S3 driver 协议测试替身；value_lossless 模拟驱动采集时是否发生清洗/截断。"""

    def __init__(self, *, qid="Q-1002", target="项目乙", extra_fields=(),
                 value_lossless=True, target_label="关联目标"):
        self.qid = qid
        self.target = target
        self.extra_fields = list(extra_fields)
        self.value_lossless = value_lossless
        self.target_label = target_label
        self._in_detail = False

    def open_list(self):
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self._in_detail = True
        return 200

    def snapshot(self):
        if not self._in_detail:
            rows = [
                {"id": "Q-1001", "name": "同名问卷", "status": "已发布", "open_id": "Q-1001",
                 "link_same_origin": True, "link_path": "/questionnaires/Q-1001",
                 "link_has_query": False},
                {"id": self.qid, "name": "同名问卷", "status": "已发布", "open_id": self.qid,
                 "link_same_origin": True, "link_path": f"/questionnaires/{self.qid}",
                 "link_has_query": False},
            ]
            return {"route": "/questionnaires", "page_marker": "questionnaire_list",
                    "object_id": None, "list_rows": rows, "detail_fields": []}
        fields = [{"label": "问卷名称", "value": "同名问卷"},
                  {"label": self.target_label, "value": self.target}]
        fields.extend(dict(item) for item in self.extra_fields)
        for field in fields:
            if "value_lossless" not in field:
                field["value_lossless"] = self.value_lossless
        return {"route": f"/questionnaires/{self.qid}", "page_marker": "questionnaire_detail",
                "object_id": self.qid, "list_rows": [], "detail_fields": fields}

    def policy_summary(self):
        return {"off_origin_attempts_blocked": 0, "persistent_profile": False}

    def close(self):
        return None


def _factory(**kwargs):
    return lambda _config: _Driver(**kwargs)


def _write_trace(root: Path, trace: dict):
    path = root / "trace.json"
    path.write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _rewrite_last_snapshot(root: Path, trace: dict, new_lines):
    """替换末步脱敏快照并同步窗口/trace 元数据，使指纹核验通过，仅考验语义一致性。"""
    step = trace["steps"][-1]
    ev = step["evidence"]
    raw = ("\n".join(new_lines) + "\n").encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    (root / ev["snapshot_ref"]).write_bytes(raw)
    win_path = root / ev["window_ref"]
    win = json.loads(win_path.read_text(encoding="utf-8-sig"))
    win["snapshot"]["sha256"] = sha
    win["snapshot"]["input_bytes"] = len(raw)
    win["output_bytes"] = len(raw)
    win_path.write_text(json.dumps(win, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ev["snapshot_sha256"] = sha
    ev["input_bytes"] = len(raw)
    ev["output_bytes"] = len(raw)


def _patched_workflow(mutator):
    real = rw.run_workflow

    def wrapped(**kwargs):
        trace = real(**kwargs)
        root = Path(kwargs["out_dir"])
        current = json.loads((root / "trace.json").read_text(encoding="utf-8"))
        mutator(root, current)
        _write_trace(root, current)
        return current

    return mock.patch.object(rw, "run_workflow", side_effect=wrapped)


class ConsistencyTestsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-goal-s1-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self._seq = 0

    def new_dir(self, name):
        self._seq += 1
        return self.root / f"{self._seq:02d}-{name}"

    def collect(self, channel="local-playwright", out_name="base", **driver_kwargs):
        out = self.new_dir(out_name)
        trace = rw.run_workflow(
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id=f"RUN-{out_name}", round_id=f"R-{out_name}",
            out_dir=out, driver_factory=_factory(**driver_kwargs),
            browser_channel=channel,
        )
        self.assertEqual(trace["status"], "ok")
        return out, trace

    def copy_mutated(self, base_dir, name, mutator):
        target = self.new_dir(name)
        shutil.copytree(base_dir, target)
        path = target / "trace.json"
        trace = json.loads(path.read_text(encoding="utf-8"))
        mutator(trace)
        _write_trace(target, trace)
        return target

    def candidate_store(self):
        store_dir = self.new_dir("store")
        store_dir.mkdir(parents=True, exist_ok=True)
        store = store_dir / "store.json"
        ts_result = hts.run_with_assets(
            store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-DISC", round_id="R-DISC", out_dir=self.new_dir("discover"),
            driver_factory=_factory(),
        )
        self.assertTrue(ts_result["candidate"]["created"])
        return store

    def verified_store(self, channel="local-playwright"):
        store = self.candidate_store()
        result = hts.verify_template(
            store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-VER", round_id="R-VER", out_dir=self.new_dir("verify-setup"),
            requirement_source=REQ, expected_target="项目乙",
            driver_factory=_factory(), browser_channel=channel,
        )
        self.assertTrue(result["promoted"])
        return store


class SummaryEvidenceConsistencyTests(ConsistencyTestsBase):
    def test_normal_controls_two_channels(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel):
                base, trace = self.collect(channel=channel, out_name=f"ok-{channel}")
                self.assertEqual(trace["browser_channel"], channel)
                self.assertEqual(trace["steps"][-1]["observation"]["driver_value_lossless"], True)
                passed = he.adjudicate_trace(
                    base, questionnaire_id="Q-1002",
                    requirement_source=REQ, expected_target="项目乙",
                )
                self.assertEqual(passed["verdict"], "passed")
                self.assertEqual(passed["reason"], "independent_expectation_matched")
                self.assertFalse(passed["handoff_to_ai"])
                self.assertEqual(passed["observed"]["linked_target"], "项目乙")
                self.assertEqual(passed["consistency"]["status"], "consistent")
                self.assertFalse(passed["requirement_source_verified"])
                self.assertIn("标识", passed["note"])

                conflict = he.adjudicate_trace(
                    base, questionnaire_id="Q-1002",
                    requirement_source=REQ, expected_target="项目甲",
                )
                self.assertEqual(conflict["verdict"], "conflict")
                self.assertEqual(conflict["reason"], "requirement_conflict")
                self.assertTrue(conflict["handoff_to_ai"])
                self.assertEqual(conflict["observed"]["linked_target"], "项目乙")

                store = self.candidate_store()
                verify_ok = hts.verify_template(
                    store, project="proj-a", environment="test", version="v1",
                    base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                    target_label="关联目标", run_id="RUN-VOK", round_id="R-VOK",
                    out_dir=self.new_dir("verify-ok"), requirement_source=REQ,
                    expected_target="项目乙", driver_factory=_factory(), browser_channel=channel,
                )
                self.assertTrue(verify_ok["promoted"])
                self.assertEqual(verify_ok["verdict"], "passed")
                self.assertEqual(verify_ok["consistency"]["status"], "consistent")
                self.assertFalse(verify_ok["requirement_source_verified"])

                store2 = self.candidate_store()
                verify_conflict = hts.verify_template(
                    store2, project="proj-a", environment="test", version="v1",
                    base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                    target_label="关联目标", run_id="RUN-VCF", round_id="R-VCF",
                    out_dir=self.new_dir("verify-conflict"), requirement_source=REQ,
                    expected_target="项目甲", driver_factory=_factory(), browser_channel=channel,
                )
                self.assertFalse(verify_conflict["promoted"])
                self.assertEqual(verify_conflict["verdict"], "conflict")
                self.assertEqual(verify_conflict["reason"], "requirement_conflict")

                hit = hts.run_with_assets(
                    self.verified_store(channel=channel), project="proj-a", environment="test",
                    version="v1", base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                    target_label="关联目标", run_id="RUN-HOK", round_id="R-HOK",
                    out_dir=self.new_dir("hit-ok"), driver_factory=_factory(),
                    browser_channel=channel,
                )
                self.assertTrue(hit["template_hit"])
                self.assertFalse(hit["template_invalidated"])
                self.assertEqual(hit["consistency"]["status"], "consistent")

    def test_three_summary_errors_blocked_in_audit_verify_and_hit_both_channels(self):
        def rename_field(_root, trace):
            trace["result"]["target"] = trace["result"].pop("linked_target")

        variants = {
            "result-object": lambda _root, trace: trace["result"].update({"questionnaire_id": "Q-9999"}),
            "result-field": rename_field,
            "result-value": lambda _root, trace: trace["result"].update({"linked_target": "项目甲"}),
        }
        expected_reason_part = {
            "result-object": "result_object_mismatch",
            "result-field": "result_field_mismatch",
            "result-value": "result_value_mismatch",
        }
        for channel in CHANNELS:
            base, _ = self.collect(channel=channel, out_name=f"base-{channel}")
            for name, mutator in variants.items():
                with self.subTest(channel=channel, variant=name):
                    bad = self.copy_mutated(base, f"{name}-{channel}", lambda t, m=mutator: m(None, t))

                    audit = he.adjudicate_trace(
                        bad, questionnaire_id="Q-1002",
                        requirement_source=REQ, expected_target="项目乙",
                    )
                    self.assertTrue(audit["performed"])
                    self.assertEqual(audit["verdict"], "conflict")
                    self.assertEqual(audit["reason"], "result_evidence_contradiction")
                    self.assertTrue(audit["handoff_to_ai"])
                    self.assertEqual(audit["consistency"]["status"], "contradiction")
                    self.assertIn(expected_reason_part[name], audit["consistency"]["reasons"])
                    # 观测值取原始证据而非被篡改摘要。
                    self.assertEqual(audit["observed"]["linked_target"], "项目乙")
                    # 即使预期值恰好等于被篡改摘要值也不得通过。
                    audit_same = he.adjudicate_trace(
                        bad, questionnaire_id="Q-1002",
                        requirement_source=REQ,
                        expected_target=("项目甲" if name == "result-value" else "项目乙"),
                    )
                    self.assertEqual(audit_same["verdict"], "conflict")
                    self.assertEqual(audit_same["reason"], "result_evidence_contradiction")

                    store = self.candidate_store()
                    with _patched_workflow(mutator):
                        verify = hts.verify_template(
                            store, project="proj-a", environment="test", version="v1",
                            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                            target_label="关联目标", run_id=f"RUN-V-{name}", round_id=f"R-V-{name}",
                            out_dir=self.new_dir("verify-bad"), requirement_source=REQ,
                            expected_target="项目乙", driver_factory=_factory(),
                            browser_channel=channel,
                        )
                    self.assertFalse(verify["promoted"])
                    self.assertEqual(verify["verdict"], "conflict")
                    self.assertEqual(verify["reason"], "result_evidence_contradiction")
                    self.assertNotEqual(verify["reason"], "requirement_conflict")
                    self.assertIn(expected_reason_part[name], verify["consistency"]["reasons"])
                    self.assertEqual(
                        json.loads(store.read_text(encoding="utf-8"))["templates"][0]["status"],
                        "candidate",
                    )

                    hit_store = self.verified_store(channel=channel)
                    with _patched_workflow(mutator):
                        hit = hts.run_with_assets(
                            hit_store, project="proj-a", environment="test", version="v1",
                            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                            target_label="关联目标", run_id=f"RUN-H-{name}", round_id=f"R-H-{name}",
                            out_dir=self.new_dir("hit-bad"), driver_factory=_factory(),
                            browser_channel=channel,
                        )
                    self.assertTrue(hit["template_hit"])
                    self.assertTrue(hit["template_invalidated"])
                    self.assertEqual(hit["template_status_after"], "disabled")
                    self.assertEqual(hit["reason"], "result_evidence_contradiction")
                    self.assertEqual(hit["consistency"]["status"], "contradiction")
                    tpl = json.loads(hit_store.read_text(encoding="utf-8"))["templates"][0]
                    self.assertEqual(tpl["status"], "disabled")
                    self.assertEqual(tpl["first_failure"]["reason"], "result_evidence_contradiction")
                    self.assertEqual(tpl["first_failure"]["run_id"], f"RUN-H-{name}")

    def test_duplicate_evidence_never_promotes(self):
        store = self.candidate_store()
        dup = hts.verify_template(
            store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-DISC", round_id="R-DISC", out_dir=self.new_dir("verify-dup"),
            requirement_source=REQ, expected_target="项目乙", driver_factory=_factory(),
        )
        self.assertFalse(dup["promoted"])
        self.assertEqual(dup["verdict"], "duplicate_evidence")
        self.assertEqual(
            json.loads(store.read_text(encoding="utf-8"))["templates"][0]["status"], "candidate",
        )

    def test_legacy_unambiguous_evidence_still_passes_and_equals_not_split(self):
        base, _ = self.collect(out_name="equals", target="项目=乙=丙")
        # 含等号字段值不误拆。
        passed = he.adjudicate_trace(
            base, questionnaire_id="Q-1002", requirement_source=REQ, expected_target="项目=乙=丙",
        )
        self.assertEqual(passed["verdict"], "passed")
        raw = (base / "evidence" / "04-read-linked-target.txt").read_text(encoding="utf-8")
        self.assertIn("field=关联目标=项目=乙=丙", raw)

        legacy = self.new_dir("legacy")
        shutil.copytree(base, legacy)
        path = legacy / "trace.json"
        trace = json.loads(path.read_text(encoding="utf-8"))
        for step in trace["steps"]:
            step.pop("observation", None)
        _write_trace(legacy, trace)
        legacy_pass = he.adjudicate_trace(
            legacy, questionnaire_id="Q-1002", requirement_source=REQ, expected_target="项目=乙=丙",
        )
        self.assertEqual(legacy_pass["verdict"], "passed")
        self.assertEqual(legacy_pass["observed"]["linked_target"], "项目=乙=丙")

    def test_lossy_cleaned_truncated_evidence_is_insufficient(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel):
                lossy, _ = self.collect(channel=channel, out_name=f"lossy-{channel}",
                                        target="项目乙", value_lossless=False)
                audit = he.adjudicate_trace(
                    lossy, questionnaire_id="Q-1002", requirement_source=REQ, expected_target="项目乙",
                )
                self.assertTrue(audit["performed"])
                self.assertEqual(audit["verdict"], "unknown")
                self.assertEqual(audit["reason"], "evidence_insufficient")
                self.assertTrue(audit["handoff_to_ai"])
                self.assertIn("evidence_value_lossy", audit["consistency"]["reasons"])

                store = self.candidate_store()
                verify = hts.verify_template(
                    store, project="proj-a", environment="test", version="v1",
                    base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                    target_label="关联目标", run_id="RUN-VL", round_id="R-VL",
                    out_dir=self.new_dir("verify-lossy"), requirement_source=REQ,
                    expected_target="项目乙", driver_factory=_factory(value_lossless=False),
                    browser_channel=channel,
                )
                self.assertFalse(verify["promoted"])
                self.assertEqual(verify["verdict"], "unknown")
                self.assertEqual(verify["reason"], "evidence_insufficient")
                self.assertEqual(
                    json.loads(store.read_text(encoding="utf-8"))["templates"][0]["status"],
                    "candidate",
                )

                hit_store = self.verified_store(channel=channel)
                hit = hts.run_with_assets(
                    hit_store, project="proj-a", environment="test", version="v1",
                    base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                    target_label="关联目标", run_id="RUN-HL", round_id="R-HL",
                    out_dir=self.new_dir("hit-lossy"),
                    driver_factory=_factory(value_lossless=False), browser_channel=channel,
                )
                self.assertTrue(hit["template_invalidated"])
                self.assertEqual(hit["reason"], "evidence_insufficient")
                tpl = json.loads(hit_store.read_text(encoding="utf-8"))["templates"][0]
                self.assertEqual(tpl["status"], "disabled")
                self.assertEqual(tpl["first_failure"]["reason"], "evidence_insufficient")

    def test_duplicate_empty_ambiguous_and_truncated_raw_lines_not_pass(self):
        base, _ = self.collect(out_name="raw-base")
        prefix = [
            "page=questionnaire_detail",
            "route=/questionnaires/Q-1002",
            "object_id=Q-1002",
            "requested_label=关联目标",
        ]
        cases = {
            "duplicate-field": prefix + ["matched_field_count=2",
                                         "field=关联目标=项目乙", "field=关联目标=项目乙"],
            "count-mismatch": prefix + ["matched_field_count=1",
                                        "field=关联目标=项目乙", "field=关联目标=项目甲"],
            "empty-value": prefix + ["matched_field_count=1", "field=关联目标="],
            "legacy-truncated": prefix + ["matched_field_count=1", "field=关联目标=项目乙…"],
            "legacy-sanitized": prefix + ["matched_field_count=1",
                                          "field=关联目标=[redacted-email]"],
        }
        for name, lines in cases.items():
            with self.subTest(case=name):
                bad = self.new_dir(f"raw-{name}")
                shutil.copytree(base, bad)
                trace = json.loads((bad / "trace.json").read_text(encoding="utf-8"))
                for step in trace["steps"]:
                    step.pop("observation", None)
                _rewrite_last_snapshot(bad, trace, lines)
                _write_trace(bad, trace)
                # 指纹仍可核，但语义一致性不足，不得放行。
                validated = hts.validate_trace_evidence(trace, bad)
                self.assertIn("content_digest", validated)
                audit = he.adjudicate_trace(
                    bad, questionnaire_id="Q-1002", requirement_source=REQ, expected_target="项目乙",
                )
                self.assertEqual(audit["verdict"], "unknown", audit)
                self.assertEqual(audit["reason"], "evidence_insufficient")
                self.assertTrue(audit["handoff_to_ai"])

                store = self.candidate_store()
                template = json.loads(store.read_text(encoding="utf-8"))["templates"][0]
                decision = hts.evaluate_verification(
                    template, trace, bad, run_id=f"RUN-RAW-{name}", round_id=f"R-RAW-{name}",
                    questionnaire_id="Q-1002", target_label="关联目标",
                    requirement_source=REQ, expected_target="项目乙",
                )
                self.assertFalse(decision["promoted"])
                self.assertEqual(decision["verdict"], "unknown")
                self.assertEqual(decision["reason"], "evidence_insufficient")

    def test_raw_truncation_on_hit_disables_and_preserves_first_failure(self):
        store = self.verified_store()

        def truncate(root, trace):
            lines = [
                "page=questionnaire_detail",
                "route=/questionnaires/Q-1002",
                "object_id=Q-1002",
                "requested_label=关联目标",
                "matched_field_count=1",
                "field=关联目标=项目乙…",
            ]
            for step in trace["steps"]:
                step.pop("observation", None)
            _rewrite_last_snapshot(root, trace, lines)

        with _patched_workflow(truncate):
            hit = hts.run_with_assets(
                store, project="proj-a", environment="test", version="v1",
                base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                target_label="关联目标", run_id="RUN-HTR", round_id="R-HTR",
                out_dir=self.new_dir("hit-trunc"), driver_factory=_factory(),
            )
        self.assertTrue(hit["template_hit"])
        self.assertTrue(hit["template_invalidated"])
        self.assertEqual(hit["reason"], "evidence_insufficient")
        tpl = json.loads(store.read_text(encoding="utf-8"))["templates"][0]
        self.assertEqual(tpl["status"], "disabled")
        self.assertEqual(tpl["first_failure"]["reason"], "evidence_insufficient")
        self.assertEqual(tpl["first_failure"]["run_id"], "RUN-HTR")

    def test_duplicate_labeled_fields_at_collection_do_not_pass(self):
        out = self.new_dir("dup-labels")
        trace = rw.run_workflow(
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-DUPF", round_id="R-DUPF", out_dir=out,
            driver_factory=_factory(extra_fields=[{"label": "关联目标", "value": "项目乙"}]),
        )
        self.assertEqual(trace["status"], "handoff")
        self.assertEqual(trace["steps"][-1]["handoff"]["reason_codes"], ["target_ambiguous"])
        audit = he.adjudicate_trace(
            out, questionnaire_id="Q-1002", requirement_source=REQ, expected_target="项目乙",
        )
        self.assertNotEqual(audit["verdict"], "passed")
        self.assertTrue(audit["handoff_to_ai"])

    def test_ego_channel_snapshot_exposes_value_losslessness(self):
        import ego_browser_channel as ebc
        payload = {
            "route": "/questionnaires/Q-1002", "page_marker": "questionnaire_detail",
            "object_id": "Q-1002", "list_rows": [],
            "detail_fields": [
                {"label": "关联目标", "value": "a@example.com"},
                {"label": "其他", "value": "项目乙"},
                {"label": "长值", "value": "A" * 301},
            ],
        }
        stdout = ("__LH_CHANNEL_RESULT__" + json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

        def runner(_args, _timeout):
            return ebc.CommandResult(returncode=0, stdout=stdout, stderr=b"")

        driver = ebc.EgoBrowserDriver(
            rw.DriverConfig(base_url="http://127.0.0.1:9", timeout_ms=1000),
            cli_path="C:/fake/ego-browser.exe", runner=runner,
        )
        scene = driver.snapshot()
        fields = scene["detail_fields"]
        self.assertEqual(fields[0]["value"], "[redacted-email]")
        self.assertFalse(fields[0]["value_lossless"])
        self.assertTrue(fields[1]["value_lossless"])
        self.assertTrue(fields[2]["value"].endswith("…"))
        self.assertFalse(fields[2]["value_lossless"])
        self.assertTrue(fields[2]["value_truncated"])


if __name__ == "__main__":
    unittest.main()
