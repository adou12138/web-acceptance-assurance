"""v2.8.2 回归：外部入参必须容忍 UTF-8 BOM。

背景（实测）：Windows 上 PowerShell `Set-Content -Encoding UTF8`、Excel/TAPD 导出、
多数编辑器"另存为 UTF-8"都会写 BOM。原来 phase_gate 的 state / --attack-coverage /
--collection、delivery_ledger_binding 的 ledger、execution_ledger 的 baseline/snapshot
都按纯 utf-8 读，带 BOM 的合法文件会被判成
`Unexpected UTF-8 BOM (decode using utf-8-sig)` —— 文件没错，读取口径错。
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
BOM = "\ufeff"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BomToleranceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def with_bom(self, path, payload):
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        path.write_text(BOM + text, encoding="utf-8")
        return path

    def cli(self, *args):
        return subprocess.run([sys.executable] + [str(a) for a in args],
                              capture_output=True, text=True, encoding="utf-8")

    def test_state_file_with_bom_loads(self):
        pg = load("phase_gate")
        state_path = self.folder / "phase-state.json"
        pg.init_state(state_path, "TASK-UTF8", "SESS-1",
                      pg.ROUTING["plan"]["model_class"], pg.ROUTING["plan"]["model_hint"])
        self.with_bom(state_path, state_path.read_text(encoding="utf-8"))
        result = self.cli(SCRIPTS / "phase_gate.py", "status", state_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("BOM", result.stdout + result.stderr)

    def test_attack_coverage_with_bom_accepted(self):
        pg = load("phase_gate")
        cov = self.with_bom(self.folder / "attack-coverage.json",
                            {"verdict_ceiling": "通过", "gaps": [], "attack_density": 0.4})
        entry = pg._attack_check(pg._load_json_or_none(cov))
        self.assertEqual(entry["state"], "provided")

    def test_collection_with_bom_reads(self):
        pg = load("phase_gate")
        record = {"id": "OBS-1", "collection_state": "collected",
                  "action_sequence": [{"step": 1, "action": "click", "target": "submit"}],
                  "evidence_paths": ["evidence/step1.png"], "observed": {"page": "saved"}}
        path = self.with_bom(self.folder / "collection.jsonl", record)
        records, error = pg._load_collection(path) if hasattr(pg, "_load_collection") else (None, None)
        if records is None:  # 函数改名时退回行为级断言：至少不能被 BOM 卡住
            result = self.cli(SCRIPTS / "phase_gate.py", "scan-collection", "--collection", path)
            self.assertNotIn("BOM", result.stdout + result.stderr)
        else:
            self.assertIsNone(error)
            self.assertEqual(records[0]["id"], "OBS-1")

    def test_delivery_ledger_binding_reads_bom_ledger(self):
        csv_path = self.folder / "exec.csv"
        csv_path.write_text("用例编号,执行结果\nTC-1,通过\n", encoding="utf-8-sig")
        ledger = self.folder / "events.jsonl"
        self.with_bom(ledger, json.dumps({"kind": "FINISH", "case_id": "TC-1"}) + "\n")
        result = self.cli(SCRIPTS / "delivery_ledger_binding.py",
                          "--delivery", csv_path, "--ledger", ledger)
        self.assertNotIn("BOM", result.stdout + result.stderr)
        self.assertNotIn("UnicodeDecodeError", result.stderr)

    def test_no_plain_utf8_json_reads_left(self):
        """静态守卫：scripts/ 里不允许再出现纯 utf-8 的 read_text（BOM 一律吃不住）。"""
        offenders = []
        for path in SCRIPTS.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'read_text(encoding="utf-8")' in text:
                offenders.append(path.name)
        self.assertEqual(offenders, [], f"仍有纯 utf-8 读取：{offenders}")


if __name__ == "__main__":
    unittest.main()
