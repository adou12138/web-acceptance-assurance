#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""半 LLM Wiki 布局的可选适配层（纯标准库；不绑定宿主项目目录）。

当知识库含「蒸馏规则 + 模块 INDEX + 原文清单」结构时，提供三项增值能力：
- route：按模块关键词与真实来源标题给最多 3 个排序起点（非检索围栏）；
- resolve：解析蒸馏规则来源段，保留全部引用，逐一标明精确/候选/未命中；
- module_filter：--module 显式限定时的硬过滤。

角色来自 profiles.py 的结构检测；FUNC_ROLE/ID_PREFIX_ROLE 只是来源段记号的
兼容预设，可扩展。本模块不依赖砺衡目录结构，也不硬编码任何知识库路径。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import core, profiles as P
from .version import envelope

# 半 LLM Wiki 来源段常见记号 → 角色的兼容预设（可按需扩展，不属于通用核心）
FUNC_ROLE = {
    "tapd_launched": "requirement_history",
    "wjx_help": "help_article",
    "wjx_site": "site_page",
}
ID_PREFIX_ROLE = {
    "story": "requirement_history",
    "helpid": "help_article",
}

_ROLE_KIND = {
    "requirement_history": "tapd_title",
    "help_article": "help_title",
    "site_page": "site_title",
}
_BARE_POOL_ORDER = ("requirement_history", "help_article", "site_page")


def _lcs_len(a, b):
    """最长公共子串长度（小文本动态规划）。"""
    if not a or not b:
        return 0
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(a) + 1)
    best = 0
    for ch in b:
        cur = [0] * (len(a) + 1)
        for j, ca in enumerate(a, 1):
            if ca == ch:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def role_source(idx, role):
    """按检测角色取第一个来源，返回 (source_label, source_dict)；不存在返回 (None, None)。"""
    for label in idx["order"]:
        src = idx["sources"][label]
        if src.get("role") == role:
            return label, src
    return None, None


def _parse_distilled_index(distilled_dir):
    """解析模块关键词表与模块间关联表；缺失时返回空结构。"""
    path = Path(distilled_dir) / "INDEX.md"
    out = {"modules": {}, "relations": {}, "exists": False, "collected_at": None}
    if not path.is_file():
        return out
    out["exists"] = True
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"蒸馏日期\s*[:：]?\s*(\d{4}-\d{2}-\d{2})", text)
    if m:
        out["collected_at"] = m.group(1)
    for line in text.split("\n"):
        mm = re.match(
            r"^\|\s*(M\d{2})\s*\|\s*([^|]+?)\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*([^|]*?)\s*\|\s*$",
            line)
        if not mm:
            continue
        mid, name, kws = mm.group(1), mm.group(2).strip(), mm.group(3)
        out["modules"][mid] = {
            "id": mid, "name": name,
            "keywords": [k.strip() for k in re.split(r"[、,，;；/]", kws) if k.strip()],
        }
    in_rel = False
    for line in text.split("\n"):
        if line.startswith("## 模块间关联关系"):
            in_rel = True
            continue
        if in_rel and line.startswith("## "):
            in_rel = False
        if not in_rel:
            continue
        rm = re.match(r"^\|\s*(M\d{2})[^|]*\|(.+?)\|\s*$", line)
        if not rm:
            continue
        targets = [{"module": t, "note": note.strip()}
                   for t, note in re.findall(r"(M\d{2})\(([^)]*)\)", rm.group(2))]
        if targets:
            out["relations"][rm.group(1)] = targets
    return out


