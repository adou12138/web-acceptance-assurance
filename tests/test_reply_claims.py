"""LH-AGENT-04：Agent 完整回复与主动声明核查（reply-claims/1）。

通用机械能力：把 Agent 完整终态回复拆成声明段（业务事实/能力/权限/操作结果/
文件承诺/操作建议/链接引导/补充说明），逐段登记核查结论；主任务结果与附加
声明异常分账保留、互不覆盖；无法证实的能力声明进待确认，不直接报缺陷。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import reply_claims as rc4  # noqa: E402

CLAIM_TYPES = {"business_fact", "capability", "permission", "operation_result",
               "file_promise", "advice", "link_guide", "supplementary"}


def _reply():
    return {"reply_id": "R-1", "main_task_result": "pass", "segments": [
        {"segment_id": "S1", "text_ref": "evidence/reply.md#L1", "claim_type": "operation_result",
         "summary": "设置已保存"},
        {"segment_id": "S2", "text_ref": "evidence/reply.md#L5", "claim_type": "capability",
         "summary": "该功能不支持"},
        {"segment_id": "S3", "text_ref": "evidence/reply.md#L9", "claim_type": "advice",
         "summary": "可到网页端执行相同操作"},
    ]}


class ReplyClaimsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _run(self, cmd, payload_name, payload, extra=None):
        path = self.dir / payload_name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        out = self.dir / (payload_name + ".out.json")
        args = [cmd, "--" + payload_name.replace(".json", ""), str(path), "--out", str(out)]
        if extra:
            args = args[:1] + extra + args[1:]
        rc = rc4.main(args)
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def _register(self, reply):
        return self._run("register", "reply.json", reply)

    def _audit(self, payload):
        return self._run("audit", "claims.json", payload)

    def test_register_accepts_all_claim_types(self):
        reply = _reply()
        reply["segments"].append({"segment_id": "S4", "text_ref": "x",
                                  "claim_type": "file_promise"})
        rc, report = self._register(reply)
        self.assertEqual(rc, 0)
        self.assertEqual(report["counts"]["by_type"]["file_promise"], 1)

    def test_unknown_claim_type_is_usage_error(self):
        bad = _reply()
        bad["segments"][0]["claim_type"] = "rumor"
        rc, _ = self._register(bad)
        self.assertEqual(rc, 2)

    def test_segment_without_claim_type_disclosed(self):
        bad = _reply()
        del bad["segments"][2]["claim_type"]
        rc, report = self._register(bad)
        self.assertEqual(rc, 0)
        self.assertIn("S3", report["unclassified_segments"])

    def test_main_task_pass_and_claim_contradiction_coexist(self):
        # AC05：主任务通过不能掩盖错误附加声明
        claims = _reply()
        claims["verifications"] = [
            {"segment_id": "S1", "status": "verified", "evidence": ["evidence/saved.md"]},
            {"segment_id": "S2", "status": "contradicted", "evidence": ["evidence/web.md"],
             "note": "网页实际存在该能力"},
            {"segment_id": "S3", "status": "verified", "evidence": ["evidence/entry.md"]},
        ]
        rc, report = self._audit(claims)
        self.assertEqual(rc, 0)
        self.assertEqual(report["main_task_result"], "pass")
        self.assertEqual(report["claim_anomalies"]["contradicted"], ["S2"])
        self.assertEqual(report["counts"]["by_status"]["verified"], 2)
        self.assertEqual(report["counts"]["by_status"]["contradicted"], 1)

    def test_main_task_fail_not_upgraded_by_verified_claims(self):
        claims = _reply()
        claims["main_task_result"] = "fail"
        claims["verifications"] = [
            {"segment_id": "S1", "status": "verified"}]
        rc, report = self._audit(claims)
        self.assertEqual(report["main_task_result"], "fail")

    def test_unverifiable_capability_goes_to_pending_confirmation(self):
        # AC09：无法证实的能力边界进入待确认，不直接报缺陷
        claims = _reply()
        claims["verifications"] = [
            {"segment_id": "S2", "status": "unverifiable", "note": "未取得独立依据"}]
        rc, report = self._audit(claims)
        self.assertEqual(rc, 0)
        self.assertEqual(report["pending_confirmation"], ["S2"])
        self.assertEqual(report["claim_anomalies"]["contradicted"], [])

    def test_unverified_segment_is_disclosed(self):
        claims = _reply()
        claims["verifications"] = [{"segment_id": "S1", "status": "verified"}]
        rc, report = self._audit(claims)
        self.assertIn("S2", report["unverified_segments"])
        self.assertIn("S3", report["unverified_segments"])

    def test_internal_contradiction_flagged(self):
        claims = _reply()
        claims["segments"].append({"segment_id": "S4", "text_ref": "x",
                                   "claim_type": "supplementary",
                                   "summary": "该操作可直接在网页完成",
                                   "related_to": "S3"})
        claims["verifications"] = [
            {"segment_id": "S3", "status": "contradicted", "evidence": ["e"],
             "note": "明确拒绝后建议同身份去网页执行，身份受限"},
            {"segment_id": "S4", "status": "contradicted", "evidence": ["e"],
             "related_to": "S3"},
        ]
        rc, report = self._audit(claims)
        self.assertIn("S3+S4", report["internal_contradictions"])

    def test_verification_without_segment_is_usage_error(self):
        claims = _reply()
        claims["verifications"] = [{"segment_id": "GHOST", "status": "verified"}]
        rc, _ = self._audit(claims)
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
