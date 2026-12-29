"""把浏览器观察结果转成可校验的探索清单草稿；不执行浏览器操作、不判定缺陷。

观察器输出只说明“看到什么候选”，本工具把候选映射成 NOT_RUN 的待复核条目，供
专家逐项人工复合并回填观察与证据。所有条目都保持未执行状态，不自动重放操作。

除逐个 finding 外，观察结果里已实测到性能数据时还会生成一条 performance 属性的
汇总复核条目，避免“采到了却没进台账”导致门禁误判性能视角缺失。没有任何实测族
（未请求或不可用）时不生成条目，宁可让门禁继续报缺失，也不伪造覆盖。

页面自述为受控夹具（观察结果 page.fixture.declared 为真）时，所有条目的 action
前置统一标记，提示其中的异常可能是预埋项、不得直接作为产品缺陷上报或计入缺陷率。
标记不改变状态与风险等级，也不把条目从清单里剔除，避免用声明代替判断。

用法：
    python observation_bridge.py <观察JSON> --target-url URL --application-version V
        --environment E --requirement REQ [--requirement REQ2] --output <新草稿.json>
        [--role R] [--performance-evidence <trace或审计文件> ...]

约束：
- 观察状态为 blocked 或页面与目标不同源时拒绝生成，避免把错页面候选写进清单。
- page.fixture 结构非法时报错，不猜默认值。
- 未知 finding code、未知性能状态或结构直接报错，不静默丢弃。
- 性能条目只表达“已采到哪些族、还缺哪些”，指标是否达标仍需人工判定。
- 生成后先用 exploration_state.summarize 自检字段与同源约束，通过后才独占写文件。
- 输出为 UTF-8 JSON，父目录需存在，拒绝覆盖；退出码 0 成功、2 数据或工具错误。
"""
import argparse
import hashlib
import importlib.util
from pathlib import Path
import json
import sys
from urllib.parse import urlsplit

FINDING_RULES = {
    "missing-body": {"attributes": ["functional"], "risk": "high",
                     "action": "确认页面主体是否确实缺失，排除加载失败、错误页或路由未渲染"},
    "blank-content": {"attributes": ["functional"], "risk": "high",
                      "action": "确认页面是否只剩框架、正文为空，排除加载中或权限拦截"},
    "horizontal-overflow": {"attributes": ["visual"], "risk": "high",
                            "action": "复现横向滚动，确认越界内容是否导致信息不可见或操作困难"},
    "text-clipping": {"attributes": ["visual"], "risk": "medium",
                      "action": "确认截断文本是否影响信息获取，是否可展开或通过其他方式查看"},
    "broken-image": {"attributes": ["visual"], "risk": "medium",
                     "action": "确认图片资源是否真实失效，排除懒加载未触发或占位图"},
    "unnamed-control": {"attributes": ["accessibility", "usability"], "risk": "high",
                        "action": "复核控件可辨名称，确认读屏与搜索能否识别其用途"},
    "occluded-control": {"attributes": ["visual", "usability"], "risk": "high",
                         "action": "复核控件是否被浮层遮挡导致不可点击，确认遮挡元素与出现条件"},
    "image-aspect-distortion": {"attributes": ["visual"], "risk": "medium",
                                "action": "确认图片拉伸是否失真，核对是否属占位图或预期裁切"},
    "placeholder-link": {"attributes": ["functional"], "risk": "medium",
                         "action": "确认链接是否未实现或占位，核对点击后的实际去向"},
    "missing-viewport-meta": {"attributes": ["visual", "compatibility"], "risk": "medium",
                              "action": "在移动设备或设备模拟下确认是否整体缩放、字号过小或点击区域不足"},
}
DEFAULT_ROLE = "待确认角色"
STATE_TEXT = "页面观察时状态（待确认）"
FIXTURE_MARKER = "【受控夹具预埋项：页面自述为非生产样例或演练站，本项不得作为产品缺陷上报或计入缺陷率，需先确认页面用途】"
PERFORMANCE_FAMILIES = ("navigation", "resources", "loading", "contentful", "interaction", "layout")
PERFORMANCE_STATUSES = {"available", "partial", "unavailable", "not-requested"}
PERFORMANCE_TRACKABLE = {"available", "partial"}