def distilled_meta(idx):
    """汇总路由需要的真实模块信息：manifest 模块清单 + INDEX 关键词/关联 + _source_titles。"""
    label, src = role_source(idx, "distilled")
    meta = {"modules": {}, "collected_at": None, "index_found": False,
            "warnings": [], "source": label}
    if src is None:
        meta["warnings"].append("知识库无蒸馏角色来源，无法路由")
        return meta
    ddir = Path(src["dir"])
    index = _parse_distilled_index(ddir)
    meta["collected_at"] = index["collected_at"] or src.get("collected_at")
    meta["index_found"] = index["exists"]
    manifest = ddir / "manifest.json"
    mod_items = []
    try:
        mf = P.read_json(manifest)
        mod_items = mf.get("modules") if isinstance(mf, dict) else None
        if not isinstance(mod_items, list):
            mod_items = []
    except (OSError, ValueError) as exc:
        meta["warnings"].append("distilled/manifest.json 不可读：%s" % exc)
    if not index["exists"]:
        meta["warnings"].append("distilled/INDEX.md 缺失，路由仅按模块清单与来源标题排序")
    for it in mod_items:
        if not isinstance(it, dict):
            continue
        mid_full = str(it.get("id") or "")
        mid = mid_full.split("_", 1)[0]
        if not mid:
            continue
        idx_mod = index["modules"].get(mid, {})
        mod_dir = ddir / os.path.dirname(str(it.get("file") or ""))
        titles = {}
        st = mod_dir / "_source_titles.json"
        if not P.safe_under(ddir, st):
            meta["warnings"].append("模块 %s 的 _source_titles.json 路径越界，已跳过" % mid)
            st = None
        if st is not None and st.is_file():
            try:
                obj = P.read_json(st)
                if isinstance(obj, dict):
                    for s, vals in obj.items():
                        if isinstance(vals, list):
                            titles[s] = [str(v) for v in vals if isinstance(v, str)]
            except (OSError, ValueError):
                meta["warnings"].append("模块 %s 的 _source_titles.json 不可读" % mid)
        meta["modules"][mid] = {
            "id": mid, "title": str(it.get("title") or mid),
            "name": idx_mod.get("name") or str(it.get("title") or mid),
            "keywords": idx_mod.get("keywords", []),
            "rel_path": "distilled/" + str(it.get("file") or "").replace("\\", "/"),
            "related_modules": index["relations"].get(mid, []),
            "source_titles": titles,
            "classified": None,
        }
    cr = ddir / "classification_result.json"
    if cr.is_file():
        try:
            cobj = P.read_json(cr)
            if isinstance(cobj, dict):
                for key, val in cobj.items():
                    mid = str(key).split("_", 1)[0]
                    if mid in meta["modules"]:
                        meta["modules"][mid]["classified"] = val if isinstance(val, dict) else None
        except (OSError, ValueError):
            pass
    return meta


