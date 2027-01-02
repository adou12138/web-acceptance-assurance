"""Three-phase execution gate: plan -> execute -> adjudicate, with explicit user-authorized handoff.

设计原则：
1. **阶段推进只认用户明确授权。** 一个阶段做完必须 `checkpoint` 收尾并生成交接包；
   下一阶段可用用户原话在同一会话 `resume`（绑定当前唯一待接任务，不要求重输确认码），
   也可在新会话凭原确认文本或“任务号+目标阶段+正确确认码” `resume`。同会话不再因
   “未换会话”被压上限；legacy `approve` 仍保留旧路径并记 `same_session`。
2. 阶段推进只认状态机，不认“我觉得可以了”。缺授权、错误码、错任务/阶段、否定、
   疑问、引用示例、泛泛“继续”及已消费/不一致/阶段未完成一律拒绝且不改状态；
   确认文本随记录留痕。
3. 采集阶段只许记录观察，不许下判定：记录里出现判定字段或 PASS/FAIL 类枚举值时拒绝写入。
   这条把“采集方只负责点、填、读，不负责判定”落成机械约束，而不是口头约定。
4. 裁决阶段只许依据实际观察下判定：无证据引用、依据来源非 observed_*、
   或声明“由脚本补全页面行为”时拒绝。这是诚实性规则的机械投影。
5. 模型路由只作效率建议：模型类别/思考强度不强制填写，实际未知可留空；
   不阻断推进，也不压结论上限，只保留可见提示。本脚本不切换模型、不伪造实际模型。
6. 本闸门只约束阶段顺序、会话边界与记录合规，不产生“通过/不通过”业务结论；
   技术结论仍由 execution_ledger / adversarial_gate 计算并按最严取齐。

诚实边界：确认码落在状态文件里，能读到文件的智能体理论上可以自行填入。确认码防的是
“没看交接包就往下跑”和“同会话蒙混过关”，**不是**防有心伪造——那等同伪造哈希链，
属于故意欺骗，脚本无法在无签名密钥的前提下证明“这行字确实是人打的”。
"""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata


def _sibling(name):
    """按文件路径加载同目录脚本，不依赖 sys.path（CLI 与测试导入都能用）。"""
    try:
        return __import__(name)
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


# 修订分类契约的单一事实源：phase_gate 与 execution_ledger 共用，
# 两处各写一份必然漂移（判定口径不同 = 放行口径不同）。
_AMD = _sibling("amendment_class")
AMENDMENT_KINDS = tuple(_AMD.AMENDMENT_KINDS)

# 统一交付清单的单一事实源：交付角色表与 verify 口径只在 delivery_bundle 定义，
# 本模块只调用不重抄——两端各写一份角色名必然漂移（新增角色一侧漏判=交付缺口被盖住）。
_DELIVERY = _sibling("delivery_bundle")
DELIVERY_MANIFEST_SCHEMA = _DELIVERY.MANIFEST_SCHEMA
_ASYNC_QUERY = _sibling("async_query")
_OBSERVATION_REVIEW = _sibling("observation_review")
_FIELD_SIGNALS = _sibling("field_signals")
_ADJUDICATION_SEMANTICS = _sibling("adjudication_semantics")

SCHEMA = "phase-state/2"
MODES = ("gated", "autonomous")
DEFAULT_MODE = "gated"
PHASES = ("plan", "execute", "adjudicate")
NEXT_PHASE = {"plan": "execute", "execute": "adjudicate", "adjudicate": None}
PHASE_LABELS = {"plan": "规划与用例生成", "execute": "批量执行与状态采集",
                "adjudicate": "结果裁决与缺陷分类"}
# 结论上限的合法取值。三种都要认：对抗门禁可产出「不通过」；attack_coverage 与
# exploration 目前只产出「通过 / 待核实」，但把「不通过」拒之门外只会在上游改用时
# 报一句误导性的「缺字段」。
CEILINGS = ("通过", "待核实", "不通过")


def _strictest(left, right):
    """取更严的结论上限。通过 < 待核实 < 不通过。

    用于「不得把已算出的更严结论降级」：解除阻断（豁免/关闭/弱化调用补齐）
    只解除「对抗必选」这类阻断，不放松已成立的结论。
    """
    if left not in CEILINGS or right not in CEILINGS:
        raise ValueError(f"结论上限取值非法：{left!r} / {right!r}（需为 {list(CEILINGS)}）")
    return left if CEILINGS.index(left) >= CEILINGS.index(right) else right

# 交接产物：submit 时逐条要求真实存在（不认占位路径），plan 交棒给 execute 时
# 还必须凑齐三件——需求评审、用例集、对抗 plan。缺任何一件都说明规划阶段只是走
# 了个状态流转：曾经零产物 + 三个不存在的路径也能一路推进到执行阶段。
HANDOFF_REQUIRED_ARTIFACTS = {
    "execute": ("review", "cases", "adversarial"),
}
ARTIFACT_HINT = {
    "review": "需求评审结论 review-result.json",
    "cases": "用例资产 cases-*.json",
    "adversarial": "对抗计划 adversarial-plan.json（风险面 SURF / 判据 ORC / 探针义务 ADV）",
}

# 路由表：类别（class）是机械可核对项，model_hint 只是建议，不作判据。
ROUTING = {
    "plan": {"model_class": "strong-reasoning",
             "model_hint": "GPT-6.1-Sol medium",
             "rationale": "规划错误会在后续被放大：意图覆盖、风险分级、场景设计的质量由强推理模型承担"},
    "execute": {"model_class": "fast",
                "model_hint": "GLM-5.3-Flash high",
                "rationale": "点击/填写/读 DOM 是标准化动作，只采集不判定；高速低成本模型足以胜任"},
    "adjudicate": {"model_class": "strong-reasoning",
                   "model_hint": "GPT-6.1-Sol medium",
                   "rationale": "区分产品缺陷/环境故障/测试步骤问题需要强推理，且需严格执行诚实性规则"},
}

STATUSES = {"pending", "awaiting_approval", "approved", "in_progress", "done", "rejected"}

# 交接确认文本模板（新包）：跨会话原样粘回；同会话可直接用明确授权原话。
# 旧包没有 HANDOFF_AUTH_POLICY 标记，保留其原 confirm_text 与旧版 Markdown 以便读取校验。
HANDOFF_AUTH_POLICY = "explicit-auth/1"
HANDOFF_CONFIRM_TEMPLATE = "续跑「{task}」{phase}，确认码 {token}"
LEGACY_HANDOFF_CONFIRM_TEMPLATE = "续跑「{task}」{phase}，确认码 {token}，模型 {model_hint}（{model_class}）"
HANDOFF_FILE = "handoff-{phase}.md"
HANDOFF_JSON = "handoff-{phase}.json"
PHASE_ORDINALS = {"execute": ("2", "二"), "adjudicate": ("3", "三")}

# 采集阶段禁入的判定类键名（出现即视为越界判定）
# 采集阶段禁判定：同义字段必须一起禁，否则老实写 verdict 的被拦、写 status 的绕过。
# 实测过这个漏洞：verdict 触发 judgement_key，status 不触发，等于教人换个键名。
COLLECTION_FORBIDDEN_KEYS = (
    "verdict", "verdicts", "judgement", "judgment", "conclusion", "conclusions",
    "severity", "defect", "defects", "classification", "root_cause", "pass_fail",
    "status", "result", "results", "outcome", "assessment", "rating", "score",
)
# 现场怀疑的合法出口：结构化记下"哪可疑、依据是什么"，不冒充判定。
LEAD_FIELDS = {"suspicion", "basis", "where"}
COLLECTION_STATE_ALLOWED = {"collected", "blocked", "not_run", "skipped", "partial"}
JUDGEMENT_TOKENS = {"PASS", "FAIL", "通过", "不通过", "已通过", "判定通过", "判定失败"}
# 嵌套容器（observed/lead 值/before/after/action_sequence 等）内的裁决专属禁词
# （补充方案 3.2 明确列出的裁决字段定义）。**不含 status/result**：HTTP status、
# 查询结果集是采集阶段的可观测事实（如 observed.network[].status=500），必须放行——
# 拦截它们会把事实误判成裁决。顶层仍用全量 COLLECTION_FORBIDDEN_KEYS（status 在顶层
# 冒充判定通道已被 test_status_is_treated_like_verdict 锁定）。
NESTED_JUDGEMENT_KEYS = {
    "pass", "fail", "verdict", "verdicts", "judgement", "judgment",
    "conclusion", "conclusions", "severity", "defect", "defects",
    "classification", "root_cause", "pass_fail",
}

# 裁决阶段的合法观测依据
OBSERVATION_BASES = {
    "observed_ui", "observed_dom", "observed_network", "observed_console",
    "observed_screenshot", "observed_api_response",
}
# 禁止的依据来源（推断、脚本补全、伪造）
FORBIDDEN_SOURCES = {"assumed", "inferred_from_design", "script_inferred", "fabricated",
                     "script_completed", "expected_only"}
CLASSIFICATIONS = {"product_defect", "environment_failure", "test_step_error",
                   "requirement_issue", "not_a_defect"}

# 智能体身份不得充当放行人：自授放行等于把人工闸门变成自动放行
AGENT_IDENTITIES = {"agent", "assistant", "bot", "system", "ai", "expert", "executor",
                    "砺衡", "助手", "智能体"}


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _entry_hash(prev, payload):
    return hashlib.sha256((prev + _canonical(payload)).encode("utf-8")).hexdigest()


def _last_hash(state):
    history = state.get("history") or []
    return history[-1]["hash"] if history else ""


def _state_digest(state):
    body = {"phases": state["phases"], "amendments": state["amendments"],
            "sessions": state.get("sessions") or [],
            "active_session": state.get("active_session"),
            "awaiting_session_for": state.get("awaiting_session_for"),
            "history_tail": _last_hash(state)}
    # 新状态文件带 mode：纳入摘要，手工把 gated 改成 autonomous 会被 verify_chain 检出。
    # 旧状态文件没有该字段时不加键，保持既有摘要不变（兼容旧夹具）。
    if "mode" in state:
        body["mode"] = state["mode"]
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def verify_chain(state):
    """校验历史哈希链与状态摘要：手工改写能被检出，而不是被默默接受。"""
    prev = ""
    for index, entry in enumerate(state.get("history") or []):
        payload = {key: entry.get(key) for key in ("at", "action", "phase", "detail")}
        if entry.get("seq") != index or entry.get("prev", "") != prev:
            return False, f"history[{index}] 链断裂：seq/prev 不匹配"
        if entry.get("hash") != _entry_hash(prev, payload):
            return False, f"history[{index}] 内容与哈希不符"
        prev = entry["hash"]
    digest = state.get("digest")
    if not isinstance(digest, str) or not digest:
        # 删除 digest 不能让被改过的 phases/amendments 回到“旧格式兼容”。
        # 正常状态由 init/save 写入 digest；极旧手工文件须重建并重新放行，
        # 不能由程序补算摘要后继承其中的批准状态。
        return False, "缺少状态摘要：无法证明 phases/amendments/批准记录未被改写；" \
                      "须重建阶段状态并重新放行"
    if digest != _state_digest(state):
        return False, "状态摘要不符：phases/amendments 疑被手工改写，放行记录不可信"
    return True, ""


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _phase(phase):
    if phase not in PHASES:
        raise ValueError(f"unknown phase: {phase} (expected one of {list(PHASES)})")
    return phase


def _mode(mode):
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode!r} (expected one of {list(MODES)})")
    return mode


def is_autonomous(state):
    """当前阶段状态是否处于自主模式。

    旧状态文件没有 mode 字段，按 gated 处理——默认行为一行不变。
    """
    return (state or {}).get("mode", DEFAULT_MODE) == "autonomous"



def _require_session(state, session=None):
    """会话归属校验：状态同一时刻只由一个会话持有。

    换会话续跑的唯一入口是 resume；其它命令拿着别的会话标识来操作一律拒绝，
    避免两个会话交替改同一份状态。
    """
    active = state.get("active_session")
    if not active:
        raise ValueError("阶段状态未绑定会话：无法操作")
    given = _text(session, "session") if session else active
    if given != active:
        raise ValueError(f"阶段状态由会话 {active} 持有，{given} 无权操作；"
                         "跨会话续跑须在新会话执行 resume，不得直接改状态")
    return given


def _session_record(state, session):
    for item in state.get("sessions") or []:
        if item.get("id") == session:
            return item
    return None


def _record(state, action, phase=None, detail=None):
    payload = {"at": _now(), "action": action, "phase": phase, "detail": detail or {}}
    prev = _last_hash(state)
    state["history"].append(dict(payload, seq=len(state["history"]), prev=prev,
                                 hash=_entry_hash(prev, payload)))
    state["updated_at"] = payload["at"]


def new_state(task, session="SESS-1", model_class=None, model_name=None,
              mode=DEFAULT_MODE):
    task = _text(task, "task")
    session = _text(session, "session")
    mode = _mode(mode)
    return {
        "schema": SCHEMA,
        "task": task,
        "mode": mode,
        "created_at": _now(),
        "updated_at": _now(),
        "active_session": session,
        "awaiting_session_for": None,
        "sessions": [{"id": session, "opened_at": _now(),
                      "model_class": (model_class.lower() if isinstance(model_class, str) else None),
                      "model_name": (model_name.strip() if isinstance(model_name, str) and model_name.strip() else None),
                      "closed_at": None, "phases": []}],
        "phases": {
            phase: {"status": "pending", "artifacts": [], "routing": None,
                    "submitted_at": None, "approval": None, "started_at": None,
                    "completed_at": None, "rejections": [], "handoff": None,
                    "session": None}
            for phase in PHASES
        },
        "amendments": [],
        "history": [],
    }


def init_state(path, task, session="SESS-1", model_class=None, model_name=None, note=None,
               mode=DEFAULT_MODE):
    """建立阶段状态机。用户下达测试任务即视为放行第一阶段（规划）。

    mode=gated（默认）保持「每阶段换会话」的既有行为；mode=autonomous 让只读任务
    可以在单会话里跑完（submit 即放行，不要求 checkpoint / 新会话 / 确认码 / resume）。
    放行记录如实标注 executor + verified=false——自主模式是执行方自记，不是人工核验。
    """
    path = Path(path)
    if path.exists():
        raise ValueError(f"phase state already exists: {path}")
    if not path.parent.is_dir():
        raise ValueError("phase state parent directory must already exist")
    mode = _mode(mode)
    state = new_state(task, session, model_class, model_name, mode=mode)
    _record(state, "init", None, {"task": task, "session": state["active_session"],
                                  "model_class": model_class, "model_name": model_name,
                                  "mode": mode})
    # 规划阶段无需再单独申请：用户给出测试任务本身就是放行。
    # init 不是用户亲手执行的操作（脚本由执行方调用），故 by 记 executor 并标
    # verified=false；不新增人工确认硬拦，只保证记录不冒充人工放行。
    entry = state["phases"]["plan"]
    entry["approval"] = {"by": "executor", "verified": False, "via": "task_start",
                         "mode": "task_start", "at": _now(),
                         "note": (note.strip() if isinstance(note, str) and note.strip()
                                  else "用户下达测试任务，视为放行规划阶段（由执行方记录，未经人工核验）")}
    entry["status"] = "approved"
    entry["session"] = state["active_session"]
    _record(state, "approve", "plan", entry["approval"])
    save(path, state)
    return state



def load(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"phase state not found: {path}")
    state = json.loads(path.read_text(encoding="utf-8-sig"))
    if state.get("schema") != SCHEMA:
        raise ValueError(f"unsupported phase state schema: {state.get('schema')}")
    for phase in PHASES:
        if phase not in (state.get("phases") or {}):
            raise ValueError(f"phase state missing phase: {phase}")
    state.setdefault("amendments", [])
    state.setdefault("history", [])
    state.setdefault("sessions", [])
    state.setdefault("awaiting_session_for", None)
    if not state.get("active_session"):
        raise ValueError("phase state missing active_session：无法判定当前会话，须重建阶段状态")
    ok, why = verify_chain(state)
    if not ok:
        raise ValueError(f"阶段状态不可信：{why}；须由用户重新放行，不得沿用被改写的记录")
    # 旧状态文件没有 mode：校验完哈希链后再补默认值，避免把新字段算进旧摘要。
    state.setdefault("mode", DEFAULT_MODE)
    _mode(state["mode"])
    return state


def _atomic_text(path, text):
    import os
    import tempfile
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def save(path, state):
    state["digest"] = _state_digest(state)
    _atomic_text(path, json.dumps(state, ensure_ascii=False, indent=2) + '\n')


def _entry(state, phase):
    _phase(phase)
    return state["phases"][phase]


def _prior_done(state, phase):
    """前一阶段是否已 done（plan 无前置）。"""
    index = PHASES.index(phase)
    if index == 0:
        return True, None
    prior = PHASES[index - 1]
    if state["phases"][prior]["status"] != "done":
        return False, f"前一阶段 {prior}（{PHASE_LABELS[prior]}）未完成：当前状态 {state['phases'][prior]['status']}"
    return True, None


def _question_id(row, index):
    if not isinstance(row, dict):
        return f"index-{index}"
    return str(row.get("issue_id") or row.get("id") or f"index-{index}").strip()


def _question_resolution(row):
    """返回 (terminal, explicitly_open, resolved, conflict)，与 gap_view 同口径。"""
    if not isinstance(row, dict):
        return False, True, False, True
    status = str(row.get("status") or "").strip().lower()
    terminal = status in {"resolved", "closed", "confirmed", "answered", "done"}
    explicitly_open = row.get("unresolved") is True or status in {
        "blocking", "pending", "open", "unresolved"}
    resolved = ((row.get("unresolved") is False or terminal)
                and not explicitly_open)
    conflict = ((terminal and row.get("unresolved") is True)
                or (row.get("unresolved") is False
                    and status in {"blocking", "pending", "open", "unresolved"}))
    return terminal, explicitly_open, resolved, conflict


def _norm_source(value):
    """来源路径归一化：批准记录与产物路径都用同一口径比较。"""
    try:
        return str(Path(str(value)).resolve()).lower()
    except (OSError, ValueError):
        return str(value or "").strip().lower()


def _approved_question_ids(state):
    """已批准题号 → 限定来源集合；值为 None 表示批准时未限定来源。

    批准记录可用 source/source_path/sources/source_paths/artifact/artifacts
    限定该批准只对哪些评审产物生效。题号本身可能在不同评审文件里重复出现
    （各自指向不同问题），未限定来源的批准不能跨文件一并解除——由
    `_collect_open_questions` 按出现文件数识歧义。
    """
    approved = {}
    for amendment in state.get("amendments") or []:
        if not isinstance(amendment, dict) or not _AMD.explicit_approval(amendment):
            continue
        if _AMD.is_blocking(amendment):
            continue
        approval = amendment.get("approval")
        approver = amendment.get("approved_by")
        if isinstance(approval, dict):
            approver = approver or approval.get("by") or approval.get("approved_by")
        approver = str(approver or "").strip()
        if not approver or approver.lower() in AGENT_IDENTITIES:
            continue
        sources = []
        for key in ("sources", "source_paths", "artifacts",
                    "source", "source_path", "artifact"):
            value = amendment.get(key)
            if isinstance(value, str) and value.strip():
                sources.append(value.strip())
            elif isinstance(value, (list, tuple)):
                sources.extend(str(item).strip() for item in value
                               if isinstance(item, (str, int)) and str(item).strip())
        for key in ("open_question_ids", "question_ids", "issue_ids"):
            for qid in amendment.get(key) or []:
                if not (isinstance(qid, (str, int)) and str(qid).strip()):
                    continue
                qid = str(qid).strip()
                if not sources:
                    approved[qid] = None  # 未限定来源：全量，歧义时收紧
                elif qid not in approved:
                    approved[qid] = {_norm_source(item) for item in sources}
                elif approved[qid] is not None:
                    approved[qid].update(_norm_source(item) for item in sources)
    return approved


def _question_file_owners(paths):
    """预扫描题号在各评审文件中的出现情况（cases 为派生物，不参与歧义计数）。"""
    owners = {}
    for path in paths:
        if not path:
            continue
        name = Path(path).name.lower()
        if "cases" in name or "review" not in name:
            continue
        file_path = Path(path)
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        groups = [payload[key] for key in ("blocking", "pending")
                  if payload.get(key) is not None]
        if payload.get("open_questions") is not None:
            groups.append(payload["open_questions"])
        for rows in groups:
            if not isinstance(rows, list):
                continue
            for index, row in enumerate(rows):
                owners.setdefault(_question_id(row, index), set()).add(
                    _norm_source(file_path))
    return owners


def _approval_covers(qid, path, approved, owners):
    """该题号在本文件的批准是否成立 → (covered, ambiguous)。"""
    if qid not in approved:
        return False, False
    sources = approved[qid]
    review_owners = owners.get(qid) or set()
    if sources is None:
        # 未限定来源：题号出现在多份评审文件时视为歧义，不解除、只披露。
        if len(review_owners) >= 2:
            return False, True
        return True, False
    if _norm_source(path) in sources:
        return True, False
    # cases 是评审的派生物：题号只出现在一份已批准评审文件时，允许同步解除。
    if "cases" in Path(path).name.lower() and len(review_owners) == 1 \
            and review_owners <= sources:
        return True, False
    return False, False