def _module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _origin(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label}: 必须是绝对URL字符串")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"{label}: 必须是http/https绝对URL")
    if parts.username or parts.password:
        raise ValueError(f"{label}: 不能包含凭据")
    return parts.scheme, parts.hostname.lower(), parts.port or (443 if parts.scheme == "https" else 80)


def _fixture_declared(page):
    """页面是否自述为受控夹具；缺失视为未声明，结构错误直接报错。"""
    fixture = page.get("fixture") if isinstance(page, dict) else None
    if fixture is None:
        return False
    if not isinstance(fixture, dict) or not isinstance(fixture.get("declared"), bool):
        raise ValueError("观察结果: page.fixture必须包含布尔declared")
    return fixture["declared"]


def _performance_item(payload, requirement_ids, page, viewport, role, evidence_paths, fixture_declared=False):
    performance = payload.get("performance")
    if performance is None:
        return None
    if not isinstance(performance, dict):
        raise ValueError("观察结果: performance必须是对象")
    status = performance.get("status")
    if status not in PERFORMANCE_STATUSES:
        raise ValueError(f"观察结果: performance.status {status!r} 未知，需先补充处理再生成清单")
    if status not in PERFORMANCE_TRACKABLE:
        return None
    coverage = performance.get("coverage")
    if not isinstance(coverage, dict):
        raise ValueError("观察结果: performance.coverage缺失，无法判断已采到哪些性能族")
    available = [family for family in PERFORMANCE_FAMILIES if coverage.get(family) == "available"]
    if not available:
        return None
    missing = [family for family in PERFORMANCE_FAMILIES if coverage.get(family) != "available"]
    uncollected = performance.get("notCollected")
    if not isinstance(uncollected, list) or not uncollected or not all(isinstance(entry, str) and entry.strip() for entry in uncollected):
        uncollected = missing
    if missing:
        action = ("补采未覆盖的性能族（" + "、".join(uncollected) + "），再核对已采指标是否满足验收阈值；"
                  "已采族：" + "、".join(available))
        risk = "medium"
    else:
        action = "核对已采性能指标是否满足验收阈值，并记录与真实用户分布之间的差距"
        risk = "low"
    paths = []
    for path in evidence_paths:
        resolved = Path(path).resolve()
        if resolved not in paths:
            paths.append(str(resolved))
    return {
        "id": "OBS-performance",
        "requirement_ids": list(requirement_ids),
        "page_url": page["url"],
        "role": role,
        "viewport": f"{int(viewport['width'])}x{int(viewport['height'])}",
        "state": STATE_TEXT,
        "action": (FIXTURE_MARKER + action) if fixture_declared else action,
        "risk": risk,
        "status": "NOT_RUN",
        "observation": "",
        "evidence_paths": paths,
        "blocked_reason": "",
        "side_effect_pending": False,
        "attributes": ["performance"],
    }


def _integer(value):
    return value if type(value) is int and value >= 0 else None


def inventory_completeness(coverage=None, surface=None):
    """归一化 DOM 盘点边界；totalNodes 不是控件总数，调用方不得据此推算控件覆盖率。"""
    surface = surface if isinstance(surface, dict) else {}
    candidates = [coverage, surface.get("coverage"), surface.get("scan"), surface]
    total = scanned = None
    truncated = None
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if total is None:
            total = _integer(candidate.get("totalNodes", candidate.get("totalElements")))
        if scanned is None:
            scanned = _integer(candidate.get("scannedNodes", candidate.get("scannedElements")))
        if truncated is None and isinstance(candidate.get("truncated"), bool):
            truncated = candidate["truncated"]
    if truncated is None and surface.get("status") == "incomplete":
        truncated = True
    if truncated is True or (total is not None and scanned is not None and scanned < total):
        state = "truncated"
    elif total is None or scanned is None:
        state = "unknown"
    elif truncated is False and scanned == total:
        state = "complete"
    else:
        state = "unknown"
    controls = surface.get("controls")
    return {
        "state": state,
        "basis": "dom_nodes",
        "total_nodes": total,
        "scanned_nodes": scanned,
        "truncated": truncated,
        "requires_expansion": state in ("truncated", "unknown"),
        "omitted_reason": ("节点扫描被 maxElements 截断，未扫描部分未观察" if state == "truncated"
                           else "缺少可核对的总量/已扫描量，完整性未知" if state == "unknown" else None),
        "listed_controls": len(controls) if isinstance(controls, list) else 0,
        "controls_total": None,
        "control_list_limit": 1000,
    }


