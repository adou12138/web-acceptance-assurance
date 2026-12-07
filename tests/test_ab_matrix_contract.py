"""A/B 运行矩阵契约（M9）：配对评分、汇总口径与独立裁定。

要锁住的四件事：
1. **配对按（夹具，重复编号）**，不是臂内聚合——臂内聚合把不同环境的运行混在一起，
   配对差值就不再是"同一条件下换个做法"的差值；
2. **主指标先夹具内取均值、再夹具间等权汇总**，不得直接把所有 run 拉平求和；
3. **无效配对必须被识别并排除**（指纹不同/协议不同/预算不同/同一执行方）；
4. **独立裁定逐条覆盖**，漏一条即拒——否则误报率没有可复算的分母。
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURES = ROOT / "docs" / "evals-baseline" / "detection-fixtures"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def score_payload(run_id, fixture_sha, protocol_sha, hits, severity_by_id,
                  executor="exec-1", budget=30, near_misses=None, unmatched=None,
                  scorer_sha=None):
    """构造一份 score.json 等价载荷。hits 为命中的答案 id 列表。"""
    detection = {}
    for severity in ("blocker", "major", "normal"):
        total = [aid for aid, sev in severity_by_id.items() if sev == severity]
        got = [aid for aid in total if aid in hits]
        detection[severity] = {"detected": len(got), "total": len(total),
                               "missed": sorted(set(total) - set(got))}
    return {
        "run_id": run_id,
        "scenario": "fixture",
        "holdout": False,
        "protocol_sha256": protocol_sha,
        "fixture_sha256": fixture_sha,
        "scorer_sha256": scorer_sha if scorer_sha is not None else load("blind_eval").scorer_sha256(),
        "executor": {"name": executor},
        "budget_minutes": budget,
        "detection": detection,
        "detected_total": len(hits),
        "answer_total": len(severity_by_id),
        "near_miss_hits": list(near_misses or []),
        "unmatched_findings": list(unmatched or []),
        "verdict": "pass",
        "reasons": [],
        "warnings": [],
    }


class MatrixBase(unittest.TestCase):
    def setUp(self):
        self.be = load("blind_eval")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.results = self.folder / "results"
        self.protocol_sha = "proto-1"
        self.matrix = {
            "schema": "ab-run-matrix/1",
            "matrix_id": "TEST-M1",
            "frozen_at": "2026-11-21",
            "budget_minutes": 30,
            "fixtures": ["f1", "f2"],
            "arms": {"A": "基线", "B": "候选"},
            "repeats": 2,
            "runs": [
                {"fixture": "f1", "arm": "A", "repeat": 1, "run_id": "f1-A-1"},
                {"fixture": "f1", "arm": "B", "repeat": 1, "run_id": "f1-B-1"},
                {"fixture": "f1", "arm": "A", "repeat": 2, "run_id": "f1-A-2"},
                {"fixture": "f1", "arm": "B", "repeat": 2, "run_id": "f1-B-2"},
                {"fixture": "f2", "arm": "A", "repeat": 1, "run_id": "f2-A-1"},
                {"fixture": "f2", "arm": "B", "repeat": 1, "run_id": "f2-B-1"},
                {"fixture": "f2", "arm": "A", "repeat": 2, "run_id": "f2-A-2"},
                {"fixture": "f2", "arm": "B", "repeat": 2, "run_id": "f2-B-2"},
            ],
            "thresholds": {"primary": "主指标大于 0"},
        }
        self.severity = {"A1": "blocker", "A2": "major", "A3": "normal"}
        self.severity2 = {"B1": "blocker", "B2": "major"}
        self.answers_by_fixture = {
            "f1": {"answers": dict(self.severity), "near_misses": 2, "sha256": "sha-f1"},
            "f2": {"answers": dict(self.severity2), "near_misses": 1, "sha256": "sha-f2"},
        }
        self._fixtures_dir()
        self.fixture_sha = {
            name: self.be.sha256_path(self.folder / "fixtures" / f"{name}.json")
            for name in ("f1", "f2")}
        for name in ("f1", "f2"):
            self.answers_by_fixture[name]["sha256"] = self.fixture_sha[name]

    def write_score(self, fixture, arm, repeat, payload):
        path = self.results / fixture / arm / str(repeat) / "score.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def base_score(self, fixture, arm, repeat, hits, **kwargs):
        severity = self.severity if fixture == "f1" else self.severity2
        run_id = kwargs.pop("run_id", f"{fixture}-{arm}-{repeat}")
        # 协议要求：同一夹具两臂由不同执行方负责（同一执行方跨臂存在学习效应，
        # 配对独立性不成立）。默认按臂派生执行方，需要构造违规场景时显式传入。
        kwargs.setdefault("executor", f"exec-{arm}")
        protocol_sha = kwargs.pop("protocol_sha", self.protocol_sha)
        fixture_sha = kwargs.pop("fixture_sha", self.fixture_sha[fixture])
        payload = score_payload(run_id, fixture_sha, protocol_sha,
                                hits, severity, **kwargs)
        return self.write_score(fixture, arm, repeat, payload)

    def write_matrix(self, matrix=None):
        path = self.folder / "matrix.json"
        path.write_text(json.dumps(matrix or self.matrix, ensure_ascii=False),
                        encoding="utf-8")
        return path

    def _fixtures_dir(self):
        """本地合成夹具目录：答案键与已知反例条数可精确控制。"""
        path = self.folder / "fixtures"
        if not path.exists():
            path.mkdir()
            for name, severity, near_count in (
                    ("f1", self.severity, 2), ("f2", self.severity2, 1)):
                payload = {
                    "hidden_answers": [{"id": aid, "severity": sev}
                                       for aid, sev in severity.items()],
                    "legit_near_misses": [{"id": f"NM-{i}", "category": "c"}
                                          for i in range(1, near_count + 1)],
                }
                (path / f"{name}.json").write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path


class PairingContract(MatrixBase):
    def test_pairing_is_by_fixture_and_repeat(self):
        """配对键是（夹具，重复编号）。"""
        self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"])
        self.base_score("f1", "A", 2, [])
        self.base_score("f1", "B", 2, ["A1"])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertEqual([p["repeat"] for p in pair["pairs"]], [1, 2])
        self.assertEqual(pair["pairs"][0]["run_a"], "f1-A-1")
        self.assertEqual(pair["pairs"][0]["run_b"], "f1-B-1")

    def test_primary_metric_averages_within_fixture_then_across(self):
        """主指标：夹具内取均值，夹具间等权汇总（不是所有 run 拉平求和）。"""
        # f1：A 命中 0，B 命中 1 → 每对差值 +1；两对都这样 → 夹具均值 1.0
        self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"])
        self.base_score("f1", "A", 2, [])
        self.base_score("f1", "B", 2, ["A1"])
        # f2：A 命中 1（B2），B 命中 2（B1+B2）→ 差值 +1；两对都这样 → 夹具均值 1.0
        self.base_score("f2", "A", 1, ["B2"])
        self.base_score("f2", "B", 1, ["B1", "B2"])
        self.base_score("f2", "A", 2, ["B2"])
        self.base_score("f2", "B", 2, ["B1", "B2"])
        pair_f1 = self.be.pair_fixture(self.matrix, "f1", self.results,
                                       self.answers_by_fixture)
        pair_f2 = self.be.pair_fixture(self.matrix, "f2", self.results,
                                       self.answers_by_fixture)
        self.assertEqual(pair_f1["mean_delta_bm"], 1.0)
        self.assertEqual(pair_f2["mean_delta_bm"], 1.0)
        equal_weight = (pair_f1["mean_delta_bm"] + pair_f2["mean_delta_bm"]) / 2
        self.assertEqual(equal_weight, 1.0)

    def test_detail_classifies_hits_by_arm(self):
        """缺陷级明细：新增命中 / 共同命中 / A 有 B 无 / 两臂皆漏。"""
        self.base_score("f1", "A", 1, ["A1", "A2"])
        self.base_score("f1", "B", 1, ["A2", "A3"])
        self.base_score("f1", "A", 2, ["A1", "A2"])
        self.base_score("f1", "B", 2, ["A2", "A3"])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        detail = pair["detail"]
        self.assertEqual([d["id"] for d in detail["newly_detected"]], ["A3"])
        self.assertEqual([d["id"] for d in detail["common"]], ["A2"])
        self.assertEqual([d["id"] for d in detail["only_a"]], ["A1"])
        self.assertEqual([d["id"] for d in detail["missed_both"]], [])
        self.assertEqual(detail["newly_detected"][0]["severity"], "normal")

    def test_invalid_pairs_are_excluded_and_explained(self):
        """无效配对必须被识别、排除并给出原因。"""
        self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"], protocol_sha="proto-2")
        self.base_score("f1", "A", 2, [])
        self.base_score("f1", "B", 2, ["A1"])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertEqual(pair["valid_pairs"], 1)
        invalid = [p for p in pair["pairs"] if not p["valid"]]
        self.assertEqual(len(invalid), 1)
        self.assertTrue(any("协议哈希不同" in r for r in invalid[0]["invalid_reasons"]))
        self.assertFalse(pair["valid"])
    def test_same_executor_invalidates_pair(self):
        """同一执行方跨两臂 → 学习效应，配对独立性不成立。"""
        self.base_score("f1", "A", 1, [], executor="same")
        self.base_score("f1", "B", 1, ["A1"], executor="same")
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertEqual(pair["valid_pairs"], 0)
        self.assertTrue(any("学习效应" in r
                            for r in pair["pairs"][0]["invalid_reasons"]))

    def test_missing_executor_identity_invalidates_pair(self):
        self.base_score("f1", "A", 1, [], executor="")
        self.base_score("f1", "B", 1, ["A1"])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertFalse(pair["pairs"][0]["valid"])
        self.assertTrue(any("执行方标识" in reason
                            for reason in pair["pairs"][0]["invalid_reasons"]))

    def test_score_admission_of_seen_answers_invalidates_pair(self):
        self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"])
        score_path = self.results / "f1" / "A" / "1" / "score.json"
        score = json.loads(score_path.read_text(encoding="utf-8"))
        score["executor"]["saw_answers"] = True
        score_path.write_text(json.dumps(score), encoding="utf-8")
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertFalse(pair["pairs"][0]["valid"])
        self.assertTrue(any("看过答案" in reason
                            for reason in pair["pairs"][0]["invalid_reasons"]))

    def test_budget_mismatch_invalidates_pair(self):
        """两臂预算不同 → 不是同一条件下的对照。"""
        self.base_score("f1", "A", 1, [], budget=30)
        self.base_score("f1", "B", 1, ["A1"], budget=60)
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertEqual(pair["valid_pairs"], 0)
        self.assertTrue(any("预算不一致" in r
                            for r in pair["pairs"][0]["invalid_reasons"]))

    def test_missing_run_is_recorded_as_invalid(self):
        """缺一侧 run → 记为无效配对，不得静默按半个配对算。"""
        self.base_score("f1", "A", 1, [])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertEqual(pair["valid_pairs"], 0)
        self.assertTrue(pair["invalid_pairs"])
        self.assertIn("缺少计分结果", pair["invalid_pairs"][0]["reason"])

    def test_load_matrix_rejects_shrunk_repeat_grid(self):
        """不得通过删除矩阵登记项，把缺 repeat 的缩水集合当成完整实验。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["runs"] = [r for r in matrix["runs"]
                          if not (r["fixture"] == "f1" and r["arm"] == "A"
                                  and r["repeat"] == 2)]
        path = self.write_matrix(matrix)
        with self.assertRaisesRegex(ValueError, "f1.*A.*2|缺.*run"):
            self.be._load_matrix(path)

    def test_load_matrix_rejects_repeat_outside_frozen_grid(self):
        matrix = json.loads(json.dumps(self.matrix))
        matrix["runs"].append({"fixture": "f1", "arm": "A", "repeat": 3,
                               "run_id": "f1-A-3"})
        path = self.write_matrix(matrix)
        with self.assertRaisesRegex(ValueError, "额外.*repeat|repeat.*3|超出"):
            self.be._load_matrix(path)

    def test_load_matrix_rejects_duplicate_coordinate_and_run_id(self):
        duplicate_coordinate = json.loads(json.dumps(self.matrix))
        duplicate_coordinate["runs"].append(
            {"fixture": "f1", "arm": "A", "repeat": 1, "run_id": "another-id"})
        with self.assertRaisesRegex(ValueError, "重复.*f1.*A.*1"):
            self.be._load_matrix(self.write_matrix(duplicate_coordinate))

        duplicate_run_id = json.loads(json.dumps(self.matrix))
        duplicate_run_id["runs"][1]["run_id"] = duplicate_run_id["runs"][0]["run_id"]
        with self.assertRaisesRegex(ValueError, "run_id.*重复|重复.*run_id"):
            self.be._load_matrix(self.write_matrix(duplicate_run_id))

    def test_pair_rejects_run_manifest_identity_and_budget_mismatch(self):
        score_path = self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"])
        run_dir = Path(score_path).parent
        (run_dir / "spec.json").write_text("{}", encoding="utf-8")
        (run_dir / "run.json").write_text(json.dumps({
            "run_id": "copied-from-elsewhere", "budget_minutes": 60,
            "executor_saw_answers": False}), encoding="utf-8")
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        reasons = pair["pairs"][0]["invalid_reasons"]
        self.assertTrue(any("run.json run_id" in reason for reason in reasons), reasons)
        self.assertTrue(any("run.json 预算" in reason for reason in reasons), reasons)

    def test_pair_rejects_unplanned_result_repeat_directory(self):
        self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"])
        extra = self.results / "f1" / "A" / "3"
        extra.mkdir(parents=True)
        (extra / "score.json").write_text("{}", encoding="utf-8")
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertFalse(pair["valid"])
        self.assertTrue(any("额外 repeat" in item["reason"]
                            for item in pair["invalid_pairs"]))

    def test_pair_rejects_score_run_id_and_matrix_budget_mismatch(self):
        self.base_score("f1", "A", 1, [], budget=60)
        self.base_score("f1", "B", 1, ["A1"], budget=60)
        self.base_score("f1", "A", 2, [])
        self.base_score("f1", "B", 2, ["A1"])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertEqual(pair["valid_pairs"], 1)
        self.assertFalse(pair["pairs"][0]["valid"])
        self.assertTrue(pair["pairs"][1]["valid"])
        self.assertTrue(any("矩阵预算" in reason
                            for reason in pair["pairs"][0]["invalid_reasons"]))

        self.base_score("f1", "A", 1, [], run_id="wrong-run")
        self.base_score("f1", "B", 1, ["A1"])
        pair = self.be.pair_fixture(self.matrix, "f1", self.results,
                                    self.answers_by_fixture)
        self.assertTrue(any("run_id" in reason
                            for reason in pair["pairs"][0]["invalid_reasons"]))


