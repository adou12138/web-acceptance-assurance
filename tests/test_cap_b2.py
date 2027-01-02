# -*- coding: utf-8 -*-
"""LH-CAPABILITY-01 B2：从真实只读历史轨迹归纳动作序列数据建议（不执行、不晋级）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hybrid_template_store as ts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

SCRIPT = SCRIPTS / "hybrid_template_store.py"
PROJECT = "proj-b2"
ENV = "test"
VERSION = "v1"
BASE = "http://127.0.0.1:7901"
OTHER_BASE = "http://127.0.0.1:7902"
REQ = "docs/requirements/B2.md#linked-target"


class _FakeOldDriver:
    def __init__(self, *, qid="Q-1002", label="关联目标", target="项目乙", broken=False):
        self.qid = qid
        self.label = label
        self.target = target
        self.broken = broken
        self._in_detail = False

    def open_list(self):
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self._in_detail = True
        return 200

    def snapshot(self):
        if not self._in_detail:
            return {
                "route": "/questionnaires", "page_marker": "questionnaire_list",
                "object_id": None, "detail_fields": [],
                "list_rows": [
                    {"id": "Q-1001", "name": "同名问卷", "status": "已发布", "open_id": "Q-1001",
                     "link_same_origin": True, "link_path": "/questionnaires/Q-1001",
                     "link_has_query": False},
                    {"id": self.qid, "name": "同名问卷", "status": "已发布", "open_id": self.qid,
                     "link_same_origin": True, "link_path": f"/questionnaires/{self.qid}",
                     "link_has_query": False},
                ],
            }
        fields = [{"label": "问卷名称", "value": "同名问卷"}]
        if not self.broken:
            fields.append({"label": self.label, "value": self.target})
        return {
            "route": f"/questionnaires/{self.qid}", "page_marker": "questionnaire_detail",
            "object_id": self.qid, "list_rows": [], "detail_fields": fields,
        }

    def policy_summary(self):
        return {"off_origin_attempts_blocked": 0, "persistent_profile": False}

    def close(self):
        return None


class _FakeStatusDriver:
    def __init__(self, *, qid="Q-1002", status="已发布"):
        self.qid = qid
        self.status = status
        self._in_detail = False

    def open_list(self):
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self._in_detail = True
        return 200

    def snapshot(self):
        if not self._in_detail:
            return {
                "route": "/questionnaires", "page_marker": "questionnaire_list",
                "object_id": None, "detail_fields": [],
                "list_rows": [{
                    "id": self.qid, "name": "目标问卷", "status": self.status,
                    "status_present": True, "status_lossless": True,
                    "status_cleaned": False, "status_truncated": False,
                    "open_id": self.qid, "link_same_origin": True,
                    "link_path": f"/questionnaires/{self.qid}", "link_has_query": False,
                }],
            }
        return {
            "route": f"/questionnaires/{self.qid}", "page_marker": "questionnaire_detail",
            "object_id": self.qid, "list_rows": [],
            "detail_fields": [
                {"label": "问卷名称", "value": "目标问卷",
                 "value_lossless": True, "value_cleaned": False, "value_truncated": False},
                {"label": "状态", "value": self.status,
                 "value_lossless": True, "value_cleaned": False, "value_truncated": False},
            ],
        }

    def policy_summary(self):
        return {"off_origin_attempts_blocked": 0, "persistent_profile": False}

    def close(self):
        return None


class B2HistorySuggestionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cap-b2-")
        self.root = Path(self.tmp.name)
        self.store = self.root / "store.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _factory(self, **kwargs):
        def factory(_config):
            return _FakeOldDriver(**kwargs)
        return factory

    def _status_factory(self, **kwargs):
        def factory(_config):
            return _FakeStatusDriver(**kwargs)
        return factory

    def _explore(self, name="disc", *, qid="Q-1002", run_id="RUN-D1", round_id="R-D1",
                 project=PROJECT, version=VERSION, workflow=rw.WORKFLOW_ID, **kwargs):
        factory = (self._status_factory(**kwargs) if workflow == rw.STATUS_WORKFLOW_ID
                   else self._factory(qid=qid, **kwargs))
        result = ts.run_with_assets(
            self.store, project=project, environment=ENV, version=version,
            base_url=BASE, questionnaire_id=qid, target_label=kwargs.get("label", "关联目标"),
            run_id=run_id, round_id=round_id, out_dir=self.root / name,
            workflow_id=workflow, driver_factory=factory,
        )
        return result

    def _verify_old(self, name="verify", *, qid="Q-1002", run_id="RUN-V1", round_id="R-V1",
                    project=PROJECT, version=VERSION, label="关联目标", **kwargs):
        return ts.verify_template(
            self.store, project=project, environment=ENV, version=version,
            base_url=BASE, questionnaire_id=qid, target_label=label,
            run_id=run_id, round_id=round_id, out_dir=self.root / name,
            requirement_source=REQ, expected_target="项目乙",
            driver_factory=self._factory(qid=qid, label=label, **kwargs),
        )

    def _make_trace(self, name, *, qid="Q-1009", label="关联目标", target="项目乙",
                    base_url=BASE, run_id="RUN-X1", round_id="R-X1",
                    workflow=rw.WORKFLOW_ID, **kwargs):
        out = self.root / name
        factory = (self._status_factory(qid=qid, **kwargs) if workflow == rw.STATUS_WORKFLOW_ID
                   else self._factory(qid=qid, label=label, target=target, **kwargs))
        rw.run_workflow(
            workflow_id=workflow, base_url=base_url, questionnaire_id=qid,
            target_label=label, run_id=run_id, round_id=round_id,
            out_dir=out, driver_factory=factory,
        )
        return out

    def _suggest(self, **kwargs):
        params = {"project": PROJECT, "environment": ENV, "version": VERSION,
                  "workflow_id": rw.WORKFLOW_ID}
        params.update(kwargs)
        return ts.suggest_history_sequences(self.store, **params)

    def _prepare_verified_old(self):
        self._explore()
        verified = self._verify_old()
        self.assertTrue(verified["promoted"])
        self.assertEqual(verified["template_status"], "verified")

    def test_independent_runs_and_parameter_changes_keep_fixed_operation_separate(self):
        self._prepare_verified_old()
        q1009 = self._make_trace("hist-q1009", qid="Q-1009", run_id="RUN-H1", round_id="R-H1")
        q1010 = self._make_trace("hist-q1010", qid="Q-1010", label="其他标签", target="项目丙",
                                 run_id="RUN-H2", round_id="R-H2")
        before = self.store.read_bytes()
        result = self._suggest(extra_trace_dirs=[q1009, q1010])
        self.assertEqual(self.store.read_bytes(), before)
        self.assertTrue(result["read_only"])
        self.assertFalse(result["store_modified"])
        self.assertFalse(result["executed"])
        self.assertFalse(result["auto_promoted"])
        self.assertEqual(result["summary"]["covered_template_count"], 1)
        self.assertEqual(result["summary"]["needs_review_count"], 0)
        sug = result["suggestions"][0]
        self.assertTrue(sug["covered_by_template"])
        self.assertFalse(sug["needs_review"])
        self.assertEqual(sug["coverage_status"], "covered_by_template")
        self.assertEqual(sug["hit_count"], 4)
        self.assertEqual(sug["independent_run_count"], 4)
        self.assertEqual(sug["distinct_object_count"], 3)
        self.assertEqual(sug["object_parameters"]["questionnaire_id"],
                         ["Q-1002", "Q-1009", "Q-1010"])
        self.assertEqual(sug["object_parameters"]["target_label"], ["关联目标", "其他标签"])
        fixed_text = json.dumps(sug["fixed_operation"], ensure_ascii=False)
        self.assertNotIn("Q-1002", fixed_text)
        self.assertNotIn("关联目标", fixed_text)
        self.assertNotIn("项目乙", fixed_text)
        self.assertEqual(sug["status"], "suggestion_only")
        self.assertFalse(sug["auto_execute"])
        self.assertFalse(sug["auto_promote"])

    def test_same_round_reuse_copied_records_do_not_increase_hits(self):
        self._prepare_verified_old()
        hit = ts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-HIT", round_id="R-HIT", out_dir=self.root / "hit",
            driver_factory=self._factory(qid="Q-1002", label="关联目标"),
        )
        self.assertTrue(hit["template_hit"])
        self.assertFalse(hit["template_invalidated"])
        baseline = self._suggest()
        self.assertEqual(baseline["suggestions"][0]["hit_count"], 3)
        reuse = ts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-HIT", round_id="R-HIT", out_dir=self.root / "reuse",
            driver_factory=self._factory(qid="Q-1002", label="关联目标"),
            reuse_trace_dir=self.root / "hit",
        )
        self.assertTrue(reuse["same_round_evidence"]["reused"])
        copied = self.root / "copied-hit"
        shutil.copytree(self.root / "hit", copied)
        store = json.loads(self.store.read_text(encoding="utf-8"))
        self.assertEqual(len(store["templates"][0]["hits"]), 1)
        result = self._suggest(extra_trace_dirs=[self.root / "hit", self.root / "reuse", copied])
        sug = result["suggestions"][0]
        self.assertEqual(sug["hit_count"], 3)
        self.assertEqual(sug["independent_run_count"], 3)
        self.assertGreaterEqual(result["summary"]["duplicate_count"], 3)
        reasons = {reason for item in result["duplicates"] for reason in item["reasons"]}
        self.assertIn("same_round_duplicate", reasons)
        self.assertIn("copied_record_duplicate", reasons)

    def test_invalidated_template_does_not_count_history_or_new_trace(self):
        self._prepare_verified_old()
        valid_extra = self._make_trace("hist-valid", qid="Q-1009", run_id="RUN-H9", round_id="R-H9")
        broken = ts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-BAD", round_id="R-BAD", out_dir=self.root / "bad",
            driver_factory=self._factory(qid="Q-1002", label="关联目标", broken=True),
        )
        self.assertTrue(broken["template_invalidated"])
        self.assertEqual(broken["template_status_after"], "disabled")
        before = self.store.read_bytes()
        result = self._suggest(extra_trace_dirs=[valid_extra])
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(result["template_status"], "disabled")
        self.assertEqual(result["suggestions"], [])
        self.assertEqual(result["summary"]["hit_count"], 0)
        self.assertTrue(any(item["reason"] == "template_disabled" for item in result["excluded"]))

    def test_evidence_mismatch_unknown_write_and_cross_binding_excluded(self):
        self._prepare_verified_old()
        baseline = self._suggest()
        self.assertEqual(baseline["summary"]["hit_count"], 2)

        valid = self._make_trace("hist-valid", qid="Q-1009", run_id="RUN-H1", round_id="R-H1")
        tampered = self.root / "hist-tampered"
        shutil.copytree(valid, tampered)
        snap = tampered / "evidence" / "04-read-linked-target.txt"
        snap.write_text(snap.read_text(encoding="utf-8") + "tampered\n", encoding="utf-8")

        unknown_write = self.root / "hist-unknown-write"
        shutil.copytree(valid, unknown_write)
        trace_path = unknown_write / "trace.json"
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        trace["steps"][0]["requires_write"] = True
        trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")

        known_write = self.root / "hist-known-write"
        shutil.copytree(valid, known_write)
        trace_path = known_write / "trace.json"
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        trace["steps"][1]["action_kind"] = "write"
        trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")

        other = self._explore(name="other-project", qid="Q-2001", run_id="RUN-O1",
                              round_id="R-O1", project="proj-other")
        self.assertEqual(other["run_status"], "ok")

        result = self._suggest(extra_trace_dirs=[tampered, unknown_write, known_write])
        self.assertEqual(result["summary"]["hit_count"], 2)
        self.assertEqual(result["suggestions"][0]["hit_count"], 2)
        self.assertGreaterEqual(result["other_binding_template_count"], 1)
        reasons = [item["reason"] for item in result["excluded"]]
        self.assertIn("evidence_inconsistent", reasons)
        self.assertGreaterEqual(reasons.count("write_or_unknown_action"), 2)
        self.assertEqual({item["reason"] for item in result["excluded"]
                          if item["reason"] in ("evidence_inconsistent", "write_or_unknown_action")},
                         {"evidence_inconsistent", "write_or_unknown_action"})

    def test_new_parameter_combination_and_cross_source_need_review(self):
        self._prepare_verified_old()
        valid = self._make_trace("hist-valid", qid="Q-1009", run_id="RUN-H1", round_id="R-H1")
        new_combo = self.root / "hist-new-combo"
        shutil.copytree(valid, new_combo)
        trace_path = new_combo / "trace.json"
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        trace["run_id"] = "RUN-NC"
        trace["round_id"] = "R-NC"
        trace["workflow"]["parameters"]["view_mode"] = "full"
        trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
        other_source = self._make_trace("hist-other-source", qid="Q-1010", run_id="RUN-H2",
                                        round_id="R-H2", base_url=OTHER_BASE, target="项目丁")

        result = self._suggest(extra_trace_dirs=[valid, new_combo, other_source])
        covered = [item for item in result["suggestions"] if item["covered_by_template"]]
        review = [item for item in result["suggestions"] if item["needs_review"]]
        self.assertEqual(len(covered), 1)
        self.assertEqual(covered[0]["hit_count"], 3)
        self.assertEqual(len(review), 2)
        for item in review:
            self.assertEqual(item["hit_count"], 0)
            self.assertEqual(item["independent_run_count"], 1)
            self.assertEqual(item["coverage_status"], "needs_review")
            self.assertFalse(item["auto_execute"])
            self.assertFalse(item["auto_promote"])
        combo = next(item for item in review if "parameter_combination_not_covered"
                     in item["review_reasons"])
        self.assertEqual(combo["uncovered_parameter_names"], ["view_mode"])
        self.assertEqual(combo["fixed_operation"]["declared_parameters"],
                         ["questionnaire_id", "target_label"])
        self.assertNotIn("view_mode", json.dumps(combo["object_parameters"], ensure_ascii=False))
        source = next(item for item in review if "source_origin_not_covered" in item["review_reasons"])
        self.assertNotEqual(source["source_origin_sha256"], covered[0]["source_origin_sha256"])
        self.assertEqual(result["summary"]["hit_count"], 3)

    def test_status_workflow_changed_object_covered_and_cli_is_read_only(self):
        self._explore(name="status-disc", workflow=rw.STATUS_WORKFLOW_ID, run_id="RUN-SD",
                      round_id="R-SD")
        verified = ts.verify_template(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-SV", round_id="R-SV", out_dir=self.root / "status-verify",
            requirement_source="docs/requirements/B2.md#status",
            expected_status={"list_status": "已发布", "detail_status": "已发布"},
            workflow_id=rw.STATUS_WORKFLOW_ID,
            driver_factory=self._status_factory(qid="Q-1002"),
        )
        self.assertTrue(verified["promoted"])
        extra = self._make_trace("status-q1003", workflow=rw.STATUS_WORKFLOW_ID,
                                 qid="Q-1003", run_id="RUN-SX", round_id="R-SX")
        before = self.store.read_bytes()
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "suggest", "--store", str(self.store),
             "--project", PROJECT, "--environment", ENV, "--version", VERSION,
             "--workflow", rw.STATUS_WORKFLOW_ID, "--trace-dir", str(extra)],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
            cwd=str(ROOT), env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.store.read_bytes(), before)
        result = json.loads(proc.stdout)
        self.assertEqual(result["schema"], ts.SUGGESTION_SCHEMA)
        self.assertFalse(result["store_modified"])
        sug = result["suggestions"][0]
        self.assertTrue(sug["covered_by_template"])
        self.assertEqual(sug["hit_count"], 3)
        self.assertEqual(sug["object_parameters"], {"questionnaire_id": ["Q-1002", "Q-1003"]})
        self.assertEqual(sug["fixed_operation"]["declared_parameters"], ["questionnaire_id"])
        self.assertEqual(sug["status"], "suggestion_only")

    def test_cli_rejects_unknown_binding_without_writing_store(self):
        self._prepare_verified_old()
        before = self.store.read_bytes()
        result = ts.suggest_history_sequences(
            self.store, project="proj-missing", environment=ENV, version=VERSION,
        )
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(result["suggestions"], [])
        self.assertEqual(result["summary"]["hit_count"], 0)
        self.assertGreaterEqual(result["other_binding_template_count"], 1)


if __name__ == "__main__":
    unittest.main()