def _inventory_item(metadata, requirement_ids, page, viewport, role, source_path, fixture_declared):
    metadata = {**metadata, "raw_evidence_ref": str(source_path.resolve())}
    detail = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
    if metadata["state"] == "truncated":
        action = ("补全被截断的攻击面/控件盘点后再核对覆盖；当前已列出的控件不能代表完整页面。"
                  "这是采集完整性缺口，不是产品缺陷。采集元数据：" + detail)
    else:
        action = ("补报可核对的 DOM 节点总量、已扫描量与截断状态；没有总量时不得把已列控件"
                  "视为完整盘点。采集元数据：" + detail)
    if fixture_declared:
        action = FIXTURE_MARKER + action
    return {
        "id": "OBS-inventory-completeness",
        "requirement_ids": list(requirement_ids),
        "page_url": page["url"],
        "role": role,
        "viewport": f"{int(viewport['width'])}x{int(viewport['height'])}",
        "state": STATE_TEXT,
        "action": action,
        "risk": "medium",
        "status": "NOT_RUN",
        # NOT_RUN 的 observation 通常为空；本项是采集完整性占位，保留结构化元数据，
        # 不表示已执行或已判定，也不会进入 PASS/FAIL 覆盖。
        "observation": json.dumps({"collection_state": metadata["state"],
                                   "inventory_completeness": metadata},
                                  ensure_ascii=False, sort_keys=True),
        "evidence_paths": [str(source_path.resolve())],
        "blocked_reason": "",
        "side_effect_pending": False,
        "attributes": ["functional"],
    }


def attach_inventory_gate(report, metadata):
    if not metadata:
        return report
    state = metadata["state"]
    code = {"truncated": "truncated_inventory",
            "unknown": "unknown_inventory_total"}.get(state)
    gaps = [] if code is None else [{"code": code, **metadata}]
    gate = report["gate"]
    gate["inventory_completeness"] = metadata
    gate["inventory_coverage_complete"] = state == "complete"
    gate["inventory_coverage_scope"] = "listed_controls_only"
    gate["inventory_gaps"] = gaps
    if state == "truncated":
        gate.setdefault("disclosure", []).append(
            "攻击面采集被截断：前 maxElements 个节点及已列出控件仅代表本窗口，"
            "不得据此宣称完整盘点或完整控件覆盖率；需补采并复核未扫描部分。")
    elif state == "unknown":
        gate.setdefault("disclosure", []).append(
            "攻击面缺少可核对的节点总量/已扫描量：完整性为 unknown，不是 complete；"
            "已列控件的覆盖比率只对清单内控件成立。")
    return report


