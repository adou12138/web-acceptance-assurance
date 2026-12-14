"""classify 归档分类子命令（压时方案 v1.3 W6）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import blind_eval as be  # noqa: E402

SCRIPT = ROOT / "scripts" / "blind_eval.py"


def _score(tmp, verdict="fail", unmatched=("F-2",), name="scores/run-X.json"):
    tmp = Path(tmp)
    path = tmp / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "run_id": "run-X", "verdict": verdict,
        "unmatched_findings": list(unmatched),
        "detection": {"blocker": {"detected": 0, "total": 1, "missed": ["B-06"]}},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _adj(tmp):
    tmp = Path(tmp)
    path = tmp / "adj.json"
    path.write_text(json.dumps({"adjudications": [
        {"finding_id": "F-2", "decision": "valid", "reason": "措辞差异",
         "root_cause": "token 匹配非语义"}]},
        ensure_ascii=False), encoding="utf-8")
    return path


class ClassifyTests(unittest.TestCase):
    def test_fail_with_adjudication_reaches_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            score = _score(tmp)
            adj = _adj(tmp)
            record = be.classify_run(score, "fail", "评审组", adj,
                                     session_mode="cross_session")
            self.assertEqual(record["evaluation_status"], "classified_fail")
            self.assertEqual(json.loads(score.read_text(encoding="utf-8"))
                             ["evaluation_status"], "classified_fail")
            # 计分数据零改动：除 evaluation_status 外其余键原样
            data = json.loads(score.read_text(encoding="utf-8"))
            self.assertEqual(data["verdict"], "fail")
            self.assertEqual(data["unmatched_findings"], ["F-2"])
            cls_path = tmp / "classifications" / "run-X.json"
            self.assertTrue(cls_path.is_file())
            self.assertEqual(json.loads(cls_path.read_text(encoding="utf-8"))
                             ["session_mode"], "cross_session")

    def test_unmatched_without_adjudication_refused(self):
        """未匹配发现未裁定不得终局分类——否则误报率没有分母。"""
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                be.classify_run(_score(tmp), "fail", "评审组")
            self.assertIn("独立裁定", str(ctx.exception))

    def test_decision_verdict_mismatch_refused(self):
        """分类不得改判计分结论。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            score = _score(tmp, verdict="fail", unmatched=())
            with self.assertRaises(ValueError) as ctx:
                be.classify_run(score, "pass", "评审组")
            self.assertIn("不一致", str(ctx.exception))
            # 拒绝后 score 不得被改写
            self.assertNotIn("evaluation_status",
                             json.loads(score.read_text(encoding="utf-8")))

    def test_invalid_requires_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                be.classify_run(_score(tmp), "invalid", "评审组")
            self.assertIn("--note", str(ctx.exception))

    def test_already_classified_refused(self):
        """审核修复 F1：已终态分类拒再次分类——分类记录不可覆盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            score = _score(tmp)
            adj = _adj(tmp)
            be.classify_run(score, "fail", "评审组", adj)
            before = (tmp / "classifications" / "run-X.json").read_text(encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                be.classify_run(score, "fail", "评审组", adj)
            self.assertIn("不可覆盖", str(ctx.exception))
            # 拒绝后分类记录与 score 均不得被改动
            self.assertEqual(
                before,
                (tmp / "classifications" / "run-X.json").read_text(encoding="utf-8"))
            self.assertEqual(json.loads(score.read_text(encoding="utf-8"))
                             ["evaluation_status"], "classified_fail")

    def test_adjudication_must_cover_all_unmatched(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            score = _score(tmp, unmatched=("F-2", "F-18"))
            adj = _adj(tmp)  # 只覆盖 F-2
            with self.assertRaises(ValueError) as ctx:
                be.classify_run(score, "fail", "评审组", adj)
            self.assertIn("F-18", str(ctx.exception))

    def test_score_keeps_lf_after_classify(self):
        """审核修复 F3：写入固定 LF——Windows 下不得把单字段修改变成整文件重写。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            score = _score(tmp)
            be.classify_run(score, "fail", "评审组", _adj(tmp))
            raw = score.read_bytes()
            self.assertNotIn(b"\r\n", raw)
            self.assertIn(b"\n", raw)

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            score = _score(tmp, unmatched=())
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "classify", "--score", str(score),
                 "--decision", "fail", "--classified-by", "评审组",
                 "--session-mode", "same_session", "--note", "演练归档"],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("classified_fail", proc.stdout)
            self.assertTrue((tmp / "classifications" / "run-X.json").is_file())


if __name__ == "__main__":
    unittest.main()
