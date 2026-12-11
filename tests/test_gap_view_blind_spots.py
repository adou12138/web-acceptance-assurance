"""盲区三分类账（gap_view.py --blind-spots）专项测试。

借鉴清单改进方案 2.2（iframe 边界实践 → blind_spot 登记推广）守四件事：
  1. 三分类强制：物理不可测 / 工程未投入 / 成本暂缓；缺分类/缺理由不成条不关闭；
  2. 后两类必须带补测动作＋期限，且**不得计入已关闭**（僵尸登记防线）；
  3. 仅物理不可测类可在 release_confirmed=true（人类放行确认）后留档关闭；
  4. register=None 时输出与旧版完全兼容（不新增条目、不新增披露）。
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import gap_view as gv  # noqa: E402

SCRIPT = ROOT / "scripts" / "gap_view.py"


def _row(**kw):
    base = {"id": "BS-1", "surface": "跨域 iframe", "category": "physical_untestable",
            "reason": "浏览器同源策略限制，无法采集"}
    base.update(kw)
    return base


class BlindSpotEntryTests(unittest.TestCase):
    def test_none_register_is_noop(self):
        self.assertEqual(gv._blind_spot_entries(None), [])
        view = gv.build(coverage={"missing_layers": []})
        self.assertIsNone(view["blind_spots"])

    def test_register_must_be_object_with_array(self):
        for bad in ([], "x", {"blind_spots": "x"}, {}):
            entries = gv._blind_spot_entries(bad)
            self.assertTrue(all(e["kind"] == "blind_spot_register_invalid"
                                for e in entries), bad)

    def test_category_and_reason_required(self):
        entries = gv._blind_spot_entries({"blind_spots": [
            _row(id="BS-A", category="unknown_kind"),
            _row(id="BS-B", category="cost_deferred", reason=""),
        ]})
        kinds = [e["kind"] for e in entries]
        self.assertIn("blind_spot_category_invalid", kinds)
        self.assertIn("blind_spot_reason_missing", kinds)

    def test_physical_open_awaiting_release(self):
        entries = gv._blind_spot_entries({"blind_spots": [_row()]})
        self.assertEqual([e["kind"] for e in entries], ["blind_spot_open"])
        self.assertIn("未获人类放行确认", entries[0]["reason"])

    def test_physical_close_requires_release_confirmed(self):
        entries = gv._blind_spot_entries({"blind_spots": [
            _row(status="closed") ]})
        self.assertEqual([e["kind"] for e in entries], ["blind_spot_close_denied"])
        # 唯一合法关闭形态：release_confirmed + 具名人类放行人
        entries = gv._blind_spot_entries({"blind_spots": [
            _row(status="closed", release_confirmed=True,
                 release_approved_by="张三")]})
        self.assertEqual(entries, [])

    def test_release_requires_named_human_identity(self):
        # 只有 release_confirmed=True 而无放行人 → 不认可（防智能体自授放行）
        entries = gv._blind_spot_entries({"blind_spots": [
            _row(status="closed", release_confirmed=True)]})
        self.assertEqual([e["kind"] for e in entries], ["blind_spot_close_denied"])
        self.assertIn("未登记放行人", entries[0]["reason"])
        # 放行人自称为智能体身份 → 不认可
        for ident in ("agent", "assistant", "砺衡", "智能体"):
            entries = gv._blind_spot_entries({"blind_spots": [
                _row(status="closed", release_confirmed=True,
                     release_approved_by=ident)]})
            self.assertEqual([e["kind"] for e in entries],
                             ["blind_spot_close_denied"], ident)
            self.assertIn("智能体身份", entries[0]["reason"])

    def test_deferred_classes_require_plan_and_never_close(self):
        for category in ("engineering_not_invested", "cost_deferred"):
            entries = gv._blind_spot_entries({"blind_spots": [
                _row(category=category, reason="未投入采集") ]})
            self.assertEqual([e["kind"] for e in entries], ["blind_spot_plan_missing"],
                             category)
            complete = gv._blind_spot_entries({"blind_spots": [
                _row(category=category, reason="未投入采集",
                     next_action="补 CDP 穿透探针", deadline="2026-12-20")]})
            self.assertEqual([e["kind"] for e in complete], ["blind_spot_open"], category)
            self.assertIn("期限", complete[0]["reason"])
            # 声明关闭 → 追加 close_denied，开口条目保留
            claimed = gv._blind_spot_entries({"blind_spots": [
                _row(category=category, reason="未投入采集", status="closed",
                     next_action="补 CDP 穿透探针", deadline="2026-12-20")]})
            self.assertEqual(sorted(e["kind"] for e in claimed),
                             ["blind_spot_close_denied", "blind_spot_open"], category)

    def test_closed_count_only_legal_form(self):
        register = {"blind_spots": [
            _row(status="closed", release_confirmed=True,
                 release_approved_by="张三"),
            _row(id="BS-2", category="cost_deferred", reason="x", status="closed",
                 release_confirmed=True, release_approved_by="张三"),
            _row(id="BS-3", category="physical_untestable", reason="x"),
            # 自授放行不算关闭
            _row(id="BS-4", status="closed", release_confirmed=True,
                 release_approved_by="agent"),
        ]}
        self.assertEqual(gv._blind_spot_closed_count(register), 1)

    def test_build_flow_and_disclosure(self):
        register = {"blind_spots": [
            _row(status="closed", release_confirmed=True,
                 release_approved_by="张三"),
            _row(id="BS-2", category="cost_deferred", reason="视觉回归成本暂缓",
                 next_action="补基线截图", deadline="2026-12-20"),
            _row(id="BS-3", category="engineering_not_invested", reason="未实现",
                 status="closed"),
        ]}
        view = gv.build(coverage={"missing_layers": []}, blind_spots=register)
        bs_entries = [e for e in view["unconfirmed"] if e.get("blind_spot")]
        kinds = sorted(e["kind"] for e in bs_entries)
        self.assertEqual(kinds, ["blind_spot_close_denied", "blind_spot_open",
                                 "blind_spot_plan_missing"])
        self.assertTrue(any("盲区三分类账" in line for line in view["disclosure"]))
        self.assertEqual(view["blind_spots"], register)
        self.assertIn("blind_spots", view["sources_present"])
        self.assertEqual(view["counts"]["total"], len(view["uncovered"])
                         + len(view["unconfirmed"]) + len(view["not_applicable"]))


class BlindSpotCliTests(unittest.TestCase):
    def test_cli_end_to_end(self):
        with __import__("tempfile").TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cov = tmp / "coverage-matrix.json"
            cov.write_text(json.dumps({"missing_layers": []}), encoding="utf-8")
            reg = tmp / "blind-spots.json"
            reg.write_text(json.dumps({"blind_spots": [
                _row(id="BS-1", category="cost_deferred", reason="成本暂缓",
                     next_action="补探针", deadline="2026-12-20")]},
                ensure_ascii=False), encoding="utf-8")
            out = tmp / "gap-view.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--coverage", str(cov),
                 "--blind-spots", str(reg), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertIsNotNone(view["blind_spots"])
            self.assertTrue(any(e["kind"] == "blind_spot_open"
                                for e in view["unconfirmed"]))
            self.assertEqual(view["tool_version"], gv.TOOL_VERSION)


if __name__ == "__main__":
    unittest.main()
