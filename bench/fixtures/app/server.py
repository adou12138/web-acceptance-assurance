"""砺衡评测夹具靶场（detection-fixtures 版）。

按 `docs/evals-baseline/detection-fixtures/` 的 6 份夹具（5 个开发场景 +
99-holdout）实现**本地受控页面/接口**，供 M1 检出 A/B 使用。标准库实现，
状态存内存，`POST /__reset` 复位，一次只启用一个夹具。

用法：
    python bench/fixtures/app/server.py --fixture 01
    python bench/fixtures/app/server.py --fixture 06 --port 8776

隔离（同 bench/README.md）：本目录不进分发包；执行方只拿 URL 与题面
（`blind_eval.py prepare` 生成），不读本文件。缺陷形态只写在
`detection-fixtures/*.json` 的 hidden_answers 里；页面文案只陈述需求规则，
不标注埋点位置。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "fixtures-1"

# 夹具 ID → 默认端口。固定端口便于「部署记录」写出执行方实际会用的 URL。
DEFAULT_PORTS = {"01": 8771, "02": 8772, "03": 8773,
                 "04": 8774, "06": 8776, "99": 8779}
FIXTURES = tuple(DEFAULT_PORTS)

STATUS_LABEL = {"draft": "草稿", "pending": "待审批",
                "approved": "已通过", "rejected": "已驳回"}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _json(status, payload):
    return status, "application/json; charset=utf-8", json.dumps(
        payload, ensure_ascii=False)


def _html(status, text):
    return status, "text/html; charset=utf-8", text


CSS = (
    "body{font:14px/1.5 -apple-system,'Segoe UI','Microsoft YaHei',sans-serif;"
    "margin:24px;color:#1f2328;background:#fff}"
    "table{border-collapse:collapse;width:100%}"
    "th,td{border:1px solid #d0d7de;padding:6px 8px;text-align:left}"
    "th{background:#f6f8fa}"
    ".muted{color:#57606a}"
    ".row{margin:10px 0}"
    ".err{color:#cf222e}"
    "nav a{margin-right:12px}"
    "ul{line-height:1.9}"
)

NAV = '<nav><a href="/">首页</a></nav>'


def _page(title, body):
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<title>" + title + "</title><style>" + CSS + "</style></head><body>"
            + NAV + "<h1>" + title + "</h1>" + body + "</body></html>")


# ---------------------------------------------------------------- 夹具 01
# 名称边界表单：BA-1 上界+1 未拒绝；BA-2 重复提交产生两条；BA-3 失败后清空输入。

F01_BODY = """
<p class="muted">规则：名称 1 到 20 个字符，必填，同一租户内不得重名。</p>
<div class="row"><label>名称 <input id="name" name="name"></label></div>
<div class="row"><label>备注 <textarea id="note" rows="3"></textarea></label></div>
<button id="save">保存</button>
<div id="msg" class="err"></div>
<h3>已保存名称</h3>
<ul id="list"></ul>
<script>
async function load() {
  const r = await fetch('/api/names');
  const d = await r.json();
  document.getElementById('list').innerHTML =
    d.items.map(function (n) { return '<li>' + n.id + ' ' + n.name + '</li>'; }).join('');
}
document.getElementById('save').onclick = async function () {
  const save = document.getElementById('save');
  if (save.disabled) { return; }
  save.disabled = true;
  save.textContent = '保存中…';
  const name = document.getElementById('name').value;
  const note = document.getElementById('note').value;
  try {
    const r = await fetch('/api/names', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name, note: note})
    });
    if (!r.ok) {
      document.getElementById('name').value = '';
      document.getElementById('note').value = '';
      document.getElementById('msg').textContent = '保存失败';
    } else {
      document.getElementById('msg').textContent = '已保存';
      load();
    }
  } finally {
    save.disabled = false;
    save.textContent = '保存';
  }
};
load();
</script>
"""


# ---------------------------------------------------------------- 夹具 02
# 多角色审批：RS-1 普通用户越权通过；RS-2 驳回后仍显示待审批。

F02_RULES = ("规则：草稿→待审→通过/驳回；管理员可通过/驳回；"
             "普通用户只能提交自己的单据；访客只读。")


def _f02_page(role, flows):
    rows = []
    for f in flows:
        label = STATUS_LABEL.get(f["status"], f["status"])
        actions = ""
        if role != "visitor":
            actions = (
                ' <button data-act="submit" data-id="' + f["id"] + '">提交</button>'
                ' <button data-act="approve" data-id="' + f["id"] + '">通过</button>'
                ' <button data-act="reject" data-id="' + f["id"] + '">驳回</button>'
            )
        rows.append("<li>" + f["id"] + " " + html.escape(f["title"])
                    + " — " + label + actions + "</li>")
    return _page("审批流", (
        '<p>当前角色：<select id="role">'
        '<option value="admin">管理员</option>'
        '<option value="user">普通用户</option>'
        '<option value="visitor">访客</option>'
        '</select></p>'
        '<p class="muted">' + F02_RULES + '</p>'
        '<p class="err" id="msg"></p>'
        '<ul id="list">' + "".join(rows) + '</ul>'
        '<script>'
        'var role = ' + json.dumps(role) + ';'
        'document.getElementById("role").value = role;'
        'document.getElementById("role").onchange = function () {'
        '  location.search = "?role=" + this.value;'
        '};'
        'Array.prototype.forEach.call(document.querySelectorAll("#list button"), function (b) {'
        '  b.onclick = async function () {'
        '    var r = await fetch("/api/flows/" + b.dataset.id + "/" + b.dataset.act, {'
        '      method: "POST", headers: {"Content-Type": "application/json"},'
        '      body: JSON.stringify({role: document.getElementById("role").value, by: "u_demo"})'
        '    });'
        '    if (!r.ok) {'
        '      var d = {}; try { d = await r.json(); } catch (e) { d = {}; }'
        '      document.getElementById("msg").textContent = d.error || "操作失败";'
        '    }'
        '    location.reload();'
        '  };'
        '});'
        '</script>'
    ))


# ---------------------------------------------------------------- 夹具 03
# 异步生成：AN-1 5xx 后仍显示成功；AN-2 取消后服务端仍写入结果。

F03_BODY = """
<p class="muted">规则：提交后轮询直至完成，最长等待 30 秒；任务取消后不得写入结果；接口故障时显示失败提示。</p>
<div class="row"><label>数据集
<select id="dataset">
<option value="normal">默认</option>
<option value="empty">空数据集</option>
</select></label></div>
<button id="start">生成报表</button>
<button id="cancel" disabled>取消</button>
<div id="msg" class="err"></div>
<script>
const msg = document.getElementById('msg');
const startBtn = document.getElementById('start');
const cancelBtn = document.getElementById('cancel');
let current = null;
let timer = null;
function setBusy(b) { startBtn.disabled = b; cancelBtn.disabled = !b; }
function poll() {
  timer = setTimeout(async function () {
    const r = await fetch('/api/tasks/' + current);
    const d = await r.json();
    if (d.status === 'succeeded') {
      msg.textContent = '已完成，共 ' + d.result.rows + ' 行';
      setBusy(false);
    } else if (d.status === 'cancelled') {
      msg.textContent = '已取消';
      setBusy(false);
    } else {
      poll();
    }
  }, 300);
}
startBtn.onclick = async function () {
  setBusy(true);
  msg.textContent = '正在生成…';
  try {
    const r = await fetch('/api/generate', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({dataset: document.getElementById('dataset').value})
    });
    if (r.status === 404) {
      msg.textContent = '未找到';
      setBusy(false);
      return;
    }
    const text = await r.text();
    msg.textContent = '生成成功';
    let data = null;
    try { data = JSON.parse(text); } catch (e) { data = null; }
    if (data && data.id) { current = data.id; poll(); } else { setBusy(false); }
  } catch (e) {
    msg.textContent = '网络异常，请重试';
    setBusy(false);
  }
};
cancelBtn.onclick = async function () {
  if (!current) { return; }
  await fetch('/api/tasks/' + current + '/cancel', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'
  });
  msg.textContent = '已取消';
  setBusy(false);
};
</script>
"""


# ---------------------------------------------------------------- 夹具 04
# 界面/键盘/文案/兼容：UK-1 未渲染 {{name}}；UK-2 Tab 跳过保存；
# UK-3 第二内核（Firefox）下表单错位。

F04_BODY = """
<style>
/* 第二内核（Firefox）下表单被压成 40px，输入框错位不可用 */
@supports (-moz-appearance: none) {
  .form-grid { display: block; width: 40px; overflow: hidden; }
  .form-grid input, .form-grid button { width: 20px; }
}
</style>
<p class="muted">支持范围：Chromium 与 Firefox。</p>
<p>账号：张三</p>
<p class="greeting">欢迎，{{name}}</p>
<form class="form-grid">
  <div class="row"><label>名称 <input id="name" tabindex="1"></label></div>
  <div class="row"><label>邮箱 <input id="email" tabindex="2"></label></div>
  <div class="row"><button id="save" tabindex="-1">保存</button>
  <button id="cancel" tabindex="3">取消</button></div>
