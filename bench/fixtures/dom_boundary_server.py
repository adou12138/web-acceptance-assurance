#!/usr/bin/env python3
"""DOM 边界探针专用的同源本地夹具。

只监听 127.0.0.1，默认由操作系统分配空闲端口；页面不加载外部资源。
状态仅保存在内存中，POST /__reset 清空真实点击记录。
"""

from __future__ import annotations

import argparse
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLICK_IDS = {
    "iframe-button",
    "shadow-button",
    "page-two-button",
    "dialog-confirm",
}

_CSP = (
    "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; frame-src 'self'; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'"
)

_FRAME = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>same-origin frame</title>
<style>body{font:14px sans-serif;margin:12px}button{padding:6px 10px}</style></head>
<body><p id="frame-title">同源 iframe 内部</p>
<button id="iframe-button" type="button">iframe 内按钮</button>
<output id="iframe-result">未点击</output>
<script>
document.getElementById('iframe-button').addEventListener('click', async function () {
  const output = document.getElementById('iframe-result');
  output.textContent = 'pending';
  try {
    const response = await fetch('/api/click', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: 'iframe-button'})
    });
    const data = await response.json();
    if (!response.ok || !data.accepted) throw new Error('click rejected');
    output.dataset.observed = 'iframe-button';
    output.textContent = 'observed:iframe-button';
  } catch (error) {
    output.textContent = 'error:' + error.message;
  }
});
</script></body></html>
"""

_HOME = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>DOM boundary fixture</title>
<style>
body{font:14px/1.6 sans-serif;margin:24px;max-width:900px;color:#202124}
section{border:1px solid #ccc;border-radius:8px;padding:14px;margin:14px 0}
button{padding:6px 10px;margin:4px}output{margin-left:8px}
dialog{border:1px solid #888;border-radius:8px;padding:20px;max-width:420px}
</style></head>
<body><h1>DOM 采集边界夹具</h1>
<section id="iframe-section"><h2>同源 iframe</h2>
<iframe id="same-origin-frame" title="same-origin frame" src="/frame"
        width="420" height="130"></iframe></section>
<section id="shadow-section"><h2>Open Shadow DOM</h2>
<div id="shadow-host"></div></section>
<section id="pagination-section"><h2>分页后出现的控件</h2>
<div id="page-one"><p>第 1 页：尚无第二页操作按钮。</p></div>
<button id="page-next" type="button">下一页</button>
<div id="page-two"></div><output id="page-result">未点击</output></section>
<section id="dialog-section"><h2>DOM dialog</h2>
<button id="open-dialog" type="button">打开 dialog</button>
<dialog id="boundary-dialog" aria-labelledby="dialog-title">
<h2 id="dialog-title">对话框内操作</h2>
<p>这是 DOM dialog，不是浏览器原生 alert/confirm。</p>
<button id="dialog-confirm" type="button">确认并记录</button>
<button id="dialog-close" type="button">关闭</button>
<output id="dialog-result">未点击</output></dialog></section>
<script>
const host = document.getElementById('shadow-host');
const root = host.attachShadow({mode: 'open'});
root.innerHTML = '<p>Shadow root 内部</p>' +
  '<button id="shadow-button" type="button">Shadow 内按钮</button>' +
  '<output id="shadow-result">未点击</output>';
root.getElementById('shadow-button').addEventListener('click', async function () {
  const output = root.getElementById('shadow-result');
  output.textContent = 'pending';
  try {
    const response = await fetch('/api/click', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: 'shadow-button'})
    });
    const data = await response.json();
    if (!response.ok || !data.accepted) throw new Error('click rejected');
    output.dataset.observed = 'shadow-button';
    output.textContent = 'observed:shadow-button';
  } catch (error) {
    output.textContent = 'error:' + error.message;
  }
});

document.getElementById('page-next').addEventListener('click', function () {
  setTimeout(function () {
    const button = document.createElement('button');
    button.id = 'page-two-button';
    button.type = 'button';
    button.textContent = '第二页才出现的按钮';
    document.getElementById('page-two').appendChild(button);
    button.addEventListener('click', async function () {
      const output = document.getElementById('page-result');
      output.textContent = 'pending';
      try {
        const response = await fetch('/api/click', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({id: 'page-two-button'})
        });
        const data = await response.json();
        if (!response.ok || !data.accepted) throw new Error('click rejected');
        output.dataset.observed = 'page-two-button';
        output.textContent = 'observed:page-two-button';
      } catch (error) {
        output.textContent = 'error:' + error.message;
      }
    });
  }, 120);
});

const dialog = document.getElementById('boundary-dialog');
document.getElementById('open-dialog').addEventListener('click', function () {
  dialog.showModal();
});
document.getElementById('dialog-confirm').addEventListener('click', async function () {
  const output = document.getElementById('dialog-result');
  output.textContent = 'pending';
  try {
    const response = await fetch('/api/click', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: 'dialog-confirm'})
    });
    const data = await response.json();
    if (!response.ok || !data.accepted) throw new Error('click rejected');
    output.dataset.observed = 'dialog-confirm';
    output.textContent = 'observed:dialog-confirm';
  } catch (error) {
    output.textContent = 'error:' + error.message;
  }
});
document.getElementById('dialog-close').addEventListener('click', function () {
  dialog.close();
});
</script></body></html>
"""


