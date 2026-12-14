"""黄金集回测统计与不可见性校验（golden_recall.py）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import golden_recall as gr  # noqa: E402

SCRIPT = ROOT / "scripts" / "golden_recall.py"


def _seeds(**kw):
    doc = {
        "version": "v1", "rotation_due": "2999-01-01",
        "seeds": [
            {"id": "GOLD-01", "type": "requirement_gap", "description": "入口影响面缺失规则"},
            {"id": "GOLD-02", "type": "boundary", "description": "名称长度上界越界"},
        ],
    }
    doc.update(kw)
    return doc


class SeedTableTests(unittest.TestCase):
    def test_valid_table_no_problems(self):
        check = gr.validate_seeds(_seeds())
        self.assertEqual(check["problems"], [])
        self.assertEqual(set(check["types"]), {"requirement_gap", "boundary"})

    def test_schema_problems(self):
        doc = _seeds(version="", rotation_due="", seeds=[
            {"id": "GOLD-01", "type": "weird", "description": ""},
            {"id": "GOLD-01", "type": "boundary", "description": "x"},
            {"type": "boundary", "description": "y"},
        ])
        problems = " ".join(gr.validate_seeds(doc)["problems"])
        for token in ("version", "rotation_due", "类型非法", "重复", "缺 id"):
            self.assertIn(token, problems)


class RecallTests(unittest.TestCase):
    def test_full_recall_explicit(self):
        view = gr.build(_seeds(), None, {"found": ["GOLD-01", "GOLD-02"]})
        self.assertEqual(view["recall_rate"], 1.0)
        self.assertEqual(view["counts"]["leaks"], 0)

    def test_partial_recall_lists_missing(self):
        view = gr.build(_seeds(), None, {"found": ["GOLD-01"]})
        self.assertEqual(view["missing_ids"], ["GOLD-02"])
        self.assertTrue(any("未全数召回" in line for line in view["disclosure"]))
        # C 项定案：未命中种子保留，触发判据修复，不是退役理由
        self.assertIn("未命中种子保留", view["disclosure"][-1]
                      if "未命中" in view["disclosure"][-1] else
                      " ".join(view["disclosure"]))
        rotation = view["rotation_directive"]
        self.assertEqual(rotation["keep_unrecalled"], ["GOLD-02"])
        self.assertIn("退役只看额度", rotation["retire_rule"])

    def test_rotation_directive_used_swap(self):
        """C 项定案：用过即算'用满'，应轮换；未用则无需轮换。"""
        used = gr.build(_seeds(), None, {"found": ["GOLD-01", "GOLD-02"]})
        self.assertTrue(used["rotation_directive"]["used_swap"])
        self.assertIn("用满即换", used["rotation_directive"]["directive"])
        self.assertTrue(any("轮换提示" in line for line in used["disclosure"]))
        unused = gr.build(_seeds(), None)
        self.assertFalse(unused["rotation_directive"]["used_swap"])
        self.assertIn("无需轮换", unused["rotation_directive"]["directive"])

    def test_weak_inference_counts_as_used(self):
        """弱口径（按产物推断）也是一次回测行为：用满即换生效。"""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "report.md").write_text("探索报告：无种子相关内容", encoding="utf-8")
            view = gr.build(_seeds(), tmp)
            self.assertTrue(view["rotation_directive"]["used_swap"])

    def test_weak_inference_disclosed(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "report.md").write_text("探索报告：无种子相关内容", encoding="utf-8")
            view = gr.build(_seeds(), tmp)
            self.assertTrue(any("弱口径" in line for line in view["disclosure"]))
            self.assertEqual(view["recall_rate"], 0.0)

    def test_no_inputs_disclosed(self):
        view = gr.build(_seeds(), None)
        self.assertIsNone(view["counts"]["found"])
        self.assertEqual(view["missing_ids"], ["GOLD-01", "GOLD-02"])

    def test_leak_via_id_invalidates_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "report.md").write_text("探索报告 GOLD-01 命中", encoding="utf-8")
            view = gr.build(_seeds(), tmp, {"found": ["GOLD-01", "GOLD-02"]})
            self.assertEqual(view["counts"]["leaks"], 1)
            self.assertTrue(any("作废" in line for line in view["disclosure"]))
            # 泄题即作废：正式 recall_rate 置空，观测值保留供排查
            self.assertIsNone(view["recall_rate"])
            self.assertIsNone(view["counts"]["recall_rate"])
            self.assertEqual(view["counts"]["observed_recall_rate"], 1.0)

    def test_no_leak_keeps_recall_rate(self):
        view = gr.build(_seeds(), None, {"found": ["GOLD-01"]})
        self.assertEqual(view["recall_rate"], 0.5)
        self.assertEqual(view["counts"]["observed_recall_rate"], 0.5)

    def test_evaluator_files_excluded_from_leak_scan(self):
        """种子表/召回清单/输出报告自身含种子 id，排除后不算泄题。"""
        with tempfile.TemporaryDirectory() as tmp:
            artifacts = Path(tmp, "artifacts")
            artifacts.mkdir()
            (artifacts / "report.md").write_text("探索报告：无命中", encoding="utf-8")
            seeds_path = Path(tmp, "golden-seeds.json")
            seeds_path.write_text(json.dumps(_seeds(), ensure_ascii=False),
                                  encoding="utf-8")
            recall_path = Path(tmp, "recall.json")
            recall_path.write_text(json.dumps({"found": ["GOLD-01"]}),
                                   encoding="utf-8")
            out_path = artifacts / "golden-recall.json"
            out_path.write_text(json.dumps({"found_ids": ["GOLD-01"]}),
                                encoding="utf-8")
            view = gr.build(_seeds(), str(artifacts),
                            {"found": ["GOLD-01"]},
                            excluded_paths=[str(seeds_path), str(recall_path),
                                            str(out_path)])
            self.assertEqual(view["invisibility_leaks"], [])
            self.assertEqual(view["recall_rate"], 0.5)

    def test_invalid_rotation_due_reported(self):
        doc = _seeds(rotation_due="2026/01/01")
        check = gr.validate_seeds(doc)
        self.assertFalse(check["rotation_due_valid"])
        self.assertTrue(any("非法日期" in p for p in check["problems"]))
        view = gr.build(doc, None, {"found": ["GOLD-01", "GOLD-02"]})
        self.assertFalse(view["seed_table"]["rotation_due_valid"])
        self.assertEqual(view["seed_table"]["rotation_due"], "2026/01/01")

    def test_seed_table_filename_in_artifacts_is_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.md").write_text("引用 golden-seeds.json 完成回测", encoding="utf-8")
            view = gr.build(_seeds(), tmp, {"found": []})
            self.assertTrue(any(l["via"] == "filename" for l in view["invisibility_leaks"]))


class CliTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            seeds = tmp / "seeds.json"
            seeds.write_text(json.dumps(_seeds(), ensure_ascii=False), encoding="utf-8")
            recall = tmp / "recall.json"
            recall.write_text(json.dumps({"found": ["GOLD-01"]}), encoding="utf-8")
            out = tmp / "golden-recall.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--seeds", str(seeds),
                 "--recall", str(recall), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))
                             ["tool_version"], gr.TOOL_VERSION)

    def test_out_inside_artifacts_does_not_self_leak(self):
        """--out 写进产物目录时被排除出扫描，不把输出当泄题源。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            artifacts = tmp / "artifacts"
            artifacts.mkdir()
            seeds = tmp / "seeds.json"
            seeds.write_text(json.dumps(_seeds(), ensure_ascii=False), encoding="utf-8")
            out = artifacts / "golden-recall.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--seeds", str(seeds),
                 "--artifacts", str(artifacts), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["counts"]["leaks"], 0)
            self.assertEqual(view["counts"]["recall_rate"], 0.0)

    def test_requires_artifacts_or_recall(self):
        with tempfile.TemporaryDirectory() as tmp:
            seeds = Path(tmp, "seeds.json")
            seeds.write_text(json.dumps(_seeds()), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--seeds", str(seeds)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
