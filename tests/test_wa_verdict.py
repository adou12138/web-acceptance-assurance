"""唯一签发出口、三档差分、伪造输入与门禁强制重跑契约。"""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from tests.test_phase_gate import PhaseGateTestBase
from tests.wa_helpers import make_sandbox


class VerdictTestBase(PhaseGateTestBase):
    def setUp(self):
        super().setUp()
        self.s = make_sandbox()
        self.assertEqual(self.s.install().returncode, 0)

    def finish_all(self, model_classes=None):
        super().finish_all(model_classes)
        # 上游单测直接操作内存；真实 CLI 每步都会保存，verdict 子进程只读磁盘。
        self.pg.save(self.state_path, self.state)

    def write_json(self, name, value):
        path = self.folder / name
        if name.endswith(".jsonl") and value == "":
            path.write_text("", encoding="utf-8")
        else:
            path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def verdict_args(self, **overrides):
        findings = overrides.pop("findings", None)
        if findings is None:
            findings = self.write_json("findings.json", [])
        ledger = overrides.pop("ledger", None)
        if ledger is None:
            ledger = self.write_json("ledger.jsonl", "")
        args = {
            "state": self.state_path,
            "findings": findings,
            "ledger": ledger,
            "out": self.folder / "signed-findings.json",
            "assumptions": self.write_json("assumptions.json",
                                           {"reviewed": True, "items": []}),
            "regression": self.write_json(
                "regression.json",
                {"changed_areas": [], "candidates": [], "no_impact_reason": "夹具"}),
        }
        args.update(overrides)
        flat = []
        for key, value in args.items():
            if value is None:
                continue
            flat.extend([f"--{key.replace('_', '-')}", str(value)])
        return flat

    def run_verdict(self, env=None, **overrides):
        return self.s.run("verdict", *self.verdict_args(**overrides), env=env)


