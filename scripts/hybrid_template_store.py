#!/usr/bin/env python3
"""项目内只读 UI 模板的自动积累与复用（LH-HYBRID-01 S4）。

边界：
- 仅托管 S3 `questionnaire_target_lookup` 只读模板：固定步骤与动作白名单来自
  scripts/readonly_ui_workflow.py，模板只是白名单 JSON 数据，不生成可执行源码；
- 参数槽（questionnaire_id/target_label）与固定步骤分离；资产库绑定
  project/environment/version/workflow/template_version 并按模板 ID 去重；
- 只保存白名单字段与相对证据引用，不保存主机/端口/URL/HTML/Cookie/截图/观测结果；
- 成功采集自动提取 candidate；只有独立轮次（新 run/round + 新证据实例）、
  实际运行 S3、证据可核对且命中独立需求来源给出的预期值才可晋级 verified；
- 已验证资产命中时实际调用 S3；无命中（含仅 candidate/disabled）走探索并自动
  提取候选；已验证资产命中后运行 handoff/证据不可核/模板不一致即停用并永久保留首败；
- 验证判据只引用调用方显式提供的需求来源标识与预期值，绝不把观测值当预期；
  业务知识沿用 scripts/environment_facts.py（--facts-store 仅只读查询，不写入/不改写）。

用法：
    python scripts/hybrid_template_store.py run --store store.json \
        --project proj-a --environment test --version v1 \
        --base-url http://127.0.0.1:<port> --questionnaire-id Q-1002 \
        --run-id RUN-1 --round-id R-1 --out-dir <新目录>
    python scripts/hybrid_template_store.py verify --store store.json \
        ... --requirement-source docs/requirements/REQ-1002.md#linked-target \
        --expected-target 项目乙
    python scripts/hybrid_template_store.py discover --store store.json \
        ... --trace-dir <S3 输出目录>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import environment_facts as ef  # noqa: E402
import readonly_ui_workflow as rw  # noqa: E402

SCHEMA = "hybrid-template-store/1"
TOOL_VERSION = "1.0"
SCOPE = "project_readonly"
STATUSES = ("candidate", "verified", "disabled")
STEP_FIELDS = ("step_id", "action_kind", "action", "resource", "page_state", "needs_object")
PARAMETERS = (
    {"name": "questionnaire_id", "required": True, "type": "id", "default": None,
     "binding": "runtime"},
    {"name": "target_label", "required": False, "type": "label",
     "default": rw.DEFAULT_TARGET_LABEL, "binding": "runtime"},
)
PARAMETER_NAMES = tuple(item["name"] for item in PARAMETERS)
# 第二项可复用标准操作（LH-GOAL-REVIEW S7）：状态只读核对仅按问卷 ID 参数化，
# 不接受旧操作的 target_label；项目/环境/版本/操作通过 template_id 一起绑定。
STATUS_PARAMETERS = (
    {"name": "questionnaire_id", "required": True, "type": "id", "default": None,
     "binding": "runtime"},
)
_STATUS_EXPECTATION_KEYS = ("outcome", "list_status", "detail_status")

_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
_REQ_SOURCE_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9_./:#\-\u4e00-\u9fff]{1,199}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_TEMPLATE_KEYS = {
    "template_id", "project", "environment", "version", "workflow_id", "workflow_version",
    "template_version", "mode", "status", "fixed_steps", "allowed_actions", "parameters",
    "discovery", "verification", "verification_attempts", "hits", "first_failure", "revision",
}
_DISCOVERY_KEYS = {
    "run_id", "round_id", "trace_ref", "trace_sha256", "evidence_digest", "content_digest",
    "step_snapshot_sha256", "requirement_ref",
}
_ROUND_ALLOWED_KEYS = {
    "run_id", "round_id", "trace_ref", "trace_sha256", "evidence_digest", "content_digest",
    "outcome", "reason", "handoff_reason_codes", "requirement_ref", "criterion", "verdict",
    "promoted", "trace_status", "stopped_at", "source_origin_sha256",
}
_ROUND_REQUIRED_KEYS = {
    "run_id", "round_id", "trace_ref", "trace_sha256", "evidence_digest", "content_digest",
    "outcome", "reason",
}
_FAILURE_ALLOWED_KEYS = {
    "reason", "trace_status", "stopped_at", "handoff_reason_codes", "run_id", "round_id",
    "trace_ref", "trace_sha256", "evidence_digest", "template_version",
}
_VERDICTS = ("passed", "failed", "unknown", "conflict", "duplicate_evidence")
_UNKNOWN_REASON_CODES = {
    "action_timeout", "action_unknown", "guard_blocked", "guard_before_rejected",
    "guard_record_failed",
}


class TemplateInputError(ValueError):
    """输入/模板库/证据校验错误；CLI 统一返回退出码 2。"""

    def __init__(self, message, code="invalid_input"):
        super().__init__(message)
        self.code = code
        self.message = message


def _canonical_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _binding(value, field, code="invalid_input"):
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value.strip()):
        raise TemplateInputError(f"{field} 必须是 1~40 位字母数字/点/下划线/连字符", code=code)
    return value.strip()


def _validate_trace_ref(ref, field="trace_ref"):
    if (not isinstance(ref, str) or not ref.strip() or len(ref) > 240
            or "\0" in ref or "\\" in ref or ref.startswith("/")
            or re.match(r"^[A-Za-z]:", ref)):
        raise TemplateInputError(f"{field} 必须是相对证据引用", code="invalid_store")
    return ref.strip()


def _validate_requirement_source(value):
    if (not isinstance(value, str) or "://" in value or ".." in value
            or not _REQ_SOURCE_RE.fullmatch(value.strip())):
        raise TemplateInputError(
            "requirement_source 必须独立引用需求来源标识/路径（不接受 URL 或空值）",
            code="invalid_requirement",
        )
    return value.strip()


def _validate_expected_target(value):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > 200
            or any(ch in value for ch in "\r\n\0")):
        raise TemplateInputError(
            "expected_target 必须是调用方从独立需求来源取得的非空预期值",
            code="invalid_requirement",
        )
    return value.strip()


def _validate_expected_status(value):
    """状态核对的独立预期：dict，键为 outcome/list_status/detail_status，至少一项非空。"""
    if not isinstance(value, dict) or not value:
        raise TemplateInputError(
            "expected_status 必须是非空对象（outcome/list_status/detail_status）",
            code="invalid_requirement",
        )
    extra = sorted(set(value) - set(_STATUS_EXPECTATION_KEYS))
    if extra:
        raise TemplateInputError(f"expected_status 含未授权字段：{extra}",
                                 code="invalid_requirement")
    out = {}
    for key in _STATUS_EXPECTATION_KEYS:
        if key not in value:
            continue
        item = value[key]
        if (not isinstance(item, str) or not item.strip() or len(item.strip()) > 200
                or any(ch in item for ch in "\r\n\0")):
            raise TemplateInputError(f"expected_status.{key} 必须是非空单行文本",
                                     code="invalid_requirement")
        out[key] = item.strip()
    if not out:
        raise TemplateInputError("expected_status 至少包含一个预期字段",
                                 code="invalid_requirement")
    return out


def _rel_ref(path, store_path):
    target = Path(path).resolve()
    base = Path(store_path).resolve().parent
    try:
        rel = os.path.relpath(target, base)
    except ValueError:
        raise TemplateInputError("证据与模板库不在同一盘符，无法保存相对证据引用",
                                 code="invalid_store_path") from None
    return rel.replace(os.sep, "/")


def _resolve_store_ref(store_path, ref):
    return (Path(store_path).resolve().parent / Path(ref)).resolve()


def _definition(workflow_id):
    """从只读工作流固定白名单派生模板定义（不生成源码、不接受外部步骤）。

    支持 operation 区分：旧 questionnaire_target_lookup 与第二项
    questionnaire_status_check 各自有固定步骤、动作白名单与参数槽。
    """
    if workflow_id not in rw.SUPPORTED_WORKFLOWS:
        raise TemplateInputError(f"未知工作流：{workflow_id!r}", code="unknown_workflow")
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        step_defs = rw._STEPS_BY_WORKFLOW[workflow_id]
        allowed = rw.STATUS_ALLOWED_ACTIONS
        parameters = [dict(item) for item in STATUS_PARAMETERS]
    else:
        step_defs = rw._STEP_DEFS
        allowed = rw.ALLOWED_ACTIONS
        parameters = [dict(item) for item in PARAMETERS]
    fixed_steps = []
    for item in step_defs:
        step = {key: item.get(key) for key in STEP_FIELDS}
        if step["action_kind"] not in ("readonly", "navigation"):
            raise TemplateInputError("S3 固定步骤含非只读动作，拒绝建立模板", code="invalid_template")
        if step["action"] not in allowed:
            raise TemplateInputError("S3 固定步骤动作不在白名单内", code="invalid_template")
        fixed_steps.append(step)
    allowed_actions = list(allowed)
    if [step["action"] for step in fixed_steps] != allowed_actions:
        raise TemplateInputError("S3 固定步骤与动作白名单不一致", code="invalid_template")
    base = {
        "workflow_id": workflow_id,
        "workflow_version": rw.WORKFLOW_VERSION,
        "fixed_steps": fixed_steps,
        "allowed_actions": allowed_actions,
        "parameters": parameters,
    }
    template_version = "t1-" + _sha256_text(_canonical_json(base))[:10]
    return {
        "workflow_id": workflow_id,
        "workflow_version": rw.WORKFLOW_VERSION,
        "template_version": template_version,
        "fixed_steps": fixed_steps,
        "allowed_actions": allowed_actions,
        "parameters": parameters,
        "parameter_names": tuple(item["name"] for item in parameters),
        "criterion_field": ("status_observations"
                            if workflow_id == rw.STATUS_WORKFLOW_ID else "linked_target"),
    }


def _template_id(project, environment, version, defn):
    key = {
        "project": project,
        "environment": environment,
        "version": version,
        "workflow_id": defn["workflow_id"],
        "workflow_version": defn["workflow_version"],
        "template_version": defn["template_version"],
    }
    return "tpl-" + _sha256_text(_canonical_json(key))[:12]


def _empty_store():
    return {"schema": SCHEMA, "tool_version": TOOL_VERSION, "scope": SCOPE, "templates": []}


def _require_keys(obj, allowed, required, field, code="invalid_store"):
    if not isinstance(obj, dict):
        raise TemplateInputError(f"{field} 必须是对象", code=code)
    extra = sorted(set(obj) - set(allowed))
    missing = sorted(set(required) - set(obj))
    if extra:
        raise TemplateInputError(f"{field} 包含未授权字段：{extra}", code=code)
    if missing:
        raise TemplateInputError(f"{field} 缺少必要字段：{missing}", code=code)


def _hex(value, field, allow_none=False, code="invalid_store"):
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise TemplateInputError(f"{field} 必须是 64 位十六进制摘要", code=code)
    return value


def _validate_criterion(criterion, *, workflow_id=None):
    _require_keys(criterion, {"field", "equals"}, {"field", "equals"}, "criterion")
    field = criterion["field"]
    if field == "linked_target":
        if not isinstance(criterion["equals"], str):
            raise TemplateInputError("criterion 只允许独立需求来源给出的 linked_target 预期",
                                     code="invalid_store")
        if criterion["equals"] != _validate_expected_target(criterion["equals"]):
            raise TemplateInputError("criterion.equals 非法", code="invalid_store")
        if workflow_id == rw.STATUS_WORKFLOW_ID:
            raise TemplateInputError("状态核对模板不得使用旧 linked_target 判据",
                                     code="invalid_store")
        return
    if field == "status_observations":
        if workflow_id == rw.WORKFLOW_ID:
            raise TemplateInputError("旧关联目标模板不得使用状态判据", code="invalid_store")
        normalized = _validate_expected_status(criterion["equals"])
        if normalized != criterion["equals"]:
            raise TemplateInputError("criterion.equals 非法", code="invalid_store")
        return
    raise TemplateInputError("criterion 只允许 linked_target 或 status_observations",
                             code="invalid_store")


def _validate_round_entry(entry, field, *, workflow_id=None):
    _require_keys(entry, _ROUND_ALLOWED_KEYS, _ROUND_REQUIRED_KEYS, field)
    _binding(entry["run_id"], f"{field}.run_id", code="invalid_store")
    _binding(entry["round_id"], f"{field}.round_id", code="invalid_store")
    _validate_trace_ref(entry["trace_ref"], f"{field}.trace_ref")
    _hex(entry["trace_sha256"], f"{field}.trace_sha256")
    _hex(entry["evidence_digest"], f"{field}.evidence_digest")
    if "content_digest" in entry:
        _hex(entry["content_digest"], f"{field}.content_digest", allow_none=True)
    if "source_origin_sha256" in entry:
        _hex(entry["source_origin_sha256"], f"{field}.source_origin_sha256")
    if not isinstance(entry["outcome"], str) or not entry["outcome"]:
        raise TemplateInputError(f"{field}.outcome 非法", code="invalid_store")
    if entry["reason"] is not None and not isinstance(entry["reason"], str):
        raise TemplateInputError(f"{field}.reason 非法", code="invalid_store")
    codes = entry.get("handoff_reason_codes", [])
    if not isinstance(codes, list) or any(not isinstance(c, str) for c in codes):
        raise TemplateInputError(f"{field}.handoff_reason_codes 非法", code="invalid_store")
    if "requirement_ref" in entry and entry["requirement_ref"] is not None:
        if _validate_requirement_source(entry["requirement_ref"]) != entry["requirement_ref"]:
            raise TemplateInputError(f"{field}.requirement_ref 非法", code="invalid_store")
    if "criterion" in entry and entry["criterion"] is not None:
        _validate_criterion(entry["criterion"], workflow_id=workflow_id)
    if "verdict" in entry and entry["verdict"] not in _VERDICTS:
        raise TemplateInputError(f"{field}.verdict 非法", code="invalid_store")
    if "promoted" in entry and not isinstance(entry["promoted"], bool):
        raise TemplateInputError(f"{field}.promoted 必须是布尔值", code="invalid_store")
    if "trace_status" in entry and entry["trace_status"] is not None and not isinstance(entry["trace_status"], str):
        raise TemplateInputError(f"{field}.trace_status 非法", code="invalid_store")
    if "stopped_at" in entry and entry["stopped_at"] is not None and not isinstance(entry["stopped_at"], str):
        raise TemplateInputError(f"{field}.stopped_at 非法", code="invalid_store")


def _validate_failure(failure):
    _require_keys(failure, _FAILURE_ALLOWED_KEYS, {"reason"}, "first_failure")
    if not isinstance(failure["reason"], str) or not failure["reason"]:
        raise TemplateInputError("first_failure.reason 非法", code="invalid_store")
    for key in ("run_id", "round_id"):
        if key in failure:
            _binding(failure[key], f"first_failure.{key}", code="invalid_store")
    if "trace_ref" in failure:
        _validate_trace_ref(failure["trace_ref"], "first_failure.trace_ref")
    if "trace_sha256" in failure:
        _hex(failure["trace_sha256"], "first_failure.trace_sha256")
    if "evidence_digest" in failure:
        _hex(failure["evidence_digest"], "first_failure.evidence_digest")
    codes = failure.get("handoff_reason_codes", [])
    if not isinstance(codes, list) or any(not isinstance(c, str) for c in codes):
        raise TemplateInputError("first_failure.handoff_reason_codes 非法", code="invalid_store")
    if "template_version" in failure and not isinstance(failure["template_version"], str):
        raise TemplateInputError("first_failure.template_version 非法", code="invalid_store")


def _validate_template(template):
    _require_keys(template, _TEMPLATE_KEYS, _TEMPLATE_KEYS, "template")
    project = _binding(template["project"], "template.project", code="invalid_store")
    environment = _binding(template["environment"], "template.environment", code="invalid_store")
    version = _binding(template["version"], "template.version", code="invalid_store")
    defn = _definition(template["workflow_id"])
    if template["workflow_version"] != defn["workflow_version"]:
        raise TemplateInputError("template.workflow_version 与 S3 不一致", code="invalid_store")
    if template["template_version"] != defn["template_version"]:
        raise TemplateInputError("template.template_version 与模板定义不一致", code="invalid_store")
    if template["fixed_steps"] != defn["fixed_steps"]:
        raise TemplateInputError("template.fixed_steps 不是 S3 只读白名单的固定步骤", code="invalid_store")
    if template["allowed_actions"] != defn["allowed_actions"]:
        raise TemplateInputError("template.allowed_actions 与 S3 白名单不一致", code="invalid_store")
    if template["parameters"] != defn["parameters"]:
        raise TemplateInputError("template.parameters 与白名单参数槽不一致", code="invalid_store")
    if template["mode"] != "readonly":
        raise TemplateInputError("模板只允许 readonly 模式", code="invalid_store")
    if template["status"] not in STATUSES:
        raise TemplateInputError("template.status 非法", code="invalid_store")
    if template["template_id"] != _template_id(project, environment, version, defn):
        raise TemplateInputError("template_id 与绑定信息不一致", code="invalid_store")
    if isinstance(template["revision"], bool) or not isinstance(template["revision"], int) or template["revision"] < 1:
        raise TemplateInputError("template.revision 非法", code="invalid_store")

    discovery = template["discovery"]
    _require_keys(discovery, _DISCOVERY_KEYS, _DISCOVERY_KEYS, "discovery")
    _binding(discovery["run_id"], "discovery.run_id", code="invalid_store")
    _binding(discovery["round_id"], "discovery.round_id", code="invalid_store")
    _validate_trace_ref(discovery["trace_ref"], "discovery.trace_ref")
    _hex(discovery["trace_sha256"], "discovery.trace_sha256")
    _hex(discovery["evidence_digest"], "discovery.evidence_digest")
    _hex(discovery["content_digest"], "discovery.content_digest")
    if discovery["requirement_ref"] is not None:
        raise TemplateInputError("发现阶段不得写入需求判据", code="invalid_store")
    step_hashes = discovery["step_snapshot_sha256"]
    expected_steps = {step["step_id"] for step in defn["fixed_steps"]}
    if not isinstance(step_hashes, dict) or set(step_hashes) != expected_steps:
        raise TemplateInputError("discovery.step_snapshot_sha256 步骤集合非法", code="invalid_store")
    for key, value in step_hashes.items():
        _hex(value, f"discovery.step_snapshot_sha256.{key}")

    if template["verification"] is not None:
        _validate_round_entry(template["verification"], "verification",
                              workflow_id=defn["workflow_id"])
        criterion = template["verification"].get("criterion")
        if isinstance(criterion, dict) and criterion.get("field") != defn["criterion_field"]:
            raise TemplateInputError("verification.criterion 与操作判据类型不一致",
                                     code="invalid_store")
    attempts = template["verification_attempts"]
    if not isinstance(attempts, list):
        raise TemplateInputError("verification_attempts 必须是数组", code="invalid_store")
    for index, item in enumerate(attempts):
        _validate_round_entry(item, f"verification_attempts[{index}]",
                              workflow_id=defn["workflow_id"])
    hits = template["hits"]
    if not isinstance(hits, list):
        raise TemplateInputError("hits 必须是数组", code="invalid_store")
    for index, item in enumerate(hits):
        _validate_round_entry(item, f"hits[{index}]", workflow_id=defn["workflow_id"])
    if template["first_failure"] is not None:
        _validate_failure(template["first_failure"])
    if template["status"] == "verified" and template["verification"] is None:
        raise TemplateInputError("verified 模板缺少独立复验记录", code="invalid_store")


def _validate_store(store):
    _require_keys(store, {"schema", "tool_version", "scope", "templates"},
                  {"schema", "tool_version", "scope", "templates"}, "store")
    if store["schema"] != SCHEMA or store["tool_version"] != TOOL_VERSION or store["scope"] != SCOPE:
        raise TemplateInputError("模板库 schema/版本/范围不匹配", code="invalid_store")
    if not isinstance(store["templates"], list):
        raise TemplateInputError("模板库 templates 必须是数组", code="invalid_store")
    seen = set()
    for template in store["templates"]:
        _validate_template(template)
        template_id = template["template_id"]
        if template_id in seen:
            raise TemplateInputError("模板库存在重复 template_id", code="invalid_store")
        seen.add(template_id)


def _assert_sanitized_store_text(text):
    lower = text.lower()
    for marker in ("http://", "https://", "<script", "javascript:", "file://",
                   "document.cookie", "password=", "passwd=", "authorization:"):
        if marker in lower:
            raise TemplateInputError("模板库包含非白名单内容，拒绝写入", code="invalid_store")


def load_store(store_path):
    path = Path(store_path)
    if not path.parent.exists() or not path.parent.is_dir():
        raise TemplateInputError("模板库所在目录不存在", code="invalid_store_path")
    if path.exists():
        if not path.is_file():
            raise TemplateInputError("模板库路径不是普通文件", code="invalid_store_path")
        try:
            store = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise TemplateInputError(f"模板库损坏或无法读取：{type(exc).__name__}", code="invalid_store") from None
        _validate_store(store)
        return store
    return _empty_store()


def save_store(store_path, store):
    path = Path(store_path)
    if not path.parent.exists() or not path.parent.is_dir():
        raise TemplateInputError("模板库所在目录不存在", code="invalid_store_path")
    _validate_store(store)
    text = json.dumps(store, ensure_ascii=False, indent=2) + "\n"
    _assert_sanitized_store_text(text)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _resolve_inside(root, ref, field):
    if (not isinstance(ref, str) or not ref.strip() or "\0" in ref or "\\" in ref
            or ref.startswith("/") or re.match(r"^[A-Za-z]:", ref)):
        raise TemplateInputError(f"{field} 非法证据路径", code="evidence_invalid")
    target = (Path(root).resolve() / Path(ref)).resolve()
    if not rw._is_within(target, Path(root).resolve()) or not target.is_file():
        raise TemplateInputError(f"{field} 证据文件不存在或越出运行目录", code="evidence_invalid")
    return target


def validate_trace_evidence(trace, trace_dir):
    """核对 S3 trace 中每一步脱敏快照与证据窗口；返回指纹、UTF-8 字节级摘要。"""
    root = Path(trace_dir).resolve()
    trace_file = root / "trace.json"
    if not trace_file.is_file():
        raise TemplateInputError("运行目录缺少 trace.json", code="evidence_invalid")
    trace_sha = _sha256_file(trace_file)
    if (not isinstance(trace, dict) or trace.get("schema") != rw.SCHEMA
            or not isinstance(trace.get("steps"), list) or not trace["steps"]):
        raise TemplateInputError("trace 结构或 schema 非法", code="evidence_invalid")
    step_hashes = {}
    window_hashes = {}
    records = []
    for step in trace["steps"]:
        if not isinstance(step, dict) or not isinstance(step.get("step_id"), str):
            raise TemplateInputError("trace 步骤结构非法", code="evidence_invalid")
        step_id = step["step_id"]
        if step_id in step_hashes:
            raise TemplateInputError("trace 步骤重复", code="evidence_invalid")
        evidence = step.get("evidence")
        if not isinstance(evidence, dict):
            raise TemplateInputError(f"步骤 {step_id} 缺少证据引用", code="evidence_invalid")
        snap_path = _resolve_inside(root, evidence.get("snapshot_ref"), f"{step_id}.snapshot_ref")
        raw = snap_path.read_bytes()
        snap_sha = hashlib.sha256(raw).hexdigest()
        output_bytes = evidence.get("output_bytes")
        if (snap_sha != evidence.get("snapshot_sha256") or len(raw) != evidence.get("input_bytes")
                or isinstance(output_bytes, bool) or not isinstance(output_bytes, int)):
            raise TemplateInputError(f"步骤 {step_id} 快照指纹/字节不一致", code="evidence_invalid")
        win_path = _resolve_inside(root, evidence.get("window_ref"), f"{step_id}.window_ref")
        try:
            window = json.loads(win_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise TemplateInputError(f"步骤 {step_id} 证据窗口不可读", code="evidence_invalid") from None
        if (not isinstance(window, dict) or window.get("schema") != "evidence-window/1"
                or not isinstance(window.get("snapshot"), dict)
                or window["snapshot"].get("sha256") != snap_sha
                or window.get("snapshot", {}).get("input_bytes") != len(raw)
                or window.get("output_bytes") != output_bytes):
            raise TemplateInputError(f"步骤 {step_id} 证据窗口与快照不一致", code="evidence_invalid")
        win_sha = _sha256_file(win_path)
        step_hashes[step_id] = snap_sha
        window_hashes[step_id] = win_sha
        records.append({
            "step_id": step_id, "snapshot_sha256": snap_sha, "window_sha256": win_sha,
            "input_bytes": len(raw), "output_bytes": output_bytes,
        })
    return {
        "trace_sha256": trace_sha,
        "step_snapshot_sha256": step_hashes,
        "window_sha256": window_hashes,
        "content_digest": _sha256_text(_canonical_json(records)),
    }


CONSISTENCY_SCHEMA = "hybrid-result-consistency/1"
_RESULT_SUMMARY_KEYS = ("questionnaire_id", "target_label", "linked_target")
_LEGACY_LOSS_MARKERS = (
    "…", "[redacted", "[redacted-url-with-query]", "[url]",
    "[redacted-email]", "[redacted-phone]", "https://[redacted]@",
)


def _dedupe_codes(codes):
    out = []
    for code in codes:
        if code and code not in out:
            out.append(code)
    return out


def _has_legacy_loss_marker(text):
    return isinstance(text, str) and any(marker in text for marker in _LEGACY_LOSS_MARKERS)


def _parse_last_target_snapshot(raw_bytes):
    """无损解析末步 04 脱敏快照；字段值按请求字段前缀切分，值内允许含等号。"""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None, "insufficient", "evidence_unreadable"
    if "\r" in text or not text.endswith("\n"):
        return None, "insufficient", "evidence_format_invalid"
    lines = text[:-1].split("\n")
    prefixes = ("page=", "route=", "object_id=", "requested_label=", "matched_field_count=")
    if len(lines) < 5 or any(not lines[index].startswith(prefixes[index]) for index in range(5)):
        return None, "insufficient", "evidence_format_invalid"
    object_id = lines[2][len(prefixes[2]):]
    requested_label = lines[3][len(prefixes[3]):]
    count_raw = lines[4][len(prefixes[4]):]
    if object_id in ("", "-") or requested_label == "":
        return None, "insufficient", "evidence_missing_object_or_field"
    if not re.fullmatch(r"0|[1-9][0-9]*", count_raw):
        return None, "insufficient", "evidence_format_invalid"
    declared_count = int(count_raw)
    fields = []
    for line in lines[5:]:
        if not line.startswith("field="):
            return None, "insufficient", "evidence_format_invalid"
        rest = line[len("field="):]
        if rest.startswith(requested_label + "="):
            field_label = requested_label
            value = rest[len(requested_label) + 1:]
        elif "=" in rest:
            field_label, value = rest.split("=", 1)
        else:
            return None, "insufficient", "evidence_format_invalid"
        fields.append({"label": field_label, "value": value})
    raw = {
        "object_id": object_id,
        "requested_label": requested_label,
        "declared_match_count": declared_count,
        "field_line_count": len(fields),
        "field_label": fields[0]["label"] if len(fields) == 1 else None,
        "value": fields[0]["value"] if len(fields) == 1 else None,
        "lines": lines,
    }
    if declared_count != len(fields):
        return raw, "insufficient", "evidence_ambiguous_count"
    if len(fields) == 0:
        return raw, "insufficient", "evidence_empty_value"
    if len(fields) > 1:
        return raw, "insufficient", "evidence_duplicate_field"
    if fields[0]["value"] == "":
        return raw, "insufficient", "evidence_empty_value"
    return raw, "parsed", None


def assess_result_consistency(trace, trace_dir, *, questionnaire_id, target_label):
    """共享一致性判据：原始末步证据、请求、摘要、步骤成功状态逐项核对。

    返回 status: consistent / contradiction / insufficient；
    contradiction 表示可读证据之间互相矛盾（交 AI 复核）；
    insufficient 表示证据缺失、被清洗截断、重名、空值或歧义（不得放行/晋级）。
    """
    root = Path(trace_dir).resolve()
    insufficient = []
    contradiction = []
    raw = None
    raw_status = None
    raw_reason = None
    trace_ok = isinstance(trace, dict)
    workflow = trace.get("workflow") if trace_ok and isinstance(trace.get("workflow"), dict) else {}
    params = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    result = trace.get("result") if trace_ok and isinstance(trace.get("result"), dict) else None
    steps = trace.get("steps") if trace_ok and isinstance(trace.get("steps"), list) else []
    expected_ids = [item["step_id"] for item in rw._STEP_DEFS]
    actual_ids = [step.get("step_id") if isinstance(step, dict) else None for step in steps]
    last_step = steps[-1] if steps and isinstance(steps[-1], dict) else None

    if not trace_ok or trace.get("status") != "ok":
        contradiction.append("step_status_inconsistent")
    if actual_ids != expected_ids:
        contradiction.append("step_status_inconsistent")
    elif any(step.get("status") != "ok" for step in steps):
        contradiction.append("step_status_inconsistent")

    if params.get("questionnaire_id") != questionnaire_id or params.get("target_label") != target_label:
        contradiction.append("request_parameter_mismatch")

    if last_step is None:
        insufficient.append("evidence_missing")
    else:
        evidence = last_step.get("evidence") if isinstance(last_step.get("evidence"), dict) else {}
        try:
            snap_path = _resolve_inside(root, evidence.get("snapshot_ref"), "last_step.snapshot_ref")
            raw_bytes = snap_path.read_bytes()
        except (TemplateInputError, OSError):
            raw_bytes = None
            insufficient.append("evidence_missing")
        if raw_bytes is not None:
            raw, raw_status, raw_reason = _parse_last_target_snapshot(raw_bytes)
            if raw_status == "insufficient":
                insufficient.append(raw_reason)
    parsed_ok = raw_status == "parsed"
    last_expected_id = rw._STEP_DEFS[-1]["step_id"]
    observation = last_step.get("observation") if isinstance(last_step, dict) else None
    observation_valid = isinstance(observation, dict)
    loss_markers = {"evidence_sanitized", "evidence_truncated", "evidence_value_lossy",
                    "evidence_legacy_lossy", "observation_invalid"}
    if observation is not None and not observation_valid:
        insufficient.append("observation_invalid")
    if observation_valid:
        if observation.get("evidence_line_cleaned") is True:
            insufficient.append("evidence_sanitized")
        if observation.get("evidence_line_truncated") is True:
            insufficient.append("evidence_truncated")
        driver_lossless = observation.get("driver_value_lossless")
        if driver_lossless is False:
            insufficient.append("evidence_value_lossy")
        elif parsed_ok and driver_lossless is None and _has_legacy_loss_marker(raw["value"]):
            insufficient.append("evidence_legacy_lossy")
    elif observation is None and parsed_ok:
        if (_has_legacy_loss_marker(raw["value"])
                or any(len(line) >= 501 and line.endswith("…") for line in raw["lines"])):
            insufficient.append("evidence_legacy_lossy")
    raw_lossy = any(code in loss_markers for code in insufficient)
    compare_ok = parsed_ok and not raw_lossy

    if compare_ok:
        if raw["object_id"] != questionnaire_id:
            contradiction.append("raw_object_mismatch")
        if raw["requested_label"] != target_label or raw["field_label"] != target_label:
            contradiction.append("raw_field_mismatch")

    if last_step is not None and last_step.get("step_id") == last_expected_id:
        if last_step.get("object_id") != questionnaire_id:
            contradiction.append("step_object_mismatch")
        actual = last_step.get("actual") if isinstance(last_step.get("actual"), dict) else None
        expected = last_step.get("expected") if isinstance(last_step.get("expected"), dict) else None
        if actual is None:
            insufficient.append("step_actual_missing")
        elif compare_ok:
            if (actual.get("object_id") != raw["object_id"]
                    or actual.get("target_label") != target_label
                    or actual.get("match_count") != 1
                    or raw["declared_match_count"] != 1
                    or actual.get("values") != [raw["value"]]):
                contradiction.append("step_actual_mismatch")
        if expected is None:
            insufficient.append("step_expected_missing")
        elif (expected.get("object_id") != questionnaire_id
              or expected.get("target_label") != target_label
              or expected.get("match_count") != 1):
            contradiction.append("step_expected_mismatch")
        if compare_ok and observation_valid and (
            observation.get("kind") != "linked_target"
            or observation.get("object_id") != raw["object_id"]
            or observation.get("field_label") != target_label
            or observation.get("match_count") != 1
            or observation.get("unique_value") != raw["value"]
            or observation.get("values") != [raw["value"]]
        ):
            contradiction.append("observation_mismatch")

    if result is None:
        insufficient.append("summary_missing")
    else:
        missing = False
        for key in _RESULT_SUMMARY_KEYS:
            if not isinstance(result.get(key), str):
                contradiction.append("result_field_mismatch")
                missing = True
                break
        if not missing and compare_ok:
            if result["questionnaire_id"] != raw["object_id"] or result["questionnaire_id"] != questionnaire_id:
                contradiction.append("result_object_mismatch")
            if result["target_label"] != raw["requested_label"] or result["target_label"] != target_label:
                contradiction.append("result_field_mismatch")
            if result["linked_target"] != raw["value"]:
                contradiction.append("result_value_mismatch")

    contradiction = _dedupe_codes(contradiction)
    insufficient = _dedupe_codes(insufficient)
    if contradiction:
        status, reason, reasons = "contradiction", contradiction[0], contradiction
    elif insufficient:
        status, reason, reasons = "insufficient", insufficient[0], insufficient
    else:
        status, reason, reasons = "consistent", None, []
    if compare_ok:
        observed = {
            "questionnaire_id": raw["object_id"],
            "target_label": raw["requested_label"],
            "linked_target": raw["value"],
        }
    else:
        result_obj = result or {}
        observed = {
            "questionnaire_id": result_obj.get("questionnaire_id") or params.get("questionnaire_id"),
            "target_label": result_obj.get("target_label") or params.get("target_label"),
            "linked_target": result_obj.get("linked_target"),
        }
    raw_view = None
    if raw is not None:
        raw_view = {key: raw.get(key) for key in
                    ("object_id", "requested_label", "declared_match_count",
                     "field_line_count", "field_label", "value")}
    return {
        "schema": CONSISTENCY_SCHEMA,
        "status": status,
        "reason": reason,
        "reasons": reasons,
        "raw": raw_view,
        "summary": {key: (result or {}).get(key) for key in _RESULT_SUMMARY_KEYS},
        "request": {"questionnaire_id": questionnaire_id, "target_label": target_label},
        "observed": observed,
        "observation_present": observation_valid,
    }


def _evidence_digest(run_id, round_id, trace_sha, content_digest):
    return _sha256_text(_canonical_json({
        "run_id": run_id, "round_id": round_id,
        "trace_sha256": trace_sha, "content_digest": content_digest,
    }))


def _match_definition(trace, defn):
    workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
    if workflow.get("id") != defn["workflow_id"] or workflow.get("version") != defn["workflow_version"]:
        return False, "workflow_mismatch"
    if list(workflow.get("allowed_actions") or []) != defn["allowed_actions"]:
        return False, "actions_mismatch"
    params = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    if set(params) != set(defn["parameter_names"]):
        return False, "parameters_mismatch"
    steps = trace.get("steps") if isinstance(trace.get("steps"), list) else []
    if len(steps) != len(defn["fixed_steps"]):
        return False, "steps_mismatch"
    for actual, expected in zip(steps, defn["fixed_steps"]):
        if not isinstance(actual, dict):
            return False, "steps_mismatch"
        for key in ("step_id", "action_kind", "action", "resource"):
            if actual.get(key) != expected[key]:
                return False, "steps_mismatch"
    return True, None


def _handoff_codes(trace):
    handoff = trace.get("handoff") if isinstance(trace.get("handoff"), dict) else {}
    codes = handoff.get("reason_codes") or []
    if not isinstance(codes, list):
        return []
    return [str(code) for code in codes]


def _require_success_trace(trace, trace_dir, defn):
    if not isinstance(trace, dict) or trace.get("schema") != rw.SCHEMA:
        raise TemplateInputError("trace 结构或 schema 非法", code="invalid_trace_dir")
    if trace.get("status") != "ok":
        raise TemplateInputError("仅成功采集可提取模板候选", code="run_not_successful")
    steps = trace.get("steps")
    if not isinstance(steps, list) or not steps or any(
        not isinstance(step, dict) or step.get("status") != "ok" for step in steps
    ):
        raise TemplateInputError("仅全部步骤成功的采集可提取模板候选", code="run_not_successful")
    ok, why = _match_definition(trace, defn)
    if not ok:
        raise TemplateInputError(f"采集轨迹与 S3 固定只读模板不一致：{why}", code="template_mismatch")
    return validate_trace_evidence(trace, trace_dir)


def _summary(template):
    verification = template.get("verification")
    verification_summary = None
    if isinstance(verification, dict):
        verification_summary = {
            "run_id": verification.get("run_id"),
            "round_id": verification.get("round_id"),
            "trace_ref": verification.get("trace_ref"),
            "evidence_digest": verification.get("evidence_digest"),
            "verdict": verification.get("verdict"),
            "reason": verification.get("reason"),
            "requirement_ref": verification.get("requirement_ref"),
            "criterion": verification.get("criterion"),
        }
    return {
        "template_id": template["template_id"],
        "project": template["project"],
        "environment": template["environment"],
        "version": template["version"],
        "workflow_id": template["workflow_id"],
        "workflow_version": template["workflow_version"],
        "template_version": template["template_version"],
        "mode": template["mode"],
        "status": template["status"],
        "fixed_step_ids": [step["step_id"] for step in template["fixed_steps"]],
        "allowed_actions": list(template["allowed_actions"]),
        "parameter_names": [item["name"] for item in template["parameters"]],
        "discovery": {
            "run_id": template["discovery"]["run_id"],
            "round_id": template["discovery"]["round_id"],
            "trace_ref": template["discovery"]["trace_ref"],
            "evidence_digest": template["discovery"]["evidence_digest"],
        },
        "verification": verification_summary,
        "verification_attempt_count": len(template.get("verification_attempts") or []),
        "hit_count": len(template.get("hits") or []),
        "first_failure": template.get("first_failure"),
        "revision": template["revision"],
    }


def _query_environment_context(facts_store, *, project, environment, version):
    path = Path(facts_store)
    if not path.is_file():
        raise TemplateInputError("facts_store 不存在或不是普通文件", code="invalid_facts_store")
    try:
        result = ef.query_facts(str(path), project=project, environment=environment, version=version)
    except ef.FactError as exc:
        raise TemplateInputError(f"environment_facts 查询失败：{exc}", code="invalid_facts_store") from None
    return {
        "adopted_fact_ids": [fact["fact_id"] for fact in result.get("adopted") or []],
        "skipped_count": len(result.get("skipped") or []),
        "query_schema": result.get("schema"),
        "read_only": True,
        "note": "仅只读查询 environment_facts；不登记、不改写环境事实知识库",
    }


def extract_candidate_from_trace_dir(store_path, trace_dir, *, project, environment,
                                     version, workflow_id=rw.WORKFLOW_ID):
    """从一次成功的 S3 实际采集目录自动提取只读模板候选；失败/畸形轨迹不提取。"""
    project = _binding(project, "project")
    environment = _binding(environment, "environment")
    version = _binding(version, "version")
    defn = _definition(workflow_id)
    store = load_store(store_path)
    trace_path = Path(trace_dir).resolve() / "trace.json"
    if not trace_path.is_file():
        raise TemplateInputError("trace_dir 中缺少 trace.json", code="invalid_trace_dir")
    try:
        trace = json.loads(trace_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise TemplateInputError("trace.json 不可读", code="invalid_trace_dir") from None
    evidence = _require_success_trace(trace, trace_path.parent, defn)
    run_id = _binding(trace.get("run_id"), "run_id")
    round_id = _binding(trace.get("round_id"), "round_id")
    evidence_digest = _evidence_digest(
        run_id, round_id, evidence["trace_sha256"], evidence["content_digest"]
    )
    template_id = _template_id(project, environment, version, defn)
    existing = next((item for item in store["templates"] if item["template_id"] == template_id), None)
    if existing is not None:
        same_evidence = (
            existing["discovery"]["evidence_digest"] == evidence_digest
            or existing["discovery"]["trace_sha256"] == evidence["trace_sha256"]
        )
        return {
            "action": "discover",
            "created": False,
            "duplicate": True,
            "reason": "duplicate_evidence" if same_evidence else "template_exists",
            "status": existing["status"],
            "template_id": template_id,
            "template": _summary(existing),
        }
    candidate = {
        "template_id": template_id,
        "project": project,
        "environment": environment,
        "version": version,
        "workflow_id": defn["workflow_id"],
        "workflow_version": defn["workflow_version"],
        "template_version": defn["template_version"],
        "mode": "readonly",
        "status": "candidate",
        "fixed_steps": defn["fixed_steps"],
        "allowed_actions": defn["allowed_actions"],
        "parameters": defn["parameters"],
        "discovery": {
            "run_id": run_id,
            "round_id": round_id,
            "trace_ref": _rel_ref(trace_path, store_path),
            "trace_sha256": evidence["trace_sha256"],
            "evidence_digest": evidence_digest,
            "content_digest": evidence["content_digest"],
            "step_snapshot_sha256": evidence["step_snapshot_sha256"],
            "requirement_ref": None,
        },
        "verification": None,
        "verification_attempts": [],
        "hits": [],
        "first_failure": None,
        "revision": 1,
    }
    store["templates"].append(candidate)
    save_store(store_path, store)
    return {
        "action": "discover",
        "created": True,
        "duplicate": False,
        "reason": None,
        "status": "candidate",
        "template_id": template_id,
        "template": _summary(candidate),
    }


def _evidence_matches_seen(template, *, run_id, round_id, trace_sha256, evidence_digest):
    entries = [template.get("discovery")]
    if template.get("verification") is not None:
        entries.append(template["verification"])
    entries.extend(template.get("verification_attempts") or [])
    entries.extend(template.get("hits") or [])
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("run_id") == run_id or entry.get("round_id") == round_id:
            return True
        if trace_sha256 and entry.get("trace_sha256") == trace_sha256:
            return True
        if evidence_digest and entry.get("evidence_digest") == evidence_digest:
            return True
    return False


def evaluate_verification(template, trace, trace_dir, *, run_id, round_id, questionnaire_id,
                          target_label, requirement_source, expected_target,
                          expected_status=None):
    """独立复验判定：不读观测作预期，不修改模板；返回 verdict/promoted/reason 与证据摘要。"""
    run_id = _binding(run_id, "run_id")
    round_id = _binding(round_id, "round_id")
    requirement_source = _validate_requirement_source(requirement_source)
    workflow_id = template.get("workflow_id") if isinstance(template, dict) else None
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        expected_status = _validate_expected_status(expected_status)
        expected_target = None
    else:
        expected_target = _validate_expected_target(expected_target)
        expected_status = None
    root = Path(trace_dir).resolve()
    trace_file = root / "trace.json"
    if not trace_file.is_file():
        raise TemplateInputError("运行目录缺少 trace.json", code="invalid_trace_dir")
    trace_sha = _sha256_file(trace_file)
    status = trace.get("status") if isinstance(trace, dict) else None
    codes = _handoff_codes(trace) if isinstance(trace, dict) else []
    stopped_at = trace.get("stopped_at") if isinstance(trace, dict) else None

    def _result(verdict, promoted, reason, evidence_digest, content_digest, consistency=None,
                status_check=None):
        out = {
            "verdict": verdict,
            "promoted": promoted,
            "reason": reason,
            "handoff_reason_codes": list(codes),
            "trace_sha256": trace_sha,
            "evidence_digest": evidence_digest,
            "content_digest": content_digest,
            "trace_status": status,
            "stopped_at": stopped_at,
        }
        if consistency is not None:
            out["consistency"] = {
                key: consistency.get(key) for key in ("schema", "status", "reason", "reasons")
            }
        if status_check is not None:
            out["status_check"] = status_check
            out["expectation"] = status_check.get("expectation")
        return out

    if _evidence_matches_seen(template, run_id=run_id, round_id=round_id,
                              trace_sha256=trace_sha, evidence_digest=None):
        return _result("duplicate_evidence", False, "duplicate_evidence",
                       _evidence_digest(run_id, round_id, trace_sha, None), None)
    if not isinstance(trace, dict) or trace.get("schema") != rw.SCHEMA:
        return _result("conflict", False, "evidence_invalid",
                       _evidence_digest(run_id, round_id, trace_sha, None), None)
    if status != "ok":
        verdict = "unknown" if (status == "blocked" or any(c in _UNKNOWN_REASON_CODES for c in codes)) else "failed"
        reason = "run_unknown" if verdict == "unknown" else "run_failed"
        return _result(verdict, False, reason,
                       _evidence_digest(run_id, round_id, trace_sha, None), None)
    steps = trace.get("steps")
    if not isinstance(steps, list) or not steps or any(
        not isinstance(step, dict) or step.get("status") != "ok" for step in steps
    ):
        return _result("failed", False, "run_failed",
                       _evidence_digest(run_id, round_id, trace_sha, None), None)
    try:
        evidence = validate_trace_evidence(trace, root)
    except TemplateInputError:
        return _result("conflict", False, "evidence_invalid",
                       _evidence_digest(run_id, round_id, trace_sha, None), None)
    digest = _evidence_digest(run_id, round_id, trace_sha, evidence["content_digest"])
    if _evidence_matches_seen(template, run_id=run_id, round_id=round_id,
                              trace_sha256=trace_sha, evidence_digest=digest):
        return _result("duplicate_evidence", False, "duplicate_evidence", digest,
                       evidence["content_digest"])
    defn = _definition(template["workflow_id"])
    ok, _why = _match_definition(trace, defn)
    if not ok:
        return _result("conflict", False, "template_mismatch", digest, evidence["content_digest"])
    workflow = trace.get("workflow") or {}
    params = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    if params.get("questionnaire_id") != questionnaire_id:
        return _result("conflict", False, "template_mismatch", digest, evidence["content_digest"])
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        report = _assess_status(root, questionnaire_id)
        summary = _status_report_summary(report)
        if report.get("outcome") == "evidence_insufficient":
            return _result("unknown", False, "evidence_insufficient", digest,
                           evidence["content_digest"], status_check=summary)
        if report.get("outcome") == "unknown_status_word":
            # 未知状态词不猜语义、不晋级，转 AI/人工确认词表后独立复核。
            summary["expectation"] = _status_expectation_result(report, expected_status)
            return _result("unknown", False, "unknown_status_word", digest,
                           evidence["content_digest"], status_check=summary)
        check = _status_expectation_result(report, expected_status)
        summary["expectation"] = check
        if not check["matched"]:
            return _result("conflict", False, "requirement_conflict", digest,
                           evidence["content_digest"], status_check=summary)
        return _result("passed", True, "independent_verification_passed", digest,
                       evidence["content_digest"], status_check=summary)
    if params.get("target_label") != target_label:
        return _result("conflict", False, "template_mismatch", digest, evidence["content_digest"])
    consistency = assess_result_consistency(
        trace, root, questionnaire_id=questionnaire_id, target_label=target_label,
    )
    if consistency["status"] == "contradiction":
        return _result("conflict", False, "result_evidence_contradiction", digest,
                       evidence["content_digest"], consistency)
    if consistency["status"] == "insufficient":
        return _result("unknown", False, "evidence_insufficient", digest,
                       evidence["content_digest"], consistency)
    if consistency["observed"].get("linked_target") != expected_target:
        return _result("conflict", False, "requirement_conflict", digest,
                       evidence["content_digest"], consistency)
    return _result("passed", True, "independent_verification_passed", digest,
                   evidence["content_digest"], consistency)


def _status_report_summary(report):
    return {
        "schema": report.get("schema"),
        "workflow_id": report.get("workflow_id"),
        "questionnaire_id": report.get("questionnaire_id"),
        "object_id": report.get("object_id"),
        "object_matched": (report.get("object") or {}).get("matched"),
        "list_status": report.get("list_status"),
        "detail_status": report.get("detail_status"),
        "comparable": report.get("comparable"),
        "comparison": report.get("comparison"),
        "outcome": report.get("outcome"),
        "reason": report.get("reason"),
        "reason_text": report.get("reason_text"),
        "follow_up": report.get("follow_up"),
        "follow_up_codes": list(report.get("follow_up_codes") or []),
        "collectible_claimed": report.get("collectible_claimed"),
        "business_verdict_claimed": report.get("business_verdict_claimed"),
    }


def _assess_status(trace_dir, questionnaire_id):
    # 懒加载避免 hybrid_template_store ↔ questionnaire_status_check 模块循环。
    import questionnaire_status_check as qsc  # noqa: E402
    return qsc.assess_status_trace(trace_dir, questionnaire_id=questionnaire_id)


def _status_expectation_result(report, expected_status):
    expected = _validate_expected_status(expected_status)
    observed = {
        "outcome": report.get("outcome"),
        "list_status": report.get("list_status"),
        "detail_status": report.get("detail_status"),
    }
    mismatches = [
        key for key, value in expected.items()
        if observed.get(key) != value
    ]
    return {
        "expected": expected,
        "observed": observed,
        "matched": not mismatches,
        "mismatched_fields": mismatches,
    }


def _status_hit_evaluation(trace, trace_dir, *, questionnaire_id, evidence_digest,
                           content_digest, trace_sha, status, codes):
    report = _assess_status(trace_dir, questionnaire_id)
    outcome = report.get("outcome")
    if outcome == "evidence_insufficient":
        return {
            "ok": False, "outcome": "failed", "reason": "evidence_insufficient",
            "quality_problem": report.get("reason"),
            "evidence_digest": evidence_digest, "content_digest": content_digest,
            "trace_status": status, "handoff_reason_codes": list(codes),
            "stopped_at": trace.get("stopped_at") if isinstance(trace, dict) else None,
            "trace_sha256": trace_sha,
            "status_check": _status_report_summary(report),
        }
    return {
        "ok": True, "outcome": "ok", "reason": None,
        "handoff_reason_codes": [], "trace_status": status, "stopped_at": None,
        "trace_sha256": trace_sha, "evidence_digest": evidence_digest,
        "content_digest": content_digest,
        "status_check": _status_report_summary(report),
    }


def _same_round_reuse_boundaries():
    return [
        "仅复用同一 run_id+round_id、同一操作、同一对象、同一浏览器通道且证据指纹与状态核对均通过的只读轨迹",
        "仅复用当前项目/环境/版本/操作的 verified 资产实际登记过的对应成功命中；完整参数（含默认字段）、当前来源站点、原始指纹或绑定缺失/不一致时拒绝",
        "跨轮、跨操作、跨对象、跨通道、跨来源站点、证据被改动或状态核对证据不足时拒绝复用且不重新打开页面",
        "仅复制 trace.json 与引用且核对过的 evidence/windows 文件，拒绝链接/重解析点、嵌套目录、额外文件与旁置私有资料",
        "复用同轮证据不新增 trace、不新增命中记录、不改写原证据/守卫台账",
        "模板命中本身仍执行固定只读步骤（仅省去探索/重新发现）；只有同轮证据复用才跳过步骤与页面打开",
        "复用只代表沿用该轮观察证据，不代表重新访问了当前页面，不替代独立复验与 AI/人工裁决",
    ]


_REUSE_ALLOWED_TOP = frozenset({
    "trace.json", "evidence", "windows",
    "cost-records.jsonl", "cost-phase-summary.json", "cost-summary.json",
    "execution-guard.json", "status-report.json", "channel-report.json",
    "entry-report.json",
})


def _is_link_or_reparse(path):
    """拒绝符号链接及 Windows 目录联接/重解析点（无需提权即可识别的链接）。"""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if os.path.islink(path):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def _reject_reuse_boundary(reason):
    raise TemplateInputError(
        f"同轮证据目录不满足安全复制边界（{reason}），拒绝复用且不重新打开页面",
        code="same_round_evidence_not_reusable",
    )


def _reuse_ref_basename(ref, directory):
    if (not isinstance(ref, str) or not ref or "\\" in ref or "\x00" in ref
            or ref.startswith("/")):
        _reject_reuse_boundary("unsafe_evidence_ref")
    parts = ref.split("/")
    if len(parts) != 2 or parts[0] != directory or parts[1] in ("", ".", ".."):
        _reject_reuse_boundary("nested_or_unsafe_evidence_ref")
    return parts[1]


def _validate_reuse_source_manifest(source, trace):
    """严格核对源目录清单，返回仅需复制的已核对相对文件列表。"""
    if _is_link_or_reparse(source) or not source.is_dir():
        _reject_reuse_boundary("link_or_invalid_source_directory")
    top_entries = {}
    for item in sorted(source.iterdir(), key=lambda p: p.name):
        if item.name not in _REUSE_ALLOWED_TOP:
            _reject_reuse_boundary(f"extra_file_or_directory:{item.name}")
        if _is_link_or_reparse(item):
            _reject_reuse_boundary(f"link_or_reparse_point:{item.name}")
        if item.name in ("evidence", "windows"):
            if not item.is_dir():
                _reject_reuse_boundary("invalid_evidence_directory")
        elif not item.is_file():
            _reject_reuse_boundary("unexpected_non_file_entry")
        top_entries[item.name] = item
    if "trace.json" not in top_entries:
        _reject_reuse_boundary("missing_trace_file")

    snapshot_names = []
    window_names = []
    steps = trace.get("steps")
    if not isinstance(steps, list) or not steps:
        _reject_reuse_boundary("missing_trace_steps")
    for step in steps:
        evidence_ref = step.get("evidence") if isinstance(step, dict) else None
        if not isinstance(evidence_ref, dict):
            _reject_reuse_boundary("missing_step_evidence")
        snapshot_names.append(_reuse_ref_basename(evidence_ref.get("snapshot_ref"), "evidence"))
        window_names.append(_reuse_ref_basename(evidence_ref.get("window_ref"), "windows"))

    def _checked_files(directory, expected_names):
        base = source / directory
        if directory not in top_entries:
            _reject_reuse_boundary(f"missing_{directory}_directory")
        if _is_link_or_reparse(base) or not base.is_dir():
            _reject_reuse_boundary("link_or_invalid_evidence_directory")
        actual = {}
        for item in sorted(base.iterdir(), key=lambda p: p.name):
            if _is_link_or_reparse(item):
                _reject_reuse_boundary("link_or_reparse_point")
            if not item.is_file():
                _reject_reuse_boundary("nested_directory_or_link")
            actual[item.name] = item
        expected = set(expected_names)
        if set(actual) != expected:
            extra = sorted(set(actual) - expected)
            missing = sorted(expected - set(actual))
            _reject_reuse_boundary(
                f"extra_or_missing_{directory}_files:extra={extra},missing={missing}"
            )
        return sorted(expected)

    snapshots = _checked_files("evidence", snapshot_names)
    windows = _checked_files("windows", window_names)
    refs = ["trace.json"]
    refs.extend(f"evidence/{name}" for name in snapshots)
    refs.extend(f"windows/{name}" for name in windows)
    return refs


def _reuse_same_round_trace(store_path, template, template_id, workflow_id, *, run_id,
                            round_id, questionnaire_id, target_label, browser_channel,
                            reuse_trace_dir, out_dir, facts_info=None,
                            project=None, environment=None, version=None,
                            base_url=None, allowed_origins=None):
    """命中已验证模板时复用同一轮只读证据；不创建驱动、不打开页面。"""
    binding_reasons = []
    if not (isinstance(project, str) and project.strip()
            and isinstance(environment, str) and environment.strip()
            and isinstance(version, str) and version.strip()):
        binding_reasons.append("binding_missing")
    elif not isinstance(template, dict):
        binding_reasons.append("binding_mismatch")
    else:
        try:
            defn = _definition(workflow_id)
            expected_template_id = _template_id(project, environment, version, defn)
        except TemplateInputError:
            binding_reasons.append("binding_invalid")
        else:
            if (template_id != expected_template_id
                    or template.get("template_id") != expected_template_id
                    or template.get("project") != project
                    or template.get("environment") != environment
                    or template.get("version") != version
                    or template.get("workflow_id") != workflow_id
                    or template.get("status") != "verified"
                    or not isinstance(template.get("verification"), dict)):
                binding_reasons.append("binding_mismatch")
    if binding_reasons:
        raise TemplateInputError(
            f"同轮证据不可复用（{'、'.join(binding_reasons)}）：当前模板未绑定当前项目/环境/版本/操作或非 verified，拒绝复用且不重新打开页面",
            code="same_round_evidence_not_reusable",
        )

    raw_source = Path(reuse_trace_dir)
    if _is_link_or_reparse(raw_source):
        _reject_reuse_boundary("link_or_reparse_source")
    source = raw_source.resolve()
    source_trace = source / "trace.json"
    if _is_link_or_reparse(source_trace) or not source_trace.is_file():
        raise TemplateInputError("同轮证据目录缺少 trace.json，拒绝复用且不重新打开页面",
                                 code="same_round_evidence_not_reusable")
    try:
        trace = json.loads(source_trace.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise TemplateInputError("同轮证据 trace.json 不可读，拒绝复用且不重新打开页面",
                                 code="same_round_evidence_not_reusable") from None
    if not isinstance(trace, dict):
        raise TemplateInputError("同轮证据 trace 结构非法，拒绝复用",
                                 code="same_round_evidence_not_reusable")
    workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
    params = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    reasons = []
    if trace.get("run_id") != run_id or trace.get("round_id") != round_id:
        reasons.append("run_or_round_mismatch")
    if workflow.get("id") != workflow_id:
        reasons.append("operation_mismatch")
    if params.get("questionnaire_id") != questionnaire_id:
        reasons.append("object_mismatch")
    if trace.get("browser_channel") != browser_channel:
        reasons.append("channel_mismatch")
    try:
        raw_params = {"questionnaire_id": questionnaire_id}
        if workflow_id == rw.WORKFLOW_ID:
            raw_params["target_label"] = target_label
        expected_params = rw.validate_parameters(raw_params, workflow_id=workflow_id)
    except rw.WorkflowInputError:
        reasons.append("parameter_invalid")
    else:
        if params != expected_params:
            reasons.append("parameter_mismatch")
    trace_site = trace.get("source_origin_sha256")
    trace_site_valid = isinstance(trace_site, str) and _HEX64_RE.fullmatch(trace_site)
    if not trace_site_valid:
        reasons.append("source_site_binding_missing")
    if not isinstance(base_url, str) or not base_url:
        reasons.append("source_site_missing")
    else:
        try:
            current_origin = rw.validate_base_url(base_url, allowed_origins=allowed_origins)
        except rw.WorkflowInputError:
            reasons.append("source_site_invalid")
        else:
            if trace_site_valid and trace_site != _sha256_text(current_origin):
                reasons.append("source_site_mismatch")
    if reasons:
        raise TemplateInputError(
            f"同轮证据不可复用（{'、'.join(reasons)}）：拒绝复用且不重新打开页面",
            code="same_round_evidence_not_reusable",
        )
    try:
        evidence = validate_trace_evidence(trace, source)
    except TemplateInputError:
        raise TemplateInputError("同轮证据指纹/窗口校验失败，拒绝复用且不重新打开页面",
                                 code="same_round_evidence_not_reusable") from None
    trace_sha = _sha256_file(source_trace)
    digest = _evidence_digest(run_id, round_id, trace_sha, evidence["content_digest"])

    # 只认当前 verified 资产 hits 中实际登记过、且原始指纹/站点/来源引用完全一致的成功命中。
    registered_hit = None
    hits = template.get("hits") if isinstance(template.get("hits"), list) else []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        if hit.get("outcome") != "ok" or hit.get("reason") is not None:
            continue
        if hit.get("run_id") != run_id or hit.get("round_id") != round_id:
            continue
        if hit.get("trace_sha256") != trace_sha:
            continue
        if hit.get("evidence_digest") != digest:
            continue
        if hit.get("content_digest") != evidence.get("content_digest"):
            continue
        if hit.get("source_origin_sha256") != trace_site:
            continue
        registered_hit = hit
        break
    if registered_hit is None:
        raise TemplateInputError(
            "同轮证据不是当前 verified 资产实际登记过的对应成功命中（hit_binding_missing），拒绝复用且不重新打开页面",
            code="same_round_evidence_not_reusable",
        )

    defn = _definition(template["workflow_id"])
    ok, why = _match_definition(trace, defn)
    if not ok or trace.get("status") != "ok":
        raise TemplateInputError(
            f"同轮证据与模板不匹配或执行未完成（{why or trace.get('status')}），拒绝复用",
            code="same_round_evidence_not_reusable",
        )
    evaluation = _evaluate_hit(
        template, trace, source, run_id=run_id, round_id=round_id,
        questionnaire_id=questionnaire_id, target_label=target_label,
    )
    if not evaluation.get("ok"):
        raise TemplateInputError(
            f"同轮证据未通过命中核对（{evaluation.get('reason')}），拒绝复用且不重新打开页面",
            code="same_round_evidence_not_reusable",
        )
    try:
        refs_to_copy = _validate_reuse_source_manifest(source, trace)
    except TemplateInputError:
        raise
    out_path = Path(out_dir)
    if out_path.exists():
        if not out_path.is_dir() or any(out_path.iterdir()):
            raise TemplateInputError("out_dir 已存在且非空，拒绝覆盖既有产物",
                                     code="invalid_output_dir")
    out_path.mkdir(parents=True, exist_ok=True)
    for rel in refs_to_copy:
        target = out_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, target)
    copied_trace_file = out_path / "trace.json"
    if _sha256_file(copied_trace_file) != trace_sha:
        raise TemplateInputError("同轮证据复制后指纹变化，拒绝复用", code="same_round_evidence_not_reusable")
    copied_evidence = validate_trace_evidence(trace, out_path)
    if copied_evidence.get("content_digest") != evidence.get("content_digest"):
        raise TemplateInputError("同轮证据复制后指纹变化，拒绝复用", code="same_round_evidence_not_reusable")
    trace_ref = _rel_ref(copied_trace_file, store_path)
    steps = rw._STEPS_BY_WORKFLOW[workflow_id]
    skipped_steps = [item["step_id"] for item in steps]
    skipped_nav = [item["action"] for item in steps
                   if item.get("action_kind") == "navigation"]
    reused = {
        "requested": True,
        "reused": True,
        "reason": "same_round_operation_object_channel_evidence_verified",
        "reused_trace_sha256": trace_sha,
        "reused_evidence_digest": digest,
        "workflow_id": workflow_id,
        "questionnaire_id": questionnaire_id,
        "browser_channel": browser_channel,
        "skipped_steps": skipped_steps,
        "skipped_workflow_step_count": len(skipped_steps),
        "skipped_navigation_actions": skipped_nav,
        "skipped_page_open_count": len(skipped_nav),
        "new_trace_written": False,
        "template_hit_recorded": False,
        "boundaries": _same_round_reuse_boundaries(),
    }
    status_check = evaluation.get("status_check")
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        report = _assess_status(out_path, questionnaire_id)
        status_check = _status_report_summary(report)
        (out_path / "status-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n",
        )
    return {
        "action": "run",
        "mode": "template_hit",
        "template_hit": True,
        "template_id": template_id,
        "template_status_before": "verified",
        "template_status_after": template["status"],
        "template_invalidated": False,
        "run_status": "ok",
        "reason": None,
        "trace_ref": trace_ref,
        "trace_sha256": trace_sha,
        "evidence_digest": evaluation.get("evidence_digest"),
        "content_digest": evaluation.get("content_digest"),
        "handoff_reason_codes": [],
        "consistency": evaluation.get("consistency"),
        "status_check": status_check,
        "evidence_reused": True,
        "same_round_evidence": reused,
        "hit_savings": {
            "template_hit_skips": ["new_template_discovery", "candidate_verification_gate"],
            "same_round_evidence_reused": True,
            "skipped_steps": skipped_steps,
            "skipped_navigation_actions": skipped_nav,
            "skipped_page_open_count": len(skipped_nav),
            "page_operations_executed": 0,
            "boundaries": _same_round_reuse_boundaries(),
        },
        "candidate": None,
        "template": _summary(template),
        "environment_facts": facts_info,
    }


def _evaluate_hit(template, trace, trace_dir, *, run_id, round_id, questionnaire_id,
                  target_label):
    root = Path(trace_dir).resolve()
    trace_file = root / "trace.json"
    trace_sha = _sha256_file(trace_file)
    status = trace.get("status") if isinstance(trace, dict) else None
    codes = _handoff_codes(trace) if isinstance(trace, dict) else []
    stopped_at = trace.get("stopped_at") if isinstance(trace, dict) else None

    def _fail(reason, evidence_digest, content_digest, consistency=None):
        out = {
            "ok": False, "outcome": "failed", "reason": reason,
            "handoff_reason_codes": list(codes), "trace_status": status,
            "stopped_at": stopped_at, "trace_sha256": trace_sha,
            "evidence_digest": evidence_digest, "content_digest": content_digest,
        }
        if consistency is not None:
            out["consistency"] = {
                key: consistency.get(key) for key in ("schema", "status", "reason", "reasons")
            }
        return out

    if status != "ok":
        return _fail("run_handoff", _evidence_digest(run_id, round_id, trace_sha, None), None)
    steps = trace.get("steps")
    if not isinstance(steps, list) or not steps or any(
        not isinstance(step, dict) or step.get("status") != "ok" for step in steps
    ):
        return _fail("run_handoff", _evidence_digest(run_id, round_id, trace_sha, None), None)
    try:
        evidence = validate_trace_evidence(trace, root)
    except TemplateInputError:
        return _fail("evidence_invalid", _evidence_digest(run_id, round_id, trace_sha, None), None)
    digest = _evidence_digest(run_id, round_id, trace_sha, evidence["content_digest"])
    defn = _definition(template["workflow_id"])
    ok, _why = _match_definition(trace, defn)
    if not ok:
        return _fail("template_mismatch", digest, evidence["content_digest"])
    workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
    params = workflow.get("parameters") if isinstance(workflow.get("parameters"), dict) else {}
    if params.get("questionnaire_id") != questionnaire_id:
        return _fail("template_mismatch", digest, evidence["content_digest"])
    if template["workflow_id"] == rw.WORKFLOW_ID:
        if params.get("target_label") != target_label:
            return _fail("template_mismatch", digest, evidence["content_digest"])
        consistency = assess_result_consistency(
            trace, root, questionnaire_id=questionnaire_id, target_label=target_label,
        )
        if consistency["status"] == "contradiction":
            return _fail("result_evidence_contradiction", digest, evidence["content_digest"], consistency)
        if consistency["status"] == "insufficient":
            return _fail("evidence_insufficient", digest, evidence["content_digest"], consistency)
        return {
            "ok": True, "outcome": "ok", "reason": None,
            "handoff_reason_codes": [], "trace_status": status, "stopped_at": None,
            "trace_sha256": trace_sha, "evidence_digest": digest,
            "content_digest": evidence["content_digest"],
            "consistency": {
                key: consistency.get(key) for key in ("schema", "status", "reason", "reasons")
            },
        }
    evaluation = _status_hit_evaluation(
        trace, root, questionnaire_id=questionnaire_id, evidence_digest=digest,
        content_digest=evidence["content_digest"], trace_sha=trace_sha,
        status=status, codes=codes,
    )
    if not evaluation.get("ok"):
        return _fail(evaluation.get("reason") or "evidence_insufficient",
                     digest, evidence["content_digest"])
    return evaluation


def _deactivate_template(template, failure):
    """停用已验证模板并永久保留首败；重复调用不覆盖已有 first_failure。"""
    changed = False
    if template.get("status") != "disabled":
        template["status"] = "disabled"
        template["revision"] = int(template.get("revision", 1)) + 1
        changed = True
    if template.get("first_failure") is None:
        template["first_failure"] = dict(failure)
    return changed


def run_with_assets(store_path, *, project, environment, version, base_url, questionnaire_id,
                    target_label=rw.DEFAULT_TARGET_LABEL, run_id, round_id, out_dir,
                    workflow_id=rw.WORKFLOW_ID, timeout_ms=rw.DEFAULT_TIMEOUT_MS,
                    allowed_origins=None, facts_store=None, driver_factory=None,
                    guard_state=None, browser_channel=rw.DEFAULT_BROWSER_CHANNEL,
                    reuse_trace_dir=None):
    """资产优先入口：verified 命中实际调用只读工作流；无命中走探索并自动提取候选。

    workflow_id 区分项目内两项标准操作；reuse_trace_dir 仅在 verified 命中时允许复用
    同一轮（run_id+round_id/操作/对象/通道/证据均一致）已有轨迹，不创建驱动、不重开页面。
    """
    project = _binding(project, "project")
    environment = _binding(environment, "environment")
    version = _binding(version, "version")
    defn = _definition(workflow_id)
    store = load_store(store_path)
    template_id = _template_id(project, environment, version, defn)
    template = next((item for item in store["templates"]
                     if item["template_id"] == template_id and item["status"] == "verified"), None)
    facts_info = _query_environment_context(facts_store, project=project, environment=environment,
                                            version=version) if facts_store else None
    if reuse_trace_dir is not None:
        if template is None:
            raise TemplateInputError(
                "同轮证据复用仅允许已验证模板命中（当前无 verified 资产），拒绝复用且不打开页面",
                code="same_round_evidence_not_reusable",
            )
        return _reuse_same_round_trace(
            store_path, template, template_id, workflow_id,
            run_id=run_id, round_id=round_id, questionnaire_id=questionnaire_id,
            target_label=target_label, browser_channel=browser_channel,
            reuse_trace_dir=reuse_trace_dir, out_dir=out_dir, facts_info=facts_info,
            project=project, environment=environment, version=version,
            base_url=base_url, allowed_origins=allowed_origins,
        )
    trace = rw.run_workflow(
        workflow_id=workflow_id, base_url=base_url, questionnaire_id=questionnaire_id,
        target_label=target_label, run_id=run_id, round_id=round_id, out_dir=out_dir,
        guard_state=guard_state, browser_channel=browser_channel, timeout_ms=timeout_ms,
        allowed_origins=allowed_origins, driver_factory=driver_factory,
    )
    out_path = Path(out_dir).resolve()
    trace_file = out_path / "trace.json"
    if not trace_file.is_file():
        raise TemplateInputError("S3 未生成 trace.json", code="invalid_trace")
    trace_ref = _rel_ref(trace_file, store_path)
    trace_sha = _sha256_file(trace_file)
    status = trace.get("status")
    codes = _handoff_codes(trace)
    status_summary = None
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        status_report = _assess_status(out_path, questionnaire_id)
        status_summary = _status_report_summary(status_report)
        (out_path / "status-report.json").write_text(
            json.dumps(status_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n",
        )

    if template is not None:
        evaluation = _evaluate_hit(
            template, trace, out_path, run_id=run_id, round_id=round_id,
            questionnaire_id=questionnaire_id, target_label=target_label,
        )
        hit_entry = {
            "run_id": run_id,
            "round_id": round_id,
            "outcome": evaluation["outcome"],
            "reason": evaluation["reason"],
            "trace_ref": trace_ref,
            "trace_sha256": trace_sha,
            "evidence_digest": evaluation["evidence_digest"],
            "content_digest": evaluation["content_digest"],
            "handoff_reason_codes": list(codes),
            "source_origin_sha256": trace.get("source_origin_sha256"),
        }
        template["hits"].append(hit_entry)
        invalidated = False
        if not evaluation["ok"]:
            failure = {
                "reason": evaluation["reason"],
                "trace_status": status,
                "stopped_at": trace.get("stopped_at"),
                "handoff_reason_codes": list(codes),
                "run_id": run_id,
                "round_id": round_id,
                "trace_ref": trace_ref,
                "trace_sha256": trace_sha,
                "evidence_digest": evaluation["evidence_digest"],
                "template_version": template["template_version"],
            }
            _deactivate_template(template, failure)
            invalidated = True
        save_store(store_path, store)
        steps = rw._STEPS_BY_WORKFLOW[workflow_id]
        executed_nav = [item["action"] for item in steps
                        if item.get("action_kind") == "navigation"]
        return {
            "action": "run",
            "mode": "template_hit",
            "template_hit": True,
            "template_id": template_id,
            "template_status_before": "verified",
            "template_status_after": template["status"],
            "template_invalidated": invalidated,
            "run_status": status,
            "reason": evaluation["reason"],
            "trace_ref": trace_ref,
            "trace_sha256": trace_sha,
            "evidence_digest": evaluation["evidence_digest"],
            "content_digest": evaluation["content_digest"],
            "handoff_reason_codes": list(codes),
            "consistency": evaluation.get("consistency"),
            "status_check": evaluation.get("status_check") or status_summary,
            "evidence_reused": False,
            "same_round_evidence": {
                "requested": False,
                "reused": False,
                "reason": "no_same_round_evidence_requested",
                "boundaries": _same_round_reuse_boundaries(),
            },
            "hit_savings": {
                "template_hit_skips": ["new_template_discovery",
                                        "candidate_verification_gate"],
                "same_round_evidence_reused": False,
                "skipped_steps": [],
                "skipped_navigation_actions": [],
                "skipped_page_open_count": 0,
                "page_operations_executed": len(executed_nav),
                "executed_navigation_actions": executed_nav,
                "boundaries": _same_round_reuse_boundaries() + [
                    "未复用同轮证据时，模板命中仍实际执行固定只读步骤，不跳过页面读取",
                ],
            },
            "candidate": None,
            "template": _summary(template),
            "environment_facts": facts_info,
        }

    if status == "ok":
        candidate = extract_candidate_from_trace_dir(
            store_path, out_path, project=project, environment=environment,
            version=version, workflow_id=workflow_id,
        )
        evidence = validate_trace_evidence(trace, out_path)
        evidence_digest = _evidence_digest(
            trace.get("run_id"), trace.get("round_id"), trace_sha, evidence["content_digest"]
        )
        return {
            "action": "run",
            "mode": "explore",
            "template_hit": False,
            "template_id": candidate.get("template_id"),
            "template_status_before": None,
            "template_status_after": candidate.get("status"),
            "template_invalidated": False,
            "run_status": status,
            "reason": None,
            "trace_ref": trace_ref,
            "trace_sha256": trace_sha,
            "evidence_digest": evidence_digest,
            "content_digest": evidence["content_digest"],
            "handoff_reason_codes": [],
            "status_check": status_summary,
            "candidate": candidate,
            "template": candidate.get("template"),
            "environment_facts": facts_info,
        }
    return {
        "action": "run",
        "mode": "explore",
        "template_hit": False,
        "template_id": None,
        "template_status_before": None,
        "template_status_after": None,
        "template_invalidated": False,
        "run_status": status,
        "reason": codes[0] if codes else f"run_{status}",
        "trace_ref": trace_ref,
        "trace_sha256": trace_sha,
        "evidence_digest": _evidence_digest(run_id, round_id, trace_sha, None),
        "content_digest": None,
        "handoff_reason_codes": list(codes),
        "status_check": status_summary,
        "candidate": None,
        "template": None,
        "environment_facts": facts_info,
    }


def verify_template(store_path, *, project, environment, version, base_url, questionnaire_id,
                    target_label=rw.DEFAULT_TARGET_LABEL, run_id, round_id, out_dir,
                    requirement_source, expected_target=None, workflow_id=rw.WORKFLOW_ID,
                    expected_status=None, timeout_ms=rw.DEFAULT_TIMEOUT_MS,
                    allowed_origins=None, facts_store=None,
                    driver_factory=None, guard_state=None,
                    browser_channel=rw.DEFAULT_BROWSER_CHANNEL):
    """独立轮次实际运行只读工作流并依据独立需求来源判据决定是否晋级 candidate→verified。

    workflow_id 区分操作；旧操作使用 expected_target，状态核对使用 expected_status
    （outcome/list_status/detail_status 的独立预期），不得互相串用。
    """
    project = _binding(project, "project")
    environment = _binding(environment, "environment")
    version = _binding(version, "version")
    requirement_source = _validate_requirement_source(requirement_source)
    defn = _definition(workflow_id)
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        expected_status = _validate_expected_status(expected_status)
        if expected_target is not None:
            raise TemplateInputError("状态核对复验不得使用旧操作的 expected_target",
                                     code="invalid_requirement")
        expected_target = None
        criterion = {"field": "status_observations", "equals": expected_status}
    else:
        expected_target = _validate_expected_target(expected_target)
        if expected_status is not None:
            raise TemplateInputError("旧关联目标复验不得使用状态 expected_status",
                                     code="invalid_requirement")
        expected_status = None
        criterion = {"field": "linked_target", "equals": expected_target}
    store = load_store(store_path)
    template_id = _template_id(project, environment, version, defn)
    template = next((item for item in store["templates"] if item["template_id"] == template_id), None)
    if template is None:
        if any(item["workflow_id"] == workflow_id for item in store["templates"]):
            raise TemplateInputError("模板绑定项目/环境/版本不匹配，跨项目不得晋级",
                                     code="cross_project_rejected")
        raise TemplateInputError("未找到可复验的模板候选", code="candidate_not_found")
    if template["status"] != "candidate":
        raise TemplateInputError(
            f"模板状态为 {template['status']}，仅 candidate 可独立复验晋级",
            code="template_not_candidate",
        )
    facts_info = _query_environment_context(facts_store, project=project, environment=environment,
                                            version=version) if facts_store else None
    trace = rw.run_workflow(
        workflow_id=workflow_id, base_url=base_url, questionnaire_id=questionnaire_id,
        target_label=target_label, run_id=run_id, round_id=round_id, out_dir=out_dir,
        guard_state=guard_state, browser_channel=browser_channel, timeout_ms=timeout_ms,
        allowed_origins=allowed_origins, driver_factory=driver_factory,
    )
    out_path = Path(out_dir).resolve()
    trace_file = out_path / "trace.json"
    if not trace_file.is_file():
        raise TemplateInputError("S3 未生成 trace.json", code="invalid_trace")
    trace_ref = _rel_ref(trace_file, store_path)
    actual_run_id = trace.get("run_id", run_id)
    actual_round_id = trace.get("round_id", round_id)
    decision = evaluate_verification(
        template, trace, out_path, run_id=actual_run_id, round_id=actual_round_id,
        questionnaire_id=questionnaire_id, target_label=target_label,
        requirement_source=requirement_source, expected_target=expected_target,
        expected_status=expected_status,
    )
    if workflow_id == rw.STATUS_WORKFLOW_ID:
        status_report = _assess_status(out_path, questionnaire_id)
        (out_path / "status-report.json").write_text(
            json.dumps(status_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n",
        )
        status_summary = _status_report_summary(status_report)
        if decision.get("status_check") is not None:
            status_summary["expectation"] = decision["status_check"].get("expectation")
    else:
        status_summary = None
    attempt = {
        "run_id": actual_run_id,
        "round_id": actual_round_id,
        "trace_ref": trace_ref,
        "trace_sha256": decision["trace_sha256"],
        "evidence_digest": decision["evidence_digest"],
        "content_digest": decision["content_digest"],
        "outcome": trace.get("status"),
        "reason": decision["reason"],
        "handoff_reason_codes": list(decision["handoff_reason_codes"]),
        "requirement_ref": requirement_source,
        "criterion": dict(criterion),
        "verdict": decision["verdict"],
        "promoted": decision["promoted"],
        "trace_status": trace.get("status"),
        "stopped_at": trace.get("stopped_at"),
    }
    template["verification_attempts"].append(attempt)
    if decision["promoted"]:
        template["status"] = "verified"
        template["verification"] = dict(attempt)
        template["revision"] = int(template.get("revision", 1)) + 1
    save_store(store_path, store)
    return {
        "action": "verify",
        "template_id": template_id,
        "promoted": decision["promoted"],
        "verdict": decision["verdict"],
        "reason": decision["reason"],
        "template_status": template["status"],
        "run_status": trace.get("status"),
        "trace_ref": trace_ref,
        "trace_sha256": decision["trace_sha256"],
        "evidence_digest": decision["evidence_digest"],
        "content_digest": decision["content_digest"],
        "requirement_ref": requirement_source,
        "requirement_source_role": "identifier_only",
        "requirement_source_verified": False,
        "criterion": dict(criterion),
        "handoff_reason_codes": list(decision["handoff_reason_codes"]),
        "consistency": decision.get("consistency"),
        "status_check": status_summary,
        "template": _summary(template),
        "environment_facts": facts_info,
    }


SUGGESTION_SCHEMA = "hybrid-action-suggestions/1"
_WRITE_OR_UNKNOWN_KEYS = frozenset({
    "requires_write", "write", "writes", "write_performed", "write_executed",
    "write_unknown", "unknown_write", "unknown_writes", "side_effect_pending",
    "side_effects_pending", "result_unknown", "unknown_result", "outcome_unknown",
    "effect_unknown",
})
_EXTRA_PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


def _flag_is_truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "none", "null")
    return bool(value)


def _has_write_or_unknown(value):
    """递归识别显式写入/未知副作用标记；仅用于历史轨迹准入，不推断业务动作。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in _WRITE_OR_UNKNOWN_KEYS and _flag_is_truthy(item):
                return True
            if _has_write_or_unknown(item):
                return True
        return False
    if isinstance(value, list):
        return any(_has_write_or_unknown(item) for item in value)
    return False


