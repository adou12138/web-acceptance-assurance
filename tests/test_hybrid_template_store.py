"""LH-HYBRID-01 S4：为 S3 只读工作流增加项目内模板积累与复用。

覆盖：
- 成功采集自动提取白名单只读模板候选，参数槽与固定步骤分离，去重与绑定；
- 独立轮次 + 实际运行 + 可核对证据 + 独立需求判据才可晋级；
- 重复证据、失败、未知、冲突、跨项目/环境/版本均不得晋级；
- 命中已验证资产实际调用 S3；无命中走探索；页面变化命中失败即停用并保留首败；
- 只保存白名单数据与证据引用，不存观测值作预期，不写 environment_facts 知识库；
- 跨进程真实 Chromium + 本地隔离 fixture：首次发现→独立复验→下一次命中→页面变化停用→无命中探索。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "hybrid_ui_site"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(FIXTURE_DIR))

import environment_facts as ef  # noqa: E402
import hybrid_template_store as ts  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402
from server import HybridFixtureServer  # noqa: E402

SCRIPT = SCRIPTS / "hybrid_template_store.py"


def _child_env():
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_cli(*args, timeout=90):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, cwd=str(ROOT), env=_child_env(),
    )


def _sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class _FakeUiDriver:
    """S3 DriverConfig 协议测试替身：按步骤返回白名单场景，不启动浏览器。"""

    def __init__(self, *, qid="Q-1002", target="项目乙", list_marker="questionnaire_list",
                 detail_marker="questionnaire_detail", effective_id=None,
                 missing_object=False, fail_open=None):
        self.qid = qid
        self.target = target
        self.list_marker = list_marker
        self.detail_marker = detail_marker
        self.effective_id = effective_id or qid
        self.missing_object = missing_object
        self.fail_open = fail_open
        self.open_list_calls = 0
        self.open_detail_calls = []
        self.snapshot_calls = 0
        self._in_detail = False

    def open_list(self):
        self.open_list_calls += 1
        if self.fail_open is not None:
            raise self.fail_open
        self._in_detail = False
        return 200

    def open_detail(self, questionnaire_id):
        self.open_detail_calls.append(questionnaire_id)
        self._in_detail = True
        return 200

    def snapshot(self):
        self.snapshot_calls += 1
        if not self._in_detail:
            rows = []
            if not self.missing_object:
                rows.append({
                    "id": "Q-1001", "name": "同名问卷", "status": "已发布", "open_id": "Q-1001",
                    "link_same_origin": True, "link_path": "/questionnaires/Q-1001",
                    "link_has_query": False,
                })
                rows.append({
                    "id": self.qid, "name": "同名问卷", "status": "已发布",
                    "open_id": self.qid,
                    "link_same_origin": True, "link_path": f"/questionnaires/{self.qid}",
                    "link_has_query": False,
                })
            return {
                "route": "/questionnaires", "page_marker": self.list_marker,
                "object_id": None, "list_rows": rows, "detail_fields": [],
            }
        return {
            "route": f"/questionnaires/{self.qid}", "page_marker": self.detail_marker,
            "object_id": self.effective_id, "list_rows": [],
            "detail_fields": [
                {"label": "问卷名称", "value": "同名问卷"},
                {"label": "关联目标", "value": self.target},
            ],
        }

    def policy_summary(self):
        return {"off_origin_attempts_blocked": 0, "persistent_profile": False}

    def close(self):
        return None


class _TempStoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waa-hybrid-s4-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store.json"

    def run_dir(self, name):
        return self.root / name

    def _driver_factory(self, **kwargs):
        created = []

        def factory(_config):
            driver = _FakeUiDriver(**kwargs)
            created.append(driver)
            return driver

        return factory, created

    def _explore(self, run_id="RUN-D1", round_id="R-D1", out_name="disc", qid="Q-1002", **driver_kwargs):
        factory, created = self._driver_factory(qid=qid, **driver_kwargs)
        result = ts.run_with_assets(
            self.store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id=qid,
            target_label="关联目标", run_id=run_id, round_id=round_id,
            out_dir=self.run_dir(out_name), driver_factory=factory,
        )
        return result, created

    def _verify(self, run_id="RUN-V1", round_id="R-V1", out_name="verify", qid="Q-1002",
                expected="项目乙", requirement="docs/requirements/REQ-1002.md#linked-target",
                project="proj-a", environment="test", version="v1", facts_store=None,
                **driver_kwargs):
        factory, created = self._driver_factory(qid=qid, **driver_kwargs)
        result = ts.verify_template(
            self.store, project=project, environment=environment, version=version,
            base_url="http://127.0.0.1:9", questionnaire_id=qid,
            target_label="关联目标", run_id=run_id, round_id=round_id,
            out_dir=self.run_dir(out_name), requirement_source=requirement,
            expected_target=expected, facts_store=facts_store, driver_factory=factory,
        )
        return result, created

    def _load(self):
        return json.loads(self.store.read_text(encoding="utf-8"))


class StoreExtractionTests(_TempStoreBase):
    def test_discover_from_successful_s3_extracts_whitelisted_candidate(self):
        result, created = self._explore()
        self.assertEqual(result["mode"], "explore")
        self.assertFalse(result["template_hit"])
        self.assertEqual(result["run_status"], "ok")
        self.assertTrue(result["candidate"]["created"])
        self.assertEqual(result["candidate"]["status"], "candidate")
        self.assertEqual(len(created), 1)

        store = self._load()
        self.assertEqual(store["schema"], "hybrid-template-store/1")
        self.assertEqual(store["scope"], "project_readonly")
        self.assertEqual(len(store["templates"]), 1)
        tpl = store["templates"][0]
        self.assertEqual(tpl["status"], "candidate")
        self.assertEqual(tpl["mode"], "readonly")
        self.assertEqual((tpl["project"], tpl["environment"], tpl["version"]),
                         ("proj-a", "test", "v1"))
        self.assertEqual(tpl["workflow_id"], rw.WORKFLOW_ID)
        self.assertEqual(tpl["workflow_version"], rw.WORKFLOW_VERSION)
        self.assertTrue(tpl["template_version"].startswith("t1-"))
        # 固定步骤来自 S3 白名单，参数槽与固定步骤分离。
        self.assertEqual([s["step_id"] for s in tpl["fixed_steps"]],
                         [s["step_id"] for s in rw._STEP_DEFS])
        self.assertEqual([s["action"] for s in tpl["fixed_steps"]], list(rw.ALLOWED_ACTIONS))
        self.assertTrue({s["action_kind"] for s in tpl["fixed_steps"]} <= {"readonly", "navigation"})
        self.assertEqual([p["name"] for p in tpl["parameters"]], ["questionnaire_id", "target_label"])
        self.assertNotIn("questionnaire_id", json.dumps(tpl["fixed_steps"], ensure_ascii=False))
        self.assertNotIn("Q-1002", json.dumps(tpl["fixed_steps"], ensure_ascii=False))
        # 只保存白名单数据和证据引用：候选阶段不保存观测值/预期/URL/密码/HTML。
        raw = self.store.read_text(encoding="utf-8")
        self.assertNotIn("项目乙", raw)
        self.assertNotIn("PASS", raw)
        self.assertNotIn("http://", raw)
        self.assertNotIn("https://", raw)
        self.assertNotIn("<main", raw)
        self.assertIsNone(tpl["first_failure"])
        self.assertIsNone(tpl["verification"])
        self.assertIsNone(tpl["discovery"]["requirement_ref"])
        self.assertTrue((self.root / tpl["discovery"]["trace_ref"]).is_file())
        self.assertEqual(tpl["discovery"]["trace_sha256"],
                         _sha256_file(self.root / tpl["discovery"]["trace_ref"]))

    def test_duplicate_discovery_and_same_template_dedupe(self):
        first, _ = self._explore()
        self.assertTrue(first["candidate"]["created"])
        trace_dir = self.run_dir("disc")
        again = ts.extract_candidate_from_trace_dir(
            self.store, trace_dir, project="proj-a", environment="test", version="v1",
        )
        self.assertFalse(again["created"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(self._load()["templates"]), 1)

        second, _ = self._explore(run_id="RUN-D2", round_id="R-D2", out_name="disc2")
        self.assertEqual(second["mode"], "explore")
        self.assertEqual(second["run_status"], "ok")
        self.assertFalse(second["candidate"]["created"])
        self.assertTrue(second["candidate"]["duplicate"])
        store = self._load()
        self.assertEqual(len(store["templates"]), 1)
        # 首次发现证据保持不变，且不同批次采集不会自动晋级。
        self.assertEqual(store["templates"][0]["status"], "candidate")
        self.assertEqual(store["templates"][0]["discovery"]["run_id"], "RUN-D1")

    def test_failed_run_and_injection_in_store_are_rejected(self):
        failed, _ = self._explore(qid="Q-404", missing_object=True, out_name="failed")
        self.assertEqual(failed["mode"], "explore")
        self.assertEqual(failed["run_status"], "handoff")
        self.assertIsNone(failed["candidate"])
        self.assertFalse(self.store.exists())
        with self.assertRaises(ts.TemplateInputError) as ctx:
            ts.extract_candidate_from_trace_dir(
                self.store, self.run_dir("failed"), project="proj-a", environment="test", version="v1",
            )
        self.assertEqual(ctx.exception.code, "run_not_successful")

        self._explore()
        store = self._load()
        tampered = json.loads(json.dumps(store))
        tampered["templates"][0]["fixed_steps"][0]["action"] = "eval_page_script"
        self.store.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ts.TemplateInputError) as ctx:
            ts.load_store(self.store)
        self.assertEqual(ctx.exception.code, "invalid_store")

        tampered = json.loads(json.dumps(store))
        tampered["templates"][0]["script"] = "return document.cookie"
        self.store.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ts.TemplateInputError):
            ts.load_store(self.store)

        tampered = json.loads(json.dumps(store))
        tampered["templates"][0]["discovery"]["trace_ref"] = "C:/Windows/win.ini"
        self.store.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ts.TemplateInputError):
            ts.load_store(self.store)

        for bad in ("", "https://example.com", "proj\nX", "../escape"):
            with self.subTest(bad=bad):
                with self.assertRaises(ts.TemplateInputError):
                    ts.run_with_assets(
                        self.store, project=bad, environment="test", version="v1",
                        base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
                        run_id="RUN-X", round_id="R-X", out_dir=self.run_dir("bad"),
                        driver_factory=lambda _c: _FakeUiDriver(),
                    )


class VerificationUnitTests(_TempStoreBase):
    def test_independent_verification_promotes_only_with_explicit_requirement_source(self):
        self._explore()
        for kwargs in (
            {"requirement": "", "expected": "项目乙"},
            {"requirement": "https://example.com/req", "expected": "项目乙"},
            {"requirement": "docs/requirements/REQ-1002.md#linked-target", "expected": ""},
            {"requirement": "docs/requirements/REQ-1002.md#linked-target", "expected": None},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ts.TemplateInputError):
                    self._verify(out_name="verify-bad", **kwargs)
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")

        result, created = self._verify()
        self.assertTrue(result["promoted"])
        self.assertEqual(result["verdict"], "passed")
        self.assertEqual(result["template_status"], "verified")
        self.assertEqual(result["requirement_ref"], "docs/requirements/REQ-1002.md#linked-target")
        self.assertEqual(result["criterion"], {"field": "linked_target", "equals": "项目乙"})
        self.assertEqual(len(created), 1)
        tpl = self._load()["templates"][0]
        self.assertEqual(tpl["status"], "verified")
        self.assertEqual(tpl["verification"]["run_id"], "RUN-V1")
        self.assertEqual(tpl["verification"]["requirement_ref"],
                         "docs/requirements/REQ-1002.md#linked-target")
        self.assertEqual(tpl["verification_attempts"][-1]["verdict"], "passed")
        self.assertGreaterEqual(tpl["revision"], 2)

        # 已晋级资产不得通过再次 verify 重新晋级。
        with self.assertRaises(ts.TemplateInputError) as ctx:
            self._verify(run_id="RUN-V2", round_id="R-V2", out_name="verify2")
        self.assertEqual(ctx.exception.code, "template_not_candidate")

    def test_duplicate_evidence_failed_and_unknown_never_promote(self):
        self._explore(run_id="RUN-D1", round_id="R-D1")
        # 重复同一证据（同一 run/round 证据身份）不得晋级。
        dup, _ = self._verify(run_id="RUN-D1", round_id="R-D1", out_name="verify-dup")
        self.assertFalse(dup["promoted"])
        self.assertEqual(dup["verdict"], "duplicate_evidence")
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")

        # 实际运行失败：对象静默改绑。
        failed, _ = self._verify(run_id="RUN-F1", round_id="R-F1", out_name="verify-fail",
                                 effective_id="Q-2002")
        self.assertFalse(failed["promoted"])
        self.assertEqual(failed["verdict"], "failed")
        self.assertIn("object_rebind_detected", failed["handoff_reason_codes"])
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")

        # 实际运行未知：动作抛出未分类异常/超时，只记录不重试。
        for run_id, round_id, exc, out_name in (
            ("RUN-U1", "R-U1", RuntimeError("unknown local failure"), "verify-unknown"),
            ("RUN-U2", "R-U2", TimeoutError("local timeout"), "verify-timeout"),
        ):
            with self.subTest(exc=type(exc).__name__):
                unknown, created = self._verify(
                    run_id=run_id, round_id=round_id, out_name=out_name, fail_open=exc,
                )
                self.assertFalse(unknown["promoted"])
                self.assertEqual(unknown["verdict"], "unknown")
                self.assertEqual(len(created), 1)
                self.assertEqual(created[0].open_list_calls, 1)
                tpl = self._load()["templates"][0]
                self.assertEqual(tpl["status"], "candidate")
                self.assertIsNone(tpl["first_failure"])

    def test_conflict_and_tampered_evidence_never_promote(self):
        self._explore()
        conflict, _ = self._verify(out_name="verify-conflict", expected="项目甲")
        self.assertFalse(conflict["promoted"])
        self.assertEqual(conflict["verdict"], "conflict")
        self.assertEqual(conflict["reason"], "requirement_conflict")
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")

        # 独立运行证据被篡改：可核对证据失败 -> conflict，不晋级。
        out = self.run_dir("tamper-run")
        factory, _ = self._driver_factory()
        trace = rw.run_workflow(
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-T1", round_id="R-T1", out_dir=out, driver_factory=factory,
        )
        self.assertEqual(trace["status"], "ok")
        snapshot = out / trace["steps"][0]["evidence"]["snapshot_ref"]
        snapshot.write_text(snapshot.read_text(encoding="utf-8") + "tampered\n", encoding="utf-8")
        with self.assertRaises(ts.TemplateInputError) as ctx:
            ts.validate_trace_evidence(trace, out)
        self.assertEqual(ctx.exception.code, "evidence_invalid")
        tpl = self._load()["templates"][0]
        decision = ts.evaluate_verification(
            tpl, trace, out, run_id="RUN-T1", round_id="R-T1",
            questionnaire_id="Q-1002", target_label="关联目标",
            requirement_source="docs/requirements/REQ-1002.md#linked-target",
            expected_target="项目乙",
        )
        self.assertFalse(decision["promoted"])
        self.assertEqual(decision["verdict"], "conflict")
        self.assertEqual(decision["reason"], "evidence_invalid")
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")

    def test_cross_project_environment_version_cannot_promote_or_hit(self):
        result, _ = self._explore()
        self.assertEqual(result["candidate"]["status"], "candidate")
        for project, environment, version in (
            ("proj-b", "test", "v1"), ("proj-a", "staging", "v1"), ("proj-a", "test", "v2"),
        ):
            with self.subTest(project=project, environment=environment, version=version):
                with self.assertRaises(ts.TemplateInputError) as ctx:
                    self._verify(project=project, environment=environment, version=version,
                                 out_name="verify-cross")
                self.assertEqual(ctx.exception.code, "cross_project_rejected")
        self.assertEqual(len(self._load()["templates"]), 1)

        # 跨项目运行不会命中 A 的候选，也不会凭空晋级，只能走探索积累 B 自己的候选。
        factory, created = self._driver_factory()
        other = ts.run_with_assets(
            self.store, project="proj-b", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-B1", round_id="R-B1",
            out_dir=self.run_dir("proj-b"), driver_factory=factory,
        )
        self.assertEqual(other["mode"], "explore")
        self.assertFalse(other["template_hit"])
        self.assertTrue(other["candidate"]["created"])
        templates = self._load()["templates"]
        self.assertEqual(len(templates), 2)
        self.assertNotEqual(templates[0]["template_id"], templates[1]["template_id"])
        self.assertEqual({t["project"] for t in templates}, {"proj-a", "proj-b"})
        self.assertTrue(all(t["status"] == "candidate" for t in templates))

    def test_environment_facts_is_read_only_and_not_rewritten(self):
        facts_path = self.root / "environment-facts.json"
        evidence = self.root / "fact-evidence.txt"
        evidence.write_text("本地脱敏环境证据\n", encoding="utf-8")
        ef.register_fact(
            facts_path, project="proj-a", environment="test", version="v1",
            object_type="*", action="*", initial_state="*",
            claim="列表可按编号只读定位", guidance="沿用 environment_facts 中的环境边界",
            evidence_refs=["fact-evidence.txt"], confirmation_status="confirmed",
            now_ms=1000, fact_id="ENV-TEST-1",
        )
        before = facts_path.read_bytes()
        factory, _ = self._driver_factory()
        result = ts.run_with_assets(
            self.store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-F1", round_id="R-F1",
            out_dir=self.run_dir("facts-run"), facts_store=facts_path, driver_factory=factory,
        )
        self.assertTrue(result["environment_facts"]["read_only"])
        self.assertEqual(result["environment_facts"]["adopted_fact_ids"], ["ENV-TEST-1"])
        self.assertEqual(facts_path.read_bytes(), before)
        self.assertNotIn("列表可按编号只读定位", self.store.read_text(encoding="utf-8"))
        verified, _ = self._verify(facts_store=facts_path)
        self.assertTrue(verified["promoted"])
        self.assertEqual(verified["environment_facts"]["adopted_fact_ids"], ["ENV-TEST-1"])
        self.assertEqual(facts_path.read_bytes(), before)


class HitAndInvalidationTests(_TempStoreBase):
    def _verified(self, **kwargs):
        self._explore()
        result, _ = self._verify(**kwargs)
        self.assertTrue(result["promoted"])
        return result

    def test_verified_hit_actually_invokes_s3_and_records_hit(self):
        self._verified()
        factory, created = self._driver_factory()
        out = self.run_dir("hit-ok")
        hit = ts.run_with_assets(
            self.store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-H1", round_id="R-H1",
            out_dir=out, driver_factory=factory,
        )
        self.assertEqual(hit["mode"], "template_hit")
        self.assertTrue(hit["template_hit"])
        self.assertEqual(hit["run_status"], "ok")
        self.assertFalse(hit["template_invalidated"])
        self.assertEqual(hit["template_status_before"], "verified")
        self.assertEqual(hit["template_status_after"], "verified")
        self.assertIsNone(hit["candidate"])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].open_list_calls, 1)
        self.assertEqual(created[0].open_detail_calls, ["Q-1002"])
        # S3 真实产物存在：trace、证据、窗口、成本与守卫。
        self.assertTrue((out / "trace.json").is_file())
        self.assertTrue((out / "cost-records.jsonl").is_file())
        self.assertTrue((out / "cost-phase-summary.json").is_file())
        self.assertTrue((out / "execution-guard.json").is_file())
        trace = json.loads((out / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace["schema"], "hybrid-readonly-trace/1")
        self.assertEqual(trace["status"], "ok")
        self.assertEqual(trace["result"]["linked_target"], "项目乙")
        tpl = self._load()["templates"][0]
        self.assertEqual(tpl["status"], "verified")
        self.assertEqual(len(tpl["hits"]), 1)
        self.assertEqual(tpl["hits"][0]["run_id"], "RUN-H1")
        self.assertEqual(tpl["hits"][0]["outcome"], "ok")
        self.assertEqual(len(self._load()["templates"]), 1)
        # 命中记录只保存证据引用与状态，不把观测值写入资产库。
        self.assertNotIn("linked_target", json.dumps(tpl["hits"], ensure_ascii=False))

    def test_page_change_disables_template_and_preserves_first_failure(self):
        self._verified()
        factory, _ = self._driver_factory(list_marker="questionnaire_list_v2")
        out = self.run_dir("hit-changed")
        hit = ts.run_with_assets(
            self.store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-H2", round_id="R-H2",
            out_dir=out, driver_factory=factory,
        )
        self.assertEqual(hit["mode"], "template_hit")
        self.assertTrue(hit["template_hit"])
        self.assertEqual(hit["run_status"], "handoff")
        self.assertTrue(hit["template_invalidated"])
        self.assertEqual(hit["template_status_after"], "disabled")
        self.assertIn("unexpected_page", hit["handoff_reason_codes"])
        self.assertTrue((out / "trace.json").is_file())
        tpl = self._load()["templates"][0]
        self.assertEqual(tpl["status"], "disabled")
        self.assertEqual(tpl["first_failure"]["reason"], "run_handoff")
        self.assertEqual(tpl["first_failure"]["stopped_at"], "01-open-list")
        self.assertIn("unexpected_page", tpl["first_failure"]["handoff_reason_codes"])
        first_failure = json.loads(json.dumps(tpl["first_failure"]))

        # 停用后无命中 -> 走探索；再次失败不会改写首败，也不会新建重复模板。
        factory2, created2 = self._driver_factory(list_marker="questionnaire_list_v3")
        explore = ts.run_with_assets(
            self.store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-H3", round_id="R-H3",
            out_dir=self.run_dir("post-disable"), driver_factory=factory2,
        )
        self.assertEqual(explore["mode"], "explore")
        self.assertFalse(explore["template_hit"])
        self.assertEqual(explore["run_status"], "handoff")
        self.assertEqual(len(created2), 1)
        store = self._load()
        self.assertEqual(len(store["templates"]), 1)
        self.assertEqual(store["templates"][0]["status"], "disabled")
        self.assertEqual(store["templates"][0]["first_failure"], first_failure)

        # 无论后续以何种首败调用停用，首败保持不变。
        tpl_copy = json.loads(json.dumps(store["templates"][0]))
        ts._deactivate_template(tpl_copy, {"reason": "another_failure", "run_id": "RUN-X"})
        self.assertEqual(tpl_copy["first_failure"], first_failure)
        self.assertEqual(tpl_copy["status"], "disabled")

    def test_candidate_is_not_hit_until_independently_verified(self):
        result, _ = self._explore()
        self.assertEqual(result["candidate"]["status"], "candidate")
        factory, _ = self._driver_factory()
        out = self.run_dir("hit-candidate")
        again = ts.run_with_assets(
            self.store, project="proj-a", environment="test", version="v1",
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002",
            target_label="关联目标", run_id="RUN-C2", round_id="R-C2",
            out_dir=out, driver_factory=factory,
        )
        self.assertEqual(again["mode"], "explore")
        self.assertFalse(again["template_hit"])
        self.assertFalse(again["candidate"]["created"])
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")


class _ChangedUiServer:
    """页面结构变化的本地隔离站点：仅 127.0.0.1，列表页标识改为 v2。"""

    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        state = {"requests": []}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                path = urlsplit(self.path).path
                state["requests"].append(path)
                body = (
                    "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                    "<link rel=\"icon\" href=\"data:,\"><title>新版问卷列表</title></head>"
                    "<body><main data-page=\"questionnaire_list_v2\"><h1>新版问卷列表</h1>"
                    "</main></body></html>"
                )
                raw = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

        self._state = state
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def requests(self):
        return list(self._state["requests"])

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


class CrossProcessRealBrowserTests(_TempStoreBase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = HybridFixtureServer()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def setUp(self):
        super().setUp()
        self.fixture.reset_requests()

    def test_cross_process_discover_verify_hit_page_change_disable(self):
        # 进程 1：首次发现（无命中 -> 探索 -> 自动提取模板候选）。
        proc = _run_cli(
            "run", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", self.fixture.base_url,
            "--questionnaire-id", "Q-1002", "--target-label", "关联目标",
            "--run-id", "RUN-CP1", "--round-id", "R-CP1",
            "--out-dir", str(self.run_dir("cp1")),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        first = json.loads(proc.stdout)
        self.assertEqual(first["mode"], "explore")
        self.assertFalse(first["template_hit"])
        self.assertTrue(first["candidate"]["created"])
        self.assertEqual(self.fixture.detail_requests(), ["/questionnaires/Q-1002"])
        self.assertEqual(len(self._load()["templates"]), 1)
        self.assertEqual(self._load()["templates"][0]["status"], "candidate")

        # 进程 2：独立复验（全新轮次实际运行 S3 + 独立需求判据 -> 晋级）。
        proc = _run_cli(
            "verify", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", self.fixture.base_url,
            "--questionnaire-id", "Q-1002", "--target-label", "关联目标",
            "--run-id", "RUN-CP2", "--round-id", "R-CP2",
            "--out-dir", str(self.run_dir("cp2")),
            "--requirement-source", "docs/requirements/REQ-1002.md#linked-target",
            "--expected-target", "项目乙",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        verified = json.loads(proc.stdout)
        self.assertTrue(verified["promoted"])
        self.assertEqual(verified["verdict"], "passed")
        self.assertEqual(verified["template_status"], "verified")
        self.assertEqual(len(self.fixture.detail_requests()), 2)
        self.assertEqual(self._load()["templates"][0]["status"], "verified")

        # 进程 3：下一次命中已验证资产，实际调用 S3 并产出完整只读证据/成本/守卫。
        proc = _run_cli(
            "run", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", self.fixture.base_url,
            "--questionnaire-id", "Q-1002", "--target-label", "关联目标",
            "--run-id", "RUN-CP3", "--round-id", "R-CP3",
            "--out-dir", str(self.run_dir("cp3")),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        hit = json.loads(proc.stdout)
        self.assertEqual(hit["mode"], "template_hit")
        self.assertTrue(hit["template_hit"])
        self.assertEqual(hit["run_status"], "ok")
        self.assertFalse(hit["template_invalidated"])
        self.assertEqual(len(self.fixture.detail_requests()), 3)
        hit_dir = self.run_dir("cp3")
        self.assertTrue((hit_dir / "trace.json").is_file())
        self.assertTrue((hit_dir / "cost-records.jsonl").is_file())
        self.assertTrue((hit_dir / "windows").is_dir())
        hit_trace = json.loads((hit_dir / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(hit_trace["schema"], "hybrid-readonly-trace/1")
        self.assertEqual(hit_trace["run_id"], "RUN-CP3")
        self.assertEqual(hit_trace["result"]["linked_target"], "项目乙")
        self.assertEqual(len(self._load()["templates"]), 1)
        self.assertEqual(self._load()["templates"][0]["status"], "verified")
        self.assertEqual(self._load()["templates"][0]["hits"][-1]["run_id"], "RUN-CP3")

        # 进程 4：页面结构变化，命中后实际调用 S3 发现 unexpected_page -> 停用并保留首败。
        changed = _ChangedUiServer()
        self.addCleanup(changed.close)
        proc = _run_cli(
            "run", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", changed.base_url,
            "--questionnaire-id", "Q-1002", "--target-label", "关联目标",
            "--run-id", "RUN-CP4", "--round-id", "R-CP4",
            "--out-dir", str(self.run_dir("cp4")),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        invalid = json.loads(proc.stdout)
        self.assertEqual(invalid["mode"], "template_hit")
        self.assertTrue(invalid["template_hit"])
        self.assertEqual(invalid["run_status"], "handoff")
        self.assertTrue(invalid["template_invalidated"])
        self.assertEqual(invalid["template_status_after"], "disabled")
        self.assertIn("unexpected_page", invalid["handoff_reason_codes"])
        tpl = self._load()["templates"][0]
        self.assertEqual(tpl["status"], "disabled")
        self.assertEqual(tpl["first_failure"]["reason"], "run_handoff")
        self.assertEqual(tpl["first_failure"]["stopped_at"], "01-open-list")
        self.assertIn("unexpected_page", tpl["first_failure"]["handoff_reason_codes"])
        first_failure = json.loads(json.dumps(tpl["first_failure"]))
        self.assertTrue((self.run_dir("cp4") / "trace.json").is_file())

        # 进程 5：停用后不再命中 -> 无命中走探索；失败不会覆盖首败或重建重复模板。
        proc = _run_cli(
            "run", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", changed.base_url,
            "--questionnaire-id", "Q-1002", "--target-label", "关联目标",
            "--run-id", "RUN-CP5", "--round-id", "R-CP5",
            "--out-dir", str(self.run_dir("cp5")),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        after = json.loads(proc.stdout)
        self.assertEqual(after["mode"], "explore")
        self.assertFalse(after["template_hit"])
        self.assertEqual(after["run_status"], "handoff")
        self.assertIsNone(after["candidate"])
        store = self._load()
        self.assertEqual(len(store["templates"]), 1)
        self.assertEqual(store["templates"][0]["status"], "disabled")
        self.assertEqual(store["templates"][0]["first_failure"], first_failure)
        raw = self.store.read_text(encoding="utf-8")
        for forbidden in ("http://", "https://", "127.0.0.1", "PASS", "<main"):
            self.assertNotIn(forbidden, raw)

    def test_cli_invalid_inputs_exit_2_and_leave_store_unchanged(self):
        # 缺少独立需求来源/预期：在启动浏览器前拒绝，退出码 2。
        proc = _run_cli(
            "verify", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", self.fixture.base_url,
            "--questionnaire-id", "Q-1002", "--run-id", "RUN-BAD", "--round-id", "R-BAD",
            "--out-dir", str(self.run_dir("bad-verify")),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error", json.loads(proc.stderr))
        self.assertFalse(self.store.exists())
        self.assertEqual(self.fixture.requests, [])

        proc = _run_cli(
            "run", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--base-url", "https://example.com",
            "--questionnaire-id", "Q-1002", "--run-id", "RUN-BAD", "--round-id", "R-BAD",
            "--out-dir", str(self.run_dir("bad-url")),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error", json.loads(proc.stderr))
        self.assertFalse(self.store.exists())
        self.assertFalse(self.run_dir("bad-url").exists())

        help_proc = _run_cli("--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("hybrid_template_store.py", help_proc.stdout)


class CrossProcessDiscoverCliTests(_TempStoreBase):
    def test_discover_cli_from_s3_trace_dir_and_dedupe(self):
        out = self.run_dir("s3-run")
        factory, _ = self._driver_factory()
        trace = rw.run_workflow(
            base_url="http://127.0.0.1:9", questionnaire_id="Q-1002", target_label="关联目标",
            run_id="RUN-CLI-D1", round_id="R-CLI-D1", out_dir=out, driver_factory=factory,
        )
        self.assertEqual(trace["status"], "ok")
        proc = _run_cli(
            "discover", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--trace-dir", str(out),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        created = json.loads(proc.stdout)
        self.assertTrue(created["created"])
        self.assertEqual(created["status"], "candidate")
        self.assertTrue(self.store.is_file())
        proc2 = _run_cli(
            "discover", "--store", str(self.store), "--project", "proj-a",
            "--environment", "test", "--version", "v1", "--trace-dir", str(out),
        )
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        again = json.loads(proc2.stdout)
        self.assertFalse(again["created"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(self._load()["templates"]), 1)


if __name__ == "__main__":
    unittest.main()