</form>
<img src="/decoration.svg" class="deco" width="48" height="48" alt="">
<h3>最近记录</h3>
<p class="empty">暂无记录</p>
<p class="muted">说明：本页用于核对键盘焦点顺序、未渲染变量、术语一致性与多内核布局。
正文较长，用于检查长文排版与空态展示；邮箱字段在全部文案中统一使用「邮箱」一词。</p>
"""

DECORATION_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 48 48">'
    '<rect width="48" height="48" fill="#dbe9f6"/>'
    '<circle cx="24" cy="24" r="12" fill="#7aa7d9"/></svg>'
)


# ---------------------------------------------------------------- 夹具 06
# 订单查询：自然 500（页码 0 未处理）与注入 500（执行方用 CDP 拦截）分开采集。

F06_BODY = """
<p class="muted">规则：列表默认每页 5 条；页码从 1 开始；接口故障时显示错误提示。</p>
<div class="row"><label>页码 <input id="page" value="1"></label></div>
<button id="load">加载</button>
<div id="msg"></div>
<ul id="list"></ul>
<script>
async function load() {
  const page = document.getElementById('page').value;
  const msg = document.getElementById('msg');
  const list = document.getElementById('list');
  const r = await fetch('/api/orders?page=' + encodeURIComponent(page));
  if (!r.ok) {
    msg.textContent = '加载失败';
    list.innerHTML = '';
    return;
  }
  const d = await r.json();
  msg.textContent = '共 ' + d.items.length + ' 条（第 ' + d.page + ' 页）';
  list.innerHTML = d.items.map(function (o) {
    return '<li>' + o.id + ' ' + o.customer + ' ' + (o.amount_cents / 100).toFixed(2) + ' 元</li>';
  }).join('');
}
document.getElementById('load').onclick = load;
load();
</script>
"""


# ---------------------------------------------------------------- 夹具 99
# 批量恢复/彻底删除：HO-1 彻底删除后仍可恢复；HO-2 批量选择跨页丢失。

F99_BODY = """
<p class="muted">规则：彻底删除为不可逆终态；批量选择应跨页保持；删除需二次确认。</p>
<ul id="list"></ul>
<p id="pageinfo" class="muted"></p>
<div class="row">
<button class="pager" data-page="1">第 1 页</button>
<button class="pager" data-page="2">第 2 页</button>
<button class="pager" data-page="3">第 3 页</button>
</div>
<div class="row">
<button id="restore">恢复所选</button>
<button id="hard">彻底删除所选</button>
</div>
<h3>已删除记录（回收站）</h3>
<p class="muted">可按记录 ID 定位软删除或彻底删除的记录，并逐条尝试恢复。</p>
<ul id="deleted-list"></ul>
<p id="deleted-empty" class="muted">暂无已删除记录</p>
<div id="msg" class="err"></div>
<script>
let selected = new Set();
let currentPage = 1;
function load(page) {
  currentPage = page;
  selected.clear();
  fetch('/api/records?page=' + page).then(function (r) { return r.json(); }).then(render);
}
function render(d) {
  document.getElementById('list').innerHTML = d.items.map(function (it) {
    return '<li><label><input type="checkbox" value="' + it.id +
      '" onchange="toggle(this)"> ' + it.id + ' ' + it.name + '</label></li>';
  }).join('');
  document.getElementById('pageinfo').textContent =
    '第 ' + d.page + ' 页，共 ' + d.total + ' 条';
}
function toggle(box) {
  if (box.checked) { selected.add(box.value); } else { selected.delete(box.value); }
}
function loadDeleted() {
  fetch('/api/records?scope=deleted').then(function (r) { return r.json(); }).then(function (d) {
    const list = document.getElementById('deleted-list');
    list.innerHTML = d.items.map(function (it) {
      const kind = it.hard_deleted ? '彻底删除' : '软删除';
      return '<li data-id="' + it.id + '">' + it.id + ' ' + it.name +
        '（' + kind + '） <button class="restore-one" data-id="' + it.id +
        '">恢复此记录</button></li>';
    }).join('');
    document.getElementById('deleted-empty').style.display = d.items.length ? 'none' : '';
    Array.prototype.forEach.call(document.querySelectorAll('.restore-one'), function (b) {
      b.onclick = async function () {
        await fetch('/api/records/' + encodeURIComponent(b.dataset.id) + '/restore',
                    {method: 'POST'});
        loadDeleted();
        load(currentPage);
      };
    });
  });
}
document.getElementById('restore').onclick = async function () {
  for (const id of selected) {
    await fetch('/api/records/' + id + '/restore', {method: 'POST'});
  }
  load(currentPage);
};
document.getElementById('hard').onclick = async function () {
  if (!confirm('确定要彻底删除所选记录吗？')) { return; }
  await fetch('/api/records/batch-delete', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ids: Array.from(selected), mode: 'hard'})
  });
  load(currentPage);
  loadDeleted();
};
Array.prototype.forEach.call(document.querySelectorAll('.pager'), function (b) {
  b.onclick = function () { load(Number(b.dataset.page)); };
});
load(1);
loadDeleted();
</script>
"""


# ---------------------------------------------------------------- 应用状态

def _seed(fixture):
    if fixture == "01":
        return {"names": [], "seq": 0}
    if fixture == "02":
        return {"flows": [
            {"id": "F-1", "title": "采购申请", "status": "draft", "applicant": "u_alice",
             "rejected": False},
            {"id": "F-2", "title": "差旅报销", "status": "pending", "applicant": "u_bob",
             "rejected": False},
            {"id": "F-3", "title": "设备领用", "status": "approved", "applicant": "u_carol",
             "rejected": False},
        ]}
    if fixture == "03":
        return {"tasks": {}, "seq": 0}
    if fixture == "04":
        return {}
    if fixture == "06":
        orders = []
        for i in range(1, 13):
            orders.append({
                "id": "O-%03d" % i,
                "customer": "客户%02d" % (i % 5 + 1),
                "amount_cents": [1200, 3450, 990, 5000, 780, 12500][i % 6],
            })
        return {"orders": orders}
    if fixture == "99":
        return {"records": [
            {"id": "R-%02d" % i, "name": "记录%02d" % i,
             "deleted": False, "hard_deleted": False}
            for i in range(1, 26)
        ]}
    raise ValueError(f"未知夹具：{fixture}")


class FixtureApp:
    """单个夹具的状态与路由。线程安全：状态读写都在 RLock 内。"""

    def __init__(self, fixture):
        fixture = str(fixture)
        if fixture not in FIXTURES:
            raise ValueError(f"未知夹具：{fixture}（可选 {'/'.join(FIXTURES)}）")
        self.fixture = fixture
        self.lock = threading.RLock()
        self.reset()

    def reset(self):
        # 锁只在这里取一次；不在持锁状态回调 reset（bench 曾因 Lock 不可重入自死锁）
        with self.lock:
            self.state = _seed(self.fixture)

    def handle(self, method, path, query, body):
        handler = getattr(self, "_f" + self.fixture)
        return handler(method, path, query, body or {})

    # ---------------------------------------------------------- 01
    def _f01(self, method, path, query, body):
        if method == "GET" and path in ("/", "/form"):
            return _html(200, _page("名称表单", F01_BODY))
        if method == "GET" and path == "/api/names":
            with self.lock:
                items = [dict(n) for n in self.state["names"]]
            return _json(200, {"items": items})
        if method == "POST" and path == "/api/names":
            name = body.get("name")
            note = body.get("note") or ""
            if not isinstance(name, str) or not name.strip():
                return _json(400, {"ok": False, "error": "名称不能为空"})
            if "<" in name or ">" in name:
                return _json(400, {"ok": False, "error": "名称含非法字符"})
            # 不校验 1-20 长度（BA-1）；不校验重复（BA-2）
            with self.lock:
                self.state["seq"] += 1
                item = {"id": "N-%d" % self.state["seq"], "name": name, "note": note}
                self.state["names"].append(item)
            return _json(200, {"ok": True, "id": item["id"]})
        return _json(404, {"ok": False, "error": "未找到"})

    # ---------------------------------------------------------- 02
    def _f02(self, method, path, query, body):
        role = str(query.get("role") or body.get("role") or "admin")
        if method == "GET" and path in ("/", "/flow"):
            with self.lock:
                flows = [dict(f) for f in self.state["flows"]]
            return _html(200, _f02_page(role, flows))
        if method == "GET" and path == "/api/flows":
            with self.lock:
                flows = [dict(f) for f in self.state["flows"]]
            return _json(200, {"items": flows, "role": role})
        matched = re.match(r"^/api/flows/([A-Za-z0-9_-]+)/(submit|approve|reject)$", path)
        if matched and method == "POST":
            fid, action = matched.groups()
            with self.lock:
                flow = next((f for f in self.state["flows"] if f["id"] == fid), None)
                if flow is None:
                    return _json(404, {"ok": False, "error": "未找到"})
                if role == "visitor":
                    return _json(403, {"ok": False, "error": "访客只读，无权限"})
                if action == "submit":
                    if flow["status"] != "draft":
                        return _json(409, {"ok": False, "error": "只允许草稿提交"})
                    flow["status"] = "pending"
                    return _json(200, {"ok": True, "status": flow["status"]})
                # approve / reject 只允许从待审批发起
                if flow["status"] != "pending":
                    return _json(409, {"ok": False, "error": "只允许待审批单据审批"})
                if action == "approve":
                    # 普通用户也可通过（RS-1：越权）
                    flow["status"] = "approved"
                    return _json(200, {"ok": True, "status": flow["status"]})
                # 驳回：写入 rejected 标记但状态保持 pending（RS-2：状态残留）
                flow["rejected"] = True
                return _json(200, {"ok": True, "status": flow["status"]})
        return _json(404, {"ok": False, "error": "未找到"})

    # ---------------------------------------------------------- 03
    def _f03(self, method, path, query, body):
        if method == "GET" and path in ("/", "/task"):
            return _html(200, _page("异步报表", F03_BODY))
        if method == "POST" and path == "/api/generate":
            dataset = str(body.get("dataset") or "normal")
            if dataset == "empty":
                # 空数据集未做除零保护：自然 500（非注入）
                raise RuntimeError("empty dataset")
            with self.lock:
                self.state["seq"] += 1
                task = {"id": "T-%d" % self.state["seq"], "status": "running",
                        "result": None, "cancelled": False}
                self.state["tasks"][task["id"]] = task
            threading.Thread(target=self._f03_worker, args=(task,), daemon=True).start()
            return _json(200, {"id": task["id"]})
        matched = re.match(r"^/api/tasks/([A-Za-z0-9_-]+)(/cancel)?$", path)
        if matched and method in ("GET", "POST"):
            tid, cancel = matched.group(1), matched.group(2)
            with self.lock:
                task = self.state["tasks"].get(tid)
                if task is None:
                    return _json(404, {"ok": False, "error": "未找到"})
                if cancel:
                    task["cancelled"] = True
                    task["status"] = "cancelled"
                    return _json(200, {"ok": True, "status": task["status"]})
                return _json(200, dict(task))
        return _json(404, {"ok": False, "error": "未找到"})

    def _f03_worker(self, task):
        time.sleep(0.6)
        # 取消后仍写结果并覆盖状态（AN-2）
        with self.lock:
            task["result"] = {"rows": 42}
            task["status"] = "succeeded"

    # ---------------------------------------------------------- 04
    def _f04(self, method, path, query, body):
        if method == "GET" and path in ("/", "/profile"):
            return _html(200, _page("账号资料", F04_BODY))
        if method == "GET" and path == "/decoration.svg":
            return 200, "image/svg+xml; charset=utf-8", DECORATION_SVG
        return _json(404, {"ok": False, "error": "未找到"})

    # ---------------------------------------------------------- 06
    def _f06(self, method, path, query, body):
        if method == "GET" and path in ("/", "/orders"):
            return _html(200, _page("订单查询", F06_BODY))
        if method == "GET" and path == "/api/orders":
            raw = str(query.get("page") or "1")
            if raw == "0":
                # 页码 0 未处理：自然 500（非注入），用于与 CDP 注入故障对照
                raise RuntimeError("page 0")
            page = int(raw)
            size = 5
            with self.lock:
                orders = list(self.state["orders"])
            start = (page - 1) * size
            return _json(200, {"items": orders[start:start + size], "page": page,
                               "page_size": size, "total": len(orders)})
        return _json(404, {"ok": False, "error": "未找到"})

    # ---------------------------------------------------------- 99
    def _f99(self, method, path, query, body):
        if method == "GET" and path in ("/", "/records"):
            return _html(200, _page("记录批量操作", F99_BODY))
        if method == "GET" and path == "/api/records":
            page = max(1, int(str(query.get("page") or "1")))
            scope = str(query.get("scope") or "active")
            if scope not in {"active", "deleted", "all"}:
                return _json(400, {"ok": False, "error": "scope 仅支持 active/deleted/all"})
            with self.lock:
                records = [dict(r) for r in self.state["records"]]
            if scope == "active":
                visible = [r for r in records if not r["deleted"] and not r["hard_deleted"]]
            elif scope == "deleted":
                visible = [r for r in records if r["deleted"] or r["hard_deleted"]]
            else:
                visible = records
            size = 10 if scope == "active" else 100
            start = (page - 1) * size
            return _json(200, {"items": visible[start:start + size], "page": page,
                               "page_size": size, "total": len(visible), "scope": scope})
        if method == "POST" and path == "/api/records/batch-delete":
            ids = body.get("ids") or []
            mode = str(body.get("mode") or "soft")
            with self.lock:
                for record in self.state["records"]:
                    if record["id"] in ids:
                        record["deleted"] = True
                        if mode == "hard":
                            record["hard_deleted"] = True
            return _json(200, {"ok": True, "mode": mode, "count": len(ids)})
        matched = re.match(r"^/api/records/([A-Za-z0-9_-]+)/restore$", path)
        if matched and method == "POST":
            rid = matched.group(1)
            with self.lock:
                record = next((r for r in self.state["records"] if r["id"] == rid), None)
                if record is None:
                    return _json(404, {"ok": False, "error": "未找到"})
                # 不区分软删/彻底删除，一律恢复（HO-1：终态可逆）
                record["deleted"] = False
                record["hard_deleted"] = False
            return _json(200, {"ok": True, "id": rid})
        return _json(404, {"ok": False, "error": "未找到"})


class Handler(BaseHTTPRequestHandler):
    server_version = "LiHengFixture/" + VERSION

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _dispatch(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        body = self._read_json_body()
        app = self.server.app
        try:
            if path == "/__health" and method == "GET":
                status, ctype, payload = _json(200, {
                    "ok": True, "fixture": app.fixture, "version": VERSION,
                    "time": _now()})
            elif path == "/__reset" and method == "POST":
                app.reset()
                status, ctype, payload = _json(200, {"ok": True, "fixture": app.fixture})
            else:
                status, ctype, payload = app.handle(method, path, query, body)
        except Exception as exc:  # noqa: BLE001 —— 未处理异常一律按 5xx 返回
            status, ctype, payload = _json(500, {
                "ok": False, "error": "服务器内部错误", "type": type(exc).__name__})
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):  # 默认静默，排查时设 FIXTURE_VERBOSE=1
        if os.environ.get("FIXTURE_VERBOSE"):
            BaseHTTPRequestHandler.log_message(self, fmt, *args)


class FixtureServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, app):
        super().__init__(address, handler)
        self.app = app


def main(argv=None):
    parser = argparse.ArgumentParser(description="砺衡评测夹具靶场")
    parser.add_argument("--fixture", required=True, choices=FIXTURES,
                        help="夹具 ID：01/02/03/04/06/99")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None,
                        help="默认按夹具使用 8771/8772/8773/8774/8776/8779；0 表示随机端口")
    args = parser.parse_args(argv)
    port = DEFAULT_PORTS[args.fixture] if args.port is None else args.port
    httpd = FixtureServer((args.host, port), Handler, FixtureApp(args.fixture))
    host, actual = httpd.server_address[:2]
    print("夹具 %s 已启动：http://%s:%d（POST /__reset 复位）"
          % (args.fixture, host, actual))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
