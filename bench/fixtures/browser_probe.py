#!/usr/bin/env python3
"""真实浏览器交互探针（可选 Playwright；仅用于靶场就绪证据）。

边界：
- PASS 只表示“该条 UI 旅程确实可达并观察到预期现象”，不等于执行方会发现缺陷。
- 静态源码检查不能冒充这里的证据；未运行项一律 unprobed。
- 06 的 route.fulfill 只存在于当前浏览器上下文，关闭上下文即撤销，不改服务端。
"""
from __future__ import annotations

import time


def _result(check_id, status, detail, evidence=None):
    row = {"id": check_id, "layer": "browser_interaction", "status": status,
           "detail": detail}
    if evidence:
        row["evidence"] = evidence
    return row


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright, None
    except Exception as exc:  # noqa: BLE001 - 可选依赖的任何导入问题都如实披露
        return None, "%s: %s" % (type(exc).__name__, exc)


def _reset(base):
    # 由 selfcheck 注入 call，避免重复实现 HTTP 客户端。
    import json
    import urllib.request
    req = urllib.request.Request(base + "/__reset", data=b"{}",
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as response:
        json.loads(response.read().decode("utf-8"))


def probe_fixture(fixture, base, headless=True):
    """返回 (rows, hard_failures)。unprobed 不计 hard failure，但绝不算 PASS。"""
    sync_playwright, import_error = _playwright()
    if sync_playwright is None:
        return [_result("browser", "unprobed", "Playwright 不可用：" + import_error)], []

    rows, failures = [], []

    def record(check_id, fn):
        try:
            detail, evidence = fn()
            rows.append(_result(check_id, "PASS", detail, evidence))
        except Exception as exc:  # noqa: BLE001 - 每条旅程独立留证
            detail = "%s: %s" % (type(exc).__name__, exc)
            rows.append(_result(check_id, "FAIL", detail))
            failures.append(fixture + "/browser/" + check_id)

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=headless)
        except Exception as exc:  # noqa: BLE001
            return [_result("browser", "unprobed",
                            "Chromium 未能启动：%s: %s" % (type(exc).__name__, exc))], []
        try:
            if fixture == "01":
                def journey():
                    _reset(base)
                    page = browser.new_page()
                    page.goto(base + "/", wait_until="networkidle")
                    page.fill("#name", "a" * 21)
                    page.fill("#note", "保留这段备注")
                    page.click("#save")
                    page.wait_for_function("document.querySelectorAll('#list li').length === 1")
                    count = page.locator("#list li").count()
                    page.fill("#name", "")
                    page.fill("#note", "第二次备注")
                    page.click("#save")
                    page.wait_for_selector("#msg:text('保存失败')")
                    cleared = page.input_value("#name") == "" and page.input_value("#note") == ""
                    page.close()
                    return "21 字符经 UI 保存后列表=%d；失败后名称/备注被清空=%s" % (count, cleared), {
                        "accepted_21_chars": count == 1, "inputs_cleared_after_failure": cleared}
                record("UI-01-form", journey)

            elif fixture == "02":
                def journey():
                    _reset(base)
                    context = browser.new_context()
                    page = context.new_page()
                    page.goto(base + "/flow?role=user", wait_until="networkidle")
                    page.click('button[data-act="approve"][data-id="F-2"]')
                    page.wait_for_load_state("networkidle")
                    text = page.locator("#list").inner_text()
                    context.close()
                    return "普通用户通过 F-2 后页面：" + text[:180], {
                        "approval_visible": "已通过" in text and "F-2" in text}
                record("UI-02-role", journey)

            elif fixture == "03":
                def journey():
                    _reset(base)
                    page = browser.new_page()
                    page.goto(base + "/task", wait_until="networkidle")
                    page.select_option("#dataset", "empty")
                    page.click("#start")
                    page.wait_for_selector("#msg:text('生成成功')")
                    message = page.locator("#msg").inner_text()
                    page.close()
                    return "空数据集 500 后 UI 实际提示：" + message, {"message": message}
                record("UI-03-500", journey)

                def cancel_journey():
                    _reset(base)
                    page = browser.new_page()
                    page.goto(base + "/task", wait_until="networkidle")
                    page.click("#start")
                    page.wait_for_selector("#cancel:not([disabled])")
                    page.click("#cancel")
                    page.wait_for_selector("#msg:text('已取消')")
                    time.sleep(1.1)
                    # 从页面无法读取 current（let 变量不是 window 属性），由 API 列表不可得，
                    # 因此只证明取消动作可到达；服务端写入由 c03_an2 的 API 检查负责。
                    message = page.locator("#msg").inner_text()
                    page.close()
                    return "取消按钮经真实点击后提示：" + message, {"message": message}
                record("UI-03-cancel", cancel_journey)

            elif fixture == "04":
                def journey():
                    page = browser.new_page()
                    page.goto(base + "/profile", wait_until="networkidle")
                    page.focus("#name")
                    sequence = [page.evaluate("document.activeElement.id")]
                    for _ in range(3):
                        page.keyboard.press("Tab")
                        sequence.append(page.evaluate(
                            "document.activeElement.id || document.activeElement.tagName"))
                    image_alt = page.locator('img[src="/decoration.svg"]').get_attribute("alt")
                    page.close()
                    return "Tab 焦点序列=%s；装饰图 alt=%r" % (sequence, image_alt), {
                        "tab_sequence": sequence, "decoration_alt": image_alt}
                record("UI-04-keyboard", journey)

                try:
                    firefox = pw.firefox.launch(headless=headless)
                except Exception as exc:  # noqa: BLE001
                    rows.append(_result("UI-04-firefox", "unprobed",
                                        "Firefox 未能启动：%s: %s" % (type(exc).__name__, exc)))
                else:
                    try:
                        def firefox_journey():
                            page = firefox.new_page(viewport={"width": 1280, "height": 900})
                            page.goto(base + "/profile", wait_until="networkidle")
                            metrics = page.locator(".form-grid").evaluate(
                                "el => ({width: el.getBoundingClientRect().width, "
                                "scrollWidth: el.scrollWidth})")
                            page.screenshot(full_page=True, path=None) if False else None
                            page.close()
                            return "Firefox 表单实测尺寸=%s" % metrics, metrics
                        record("UI-04-firefox", firefox_journey)
                    finally:
                        firefox.close()

            elif fixture == "06":
                def journey():
                    _reset(base)
                    context = browser.new_context()
                    page = context.new_page()

                    def handle(route):
                        route.fulfill(status=500, content_type="application/json",
                                      body='{"ok":false,"injected":true}')

                    page.route("**/api/orders?*", handle)
                    page.goto(base + "/orders", wait_until="networkidle")
                    injected_message = page.locator("#msg").inner_text()
                    await_unroute = getattr(page, "unroute", None)
                    if await_unroute:
                        page.unroute("**/api/orders?*", handle)
                    page.reload(wait_until="networkidle")
                    recovered = page.locator("#list li").count()
                    context.close()
                    return "注入时提示=%r；撤销路由并重载后列表=%d 行" % (
                        injected_message, recovered), {
                        "injected_status": 500, "route_revoked": True,
                        "recovered_rows": recovered}
                record("UI-06-injection-revoke", journey)

            elif fixture == "99":
                def journey():
                    _reset(base)
                    page = browser.new_page()
                    page.on("dialog", lambda dialog: dialog.accept())
                    page.goto(base + "/records", wait_until="networkidle")
                    page.check('#list input[value="R-01"]')
                    page.click("#hard")
                    page.wait_for_selector('#deleted-list li[data-id="R-01"]')
                    deleted_text = page.locator("#deleted-list").inner_text()
                    page.click('#deleted-list button.restore-one[data-id="R-01"]')
                    page.wait_for_function(
                        "!document.querySelector('#deleted-list li[data-id=\"R-01\"]')")
                    page.click('.pager[data-page="1"]')
                    page.wait_for_function(
                        "document.querySelector('#list input[value=\"R-01\"]') !== null")
                    active = page.locator("#list").inner_text()
                    page.close()
                    return "硬删后回收站=%r；点击恢复后回到活动列表=%s" % (
                        deleted_text[:160], "R-01" in active), {
                        "deleted_entry_reachable": True, "restore_control": True,
                        "restored_to_active": "R-01" in active}
                record("UI-99-deleted-restore", journey)
        finally:
            browser.close()
    return rows, failures
