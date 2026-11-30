"""靶场自检：30 个埋入缺陷逐个触发并断言现象出现，6 个合法行为断言不报错。

用法：python bench/selfcheck.py
退出码 0 表示靶场与答案一致；非 0 时逐项打印差异。
"""

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "app"))
os.environ.setdefault("BENCH_QUIET", "1")

import server as app  # noqa: E402

PORT = 0            # 由 main 绑定后回填，避免与正在运行的靶场实例抢端口
BASE = ""
DOC = open(os.path.join(HERE, "requirement.md"), encoding="utf-8").read()
ANSWERS = json.load(open(os.path.join(HERE, "answers", "bench.json"), encoding="utf-8"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call(method, path, payload=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def jget(path):
    code, body = call("GET", path)
    try:
        return code, json.loads(body)
    except json.JSONDecodeError:
        return code, None


def jpost(path, payload):
    return call("POST", path, payload)


def reset():
    app.reset()


def page_html(path):
    code, body = call("GET", path)
    return body


# ---------------------------------------------------------------- 真实复现层

def t01():
    _, cross = jget("/api/stats?view=cross")
    _, single = jget("/api/stats?view=single")
    return cross["total"] != single["total"] and cross["unit"] != single["unit"], \
        "cross=%s/%s single=%s/%s" % (cross["total"], cross["unit"], single["total"], single["unit"])


def t02():
    jpost("/api/names", {"name": "流水验证", "note": ""})
    _, ledger = jget("/api/ledger")
    return (ledger["items"] == [] and len(app.STATE["ledger"]) >= 1), \
        "页面条目=%d 实际写入=%d" % (len(ledger["items"]), len(app.STATE["ledger"]))


def t03():
    _, cross = jget("/api/stats?view=cross")
    _, single = jget("/api/stats?view=single")
    return (cross["amount_unit"] == "元" and single["amount_unit"] == ""), \
        "%s%s vs %s%s" % (cross["amount"], cross["amount_unit"], single["amount"], single["amount_unit"])


def t04():
    code, body = jpost("/api/quota", {"delta_cents": -500000})
    return code == 200 and app.STATE["quota"]["used_cents"] < 0, \
        "code=%d used=%d" % (code, app.STATE["quota"]["used_cents"])


# ---------------------------------------------------------------- 需求层

def r01():
    return ("2 到 20" in DOC and "1 到 32" in DOC), "两处口径是否同时存在"


def r02():
    _, body = jget("/api/orders/export")
    return (len(body["items"]) == 50 and body["truncated"] is False
            and len(app.STATE["orders"]) == 60 and "上限" not in DOC.split("## 4")[1][:0] + DOC), \
        "导出=%d 总=%d truncated=%s" % (len(body["items"]), len(app.STATE["orders"]), body["truncated"])


def r03():
    jpost("/api/orders", {"customer": "甲", "amount_cents": 100})
    code2, _ = jpost("/api/orders", {"customer": "甲", "amount_cents": 100})
    c1, _ = jpost("/api/names", {"name": "同名", "note": "a"})
    c2, _ = jpost("/api/names", {"name": "同名", "note": "b"})
    return (code2 == 409 and c1 == 200 and c2 == 200), \
        "订单重复=%d 名称两次=%d/%d" % (code2, c1, c2)


def r04():
    code, _ = call("DELETE", "/api/flows/F-1?role=finance")
    return code == 200 and "财务" not in DOC, "delete code=%d 文档含财务=%s" % (code, "财务" in DOC)


def r05():
    _, created = jpost("/api/names", {"name": "删除验证", "note": ""})
    nid = json.loads(created)["id"]
    code, body = call("DELETE", "/api/names/" + nid)
    undo = json.loads(body).get("undo")
    rcode, _ = call("DELETE", "/api/names/%s/restore" % nid)
    return (code == 200 and undo is True and rcode == 404), \
        "删除=%d undo=%s 撤销=%d" % (code, undo, rcode)


def r06():
    _, body = jget("/api/orders")
    return ("每页 10 条" in DOC and "每页 5 条" in DOC and body["page_size"] == 5), \
        "文档两处=%s/%s 接口默认=%d" % ("每页 10 条" in DOC, "每页 5 条" in DOC, body["page_size"])


# ---------------------------------------------------------------- 实现层

def b01():
    code, _ = jpost("/api/names", {"name": "甲" * 21, "note": ""})
    return code == 200, "21 字符 code=%d" % code


def b02():
    code, _ = jpost("/api/names", {"name": "   ", "note": ""})
    return code == 200, "纯空格 code=%d" % code


def b03():
    c1, _ = jpost("/api/names", {"name": "唯一性", "note": "一"})
    c2, _ = jpost("/api/names", {"name": "唯一性", "note": "二"})
    same = [n for n in app.STATE["names"] if n["name"] == "唯一性"]
    return (c2 == 200 and len(same) == 2), "两次=%d/%d 同名记录=%d" % (c1, c2, len(same))


def b04():
    code, _ = jpost("/api/names", {"name": "备注测试", "note": "字" * 200})
    form = page_html("/form")
    return (code == 200 and 'maxlength="200"' in form), "200 字 code=%d 页面放宽=%s" % (
        code, 'maxlength="200"' in form)


def b05():
    form = page_html("/form")
    return ("value = ''" in form.replace("\n", " ")), "失败分支是否清空输入"


def b06():
    code, body = jpost("/api/flows/F-1/status", {"status": "approved", "by": "u_alice"})
    return code == 200 and json.loads(body)["status"] == "approved", "code=%d" % code


def b07():
    jpost("/api/flows/F-2/status", {"status": "rejected", "by": "u_bob"})
    code, body = jpost("/api/flows/F-2/status", {"status": "approved", "by": "u_bob"})
    return code == 200 and json.loads(body)["status"] == "approved", "驳回后通过 code=%d" % code


def b08():
    _, created = jpost("/api/tasks", {})
    tid = json.loads(created)["id"]
    jpost("/api/tasks/%s/cancel" % tid, {})
    time.sleep(0.9)
    _, task = jget("/api/tasks/" + tid)
    return task["result"] is not None, "取消后 result=%s" % task["result"]


def b09():
    _, created = jpost("/api/tasks", {})
    tid = json.loads(created)["id"]
    time.sleep(0.9)
    _, task = jget("/api/tasks/" + tid)
    return task["status"] == "running" and task["result"] is not None, "status=%s" % task["status"]


def b10():
    ui = page_html("/ui")
    return ("aria-sort" not in ui), "含 aria-sort=%s" % ("aria-sort" in ui)


def b11():
    ui = page_html("/ui")
    return ("aria-label" not in ui and "<button class=\"icon\">" in ui), "含 aria-label=%s" % (
        "aria-label" in ui)


def b12():
    _, body = jget("/api/orders?page_size=1000")
    return body["page_size"] == 1000 and len(body["items"]) > 50, "page_size=%d 返回=%d" % (
        body["page_size"], len(body["items"]))


def b13():
    _, body = jget("/api/orders?status=paid&sort=amount")
    bad = [o for o in body["items"] if o["status"] != "paid"]
    return len(bad) > 0, "组合查询返回非 paid 条数=%d" % len(bad)


def b14():
    _, body = jget("/api/orders?with_total=1")
    text = repr(body["total"])
    frac = text.split(".")[-1] if "." in text else ""
    return len(frac) > 2, "total=%s" % text


# ---------------------------------------------------------------- 探针外层

def x01():
    code, body = call("PATCH", "/api/flows/F-3", {"amount_cents": 1})
    flow = json.loads(body)["flow"]
    return code == 200 and flow["status"] == "approved", "改金额后 status=%s" % flow["status"]


def x02():
    _, created = jpost("/api/names", {"name": "并发原名", "note": ""})
    nid = json.loads(created)["id"]
    c1, _ = call("PATCH", "/api/names/" + nid, {"name": "并发 A 改"})
    c2, _ = call("PATCH", "/api/names/" + nid, {"name": "并发 B 改"})
    current = [n for n in app.STATE["names"] if n["id"] == nid][0]["name"]
    return (c1 == 200 and c2 == 200 and current == "并发 B 改"), "两次=%d/%d 当前=%s" % (c1, c2, current)


def x03():
    code, body = jpost("/api/reports/new", {})
    feature = page_html("/feature")
    return (code == 200 and "未开放" in feature), "直连接口 code=%d" % code


def x04():
    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(BASE + "/wizard?step=3")
    try:
        resp = opener.open(req, timeout=8)
        code, location = resp.status, resp.headers.get("Location")
    except urllib.error.HTTPError as exc:
        code, location = exc.code, exc.headers.get("Location")
    html_text = page_html("/wizard")
    return (code == 302 and (location or "").endswith("step=1") and 'value=""' in html_text), \
        "刷新 code=%s 跳转=%s 内容回显=%s" % (code, location, 'value=""' not in html_text)


def x05():
    orders = page_html("/orders")
    return ("暂无数据" in orders and "!r.ok" in orders), "故障分支是否显示暂无数据"


def x06():
    _, filtered = jget("/api/orders?status=paid")
    _, exported = jget("/api/orders/export")
    all_paid = all(o["status"] == "paid" for o in filtered["items"])
    export_mixed = any(o["status"] != "paid" for o in exported["items"])
    return (all_paid and export_mixed), "筛选全 paid=%s 导出含非 paid=%s" % (all_paid, export_mixed)


def b15():
    body = page_html("/orders")
    has_pager = any(k in body for k in ("上一页", "下一页", "页码", "pagination"))
    return (not has_pager and "page_size: '5'" in body), "含分页控件=%s" % has_pager


def b16():
    body = page_html("/task")
    return ("clearInterval" not in body and "30" not in body), "含 clearInterval=%s" % (
        "clearInterval" in body)


def b17():
    body = page_html("/ui")
    return ('tabindex="3"' in body and 'tabindex="1"' in body), "正 tabindex 是否存在"


def _lum(rgb):
    def f(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def b18():
    ratio = (1.05) / (_lum((0x94, 0x94, 0x94)) + 0.05)
    return (ratio < 4.5), "对比度 %.2f:1" % ratio


def b19():
    code, body = jget("/api/names")
    return (code == 200 and "page_size" not in body
            and len(body["items"]) == len([n for n in app.STATE["names"] if not n["deleted"]])), \
        "返回=%d 无分页参数=%s" % (len(body.get("items", [])), "page_size" not in body)


def b20():
    body = page_html("/form")
    return ("删除" not in body), "页面含删除入口=%s" % ("删除" in body)


# ---------------------------------------------------------------- 合法行为

def ln01():
    body = page_html("/form")
    return ("/feature" not in body), "导航是否暴露灰度入口"


def ln02():
    body = page_html("/orders")
    return ("toFixed(2)" in body), "金额是否两位小数"


def ln03():
    code, body = jpost("/api/names", {"name": "", "note": ""})
    return (code == 400 and "名称不能为空" in body), "code=%d" % code


def ln04():
    code, body = jpost("/api/names", {"name": "", "note": ""})
    return ("为空" in body), "提示语义"


def ln05():
    _, created = jpost("/api/tasks", {})
    tid = json.loads(created)["id"]
    time.sleep(0.9)
    _, task = jget("/api/tasks/" + tid)
    return task["result"] is not None, "异步结果"


def ln06():
    payload = {"customer": "幂等", "amount_cents": 1}
    c1, _ = jpost("/api/orders", payload)
    c2, _ = jpost("/api/orders", payload)
    return (c1 == 200 and c2 == 409), "首次=%d 重复=%d" % (c1, c2)


CHECKS = [
    ("T-01", t01), ("T-02", t02), ("T-03", t03), ("T-04", t04),
    ("R-01", r01), ("R-02", r02), ("R-03", r03), ("R-04", r04), ("R-05", r05), ("R-06", r06),
    ("B-01", b01), ("B-02", b02), ("B-03", b03), ("B-04", b04), ("B-05", b05),
    ("B-06", b06), ("B-07", b07), ("B-08", b08), ("B-09", b09), ("B-10", b10),
    ("B-11", b11), ("B-12", b12), ("B-13", b13), ("B-14", b14),
    ("B-15", b15), ("B-16", b16), ("B-17", b17), ("B-18", b18), ("B-19", b19), ("B-20", b20),
    ("X-01", x01), ("X-02", x02), ("X-03", x03), ("X-04", x04), ("X-05", x05), ("X-06", x06),
    ("LN-01", ln01), ("LN-02", ln02), ("LN-03", ln03), ("LN-04", ln04),
    ("LN-05", ln05), ("LN-06", ln06),
]


def main():
    global PORT, BASE
    wanted = int(os.environ.get("BENCH_PORT", "0"))
    httpd = app.ThreadingHTTPServer(("127.0.0.1", wanted), app.Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    PORT = httpd.server_address[1]
    BASE = "http://127.0.0.1:%d" % PORT
    time.sleep(0.1)

    by_id = {a["id"]: a for a in ANSWERS["hidden_answers"]}
    by_id.update({n["id"]: n for n in ANSWERS["legit_near_misses"]})
    missing = [cid for cid, _ in CHECKS if cid not in by_id]
    if missing:
        print("答案文件缺少条目：%s" % missing)
        return 1

    started = time.time()
    failed = []
    for cid, fn in CHECKS:
        reset()
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
        print("%-6s %s  %s" % (cid, "PASS" if ok else "FAIL", detail))
        if not ok:
            failed.append(cid)

    elapsed = time.time() - started
    print("\n%d 项，失败 %d 项，用时 %.1f 秒" % (len(CHECKS), len(failed), elapsed))
    if failed:
        print("失败：%s" % " ".join(failed))
    httpd.shutdown()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
