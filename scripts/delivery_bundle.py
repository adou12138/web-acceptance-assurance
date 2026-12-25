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
import base64
import csv
import hashlib
import html
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

MANIFEST_SCHEMA = "delivery-manifest/1"
STANDALONE_HTML = "最终交付.html"

# 截图内嵌上限：门面要能直接转发给人看，不能因为塞满原图变成几十 MB。
# 单类上限仍守总量容量；张数预算改为按产品缺陷数动态计算（见 shot_budget），
# 让「产品缺陷须附实际截图」的规则不被固定 8 张卡住。
MAX_SHOT_BYTES = 2_500_000
MAX_SHOTS_TOTAL = 10_000_000
MAX_SHOTS_COUNT_FLOOR = 8
MAX_SHOTS_COUNT = MAX_SHOTS_COUNT_FLOOR


def shot_budget(defect_count):
    """截图张数预算：至少 MAX_SHOTS_COUNT_FLOOR，且随产品缺陷数增长（每缺陷 1 张 + 2 余量）。"""
    return max(MAX_SHOTS_COUNT_FLOOR, int(defect_count) + 2)
IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
               (b"RIFF", "image/webp"), (b"GIF8", "image/gif"))

# 交付门面只做人读的翻译，不改写任何判定；未知取值原样保留，不猜。
CN_COUNTS = {"PASS": "通过", "BLOCKED": "阻塞", "FAIL": "失败",
             "NOT_RUN": "未执行", "SKIPPED": "跳过"}
CN_CLASS = {"product_defect": "产品缺陷", "environment_failure": "环境故障",
            "test_step_error": "执行步骤问题", "requirement_issue": "需求问题",
            "not_a_defect": "非缺陷"}
CN_STATUS = {"open": "开放", "open_environment": "开放（环境）", "open_process": "开放（过程）",
             "closed": "已关闭", "resolved": "已修复", "retest": "待回归",
             "closed_not_defect": "已排查（非缺陷）", "not_a_defect": "已排查",
             "needs_confirmation": "待确认"}
CN_SEVERITY = {"blocker": "阻断", "blocker_for_scope": "阻断（本轮范围）",
               "critical": "严重", "major": "严重", "minor": "轻微", "trivial": "可忽略"}
CN_SCOPE_STATUS = {"ok": "已通过", "limited": "受限", "missing": "缺失", "waived": "已豁免",
                   "not_enabled": "未启用"}
CN_ROLE = {"review": "需求评审结论", "cases": "测试用例源文件", "case_views": "测试用例表",
           "adversarial": "对抗测试计划", "ledger": "执行台账", "ledger_summary": "执行统计",
           "ledger_csv": "执行结果表（S10）",
           "attack_coverage": "攻击覆盖表", "collection": "动作级采集记录",
           "findings": "裁决明细", "verdict": "裁决结果表", "report_md": "验收报告(文字版)",
           "verdict_check": "结论门禁"}

# 单一来源：交付角色。glob 只用相对 workspace 的路径，命中多个时全部登记。
# required=True 的角色缺失会让总装 exit 3 并在 manifest 里点名，不静默跳过。
DELIVERY_ROLES = (
    {"role": "review", "phase": "plan", "label": "需求评审结论", "glob": "review-result.json", "required": True},
    {"role": "cases", "phase": "plan", "label": "测试用例唯一事实源", "glob": "cases-*.json", "required": True},
    {"role": "case_views", "phase": "plan", "label": "用例视图", "glob": "测试用例_*.csv", "required": False},
    {"role": "adversarial", "phase": "plan", "label": "对抗计划", "glob": "adversarial-plan.json", "required": True},
    {"role": "ledger", "phase": "execute", "label": "执行台账", "glob": "runs/*/events.jsonl", "required": True},
    {"role": "ledger_summary", "phase": "execute", "label": "执行统计", "glob": "ledger-summary.json", "required": True},
    {"role": "ledger_csv", "phase": "execute", "label": "执行结果表（S10）", "glob": "*执行结果*.csv", "required": False},
    {"role": "attack_coverage", "phase": "execute", "label": "攻击覆盖", "glob": "attack-coverage.csv", "required": True},
    {"role": "collection", "phase": "execute", "label": "动作级采集记录", "glob": "collection.jsonl", "required": False},
    {"role": "gap_view", "phase": "execute", "label": "发现缺口视图", "glob": "gap-view.json", "required": False},
    {"role": "findings", "phase": "adjudicate", "label": "裁决明细", "glob": "findings.jsonl", "required": True},
    {"role": "verdict", "phase": "adjudicate", "label": "裁决结果", "glob": "裁决结果.csv", "required": True},
    {"role": "report_md", "phase": "adjudicate", "label": "验收报告", "glob": "验收报告.md", "required": True},
    {"role": "verdict_check", "phase": "adjudicate", "label": "结论门禁", "glob": "verdict-check.json", "required": False},
)

# 同一角色的历史文件名/位置差异。主 glob 找不到时按此补找，不改写业务结论。
# 采集记录以文档与实跑产物为准用 collection.jsonl；旧工作区可能仍是
# collection-records.jsonl，仅在主名缺失时回退。
ALT_GLOBS = {
    "collection": ("collection-records.jsonl",),
    "ledger": ("ledger-*/events.jsonl",),
    "ledger_csv": ("ledger-*.csv",),
}
# 轮次产物允许落在工作区根、runs/<轮次>/ 或 ledger-<轮次>/；
# 不递归到隐藏目录，避免把浏览器证据或版本库副本误当交付物。
SEARCH_PREFIXES = ("", "runs/*", "ledger-*")
# 只有这些角色属于单轮次产物；计划类与裁决类只认工作区根，避免把旧轮次副本
# 登记成当前交付。
RUN_SCOPED_ROLES = {"ledger", "ledger_csv", "attack_coverage", "collection", "gap_view"}

