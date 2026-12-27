# -*- coding: utf-8 -*-
"""共享知识增强消费适配契约测试（纯合成数据、离线、不依赖私有 K/W/H）。"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import business_knowledge as bk  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