def cmd_route(kb_root, text):
    if not str(text or "").strip():
        raise P.KBError("route 需要 --text <需求文本>")
    idx = P.load_index(kb_root)
    meta = distilled_meta(idx)
    env = envelope("route", kb_root, idx["business_root"])
    env["warnings"].extend(meta["warnings"])
    if not meta["modules"]:
        env["status"] = "unavailable"
        env["warnings"].append("蒸馏模块清单不可读，无法路由")
        return env, 0

    q_raw = P.clean_text(text)
    q = P.fold(q_raw)
    min_lcs = 3 if len(q) >= 3 else len(q)
    scored = []
    for mid, mod in meta["modules"].items():
        kw_hits = []
        for kw in mod["keywords"]:
            fkw = P.fold(kw)
            if len(fkw) >= 2 and fkw in q:
                kw_hits.append(kw)
        name_hit = P.fold(mod["name"]) in q if len(P.fold(mod["name"])) >= 2 else False
        title_hits = []
        for s, titles in mod["source_titles"].items():
            best_for_src = None
            for title in titles:
                ft = P.fold(title)
                if not ft:
                    continue
                if q in ft or ft in q:
                    common = min(len(q), len(ft))
                else:
                    common = _lcs_len(q, ft)
                if common >= min_lcs:
                    cand = (common, len(ft) - common, title)
                    if best_for_src is None or cand[:2] > best_for_src[:2]:
                        best_for_src = cand
            if best_for_src:
                title_hits.append({"source": s, "title": best_for_src[2],
                                   "common_chars": best_for_src[0]})
        title_hits.sort(key=lambda x: (-x["common_chars"], x["source"], x["title"]))
        top_titles = title_hits[:3]
        score = 0
        for kw in kw_hits:
            score += 2 * max(1, len(P.fold(kw)))
        if top_titles:
            score += 3 * top_titles[0]["common_chars"] + 2 * (len(top_titles) - 1)
        if name_hit:
            score += 2
        if score <= 0:
            continue
        reasons = []
        if kw_hits:
            reasons.append("INDEX 关键词命中：" + "、".join(kw_hits[:5]))
        if top_titles:
            reasons.append("模块来源标题相近：" + "；".join(
                "%s《%s》(%d字)" % (t["source"], t["title"], t["common_chars"]) for t in top_titles))
        if name_hit:
            reasons.append("模块名出现在需求文本中")
        scored.append({
            "module": mid, "name": mod["name"], "title": mod["title"],
            "rel_path": mod["rel_path"], "score": score,
            "match_basis": "模块排序偏好（非检索围栏）",
            "matched_terms": kw_hits,
            "related_entries": top_titles,
            "related_modules": mod["related_modules"][:4],
            "classified_counts": mod["classified"],
            "snippet": "；".join(reasons),
            "lines": None, "event_date": None, "collected_at": meta["collected_at"],
            "resolution": None,
        })
    scored.sort(key=lambda x: (-x["score"], x["module"]))
    for row in scored[:3]:
        env["items"].append({
            "source": meta["source"], "id": row["module"], "kind": "module_route",
            "rel_path": row["rel_path"], "title": row["title"], "lines": None,
            "snippet": row["snippet"], "event_date": None,
            "collected_at": row["collected_at"], "match_basis": row["match_basis"],
            "resolution": None, "doc_nature": "distilled", "applicability": "routing_preference",
            "score": row["score"], "matched_terms": row["matched_terms"],
            "related_entries": row["related_entries"],
            "related_modules": row["related_modules"],
            "classified_counts": row["classified_counts"],
        })
    if not env["items"]:
        env["status"] = "no_match"
        env["warnings"].append("未命中模块关键词或来源标题；模块排序只是偏好，可改用 search 查规则/流程/关系")
    env["advisory"] = ("模块是排序起点而非检索围栏；对象与动作概念不同应分别查询，"
                       "不得把「复制选项」与「复制问卷」当同一关系；实际适用性仍需按需求原文与版本核对。")
    return env, 0


def _module_alias(arg):
    arg = str(arg or "").strip()
    if not arg:
        return None
    m = re.match(r"^(M\d{2})", arg)
    return m.group(1) if m else arg.split("_", 1)[0]


def module_filter_docs(idx, module_arg):
    """--module 显式限定时才做硬过滤；非蒸馏来源按模块 _source_titles 标题集合近似匹配。"""
    mid = _module_alias(module_arg)
    meta = distilled_meta(idx)
    mod = meta["modules"].get(mid)
    warnings = []
    if not mod:
        return [], ["--module %s 未在蒸馏模块清单中找到；按不匹配空结果处理" % module_arg]
    title_sets = {s: {P.fold(t) for t in vals} for s, vals in mod["source_titles"].items()}
    docs = []
    title_approx_used = False
    has_non_distilled = False
    for d in core.all_docs(idx):
        src = idx["sources"].get(d["source"], {})
        d_mod = str(d.get("module") or "")
        mod_field_hit = bool(d_mod) and (d_mod == mid or d_mod.startswith(mid + "_"))
        if src.get("role") == "distilled":
            if d.get("kind") == "module_overview" and d["id"] == mid:
                docs.append(d)
            elif d.get("kind") == "distilled_rule" and d_mod.startswith(mid):
                docs.append(d)
            continue
        has_non_distilled = True
        if P.fold(d.get("title")) in title_sets.get(d["source"], set()):
            docs.append(d)
            title_approx_used = True
        elif mod_field_hit:
            docs.append(d)
    if title_approx_used:
        warnings.append("部分非蒸馏来源的模块归属按 _source_titles.json 标题集合近似筛选，需核对原文")
    elif not any(title_sets.values()) and has_non_distilled:
        warnings.append("该模块缺少 _source_titles.json 标题集合，非蒸馏来源仅按清单 module 字段匹配")
    return docs, warnings


