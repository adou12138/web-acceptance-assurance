"""变形关系编译＋关键路径标记（mutation_relations.py）专项测试。

G3 第一批守四件事：
  1. 四族关系都要产出记录，且只有机械可判时才标 compiled，否则标
     needs_manual_input 并写明缺哪个字段——"没编出来"不得当作"没有变形风险"；
  2. 关键路径标记只用既有字段；缺 state/plan 的规则进 unverified_rules，
     不得静默当作非关键路径；
  3. 关键路径上没有 compiled 关系必须披露（5.2 条件 2 要求 100% 变形复核）；
  4. 输出不得出现 verdict/severity 等判定字段（判定属裁决阶段）。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import mutation_relations as mr  # noqa: E402

SCRIPT = ROOT / "scripts" / "mutation_relations.py"


def _cases(**kw):
    base = {
        "requirements": [{"id": "REQ-1", "name": "编辑项目名称",
                          "description": "保存后重新打开读回"}],
        "acceptance": [{"id": "AC-1", "requirement_id": "REQ-1",
                        "description": "合法名称可保存", "oracle": "重开读取名称",
                        "elements": {"focus": "保存后读回"},
                        "case_ids": ["TC-1", "TC-2"]}],
        "testcases": [
            {"id": "TC-1", "acceptance_ids": ["AC-1"], "data": {"name": "新名称"},
             "steps": [{"action": "输入并保存"}],
             "assertions": [{"check": "名称", "expect": "新名称"}]},
            {"id": "TC-2", "acceptance_ids": ["AC-1"], "data": {"name": ""},
             "steps": [{"action": "清空后保存"}],
             "assertions": [{"check": "名称", "expect": "原名称"}]},
        ],
    }
    base.update(kw)
    return base


def _by_family(view, family):
    return [r for r in view["relations"] if r["family"] == family]


class CompileTests(unittest.TestCase):
    def test_four_families_always_produce_records(self):
        view = mr.build(_cases())
        self.assertEqual(len(view["relations"]), 4)
        for family in mr.FAMILIES:
            self.assertEqual(len(_by_family(view, family)), 1, family)

    def test_compiled_only_when_mechanically_derivable(self):
        view = mr.build(_cases())
        status = {r["family"]: r["status"] for r in view["relations"]}
        self.assertEqual(status["equivalence"], "compiled")
        self.assertEqual(status["idempotence"], "compiled")
        self.assertEqual(status["inverse"], "compiled")  # 期望「原名称」= 拒绝无副作用
        # 示例数据没有数值字段/量化阈值 → 单调族不得硬凑
        self.assertEqual(status["monotonicity"], "needs_manual_input")
        mono = _by_family(view, "monotonicity")[0]
        self.assertTrue(mono["missing"])
        self.assertNotIn("transform", mono)

    def test_needs_manual_never_reads_as_safe(self):
        view = mr.build(_cases())
        self.assertEqual(view["counts"]["needs_manual_input"], 1)
        self.assertTrue(any("未编译不等于无风险" in line for line in view["disclosure"]))

    def test_invalid_input_rule_declared(self):
        view = mr.build(_cases())
        self.assertIn("被契约拒绝", view["invalid_input_rule"])
        self.assertIn("必报", view["invalid_input_rule"])
        mono = _by_family(view, "monotonicity")[0]
        self.assertNotIn("invalid_input_rule", mono)  # 未编译时不挂规则


class CriticalPathTests(unittest.TestCase):
    def test_keyword_marking_without_inputs_discloses_unverified(self):
        view = mr.build(_cases())
        self.assertEqual(view["critical_path"]["critical_count"], 1)
        item = view["critical_path"]["items"][0]
        self.assertTrue(item["critical"])
        self.assertIn("core_data_flow", item["marked_by"])
        self.assertEqual(len(view["critical_path"]["unverified_rules"]), 2)
        self.assertTrue(any("不得据此判为非关键路径" in line
                            for line in view["disclosure"]))

    def test_funds_and_auth_keywords(self):
        cases = _cases(requirements=[{"id": "REQ-1", "name": "支付退款与权限越权",
                                      "description": "余额扣款与角色鉴权"}])
        view = mr.build(cases)
        marked = view["critical_path"]["items"][0]["marked_by"]
        self.assertIn("funds", marked)
        self.assertIn("auth", marked)

    def test_must_visit_and_surf_high_risk(self):
        cases = _cases()
        cases["testcases"][0]["surface_ids"] = ["SURF-9"]
        state = {"must_visit": ["AC-1"]}
        plan = {"scenarios": [{"risk": "high", "surface_ids": ["SURF-9"]}]}
        view = mr.build(cases, state, plan)
        marked = view["critical_path"]["items"][0]["marked_by"]
        self.assertIn("must_visit", marked)
        self.assertIn("surf_high_risk", marked)
        self.assertEqual(view["critical_path"]["unverified_rules"], [])

    def test_critical_without_compiled_relation_disclosed(self):
        cases = _cases(
            requirements=[{"id": "REQ-1", "name": "支付退款", "description": "余额"}],
            acceptance=[{"id": "AC-1", "requirement_id": "REQ-1",
                         "description": "支付", "oracle": "账单",
                         "elements": {"focus": "扣款"}, "case_ids": []}],
            testcases=[])
        view = mr.build(cases)
        self.assertEqual(view["critical_path"]["critical_count"], 1)
        self.assertTrue(any("5.2 条件 2" in line for line in view["disclosure"]))

    def test_empty_acceptance_disclosed(self):
        view = mr.build({"requirements": [], "acceptance": [], "testcases": []})
        self.assertEqual(view["relations"], [])
        self.assertTrue(any("不得据此认为无变形风险" in line
                            for line in view["disclosure"]))


class DisciplineTests(unittest.TestCase):
    def test_no_verdict_fields_anywhere(self):
        view = mr.build(_cases())
        forbidden = {"verdict", "severity", "confidence", "accepted", "is_blocking"}

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    self.assertNotIn(str(key).lower(), forbidden, key)
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
        walk(view)

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "cases.json"
            src.write_text(json.dumps(_cases(), ensure_ascii=False), encoding="utf-8")
            out = tmp / "mutation-relations.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--cases", str(src), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["tool_version"], mr.TOOL_VERSION)
            self.assertEqual(view["counts"]["relations"], 4)
            self.assertIn("关键路径", proc.stdout)

    def test_cli_missing_cases_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--cases",
                 str(Path(tmp) / "nope.json")],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)

    def test_malformed_rows_not_fatal(self):
        view = mr.build({"requirements": ["junk"],
                         "acceptance": ["junk", {"id": "AC-1"}],
                         "testcases": ["junk"]})
        self.assertEqual(len(view["relations"]), 4)
        self.assertTrue(all(r["status"] == "needs_manual_input"
                            for r in view["relations"]))


if __name__ == "__main__":
    unittest.main()
