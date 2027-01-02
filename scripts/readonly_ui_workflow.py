#!/usr/bin/env python3
"""首个可复用、参数化的只读 UI 工作流（LH-HYBRID-01 S3）。

边界：
- 仅支持已注册的只读页面/动作白名单；参数只有业务编号与字段标签，
  不接受资产里的任意 URL、脚本、选择器或通用点击；
- 默认只允许 loopback origin；其他 origin 必须由操作者显式列入 allowlist，
  且所有 off-origin 请求在浏览器上下文被直接 abort；
- 每一步派发前调用 execution_guard.before，阻断时零派发；动作后调用 record，
  timeout/未知只记录一次并转人工，不重试；
- 只读观察（纯 locator，不执行页面内脚本），保存白名单脱敏现场快照；
- 结果状态仅表示采集完成/阻断/转交，不判定需求 PASS/FAIL。

用法：
    python scripts/readonly_ui_workflow.py run \
        --base-url http://127.0.0.1:<port> \
        --questionnaire-id Q-1002 --target-label 关联目标 \
        --run-id RUN-1 --round-id ROUND-1 --out-dir <新目录>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evidence_window as ew  # noqa: E402
import execution_guard as guard  # noqa: E402
import run_cost as rc  # noqa: E402

SCHEMA = "hybrid-readonly-trace/1"
TOOL_VERSION = "1.0"
WORKFLOW_ID = "questionnaire_target_lookup"
STATUS_WORKFLOW_ID = "questionnaire_status_check"
STATUS_LABEL = "状态"
WORKFLOW_VERSION = "1"
SUPPORTED_WORKFLOWS = (WORKFLOW_ID, STATUS_WORKFLOW_ID)
GUARD_TARGET = WORKFLOW_ID
DEFAULT_BROWSER_CHANNEL = "local-playwright"
DEFAULT_TARGET_LABEL = "关联目标"
DEFAULT_TIMEOUT_MS = 5000

ROUTES = {
    "questionnaire_list": "/questionnaires",
    "questionnaire_detail": "/questionnaires/{questionnaire_id}",
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_STEP_DEFS = (
    {
        "step_id": "01-open-list",
        "action_kind": "navigation",
        "action": "open_questionnaire_list",
        "resource": "questionnaire_list",
        "page_state": "clean",
        "needs_object": False,
    },
    {
        "step_id": "02-locate-object",
        "action_kind": "readonly",
        "action": "read_questionnaire_list",
        "resource": "questionnaire_list",
        "page_state": None,
        "needs_object": True,
    },
    {
        "step_id": "03-open-detail",
        "action_kind": "navigation",
        "action": "open_questionnaire_detail",
        "resource": "questionnaire_detail",
        "page_state": "clean",
        "needs_object": True,
    },
    {
        "step_id": "04-read-linked-target",
        "action_kind": "readonly",
        "action": "read_questionnaire_detail",
        "resource": "linked_target",
        "page_state": None,
        "needs_object": True,
    },
)
ALLOWED_ACTIONS = tuple(item["action"] for item in _STEP_DEFS)
_STATUS_STEP_DEFS = _STEP_DEFS[:3] + (
    {
        "step_id": "04-read-status",
        "action_kind": "readonly",
        "action": "read_questionnaire_status",
        "resource": "status",
        "page_state": None,
        "needs_object": True,
    },
)
STATUS_ALLOWED_ACTIONS = tuple(item["action"] for item in _STATUS_STEP_DEFS)
_STEPS_BY_WORKFLOW = {
    WORKFLOW_ID: _STEP_DEFS,
    STATUS_WORKFLOW_ID: _STATUS_STEP_DEFS,
}
ACTIONS_BY_WORKFLOW = {
    WORKFLOW_ID: ALLOWED_ACTIONS,
    STATUS_WORKFLOW_ID: STATUS_ALLOWED_ACTIONS,
}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff ]{1,40}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
_SENSITIVE_VALUE_RE = re.compile(
    r"(?i)(password|passwd|pwd|密码|cookie|authorization|access_token|refresh_token|"
    r"csrf_token|xsrf_token|token|sessionid|session_id|jsessionid)\s*[:=：]\s*\S+"
)
_CREDENTIAL_URL_RE = re.compile(r"(?i)https?://[^/\s@]+:[^/\s@]+@")
_QUERY_URL_RE = re.compile(r"(?i)https?://[^\s]*\?[^\s]*")
_ANY_URL_RE = re.compile(r"(?i)https?://[^\s]+")
_FILE_URL_RE = re.compile(r"(?i)file://[^\s'\"<>]+")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\"<>]+")


class WorkflowInputError(ValueError):
    """输入/策略错误；CLI 统一返回退出码 2。"""


@dataclass(frozen=True)
class DriverConfig:
    base_url: str
    timeout_ms: int


def _sanitize_value_checked(value, max_len=300):
    """脱敏并返回 (文本, 状态)；状态明确记录是否发生清洗或截断，供证据无损性核对。"""
    if value is None:
        return None, {"cleaned": False, "truncated": False, "lossless": False}
    original = value if isinstance(value, str) else str(value)
    text = original.replace("\r", " ").replace("\n", " ").strip()
    text = _SENSITIVE_VALUE_RE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
    text = _CREDENTIAL_URL_RE.sub("https://[redacted]@", text)
    text = _QUERY_URL_RE.sub("[redacted-url-with-query]", text)
    text = _ANY_URL_RE.sub("[url]", text)
    text = _EMAIL_RE.sub("[redacted-email]", text)
    text = _PHONE_RE.sub("[redacted-phone]", text)
    text = re.sub(r"\s+", " ", text)
    truncated = len(text) > max_len
    if truncated:
        text = text[:max_len] + "…"
    cleaned = text != original
    return text, {"cleaned": cleaned, "truncated": truncated,
                  "lossless": (not cleaned) and (not truncated)}


def _sanitize_value(value, max_len=300):
    text, _status = _sanitize_value_checked(value, max_len=max_len)
    return text


def _sanitize_error(exc, max_len=180):
    text = _sanitize_value(str(exc), max_len=max_len)
    text = _FILE_URL_RE.sub("<local-path>", text)
    text = _WIN_PATH_RE.sub("<local-path>", text)
    return f"{type(exc).__name__}: {text}"


def _origin_from_url(url, *, field="URL"):
    if not isinstance(url, str) or not url.strip():
        raise WorkflowInputError(f"{field} 不能为空")
    raw = url.strip()
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise WorkflowInputError(f"{field} 非法：{exc}") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise WorkflowInputError(f"{field} 只允许 http/https：{raw!r}")
    if parts.username is not None or parts.password is not None:
        raise WorkflowInputError(f"{field} 不允许携带账号口令")
    if parts.query or parts.fragment:
        raise WorkflowInputError(f"{field} 不允许查询参数或片段")
    host = parts.hostname
    if not host:
        raise WorkflowInputError(f"{field} 缺少主机名")
    try:
        port = parts.port
    except ValueError:
        raise WorkflowInputError(f"{field} 端口非法") from None
    host = host.lower()
    host_display = f"[{host}]" if ":" in host else host
    netloc = host_display if port is None else f"{host_display}:{port}"
    return f"{scheme}://{netloc}", scheme, host


def validate_base_url(base_url, allowed_origins=None):
    """校验并规范化基准 origin；默认仅 loopback，显式 allowlist 才可扩展。"""
    normalized, scheme, host = _origin_from_url(base_url, field="base_url")
    try:
        path = urlsplit(str(base_url).strip()).path
    except ValueError:
        path = "/"
    if path not in ("", "/"):
        raise WorkflowInputError("base_url 只能是 origin，不允许附加路径")
    if allowed_origins is None:
        if host not in LOOPBACK_HOSTS:
            raise WorkflowInputError("未配置 origin allowlist 时只允许 loopback 地址")
    else:
        if isinstance(allowed_origins, str) or not isinstance(allowed_origins, (list, tuple)):
            raise WorkflowInputError("allowed_origins 必须是 origin 字符串数组")
        if not allowed_origins:
            raise WorkflowInputError("allowed_origins 不能为空数组")
        allowed = set()
        for index, item in enumerate(allowed_origins):
            origin, item_scheme, item_host = _origin_from_url(item, field=f"allowed_origins[{index}]")
            try:
                item_path = urlsplit(str(item).strip()).path
            except ValueError:
                item_path = "/"
            if item_path not in ("", "/"):
                raise WorkflowInputError(f"allowed_origins[{index}] 只能是 origin，不允许附加路径")
            if item_scheme != "https" and item_host not in LOOPBACK_HOSTS:
                raise WorkflowInputError(f"allowed_origins[{index}] 非 loopback 必须使用 https")
            allowed.add(origin)
        if normalized not in allowed:
            raise WorkflowInputError("base_url 不在显式 origin allowlist 内")
    if scheme != "https" and host not in LOOPBACK_HOSTS:
        raise WorkflowInputError("非 loopback 地址必须使用 https")
    return normalized


def validate_parameters(params, workflow_id=WORKFLOW_ID):
    """只接受白名单业务参数；拒绝任何 URL/代码/选择器/步骤注入。"""
    if workflow_id not in SUPPORTED_WORKFLOWS:
        raise WorkflowInputError(f"未知工作流：{workflow_id!r}")
    if not isinstance(params, dict):
        raise WorkflowInputError("parameters 必须是对象")
    if workflow_id == STATUS_WORKFLOW_ID:
        allowed_keys = {"questionnaire_id"}
    else:
        allowed_keys = {"questionnaire_id", "target_label"}
    extra = sorted(set(params) - allowed_keys)
    if extra:
        raise WorkflowInputError(f"不接受未授权参数：{extra}")
    qid = params.get("questionnaire_id")
    if not isinstance(qid, str) or not _ID_RE.fullmatch(qid.strip()):
        raise WorkflowInputError("questionnaire_id 必须是 2~40 位字母数字/下划线/连字符编号")
    if workflow_id == STATUS_WORKFLOW_ID:
        return {"questionnaire_id": qid.strip()}
    label = params.get("target_label", DEFAULT_TARGET_LABEL)
    if not isinstance(label, str) or not _LABEL_RE.fullmatch(label.strip()):
        raise WorkflowInputError("target_label 只允许中文/字母/数字/空格/下划线/连字符，最长 40 字符")
    return {"questionnaire_id": qid.strip(), "target_label": label.strip()}


def _validate_token(value, field):
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value.strip()):
        raise WorkflowInputError(f"{field} 必须是 1~40 位字母数字/点/下划线/连字符")
    return value.strip()


def _validate_timeout(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 200 <= value <= 60000:
        raise WorkflowInputError("timeout_ms 必须是 200~60000 的整数")
    return value


def _is_within(child, root):
    c = os.path.normcase(str(child))
    r = os.path.normcase(str(root))
    try:
        return os.path.commonpath([c, r]) == r
    except ValueError:
        return False


def _same_origin_href(href, base_origin):
    """只返回布尔与安全路径；不把任意外站主机/查询写入轨迹。"""
    if not isinstance(href, str) or not href.strip():
        return False, None, False
    try:
        parsed = urlsplit(href.strip())
    except ValueError:
        return False, None, True
    has_query = bool(parsed.query or parsed.fragment)
    if parsed.scheme or parsed.netloc:
        try:
            origin, _, _ = _origin_from_url(
                f"{parsed.scheme or 'http'}://{parsed.netloc}{parsed.path}"
                + (f"?{parsed.query}" if parsed.query else ""),
                field="href",
            )
        except WorkflowInputError:
            return False, None, has_query
        if origin != base_origin:
            return False, None, has_query
        return True, parsed.path, has_query
    if parsed.path.startswith("//"):
        return False, None, has_query
    return True, parsed.path, has_query


class PlaywrightDriver:
    """Playwright 只读适配器：空临时 context、无持久 profile、off-origin 请求直拒。"""

    def __init__(self, config):
        from playwright.sync_api import sync_playwright

        self._base_origin = config.base_url
        self._timeout_ms = config.timeout_ms
        self._off_origin_attempts = 0
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            self._context = self._browser.new_context(
                viewport={"width": 1024, "height": 768},
                locale="zh-CN",
            )
            self._context.route("**/*", self._handle_route)
            self._page = self._context.new_page()
            self._page.set_default_timeout(self._timeout_ms)
            self._page.set_default_navigation_timeout(self._timeout_ms)
        except Exception:
            self.close()
            raise

    def _handle_route(self, route, request):
        url = request.url
        parts = urlsplit(url)
        if parts.scheme in ("data", "blob", "about"):
            route.continue_()
            return
        try:
            if parts.scheme.lower() not in ("http", "https"):
                raise WorkflowInputError("非 http(s) 请求")
            host = (parts.hostname or "").lower()
            host_display = f"[{host}]" if ":" in host else host
            netloc = host_display if parts.port is None else f"{host_display}:{parts.port}"
            origin = f"{parts.scheme.lower()}://{netloc}"
        except Exception:
            origin = None
        if origin != self._base_origin:
            self._off_origin_attempts += 1
            route.abort()
        else:
            route.continue_()

    def open_list(self):
        route = ROUTES["questionnaire_list"]
        response = self._page.goto(
            self._base_origin + route,
            wait_until="domcontentloaded",
            timeout=self._timeout_ms,
        )
        return response.status if response is not None else None

    def open_detail(self, questionnaire_id):
        if not isinstance(questionnaire_id, str) or not _ID_RE.fullmatch(questionnaire_id):
            raise WorkflowInputError("内部详情编号非法")
        link = self._page.locator(
            f'[data-role="questionnaire-row"][data-questionnaire-id="{questionnaire_id}"] '
            f'[data-role="questionnaire-open"]'
        )
        with self._page.expect_navigation(wait_until="domcontentloaded", timeout=self._timeout_ms) as info:
            link.click(timeout=self._timeout_ms)
        response = info.value
        return response.status if response is not None else None

    def snapshot(self):
        page = self._page
        route = urlsplit(page.url).path
        marker_nodes = page.locator("[data-page]")
        page_marker = marker_nodes.first.get_attribute("data-page") if marker_nodes.count() else None
        id_nodes = page.locator("main[data-questionnaire-id]")
        object_id = id_nodes.first.get_attribute("data-questionnaire-id") if id_nodes.count() else None

        rows = []
        row_nodes = page.locator('[data-role="questionnaire-row"]')
        for index in range(row_nodes.count()):
            node = row_nodes.nth(index)
            row_id = node.get_attribute("data-questionnaire-id")
            name_node = node.locator('[data-role="questionnaire-name"]')
            status_node = node.locator('[data-role="questionnaire-status"]')
            link_node = node.locator('[data-role="questionnaire-open"]')
            open_id = None
            link_same_origin = False
            link_path = None
            link_has_query = False
            if link_node.count():
                link = link_node.first
                open_id = link.get_attribute("data-questionnaire-id")
                link_same_origin, link_path, link_has_query = _same_origin_href(
                    link.get_attribute("href") or "", self._base_origin
                )
            has_status_node = status_node.count() > 0
            raw_status = status_node.first.inner_text() if has_status_node else ""
            status_value, status_flags = _sanitize_value_checked(raw_status, 80)
            rows.append({
                "id": _sanitize_value(row_id, 80),
                "name": _sanitize_value(name_node.first.inner_text() if name_node.count() else "", 120),
                "status": status_value,
                "status_present": bool(has_status_node and status_value),
                "status_lossless": bool(status_flags["lossless"]) if has_status_node else False,
                "status_cleaned": bool(status_flags["cleaned"]) if has_status_node else False,
                "status_truncated": bool(status_flags["truncated"]) if has_status_node else False,
                "open_id": _sanitize_value(open_id, 80),
                "link_same_origin": bool(link_same_origin),
                "link_path": _sanitize_value(link_path, 120) if link_same_origin else None,
                "link_has_query": bool(link_has_query),
            })

        fields = []
        field_nodes = page.locator('[data-role="detail-field"]')
        for index in range(field_nodes.count()):
            node = field_nodes.nth(index)
            label_node = node.locator('[data-role="field-label"]')
            value_node = node.locator('[data-role="field-value"]')
            raw_value = value_node.first.inner_text() if value_node.count() else ""
            field_value, value_status = _sanitize_value_checked(raw_value, 300)
            fields.append({
                "label": _sanitize_value(label_node.first.inner_text() if label_node.count() else "", 80),
                "value": field_value,
                "value_lossless": value_status["lossless"],
                "value_cleaned": value_status["cleaned"],
                "value_truncated": value_status["truncated"],
            })
        return {
            "route": _sanitize_value(route, 160),
            "page_marker": _sanitize_value(page_marker, 80),
            "object_id": _sanitize_value(object_id, 80),
            "list_rows": rows,
            "detail_fields": fields,
        }

    def policy_summary(self):
        return {
            "off_origin_attempts_blocked": self._off_origin_attempts,
            "persistent_profile": False,
        }

    def close(self):
        for obj, method in (
            (self._context, "close"),
            (self._browser, "close"),
        ):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self._context = None
        self._browser = None
        self._page = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None


def _close_driver(driver):
    if driver is None:
        return
    close = getattr(driver, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _write_json(path, payload):
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _write_text_atomic(path, text)


def _write_text_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _list_lines(scene):
    lines = [
        f"page={scene.get('page_marker') or '-'}",
        f"route={scene.get('route') or '-'}",
    ]
    rows = scene.get("list_rows") or []
    for row in rows:
        lines.append(
            "row={id} | name={name} | status={status} | open_id={open_id} | "
            "link_path={path} | link_same_origin={same} | link_has_query={query}".format(
                id=row.get("id") or "-",
                name=row.get("name") or "-",
                status=row.get("status") or "-",
                open_id=row.get("open_id") or "-",
                path=row.get("link_path") or "-",
                same="true" if row.get("link_same_origin") else "false",
                query="true" if row.get("link_has_query") else "false",
            )
        )
    if not rows:
        lines.append("rows=0")
    return [_sanitize_value(line, 500) for line in lines]


def _detail_lines(scene, http_status=None):
    lines = [
        f"page={scene.get('page_marker') or '-'}",
        f"route={scene.get('route') or '-'}",
        f"object_id={scene.get('object_id') or '-'}",
    ]
    if http_status is not None:
        lines.append(f"http_status={http_status}")
    fields = scene.get("detail_fields") or []
    for field in fields:
        lines.append(f"field={field.get('label') or '-'}={field.get('value') or '-'}")
    if not fields:
        lines.append("fields=0")
    return [_sanitize_value(line, 500) for line in lines]


def _target_lines(scene, target_label, values):
    lines = [
        f"page={scene.get('page_marker') or '-'}",
        f"route={scene.get('route') or '-'}",
        f"object_id={scene.get('object_id') or '-'}",
        f"requested_label={target_label}",
        f"matched_field_count={len(values)}",
    ]
    for value in values:
        lines.append(f"field={target_label}={value or '-'}")
    out = []
    cleaned = False
    truncated = False
    for line in lines:
        text, status = _sanitize_value_checked(line, 500)
        out.append(text)
        cleaned = cleaned or status["cleaned"]
        truncated = truncated or status["truncated"]
    return out, {"cleaned": cleaned, "truncated": truncated,
                 "lossless": (not cleaned) and (not truncated)}


def _persist_observation(out_dir, run_id, step_id, lines, window_target):
    evidence_dir = out_dir / "evidence"
    windows_dir = out_dir / "windows"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    windows_dir.mkdir(parents=True, exist_ok=True)
    rel_name = f"{step_id}.txt"
    snapshot_rel = f"evidence/{rel_name}"
    snapshot_path = evidence_dir / rel_name
    snapshot_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    window = ew.build_window(
        str(evidence_dir), rel_name, targets=[window_target],
        context_lines=0, max_lines=40, max_bytes=8192,
    )
    window_rel = f"windows/{step_id}.json"
    _write_json(out_dir / window_rel, window)
    cost_record = ew.build_cost_record(
        window, run_id=run_id, record_id=f"{run_id}-{step_id}",
        phase="execute", activity="formal_execution",
    )
    ew.append_cost_record(out_dir / "cost-records.jsonl", cost_record)
    line_range = None
    if window.get("start_line") is not None:
        line_range = [window["start_line"], window["end_line"]]
    return {
        "snapshot_ref": snapshot_rel,
        "window_ref": window_rel,
        "snapshot_sha256": window["snapshot"]["sha256"],
        "input_bytes": window["snapshot"]["input_bytes"],
        "output_bytes": window["output_bytes"],
        "line_range": line_range,
        "lines_delivered": window["lines_delivered"],
        "coverage": window["coverage"]["status"],
        "targets": [
            {"target": item["target"], "status": item["status"], "match_count": item["match_count"]}
            for item in window["targets"]
        ],
        "needs_expand": window["needs_expand"],
    }


def _page_matches(scene, marker, route):
    return scene.get("page_marker") == marker and scene.get("route") == route


def _list_status_observation(row):
    raw_status = row.get("status")
    flag = row.get("status_present")
    present = (bool(flag) if flag is not None else bool(raw_status)) and bool(raw_status)
    return {
        "list_status": raw_status if present else None,
        "list_status_present": bool(present),
        "list_status_lossless": row.get("status_lossless"),
        "list_status_cleaned": row.get("status_cleaned"),
        "list_status_truncated": row.get("status_truncated"),
    }


def _validate_status_read(payload, params):
    """状态核对第 4 步：只读详情页“状态”字段，缺失/重复/空白不伪造状态。"""
    qid = params["questionnaire_id"]
    label = STATUS_LABEL
    scene = payload.get("scene") or {}
    detail_route = ROUTES["questionnaire_detail"].format(questionnaire_id=qid)
    field_target = f"field={label}="
    if not _page_matches(scene, "questionnaire_detail", detail_route):
        actual = {"page_marker": scene.get("page_marker"), "route": scene.get("route"),
                  "object_id": scene.get("object_id"), "status_label": label,
                  "match_count": 0, "values": []}
        expected = {"page_marker": "questionnaire_detail", "route": detail_route,
                    "object_id": qid, "status_label": label, "match_count": 1}
        return {"ok": False, "outcome": "error", "reason_code": "unexpected_page",
                "message": "读取状态前发现详情页已偏离已知页面", "actual": actual,
                "expected": expected, "lines": _target_lines(scene, label, [])[0],
                "window_target": field_target}
    if scene.get("object_id") != qid:
        actual = {"page_marker": scene.get("page_marker"), "route": scene.get("route"),
                  "object_id": scene.get("object_id"), "status_label": label,
                  "match_count": 0, "values": []}
        expected = {"page_marker": "questionnaire_detail", "route": detail_route,
                    "object_id": qid, "status_label": label, "match_count": 1}
        return {"ok": False, "outcome": "error", "reason_code": "object_rebind_detected",
                "message": f"读取状态前对象绑定变化：请求 {qid}，实际 {scene.get('object_id')}",
                "actual": actual, "expected": expected,
                "lines": _target_lines(scene, label, [])[0], "window_target": field_target}
    fields = scene.get("detail_fields") or []
    matched_fields = [field for field in fields if field.get("label") == label]
    values = [field.get("value") or "" for field in matched_fields]
    actual = {
        "page_marker": scene.get("page_marker"),
        "route": scene.get("route"),
        "object_id": scene.get("object_id"),
        "status_label": label,
        "match_count": len(values),
        "values": values,
    }
    expected = {"page_marker": "questionnaire_detail", "route": detail_route,
                "object_id": qid, "status_label": label, "match_count": 1}
    lines, line_status = _target_lines(scene, label, values)
    if not values:
        return {"ok": False, "outcome": "empty", "reason_code": "status_missing",
                "message": f"详情页未找到状态字段“{label}”，不凭空生成状态",
                "actual": actual, "expected": expected, "lines": lines,
                "window_target": field_target}
    if len(values) > 1:
        return {"ok": False, "outcome": "error", "reason_code": "status_ambiguous",
                "message": f"详情页存在 {len(values)} 个“{label}”字段，无法唯一读取状态",
                "actual": actual, "expected": expected, "lines": lines,
                "window_target": field_target}
    value = values[0]
    if not value:
        return {"ok": False, "outcome": "empty", "reason_code": "status_missing",
                "message": f"状态字段“{label}”为空白，不凭空生成状态", "actual": actual,
                "expected": expected, "lines": lines, "window_target": field_target}
    value_flags = [field.get("value_lossless") for field in matched_fields]
    if any(flag is False for flag in value_flags):
        driver_lossless = False
    elif value_flags and all(flag is True for flag in value_flags):
        driver_lossless = True
    else:
        driver_lossless = None
    observation = {
        "kind": "questionnaire_status",
        "object_id": scene.get("object_id"),
        "field_label": label,
        "match_count": len(values),
        "unique_value": value,
        "values": list(values),
        "driver_value_lossless": driver_lossless,
        "evidence_line_cleaned": bool(line_status["cleaned"]),
        "evidence_line_truncated": bool(line_status["truncated"]),
    }
    return {"ok": True, "outcome": "ok", "reason_code": None, "message": None,
            "actual": actual, "expected": expected, "lines": lines,
            "window_target": field_target, "result_patch": {"detail_status": value},
            "observation": observation}


def _validate_step(step_id, payload, params, workflow_id=WORKFLOW_ID):
    qid = params["questionnaire_id"]
    label = params.get("target_label", STATUS_LABEL)
    scene = payload.get("scene") or {}
    http_status = payload.get("http_status")
    list_route = ROUTES["questionnaire_list"]
    detail_route = ROUTES["questionnaire_detail"].format(questionnaire_id=qid)

    if step_id == "01-open-list":
        actual = {
            "http_status": http_status,
            "page_marker": scene.get("page_marker"),
            "route": scene.get("route"),
            "row_count": len(scene.get("list_rows") or []),
        }
        expected = {"http_status": 200, "page_marker": "questionnaire_list", "route": list_route}
        if http_status != 200:
            return {"ok": False, "outcome": "error", "reason_code": "list_http_error",
                    "message": f"列表页 HTTP 状态异常：{http_status}", "actual": actual,
                    "expected": expected, "lines": _list_lines(scene),
                    "window_target": "page=questionnaire_list"}
        if not _page_matches(scene, "questionnaire_list", list_route):
            return {"ok": False, "outcome": "error", "reason_code": "unexpected_page",
                    "message": "列表页页面标识或路径不符合已知只读页面",
                    "actual": actual, "expected": expected, "lines": _list_lines(scene),
                    "window_target": "page=questionnaire_list"}
        return {"ok": True, "outcome": "ok", "reason_code": None, "message": None,
                "actual": actual, "expected": expected, "lines": _list_lines(scene),
                "window_target": "page=questionnaire_list"}

    if step_id == "02-locate-object":
        rows = scene.get("list_rows") or []
        matches = [row for row in rows if row.get("id") == qid]
        selected = matches[0] if len(matches) == 1 else None
        same_name = []
        if selected is not None:
            same_name = sorted({
                row.get("id") for row in rows
                if row.get("name") == selected.get("name") and row.get("id") != qid
            })
        actual = {
            "page_marker": scene.get("page_marker"),
            "route": scene.get("route"),
            "match_count": len(matches),
            "selected_id": selected.get("id") if selected else None,
            "name": selected.get("name") if selected else None,
            "same_name_other_ids": same_name,
            "link_same_origin": selected.get("link_same_origin") if selected else None,
            "link_path": selected.get("link_path") if selected else None,
            "link_has_query": selected.get("link_has_query") if selected else None,
            "link_open_id": selected.get("open_id") if selected else None,
        }
        if workflow_id == STATUS_WORKFLOW_ID and selected is not None:
            actual.update(_list_status_observation(selected))
        expected = {"page_marker": "questionnaire_list", "route": list_route,
                    "match_count": 1, "link_path": detail_route, "link_same_origin": True}
        lines = _list_lines(scene)
        target = f"row={qid}"
        if not _page_matches(scene, "questionnaire_list", list_route):
            return {"ok": False, "outcome": "error", "reason_code": "unexpected_page",
                    "message": "定位对象前发现页面已偏离列表页", "actual": actual,
                    "expected": expected, "lines": lines, "window_target": target}
        if not matches:
            return {"ok": False, "outcome": "empty", "reason_code": "object_missing",
                    "message": f"列表页未找到唯一编号 {qid}", "actual": actual,
                    "expected": expected, "lines": lines, "window_target": target}
        if len(matches) > 1:
            return {"ok": False, "outcome": "error", "reason_code": "object_ambiguous",
                    "message": f"列表页存在 {len(matches)} 条相同编号 {qid}，拒绝任选其一",
                    "actual": actual, "expected": expected, "lines": lines, "window_target": target}
        if not selected.get("link_same_origin") or selected.get("link_has_query"):
            return {"ok": False, "outcome": "error", "reason_code": "link_outside_allowlist",
                    "message": "对象入口链接不在允许 origin/无查询的白名单内，未点击",
                    "actual": actual, "expected": expected, "lines": lines, "window_target": target}
        if selected.get("open_id") != qid:
            return {"ok": False, "outcome": "error", "reason_code": "object_binding_mismatch",
                    "message": "入口链接绑定编号与列表对象编号不一致，未点击",
                    "actual": actual, "expected": expected, "lines": lines, "window_target": target}
        if selected.get("link_path") != detail_route:
            return {"ok": False, "outcome": "error", "reason_code": "link_outside_allowlist",
                    "message": "入口链接路径不在已知只读详情路由白名单内，未点击",
                    "actual": actual, "expected": expected, "lines": lines, "window_target": target}
        success = {"ok": True, "outcome": "ok", "reason_code": None, "message": None,
                   "actual": actual, "expected": expected, "lines": lines, "window_target": target}
        if workflow_id == STATUS_WORKFLOW_ID:
            success["result_patch"] = {"list_status": actual.get("list_status")}
        return success

    if step_id == "03-open-detail":
        actual = {
            "http_status": http_status,
            "requested_object_id": qid,
            "page_marker": scene.get("page_marker"),
            "object_id": scene.get("object_id"),
            "route": scene.get("route"),
        }
        expected = {"http_status": 200, "page_marker": "questionnaire_detail",
                    "route": detail_route, "object_id": qid}
        lines = _detail_lines(scene, http_status=http_status)
        target = (
            f"object_id={scene.get('object_id')}" if scene.get("object_id")
            else (f"page={scene.get('page_marker')}" if scene.get("page_marker")
                  else f"http_status={http_status}")
        )
        if http_status != 200:
            return {"ok": False, "outcome": "error", "reason_code": "detail_http_error",
                    "message": f"详情页 HTTP 状态异常：{http_status}", "actual": actual,
                    "expected": expected, "lines": lines, "window_target": target}
        if not _page_matches(scene, "questionnaire_detail", detail_route):
            return {"ok": False, "outcome": "error", "reason_code": "unexpected_page",
                    "message": "详情页页面标识或路径不符合已知只读页面", "actual": actual,
                    "expected": expected, "lines": lines, "window_target": target}
        if scene.get("object_id") != qid:
            return {"ok": False, "outcome": "error", "reason_code": "object_rebind_detected",
                    "message": f"请求对象 {qid}，详情页实际对象为 {scene.get('object_id')}",
                    "actual": actual, "expected": expected, "lines": lines,
                    "window_target": target}
        return {"ok": True, "outcome": "ok", "reason_code": None, "message": None,
                "actual": actual, "expected": expected, "lines": lines, "window_target": target}

    # 04-read-status：仅状态核对工作流使用
    if workflow_id == STATUS_WORKFLOW_ID and step_id == "04-read-status":
        return _validate_status_read(payload, params)

    # 04-read-linked-target
    field_target = f"field={label}="
    if not _page_matches(scene, "questionnaire_detail", detail_route):
        actual = {"page_marker": scene.get("page_marker"), "route": scene.get("route"),
                  "object_id": scene.get("object_id"), "target_label": label,
                  "match_count": 0, "values": []}
        expected = {"page_marker": "questionnaire_detail", "route": detail_route,
                    "object_id": qid, "target_label": label, "match_count": 1}
        return {"ok": False, "outcome": "error", "reason_code": "unexpected_page",
                "message": "读取关联目标前发现详情页已偏离已知页面", "actual": actual,
                "expected": expected, "lines": _target_lines(scene, label, [])[0],
                "window_target": field_target}
    if scene.get("object_id") != qid:
        actual = {"page_marker": scene.get("page_marker"), "route": scene.get("route"),
                  "object_id": scene.get("object_id"), "target_label": label,
                  "match_count": 0, "values": []}
        expected = {"page_marker": "questionnaire_detail", "route": detail_route,
                    "object_id": qid, "target_label": label, "match_count": 1}
        return {"ok": False, "outcome": "error", "reason_code": "object_rebind_detected",
                "message": f"读取目标前对象绑定变化：请求 {qid}，实际 {scene.get('object_id')}",
                "actual": actual, "expected": expected,
                "lines": _target_lines(scene, label, [])[0],
                "window_target": field_target}
    fields = scene.get("detail_fields") or []
    matched_fields = [field for field in fields if field.get("label") == label]
    values = [field.get("value") or "" for field in matched_fields]
    actual = {
        "page_marker": scene.get("page_marker"),
        "route": scene.get("route"),
        "object_id": scene.get("object_id"),
        "target_label": label,
        "match_count": len(values),
        "values": values,
    }
    expected = {"page_marker": "questionnaire_detail", "route": detail_route,
                "object_id": qid, "target_label": label, "match_count": 1}
    lines, line_status = _target_lines(scene, label, values)
    target = field_target
    if not values:
        return {"ok": False, "outcome": "empty", "reason_code": "target_missing",
                "message": f"详情页未找到关联字段“{label}”", "actual": actual,
                "expected": expected, "lines": lines, "window_target": target}
    if len(values) > 1:
        return {"ok": False, "outcome": "error", "reason_code": "target_ambiguous",
                "message": f"详情页存在 {len(values)} 个“{label}”字段，拒绝任选其一",
                "actual": actual, "expected": expected, "lines": lines,
                "window_target": target}
    value = values[0]
    if not value:
        return {"ok": False, "outcome": "empty", "reason_code": "target_empty",
                "message": f"关联字段“{label}”为空白", "actual": actual,
                "expected": expected, "lines": lines, "window_target": target}
    # 同一次真实采集产出的结构化观测：与脱敏快照分开记录，供共享判据逐项核对。
    value_flags = [field.get("value_lossless") for field in matched_fields]
    if any(flag is False for flag in value_flags):
        driver_lossless = False
    elif value_flags and all(flag is True for flag in value_flags):
        driver_lossless = True
    else:
        driver_lossless = None
    observation = {
        "kind": "linked_target",
        "object_id": scene.get("object_id"),
        "field_label": label,
        "match_count": len(values),
        "unique_value": value if len(values) == 1 else None,
        "values": list(values),
        "driver_value_lossless": driver_lossless,
        "evidence_line_cleaned": bool(line_status["cleaned"]),
        "evidence_line_truncated": bool(line_status["truncated"]),
    }
    return {"ok": True, "outcome": "ok", "reason_code": None, "message": None,
            "actual": actual, "expected": expected, "lines": lines,
            "window_target": target, "result_patch": {"linked_target": value},
            "observation": observation}


def _dispatch_step(step_id, get_driver, params):
    driver = get_driver()
    qid = params["questionnaire_id"]
    if step_id == "01-open-list":
        status = driver.open_list()
        return {"http_status": status, "scene": driver.snapshot()}
    if step_id == "02-locate-object":
        return {"scene": driver.snapshot()}
    if step_id == "03-open-detail":
        status = driver.open_detail(qid)
        return {"http_status": status, "scene": driver.snapshot()}
    if step_id == "04-read-linked-target":
        return {"scene": driver.snapshot()}
    if step_id == "04-read-status":
        return {"scene": driver.snapshot()}
    raise WorkflowInputError(f"未知步骤：{step_id!r}")


def _classify_exception(exc):
    name = type(exc).__name__
    if isinstance(exc, TimeoutError) or "Timeout" in name:
        return "timeout", "action_timeout"
    return "unknown", "action_unknown"


def _safe_snapshot(driver):
    if driver is None:
        return None
    snapshot = getattr(driver, "snapshot", None)
    if not callable(snapshot):
        return None
    try:
        scene = snapshot()
        return scene if isinstance(scene, dict) else None
    except Exception:
        return None


def _cost_artifacts(out_dir, run_id):
    cost_path = out_dir / "cost-records.jsonl"
    if not cost_path.exists() or cost_path.stat().st_size == 0:
        return {
            "records": 0,
            "phase_summary": None,
            "summary": None,
        }, {
            "cost_records_ref": None,
            "cost_phase_summary_ref": None,
            "cost_summary_ref": None,
        }
    records = [
        json.loads(line) for line in cost_path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]
    phase_report = rc.summarize_phases(records)
    run_summary = rc.summarize(records)
    _write_json(out_dir / "cost-phase-summary.json", phase_report)
    _write_json(out_dir / "cost-summary.json", run_summary)
    cost = {
        "records": len(records),
        "returned_bytes": sum(int(row.get("returned_bytes") or 0) for row in records),
        "phase_summary": phase_report,
        "summary": run_summary,
        "run_id": run_id,
    }
    refs = {
        "cost_records_ref": "cost-records.jsonl",
        "cost_phase_summary_ref": "cost-phase-summary.json",
        "cost_summary_ref": "cost-summary.json",
    }
    return cost, refs


def run_workflow(
    *,
    base_url,
    questionnaire_id,
    target_label=DEFAULT_TARGET_LABEL,
    run_id,
    round_id,
    out_dir,
    workflow_id=WORKFLOW_ID,
    guard_state=None,
    browser_channel=DEFAULT_BROWSER_CHANNEL,
    timeout_ms=DEFAULT_TIMEOUT_MS,
    allowed_origins=None,
    driver_factory=None,
):
    """执行只读工作流；返回脱敏 trace 并在 out_dir 落盘证据/窗口/成本/守卫数据。"""
    if workflow_id not in SUPPORTED_WORKFLOWS:
        raise WorkflowInputError(f"未知工作流：{workflow_id!r}")
    raw_params = {"questionnaire_id": questionnaire_id}
    if workflow_id == WORKFLOW_ID:
        raw_params["target_label"] = target_label
    params = validate_parameters(raw_params, workflow_id=workflow_id)
    step_defs = _STEPS_BY_WORKFLOW[workflow_id]
    allowed_actions = list(ACTIONS_BY_WORKFLOW[workflow_id])
    origin = validate_base_url(base_url, allowed_origins=allowed_origins)
    run_token = _validate_token(run_id, "run_id")
    round_token = _validate_token(round_id, "round_id")
    channel = _validate_token(browser_channel, "browser_channel")
    timeout = _validate_timeout(timeout_ms)

    out = Path(out_dir)
    if out.exists():
        if not out.is_dir():
            raise WorkflowInputError("out_dir 已存在但不是目录")
        if any(out.iterdir()):
            raise WorkflowInputError("out_dir 已存在且非空，拒绝覆盖既有产物")
    if guard_state is None:
        state_path = out / "execution-guard.json"
    else:
        state_path = Path(guard_state)
        if not state_path.parent.exists() or not state_path.parent.is_dir():
            raise WorkflowInputError("guard_state 的父目录不存在")
        if state_path.exists() and not state_path.is_file():
            raise WorkflowInputError("guard_state 路径不是普通文件")

    out.mkdir(parents=True, exist_ok=True)
    (out / "evidence").mkdir(parents=True, exist_ok=True)
    (out / "windows").mkdir(parents=True, exist_ok=True)

    driver = None
    driver_factory_fn = driver_factory or PlaywrightDriver
    steps = []
    trace_status = "ok"
    stopped_at = None
    handoff = {"needed": False, "reason_codes": [], "message": None}
    if workflow_id == STATUS_WORKFLOW_ID:
        result = {"questionnaire_id": params["questionnaire_id"],
                  "status_label": STATUS_LABEL, "list_status": None, "detail_status": None}
    else:
        result = {"questionnaire_id": params["questionnaire_id"],
                  "target_label": params["target_label"], "linked_target": None}

    def get_driver():
        nonlocal driver
        if driver is None:
            driver = driver_factory_fn(DriverConfig(base_url=origin, timeout_ms=timeout))
        return driver

    try:
        for step_def in step_defs:
            step_id = step_def["step_id"]
            object_id = params["questionnaire_id"] if step_def["needs_object"] else None
            step = {
                "step_id": step_id,
                "action_kind": step_def["action_kind"],
                "action": step_def["action"],
                "resource": step_def["resource"],
                "object_id": object_id,
                "status": "handoff",
                "guard": {},
                "expected": None,
                "actual": None,
            }
            try:
                decision = guard.before(
                    state_path,
                    round_id=round_token,
                    target=workflow_id,
                    browser_channel=channel,
                    case_id=run_token,
                    attempt_id="A1",
                    step_id=step_id,
                    action_kind=step_def["action_kind"],
                    action=step_def["action"],
                    object_id=object_id,
                    resource=step_def["resource"],
                    page_state=step_def["page_state"],
                    event_id=f"{run_token}-{step_id}-before",
                )
            except (guard.GuardError, ValueError) as exc:
                code = getattr(exc, "code", "invalid_input")
                message = _sanitize_error(exc)
                step["guard"] = {"before_error": {"code": code, "message": message}}
                step["handoff"] = {
                    "needed": True,
                    "reason_codes": ["guard_before_rejected"],
                    "guard_error_code": code,
                    "message": "execution_guard.before 拒绝/失败，未派发页面动作",
                }
                steps.append(step)
                trace_status = "handoff"
                stopped_at = step_id
                handoff = step["handoff"]
                break

            step["guard"] = {
                "before_event_id": decision.get("event_id"),
                "decision": decision.get("decision"),
                "reason_codes": list(decision.get("reason_codes") or []),
                "guard_state_ref": (
                    state_path.resolve().relative_to(out.resolve()).as_posix()
                    if _is_within(state_path.resolve(), out.resolve()) else None
                ),
            }
            if not decision.get("allowed"):
                reason_codes = list(decision.get("reason_codes") or [])
                step["status"] = "blocked"
                step["handoff"] = {
                    "needed": True,
                    "reason_codes": ["guard_blocked"],
                    "guard_reason_codes": reason_codes,
                    "message": "派发前被 execution_guard 阻断，页面动作零派发",
                }
                steps.append(step)
                trace_status = "blocked"
                stopped_at = step_id
                handoff = step["handoff"]
                break

            started = time.monotonic()
            payload = None
            action_exc = None
            try:
                payload = _dispatch_step(step_id, get_driver, params)
            except Exception as exc:  # noqa: BLE001 - 动作异常必须如实转交，不重试
                action_exc = exc
            duration_ms = max(0, int(round((time.monotonic() - started) * 1000)))

            if action_exc is not None:
                outcome, reason_code = _classify_exception(action_exc)
                scene = _safe_snapshot(driver)
                evidence = None
                if scene is not None:
                    if step_id in ("01-open-list", "02-locate-object"):
                        lines = _list_lines(scene)
                        target = ("page=questionnaire_list" if step_id == "01-open-list"
                                  else f"row={params['questionnaire_id']}")
                    else:
                        lines = _detail_lines(scene)
                        target = (f"object_id={scene.get('object_id')}" if scene.get("object_id")
                                  else f"page={scene.get('page_marker') or 'unknown'}")
                    evidence = _persist_observation(out, run_token, step_id, lines, target)
                step["status"] = "handoff"
                step["actual"] = {
                    "error_type": type(action_exc).__name__,
                    "error": _sanitize_error(action_exc),
                    "scene_preserved": evidence is not None,
                }
                if evidence is not None:
                    step["evidence"] = evidence
                step["handoff"] = {
                    "needed": True,
                    "reason_codes": [reason_code],
                    "message": ("动作超时，仅记录一次不重试，保留现场转 AI"
                                if outcome == "timeout" else
                                "动作结果未知，仅记录一次不重试，保留现场转 AI"),
                }
                try:
                    rec = guard.record(
                        state_path, round_id=round_token, target=workflow_id,
                        browser_channel=channel, case_id=run_token, attempt_id="A1",
                        step_id=step_id, outcome=outcome, duration_ms=duration_ms,
                        evidence=[evidence["snapshot_ref"]] if evidence else None,
                        event_id=f"{run_token}-{step_id}-record",
                        action_kind=step_def["action_kind"], action=step_def["action"],
                        object_id=object_id,
                    )
                    step["guard"].update({
                        "recorded_event_id": rec.get("event_id"),
                        "outcome": outcome,
                        "record_duplicate": bool(rec.get("duplicate")),
                    })
                except (guard.GuardError, ValueError) as rec_exc:
                    step["guard"]["record_error"] = {
                        "code": getattr(rec_exc, "code", "invalid_input"),
                        "message": _sanitize_error(rec_exc),
                    }
                    step["handoff"]["reason_codes"].append("guard_record_failed")
                steps.append(step)
                trace_status = "handoff"
                stopped_at = step_id
                handoff = step["handoff"]
                break

            validated = _validate_step(step_id, payload, params, workflow_id=workflow_id)
            evidence = _persist_observation(
                out, run_token, step_id, validated["lines"], validated["window_target"]
            )
            step["expected"] = validated["expected"]
            step["actual"] = validated["actual"]
            step["evidence"] = evidence
            if validated.get("observation") is not None:
                step["observation"] = validated["observation"]
            outcome = validated["outcome"]
            step["status"] = "ok" if validated["ok"] else "handoff"
            if not validated["ok"]:
                step["handoff"] = {
                    "needed": True,
                    "reason_codes": [validated["reason_code"]],
                    "message": validated["message"],
                }
            if validated.get("result_patch"):
                result.update(validated["result_patch"])

            record_error = None
            try:
                rec = guard.record(
                    state_path, round_id=round_token, target=workflow_id,
                    browser_channel=channel, case_id=run_token, attempt_id="A1",
                    step_id=step_id, outcome=outcome, duration_ms=duration_ms,
                    evidence=[evidence["snapshot_ref"]],
                    event_id=f"{run_token}-{step_id}-record",
                    action_kind=step_def["action_kind"], action=step_def["action"],
                    object_id=object_id,
                )
                step["guard"].update({
                    "recorded_event_id": rec.get("event_id"),
                    "outcome": outcome,
                    "record_duplicate": bool(rec.get("duplicate")),
                })
            except (guard.GuardError, ValueError) as rec_exc:
                record_error = rec_exc
                step["guard"]["record_error"] = {
                    "code": getattr(rec_exc, "code", "invalid_input"),
                    "message": _sanitize_error(rec_exc),
                }
                step["guard"]["outcome"] = outcome

            if record_error is not None:
                step["status"] = "handoff"
                step["handoff"] = {
                    "needed": True,
                    "reason_codes": ["guard_record_failed"],
                    "message": "execution_guard.record 失败，停止后续派发并保留现场",
                }
                steps.append(step)
                trace_status = "handoff"
                stopped_at = step_id
                handoff = step["handoff"]
                break

            if not validated["ok"]:
                handoff = step["handoff"]
                trace_status = "handoff"
                stopped_at = step_id
                steps.append(step)
                break
            steps.append(step)

        network_policy = {
            "mode": "loopback" if allowed_origins is None else "explicit_allowlist",
            "off_origin_attempts_blocked": 0,
            "persistent_profile": False,
            "note": "默认仅 loopback / 显式 origin allowlist；off-origin 请求在浏览器上下文直接 abort",
        }
        if driver is not None and callable(getattr(driver, "policy_summary", None)):
            try:
                summary = driver.policy_summary() or {}
                network_policy["off_origin_attempts_blocked"] = int(
                    summary.get("off_origin_attempts_blocked", 0)
                )
                network_policy["persistent_profile"] = bool(
                    summary.get("persistent_profile", False)
                )
                if "off_origin_interception" in summary:
                    network_policy["off_origin_interception"] = bool(
                        summary.get("off_origin_interception")
                    )
                    if not network_policy["off_origin_interception"]:
                        network_policy["note"] = (
                            "默认仅 loopback / 显式 origin allowlist；当前驱动未提供浏览器上下文请求拦截，"
                            "仅导航到校验通过的 origin 固定只读路由"
                        )
            except Exception:
                pass
    finally:
        _close_driver(driver)

    cost, cost_refs = _cost_artifacts(out, run_token)
    guard_state_ref = (
        state_path.resolve().relative_to(out.resolve()).as_posix()
        if _is_within(state_path.resolve(), out.resolve()) else None
    )
    artifacts = {
        "trace_ref": "trace.json",
        "evidence_dir": "evidence",
        "windows_dir": "windows",
        "guard_state_ref": guard_state_ref,
        **cost_refs,
    }
    trace = {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "source_origin_sha256": hashlib.sha256(origin.encode("utf-8")).hexdigest(),
        "workflow": {
            "id": workflow_id,
            "version": WORKFLOW_VERSION,
            "allowed_actions": allowed_actions,
            "parameters": params,
        },
        "run_id": run_token,
        "round_id": round_token,
        "browser_channel": channel,
        "status": trace_status,
        "result": result,
        "adjudication": {
            "performed": False,
            "business_verdict": None,
            "note": "程序采集完成仅表示只读观察结束，未对照独立需求预期，不构成业务通过或失败结论",
        },
        "steps": steps,
        "stopped_at": stopped_at,
        "handoff": handoff,
        "artifacts": artifacts,
        "cost": cost,
        "guard": {"target": workflow_id, "state_ref": guard_state_ref},
        "network_policy": network_policy,
        "sanitization": {
            "mode": "allowlisted_fields_only",
            "raw_html_persisted": False,
            "cookies_persisted": False,
            "screenshots_persisted": False,
            "url_host_and_query_persisted": False,
            "note": "只保存白名单业务字段与固定页面路径；异常只保留类型和安全摘要",
        },
    }
    _write_json(out / "trace.json", trace)
    return trace


def build_parser():
    parser = argparse.ArgumentParser(
        prog="readonly_ui_workflow.py",
        description="首个可复用只读 UI 工作流（LH-HYBRID-01 S3）：白名单动作 + 守卫 + 证据/成本轨迹",
    )
    sub = parser.add_subparsers(dest="cmd")
    run_p = sub.add_parser("run", help="运行已注册只读工作流（默认 questionnaire_target_lookup）")
    run_p.add_argument("--workflow", default=WORKFLOW_ID,
                       help=f"工作流 ID：{WORKFLOW_ID} 或 {STATUS_WORKFLOW_ID}")
    run_p.add_argument("--base-url", required=True, help="站点的 scheme://host[:port]，默认仅 loopback")
    run_p.add_argument("--questionnaire-id", required=True, help="唯一问卷编号（非名称）")
    run_p.add_argument("--target-label", default=DEFAULT_TARGET_LABEL,
                       help="仅 questionnaire_target_lookup 使用；状态核对工作流不接受此参数")
    run_p.add_argument("--run-id", required=True)
    run_p.add_argument("--round-id", required=True)
    run_p.add_argument("--out-dir", required=True, help="必须为新目录或空目录，拒绝覆盖既有产物")
    run_p.add_argument("--guard-state", help="默认 <out-dir>/execution-guard.json")
    run_p.add_argument("--browser-channel", default=DEFAULT_BROWSER_CHANNEL)
    run_p.add_argument("--timeout-ms", type=int, default=DEFAULT_TIMEOUT_MS)
    run_p.add_argument("--allow-origin", action="append", default=None,
                       help="显式 origin allowlist（可重复）；未提供时仅允许 loopback")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd != "run":
        parser.print_help()
        return 2
    try:
        trace = run_workflow(
            workflow_id=args.workflow,
            base_url=args.base_url,
            questionnaire_id=args.questionnaire_id,
            target_label=args.target_label,
            run_id=args.run_id,
            round_id=args.round_id,
            out_dir=args.out_dir,
            guard_state=args.guard_state,
            browser_channel=args.browser_channel,
            timeout_ms=args.timeout_ms,
            allowed_origins=args.allow_origin,
        )
    except (WorkflowInputError, ValueError, OSError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(trace, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