# ---------------------------------------------------------------------------
# 来源引用解析（resolve）
# ---------------------------------------------------------------------------

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_source_specs(source_text, source_tokens=None):
    """从来源段抽取全部引用形态（不在此处断定解析结果）。

    - 支持已知记号、角色名、以及来源目录/标签名的 `token(...)` 形式；
    - 不删除中文标题自身的括号限定词（如“导出功能(仅管理员)”），避免标题信息丢失。
    """
    work = str(source_text or "")
    specs = []
    # 任意 ASCII 标识符 + 括号视为来源函数记号（包括未预置的 custom_kb(...)），交由后续按角色/来源解析
    bracket = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)\)")
    for m in bracket.finditer(work):
        specs.append({"form": "func", "func": m.group(1), "inner": m.group(2).strip(),
                      "raw": m.group(0)})
    work = bracket.sub(" ", work)
    url_re = re.compile(r"(?:(showdoc|swagger)\s+)?(https?://[^\s，,；;、）)】\]]+)", re.I)
    for m in url_re.finditer(work):
        label = (m.group(1) or "").lower()
        specs.append({"form": "url", "kind": "showdoc_url" if label == "showdoc" else
                      ("swagger_url" if label == "swagger" else "external_url"),
                      "value": m.group(2), "raw": m.group(0)})
    work = url_re.sub(" ", work)
    for m in re.finditer(r"story_(\d+)", work):
        specs.append({"form": "story_id", "value": m.group(1), "raw": m.group(0)})
    work = re.sub(r"story_\d+", " ", work)
    for m in re.finditer(r"helpid_([^\s，,；;、/）)】\]]+)", work):
        v = m.group(1).strip()
        if v.isdigit():
            specs.append({"form": "help_id", "value": v, "raw": m.group(0)})
        else:
            specs.append({"form": "title", "func": FUNC_ROLE.get("wjx_help"), "value": v, "raw": m.group(0)})
    work = re.sub(r"helpid_[^\s，,；;、/）)】\]]+", " ", work)
    bare_funcs = set(FUNC_ROLE) | set(source_tokens or ()) | {
        k for k in P.ROLE_META if _IDENT_RE.match(k)}
    for kw in sorted(bare_funcs):
        if not _IDENT_RE.match(kw):
            continue
        pat = r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(kw)
        if re.search(pat, work):
            specs.append({"form": "unspecified", "func": kw, "value": "", "raw": kw})
            work = re.sub(pat, " ", work)
    for tok in re.split(r"[,，、;；/+\n]+", work):
        tok = tok.strip().strip("。.;；`'\" ")
        tok = re.sub(r"^(?:来源|参考|依据)\s*[:：]\s*", "", tok).strip()
        tok = re.sub(r"(?:及相关|相关|等)$", "", tok).strip()
        if len(tok) >= 2 and not re.fullmatch(r"[-—>=\s()（）\[\]]+", tok):
            specs.append({"form": "bare_text", "func": None, "value": tok, "raw": tok})
    seen, out = set(), []
    for sp in specs:
        key = (sp["form"], sp.get("func"), sp.get("inner"), sp.get("value"), sp.get("raw"))
        if key in seen:
            continue
        seen.add(key)
        out.append(sp)
    return out


