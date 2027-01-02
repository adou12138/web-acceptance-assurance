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
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adjudication_semantics as sem  # noqa: E402
import field_signals as _FIELD_SIGNALS  # noqa: E402
import observation_review as _OBSERVATION_REVIEW  # noqa: E402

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
# 单值角色：同一轮只能有一份，出现多个候选不静默择一（阶段/裁决类产物不允许靠文件名猜最新）。
SINGLE_VALUED_ROLES = {"review", "cases", "adversarial", "ledger_summary",
                       "findings", "verdict", "report_md", "verdict_check"}
# 兼容 01-plan/02-execute/03-adjudicate 分目录布局；轮次目录仍在 runs/* 下由 SEARCH_PREFIXES 处理。
PHASE_DIRS = {"plan": "01-plan", "execute": "02-execute", "adjudicate": "03-adjudicate"}
GAP_ACTIONS = {
    "not_produced": "运行对应阶段产出该产物后重新总装",
    "locate_failed": "核对显式引用/路径是否指向本任务真实文件；不要跨任务或全盘猜路径",
    "reference_conflict": "移走或删除多余/过期候选，保留唯一本轮依据后重新总装",
    "evidence_invalid": "重新生产非空且格式合法的产物，不得用空文件或旧版本占位",
    "not_applicable": "本轮不适用，无需处理",
}