class AdjudicationContract(MatrixBase):
    def test_adjudication_must_cover_every_unmatched_finding(self):
        """裁定必须逐条覆盖未匹配发现，漏一条即拒。"""
        score_path = self.base_score("f1", "A", 1, [],
                                     unmatched=[{"id": "F-1"}, {"id": "F-2"}])
        path = self.folder / "adj.json"
        path.write_text(json.dumps({"adjudications": [
            {"finding_id": "F-1", "decision": "valid", "reason": "答案键漏了"}]}),
            encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self.be.adjudicate_findings(str(score_path), str(path))
        self.assertIn("未裁定", str(ctx.exception))

    def test_adjudication_cannot_target_matched_finding(self):
        """机械已命中的发现不得被裁定为无效。"""
        score_path = self.base_score("f1", "A", 1, ["A1"],
                                     unmatched=[{"id": "F-1"}])
        path = self.folder / "adj.json"
        path.write_text(json.dumps({"adjudications": [
            {"finding_id": "A1", "decision": "false_positive", "reason": "x"}]}),
            encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self.be.adjudicate_findings(str(score_path), str(path))
        self.assertIn("不在本次未匹配发现列表内", str(ctx.exception))

    def test_adjudication_rejects_unknown_decision_and_missing_reason(self):
        score_path = self.base_score("f1", "A", 1, [], unmatched=[{"id": "F-1"}])
        path = self.folder / "adj.json"
        path.write_text(json.dumps({"adjudications": [
            {"finding_id": "F-1", "decision": "maybe", "reason": "x"}]}),
            encoding="utf-8")
        with self.assertRaises(ValueError):
            self.be.adjudicate_findings(str(score_path), str(path))
        path.write_text(json.dumps({"adjudications": [
            {"finding_id": "F-1", "decision": "valid", "reason": "  "}]}),
            encoding="utf-8")
        with self.assertRaises(ValueError):
            self.be.adjudicate_findings(str(score_path), str(path))

    def test_adjudication_accepts_real_string_unmatched_ids(self):
        """score_run 实际写的是 ID 字符串，裁定必须按真实结构读取。"""
        score_path = self.base_score("f1", "A", 1, [], unmatched=["F-1", "F-2"])
        path = self.folder / "adj.json"
        path.write_text(json.dumps({"adjudications": [
            {"finding_id": "F-1", "decision": "false_positive", "reason": "无效",
             "root_cause": "RC-1"},
            {"finding_id": "F-2", "decision": "valid", "reason": "真缺陷",
             "root_cause": "RC-2"}]}), encoding="utf-8")
        result = self.be.adjudicate_findings(str(score_path), str(path))
        self.assertEqual([item["finding_id"] for item in result["adjudications"]],
                         ["F-1", "F-2"])
        self.assertEqual(result["false_positives_deduped"], 1)

    def test_scores_directory_uses_run_specific_adjudication_path(self):
        score_path = self.base_score("f1", "A", 1, [], unmatched=["F-1"])
        source = Path(score_path)
        scores_dir = source.parent / "scores"
        scores_dir.mkdir()
        archived_score = scores_dir / "f1-A-1.json"
        archived_score.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        source.unlink()
        source.with_name("adjudication.json").unlink(missing_ok=True)
        request = self.folder / "request.json"
        request.write_text(json.dumps({"adjudications": [
            {"finding_id": "F-1", "decision": "false_positive",
             "reason": "无效", "root_cause": "RC-1"}]}), encoding="utf-8")
        result = self.be.adjudicate_findings(archived_score, request)
        expected = source.parent / "adjudications" / "f1-A-1.json"
        self.assertTrue(expected.is_file())
        self.assertEqual(Path(result["adjudication_path"]), expected)
        self.assertFalse((scores_dir / "adjudication.json").exists())
        self.assertEqual(self.be._load_adjudication(archived_score)["scored_run_id"],
                         "f1-A-1")

    def test_false_positives_are_deduped_by_root_cause(self):
        """同一根因的重复发现归并：误报分子按根因去重。"""
        score_path = self.base_score("f1", "A", 1, [],
                                     unmatched=[{"id": "F-1"}, {"id": "F-2"}])
        path = self.folder / "adj.json"
        path.write_text(json.dumps({"adjudications": [
            {"finding_id": "F-1", "decision": "false_positive",
             "reason": "同一根因", "root_cause": "RC-1"},
            {"finding_id": "F-2", "decision": "false_positive",
             "reason": "同一根因", "root_cause": "RC-1"}]}),
            encoding="utf-8")
        result = self.be.adjudicate_findings(str(score_path), str(path))
        self.assertEqual(result["counts"]["false_positive"], 2)
        self.assertEqual(result["false_positives_deduped"], 1)
        self.assertTrue(Path(result["adjudication_path"]).is_file())


class MatrixSummaryContract(MatrixBase):
    """汇总层：用真实夹具目录跑通 CLI。"""

    def _run_matrix(self, matrix_path, results, extra=None):
        out_csv = self.folder / "summary.csv"
        cmd = [sys.executable, str(SCRIPTS / "blind_eval.py"), "matrix",
               "--matrix", str(matrix_path), "--results", str(results),
               "--fixtures-dir", str(FIXTURES), "--out-csv", str(out_csv)]
        cmd.extend(extra or [])
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        return proc, out_csv

    def _single_fixture_matrix(self):
        """只含 f1 的矩阵：避免未产出结果的 f2 干扰分母断言。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["f1"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "f1", "arm": "A", "repeat": 1, "run_id": "f1-A-1"},
            {"fixture": "f1", "arm": "B", "repeat": 1, "run_id": "f1-B-1"},
        ]
        return self.write_matrix(matrix)

    def test_known_near_miss_hits_are_counted_not_zero_placeholder(self):
        """已知反例命中数必须真算；夹具里有反例却报 0，等于把「未测量」报成最好成绩。

        输出形态 `0 / 40` 会被任何读者读成「已知反例零误报」。要么给真值，
        要么给 null + 未测量说明——不允许拿常量 0 顶替。
        """
        matrix_path = self._single_fixture_matrix()
        self.base_score("f1", "A", 1, [], near_misses=[], executor="exec-A")
        self.base_score("f1", "B", 1, ["A1"], near_misses=["NM-1", "NM-2"],
                        executor="exec-B")
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        self.assertEqual(fp["known_near_miss_denominator"], 2,
                         "分母取夹具冻结的已知反例数")
        self.assertEqual(fp["known_near_miss_hits"], 2, "分子取 score.json 的实际命中数")
        self.assertEqual(fp["known_near_miss_rate"], 1.0)
        self.assertTrue(fp["known_near_miss_measured"])
        self.assertNotIn("known_near_miss_hits",
                         [item["field"] for item in fp["not_measured"]])

    def _adjudicate(self, score_path, decisions):
        """按真实 score 结构写同级 adjudication.json；decisions 为 id→结论。"""
        score = json.loads(Path(score_path).read_text(encoding="utf-8"))
        unmatched = score.get("unmatched_findings") or []
        items = []
        for finding in unmatched:
            fid = finding if isinstance(finding, str) else finding["id"]
            decision = decisions.get(fid, "valid")
            items.append({"finding_id": fid, "decision": decision,
                          "reason": "测试裁定", "root_cause": fid})
        path = Path(score_path).with_name("adjudication.json")
        path.write_text(json.dumps({"adjudications": items}, ensure_ascii=False),
                        encoding="utf-8")
        self.be.adjudicate_findings(score_path, path)
        return Path(score_path).with_name("adjudication.json")

    def test_overall_fp_rate_requires_complete_adjudication_on_valid_population(self):
        matrix_path = self._single_fixture_matrix()
        path_a = self.base_score("f1", "A", 1, [], unmatched=["F-A1", "F-A2"])
        path_b = self.base_score("f1", "B", 1, ["A1"], unmatched=["F-B1"])
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        self.assertIsNone(fp["overall_rate"])
        self.assertFalse(fp["overall_measured"])
        self.assertIsNone(fp["false_positives"])
        self.assertEqual(fp["submitted_findings"], 4)
        self.assertEqual(fp["adjudicated_findings"], 0)
        self.assertIn("overall_rate", [item["field"] for item in fp["not_measured"]])

        self._adjudicate(path_a, {"F-A1": "false_positive",
                                  "F-A2": "insufficient_evidence"})
        self._adjudicate(path_b, {"F-B1": "valid"})
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        # A1 计入提交分母但不经人工裁定；3 条 unmatched 才是已裁定子集。
        self.assertEqual(fp["false_positives"], 1)
        self.assertEqual(fp["adjudicated_false_positives"], 1)
        self.assertEqual(fp["mechanical_near_miss_hits"], 0)
        self.assertEqual(fp["submitted_findings"], 4)
        self.assertEqual(fp["adjudicated_findings"], 3)
        self.assertEqual(fp["overall_rate"], 0.25)
        self.assertTrue(fp["overall_measured"])
        self.assertEqual(fp["insufficient_evidence"], 1)

    def test_malformed_adjudication_makes_fp_unmeasured_not_zero(self):
        matrix_path = self._single_fixture_matrix()
        path_a = self.base_score("f1", "A", 1, [], unmatched=["F-A1"])
        self.base_score("f1", "B", 1, ["A1"])
        Path(path_a).with_name("adjudication.json").write_text("{not-json",
                                                               encoding="utf-8")
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        self.assertEqual(summary["primary_metric"]["denominator"], 1)
        self.assertIsNone(summary["false_positive"]["overall_rate"])
        self.assertIsNone(summary["false_positive"]["false_positives"])
        self.assertTrue(any("裁定" in item["reason"]
                            for item in summary["false_positive"]["not_measured"]
                            if item["field"] == "overall_rate"))

    def test_invalid_pair_is_excluded_from_fp_population_and_delta(self):
        matrix_path = self._single_fixture_matrix()
        path_a = self.base_score("f1", "A", 1, [], unmatched=["F-A1"], protocol_sha="p2")
        path_b = self.base_score("f1", "B", 1, ["A1"], unmatched=["F-B1"])
        self._adjudicate(path_a, {"F-A1": "false_positive"})
        self._adjudicate(path_b, {"F-B1": "false_positive"})
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        self.assertEqual(summary["primary_metric"]["denominator"], 0)
        self.assertIsNone(fp["overall_rate"])
        self.assertEqual(fp["submitted_findings"], 0)
        self.assertIsNone(fp["mean_delta"])
        self.assertIsNone(summary["threshold_check"][2]["observed"])

    def test_executor_file_leak_invalidates_pair_but_score_ids_do_not(self):
        matrix_path = self._single_fixture_matrix()
        path_a = self.base_score("f1", "A", 1, ["A1"])
        path_b = self.base_score("f1", "B", 1, ["A1"])
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        self.assertEqual(summary["primary_metric"]["denominator"], 1)
        pair = summary["per_fixture"][0]["pairs"][0]
        self.assertTrue(pair["valid"], pair["invalid_reasons"])

        run_dir = Path(path_a).parent
        (run_dir / "findings.json").write_text(json.dumps({"note": "A2"}),
                                               encoding="utf-8")
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        pair = summary["per_fixture"][0]["pairs"][0]
        self.assertFalse(pair["valid"])
        self.assertTrue(any("隔离" in reason and "findings.json" in reason
                            for reason in pair["invalid_reasons"]))
        self.assertEqual(summary["primary_metric"]["denominator"], 0)
        self.assertEqual(summary["false_positive"]["submitted_findings"], 0)

    def test_cli_pair_reports_missing_registration_as_invalid_json(self):
        matrix = json.loads(json.dumps(self.matrix))
        matrix["runs"] = [r for r in matrix["runs"]
                          if not (r["fixture"] == "f1" and r["arm"] == "A"
                                  and r["repeat"] == 2)]
        matrix_path = self.write_matrix(matrix)
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "blind_eval.py"), "pair",
             "--matrix", str(matrix_path), "--fixture", "f1",
             "--results", str(self.results), "--fixtures-dir", str(self._fixtures_dir())],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        pair = json.loads(proc.stdout)
        self.assertEqual(pair["planned_pairs"], 2)
        self.assertTrue(any("缺" in item["reason"] and "A/2" in item["reason"]
                            for item in pair["invalid_pairs"]))

    def test_summary_records_missing_registration_as_invalid_fixture(self):
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["f1"]
        matrix["runs"] = [r for r in matrix["runs"] if r["fixture"] == "f1"
                          and not (r["arm"] == "A" and r["repeat"] == 2)]
        matrix_path = self.write_matrix(matrix)
        for arm in ("A", "B"):
            for repeat in (1, 2):
                if arm == "A" and repeat == 2:
                    continue
                self.base_score("f1", arm, repeat, [])
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        self.assertEqual(summary["primary_metric"]["denominator"], 0)
        self.assertTrue(any("网格" in item["reasons"][0] or "缺登记" in item["reasons"][0]
                            for item in summary["invalid_pairs"]))

    def test_insufficient_evidence_is_null_when_adjudication_missing(self):
        """没有裁定文件时，证据不足数必须是 null（未测量），不能是 0。"""
        matrix_path = self._single_fixture_matrix()
        self.base_score("f1", "A", 1, [])
        self.base_score("f1", "B", 1, ["A1"])
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        self.assertIsNone(fp["insufficient_evidence"])
        self.assertFalse(fp["insufficient_measured"])
        self.assertGreater(fp["insufficient_unmeasured_runs"], 0)
        self.assertIn("insufficient_evidence",
                      [item["field"] for item in fp["not_measured"]])

    def test_score_without_near_miss_field_marks_not_measured(self):
        """某个 score.json 缺 near_miss_hits 字段时，整体不给数，而不是按已测部分求和。"""
        matrix_path = self._single_fixture_matrix()
        a = score_payload("f1-A-1", "sha-f1", self.protocol_sha, [], self.severity,
                          executor="exec-A")
        a.pop("near_miss_hits")
        self.write_score("f1", "A", 1, a)
        self.base_score("f1", "B", 1, ["A1"], near_misses=["NM-1"], executor="exec-B")
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        self.assertIsNone(fp["known_near_miss_hits"])
        self.assertIsNone(fp["known_near_miss_rate"])
        self.assertFalse(fp["known_near_miss_measured"])
        self.assertEqual(fp["known_near_miss_denominator"], 2)
        self.assertIn("known_near_miss_hits",
                      [item["field"] for item in fp["not_measured"]])
        self.assertIn("known_near_miss_rate",
                      [item["field"] for item in fp["not_measured"]],
                      "比率由命中数派生，分子未测量时比率也必须列入未测量清单")

    def test_score_with_null_near_miss_field_is_unmeasured_not_zero(self):
        """score.json 里 near_miss_hits 为显式 null 时按未测量处理，不得当 0。

        「统计过且零命中」（空数组）与「这轮没统计」（null/缺字段）是两个事实：
        把 null 读成 0，会让汇总把"没测"报成"已知反例零误报"。
        """
        matrix_path = self._single_fixture_matrix()
        a = score_payload("f1-A-1", "sha-f1", self.protocol_sha, [], self.severity,
                          executor="exec-A")
        a["near_miss_hits"] = None
        self.write_score("f1", "A", 1, a)
        self.base_score("f1", "B", 1, ["A1"], near_misses=["NM-1"], executor="exec-B")
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=self._fixtures_dir())
        fp = summary["false_positive"]
        self.assertIsNone(fp["known_near_miss_hits"])
        self.assertFalse(fp["known_near_miss_measured"])
        # A 臂 null 计 1 个未测量 run；B 臂是已测量的空命中，不计入
        self.assertEqual(fp["known_near_miss_unmeasured_runs"], 1)

    def test_cli_matrix_reports_invalid_pairs_and_warnings(self):
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "01-boundary-form", "arm": "A", "repeat": 1, "run_id": "01-A-1"},
            {"fixture": "01-boundary-form", "arm": "B", "repeat": 1, "run_id": "01-B-1"},
        ]
        matrix_path = self.write_matrix(matrix)
        fixture_sha = self.be.sha256_path(FIXTURES / "01-boundary-form.json")
        severity = {"BA-1": "major", "BA-2": "blocker", "BA-3": "normal"}
        # 两臂夹具指纹不同 → 配对无效，必须被排除并写明原因
        self.write_score("01-boundary-form", "A", 1,
                         score_payload("01-A-1", fixture_sha, "p1", [], severity,
                                       executor="exec-A"))
        self.write_score("01-boundary-form", "B", 1,
                         score_payload("01-B-1", "sha-other", "p1", ["BA-2"], severity,
                                       executor="exec-B"))
        proc, out_csv = self._run_matrix(matrix_path, self.results)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["primary_metric"]["denominator"], 0)
        self.assertIsNone(summary["primary_metric"]["value"])
        self.assertFalse(summary["comparable"])
        self.assertTrue(summary["invalid_pairs"])
        self.assertTrue(any("无效配对" in w for w in summary["warnings"]))
        self.assertTrue(any("无有效配对" in w for w in summary["warnings"]))
        # 可复算 CSV 必须是 UTF-8 BOM
        raw = out_csv.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        self.assertIn("01-boundary-form", text)
        self.assertIn("mean_delta_bm", text)

    def test_cli_pair_runs_against_real_fixtures(self):
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "01-boundary-form", "arm": "A", "repeat": 1, "run_id": "01-A-1"},
            {"fixture": "01-boundary-form", "arm": "B", "repeat": 1, "run_id": "01-B-1"},
        ]
        matrix_path = self.write_matrix(matrix)
        fixture_sha = self.be.sha256_path(FIXTURES / "01-boundary-form.json")
        severity = {"BA-1": "major", "BA-2": "blocker", "BA-3": "normal"}
        self.write_score("01-boundary-form", "A", 1,
                         score_payload("01-A-1", fixture_sha, "p1", ["BA-1"], severity,
                                       executor="exec-A"))
        self.write_score("01-boundary-form", "B", 1,
                         score_payload("01-B-1", fixture_sha, "p1",
                                       ["BA-1", "BA-2"], severity,
                                       executor="exec-B"))
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "blind_eval.py"), "pair",
             "--matrix", str(matrix_path), "--fixture", "01-boundary-form",
             "--results", str(self.results), "--fixtures-dir", str(FIXTURES)],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        pair = json.loads(proc.stdout)
        self.assertEqual(pair["valid_pairs"], 1)
        self.assertEqual(pair["mean_delta_bm"], 1.0)
        self.assertEqual([d["id"] for d in pair["detail"]["newly_detected"]], ["BA-2"])

    def test_summary_denominator_excludes_insufficient_fixture(self):
        """部分配对无效的夹具标为证据不足，不计入汇总分母。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form", "02-role-state-flow"]
        matrix["runs"] = []
        for fixture in matrix["fixtures"]:
            for arm in ("A", "B"):
                for repeat in (1, 2):
                    matrix["runs"].append({
                        "fixture": fixture, "arm": arm, "repeat": repeat,
                        "run_id": f"{fixture.split('-')[0]}-{arm}-{repeat}"})
        matrix_path = self.write_matrix(matrix)
        sha01 = self.be.sha256_path(FIXTURES / "01-boundary-form.json")
        sha02 = self.be.sha256_path(FIXTURES / "02-role-state-flow.json")
        sev01 = {"BA-1": "major", "BA-2": "blocker", "BA-3": "normal"}
        sev02 = {"RS-1": "blocker", "RS-2": "major"}
        for repeat in (1, 2):
            self.write_score("01-boundary-form", "A", repeat,
                             score_payload(f"01-A-{repeat}", sha01, "p1", [], sev01,
                                           executor="exec-A"))
            self.write_score("01-boundary-form", "B", repeat,
                             score_payload(f"01-B-{repeat}", sha01, "p1", ["BA-2"], sev01,
                                           executor="exec-B"))
            self.write_score("02-role-state-flow", "A", repeat,
                             score_payload(f"02-A-{repeat}", sha02, "p1", [], sev02,
                                           executor="exec-A"))
            # 第二个重复的 B 臂协议哈希不同 → 该配对无效 → 夹具证据不足
            self.write_score("02-role-state-flow", "B", repeat,
                             score_payload(f"02-B-{repeat}", sha02,
                                           "p1" if repeat == 1 else "p2", ["RS-1"], sev02,
                                           executor="exec-B"))
        summary = self.be.summarize_matrix(matrix_path, self.results,
                                           fixtures_dir=FIXTURES)
        self.assertEqual(summary["primary_metric"]["denominator"], 1)
        self.assertEqual(summary["primary_metric"]["value"], 1.0)
        self.assertTrue(any(item["fixture"] == "02-role-state-flow"
                            for item in summary["invalid_pairs"]))
        self.assertFalse(summary["comparable"])
        self.assertTrue(any("证据不足" in (f.get("insufficient_reason") or "")
                            for f in summary["per_fixture"]))

    def _real_fixture_runs(self, matrix):
        """按矩阵登记写出一套完整有效的运行（两臂不同执行方）。"""
        sha = {"01-boundary-form": self.be.sha256_path(FIXTURES / "01-boundary-form.json"),
               "02-role-state-flow": self.be.sha256_path(FIXTURES / "02-role-state-flow.json")}
        severity = {
            "01-boundary-form": {"BA-1": "major", "BA-2": "blocker", "BA-3": "normal"},
            "02-role-state-flow": {"RS-1": "blocker", "RS-2": "major"},
        }
        for run in matrix["runs"]:
            hits = (["BA-2"] if run["arm"] == "B" else []) if \
                run["fixture"] == "01-boundary-form" else \
                (["RS-1"] if run["arm"] == "B" else [])
            self.write_score(run["fixture"], run["arm"], run["repeat"],
                             score_payload(run["run_id"], sha[run["fixture"]], "p1",
                                           hits, severity[run["fixture"]],
                                           executor=f"exec-{run['arm']}"))

    def test_threshold_check_reports_each_frozen_criterion(self):
        """冻结阈值逐项对照：只给事实，不替人下效果结论。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "01-boundary-form", "arm": "A", "repeat": 1, "run_id": "01-A-1"},
            {"fixture": "01-boundary-form", "arm": "B", "repeat": 1, "run_id": "01-B-1"},
        ]
        matrix["thresholds"] = {
            "primary": "主指标大于 0",
            "no_new_blocker_miss": "B 无新增已知 blocker 漏检",
            "false_positive": "误报数不增加",
        }
        matrix_path = self.write_matrix(matrix)
        sha = self.be.sha256_path(FIXTURES / "01-boundary-form.json")
        severity = {"BA-1": "major", "BA-2": "blocker", "BA-3": "normal"}
        self.write_score("01-boundary-form", "A", 1,
                         score_payload("01-A-1", sha, "p1", [], severity,
                                       executor="exec-A"))
        self.write_score("01-boundary-form", "B", 1,
                         score_payload("01-B-1", sha, "p1", ["BA-2"], severity,
                                       executor="exec-B"))
        summary = self.be.summarize_matrix(matrix_path, self.results, fixtures_dir=FIXTURES)
        names = {item["name"]: item for item in summary["threshold_check"]}
        self.assertEqual(set(names), {"primary", "no_new_blocker_miss", "false_positive"})
        self.assertTrue(names["primary"]["met"])
        self.assertTrue(names["no_new_blocker_miss"]["met"])
        self.assertTrue(names["false_positive"]["met"])
        # 每项都要带冻结阈值原文与观测值，不许只给 met
        for item in summary["threshold_check"]:
            self.assertTrue(item["requirement"])
            self.assertTrue(item["observed_text"])

    def test_newly_missed_blocker_is_reported(self):
        """A 命中、B 未命中的 blocker 属「新增 blocker 漏检」，须被点名。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "01-boundary-form", "arm": "A", "repeat": 1, "run_id": "01-A-1"},
            {"fixture": "01-boundary-form", "arm": "B", "repeat": 1, "run_id": "01-B-1"},
        ]
        matrix["thresholds"] = {"no_new_blocker_miss": "B 无新增已知 blocker 漏检"}
        matrix_path = self.write_matrix(matrix)
        sha = self.be.sha256_path(FIXTURES / "01-boundary-form.json")
        severity = {"BA-1": "major", "BA-2": "blocker", "BA-3": "normal"}
        self.write_score("01-boundary-form", "A", 1,
                         score_payload("01-A-1", sha, "p1", ["BA-2"], severity,
                                       executor="exec-A"))
        self.write_score("01-boundary-form", "B", 1,
                         score_payload("01-B-1", sha, "p1", [], severity,
                                       executor="exec-B"))
        summary = self.be.summarize_matrix(matrix_path, self.results, fixtures_dir=FIXTURES)
        self.assertEqual([item["id"] for item in summary["newly_missed_blocker"]], ["BA-2"])
        check = {item["name"]: item for item in summary["threshold_check"]}
        self.assertFalse(check["no_new_blocker_miss"]["met"])

    def test_sanitized_archive_has_no_answer_ids(self):
        """常规去敏归档不得含答案 ID；完整件留在受限区。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "01-boundary-form", "arm": "A", "repeat": 1, "run_id": "01-A-1"},
            {"fixture": "01-boundary-form", "arm": "B", "repeat": 1, "run_id": "01-B-1"},
        ]
        matrix_path = self.write_matrix(matrix)
        self._real_fixture_runs(matrix)
        out_dir = self.folder / "archive-sanitized"
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "blind_eval.py"), "archive",
             "--matrix", str(matrix_path), "--results", str(self.results),
             "--fixtures-dir", str(FIXTURES), "--out", str(out_dir), "--sanitized"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        index = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
        self.assertTrue(index["sanitized"])
        self.assertFalse(index["contains_answer_ids"])
        # 全部归档文件都不得出现答案 ID
        for path in out_dir.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8-sig", errors="ignore")
                for answer_id in ("BA-1", "BA-2", "BA-3"):
                    self.assertNotIn(answer_id, text, f"{path.name} 泄漏答案 ID {answer_id}")
        # 可复算 CSV 带 BOM
        raw = (out_dir / "summary.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))

    def test_full_archive_keeps_scores_and_records_isolation(self):
        """受限区完整归档保留原始计分，并记录隔离检查。"""
        matrix = json.loads(json.dumps(self.matrix))
        matrix["fixtures"] = ["01-boundary-form"]
        matrix["repeats"] = 1
        matrix["runs"] = [
            {"fixture": "01-boundary-form", "arm": "A", "repeat": 1, "run_id": "01-A-1"},
            {"fixture": "01-boundary-form", "arm": "B", "repeat": 1, "run_id": "01-B-1"},
        ]
        matrix_path = self.write_matrix(matrix)
        self._real_fixture_runs(matrix)
        out_dir = self.folder / "archive-full"
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "blind_eval.py"), "archive",
             "--matrix", str(matrix_path), "--results", str(self.results),
             "--fixtures-dir", str(FIXTURES), "--out", str(out_dir)],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        index = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
        self.assertFalse(index["sanitized"])
        self.assertTrue(index["contains_answer_ids"])
        scores = list((out_dir / "scores").glob("*.json"))
        self.assertEqual(len(scores), 2)
        isolation = json.loads(
            (out_dir / "isolation" / "isolation-checks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(isolation), 2)
        self.assertTrue(all(item["checked"] for item in isolation))
        self.assertTrue((out_dir / "summary.json").is_file())
        self.assertTrue((out_dir / "invalid-records.json").is_file())

    def test_frozen_matrix_file_is_valid(self):
        path = ROOT / "docs" / "evals-baseline" / "run-matrix.json"
        matrix = self.be._load_matrix(path)
        self.assertEqual(len(matrix["fixtures"]), 5)
        self.assertEqual(len(matrix["arms"]), 2)
        self.assertEqual(matrix["repeats"], 2)
        self.assertEqual(len(matrix["runs"]), 20)
        # 每个夹具每臂每个重复编号都恰好登记一次
        seen = set()
        for run in matrix["runs"]:
            key = (run["fixture"], run["arm"], run["repeat"])
            self.assertNotIn(key, seen, f"运行矩阵重复登记：{key}")
            seen.add(key)
        self.assertEqual(len(seen), 20)
        # 夹具必须真实存在
        for fixture in matrix["fixtures"]:
            self.assertTrue((FIXTURES / f"{fixture}.json").is_file(), fixture)


if __name__ == "__main__":
    unittest.main()
