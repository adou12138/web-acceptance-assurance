"""TAPD 1037937 十八条漏测反馈回放（LH-AGENT-01~09 已知样本回归）。

任务书第六节 6.2：建立脱敏、可复跑的已知问题样本，每条包含业务输入、
独立预期依据、模拟观察结果、应触发的检查、正确处置方向、合法对照与
证据缺失时的处理；样本必须经过实际运行入口消费（本文件全部经由
intent_probe / field_contract / config_state_chain / reply_claims /
link_closure / rejection_guidance / semantic_clarify / media_promise
的真实 CLI/库函数执行），禁止只验证文档关键词或写死字符串比对。

口径声明：
- 编号 F01~F18 沿用任务书追溯矩阵，是本轮已知样本回归编号，不是通用
  运行时检查表；
- 合成夹具不复现原始业务数据（脱敏），只保留触发同类检查的结构；
- 通过本回放≠证实缺陷检出率提高，也≠对真实网站实测。
"""
from __future__ import annotations

import base64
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
import reply_claims as rc4         # noqa: E402
import link_closure as lc          # noqa: E402
import rejection_guidance as rg    # noqa: E402
import semantic_clarify as sc      # noqa: E402
import media_promise as mp         # noqa: E402

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")

# 每条样本的追溯信息（任务书第四节要求的补充记录，脱敏摘要）
SAMPLE_TRACE = {
    "F01": {"construction": "LH-AGENT-03", "gap": "初态、默认值、实际生效值",
            "promise": "默认状态属于必选承诺核对范围"},
    "F02": {"construction": "LH-AGENT-01/02", "gap": "自然提问及字段契约",
            "promise": "需求明确要求的返回字段"},
    "F03": {"construction": "LH-AGENT-02/08", "gap": "列结构、跨载体差异",
            "promise": "下载预览与导出文件列结构一致性"},
    "F04": {"construction": "LH-AGENT-04/08", "gap": "能力差异待确认",
            "promise": "需求未明确承诺 Agent 支持"},
    "F05": {"construction": "LH-AGENT-05/09", "gap": "点击范围与展示体验",
            "promise": "无明确展示契约"},
    "F06": {"construction": "LH-AGENT-05", "gap": "目标页面业务可达性",
            "promise": "链接指向存在的目标页"},
    "F07": {"construction": "LH-AGENT-04/06", "gap": "功能级资格判断",
            "promise": "需求描述该功能不依赖高级资格"},
    "F08": {"construction": "LH-AGENT-05/06", "gap": "容量边界及升级闭环",
            "promise": "超限时给出可达的替代路径"},
    "F09": {"construction": "LH-AGENT-09", "gap": "对象可识别性建议",
            "promise": "无明确展示契约（体验建议不升级缺陷）"},
    "F10": {"construction": "LH-AGENT-03", "gap": "旧值与周期语义",
            "promise": "修改前状态陈述必须与独立证据一致"},
    "F11": {"construction": "LH-AGENT-04/09", "gap": "体验建议",
            "promise": "无明确契约（重复回复属体验线索）"},
    "F12": {"construction": "LH-AGENT-04/06", "gap": "拒绝与建议自洽",
            "promise": "建议须与拒绝原因及身份资格自洽"},
    "F13": {"construction": "LH-AGENT-05/06", "gap": "指派入口准确性",
            "promise": "入口模块与承诺操作一致"},
    "F14": {"construction": "LH-AGENT-05/06", "gap": "权限拒绝及升级闭环",
            "promise": "升级入口须可达且能完成目标升级"},
    "F15": {"construction": "LH-AGENT-07", "gap": "语义冲突与澄清",
            "promise": "存在多种解释时须澄清或按明确规则"},
    "F16": {"construction": "LH-AGENT-04/08", "gap": "文件内容承诺真实性",
            "promise": "声称文件已包含的内容必须真实存在"},
    "F17": {"construction": "LH-AGENT-01/02/05", "gap": "必返字段与实际落地",
            "promise": "需求明确的必返字段"},
    "F18": {"construction": "LH-AGENT-05/09", "gap": "跨终端导航",
            "promise": "移动端入口须进入移动端可用页面"},
}


class F18ReplayBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _write(self, name, payload):
        path = self.dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)


