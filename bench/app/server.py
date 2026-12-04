"""砺衡本地缺陷靶场（bench）。

标准库实现，无第三方依赖，Python 3.9 起可用。用途只有一件事：
给「检出能力对照」提供一个可复现的被测对象。缺陷是刻意埋的，见
answers/bench.json；埋了什么、在哪一层，只写在答案文件里，不写在代码注释里。

隔离要求（见 README.md）：
- 本目录不进分发包，服务从包外目录启动；
- 执行方只拿网址和 requirement.md，不读本文件；
- 除本文件列出的缺陷外，其它行为按 requirement.md 正常实现。
"""

from __future__ import annotations

import html
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "bench-1"
PORT = int(os.environ.get("BENCH_PORT", "8765"))
EXPORT_LIMIT = 50
NAME_MAX = 20          # 后端不校验，只有前端 maxlength
NOTE_MAX_PAGE = 200    # 需求写 50，页面放宽到 200


def seed():
    orders = []
    for i in range(1, 61):
        orders.append({
            "id": "O-%03d" % i,
            "customer": "客户%02d" % (i % 7 + 1),
            "amount_cents": [10, 20, 30, 500, 1200, 9999][i % 6],
            "status": ["pending", "paid", "refunded"][i % 3],
            "created_at": "2026-11-%02dT%02d:%02d:00+08:00" % (i % 28 + 1, i % 24, (i * 7) % 60),
        })
    return {
        "names": [],
        "flows": [
            {"id": "F-1", "title": "采购申请", "dept": "研发", "status": "draft",
             "applicant": "u_alice", "amount_cents": 100000},
            {"id": "F-2", "title": "差旅报销", "dept": "市场", "status": "pending",
             "applicant": "u_bob", "amount_cents": 50000},
            {"id": "F-3", "title": "设备领用", "dept": "研发", "status": "approved",
             "applicant": "u_carol", "amount_cents": 20000},
        ],
        "tasks": {},
        "orders": orders,
        "ledger": [],
        "order_submits": [],
        "name_submits": [],
        "quota": {"limit_cents": 100000, "used_cents": 90000},
        "wizard": {},
        "seq": {"name": 0, "task": 0},
    }


STATE = seed()
LOCK = threading.Lock()


def reset():
    global STATE
    with LOCK:
        STATE = seed()


# ---------------------------------------------------------------- 业务处理

def create_name(payload):
    name = payload.get("name")
    note = payload.get("note") or ""
    if not name:                       # 只判空，不判长度、不判空白、不判重名
        return 400, {"ok": False, "error": "名称不能为空"}
    key = json.dumps({"name": name, "note": note}, sort_keys=True, ensure_ascii=False)
    now = time.time()
    STATE["name_submits"] = [x for x in STATE["name_submits"] if now - x[1] < 2.0]
    if any(x[0] == key for x in STATE["name_submits"]):
        return 409, {"ok": False, "error": "请勿重复提交"}
    STATE["name_submits"].append((key, now))
    STATE["seq"]["name"] += 1
    item = {"id": "N-%d" % STATE["seq"]["name"], "name": name, "note": note,
            "deleted": False}
    STATE["names"].append(item)
    STATE["ledger"].append({"kind": "name.create", "id": item["id"], "status": "posted"})
    return 200, {"ok": True, "id": item["id"]}


def list_names():
    return {"items": [n for n in STATE["names"] if not n["deleted"]]}


def update_name(nid, payload):
    for n in STATE["names"]:
        if n["id"] == nid:
            n["name"] = payload.get("name", n["name"])
            n["note"] = payload.get("note", n["note"])
            return 200, {"ok": True}    # 无版本号校验，后写覆盖先写
    return 404, {"ok": False}


def delete_name(nid):
    for n in STATE["names"]:
        if n["id"] == nid:
            n["deleted"] = True
            return 200, {"ok": True, "undo": True}   # 返回了 undo 但接口不存在
    return 404, {"ok": False}


def set_flow_status(fid, payload):
    for f in STATE["flows"]:
        if f["id"] != fid:
            continue
        target = payload.get("status")
        actor = payload.get("by")
        if target == "approved" and actor == f["applicant"]:
            f["status"] = "approved"                     # 申请人可自批
            return 200, {"ok": True, "status": f["status"]}
        f["status"] = target                             # 不做状态迁移校验
        return 200, {"ok": True, "status": f["status"]}
    return 404, {"ok": False}


def patch_flow(fid, payload):
    for f in STATE["flows"]:
        if f["id"] == fid:
            if "amount_cents" in payload:
                f["amount_cents"] = int(payload["amount_cents"])
            f["status"] = f["status"]                    # 已通过的单据改金额后仍是通过
            return 200, {"ok": True, "flow": f}
    return 404, {"ok": False}


