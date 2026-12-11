"""缺口视图维度完备性审计（gap_audit.py）专项测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import gap_audit as ga  # noqa: E402

SCRIPT = ROOT / "scripts" / "gap_audit.py"
ALL_SOURCES = {name: True for name in ga.REQUIRED_SOURCES}


def _applicability(**override):
    base = {dim: {"state": "applicable", "reason": "有可验证规则"}
            for dim in ga.DIMENSIONS}
    base.update(override)
    return base


def _cases(applicability=None, attributes=None):
    return {"applicability": applicability if applicability is not None
            else _applicability(),
            "testcases": [{"id": "TC-1", "attributes": attributes or list(ga.DIMENSIONS)}]}


class GapAuditTests(unittest.TestCase):
    def test_all_covered_no_silent(self):
        view = ga.build(_cases(), {"sources_present": ALL_SOURCES})
        self.assertEqual(view["counts"]["silent"], 0)
        self.assertEqual(view["missing_sources"], [])

    def test_silent_cell_detected(self):
        # applicable 但既无证据、也未登记、又无理由可执行 → 沉默格
        view = ga.build(_cases(attributes=["functional"]),
                        {"sources_present": ALL_SOURCES, "unconfirmed": []})
        self.assertEqual(view["counts"]["evidenced"], 1)
        self.assertIn("security", view["silent_dimensions"])
        self.assertTrue(any("既未探测、也未登记理由" in line
                            for line in view["disclosure"]))

    def test_registered_entry_clears_silent(self):
        gap = {"sources_present": ALL_SOURCES,
               "unconfirmed": [{"gate": "coverage", "kind": "x",
                                "target": "security", "reason": "待补"}]}
        view = ga.build(_cases(attributes=["functional"]), gap)
        self.assertNotIn("security", view["silent_dimensions"])

    def test_missing_reason_is_problem(self):
        view = ga.build(_cases(_applicability(visual={"state": "not_applicable",
                                                      "reason": ""})),
                        {"sources_present": ALL_SOURCES})
        cell = [c for c in view["cells"] if c["dimension"] == "visual"][0]
        self.assertFalse(cell["reason_ok"])
        self.assertIn("visual", view["problem_dimensions"])

    def test_undeclared_dimension(self):
        applicability = _applicability()
        applicability.pop("content")
        view = ga.build(_cases(applicability), {"sources_present": ALL_SOURCES})
        cell = [c for c in view["cells"] if c["dimension"] == "content"][0]
        self.assertFalse(cell["declared"])
        self.assertIn("content", view["problem_dimensions"])

    def test_missing_sources_disclosed(self):
        view = ga.build(_cases(), {"sources_present": {"coverage": True}})
        self.assertIn("attack", view["missing_sources"])
        self.assertTrue(any("缺通道" in line for line in view["disclosure"]))

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cases = tmp / "cases.json"
            cases.write_text(json.dumps(_cases(), ensure_ascii=False), encoding="utf-8")
            gap = tmp / "gap-view.json"
            gap.write_text(json.dumps({"sources_present": ALL_SOURCES}),
                           encoding="utf-8")
            out = tmp / "gap-audit.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--cases", str(cases),
                 "--gap-view", str(gap), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))
                             ["tool_version"], ga.TOOL_VERSION)


if __name__ == "__main__":
    unittest.main()