def build_lookups(idx):
    lk = {}
    by_title = {}
    for role in _BARE_POOL_ORDER:
        docs = [d for d in core.all_docs(idx)
                if idx["sources"].get(d["source"], {}).get("role") == role]
        lk[role] = {d["id"]: d for d in docs}
        by_title[role] = {}
        for d in docs:
            by_title[role].setdefault(P.fold(d["title"]), []).append(d)
    lk["by_title"] = by_title
    lk["source_by_label"] = {}
    for label in idx["order"]:
        s = idx["sources"][label]
        docs = [d for d in s.get("docs", []) if d.get("exists")]
        for key in {label, s.get("dirname"), s.get("source_label")}:
            if key:
                lk["source_by_label"].setdefault(str(key).casefold(), (label, docs))
    lk["site_alias"] = {}
    for d in lk.get("site_page", {}).values():
        lk["site_alias"]["page_" + d["id"]] = d
        lk["site_alias"]["page_" + d["id"] + "_" + P.fold(d["title"])] = d
    return lk


def ref_result(raw, kind, value, resolution, matched=None, candidates=None, note=None):
    return {
        "raw": raw, "kind": kind, "value": value, "resolution": resolution,
        "matched": [core.doc_summary(d) for d in (matched or [])],
        "candidates": [core.doc_summary(d) for d in (candidates or [])],
        "note": note,
    }


def title_candidates(qfold, docs, fuzzy=True):
    exact = [d for d in docs if P.fold(d.get("title")) == qfold]
    if exact:
        return exact
    if not fuzzy:
        return []
    scored = []
    for d in docs:
        ft = P.fold(d.get("title"))
        if not ft:
            continue
        if qfold and (qfold in ft or ft in qfold):
            common = min(len(qfold), len(ft))
        else:
            common = _lcs_len(qfold, ft)
        if common >= 4:
            scored.append((common, d))
    scored.sort(key=lambda x: -x[0])
    return [d for _, d in scored[:3]]


def resolve_story_id(value, raw, lk):
    digits = str(value)
    pool = lk.get("requirement_history", {})
    if digits in pool:
        return ref_result(raw, "tapd_id", digits, "exact_id", matched=[pool[digits]])
    ids = list(pool.keys())
    mode_len = max((len(x) for x in ids), default=19)
    if len(digits) > mode_len and len(digits) >= 6:
        tail = digits[-6:]
        cands = [pool[x] for x in ids if x.endswith(tail)]
        if len(cands) == 1:
            return ref_result(raw, "tapd_id", digits, "candidate_tail_only", candidates=cands,
                              note="仅按末 6 位找到唯一候选，未证实原 ID，不自动绑定")
        if cands:
            return ref_result(raw, "tapd_id", digits, "candidates_tail_only", candidates=cands,
                              note="仅按末 6 位找到多个候选，未证实原 ID，不自动绑定")
    return ref_result(raw, "tapd_id", digits, "unresolved",
                      note="清单中无此 tapd story_id；不按截位/近似自动匹配")


def resolve_help_id(value, raw, lk):
    d = lk.get("help_article", {}).get(str(value))
    if d:
        return ref_result(raw, "help_id", str(value), "exact_id", matched=[d])
    return ref_result(raw, "help_id", str(value), "unresolved", note="清单中无此 helpid")


def _func_to_role(func):
    if func in FUNC_ROLE:
        return FUNC_ROLE[func]
    if func in P.ROLE_META:
        return func
    return None