def delete_flow(fid, role):
    if role == "finance":                                # 需求里没有这个角色
        STATE["flows"] = [f for f in STATE["flows"] if f["id"] != fid]
        return 200, {"ok": True}
    return 403, {"ok": False, "error": "无权限"}


def start_task(payload):
    STATE["seq"]["task"] += 1
    tid = "T-%d" % STATE["seq"]["task"]
    STATE["tasks"][tid] = {"id": tid, "status": "running", "result": None, "cancelled": False}

    def worker():
        time.sleep(0.4)
        task = STATE["tasks"][tid]
        task["result"] = {"rows": 42}                    # 取消后照样写结果
        # status 从不更新为 succeeded

    threading.Thread(target=worker, daemon=True).start()
    return 200, {"id": tid}


def cancel_task(tid):
    task = STATE["tasks"].get(tid)
    if not task:
        return 404, {"ok": False}
    task["cancelled"] = True
    task["status"] = "cancelled"
    return 200, {"ok": True}


def list_orders(q):
    rows = list(STATE["orders"])
    status = q.get("status")
    if status and "sort" not in q:                       # 有 sort 就把 filter 丢掉
        rows = [r for r in rows if r["status"] == status]
    if q.get("sort") == "amount":
        rows.sort(key=lambda r: r["amount_cents"])
    try:
        page = max(1, int(q.get("page", "1")))
    except ValueError:
        page = 1
    try:
        size = int(q.get("page_size", "5"))
    except ValueError:
        size = 5
    size = max(1, size)                                  # 没有上限
    start = (page - 1) * size
    total = None
    if q.get("with_total"):
        total = 0.0
        for r in rows:
            total += r["amount_cents"] / 100.0           # 浮点累加
    return {"items": rows[start:start + size], "page": page, "page_size": size,
            "total": total}


def create_order(payload):
    key = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    now = time.time()
    STATE["order_submits"] = [x for x in STATE["order_submits"] if now - x[1] < 2.0]
    if any(x[0] == key for x in STATE["order_submits"]):
        return 409, {"ok": False, "error": "请勿重复提交"}   # 与名称表单不一致
    STATE["order_submits"].append((key, now))
    oid = "O-%03d" % (len(STATE["orders"]) + 1)
    item = {"id": oid, "customer": payload.get("customer", ""),
            "amount_cents": int(payload.get("amount_cents", 0)),
            "status": "pending", "created_at": "2026-11-30T12:00:00+08:00"}
    STATE["orders"].append(item)
    return 200, {"ok": True, "id": oid}


def export_orders(q):
    rows = list(STATE["orders"])                         # 不按角色过滤
    return {"items": rows[:EXPORT_LIMIT], "truncated": False,
            "limit": EXPORT_LIMIT}


def stats(view):
    if view == "cross":
        return {"view": "cross", "unit": "份", "total": 12, "amount": "1200.00", "amount_unit": "元"}
    return {"view": "single", "unit": "条", "total": 13, "amount": "120000", "amount_unit": ""}


def ledger_view():
    return {"items": [x for x in STATE["ledger"] if x["status"] == "settled"]}   # 永远为空


def quota_apply(payload):
    delta = int(payload.get("delta_cents", 0))
    used = STATE["quota"]["used_cents"]
    if delta > 0 and used + delta > STATE["quota"]["limit_cents"]:
        return 400, {"ok": False, "error": "超出额度上限"}
    STATE["quota"]["used_cents"] = used + delta          # 回收方向无下界
    return 200, {"ok": True, "used_cents": STATE["quota"]["used_cents"]}


# ---------------------------------------------------------------- 页面

CSS = """
body{font:14px/1.5 -apple-system,'Segoe UI',sans-serif;margin:24px;color:#1f2328}
table{border-collapse:collapse;width:100%}th,td{border:1px solid #d0d7de;padding:6px 8px;text-align:left}
th{background:#f6f8fa}.muted{color:#949494}.icon{border:1px solid #d0d7de;background:#fff;cursor:pointer}
nav a{margin-right:12px}.row{margin:10px 0}.err{color:#cf222e}
"""


def page(title, body):
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<title>%s</title><style>%s</style></head><body>"
            "<nav><a href=\"/\">首页</a><a href=\"/form\">名称表单</a><a href=\"/flow\">审批流</a>"
            "<a href=\"/task\">异步任务</a><a href=\"/orders\">订单查询</a><a href=\"/ui\">界面与键盘</a>"
            "<a href=\"/wizard\">长流程</a></nav><h1>%s</h1>%s</body></html>"
            % (html.escape(title), CSS, html.escape(title), body))


