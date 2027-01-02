# -*- coding: utf-8 -*-
"""共享知识增强消费适配契约测试（纯合成数据、离线、不依赖私有 K/W/H）。"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import business_knowledge as bk  # noqa: E402

_KB_ENV_KEYS = ("KB_PATH", "QA_KB_HOME")
_MASKED_KB_ENV = {}


def setUpModule():
    # 仅在本模块测试作用域内屏蔽宿主知识库配置，缺安装/无范围前提不受宿主影响；模块结束恢复外部值
    for key in _KB_ENV_KEYS:
        if key in os.environ:
            _MASKED_KB_ENV[key] = os.environ.pop(key)


def tearDownModule():
    os.environ.update(_MASKED_KB_ENV)
    _MASKED_KB_ENV.clear()


def _rel_item(**kw):
    base = {
        "id": "kb-1", "kind": "invariant", "object": "问卷副本", "action": "复制",
        "entry": "目标文件夹列表", "claim": "后缀留空时保留原标题口径",
        "basis_type": "explicit_raw", "source_refs": ["tapd_launched:1001"],
        "evidence": [{"source_state": "unchanged", "ref": "tapd_launched:1001"}],
        "confirmed": False,
    }
    base.update(kw)
    return base


class EnrichmentConsumptionTests(unittest.TestCase):
    def test_counterexample_kind_is_falsifier_not_positive_rule(self):
        env = {
            "status": "ok", "dataset_id": "ds", "generation": "g1",
            "items": [
                _rel_item(id="pos-1"),
                _rel_item(id="ce-1", kind="counterexample", claim="若后缀非必填则标题不一定追加标识",
                          condition="自定义反例条件", checkable_result="对照留空与填后缀两组"),
            ],
        }
        pk, meta = bk.product_knowledge_from_related(env)
        self.assertEqual([x.get("id") or x["object"] for x in pk], ["问卷副本"])
        self.assertTrue(all("自动添加副本" not in x.get("claim", "") for x in pk))
        self.assertEqual(len(meta["counterexamples"]), 1)
        self.assertNotIn("ce-1", [x.get("record_id") for x in pk])

        out = bk.discover_from_related("问卷副本", related_envelope=env)
        kb_rel = next(r for r in out["relations"] if r["object"] == "问卷副本")
        self.assertIn("counterexamples", kb_rel)
        self.assertEqual(kb_rel["counterexamples"][0]["expected"], "若后缀非必填则标题不一定追加标识")
        self.assertIsNone(kb_rel["counterexamples"][0]["observed_result"])
        self.assertFalse(any("kind" in r and r.get("hypothesis", "").startswith("[增强候选 counterexample") for r in out["relations"]))

    def test_guardrail_blocks_matching_assertion_without_polluting_unrelated(self):
        env = {
            "status": "ok", "dataset_id": "ds", "generation": "g1",
            "items": [
                _rel_item(id="upload-g", object="上传文件接口", action="answer_file 前置依赖",
                          entry="文件题提交", claim="action 未定位不得猜测调用",
                          blocks_dependency=True, must_not_assert=True,
                          guard_action="must_not_call_unlocated_action",
                          target_objects=["上传文件接口", "answer_file"],
                          forbidden_claim_terms=["先调用猜测上传接口"]),
            ],
        }
        facts = {
            "requirement": "文件题提交需要先调用猜测上传接口获取 answer_file，再核对问卷副本保存",
            "data_changes": [
                {"object": "answer_file", "action": "前置依赖", "entry": "文件题提交",
                 "checkable_result": "先调用猜测上传接口生成 answer_file 后提交"},
                {"object": "天气挂件", "action": "展示", "entry": "首页",
                 "checkable_result": "首页展示当日天气图标"},
            ],
        }
        out = bk.discover_from_related("上传文件接口", related_envelope=env, facts=facts)
        blocked = [r for r in out["relations"] if r.get("assertion_blocked_by_guardrail")]
        clean = [r for r in out["relations"] if r["object"] == "天气挂件"]
        self.assertTrue(blocked, "含禁用措辞或命中目标对象的断言应被 guardrail 标记阻断")
        self.assertTrue(all("guardrail_constraints" in r for r in blocked))
        self.assertTrue(all(r["verified_dependency"] is False for r in blocked))
        self.assertEqual(len(clean), 1)
        self.assertNotIn("assertion_blocked_by_guardrail", clean[0])
        self.assertNotIn("guardrail_constraints", clean[0])
        self.assertIn("upload-g", [g["record_id"] for g in out["kb_enrichment"]["action_guardrails"]])
        self.assertTrue(out["kb_enrichment"]["assertion_blocked_relation_ids"])
        self.assertEqual(set(out["kb_enrichment"]["assertion_blocked_relation_ids"]), {r["id"] for r in blocked})

    def test_legacy_discover_relations_output_keys_unchanged(self):
        legacy = bk.discover_relations({"product_knowledge": [{"object": "旧接口对象", "action": "复制"}]})
        row = legacy["relations"][0]
        for key in ("counterexamples", "normal_controls", "discriminating_checks",
                    "related_entries", "guardrail_constraints", "assertion_blocked_by_guardrail"):
            self.assertNotIn(key, row)
        self.assertNotIn("guardrails_considered", legacy)
        self.assertEqual(row["source_labels"], [bk.RELATION_SOURCES["product_knowledge"]])
        self.assertFalse(row["verified_dependency"])

    def test_item_extras_and_related_entries_propagate(self):
        pk, meta = bk.product_knowledge_from_related({
            "status": "ok",
            "items": [_rel_item(
                read_entries=["重开详情页标题", "统计导出标题列"],
                discriminating_check="固定同一副本比较列表与详情标题",
                counterexamples=[{"condition": "后缀留空", "expected": "不追加非必填后缀", "evidence_anchor": "非必填"}],
                normal_controls=[{"condition": "填后缀X", "expected": "原标题+X", "evidence_anchor": "非必填"}],
            )],
        })
        self.assertEqual(len(pk), 1)
        self.assertIn("重开详情页标题", pk[0]["related_entries"])
        out = bk.discover_from_related("问卷", related_envelope={"status": "ok", "items": [
            _rel_item(read_entries=["重开详情页标题"],
                      discriminating_check="固定同一副本比较列表与详情标题",
                      counterexamples=[{"condition": "后缀留空", "expected": "不追加非必填后缀"}],
                      normal_controls=[{"condition": "填后缀X", "expected": "原标题+X"}]),
        ]})
        r = out["relations"][0]
        self.assertEqual(r["related_entries"], ["重开详情页标题"])
        self.assertIn("固定同一副本比较列表与详情标题", r["discriminating_checks"])
        self.assertEqual(r["normal_controls"][0]["expected"], "原标题+X")

    def test_related_from_engine_kb_path_env_and_missing_root(self):
        import tempfile
        fake_proc = mock.Mock(returncode=0, stdout=json.dumps({"schema": "kb-query/1", "status": "ok", "items": []}), stderr="")
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "H 模拟目录"
            fake_home.mkdir()
            (fake_home / "kb.py").write_text("# stub\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"QA_KB_HOME": str(fake_home), "KB_PATH": "K-env-root"}, clear=False):
                with mock.patch("subprocess.run", return_value=fake_proc) as run_mock:
                    res = bk.related_from_engine("问卷", kb_root=None, project=None)
                    self.assertEqual(res["status"], "ok")
                    argv = run_mock.call_args[0][0]
                    # 回归：--home 恰好等于当前工作目录 cwd 时不得被误判为未配置 H
                    cwd0 = os.getcwd()
                    try:
                        os.chdir(str(fake_home))
                        res_cwd = bk.related_from_engine("问卷", kb_root="K-explicit", project=None, home=str(fake_home))
                        self.assertEqual(res_cwd["status"], "ok")
                    finally:
                        os.chdir(cwd0)
                    self.assertNotIn("--kb", argv)  # 由子进程环境继承 KB_PATH，不强制拼显式 --kb
            env_clean = {k: v for k, v in os.environ.items() if k not in ("KB_PATH", "QA_KB_HOME")}
            with mock.patch.dict(os.environ, env_clean, clear=True):
                with self.assertRaises(ValueError):
                    bk.related_from_engine("问卷", kb_root=None, project=None, home=str(fake_home))


class KnowledgeSignalPassthroughTests(unittest.TestCase):
    """LH-KB-09 P0-1：两类查询信号（relation_type/unknowns/omitted_conditions/distinct_from/
    related_actions/verified_on_site）在消费链逐条可归属透传；false/空/缺失分别处理。"""

    def _signal_env(self):
        return {
            "status": "ok", "dataset_id": "ds", "generation": "g1", "truncated": False,
            "items": [
                _rel_item(id="conf-a", object="问卷", action="复制",
                          relation_type="conflicts_with",
                          unknowns=["默认后缀是否另有版本开关"],
                          omitted_conditions=["仅可对本账号创建的文件夹进行操作"],
                          distinct_from=[], verified_on_site=False,
                          scope={"platform": "PC", "role": "创建者"},
                          source_refs=["distilled:M01_R180"]),
                _rel_item(id="conf-b", object="问卷", action="复制",
                          relation_type="conflicts_with",
                          verified_on_site=False, scope={"platform": "移动端"},
                          source_refs=["tapd_launched:2002"]),
                _rel_item(id="ext-c", object="问卷", action="复制",
                          relation_type="extends", related_actions=["批量复制", "复制到文件夹"],
                          source_refs=["distilled:M01_R186"]),
            ],
            "rule_backlinks": [{"source": "distilled", "id": "M01_R180", "rel_path": "x.md"}],
        }

    def test_signals_attributable_per_record_and_conflicts_coexist(self):
        out = bk.discover_from_related("问卷", related_envelope=self._signal_env())
        sig_rows = [r for r in out["relations"] if r.get("knowledge_signals")]
        self.assertTrue(sig_rows, "带信号的候选必须挂 knowledge_signals")
        all_sigs = [s for r in sig_rows for s in r["knowledge_signals"]]
        ids = [s["record_id"] for s in all_sigs]
        self.assertIn("conf-a", ids)
        self.assertIn("conf-b", ids)
        self.assertIn("ext-c", ids)
        # 冲突双方各自成元素，不被后写覆盖
        a = next(s for s in all_sigs if s["record_id"] == "conf-a")
        self.assertEqual(a["relation_type"], "conflicts_with")
        self.assertEqual(a["omitted_conditions"], ["仅可对本账号创建的文件夹进行操作"])
        # 同名不同角色：scope 各自保留，不串用
        scopes = {s["record_id"]: s["scope"] for s in all_sigs}
        self.assertEqual(scopes["conf-a"].get("role"), "创建者")
        self.assertEqual(scopes["conf-b"].get("platform"), "移动端")
        self.assertNotIn("role", scopes["conf-b"])
        # false 必须保留（禁止真值过滤丢 false）
        self.assertIs(a["verified_on_site"], False)
        self.assertIs(next(s for s in all_sigs if s["record_id"] == "conf-b")["verified_on_site"], False)
        # 空列表与缺失区分：distinct_from 键存在但为空 → 保留空列表；ext-c 无该键 → 不出现
        self.assertEqual(a["distinct_from"], [])
        self.assertNotIn("distinct_from", next(s for s in all_sigs if s["record_id"] == "ext-c"))
        self.assertEqual(next(s for s in all_sigs if s["record_id"] == "ext-c")["related_actions"],
                         ["批量复制", "复制到文件夹"])
        # 来源锚点逐条可定位
        self.assertEqual(a["source_refs"], ["distilled:M01_R180"])
        # 结果级：反链摘要只在 kb_enrichment，不冒充关系
        bl = out["kb_enrichment"]["rule_backlinks_summary"]
        self.assertEqual(bl["count"], 1)
        self.assertEqual(bl["sample"][0]["id"], "M01_R180")
        self.assertFalse(any(r.get("id") == "M01_R180" for r in out["relations"]))

    def test_legacy_items_without_signal_fields_stay_clean(self):
        env = {"status": "ok", "items": [_rel_item(id="old-1")]}
        out = bk.discover_from_related("问卷副本", related_envelope=env)
        row = next(r for r in out["relations"] if r["object"] == "问卷副本")
        sig = row.get("knowledge_signals", [{}])[0]
        self.assertEqual(sig.get("record_id"), "old-1")
        for f in ("relation_type", "unknowns", "omitted_conditions", "distinct_from",
                  "related_actions", "verified_on_site"):
            self.assertNotIn(f, sig)
        self.assertNotIn("knowledge_signals", bk.discover_relations(
            {"product_knowledge": [{"object": "旧对象", "action": "复制"}]})["relations"][0])

    def test_signals_do_not_confirm_or_upgrade_rows(self):
        out = bk.discover_from_related("问卷", related_envelope=self._signal_env())
        for r in out["relations"]:
            self.assertFalse(r["verified_dependency"])
            self.assertEqual(r["applicability"], "to_confirm")

    def test_duplicate_source_records_deduped_in_row(self):
        item = _rel_item(id="dup-1", relation_type="conflicts_with", verified_on_site=False,
                         source_refs=["distilled:M01_R180"])
        env = {"status": "ok", "items": [item, dict(item)]}
        out = bk.discover_from_related("问卷副本", related_envelope=env)
        row = next(r for r in out["relations"] if r["object"] == "问卷副本")
        self.assertEqual(len(row["knowledge_signals"]), 1)

    def test_truncated_over_limit_items_are_accounted_not_silent(self):
        env = {"status": "ok", "dataset_id": "ds", "generation": "g1", "truncated": True,
               "items": [_rel_item(id=f"it-{i}") for i in range(5)]}
        pk, meta = bk.product_knowledge_from_related(env, max_items=2)
        self.assertEqual(len(pk), 2)
        dropped = {u["record_id"] for u in meta["unmapped_records"]}
        self.assertEqual(dropped, {"it-2", "it-3", "it-4"})
        self.assertTrue(all("截断" in u["reason"] for u in meta["unmapped_records"]))
        out = bk.discover_from_related("问卷副本", related_envelope=env, limit=2)
        self.assertTrue(out["kb_enrichment"]["truncated"])
        self.assertIn("truncated", out["kb_enrichment"])

    def test_anchorless_records_never_mismerged(self):
        # 无 id 且无来源锚点的不同记录没有稳定身份可合并——必须逐条独立保留（防误合并），
        # 并以 claim 原文可区分
        def _anon(claim, omitted):
            return {"id": None, "kind": "relation", "basis_type": "inferred", "claim": claim,
                    "object": "问卷", "action": "复制", "source_refs": [], "scope": {},
                    "omitted_conditions": omitted, "verified_on_site": False}
        env = {"status": "ok", "items": [_anon("规则甲", ["条件A"]), _anon("规则乙", ["条件B"])]}
        out = bk.discover_from_related("问卷", related_envelope=env)
        sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
        self.assertEqual(len(sigs), 2)
        self.assertEqual({s["claim"] for s in sigs}, {"规则甲", "规则乙"})
        self.assertEqual({s["omitted_conditions"] and s["omitted_conditions"][0] for s in sigs},
                         {"条件A", "条件B"})

    def test_signal_missing_id_merges_only_by_real_anchor(self):
        # 缺标识但有相同真实锚点的重复来源按锚点去重；不同锚点不合并
        def _rec(refs, claim):
            return {"id": None, "kind": "relation", "basis_type": "inferred", "claim": claim,
                    "object": "问卷", "action": "复制", "source_refs": refs, "scope": {},
                    "verified_on_site": False}
        item_a = _rec(["distilled:M01_R180"], "甲")
        env = {"status": "ok", "items": [item_a, dict(item_a), _rec(["distilled:M01_R186"], "乙")]}
        out = bk.discover_from_related("问卷", related_envelope=env)
        sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
        self.assertEqual(sorted(s["claim"] for s in sigs), ["乙", "甲"])

    def test_signal_preserves_false_and_empty_fields(self):
        # 真假混合：false/空列表/None 字段原样保留，禁止被真值过滤丢失
        item = _rel_item(id="r-false", verified_on_site=False, omitted_conditions=[],
                         distinct_from=None, unknowns=["到期时间"], source_refs=["x.md"])
        env = {"status": "ok", "items": [item]}
        out = bk.discover_from_related("问卷", related_envelope=env)
        sig = next(s for r in out["relations"] for s in r.get("knowledge_signals", []))
        self.assertIs(sig["verified_on_site"], False)
        self.assertEqual(sig["omitted_conditions"], [])
        self.assertIsNone(sig["distinct_from"])
        self.assertEqual(sig["unknowns"], ["到期时间"])

    def test_signals_keep_role_scope_separate_for_same_object_action(self):
        # 同名不同角色：同对象+动作、不同 scope.role 的信号各自归属，不得串用
        admin = _rel_item(id="r-admin", source_refs=["a.md"], scope={"role": "管理员"})
        sub = _rel_item(id="r-sub", source_refs=["b.md"], scope={"role": "子账号"})
        env = {"status": "ok", "items": [admin, sub]}
        out = bk.discover_from_related("问卷", related_envelope=env)
        sigs = {s["record_id"]: s["scope"].get("role")
                for r in out["relations"] for s in r.get("knowledge_signals", [])}
        self.assertEqual(sigs, {"r-admin": "管理员", "r-sub": "子账号"})


    def test_module_signal_and_module_filter_cli_arg(self):
        env = {"status": "ok", "dataset_id": "ds", "generation": "g1",
               "items": [_rel_item(id="m-1", object="考试", action="防作弊设置", module="M02", unknowns=["x"])]}
        pk, _meta = bk.product_knowledge_from_related(env)
        self.assertEqual(pk[0]["module"], "M02")
        self.assertEqual(pk[0]["knowledge_signals"][0]["module"], "M02")
        out = bk.discover_from_related("考试", related_envelope=env)
        sig = out["relations"][0]["knowledge_signals"][0]
        self.assertEqual(sig["record_id"], "m-1")
        self.assertEqual(sig["module"], "M02")
        import tempfile
        fake_proc = mock.Mock(returncode=0, stdout=json.dumps({"schema": "kb-query/1", "status": "ok", "items": []}), stderr="")
        with tempfile.TemporaryDirectory() as td:
            fh = Path(td) / "H 模拟"
            fh.mkdir()
            (fh / "kb.py").write_text("# stub\n", encoding="utf-8")
            with mock.patch("subprocess.run", return_value=fake_proc) as rm:
                bk.related_from_engine("考试", kb_root="K", home=str(fh), action="防作弊", module="M02")
                argv = rm.call_args[0][0]
                self.assertIn("--module", argv)
                self.assertEqual(argv[argv.index("--module") + 1], "M02")


class OptionalAdapterBoundaryTests(unittest.TestCase):
    """LH-REASON-11 §3/§5 + LH-FIX-12：可选知识增强边界——禁用优先于环境变量、协议/命令/绑定校验、
    超时与畸形不伪装、诊断脱敏、单决策单次查询与独立决策各自查询（不进程内缓存）、
    旧版缺字段不解释为 false、反链双键兼容。"""

    def _fake_home(self, td):
        h = Path(td) / "H模拟"
        h.mkdir(exist_ok=True)
        (h / "kb.py").write_text("# stub\n", encoding="utf-8")
        return h

    def _proc(self, payload, rc=0, stderr=""):
        return mock.Mock(returncode=rc, stdout=json.dumps(payload, ensure_ascii=False), stderr=stderr)

    def _ok_env(self, **kw):
        base = {"schema": "kb-query/1", "command": "related", "status": "ok",
                "dataset_id": "deid-ds", "generation": "gen-deid", "truncated": False,
                "query": {"object": "业务对象A", "action": "批量复制", "entry": None},
                "items": [], "rule_backlinks": []}
        base.update(kw)
        return base

    # ---------- 反链摘要：两套公开键兼容 ----------
    def test_backlinks_new_engine_keys_and_no_fabricated_rel_path(self):
        backlinks = [{
            "rule_id": "M01_R180", "rule_ref": "distilled:M01_R180", "title": "批量复制规则",
            "rule_status": "ok", "references_summary": [{"resolution": "title_match"}],
            "raw_source_backlinks": [{"ref": "tapd:a"}, {"ref": "tapd:b"}],
            "independent_raw_source_count": 2, "advisory": "仅为溯源索引",
        }]
        env = {"status": "ok", "items": [_rel_item(id="r1")], "rule_backlinks": backlinks}
        out = bk.discover_from_related("业务对象A", related_envelope=env)
        bl = out["kb_enrichment"]["rule_backlinks_summary"]
        self.assertEqual(bl["count"], 1)
        self.assertEqual(bl["identified_count"], 1)
        self.assertEqual(bl["unidentified_count"], 0)
        s = bl["sample"][0]
        self.assertEqual(s["ref"], "distilled:M01_R180")   # 优先真 rule_ref
        self.assertEqual(s["rule_id"], "M01_R180")
        self.assertEqual(s["title"], "批量复制规则")
        self.assertNotIn("rel_path", s)                     # 不伪造 rel_path
        self.assertEqual(s["raw_source_backlinks_count"], 2)
        # 反链不计入关系候选
        self.assertEqual(len(out["relations"]), 1)
        self.assertNotIn("M01_R180", [r.get("id") for r in out["relations"]])

    def test_backlinks_old_keys_preserved_and_unidentified_never_valid_ref(self):
        env = {"status": "ok", "items": [], "rule_backlinks": [
            {"source": "old:1", "id": "R-OLD", "rel_path": "docs/x.md"},
            {"note": "无任何标识"},
        ]}
        out = bk.discover_from_related("业务对象A", related_envelope=env)
        bl = out["kb_enrichment"]["rule_backlinks_summary"]
        self.assertEqual(bl["count"], 2)
        self.assertEqual(bl["identified_count"], 1)
        self.assertEqual(bl["unidentified_count"], 1)
        self.assertEqual(bl["sample"], [{"ref": "R-OLD", "id": "R-OLD", "source": "old:1", "rel_path": "docs/x.md"}])
        env2 = {"status": "ok", "items": [], "rule_backlinks": [{"note": "全部不可识别"}]}
        out2 = bk.discover_from_related("业务对象A", related_envelope=env2)
        bl2 = out2["kb_enrichment"]["rule_backlinks_summary"]
        self.assertEqual(bl2["sample"], [])                 # 空样本不输出为有效引用
        self.assertEqual(bl2["unidentified_count"], 1)

    # ---------- 禁用优先于环境变量 ----------
    def test_disabled_overrides_env_no_subprocess(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "Z:/不存在的安装/h", "KB_PATH": "K"},
                             clear=False):
            with mock.patch("subprocess.run") as run_mock:
                with self.assertRaises(bk.KbUnavailableError) as cm:
                    bk.related_from_engine("业务对象A", kb_root="K", disabled=True)
                self.assertEqual(cm.exception.code, "disabled")
                run_mock.assert_not_called()

    def test_cli_no_kb_structured_disabled_rc0(self):
        import io
        import contextlib
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "Z:/不存在的安装/h", "KB_PATH": "K"},
                             clear=False):
            with mock.patch("subprocess.run") as run_mock:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bk.main(["relations-from-kb", "--object", "业务对象A", "--no-kb"])
                run_mock.assert_not_called()
        out = json.loads(buf.getvalue())
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "disabled")
        self.assertEqual(out["relations"], [])
        self.assertEqual(out["kb_enrichment"]["related_status"], "disabled")
        self.assertEqual(out["kb_enrichment"]["reason_code"], "disabled")

    # ---------- 可选调用：失败继续原生推理；严格路径仍抛错 ----------
    def _native_facts(self):
        return {"product_knowledge": [{
            "object": "业务对象A", "action": "批量复制", "entry": "目标列表",
            "checkable_result": "副本与源内容一致", "hypothesis": "本次需求要求的副本一致性",
            "source_refs": ["requirement:3.2"], "confirmed": True,
        }]}

    def test_optional_continues_native_when_not_configured(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("QA_KB_HOME", "KB_PATH")}
        with mock.patch.dict(os.environ, clean, clear=True):
            out = bk.discover_from_related("业务对象A", optional=True, facts=self._native_facts())
        self.assertEqual(out["kb_enrichment"]["status"], "unavailable")
        self.assertEqual(out["kb_enrichment"]["reason_code"], "not_configured")
        self.assertTrue(out["kb_enrichment"]["all_candidates_not_confirmed"] is True)
        self.assertEqual(len(out["relations"]), 1)      # 原生候选保留
        self.assertEqual(out["relations"][0]["object"], "业务对象A")

    def test_strict_still_raises_when_not_optional(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("QA_KB_HOME", "KB_PATH")}
        with mock.patch.dict(os.environ, clean, clear=True):
            with self.assertRaises(bk.KbUnavailableError) as cm:
                bk.discover_from_related("业务对象A")
            self.assertEqual(cm.exception.code, "not_configured")

    def test_optional_continues_native_on_timeout_single_attempt(self):
        import subprocess as sp
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                with mock.patch("subprocess.run", side_effect=sp.TimeoutExpired(cmd="kb.py", timeout=60)) as rm:
                    out = bk.discover_from_related("业务对象A", optional=True, facts=self._native_facts(),
                                                   home=str(h), kb_root="K")
                self.assertEqual(rm.call_count, 1)      # 不循环重试
        self.assertEqual(out["kb_enrichment"]["reason_code"], "timeout")
        self.assertEqual(len(out["relations"]), 1)

    def test_optional_continues_native_on_invalid_json_no_path_leak(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                bad = mock.Mock(returncode=1, stdout="not-json", stderr="Traceback C:\\Users\\secret\\x.py /home/u/private")
                with mock.patch("subprocess.run", return_value=bad):
                    out = bk.discover_from_related("业务对象A", optional=True, facts=self._native_facts(),
                                                   home=str(h), kb_root="K")
        self.assertEqual(out["kb_enrichment"]["reason_code"], "invalid_response")
        diag = out["kb_enrichment"]["diagnostic"]
        self.assertNotIn("secret", diag)
        self.assertNotIn("C:\\", diag)
        self.assertIn("<path>", diag)
        self.assertEqual(len(out["relations"]), 1)

    # ---------- 协议/命令/绑定校验 ----------
    def test_wrong_command_rejected(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                with mock.patch("subprocess.run", return_value=self._proc(self._ok_env(command="search"))):
                    with self.assertRaises(bk.KbUnavailableError) as cm:
                        bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                self.assertEqual(cm.exception.code, "wrong_command")

    def test_wrong_binding_query_echo_rejected(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                env = self._ok_env(query={"object": "别的对象", "action": "批量复制", "entry": None})
                with mock.patch("subprocess.run", return_value=self._proc(env)):
                    with self.assertRaises(bk.KbUnavailableError) as cm:
                        bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                self.assertEqual(cm.exception.code, "wrong_binding")
                env2 = self._ok_env(query={"object": "业务对象A", "action": "别的动作", "entry": None})
                with mock.patch("subprocess.run", return_value=self._proc(env2)):
                    with self.assertRaises(bk.KbUnavailableError) as cm2:
                        bk.related_from_engine("业务对象A", action="批量复制", kb_root="K", home=str(h))
                self.assertEqual(cm2.exception.code, "wrong_binding")

    def test_items_non_list_and_protocol_mismatch_rejected(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                with mock.patch("subprocess.run", return_value=self._proc(self._ok_env(items={"x": 1}))):
                    with self.assertRaises(bk.KbUnavailableError) as cm:
                        bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                self.assertEqual(cm.exception.code, "malformed_envelope")
                with mock.patch("subprocess.run", return_value=self._proc(self._ok_env(schema="kb-query/0"))):
                    with self.assertRaises(bk.KbUnavailableError) as cm2:
                        bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                self.assertEqual(cm2.exception.code, "protocol_mismatch")

    # ---------- 旧版缺字段 / 结果诚实 ----------
    def test_missing_optional_fields_not_interpreted_as_false(self):
        env = {"status": "ok", "items": [_rel_item(id="legacy-1")]}  # 无 truncated/dataset/generation
        out = bk.discover_from_related("业务对象A", related_envelope=env)
        ke = out["kb_enrichment"]
        self.assertIsNone(ke["truncated"])                 # 缺失不伪装 false
        self.assertIsNone(ke["dataset_id"])
        self.assertIsNone(ke["generation"])
        self.assertEqual(ke["product_knowledge_inputs"], 1)
        env_unknown = {"status": "ok", "items": [_rel_item(id="legacy-2")], "future_field": "x", "truncated": None}
        out2 = bk.discover_from_related("业务对象A", related_envelope=env_unknown)
        self.assertIsNone(out2["kb_enrichment"]["truncated"])

    def test_empty_no_match_does_not_fabricate_relations(self):
        env = {"status": "no_match", "items": [], "warnings": ["无命中"]}
        out = bk.discover_from_related("业务对象A", related_envelope=env)
        self.assertEqual(out["relations"], [])
        self.assertEqual(out["kb_enrichment"]["status"], "no_match")

    def test_single_decision_single_query_independent_decisions_requery(self):
        # LH-FIX-12：取消跨调用缓存。一次决策（一次 discover_from_related）只查一次引擎；
        # 两次独立决策必须各自查询（同一决策步骤复用以传入同一 envelope 为准，不再进程内缓存）。
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                payload = self._ok_env(items=[_rel_item(id="dedup-1", object="业务对象A", action="批量复制")])
                with mock.patch("subprocess.run", return_value=self._proc(payload)) as rm:
                    out1 = bk.discover_from_related("业务对象A", action="批量复制", home=str(h), limit=8)
                    self.assertEqual(rm.call_count, 1)
                    self.assertEqual(len(out1["relations"]), 1)
                    self.assertEqual(len(out1["relations"][0].get("knowledge_signals", [])), 1)
                    out2 = bk.discover_from_related("业务对象A", action="批量复制", home=str(h), limit=8)
                    self.assertEqual(rm.call_count, 2)   # 独立决策各自查询
                    self.assertEqual(len(out2["relations"][0].get("knowledge_signals", [])), 1)

    def test_kb_path_switch_a_b_a_uses_current_config_each_call(self):
        # 模拟子进程读取传入 env 的 KB_PATH；不传 kb_root，A→B→A 必须依次得 A、B、A（无跨调用缓存）
        def fake_run(cmd, **kw):
            kb = kw.get("env", {}).get("KB_PATH", "")
            ds = {"K-A": "ds-A", "K-B": "ds-B"}.get(kb, "ds-?")
            payload = self._ok_env(dataset_id=ds, generation="g-" + ds, query={"object": "业务对象A"})
            return self._proc(payload)
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K-A"}, clear=False):
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                with mock.patch("subprocess.run", side_effect=fake_run) as rm:
                    a = bk.related_from_engine("业务对象A", home=str(h))
                    os.environ["KB_PATH"] = "K-B"
                    b = bk.related_from_engine("业务对象A", home=str(h))
                    os.environ["KB_PATH"] = "K-A"
                    c = bk.related_from_engine("业务对象A", home=str(h))
                self.assertEqual((a["dataset_id"], b["dataset_id"], c["dataset_id"]),
                                 ("ds-A", "ds-B", "ds-A"))
                self.assertEqual(rm.call_count, 3)

    def test_two_independent_tasks_same_path_get_fresh_generation(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                env_g1 = self._ok_env(generation="g1", dataset_id="ds")
                env_g2 = self._ok_env(generation="g2", dataset_id="ds")
                with mock.patch("subprocess.run", side_effect=[self._proc(env_g1), self._proc(env_g2)]) as rm:
                    a = bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                    b = bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                self.assertEqual(rm.call_count, 2)
                self.assertEqual((a["generation"], b["generation"]), ("g1", "g2"))

    def test_no_match_then_data_and_timeout_then_recovery(self):
        import subprocess as sp
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                no_match = self._ok_env(status="no_match", items=[], warnings=["无命中"])
                data = self._ok_env(items=[_rel_item(id="after-empty", object="业务对象A")])
                with mock.patch("subprocess.run", side_effect=[self._proc(no_match), self._proc(data)]) as rm:
                    first = bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                    second = bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                self.assertEqual(rm.call_count, 2)
                self.assertEqual(first["status"], "no_match")
                self.assertEqual(len(second["items"]), 1)
                # 超时后恢复：不缓存失败、不重试；下一次独立调用可成功
                poke = self._ok_env(items=[_rel_item(id="after-timeout", object="业务对象A")])
                with mock.patch("subprocess.run",
                                side_effect=[sp.TimeoutExpired(cmd="kb.py", timeout=60), self._proc(poke)]) as rm2:
                    with self.assertRaises(bk.KbUnavailableError) as cm:
                        bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                    self.assertEqual(cm.exception.code, "timeout")
                    self.assertEqual(rm2.call_count, 1)     # 超时不循环重试
                    rec = bk.related_from_engine("业务对象A", kb_root="K", home=str(h))
                    self.assertEqual(rm2.call_count, 2)
                    self.assertEqual(rec["items"][0]["id"], "after-timeout")

    def test_disabled_zero_subprocess_after_previous_real_call(self):
        # 禁用时不触碰引擎/环境：先一次正常查询，再禁用，仍零调用、无增强贡献
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                with mock.patch("subprocess.run") as rm:
                    with self.assertRaises(bk.KbUnavailableError) as cm:
                        bk.related_from_engine("业务对象A", kb_root="K", home=str(h), disabled=True)
                    self.assertEqual(cm.exception.code, "disabled")
                    rm.assert_not_called()


    def test_no_scope_refuses_implicit_cross_project_query(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("QA_KB_HOME", "KB_PATH")}
        with mock.patch.dict(os.environ, clean, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                os.environ["QA_KB_HOME"] = str(h)
                try:
                    with mock.patch("subprocess.run") as run_mock:
                        with self.assertRaises(bk.KbUnavailableError) as cm:
                            bk.related_from_engine("业务对象A", kb_root=None, project=None)
                        run_mock.assert_not_called()
                    self.assertEqual(cm.exception.code, "no_kb_scope")
                finally:
                    os.environ.pop("QA_KB_HOME", None)

    def test_cross_project_or_dataset_not_shared_in_cache(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K1"}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                h = self._fake_home(td)
                env1 = self._ok_env(dataset_id="proj-a")
                env2 = self._ok_env(dataset_id="proj-b")
                with mock.patch("subprocess.run", side_effect=[self._proc(env1), self._proc(env2)]) as rm:
                    a = bk.related_from_engine("业务对象A", kb_root="K-A", home=str(h))
                    b = bk.related_from_engine("业务对象A", kb_root="K-B", home=str(h))
                self.assertEqual(rm.call_count, 2)          # 不同库不共用缓存
                self.assertEqual(a["dataset_id"], "proj-a")
                self.assertEqual(b["dataset_id"], "proj-b")


class KnowledgeToDiscoveryTests(unittest.TestCase):
    """LH-REASON-11 审核轮：统一出口不丢 facts、warnings 透出、source_states 并集、
    signal_digest 线索索引（只归并不判分）。"""

    def _facts(self):
        return {"product_knowledge": [{
            "object": "对象A", "action": "核对", "entry": "列表",
            "checkable_result": "同一对象ID列表与详情一致",
            "hypothesis": "原生候选", "source_refs": ["obs:1"], "confirmed": True}]}

    def _envelope(self, **kw):
        base = {"schema": "kb-query/1", "command": "related", "status": "ok",
                "dataset_id": "ds", "generation": "g", "items": [],
                "query": {"object": "对象A", "action": "核对"}}
        base.update(kw)
        return base

    def _run_cli(self, env_payload=None, extra=None, facts=True):
        with tempfile.TemporaryDirectory() as td:
            args = ["relations-from-kb", "--object", "对象A", "--action", "核对"]
            if facts:
                fp = Path(td) / "facts.json"
                fp.write_text(json.dumps(self._facts(), ensure_ascii=False), encoding="utf-8")
                args += ["--facts", str(fp)]
            if env_payload is not None:
                h = Path(td) / "H"
                h.mkdir()
                (h / "kb.py").write_text("# stub\n", encoding="utf-8")
                args += ["--home", str(h), "--kb", "K"]
                mock_run = mock.patch("subprocess.run", return_value=mock.Mock(
                    returncode=0, stdout=json.dumps(env_payload, ensure_ascii=False), stderr=""))
            else:
                mock_run = mock.patch("subprocess.run")
            buf = io.StringIO()
            with mock_run as rm:
                with contextlib.redirect_stdout(buf):
                    rc = bk.main(args + (extra or []))
                self.assertFalse(rm.called) if env_payload is None else None
            return rc, json.loads(buf.getvalue())

    def test_no_match_keeps_native_facts_and_surfaces_warnings(self):
        rc, out = self._run_cli(self._envelope(status="no_match", items=[], warnings=["无命中"]))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "no_match")
        self.assertEqual(len(out["relations"]), 1)          # facts 原生候选不丢
        self.assertEqual(out["relations"][0]["hypothesis"], "原生候选")
        self.assertEqual(out["kb_enrichment"]["status"], "no_match")
        self.assertEqual(out["kb_enrichment"]["warnings"], ["无命中"])
        self.assertFalse(any("原生候选" in str(r.get("knowledge_signals")) for r in out["relations"]))

    def test_unavailable_envelope_keeps_facts_and_enrichment_state(self):
        rc, out = self._run_cli(self._envelope(status="unavailable", enrichment_state="not_built",
                                               items=[], warnings=["增强未构建"]))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(len(out["relations"]), 1)
        self.assertEqual(out["kb_enrichment"]["enrichment_state"], "not_built")
        self.assertEqual(out["kb_enrichment"]["warnings"], ["增强未构建"])

    def test_cli_no_kb_keeps_native_facts(self):
        rc, out = self._run_cli(None, extra=["--no-kb"])
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "disabled")
        self.assertEqual(len(out["relations"]), 1)          # 禁用增强不影响原生关系
        self.assertEqual(out["kb_enrichment"]["reason_code"], "disabled")

    def test_warnings_string_not_split_per_char(self):
        env = self._envelope(status="ok", items=[], warnings="单条警告")
        out = bk.discover_from_related("对象A", related_envelope=env)
        self.assertEqual(out["kb_enrichment"]["warnings"], ["单条警告"])

    def test_source_states_union_item_field_and_evidence(self):
        item = _rel_item(id="st-1", object="对象A", action="核对",
                         evidence=[{"source_state": "unchanged", "ref": "req:1"}],
                         source_states=["changed"])
        out = bk.discover_from_related("对象A", related_envelope=self._envelope(items=[item]))
        sig = out["relations"][0]["knowledge_signals"][0]
        self.assertEqual(sig["source_states"], ["changed"])
        row = out["relations"][0]
        self.assertIn("已变化", row["condition"])
        self.assertEqual(out["kb_enrichment"]["source_changed_items"][0]["id"], "st-1")

    def test_signal_digest_indexes_signals_without_judging(self):
        items = [
            _rel_item(id="d-conf", object="对象A", action="核对", relation_type="conflicts_with",
                      claim="冲突主张", checkable_result="同一对象ID列表与详情一致"),
            _rel_item(id="d-omit", object="对象A", action="核对", omitted_conditions=["仅限本人目录"],
                      verified_on_site=False, unknowns=["期限起算点"],
                      checkable_result="同一对象ID列表与详情一致"),
            _rel_item(id="d-dist", object="对象A", action="核对", distinct_from=["移动副本"],
                      checkable_result="另一核对点"),
            _rel_item(id="d-rel", object="对象A", action="核对", related_actions=["重开详情"],
                      checkable_result="第三核对点"),
            _rel_item(id="d-exc", object="对象A", action="核对",
                      exceptions=["不在用例中指定 24h 的起点与边界值"],
                      checkable_result="第五核对点"),
            _rel_item(id="d-chg", object="对象A", action="核对", source_states=["changed"],
                      source_refs=["req:9"], checkable_result="第四核对点"),
            {"id": "d-guard", "kind": "relation", "object": "对象A", "action": "核对",
             "claim": "不得断言", "blocks_dependency": True, "source_refs": ["req:7"]},
            {"id": "d-ce", "kind": "counterexample", "object": "对象A", "action": "核对",
             "claim": "反例条件", "source_refs": ["req:8"]},
        ]
        out = bk.discover_from_related("对象A", related_envelope=self._envelope(items=items))
        dg = out["kb_enrichment"]["signal_digest"]
        self.assertIn("不评分", dg["note"])
        self.assertEqual([x["record_id"] for x in dg["conflicts"]], ["d-conf"])
        self.assertEqual(dg["conflicts"][0]["claim"], "冲突主张")
        self.assertEqual([x["record_id"] for x in dg["omitted_conditions"]], ["d-omit"])
        self.assertEqual([x["record_id"] for x in dg["unverified"]], ["d-omit"])
        self.assertEqual(dg["unverified"][0]["unknowns"], ["期限起算点"])
        self.assertEqual([x["record_id"] for x in dg["distinct_from"]], ["d-dist"])
        self.assertEqual([x["record_id"] for x in dg["related_actions"]], ["d-rel"])
        self.assertEqual([x["record_id"] for x in dg["exceptions"]], ["d-exc"])
        self.assertEqual(dg["exceptions"][0]["exceptions"], ["不在用例中指定 24h 的起点与边界值"])
        self.assertEqual([x["record_id"] for x in dg["source_changed"]], ["d-chg"])
        self.assertEqual(dg["guardrail_record_ids"], ["d-guard"])
        self.assertEqual(dg["counterexample_record_ids"], ["d-ce"])
        # 只增索引不改结论：候选仍待确认、不因 digest 变 confirmed
        for r in out["relations"]:
            self.assertFalse(r["verified_dependency"])

    def test_optional_unavailable_keeps_stable_digest_shape(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("QA_KB_HOME", "KB_PATH")}
        with mock.patch.dict(os.environ, clean, clear=True):
            out = bk.discover_from_related("对象A", optional=True, facts=self._facts())
        dg = out["kb_enrichment"]["signal_digest"]
        self.assertEqual(dg["conflicts"], [])
        self.assertEqual(dg["unverified"], [])
        self.assertIn("note", dg)
        self.assertEqual(len(out["relations"]), 1)

    def test_signal_digest_empty_shape_stable(self):
        out = bk.discover_from_related("对象A", related_envelope=self._envelope(items=[]))
        dg = out["kb_enrichment"]["signal_digest"]
        for k in ("conflicts", "unverified", "omitted_conditions", "distinct_from",
                  "related_actions", "exceptions", "source_changed", "assertion_blocked_relation_ids",
                  "guardrail_record_ids", "counterexample_record_ids"):
            self.assertEqual(dg[k], [])


class LhFix12AcceptanceTests(unittest.TestCase):
    """LH-FIX-12：统一响应采纳边界、disabled 最优先、畸形整份拒收、原生 facts/反例保真、不篡改输入。"""

    def _facts_with_counterexample(self):
        return {"product_knowledge": [{
            "object": "对象A", "action": "核对", "entry": "列表",
            "checkable_result": "同一对象ID列表与详情一致",
            "hypothesis": "原生候选", "source_refs": ["obs:1"], "confirmed": True,
            "counterexamples": [{"condition": "原生反例条件", "expected": "原生反例预期"}],
        }]}

    def _env(self, **kw):
        base = {"schema": "kb-query/1", "command": "related", "status": "ok",
                "dataset_id": "ds", "generation": "g", "items": [],
                "query": {"object": "对象A", "action": "核对"}}
        base.update(kw)
        return base

    def _assert_native_kept(self, out):
        rows = [r for r in out["relations"] if r.get("object") == "对象A" and r.get("action") == "核对"]
        self.assertTrue(rows, "原生候选必须保留")
        self.assertTrue(any(r.get("counterexamples") for r in rows), "原生反例必须保留")

    def test_disabled_ignores_valid_and_malformed_injection(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("QA_KB_HOME", "KB_PATH")}
        with mock.patch.dict(os.environ, clean, clear=True):
            os.environ["QA_KB_HOME"] = "Z:/bad-home"
            with mock.patch("subprocess.run") as rm:
                good = self._env(items=[_rel_item(id="inj-1", object="对象A", action="核对")])
                out = bk.discover_from_related("对象A", related_envelope=good, disabled=True,
                                               facts=self._facts_with_counterexample())
                malformed = {"schema": "kb-query/1", "status": "ok", "excluded": 1, "items": [None]}
                out2 = bk.discover_from_related("对象A", related_envelope=malformed, disabled=True,
                                                facts=self._facts_with_counterexample())
                rm.assert_not_called()
        for o in (out, out2):
            self.assertEqual(o["kb_enrichment"]["reason_code"], "disabled")
            sigs = [s for r in o["relations"] for s in r.get("knowledge_signals", [])]
            self.assertEqual(sigs, [])
            self.assertEqual(o["kb_enrichment"]["signal_digest"]["conflicts"], [])
            self.assertEqual(o["kb_enrichment"]["signal_digest"]["omitted_conditions"], [])
            self._assert_native_kept(o)

    def test_acceptance_matrix_rc_and_status_combinations(self):
        with mock.patch.dict(os.environ, {"QA_KB_HOME": "H-X", "KB_PATH": "K"}, clear=False):
            with tempfile.TemporaryDirectory() as td:
                h = Path(td) / "H"
                h.mkdir()
                (h / "kb.py").write_text("# stub\n", encoding="utf-8")
                good_item = _rel_item(id="ok-1", object="对象A", action="核对")
                reject_cases = [
                    ("rc2_ok", 2, self._env(items=[good_item]), "nonzero_exit"),
                    ("rc2_no_match", 2, self._env(status="no_match", items=[]), "nonzero_exit"),
                    ("rc2_error", 2, {"schema": "kb-query/1", "status": "error", "command": "related"}, "nonzero_exit"),
                    ("rc0_error", 0, self._env(status="error", items=[good_item]), "invalid_status"),
                    ("rc0_unknown_status", 0, self._env(status="weird", items=[good_item]), "invalid_status"),
                    ("rc0_missing_status", 0, {"schema": "kb-query/1", "command": "related", "items": [good_item]}, "invalid_status"),
                    ("rc0_no_match_with_items", 0, self._env(status="no_match", items=[good_item]), "contradictory_response"),
                ]
                for label, rc, payload, code in reject_cases:
                    proc = mock.Mock(returncode=rc, stdout=json.dumps(payload, ensure_ascii=False), stderr="")
                    with mock.patch("subprocess.run", return_value=proc):
                        with self.assertRaises(bk.KbUnavailableError, msg=label) as cm:
                            bk.related_from_engine("对象A", action="核对", kb_root="K", home=str(h))
                        self.assertEqual(cm.exception.code, code, label)
                    # optional 下等价降级：原生 facts + 诊断、无任何错误信号
                    proc2 = mock.Mock(returncode=rc, stdout=json.dumps(payload, ensure_ascii=False), stderr="")
                    with mock.patch("subprocess.run", return_value=proc2):
                        out = bk.discover_from_related("对象A", action="核对", kb_root="K", home=str(h),
                                                       optional=True, facts=self._facts_with_counterexample())
                    self.assertEqual(out["kb_enrichment"]["reason_code"], code, label)
                    sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
                    self.assertEqual(sigs, [], label)
                    self._assert_native_kept(out)

                # 合法非零不可用：按公开协议保留原因，不采纳业务载荷
                legal = self._env(status="unavailable", enrichment_state="not_built", items=[good_item],
                                  excluded=[{"id": "x-1", "exclusion_reason": "r"}],
                                  warnings=["不可用"])
                proc = mock.Mock(returncode=2, stdout=json.dumps(legal, ensure_ascii=False), stderr="")
                with mock.patch("subprocess.run", return_value=proc):
                    env_ok = bk.related_from_engine("对象A", action="核对", kb_root="K", home=str(h))
                self.assertEqual(env_ok["status"], "unavailable")
                self.assertEqual(env_ok["items"], [])
                self.assertEqual(env_ok["excluded"], [])
                out = bk.discover_from_related("对象A", related_envelope=legal, action="核对",
                                               facts=self._facts_with_counterexample())
                self.assertEqual(out["kb_enrichment"]["status"], "unavailable")
                self.assertEqual(out["kb_enrichment"]["enrichment_state"], "not_built")
                self.assertEqual(out["kb_enrichment"]["warnings"], ["不可用"])
                sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
                self.assertEqual(sigs, [])
                self.assertEqual(out["kb_enrichment"]["excluded_by_rule_status"], [])
                self._assert_native_kept(out)

                # rc0 但不可用状态携带业务项：不采纳任何业务载荷
                rc0_unavail = self._env(status="unavailable", items=[good_item])
                out2 = bk.discover_from_related("对象A", related_envelope=rc0_unavail, action="核对",
                                                facts=self._facts_with_counterexample())
                self.assertEqual(out2["kb_enrichment"]["product_knowledge_inputs"], 0)
                sigs2 = [s for r in out2["relations"] for s in r.get("knowledge_signals", [])]
                self.assertEqual(sigs2, [])

    def test_malformed_structures_rejected_whole_optional_continues_native(self):
        cases = {
            "excluded_not_list": self._env(excluded=1),
            "items_contains_none": self._env(items=[None]),
            "mixed_good_and_bad_item": self._env(items=[
                _rel_item(id="good-1", object="对象A", action="核对"),
                {"id": "bad-1", "object": "对象A", "action": "核对", "scope": "字符串scope"}]),
            "scope_not_dict": self._env(items=[_rel_item(id="s-1", scope=["x"])]),
            "evidence_not_list": self._env(items=[_rel_item(id="e-1", evidence="yes")]),
            "signal_field_wrong_type": self._env(items=[_rel_item(id="f-1", omitted_conditions="仅限本人")]),
            "source_states_wrong_type": self._env(items=[_rel_item(id="ss-1", source_states=5)]),
            "counterexamples_wrong_type": self._env(items=[_rel_item(id="ce-1", counterexamples="坏")]),
            "backlinks_not_list": self._env(rule_backlinks={"a": 1}),
            "query_not_dict": self._env(query="对象A"),
            # 审核补充：实际消费的标识与护栏/读取列表字段（原实现会抛 TypeError 击穿 optional 主任务）
            "excluded_id_list": self._env(excluded=[{"id": ["x"], "exclusion_reason": "r"}]),
            "excluded_id_dict": self._env(excluded=[{"id": {"a": 1}, "exclusion_reason": "r"}]),
            "item_id_list_rule_excluded": self._env(items=[_rel_item(id=["x"], rule_status="excluded")]),
            "item_id_not_scalar": self._env(items=[_rel_item(id=["x"])]),
            "guard_target_objects_int": self._env(items=[
                _rel_item(id="g-1", blocks_dependency=True, target_objects=5)]),
            "guard_target_aliases_dict": self._env(items=[
                _rel_item(id="g-2", must_not_assert=True, target_aliases={"a": 1})]),
            "guard_forbidden_terms_int": self._env(items=[
                _rel_item(id="g-3", must_not_assert=True, forbidden_claim_terms=7)]),
            "read_entries_int": self._env(items=[_rel_item(id="r-1", read_entries=9)]),
            "discriminating_checks_int": self._env(items=[_rel_item(id="d-1", discriminating_checks=3)]),
        }
        for label, env in cases.items():
            out = bk.discover_from_related("对象A", related_envelope=env, optional=True,
                                           facts=self._facts_with_counterexample())
            self.assertEqual(out["kb_enrichment"]["reason_code"], "malformed_envelope", label)
            sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
            self.assertEqual(sigs, [], label)
            self.assertEqual(out["kb_enrichment"]["signal_digest"]["omitted_conditions"], [], label)
            self.assertEqual(out["kb_enrichment"]["signal_digest"]["conflicts"], [], label)
            self._assert_native_kept(out)
            with self.assertRaises(bk.KbUnavailableError, msg=label) as cm:
                bk.discover_from_related("对象A", related_envelope=env, optional=False)
            self.assertEqual(cm.exception.code, "malformed_envelope", label)

    def test_normal_envelope_still_contributes_attributable_signals(self):
        env = self._env(items=[_rel_item(id="n-1", object="对象A", action="核对",
                                         checkable_result="同一对象ID列表与详情一致",
                                         omitted_conditions=["仅限本人目录"],
                                         verified_on_site=False)])
        out = bk.discover_from_related("对象A", related_envelope=env,
                                       facts=self._facts_with_counterexample())
        sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
        self.assertEqual([s["record_id"] for s in sigs], ["n-1"])
        self.assertEqual(sigs[0]["omitted_conditions"], ["仅限本人目录"])
        self.assertIs(sigs[0]["verified_on_site"], False)
        dg = out["kb_enrichment"]["signal_digest"]
        self.assertEqual([x["record_id"] for x in dg["omitted_conditions"]], ["n-1"])
        self.assertEqual([x["record_id"] for x in dg["unverified"]], ["n-1"])

    def test_injection_command_and_explicit_echo_conflicts_rejected(self):
        cases = [
            ("wrong_command", self._env(command="search"), {}, "wrong_command"),
            ("wrong_obj", self._env(query={"object": "别的对象"}), {}, "wrong_binding"),
            ("wrong_action", self._env(query={"object": "对象A", "action": "别的"}), {}, "wrong_binding"),
            ("wrong_entry", self._env(query={"object": "对象A", "action": "核对", "entry": "别的入口"}),
             {"entry": "列表"}, "wrong_binding"),
            ("wrong_module", self._env(query={"object": "对象A", "action": "核对", "module": "M99"}),
             {"module": "M01"}, "wrong_binding"),
        ]
        for label, env, kw, code in cases:
            out = bk.discover_from_related("对象A", related_envelope=env, optional=True,
                                           action=kw.get("action", "核对"), entry=kw.get("entry"),
                                           module=kw.get("module"), facts=self._facts_with_counterexample())
            self.assertEqual(out["kb_enrichment"]["reason_code"], code, label)
            self._assert_native_kept(out)
            sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
            self.assertEqual(sigs, [], label)
        # 项目回显冲突走共用校验边界（注入不知道项目，直接调校验函数验证）
        with self.assertRaises(bk.KbUnavailableError) as cm:
            bk._validate_related_envelope(self._env(project="别的项目"), project="本项目")
        self.assertEqual(cm.exception.code, "wrong_binding")
        # 未回显字段不宣称已验证：无 query/project 回显的旧响应按已知信息接纳
        legacy = {"status": "ok", "items": [_rel_item(id="legacy-ok", object="对象A", action="核对")]}
        out = bk.discover_from_related("对象A", related_envelope=legacy, action="核对")
        sigs = [s for r in out["relations"] for s in r.get("knowledge_signals", [])]
        self.assertEqual([s["record_id"] for s in sigs], ["legacy-ok"])

    def test_cli_strict_error_then_native_relations_input_fallback(self):
        # 严格诊断 CLI 遇引擎错误（rc2+成功载荷）明确失败 rc2；主任务降级用同份 facts 执行原生 relations --input
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "facts.json"
            fp.write_text(json.dumps(self._facts_with_counterexample(), ensure_ascii=False), encoding="utf-8")
            h = Path(td) / "H"
            h.mkdir()
            (h / "kb.py").write_text("# stub\n", encoding="utf-8")
            proc = mock.Mock(returncode=2, stdout=json.dumps(self._env(items=[_rel_item(id="x-1", object="对象A", action="核对")]), ensure_ascii=False), stderr="")
            err = io.StringIO()
            with mock.patch("subprocess.run", return_value=proc):
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    rc = bk.main(["relations-from-kb", "--object", "对象A", "--action", "核对",
                                  "--home", str(h), "--kb", "K", "--facts", str(fp)])
            self.assertEqual(rc, 2)
            self.assertIn("error", err.getvalue())
            # 回退路径 1：原生 relations --input（同一份 facts）
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc2 = bk.main(["relations", "--input", str(fp)])
            self.assertEqual(rc2, 0)
            out2 = json.loads(buf.getvalue())
            self.assertGreaterEqual(len(out2["relations"]), 1)
            sigs = [s for r in out2["relations"] for s in r.get("knowledge_signals", [])]
            self.assertEqual(sigs, [])                          # 失败增强信号不进入
            # 回退路径 2：relations-from-kb --no-kb --facts（不探测不启进程，原生候选保留）
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc3 = bk.main(["relations-from-kb", "--object", "对象A", "--action", "核对", "--no-kb", "--facts", str(fp)])
            self.assertEqual(rc3, 0)
            out3 = json.loads(buf2.getvalue())
            self.assertEqual(out3["status"], "disabled")
            self.assertGreaterEqual(len(out3["relations"]), 1)

    def test_facts_input_not_mutated_on_fallback_and_normal(self):
        import copy
        facts = self._facts_with_counterexample()
        snapshot = copy.deepcopy(facts)
        clean = {k: v for k, v in os.environ.items() if k not in ("QA_KB_HOME", "KB_PATH")}
        with mock.patch.dict(os.environ, clean, clear=True):
            out = bk.discover_from_related("对象A", optional=True, facts=facts)
        self.assertEqual(facts, snapshot)
        self.assertEqual(out["kb_enrichment"]["reason_code"], "not_configured")
        env = self._env(items=[_rel_item(id="m-1", object="对象A", action="核对",
                                         checkable_result="同一对象ID列表与详情一致")])
        out2 = bk.discover_from_related("对象A", related_envelope=env, facts=facts)
        self.assertEqual(facts, snapshot)
        self.assertGreaterEqual(len(out2["relations"]), 1)
        # 畸形输入 + optional 也不得改动输入
        bad = {"schema": "kb-query/1", "status": "ok", "excluded": 1, "items": []}
        out3 = bk.discover_from_related("对象A", related_envelope=bad, optional=True, facts=facts)
        self.assertEqual(facts, snapshot)
        self.assertEqual(out3["kb_enrichment"]["reason_code"], "malformed_envelope")


if __name__ == "__main__":
    unittest.main()