class BoundaryState:
    def __init__(self):
        self.lock = threading.Lock()
        self.clicks = []

    def reset(self):
        with self.lock:
            self.clicks.clear()

    def add_click(self, click_id):
        with self.lock:
            self.clicks.append(click_id)

    def snapshot(self):
        with self.lock:
            return {"clicks": list(self.clicks)}


class BoundaryHandler(BaseHTTPRequestHandler):
    server_version = "DOMBoundaryFixture/1"

    def log_message(self, _format, *_args):
        # 保持探针 stdout 只有 JSON；错误仍通过 HTTP 状态表达。
        return

    def _send(self, status, body, content_type):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload, ensure_ascii=False),
                   "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        path = urllib.parse.urlsplit(self.path).path
        if path == "/":
            self._send(200, _HOME, "text/html; charset=utf-8")
        elif path == "/frame":
            self._send(200, _FRAME, "text/html; charset=utf-8")
        elif path == "/__state":
            self._json(200, self.server.state.snapshot())
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        path = urllib.parse.urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "invalid content length"})
            return
        if length < 0 or length > 65536:
            self._json(413, {"error": "body too large"})
            return
        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"error": "invalid JSON"})
            return

        if path == "/__reset":
            self.server.state.reset()
            self._json(200, {"reset": True})
            return
        if path == "/api/click":
            click_id = payload.get("id") if isinstance(payload, dict) else None
            if click_id not in CLICK_IDS:
                self._json(400, {"accepted": False, "error": "unknown click id"})
                return
            self.server.state.add_click(click_id)
            self._json(200, {"accepted": True, "id": click_id})
            return
        self._json(404, {"error": "not found"})


class BoundaryHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, BoundaryHandler)
        self.state = BoundaryState()


def create_server(host="127.0.0.1", port=0):
    """创建服务；port=0 时由操作系统分配随机空闲端口。"""
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("只允许绑定回环地址")
    return BoundaryHTTPServer((host, port))


def is_loopback_base(base):
    parsed = urllib.parse.urlsplit(base)
    return (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}
            and parsed.port is not None and parsed.path in {"", "/"})


def main(argv=None):
    parser = argparse.ArgumentParser(description="DOM 边界本地夹具服务")
    parser.add_argument("--host", default="127.0.0.1",
                        choices=["127.0.0.1", "::1", "localhost"])
    parser.add_argument("--port", type=int, default=0,
                        help="默认 0：随机空闲端口")
    args = parser.parse_args(argv)
    httpd = create_server(args.host, args.port)
    host, port = httpd.server_address[:2]
    print(json.dumps({"base_url": "http://%s:%d" % (host, port)}, flush=True))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