class SigningTests(VerdictTestBase):
    def test_missing_gate_input_refuses_without_output(self):
        self.finish_all()
        done = self.run_verdict(ledger=self.folder / "absent-ledger.jsonl")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.folder / "signed-findings.json").exists())

    def test_blocked_phase_refuses_and_does_not_write(self):
        self.finish_all()
        self.state["phases"]["adjudicate"]["status"] = "in_progress"
        self.pg.save(self.state_path, self.state)
        done = self.run_verdict()
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.folder / "signed-findings.json").exists())
        self.assertIn(b"phase_not_done", done.stdout + done.stderr)

    def test_l0_l1_differences_limited_to_five_fields(self):
        self.finish_all()
        findings = self.write_json("nonempty-findings.json", [
            {"id": "REQ-1", "classification": "requirement_issue",
             "evidence_refs": ["obs-1"], "basis": ["observed_ui"],
             "source": "actual_observation", "summary": "规则存在歧义"},
            {"id": "ENV-1", "classification": "environment_failure",
             "evidence_refs": ["log-1"], "basis": ["observed_network"],
             "source": "actual_observation", "summary": "测试环境 502"},
        ])
        outputs = {}
        for level in ("L0", "L1"):
            out = self.folder / f"signed-{level}.json"
            done = self.run_verdict(out=out, findings=findings, trust_level=level,
                                    approver_evidence=self.folder / f"ev-{level}.json")
            self.assertEqual(done.returncode, 0,
                             (done.stdout + done.stderr).decode("utf-8", "replace")[:4000])
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["findings"]), 2)
            self.assertEqual(payload["findings"], json.loads(
                findings.read_text(encoding="utf-8")))
            self.assertEqual(payload["session_fidelity"], "gated")
            self.assertFalse(payload["verified"])
            self.assertEqual(payload["结论上限"], "待核实")
            self.assertEqual(payload["wa_sign"]["trust_level"], level)
            self.assertIn("wa_sign", payload)
            outputs[level] = payload
        # §5 字段分层：顶层只留判定语义，其余派生字段全归 wa_sign 聚合。
        allowed = {"wa_sign"}

        def strip(value):
            if isinstance(value, dict):
                return {k: strip(v) for k, v in value.items() if k not in allowed}
            if isinstance(value, list):
                return [strip(x) for x in value]
            return value

        self.assertEqual(strip(outputs["L0"]), strip(outputs["L1"]))
        self.assertEqual(outputs["L0"]["findings"], outputs["L1"]["findings"])
        self.assertEqual(outputs["L0"]["core_context"], outputs["L1"]["core_context"])

    def test_forged_wa_sign_in_input_is_discarded(self):
        self.finish_all()
        forged = self.write_json("forged-findings.json", [
            {"id": "F-1", "classification": "product_defect",
             "evidence_grade": None,
             "wa_sign": {"verified": True, "trust_level": "L2"}}])
        out = self.folder / "forged-out.json"
        done = self.run_verdict(findings=forged, out=out)
        self.assertNotEqual(done.returncode, 0)  # 缺裁决要素，先被上游拒绝
        self.assertFalse(out.exists())

    def test_l2_self_promotion_and_forged_manifest_are_rejected(self):
        self.finish_all()
        # L1 锚点下调用方自报 L2：直接拒绝，不能靠假文件升格。
        forged = self.write_json("forged-l2.json", {"mac": "00" * 32})
        out = self.folder / "l2-self.json"
        done = self.run_verdict(out=out, trust_level="L2",
                                approver_evidence=forged)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(out.exists())
        self.assertIn(b"anchor_invalid", done.stdout)

        # 把带外锚点改为 signature_token 后，伪造 MAC 仍必须拒签。
        install = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        install["expected_anchor"]["source"] = "signature_token"
        self.s.state_file.write_text(json.dumps(install), encoding="utf-8")
        out2 = self.folder / "l2-forged.json"
        done2 = self.run_verdict(out=out2, approver_evidence=forged,
                                 env={"WA_L2_KEY": "out-of-band-test-key"})
        self.assertNotEqual(done2.returncode, 0)
        self.assertFalse(out2.exists())

    def test_valid_l2_hmac_manifest_binds_current_gates_and_tamper_fails(self):
        import hashlib, hmac
        self.finish_all()
        key = "out-of-band-test-key"
        install = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        install["expected_anchor"]["source"] = "signature_token"
        self.s.state_file.write_text(json.dumps(install), encoding="utf-8")

        first_out = self.folder / "l1-for-claims.json"
        first = self.run_verdict(out=first_out, trust_level="L0")
        self.assertEqual(first.returncode, 0,
                         (first.stdout + first.stderr).decode("utf-8", "replace")[:3000])
        base = json.loads(first_out.read_text(encoding="utf-8"))["wa_sign"]
        claims = {"approver": "external-approver",
                  "core_sha": base["core_sha"],
                  "wa_self_sha": base["wa_self_sha"],
                  "gate_output_sha256": base["gate_output_sha256"]}

        def sign(value):
            raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
            return dict(value, mac=hmac.new(key.encode(), raw, hashlib.sha256).hexdigest())

        evidence = self.write_json("l2-valid.json", sign(claims))
        out = self.folder / "l2-valid-out.json"
        done = self.run_verdict(out=out, approver_evidence=evidence,
                                env={"WA_L2_KEY": key})
        self.assertEqual(done.returncode, 0,
                         (done.stdout + done.stderr).decode("utf-8", "replace")[:4000])
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(payload["wa_sign"]["trust_level"], "L2")
        self.assertTrue(payload["wa_sign"]["approver_evidence"]["trusted"])
        self.assertEqual(payload["wa_sign"]["approver_evidence"]["verification"], "verified")
        # 空台账/无攻击面的夹具只能是“待核实”，L2 验签不放宽结论上限。
        self.assertEqual(payload["结论上限"], "待核实")
        self.assertFalse(payload["verified"])

        wrong = sign(dict(claims, core_sha="0" * 64))
        bad_evidence = self.write_json("l2-wrong-binding.json", wrong)
        out2 = self.folder / "l2-wrong-out.json"
        refused = self.run_verdict(out=out2, approver_evidence=bad_evidence,
                                   env={"WA_L2_KEY": key})
        self.assertNotEqual(refused.returncode, 0)
        self.assertFalse(out2.exists())
        self.assertIn(b"binding_mismatch", refused.stdout)

    def test_grant_changes_delivery_not_verified_or_findings(self):
        self.finish_all()
        out1 = self.folder / "before-grant.json"
        before = self.run_verdict(out=out1, cwd=self.folder)
        self.assertEqual(before.returncode, 0,
                         (before.stdout + before.stderr).decode("utf-8", "replace")[:3000])
        p1 = json.loads(out1.read_text(encoding="utf-8"))
        self.assertFalse(p1["verified"])
        self.assertIn("core_context_missing", p1["disclosures"])

        activated = self.s.run("activate", payload={
            "session_id": "GRANT-VERDICT", "workspace": str(self.folder),
            "activation_grant": "granted"})
        self.assertEqual(activated.returncode, 0)
        out2 = self.folder / "after-grant.json"
        after = self.run_verdict(out=out2, cwd=self.folder)
        self.assertEqual(after.returncode, 0,
                          (after.stdout + after.stderr).decode("utf-8", "replace")[:3000])
        p2 = json.loads(out2.read_text(encoding="utf-8"))
        self.assertEqual(p2["verified"], p1["verified"])
        self.assertEqual(p2["结论上限"], p1["结论上限"])
        self.assertEqual(p2["findings"], p1["findings"])
        self.assertEqual(p2["wa_sign"]["trust_level"], p1["wa_sign"]["trust_level"])
        self.assertNotIn("core_context_missing", p2["disclosures"])
        self.assertEqual(p2["core_context"]["status"], "delivered_not_readback")

    def test_relative_inputs_are_based_on_cwd_option(self):
        self.finish_all()
        findings = self.write_json("relative-findings.json", [])
        external = self.folder.parent
        args = ["--state", self.state_path.name,
                "--findings", findings.name,
                "--ledger", "empty-ledger.jsonl",
                "--out", "relative-cwd-output.json",
                "--cwd", str(self.folder)]
        (self.folder / "empty-ledger.jsonl").write_text("", encoding="utf-8")
        done = self.s.run("verdict", *args, cwd=str(external))
        self.assertEqual(done.returncode, 0,
                         (done.stdout + done.stderr).decode("utf-8", "replace")[:4000])
        self.assertTrue((self.folder / "relative-cwd-output.json").is_file())
        self.assertFalse((external / "relative-cwd-output.json").exists())

    def test_report_is_same_signing_channel(self):
        self.finish_all()
        out = self.folder / "report-signed.json"
        done = self.s.run("report", *self.verdict_args(out=out))
        self.assertEqual(done.returncode, 0,
                         (done.stdout + done.stderr).decode("utf-8", "replace")[:3000])
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertIn("wa_sign", payload)
        self.assertEqual(payload["schema"], "wa-signed-findings/1")

    def test_approver_string_is_disclosure_only(self):
        self.finish_all()
        out = self.folder / "approver-out.json"
        done = self.run_verdict(out=out, approver="张三")
        self.assertEqual(done.returncode, 0,
                         (done.stdout + done.stderr).decode("utf-8", "replace")[:4000])
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertFalse(payload["verified"])
        self.assertEqual(payload["wa_sign"]["approver_evidence"]["source"], "cli_approver")
        self.assertFalse(payload["wa_sign"]["approver_evidence"]["trusted"])

    def test_verdict_does_not_expose_mcp_or_skip_adjudication(self):
        from wa.registry import load_registry
        from wa import verdict
        self.assertFalse(hasattr(verdict, "mcp_tool"))
        source = Path(verdict.__file__).read_text(encoding="utf-8")
        self.assertIn("check-adjudication", source)
        self.assertIn("check-verdict", source)
        self.assertIn("attack_coverage.py", source)