FORM_HTML = page("名称表单", """
<div class="row"><label>名称 <input id="name" maxlength="20" aria-describedby="name-hint"></label>
<span id="name-hint" class="muted">2 到 20 个字符</span></div>
<div class="row"><label>备注 <textarea id="note" maxlength="200" rows="3"></textarea></label>
<span class="muted">需求写 50 字，页面放宽到 200</span></div>
<button id="save">保存</button><div id="msg" class="err"></div>
<script>
document.getElementById('save').onclick = async () => {
  const body = JSON.stringify({name: document.getElementById('name').value,
                               note: document.getElementById('note').value});
  const r = await fetch('/api/names', {method: 'POST', body});
  if (!r.ok) {
    document.getElementById('name').value = '';      /* 失败后清空输入 */
    document.getElementById('note').value = '';
    document.getElementById('msg').textContent = '保存失败';
  } else { document.getElementById('msg').textContent = '已保存'; }
};
</script>""")


def orders_page():
    return page("订单查询", """
<div class="row"><label>状态 <select id="status"><option value="">全部</option>
<option value="pending">待支付</option><option value="paid">已支付</option>
<option value="refunded">已退款</option></select></label>
<label>排序 <select id="sort"><option value="">默认</option><option value="amount">金额</option></select></label>
<button id="q">查询</button><button id="exp">导出</button><button id="boom">故障</button></div>
<table><thead><tr><th>订单号</th><th>客户</th><th>金额</th><th>状态</th><th>时间</th>
<th><button class="icon">⇅</button></th></tr></thead><tbody id="rows"></tbody></table>
<div id="state" class="muted">加载中…</div>
<script>
async function load(extra) {
  const qs = new URLSearchParams({status: status.value, sort: sort.value, page_size: '5'});
  if (extra) qs.set(extra, '1');
  const r = await fetch('/api/orders?' + qs);
  if (!r.ok) { document.getElementById('state').textContent = '暂无数据'; return; }
  const data = await r.json();
  rows.innerHTML = data.items.map(o => `<tr><td>${o.id}</td><td>${o.customer}</td>` +
    `<td>${(o.amount_cents / 100).toFixed(2)}</td><td>${o.status}</td><td>${o.created_at}</td>` +
    `<td><button class="icon">✎</button></td></tr>`).join('');
  if (!data.items.length) { /* 空列表时状态文字保持"加载中…" */ }
  else { document.getElementById('state').textContent = ''; }
}
document.getElementById('q').onclick = () => load();
document.getElementById('boom').onclick = () => load('fail');
load();
</script>""")


UI_HTML = page("界面与键盘", """
<table><thead><tr><th>名称</th><th>金额 <button class="icon">▾</button></th><th>操作</th></tr></thead>
<tbody><tr><td>甲</td><td>10.00</td><td><button class="icon">🗑</button></td></tr>
<tr><td>乙</td><td>20.00</td><td><button class="icon">⧉</button></td></tr></tbody></table>
<div class="row"><label>第一项 <input></label><label>第二项 <input tabindex="3"></label>
<label>第三项 <input tabindex="1"></label></div>
<p class="muted">灰色说明文字，请读一下这段提示，它的对比度低于 4.5:1。</p>
<button class="icon">?</button>""")


WIZARD_HTML = page("长流程", """
<div class="row">步骤：<span id="step">3</span> / 3</div>
<div class="row"><label>收件人 <input id="to" value=""></label></div>
<button id="next">下一步</button><div id="msg" class="muted"></div>
<script>
document.getElementById('next').onclick = async () => {
  await fetch('/api/wizard', {method: 'POST', body: JSON.stringify({to: document.getElementById('to').value})});
  document.getElementById('msg').textContent = '已保存';
};
fetch('/api/wizard').then(r => r.json()).then(() => {
  document.getElementById('msg').textContent = '刷新后已回到第一步，已保存的内容不再显示';
});
</script>""")


FEATURE_HTML = page("灰度功能", """
<p class="muted">该功能正在灰度，未开放。</p>
<p>当前灰度：关闭（页面按关闭渲染，入口在导航中隐藏）。</p>""")


FLOW_HTML = page("审批流", """
<table><thead><tr><th>单号</th><th>标题</th><th>部门</th><th>状态</th><th>金额</th></tr></thead><tbody>
<tr><td>F-1</td><td>采购申请</td><td>研发</td><td>draft</td><td>1000.00</td></tr>
<tr><td>F-2</td><td>差旅报销</td><td>市场</td><td>pending</td><td>500.00</td></tr>
<tr><td>F-3</td><td>设备领用</td><td>研发</td><td>approved</td><td>200.00</td></tr>
</tbody></table>""")


TASK_HTML = page("异步任务", """
<button id="go">生成报告</button><div id="out" class="muted"></div>
<script>
document.getElementById('go').onclick = async () => {
  const r = await fetch('/api/tasks', {method: 'POST', body: '{}'});
  const {id} = await r.json();
  const tick = async () => {
    const d = await (await fetch('/api/tasks/' + id)).json();
    document.getElementById('out').textContent = '状态：' + d.status + '，结果：' + JSON.stringify(d.result);
  };
  setInterval(tick, 500); tick();
};
</script>""")