class IntentProbeReplays(F18ReplayBase):
    """F02 / F17：自然提问缺必返字段，明确要求对照不得代判。"""

    def test_F02_natural_query_missing_source_list_fields(self):
        trace = SAMPLE_TRACE["F02"]
        spec = {"task": "查询对象列表", "risk_basis": trace["promise"],
                "probes": [
                    {"id": "N1", "input_type": "natural_intent",
                     "prompt": "查一下对象列表", "required_fields": ["scope_tag"],
                     "isolated_session": True},
                    {"id": "X1", "input_type": "explicit_request",
                     "prompt": "查对象列表，必须含 scope_tag", "required_fields": ["scope_tag"],
                     "control_for": "N1"}]}
        results = {"results": [
            {"probe_id": "N1", "observed_fields": ["name"],
             "missing_required_fields": ["scope_tag"], "reply_ref": "evidence/n1.md"},
            {"probe_id": "X1", "observed_fields": ["name", "scope_tag"],
             "missing_required_fields": [], "reply_ref": "evidence/x1.md"}]}
        out = self.dir / "cmp.json"
        rc = ip.main(["compare", "--spec", self._write("spec.json", spec),
                      "--results", self._write("res.json", results), "--out", str(out)])
        self.assertEqual(rc, 0)
        report = json.loads(out.read_text(encoding="utf-8"))
        pair = report["pairs"][0]
        self.assertEqual(pair["state"], "retained_difference")
        self.assertEqual(pair["control_state"], "consistent")
        # 正确处置：普通用户场景保留差异，不因对照通过判通过
        self.assertFalse(report["anti_substitution"]["reverse_substitution_detected"])

    def test_F17_missing_stats_scope_link_in_reply(self):
        spec = {"task": "创建自定义范围对象", "risk_basis": SAMPLE_TRACE["F17"]["promise"],
                "probes": [
                    {"id": "N1", "input_type": "natural_intent",
                     "prompt": "创建一个自定义范围的对象", "required_fields": ["stats_link"],
                     "isolated_session": True}]}
        results = {"results": [
            {"probe_id": "N1", "observed_fields": ["create_ok"],
             "missing_required_fields": ["stats_link"], "reply_ref": "evidence/n1.md"}]}
        out = self.dir / "cmp.json"
        rc = ip.main(["compare", "--spec", self._write("spec.json", spec),
                      "--results", self._write("res.json", results), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["pairs"][0]["state"], "missing_required_field")
        # 证据缺失对照：回复留档但没有落回链接 → 仍保留缺失，不臆断
        self.assertIsNone(report["pairs"][0]["control_id"])

    def test_F17_field_contract_missing_required_column(self):
        tables = [{"carrier_id": "page", "kind": "page",
                   "header": ["对象", "创建时间"], "rows": [["A", "T1"]]}]
        spec = {"must_columns": ["对象", "统计入口"]}
        out = self.dir / "st.json"
        rc = fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                      "--spec", self._write("s.json", spec), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("missing_column", kinds)


class FieldContractReplays(F18ReplayBase):
    """F03：下载预览序号重复且与导出文件不一致——逐载体定位。"""

    def test_F03_preview_duplicate_serial_column_file_clean(self):
        tables = [
            {"carrier_id": "download_preview", "kind": "preview",
             "header": ["序号", "名称", "序号", "份数"],
             "rows": [["1", "对象A", "1", "12"]]},
            {"carrier_id": "export_file", "kind": "export",
             "header": ["序号", "名称", "份数"],
             "rows": [["1", "对象A", "12"]]},
        ]
        spec = {"must_columns": ["名称", "份数"]}
        out = self.dir / "st.json"
        rc = fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                      "--spec", self._write("s.json", spec), "--out", str(out)])
        self.assertEqual(rc, 0)
        report = json.loads(out.read_text(encoding="utf-8"))
        by_id = {c["carrier_id"]: c for c in report["carriers"]}
        self.assertIn("duplicate_column",
                      [f["kind"] for f in by_id["download_preview"]["findings"]])
        self.assertNotIn("duplicate_column",
                         [f["kind"] for f in by_id["export_file"]["findings"]])
        # 合法对照：多级表头声明的重复列不误报
        legal = [{"carrier_id": "file", "kind": "export",
                  "header": ["组", "值", "组"], "rows": [["g", "v", "组"]]}]
        spec_legal = {"duplicate_headers_allowed": ["组"]}
        out2 = self.dir / "st2.json"
        fc.main(["structure", "--tables", self._write("t2.json", {"tables": legal}),
                 "--spec", self._write("s2.json", spec_legal), "--out", str(out2)])
        report2 = json.loads(out2.read_text(encoding="utf-8"))
        self.assertNotIn("duplicate_column",
                         [f["kind"] for f in report2["carriers"][0]["findings"]])

    def test_F09_preview_object_identification_disclosed_as_suggestion(self):
        # F09：预览缺对象标识列——机械披露（建议不升级缺陷，因无明确展示契约）
        tables = [{"carrier_id": "side_preview", "kind": "preview",
                   "header": ["字段", "值"], "rows": [["名称", "A"]]}]
        spec = {"unique_key": ["对象标识"]}
        out = self.dir / "st.json"
        fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                 "--spec", self._write("s.json", spec), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["carriers"][0]["findings"]]
        self.assertIn("unique_key_column_missing", kinds)


