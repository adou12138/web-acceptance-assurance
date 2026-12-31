#!/usr/bin/env python3
"""统一缺口视图（v1.62 增量1，只读派生）。

把四处门禁的缺口输出聚合成**一份派生视图**，按三类分账呈现：

- ``uncovered``    应覆盖未覆盖（真缺口）：coverage 的 missing_layers/dimension_gaps/gaps、
                   state 的 uncovered_cells/value_gaps、exploration 的 ready/missing_views、
                   attack 的 gaps；
- ``unconfirmed``  未确认：applicability 的 deferred/insufficient_evidence、
                   exploration 的 acknowledged_unexplored（承认未探索）；
- ``not_applicable`` 不适用：state 的 excluded_cells、applicability 的 not_applicable，
                    各自附既有举证理由。

**只读聚合**：本脚本不判缺陷、不设结论上限、不改任何门禁判定；它只是把既有单源
投影成一张表，避免"缺口散在四处、无人能一眼看全"。所有条目的 ``gap_id`` 稳定
（由来源门禁 + 种类 + 目标派生），可复算、可追溯。

verification_routing（1.4 增补，1.5 修正分类口径）：对 uncovered/unconfirmed 逐条派生验证路径提示
（main_only / main_then_figma / main_then_api / clarify_or_review / recover_or_record_gap），
并声明升级条件、禁止重复调用条件与结果后行为；**只提示不判定、不改分账、不压档**。

req_issue 机械汇入（增量1-1）：applicability 中裁定为 deferred/insufficient_evidence
且原因属"需求未定义"类时，生成**需求问题候选**（``--emit-req-issues`` 落盘）。
候选只是"需求评审待确认事项"，不判产品缺陷——两账不混。候选按显式需求引用聚合；
无引用项标 ``requirement_unlinked=true`` 并单独分组，不猜测需求关联、不删除事实。

用法：
    python scripts/gap_view.py --workspace <dir> [--out gap-view.json]
    python scripts/gap_view.py --coverage coverage-matrix.json --state state-matrix.json \\
        --exploration exploration-gate.json --attack attack-coverage.json \\
        --cases cases-xxx.json [--emit-req-issues req-issue-candidates.json]

退出码：0=正常（缺产物只披露不报错）；2=用法/输入错误。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import amendment_class as _AMD
try:
    import case_data as _CD
except Exception:  # noqa: BLE001
    # 不得静默当成"方向齐全"：拿不到方向全集时只能披露未核对，不能宣布无缺口。
    _CD = None
try:
    import phase_gate as _PG
except Exception:  # noqa: BLE001
    _PG = None

SCHEMA_VERSION = "1.1"
TOOL_VERSION = "gap_view/1.5"

# 缺产物时在 workspace 中查找的默认文件名（与既有单源产物同名，不另造）
DEFAULT_FILES = {
    "coverage": "coverage-matrix.json",
    "state": "state-matrix.json",
    "exploration": "exploration-gate.json",
    "attack": "attack-coverage.json",
    "change_impact": "change-impact.json",
}

# "原因属需求未定义"的关键词。只认这些措辞，避免把环境/授权原因误记成需求问题。
DEFAULT_REQ_ISSUE_KEYWORDS = (
    "需求未定义", "需求未明确", "需求缺失", "需求未说明", "需求矛盾",
    "需求未规定", "未提供需求", "需求空白", "需求含糊",
)


def _load(path):
    """读 JSON；缺失返回 None（缺产物属披露项，不是错误）。"""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"输入解析失败 {p}: {exc}") from exc


def _gap_id(gate, kind, target):
    """稳定 id：同一门禁、同一类、同一目标永远得到同一 id，便于跨轮对账。"""
    raw = f"{gate}\x00{kind}\x00{target}".encode("utf-8")
    return "GAP-" + hashlib.sha256(raw).hexdigest()[:12]


def _entry(bucket, gate, kind, target, reason, **extra):
    return {
        "gap_id": _gap_id(gate, kind, target),
        "bucket": bucket,
        "source_gate": gate,
        "kind": kind,
        "target": str(target),
        "reason": str(reason or ""),
        "tool_version": TOOL_VERSION,
        **extra,
    }


def _reuse_meta(source):
    """把来源登记的可选证据范围事实透传给路由建议；不改变缺口分账。"""
    if isinstance(source, dict) and isinstance(source.get("evidence_reuse"), dict):
        return {"evidence_reuse": source["evidence_reuse"]}
    return {}


def _coverage_entries(matrix):
    """coverage_matrix 缺口 → uncovered。L4 探索层不计（missing_layers 只含 L1-L3）。

    结构化 attribute 显式透传给路由建议；不因 reason 文案中性而丢失属性事实。
    """
    if not matrix:
        return []
    out = []
    for lid in matrix.get("missing_layers") or []:
        out.append(_entry("uncovered", "coverage", "missing_layer", lid,
                          f"覆盖层 {lid} 未达见证要求"))
    for gap in matrix.get("gaps") or []:
        attr_extra = {"attribute": gap.get("attribute")} if gap.get("attribute") is not None else {}
        if gap.get("state") in {"deferred", "insufficient_evidence"}:
            # 已登记为"未确认"的登记缺口不进真缺口，归未确认（避免两类混账）
            out.append(_entry("unconfirmed", "coverage", gap.get("kind") or "registered_gap",
                              gap.get("target"), gap.get("reason"),
                              layer=gap.get("layer"), registered_gap_id=gap.get("gap_id"),
                              **attr_extra, **_reuse_meta(gap)))
        else:
            out.append(_entry("uncovered", "coverage", gap.get("kind") or "gap",
                              gap.get("target"), gap.get("reason"),
                              layer=gap.get("layer"),
                              next_action=gap.get("next_action"),
                              deadline=gap.get("deadline"),
                              **attr_extra, **_reuse_meta(gap)))
    return out


def _state_entries(matrix):
    if not matrix:
        return []
    out = []
    reported_pending = set()
    for cell in matrix.get("uncovered_cells") or []:
        if cell.get("exclusion_pending"):
            reported_pending.add(str(cell.get("cell_id") or ""))
            out.append(_entry("unconfirmed", "state", "cell_exclusion_pending_approval",
                              cell.get("cell_id"),
                              "排除理由已登记但缺少有效人工批准，不能直接记 not_applicable",
                              values=cell.get("values")))
        else:
            out.append(_entry("uncovered", "state", "cell_uncovered", cell.get("cell_id"),
                              "状态格点未执行且未豁免", values=cell.get("values"),
                              next_action=cell.get("next_action"),
                              deadline=cell.get("deadline")))
    for index, cell in enumerate(matrix.get("pending_exclusions") or []):
        if not isinstance(cell, dict):
            continue
        raw_cell_id = str(cell.get("cell_id") or "").strip()
        if raw_cell_id and raw_cell_id in reported_pending:
            continue
        if raw_cell_id:
            reported_pending.add(raw_cell_id)
            target = raw_cell_id
        else:
            target = f"missing-pending-id#{index}"
        out.append(_entry(
            "unconfirmed", "state", "cell_exclusion_pending_approval", target,
            cell.get("reason") or "排除理由已登记但缺少有效人工批准",
            values=cell.get("values"), approved_by=cell.get("approved_by"),
            approval_ref=cell.get("approval_ref"),
            pending_reason=cell.get("pending_reason"),
            duplicate_exclusion_conflict="duplicate_exclusion_conflict"
                                          in str(cell.get("pending_reason") or ""),
            exclusion_records=cell.get("records")))
    for index, issue in enumerate(matrix.get("evidence_issues") or []):
        if not isinstance(issue, dict):
            issue = {"reason": str(issue)}
        cell_id = str(issue.get("cell") or "").strip() or f"missing-evidence-cell#{index}"
        out.append(_entry(
            "unconfirmed", "state", "cell_execution_evidence_invalid", cell_id,
            "格点执行证据无法与正式 ledger summary 的 case/attempt 完成名单对应；"
            "该格点仍只算自报执行，不得声称台账已验证",
            evidence_issue=issue))
    for gap in matrix.get("gaps") or []:
        if isinstance(gap, dict) and gap.get("code") == "execution_summary_incompatible":
            out.append(_entry(
                "unconfirmed", "state", "execution_summary_incompatible",
                "ledger-summary", gap.get("message") or "执行 summary 不可比/不兼容",
                evidence_issue=gap))
    for gap in matrix.get("value_gaps") or []:
        out.append(_entry("uncovered", "state", "value_never_exercised",
                          f"{gap.get('dimension')}={gap.get('value')}",
                          "该取值从未出现在已覆盖/已豁免格点"))
    exclusion_groups = {}
    missing_id_rows = []
    for cell in matrix.get("excluded_cells") or []:
        if not isinstance(cell, dict):
            continue
        cell_id = str(cell.get("cell_id") or "").strip()
        if cell_id:
            exclusion_groups.setdefault(cell_id, []).append(cell)
        else:
            missing_id_rows.append(cell)
    for index, cell in enumerate(missing_id_rows):
        out.append(_entry(
            "unconfirmed", "state", "cell_exclusion_invalid",
            f"missing-excluded-id#{index}", cell.get("reason") or "排除条目缺少 cell_id",
            exclusion_records=[cell], pending_reason="排除条目缺少 cell_id，不能归入真实格点"))
    for cell_id, cells in exclusion_groups.items():
        valid = []
        for cell in cells:
            approver = str(cell.get("approved_by") or "").strip()
            if approver and approver.lower() not in AGENT_APPROVERS and _AMD.explicit_approval(cell):
                valid.append(cell)
        conflict = len(cells) > 1 and 0 < len(valid) < len(cells)
        if len(valid) == len(cells):
            cell = cells[0]
            out.append(_entry("not_applicable", "state", "cell_excluded", cell_id,
                              cell.get("reason") or "", values=cell.get("values"),
                              approved_by=cell.get("approved_by"), approval_ref=cell.get("approval_ref"),
                              approval_status="approved"))
        else:
            # 兼容旧产物：旧版只有 reason，不能因文件已生成就视为人工批准。
            out.append(_entry(
                "unconfirmed", "state", "cell_exclusion_pending_approval", cell_id,
                cell.get("reason") or "排除理由已登记，但缺少有效人工批准",
                values=cell.get("values"), approved_by=cell.get("approved_by"),
                approval_ref=cell.get("approval_ref"),
                duplicate_exclusion_conflict=conflict, exclusion_records=cells,
                pending_reason=(
                    "duplicate_exclusion_conflict: 同一格点的批准记录不一致"
                    if conflict else
                    "缺少非 Agent 的 approved_by 或显式批准状态；"
                    "须补 approved=true/approval_status=approved 或恢复执行")))
    return out


AGENT_APPROVERS = {"agent", "assistant", "bot", "system", "ai", "expert",
                   "executor", "砺衡", "助手", "智能体"}


def _exploration_entries(gate_payload):
    """exploration-gate.json 形如 {"gate": {...}}；兼容直接给 gate 对象。"""
    if not gate_payload:
        return []
    gate = gate_payload.get("gate") if isinstance(gate_payload.get("gate"), dict) else gate_payload
    out = []
    for ident in gate.get("ready") or []:
        out.append(_entry("uncovered", "exploration", "ready_not_run", ident,
                          "候选未执行且未登记承认项"))
    for view in gate.get("missing_views") or []:
        out.append(_entry("uncovered", "exploration", "missing_view", view,
                          "必查视角没有执行条目"))
    for item in gate.get("acknowledged_unexplored") or []:
        out.append(_entry("unconfirmed", "exploration", "acknowledged_unexplored",
                          item.get("id"), item.get("next_action") or "已承认未探索",
                          owner=item.get("owner"), risk=item.get("risk")))
    return out


def _attack_entries(payload):
    if not payload:
        return []
    out = []
    for gap in payload.get("gaps") or []:
        out.append(_entry("uncovered", "attack", gap.get("code") or "gap",
                          gap.get("surface") or gap.get("target") or gap.get("role") or "",
                          gap.get("message") or "",
                          next_action=gap.get("next_action"),
                          deadline=gap.get("deadline")))
    # notices 是披露（不弱化结论），不进三类缺口；计入披露计数即可
    return out


BASE_SOURCE_NAMES = ("coverage", "state", "exploration", "attack",
                     "change_impact", "cases")
OPTIONAL_ENHANCEMENT_NAMES = ("attribution", "oracle_cross", "blind_spots")
DIRTY_HISTORY_NOTE = (
    "这里只关闭本次 dirty 重跑/处置待办；原始 dirty_case_ids、首败/缺陷历史"
    "仍以原变更产物、执行台账和缺陷台账为准，未被删除、覆盖或改判。")


def _dirty_ids(payload):
    if not isinstance(payload, dict):
        return []
    values = payload.get("dirty_case_ids") or []
    if isinstance(values, str):
        return [values]
    if isinstance(values, (list, tuple, set)):
        return [str(cid) for cid in values]
    return []


def _dirty_reason(value):
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _dirty_approved(record):
    """只认显式批准状态；deferred/amended 的顶层 status 本身不是批准。"""
    return _AMD.explicit_approval(record)


def _case_links(record):
    """只读显式 case 关联，绝不从 note 自然语言猜 case_id。"""
    if not isinstance(record, dict):
        return set()
    values = set()
    if record.get("case_id") is not None:
        values.add(str(record["case_id"]))
    for field in ("case_ids", "linked_case_ids", "dirty_case_ids"):
        raw = record.get(field)
        if isinstance(raw, str):
            values.add(raw)
        elif isinstance(raw, (list, tuple, set)):
            values.update(str(cid) for cid in raw)
    return values


def _hash_token(value):
    if not isinstance(value, str):
        return ""
    value = value.strip().lower()
    return value[7:] if value.startswith("sha256:") else value


def _execution_version_basis(execution, impact):
    if execution is None:
        return False, "未提供执行台账 outcomes"
    if not isinstance(execution, dict):
        return False, "执行台账必须为对象"
    if execution.get("compatible") is False:
        return False, "执行台账明确标记 compatible=false，不能认定为同版重跑"
    expected = _hash_token((impact or {}).get("design_hash"))
    baseline = execution.get("baseline")
    actual = _hash_token(baseline.get("design_hash") if isinstance(baseline, dict) else None)
    if not expected:
        return False, "change_impact 缺少 design_hash，无法建立变更后版本依据"
    if not actual:
        return False, "执行台账 baseline.design_hash 缺失，无法核对版本"
    if expected != actual:
        return False, "执行台账 design_hash 与本次标脏设计不一致，不能认定为变更后重跑"
    compatibility = "compatible=true，且" if execution.get("compatible") is True else ""
    return True, compatibility + "台账与标脏 design_hash 一致（精确设计版本依据；" \
        "compatible 字段缺省时不推断 context 兼容）"


def _parse_iso_datetime(value):
    """只接受带时区的 ISO 时间；naive 时间无法安全比较先后。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(datetime.timezone.utc)


