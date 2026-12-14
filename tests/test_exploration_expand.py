"""exploration_expand.py（Z1 候选机械展开器）专项测试。

守住五件事：
  1. 规则展开＝方向×L1–L4 减已登记层；格点来源只消费 state_matrix 既有产物；
  2. B6 汇流：ordered 基线全量原样保留（只排序不剔除），候选池补充在后；
  3. 差集双比例带分母；闭合判据与候选展开同粒度（方向×层槽位＋未覆盖格点），
     未覆盖比例≠0 → coverage_closed=false 不得声明闭合；
  4. 三重上限未设＝全量并披露（不预设数字）；历史哈希去重；
  5. 只产候选：候选零判定字段，自检机械可查；冷启动降级如实披露。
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

import exploration_expand as ee  # noqa: E402

SCRIPT = ROOT / "scripts" / "exploration_expand.py"

JUDGMENT = {"severity", "verdict", "status", "bucket", "outcome"}


def _directions():
    return {"directions": [
        {"id": "C01", "name": "车辆列表", "covered_layers": ["L1"]},
        {"id": "C02", "name": "预约试驾", "covered_layers": []},
    ]}


def _gate_report():
    return {"gate": {"next_actions": {
        "ordered": [{"id": "EXP-A", "risk": "high"},
                    {"id": "EXP-B", "risk": "medium"}],
        "frontier": {"seen_fingerprints": ["FP-1"]}}}}


def _matrix():
    return {"uncovered": [
        {"cell_id": "CELL-1", "values": {"role": "买家", "state": "在售"}},
        {"cell_id": "CELL-2", "exclusion_pending": True},
    ]}


class RuleExpansionTests(unittest.TestCase):
    def test_grid_minus_covered_layers(self):
        view = ee.expand(_directions())
        rule = [c for c in view["candidates"] if c["source"] == "rule"]
        # C01 缺 L2-L4 → 3 条；C02 全缺 → 4 条
        self.assertEqual(len(rule), 7)
        by_dir = {c["direction"]: {c["layer"] for c in rule
                                   if c["direction"] == c["direction"]}
                  for c in rule}
        self.assertEqual({c["layer"] for c in rule if c["direction"] == "C01"},
                         {"L2", "L3", "L4"})
        self.assertEqual({c["layer"] for c in rule if c["direction"] == "C02"},
                         {"L1", "L2", "L3", "L4"})

    def test_lattice_consumes_state_matrix_and_excludes_pending(self):
        view = ee.expand(_directions(), state_matrix=_matrix())
        lattice = [c for c in view["candidates"] if c["source"] == "lattice"]
        self.assertEqual(len(lattice), 1)
        self.assertEqual(lattice[0]["ref"], "CELL-1")
        self.assertTrue(any("exclusion_pending 格点 1" in line
                            for line in view["disclosure"]))

    def test_invalid_layer_rejected(self):
        bad = {"directions": [{"id": "C01", "covered_layers": ["L9"]}]}
        with self.assertRaises(ValueError):
            ee.expand(bad)

    def test_malformed_state_matrix_rejected(self):
        with self.assertRaises(ValueError):
            ee.expand(_directions(), state_matrix={"uncovered": "x"})


class MergeAndDiffTests(unittest.TestCase):
    def test_b6_ordered_baseline_untouched(self):
        view = ee.expand(_directions(), gate_report=_gate_report())
        m = view["merge"]
        self.assertEqual(m["ordered_baseline"],
                         _gate_report()["gate"]["next_actions"]["ordered"])
        self.assertEqual(m["ordered_baseline_count"], 2)
        self.assertFalse(view["cold_start"]["degraded"])
        self.assertTrue(any("指纹参照" in line for line in view["disclosure"]))

    def test_diff_ratios_with_denominator_and_closure(self):
        view = ee.expand(_directions())
        d = view["diff"]
        self.assertEqual(d["covered_ratio"], "1/2")
        self.assertEqual(d["uncovered_ratio"], "1/2")
        self.assertEqual(d["uncovered_direction_ids"], ["C02"])
        self.assertFalse(d["coverage_closed"])
        self.assertTrue(any("不得声明覆盖闭合" in line
                            for line in view["disclosure"]))
        full = {"directions": [{"id": "C01", "covered_layers": ["L1", "L2",
                                                         "L3", "L4"]}]}
        d2 = ee.expand(full)["diff"]
        self.assertEqual(d2["covered_ratio"], "1/1")
        self.assertTrue(d2["coverage_closed"])

    def test_partial_layer_registration_is_not_closed(self):
        """回归守卫（bench 演练实测误导形态）：所有方向只登记 L1 时，
        方向触达比 1/1 已"覆盖"，但方向×层槽位 1/4 未覆盖——不得声明闭合。"""
        only_l1 = {"directions": [{"id": "C01", "covered_layers": ["L1"]}]}
        d = ee.expand(only_l1)["diff"]
        self.assertEqual(d["covered_ratio"], "1/1")
        self.assertEqual(d["slots_total"], 4)
        self.assertEqual(d["slots_covered"], 1)
        self.assertEqual(d["slots_uncovered"], 3)
        self.assertEqual(d["uncovered_slot_ratio"], "3/4")
        self.assertFalse(d["coverage_closed"])

    def test_duplicate_covered_layer_not_false_closure(self):
        """回归守卫（重复层伪装全覆盖）：covered_layers 重复列同一层
        （如 ["L1","L1","L1","L1"]）不得把方向×层槽位重复计成 4/4 而误判闭合；
        去重后 slots_covered=1、候选池仍含 L2–L4、coverage_closed=false。"""
        dup = {"directions": [{"id": "C01",
                               "covered_layers": ["L1", "L1", "L1", "L1"]}]}
        view = ee.expand(dup)
        d = view["diff"]
        self.assertEqual(d["slots_covered"], 1)
        self.assertEqual(d["slots_uncovered"], 3)
        self.assertFalse(d["coverage_closed"])
        self.assertEqual({c["layer"] for c in view["candidates"]
                          if c["source"] == "rule"}, {"L2", "L3", "L4"})

    def test_uncovered_lattice_cells_block_closure(self):
        """方向×层全登记但 state_matrix 仍有未覆盖格点 → 不闭合。"""
        full = {"directions": [{"id": "C01", "covered_layers": ["L1", "L2",
                                                         "L3", "L4"]}]}
        view = ee.expand(full, state_matrix=_matrix())
        self.assertEqual(view["diff"]["lattice_uncovered"], 1)
        self.assertFalse(view["diff"]["coverage_closed"])

    def test_empty_directions_diff_unknown_not_closed(self):
        view = ee.expand({"directions": []})
        self.assertIsNone(view["diff"]["coverage_closed"])
        self.assertTrue(any("未知≠闭合" in line for line in view["disclosure"]))

    def test_cold_start_degrades_to_rule_only(self):
        view = ee.expand(_directions())
        self.assertTrue(view["cold_start"]["degraded"])
        self.assertEqual(view["merge"]["ordered_baseline"], [])
        self.assertTrue(any("冷启动降级" in line for line in view["disclosure"]))


class CapsAndDedupTests(unittest.TestCase):
    def test_dedup_skips_seen_hashes(self):
        first = ee.expand(_directions())
        seen = [c["hash"] for c in first["candidates"][:2]]
        second = ee.expand(_directions(), seen_hashes=seen)
        self.assertEqual(second["dedup"]["duplicates_skipped"], 2)
        self.assertEqual(len(second["candidates"]),
                         len(first["candidates"]) - 2)

    def test_caps_enforced_and_disclosed(self):
        view = ee.expand(_directions(), max_per_source=3, max_total=4,
                         max_per_direction=4)
        rule = [c for c in view["candidates"] if c["source"] == "rule"]
        # 只有 rule 一个来源：per_source=3 触顶后无其它来源补位，总数=3
        self.assertEqual(len(rule), 3)
        self.assertEqual(len(view["candidates"]), 3)
        self.assertTrue(any("per_source 触顶" in line
                            for line in view["caps"]["applied"]))
        unset = ee.expand(_directions())
        self.assertTrue(any("未设上限" in line for line in unset["disclosure"]))


class SelfCheckTests(unittest.TestCase):
    def test_candidates_carry_zero_judgment_fields(self):
        view = ee.expand(_directions(), gate_report=_gate_report(),
                         state_matrix=_matrix())
        for cand in view["candidates"]:
            self.assertFalse(JUDGMENT & set(cand))
        self.assertTrue(ee._self_check(view)["ok"])

    def test_candidate_id_and_hash_match_contract_format(self):
        """契约 §1/§3 守卫：EXP 候选 candidate_id 须为 `EXP-<16hex>`（§3 正则
        ^EXP-[0-9a-f]{16}$，不符整批拒绝），hash 为 EXP 专属 16hex 且与
        candidate_id 同源同值（_candidate 对同一 key 各取一次 _hash_token）。
        回归背景：RE 侧同类缺陷（误用"剥离 sha256: 前缀"的 _hash_token）曾因
        无格式断言而 82 passed 未拦住。rule 与 lattice 两生成路径分别断言非空，
        防单路径候选为空时格式检查空转假绿。"""
        view = ee.expand(_directions(), gate_report=_gate_report(),
                         state_matrix=_matrix())
        rule = [c for c in view["candidates"] if c["source"] == "rule"]
        lattice = [c for c in view["candidates"] if c["source"] == "lattice"]
        self.assertTrue(rule, "rule 路径未产候选，格式守卫将空转")
        self.assertTrue(lattice, "lattice 路径未产候选，格式守卫将空转")
        hexdigits = set("0123456789abcdef")
        for cand in rule + lattice:
            cid = cand["candidate_id"]
            self.assertTrue(cid.startswith("EXP-"), cid)
            suffix = cid[len("EXP-"):]
            self.assertEqual(len(suffix), 16, cid)
            self.assertTrue(set(suffix) <= hexdigits, cid)
            h = cand["hash"]
            self.assertEqual(len(h), 16, cid)
            self.assertTrue(set(h) <= hexdigits, cid)
            self.assertEqual(h, suffix, f"hash 与 candidate_id 分叉：{cid}")

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            directions = tmp / "directions.json"
            directions.write_text(json.dumps(_directions(), ensure_ascii=False),
                                  encoding="utf-8")
            gate = tmp / "gate.json"
            gate.write_text(json.dumps(_gate_report()), encoding="utf-8")
            matrix = tmp / "matrix.json"
            matrix.write_text(json.dumps(_matrix()), encoding="utf-8")
            out = tmp / "candidates.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--directions", str(directions),
                 "--gate-report", str(gate), "--state-matrix", str(matrix),
                 "--max-total", "5", "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            view = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(view["tool_version"], ee.TOOL_VERSION)
            self.assertTrue(view["self_check"]["ok"])
            self.assertEqual(len(view["candidates"]), 5)
            self.assertEqual(view["merge"]["ordered_baseline_count"], 2)

    def test_cli_invalid_directions_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"directions": [{"id": ""}]}),
                           encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--directions", str(bad)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