def _content_digest(value):
    blob = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def build_items(payload, target_url, requirement_ids, role, source_path, performance_evidence=(),
                inventory=None):
    if not isinstance(payload, dict):
        raise ValueError("观察结果: 必须是JSON对象")
    if payload.get("schemaVersion") != "1.0":
        raise ValueError("观察结果: schemaVersion必须为1.0")
    status = payload.get("status")
    if status not in {"observed", "incomplete"}:
        raise ValueError(f"观察结果: 状态{status!r}不能用于生成清单，阻塞或未采集需先恢复采集")
    page = payload.get("page")
    if not isinstance(page, dict) or not isinstance(page.get("url"), str):
        raise ValueError("观察结果: page.url缺失")
    if _origin(page["url"], "page.url") != _origin(target_url, "target_url"):
        raise ValueError("观察结果: page.url与target_url不同源，拒绝把其他页面候选写入清单")
    viewport = page.get("viewport")
    if not isinstance(viewport, dict) or not all(isinstance(viewport.get(k), (int, float)) and viewport[k] > 0
                                                 for k in ("width", "height")):
        raise ValueError("观察结果: page.viewport缺少有效宽高")
    findings = payload.get("findings")
    if not isinstance(findings, list):
        raise ValueError("观察结果: findings必须是数组")
    fixture_declared = _fixture_declared(page)
    attack_surface = payload.get("attackSurface")
    state_fingerprint = ""
    if attack_surface is not None:
        if not isinstance(attack_surface, dict):
            raise ValueError("观察结果: attackSurface 必须为对象")
        fingerprinter = _module("state_fingerprint", "state_fingerprint.py")
        state_fingerprint = fingerprinter.fingerprint(attack_surface, page["url"])
    items, used = [], {}
    for finding in findings:
        if not isinstance(finding, dict) or not isinstance(finding.get("code"), str):
            raise ValueError("观察结果: findings条目必须含字符串code")
        code = finding["code"]
        if code not in FINDING_RULES:
            raise ValueError(f"观察结果: 未映射的finding code {code!r}，需先补充映射再生成清单")
        rule = FINDING_RULES[code]
        used[code] = used.get(code, 0) + 1
        ident = f"OBS-{code}" if used[code] == 1 else f"OBS-{code}-{used[code]}"
        item = {
            "id": ident,
            "requirement_ids": list(requirement_ids),
            "page_url": page["url"],
            "role": role,
            "viewport": f"{int(viewport['width'])}x{int(viewport['height'])}",
            "state": STATE_TEXT,
            "action": (FIXTURE_MARKER + rule["action"]) if fixture_declared else rule["action"],
            "risk": rule["risk"],
            "status": "NOT_RUN",
            "observation": "",
            "evidence_paths": [str(source_path.resolve())],
            "blocked_reason": "",
            "side_effect_pending": False,
            "attributes": list(rule["attributes"]),
        }
        if state_fingerprint:
            item["fingerprint"] = state_fingerprint
        item["content_digest"] = _content_digest({
            "item": {key: value for key, value in item.items()
                     if key not in ("content_digest", "evidence_paths")},
            "finding": finding,
        })
        items.append(item)
    performance_item = _performance_item(payload, requirement_ids, page, viewport, role,
                                        [source_path, *performance_evidence], fixture_declared)
    if performance_item is not None:
        if state_fingerprint:
            performance_item["fingerprint"] = state_fingerprint
        items.append(performance_item)
    if inventory is None and (attack_surface is not None
                              or isinstance(payload.get("coverage"), dict)):
        candidate = inventory_completeness(payload.get("coverage"), attack_surface)
        if attack_surface is not None or candidate["state"] != "complete":
            inventory = candidate
    if inventory and inventory.get("state") in {"truncated", "unknown"}:
        items.append(_inventory_item(inventory, requirement_ids, page, viewport, role,
                                      source_path, fixture_declared))
    # 观察源头截断（文本/列表/选项/上限裁剪等）不能静默丢弃：必须带入清单与复核动作，
    # 避免两版观察共同漏掉截断后的异常却被判为“不存在异常”。
    limits = payload.get("observation_limits")
    if isinstance(limits, dict) and limits.get("requires_expansion") is True:
        summary = {key: limits.get(key) for key in
                   ("truncated", "requires_expansion", "coverage", "observed_scope",
                    "unobserved_scope", "reason", "items", "source_ref") if key in limits}
        action = ("观察范围被截断或未完整：按 observed_scope/unobserved_scope 展开补采后再判断；"
                  "未观察区域不得当作不存在异常")
        if fixture_declared:
            action = FIXTURE_MARKER + action
        items.append({
            "id": "OBS-observation-limits",
            "requirement_ids": list(requirement_ids),
            "page_url": page["url"],
            "role": role,
            "viewport": f"{int(viewport['width'])}x{int(viewport['height'])}",
            "state": STATE_TEXT,
            "action": action,
            "risk": "medium",
            "status": "NOT_RUN",
            "observation": json.dumps({"observation_limits": summary}, ensure_ascii=False, sort_keys=True),
            "evidence_paths": [str(source_path.resolve())],
            "blocked_reason": "",
            "side_effect_pending": False,
            "attributes": ["functional"],
        })
    for item in items:
        if "content_digest" not in item:
            item["content_digest"] = _content_digest(
                {key: value for key, value in item.items()
                 if key not in ("content_digest", "evidence_paths")})
    return items


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="把只读观察结果转成待复核探索清单；不执行操作")
    parser.add_argument("observation")
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--application-version", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--requirement", action="append", required=True)
    parser.add_argument("--role", default=DEFAULT_ROLE)
    parser.add_argument("--performance-evidence", action="append", default=[],
                        help="宿主性能追踪或审计产物路径，可多次；归入性能条目的证据链")
    parser.add_argument("--attack-surface", dest="attack_surface",
                        help="可选：独立 attack-surface JSON；优先于 observation.attackSurface")
    parser.add_argument("--output", required=True)
    parser.add_argument("--history-report", action="append", default=[],
                        help="额外历史探索摘要/gate JSON，可重复；只用于指纹新颖度排序")
    parser.add_argument("--no-auto-history", action="store_true",
                        help="不自动读取输出目录下既有探索摘要；只使用显式 --history-report")
    parser.add_argument("--feature-flags", dest="feature_flags",
                        help="feature_flags JSON 字符串或文件（delta_observation）")
    args = parser.parse_args(argv)
    try:
        flags = None
        if args.feature_flags:
            fp = Path(args.feature_flags)
            flags = json.loads(fp.read_text(encoding="utf-8-sig") if fp.is_file() else args.feature_flags)
        store = _module("exploration_state", "exploration_state.py")
        source = Path(args.observation)
        payload = json.loads(source.read_text(encoding="utf-8-sig"))
        performance_evidence = []
        for value in args.performance_evidence:
            path = Path(value).resolve()
            if not path.is_file():
                raise ValueError(f"性能证据文件不存在: {value}")
            if path not in performance_evidence:
                performance_evidence.append(path)
        fingerprint_source = None
        if args.attack_surface:
            attack_path = Path(args.attack_surface)
            if not attack_path.is_file():
                raise ValueError(f"攻击面文件不存在: {args.attack_surface}")
            attack_surface = json.loads(attack_path.read_text(encoding="utf-8-sig"))
            fingerprint_source = "external"
        else:
            attack_surface = payload.get("attackSurface")
            if attack_surface is not None:
                fingerprint_source = "embedded"
        if attack_surface is not None and not isinstance(attack_surface, dict):
            raise ValueError("attackSurface 必须为对象")
        if isinstance(attack_surface, dict) and attack_surface.get("status") == "not-collected":
            attack_surface = None
            fingerprint_source = None
        # 统一使用清洗后的副本：外部文件注入；not-collected 必须移除原字段，
        # 不能让 build_items 把“未采集”误当真实空攻击面。
        payload = {**payload, "attackSurface": attack_surface}
        inventory = None
        if attack_surface is not None or isinstance(payload.get("coverage"), dict):
            candidate = inventory_completeness(payload.get("coverage"), attack_surface)
            inventory = {**candidate, "raw_evidence_ref": str(source.resolve())}
        items = build_items(payload, args.target_url, args.requirement, args.role, source,
                            performance_evidence, inventory=inventory)
        fingerprint_status = ("collected_" + fingerprint_source
                              if fingerprint_source and any(item.get("fingerprint") for item in items)
                              else "not_collected")
        context = {"target_url": args.target_url, "application_version": args.application_version,
                   "environment": args.environment}
        draft = {"schema_version": "1.0", "context": context, "items": items,
                 "inventory_state": (inventory or {}).get("state"),
                 "fingerprint_status": fingerprint_status}
        output = Path(args.output)
        if not output.parent.is_dir():
            raise ValueError("输出父目录不存在")
        history, history_files, history_skipped = [], [], []
        candidates = [Path(path) for path in args.history_report]
        if not args.no_auto_history:
            candidates.extend(sorted(output.parent.glob("*.json")))
        for path in dict.fromkeys(path.resolve() for path in candidates):
            if path == output.resolve() or not path.is_file():
                continue
            try:
                candidate = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                history_skipped.append({"path": str(path), "reason": str(exc)})
                continue
            # 只接受探索摘要/gate，不把 observation、findings 等任意 JSON 当历史。
            if not isinstance(candidate, dict) or not (
                    isinstance(candidate.get("gate"), dict)
                    or isinstance(candidate.get("items"), list)
                    or isinstance(candidate.get("frontier"), dict)):
                history_skipped.append({"path": str(path), "reason": "not_exploration_report"})
                continue
            history.append(candidate)
            history_files.append(str(path))
        seen = store.history_fingerprints(history)
        report = store.summarize(draft, seen_fingerprints=seen)
        attach_inventory_gate(report, inventory)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(draft, stream, ensure_ascii=False, indent=1)
            stream.write("\n")
        # 观察与模型输入分离：完整清单已写入输出文件；stdout 按 delta_observation 决定只回传
        # 增量变化（默认）还是完整观察项（关闭时回退），原始观察与证据始终保留。
        policy = _module("efficiency_policy", "efficiency_policy.py")
        payload_limits = payload.get("observation_limits")
        summary = {"generated": len(items), "item_ids": [item["id"] for item in items],
                   "observation_status": payload["status"],
                   "observation_limits": ({"truncated": bool(payload_limits.get("truncated")),
                                           "requires_expansion": bool(payload_limits.get("requires_expansion")),
                                           "reason": payload_limits.get("reason"),
                                           "unobserved_scope": payload_limits.get("unobserved_scope")}
                                          if isinstance(payload_limits, dict) else None),
                   "fixture_declared": _fixture_declared(payload.get("page")),
                   "fingerprint_status": fingerprint_status,
                   "history_files": history_files,
                   "history_skipped": history_skipped,
                   "gate": report["gate"]}
        if policy.is_enabled(flags, "delta_observation"):
            current_ids = [item["id"] for item in items]
            current_contexts = {(str(item.get("page_url") or ""), str(item.get("role") or ""),
                                 str(item.get("viewport") or "")) for item in items}
            previous_by_id, matched_histories = {}, []
            for hist in history:
                hist_context = hist.get("context") if isinstance(hist, dict) else None
                if isinstance(hist_context, dict) and any(
                        hist_context.get(key) not in (None, context[key]) for key in context):
                    continue
                matched_histories.append(hist)
                for row in (hist.get("items") or []):
                    if not isinstance(row, dict) or not row.get("id"):
                        continue
                    row_context = (str(row.get("page_url") or ""), str(row.get("role") or ""),
                                   str(row.get("viewport") or ""))
                    if current_contexts and row_context not in current_contexts:
                        continue
                    previous_by_id[str(row["id"])] = row
            new_ids, repeated_ids, changed_ids, unchanged_ids = [], [], [], []
            for item in items:
                ident = item["id"]
                previous = previous_by_id.get(ident)
                if previous is None:
                    new_ids.append(ident)
                    continue
                repeated_ids.append(ident)
                previous_digest = previous.get("content_digest") or _content_digest(
                    {key: value for key, value in previous.items()
                     if key not in ("content_digest", "evidence_paths")})
                if previous_digest == item.get("content_digest"):
                    unchanged_ids.append(ident)
                else:
                    changed_ids.append(ident)
            absent_ids = [ident for ident in previous_by_id if ident not in set(current_ids)]
            limits_incomplete = bool(isinstance(payload_limits, dict)
                                     and payload_limits.get("requires_expansion") is True)
            current_complete = bool(inventory and inventory.get("state") == "complete") and not limits_incomplete
            previous_complete = bool(matched_histories) and all(
                hist.get("inventory_state") == "complete" for hist in matched_histories)
            # 当前清单无条目时没有页面/角色/视口上下文，不能仅凭“清单完整”推断旧条目消失。
            deletion_confirmed = bool(current_contexts) and current_complete and previous_complete
            summary["delta"] = {
                "new_item_ids": new_ids,
                "repeated_item_ids": repeated_ids,
                "changed_item_ids": changed_ids,
                "unchanged_item_ids": unchanged_ids,
                "missing_item_ids": absent_ids if deletion_confirmed else [],
                "uncompared_missing_ids": [] if deletion_confirmed else absent_ids,
                "absence_is_deletion": bool(absent_ids) and deletion_confirmed,
                "baseline_matched": bool(previous_by_id),
                "inventory_state": (inventory or {}).get("state"),
                "inventory_requires_expansion": bool((inventory or {}).get("requires_expansion")),
                "note": ("只回传增量变化与截断披露；同 ID 内容变化见 changed_item_ids，须按 raw_evidence_ref 回看原证据；"
                         "仅前后清单均完整且有当前条目上下文时 missing_item_ids 才表示消失，否则只列 uncompared_missing_ids 不判删除"),
            }
        else:
            summary["full_items"] = items
            summary["delta_fallback"] = "delta_observation 未启用：回传完整页面观察与完整覆盖统计"
        print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
        return 0
    except (ValueError, OSError, TypeError) as exc:
        print(f"观察桥接输入/工具错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