def _outcome_rerun_basis(outcome, impact, execution, version_ok, version_reason,
                         confirmed_attempt=False):
    """确认某次 PASS/FAIL 发生在标脏之后。

    优先使用精确 design_hash；没有哈希时，也接受显式 dirty_marked_at 与
    last_pass_fail_at/last_finish_at 的严格先后证据。缺任一时间、时区不明、
    时间相等或更早均不认可。返回 (ok, result, basis_type, detail)。
    confirmed_attempt 只用于已核验 pass_fail_attempt_ids 的显式处置：名单本身
    已证明 PASS/FAIL 完成，即使 case 因其他重试仍为 BLOCKED 也可进入时间校验。
    """
    if not isinstance(outcome, dict):
        return False, None, "", "缺少该用例的 execution.outcomes 条目"
    result = str(outcome.get("last_pass_fail_status") or "").upper()
    if result not in {"PASS", "FAIL"}:
        result = str(outcome.get("status") or "").upper()
    if result not in {"PASS", "FAIL"} and not confirmed_attempt:
        return False, None, "", "没有可确认的有效 PASS/FAIL 完成尝试"
    if version_ok:
        return True, result if result in {"PASS", "FAIL"} else None, "design_hash", version_reason

    if isinstance(execution, dict) and execution.get("compatible") is False:
        return False, result, "", "执行台账明确标记 compatible=false，不能作为同版重跑证据"
    expected_hash = _hash_token((impact or {}).get("design_hash"))
    baseline = execution.get("baseline") if isinstance(execution, dict) else None
    actual_hash = _hash_token(baseline.get("design_hash") if isinstance(baseline, dict) else None)
    if expected_hash and actual_hash and expected_hash != actual_hash:
        return False, result, "", "台账 design_hash 与本次标脏设计明确不一致，时间戳不能推翻版本冲突"
    marked_raw = (impact or {}).get("dirty_marked_at")
    finished_raw = outcome.get("last_pass_fail_at") or outcome.get("last_finish_at")
    marked = _parse_iso_datetime(marked_raw)
    finished = _parse_iso_datetime(finished_raw)
    if not marked_raw:
        return False, result, "", version_reason + "；且未提供 dirty_marked_at 时间依据"
    if marked is None:
        return False, result, "", "dirty_marked_at 缺失、非法或缺少时区，无法比较先后"
    if finished_raw is None:
        return False, result, "", version_reason + "；且 outcomes 缺少完成时间"
    if finished is None:
        return False, result, "", "执行完成时间非法或缺少时区，无法比较先后"
    if finished <= marked:
        relation = "早于或等于" if finished < marked else "等于"
        return False, result, "", (
            f"重跑完成时间{relation} dirty_marked_at，不能认定发生在本次变更之后")
    return True, result, "timestamp", (
        "执行完成时间晚于 dirty_marked_at（显式 ISO 时间依据；不据此推断设计内容相同）")


def _attempt_ids(value):
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value
                if isinstance(item, (str, int)) and str(item).strip()]
    return []


def _attempt_result(outcome, attempt_id):
    """核验指定 attempt 是否属于该 case 的 PASS/FAIL 完成记录。

    返回 (ok, result|None, detail)。新 summary 的 pass_fail_attempt_ids 是
    权威名单；旧 summary 没有该字段时，attempt_ids 代表已 FINISH 的 ID，再结合
    last_pass_fail_status/status 兼容判断，unfinished_attempts 中的 ID 不认可。
    """
    if not attempt_id:
        return False, None, "rerun_done 缺少可核验 attempt_id；evidence 只能作为辅助引用"
    if not isinstance(outcome, dict):
        return False, None, (f"attempt_id {attempt_id} 在当前 execution/outcomes 的该用例中"
                             "没有可核验的 PASS/FAIL 完成记录")

    last_status = str(outcome.get("last_pass_fail_status") or "").upper()
    if last_status not in {"PASS", "FAIL"}:
        last_status = ""
    last_id = _dirty_reason(outcome.get("last_pass_fail_attempt_id"))

    if "pass_fail_attempt_ids" in outcome:
        pass_fail_ids = _attempt_ids(outcome.get("pass_fail_attempt_ids"))
        if attempt_id not in pass_fail_ids:
            return False, None, (f"attempt_id {attempt_id} 不在该用例的有效 "
                                 "pass_fail_attempt_ids 中（可能伪造、属于其他 case、"
                                 "只有 BEGIN，或未形成有效 PASS/FAIL FINISH）")
        result = last_status if last_id in {"", attempt_id, pass_fail_ids[-1]} else None
        return True, result or None, "execution summary 的有效 PASS/FAIL 名单包含该 attempt"

    completed_ids = _attempt_ids(outcome.get("attempt_ids"))
    unfinished_ids = _attempt_ids(outcome.get("unfinished_attempts"))
    if attempt_id in unfinished_ids or attempt_id not in completed_ids:
        return False, None, (f"attempt_id {attempt_id} 不在该用例已完成 attempt_ids 中，"
                             "或仍在 unfinished_attempts 中（伪造、属于其他 case、"
                             "只有 BEGIN 或未完成的 ID 均不认可）")
    result = last_status or str(outcome.get("status") or "").upper()
    if result not in {"PASS", "FAIL"}:
        return False, None, (f"attempt_id {attempt_id} 没有可确认的 PASS/FAIL 完成状态；"
                             "BLOCKED/SKIPPED/BEGIN 不能关闭 rerun_done")
    return True, result, "旧 summary 兼容模式：已完成 attempt_ids + 用例末 PASS/FAIL 状态"


def _explicit_dirty_disposition(cid, dispositions, outcome=None, impact=None,
                                execution=None, version_ok=False, version_reason=""):
    """返回 (resolution|None, problems)。无效延期/修订不得静默消项。"""
    if dispositions is None:
        return None, []
    if not isinstance(dispositions, dict):
        return None, ["dirty_dispositions 必须为 case_id→对象 映射"]
    raw = dispositions.get(cid)
    if raw is None:
        return None, []
    if not isinstance(raw, dict):
        return None, ["显式处置必须为对象"]
    status = raw.get("status")
    if status == "rerun_done":
        attempt_id = _dirty_reason(raw.get("attempt_id") or raw.get("rerun_attempt_id"))
        evidence = raw.get("evidence")
        attempt_ok, attempt_result, attempt_reason = _attempt_result(outcome, attempt_id)
        if not attempt_ok:
            return None, [attempt_reason + "，不能凭自报状态或 evidence 字符串关闭 dirty 待办"]
        rerun_ok, result, basis_type, rerun_reason = _outcome_rerun_basis(
            outcome, impact, execution, version_ok, version_reason,
            confirmed_attempt=True)
        if not rerun_ok:
            return None, [f"attempt_id {attempt_id} 已完成，但时间/版本依据不足：{rerun_reason}"]
        return {
            "status": "rerun_done", "source": "dirty_dispositions",
            "attempt_id": attempt_id, "result": result,
            "basis_type": basis_type, "basis": rerun_reason,
            "evidence": evidence,
            "reason": _dirty_reason(raw.get("reason") or raw.get("note")),
            "history_note": DIRTY_HISTORY_NOTE,
        }, []
    if status not in {"deferred", "amended"}:
        return None, [f"显式处置 status={status!r} 无效（须为 rerun_done/deferred/amended）"]
    reason = _dirty_reason(raw.get("reason") or raw.get("note"))
    approved = _dirty_approved(raw)
    problems = []
    if not reason:
        problems.append(f"{status} 处置缺少非空原因")
    if not approved:
        problems.append(f"{status} 处置缺少显式批准状态")
    if problems:
        return None, problems
    return {
        "status": status, "source": "dirty_dispositions", "reason": reason,
        "evidence": raw.get("evidence"), "approval": raw.get("approval"),
        "approval_status": raw.get("approval_status") or raw.get("status"),
        "history_note": DIRTY_HISTORY_NOTE,
    }, []


