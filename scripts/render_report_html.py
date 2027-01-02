"""把五视角台账与采集证据渲染成单文件 HTML 报告；只读数据，不判定缺陷。

报告是阅读视图，数字全部来自 CSV 台账与 JSON 采集结果，不做手工改写。截图以
base64 内联，保证单文件搬移后图片不裂。数据本身仍以 CSV/JSON 原件为准，HTML
不替代台账，也不构成验收通过。

用法：
    python render_report_html.py --output report.html [--title T] [--subject S]
        --dataset "标注::台账.csv::门禁.json" [--dataset ...]
        [--screenshot "图片路径::标题::说明" ...] [--performance 摘要.json ...]
        [--lighthouse report.json ...] [--evidence-dir 证据目录] [--note 补充边界 ...]
        [--adjudication findings.jsonl]

约束：
- 数据集、截图、性能摘要、审计报告路径都必须存在，缺失即报错退出 2，不产半成品。
- 输出拒绝覆盖，父目录需存在；成功向 stdout 输出 JSON 摘要。
- 台账中同一记录的多视角合并展示，视角数量之和可大于候选总数，不是重复计数。
- 未采指标与缺失视角原样列出，不用 0 或“达标”代替未知。
- 提供裁决条目时逐条呈现缺陷详情（现象/复现步骤/预期/实际/证据）；确认缺陷缺字段
  显式标注“未提供”，不静默省略——渲染器只呈现原文，不判定缺陷。
"""
import argparse
import base64
import csv
import hashlib
import html
import json
import os
import re
from datetime import datetime
from pathlib import Path
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adjudication_semantics as sem  # noqa: E402

VIEWS = ("界面样式", "交互易用性", "基础无障碍", "功能", "性能")
RISK_LABELS = {"high": ("t-red", "高"), "medium": ("t-amber", "中"), "low": ("t-gray", "低")}
STATUS_LABELS = {"NOT_RUN": ("t-gray", "未执行"), "PASS": ("t-green", "通过"),
                 "FAIL": ("t-red", "不通过"), "BLOCKED": ("t-amber", "阻塞"),
                 "SKIPPED": ("t-gray", "跳过")}
COVERAGE_LABELS = {"available": ("t-green", "已采"), "partial": ("t-amber", "部分"),
                   "missing": ("t-amber", "缺失"), "not-collected": ("t-gray", "未采")}
# 与 execution_ledger.HEADLINE_SCHEMA 同值：schema 不一致即视为旧摘要，
# 回退推断并标注，不静默按新口径解读旧字段（字段语义可能已变）。
HEADLINE_SCHEMA = "ledger-headline/2"  # v1.55 R7：新增 blocked/uncovered；/1 旧摘要走版本不符回退并标注
ADJ_CLASS_LABELS = {"product_defect": ("t-red", "产品缺陷"),
                    "environment_failure": ("t-amber", "环境失败"),
                    "test_step_error": ("t-amber", "测试步骤错误"),
                    "requirement_issue": ("t-blue", "需求问题"),
                    "not_a_defect": ("t-gray", "非缺陷")}

CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f4f5f7;color:#1f2328;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;font-size:14px;line-height:1.65}
.wrap{max-width:1080px;margin:0 auto;padding:36px 24px 64px}
h1{font-size:23px;font-weight:600;margin:0 0 6px;letter-spacing:.2px}
h2{font-size:16px;font-weight:600;margin:34px 0 12px;padding-left:10px;border-left:3px solid #2f6feb}
h3{font-size:14px;font-weight:600;margin:18px 0 8px;color:#3d4349}
p{margin:8px 0}
.sub{color:#656d76;font-size:13px}
.card{background:#fff;border:1px solid #e2e5e9;border-radius:10px;padding:20px 22px;margin:12px 0}
.verdict{display:flex;gap:16px;align-items:flex-start;border-radius:10px;padding:18px 22px;margin:20px 0 8px;border:1px solid}
.v-amber{background:#fff8e6;border-color:#f0d48a}
.v-red{background:#fdeeee;border-color:#f0b4b4}
.v-green{background:#eef8ee;border-color:#b3ddb3}
.verdict .badge{flex:0 0 auto;font-weight:600;font-size:15px;padding:4px 12px;border-radius:6px;background:#8a6100;color:#fff}
.v-red .badge{background:#b32d2d}
.v-green .badge{background:#2c7a2c}
.verdict .body{flex:1}
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:14px 0 4px}
.kpi{background:#fff;border:1px solid #e2e5e9;border-radius:9px;padding:14px}
.kpi .n{font-size:22px;font-weight:600;line-height:1.2}
.kpi .l{font-size:12px;color:#656d76;margin-top:2px}
.kpi.warn .n{color:#8a6100}
.kpi.bad .n{color:#b32d2d}
.kpi.ok .n{color:#2c7a2c}
table{width:100%;border-collapse:collapse;font-size:13px;margin:10px 0 2px}
th{text-align:left;font-weight:600;color:#4a5157;background:#fafbfc;padding:9px 10px;border-bottom:1px solid #e2e5e9;white-space:nowrap}
td{padding:9px 10px;border-bottom:1px solid #eef0f2;vertical-align:top}
tr:last-child td{border-bottom:none}
code{font-family:"SFMono-Regular",Consolas,monospace;font-size:12px;background:#f2f4f6;padding:1px 5px;border-radius:4px}
.tag{display:inline-block;font-size:11px;padding:2px 7px;border-radius:4px;border:1px solid;white-space:nowrap}
.t-red{background:#fdeeee;border-color:#f0b4b4;color:#a12828}
.t-amber{background:#fff8e6;border-color:#f0d48a;color:#8a6100}
.t-green{background:#eef8ee;border-color:#b3ddb3;color:#2c7a2c}
.t-gray{background:#f2f4f6;border-color:#dfe3e7;color:#5a6268}
.t-blue{background:#eef4fd;border-color:#bcd4f5;color:#1f5bb5}
.shot{border:1px solid #dfe3e7;border-radius:8px;overflow:hidden;background:#fff;margin:10px 0}
.shot img{display:block;width:100%;height:auto}
.shot .cap{padding:9px 12px;background:#fafbfc;border-top:1px solid #eef0f2;font-size:12px;color:#5a6268}
.note{background:#fafbfc;border-left:3px solid #cfd4d9;padding:10px 14px;font-size:13px;color:#4a5157;margin:10px 0;border-radius:0 6px 6px 0}
ul{margin:8px 0;padding-left:22px}
li{margin:4px 0}
.foot{margin-top:40px;padding-top:16px;border-top:1px solid #e2e5e9;color:#8a9199;font-size:12px}
@media print{body{background:#fff}.card{break-inside:avoid}h2{break-after:avoid}}
"""


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def read_json(path, label):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"{label}不存在: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}不是合法JSON: {path} ({exc})") from exc


def read_findings(path, label):
    """读裁决条目文件：JSON 数组或 JSONL 均可，与 check-adjudication 的输入同一格式。"""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"{label}不存在: {path}")
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError(f"{label}必须是 JSON 数组或 JSONL: {path}")
        return data
    records = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label}第 {line_no} 行不是合法 JSON: {path} ({exc})") from exc
    return records


def read_ledger(path, label):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"{label}不存在: {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        columns = list(reader.fieldnames or [])
    if not rows:
        raise ValueError(f"{label}为空: {path}")
    required = ("view", "id", "action", "risk", "status")
    missing = [column for column in required if column not in columns]
    if missing:
        sample = "view,id,action,risk,status（可再带 desc/path_type/surf_id/method/oracle_source/evidence）"
        raise ValueError(f"{label}缺少列 {'、'.join(missing)}：{path}；"
                         f"现有列 {columns[:12]}{'…' if len(columns) > 12 else ''}；"
                         f"必填列应为 {sample}")
    return rows


def b64_image(path):
    with open(path, "rb") as handle:
        return "data:image/png;base64," + base64.b64encode(handle.read()).decode("ascii")


def sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def tag(mapping, key, default=None):
    cls, label = mapping.get(key, ("t-gray", default or key or "未知"))
    return f'<span class="tag {cls}">{esc(label)}</span>'


def parse_triple(spec, label):
    parts = spec.split("::")
    if len(parts) != 3 or not all(part.strip() for part in parts):
        hint = ("示例：" + ("桌面::执行结果.csv::探索门禁.json" if label == "--dataset"
                            else "evidence/shots/shot.png::标题::说明"))
        if label == "--dataset":
            hint += "（第 1 段=数据集标注，第 2 段=台账 CSV，第 3 段=含 gate 字段的门禁 JSON）"
        else:
            hint += "（第 1 段=图片路径，第 2 段=标题，第 3 段=说明）"
        raise ValueError(f"{label}需要 3 段且用 '::' 分隔，收到 {len(parts)} 段：{spec}；{hint}")
    return [part.strip() for part in parts]


def evidence_ref_html(ref, workspace_root, link_base):
    """工作区内真实文件型证据引用 → 脱敏相对路径链接；ID/越界/不存在保持文本。"""
    text = str(ref).strip()
    if not text or not workspace_root or not link_base:
        return None
    try:
        root = Path(workspace_root).resolve()
        path = Path(text)
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        path.relative_to(root)
    except (OSError, ValueError):
        return None
    if not path.is_file():
        return None
    try:
        rel = os.path.relpath(path, Path(link_base).resolve())
    except (OSError, ValueError):
        return None
    href = quote(Path(rel).as_posix(), safe="/._-")
    return f'<a href="{esc(href)}">{esc(text)}</a>'


def merge_records(rows):
    merged, order = {}, []
    for row in rows:
        ident = row["id"]
        if ident not in merged:
            merged[ident] = dict(row)
            merged[ident]["views"] = []
            order.append(ident)
        if row["view"] not in merged[ident]["views"]:
            merged[ident]["views"].append(row["view"])
    return [merged[ident] for ident in order]


CHECK_STATUS_LABELS = {
    "ok": "通过",
    "limited": "受限",
    "missing": "缺失",
    "unknown": "未知",
}
CHECK_STATUS_CLASS = {
    "ok": "v-green",
    "limited": "v-amber",
    "missing": "v-red",
    "unknown": "v-amber",
}


def _normalize_uncovered_items(headline):
    """把未覆盖项的非标准结构归一为可渲染条目，不补造条目明细。

    台账摘要的不同版本可能把 `headline.uncovered.items` 写成整数计数（而非条目
    列表），也可能在条目内部把 `items` 写成计数。渲染器遇到这些情况不能中断，
    也不能把计数误当成明细；归一后保留原计数，明细明确写 unknown。
    """
    uncovered = headline.get("uncovered")
    if not isinstance(uncovered, dict):
        return headline, ""
    raw = uncovered.get("items")
    notes = []
    if isinstance(raw, bool):
        return headline, ""
    if isinstance(raw, int):
        items = [{"source": "汇总计数（条目明细 unknown）", "count": raw, "items": []}]
        notes.append(f"未覆盖项仅提供整数计数 {raw}，已归一为一条汇总项；条目明细 unknown")
    elif isinstance(raw, list):
        items, changed = [], False
        for item in raw:
            if not isinstance(item, dict):
                items.append({"source": str(item), "count": 1, "items": []})
                changed = True
                continue
            details = item.get("items")
            if isinstance(details, list) or "items" not in item:
                items.append(item)
                continue
            fixed = dict(item)
            count = fixed.get("count")
            if isinstance(details, int) and not isinstance(details, bool):
                if count is None:
                    count = details
            elif count is None:
                count = 1
            fixed["count"] = count
            fixed["items"] = []
            source = str(fixed.get("source") or "未覆盖项")
            if "条目明细 unknown" not in source:
                fixed["source"] = f"{source}（条目明细 unknown）"
            items.append(fixed)
            changed = True
        if not changed:
            return headline, ""
        notes.append("未覆盖项中的计数型明细已归一，条目明细 unknown")
    else:
        return headline, ""
    result = dict(headline)
    result["uncovered"] = dict(uncovered)
    result["uncovered"]["items"] = items
    return result, "；".join(notes)


def load_headline(path):
    """读取台账摘要里的首屏事实。返回 (headline 或 None, 回退原因说明)。

    四种情形必须可区分，报告里也要能看出来：
    1. 提供了 summary、含 headline 且 schema 与当前一致 → 消费同一份事实（正常路径）；
    2. 提供了 summary 但缺 headline 字段（旧摘要）→ 回退推断并**标注缺字段**；
    3. 提供了 summary 但 headline.schema 与当前不符 → 回退推断并**标注版本不符**；
    4. 未提供 summary → 回退推断并**标注未提供台账摘要**。

    2/3/4 都必须显式说明，不能静默按渲染器自己的口径解读——否则报告首屏
    看起来照样完整，读者却不知道限制因素是推断的。

    第 3 种是本函数存在的关键理由：字段语义会随版本变（例如某个 status 从两态
    扩成四态），拿旧 schema 的字段按新口径渲染，会得出一个"看起来合规"的错结论。
    版本不符时宁可回退到台账原始记录，也不猜字段含义。
    """
    if not path:
        return None, "未提供台账摘要：首屏的完成范围与限档原因由报告渲染器按台账记录推断，非台账 summary 的口径"
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return None, f"台账摘要不可读（{exc}）：首屏限制因素由报告渲染器推断"
    if not isinstance(payload, dict):
        return None, "台账摘要格式非法：首屏限制因素由报告渲染器推断"
    headline = payload.get("headline")
    if not isinstance(headline, dict):
        return None, ("台账摘要缺首屏事实字段（headline）："
                      "首屏限制因素由报告渲染器按台账记录推断，非台账 summary 的口径")
    schema = str(headline.get("schema") or "").strip()
    if schema != HEADLINE_SCHEMA:
        shown = schema or "未标注"
        return None, (f"台账摘要的首屏事实版本不符（摘要 {shown}，本渲染器要求 {HEADLINE_SCHEMA}）："
                      "字段语义可能已变，首屏限制因素改由报告渲染器按台账记录推断，"
                      "请用同一版本重新生成 summary 后再渲染首屏")
    return _normalize_uncovered_items(headline)


def _collect_shots(specs, placement, findings):
    """解析 --screenshot 参数。返回 (shots_by_id, unplaced_html)。

    per_finding 模式下按截图标题里的条目 ID 归位到对应裁决条目；标题没有条目 ID
    或 ID 不在裁决文件中的截图放回「三、视觉证据」集中展示，不静默丢弃。
    """
    if placement == "per_finding" and findings is None:
        raise ValueError("--screenshot-placement per_finding 需要同时提供 --adjudication，"
                         "否则截图无法归位到裁决条目")
    shots_by_id, unplaced = {}, []
    known_ids = {str(f.get("id") or "").strip() for f in (findings or [])
                 if isinstance(f, dict)}
    for spec in specs or []:
        path, title, note = parse_triple(spec, "--screenshot")
        fragment = _shot_html(path, title, note)
        if placement != "per_finding":
            continue
        fid = _shot_finding_id(title)
        if fid and fid in known_ids:
            shots_by_id.setdefault(fid, []).append(fragment)
        else:
            unplaced.append(fragment)
    return shots_by_id, unplaced


def _first_screen_verdicts(ceiling_text, business):
    """首屏两个独立字段：门禁技术上限 vs 实测范围业务裁决，附固定口径说明。"""
    return (
        "<div class='verdict-line'><b>门禁技术结论上限：</b>"
        f"{esc(ceiling_text)}（取自台账 summary/headline 或门禁判定；未覆盖面以本上限为准）</div>"
        "<div class='verdict-line'><b>实测范围业务裁决：</b>"
        f"{esc(business.get('text') or '未计算')}</div>"
        "<div class='sub'>两者口径不同：门禁上限约束未覆盖面，业务裁决只针对已实测样本；"
        "未覆盖面结论以门禁上限为准，不得用任一字段覆盖另一字段。</div>"
    )


FINDING_ID_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*-\d+)(?![A-Za-z0-9])")
DEDUP_RELATION_TYPES = ("按链路拆分", "同源不同入口", "派生分账", "合并", "独立")


def _business_verdict(findings):
    """从裁决条目机械汇总「实测范围内」的业务裁决，与门禁上限分开呈现。

    只统计证据等级 E1 且分类为 product_defect 的条目；没有裁决明细时如实写「未计算」，
    不拿门禁上限冒充业务结论。必选验收失败数取 E1 缺陷所关联的去重 ac_ref。
    """
    if findings is None:
        return {"state": "not_computed",
                "text": "未提供裁决明细（--adjudication）：实测范围业务裁决未计算"}
    e1_defects = [f for f in findings if isinstance(f, dict) and sem.is_confirmed_defect(f)]
    ac_failed = sorted({str(f.get("ac_ref")).strip() for f in e1_defects
                        if str(f.get("ac_ref") or "").strip()})
    if e1_defects:
        ac_text = f"已证伪必选验收 {len(ac_failed)} 项（{'、'.join(ac_failed)}）" if ac_failed \
            else "有 E1 产品缺陷"
        return {"state": "fail", "defect_count": len(e1_defects), "failed_ac": ac_failed,
                "text": f"不通过（{ac_text} / E1 产品缺陷 {len(e1_defects)} 条）"}
    return {"state": "no_fail", "defect_count": 0, "failed_ac": [],
            "text": "已提供裁决条目中未见 E1 产品缺陷（以断言与证据复核为准）"}


def _shot_html(path, title, note):
    image = Path(path)
    if not image.is_file():
        raise ValueError(f"截图不存在: {path}")
    if image.stat().st_size == 0:
        raise ValueError(f"截图为空文件: {path}")
    return (f"<div class='shot'><img src='{b64_image(image)}' alt='{esc(title)}'>"
            f"<div class='cap'><b>{esc(title)}</b>　{esc(note)}　·　文件 "
            f"<code>{esc(image.name)}</code>　·　SHA-256 "
            f"<code>{sha256(image)[:16]}…</code></div></div>")


def _shot_finding_id(title):
    """从截图标题里取条目 ID：取第一个含数字后缀的编号（BUG-001 / REQ-ISSUE-001 等）。"""
    match = FINDING_ID_RE.search(str(title or ""))
    return match.group(1) if match else None


def _dedup_note_text(finding):
    note = str(finding.get("dedup_note") or "").strip()
    if not note:
        return ""
    relation = next((rel for rel in DEDUP_RELATION_TYPES if rel in note), None)
    return f"（关系：{relation}）{note}" if relation else note


def _plain_value(value):
    if isinstance(value, list):
        return "<ol>" + "".join(f"<li>{esc(str(item))}</li>" for item in value) + "</ol>" \
            if value else ""
    if value in (None, ""):
        return ""
    return esc(str(value))


def _refs_cell(refs, evidence_root, link_base, *, missing_tag="未提供证据引用"):
    refs = [str(r).strip() for r in refs or [] if str(r).strip()]
    if not refs:
        return f"<span class='tag t-amber'>{esc(missing_tag)}</span>"
    return " ".join(evidence_ref_html(r, evidence_root, link_base) or f"<code>{esc(r)}</code>"
                    for r in refs)


def _detail_table(finding, evidence_root, link_base, *, missing_required=False):
    """缺陷详情：四要素 + 位置/观察/依据/影响/建议/优先级/验证方法/证据引用。

    缺项如实标注「未提供」，不推断、不编造；文本全部转义，引用仅工作区内真实文件
    渲染为相对链接，无效/越界引用保持原文。
    """
    parts = ["<table><tr><th style='width:110px'>要素</th><th>内容</th></tr>"]
    for key, label in (("symptom", "现象"), ("reproduction_steps", "复现步骤"),
                       ("expected", "预期"), ("actual", "实际")):
        body = _plain_value(finding.get(key))
        if not body.strip():
            body = ("<span class='tag t-amber'>裁决条目未提供该字段</span>"
                    if missing_required else "<span class='tag t-gray'>未提供</span>")
        parts.append(f"<tr><td style='color:#656d76'>{esc(label)}</td><td>{body}</td></tr>")
    grade = finding.get("evidence_grade")
    observed = "是" if finding.get("page_observed") is True else "否/未标注"
    parts.append(f"<tr><td style='color:#656d76'>证据</td><td>"
                 f"等级 {esc(grade or '未标注')}　·　页面实测 {esc(observed)}</td></tr>")
    fields = sem.display_fields(finding)
    for key, label in sem.FIELD_LABELS:
        if key == "evidence_refs":
            value = _refs_cell(fields[key], evidence_root, link_base)
        else:
            value = _plain_value(fields.get(key)) or "<span class='tag t-gray'>未提供</span>"
        parts.append(f"<tr><td style='color:#656d76'>{esc(label)}</td><td>{value}</td></tr>")
    dedup_text = _dedup_note_text(finding)
    if dedup_text:
        parts.append(f"<tr><td style='color:#656d76'>去重关系</td><td>{esc(dedup_text)}</td></tr>")
    correction_text = sem.self_correction_text(finding)
    if correction_text:
        parts.append(f"<tr><td style='color:#656d76'>结论纠偏</td><td>{esc(correction_text)}</td></tr>")
    parts.append("</table>")
    return "".join(parts)


def _suggestion_table(findings, evidence_root, link_base, *, with_reason=False):
    headers = ["条目", "位置", "观察", "依据", "影响", "建议", "优先级", "验证方法", "证据引用"]
    if with_reason:
        headers.append("风险说明")
    parts = ["<table><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) + "</tr>"]
    for finding in findings:
        ident = finding.get("id") or "—"
        title = finding.get("title") or ""
        fields = sem.display_fields(finding)
        cells = [f"<code>{esc(str(ident))}</code>" + (f"<br>{esc(str(title))}" if title else "")]
        for key in ("location", "observation", "basis", "impact", "suggestion",
                    "priority", "verification_method"):
            value = _plain_value(fields.get(key)) or "<span class='tag t-gray'>未提供</span>"
            cells.append(value)
        cells.append(_refs_cell(fields["evidence_refs"], evidence_root, link_base,
                                missing_tag="未提供证据引用"))
        if with_reason:
            reasons = sem.risk_reasons(finding)
            cells.append(esc("；".join(reasons)) if reasons else "未提供")
        parts.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    parts.append("</table>")
    return "".join(parts)


def render_adjudication_section(findings, shots_by_id=None, *, evidence_root=None, link_base=None):
    """裁决条目详情节：确认缺陷逐条呈现四要素与证据；缺字段显式标注，不静默省略。

    非缺陷条目按展示语义分账：有影响与事实支撑的体验建议单列；依据不足留风险待补证；
    显式纯偏好排除；建议与风险都不计入确认缺陷、不影响业务裁决，也不重复列入非缺陷表。
    shots_by_id 仅由 per_finding 放置模式传入：{条目 ID: [截图 HTML 片段, …]}，
    对应截图内嵌在条目详情表格正下方；未提供时保持原样（截图集中在视觉证据节）。
    """
    parts = []
    add = parts.append
    shots_by_id = shots_by_id or {}
    summary = sem.summarize_findings(findings)
    groups = summary["groups"]
    defects = groups["confirmed_defect"]
    unconfirmed = groups["unconfirmed_defect"]
    suggestions = groups["experience_suggestion"]
    risks = groups["risk"]
    preferences = groups["excluded_preference"]
    others = groups["non_defect"]
    add("<h2>五、裁决条目与缺陷详情</h2><div class='card'>")
    add(f"<p class='sub'>{esc(sem.count_line(summary))}。"
        "详情取自裁决文件原文，渲染器只呈现、不判定；条目缺字段时显式标注「未提供」，"
        "不做推断补全。体验建议与风险均不计入确认缺陷数，不影响业务裁决。</p>")
    corrected = [f for f in findings or [] if isinstance(f, dict) and sem.self_correction(f)]
    if corrected:
        add("<h3>结论纠偏（反例校正）</h3>")
        for finding in corrected:
            fid = finding.get("id") or "—"
            info = sem.self_correction(finding)
            cid = f"（{esc(info['id'])}）" if info.get("id") else ""
            add(f"<p class='sub'><code>{esc(str(fid))}</code>{cid}："
                f"{esc(sem.self_correction_text(finding))}</p>")
    for index, finding in enumerate(defects, 1):
        ident = finding.get("id") or f"#{index}"
        add(f"<h3>{esc(str(ident))}　{tag(ADJ_CLASS_LABELS, finding.get('classification'))}</h3>")
        add(_detail_table(finding, evidence_root, link_base, missing_required=True))
        for shot in shots_by_id.get(str(ident), []):
            add(shot)
    if unconfirmed:
        add("<h3>未达确认条件的产品缺陷（待核实，不计入确认缺陷）</h3>")
        for index, finding in enumerate(unconfirmed, 1):
            ident = finding.get("id") or f"#{index}"
            support_blocked = sem.defect_support_blocks_confirmation(finding)
            add(f"<h4>{esc(str(ident))}　{tag(ADJ_CLASS_LABELS, finding.get('classification'))}"
                f"　<span class='tag t-amber'>"
                f"{'确认依据不足（待确认）' if support_blocked else '未达 E1 确认条件'}</span></h4>")
            support_text = sem.support_reason(finding) if support_blocked else ""
            if support_text:
                add(f"<p class='sub'><b>待确认原因</b>：{esc(support_text)}。"
                    "事实观察与证据引用按原文保留，不按确认缺陷计数。"
                    "可在补充依据后重新裁决，或保持待确认/风险。</p>")
            add(_detail_table(finding, evidence_root, link_base, missing_required=False))
            for shot in shots_by_id.get(str(ident), []):
                add(shot)
    if suggestions:
        add("<h3>体验建议（单列，不计缺陷，不影响验收结论）</h3>")
        add(_suggestion_table(suggestions, evidence_root, link_base))
        for finding in suggestions:
            for shot in shots_by_id.get(str(finding.get("id") or "—"), []):
                add(shot)
    if risks:
        add("<h3>风险（依据不足，待补证，不计缺陷，不影响验收结论）</h3>")
        add(_suggestion_table(risks, evidence_root, link_base, with_reason=True))
        for finding in risks:
            for shot in shots_by_id.get(str(finding.get("id") or "—"), []):
                add(shot)
    if preferences:
        ids = "、".join(str(f.get("id") or "—") for f in preferences)
        add(f"<p class='sub'>纯偏好条目 {len(preferences)} 条已排除出建议与缺陷计数：{esc(ids)}</p>")
    if others:
        add("<h3>非缺陷裁决条目</h3>"
            "<table><tr><th style='width:190px'>条目 ID</th><th style='width:110px'>分类</th>"
            "<th style='width:90px'>证据等级</th><th>说明</th></tr>")
        for finding in others:
            ident = finding.get("id") or "—"
            note = (finding.get("note") or finding.get("symptom")
                    or finding.get("description") or "")
            add(f"<tr><td><code>{esc(str(ident))}</code></td>"
                f"<td>{tag(ADJ_CLASS_LABELS, finding.get('classification'))}</td>"
                f"<td>{esc(finding.get('evidence_grade') or '—')}</td>"
                f"<td>{esc(str(note))}</td></tr>")
        add("</table>")
        for finding in others:
            ident = str(finding.get("id") or "—")
            for shot in shots_by_id.get(ident, []):
                add(f"<h3>{esc(ident)}　证据截图</h3>")
                add(shot)
    add("</div>")
    return "\n".join(parts)


def build(args):
    degraded = [str(x).strip() for x in (getattr(args, "degraded_reason", None) or []) if str(x).strip()]
    loaded = []
    for spec in args.dataset:
        raw_parts = spec.split("::")
        if len(raw_parts) == 2 and degraded and all(p.strip() for p in raw_parts):
            # 明确降级的阶段性报告：缺探索门禁输入时不伪造 gate，只呈现台账事实并显著标注。
            label, ledger_path = raw_parts[0].strip(), raw_parts[1].strip()
            rows = read_ledger(ledger_path, f"台账({label})")
            loaded.append({"label": label, "rows": rows, "gate": None, "missing_gate": True})
            continue
        datasets_spec = parse_triple(spec, "--dataset")
        label, ledger_path, gate_path = datasets_spec
        rows = read_ledger(ledger_path, f"台账({label})")
        gate = read_json(gate_path, f"门禁({label})")
        if not isinstance(gate.get("gate"), dict):
            top = list(gate.keys())[:8] if isinstance(gate, dict) else type(gate).__name__
            raise ValueError(
                f"门禁({label})缺少顶层 gate 字段：{gate_path}；现有顶层键 {top}；"
                "期望探索清单门禁（exploration_state.py 输出或含顶层 gate 对象的 JSON，"
                "样例见 --help），攻击覆盖/对抗门禁产物不适用")
        loaded.append({"label": label, "rows": rows, "gate": gate})
    if not loaded:
        raise ValueError("至少需要一个 --dataset")
    loaded_items = [item for item in loaded if isinstance(item.get("gate"), dict)]
    # 若至少有一个数据集提供了真实门禁，缺失门禁的数据集按空门禁语义处理（不参与交集）；
    # 全部缺失时 loaded_items 为空，下面所有门禁派生均明确留空，不伪造覆盖结论。

    records = merge_records([row for item in loaded for row in item["rows"]])
    if not records:
        raise ValueError("台账中没有任何记录")

    high_risk = sum(1 for row in records if row.get("risk") == "high")
    failed = sum(1 for row in records if row.get("status") == "FAIL")
    pending = sum(1 for row in records if row.get("status") == "NOT_RUN")
    view_counts = {}
    for row in records:
        for view in row["views"]:
            view_counts[view] = view_counts.get(view, 0) + 1
    missing_views = []
    per_dataset_missing = [set(item["gate"]["gate"].get("missing_views") or [])
                           for item in loaded_items]
    if per_dataset_missing:
        common = set.intersection(*per_dataset_missing) if len(per_dataset_missing) > 1 else per_dataset_missing[0]
        missing_views = [view for view in VIEWS if view in common]
    # 覆盖偏薄的视角：有台账记录但页面×状态单元不足，报告必须区分「有记录」与
    # 「已按下限覆盖」——两者混为一谈会把「清点过控件」表述成「已验收该视角」。
    per_dataset_thin = [set(item["gate"]["gate"].get("thin_views") or [])
                        for item in loaded_items]
    thin_views = []
    if per_dataset_thin:
        common_thin = (set.intersection(*per_dataset_thin)
                       if len(per_dataset_thin) > 1 else per_dataset_thin[0])
        thin_views = [view for view in VIEWS if view in common_thin]
    view_cells = {}
    # 旧版门禁产物没有 view_cells：此时整列都必须缺席，不能按 0 渲染——「0 个单元」
    # 与「该字段没采」在读者眼里都是 0，会把「有 8 条台账记录」读成「零覆盖」。
    cells_available = False
    for item in loaded_items:
        gate = item["gate"]["gate"]
        if "view_cells" in gate:
            cells_available = True
        for view, cells in (gate.get("view_cells") or {}).items():
            view_cells.setdefault(view, set()).update(cells)
    ceilings = []
    for item in loaded_items:
        ceiling = item["gate"]["gate"].get("verdict_ceiling")
        if ceiling and ceiling not in ceilings:
            ceilings.append(ceiling)

    performance_runs, not_available = [], []
    for spec in args.performance:
        payload = read_json(spec, "性能摘要")
        for run in payload.get("runs") or []:
            performance_runs.append(run)
        for entry in payload.get("notAvailable") or []:
            if entry not in not_available:
                not_available.append(entry)

    audits = []
    for spec in args.lighthouse:
        payload = read_json(spec, "审计报告")
        categories = payload.get("categories") or {}
        scores = []
        for key, label in (("accessibility", "无障碍"), ("best-practices", "最佳实践"), ("seo", "SEO")):
            if key in categories:
                raw = categories[key].get("score")
                scores.append((label, None if raw is None else int(round(raw * 100))))
        failed_audits = []
        for audit_id, audit in (payload.get("audits") or {}).items():
            if audit.get("score") == 0 and audit.get("scoreDisplayMode") not in ("notApplicable", "manual", "informative"):
                node = ""
                items = ((audit.get("details") or {}).get("items") or [])
                if items:
                    node = (items[0].get("node") or {}).get("selector") or ""
                failed_audits.append({"id": audit_id, "title": audit.get("title") or audit_id, "node": node})
        audits.append({"scores": scores, "failed": failed_audits})

    parts = []
    add = parts.append

    add('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">')
    add('<meta name="viewport" content="width=device-width,initial-scale=1">')
    add(f"<title>{esc(args.title)}</title><style>{CSS}</style></head><body><div class='wrap'>")
    add(f"<h1>{esc(args.title)}</h1>")
    add(f"<p class='sub'>{esc(args.subject)}　·　生成时间 {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        f"　·　被测地址 {esc(records[0].get('page_url', ''))}</p>")
    if degraded:
        add("<div class='card' style='border-color:#f0b4b4;background:#fff8f6'>"
            "<b>阶段性报告（非完整验收报告）</b>"
            "<p class='sub'>以下关键输入未提供或无法唯一确定，本页结论不完整，不得冒充完整验收报告：</p><ul>"
            + "".join(f"<li>{esc(reason)}</li>" for reason in degraded)
            + "</ul></div>")

    ceiling_text = " / ".join(ceilings) if ceilings else ("待核实（阶段性报告：缺门禁输入）" if degraded else "未给出")
    headline, headline_note = load_headline(getattr(args, "summary", None))
    adjudication_findings = None
    if getattr(args, "adjudication", None):
        adjudication_findings = read_findings(args.adjudication, "裁决条目")
    placement = getattr(args, "screenshot_placement", "section") or "section"
    shots_by_id, unplaced_shots = _collect_shots(args.screenshot, placement,
                                                 adjudication_findings)
    business = _business_verdict(adjudication_findings)
    reason_bits = []
    if pending:
        reason_bits.append(f"{pending} 项记录仍处于未执行状态")
    if missing_views:
        reason_bits.append("以下视角本轮无台账记录：" + "、".join(missing_views))
    if headline:
        # 正常路径：首屏直接消费台账摘要的首屏事实（完成范围 / 必查项 / 限档原因），
        # 不再由渲染器另算一套——各算一次必然漂移，且漂移方向通常是报好看的那个。
        scope = headline.get("completion_scope") or {}
        checks = headline.get("required_checks") or []
        limits = headline.get("limitation_reasons") or []
        ceiling_text = str(headline.get("verdict_ceiling") or ceiling_text)
        verdict_cls = ("v-red" if "不通过" in ceiling_text
                       else ("v-green" if ceiling_text == "通过" else "v-amber"))
        add(f"<div class='verdict {verdict_cls}'><div class='badge'>{esc(ceiling_text)}</div><div class='body'>")
        add(_first_screen_verdicts(ceiling_text, business))
        add(f"<div><b>完成范围：</b>{esc(scope.get('text') or '未提供完成范围')}</div>")
        if scope.get("can_claim_readonly_complete"):
            add("<div><b>可写「只读范围内已完成」</b>（必查项实际完成且无其他缺口）。</div>")
        limit_text = "；".join(str(item.get("text") or item) for item in limits) \
            or "未见未完成项或未提供证据的限制因素"
        add(f"<div class='sub'><b>限档原因：</b>{esc(limit_text)}。</div>")
        blocked = headline.get("blocked") or {}
        uncovered = headline.get("uncovered") or {}
        if blocked.get("faces"):
            add("<div class='sub'><b>已声明阻断（替代通道/条件见台账 baseline）：</b>"
                + esc("；".join(f"{f.get('name')}（{f.get('reason')}）" for f in blocked["faces"]))
                + "</div>")
        if uncovered.get("items"):
            add("<div class='sub'><b>未覆盖：</b>"
                + esc("；".join(f"{u.get('source')}（{u.get('count', len(u.get('items') or []))} 项）"
                                for u in uncovered["items"]))
                + "</div>")
        if checks:
            add("<table><tr><th style='width:150px'>必查项</th><th style='width:80px'>状态</th>"
                "<th>说明</th></tr>")
            for check in checks:
                status = str(check.get("status") or "unknown")
                add(f"<tr><td>{esc(check.get('label') or check.get('id'))}</td>"
                    f"<td class='{CHECK_STATUS_CLASS.get(status, 'v-amber')}'>"
                    f"{esc(CHECK_STATUS_LABELS.get(status, status))}</td>"
                    f"<td>{esc(check.get('detail') or '')}</td></tr>")
            add("</table>")
        add("<div class='sub'>台账中的候选未经复核前不计缺陷。</div></div></div>")
    else:
        verdict_cls = "v-red" if "不通过" in ceilings else ("v-green" if ceilings and "通过" in ceiling_text and "待核实" not in ceiling_text else "v-amber")
        add(f"<div class='verdict {verdict_cls}'><div class='badge'>{esc(ceiling_text)}</div><div class='body'>")
        add(_first_screen_verdicts(ceiling_text, business))
        add(f"<div class='sub'>{esc('；'.join(reason_bits) or '未见未执行记录或无记录视角，结论仍需人工断言复核')}。"
            "台账中的候选未经复核前不计缺陷。</div></div></div>")
    if headline_note:
        add(f"<div class='card'><b>首屏口径说明：</b>{esc(headline_note)}</div>")

    add("<div class='kpis'>")
    add(f"<div class='kpi'><div class='n'>{len(records)}</div><div class='l'>观察候选（去重）</div></div>")
    add(f"<div class='kpi warn'><div class='n'>{high_risk}</div><div class='l'>其中高风险</div></div>")
    add(f"<div class='kpi{' bad' if failed else ''}'><div class='n'>{failed}</div><div class='l'>台账记为不通过</div></div>")
    add(f"<div class='kpi'><div class='n'>{pending}</div><div class='l'>待执行复核</div></div>")
    first_score = next((score for audit in audits for label, score in audit["scores"] if label == "无障碍"), None)
    add(f"<div class='kpi{' warn' if first_score is not None and first_score < 100 else ''}'>"
        f"<div class='n'>{first_score if first_score is not None else '—'}</div><div class='l'>Lighthouse 无障碍</div></div>")
    add("</div>")

    add("<h2>一、测试范围与环境</h2><div class='card'><table>")
    add("<tr><th style='width:150px'>项目</th><th>实际值</th></tr>")
    rows = [
        ("被测地址", records[0].get("page_url", "")),
        ("应用版本标记", records[0].get("application_version", "")),
        ("执行环境", records[0].get("environment", "")),
        ("台账数据集", "；".join(item["label"] for item in loaded)),
        ("记录条数", f"{len(records)} 条（按 ID 去重）"),
    ]
    for key, value in rows:
        add(f"<tr><td style='color:#656d76'>{esc(key)}</td><td>{esc(value)}</td></tr>")
    add("</table></div>")

    add("<h2>二、五视角覆盖与门禁</h2><div class='card'>")
    add("<p class='sub'>同一记录可同时属于多个视角，因此各视角数量之和大于候选总数，这是设计如此，不是重复计数。</p>")
    add("<table><tr><th>视角</th><th style='width:90px'>本轮条目</th>"
        + ("<th style='width:130px'>页面×状态单元</th>" if cells_available else "")
        + "<th>状态</th></tr>")
    for view in VIEWS:
        count = view_counts.get(view, 0)
        if view in view_cells:
            cells_text = str(len(view_cells[view]))
        else:
            cells_text = "—"  # 该视角未采单元数，与「确实为 0 个」区分
        if count:
            if view in thin_views:
                state = "<span class='tag t-amber'>记录偏薄</span>"
            else:
                state = "<span class='tag t-blue'>有台账记录</span>"
        elif view in missing_views:
            state = "<span class='tag t-red'>本轮无记录</span>"
        else:
            state = "<span class='tag t-gray'>未纳入本次范围</span>"
        row = f"<tr><td>{esc(view)}</td><td>{count}</td>"
        if cells_available:
            row += f"<td>{cells_text}</td>"
        add(row + f"<td>{state}</td></tr>")
    add("</table>")
    add("<div class='note'>门禁规则：可执行候选未清空、或必查视角无记录时，技术结论上限只能是「待核实」；"
        "「记录偏薄」表示该视角有台账记录但页面×状态单元不足，相关结论不得按「已验收」表述。"
        + ("" if cells_available else "本报告的依据产物未提供页面×状态单元数据，该列不显示。") + "</div>")
    add("<h3>各数据集的门禁结果</h3><table><tr><th>数据集</th><th>候选数</th><th>待执行</th>"
        "<th>高风险待执行</th><th>缺失视角</th><th>门禁自身结论上限</th></tr>")
    for item in loaded:
        gate = (item.get("gate") or {}).get("gate") or {}
        add(f"<tr><td>{esc(item['label'])}</td><td>{esc((item.get('gate') or {}).get('planned', '') if item.get('gate') else '—')}</td>"
            f"<td>{esc(gate.get('ready_pending', '—' if not item.get('gate') else ''))}</td>"
            f"<td>{esc(gate.get('ready_high_risk', '—' if not item.get('gate') else ''))}</td>"
            f"<td>{esc('、'.join(gate.get('missing_views') or []) or ('—' if not item.get('gate') else '无'))}</td>"
            f"<td>{esc(gate.get('verdict_ceiling', '—' if not item.get('gate') else ''))}</td></tr>")
    add("</table>")
    add("<div class='note'>本表是<b>各数据集门禁自身</b>的判定，不是本页的技术结论上限。"
        "技术结论上限取自台账摘要的 headline（综合各门禁与执行事实），显示在首屏；"
        "两者口径不同，出现差异时<b>以首屏为准</b>。</div></div>")

    if args.screenshot:
        if placement == "per_finding":
            placed = sum(len(items) for items in shots_by_id.values())
            if placed:
                add(f"<div class='note'>本轮 {placed} 张证据图已按标题中的条目 ID 内嵌在"
                    "第五节对应裁决条目详情表格正下方，本页不再重复展示。</div>")
            if unplaced_shots:
                add("<h2>三、视觉证据（未匹配条目的截图）</h2>")
                add(f"<div class='sub'>以下 {len(unplaced_shots)} 张截图的标题未包含可归位的"
                    "裁决条目 ID，集中展示于此。</div>")
                for fragment in unplaced_shots:
                    add(fragment)
        else:
            add("<h2>三、视觉证据</h2>")
            for spec in args.screenshot:
                path, title, note = parse_triple(spec, "--screenshot")
                add(_shot_html(path, title, note))

    add("<h2>四、记录明细</h2><div class='card'>")
    add("<p class='sub'>以下为台账中的待复核线索，action 为下一步应执行的复核动作；未执行前不计缺陷。</p>")
    add("<table><tr><th style='width:190px'>记录 ID</th><th>所属视角</th><th style='width:56px'>风险</th>"
        "<th style='width:76px'>状态</th><th>下一步复核动作</th></tr>")
    for row in records:
        add(f"<tr><td><code>{esc(row['id'])}</code></td><td>{esc('、'.join(row['views']))}</td>"
            f"<td>{tag(RISK_LABELS, row.get('risk'))}</td><td>{tag(STATUS_LABELS, row.get('status'))}</td>"
            f"<td>{esc(row.get('action', ''))}</td></tr>")
    add("</table></div>")

    if adjudication_findings is not None:
        add(render_adjudication_section(
            adjudication_findings,
            shots_by_id=shots_by_id if placement == "per_finding" else None,
            evidence_root=getattr(args, "workspace_root", None),
            link_base=Path(args.output).resolve().parent if getattr(args, "output", None) else None,
        ))

    if audits:
        add("<h2>六、基础无障碍（外部审计）</h2><div class='card'>")
        for audit in audits:
            if audit["scores"]:
                add("<table><tr><th>类别</th><th style='width:120px'>得分</th></tr>")
                for label, score in audit["scores"]:
                    cls = "t-green" if score is not None and score >= 90 else ("t-amber" if score is not None and score >= 50 else "t-red")
                    add(f"<tr><td>{esc(label)}</td><td><span class='tag {cls}'>{score if score is not None else '—'}</span></td></tr>")
                add("</table>")
            if audit["failed"]:
                add("<h3>未通过项</h3><table><tr><th style='width:180px'>审计项</th><th>说明</th><th>命中节点</th></tr>")
                for entry in audit["failed"]:
                    node = f"<code>{esc(entry['node'])}</code>" if entry["node"] else "—"
                    add(f"<tr><td><code>{esc(entry['id'])}</code></td><td>{esc(entry['title'])}</td><td>{node}</td></tr>")
                add("</table>")
        add("<div class='note'>外部审计与只读脚本是两套独立证据，同一元素被两边同时命中时可互相印证，但仍需真实操作复核后才可定性。</div>")
        add("</div>")

    if performance_runs or not_available:
        add("<h2>七、性能（分族实测）</h2><div class='card'>")
        for run in performance_runs:
            add(f"<h3>{esc(run.get('kind', '未标注场景'))}</h3>")
            add("<table><tr><th style='width:200px'>指标</th><th style='width:120px'>观测值</th><th>说明</th></tr>")
            for metric in run.get("metrics") or []:
                add(f"<tr><td>{esc(metric.get('name', ''))}</td><td><b>{esc(metric.get('value', ''))}</b></td>"
                    f"<td>{esc(metric.get('note', ''))}</td></tr>")
            add("</table>")
        if not_available:
            add("<h3>未取得的数据</h3><ul>")
            for entry in not_available:
                add(f"<li>{esc(entry)}</li>")
            add("</ul>")
        add("<div class='note'>未采指标保持未知，不用 0 或“达标”代替；单次实验不外推真实用户分布。</div>")
        add("</div>")

    if args.evidence_dir:
        folder = Path(args.evidence_dir)
        if not folder.is_dir():
            raise ValueError(f"证据目录不存在: {folder}")
        files = sorted(name for name in os.listdir(folder) if (folder / name).is_file())
        add("<h2>八、证据文件与指纹</h2><div class='card'><table>")
        add("<tr><th>文件</th><th style='width:170px'>大小</th><th>SHA-256</th></tr>")
        for name in files:
            path = folder / name
            add(f"<tr><td><code>{esc(name)}</code></td><td>{path.stat().st_size:,} 字节</td>"
                f"<td><code>{sha256(path)[:32]}…</code></td></tr>")
        add("</table></div>")

    add("<h2>九、未测项与边界</h2><div class='card'><ul>")
    if missing_views:
        add(f"<li>以下视角本轮无台账记录：{esc('、'.join(missing_views))}，相关结论一概不成立。</li>")
    if thin_views:
        add(f"<li>以下视角有台账记录但覆盖偏薄（页面×状态单元不足）：{esc('、'.join(thin_views))}，"
            "不得表述为「已验收」，只能表述为「有记录、深度不足」。</li>")
    if pending:
        add(f"<li>{pending} 项记录仍为未执行，候选未经交互复核前不能认定为缺陷。</li>")
    for entry in not_available:
        add(f"<li>性能数据缺口：{esc(entry)}</li>")
    for note in args.note:
        add(f"<li>{esc(note)}</li>")
    add("<li>台账只记录观察与执行状态，业务结论仍以实际断言与证据内容复核为准。</li>")
    add("</ul></div>")

    add(f"<div class='foot'>本报告由台账 CSV 与采集 JSON 自动渲染，页面数字与台账一致，未手工改写。"
        f"报告为阅读视图，数据以 CSV 与 JSON 原件为准。生成于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}。</div>")
    add("</div></body></html>")
    return "\n".join(parts), len(records), adjudication_findings


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="把台账与采集证据渲染成单文件 HTML 报告",
        epilog=("典型调用示例：\n"
                "  python scripts/render_report_html.py --output report.html \\\n"
                "    --title \"验收报告\" --subject \"范围说明\" \\\n"
                "    --dataset \"执行台账::执行结果表.csv::exploration-gate.json\" \\\n"
                "    --summary ledger-summary.json --adjudication findings.jsonl \\\n"
                "    --screenshot \"evidence/shots/BUG-001.png::BUG-001 标题::说明\" \\\n"
                "    --screenshot-placement per_finding\n"
                "三段式参数必须用 '::' 分隔：--dataset 为 标注::台账CSV::门禁JSON；"
                "--screenshot 为 图片路径::标题::说明。台账 CSV 必填列 view/id/action/risk/status；"
                "门禁 JSON 必须含顶层 gate 对象（探索清单门禁，非攻击覆盖/对抗门禁产物）。"))
    parser.add_argument("--output", required=True)
    parser.add_argument("--title", default="网站验收测试报告")
    parser.add_argument("--subject", default="")
    parser.add_argument("--dataset", action="append", default=[],
                        help="标注::台账CSV::门禁JSON，可多次；门禁JSON须为探索清单门禁"
                             "（exploration_state.py 输出的整份报告，或含顶层 gate 字段的 JSON），"
                             "攻击覆盖结论等其它门禁产物不适用")
    parser.add_argument("--screenshot", action="append", default=[],
                        help="图片路径::标题::说明，可多次；图片以base64内联")
    parser.add_argument("--performance", action="append", default=[], help="性能摘要JSON，可多次")
    parser.add_argument("--lighthouse", action="append", default=[], help="外部审计报告JSON，可多次")
    parser.add_argument("--evidence-dir", default=None)
    parser.add_argument("--summary", default=None,
                        help="台账 summary JSON（execution_ledger.py summary 的输出）。"
                             "提供时首屏直接消费其 headline（完成范围/必查项状态/限档原因）；"
                             "未提供或缺 headline 字段时回退到渲染器推断，并在首屏如实标注")
    parser.add_argument("--adjudication", default=None,
                        help="裁决条目文件（findings JSONL/JSON 数组，与 phase_gate.py "
                             "check-adjudication 同一输入）。提供时渲染「裁决条目与缺陷详情」节，"
                             "确认缺陷逐条呈现现象/复现步骤/预期/实际与证据引用；建议与 "
                             "check-adjudication 校验、complete --findings 收尾共用同一份文件")
    parser.add_argument("--screenshot-placement", choices=("section", "per_finding"),
                        default="section",
                        help="截图放置方式：section（默认，集中放在「三、视觉证据」）或 "
                             "per_finding（按截图标题中的条目 ID 内嵌到第五节对应裁决条目详情"
                             "表格正下方，需提供 --adjudication；未匹配条目 ID 的截图仍集中展示）")
    parser.add_argument("--degraded-reason", action="append", default=[],
                        help="阶段性报告降级原因（可重复）；提供时允许 --dataset 只给 "
                             "标注::台账CSV 两段，明确把缺门禁输入标注为非完整报告，不伪造门禁")
    parser.add_argument("--workspace-root", help="任务工作区根：仅把工作区内真实存在的文件型证据引用渲染为脱敏相对链接")
    parser.add_argument("--note", action="append", default=[], help="本次特有的未测项说明，可多次")
    args = parser.parse_args(argv)
    try:
        document, count, adjudication_findings = build(args)
        output = Path(args.output)
        if not output.parent.is_dir():
            raise ValueError("输出父目录不存在")
        with output.open("x", encoding="utf-8") as handle:
            handle.write(document)
        print(json.dumps({"output": str(output), "records": count,
                          "bytes": output.stat().st_size,
                          "inline_images": "data:image/png;base64," in document,
                          "adjudication_records": len(adjudication_findings)
                          if adjudication_findings is not None else None,
                          "adjudication_summary": sem.summarize_findings(adjudication_findings)["counts"]
                          if adjudication_findings is not None else None},
                         ensure_ascii=False))
        return 0
    except (ValueError, OSError, TypeError) as exc:
        print(f"报告渲染输入/工具错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
