#!/usr/bin/env python3
"""机械状态指纹（v1.62 增量5，只读派生）。

用途只有一个：给探索候选做**新颖度次级排序**——同一风险级下，没见过的页面状态
排前面；并可把已见指纹集合写进前沿报告。它**不是**增量键、不参与任何停机条件。

指纹 = hash(语义元素集合 + 路由 + 存储签名)：

- 语义元素集合从 `browser_observer` 的既有输出派生（controls / constraints /
  status_words / ids / list_params / links），**不另起平行 DOM 遍历**；
- 路由只保留 origin + path + 参数**名**，不保留参数值（同一个列表页换筛选值不应算
  新状态，否则指纹会把"输入变化"误报成"新状态"）；
- 存储签名只含 key 名与值长度（`browser_observer.js` 只读采集，不点击、不写入）。

三条红线（与方案一致，测试锁定）：
1. 指纹**不进增量键**、**不新增停机条件**——本模块不 import exploration/iteration 的
   判定函数，只提供纯函数；
2. 对 `gate.signal_probe.sampled` 单元与必选遍历单元**一律不去重**——`order_candidates`
   只排序、不剔除任何行；
3. 存储签名采集保持只读。
"""
from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qsl, urlsplit

DEFAULT_RISK_RANK = {"high": 0, "medium": 1, "low": 2}


def _route_key(url):
    """origin + path + 参数名（不含参数值）→ 稳定路由键。"""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    names = sorted({name for name, _ in parse_qsl(parts.query, keep_blank_values=True)})
    return f"{parts.scheme}://{parts.netloc}{parts.path}?{'&'.join(names)}"


def _element_signature(surface):
    """只取稳定特征，忽略会随输入变化的取值（如 list_params.value）。"""
    surface = surface if isinstance(surface, dict) else {}

    def rows(key):
        value = surface.get(key)
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    elements = {
        "controls": sorted(
            [str(i.get("selector") or ""), str(i.get("tag") or ""),
             str(i.get("role") or ""), str(i.get("name") or ""), str(i.get("kind") or "")]
            for i in rows("controls")),
        "constraints": sorted(
            [str(i.get("selector") or ""), str(i.get("tag") or ""), str(i.get("type") or ""),
             str(i.get("min") or ""), str(i.get("max") or ""),
             str(i.get("minlength") or ""), str(i.get("maxlength") or "")]
            for i in rows("constraints")),
        "status_words": sorted(str(i.get("word") or "") for i in rows("status_words")),
        "ids": sorted(str(i.get("template") or "") for i in rows("ids")),
        "list_params": sorted(
            [str(i.get("name") or ""), str(i.get("kind") or "")] for i in rows("list_params")),
    }
    links = surface.get("links") if isinstance(surface.get("links"), dict) else {}
    elements["edges"] = sorted(str(i.get("to") or "") for i in
                               (links.get("edges") or []) if isinstance(i, dict))
    elements["shared_apis"] = sorted(str(i.get("path") or "") for i in
                                     (links.get("shared_apis") or []) if isinstance(i, dict))
    return elements


def storage_signature(storage):
    """{"local": [{key,length}], "session": [...]} → 稳定签名（只含 key 与长度）。"""
    storage = storage if isinstance(storage, dict) else {}

    def rows(key):
        value = storage.get(key)
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    return {
        "local": sorted([str(i.get("key") or ""), int(i.get("length") or 0)] for i in rows("local")),
        "session": sorted([str(i.get("key") or ""), int(i.get("length") or 0)]
                          for i in rows("session")),
    }


def fingerprint(surface=None, url="", storage=None):
    """确定性状态指纹：同输入永远同值；元素/路由/存储任一变化才变。"""
    surface = surface if isinstance(surface, dict) else {}
    if storage is None:
        storage = surface.get("storage") or {}
    blob = {
        "route": _route_key(url or surface.get("url") or ""),
        "elements": _element_signature(surface),
        "storage": storage_signature(storage),
    }
    raw = json.dumps(blob, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "FP-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def novelty_rank(value, seen):
    """0=未见过的指纹 / 1=已见或无指纹。无指纹按中性处理，不伪造新颖度。"""
    fp = str(value or "").strip()
    if not fp:
        return 1
    return 0 if fp not in set(seen or ()) else 1


def order_candidates(rows, seen_fingerprints=None, risk_rank=None, id_key="id"):
    """风险（主）→ 指纹新颖度（次）→ ID；**只排序，不剔除任何行**。

    `rows` 中带 `fingerprint` 的项参与新颖度比较；不带的无影响（与旧顺序一致）。
    `signal_probe.sampled` 与必选遍历单元不做任何特殊豁免——它们本就不会被删，
    这里也不删——排序不等于去重。
    """
    ranks = dict(DEFAULT_RISK_RANK)
    if risk_rank:
        ranks.update(risk_rank)
    seen = set(seen_fingerprints or ())

    def key(row):
        return (ranks.get(str(row.get("risk") or "medium"), 1),
                novelty_rank(row.get("fingerprint"), seen),
                str(row.get(id_key) or ""))

    return sorted(rows, key=key)
