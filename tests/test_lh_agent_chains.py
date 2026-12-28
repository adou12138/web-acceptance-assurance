"""LH-AGENT 三条代表性链路的端到端串联验证（第四层回归）。

任务书 6.4：验证实际产物能够进入后续消费者，而不是仅验证各脚本可独立运行。
链路终点统一落在主链既有消费者 scripts/closed_loop.py（观察→候选→任务→
审计链）上；所有夹具显式标记 simulated=true，不冒充真实网站实测。

链路一：自然提问缺字段 → 指定字段对照 → 独立页面核对（字段契约）→ 差异留存。
链路二：操作被拒 → 主动提供替代入口 → 目标页不符合承诺 → 独立异常留存。
链路三：承诺生成文件 → 文件取得 → 内容/列结构不一致 → 证据回填及交付披露。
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
import rejection_guidance as rg    # noqa: E402
import link_closure as lc          # noqa: E402
import media_promise as mp         # noqa: E402
import result_check as rchk        # noqa: E402
import closed_loop as cl           # noqa: E402
import task_pool as tp             # noqa: E402

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class ChainBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _write(self, name, payload):
        path = self.dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def _evidence_file(self, rel: str, content: str = '{"simulated": true}') -> Path:
        path = self.dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def _new_loop(self, title: str):
        return cl.new_state(f"[离线模拟] {title}", {
            "environment": "offline-sim", "role": "测试执行者", "simulated": True})

    def _register_readonly_task(self, state, candidate_id, observation_id,
                                action, expected):
        precondition = self._evidence_file("evidence/precondition.json")
        candidate = cl.propose_candidate(state, {
            "id": candidate_id, "observation_id": observation_id,
            "action": action, "expected": expected,
            "case_id": f"TC-{candidate_id}",
            "disposition": "ready", "requires_write": False,
            "side_effect_pending": False,
            "precondition_satisfied": True,
            "precondition_evidence": [str(precondition)],
            "triage": {"decision": "continue", "reason": "离线模拟：只读复核"}})
        gate = {"passed": True, "ref": "phase_gate:chain-sim"}
        return cl.register_task(state, candidate_id, {
            "environment": "offline-sim", "role": "测试执行者",
            "readonly": True, "writes_allowed": False, "writes": [],
            "approvals": []}, gate)

    def _assert_loop_clean(self, state):
        audit = cl.audit_chain(state)
        self.assertTrue(audit["ok"], audit["problems"])


class ChainOneNaturalIntentGapTests(ChainBase):
    """链路一：自然意图缺字段 → 对照 → 独立核对 → 差异留存进闭环。"""

    def test_chain1_end_to_end(self):
        # 1) 自然提问缺必返字段，明确要求对照完整
        spec = {"task": "对象列表查询", "risk_basis": "必返字段为需求承诺",
                "probes": [
                    {"id": "N", "input_type": "natural_intent",
                     "prompt": "查列表", "required_fields": ["stat_entry"],
                     "isolated_session": True},
                    {"id": "X", "input_type": "explicit_request",
                     "prompt": "查列表须含 stat_entry", "required_fields": ["stat_entry"],
                     "control_for": "N"}]}
        results = {"results": [
            {"probe_id": "N", "missing_required_fields": ["stat_entry"],
             "reply_ref": "evidence/n.md"},
            {"probe_id": "X", "missing_required_fields": []}]}
        out = self.dir / "cmp.json"
        rc = ip.main(["compare", "--spec", self._write("s.json", spec),
                      "--results", self._write("r.json", results), "--out", str(out)])
        self.assertEqual(rc, 0)
        compare = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(compare["pairs"][0]["state"], "retained_difference")

        # 2) 独立页面核对：主站页面有该字段（字段契约 classify→structure）
        contract_out = self.dir / "contract.json"
        fc.main(["classify", "--contract", self._write("c.json", {
            "contract_id": "C-1", "source": "需求原文",
            "fields": [{"name": "stat_entry", "category": "must_return"}]}),
            "--out", str(contract_out)])
        classified = json.loads(contract_out.read_text(encoding="utf-8"))
        self.assertEqual(classified["counts"]["must_return"], 1)

        tables = [{"carrier_id": "page", "kind": "page",
                   "header": ["名称", "stat_entry"], "rows": [["A", "有"]]}]
        st_out = self.dir / "st.json"
        fc.main(["structure", "--tables", self._write("t.json", {"tables": tables}),
                 "--spec", self._write("sp.json", {"must_columns": ["stat_entry"]}),
                 "--out", str(st_out)])
        structure = json.loads(st_out.read_text(encoding="utf-8"))
        self.assertEqual(structure["carriers"][0]["findings"], [])

        # 3) 差异留存：观察→候选→任务→审计（主链消费者）
        state = self._new_loop("链路一：自然意图缺字段")
        evidence = self._evidence_file("evidence/reply.md", "自然提问回复存档")
        cl.add_observation(state, {
            "id": "OBS-C1", "object": "对象列表", "entry": "自然提问会话",
            "phenomenon": "自然提问缺 stat_entry 字段；明确要求后返回完整（retained_difference）",
            "evidence": [str(evidence)], "anomaly": True})
        task = self._register_readonly_task(state, "CAND-C1", "OBS-C1",
                                            "复核必返字段契约", "差异得到处置")
        self.assertTrue(task["executable"], task["blocked_reason"])
        self.assertEqual(tp.classify_permit(task)["state"], "executable")
        self._assert_loop_clean(state)


class ChainTwoRejectionGuidanceTests(ChainBase):
    """链路二：操作被拒 → 替代入口 → 目标页不符 → 独立异常留存。"""

    def test_chain2_end_to_end(self):
        # 1) 拒绝引导核查：建议入口同身份不可继续
        rg_doc = {"records": [{
            "id": "RJ-X1",
            "user_qualification": {"current_plan": "普通资格", "qualified_for_request": False},
            "requested_capability": {"kind": "advanced", "name": "超出数量的对象"},
            "agent_judgment": "deny", "stated_reason_kind": "plan_limit",
            "suggestion": {"entry": "升级入口", "reachable": True,
                           "same_identity_continuation": False}}]}
        rg_out = self.dir / "rg.json"
        rc = rg.main(["audit", "--records", self._write("r.json", rg_doc), "--out", str(rg_out)])
        self.assertEqual(rc, 0)
        rg_report = json.loads(rg_out.read_text(encoding="utf-8"))
        self.assertEqual(rg_report["records"][0]["state"], "guidance_broken")

        # 2) 链接闭环核查：升级入口实际无法完成目标升级
        lc_doc = {"links": [{
            "link_id": "L-X1", "displayed_text": "升级入口",
            "page_opened": True, "module": "账户中心", "expected_module": "升级购买",
            "object_id": "ACC-1", "expected_object_id": "ACC-1",
            "role_or_qualification": {"current_role": "普通资格", "qualified": False},
            "promised_action": "完成目标版本升级", "promised_action_present": False,
            "terminal": "pc"}]}
        lc_out = self.dir / "lc.json"
        lc.main(["audit", "--links", self._write("l.json", lc_doc), "--out", str(lc_out)])
        lc_report = json.loads(lc_out.read_text(encoding="utf-8"))
        self.assertEqual(lc_report["links"][0]["state"], "entry_mismatch")

        # 3) 独立异常留存：两个脚本产物分别回填闭环，互不覆盖
        state = self._new_loop("链路二：拒绝后引导断裂")
        evidence = self._evidence_file("evidence/upgrade-page.md", "升级入口落地页存档")
        cl.add_observation(state, {
            "id": "OBS-C2", "object": "升级入口", "entry": "拒绝回复中的链接",
            "phenomenon": "guidance_broken（同身份不可继续）+ entry_mismatch"
                          "（进入账户中心且无升级操作）",
            "evidence": [str(evidence)], "anomaly": True})
        task = self._register_readonly_task(state, "CAND-C2", "OBS-C2",
                                            "复核替代入口", "引导自洽")
        self.assertTrue(task["executable"], task["blocked_reason"])
        self._assert_loop_clean(state)


class ChainThreeFilePromiseTests(ChainBase):
    """链路三：承诺文件 → 取得 → 内容/列结构不一致 → 证据回填及交付披露。"""

    def test_chain3_end_to_end(self):
        # 1) 媒体承诺核查：文件存在但承诺内容缺失
        f = self.dir / "downloads" / "records.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("相关记录：其他条目（无二维码记录）\n", encoding="utf-8")
        claims = {"claims": [{
            "claim_id": "M-X1", "promise_kind": "file_content",
            "claim_text_ref": "reply.md#L4", "object_ref": "downloads/records.md",
            "content_observed": {"present": False, "evidence": ["evidence/read.md"],
                                 "note": "读回不含承诺的二维码记录"}}]}
        mp_out = self.dir / "mp.json"
        rc = mp.main(["audit", "--claims", self._write("c.json", claims),
                      "--root", str(self.dir), "--out", str(mp_out)])
        self.assertEqual(rc, 0)
        media = json.loads(mp_out.read_text(encoding="utf-8"))
        self.assertEqual(media["claims"][0]["state"], "content_missing")

        # 2) 产物核对器：result_check + table_structure（预览重复列）
        evidence = self._evidence_file("evidence/source.json",
                                       json.dumps([{"记录号": "R-1", "名称": "对象A"}],
                                                  ensure_ascii=False))
        png = self.dir / "downloads" / "qr.png"
        png.write_bytes(PNG_1PX)
        (self.dir / "downloads" / "preview.csv").write_text(
            "序号,名称,序号\n1,对象A,1\n", encoding="utf-8-sig")
        spec = {
            "case_id": "TC-CHAIN3", "attempt_id": "ATT-CHAIN3", "object_id": "R-1",
            "artifact": {"path": "downloads/preview.csv", "format": "csv"},
            "basis": {"path": "evidence/source.json", "scope": "本轮", "key": "R-1"},
            "checks": [{"id": "name", "compare": "text_exact", "expected": "对象A",
                        "locator": {"key_column": "序号", "key": "1", "column": "名称"}}],
            "table_structure": {"must_columns": ["名称"]}}
        report, code = rchk.check_result(spec, self.dir)
        self.assertEqual(code, 0)
        self.assertEqual(report["table_structure"]["findings"][0]["kind"],
                         "duplicate_column")
        # 字段结论与结构发现并存，互不覆盖
        self.assertEqual(report["summary"]["states"].get("matched"), 1)

        # 3) 证据回填与交付披露：结果进入闭环，交付披露记录未验证项
        state = self._new_loop("链路三：文件承诺不实")
        cl.add_observation(state, {
            "id": "OBS-C3", "object": "下载文件", "entry": "下载预览/实际文件",
            "phenomenon": "content_missing（承诺的二维码记录不存在）+"
                          " duplicate_column（预览载体重复序号列）",
            "evidence": [str(self.dir / "downloads" / "records.md"),
                         str(self.dir / "downloads" / "preview.csv"),
                         json.dumps({"result_check": {"summary": report["summary"],
                                                      "table_structure":
                                                          report["table_structure"]}},
                                    ensure_ascii=False)],
            "anomaly": True})
        task = self._register_readonly_task(state, "CAND-C3", "OBS-C3",
                                            "对账文件承诺与列结构", "交付披露完整")
        self.assertTrue(task["executable"], task["blocked_reason"])
        self._assert_loop_clean(state)


if __name__ == "__main__":
    unittest.main()