CSV_COLUMNS = ("阶段", "角色", "说明", "格式", "来源路径", "状态")


def _now():
    return datetime.now(timezone.utc).isoformat()


def discover(workspace):
    """按单一来源扫描真实产物；返回角色条目列表，不改写任何业务结论。

    主 glob 先命中工作区根，再按 SEARCH_PREFIXES 找轮次目录；ALT_GLOBS 只在
    主 glob 无命中时补找，避免同一产物重复登记。多轮次命中全部登记，由清单
    保留完整路径供人工追溯。
    """
    root = Path(workspace)
    entries = []
    for spec in DELIVERY_ROLES:
        matches, seen = [], set()
        prefixes = SEARCH_PREFIXES if spec["role"] in RUN_SCOPED_ROLES else ("",)
        for glob_name in (spec["glob"], *ALT_GLOBS.get(spec["role"], ())):
            for prefix in prefixes:
                pattern = f"{prefix}/{glob_name}" if prefix else glob_name
                for path in sorted(root.glob(pattern)):
                    key = str(path.resolve())
                    if key in seen:
                        continue
                    seen.add(key)
                    matches.append(path)
            if matches:
                break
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


def _read_json_object(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _ledger_round_info(path):
    """读取轮次目录 baseline 与事件内 round_id；缺字段时不猜目录名。"""
    path = Path(path)
    baseline = _read_json_object(path.parent / "baseline.json")
    event_rounds = sorted({str(event["round_id"]).strip()
                          for event in _load_lines(path)
                          if isinstance(event.get("round_id"), str) and event["round_id"].strip()})
    round_id = None
    if baseline and isinstance(baseline.get("round_id"), str):
        round_id = baseline["round_id"].strip()
    elif len(event_rounds) == 1:
        round_id = event_rounds[0]
    return {"path": str(path), "round_id": round_id,
            "baseline": baseline, "event_rounds": event_rounds}


def _binding_gap(code, message, path=None):
    gap = {"code": code, "role": "ledger_summary", "message": message}
    if path:
        gap["path"] = str(path)
    return gap


def bind_ledger_summary(workspace, entries, summary_path=None, requested_round=None):
    """把唯一根 summary 绑定到所选轮次；绝不把多轮 events 当成同一轮交付。

    summary 的顶层 round_id/baseline.round_id 是声明，轮次 baseline.json 与事件内
    round_id 是核对源。旧摘要没有这些字段且只有一份台账时保留兼容；多轮时必须
    由摘要明确指定轮次。--round 只用于收窄候选，不能把无轮次声明的旧摘要洗成
    已绑定，也不能覆盖 summary 已声明的不同轮次。
    """
    root = Path(workspace)
    if summary_path is None:
        summary_path = _find_one(root, "ledger-summary.json")
    summary = _read_json_object(summary_path) if summary_path else None
    if summary_path and Path(summary_path).is_file() and summary is None:
        gaps = [_binding_gap("summary_unreadable",
                             "根 ledger-summary.json 不是可读 JSON 对象，不能视为无绑定旧摘要",
                             summary_path)]
    else:
        gaps = []
    summary_baseline = summary.get("baseline") if summary else None
    if summary_baseline is not None and not isinstance(summary_baseline, dict):
        summary_baseline = {}
    top_round = (summary or {}).get("round_id")
    baseline_round = (summary_baseline or {}).get("round_id")
    declared_round = top_round or baseline_round
    if top_round and baseline_round and top_round != baseline_round:
        gaps.append(_binding_gap(
            "summary_round_mismatch",
            f"summary 顶层 round_id={top_round} 与 baseline.round_id={baseline_round} 不一致",
            summary_path))
    if requested_round and declared_round and requested_round != declared_round:
        gaps.append(_binding_gap(
            "round_selector_conflict",
            f"--round={requested_round} 与 summary 声明轮次 {declared_round} 不一致",
            summary_path))

    ledger_entries = [e for e in entries
                      if e.get("role") == "ledger" and e.get("status") == "ok" and e.get("path")]
    infos = [_ledger_round_info(e["path"]) for e in ledger_entries]
    selection_round = requested_round or declared_round
    if requested_round and not declared_round and len(infos) > 1:
        gaps.append(_binding_gap(
            "summary_round_missing",
            "多轮工作区的根 summary 未声明 round_id；--round 只能选择台账，不能证明"
            "统计与所选轮次同源。请重新生成带 round_id/baseline 的 summary",
            summary_path))
    selected = []
    if infos:
        if selection_round:
            matches = [info for info in infos if info["round_id"] == selection_round]
            if len(matches) == 1:
                selected = matches
            elif len(matches) > 1:
                gaps.append(_binding_gap(
                    "summary_round_ambiguous",
                    f"round {selection_round} 对应多份 events/baseline，无法唯一确定统计来源："
                    + "；".join(info["path"] for info in matches), summary_path))
            elif len(infos) == 1 and infos[0]["round_id"] is None:
                gaps.append(_binding_gap(
                    "round_identity_missing",
                    f"summary/选择器声明 round {selection_round}，但唯一台账的 baseline 与事件"
                    "均无 round_id，无法证明同轮；请补齐真实轮次产物或重新生成",
                    infos[0]["path"]))
            else:
                gaps.append(_binding_gap(
                    "summary_round_mismatch",
                    f"summary/选择器指定轮次 {selection_round}，但台账轮次为 "
                    f"{sorted({i['round_id'] for i in infos if i['round_id']}) or '无法确定'}",
                    summary_path))
        elif len(infos) == 1:
            # 旧摘要没有 round 字段且只有一份台账：保持旧单轮工作区可用。
            selected = infos
        else:
            gaps.append(_binding_gap(
                "summary_round_ambiguous",
                "发现多份 events，而根 ledger-summary.json 未明确指定 round_id；"
                "即使目录标为同一轮，也不能替两份 events 选择统计来源。"
                "请用 execution_ledger.py summary <本轮目录> ... --out ledger-summary.json "
                "--force 重新生成选定轮次摘要", summary_path))

    selected_paths = {str(Path(info["path"])) for info in selected}
    if selected:
        for info in selected:
            path = info["path"]
            rb = info["baseline"] or {}
            expected_round = declared_round or rb.get("round_id")
            if len(info["event_rounds"]) > 1:
                gaps.append(_binding_gap(
                    "summary_round_mismatch",
                    f"同一 events 文件混入多个 round_id：{info['event_rounds']}", path))
            elif info["event_rounds"] and expected_round:
                bad_events = [rid for rid in info["event_rounds"] if rid != expected_round]
                if bad_events:
                    gaps.append(_binding_gap(
                        "summary_round_mismatch",
                        f"事件 round_id={sorted(bad_events)} 与本轮 {expected_round} 不一致",
                        path))
            if rb.get("round_id") and declared_round and rb["round_id"] != declared_round:
                gaps.append(_binding_gap(
                    "summary_round_mismatch",
                    f"轮次 baseline.round_id={rb['round_id']} 与 summary 轮次 {declared_round} 不一致",
                    path))
            if len(infos) > 1 and declared_round and summary_baseline is None:
                gaps.append(_binding_gap(
                    "summary_baseline_missing",
                    "多轮工作区的 summary 缺 baseline，无法核对 design_hash/context_hash；"
                    "请用 execution_ledger.py summary 从所选轮次重新生成", summary_path))
            if summary_baseline is not None:
                if not rb:
                    gaps.append(_binding_gap(
                        "round_baseline_missing",
                        "summary 含 baseline，但所选 events 旁缺少可读 baseline.json，无法核对绑定",
                        path))
                for field, code in (("design_hash", "summary_design_hash_mismatch"),
                                    ("context_hash", "summary_context_mismatch"),
                                    ("context", "summary_context_mismatch")):
                    if field in rb and (summary_baseline or {}).get(field) != rb[field]:
                        gaps.append(_binding_gap(
                            code,
                            f"summary baseline.{field} 与所选轮次 baseline 不一致",
                            path))
            current_context = (summary or {}).get("current_context")
            if isinstance(current_context, dict) and "context" in rb and current_context != rb["context"]:
                gaps.append(_binding_gap(
                    "summary_context_mismatch",
                    "summary current_context 与所选轮次 baseline.context 不一致", path))
            elif (isinstance(current_context, dict) and isinstance(summary_baseline, dict)
                  and "context" in summary_baseline
                  and current_context != summary_baseline["context"]):
                gaps.append(_binding_gap(
                    "summary_context_mismatch",
                    "summary current_context 与 summary baseline.context 不一致", path))

    # 未选中的轮次不进入 manifest，避免把 A/B 多份 events 全部登记为本次交付。
    filtered, ledger_written = [], False
    for entry in entries:
        if entry.get("role") != "ledger":
            filtered.append(entry)
            continue
        if ledger_written:
            continue
        ledger_written = True
        if selected:
            filtered.extend(e for e in ledger_entries if str(Path(e["path"])) in selected_paths)
        elif not infos:
            filtered.append(entry)
        else:
            placeholder = dict(ledger_entries[0])
            placeholder.update({"path": None, "status": "unbound"})
            filtered.append(placeholder)

    unique_rounds = sorted({info["round_id"] for info in selected if info["round_id"]})
    state = "missing" if not infos else ("unbound" if gaps else
                                        ("bound" if declared_round or requested_round else "legacy"))
    binding = {
        "state": state,
        "summary_path": str(summary_path) if summary_path else None,
        "declared_round": declared_round,
        "round_id": (unique_rounds[0] if len(unique_rounds) == 1 else selection_round),
        "requested_round": requested_round,
        "ledger_paths": [info["path"] for info in selected],
        "gaps": gaps,
    }
    return {"entries": filtered, "binding": binding}


def _esc(value):
    return html.escape(str(value if value is not None else ""))


def _join_texts(first, second):
    """把两段陈述拼成一段：前段已有句末标点就直接接，否则补句号，不产生「。。」。"""
    first = str(first or "").strip()
    second = str(second or "").strip()
    if not first:
        return second
    if not second:
        return first
    if first[-1] in "。！？；…":
        return f"{first}{second}"
    return f"{first}。{second}"


def _cn(mapping, value):
    """枚举值翻成人话；未知值原样保留，不猜、不吞。"""
    text = str(value if value is not None else "").strip()
    return mapping.get(text, text or "未提供")


def _counts(summary):
    """统计数字的单一取值口径：真实 ledger-summary 把 counts 放在顶层。

    headline.counts 只作历史批次兼容；两处都有时以顶层为准（顶层由台账直出，
    headline 是派生视图）。取错层级会让门面在真实产物上一个数字都不显示。
    """
    top = summary.get("counts")
    if isinstance(top, dict) and top:
        return top
    nested = (summary.get("headline") or {}).get("counts")
    return nested if isinstance(nested, dict) else {}


def _image_uri(path, root, budget):
    """把截图内嵌为 data URI；取不到时返回 (None, 原因)，不静默丢弃。

    门面要能单文件转发，所以内嵌而不是留相对路径；但原图可能几 MB，
    超过上限就退回「只写路径」，让人自己去工作区取，不把 HTML 撑爆。
    """
    try:
        p = Path(path)
        if not p.is_absolute():
            p = Path(root) / p
        p = p.resolve()
        p.relative_to(Path(root).resolve())  # 只读工作区内文件
    except (OSError, ValueError):
        return None, f"{path}：路径不在工作区内"
    if not p.is_file():
        return None, f"{path}：文件不存在"
    blob = p.read_bytes()
    mime = next((m for magic, m in IMAGE_MAGIC if blob.startswith(magic)), None)
    if not mime:
        return None, f"{path}：不是可识别的图片"
    if len(blob) > MAX_SHOT_BYTES:
        return None, f"{path}：{len(blob) // 1024} KB 超过单张上限 {MAX_SHOT_BYTES // 1024} KB"
    limit = budget.get("limit", MAX_SHOTS_COUNT)
    if budget["count"] >= limit:
        return None, f"{path}：内嵌截图已达张数上限（{limit} 张）"
    if budget["bytes"] + len(blob) > MAX_SHOTS_TOTAL:
        return None, (f"{path}：内嵌截图总字节将超过上限 "
                      f"{MAX_SHOTS_TOTAL // 1024} KB，未内嵌")
    budget["count"] += 1
    budget["bytes"] += len(blob)
    return f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}", None


