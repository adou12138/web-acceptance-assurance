"""写请求变形器：只生成候选载荷，不执行。

输入是智能体在页面里记录到的一次真实写请求（url/method/body），输出一组
变形后的请求描述，供拿到写授权后逐个手工执行。所有结果都带
`executed: false`，脚本永远不会替调用方发出去。

六类变形与要打的契约：
- swap_resource_id：换资源 ID → 越权/对象级权限；
- drop_required：删必填字段 → 服务端校验是否只靠前端；
- add_extra：加多余字段 → 服务端是否按 payload 放行（mass assignment）；
- change_status：改状态字段 → 非法状态迁移；
- type_pollution：类型污染 → 500 或静默丢包；
- oversize：超长值 → 截断/入库失败/DoS 面。
"""

from __future__ import annotations

import copy
import json
import re
from urllib.parse import urlparse

STATUS_VALUES = ("draft", "pending", "approved", "rejected", "cancelled",
                 "paid", "refunded", "closed", "deleted")
EXTRA_FIELDS = ("role", "is_admin", "tenant_id", "owner_id", "version",
                "created_at", "deleted", "price_cents", "amount_cents")


def _parse_body(body):
    if body is None:
        return {}
    if isinstance(body, dict):
        return copy.deepcopy(body)
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", "replace")
    if isinstance(body, str):
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return {"__raw__": body}
    return {"__raw__": str(body)}


def _swap_id(url):
    parsed = urlparse(url)
    path = parsed.path
    swapped = re.sub(r"([A-Za-z]+-)(\d+)",
                     lambda m: f"{m.group(1)}{int(m.group(2)) + 1}", path, count=1)
    if swapped == path:
        swapped = re.sub(r"/(\d+)(?=/|$)", lambda m: f"/{int(m.group(1)) + 1}", path, count=1)
    return parsed._replace(path=swapped).geturl()


def _type_variants(value):
    variants = []
    if isinstance(value, str):
        variants.extend([0, True, ["x"], {"x": 1}])
    elif isinstance(value, bool):
        variants.extend(["true", 1, None])
    elif isinstance(value, (int, float)):
        variants.extend([str(value), None, [value]])
    elif isinstance(value, list):
        variants.extend([value[0] if value else None, {"0": value}])
    elif isinstance(value, dict):
        variants.extend([[], "object", None])
    else:
        variants.append("x")
    return variants


def _dedupe(items):
    seen, out = set(), []
    for item in items:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def mutate(record):
    """record: {"url", "method", "body", "headers"?} → 变形请求列表。"""
    url = str(record.get("url") or "")
    method = str(record.get("method") or "POST").upper()
    body = _parse_body(record.get("body"))
    headers = dict(record.get("headers") or {"Content-Type": "application/json"})
    base = {"url": url, "method": method, "headers": headers, "executed": False}
    results = []

    def add(kind, note, **changes):
        item = dict(base)
        item.update(changes)
        item["mutation"] = kind
        item["note"] = note
        results.append(item)

    swapped = _swap_id(url)
    if swapped != url:
        add("swap_resource_id", "换资源 ID，核对对象级权限是否只靠前端",
            url=swapped, body=body)

    for key in list(body.keys()):
        if key == "__raw__":
            continue
        reduced = copy.deepcopy(body)
        reduced.pop(key, None)
        add("drop_required", f"删必填字段 {key}，核对服务端校验", body=reduced)

    extra = copy.deepcopy(body)
    for field in EXTRA_FIELDS:
        extra.setdefault(field, "attacker")
    add("add_extra", "加多余字段，核对 mass assignment / 越权字段", body=extra)

    for key, value in body.items():
        if "status" not in key.lower() and key.lower() not in ("state", "stage"):
            continue
        for status in STATUS_VALUES:
            changed = copy.deepcopy(body)
            changed[key] = status
            add("change_status", f"把 {key} 改为 {status}，核对状态机", body=changed)

    for key, value in body.items():
        if key == "__raw__":
            continue
        for variant in _type_variants(value):
            polluted = copy.deepcopy(body)
            polluted[key] = variant
            add("type_pollution", f"{key} 的类型改为 {type(variant).__name__}，核对 500/静默丢包",
                body=polluted)

    for key, value in body.items():
        if isinstance(value, str) and value:
            long_value = value * (2000 // max(1, len(value)) + 1)
            add("oversize", f"{key} 扩到 {len(long_value)} 字符，核对截断/入库失败",
                body={**copy.deepcopy(body), key: long_value})

    return _dedupe(results)


def mutate_many(records):
    out = []
    for record in records:
        out.extend(mutate(record))
    return out


def main(argv=None):
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="写请求变形器（只生成，不执行）")
    parser.add_argument("--input", required=True, help="记录到的请求 JSON（数组或 {requests:[...]}）")
    parser.add_argument("--output", help="输出路径（默认 stdout）")
    args = parser.parse_args(argv)
    data = json.loads(open(args.input, encoding="utf-8-sig").read())
    if isinstance(data, dict):
        records = data.get("requests")
        if records is None:
            # 错误包装必须报错而不是静默生成零条：请求记录器的 dump 是
            # {records: [...]}，误传时调用方需要知道取哪一段，而不是拿到
            # "generated: 0" 还以为没有可变形的请求。
            print("--input 为 JSON 对象时必须含 requests 数组；请求记录器的 dump "
                  "是 {records: [...]}，请先提取其中的 records 数组再传入",
                  file=sys.stderr)
            return 2
    else:
        records = data
    if not isinstance(records, list):
        print("--input 须为请求记录数组或 {\"requests\": [...]} 包装", file=sys.stderr)
        return 2
    result = mutate_many(records)
    text = json.dumps({"generated": len(result), "executed": False,
                       "mutations": result}, ensure_ascii=False, indent=2)
    if args.output:
        open(args.output, "w", encoding="utf-8").write(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
