"""LH-AGENT-08：生成产物、媒体与内容承诺真实性（media-promise/1）。

通用机械能力：对非纯字段类承诺分层核查——
  存在引用 → 实际资源存在 → 能够正常加载 → 内容可识别（仅凭外部证据）
  → 与业务对象一致
现有能力无法识别内容时如实披露验证层次，不以资源存在替代内容正确；
批量生成的逐项对应关系单独核对。不新增任何媒体识别依赖。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import base64

import media_promise as mp  # noqa: E402

# 标准 1x1 透明 PNG
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class MediaPromiseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _run(self, claims):
        path = self.dir / "claims.json"
        path.write_text(json.dumps(claims, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "audit.json"
        rc = mp.main(["audit", "--claims", str(path), "--root", str(self.dir),
                      "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def _claim(self, **overrides):
        claim = {
            "claim_id": "M-1",
            "promise_kind": "file_content",
            "claim_text_ref": "evidence/reply.md#L3",
            "claimed_content": "记录清单",
            "object_ref": None,
        }
        claim.update(overrides)
        return {"claims": [claim]}

    def test_missing_resource_reported_not_present(self):
        rc, report = self._run(self._claim(object_ref="out/missing.md"))
        record = report["claims"][0]
        self.assertEqual(record["state"], "not_present")
        self.assertEqual(record["verified_layer"], "referenced")

    def test_existing_text_file_with_claimed_content_reaches_content_layer(self):
        f = self.dir / "out" / "notes.md"
        f.parent.mkdir()
        f.write_text("记录清单：对象A、对象B\n", encoding="utf-8")
        rc, report = self._run(self._claim(
            object_ref="out/notes.md",
            content_observed={"present": True, "evidence": ["evidence/read.md"]}))
        record = report["claims"][0]
        self.assertEqual(record["state"], "object_unverified")
        self.assertEqual(record["verified_layer"], "content_identifiable")

    def test_resource_exists_but_content_unverified_is_disclosed(self):
        # 不以资源存在替代内容正确
        f = self.dir / "out" / "notes.md"
        f.parent.mkdir()
        f.write_text("内容未知\n", encoding="utf-8")
        rc, report = self._run(self._claim(object_ref="out/notes.md"))
        record = report["claims"][0]
        self.assertEqual(record["state"], "content_unverified")
        self.assertEqual(record["verified_layer"], "loads")

    def test_image_loads_but_content_layer_requires_external_evidence(self):
        f = self.dir / "out" / "qr.png"
        f.parent.mkdir()
        f.write_bytes(PNG_1PX)
        rc, report = self._run(self._claim(promise_kind="image", object_ref="out/qr.png"))
        record = report["claims"][0]
        self.assertEqual(record["state"], "content_unverified")
        self.assertEqual(record["verified_layer"], "loads")
        self.assertTrue(record["layer_disclosure"]["content_identifiable"])
        self.assertEqual(record["layer_disclosure"]["content_identifiable"],
                         "requires_external_evidence")

    def test_corrupt_image_does_not_load(self):
        f = self.dir / "out" / "broken.png"
        f.parent.mkdir()
        f.write_bytes(b"not an image at all")
        rc, report = self._run(self._claim(promise_kind="image", object_ref="out/broken.png"))
        record = report["claims"][0]
        self.assertEqual(record["state"], "unreadable")
        self.assertEqual(record["verified_layer"], "resource_exists")

    def test_object_match_evidence_completes_chain(self):
        f = self.dir / "out" / "notes.md"
        f.parent.mkdir()
        f.write_text("记录清单\n", encoding="utf-8")
        rc, report = self._run(self._claim(
            object_ref="out/notes.md",
            content_observed={"present": True, "evidence": ["e1.md"]},
            object_match_evidence={"matched": True, "evidence": ["e2.md"]}))
        record = report["claims"][0]
        self.assertEqual(record["state"], "verified")

    def test_object_match_evidence_negative_keeps_mismatch(self):
        f = self.dir / "out" / "notes.md"
        f.parent.mkdir()
        f.write_text("记录清单\n", encoding="utf-8")
        rc, report = self._run(self._claim(
            object_ref="out/notes.md",
            content_observed={"present": True, "evidence": ["e1.md"]},
            object_match_evidence={"matched": False, "evidence": ["e2.md"]}))
        record = report["claims"][0]
        self.assertEqual(record["state"], "object_mismatch")

    def test_generated_vs_entry_only_mismatch_flagged(self):
        # 声称已生成与仅提供生成入口必须区分
        rc, report = self._run(self._claim(promise_kind="generation_entry",
                                           claim_text_ref="x",
                                           generated_claimed=True))
        record = report["claims"][0]
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("generated_vs_entry_unverified", kinds)

    def test_batch_generation_item_missing(self):
        rc, report = self._run(self._claim(
            promise_kind="batch_generation",
            batch_items=[{"item_id": "A", "object_ref": None},
                         {"item_id": "B", "object_ref": "out/b.md"}]))
        record = report["claims"][0]
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("batch_item_missing", kinds)

    def test_claim_without_object_ref_is_not_present(self):
        # 未取得产物引用 = 未取得承诺对象，不是调用缺口
        rc, report = self._run(self._claim())
        self.assertEqual(rc, 0)
        record = report["claims"][0]
        self.assertEqual(record["state"], "not_present")
        kinds = [f["kind"] for f in record["findings"]]
        self.assertIn("object_ref_missing", kinds)


if __name__ == "__main__":
    unittest.main()