CSV_COLUMNS = ("阶段", "角色", "说明", "格式", "来源路径", "状态")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _within_root(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def _artifact_problem(path):
    """返回 (category, message)；合法非空产物返回 None。只做最小可核验检查，不猜业务语义。"""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as exc:
        return "locate_failed", f"无法读取：{type(exc).__name__}"
    if size <= 0:
        return "evidence_invalid", "空文件（0 字节），不能作为已交付证据"
    suffix = p.suffix.lower()
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return "evidence_invalid", f"不可读文本：{type(exc).__name__}"
    if not text.strip():
        return "evidence_invalid", "仅含空白，无有效内容"
    if suffix == ".json":
        try:
            json.loads(text)
        except ValueError as exc:
            return "evidence_invalid", f"JSON 非法：{exc}"
    elif suffix == ".jsonl":
        stripped = text.strip()
        if stripped.startswith("["):
            try:
                if not isinstance(json.loads(stripped), list):
                    return "evidence_invalid", "JSONL 内容不是数组或行对象"
            except ValueError as exc:
                return "evidence_invalid", f"JSON 数组非法：{exc}"
        else:
            for number, line in enumerate(stripped.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError as exc:
                    return "evidence_invalid", f"第 {number} 行 JSON 非法：{exc}"
                if not isinstance(item, dict):
                    return "evidence_invalid", f"第 {number} 行不是对象"
    return None


def discover(workspace):
    """按单一来源扫描真实产物；返回角色条目列表，不改写任何业务结论。

    只在本任务工作区根、约定阶段目录（01-plan/02-execute/03-adjudicate）与
    轮次目录（runs/*、ledger-*）按固定 glob 发现，禁止全盘递归猜最新，也不
    跨越工作区去借相邻旧任务的同名文件。单值角色命中多个候选时标 conflict，
    不静默择一；空文件/无法解析标 invalid，不冒充已交付。
    """
    root = Path(workspace).resolve()
    entries = []
    for spec in DELIVERY_ROLES:
        matches, seen, outside = [], set(), []
        if spec["role"] in RUN_SCOPED_ROLES:
            prefixes = list(SEARCH_PREFIXES)
            for phase_dir in PHASE_DIRS.values():
                prefixes.append(phase_dir)
                prefixes.extend(f"{phase_dir}/{p}" for p in SEARCH_PREFIXES)
            prefixes = tuple(dict.fromkeys(prefixes))
        else:
            prefixes = ("", PHASE_DIRS.get(spec["phase"], ""))
        for glob_name in (spec["glob"], *ALT_GLOBS.get(spec["role"], ())):
            for prefix in prefixes:
                if not prefix:
                    pattern = glob_name
                else:
                    pattern = f"{prefix}/{glob_name}"
                for path in sorted(root.glob(pattern)):
                    if not _within_root(path, root):
                        outside.append(str(path))
                        continue
                    try:
                        key = str(path.resolve())
                    except OSError:
                        key = str(path)
                    if key in seen:
                        continue
                    seen.add(key)
                    matches.append(path)
            if matches:
                break
        fmt = Path(spec["glob"]).suffix or "jsonl"
        if outside and not matches:
            entries.append({"role": spec["role"], "phase": spec["phase"],
                            "label": spec["label"], "format": fmt, "path": None,
                            "required": spec["required"], "status": "invalid",
                            "problem": "locate_failed", "reason": "候选路径越出任务工作区边界",
                            "next_action": GAP_ACTIONS["locate_failed"]})
            continue
        if not matches:
            category = "not_produced" if spec["required"] else "not_applicable"
            entries.append({"role": spec["role"], "phase": spec["phase"],
                            "label": spec["label"], "format": fmt, "path": None,
                            "required": spec["required"], "status": "missing",
                            "problem": category, "next_action": GAP_ACTIONS[category]})
            continue
        if spec["role"] in SINGLE_VALUED_ROLES and len(matches) > 1:
            entries.append({"role": spec["role"], "phase": spec["phase"],
                            "label": spec["label"], "format": fmt, "path": None,
                            "required": spec["required"], "status": "conflict",
                            "problem": "reference_conflict",
                            "candidates": [str(p) for p in matches],
                            "next_action": GAP_ACTIONS["reference_conflict"]})
            continue
        for path in matches:
            problem = _artifact_problem(path)
            entry = {"role": spec["role"], "phase": spec["phase"],
                     "label": spec["label"], "format": path.suffix or "jsonl",
                     "row_path": str(path), "required": spec["required"]}
            if problem:
                entry.update({"path": None, "status": "invalid", "problem": problem[0],
                              "reason": problem[1], "next_action": GAP_ACTIONS[problem[0]]})
            else:
                entry.update({"path": str(path), "status": "ok"})
            entries.append(entry)
    return entries


def _find_one(root, glob_name):
    hits = sorted(root.glob(glob_name))
    return str(hits[0]) if hits else None


def _load_finding_records(path):
    """与 render_report_html / phase_gate 相同输入：JSONL 或 JSON 数组。"""
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("裁决条目必须是 JSON 数组或 JSONL")
        return data
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def select_findings(root, entries=None, explicit=None):
    """唯一裁决输入选择器：显式 --findings 与自动发现共用同一口径。

    返回 state ∈ ok / missing / invalid / conflict。显式路径必须与自动发现选中
    的同一份文件一致；不一致、自动发现缺失/冲突/无效都判 conflict/invalid，
    不静默择一。显式路径用于 workspace=None 的纯校验调用时不与自动发现比较。
    """
    root = Path(root).resolve()
    entries = entries if entries is not None else discover(root)
    fentries = [e for e in entries if e.get("role") == "findings"]
    bad = [e for e in fentries if e.get("status") in {"conflict", "invalid"}]
    ok = [e for e in fentries if e.get("status") == "ok" and e.get("path")]
    auto_path = str(Path(ok[0]["path"]).resolve()) if len(ok) == 1 else None
    explicit_resolved = None
    if explicit:
        explicit_resolved = str(Path(explicit).resolve())
    if bad and not ok:
        item = bad[0]
        return {"state": "conflict" if item.get("status") == "conflict" else "invalid",
                "path": None, "auto_path": None, "explicit": explicit_resolved,
                "candidates": item.get("candidates"),
                "reason": item.get("reason") or (
                    f"裁决明细存在多个候选：{item.get('candidates')}"
                    if item.get("status") == "conflict" else "裁决明细产物无效")}
    if len(ok) > 1:
        return {"state": "conflict", "path": None, "auto_path": None,
                "explicit": explicit_resolved, "candidates": [e["path"] for e in ok],
                "reason": "裁决明细存在多个候选，不静默择一"}
    if explicit_resolved:
        if not Path(explicit_resolved).is_file():
            return {"state": "invalid", "path": None, "auto_path": auto_path,
                    "explicit": explicit_resolved, "reason": f"显式裁决文件不存在：{explicit_resolved}"}
        if root is not None and auto_path is None:
            return {"state": "conflict", "path": None, "auto_path": None,
                    "explicit": explicit_resolved, "candidates": [],
                    "reason": "显式 --findings 与自动发现冲突：工作区未发现可对应的裁决明细"}
        if auto_path and _norm_path(explicit_resolved) != _norm_path(auto_path):
            return {"state": "conflict", "path": None, "auto_path": auto_path,
                    "explicit": explicit_resolved, "candidates": [auto_path, explicit_resolved],
                    "reason": f"显式 --findings 与自动发现冲突：显式 {explicit_resolved} ≠ 自动 {auto_path}"}
        return {"state": "ok", "path": explicit_resolved, "auto_path": auto_path,
                "explicit": explicit_resolved, "source": "explicit_matches_auto"}
    if auto_path:
        return {"state": "ok", "path": auto_path, "auto_path": auto_path,
                "explicit": None, "source": "auto_discovered"}
    return {"state": "missing", "path": None, "auto_path": None, "explicit": None,
            "reason": "未发现裁决明细 findings.jsonl（显式 --findings 未提供）"}


def validate_findings(records):
    """调用与 check-adjudication / complete 相同的合规口径；返回 (blocking, notices)。"""
    try:
        import phase_gate as pg
    except ImportError:  # 独立脚本目录运行
        import importlib.util
        spec = importlib.util.spec_from_file_location("phase_gate", Path(__file__).with_name("phase_gate.py"))
        pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pg)
    violations = pg.check_adjudications(records)
    blocking = [v for v in violations if not v.get("notice")]
    notices = [v for v in violations if v.get("notice")]
    return blocking, notices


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
        summary_entries = [e for e in entries
                           if e.get("role") == "ledger_summary" and e.get("status") == "ok"
                           and e.get("path")]
        if len(summary_entries) == 1:
            summary_path = summary_entries[0]["path"]
        else:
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


def _evidence_link_html(ref, root, link_base):
    """工作区内真实文件型证据引用 → 脱敏相对链接；ID/越界/不存在保持原文。"""
    text = str(ref).strip()
    if not text:
        return None
    try:
        root = Path(root).resolve()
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
    return f'<a href="{_esc(href)}">{_esc(text)}</a>'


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
    # 门面与自动报告共用同一批已发现产物（支持 01/02/03 阶段目录与 r轮次目录），
    # 不能只 glob 工作区根导致阶段目录里明明有产物却显示「未提供」。
    def _role_path(role):
        for item in entries:
            if item.get("role") == role and item.get("status") == "ok" and item.get("path"):
                return item["path"]
        return None
    summary_path = _role_path("ledger_summary") or _find_one(root, "ledger-summary.json")
    if summary_path:
        try:
            summary = json.loads(Path(summary_path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            summary = {}
    findings = _load_lines(_role_path("findings") or _find_one(root, "findings.jsonl"))
    headline = summary.get("headline") or {}
    counts = _counts(summary)
    ceiling = summary.get("verdict_ceiling") or headline.get("verdict_ceiling") or "未提供"
    html_report = manifest.get("html_report") or {}
    report_state = html_report.get("state")
    report_bad = report_state in {"rejected", "failed", "skipped"}
    report_degraded = report_state == "degraded"
    if report_bad:
        ceiling = "待核实（正式报告未签发）"
    elif report_degraded:
        ceiling = "待核实（阶段性报告：非完整）"
    summary_adj = sem.summarize_findings(findings)
    adj_groups = summary_adj["groups"]
    defects = adj_groups["confirmed_defect"]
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
    if report_bad or report_degraded:
        label = ("正式验收报告未签发（输入冲突或生成失败）" if report_bad
                 else "阶段性报告（非完整验收报告）")
        parts.append('<div class="card" style="border-color:#f0b4b4;background:#fff8f6">')
        parts.append(f'<p class="warn" style="font-weight:600;margin:0 0 6px">{_esc(label)}</p>')
        reason = html_report.get("reason")
        if reason:
            parts.append(f'<p class="line">原因：{_esc(reason)}</p>')
        gaps = [g for g in (manifest.get("delivery_gaps") or [])
                if isinstance(g, dict) and g.get("message")]
        if gaps:
            parts.append("<ul>")
            for gap in gaps[:6]:
                parts.append(f'<li>{_esc(gap.get("message"))}</li>')
            parts.append("</ul>")
        if report_bad:
            parts.append('<p class="line note">本页仅为交付索引，不构成通过或正式签发结论；'
                         '请先消解冲突/修复失败后重新收尾。</p>')
        parts.append("</div>")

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
                 f' · 体验建议 {len(adj_groups["experience_suggestion"])} 条（不计缺陷）'
                 f' · 风险待补证 {len(adj_groups["risk"])} 条（不计缺陷）'
                 f' · 环境故障 {len(env_faults)} 类</p>')
    parts.append("</div>")

    corrected_items = [f for f in findings or [] if isinstance(f, dict) and sem.self_correction(f)]
    if corrected_items:
        parts.append("<h2>结论纠偏（反例校正）</h2>")
        for item in corrected_items:
            fid = item.get("id") or "未编号"
            info = sem.self_correction(item)
            cid = f"（{_esc(info.get('id'))}）" if info.get("id") else ""
            parts.append(f'<p class="warn"><b>{_esc(fid)}</b>{cid}：'
                         f'{_esc(sem.self_correction_text(item))}</p>')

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
    card_items = [f for f in findings if sem.disposition(f) in
                  {"confirmed_defect", "unconfirmed_defect", "non_defect"}]
    for item in card_items:
        fid = item.get("id") or "未编号"
        parts.append('<div class="finding">')
        parts.append(f'<h3>{_esc(fid)}　{_esc(item.get("title"))}</h3>')
        tags = [_cn(CN_CLASS, item.get("classification")), _cn(CN_STATUS, item.get("status"))]
        if item.get("severity"):
            tags.append(_cn(CN_SEVERITY, item["severity"]))
        if item.get("evidence_grade"):
            tags.append(str(item["evidence_grade"]))
        disp = sem.disposition(item)
        support_blocked = (item.get("classification") == "product_defect"
                           and sem.defect_support_blocks_confirmation(item))
        if disp == "unconfirmed_defect":
            tags.append("确认依据不足（待确认）" if support_blocked
                        else "未达 E1 确认条件（待核实）")
        parts.append('<div class="tags">' + "".join(f"<span>{_esc(t)}</span>" for t in tags) + "</div>")
        if support_blocked:
            parts.append(f'<p class="warn"><b>待确认原因：</b>'
                         f'{_esc(sem.support_reason(item))}；事实观察与证据按原文保留，'
                         '不按确认缺陷计数。</p>')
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
        fields = sem.display_fields(item)
        for key, label in sem.FIELD_LABELS:
            if key == "evidence_refs":
                continue
            if fields.get(key):
                parts.append(f'<p><b>{_esc(label)}：</b>{_esc(fields[key])}</p>')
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
            if disp == "confirmed_defect":
                no_shot.append(str(fid))
                parts.append('<p class="warn">未附截图（产品缺陷建议补一张，写 screenshots 字段）</p>')
        refs = item.get("evidence_refs") or []
        if refs:
            ref_html = [_evidence_link_html(r, root, final_dir) or _esc(str(r)) for r in refs]
            parts.append(f'<p class="note">证据：{"；".join(ref_html)}</p>')
        tc = item.get("tc_refs") or []
        if tc:
            parts.append(f'<p class="note">关联用例：{_esc("、".join(str(t) for t in tc))}</p>')
        parts.append("</div>")

    def _standalone_advice_section(heading, adv_items, *, with_reason=False):
        parts.append(f"<h2>{_esc(heading)}</h2>")
        parts.append('<table><tr><th>条目</th><th>位置</th><th>观察</th><th>依据</th><th>影响</th>'
                     '<th>建议</th><th>优先级</th><th>验证方法</th><th>证据引用</th>'
                     + ("<th>风险说明</th>" if with_reason else "") + "</tr>")
        for item in adv_items:
            fid = item.get("id") or "未编号"
            ident = f"<b>{_esc(fid)}</b>" + (f"<br>{_esc(item.get('title'))}" if item.get("title") else "")
            fields = sem.display_fields(item)
            cells = [ident] + [_esc(fields.get(k)) or "未提供" for k in
                               ("location", "observation", "basis", "impact", "suggestion",
                                "priority", "verification_method")]
            fields_refs = fields["evidence_refs"]
            if fields_refs:
                ref_cells = [_evidence_link_html(r, root, final_dir) or _esc(r) for r in fields_refs]
                cells.append("；".join(ref_cells))
            else:
                cells.append("未提供")
            if with_reason:
                reasons = sem.risk_reasons(item)
                cells.append(_esc("；".join(reasons)) if reasons else "未提供")
            parts.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        parts.append("</table>")

    if adj_groups["experience_suggestion"]:
        _standalone_advice_section("体验建议（单列，不计缺陷）", adj_groups["experience_suggestion"])
    if adj_groups["risk"]:
        _standalone_advice_section("风险（依据不足，待补证，不计缺陷）", adj_groups["risk"],
                                   with_reason=True)
    if adj_groups["excluded_preference"]:
        pref_ids = "、".join(str(f.get("id") or "未编号") for f in adj_groups["excluded_preference"])
        parts.append(f'<p class="note">纯偏好条目 {len(adj_groups["excluded_preference"])} 条已排除'
                     f'出建议与缺陷计数：{_esc(pref_ids)}</p>')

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
                            "unavailable": shot_problems},
            "adjudication_summary": summary_adj["counts"]}


