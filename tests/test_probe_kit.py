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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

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
