#!/usr/bin/env python3
"""按业务线索从现有业务知识资产中选择引用，并推导待验证的关联方向。

只读索引与候选生成：不判定缺陷、不替代本次需求；旧知识只作为“候选场景”，
是否适用由专家按本次已确认需求筛选。没有索引时返回空知识并说明原因。
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
from pathlib import Path

SCHEMA = "business-knowledge/1"
TOOL_VERSION = "1.0"
ROLE_KEYS = {"标题": ("title",), "备注": ("remark", "note", "备注"), "名称": ("title", "name", "标题", "名称"),
             "描述": ("description", "remark", "描述", "备注"), "日期": ("date", "time", "日期")}
ACTIONS = {"创建": ("create", "新建", "创建"), "编辑": ("edit", "修改", "编辑", "保存"),
           "复制": ("copy", "复制", "克隆"), "查询": ("list", "search", "列表", "查询", "搜索"),
           "填写": ("fill", "submit", "填写", "提交"), "统计": ("stat", "report", "统计", "报告"),
           "导出": ("export", "download", "导出", "下载"), "删除": ("delete", "删除")}
DOWNSTREAMS = {"列表": "列表页", "详情": "详情/编辑页", "填写": "填写端", "统计": "统计报告", "导出": "导出文件", "切换": "其他引用入口"}
ROLE_PATTERNS = {"创建者/管理员": ("管理员", "主账户", "编辑"), "协作员": ("协作", "权限", "角色"), "填写者": ("填写", "答卷")}


def load_model(path, prior=None, flags=None):
    """读取业务域模型 Markdown 中的域标题、业务面、关键路径与状态。

    `incremental_context` 开启且 `prior` 的 source 与内容 sha256 均与当前文件一致时，
    复用同一任务内已解析的整份模型（`reused=True`）而不重新解析；原文变化、未提供
    prior 或换会话时重新读取。关闭该优化时每次完整重读并附回退说明。
    """
    from efficiency_policy import is_enabled
    enabled = is_enabled(flags, "incremental_context")
    p = Path(path)
    if not p.is_file():
        return None
    raw = p.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if enabled and isinstance(prior, dict) and prior.get("source") == str(p) \
            and prior.get("sha256") == digest and isinstance(prior.get("domains"), list):
        return {"source": str(p), "sha256": digest, "domains": prior["domains"],
                "reused": True, "reuse_basis": "同一任务内已可靠读取且内容未变化",
                "note": "复用已解析模型；独立反向补漏、证据矛盾、需求变更或新会话须重读原文"}
    text = raw.decode("utf-8-sig")
    domains, current = [], None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("### "):
            current = {"id": s[4:].split()[0], "title": s[4:], "surface": "", "paths": "", "state": ""}
            domains.append(current)
        elif current and s.startswith("- **业务面**："):
            current["surface"] = s.split("：", 1)[1]
        elif current and s.startswith("- **关键路径**："):
            current["paths"] = s.split("：", 1)[1]
        elif current and s.startswith("- **状态机**："):
            current["state"] = s.split("：", 1)[1]
    result = {"source": str(p), "sha256": digest, "domains": domains, "reused": False}
    if not enabled:
        result["fallback"] = "incremental_context 未启用：每次重新全文读取参考资料"
    return result


def select(model, requirement, limit=3):
    """只按明确出现的业务词命中选择域；不把整个模型装进上下文。"""
    req = str(requirement or "")
    hits = []
    for d in (model or {}).get("domains") or []:
        score = 0
        matched = []
        for token in ("问卷", "来源", "协作员", "自定义", "权限", "链接", "参数", "题目", "题型", "统计", "导出", "答卷", "设置", "标题", "备注"):
            if token in req and (token in d["title"] or token in d["surface"]):
                score += 1
                matched.append(token)
        if score:
            hits.append({"domain": d["id"], "title": d["title"], "score": score, "matched": matched,
                         "surface": d["surface"][:220], "key_paths": d["paths"], "state": d["state"][:200]})
    hits.sort(key=lambda r: (-r["score"], r["domain"]))
    return hits[:limit]


def derive_impacts(change, object_type="业务对象", entry="未知入口"):
    """按生命周期推导关联候选；输出的是待验证方向，不是缺陷结论。"""
    change = str(change or "").strip()
    if not change:
        raise ValueError("需要给出变更内容，例如“问卷标题修改”")
    candidates, seen = [], set()

    def add(kind, where, reason, priority="core"):
        key = (kind, where)
        if key in seen:
            return
        seen.add(key)
        candidates.append({"id": f"IMPC-{len(candidates) + 1:02d}", "change": change, "object": object_type,
                           "type": kind, "entry": where, "reason": reason, "priority": priority,
                           "status": "candidate", "note": "待按本次需求确认是否适用及是否有依据"})
    add("edit", "编辑页保存→刷新→重新进入", f"确认「{change}」保存成功且重进后持久化")
    add("edit", "取消/保存失败", "取消或保存失败不应产生实际修改", "boundary")
    add("display", "原入口回显与读回", "保存值与重新读取值一致")
    for down, label in DOWNSTREAMS.items():
        if down in change or down in entry or (object_type == '问卷' and down in ('列表','填写','统计','导出')):
            add("downstream", f"{label}展示该变更", f"下游入口是否同步反映「{change}」", "related")
    for action, words in ACTIONS.items():
        if any(w in change for w in words) or action == "编辑":
            add("lifecycle", f"{action}后读取", f"「{action}」产生的对象应保留同一变更语义", "related")
    add("reference", "复制/克隆入口", "复制后名称、备注等字段的处理（原样/自定义/清空）应有明确预期", "related")
    add("reference", "其他模块引用该字段", "引用该字段的列表、切换器或其他对象是否一致", "related")
    add("data", "历史已有数据兼容", "旧对象是否受影响或需迁移", "boundary")
    add("side_effect", "非目标对象与其他字段", "不应误改其他对象或清空无关字段", "boundary")
    add("permission", "不同角色对同一对象的读写", "各角色看到的与可操作的结果是否一致", "boundary")
    add("copy", "同一字段在多个入口的参考文案对照", "与参考功能文案是否一致；需求未要求一致时只登记待确认", "related")
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "object": object_type, "change": change,
            "entry": entry, "candidates": candidates, "count": len(candidates),
            "limits": "候选来自通用生命周期；未执行、未判定、未证明适用。低价值方向可不测但应写明理由。"}


def combine_matrix(tokens, entry_types, observations=None):
    """生成“测试数据×业务入口”代表性组合矩阵，标注已测、待测及高影响优先级。

    tokens/entry_types 为字符串数组；observations 可选 {"<token>|<entry>": "PASS|FAIL|BLOCKED"}。
    不做全排列打标：每个维度未指定适用性时，按笛卡尔积列出但标注 all，由专家裁剪。
    """
    if not isinstance(tokens, list) or not isinstance(entry_types, list) or not tokens or not entry_types:
        raise ValueError("tokens 与 entry_types 均需为非空数组")
    if any(not isinstance(x, str) or not x.strip() for x in tokens + entry_types):
        raise ValueError("tokens/entry_types 必须是字符串")
    obs = observations if isinstance(observations, dict) else {}
    rows = []
    for t in tokens:
        for e in entry_types:
            state = obs.get(f"{t}|{e}")
            priority = "high" if (t in ("中英文混合", "常用标点符号", "长名称") and e in ("列表", "复制", "统计", "导出")) else "normal"
            rows.append({"token": t, "entry": e, "state": state or "未观察", "priority": priority})
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "rows": rows,
            "counts": {"total": len(rows), "observed": sum(1 for r in rows if r["state"] != "未观察"),
                       "unobserved": sum(1 for r in rows if r["state"] == "未观察")},
            "limits": "组合矩阵仅表示需要验证的数据×入口；未观察项不等于缺陷，也不强制全排列。"}


RELATION_SOURCES = {
    "requirement": "当前需求",
    "page_entries": "实际页面入口",
    "data_changes": "真实业务数据变化",
    "product_knowledge": "已确认的产品知识",
    "historical_defects": "相关历史缺陷模式",
    "observed_states": "当前操作发现的新状态和新对象",
}
_OBJECT_HINTS = ("问卷", "名称", "备注", "题目", "答卷", "协作员", "统计", "导出", "链接", "模板", "回收站")
_ACTION_HINTS = ("复制", "修改", "保存", "删除", "导出", "发布", "填写", "切换", "展示", "清空", "重命名")
_RELATIONS_SCHEMA = "business-relations/1"


def _relation_text(obj, action, entry):
    head = (obj or "业务对象") + " → " + (entry or "相关入口")
    if action:
        head += "（" + action + "）"
    return head


def discover_relations(facts):
    """E1-02 业务关系发现：按六类来源收集关系候选并保留来源，防止遗失或冒充实证。

    输出全部是待确认候选（`verified_dependency=False`）：通用词表方向单列在
    `generic_reminders`，不当作已验证的真实依赖；没有来源的关系不生成。
    """
    facts = facts if isinstance(facts, dict) else {}
    relations, index = [], {}
    provided = []

    def add(source, obj, action="", entry="", condition="", checkable="",
            basis="", confirmed=False, relation=None):
        obj = str(obj or "").strip()
        if not obj:
            return
        action = str(action or "").strip()
        entry = str(entry or "").strip()
        condition = str(condition or "").strip() or "本次需求确认该关系适用时"
        checkable = str(checkable or "").strip() or f"在「{entry or '相关入口'}」核对「{obj}」的实际结果"
        key = (obj, action, entry, checkable)
        row = index.get(key)
        if row is None:
            row = {
                "id": f"REL-{len(relations) + 1:02d}", "object": obj,
                "relation": relation or _relation_text(obj, action, entry),
                "action": action, "entry": entry, "condition": condition,
                "checkable_result": checkable, "sources": [], "source_labels": [],
                "basis": [], "applicability": "to_confirm",
                "verified_dependency": False,
                "note": "待按本次产品能力确认是否适用；不是已验证依赖，也不是缺陷结论",
            }
            relations.append(row)
            index[key] = row
        if source not in row["sources"]:
            row["sources"].append(source)
            row["source_labels"].append(RELATION_SOURCES[source])
        text = str(basis or "").strip()
        if text and text not in row["basis"]:
            row["basis"].append(text)
        if confirmed:
            row["applicability"] = "confirmed"
            row["status"] = "confirmed_product_knowledge"
        else:
            row.setdefault("status", "candidate")

    def each(source, value):
        if value in (None, "", [], {}):
            return []
        provided.append(source)
        if isinstance(value, list):
            return value
        return [value]

    # 1) 当前需求（原文或结构化条目）
    req = facts.get("requirement")
    if isinstance(req, str) and req.strip():
        provided.append("requirement")
        objects = [obj for obj in _OBJECT_HINTS if obj in req]
        actions = [act for act in _ACTION_HINTS if act in req]
        action = actions[0] if actions else "按需求操作"
        if objects:
            for obj in objects:
                add("requirement", obj, action=action,
                    condition="当前需求范围内涉及「" + obj + "」",
                    checkable="需求原文要求的「" + obj + "」可核对结果",
                    basis="当前需求原文提及「" + obj + "」：" + req.strip()[:120])
        else:
            add("requirement", "本次需求对象", action=action,
                condition="当前需求范围内", checkable="需求原文要求的可核对结果",
                basis="当前需求原文：" + req.strip()[:120])
    elif isinstance(req, dict):
        provided.append("requirement")
        add("requirement", req.get("object"), action=req.get("action"), entry=req.get("entry", ""),
            condition=req.get("condition", ""), checkable=req.get("checkable_result", ""),
            basis="当前需求：" + str(req.get("basis") or req.get("text") or "")[:160])
    elif isinstance(req, list):
        row_items = each("requirement", req)
        for item in row_items:
            if isinstance(item, str):
                add("requirement", item, basis="当前需求条目：" + item[:160])
            elif isinstance(item, dict):
                add("requirement", item.get("object"), action=item.get("action"),
                    entry=item.get("entry", ""), condition=item.get("condition", ""),
                    checkable=item.get("checkable_result", ""),
                    basis="当前需求：" + str(item.get("basis") or item.get("text") or "")[:160])

    # 2) 实际页面入口
    for item in each("page_entries", facts.get("page_entries")):
        if isinstance(item, str):
            parts = item.replace("->", "→").split("→", 1)
            obj, entry = (parts + [""])[:2] if len(parts) == 2 else (item, item)
            add("page_entries", obj, entry=entry, action="页面入口可达",
                condition="实际页面入口可访问且当前角色可见",
                checkable="在「" + entry + "」能看到或操作「" + obj + "」的当前状态",
                basis="实际页面入口：" + item)
        elif isinstance(item, dict):
            obj, entry = item.get("object"), item.get("entry") or item.get("url") or ""
            add("page_entries", obj, action=item.get("action", "页面入口可达"), entry=entry,
                condition=item.get("condition") or "实际页面入口可访问且当前角色可见",
                checkable=item.get("checkable_result") or
                ("在「" + str(entry) + "」能看到或操作「" + str(obj) + "」的当前状态"),
                basis="实际页面入口：" + str(entry or obj))

    # 3) 真实业务数据变化
    for item in each("data_changes", facts.get("data_changes")):
        if isinstance(item, str):
            add("data_changes", item, action="数据变化", entry="受影响入口",
                condition="「" + item + "」发生真实数据变化后",
                checkable="各适用入口读取到变化后的值或明确保持不变",
                basis="真实业务数据变化：" + item)
        elif isinstance(item, dict):
            obj = item.get("object")
            action = item.get("action") or item.get("field") or "数据变化"
            entry = item.get("entry") or "受影响入口"
            change = str(item.get("field") or item.get("action") or "")
            add("data_changes", obj, action=action, entry=entry,
                condition=item.get("condition") or "「" + str(obj) + "」的「" + change + "」变化后",
                checkable=item.get("checkable_result") or
                ("各适用入口读取到「" + str(obj) + "」变化后的值或明确保持不变"),
                basis="真实业务数据变化：" + str(obj) + " / " + change
                      + (f"（{item.get('before')} → {item.get('after')}）"
                         if item.get("before") is not None or item.get("after") is not None else ""))

    # 4) 已确认的产品知识（未确认的仍记为待确认）
    for item in each("product_knowledge", facts.get("product_knowledge")):
        if not isinstance(item, dict):
            continue
        obj = item.get("object") or item.get("title") or item.get("name")
        entries = item.get("entries") or ([item.get("entry")] if item.get("entry") else [])
        surface = str(item.get("surface") or item.get("key_paths") or "").strip()
        confirmed = bool(item.get("confirmed") is True and str(item.get("evidence") or "").strip())
        if not entries:
            add("product_knowledge", obj, action="相关业务面", entry="",
                condition="该产品知识已确认适用于本次需求" if confirmed else "该产品知识尚待确认是否适用",
                checkable=item.get("checkable_result") or ("核对「" + str(obj) + "」在本次需求中的实际表现"),
                basis="产品知识：" + str(obj) + ("（" + surface[:120] + "）" if surface else "")
                      + ("；已确认依据：" + str(item.get("evidence")) if confirmed else "；未提供已确认依据"),
                confirmed=confirmed)
        for entry in entries:
            add("product_knowledge", obj, action=item.get("action", "相关业务面"), entry=entry,
                condition="该产品知识已确认适用于本次需求" if confirmed else "该产品知识尚待确认是否适用",
                checkable=item.get("checkable_result") or ("核对「" + str(obj) + "」在「" + str(entry) + "」的实际表现"),
                basis="产品知识：" + str(obj) + " → " + str(entry)
                      + ("；已确认依据：" + str(item.get("evidence")) if confirmed else "；未提供已确认依据"),
                confirmed=confirmed)

    # 5) 相关历史缺陷模式（只作风险提示，不是本次缺陷结论）
    for item in each("historical_defects", facts.get("historical_defects")):
        if isinstance(item, str):
            add("historical_defects", item, action="历史缺陷模式提示", entry="相关入口",
                condition="该历史模式可能适用于本次变更范围时",
                checkable="核对本次是否出现同类失效表现（需本次证据，不沿用历史结论）",
                basis="历史缺陷模式：" + item)
        elif isinstance(item, dict):
            obj = item.get("object") or item.get("pattern") or item.get("defect")
            pattern = item.get("pattern") or item.get("defect") or ""
            add("historical_defects", obj, action=item.get("action", "历史缺陷模式提示"),
                entry=item.get("entry", "相关入口"),
                condition=item.get("condition") or "该历史模式可能适用于本次变更范围时",
                checkable=item.get("checkable_result") or
                "核对本次是否出现同类失效表现（需本次证据，不沿用历史结论）",
                basis="历史缺陷模式：" + str(pattern or obj)
                      + ("；入口：" + str(item.get("entry")) if item.get("entry") else ""))

    # 6) 当前操作发现的新状态和新对象
    for item in each("observed_states", facts.get("observed_states")):
        if isinstance(item, str):
            add("observed_states", item, action="新观察状态", entry="当前操作现场",
                condition="本次操作观察到该状态或对象时",
                checkable="核对新状态「" + item + "」在各适用入口是否一致可见",
                basis="当前操作观察：" + item)
        elif isinstance(item, dict):
            obj = item.get("object")
            state = item.get("state") or item.get("name") or item.get("new_state") or "新状态"
            entry = item.get("entry") or "当前操作现场"
            add("observed_states", obj, action=item.get("action", "新观察状态"), entry=entry,
                condition=item.get("condition") or ("本次操作观察到「" + str(obj) + "」出现「" + str(state) + "」"),
                checkable=item.get("checkable_result") or
                ("核对新状态「" + str(state) + "」在各适用入口是否一致可见"),
                basis="当前操作观察：" + str(obj) + " 出现 " + str(state)
                      + ("（入口：" + str(entry) + "）" if entry else ""))

    generic = []
    if facts.get("change"):
        derived = derive_impacts(facts.get("change"), facts.get("object_type", "业务对象"),
                                 facts.get("entry", "未知入口"))
        for row in derived["candidates"]:
            generic.append({
                "id": "GEN-" + str(row["id"]).split("-")[-1], "object": row["object"],
                "relation": row["entry"], "action": row["type"], "condition": "仅作提醒，需本次确认",
                "checkable_result": row["reason"], "sources": ["general_lifecycle"],
                "basis": ["通用生命周期词表提醒（未验证）"], "applicability": "reminder_only",
                "verified_dependency": False,
            })

    used = {}
    for row in relations:
        for source in row["sources"]:
            used[source] = used.get(source, 0) + 1
    missing = [{"source": source, "label": label, "reason": "未提供该来源信息"}
               for source, label in RELATION_SOURCES.items() if source not in provided]
    return {
        "schema": _RELATIONS_SCHEMA, "tool_version": TOOL_VERSION,
        "relations": relations, "count": len(relations),
        "source_coverage": {source: {"label": label, "provided": source in provided,
                                     "relation_count": used.get(source, 0)}
                            for source, label in RELATION_SOURCES.items()},
        "sources_missing": missing, "generic_reminders": generic,
        "generic_reminder_count": len(generic),
        "limits": ("全部关系为带来源的待确认候选，不是已验证依赖或缺陷结论；"
                   "通用词表方向单列于 generic_reminders 且 verified_dependency=false；"
                   "没有来源的关系不生成；缺来源按 sources_missing 披露。"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="按需求线索检索业务知识并推导待验证影响候选（只读派生）")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("select")
    a.add_argument("--model", required=True)
    a.add_argument("--requirement", required=True)
    a.add_argument("--model-cache", dest="model_cache",
                   help="已解析模型缓存 JSON：内容未变时复用，不重复解析整份模型")
    a.add_argument("--feature-flags", dest="feature_flags",
                   help="feature_flags JSON 字符串或文件（incremental_context）")
    a.add_argument("--out")
    b = sub.add_parser("impacts")
    b.add_argument("--change", required=True)
    b.add_argument("--object", default="业务对象", dest="object_type")
    b.add_argument("--entry", default="未知入口")
    b.add_argument("--out")
    c = sub.add_parser("matrix")
    c.add_argument("--tokens", required=True)
    c.add_argument("--entries", required=True)
    c.add_argument("--observations")
    c.add_argument("--out")
    d = sub.add_parser("relations", help="从六类来源发现待确认业务关系候选（保留来源）")
    d.add_argument("--input", required=True, help="关系来源 JSON 文件")
    d.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "select":
            flags = None
            if getattr(args, "feature_flags", None):
                fp = Path(args.feature_flags)
                flags = json.loads(fp.read_text(encoding="utf-8-sig") if fp.is_file()
                                   else args.feature_flags)
            prior = None
            if getattr(args, "model_cache", None) and Path(args.model_cache).is_file():
                prior = json.loads(Path(args.model_cache).read_text(encoding="utf-8-sig"))
            model = load_model(args.model, prior=prior, flags=flags)
            if model is None:
                raise ValueError(f"业务知识模型不存在: {args.model}")
            if getattr(args, "model_cache", None):
                Path(args.model_cache).parent.mkdir(parents=True, exist_ok=True)
                Path(args.model_cache).write_text(json.dumps(model, ensure_ascii=False, indent=2),
                                                  encoding="utf-8")
            result = {"schema": SCHEMA, "tool_version": TOOL_VERSION, "source": model["source"],
                      "model_reused": bool(model.get("reused")),
                      "hits": select(model, args.requirement),
                      "limits": "只返回命中的业务域片段；未命中时以本次需求为准，不把旧知识当强制要求。"}
            if model.get("fallback"):
                result["fallback"] = model["fallback"]
        elif args.cmd == "impacts":
            result = derive_impacts(args.change, args.object_type, args.entry)
        elif args.cmd == "matrix":
            obs = json.loads(Path(args.observations).read_text(encoding="utf-8-sig")) if args.observations else None
            result = combine_matrix(json.loads(args.tokens) if args.tokens.strip().startswith("[") else args.tokens.split(","),
                                    json.loads(args.entries) if args.entries.strip().startswith("[") else args.entries.split(","), obs)
        elif args.cmd == "relations":
            result = discover_relations(json.loads(Path(args.input).read_text(encoding="utf-8-sig")))
        else:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if getattr(args, "out", None):
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