def _phase_amendment_disposition(cid, phase_state):
    """只消费显式关联到 cid 且已批准、有原因的 phase amendment。"""
    if phase_state is None:
        return None, []
    if not isinstance(phase_state, dict) or not isinstance(phase_state.get("amendments"), list):
        return None, ["phase_state.amendments 缺失或不是数组，无法核对修订处置"]
    problems = []
    for record in phase_state["amendments"]:
        if not isinstance(record, dict) or cid not in _case_links(record):
            continue
        reason = _dirty_reason(record.get("reason") or record.get("note"))
        approved = _dirty_approved(record)
        if not reason:
            problems.append(f"修订 {record.get('id') or '?'} 缺少非空原因")
        if not approved:
            problems.append(f"修订 {record.get('id') or '?'} 尚未显式批准")
        if reason and approved:
            return {
                "status": "amended", "source": "phase_state.amendments",
                "amendment_id": record.get("id"), "reason": reason,
                "approval": record.get("approval"),
                "approval_status": record.get("status"),
                "history_note": DIRTY_HISTORY_NOTE,
            }, []
    return None, problems


def _normalize_execution(execution=None, outcomes=None):
    """接受完整 summary、直接 outcomes 映射，或独立 outcomes 参数。"""
    if outcomes is not None:
        if execution is None:
            execution = {}
        if isinstance(execution, dict):
            execution = {**execution, "outcomes": outcomes}
    return execution


def _execution_outcomes(execution):
    if not isinstance(execution, dict):
        return None
    raw = execution.get("outcomes")
    if isinstance(raw, dict):
        return raw
    # 没有 ledger summary 标志时，允许 {case_id: outcome} 的直接映射；
    # 含 baseline/compatible 的 summary 缺 outcomes 时不得把元数据误当作用例。
    if "baseline" not in execution and "compatible" not in execution:
        return execution
    return None


def _review_dirty_cases(payload, execution=None, phase_state=None, dirty_dispositions=None):
    """审核每个原始 dirty case；不修改 dirty_case_ids，也不推断首败历史。"""
    ids = _dirty_ids(payload)
    version_ok, version_reason = _execution_version_basis(execution, payload)
    outcomes = _execution_outcomes(execution)
    resolutions, pending, reasons, issues = {}, [], {}, []

    for cid in ids:
        outcome = outcomes.get(cid) if isinstance(outcomes, dict) else None
        raw_disposition = dirty_dispositions.get(cid) \
            if isinstance(dirty_dispositions, dict) else None
        explicit_rerun_requested = isinstance(raw_disposition, dict) \
            and raw_disposition.get("status") == "rerun_done"
        explicit, explicit_problems = _explicit_dirty_disposition(
            cid, dirty_dispositions, outcome=outcome, impact=payload,
            execution=execution, version_ok=version_ok,
            version_reason=version_reason)
        amendment, amendment_problems = _phase_amendment_disposition(cid, phase_state)
        if explicit_problems:
            issues.extend(f"{cid}: {problem}" for problem in explicit_problems)

        outcome_status = None
        if isinstance(outcome, dict):
            outcome_status = str(outcome.get("status") or "").upper() or None
        rerun_ok, rerun_result, basis_type, rerun_reason = _outcome_rerun_basis(
            outcome, payload, execution, version_ok, version_reason)

        resolution = explicit
        # 明确指定了 rerun_done attempt 时，不得让同 case 的另一个真实 attempt
        # 自动顶替申请中的伪造/跨 case ID；无显式申请时保留原自动识别行为。
        if resolution is None and rerun_ok and not explicit_rerun_requested:
            resolution = {
                "status": "rerun_done", "result": rerun_result,
                "source": "execution_outcomes", "basis_type": basis_type,
                "attempt_ids": list(outcome.get("pass_fail_attempt_ids")
                                    or outcome.get("attempt_ids") or []),
                "completed_at": outcome.get("last_pass_fail_at")
                                or outcome.get("last_finish_at"),
                "basis": rerun_reason, "history_note": DIRTY_HISTORY_NOTE,
            }
        if resolution is None:
            resolution = amendment

        if resolution is not None:
            if outcome_status:
                resolution["last_execution_status"] = outcome_status
            resolutions[cid] = resolution
            continue

        pending.append(cid)
        pending_reasons = []
        if execution is None:
            pending_reasons.append("未提供执行台账 outcomes，不能确认重跑已执行")
        elif rerun_ok:
            # 自动核验本可关闭，但显式申请的 attempt 未通过核验；具体原因已由
            # explicit_problems 给出，不能反称为时间/版本依据不足。
            pass
        elif rerun_result in {"PASS", "FAIL"}:
            pending_reasons.append("已有 PASS/FAIL 结果但时间/版本依据不足：" + rerun_reason)
        elif not version_ok:
            pending_reasons.append("时间/版本依据不足：" + version_reason)
        if execution is not None and outcome_status not in {"PASS", "FAIL"}:
            pending_reasons.append(
                f"该用例台账状态为 {outcome_status or '缺失'}，且没有可确认的有效 "
                "PASS/FAIL 完成尝试")
        if explicit_problems:
            pending_reasons.extend(explicit_problems)
        if phase_state is not None and amendment_problems:
            pending_reasons.extend(amendment_problems)
        if not pending_reasons:
            pending_reasons.append("没有可确认的重跑完成、延期或修订处置证据")
        # 去重并保持顺序，避免同一批准问题在多处重复。
        pending_reasons = list(dict.fromkeys(pending_reasons))
        reasons[cid] = pending_reasons

    return {
        "dirty_case_ids": ids,
        "pending_dirty_case_ids": pending,
        "dirty_case_resolutions": resolutions,
        "dirty_pending_reasons": reasons,
        "dirty_disposition_issues": issues,
        "execution_basis": {
            "provided": execution is not None,
            "version_confirmed": version_ok,
            "detail": version_reason,
            "accepted_statuses": ["PASS", "FAIL"],
        },
        "phase_state_basis": {
            "provided": phase_state is not None,
            "case_linking": "仅接受 case_id/case_ids/linked_case_ids/dirty_case_ids 显式关联；不解析 note",
            "approved_statuses": ["approved"],
        },
        "dirty_dispositions_basis": {
            "provided": dirty_dispositions is not None,
            "accepted_statuses": ["rerun_done", "deferred", "amended"],
            "deferred_amended_requirements": "非空 reason，且 approved=true、approval_status=approved 或 approval.status=approved",
        },
    }


def _change_impact_entries(payload, dirty_review=None):
    """change_impact 的 dirty 待处置与"影响需求无用例"。

    dirty_case_ids 是不可变的历史标脏集合；只有 pending_dirty_case_ids 生成
    unconfirmed 缺口。重跑 PASS/FAIL 不覆盖未闭环首败，也不新增 covered 规则；
    同签名重跑仍按 iteration_delta 规则计重放、不计新增。
    """
    if not payload:
        return []
    out = []
    if dirty_review is None:
        dirty_review = _review_dirty_cases(payload)
    for cid in dirty_review["pending_dirty_case_ids"]:
        reasons = dirty_review["dirty_pending_reasons"].get(cid) or [
            "需求变更标脏，重跑义务尚未确认处置"]
        out.append(_entry(
            "unconfirmed", "change_impact", "dirty_case_rerun_pending", cid,
            "需求变更标脏，重跑义务尚未确认处置：" + "；".join(reasons),
            dirty_case_id=cid, pending_reasons=reasons, original_dirty=True))
    for rid in payload.get("uncovered_impacted_requirements") or []:
        out.append(_entry("uncovered", "change_impact", "impacted_requirement_without_case", rid,
                          "变更影响到的需求没有任何用例承接"))
    return out


def _requirement_refs(value):
    """规范化显式需求引用；空值不猜测、不从 reason 文本提取。"""
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set)):
        values = value
    else:
        values = []
    refs = []
    for item in values:
        ref = str(item).strip() if item is not None else ""
        if ref and ref not in refs:
            refs.append(ref)
    return refs