def _collect_open_questions(paths, approved_ids=None):
    """读取评审/用例中的未决项。

    返回 blocking/pending/errors/checked/ambiguous_approvals。paths 为已登记的真实
    产物；文件不可读不能被当成“没有问题”。只有显式 blocking 或 open_questions 中的
    blocking 状态进入 blocking；普通 pending 仅 warning。批准修订只能按显式题号解除，
    且题号在多份评审文件中重复时必须限定来源，否则按歧义披露、不解除。
    """
    approved_ids = approved_ids or {}
    owners = _question_file_owners(paths)
    blocking, pending, errors, ambiguous = [], [], [], []
    checked = 0
    for path in paths:
        if not path:
            continue
        file_path = Path(path)
        if not file_path.is_file():
            errors.append(f"未决问题来源不存在：{path}")
            continue
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            errors.append(f"未决问题来源不可读：{path}（{type(exc).__name__}）")
            continue
        if not isinstance(payload, dict):
            errors.append(f"未决问题来源必须为 JSON 对象：{path}")
            continue
        checked += 1
        groups = []
        for severity in ("blocking", "pending"):
            rows = payload.get(severity)
            if rows is not None:
                groups.append((severity, rows))
        if payload.get("open_questions") is not None:
            groups.append(("open_questions", payload["open_questions"]))
        for group, rows in groups:
            if not isinstance(rows, list):
                errors.append(f"{Path(path).name} 的 {group} 必须为数组")
                continue
            seen = set()
            for index, row in enumerate(rows):
                qid = _question_id(row, index)
                _, _, resolved, conflict = _question_resolution(row)
                if resolved and not conflict:
                    continue
                covered, is_ambiguous = _approval_covers(
                    qid, path, approved_ids, owners)
                if covered and not conflict:
                    continue
                if is_ambiguous:
                    ambiguous.append({
                        "id": qid, "source": str(path),
                        "files": sorted(owners.get(qid) or [])})
                status = str(row.get("status") or "").strip().lower() if isinstance(row, dict) else ""
                is_blocking = (group == "blocking" or status == "blocking"
                               or (isinstance(row, dict) and row.get("blocking") is True))
                item = {"id": qid, "source": str(path), "group": group,
                        "question": (str(row.get("question") or row.get("description") or "")
                                     if isinstance(row, dict) else ""),
                        "resolution_conflict": conflict}
                # 同一来源同一题号重复出现时，任一条仍阻断则整体不解除。
                target = blocking if is_blocking else pending
                if qid in seen and any(x["id"] == qid for x in target):
                    continue
                seen.add(qid)
                target.append(item)
    return {"blocking": blocking, "pending": pending, "errors": errors,
            "checked": checked, "ambiguous_approvals": ambiguous}


def _handoff_artifact_paths(state, phase="plan"):
    entry = state.get("phases", {}).get(phase, {})
    return [str(path) for path in entry.get("artifacts") or []]


def check_open_questions(state):
    """复核本轮交接已检查过的 plan 产物；旧状态不追溯新增阻断。"""
    execute_entry = state.get("phases", {}).get("execute", {})
    marker = execute_entry.get("open_questions") or {}
    paths = _handoff_artifact_paths(state, "execute")
    if marker.get("policy") != "blocking_v1" or not paths:
        return {"policy": "not_registered", "blocking": [], "pending": [],
                "errors": [], "checked": 0}
    result = _collect_open_questions(_question_source_paths(paths),
                                     _approved_question_ids(state))
    result["policy"] = "blocking_v1"
    return result


def _question_source_paths(paths):
    """只读需求评审与用例产物；不把对抗计划中的同名字段当需求未决项。"""
    return [path for path in paths
            if any(role in Path(path).name.lower() for role in ("review", "cases"))]


def _require_no_unresolved_blocking(state, artifacts):
    result = _collect_open_questions(_question_source_paths(artifacts),
                                     _approved_question_ids(state))
    if result["errors"]:
        raise ValueError("无法核实需求未决项，拒绝进入执行：" + "；".join(result["errors"]))
    if result["blocking"]:
        ids = "、".join(item["id"] for item in result["blocking"][:12])
        hint = ""
        ambiguous = result.get("ambiguous_approvals") or []
        if ambiguous:
            names = "、".join(sorted({item["id"] for item in ambiguous})[:12])
            hint = (f"；题号 {names} 的批准未限定来源，且该题号在多份评审文件中重复出现，"
                    "按歧义不予解除——请在批准记录里用 source/source_path 指定来源文件")
        raise ValueError(
            f"存在未处置的 blocking 需求问题（{ids}），不能进入执行："
            "请先在评审/cases 中回答并标记 resolved，或由非 Agent 批准带 "
            "open_question_ids/issue_ids 的范围变更/延期修订；普通 pending 不阻断交接" + hint)
    return result


def submit(state, phase, artifacts=None, model_class=None, model_name=None, note=None,
           session=None, inventory=None):
    """申请放行某阶段（由**上一阶段所在会话**在 checkpoint 前调用）。

    inventory：可选，`scripts/input_inventory.py` 的输出路径。登记后 check_verdict
    才能核对「手里有材料却没消费」（unconsumed_input）与「声明不用却没理由」；
    不传则该维度只在 warnings 披露，不参与压档。
    """
    _require_session(state, session)
    entry = _entry(state, phase)
    if entry["status"] not in {"pending", "rejected"}:
        raise ValueError(f"phase {phase} cannot be submitted from status {entry['status']}")
    ok, why = _prior_done(state, phase)
    auto_closed_prior = None
    if not ok and is_autonomous(state) and phase == "execute" \
            and state["phases"]["plan"]["status"] == "approved":
        # 自主模式的单会话便利：init 后 plan 仅处于 approved（从未 start），
        # 直接 submit execute 时把 plan 记为 done。这不是跳过产物检查——三件交接
        # 产物仍在本函数后面逐件校验；只是省掉一次形式化的 start/complete。
        # 只在 plan 从未开始（approved）时生效：in_progress 必须先 complete，
        # 否则会绕过 execute 收尾的采集/攻击覆盖检查（那些检查挂在 complete 上）。
        auto_closed_prior = "plan"
        ok = True
    if not ok:
        raise ValueError(why)
    artifacts = artifacts or []
    for item in artifacts:
        _text(item, "artifact")
        path = Path(item)
        if not path.is_absolute() or not path.is_file():
            raise ValueError(f"交接产物不存在或不是绝对路径：{item}"
                             "（只认真实文件，占位路径不算做过）")
    required = HANDOFF_REQUIRED_ARTIFACTS.get(phase) or ()
    if required:
        names = [Path(a).name.lower() for a in artifacts]
        missing = [key for key in required
                   if not any(key in name for name in names)]
        if missing:
            detail = "、".join(f"{key}（{ARTIFACT_HINT[key]}）" for key in missing)
            raise ValueError(f"阶段 {phase} 的交接产物缺 {detail}："
                             "规划阶段的状态流转不能代替评审/用例/对抗 plan 三件产物")
    if phase == "execute":
        question_check = _require_no_unresolved_blocking(state, artifacts or [])
        entry["open_questions"] = {
            "policy": "blocking_v1", "checked_at": _now(),
            "checked_files": [str(path) for path in artifacts or []],
            "blocking_count": len(question_check["blocking"]),
            "pending_count": len(question_check["pending"]),
            "errors": question_check["errors"],
        }
    if auto_closed_prior:
        prior_entry = state["phases"][auto_closed_prior]
        prior_entry["status"] = "done"
        prior_entry["completed_at"] = prior_entry.get("completed_at") or _now()
        _record(state, "complete", auto_closed_prior,
                {"session": state.get("active_session"), "auto": True,
                 "basis": f"autonomous: submit {phase} 前未单独 complete {auto_closed_prior}"})
    entry["artifacts"] = artifacts
    # v1.50 输入盘点：传入则校验结构并登记 gaps；不传只留痕（旧批次零扰动）。
    # 压档不在这里做——check_verdict 依 unconsumed_input 压上限。
    if inventory is not None:
        path = Path(inventory)
        if not path.is_absolute() or not path.is_file():
            raise ValueError(f"输入盘点不存在或不是绝对路径：{inventory}")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or data.get("schema") != "input-inventory/1":
            raise ValueError("输入盘点必须是 input-inventory/1 结构（用 scripts/input_inventory.py 生成）")
        gaps = data.get("gaps")
        if not isinstance(gaps, list) or any(not isinstance(g, dict) for g in gaps):
            raise ValueError("输入盘点 gaps 必须为对象数组")
        entry["inventory"] = {"state": "provided", "path": str(path.resolve()),
                              "at": _now(), "gaps": gaps,
                              "summary": data.get("summary") or {}}
    else:
        entry["inventory"] = {"state": "not_provided", "path": None, "at": _now(),
                              "gaps": [], "summary": {}}
    entry["submitted_at"] = _now()
    entry["routing"] = {
        "declared_class": (_text(model_class, "model_class").lower() if model_class else None),
        "declared_model": model_name.strip() if isinstance(model_name, str) and model_name.strip() else None,
        "expected_class": ROUTING[phase]["model_class"],
        "model_hint": ROUTING[phase]["model_hint"],
        "ack": None,
    }
    _record(state, "submit", phase, {"artifacts": artifacts,
                                     "declared_class": entry["routing"]["declared_class"],
                                     "declared_model": entry["routing"]["declared_model"],
                                     "note": note,
                                     "session": state.get("active_session")})
    if is_autonomous(state):
        # 自主模式：submit 即放行，不要求 checkpoint / 新会话 / 确认码 / resume。
        # 记录如实标 executor + verified=false——这是执行方自记，不是人工核验；
        # 不新增人工确认硬拦，采集禁判定与裁决诚实性检查仍由 complete/check-verdict 执行。
        approval = {"by": "executor", "verified": False, "via": "autonomous",
                    "mode": "autonomous", "at": _now(),
                    "session": state.get("active_session"),
                    "note": (note.strip() if isinstance(note, str) and note.strip()
                             else "自主模式：由执行方自行放行（未经人工核验）")}
        entry["approval"] = approval
        entry["status"] = "approved"
        _record(state, "approve", phase, approval)
    else:
        entry["status"] = "awaiting_approval"
    return state


def _approver(by):
    """放行人校验：必须是人工身份，智能体不得自授放行。"""
    name = _text(by, "by")
    if name.lower() in AGENT_IDENTITIES:
        raise ValueError(f"放行人不得为智能体身份 {name!r}：阶段放行必须由用户确认，"
                         "自授放行等同于取消人工闸门")
    return name


def approve(state, phase, by, note, session=None):
    """同会话放行（兼容路径，**不是推荐流程**）。

    推荐流程是 checkpoint → 结束会话 → 新会话 resume。同会话放行会记
    mode=same_session，check_verdict 与台账一律把结论上限压“待核实”——
    因为同一会话内放行既无法换模型，也失去了“人真正看过交接包”的独立性。
    """
    _require_session(state, session)
    entry = _entry(state, phase)
    if entry["status"] != "awaiting_approval":
        raise ValueError(f"phase {phase} is not awaiting approval (status={entry['status']})")
    ok, why = _prior_done(state, phase)
    if not ok:
        raise ValueError(why)
    approval = {"by": _approver(by), "at": _now(), "note": _text(note, "note"),
                "via": "same_session", "mode": "same_session",
                "session": state.get("active_session")}
    entry["approval"] = approval
    entry["status"] = "approved"
    _record(state, "approve", phase, approval)
    return state


def reject(state, phase, by, reason, session=None):
    """驳回阶段。允许在交接点由**新会话**直接驳回（用户不满意交接产物）。"""
    entry = _entry(state, phase)
    session = _text(session, "session") if session else state.get("active_session")
    active = state.get("active_session")
    at_handoff = state.get("awaiting_session_for") == phase
    if session != active:
        if not at_handoff:
            raise ValueError(f"阶段状态由会话 {active} 持有，{session} 无权驳回；"
                             "跨会话只有在交接点（checkpoint 之后、resume 之前）才可驳回")
        handoff_session = (entry.get("handoff") or {}).get("session")
        if session == handoff_session:
            raise ValueError("驳回会话与交接会话相同：交接点驳回须在新会话进行")
        if _session_record(state, session):
            raise ValueError(f"会话 {session} 已使用过：不得重复使用会话标识")
    if entry["status"] != "awaiting_approval" and not at_handoff:
        raise ValueError(f"phase {phase} 不可驳回（status={entry['status']}）")
    record = {"by": _text(by, "by"), "at": _now(), "reason": _text(reason, "reason"),
              "session": session}
    entry["rejections"].append(record)
    entry["status"] = "rejected"
    entry["handoff"] = None
    entry["approval"] = None
    state["awaiting_session_for"] = None
    if session != active:
        state["sessions"].append({"id": session, "opened_at": _now(), "model_class": None,
                                  "model_name": None, "closed_at": None, "phases": []})
        state["active_session"] = session
    _record(state, "reject", phase, record)
    return state


def start(state, phase, session=None):
    """开始阶段：必须已获放行，且前一阶段已 done；须在放行所在会话内开始。"""
    session = _require_session(state, session)
    entry = _entry(state, phase)
    if entry["status"] != "approved":
        raise ValueError(f"phase {phase} not approved for start (status={entry['status']})；"
                         "阶段推进须用户显式放行，不得自行开始")
    ok, why = _prior_done(state, phase)
    if not ok:
        raise ValueError(why)
    approval = entry.get("approval") or {}
    if approval.get("mode") == "cross_session" and approval.get("to_session") != session:
        raise ValueError(f"阶段 {phase} 的放行发生在新会话 {approval.get('to_session')}，"
                         f"当前会话 {session} 不得开始；跨会话须由放行会话自己执行")
    pending = _pending_scope_changes(state)
    if pending:
        raise ValueError("存在未批准的范围变更修订申请："
                         + "、".join(a["id"] for a in pending)
                         + "（先批后动；只读观察不阻断）")
    if entry.get("routing") is None:
        session_record = _session_record(state, session) or {}
        entry["routing"] = {
            "declared_class": session_record.get("model_class"),
            "declared_model": session_record.get("model_name"),
            "expected_class": ROUTING[phase]["model_class"],
            "model_hint": ROUTING[phase]["model_hint"],
            "ack": None,
        }
    entry["status"] = "in_progress"
    entry["started_at"] = _now()
    entry["session"] = session
    _record(state, "start", phase, {"session": session})
    return state


def _read_json_arg(path):
    """读取 CLI 上的 JSON 文件参数；未提供时返回 None。"""
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _read_json_file(path, label):
    """读取须登记的 JSON 产物；文件不存在或不是绝对路径时直接拒绝。"""
    text = _text(path, label)
    target = Path(text)
    if not target.is_absolute() or not target.is_file():
        raise ValueError(f"{label} 产物不存在或不是绝对路径：{text}"
                         "（只认真实文件，占位路径不算已登记）")
    return json.loads(target.read_text(encoding="utf-8-sig"))


def _read_exploration_arg(path, multi=False):
    """读取单份探索清单参数。

    兼容两种输入：exploration_state.summarize() 的**整份报告**（自动取 gate 字段），
    以及直接传 gate 摘要本身。上游换用哪种都不必改命令。multi=True 时额外接受
    JSON 数组（每份可以是整份报告或 gate 摘要，外层 source/label 透传进 sources），
    用于跨域场景的多份分域清单——被测对象域与独立核验域各有自己的 target_url，
    无法用单份清单表达。CLI 建议改用 _read_exploration_args（--exploration 可重复），
    免去手工拼合并文件。
    """
    raw = _read_json_arg(path)
    if isinstance(raw, list):
        if not multi:
            raise ValueError(
                "探索清单参数是 JSON 数组：多份分域清单请在 CLI 上重复 --exploration"
                "（每份一个文件/路径），或确认这是数组后再走多份路径；"
                "单份 gate 应是 JSON 对象而非数组")
        values = []
        for index, item in enumerate(raw):
            label = None
            if isinstance(item, dict) and "gate" in item:
                label = item.get("source") or item.get("label")
                item = item["gate"]
            if label is not None and isinstance(item, dict):
                item = dict(item, _source_label=str(label))
            if item is None or item == {}:
                raise ValueError(
                    f"exploration gate 数组第 {index + 1} 项为空/None："
                    "未生成的清单不要占位混入数组（会静默丢诊断），"
                    "只登记实际存在的清单")
            if isinstance(item, dict) and "gate" in item:
                raise ValueError(
                    f"exploration gate 数组第 {index + 1} 项仍带外层包装（gate 字段）："
                    "嵌套包装不受支持，请展平后重试")
            values.append(item)
        return values
    if isinstance(raw, dict) and "gate" in raw:
        gate = raw["gate"]
        if gate is None or gate == {}:
            # 与数组混入 None 同一口径：显式报错，不静默降级成"未提供"——
            # 否则用户以为登记了清单，实际登记成 missing，只在 ceiling 上体现。
            raise ValueError("探索清单文件的 gate 字段为空/None：未生成的清单不要登记；"
                             "单个文件请传 summarize 输出的 gate 摘要或完整报告")
        label = raw.get("source") or raw.get("label")
        if label is not None and isinstance(gate, dict):
            gate = dict(gate, _source_label=str(label))
        return gate
    return raw


def _read_exploration_args(paths):
    """读取一个或多个探索清单路径（--exploration action='append' 的结果）。

    每个路径先按 _read_exploration_arg 读取（数组展开、source 标签透传），
    多路径结果合并为一份有序列表。只传一个非数组路径时返回单份 gate，
    保持既有登记形状不变。
    """
    if not paths:
        return None
    values = []
    for path in paths:
        result = _read_exploration_arg(path, multi=True)
        if isinstance(result, list):
            values.extend(result)
        else:
            values.append(result)
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return values


def _exploration_check(gate):
    """探索清单检查入口：单份 gate 走既有判定，多份逐份判定后合并。

    跨域场景（Agent 在 A 域、独立核验页在 B 域）无法用一份同源清单表达，按域拆成
    多份后必须一起登记。合并口径：取最严 ceiling、合并缺口、任何一份缺控件遍历都
    算整体缺——绝不因为"其中一份通过"就解锁验收。每份来源原样带出供追溯。
    """
    if isinstance(gate, list):
        if not gate:
            raise ValueError("exploration gate 数组不能为空")
        for index, item in enumerate(gate):
            if item is None or item == {}:
                raise ValueError(
                    f"exploration gate 数组第 {index + 1} 项为空/None："
                    "未生成的清单不要占位混入数组（会静默丢诊断），只登记实际存在的清单")
            if isinstance(item, dict) and "gate" in item:
                raise ValueError(
                    f"exploration gate 数组第 {index + 1} 项仍带外层包装（gate 字段）："
                    "嵌套包装不受支持，请展平后重试")
        labels = [item.get("_source_label") if isinstance(item, dict) else None for item in gate]
        checked = [_exploration_check_one(
            {k: v for k, v in item.items() if k != "_source_label"} if isinstance(item, dict) else item)
            for item in gate]
        ceiling = "通过"
        for item in checked:
            ceiling = _strictest(ceiling, item["ceiling"])
        gaps, sources = [], []
        # mandatory_attributes 逐键合并取最严：任一份对某属性未闭合，合并后仍视为未闭合；
        # 两份都已闭合但取值不一致时取 covered（not_applicable 是豁免，covered 是已测，取严）。
        # 多个"未闭合"取值之间不定义先后（blocked/unresolved 都算未闭合），合并值取先遇到的
        # 未闭合态即可——判定不受影响，因为每份的未闭合项都已逐份列入 gaps。
        closed = ("covered", "not_applicable")
        merged_attrs = {}
        for item in checked:
            for key, val in (item.get("mandatory_attributes") or {}).items():
                existing = merged_attrs.get(key)
                if existing is None:
                    merged_attrs[key] = val
                elif existing in closed and val not in closed:
                    merged_attrs[key] = val
                elif existing in closed and val == "covered":
                    merged_attrs[key] = "covered"
        for index, item in enumerate(checked):
            label = labels[index]
            tag = f"[{index + 1}{':' + label if label else ''}]"
            for gap in item["gaps"]:
                gaps.append(f"{tag} {gap}")
            source = {"index": index + 1, "ceiling": item["ceiling"],
                      "gaps": item["gaps"], "message": item.get("message")}
            if label:
                source["source"] = label
            sources.append(source)
        if ceiling != "通过" and not gaps:
            gaps.append("多份探索清单均未给出可核对缺口")
        return {"state": "provided", "ceiling": ceiling,
                "traversal_recorded": all(item["traversal_recorded"] for item in checked),
                "mandatory_attributes": merged_attrs, "gaps": gaps,
                # 合并后的严格字段：任一份是 1.1 即按 1.1 看待，缺口逐项合并
                "input_schema_version": "1.1" if any(item.get("input_schema_version") == "1.1"
                                                     for item in checked) else "1.0",
                "measurement_gaps": [x for item in checked for x in item.get("measurement_gaps") or []],
                "keyboard_recorded": all(bool(item.get("keyboard_recorded")) for item in checked),
                "signal_probe": {"missing": [f"[{i + 1}] {u}" for i, item in enumerate(checked)
                                             for u in (item.get("signal_probe") or {}).get("missing") or []],
                                 "page_units": sum((item.get("signal_probe") or {}).get("page_units", 0)
                                                   for item in checked),
                                 "merged": True},
                "message": "多份分域探索清单合并判定：" + "；".join(
                    f"[{i + 1}{':' + labels[i] if labels[i] else ''}]{item['ceiling']}"
                    for i, item in enumerate(checked)),
                "reasons": [] if ceiling == "通过" else
                           [f"多份探索清单不达标（{ceiling}）：{'；'.join(gaps)}"],
                "sources": sources}

    return _exploration_check_one(gate)


