#!/usr/bin/env python3
"""四类 DOM 采集边界的真实浏览器探针。

只探测本机同源受控夹具。observed 必须同时具备真实 Playwright 点击成功、
页面内可见结果读回和服务端唯一点击记录；静态源码或单纯元素存在不算 observed。

明确不覆盖：
- 跨域 iframe：不创建跨域目标、不尝试绕过同源策略，恒为 not_probed。
- 浏览器原生 alert/confirm/prompt 或文件选择器：本夹具只使用 DOM dialog，
  不触发也不声称能读取原生对话框，相关项恒为 not_probed。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import dom_boundary_server as fixture_server  # noqa: E402

SCHEMA = "dom-boundary-probe/1"
INTERACTION_IDS = (
    "same_origin_iframe",
    "open_shadow_dom",
    "paginated_control",
    "dom_dialog",
)
CROSS_ORIGIN_ID = "cross_origin_iframe"
NATIVE_DIALOG_ID = "native_browser_dialog"
NOT_PROBED_IDS = (CROSS_ORIGIN_ID, NATIVE_DIALOG_ID)
CHECK_IDS = INTERACTION_IDS + NOT_PROBED_IDS

BLIND_SPOTS = {
    "same_origin_iframe": (
        "仅证明 Playwright 可进入这个同源 iframe 并完成点击/读回；"
        "不证明生产采集器的无障碍树、快照或选择器策略也会递归进入 iframe。"
    ),
    "open_shadow_dom": (
        "仅覆盖 open Shadow DOM；不覆盖 closed root、canvas、Web Component "
        "内部实现或其他隔离渲染方式，也不证明所有采集器都会穿透 shadow 边界。"
    ),
    "paginated_control": (
        "仅覆盖点击“下一页”后延迟出现的一个按钮；不覆盖虚拟滚动、无限加载、"
        "跨页选择或尚未翻到的其他页面，初始 DOM 抓取不能替代交互后的重新采集。"
    ),
    "dom_dialog": (
        "仅覆盖页面内 <dialog>；不证明模态焦点管理、遮罩外不可点击或所有 "
        "DOM 弹层均可见，更不覆盖浏览器原生对话框。"
    ),
    CROSS_ORIGIN_ID: (
        "未探测跨域 iframe，未访问任何外部站点，也未尝试绕过浏览器同源策略；"
        "不能据此推断跨域 iframe 的可采集性。"
    ),
    NATIVE_DIALOG_ID: (
        "未触发或读取浏览器原生 alert/confirm/prompt、beforeunload、文件选择器"
        "或打印对话框；DOM dialog 的结果不能外推到这些浏览器原生 UI。"
    ),
}

TITLES = {
    "same_origin_iframe": "同源 iframe 内按钮",
    "open_shadow_dom": "open Shadow DOM 内按钮",
    "paginated_control": "翻页后延迟出现的按钮",
    "dom_dialog": "DOM <dialog> 内确认按钮",
    CROSS_ORIGIN_ID: "跨域 iframe（明确未探测）",
    NATIVE_DIALOG_ID: "浏览器原生对话框（明确未探测）",
}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _request_json(base, path, payload=None):
    fixture_server.is_loopback_base(base)
    data = None
    headers = {"Accept": "application/json"}
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    request = urllib.request.Request(base + path, data=data, headers=headers,
                                     method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def reset_fixture(base):
    result = _request_json(base, "/__reset", {})
    if result != {"reset": True}:
        raise RuntimeError("夹具 reset 未确认：%r" % (result,))


def read_server_state(base):
    return _request_json(base, "/__state")


def interaction_result(check_id, clicked, readback_ok, detail, blind_spot,
                       evidence=None, error=None):
    """生成交互项；只有 clicked/readback_ok 均为 True 才能 observed。"""
    if check_id not in INTERACTION_IDS:
        raise ValueError("非交互项不能伪装成已执行：%s" % check_id)
    if not isinstance(blind_spot, str) or not blind_spot.strip():
        raise ValueError("每个交互项必须披露 blind_spot")
    click_ok = clicked is True
    readback = readback_ok is True
    row_evidence = dict(evidence or {})
    row_evidence.update({
        "click_succeeded": click_ok,
        "readback_succeeded": readback,
    })
    row = {
        "id": check_id,
        "title": TITLES[check_id],
        "status": "observed" if click_ok and readback else "not_observed",
        "detail": detail,
        "blind_spot": blind_spot,
        "evidence": row_evidence,
    }
    if error:
        row["error"] = str(error)[:500]
    return row


def _not_probed(check_id, detail):
    if check_id not in NOT_PROBED_IDS:
        raise ValueError("只有范围外项目可标记 not_probed")
    return {
        "id": check_id,
        "title": TITLES[check_id],
        "status": "not_probed",
        "detail": detail,
        "blind_spot": BLIND_SPOTS[check_id],
        "evidence": {"attempted": False},
    }


def _pending(check_id, detail="尚未执行真实浏览器交互。"):
    return interaction_result(check_id, False, False, detail,
                              BLIND_SPOTS[check_id])


def _summarize(checks):
    summary = {"total": len(checks), "observed": 0, "not_observed": 0,
               "not_probed": 0}
    for row in checks:
        summary[row["status"]] += 1
    return summary


def build_report(base, rows, runtime=None, requests=None):
    """按固定六项顺序组装报告；未提供的交互项保持 not_observed。"""
    if not fixture_server.is_loopback_base(base):
        raise ValueError("仅允许 http://127.0.0.1:<port> 或 http://[::1]:<port>")
    supplied = {row["id"]: row for row in (rows or [])}
    if len(supplied) != len(rows or []):
        raise ValueError("check id 不得重复")
    unknown = set(supplied) - set(CHECK_IDS)
    if unknown:
        raise ValueError("未知 check id：%s" % sorted(unknown))

    checks = []
    for check_id in CHECK_IDS:
        if check_id in supplied:
            row = supplied[check_id]
        elif check_id in NOT_PROBED_IDS:
            row = _not_probed(
                check_id,
                "按任务范围主动排除；未创建跨域目标、未触发原生对话框。")
        else:
            row = _pending(check_id)
        checks.append(row)

    request_urls = list(requests or [])
    external = [url for url in request_urls
                if not (url == base or url.startswith(base + "/"))]
    report = {
        "schema": SCHEMA,
        "probed_at": _now(),
        "base_url": base,
        "scope": {
            "target": "controlled_same_origin_loopback_fixture_only",
            "external_network": "not_used" if not external else "blocked_attempt",
            "observed_meaning": (
                "真实 Playwright 点击成功，且页面输出与服务端点击记录均读回成功；"
                "元素存在、静态源码或 HTTP 200 本身不算 observed。"
            ),
            "cross_origin_iframe": "not_probed",
            "native_browser_dialog": "not_probed",
        },
        "runtime": runtime or {"status": "not_run", "detail": "尚未启动浏览器。"},
        "requests": request_urls,
        "external_requests": external,
        "checks": checks,
        "summary": _summarize(checks),
    }
    validate_report(report)
    return report


def validate_report(report):
    """拒绝缺少盲区、计数错误或证据不足的 observed/not_probed 伪造。"""
    if not isinstance(report, dict):
        raise ValueError("报告必须是对象")
    if report.get("schema") != SCHEMA:
        raise ValueError("schema 必须为 " + SCHEMA)
    if not fixture_server.is_loopback_base(str(report.get("base_url", ""))):
        raise ValueError("base_url 必须是带端口的回环 HTTP 地址")
    checks = report.get("checks")
    if not isinstance(checks, list) or [row.get("id") for row in checks] != list(CHECK_IDS):
        raise ValueError("checks 必须按固定顺序包含全部六个 id")

    for row in checks:
        check_id = row["id"]
        status = row.get("status")
        if not isinstance(row.get("blind_spot"), str) or not row["blind_spot"].strip():
            raise ValueError("%s 缺少 blind_spot" % check_id)
        evidence = row.get("evidence")
        if not isinstance(evidence, dict):
            raise ValueError("%s 缺少 evidence 对象" % check_id)
        if check_id in NOT_PROBED_IDS:
            if status != "not_probed":
                raise ValueError("%s 超出本次范围，必须为 not_probed" % check_id)
            continue
        if status not in {"observed", "not_observed"}:
            raise ValueError("%s 的状态只能是 observed/not_observed" % check_id)
        click_ok = evidence.get("click_succeeded") is True
        readback_ok = evidence.get("readback_succeeded") is True
        if status == "observed" and not (click_ok and readback_ok):
            missing = []
            if not click_ok:
                missing.append("click_succeeded")
            if not readback_ok:
                missing.append("readback_succeeded")
            raise ValueError("%s 标记 observed 但缺少真实证据：%s" % (
                check_id, ", ".join(missing)))
        if status == "not_observed" and click_ok and readback_ok:
            raise ValueError("%s 证据充分却标记 not_observed，状态不一致" % check_id)

    expected = _summarize(checks)
    if report.get("summary") != expected:
        raise ValueError("summary 与 checks 不一致：期望 %r" % expected)

    scope = report.get("scope")
    if not isinstance(scope, dict):
        raise ValueError("缺少 scope 对象")
    if (scope.get("cross_origin_iframe") != "not_probed"
            or scope.get("native_browser_dialog") != "not_probed"):
        raise ValueError("scope 必须声明跨域 iframe 与原生对话框为 not_probed")

    requests = report.get("requests")
    if not isinstance(requests, list) or not all(isinstance(url, str) for url in requests):
        raise ValueError("requests 必须是 URL 字符串数组")
    external = [url for url in requests
                if not (url == report["base_url"]
                        or url.startswith(report["base_url"] + "/"))]
    if report.get("external_requests") != external:
        raise ValueError("external_requests 与 requests 不一致")
    if external:
        raise ValueError("external_requests 非空：本探针只允许本机回环夹具")
    if scope.get("external_network") != "not_used":
        raise ValueError("无外部请求时 scope.external_network 必须为 not_used")
    return report


def parse_report(text):
    return validate_report(json.loads(text))


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright, None
    except Exception as exc:  # noqa: BLE001 - 可选依赖需如实降级
        return None, "%s: %s" % (type(exc).__name__, exc)


def _new_page(browser, base, requests):
    context = browser.new_context()

    def route_handler(route):
        url = route.request.url
        if url == base or url.startswith(base + "/"):
            route.continue_()
        else:
            route.abort()

    # 双保险：即使页面被改为引用外部资源，也不允许探针发起外部网络请求。
    context.route("**/*", route_handler)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("request", lambda request: requests.append(request.url))
    return context, page


def _wait_text(locator, expected, timeout_ms):
    from playwright.sync_api import expect
    locator.wait_for(state='visible', timeout=timeout_ms)
    expect(locator).to_have_text(expected, use_inner_text=True, timeout=timeout_ms)
    text = locator.inner_text(timeout=timeout_ms)
    if text != expected:
        raise AssertionError('页面读回 %r，期望 %r' % (text, expected))
    return text


def _server_click_state(base, click_id):
    state = read_server_state(base)
    clicks = state.get("clicks")
    if not isinstance(clicks, list):
        raise AssertionError("服务端 clicks 不是数组：%r" % (state,))
    return {
        "server_clicks": clicks,
        "server_readback_ok": clicks.count(click_id) == 1,
    }


def _run_one(page, base, check_id, timeout_ms):
    """每次重新 reset + 打开首页，避免上一交互的 DOM/计数污染。"""
    reset_fixture(base)
    page.goto(base + "/", wait_until="networkidle")
    evidence = {"selector": None}
    clicked = False
    click_error = None

    try:
        if check_id == "same_origin_iframe":
            evidence["selector"] = '#same-origin-frame >>> #iframe-button'
            button = page.frame_locator("#same-origin-frame").locator("#iframe-button")
            button.wait_for(state="visible")
            button.click()
            clicked = True
            output = page.frame_locator("#same-origin-frame").locator("#iframe-result")

        elif check_id == "open_shadow_dom":
            evidence["selector"] = '#shadow-host >>> #shadow-button'
            evidence["shadow_mode"] = page.locator("#shadow-host").evaluate(
                "el => el.shadowRoot ? 'open' : 'unavailable'")
            if evidence["shadow_mode"] != "open":
                raise AssertionError("未获得 open ShadowRoot")
            button = page.locator("#shadow-host").locator("#shadow-button")
            button.wait_for(state="visible")
            button.click()
            clicked = True
            output = page.locator("#shadow-host").locator("#shadow-result")

        elif check_id == "paginated_control":
            evidence["selector"] = "#page-two-button"
            evidence["absent_before_pagination"] = (
                page.locator("#page-two-button").count() == 0)
            page.click("#page-next")
            button = page.locator("#page-two-button")
            button.wait_for(state="visible")
            evidence["appeared_after_pagination"] = True
            button.click()
            clicked = True
            output = page.locator("#page-result")

        elif check_id == "dom_dialog":
            evidence["selector"] = "#dialog-confirm"
            evidence["dialog_initially_closed"] = not page.locator(
                "#boundary-dialog").evaluate("el => el.open")
            page.click("#open-dialog")
            page.locator("#boundary-dialog[open]").wait_for(state="visible")
            evidence["dialog_opened"] = True
            page.click("#dialog-confirm")
            clicked = True
            output = page.locator("#dialog-result")

        else:
            raise ValueError("不支持的交互项：" + check_id)
    except Exception as exc:  # noqa: BLE001 - 每项独立留证并继续
        click_error = "%s: %s" % (type(exc).__name__, exc)

    ui_text = None
    ui_ok = False
    try:
        if clicked:
            ui_text = _wait_text(output, "observed:" + {
                "same_origin_iframe": "iframe-button",
                "open_shadow_dom": "shadow-button",
                "paginated_control": "page-two-button",
                "dom_dialog": "dialog-confirm",
            }[check_id], timeout_ms)
            ui_ok = True
    except Exception as exc:  # noqa: BLE001
        ui_text = "readback error: %s: %s" % (type(exc).__name__, exc)

    server_evidence = {"server_readback_ok": False, "server_clicks": []}
    try:
        server_evidence = _server_click_state(base, {
            "same_origin_iframe": "iframe-button",
            "open_shadow_dom": "shadow-button",
            "paginated_control": "page-two-button",
            "dom_dialog": "dialog-confirm",
        }[check_id])
    except Exception as exc:  # noqa: BLE001
        server_evidence["server_error"] = "%s: %s" % (type(exc).__name__, exc)

    evidence.update(server_evidence)
    evidence["ui_readback_succeeded"] = ui_ok
    evidence["ui_output"] = ui_text
    precondition_ok = True
    if check_id == "paginated_control":
        precondition_ok = bool(evidence.get("absent_before_pagination"))
        evidence["precondition_succeeded"] = precondition_ok
    if check_id == "dom_dialog":
        precondition_ok = bool(evidence.get("dialog_initially_closed")
                               and evidence.get("dialog_opened"))
        evidence["precondition_succeeded"] = precondition_ok

    readback_ok = ui_ok and server_evidence["server_readback_ok"] and precondition_ok
    if clicked and readback_ok:
        detail = "真实点击成功，页面输出与服务端唯一点击记录均读回成功。"
    elif click_error:
        detail = "点击或交互前置步骤失败，不能标记 observed。"
    else:
        detail = "点击已执行，但页面/服务端/前置条件读回未全部成功。"
    return interaction_result(
        check_id, clicked, readback_ok, detail, BLIND_SPOTS[check_id],
        evidence=evidence, error=click_error)


def run_probe(base, headless=True, timeout_ms=5000):
    """启动 Chromium 并执行四项交互；浏览器不可用时如实返回 not_observed。"""
    if not fixture_server.is_loopback_base(base):
        raise ValueError("只允许探测本机回环夹具")
    reset_fixture(base)
    requests = []
    sync_playwright, import_error = _playwright()
    if sync_playwright is None:
        runtime = {"status": "unavailable", "browser": "chromium",
                   "detail": "Python Playwright 不可用：" + import_error}
        return build_report(base, [], runtime=runtime, requests=requests)

    try:
        playwright_context = sync_playwright()
        pw = playwright_context.__enter__()
    except Exception as exc:  # noqa: BLE001
        runtime = {"status": "unavailable", "browser": "chromium",
                   "detail": "Playwright 启动失败：%s: %s" % (
                       type(exc).__name__, exc)}
        return build_report(base, [], runtime=runtime, requests=requests)

    browser = None
    context = None
    try:
        try:
            browser = pw.chromium.launch(headless=headless)
        except Exception as exc:  # noqa: BLE001
            runtime = {"status": "unavailable", "browser": "chromium",
                       "detail": "Chromium 未能启动：%s: %s" % (
                           type(exc).__name__, exc)}
            return build_report(base, [], runtime=runtime, requests=requests)

        runtime = {"status": "available", "browser": "chromium",
                   "browser_version": browser.version, "headless": headless}
        rows = []
        context, page = _new_page(browser, base, requests)
        page.set_default_timeout(timeout_ms)
        for check_id in INTERACTION_IDS:
            rows.append(_run_one(page, base, check_id, timeout_ms))
        return build_report(base, rows, runtime=runtime, requests=requests)
    finally:
        try:
            if context is not None:
                context.close()
        finally:
            try:
                if browser is not None:
                    browser.close()
            finally:
                playwright_context.__exit__(None, None, None)


def _serve_and_run(headless, timeout_ms):
    httpd = fixture_server.create_server()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % httpd.server_port
    try:
        return run_probe(base, headless=headless, timeout_ms=timeout_ms)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def main(argv=None):
    parser = argparse.ArgumentParser(description="同源 DOM 边界真实浏览器探针")
    parser.add_argument("--base-url", default=None,
                        help="已启动的本机回环服务；缺省自动创建随机端口服务")
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    parser.add_argument("--timeout-ms", type=int, default=5000)
    args = parser.parse_args(argv)

    if args.base_url:
        if not fixture_server.is_loopback_base(args.base_url):
            parser.error("--base-url 只允许带端口的本机 HTTP 回环地址")
        report = run_probe(args.base_url, headless=not args.headed,
                           timeout_ms=args.timeout_ms)
    else:
        report = _serve_and_run(headless=not args.headed,
                                timeout_ms=args.timeout_ms)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["summary"]["not_observed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
