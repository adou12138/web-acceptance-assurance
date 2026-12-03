#!/usr/bin/env python3
"""三阶段统一交付总装：把散落产物收拢为单一交付入口。

背景：plan/execute/adjudicate 三阶段各有自己的产物契约与渲染脚本，流程只保证
阶段放行，不保证「交付长什么样」。实际结果是四种格式散在三层目录，没有统一入口，
用户只能靠追问才知道哪份是最终报告。本脚本只做收拢与索引，不改写任何阶段结论：
  - 扫描 workspace 里的真实产物（按 DELIVERY_ROLES 单一来源定义）；
  - 在 <workspace>/final/ 产出 HTML 报告、CSV 交付清单、机器可读 manifest；
  - 提供 --verify 供 phase_gate 登记：校验 manifest 自述与磁盘实况一致。

交付角色清单只在本模块定义一次。phase_gate 不重抄角色名，只读本模块产出的
manifest 并做路径存在性核对——避免两端手抄同一族键名后漂移。

用法：
    python scripts/delivery_bundle.py --workspace <dir> [--out <final_dir>]
    python scripts/delivery_bundle.py --verify <delivery-manifest.json>

退出码：build 时缺必需产物仍出清单但 exit 3（如实披露，不伪造完整）；
        --verify 通过 0、缺口 3、结构非法 2。
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

MANIFEST_SCHEMA = "delivery-manifest/1"
STANDALONE_HTML = "最终交付.html"

# 单一来源：交付角色。glob 只用相对 workspace 的路径，命中多个时全部登记。
# required=True 的角色缺失会让总装 exit 3 并在 manifest 里点名，不静默跳过。
DELIVERY_ROLES = (
    {"role": "review", "phase": "plan", "label": "需求评审结论", "glob": "review-result.json", "required": True},
    {"role": "cases", "phase": "plan", "label": "测试用例唯一事实源", "glob": "cases-*.json", "required": True},
    {"role": "case_views", "phase": "plan", "label": "用例视图", "glob": "测试用例_*.csv", "required": False},
    {"role": "adversarial", "phase": "plan", "label": "对抗计划", "glob": "adversarial-plan.json", "required": True},
    {"role": "ledger", "phase": "execute", "label": "执行台账", "glob": "ledger-*/events.jsonl", "required": True},
    {"role": "ledger_summary", "phase": "execute", "label": "执行统计", "glob": "ledger-summary.json", "required": True},
    {"role": "attack_coverage", "phase": "execute", "label": "攻击覆盖", "glob": "attack-coverage.csv", "required": True},
    {"role": "collection", "phase": "execute", "label": "动作级采集记录", "glob": "collection-records.jsonl", "required": False},
    {"role": "findings", "phase": "adjudicate", "label": "裁决明细", "glob": "findings.jsonl", "required": True},
    {"role": "verdict", "phase": "adjudicate", "label": "裁决结果", "glob": "裁决结果.csv", "required": True},
    {"role": "report_md", "phase": "adjudicate", "label": "验收报告", "glob": "验收报告.md", "required": True},
    {"role": "verdict_check", "phase": "adjudicate", "label": "结论门禁", "glob": "verdict-check.json", "required": False},
)

CSV_COLUMNS = ("阶段", "角色", "说明", "格式", "来源路径", "状态")


def _now():
    return datetime.now(timezone.utc).isoformat()


def discover(workspace):
    """按单一来源扫描真实产物；返回角色条目列表，不改写任何业务结论。"""
    root = Path(workspace)
    entries = []
    for spec in DELIVERY_ROLES:
        matches = sorted(root.glob(spec["glob"]))
        if not matches:
            entries.append({"role": spec["role"], "phase": spec["phase"],
                            "label": spec["label"], "format": Path(spec["glob"]).suffix or "jsonl",
                            "path": None, "required": spec["required"], "status": "missing"})
            continue
        for path in matches:
            entries.append({"role": spec["role"], "phase": spec["phase"],
                            "label": spec["label"], "format": path.suffix or "jsonl",
                            "path": str(path), "required": spec["required"], "status": "ok"})
    return entries


def _find_one(root, glob_name):
    hits = sorted(root.glob(glob_name))
    return str(hits[0]) if hits else None


def _load_lines(path):
    """读 JSONL/文本行；缺文件或坏行跳过，不因噪声阻断门面生成。"""
    if not path or not Path(path).is_file():
        return []
    out = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):  # 只收对象行；测试夹具或噪声里的列表/标量跳过
            out.append(item)
    return out


def _esc(value):
    return html.escape(str(value if value is not None else ""))


def render_standalone_html(workspace, final_dir, manifest, title=None, notes=None):
    """自包含交付门面：内嵌结论、裁决表、交付清单与缺口披露。

    只读已存在的真实产物（manifest / ledger-summary / findings / 验收报告），不依赖
    render_report_html 的 dataset，也不构造任何门禁输入。缺数据时留空并标注「未提供」，
    永远能生成——它是交付索引，不是新的判定结果。
    """
    root = Path(workspace)
    final = Path(final_dir)
    out = final / STANDALONE_HTML
    entries = manifest.get("roles") or []
    summary = {}
    summary_path = _find_one(root, "ledger-summary.json")
    if summary_path:
        try:
            summary = json.loads(Path(summary_path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            summary = {}
    findings = _load_lines(_find_one(root, "findings.jsonl"))

    parts = ["<!DOCTYPE html>", '<html lang="zh-CN"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             f"<title>{_esc(title or '最终交付')}</title>",
             "<style>body{font-family:-apple-system,'Segoe UI',sans-serif;max-width:960px;"
             "margin:32px auto;padding:0 20px;color:#1f2328;line-height:1.6}"
             "h1{font-size:22px}h2{font-size:17px;margin-top:28px}"
             "table{border-collapse:collapse;width:100%;font-size:13px}"
             "th,td{border:1px solid #d0d7de;padding:6px 10px;text-align:left}"
             "th{background:#f6f8fa}.tag{font-size:12px;padding:2px 8px;border-radius:10px;"
             "background:#eef2ff;color:#3730a3}.ok{color:#1a7f37}.missing{color:#cf222e}"
             ".note{color:#57606a;font-size:13px}</style></head><body>"]
    parts.append(f"<h1>{_esc(title or '最终交付')}</h1>")
    parts.append(f'<p class="note">生成时间 {_esc(manifest.get("built_at"))}'
                 f' · 工作区 {_esc(manifest.get("workspace"))}</p>')

    ceiling = summary.get("verdict_ceiling")
    counts = (summary.get("headline") or {}).get("counts") or {}
    if ceiling or counts:
        parts.append("<h2>验收结论</h2>")
        parts.append('<table><tr><th>项目</th><th>值</th></tr>')
        if ceiling:
            parts.append(f"<tr><td>技术结论上限</td><td>{_esc(ceiling)}</td></tr>")
        for key, value in counts.items():
            parts.append(f"<tr><td>{_esc(key)}</td><td>{_esc(value)}</td></tr>")
        parts.append("</table>")

    parts.append("<h2>裁决明细</h2>")
    if findings:
        parts.append("<table><tr><th>ID</th><th>分类</th><th>状态</th><th>标题</th></tr>")
        for item in findings:
            parts.append(f"<tr><td>{_esc(item.get('id'))}</td>"
                         f"<td>{_esc(item.get('classification'))}</td>"
                         f"<td>{_esc(item.get('status'))}</td>"
                         f"<td>{_esc(item.get('title'))}</td></tr>")
        parts.append("</table>")
    else:
        parts.append('<p class="note">未提供裁决明细。</p>')

    parts.append("<h2>交付清单</h2>")
    parts.append("<table><tr><th>阶段</th><th>角色</th><th>说明</th><th>状态</th></tr>")
    for item in entries:
        state = item.get("status")
        cls = "ok" if state == "ok" else "missing"
        parts.append(f"<tr><td>{_esc(item.get('phase'))}</td>"
                     f"<td>{_esc(item.get('role'))}</td>"
                     f"<td>{_esc(item.get('label'))}</td>"
                     f'<td class="{cls}">{_esc(state)}</td></tr>')
    html_state = (manifest.get("html_report") or {}).get("state")
    parts.append(f"<tr><td>统一入口</td><td>html_report</td><td>完整探索报告</td>"
                 f"<td>{_esc(html_state)}</td></tr>")
    parts.append("</table>")

    notes = list(notes or [])
    for gap in manifest.get("missing_required") or []:
        notes.append(f"必需交付角色缺失：{gap}")
    if notes:
        parts.append("<h2>备注与缺口</h2><ul>")
        for note in notes:
            parts.append(f"<li>{_esc(note)}</li>")
        parts.append("</ul>")
    parts.append("</body></html>")
    out.write_text("\n".join(parts), encoding="utf-8")
    return {"state": "ok", "path": str(out)}


def render_html(workspace, final_dir, title=None, subject=None, notes=None, renderer=None,
                dataset=None):
    """复用既有渲染器产出单一 HTML 入口；目标已存在时先移除再生成。

    render_report_html.py 用 open("x") 独占创建，重复总装会 FileExistsError——
    总装是可重入动作，这里显式处理，不把渲染器的防覆盖语义误当成业务门禁。

    渲染器强制要 --dataset（标注::台账CSV::门禁JSON）。没有真实台账 CSV 或探索
    门禁时**不伪造**：如实跳过并把原因写进清单——报告缺 HTML 是可见缺口，不能
    靠编一个门禁 JSON 把渲染跑成"看起来完整"。
    """
    root = Path(workspace)
    out = Path(final_dir) / "验收报告.html"
    script = Path(renderer) if renderer else Path(__file__).with_name("render_report_html.py")
    summary = _find_one(root, "ledger-summary.json")
    findings = _find_one(root, "findings.jsonl")
    if not summary and not findings:
        return {"state": "skipped", "reason": "无台账摘要与裁决明细，渲染器缺少输入"}
    datasets = list(dataset or [])
    if not datasets:
        ledger_csv = _find_one(root, "*执行结果*.csv") or _find_one(root, "ledger-*.csv")
        gate_json = None
        for candidate in sorted(root.rglob("*.json")):
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict) and isinstance(payload.get("gate"), dict):
                gate_json = str(candidate)
                break
        if ledger_csv and gate_json:
            datasets = [f"执行台账::{ledger_csv}::{gate_json}"]
    if not datasets:
        return {"state": "skipped",
                "reason": "缺少真实台账 CSV（含 view/id/action/risk/status 列）或探索门禁 JSON"
                          "（含 gate 字段）；不伪造输入，Markdown 报告与 CSV 清单仍为交付入口"}
    if out.exists():
        out.unlink()
    cmd = [sys.executable, str(script), "--output", str(out)]
    if title:
        cmd += ["--title", title]
    if subject:
        cmd += ["--subject", subject]
    for spec in datasets:
        cmd += ["--dataset", spec]
    if summary:
        cmd += ["--summary", summary]
    if findings:
        cmd += ["--adjudication", findings]
    for note in notes or []:
        cmd += ["--note", note]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return {"state": "failed", "reason": (proc.stderr or proc.stdout).strip()[-400:]}
    return {"state": "ok", "path": str(out)}


def build(workspace, out_dir=None, title=None, subject=None, notes=None, renderer=None,
          dataset=None):
    """总装三阶段产物，返回 manifest；缺必需产物时照出清单并如实标缺口。"""
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise ValueError(f"workspace 不存在：{root}")
    final = Path(out_dir).resolve() if out_dir else root / "final"
    final.mkdir(parents=True, exist_ok=True)

    entries = discover(root)
    html = render_html(root, final, title=title, subject=subject, notes=notes,
                       renderer=renderer, dataset=dataset)

    csv_path = final / "交付清单.csv"
    missing = [item["role"] for item in entries
               if item["required"] and item["status"] != "ok"]
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "workspace": str(root),
        "final_dir": str(final),
        "built_at": _now(),
        "roles": entries,
        "missing_required": missing,
        "html_report": html,
        "csv_index": str(csv_path),
    }
    standalone = render_standalone_html(root, final, manifest, title=title, notes=notes)
    manifest["standalone_html"] = standalone

    # 门面也登记进交付清单，让 CSV 清单与磁盘实况逐行对齐。
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for item in entries:
            writer.writerow([item["phase"], item["role"], item["label"], item["format"],
                             item["path"] or "", item["status"]])
        writer.writerow(["统一入口", "html_report", "完整探索报告（需真实台账CSV/门禁）", ".html",
                         html.get("path") or "", html["state"]])
        writer.writerow(["统一入口", "standalone_html", "自包含交付总览门面", ".html",
                         standalone["path"], standalone["state"]])

    manifest_path = final / "delivery-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)
    return manifest


def verify(manifest_path):
    """校验 manifest 自述与磁盘实况一致。

    manifest 由总装产出，phase_gate 只读不重算角色清单；防线是「自述的路径必须
    仍然存在」+「必需角色齐全」。篡改 status 而不造出真实文件过不了这层。
    """
    try:
        payload = json.loads(Path(manifest_path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"schema": MANIFEST_SCHEMA, "ok": False, "code": "unreadable",
                "message": f"交付清单不可读：{type(exc).__name__}"}
    if payload.get("schema") != MANIFEST_SCHEMA:
        return {"schema": MANIFEST_SCHEMA, "ok": False, "code": "bad_schema",
                "message": f"交付清单 schema 不符：{payload.get('schema')}"}
    root = Path(payload.get("workspace") or "")
    if not root.is_dir():
        return {"schema": MANIFEST_SCHEMA, "ok": False, "code": "bad_workspace",
                "message": f"交付清单记录的工作区不存在：{root}"}

    known = {spec["role"]: spec["required"] for spec in DELIVERY_ROLES}
    gaps, seen = [], set()
    for item in payload.get("roles") or []:
        role = item.get("role")
        seen.add(role)
        if role not in known:
            gaps.append({"code": "unknown_role", "role": role,
                         "message": f"交付清单出现未登记角色：{role}"})
            continue
        path = item.get("path")
        if item.get("status") == "ok":
            if not path or not Path(path).is_file():
                gaps.append({"code": "path_gone", "role": role,
                             "message": f"角色 {role} 标记已交付但文件不存在：{path}"})
        elif known[role]:
            gaps.append({"code": "required_missing", "role": role,
                         "message": f"必需交付角色缺失：{role}"})
    for role, required in known.items():
        if required and role not in seen:
            gaps.append({"code": "required_absent", "role": role,
                         "message": f"交付清单缺少必需角色条目：{role}"})
    html = payload.get("html_report") or {}
    html_path = html.get("path")
    notices = []
    if html.get("state") == "ok" and (not html_path or not Path(html_path).is_file()):
        gaps.append({"code": "html_gone", "role": "html_report",
                     "message": f"HTML 报告标记已生成但文件不存在：{html_path}"})
    elif html.get("state") in {"failed", "skipped"}:
        # 缺真实渲染输入是如实降级，不是交付结论缺失：CSV 清单与 Markdown 报告仍在，
        # 只披露不压档（与 REASON_POLICY 的 disclose 档同口径）。
        notices.append({"code": "html_degraded", "role": "html_report",
                        "message": f"统一 HTML 入口未生成（如实降级）：{html.get('reason')}"})
    standalone = payload.get("standalone_html") or {}
    standalone_path = standalone.get("path")
    if standalone.get("state") == "ok":
        if not standalone_path or not Path(standalone_path).is_file():
            gaps.append({"code": "standalone_gone", "role": "standalone_html",
                         "message": f"自包含交付门面标记已生成但文件不存在：{standalone_path}"})
    else:
        gaps.append({"code": "standalone_missing", "role": "standalone_html",
                     "message": "缺自包含交付门面（这是唯一永不降级的交付入口）"})
    return {"schema": MANIFEST_SCHEMA, "ok": not gaps,
            "manifest": str(Path(manifest_path).resolve()),
            "workspace": str(root), "gaps": gaps, "notices": notices,
            "verdict_ceiling_suggestion": None if not gaps else "待核实"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="三阶段统一交付总装")
    parser.add_argument("--workspace", help="任务工作区（含三阶段产物）")
    parser.add_argument("--out", help="统一交付目录，默认 <workspace>/final")
    parser.add_argument("--title", help="HTML 报告标题")
    parser.add_argument("--subject", help="HTML 报告副标题")
    parser.add_argument("--note", action="append", default=[], help="写入 HTML 的备注，可重复")
    parser.add_argument("--renderer", help="覆盖 render_report_html.py 路径（测试用）")
    parser.add_argument("--dataset", action="append", default=[],
                        help="渲染器 dataset（标注::台账CSV::门禁JSON），可重复；"
                             "不传时自动发现真实台账 CSV 与探索门禁，缺则跳过 HTML 并留痕")
    parser.add_argument("--verify", nargs="?", const=True,
                        help="校验交付清单；传路径校验指定文件，不传则校验 <workspace>/final/delivery-manifest.json")
    args = parser.parse_args(argv)

    if args.verify is not None:
        target = args.verify
        if target is True:
            if not args.workspace:
                parser.error("--verify 不带路径时必须提供 --workspace")
            target = str(Path(args.workspace).resolve() / "final" / "delivery-manifest.json")
        result = verify(target)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else (2 if result.get("code") in
                                          {"unreadable", "bad_schema", "bad_workspace"} else 3)

    if not args.workspace:
        parser.error("build 模式必须提供 --workspace")
    manifest = build(args.workspace, out_dir=args.out, title=args.title,
                     subject=args.subject, notes=args.note, renderer=args.renderer,
                     dataset=args.dataset)
    result = verify(manifest["manifest_path"])
    print(json.dumps({"manifest": manifest["manifest_path"],
                      "csv_index": manifest["csv_index"],
                      "standalone_html": manifest.get("standalone_html"),
                      "html_report": manifest["html_report"],
                      "missing_required": manifest["missing_required"],
                      "gaps": result.get("gaps") or []}, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main())
