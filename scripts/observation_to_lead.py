#!/usr/bin/env python3
"""专项观察结果 → OBS-ACT- 线索转换（M2/M4 验收修订）。

把 `runtime_observability.js` 的 collect 输出（findings 带 `confirmed`/`pending`
判定）转换为**主流程可消费的 OBS-ACT- 采集记录**：

- **剥离判定**：`status`/`severity`/`confidence`/`raw` 一律不写入记录顶层；
  可观测事实（事件 kind/text/at、请求 method/url/status/ok/at）落入 `observed`；
- **改写线索**：每条 finding 转为 `lead`（只含 `suspicion`/`basis`/`where` 三键），
  依据按维度指向独立通道（console/网络/重复提交/命中测试/载荷快照）——
  **不携带已裁定结论**，由裁决阶段核 `observed_*` 后定性；
- **盲区披露**：`hooksInstalled=false` 或 `collectError` 时 `blind_spot` 如实写明；
- **三类分流**（`--class`）：
  - `expected-4xx`：预期校验失败（4xx）保留为观察，不生成候选；
  - `background-noise`：轮询/取消等后台噪声保留为观察，不生成候选；
  - `real-failure`：5xx / 未捕获异常 / 业务码失败生成**候选**（`verdict=pending`，
    交 finding-triage 复核），不直接落缺陷。

产物（均过 `phase_gate.py scan-collection`）：
- `--out-obs <obs.jsonl>`：OBS-ACT- 采集记录（可入 `complete/revise --collection`）；
- `--out-candidates <candidates.jsonl>`：候选清单（`obs_id`/`finding_key`/`verdict`/
  `basis`/`evidence`，供 finding-triage 复核）；

用法：
    python scripts/observation_to_lead.py --collect <collect.json> \
        --action-id ACT-004 --tc-ref TC-001 --page-url https://test.example/form \
        --evidence evidence/screens/OBS-ACT-004.png \
        --class real-failure --out-obs obs.jsonl --out-candidates candidates.jsonl
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

OBS_SCHEMA_HINT = "OBS-ACT-"
CLASSES = ("expected-4xx", "background-noise", "real-failure")
LOCAL_FIELD_SCHEMA = "local-field-observations/1"
LEAD_BASIS = {
    "7.35": "独立通道：console 增量 / page error / unhandled rejection 采集",
    "7.36": "独立通道：网络响应采集（非页面回显）",
    "7.37": "独立通道：重复提交计数（请求序列）",
    "7.38": "独立通道：中心点命中测试（遮挡几何）",
    "7.45": "独立通道：请求载荷快照",
}
# finding 上属于「判定」的字段——转换时一律剥离（status/severity/confidence/raw）
STRIPPED_FIELDS = ("status", "severity", "confidence", "raw")

# 非法输入双向规则（借鉴清单 G3 第一批，AMoRE 双向规则）：
#   被契约拒绝（4xx）→ 不计问题（滤噪）；被契约接受（2xx/3xx）→ 必报（高价值信号）。
INVALID_INPUT_ACCEPTED_KEY = "invalid-input-accepted"
# 未捕获异常类事件：与 5xx 同级，不得被"预期 4xx"分类滤噪
UNCAUGHT_KINDS = {"pageerror", "uncaught", "unhandledrejection",
                  "unhandled-rejection", "unhandled_rejection"}


def _uncaught_events(observed):
    """从 observed.console 中挑出未捕获异常/未处理拒绝类事件。"""
    out = []
    for event in observed.get("console") or []:
        kind = str(event.get("kind") or "").strip().lower()
        source = str(event.get("source") or "").strip().lower()
        if kind in UNCAUGHT_KINDS or source in UNCAUGHT_KINDS:
            out.append(event)
    return out


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _network_from(requests):
    rows = []
    for req in requests or []:
        rows.append({
            "method": req.get("method"),
            "path": req.get("url"),
            "status": req.get("status"),
            "ok": req.get("ok"),
            "at": req.get("at"),
        })
    return rows


def _facts_from(collect):
    """collect 的 newEvents（增量明细）→ observed 事实；旧版无 newEvents 时退化为空。"""
    new_events = collect.get("newEvents") or {}
    errors = [{"kind": e.get("kind"), "text": e.get("text"),
               "source": e.get("source"), "at": e.get("at")}
              for e in (new_events.get("errors") or [])]
    return {"console": errors, "network": _network_from(new_events.get("requests"))}


def _context_text(value, name):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name}: 必须为字符串")
    return value.strip()


def _context_object(value, name):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{name}: 必须是合法JSON对象") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{name}: 必须为JSON对象")
    return value


def _json_object_argument(text):
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"必须是合法JSON：{exc.msg}") from exc
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("必须是JSON对象")
    return value


def _field_observation_lead(block):
    """现场字段采集块 → lead 三键（只记可疑与依据，不做判定）。"""
    kind = str(block.get("kind") or "").lower()
    uncertainty = block.get("uncertainty")
    pending_note = "（观察器未能自动判定，保留待核实）" if uncertainty else ""
    if kind in ("universal_claim", "normal_control") or any(
            k in block for k in ("claim_quantifier", "control_observation")):
        return ("现场采集字段：全称判断范围与同范围正常对照事实待核对"
                f"{pending_note}（见 observed.field_observations）")
    if kind in ("rule_hint", "rule_prompt", "rule_readback") or any(
            k in block for k in ("hint_text", "hint", "rule", "readback")):
        hint = block.get("hint_text")
        if not hint and isinstance(block.get("hint"), dict):
            hint = block["hint"].get("text")
        return (f"现场采集字段：规则提示「{str(hint or '')[:60]}」与现场读回是否完整一致待核对"
                f"{pending_note}（见 observed.field_observations）")
    before = block.get("before")
    after = block.get("after")
    return (f"现场采集字段：动作前后同对象选择 {before!r}→{after!r}"
            "（稳定读数 " + str(block.get("settled_after") or block.get("after_settled")) + "）"
            f"是否丢失及复跑开销待核对{pending_note}（见 observed.field_observations）")


def _observer_blocks(observer_result):
    """校验并取出 browser_observer.js 局部观察接口的输出（local-field-observations/1）。"""
    if not isinstance(observer_result, dict) or observer_result.get("schema") != LOCAL_FIELD_SCHEMA:
        raise ValueError("observer_result: 必须为 browser_observer.js 的 local-field-observations/1 结果")
    blocks = observer_result.get("fieldObservations")
    if not isinstance(blocks, list) or any(not isinstance(item, dict) for item in blocks):
        raise ValueError("observer_result.fieldObservations: 必须为JSON对象列表")
    return [dict(item) for item in blocks]


def convert(collect, action_id, tc_ref, page_url, evidence, report_class,
            action_type=None, target_ref=None, before=None, after=None,
            invalid_input=False, expected_statuses=None, whitelist_reason=None,
            field_observations=None, observer_result=None):
    """返回 (obs_record, candidates)。report_class 决定是否生成候选与盲区表述。

    **窗口归属（审核缺陷修复）**：优先使用 `windowFindings`（本窗口新增事件触发的判定，
    由 finding.windowSeq/sourceKind 归属）；旧产物无该字段时回退全量 `findings`——
    回退即表示"窗口归属不可核对"，须在复核时人工核对 cursor 与事件时间（不静默当作
    本窗口）。这防住「累计 findings 每窗口重复转出同一线索」与「动作前事件混入本窗口」。
    """
    if report_class not in CLASSES:
        raise ValueError(f"--class 必须为 {CLASSES} 之一，收到 {report_class!r}")
    findings = collect.get("windowFindings")
    if findings is None:
        findings = collect.get("findings") or []
    obs_id = f"{OBS_SCHEMA_HINT}{action_id}"
    observed = _facts_from(collect)
    if field_observations is None:
        field_observations = collect.get("fieldObservations") or []
        if collect.get("schema") == LOCAL_FIELD_SCHEMA:
            field_observations = _observer_blocks(collect)
    if not isinstance(field_observations, list) or any(
            not isinstance(item, dict) for item in field_observations):
        raise ValueError("field_observations: 必须为JSON对象列表")
    field_observations = [dict(item) for item in field_observations]
    if observer_result is not None:
        field_observations.extend(_observer_blocks(observer_result))
    if field_observations:
        observed["field_observations"] = field_observations
    statuses = [r.get("status") for r in observed["network"]
                if isinstance(r.get("status"), int)]
    server_errors = sorted({s for s in statuses if s >= 500})
    client_errors = sorted({s for s in statuses if 400 <= s < 500})
    uncaught = _uncaught_events(observed)
    original_class = report_class
    override_notes = []
    # 双向规则的前提：只有真正的「契约拒绝（4xx）」才可滤噪。出现 5xx 或
    # 未捕获异常时"预期 4xx"分类不成立——不得拿预期拒绝把服务端错误/崩溃吞掉。
    if report_class == "expected-4xx" and (server_errors or uncaught):
        report_class = "real-failure"
        causes = []
        if server_errors:
            causes.append(f"5xx {server_errors}")
        if uncaught:
            causes.append(f"未捕获异常 {len(uncaught)} 条")
        override_notes.append(
            "预期 4xx 分类不成立（" + "、".join(causes) + "）："
            "5xx 与未捕获异常不得被预期拒绝滤噪，改按 real-failure 记录")
    action_type = _context_text(action_type, "action_type")
    target_ref = _context_text(target_ref, "target_ref")
    before = _context_object(before, "before")
    after = _context_object(after, "after")
    missing_fields = [name for name, value in (
        ("action_type", action_type), ("target_ref", target_ref),
        ("before", before), ("after", after)) if not value]
    blind_spot = []
    if missing_fields:
        blind_spot.append("动作上下文缺失：" + "、".join(missing_fields)
                          + "；本记录只证明已提供的观察事实，不证明完整动作链")
    if not collect.get("hooksInstalled"):
        blind_spot.append("观察钩子未安装：初始加载期异常未采集")
    if collect.get("collectError"):
        blind_spot.append(f"采集异常：{str(collect.get('collectError'))[:160]}")
    # 窗口归属披露（受控试点 2026-11-30 实测缺口）：旧产物只有累计 findings 时，
    # 命中的判定可能是历史窗口/动作前事件——转换仍保留事实与线索，但必须在记录
    # 里披露「窗口归属待核对」，不得静默当作本窗口新增。有 windowFindings 或本就
    # 无 finding 可归属时不需要此披露。
    if collect.get("windowFindings") is None and findings:
        blind_spot.append("旧产物无 windowFindings：窗口归属待核对"
                          "（已回退累计 findings，复核须人工核对 cursor 与事件时间）")
    # 4xx 白名单登记（属性网对齐收紧）：预期拒绝必须有具体状态码与业务理由，
    # 否则"预期"二字就成了滤噪开关；白名单外 4xx 一律披露不静默。
    expected = sorted({int(s) for s in (expected_statuses or [])})
    if original_class == "expected-4xx":
        if not expected or not str(whitelist_reason or "").strip():
            blind_spot.append(
                "预期 4xx 未登记状态码白名单与业务理由"
                "（--expected-statuses/--whitelist-reason）：白名单外状态不得视为预期")
        else:
            off_list = [s for s in client_errors if s not in expected]
            if off_list:
                blind_spot.append(
                    f"白名单外 4xx 响应 {off_list}（已登记白名单 {expected}）："
                    "预期拒绝口径与实际不一致，须核对（不生成候选）")

    leads, candidates = [], []
    real_failure = report_class == "real-failure"
    for index, finding in enumerate(findings):
        dimension = str(finding.get("dimension") or "?")
        symptom = str(finding.get("symptom") or finding.get("text") or "专项观察命中")
        finding_key = str(finding.get("property") or f"D{dimension}-{index}")
        # 判定剥离：lead 只由可观测症状构造，不带 status/severity/confidence/raw
        leads.append({
            "suspicion": symptom,
            "basis": LEAD_BASIS.get(dimension, "独立通道：专项观察采集"),
            "where": page_url,
        })
        if real_failure:
            candidates.append({
                "id": f"CAND-{action_id}-{index + 1}",
                "obs_id": obs_id,
                "finding_key": finding_key,
                "verdict": "pending",
                "basis": LEAD_BASIS.get(dimension, "独立通道：专项观察采集"),
                "evidence": evidence,
            })

    # 未命中任何 finding 但出现 5xx/网络错误时（real-failure），补一条候选由裁决核
    for field_block in field_observations:
        leads.append({
            "suspicion": _field_observation_lead(field_block),
            "basis": "独立通道：现场采集字段（DOM/只读读回）",
            "where": page_url,
        })
    if real_failure and not findings:
        failures = [r for r in observed["network"] if isinstance(r.get("status"), int) and r["status"] >= 500]
        if failures:
            leads.append({
                "suspicion": f"交互期间出现 {len(failures)} 条 5xx 响应，疑业务失败",
                "basis": LEAD_BASIS["7.36"],
                "where": page_url,
            })
            candidates.append({
                "id": f"CAND-{action_id}-1", "obs_id": obs_id,
                "finding_key": "network-5xx", "verdict": "pending",
                "basis": LEAD_BASIS["7.36"], "evidence": evidence,
            })

    # 未捕获异常/未处理拒绝：与 5xx 同级，属 real-failure 必出候选（不得只留在 observed）
    if real_failure and uncaught and not any(
            c["finding_key"] == "uncaught-error" for c in candidates):
        leads.append({
            "suspicion": f"交互期间出现 {len(uncaught)} 条未捕获异常/未处理拒绝",
            "basis": LEAD_BASIS["7.35"],
            "where": page_url,
        })
        candidates.append({
            "id": f"CAND-{action_id}-uncaught", "obs_id": obs_id,
            "finding_key": "uncaught-error", "verdict": "pending",
            "basis": LEAD_BASIS["7.35"], "evidence": evidence,
        })

    # 非法输入双向规则：被契约接受 → 必报（高价值信号）；被契约拒绝 → 不计问题
    invalid_input_note = ""
    if invalid_input:
        accepted = sorted({s for s in statuses if 200 <= s < 400})
        if accepted:
            leads.append({
                "suspicion": f"非法输入被接受（HTTP {accepted}），疑契约违反",
                "basis": "双向规则：被契约接受的非法输入必报",
                "where": page_url,
            })
            candidates.append({
                "id": f"CAND-{action_id}-invalid",
                "obs_id": obs_id,
                "finding_key": INVALID_INPUT_ACCEPTED_KEY,
                "verdict": "pending",
                "basis": "双向规则：被契约接受的非法输入必报（契约违反是高价值信号）",
                "evidence": evidence,
            })
            invalid_input_note = f"非法输入被接受：{accepted}（必报，已生成候选）"
        elif client_errors:
            invalid_input_note = (f"非法输入被拒绝：4xx {client_errors}"
                                  "（按契约拒绝不计问题，只留观察）")
        elif server_errors or uncaught:
            invalid_input_note = "非法输入触发 5xx/未捕获异常（已按 real-failure 处理）"
        else:
            invalid_input_note = "未取得 2xx/4xx/5xx 明确响应，双向规则无法裁定"
            blind_spot.append("非法输入未取得明确响应：被接受/被拒绝无法裁定，"
                              "不得据此判为非问题")

    record = {
        "id": obs_id,
        "collection_state": "partial" if missing_fields else "collected",
        "tc_ref": tc_ref,
        "action_id": action_id,
        "page_url": page_url,
        "report_class": report_class,
        "observed": observed,
        "evidence_paths": [evidence],
        "collection_notice": ["仅本动作窗口内已返回的 console/网络事实；空结果不等于无异常或全页面覆盖"],
        "collected_at": _now(),
    }
    if action_type:
        record["action_type"] = action_type
    if target_ref:
        record["target_ref"] = target_ref
    if before is not None:
        record["before"] = before
    if after is not None:
        record["after"] = after
    if missing_fields:
        record["missing_fields"] = missing_fields
    if leads:
        # lead 为三键对象；多条线索按首个入 lead，其余进 acknowledged_unexplored? ——
        # 契约只有 lead 一个字段，多条线索合并 suspicion（保留完整症状清单）。
        record["lead"] = {
            "suspicion": "；".join(l["suspicion"] for l in leads),
            "basis": "；".join(sorted({l["basis"] for l in leads})),
            "where": page_url,
        }
    if blind_spot:
        record["blind_spot"] = blind_spot
    if override_notes:
        record["class_override"] = override_notes
    if invalid_input:
        record["invalid_input"] = True
        record["invalid_input_note"] = invalid_input_note
    if expected:
        record["expected_statuses"] = expected
    return record, candidates


def _status_list(text):
    """解析预期拒绝白名单：只接受 4xx——5xx/2xx 登记为"预期拒绝"等于提前滤掉真问题。"""
    values = []
    for part in str(text).replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise argparse.ArgumentTypeError(f"状态码必须为整数：{part}")
        code = int(part)
        if not 400 <= code < 500:
            raise argparse.ArgumentTypeError(
                f"预期拒绝白名单只接受 4xx（收到 {code}）：5xx/2xx 不得登记为预期拒绝")
        values.append(code)
    if not values:
        raise argparse.ArgumentTypeError("至少登记一个 4xx 状态码")
    return values


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="专项 findings → OBS-ACT- 线索（剥离判定 + 三类分流，路径 B 入口转换）")
    parser.add_argument("--collect", required=True, help="runtime_observability collect 输出 JSON")
    parser.add_argument("--action-id", required=True)
    parser.add_argument("--tc-ref", required=True)
    parser.add_argument("--page-url", required=True)
    parser.add_argument("--evidence", required=True, help="截图/DOM 证据路径（OBS 必附）")
    parser.add_argument("--class", dest="report_class", required=True, choices=CLASSES)
    parser.add_argument("--action-type", help="动作类型，如 click/submit；缺失则记录 partial")
    parser.add_argument("--target-ref", help="动作目标的稳定引用；缺失则记录 partial")
    parser.add_argument("--before", type=_json_object_argument,
                        help="动作前状态JSON对象，可含page_url/role/client_state；缺失则partial")
    parser.add_argument("--after", type=_json_object_argument,
                        help="动作后状态JSON对象，可含page_url/role/client_state；缺失则partial")
    parser.add_argument("--out-obs", required=True, help="OBS-ACT- JSONL 输出")
    parser.add_argument("--out-candidates", help="候选 JSONL 输出（real-failure 时有内容）")
    parser.add_argument("--invalid-input", action="store_true",
                        help="本次动作提交的是非法/越界输入：被契约接受(2xx/3xx)→必报候选；"
                             "被契约拒绝(4xx)→不计问题（双向规则）")
    parser.add_argument("--expected-statuses", type=_status_list,
                        help="预期拒绝的状态码白名单（仅 4xx，逗号分隔）；未登记则披露"
                             "「预期 4xx 未登记白名单」")
    parser.add_argument("--whitelist-reason",
                        help="白名单业务理由（非空才认，避免「预期」二字成为滤噪开关）")
    parser.add_argument("--field-observation", action="append", type=_json_object_argument,
                        default=[],
                        metavar="JSON",
                        help="现场采集字段块（可重复；selection/rule_hint），只落 observed 与 lead")
    parser.add_argument("--observer",
                        help="browser_observer.js 局部观察接口输出 JSON 文件"
                             "（local-field-observations/1），自动消费其 fieldObservations")
    args = parser.parse_args(argv)

    collect = json.loads(Path(args.collect).read_text(encoding="utf-8-sig"))
    observer_result = None
    if args.observer:
        observer_result = json.loads(Path(args.observer).read_text(encoding="utf-8-sig"))
    record, candidates = convert(collect, args.action_id, args.tc_ref,
                                 args.page_url, args.evidence, args.report_class,
                                 action_type=args.action_type, target_ref=args.target_ref,
                                 before=args.before, after=args.after,
                                 invalid_input=args.invalid_input,
                                 expected_statuses=args.expected_statuses,
                                 whitelist_reason=args.whitelist_reason,
                                 field_observations=args.field_observation,
                                 observer_result=observer_result)
    Path(args.out_obs).write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.out_candidates:
        text = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in candidates)
        Path(args.out_candidates).write_text(text, encoding="utf-8")
    print(json.dumps({"obs": args.out_obs, "candidates": len(candidates),
                      "class": args.report_class}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())