GATE_CANDIDATES = ("exploration-gate.json", "exploration-report.json",
                   "exploration-state.json", "gate-report.json")


def _gate_candidates(root, entries, binding):
    """按确定约定列探索门禁候选；不遍历全盘、不取 mtime 最新。"""
    root = Path(root)
    paths = []
    prefixes = ["", PHASE_DIRS["execute"], PHASE_DIRS["adjudicate"]]
    for ledger in (binding or {}).get("ledger_paths") or []:
        parent = Path(ledger).parent
        if _within_root(parent, root) and str(parent) not in [str(root)]:
            prefixes.append(str(parent.relative_to(root)))
    for name in GATE_CANDIDATES:
        for prefix in dict.fromkeys(prefixes):
            candidate = (root / prefix / name) if prefix else (root / name)
            if candidate.is_file() and _within_root(candidate, root):
                paths.append(candidate)
    for entry in entries or []:
        if entry.get("role") == "gap_view" and entry.get("status") == "ok" and entry.get("path"):
            paths.append(Path(entry["path"]))
    out, seen = [], set()
    for path in paths:
        key = _norm_path(path)
        if key in seen:
            continue
        seen.add(key)
        payload = _read_json_object(path)
        if isinstance(payload, dict) and isinstance(payload.get("gate"), dict):
            out.append((path, payload))
    return out


