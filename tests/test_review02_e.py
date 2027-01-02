"""LH-REVIEW-02 E：task_pool --compact 仅配 --schedule --out 的调度精简回传。

与 test_cap_b1.py 同类非空样本：完整 JSON 落盘一次且与旧模式/决策一致；stdout 仅摘要
必要信息、完整路径、推荐顺序、未完成、去重、异常提示及禁行/预算告警；回传字节下降；
冲突或缺少前提退出 2；旧模式输出不变。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _scope(**overrides):
    scope = {"condition": "批量导出", "role": "操作员", "version": "local-1"}
    scope.update(overrides)
    return scope


def _b1_like_sample(base):
    """与 test_cap_b1.py 真实 CLI 场景同构的非空样本：必测、重复可选、不同版本、禁行与阻塞。"""
    scope = _scope()
    shared = {"operation": "只读打开页面核对字段", "object": "导出任务", "entry": "任务详情",
              "expected": "显示字段一致", "requires_write": False, "side_effect_pending": False,
              "risk": "low", "fact_context": scope, **scope}
    items = [
        {**shared, "id": "EXP-MAND", "action": "打开核心入口核对保存", "operation": "打开核心入口核对保存",
         "risk": "high", "fact_context": scope},
        {**shared, "id": "EXP-A", "action": "只读打开页面核对字段"},
        {**shared, "id": "EXP-B", "action": "只读打开页面核对字段"},
        {**shared, "id": "EXP-C", "action": "只读打开页面核对字段", "version": "local-2"},
        {**shared, "id": "EXP-FORBID", "action": "只读打开禁行页面", "operation": "只读打开禁行页面",
         "object": "禁止导出对象", "entry": "禁行入口", "expected": "禁止执行"},
        {"id": "EXP-NEED-B", "status": "BLOCKED", "action": "等待数据", "object": "导出任务",
         "requires_write": False, "side_effect_pending": False, "risk": "low",
         "blocked_reason": "等待数据准备", "recovery_condition": {"condition": "数据就绪", "verified": False}},
    ]
    exp = {"ready": ["EXP-MAND", "EXP-A", "EXP-B", "EXP-C", "EXP-FORBID"], "items": items}
    (base / "exp.json").write_text(json.dumps(exp, ensure_ascii=False), encoding="utf-8")
    (base / "cases.json").write_text(json.dumps({"testcases": []}), encoding="utf-8")
    auth = {"denies": [{"object": "禁止导出对象", "action": "只读打开禁行页面", "reason": "合成禁行样本"}]}
    (base / "auth.json").write_text(json.dumps(auth, ensure_ascii=False), encoding="utf-8")
    return ["--cases", str(base / "cases.json"), "--exploration", str(base / "exp.json"),
            "--authorizations", str(base / "auth.json")]


class CompactScheduleTests(unittest.TestCase):
    def _run_cli(self, args):
        return subprocess.run([sys.executable, str(SCRIPTS / "task_pool.py")] + args,
                              capture_output=True, text=True, encoding="utf-8")

    def test_compact_requires_schedule_out_and_conflicts_with_summary(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        common = _b1_like_sample(base)
        out = base / "should-not-exist.json"
        for extra in (["--compact"],
                      ["--compact", "--schedule"],
                      ["--compact", "--out", str(out)],
                      ["--compact", "--summary", "--schedule", "--out", str(out)],
                      ["--compact", "--schedule", "--summary", "--out", str(out)]):
            res = self._run_cli(common + extra)
            self.assertEqual(res.returncode, 2, (extra, res.stdout, res.stderr))
            self.assertEqual(res.stdout.strip(), "", extra)
            self.assertFalse(out.exists(), extra)

    def test_compact_matches_full_json_summary_and_reduces_bytes(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        common = _b1_like_sample(base)
        full_out = base / "full.json"
        full = self._run_cli(common + ["--schedule", "--remaining-budget", "1", "--out", str(full_out)])
        self.assertEqual(full.returncode, 0, full.stderr)
        full_payload = json.loads(full.stdout)
        self.assertEqual(json.loads(full_out.read_text(encoding="utf-8")), full_payload)
        self.assertIn("pool", full_payload)
        self.assertIn("schedule", full_payload)

        summary = self._run_cli(common + ["--schedule", "--remaining-budget", "1", "--summary"])
        self.assertEqual(summary.returncode, 0, summary.stderr)
        summary_payload = json.loads(summary.stdout)

        compact_out = base / "compact-full.json"
        compact = self._run_cli(common + ["--schedule", "--remaining-budget", "1",
                                          "--out", str(compact_out), "--compact"])
        self.assertEqual(compact.returncode, 0, compact.stderr)
        raw_out = compact_out.read_text(encoding="utf-8")
        # 原完整结果保存一次：落盘内容与旧模式 stdout 完全一致
        self.assertEqual(json.loads(raw_out), full_payload)
        self.assertEqual(raw_out, full.stdout.rstrip("\n"))
        c = json.loads(compact.stdout)
        self.assertEqual(c["schema"], "task-pool-compact/1")
        self.assertEqual(c["full_result_path"], str(compact_out))
        # 既有摘要必要信息不缺失且与 --summary 一致
        for key, value in summary_payload.items():
            if key == "schema":
                continue
            self.assertEqual(c.get(key), value, key)
        sched = full_payload["schedule"]
        self.assertTrue(sched["enabled"])
        # 推荐顺序、未完成、去重、禁行、异常提示与预算告警与完整 JSON 决策一致
        self.assertEqual(c["schedule_ordered_ids"], sched["ordered_ids"])
        self.assertEqual(c["schedule_recommended_ids"], sched["recommended_ids"])
        self.assertEqual(c["schedule_recommended_count"], sched["recommended_count"])
        self.assertEqual(c["schedule_unfinished_ids"], sched["unfinished_ids"])
        self.assertTrue(c["schedule_unfinished_ids"])
        self.assertEqual(c["schedule_deduplicated"], [
            {"task_id": d["task_id"], "duplicate_of": d["duplicate_of"], "sources": d["sources"]}
            for d in sched["deduplicated"]])
        self.assertEqual(c["schedule_deduplicated_count"], len(sched["deduplicated"]))
        self.assertEqual(c["schedule_deduplicated"][0]["task_id"], "EXP-B")
        self.assertEqual(c["schedule_deduplicated"][0]["duplicate_of"], "EXP-A")
        self.assertEqual(c["schedule_forbidden_ids"], sched["forbidden_ids"])
        self.assertEqual(c["schedule_forbidden_ids"], ["EXP-FORBID"])
        self.assertIn("EXP-NEED-B", [row["id"] for row in c["attention_ids"]])
        self.assertTrue(c["budget_warning"])
        self.assertTrue(c["budget_warning"]["budget_limited"])
        self.assertEqual(c["budget_warning"]["remaining_budget"], 1)
        self.assertEqual(c["budget_warning"]["unfinished_count"], len(sched["unfinished_ids"]))
        self.assertTrue(any("剩余预算" in w for w in c["warnings"]))
        self.assertTrue(any("禁行" in w and "EXP-FORBID" in w for w in c["warnings"]))
        # 完整任务正文不进入 stdout，回传字节显著下降
        full_bytes = len(full.stdout.encode("utf-8"))
        compact_bytes = len(compact.stdout.encode("utf-8"))
        self.assertLess(compact_bytes, full_bytes)
        self.assertLess(compact_bytes, int(full_bytes * 0.7))
        self.assertNotIn('"pool"', compact.stdout)
        self.assertNotIn('"decisions"', compact.stdout)
        self.assertNotIn("EXP-NEED-B", json.dumps(c.get("ready_ids")))

    def test_legacy_modes_unchanged_without_compact(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        common = _b1_like_sample(base)
        out = base / "legacy.json"
        legacy_full = self._run_cli(common + ["--schedule", "--out", str(out)])
        self.assertEqual(legacy_full.returncode, 0, legacy_full.stderr)
        payload = json.loads(legacy_full.stdout)
        self.assertNotIn("full_result_path", payload)
        self.assertEqual(payload["pool"]["schema"], "task-pool/1")
        self.assertEqual(out.read_text(encoding="utf-8"), legacy_full.stdout.rstrip("\n"))
        plain = self._run_cli(common + ["--schedule"])
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(json.loads(plain.stdout), payload)
        summary = self._run_cli(common + ["--schedule", "--summary"])
        self.assertEqual(summary.returncode, 0, summary.stderr)
        sp = json.loads(summary.stdout)
        self.assertEqual(sp["schema"], "task-pool-summary/1")
        self.assertNotIn("full_result_path", sp)
        self.assertEqual(sp["schedule_recommended_ids"], payload["schedule"]["recommended_ids"])
        self.assertEqual(sp["schedule_unfinished_ids"], payload["schedule"]["unfinished_ids"])
        plain_pool = self._run_cli(common)
        self.assertEqual(plain_pool.returncode, 0, plain_pool.stderr)
        self.assertEqual(json.loads(plain_pool.stdout)["schema"], "task-pool/1")
        self.assertNotIn("schedule", json.loads(plain_pool.stdout))

    def test_compact_with_disabled_schedule_keeps_fallback_note(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        common = _b1_like_sample(base)
        out = base / "off.json"
        res = self._run_cli(common + ["--schedule", "--out", str(out), "--compact",
                                      "--feature-flags", json.dumps({"adaptive_scheduling": False})])
        self.assertEqual(res.returncode, 0, res.stderr)
        full_payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertFalse(full_payload["schedule"]["enabled"])
        c = json.loads(res.stdout)
        self.assertEqual(c["schema"], "task-pool-compact/1")
        self.assertFalse(c["schedule_enabled"])
        self.assertTrue(c["warnings"])
        self.assertIsNone(c["budget_warning"])
        self.assertEqual(c["schedule_recommended_ids"], [])


if __name__ == "__main__":
    unittest.main()