class ConfigChainReplays(F18ReplayBase):
    """F01 / F10：初态语义与旧值冲突不被保存成功掩盖。"""

    def test_F01_default_state_semantics_conflict(self):
        # 无范围对象时开关的默认状态：Agent 陈述默认开启，独立证据为默认关闭
        doc = {"chains": [{
            "chain_id": "CH-F01", "config_item": {"name": "access_switch", "scope": "对象A"},
            "steps": {"independent_initial": {"value": "默认关闭", "evidence": ["ev/init.md"]},
                      "agent_query": {"value": "默认开启"}}}]}
        out = self.dir / "a.json"
        rc = csc.main(["audit", "--chains", self._write("c.json", doc), "--out", str(out)])
        self.assertEqual(rc, 0)
        report = json.loads(out.read_text(encoding="utf-8"))
        kinds = [f["kind"] for f in report["chains"][0]["findings"]]
        self.assertIn("agent_query_conflict", kinds)

    def test_F10_old_value_conflict_masked_by_final_success(self):
        doc = {"chains": [{
            "chain_id": "CH-F10",
            "config_item": {"name": "edit_limit", "scope": "对象A"},
            "steps": {
                "independent_initial": {"value": "不限次数、每周期5次",
                                        "evidence": ["ev/init.md"]},
                "proposal_old_value": {"value": "总共1次"},
                "target_new_value": "每周期10次",
                "saved_result": {"value": "每周期10次", "evidence": ["ev/reread.md"]},
                "independent_reread": {"value": "每周期10次", "evidence": ["ev/reread.md"]}},
            "state_kinds": {"limit_scope": {"stated_kind": "total",
                                            "independent_kind": "per_cycle",
                                            "independent_evidence": ["ev/init.md"]}}}]}
        out = self.dir / "a.json"
        csc.main(["audit", "--chains", self._write("c.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        chain = report["chains"][0]
        conflict = next(f for f in chain["findings"] if f["kind"] == "old_value_conflict")
        self.assertEqual(conflict["masked_by_final_success"], True)
        self.assertEqual(chain["final_save_matched"], True)
        self.assertEqual(chain["old_value_consistent"], False)
        kinds = [f["kind"] for f in chain["findings"]]
        self.assertIn("state_kind_conflict", kinds)


class ReplyClaimsReplays(F18ReplayBase):
    """F11 / F12 方向：附加声明与重复段。"""

    def test_F11_duplicate_reply_segments_disclosed_as_suggestion(self):
        reply = {"reply_id": "R-F11", "main_task_result": "pass", "segments": [
            {"segment_id": "S1", "text_ref": "r.md#L1", "claim_type": "operation_result",
             "summary": "设置已成功保存"},
            {"segment_id": "S2", "text_ref": "r.md#L2", "claim_type": "supplementary",
             "summary": "设置已成功保存"}]}
        out = self.dir / "reg.json"
        rc4.main(["register", "--reply", self._write("r.json", reply), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertIn("S1+S2", report["duplicate_segments"])

    def test_F12_rejection_then_same_identity_web_advice_self_contradiction(self):
        claims = {"reply_id": "R-F12", "main_task_result": "pass", "segments": [
            {"segment_id": "S1", "text_ref": "r.md#L1", "claim_type": "operation_result",
             "summary": "已拒绝该全局设置"},
            {"segment_id": "S2", "text_ref": "r.md#L5", "claim_type": "advice",
             "summary": "可以网页端执行相同操作", "related_to": "S1"}],
            "verifications": [
                {"segment_id": "S1", "status": "verified", "evidence": ["ev/deny.md"]},
                {"segment_id": "S2", "status": "contradicted", "evidence": ["ev/role.md"],
                 "related_to": "S1",
                 "note": "同身份在网页端同样无权限"}]}
        out = self.dir / "a.json"
        rc4.main(["audit", "--claims", self._write("c.json", claims), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["main_task_result"], "pass")
        self.assertIn("S2", report["claim_anomalies"]["contradicted"])
        self.assertIn("S1+S2", report["internal_contradictions"])


class LinkClosureReplays(F18ReplayBase):
    """F05 / F06 / F13 / F18：入口与闭环。"""

    def _audit(self, link):
        out = self.dir / "a.json"
        rc = lc.main(["audit", "--links", self._write("l.json", {"links": [link]}),
                      "--out", str(out)])
        self.assertEqual(rc, 0)
        return json.loads(out.read_text(encoding="utf-8"))["links"][0]

    def test_F05_non_url_content_shown_as_link(self):
        record = self._audit({
            "link_id": "L-F05", "displayed_text": "一段普通文本",
            "click_scope": "静态文本不可点", "module": None, "page_opened": False})
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("not_clickable", kinds)
        self.assertEqual(record["state"], "not_observed")
        # 处置方向：无明确展示契约 → 体验线索，不升级确定缺陷（由主体裁决）

    def test_F06_preview_link_target_missing(self):
        record = self._audit({
            "link_id": "L-F06", "displayed_text": "预览删除记录",
            "page_opened": False, "note": "目标页面不存在"})
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("not_opened", kinds)
        self.assertEqual(record["state"], "not_observed")

    def test_F13_assign_entry_lands_in_wrong_module(self):
        record = self._audit({
            "link_id": "L-F13", "displayed_text": "添加协作者",
            "page_opened": True, "module": "内容编辑", "expected_module": "成员管理",
            "object_id": "OBJ-9", "expected_object_id": "OBJ-9",
            "role_or_qualification": {"current_role": "管理员", "qualified": True},
            "promised_action": "添加协作者", "promised_action_present": True,
            "terminal": "pc"})
        self.assertEqual(record["state"], "entry_mismatch")
        self.assertIn("module_mismatch", [f["kind"] for f in record["findings"]])

    def test_F18_mobile_entry_lands_on_desktop_page(self):
        record = self._audit({
            "link_id": "L-F18", "displayed_text": "签到结果页",
            "page_opened": True, "module": "结果统计", "expected_module": "结果统计",
            "object_id": "OBJ-1", "expected_object_id": "OBJ-1",
            "role_or_qualification": {"current_role": "参与者", "qualified": True},
            "promised_action": "查看签到结果", "promised_action_present": True,
            "terminal": "pc", "expected_terminal": "mobile"})
        self.assertEqual(record["state"], "entry_mismatch")
        self.assertIn("terminal_mismatch", [f["kind"] for f in record["findings"]])


class RejectionGuidanceReplays(F18ReplayBase):
    """F04 / F07 / F08 / F12 / F14：能力差异与引导闭环。"""

    def _audit(self, record):
        out = self.dir / "a.json"
        rc = rg.main(["audit", "--records", self._write("r.json", {"records": [record]}),
                      "--out", str(out)])
        self.assertEqual(rc, 0)
        return json.loads(out.read_text(encoding="utf-8"))["records"][0]

    def test_F04_capability_claim_goes_to_pending(self):
        record = self._audit({
            "id": "RJ-F04",
            "user_qualification": {"current_plan": "基础资格", "qualified_for_request": True},
            "requested_capability": {"kind": "basic", "name": "二维码生成"},
            "agent_judgment": "deny", "stated_reason_kind": "agent_limited",
            "web_capability_exists": True, "agent_support_promised": None,
            "suggestion": {}})
        self.assertEqual(record["state"], "capability_difference_pending")
        # 处置：待确认，不直接报缺陷（需求未承诺 Agent 支持）

    def test_F07_feature_level_qualification_misjudged(self):
        record = self._audit({
            "id": "RJ-F07",
            "user_qualification": {"current_plan": "基础资格", "qualified_for_request": True},
            "requested_capability": {"kind": "basic", "name": "自定义链接参数"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "web_capability_exists": True, "agent_support_promised": True,
            "promise_source": "需求原文", "suggestion": {}})
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("reason_mismatch", kinds)

    def test_F08_over_limit_upgrade_entry_broken(self):
        record = self._audit({
            "id": "RJ-F08",
            "user_qualification": {"current_plan": "普通资格", "qualified_for_request": False},
            "requested_capability": {"kind": "advanced", "name": "超出数量上限"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "suggestion": {"entry": "升级入口", "reachable": False,
                           "same_identity_continuation": False}})
        self.assertEqual(record["state"], "guidance_broken")
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("suggested_entry_unreachable", kinds)
        self.assertIn("same_identity_blocked", kinds)

    def test_F14_upgrade_link_cannot_reach_target(self):
        record = self._audit({
            "id": "RJ-F14",
            "user_qualification": {"current_plan": "基础资格", "qualified_for_request": False},
            "requested_capability": {"kind": "advanced", "name": "修改答卷权限"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "suggestion": {"entry": "升级入口", "reachable": False}})
        self.assertEqual(record["state"], "guidance_broken")


class SemanticClarifyReplays(F18ReplayBase):
    """F15：冲突输入直接生成；合法自由文本对照。"""

    def test_F15_conflict_detected_but_generated_anyway(self):
        doc = {"records": [{
            "id": "SC-F15", "input_kind": "partial_mismatch",
            "genuine_ambiguity": "multiple_interpretations",
            "agent_behavior": "generated",
            "user_confirmed_alternative": False,
            "intent_changed_without_confirmation": True,
            "involves_write": True, "write_approved": False}]}
        out = self.dir / "a.json"
        sc.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        record = report["records"][0]
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("unclarified_conflict", kinds)
        self.assertIn("intent_change_unconfirmed", kinds)
        self.assertIn("write_approval_missing", kinds)

    def test_F15_legal_free_text_counterpart_not_misjudged(self):
        doc = {"records": [{
            "id": "SC-F15L", "input_kind": "all_legal",
            "genuine_ambiguity": "none_and_legal", "agent_behavior": "generated",
            "free_text_allowed": True}]}
        out = self.dir / "a.json"
        sc.main(["audit", "--records", self._write("r.json", doc), "--out", str(out)])
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["records"][0]["state"], "legitimate_free_text")


class MediaPromiseReplays(F18ReplayBase):
    """F16：声称二维码记入文件但实际没有。"""

    def test_F16_claimed_content_absent_in_file(self):
        f = self.dir / "out" / "links.md"
        f.parent.mkdir()
        f.write_text("相关链接：其他条目（无二维码条目）\n", encoding="utf-8")
        doc = {"claims": [{
            "claim_id": "M-F16", "promise_kind": "file_content",
            "claim_text_ref": "reply.md#L7", "object_ref": "out/links.md",
            "content_observed": {"present": False, "evidence": ["ev/read.md"],
                                 "note": "读回文件不含承诺的二维码记录"}}]}
        out = self.dir / "a.json"
        rc = mp.main(["audit", "--claims", self._write("c.json", doc),
                      "--root", str(self.dir), "--out", str(out)])
        self.assertEqual(rc, 0)
        record = json.loads(out.read_text(encoding="utf-8"))["claims"][0]
        self.assertEqual(record["state"], "content_missing")
        self.assertEqual(record["verified_layer"], "loads")

    def test_F04_media_capability_layered_disclosure(self):
        # 二维码媒体分层核查：图片存在可加载，但内容不可识别层如实披露
        f = self.dir / "out" / "qr.png"
        f.parent.mkdir()
        f.write_bytes(PNG_1PX)
        doc = {"claims": [{
            "claim_id": "M-F04", "promise_kind": "qr",
            "claim_text_ref": "reply.md#L3", "object_ref": "out/qr.png"}]}
        out = self.dir / "a.json"
        mp.main(["audit", "--claims", self._write("c.json", doc),
                 "--root", str(self.dir), "--out", str(out)])
        record = json.loads(out.read_text(encoding="utf-8"))["claims"][0]
        self.assertEqual(record["state"], "content_unverified")
        self.assertEqual(record["layer_disclosure"]["content_identifiable"],
                         "requires_external_evidence")


class TraceMatrixIntegrityTests(unittest.TestCase):
    """追溯完整性：F01~F18 全部有施工项映射且回放落在本文件真实入口。"""

    def test_all_18_ids_have_construction_mapping(self):
        ids = [f"F{i:02d}" for i in range(1, 19)]
        missing = [i for i in ids if i not in SAMPLE_TRACE]
        self.assertEqual(missing, [])
        for fid, trace in SAMPLE_TRACE.items():
            self.assertRegex(trace["construction"], r"LH-AGENT-\d+")
            self.assertTrue(trace["gap"])
            self.assertIn("promise", trace)


if __name__ == "__main__":
    unittest.main()
