# -*- coding: utf-8 -*-
"""LH-GOAL-REVIEW S7b：同轮证据复用边界（可信命中、来源站点、完整参数、安全复制）。

全部使用本地 127.0.0.1 假地址与内存驱动替身，不启动浏览器、不访问真实网站。
双通道真实零导航正例保留在 `tests.test_goal_s7_status_assets`。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hybrid_template_store as hts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

STATUS = rw.STATUS_WORKFLOW_ID
OLD = rw.WORKFLOW_ID
PROJECT = "s7b-proj"
ENV = "local"
VERSION = "v1"
BASE = "http://127.0.0.1:7901"
OTHER_BASE = "http://127.0.0.1:7902"
REQ = "docs/requirements/S7B.md#status"
EXPECTED = {"outcome": "consistent", "list_status": "已发布", "detail_status": "已发布"}


class _FakeStatusDriver:
    """最小状态工作流驱动替身：真实协议字段，不发起任何页面/网络操作。"""

    def __init__(self, qid="Q-1002", status="已发布"):
        self.qid = qid
        self.status = status
        self.open_list_calls = 0
        self.open_detail_calls = []
        self.snapshot_calls = 0
        self._in_detail = False

    def open_list(self):
        self.open_list_calls += 1
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self.open_detail_calls.append(questionnaire_id)
        self._in_detail = True
        return 200

    def snapshot(self):
        self.snapshot_calls += 1
        if not self._in_detail:
            return {
                "route": "/questionnaires",
                "page_marker": "questionnaire_list",
                "object_id": None,
                "detail_fields": [],
                "list_rows": [{
                    "id": self.qid,
                    "name": "目标问卷",
                    "status": self.status,
                    "status_present": True,
                    "status_lossless": True,
                    "status_cleaned": False,
                    "status_truncated": False,
                    "open_id": self.qid,
                    "link_same_origin": True,
                    "link_path": f"/questionnaires/{self.qid}",
                    "link_has_query": False,
                }],
            }
        return {
            "route": f"/questionnaires/{self.qid}",
            "page_marker": "questionnaire_detail",
            "object_id": self.qid,
            "list_rows": [],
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


class _FakeOldDriver:
    """旧关联目标工作流驱动替身：同时提供关联目标与自定义标签字段。"""

    def __init__(self, qid="Q-1002"):
        self.qid = qid
        self.open_list_calls = 0
        self.open_detail_calls = []
        self._in_detail = False

    def open_list(self):
        self.open_list_calls += 1
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self.open_detail_calls.append(questionnaire_id)
        self._in_detail = True
        return 200

    def snapshot(self):
        if not self._in_detail:
            return {
                "route": "/questionnaires",
                "page_marker": "questionnaire_list",
                "object_id": None,
                "detail_fields": [],
                "list_rows": [{
                    "id": self.qid,
                    "name": "目标问卷",
                    "status": "已发布",
                    "open_id": self.qid,
                    "link_same_origin": True,
                    "link_path": f"/questionnaires/{self.qid}",
                    "link_has_query": False,
                }],
            }
        fields = []
        for label in ("关联目标", "其他标签"):
            fields.append({
                "label": label, "value": "项目乙",
                "value_lossless": True, "value_cleaned": False, "value_truncated": False,
            })
        return {
            "route": f"/questionnaires/{self.qid}",
            "page_marker": "questionnaire_detail",
            "object_id": self.qid,
            "list_rows": [],
            "detail_fields": fields,
        }

    def policy_summary(self):
        return {"off_origin_attempts_blocked": 0, "persistent_profile": False}

    def close(self):
        return None


class S7bReuseBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="s7b-reuse-")
        self.root = Path(self.tmp.name)
        self.store = str(self.root / "templates.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _factory(self, driver_cls):
        created = []

        def factory(_config):
            driver = driver_cls()
            created.append(driver)
            return driver

        return factory, created

    def _boom_factory(self, calls):
        def factory(_config):
            calls.append("driver_created")
            raise AssertionError("拒绝复用时不得创建驱动或打开页面")
        return factory

    def _run_status(self, out_name, *, run_id, round_id, qid="Q-1002", base=BASE,
                   reuse=None, expected=None, verify=False):
        factory, created = self._factory(_FakeStatusDriver)
        kwargs = dict(
            project=PROJECT, environment=ENV, version=VERSION,
            questionnaire_id=qid, run_id=run_id, round_id=round_id,
            out_dir=self.root / out_name, base_url=base, workflow_id=STATUS,
            driver_factory=factory, browser_channel="local-playwright",
            target_label=rw.DEFAULT_TARGET_LABEL,
        )
        if verify:
            result = hts.verify_template(
                self.store, requirement_source=REQ, expected_status=expected or EXPECTED,
                **kwargs,
            )
        else:
            if reuse is not None:
                kwargs["reuse_trace_dir"] = str(reuse)
            result = hts.run_with_assets(self.store, **kwargs)
        return result, created

    def _build_verified_status_hit(self):
        self._run_status("explore", run_id="S7B-D1", round_id="S7B-DR1")
        verified, _ = self._run_status(
            "verify", run_id="S7B-V1", round_id="S7B-VR1", verify=True,
        )
        self.assertTrue(verified["promoted"])
        hit, created = self._run_status("hit", run_id="S7B-H1", round_id="S7B-HR1")
        self.assertEqual(hit["mode"], "template_hit")
        self.assertEqual(len(created), 1)
        return self.root / "hit"

    def _assert_rejected(self, call, out_name=None, expected_reason=None):
        calls = []
        with self.assertRaises(hts.TemplateInputError) as ctx:
            call(calls)
        self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
        self.assertEqual(calls, [], "拒绝复用不得创建驱动或打开页面")
        if expected_reason:
            self.assertIn(expected_reason, str(ctx.exception))
        if out_name is not None:
            self.assertFalse((self.root / out_name).exists(), "拒绝复用不得创建输出目录")
        return ctx.exception

    def test_positive_same_round_reuse_copies_only_verified_evidence_files(self):
        hit_out = self._build_verified_status_hit()
        # 正常命中目录中除了 trace/evidence/windows 还有成本与守卫文件，复用不得携带这些旁路产物。
        self.assertTrue((hit_out / "execution-guard.json").is_file())
        self.assertTrue((hit_out / "cost-records.jsonl").is_file())
        out = self.root / "reuse-ok"
        calls = []
        with self.assertRaises(hts.TemplateInputError):
            # 先验证拒绝路径零驱动：用错误的 round 调用。
            hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=BASE, questionnaire_id="Q-1002",
                run_id="S7B-H1", round_id="S7B-HR9", out_dir=self.root / "reuse-bad",
                workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(hit_out),
            )
        self.assertEqual(calls, [])
        result = hts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002",
            run_id="S7B-H1", round_id="S7B-HR1", out_dir=out,
            workflow_id=STATUS, driver_factory=self._boom_factory(calls),
            reuse_trace_dir=str(hit_out),
        )
        self.assertEqual(calls, [], "同轮复用不得创建驱动/打开页面")
        self.assertTrue(result["evidence_reused"])
        self.assertEqual(result["same_round_evidence"]["skipped_page_open_count"], 2)
        self.assertEqual(result["hit_savings"]["page_operations_executed"], 0)
        self.assertTrue((out / "trace.json").is_file())
        self.assertTrue((out / "status-report.json").is_file())
        for copied in ("execution-guard.json", "cost-records.jsonl",
                       "cost-phase-summary.json", "cost-summary.json"):
            self.assertFalse((out / copied).exists(), f"不应复制旁路文件 {copied}")
        self.assertEqual(
            sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()),
            sorted(["trace.json", "status-report.json"] + [
                p.relative_to(hit_out).as_posix()
                for p in (hit_out / "evidence").iterdir()
            ] + [
                p.relative_to(hit_out).as_posix()
                for p in (hit_out / "windows").iterdir()
            ]),
        )

    def test_unregistered_trace_is_rejected_even_if_valid_and_same_round_fields(self):
        hit_out = self._build_verified_status_hit()
        # 用独立复验轨迹（有效、同项目/环境/版本/操作/对象/通道，但从未登记为 hit）冒充同轮命中。
        verify_out = self.root / "verify"
        self.assertTrue((verify_out / "trace.json").is_file())
        calls = []
        with self.assertRaises(hts.TemplateInputError) as ctx:
            hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=BASE, questionnaire_id="Q-1002",
                run_id="S7B-V1", round_id="S7B-VR1", out_dir=self.root / "reuse-unregistered",
                workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(verify_out),
            )
        self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
        self.assertEqual(calls, [])

    def test_cross_source_site_is_rejected_without_new_page(self):
        hit_out = self._build_verified_status_hit()
        self._assert_rejected(
            lambda calls: hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=OTHER_BASE, questionnaire_id="Q-1002",
                run_id="S7B-H1", round_id="S7B-HR1", out_dir=self.root / "reuse-other-site",
                workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(hit_out),
            ),
            out_name="reuse-other-site",
            expected_reason="source_site",
        )

    def test_missing_source_site_binding_on_trace_is_rejected(self):
        hit_out = self._build_verified_status_hit()
        variant = self.root / "hit-no-site-binding"
        shutil.copytree(hit_out, variant)
        trace_path = variant / "trace.json"
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        trace.pop("source_origin_sha256", None)
        trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8", newline="\n")
        trace_sha = hashlib.sha256(trace_path.read_bytes()).hexdigest()
        evidence = hts.validate_trace_evidence(trace, variant)
        digest = hts._evidence_digest(trace["run_id"], trace["round_id"], trace_sha,
                                      evidence["content_digest"])
        store = json.loads(Path(self.store).read_text(encoding="utf-8"))
        hit_entry = store["templates"][0]["hits"][0]
        hit_entry["trace_sha256"] = trace_sha
        hit_entry["evidence_digest"] = digest
        hit_entry["content_digest"] = evidence["content_digest"]
        hit_entry.pop("source_origin_sha256", None)
        Path(self.store).write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8", newline="\n")
        self._assert_rejected(
            lambda calls: hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=BASE, questionnaire_id="Q-1002",
                run_id="S7B-H1", round_id="S7B-HR1", out_dir=self.root / "reuse-no-site",
                workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(variant),
            ),
            out_name="reuse-no-site",
            expected_reason="source_site",
        )

    def test_cross_environment_project_version_direct_binding_rejected(self):
        hit_out = self._build_verified_status_hit()
        store = hts.load_store(self.store)
        template = store["templates"][0]
        self.assertEqual(template["status"], "verified")
        for label, overrides in (
            ("environment", {"environment": "staging"}),
            ("project", {"project": "other-proj"}),
            ("version", {"version": "v2"}),
        ):
            with self.subTest(binding=label):
                kwargs = dict(
                    project=PROJECT, environment=ENV, version=VERSION,
                    base_url=BASE, allowed_origins=None,
                    run_id="S7B-H1", round_id="S7B-HR1", questionnaire_id="Q-1002",
                    target_label=rw.DEFAULT_TARGET_LABEL,
                    browser_channel="local-playwright",
                    reuse_trace_dir=str(hit_out),
                    out_dir=self.root / f"reuse-cross-{label}",
                )
                kwargs.update(overrides)
                calls = []
                with self.assertRaises(hts.TemplateInputError) as ctx:
                    hts._reuse_same_round_trace(
                        self.store, copy.deepcopy(template), template["template_id"], STATUS,
                        **kwargs,
                    )
                self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
                self.assertIn("binding", str(ctx.exception))
                self.assertEqual(calls, [])
                self.assertFalse((self.root / f"reuse-cross-{label}").exists())

    def test_extra_side_file_is_rejected_and_never_carried(self):
        hit_out = self._build_verified_status_hit()
        variant = self.root / "hit-extra-file"
        shutil.copytree(hit_out, variant)
        secret = variant / "private-notes.txt"
        secret.write_text("SIDE-PRIVATE-MATERIAL-901\n", encoding="utf-8")
        self._assert_rejected(
            lambda calls: hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=BASE, questionnaire_id="Q-1002",
                run_id="S7B-H1", round_id="S7B-HR1", out_dir=self.root / "reuse-extra-out",
                workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(variant),
            ),
            out_name="reuse-extra-out",
            expected_reason="extra",
        )
        self.assertFalse((self.root / "reuse-extra-out" / "private-notes.txt").exists())

    def test_nested_directory_and_unexpected_evidence_file_are_rejected(self):
        hit_out = self._build_verified_status_hit()
        cases = []
        nested_root = self.root / "hit-nested-root"
        shutil.copytree(hit_out, nested_root)
        (nested_root / "nested").mkdir()
        (nested_root / "nested" / "secret.txt").write_text("NESTED-SECRET\n", encoding="utf-8")
        cases.append(("root_nested", nested_root))
        nested_evidence = self.root / "hit-nested-evidence"
        shutil.copytree(hit_out, nested_evidence)
        (nested_evidence / "evidence" / "sub").mkdir()
        (nested_evidence / "evidence" / "sub" / "secret.txt").write_text(
            "NESTED-EVIDENCE-SECRET\n", encoding="utf-8")
        cases.append(("evidence_nested", nested_evidence))
        extra_evidence = self.root / "hit-extra-evidence"
        shutil.copytree(hit_out, extra_evidence)
        (extra_evidence / "evidence" / "unrelated.txt").write_text(
            "PRIVATE-EVIDENCE-SIDE\n", encoding="utf-8")
        cases.append(("evidence_extra", extra_evidence))
        for label, variant in cases:
            with self.subTest(case=label):
                out = self.root / f"reuse-{label}"
                calls = []
                with self.assertRaises(hts.TemplateInputError) as ctx:
                    hts.run_with_assets(
                        self.store, project=PROJECT, environment=ENV, version=VERSION,
                        base_url=BASE, questionnaire_id="Q-1002",
                        run_id="S7B-H1", round_id="S7B-HR1", out_dir=out,
                        workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                        reuse_trace_dir=str(variant),
                    )
                self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
                self.assertEqual(calls, [])
                self.assertFalse(out.exists())
                if out.exists():
                    self.assertFalse((out / "nested").exists())
                    self.assertFalse((out / "evidence" / "sub").exists())

    def test_symlink_reference_is_rejected(self):
        hit_out = self._build_verified_status_hit()
        variant = self.root / "hit-symlink"
        shutil.copytree(hit_out, variant)
        snap = variant / "evidence" / "01-open-list.txt"
        inside_target = variant / "evidence" / "01-open-list.real.txt"
        shutil.copyfile(snap, inside_target)
        snap.unlink()
        linked = False
        try:
            os.symlink(inside_target, snap)
            linked = True
        except (OSError, NotImplementedError):
            pass
        if not linked:
            # 文件符号链接不可用时恢复快照，再用目录联接验证链接/重解析点拒绝。
            if not snap.exists():
                shutil.copyfile(inside_target, snap)
            # Windows 无特权无法建文件符号链接时，用同字节目录联接覆盖 windows 目录，
            # 仍验证链接/重解析点拒绝（目录联接无需管理员权限）。
            linked_windows = variant / "windows-real"
            shutil.copytree(hit_out / "windows", linked_windows)
            shutil.rmtree(variant / "windows")
            try:
                import _winapi
                _winapi.CreateJunction(str(linked_windows), str(variant / "windows"))
                linked = True
            except (ImportError, OSError, AttributeError):
                linked = False
        if not linked:
            self.skipTest("当前环境不允许创建符号链接或目录联接")
        self._assert_rejected(
            lambda calls: hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=BASE, questionnaire_id="Q-1002",
                run_id="S7B-H1", round_id="S7B-HR1", out_dir=self.root / "reuse-symlink",
                workflow_id=STATUS, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(variant),
            ),
            out_name="reuse-symlink",
            expected_reason="link",
        )

    def test_complete_parameters_including_default_target_label_are_compared(self):
        # 旧操作：用非默认 target_label 登记命中，再请求默认字段复用，不得跳过默认字段比较。
        factory, _ = self._factory(_FakeOldDriver)
        explore = self.root / "old-explore"
        hts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002",
            target_label=rw.DEFAULT_TARGET_LABEL,
            run_id="S7BO-D1", round_id="S7BO-DR1", out_dir=explore,
            workflow_id=OLD, driver_factory=factory,
        )
        verified = hts.verify_template(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002",
            target_label=rw.DEFAULT_TARGET_LABEL,
            run_id="S7BO-V1", round_id="S7BO-VR1", out_dir=self.root / "old-verify",
            requirement_source="docs/requirements/S7B.md#linked-target",
            expected_target="项目乙", workflow_id=OLD, driver_factory=factory,
        )
        self.assertTrue(verified["promoted"])
        custom_hit_out = self.root / "old-hit-custom-label"
        hit = hts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002", target_label="其他标签",
            run_id="S7BO-H1", round_id="S7BO-HR1", out_dir=custom_hit_out,
            workflow_id=OLD, driver_factory=factory,
        )
        self.assertEqual(hit["mode"], "template_hit")
        self.assertTrue(hit["run_status"] == "ok")
        # 默认 target_label 请求复用非默认参数的命中：必须明确因完整参数不匹配拒绝。
        calls = []
        with self.assertRaises(hts.TemplateInputError) as ctx:
            hts.run_with_assets(
                self.store, project=PROJECT, environment=ENV, version=VERSION,
                base_url=BASE, questionnaire_id="Q-1002",
                target_label=rw.DEFAULT_TARGET_LABEL,
                run_id="S7BO-H1", round_id="S7BO-HR1",
                out_dir=self.root / "old-reuse-default-mismatch",
                workflow_id=OLD, driver_factory=self._boom_factory(calls),
                reuse_trace_dir=str(custom_hit_out),
            )
        self.assertEqual(ctx.exception.code, "same_round_evidence_not_reusable")
        self.assertIn("parameter_mismatch", str(ctx.exception))
        self.assertEqual(calls, [])
        self.assertFalse((self.root / "old-reuse-default-mismatch").exists())

        # 同参数的默认标签命中仍可复用且零驱动。
        default_hit_out = self.root / "old-hit-default-label"
        hts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002",
            target_label=rw.DEFAULT_TARGET_LABEL,
            run_id="S7BO-H2", round_id="S7BO-HR2", out_dir=default_hit_out,
            workflow_id=OLD, driver_factory=factory,
        )
        result = hts.run_with_assets(
            self.store, project=PROJECT, environment=ENV, version=VERSION,
            base_url=BASE, questionnaire_id="Q-1002",
            target_label=rw.DEFAULT_TARGET_LABEL,
            run_id="S7BO-H2", round_id="S7BO-HR2",
            out_dir=self.root / "old-reuse-default-ok", workflow_id=OLD,
            driver_factory=self._boom_factory(calls),
            reuse_trace_dir=str(default_hit_out),
        )
        self.assertTrue(result["evidence_reused"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