def _open_question_entries(cases):
    """评审未决项只做需求事实交接，不自动转成断言、缺陷或 req_issue 候选。"""
    if not isinstance(cases, dict) or "open_questions" not in cases:
        return []
    rows = cases.get("open_questions")
    if not isinstance(rows, list):
        return [_entry("unconfirmed", "cases", "open_question_invalid",
                       "open_questions", "open_questions 必须为数组；原字段未被静默忽略")]
    ac_requirements = {}
    for ac in cases.get("acceptance") or []:
        if not isinstance(ac, dict):
            continue
        rid = str(ac.get("requirement_id") or "").strip()
        for qid in ac.get("open_question_ids") or []:
            if rid and isinstance(qid, str):
                ac_requirements.setdefault(qid, [])
                if rid not in ac_requirements[qid]:
                    ac_requirements[qid].append(rid)
    out, seen = [], {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            out.append(_entry("unconfirmed", "cases", "open_question_invalid",
                              f"index-{index}", "未决问题条目必须为对象；原条目保留在来源中"))
            continue
        qid = str(row.get("issue_id") or row.get("id") or f"index-{index}").strip()
        duplicate = qid in seen
        if duplicate:
            seen[qid] += 1
            target = f"{qid}#index-{index}"
        else:
            seen[qid] = 1
            target = qid
        terminal = str(row.get("status") or "").lower() in {
            "resolved", "closed", "confirmed", "answered", "done"}
        explicitly_open = row.get("unresolved") is True or str(row.get("status") or "").lower() in {
            "blocking", "pending", "open", "unresolved"}
        resolved = (row.get("unresolved") is False or terminal) and not explicitly_open
        if resolved:
            continue
        resolution_conflict = ((terminal and row.get("unresolved") is True)
                               or (row.get("unresolved") is False
                                   and str(row.get("status") or "").lower()
                                   in {"blocking", "pending", "open", "unresolved"}))
        refs = _requirement_refs(row.get("requirement_ids"))
        if not refs:
            refs = list(ac_requirements.get(qid) or [])
        question = str(row.get("question") or row.get("description") or "").strip()
        reason = question or "评审登记了未决问题，但未提供问题正文"
        out.append(_entry(
            "unconfirmed", "cases", "open_question_unresolved", target, reason,
            open_question=True, question_id=qid, duplicate_question_id=duplicate,
            status=row.get("status"), feature_id=row.get("feature_id"),
            owner=row.get("owner"), next_step=row.get("next_step"),
            source=row.get("source"), assumption=row.get("assumption"),
            assumption_unconfirmed=row.get("assumption_unconfirmed"),
            requirement_refs=refs, requirement_unlinked=not refs,
            resolution_conflict=resolution_conflict,
            original_question=row))
    return out


def _coverage_direction_entries(cases):
    """覆盖方向地图（C01–C14）：pending → 未确认；not_applicable → 不适用（附理由）。
    covered 不出条目（绑定 TC 由 case_data 校验）；地图只查漏，不设条数指标。

    字段存在但方向不全时，缺失方向按 uncovered 显式入表——此前只由 case_data 产出
    warning，而 S0 只取 errors 丢弃 warnings，"查漏地图缺一半"在缺口视图里完全不可见。
    字段整体缺失仍按可选字段处理（旧资产兼容），不据此新增缺口。
    """
    if not isinstance(cases, dict) or "coverage_directions" not in cases:
        return []
    rows = cases.get("coverage_directions")
    if not isinstance(rows, list):
        return [_entry("uncovered", "cases", "coverage_direction_invalid",
                       "coverage_directions", "coverage_directions 必须为数组；原字段未被静默忽略")]
    out, seen = [], set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            out.append(_entry("uncovered", "cases", "coverage_direction_invalid",
                              f"index-{index}", "覆盖方向条目必须为对象；原条目保留在来源中"))
            continue
        cid = str(row.get("id") or f"index-{index}").strip()
        seen.add(cid)
        state = row.get("state")
        reason = str(row.get("reason") or "").strip()
        if state == "pending":
            out.append(_entry("unconfirmed", "cases", "coverage_direction_pending",
                              cid, reason or "覆盖方向登记为待补充，但未写明原因",
                              direction_id=cid, state=state, tc_ids=row.get("tc_ids")))
        elif state == "not_applicable":
            out.append(_entry("not_applicable", "cases", "coverage_direction_not_applicable",
                              cid, reason or "覆盖方向登记为不适用，但未写明原因",
                              direction_id=cid, state=state))
    if _CD is None:
        out.append(_entry("uncovered", "cases", "coverage_direction_catalog_unavailable",
                          "coverage_directions",
                          "无法加载 case_data 方向全集：本视图不能断定方向是否齐全，需人工核对"))
        return out
    missing = sorted(set(_CD.COVERAGE_DIRECTIONS) - seen)
    for cid in missing:
        out.append(_entry("uncovered", "cases", "coverage_direction_unregistered", cid,
                          f"覆盖方向未登记（{_CD.COVERAGE_DIRECTIONS[cid]}）："
                          "缺方向按未看对待，须补 TC 并标 covered 或写明 not_applicable 理由",
                          direction_id=cid, state="unregistered"))
    return out


BLIND_SPOT_CATEGORIES = {
    "physical_untestable": "物理不可测",
    "engineering_not_invested": "工程未投入",
    "cost_deferred": "成本暂缓",
}
BLIND_SPOT_CLOSED_STATUSES = {"resolved", "closed", "done"}
# 放行人字段候选（任一非空即视为已填）；身份须能核对且不得为智能体身份
BLIND_SPOT_RELEASE_FIELDS = ("release_approved_by", "approved_by", "release_by")


def _blind_spot_release_problem(row):
    """校验物理不可测盲区的关闭放行：返回 (放行人, 问题)。

    问题为 None 表示放行成立。身份集不可用时**不放行**（无法核对即视为未核对），
    与"智能体自授放行等于把人工闸门变成自动放行"（phase_gate AGENT_IDENTITIES）同源。
    """
    identities = set(getattr(_PG, "AGENT_IDENTITIES", set()) or set()) if _PG else set()
    if not identities:
        return "", "放行人身份集不可用，无法核对人类放行，关闭不予认可"
    if row.get("release_confirmed") is not True:
        return "", "物理不可测盲区声明关闭但无 release_confirmed=true 放行确认"
    approver = ""
    for key in BLIND_SPOT_RELEASE_FIELDS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            approver = value.strip()
            break
    if not approver:
        return "", ("物理不可测盲区声明关闭但未登记放行人（release_approved_by）；"
                    "无具名人类放行不得关闭")
    if approver.lower() in identities or approver in identities:
        return approver, (f"放行人「{approver}」为智能体身份；"
                          "自授放行不放行，关闭须由具名人类确认")
    return approver, None


def _blind_spot_entries(register):
    """盲区三分类账（借鉴清单改进方案 2.2，借鉴 iframe 边界实践）：register None → []。

    三分类强制：物理不可测 / 工程未投入 / 成本暂缓。后两类必须带补测动作＋期限，
    且无论登记什么状态都保持开口条目——**不得计入"已关闭"**，计入收敛量防僵尸
    登记；仅物理不可测类可在 release_confirmed=true 且登记具名人类放行人
    （release_approved_by，非智能体身份）后留档关闭。
    缺分类/缺理由的登记单独成条（原条目保留在来源中），不猜测分类。
    """
    if register is None:
        return []
    gate = "blind_spots"
    if not isinstance(register, dict):
        return [_entry("unconfirmed", gate, "blind_spot_register_invalid",
                       "blind_spots", "盲区登记必须为对象；原字段未被静默忽略")]
    rows = register.get("blind_spots")
    if not isinstance(rows, list):
        return [_entry("unconfirmed", gate, "blind_spot_register_invalid",
                       "blind_spots",
                       "盲区登记必须包含 blind_spots 数组；原字段未被静默忽略")]
    out = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            out.append(_entry("unconfirmed", gate, "blind_spot_register_invalid",
                              f"index-{index}",
                              "盲区登记条目必须为对象；原条目保留在来源中"))
            continue
        bid = str(row.get("id") or f"index-{index}").strip() or f"index-{index}"
        category = str(row.get("category") or "").strip()
        surface = str(row.get("surface") or row.get("target") or "").strip()
        reason = str(row.get("reason") or "").strip()
        base = dict(blind_spot=True, blind_spot_id=bid, category=category,
                    surface=surface, original=row)
        if category not in BLIND_SPOT_CATEGORIES:
            out.append(_entry(
                "unconfirmed", gate, "blind_spot_category_invalid", bid,
                f"盲区分类缺失或不合法（须为 {'/'.join(BLIND_SPOT_CATEGORIES.values())}）；"
                "无分类的盲区不得关闭，原条目保留在来源中", **base))
            continue
        if not reason:
            out.append(_entry(
                "unconfirmed", gate, "blind_spot_reason_missing", bid,
                "盲区登记缺少理由；无理由的盲区不得关闭，原条目保留在来源中", **base))
            continue
        closed_claim = str(row.get("status") or "").strip().lower() \
            in BLIND_SPOT_CLOSED_STATUSES
        if category == "physical_untestable":
            if closed_claim:
                approver, problem = _blind_spot_release_problem(row)
                base["release_approved_by"] = approver
                if problem is None:
                    continue  # 唯一可留档关闭形态：物理不可测＋具名人类放行
                out.append(_entry(
                    "unconfirmed", gate, "blind_spot_close_denied", bid,
                    f"{problem}；保持开口，关闭须由具名人类放行", **base))
            else:
                out.append(_entry(
                    "unconfirmed", gate, "blind_spot_open", bid,
                    f"物理不可测盲区未关闭（未获人类放行确认）：{reason}", **base))
            continue
        next_action = str(row.get("next_action") or "").strip()
        deadline = str(row.get("deadline") or "").strip()
        base["next_action"] = next_action
        base["deadline"] = deadline
        if not next_action or not deadline:
            out.append(_entry(
                "unconfirmed", gate, "blind_spot_plan_missing", bid,
                f"{BLIND_SPOT_CATEGORIES[category]}盲区必须带补测动作与期限；"
                "缺失时保持开口且不得计入关闭、不得核销收敛量", **base))
        else:
            out.append(_entry(
                "unconfirmed", gate, "blind_spot_open", bid,
                f"{BLIND_SPOT_CATEGORIES[category]}盲区待补测：{next_action}"
                f"（期限 {deadline}）；补测完成并复核前保持开口", **base))
        if closed_claim:
            out.append(_entry(
                "unconfirmed", gate, "blind_spot_close_denied", bid,
                f"{BLIND_SPOT_CATEGORIES[category]}盲区不得计入已关闭（方案 2.2）；"
                "保持开口，随补测完成与复核后再消解", **base))
    return out


def _blind_spot_closed_count(register):
    """经具名人类放行且物理不可测的留档关闭数（唯一合法关闭形态）。"""
    if not isinstance(register, dict):
        return 0
    return sum(
        1 for row in register.get("blind_spots") or []
        if isinstance(row, dict)
        and str(row.get("category") or "").strip() == "physical_untestable"
        and str(row.get("status") or "").strip().lower() in BLIND_SPOT_CLOSED_STATUSES
        and _blind_spot_release_problem(row)[1] is None)


def _verification_suggestion_entries(cases):
    """V 层建议（行业方法建议、材料未给规则）：按未确认披露，不转断言、不判缺陷。

    这类条目**永远只是提示**：没有闭环状态（既非"已执行"也非"已裁定"），
    因此显式标 advisory_only=true，报告不得把它当作缺口计数或结论依据——
    "有建议未落实"不等于"未覆盖"，也不因此压低技术结论。
    """
    if not isinstance(cases, dict) or "verification_suggestions" not in cases:
        return []
    rows = cases.get("verification_suggestions")
    if not isinstance(rows, list):
        return [_entry("unconfirmed", "cases", "verification_suggestion_invalid",
                       "verification_suggestions", "verification_suggestions 必须为数组；原字段未被静默忽略")]
    out = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            out.append(_entry("unconfirmed", "cases", "verification_suggestion_invalid",
                              f"index-{index}", "验证建议条目必须为对象；原条目保留在来源中",
                              advisory_only=True))
            continue
        vid = str(row.get("id") or f"index-{index}").strip()
        suggestion = str(row.get("suggestion") or "").strip()
        basis = str(row.get("basis") or "").strip()
        out.append(_entry(
            "unconfirmed", "cases", "verification_suggestion_unresolved", vid,
            suggestion or "登记了验证建议，但未提供建议正文",
            verification_id=vid, feature_id=row.get("feature_id"), basis=basis,
            advisory_only=True, closure="advisory"))
    return out


def _applicability_entries(cases, keywords):
    """四态适用性分账 + req_issue 候选。

    not_applicable → not_applicable（附 reason）；
    deferred/insufficient_evidence → unconfirmed；
    其中 reason 命中"需求未定义"关键词的，额外产出需求问题候选。
    有显式 requirement_ids 的来源按单个 REQ 聚合；多引用来源分别进入各 REQ，
    原始完整引用留在 source。无引用来源不互相推断同需求，逐条进入 unlinked 组。
    """
    if not cases:
        return [], []
    applicability = cases.get("applicability")
    if not isinstance(applicability, dict):
        return [], []
    entries, grouped = [], {}
    for key, value in applicability.items():
        if not isinstance(value, dict):
            continue
        state = value.get("state")
        reason = str(value.get("reason") or "")
        if state == "not_applicable":
            entries.append(_entry("not_applicable", "applicability", "attribute_not_applicable",
                                  key, reason, attribute=key))
        elif state in {"deferred", "insufficient_evidence"}:
            no_reason = not reason.strip()
            if no_reason:
                # 无原因的未确认项不得静默跳过：显式列示，保住"空格可枚举"。
                # 是否收紧 reason 校验属契约口径改动（须升版本），本视图不擅自收紧。
                entries.append(_entry("unconfirmed", "applicability",
                                      f"attribute_{state}_no_reason", key,
                                      "适用性裁定为未确认但未给原因",
                                      attribute=key, no_reason=True,
                                      disposition="未确认（无原因，未汇入 req_issue）"))
            else:
                entry = _entry("unconfirmed", "applicability", f"attribute_{state}",
                               key, reason, attribute=key, no_reason=False)
                entries.append(entry)
                hit = next((kw for kw in keywords if kw in reason), None)
                if not hit:
                    continue
                refs = _requirement_refs(value.get("requirement_ids"))
                source = dict(value)  # 保留原裁定中的证据引用等全部来源事实
                source.update({
                    "gap_id": entry["gap_id"],
                    "attribute": key,
                    "state": state,
                    "reason": reason,
                    "matched_keyword": hit,
                    "requirement_refs": refs,
                })
                if refs:
                    group_keys = [("requirement", ref) for ref in refs]
                else:
                    # 不同属性没有引用时不能被推断为同一需求；gap_id 同时稳定身份。
                    group_keys = [("unlinked", entry["gap_id"])]
                for group_type, group_value in group_keys:
                    unlinked = group_type == "unlinked"
                    group_key = (group_type, group_value)
                    candidate = grouped.get(group_key)
                    if candidate is None:
                        identity = (f"unlinked\x00{entry['gap_id']}" if unlinked
                                    else f"requirement\x00{group_value}")
                        candidate = {
                            "id": "REQISSUE-" + hashlib.sha256(
                                identity.encode("utf-8")).hexdigest()[:10],
                            "source": "req_issue",
                            "attribute": key,  # 兼容旧单来源字段；完整列表见 attributes
                            "state": state,
                            "reason": reason,
                            "matched_keyword": hit,
                            "requirement_refs": [] if unlinked else [group_value],
                            "requirement_unlinked": unlinked,
                            "attributes": [],
                            "reasons": [],
                            "sources": [],
                            "note": ("需求问题候选：进需求评审待确认，不判产品缺陷"
                                     + ("；缺少显式 requirement_ids，未关联具体需求"
                                        if unlinked else "")),
                        }
                        grouped[group_key] = candidate
                    if key not in candidate["attributes"]:
                        candidate["attributes"].append(key)
                    if reason not in candidate["reasons"]:
                        candidate["reasons"].append(reason)
                    candidate["sources"].append(dict(source))
    candidates = list(grouped.values())
    for candidate in candidates:
        # 多来源时保留可读的旧字段；结构化事实以 attributes/reasons/sources 为准。
        candidate["reason"] = "；".join(candidate["reasons"])
    return entries, candidates


ATTR_PREFIXES = ("gap:", "attack_surface:", "weak_assertion:", "unreachable:")


def _frontier_from_exploration(gate_payload):
    """探索门禁 next_actions.frontier：已见/未见状态指纹（增量5 汇入本视图）。"""
    if not gate_payload:
        return None
    gate = gate_payload.get("gate") if isinstance(gate_payload.get("gate"), dict) else gate_payload
    actions = gate.get("next_actions")
    frontier = actions.get("frontier") if isinstance(actions, dict) else None
    return frontier if isinstance(frontier, dict) else None


# 验证路径提示（只提示，不判定、不改分账、不压档）。规则保守：默认先由主体补证；
# 只有主体无法取得该证据、且专项能补新差异/关键证据时，才给出专项升级候选。
# 分类口径（1.5 修正）：结构化字段（kind/attribute）与明确阻塞事实优先，关键词仅辅助；
# 无法判定时退回 general 由主体结合业务判断。不把“无数据”“未提供设计稿”“待确认”
# 等歧义表述直接当环境阻塞或需求歧义。
UI_EVIDENCE_ATTRIBUTES = {"visual", "usability", "accessibility", "compatibility",
                          "performance", "content"}
UI_EVIDENCE_KINDS = {"ui_quality_gap"}
UI_EXPLORATION_VIEWS = {"界面样式", "交互易用性", "基础无障碍", "性能"}
SERVER_EVIDENCE_KINDS = {"server_gap", "api_gap", "api_contract_gap"}
UI_EVIDENCE_KEYWORDS = ("界面", "样式", "视觉", "响应式", "断点", "视口", "键盘", "焦点",
                        "对比度", "触控", "无障碍", "可访问", "溢出", "排版", "动效", "首响",
                        "布局", "截断", "文案", "易用", "交互", "兼容", "首屏", "CLS",
                        "卡顿", "重叠", "遮挡")
SERVER_EVIDENCE_KEYWORDS = ("保存", "持久化", "落库", "写入", "接口", "服务端", "后台",
                            "数据库", "越权", "权限", "重复提交", "幂等", "并发", "事务",
                            "回调", "导入", "导出", "一致性", "缓存", "同步")
INPUT_EVIDENCE_KEYWORDS = (
    # 账号
    "缺账号", "无账号", "缺少账号", "缺少测试账号", "无测试账号", "缺少可用账号",
    "缺测试账号", "无可用账号", "未提供测试账号",
    # 权限/环境/工具（真实外部阻塞）
    "缺权限", "无权限", "缺少权限", "权限不足", "无操作权限",
    "缺环境", "无环境", "环境不可用", "环境无法访问", "无法访问环境",
    "站点无法访问", "页面无法访问", "服务不可用",
    "缺工具", "缺少工具", "工具不可用",
    # 仅显式“测试数据”缺失算阻塞；业务上的“无数据/空状态”是待验证状态，不是环境阻塞
    "缺测试数据", "缺少测试数据", "无测试数据", "测试数据缺失", "未提供测试数据",
)
# 需求事实类歧义只认真实的“需求未定义/矛盾/歧义”措辞；普通“待确认/不清楚”可能是
# 测试条件（如“恢复时间待确认”），不得抢在账号/环境阻塞之前判为需求歧义。
CLARIFY_EVIDENCE_KEYWORDS = tuple(DEFAULT_REQ_ISSUE_KEYWORDS) + (
    "需求歧义", "需求冲突", "需求不一致", "需求不明确",
)

ROUTING_RULES = {
    "ui_quality": {
        "route": "main_then_figma",
        "escalate_to": "figma-ui-parity",
        "main_action": ("主体先按视觉/易用/无障碍/兼容/性能五视角与可量化测量直接核实并留证；"
                        "已有充分测量或证据可复用则不重复测。"),
        "use_specialist_when": ("主体无法取得该 UI 质量证据，且命中六类升级信号、需求明确 UI 质量义务，"
                                "或专项能补新的界面差异/关键测量证据。"),
        "do_not_use_specialist_when": ("主体已取得充分测量并可复核（已有充分测量则复用），"
                                       "或目标非 Web（原生 App/小程序等）等不适用场景。"),
        "preconditions": [
            "交互/写操作策略由该 skill 在本轮向用户取得；只读授权不等于交互选择",
            "保留完整 50 维定义与 notRun，只引用实际测得子集；无设计稿不得写还原度",
        ],
    },
    "server_side": {
        "route": "main_then_api",
        "escalate_to": "api-test",
        "main_action": ("主体先按用户可见结果核实（正常操作、重开详情/新会话、已授权现成导出）；"
                        "结论只写到所见层次，不凭提示推断落库。"),
        "use_specialist_when": ("主体可见层无法判定所需服务端行为（落盘/越权/幂等/并发/回调/"
                                "跨通道一致性），且已有过文档审查的正式契约/接口清单或等价正式依据；"
                                "正式 layer=api TC 只决定结果归属，不替代契约审查。"),
        "do_not_use_specialist_when": ("主体已用独立读回/重开/导出充分证实且无更高层疑点；"
                                       "无已审查契约或等价正式依据（R1 不允许行为执行，不得凭记忆造接口；"
                                       "正式 layer=api TC 本身不补足契约审查）。"),
        "preconditions": [
            "R1：契约先过文档审查（正式 layer=api TC 不替代契约审查）",
            "R2：写操作与清理逐次取得本次授权",
            "结果按 runbook-gates §3 定位：正式 TC 回填一次，不另建 EXP",
        ],
    },
    "requirement_ambiguity": {
        "route": "clarify_or_review",
        "escalate_to": None,
        "main_action": ("先对照需求原文与可用知识库原文澄清歧义；必要时走 requirement-review；"
                        "不凭假设判实现缺陷。"),
        "use_specialist_when": "不派执行专项：缺的是需求事实或判据，不是测量手段。",
        "do_not_use_specialist_when": "无。",
        "preconditions": ["把歧义和能区分解释的最小场景交用户/需求方确认"],
    },
    "input_or_environment": {
        "route": "recover_or_record_gap",
        "escalate_to": None,
        "main_action": ("写清缺的条件与最小恢复动作；能自主解决的先解决（如换授权内可用入口），"
                        "不能则保留缺口。"),
        "use_specialist_when": "不派专项伪造证据。",
        "do_not_use_specialist_when": "无。",
        "preconditions": [],
    },
    "general": {
        "route": "main_only",
        "escalate_to": None,
        "main_action": ("主体在现有授权内用真实操作与独立读回补齐证据；已有充分证据/测量则复用。"
                        "路由只是提示：无法由结构化属性或明确事实判定时，由主体结合业务上下文判断"
                        "是待测页面状态（如空数据/空态）、UI 质量还是环境阻塞。"),
        "use_specialist_when": ("仅当现场事实显示该缺口属于 UI 质量或服务端判据且主体无法取得时，"
                                "按对应专项条件升级。"),
        "do_not_use_specialist_when": "主体可直接核实或已有充分证据时，不因缺口存在而调用专项。",
        "preconditions": [],
    },
}

ROUTING_AFTER_RESULT = {
    "pass": "只关闭本 gap 及其明确断言语义，不自动覆盖同一 REQ 的其他承诺；回填后重跑 gap_view 确认缺口消失。",
    "fail": ("保留首败、正常对照与证据；按 observation_to_lead/缺陷流程处理，"
             "并扩展相邻入口、状态或数据，把新增验证纳入下一批。"),
    "unresolved": "warn/pending/notRun/dataMissing 保持缺口，不算通过；写明未验证层次、补测条件与下次动作。",
    "new_difference": ("专项发现计划外业务差异：作为新观察/候选登记并调整后续风险面与批次，"
                       "不得只留在附件或直接算已覆盖。"),
    "no_new_evidence": "专项未带来新差异或关键证据且主体已充分验证：记录不重复调用的理由，停止追加专项。",
}


def _routing_decision(entry):
    """把一条缺口归到验证路径家族，返回 (key, routing_basis)。

    优先级：结构化字段（open_question/attribute/kind/探索视角）与明确阻塞事实；
    关键词只在结构化信息不足时作辅助；无法判定返回 general + fallback，交主体判断。
    advisory 项返回 (None, "advisory")，不进入路径提示。
    """
    kind = str(entry.get("kind") or "")
    if entry.get("advisory_only") or kind == "verification_suggestion_unresolved":
        return None, "advisory"
    target = str(entry.get("target") or "")
    reason = str(entry.get("reason") or "")
    text = f"{kind} {target} {reason}"
    attr = str(entry.get("attribute") or "").strip().lower()
    if kind.startswith("open_question"):
        return "requirement_ambiguity", "structured"
    if any(k in reason for k in CLARIFY_EVIDENCE_KEYWORDS):
        return "requirement_ambiguity", "requirement_fact"
    if any(k in text for k in INPUT_EVIDENCE_KEYWORDS):
        return "input_or_environment", "blocking_fact"
    if attr in UI_EVIDENCE_ATTRIBUTES or kind in UI_EVIDENCE_KINDS:
        return "ui_quality", "structured"
    if (str(entry.get("source_gate") or "") == "exploration"
            and kind == "missing_view" and target in UI_EXPLORATION_VIEWS):
        return "ui_quality", "structured"
    if attr in {"security", "api", "server"} or kind in SERVER_EVIDENCE_KINDS:
        return "server_side", "structured"
    if attr:
        # 已有结构化属性但不属于视觉/服务端：不得仅因文案含“界面/UI”等词一律转专项。
        return "general", "fallback_main_judgment"
    ui_hits = sum(1 for k in UI_EVIDENCE_KEYWORDS if k in text)
    server_hits = sum(1 for k in SERVER_EVIDENCE_KEYWORDS if k in text)
    if ui_hits > server_hits:
        return "ui_quality", "keyword"
    if server_hits > ui_hits:
        return "server_side", "keyword"
    return "general", "fallback_main_judgment"


REUSE_DECISIONS = (
    "reuse_existing_evidence",
    "not_reusable_missing_independent_readback",
    "not_reusable_entry_or_version_changed",
    "not_reusable_independent_required",
    "unverified_scope_check_needed",
)
REUSE_CHECK_CONTRACT = {
    "field": "entry.evidence_reuse（可选，只影响路由建议，不改分账/判定/证据等级）",
    "fields": {
        "object_relation": "same | different_entry_or_version",
        "independent_readback": "present | missing | not_applicable",
        "independent_required": "bool（必须显式提供；明确要求独立复测/不同视口/不同角色/独立来源时为 true；仅显式布尔 false 才允许复用）",
        "evidence_complete": "bool（同判据实测证据是否完整）",
    },
    "rules": ("复用须显式布尔 false；缺失或类型错误不降级；无复用信息保留原建议。"
              "同对象且同版本同状态、显式 independent_required=false（布尔）、"
              "独立读回为 present/not_applicable 且证据完整 "
              "→ reuse_existing_evidence（降为 main_only，引用不重复采集）；"
              "缺少独立读回 → not_reusable_missing_independent_readback；"
              "入口或版本不同 → not_reusable_entry_or_version_changed；"
              "独立复测/不同视口角色来源要求 → not_reusable_independent_required；"
              "未提供范围事实或独立要求缺失/类型错误 → unverified_scope_check_needed，调专项前须先核对。"
              "同源材料不算多方独立证据；路由只是建议。"),
}


def _reuse_verdict(entry):
    """同对象证据复用核对（只给路由建议，不改分账、不改 TC 判定、不改证据等级）。"""
    ev = entry.get("evidence_reuse")
    if not isinstance(ev, dict):
        return {"decision": "unverified_scope_check_needed",
                "reason": "未提供同对象/同版本/同状态证据范围事实；调专项前先核对已有实测证据，"
                          "已有完整证据则引用不重复采集，缺独立读回或入口/版本不同不得替代"}
    if ev.get("independent_required") is True:
        return {"decision": "not_reusable_independent_required",
                "reason": "明确要求独立复测、不同视口、不同角色或独立来源：已有证据不得替代"}
    relation = str(ev.get("object_relation") or "")
    readback = str(ev.get("independent_readback") or "")
    if relation == "different_entry_or_version":
        return {"decision": "not_reusable_entry_or_version_changed",
                "reason": "证据入口或版本与当前对象不同：不可替代，按本路由补证"}
    if readback == "missing":
        return {"decision": "not_reusable_missing_independent_readback",
                "reason": "缺少独立读回：仅有操作提示或同源材料，不能替代独立核实"}
    if (relation == "same" and ev.get("evidence_complete") is True
            and ev.get("independent_required") is False
            and readback in {"present", "not_applicable"}):
        return {"decision": "reuse_existing_evidence",
                "reason": "同对象同版本同状态已有满足判据的完整实测证据：引用并留痕，不重复采集"}
    return {"decision": "unverified_scope_check_needed",
            "reason": "范围事实不完整：调专项前先核对同对象/同版本/同状态证据是否已满足判据"}


def _verification_routing(buckets):
    """从三类分账派生验证路径提示；只读、只提示，不改变任何缺口计数或结论。"""
    items = []
    counts = {"total": 0, "advisory_skipped": 0, "by_route": {}, "by_evidence_kind": {}}
    for bucket_name in ("uncovered", "unconfirmed"):
        for entry in buckets.get(bucket_name) or []:
            key, basis = _routing_decision(entry)
            if key is None:
                counts["advisory_skipped"] += 1
                continue
            rule = ROUTING_RULES[key]
            route, escalate_to = rule["route"], rule["escalate_to"]
            reuse = _reuse_verdict(entry) if route in {"main_then_figma", "main_then_api"} else None
            if reuse and reuse["decision"] == "reuse_existing_evidence":
                # 路由建议降为复用已有证据：不改分账桶、不改条目本身
                route, escalate_to = "main_only", None
                basis = "reuse_same_object_evidence"
            item = {
                "gap_id": entry["gap_id"],
                "bucket": entry["bucket"],
                "source_gate": entry.get("source_gate"),
                "kind": entry.get("kind"),
                "target": entry.get("target"),
                "evidence_kind": key,
                "route": route,
                "escalate_to": escalate_to,
                "routing_basis": basis,
                "advisory_only": True,
            }
            if reuse:
                item["evidence_reuse_decision"] = reuse["decision"]
                item["evidence_reuse_reason"] = reuse["reason"]
            refs = entry.get("requirement_refs")
            if refs:
                item["requirement_refs"] = list(refs)
            items.append(item)
            counts["total"] += 1
            counts["by_route"][route] = counts["by_route"].get(route, 0) + 1
            counts["by_evidence_kind"][key] = counts["by_evidence_kind"].get(key, 0) + 1
    return {
        "schema": "gap-verification-routing/1",
        "advisory_only": True,
        "policy": ("只给验证路径建议，不判缺陷、不改分账、不压档、不替代证据：先由主体补证，"
                   "主体已能充分验证或已有可复用测量时不调专项；只有主体无法取得该证据，"
                   "且专项能发现新差异、消解原本无法判断的问题或补充关键证据时才升级。"
                   "分类优先用结构化属性与明确阻塞事实，关键词仅辅助；"
                   "routing_basis=fallback_main_judgment 表示需主体结合业务上下文判断。"
                   "同对象同版本同状态的完整证据可引用（evidence_reuse_decision="
                   "reuse_existing_evidence 时路由降为 main_only）；缺独立读回、入口/版本不同、"
                   "被要求独立复测/不同视口角色或独立来源时不可替代；同源材料不算多方独立证据。"),
        "evidence_reuse_contract": REUSE_CHECK_CONTRACT,
        "rules": ROUTING_RULES,
        "after_result": ROUTING_AFTER_RESULT,
        "counts": counts,
        "items": items,
    }


def _attribution_check(payload, known_gap_ids):
    """校验漏网归因的反查链接（runbook-gates §5「漏网归因」）。

    归因只是补充说明，不是翻案：无效条目进 attribution_gaps 如实披露，不判缺陷。
    """
    if not payload:
        return [], []
    rows = payload.get("attributions") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return [], [{"defect_id": "", "missed_by": "",
                     "reason": "attributions 必须为数组"}]
    resolved, gaps = [], []
    for row in rows:
        if not isinstance(row, dict):
            gaps.append({"defect_id": "", "missed_by": "",
                         "reason": "归因条目必须为对象"})
            continue
        defect = str(row.get("defect_id") or "").strip()
        missed = str(row.get("missed_by") or "").strip()
        if not defect:
            gaps.append({"defect_id": "", "missed_by": missed, "reason": "缺 defect_id"})
            continue
        if not missed.startswith(ATTR_PREFIXES):
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": "missed_by 须为 gap:/attack_surface:/weak_assertion:/unreachable: 之一"})
            continue
        kind, _, ref = missed.partition(":")
        ref = ref.strip()
        if not ref:
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": f"{kind} 归因缺反查值"})
        elif kind == "gap" and ref not in known_gap_ids:
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": "反查失败：统一缺口视图内没有这个 gap_id"})
        elif kind == "weak_assertion" and not ref.startswith("AS-"):
            gaps.append({"defect_id": defect, "missed_by": missed,
                         "reason": "弱断言编号须以 AS- 开头"})
        else:
            resolved.append({**row, "kind": kind, "ref": ref})
    return resolved, gaps


def _reentry_candidates(attributions, attribution_gaps, unregistered):
    """Z3 计划外回流链（对齐/补残差，2026-12-14 终裁）：归因反查的下游派生视图。

    反向先行（已有缺陷→四形态→反查目标存在，只读台账）：复用 _attribution_check
    结果——命中条目转回灌候选（目标已被反查证实存在）；形态非法/目标不存在进
    rejected 留痕（不成假条、不静默丢）。
    正向（计划外执行→自动产方向候选）：iteration_delta 的 unregistered_expansion
    披露项（attempt 清单，照常计增量只披露）转计划外执行候选。
    纪律：只产候选——零判定字段（无 severity/verdict/status/bucket）；
    unregistered_expansion 字段语义、停机判定、ready_pending 口径三不动；
    结论上限仍由 execution_ledger._verdict_ceiling 唯一算出。
    """
    def _rid(seed):
        # 契约 §3：candidate_id 须为 `${PREFIX}-<16hex>`。此处不复用模块级
        # _hash_token——它是"剥离 sha256: 前缀并小写"的既有工具，对任意文本
        # 会原样返回，产出 `RE-...|...` 非法 ID，会被消费端整批拒绝。
        return "RE-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]

    candidates, rejected = [], []
    for row in attributions:
        candidates.append({
            "candidate_id": _rid(
                f"attribution|{row.get('kind')}|{row.get('ref')}|{row.get('defect_id')}"),
            "source": "attribution_reentry",
            "kind": row.get("kind"),
            "ref": row.get("ref"),
            "defect_id": row.get("defect_id"),
            "missed_by": row.get("missed_by"),
            "basis": f"漏网归因反查命中（{row.get('kind')}:{row.get('ref')}）——"
                     "方向候选回灌，登记走候选区（非正式条目）",
        })
    for gap in attribution_gaps:
        rejected.append({
            "source": "attribution_rejected",
            "defect_id": gap.get("defect_id"),
            "missed_by": gap.get("missed_by"),
            "reason": gap.get("reason"),
        })
    seen_attempts = set()
    for item in unregistered or []:
        if isinstance(item, dict):
            attempt = str(item.get("attempt_id") or "").strip()
            surf = str(item.get("surf_id") or "").strip()
            case_id = str(item.get("case_id") or "").strip()
        else:
            attempt, surf, case_id = str(item).strip(), "", ""
        if not attempt:
            rejected.append({"source": "unregistered_expansion", "attempt_id": "",
                             "reason": "缺 attempt_id"})
            continue
        if attempt in seen_attempts:
            continue
        seen_attempts.add(attempt)
        candidates.append({
            "candidate_id": _rid(f"unregistered|{attempt}"),
            "source": "unregistered_expansion",
            "attempt_id": attempt,
            "surf_id": surf,
            "case_id": case_id,
            "basis": "计划外执行披露（iteration_delta unregistered_expansion，"
                     "照常计增量）——方向候选待登记，登记走候选区",
        })
    return {"candidates": candidates, "rejected": rejected,
            "counts": {"candidates": len(candidates), "rejected": len(rejected)},
            "note": ("派生视图只产候选：不自动入清单、不执行、不判定；"
                     "消费走《候选消费契约 v1》候选区（非正式条目）")}


def build(coverage=None, state=None, exploration=None, attack=None, cases=None,
          change_impact=None, attribution=None, oracle_cross=None,
          blind_spots=None,
          keywords=DEFAULT_REQ_ISSUE_KEYWORDS, execution=None,
          phase_state=None, dirty_dispositions=None, outcomes=None,
          unregistered=None):
    execution = _normalize_execution(execution, outcomes)
    entries = []
    entries += _coverage_entries(coverage)
    entries += _state_entries(state)
    entries += _exploration_entries(exploration)
    entries += _attack_entries(attack)
    dirty_review = _review_dirty_cases(
        change_impact, execution=execution, phase_state=phase_state,
        dirty_dispositions=dirty_dispositions)
    entries += _change_impact_entries(change_impact, dirty_review=dirty_review)
    app_entries, req_issue_candidates = _applicability_entries(cases, keywords)
    entries += app_entries
    entries += _open_question_entries(cases)
    entries += _coverage_direction_entries(cases)
    entries += _verification_suggestion_entries(cases)
    entries += _blind_spot_entries(blind_spots)

    buckets = {"uncovered": [], "unconfirmed": [], "not_applicable": []}
    for item in entries:
        buckets.setdefault(item["bucket"], []).append(item)
    verification_routing = _verification_routing(buckets)

    # 口径②（2026-12-11 定案）：真缺口（uncovered）补「补测动作＋期限」字段＋字段级守卫。
    # 字段级守卫只校验**已给值**的形态（动作非空、期限为 ISO 日期）——
    # 给了空值不算给了计划；两者皆缺只计数披露，不阻断（判定属裁决）。
    uncovered_no_remediation = 0
    uncovered_field_issues = []
    for item in buckets["uncovered"]:
        action = str(item.get("next_action") or "").strip()
        deadline = str(item.get("deadline") or "").strip()
        item["next_action"] = action
        item["deadline"] = deadline
        if not action and not deadline:
            uncovered_no_remediation += 1
            continue
        if action and not deadline or deadline and not action:
            item["remediation_field_issue"] = (
                "补测计划不完整：next_action 与 deadline 必须成对登记"
                + ("" if action else "（缺 next_action）")
                + ("" if deadline else "（缺 deadline）"))
            uncovered_field_issues.append(item["gap_id"])
        if deadline:
            try:
                datetime.date.fromisoformat(deadline)
            except ValueError:
                item["remediation_field_issue"] = f"deadline 非法日期：{deadline}"
                uncovered_field_issues.append(item["gap_id"])

    attributions, attribution_gaps = _attribution_check(
        attribution, {item["gap_id"] for item in entries})
    reentry = _reentry_candidates(attributions, attribution_gaps, unregistered)
    # 归因回填：命中的缺口挂上缺陷 id（只增标注，不改分账类别——分类修正归裁决）
    linked = {}
    for row in attributions:
        if row.get("kind") == "gap":
            linked.setdefault(row["ref"], []).append(row.get("defect_id"))
    for item in entries:
        if item["gap_id"] in linked:
            item["linked_defects"] = linked[item["gap_id"]]
            # 方案"缺口分类修正"的回填形态：只给建议，不自动改分账——分类修正属裁决
            item["reclassification_suggestion"] = (
                "该缺口有漏网缺陷归因，建议裁决复核其应覆盖/未确认/不适用分账")
    frontier = _frontier_from_exploration(exploration)

    source_values = {
        "coverage": coverage, "state": state, "exploration": exploration,
        "attack": attack, "change_impact": change_impact, "cases": cases,
        "blind_spots": blind_spots,
    }
    # “提供”只看是否传入，不看载荷真假：cases={} 是已提供的空对象，
    # 与 cases=None（文件缺失）语义不同，不能把未知当成零条适用项。
    sources_present = {name: value is not None for name, value in source_values.items()}
    missing_sources = [name for name in BASE_SOURCE_NAMES if not sources_present[name]]
    coverage_status = "complete" if not missing_sources else "partial"
    impact_hash = _hash_token((change_impact or {}).get("design_hash")) \
        if isinstance(change_impact, dict) else None
    design_hash_mismatches, stale_design_basis = [], []
    if impact_hash:
        for source_name, payload in (("coverage", coverage), ("state", state),
                                      ("exploration", exploration), ("cases", cases)):
            if not isinstance(payload, dict):
                continue
            basis = payload.get("design_basis")
            actual = _hash_token(basis.get("design_hash")) if isinstance(basis, dict) else None
            if actual and actual != impact_hash:
                stale_design_basis.append(source_name)
                design_hash_mismatches.append({
                    "source": source_name, "expected_design_hash": impact_hash,
                    "actual_design_hash": actual,
                    "disposition": "stale_source_recompute_required_no_auto_reclassify",
                })
    disclosure = []
    if stale_design_basis:
        disclosure.append(
            "以下来源的设计哈希不一致（design_basis.design_hash vs change_impact）："
            + "、".join(stale_design_basis)
            + "。其覆盖/缺口可能基于旧设计，应重算对应矩阵/清单后再引用；"
              "此处不自动新增 dirty、不改变 covered 或缺口分账。")
    if "change_impact" in missing_sources:
        disclosure.append(
            "未提供变更影响面：若本轮存在需求/设计修订，应先用 change_impact.py "
            "（必要时 --prev-design）重算 dirty_case_ids；缺失不代表没有回归义务。")
    if missing_sources:
        disclosure.append(
            "来源覆盖为 partial：以下六类基础来源产物缺失，对应缺口未纳入本视图："
            + "、".join(missing_sources)
            + "。counts.total 只是本次实际聚合的条目数；未知不等于0，不能据此断言没有缺口。")
    else:
        disclosure.append(
            "来源覆盖为 complete：六类基础来源均已提供；oracle_cross/attribution "
            "仅为可选增强，不影响该状态。complete 只表示输入覆盖完整，不表示无缺口或验收通过。")
    if dirty_review["dirty_case_ids"] and execution is None:
        disclosure.append(
            "未提供执行台账 outcomes：不能确认 dirty 用例是否已在变更后重跑；"
            "未取得时间/版本依据的 PASS/FAIL 一律保留 pending，不擅自处置。")
    if dirty_review["dirty_disposition_issues"]:
        unresolved_issue_ids = set(dirty_review["pending_dirty_case_ids"])
        blocking_issues = [issue for issue in dirty_review["dirty_disposition_issues"]
                           if issue.split(":", 1)[0] in unresolved_issue_ids]
        if blocking_issues:
            disclosure.append(
                "部分 dirty 处置申请无效，相关用例仍保留未确认缺口："
                + "；".join(blocking_issues))
    weak_evidence = [cid for cid in dirty_review["pending_dirty_case_ids"]
                     if any("时间/版本依据不足" in reason
                            for reason in dirty_review["dirty_pending_reasons"].get(cid, []))]
    if weak_evidence:
        disclosure.append(
            "dirty 重跑确认的时间/版本依据不足（" + "、".join(weak_evidence)
            + "）：相关 PASS/FAIL 不会被用来关闭 pending；逐项原因见 "
              "dirty_pending_reasons。")
    resolved_dirty = {cid: row for cid, row in dirty_review["dirty_case_resolutions"].items()
                      if row.get("status") in {"deferred", "amended"}}
    if resolved_dirty:
        disclosure.append(
            "以下 dirty 用例已有原因及批准的延期/修订处置（仅关闭重跑待办，"
            "不删除原始标脏、首败或缺陷历史）："
            + "；".join(f"{cid}={row['status']}（{row.get('reason') or ''}，"
                        f"批准状态 {row.get('approval_status') or '已批准'}）"
                        for cid, row in resolved_dirty.items()))
    if attack and attack.get("notices"):
        disclosure.append(f"attack 门禁另有 {len(attack['notices'])} 条披露（不弱化结论），"
                          "不计入三类缺口")
    req_issue_source_gap_ids = {
        source["gap_id"] for candidate in req_issue_candidates
        for source in candidate.get("sources") or [] if source.get("gap_id")
    }
    unconfirmed_without_req_issue = [
        e for e in buckets["unconfirmed"]
        if e["source_gate"] == "applicability" and not e.get("no_reason")
        and e["gap_id"] not in req_issue_source_gap_ids
    ]
    if unconfirmed_without_req_issue:
        disclosure.append(
            f"{len(unconfirmed_without_req_issue)} 项未确认的适用性裁定原因不属需求未定义"
            "（可能是环境/授权/数据原因），未生成需求问题候选")
    unlinked_req_issue_candidates = [c for c in req_issue_candidates
                                     if c.get("requirement_unlinked")]
    linked_req_issue_candidates = [c for c in req_issue_candidates
                                   if not c.get("requirement_unlinked")]
    req_issue_by_requirement = {}
    for candidate in linked_req_issue_candidates:
        for ref in candidate.get("requirement_refs") or []:
            req_issue_by_requirement.setdefault(ref, []).append(candidate)
    req_issue_candidate_groups = {
        "linked": linked_req_issue_candidates,
        "unlinked": unlinked_req_issue_candidates,
        "by_requirement": req_issue_by_requirement,
    }
    if unlinked_req_issue_candidates:
        disclosure.append(
            f"{len(unlinked_req_issue_candidates)} 条需求问题候选未提供 requirement_ids："
            "已在 req_issue_candidate_groups.unlinked 单独分组并保留原来源，"
            "未伪造需求关联；不影响 unconfirmed 分账或门禁判定。")
    no_reason_items = [e for e in buckets["unconfirmed"] if e.get("no_reason")]
    if no_reason_items:
        disclosure.append(
            f"{len(no_reason_items)} 项适用性裁定为未确认但无原因，已显式列作"
            "「未确认（无原因，未汇入 req_issue）」："
            + "、".join(str(e.get("attribute") or e["target"]) for e in no_reason_items))
    open_questions = [e for e in buckets["unconfirmed"] if e.get("open_question")]
    if open_questions:
        unlinked = sum(1 for e in open_questions if e.get("requirement_unlinked"))
        disclosure.append(
            f"{len(open_questions)} 项评审未决问题仍未确认（其中 {unlinked} 项未关联到需求）："
            "正文、来源、责任与下一步保留在 open_question_unresolved 条目；"
            "这些是需求待确认事项，不是产品缺陷，未自动转成断言或 req_issue 候选。")
    if attribution_gaps:
        disclosure.append(f"{len(attribution_gaps)} 条漏网归因反查不成立，见 attribution_gaps")
    if reentry["counts"]["candidates"]:
        disclosure.append(f"回灌链产出 {reentry['counts']['candidates']} 条方向候选"
                          "（见 reentry_candidates，只产候选不判定）")
    if reentry["counts"]["rejected"]:
        disclosure.append(f"回灌链拒绝 {reentry['counts']['rejected']} 条"
                          "（形态非法/目标不存在/缺 attempt_id，见 reentry_candidates.rejected）")
    if oracle_cross:
        disclosure.append(
            f"判据形式交叉表：{len(oracle_cross.get('matrix') or [])} 个 method×oracle 组合"
            "（见 oracle_cross 字段，只披露不压档）")
    if blind_spots is not None:
        bs_entries = [e for e in entries if e.get("blind_spot")]
        bs_open = sum(1 for e in bs_entries if e["kind"] == "blind_spot_open")
        bs_denied = sum(1 for e in bs_entries if e["kind"] == "blind_spot_close_denied")
        bs_invalid = sum(1 for e in bs_entries if e["kind"] in {
            "blind_spot_register_invalid", "blind_spot_category_invalid",
            "blind_spot_reason_missing", "blind_spot_plan_missing"})
        bs_closed = _blind_spot_closed_count(blind_spots)
        disclosure.append(
            f"盲区三分类账：开口 {bs_open} 项、关闭被拒 {bs_denied} 项、"
            f"登记不完整 {bs_invalid} 项、经人类放行确认关闭 {bs_closed} 项；"
            "工程未投入/成本暂缓类不计入已关闭，仅物理不可测类可经人类放行确认后留档关闭"
            "（见 blind_spots 字段，只披露不压档）")
    if frontier and frontier.get("novel_fingerprints"):
        disclosure.append(
            f"前沿指纹：{len(frontier['novel_fingerprints'])} 个未见状态待展开"
            "（见 frontier 字段，只披露不压档）")
    routing_counts = verification_routing["counts"]
    if routing_counts["total"] or routing_counts["advisory_skipped"]:
        by_route = "、".join(f"{key}={value}" for key, value in
                            sorted(routing_counts["by_route"].items())) or "无"
        disclosure.append(
            f"验证路径提示：{routing_counts['total']} 条缺口已给建议路径（{by_route}）；"
            "只提示不判定、不改分账、不压档，先主体补证、满足条件才升级专项"
            "（见 verification_routing）")

    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "coverage_status": coverage_status,
        "sources_present": sources_present,
        "sources": sources_present,  # 兼容旧消费者；与 sources_present 同值
        "missing_sources": missing_sources,
        "source_definition": {
            "base_required": list(BASE_SOURCE_NAMES),
            "optional_enhancements": list(OPTIONAL_ENHANCEMENT_NAMES),
            "presence": "参数不为 None 即视为已提供；空对象是空数据，不等同于文件缺失",
            "total": "counts.total 是本次实际聚合的条目数，不是完整缺口数；partial 时未知不等于0",
        },
        "design_basis": (change_impact or {}).get("design_id") or "",
        "design_hash": (change_impact or {}).get("design_hash") or None,
        "stale_design_basis": stale_design_basis,
        "design_hash_mismatches": design_hash_mismatches,
        "dirty_case_ids": dirty_review["dirty_case_ids"],
        "pending_dirty_case_ids": dirty_review["pending_dirty_case_ids"],
        "dirty_case_resolutions": dirty_review["dirty_case_resolutions"],
        "dirty_pending_reasons": dirty_review["dirty_pending_reasons"],
        "dirty_disposition_issues": dirty_review["dirty_disposition_issues"],
        "execution_basis": dirty_review["execution_basis"],
        "phase_state_basis": dirty_review["phase_state_basis"],
        "dirty_dispositions_basis": dirty_review["dirty_dispositions_basis"],
        "counts": {
            "uncovered": len(buckets["uncovered"]),
            "unconfirmed": len(buckets["unconfirmed"]),
            "not_applicable": len(buckets["not_applicable"]),
            "uncovered_without_remediation": uncovered_no_remediation,
            "uncovered_remediation_field_issues": len(set(uncovered_field_issues)),
            "req_issue_candidates": len(req_issue_candidates),
            "attributions": len(attributions),
            "attribution_gaps": len(attribution_gaps),
            "reentry_candidates": reentry["counts"]["candidates"],
            "reentry_rejected": reentry["counts"]["rejected"],
            "total": len(entries),
        },
        "uncovered": buckets["uncovered"],
        "unconfirmed": buckets["unconfirmed"],
        "not_applicable": buckets["not_applicable"],
        "req_issue_candidates": req_issue_candidates,
        "unlinked_req_issue_candidates": unlinked_req_issue_candidates,
        "req_issue_candidate_groups": req_issue_candidate_groups,
        "attributions": attributions,
        "attribution_gaps": attribution_gaps,
        "reentry_candidates": reentry,
        "oracle_cross": oracle_cross or None,
        "blind_spots": blind_spots or None,
        "frontier": frontier,
        "remediation_guard": {
            "rule": ("真缺口（uncovered）须成对登记 next_action＋deadline；"
                     "只给其一或期限非法计字段问题，两者皆缺计入待补计划数"),
            "uncovered_without_remediation": uncovered_no_remediation,
            "field_issue_gap_ids": sorted(set(uncovered_field_issues)),
        },
        "verification_routing": verification_routing,
        "disclosure": disclosure,
        "note": ("派生视图：三类分账只做聚合，不判缺陷、不改任何门禁结论上限；"
                 "gap_id 由来源门禁+种类+目标稳定派生，可复算；"
                 "补测计划字段守卫只披露，不阻断"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="统一缺口视图（只读派生）")
    ap.add_argument("--workspace", help="从中自动发现四类既有产物与 cases-*.json")
    ap.add_argument("--coverage", help="coverage-matrix.json")
    ap.add_argument("--state", help="state-matrix.json")
    ap.add_argument("--exploration", help="exploration-gate.json")
    ap.add_argument("--attack", help="attack-coverage.json")
    ap.add_argument("--change-impact", dest="change_impact", help="change_impact.py 输出 JSON")
    ap.add_argument("--execution",
                    help="可选：execution_ledger.py summary JSON；仅 compatible=true 且 "
                         "baseline.design_hash 与标脏 design_hash 一致时，认可 PASS/FAIL 已重跑")
    ap.add_argument("--phase-state", dest="phase_state",
                    help="可选：phase_gate.py 状态 JSON；只接受 amendments 中显式关联 case 且"
                         "有原因、已批准的修订，不解析 note 猜测关联")
    ap.add_argument("--dirty-dispositions", dest="dirty_dispositions",
                    help="可选：case_id→{status: rerun_done/deferred/amended, reason, "
                         "attempt_id?, evidence?}；rerun_done 的 attempt_id 必须能在当前 "
                         "execution/outcomes 中核验为本 case 的有效 PASS/FAIL 完成尝试，"
                         "并满足 design/time 条件；evidence 仅辅助；"
                         "deferred/amended 必须同时有非空原因和显式批准")
    ap.add_argument("--attribution", help="漏网归因表 JSON（missed_by 反查校验）")
    ap.add_argument("--unregistered",
                    help="计划外执行回流 JSON（iteration_delta unregistered_expansion "
                         "attempt 清单；元素为 attempt_id 字符串或含 "
                         "attempt_id/surf_id/case_id 的对象）")
    ap.add_argument("--oracle-cross", dest="oracle_cross",
                    help="oracle_cross.py 输出 JSON（挂入缺口视图作披露）")
    ap.add_argument("--blind-spots", dest="blind_spots",
                    help="可选：盲区三分类登记 JSON（顶层 blind_spots 数组；category ∈ "
                         "physical_untestable/engineering_not_invested/cost_deferred；"
                         "后两类须带 next_action+deadline，不计入已关闭；"
                         "仅物理不可测类可经 release_confirmed=true + 具名人类放行人 "
                         "release_approved_by（非智能体身份）留档关闭）")
    ap.add_argument("--cases", help="cases-*.json（用于 applicability 四态与 req_issue 汇入）")
    ap.add_argument("--out", help="输出 gap-view.json 路径（缺省只打印摘要）")
    ap.add_argument("--emit-req-issues", help="把需求问题候选另存为 JSON")
    ap.add_argument("--req-issue-keyword", action="append", dest="keywords",
                    help="追加判定'原因属需求未定义'的关键词")
    args = ap.parse_args(argv)

    paths = {"coverage": args.coverage, "state": args.state,
             "exploration": args.exploration, "attack": args.attack,
             "change_impact": args.change_impact}
    cases_path = args.cases
    if args.workspace:
        root = Path(args.workspace)
        for key, name in DEFAULT_FILES.items():
            if not paths.get(key):
                paths[key] = str(root / name)
        if not cases_path:
            found = sorted(root.glob("cases-*.json"))
            if found:
                cases_path = str(found[0])
    if not any(paths.values()) and not cases_path:
        print("至少提供 --workspace 或一个来源产物路径", file=sys.stderr)
        return 2

    try:
        coverage = _load(paths["coverage"])
        state = _load(paths["state"])
        exploration = _load(paths["exploration"])
        attack = _load(paths["attack"])
        change_impact = _load(paths["change_impact"])
        cases = _load(cases_path)
        execution = _load(args.execution)
        phase_state = _load(args.phase_state)
        dirty_dispositions = _load(args.dirty_dispositions)
        attribution = _load(args.attribution)
        unregistered = _load(args.unregistered)
        oracle_cross = _load(args.oracle_cross)
        blind_spots = _load(args.blind_spots)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    keywords = tuple(DEFAULT_REQ_ISSUE_KEYWORDS) + tuple(args.keywords or ())
    view = build(coverage, state, exploration, attack, cases,
                 change_impact=change_impact, attribution=attribution,
                 oracle_cross=oracle_cross, blind_spots=blind_spots,
                 execution=execution,
                 phase_state=phase_state, dirty_dispositions=dirty_dispositions,
                 keywords=keywords, unregistered=unregistered)

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.emit_req_issues:
        dest = Path(args.emit_req_issues)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({
            "schema_version": SCHEMA_VERSION,
            "tool_version": TOOL_VERSION,
            "generated_at": view["generated_at"],
            "candidates": view["req_issue_candidates"],
            "unlinked_candidates": view["unlinked_req_issue_candidates"],
            "candidate_groups": view["req_issue_candidate_groups"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    c = view["counts"]
    print(f"缺口视图：应覆盖未覆盖 {c['uncovered']} · 未确认 {c['unconfirmed']} · "
          f"不适用 {c['not_applicable']} · 需求问题候选 {c['req_issue_candidates']}")
    print(f"补测计划守卫：待补计划 {c['uncovered_without_remediation']}"
          f" · 字段问题 {c['uncovered_remediation_field_issues']}")
    for line in view["disclosure"]:
        print(f"披露：{line}")
    routing = view["verification_routing"]["counts"]
    if routing["total"]:
        print(f"验证路径提示：{routing['total']} 条缺口（只提示不判定；"
              f"见 gap-view.json 的 verification_routing）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
