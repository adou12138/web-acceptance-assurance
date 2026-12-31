#!/usr/bin/env python3
"""assertion_mutation.py — 断言杀伤率：证明"断言真的会报警"。

为什么需要它：假绿是「测了很多却只发现几个」最体面的成因。断言写得根本不会响，跑
多少次都是绿的，而报告上一切正常。防御只有一个办法——往被测逻辑里注入一个已知故障，
看断言有没有抓住它。抓不住就是断言无效，不是产品没问题。

三条纪律：
- **抽样由哈希决定，不由执行者指定**。否则会专挑容易的断言去验证，等于自证。
- 只对**支撑结论的断言**抽样（required=true），不对全部断言铺一遍——成本换不来等值收益。
- 覆盖不到的断言明确标 `unverified`，其支撑的结论压「待核实」；这条只压那个结论，
  不压整批（否则又变成"诚实登记反被罚"）。

用法：
    python scripts/assertion_mutation.py --assertions a.json --records r.json --sample-rate 0.5
    python scripts/assertion_mutation.py --assertions a.json --records r.json --enforce

输入：
    a.json = [{"id": "AS-01", "case_id": "TC-1", "check": "保存后标题读回",
               "required": true}, ...]
    r.json = {"AS-01": {"mutation": "把标题长度改到 5001 字", "observed": "仍显示保存成功",
                        "caught": true, "evidence": "/abs/path.png"}, ...}

`caught=true` 表示断言在注入故障后**失败**了——也就是它真的会响。
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

DEFAULT_SAMPLE_RATE = 0.5
DEFAULT_MIN_KILL_RATE = 0.8

# v1.62 增量6：关键断言加权。权重**只从已登记事实机械派生**（这三个字段由执行
# 台账/对抗 plan 产生），不接受任何智能体自标语义标签（importance/criticality 之类
# 一律忽略）——否则"给容易的断言标关键"就能稀释样本。
CRITICAL_PATH_TYPES = {"permission", "data_consistency"}
WEIGHT_FACT_FIELDS = ("path_type", "surface_risk", "oracle_source")
WEIGHT_LINK_FIELDS = ("surf_id", "adv_id", "oracle_ref", "attempt_id")


def _sample_key(ident, seed=""):
    return hashlib.sha256(f"{seed}|{ident}".encode("utf-8")).hexdigest()


def derive_weight(item):
    """从单条断言的已登记事实派生权重（>=1）。无事实字段时恒为 1。"""
    weight = 1
    if str(item.get("path_type") or "") in CRITICAL_PATH_TYPES:
        weight += 2
    if str(item.get("surface_risk") or "").lower() == "high":
        weight += 2
    if str(item.get("oracle_source") or "") == "independent":
        weight += 1
    return weight


def _text(value):
    return str(value or "").strip()


def _design_index(design):
    """索引真实 case-data：TC→scenario/path→路径类型；不根据标题猜路径。"""
    index = {"cases": {}, "paths": {}}
    if not isinstance(design, dict):
        return index
    cases = design.get("testcases")
    if not isinstance(cases, list):
        cases = design.get("cases")
    for tc in cases or []:
        if isinstance(tc, dict) and _text(tc.get("id")):
            index["cases"].setdefault(_text(tc["id"]), []).append(tc)
    for scenario in design.get("scenarios") or []:
        if not isinstance(scenario, dict) or not isinstance(scenario.get("paths"), dict):
            continue
        scenario_id = _text(scenario.get("id"))
        for path_type, entries in scenario["paths"].items():
            for path in entries or []:
                if isinstance(path, dict) and _text(path.get("id")):
                    index["paths"].setdefault(_text(path["id"]), []).append({
                        "scenario_id": scenario_id, "path_type": str(path_type)})
    return index


def _plan_index(plan):
    """兼容根对象与 {adversarial: plan} 两种既有封装。"""
    if isinstance(plan, dict) and isinstance(plan.get("adversarial"), dict):
        plan = plan["adversarial"]
    index = {"surfaces": {}, "obligations": {}, "oracles": {}}
    if not isinstance(plan, dict):
        return index
    for key, field in (("surfaces", "surfaces"), ("obligations", "obligations"),
                       ("oracles", "oracles")):
        for row in plan.get(key) or []:
            if isinstance(row, dict) and _text(row.get("id")):
                index[field].setdefault(_text(row["id"]), []).append(row)
    return index


def _ledger_events(ledger):
    if isinstance(ledger, dict) and ledger.get("kind") == "FINISH":
        rows = [ledger]
    else:
        rows = ledger.get("events") if isinstance(ledger, dict) else ledger
        if not isinstance(rows, list):
            rows = ledger.get("records") if isinstance(ledger, dict) else []
    return [event for event in rows or []
            if isinstance(event, dict) and event.get("kind") == "FINISH"]


def _candidate(field, value, source, source_id, rank=0, **links):
    if not _text(value):
        return None
    return {"field": field, "value": _text(value), "source": source,
            "source_id": _text(source_id), "rank": rank,
            **{k: v for k, v in links.items() if v}}


def _event_matches(item, events, plan_idx):
    """显式 attempt/adv/oracle 键优先；未命中时不借用同 case 的其他执行。"""
    case_id, attempt_id = _text(item.get("case_id")), _text(item.get("attempt_id"))
    adv_id, oracle_ref = _text(item.get("adv_id")), _text(item.get("oracle_ref"))
    if attempt_id:
        return ([e for e in events if _text(e.get("attempt_id")) == attempt_id],
                "attempt_id", 100)
    if adv_id:
        return ([e for e in events if _text(e.get("adv_id")) == adv_id], "adv_id", 90)
    if oracle_ref:
        adv_ids = {_text(o.get("id")) for rows in plan_idx["obligations"].values()
                   for o in rows if _text(o.get("oracle_ref")) == oracle_ref}
        return ([e for e in events if _text(e.get("adv_id")) in adv_ids],
                "oracle_ref", 80)
    if not case_id:
        return [], "unlinked", 0
    linked = [e for e in events if _text(e.get("case_id")) == case_id]
    check = _text(item.get("check"))
    if check:
        exact = [event for event in linked
                 if any(isinstance(a, dict) and _text(a.get("check")) == check
                        for a in event.get("assertions") or [])]
        if exact:
            return exact, "assertion_check", 70
    return linked, "case_id", 10


def _attack_surface_index(surface):
    """索引 controls/entries 明确登记的 surf_id→risk；不接受 id 别名或语义推断。"""
    index = {}
    if not isinstance(surface, dict):
        return index
    for container in ("controls", "entries"):
        for row in surface.get(container) or []:
            if not isinstance(row, dict):
                continue
            surf_id, risk = _text(row.get("surf_id")), _text(row.get("risk"))
            if surf_id and risk:
                index.setdefault(surf_id, []).append({
                    "risk": risk, "container": container})
    return index


def _external_candidates(item, design_idx, plan_idx, events, attack_idx):
    candidates = []
    ident, case_id = _text(item.get("id")), _text(item.get("case_id"))
    for field in WEIGHT_FACT_FIELDS:
        own = _candidate(field, item.get(field), "assertion", ident, rank=1000,
                        case_id=case_id)
        if own:
            candidates.append(own)

    for tc in design_idx["cases"].get(case_id, []):
        direct = _candidate("path_type", tc.get("path_type"), "design", case_id,
                            rank=50, case_id=case_id)
        if direct:
            candidates.append(direct)
        path_id = _text(tc.get("path_id"))
        for path in design_idx["paths"].get(path_id, []):
            if (path["scenario_id"] and _text(tc.get("scenario_id"))
                    and path["scenario_id"] != _text(tc.get("scenario_id"))):
                continue
            fact = _candidate("path_type", path["path_type"], "design", case_id,
                              rank=50, case_id=case_id, path_id=path_id,
                              scenario_id=path["scenario_id"])
            if fact:
                candidates.append(fact)

    linked_events, match_kind, match_rank = _event_matches(item, events, plan_idx)
    for event in linked_events:
        event_id = _text(event.get("attempt_id")) or _text(event.get("id"))
        links = {"case_id": _text(event.get("case_id")) or case_id,
                 "event": event_id, "attempt_id": event_id,
                 "adv_id": _text(event.get("adv_id")),
                 "surf_id": _text(event.get("surf_id")), "match": match_kind}
        for field in ("path_type", "oracle_source"):
            fact = _candidate(field, event.get(field), "ledger", event_id or case_id,
                              rank=match_rank, **links)
            if fact:
                candidates.append(fact)

    # surface_risk 来自 plan 或 attack-surface 中显式 SURF.risk；关联键决定优先级。
    surface_refs = []
    direct_surf = _text(item.get("surf_id"))
    if direct_surf:
        surface_refs.append((direct_surf, _text(item.get("adv_id")),
                             _text(item.get("oracle_ref")), "assertion", 100))
    direct_adv = _text(item.get("adv_id"))
    for adv in ([direct_adv] if direct_adv else []):
        for obligation in plan_idx["obligations"].get(adv, []):
            surface_refs.append((_text(obligation.get("surface_ref")), adv,
                                 _text(obligation.get("oracle_ref")), "plan_obligation", 90))
    oracle_ref = _text(item.get("oracle_ref"))
    if oracle_ref:
        for obligations in plan_idx["obligations"].values():
            for obligation in obligations:
                if _text(obligation.get("oracle_ref")) == oracle_ref:
                    surface_refs.append((_text(obligation.get("surface_ref")),
                                         _text(obligation.get("id")), oracle_ref,
                                         "plan_obligation", 80))
    for event in linked_events:
        surf, adv = _text(event.get("surf_id")), _text(event.get("adv_id"))
        event_id = _text(event.get("attempt_id")) or _text(event.get("id"))
        if surf:
            surface_refs.append((surf, adv, oracle_ref, event_id, match_rank))
        for obligation in plan_idx["obligations"].get(adv, []):
            surface_refs.append((_text(obligation.get("surface_ref")), adv,
                                 _text(obligation.get("oracle_ref")) or oracle_ref,
                                 event_id, match_rank))
    seen_refs = set()
    for surf, adv, ref_oracle, origin, ref_rank in surface_refs:
        if not surf or (surf, adv, origin) in seen_refs:
            continue
        seen_refs.add((surf, adv, origin))
        links = {"surf_id": surf, "adv_id": adv, "oracle_ref": ref_oracle,
                 "event": origin if origin.startswith("ATT-") else "",
                 "match": match_kind}
        for surface in plan_idx["surfaces"].get(surf, []):
            fact = _candidate("surface_risk", surface.get("risk"), "plan", surf,
                              rank=ref_rank, **links)
            if fact:
                candidates.append(fact)
        for surface in attack_idx.get(surf, []):
            fact = _candidate("surface_risk", surface["risk"], "attack_surface", surf,
                              rank=ref_rank, container=surface["container"], **links)
            if fact:
                candidates.append(fact)
    return candidates


def _canonical(field, value):
    text = _text(value)
    return text.lower() if field in {"path_type", "surface_risk", "oracle_source"} else text


def _basis_for(field, value, fact):
    prefix = f"{field}={value}"
    if not fact or fact.get("source") == "assertion":
        return prefix
    source = fact.get("source")
    source_id = fact.get("source_id")
    details = []
    if fact.get("path_id"):
        details.append(f"path_id={fact['path_id']}")
    if fact.get("event"):
        details.append(f"event={fact['event']}")
    if fact.get("adv_id"):
        details.append(f"adv_id={fact['adv_id']}")
    if fact.get("surf_id") and field == "surface_risk":
        details.append(f"surf_id={fact['surf_id']}")
    suffix = ", ".join(details)
    return f"{prefix} ({source}:{source_id}{', ' + suffix if suffix else ''})"


def _derive_weight_details(assertions, context=None):
    audit_sources = context is not None
    context = context or {}
    design_idx = _design_index(context.get("design"))
    plan_idx = _plan_index(context.get("plan"))
    events = _ledger_events(context.get("ledger"))
    attack_idx = _attack_surface_index(context.get("attack_surface"))
    source_available = {
        "path_type": context.get("design") is not None or context.get("ledger") is not None,
        "surface_risk": context.get("plan") is not None or context.get("attack_surface") is not None,
        "oracle_source": context.get("ledger") is not None,
    }
    weights, sources, conflicts, unresolved = {}, {}, [], []
    for item in assertions:
        ident = _text(item.get("id"))
        candidates = _external_candidates(item, design_idx, plan_idx, events, attack_idx)
        enriched, provenance = dict(item), {}
        for field in WEIGHT_FACT_FIELDS:
            field_candidates = [c for c in candidates if c["field"] == field]
            own = [c for c in field_candidates if c["source"] == "assertion"]
            external = [c for c in field_candidates if c["source"] != "assertion"]
            conflict = None
            if own:
                selected = own[0]
                own_value = _canonical(field, selected["value"])
                different = [c for c in external
                             if _canonical(field, c["value"]) != own_value]
                if different:
                    conflict = {
                        "assertion_id": ident, "case_id": _text(item.get("case_id")),
                        "field": field, "selected": selected["value"],
                        "selection": "assertion_explicit",
                        "alternatives": sorted({c["value"] for c in different}),
                        "candidates": field_candidates,
                    }
            elif external:
                # 同关联强度的多值不能任选；较低强度事实只作冲突披露，不覆盖高优先来源。
                top_rank = max(c["rank"] for c in external)
                top = [c for c in external if c["rank"] == top_rank]
                top_values = {_canonical(field, c["value"]) for c in top}
                top_ambiguous = len(top_values) > 1
                selected = None if top_ambiguous else top[0]
                distinct = {_canonical(field, c["value"]) for c in external}
                if top_ambiguous or len(distinct) > 1:
                    conflict = {
                        "assertion_id": ident, "case_id": _text(item.get("case_id")),
                        "field": field,
                        "selected": selected["value"] if selected else None,
                        "selection": ("highest_rank_unique" if selected
                                      else "unresolved_same_rank_conflict"),
                        "alternatives": sorted({c["value"] for c in external
                                                if selected is None
                                                or _canonical(field, c["value"])
                                                != _canonical(field, selected["value"])}),
                        "candidates": field_candidates,
                    }
            else:
                selected = None
            if conflict:
                conflicts.append(conflict)
            if selected is not None:
                enriched[field] = selected["value"]
                provenance[field] = selected
            else:
                enriched.pop(field, None)
                if context and not field_candidates and source_available[field]:
                    unresolved.append({
                        "assertion_id": ident, "case_id": _text(item.get("case_id")),
                        "field": field,
                        "reason": "no_reliable_linked_fact",
                    })
                elif context and conflict and not own:
                    unresolved.append({
                        "assertion_id": ident, "case_id": _text(item.get("case_id")),
                        "field": field, "reason": "conflicting_linked_facts",
                    })

        weight = derive_weight(enriched)
        weights[ident] = weight
        if weight > 1 or (audit_sources and provenance):
            reasons, facts = [], []
            checks = (
                ("path_type", str(enriched.get("path_type") or "") in CRITICAL_PATH_TYPES),
                ("surface_risk", str(enriched.get("surface_risk") or "").lower() == "high"),
                ("oracle_source", str(enriched.get("oracle_source") or "") == "independent"),
            )
            for field, applies in checks:
                if field not in provenance and not applies:
                    continue
                value = enriched[field]
                fact = provenance.get(field) or {
                    "field": field, "value": value,
                    "source": "assertion", "source_id": ident}
                if applies:
                    reasons.append(_basis_for(field, value, fact))
                facts.append({**fact, "contribution": applies})
            sources[ident] = {"weight": weight, "basis": reasons, "facts": facts}
    return weights, sources, conflicts, unresolved


def derive_weights(assertions, context=None):
    """返回 (weights, sources)；冲突/未解析明细由 analyse 统一披露。"""
    weights, sources, _, _ = _derive_weight_details(assertions, context)
    return weights, sources


def _weight_source_notes(context):
    notes = []
    if not context:
        return notes
    if context.get("plan") is not None:
        notes.append("ORC.source=REQ/AC/contract/invariant/req_issue 是判据来源类别，"
                     "不是 oracle_source=independent；未据此增加 oracle 权重。")
    if context.get("attack_surface") is not None:
        notes.append("attack-surface 仅采用 controls/entries 中同时显式给出 surf_id 与 risk "
                     "的记录；浏览器观察产物没有这些字段时，未从名称或 selector 推断风险。")
    return notes


def select_sample(assertions, rate=DEFAULT_SAMPLE_RATE, seed="", weights=None, context=None):
    """按哈希排序取前 rate 比例：同一批输入永远得到同一批抽样，但不由人挑。

    v1.62 加权：有关键事实的断言排在前面（权重降序），同等权重仍按哈希排序。
    权重全为 1（无关键事实字段）时排序退化为纯哈希升序——**与旧版完全一致**，
    所以"权重置 1 即回退均匀抽样"是机械成立的。
    """
    if not 0 < rate <= 1:
        raise ValueError("sample_rate 必须在 (0, 1] 内")
    required = [item for item in assertions if item.get("required", True)]
    if weights is None:
        weights = derive_weights(required, context)[0]
    ordered = sorted(required, key=lambda item: (
        -int(weights.get(item["id"], 1)), _sample_key(item["id"], seed)))
    count = max(1, round(len(ordered) * rate)) if ordered else 0
    return ordered[:count]


def _sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_evidence_refs(value):
    """按执行台账既有约定核对本地证据引用：绝对路径、文件存在、可选 sha256 一致。

    返回 (有效引用列表, 问题原因列表)。空引用/相对路径/不存在文件/哈希不符均不构成证据。
    """
    if value is None:
        return [], ["evidence_missing"]
    items = value if isinstance(value, list) else [value]
    if not items:
        return [], ["evidence_missing"]
    refs, problems = [], []
    for item in items:
        expected_sha = None
        if isinstance(item, str):
            raw_path = item
        elif isinstance(item, dict):
            raw_path = item.get("path") or item.get("file")
            expected_sha = item.get("sha256")
        else:
            raw_path, expected_sha = None, None
        text = str(raw_path or "").strip()
        if not text:
            problems.append("evidence_empty")
            continue
        path = Path(text)
        if not path.is_absolute():
            problems.append("evidence_not_absolute")
            continue
        if not path.is_file():
            problems.append("evidence_missing_file")
            continue
        if path.stat().st_size == 0:
            problems.append("evidence_empty_file")
            continue
        actual_sha = _sha256_file(path)
        if expected_sha is not None:
            expected = str(expected_sha).strip()
            if expected.lower().startswith("sha256:"):
                expected = expected[7:]
            if expected.lower() != actual_sha:
                problems.append("evidence_hash_mismatch")
                continue
        refs.append({"path": str(path.resolve()), "sha256": actual_sha})
    return refs, problems


def _observed_value(record):
    observed = record.get("observed")
    if isinstance(observed, dict):
        observed = (observed.get("value") or observed.get("actual")
                    or observed.get("text") or observed.get("observation"))
    if isinstance(observed, list):
        observed = "；".join(str(v) for v in observed if v is not None)
    return str(observed).strip() if observed is not None else ""


def _observed_is_specific(text):
    """拒绝空壳与仅“保存成功/页面正常”等成功提示；具体差异/实际值才可核对。"""
    if not text:
        return False
    compact = re.sub(r"[\s。.!！]+", "", text.lower())
    if compact in {"成功", "操作成功", "提交成功", "保存成功", "请求成功", "页面正常",
                   "正常", "通过", "ok", "success", "passed", "pass"}:
        return False
    if re.fullmatch(r"(?:仍?显示|页面|提示|操作|提交|保存|请求|接口|执行)*"
                    r"[^，,。;；:：]{0,10}(?:成功|正常|通过)", text.strip()):
        return False
    return True


def _record_evidence_verdict(item, record):
    """核对一条变异记录能否支持其声明；返回 (ok, reason, evidence_refs, observed)。"""
    ident = item["id"]
    for key in ("assertion_id", "target_assertion_id"):
        if record.get(key) is not None and str(record.get(key)).strip() != ident:
            return False, f"wrong_object:{key}", [], None
    if item.get("case_id") and record.get("case_id") is not None \
            and str(record.get("case_id")).strip() != str(item["case_id"]).strip():
        return False, "wrong_object:case_id", [], None
    for key in ("object_id", "object"):
        if item.get(key) is not None and record.get(key) is not None \
                and str(item.get(key)).strip() != str(record.get(key)).strip():
            return False, f"wrong_object:{key}", [], None
    caught = record.get("caught")
    matched = record.get("assertion_matched", record.get("observed_matched",
                                                         record.get("matched")))
    if isinstance(matched, bool) and matched is caught:
        # caught=true 表示断言失败；matched 同步为 true 或 caught=false 却 matched=false 均冲突
        return False, "explicit_conflict:matched", [], None
    for key in ("observed_matches", "matches_expected"):
        if record.get(key) is False:
            return False, f"explicit_conflict:{key}", [], None
    if record.get("evidence_conflict") is True or record.get("contradicts_claim") is True \
            or record.get("observed_conflict") is True:
        return False, "explicit_conflict:declared", [], None
    outcome = str(record.get("observed_outcome") or record.get("outcome") or "").strip().lower()
    if caught and outcome in {"survived", "missed", "not_caught", "未检出"}:
        return False, "explicit_conflict:observed_outcome", [], None
    if not caught and outcome in {"caught", "killed", "detected", "已检出"}:
        return False, "explicit_conflict:observed_outcome", [], None
    observed = _observed_value(record)
    if not _observed_is_specific(observed):
        return False, "observed_missing_or_only_success_prompt", [], observed
    raw_evidence = record.get("evidence")
    raw_items = raw_evidence if isinstance(raw_evidence, list) else [raw_evidence]
    expected_obj = (item.get("object_id") or item.get("object")
                    or record.get("object_id") or record.get("object"))
    for ref in raw_items:
        if not isinstance(ref, dict):
            continue
        for key in ("assertion_id", "target_assertion_id"):
            if ref.get(key) is not None and str(ref.get(key)).strip() != ident:
                return False, f"wrong_object:evidence_{key}", [], observed
        ref_obj = ref.get("object_id") or ref.get("object")
        if expected_obj is not None and ref_obj is not None \
                and str(expected_obj).strip() != str(ref_obj).strip():
            return False, "wrong_object:evidence_object", [], observed
    refs, ref_problems = _normalize_evidence_refs(raw_evidence)
    if ref_problems or not refs:
        return False, (ref_problems[0] if ref_problems else "evidence_missing"), [], observed
    return True, None, refs, observed


def analyse(assertions, records, rate=DEFAULT_SAMPLE_RATE, min_kill_rate=DEFAULT_MIN_KILL_RATE,
            seed="", context=None):
    if not isinstance(assertions, list) or not assertions:
        raise ValueError("assertions 必须为非空数组")
    seen = set()
    cleaned, weight_rows = [], []
    for index, item in enumerate(assertions):
        if not isinstance(item, dict):
            raise ValueError(f"assertions[{index}] 必须为对象")
        ident = str(item.get("id") or "").strip()
        if not ident:
            raise ValueError(f"assertions[{index}] 缺 id")
        if ident in seen:
            raise ValueError(f"assertions[{index}].id 重复：{ident}")
        seen.add(ident)
        row = {"id": ident, "case_id": str(item.get("case_id") or ""),
               "check": str(item.get("check") or ""),
               "required": bool(item.get("required", True))}
        for key in WEIGHT_FACT_FIELDS:
            if item.get(key) is not None:
                row[key] = item[key]
        weight_row = dict(row)
        for key in WEIGHT_LINK_FIELDS:
            if item.get(key) is not None:
                weight_row[key] = item[key]
        cleaned.append(row)
        weight_rows.append(weight_row)
    if records is None:
        records = {}
    if not isinstance(records, dict):
        raise ValueError("records 必须为 {断言ID: 验证记录} 对象")

    weights, weight_sources, conflicts, unresolved = _derive_weight_details(weight_rows, context)
    sample = select_sample(cleaned, rate, seed, weights, context)
    results, killed, survived, missing = [], 0, [], []
    unverified, unverified_reasons = [], {}
    claimed_killed = 0
    evaluated = 0
    for item in sample:
        record = records.get(item["id"])
        if not isinstance(record, dict):
            missing.append(item["id"])
            results.append({**item, "status": "unverified",
                            "reason": "missing_record"})
            continue
        caught = record.get("caught")
        if not isinstance(caught, bool):
            raise ValueError(f"records.{item['id']}.caught 必须为布尔值")
        if not str(record.get("mutation") or "").strip():
            raise ValueError(f"records.{item['id']}.mutation 不能为空（注入要可复现）")
        evaluated += 1
        if caught:
            claimed_killed += 1
        ok, reason, evidence_refs, observed = _record_evidence_verdict(item, record)
        claimed_status = "killed" if caught else "survived"
        if not ok:
            unverified.append(item["id"])
            unverified_reasons[item["id"]] = reason
            results.append({**item, "status": "unverified", "claimed_status": claimed_status,
                            "reason": reason, "mutation": record["mutation"],
                            **({"observed": observed} if observed else {})})
            continue
        if caught:
            killed += 1
            results.append({**item, "status": "killed", "mutation": record["mutation"],
                            "observed": observed, "evidence": evidence_refs})
        else:
            survived.append(item["id"])
            results.append({**item, "status": "survived", "mutation": record.get("mutation", ""),
                            "observed": observed, "evidence": evidence_refs})

    unsampled = [item["id"] for item in cleaned
                 if item.get("required", True) and item["id"] not in {s["id"] for s in sample}]
    verified = killed + len(survived)
    # 缺证项既不得进入已证实检出分子，也不得被移出分母制造 100%；未提供记录仍单列 missing。
    kill_rate = round(killed / evaluated, 4) if evaluated else None

    gaps = []
    if not sample:
        gaps.append({"code": "no_required_assertion",
                     "message": "没有 required 断言可供验证：结论没有任何会报警的断言支撑"})
    if missing:
        gaps.append({"code": "assertion_unverified",
                     "message": f"{len(missing)} 条抽中但没做变异验证：{missing[:6]}"})
    if unverified:
        detail = "；".join(f"{ident}:{unverified_reasons.get(ident)}" for ident in unverified[:6])
        gaps.append({"code": "assertion_evidence_unverified",
                     "message": f"{len(unverified)} 条变异声明缺少可核对证据/对象不符/显式冲突，"
                                f"不计入已证实检出但保留在分母：{detail}"})
    if survived:
        gaps.append({"code": "assertion_survived_mutation",
                     "message": f"{len(survived)} 条断言在注入已知故障后仍然通过（假绿）："
                                f"{survived[:6]}"})
    if kill_rate is not None and kill_rate < min_kill_rate:
        gaps.append({"code": "kill_rate_low",
                     "message": f"杀伤率 {kill_rate} 低于下限 {min_kill_rate}："
                                "断言不足以支撑「通过」"})

    limitations = []
    if unverified:
        limitations.append("存在只给 caught 声明或成功提示/空壳证据的旧格式记录：仅如实披露为未核实，"
                           "不得据其写「通过」")
    return {
        "total_assertions": len(cleaned),
        "required_assertions": sum(1 for item in cleaned if item.get("required", True)),
        "sample_rate": rate,
        "sampled": len(sample),
        "sampled_ids": [item["id"] for item in sample],
        "evaluated": evaluated,
        "verified": verified,
        "claimed_killed": claimed_killed,
        "killed": killed,
        "survived": survived,
        "missing": missing,
        "unverified": unverified,
        "unverified_reasons": unverified_reasons,
        "kill_rate": kill_rate,
        "min_kill_rate": min_kill_rate,
        "unsampled_required": unsampled,
        "weighted": any(value > 1 for value in weights.values()),
        "weights": dict(sorted(weights.items())),
        "weight_sources": weight_sources,
        "weight_conflicts": conflicts,
        "weight_unresolved": unresolved,
        "weight_source_notes": _weight_source_notes(context or {}),
        "results": results,
        "gaps": gaps,
        "limitations": limitations,
        "verdict_ceiling": "待核实" if gaps else "通过",
        "scope": ("只证明抽样断言会报警，不证明断言覆盖了该覆盖的东西；"
                  "未抽中的断言标未验证，其支撑的结论不得写「通过」；"
                  "caught 声明需具体 observed 与可核对本地证据支持，缺证/错对象/冲突声明不进入已证实检出"),
    }


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _read_ledger(path):
    """执行台账兼容 JSONL、整体 JSON 数组及 {events: [...]}。"""
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        events = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"ledger 第 {line_number} 行不是合法 JSON：{exc}") from exc
        return events


def main(argv=None):
    parser = argparse.ArgumentParser(description="断言杀伤率（变异/故障注入验证）")
    parser.add_argument("--assertions", required=True)
    parser.add_argument("--records", help="验证记录 {断言ID: {mutation, observed, caught, "
                                          "evidence(绝对路径/list/{path,sha256})}}；"
                                          "缺证据/错对象/冲突声明记未核实")
    parser.add_argument("--design", help="可选：case-data，经 TC.scenario_id/path_id 派生 path_type")
    parser.add_argument("--attack-surface",
                        help="可选：attack-surface.json；仅采用 controls/entries 的显式 surf_id+risk")
    parser.add_argument("--ledger", help="可选：events.jsonl 或执行记录 JSON，仅取 FINISH 事实")
    parser.add_argument("--plan", help="可选：adversarial-plan.json，经 ADV/SURF 派生 surface_risk")
    parser.add_argument("--sample-rate", type=float, default=DEFAULT_SAMPLE_RATE)
    parser.add_argument("--min-kill-rate", type=float, default=DEFAULT_MIN_KILL_RATE)
    parser.add_argument("--seed", default="", help="抽样种子（跨轮次复现同一批抽样）")
    parser.add_argument("--emit-json")
    parser.add_argument("--enforce", action="store_true")
    args = parser.parse_args(argv)
    assertions = _read_json(args.assertions)
    records = _read_json(args.records) if args.records else {}
    context = {}
    for key, path in (("design", args.design), ("attack_surface", args.attack_surface),
                      ("plan", args.plan)):
        if path:
            context[key] = _read_json(path)
    if args.ledger:
        context["ledger"] = _read_ledger(args.ledger)
    result = analyse(assertions, records, args.sample_rate, args.min_kill_rate,
                     args.seed, context or None)
    if args.emit_json:
        Path(args.emit_json).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.enforce and result["gaps"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