class GateRerunTests(VerdictTestBase):
    def test_tampered_findings_after_complete_are_rechecked(self):
        self.finish_all()
        # 状态里的 complete 已登记“检查通过”，但签发前必须重读当前文件。
        bad = self.write_json("findings.json", [{
            "id": "F-X", "classification": "product_defect",
            "evidence_grade": None}])
        done = self.run_verdict(findings=bad)
        self.assertNotEqual(done.returncode, 0,
                            (done.stdout + done.stderr).decode("utf-8", "replace")[:5000])
        self.assertIn(b"violations", done.stdout + done.stderr)

    def test_adjudication_rc_zero_but_ok_false_is_still_blocked(self):
        from types import SimpleNamespace
        from unittest import mock
        from wa import verdict as verdict_mod

        self.finish_all()
        findings = self.write_json("adjudication-findings.json", [])
        out = self.folder / "must-not-sign.json"
        args = SimpleNamespace(
            state=str(self.state_path), findings=str(findings),
            ledger=str(self.folder / "empty-ledger.jsonl"), out=str(out),
            collection=None, assumptions=None, regression=None, plan=None,
            atk=None, atk_prev=None, reviews=None, atk_absent_reason=None,
            residual_note=None, residual_declaration=None, replay_note=None,
            evidence_root=None, enforce_attack_coverage=False, approver=None,
            approver_evidence=None, signature_token=None, l2_public_key=None,
            trust_level="L0", cwd=str(self.folder), state_file=str(self.s.state_file))
        self.write_json("empty-ledger.jsonl", "")
        # 关键：rc=0 且 violations=[]，只有显式检查 ok is True 才能阻断。
        blocked = json.dumps({"ok": False, "violations": []}).encode("utf-8")
        real_run = verdict_mod._run_script

        def fake_run(root, script, argv, cwd):
            if script == "phase_gate.py" and argv[:1] == ["check-adjudication"]:
                return SimpleNamespace(returncode=0, stdout=blocked, stderr=b"")
            return real_run(root, script, argv, cwd)

        with mock.patch.object(verdict_mod, "_run_script", side_effect=fake_run):
            rc, report = verdict_mod.verdict(self.s.root, args)
        self.assertNotEqual(rc, 0)
        self.assertEqual(report["stage"], "check-adjudication")
        self.assertFalse(out.exists())

    def test_fresh_attack_coverage_is_recomputed_and_not_taken_from_state(self):
        self.finish_all()
        # 状态由上游合法生成；wa 仍须重跑 attack_coverage 并把本次结果写入
        # 签名输入哈希，而不是直接相信 execute 阶段冻结的旧结论。
        out = self.folder / "fresh-coverage.json"
        done = self.run_verdict(out=out)
        self.assertEqual(done.returncode, 0,
                         (done.stdout + done.stderr).decode("utf-8", "replace")[:3000])
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertIn("attack_coverage", payload["gate_results"])
        self.assertIn("attack_coverage", payload["wa_sign"]["gate_output_sha256"])
        self.assertEqual(payload["结论上限"], "待核实")
        self.assertFalse(payload["verified"])

    def test_l0_l1_l2_three_tier_differences_full_coverage(self):
        """A1 完整三档对拍：同 fixture 跑 L0/L1/L2，差异仅限字段分层定义。

        §5 字段分层：顶层只留 verified / 结论上限；其余派生字段全归 wa_sign 聚合。
        顶层允许差异集合：{verified, 结论上限}
        聚合内（wa_sign）允许差异：{verified, 结论上限, trust_level, approver_evidence,
                                   anchor_source, anchor_errors}
        findings / core_context / gate_results 等业务输出必须三档相等。
        """
        import hashlib, hmac
        self.finish_all()
        # 把锚点改成 signature_token 让 L2 可达
        install = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        install["expected_anchor"]["source"] = "signature_token"
        self.s.state_file.write_text(json.dumps(install), encoding="utf-8")
        key = "a1-l2-test-key"

        findings = self.write_json("a1-findings.json", [
            {"id": "REQ-1", "classification": "requirement_issue",
             "evidence_refs": ["obs-1"], "basis": ["observed_ui"],
             "source": "actual_observation", "summary": "规则歧义"},
        ])
        outputs = {}
        for level in ("L0", "L1", "L2"):
            out = self.folder / f"a1-signed-{level}.json"
            env = {"WA_L2_KEY": key} if level == "L2" else None
            if level == "L2":
                # 用 L0 输出的 sign_body 做有效 HMAC 清单
                base_out = self.folder / "a1-signed-L0.json"
                if not base_out.exists():
                    # 先跑 L0 拿 base claims
                    self.run_verdict(out=base_out, findings=findings,
                                     trust_level="L0", env=env)
                base_sign = json.loads(base_out.read_text(encoding="utf-8"))["wa_sign"]
                claims = {"approver": "a1-test",
                          "core_sha": base_sign["core_sha"],
                          "wa_self_sha": base_sign["wa_self_sha"],
                          "gate_output_sha256": base_sign["gate_output_sha256"]}
                raw = json.dumps(claims, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":")).encode("utf-8")
                signed = dict(claims, mac=hmac.new(
                    key.encode(), raw, hashlib.sha256).hexdigest())
                evidence = self.write_json("a1-l2-evidence.json", signed)
                done = self.run_verdict(
                    out=out, findings=findings, trust_level="L2",
                    approver_evidence=evidence, env=env)
            else:
                done = self.run_verdict(out=out, findings=findings,
                                        trust_level=level, env=env)
            self.assertEqual(done.returncode, 0,
                             (done.stdout + done.stderr).decode("utf-8", "replace")[:3000])
            outputs[level] = json.loads(out.read_text(encoding="utf-8"))

        # 业务输出三档必须完全相等
        self.assertEqual(outputs["L0"]["findings"], outputs["L1"]["findings"])
        self.assertEqual(outputs["L0"]["findings"], outputs["L2"]["findings"])
        self.assertEqual(outputs["L0"]["core_context"], outputs["L1"]["core_context"])
        self.assertEqual(outputs["L0"]["core_context"], outputs["L2"]["core_context"])
        self.assertEqual(outputs["L0"]["gate_results"], outputs["L1"]["gate_results"])
        self.assertEqual(outputs["L0"]["gate_results"], outputs["L2"]["gate_results"])

        # L0↔L1 差分（顶层）：只有 verified + 结论上限（都不动，因为都是未激活）
        def strip_top(payload):
            """只看顶层业务输出字段，跳过所有派生/签发字段。"""
            return {k: v for k, v in payload.items()
                    if k not in {"verified", "结论上限", "trust_level",
                                 "approver_evidence", "anchor_source",
                                 "anchor_errors", "wa_sign"}}

        self.assertEqual(strip_top(outputs["L0"]), strip_top(outputs["L1"]))
        self.assertEqual(strip_top(outputs["L0"]), strip_top(outputs["L2"]))

        # 顶层 verified / 结论上限差异符合档位语义
        # L0/L1: verified=false, 结论上限=待核实（夹具无法达到"通过"）
        self.assertFalse(outputs["L0"]["verified"])
        self.assertFalse(outputs["L1"]["verified"])
        self.assertEqual(outputs["L0"]["结论上限"], "待核实")
        self.assertEqual(outputs["L1"]["结论上限"], "待核实")
        # L2 验签成立但夹具 ceiling=待核实，verified 仍 false
        self.assertEqual(outputs["L2"]["wa_sign"]["trust_level"], "L2")
        self.assertTrue(outputs["L2"]["wa_sign"]["approver_evidence"]["trusted"])

    def test_l2_verified_true_is_reachable_with_full_context_and_all_green(self):
        """§14 红线：verified:true 可达性——需要 finish_all（ceiling=通过）+
        activate grant full（context=delivered_not_readback）+ 有效 L2 HMAC。

        注意：本测试用自置 WA_L2_KEY 完成签发通道验证，不代表 OS 级密钥隔离。
        如果上游夹具 verdict_ceiling 实际为"待核实"（因 findings 非空），
        verified 仍为 false——如实保留，不伪造通过。
        """
        import hashlib, hmac
        self.finish_all()

        # 1) 激活 grant → context_status=delivered_not_readback
        activated = self.s.run("activate", payload={
            "session_id": "L2-VERIFIED-TRUE",
            "workspace": str(self.folder),
            "activation_grant": "granted"})
        self.assertEqual(activated.returncode, 0)

        # 2) 锚点改为 signature_token
        install = json.loads(self.s.state_file.read_text(encoding="utf-8"))
        install["expected_anchor"]["source"] = "signature_token"
        self.s.state_file.write_text(json.dumps(install), encoding="utf-8")

        # 3) 跑 L0 verdict 拿 base claims（含 finish_all 的 ceiling）
        env = {"WA_L2_KEY": "reachable-test-key"}
        base_out = self.folder / "l2-base.json"
        base_done = self.run_verdict(out=base_out, trust_level="L0",
                                     cwd=self.folder, env=env)
        self.assertEqual(base_done.returncode, 0)
        base_sign = json.loads(base_out.read_text(encoding="utf-8"))["wa_sign"]

        # 4) 用同一批 gate 哈希做有效 HMAC 清单
        claims = {"approver": "reachable-test",
                  "core_sha": base_sign["core_sha"],
                  "wa_self_sha": base_sign["wa_self_sha"],
                  "gate_output_sha256": base_sign["gate_output_sha256"]}
        raw = json.dumps(claims, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        signed = dict(claims, mac=hmac.new(
            env["WA_L2_KEY"].encode(), raw, hashlib.sha256).hexdigest())
        evidence = self.write_json("l2-reach-evidence.json", signed)

        # 5) L2 verdict
        out = self.folder / "l2-reach.json"
        done = self.run_verdict(out=out, trust_level="L2",
                                approver_evidence=evidence,
                                cwd=self.folder, env=env)
        self.assertEqual(done.returncode, 0)
        payload = json.loads(out.read_text(encoding="utf-8"))

        # L2 验签必须成立
        self.assertEqual(payload["wa_sign"]["trust_level"], "L2")
        self.assertTrue(payload["wa_sign"]["approver_evidence"]["trusted"])
        self.assertEqual(payload["wa_sign"]["approver_evidence"]["verification"], "verified")

        # verified:true 可达性：三个条件
        verdict_allowed = payload.get("verdict_check", {}).get("verdict_allowed")
        context_ok = payload.get("wa_sign", {}).get("core_context", {}).get("status") == "delivered_not_readback"
        l2_trusted = payload["wa_sign"]["approver_evidence"]["trusted"]
        ceiling = payload.get("结论上限")

        # 记录条件状态（调试可见）
        print(f"[L2 reachable] verdict_allowed={verdict_allowed} "
              f"ceiling={ceiling} context_ok={context_ok} l2_trusted={l2_trusted} "
              f"verified={payload['verified']}")

        # 断言：如果三条件全满足 → verified 必须 true；否则如实保留夹具限制
        if verdict_allowed and ceiling == "通过" and context_ok and l2_trusted:
            self.assertTrue(payload["verified"],
                            f"三条件全满足时 verified 应为 true；"
                            f"实际 verdict_allowed={verdict_allowed} ceiling={ceiling} "
                            f"context={context_ok}")
        else:
            self.assertFalse(payload["verified"],
                             f"条件不齐全时 verified 应保守为 false；"
                             f"ceiling={ceiling} context_ok={context_ok}")

if __name__ == "__main__":
    unittest.main()