def _exploration_check_one(gate):
    """执行阶段收尾时的探索清单检查（scripts/exploration_state.py 的 gate 摘要）。

    存在目的：SKILL 与 exploration-runtime.md 把「从未生成 exploration.json 的批次不得
    给出已测类结论」写成硬前置，但此前 phase_gate 里 grep 不到 exploration 字样——
    规则写在文档、强制落在脚本，两者没接上就等于只有文档。实测代价：一轮完整验收
    从未生成清单，complete/submit/checkpoint 三步全过、零告警，missing_views /
    mandatory_attributes / EXP-TRAV- 三项从未被核对，报告里却用了「已实测」的措辞。

    兼容策略：不提供 gate 时**只告警不拒绝**（存量批次与既有调用方不受破坏），但把
    ceiling 记为「待核实」并写明缺口，使"没做"与"做了且通过"在结论上可区分。
    """
    if gate is None:
        return {"state": "missing", "ceiling": "待核实", "traversal_recorded": False,
                "gaps": [], "reasons": ["execute 阶段收尾未提供探索清单 gate 结论："
                                        "missing_views / mandatory_attributes / EXP-TRAV- "
                                        "未经机械检查，已测类结论上限压待核实"]}
    if not isinstance(gate, dict):
        raise ValueError("exploration gate 必须为对象（exploration_state.summarize() 的 gate 字段）")
    if not gate:
        raise ValueError("exploration gate 为空对象：未生成清单不要登记，"
                         "单个文件请传 summarize 输出的 gate 摘要或完整报告")
    ceiling = gate.get("verdict_ceiling")
    if ceiling is None and "verdict_ceiling" not in gate \
            and "schema_version" in gate and "items" in gate:
        # 原始清单形态（schema_version/context/items，无 gate 结论）被直接当成 gate
        # 登记——不给出笼统的 verdict_ceiling 报错，指明先跑 summarize。
        raise ValueError("传入的是原始探索清单（schema_version/items 形态），尚未生成 gate 结论："
                         "请先运行 exploration_state.py summarize 生成 gate 摘要，"
                         "或直接传 summarize 的完整报告（自动取 gate 字段）")
    # 与 _attack_check 保持同一口径：verdict_ceiling 有三种合法取值。exploration_state
    # 目前只产出 通过/待核实（FAIL 项也走待核实），但只收两种取值会在上游改用「不通过」
    # 时报一句误导性的「缺 verdict_ceiling」——字段其实在，是取值不在白名单。
    if ceiling not in CEILINGS:
        raise ValueError(f"exploration gate 的 verdict_ceiling 非法（需为 {list(CEILINGS)}），"
                         f"got {ceiling!r}")
    gaps = []
    if gate.get("ready_pending"):
        gaps.append(f"ready_pending={gate['ready_pending']}")
    if gate.get("missing_views"):
        gaps.append("missing_views=" + ",".join(gate["missing_views"]))
    if gate.get("thin_views"):
        gaps.append("thin_views=" + ",".join(gate["thin_views"]))
    if gate.get("failed_items"):
        gaps.append("failed_items=" + ",".join(str(x) for x in gate["failed_items"]))
    if not gate.get("traversal_recorded"):
        gaps.append("未记录 EXP-TRAV- 控件遍历条目")
    unresolved = [k for k, v in (gate.get("mandatory_attributes") or {}).items()
                  if v not in ("covered", "not_applicable")]
    if unresolved:
        gaps.append("mandatory_attributes 未闭合=" + ",".join(unresolved))
    # schema 1.1 的三项结构化缺口（v1.50/v1.51 新增）必须进 gaps：否则上游自报
    # ceiling=通过 时「自相矛盾从严」看不到它们，测量证据/键盘遍历/信号复测三关
    # 形同虚设。用字段存在性判定，旧版与手写摘要（无这些键）行为不变。
    if gate.get("measurement_gaps"):
        gaps.append("缺结构化测量产物=" + ",".join(str(x) for x in gate["measurement_gaps"][:6]))
    if gate.get("input_schema_version") == "1.1" and gate.get("keyboard_recorded") is False \
            and (gate.get("mandatory_attributes") or {}).get("accessibility") != "not_applicable":
        gaps.append("未记录 EXP-KBD- 键盘遍历条目")
    probe = gate.get("signal_probe") or {}
    if probe.get("missing"):
        gaps.append("未做 EXP-SIG- 抽样复测=" + ",".join(str(x) for x in probe["missing"][:4]))
    mv = gate.get("must_visit") or {}
    if mv.get("unmet"):
        preview = "；".join(
            str(e.get("page_url") or "") + (f"（state={e['state']}）" if e.get("state") else "")
            for e in mv["unmet"][:4])
        gaps.append(f"必逛页面未走查={preview}"
                    + ("…" if len(mv["unmet"]) > 4 else ""))
    if ceiling != "通过" and not gaps:
        # 兜底：上游给出了待核实/不通过却没透出可核对缺口时，把原文带出来，不允许空白原因
        gaps.append(str(gate.get("message") or "gate 判定非通过（原因见 gate.message）"))
    # 上游自相矛盾（ceiling=通过 却带着缺口）时按缺口从严：门禁不能因为一句"通过"就把
    # 具体缺口放过——缺口是机械可核对的，ceiling 只是一个词。
    if ceiling == "通过" and gaps:
        ceiling = "待核实"
    return {"state": "provided", "ceiling": ceiling,
            "traversal_recorded": bool(gate.get("traversal_recorded")),
            "mandatory_attributes": gate.get("mandatory_attributes") or {},
            # 原样带出三项严格字段，供 check_verdict 的告警与报告首屏核对
            "input_schema_version": gate.get("input_schema_version"),
            "measurement_gaps": list(gate.get("measurement_gaps") or []),
            "keyboard_recorded": gate.get("keyboard_recorded"),
            "signal_probe": gate.get("signal_probe") or {},
            "must_visit": gate.get("must_visit") or {},
            "gaps": gaps,
            "message": gate.get("message"),
            "reasons": [] if ceiling == "通过" else
                       [f"探索清单不达标（{ceiling}）：{'；'.join(gaps)}"]}


def _attack_check(coverage):
    """执行阶段收尾时的攻击覆盖检查（scripts/attack_coverage.py 的结论）。

    存在目的：一次 154 项的“全量逐项”执行，143 项走正向路径、风险面关联 0 条、
    方法标注 0 条，只因它没走过这里——清单式验收直接进了裁决，把“铺得全”当成
    “打得深”。收集阶段收尾必须交结论，缺失即压上限，不拒终结阶段。
    """
    if coverage is None:
        return {"state": "missing", "ceiling": "待核实", "density": None, "gaps": [],
                "reasons": ["execute 阶段收尾未提供 attack_coverage 结论："
                            "攻击密度与判据独立性未经机械检查"]}
    if not isinstance(coverage, dict):
        raise ValueError("attack_coverage must be a JSON object（attack_coverage.py 的输出）")
    ceiling = coverage.get("verdict_ceiling")
    if ceiling not in CEILINGS:
        raise ValueError(f"attack_coverage 缺 verdict_ceiling（需为 {list(CEILINGS)}）")
    gaps = coverage.get("gaps")
    if not isinstance(gaps, list):
        raise ValueError("attack_coverage 缺 gaps 数组（缺口须原样呈现）")
    # 上游自相矛盾（ceiling=通过 却带着缺口）时按缺口从严：缺口机械可核对，ceiling 只是一个词。
    if ceiling == "通过" and gaps:
        ceiling = "待核实"
    # 弱化调用留痕：上游没做 plan 交叉核对（未提供 plan 或风险面集合为空）时，
    # 攻击面覆盖结论无法证明"与计划对过账"，按缺口压上限。
    # 不拒绝文件本身——与"压上限而非拒绝"的口径一致。
    # 压上限的理由必须能自证：gaps 为空而 ceiling 已被上游压过时，
    # 直接渲染成"攻击覆盖不达标（待核实）：[]"等于把空列表当理由，读的人
    # 无从判断是没缺口还是没检查——改点名上游 notices/single_method_surfaces。
    reasons = []
    if ceiling != "通过":
        codes = [g.get("code") if isinstance(g, dict) else g for g in gaps]
        if not codes:
            upstream = coverage.get("notices") or coverage.get("single_method_surfaces") or []
            named = [n.get("code") or n.get("message") if isinstance(n, dict) else n
                     for n in upstream]
            codes = [c for c in named if c] or [
                "上游未给 gaps，压上限依据在 notices/single_method_surfaces，需回看攻击覆盖报告"]
        reasons = [f"攻击覆盖不达标（{ceiling}）：{codes}"]
    plan_state = coverage.get("plan_check_state")
    if plan_state is not None and plan_state != "checked":
        ceiling = _strictest(ceiling, "待核实")
        reasons.append(
            "攻击覆盖未与 plan 交叉核对（plan_check_state=%s）：属弱化调用，"
            "攻击面覆盖结论无法证明与计划对过账，结论上限压待核实" % plan_state)
    return {"state": "provided", "ceiling": ceiling,
            "density": coverage.get("attack_density"), "gaps": list(gaps),
            "plan_check_state": plan_state,
            "atk_checked": coverage.get("atk_checked"),
            # 判据版本随结论一起冻结：阶段收尾快照要在几个月后还能说明
            # "这个通过是哪一版判据判的"，否则复算差异无从归因。
            "tool_version": coverage.get("tool_version"),
            "schema": coverage.get("schema"),
            "reasons": reasons}


def revise(state, phase, attack_coverage=None, exploration=None, collection=None,
           ui_handoff=None, note=None, session=None, allow_relax=False, delivery=None):
    """对已完成阶段的机械结论做**补正**（不改阶段状态、不改 completed_at）。

    存在目的：execute 在 S2 收尾时冻结 attack_coverage / exploration / collection 快照；
    交接包明写「下一阶段补 SURF-xx」，S3 补齐后重跑门禁得「通过」，却因 complete 只能调
    一次而无法回写——check-verdict 永远读过期快照，报「不达标」而实际已达标。实测代价：
    一轮完整验收的最终门禁结论被锁在过期快照上。

    约束（缺一即拒）：
    1. 只有 execute 阶段有这三个字段——check_verdict 也只读 execute，写到别的阶段等于
       制造门禁看不见的死数据，且可被误当作"已补正"的凭据。
    2. 不得把未通过的结论**升级为「通过」**：那是自行解锁验收。补正的正当用途是"补齐探针
       后重新机械判定"，重跑既可能抬升也可能压低，但抬到「通过」这一步意味着报告可以收尾，
       必须留一个人能看到的开关。确需如此时带 allow_relax=True，并在 note 写明依据。
       「不通过 ↔ 待核实」之间的调整不拦——那是缺陷归因变化的正常产物，拦住会把合法补正
       一起堵死。collection 无 ceiling 概念：补正到 provided 只是解除"采集未校验"这一条
       阻断，不改变 attack/exploration 各自算出的上限，故不受 allow_relax 约束。
    3. 必须留痕：history 记 revise 事件，其中 transitions 记下每次 ceiling 迁移。
    """
    session = _require_session(state, session)
    # adjudicate 的 delivery 补正与 execute 三件套同级：漏交无法重跑 complete，
    # 没有补正入口会让"交付完整性可补正"的承诺落空。两分支字段互不越界。
    if phase == "adjudicate":
        if delivery is None:
            raise ValueError("revise adjudicate 只支持 --delivery（统一交付清单补正）；"
                             "attack_coverage / exploration / collection / ui_handoff 只对 execute 生效")
        if any(v is not None for v in (attack_coverage, exploration, collection, ui_handoff)):
            raise ValueError("revise adjudicate 不接受 execute 阶段的机械结论参数；"
                             "这些字段 check_verdict 只读 execute，写到裁决阶段是死数据")
        if not (isinstance(note, str) and note.strip()):
            raise ValueError("revise adjudicate --delivery 必须带 --note 写明补正依据："
                             "该入口无需人工放行即可解除交付缺口，留痕供人核对"
                             "（不防有意伪造，防线是阶段会话边界）")
        adjudicate_entry = _entry(state, phase)
        if adjudicate_entry["status"] != "done":
            raise ValueError(f"阶段 {phase} 尚未完成（status={adjudicate_entry['status']}）："
                             "revise 只用于补正已完成阶段")
        verdict = _DELIVERY.verify(delivery)
        adjudicate_entry["delivery"] = {
            "state": "provided" if verdict.get("ok") else "incomplete",
            "path": str(Path(delivery).resolve()),
            "gaps": verdict.get("gaps") or [],
            "verdict_ceiling_suggestion": verdict.get("verdict_ceiling_suggestion"),
            "checked_at": _now(), "revised": True}
        _record(state, "revise", phase, {"fields": ["delivery"], "note": note,
                                        "session": session, "auto": True,
                                        "basis": (note or "").strip(), "transitions": {}})
        return state
    if phase != "execute":
        raise ValueError("revise 只支持 execute 阶段的机械结论"
                         "（attack_coverage / exploration / collection）与 "
                         "adjudicate 阶段的 delivery；"
                         f"当前 phase={phase}：写到无关阶段是死数据")
    entry = _entry(state, phase)
    if entry["status"] != "done":
        raise ValueError(f"阶段 {phase} 尚未完成（status={entry['status']}）："
                         "revise 只用于补正已完成阶段的机械结论")
    if attack_coverage is None and exploration is None and collection is None \
            and ui_handoff is None:
        raise ValueError("revise 至少要提供 --attack-coverage / --exploration / --collection / "
                         "--ui-handoff 之一")
    # B3/F-07：--collection 补正可在无人工放行的情况下解除采集缺口，必须 --note 留痕。
    # 不引入人工审批（避免新增人机往返）；留痕供人核对，不防有意伪造——与诚实边界一致。
    if collection is not None and not (isinstance(note, str) and note.strip()):
        raise ValueError("revise --collection 必须带 --note 写明补正依据："
                         "该入口无需人工放行即可解除采集缺口，留痕供人核对"
                         "（不防有意伪造，防线是停会话/新开会话这两个人工控制点）")

    changed, relaxed = [], {}
    for field, given, checker in (("attack_coverage", attack_coverage, _attack_check),
                                  ("exploration", exploration, _exploration_check)):
        if given is None:
            continue
        old = (entry.get(field) or {}).get("ceiling")
        checked = checker(given)
        new = checked.get("ceiling")
        # 只拦「升级为通过」这一种迁移。真正有害的是把未通过的结论改成通过（解锁验收），
        # 而「不通过 ↔ 待核实」之间的调整是重跑门禁的正常产物（例如缺陷被归因到环境），
        # 一律拦住会把合法补正也堵死——这正是本条修复第一版的错误。
        if new == "通过" and old and old != "通过" and not allow_relax:
            raise ValueError(
                f"{field} 结论不能从「{old}」升级为「通过」：补正不得自行解锁验收结论。"
                "若确属补齐探针后重跑门禁所得，请带 --allow-relax 并在 note 写明依据")
        if old and old != new:
            relaxed[field] = f"{old} -> {new}"
        checked["revised"] = True
        entry[field] = checked
        changed.append(field)

    if collection is not None:
        # 与 complete 同一套校验口径：脏记录拒收正、空文件记 empty 而非 provided。
        # 存在目的：execute 收尾漏交采集会让 check_verdict 无条件阻断裁决（allowed=False），
        # 而 complete 只能调一次——没有补正入口就是永久死路，本轮复审实测坐实。
        records = _load_records(collection)
        violations = scan_collection_records(records)
        if violations:
            raise ValueError(
                f"采集记录存在 {len(violations)} 处结构违规，未补正："
                f"{violations[0].get('code')}（{violations[0].get('message', '')[:80]}）；"
                "修正采集记录后重新 revise")
        old_state = (entry.get("collection") or {}).get("state")
        try:
            fs_summary = _FIELD_SIGNALS.summary(
                _FIELD_SIGNALS.extract_field_signals(records)) if records else None
        except Exception as exc:  # noqa: BLE001 - 提取失败留痕，不静默
            fs_summary = {"schema": _FIELD_SIGNALS.SCHEMA, "error": str(exc)}
        if not records:
            entry["collection"] = {"state": "empty", "records": 0, "violations": [],
                                   "checked_at": _now()}
        else:
            entry["collection"] = {"state": "provided", "records": len(records),
                                   "violations": [], "field_signals": fs_summary,
                                   "checked_at": _now()}
        new_state = entry["collection"]["state"]
        if old_state and old_state != new_state:
            relaxed["collection"] = f"{old_state} -> {new_state}"
        entry["collection"]["revised"] = True
        changed.append("collection")

    if ui_handoff is not None:
        # S7（v1.56）补口：revise 不接受 not_applicable 豁免补交——豁免只在 complete
        # 时声明（彼时有与采集记录的交叉核验）；补正阶段没有采集记录可核，放行
        # 豁免就是留一条绕过 S7 的后路（实测坐实）。补正请交真实放弃清单。
        if str(ui_handoff).strip().lower() == "not_applicable":
            raise ValueError("revise 不接受 not_applicable 豁免补交：豁免只能在 complete "
                             "时声明（彼时有 S7 交叉核验）；补正请交真实放弃清单")
        # R4（v1.55）：漏交 ui_handoff 的补正入口——与 collection 的 revise 同口径，
        # 补正无需人工放行，事件记 auto + basis 留痕。
        old_state = (entry.get("ui_handoff") or {}).get("state")
        checked = _ui_handoff_check(ui_handoff)
        new_state = checked["state"]
        if old_state and old_state != new_state:
            relaxed["ui_handoff"] = f"{old_state} -> {new_state}"
        checked["revised"] = True
        entry["ui_handoff"] = checked
        changed.append("ui_handoff")

    revise_payload = {"fields": changed, "note": note,
                      "session": session, "transitions": relaxed}
    if "collection" in changed or "ui_handoff" in changed:
        # B3：collection 补正无需人工放行，事件里显式记 auto 留痕 + basis（note 原文），
        # 供台账摘要与人工核对识别"自动解除采集缺口"的批次；不占 approval（后者只记人工放行）。
        revise_payload["auto"] = True
        revise_payload["basis"] = (note or "").strip()
    _record(state, "revise", phase, revise_payload)
    return state


def _collect_path_types(node, out):
    """S7：递归收集记录子树里的 path_type 取值（对象身份去重防循环引用）。"""
    if isinstance(node, dict):
        value = node.get("path_type")
        if isinstance(value, str) and value.strip():
            out.add(value.strip().lower())
        seen = set()
        for child in node.values():
            if id(child) in seen:
                continue
            seen.add(id(child))
            _collect_path_types(child, out)
    elif isinstance(node, list):
        seen = set()
        for child in node:
            if id(child) in seen:
                continue
            seen.add(id(child))
            _collect_path_types(child, out)


def _ui_handoff_check(value):
    """R4（v1.55）：无判据定性 UI 项的放弃留痕。

    - None → not_provided（收尾缺清单，压档；补救入口 revise --ui-handoff）
    - 字面量 not_applicable → 纯接口/无 UI 范围批次显式豁免
    - 文件 → JSON 数组或 {"items": [...]}；每条须含非空 view 与 item，
      且 criterion_source（判据来源）与 not_evaluable_reason 二选一非空——
      空清单/空条目都过不了门禁，「清单存在但全空」不算留痕（S8）。
      S7（v1.56）：not_applicable 与本轮 ui_content/usability/accessibility 采集
      记录交叉核验——看了界面还声明无 UI 范围属矛盾，拒收。
    """
    if value is None:
        return {"state": "not_provided", "checked_at": _now()}
    if str(value).strip().lower() == "not_applicable":
        return {"state": "not_applicable", "checked_at": _now()}
    payload = _read_json_file(value, "ui_handoff")
    return _ui_handoff_check_text(json.dumps(payload, ensure_ascii=False))


def _ui_handoff_check_text(raw_text):
    """S8（v1.56）：文本入口，供校验复用与测试。"""
    payload = json.loads(raw_text)
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError('ui_handoff 必须为 JSON 数组或 {"items": [...]}')
    problems = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            problems.append(f"items[{i}]: object required")
            continue
        if not str(item.get("view") or "").strip():
            problems.append(f"items[{i}].view: nonempty string required")
        if not str(item.get("item") or "").strip():
            problems.append(f"items[{i}].item: nonempty string required")
        # S8（v1.56）：判据下限。裸 criterion 文本（如"已对照"）凑不出机器可辨的
        # 判据来源——必须是 criterion_source（设计稿节点/规范条款/数值阈值）或
        # not_evaluable_reason 二选一；criterion 只作补充细节。
        if not (str(item.get("criterion_source") or "").strip()
                or str(item.get("not_evaluable_reason") or "").strip()):
            problems.append(f"items[{i}]: 须给 criterion_source（判据来源）或 "
                            "not_evaluable_reason（放弃理由）之一，裸 criterion 不算判据")
    if problems:
        raise ValueError(f"ui_handoff 结构不合规，未收尾：{problems[0]}")
    if not items:
        return {"state": "empty", "items": 0, "checked_at": _now()}
    return {"state": "provided", "items": len(items), "checked_at": _now()}


def _auto_build_delivery(workspace, task=None):
    """裁决收尾自动总装：识别范围 → 确定性映射输入 → 调既有渲染器 → 核验 → 清单。

    返回 (manifest_path, summary)；技术失败抛 ValueError，不更新 done，保留现场可重试。
    """
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise ValueError(f"自动交付失败：任务工作区不存在 {root}")
    try:
        manifest = _DELIVERY.build(str(root), title=(f"{task} 验收报告" if task else None),
                                   explore_report=True)
        verdict = _DELIVERY.verify(manifest["manifest_path"])
    except Exception as exc:  # noqa: BLE001 - 任何生成/落盘异常都不冒充成功
        raise ValueError(f"裁决收尾自动交付生成失败（阶段保持 in_progress，可重试）：{exc}") from exc
    html = manifest.get("html_report") or {}
    standalone = manifest.get("standalone_html") or {}
    if html.get("state") == "failed":
        raise ValueError(f"裁决收尾自动交付生成失败（阶段保持 in_progress，可重试）："
                         f"{html.get('reason') or '报告生成失败'}")
    if html.get("state") == "rejected":
        # 裁决输入/确认口径问题属于裁决门禁：拒签并保持 in_progress 可重试，不放行旁路。
        # 其它报告输入冲突（如探索门禁多候选）沿用既有交付缺口 report_rejected 路径，
        # 不把已完成的裁决阶段改成无限重试。
        sel = ((html.get("report_inputs") or {}).get("adjudication_selection") or {})
        reason_text = html.get("reason") or ""
        adj_rejected = bool(sel.get("blocking_violations")) or sel.get("state") in {
            "missing", "conflict", "invalid",
        } or any(tag in reason_text for tag in ("裁决输入", "裁决条目", "裁决明细"))
        if adj_rejected:
            raise ValueError(f"裁决收尾自动交付被拒签（阶段保持 in_progress，可重试）："
                             f"{reason_text or '裁决输入冲突或裁决条目未达确认条件'}")
    report_path = html.get("path") if html.get("state") in {"ok", "degraded"} else None
    return manifest["manifest_path"], {
        "verify": verdict,
        "manifest": manifest,
        "report_html": {
            "state": html.get("state"), "path": report_path,
            "reason": html.get("reason"),
            "formally_signed": bool((html.get("report_inputs") or {}).get("formally_signed")),
        },
        "open_path": report_path or standalone.get("path"),
    }


