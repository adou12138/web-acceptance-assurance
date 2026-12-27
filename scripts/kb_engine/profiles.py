#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识库源发现与文档元数据加载（通用实现，仅标准库；不依赖砺衡目录结构）。

数据布局约定：
- `--kb`（或 `KB_PATH`）指向知识库根；若根下存在 `project/` 则业务根为 `project/`，否则根即业务根。
- 每个来源是业务根下含 `manifest.json` 的子目录；来源角色按 manifest 结构与条目字段检测
  （列表键、action/kind/helpid/page_id/completed 等字段），不依赖来源目录名、不依赖项目安装路径。
- 文件路径一律来自 manifest 的 file/path 字段，规范化后必须仍在来源目录内；不接受绝对路径或越界路径。
- 缺失文件保留在清单结果中（exists=false 单独披露），不静默丢弃。

角色与默认性质（doc_nature / applicability）：
  help_article        raw       reference_only
  requirement_history raw       historical_requirement
  site_page           raw       reference_only
  api_contract        raw       contract_text
  distilled           distilled lead_only
  business_flow       candidate pending_approval（仅文件内 approval.approved 为 true 时 approved_declared）
  api_relation        curated   reference_only
  generic             raw       reference_only

来源段记号（如特定 Wiki 的前缀写法）属于可选适配层，见 wiki.py；本模块不依赖任何业务记号。
"""
from __future__ import annotations

import json
import os
import re
import stat
import unicodedata
from functools import lru_cache
from pathlib import Path

ROLE_ORDER = ("help_article", "requirement_history", "site_page", "api_contract",
              "distilled", "business_flow", "api_relation", "generic")

ROLE_META = {
    "help_article": {"kind": "help_article", "doc_nature": "raw", "applicability": "reference_only",
                     "label": "帮助文档"},
    "requirement_history": {"kind": "requirement_history", "doc_nature": "raw",
                            "applicability": "historical_requirement", "label": "历史需求"},
    "site_page": {"kind": "site_page", "doc_nature": "raw", "applicability": "reference_only",
                  "label": "站点页面"},
    "api_contract": {"kind": "api_contract", "doc_nature": "raw", "applicability": "contract_text",
                     "label": "接口契约"},
    "distilled": {"kind": "distilled_rule", "doc_nature": "distilled", "applicability": "lead_only",
                  "label": "蒸馏知识"},
    "business_flow": {"kind": "business_flow", "doc_nature": "candidate",
                      "applicability": "pending_approval", "label": "业务流程"},
    "api_relation": {"kind": "api_relation", "doc_nature": "curated",
                     "applicability": "reference_only", "label": "接口关系"},
    "generic": {"kind": "generic_doc", "doc_nature": "raw", "applicability": "reference_only",
                "label": "通用文档"},
}

_LIST_KEYS = ("articles", "stories", "pages", "docs", "rules", "items", "entries", "records")
_ID_FIELDS = ("id", "helpid", "page_id", "doc_id", "rule_id", "uid", "key")
_TITLE_FIELDS = ("title", "name", "label")
_FILE_FIELDS = ("file", "path", "rel_path")

_COLLECTED_CANDIDATES = {
    "requirement_history": ("synced_at", "crawled_at", "collected_at", "updated_at", "generated_at"),
    "api_contract": ("generated_at", "crawled_at", "collected_at", "updated_at", "synced_at"),
    "distilled": ("distilled_at", "generated_at", "updated_at"),
    "business_flow": ("generated_at", "updated_at", "crawled_at"),
    "api_relation": ("generated_at", "updated_at", "crawled_at"),
    "default": ("crawled_at", "collected_at", "synced_at", "updated_at", "generated_at"),
}


class KBError(Exception):
    """参数/根目录/整体不可读等需要非零退出的错误。"""


def nfkc(s):
    return unicodedata.normalize("NFKC", str(s if s is not None else ""))


def fold(s):
    """匹配用归一化：NFKC、去空白、小写。"""
    return re.sub(r"\s+", "", nfkc(s)).casefold()


def clean_text(s):
    return re.sub(r"\s+", " ", nfkc(s)).strip()


def resolve_kb_root(explicit):
    """--kb 优先于 KB_PATH；显式 --kb 无效直接报错，不静默换库。"""
    if explicit is not None:
        raw = str(explicit).strip()
        if not raw:
            raise KBError("--kb 传入了空路径")
        root = Path(raw).expanduser()
        if not root.is_dir():
            raise KBError("显式 --kb 根目录不存在或不可读：%s" % root)
        return root.resolve()
    env = (os.environ.get("KB_PATH") or "").strip()
    if not env:
        raise KBError("未提供知识库根：请传 --kb <KB_ROOT> 或设置 KB_PATH 环境变量")
    root = Path(env).expanduser()
    if not root.is_dir():
        raise KBError("KB_PATH 指向的目录不存在或不可读：%s" % root)
    return root.resolve()


def business_root_of(kb_root):
    """业务根：知识库根的 project/ 子目录（存在时），否则根目录本身。"""
    kb = Path(kb_root)
    proj = kb / "project"
    return proj if proj.is_dir() else kb


@lru_cache(maxsize=1024)
def _cached_realpath(s):
    return os.path.realpath(s)


_REPARSE_ATTR = 0x400  # Windows FILE_ATTRIBUTE_REPARSE_POINT（符号链接/目录联接）


@lru_cache(maxsize=4096)
def _dir_has_reparse(d):
    try:
        st = os.lstat(d)
    except OSError:
        return False  # 目录不存在由调用方 exists 逻辑处理；无重解析点
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR)


def safe_under(base, path):
    """规范化后须仍在 base 内：先做纯字符串 commonpath 快速判定，再逐层检测重解析点；仅遇符号链接时回退 realpath。

    相比对每个文件无条件 realpath（Windows CreateFile 开销约 0.5ms/文件），普通目录下快约 5 倍且语义等价。
    """
    try:
        base_abs = os.path.normcase(os.path.abspath(os.fspath(base)))
        path_abs = os.path.normcase(os.path.abspath(os.fspath(path)))
        if os.path.commonpath([base_abs, path_abs]) != base_abs:
            return False
        cur = os.path.dirname(path_abs)
        while cur and cur != base_abs:
            if _dir_has_reparse(cur):
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        else:
            try:
                st = os.lstat(path_abs)
                leaf_rp = stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR)
            except OSError:
                leaf_rp = False
            if not leaf_rp:
                return True
        base_r = _cached_realpath(base_abs)
        return os.path.commonpath([base_r, os.path.realpath(path_abs)]) == base_r
    except (OSError, ValueError, TypeError):
        return False


def read_json(path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def rel_to(business_root, path):
    return os.path.relpath(path, business_root).replace(os.sep, "/")


def _first(item, fields):
    for k in fields:
        v = item.get(k)
        if v not in (None, ""):
            return v, k
    return None, None


def _is_dict_items(v):
    return isinstance(v, list) and v and isinstance(v[0], dict)


def detect_manifest_schema(sdir, manifest):
    """按 manifest 结构与条目字段检测来源角色和列表（不依赖目录名）。"""
    if not isinstance(manifest, dict):
        return None
    # 蒸馏类：同时含 rules + modules 列表
    if _is_dict_items(manifest.get("rules")):
        return {
            "role": "distilled",
            "lists": [
                {"key": "rules", "items": manifest["rules"], "kind": "distilled_rule"},
                {"key": "modules", "items": manifest.get("modules") or [], "kind": "module_overview"},
            ],
        }
    # 主列表：从候选键中挑第一个对象数组；否则找任意对象数组
    primary = None
    for k in _LIST_KEYS:
        if _is_dict_items(manifest.get(k)):
            primary = (k, manifest[k])
            break
    if primary is None:
        for k, v in manifest.items():
            if _is_dict_items(v):
                primary = (k, v)
                break
    if primary is None:
        return None
    key, items = primary
    # 清单前若干条可能是目录/示例条目（action 为空），扩大探测窗口再判角色
    sample = [x for x in items[:60] if isinstance(x, dict)]

    def any_field(field):
        return any(field in x and x.get(field) not in (None, "") for x in sample)

    def any_kind(val):
        return any(str(x.get("kind") or "").strip().lower() == val for x in sample)

    if any_field("action") or (any_field("seq") and any_field("category")):
        role = "api_contract"
    elif any_kind("business_flow"):
        role = "business_flow"
    elif any_kind("api_relation"):
        role = "api_relation"
    elif any_field("completed") or any_field("owner") or (key in ("stories", "requirements") and any_field("url")):
        role = "requirement_history"
    elif any_field("helpid") or key in ("articles",):
        role = "help_article"
    elif any_field("page_id") or key in ("pages",):
        role = "site_page"
    else:
        role = "generic"
    kind = ROLE_META[role]["kind"]
    if role in ("business_flow", "api_relation"):
        kind = role
    return {"role": role, "lists": [{"key": key, "items": items, "kind": kind}]}


def _build_basename_index(sdir):
    """一次 os.scandir 预索引来源目录及其一级子目录中的文件 basename → 路径列表（避免逐条清单×子目录 stat 放大）。"""
    sdir = Path(sdir)
    idx = {}
    try:
        entries = list(os.scandir(sdir))
    except OSError:
        return idx

    def _add_file(entry_path):
        key = os.path.basename(entry_path)
        idx.setdefault(key, []).append(Path(entry_path))

    subdirs = []
    for e in entries:
        try:
            if e.is_file():
                _add_file(e.path)
            elif e.is_dir() and not e.name.startswith("."):
                subdirs.append(e)
        except OSError:
            continue
    for sub in sorted(subdirs, key=lambda x: x.name):
        try:
            with os.scandir(sub.path) as it:
                for e in it:
                    try:
                        if e.is_file():
                            _add_file(e.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return idx


def _resolve_item_file(sdir, raw_file, name_index):
    """逐项解析清单 file：直接相对路径优先，其次预索引的一级子目录；多子目录同名歧义不盲选。

    返回 (candidate_path, error_code_or_None, is_file_known)。调用方对 is_file_known 路径做 safe_under 校验。
    """
    sdir = Path(sdir)
    norm = str(raw_file).replace("\\", "/")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return sdir / norm, "traversal", False
    direct = sdir.joinpath(*parts)
    if direct.is_file():
        return direct, None, True
    if len(parts) == 1:
        matches = [p for p in name_index.get(parts[0], []) if p.parent != sdir]
        if len(matches) == 1:
            return matches[0], None, True
        if len(matches) > 1:
            return direct, "ambiguous_subdir", False
    return direct, None, False


def load_source(sdir, business_root):
    """加载单个来源：返回 source 描述（含 docs、状态、时间、失败数与缺失文件数）。"""
    sdir = Path(sdir)
    business_root = Path(business_root)
    manifest_path = sdir / "manifest.json"
    dirname = sdir.name
    out = {
        "source": dirname, "dir": str(sdir), "dirname": dirname, "role": "generic",
        "docs": [], "warnings": [], "collected_at": None, "event_date_range": None,
        "failed_count": None, "failed_count_known": False, "missing_files": 0,
        "items_count": 0, "manifest_readable": False, "status": "ok",
    }

    def fail(status, message):
        out["status"] = status
        out["warnings"].append(message)
        return out

    if not manifest_path.is_file():
        return fail("unavailable", "来源清单缺失：%s/manifest.json" % dirname)
    try:
        manifest = read_json(manifest_path)
    except (OSError, ValueError) as exc:
        return fail("partial", "来源清单不可读：%s/manifest.json（%s）" % (dirname, exc))
    if not isinstance(manifest, dict):
        return fail("partial", "来源清单不是 JSON 对象：%s/manifest.json" % dirname)
    out["manifest_readable"] = True
    # source 用稳定的目录名（供 --source/--module 与来源标题集合对齐）；
    # manifest 里的自由文本 source 单独保留为 source_label
    out["source"] = dirname
    out["source_label"] = str(manifest.get("source") or dirname)
    schema = detect_manifest_schema(sdir, manifest)
    if schema is None:
        return fail("partial", "无法从 manifest 结构识别文档列表：%s/manifest.json" % dirname)
    role = schema["role"]
    out["role"] = role
    meta = ROLE_META[role]

    # 采集时间（字段名约定，不依赖来源名）
    for key in _COLLECTED_CANDIDATES.get(role, _COLLECTED_CANDIDATES["default"]):
        v = manifest.get(key)
        if v not in (None, ""):
            out["collected_at"] = str(v)
            break
    # 失败数：整数或列表长度；没有则如实 unknown
    fc = manifest.get("failed_count")
    if isinstance(fc, int):
        out["failed_count"] = fc
        out["failed_count_known"] = True
    elif isinstance(manifest.get("failed"), list):
        out["failed_count"] = len(manifest["failed"])
        out["failed_count_known"] = True

    # 事件日期字段（仅历史需求类：completed 等）
    event_key = None
    if role == "requirement_history":
        for lst in schema["lists"]:
            for it in lst["items"][:5]:
                if isinstance(it, dict):
                    for k in ("completed", "completed_at", "event_date"):
                        if it.get(k) not in (None, ""):
                            event_key = k
                            break
                if event_key:
                    break
            if event_key:
                break

    docs = []
    missing = 0
    name_index = _build_basename_index(sdir)
    for lst in schema["lists"]:
        items = lst["items"]
        kind = lst["kind"]
        for item in items:
            if not isinstance(item, dict):
                out["warnings"].append("清单条目不是对象，已跳过")
                continue
            raw_id, id_key = _first(item, _ID_FIELDS)
            if raw_id in (None, ""):
                out["warnings"].append("清单条目缺少 id 字段，已跳过")
                continue
            title, _ = _first(item, _TITLE_FIELDS)
            raw_file, _ = _first(item, _FILE_FIELDS)
            module = item.get("module") if item.get("module") not in (None, "") else None
            if module is not None:
                module = str(module)
            event_date = None
            if event_key and item.get(event_key) not in (None, ""):
                event_date = str(item.get(event_key))
            doc_nature, applicability = meta["doc_nature"], meta["applicability"]
            extra = {}
            for fld in ("action", "seq", "category", "category_name", "url", "page_id", "helpid",
                        "requires_login", "priority_label", "kind", "actions"):
                if item.get(fld) not in (None, ""):
                    extra[fld] = item.get(fld)
            doc_kind = kind
            if role == "distilled":
                doc_kind = "module_overview" if kind == "module_overview" else "distilled_rule"
            if not raw_file:
                out["warnings"].append("清单条目 %s 缺少 file 字段" % raw_id)
                missing += 1
                continue
            raw_file = str(raw_file)
            if (os.path.isabs(raw_file) or raw_file.startswith(("/", "\\"))
                    or re.match(r"^[A-Za-z]:", raw_file)):
                out["warnings"].append("清单条目 %s 的 file 是绝对路径，已拒绝" % raw_id)
                missing += 1
                continue
            candidate, path_err, is_file_known = _resolve_item_file(sdir, raw_file, name_index)
            rel_biz = rel_to(business_root, candidate)
            in_bounds = (path_err not in ("traversal", "outside")) and safe_under(sdir, candidate)
            if not in_bounds:
                out["warnings"].append("清单条目 %s 的 file 越出来源目录，已拒绝" % raw_id)
                missing += 1
                continue
            if path_err == "ambiguous_subdir":
                out["warnings"].append("清单条目 %s 的 file 在多个子目录同名存在，未自动绑定" % raw_id)
                missing += 1
                docs.append({
                    "source": out["source"], "id": str(raw_id), "kind": doc_kind,
                    "doc_nature": doc_nature, "applicability": applicability,
                    "title": str(title or ""), "rel_path": rel_biz, "abs_path": str(candidate),
                    "url": item.get("url") or None, "event_date": event_date,
                    "collected_at": out["collected_at"], "module": module,
                    "exists": False, "ambiguous_path": True, "extra": extra,
                })
                continue
            exists = bool(is_file_known) and in_bounds
            if not exists:
                missing += 1
            if role == "business_flow" and exists:
                # 只读文件内的审批态布尔值决定 applicability，不据此判为已确认知识
                try:
                    flow_obj = read_json(candidate)
                    appr = flow_obj.get("approval") if isinstance(flow_obj, dict) else None
                    kv = str(flow_obj.get("knowledge_status") or "") if isinstance(flow_obj, dict) else ""
                    if isinstance(appr, dict) and appr.get("approved") is True:
                        applicability = "approved_declared"
                    elif isinstance(appr, dict) or "pending" in kv:
                        applicability = "pending_approval"
                    extra["knowledge_status"] = kv or None
                except (OSError, ValueError):
                    out["warnings"].append("流程文件不可读或非 JSON：%s" % rel_biz)
                    applicability = "unknown"
            docs.append({
                "source": out["source"], "id": str(raw_id), "kind": doc_kind,
                "doc_nature": doc_nature, "applicability": applicability,
                "title": str(title or ""), "rel_path": rel_biz,
                "abs_path": str(candidate), "url": item.get("url") or None,
                "event_date": event_date, "collected_at": out["collected_at"],
                "module": module, "exists": exists, "extra": extra,
            })
    # 蒸馏日期：INDEX.md 文案（没有就保持 None，不编时间）
    if role == "distilled" and not out["collected_at"]:
        idx = sdir / "INDEX.md"
        if idx.is_file():
            try:
                m = re.search(r"蒸馏日期\s*[:：]?\s*(\d{4}-\d{2}-\d{2})",
                              idx.read_text(encoding="utf-8", errors="replace"))
                if m:
                    out["collected_at"] = m.group(1)
            except OSError:
                pass
    events = [d["event_date"] for d in docs if d.get("event_date")]
    out["event_date_range"] = {"min": min(events), "max": max(events)} if events else None
    out["docs"] = docs
    out["items_count"] = len(docs)
    out["missing_files"] = missing
    if missing:
        out["status"] = "partial"
        out["warnings"].append(
            "清单登记 %d 项，其中 %d 项原文文件缺失（见 items_count/missing_files）" % (len(docs), missing))
    return out


def discover_source_dirs(business_root):
    """列出业务根下含 manifest.json 的来源目录（按目录名排序，保证确定性）。"""
    br = Path(business_root)
    if not br.is_dir():
        return []
    out = []
    try:
        children = sorted(br.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for child in children:
        if child.is_dir() and (child / "manifest.json").is_file():
            out.append(child)
    return out


def load_index(kb_root, only_sources=None):
    """加载业务根下全部来源；only_sources 可按 source 标签或目录名限定。"""
    kb_root = Path(kb_root)
    business_root = business_root_of(kb_root)
    idx = {"kb_root": str(kb_root), "business_root": str(business_root),
           "sources": {}, "order": [], "warnings": []}
    if not business_root.is_dir():
        raise KBError("知识库缺少业务根目录（%s 或 project/）" % business_root)
    dirs = discover_source_dirs(business_root)
    limit = set(only_sources) if only_sources else None
    for sdir in dirs:
        src = load_source(sdir, business_root)
        label = src["source"]
        if label in idx["sources"]:
            label = "%s:%s" % (label, sdir.name)
            src["source"] = label
            for d in src["docs"]:
                d["source"] = label
        if limit is not None and label not in limit and sdir.name not in limit:
            continue
        idx["sources"][label] = src
        if label not in idx["order"]:
            idx["order"].append(label)
    # 稳定的角色顺序（展示/状态/同分排序用）
    order = sorted(idx["order"], key=lambda lb: (
        ROLE_ORDER.index(idx["sources"][lb]["role"])
        if idx["sources"][lb]["role"] in ROLE_ORDER else len(ROLE_ORDER), lb))
    idx["order"] = order
    return idx


def role_sources(idx, role):
    return [src for src in idx["sources"].values() if src.get("role") == role]


def existing_docs(idx, only_sources=None):
    """返回全部存在原文的文档（options: 指定 source 列表）。"""
    out = []
    for label in idx.get("order") or list(idx["sources"].keys()):
        if only_sources and label not in only_sources:
            continue
        src = idx["sources"][label]
        for d in src.get("docs", []):
            if d.get("exists"):
                out.append(d)
    return out