def resolve_title(value, func, raw, lk):
    v = str(value or "").strip()
    vf = P.fold(v)
    if not vf:
        return ref_result(raw, "title", v, "unresolved", note="空标题引用")
    role = _func_to_role(func)
    if role and role in lk["by_title"]:
        pool = list(lk[role].values())
        kind = _ROLE_KIND.get(role, "title")
        label = P.ROLE_META.get(role, {}).get("label") or role
        exact = [d for d in pool if P.fold(d.get("title")) == vf]
        if len(exact) == 1:
            return ref_result(raw, kind, v, "title_match", matched=exact,
                              note="按标题唯一命中，仅给原文位置；是否适用需按本次需求与版本核对")
        if len(exact) > 1:
            return ref_result(raw, kind, v, "ambiguous_title", candidates=exact[:5],
                              note="%s 存在多个同名条目，需显式条件消歧" % label)
        cands = title_candidates(vf, pool)
        if cands:
            return ref_result(raw, kind, v, "candidates_title", candidates=cands,
                              note="无精确标题；近似标题只作候选，不自动绑定")
        return ref_result(raw, kind, v, "unresolved_title", note="%s 中无对应标题" % label)
    found = []
    for r in _BARE_POOL_ORDER:
        for d in lk["by_title"].get(r, {}).get(vf, []):
            found.append((_ROLE_KIND.get(r, "title"), d))
    if len(found) == 1:
        kd, d = found[0]
        return ref_result(raw, kd, v, "title_match", matched=[d],
                          note="按标题唯一命中，仅给原文位置；是否适用需按本次需求与版本核对")
    if len(found) > 1:
        return ref_result(raw, "title", v, "ambiguous_title",
                          candidates=[d for _, d in found[:5]],
                          note="多个来源存在同名标题，需显式来源/对象消歧")
    cands = []
    for r in _BARE_POOL_ORDER:
        for d in title_candidates(vf, list(lk.get(r, {}).values())):
            if d not in cands:
                cands.append(d)
    if cands:
        return ref_result(raw, "title", v, "candidates_title", candidates=cands[:5],
                          note="仅近似标题候选，不自动绑定")
    return ref_result(raw, "title", v, "unresolved_title", note="清单中无对应标题")


def resolve_site_value(value, raw, lk):
    v = str(value or "").strip()
    vf = P.fold(v)
    if not vf:
        return ref_result(raw, "site_ref", v, "unresolved")
    pool = lk.get("site_page", {})
    if v in pool:
        return ref_result(raw, "site_page", v, "exact_id", matched=[pool[v]])
    low = vf
    if low in lk["site_alias"]:
        return ref_result(raw, "site_page", v, "exact_id", matched=[lk["site_alias"][low]],
                          note="按 page_<page_id>[_标题] 别名解析")
    if low.startswith("page_"):
        rest = low[len("page_"):]
        if rest in pool:
            return ref_result(raw, "site_page", v, "exact_id", matched=[pool[rest]])
        best = None
        for pid, d in pool.items():
            if rest == pid or rest.startswith(pid + "_"):
                if best is None or len(pid) > len(best["id"]):
                    best = d
        if best:
            return ref_result(raw, "site_page", v, "exact_id", matched=[best],
                              note="按 page_<page_id>_* 前缀解析")
    return resolve_title(v, "wjx_site", raw, lk)


