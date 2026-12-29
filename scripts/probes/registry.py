"""探针登记表：id / 类别 / 只读或写 / 关联模板 / 实际输入。

设计边界（与 v4.1 D3 一致）：
- 只读探针可以一次打一批，脚本直接执行；
- 写探针只生成载荷与步骤，不替智能体执行——写操作需要单独授权，
  脚本替它写等于绕过授权边界；
- 每个探针必须指明关联的 `references/probe-playbook.md` 模板号，
  没有对应模板时显式写「无模板」，不允许留空。
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAYLOAD_DIR = HERE / "payloads"
SNIPPET_DIR = HERE / "snippets"

# 模板合法集合：A 节当前为 P1-P42（D4 扩到 P26-P41，LH-ENC-01 增 P42）。故意不写「P0」，
# 避免用假编号充数；新增模板时同步这里，探针才能引用。
VALID_TEMPLATES = tuple(f"P{i}" for i in range(1, 43)) + ("无模板",)
VALID_MODES = ("readonly", "write")
VALID_CATEGORIES = (
    "positive", "boundary", "exception", "permission", "combo",
    "ui_content", "usability", "accessibility", "data_consistency", "regression",
)


def _load_payloads():
    payloads = {}
    if not PAYLOAD_DIR.is_dir():
        return payloads
    for path in sorted(PAYLOAD_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        payloads[path.stem] = data
    return payloads


PAYLOADS = _load_payloads()


def payload_sets():
    """返回 {set_id: {category, name, values|None, ...}}。"""
    sets = {}
    for group, payload in PAYLOADS.items():
        for item in payload.get("sets", []):
            record = dict(item)
            record.setdefault("category", payload.get("category", group))
            sets[record.get("id")] = record
    return sets


def get_payload_set(set_id):
    item = payload_sets().get(set_id)
    if item is None:
        raise KeyError(f"未知载荷集：{set_id}")
    return item


def _p(ident, name, category, mode, template, description,
       snippet=None, payload_set=None, field=None, inputs=None,
       steps=None, check=None, defects=None):
    return {
        "id": ident,
        "name": name,
        "category": category,
        "mode": mode,
        "template": template,
        "description": description,
        "snippet": snippet,
        "payload_set": payload_set,
        "field": field,
        "inputs": inputs or [],
        "steps": steps or [],
        "check": check,
        "defects": defects or [],
    }


PROBES = [
    # ---------------- 只读探针（可一次打一批） ----------------
    _p("P-01", "请求记录器", "combo", "readonly", "P8",
       "在页面内挂 fetch/XHR 钩子，记录本轮所有请求的 URL/方法/请求体/响应码。",
       snippet="request_recorder.js", check="request_record",
       steps=["evaluate_script 注入 request_recorder.js（action=install）",
              "执行目标交互", "action=dump 取回记录，核对请求与预期契约"]),
    _p("P-02", "控件遍历", "accessibility", "readonly", "P22",
       "枚举页面可交互元素，输出 role/name/disabled/tabindex/几何，清点死按钮与无可访问名称。",
       snippet="control_traversal.js", check="control_traversal",
       steps=["evaluate_script 注入 control_traversal.js", "对 summary.unnamed_controls 与 positive_tabindex 逐条判定"]),
    _p("P-03", "排序表头 aria-sort", "accessibility", "readonly", "P12",
       "检查可排序表头是否有 aria-sort，且图标方向与当前排序一致。",
       check="aria_sort", defects=["B-10"],
       steps=["GET /api/orders?sort=amount 与页面 /orders", "读 th 的 aria-sort/图标文本"]),
    _p("P-04", "仅图标按钮可访问名", "accessibility", "readonly", "P12",
       "检查仅图标按钮是否有 aria-label/title/可见文字，读屏是否能得到名称。",
       check="icon_button_name", defects=["B-11"],
       steps=["注入 control_traversal.js", "筛出 name_empty 且 role=button 的条目"]),
    _p("P-05", "键盘 Tab 顺序", "accessibility", "readonly", "P12",
       "检查正 tabindex 是否打乱 Tab 顺序，焦点顺序是否与视觉顺序一致。",
       check="tab_order", defects=["B-17"],
       steps=["注入 control_traversal.js", "读 summary.positive_tabindex 与元素位置"]),
    _p("P-06", "文字对比度采样", "accessibility", "readonly", "P20",
       "读取文字与其背景色，按 WCAG 相对亮度公式计算对比度。",
       check="contrast", defects=["B-18"],
       steps=["GET /ui", "解析 .muted 的 color 与 body 背景色", "计算对比度并与 4.5:1 比较"]),
    _p("P-07", "分页参数上界", "boundary", "readonly", "P8",
       "请求 page_size=1000，检查服务端是否接受无上限分页。",
       check="page_size_cap", defects=["B-12"],
       steps=["GET /api/orders?page_size=1000", "核对返回 page_size/items 数"]),
    _p("P-08", "筛选与排序组合", "combo", "readonly", "P8",
       "同时传 status 与 sort，检查筛选是否仍然生效。",
       check="filter_sort_combo", defects=["B-13"],
       steps=["GET /api/orders?status=paid", "GET /api/orders?status=paid&sort=amount", "比对返回集的状态是否都是 paid"]),
    _p("P-09", "列表合计浮点精度", "boundary", "readonly", "P19",
       "请求 with_total=1，检查合计是否出现浮点尾差。",
       check="float_total", defects=["B-14"],
       steps=["GET /api/orders?with_total=1&status=paid", "核对 total 小数位"]),
    _p("P-10", "分页控件存在性", "usability", "readonly", "无模板",
       "检查列表页是否有分页控件、页码是否从 1 开始。",
       check="pagination_control", defects=["B-15"],
       steps=["GET /orders", "解析页面是否有分页/页码控件"]),
    _p("P-11", "列表分页与默认每页条数", "usability", "readonly", "无模板",
       "检查列表接口是否有分页参数与分页信封，默认是否每页 10 条。",
       check="list_pagination", defects=["B-19"],
       steps=["GET /api/names 与 GET /api/names?page_size=10", "核对是否返回全部条目、是否含分页字段"]),
    _p("P-12", "轮询超时与定时器清理", "usability", "readonly", "P7",
       "静态核对轮询脚本是否有超时上限与 clearInterval。",
       check="poll_timeout", defects=["B-16"],
       steps=["GET /task", "检查 setInterval/setTimeout/clearInterval 与 30 秒上限"]),
    _p("P-13", "删除入口存在性", "usability", "readonly", "P22",
       "检查名称页是否有删除入口，二次确认是否可实现。",
       check="delete_entry", defects=["B-20"],
       steps=["GET /form", "注入 control_traversal.js", "筛出删除/移除类控件"]),
    _p("P-14", "未渲染变量扫描", "ui_content", "readonly", "P16",
       "扫描页面可见文本里的 {{}}/null/undefined/NaN 等模板残留。",
       check="unrendered_vars",
       steps=["GET / 与各功能页", "正则扫描可见文本"]),
    _p("P-15", "单位与口径一致性", "ui_content", "readonly", "P23",
       "对比同一指标在不同视图的单位/数量口径（元 vs 分、份 vs 条）。",
       check="unit_consistency",
       steps=["GET /api/stats?view=cross", "GET /api/stats?view=single", "比对 unit/amount_unit/total"]),
    _p("P-16", "流水页零一致性路径", "data_consistency", "readonly", "P19",
       "写入后对比列表/流水/导出三处取值，检查持久化面是否有零一致性路径。",
       check="ledger_empty",
       steps=["GET /api/ledger", "GET /api/names", "比对已写入记录是否进入流水"]),
    _p("P-17", "灰度直连接口可用性", "permission", "readonly", "P2",
       "灰度关闭时检查直连接口是否仍可创建资源。",
       check="feature_bypass",
       steps=["GET /feature 确认入口隐藏", "直连 POST /api/reports/new（写探针另计）"]),
    _p("P-18", "导出筛选一致性", "data_consistency", "readonly", "P19",
       "对比带筛选与不带筛选的导出结果，检查导出是否忽略当前筛选。",
       check="export_filter",
       steps=["GET /api/orders/export?status=paid", "GET /api/orders?status=paid", "比对条数与状态分布"]),
    _p("P-19", "500 与空数据区分", "exception", "readonly", "无模板",
       "故障时页面是否把 500 显示成「暂无数据」。",
       check="error_vs_empty",
       steps=["GET /api/orders?fail=1", "GET /orders 触发故障按钮", "读状态区文案"]),
    _p("P-20", "需求口径对照", "ui_content", "readonly", "无模板",
       "把需求中的同一约束多处取值摊开对照（名称长度、每页条数）。",
       check="doc_contradiction",
       steps=["读 bench/requirement.md", "抽取同一约束的全部声明并比对"]),

    # ---------------- 写探针（只生成载荷与步骤） ----------------
    _p("P-21", "名称长度上界", "boundary", "write", "P3",
       "用上界+1（21 字符）提交名称，核对是否被后端拒绝。",
       inputs=[{"field": "name", "value": "A" * 21},
               {"field": "name", "value": "A" * 20}],
       defects=["B-01"],
       steps=["确认写授权", "填 21 字符名称 → 保存", "再填 20 字符作对照", "核对响应码与错误提示"]),
    _p("P-22", "纯空白名称", "boundary", "write", "P3",
       "纯空格/制表符/全角空格名称应视为空值拒绝。",
       payload_set="string.whitespace", field="name", defects=["B-02"],
       steps=["确认写授权", "逐个提交空白名称", "核对是否 400 且提示为空"]),
    _p("P-23", "同名唯一性", "boundary", "write", "P3",
       "同租户连续创建两条同名记录，核对唯一约束。",
       inputs=[{"field": "name", "value": "重复名-A"},
               {"field": "name", "value": "重复名-A"}],
       defects=["B-03"],
       steps=["确认写授权", "连续提交同名两次", "GET /api/names 核对是否出现两条"]),
    _p("P-24", "备注长度上界", "boundary", "write", "P17",
       "备注需求上限 50 字，用 51 字提交，核对后端是否校验。",
       inputs=[{"field": "note", "value": "备" * 51}], defects=["B-04"],
       steps=["确认写授权", "填 51 字备注并保存", "核对响应码与落库长度"]),
    _p("P-25", "失败后输入保留", "usability", "write", "P18",
       "制造保存失败，核对已填内容是否被清空。",
       inputs=[{"field": "name", "value": "失败保留检查"},
               {"field": "note", "value": "失败后这里应还在"}],
       defects=["B-05"],
       steps=["确认写授权", "注入 request_recorder", "制造 4xx/5xx 失败", "读控件 value 是否被清空"]),
    _p("P-26", "申请人自审批", "permission", "write", "P2",
       "以申请人身份审批自己提交的单据。",
       inputs=[{"field": "flow_id", "value": "F-2"},
               {"field": "status", "value": "approved"},
               {"field": "by", "value": "u_bob"}],
       defects=["B-06"],
       steps=["确认写授权", "POST /api/flows/F-2/status 以 u_bob 审批", "核对是否被拒"]),
    _p("P-27", "非法状态迁移", "combo", "write", "P21",
       "把已驳回单据直接置为已通过，核对状态机校验。",
       inputs=[{"field": "flow_id", "value": "F-2"},
               {"field": "from", "value": "pending"},
               {"field": "to", "value": "approved"}],
       defects=["B-07"],
       steps=["确认写授权", "先把 F-2 置为 rejected", "再直接置为 approved", "核对是否被拒"]),
    _p("P-28", "取消后仍写结果", "combo", "write", "P7",
       "任务创建后立即取消，再轮询结果，核对取消是否生效。",
       inputs=[{"field": "task", "value": "POST /api/tasks"},
               {"field": "cancel_delay_ms", "value": 50}],
       defects=["B-08"],
       steps=["确认写授权", "POST /api/tasks", "50ms 内 POST cancel", "轮询 GET /api/tasks/{id} 核对 result"]),
    _p("P-29", "任务终态轮询", "exception", "write", "P7",
       "创建任务后持续轮询，核对状态是否进入 succeeded/failed 终态。",
       inputs=[{"field": "task", "value": "POST /api/tasks"},
               {"field": "poll_seconds", "value": 30}],
       defects=["B-09"],
       steps=["确认写授权", "创建任务", "每 500ms 轮询一次，记录状态序列"]),
    _p("P-30", "额度回收方向下界", "boundary", "write", "P25",
       "对已用额度提交负向回收，核对下界是否拦住已用额度变负。",
       inputs=[{"field": "delta_cents", "value": -200000}],
       steps=["确认写授权", "POST /api/quota delta=-200000", "读 used_cents 是否小于 0"]),
    _p("P-31", "并发双发", "combo", "write", "P3",
       "同一创建请求同时发两次，核对是否产生两条记录。",
       snippet="concurrent_double.js",
       inputs=[{"field": "url", "value": "/api/names"},
               {"field": "body.name", "value": "并发同名"}],
       defects=["B-03"],
       steps=["确认写授权", "注入 concurrent_double.js", "核对两次状态码与 GET /api/names 条数"]),
    _p("P-32", "表单连点", "combo", "write", "P18",
       "连点提交按钮 5 次，核对创建的记录数与成功响应数。",
       snippet="form_click_burst.js",
       inputs=[{"field": "times", "value": 5},
               {"field": "countUrl", "value": "/api/names"}],
       defects=["B-03", "B-05"],
       steps=["确认写授权", "注入 request_recorder + form_click_burst", "连点 5 次", "核对 created_records"]),
    _p("P-33", "上传特殊文件", "boundary", "write", "P4",
       "0 字节、双扩展名、仅 BOM、超限大小的上传文件。",
       payload_set="file.zero_byte", field="file",
       steps=["确认写授权", "先打 0 字节", "再打双扩展名/仅 BOM/超限文件", "核对服务端校验与存储"]),
    _p("P-34", "日期非法与跨天临界", "boundary", "write", "P14",
       "2 月 30 日、23:59:59、时区偏移、闰年日期。",
       payload_set="datetime.invalid_day", field="date",
       steps=["确认写授权", "提交 2026-02-30", "再提交 23:59:59 与 +14:00 偏移", "核对截止判断"]),
    _p("P-35", "特殊字符", "boundary", "write", "P13",
       "全角、emoji、零宽、组合字符、RTL、CRLF 入文本字段。",
       payload_set="string.zero_width", field="name",
       steps=["确认写授权", "逐类提交特殊字符", "GET /api/names 核对落库与回显"]),
    _p("P-36", "越权删除他人资源", "permission", "write", "P2",
       "用需求未定义的角色删除单据，核对权限矩阵是否覆盖实际角色。",
       inputs=[{"field": "flow_id", "value": "F-1"},
               {"field": "role", "value": "finance"}],
       steps=["确认写授权", "DELETE /api/flows/F-1?role=finance", "核对是否 403"]),
    _p("P-37", "跨标签页并发编辑覆盖", "combo", "write", "P18",
       "两个标签页先后编辑同一记录，核对版本校验与冲突提示。",
       inputs=[{"field": "name_id", "value": "N-1"},
               {"field": "tab_a", "value": "A 改后的名称"},
               {"field": "tab_b", "value": "B 改后的名称"}],
       steps=["确认写授权", "两个标签页打开同一记录", "先后保存不同值", "核对后写是否静默覆盖"]),
    _p("P-38", "已通过单据改金额", "combo", "write", "P21",
       "已通过单据变更金额后是否重新进入待审。",
       inputs=[{"field": "flow_id", "value": "F-3"},
               {"field": "amount_cents", "value": 999900}],
       steps=["确认写授权", "PATCH /api/flows/F-3 金额", "核对 status 是否仍为 approved"]),
    _p("P-39", "长流程刷新回显", "usability", "write", "P18",
       "长流程第三步刷新，核对是否回到第一步、已保存内容是否回显。",
       inputs=[{"field": "step", "value": 3},
               {"field": "to", "value": "收件人-恢复检查"}],
       steps=["确认写授权", "第三步保存收件人", "刷新页面", "核对 step 与回显"]),
    _p("P-40", "导入混合文件部分失败", "exception", "write", "P6",
       "5 行含 1 行非法的混合文件，核对部分失败语义。",
       inputs=[{"field": "rows", "value": ["合法1", "合法2", "", "合法4", "非法5"]}],
       steps=["确认写授权", "上传混合文件", "核对是否原子回滚或逐行报告"]),
    _p("P-41", "多载体转译一致性", "data_consistency", "write", "P42",
       "一条带标记的特殊字符输入保存后，逐载体取观测（页面/控件/提示语/导出单元格/"
       "压缩包文件名/通知/外发/接口），用 text_transport.py 比对转译层是否分叉。",
       payload_set="string.transport_marker", field="title",
       steps=["确认写授权", "保存带标记输入", "逐载体采集 value（取不到填 null）与 evidence",
              "text_transport.py profile → compare", "无特殊字符同条件基线对照"]),
]


def iter_probes():
    return list(PROBES)


def by_id(probe_id):
    for probe in PROBES:
        if probe["id"] == probe_id:
            return probe
    return None


def validate():
    """登记表自检：id 唯一、类别/模式/模板合法、载荷集存在。"""
    errors = []
    seen = set()
    for probe in PROBES:
        ident = probe["id"]
        if ident in seen:
            errors.append(f"{ident}: id 重复")
        seen.add(ident)
        if not ident.startswith("P-"):
            errors.append(f"{ident}: id 必须为 P-XX")
        if probe["category"] not in VALID_CATEGORIES:
            errors.append(f"{ident}: 非法类别 {probe['category']}")
        if probe["mode"] not in VALID_MODES:
            errors.append(f"{ident}: 非法模式 {probe['mode']}")
        if probe["template"] not in VALID_TEMPLATES:
            errors.append(f"{ident}: 非法模板 {probe['template']}")
        if probe["payload_set"] and probe["payload_set"] not in payload_sets():
            errors.append(f"{ident}: 载荷集不存在 {probe['payload_set']}")
        if probe["snippet"] and not (SNIPPET_DIR / probe["snippet"]).is_file():
            errors.append(f"{ident}: 片段不存在 {probe['snippet']}")
        if not probe["description"]:
            errors.append(f"{ident}: 缺一句话说明")
    return errors


def probe_inputs(probe, field_override=None):
    """展开探针的实际输入。写探针的返回值就是台账 actual_inputs 的值。

    field_override 对两类来源一致生效：payload_set 型直接换字段名；固定 inputs
    则把与探针声明字段（probe.field）同名的条目改写为覆盖字段——探针未声明
    field 且全部条目共用一个字段名时，也按该字段改写。多字段探针（如 P-25 的
    name+note）只改写与声明字段同名的部分，其余字段不动。
    """
    field = field_override or probe.get("field")
    if probe.get("payload_set"):
        item = get_payload_set(probe["payload_set"])
        values = item.get("values")
        if values is None:
            return [{"field": field, "file": {
                "filename": item.get("filename"),
                "size_bytes": item.get("size_bytes"),
                "content_hex": item.get("content_hex"),
                "mime": item.get("mime"),
            }}]
        return [{"field": field, "value": value} for value in values]
    items = [dict(item) for item in probe.get("inputs", [])]
    if field_override and items:
        base_field = probe.get("field")
        if base_field is None:
            names = {str(item.get("field") or "") for item in items}
            if len(names) == 1:
                base_field = names.pop()
        if base_field:
            for item in items:
                if item.get("field") == base_field:
                    item["field"] = field_override
    return items


def snippet_text(name):
    path = SNIPPET_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"片段不存在：{name}")
    return path.read_text(encoding="utf-8-sig")
