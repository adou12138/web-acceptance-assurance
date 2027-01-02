#!/usr/bin/env python3
"""现场字段信号 → 追查观察 → 裁决条目（S3）。

从采集记录（collection.jsonl）里**实际采集字段**提取两类通用观察，不要求无关用例
填写这些字段，也不凭固定题面文案判断：

1. 同对象操作前后选择丢失与可核实复跑开销（``selection`` 采集块）
   - 采集块：``object_id`` / ``operation`` / ``before`` / ``after``，可选
     ``settled_after``（等待稳定后的读数）、``restored_after_wait``（延迟后恢复）、
     ``clear_trigger`` / ``expected_clear``（合法清空来源）、``rerun``
     （``{"observed": true, "extra_clicks": N}``，真实复跑并计数额外操作）。
   - 正常延迟（终态恢复选择）与合法清空（显式清空/切换对象/预期内清空）只记录为
     ``closed`` 并写明关闭理由，不生成风险/建议；仅声明丢失但未实测复跑开销的记
     ``pending_verification``（风险待补证 + 下一步）；实际复跑并计数到额外操作的记
     ``confirmed_extra_operation``，带 ``impact_observed=true``（复用 S2 口径：
     有证据的实际操作负担才进入体验建议）。
2. 规则提示与现场读回不全（``rule_hint`` 采集块）
   - 采集块：``object_id`` / ``hint_text`` / ``hint_source`` / ``expected_fields``，
     可选显式规则 ``rule`` 与 ``readback``（``source`` / ``independent`` / ``scope`` /
     ``value`` 或 ``fields`` / ``missing_fields`` / ``evidence``）。
   - 复用 ``observation_review.adjudicate_rule_readback`` 的缺口与反证动作：读回缺
     字段/缺范围/非独立/缺证据或提示非明确适用规则时只作待补证风险，附下一步；
     只有显式适用规则且同范围独立读回矛盾时标 ``confirmed_rule_conflict``，仍交由
     裁决阶段复核，不自动生成产品缺陷。完整一致的读回关闭。

采集块可写在 ``observed`` 的别名键（selection_check/rule_hint_check 等）或
``observed.field_observations`` 列表中；``observation_to_lead.convert`` 已支持把
现场采集块写入该列表并附 lead。

去重：同一对象/页面/操作（规则信号再加入提示文本或规则 ID）归并为一条观察，
合并证据引用与出现次数；开放状态优先于已关闭，避免重复信号重复计数。
证据：每条观察携带采集记录 ID 与证据路径；生成的裁决条目用 ``signal_ref`` 指向
观察 ID，``phase_gate.check_adjudications`` / ``delivery_bundle`` 据此核对是否有
去向，未进入交付的高价值信号会被拦下而不是静默消失。

用法：
    python scripts/field_signals.py extract --collection collection.jsonl [--out field-signals.json]
    python scripts/field_signals.py apply --collection collection.jsonl --findings findings.jsonl [--out out.jsonl]
    python scripts/field_signals.py check --collection collection.jsonl --findings findings.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adjudication_semantics as sem  # noqa: E402
import observation_review as obr  # noqa: E402

SCHEMA = "field-signals/1"
TOOL_VERSION = "1.0"

SELECTION_KEYS = ("selection_check", "selection_observation", "selection_trace",
                  "selection_after_operation")
RULE_KEYS = ("rule_hint_check", "rule_hint_readback", "rule_prompt_readback",
             "rule_readback_observation")
LIST_KEYS = ("field_observations", "field_observation", "field_checks")
SELECTION_KINDS = {"selection", "selection_check", "selection_lost", "selection_lost_on_operation"}
RULE_KINDS = {"rule_hint", "rule_hint_readback", "rule_prompt", "rule_readback",
              "rule_hint_readback_incomplete"}

SELECTION_SIGNAL = "selection_lost_on_operation"
RULE_SIGNAL = "rule_hint_readback_incomplete"

# 合法清空来源（显式清空/删除/切换对象/重置等），只认采集字段声明的结构化来源。
LEGIT_CLEAR_TRIGGERS = {
    "delete", "deleted", "remove", "removed", "reset", "clear", "cleared",
    "explicit_clear", "switch_object", "object_switched", "object_changed",
    "filter_reset", "form_reset",
}
STATUS_RANK = {"confirmed_extra_operation": 3, "confirmed_rule_conflict": 3,
               "pending_verification": 2, "closed": 1}
READBACK_GAP_PREFIX = "readback"


def _text(value):
    return str(value).strip() if value is not None else ""


def _first_int(mapping, keys):
    for key in keys:
        value = mapping.get(key)
        if type(value) is int and value >= 0:
            return key, value
    return None, None


def _selection_count(value):
    if isinstance(value, bool) or value is None:
        return None
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, (list, tuple, set)):
        return len(value)
    if isinstance(value, dict):
        for key in ("selected", "selected_ids", "items", "rows", "values", "checked"):
            if key in value:
                return _selection_count(value.get(key))
        for key in ("count", "selected_count", "total"):
            if type(value.get(key)) is int and value.get(key) >= 0:
                return value[key]
        return None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _object_of(value):
    if isinstance(value, dict):
        for key in ("object_id", "object", "record_id"):
            text = _text(value.get(key))
            if text:
                return text
    return ""


def _block_kind(item):
    kind = _text(item.get("kind") or item.get("signal") or item.get("signal_kind")
                 or item.get("type")).lower()
    if kind in SELECTION_KINDS:
        return "selection"
    if kind in RULE_KINDS:
        return "rule_hint"
    if any(k in item for k in ("before", "after", "settled_after")):
        return "selection"
    if any(k in item for k in ("hint_text", "hint", "rule", "readback")):
        return "rule_hint"
    return None


def _iter_blocks(record):
    observed = record.get("observed")
    if not isinstance(observed, dict):
        return
    for key, value in observed.items():
        if key in SELECTION_KEYS and isinstance(value, dict):
            yield "selection", value
        elif key in RULE_KEYS and isinstance(value, dict):
            yield "rule_hint", value
        elif key in LIST_KEYS and isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    kind = _block_kind(item)
                    if kind:
                        yield kind, item


def _record_id(record):
    return _text(record.get("id") or record.get("record_id"))


def _record_evidence(record):
    paths = []
    raw = record.get("evidence_paths") or []
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, list):
        for value in raw:
            text = _text(value)
            if text and text not in paths:
                paths.append(text)
    refs = []
    ident = _record_id(record)
    if ident:
        refs.append(ident)
    for path in paths:
        if path not in refs:
            refs.append(path)
    return ident, paths, refs


def _signal_id(dedupe_key):
    return "FSO-" + hashlib.sha1(dedupe_key.encode("utf-8")).hexdigest()[:10].upper()


def _page_url(block, record):
    return _text(block.get("page_url") or record.get("page_url") or record.get("where"))


def _rerun_measure(block):
    rerun = block.get("rerun")
    observed = False
    cost_key, cost = None, None
    if isinstance(rerun, dict):
        observed = (rerun.get("observed") is True or rerun.get("performed") is True
                    or rerun.get("measured") is True)
        cost_key, cost = _first_int(rerun, (
            "extra_clicks", "extra_operations", "extra_steps", "extra_actions",
            "clicks", "operations", "steps", "actions"))
        if cost is not None and cost_key in ("clicks", "operations", "steps", "actions") \
                and rerun.get("extra") is True:
            cost_key = "extra_" + cost_key
    elif type(rerun) is int and rerun >= 0:
        observed = block.get("rerun_observed") is True
        cost_key, cost = "rerun", rerun
    key2, cost2 = _first_int(block, ("rerun_extra_clicks", "rerun_clicks", "rerun_operations",
                                     "rerun_steps"))
    if cost is None and cost2 is not None:
        cost_key, cost = key2, cost2
    if block.get("rerun_observed") is True or block.get("rerun_performed") is True:
        observed = True
    return observed, cost_key, cost


def _selection_observation(block, record):
    uncertainty = _uncertainty_codes(block)
    observer_block = bool(block.get("observer"))
    object_id = _text(block.get("object_id") or block.get("object") or record.get("object_id")
                      or record.get("target_ref") or _record_id(record))
    if not object_id and not uncertainty and not observer_block:
        return None
    object_id = object_id or "UNKNOWN-OBJECT"
    page_url = _page_url(block, record)
    operation = _text(block.get("operation") or block.get("action")
                      or record.get("action_type") or record.get("action_id"))
    before = block.get("before")
    before_count = _selection_count(before)
    if before_count is None and not uncertainty and not observer_block:
        return None
    after_raw = block.get("after")
    after_count = _selection_count(after_raw)
    settled_raw = None
    for key in ("settled_after", "after_settled", "after_wait", "after_terminal"):
        if block.get(key) is not None:
            settled_raw = block.get(key)
            break
    settled_count = _selection_count(settled_raw) if settled_raw is not None else None
    final_count = settled_count if settled_count is not None else after_count
    if uncertainty or (observer_block and (before_count is None or final_count is None)):
        codes = uncertainty or ["snapshot_unmeasurable"]
        ident, paths, refs = _record_evidence(record)
        dedupe_key = "|".join((SELECTION_SIGNAL, page_url, object_id, operation))
        return {
            "id": _signal_id(dedupe_key),
            "schema": SCHEMA,
            "signal_kind": SELECTION_SIGNAL,
            "object_id": object_id,
            "page_url": page_url,
            "operation": operation,
            "dedupe_key": dedupe_key,
            "record_ids": [ident] if ident else [],
            "evidence_paths": paths,
            "evidence_refs": refs,
            "occurrences": 1,
            "measured": {"before": before_count, "after_immediate": after_count,
                         "after_settled": settled_count, "lost": None,
                         "uncertainty": codes},
            "status": "pending_verification",
            "observation": (f"现场采集未能自动判断同一对象 {object_id} 操作「{operation or '未注明'}」"
                            f"前后的选择去向（{'、'.join(codes)}）；保留待核实，"
                            "不把缺失当 0，也不猜测清空意图"),
            "impact": "现场作用域、稳定快照或对象标识不足，选择是否丢失及复跑开销尚待核实（仅潜在风险，未证实）",
            "suggestion": "先补齐同一对象稳定前后快照，再确认是否丢失与复跑开销",
            "impact_observed": False,
            "next_action": _uncertainty_action(codes),
            "close_reason": None,
        }
    if final_count is None:
        return None
    if not before_count:
        return None
    if final_count >= before_count:
        # 没有丢失（含延迟后恢复到原值）：等待后恢复记关闭，否则无信号。
        if (settled_count is not None and after_count is not None
                and after_count < before_count and settled_count >= before_count) \
                or block.get("restored_after_wait") is True:
            close_reason = (f"正常延迟：等待稳定后选择恢复到 {settled_count if settled_count is not None else final_count} 项"
                            "（与操作前一致），不计丢失")
        else:
            return None
    else:
        close_reason = None

    ident, paths, refs = _record_evidence(record)
    dedupe_key = "|".join((SELECTION_SIGNAL, page_url, object_id, operation))
    base = {
        "id": _signal_id(dedupe_key),
        "schema": SCHEMA,
        "signal_kind": SELECTION_SIGNAL,
        "object_id": object_id,
        "page_url": page_url,
        "operation": operation,
        "dedupe_key": dedupe_key,
        "record_ids": [ident] if ident else [],
        "evidence_paths": paths,
        "evidence_refs": refs,
        "occurrences": 1,
        "measured": {"before": before_count,
                     "after_immediate": after_count,
                     "after_settled": settled_count,
                     "lost": max(0, before_count - final_count)},
    }

    if close_reason is None:
        before_object = _object_of(before)
        after_object = _object_of(settled_raw if settled_raw is not None else after_raw)
        trigger = _text(block.get("clear_trigger") or block.get("cleared_by")
                        or block.get("clear_cause")).lower()
        expected_after = _selection_count(block.get("expected_selection_after"))
        if expected_after is not None and expected_after == final_count:
            close_reason = f"清空数量 {final_count} 项与采集时声明的预期一致"
        elif block.get("expected_clear") is True or block.get("legitimate_clear") is True:
            close_reason = "合法清空：采集时声明该操作预期清空选择"
        elif trigger in LEGIT_CLEAR_TRIGGERS:
            close_reason = f"合法清空：操作来源为 {trigger}（预期内清空）"
        elif before_object and after_object and before_object != after_object:
            close_reason = f"合法清空：操作切换到另一对象（{before_object} → {after_object}），原对象选择清空属预期"

    obs_text = (f"同一对象 {object_id} 操作「{operation or '未注明'}」前选择 {before_count} 项，"
                f"操作稳定后为 {final_count} 项（丢失 {max(0, before_count - final_count)} 项）")
    if close_reason is not None:
        base.update({
            "status": "closed",
            "observation": obs_text + "；" + close_reason,
            "impact": None, "suggestion": None, "impact_observed": False,
            "next_action": None, "close_reason": close_reason,
        })
        return base

    rerun_observed, cost_key, cost = _rerun_measure(block)
    suggestion = "操作或刷新后保留同一对象的选择状态，避免复跑时重复选择"
    if rerun_observed and cost is not None and cost > 0:
        base["measured"]["rerun"] = {cost_key: cost}
        base.update({
            "status": "confirmed_extra_operation",
            "observation": obs_text + f"；实测对同一对象复跑需额外 {cost} 次操作（{cost_key}）",
            "impact": f"同一对象复跑需额外 {cost} 次操作（已实测计数）",
            "suggestion": suggestion,
            "impact_observed": True,
            "next_action": "已实际复跑核实额外操作；交付后可按建议复核是否保留选择状态",
            "close_reason": None,
        })
        return base
    if rerun_observed and cost == 0:
        close_reason = "复跑实测 0 次额外操作，不构成负担，关闭"
        base.update({
            "status": "closed",
            "observation": obs_text + "；" + close_reason,
            "impact": None, "suggestion": None, "impact_observed": False,
            "next_action": None, "close_reason": close_reason,
        })
        return base
    base.update({
        "status": "pending_verification",
        "observation": obs_text + "；采集未实测复跑开销",
        "impact": (f"选择从 {before_count} 项变为 {final_count} 项，可能导致复跑时需重新选择并再次操作"
                   "（仅潜在影响，尚未实测计数）"),
        "suggestion": suggestion,
        "impact_observed": False,
        "next_action": (f"对同一对象（{object_id}）实际复跑一次并计数重新选择/再次执行的额外操作；"
                        "仅当实测存在额外操作（rerun.observed=true 且有计数）才按体验建议交付，"
                        "未实测前不得报缺陷"),
        "close_reason": None,
    })
    return base


def _same_value(left, right):
    if isinstance(left, dict) and isinstance(right, dict):
        return left == right
    return str(left).strip() == str(right).strip()


def _rule_observation(block, record):
    object_id = _text(block.get("object_id") or block.get("object") or record.get("target_ref")
                      or _record_id(record))
    page_url = _page_url(block, record)
    hint = block.get("hint") if isinstance(block.get("hint"), dict) else {}
    rule = block.get("rule") if isinstance(block.get("rule"), dict) else None
    hint_text = _text(block.get("hint_text") or hint.get("text") or block.get("rule_hint")
                      or (rule or {}).get("text"))
    hint_source = _text(block.get("hint_source") or hint.get("source")
                        or (rule or {}).get("source"))
    uncertainty = _uncertainty_codes(block)
    observer_block = bool(block.get("observer"))
    if not hint_text and not rule and not uncertainty and not observer_block:
        return None
    if uncertainty or (observer_block and not (hint_text or rule)):
        codes = uncertainty or ["hint_or_readback_unavailable"]
        object_id = object_id or "UNKNOWN-OBJECT"
        ident, paths, refs = _record_evidence(record)
        dedupe_part = hint_text or _text((rule or {}).get("id")) or "unverified"
        dedupe_key = "|".join((RULE_SIGNAL, page_url, object_id, dedupe_part))
        return {
            "id": _signal_id(dedupe_key),
            "schema": SCHEMA,
            "signal_kind": RULE_SIGNAL,
            "object_id": object_id,
            "page_url": page_url,
            "operation": _text(block.get("operation") or block.get("action")),
            "hint_text": hint_text,
            "hint_source": hint_source,
            "dedupe_key": dedupe_key,
            "record_ids": [ident] if ident else [],
            "evidence_paths": paths,
            "evidence_refs": refs,
            "occurrences": 1,
            "measured": {"missing_fields": [], "gaps": [], "uncertainty": codes,
                         "expected_fields": [x for x in (block.get("expected_fields") or []) if _text(x)]},
            "status": "pending_verification",
            "observation": (f"现场规则提示/读回未能自动判定（{'、'.join(codes)}）"
                            + (f"：提示「{hint_text}」" if hint_text else "")
                            + "；保留待核实，不自动报缺陷"),
            "impact": "规则提示范围、显式期望字段或同范围读回不足，是否缺字段/不一致尚待核实（仅潜在风险，未证实）",
            "suggestion": "补齐规则提示与现场独立读回范围后再核对",
            "impact_observed": False,
            "next_action": _uncertainty_action(codes),
            "close_reason": None,
        }
    hint_text = hint_text or _text((rule or {}).get("text"))
    readback = block.get("readback") if isinstance(block.get("readback"), dict) else {}
    fields = readback.get("fields") if isinstance(readback.get("fields"), dict) else None
    if fields is None and isinstance(readback.get("value"), dict):
        fields = readback.get("value")
    expected_fields = []
    raw_expected = (block.get("expected_fields") or readback.get("expected_fields")
                    or ((rule or {}).get("scope") or {}).get("fields") or [])
    if isinstance(raw_expected, list):
        expected_fields = [_text(x) for x in raw_expected if _text(x)]
    missing = [_text(x) for x in (readback.get("missing_fields") or []) if _text(x)]
    if isinstance(fields, dict):
        for name in expected_fields:
            if name not in fields or fields.get(name) in (None, "", [], {}):
                if name not in missing:
                    missing.append(name)
    elif expected_fields:
        for name in expected_fields:
            if name not in missing:
                missing.append(name)
    value = readback.get("value")
    if value in (None, "", [], {}) and isinstance(fields, dict) and fields:
        value = dict(fields)
    packet_rule = dict(rule) if rule else {
        "id": _text(block.get("rule_id")) or "UI-HINT",
        "text": hint_text,
        "source": hint_source,
        "applicable": None,
        "scope": readback.get("scope"),
        "expected": block.get("expected", hint.get("expected")),
    }
    packet_readback = dict(readback)
    if value is not None:
        packet_readback["value"] = value
    packet_readback.setdefault("source", _text(block.get("readback_source")))
    decision = obr.adjudicate_rule_readback({"rule": packet_rule, "readback": packet_readback})
    gaps = list(decision.get("gaps") or [])
    readback_gaps = [g for g in gaps if g.startswith(READBACK_GAP_PREFIX) or g == "scope_mismatch"]
    actions = list(decision.get("counter_evidence") or [])
    if missing:
        actions.insert(0, "补齐现场读回缺失字段：" + "、".join(missing))
    actions = list(dict.fromkeys(a for a in actions if a))

    ident, paths, refs = _record_evidence(record)
    dedupe_part = hint_text or _text((rule or {}).get("id")) or "rule"
    dedupe_key = "|".join((RULE_SIGNAL, page_url, object_id, dedupe_part))
    base = {
        "id": _signal_id(dedupe_key),
        "schema": SCHEMA,
        "signal_kind": RULE_SIGNAL,
        "object_id": object_id,
        "page_url": page_url,
        "operation": _text(block.get("operation") or block.get("action")),
        "hint_text": hint_text,
        "hint_source": hint_source,
        "dedupe_key": dedupe_key,
        "record_ids": [ident] if ident else [],
        "evidence_paths": paths,
        "evidence_refs": refs,
        "occurrences": 1,
        "measured": {"missing_fields": missing, "gaps": gaps,
                     "decision": decision.get("decision"),
                     "expected_fields": expected_fields},
    }
    suggestion = "规则提示涉及的字段应在现场读回中完整一致地呈现；未展示的部分应说明原因或处理方式"
    if decision.get("decision") == "no_conflict":
        close_reason = "规则与现场独立读回一致"
    elif decision.get("decision") == "confirmed_conflict":
        base.update({
            "status": "confirmed_rule_conflict",
            "observation": f"规则/提示「{hint_text}」与同范围独立读回矛盾：{decision.get('reason')}",
            "impact": "规则预期与现场读回已矛盾，实际用户影响待裁决阶段确认",
            "suggestion": suggestion,
            "impact_observed": False,
            "next_action": ("规则与同范围独立读回矛盾已满足裁决条件：交裁决阶段结合原始证据复核，"
                            "并按缺陷证据门槛决定是否交付；采集字段不自动生成产品缺陷"),
            "close_reason": None,
        })
        return base
    if rule is None and not missing and not readback_gaps:
        expected = block.get("expected", hint.get("expected"))
        if expected is None:
            close_reason = "现场读回完整；提示不是明确适用规则且未声明可比较预期，无可追查差异"
        elif _same_value(value, expected):
            close_reason = "现场读回完整且与提示一致（提示仅作参考，不升级）"
        else:
            close_reason = None
            base.update({
                "status": "pending_verification",
                "observation": f"提示「{hint_text}」与现场读回不一致：读回 {value!r}，提示预期 {expected!r}",
                "impact": "提示与现场读回不一致，可能误导用户判断（仅潜在影响，提示不是明确适用规则）",
                "suggestion": suggestion,
                "impact_observed": False,
                "next_action": ("核对规则原文、适用对象与版本，并做同范围独立读回后再裁决；"
                                "仅有提示不得判缺陷"),
                "close_reason": None,
            })
            return base
    else:
        close_reason = None
    if close_reason is not None:
        base.update({
            "status": "closed",
            "observation": f"规则/提示「{hint_text}」：{close_reason}",
            "impact": None, "suggestion": None, "impact_observed": False,
            "next_action": None, "close_reason": close_reason,
        })
        return base
    if missing:
        obs_text = (f"规则/提示「{hint_text}」要求核对，但现场读回不完整：缺字段 "
                    + "、".join(missing))
        if fields:
            obs_text += "（已读回字段：" + "、".join(str(k) for k in fields) + "）"
    else:
        obs_text = (f"规则/提示「{hint_text}」与现场读回尚不满足核对条件："
                    + "、".join(gaps or ["读回不完整"]))
    base.update({
        "status": "pending_verification",
        "observation": obs_text,
        "impact": "规则提示涉及的信息在现场读回中不完整，可能影响用户判断或后续操作（仅潜在影响，尚未证实）",
        "suggestion": suggestion,
        "impact_observed": False,
        "next_action": "；".join(actions) or "补齐规则原文、适用范围与同范围独立读回后再裁决；未补齐前不得判缺陷",
        "close_reason": None,
    })
    return base


def _uncertainty_codes(block):
    raw = block.get("uncertainty")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(_text(item) for item in raw if _text(item)))


def _uncertainty_action(codes):
    joined = " ".join(codes)
    actions = []
    if any(token in joined for token in ("not_found", "ambiguous", "not_local", "scope")):
        actions.append("重新确认显式局部作用域选择器（当前页面唯一且不是整页）后重新采集")
    if "not_stable" in joined or "timeout" in joined:
        actions.append("等待页面进入稳定终态后重新采集同一对象前后快照")
    if "object" in joined and ("mismatch" in joined or "identity" in joined or "object_id" in joined):
        actions.append("核对同一对象标识（data属性与声明的 object_id 一致）后重采")
    if any(token in joined for token in ("no_selectable_controls", "unmeasurable", "truncated")):
        actions.append("确认局部范围包含可读的选择控件或读回字段，且未被数量上限截断")
    if "expected_fields" in joined:
        actions.append("从规则/需求原文显式声明要核对的字段清单")
    if "rerun_measurement_unverifiable" in joined:
        actions.append("仅在实际复跑并以整数计数额外操作后再声明 rerun.observed=true；未实测前保持待核实")
    if "readback" in joined or "hint" in joined:
        actions.append("补齐同范围明确规则提示与独立只读读回（不读取输入值/敏感原文）")
    if not actions:
        actions.append("补齐同一对象稳定快照、显式期望字段或独立读回后重新采集")
    return "；".join(dict.fromkeys(actions)) + "；补齐前不得判缺陷、不得按合法清空关闭"


def _merge_two(current, incoming):
    if STATUS_RANK.get(incoming["status"], 0) > STATUS_RANK.get(current["status"], 0):
        merged = dict(incoming)
        merged["occurrences"] = current["occurrences"] + incoming["occurrences"]
    else:
        merged = dict(current)
        merged["occurrences"] = current["occurrences"] + incoming["occurrences"]
    for key in ("record_ids", "evidence_paths", "evidence_refs"):
        items = list(current.get(key) or [])
        for value in incoming.get(key) or []:
            if value not in items:
                items.append(value)
        merged[key] = items
    measured = dict(current.get("measured") or {})
    measured.update(incoming.get("measured") or {})
    if incoming["status"] == merged["status"]:
        for key in ("observation", "impact", "suggestion", "impact_observed",
                    "next_action", "close_reason"):
            if incoming.get(key) not in (None, ""):
                merged[key] = incoming.get(key)
    merged["measured"] = measured
    return merged


def extract_field_signals(collection_records):
    """从采集记录的真实字段提取/去重两类现场观察；无关记录返回空。"""
    merged = {}
    order = []
    for record in collection_records or []:
        if not isinstance(record, dict):
            continue
        for kind, block in _iter_blocks(record):
            obs = (_selection_observation(block, record) if kind == "selection"
                   else _rule_observation(block, record))
            if not obs:
                continue
            key = obs["dedupe_key"]
            if key in merged:
                merged[key] = _merge_two(merged[key], obs)
            else:
                merged[key] = obs
                order.append(key)
    return [merged[key] for key in order]


def _finding_base(obs):
    return {
        "id": obs["id"],
        "signal_ref": obs["id"],
        "signal_kind": obs["signal_kind"],
        "classification": "not_a_defect",
        "status": "closed",
        "title": ("同对象操作后选择丢失，复跑需额外操作"
                  if obs["signal_kind"] == SELECTION_SIGNAL and obs.get("impact_observed")
                  else "同对象操作后选择丢失，待补证复跑开销"
                  if obs["signal_kind"] == SELECTION_SIGNAL
                  else "规则提示与现场读回不全，待补证"
                  if obs["status"] == "pending_verification"
                  else "规则与现场读回矛盾，待裁决复核"),
        "location": " ".join(x for x in (obs.get("page_url"), obs.get("operation")) if x) or None,
        "observation": obs["observation"],
        "basis": ["observed_ui"],
        "page_observed": True,
        "source": "observed",
        "evidence_refs": list(obs.get("evidence_refs") or []),
        "dedupe_key": obs["dedupe_key"],
        "occurrences": obs.get("occurrences", 1),
        "measured": obs.get("measured") or {},
    }


def finding_drafts(observations):
    """把开放观察转成裁决条目草稿（已关闭的不生成）；复用 S2 impact_observed 口径。"""
    drafts = []
    for obs in observations or []:
        if obs.get("status") == "closed":
            continue
        item = _finding_base(obs)
        if obs.get("impact_observed") is True:
            # 复用 S2：显式待补证标记 + 实际影响已观察证实 + 事实支撑 → 体验建议。
            item.update({
                "disposition": "risk",
                "impact_observed": True,
                "impact": obs.get("impact"),
                "suggestion": obs.get("suggestion"),
                "verification_method": obs.get("next_action") or obs.get("suggestion"),
            })
        else:
            item.update({
                "disposition": "risk",
                "impact": obs.get("impact"),
                "suggestion": obs.get("suggestion"),
                "verification_method": obs.get("next_action"),
            })
        if sem.disposition(item) == "risk" and not sem.follow_up_actions(item):
            item["follow_up_action"] = obs.get("next_action") or "补齐证据后再裁决"
        drafts.append(item)
    return drafts


def _finding_refs(finding):
    refs = set()
    if not isinstance(finding, dict):
        return refs
    for key in ("id", "signal_ref", "lead_ref"):
        text = _text(finding.get(key))
        if text:
            refs.add(text)
    for key in ("lead_refs", "evidence_refs"):
        raw = finding.get(key)
        if isinstance(raw, list):
            for value in raw:
                text = _text(value)
                if text:
                    refs.add(text)
    return refs


def apply_to_findings(findings, observations):
    """把草稿合入既有 findings：已有同 signal_ref/id 的条目保留不覆盖，返回 (merged, added, skipped)。"""
    merged = [dict(f) for f in (findings or []) if isinstance(f, dict)]
    existing = set()
    for item in merged:
        existing |= _finding_refs(item)
    added, skipped = [], []
    for draft in finding_drafts(observations):
        if draft["signal_ref"] in existing or draft["id"] in existing:
            skipped.append(draft["signal_ref"])
            continue
        merged.append(draft)
        existing.add(draft["signal_ref"])
        added.append(draft["signal_ref"])
    return merged, added, skipped


def audit_violations(collection_records, findings):
    """核对开放信号是否进入裁决交付；仅有提示/推测的待补证信号不得直接按缺陷交付。"""
    observations = extract_field_signals(collection_records)
    if not observations:
        return []
    violations = []
    for index, finding in enumerate(findings or []):
        if not isinstance(finding, dict):
            continue
        refs = _finding_refs(finding)
        for obs in observations:
            if obs["id"] not in refs:
                continue
            if finding.get("classification") == "product_defect" \
                    and obs["status"] == "pending_verification":
                violations.append({
                    "index": index, "id": finding.get("id") or f"#{index}",
                    "code": "field_signal_not_confirmed_defect",
                    "signal_ref": obs["id"], "signal_kind": obs["signal_kind"],
                    "signal_status": obs["status"], "next_action": obs.get("next_action"),
                    "message": ("现场信号仅为提示/推测/读回不全的待补证项，未证实前不得直接作为"
                                "产品缺陷交付：" + str(obs["observation"])[:120]),
                })
    all_refs = set()
    for finding in findings or []:
        all_refs |= _finding_refs(finding)
    for obs in observations:
        if obs["status"] == "closed" or obs["id"] in all_refs:
            continue
        violations.append({
            "index": -1, "id": obs["id"], "code": "field_signal_unaddressed",
            "signal_ref": obs["id"], "signal_kind": obs["signal_kind"],
            "signal_status": obs["status"], "object_id": obs.get("object_id"),
            "evidence_refs": obs.get("evidence_refs") or [],
            "next_action": obs.get("next_action"),
            "message": (f"现场采集字段提取的信号 {obs['id']}（{obs['signal_kind']}，"
                        f"{obs['status']}）没有进入裁决交付：需生成带 signal_ref={obs['id']} 的"
                        "裁决条目（待补证风险或已证实建议），否则高价值信号会在交付静默消失；"
                        f"下一步：{obs.get('next_action') or '补齐证据或关闭理由'}"),
        })
    return violations


def summary(observations):
    obs = [o for o in (observations or []) if isinstance(o, dict)]
    by_status = {}
    for o in obs:
        by_status[o.get("status")] = by_status.get(o.get("status"), 0) + 1
    closed = [o for o in obs if o.get("status") == "closed"]
    opened = [o for o in obs if o.get("status") != "closed"]
    return {
        "schema": SCHEMA,
        "total": len(obs),
        "open": len(opened),
        "closed": len(closed),
        "by_status": by_status,
        "open_ids": [o["id"] for o in opened],
        "closed_ids": [o["id"] for o in closed],
        "closed_list": [{"id": o["id"], "signal_kind": o.get("signal_kind"),
                         "object_id": o.get("object_id"),
                         "close_reason": o.get("close_reason")} for o in closed],
        "open_list": [{"id": o["id"], "signal_kind": o.get("signal_kind"),
                       "object_id": o.get("object_id"), "status": o.get("status"),
                       "next_action": o.get("next_action")} for o in opened],
    }


def _load_records(path):
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("输入必须是 JSON 数组或 JSONL")
        return data
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _write_jsonl(path, rows):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                   encoding="utf-8")
    tmp.replace(p)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="现场字段信号提取、合入与去向核对")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("extract")
    p.add_argument("--collection", required=True)
    p.add_argument("--out")
    p = sub.add_parser("apply")
    p.add_argument("--collection", required=True)
    p.add_argument("--findings", required=True)
    p.add_argument("--out")
    p = sub.add_parser("check")
    p.add_argument("--collection", required=True)
    p.add_argument("--findings", required=True)
    args = ap.parse_args(argv)
    try:
        records = _load_records(args.collection)
        observations = extract_field_signals(records)
        if args.cmd == "extract":
            result = {"schema": SCHEMA, "tool_version": TOOL_VERSION,
                      "observations": observations, "summary": summary(observations)}
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        findings = _load_records(args.findings)
        if args.cmd == "apply":
            merged, added, skipped = apply_to_findings(findings, observations)
            dest = Path(args.out) if args.out else Path(args.findings)
            if dest.suffix.lower() == ".json":
                dest.write_text(json.dumps(merged, ensure_ascii=False, indent=2),
                                encoding="utf-8")
            else:
                _write_jsonl(dest, merged)
            print(json.dumps({"schema": SCHEMA, "added": len(added), "added_ids": added,
                              "skipped": skipped, "findings": str(dest),
                              "observations": summary(observations)},
                             ensure_ascii=False))
            return 0
        violations = audit_violations(records, findings)
        print(json.dumps({"schema": SCHEMA, "ok": not violations,
                          "violations": violations,
                          "observations": summary(observations)},
                         ensure_ascii=False, indent=2))
        return 0 if not violations else 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