def resolve_inner(func, inner, raw, lk):
    if not inner:
        return [ref_result(raw, "unspecified_source", "", "unresolved",
                           note="来源只写类别，未给具体条目")]
    role = _func_to_role(func)
    src_hit = lk.get("source_by_label", {}).get(str(func or "").casefold()) if not role else None
    if src_hit is not None:
        _lb, pool_docs = src_hit
        v = str(inner).strip()
        id_hits = [d for d in pool_docs if d["id"] == v]
        if len(id_hits) == 1:
            return [ref_result(raw, "doc_id", v, "exact_id", matched=id_hits,
                               note="按来源内清单 ID 精确命中")]
        cands = title_candidates(P.fold(v), pool_docs)
        if cands:
            exact = [d for d in cands if P.fold(d.get("title")) == P.fold(v)]
            if len(exact) == 1:
                return [ref_result(raw, "title", v, "title_match", matched=exact,
                                   note="按指定来源内唯一标题命中，适用性仍需核对")]
            return [ref_result(raw, "title", v, "candidates_title",
                               candidates=exact or cands,
                               note="在指定来源内找到候选（非唯一精确命中），不自动绑定")]
        # 指定来源内无匹配时，不跨库猜标题，如实返回未命中
        return [ref_result(raw, "title", v, "unresolved_title",
                           note="指定来源（%s）内无对应标题" % _lb)]
    if role == "site_page":
        whole = resolve_site_value(inner, raw, lk)
    else:
        whole = resolve_title(inner, func, raw, lk)
    if whole["resolution"] in ("exact_id", "title_match", "ambiguous_title"):
        return [whole]
    parts = [p.strip() for p in re.split(r"[,，、;；/]+", inner) if p.strip()]
    if len(parts) <= 1:
        s = re.sub(r"(?:及相关|相关|等)\s*$", "", inner.strip()).strip()
        if re.fullmatch(r"story_\d+", s):
            return [resolve_story_id(s[6:], raw, lk)]
        if s.isdigit():
            if role == "requirement_history":
                return [resolve_story_id(s, raw, lk)]
            if role == "help_article":
                return [resolve_help_id(s, raw, lk)]
        if re.fullmatch(r"helpid_\d+", s) or (s.startswith("helpid_") and s[7:].isdigit()):
            return [resolve_help_id(s[7:], raw, lk)]
        return [whole]
    out = []
    for p in parts:
        s = re.sub(r"(?:及相关|相关|等)\s*$", "", p).strip()
        if re.fullmatch(r"story_\d+", s):
            out.append(resolve_story_id(s[6:], raw, lk))
        elif re.fullmatch(r"\d+", s):
            if role == "requirement_history":
                out.append(resolve_story_id(s, raw, lk))
            elif role == "help_article":
                out.append(resolve_help_id(s, raw, lk))
            else:
                out.append(resolve_site_value(s, raw, lk))
        elif s.startswith("helpid_"):
            tail = s[7:]
            out.append(resolve_help_id(tail, raw, lk) if tail.isdigit()
                       else resolve_title(tail, "wjx_help", raw, lk))
        elif role == "site_page":
            out.append(resolve_site_value(s, raw, lk))
        else:
            out.append(resolve_title(s, func, raw, lk))
    return out or [whole]


