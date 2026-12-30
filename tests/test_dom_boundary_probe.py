"""同源 iframe / Shadow DOM / 分页后控件 / DOM 对话框的边界探针测试。"""

import json
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "bench" / "fixtures"
sys.path.insert(0, str(FIXTURES))

import dom_boundary_server as server  # noqa: E402


def test_dom_boundary_files_exist():
    assert (FIXTURES / "dom_boundary_server.py").is_file()
    assert (FIXTURES / "dom_boundary_probe.py").is_file()


@pytest.fixture()
def local_server():
    httpd = server.create_server()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:%d" % httpd.server_port
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=5) as response:
        return response.status, response.read().decode("utf-8")


def _reset(base):
    request = urllib.request.Request(
        base + "/__reset", data=b"{}", method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def test_server_random_port_pages_and_reset(local_server):
    base = local_server
    assert server.is_loopback_base(base)

    status, home = _get(base, "/")
    assert status == 200
    for marker in ('id="same-origin-frame"', 'id="shadow-host"',
                   'id="page-next"', 'id="open-dialog"'):
        assert marker in home

    _, frame = _get(base, "/frame")
    assert 'id="iframe-button"' in frame

    status, state = _get(base, "/__state")
    assert status == 200 and json.loads(state)["clicks"] == []

    request = urllib.request.Request(
        base + "/api/click", data=b'{"id":"iframe-button"}', method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        assert json.loads(response.read().decode("utf-8"))["accepted"] is True
    assert "iframe-button" in json.loads(_get(base, "/__state")[1])["clicks"]

    assert _reset(base) == {"reset": True}
    assert json.loads(_get(base, "/__state")[1])["clicks"] == []

    with pytest.raises(Exception):
        _get(base, "/external")


def test_observed_requires_successful_click_and_readback():
    import dom_boundary_probe as boundary_probe

    blind_spot = "只验证该受控页面，不代表所有采集器均能穿透。"
    clicked_only = boundary_probe.interaction_result(
        "same_origin_iframe", clicked=True, readback_ok=False,
        detail="已点击但未读回", blind_spot=blind_spot)
    assert clicked_only["status"] == "not_observed"
    assert clicked_only["evidence"]["click_succeeded"] is True
    assert clicked_only["evidence"]["readback_succeeded"] is False

    proven = boundary_probe.interaction_result(
        "same_origin_iframe", clicked=True, readback_ok=True,
        detail="点击并读回成功", blind_spot=blind_spot,
        evidence={"selector": "#iframe-button"})
    assert proven["status"] == "observed"
    assert proven["evidence"]["selector"] == "#iframe-button"
    assert proven["blind_spot"] == blind_spot

    with pytest.raises(ValueError):
        boundary_probe.interaction_result(
            "cross_origin_iframe", clicked=True, readback_ok=True,
            detail="不得伪造", blind_spot=blind_spot)


def test_report_json_has_limitations_and_rejects_false_observed():
    import dom_boundary_probe as boundary_probe

    report = boundary_probe.build_report("http://127.0.0.1:43121", [])
    assert report["schema"] == "dom-boundary-probe/1"
    assert len(report["checks"]) == 6
    by_id = {row["id"]: row for row in report["checks"]}
    for check_id in boundary_probe.INTERACTION_IDS:
        assert by_id[check_id]["status"] == "not_observed"
        assert by_id[check_id]["blind_spot"]
    assert by_id["cross_origin_iframe"]["status"] == "not_probed"
    assert "跨域" in by_id["cross_origin_iframe"]["blind_spot"]
    assert by_id["native_browser_dialog"]["status"] == "not_probed"
    assert "原生" in by_id["native_browser_dialog"]["blind_spot"]
    assert report["scope"]["external_network"] == "not_used"

    parsed = boundary_probe.parse_report(
        json.dumps(report, ensure_ascii=False))
    assert parsed["summary"]["not_probed"] == 2
    assert parsed["summary"]["not_observed"] == 4

    forged = json.loads(json.dumps(report))
    forged["checks"][0]["status"] = "observed"
    forged["checks"][0]["evidence"] = {"click_succeeded": True}
    with pytest.raises(ValueError, match="readback_succeeded"):
        boundary_probe.validate_report(forged)

    forged_cross_origin = json.loads(json.dumps(report))
    cross = next(row for row in forged_cross_origin["checks"]
                 if row["id"] == "cross_origin_iframe")
    cross["status"] = "observed"
    cross["evidence"] = {"click_succeeded": True, "readback_succeeded": True}
    with pytest.raises(ValueError, match="not_probed"):
        boundary_probe.validate_report(forged_cross_origin)

    forged_scope = json.loads(json.dumps(report))
    forged_scope["scope"]["cross_origin_iframe"] = "observed"
    with pytest.raises(ValueError, match="scope"):
        boundary_probe.validate_report(forged_scope)

    forged_request = json.loads(json.dumps(report))
    forged_request["requests"] = ["https://example.invalid/"]
    forged_request["external_requests"] = ["https://example.invalid/"]
    forged_request["scope"]["external_network"] = "not_used"
    with pytest.raises(ValueError, match="external"):
        boundary_probe.validate_report(forged_request)


def test_selfcheck_boundary_skip_is_unprobed_not_pass():
    import selfcheck

    report, failures = selfcheck.run_dom_boundary_probe(browser=False)
    assert failures == []
    assert all(row["status"] == "unprobed" for row in report["checks"])
    assert report["summary"]["observed"] == 0


def test_selfcheck_boundary_interaction_failure_is_hard_failure(monkeypatch):
    import selfcheck
    import dom_boundary_probe

    def failed_report(base):
        report = dom_boundary_probe.build_report(base, [])
        report["runtime"] = {"status": "available", "browser": "chromium"}
        return report

    monkeypatch.setattr(selfcheck.dom_boundary_probe, "run_probe", failed_report)
    report, failures = selfcheck.run_dom_boundary_probe(browser=True)
    assert report["runtime"]["status"] == "available"
    assert len(failures) == 4
    assert all(item.startswith("DOM-BOUNDARY/") for item in failures)


def test_real_browser_clicks_and_readbacks(local_server):
    import dom_boundary_probe as boundary_probe

    report = boundary_probe.run_probe(local_server, headless=True)
    if report["runtime"]["status"] != "available":
        pytest.skip("本机 Playwright/Chromium 不可用：" + report["runtime"]["detail"])

    by_id = {row["id"]: row for row in report["checks"]}
    for check_id in boundary_probe.INTERACTION_IDS:
        row = by_id[check_id]
        assert row["status"] == "observed", (check_id, row)
        assert row["evidence"]["click_succeeded"] is True
        assert row["evidence"]["readback_succeeded"] is True
    assert by_id["cross_origin_iframe"]["status"] == "not_probed"
    assert by_id["native_browser_dialog"]["status"] == "not_probed"
    assert all(url.startswith(local_server) for url in report["requests"])


def test_delayed_boundary_response(local_server, monkeypatch):
    import time
    import dom_boundary_probe as probe
    cls = probe.fixture_server.BoundaryState
    original = cls.add_click

    def delayed(self, click_id):
        result = original(self, click_id)
        time.sleep(0.25)
        return result

    monkeypatch.setattr(cls, 'add_click', delayed)
    report = probe.run_probe(local_server, headless=True)
    if report['runtime']['status'] != 'available':
        pytest.skip(report['runtime']['detail'])
    rows = {r['id']: r for r in report['checks']}
    expected = {'same_origin_iframe': 'iframe-button', 'open_shadow_dom': 'shadow-button',
                'paginated_control': 'page-two-button', 'dom_dialog': 'dialog-confirm'}
    for key, target in expected.items():
        row = rows[key]
        ev = row['evidence']
        assert row['status'] == 'observed', row
        assert ev['ui_output'] == 'observed:' + target
        assert ev['server_clicks'] == [target]


@pytest.mark.parametrize('actual', ['pending', 'observed:other'])
def test_wrong_boundary_text(local_server, monkeypatch, actual):
    import dom_boundary_probe as probe
    original = probe._wait_text
    def wrong_output(locator, expected, timeout_ms):
        if expected == 'observed:shadow-button':
            locator = locator.page.locator('#negative-output')
            locator.page.evaluate('text => {const el=document.createElement("output"); el.id="negative-output"; el.textContent=text; document.body.append(el)}', actual)
            return original(locator, expected, 350)
        return original(locator, expected, timeout_ms)
    monkeypatch.setattr(probe, '_wait_text', wrong_output)
    report = probe.run_probe(local_server)
    if report['runtime']['status'] != 'available':
        pytest.skip(report['runtime']['detail'])
    row = next(r for r in report['checks'] if r['id'] == 'open_shadow_dom')
    ev = row['evidence']
    assert row['status'] == 'not_observed'
    assert ev['click_succeeded'] and ev['server_readback_ok']
    assert not ev['ui_readback_succeeded'] and not ev['readback_succeeded']
    assert actual in ev['ui_output']


@pytest.mark.parametrize('clicks', [[], ['shadow-button', 'shadow-button']])
def test_invalid_server_count(monkeypatch, clicks):
    import dom_boundary_probe as probe
    monkeypatch.setattr(probe, 'read_server_state', lambda base: {'clicks': clicks})
    assert probe._server_click_state('http://127.0.0.1', 'shadow-button')['server_readback_ok'] is False