def _write_derived_ledger_csv(out_path, cases_path, summary):
    """用例结果表无生产者时，从可信用例清单 + 真实 ledger-summary 派生并标明来源。

    只做确定性转换：用例顺序来自 cases 文件（缺 cases 时按 summary.outcomes 排序），
    状态只取 summary.outcomes（缺失记 NOT_RUN，不猜 PASS）；view/action/risk 只取
    用例既有字段或中性默认值，并在表头旁不可声明——来源写入 manifest.report_inputs。
    """
    cases = []
    if cases_path:
        payload = _read_json_object(cases_path)
        if isinstance(payload, dict) and isinstance(payload.get("testcases"), list):
            cases = [c for c in payload["testcases"] if isinstance(c, dict) and c.get("id")]
    outcomes = summary.get("outcomes") if isinstance(summary, dict) else None
    outcomes = outcomes if isinstance(outcomes, dict) else {}
    rows = []
    seen = set()
    for case in cases:
        cid = str(case.get("id") or "").strip()
        if not cid or cid in seen:
            continue
        seen.add(cid)
        info = outcomes.get(cid) if isinstance(outcomes.get(cid), dict) else {}
        status = str(info.get("status") or "NOT_RUN")
        if status not in CN_COUNTS:
            status = "BLOCKED"
        views = case.get("views")
        view = "、".join(str(v) for v in views) if isinstance(views, list) and views else "功能"
        priority = str(case.get("priority") or "normal").lower()
        risk = {"high": "high", "p0": "high", "critical": "high", "blocker": "high",
                "low": "low", "p2": "low"}.get(priority, "medium")
        rows.append({"view": view, "id": cid,
                     "action": str(case.get("title") or cid)[:300],
                     "risk": risk, "status": status})
    for cid in sorted(outcomes):
        if cid in seen:
            continue
        info = outcomes.get(cid) if isinstance(outcomes.get(cid), dict) else {}
        status = str(info.get("status") or "NOT_RUN")
        if status not in CN_COUNTS:
            status = "BLOCKED"
        rows.append({"view": "功能", "id": cid, "action": cid, "risk": "medium", "status": status})
    if not rows:
        return None
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["view", "id", "action", "risk", "status"])
        writer.writeheader()
        writer.writerows(rows)
    return out_path


def _validate_dataset_specs(root, dataset):
    """校验手工 dataset 的每个输入都在本任务工作区内、真实、非空且格式可读。"""
    problems, parsed_items = [], []
    for spec in dataset or []:
        parsed = _parse_dataset_spec(spec)
        if not parsed:
            problems.append(("locate_failed", f"dataset 形状不合法（需 标注::CSV::门禁JSON）：{spec}"))
            continue
        label, csv_part, gate_part = parsed
        csv_file = Path(csv_part)
        if not csv_file.is_absolute():
            csv_file = Path(root) / csv_file
        gate_file = Path(gate_part)
        if not gate_file.is_absolute():
            gate_file = Path(root) / gate_file
        bad = False
        for path, name in ((csv_file, "台账 CSV"), (gate_file, "探索门禁 JSON")):
            if not _within_root(path, root):
                problems.append(("locate_failed", f"{name} 越出工作区边界：{path}"))
                bad = True
                continue
            if not path.is_file():
                problems.append(("locate_failed", f"{name} 不存在：{path}"))
                bad = True
                continue
            if path.stat().st_size <= 0:
                problems.append(("evidence_invalid", f"{name} 为空文件：{path}"))
                bad = True
        if not bad:
            gate_payload = _read_json_object(gate_file)
            if not isinstance(gate_payload, dict) or not isinstance(gate_payload.get("gate"), dict):
                problems.append(("evidence_invalid", f"探索门禁 JSON 缺少顶层 gate 对象：{gate_file}"))
                bad = True
        if not bad:
            parsed_items.append((label, csv_file.resolve(), gate_file.resolve(), spec))
    return parsed_items, problems


def _safe_unlink(path):
    try:
        Path(path).unlink()
    except OSError:
        pass


