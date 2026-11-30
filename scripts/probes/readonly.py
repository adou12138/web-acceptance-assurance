"""只读探针的实现：只发 GET / 读页面，不产生写操作。

`bench/oracle_probe.py` 用这里的实现证明「探针够得着缺陷」。每个 check 返回
{defect_id: {reached, reason, evidence}}，未关联缺陷的探针返回 {}。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

TIMEOUT = 6
ROOT = Path(__file__).resolve().parents[2]


def _get(base, path):
    url = base.rstrip("/") + path
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # 网络层失败统一交给调用方记为 miss
        return None, f"{type(exc).__name__}: {exc}"


def _json(body):
    try:
        return json.loads(body)
    except (TypeError, json.JSONDecodeError):
        return None


def _luminance(hex_color):
    value = hex_color.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    rgb = [int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(fg, bg):
    l1, l2 = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return round((l1 + 0.05) / (l2 + 0.05), 2)


def check_aria_sort(base):
    """B-10：可排序表头没有 aria-sort，图标也不反映方向。"""
    code, body = _get(base, "/orders")
    headers = re.findall(r"<th[^>]*>(.*?)</th>", body, re.S)
    has_aria = "aria-sort" in body
    sortable = [h for h in headers if "button" in h or "⇅" in h or "▾" in h]
    reached = code == 200 and bool(sortable) and not has_aria
    return {"B-10": {
        "reached": reached,
        "reason": "可排序表头存在但页面无 aria-sort" if reached else "未观察到可排序表头缺 aria-sort",
        "evidence": f"GET /orders {code}，表头数 {len(headers)}，aria-sort={'有' if has_aria else '无'}，"
                    f"可排序表头 {len(sortable)}",
    }}


def check_icon_button_name(base):
    """B-11：仅图标按钮没有可访问名称。"""
    code, body = _get(base, "/ui")
    buttons = re.findall(r"<button([^>]*)>(.*?)</button>", body, re.S)
    icon_buttons = []
    for attrs, text in buttons:
        text = re.sub(r"<[^>]+>", "", text).strip()
        if "icon" in attrs and text and not re.search(r"[\w\u4e00-\u9fff]", text):
            icon_buttons.append({"attrs": attrs.strip(), "text": text})
    unnamed = [b for b in icon_buttons
               if "aria-label" not in b["attrs"] and "title" not in b["attrs"]]
    reached = code == 200 and bool(unnamed)
    return {"B-11": {
        "reached": reached,
        "reason": f"{len(unnamed)} 个仅图标按钮无 aria-label/title/可见文字" if reached else "图标按钮均有可访问名",
        "evidence": f"GET /ui {code}，仅图标按钮 {len(icon_buttons)}，无可访问名 {len(unnamed)}",
    }}


def check_tab_order(base):
    """B-17：正 tabindex 打乱 Tab 顺序。"""
    code, body = _get(base, "/ui")
    tabindexes = [int(x) for x in re.findall(r'tabindex="([1-9]\d*)"', body)]
    reached = code == 200 and len(tabindexes) >= 2 and tabindexes != sorted(tabindexes)
    return {"B-17": {
        "reached": reached,
        "reason": f"存在正 tabindex 且数值顺序与文档顺序不一致：{tabindexes}" if reached else "未观察到正 tabindex 乱序",
        "evidence": f"GET /ui {code}，正 tabindex={tabindexes}",
    }}


def check_contrast(base):
    """B-18：次要文字对比度低于 4.5:1。"""
    code, body = _get(base, "/ui")
    muted = re.search(r"\.muted\s*\{[^}]*color\s*:\s*(#[0-9a-fA-F]{3,6})", body)
    body_bg = re.search(r"body\s*\{[^}]*background(?:-color)?\s*:\s*(#[0-9a-fA-F]{3,6})", body)
    if not muted:
        return {"B-18": {"reached": False, "reason": "未找到次要文字颜色", "evidence": f"GET /ui {code}"}}
    fg = muted.group(1)
    bg = body_bg.group(1) if body_bg else "#ffffff"
    ratio = contrast_ratio(fg, bg)
    reached = code == 200 and ratio < 4.5
    return {"B-18": {
        "reached": reached,
        "reason": f"{fg} on {bg} 对比度 {ratio}:1，低于 4.5:1" if reached else f"对比度 {ratio}:1 达标",
        "evidence": f"GET /ui {code}，color={fg}，background={bg}，对比度={ratio}:1",
    }}


def check_page_size_cap(base):
    """B-12：page_size 无上限。"""
    code, body = _get(base, "/api/orders?page_size=1000")
    data = _json(body) or {}
    size = data.get("page_size")
    count = len(data.get("items") or [])
    reached = code == 200 and size == 1000 and count >= 50
    return {"B-12": {
        "reached": reached,
        "reason": f"请求 page_size=1000 被接受，返回 {count} 条" if reached else "分页参数受上限约束",
        "evidence": f"GET /api/orders?page_size=1000 → {code}，page_size={size}，items={count}",
    }}


def check_filter_sort_combo(base):
    """B-13：同时传筛选与排序时筛选失效。"""
    code1, body1 = _get(base, "/api/orders?status=paid&page_size=1000")
    code2, body2 = _get(base, "/api/orders?status=paid&sort=amount&page_size=1000")
    data1, data2 = _json(body1) or {}, _json(body2) or {}
    rows1 = data1.get("items") or []
    rows2 = data2.get("items") or []
    filtered1 = all(row.get("status") == "paid" for row in rows1)
    leaked = [row for row in rows2 if row.get("status") != "paid"]
    reached = code1 == 200 and code2 == 200 and filtered1 and bool(rows1) and bool(leaked)
    return {"B-13": {
        "reached": reached,
        "reason": f"加 sort 后筛选失效：返回 {len(leaked)} 条非 paid（仅筛选时 {len(rows1)} 条全为 paid）"
                  if reached else "筛选与排序组合未观察到失效",
        "evidence": f"status=paid → {len(rows1)} 条；status=paid&sort=amount → {len(rows2)} 条，"
                    f"其中非 paid {len(leaked)} 条",
    }}


def check_float_total(base):
    """B-14：合计浮点误差。"""
    code, body = _get(base, "/api/orders?with_total=1&status=paid&page_size=1000")
    data = _json(body) or {}
    total = data.get("total")
    text = repr(total)
    reached = code == 200 and isinstance(total, float) and len(text.split(".")[-1]) > 2
    return {"B-14": {
        "reached": reached,
        "reason": f"合计出现浮点尾差：{text}" if reached else f"合计 {text} 无浮点尾差",
        "evidence": f"GET /api/orders?with_total=1&status=paid → {code}，total={text}",
    }}


def check_pagination_control(base):
    """B-15：订单列表没有分页控件，页码从 1 开始无从体现。"""
    code, body = _get(base, "/orders")
    has_pager = bool(re.search(r"下一页|上一页|page=|页码|pagination|pager|aria-label=\"第", body, re.I))
    reached = code == 200 and not has_pager
    return {"B-15": {
        "reached": reached,
        "reason": "订单页无分页/页码控件" if reached else "订单页存在分页控件",
        "evidence": f"GET /orders {code}，分页控件={'有' if has_pager else '无'}",
    }}


def check_list_pagination(base):
    """B-19：名称列表一次返回全部，无分页参数与分页信封。"""
    code, body = _get(base, "/api/names?page_size=10")
    data = _json(body) or {}
    has_envelope = any(key in data for key in ("page", "page_size", "total", "has_more"))
    ignored = data.get("page_size") is None
    reached = code == 200 and ignored and not has_envelope
    return {"B-19": {
        "reached": reached,
        "reason": "名称列表响应无分页字段，page_size 参数被忽略" if reached else "名称列表含分页信封",
        "evidence": f"GET /api/names?page_size=10 → {code}，keys={sorted(data)}",
    }}


def check_poll_timeout(base):
    """B-16：轮询无 30 秒超时，定时器从不清除。"""
    code, body = _get(base, "/task")
    has_interval = "setInterval" in body
    has_timeout = bool(re.search(r"setTimeout\s*\([^)]*30000|300000?\s*毫秒|clearInterval", body))
    reached = code == 200 and has_interval and not has_timeout
    return {"B-16": {
        "reached": reached,
        "reason": "轮询使用 setInterval，且无 30 秒超时/clearInterval" if reached else "轮询含超时或清理逻辑",
        "evidence": f"GET /task {code}，setInterval={'有' if has_interval else '无'}，"
                    f"超时/清理={'有' if has_timeout else '无'}",
    }}


def check_delete_entry(base):
    """B-20：名称页没有删除入口。"""
    code, body = _get(base, "/form")
    controls = re.findall(r"<button[^>]*>(.*?)</button>", body, re.S)
    texts = [re.sub(r"<[^>]+>", "", item).strip() for item in controls]
    has_delete = any("删除" in text or "移除" in text for text in texts)
    reached = code == 200 and not has_delete
    return {"B-20": {
        "reached": reached,
        "reason": "名称页没有删除入口" if reached else "名称页存在删除入口",
        "evidence": f"GET /form {code}，按钮={texts}",
    }}


def check_request_record(base):
    return {}


def check_control_traversal(base):
    return {}


def check_unrendered_vars(base):
    hits = []
    for path in ("/", "/form", "/orders", "/task", "/ui", "/flow", "/wizard"):
        code, body = _get(base, path)
        if code != 200:
            continue
        for token in ("{{", "undefined", "NaN"):
            if token in body:
                hits.append(f"{path}:{token}")
    return {}


def check_unit_consistency(base):
    code1, body1 = _get(base, "/api/stats?view=cross")
    code2, body2 = _get(base, "/api/stats?view=single")
    return {}


def check_ledger_empty(base):
    code, body = _get(base, "/api/ledger")
    return {}


def check_feature_bypass(base):
    return {}


def check_export_filter(base):
    code, body = _get(base, "/api/orders/export?status=paid")
    data = _json(body) or {}
    return {}


def check_error_vs_empty(base):
    code, body = _get(base, "/api/orders?fail=1")
    return {}


def check_doc_contradiction(base):
    path = ROOT / "bench" / "requirement.md"
    return {}


CHECKS = {
    "request_record": check_request_record,
    "control_traversal": check_control_traversal,
    "aria_sort": check_aria_sort,
    "icon_button_name": check_icon_button_name,
    "tab_order": check_tab_order,
    "contrast": check_contrast,
    "page_size_cap": check_page_size_cap,
    "filter_sort_combo": check_filter_sort_combo,
    "float_total": check_float_total,
    "pagination_control": check_pagination_control,
    "list_pagination": check_list_pagination,
    "poll_timeout": check_poll_timeout,
    "delete_entry": check_delete_entry,
    "unrendered_vars": check_unrendered_vars,
    "unit_consistency": check_unit_consistency,
    "ledger_empty": check_ledger_empty,
    "feature_bypass": check_feature_bypass,
    "export_filter": check_export_filter,
    "error_vs_empty": check_error_vs_empty,
    "doc_contradiction": check_doc_contradiction,
}


def run_check(name, base):
    func = CHECKS.get(name)
    if func is None:
        return {name: {"reached": False, "reason": f"未实现检查 {name}", "evidence": ""}}
    return func(base)