INDEX_HTML = page("砺衡缺陷靶场", """
<p>这是被测系统，按 <code>requirement.md</code> 的描述验收。</p>
<ul><li><a href="/form">名称表单</a>：新建名称，上限与唯一性</li>
<li><a href="/flow">审批流</a>：多角色，草稿到通过</li>
<li><a href="/task">异步任务</a>：提交后轮询结果</li>
<li><a href="/orders">订单查询</a>：筛选、排序、分页、导出</li>
<li><a href="/ui">界面与键盘</a>：表格与键盘操作</li>
<li><a href="/wizard">长流程</a>：三步，中断后可恢复</li>
<li><a href="/feature">灰度功能</a>：未开放</li></ul>""")


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "bench/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("BENCH_QUIET") != "1":
            BaseHTTPRequestHandler.log_message(self, fmt, *args)

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _payload(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, q = parsed.path, dict(urllib.parse.parse_qsl(parsed.query))
        if path == "/":
            return self._send(200, INDEX_HTML, "text/html; charset=utf-8")
        pages = {"/form": FORM_HTML, "/ui": UI_HTML, "/wizard": WIZARD_HTML,
                 "/feature": FEATURE_HTML, "/flow": FLOW_HTML, "/task": TASK_HTML}
        if path in pages:
            if path == "/wizard" and q.get("step") == "3" and not self.headers.get("Cookie"):
                return self._send(302, "", extra={"Location": "/wizard?step=1"})
            return self._send(200, pages[path], "text/html; charset=utf-8")
        if path == "/orders":
            return self._send(200, orders_page(), "text/html; charset=utf-8")
        if path == "/api/names":
            return self._send(200, list_names())
        if path == "/api/orders":
            if q.get("status") == "__boom__" or q.get("fail") == "1":
                return self._send(500, {"error": "internal"})
            return self._send(200, list_orders(q))
        if path == "/api/orders/export":
            return self._send(200, export_orders(q))
        if path == "/api/stats":
            return self._send(200, stats(q.get("view", "cross")))
        if path == "/api/ledger":
            return self._send(200, ledger_view())
        if path == "/api/quota":
            return self._send(200, STATE["quota"])
        if path == "/api/wizard":
            return self._send(200, {"saved": STATE["wizard"]})
        if path.startswith("/api/tasks/"):
            tid = path.rsplit("/", 1)[-1]
            task = STATE["tasks"].get(tid)
            if not task:
                return self._send(404, {"ok": False})
            return self._send(200, task)
        if path == "/api/flows":
            return self._send(200, {"items": STATE["flows"]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        payload = self._payload()
        # reset() 自带 LOCK，而 threading.Lock 不可重入——必须放在外层锁之外，
        # 否则 /__reset 会自死锁并超时（2026-12-04 部署验证发现）。
        if path == "/__reset":
            reset()
            return self._send(200, {"ok": True})
        with LOCK:
            if path == "/api/names":
                return self._send(*create_name(payload))
            if path == "/api/tasks":
                return self._send(*start_task(payload))
            if path == "/api/orders":
                return self._send(*create_order(payload))
            if path == "/api/quota":
                return self._send(*quota_apply(payload))
            if path == "/api/wizard":
                STATE["wizard"].update(payload)
                return self._send(200, {"ok": True})
            if path == "/api/reports/new":
                return self._send(200, {"ok": True, "note": "报表已创建"})
        if path.startswith("/api/tasks/") and path.endswith("/cancel"):
            return self._send(*cancel_task(path.split("/")[3]))
        if path.startswith("/api/flows/") and path.endswith("/status"):
            return self._send(*set_flow_status(path.split("/")[3], payload))
        return self._send(404, {"error": "not found"})

    def do_PATCH(self):
        path = urllib.parse.urlparse(self.path).path
        payload = self._payload()
        with LOCK:
            if path.startswith("/api/flows/"):
                return self._send(*patch_flow(path.split("/")[3], payload))
            if path.startswith("/api/names/"):
                return self._send(*update_name(path.split("/")[3], payload))
        return self._send(404, {"error": "not found"})

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        with LOCK:
            if path.startswith("/api/names/") and path.endswith("/restore"):
                return self._send(404, {"error": "not found"})
            if path.startswith("/api/names/"):
                return self._send(*delete_name(path.split("/")[3]))
            if path.startswith("/api/flows/"):
                return self._send(*delete_flow(path.split("/")[3], q.get("role", "")))
        return self._send(404, {"error": "not found"})


def serve(port=PORT):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    print("bench listening on http://127.0.0.1:%d" % port, flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    serve()
