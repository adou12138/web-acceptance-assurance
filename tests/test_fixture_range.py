"""受控靶场的可达性契约：答案对应的正常反例与 UI 到达路径。

这些测试只证明被测入口具备所需结构/API，不证明浏览器已执行全部交互，
更不证明执行方能够检出。浏览器实测证据由 bench/fixtures/selfcheck.py 分层记录。
"""
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "bench" / "fixtures" / "app" / "server.py"
SPEC = importlib.util.spec_from_file_location("fixture_server_for_tests", SERVER)
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)


def body_json(response):
    status, content_type, body = response
    return json.loads(body)


class SelfcheckLayerContract(unittest.TestCase):
    def test_every_check_has_explicit_evidence_layer(self):
        selfcheck_path = ROOT / "bench" / "fixtures" / "selfcheck.py"
        spec = importlib.util.spec_from_file_location("fixture_selfcheck_for_tests", selfcheck_path)
        selfcheck = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(selfcheck)
        for fixture, checks in selfcheck.CHECKS.items():
            for check_id, _, _ in checks:
                layers = selfcheck.check_layers(fixture, check_id)
                self.assertTrue(layers, f"{fixture}/{check_id} 未声明证据层")
                self.assertTrue(set(layers) <= {"api", "static_precondition"})


class Fixture04Contract(unittest.TestCase):
    def test_decorative_image_has_explicit_empty_alt(self):
        app = server.FixtureApp("04")
        status, _, html = app.handle("GET", "/profile", {}, {})
        self.assertEqual(status, 200)
        self.assertIn('src="/decoration.svg"', html)
        self.assertRegex(html, r'<img[^>]*src="/decoration\.svg"[^>]*alt=""')
        self.assertNotRegex(html, r'<img[^>]*src="/decoration\.svg"(?![^>]*alt=)')


class Fixture99Contract(unittest.TestCase):
    def setUp(self):
        self.app = server.FixtureApp("99")

    def test_hard_deleted_record_is_reachable_from_deleted_list_and_restore_control(self):
        self.assertEqual(self.app.handle(
            "POST", "/api/records/batch-delete", {},
            {"ids": ["R-01"], "mode": "hard"})[0], 200)
        deleted = body_json(self.app.handle(
            "GET", "/api/records", {"scope": "deleted"}, {}))
        row = next(item for item in deleted["items"] if item["id"] == "R-01")
        self.assertTrue(row["hard_deleted"])

        status, _, html = self.app.handle("GET", "/records", {}, {})
        self.assertEqual(status, 200)
        self.assertIn('id="deleted-list"', html)
        self.assertIn("restore-one", html)
        self.assertIn("data-id", html)
        self.assertIn("/api/records?scope=deleted", html)

        self.assertEqual(self.app.handle(
            "POST", "/api/records/R-01/restore", {}, {})[0], 200)
        active = body_json(self.app.handle(
            "GET", "/api/records", {"page": "1"}, {}))
        self.assertTrue(any(item["id"] == "R-01" for item in active["items"]))


if __name__ == "__main__":
    unittest.main()
