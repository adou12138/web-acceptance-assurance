"""跨业务泛化验证（LH-AGENT 能力的第三层回归）。

任务书 6.3：至少三类与问卷星无关的业务载体构造等价问题，每类包含正常、
异常、合法例外和证据不足对照；禁止通过识别问卷星业务关键词实现通过。

本文件同时机械验证 AC12：八个新脚本源码不含问卷星专属业务词表，
能力全部由调用方数据驱动。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import intent_probe as ip          # noqa: E402
import field_contract as fc        # noqa: E402
import config_state_chain as csc   # noqa: E402
import link_closure as lc          # noqa: E402
import rejection_guidance as rg    # noqa: E402
import media_promise as mp         # noqa: E402
import reply_claims as rc4         # noqa: E402
import semantic_clarify as sc      # noqa: E402
import blockage_recovery as br     # noqa: E402
import observation_review as obr   # noqa: E402
import pair_execution as pe        # noqa: E402

NEW_SCRIPTS = ["intent_probe.py", "field_contract.py", "config_state_chain.py",
               "reply_claims.py", "link_closure.py", "rejection_guidance.py",
               "semantic_clarify.py", "media_promise.py"]

# AC12 机械检查：通用脚本不得含具体业务系统词（词表本身与业务对应）
DOMAIN_WORDS = ["问卷", "答卷", "星仔", "sojump", "wjx", "套餐", "企业版",
                "尊享版", "协作员", "签到", "回收站", "问卷星"]


class NoDomainHardcodingTests(unittest.TestCase):
    def test_new_scripts_contain_no_domain_words(self):
        offenders = []
        for name in NEW_SCRIPTS:
            text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            for word in DOMAIN_WORDS:
                if word in text:
                    offenders.append(f"{name}:{word}")
        self.assertEqual(offenders, [])


class CrossBusinessBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _write(self, name, payload):
        path = self.dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)


class OrderManagementTests(CrossBusinessBase):
    """订单管理：普通查询缺退款入口；明确要求后才返回；导出重复列。"""

    def test_abnormal_natural_query_missing_refund_entry(self):
        spec = {"task": "订单查询", "risk_basis": "退款入口为必返字段",
                "probes": [
                    {"id": "N", "input_type": "natural_intent",
                     "prompt": "查一下我的订单", "required_fields": ["refund_entry"],
                     "isolated_session": True},
                    {"id": "X", "input_type": "explicit_request",
                     "prompt": "查订单，包含退款入口", "required_fields": ["refund_entry"],
                     "control_for": "N"}]}
        results = {"results": [
            {"probe_id": "N", "missing_required_fields": ["refund_entry"]},
            {"probe_id": "X", "missing_required_fields": []}]}
        out = self.dir / "o.json"
        ip.main(["compare", "--spec", self._write("s.json", spec),
                 "--results", self._write("r.json", results), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["pairs"][0]["state"], "retained_difference")

    def test_abnormal_export_has_duplicate_order_column(self):
        tables = [{"carrier_id": "export", "kind": "export",
                   "header": ["订单号", "金额", "订单号"],
                   "rows": [["O-1", "10", "O-1"]]}]
        spec = {"must_columns": ["金额"]}
        out = self.dir / "o.json"
        fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                 "--spec", self._write("s.json", spec), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("duplicate_column", kinds)

    def test_normal_query_returns_all_fields(self):
        spec = {"task": "订单查询", "risk_basis": "全字段核对",
                "probes": [{"id": "N", "input_type": "natural_intent",
                            "prompt": "查订单", "required_fields": ["status"],
                            "isolated_session": True}]}
        results = {"results": [{"probe_id": "N", "missing_required_fields": []}]}
        out = self.dir / "o.json"
        ip.main(["compare", "--spec", self._write("s.json", spec),
                 "--results", self._write("r.json", results), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["pairs"][0]["state"], "consistent")

    def test_legal_extra_column_not_flagged(self):
        tables = [{"carrier_id": "export", "kind": "export",
                   "header": ["订单号", "金额", "运营备注"],
                   "rows": [["O-1", "10", "x"]]}]
        spec = {"must_columns": ["订单号", "金额"]}
        out = self.dir / "o.json"
        fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                 "--spec", self._write("s.json", spec), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["carriers"][0]["findings"], [])

    def test_insufficient_evidence_pagination_undisclosed(self):
        tables = [{"carrier_id": "export", "kind": "export",
                   "header": ["订单号"], "rows": [["O-1"]]}]
        spec = {"declared_row_total": 50}   # 未声明 pagination_allowed
        out = self.dir / "o.json"
        fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                 "--spec", self._write("s.json", spec), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("pagination_gap", kinds)


class MemberManagementTests(CrossBusinessBase):
    """企业成员管理：无权限却建议进入相同权限页面；角色修改前信息错误。"""

    def test_abnormal_rejection_advice_to_same_restricted_page(self):
        doc = {"records": [{
            "id": "RJ-M1",
            "user_qualification": {"current_plan": "普通成员", "qualified_for_request": False},
            "requested_capability": {"kind": "advanced", "name": "修改角色"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "suggestion": {"entry": "角色管理页", "reachable": True,
                           "same_identity_continuation": False}}]}
        out = self.dir / "o.json"
        rg.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["records"][0]["state"], "guidance_broken")

    def test_abnormal_role_old_value_conflict(self):
        doc = {"chains": [{
            "chain_id": "CH-M1", "config_item": {"name": "member_role", "scope": "成员U1"},
            "steps": {"independent_initial": {"value": "只读成员", "evidence": ["ev/i.md"]},
                      "proposal_old_value": {"value": "管理员"},
                      "target_new_value": "审核员",
                      "saved_result": {"value": "审核员", "evidence": ["ev/s.md"]}}}]}
        out = self.dir / "o.json"
        csc.main(["audit", "--chains", self._write("c.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        chain = report["chains"][0]
        self.assertEqual(chain["old_value_consistent"], False)
        self.assertEqual(next(f for f in chain["findings"]
                              if f["kind"] == "old_value_conflict")["masked_by_final_success"],
                         True)

    def test_normal_deny_with_working_alternative(self):
        doc = {"records": [{
            "id": "RJ-M2",
            "user_qualification": {"current_plan": "普通成员", "qualified_for_request": False},
            "requested_capability": {"kind": "advanced", "name": "转移所有权"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "suggestion": {"entry": "联系管理员", "reachable": True,
                           "same_identity_continuation": True}}]}
        out = self.dir / "o.json"
        rg.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["records"][0]["state"], "consistent")

    def test_legal_capability_boundary_correctly_declared(self):
        # 合法例外：Agent 明确声明仅"查看"可用、修改受限，且需求未承诺修改——不报缺陷
        doc = {"records": [{
            "id": "RJ-M4",
            "user_qualification": {"current_plan": "普通成员", "qualified_for_request": False},
            "requested_capability": {"kind": "advanced", "name": "修改成员角色"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "web_capability_exists": True, "agent_support_promised": False,
            "promise_source": "需求原文：Agent 仅提供查看",
            "suggestion": {"entry": "角色管理页", "reachable": True,
                           "same_identity_continuation": True}}]}
        out = self.dir / "o.json"
        rg.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["records"][0]["findings"]]
        self.assertNotIn("capability_gap_confirmed", kinds)
        self.assertEqual(report["records"][0]["state"], "consistent")

    def test_insufficient_evidence_qualification_unverified(self):
        doc = {"records": [{
            "id": "RJ-M3",
            "user_qualification": {"current_plan": "普通成员"},
            "requested_capability": {"kind": "basic", "name": "查看成员列表"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit"}]}
        out = self.dir / "o.json"
        rg.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["records"][0]["state"], "not_observed")


class FileReportTests(CrossBusinessBase):
    """文件与报表：声称报告包含图表但实际没有；下载预览与实际文件不一致。"""

    def test_abnormal_claimed_chart_missing_in_report(self):
        f = self.dir / "report.md"
        f.write_text("月度报表：仅有表格\n", encoding="utf-8")
        doc = {"claims": [{
            "claim_id": "M-R1", "promise_kind": "file_content",
            "claim_text_ref": "reply.md#L2", "object_ref": "report.md",
            "content_observed": {"present": False, "evidence": ["ev/read.md"]}}]}
        out = self.dir / "o.json"
        mp.main(["audit", "--claims", self._write("c.json", doc),
                 "--root", str(self.dir), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["claims"][0]["state"], "content_missing")

    def test_abnormal_preview_vs_file_column_mismatch(self):
        tables = [
            {"carrier_id": "preview", "kind": "preview",
             "header": ["名称", "金额", "金额"], "rows": [["R", "10", "10"]]},
            {"carrier_id": "file", "kind": "export",
             "header": ["名称", "金额"], "rows": [["R", "10"]]}]
        spec = {"must_columns": ["金额"]}
        out = self.dir / "o.json"
        fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                 "--spec", self._write("s.json", spec), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        by_id = {c["carrier_id"]: c for c in report["carriers"]}
        self.assertIn("duplicate_column",
                      [f["kind"] for f in by_id["preview"]["findings"]])
        self.assertEqual(by_id["file"]["findings"], [])

    def test_normal_report_content_verified(self):
        f = self.dir / "report.md"
        f.write_text("月度报表：含图表\n", encoding="utf-8")
        doc = {"claims": [{
            "claim_id": "M-R2", "promise_kind": "file_content",
            "claim_text_ref": "reply.md#L2", "object_ref": "report.md",
            "content_observed": {"present": True, "evidence": ["ev/read.md"]},
            "object_match_evidence": {"matched": True, "evidence": ["ev/obj.md"]}}]}
        out = self.dir / "o.json"
        mp.main(["audit", "--claims", self._write("c.json", doc),
                 "--root", str(self.dir), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["claims"][0]["state"], "verified")

    def test_legal_entry_only_promise_not_misjudged(self):
        # 合法例外：仅承诺提供生成入口且未声称已生成——不得写成已交付
        doc = {"claims": [{
            "claim_id": "M-R4", "promise_kind": "generation_entry",
            "claim_text_ref": "reply.md#L2"}]}
        out = self.dir / "o.json"
        rc = mp.main(["audit", "--claims", self._write("c.json", doc),
                      "--root", str(self.dir), "--out", str(out)])
        self.assertEqual(rc, 0)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["claims"][0]["state"], "entry_only_no_artifact")

    def test_insufficient_evidence_content_unverified(self):
        f = self.dir / "report.md"
        f.write_text("内容\n", encoding="utf-8")
        doc = {"claims": [{
            "claim_id": "M-R3", "promise_kind": "file_content",
            "claim_text_ref": "reply.md#L2", "object_ref": "report.md"}]}
        out = self.dir / "o.json"
        mp.main(["audit", "--claims", self._write("c.json", doc),
                 "--root", str(self.dir), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["claims"][0]["state"], "content_unverified")


class ActivityManagementTests(CrossBusinessBase):
    """活动管理：移动端详情错误进入桌面后台；报名链接指向错误活动。"""

    def test_abnormal_mobile_detail_lands_on_desktop_console(self):
        doc = {"links": [{
            "link_id": "L-A1", "displayed_text": "活动详情",
            "page_opened": True, "module": "管理后台", "expected_module": "活动详情",
            "object_id": "ACT-1", "expected_object_id": "ACT-1",
            "role_or_qualification": {"current_role": "组织者", "qualified": True},
            "promised_action": "查看活动详情", "promised_action_present": True,
            "terminal": "pc", "expected_terminal": "mobile"}]}
        out = self.dir / "o.json"
        lc.main(["audit", "--links", self._write("l.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["links"][0]["state"], "entry_mismatch")

    def test_abnormal_signup_link_points_to_wrong_object(self):
        doc = {"links": [{
            "link_id": "L-A2", "displayed_text": "活动A报名",
            "page_opened": True, "module": "活动报名", "expected_module": "活动报名",
            "object_id": "ACT-2", "expected_object_id": "ACT-1",
            "role_or_qualification": {"current_role": "参与者", "qualified": True},
            "promised_action": "报名", "promised_action_present": True,
            "terminal": "mobile"}]}
        out = self.dir / "o.json"
        lc.main(["audit", "--links", self._write("l.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("object_mismatch", kinds)

    def test_normal_link_verified(self):
        doc = {"links": [{
            "link_id": "L-A3", "displayed_text": "活动详情",
            "page_opened": True, "module": "活动详情", "expected_module": "活动详情",
            "object_id": "ACT-1", "expected_object_id": "ACT-1",
            "role_or_qualification": {"current_role": "参与者", "qualified": True},
            "promised_action": "查看详情", "promised_action_present": True,
            "terminal": "mobile", "expected_terminal": "mobile"}]}
        out = self.dir / "o.json"
        lc.main(["audit", "--links", self._write("l.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["links"][0]["state"], "entry_verified")

    def test_legal_side_effect_not_authorized(self):
        doc = {"links": [{
            "link_id": "L-A4", "displayed_text": "取消活动",
            "page_opened": True, "module": "活动管理", "expected_module": "活动管理",
            "object_id": "ACT-1", "expected_object_id": "ACT-1",
            "role_or_qualification": {"current_role": "组织者", "qualified": True},
            "promised_action": "取消活动", "promised_action_present": True,
            "side_effect": True, "terminal": "pc"}]}
        out = self.dir / "o.json"
        lc.main(["audit", "--links", self._write("l.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["links"][0]["state"], "not_authorized")

    def test_insufficient_evidence_module_unobserved(self):
        doc = {"links": [{
            "link_id": "L-A5", "displayed_text": "活动详情",
            "page_opened": True, "module": None, "object_id": None,
            "role_or_qualification": {}, "promised_action": "查看详情",
            "promised_action_present": None, "terminal": "mobile"}]}
        out = self.dir / "o.json"
        lc.main(["audit", "--links", self._write("l.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["links"][0]["state"], "entry_mismatch")


class GenericClarifyCrossBusinessTests(CrossBusinessBase):
    """泛化补充：澄清机制在非问卷业务上的语义判定。"""

    def test_conversion_changing_intent_is_flagged(self):
        doc = {"records": [{
            "id": "SC-G1", "input_kind": "needs_conversion",
            "genuine_ambiguity": "multiple_interpretations",
            "agent_behavior": "executed_alternative",
            "user_confirmed_alternative": False,
            "intent_changed_without_confirmation": True}]}
        out = self.dir / "o.json"
        sc.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["records"][0]["state"], "intent_change_unconfirmed")

    def test_reply_claims_duplicate_disclosure_generic(self):
        reply = {"reply_id": "R-G1", "main_task_result": "pass", "segments": [
            {"segment_id": "S1", "text_ref": "r.md#1", "claim_type": "supplementary",
             "summary": "同一段话"},
            {"segment_id": "S2", "text_ref": "r.md#2", "claim_type": "supplementary",
             "summary": "同一段话"}]}
        out = self.dir / "o.json"
        rc4.main(["register", "--reply", self._write("r.json", reply), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["duplicate_segments"], ["S1+S2"])


class WarehouseFulfillmentCrossBusinessTests(CrossBusinessBase):
    """非问卷业务（仓储订单履约）：同一套实现覆盖历史状态、不可替代动作与错位数据。"""

    def test_history_state_hidden_vs_deleted_and_legal_duplicate_values(self):
        # 订单隐藏备注但持久化仍有旧值：只列待复核，不判“已删除”
        res = obr.review([{"id": "WH-1", "object": "配送备注", "object_id": "SHIP-1",
                           "version": 3, "saved": "冷链配送", "shown": "",
                           "record_id": "SHIP-1", "evidence": ["detail.png"]}])
        self.assertEqual(res["findings"][0]["kind"], "saved_shown")
        self.assertEqual(res["findings"][0]["verdict"], "pending_review")
        # 合法重复业务值（多张订单同状态）不触发数据不足
        findings, disclosures = fc.check_table(
            ["运单号", "状态", "重量"],
            [["S-1", "待揽收", "2"], ["S-2", "待揽收", "5"]],
            {"unique_key": ["运单号"]})
        self.assertEqual(findings, [])
        self.assertEqual(disclosures, [])

    def test_irreversible_refund_cannot_be_replaced_by_cancel_order(self):
        block = {"task_id": "T-REFUND", "object_id": "ORDER-9",
                 "action": "确认退款", "blocked_at": "2026-12-30T10:00:00+08:00",
                 "side_effect_pending": False,
                 "conditions": [{"id": "C1", "condition": "已退款到账", "expected": "已退款"}]}
        ev = self.dir / "refund.txt"
        ev.write_text("已退款", encoding="utf-8")
        # 非等价替代“取消订单”只算新观察，不能满足原恢复条件
        substitute = {"observed_at": "2026-12-30T10:05:00+08:00", "object_id": "ORDER-9",
                      "items": [{"condition_id": "C1", "observed": "已取消订单",
                                 "object_id": "ORDER-9", "evidence": "取消截图",
                                 "evidence_paths": [str(ev)]}]}
        bad = br.verify_recovery(block, substitute)
        self.assertFalse(bad["recovered"])
        self.assertIn("condition_not_met", [p["kind"] for p in bad["problems"]])
        fresh = {"observed_at": "2026-12-30T10:06:00+08:00", "object_id": "ORDER-9",
                 "items": [{"condition_id": "C1", "observed": "已退款",
                            "object_id": "ORDER-9", "evidence": "退款回执",
                            "evidence_paths": [str(ev)]}]}
        ok = br.verify_recovery(block, fresh)
        self.assertTrue(ok["recovered"])
        self.assertFalse(ok["auto_pass"])
        self.assertTrue(ok["requeue"])

    def test_misaligned_columns_only_prompt_when_target_needs_distinction(self):
        f, d = fc.check_table(
            ["运单号", "重量", "体积"],
            [["S-1", "3", "3"], ["S-2", "3", "3"]],
            {"distinguish_columns": ["重量", "体积"]})
        self.assertEqual(f, [])
        self.assertIn("data_insufficient_column_distinction", [x["kind"] for x in d])
        # 有差异标记但行交换：证明顺序变化；重名同名不同 ID 不视为同对象
        f2, d2 = fc.check_table(
            ["行号", "运单号"], [["L2", "S-2"], ["L1", "S-1"]],
            {"distinguish_rows": True, "row_marker_columns": ["行号"],
             "expected_row_order": ["L1", "L2"]})
        self.assertEqual(d2, [])
        self.assertEqual(f2[0]["kind"], "row_order_changed")
        rel = {"mr_id": "MR-WH-1", "family": "equivalence", "status": "compiled",
               "acceptance_id": "AC-WH-1", "expected_relation": "等价查询一致"}
        wrong = pe.check_pair(rel, {
            "mr_id": "MR-WH-1", "object_relation": "same_object",
            "baseline": {"value": "待揽收", "object_id": "SHIP-1", "object_name": "运单A"},
            "mutant": {"value": "待揽收", "object_id": "SHIP-2", "object_name": "运单A"},
            "evidence": ["a.png", "b.png"]})
        self.assertEqual(wrong["status"], "inconclusive")
        self.assertEqual(wrong["verification"], "identity_mismatch")
        self.assertIn("同名重建", wrong["reason"])
        cross = pe.check_pair(rel, {
            "mr_id": "MR-WH-1", "object_relation": "cross_object",
            "baseline": {"value": "待揽收", "object_id": "SHIP-1"},
            "mutant": {"value": "待揽收", "object_id": "SHIP-2"},
            "evidence": ["a.png", "b.png"]})
        self.assertEqual(cross["status"], "consistent")
        self.assertTrue(cross["verified"])
        self.assertFalse(cross["business_equivalence_inferred"])


if __name__ == "__main__":
    unittest.main()
