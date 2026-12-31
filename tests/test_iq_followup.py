"""LH-INTELLIGENCE-01 复核闭环：IQ05/IQ06/IQ07 线索、路由与恢复。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import blockage_recovery as br      # noqa: E402
import execution_ledger as el       # noqa: E402
import gap_view as gv               # noqa: E402
import observation_review as obr    # noqa: E402
import task_pool as tp              # noqa: E402

CONTEXT = {"target_url": "https://example.invalid/order", "environment": "test",
           "application_version": "build-1", "feature_flags": {},
           "role_scope": ["tester"], "dependency_mode": "sandbox"}
DESIGN = {
    "meta": {"schema_version": "1.0", "id": "LH-IQ-SYN", "title": "合成订单备注",
             "flow_kind": "simple"},
    "requirements": [{"id": "REQ-ORD-1", "name": "订单备注保存",
                      "source": "合成需求", "description": "保存备注后详情显示相同值",
                      "confirmation": "confirmed"}],
    "features": [{"id": "FP-ORD-1", "name": "订单备注", "description": "订单备注保存与展示",
                  "children": [{"id": "FP-ORD-1-1", "name": "备注字段",
                                "description": "保存值在详情可见",
                                "requirement_ids": ["REQ-ORD-1"]}]}],
    "acceptance": [{"id": "AC-ORD-1", "description": "保存备注后详情页显示相同备注值",
                    "reason": "订单备注保存结果需可见", "oracle": "详情页备注字段等于保存值",
                    "confirmation": "confirmed", "required": True,
                    "requirement_id": "REQ-ORD-1", "case_mode": "AND",
                    "case_ids": ["TC-ORD-1"]}],
    "testcases": [{
        "id": "TC-ORD-1", "title": "订单备注保存后详情一致",
        "classification_reason": "合成回归用例检查备注保存",
        "role": "tester", "cleanup": "none", "required": True,
        "feature_ids": ["FP-ORD-1-1"], "acceptance_ids": ["AC-ORD-1"],
        "layer": "ui", "attributes": ["functional"], "suites": ["feature"],
        "priority": "P1", "dependency_mode": "sandbox",
        "preconditions": ["测试订单已存在"], "data": {"remark": "UNIQUE-B"},
        "steps": [{"action": "保存备注", "expected": "详情显示备注"}],
        "assertions": [{"check": "订单备注", "expect": "保存值与详情一致",
                        "oracle": "详情页面显示值与保存值"}],
    }],
}
READONLY_POLICY = {"environment": "test", "role": "tester", "readonly": True,
                   "writes": [], "approvals": []}


class FollowupBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.ev1 = self.dir / "evidence-1.png"
        self.ev2 = self.dir / "evidence-2.png"
        self.ev3 = self.dir / "evidence-3.png"
        for path, text in ((self.ev1, "initial page shot"),
                           (self.ev2, "second readback shot"),
                           (self.ev3, "counter evidence shot")):
            path.write_text(text, encoding="utf-8")
        self.workspace = self.dir / "run"
        el.initialize(self.workspace, DESIGN, CONTEXT, "ROUND-1", [])

    def _pool(self, observations, rules, policy=None, previous=None, context=None):
        return tp.resume_pool(DESIGN, {}, [], policy if policy is not None else READONLY_POLICY,
                              self.workspace, context or CONTEXT, observations, rules,
                              previous_followups=previous)

    def _rule(self):
        return {"expected": "", "basis": "需求要求隐藏即清空，终态一致"}


class FollowupClueTests(FollowupBase):
    def test_contradiction_generates_readonly_followup_not_auto_pass(self):
        obs = [{"id": "OBS-C1", "object": "订单备注", "object_id": "ORD-B",
                "record_id": "ORD-B", "version": "v2", "saved": "UNIQUE-B",
                "shown": "", "actual": "", "evidence_paths": [str(self.ev1)]}]
        rules = {"OBS-C1": self._rule()}
        direct = obr.review([obs[0]])
        self.assertEqual(direct["findings"][0]["kind"], "saved_shown")
        pool = self._pool(obs, rules)
        task = next(t for t in pool["tasks"] if t["id"] == "review:OBS-C1")
        f = task["followup"]
        self.assertEqual(task["disposition"], "review")
        self.assertEqual(f["object_id"], "ORD-B")
        self.assertEqual(f["record_id"], "ORD-B")
        self.assertEqual(f["version"], "v2")
        self.assertIn("saved_shown", f["kinds"])
        self.assertIn("只读", f["readonly_check"])
        self.assertFalse(f["requires_write"])
        self.assertFalse(f["auto_pass"])
        self.assertTrue(f["requires_human_adjudication"])
        self.assertEqual(f["status"], "ready_readonly")
        self.assertTrue(f["executable_readonly"])
        self.assertNotEqual(task.get("status"), "done")
        summary = tp.summarize_pool(pool)
        attention = next(a for a in summary["attention_ids"] if a["id"] == "review:OBS-C1")
        self.assertEqual(attention["followup"]["clue_id"], f["clue_id"])

    def test_missing_reread_and_wrong_version_show_missing_side_or_version(self):
        missing = [{"id": "OBS-MISS", "object": "订单备注", "object_id": "ORD-B",
                    "record_id": "ORD-B", "version": "v2", "saved": "X", "shown": "X",
                    "require_reread": True, "actual": "",
                    "evidence_paths": [str(self.ev1)]}]
        rules = {"OBS-MISS": self._rule()}
        pool = self._pool(missing, rules)
        f = pool["followups"][0]
        self.assertIn("reread", f["kinds"])
        self.assertIn("right", f["missing_sides"])
        self.assertIn("持久化", f["readonly_check"])
        wrong_version = [{"id": "OBS-VER", "object": "订单备注", "object_id": "ORD-B",
                          "record_id": "ORD-B", "version": "v2",
                          "saved": {"value": "X", "version": 1},
                          "shown": {"value": "X", "version": 2},
                          "actual": "", "evidence_paths": [str(self.ev1)]}]
        pool2 = self._pool(wrong_version, {"OBS-VER": self._rule()})
        f2 = pool2["followups"][0]
        self.assertTrue(any(k.endswith("_binding_unverified") for k in f2["kinds"]))
        self.assertEqual(f2["version"], "v2")
        self.assertIn("只读", f2["readonly_check"])

    def test_dedupe_and_update_only_with_new_evidence_then_resolve(self):
        base = {"object": "订单备注", "object_id": "ORD-B", "record_id": "ORD-B",
                "version": "v2", "saved": "UNIQUE-B", "shown": "", "actual": ""}
        rules = {"O1": self._rule(), "O2": self._rule()}
        dup = self._pool([dict(base, id="O1", evidence_paths=[str(self.ev1)]),
                          dict(base, id="O2", evidence_paths=[str(self.ev1)])], rules)
        self.assertEqual(len(dup["followups"]), 1)
        self.assertEqual(len(dup["followups"][0]["observation_ids"]), 2)
        self.assertEqual(len([t for t in dup["tasks"] if t["id"].startswith("review:")]), 1)
        first = dup["followups"][0]
        # 同证据重复（跨调用带 previous）：去重且不更新、不关闭线索
        repeated = self._pool([dict(base, id="O2-REPEAT",
                                    evidence_paths=[str(self.ev1)])],
                              {"O2-REPEAT": self._rule()}, previous=dup["followups"])
        repeated_clue = repeated["followups"][0]
        self.assertEqual(repeated_clue["clue_id"], first["clue_id"])
        self.assertEqual(repeated_clue["evidence_fingerprint"],
                         first["evidence_fingerprint"])
        self.assertFalse(repeated_clue["updated"])
        self.assertTrue(repeated_clue.get("deduplicated_from_previous"))
        self.assertEqual(repeated["resolved_followups"], [])
        # 新证据仍矛盾：同一线索更新，初始证据与新证据分开
        rules2 = {"O3": self._rule()}
        updated = self._pool(
            [dict(base, id="O3", evidence_paths=[str(self.ev2)],
                  initial_evidence=[str(self.ev1)], new_evidence=[str(self.ev2)],
                  is_followup=True)],
            rules2, previous=dup["followups"])
        cur = updated["followups"][0]
        self.assertEqual(cur["clue_id"], first["clue_id"])
        self.assertTrue(cur["updated"])
        self.assertNotEqual(cur["evidence_fingerprint"], first["evidence_fingerprint"])
        self.assertEqual(cur["initial_evidence"], [str(self.ev1)])
        self.assertEqual(cur["new_evidence"], [str(self.ev2)])
        self.assertTrue(cur["evidence_history"])
        self.assertEqual(len([t for t in updated["tasks"]
                              if t["id"].startswith("review:")]), 1)
        # 反证消除：同对象同版本新观察一致，线索关闭；不代判产品通过
        consistent = {"id": "O4", "object": "订单备注", "object_id": "ORD-B",
                      "record_id": "ORD-B", "version": "v2", "saved": "",
                      "shown": "", "reread": "", "require_reread": True,
                      "actual": "", "evidence_paths": [str(self.ev3)]}
        resolved = self._pool([consistent], {"O4": self._rule()},
                              previous=updated["followups"])
        self.assertEqual(resolved["followups"], [])
        self.assertFalse([t for t in resolved["tasks"] if t["id"].startswith("review:")])
        closed = resolved["resolved_followups"][0]
        self.assertEqual(closed["status"], "resolved")
        self.assertEqual(closed["previous_evidence"], [str(self.ev2)])
        self.assertEqual(closed["counter_evidence"], [str(self.ev3)])
        self.assertIn("不代表产品通过", closed["reason"])

    def test_wrong_object_or_version_same_value_cannot_close_old_conflict(self):
        base = {"object": "订单备注", "object_id": "ORD-B", "record_id": "ORD-B",
                "version": "v2", "saved": "UNIQUE-B", "shown": "", "actual": ""}
        pool = self._pool([dict(base, id="OLD", evidence_paths=[str(self.ev1)])],
                          {"OLD": self._rule()})
        clue_id = pool["followups"][0]["clue_id"]
        clean = {"object": "订单备注", "saved": "", "shown": "", "reread": "",
                 "require_reread": True, "actual": "",
                 "evidence_paths": [str(self.ev3)]}
        # 同对象名/同记录/同版本，但对象 ID 不同（同名/错对象相同值）不能关闭旧冲突
        wrong_obj = self._pool(
            [dict(clean, id="NEW-OBJ", object_id="ORD-C", record_id="ORD-B",
                  version="v2")], {"NEW-OBJ": self._rule()}, previous=pool["followups"])
        self.assertEqual(wrong_obj["resolved_followups"], [])
        self.assertEqual(wrong_obj["not_reobserved_followups"][0]["clue_id"], clue_id)
        self.assertEqual(wrong_obj["not_reobserved_followups"][0]["status"],
                         "not_reobserved_open")
        # 同对象 ID/记录但版本不同，相同值也不能关闭旧冲突
        wrong_ver = self._pool(
            [dict(clean, id="NEW-VER", object_id="ORD-B", record_id="ORD-B",
                  version="v3")], {"NEW-VER": self._rule()}, previous=pool["followups"])
        self.assertEqual(wrong_ver["resolved_followups"], [])
        self.assertEqual(wrong_ver["not_reobserved_followups"][0]["clue_id"], clue_id)
        self.assertEqual(wrong_ver["not_reobserved_followups"][0]["status"],
                         "not_reobserved_open")

    def test_constraints_keep_blocked_or_approval(self):
        obs_base = {"object": "订单备注", "object_id": "ORD-B", "record_id": "ORD-B",
                    "version": "v2", "saved": "UNIQUE-B", "shown": "", "actual": ""}
        rules = {"P1": self._rule(), "P2": self._rule(), "P3": self._rule()}
        no_perm = self._pool([dict(obs_base, id="P1", evidence_paths=[str(self.ev1)])],
                             {"P1": self._rule()}, policy={})
        f = no_perm["followups"][0]
        self.assertEqual(f["status"], "approval_required")
        self.assertFalse(f["executable_readonly"])
        # 写未知 / 副作用未核 / 结果未知
        for flag in ("write_unknown", "side_effect_pending", "result_unknown"):
            pool = self._pool([dict(obs_base, id="P2", evidence_paths=[str(self.ev1)],
                                    **{flag: True})], {"P2": self._rule()})
            self.assertEqual(pool["followups"][0]["status"], "blocked", flag)
            self.assertFalse(pool["followups"][0]["executable_readonly"])
        # 预算耗尽（观察侧携带预算状态，避免改动已冻结环境基线）
        budget = self._pool([dict(obs_base, id="P3", evidence_paths=[str(self.ev1)],
                                  budget_exhausted=True)],
                            {"P3": self._rule()})
        self.assertEqual(budget["followups"][0]["status"], "blocked")
        self.assertIn("预算耗尽", budget["followups"][0]["blocked_reason"])
        self.assertTrue(all(t["disposition"] == "review" for t in budget["tasks"]
                            if t["source"] == "observation"))


class GapRoutingTests(unittest.TestCase):
    def test_coverage_gap_keeps_structured_attribute_and_advisory_routing(self):
        coverage = {"missing_layers": [], "gaps": [
            {"kind": "coverage_gap", "target": "备注详情对比",
             "reason": "终态截图未见差异说明", "attribute": "visual"},
            {"kind": "api_gap", "target": "订单备注接口",
             "reason": "需要核对返回字段", "attribute": "api"},
            {"kind": "coverage_gap", "target": "文案核对",
             "reason": "界面文案与需求描述不同", "attribute": "functional"},
        ]}
        view = gv.build(coverage=coverage)
        items = {i["target"]: i for i in view["verification_routing"]["items"]}
        visual = items["备注详情对比"]
        self.assertEqual(visual["evidence_kind"], "ui_quality")
        self.assertEqual(visual["routing_basis"], "structured")
        self.assertEqual(visual["route"], "main_then_figma")
        self.assertTrue(visual["advisory_only"])
        api = items["订单备注接口"]
        self.assertEqual(api["evidence_kind"], "server_side")
        self.assertEqual(api["routing_basis"], "structured")
        self.assertEqual(api["route"], "main_then_api")
        self.assertTrue(api["advisory_only"])
        prose = items["文案核对"]
        self.assertEqual(prose["route"], "main_only")
        self.assertEqual(prose["routing_basis"], "fallback_main_judgment")
        self.assertEqual(view["counts"]["uncovered"], 3)

    def test_reuse_matrix_missing_readback_allowed_and_version_changed(self):
        gaps = [
            {"kind": "coverage_gap", "target": "可复用", "reason": "中性原因",
             "attribute": "visual", "evidence_reuse": {
                 "object_relation": "same", "independent_readback": "present",
                 "independent_required": False, "evidence_complete": True}},
            {"kind": "coverage_gap", "target": "缺独立读回", "reason": "中性原因",
             "attribute": "visual", "evidence_reuse": {
                 "object_relation": "same", "independent_readback": "missing",
                 "independent_required": False, "evidence_complete": True}},
            {"kind": "coverage_gap", "target": "版本变化", "reason": "中性原因",
             "attribute": "visual", "evidence_reuse": {
                 "object_relation": "different_entry_or_version",
                 "independent_readback": "present", "independent_required": False,
                 "evidence_complete": True}},
        ]
        view = gv.build(coverage={"missing_layers": [], "gaps": gaps})
        items = {i["target"]: i for i in view["verification_routing"]["items"]}
        self.assertEqual(items["可复用"]["route"], "main_only")
        self.assertEqual(items["可复用"]["routing_basis"], "reuse_same_object_evidence")
        self.assertEqual(items["缺独立读回"]["evidence_reuse_decision"],
                         "not_reusable_missing_independent_readback")
        self.assertEqual(items["缺独立读回"]["route"], "main_then_figma")
        self.assertEqual(items["版本变化"]["evidence_reuse_decision"],
                         "not_reusable_entry_or_version_changed")


class RecoveryFollowupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.ev = self.dir / "recover.png"
        self.ev.write_text("订单状态已退款", encoding="utf-8")

    def _block(self, **kw):
        block = {"task_id": "EXP-ORD-1", "object_id": "ORD-1",
                 "blocked_at": "2026-12-30T10:00:00+08:00",
                 "side_effect_pending": False,
                 "conditions": [{"id": "C1", "condition": "订单已退款",
                                 "expected": "已退款"}]}
        block.update(kw)
        return block

    def _evidence(self, **kw):
        ev = {"observed_at": "2026-12-30T10:05:00+08:00", "object_id": "ORD-1",
              "items": [{"condition_id": "C1", "observed": "已退款", "object_id": "ORD-1",
                         "evidence": "recover.png", "evidence_paths": [str(self.ev)]}]}
        ev.update(kw)
        return ev

    def test_verify_recovery_and_task_pool_requeue_not_pass(self):
        block, fresh = self._block(), self._evidence()
        raw = br.verify_recovery(block, fresh)
        self.assertTrue(raw["recovered"])
        self.assertTrue(raw["requeue"])
        self.assertFalse(raw["auto_pass"])
        payload = br.recovery_condition(block, fresh)
        self.assertFalse(payload["auto_pass"])
        self.assertTrue(payload["recovery_condition"]["verified"])
        self.assertEqual(payload["recovery_condition"]["object"], "ORD-1")
        report = {"items": [{"id": "EXP-ORD-1", "status": "BLOCKED", "object": "ORD-1",
                             "action": "核对订单退款状态", "blocked_reason": "状态未退款",
                             "recovery_condition": payload["recovery_condition"],
                             "side_effect_pending": False}]}
        pool = tp.build_task_pool(None, report)
        self.assertEqual(pool["counts"]["ready"], 1)
        task = next(t for t in pool["tasks"] if t["source"] == "recovery")
        self.assertEqual(task["disposition"], "ready")
        self.assertEqual(task["status"], "pending")
        self.assertIsNone(task.get("result"))
        self.assertIn("不等于通过", task["reason"])

    def test_stale_wrong_object_missing_side_effect_and_no_evidence_stay_blocked(self):
        block = self._block()
        cases = [
            ("stale", self._evidence(observed_at="2026-12-30T09:00:00+08:00"),
             "stale_evidence"),
            ("wrong_object", self._evidence(object_id="ORD-2"),
             "object_mismatch"),
            ("missing_evidence", self._evidence(
                items=[{"condition_id": "C1", "observed": "已退款",
                        "object_id": "ORD-1"}]), "evidence_incomplete"),
        ]
        for label, ev, expected_kind in cases:
            with self.subTest(label=label):
                raw = br.verify_recovery(block, ev)
                self.assertFalse(raw["recovered"])
                self.assertIn(expected_kind, [p["kind"] for p in raw["problems"]])
                payload = br.recovery_condition(block, ev)
                self.assertFalse(payload["recovery_condition"]["verified"])
        no_pending = self._block()
        del no_pending["side_effect_pending"]
        self.assertIn("side_effect_pending",
                      [p["kind"] for p in br.verify_recovery(no_pending, self._evidence())["problems"]])
        # 缺 side_effect_pending 即使 verified=true 也不得 ready
        payload = br.recovery_condition(block, self._evidence())
        bad_report = {"items": [{"id": "EXP-ORD-1", "status": "BLOCKED", "object": "ORD-1",
                                 "action": "核对订单退款状态", "blocked_reason": "状态未退款",
                                 "recovery_condition": payload["recovery_condition"]}]}
        self.assertEqual(tp.build_task_pool(None, bad_report)["counts"]["ready"], 0)

    def test_field_rename_or_wrong_object_payload_not_equal_recovery(self):
        renamed = {"condition": "订单已退款", "recovered": True, "evidence": "已退款"}
        report = {"items": [{"id": "EXP-ORD-1", "status": "BLOCKED", "object": "ORD-1",
                             "action": "核对订单退款状态", "blocked_reason": "状态未退款",
                             "recovery_condition": renamed, "side_effect_pending": False}]}
        self.assertEqual(tp.build_task_pool(None, report)["counts"]["ready"], 0)
        wrong = {"condition": "订单已退款", "verified": True, "evidence": "已退款",
                 "object": "ORD-OTHER"}
        report2 = {"items": [{"id": "EXP-ORD-1", "status": "BLOCKED", "object": "ORD-1",
                              "action": "核对订单退款状态", "blocked_reason": "状态未退款",
                              "recovery_condition": wrong, "side_effect_pending": False}]}
        pool = tp.build_task_pool(None, report2)
        self.assertEqual(pool["counts"]["ready"], 0)
        self.assertIn("对象", next(t for t in pool["tasks"]
                                   if t["source"] == "recovery")["reason"])


class ClosedLoopReadbackTests(FollowupBase):
    def _read_order_remark(self, persistence_path, page_path, object_id, version,
                           authorization, log=None):
        """本地合成的可控只读回调；每次真实读取临时夹具，不预填结果，不代表模型自主行为。"""
        if log is not None:
            log.append({"event": "callback_called", "object_id": object_id,
                        "version": version,
                        "authorized": (authorization or {}).get("decision") == "allowed"})
        if (authorization or {}).get("decision") != "allowed":
            raise PermissionError("只读授权未放行")
        persisted = json.loads(Path(persistence_path).read_text(encoding="utf-8"))
        page = json.loads(Path(page_path).read_text(encoding="utf-8"))
        if log is not None:
            log.append({"event": "read_only_files_read",
                        "files": [str(persistence_path), str(page_path)]})
        return {"id": f"OBS-{object_id}-{version}-{len(page)}",
                "object": "订单备注", "object_id": object_id,
                "record_id": object_id, "version": version,
                "saved": {"value": persisted["remark"], "record_id": object_id,
                          "version": version, "layer": "persistence"},
                "shown": {"value": page["remark"], "record_id": object_id,
                          "version": version, "layer": "page"},
                "actual": persisted["remark"],
                "evidence_paths": [str(persistence_path), str(page_path)]}

    def test_discover_conflict_choose_readonly_action_actual_reread_resolves_rules(self):
        persisted = self.dir / "persistence.json"
        page = self.dir / "page.json"
        persisted.write_text(json.dumps({"remark": "UNIQUE-B"}), encoding="utf-8")
        page.write_text(json.dumps({"remark": ""}), encoding="utf-8")
        calls = []
        first_obs = self._read_order_remark(persisted, page, "ORD-B", "v2",
                                            {"decision": "allowed"}, calls)
        rule = {"expected": "UNIQUE-B", "basis": "需求要求备注隐藏后提交仍应可读回同值"}
        pool1 = self._pool([first_obs], {first_obs["id"]: rule})
        clue = pool1["followups"][0]
        self.assertIn("saved_shown", clue["kinds"])
        self.assertTrue(clue["executable_readonly"])
        # 主控从线索选择同一对象的只读下一动作，并真正再次读取临时夹具
        self.assertEqual(clue["object_id"], "ORD-B")
        page.write_text(json.dumps({"remark": "UNIQUE-B"}), encoding="utf-8")
        second_obs = self._read_order_remark(persisted, page, clue["object_id"],
                                             clue["version"], clue["authorization"], calls)
        rules2 = {second_obs["id"]: rule}
        pool2 = self._pool([second_obs], rules2, previous=pool1["followups"])
        self.assertEqual(pool2["followups"], [])
        self.assertEqual(pool2["resolved_followups"][0]["clue_id"], clue["clue_id"])
        self.assertEqual(pool2["resolved_followups"][0]["status"], "resolved")
        self.assertEqual(len([t for t in pool2["tasks"]
                              if t["id"].startswith("review:")]), 0)
        self.assertEqual(sum(1 for e in calls if e["event"] == "callback_called"), 2)
        self.assertEqual(sum(1 for e in calls if e["event"] == "read_only_files_read"), 2)
        self.assertTrue(all(len(e["files"]) == 2 for e in calls
                            if e["event"] == "read_only_files_read"))

    def test_without_readonly_permission_clue_not_executable(self):
        persisted = self.dir / "persistence.json"
        page = self.dir / "page.json"
        persisted.write_text(json.dumps({"remark": "UNIQUE-B"}), encoding="utf-8")
        page.write_text(json.dumps({"remark": ""}), encoding="utf-8")
        calls = []
        obs = self._read_order_remark(persisted, page, "ORD-B", "v2",
                                      {"decision": "allowed"}, calls)
        pool = self._pool([obs], {obs["id"]: {"expected": "UNIQUE-B",
                                              "basis": "需求要求隐藏后仍读回同值"}},
                          policy={})
        clue = pool["followups"][0]
        self.assertEqual(clue["status"], "approval_required")
        self.assertFalse(clue["executable_readonly"])
        with self.assertRaises(PermissionError):
            self._read_order_remark(persisted, page, clue["object_id"], clue["version"],
                                    clue["authorization"], calls)
        self.assertTrue(all(t["disposition"] == "review" for t in pool["tasks"]
                            if t["source"] == "observation"))
        self.assertEqual(sum(1 for e in calls if e["event"] == "callback_called"), 2)
        # 初始允许读取 1 次；无权限尝试仅记录调用并拒绝，未读取夹具文件
        self.assertEqual(sum(1 for e in calls if e["event"] == "read_only_files_read"), 1)


if __name__ == "__main__":
    unittest.main()
