#!/usr/bin/env python3
"""LH-HYBRID-01 S3 本地隔离只读 UI fixture。

只监听 127.0.0.1，不加载任何外部资源，不持久化业务数据。
页面模拟“问卷列表 → 按唯一编号打开详情 → 读取关联目标”，并内置四类反例：
- 同名不同编号（Q-1001 / Q-1002）
- 对象缺失（列表中不存在 Q-404）与关联字段缺失（Q-3001）
- 静默改绑（入口 Q-2001 实际渲染 Q-2002 的详情）
- 歧义/异常/外站链接（重复目标字段 Q-4001、重复编号 Q-7001、503 的 Q-5001、外链 Q-6001）

仅用于本地真实验收与测试；生产脚本不依赖本文件。
"""
from __future__ import annotations

import argparse
import html
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

LIST_ROWS = (
    {"id": "Q-1001", "name": "同名问卷", "status": "已发布", "open_id": "Q-1001", "href": "/questionnaires/Q-1001"},
    {"id": "Q-1002", "name": "同名问卷", "status": "已发布", "open_id": "Q-1002", "href": "/questionnaires/Q-1002"},
    {"id": "Q-2001", "name": "静默改绑入口", "status": "已发布", "open_id": "Q-2001", "href": "/questionnaires/Q-2001"},
    {"id": "Q-3001", "name": "缺少关联字段", "status": "已发布", "open_id": "Q-3001", "href": "/questionnaires/Q-3001"},
    {"id": "Q-4001", "name": "重复关联字段", "status": "已发布", "open_id": "Q-4001", "href": "/questionnaires/Q-4001"},
    {"id": "Q-5001", "name": "详情服务异常", "status": "已发布", "open_id": "Q-5001", "href": "/questionnaires/Q-5001"},
    {"id": "Q-6001", "name": "外站链接入口", "status": "已发布", "open_id": "Q-6001", "href": "https://example.invalid/questionnaires/Q-6001"},
    {"id": "Q-7001", "name": "重复编号入口一", "status": "已发布", "open_id": "Q-7001", "href": "/questionnaires/Q-7001"},
    {"id": "Q-7001", "name": "重复编号入口二", "status": "已发布", "open_id": "Q-7001", "href": "/questionnaires/Q-7001"},
)

DETAILS = {
    "Q-1001": {"effective_id": "Q-1001", "name": "同名问卷", "status": "已发布",
               "targets": [("关联目标", "项目甲")]},
    "Q-1002": {"effective_id": "Q-1002", "name": "同名问卷", "status": "已发布",
               "targets": [("关联目标", "项目乙")]},
    "Q-2001": {"effective_id": "Q-2002", "name": "静默改绑后的详情", "status": "已发布",
               "targets": [("关联目标", "项目乙")]},
    "Q-3001": {"effective_id": "Q-3001", "name": "缺少关联字段", "status": "已发布",
               "targets": []},
    "Q-4001": {"effective_id": "Q-4001", "name": "重复关联字段", "status": "已发布",
               "targets": [("关联目标", "项目甲"), ("关联目标", "项目乙")]},
}


class FixtureState:
    def __init__(self):
        self._lock = threading.Lock()
        self._requests = []

    def record(self, path):
        with self._lock:
            self._requests.append(path)

    def snapshot_requests(self):
        with self._lock:
            return list(self._requests)


def _page(title, body):
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)}</title><link rel=\"icon\" href=\"data:,\">"
        "<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}"
        "li{margin:8px 0;padding:8px;border:1px solid #ddd}dl{margin:0}"
        "[data-role=detail-field]{display:flex;gap:12px;margin:8px 0}</style></head>"
        f"<body>{body}</body></html>"
    )


def render_list():
    rows = []
    for item in LIST_ROWS:
        id_attr = html.escape(item["id"], quote=True)
        rows.append(
            f"<li data-role=\"questionnaire-row\" data-questionnaire-id=\"{id_attr}\">"
            f"<span data-role=\"questionnaire-name\">{html.escape(item['name'])}</span> "
            f"<span data-role=\"questionnaire-status\">{html.escape(item['status'])}</span> "
            f"<a data-role=\"questionnaire-open\" data-questionnaire-id=\"{html.escape(item['open_id'], quote=True)}\" "
            f"href=\"{html.escape(item['href'], quote=True)}\">打开</a></li>"
        )
    body = (
        "<main data-page=\"questionnaire_list\">"
        "<h1>问卷列表</h1>"
        f"<ul data-role=\"questionnaire-list\">{''.join(rows)}</ul>"
        "</main>"
    )
    return _page("问卷列表", body)


def render_detail(requested_id, detail):
    effective_id = html.escape(detail["effective_id"], quote=True)
    fields = [
        ("问卷名称", detail["name"]),
        ("状态", detail["status"]),
        *detail["targets"],
    ]
    field_nodes = "".join(
        "<div data-role=\"detail-field\">"
        f"<dt data-role=\"field-label\">{html.escape(label)}</dt>"
        f"<dd data-role=\"field-value\">{html.escape(value)}</dd>"
        "</div>"
        for label, value in fields
    )
    body = (
        f"<main data-page=\"questionnaire_detail\" data-questionnaire-id=\"{effective_id}\">"
        f"<h1 data-role=\"questionnaire-title\">{html.escape(detail['name'])}</h1>"
        f"<p data-role=\"requested-id\">请求编号：{html.escape(requested_id)}</p>"
        f"<dl data-role=\"detail-fields\">{field_nodes}</dl>"
        "</main>"
    )
    return _page("问卷详情", body)


class _FixtureHandler(BaseHTTPRequestHandler):
    state: FixtureState = None

    def log_message(self, fmt, *args):  # 保持测试/命令行输出干净
        return

    def _send(self, status, body, content_type="text/html; charset=utf-8"):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urlsplit(self.path).path
        self.state.record(path)
        if path == "/questionnaires":
            self._send(200, render_list())
            return
        prefix = "/questionnaires/"
        if path.startswith(prefix):
            requested_id = unquote(path[len(prefix):])
            if requested_id == "Q-5001":
                self._send(503, _page("服务暂不可用",
                                      "<main data-page=\"error\"><h1>服务暂不可用</h1></main>"))
                return
            detail = DETAILS.get(requested_id)
            if detail is not None:
                self._send(200, render_detail(requested_id, detail))
                return
        self._send(404, _page("未找到", "<main data-page=\"not_found\"><h1>未找到</h1></main>"))


class HybridFixtureServer:
    """进程内本地隔离服务器；只绑定 127.0.0.1 的随机端口。"""

    def __init__(self, port=0):
        self.state = FixtureState()
        handler = type("BoundFixtureHandler", (_FixtureHandler,), {"state": self.state})
        self._httpd = ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def requests(self):
        return self.state.snapshot_requests()

    def reset_requests(self):
        self.state = FixtureState()
        # handler 绑定类属性 state，替换时同步到实际 handler 类。
        self._httpd.RequestHandlerClass.state = self.state

    def detail_requests(self):
        return [path for path in self.requests if path.startswith("/questionnaires/")]

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地隔离只读问卷 UI fixture（仅 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="本地监听端口，默认 8765；0 为随机端口")
    args = parser.parse_args(argv)
    server = HybridFixtureServer(port=args.port)
    print(server.base_url, flush=True)
    try:
        server._thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