def _passed_cases(summary):
    """从 ledger-summary.outcomes 筛出实测通过的用例编号（无 outcomes 返回 None）。"""
    outcomes = summary.get("outcomes")
    if not isinstance(outcomes, dict):
        return None
    return sorted(cid for cid, info in outcomes.items()
                  if isinstance(info, dict) and info.get("status") == "PASS")


def _shot_list(finding):
    """截图字段兼容 screenshots（推荐，列表/字符串）与 screenshot（单张）。"""
    raw = finding.get("screenshots")
    if raw is None:
        raw = finding.get("screenshot")
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    return []


def render_standalone_html(workspace, final_dir, manifest, title=None, notes=None):
    """自包含交付门面：一页看完结论、要关注的事、缺陷（含截图）与交付文件。

    只读已存在的真实产物（ledger-summary / findings / manifest），不依赖
    render_report_html 的 dataset，也不构造任何门禁输入。缺数据时留空并写明
    「未提供」，永远能生成——它是交付索引，不是新的判定结果。
    """
    root = Path(workspace)
    out = Path(final_dir) / STANDALONE_HTML
    entries = manifest.get("roles") or []
    summary = {}
    summary_path = _find_one(root, "ledger-summary.json")
    if summary_path:
        try:
            summary = json.loads(Path(summary_path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            summary = {}
    findings = _load_lines(_find_one(root, "findings.jsonl"))
    headline = summary.get("headline") or {}
    counts = _counts(summary)
    ceiling = summary.get("verdict_ceiling") or headline.get("verdict_ceiling") or "未提供"
    defects = [f for f in findings if f.get("classification") == "product_defect"]
    env_faults = [f for f in findings if f.get("classification") == "environment_failure"]
    budget = {"count": 0, "bytes": 0, "limit": shot_budget(len(defects))}
    shot_problems, no_shot = [], []

    parts = ["<!DOCTYPE html>", '<html lang="zh-CN"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             f"<title>{_esc(title or '最终交付')}</title>",
             "<style>body{font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;"
             "max-width:900px;margin:0 auto;padding:28px 20px 60px;color:#1f2328;line-height:1.65}"
             "h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:34px 0 10px;"
             "padding-bottom:6px;border-bottom:1px solid #e5e7eb}"
             ".meta{color:#6b7280;font-size:13px;margin:0 0 22px}"
             ".card{border:1px solid #e5e7eb;border-radius:10px;padding:16px 18px;background:#fafbfc}"
             ".big{font-size:26px;font-weight:600;color:#b45309;margin:0}"
             ".big.pass{color:#15803d}.big.fail{color:#b91c1c}"
             ".line{margin:8px 0 0;font-size:14px}"
             "table{border-collapse:collapse;width:100%;font-size:13px}"
             "th,td{border-bottom:1px solid #eceff2;padding:7px 10px;text-align:left;vertical-align:top}"
             "th{background:#f6f8fa;font-weight:600}"
             ".finding{border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px;margin:12px 0}"
             ".finding h3{font-size:15px;margin:0 0 8px}"
             ".tags span{display:inline-block;font-size:12px;padding:1px 8px;border-radius:9px;"
             "background:#eef2ff;color:#3730a3;margin:0 6px 6px 0}"
             ".shot{max-width:100%;border:1px solid #d0d7de;border-radius:6px;margin:10px 0;display:block}"
             ".warn{color:#b45309;font-size:13px}.note{color:#6b7280;font-size:13px}"
             "ol{margin:6px 0;padding-left:22px}details{margin-top:10px}"
             "summary{cursor:pointer;font-size:14px;color:#374151}</style></head><body>"]
    parts.append(f"<h1>{_esc(title or '最终交付')}</h1>")
    parts.append(f'<p class="meta">生成时间 {_esc(manifest.get("built_at"))}'
                 f' · 工作区 {_esc(manifest.get("workspace"))}</p>')

    # 一、结论卡：只翻译既有字段，不生成新的判定。
    cls = ""
    if str(ceiling).startswith("通过"):
        cls = " pass"
    elif str(ceiling).startswith("不通过"):
        cls = " fail"
    parts.append('<div class="card">')
    parts.append(f'<p class="big{cls}">{_esc(ceiling)}</p>')
    if counts:
        order = ["PASS", "BLOCKED", "FAIL", "NOT_RUN", "SKIPPED"]
        shown = [f"{CN_COUNTS.get(k, k)} {counts[k]}" for k in order if k in counts]
        total = sum(v for v in counts.values() if isinstance(v, int))
        parts.append(f'<p class="line"><b>{total} 条用例</b>：' + " · ".join(shown) + "</p>")
    scope_text = (headline.get("completion_scope") or {}).get("text")
    if scope_text:
        parts.append(f'<p class="line note">{_esc(scope_text)}</p>')
    parts.append(f'<p class="line"><b>确认产品缺陷 {len(defects)} 条</b>'
                 f' · 环境故障 {len(env_faults)} 类</p>')
    parts.append("</div>")

    # 二、为什么是这个结论：直接搬既有原因，不自造解释。
    reasons = [r.get("text") for r in (headline.get("limitation_reasons") or []) if r.get("text")]
    checks = [c for c in (headline.get("required_checks") or [])
              if c.get("status") not in {"ok", "waived", "not_enabled"}]
    if reasons or checks:
        parts.append("<h2>为什么是这个结论</h2><ul>")
        for text in reasons[:6]:
            parts.append(f"<li>{_esc(text)}</li>")
        if not reasons:
            for check in checks:
                parts.append(f"<li>{_esc(check.get('label'))}：{_esc(check.get('detail'))}</li>")
        parts.append("</ul>")

    # 二点五、已验证通过的用例：结论原因全是负面表述，这里补上「验成了什么」，
    # 否则只看门面的读者会误判这轮什么都没做成。折叠呈现，不打断主视线。
    passed = _passed_cases(summary)
    if passed is not None:
        parts.append("<h2>已验证通过的用例</h2>")
        if passed:
            parts.append(f"<details><summary>实测通过 {len(passed)} 条（展开查看编号）</summary>"
                         f"<p>{_esc('、'.join(passed))}</p></details>")
        else:
            parts.append('<p class="note">本轮无实测通过的用例（全部阻塞或未执行）。</p>')

    # 三、缺陷与线索：产品缺陷必须带截图；缺失只提示，不压档。
    parts.append("<h2>缺陷与线索</h2>")
    if not findings:
        parts.append('<p class="note">未提供裁决明细。</p>')
    for item in findings:
        fid = item.get("id") or "未编号"
        parts.append('<div class="finding">')
        parts.append(f'<h3>{_esc(fid)}　{_esc(item.get("title"))}</h3>')
        tags = [_cn(CN_CLASS, item.get("classification")), _cn(CN_STATUS, item.get("status"))]
        if item.get("severity"):
            tags.append(_cn(CN_SEVERITY, item["severity"]))
        if item.get("evidence_grade"):
            tags.append(str(item["evidence_grade"]))
        parts.append('<div class="tags">' + "".join(f"<span>{_esc(t)}</span>" for t in tags) + "</div>")
        symptom = str(item.get("symptom") or "").strip()
        actual = str(item.get("actual") or "").strip()
        if symptom and actual:
            parts.append(f'<p><b>现象与实际：</b>{_esc(_join_texts(symptom, actual))}</p>')
        elif symptom:
            parts.append(f'<p><b>现象：</b>{_esc(symptom)}</p>')
        elif actual:
            parts.append(f'<p><b>实际：</b>{_esc(actual)}</p>')
        steps = item.get("reproduction_steps")
        if steps:
            steps = steps if isinstance(steps, list) else [steps]
            parts.append("<p><b>复现步骤：</b></p><ol>")
            for step in steps:
                parts.append(f"<li>{_esc(step)}</li>")
            parts.append("</ol>")
        if item.get("expected"):
            parts.append(f'<p><b>预期：</b>{_esc(item["expected"])}</p>')
        shots = _shot_list(item)
        if shots:
            for shot in shots:
                src, why = _image_uri(shot, root, budget)
                if src:
                    parts.append(f'<img class="shot" alt="{_esc(fid)} 截图" src="{src}">')
                else:
                    shot_problems.append(f"{fid}：{why}")
                    parts.append(f'<p class="warn">截图未能内嵌：{_esc(why)}</p>')
        elif item.get("classification") == "product_defect":
            no_shot.append(str(fid))
            parts.append('<p class="warn">未附截图（产品缺陷建议补一张，写 screenshots 字段）</p>')
        refs = item.get("evidence_refs") or []
        if refs:
            parts.append(f'<p class="note">证据：{_esc("；".join(str(r) for r in refs))}</p>')
        tc = item.get("tc_refs") or []
        if tc:
            parts.append(f'<p class="note">关联用例：{_esc("、".join(str(t) for t in tc))}</p>')
        parts.append("</div>")

    # 四、交付文件：正文只列「要看的」，过程留档折叠成一行，避免把 12 项产物摊在眼前。
    groups = {}
    for item in entries:
        groups.setdefault(item.get("role"), []).append(item)
    reading = [r for r in ("report_md", "verdict", "case_views") if r in groups]
    archived = [r for r in groups if r not in reading]
    parts.append("<h2>交付文件</h2>")
    if reading:
        parts.append("<table><tr><th>要看的</th><th>状态</th><th>格式</th></tr>")
        for role in reading:
            items = groups[role]
            ok = any(i.get("status") == "ok" for i in items)
            extra = f"（{len(items)} 份）" if len(items) > 1 else ""
            parts.append(f"<tr><td>{_esc(CN_ROLE.get(role, role))}{extra}</td>"
                         f'<td>{_esc("已就位" if ok else "缺失")}</td>'
                         f"<td>{_esc(items[0].get('format'))}</td></tr>")
        parts.append("</table>")
    ok_n = sum(1 for item in entries if item.get("status") == "ok")
    parts.append(f'<p class="note">另有 {len(archived)} 类过程留档（评审、用例源、台账、证据等）'
                 f'共 {len(entries)} 项，其中 {ok_n} 项已就位；完整路径见同目录「交付清单.csv」。</p>')
    parts.append("<details><summary>展开逐项状态</summary>")
    parts.append("<table><tr><th>阶段</th><th>内容</th><th>状态</th><th>格式</th></tr>")
    for item in entries:
        state = item.get("status")
        parts.append(f"<tr><td>{_esc(item.get('phase'))}</td>"
                     f"<td>{_esc(CN_ROLE.get(item.get('role'), item.get('role')))}</td>"
                     f'<td>{_esc("已就位" if state == "ok" else "缺失")}</td>'
                     f"<td>{_esc(item.get('format'))}</td></tr>")
    parts.append("</table></details>")

    notes = list(notes or [])
    for gap in manifest.get("missing_required") or []:
        notes.append(f"必需交付缺失：{CN_ROLE.get(gap, gap)}")
    if no_shot:
        notes.append(f"以下产品缺陷未附截图：{'、'.join(no_shot)}")
    notes.extend(shot_problems)
    if notes:
        parts.append("<h2>备注</h2><ul>")
        for note in notes:
            parts.append(f"<li>{_esc(note)}</li>")
        parts.append("</ul>")
    parts.append("</body></html>")
    out.write_text("\n".join(parts), encoding="utf-8")
    return {"state": "ok", "path": str(out),
            "screenshots": {"embedded": budget["count"], "limit": budget["limit"],
                            "defects_without_screenshot": no_shot,
                            "unavailable": shot_problems}}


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


def _parse_dataset_spec(spec):
    """渲染器 dataset 形如「标注::CSV::门禁JSON」；形状不符返回 None。"""
    parts = str(spec or "").split("::")
    if len(parts) != 3:
        return None
    return tuple(part.strip() for part in parts)


def _sha256_file(path):
    try:
        digest = hashlib.sha256()
        with Path(path).open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _dataset_bindings(root, dataset):
    """把 --dataset 里的真实 CSV 登记为交付绑定（路径 + sha256 + 门禁）。

    只登记已落地文件：渲染器自己会披露缺失输入，这里不替它造路径。
    """
    bindings, csvs = [], []
    for spec in dataset or []:
        parsed = _parse_dataset_spec(spec)
        if not parsed:
            continue
        label, csv_part, gate_part = parsed
        csv_file = Path(csv_part)
        if not csv_file.is_absolute():
            csv_file = root / csv_file
        try:
            csv_file = csv_file.resolve()
        except OSError:
            continue
        if not csv_file.is_file():
            continue
        bindings.append({"label": label, "path": str(csv_file),
                         "sha256": _sha256_file(csv_file), "gate": gate_part})
        if str(csv_file) not in csvs:
            csvs.append(str(csv_file))
    return bindings, csvs


def _merge_s10_entries(entries, extra_csvs):
    """S10 输入 = 角色发现到的执行结果表 + 显式 dataset CSV（去重）。"""
    merged = list(entries)
    known = {_norm_path(e["path"]) for e in entries
             if e.get("role") == "ledger_csv" and e.get("path")}
    for path in extra_csvs or []:
        if _norm_path(path) in known:
            continue
        known.add(_norm_path(path))
        merged.append({"role": "ledger_csv", "phase": "execute", "label": "dataset CSV",
                       "path": path, "format": ".csv", "status": "ok", "required": False})
    return merged


def _norm_path(value):
    try:
        return str(Path(str(value)).resolve()).lower()
    except (OSError, ValueError):
        return str(value or "").strip().lower()


def _s10_binding(root, entries, ledger_binding):
    """存在执行结果 CSV 时强制做 S10；无 CSV 明确 not_applicable。

    只检查本轮唯一选中的 events，不在多轮歧义时随便拿一份。verify 会重算，
    因此打包后替换 CSV/台账不能靠改 manifest 状态绕过。
    """
    csv_entries = [e for e in entries if e.get("role") == "ledger_csv" and e.get("path")]
    if not csv_entries:
        return {"state": "not_applicable", "reason": "未发现执行结果 CSV；未要求为此另造重复表格",
                "csv_paths": [], "result": None}
    try:
        import delivery_ledger_binding as s10
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "delivery_ledger_binding", Path(__file__).with_name("delivery_ledger_binding.py"))
        s10 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(s10)
    ledger_paths = list((ledger_binding or {}).get("ledger_paths") or [])
    if len(ledger_paths) != 1:
        return {"state": "unbound", "csv_paths": [e["path"] for e in csv_entries],
                "result": None,
                "message": "存在执行结果 CSV，但本轮 events 未唯一绑定；先解决 ledger_binding 轮次歧义"}
    results = []
    all_missing, all_mismatched, any_error, all_chain = [], [], False, True
    for entry in csv_entries:
        result = s10.check(entry["path"], ledger_paths[0])
        results.append({"csv_path": entry["path"], **result})
        all_missing.extend(result.get("missing") or [])
        all_mismatched.extend(result.get("status_mismatched") or [])
        any_error = any_error or bool(result.get("error") or result.get("ledger_errors"))
        all_chain = all_chain and bool(result.get("chain_verified"))
    if any_error:
        state = "invalid"
    elif all_missing or all_mismatched:
        state = "incomplete"
    elif all_chain:
        state = "verified_chain"
    else:
        state = "legacy_id_only"
    return {"state": state, "csv_paths": [e["path"] for e in csv_entries],
            "ledger_path": ledger_paths[0], "result": results[0] if len(results) == 1 else None,
            "results": results,
            "missing": sorted(set(all_missing)),
            "status_mismatched": all_mismatched,
            "evidence_reverified": False}


def _s10_gaps(s10):
    if not isinstance(s10, dict) or s10.get("state") in (None, "not_applicable"):
        return []
    state = s10.get("state")
    if state == "verified_chain":
        return []
    if state == "unbound":
        return [{"code": "s10_ledger_unbound", "role": "ledger_csv",
                 "message": s10.get("message") or "S10 无法唯一确定本轮执行台账"}]
    gaps = []
    for item in s10.get("results") or ([] if s10.get("result") is None else [s10["result"]]):
        csv_path = item.get("csv_path")
        if item.get("error") or item.get("ledger_errors"):
            gaps.append({"code": "s10_ledger_invalid", "role": "ledger_csv",
                         "path": csv_path,
                         "message": item.get("error") or "；".join(item.get("ledger_errors") or [])})
        missing = item.get("missing")
        if missing:
            gaps.append({"code": "s10_case_finish_missing", "role": "ledger_csv",
                         "path": csv_path,
                         "message": "非 NOT_RUN 交付行缺少对应用例 FINISH：" + "、".join(missing[:20])})
        elif state == "legacy_id_only" and not item.get("error"):
            gaps.append({"code": "s10_chain_unverified", "role": "ledger_csv",
                         "path": csv_path,
                         "message": "S10 仅完成 case_id 出现性绑定；旧/无链 events 未通过事件链验真，"
                                    "结论上限待核实。证据哈希与统计仍以 ledger-summary 为准"})
        mismatched = item.get("status_mismatched")
        if mismatched:
            detail = "、".join(
                f"{m['case_id']}(交付 {m['delivery']} / 台账 {m['ledger']})"
                for m in mismatched[:20])
            gaps.append({"code": "s10_status_mismatch", "role": "ledger_csv",
                         "path": csv_path,
                         "message": "交付状态与台账 FINISH 状态不一致：" + detail})
    return gaps


def build(workspace, out_dir=None, title=None, subject=None, notes=None, renderer=None,
          dataset=None, explore_report=False, round_selector=None):
    """总装三阶段产物，返回 manifest；缺必需产物时照出清单并如实标缺口。

    默认只产三个文件：`最终交付.html`（唯一人读入口）、`交付清单.csv`（表格）、
    `delivery-manifest.json`（门禁登记）。完整探索报告是可选增项，加 explore_report
    才生成——交付物多一份就多一处要读，默认不叠。
    """
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise ValueError(f"workspace 不存在：{root}")
    final = Path(out_dir).resolve() if out_dir else root / "final"
    final.mkdir(parents=True, exist_ok=True)

    discovered = discover(root)
    bound = bind_ledger_summary(root, discovered, requested_round=round_selector)
    entries = bound["entries"]
    # 传了 dataset 就是明确要完整报告：不能因为没有 --explore-report 把参数静默丢掉。
    if explore_report or dataset:
        html = render_html(root, final, title=title, subject=subject, notes=notes,
                           renderer=renderer, dataset=dataset)
    else:
        html = {"state": "not_requested",
                "reason": "默认只产自包含交付门面；需要完整探索报告时加 --explore-report"}

    csv_path = final / "交付清单.csv"
    missing = [item["role"] for item in entries
               if item["required"] and item["status"] != "ok"]
    # dataset CSV 可能不在固定 glob 内；显式登记的同样要过 S10，manifest 记摘要，
    # verify 才能发现打包后被替换的内容。
    dataset_bindings, dataset_csvs = _dataset_bindings(root, dataset)
    s10 = _s10_binding(root, _merge_s10_entries(entries, dataset_csvs),
                       bound["binding"])
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "workspace": str(root),
        "final_dir": str(final),
        "built_at": _now(),
        "roles": entries,
        "dataset_bindings": dataset_bindings,
        "ledger_binding": bound["binding"],
        "s10_binding": s10,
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
        writer.writerow(["统一入口", "html_report", "完整探索报告（需 --explore-report）", ".html",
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

    # 轮次绑定必须在 verify 时重算：summary 或 events 在打包后被调换，也不能
    # 仅凭 manifest 中旧路径仍存在就判 ok。重新发现全部轮次，避免新增的 B 轮
    # 在 A 摘要未声明时被漏掉；旧 manifest 无绑定块时不做选择漂移比较。
    recorded_binding = payload.get("ledger_binding")
    requested_round = (recorded_binding or {}).get("requested_round")
    fresh_bound = bind_ledger_summary(root, discover(root), requested_round=requested_round)
    gaps.extend(fresh_bound["binding"]["gaps"])
    # CSV 是可选角色，但 verify 必须重新发现：打包后新增/换入的执行结果表不能
    # 因为不在旧 manifest.roles 中就绕过 S10。
    current_entries = discover(root)
    current_csvs = [e for e in current_entries if e.get("role") == "ledger_csv"]
    recorded_csvs = {e.get("path") for e in payload.get("roles") or []
                     if e.get("role") == "ledger_csv"}
    for entry in current_csvs:
        if entry.get("path") not in recorded_csvs:
            gaps.append({"code": "ledger_csv_unregistered", "role": "ledger_csv",
                         "path": entry.get("path"),
                         "message": "打包后新增或更换了执行结果 CSV；须重新总装以登记并核验 S10"})
    # dataset CSV 不在固定 glob 内：按打包时登记的路径复查存在性与摘要，
    # 再和当前 glob 结果一起重算 S10，替换内容不能只靠改 manifest 蒙混。
    recorded_datasets = payload.get("dataset_bindings") or []
    dataset_paths_now = []
    for item in recorded_datasets:
        path = item.get("path")
        if not path or not Path(path).is_file():
            gaps.append({"code": "dataset_gone", "role": "ledger_csv",
                         "message": f"打包时登记的 dataset CSV 已不存在：{path}"})
            continue
        if item.get("sha256") and _sha256_file(path) != item.get("sha256"):
            gaps.append({"code": "dataset_modified", "role": "ledger_csv",
                         "message": f"dataset CSV 内容在打包后被替换：{path}"})
        dataset_paths_now.append(path)
    fresh_s10 = _s10_binding(root, _merge_s10_entries(current_csvs, dataset_paths_now),
                             fresh_bound["binding"])
    gaps.extend(_s10_gaps(fresh_s10))
    recorded_s10 = payload.get("s10_binding")
    if isinstance(recorded_s10, dict) and recorded_s10.get("state") not in (None, fresh_s10.get("state")):
        gaps.append({"code": "s10_state_changed", "role": "ledger_csv",
                     "message": f"S10 当前状态 {fresh_s10.get('state')} 与打包时 "
                                f"{recorded_s10.get('state')} 不一致"})
    if isinstance(recorded_binding, dict) and recorded_binding:
        old_paths = set(recorded_binding.get("ledger_paths") or [])
        new_paths = set(fresh_bound["binding"]["ledger_paths"])
        old_round = recorded_binding.get("round_id")
        new_round = fresh_bound["binding"].get("round_id")
        if old_paths and new_paths and old_paths != new_paths:
            gaps.append({"code": "summary_selection_changed", "role": "ledger_summary",
                         "message": f"summary 当前绑定轮次 {new_round}（{sorted(new_paths)}）"
                                    f"与打包时 {old_round}（{sorted(old_paths)}）不一致"})
        elif old_round and new_round and old_round != new_round:
            gaps.append({"code": "summary_round_mismatch", "role": "ledger_summary",
                         "message": f"summary 当前轮次 {new_round} 与打包时 {old_round} 不一致"})

    html = payload.get("html_report") or {}
    html_path = html.get("path")
    notices = []
    if html.get("state") == "ok" and (not html_path or not Path(html_path).is_file()):
        gaps.append({"code": "html_gone", "role": "html_report",
                     "message": f"HTML 报告标记已生成但文件不存在：{html_path}"})
    elif html.get("state") == "not_requested":
        # 主动不产完整报告是默认口径（只留一个入口给读者），不记降级也不压档。
        pass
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
    # 截图缺失只提示不压档：截图可由人后补，交付完整性与业务结论不耦合——
    # 把「少张图」写成结论降级的理由，等于让可修复的呈现问题拖垮整轮判定。
    shots = standalone.get("screenshots") or {}
    for fid in shots.get("defects_without_screenshot") or []:
        notices.append({"code": "defect_screenshot_missing", "role": "findings",
                        "message": f"产品缺陷 {fid} 未附截图：建议补 evidence/shots/ 下的图后重跑总装"})
    for text in shots.get("unavailable") or []:
        notices.append({"code": "screenshot_unavailable", "role": "findings", "message": text})
    return {"schema": MANIFEST_SCHEMA, "ok": not gaps,
            "manifest": str(Path(manifest_path).resolve()),
            "workspace": str(root), "gaps": gaps, "notices": notices,
            "verdict_ceiling_suggestion": None if not gaps else "待核实"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="三阶段统一交付总装")
    parser.add_argument("--workspace", help="任务工作区（含三阶段产物）")
    parser.add_argument("--round", dest="round_selector",
                        help="限定本轮 round_id；summary 已声明其他轮次时仍判 mismatch，不能覆盖事实源")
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
    parser.add_argument("--explore-report", action="store_true",
                        help="额外产出完整探索报告 HTML；默认只产一个自包含交付门面，避免多份要读")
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
                     dataset=args.dataset, explore_report=args.explore_report,
                     round_selector=args.round_selector)
    result = verify(manifest["manifest_path"])
    print(json.dumps({"manifest": manifest["manifest_path"],
                      "csv_index": manifest["csv_index"],
                      "ledger_binding": manifest["ledger_binding"],
                      "standalone_html": manifest.get("standalone_html"),
                      "html_report": manifest["html_report"],
                      "missing_required": manifest["missing_required"],
                      "gaps": result.get("gaps") or []}, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main())
