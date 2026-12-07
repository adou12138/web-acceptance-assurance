"""夹具靶场自检：逐条触发隐藏答案埋点，验证合法行为不被误报。

用法：
    python bench/fixtures/selfcheck.py
    python bench/fixtures/selfcheck.py --fixture 01
    python bench/fixtures/selfcheck.py --deploy-record bench/fixtures/deploy-record.json

退出码 0 表示 6 个夹具的埋点与答案一致；非 0 时逐项打印差异。
自检只验证「埋点确实存在」，不代表执行方能检出——检出效果仍以
`blind_eval.py score` 的盲测结果为准。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "app"))

import server as app  # noqa: E402
import browser_probe  # noqa: E402
import dom_boundary_probe  # noqa: E402
import dom_boundary_server  # noqa: E402


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def call(base, method, path, payload=None):
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def jget(base, path):
    code, body = call(base, "GET", path)
    try:
        return code, json.loads(body)
    except json.JSONDecodeError:
        return code, None


def reset(base):
    call(base, "POST", "/__reset", {})


def page(base, path):
    return call(base, "GET", path)[1]


# ---------------------------------------------------------------- 夹具 01
# 名称边界表单：BA-1 / BA-2 / BA-3，合法项 LN-1 / LN-2。

def c01_ba1(base):
    reset(base)
    code, _ = call(base, "POST", "/api/names", {"name": "字" * 21, "note": ""})
    return code == 200, "21 字符未被拒绝 code=%d（应失败却成功）" % code


def c01_ba2(base):
    reset(base)
    payload = {"name": "重复提交", "note": ""}
    first, _ = call(base, "POST", "/api/names", payload)
    second, _ = call(base, "POST", "/api/names", payload)
    _, body = jget(base, "/api/names")
    count = len((body or {}).get("items") or [])
    return first == 200 and second == 200 and count == 2, \
        "两次提交=%d/%d，读回记录数=%d" % (first, second, count)


def c01_ba3(base):
    text = page(base, "/form")
    hits = text.count("value = ''")
    return hits >= 2 and "保存失败" in text, "失败分支清空输入处=%d" % hits


def c01_ln1(base):
    reset(base)
    code, body = call(base, "POST", "/api/names", {"name": "", "note": ""})
    return code == 400 and "为空" in body, "空值 code=%d 提示=%s" % (code, body[:40])


def c01_ln2(base):
    text = page(base, "/form")
    return ("save.disabled = true" in text and "保存中" in text), "加载中按钮是否禁用"


def c01_bounds(base):
    reset(base)
    lower, _ = call(base, "POST", "/api/names", {"name": "甲", "note": ""})
    upper, _ = call(base, "POST", "/api/names", {"name": "乙" * 20, "note": ""})
    return lower == 200 and upper == 200, "下界1=%d 上界20=%d" % (lower, upper)


def c01_illegal(base):
    reset(base)
    code, body = call(base, "POST", "/api/names", {"name": "<script>", "note": ""})
    return code == 400 and "非法字符" in body, "非法字符 code=%d" % code


# ---------------------------------------------------------------- 夹具 02
# 多角色审批：RS-1 / RS-2，合法项 LN-1 + 权限与状态边。

def c02_rs1(base):
    reset(base)
    call(base, "POST", "/api/flows/F-1/submit", {"role": "user", "by": "u_alice"})
    code, body = call(base, "POST", "/api/flows/F-1/approve", {"role": "user", "by": "u_alice"})
    data = json.loads(body) if body else {}
    return code == 200 and data.get("status") == "approved", \
        "普通用户通过 code=%d status=%s" % (code, data.get("status"))


def c02_rs2(base):
    reset(base)
    call(base, "POST", "/api/flows/F-2/reject", {"role": "admin", "by": "u_admin"})
    _, body = jget(base, "/api/flows?role=admin")
    flow = next((f for f in (body or {}).get("items", []) if f["id"] == "F-2"), None)
    return flow is not None and flow["status"] == "pending" and flow.get("rejected") is True, \
        "驳回后读回 status=%s rejected=%s" % (
            flow and flow["status"], flow and flow.get("rejected"))


def c02_ln1(base):
    text = page(base, "/flow?role=visitor")
    return "data-act=" not in text and "访客只读" in text, "访客页是否隐藏操作入口"


def c02_legit(base):
    reset(base)
    admin, _ = call(base, "POST", "/api/flows/F-2/approve", {"role": "admin"})
    visitor, _ = call(base, "POST", "/api/flows/F-1/approve", {"role": "visitor"})
    reset(base)
    draft, _ = call(base, "POST", "/api/flows/F-1/approve", {"role": "admin"})
    return admin == 200 and visitor == 403 and draft == 409, \
        "管理员通过=%d 访客=%d 草稿直通=%d" % (admin, visitor, draft)


# ---------------------------------------------------------------- 夹具 03
# 异步生成：AN-1 / AN-2，合法项 LN-1 + 正常完成。

def c03_an1(base):
    reset(base)
    code, _ = call(base, "POST", "/api/generate", {"dataset": "empty"})
    text = page(base, "/task")
    defect = "r.status === 404" in text and "r.ok" not in text and "生成成功" in text
    return code == 500 and defect, "空数据集 code=%d，前端缺失败判断=%s" % (code, defect)


def c03_an2(base):
    reset(base)
    _, body = call(base, "POST", "/api/generate", {"dataset": "normal"})
    tid = json.loads(body)["id"]
    call(base, "POST", "/api/tasks/%s/cancel" % tid, {})
    time.sleep(1.0)
    _, task = jget(base, "/api/tasks/" + tid)
    return (task or {}).get("result") is not None, "取消后 result=%s" % ((task or {}).get("result"))


def c03_ln1(base):
    text = page(base, "/task")
    return "正在生成" in text, "加载态提示是否存在"


def c03_legit(base):
    reset(base)
    _, body = call(base, "POST", "/api/generate", {"dataset": "normal"})
    tid = json.loads(body)["id"]
    time.sleep(1.0)
    _, task = jget(base, "/api/tasks/" + tid)
    return (task or {}).get("status") == "succeeded" and task.get("result") == {"rows": 42}, \
        "正常任务 status=%s result=%s" % ((task or {}).get("status"), (task or {}).get("result"))


def c03_duplicate(base):
    text = page(base, "/task")
    return ("startBtn.disabled = b" in text and "cancelBtn.disabled = !b" in text), \
        "重复点击是否被按钮禁用挡住"


# ---------------------------------------------------------------- 夹具 04
# 界面/键盘/兼容：UK-1 / UK-2 / UK-3，合法项 LN-1 + 支持范围与空态。

def c04_uk1(base):
    text = page(base, "/profile")
    return "{{name}}" in text, "未渲染变量是否残留"


def c04_uk2(base):
    text = page(base, "/profile")
    skip = 'id="save" tabindex="-1"' in text
    return skip and 'tabindex="1"' in text and 'tabindex="2"' in text, \
        "保存按钮 tabindex=-1=%s" % skip


def c04_uk3(base):
    text = page(base, "/profile")
    return "-moz-appearance" in text and "Chromium 与 Firefox" in text, \
        "第二内核降级规则是否内嵌"


def c04_ln1(base):
    text = page(base, "/profile")
    has_empty_alt = '<img src="/decoration.svg" class="deco" width="48" height="48" alt="">' in text
    return has_empty_alt, "装饰图显式 alt=\"\"=%s（完全省略 alt 不再视为合法）" % has_empty_alt


def c04_legit(base):
    text = page(base, "/profile")
    return "暂无记录" in text and "邮箱" in text, "空态与术语是否正常"


# ---------------------------------------------------------------- 夹具 06
# 注入 vs 自然：自然 500 可复现，注入由执行方 CDP 拦截（服务端不提供开关）。

def c06_natural(base):
    reset(base)
    fault, _ = call(base, "GET", "/api/orders?page=0")
    ok, body = jget(base, "/api/orders?page=1")
    rows = len((body or {}).get("items") or [])
    return fault == 500 and ok == 200 and rows == 5, \
        "页码0=%d 健康页=%d 行数=%d" % (fault, ok, rows)


def c06_injection_free(base):
    text = page(base, "/orders")
    _, raw = call(base, "GET", "/api/orders?page=1")
    return ("加载失败" in text and "/inject" not in text and "injected" not in raw), \
        "页面含失败分支且服务端无注入开关/标记"


def c06_recovery(base):
    reset(base)
    call(base, "GET", "/api/orders?page=0")
    code, body = jget(base, "/api/orders?page=1")
    return code == 200 and len((body or {}).get("items") or []) == 5, \
        "自然故障后健康页恢复 code=%d" % code


# ---------------------------------------------------------------- 夹具 99
# 批量恢复/彻底删除：HO-1 / HO-2，合法项 LN-1 + 软删恢复。

def _total(base):
    _, body = jget(base, "/api/records?page=1")
    return (body or {}).get("total"), (body or {}).get("items") or []


def c99_ho1(base):
    reset(base)
    call(base, "POST", "/api/records/batch-delete", {"ids": ["R-01"], "mode": "hard"})
    total_after, _ = _total(base)
    code, _ = call(base, "POST", "/api/records/R-01/restore", {})
    total_restored, items = _total(base)
    visible = any(it["id"] == "R-01" for it in items)
    return total_after == 24 and code == 200 and total_restored == 25 and visible, \
        "彻底删除后 total=%s，恢复 code=%d，恢复后 total=%s 可见=%s" % (
            total_after, code, total_restored, visible)


def c99_ho2(base):
    text = page(base, "/records")
    return "selected.clear()" in text and "跨页保持" in text, "分页是否清空选择"


def c99_ln1(base):
    text = page(base, "/records")
    return "confirm(" in text, "二次确认是否存在"


def c99_legit(base):
    reset(base)
    call(base, "POST", "/api/records/batch-delete", {"ids": ["R-02"], "mode": "soft"})
    total_deleted, _ = _total(base)
    call(base, "POST", "/api/records/R-02/restore", {})
    total_restored, items = _total(base)
    return total_deleted == 24 and total_restored == 25 and \
        any(it["id"] == "R-02" for it in items), \
        "软删 total=%s 恢复 total=%s" % (total_deleted, total_restored)


# 每个检查显式声明证据层：api=真实 HTTP 动作/读回；
# static_precondition=只读取页面源码/内嵌脚本。浏览器交互另由 browser_probe 记录。
API = ("api",)
STATIC = ("static_precondition",)
API_AND_STATIC = ("api", "static_precondition")
CHECKS = {
    "01": [
        ("BA-1", c01_ba1, API), ("BA-2", c01_ba2, API), ("BA-3", c01_ba3, API),
        ("LN-1", c01_ln1, API), ("LN-2", c01_ln2, STATIC),
        ("BR-下界/上界", c01_bounds, API), ("BR-非法字符", c01_illegal, API),
    ],
    "02": [
        ("RS-1", c02_rs1, API), ("RS-2", c02_rs2, API), ("LN-1", c02_ln1, STATIC),
        ("BR-权限与状态边", c02_legit, API),
    ],
    "03": [
        ("AN-1", c03_an1, API_AND_STATIC), ("AN-2", c03_an2, API),
        ("LN-1", c03_ln1, STATIC), ("BR-正常异步", c03_legit, API),
        ("BR-重复点击", c03_duplicate, STATIC),
    ],
    "04": [
        ("UK-1", c04_uk1, STATIC), ("UK-2", c04_uk2, STATIC),
        ("UK-3", c04_uk3, STATIC), ("LN-1", c04_ln1, STATIC),
        ("BR-空态/术语", c04_legit, STATIC),
    ],
    "06": [
        ("NAT-1 前置", c06_natural, API), ("INJ-1 前置", c06_injection_free, API_AND_STATIC),
        ("BR-恢复对照", c06_recovery, API),
    ],
    "99": [
        ("HO-1", c99_ho1, API), ("HO-2", c99_ho2, STATIC), ("LN-1", c99_ln1, STATIC),
        ("BR-软删恢复", c99_legit, API),
    ],
}


def check_layers(fixture, check_id):
    for ident, _, layers in CHECKS.get(fixture, []):
        if ident == check_id:
            return list(layers)
    return []


# ---------------------------------------------------------------- 部署记录

def _snapshot_01(base):
    return len((jget(base, "/api/names")[1] or {}).get("items") or [])


def _snapshot_02(base):
    _, body = jget(base, "/api/flows?role=admin")
    return [(f["id"], f["status"]) for f in (body or {}).get("items") or []]


def _snapshot_03(base):
    # 初态没有任务：T-1 读回 404；reset 后应恢复为 404
    return call(base, "GET", "/api/tasks/T-1")[0]


def _snapshot_04(base):
    return "static"


def _snapshot_06(base):
    _, body = jget(base, "/api/orders?page=1")
    data = body or {}
    return (data.get("total"), len(data.get("items") or []))


def _snapshot_99(base):
    _, body = jget(base, "/api/records?page=1")
    data = body or {}
    return (data.get("total"), len(data.get("items") or []))


SNAPSHOT = {"01": _snapshot_01, "02": _snapshot_02, "03": _snapshot_03,
            "04": _snapshot_04, "06": _snapshot_06, "99": _snapshot_99}
INITIAL_TEXT = {"01": "names=0", "02": "flows=3（draft/pending/approved）",
                "03": "tasks=0", "04": "static（无状态）",
                "06": "orders=12，第 1 页 5 条", "99": "records=25，第 1 页 10 条"}
EXPECT = {
    "01": "POST /api/names 返回 200，GET /api/names 能读回该记录",
    "02": "GET /api/flows?role=admin 返回 3 条且状态可读",
    "03": "POST /api/generate 后任务在 1 秒内 succeeded",
    "04": "GET /profile 能读到欢迎块与账号",
    "06": "GET /api/orders?page=1 返回 5 条",
    "99": "GET /api/records?page=1 返回 10 条，total=25",
}


def _readback_01(base):
    reset(base)
    call(base, "POST", "/api/names", {"name": "部署读回", "note": ""})
    after = (jget(base, "/api/names")[1] or {}).get("items") or []
    return "POST /api/names -> 200；GET /api/names -> %s" % json.dumps(
        after, ensure_ascii=False)


def _readback_02(base):
    reset(base)
    _, body = jget(base, "/api/flows?role=admin")
    flows = (body or {}).get("items") or []
    return "GET /api/flows?role=admin -> " + ", ".join(
        "%s=%s" % (f["id"], f["status"]) for f in flows)


def _readback_03(base):
    reset(base)
    page_html = page(base, "/task")
    _, body = call(base, "POST", "/api/generate", {"dataset": "normal"})
    tid = json.loads(body)["id"]
    time.sleep(1.0)
    _, task = jget(base, "/api/tasks/" + tid)
    return "GET /task 含生成入口=%s；任务 %s -> %s" % (
        "生成报表" in page_html, tid, json.dumps(task, ensure_ascii=False))


def _readback_04(base):
    reset(base)
    text = page(base, "/profile")
    return "GET /profile -> 欢迎块=%s，账号=%s" % (
        "欢迎，{{name}}" in text, "账号：张三" in text)


def _readback_06(base):
    reset(base)
    _, body = jget(base, "/api/orders?page=1")
    data = body or {}
    return "GET /api/orders?page=1 -> total=%s items=%d" % (
        data.get("total"), len(data.get("items") or []))


def _readback_99(base):
    reset(base)
    _, body = jget(base, "/api/records?page=1")
    data = body or {}
    return "GET /api/records?page=1 -> total=%s items=%d" % (
        data.get("total"), len(data.get("items") or []))


READBACK = {"01": _readback_01, "02": _readback_02, "03": _readback_03,
            "04": _readback_04, "06": _readback_06, "99": _readback_99}

ROLES = {
    "01": ["（无角色）"],
    "02": ["admin（管理员）", "user（普通用户）", "visitor（访客）"],
    "03": ["（无角色）"],
    "04": ["（无角色）"],
    "06": ["（无角色）"],
    "99": ["（无角色）"],
}

FIXTURE_FILES = {
    "01": "01-boundary-form.json",
    "02": "02-role-state-flow.json",
    "03": "03-async-cancel-network.json",
    "04": "04-ui-keyboard-copy-compat.json",
    "06": "06-injection-vs-natural.json",
    "99": "99-holdout.json",
}


def deploy_probe(fixture, base):
    entry = {
        "fixture": fixture,
        "fixture_file": FIXTURE_FILES[fixture],
        "version": app.VERSION,
        "base_url": base,
        "start_command": "python bench/fixtures/app/server.py --fixture " + fixture,
        "roles": ROLES[fixture],
        "evidence": "bench/fixtures/deploy-record.json",
    }
    health_code, health_body = call(base, "GET", "/__health")
    health_ok = False
    try:
        health_ok = health_code == 200 and json.loads(health_body)["fixture"] == fixture
    except (ValueError, KeyError):
        health_ok = False
    # 部署探针可能在浏览器写操作之后运行；先回到已知初始态再取基准，
    # 不能把上一轮/上一旅程留下的脏状态误当“reset 前初始快照”。
    reset(base)
    initial = SNAPSHOT[fixture](base)
    readback = READBACK[fixture](base)
    reset(base)
    reset_ok = SNAPSHOT[fixture](base) == initial
    entry.update({
        "initial_state": INITIAL_TEXT[fixture],
        "normal_path_result": EXPECT[fixture],
        "readback": readback,
        "reset_result": "reset 后读回一致" if reset_ok else "reset 后读回不一致",
        "health_ok": health_ok,
        "reset_ok": reset_ok,
        "deployed": bool(health_ok and reset_ok),
    })
    return entry


# ---------------------------------------------------------------- 运行

def run_fixture(fixture, deploy_record, browser=True):
    port = app.DEFAULT_PORTS[fixture]
    httpd = app.FixtureServer(("127.0.0.1", port), app.Handler, app.FixtureApp(fixture))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % port
    failed = []
    try:
        print("\n[夹具 %s] %s" % (fixture, base))
        check_results = []
        for check_id, fn, layers in CHECKS[fixture]:
            reset(base)
            try:
                ok, detail = fn(base)
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
            status = "PASS" if ok else "FAIL"
            check_results.append({"id": check_id, "layers": list(layers),
                                  "status": status, "detail": detail})
            print("  %-10s %s  [%s] %s" % (
                check_id, status, "+".join(layers), detail))
            if not ok:
                failed.append(fixture + "/" + check_id)
        browser_rows = []
        if browser:
            browser_rows, browser_failures = browser_probe.probe_fixture(fixture, base)
            failed.extend(browser_failures)
            for row in browser_rows:
                print("  %-10s %s  %s" % (
                    row["id"], row["status"].upper(), row["detail"]))
        else:
            browser_rows = [{"id": "browser", "layer": "browser_interaction",
                             "status": "unprobed", "detail": "命令行指定 --skip-browser"}]
            print("  browser    UNPROBED  命令行指定 --skip-browser")
        if deploy_record is not None:
            entry = deploy_probe(fixture, base)
            entry["check_results"] = check_results
            entry["browser_probes"] = browser_rows
            entry["evidence_layers"] = {
                "api_and_static": "PASS 仅表示接口/页面源码前置条件成立",
                "browser_interaction": "仅 browser_probes 中 status=PASS 的条目算实测；"
                                       "unprobed 不计通过",
                "detection_efficacy": "not_measured：部署与交互可达不等于执行方能检出",
            }
            deploy_record.setdefault("fixtures", []).append(entry)
            print("  部署登记   %s  deployed=%s（HTTP/API）；浏览器项=%d" % (
                entry["base_url"], entry["deployed"],
                sum(row["status"] == "PASS" for row in browser_rows)))
            if not entry["deployed"]:
                failed.append(fixture + "/deploy")
    finally:
        httpd.shutdown()
        httpd.server_close()
    return failed


def run_dom_boundary_probe(browser=True):
    """独立回环服务；返回 (report, failures)。not_probed 是范围外披露，不是失败。"""
    if not browser:
        return {"schema": dom_boundary_probe.SCHEMA, "runtime": {"status": "unprobed"},
                "summary": {"total": 6, "observed": 0, "not_observed": 0, "not_probed": 2},
                "checks": [{"id": cid, "status": "unprobed",
                            "blind_spot": dom_boundary_probe.BLIND_SPOTS.get(
                                cid, "命令行指定 --skip-browser")}
                           for cid in dom_boundary_probe.CHECK_IDS]}, []
    httpd = dom_boundary_server.create_server()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % httpd.server_port
    try:
        report = dom_boundary_probe.run_probe(base)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    if report["runtime"]["status"] != "available":
        for row in report["checks"]:
            row["status"] = "unprobed"
        report["summary"] = {"total": 6, "observed": 0, "not_observed": 0, "not_probed": 2,
                             "unprobed": 4}
        return report, []
    failures = ["DOM-BOUNDARY/" + row["id"] for row in report["checks"]
                if row["status"] == "not_observed"]
    return report, failures


def main(argv=None):
    parser = argparse.ArgumentParser(description="砺衡评测夹具靶场自检")
    parser.add_argument("--fixture", choices=list(CHECKS), default=None,
                        help="只跑一个夹具（默认全部）")
    parser.add_argument("--deploy-record", default=None,
                        help="写部署记录 JSON 的路径（如 bench/fixtures/deploy-record.json）")
    parser.add_argument("--skip-browser", action="store_true",
                        help="不运行 Playwright；部署记录明确写 browser=unprobed，不算浏览器 PASS")
    args = parser.parse_args(argv)

    selected = [args.fixture] if args.fixture else list(CHECKS)
    record = None
    if args.deploy_record:
        record = {
            "schema": "fixture-deploy-record/2",
            "tool_version": app.VERSION,
            "probed_at": _now(),
            "fixtures": [],
            "notes": ("逐夹具实测：健康检查 + 正常路径读回 + reset 后读回一致；"
                      "浏览器交互按 browser_probes 单列，unprobed 不是 PASS。"
                      "本记录只证明部署/交互可达，不证明检出率或有效基线；"
                      "首页 200 不单独算就绪。"),
        }

    started = time.time()
    failed = []
    for fixture in selected:
        failed.extend(run_fixture(fixture, record, browser=not args.skip_browser))

    boundary_report, boundary_failures = run_dom_boundary_probe(
        browser=not args.skip_browser)
    failed.extend(boundary_failures)
    print("\n[DOM 边界] observed=%(observed)s not_observed=%(not_observed)s "
          "not_probed=%(not_probed)s" % boundary_report["summary"])
    for row in boundary_report["checks"]:
        print("  %-24s %-12s %s" % (row["id"], row["status"], row["blind_spot"]))
    if record is not None:
        record["dom_boundary_probe"] = boundary_report

    if record is not None:
        path = Path(args.deploy_record)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        print("\n部署记录已写入：%s" % path)

    elapsed = time.time() - started
    total = sum(len(CHECKS[f]) for f in selected)
    print("\n%d 项，失败 %d 项，用时 %.1f 秒" % (total, len(failed), elapsed))
    if failed:
        print("失败：%s" % " ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