def complete(state, phase, note=None, session=None, attack_coverage=None,
             exploration=None, artifacts=None, assumptions=None, regression=None,
             collection=None, ui_handoff=None, findings=None, delivery=None,
             workspace=None, require_defect_support=False):
    session = _require_session(state, session)
    entry = _entry(state, phase)
    if entry["status"] != "in_progress":
        raise ValueError(f"phase {phase} is not in progress (status={entry['status']})")
    if entry.get("session") and entry["session"] != session:
        raise ValueError(f"阶段 {phase} 在会话 {entry['session']} 中开始，不得在 {session} 中结束")
    if require_defect_support and phase != "adjudicate":
        raise ValueError("--require-defect-support 只对 adjudicate 阶段收尾生效"
                         "（与 check-adjudication 同一开关）")
    if phase == "execute":
        entry["attack_coverage"] = _attack_check(attack_coverage)
        entry["exploration"] = _exploration_check(exploration)
        # 收尾消费真实采集。结构违规 = 采集事实不成立，拒绝收尾（修正后再交）；
        # 空清单（0 条记录）= 采集根本没发生，登记 empty 压待核实——否则一个空文件
        # 就能把"未提供"升级为"已校验通过"，绕过 check_verdict 的采集留痕。
        # 未提供 = 保留"受限收尾"能力（预算耗尽/外部依赖仍可交付已取得证据），但逐项
        # 留痕并把该缺口带进 check_verdict——"没交"与"交了且合规"在结论上可区分。
        if collection is not None:
            records = _load_records(collection)
            violations = scan_collection_records(records)
            # R6（v1.55）：notice 级（疑似线索键）不阻断收尾，但必须留痕出声——
            # 静默放过等于线索丢失；blocking 级仍拒绝收尾。
            notices = [v for v in violations if v.get("notice")]
            blocking = [v for v in violations if not v.get("notice")]
            if blocking:
                raise ValueError(
                    f"采集记录存在 {len(blocking)} 处结构违规，未收尾："
                    f"{blocking[0].get('code')}（{blocking[0].get('message', '')[:80]}）；"
                    "修正采集记录后重新 complete——结果台账不能改名充当采集输入")
            if not records:
                entry["collection"] = {"state": "empty", "records": 0,
                                       "violations": [], "notices": notices,
                                       "checked_at": _now()}
            else:
                try:
                    fs_summary = _FIELD_SIGNALS.summary(
                        _FIELD_SIGNALS.extract_field_signals(records))
                except Exception as exc:  # noqa: BLE001 - 提取失败留痕，不静默
                    fs_summary = {"schema": _FIELD_SIGNALS.SCHEMA, "error": str(exc)}
                entry["collection"] = {"state": "provided", "records": len(records),
                                       "violations": [], "notices": notices,
                                       "field_signals": fs_summary,
                                       "checked_at": _now()}
        else:
            entry["collection"] = {"state": "not_provided", "checked_at": _now()}
        # R4（v1.55）：无判据定性 UI 项的放弃留痕。缺失压档（ui_handoff_missing），
        # not_applicable 显式豁免（纯接口批次），provided 必须过结构校验——
        # 「清单存在但全空」过不了门禁。
        # S7（v1.56）：not_applicable 与采集记录交叉核验——本轮既然观察到了
        # UI/易用/无障碍路径，就不存在"无 UI 范围"。矛盾即拒收，不降级披露：
        # 豁免声明错了就该改声明，不是加个提醒了事。
        if (str(ui_handoff).strip().lower() == "not_applicable"
                and collection is not None and records):
            ui_path_types = {"ui_content", "usability", "accessibility"}
            seen_types = set()
            for r in records:
                _collect_path_types(r, seen_types)
            conflict = sorted(seen_types & ui_path_types)
            if conflict:
                raise ValueError(
                    f"ui_handoff=not_applicable 与本轮采集记录矛盾：存在 "
                    f"path_type ∈ {conflict} 的记录（S7 交叉核验）——"
                    "请交真实放弃清单或修正 path_type 标注")
        entry["ui_handoff"] = _ui_handoff_check(ui_handoff)
    elif phase == "adjudicate":
        # 裁决收尾消费结构化裁决：同一份 findings 先过 check-adjudication 校验、
        # 再渲染（render_report_html.py --adjudication）、再收尾——三步吃同一份文件，
        # 不各算一套。结构违规 = 交付失败，拒绝收尾（补齐后重交）；不自动改写业务结论。
        if attack_coverage is not None or exploration is not None or ui_handoff is not None:
            extra = [n for n, v in (("--attack-coverage", attack_coverage),
                                    ("--exploration", exploration),
                                    ("--ui-handoff", ui_handoff)) if v is not None]
            raise ValueError(f"{' / '.join(extra)} 只对 execute 阶段生效（当前 phase={phase}）："
                             "这些结论是执行期的机械检查，check_verdict 只读 execute")
        if collection is not None and findings is None:
            raise ValueError("--collection 在 adjudicate 阶段只随 --findings 使用"
                             "（作为证据归因输入），单独传入不产生任何效果")
        # 显式 --findings 与自动发现共用同一选择器；未提供显式输入且工作区未发现时
        # 同样拒绝收尾（可补交后重试），不再出现过期/空输入也能签发的旁路。
        selection = None
        if findings is not None or workspace is not None:
            if workspace is not None:
                selection = _DELIVERY.select_findings(str(workspace), explicit=findings)
            else:
                explicit_path = Path(findings).resolve()
                selection = ({"state": "ok", "path": str(explicit_path), "source": "explicit",
                              "explicit": str(explicit_path), "auto_path": None}
                             if explicit_path.is_file() else
                             {"state": "invalid", "path": None, "source": "explicit",
                              "reason": f"显式裁决文件不存在：{explicit_path}"})
            if selection.get("state") != "ok":
                raise ValueError(
                    f"裁决输入不可用（{selection.get('state')}）：{selection.get('reason') or '未发现 findings.jsonl'}；"
                    "补齐/消解冲突后重新 complete（阶段保持 in_progress，可重试）")
            selected_path = selection["path"]
            records = _load_records(selected_path)
            collection_records = _load_records(collection) if collection is not None else None
            violations = check_adjudications(
                records, collection_records=collection_records,
                require_defect_support=bool(require_defect_support))
            notices = [v for v in violations if v.get("notice")]
            blocking = [v for v in violations if not v.get("notice")]
            if blocking:
                support_hint = ""
                if any(str(v.get("code") or "").startswith("defect_support_") for v in blocking):
                    support_hint = ("；确认缺陷须补明确规则原文/来源/适用或可验证业务必要性说明及证据后重交，"
                                    "或转为待确认/风险（保留事实观察与证据）")
                raise ValueError(
                    f"裁决条目存在 {len(blocking)} 处结构违规，未收尾："
                    f"{blocking[0].get('code')}（{blocking[0].get('message', '')[:80]}）"
                    f"{support_hint}；"
                    "补齐缺陷四要素/证据等级/证据归因后重新 complete（可重试）——"
                    "交付失败与业务结论分开判定，此处不自动改写业务结论")
            entry["findings"] = {"state": "provided" if records else "empty",
                                 "records": len(records), "violations": [],
                                 "require_defect_support": bool(require_defect_support),
                                 "notices": notices, "checked_at": _now(),
                                 "path": selected_path,
                                 "selection_source": selection.get("source"),
                                 "selection": {k: selection.get(k) for k in
                                               ("state", "path", "auto_path", "explicit", "source")},
                                 "evidence_attribution": ("checked" if collection_records is not None
                                                          else "not_run")}
        else:
            entry["findings"] = {"state": "not_provided", "checked_at": _now(),
                                 "require_defect_support": bool(require_defect_support)}
        # 统一交付登记：三阶段产物由 delivery_bundle 收拢到 final/，此处只校验 manifest
        # 自述与磁盘实况一致（verify 单一来源）。缺失/有缺口压待核实但不拒绝收尾——
        # 交付完整性属可补正缺口，与 findings 的"条目不合规拒绝收尾"分账处理。
        auto_report = None
        if delivery is None and workspace is not None and phase == "adjudicate":
            # 唯一推荐入口：完整验收裁决收尾自动总装并生成报告，不依赖人手补跑渲染命令。
            delivery, auto_report = _auto_build_delivery(workspace, state.get("task"))
        if delivery is not None:
            verdict = _DELIVERY.verify(delivery)
            recorded = {"state": "provided" if verdict.get("ok") else "incomplete",
                        "path": str(Path(delivery).resolve()),
                        "gaps": verdict.get("gaps") or [],
                        "notices": verdict.get("notices") or [],
                        "verdict_ceiling_suggestion": verdict.get("verdict_ceiling_suggestion"),
                        "checked_at": _now()}
            if auto_report is not None:
                recorded.update({
                    "auto_built": True,
                    "report_html": auto_report["report_html"],
                    "open_path": auto_report["open_path"],
                })
                # 实际产物按原阶段协议登记（真实绝对路径），交接包/状态可直接定位。
                merged_files = list(entry.get("artifacts") or [])
                candidate_files = [auto_report["manifest"].get("csv_index"),
                                   auto_report["manifest"].get("manifest_path"),
                                   auto_report["manifest"].get("standalone_html", {}).get("path")
                                   if isinstance(auto_report["manifest"].get("standalone_html"), dict) else None,
                                   auto_report["report_html"].get("path")]
                for path_text in candidate_files:
                    if path_text and Path(path_text).is_file():
                        resolved = str(Path(path_text).resolve())
                        if resolved not in merged_files:
                            merged_files.append(resolved)
                entry["artifacts"] = merged_files
            entry["delivery"] = recorded
        else:
            entry["delivery"] = {"state": "not_provided", "checked_at": _now()}
    elif attack_coverage is not None or exploration is not None or collection is not None \
            or ui_handoff is not None or findings is not None or delivery is not None \
            or require_defect_support:
        # 这两个结论只对 execute 有意义，check_verdict 也只读 execute。静默丢弃会让
        # 调用方以为"交了、被记录了"，实际没进任何门禁——收尾时最不该有的错觉。
        extra = [n for n, v in (("--attack-coverage", attack_coverage),
                                ("--exploration", exploration),
                                ("--collection", collection),
                                ("--ui-handoff", ui_handoff),
                                ("--findings", findings),
                                ("--delivery", delivery),
                                ("--require-defect-support", require_defect_support or None)) if v is not None]
        raise ValueError(f"{' / '.join(extra)} 对当前 phase={phase} 不生效："
                         "attack-coverage/exploration/collection/ui-handoff 只对 execute 阶段生效，"
                         "findings/delivery/require-defect-support 只对 adjudicate 阶段生效")
    # 裁决前置的两份清单：允许在 execute 收尾时提前登记，让「终检会索要什么」在检查点
    # 就可见。此前只有 check_verdict 才索要，执行期结束毫无提示，被迫在下一会话补登
    # ——与「每阶段停会话换模型」直接冲突。登记只做结构校验，不替代终检的独立判断：
    # 终检仍以自身入参为准，登记过不代表假设已证伪、影响面已评估。
    for name, raw, checker in (("assumptions", assumptions, _assumption_reasons),
                               ("regression", regression, _regression_reasons)):
        if raw is None:
            continue
        if phase == "plan":
            raise ValueError(f"{name} 只对 execute/adjudicate 阶段生效"
                             "（裁决前置清单须在执行产出后登记）")
        payload = _read_json_file(raw, name)
        problems = checker(payload, structure_only=True)
        if problems:
            raise ValueError(f"{name} 结构不合规，未登记：{problems[0]}")
        entry[name] = {"registered": True, "path": str(Path(raw).resolve()), "at": _now()}
    # 产物归属：此前 complete 不接受 --artifact，plan.artifacts 恒为 []，交接包「本阶段
    # 产物」输出「（未登记产物路径）」——交接包让下一会话看不到上一阶段交了什么；而
    # submit 下一阶段时登记的文件被记到下一阶段名下，产物跨阶段串账。
    # 与 submit 同一强度校验：只认真实存在的绝对路径。收尾产物若允许占位路径，「本阶段
    # 产物」就会列出一堆不存在的文件，交接包比空着更误导。
    if artifacts:
        merged = list(entry.get("artifacts") or [])
        for item in artifacts:
            text = _text(item, "artifact")
            path = Path(text)
            if not path.is_absolute() or not path.is_file():
                raise ValueError(f"本阶段产物不存在或不是绝对路径：{text}"
                                 "（只认真实文件，占位路径不算做过）")
            if text not in merged:
                merged.append(text)
        entry["artifacts"] = merged
    entry["status"] = "done"
    entry["completed_at"] = _now()
    _record(state, "complete", phase, {"note": note, "session": session,
                                       "artifacts": len(artifacts or [])})
    return state


def _pending_verdict_inputs(state):
    """裁决终检将索要、但尚未登记的前置清单。

    这两份清单此前只在 check_verdict 才被索要，执行期结束没有任何提示，补登只能
    发生在下一会话——与「每阶段停会话换模型」直接冲突。交接包显式列出它们，让下
    一会话在开工前就知道要交什么；登记与否不影响终检的独立判定。
    """
    pending = []
    for name, code in (("assumptions", "assumptions_missing"),
                       ("regression", "regression_missing")):
        registered = any((state["phases"][phase].get(name) or {}).get("registered")
                         for phase in PHASES)
        if not registered:
            # B4：pending 条目文案收编进 REASON_POLICY（label 名称 + remedy 命令同源），
            # 不再手写第二份"check-verdict --assumptions/--regression"命令。
            policy = REASON_POLICY[code]
            pending.append(f"{policy.get('label', code)}：{policy['remedy']}")
    # 采集缺口：execute 收尾未交/交了空清单/旧状态文件无该字段，交接包都必须点名（B2/F-06）：
    # 补正入口是 revise --collection，交接包不点名则下一会话开工即撞墙。
    # pending_inputs 只影响交接包文本，不改 check-verdict 结论；remedy 取 REASON_POLICY 单一来源。
    execute_collection = (state["phases"].get("execute") or {}).get("collection")
    if execute_collection is None or execute_collection.get("state") != "provided":
        if execute_collection is None:
            code = "collection_unregistered"
            state_label = "旧批次状态文件未登记该字段"
        else:
            state_label = f"当前 state={execute_collection.get('state')}"
            code = ("collection_empty" if execute_collection.get("state") == "empty"
                    else "collection_not_provided")
        pending.append(f"采集缺口（{REASON_POLICY[code]['remedy']}）：{state_label}，"
                       "未补正前裁决结论压待核实")
    execute_ui = (state["phases"].get("execute") or {}).get("ui_handoff")
    if execute_ui is None or execute_ui.get("state") in {"not_provided", "empty"}:
        pending.append(f"定性 UI 放弃留痕（{REASON_POLICY['ui_handoff_missing']['remedy']}）："
                       f"当前 state={execute_ui.get('state') if execute_ui else '旧状态文件未登记该字段'}")
    return pending


def _load_json_or_none(path):
    """读 JSON 文件；路径为空/不存在/解析失败一律 None（D3 诊断是可选项，
    不因附属文件缺失阻塞收尾）。"""
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print(f"[warn] runtime_diagnostics 附属文件不可读（{path}）：{type(exc).__name__}",
              file=sys.stderr)
        return None


def _runtime_diagnostics(budget_ledger, capabilities):
    """D3：从 budget-consumption.json + runtime-capabilities.json **派生、可重建**的
    诊断字段（batch_count / probes_consumed / budget_remaining / blocked_by_capability）。

    X-06 边界：不落 state 顶层（_state_digest body 不含它，手工改写不受 verify_chain
    保护是已知盲区）、不进 pending_inputs（诊断不是"必须补齐才能裁决"的前置缺口）。
    交接包 handoff 是宽松 dict，旧消费者只断言 token/consumed/pending_inputs——
    新增独立字段不升 phase-handoff/1 版本。两文件缺省时返回 None（该段不渲染）。"""
    diag = {}
    if budget_ledger:
        budget = budget_ledger.get("declared_budget") or {}
        consumed = budget_ledger.get("probes_consumed") or 0
        limit = budget.get("probes")
        diag["batch_count"] = len(budget_ledger.get("batches") or [])
        diag["probes_consumed"] = consumed
        diag["budget_remaining"] = ((limit - consumed)
                                    if isinstance(limit, (int, float)) else None)
        diag["minutes_consumed"] = budget_ledger.get("minutes_consumed") or 0
        diag["writes_consumed"] = budget_ledger.get("writes_consumed") or 0
    if capabilities:
        blocked = [{"channel": name, "state": (entry or {}).get("state"),
                    "recovery": (entry or {}).get("recovery")}
                   for name, entry in (capabilities.get("channels") or {}).items()
                   if (entry or {}).get("state") == "missing"]
        if blocked:
            diag["blocked_by_capability"] = blocked
    return diag or None


def checkpoint(state, phase, handoff_dir, note=None, artifacts=None, session=None,
               budget_ledger=None, capabilities=None, guard_state=None):
    """阶段收尾：写交接包并停在 awaiting_session_for（等待用户明确授权后 resume）。

    D3：budget_ledger / capabilities 为两个 JSON 路径（可选）；提供时派生
    runtime_diagnostics 独立字段进交接包（不落 state、不进 pending_inputs）。

    这是“阶段收尾、等待用户授权续跑”的机械落点：
    - 必须先把下一阶段 submit 好（最后一阶段除外），否则交接包没有明确的下一步；
    - 生成确认码与跨会话确认文本（模型仅建议）；同会话可由用户明确授权原话续跑；
    - 状态置 awaiting_session_for 后，本会话任何推进命令都会被拒，直到 resume 消费交接。
    """
    session = _require_session(state, session)
    entry = _entry(state, phase)
    if entry["status"] not in {"in_progress", "done"}:
        raise ValueError(f"phase {phase} 不能收尾（status={entry['status']}）；"
                         "须先 start 并完成本阶段工作")
    pending = _pending_scope_changes(state)
    if pending:
        raise ValueError("存在未批准的范围变更修订申请："
                         + "、".join(a["id"] for a in pending)
                         + "（先处理范围变更再 checkpoint；只读观察不阻断）")
    handoff_dir = Path(handoff_dir)
    if not handoff_dir.is_dir():
        raise ValueError(f"交接目录必须已存在：{handoff_dir}")
    nxt = NEXT_PHASE[phase]
    if nxt and is_autonomous(state):
        # 自主模式里 submit 已经把下一阶段置 approved，这里按 gated 口径要求
        # "awaiting_approval" 只会把使用者引到死循环（实测复现过）。
        # 自主模式本就不用 checkpoint/换会话，直接说清楚，别让人以为是没提交申请。
        raise ValueError(
            "autonomous 模式不使用 checkpoint：submit 即放行、无需交接包与确认码；"
            "本阶段收尾请用 complete/verify 记录结论，阶段完成后直接推进下一阶段")
    if nxt:
        nxt_status = state["phases"][nxt]["status"]
        if nxt_status != "awaiting_approval":
            raise ValueError(f"下一阶段 {nxt} 尚未提交申请（status={nxt_status}）："
                             f"须先 submit {nxt} 说明下一步要做什么，再 checkpoint")
    artifacts = [a for a in (artifacts or []) if isinstance(a, str)]
    token = hashlib.sha256((_state_digest(state) + phase + _now()).encode("utf-8")).hexdigest()[:8].upper()
    confirm_text = None
    if nxt:
        confirm_text = HANDOFF_CONFIRM_TEMPLATE.format(
            task=state.get("task"), phase=nxt, label=PHASE_LABELS[nxt], token=token)
    handoff = {
        "schema": "phase-handoff/1",
        "auth_policy": HANDOFF_AUTH_POLICY,
        "task": state.get("task"),
        # 相对路径化基准：handoff 目录的父级即任务工作区根（只增字段，旧 JSON 兼容）。
        "workspace": str(Path(handoff_dir).resolve().parent),
        "from_phase": phase,
        "from_session": session,
        "next_phase": nxt,
        "next_phase_label": PHASE_LABELS[nxt] if nxt else None,
        "token": token,
        "confirm_text": confirm_text,
        "next_routing": ({"model_class": ROUTING[nxt]["model_class"],
                          "model_hint": ROUTING[nxt]["model_hint"]} if nxt else None),
        "artifacts": entry.get("artifacts") or [],
        "extra_artifacts": artifacts,
        "pending_inputs": _pending_verdict_inputs(state),
        "note": (note.strip() if isinstance(note, str) and note.strip() else None),
        "created_at": _now(),
        "resume_command": (f"python scripts/phase_gate.py resume phase-state.json --phase {nxt} "
                           f"--user-confirm \"<用户原话或确认文本>\" "
                           f"[--session <原会话标识；显式传入更稳，省略仅限明确“本会话/当前会话”且已唯一绑定；跨会话填未使用新会话>]"
                           if nxt else None),
        # D3：独立诊断字段（派生可重建；不落 state 顶层、不进 pending_inputs——X-06）
        "runtime_diagnostics": _runtime_diagnostics(
            _load_json_or_none(budget_ledger), _load_json_or_none(capabilities)),
    }
    if guard_state:
        try:
            import execution_guard as _guard
            _view = _guard.resume(guard_state)
        except Exception as exc:  # noqa: BLE001 - 交接状态无效时拒绝写入
            raise ValueError(f"执行守卫状态无效，拒绝写入阶段交接：{exc}")
        if _view.get("state") == "present" and _view.get("handoff"):
            # 只增字段（旧 JSON/旧格式无此键时渲染与校验保持原样）；白名单脱敏摘要
            handoff["intra_phase_handoff"] = _guard.handoff_view(_view)
    md_path = handoff_dir / HANDOFF_FILE.format(phase=phase)
    json_path = handoff_dir / HANDOFF_JSON.format(phase=phase)
    md_path, json_path = md_path.absolute(), json_path.absolute()
    _atomic_text(md_path, _render_handoff_md(handoff))
    _atomic_text(json_path, json.dumps(handoff, ensure_ascii=False, indent=2) + '\n')
    entry["handoff"] = {"at": _now(), "session": session, "token": token,
                        "markdown": str(md_path), "json": str(json_path),
                        "consumed": False, "next_phase": nxt}
    entry["status"] = "done"
    entry["completed_at"] = entry.get("completed_at") or _now()
    # 交接未消费：下一个阶段只能在**新会话**里 resume，本会话已无权推进
    state["awaiting_session_for"] = nxt
    _record(state, "checkpoint", phase, {"session": session, "token": token,
                                         "next_phase": nxt,
                                         "markdown": str(md_path),
                                         "note": handoff["note"]})
    return state


