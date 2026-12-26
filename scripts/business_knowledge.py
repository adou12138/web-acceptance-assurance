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
