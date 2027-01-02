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
import os
import re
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

    `incremental_context` 开启且 `prior` 的 source、内容 sha256 与解析器版本均与当前一致时，
    复用同一任务内已解析的整份模型（`reused=True`）而不重新解析；原文变化、解析器版本
    变化、未提供 prior 或换会话时重新读取。关闭该优化时每次完整重读并附回退说明。
    """
    from efficiency_policy import is_enabled
    enabled = is_enabled(flags, "incremental_context")
    parser_version = 1
    p = Path(path)
    if not p.is_file():
        return None
    raw = p.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if enabled and isinstance(prior, dict) and prior.get("source") == str(p) \
            and prior.get("sha256") == digest and prior.get("parser_version") == parser_version \
            and isinstance(prior.get("domains"), list):
        return {"source": str(p), "sha256": digest, "parser_version": parser_version,
                "domains": prior["domains"],
                "reused": True, "reuse_basis": "同一任务内已可靠读取、内容未变化且解析器版本一致",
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
    result = {"source": str(p), "sha256": digest, "parser_version": parser_version,
              "domains": domains, "reused": False}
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


def _norm_kb_text(value):
    return re.sub(r"\s+", "", str(value or "").lower())


def _guardrail_match_for_relation(guard, row):
    """纯函数判定行动护栏对关系候选的约束：返回 (match_reason 或 None, assertion_blocked)。

    只作约束标注，不判 PASS/FAIL，不改 confirmed/verified_dependency。
    """
    hay = _norm_kb_text(" ".join([
        str(row.get("object") or ""), str(row.get("action") or ""), str(row.get("entry") or ""),
        str(row.get("relation") or ""), str(row.get("checkable_result") or ""),
        " ".join(str(x) for x in (row.get("hypotheses") or [])),
        " ".join(str(x) for x in (row.get("basis") or [])),
    ]))
    row_obj = _norm_kb_text(row.get("object"))
    for term in (guard.get("forbidden_claim_terms") or []):
        nt = _norm_kb_text(term)
        if nt and nt in hay:
            return "forbidden_claim_term:" + str(term), True
    t_objs = list(guard.get("target_objects") or [])
    if guard.get("object") and guard.get("object") not in t_objs:
        t_objs.append(guard.get("object"))
    t_objs += list(guard.get("target_aliases") or [])
    blocking = bool(guard.get("blocks_dependency") or guard.get("must_not_assert"))
    for to in t_objs:
        nt = _norm_kb_text(to)
        if not nt or len(nt) < 2:
            continue
        in_obj = bool(row_obj and (nt in row_obj or (len(row_obj) >= 2 and row_obj in nt)))
        in_act_entry = nt in _norm_kb_text(str(row.get("entry") or "") + " " + str(row.get("action") or ""))
        if (in_obj or in_act_entry) and (blocking or guard.get("guard_action")):
            return "guard_object_scope", blocking
    return None, False


def _merge_item_extras(row, item):
    """把适配层带入的反例/正常对照/区分验证/关联入口挂到关系行；无输入时不新增键（兼容旧输出）。"""
    if row is None or not isinstance(item, dict):
        return
    for field in ("counterexamples", "normal_controls"):
        vals = item.get(field)
        if not isinstance(vals, list) or not vals:
            continue
        dst = row.setdefault(field, [])
        for v in vals:
            if not isinstance(v, dict):
                continue
            v2 = {k: val for k, val in v.items() if not str(k).startswith("_")}
            if not str(v2.get("condition") or "").strip() or not str(v2.get("expected") or "").strip():
                continue
            v2["observed_result"] = None
            if v2 not in dst:
                dst.append(v2)
    dcs = []
    if item.get("discriminating_check"):
        dcs.append(str(item["discriminating_check"]))
    for x in (item.get("discriminating_checks") or []):
        if x and str(x) not in dcs:
            dcs.append(str(x))
    for x in dcs:
        if x not in row.setdefault("discriminating_checks", []):
            row["discriminating_checks"].append(x)
    for x in (item.get("related_entries") or []):
        s = str(x or "").strip()
        if s and s != row.get("entry"):
            if s not in row.setdefault("related_entries", []):
                row["related_entries"].append(s)
    # LH-KB-09：知识信号按记录归属挂到关系行。每元素对应一条知识记录，冲突双方各自成元素，
    # 不互相覆盖；去重键=记录标识（缺标识时用稳定来源锚点，防误合并）。信号只描述来源状态，
    # 不改变行的 confirmed/verified_dependency/applicability 结论。
    for sig in (item.get("knowledge_signals") or []):
        if not isinstance(sig, dict):
            continue
        dst = row.setdefault("knowledge_signals", [])
        rid = sig.get("record_id")
        refs = tuple(sorted(str(x) for x in (sig.get("source_refs") or [])))
        if rid not in (None, ""):
            key = ("id", rid)
        elif refs:
            # 缺标识时用稳定来源锚点合并（施工单 §1.2 认可的合并键）
            key = ("refs", refs)
        else:
            # 无 id 且无锚点：无任何稳定身份可用，禁止合并（防误合并），逐条独立保留
            key = None
        if key is not None and any(
                (("id", s.get("record_id")) if s.get("record_id") not in (None, "")
                 else (("refs", tuple(sorted(str(x) for x in (s.get("source_refs") or []))))
                       if (s.get("source_refs") or []) else None)) == key
                for s in dst):
            continue
        dst.append(dict(sig))


_INVARIANTS_SCHEMA = "business-invariants/1"
_INV_GENERIC_CHECKABLE = ("回读 source_refs 原文核对本次适用条件",)
_INV_ADJACENT_KEYS = ("adjacent_object", "adjacent_objects", "linked_object", "linked_objects",
                      "neighbor_object", "neighbor_objects", "related_object", "related_objects")


def _inv_text(value):
    return str(value or "").strip()


def _inv_condition_is_encoded_scope(text):
    """识别知识增强适配层把 scope 拼成的 condition（如 platform=PC；role=创建者），不当作显式条件。"""
    parts = [p.strip() for p in str(text or "").split("；") if p.strip()]
    return bool(parts) and all(re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=\s*.+$", p) for p in parts)


def _inv_scope(item):
    """只收显式范围（scope 与顶层 condition/role/terminal），缺失保持缺失，不替调用者补默认值。"""
    sc = {}
    raw = item.get("scope") if isinstance(item.get("scope"), dict) else {}
    for k, v in raw.items():
        if v not in (None, "") and str(v).strip():
            sc[str(k)] = str(v).strip()
    for sig in (item.get("knowledge_signals") or []):
        ssc = sig.get("scope") if isinstance(sig, dict) and isinstance(sig.get("scope"), dict) else {}
        for k, v in ssc.items():
            if k not in sc and v not in (None, "") and str(v).strip():
                sc[str(k)] = str(v).strip()
    for k in ("condition", "role", "terminal"):
        v = item.get(k)
        if v in (None, "") or not str(v).strip():
            continue
        if k == "condition" and _inv_condition_is_encoded_scope(v):
            continue
        if (k == "terminal" and "terminal" not in sc and "platform" in sc
                and str(sc.get("platform")).strip() == str(v).strip()):
            continue
        sc[k] = str(v).strip()
    if ("terminal" not in sc and "platform" not in sc
            and item.get("platform") not in (None, "") and str(item.get("platform")).strip()):
        sc["terminal"] = str(item.get("platform")).strip()
    return sc


def _inv_scope_text(sc):
    if not sc:
        return "未显式限定角色/条件（须保持同一角色和条件，不得跨角色/条件拼接）"
    labels = {"role": "角色", "condition": "条件", "terminal": "终端/平台"}
    parts = []
    for k in ("role", "condition", "terminal"):
        if k in sc:
            parts.append(labels[k] + "=" + str(sc[k]))
    for k in sorted(sc):
        if k not in labels:
            parts.append(str(k) + "=" + str(sc[k]))
    return "；".join(parts)


def _inv_norm(value):
    return re.sub(r"\s+", "", str(value or "").lower())


def _inv_entries(item):
    out = []

    def push(v):
        if isinstance(v, (list, tuple)):
            for x in v:
                push(x)
        elif isinstance(v, str):
            s = v.strip()
            if s and s not in out:
                out.append(s)

    push(item.get("entry"))
    for k in ("related_entries", "read_entries", "entries", "observed_entries"):
        push(item.get(k))
    return out


def _inv_adjacent(item, obj):
    out = []
    for k in _INV_ADJACENT_KEYS:
        val = item.get(k)
        vals = val if isinstance(val, (list, tuple)) else ([val] if isinstance(val, str) else [])
        for v in vals:
            s = _inv_text(v)
            if s and s != obj and s not in out:
                out.append(s)
    return out


def _inv_refs(item):
    out = []

    def push(v):
        if v in (None, "", [], {}):
            return
        vals = v if isinstance(v, (list, tuple)) else [v]
        for x in vals:
            s = _inv_text(x)
            if s and s not in out:
                out.append(s)

    push(item.get("source_refs"))
    for sig in (item.get("knowledge_signals") or []):
        if isinstance(sig, dict):
            push(sig.get("source_refs"))
    ev = item.get("evidence")
    if isinstance(ev, str):
        push(ev)
    elif isinstance(ev, list):
        for e in ev:
            if isinstance(e, str):
                push(e)
            elif isinstance(e, dict):
                for k in ("ref", "id", "source"):
                    if e.get(k):
                        push(e.get(k))
    return out


def _inv_record_ids(item):
    out = []

    def push(v):
        if isinstance(v, (str, int, float)) and not isinstance(v, bool):
            s = str(v).strip()
            if s and s not in out:
                out.append(s)

    push(item.get("record_id"))
    push(item.get("id"))
    for sig in (item.get("knowledge_signals") or []):
        if isinstance(sig, dict):
            push(sig.get("record_id"))
    return out


def _inv_clean_hyp_text(text):
    s = _inv_text(text)
    s = re.sub(r"^\[增强候选[^\]]*\]\s*", "", s)
    for sep in ("；最有区分度一步验证：", "；排除理由："):
        if sep in s:
            s = s.split(sep, 1)[0].strip()
    return s


def _inv_claim(item):
    """只把显式声称的预期/不变量作为候选文本；假设单列 basis_type，默认核对提示不算依据。"""
    for k in ("invariant", "expected", "claim", "expected_result"):
        v = _inv_text(item.get(k))
        if v:
            return v, "explicit_assertion"
    for sig in (item.get("knowledge_signals") or []):
        if isinstance(sig, dict):
            v = _inv_text(sig.get("claim"))
            if v:
                return v, "explicit_assertion"
    hyp = _inv_text(item.get("hypothesis"))
    if hyp:
        cleaned = _inv_clean_hyp_text(hyp)
        if cleaned:
            return cleaned, "hypothesis_only"
    cr = _inv_text(item.get("checkable_result"))
    if cr and cr not in _INV_GENERIC_CHECKABLE and not cr.startswith("回读 source_refs"):
        return cr, "explicit_checkable_result"
    return "", None


def _inv_signal_meta(item):
    sigs = []
    for s in (item.get("knowledge_signals") or []):
        if isinstance(s, dict):
            sigs.append(s)
    if _inv_text(item.get("relation_type")):
        sigs.append(item)
    conflict_hint = bool(item.get("conflict") is True or item.get("conflicting_rules")
                         or item.get("conflicts_with"))
    unknown = []
    unverified = False
    changed = False
    for s in sigs:
        if s.get("relation_type") == "conflicts_with":
            conflict_hint = True
        for u in (s.get("unknowns") or []):
            uu = _inv_text(u)
            if uu and uu not in unknown:
                unknown.append(uu)
        if s.get("verified_on_site") is False:
            unverified = True
        for st in (s.get("source_states") or []):
            if st not in (None, "unchanged"):
                changed = True
        for e in (s.get("evidence") or []):
            if isinstance(e, dict) and e.get("source_state") not in (None, "unchanged"):
                changed = True
    if item.get("verified_on_site") is False:
        unverified = True
    for st in (item.get("source_states") or []):
        if st not in (None, "unchanged"):
            changed = True
    return conflict_hint, unknown, unverified, changed


def _inv_counterexamples(item):
    out = []
    vals = item.get("counterexamples")
    if isinstance(vals, list):
        for v in vals:
            if not isinstance(v, dict):
                continue
            cond = _inv_text(v.get("condition"))
            exp = _inv_text(v.get("expected") or v.get("checkable_result"))
            if not cond or not exp:
                continue
            if (cond.startswith("适用条件") or cond == "本次需求确认该关系适用时"
                    or cond == "该产品知识尚待确认是否适用"):
                continue
            out.append({"condition": cond, "expected": exp})
    return out


def _inv_discriminating(item):
    out = []

    def push(v):
        if isinstance(v, str) and v.strip() and v.strip() not in out:
            out.append(v.strip())

    push(item.get("discriminating_check"))
    for x in (item.get("discriminating_checks") or []):
        push(x)
    return out


_INV_ITEM_CONSTRAINT_KEYS = (
    "item_constraint", "per_item_constraint", "each_constraint",
    "element_constraint", "multi_element_constraint",
)
_INV_ITEM_CONSTRAINT_DEFAULT_CHECKS = (
    "拒绝该变更（不得接受或部分生效）",
    "原状态保持不变（变更前对象与元素读回不变）",
    "关联对象不被误改（占用、明细或关联记录保持原值）",
    "汇总影响保持不变（金额、数量或统计合计不因被拒变更而改变）",
)


def _inv_item_constraint(item):
    """解析显式逐项约束的多元素区间/集合（支持变更），并给出最小反例元素对。

    只接受显式结构化声明：约束文本、至少两个元素、明确支持变更。
    - 显式状态：原始首个元素必须明确 satisfies=True；之后才取首个 satisfies=False 作为违反项。
      假真假（首项已失败）、首项未知、任一项缺标识、同一元素/同一标识状态自相矛盾均返回 None，不得冒充。
    - 无任何显式状态时保留假设构造：取前两项作为“首项满足、后项违反”的待验证假设。
    - range 显式状态保留两个关键锚点（minimal_counterexample.size=2 为证据锚点数），
      另给 execution_scope 保留原连续范围大小与中间项，执行范围必须包含中间项；set 仍只抽两项。
    """
    if not isinstance(item, dict):
        return None
    desc = None
    for key in _INV_ITEM_CONSTRAINT_KEYS:
        if isinstance(item.get(key), dict):
            desc = item[key]
            break
    if desc is None:
        return None
    constraint = ""
    for key in ("constraint", "rule", "requirement", "expected", "checkable_result",
                "description", "desc"):
        v = _inv_text(desc.get(key))
        if v:
            constraint = v
            break
    if not constraint:
        return None

    change_action = ""

    def take_change(value):
        nonlocal change_action
        if change_action:
            return
        if value is True:
            change_action = "变更"
        elif isinstance(value, str) and value.strip():
            change_action = value.strip()
        elif isinstance(value, dict):
            v = _inv_text(value.get("action") or value.get("name") or value.get("description"))
            if v:
                change_action = v

    for container in (desc, item):
        for key in ("change_action", "on_change", "change"):
            take_change(container.get(key))
        for key in ("supports_change", "mutable", "changeable", "can_change",
                    "supports_mutation"):
            if container.get(key) is True:
                take_change(True)
        if change_action:
            break
    if not change_action:
        return None

    raw_elements = None
    for key in ("elements", "items", "values", "members"):
        v = desc.get(key)
        if isinstance(v, list):
            raw_elements = v
            break
    if raw_elements is None:
        rng = desc.get("range")
        if rng is None:
            rng = item.get("range")
        if isinstance(rng, list):
            raw_elements = rng
        elif isinstance(rng, dict):
            for key in ("elements", "items", "values", "members"):
                v = rng.get(key)
                if isinstance(v, list):
                    raw_elements = v
                    break
            if raw_elements is None and "start" in rng and "end" in rng:
                raw_elements = [rng.get("start"), rng.get("end")]
    if not isinstance(raw_elements, list):
        return None

    elems = []
    seen_status = {}
    for raw in raw_elements:
        statuses = []
        if isinstance(raw, dict):
            label = _inv_text(raw.get("id") or raw.get("label") or raw.get("name")
                              or raw.get("value") or raw.get("element") or raw.get("key"))
            for sk in ("satisfies", "satisfied", "meets", "valid", "ok", "passes"):
                if isinstance(raw.get(sk), bool):
                    statuses.append(raw[sk])
            if len(set(statuses)) > 1:
                return None  # 同一元素自相矛盾
        else:
            label = _inv_text(raw)
        if not label:
            return None  # 缺标识（含首项缺标识）不能跳过冒充
        satisfies = statuses[0] if statuses else None
        if label in seen_status and seen_status[label] is not satisfies:
            return None  # 同一标识重复出现且状态矛盾
        seen_status[label] = satisfies
        elems.append({"label": label, "satisfies": satisfies})
    if len(elems) < 2:
        return None

    kind_hint = _inv_text(desc.get("kind") or desc.get("collection_kind")
                          or desc.get("scope_kind") or desc.get("range_kind")).lower()
    scope_kind = "range" if (kind_hint in ("range", "interval", "区间", "范围")
                             or "range" in desc or "interval" in desc) else "set"
    explicit = any(e["satisfies"] is not None for e in elems)
    execution_scope = None
    if explicit:
        # 显式状态：原始首项必须明确为真，之后才取首个假；未知/首项假不得跳过冒充
        if elems[0]["satisfies"] is not True:
            return None
        first_idx = 0
        later_idx = next((j for j in range(1, len(elems))
                          if elems[j]["satisfies"] is False), None)
        if later_idx is None:
            return None
    else:
        first_idx, later_idx = 0, 1
    if explicit and scope_kind == "range":
        labels = [e["label"] for e in elems]
        execution_scope = {
            "kind": "range",
            "continuous": True,
            "original_size": len(elems),
            "elements": labels,
            "intermediate": labels[1:later_idx],
            "trailing": labels[later_idx + 1:],
            "first_index": first_idx,
            "later_index": later_idx,
        }
    raw_checks = desc.get("verify_aspects") or desc.get("checks")
    checks = []
    if isinstance(raw_checks, list):
        checks = _dedup_strs([_inv_text(x) for x in raw_checks if isinstance(x, str)])
    if not checks:
        checks = list(_INV_ITEM_CONSTRAINT_DEFAULT_CHECKS)
    out = {
        "constraint": constraint,
        "change_action": change_action,
        "elements": [e["label"] for e in elems],
        "first": {"label": elems[first_idx]["label"], "index": first_idx},
        "later": {"label": elems[later_idx]["label"], "index": later_idx},
        "scope_kind": scope_kind,
        "verify_aspects": checks,
        "explicit_status": explicit,
    }
    if execution_scope:
        out["execution_scope"] = execution_scope
    return out


def _inv_base_missing(rec, include_measured=True):
    miss = []
    sc = rec["scope"]
    if not sc.get("role"):
        miss.append("显式适用角色（role），当前不能跨角色套用")
    if not sc.get("condition"):
        miss.append("显式触发条件（condition）")
    if not rec["refs"] and not rec["record_ids"]:
        miss.append("来源引用/证据定位（source_refs 或 record_id）")
    if rec.get("claim_basis") == "hypothesis_only":
        miss.append("可核对的明确预期（当前仅有待验证假设）")
    if rec.get("unverified_on_site"):
        miss.append("来源记录未在现场核实（verified_on_site=false）")
    if rec.get("source_changed"):
        miss.append("来源状态已变化，先回读最新原文再验证")
    for u in (rec.get("unknowns") or []):
        miss.append("来源未知项：" + str(u))
    if include_measured:
        miss.append("本次同对象、同条件/角色的实测读回证据（来源线索不等同于已实测）")
    return miss


def _dedup_strs(values):
    out = []
    for v in values or []:
        s = _inv_text(v) if not isinstance(v, str) else v.strip()
        if s and s not in out:
            out.append(s)
    return out


def _norm_inv_item(source, item, source_label=None):
    if not isinstance(item, dict):
        return None
    obj = _inv_text(item.get("object") or item.get("title") or item.get("name"))
    if not obj:
        return None
    sc = _inv_scope(item)
    claim, claim_basis = _inv_claim(item)
    entries = _inv_entries(item)
    conflict_hint, unknown, unverified, changed = _inv_signal_meta(item)
    state = _inv_text(item.get("state") or item.get("new_state"))
    signals = [dict(s) for s in (item.get("knowledge_signals") or []) if isinstance(s, dict)]
    return {
        "source": source, "raw": item, "object": obj,
        "action": _inv_text(item.get("action")),
        "entries": entries, "entry": entries[0] if entries else "",
        "scope": sc, "claim": claim, "claim_basis": claim_basis,
        "checkable": (_inv_text(item.get("checkable_result"))
                      if _inv_text(item.get("checkable_result"))
                      and _inv_text(item.get("checkable_result")) not in _INV_GENERIC_CHECKABLE
                      and not _inv_text(item.get("checkable_result")).startswith("回读 source_refs") else ""),
        "refs": _inv_refs(item), "record_ids": _inv_record_ids(item),
        "adjacent": _inv_adjacent(item, obj),
        "relation_text": _inv_text(item.get("relation") or item.get("link_relation")
                                   or item.get("adjacent_relation")),
        "counterexamples": _inv_counterexamples(item),
        "discriminating": _inv_discriminating(item),
        "conflict_hint": conflict_hint, "unknowns": unknown,
        "unverified_on_site": unverified, "source_changed": changed,
        "state": state,
        "field": _inv_text(item.get("field")),
        "before": item.get("before"), "after": item.get("after"),
        "has_before": ("before" in item) and _inv_text(item.get("before")) != "",
        "has_after": ("after" in item) and _inv_text(item.get("after")) != "",
        "knowledge_signals": signals,
        "source_label": source_label or RELATION_SOURCES.get(source, source),
    }


def _collect_inv_records(facts):
    records = []

    def add_rec(source, item):
        rec = _norm_inv_item(source, item)
        if rec:
            records.append(rec)

    req = facts.get("requirement")
    if isinstance(req, dict):
        add_rec("requirement", req)
    elif isinstance(req, list):
        for x in req:
            if isinstance(x, dict):
                add_rec("requirement", x)

    pe = facts.get("page_entries")
    pe_items = pe if isinstance(pe, list) else ([pe] if pe is not None else [])
    for x in pe_items:
        if isinstance(x, dict):
            add_rec("page_entries", x)
        elif isinstance(x, str):
            s = x.strip().replace("->", "→")
            if "→" in s:
                obj, entry = [p.strip() for p in s.split("→", 1)]
                if obj:
                    add_rec("page_entries", {"object": obj, "entry": entry, "action": "页面入口可达"})

    dc = facts.get("data_changes")
    dc_items = dc if isinstance(dc, list) else ([dc] if dc is not None else [])
    for x in dc_items:
        if isinstance(x, dict):
            add_rec("data_changes", x)

    pk = facts.get("product_knowledge")
    pk_items = pk if isinstance(pk, list) else ([pk] if pk is not None else [])
    for x in pk_items:
        if isinstance(x, dict):
            add_rec("product_knowledge", x)

    os_items = facts.get("observed_states")
    os_list = os_items if isinstance(os_items, list) else ([os_items] if os_items is not None else [])
    for x in os_list:
        if isinstance(x, dict):
            add_rec("observed_states", x)
    return records


def derive_candidate_invariants(facts):
    """A1 关系到反证：把显式来源/同对象变更/不同入口/相邻对象联系落成可反证的候选不变量。

    只输出候选（verified_dependency=false、applicability=to_confirm）：每条带对象/条件/来源、
    最小单变量对照动作、缺证据项与影响方向。没有足够显式联系时不输出；不跨角色或条件拼接；
    冲突并列保留；不从通用生命周期词表或猜测制造不变量；无知识库也可运行。
    """
    facts = facts if isinstance(facts, dict) else {}
    records = _collect_inv_records(facts)
    cands, index = [], {}
    basis_rank = {"hypothesis_only": 0, "explicit_checkable_result": 1, "explicit_assertion": 2, "explicit_link": 2}

    def add(kind, obj, action, entry, sc, invariant, sources, basis, condition, checkable,
            minimal_action, changes_one_factor, expected_if_holds, refute_if,
            missing_evidence, impact_direction, basis_type="explicit_link",
            entries=None, source_refs=None, record_ids=None, hypothesis_text=None,
            conflict_hint=False, knowledge_signals=None, expected_norm=None,
            dedupe_extra=None):
        entries = list(entries or ([entry] if entry else []))
        impact = dict(impact_direction or {})
        impact_text = "%s → %s（%s）" % (
            impact.get("from") or obj, impact.get("to") or (entry or "相关入口"),
            impact.get("expect") or impact.get("direction") or "待验证影响方向")
        item = {
            "id": None, "kind": kind,
            "relation": _relation_text(obj, action, entry or (entries[0] if entries else "")),
            "object": obj, "action": action, "entry": entry, "entries": entries,
            "condition": condition or sc.get("condition") or "按显式联系保持同一对象、角色与条件",
            "condition_source": "explicit" if sc.get("condition") else "derived_from_link",
            "given_condition": sc.get("condition"),
            "scope": dict(sc),
            "candidate_invariant": invariant,
            "hypothesis": hypothesis_text or invariant,
            "checkable_result": checkable or expected_if_holds or invariant,
            "minimal_contrast": {
                "action": minimal_action,
                "changes_one_factor": changes_one_factor,
                "expected_if_holds": expected_if_holds,
                "refute_if": refute_if,
            },
            "minimal_refuting_action": minimal_action,
            "missing_evidence": _dedup_strs(missing_evidence),
            "impact_direction": impact,
            "impact_direction_text": impact_text,
            "sources": list(sources or []),
            "source_labels": [RELATION_SOURCES.get(s, s) for s in (sources or [])],
            "source_refs": _dedup_strs(source_refs or []),
            "record_ids": _dedup_strs(record_ids or []),
            "basis": _dedup_strs(basis or []),
            "basis_type": basis_type,
            "applicability": "to_confirm",
            "status": "candidate",
            "verified_dependency": False,
            "conflict": bool(conflict_hint),
            "conflict_group": None,
            "conflicts_with": [],
            "note": "候选不变量来自显式来源/联系，尚未实测；须按最小单变量对照动作验证，不得当作已证实结论或缺陷",
            "_kind": kind,
            "_conflict_hint": bool(conflict_hint),
            "_expected_norm": _inv_norm(expected_norm or invariant),
            "_dedupe": (kind, obj, action, entry, tuple(sorted(entries)),
                        tuple(sorted(sc.items())), _inv_norm(invariant), dedupe_extra or ""),
        }
        if knowledge_signals:
            item["knowledge_signals"] = knowledge_signals
        key = item["_dedupe"]
        old = index.get(key)
        if old is not None:
            old["conflict"] = old["conflict"] or item["conflict"]
            old["_conflict_hint"] = old["_conflict_hint"] or item["_conflict_hint"]
            for f in ("sources", "source_refs", "record_ids", "basis", "missing_evidence"):
                old[f] = _dedup_strs(old[f] + item[f])
            old["source_labels"] = [RELATION_SOURCES.get(s, s) for s in old["sources"]]
            if basis_rank.get(item["basis_type"], 0) > basis_rank.get(old["basis_type"], 0):
                old["basis_type"] = item["basis_type"]
            if item.get("knowledge_signals"):
                sigs = old.setdefault("knowledge_signals", [])
                seen = {json.dumps(s, ensure_ascii=False, sort_keys=True) for s in sigs}
                for s in item["knowledge_signals"]:
                    k = json.dumps(s, ensure_ascii=False, sort_keys=True)
                    if k not in seen:
                        seen.add(k)
                        sigs.append(s)
            return old
        cands.append(item)
        index[key] = item
        return item

    # 1) 已有来源的显式声明 + 相邻对象明确联系
    for rec in records:
        obj, sc, action, entries = rec["object"], rec["scope"], rec["action"], rec["entries"]
        entry = rec["entry"]
        scope_text = _inv_scope_text(sc)
        base_miss = _inv_base_missing(rec)
        refs, rids, sigs = rec["refs"], rec["record_ids"], rec["knowledge_signals"]

        if rec["adjacent"]:
            for adj in rec["adjacent"]:
                rel_text = rec["relation_text"]
                if rec["claim"]:
                    inv = f"对对象「{obj}」执行「{action or '声明动作'}」时，相邻对象「{adj}」的明确联系应满足：{rec['claim']}"
                elif rel_text:
                    inv = (f"对象「{obj}」与相邻对象「{adj}」的关联「{rel_text}」在同一条件/角色下保持一致："
                           f"对「{obj}」执行「{action or '声明动作'}」后不得丢失或误改「{adj}」")
                else:
                    inv = (f"对象「{obj}」与相邻对象「{adj}」存在明确关联：对「{obj}」执行「{action or '声明动作'}」后，"
                           f"相邻对象「{adj}」在入口「{entry or '相关入口'}」的关联应保持一致，不被误改或丢失")
                ce = rec["counterexamples"][0] if rec["counterexamples"] else None
                if rec["discriminating"]:
                    act = (f"固定对象「{obj}」、相邻对象「{adj}」与范围「{scope_text}」，按已有区分检查只执行一步："
                           f"{rec['discriminating'][0]}；若结果不支持候选不变量则推翻。")
                elif ce:
                    act = (f"固定对象「{obj}」、相邻对象「{adj}」与范围「{scope_text}」，只把条件改为反例条件"
                           f"「{ce['condition']}」并读回「{ce['expected']}」；若观察到该反例结果，即推翻候选不变量"
                           f"「{inv}」（冲突并列，不直接判缺陷）。")
                else:
                    act = (f"固定对象「{obj}」与范围「{scope_text}」，执行「{action or '声明动作'}」后只读回相邻对象"
                           f"「{adj}」（入口「{entry or '相关入口'}」）与关联标识，并以未关联的同类对象作正常对照；"
                           f"若「{adj}」被误改或关联丢失（排除错对象/异步延迟后），即推翻候选。")
                exp_hold = rec["claim"] or rel_text or f"相邻对象「{adj}」的关联保持一致或按声明方向同步"
                miss = base_miss + ([f"相邻对象「{adj}」操作后的独立读回证据",
                                     "未关联同类对象的正常对照"]
                                    + ([] if (rec["claim"] or rel_text) else
                                       ["相邻对象间预期关系原文或方向（当前仅有相邻对象名称）"]))
                add("adjacent_object", obj, action, entry, sc, inv, [rec["source"]],
                    [f"{rec['source_label']}：对象「{obj}」与相邻对象「{adj}」的明确联系"],
                    sc.get("condition") or "对「%s」执行声明动作后" % obj,
                    rec["checkable"] or inv, act,
                    "只执行对源对象的声明动作；相邻对象、入口、角色、条件与版本保持不变",
                    exp_hold,
                    f"同一对象/条件/角色下，相邻对象「{adj}」的关联丢失、被误改或未按声明联系表现"
                    f"（需附独立读回证据并排除错对象/延迟）",
                    miss,
                    {"from": obj, "to": adj, "direction": "adjacent_object_link",
                     "expect": "对源对象操作后相邻对象联系保持一致或按声明同步", "affected": [obj, adj]},
                    basis_type=rec["claim_basis"] or "explicit_link",
                    entries=entries, source_refs=refs, record_ids=rids,
                    hypothesis_text=rec["claim"] or None,
                    conflict_hint=rec["conflict_hint"], knowledge_signals=sigs or None,
                    expected_norm=rec["claim"] or rel_text or inv)
            continue

        if rec["claim"]:
            # 多入口且声明仅为可核对结果时，交给跨入口候选承载，避免同一预期重复多条
            if len(entries) >= 2 and action and rec["claim_basis"] == "explicit_checkable_result":
                continue
            inv = rec["claim"]
            ce = rec["counterexamples"][0] if rec["counterexamples"] else None
            if rec["discriminating"]:
                act = (f"固定对象「{obj}」与范围「{scope_text}」，按已有区分检查只执行一步："
                       f"{rec['discriminating'][0]}；若结果不支持候选不变量「{inv}」即推翻。")
                refute = f"同一对象、同一条件/角色下执行区分检查后的结果与候选不变量「{inv}」不符"
            elif ce:
                act = (f"固定对象「{obj}」与范围「{scope_text}」，只把条件改为反例条件「{ce['condition']}」"
                       f"并读回「{ce['expected']}」；若观察到该反例结果，即推翻候选不变量「{inv}」"
                       f"（冲突并列，不直接判缺陷）。")
                refute = (f"在反例条件「{ce['condition']}」下观察到「{ce['expected']}」，"
                          f"与候选不变量「{inv}」冲突，即推翻")
            else:
                act = (f"固定对象「{obj}」与范围「{scope_text}」，只在入口「{entry or '来源声明的入口'}」"
                       f"执行并读回「{rec['checkable'] or inv}」；若读回值与候选不变量「{inv}」不符"
                       f"（排除错对象/旧状态后），即推翻候选。")
                refute = f"同一对象、同一条件/角色下读回值与候选不变量「{inv}」不符（需附原始证据并排除错对象/入口/旧状态）"
            miss = base_miss + ["同对象、同条件但未触发该不变量条件的正常对照"]
            add("source_invariant", obj, action, entry, sc, inv, [rec["source"]],
                [f"{rec['source_label']}：{obj}" + (f" @ {entry}" if entry else "")], sc.get("condition") or "来源声明适用条件未显式给出",
                rec["checkable"] or inv, act,
                "只改变被检验的条件/输入；对象、入口、角色、条件与版本保持不变",
                inv, refute, miss,
                {"from": f"来源约束（{rec['source_label']}）", "to": f"{obj}@{entry or '相关入口'}",
                 "direction": "source_claim→observed_behavior", "expect": inv, "affected": [obj]},
                basis_type=rec["claim_basis"], entries=entries, source_refs=refs,
                record_ids=rids, hypothesis_text=inv, conflict_hint=rec["conflict_hint"],
                knowledge_signals=sigs or None, expected_norm=inv)

    # 1b) 显式逐项约束的多元素区间/集合（支持变更）：生成首项满足、后项违反的最小反例
    for rec in records:
        ic = _inv_item_constraint(rec.get("raw"))
        if not ic:
            continue
        obj, sc, entry = rec["object"], rec["scope"], rec["entry"]
        change = rec["action"] or ic["change_action"]
        scope_text = _inv_scope_text(sc)
        scope_word = "区间" if ic["scope_kind"] == "range" else "集合"
        first, later = ic["first"], ic["later"]
        constraint = ic["constraint"]
        aspects = "；".join(ic["verify_aspects"])
        es = ic.get("execution_scope")
        miss_extra = []
        if es:
            total = es["original_size"]
            inter = es.get("intermediate") or []
            trailing = es.get("trailing") or []
            scope_detail = f"连续区间原范围全部 {total} 项"
            if inter:
                scope_detail += f"（包含中间项「{'、'.join(inter)}」，不得只抽首尾两项）"
            else:
                scope_detail += "（首项与后项相邻，无中间项）"
            if trailing:
                scope_detail += f"，原区间后续项「{'、'.join(trailing)}」同在本次执行范围内"
            act = (f"固定对象「{obj}」与范围「{scope_text}」，对{scope_detail}执行变更「{change}」："
                   f"首项「{first['label']}」满足约束「{constraint}」，"
                   f"后项「{later['label']}」违反约束「{constraint}」（首个违反项），"
                   f"提交变更「{change}」；"
                   f"核对：{aspects}。不得用全部项满足或首项违反替代；"
                   f"若变更未被拒绝、部分生效，或原状态/关联对象/汇总影响改变（排除错对象/旧状态后），即推翻候选。")
            one_factor = (f"固定为原连续区间全部 {total} 项（含中间项/后续项），仅把后项元素改为违反约束、"
                          "首项保持满足；不全部满足也不让首项先违反；"
                          "对象、入口、角色、条件与版本保持不变")
            if inter or trailing:
                miss_extra.append(f"原连续区间全部 {total} 项（含中间项/后续项）随同提交的核对")
        else:
            act = (f"固定对象「{obj}」与范围「{scope_text}」，构造仅含 2 项的最小反例："
                   f"首项「{first['label']}」满足约束「{constraint}」，"
                   f"后项「{later['label']}」违反约束「{constraint}」，提交变更「{change}」；"
                   f"核对：{aspects}。不得用全部项满足或首项违反替代；"
                   f"若变更未被拒绝、部分生效，或原状态/关联对象/汇总影响改变（排除错对象/旧状态后），即推翻候选。")
            one_factor = ("仅把后项元素改为违反约束、首项保持满足；固定为最小 2 项，"
                          "不全部满足也不让首项先违反；对象、入口、角色、条件与版本保持不变")
        inv = (f"同一对象「{obj}」在范围「{scope_text}」下支持对多元素{scope_word}执行变更「{change}」时，"
               f"{scope_word}中每一项都必须满足显式约束「{constraint}」；任一项违反即应拒绝变更，"
               f"且原状态、关联对象与汇总影响保持不变")
        miss = _inv_base_missing(rec) + [
            "最小反例提交后的拒绝或整体不生效证据",
            f"首项「{first['label']}」满足约束与后项「{later['label']}」违反约束的独立核对",
            "变更前后原状态、关联对象与汇总影响的独立读回对照",
        ] + miss_extra
        item = add(
            "item_constraint", obj, change, entry, sc, inv, [rec["source"]],
            [f"{rec['source_label']}：显式逐项约束「{constraint}」（对象「{obj}」）"],
            sc.get("condition") or f"对「{obj}」的多元素{scope_word}执行变更时",
            f"首项满足、后项违反约束「{constraint}」的最小反例应被拒绝，原状态、关联对象与汇总影响保持不变",
            act,
            one_factor,
            "最小反例被整体拒绝/不生效，原状态、关联对象与汇总影响保持不变",
            "该最小反例未被拒绝或部分生效，或原状态、关联对象、汇总影响发生改变"
            "（需附原始证据并排除错对象/旧状态）",
            miss,
            {"from": f"{obj} 的多元素{scope_word}逐项约束（{constraint}）",
             "to": f"{obj}@{entry or '变更入口'} 及关联对象/汇总",
             "direction": "per_item_constraint→reject_and_preserve",
             "expect": "任一项违反即拒绝变更，原状态、关联对象与汇总影响保持不变",
             "affected": [obj]},
            basis_type=rec["claim_basis"] or "explicit_link",
            entries=rec["entries"] or ([entry] if entry else []),
            source_refs=rec["refs"], record_ids=rec["record_ids"],
            hypothesis_text=constraint,
            conflict_hint=rec["conflict_hint"],
            knowledge_signals=rec["knowledge_signals"] or None,
            expected_norm="per-item-constraint:" + constraint,
            dedupe_extra=f"{ic['scope_kind']}:{first['label']}>{later['label']}",
        )
        item.setdefault("item_constraint", {
            "constraint": constraint,
            "scope_kind": ic["scope_kind"],
            "elements": ic["elements"],
            "supports_change": True,
            "change_action": change,
        })
        if es:
            item["item_constraint"]["execution_scope"] = es
        minimal_counterexample = {
            "size": 2,
            "first": {"element": first["label"], "index": first["index"], "satisfies": True},
            "later": {"element": later["label"], "index": later["index"], "satisfies": False},
            "all_satisfy": False,
            "first_fails": False,
            "verify_aspects": list(ic["verify_aspects"]),
        }
        if es:
            minimal_counterexample["original_size"] = es["original_size"]
            minimal_counterexample["execution_scope"] = es
        item.setdefault("minimal_counterexample", minimal_counterexample)

    # 2) 同一对象变更
    for rec in records:
        if rec["source"] != "data_changes":
            continue
        obj, sc, entry = rec["object"], rec["scope"], rec["entry"]
        field, before, after = rec["field"], rec["before"], rec["after"]
        if not (field or rec["has_before"] or rec["has_after"]):
            continue
        action = rec["action"] or (f"变更「{field}」" if field else "数据变化")
        scope_text = _inv_scope_text(sc)
        if field and (rec["has_before"] or rec["has_after"]):
            change_desc = "「%s」由「%s」变为「%s」" % (
                field, before if rec["has_before"] else "未给出", after if rec["has_after"] else "未给出")
        elif field:
            change_desc = "「%s」发生数据变化" % field
        else:
            change_desc = "状态由「%s」变为「%s」" % (
                before if rec["has_before"] else "未给出", after if rec["has_after"] else "未给出")
        target = after if rec["has_after"] else "变更后的值"
        inv = (f"同一对象「{obj}」在同一条件/角色下，{change_desc} 后，在「{entry or '受影响入口'}」"
               f"读回应体现变更后的值「{target}」，且未声明变更的字段保持原值")
        miss = _inv_base_missing(rec)
        if not rec["has_before"]:
            miss.append("变更前基线值（before）")
        if not rec["has_after"]:
            miss.append("变更后预期值（after）")
        if not field:
            miss.append("明确变更字段（field）")
        if not entry:
            miss.append("明确受影响的读取入口（entry）")
        miss += ["未声明变更字段（正常对照）的读回值"]
        act = (f"固定对象「{obj}」与范围「{scope_text}」，完成声明的变更后只重读入口「{entry or '受影响入口'}」，"
               f"与变更前基线「{before if rec['has_before'] else '待补基线'}」及变更值「{target}」比较，"
               f"并抽查一个未声明变更字段作正常对照；若仍为旧值/其他值或未变更字段改变（排除错对象/延迟后），即推翻。")
        add("change_consistency", obj, action, entry, sc, inv, [rec["source"]],
            [f"真实业务数据变化：{obj} / {field or '状态'}（{change_desc}）"],
            sc.get("condition") or f"「{obj}」发生声明的数据变化后",
            f"入口「{entry or '受影响入口'}」读回体现变更后值「{target}」，未声明变更字段保持原值",
            act, "只切换变更前后/读取时机；对象、入口、角色、条件与版本保持一致",
            f"入口「{entry or '受影响入口'}」读回变更后值「{target}」，未变更字段保持不变",
            f"同一对象、同一条件与角色下，入口仍返回旧值「{before if rec['has_before'] else '旧值'}」/其他值，"
            f"或未声明变更字段一并改变（需附独立读回证据）",
            miss,
            {"from": f"{obj}.{field or '状态'}", "to": entry or "受影响入口",
             "direction": "same_object_change→readback",
             "expect": "应体现变更后值；未声明变更范围保持不变", "affected": [obj]},
            basis_type="explicit_link", entries=rec["entries"] or ([entry] if entry else []),
            source_refs=rec["refs"], record_ids=rec["record_ids"],
            conflict_hint=rec["conflict_hint"], knowledge_signals=rec["knowledge_signals"] or None,
            expected_norm=inv)

    # 3) 当前操作观察到的新状态（已有显式声明时由声明候选承载）
    for rec in records:
        if rec["source"] != "observed_states" or rec["claim"] or not rec["state"]:
            continue
        obj, sc, entry, state = rec["object"], rec["scope"], rec["entry"], rec["state"]
        action = rec["action"] or "新观察状态"
        scope_text = _inv_scope_text(sc)
        inv = (f"同一对象「{obj}」在同一条件/角色下处于状态「{state}」时，在入口「{entry or '当前观察入口'}」"
               f"读回应一致显示或保持该状态「{state}」")
        miss = _inv_base_missing(rec)
        if not entry:
            miss.append("明确观察/读回入口（entry）")
        miss += ["未进入该状态同范围对象的正常对照"]
        act = (f"固定对象「{obj}」与范围「{scope_text}」，在入口「{entry or '当前观察入口'}」独立重读并确认状态"
               f"「{state}」，再用未进入该状态的同范围对象作正常对照；若读回不是该状态，或未进入对象出现同状态"
               f"（排除错对象后），即推翻候选。")
        add("observed_state", obj, action, entry, sc, inv, [rec["source"]],
            [f"当前操作观察：{obj} 出现 {state}" + (f"（入口：{entry}）" if entry else "")],
            sc.get("condition") or f"观察到「{obj}」处于状态「{state}」时",
            f"入口「{entry or '当前观察入口'}」独立读回显示/保持状态「{state}」",
            act, "只改变对象状态/观察时机；入口、角色、条件与版本保持一致",
            f"入口「{entry or '当前观察入口'}」读回显示状态「{state}」",
            f"同对象同条件在入口读回不是状态「{state}」，或未进入该状态的对象出现相同状态且排除错对象后，推翻候选",
            miss,
            {"from": f"{obj}（状态 {state}）", "to": entry or "当前观察入口",
             "direction": "state→entry_visibility", "expect": "入口读回与状态一致", "affected": [obj]},
            basis_type="explicit_link", entries=rec["entries"] or ([entry] if entry else []),
            source_refs=rec["refs"], record_ids=rec["record_ids"],
            conflict_hint=rec["conflict_hint"], knowledge_signals=rec["knowledge_signals"] or None,
            expected_norm=inv)

    # 4) 同一对象/动作/显式范围下的不同入口（缺角色/条件不等，不跨范围拼接）
    groups = {}
    for rec in records:
        if rec["source"] not in ("requirement", "page_entries", "product_knowledge", "observed_states"):
            continue
        if not rec["object"] or not rec["action"]:
            continue
        key = (rec["object"], rec["action"], tuple(sorted(rec["scope"].items())))
        groups.setdefault(key, []).append(rec)
    for key, recs in groups.items():
        entries = []
        for r in recs:
            for e in r["entries"]:
                if e not in entries:
                    entries.append(e)
        if len(entries) < 2:
            continue
        claim_norms = []
        expected = ""
        for r in recs:
            if r["claim"]:
                cn = _inv_norm(r["claim"])
                if cn and cn not in claim_norms:
                    claim_norms.append(cn)
                    expected = r["claim"]
        if len(claim_norms) > 1:
            continue  # 声明互斥由显式声明候选并列承载
        obj, action, scope_key = key
        sc = dict(scope_key)
        scope_text = _inv_scope_text(sc)
        if expected:
            inv = (f"同一对象「{obj}」在同一条件/角色下执行「{action}」时，入口「{entries[0]}」与"
                   f"「{'」「'.join(entries[1:])}」都应一致满足：{expected}")
        else:
            inv = (f"同一对象「{obj}」在同一条件/角色下执行「{action}」时，入口「{entries[0]}」与"
                   f"「{'」「'.join(entries[1:])}」对同一字段/状态的结果应一致")
        sources = []
        refs, rids, basis = [], [], []
        missing = []
        conflict_hint = False
        sigs = []
        for r in recs:
            if r["source"] not in sources:
                sources.append(r["source"])
            refs += r["refs"]
            rids += r["record_ids"]
            basis.append(f"{r['source_label']}：{obj} @ {'、'.join(r['entries'])}")
            conflict_hint = conflict_hint or r["conflict_hint"]
            sigs += r["knowledge_signals"]
            missing += _inv_base_missing(r, include_measured=False)
        if not sc.get("role"):
            missing.append("显式适用角色（role），当前不能跨角色套用")
        if not sc.get("condition"):
            missing.append("显式触发条件（condition）")
        for e in entries:
            missing.append(f"入口「{e}」的同对象同条件独立读回证据")
        if not expected:
            missing.append("各入口应一致的明确预期值/口径（当前仅由多入口联系推导一致性）")
        missing.append("本次同对象、同条件/角色的实测读回证据（来源线索不等同于已实测）")
        miss_def = missing
        act = (f"固定同一对象「{obj}」、动作「{action}」与范围「{scope_text}」，先读入口「{entries[0]}」记录基线，"
               f"再只切换入口为「{entries[1]}」读回同一字段/结果；不要改数据或其它条件。"
               f"若两入口结果不一致（排除错对象/缓存/条件不同后），即推翻跨入口一致性候选。")
        add("cross_entry_consistency", obj, action, entries[0], sc, inv, sources, basis,
            sc.get("condition") or f"同一对象「{obj}」执行「{action}」且保持同一角色/条件时",
            expected or f"入口「{entries[0]}」与「{entries[1]}」读回同一字段/结果一致",
            act, "只切换读取入口；对象、动作、条件、角色与版本保持一致",
            expected or f"入口「{entries[0]}」与「{entries[1]}」对同一对象同一条件结果一致",
            "同一对象同条件在不同入口读回不一致且排除错对象/缓存/条件差异后，推翻跨入口一致性候选",
            miss_def,
            {"from": entries[0], "to": " ↔ ".join(entries[1:]) if len(entries) > 2 else entries[1],
             "direction": "cross_entry_consistency",
             "expect": "同一对象同一条件跨入口结果一致", "affected": entries},
            basis_type="explicit_link", entries=entries, source_refs=refs, record_ids=rids,
            hypothesis_text=expected or None, conflict_hint=conflict_hint,
            knowledge_signals=sigs or None,
            expected_norm=expected or "cross-entry-consistency")

    # 冲突并列：显式冲突信号与同键多声明各成组，互不覆盖、不合并成单一结论
    n = len(cands)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    claim_groups = {}
    signal_groups = {}
    for i, c in enumerate(cands):
        c["id"] = "INV-%02d" % (i + 1)
        if c["_kind"] == "source_invariant":
            ck = (c["object"], c["action"], c["entry"], tuple(sorted(c["scope"].items())))
            claim_groups.setdefault(ck, []).append(i)
        if c["_conflict_hint"]:
            sk = (c["object"], c["action"], tuple(sorted(c["scope"].items())))
            signal_groups.setdefault(sk, []).append(i)
    for idxs in claim_groups.values():
        if len({cands[i]["_expected_norm"] for i in idxs}) > 1:
            for j in idxs[1:]:
                union(idxs[0], j)
    for idxs in signal_groups.values():
        for j in idxs[1:]:
            union(idxs[0], j)
    comps = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(i)
    conf_no = 0
    for root in sorted(comps, key=lambda r: min(comps[r])):
        idxs = comps[root]
        if len(idxs) == 1 and not cands[idxs[0]]["_conflict_hint"]:
            continue
        conf_no += 1
        gid = "CONF-%02d" % conf_no
        ids = [cands[i]["id"] for i in idxs]
        for i in idxs:
            c = cands[i]
            c["conflict"] = True
            c["conflict_group"] = gid
            c["conflicts_with"] = [x for x in ids if x != c["id"]]
            note = ("存在并列冲突候选，须按各自对象/条件/来源分别对照，不擅自择一" if len(ids) > 1
                    else "来源标记存在互斥规则，须并列核对冲突来源，不擅自择一")
            c["missing_evidence"] = _dedup_strs(c["missing_evidence"] + [note])

    for c in cands:
        for k in ("_kind", "_conflict_hint", "_expected_norm", "_dedupe"):
            c.pop(k, None)
    return cands


def discover_relations(facts):
    """E1-02 业务关系发现：按六类来源收集关系候选并保留来源，防止遗失或冒充实证。

    输出全部是待确认候选（`verified_dependency=False`）：通用词表方向单列在
    `generic_reminders`，不当作已验证的真实依赖；没有来源的关系不生成。

    可选增量字段（保持旧调用兼容）：
    - `source_refs`：脱敏后的来源引用（如本地 KB 路径/文档 ID），只作定位，不等于已验证；
    - `hypothesis`：由知识或观察提出的待验证假设，非事实、非断言；
    - `condition`/`role`/`terminal`：显式给出的适用范围。显式范围与既有"尚待确认"提示分离：
      同一 对象+操作+入口+可核对结果 下，显式条件/角色/终端不同则各自成条，不互相覆盖确认状态；
      未给显式范围的旧输入沿用原四元组去重。同一范围多来源合并引用与依据；若既有已确认来源
      又有未确认来源，保留冲突标记且不升级为 confirmed。KB 适配默认 confirmed=false。
    """
    facts = facts if isinstance(facts, dict) else {}
    relations, index = [], {}
    provided = []
    confirm_flags = {}

    def _refs(value):
        if value in (None, "", [], {}):
            return []
        vals = value if isinstance(value, (list, tuple)) else [value]
        out = []
        for v in vals:
            s = str(v or "").strip()
            if s and s not in out:
                out.append(s)
        return out

    def _scope(item):
        if not isinstance(item, dict):
            return None
        sc = {}
        for k in ("condition", "role", "terminal"):
            v = item.get(k)
            if v not in (None, "") and str(v).strip():
                sc[k] = str(v).strip()
        return sc or None

    def add(source, obj, action="", entry="", condition="", checkable="",
            basis="", confirmed=False, relation=None, explicit_scope=None,
            source_refs=None, hypothesis=None, applicability_hint=None, source_label=None):
        obj = str(obj or "").strip()
        if not obj:
            return None
        action = str(action or "").strip()
        entry = str(entry or "").strip()
        condition = str(condition or "").strip() or "本次需求确认该关系适用时"
        checkable = str(checkable or "").strip() or f"在「{entry or '相关入口'}」核对「{obj}」的实际结果"
        sc = {k: str(v).strip() for k, v in (explicit_scope or {}).items()
              if v not in (None, "") and str(v).strip()}
        # 只有显式给出的范围进入分组键；旧输入无显式范围时仍是原四元组去重
        if sc:
            key = (obj, action, entry, checkable, tuple(sorted(sc.items())))
        else:
            key = (obj, action, entry, checkable)
        row = index.get(key)
        if row is None:
            row = {
                "id": f"REL-{len(relations) + 1:02d}", "object": obj,
                "relation": relation or _relation_text(obj, action, entry),
                "action": action, "entry": entry, "condition": condition,
                "condition_source": "explicit" if "condition" in sc else "default_hint",
                "given_condition": sc.get("condition"),
                "scope": sc,
                "applicability_hint": applicability_hint,
                "checkable_result": checkable, "sources": [], "source_labels": [],
                "basis": [], "source_refs": [], "hypothesis": None, "hypotheses": [],
                "confirmation_states": {}, "applicability": "to_confirm",
                "verified_dependency": False, "confirmation_conflict": False,
                "note": "待按本次产品能力确认是否适用；不是已验证依赖，也不是缺陷结论",
            }
            relations.append(row)
            index[key] = row
        if source not in row["sources"]:
            row["sources"].append(source)
            row["source_labels"].append(source_label or RELATION_SOURCES[source])
        text = str(basis or "").strip()
        if text and text not in row["basis"]:
            row["basis"].append(text)
        for r in _refs(source_refs):
            if r not in row["source_refs"]:
                row["source_refs"].append(r)
        hyp = str(hypothesis or "").strip()
        if hyp:
            if hyp not in row["hypotheses"]:
                row["hypotheses"].append(hyp)
            if row["hypothesis"] is None:
                row["hypothesis"] = hyp
        state = "confirmed" if confirmed else "to_confirm"
        prev = row["confirmation_states"].get(source)
        row["confirmation_states"][source] = (
            "conflict" if prev and prev != state else state)
        flag = confirm_flags.setdefault(row["id"], {"confirmed": False, "unconfirmed": False})
        flag["confirmed" if confirmed else "unconfirmed"] = True
        if applicability_hint is not None and row["applicability_hint"] is None:
            row["applicability_hint"] = applicability_hint
        return row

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
            basis="当前需求：" + str(req.get("basis") or req.get("text") or "")[:160],
            explicit_scope=_scope(req), source_refs=req.get("source_refs"),
            hypothesis=req.get("hypothesis"))
    elif isinstance(req, list):
        row_items = each("requirement", req)
        for item in row_items:
            if isinstance(item, str):
                add("requirement", item, basis="当前需求条目：" + item[:160])
            elif isinstance(item, dict):
                add("requirement", item.get("object"), action=item.get("action"),
                    entry=item.get("entry", ""), condition=item.get("condition", ""),
                    checkable=item.get("checkable_result", ""),
                    basis="当前需求：" + str(item.get("basis") or item.get("text") or "")[:160],
                    explicit_scope=_scope(item), source_refs=item.get("source_refs"),
                    hypothesis=item.get("hypothesis"))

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
                basis="实际页面入口：" + str(entry or obj),
                explicit_scope=_scope(item), source_refs=item.get("source_refs"),
                hypothesis=item.get("hypothesis"))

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
                         if item.get("before") is not None or item.get("after") is not None else ""),
                explicit_scope=_scope(item), source_refs=item.get("source_refs"),
                hypothesis=item.get("hypothesis"))

    # 4) 已确认的产品知识（未确认的仍记为待确认）
    # KB 适配默认 confirmed=false；只有显式 confirmed=True 且带 evidence 才保留旧确认语义，
    # 路径/匹配成功/流程审批态/来源引用都不自动升级为已确认或已验证依赖。
    for item in each("product_knowledge", facts.get("product_knowledge")):
        if not isinstance(item, dict):
            continue
        obj = item.get("object") or item.get("title") or item.get("name")
        entries = item.get("entries") or ([item.get("entry")] if item.get("entry") else [])
        surface = str(item.get("surface") or item.get("key_paths") or "").strip()
        confirmed = bool(item.get("confirmed") is True and str(item.get("evidence") or "").strip())
        action = item.get("action") or "相关业务面"
        explicit_cond = str(item.get("condition") or "").strip()
        scope = _scope(item)
        # 实际给出的适用条件（explicit_cond）与默认提示分离：默认提示只写 condition/applicability_hint，
        # 不进入分组键，也不冒充适用条件。
        cond_text = explicit_cond or ("该产品知识已确认适用于本次需求" if confirmed else "该产品知识尚待确认是否适用")
        hint = None if confirmed else "该产品知识尚待确认是否适用：适用条件未核实前只作线索，不作断言依据"
        refs = item.get("source_refs")
        hyp = item.get("hypothesis")
        if not entries:
            _r = add("product_knowledge", obj, action=action, entry="",
                     condition=cond_text,
                     checkable=item.get("checkable_result") or ("核对「" + str(obj) + "」在本次需求中的实际表现"),
                     basis="产品知识：" + str(obj) + ("（" + surface[:120] + "）" if surface else "")
                           + ("；已确认依据：" + str(item.get("evidence")) if confirmed else "；未提供已确认依据"),
                     confirmed=confirmed, explicit_scope=scope, source_refs=refs,
                     hypothesis=hyp, applicability_hint=hint, source_label=item.get("source_label"))
            _merge_item_extras(_r, item)
        for entry in entries:
            _r = add("product_knowledge", obj, action=action, entry=entry,
                     condition=cond_text,
                     checkable=item.get("checkable_result") or ("核对「" + str(obj) + "」在「" + str(entry) + "」的实际表现"),
                     basis="产品知识：" + str(obj) + " → " + str(entry)
                           + ("；已确认依据：" + str(item.get("evidence")) if confirmed else "；未提供已确认依据"),
                     confirmed=confirmed, explicit_scope=scope, source_refs=refs,
                     hypothesis=hyp, applicability_hint=hint, source_label=item.get("source_label"))
            _merge_item_extras(_r, item)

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
            _r = add("historical_defects", obj, action=item.get("action", "历史缺陷模式提示"),
                entry=item.get("entry", "相关入口"),
                condition=item.get("condition") or "该历史模式可能适用于本次变更范围时",
                checkable=item.get("checkable_result") or
                "核对本次是否出现同类失效表现（需本次证据，不沿用历史结论）",
                basis="历史缺陷模式：" + str(pattern or obj)
                      + ("；入口：" + str(item.get("entry")) if item.get("entry") else ""),
                explicit_scope=_scope(item), source_refs=item.get("source_refs"),
                hypothesis=item.get("hypothesis"))
            _merge_item_extras(_r, item)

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
                      + ("（入口：" + str(entry) + "）" if entry else ""),
                explicit_scope=_scope(item), source_refs=item.get("source_refs"),
                hypothesis=item.get("hypothesis"))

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

    # 确认状态收口：同一分组内既有已确认来源又有未确认来源时保留冲突，不压成已确认
    for row in relations:
        fl = confirm_flags.get(row["id"], {})
        if fl.get("confirmed") and fl.get("unconfirmed"):
            row["applicability"] = "to_confirm"
            row["status"] = "candidate"
            row["confirmation_conflict"] = True
            row["note"] = ("同一对象/操作/入口/可核对结果与显式范围下既有已确认来源又有未确认来源；"
                           "保留双方意见，不合并为已确认，需按本次需求核实")
        elif fl.get("confirmed"):
            row["applicability"] = "confirmed"
            row["status"] = "confirmed_product_knowledge"
            row["confirmation_conflict"] = False
        else:
            row["applicability"] = "to_confirm"
            row["status"] = row.get("status") or "candidate"
            row["confirmation_conflict"] = False
        if row.get("given_condition") is None:
            row["given_condition"] = row.get("scope", {}).get("condition")
        if row.get("applicability_hint") is None and row["applicability"] != "confirmed":
            row["applicability_hint"] = "适用条件未给出或尚待确认；需按本次需求核实，不作为已验证依赖"

    guard_list = facts.get("guardrails") or []
    if isinstance(guard_list, dict):
        guard_list = [guard_list]
    for g in guard_list:
        if not isinstance(g, dict) or g.get("rule_status") == "excluded":
            continue
        gid = str(g.get("record_id") or g.get("id") or "")
        for row in relations:
            reason, blocked = _guardrail_match_for_relation(g, row)
            if not reason:
                continue
            eg = {
                "guardrail_id": gid or None, "guard_action": g.get("guard_action"),
                "blocks_dependency": bool(g.get("blocks_dependency")),
                "must_not_assert": bool(g.get("must_not_assert")),
                "match_reason": reason, "claim": str(g.get("claim") or "")[:200],
            }
            lst = row.setdefault("guardrail_constraints", [])
            if eg not in lst:
                lst.append(eg)
            if blocked:
                row["assertion_blocked_by_guardrail"] = True

    used = {}
    for row in relations:
        for source in row["sources"]:
            used[source] = used.get(source, 0) + 1
    missing = [{"source": source, "label": label, "reason": "未提供该来源信息"}
               for source, label in RELATION_SOURCES.items() if source not in provided]
    invariants = derive_candidate_invariants(facts)
    for inv in invariants:
        inv_entries = set(inv.get("entries") or ([inv.get("entry")] if inv.get("entry") else []))
        rid_list = []
        for row in relations:
            if row.get("object") != inv.get("object"):
                continue
            if inv.get("action") and row.get("action"):
                same_action = (inv["action"] == row["action"] or inv["action"] in row["action"]
                               or row["action"] in inv["action"])
            else:
                same_action = True
            same_entry = (not row.get("entry") or not inv_entries or row.get("entry") in inv_entries
                          or inv.get("entry") == row.get("entry"))
            if same_action or same_entry:
                rid_list.append(row["id"])
        if rid_list:
            inv["related_relation_ids"] = rid_list
    out = {
        "schema": _RELATIONS_SCHEMA, "tool_version": TOOL_VERSION,
        "relations": relations, "count": len(relations),
        "source_coverage": {source: {"label": label, "provided": source in provided,
                                     "relation_count": used.get(source, 0)}
                            for source, label in RELATION_SOURCES.items()},
        "sources_missing": missing, "generic_reminders": generic,
        "generic_reminder_count": len(generic),
        "candidate_invariants": invariants,
        "candidate_invariant_count": len(invariants),
        "limits": ("全部关系为带来源的待确认候选，不是已验证依赖或缺陷结论；"
                   "通用词表方向单列于 generic_reminders 且 verified_dependency=false；"
                   "没有来源的关系不生成；缺来源按 sources_missing 披露；"
                   "candidate_invariants 由显式联系派生，全部未实测（verified_dependency=false），"
                   "无足够依据不输出，冲突并列且不跨角色/条件拼接。"),
    }
    if guard_list:
        out["guardrails_considered"] = sum(1 for g in guard_list if isinstance(g, dict) and g.get("rule_status") != "excluded")
        out["assertion_blocked_relation_ids"] = [r["id"] for r in relations if r.get("assertion_blocked_by_guardrail")]
    return out


# LH-KB-09 P0-1：两类查询信号白名单。键存在才输出（缺失≠空≠false≠unknown，禁止真值过滤丢 false）。
_KB_SIGNAL_FIELDS = ("relation_type", "unknowns", "omitted_conditions", "distinct_from",
                     "related_actions", "verified_on_site", "observed_result", "exceptions")

# LH-REASON-11 §3：可选知识增强的边界。核心不依赖知识库；增强不可用时保留简短诊断并继续原生推理。
import re as _re


class KbUnavailableError(ValueError):
    """知识增强在本次调用不可用（未配置/显式禁用/超时/协议不符等），携带可诊断代码。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