def _render_handoff_md(handoff):
    new_style = handoff.get("auth_policy") == HANDOFF_AUTH_POLICY
    lines = [
        f"# 阶段交接包 · {handoff['task']}",
        "",
        f"- 已结束阶段：`{handoff['from_phase']}`（{PHASE_LABELS[handoff['from_phase']]}）",
        f"- 交接会话：`{handoff['from_session']}`",
        (f"- 下一阶段：`{handoff['next_phase']}`（{handoff['next_phase_label'] or '无'}）"
         if handoff["next_phase"] else "- 下一阶段：无（本任务三阶段已结束）"),
        f"- 生成时间：{handoff['created_at']}",
        "",
    ]
    if handoff["next_routing"]:
        if new_style:
            lines += [
                f"- **下一阶段建议模型（可选，不强制）**：{handoff['next_routing']['model_hint']}"
                f"（类别 `{handoff['next_routing']['model_class']}`）；实际模型/思考强度未知可留空",
                "",
            ]
        else:
            lines += [
                f"- **下一阶段建议模型**：{handoff['next_routing']['model_hint']}"
                f"（类别 `{handoff['next_routing']['model_class']}`）",
                "",
            ]
    lines += ["## 本阶段产物", ""]
    items = (handoff.get("artifacts") or []) + (handoff.get("extra_artifacts") or [])
    base = handoff.get("workspace")
    shown = []
    for item in items:
        text = str(item)
        if base:
            try:  # 工作区内路径改相对显示；工作区外路径（外部共享目录等）保留原样
                text = str(Path(item).resolve().relative_to(Path(base).resolve()))
            except ValueError:
                pass
        shown.append(f"- `{text}`")
    if shown:
        lines += shown
        lines += ["", "- 以上为登记视图（含上游登记件）；全量机器清单以 "
                     "`final/交付清单.csv` 为准（若已总装）。"]
    else:
        lines.append("- （未登记产物路径）")
    pending_inputs = handoff.get("pending_inputs") or []
    if pending_inputs:
        lines += ["", "## 下一阶段需提交的前置清单", "",
                  "裁决终检会索要以下输入，本阶段尚未登记；下一会话须先补齐再给技术结论：", ""]
        lines += [f"- {item}" for item in pending_inputs]
    # D3：runtime_diagnostics 只读呈现段——派生可重建，缺字段不渲染（旧交接包兼容）；
    # 不进 pending_inputs（诊断不是裁决前置缺口——X-06），不影响结论判定。
    diag = handoff.get("runtime_diagnostics")
    if diag:
        lines += ["", "## 运行时诊断（派生自 budget-consumption + runtime-capabilities，可重建）", "",
                  f"- 批次数：{diag.get('batch_count', 0)}；探针消耗：{diag.get('probes_consumed', 0)}"
                  f"；剩余探针预算：{diag.get('budget_remaining') if diag.get('budget_remaining') is not None else '未声明'}",
                  f"- 时长消耗：{diag.get('minutes_consumed', 0)} 分钟；写入次数：{diag.get('writes_consumed', 0)}"]
        for item in diag.get("blocked_by_capability") or []:
            lines.append(f"- 能力阻塞：`{item['channel']}`（{item['state']}）→ {item['recovery']}")
        lines.append("- 以上为只读呈现，不是待补前置；不自动 resume、不自动放行")
    intra = handoff.get("intra_phase_handoff")
    if intra:
        pending_actions = ", ".join(intra.get("pending_actions") or []) or "无"
        evidence_refs = ", ".join(intra.get("evidence_refs") or []) or "无"
        lines += ["", "## 执行期交接摘要（脱敏白名单）", "",
                  f"- 角色代号：{intra.get('role_code')}；登录状态：{intra.get('login_status')}",
                  f"- 恢复入口代号：{intra.get('recovery_entry')}；对象标识：{intra.get('object_id')}",
                  f"- 最后确认步骤：{intra.get('last_confirmed_step')}",
                  f"- 待核实动作：{pending_actions}",
                  f"- 下一步：{intra.get('next_step')}",
                  f"- 证据引用：{evidence_refs}",
                  "- 以上为阶段内脱敏摘要，不替代台账终态；仅白名单字段，拒绝密码/会话凭据/令牌/原始响应/查询参数地址"]
    if handoff.get("note"):
        lines += ["", "## 交接说明", "", handoff["note"]]
    if handoff.get("next_routing"):
        if new_style:
            ordinals = PHASE_ORDINALS.get(handoff["next_phase"], ("?", "?"))
            lines += [
                "",
                "## 操作步骤（由用户明确授权）",
                "",
                f"1. 同会话续跑：用户明确说出完整授权指令（如“我授权你在当前会话执行第{ordinals[0]}阶段”"
                f"或“确认进入第{ordinals[1]}阶段”）；普通“继续执行第{ordinals[0]}阶段”须显式传入与原会话一致的 `--session`。"
                f"省略 `--session` 仅允许明确指定“本会话/当前会话”且已有唯一绑定的指令。随后执行 `resume phase-state.json --phase "
                f"{handoff['next_phase']} --user-confirm \"<用户原话>\" --session <原会话标识>`；"
                "省略 `--session` 仅限明确“本会话/当前会话”且唯一绑定场景，残句/泛泛继续/仅确认码拒绝，无需重输确认码。",
                "2. 跨会话续跑（可选）：新开会话后把下面这段确认文本原样发出，"
                "或用“任务号+目标阶段+正确确认码”的简短表述，执行 `resume phase-state.json "
                f"--phase {handoff['next_phase']} --session <新会话标识> --user-confirm \"<用户确认文本>\"`。"
                "模型与思考强度仅为建议，实际未知可留空。",
                "",
                "```text",
                handoff["confirm_text"] or "（无下一阶段，本任务三阶段已结束）",
                "```",
                "",
                "resume 消费交接并放行后，才允许 start 下一阶段。",
                "",
            ]
        else:
            lines += [
                "",
                "## 操作步骤（必须由用户完成）",
                "",
                f"1. 结束当前会话，新开一个会话并把执行模型切换为 {handoff['next_routing']['model_hint']}"
                "（同会话内换模型不视为跨阶段交接）；",
                "2. 在新会话里把下面这段确认文本原样发出；新会话据此执行 resume 后，才允许 start 下一阶段：",
                "",
                "```text",
                handoff["confirm_text"] or "（无下一阶段，本任务三阶段已结束）",
                "```",
                "",
            ]
    else:
        lines += ["", "## 操作步骤（必须由用户完成）", "",
                  "本任务三阶段已结束，无需交接。", ""]
    lines += [
        "## 确认码",
        "",
        f"`{handoff['token']}`",
        "",
    ]
    return "\n".join(lines)


def _norm_auth_text(text):
    value = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", value).strip()


def _auth_rejected_reason(text):
    """明确拒绝疑问、否定、引用示例与空内容；只做整句校验前的安全否决。"""
    raw = _norm_auth_text(text)
    if not raw:
        return "缺少用户确认文本"
    if re.search(r"[?？]", raw):
        return "疑问句不构成明确授权"
    if re.match(r"^[\"'“”‘’]", raw) or re.search(r"[\"'“”]$", raw):
        return "引用/转述文本不构成用户授权"
    if re.search(r"(^|[：:\s])(示例|例如|比如|举例|引用|模板|格式|演示)\s*[:：]?", raw):
        return "引用示例不构成用户授权"
    if re.search(r"(不授权|不同意|不确认|不批准|不要|不得|不能|不可以|勿|暂不|暂缓|取消|拒绝|未授权|无需|不用|别执行|别进入|别确认|别开始)", raw):
        return "否定表述不构成授权"
    return None


