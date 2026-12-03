"""可执行探针包（v4.1 D3）的机械行为。

守住四件事：
  1. 探针数量足够（>=25）且每个都有类别、读写分级、关联模板；
  2. `gen` 输出的就是台账 `actual_inputs` 的实际值，不是空壳；
  3. 写探针只生成、不执行；只读探针与写探针分级清楚；
  4. 四类载荷库与页面内批打片段真实存在、内容可达。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import probe_kit  # noqa: E402
from probes import mutations, registry  # noqa: E402


class RegistryContract(unittest.TestCase):
    def test_registry_self_check(self):
        self.assertEqual(registry.validate(), [])

    def test_at_least_25_probes_with_required_metadata(self):
        probes = registry.iter_probes()
        self.assertGreaterEqual(len(probes), 25)
        ids = [item["id"] for item in probes]
        self.assertEqual(len(ids), len(set(ids)), "探针 id 不得重复")
        for item in probes:
            with self.subTest(probe=item["id"]):
                self.assertRegex(item["id"], r"^P-\d{2}$")
                self.assertIn(item["category"], registry.VALID_CATEGORIES)
                self.assertIn(item["mode"], registry.VALID_MODES)
                self.assertIn(item["template"], registry.VALID_TEMPLATES)
                self.assertTrue(item["description"])
                self.assertTrue(item["steps"], "每个探针必须给执行步骤")

    def test_write_probes_are_marked_and_no_probe_auto_executes(self):
        write = [item for item in registry.iter_probes() if item["mode"] == "write"]
        readonly = [item for item in registry.iter_probes() if item["mode"] == "readonly"]
        self.assertTrue(write)
        self.assertTrue(readonly)
        # 写探针必须说明「确认写授权」；避免把写操作混进可直接批打的只读组。
        for item in write:
            with self.subTest(probe=item["id"]):
                self.assertIn("确认写授权", " ".join(item["steps"]))

    def test_template_mapping_is_explicit(self):
        for item in registry.iter_probes():
            with self.subTest(probe=item["id"]):
                self.assertTrue(item["template"] == "无模板" or
                                item["template"] in registry.VALID_TEMPLATES)

    def test_d4_template_expansion_is_accepted(self):
        """probe-playbook 已扩到 P26-P41：探针登记表必须能引用新模板。"""
        for index in range(26, 42):
            self.assertIn(f"P{index}", registry.VALID_TEMPLATES)


class PayloadLibraries(unittest.TestCase):
    def test_four_libraries_present(self):
        names = {path.stem for path in registry.PAYLOAD_DIR.glob("*.json")}
        self.assertEqual(names, {"numeric", "strings", "datetime", "files"})

    def test_numeric_has_boundaries(self):
        values = []
        for item in registry.PAYLOADS["numeric"]["sets"]:
            values.extend(item.get("values") or [])
        self.assertIn(0, values)
        self.assertIn(21, values)
        self.assertTrue(any(v == "1e3" for v in values))
        self.assertTrue(any(isinstance(v, str) and v.startswith("001") for v in values))

    def test_strings_cover_required_classes(self):
        ids = {item["id"] for item in registry.PAYLOADS["strings"]["sets"]}
        for required in ("string.empty", "string.whitespace", "string.trim",
                         "string.fullwidth", "string.emoji", "string.zero_width",
                         "string.combining", "string.rtl", "string.crlf",
                         "string.quote_html"):
            self.assertIn(required, ids)

    def test_datetime_and_files_are_constructed(self):
        dt_ids = {item["id"] for item in registry.PAYLOADS["datetime"]["sets"]}
        self.assertIn("datetime.invalid_day", dt_ids)
        self.assertIn("datetime.cross_midnight", dt_ids)
        self.assertIn("datetime.timezone", dt_ids)
        self.assertIn("datetime.leap_year", dt_ids)
        file_items = {item["id"]: item for item in registry.PAYLOADS["files"]["sets"]}
        self.assertEqual(file_items["file.zero_byte"]["size_bytes"], 0)
        self.assertTrue(file_items["file.double_extension"]["filename"].endswith(".exe"))
        self.assertEqual(file_items["file.bom_only"]["content_hex"], "efbbbf")
        self.assertGreater(file_items["file.oversize"]["size_bytes"], 10 * 1024 * 1024)


class ActualInputs(unittest.TestCase):
    def _gen(self, *args):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "probe_kit.py"),
                               "gen", *args], capture_output=True, text=True,
                              encoding="utf-8", cwd=str(ROOT))
        return proc

    def test_gen_returns_real_boundary_value(self):
        proc = self._gen("--probe", "P-21", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        lengths = sorted(len(item["value"]) for item in data["inputs"]
                         if isinstance(item.get("value"), str))
        self.assertEqual(lengths, [20, 21])
        self.assertEqual(data["mode"], "write")

    def test_gen_field_override(self):
        proc = self._gen("--probe", "P-24", "--field", "note", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["field"], "note")
        self.assertEqual(len(data["inputs"][0]["value"]), 51)

    def test_gen_unknown_probe_exits_2(self):
        proc = self._gen("--probe", "P-99")
        self.assertEqual(proc.returncode, 2)

    def test_gen_execute_args_match_snippet_contract(self):
        """片段读 args 对象；gen 必须给出可直接注入的参数，而不是让人注入 inputs 数组。"""
        proc = self._gen("--probe", "P-31", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        # concurrent_double.js 读 args.url 与 args.body：嵌套字段必须展开成对象。
        self.assertEqual(data["execute_args"],
                         {"url": "/api/names", "body": {"name": "并发同名"}})
        self.assertIn("execute_args", data["inject_hint"])
        self.assertNotIn("inputs_json", data["inject_hint"])
        # P-32 的平铺字段同样落在顶层键上。
        proc = self._gen("--probe", "P-32", "--json")
        data = json.loads(proc.stdout)
        self.assertEqual(data["execute_args"], {"times": 5, "countUrl": "/api/names"})

    def test_gen_execute_args_lists_unconvertible_file_payloads(self):
        """file 型载荷无法变成注入参数，必须显式列出，不得静默丢弃。"""
        proc = self._gen("--probe", "P-33", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["execute_args"], {})
        self.assertIn("file", data["execute_args_skipped_fields"])

    def test_gen_execute_args_groups_preserve_every_sample(self):
        """同字段多样本（P-21 的 21/20 字符对照）不得在合并对象里互相覆盖。"""
        proc = self._gen("--probe", "P-21", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        groups = data["execute_args_groups"]
        self.assertEqual(len(groups), 2)
        lengths = sorted(len(g["args"]["name"]) for g in groups)
        self.assertEqual(lengths, [20, 21], "每个样本各成一组参数，不丢失")
        # merged 对象只保留最后一条，必须显式披露被覆盖的同名字段。
        self.assertEqual(data["execute_args_collapsed_fields"], ["name"])
        self.assertEqual(len(data["execute_args"]["name"]), 20)

    def test_gen_single_group_probe_keeps_flat_shape(self):
        """字段互不重复的探针（P-32）不引入 groups 包装，保持旧契约。"""
        proc = self._gen("--probe", "P-32", "--json")
        data = json.loads(proc.stdout)
        self.assertNotIn("execute_args_groups", data)
        self.assertNotIn("execute_args_collapsed_fields", data)


class FieldOverrideOnFixedInputs(unittest.TestCase):
    def test_override_renames_declared_field_of_fixed_inputs(self):
        """P-21 未声明 field，全部条目共用 name：--field title 应整体改写。"""
        inputs = registry.probe_inputs(registry.by_id("P-21"), field_override="title")
        self.assertEqual([i["field"] for i in inputs], ["title", "title"])
        self.assertEqual(sorted(len(i["value"]) for i in inputs), [20, 21])

    def test_override_only_touches_declared_field_on_multi_field_probe(self):
        """P-25 声明 field 为空、条目字段不同（name+note）：不声明 base 字段时不改写。"""
        inputs = registry.probe_inputs(registry.by_id("P-25"), field_override="username")
        self.assertEqual({i["field"] for i in inputs}, {"name", "note"},
                         "多字段且无声明字段时不得盲目改名")

    def test_override_renames_field_matching_declaration(self):
        """有声明 field 的固定 inputs 探针：同名条目改写，异名条目保留。"""
        probe = dict(registry.by_id("P-25"))
        probe["field"] = "note"
        inputs = registry.probe_inputs(probe, field_override="remark")
        self.assertEqual([i["field"] for i in inputs], ["name", "remark"])


class SemanticSelfcheck(unittest.TestCase):
    def test_all_registered_probes_pass_selfcheck(self):
        """登记表全量探针 gen 自检通过：样本不丢、文件描述完整、意图已构造。"""
        for probe in registry.iter_probes():
            with self.subTest(probe=probe["id"]):
                inputs = registry.probe_inputs(probe)
                _, groups, skipped = probe_kit._execute_args(inputs)
                result = probe_kit.semantic_selfcheck(probe, inputs, groups, skipped)
                self.assertTrue(result["ok"], result["issues"])

    def test_intent_mode_disclosed(self):
        """有载荷材料的写探针标 material_verified；步骤承载的探针标 steps_carried。"""
        inputs = registry.probe_inputs(registry.by_id("P-21"))
        _, groups, skipped = probe_kit._execute_args(inputs)
        result = probe_kit.semantic_selfcheck(registry.by_id("P-21"), inputs, groups, skipped)
        self.assertEqual(result["intent_mode"], "material_verified")
        p01 = registry.by_id("P-01")
        inputs = registry.probe_inputs(p01)
        _, groups, skipped = probe_kit._execute_args(inputs)
        result = probe_kit.semantic_selfcheck(p01, inputs, groups, skipped)
        self.assertEqual(result["intent_mode"], "steps_carried")

    def test_executability_flags_sample_loss_and_bad_numbers(self):
        probe = registry.by_id("P-28")
        # 模拟样本丢失：两组输入只生成一组参数。
        issues = probe_kit._selfcheck_executability(
            probe, [{"field": "task", "value": "POST /api/tasks"},
                    {"field": "task", "value": "again"}],
            [{"index": 1, "field": "task", "args": {"task": "again"}}], [])
        self.assertTrue(any(i["check"] == "sample_count_preserved" for i in issues))
        # 非数值/非有限值无法交给片段执行：必须点名。
        for bad in ("10", float("inf"), float("nan"), True):
            issues = probe_kit._selfcheck_executability(
                probe, [{"field": "poll_seconds", "value": bad}],
                [{"index": 0, "field": "poll_seconds", "args": {"poll_seconds": bad}}], [])
            self.assertTrue(any(i["check"] == "finite_number" for i in issues),
                            f"{bad!r} 应被判为非有限数值")

    def test_zero_or_negative_numbers_not_flagged_as_generation_defect(self):
        """0 与负数是合法边界攻击材料：可执行性只查能否交给片段执行，不查值是否合法。"""
        probe = registry.by_id("P-28")
        for value in (0, -1, -100):
            with self.subTest(value=value):
                issues = probe_kit._selfcheck_executability(
                    probe, [{"field": "times", "value": value}],
                    [{"index": 0, "field": "times", "args": {"times": value}}], [])
                self.assertFalse(any(i["check"] == "finite_number" for i in issues),
                                 f"{value} 是业务非法/负向输入，不得被自检过滤")

    def test_intent_over_limit_with_numeric_only_materials_does_not_crash(self):
        """声明上界但材料全是数值（无字符串）：报未构造，不得让自检自身崩溃。"""
        probe = {"mode": "write", "description": "备注长度上界 100 字符",
                 "category": "boundary", "inputs": []}
        issues, mode = probe_kit._selfcheck_intent(probe, [{"field": "n", "value": 5}])
        self.assertEqual(mode, "material_verified")
        self.assertTrue(any(i["check"] == "over_limit_materialized" for i in issues))

    def test_intent_over_limit_empty_materials_does_not_crash(self):
        probe = {"mode": "write", "description": "上界 10 字符",
                 "category": "boundary", "inputs": []}
        issues, _ = probe_kit._selfcheck_intent(probe, [])
        self.assertEqual(issues, [], "无材料时由 material_present 检查兜底，意图检查不崩")

    def test_selfcheck_internal_error_returns_exit_3_not_crash(self):
        """自检内部异常也必须留痕退回（exit 3），不得让 gen 崩溃丢产物。"""
        bad = dict(registry.by_id("P-24"))
        buf = StringIO()
        with mock.patch.object(registry, "PROBES", [bad]), \
                mock.patch.object(probe_kit, "semantic_selfcheck",
                                  side_effect=RuntimeError("boom")):
            with redirect_stdout(buf):
                code = probe_kit.main(["gen", "--probe", "P-24", "--json"])
        self.assertEqual(code, 3)
        data = json.loads(buf.getvalue())
        self.assertFalse(data["selfcheck"]["ok"])
        self.assertEqual(data["selfcheck"]["issues"][0]["kind"], "selfcheck_error")

    def test_intent_flags_unrealized_attack(self):
        """声明上界攻击但只生成普通值：意图未实现必须被点名。"""
        probe = dict(registry.by_id("P-24"))
        probe["inputs"] = [{"field": "note", "value": "普通备注"}]
        issues, mode = probe_kit._selfcheck_intent(probe, probe["inputs"])
        self.assertEqual(mode, "material_verified")
        self.assertTrue(any(i["check"] == "over_limit_materialized" for i in issues))

    def test_intent_flags_missing_actor_and_transition(self):
        perm = dict(registry.by_id("P-36"))
        perm["inputs"] = [{"field": "flow_id", "value": "F-1"}]
        issues, _ = probe_kit._selfcheck_intent(perm, perm["inputs"])
        self.assertTrue(any(i["check"] == "actor_materialized" for i in issues))
        trans = dict(registry.by_id("P-27"))
        trans["inputs"] = [{"field": "flow_id", "value": "F-2"}]
        issues, _ = probe_kit._selfcheck_intent(trans, trans["inputs"])
        self.assertTrue(any(i["check"] == "transition_materialized" for i in issues))

    def test_gen_selfcheck_failure_exits_3_with_payload_disclosed(self):
        """自检失败：产物照样输出留痕、stderr 披露、exit 3 退回，不静默。"""
        bad = dict(registry.by_id("P-24"))
        bad["inputs"] = [{"field": "note", "value": "普通备注"}]
        buf = StringIO()
        with mock.patch.object(registry, "PROBES", [bad]):
            with redirect_stdout(buf):
                code = probe_kit.main(["gen", "--probe", "P-24", "--json"])
        self.assertEqual(code, 3)
        data = json.loads(buf.getvalue())
        self.assertFalse(data["selfcheck"]["ok"])
        self.assertTrue(data["selfcheck"]["issues"], "问题清单必须随产物留痕")


class CliListing(unittest.TestCase):
    def test_list_text(self):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "probe_kit.py"),
                               "list"], capture_output=True, text=True,
                              encoding="utf-8", cwd=str(ROOT))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("P-01", proc.stdout)
        self.assertIn("P-40", proc.stdout)
        self.assertIn("只读", proc.stdout)

    def test_list_json(self):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "probe_kit.py"),
                               "list", "--json"], capture_output=True, text=True,
                              encoding="utf-8", cwd=str(ROOT))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertGreaterEqual(data["count"], 25)
        for item in data["probes"]:
            self.assertIn("category", item)
            self.assertIn("mode", item)
            self.assertIn("template", item)


class Snippets(unittest.TestCase):
    def test_all_snippets_exist_and_are_batch_oriented(self):
        names = {path.name for path in registry.SNIPPET_DIR.glob("*.js")}
        self.assertEqual(names, {"request_recorder.js", "boundary_batch.js",
                                 "control_traversal.js", "concurrent_double.js",
                                 "form_click_burst.js"})
        for name in names:
            text = registry.snippet_text(name)
            with self.subTest(snippet=name):
                self.assertTrue(text.strip())
                self.assertIn("async", text)
                self.assertIn("return", text)

    def test_boundary_batch_loops_values(self):
        text = registry.snippet_text("boundary_batch.js")
        self.assertIn("for (const value of values)", text)
        self.assertIn("results.push", text)

    def test_request_recorder_records_method_url_body(self):
        text = registry.snippet_text("request_recorder.js")
        for token in ("method", "url", "body", "status"):
            self.assertIn(token, text)


class MutationGenerator(unittest.TestCase):
    SAMPLE = {"url": "/api/names/N-1", "method": "PATCH",
              "body": {"name": "原名", "status": "draft", "amount_cents": 100}}

    def test_all_six_mutation_kinds_generated(self):
        result = mutations.mutate(self.SAMPLE)
        kinds = {item["mutation"] for item in result}
        self.assertEqual(kinds, {"swap_resource_id", "drop_required", "add_extra",
                                 "change_status", "type_pollution", "oversize"})

    def test_never_marks_generated_payloads_as_executed(self):
        result = mutations.mutate(self.SAMPLE)
        self.assertTrue(result)
        self.assertTrue(all(item["executed"] is False for item in result))

    def test_swap_resource_id_changes_id(self):
        result = mutations.mutate(self.SAMPLE)
        swapped = [item for item in result if item["mutation"] == "swap_resource_id"][0]
        self.assertIn("N-2", swapped["url"])

    def test_drop_required_removes_field(self):
        result = mutations.mutate(self.SAMPLE)
        dropped = [item for item in result if item["mutation"] == "drop_required"]
        self.assertTrue(any("name" not in item["body"] for item in dropped))

    def test_every_mutation_declares_target_dimension(self):
        """变体必须带机器可读的目标违规维度，不靠 note 措辞猜。"""
        result = mutations.mutate(self.SAMPLE)
        for item in result:
            with self.subTest(mutation=item["mutation"]):
                self.assertEqual(item["target"], mutations.MUTATION_TARGETS[item["mutation"]])
        self.assertEqual(set(mutations.MUTATION_TARGETS.values()),
                         {"object_level_authorization", "field_presence_validation",
                          "mass_assignment", "illegal_state_transition",
                          "type_validation", "length_limit"})

    def test_drop_required_does_not_claim_required(self):
        """删字段≠删必填：note 不得断言被删字段必填。"""
        result = mutations.mutate(self.SAMPLE)
        for item in result:
            if item["mutation"] == "drop_required":
                self.assertNotIn("删必填", item["note"])
                self.assertIn("由服务端判定", item["note"])

    def test_no_change_variant_flagged_not_silently_dropped(self):
        """把 status 改回它已有的值：变体照常输出但标 no_change，不混充有效变形。"""
        result = mutations.mutate(self.SAMPLE)
        noop = [item for item in result if item.get("no_change")]
        self.assertTrue(noop, "status=draft 改为 draft 应产生无变化变体")
        self.assertTrue(all(item["no_change"] is True for item in noop))
        self.assertTrue(all("相同" in item["note"] for item in noop))
        effective = [item for item in result if item.get("no_change") is False]
        self.assertTrue(effective)

    def test_cli_reports_no_change_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            path.write_text(json.dumps([self.SAMPLE]), encoding="utf-8")
            run = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "probes" / "mutations.py"),
                 "--input", str(path)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            data = json.loads(run.stdout)
            self.assertIn("no_change_count", data)
            self.assertEqual(data["no_change_count"],
                             sum(1 for m in data["mutations"] if m.get("no_change")))

    def _cli(self, payload_path):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "probes" / "mutations.py"),
             "--input", str(payload_path)],
            capture_output=True, text=True, encoding="utf-8")

    def test_cli_rejects_recorder_dump_wrapper_instead_of_silent_zero(self):
        """错误包装必须报错：把记录器 dump 原样传入曾静默生成零条。"""
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump.json"
            dump.write_text(json.dumps({"installed": True, "total": 1,
                                        "records": [self.SAMPLE]}), encoding="utf-8")
            run = self._cli(dump)
            self.assertEqual(run.returncode, 2)
            self.assertIn("records", run.stderr)

    def test_cli_still_accepts_requests_wrapper_and_arrays(self):
        for name, payload in (("wrapped.json", {"requests": [self.SAMPLE]}),
                              ("array.json", [self.SAMPLE])):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / name
                path.write_text(json.dumps(payload), encoding="utf-8")
                run = self._cli(path)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertGreater(json.loads(run.stdout)["generated"], 0)


class FaultRecipes(unittest.TestCase):
    def test_recipes_cover_four_faults(self):
        text = (registry.HERE / "fault_injection.md").read_text(encoding="utf-8")
        for token in ("5xx", "断网", "10 秒", "连点", "route.fulfill", "route.abort"):
            self.assertIn(token, text)


if __name__ == "__main__":
    unittest.main()