def cmd_resolve(kb_root, rule_id):
    rid = str(rule_id or "").strip()
    if not rid:
        raise P.KBError("resolve 需要 --rule <规则/知识条目 ID>")
    idx = P.load_index(kb_root)
    env = envelope("resolve", kb_root, idx["business_root"])
    label, src = role_source(idx, "distilled")
    if src is None:
        env["status"] = "unavailable"
        env["warnings"].append("知识库无蒸馏角色来源，无法解析规则来源")
        return env, 0
    env["warnings"].extend(src.get("warnings", []))
    rule = next((d for d in src.get("docs", []) if d["id"] == rid), None)
    if rule is None:
        rule = next((d for d in src.get("docs", []) if d["id"].casefold() == rid.casefold()), None)
    if rule is None:
        env["status"] = "no_match"
        env["warnings"].append("蒸馏清单中无规则/条目 %s" % rid)
        return env, 0
    if not P.safe_under(src["dir"], rule["abs_path"]):
        env["status"] = "unavailable"
        env["warnings"].append("规则 %s 路径越出来源目录，已拒绝读取" % rid)
        return env, 0
    try:
        text = Path(rule["abs_path"]).read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        env["status"] = "unavailable"
        env["warnings"].append("规则原文读取失败：%s（%s）" % (rule["rel_path"], exc))
        return env, 0
    lines = text.split("\n")
    strict_re = re.compile(r"^\s*(?:[-*+]\s*)?(?:\*\*|__)?来源(?:\*\*|__)?\s*[:：]\s*(.*)$")
    loose_re = re.compile(r"^\s*(?:[-*+]\s*)?来源\s*[:：]?\s*(.*)$")
    strict_lines = [(i, m.group(1).strip()) for i, l in enumerate(lines, 1)
                    if l.strip() and (m := strict_re.match(l))]
    loose_lines = [(i, m.group(1).strip()) for i, l in enumerate(lines, 1)
                   if l.strip() and (m := loose_re.match(l))]
    src_lines = strict_lines or loose_lines
    if not src_lines:
        env["status"] = "partial"
        env["warnings"].append("规则原文未找到行首来源标签行")
        source_text = ""
        line_nos = []
    else:
        if not strict_lines and loose_lines:
            env["warnings"].append("来源行未使用标准“来源：”标签格式，已按行首宽松匹配提取")
        source_text = "；".join(v for _, v in src_lines if v)
        line_nos = [i for i, _ in src_lines]
    source_tokens = set()
    for s in idx["sources"].values():
        for key in (s.get("source"), s.get("dirname"), s.get("source_label")):
            if key and _IDENT_RE.match(str(key)):
                source_tokens.add(str(key))
    specs = parse_source_specs(source_text, source_tokens=source_tokens)
    lk = build_lookups(idx)
    refs = []
    for sp in specs:
        form = sp["form"]
        if form == "func":
            refs.extend(resolve_inner(sp["func"], sp["inner"], sp["raw"], lk))
        elif form == "story_id":
            refs.append(resolve_story_id(sp["value"], sp["raw"], lk))
        elif form == "help_id":
            refs.append(resolve_help_id(sp["value"], sp["raw"], lk))
        elif form == "url":
            refs.append(ref_result(sp["raw"], sp["kind"], sp["value"],
                                   "external_unresolved",
                                   note="外部链接不在本地清单精确解析范围；不自动联网，仅保留原文引用"))
        elif form == "unspecified":
            refs.append(ref_result(sp["raw"], "unspecified_source", sp.get("func") or "",
                                   "unresolved", note="来源只写类别，未给具体条目，无法定位原文"))
        else:
            v = sp.get("value") or sp.get("inner") or ""
            if _func_to_role(sp.get("func")):
                refs.extend(resolve_inner(sp["func"], v, sp["raw"], lk))
            else:
                refs.append(resolve_title(v, None, sp["raw"], lk))
    if not refs:
        refs = [ref_result(source_text or "(空)", "unspecified_source", "", "unresolved",
                           note="来源段为空或无法解析出引用")]
    seen, uniq = set(), []
    for r in refs:
        k = (P.fold(r["raw"]), r["kind"], r["resolution"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    source_masked, _ = core.mask_personal(P.clean_text(source_text)[:300])
    source_text_masked, st_changed = core.mask_personal(source_text)
    if st_changed:
        env["warnings"].append("source_text 中的个人联系方式已默认屏蔽；原始文件未改动")
    env["items"].append({
        "source": label, "id": rule["id"], "kind": rule["kind"],
        "rel_path": rule["rel_path"], "title": rule["title"], "lines": line_nos,
        "snippet": source_masked, "event_date": None,
        "collected_at": rule.get("collected_at"), "match_basis": "rule_id",
        "resolution": None, "doc_nature": "distilled", "applicability": "lead_only",
        "source_text": source_text_masked,
        "references": uniq,
    })
    bad = [r for r in uniq if r["resolution"] not in ("exact_id", "title_match")]
    if bad:
        env["status"] = "partial"
        env["warnings"].append("%d 条来源引用未能精确解析为已验证条目（候选/近似/未命中/外部链接），不自动绑定" % len(bad))
    env["advisory"] = ("来源命中只给原文位置与线索：标题唯一匹配也不等于该知识适用于本次需求/当前版本；"
                       "蒸馏测试要点与历史原文冲突时，以原文和当前需求分别记录，不互相替代。")
    return env, 0