def _suggestion_steps_match(trace, defn):
    workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
    if (workflow.get("id") != defn["workflow_id"]
            or workflow.get("version") != defn["workflow_version"]
            or list(workflow.get("allowed_actions") or []) != defn["allowed_actions"]):
        return False, "operation_or_version_mismatch"
    steps = trace.get("steps")
    if not isinstance(steps, list) or len(steps) != len(defn["fixed_steps"]):
        return False, "operation_or_version_mismatch"
    for actual, expected in zip(steps, defn["fixed_steps"]):
        if not isinstance(actual, dict):
            return False, "operation_or_version_mismatch"
        for key in ("step_id", "action_kind", "action", "resource"):
            if actual.get(key) != expected[key]:
                return False, "operation_or_version_mismatch"
    return True, None


def suggest_history_sequences(store_path, *, project, environment, version,
                              workflow_id=rw.WORKFLOW_ID, extra_trace_dirs=None):
    """按需汇总绑定到当前项目/环境/版本/操作的历史只读轨迹，生成可复用动作序列建议。

    只读、不执行页面、不写模板库、不自动晋级；固定操作与对象参数分离；
    同一轮复用/复制记录、失效、证据不一致、写入或未知副作用、跨绑定/来源均不增加命中。
    """
    project = _binding(project, "project")
    environment = _binding(environment, "environment")
    version = _binding(version, "version")
    defn = _definition(workflow_id)
    store = load_store(store_path)
    template_id = _template_id(project, environment, version, defn)
    template = next((item for item in store["templates"] if item["template_id"] == template_id), None)
    other_binding_count = sum(1 for item in store["templates"] if item["template_id"] != template_id)
    extra_dirs = list(extra_trace_dirs or [])
    excluded = []
    duplicates = []
    observations = []
    seen = {}

    if template is not None and template.get("status") == "disabled":
        excluded.append({
            "trace_ref": template["discovery"]["trace_ref"],
            "reason": "template_disabled",
            "template_id": template_id,
        })
        for item in extra_dirs:
            excluded.append({"trace_ref": str(item), "reason": "template_disabled",
                             "template_id": template_id})
        entries = []
    else:
        entries = []

        def _add_store_entry(kind, entry):
            ref = entry.get("trace_ref")
            if not isinstance(ref, str) or not ref.strip():
                excluded.append({"trace_ref": None, "reason": "trace_ref_missing", "source_kind": kind})
                return
            resolved = _resolve_store_ref(store_path, ref)
            entries.append({
                "kind": kind,
                "path": resolved.parent if resolved.name == "trace.json" else resolved,
                "ref": ref,
                "expected_trace_sha256": entry.get("trace_sha256"),
                "expected_evidence_digest": entry.get("evidence_digest"),
                "expected_content_digest": entry.get("content_digest"),
                "expected_run_id": entry.get("run_id"),
                "expected_round_id": entry.get("round_id"),
            })

        if template is not None:
            _add_store_entry("discovery", template["discovery"])
            if isinstance(template.get("verification"), dict):
                _add_store_entry("verification", template["verification"])
            for attempt in template.get("verification_attempts") or []:
                if attempt.get("promoted") is True:
                    # 晋级项已作为 template.verification 记录，不重复计为独立历史。
                    continue
                excluded.append({
                    "trace_ref": attempt.get("trace_ref"),
                    "reason": "verification_not_promoted",
                    "run_id": attempt.get("run_id"),
                    "round_id": attempt.get("round_id"),
                })
            for hit in template.get("hits") or []:
                if hit.get("outcome") == "ok" and hit.get("reason") is None:
                    _add_store_entry("hit_ok", hit)
                else:
                    excluded.append({
                        "trace_ref": hit.get("trace_ref"),
                        "reason": "hit_not_ok",
                        "run_id": hit.get("run_id"),
                        "round_id": hit.get("round_id"),
                    })
        for item in extra_dirs:
            entries.append({"kind": "extra", "path": Path(item), "ref": str(item),
                            "expected_trace_sha256": None, "expected_evidence_digest": None,
                            "expected_content_digest": None, "expected_run_id": None,
                            "expected_round_id": None})

    for entry in entries:
        kind = entry["kind"]
        ref = entry["ref"]
        trace_dir = Path(entry["path"])

        def _exclude(reason, **extra):
            row = {"trace_ref": ref, "reason": reason, "source_kind": kind}
            row.update({k: v for k, v in extra.items() if v is not None})
            excluded.append(row)

        if not trace_dir.exists() or _is_link_or_reparse(trace_dir):
            _exclude("trace_path_missing_or_linked")
            continue
        trace_file = trace_dir / "trace.json"
        if not trace_file.is_file() or _is_link_or_reparse(trace_file):
            _exclude("trace_missing_or_linked")
            continue
        try:
            trace = json.loads(trace_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            _exclude("trace_unreadable")
            continue
        if not isinstance(trace, dict) or trace.get("schema") != rw.SCHEMA:
            _exclude("trace_schema_invalid")
            continue
        steps = trace.get("steps")
        if (trace.get("status") != "ok" or not isinstance(steps, list) or not steps
                or any(not isinstance(step, dict) or step.get("status") != "ok" for step in steps)):
            _exclude("run_not_successful", run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        if (_has_write_or_unknown(trace)
                or any(step.get("action_kind") not in ("readonly", "navigation") for step in steps)):
            _exclude("write_or_unknown_action", run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        ok, mismatch_reason = _suggestion_steps_match(trace, defn)
        if not ok:
            _exclude(mismatch_reason, run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        workflow = trace.get("workflow") if isinstance(trace.get("workflow"), dict) else {}
        params = workflow.get("parameters")
        declared_names = set(defn["parameter_names"])
        if not isinstance(params, dict):
            _exclude("invalid_parameters", run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        missing = sorted(declared_names - set(params))
        extra_names = sorted(set(params) - declared_names)
        unsafe_extra = [name for name in extra_names
                        if not isinstance(name, str) or not _EXTRA_PARAM_NAME_RE.fullmatch(name)]
        if missing or unsafe_extra:
            _exclude("invalid_parameters", run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        try:
            normalized_params = rw.validate_parameters(
                {name: params[name] for name in defn["parameter_names"]}, workflow_id=workflow_id,
            )
        except rw.WorkflowInputError:
            _exclude("invalid_parameters", run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        source_origin = trace.get("source_origin_sha256")
        if not isinstance(source_origin, str) or not _HEX64_RE.fullmatch(source_origin):
            _exclude("source_binding_missing", run_id=trace.get("run_id"), round_id=trace.get("round_id"))
            continue
        try:
            run_id = _binding(trace.get("run_id"), "run_id")
            round_id = _binding(trace.get("round_id"), "round_id")
        except TemplateInputError:
            _exclude("invalid_binding")
            continue
        try:
            evidence = validate_trace_evidence(trace, trace_dir)
        except TemplateInputError:
            _exclude("evidence_inconsistent", run_id=run_id, round_id=round_id)
            continue
        trace_sha = evidence["trace_sha256"]
        digest = _evidence_digest(run_id, round_id, trace_sha, evidence["content_digest"])
        expected_mismatch = []
        if entry["expected_trace_sha256"] and entry["expected_trace_sha256"] != trace_sha:
            expected_mismatch.append("trace_sha256")
        if entry["expected_evidence_digest"] and entry["expected_evidence_digest"] != digest:
            expected_mismatch.append("evidence_digest")
        if (entry["expected_content_digest"]
                and entry["expected_content_digest"] != evidence["content_digest"]):
            expected_mismatch.append("content_digest")
        if entry["expected_run_id"] and entry["expected_run_id"] != run_id:
            expected_mismatch.append("run_id")
        if entry["expected_round_id"] and entry["expected_round_id"] != round_id:
            expected_mismatch.append("round_id")
        if expected_mismatch:
            _exclude("record_evidence_inconsistent", run_id=run_id, round_id=round_id)
            continue
        if workflow_id == rw.WORKFLOW_ID:
            consistency = assess_result_consistency(
                trace, trace_dir, questionnaire_id=normalized_params["questionnaire_id"],
                target_label=normalized_params["target_label"],
            )
            if consistency.get("status") != "consistent":
                _exclude("evidence_inconsistent", run_id=run_id, round_id=round_id)
                continue
        else:
            report = _assess_status(trace_dir, normalized_params["questionnaire_id"])
            if report.get("outcome") == "evidence_insufficient":
                _exclude("evidence_inconsistent", run_id=run_id, round_id=round_id)
                continue
        round_key = f"{run_id}\0{round_id}"
        identity_keys = (("round", round_key), ("trace_sha", trace_sha),
                         ("evidence_digest", digest))
        matched = [(tag, seen.get((tag, value))) for tag, value in identity_keys]
        matched = [(tag, hit) for tag, hit in matched if hit is not None]
        if matched:
            existing = matched[0][1]
            tags = {tag for tag, _ in matched}
            dup_reasons = []
            if "round" in tags:
                dup_reasons.append("same_round_duplicate")
            if "trace_sha" in tags or "evidence_digest" in tags:
                dup_reasons.append("copied_record_duplicate")
            existing["source_kinds"].add(kind)
            duplicates.append({
                "trace_ref": ref,
                "reason": dup_reasons[0],
                "reasons": dup_reasons,
                "run_id": run_id,
                "round_id": round_id,
                "duplicate_of_run_id": existing["run_id"],
                "duplicate_of_round_id": existing["round_id"],
            })
            continue
        observation = {
            "run_id": run_id,
            "round_id": round_id,
            "trace_ref": ref,
            "trace_sha256": trace_sha,
            "evidence_digest": digest,
            "source_origin_sha256": source_origin,
            "declared_parameters": normalized_params,
            "parameter_names": sorted(params),
            "extra_parameter_names": extra_names,
            "source_kinds": {kind},
        }
        for tag, value in identity_keys:
            seen[(tag, value)] = observation
        observations.append(observation)

    verified_origins = {
        item["source_origin_sha256"] for item in observations
        if item["source_kinds"] & {"verification", "hit_ok"}
    }

    groups = {}
    for item in observations:
        signature_obj = {
            "workflow_id": defn["workflow_id"],
            "workflow_version": defn["workflow_version"],
            "template_version": defn["template_version"],
            "source_origin_sha256": item["source_origin_sha256"],
            "fixed_steps": defn["fixed_steps"],
            "parameter_names": item["parameter_names"],
        }
        signature = _sha256_text(_canonical_json(signature_obj))
        group = groups.setdefault(signature, {"signature": signature, "observations": []})
        group["observations"].append(item)

    suggestions = []
    for signature, group in sorted(
        groups.items(),
        key=lambda pair: (
            pair[1]["observations"][0]["source_origin_sha256"],
            pair[1]["observations"][0]["parameter_names"],
        ),
    ):
        items = sorted(group["observations"], key=lambda item: (item["run_id"], item["round_id"]))
        first = items[0]
        object_parameters = {}
        for name in defn["parameter_names"]:
            object_parameters[name] = sorted({item["declared_parameters"][name] for item in items})
        extra_names = sorted({tuple(item["extra_parameter_names"]) for item in items})
        uncovered_names = list(extra_names[0]) if len(extra_names) == 1 else sorted(
            {name for names in extra_names for name in names}
        )
        review_reasons = []
        if template is None:
            review_reasons.append("template_missing")
        elif template.get("status") != "verified":
            review_reasons.append("template_not_verified")
        elif first["source_origin_sha256"] not in verified_origins:
            review_reasons.append("source_origin_not_covered")
        if uncovered_names:
            review_reasons.append("parameter_combination_not_covered")
        covered = template is not None and template.get("status") == "verified" and not review_reasons
        suggestions.append({
            "suggestion_id": "sug-" + signature[:12],
            "kind": "action_sequence_suggestion",
            "status": "suggestion_only",
            "data_only": True,
            "auto_execute": False,
            "auto_promote": False,
            "project": project,
            "environment": environment,
            "version": version,
            "workflow_id": defn["workflow_id"],
            "workflow_version": defn["workflow_version"],
            "template_version": defn["template_version"],
            "source_origin_sha256": first["source_origin_sha256"],
            "fixed_operation": {
                "workflow_id": defn["workflow_id"],
                "workflow_version": defn["workflow_version"],
                "steps": [dict(step) for step in defn["fixed_steps"]],
                "declared_parameters": [item["name"] for item in defn["parameters"]],
            },
            "object_parameters": object_parameters,
            "distinct_object_count": len(object_parameters.get("questionnaire_id") or []),
            "uncovered_parameter_names": uncovered_names,
            "independent_run_count": len(items),
            "hit_count": len(items) if covered else 0,
            "coverage_status": "covered_by_template" if covered else "needs_review",
            "covered_by_template": covered,
            "needs_review": not covered,
            "review_reasons": review_reasons,
            "template_id": template["template_id"] if template is not None else None,
            "template_status": template.get("status") if template is not None else None,
            "evidence": [{
                "run_id": item["run_id"],
                "round_id": item["round_id"],
                "trace_ref": item["trace_ref"],
                "trace_sha256": item["trace_sha256"],
                "evidence_digest": item["evidence_digest"],
                "source_kinds": sorted(item["source_kinds"]),
            } for item in items],
        })

    return {
        "schema": SUGGESTION_SCHEMA,
        "read_only": True,
        "store_modified": False,
        "executed": False,
        "auto_promoted": False,
        "binding": {
            "project": project,
            "environment": environment,
            "version": version,
            "workflow_id": defn["workflow_id"],
            "workflow_version": defn["workflow_version"],
            "template_version": defn["template_version"],
            "template_id": template_id,
        },
        "template_status": template.get("status") if template is not None else None,
        "other_binding_template_count": other_binding_count,
        "summary": {
            "suggestion_count": len(suggestions),
            "covered_template_count": sum(1 for item in suggestions if item["covered_by_template"]),
            "needs_review_count": sum(1 for item in suggestions if item["needs_review"]),
            "hit_count": sum(item["hit_count"] for item in suggestions),
            "observed_independent_run_count": sum(
                item["independent_run_count"] for item in suggestions
            ),
            "duplicate_count": len(duplicates),
            "excluded_count": len(excluded),
        },
        "suggestions": suggestions,
        "duplicates": duplicates,
        "excluded": excluded,
        "boundaries": [
            "仅汇总已有受控只读 S3 轨迹及本库绑定记录，仅生成数据建议，不执行页面、不写模板库、不自动晋级",
            "固定动作序列与对象参数分离；同一轮复用/复制记录、失效、证据不一致、写入或未知副作用、跨绑定或跨来源均不增加命中",
            "已覆盖模板需当前绑定为 verified 且来源站点与验证/成功命中一致；未覆盖参数组合或来源标记待审核新组合",
        ],
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="hybrid_template_store.py",
        description="项目内只读 UI 模板自动积累与复用（LH-HYBRID-01 S4，仅 S3 只读模板）",
    )
    sub = parser.add_subparsers(dest="cmd")

    def _add_binding(p):
        p.add_argument("--store", required=True, help="项目内只读模板库 JSON 路径")
        p.add_argument("--project", required=True)
        p.add_argument("--environment", required=True)
        p.add_argument("--version", required=True)
        p.add_argument("--workflow", default=rw.WORKFLOW_ID)

    def _add_run_args(p):
        _add_binding(p)
        p.add_argument("--base-url", required=True, help="站点 scheme://host[:port]，默认仅 loopback")
        p.add_argument("--questionnaire-id", required=True)
        p.add_argument("--target-label", default=rw.DEFAULT_TARGET_LABEL)
        p.add_argument("--run-id", required=True)
        p.add_argument("--round-id", required=True)
        p.add_argument("--out-dir", required=True, help="必须为新目录或空目录，拒绝覆盖既有产物")
        p.add_argument("--timeout-ms", type=int, default=rw.DEFAULT_TIMEOUT_MS)
        p.add_argument("--allow-origin", action="append", default=None)
        p.add_argument("--facts-store", help="可选：只读查询 environment_facts，不写入/不改写")
        p.add_argument("--reuse-trace-dir",
                       help="仅 run：verified 命中时复用同轮同操作同对象同通道证据，不重开页面")

    run_p = sub.add_parser("run", help="资产优先运行：verified 命中调 S3，无命中探索并提取候选")
    _add_run_args(run_p)

    verify_p = sub.add_parser("verify", help="独立轮次实际运行 S3 并依据独立需求来源复验候选")
    _add_run_args(verify_p)
    verify_p.add_argument("--requirement-source", default=None,
                          help="独立需求来源标识/路径（如 docs/requirements/REQ-1.md#linked-target）")
    verify_p.add_argument("--expected-target", default=None,
                          help="调用方从需求来源取得的独立预期值（禁止取观测值）")
    verify_p.add_argument("--expected-status-json", default=None,
                          help="状态核对独立预期 JSON：outcome/list_status/detail_status 至少一项")

    discover_p = sub.add_parser("discover", help="从一次成功的 S3 实际采集目录提取模板候选")
    _add_binding(discover_p)
    discover_p.add_argument("--trace-dir", required=True, help="S3 run 输出目录（含 trace.json/evidence）")

    suggest_p = sub.add_parser(
        "suggest", help="按需汇总历史只读轨迹生成动作序列数据建议（只读、不执行、不晋级）",
    )
    _add_binding(suggest_p)
    suggest_p.add_argument("--trace-dir", action="append", default=[],
                           help="可选：额外历史只读轨迹目录（含 trace.json/evidence），仅按当前绑定汇总")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == "run":
            result = run_with_assets(
                args.store, project=args.project, environment=args.environment,
                version=args.version, base_url=args.base_url,
                questionnaire_id=args.questionnaire_id, target_label=args.target_label,
                run_id=args.run_id, round_id=args.round_id, out_dir=args.out_dir,
                workflow_id=args.workflow, timeout_ms=args.timeout_ms,
                allowed_origins=args.allow_origin, facts_store=args.facts_store,
                reuse_trace_dir=args.reuse_trace_dir,
            )
        elif args.cmd == "verify":
            expected_status = (json.loads(args.expected_status_json)
                               if args.expected_status_json else None)
            result = verify_template(
                args.store, project=args.project, environment=args.environment,
                version=args.version, base_url=args.base_url,
                questionnaire_id=args.questionnaire_id, target_label=args.target_label,
                run_id=args.run_id, round_id=args.round_id, out_dir=args.out_dir,
                requirement_source=args.requirement_source, expected_target=args.expected_target,
                workflow_id=args.workflow, expected_status=expected_status,
                timeout_ms=args.timeout_ms,
                allowed_origins=args.allow_origin, facts_store=args.facts_store,
            )
        elif args.cmd == "discover":
            result = extract_candidate_from_trace_dir(
                args.store, args.trace_dir, project=args.project,
                environment=args.environment, version=args.version, workflow_id=args.workflow,
            )
        elif args.cmd == "suggest":
            result = suggest_history_sequences(
                args.store, project=args.project, environment=args.environment,
                version=args.version, workflow_id=args.workflow,
                extra_trace_dirs=args.trace_dir,
            )
        else:
            parser.print_help()
            return 2
    except (TemplateInputError, rw.WorkflowInputError, ef.FactError, ValueError,
            OSError, TypeError) as exc:
        payload = {"error": str(exc)}
        code = getattr(exc, "code", None)
        if code:
            payload["code"] = code
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