_ABS_PATH_RE = _re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s'\"<>|]+")


def _sanitize_diag(text, limit=160):
    """诊断摘要脱敏：抹去本机绝对路径与过长细节，不泄漏路径/原文/凭据。"""
    s = _ABS_PATH_RE.sub("<path>", str(text or ""))
    s = " ".join(s.split())
    return s[:limit]


def _backlink_summary_item(b):
    """把一条反链归一化为可溯源条目（兼容两套公开键）。

    新版公开键：rule_id/rule_ref/title/rule_status/references_summary/
    raw_source_backlinks/independent_raw_source_count/advisory；
    旧版/其它来源键：source/id/rel_path。
    纪律：优先真 rule_ref/rule_id；不伪造 rel_path（仅原样存在才保留）；
    无任何可识别标识的条目返回 None，不作为有效引用输出；反链只是溯源索引，不计入关系。
    """
    if not isinstance(b, dict):
        return None
    ident = b.get("rule_ref") or b.get("rule_id") or b.get("id") or b.get("source")
    if ident in (None, "", [], {}):
        return None
    item = {"ref": str(ident)}
    for k in ("id", "source", "rule_id", "title", "rule_status", "advisory"):
        v = b.get(k)
        if v not in (None, "", [], {}):
            item[k] = v
    if b.get("rel_path") not in (None, ""):  # 仅原样保留，绝不补造
        item["rel_path"] = b["rel_path"]
    rs = b.get("references_summary")
    if isinstance(rs, list) and rs:
        item["references_summary"] = rs[:5]
    rsb = b.get("raw_source_backlinks")
    if isinstance(rsb, list):
        item["raw_source_backlinks_count"] = len(rsb)
    if b.get("independent_raw_source_count") is not None:
        item["independent_raw_source_count"] = b["independent_raw_source_count"]
    return item