def _explicit_wrong_code(raw, task, token):
    """用户原文显式给出确认码时必须正确；不因未写确认码（同会话允许）而拒绝。"""
    rest = raw.replace(str(task), " ") if task else raw
    codes = [c.upper() for c in re.findall(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{8}(?![0-9A-Za-z])", rest)]
    if any(code != token for code in codes):
        return True
    if "确认码" in raw:
        match = re.search(r"确认码\s*[:：]?\s*([0-9A-Za-z]+)", raw)
        if match and match.group(1).upper() != token:
            return True
        if not match and token not in codes:
            return True
    return False


def _strip_trailing_punct(text):
    return re.sub(r"[\s,，。.;；、]+$", "", _norm_auth_text(text)).strip()


def _confirm_text_matches(raw, task, phase, token, original_confirm=None):
    """标准续跑整句（含旧包不含模型版本/尾逗号）或交接包原确认文本的严格整句匹配。"""
    norm = _strip_trailing_punct(raw)
    if original_confirm and norm == _strip_trailing_punct(original_confirm):
        return True
    if not task or not phase or not token:
        return False
    pattern = (rf"^续跑\s*「{re.escape(str(task))}」\s*{re.escape(str(phase))}\s*[,，]?\s*"
               rf"确认码\s*[:：]?\s*{re.escape(str(token))}$")
    return re.fullmatch(pattern, norm) is not None


def _parse_same_session_core(text):
    """解析明确的同会话授权整句；拒绝残句（如“确认2阶”），返回目标阶段与会话范围标记。"""
    raw = _strip_trailing_punct(text)
    raw = re.sub(r"^作为授权者\s*[：:,，]?\s*", "", raw)
    phase_nums = {"2": "execute", "二": "execute", "3": "adjudicate", "三": "adjudicate"}
    prefix = (
        r"(?:(?:我)?(?:现在)?(?:授权|同意|确认|批准)(?:你)?"
        r"(?:(?:在)?(?:本会话|当前会话))?(?:内)?"
        r"(?:执行|进入|开始|推进|继续)"
        r"|继续(?:执行|进入|开始|推进))"
    )
    match = re.fullmatch(rf"(?P<prefix>{prefix})第(?P<num>2|二|3|三)阶段", raw)
    if not match:
        return None
    return {
        "phase": phase_nums[match.group("num")],
        "has_session_scope": bool(re.search(r"(?:本会话|当前会话)", match.group("prefix"))),
    }


def _parse_same_session_authorization(raw, task, token, original_confirm=None):
    """解析同会话授权整句，可带“：续跑…确认码…”的完整交接原话后缀。"""
    norm = _strip_trailing_punct(raw)
    parts = re.split(r"\s*[:：]\s*", norm, maxsplit=1)
    core = _parse_same_session_core(parts[0])
    if core is None:
        return None
    if len(parts) == 1:
        return dict(core, suffix_present=False, suffix_ok=True)
    suffix = parts[1].strip()
    return dict(core, suffix_present=True,
                suffix_ok=bool(suffix) and _confirm_text_matches(
                    suffix, task, core["phase"], token, original_confirm))


def _same_session_authorization(raw, phase, task=None, token=None, original_confirm=None):
    parsed = _parse_same_session_authorization(raw, task, token, original_confirm)
    return bool(parsed and parsed["phase"] == phase and parsed.get("suffix_ok", True))


def _cross_short_confirm(raw, task, phase, token):
    nums = PHASE_ORDINALS.get(phase)
    if not task or not nums:
        return False
    n, cn = nums
    phase_alts = "|".join([
        re.escape(phase), rf"第?{re.escape(n)}阶段", rf"第?{re.escape(cn)}阶段",
        rf"阶段{re.escape(n)}", rf"阶段{re.escape(cn)}", rf"{re.escape(cn)}阶段",
    ])
    sep = r"(?:[\s,，、;；]+)"
    pattern = (rf"^(?:任务{sep})?{re.escape(str(task))}{sep}"
               rf"(?:{phase_alts}){sep}(?:确认码{sep}[:：]?)?{re.escape(token)}$")
    return re.fullmatch(pattern, _strip_trailing_punct(raw)) is not None


def resume(state, phase, new_session, user_confirm, model_class=None, model_name=None,
           note=None):
    """续跑放行：同会话凭明确用户指令，跨会话凭原确认文本或“任务号+目标阶段+正确码”。

    缺宿主会话标识时沿用交接会话（已绑定逻辑会话）；显式给出不同会话才按跨会话校验。
    任何拒绝发生在修改 state 前，不落盘、不改状态。
    """
    entry = _entry(state, phase)
    waiting_for = state.get("awaiting_session_for")
    if waiting_for != phase:
        if entry["status"] == "awaiting_approval":
            prior = PHASES[PHASES.index(phase) - 1] if PHASES.index(phase) else "（起点）"
            raise ValueError(f"阶段 {phase} 处于 awaiting_approval：须先由上一阶段"
                             f"（{prior}）的会话执行 checkpoint 生成交接包，再 resume")
        raise ValueError(f"phase {phase} 不在等待恢复状态（awaiting_session_for={waiting_for}, "
                         f"status={entry['status']}）；resume 只能接在 checkpoint 之后")
    if entry.get("status") not in {"awaiting_approval", "pending", "rejected"}:
        raise ValueError(f"phase {phase} 状态为 {entry['status']}：交接点应停在待放行，"
                         "不应已放行或已开始；疑似阶段推进被绕过")
    prior = PHASES[PHASES.index(phase) - 1]
    prior_entry = state["phases"][prior]
    handoff = prior_entry.get("handoff") or {}
    if handoff.get("next_phase") != phase:
        raise ValueError(f"上一阶段 {prior} 的交接包未指向 {phase}：交接链断裂，须重新 checkpoint {prior}")
    if handoff.get("consumed"):
        raise ValueError(f"阶段 {prior} 的交接包已被消费：不得重复放行")
    problem = _handoff_problem(state, prior)
    if problem:
        raise ValueError(problem + '；请核对原始交接文件，未消费交接')
    handoff_session = handoff.get("session")
    given_session = str(new_session).strip() if isinstance(new_session, str) and new_session.strip() else None
    session_omitted = given_session is None
    same_session = session_omitted or given_session == handoff_session
    if same_session:
        if not handoff_session or not _session_record(state, handoff_session):
            raise ValueError("交接会话记录缺失：缺少可沿用的已绑定逻辑会话")
        active = state.get("active_session")
        if session_omitted and active != handoff_session:
            if active:
                raise ValueError("省略 --session 时当前会话绑定不唯一：无法确认当前会话即交接会话；"
                                 "请显式传入与原会话一致的 --session")
            raise ValueError("省略 --session 时缺少唯一当前会话绑定：无法确认当前会话即交接会话；"
                             "请显式传入与原会话一致的 --session")
        target_session = handoff_session
    else:
        target_session = _text(given_session, "session")
        if _session_record(state, target_session):
            raise ValueError(f"会话 {target_session} 已使用过：跨会话续跑须使用未使用过的新会话标识")
    ok, why = _prior_done(state, phase)
    if not ok:
        raise ValueError(why)
    pending = _pending_scope_changes(state)
    if pending:
        raise ValueError("存在未批准的范围变更修订申请："
                         + "、".join(a["id"] for a in pending)
                         + "（先批后动；不得借 resume 绕过）")
    confirm = _text(user_confirm, "user_confirm")
    token = str(handoff.get("token") or "").upper()
    if not token:
        raise ValueError("交接包缺少确认码：该阶段未正常 checkpoint，须重新收尾")
    raw = _norm_auth_text(confirm)
    rejected = _auth_rejected_reason(confirm)
    if rejected:
        raise ValueError(f"用户确认文本被拒绝：{rejected}")
    if _explicit_wrong_code(raw, state.get("task"), token):
        raise ValueError("用户确认文本显式提供了错误确认码：拒绝放行且不改状态")
    try:
        handoff_data = json.loads(Path(handoff["json"]).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"交接包 JSON 不可读：{exc}；请核对原始交接文件")
    original_confirm = _norm_auth_text(handoff_data.get("confirm_text") or "")
    if same_session:
        parsed_auth = _parse_same_session_authorization(
            raw, state.get("task"), token, original_confirm)
        if parsed_auth is None:
            raise ValueError("同会话续跑须绑定当前唯一待接任务的完整明确指令"
                             "（如“我授权你在当前会话执行第2阶段”或“确认进入第三阶段”；"
                             "普通“继续执行第2阶段”仅在显式传入与原会话一致的 --session 时接受）；"
                             "省略 --session 仅允许明确指定“本会话/当前会话”且已有唯一绑定的指令；"
                             "残句、泛泛“继续”、仅确认码、疑问、否定或引用示例均拒绝")
        if parsed_auth["phase"] != phase:
            raise ValueError(f"授权目标阶段不符：当前等待 {phase}，用户授权的是 {parsed_auth['phase']}")
        if parsed_auth.get("suffix_present") and not parsed_auth.get("suffix_ok"):
            raise ValueError("授权原话中的任务、阶段或确认码与当前交接不严格匹配：拒绝放行且不改状态")
        if session_omitted and not parsed_auth["has_session_scope"]:
            raise ValueError("省略 --session 仅允许明确指定“本会话/当前会话”且已有唯一绑定的用户指令；"
                             "“继续执行第2阶段”等普通授权句须显式传入与原会话一致的 --session")
        authorization = "user_instruction"
    else:
        if _confirm_text_matches(raw, state.get("task"), phase, token, original_confirm):
            authorization = "original_confirm_text"
        elif _cross_short_confirm(raw, state.get("task"), phase, token):
            authorization = "task_phase_code"
        else:
            raise ValueError(f"跨会话确认文本不匹配：须为交接包原确认文本（旧包也接受不含模型的标准续跑整句）、"
                             f"标准续跑整句“续跑「{state.get('task')}」{phase}，确认码 {token}”"
                             f"（可带尾逗号），或“任务号+目标阶段+正确确认码 {token}”整句；"
                             "错误码、异任务、目标不符、疑问、否定与示例均拒绝")
    routing = {
        "declared_class": (_text(model_class, "model_class").lower() if model_class else None),
        "declared_model": (model_name.strip() if isinstance(model_name, str) and model_name.strip()
                           else None),
        "expected_class": ROUTING[phase]["model_class"],
        "model_hint": ROUTING[phase]["model_hint"],
        "ack": None,
    }
    if same_session:
        approval = {"by": "user_declared", "verified": False, "via": "user_instruction",
                    "mode": "same_session_authorized", "authorization": authorization,
                    "at": _now(), "note": confirm,
                    "from_session": handoff_session, "to_session": target_session}
    else:
        approval = {"by": "user_declared", "verified": False, "via": "new_session",
                    "mode": "cross_session", "authorization": authorization,
                    "at": _now(), "note": confirm,
                    "from_session": handoff_session, "to_session": target_session,
                    "confirm_token": token}
    entry["approval"] = approval
    entry["routing"] = routing
    entry["status"] = "approved"
    handoff["consumed"] = True
    handoff["consumed_at"] = _now()
    handoff["consumed_by_session"] = target_session
    handoff["consumed_via"] = approval["via"]
    prior_entry["handoff"] = handoff
    state["awaiting_session_for"] = None
    if same_session:
        record = _session_record(state, target_session)
        if record.get("closed_at") is not None:
            record["reopened_at"] = _now()
            record["closed_at"] = None
        state["active_session"] = target_session
    else:
        for item in state["sessions"]:
            if item.get("id") == handoff_session:
                item["closed_at"] = _now()
        state["sessions"].append({"id": target_session, "opened_at": _now(),
                                  "model_class": routing["declared_class"],
                                  "model_name": routing["declared_model"],
                                  "closed_at": None, "phases": []})
        state["active_session"] = target_session
    _record(state, "resume", phase, dict(approval, note=confirm,
                                         declared_class=routing["declared_class"],
                                         declared_model=routing["declared_model"]))
    return state


def _pending_scope_changes(state):
    """尚未批准的范围变更修订（须先批后动的那些）。

    只读观察（`readonly_lead`）**不在此列**——固定授权范围内的只读观察
    凭据齐备即可继续，阻断它等于让"如实登记只读线索"变得比"先做后说"更糟。

    判定走分类契约的单一事实源（scripts/amendment_class.py 的 `is_blocking`），
    与 execution_ledger 同一口径：类别决定"需不需要先批"，状态决定"批了没有"。
    """
    return [a for a in state.get("amendments") or [] if _AMD.is_blocking(a)]


def request_amendment(state, phase, by, note, session=None, declaration=None):
    """阶段中发现的计划缺口：登记修订申请。

    **分类决定处置**（契约见 scripts/amendment_class.py，单一事实源）：
    - `readonly_lead`：固定授权范围内的只读观察，凭据齐备 → **登记后即可继续**，
      状态记 `approved_readonly`，不阻断阶段推进；
    - `scope_change`：新增写入、角色或权限扩展、环境变更、超预算、
      属性未知或凭据不全 → **先批后动**，状态记 `awaiting_approval`，阻断推进。

    旧调用（不传 declaration）保持原行为：一律按 `scope_change` 处理并等待批准——
    没有分类信息时从严，是"先批后动"而非"先做后说"。

    分类由登记事实机械判定，不认自然语言自述：`path_type`、HTTP 方法或
    「未看到写操作」单独都不能作为只读凭据。
    """
    _require_session(state, session)
    _phase(phase)
    ok, message = _AMD.validate_declaration(declaration or {})
    if not ok:
        raise ValueError(message)
    kind, reasons = _AMD.classify(declaration or {})
    readonly = kind == "readonly_lead"
    record = {"id": f"AMD-{len(state['amendments']) + 1}", "phase": phase,
              "kind": kind, "status": "approved_readonly" if readonly else "awaiting_approval",
              "requested_by": _text(by, "by"),
              "requested_at": _now(), "note": _text(note, "note"),
              "declaration": declaration or None,
              "classification_reasons": reasons,
              "approval": None}
    if readonly:
        # 只读观察可继续，但这**不是人工放行**：单独记 auto_approval，不占用
        # approval 字段——approval 的语义是"人确认过"，两者混同一字段会让审计
        # 分不清哪些走的是人工闸门、哪些是分类契约按凭据机械放行。
        # 这里的 by 是登记该线索的执行方（可以是智能体），不是放行人，
        # 故不过 _approver()：没有人工放行发生，就不该留下人工放行的痕迹。
        record["auto_approval"] = {"by": record["requested_by"], "at": _now(),
                                   "mode": "readonly_lead", "auto": True,
                                   "basis": "分类契约按凭据机械放行：scope/environment/role/"
                                            "allowed_actions/no_state_change 齐备且类型合格",
                                   "reasons": reasons}
    state["amendments"].append(record)
    _record(state, "amendment_request", phase,
            {"id": record["id"], "note": record["note"], "kind": kind,
             "status": record["status"], "reasons": reasons})
    return state


def approve_amendment(state, amendment_id, by, note):
    for item in state["amendments"]:
        if item["id"] == amendment_id:
            if item["status"] != "awaiting_approval":
                raise ValueError(f"amendment {amendment_id} is not awaiting approval")
            item["status"] = "approved"
            item["approval"] = {"by": _approver(by), "at": _now(), "note": _text(note, "note")}
            _record(state, "amendment_approve", item["phase"],
                    {"id": amendment_id, "note": note})
            return state
    raise ValueError(f"unknown amendment: {amendment_id}")


def acknowledge_routing(state, phase, note):
    """路由误配的显式确认（记录理由后才不压上限）。"""
    entry = _entry(state, phase)
    if not entry.get("routing"):
        raise ValueError(f"phase {phase} has no declared routing to acknowledge")
    entry["routing"]["ack"] = {"at": _now(), "note": _text(note, "note")}
    _record(state, "routing_ack", phase, {"note": note})
    return state


def _routing_warnings(state):
    warnings = []
    for phase in PHASES:
        routing = state["phases"][phase].get("routing")
        if not routing:
            continue
        declared = routing.get("declared_class")
        expected = routing.get("expected_class")
        if not declared:
            warnings.append({"phase": phase, "code": "routing_undeclared",
                             "message": f"{phase} 未填写实际执行模型类别（仅建议，不阻断；"
                                        f"建议路由 {expected} / {routing.get('model_hint')}）"})
        elif declared != expected:
            acked = bool(routing.get("ack"))
            warnings.append({"phase": phase,
                             "code": "routing_mismatch" if not acked else "routing_mismatch_acknowledged",
                             "declared": declared, "expected": expected,
                             "message": f"{phase} 声明模型类别 {declared} 与建议路由 {expected} 不同"
                                        "（仅效率建议，不阻断、不压上限）"
                                        + ("（已记录说明）" if acked else "")})
    return warnings


def _assumption_closing_text(item):
    """把阶段三清算条目里的结论原文附进理由，避免原始假设与 open 状态并排误读。

    只搬运已有字段（resolution/note/status），不生成新判断；没有清算字段时写明
    「未提供阶段三清算说明」，不让读者把原始假设陈述当成当前事实。
    """
    for key, label in (("resolution", "阶段三清算结果"), ("note", "清算说明")):
        value = str(item.get(key) or "").strip()
        if value:
            return f"{label}：{value}"
    return "阶段三清算结果：未提供清算说明"


def _assumption_reasons(payload, structure_only=False, hits=None):
    """风险假设清算：空清单也要显式声明已审阅，result=open 只压上限不报错。

    structure_only=True 时只校验结构（字段齐备、result 取值合法），不因 result=open
    报错——那是「假设尚未证伪」的内容状态，允许提前登记，但会压结论上限。
    hits 非 None 时逐条登记进 REASON_POLICY 归类（B1），文本原样保留。
    """
    if payload is None:
        if structure_only:
            return []
        return [_hit(hits, "assumptions_missing",
                    "未提供风险假设清算（check-verdict --assumptions）："
                    "无法区分「本来没有假设」与「没审」")]
    if not isinstance(payload, dict):
        raise ValueError("assumptions 必须为 JSON 对象")
    if payload.get("reviewed") is not True:
        return [_hit(hits, "assumptions_not_reviewed",
                    "风险假设清单未声明 reviewed=true：空数组不等于已审阅")]
    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("assumptions.items 必须为数组（无假设时给空数组）")
    reasons = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            reasons.append(_hit(hits, "assumptions_gap",
                                f"assumptions.items[{index}] 不是对象"))
            continue
        missing = [k for k in ("id", "assumption", "basis", "falsify_action", "result")
                   if not str(item.get(k) or "").strip()]
        if missing:
            reasons.append(_hit(hits, "assumptions_gap",
                                f"assumptions.items[{index}] 缺 {'/'.join(missing)}"))
            continue
        result = item["result"]
        if result == "open":
            if structure_only:
                continue
            closing = _assumption_closing_text(item)
            reasons.append(_hit(hits, "assumptions_gap",
                                f"风险假设 {item['id']} 仍未证伪（result=open）｜"
                                f"原始假设陈述：{item['assumption']}｜"
                                f"依据：{item['basis']}｜{closing}"))
        elif result not in {"confirmed", "refuted"}:
            reasons.append(_hit(hits, "assumptions_gap",
                                f"风险假设 {item['id']} 的 result 必须为 confirmed/refuted/open"))
    return reasons


def _regression_reasons(payload, structure_only=False, hits=None):
    """回归影响面：有变更就得有回归候选，或者写明为什么认为无影响。

    变更 → 依赖 → 旅程 → 用例这条链此前只存在于文档：不生成回归清单也能拿到"通过"。

    structure_only=True 时只校验结构（候选带依据），不因"有变更面却无候选"报错——
    那是内容缺口，允许提前登记，但会在裁决终检压结论上限。
    hits 非 None 时逐条登记进 REASON_POLICY 归类（B1），文本原样保留。
    """
    if payload is None:
        if structure_only:
            return []
        return [_hit(hits, "regression_missing",
                    "未提供回归影响面结论（check-verdict --regression）："
                    "「本次改动是否破坏旧功能」没有机械要求")]
    if not isinstance(payload, dict):
        raise ValueError("regression 必须为 JSON 对象")
    changed = payload.get("changed_areas", [])
    candidates = payload.get("candidates", [])
    if not isinstance(changed, list) or not isinstance(candidates, list):
        raise ValueError("regression 的 changed_areas/candidates 必须为数组")
    reason = str(payload.get("no_impact_reason") or "").strip()
    if changed and not candidates and not reason:
        if structure_only:
            return []
        return [_hit(hits, "regression_gap",
                    f"声明了 {len(changed)} 个变更面但回归候选为空，且未写 no_impact_reason："
                    "影响面未被评估")]
    if changed and candidates:
        empty_basis = [str(c.get("id") or "?") for c in candidates
                       if not isinstance(c, dict) or not str(c.get("basis") or "").strip()]
        if empty_basis:
            # 候选缺依据是结构问题：两种口径下都阻断登记
            return [_hit(hits, "regression_gap",
                         f"回归候选缺依据（basis，指向依赖/旅程来源）：{empty_basis[:5]}")]
    if not changed and not reason:
        if structure_only:
            return []
        return [_hit(hits, "regression_gap",
                    "未声明变更面（changed_areas 空）且未写 no_impact_reason")]
    return []


REASON_POLICY_VERSION = "reason-policy/1"
# 裁决结论的单一语义注册表（B1/F-04）：只登记 check_verdict 的**现有**判定来源，
# 不新增判断条件。mode 决定缺口如何影响结论：
#   block     —— 拒绝出具结论（verdict_allowed=False）：造假/越权/未批范围变更/阶段未完成/交接未消费；
#   downgrade —— 允许出具结论但压上限（phase_ceiling 取最严）：缺证据/缺校验类缺口；
#   disclose  —— 仅留痕不压档。
# remedy 是该缺口的唯一补正文案来源：limitations[]、_pending_verdict_inputs 与文档接线共用，
# 不再各处手写（B4 减法的收编落点）。
REASON_POLICY = {
    "phase_not_done": {"mode": "block", "needs_human": False,
                       "remedy": "完成该阶段全部动作后执行 complete"},
    "amendment_unapproved": {"mode": "block", "needs_human": True,
                             "remedy": "由人工批准或驳回该范围变更修订申请（approve-amendment），先批后动"},
    "open_questions_unresolved": {"mode": "block", "needs_human": True,
                                  "label": "需求 blocking 未决项",
                                  "remedy": "回答并关闭显式问题，或由非 Agent 批准带题号的范围/延期修订后重新交接"},
    "open_questions_unreadable": {"mode": "block", "needs_human": False,
                                  "label": "未决问题无法核实",
                                  "remedy": "修复已登记评审/cases 的 JSON 结构或恢复缺失文件后重新 check-verdict"},
    "handoff_unconsumed": {"mode": "block", "needs_human": True,
                           "remedy": "结束本会话，新会话凭交接包确认文本 resume 后再推进"},
    "same_session_approval": {"mode": "downgrade", "needs_human": True,
                              "remedy": "按交接包停会话、换模型，新会话凭确认码重走该阶段放行"},
    "attack_coverage_missing": {"mode": "downgrade", "needs_human": False,
                                "remedy": "执行收尾补交 --attack-coverage <attack_coverage.json>"},
    "attack_coverage_not_met": {"mode": "downgrade", "needs_human": False,
                                "remedy": "按 attack_coverage.json 的 gaps 补探针后重新收尾，或 revise execute 更新结论"},
    "exploration_missing": {"mode": "downgrade", "needs_human": False,
                            "remedy": "执行收尾补交 --exploration <exploration.json>"},
    "exploration_not_met": {"mode": "downgrade", "needs_human": False,
                            "remedy": "按探索清单 gate 的 ready_pending/missing_views 补执行后重新收尾"},
    "collection_unregistered": {"mode": "downgrade", "needs_human": False,
                                "remedy": "新会话执行 revise execute --collection <records.jsonl> 补正"},
    "collection_empty": {"mode": "downgrade", "needs_human": False,
                         "remedy": "补实际采集记录后 revise execute --collection（空文件不算采集）"},
    "ui_handoff_missing": {"mode": "downgrade", "needs_human": False,
                           "label": "定性 UI 放弃留痕",
                           "remedy": "执行收尾补交 --ui-handoff <清单.json>，纯接口批次传 "
                                     "not_applicable；漏交可新会话 revise execute --ui-handoff 补正"},
    "delivery_not_provided": {"mode": "downgrade", "needs_human": False,
                              "label": "统一交付入口",
                              "remedy": "运行 delivery_bundle.py --workspace <任务目录> 收拢产物，"
                                        "裁决收尾补交 --delivery <final/delivery-manifest.json>"},
    "delivery_incomplete": {"mode": "downgrade", "needs_human": False,
                            "label": "统一交付完整性",
                            "remedy": "按 delivery-manifest.json 的 gaps 补齐缺失产物后重跑 "
                                      "delivery_bundle.py，再补交 --delivery 更新登记"},
    "collection_not_provided": {"mode": "downgrade", "needs_human": False,
                                "remedy": "新会话执行 revise execute --collection <records.jsonl> 补正"},
    "assumptions_missing": {"mode": "downgrade", "needs_human": False,
                            "label": "风险假设清算",
                            "remedy": "补交 check-verdict --assumptions <assumptions.json>（空清单也须声明 reviewed）"},
    "assumptions_not_reviewed": {"mode": "downgrade", "needs_human": False,
                                 "remedy": "在 assumptions.json 声明 reviewed=true（空数组不等于已审阅）"},
    "assumptions_gap": {"mode": "downgrade", "needs_human": False,
                        "remedy": "按 limitations 中逐条假设完成证伪或修正字段后重交 --assumptions"},
    "regression_missing": {"mode": "downgrade", "needs_human": False,
                           "label": "回归影响面结论",
                           "remedy": "补交 check-verdict --regression <regression.json>"},
    "regression_gap": {"mode": "downgrade", "needs_human": False,
                       "remedy": "补回归候选（带 basis）或写明 no_impact_reason 后重交 --regression"},
    "routing_mismatch": {"mode": "disclose", "needs_human": False,
                         "remedy": "仅建议：模型类别/思考强度不强制；如需留痕可用 ack-routing 记录说明"},
    "routing_undeclared": {"mode": "disclose", "needs_human": False,
                           "remedy": "可选：声明实际模型类别（--model-class）；实际未知可留空"},
    "routing_acknowledged": {"mode": "disclose", "needs_human": False,
                             "remedy": None},
    "inventory_unregistered": {"mode": "disclose", "needs_human": False,
                               "remedy": "规划阶段补交 submit --inventory <inventory.json>（不传只披露，不压档）"},
    "exploration_summary_incomplete": {"mode": "disclose", "needs_human": False,
                                       "label": "探索摘要严格规则未核对",
                                       "remedy": "用 exploration_state.py summarize 重新生成 gate 摘要"
                                                 "（新版摘要自带 input_schema_version，1.1 会核对测量证据、"
                                                 "键盘遍历与 EXP-SIG- 抽样复测）"},
    "inventory_unconsumed": {"mode": "downgrade", "needs_human": False,
                             "remedy": "为盘点中 unconsumed_input 的材料登记 consumed_by，或 declined+理由后重交 --inventory"},
    "inventory_declined_without_reason": {"mode": "downgrade", "needs_human": False,
                                          "remedy": "在 inputs.json 的 declined 项补 reason 后重跑 input_inventory.py"},
}


def _hit(hits, code, message):
    """登记判定来源并原样返回文本：reasons 全集文本不变，注册表只归类不新增条件。"""
    if hits is not None:
        hits.append((code, message))
    return message


def _hit_each(hits, code, messages):
    """批量登记同一 code 下的多条来源文本（外部产物 reasons 的消费点）。"""
    messages = list(messages)
    if hits is not None:
        hits.extend((code, m) for m in messages)
    return messages


def check_verdict(state, assumptions=None, regression=None):
    """裁决前置检查：返回是否允许给技术结论，以及阶段层面的结论上限。

    B1 语义（phase-verdict-check/2）：verdict_allowed 仅由 block 档决定；
    downgrade 档不拒绝出具结论，但 phase_ceiling 取最严（缺证据 → 待核实 +
    limitations[].remedy 补正入口）。reasons 全集保留，旧消费者不受影响。
    """
    reasons, warnings, hits = [], [], []
    for phase in PHASES:
        status = state["phases"][phase]["status"]
        if status != "done":
            reasons.append(_hit(hits, "phase_not_done",
                                f"{phase}（{PHASE_LABELS[phase]}）状态为 {status}，未完成"))
    for amendment in state["amendments"]:
        # 只读观察不阻断裁决——它凭据齐备即可执行；
        # 未批准的范围变更（awaiting_approval）阻断，保留先批后动。
        # 判定走分类契约单一事实源，与 start/checkpoint/resume 及台账摘要同口径。
        if _AMD.is_blocking(amendment):
            reasons.append(_hit(hits, "amendment_unapproved",
                                f"阶段修订申请 {amendment['id']} 未获批准"
                                f"（分类：{amendment.get('kind') or 'scope_change'}）：{amendment['note']}"))
    # 需求未决项：只对经过 blocking_v1 交接检查的工作区复核当前文件；旧状态没有
    # artifacts 时保持兼容，不追溯新增门禁。普通 pending 只 warning，不自动判缺陷。
    question_check = check_open_questions(state)
    if question_check["policy"] == "blocking_v1":
        if question_check["errors"]:
            reasons.append(_hit(hits, "open_questions_unreadable",
                                "；".join(question_check["errors"])))
        if question_check["blocking"]:
            details = "、".join(
                f"{item['id']}（{Path(item['source']).name}）"
                for item in question_check["blocking"][:20])
            reasons.append(_hit(
                hits, "open_questions_unresolved",
                f"仍有 {len(question_check['blocking'])} 项 blocking 需求问题未回答、"
                f"未关闭或未获显式批准处置：{details}"))
        if question_check["pending"]:
            warnings.append({
                "code": "open_questions_pending",
                "message": f"{len(question_check['pending'])} 项普通 pending 需求问题仍未确认；"
                           "它们不自动等同产品缺陷，但裁决报告须披露其对结论范围的限制",
                "ids": [item["id"] for item in question_check["pending"]]})
        ambiguous = question_check.get("ambiguous_approvals") or []
        if ambiguous:
            warnings.append({
                "code": "open_questions_approval_ambiguous",
                "message": "题号在多份评审文件中重复且批准未限定来源，按歧义未解除："
                           + "、".join(sorted({item["id"] for item in ambiguous}))
                           + "；批准记录须用 source/source_path 指定来源文件",
                "ids": sorted({item["id"] for item in ambiguous})})
    # 同会话放行：无法换模型，也没有独立的“人看过交接包”环节
    same_session_phases = [phase for phase in PHASES
                           if ((state["phases"][phase].get("approval") or {}).get("mode")
                               == "same_session")]
    for phase in same_session_phases:
        reasons.append(_hit(hits, "same_session_approval",
                            f"{phase}（{PHASE_LABELS[phase]}）为同会话放行：未跨会话交接，"
                            "不满足「每阶段停止会话、新会话换模型续跑」的要求"))
    if state.get("awaiting_session_for"):
        reasons.append(_hit(hits, "handoff_unconsumed",
                            f"交接未消费：阶段 {state['awaiting_session_for']} 仍等新会话 resume，"
                            "本会话不得继续推进"))
    # 攻击覆盖率：执行阶段必须交出机械结论，否则“铺得全”会当成“打得深”过门
    attack = (state["phases"].get("execute") or {}).get("attack_coverage") or {}
    if attack.get("state") != "provided":
        reasons.append(_hit(hits, "attack_coverage_missing",
                            "execute 阶段未提供攻击覆盖结论（attack_coverage）："
                            "无法区分“用例铺得全”与“攻击面打得深”，结论上限压待核实"))
    elif attack.get("ceiling") != "通过":
        reasons.extend(_hit_each(hits, "attack_coverage_not_met",
                                 attack.get("reasons") or ["攻击覆盖不达标，结论上限压待核实"]))
    # 探索清单：SKILL 写成硬前置却长期没有检查点（DEV-1119-08）。缺失只告警不拒绝，
    # 但缺失与「做了且通过」必须在结论上可区分——否则规则仍是纸面的。
    explor = (state["phases"].get("execute") or {}).get("exploration") or {}
    if explor.get("state") != "provided":
        reasons.append(_hit(hits, "exploration_missing",
                            "execute 阶段未提供探索清单 gate 结论："
                            "missing_views / mandatory_attributes / EXP-TRAV- 未经机械检查，"
                            "已测类结论上限压待核实"))
    elif explor.get("ceiling") != "通过":
        # 优先用 gate 的 reasons；没有时回落到 message——否则测量证据/键盘遍历的
        # 具体缺口会被默认文案吞掉，报告只剩「探索清单不达标」。
        detail = explor.get("reasons")
        message = str(explor.get("message") or "").strip()
        if not detail and message:
            detail = [message]
        reasons.extend(_hit_each(hits, "exploration_not_met",
                                 detail or ["探索清单不达标，结论上限压待核实"]))
    elif explor.get("input_schema_version") not in ("1.0", "1.1") \
            and explor.get("ceiling") == "通过":
        # 摘要自报「通过」却没有 schema 标记：无从判断测量证据/键盘遍历/信号复测
        # 三项 1.1 规则是否被应用过（旧版摘要或手写摘要）。不压档（兼容旧批次），
        # 但必须可见——否则"门禁通过"可以是纯自报的。
        warnings.append({"code": "exploration_summary_incomplete",
                         "message": "探索 gate 摘要无 input_schema_version 标记且自报通过："
                                    "测量证据/键盘遍历/升级信号复测三项 1.1 规则是否应用无从核对，仅披露"})
    # 采集合规（v1.48.4）：收尾未消费采集 = 采集事实未经结构校验，裁决无法按轨迹复核。
    # 不拒绝历史批次（旧状态文件没有该字段），但把缺口写进原因与上限。
    collection = (state["phases"].get("execute") or {}).get("collection")
    if collection is None:
        reasons.append(_hit(hits, "collection_unregistered",
                            "execute 阶段未登记采集合规结论（旧批次状态文件，按原契约披露，"
                            "本轮采集未经 scan-collection 校验）"))
    elif collection.get("state") == "empty":
        reasons.append(_hit(hits, "collection_empty",
                            "execute 阶段收尾登记的采集记录为空（0 条）：采集未实际发生，"
                            "裁决复核与「轨迹为准」缺少输入，结论上限压待核实"))
    elif collection.get("state") != "provided":
        reasons.append(_hit(hits, "collection_not_provided",
                            "execute 阶段收尾未提供采集记录（--collection）：采集事实未经校验，"
                            "裁决复核与「轨迹为准」缺少输入，结论上限压待核实"))
    # R4（v1.55）：定性 UI 项放弃留痕。缺失/空清单压档；not_applicable 是显式豁免。
    ui_handoff = (state["phases"].get("execute") or {}).get("ui_handoff")
    if ui_handoff is None:
        reasons.append(_hit(hits, "ui_handoff_missing",
                            "execute 阶段未登记定性 UI 放弃清单（旧批次状态文件，按原契约披露）"))
    elif ui_handoff.get("state") in {"not_provided", "empty"}:
        reasons.append(_hit(hits, "ui_handoff_missing",
                            "execute 阶段收尾未提供定性 UI 放弃清单（--ui-handoff）或清单为空："
                            "间距/图标/字号/对齐等无判据项的放弃未留痕，人工视觉通道无人接手"))
    # 统一交付（v1.58）：三阶段产物是否收拢为单一入口。旧状态文件没有该字段，
    # 按旧契约披露不压档；新批次未提供或有缺口则压待核实并给出补正命令。
    delivery = (state["phases"].get("adjudicate") or {}).get("delivery")
    if delivery is None:
        warnings.append({"code": "delivery_unregistered",
                         "message": "裁决阶段未登记统一交付清单（旧批次状态文件，按原契约披露）"})
    elif delivery.get("state") == "not_provided":
        reasons.append(_hit(hits, "delivery_not_provided",
                            "裁决阶段未提供统一交付清单：三阶段产物散落、缺单一交付入口，"
                            "交付完整性未经核对，结论上限压待核实"))
    else:
        # 交付登记后仍可能被替换：结算前按当前磁盘重跑 verify，不能只读旧 state。
        recorded_gaps = [str(g.get("message")) for g in (delivery.get("gaps") or [])
                         if g.get("message")]
        fresh = None
        manifest_path = delivery.get("path")
        if manifest_path and Path(manifest_path).is_file():
            fresh = _DELIVERY.verify(manifest_path)
        if delivery.get("state") == "provided" and fresh is not None \
                and fresh.get("ok"):
            pass
        elif delivery.get("state") == "provided" and fresh is None:
            reasons.extend(_hit_each(
                hits, "delivery_incomplete",
                ["统一交付清单在结算前已不可读或不存在，无法复核交付完整性"]))
        else:
            fresh_gaps = [str(g.get("message")) for g in (fresh or {}).get("gaps") or []
                          if g.get("message")]
            detail = fresh_gaps or (recorded_gaps if delivery.get("state") != "provided" else [])
            reasons.extend(_hit_each(hits, "delivery_incomplete",
                                     detail or ["统一交付清单存在缺口，交付完整性未经核对"]))
    reasons.extend(_assumption_reasons(assumptions, hits=hits))
    reasons.extend(_regression_reasons(regression, hits=hits))
    # 输入盘点（v1.50）：材料是否被消费。不传/旧状态只披露（零扰动）；
    # unconsumed_input 是「有材料却静默不测」的入口，压待核实。
    inventory = (state["phases"].get("execute") or {}).get("inventory")
    if inventory is None or inventory.get("state") != "provided":
        # disclose 走 warnings 而非 reasons：reasons↔limitations 一一对应的既有不变量
        # 只容纳 block/downgrade 档，披露项不得混进去。
        warnings.append({"code": "inventory_unregistered",
                         "message": "规划→执行交接未登记输入盘点（--inventory）：材料是否被消费未经核对，仅披露"})
    else:
        for gap in inventory.get("gaps") or []:
            code = str(gap.get("code") or "")
            if code == "unconsumed_input":
                reasons.append(_hit(hits, "inventory_unconsumed",
                                    gap.get("message") or "输入材料未登记处置"))
            elif code == "declined_without_reason":
                reasons.append(_hit(hits, "inventory_declined_without_reason",
                                    gap.get("message") or "declined 未写理由"))
            # input_not_retrievable 属 dataMissing 口径，只在盘点和报告中披露
    routing_warnings = _routing_warnings(state)
    warnings.extend(routing_warnings)
    # 模型/思考强度只有建议作用：routing_mismatch / routing_undeclared 只进 warnings，
    # 不进入 reasons/limitations，不压 phase_ceiling、不阻断。
    if is_autonomous(state):
        # 自主模式不是新门禁，只是把"放行由执行方自记"这件事披露出来：
        # 不改变 verdict_allowed / phase_ceiling，供人工复核时识别未经核验的批次。
        warnings.append({"code": "autonomous_mode",
                         "message": "自主模式：阶段放行由执行方自行记录（by=executor, "
                                    "verified=false），未经人工核验；采集禁判定与裁决诚实性"
                                    "检查仍照常执行"})
    # 未放行时至少压到「待核实」；若上游已算出更严的「不通过」，不得降级成待核实。
    ceiling = "待核实"
    if attack.get("ceiling") in CEILINGS:
        ceiling = _strictest(ceiling, attack["ceiling"])
    if explor.get("ceiling") in CEILINGS:
        ceiling = _strictest(ceiling, explor["ceiling"])
    # B1 归类（不新增判断条件）：block 档拒绝出具结论；downgrade 档允许出具但压上限。
    blocking_reasons = [message for code, message in hits
                        if REASON_POLICY[code]["mode"] == "block"]
    limitations = [{"code": code, "message": message,
                    "remedy": REASON_POLICY[code]["remedy"],
                    "needs_human": REASON_POLICY[code]["needs_human"]}
                   for code, message in hits
                   if REASON_POLICY[code]["mode"] in ("block", "downgrade")]
    allowed = not blocking_reasons
    return {
        "schema": "phase-verdict-check/2",
        "policy_version": REASON_POLICY_VERSION,
        "task": state.get("task"),
        "mode": state.get("mode", DEFAULT_MODE),
        "verdict_allowed": allowed,
        "phase_ceiling": ceiling if (blocking_reasons or limitations) else None,
        "reasons": reasons,
        "blocking_reasons": blocking_reasons,
        "limitations": limitations,
        "warnings": warnings,
        "phases": {phase: {"label": PHASE_LABELS[phase],
                           "status": state["phases"][phase]["status"],
                           "approval": state["phases"][phase].get("approval"),
                           "routing": state["phases"][phase].get("routing")}
                   for phase in PHASES},
        "next_action": _next_action(state),
    }


def _handoff_problem(state, prior):
    record = state['phases'][prior].get('handoff') or {}
    target = NEXT_PHASE[prior]
    try:
        md = Path(record['markdown']).read_text(encoding='utf-8-sig')
        data = json.loads(Path(record['json']).read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict) or not md.strip():
            return '交接包格式错误或为空'
        expected = dict(schema='phase-handoff/1', task=state['task'], from_phase=prior,
                        from_session=record['session'], next_phase=target, token=record['token'])
        if (not record['token'] or record.get('consumed') or record.get('next_phase') != target
                or any(data.get(k) != v for k, v in expected.items())):
            return '交接包与任务、阶段或会话记录不一致'
        if not data.get('confirm_text') or record['token'] not in data['confirm_text']:
            return '交接确认文本不一致'
        if _render_handoff_md(data).strip() != md.strip():
            return '交接包 Markdown 与 JSON 内容不一致'
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        return '交接包缺失、不可读或格式错误'
    return None


def _next_action(state):
    waiting_for = state.get("awaiting_session_for")
    if waiting_for:
        prior = PHASES[PHASES.index(waiting_for) - 1]
        handoff = (state["phases"][prior].get("handoff") or {})
        problem = _handoff_problem(state, prior)
        if problem:
            return f'阶段 {prior} {problem}，暂勿切换会话；核对并恢复原始交接文件'
        return (f"阶段 {prior} 已收尾，交接包 {handoff.get('markdown')}："
                f"可同会话凭用户明确授权原话 resume {waiting_for}（普通“继续执行第2阶段”须显式传入原会话 --session；"
                f"省略 --session 仅限明确“本会话/当前会话”且已有唯一绑定），或新开会话"
                f"（建议模型 {ROUTING[waiting_for]['model_hint']}，可选）后用原确认文本 resume {waiting_for}")
    for phase in PHASES:
        entry = state["phases"][phase]
        status = entry["status"]
        if status == "pending":
            return f"提交阶段 {phase}（{PHASE_LABELS[phase]}）申请：由上一阶段会话 submit {phase}"
        if status == "rejected":
            return f"阶段 {phase} 被驳回：按驳回意见修订后重新 submit {phase}"
        if status == "awaiting_approval":
            return (f"阶段 {phase}（{PHASE_LABELS[phase]}）申请已登记，尚未生成交接包：先完成上一阶段 checkpoint，"
                    f"再同会话或新会话 resume {phase}")
        if status == "approved":
            return (f"阶段 {phase}（{PHASE_LABELS[phase]}）已获放行，"
                    f"由会话 {entry.get('approval', {}).get('to_session') or state.get('active_session')} 开始")
        if status == "in_progress":
            if phase == 'adjudicate':
                return '阶段 adjudicate 进行中：完成裁决与交付核验后 complete，核对最终结论，无下一阶段'
            materials = '采集记录、探索和覆盖证据' if phase == 'execute' else '规划产物'
            hint = f'阶段 {phase} 进行中：尚未登记收尾，非等待用户审批；核对{materials}及 complete 回执'
            if is_autonomous(state):
                return hint + f'，完成后同会话 submit {NEXT_PHASE[phase]} 并继续'
            return hint
    return "三阶段均已完成且交接已消费，可按台账口径汇总结论"


def _nested_judgement_violations(node, path, ident, index, violations):
    """R1-1 封堵（v3 修订）：**迭代遍历全部 dict/list 子树**，不做深度截断。

    递归深度上限会静默放过第 N 层以后的违规——"零违规"无法证明被跳过的子树合规，
    与"任何嵌套对象"的承诺冲突。改用显式栈完整遍历，用对象身份（id）去重防循环
    引用（只防环、不截断深度）。命中裁决专属字段即违规，路径逐级可定位。
    """
    stack = [(node, path)]
    seen = set()
    while stack:
        current, current_path = stack.pop()
        if not isinstance(current, (dict, list)):
            continue
        if id(current) in seen:  # 自引用/共享子树只扫一次，防环（非深度截断）
            continue
        seen.add(id(current))
        if isinstance(current, dict):
            for key, value in current.items():
                child_path = f"{current_path}.{key}"
                if str(key).lower() in NESTED_JUDGEMENT_KEYS:
                    violations.append({
                        "index": index, "id": ident, "code": "judgement_key_nested",
                        "key": child_path,
                        "message": f"采集记录嵌套对象不得包含裁决字段 {child_path}；"
                                   "判定属裁决阶段，采集阶段只能记观察与 lead（嵌套也不豁免）"})
                stack.append((value, child_path))
        else:
            for i, item in enumerate(current):
                stack.append((item, f"{current_path}[{i}]"))


def _collect_async_traces(value, path="", seen=None):
    """收集采集记录里显式声明的 async_trace/async_query 轨迹（对象身份去重防循环）。"""
    out = []
    seen = seen if seen is not None else set()
    if isinstance(value, dict):
        if id(value) in seen:
            return out
        seen.add(id(value))
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if str(key) in {"async_trace", "async_query"} and isinstance(item, dict):
                out.append((child, item))
            else:
                out.extend(_collect_async_traces(item, child, seen))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            out.extend(_collect_async_traces(item, f"{path}[{i}]", seen))
    return out


def scan_collection_records(records):
    """采集阶段记录合规检查：只许观察，不许判定（含任意嵌套层——R1-1 封堵）。

    身份键（id/record_id）的重复与缺失不在本层出声：采集入口的放行口径保持
    v1.57.3 不变，身份键诊断只存在于裁决归因层（check_adjudications）。
    """
    violations = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            violations.append({"index": index, "code": "not_object",
                               "message": "记录必须是对象"})
            continue
        ident = record.get("id") or f"#{index}"
        for key in record:
            if str(key).lower() in COLLECTION_FORBIDDEN_KEYS:
                violations.append({"index": index, "id": ident, "code": "judgement_key",
                                   "key": key,
                                   "message": f"采集阶段记录不得包含判定字段 {key}，判定属裁决阶段"})
        # R1-1：顶层 key 之外，嵌套容器（observed/lead 值/before/after 等）同样不得
        # 藏裁决字段——只扫顶层时把 severity 塞进 observed 就能绕过门禁。
        for top_key, subtree in record.items():
            _nested_judgement_violations(subtree, str(top_key), ident, index, violations)
        state_value = record.get("collection_state")
        if state_value is not None:
            text = str(state_value)
            if text in JUDGEMENT_TOKENS:
                violations.append({"index": index, "id": ident, "code": "judgement_state",
                                   "value": text,
                                   "message": f"采集状态不得为 {text}；合法值为 {sorted(COLLECTION_STATE_ALLOWED)}"})
            elif text not in COLLECTION_STATE_ALLOWED:
                violations.append({"index": index, "id": ident, "code": "unknown_state",
                                   "value": text,
                                   "message": f"未知采集状态 {text}；合法值为 {sorted(COLLECTION_STATE_ALLOWED)}"})
        else:
            violations.append({"index": index, "id": ident, "code": "missing_state",
                               "message": "缺少 collection_state（collected/blocked/not_run/skipped/partial）"})
        # R6（v1.55）：线索键写错＝没留痕。校验器只读 lead（契约明文不用 new_lead），
        # 但对「疑似线索键」静默放过就是静默失败——出声不阻断，让人当场改键名。
        stray_lead_keys = [k for k in record
                           if k != "lead" and "lead" in str(k).lower()
                           and record.get(k) not in (None, "", [], {})]
        if stray_lead_keys:
            violations.append({"index": index, "id": ident, "code": "lead_key_unknown",
                               "notice": True, "keys": sorted(stray_lead_keys),
                               "message": f"存在疑似线索键 {sorted(stray_lead_keys)}："
                                          "校验器只读 lead（{suspicion, basis, where}），"
                                          "这些键里的线索不会进入留痕通道，请改键名后重交"})
        lead = record.get("lead")
        if lead is not None:
            if not isinstance(lead, dict):
                violations.append({"index": index, "id": ident, "code": "lead_not_object",
                                   "message": "lead 必须是对象 {suspicion, basis, where}"})
            else:
                unknown = set(lead) - LEAD_FIELDS
                if unknown:
                    violations.append({"index": index, "id": ident, "code": "lead_unknown_field",
                                       "keys": sorted(unknown),
                                       "message": f"lead 只接受 {sorted(LEAD_FIELDS)}，"
                                                  "不得夹带判定字段"})
                for key in ("suspicion", "basis"):
                    if not str(lead.get(key) or "").strip():
                        violations.append({"index": index, "id": ident,
                                           "code": "lead_missing_basis",
                                           "key": key,
                                           "message": f"lead.{key} 不能为空：现场怀疑必须写清依据"})
        if record.get("collection_state") == "collected" and not record.get("evidence_paths"):
            violations.append({"index": index, "id": ident, "code": "no_evidence",
                               "message": "采集完成的记录必须附 evidence_paths，否则无法在裁决阶段复核"})
        # 异步查询采集记录：条件等待 + 等待同操作终态；固定睡眠/重复写是阻断级违规，
        # 超时只作待核实提示（不得判失败也不得冒充通过）。
        for trace_path, trace in _collect_async_traces(record):
            try:
                async_result = _ASYNC_QUERY.evaluate(trace)
            except Exception as exc:  # 非法结构不静默跳过
                violations.append({"index": index, "id": ident, "code": "async_trace_invalid",
                                   "path": trace_path,
                                   "message": f"异步轨迹无法判读：{exc}"})
                continue
            for item in async_result.get("violations") or []:
                violations.append({"index": index, "id": ident,
                                   "code": "async_" + str(item.get("code")),
                                   "path": trace_path, "detail": item,
                                   "message": item.get("message")})
            if async_result.get("verdict") == "pending_verification":
                violations.append({"index": index, "id": ident, "code": "async_timeout_pending",
                                   "notice": True, "path": trace_path,
                                   "verdict": async_result.get("verdict"),
                                   "message": "异步等待超时仍无同操作终态：记待核实，不判失败也不判通过"})
            elif async_result.get("verdict") == "pending_wait":
                violations.append({"index": index, "id": ident, "code": "async_wait_until_terminal",
                                   "notice": True, "path": trace_path,
                                   "verdict": async_result.get("verdict"),
                                   "message": "异步操作尚未到同操作终态：旧结果不可判失败，需继续等待终态"})
    return violations


# 确认缺陷的叙事四要素：现象/复现步骤/预期/实际。判缺陷除既有 E1+page_observed 外，
# 还须四要素齐备——只给结论不给复现步骤与预期的"缺陷"，外部读者无法复核也无法修复，
# 等于没交付（实测：报告引用了 13 条裁决记录，缺陷详情整块缺失，交付后被外部追问补出）。
DEFECT_NARRATIVE_FIELDS = ("symptom", "reproduction_steps", "expected", "actual")


def _identity(value):
    """身份键统一解析：id 为当前契约，record_id 仅为历史兼容输入；首尾空白不参与匹配。"""
    return str(value or "").strip()


def _duplicate_identity_keys(records):
    """文件内出现多于一次的身份键 → {键: [位置]}。归因引用命中它即歧义，无法唯一回链。"""
    counts = {}
    for index, record in enumerate(records or []):
        if not isinstance(record, dict):
            continue
        ident = _identity(record.get("id") or record.get("record_id"))
        if ident:
            counts.setdefault(ident, []).append(index)
    return {key: indices for key, indices in counts.items() if len(indices) > 1}


def _evidence_attribution_index(records):
    """从采集记录构建证据归因索引：记录 ID + 登记的 evidence_paths（全路径与文件名）。

    记录 ID 同时接受 id 与 record_id：历史轮次的采集记录以 record_id 命名且不含
    id 键，索引只认 id 会让记录 ID 归因通道对历史形状静默失效——两个键都收，
    契约与回链规范仍以 id 为准。键值统一经 _identity 归一，与重复检测同口径。
    """
    index = set()
    for record in records or []:
        if not isinstance(record, dict):
            continue
        ident = _identity(record.get("id") or record.get("record_id"))
        if ident:
            index.add(ident)
        for path in record.get("evidence_paths") or []:
            text = _identity(path)
            if not text:
                continue
            index.add(text)
            index.add(Path(text).name)
    return index


def _evidence_ref_attributable(ref, index):
    """证据引用能否归因：命中记录 ID、登记证据的全路径或文件名都算可归因。

    已知边界（弱匹配）：引用写的是未登记路径、但存在同名登记文件时会被接受——
    文件名匹配不区分目录，不在此处以阻断解决，属人工复核范围。
    """
    ref = _identity(ref)
    if not ref or not index:
        return False
    if ref in index:
        return True
    name = Path(ref).name
    return bool(name) and name in index


DEDUP_RELATION_TYPES = ("按链路拆分", "同源不同入口", "派生分账", "合并", "独立")


def _dedup_relation_type(note):
    """从 dedup_note 中识别关系类型枚举；未声明或无法识别返回 None。"""
    text = str(note or "")
    for relation in DEDUP_RELATION_TYPES:
        if relation in text:
            return relation
    return None


def _is_observation_ref(ref):
    """是否像一条观察/记录引用（OBS-LOG-001 等），而不是共享证据文件路径。

    共享的观察汇总文件（如 evidence/login-state-observations.json）会被多条发现共同
    引用，把它算作「同源」会把整批条目误聚成一组；同源判定只看观察记录身份引用。
    """
    text = str(ref or "").strip()
    if not text or "/" in text or "\\" in text:
        return False
    return not bool(Path(text).suffix)


def _same_source_groups(findings):
    """按 lead_ref 与观察引用归组：返回 index -> [{by, key, ids}] 的同源关系表。"""
    groups = {}
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            continue
        ident = str(finding.get("id") or f"#{index}")
        leads = []
        if str(finding.get("lead_ref") or "").strip():
            leads.append(str(finding["lead_ref"]).strip())
        for lead in finding.get("lead_refs") or []:
            if str(lead or "").strip():
                leads.append(str(lead).strip())
        for lead in leads:
            groups.setdefault(("lead_ref", lead), []).append((index, ident))
        for ref in finding.get("evidence_refs") or []:
            if _is_observation_ref(ref):
                groups.setdefault(("evidence_refs", str(ref).strip()), []).append((index, ident))
    related = {}
    for (by, key), members in groups.items():
        unique = list(dict.fromkeys(members))
        if len(unique) < 2:
            continue
        ids = [ident for _, ident in unique]
        for index, ident in unique:
            others = [other for other in ids if other != ident]
            related.setdefault(index, []).append({"by": by, "key": key, "ids": others})
    return related


def check_adjudications(findings, collection_records=None, require_defect_support=False):
    """裁决阶段合规检查：诚实性规则的机械投影。

    判定为违规的是「交付失败」——裁决条目本身不完整或证据错账，阻断的是交付收尾；
    业务结论由 check_verdict 与既有门禁另行合成，此处不自动改写业务结论。
    require_defect_support=True（新任务 --require-defect-support 开关）：确认缺陷必须
    声明可核验支撑（明确规则或业务必要性），缺失/空/仅推断/不全均拦截并保留事实；
    不传时保持历史行为（未声明支撑的旧记录兼容放行）。
    """
    violations = []
    related = _same_source_groups(findings)
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            violations.append({"index": index, "code": "not_object",
                               "message": "裁决条目必须是对象"})
            continue
        ident = finding.get("id") or f"#{index}"
        classification = finding.get("classification")
        if classification not in CLASSIFICATIONS:
            violations.append({"index": index, "id": ident, "code": "bad_classification",
                               "value": classification,
                               "message": f"分类必须是 {sorted(CLASSIFICATIONS)} 之一"})
        refs = finding.get("evidence_refs") or []
        if not isinstance(refs, list) or not [r for r in refs if str(r).strip()]:
            violations.append({"index": index, "id": ident, "code": "no_evidence_refs",
                               "message": "裁决必须给出 evidence_refs（指向实际观察记录/截图/日志）"})
        basis = finding.get("basis") or []
        basis_list = [str(b) for b in basis] if isinstance(basis, list) else [str(basis)]
        if not set(basis_list) & OBSERVATION_BASES:
            violations.append({"index": index, "id": ident, "code": "no_observed_basis",
                               "message": "裁决依据必须包含至少一项 observed_*（实际观察），"
                                          f"不得仅凭 {basis_list or '无依据'} 推断"})
        source = str(finding.get("source") or "").lower()
        if source in FORBIDDEN_SOURCES:
            violations.append({"index": index, "id": ident, "code": "forbidden_source",
                               "value": source,
                               "message": "禁止使用推断/脚本补全/伪造类依据来源"})
        if finding.get("page_behavior_completed_by_script"):
            violations.append({"index": index, "id": ident, "code": "script_completed_behavior",
                               "message": "禁止用脚本补全页面行为后判定；页面未呈现的状态不得计为通过"})
        # 异步查询轨迹：固定睡眠/重复写阻断；未到同操作终态（旧结果/超时待核实）不得按缺陷交付。
        async_trace = finding.get("async_trace")
        if async_trace is None and isinstance(finding.get("async_query"), dict):
            async_trace = finding.get("async_query")
        if isinstance(async_trace, dict):
            try:
                async_result = _ASYNC_QUERY.evaluate(async_trace)
            except Exception as exc:
                violations.append({"index": index, "id": ident, "code": "async_trace_invalid",
                                   "message": f"异步轨迹无法判读：{exc}"})
                async_result = None
            if async_result is not None:
                for item in async_result.get("violations") or []:
                    violations.append({"index": index, "id": ident,
                                       "code": "async_" + str(item.get("code")),
                                       "detail": item, "message": item.get("message")})
                if classification == "product_defect" and async_result.get("verdict") != "failed":
                    violations.append({"index": index, "id": ident,
                                       "code": "async_defect_not_terminal",
                                       "verdict": async_result.get("verdict"),
                                       "reason": async_result.get("reason"),
                                       "message": "异步查询未等到同操作终态/未证实终态失败（旧结果不可判失败，"
                                                  "超时待核实），不得按产品缺陷交付"})
        # 明确适用规则 vs 同范围独立读回：矛盾应裁决；歧义/证据不足/冲突需反证、不盲升。
        rule_packet = finding.get("rule_readback")
        if not isinstance(rule_packet, dict) and isinstance(finding.get("rule"), dict) \
                and isinstance(finding.get("readback"), dict):
            rule_packet = {"rule": finding.get("rule"), "readback": finding.get("readback")}
        if isinstance(rule_packet, dict):
            try:
                rule_result = _OBSERVATION_REVIEW.adjudicate_rule_readback(rule_packet)
            except Exception as exc:
                violations.append({"index": index, "id": ident, "code": "rule_readback_invalid",
                                   "message": f"规则-读回材料无法裁决：{exc}"})
                rule_result = None
            if rule_result is not None and classification == "product_defect" \
                    and rule_result.get("decision") != "confirmed_conflict":
                violations.append({"index": index, "id": ident,
                                   "code": "rule_readback_not_confirmed",
                                   "decision": rule_result.get("decision"),
                                   "gaps": rule_result.get("gaps"),
                                   "counter_evidence": rule_result.get("counter_evidence"),
                                   "message": "规则与独立读回尚未满足明确适用/同范围/独立有证据的矛盾裁决"
                                              "（歧义、证据不足或冲突需反证），不得直接按产品缺陷交付"})
        grade = finding.get("evidence_grade")
        if classification == "product_defect":
            if not grade:
                violations.append({"index": index, "id": ident, "code": "defect_grade_missing",
                                   "message": "产品缺陷须标注 evidence_grade；缺等级不能按缺陷交付"
                                              "（E1 才能判缺陷，E2/E3 记待核实）"})
            elif grade != "E1":
                violations.append({"index": index, "id": ident, "code": "defect_grade_too_low",
                                   "value": grade,
                                   "message": "产品缺陷须为 E1（真实执行）证据；E2/E3 只能记待核实"})
            if finding.get("page_observed") is not True:
                violations.append({"index": index, "id": ident, "code": "defect_not_observed",
                                   "message": "判为产品缺陷须 page_observed=true（页面实际呈现）"})
            # 四要素齐全性。旧格式兼容：条目完全不含四要素字段时按旧格式出声披露
            # （notice，不阻断），补齐后重交；只缺其中一部分 = 新格式没填完，
            # 属阻断级缺口，不得按旧格式放过——"写了一半"比"整块没写"更难被读者发现。
            present = [k for k in DEFECT_NARRATIVE_FIELDS if k in finding]
            if present:
                for field in DEFECT_NARRATIVE_FIELDS:
                    value = finding.get(field)
                    if field == "reproduction_steps":
                        ok = bool(value) and (
                            (isinstance(value, list) and any(str(s).strip() for s in value))
                            or (isinstance(value, str) and value.strip()))
                    else:
                        ok = bool(str(value or "").strip())
                    if not ok:
                        violations.append({"index": index, "id": ident,
                                           "code": "defect_missing_field", "field": field,
                                           "message": f"确认缺陷缺必填字段 {field}；"
                                                      "现象/复现步骤/预期/实际缺一即不得按缺陷交付"})
            else:
                violations.append({"index": index, "id": ident, "code": "legacy_adjudication_format",
                                   "notice": True,
                                   "message": "裁决条目不含现象/复现步骤/预期/实际字段（旧格式）："
                                              "本轮按旧格式兼容放行并留痕，重交时请补齐四要素——"
                                              "否则报告无法呈现缺陷详情"})
            # R2：确认缺陷支撑。明确仅推断或无规则/业务必要性支撑时拦截（转待确认/补依据），
            # 保留事实观察与证据；未声明支撑字段的历史记录无开关时保持兼容不新增违规，
            # 新任务传 --require-defect-support 后缺失/空支撑同样拦截。
            support_info = _ADJUDICATION_SEMANTICS.defect_support(finding)
            support_status = support_info["status"]
            support_code = None
            if support_status == "inference_only":
                support_code = "defect_support_inference_only"
            elif support_status == "incomplete":
                support_code = "defect_support_incomplete"
            elif require_defect_support and support_status == "absent" \
                    and str(grade or "").strip().upper() == "E1" \
                    and finding.get("page_observed") is True:
                support_code = "defect_support_missing"
            if support_code:
                gaps = list(support_info["gaps"])
                if support_code == "defect_support_missing" and not gaps:
                    gaps = ["support_missing"]
                if support_code == "defect_support_inference_only":
                    message = ("确认缺陷的预期仅为推断（无明确规则或业务必要性支撑）："
                               "不得按确认缺陷交付；请转为待确认/风险并保留事实观察与证据，"
                               "或补充规则原文/来源/适用或业务必要性说明及证据后重交")
                elif support_code == "defect_support_incomplete":
                    message = ("确认缺陷支撑声明不完整（"
                               + "、".join(support_info["gaps"]) + "）：请补明确规则原文/来源/适用"
                               "或业务必要性说明及证据后重交，或转为待确认并保留事实观察与证据")
                else:
                    message = ("确认缺陷未声明支撑依据（缺 defect_support）：请补充明确规则"
                               "原文/来源/适用或可验证业务必要性说明及证据后重交，"
                               "或转为待确认/风险并保留事实观察与证据")
                violations.append({
                    "index": index, "id": ident, "code": support_code,
                    "status": support_status, "gaps": gaps,
                    "pending_confirmation": True,
                    "preserved_facts": _ADJUDICATION_SEMANTICS.factual_snapshot(finding),
                    "message": message})
        # 证据归因（可选举证通道）：提供采集记录时，每条 evidence_refs 须能归因到
        # 本轮采集——记录 ID 或登记的 evidence_paths 文件（全路径或文件名均可）。
        # 归因失败即阻断：引用一份与本轮采集无关的证据（如另一任务的截图）看似有据、
        # 实为错账，台账会带着不属于自己的证据过门。
        if collection_records is not None:
            attribution = _evidence_attribution_index(collection_records)
            duplicate_ids = _duplicate_identity_keys(collection_records)
            for ref in [str(r).strip() for r in refs if str(r).strip()]:
                if ref in duplicate_ids:
                    positions = duplicate_ids[ref]
                    violations.append({"index": index, "id": ident, "ref": ref,
                                       "code": "evidence_ambiguous_id",
                                       "positions": positions,
                                       "message": "歧义引用无法唯一回链：请改用唯一身份键"
                                                  "或引用明确登记的证据文件"
                                                  f"（引用 {ref} 命中重复身份键，位置 "
                                                  + ", ".join(f"#{i}" for i in positions) + "）"})
                    continue
                if not _evidence_ref_attributable(ref, attribution):
                    violations.append({"index": index, "id": ident, "code": "evidence_unattributed",
                                       "ref": ref,
                                       "message": f"证据引用 {ref} 无法归因到本轮采集记录"
                                                  "（既非记录 ID，也非登记的证据文件）："
                                                  "请核对引用是否指向本轮实际证据"})
        # 同源条目关系校验：共享 lead_ref 或观察引用时，必须各自声明 dedup_note 并含
        # 关系类型枚举。缺失按 notice 披露（不直接改业务结论、不阻断历史交付）；但
        # 「派生分账」不得挂 product_defect 计数——口径冲突必须阻断。
        links = related.get(index)
        dedup_note = str(finding.get("dedup_note") or "").strip()
        relation = _dedup_relation_type(dedup_note)
        if links:
            others = sorted({other for link in links for other in link["ids"]})
            if not dedup_note or not relation:
                violations.append({"index": index, "id": ident, "code": "missing_dedup_note",
                                   "notice": True, "related": others,
                                   "links": links,
                                   "message": f"条目 {ident} 与其他条目同源（关联："
                                              + "、".join(others)
                                              + "），须在 dedup_note 中声明关系类型"
                                              + f" {'/'.join(DEDUP_RELATION_TYPES)} 并说明去重结论"})
        if relation == "派生分账" and classification == "product_defect":
            violations.append({"index": index, "id": ident,
                               "code": "derived_allocation_counted_as_defect",
                               "message": "dedup_note 标注为「派生分账」的条目不得分类为 "
                                          "product_defect 计入产品缺陷数；请改为对应分账分类"
                                          "（如 requirement_issue）或更正关系类型"})
    # S3（LH-GOAL-REVIEW）：现场采集字段提取的信号必须有追查去向，不能只在采集里躺着、
    # 到交付静默消失；仅有提示/推测/读回不全的待补证信号不得直接按产品缺陷交付。
    if collection_records is not None:
        try:
            violations.extend(_FIELD_SIGNALS.audit_violations(collection_records, findings))
        except Exception as exc:  # noqa: BLE001 - 提取失败必须阻断，不得静默跳过
            violations.append({
                "index": -1, "code": "field_signal_extract_failed",
                "message": f"现场字段信号提取失败，无法确认信号去向：{exc}"})
        try:
            violations.extend(_OBSERVATION_REVIEW.audit_findings(
                findings, collection_records=collection_records))
        except Exception as exc:  # noqa: BLE001 - 纠偏审计失败必须阻断，不得静默跳过
            violations.append({
                "index": -1, "code": "self_correction_audit_failed",
                "message": f"全称结论纠偏审计失败，无法确认结论适用范围：{exc}"})
    return violations


def status(state):
    return {
        "schema": SCHEMA,
        "task": state.get("task"),
        "mode": state.get("mode", DEFAULT_MODE),
        "active_session": state.get("active_session"),
        "awaiting_session_for": state.get("awaiting_session_for"),
        "sessions": state.get("sessions") or [],
        "phases": {phase: {"label": PHASE_LABELS[phase],
                           "status": state["phases"][phase]["status"],
                           "artifacts": state["phases"][phase].get("artifacts"),
                           "routing": state["phases"][phase].get("routing"),
                           "approval": state["phases"][phase].get("approval"),
                           "handoff": state["phases"][phase].get("handoff")}
                   for phase in PHASES},
        "amendments": state["amendments"],
        "routing_warnings": _routing_warnings(state),
        "next_action": _next_action(state),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="初始化阶段状态机")
    p.add_argument("state")
    p.add_argument("--task", required=True)
    p.add_argument("--session", default="SESS-1", help="本会话标识（用于跨会话交接校验）")
    p.add_argument("--model-class", help="本会话执行模型类别：strong-reasoning / fast")
    p.add_argument("--model-name", help="本会话实际模型名（留痕用）")
    p.add_argument("--note", help="任务放行说明")
    p.add_argument("--mode", choices=MODES, default=DEFAULT_MODE,
                   help="阶段推进模式：gated（默认，每阶段换会话）或 autonomous"
                        "（只读单会话：submit 即放行，不要求 checkpoint/新会话/resume）")

    p = sub.add_parser("submit", help="提交阶段申请（由上一阶段会话发起）")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--artifact", action="append", default=None)
    p.add_argument("--model-class", help="实际执行模型类别：strong-reasoning / fast")
    p.add_argument("--model-name", help="实际模型名（留痕用）")
    p.add_argument("--note")
    p.add_argument("--session", help="本会话标识")
    p.add_argument("--inventory", help="input-inventory/1（输入盘点，可选；不传只留痕）")

    p = sub.add_parser("checkpoint", help="阶段收尾：写交接包并要求结束本会话")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--handoff-dir", help="交接包目录（默认状态文件同级的 handoff/）")
    p.add_argument("--artifact", action="append", default=None)
    p.add_argument("--note")
    p.add_argument("--session", help="本会话标识")
    p.add_argument("--budget-ledger", dest="budget_ledger",
                   help="budget-consumption.json 路径（D3 运行时诊断派生源，可选）")
    p.add_argument("--capabilities",
                   help="runtime-capabilities.json 路径（D3 运行时诊断派生源，可选）")
    p.add_argument("--guard-state",
                   help="execution-guard.json 路径（可选；阶段显示时嵌入脱敏白名单执行期交接摘要）")

    p = sub.add_parser("resume", help="续跑放行：同会话凭明确用户指令，跨会话凭原确认文本或任务号+阶段+确认码")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--session", default=None,
                   help="会话标识；省略或与交接会话相同按同会话明确授权校验，不同会话按跨会话校验")
    p.add_argument("--user-confirm", required=True,
                   help="用户在可信输入通道给出的原话/确认文本（同会话明确授权或跨会话原确认文本/简短确认）")
    p.add_argument("--model-class", help="可选：执行模型类别 strong-reasoning / fast；未知可留空")
    p.add_argument("--model-name", help="可选：实际模型名（仅留痕，不强制）")
    p.add_argument("--note")

    p = sub.add_parser("approve", help="同会话放行（兼容路径；结论上限会压待核实）")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--note", required=True)
    p.add_argument("--session", help="本会话标识")

    p = sub.add_parser("reject", help="驳回阶段（交接点可由新会话驳回）")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--session", help="驳回所在会话标识")

    p = sub.add_parser("start", help="开始已放行的阶段")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--session", help="本会话标识（跨会话放行须由放行会话开始）")

    p = sub.add_parser("complete", help="完成进行中的阶段")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--note")
    p.add_argument("--session", help="本会话标识")
    p.add_argument("--attack-coverage",
                   help="attack_coverage.py 结论输出；execute 阶段收尾必填，缺失则结论上限压待核实")
    p.add_argument("--exploration", action="append",
                   help="exploration_state.summarize() 输出的 gate 字段（或整份报告，自动取 gate）；"
                        "可重复传多份分域清单的文件路径（取最严 ceiling、缺口合并），"
                        "单个文件也可含 JSON 数组；"
                        "execute 阶段收尾提供，缺失则告警并压结论上限")
    p.add_argument("--artifact", action="append", dest="artifacts", default=None,
                   help="本阶段产物路径，可重复；登记后交接包「本阶段产物」才列得出来")
    p.add_argument("--assumptions",
                   help="风险假设清算 JSON 路径；execute/adjudicate 阶段可提前登记，"
                        "让裁决终检的前置要求在检查点就可见（登记不等于已证伪）")
    p.add_argument("--regression",
                   help="回归影响面结论 JSON 路径；同上（登记不等于已评估）")
    p.add_argument("--collection",
                   help="本轮采集记录 JSONL/JSON 数组路径；execute 阶段收尾提供则做 "
                        "scan-collection 结构校验，有违规即拒绝收尾（修正后重试）；"
                        "空文件记 empty、未提供记 not_provided，两者都在裁决终检压待核实")
    p.add_argument("--ui-handoff",
                   help="无判据定性 UI 项的放弃清单 JSON 路径（每条 view/item + criterion 或 "
                        "not_evaluable_reason）；纯接口批次传字面量 not_applicable。"
                        "execute 阶段收尾缺失则压档（ui_handoff_missing），revise 可补正")
    p.add_argument("--findings",
                   help="结构化裁决条目文件（findings JSONL/JSON 数组，与 check-adjudication "
                        "同一输入）。adjudicate 阶段收尾提供则先过裁决合规校验，违规拒绝收尾；"
                        "缺失记 not_provided 留痕；建议同一份文件依次 校验→渲染"
                        "（render_report_html.py --adjudication）→收尾")
    p.add_argument("--require-defect-support", action="store_true",
                   help="新任务必须传（与 check-adjudication 同一开关）：确认缺陷须声明可核验支撑"
                        "（明确规则原文/来源/适用或业务必要性说明+证据）；缺失/空/仅推断/不全"
                        "一律拒绝收尾并提示补依据或转待确认；不传保持历史兼容行为")
    p.add_argument("--delivery",
                   help="统一交付清单 delivery-manifest.json（delivery_bundle.py 产出）。"
                        "adjudicate 阶段收尾提供则校验清单与磁盘一致；缺失/缺口压结论上限，"
                        "不拒绝收尾（交付完整性可补正）")

    p = sub.add_parser("revise", help="补正已完成阶段的机械结论（不改状态、留痕）；--collection 补正必须 --note 写明依据（无人工放行，留痕供人核对，不防有意伪造）")
    p.add_argument("state")
    p.add_argument("--phase", required=True,
                   help="execute（attack_coverage/exploration/collection/ui_handoff）或 "
                        "adjudicate（仅 --delivery，漏交交付清单的补正入口）")
    p.add_argument("--note")
    p.add_argument("--session", help="本会话标识")
    p.add_argument("--attack-coverage", help="补正用的 attack_coverage.py 结论")
    p.add_argument("--exploration", action="append",
                   help="补正用的 exploration gate（或整份报告，自动取 gate）；"
                        "可重复传多份分域清单的文件路径（取最严 ceiling、缺口合并）")
    p.add_argument("--collection",
                   help="补正用的采集记录 JSONL/JSON 数组路径：re-run scan-collection 后"
                        "回写 provided/empty。用于 execute 收尾漏交采集（会无条件阻断裁决）"
                        "时解除阻断——不传则 collection 保持原状")
    p.add_argument("--ui-handoff",
                   help="补正用的定性 UI 放弃清单路径或字面量 not_applicable：解除 "
                        "ui_handoff_missing 压档——不传则保持原状")
    p.add_argument("--delivery",
                   help="adjudicate 阶段补正用的 delivery-manifest.json：解除 "
                        "delivery_not_provided/incomplete 压档；需 --note 写明依据")
    p.add_argument("--allow-relax", action="store_true",
                   help="允许把未通过结论升级为「通过」。默认禁止；仅在补齐探针后重跑门禁"
                        "确实得「通过」时使用，note 须写明依据——history 的 transitions 字段留痕")

    p = sub.add_parser("amend", help="登记计划修订申请")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--note", required=True)
    p.add_argument("--session", help="本会话标识")
    p.add_argument("--declaration",
                   help="修订分类声明 JSON 文件（kind + 只读凭据/范围变更信号）。"
                        "不提供则一律按 scope_change 处理（先批后动）")

    p = sub.add_parser("approve-amendment", help="放行计划修订申请")
    p.add_argument("state")
    p.add_argument("--id", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--note", required=True)

    p = sub.add_parser("ack-routing", help="确认模型路由误配理由")
    p.add_argument("state")
    p.add_argument("--phase", required=True)
    p.add_argument("--note", required=True)

    p = sub.add_parser("status", help="查看阶段状态与下一步动作")
    p.add_argument("state")

    p = sub.add_parser("check-verdict", help="裁决前置检查：block 档拒绝出具结论（rc 1）；缺证据类缺口允许受限交付，结论上限压待核实并在 limitations 给补正入口")
    p.add_argument("state")
    p.add_argument("--assumptions",
                   help="风险假设清算 JSON（reviewed + items[id/assumption/basis/falsify_action/result]）")
    p.add_argument("--regression",
                   help="回归影响面 JSON（changed_areas + candidates[basis] 或 no_impact_reason）")

    p = sub.add_parser("scan-collection", help="采集记录合规检查（禁判定字段）")
    p.add_argument("records", help="JSONL 或 JSON 数组文件")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")

    p = sub.add_parser("check-adjudication", help="裁决条目合规检查（诚实性规则）")
    p.add_argument("findings")
    p.add_argument("--collection",
                   help="本轮采集记录 JSONL/JSON 数组路径（可选）；提供时对每条 evidence_refs "
                        "做证据归因校验——引用须能对应到唯一记录 ID 或登记的证据文件："
                        "对应不上报 evidence_unattributed，命中文件内重复身份键报 "
                        "evidence_ambiguous_id（均阻断收尾）")
    p.add_argument("--require-defect-support", action="store_true",
                   help="新任务必须传（与 complete --phase adjudicate 同一开关）：确认缺陷须在 "
                        "defect_support 声明明确规则（原文+来源/适用）或业务必要性（说明+证据）；"
                        "缺失/空/仅推断/不全一律拦截（rc=1）并保留事实、提示补依据或转待确认；"
                        "建议与风险不受影响；不传保持历史兼容行为")

    args = parser.parse_args(argv)
    try:
        if args.command == "scan-collection":
            records = _load_records(args.records)
            violations = scan_collection_records(records)
            print(json.dumps({"violations": violations, "count": len(records),
                              "ok": not violations}, ensure_ascii=False, indent=2))
            return 0 if not violations else 1
        if args.command == "check-adjudication":
            findings = _load_records(args.findings)
            collection_records = (_load_records(args.collection)
                                  if getattr(args, "collection", None) else None)
            require_support = bool(getattr(args, "require_defect_support", False))
            violations = check_adjudications(
                findings, collection_records=collection_records,
                require_defect_support=require_support)
            print(json.dumps({"violations": violations, "count": len(findings),
                              "require_defect_support": require_support,
                              "ok": not [v for v in violations if not v.get("notice")]},
                             ensure_ascii=False, indent=2))
            return 0 if not [v for v in violations if not v.get("notice")] else 1

        if args.command == "init":
            result = init_state(args.state, args.task, args.session, args.model_class,
                                args.model_name, args.note, mode=args.mode)
            print(json.dumps(status(result), ensure_ascii=False, indent=2))
            return 0

        state = load(args.state)
        if args.command == "submit":
            submit(state, args.phase, args.artifact, args.model_class, args.model_name,
                   args.note, args.session, getattr(args, "inventory", None))
        elif args.command == "checkpoint":
            handoff_dir = (Path(args.handoff_dir) if args.handoff_dir
                           else Path(args.state).parent / "handoff")
            handoff_dir.mkdir(parents=True, exist_ok=True)
            checkpoint(state, args.phase, handoff_dir, args.note, args.artifact, args.session,
                       budget_ledger=getattr(args, "budget_ledger", None),
                       capabilities=getattr(args, "capabilities", None),
                       guard_state=getattr(args, "guard_state", None))
        elif args.command == "resume":
            resume(state, args.phase, args.session, args.user_confirm, args.model_class,
                   args.model_name, args.note)
        elif args.command == "approve":
            approve(state, args.phase, args.by, args.note, args.session)
        elif args.command == "reject":
            reject(state, args.phase, args.by, args.reason, args.session)
        elif args.command == "start":
            start(state, args.phase, args.session)
        elif args.command == "complete":
            complete(state, args.phase, args.note, args.session,
                     _read_json_arg(args.attack_coverage),
                     exploration=_read_exploration_args(args.exploration),
                     artifacts=args.artifacts,
                     assumptions=args.assumptions,
                     regression=args.regression,
                     collection=args.collection,
                     ui_handoff=getattr(args, "ui_handoff", None),
                     findings=getattr(args, "findings", None),
                     delivery=getattr(args, "delivery", None),
                     workspace=str(Path(args.state).resolve().parent),
                     require_defect_support=bool(getattr(args, "require_defect_support", False)))
        elif args.command == "revise":
            revise(state, args.phase,
                   attack_coverage=_read_json_arg(args.attack_coverage),
                   exploration=_read_exploration_args(args.exploration),
                   collection=args.collection,
                   ui_handoff=getattr(args, "ui_handoff", None),
                   note=args.note, session=args.session,
                   allow_relax=args.allow_relax,
                   delivery=getattr(args, "delivery", None))
        elif args.command == "amend":
            request_amendment(state, args.phase, args.by, args.note, args.session,
                              declaration=_read_json_arg(args.declaration))
        elif args.command == "approve-amendment":
            approve_amendment(state, args.id, args.by, args.note)
        elif args.command == "ack-routing":
            acknowledge_routing(state, args.phase, args.note)
        if args.command != "status":
            save(args.state, state)
        if args.command == "check-verdict":
            check = check_verdict(
                state,
                json.loads(Path(args.assumptions).read_text(encoding="utf-8-sig"))
                if getattr(args, "assumptions", None) else None,
                json.loads(Path(args.regression).read_text(encoding="utf-8-sig"))
                if getattr(args, "regression", None) else None)
            print(json.dumps(check, ensure_ascii=False, indent=2))
            return 0 if check["verdict_allowed"] else 1
        print(json.dumps(status(state), ensure_ascii=False, indent=2))
        return 0
    except OSError as error:
        print(json.dumps({'command': args.command, 'error': str(error),
                          'recovery': '文件操作异常，先只读核对已保存状态；仅见文件不代表交接成功，不自动重放'},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    except ValueError as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


def _load_records(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"file not found: {path}")
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("JSON 输入必须是数组")
        return data
    return [json.loads(line) for line in text.splitlines() if line.strip()]


if __name__ == "__main__":
    sys.exit(main())