def _archive_previous_report(out, final_dir):
    """成功替换前保全旧报告原件：写历史副本、校验哈希一致后才允许原子替换。

    归档失败直接抛错；调用方据此保留 canonical 原文件不动，绝不先删后写。
    """
    out = Path(out)
    digest = _sha256_file(out)
    if digest is None:
        raise OSError("无法读取旧报告原件")
    data = out.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise OSError("旧报告原件哈希校验不稳定")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    history = Path(final_dir) / "history"
    history.mkdir(parents=True, exist_ok=True)
    base = f"验收报告-{stamp}-{digest[:8]}"
    target = history / f"{base}.html"
    seq = 2
    while target.exists():
        target = history / f"{base}-{seq}.html"
        seq += 1
    tmp_archive = history / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with tmp_archive.open("xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_archive, target)
        if _sha256_file(target) != digest:
            raise OSError("历史归档副本哈希与原件不一致")
    except Exception:
        _safe_unlink(tmp_archive)
        _safe_unlink(target)
        raise
    return {"archived_to": str(target), "sha256": digest, "bytes": len(data)}


def _check_rendered_html(path, rows, findings):
    """核验生成文件可读、非空，标题/汇总与逐例 ID/缺陷证据引用/建议分账计数实际落盘。"""
    problems = []
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        return [f"报告不可读：{type(exc).__name__}: {exc}"]
    if len(text.strip()) < 200 or "<html" not in text.lower():
        problems.append("报告为空壳或缺少 HTML 结构")
    if "<title>" not in text or "</html>" not in text.lower():
        problems.append("报告缺少标题或未闭合")
    if f"<div class='n'>{len(rows)}</div>" not in text and f">{len(rows)}<" not in text:
        problems.append("报告未呈现台账记录总数")
    for row in rows[:200]:
        ident = str(row.get("id") or "")
        if ident and ident not in html.escape(ident) and html.escape(ident) not in text:
            problems.append(f"报告缺少逐例 ID：{ident}")
            break
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        fid = str(finding.get("id") or "").strip()
        if fid and html.escape(fid) not in text:
            problems.append(f"报告缺少裁决条目：{fid}")
            break
        sc_info = sem.self_correction(finding)
        if sc_info:
            if "结论纠偏" not in text:
                problems.append(f"报告缺少结论纠偏提示：{fid}")
                break
            sc_key = sc_info.get("narrowed_scope_text") or sc_info.get("next_action") or ""
            if sc_key and html.escape(str(sc_key)) not in text:
                problems.append(f"报告结论纠偏缺少收窄范围/下一步：{fid}")
                break
        if not sem.is_confirmed_defect(finding):
            continue  # 非确认缺陷条目在报告中只列摘要/建议，不渲染缺陷四要素证据引用
        for ref in finding.get("evidence_refs") or []:
            ref_text = str(ref)
            if ref_text.strip() and html.escape(ref_text) not in text:
                problems.append(f"报告缺少证据引用：{ref_text}")
                break
        else:
            continue
        break
    if findings is not None:
        summary = sem.summarize_findings(findings)
        header = f"裁决条目共 {summary['counts']['total']} 条，其中确认缺陷 {summary['counts']['confirmed_defects']} 条"
        if header not in text:
            problems.append("报告裁决计数与所选裁决输入不一致：" + header)
        if findings and f"体验建议 {summary['counts']['experience_suggestions']} 条" not in text:
            problems.append("报告未呈现体验建议分账计数")
        if findings and f"风险待补证 {summary['counts']['risks']} 条" not in text:
            problems.append("报告未呈现风险分账计数")
    return problems


def render_html(workspace, final_dir, title=None, subject=None, notes=None, renderer=None,
                dataset=None, entries=None, binding=None, findings_path=None):
    """复用既有渲染器产出 HTML 报告；自动映射本轮真实输入，缺失/冲突如实降级或拒签。

    保留手工 dataset 优先与兼容；自动模式只用已登记产物和确定路径：
      本轮用例 + 合法 ledger-summary + findings + 覆盖/门禁（存在时）
      → 现有结果 CSV 优先，无生产者则从用例+summary 派生并标注来源。
    手工 dataset 与自动发现的结果表/门禁冲突时拒绝正式签发，不静默择一。
    """
    root = Path(workspace).resolve()
    final_dir = Path(final_dir)
    final_dir.mkdir(parents=True, exist_ok=True)
    out = final_dir / "验收报告.html"
    # 不预删旧报告：本轮先写隔离临时文件并核验，成功才归档原件 + 原子替换；
    # 拒绝/失败只清理临时文件，旧原件保持哈希不变，当前入口由门面警示承接。
    tmp_out = final_dir / f".验收报告.{uuid.uuid4().hex}.tmp.html"
    script = Path(renderer) if renderer else Path(__file__).with_name("render_report_html.py")
    root_entries = entries if entries is not None else discover(root)
    by_role = {}
    for item in root_entries:
        by_role.setdefault(item.get("role"), []).append(item)
    summary_entry = next((e for e in by_role.get("ledger_summary", [])
                          if e.get("status") == "ok"), None)
    findings_entry = next((e for e in by_role.get("findings", [])
                           if e.get("status") == "ok"), None)
    cases_entry = next((e for e in by_role.get("cases", []) if e.get("status") == "ok"), None)
    summary_path = summary_entry.get("path") if summary_entry else None
    selection = select_findings(root, root_entries, explicit=findings_path)
    findings_path = selection.get("path") if selection.get("state") == "ok" else None
    cases_path = cases_entry.get("path") if cases_entry else None
    summary = _read_json_object(summary_path) if summary_path else None
    findings = []
    missing, conflicts, degraded_reasons, problems = [], [], [], []
    if findings_path:
        try:
            findings = _load_finding_records(findings_path)
        except (OSError, ValueError) as exc:
            problems.append(f"裁决明细不可读：{type(exc).__name__}: {exc}")
    sources = {"summary": summary_path, "findings": findings_path, "cases": cases_path,
               "gate": None, "ledger_csv": None, "derived_csv": False}
    selection_block = None
    if selection.get("state") in {"conflict", "invalid"}:
        conflicts.append(f"裁决输入冲突/无效：{selection.get('reason')}")
        selection_block = selection
    elif selection.get("state") == "missing":
        missing.append("裁决明细 findings.jsonl（" + str(selection.get("reason") or "未发现") + "）")
        conflicts.append("缺少裁决输入，不能正式签发：" + str(selection.get("reason") or "未发现 findings.jsonl"))
        selection_block = selection
    else:
        blocking, notices = validate_findings(findings)
        # S3（LH-GOAL-REVIEW）：现场采集字段提取的开放信号必须有裁决去向才能签发；
        # 否则高价值信号在交付静默消失。旧报告保全逻辑不变，这里只追加阻断项。
        collection_entry = next((e for e in by_role.get("collection", [])
                                 if e.get("status") == "ok" and e.get("path")), None)
        if collection_entry:
            collection_records = None
            try:
                collection_records = _load_finding_records(collection_entry["path"])
                blocking = list(blocking) + _FIELD_SIGNALS.audit_violations(
                    collection_records, findings)
            except (OSError, ValueError) as exc:
                blocking = list(blocking) + [{
                    "index": -1, "code": "field_signal_extract_failed",
                    "message": f"现场字段信号提取失败，无法确认信号去向：{exc}"}]
            if collection_records is not None:
                try:
                    blocking = list(blocking) + _OBSERVATION_REVIEW.audit_findings(
                        findings, collection_records=collection_records)
                except Exception as exc:  # noqa: BLE001 - 纠偏审计失败必须阻断
                    blocking = list(blocking) + [{
                        "index": -1, "code": "self_correction_audit_failed",
                        "message": f"全称结论纠偏审计失败，无法确认结论适用范围：{exc}"}]
        selection_block = dict(selection)
        selection_block["blocking_violations"] = blocking
        selection_block["notices"] = notices
        if blocking:
            conflicts.append(
                f"裁决条目存在 {len(blocking)} 处结构违规，拒绝正式签发："
                f"{blocking[0].get('code')}（{blocking[0].get('message', '')[:100]}）")
    if not summary_path:
        missing.append("台账摘要 ledger-summary.json")
    elif summary is None:
        problems.append("台账摘要不是可读 JSON 对象")
    if findings_path is None and selection.get("state") == "ok":
        missing.append("裁决明细 findings.jsonl")
    if not cases_path and not (isinstance(summary, dict) and summary.get("outcomes")):
        missing.append("本轮用例 cases-*.json / 台账 outcomes")
    for role in ("cases", "verdict", "ledger_summary", "ledger_csv"):
        for item in by_role.get(role, []):
            if item.get("status") == "conflict":
                conflicts.append(f"{role} 存在多个候选：{item.get('candidates')}")
            elif item.get("status") == "invalid":
                conflicts.append(f"{role} 产物无效：{item.get('reason') or item.get('problem')}")
    for item in by_role.get("findings", []):
        if item.get("status") == "conflict" and not any("裁决输入" in c for c in conflicts):
            conflicts.append(f"findings 存在多个候选：{item.get('candidates')}")
        elif item.get("status") == "invalid" and not any("裁决输入" in c for c in conflicts):
            conflicts.append(f"findings 产物无效：{item.get('reason') or item.get('problem')}")
    for gap in (binding or {}).get("gaps") or []:
        conflicts.append(f"{gap.get('code')}: {gap.get('message')}")

    specs = []
    if dataset:
        parsed_items, ds_problems = _validate_dataset_specs(root, dataset)
        problems.extend(f"{cat}: {msg}" for cat, msg in ds_problems)
        if not ds_problems:
            # 手工 dataset 与自动发现的候选冲突时拒绝正式签发；同路径复用不算冲突。
            discovered_csv = [Path(e["path"]).resolve() for e in by_role.get("ledger_csv", [])
                              if e.get("status") == "ok" and e.get("path")]
            explicit_csv = [item[1] for item in parsed_items]
            if discovered_csv and any(p not in explicit_csv for p in discovered_csv):
                conflicts.append("手工 dataset 与本轮自动发现的执行结果表不一致："
                                 + "、".join(str(p) for p in discovered_csv))
            discovered_gates = _gate_candidates(root, root_entries, binding)
            explicit_gates = [item[2] for item in parsed_items]
            if len(discovered_gates) > 1 and any(p.resolve() not in explicit_gates
                                                 for p, _ in discovered_gates):
                conflicts.append("探索门禁存在多个候选，手工 dataset 无法消解歧义")
            for item in parsed_items:
                specs.append(item[3])
            sources["gate"] = str(parsed_items[0][2]) if len(parsed_items) == 1 else [str(i[2]) for i in parsed_items]
            sources["ledger_csv"] = str(parsed_items[0][1]) if len(parsed_items) == 1 else [str(i[1]) for i in parsed_items]
    else:
        gates = _gate_candidates(root, root_entries, binding)
        if len(gates) > 1:
            conflicts.append("探索门禁存在多个不同候选，不静默择一："
                             + "、".join(str(p) for p, _ in gates))
        gate_path = gates[0][0] if len(gates) == 1 else None
        sources["gate"] = str(gate_path) if gate_path else None
        csv_entries = []
        for entry in by_role.get("ledger_csv", []):
            if entry.get("status") == "ok" and entry.get("path"):
                csv_entries.append(Path(entry["path"]).resolve())
            elif entry.get("status") in {"conflict", "invalid"}:
                conflicts.append(f"执行结果表 {entry.get('status')}: {entry.get('reason')}")
        seen_csv = []
        for p in csv_entries:
            if p not in seen_csv:
                seen_csv.append(p)
        if len(seen_csv) > 1:
            conflicts.append("执行结果表存在多个候选，不静默择一："
                             + "、".join(str(p) for p in seen_csv))
        ledger_csv = seen_csv[0] if len(seen_csv) == 1 else None
        derived = False
        if ledger_csv is None and not conflicts:
            # 无生产者：从本轮用例 + 合法 summary 派生到 final 同目录，不改写上游产物。
            derived_path = _write_derived_ledger_csv(
                Path(final_dir) / "派生_执行结果表.csv", cases_path, summary or {})
            if derived_path:
                ledger_csv = derived_path
                derived = True
        if ledger_csv:
            sources["ledger_csv"] = str(ledger_csv)
            sources["derived_csv"] = derived
        else:
            if not any("执行结果表" in c for c in conflicts):
                missing.append("可确定的台账 CSV（执行结果表无生产者且无法从用例+摘要派生）")
        if ledger_csv and gate_path:
            specs.append(f"{'派生摘要' if derived else '本轮'}::{ledger_csv}::{gate_path}")
        elif ledger_csv and not gate_path and not conflicts:
            degraded_reasons.append("缺少可唯一确定的探索门禁 JSON：覆盖/缺口状态未纳入本报告")
            specs.append(f"{'派生摘要' if derived else '本轮'}::{ledger_csv}")

    summary_counts = sem.summarize_findings(findings)["counts"] if findings_path else None
    report_inputs = {
        "mode": "explicit_dataset" if dataset else "auto",
        "sources": sources,
        "missing": missing,
        "conflicts": conflicts,
        "degraded_reasons": degraded_reasons,
        "problems": problems,
        "formally_signed": False,
        "derived_csv": bool(sources.get("derived_csv")),
        "adjudication_selection": selection_block,
        "adjudication_summary": summary_counts,
    }
    if conflicts or problems:
        return {"state": "rejected", "reason": "；".join(conflicts + problems)[:800],
                "report_inputs": report_inputs}
    if not specs:
        reason = "缺少真实台账 CSV 或可派生的本轮用例/摘要输入：" + "；".join(missing or ["无可用记录"])
        return {"state": "skipped", "reason": reason, "report_inputs": report_inputs}

    cmd = [sys.executable, str(script), "--output", str(tmp_out), "--workspace-root", str(root)]
    report_title = title or ("阶段性验收报告（非完整）" if degraded_reasons else "验收报告")
    if degraded_reasons and title and "阶段性" not in title:
        report_title = f"阶段性{title}（非完整）"
    cmd += ["--title", report_title]
    subject = subject or ("阶段性报告：输入不完整，不能冒充完整验收结论"
                          if degraded_reasons else "")
    if subject:
        cmd += ["--subject", subject]
    for spec in specs:
        cmd += ["--dataset", spec]
    for reason in degraded_reasons:
        cmd += ["--degraded-reason", reason]
    if summary_path and summary is not None:
        cmd += ["--summary", summary_path]
    if findings_path:
        cmd += ["--adjudication", findings_path]
    for note in notes or []:
        cmd += ["--note", note]
    if sources.get("derived_csv"):
        cmd += ["--note", "用例结果表由本轮用例与 ledger-summary 确定性派生（来源已登记在 manifest.report_inputs）"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        _safe_unlink(tmp_out)
        return {"state": "failed", "reason": f"渲染器启动失败：{exc}",
                "report_inputs": report_inputs}
    if proc.returncode != 0:
        _safe_unlink(tmp_out)
        return {"state": "failed", "reason": (proc.stderr or proc.stdout).strip()[-400:],
                "report_inputs": report_inputs}
    # 回读核验 + 数字一致性对账：冲突/核验失败只清理临时稿，不替换旧报告、不冒充成功。
    rows = []
    try:
        for spec in specs:
            parts = str(spec).split("::")
            if len(parts) >= 2:
                with open(parts[1], encoding="utf-8-sig", newline="") as fh:
                    rows.extend(list(csv.DictReader(fh)))
    except OSError:
        rows = []
    html_problems = _check_rendered_html(tmp_out, rows, findings)
    consistency = _report_consistency(root, tmp_out, findings_path=findings_path)
    if consistency and not consistency.get("ok"):
        conflicts.append("报告数字与上游事实源不一致：" + "；".join(
            f"{m.get('key')} 期望 {m.get('expected')} 实际 {m.get('actual')}"
            for m in (consistency.get("mismatches") or [])[:3]))
    report_inputs["html_check"] = {"ok": not html_problems, "problems": html_problems,
                                   "rows": len(rows), "findings": len(findings)}
    report_inputs["consistency"] = {"ok": None if consistency is None else consistency.get("ok"),
                                    "checked": 0 if consistency is None else consistency.get("checked"),
                                    "mismatches": [] if consistency is None else consistency.get("mismatches")}
    if conflicts:
        _safe_unlink(tmp_out)
        return {"state": "rejected", "reason": "；".join(conflicts)[:800],
                "report_inputs": report_inputs}
    if html_problems:
        _safe_unlink(tmp_out)
        return {"state": "failed", "reason": "生成后核验未通过：" + "；".join(html_problems[:4]),
                "report_inputs": report_inputs}
    previous_archive = None
    if out.exists():
        try:
            previous_archive = _archive_previous_report(out, final_dir)
        except Exception as exc:  # noqa: BLE001 - 归档失败必须保留原件，绝不丢旧换新
            _safe_unlink(tmp_out)
            return {"state": "failed",
                    "reason": f"旧报告归档失败，未替换当前报告（旧报告原件保持原位）：{exc}",
                    "report_inputs": report_inputs}
    try:
        os.replace(tmp_out, out)
    except OSError as exc:
        _safe_unlink(tmp_out)
        return {"state": "failed",
                "reason": f"新报告原子替换失败（旧报告原件保持原位）：{exc}",
                "report_inputs": report_inputs}
    report_inputs["formally_signed"] = not degraded_reasons
    report_inputs["inputs_sha256"] = {
        "summary": _sha256_file(summary_path) if summary_path else None,
        "findings": _sha256_file(findings_path) if findings_path else None,
        "cases": _sha256_file(cases_path) if cases_path else None,
        "ledger_csv": _sha256_file(sources.get("ledger_csv")) if isinstance(sources.get("ledger_csv"), str) else None,
        "gate": _sha256_file(sources.get("gate")) if isinstance(sources.get("gate"), str) else None,
    }
    if previous_archive:
        report_inputs["previous_report_archive"] = previous_archive
    result = {"state": "degraded" if degraded_reasons else "ok", "path": str(out),
              "bytes": out.stat().st_size, "sha256": _sha256_file(out),
              "reason": "；".join(degraded_reasons) if degraded_reasons else None,
              "report_inputs": report_inputs}
    if previous_archive:
        result["previous_report"] = previous_archive
    return result


def _report_consistency(root, html_path, findings_path=None):
    try:
        import report_consistency as rc
    except ImportError:
        return None
    try:
        return rc.check(str(root), report_html=str(html_path), findings_path=findings_path)
    except (OSError, ValueError):
        return None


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
                           renderer=renderer, dataset=dataset,
                           entries=entries, binding=bound["binding"])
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
    delivery_gaps = []
    for item in entries:
        status = item.get("status")
        if status in {"invalid", "conflict"} or (item.get("required") and status != "ok"):
            category = item.get("problem") or ("not_produced" if item.get("required") else "not_applicable")
            delivery_gaps.append({"code": f"role_{status}", "category": category,
                                  "role": item.get("role"),
                                  "path": item.get("path"),
                                  "candidates": item.get("candidates"),
                                  "message": item.get("reason") or (
                                      f"角色 {item.get('role')} 缺失" if item.get("required")
                                      else f"可选角色 {item.get('role')} 本轮未生产（不适用）"),
                                  "next_action": item.get("next_action") or GAP_ACTIONS.get(category)})
    for gap in bound["binding"].get("gaps") or []:
        code = str(gap.get("code") or "")
        category = "evidence_invalid" if "unreadable" in code else "reference_conflict"
        delivery_gaps.append({"code": code, "category": category, "role": gap.get("role"),
                              "path": gap.get("path"), "message": gap.get("message"),
                              "next_action": GAP_ACTIONS[category]})
    for gap in _s10_gaps(s10):
        category = "evidence_invalid" if gap.get("code") == "s10_ledger_invalid" else "reference_conflict"
        delivery_gaps.append({"code": gap.get("code"), "category": category,
                              "role": gap.get("role"), "path": gap.get("path"),
                              "message": gap.get("message"), "next_action": GAP_ACTIONS[category]})
    if html.get("state") == "rejected":
        delivery_gaps.append({"code": "report_rejected", "category": "reference_conflict",
                              "role": "html_report", "message": html.get("reason"),
                              "next_action": "消解报告输入冲突/数字不一致后重新收尾签发"})
    selected_findings_path = ((html.get("report_inputs") or {}).get("sources") or {}).get("findings")
    adjudication_summary = None
    if html.get("state") in {"ok", "degraded"} and selected_findings_path:
        try:
            selected_records = _load_finding_records(selected_findings_path)
            adjudication_summary = sem.summarize_findings(selected_records)
            adjudication_summary["findings_path"] = selected_findings_path
            adjudication_summary["findings_sha256"] = _sha256_file(selected_findings_path)
        except (OSError, ValueError):
            adjudication_summary = None
    field_signals_summary = None
    collection_item = next((e for e in entries if e.get("role") == "collection"
                            and e.get("status") == "ok" and e.get("path")), None)
    if collection_item:
        try:
            field_signals_summary = _FIELD_SIGNALS.summary(_FIELD_SIGNALS.extract_field_signals(
                _load_finding_records(collection_item["path"])))
        except (OSError, ValueError) as exc:
            field_signals_summary = {"schema": _FIELD_SIGNALS.SCHEMA, "error": str(exc)}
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
        "delivery_gaps": delivery_gaps,
        "html_report": html,
        "adjudication_summary": adjudication_summary,
        "field_signals": field_signals_summary,
        "csv_index": str(csv_path),
    }
    standalone = render_standalone_html(root, final, manifest, title=title, notes=notes)
    manifest["standalone_html"] = standalone
    if (standalone.get("state") == "ok" and selected_findings_path
            and Path(selected_findings_path).is_file()):
        try:
            import report_consistency as rc
            sc = rc.check(str(root), findings_path=selected_findings_path,
                          standalone_html=standalone["path"], only="standalone")
            manifest["standalone_html"]["consistency"] = {
                "ok": sc.get("ok"), "checked": sc.get("checked"),
                "mismatches": sc.get("mismatches") or []}
            if not sc.get("ok"):
                manifest["delivery_gaps"].append({
                    "code": "standalone_count_mismatch", "category": "reference_conflict",
                    "role": "standalone_html",
                    "message": "交付门面计数与裁决条目不一致：" + "；".join(
                        f"{m.get('key')} 期望 {m.get('expected')} 实际 {m.get('actual')}"
                        for m in (sc.get("mismatches") or [])[:3]),
                    "next_action": "修复门面计数口径后重新收尾"})
        except (OSError, ValueError):
            pass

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
        status = item.get("status")
        if status == "ok":
            if not path or not Path(path).is_file():
                gaps.append({"code": "path_gone", "role": role,
                             "message": f"角色 {role} 标记已交付但文件不存在：{path}"})
            elif not _within_root(path, root):
                gaps.append({"code": "path_outside_workspace", "role": role,
                             "message": f"角色 {role} 路径越出任务工作区边界：{path}"})
            elif Path(path).stat().st_size <= 0:
                gaps.append({"code": "artifact_empty", "role": role,
                             "message": f"角色 {role} 已交付文件为空：{path}"})
        elif status == "conflict":
            gaps.append({"code": "role_reference_conflict", "role": role,
                         "message": f"角色 {role} 存在多个候选，不能静默择一：{item.get('candidates')}"})
        elif status == "invalid":
            gaps.append({"code": "role_evidence_invalid", "role": role,
                         "message": f"角色 {role} 产物无效：{item.get('reason') or item.get('problem')}"})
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
    elif html.get("state") == "ok":
        if html.get("sha256") and _sha256_file(html_path) != html.get("sha256"):
            gaps.append({"code": "html_modified", "role": "html_report",
                         "message": "HTML 报告在打包后被改写或替换"})
        inputs = (html.get("report_inputs") or {}).get("inputs_sha256") or {}
        source_map = {
            "summary": (payload.get("roles") or []),
            "findings": [], "cases": [], "ledger_csv": [], "gate": [],
        }
        current = {}
        for role in ("ledger_summary", "findings", "cases"):
            entry = next((e for e in source_map["summary"]
                          if e.get("role") == role and e.get("status") == "ok"), None)
            current[role] = _sha256_file(entry["path"]) if entry and entry.get("path") else None
        sources = (html.get("report_inputs") or {}).get("sources") or {}
        for key in ("ledger_csv", "gate"):
            value = sources.get(key)
            current[key] = _sha256_file(value) if isinstance(value, str) else None
        for key, role in (("findings", "findings"), ("cases", "cases")):
            if inputs.get(role) and current.get(key) and inputs.get(role) != current.get(key):
                gaps.append({"code": "source_changed_after_report", "role": role,
                             "message": f"{role} 在报告生成后已变化，旧报告不能冒充当前结论"})
        if inputs.get("summary") and current.get("ledger_summary") and inputs["summary"] != current["ledger_summary"]:
            gaps.append({"code": "source_changed_after_report", "role": "ledger_summary",
                         "message": "ledger-summary 在报告生成后已变化，旧报告不能冒充当前结论"})
        if inputs.get("ledger_csv") and current.get("ledger_csv") and inputs["ledger_csv"] != current["ledger_csv"]:
            gaps.append({"code": "source_changed_after_report", "role": "ledger_csv",
                         "message": "报告引用的台账 CSV 在生成后已变化"})
    elif html.get("state") == "degraded":
        if not html_path or not Path(html_path).is_file():
            gaps.append({"code": "html_gone", "role": "html_report",
                         "message": f"阶段性报告标记已生成但文件不存在：{html_path}"})
        elif html.get("sha256") and _sha256_file(html_path) != html.get("sha256"):
            gaps.append({"code": "html_modified", "role": "html_report",
                         "message": "阶段性报告在打包后被改写或替换"})
        notices.append({"code": "html_degraded_stage", "role": "html_report",
                        "message": f"仅生成明确标注的阶段性报告（非完整）：{html.get('reason')}"})
    elif html.get("state") == "rejected":
        gaps.append({"code": "report_rejected", "role": "html_report",
                     "message": f"报告正式签发被拒绝：{html.get('reason')}"})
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
        elif not _within_root(standalone_path, root) or Path(standalone_path).stat().st_size <= 0:
            gaps.append({"code": "standalone_invalid", "role": "standalone_html",
                         "message": "自包含交付门面越界或为空"})
    else:
        gaps.append({"code": "standalone_missing", "role": "standalone_html",
                     "message": "缺自包含交付门面（这是唯一永不降级的交付入口）"})
    # 统一裁决分账：manifest 记录的分账计数必须与所选裁决文件可重算一致，
    # 且交付门面首屏计数与之对齐（旧 manifest 无该字段则跳过，保持旧交付可校验）。
    adj = payload.get("adjudication_summary")
    if isinstance(adj, dict) and adj.get("findings_path") and standalone.get("state") == "ok" \
            and standalone_path and Path(standalone_path).is_file():
        fpath = Path(adj["findings_path"])
        if not fpath.is_file():
            gaps.append({"code": "adjudication_source_gone", "role": "findings",
                         "message": f"manifest 记录的裁决输入不存在：{fpath}"})
        else:
            try:
                recomputed = sem.summarize_findings(_load_finding_records(fpath))["counts"]
            except (OSError, ValueError) as exc:
                gaps.append({"code": "adjudication_source_invalid", "role": "findings",
                             "message": f"裁决输入不可读：{type(exc).__name__}"})
                recomputed = None
            recorded = adj.get("counts") if isinstance(adj.get("counts"), dict) else {}
            if recomputed is not None and recomputed != recorded:
                gaps.append({"code": "adjudication_summary_drift", "role": "findings",
                             "message": "manifest 裁决分账计数与裁决文件重算不一致"})
            if recomputed is not None:
                text = Path(standalone_path).read_text(encoding="utf-8-sig", errors="replace")
                expected_bits = (
                    f"确认产品缺陷 {recomputed.get('confirmed_defects', 0)} 条",
                    f"体验建议 {recomputed.get('experience_suggestions', 0)} 条（不计缺陷）",
                    f"风险待补证 {recomputed.get('risks', 0)} 条（不计缺陷）",
                )
                if not all(bit in text for bit in expected_bits):
                    gaps.append({"code": "standalone_count_mismatch", "role": "standalone_html",
                                 "message": "交付门面首屏计数与裁决分账不一致"})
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