def build_backlink_summary(backlinks):
    """结果级反链摘要：公布可识别提取总数、未识别数，空样本不输出为有效引用。"""
    raw = backlinks if isinstance(backlinks, list) else []
    items = [x for x in (_backlink_summary_item(b) for b in raw) if x is not None]
    summary = {
        "count": len(raw),
        "identified_count": len(items),
        "unidentified_count": len(raw) - len(items),
        "note": "规则反链是溯源反向索引，不是关系候选，不计入 relations；仅作回查线索，无结果不能排除风险",
        "sample": items[:5],
    }
    return summary



def _str_list(value):
    """把可选列表字段归一为字符串列表：列表/元组逐项；字符串按单条；其它类型忽略（不逐字符拆、不臆造）。"""
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value if x not in (None, "")]
    if isinstance(value, str):
        return [value]
    return []


def _is_scalar_id(value):
    """记录/排除标识只应是标量（字符串或数字）；None 表示未提供，bool 不算标识。"""
    return value is None or (isinstance(value, (str, int, float)) and not isinstance(value, bool))


def _dedup_key(value):
    """去重/集合键：标量保持原值；非标量退化为可哈希的结构指纹（不因直接调用方传入畸形值抛 TypeError）。"""
    try:
        hash(value)
        return ("v", value)
    except TypeError:
        return ("s", json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def _as_list(value):
    """把声明应为数组的可选字段转为 list；非数组按空处理（边界校验负责整份拒收，直接调用不崩溃）。"""
    return list(value) if isinstance(value, (list, tuple)) else []


def _item_source_states(it):
    """记录级来源状态并集：item.source_states（引擎公开字段）∪ evidence[].source_state。
    仅保留非 None/非 unchanged 的变化态，供“须先回读原文”提示与信号 source_states 使用。"""
    states = set()
    for v in (it.get("source_states") if isinstance(it.get("source_states"), (list, tuple)) else []):
        if v not in (None, "unchanged"):
            states.add(str(v))
    for e in (it.get("evidence") or []):
        if isinstance(e, dict) and e.get("source_state") not in (None, "unchanged"):
            states.add(str(e.get("source_state")))
    return sorted(states)


def _knowledge_signal(it):
    """把一条知识记录的发现/冲突信号压成可归属元素：每元素对应一条真实记录。

    保留：记录标识、kind/basis_type、适用性、作用域、来源锚点及状态（evidence 变化摘要）、
    六字段（键存在才带，false/空列表/unknown 原样保留）。反例/正常对照/区分验证/关系端点
    已在 pk 行级映射，此处不复制（已有字段复用）。confirmed/verified_on_site 只说明来源状态，
    不是本次结论；本函数不产生任何确认升级。
    """
    if not isinstance(it, dict):
        return None
    sig = {
        "record_id": it.get("id"),
        "kind": it.get("kind"),
        "basis_type": it.get("basis_type"),
        "applicability": it.get("applicability"),
        "scope": dict(it.get("scope") or {}),
        "source_refs": list(it.get("source_refs") or []),
    }
    claim = str(it.get("claim") or "").strip()
    if claim:
        # 真实记录原文（不截断改写）：同关系行多信号共存时提供可区分内容，无 id/锚点记录的唯一可辨依据
        sig["claim"] = claim
    states = _item_source_states(it)
    if states:
        sig["source_states"] = states
    if it.get("module") not in (None, ""):
        sig["module"] = it.get("module")
    for f in _KB_SIGNAL_FIELDS:
        if f in it:
            sig[f] = it[f]
    return sig


def product_knowledge_from_related(envelope, max_items=12):
    """把共享引擎 related 输出映射为 discover_relations 输入（product_knowledge 与 historical_defects 分流）。

    纪律：
    - confirmed 恒为 False，标签显式写“知识库增强候选（未确认）”，不冒用“已确认的产品知识”标签；
    - rule_status=excluded 只进 meta['excluded']（也兼容 related 顶层 excluded 列表），不产生正向候选与 guardrail；
    - blocks_dependency/must_not_assert 只进 meta['action_guardrails']，不当作正向业务关系混入 pk，
      由 discover_from_related 标注到受影响关系行的 guardrail_constraints/assertion_blocked_by_guardrail；
    - kind=counterexample（无阻断标记）只进 meta['counterexamples'] 作反例素材，不转成正向产品规则；
    - 仅 confirmed_in_source_dataset=true 且源未变化的 failure_pattern 转 meta['historical_defects']（风险提示）；
      未确认或源已变的失效模式单列 meta['unconfirmed_failure_patterns']，不冒充产品规则。
    - LH-KB-09：正向候选每条挂 knowledge_signals[]（每元素对应一条知识记录，见 _knowledge_signal）；
      超出 max_items / 形状非法的未映射记录进 meta['unmapped_records']（标识+原因），不静默消失。
    """
    env_obj = envelope or {}
    meta = {
        "related_status": env_obj.get("status"),
        "dataset_id": env_obj.get("dataset_id"),
        "generation": env_obj.get("generation"),
        "truncated": env_obj.get("truncated"),  # 缺失保持 None，不解释为 False
        "excluded": [], "source_changed_items": [], "held_note": _str_list(env_obj.get("warnings")),
        "action_guardrails": [], "historical_defects": [], "unconfirmed_failure_patterns": [],
        "counterexamples": [], "unmapped_records": [],
    }
    seen_ex = set()
    for ex in env_obj.get("excluded") or []:
        if isinstance(ex, dict):
            ex_key = _dedup_key(ex.get("id"))
            if ex_key not in seen_ex:
                seen_ex.add(ex_key)
                meta["excluded"].append({"id": ex.get("id"), "exclusion_reason": ex.get("exclusion_reason")})
    out = []
    _items = [x for x in (env_obj.get("items") or [])]
    for _idx, it in enumerate(_items):
        if not isinstance(it, dict):
            if it is not None:
                meta["unmapped_records"].append({"record_id": None, "reason": "条目非对象形状，无法归属"})
            continue
        if it.get("rule_status") == "excluded":
            ex_key = _dedup_key(it.get("id"))
            if ex_key not in seen_ex:
                seen_ex.add(ex_key)
                meta["excluded"].append({"id": it.get("id"), "exclusion_reason": it.get("exclusion_reason")})
            continue
        if it.get("blocks_dependency") or it.get("must_not_assert") or it.get("guard_action"):
            meta["action_guardrails"].append({
                "record_id": it.get("id"), "object": it.get("object"), "action": it.get("action"),
                "guard_action": it.get("guard_action") or "must_not_assert",
                "blocks_dependency": bool(it.get("blocks_dependency")),
                "must_not_assert": bool(it.get("must_not_assert")),
                "entry": it.get("entry"), "claim": it.get("claim"),
                "target_objects": _as_list(it.get("target_objects")),
                "target_aliases": _as_list(it.get("target_aliases")),
                "forbidden_claim_terms": _as_list(it.get("forbidden_claim_terms")),
                "source_refs": list(it.get("source_refs") or []),
            })
            continue
        sc = dict(it.get("scope") or {})
        changed_states = _item_source_states(it)
        cond_parts = [f"{k}={v}" for k, v in sorted(sc.items()) if v not in (None, "")]
        if it.get("applicability"):
            cond_parts.append("applicability=" + str(it.get("applicability")))
        if changed_states:
            meta["source_changed_items"].append({"id": it.get("id"), "source_states": changed_states})
            cond_parts.append("原文指纹/锚点已变化(" + ",".join(changed_states) + ")，须先 read 回读最新原文")
        if it.get("human_reviews"):
            cond_parts.append("含本机人工复核意见（仍需核对适用条件）")
        condition = "；".join(cond_parts) or "适用条件待按本次需求核对"
        claim = str(it.get("claim") or "").strip()
        disc = str(it.get("discriminating_check") or "").strip()
        kind = str(it.get("kind") or "relation")
        basis_type = str(it.get("basis_type") or "inferred")
        obj_val = it.get("object") or it.get("term") or ""
        if not isinstance(obj_val, str):
            obj_val = str(obj_val)

        if kind == "counterexample":
            # 反例是用于证伪正向直觉的检验素材，绝不能转成一条正向 product_knowledge 规则
            meta["counterexamples"].append({
                "record_id": it.get("id"), "object": obj_val, "action": it.get("action") or "反例核对",
                "entry": it.get("entry") or "", "condition": condition,
                "expected": claim,
                "checkable_result": it.get("checkable_result") or disc or "按反例条件构造数据并回读核对实际结果",
                "basis_type": basis_type, "source_refs": list(it.get("source_refs") or []),
            })
            continue

        if kind == "failure_pattern":
            is_confirmed_case = (
                basis_type == "confirmed_defect"
                and (it.get("confirmed_in_source_dataset") is True or it.get("origin") == "imported_confirmed_defect")
                and not changed_states and not it.get("migration_hold")
            )
            fp_row = {
                "object": obj_val or "历史失效模式",
                "pattern": claim,
                "action": it.get("action") or "历史缺陷模式提示",
                "entry": it.get("entry") or "相关入口",
                "condition": condition + "；历史缺陷模式仅作风险回归提示，不作为本次已发生缺陷结论",
                "checkable_result": it.get("checkable_result") or disc or "核对本次是否出现同类失效表现（需本次证据）",
                "source_refs": list(it.get("source_refs") or []),
                "hypothesis": claim + ("；最有区分度一步验证：" + disc if disc else ""),
            }
            if is_confirmed_case:
                meta["historical_defects"].append(fp_row)
            else:
                meta["unconfirmed_failure_patterns"].append({"id": it.get("id"), "reason": "未达确认条件或源已变化，不进 historical_defects", "object": obj_val})
            continue

        hyp_text = f"[增强候选 {kind}/{basis_type}] {claim}"
        if it.get("exclusion_reason"):
            hyp_text += "；排除理由：" + str(it.get("exclusion_reason"))
        if disc:
            hyp_text += "；最有区分度一步验证：" + disc
        pk = {
            "object": obj_val,
            "action": it.get("action") or "相关业务操作",
            "entry": it.get("entry") or "",
            "condition": condition,
            "checkable_result": it.get("checkable_result") or disc or "回读 source_refs 原文核对本次适用条件",
            "hypothesis": hyp_text,
            "source_refs": list(it.get("source_refs") or []),
            "confirmed": False,
            "source_label": "知识库增强候选（未确认）",
        }
        if sc.get("role") not in (None, ""):
            pk["role"] = str(sc["role"])
        if sc.get("platform") not in (None, ""):
            pk["terminal"] = str(sc["platform"])
        if it.get("module") not in (None, ""):
            pk["module"] = it.get("module")
        if it.get("counterexamples"):
            pk["counterexamples"] = [dict(x) for x in it.get("counterexamples") if isinstance(x, dict)]
        if it.get("normal_controls"):
            pk["normal_controls"] = [dict(x) for x in it.get("normal_controls") if isinstance(x, dict)]
        _dcs = []
        if it.get("discriminating_check"):
            _dcs.append(str(it["discriminating_check"]))
        for _x in _as_list(it.get("discriminating_checks")):
            if _x and str(_x) not in _dcs:
                _dcs.append(str(_x))
        if _dcs:
            pk["discriminating_checks"] = _dcs
        _entries = []
        for _x in ([it.get("entry")] if it.get("entry") else []) + _as_list(it.get("read_entries")):
            if _x and str(_x) not in _entries:
                _entries.append(str(_x))
        _rel_ent = [x for x in _entries if x != pk["entry"]]
        if _rel_ent:
            pk["related_entries"] = _rel_ent
        sig = _knowledge_signal(it)
        if sig is not None:
            pk["knowledge_signals"] = [sig]
        out.append(pk)
        if len(out) >= max_items:
            # 超限未映射记录不静默消失：记录标识与原因（截断由结果级 truncated 汇总）
            for rest_it in _items[_idx + 1:]:
                if isinstance(rest_it, dict):
                    meta["unmapped_records"].append({
                        "record_id": rest_it.get("id"),
                        "reason": f"超出 max_items={max_items} 截断，未参与本次候选",
                    })
            break
    return out, meta


_KB_OK_STATUSES = ("ok", "partial")
_KB_UNAVAILABLE_STATUSES = ("unavailable", "not_built")
_KB_KNOWN_STATUSES = _KB_OK_STATUSES + ("no_match",) + _KB_UNAVAILABLE_STATUSES


def _validate_related_envelope(env_obj, object_q=None, action=None, entry=None, module=None,
                               project=None, returncode=None):
    """LH-FIX-12 统一响应采纳边界：外调（带 returncode）与直接注入（returncode=None）共用同一结构/状态语义。

    纪律：
    - 非零退出：仅“协议内不可用状态（unavailable/not_built）+ kb-query/1”按合法不可用保留原因且不采纳任何业务项；
      其余非零（带成功载荷、error、未知状态、畸形）一律拒收（nonzero_exit），不得当成功知识。
    - status：ok/partial 经结构校验后可用；no_match 必须零项（带项=自相矛盾拒收）；unavailable/not_built 剥离全部业务载荷；
      error/未知/缺失=拒收（invalid_status）。
    - 结构：影响排除/适用性/信号的结构字段类型错误（items 非数组或含非对象、item.id / excluded[].id 非标量、excluded、
      scope、evidence、source_refs/source_states/信号列表字段、护栏与读取列表字段（target_objects/target_aliases/
      forbidden_claim_terms/read_entries/discriminating_checks）、counterexamples/normal_controls、rule_backlinks）
      =整份拒收（malformed_envelope）；纯展示字段（warnings、标题文本等）容忍或丢弃。
    - 错命令/回显冲突（object/action/entry/module/project 显式不一致）拒收；未回显字段不宣称已验证；项目名≠数据集名不比较。
    返回可消费的浅拷贝（不可用/空命中状态剥离业务载荷）。
    """
    if not isinstance(env_obj, dict):
        raise KbUnavailableError("protocol_mismatch", "共享引擎 related 返回非对象结构")
    status = env_obj.get("status")
    if returncode is not None and returncode != 0:
        legal_unavailable = (env_obj.get("schema") in (None, "", "kb-query/1")
                             and status in _KB_UNAVAILABLE_STATUSES)
        if not legal_unavailable:
            raise KbUnavailableError(
                "nonzero_exit", "共享引擎 related 非零退出（rc=%s, status=%s），拒绝采纳任何业务载荷"
                % (returncode, _sanitize_diag("missing" if status is None else status, 30)))
    schema = env_obj.get("schema")
    if schema not in (None, "") and schema != "kb-query/1":
        raise KbUnavailableError("protocol_mismatch", "共享引擎 related 协议非 kb-query/1")
    cmd = env_obj.get("command")
    if cmd not in (None, "") and cmd != "related":
        raise KbUnavailableError("wrong_command", "共享引擎返回了其他命令的结果（command=%s），拒绝采用"
                                 % _sanitize_diag(cmd, 40))
    if status not in _KB_KNOWN_STATUSES:
        raise KbUnavailableError("invalid_status", "共享引擎 related 状态不可采纳（status=%s），拒绝采用"
                                 % _sanitize_diag("missing" if status is None else status, 40))
    q = env_obj.get("query")
    if q is not None and not isinstance(q, dict):
        raise KbUnavailableError("malformed_envelope", "query 回显非对象，疑似畸形返回")
    if isinstance(q, dict):
        if object_q is not None and q.get("object") not in (None, ""):
            if str(q.get("object")).strip() != str(object_q).strip():
                raise KbUnavailableError("wrong_binding", "共享引擎返回的查询对象与请求不一致，疑似错项目/错绑定响应，拒绝采用")
        if action and q.get("action") not in (None, "") and str(q.get("action")).strip() != str(action).strip():
            raise KbUnavailableError("wrong_binding", "共享引擎返回的查询动作与请求不一致，疑似错绑定响应，拒绝采用")
        if entry and q.get("entry") not in (None, "") and str(q.get("entry")).strip() != str(entry).strip():
            raise KbUnavailableError("wrong_binding", "共享引擎返回的查询入口与请求不一致，拒绝采用")
        if module and q.get("module") not in (None, "") and str(q.get("module")).strip() != str(module).strip():
            raise KbUnavailableError("wrong_binding", "共享引擎返回的查询模块与请求不一致，拒绝采用")
    if project and env_obj.get("project") not in (None, "") and str(env_obj.get("project")) != str(project):
        raise KbUnavailableError("wrong_binding", "共享引擎返回的项目与请求不一致，拒绝采用")
    for list_key in ("excluded", "items", "rule_backlinks"):
        v = env_obj.get(list_key)
        if v is not None and not isinstance(v, list):
            raise KbUnavailableError("malformed_envelope", "共享引擎 related 的 %s 非数组，疑似畸形返回" % list_key)
    for ex in (env_obj.get("excluded") or []):
        if not isinstance(ex, dict):
            raise KbUnavailableError("malformed_envelope", "excluded 含非对象元素，疑似畸形返回")
        if not _is_scalar_id(ex.get("id")):
            raise KbUnavailableError("malformed_envelope", "excluded[].id 非标量标识，疑似畸形返回")
    items = env_obj.get("items") if isinstance(env_obj.get("items"), list) else []
    if status == "no_match" and items:
        raise KbUnavailableError("contradictory_response", "no_match 状态却携带业务项，自相矛盾，拒绝采用")
    out = dict(env_obj)
    if status in _KB_UNAVAILABLE_STATUSES:
        # 不可用：不采纳任何业务载荷（排除/反例/历史/反链/护栏），仅保留状态、警告、指标与诊断
        out["items"] = []
        out["excluded"] = []
        out["rule_backlinks"] = []
        return out
    if status == "no_match":
        out["items"] = []
        return out
    signal_list_fields = ("omitted_conditions", "distinct_from", "related_actions", "unknowns",
                          "exceptions", "source_refs", "source_states")
    guard_list_fields = ("target_objects", "target_aliases", "forbidden_claim_terms",
                         "read_entries", "discriminating_checks")
    for it in items:
        if not isinstance(it, dict):
            raise KbUnavailableError("malformed_envelope", "items 含非对象元素，疑似畸形返回")
        if not _is_scalar_id(it.get("id")):
            raise KbUnavailableError("malformed_envelope", "item.id 非标量标识，疑似畸形返回")
        scope = it.get("scope")
        if scope is not None and not isinstance(scope, dict):
            raise KbUnavailableError("malformed_envelope", "item.scope 非对象，疑似畸形返回")
        ev = it.get("evidence")
        if ev is not None and (not isinstance(ev, list) or any(not isinstance(e, dict) for e in ev)):
            raise KbUnavailableError("malformed_envelope", "item.evidence 结构异常，疑似畸形返回")
        for f in signal_list_fields:
            fv = it.get(f)
            if fv is not None and fv is not False and not isinstance(fv, (list, tuple)):
                raise KbUnavailableError("malformed_envelope", "item.%s 非数组，疑似畸形返回" % f)
        for f in guard_list_fields:
            fv = it.get(f)
            if fv is not None and not isinstance(fv, (list, tuple)):
                raise KbUnavailableError("malformed_envelope", "item.%s 非数组，疑似畸形返回" % f)
        for f in ("counterexamples", "normal_controls"):
            fv = it.get(f)
            if fv is not None and (not isinstance(fv, list) or any(not isinstance(x, dict) for x in fv)):
                raise KbUnavailableError("malformed_envelope", "item.%s 结构异常，疑似畸形返回" % f)
    return out


def related_from_engine(object_q, kb_root=None, action=None, entry=None, limit=8, home=None, project=None,
                        module=None, disabled=False):
    """通过本机 H/kb.py 只读子进程取 related；不联网、不发接口请求、不导入 R 内核。

    LH-FIX-12 纪律（取消任何跨调用/跨任务缓存）：
    - 每次调用都按“当次配置快照”查询；同一决策步骤复用请一次取回 envelope 传入，不再进程内缓存；
    - `disabled=True`：单次显式关闭，优先于任何环境变量与注入；不探测目录、不启子进程；
    - 未配置/路径无效/范围缺失：KbUnavailableError（ValueError 子类，兼容旧调用）；
    - 有限超时（60s），不换库、不循环重试；退出码/协议/命令/回显/结构统一交 `_validate_related_envelope` 判定；
    - 诊断脱敏，不泄漏本机路径/原文/凭据。
    """
    import subprocess
    if disabled:
        raise KbUnavailableError("disabled", "知识增强在本次调用已显式关闭，不探测知识库，按原生推理继续")
    raw_home = str(home if home is not None else (os.environ.get("QA_KB_HOME") or "")).strip()
    if not raw_home:
        raise KbUnavailableError("not_configured", "未配置有效 QA_KB_HOME 或 --home，无法读取共享增强引擎")
    h = Path(raw_home).resolve()
    if not (h / "kb.py").is_file():
        raise KbUnavailableError("not_configured", "未配置有效 QA_KB_HOME 或 --home，无法读取共享增强引擎")
    if not kb_root and not project and not (os.environ.get("KB_PATH") or "").strip():
        raise KbUnavailableError("no_kb_scope", "需显式给 --kb/KB_PATH 或 --project，禁止隐式查其它项目专属库")
    argv = [str(h / "kb.py"), "related", "--object", str(object_q), "--limit", str(int(limit))]
    if action:
        argv += ["--action", str(action)]
    if entry:
        argv += ["--entry", str(entry)]
    if module:
        argv += ["--module", str(module)]
    if kb_root:
        argv += ["--kb", str(kb_root)]
    if project:
        argv += ["--project", str(project)]
    env = dict(os.environ)
    env["QA_KB_ENGINE_KERNEL"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        r = subprocess.run([sys.executable, "-B"] + argv, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise KbUnavailableError("timeout", "共享引擎 related 超时（60s），不重试、不换库，按原生推理继续") from exc
    except OSError as exc:
        raise KbUnavailableError("spawn_failed", "共享引擎无法启动：%s" % _sanitize_diag(exc)) from exc
    try:
        env_obj = json.loads(r.stdout)
    except ValueError as exc:
        raise KbUnavailableError("invalid_response", "共享引擎 related 未输出有效 JSON（rc=%d）：%s"
                                 % (r.returncode, _sanitize_diag(r.stderr))) from exc
    return _validate_related_envelope(env_obj, object_q=object_q, action=action, entry=entry,
                                      module=module, project=project, returncode=r.returncode)


def build_signal_digest(relations, meta, result=None):
    """确定性线索索引（LH-REASON-11 审核增量）：把知识信号按“该主动怀疑什么”归类。

    只做无损归并与定位：每类仅引用 record_id / 关联行 id / 原始字段值，不评分、不排序、不判 PASS/FAIL，
    不替代模型逐条判读（关系行 knowledge_signals[] 仍是明细）。空类别保留空数组，形状稳定便于模型核对。
    """
    conflicts, unverified, omitted, distinct, rel_actions, source_changed, exceptions = (
        [], [], [], [], [], [], [])
    for r in relations or []:
        rid_row = r.get("id")
        for s in r.get("knowledge_signals") or []:
            if not isinstance(s, dict):
                continue
            base = {"record_id": s.get("record_id"), "relation_row": rid_row}
            if s.get("relation_type") == "conflicts_with":
                conflicts.append(dict(base, claim=s.get("claim")))
            if s.get("verified_on_site") is False or s.get("unknowns"):
                unverified.append(dict(base, verified_on_site=s.get("verified_on_site"),
                                       unknowns=s.get("unknowns") or []))
            if s.get("omitted_conditions"):
                omitted.append(dict(base, omitted_conditions=s.get("omitted_conditions")))
            if s.get("distinct_from"):
                distinct.append(dict(base, distinct_from=s.get("distinct_from")))
            if s.get("related_actions"):
                rel_actions.append(dict(base, related_actions=s.get("related_actions")))
            if s.get("exceptions"):
                exceptions.append(dict(base, exceptions=s.get("exceptions")))
            st = s.get("source_states") or []
            if any(x not in (None, "unchanged") for x in st):
                source_changed.append(dict(base, source_states=st))
    meta = meta or {}
    return {
        "note": "确定性线索索引：仅指向需要主动怀疑/补证/对照/先回读的记录与条件，不评分、不判 PASS/FAIL，不替代逐条判读",
        "conflicts": conflicts,
        "unverified": unverified,
        "omitted_conditions": omitted,
        "distinct_from": distinct,
        "related_actions": rel_actions,
        "exceptions": exceptions,
        "source_changed": source_changed,
        "assertion_blocked_relation_ids": list((result or {}).get("assertion_blocked_relation_ids") or []),
        "guardrail_record_ids": [g.get("record_id") for g in (meta.get("action_guardrails") or [])
                                 if isinstance(g, dict)],
        "counterexample_record_ids": [c.get("record_id") for c in (meta.get("counterexamples") or [])
                                      if isinstance(c, dict)],
    }


def _native_fallback(facts, diag):
    """增强不可用/禁用：不伪造候选，仅按调用者原生 facts 做 discover_relations，返回诊断与稳定摘要形状。"""
    native = discover_relations(dict(facts or {}))
    native["kb_enrichment"] = dict(diag or {"status": "unavailable", "reason_code": "unavailable"},
                                   all_candidates_not_confirmed=True)
    native["kb_enrichment"].setdefault("note", "知识增强不可用只影响候选来源，不阻断原生推理与测试执行")
    native["kb_enrichment"].setdefault("signal_digest", build_signal_digest([], {}))
    return native


def discover_from_related(object_q, related_envelope=None, kb_root=None, action=None, entry=None,
                          home=None, facts=None, limit=8, module=None, optional=False, disabled=False):
    """related → product_knowledge → discover_relations 候选回放/探索适配（只返回既有 relations 结果+适配说明）。

    LH-FIX-12：
    - `disabled` 最先处理：不触碰注入/环境/子进程，直接原生 facts + 诊断（即使传了合法或畸形 envelope 也不采纳）；
    - 直接注入与外调共用同一 `_validate_related_envelope` 响应采纳边界；注入没有退出码，按“未验证进程”处理；
    - `optional=True` 只把已识别的外部输入异常（KbUnavailableError）转为诊断并继续原生；原生代码错误照常抛出；
    - 不修改调用者传入的原生 facts。
    """
    if disabled:
        return _native_fallback(facts, {"status": "unavailable", "related_status": "disabled",
                                        "reason_code": "disabled",
                                        "diagnostic": "知识增强在本次调用已显式关闭，不探测知识库，按原生推理继续"})
    diag = None
    try:
        if related_envelope is not None:
            env_obj = _validate_related_envelope(related_envelope, object_q=object_q, action=action,
                                                 entry=entry, module=module, returncode=None)
        else:
            env_obj = related_from_engine(object_q, kb_root=kb_root, action=action, entry=entry,
                                          limit=limit, home=home, module=module, disabled=False)
    except KbUnavailableError as exc:
        if not optional:
            raise
        env_obj = None
        code = getattr(exc, "code", "unavailable")
        diag = {"status": "unavailable", "related_status": code, "reason_code": code,
                "diagnostic": _sanitize_diag(exc)}
    if env_obj is None:
        return _native_fallback(facts, diag)
    pk, meta = product_knowledge_from_related(env_obj, max_items=limit * 2)
    merged_facts = dict(facts or {})
    base_pk = list(merged_facts.get("product_knowledge") or [])
    merged_facts["product_knowledge"] = base_pk + pk
    base_hd = list(merged_facts.get("historical_defects") or [])
    if base_hd or meta["historical_defects"]:
        merged_facts["historical_defects"] = base_hd + meta["historical_defects"]
    # 独立 kind=counterexample 项挂到对象相交的正向候选上（对象不相交时单列 kb_enrichment.counterexample_inputs 与下列清单）
    standalone_ce_used = []
    for ce in meta["counterexamples"]:
        co = str(ce.get("object") or "").strip()
        matched_any = False
        for pitem in pk:
            po = str(pitem.get("object") or "").strip()
            if co and po and (co in po or (len(po) >= 2 and po in co)):
                pitem.setdefault("counterexamples", []).append({
                    "condition": ce.get("condition") or "满足该候选触发条件时",
                    "expected": ce.get("expected"), "basis_type": ce.get("basis_type") or "inferred",
                    "source_note": "来自独立 counterexample 候选 " + str(ce.get("record_id")),
                })
                matched_any = True
        if matched_any:
            standalone_ce_used.append(ce.get("record_id"))
    base_g = list(merged_facts.get("guardrails") or [])
    merged_facts["guardrails"] = base_g + meta["action_guardrails"]
    result = discover_relations(merged_facts)
    backlinks = env_obj.get("rule_backlinks") or []
    result["kb_enrichment"] = {
        "status": env_obj.get("status"), "dataset_id": env_obj.get("dataset_id"),
        "generation": env_obj.get("generation"), "product_knowledge_inputs": len(pk),
        "historical_defect_inputs": len(meta["historical_defects"]),
        "excluded_by_rule_status": meta["excluded"], "source_changed_items": meta["source_changed_items"],
        "action_guardrails": meta["action_guardrails"],
        "unconfirmed_failure_patterns": meta["unconfirmed_failure_patterns"],
        "standalone_counterexamples": meta["counterexamples"],
        "standalone_counterexample_record_ids_matched": standalone_ce_used,
        "assertion_blocked_relation_ids": list(result.get("assertion_blocked_relation_ids") or []),
        "all_candidates_not_confirmed": True,
        # LH-KB-09/LH-REASON-11 结果级：截断（缺失不伪装 false）、未映射清单、反链摘要（兼容新旧公开键，
        # 反链只是溯源索引，不是业务关系，不进 relations）
        "truncated": meta.get("truncated"),
        "unmapped_records": meta["unmapped_records"],
        "rule_backlinks_summary": build_backlink_summary(backlinks),
        "warnings": meta.get("held_note") or [],
        "signal_digest": build_signal_digest(result.get("relations") or [], meta, result),
    }
    if env_obj.get("enrichment_state") is not None:
        result["kb_enrichment"]["enrichment_state"] = env_obj.get("enrichment_state")
    return result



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
    e_kb = sub.add_parser("relations-from-kb", help="调用共享引擎 related 并接入 discover_relations（全部候选、不确认）")
    e_kb.add_argument("--object", required=True)
    e_kb.add_argument("--action", default=None)
    e_kb.add_argument("--entry", default=None)
    e_kb.add_argument("--module", default=None, help="按模块过滤（如 M01；需记录带 module 字段，不是关系围栏）")
    e_kb.add_argument("--kb", default=None)
    e_kb.add_argument("--project", default=None)
    e_kb.add_argument("--home", default=None)
    e_kb.add_argument("--limit", type=int, default=8)
    e_kb.add_argument("--facts", default=None, help="可选：额外六类来源 facts JSON 文件（合并传入，不建台账）")
    e_kb.add_argument("--no-kb", dest="no_kb", action="store_true",
                      help="单次显式关闭知识增强：不探测目录、不启子进程，优先于 QA_KB_HOME/KB_PATH")
    e_kb.add_argument("--out")
    f_inv = sub.add_parser("invariants", help="精简按需入口：从关系来源派生可反证候选不变量（无知识库可运行）")
    f_inv.add_argument("--input", required=True, help="关系来源 facts JSON 文件")
    f_inv.add_argument("--object", default=None, help="可选：仅输出该对象的候选不变量")
    f_inv.add_argument("--out")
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
        elif args.cmd == "invariants":
            facts = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
            invs = derive_candidate_invariants(facts)
            if args.object:
                invs = [x for x in invs if x.get("object") == args.object]
            result = {
                "schema": _INVARIANTS_SCHEMA, "tool_version": TOOL_VERSION,
                "object_filter": args.object,
                "candidate_invariants": invs, "count": len(invs),
                "limits": ("仅输出由显式来源/同对象变更/不同入口/相邻对象联系派生的候选不变量；"
                           "全部未实测、verified_dependency=false，需按最小单变量对照动作验证；"
                           "无足够依据不输出，冲突并列且不跨角色/条件拼接，无知识库也可运行。"),
            }
        elif args.cmd == "relations-from-kb":
            extra_facts = json.loads(Path(args.facts).read_text(encoding="utf-8-sig")) if args.facts else None
            if getattr(args, "no_kb", False):
                # 显式禁用是合法状态而非错误：不探测不启子进程；facts 原生候选照常产出并结构化披露
                result = discover_from_related(args.object, optional=True, disabled=True,
                                               facts=extra_facts, limit=args.limit)
                result["status"] = "disabled"
            else:
                env_obj = related_from_engine(args.object, kb_root=args.kb, action=args.action, entry=args.entry,
                                              limit=args.limit, home=args.home, project=args.project,
                                              module=getattr(args, "module", None))
                # 统一出口：ok/partial/no_match/unavailable 一律经同一适配合并 facts 与增强，避免分支丢信息
                result = discover_from_related(args.object, related_envelope=env_obj, action=args.action,
                                               entry=args.entry, facts=extra_facts, limit=args.limit)
                if env_obj.get("status") not in ("ok", "partial"):
                    result["status"] = env_obj.get("status")
                    result.setdefault("limits", "增强层未就绪或未命中时不虚构关系；原生 facts 候选与原文查询仍照常可用。")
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
