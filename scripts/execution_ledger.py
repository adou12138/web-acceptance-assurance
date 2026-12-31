"""Single-writer execution journal and resume summary; never executes tests or grants release."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import argparse
import tempfile

try:
    from case_data import validate as validate_design
except ImportError:
    import importlib.util
    _spec = importlib.util.spec_from_file_location("case_data", Path(__file__).with_name("case_data.py"))
    _module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_module)
    validate_design = _module.validate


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


# 枚举以 attack_coverage / adversarial_data 为单一事实源：路径类型、判据来源、发现方式
# 与方法库 ID 都从那里取，避免生产端与消费端各写一份然后悄悄漂移。
_ATTACK = _sibling("attack_coverage")
_ADV = _sibling("adversarial_data")
# 修订分类契约的单一事实源：phase_gate 与 execution_ledger 共用同一判定函数，
# 两端各判一次必然漂移（分类口径不同 = 放行口径不同）。
_AMD = _sibling("amendment_class")
ATTACK_PATH_TYPES = tuple(_ATTACK.PATH_TYPES)
ORACLE_SOURCES = tuple(_ATTACK.ORACLE_SOURCES)
ORACLE_SCOPES = tuple(_ATTACK.ORACLE_SCOPES)
DISCOVERY_MODES = tuple(_ATTACK.DISCOVERY_MODES)
METHOD_IDS = frozenset(_ADV.METHOD_IDS)

STATUSES = {"PASS", "FAIL", "BLOCKED", "NOT_RUN", "SKIPPED"}
SEVERITIES = {"blocker", "major", "normal", "minor"}
# 首屏事实的 schema 版本。报告渲染器与交付模板消费同一份 headline，
# 版本号不同即视为旧摘要（缺字段）→ 回退并如实标注，不静默按旧口径推断。
HEADLINE_SCHEMA = "ledger-headline/2"  # v1.55 R7：新增 blocked/uncovered 两组首屏字段
BUG_STATES = {"open", "in_progress", "fixed_pending_deploy", "fixed_pending_retest", "reopened", "closed"}
CAUSES = {"none", "product", "environment", "data", "automation", "unknown"}
# 证据等级门禁（对齐 blind_eval 的 grade != "E1" 不计检出）：
# result.json 可选字段 evidence_grade（E1/E2/E3）。未提供时完全兼容旧格式（不校验）；
# 提供时 PASS 必须携带 E1 证据，E2/E3 不得记 PASS。
EVIDENCE_GRADES = {"E1", "E2", "E3"}


try:
    from design_fingerprint import fingerprint as _fingerprint
except ImportError:
    import importlib.util as _iu
    _fp_spec = _iu.spec_from_file_location("design_fingerprint", Path(__file__).with_name("design_fingerprint.py"))
    _fp_module = _iu.module_from_spec(_fp_spec)
    _fp_spec.loader.exec_module(_fp_module)
    _fingerprint = _fp_module.fingerprint


def fingerprint(value):
    """内容指纹统一走 scripts/design_fingerprint.py，与 gate_checks 的 binding 同源。"""
    return _fingerprint(value)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}: nonempty string required")


def _bugs(value):
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("bug ledger must be an array or unknown (null)")
    ids = set()
    for bug in value:
        if not isinstance(bug, dict):
            raise ValueError("bug must be object")
        _text(bug.get("id"), "bug.id")
        if bug["id"] in ids or bug.get("severity") not in SEVERITIES or bug.get("status") not in BUG_STATES:
            raise ValueError("duplicate/invalid bug ID, severity or status")
        for key in ("source", "external_id"):
            if key in bug:
                _text(bug[key], "bug." + key)
        ids.add(bug["id"])
    return value


def _context(value):
    if not isinstance(value, dict):
        raise ValueError("context must be object")
    for key in ("target_url", "environment", "application_version", "dependency_mode"):
        _text(value.get(key), key)
    if value["dependency_mode"] not in {"real", "sandbox", "mock", "replay"}:
        raise ValueError("invalid context dependency_mode")
    if not isinstance(value.get("feature_flags"), dict):
        raise ValueError("feature_flags must be object")
    if not isinstance(value.get("role_scope"), list) or not value["role_scope"] or any(not isinstance(x, str) or not x.strip() for x in value["role_scope"]):
        raise ValueError("role_scope must be nonempty string array")
    return value


def _design(value):
    errors, warnings = validate_design(value)
    if errors:
        hint = ""
        if not isinstance(value, dict) or not isinstance(value.get("testcases"), list):
            hint = "；若用例来自 qa-req2testcase-generator，请改用砺衡 case-generator 重新生成（本台账只接受 case_data schema 1.0）"
        raise ValueError("invalid case design: " + "; ".join(errors) + hint)
    return {case["id"]: case for case in value["testcases"]}, warnings


def _write_json_new(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _write_json_summary(path, value, force=False):
    """summary 落盘：默认与 init 一样独占新建；--force 才原子替换。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not force:
        try:
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=True, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError as exc:
            raise FileExistsError(
                f"summary output already exists: {path}; use --force to replace atomically") from exc
        return
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=True, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


REQUIRED_GATE_CHECKS = ("S0",)
CHECK_STATUSES = {"passed", "warning", "failed"}
# 门禁报告内容绑定要求（v3 目标审计 G09）：报告必须携带 binding 声明所依据的
# design_hash / policy_version / scope / required_checks，否则保持“待核实”，
# 不得凭“status=pass + 用例数相同”推定是同一份设计。旧报告按兼容模式显式标注。
BINDING_FIELDS = ("design_hash", "policy_version", "scope", "required_checks")


def _adversarial_precondition(adversarial_gate, waiver=None, read_only=False, case_count=None):
    """对抗门禁进门条件：记录对抗结论并压结论上限（不拒绝建账，保持旧行为兼容）。

    豁免不得自授即通过：waiver 只能把上限从"待核实"降到"待核实（已豁免）"，
    且必须同时满足可机械核验的条件（read_only=True 且 case_count 不超阈），
    否则即使给了 waiver 也保持"待核实"——避免任意理由字符串跳过全部对抗。

    返回值写入 baseline.gate_precondition，由 summarize 机械压制 verdict_ceiling：
    - 提供 adversarial_gate 且 adversarial_enabled=true → 采用其 verdict_ceiling；
    - 提供但 adversarial_enabled=false（空 plan）→ 无豁免待核实；有合资格豁免则标 waived；
    - 未提供 → 无豁免待核实；有合资格豁免标 waived。
    """
    def _valid_waiver(reason):
        """豁免必须挂可机械核对的依据：只读且规模小。返回 (ok, 说明)。"""
        if not (reason and str(reason).strip()):
            return False, "未提供豁免理由"
        if not read_only:
            return False, "本轮含写操作（read_only=False）：不允许通过豁免跳过对抗"
        if case_count is None or case_count > WAIVER_MAX_CASES:
            return False, (f"本轮用例数 {case_count} 超豁免阈 {WAIVER_MAX_CASES}："
                           f"豁免仅限纯只读小任务，大任务必须执行对抗")
        return True, ""

    reason = str(waiver).strip() if waiver else ""
    ok, why = _valid_waiver(reason)
    if adversarial_gate is None:
        if ok:
            return {"adversarial_state": "waived", "adversarial_ceiling": "待核实",
                    "adversarial_waiver": reason,
                    "adversarial_reasons": [f"豁免成立（只读且 {case_count} 条 ≤ {WAIVER_MAX_CASES}）：{reason}；"
                                            "但未执行对抗，结论上限仍为待核实，不得写通过"]}
        return {"adversarial_state": "missing", "adversarial_ceiling": "待核实",
                "adversarial_reasons": ["未提供对抗门禁结论：对抗循环为产出技术结论批次的必选项；"
                                        "请运行 scripts/adversarial_gate.py（门禁默认启用）并传入 --adversarial-gate"
                                        + (f"（豁免不成立：{why}）" if reason else "")]}
    if not isinstance(adversarial_gate, dict):
        raise ValueError("adversarial gate must be a JSON object（adversarial_gate.py 的结论输出）")
    ceiling = adversarial_gate.get("verdict_ceiling")
    if ceiling not in {"通过", "待核实", "不通过"}:
        raise ValueError("adversarial gate 缺 verdict_ceiling（需为 通过/待核实/不通过）")
    enabled = adversarial_gate.get("adversarial_enabled")
    if enabled is None:
        raise ValueError("adversarial gate 缺 adversarial_enabled 标记")
    reasons = adversarial_gate.get("reasons")
    if not isinstance(reasons, list):
        raise ValueError("adversarial gate 缺 reasons 数组（须原样呈现，不得隐矞原因）")
    # 门禁被显式关闭（--no-enforce）与"对抗未启用"是两件事：前者是使用方的选择，
    # 须在交付物中声明关闭状态与理由，不能与"未登记对抗义务"混算。
    disabled = bool(adversarial_gate.get("adversarial_disabled"))
    disable_reason = adversarial_gate.get("disable_reason")
    info = {"adversarial_state": "verified" if enabled else "not_enabled",
            "adversarial_ceiling": ceiling, "adversarial_enabled": bool(enabled),
            "adversarial_reasons": list(reasons)}
    if disabled:
        info["adversarial_state"] = "disabled"
        info["adversarial_disabled"] = True
        info["adversarial_disable_reason"] = disable_reason
        # 关闭门禁只是"未启用对抗"，不得掩盖门禁已算出的更严结论：
        # 门禁算出"不通过"（存在已确认未闭环的 blocker/major）时，关闭状态
        # 不得把它降级为"待核实"。取更严者：通过 < 待核实 < 不通过。
        info["adversarial_ceiling"] = _strictest(ceiling, "待核实")
        info["adversarial_reasons"] = list(reasons) + [
            "对抗门禁已显式关闭（--no-enforce）："
            + (f"关闭理由：{disable_reason}；" if disable_reason else "未提供关闭理由；")
            + "关闭状态与理由须在交付物中原样呈现，未声明不得视为默认同意；"
              "关闭只解除「对抗未启用」的阻断，不放松门禁已算出的结论——"
              f"本轮对抗上限为{info['adversarial_ceiling']}"]
        return info
    if not enabled:
        # 空 plan 送到门禁（对抗义务未登记）不得当作已完成对抗。
        # 但"对抗未启用"只解除"对抗必选"的阻断，不得把门禁或基础 gate
        # 已算出的更严结论降级——取更严者：通过 < 待核实 < 不通过。
        if ok:
            info["adversarial_state"] = "waived"
            info["adversarial_ceiling"] = _strictest(ceiling, "待核实")  # 豁免不得抬高到通过
            info["adversarial_waiver"] = reason
            info["adversarial_reasons"] = list(reasons) + [
                f"豁免成立（只读且 {case_count} 条）：{reason}；但对抗未执行，"
                f"本轮对抗上限为{info['adversarial_ceiling']}"]
        else:
            info["adversarial_ceiling"] = _strictest(ceiling, "待核实")
            info["adversarial_reasons"] = list(reasons) + [
                f"对抗未启用（adversarial_enabled=false）且豁免不成立：本轮对抗上限为{info['adversarial_ceiling']}"
                + (f"（{why}）" if reason else "")]
    return info


_GATE_INPUTS_ORDER = ("phase_state", "batches", "gate_report", "attack_coverage")


def _gate_input_gaps(gate_inputs):
    """把「未提供」拆成两类：压上限的缺口，与已由三阶段闸门承担的委派项。

    返回 `{"missing": [...], "delegated": [...]}`。两者都记「未提供」这一事实，
    区别只在**是否有替代承担者**：

    - **走了三阶段流程**（本轮提供了 phase_state）：阶段完整性、跳间校验、攻击
      覆盖三项职责都由 phase_gate 承担——它的 submit 强制校验评审/用例/对抗 plan
      三件交接产物，execute 阶段收尾强制交攻击覆盖结论。此时台账再索要
      --batches/--gate-report/--attack-coverage 就是**同一职责计两次缺失**，会把
      合法三阶段流程误压成待核实。这三项列入 `delegated`：不作为缺口压上限，
      但必须在首屏如实披露「未单独提供、由闸门承担」，不得写成「均已提供」。
    - **旧工作流**（未提供 phase_state）：三阶段闸门未走，按专家入口契约须压
      待核实；跳间校验与攻击覆盖的适用入口只有 --batches/--gate-report/
      --attack-coverage，缺任一即记缺口。

    对抗门禁不在此列：它的缺失由 _adversarial_precondition 单独判定并留痕
    （adversarial_state / adversarial_reasons），此处重复计会让同一个缺口
    出现两套原因码。
    """
    phase_ran = bool(gate_inputs.get("phase_state"))
    missing, delegated = [], []
    for name in _GATE_INPUTS_ORDER:
        if gate_inputs.get(name):
            continue
        if phase_ran and name != "phase_state":
            delegated.append(name)
        else:
            missing.append(name)
    return {"missing": missing, "delegated": delegated}


def _gate_inputs_present(baseline):
    """本轮各项门禁证据是否**提供过**（提供 ≠ 合格，合格由 gate_precondition 判）。

    新基线直接读 `gate_inputs_present`。该键是 v1.45.0 新增，旧基线没有——此时
    按 `gate_precondition` 里已成立的判定结果回退推导：那里留着「提供过且合格」
    的证据（batches_closed / gate_report_status / phase_state / attack 结论）。
    回退只认已写入的判定结果，不做推断：字段缺失一律按未提供，宁可报缺口也
    不臆造"提供过"。这样旧轮次既不会因版本升级被误报缺证据，也不会因升级被
    凭空抹平真实缺口。
    """
    recorded = baseline.get("gate_inputs_present")
    if isinstance(recorded, dict):
        return {name: bool(recorded.get(name)) for name in _GATE_INPUTS_ORDER}
    gate = baseline.get("gate_precondition") or {}
    return {
        "phase_state": gate.get("phase_state") in {"complete", "incomplete"},
        "batches": gate.get("batches_closed") is True,
        "gate_report": gate.get("gate_report_status") in {"pass", "warning"},
        "attack_coverage": (gate.get("attack_coverage_ceiling") is not None
                            or gate.get("attack_plan_check_state") is not None),
    }


# 缺失输入的中文说明（收尾披露用）。对抗门禁缺失另有 _adversarial_precondition
# 的专门文案，此处只补充其余四项，不重复对抗门禁的理由。
_MISSING_INPUT_LABELS = {
    "phase_state": "三阶段闸门状态（--phase-state）",
    "batches": "批次闭环校验（--batches）",
    "gate_report": "设计门禁报告（--gate-report）",
    "attack_coverage": "攻击面覆盖结论（--attack-coverage）",
}


def _gate_precondition(batches, gate_report, design_ids=None, design=None):
    """校验第 2→3 跳进门条件。design_ids 为用例 ID 集合；design 为完整用例对象（用于内容绑定）。

    两者均为可选，未提供时保持旧行为。只接受与设计绑定的完整载荷：仅有 status 的最小
    JSON、空 checks、覆盖条数不符、未登记所辖用例的空批次都不能解锁执行。
    """
    design_id_set = {str(x) for x in design_ids} if design_ids is not None else None
    info = {}
    if batches is not None:
        if not isinstance(batches, dict) or not isinstance(batches.get("batches"), list) or not batches["batches"]:
            raise ValueError("batches must be a batch state object with a nonempty batches array")
        bad = [str(b.get("unit_id", "?")) for b in batches["batches"]
               if not isinstance(b, dict) or b.get("status") != "done" or b.get("gate") not in {"pass", "waived"}]
        if bad:
            raise ValueError("design gate not closed: " + ", ".join(bad) + "（批次未完成或门禁未通过）")
        unregistered = [str(b.get("unit_id", "?")) for b in batches["batches"]
                        if not [x for x in (b.get("case_ids") or []) if str(x).strip()]]
        if unregistered:
            raise ValueError("batches 未登记所辖用例: " + ", ".join(unregistered) + "（空批次不得计入闭环）")
        covered = {str(x) for b in batches["batches"] for x in b["case_ids"]}
        if design_id_set is not None:
            uncovered, extra = sorted(design_id_set - covered), sorted(covered - design_id_set)
            if uncovered or extra:
                raise ValueError("batches.case_ids 与设计用例不一致：未登记 " + str(uncovered[:10]) + "，设计外 " + str(extra[:10]))
        info["batches_closed"] = True
        info["batches_case_count"] = len(covered)
    if gate_report is not None:
        if not isinstance(gate_report, dict) or gate_report.get("status") not in {"pass", "warning"}:
            raise ValueError("gate report must be pass/warning; fail or missing status blocks execution")
        checks = gate_report.get("checks")
        if not isinstance(checks, list) or not checks:
            raise ValueError("gate report must carry a nonempty checks array（仅有 status 不足以证明门禁已跑）")
        malformed = [str(i) for i, c in enumerate(checks)
                     if not isinstance(c, dict) or not str(c.get("id", "")).strip() or c.get("status") not in CHECK_STATUSES]
        if malformed:
            raise ValueError("gate report checks 不完整（需 id 与 passed/warning/failed）：索引 " + ", ".join(malformed))
        failed = [str(c["id"]) for c in checks if c["status"] == "failed"]
        if failed:
            raise ValueError("gate report has failed checks: " + ", ".join(failed))
        passed_ids = {str(c["id"]) for c in checks if c["status"] == "passed"}
        absent = [gid for gid in REQUIRED_GATE_CHECKS if gid not in passed_ids]
        if absent:
            raise ValueError("gate report 缺少必过检查项: " + ", ".join(absent) + "（结构校验未通过不得执行）")
        counts = gate_report.get("counts")
        if not isinstance(counts, dict) or not isinstance(counts.get("testcases"), int):
            raise ValueError("gate report 缺少 counts.testcases，无法与设计条数绑定")
        if design_id_set is not None and counts["testcases"] != len(design_id_set):
            raise ValueError(f"gate report 覆盖 {counts['testcases']} 条与设计 {len(design_id_set)} 条不一致（可能不是同一份用例）")
        info["gate_report_status"] = gate_report["status"]
        info["gate_report_case_count"] = counts["testcases"]
        # —— 内容绑定校验（G09）——
        binding = gate_report.get("binding")
        if not isinstance(binding, dict):
            info["binding_verdict"] = "待核实"
            info["binding_missing"] = ["binding（缺内容绑定声明，旧报告兼容模式）"]
            info["binding_compat"] = True
        else:
            missing = [f for f in BINDING_FIELDS if f not in binding]
            if missing:
                raise ValueError("gate report binding 缺字段: " + ", ".join(missing))
            expected_hash = fingerprint(design) if design is not None else None
            if expected_hash is not None and binding["design_hash"] != expected_hash:
                raise ValueError("gate report binding.design_hash 与设计内容不一致（不是同一份用例/报告）")
            _rc = binding["required_checks"]
            if isinstance(_rc, list):
                declared_checks = {str(c.get("id")) if isinstance(c, dict) else str(c) for c in _rc}
            else:
                raise ValueError("gate report binding.required_checks 必须为数组")
            if declared_checks != passed_ids:
                # 声明的必过项必须恰好等于实际 passed 集合的子集关系：报告声明的必过项缺一不可
                absent = sorted(declared_checks - passed_ids)
                if absent:
                    raise ValueError("gate report binding 声明必过项未通过: " + ", ".join(absent))
            scope = binding.get("scope")
            if design is not None and not isinstance(scope, list):
                raise ValueError("gate report binding.scope 必须为数组")
            info["binding_verdict"] = "已绑定"
            info["binding_missing"] = []
            info["binding_compat"] = False
            info["binding_policy_version"] = binding["policy_version"]
    return info


WORKSPACE_GITIGNORE = [
    "# 砺衡工作区自动生成（凭据与体积产物不入库；需归档的证据请显式 git add -f）",
    ".auth/",
    "*.storage.json",
    "*.png", "*.jpg", "*.jpeg", "*.webm", "*.har", "*.zip", "*.log",
]


def _ensure_gitignore(workspace):
    """工作区自动写 .gitignore（借鉴 figma init_workdir：只追加缺失行，不覆盖已有内容）。"""
    path = workspace / ".gitignore"
    existing = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    lines = list(existing)
    for line in WORKSPACE_GITIGNORE:
        if line not in existing:
            lines.append(line)
    if lines != existing:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _attack_precondition(attack_coverage):
    """攻击面覆盖进门条件：密度/判据独立性不达标时压结论上限。

    attack_coverage 为 scripts/attack_coverage.py 的结论输出；不传时返回空字典，
    baseline 结构保持旧样（向后兼容）。只认该脚本机械算出的 verdict_ceiling，
    不接受人工改写的"已充分覆盖"声明。

    存在目的：154 项真实测试里 143 项走正向路径、surf 关联 0、方法标注 0，
    最终只产出 4 条 FAIL——
    "铺得全"曾冒充"打得深"，此处在建账阶段就把它分开计。
    """
    if attack_coverage is None:
        return {}
    if not isinstance(attack_coverage, dict):
        raise ValueError("attack_coverage must be a JSON object（attack_coverage.py 的结论输出）")
    ceiling = attack_coverage.get("verdict_ceiling")
    if ceiling not in {"通过", "待核实", "不通过"}:
        raise ValueError("attack_coverage 缺 verdict_ceiling（需为 通过/待核实/不通过；"
                         "请确认传的是 scripts/attack_coverage.py 的结论 JSON，"
                         "而不是探索门禁/其它覆盖文件）")
    gaps = attack_coverage.get("gaps")
    if not isinstance(gaps, list):
        raise ValueError("attack_coverage 缺 gaps 数组（须原样呈现，不得隐矞缺口）")
    info = {
        "attack_coverage_ceiling": ceiling,
        "attack_density": attack_coverage.get("attack_density"),
        "attack_gaps": list(gaps),
    }
    # 弱化调用留痕：与 phase_gate._attack_check 同一口径——未做 plan 交叉核对
    # （未提供 plan 或风险面集合为空）时，攻击面覆盖结论无法证明与计划对过账。
    # 压上限而非拒绝文件，与其余门禁口径一致。
    plan_state = attack_coverage.get("plan_check_state")
    if plan_state is not None and plan_state != "checked":
        info["attack_coverage_ceiling"] = _strictest(ceiling, "待核实")
        info["attack_plan_check_state"] = plan_state
        info["attack_reasons"] = [
            "攻击覆盖未与 plan 交叉核对（plan_check_state=%s）：属弱化调用，"
            "结论上限压待核实" % plan_state]
    if "atk_checked" in attack_coverage:
        info["attack_atk_checked"] = bool(attack_coverage.get("atk_checked"))
    # 判据版本留痕：同一份台账在不同判据版本下可能得到不同上限（v1.44 判通过与
    # v1.45 判待核实就属此类）。归档与复盘要能回答"这条结论是哪一版判的"，
    # 所以把产出方自带的版本原样记进前置条件，缺失记 None 而不是猜一个。
    version = attack_coverage.get("tool_version")
    info["attack_tool_version"] = str(version) if version is not None else None
    schema = attack_coverage.get("schema")
    info["attack_schema"] = str(schema) if schema is not None else None
    return info


def _phase_precondition(phase_state):
    """三阶段闸门进门条件：未走完放行流程时压结论上限。

    只认机械事实：三阶段均 done、无未批准修订、无未消费交接；legacy 同会话
    approve 仍压上限。模型/思考强度只有建议作用，路由差异不进 phase_reasons。
    """
    if phase_state is None:
        return {}
    if not isinstance(phase_state, dict):
        raise ValueError("phase_state 必须是 JSON 对象（phase_gate.py 状态文件）")
    phases = phase_state.get("phases")
    if phases is not None and not isinstance(phases, dict):
        raise ValueError("phase_state.phases 必须是对象（phase_gate.py 状态文件）")
    # 明确区分「未提供状态文件」与「提供了文件但格式不对/流程未走」：
    # 若一个已识别字段都没有（如误把探索门禁 gate JSON 当阶段状态），直接拒绝，
    # 不能静默解释成“阶段状态为 None、流程未走”。
    if not (set(phase_state) & {"phases", "mode", "amendments", "awaiting_session_for"}):
        raise ValueError("phase_state 格式不符：缺 phases/mode/amendments 等阶段状态字段，"
                         "疑似传入了探索门禁/覆盖结论等其它 JSON；请传 phase_gate.py 状态文件")
    reasons = []
    if not isinstance(phases, dict):
        reasons.append("已提供阶段状态但缺少 phases 映射：无法核对流程是否走过（并非未提供状态文件）")
        phases = {}
    for phase in ("plan", "execute", "adjudicate"):
        status = (phases.get(phase) or {}).get("status")
        if status != "done":
            reasons.append(f"阶段 {phase} 状态为 {status}，未走完提交-放行-开始-完成流程")
    for amendment in phase_state.get("amendments") or []:
        # 修订分类契约与 phase_gate 共用（scripts/amendment_class.py 单一事实源）：
        # 判定走同一个 is_blocking()——类别决定"需不需要先批"，状态决定"批了没有"。
        # 只有未批准的范围变更（scope_change）阻断；只读观察（readonly_lead）
        # 凭据齐备即可执行，不压结论上限——否则如实登记只读线索反被惩罚。
        if _AMD.is_blocking(amendment):
            kind = str(amendment.get("kind") or "scope_change")
            reasons.append(f"阶段修订 {amendment.get('id')} 未获批准"
                           f"（分类：{kind}）：{amendment.get('note')}")
    # 跨会话交接：legacy 同会话approve 属旧路径，结论不高于待核实；
    # 新授权同会话 resume 记 same_session_authorized，不在此列。
    for phase, entry in phases.items():
        approval = (entry or {}).get("approval") or {}
        if approval.get("mode") == "same_session":
            reasons.append(f"阶段 {phase} 为同会话放行：未跨会话交接（legacy approve 路径）")
    waiting_for = phase_state.get("awaiting_session_for")
    if waiting_for:
        reasons.append(f"交接未消费：阶段 {waiting_for} 仍等待用户授权 resume")
    return {"phase_state": "incomplete" if reasons else "complete",
            "phase_ceiling": "待核实" if reasons else None,
            "phase_reasons": reasons}


def _write_entry_refs(entry):
    """写台账条目的可关联引用集合（条目 ID 与显式关联字段）。"""
    refs = {str(entry.get("id") or "")}
    for key in ("linked_records", "linked_tc", "linked_ac", "case_id", "attempt_id"):
        value = entry.get(key)
        if isinstance(value, list):
            refs.update(str(x) for x in value)
        elif value:
            refs.add(str(value))
    refs.discard("")
    return refs


def _readonly_write_crosscheck(phase_state, write_ops_ledger):
    """只读修订 × 写台账交叉核对（N8）。

    只对**显式提供了 `linked_records`** 的 `approved_readonly` 修订做机械对账：
    关联到写台账中 caution/danger 级别的写记录 → 压待核实并首屏披露。

    不罚诚实：写台账缺失、或修订未显式关联条目 → 只披露「未做机械对账」，
    不压上限。时间窗/会话兜底关联仅作线索，不作为压档依据。
    """
    out = {"state": "not_checked", "mismatches": [], "not_linked": [], "notice": None}
    if not isinstance(phase_state, dict):
        return out
    readonly = [a for a in (phase_state.get("amendments") or [])
                if isinstance(a, dict) and a.get("kind") == "readonly_lead"
                and a.get("status") == "approved_readonly"]
    if not readonly:
        return out
    if write_ops_ledger is None:
        out["state"] = "not_checked"
        out["notice"] = "存在 approved_readonly 修订，但未提供写操作台账，未做机械对账（只披露不压档）"
        return out
    entries = [e for e in (write_ops_ledger.get("entries") or []) if isinstance(e, dict)]
    entry_refs = [(e, _write_entry_refs(e)) for e in entries]
    not_linked, mismatches = [], []
    for am in readonly:
        links = {str(x) for x in (am.get("linked_records") or [])}
        if not links:
            not_linked.append(str(am.get("id") or "?"))
            continue
        for entry, refs in entry_refs:
            if refs & links and str(entry.get("safetyLevel") or "") in ("caution", "danger"):
                mismatches.append({"amendment": str(am.get("id") or "?"),
                                   "write_entry": str(entry.get("id") or "?"),
                                   "safetyLevel": str(entry.get("safetyLevel"))})
    out["not_linked"] = not_linked
    out["mismatches"] = mismatches
    if mismatches:
        out["state"] = "mismatch"
    elif not_linked:
        out["state"] = "not_linked"
    else:
        out["state"] = "ok"
    return out


def initialize(workspace, design, context, round_id, known_issues=None, batches=None, gate_report=None,
               adversarial_gate=None, adversarial_waiver=None, phase_state=None,
               attack_coverage=None, blocked_faces=None, data_shapes=None):
    cases, warnings = _design(design)
    _context(context)
    _text(round_id, "round_id")
    _bugs(known_issues)
    gate_precondition = _gate_precondition(batches, gate_report, list(cases), design)
    # 只读豁免条件从 context.dependency_mode 与用例数机械判定，不信理由文本
    read_only = context.get("dependency_mode") in {"replay", "mock"}
    # D8：自主模式不再使用 --adversarial-waiver。豁免本身只把上限措辞改成「已豁免」，
    # 上限仍是待核实；它唯一作用是跳过对抗计划，而只读自主任务本就不可能拿到通过，
    # 继续接受豁免只会让记录看起来像"人工批过"。抑制但留痕，不静默删除参数——
    # gated 模式保持既有行为。
    autonomous = (phase_state or {}).get("mode") == "autonomous"
    suppressed_waiver = adversarial_waiver if autonomous else None
    gate_precondition.update(_adversarial_precondition(
        adversarial_gate, None if autonomous else adversarial_waiver,
        read_only=read_only, case_count=len(cases)))
    if suppressed_waiver:
        gate_precondition["adversarial_waiver_suppressed"] = str(suppressed_waiver).strip()
        gate_precondition["adversarial_waiver_suppressed_reason"] = (
            "自主模式不使用 --adversarial-waiver：豁免只改措辞不改上限（仍待核实），"
            "留痕以便人工复核该豁免未被使用")
    gate_precondition.update(_phase_precondition(phase_state))
    gate_precondition.update(_attack_precondition(attack_coverage))
    # 缺失即留痕：可选参数缺失时不再"保持旧行为无痕迹"，而是逐项记录，
    # 收尾据此披露并压上限（与对抗门禁缺失同口径）。
    # 记录的只是「本轮未提供」，不预判上游产物是否合格——最终判定看收尾复核。
    # 「另记」：缺口不混进 gate_precondition（那是门禁判定结果），单独冻结在
    # baseline 顶层，收尾据此刷新。
    gate_inputs_present = {"phase_state": phase_state is not None,
                           "batches": batches is not None,
                           "gate_report": gate_report is not None,
                           "attack_coverage": attack_coverage is not None}
    gaps = _gate_input_gaps(gate_inputs_present)
    missing_inputs = gaps["missing"]
    delegated_inputs = gaps["delegated"]
    workspace = Path(workspace)
    if not workspace.parent.is_dir():
        raise ValueError("workspace parent must already exist")
    workspace.mkdir(exist_ok=False)
    baseline = {"schema_version": "1.0", "round_id": round_id, "created_at": _now(), "design_hash": fingerprint(design), "context_hash": fingerprint(context), "context": context, "case_ids": list(cases), "known_issues": known_issues, "design_warnings": warnings, "gate_precondition": gate_precondition, "gate_inputs_present": gate_inputs_present, "missing_inputs": missing_inputs, "delegated_inputs": delegated_inputs, "autonomous_mode": autonomous}
    # R8（v1.55）：执行期阻断面在建账时登记——面名/原因/替代通道/状态。
    # 缺失只披露不阻断；「留待手动核验」不算已安排（无替代通道与责任人）。
    if blocked_faces:
        if not isinstance(blocked_faces, list):
            raise ValueError("blocked_faces 必须为数组")
        for i, face in enumerate(blocked_faces):
            if not isinstance(face, dict) or not str(face.get("name") or "").strip():
                raise ValueError(f"blocked_faces[{i}]: 须为含非空 name 的对象")
            if not str(face.get("reason") or "").strip():
                raise ValueError(f"blocked_faces[{i}].reason: nonempty string required")
        baseline["blocked_faces"] = blocked_faces
    # S9（v1.56）：恶劣数据形状在建账时登记（不复用 input-inventory——那是材料消费，
    # 不是测试数据形状）。impossible 项进 headline.uncovered，与 blocked 同权披露。
    if data_shapes:
        baseline["data_shapes"] = _validate_data_shapes(data_shapes)
    _write_json_new(workspace / "cases.snapshot.json", design)
    _write_json_new(workspace / "baseline.json", baseline)
    (workspace / "events.jsonl").touch(exist_ok=False)
    _ensure_gitignore(workspace)
    return baseline


@contextmanager
def _lock(workspace):
    path = Path(workspace) / ".writer.lock"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ValueError("writer lock exists; inspect prior writer before manual recovery")
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        yield
    finally:
        path.unlink()


def _baseline(workspace):
    workspace = Path(workspace)
    baseline = json.loads((workspace / "baseline.json").read_text(encoding="utf-8-sig"))
    snapshot = json.loads((workspace / "cases.snapshot.json").read_text(encoding="utf-8-sig"))
    if fingerprint(snapshot) != baseline["design_hash"] or fingerprint(baseline["context"]) != baseline["context_hash"]:
        raise ValueError("baseline/snapshot integrity mismatch")
    return baseline


def _evidence_issue(event, evidence, path, actual):
    """把哈希失配转成可操作诊断；不放松完整性校验，不把改动后的证据判回 PASS。"""
    issue = {
        "case_id": event.get("case_id"),
        "attempt_id": event.get("attempt_id"),
        "path": str(path),
        "expected_sha256": evidence.get("sha256"),
        "actual_sha256": actual,
        "reason": "missing_or_unreadable" if actual is None else "hash_mismatch",
        "hint": ("证据文件不存在或不可读；请恢复原文件，或重新采集并另存登记"
                 if actual is None else
                 "追加内容请另存为新证据文件并登记；不要改写已登记哈希的观察文件"),
    }
    if actual is not None:
        try:
            recorded = datetime.fromisoformat(str(event.get("timestamp", "")).replace("Z", "+00:00"))
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if modified > recorded:
                issue["reason"] = "modified_after_record"
        except (OSError, TypeError, ValueError):
            pass
    return issue


def read_events(workspace):
    supplied = Path(workspace)
    path = supplied if supplied.is_file() else supplied / "events.jsonl"
    events, seen = [], set()
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("event not object")
            digest = event.get("digest")
            content = {k: v for k, v in event.items() if k != "digest"}
            if digest != fingerprint(content):
                raise ValueError("event digest mismatch")
            if event.get("seq") != number or event.get("previous") != (events[-1]["digest"] if events else None):
                raise ValueError("journal chain mismatch")
            key = (event.get("attempt_id"), event.get("kind"))
            if key in seen or event.get("kind") not in {"BEGIN", "FINISH"}:
                raise ValueError("duplicate/invalid journal event")
            seen.add(key)
            events.append(event)
        except Exception as exc:
            raise ValueError(f"journal line {number} invalid: {exc}") from exc
    return events


def _compatible(workspace, design, context):
    cases, warnings = _design(design)
    _context(context)
    baseline = _baseline(workspace)
    same = baseline["design_hash"] == fingerprint(design) and baseline["context_hash"] == fingerprint(context)
    return baseline, cases, warnings, same


def _append(workspace, events, kind, payload):
    for event in events:
        if event["attempt_id"] == payload["attempt_id"] and event["kind"] == kind:
            old = {k: event[k] for k in payload}
            if old != payload:
                raise ValueError("conflicting duplicate attempt event; original retained")
            return event
    content = dict(payload, kind=kind, timestamp=_now(), seq=len(events) + 1, previous=events[-1]["digest"] if events else None)
    event = dict(content, digest=fingerprint(content))
    with (Path(workspace) / "events.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return event


def _append_many(workspace, events, items):
    """一次性追加多条事件（record-batch 用）。

    先在同一份内存事件链上排好序、算好 digest，再一次性写文件并 fsync——
    批次要么整批落盘，要么一条不落，不产生半批。重复事件按 _append 同口径处理：
    内容相同视为幂等跳过，内容冲突直接拒绝。
    """
    work = list(events)
    appended = []
    for kind, payload in items:
        existing = next((e for e in work
                         if e["attempt_id"] == payload["attempt_id"] and e["kind"] == kind), None)
        if existing:
            old = {k: existing[k] for k in payload}
            if old != payload:
                raise ValueError("conflicting duplicate attempt event; original retained")
            continue
        content = dict(payload, kind=kind, timestamp=_now(), seq=len(work) + 1,
                       previous=work[-1]["digest"] if work else None)
        event = dict(content, digest=fingerprint(content))
        work.append(event)
        appended.append(event)
    if appended:
        with (Path(workspace) / "events.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            for event in appended:
                stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    return appended


# ---------------------------------------------------------------------------
# 批次台账（D8）：begin-batch 先声明，record-batch 再整批写入。
# 声明放在 workspace/batches.jsonl，而不是 events.jsonl——events 的既有契约是
# 只允许 BEGIN/FINISH（read_events/summarize/attack_coverage 都按此消费），
# 混入第三种事件会破坏既有消费者。批次结果本身仍逐条落成 BEGIN/FINISH，
# 审计链与逐条执行完全一致。
# ---------------------------------------------------------------------------
BATCH_LOG = "batches.jsonl"
BATCH_RESULT_KEYS = {
    "batch_id", "write", "probe_id", "intended_action",
    "attempt_id", "case_id", "status", "actual", "evidence_paths", "assertions",
    "cause", "bug_ids", "cleanup", "evidence_grade", "attack",
}


def read_batch_events(workspace):
    path = Path(workspace) / BATCH_LOG
    if not path.is_file():
        return []
    events, seen = [], set()
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("batch event not object")
            digest = event.get("digest")
            content = {k: v for k, v in event.items() if k != "digest"}
            if digest != fingerprint(content):
                raise ValueError("batch event digest mismatch")
            if event.get("seq") != number or event.get("previous") != (events[-1]["digest"] if events else None):
                raise ValueError("batch journal chain mismatch")
            batch_id = event.get("batch_id")
            if not isinstance(batch_id, str) or not batch_id.strip() or batch_id in seen:
                raise ValueError("invalid/duplicate batch_id")
            seen.add(batch_id)
            events.append(event)
        except Exception as exc:
            raise ValueError(f"batch journal line {number} invalid: {exc}") from exc
    return events


def _batch_declaration(workspace, batch_id):
    for event in read_batch_events(workspace):
        if event["batch_id"] == batch_id:
            return event
    return None


def _normalize_batch_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("begin-batch 计划必须是 JSON 对象：{\"batch_id\": ..., \"probes\"/\"cases\": [...]}")
    batch_id = plan.get("batch_id")
    _text(batch_id, "batch_id")
    batch_id = batch_id.strip()
    probes = plan.get("probes")
    cases = plan.get("cases")
    if probes is None and cases is None:
        raise ValueError("begin-batch 需要 probes 或 cases 至少一项：先声明这一批要做什么")
    if probes is not None:
        if not isinstance(probes, list) or any(not isinstance(p, str) or not p.strip() for p in probes):
            raise ValueError("probes 必须为非空字符串数组（如 [\"P-01\", ...]）")
        probes = [p.strip() for p in probes]
    if cases is not None:
        if not isinstance(cases, list) or not cases:
            raise ValueError("cases 必须为非空数组")
        normalized = []
        for i, item in enumerate(cases):
            if isinstance(item, str):
                item = {"case_id": item}
            if not isinstance(item, dict):
                raise ValueError(f"cases[{i}]: 须为对象或 case_id 字符串")
            case_id = item.get("case_id")
            _text(case_id, f"cases[{i}].case_id")
            record = dict(item)
            record["case_id"] = case_id.strip()
            normalized.append(record)
        cases = normalized
    return {"batch_id": batch_id, "probes": probes, "cases": cases}


def begin_batch(workspace, design, context, plan):
    """声明一个批次（先记后做，批次粒度）。

    返回 batch_id；同一 workspace 内 batch_id 不得重复。cases 里的 case_id 必须
    存在于本轮设计——声明一批不存在的用例没有意义。probes 只登记，不在此处
    与对抗 plan 强绑定（它们由 attack_coverage 侧核对）。
    """
    batch = _normalize_batch_plan(plan)
    with _lock(workspace):
        baseline, cases, _, same = _compatible(workspace, design, context)
        if not same:
            raise ValueError("stale design/context: 批次声明不得使用过期设计")
        if batch["cases"] is not None:
            for item in batch["cases"]:
                if item["case_id"] not in cases:
                    raise ValueError(f"begin-batch 声明了未知用例 {item['case_id']}：不在本轮设计内")
        if _batch_declaration(workspace, batch["batch_id"]):
            raise ValueError(f"batch_id {batch['batch_id']} 已声明：不得重复声明，换一个 batch_id 或沿用原批次")
        events = read_batch_events(workspace)
        content = {"batch_id": batch["batch_id"], "round_id": baseline["round_id"],
                   "probes": batch["probes"], "cases": batch["cases"],
                   "declared_at": _now(), "seq": len(events) + 1,
                   "previous": events[-1]["digest"] if events else None}
        event = dict(content, digest=fingerprint(content))
        with (Path(workspace) / BATCH_LOG).open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return {"batch_id": batch["batch_id"], "declared_at": content["declared_at"],
                "probes": len(batch["probes"] or []), "cases": len(batch["cases"] or [])}


def _batch_results(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return payload["results"]
    raise ValueError("record-batch 结果文件必须是数组，或 {\"batch_id\": ..., \"results\": [...]}")


def record_batch(workspace, design, context, payload):
    """整批写入执行结果：校验与逐条 finish 完全一致，任何一条不合法整批拒绝。

    批次边界即「先记后做」的保留点：每条结果必须带 batch_id，且该 batch_id 必须
    先经 begin-batch 声明；没有声明就批写一律拒绝。写操作用例（write=true）
    不得批写——写操作必须逐条 begin/finish 以保证副作用可对账。
    """
    items = _batch_results(payload)
    if not items:
        raise ValueError("record-batch 结果为空：空批次不写入")
    errors = []
    batch_ids = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(f"[{index}] 结果必须是对象")
            continue
        batch_id = item.get("batch_id")
        if not isinstance(batch_id, str) or not batch_id.strip():
            errors.append(f"[{index}] 缺少 batch_id：批次结果必须标明所属批次")
        else:
            batch_ids.add(batch_id.strip())
        if item.get("write") is True:
            errors.append(f"[{index}] {item.get('case_id') or item.get('attempt_id') or '?'} "
                          "为写操作用例（write=true）：不得批写，须逐条 begin/finish 以对账副作用")
        unknown = set(item) - BATCH_RESULT_KEYS
        if unknown:
            errors.append(f"[{index}] 含未知字段 {sorted(unknown)}；批次结果字段须与逐条 finish 一致"
                          f"（另可带 batch_id/write/probe_id/intended_action）")
    if len(batch_ids) > 1:
        errors.append(f"一次 record-batch 只能写一个批次：发现 {sorted(batch_ids)}")
    if errors:
        raise ValueError("批次校验失败，整批拒绝（未写入任何一条）：\n" + "\n".join(errors))
    batch_id = next(iter(batch_ids))

    with _lock(workspace):
        baseline, cases, _, same = _compatible(workspace, design, context)
        if not same:
            raise ValueError("stale design/context: 批次结果不得写入过期设计")
        declaration = _batch_declaration(workspace, batch_id)
        if declaration is None:
            raise ValueError(f"batch_id {batch_id} 未经 begin-batch 声明：先声明再做，批次不得无名写入")
        declared_cases = None
        if declaration.get("cases"):
            declared_cases = {item["case_id"] for item in declaration["cases"]}
        events = read_events(workspace)
        errors, prepared = [], []
        seen_attempts = set()
        for index, item in enumerate(items):
            attempt_id = item.get("attempt_id")
            case_id = item.get("case_id")
            if not isinstance(attempt_id, str) or not attempt_id.strip():
                errors.append(f"[{index}] 缺少 attempt_id")
                continue
            attempt_id = attempt_id.strip()
            if attempt_id in seen_attempts:
                errors.append(f"[{index}] attempt_id {attempt_id} 在本批内重复")
                continue
            seen_attempts.add(attempt_id)
            if not isinstance(case_id, str) or not case_id.strip():
                errors.append(f"[{index}] 缺少 case_id")
                continue
            case_id = case_id.strip()
            if case_id not in cases:
                errors.append(f"[{index}] 未知 case_id {case_id}")
                continue
            if declared_cases is not None and case_id not in declared_cases:
                errors.append(f"[{index}] case_id {case_id} 不在 batch {batch_id} 的声明清单内")
                continue
            # 与 begin() 同口径：同一用例已有未完成 attempt 时不得再开新 attempt。
            finished = {e["attempt_id"] for e in events if e["kind"] == "FINISH"}
            if any(e.get("case_id") == case_id and e["kind"] == "BEGIN"
                   and e["attempt_id"] not in finished and e["attempt_id"] != attempt_id
                   for e in events):
                errors.append(f"[{index}] 用例 {case_id} 存在未完成 attempt，须先对账副作用")
                continue
            try:
                payload_item = _assemble_finish(
                    attempt_id, case_id, cases[case_id],
                    item.get("status"), item.get("actual"), item.get("evidence_paths"),
                    item.get("assertions"), item.get("cause"), item.get("bug_ids"),
                    item.get("cleanup"), evidence_grade=item.get("evidence_grade"),
                    attack=item.get("attack"), round_id=baseline["round_id"])
            except ValueError as exc:
                errors.append(f"[{index}] {case_id}/{attempt_id}: {exc}")
                continue
            # 身份一致：已有 BEGIN 的 attempt 只能收尾到同一个 case_id。
            # 否则会出现 BEGIN(A)/FINISH(B) 的合法哈希链——B 被计为完成，
            # A 的未完成 attempt 却阻塞重试保护，副作用对账语义被破坏。
            existing_begin = next((e for e in events
                                   if e["kind"] == "BEGIN" and e["attempt_id"] == attempt_id), None)
            if existing_begin is not None and existing_begin.get("case_id") != case_id:
                errors.append(
                    f"[{index}] attempt_id {attempt_id} 已由 BEGIN 绑定到用例 "
                    f"{existing_begin.get('case_id')}：不得跨用例收尾，换新 attempt_id "
                    "或先对账原 attempt")
                continue
            has_begin = existing_begin is not None
            prepared.append((attempt_id, case_id, item, payload_item, has_begin))
        if errors:
            raise ValueError("批次校验失败，整批拒绝（未写入任何一条）：\n" + "\n".join(errors))
        append_items = []
        for attempt_id, case_id, item, payload_item, has_begin in prepared:
            if not has_begin:
                append_items.append(("BEGIN", {
                    "attempt_id": attempt_id, "case_id": case_id,
                    "round_id": baseline["round_id"],
                    "intended_action": (item.get("intended_action")
                                        or f"批次执行（{batch_id}）")}))
            append_items.append(("FINISH", payload_item))
        written = _append_many(workspace, events, append_items)
        return {"batch_id": batch_id, "written": len(prepared),
                "events": len(written),
                "attempt_ids": [attempt for attempt, *_ in prepared]}



def begin(workspace, design, context, attempt_id, case_id, intended_action,
          resumed_from=None):
    _text(attempt_id, "attempt_id")
    _text(intended_action, "intended_action")
    if resumed_from is not None:
        _text(resumed_from, "resumed_from")
    with _lock(workspace):
        baseline, cases, _, same = _compatible(workspace, design, context)
        if not same:
            raise ValueError("stale design/context: start a new round, never reuse old PASS")
        if case_id not in cases:
            raise ValueError("unknown case_id")
        events = read_events(workspace)
        finished = {e["attempt_id"] for e in events if e["kind"] == "FINISH"}
        if any(e["case_id"] == case_id and e["kind"] == "BEGIN" and e["attempt_id"] not in finished and e["attempt_id"] != attempt_id for e in events):
            raise ValueError("unfinished attempt exists; reconcile side effects before retry")
        payload = {"attempt_id": attempt_id, "case_id": case_id, "round_id": baseline["round_id"], "intended_action": intended_action}
        if resumed_from is not None:
            # 关联尝试：只追加新 BEGIN，不改写旧事件；用于阻塞解除/未知写回执已核对后的新尝试。
            payload["resumed_from"] = resumed_from.strip()
        return _append(workspace, events, "BEGIN", payload)


ATTACK_FIELDS = ("path_type", "surf_id", "method", "oracle_source", "oracle_channel",
                 "oracle_scope",
                 "discovery_mode", "probes", "hypothesis", "hypothesis_outcome",
                 "adv_id", "axis", "actual_inputs", "driver", "driver_justified")
# v1.56 S4：adv_id 关联对抗义务（F2 对照的前提）、actual_inputs 记录实际输入取值；
# v1.56 S5：driver 声明触发方式——page_internal_fn/replay_or_stub 不是用户路径。
ATTACK_DRIVERS = ("ui_user_path", "page_internal_fn", "replay_or_stub")
ATTACK_DRIVERS_FORBIDDEN_AS_PASS = ("page_internal_fn", "replay_or_stub")
# hypothesis / hypothesis_outcome 必须走 finish() 落进台账：attack_coverage.py 从台账读它们
# 判「高风险面是否有可证伪预测」。若只由调用方手工回写 JSONL，会破坏 digest 哈希链
# （每一步 _append 都以整条 payload 计算 digest），等于用违规换取门禁通过。
HYPOTHESIS_OUTCOMES = ("broken", "held", "blocked")
SURF_ID_RE = re.compile(r"^SURF-[A-Za-z0-9][A-Za-z0-9_.:-]*$")


def _attack_fields(attack, evidence_paths):
    """校验并归一每次执行的攻击面字段（path_type/surf_id/method/oracle_source/…）。

    存在目的：这些字段是 attack_coverage.py 判「攻击面是否真被打过」的唯一输入。
    此前 finish() 根本不产这些字段，全仓只有消费者没有生产者——守规矩执行的人
    必然被压「待核实」，而手搓 JSONL 反而能通过。门禁不能惩罚守规矩的人。

    independent 在此处就要能指出独立通道并带上证据：等到门禁阶段再查，
    声明已经写进台账了，改口成本变高。
    """
    if attack is None:
        return {}
    if not isinstance(attack, dict):
        raise ValueError("attack 必须为对象（path_type/surf_id/method/oracle_source/…）")
    unknown = set(attack) - set(ATTACK_FIELDS)
    if unknown:
        raise ValueError(f"attack 含未知字段 {sorted(unknown)}；允许 {list(ATTACK_FIELDS)}")
    out = {}
    if "path_type" in attack:
        value = str(attack["path_type"]).strip().lower()
        if value not in ATTACK_PATH_TYPES:
            raise ValueError(f"attack.path_type 必须为 {list(ATTACK_PATH_TYPES)} 之一")
        out["path_type"] = value
    if "surf_id" in attack:
        value = str(attack["surf_id"]).strip()
        if not SURF_ID_RE.match(value):
            raise ValueError("attack.surf_id 必须形如 SURF-XXX（关联对抗 plan 的风险面）")
        out["surf_id"] = value
    if "method" in attack:
        value = str(attack["method"]).strip()
        if value not in METHOD_IDS:
            raise ValueError(f"attack.method 必须为方法库稳定 ID {sorted(METHOD_IDS)} 之一")
        out["method"] = value
    if "discovery_mode" in attack:
        value = str(attack["discovery_mode"]).strip().lower()
        if value not in DISCOVERY_MODES:
            raise ValueError(f"attack.discovery_mode 必须为 {list(DISCOVERY_MODES)} 之一")
        out["discovery_mode"] = value
    if "oracle_source" in attack:
        value = str(attack["oracle_source"]).strip().lower()
        if value not in ORACLE_SOURCES:
            raise ValueError(f"attack.oracle_source 必须为 {list(ORACLE_SOURCES)} 之一")
        out["oracle_source"] = value
    if "oracle_channel" in attack:
        value = attack["oracle_channel"]
        _text(value, "attack.oracle_channel")
        out["oracle_channel"] = value.strip()
    if "driver" in attack:
        # v1.56 S5：绕径驱动声明。page_internal_fn/replay_or_stub 不是用户可达路径，
        # 产生的观察不得计 PASS，除非显式 driver_justified（并将在门禁侧披露）。
        value = str(attack["driver"]).strip().lower()
        if value not in ATTACK_DRIVERS:
            raise ValueError(f"attack.driver 必须为 {list(ATTACK_DRIVERS)} 之一")
        out["driver"] = value
    if "driver_justified" in attack:
        value = attack["driver_justified"]
        _text(value, "attack.driver_justified")
        out["driver_justified"] = value.strip()
    if "adv_id" in attack:
        value = str(attack["adv_id"]).strip()
        if not value.upper().startswith("ADV-"):
            raise ValueError("attack.adv_id 必须形如 ADV-XXX（关联对抗义务）")
        out["adv_id"] = value
    if "axis" in attack:
        value = attack["axis"]
        _text(value, "attack.axis")
        out["axis"] = value.strip()
    if "actual_inputs" in attack:
        ais = attack["actual_inputs"]
        if not isinstance(ais, list):
            raise ValueError("attack.actual_inputs: 必须为数组")
        norm = []
        for i, ai in enumerate(ais):
            if not isinstance(ai, dict) or not str(ai.get("field") or "").strip():
                raise ValueError(f"attack.actual_inputs[{i}]: 须为含非空 field 的对象")
            if "value" not in ai:
                raise ValueError(f"attack.actual_inputs[{i}].value: required")
            norm.append({"field": str(ai["field"]).strip(), "value": ai["value"]})
        out["actual_inputs"] = norm
    if "oracle_scope" in attack:
        # v1.55 R2：通道范围声明。same_backend 与 independent 互斥——同后端视图
        # 不是独立通道（额度任务 08 证据实证），落账时就拒绝，不改口成本最低。
        value = str(attack["oracle_scope"]).strip().lower()
        if value not in ORACLE_SCOPES:
            raise ValueError(f"attack.oracle_scope 必须为 {list(ORACLE_SCOPES)} 之一")
        out["oracle_scope"] = value
    if out.get("oracle_source") == "independent":
        if not out.get("oracle_channel"):
            raise ValueError("oracle_source=independent 必须同时给出 oracle_channel（哪个独立通道）")
        if out.get("oracle_scope") == "same_backend":
            raise ValueError("oracle_scope=same_backend 与 oracle_source=independent 互斥："
                             "同后端视图不是独立通道，请改 oracle_source=self_attested 或换跨系统通道")
        if not evidence_paths:
            raise ValueError("oracle_source=independent 必须有证据文件，否则独立判据无法复核")
    if "probes" in attack:
        probes = attack["probes"]
        if type(probes) is not int or probes < 0:
            raise ValueError("attack.probes 必须为非负整数（本用例实际发出的探针数）")
        out["probes"] = probes
    if "hypothesis" in attack:
        _text(attack["hypothesis"], "attack.hypothesis")
        out["hypothesis"] = attack["hypothesis"].strip()
    if "hypothesis_outcome" in attack:
        value = str(attack["hypothesis_outcome"]).strip().lower()
        if value not in HYPOTHESIS_OUTCOMES:
            raise ValueError(f"attack.hypothesis_outcome 必须为 {list(HYPOTHESIS_OUTCOMES)} 之一")
        out["hypothesis_outcome"] = value
    if out.get("hypothesis") and not out.get("hypothesis_outcome"):
        raise ValueError("给了 hypothesis 就必须给 hypothesis_outcome（broken/held/blocked）")
    if out.get("hypothesis_outcome") and not out.get("hypothesis"):
        raise ValueError("给了 hypothesis_outcome 就必须给 hypothesis（原预测文本）")
    return out


def _assemble_finish(attempt_id, case_id, case, status, actual, evidence_paths,
                     assertions, cause, bug_ids, cleanup, evidence_grade=None,
                     attack=None, round_id=None):
    """校验一次执行的收尾结果并组装 FINISH 载荷。

    finish() 与 record-batch 共用此函数——批次校验必须与逐条 finish **完全一致**，
    否则批写就成了绕过逐条校验的后门。case 为该用例的设计定义（断言覆盖核对用）。
    """
    _text(attempt_id, "attempt_id")
    _text(actual, "actual")
    _text(cleanup, "cleanup")
    if status not in STATUSES or status == "NOT_RUN" or cause not in CAUSES:
        raise ValueError("invalid finished status/cause")
    if evidence_grade is not None:
        if evidence_grade not in EVIDENCE_GRADES:
            raise ValueError(f"invalid evidence_grade {evidence_grade!r}: must be one of E1/E2/E3")
        if status == "PASS" and evidence_grade in {"E2", "E3"}:
            raise ValueError(f"evidence_grade={evidence_grade} 与 status=PASS 冲突：PASS 须 E1 证据，E2/E3 请记 BLOCKED 或降级")
    if not isinstance(bug_ids, list) or any(not isinstance(x, str) or not x.strip() for x in bug_ids):
        raise ValueError("bug_ids must be string array")
    if not isinstance(assertions, list) or any(not isinstance(x, dict) or not isinstance(x.get("check"), str) or not x["check"].strip() or "actual" not in x or type(x.get("matched")) is not bool for x in assertions):
        raise ValueError("assertions require check, actual and matched boolean")
    # v1.48.4：断言级证据核实声明（可选扩展，旧格式完全兼容）。evidence_verified=False
    # 表示该断言的判据没有对应证据（如用列表快照充当下载文件断言）。允许与 matched=True
    # 并存——matched 是业务观察，evidence_verified 是证据是否支撑判据本身。
    for item in assertions:
        if "evidence_verified" in item and type(item["evidence_verified"]) is not bool:
            raise ValueError("evidence_verified must be boolean when present")
    if status == "PASS" and (not assertions or not all(x["matched"] for x in assertions) or cause != "none"):
        raise ValueError("PASS requires satisfied assertions and cause=none")
    if status == "PASS" and assertions and all(item.get("evidence_verified") is False for item in assertions):
        raise ValueError("PASS rejected: 每条断言的证据核实声明都是 False（判据无证据支撑）；"
                         "改记 BLOCKED 并写明缺什么证据，或拆出已核实断言单独记 PASS")
    if status == "FAIL" and (not assertions or all(x["matched"] for x in assertions)):
        raise ValueError("FAIL requires observed failed business assertion")
    if status == "FAIL" and cause == "product" and not bug_ids:
        raise ValueError("product failure requires linked bug_ids")
    if not isinstance(evidence_paths, list) or any(not isinstance(x, str) for x in evidence_paths):
        raise ValueError("evidence_paths must be string array")
    if status in {"PASS", "FAIL"} and not evidence_paths:
        raise ValueError("PASS/FAIL requires local evidence files")
    evidence = []
    for value in evidence_paths:
        path = Path(value)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("evidence must be existing absolute local file")
        evidence.append({"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    if attack and str(attack.get("driver") or "") in ATTACK_DRIVERS_FORBIDDEN_AS_PASS \
            and status == "PASS" and not str(attack.get("driver_justified") or "").strip():
        # v1.56 S5：绕径驱动直出 PASS 必须给理由——sarLoad() 类直调（F1 实证）
        # 不经用户路径，静默计通过会让"点击有效"判定失真。
        raise ValueError(f"driver={attack['driver']} 不是用户路径，status=PASS 必须附非空 "
                         "driver_justified（为何该观察可作通过证据）；否则改记 OBS/lead")
    attack_fields = _attack_fields(attack, evidence_paths)
    if status in {"PASS", "FAIL"}:
        expected_checks = {item["check"] for item in case["assertions"]}
        actual_checks = {item["check"] for item in assertions}
        if expected_checks != actual_checks or len(actual_checks) != len(assertions):
            raise ValueError("result assertions must cover all designed checks exactly once")
    payload = {"attempt_id": attempt_id, "case_id": case_id}
    if round_id is not None:
        payload["round_id"] = round_id
    payload.update({"status": status, "actual": actual, "evidence": evidence,
                    "assertions": assertions, "cause": cause, "bug_ids": bug_ids,
                    "cleanup": cleanup})
    if evidence_grade is not None:
        payload["evidence_grade"] = evidence_grade
    payload.update(attack_fields)
    return payload


def finish(workspace, design, context, attempt_id, status, actual, evidence_paths, assertions, cause, bug_ids, cleanup, evidence_grade=None, attack=None):
    _text(attempt_id, "attempt_id")
    with _lock(workspace):
        baseline, cases, _, same = _compatible(workspace, design, context)
        if not same:
            raise ValueError("stale design/context")
        events = read_events(workspace)
        started = next((e for e in events if e["kind"] == "BEGIN" and e["attempt_id"] == attempt_id), None)
        if not started:
            raise ValueError("BEGIN required before FINISH")
        payload = _assemble_finish(
            attempt_id, started["case_id"], cases[started["case_id"]],
            status, actual, evidence_paths, assertions, cause, bug_ids, cleanup,
            evidence_grade=evidence_grade, attack=attack, round_id=baseline["round_id"])
        return _append(workspace, events, "FINISH", payload)


RANK = {"通过": 0, "待核实": 1, "不通过": 2}
# 豁免上限：超过该用例数的批次必须执行对抗，不得凭理由跳过。
# 注意（D8）：自主模式（phase_state.mode == autonomous）下不再使用 --adversarial-waiver，
# 因为豁免本身只把措辞改成「已豁免」，上限仍是待核实；豁免唯一的作用是「跳过对抗计划」，
# 在自主模式里这个作用没有意义（只读任务照常压待核实），故在 initialize 里抑制并留痕，
# 而不是删除该参数——gated 模式的既有行为必须保持不变。
WAIVER_MAX_CASES = 5


def _strictest(a, b):
    return max((a, b), key=lambda x: RANK.get(x, 1))


def _verdict_ceiling(baseline, counts, executed, final_precondition=None):
    """机械结论上限：由台账事实与各门禁共同限定，不由人工宣称。

    对齐 agent 口径：存在未闭环 blocker（FAIL）→ 不通过；对抗缺失/未启用或
    存在 BLOCKED/未执行 → 待核实；全部必选项已实测且对抗已验证 → 通过。

    final_precondition 为**收尾复核**时读到的同轮最终产物（阶段/覆盖/对抗结论）。
    建账时写入的只是初始状态——本轮覆盖结论要到采集后才产生，若只认建账时的
    快照，收尾就会沿用过期结论。故收尾可刷新对应类别，且：
    - 刷新只放宽「本轮尚未完成」造成的待核实，不放宽已成立的更严结论；
    - 已成立的「不通过」在任何刷新下都保持不通过。
    """
    gate = (baseline.get("gate_precondition") or {})
    final_precondition = final_precondition or {}
    adversarial = final_precondition.get("adversarial_ceiling",
                                         gate.get("adversarial_ceiling", "待核实"))
    phase_ceiling = final_precondition.get("phase_ceiling", gate.get("phase_ceiling"))
    if counts.get("FAIL"):
        return "不通过"
    fact = "待核实" if (counts.get("BLOCKED") or counts.get("NOT_RUN")
                          or counts.get("SKIPPED") or executed == 0) else "通过"
    ceiling = _strictest(fact, adversarial)
    if phase_ceiling:
        ceiling = _strictest(ceiling, phase_ceiling)
    attack_ceiling = final_precondition.get("attack_coverage_ceiling",
                                            gate.get("attack_coverage_ceiling"))
    if attack_ceiling:
        ceiling = _strictest(ceiling, attack_ceiling)
    readonly_write_ceiling = final_precondition.get("readonly_write_ceiling",
                                                     gate.get("readonly_write_ceiling"))
    if readonly_write_ceiling:
        ceiling = _strictest(ceiling, readonly_write_ceiling)
    # 建账时缺失的可选输入：收尾复核后仍未补齐的，留痕并压上限。
    # 与对抗门禁缺失同口径——弱化调用不得自证通过。
    # 只压到「待核实」，不放松已算出的更严结论（上面已取过更严者）。
    # 由三阶段闸门承担的委派项（delegated_inputs）不在此列：它的职责已有承担者，
    # 重复压上限会让「走了完整流程」比「只做一半」更差。
    missing = final_precondition.get("missing_inputs",
                                     baseline.get("missing_inputs") or [])
    if missing:
        ceiling = _strictest(ceiling, "待核实")
    return ceiling


def _headline_checks(baseline, final_precondition, counts, evidence_issues,
                     flaky_cases, missing_inputs, delegated_inputs=()):
    """逐项必查项状态。返回 [{id, label, status, detail}]。

    status 三取值：`ok`（该项无缺口且未压上限）/ `limited`（该项把上限压到待核实）/
    `missing`（证据根本没提供）。三态都由台账事实机械判定，不存在"无法判定"——
    所以不设 `unknown`；渲染器对未知 status 仍有兜底显示，那是防外部数据，不是本项产物。

    判定口径与 `_gate_input_gaps`、`_verdict_ceiling` 同一套：走三阶段流程时
    攻击覆盖由 phase_gate 在 execute 收尾强制校验，台账不再重复索要——
    否则同一职责计两次缺失，既误压上限，也让首屏出现与实际不符的"缺攻击覆盖"。
    此时未单独提供的项列入 delegated_inputs，如实写「未单独提供、由闸门承担」，
    不得写成「均已提供」。
    """
    gate = (baseline.get("gate_precondition") or {})
    checks = []

    # 1) 三阶段闸门
    phase_state = final_precondition.get("phase_state")
    if phase_state is None:
        checks.append({"id": "phase_state", "label": "三阶段闸门",
                       "status": "missing",
                       "detail": "未提供阶段状态文件（--phase-state）：无法区分“流程未走”与“漏传状态文件”，阶段完整性未机械核对"})
    elif phase_state == "complete":
        checks.append({"id": "phase_state", "label": "三阶段闸门", "status": "ok",
                       "detail": "三阶段均按流程走完（跨会话交接与放行记录齐备）"})
    else:
        checks.append({"id": "phase_state", "label": "三阶段闸门", "status": "limited",
                       "detail": "；".join(final_precondition.get("phase_reasons") or [])
                                or "阶段流程未走完"})

    # 2) 对抗门禁
    adversarial_state = final_precondition.get("adversarial_state",
                                              gate.get("adversarial_state"))
    adversarial_reasons = final_precondition.get("adversarial_reasons",
                                                 gate.get("adversarial_reasons") or [])
    adversarial_ceiling = final_precondition.get("adversarial_ceiling",
                                                  gate.get("adversarial_ceiling"))
    if adversarial_state == "verified" and adversarial_ceiling == "通过":
        checks.append({"id": "adversarial_gate", "label": "对抗门禁", "status": "ok",
                       "detail": "对抗义务已登记且门禁通过"})
    elif adversarial_state == "missing":
        checks.append({"id": "adversarial_gate", "label": "对抗门禁", "status": "missing",
                       "detail": "；".join(adversarial_reasons) or "未提供对抗门禁结论"})
    else:
        label = {"not_enabled": "对抗未启用", "waived": "对抗经豁免跳过",
                 "disabled": "对抗门禁已显式关闭"}.get(str(adversarial_state),
                                                    "对抗结论受限")
        checks.append({"id": "adversarial_gate", "label": "对抗门禁", "status": "limited",
                       "detail": (label + "：" + "；".join(adversarial_reasons)).strip("：")
                                or label})

    # 3) 攻击面覆盖：走三阶段时由 phase_gate 承担，不重复计缺失
    attack_ceiling = final_precondition.get("attack_coverage_ceiling",
                                            gate.get("attack_coverage_ceiling"))
    attack_version = final_precondition.get("attack_tool_version",
                                            gate.get("attack_tool_version"))
    if attack_ceiling:
        version_text = (f"判据版本 v{attack_version}" if attack_version
                        else "判据版本未标注：跨版本重判差异无法归因")
        checks.append({"id": "attack_coverage", "label": "攻击面覆盖",
                       "status": "ok" if attack_ceiling == "通过" else "limited",
                       "detail": (f"攻击覆盖结论上限 {attack_ceiling}（{version_text}）")
                                + ("；" + "；".join(final_precondition.get("attack_reasons") or [])
                                   if final_precondition.get("attack_reasons") else "")})
    elif "attack_coverage" in delegated_inputs:
        checks.append({"id": "attack_coverage", "label": "攻击面覆盖", "status": "ok",
                       "detail": "未单独提供攻击覆盖结论：由三阶段闸门在 execute 收尾强制校验"
                                 "（台账不重复索要；阶段是否走完见三阶段闸门项）"})
    else:
        checks.append({"id": "attack_coverage", "label": "攻击面覆盖", "status": "missing",
                       "detail": "未提供攻击覆盖结论：无法区分「用例铺得全」与「攻击面打得深」"})

    # 3b) 只读修订 × 写台账交叉核对（N8）：只披露显式关联的对账结果
    rw_check = final_precondition.get("readonly_write_check") or {}
    if rw_check.get("state") == "mismatch":
        detail = "；".join(
            f"{m['amendment']} 关联写记录 {m['write_entry']}（{m['safetyLevel']}）"
            for m in rw_check.get("mismatches") or [])
        checks.append({"id": "readonly_write", "label": "只读申报核对", "status": "limited",
                       "detail": "只读申报与写记录不符：" + detail})
    elif rw_check.get("state") == "not_linked":
        checks.append({"id": "readonly_write", "label": "只读申报核对", "status": "missing",
                       "detail": "只读修订未显式关联写记录，未做机械对账"})
    elif rw_check.get("notice"):
        checks.append({"id": "readonly_write", "label": "只读申报核对", "status": "missing",
                       "detail": rw_check["notice"]})
    elif rw_check.get("state") == "ok":
        checks.append({"id": "readonly_write", "label": "只读申报核对", "status": "ok",
                       "detail": "只读申报关联记录在写台账中无 caution/danger 写操作"})

    # 4) 证据链完整性
    if evidence_issues:
        checks.append({"id": "evidence_integrity", "label": "证据链完整性",
                       "status": "limited",
                       "detail": f"{len(evidence_issues)} 条证据文件缺失或哈希不符，无法复核"})
    elif flaky_cases:
        checks.append({"id": "evidence_integrity", "label": "证据链完整性",
                       "status": "limited",
                       "detail": f"{len(flaky_cases)} 条用例结果不稳定（同一用例既有 PASS 又有 FAIL），须复核"})
    else:
        checks.append({"id": "evidence_integrity", "label": "证据链完整性", "status": "ok",
                       "detail": "全部证据文件存在且哈希一致，无不稳定用例"})

    # 5) 门禁输入齐备性
    if missing_inputs:
        detail = "本轮未提供：" + "、".join(
            _MISSING_INPUT_LABELS.get(name, name) for name in missing_inputs)
        if delegated_inputs:
            detail += "；另由三阶段闸门承担（未单独提供）：" + "、".join(
                _MISSING_INPUT_LABELS.get(name, name) for name in delegated_inputs)
        checks.append({"id": "gate_inputs", "label": "门禁输入齐备性", "status": "missing",
                       "detail": detail})
    elif delegated_inputs:
        # 不压上限（职责已由 phase_gate 承担），但不得写「均已提供」——那是假事实。
        checks.append({"id": "gate_inputs", "label": "门禁输入齐备性", "status": "ok",
                       "detail": "三阶段闸门承担跳间校验与攻击覆盖；未单独提供："
                                 + "、".join(_MISSING_INPUT_LABELS.get(name, name)
                                            for name in delegated_inputs)
                                 + "（由 phase_gate 在 submit/execute 收尾强制校验，不重复索要）"})
    else:
        checks.append({"id": "gate_inputs", "label": "门禁输入齐备性", "status": "ok",
                       "detail": "适用且须提供的门禁证据均已提供"})
    return checks


def _validate_data_shapes(data_shapes):
    """S9（v1.56）：恶劣数据形状登记结构校验。"""
    if not isinstance(data_shapes, list):
        raise ValueError("data_shapes 必须为数组")
    for i, shape in enumerate(data_shapes):
        if not isinstance(shape, dict) or not str(shape.get("shape") or "").strip():
            raise ValueError(f"data_shapes[{i}]: 须为含非空 shape 的对象")
        if shape.get("constructible") not in ("constructible", "request_needed", "impossible"):
            raise ValueError(f"data_shapes[{i}].constructible: 必须为 "
                             "constructible/request_needed/impossible 之一")
    return data_shapes


def _build_headline(baseline, counts, executed, cases, final_precondition, ceiling,
                    evidence_issues, flaky_cases, context, missing_inputs,
                    delegated_inputs=(), outcomes=None):
    """首屏事实（单一来源）：完成范围、必查项状态、限档原因。

    为什么要有这一份：报告渲染器（render_report_html.py）与交付模板
    （references/output-templates.md）此前各自从原始字段推断「完成了什么、
    差在哪、各自的结论上限是多少」——各推断一次必然漂移，且漂移方向通常是
    报好看的那个。现在两者都消费这份事实。

    ceiling 由 `_verdict_ceiling` 唯一算出后传入，此处**不重算**——
    首屏写什么上限与台账上限必须是同一个值。
    """
    read_only = context.get("dependency_mode") in {"replay", "mock"}
    checks = _headline_checks(baseline, final_precondition, counts, evidence_issues,
                              flaky_cases, missing_inputs, delegated_inputs)
    planned = len(cases)
    not_run = counts.get("NOT_RUN", 0)
    blocked = counts.get("BLOCKED", 0)
    failed = counts.get("FAIL", 0)
    skipped = counts.get("SKIPPED", 0)

    reasons = []
    if failed:
        reasons.append({"code": "failure_detected",
                        "text": f"{failed} 项用例判定为失败：已证实的失败保留更严结论，"
                                "不得因其他维度齐备而放宽"})
    if blocked:
        reasons.append({"code": "blocked_cases",
                        "text": f"{blocked} 项用例处于阻塞状态，未取得结论"})
    if not_run:
        reasons.append({"code": "execution_incomplete",
                        "text": f"{not_run} 项用例未执行，验收范围未覆盖"})
    if skipped:
        reasons.append({"code": "skipped_cases",
                        "text": f"{skipped} 项用例被跳过，未取得结论"})
    for check in checks:
        if check["status"] == "missing":
            reasons.append({"code": "gate_missing",
                            "text": f"{check['label']}未提供证据：{check['detail']}"})
        elif check["status"] == "limited":
            reasons.append({"code": "gate_limited",
                            "text": f"{check['label']}受限：{check['detail']}"})
    # 仅授权限制：其他维度都齐备，但结论只在授权范围内成立。
    # 只有这时才允许写「只读范围内已完成」——否则就是拿授权当遮羞布。
    if not reasons and read_only:
        reasons.append({"code": "authorization_only",
                        "text": "本轮为只读授权范围（dependency_mode=%s），"
                                "结论仅在授权范围内成立"
                                % context.get("dependency_mode")})

    all_ok = all(c["status"] == "ok" for c in checks)
    can_claim_readonly_complete = bool(
        read_only and all_ok and not failed and not blocked and not not_run
        and not skipped and not missing_inputs)

    if not planned:
        scope_text = "本轮无计划用例，未产生验收范围"
    elif executed >= planned and not (not_run or blocked or skipped):
        scope_text = f"全部 {planned} 项用例已执行并取得结论"
    else:
        scope_text = (f"计划 {planned} 项，已执行 {executed} 项；"
                      f"未执行 {not_run} 项、阻塞 {blocked} 项、跳过 {skipped} 项")

    # R7（v1.55）：首屏两组事实——已声明阻断（附原因/替代通道）与未覆盖（附来源）。
    # 数字不手写：blocked 取自 baseline.blocked_faces，uncovered 取自 final_precondition
    # 与基线缺口，渲染器直接消费，不再各推一套。
    blocked_faces = baseline.get("blocked_faces") or []
    uncovered_items = []
    if missing_inputs:
        uncovered_items.append({"source": "baseline.missing_inputs", "items": list(missing_inputs)})
    if delegated_inputs:
        uncovered_items.append({"source": "baseline.delegated_inputs",
                                "items": [d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)
                                          for d in delegated_inputs]})
    not_run_cases = []
    if outcomes is not None:
        not_run_cases = [cid for cid, info in outcomes.items()
                         if isinstance(info, dict) and info.get("status") == "NOT_RUN"]
    if not not_run_cases and not_run and cases and len(cases) == not_run:
        not_run_cases = list(cases)
    if not_run:
        # items 必须是明细列表，不能写计数整数：渲染器与交付模板都按列表消费。
        # 拿不到 ID 时给一条明示"明细未提供"的文本，并在条目上保留真实计数。
        uncovered_items.append({
            "source": "execution.NOT_RUN",
            "count": len(not_run_cases) if not_run_cases else not_run,
            "items": not_run_cases or [f"{not_run} 项未执行用例（条目明细未提供）"],
        })
    impossible_shapes = [d.get("shape") for d in (baseline.get("data_shapes") or [])
                         if isinstance(d, dict) and d.get("constructible") == "impossible"]
    if impossible_shapes:
        uncovered_items.append({"source": "baseline.data_shapes.impossible",
                                "items": impossible_shapes})

    return {
        "schema": HEADLINE_SCHEMA,
        "verdict_ceiling": ceiling,
        "blocked": {"count": len(blocked_faces), "faces": blocked_faces},
        "uncovered": {"count": len(uncovered_items), "items": uncovered_items},
        "completion_scope": {
            "planned": planned,
            "executed": executed,
            "not_run": not_run,
            "blocked": blocked,
            "failed": failed,
            "skipped": skipped,
            "coverage": "full" if (planned and executed >= planned
                                   and not (not_run or blocked or skipped)) else "partial",
            "text": scope_text,
            "readonly_only": read_only,
            "can_claim_readonly_complete": can_claim_readonly_complete,
        },
        "required_checks": checks,
        "limitation_reasons": reasons,
    }


def _final_precondition(baseline, phase_state=None, attack_coverage=None,
                        adversarial_gate=None, read_only=False, case_count=None,
                        write_ops_ledger=None):
    """收尾复核：读取同轮最终产物，重算各门禁的结论上限。

    只重算「本轮最终产物覆盖的类别」，未提供的类别沿用建账时状态。
    每一项都走与建账同一套判定函数，避免建账与收尾两套口径漂移。

    缺口刷新：收尾补齐了某类证据，缺口即消除（临时缺口）；但已成立的更严
    结论不因此放松——放松与否由 _verdict_ceiling 取更严者决定。
    """
    gate = (baseline.get("gate_precondition") or {})
    out = {}
    if adversarial_gate is not None:
        out.update(_adversarial_precondition(
            adversarial_gate, gate.get("adversarial_waiver"),
            read_only=read_only, case_count=case_count))
    if phase_state is not None:
        out.update(_phase_precondition(phase_state))
    if attack_coverage is not None:
        out.update(_attack_precondition(attack_coverage))
    readonly_write = _readonly_write_crosscheck(phase_state, write_ops_ledger)
    out["readonly_write_check"] = readonly_write
    if readonly_write["state"] == "mismatch":
        out["readonly_write_ceiling"] = "待核实"
    # 缺口按同一适用性判据重算：建账时未提供、收尾仍未提供的才算缺口。
    # present 先按基线记录（旧基线回退推导），再用本轮实际传入的产物覆盖——
    # 收尾补交的证据要能消掉自己的临时缺口，也不能被无关参数一笔抹平。
    present = _gate_inputs_present(baseline)
    if phase_state is not None:
        present["phase_state"] = True
    if attack_coverage is not None:
        present["attack_coverage"] = True
    gaps = _gate_input_gaps(present)
    out["missing_inputs"] = gaps["missing"]
    out["delegated_inputs"] = gaps["delegated"]
    return out


def summarize(workspace, design, context, bugs=None, phase_state=None,
              attack_coverage=None, adversarial_gate=None, write_ops_ledger=None):
    baseline, cases, warnings, same = _compatible(workspace, design, context)
    bugs = _bugs(bugs)
    events = read_events(workspace)
    outcomes, evidence_issues, ready, reconcile, flaky_cases = {}, [], [], [], []
    evidence_unverified = []
    executed = 0
    for case_id in cases:
        relevant = [e for e in events if e["case_id"] == case_id]
        completed = [e for e in relevant if e["kind"] == "FINISH"]
        done = {e["attempt_id"] for e in completed}
        pending = [e["attempt_id"] for e in relevant if e["kind"] == "BEGIN" and e["attempt_id"] not in done]
        valid = []
        bad_evidence = False
        if same:
            for event in completed:
                intact = True
                for evidence in event["evidence"]:
                    path = Path(evidence["path"])
                    actual = None
                    if path.is_file():
                        try:
                            actual = hashlib.sha256(path.read_bytes()).hexdigest()
                        except OSError:
                            pass
                    if actual != evidence["sha256"]:
                        evidence_issues.append(_evidence_issue(event, evidence, path, actual))
                        intact = False
                if intact:
                    valid.append(event)
                else:
                    bad_evidence = True
        attempts = [e for e in valid if e["status"] in {"PASS", "FAIL"}]
        statuses = {e["status"] for e in attempts}
        flaky = statuses == {"PASS", "FAIL"}
        if attempts:
            executed += 1
        product_failure = any(e["status"] == "FAIL" and e["cause"] == "product" for e in valid)
        if not same:
            status = "NOT_RUN"
        elif product_failure:
            status = "FAIL"
        elif pending or bad_evidence or flaky:
            status = "BLOCKED"
        elif any(e["status"] == "FAIL" for e in attempts):
            status = "FAIL"
        elif completed and completed[-1]["status"] in {"BLOCKED", "SKIPPED"}:
            status = completed[-1]["status"]
        elif attempts:
            status = "PASS"
        else:
            status = "NOT_RUN"
        if pending:
            reconcile.append(case_id)
        if flaky:
            flaky_cases.append(case_id)
        if same and status == "NOT_RUN" and not pending:
            ready.append(case_id)
        pass_fail_events = [e for e in attempts if e["status"] in {"PASS", "FAIL"}]
        last_pass_fail = pass_fail_events[-1] if pass_fail_events else None
        outcomes[case_id] = {
            "status": status,
            "flaky": flaky,
            "attempt_ids": [e["attempt_id"] for e in completed],
            "unfinished_attempts": pending,
            "pass_fail_attempt_ids": [e["attempt_id"] for e in pass_fail_events],
            "attempt_results": {e["attempt_id"]: e["status"] for e in pass_fail_events},
            "last_pass_fail_status": last_pass_fail["status"] if last_pass_fail else None,
            "last_pass_fail_attempt_id": last_pass_fail["attempt_id"] if last_pass_fail else None,
            "last_pass_fail_at": last_pass_fail.get("timestamp") if last_pass_fail else None,
        }
        # v1.48.4：断言级证据核实缺口的派生视图（PASS 用例中声明无证据支撑的判据）。
        for event in valid:
            if event["status"] != "PASS":
                continue
            for assertion in event.get("assertions") or []:
                if assertion.get("evidence_verified") is False:
                    evidence_unverified.append({"case_id": case_id,
                                                "attempt_id": event["attempt_id"],
                                                "check": assertion["check"]})
    counts = {status: sum(o["status"] == status for o in outcomes.values()) for status in sorted(STATUSES)}
    known = _bugs(baseline.get("known_issues"))
    open_bugs = None if bugs is None else {severity: sum(b["severity"] == severity and b["status"] != "closed" for b in bugs) for severity in sorted(SEVERITIES)}
    bug_delta = None
    if known is not None and bugs is not None:
        old_open = {b["id"] for b in known if b["status"] != "closed"}
        current_open = {b["id"] for b in bugs if b["status"] != "closed"}
        all_old = {b["id"] for b in known}
        bug_delta = {"new_ids": sorted(current_open - all_old), "still_open_ids": sorted(current_open & old_open), "closed_ids": sorted(b["id"] for b in bugs if b["id"] in old_open and b["status"] == "closed"), "missing_from_current": sorted(old_open - {b["id"] for b in bugs})}
    linked = {bug_id for event in events if event["kind"] == "FINISH" for bug_id in event["bug_ids"]}
    missing_bugs = None if bugs is None else sorted(linked - {b["id"] for b in bugs})
    # 收尾复核：同轮最终产物可刷新建账时的初始状态（覆盖结论往往采集后才产生）。
    final_precondition = _final_precondition(
        baseline, phase_state=phase_state, attack_coverage=attack_coverage,
        adversarial_gate=adversarial_gate,
        read_only=context.get("dependency_mode") in {"replay", "mock"},
        case_count=len(cases), write_ops_ledger=write_ops_ledger)
    missing_inputs = final_precondition.get("missing_inputs",
                                            baseline.get("missing_inputs") or [])
    delegated_inputs = final_precondition.get("delegated_inputs",
                                               baseline.get("delegated_inputs") or [])
    missing_reasons = []
    for name in missing_inputs:
        if name == "phase_state":
            missing_reasons.append(
                "未提供阶段状态文件（--phase-state）：无法区分流程未走与漏传状态文件；"
                "可选门禁输入缺失，结论上限压待核实")
        else:
            missing_reasons.append(
                "未做%s：可选门禁输入缺失，结论上限压待核实"
                % _MISSING_INPUT_LABELS.get(name, name))
    delegated_reasons = [
        "%s 未单独提供，其职责由三阶段闸门承担（未重复索要，不压上限）"
        % _MISSING_INPUT_LABELS.get(name, name) for name in delegated_inputs]
    # 结论上限只由 _verdict_ceiling 算一次；headline 消费这个值，不重算——
    # 首屏写的上限与台账上限必须是同一个值。
    verdict_ceiling = _verdict_ceiling(baseline, counts, executed, final_precondition)
    headline = _build_headline(baseline, counts, executed, cases, final_precondition,
                                verdict_ceiling, evidence_issues, flaky_cases,
                                context, missing_inputs, delegated_inputs, outcomes=outcomes)
    return {"round_id": baseline["round_id"], "compatible": same, "baseline": baseline, "current_context": context, "context_changed": not same, "planned": len(cases), "executed": executed, "counts": counts, "execution_rate": executed / len(cases) if cases else None, "pass_rate": counts["PASS"] / executed if executed else None, "outcomes": outcomes, "ready": ready, "needs_reconcile": reconcile, "stale_cases": [] if same else list(cases), "retest_candidates": [c for c, o in outcomes.items() if o["status"] in {"FAIL", "BLOCKED", "SKIPPED"}], "flaky_cases": flaky_cases, "evidence_issues": evidence_issues, "evidence_unverified": evidence_unverified, "open_bugs": open_bugs, "bug_delta": bug_delta, "missing_bug_ids": missing_bugs, "design_warnings": warnings, "missing_inputs": missing_inputs, "missing_input_reasons": missing_reasons, "delegated_inputs": delegated_inputs, "delegated_input_reasons": delegated_reasons, "final_precondition": final_precondition, "headline": headline, "verdict_ceiling": verdict_ceiling, "quarantine": _quarantine_view(outcomes), "scope": "progress only; no acceptance or release verdict; evidence content requires human/tool review"}


def _quarantine_view(outcomes):
    """flaky 隔离区（终裁 #1：进／留／出三段，零新增事件字段）。

    - 进＝既有判据（同用例既有 PASS 又有 FAIL）自动标记，无阈值——结构不等数字；
    - 留＝BLOCKED＋结论上限待核实＋首败保留（attempt_results 是台账事实，不可改写）；
    - 出＝挂既有出区验证（原失败复现确认／单变量缩减：seed_policy 固定＋
      input_replay_residual 记 not_reproduced 不撤销首败；复跑不计 PASS、翻案重走
      裁决）。隔离触发阈值／容量上限属 §9 待定值——未定值前只进不出（保守默认：
      不作判定优于用默认值顶着）。
    - 守卫（防第二账本）：容器内每项必须带 flaky 事实（PASS 与 FAIL 并存），
      guard_ok 机械核验；不进 gap_view 三分类、不动 observation_to_lead 的
      CLASSES（失败三分类冻结）。“连续失败计数”不借 flaky 名目——单侧连击与
      双侧不一致概念不同源，另立机制须走 ⑩ 核查＋变更清单。
    """
    entries = []
    for case_id, outcome in outcomes.items():
        if not outcome.get("flaky"):
            continue
        attempt_results = outcome.get("attempt_results") or {}
        fail_ids = sorted(a for a, s in attempt_results.items() if s == "FAIL")
        pass_ids = sorted(a for a, s in attempt_results.items() if s == "PASS")
        entries.append({
            "subclass": "flaky",
            "case_id": case_id,
            "enter": {"trigger": "同用例既有 PASS 又有 FAIL（既有判据，无阈值）",
                      "fail_attempt_ids": fail_ids, "pass_attempt_ids": pass_ids,
                      "first_failure_kept": bool(fail_ids)},
            "hold": {"status": outcome.get("status"), "verdict_ceiling": "待核实",
                     "last_pass_fail_status": outcome.get("last_pass_fail_status"),
                     "note": "全量人工复核：隔离项不自动定性，复跑不计 PASS"},
            "exit": {"allowed": False,
                     "required": ["原失败可复现确认（rework_plans shrink 前提）",
                                  "单变量缩减计划（seed_policy 固定＋input_replay_residual）",
                                  "重放不复现记 input_replay_not_reproduced，不撤销首败",
                                  "翻案重走裁决，复跑不计 PASS"],
                     "reason": "隔离触发阈值／容量上限属 §9 待定值，未定值前只进不出"},
        })
    entries.sort(key=lambda e: e["case_id"])
    guard_ok = all(e["enter"]["fail_attempt_ids"] and e["enter"]["pass_attempt_ids"]
                   for e in entries)
    return {"entries": entries, "count": len(entries),
            "guard_second_ledger": {"ok": guard_ok,
                                    "rule": "隔离区不得出现任何未标 flaky 的项"},
            "note": ("进＝既有判据自动标记（无阈值）；留＝BLOCKED＋待核实＋首败保留；"
                     "出＝既有出区验证，隔离参数 §9 未定值前只进不出；进出记录复用"
                     "台账 BEGIN/FINISH，零新增事件字段；不进 gap_view 三分类")}


def _pid_alive(pid):
    """只探测进程是否仍存活；不杀进程、不清理任何锁文件。无法确认时返回 None。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            return False if err == 87 else None  # ERROR_INVALID_PARAMETER = 进程不存在
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _writer_lock_state(workspace):
    path = Path(workspace) / ".writer.lock"
    if not path.exists():
        return {"exists": False, "pid": None, "alive": None, "state": "absent"}
    try:
        pid = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        pid = ""
    alive = _pid_alive(pid)
    if alive is True:
        state = "held_by_live_process"
    elif alive is False:
        state = "left_by_stopped_process"
    else:
        state = "unconfirmed"
    return {"exists": True, "pid": pid or None, "alive": alive, "state": state}


def resume_view(workspace, design, context, *, phase_state_path=None,
                delivery_manifest_path=None, summary_path=None, guard_state_path=None):
    """从唯一可信台账派生只读恢复视图；不追加/改写/清锁，重复调用结果稳定。

    区分：active（写锁进程仍存活且有未收尾尝试）、unknown（有未收尾尝试但
    进程/回执未知，禁止直接重放）、executable（summary.ready 中可独立推进）、
    blocked（已完成 BLOCKED/当前不可执行）、done（PASS/FAIL/SKIPPED）、
    pending_finalize（台账已收尾但摘要/正式报告/阶段登记尚未完成）。
    不凭日志时间判定进程退出；锁只读探测，绝不自动清理。
    """
    workspace = Path(workspace)
    try:
        events = read_events(workspace)
        summary = summarize(workspace, design, context)
    except Exception as exc:  # noqa: BLE001 - 视图不掩盖链损坏或基线不匹配
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "event_count": None}
    lock = _writer_lock_state(workspace)
    active, unknown, executable, blocked, done = [], [], [], [], []
    for case_id, outcome in (summary.get("outcomes") or {}).items():
        unfinished = list(outcome.get("unfinished_attempts") or [])
        status = outcome.get("status")
        if unfinished:
            row = {"case_id": case_id, "attempt_ids": unfinished}
            if lock["state"] == "held_by_live_process":
                row["reason"] = "写锁进程仍存活，尝试进行中"
                active.append(row)
            else:
                row["reason"] = ("存在未收尾尝试；写锁进程不可确认或已停止，结果未知"
                                 if lock["state"] != "absent" else
                                 "存在未收尾尝试且无写锁：不能凭日志时间判定，结果未知")
                row["lock"] = lock
                row["next_action"] = "先用独立通道读回/核对副作用；确认已达成可据回执收尾，确认未发生且有恢复证据才新建关联尝试，禁止直接重放"
                unknown.append(row)
        elif status in {"PASS", "FAIL", "SKIPPED"}:
            done.append({"case_id": case_id, "status": status})
        elif case_id in (summary.get("ready") or []):
            executable.append({"case_id": case_id})
        else:
            blocked.append({"case_id": case_id, "status": status,
                            "reason": "当前不可执行（阻塞或基线不兼容），需先核对受阻依据与恢复证据"})
    pending_finalize = []
    summary_path = Path(summary_path) if summary_path else workspace / "ledger-summary.json"
    if summary_path.exists():
        try:
            stored = json.loads(summary_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            stored = None
        keys = ("round_id", "planned", "executed", "counts", "outcomes", "ready",
                "needs_reconcile", "verdict_ceiling")
        if not isinstance(stored, dict) or any(stored.get(k) != summary.get(k) for k in keys):
            pending_finalize.append({"kind": "summary_stale", "path": str(summary_path),
                                     "next_action": "写完最后一次 FINISH 后进程退出；从台账重算并原子写入摘要，不追加事件"})
    else:
        pending_finalize.append({"kind": "summary_missing", "path": str(summary_path),
                                 "next_action": "从台账重算并原子写入摘要，不追加事件"})
    if delivery_manifest_path:
        manifest = Path(delivery_manifest_path)
        if not manifest.is_file():
            pending_finalize.append({"kind": "report_missing", "path": str(manifest),
                                     "next_action": "按收尾路径重新生成正式交付清单与报告（不重做已完成用例）"})
        elif phase_state_path:
            state_file = Path(phase_state_path)
            try:
                state = json.loads(state_file.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                state = None
            adjudicate = (((state or {}).get("phases") or {}).get("adjudicate") or {})
            recorded = (adjudicate.get("delivery")
                        or ((adjudicate.get("entry") or {}).get("delivery")) or {})
            if adjudicate.get("status") != "done" or Path(str(recorded.get("path") or "")).resolve() != manifest.resolve():
                pending_finalize.append({"kind": "delivery_unregistered", "path": str(manifest),
                                         "phase_state": str(state_file),
                                         "next_action": "报告已生成但阶段登记未完成；补登记实际产物并收尾，不重复签发/渲染"})
    next_actions = []
    for row in executable:
        next_actions.append({"kind": "run_executable", "case_id": row["case_id"],
                             "why": "独立可做项先推进"})
    for row in unknown:
        next_actions.append({"kind": "readback_unknown", "case_id": row["case_id"],
                             "why": row["next_action"]})
    for row in blocked:
        next_actions.append({"kind": "verify_recovery", "case_id": row["case_id"],
                             "why": "受阻依据与最新证据满足恢复条件后才新建关联尝试"})
    for row in pending_finalize:
        next_actions.append({"kind": "finalize", "detail": row["kind"],
                             "why": row["next_action"]})
    # 执行守卫只作为辅助状态接入：台账终态、计数、签名与结论上限优先，不被覆盖也不生成 PASS。
    guard_path = Path(guard_state_path) if guard_state_path else workspace / "execution-guard.json"
    guard_section = {"ok": True, "state": "absent", "compatible": True,
                     "next_actions": [], "unknowns": [], "forbidden": []}
    if guard_state_path or guard_path.exists():
        try:
            import execution_guard as _guard
            guard_target = context.get("target_url") if isinstance(context, dict) else None
            guard_section = _guard.resume(
                guard_path, round_id=summary.get("round_id"), target=guard_target)
        except Exception as exc:  # noqa: BLE001 - 守卫损坏/错绑不得放行写入，也不影响台账事实
            guard_section = {
                "ok": False, "state": "error",
                "error": getattr(exc, "code", "guard_invalid"),
                "message": str(exc),
                "next_actions": [{"kind": "guard_state_repair",
                                  "why": "执行守卫状态损坏或错绑：修复前禁止写操作，不覆盖台账终态"}],
                "forbidden": [{"kind": "all_writes",
                               "why": "守卫状态不可用，写操作不得放行"}],
            }
    done_ids = {row["case_id"] for row in done}
    if guard_section.get("ok"):
        for action in guard_section.get("next_actions") or []:
            if isinstance(action, dict):
                case = action.get("case_id")
                if case and case in done_ids:
                    continue  # 台账已终态：辅助状态不得追加执行或覆盖终态
                next_actions.append({**action, "source": "execution_guard"})
    else:
        next_actions.extend(guard_section.get("next_actions") or [])
    return {"ok": True, "round_id": summary.get("round_id"),
            "event_count": len(events), "writer_lock": lock,
            "active": active, "unknown": unknown, "executable": executable,
            "blocked": blocked, "done": done, "pending_finalize": pending_finalize,
            "next_actions": next_actions,
            "execution_guard": guard_section,
            "counts": summary.get("counts"), "verdict_ceiling": summary.get("verdict_ceiling"),
            "note": "只读恢复视图；不判定通过、不新增事件、不改历史、不清锁"}


def finalize_summary(workspace, design, context, *, bugs=None, phase_state=None,
                     attack_coverage=None, adversarial_gate=None, write_ops_ledger=None,
                     summary_path=None):
    """崩溃恢复收尾：只从可信事件重算并原子写摘要，不追加/改写事件。

    摘要已与重算结果一致时不重写（changed=false / already_finalized=true）；
    不触碰报告、交付清单或阶段状态，已收尾不会重复签发。
    """
    workspace = Path(workspace)
    before = len(read_events(workspace))
    summary = summarize(workspace, design, context, bugs=bugs, phase_state=phase_state,
                        attack_coverage=attack_coverage, adversarial_gate=adversarial_gate,
                        write_ops_ledger=write_ops_ledger)
    target = Path(summary_path) if summary_path else workspace / "ledger-summary.json"
    changed = True
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = None
        if existing == summary:
            changed = False
    if changed:
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
    after = len(read_events(workspace))
    if after != before:
        raise ValueError("finalize_summary 不应改变事件数")
    return {"summary_path": str(target), "event_count": after, "summary": summary,
            "changed": changed, "already_finalized": not changed}


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "begin", "finish", "summary", "resume", "finalize"):
        part = sub.add_parser(command)
        part.add_argument("workspace")
        part.add_argument("design")
        part.add_argument("context")
        if command == "init":
            part.add_argument("round_id")
            part.add_argument("--bugs")
            part.add_argument("--batches", help="case-generator 的 batches.json；提供且未闭环时拒绝建台账（不提供则留痕并压上限）")
            part.add_argument("--gate-report", help="设计门禁报告；提供且 fail 时拒绝建台账（不提供则留痕并压上限）")
            part.add_argument("--adversarial-gate", help="adversarial_gate.py 结论输出；未提供且无合资格豁免时结论上限压待核实（不拒绝建账）")
            part.add_argument("--adversarial-waiver", help="对抗循环豁免理由（纯只读小任务可用，留痕）")
            part.add_argument("--phase-state",
                              help="phase_gate.py 状态文件；未提供时留痕并压上限，阶段未走完放行流程时结论上限压待核实")
            part.add_argument("--attack-coverage",
                              help="attack_coverage.py 结论输出；未提供时留痕并压上限，攻击密度/判据独立性不达标时压上限")
            part.add_argument("--blocked-faces",
                              help="执行期阻断面登记 JSON 数组（每条 name/reason，建议附 alternative_channel/status）；"
                                   "R8：缺失只披露，「留待手动核验」不算已安排")
            part.add_argument("--data-shapes",
                              help="恶劣数据形状登记 JSON 数组（每条 shape/constructible/note；"
                                   "constructible ∈ constructible/request_needed/impossible）；"
                                   "S9：impossible 进 headline.uncovered")
        elif command == "begin":
            part.add_argument("attempt_id")
            part.add_argument("case_id")
            part.add_argument("intended_action")
        elif command == "finish":
            part.add_argument("result_json")
        elif command == "resume":
            part.add_argument("--summary", help="ledger-summary.json 路径（缺省 <workspace>/ledger-summary.json；真实任务根摘要可显式指定）")
            part.add_argument("--phase-state", help="phase_gate.py 状态文件（可选，用于识别待登记交付）")
            part.add_argument("--delivery-manifest",
                              help="已生成的交付清单路径（可选，用于识别 delivery_unregistered）")
            part.add_argument("--guard-state",
                              help="execution-guard.json 路径（可选；缺省自动发现 <workspace>/execution-guard.json）")
        elif command == "finalize":
            part.add_argument("--summary-out", help="摘要输出路径；缺省 <workspace>/ledger-summary.json")
            part.add_argument("--phase-state", help="phase_gate.py 状态文件（仅用于识别待登记交付，不改变摘要重算口径）")
            part.add_argument("--delivery-manifest",
                              help="已生成的交付清单路径（可选，返回尚未消除的 pending_finalize）")
        else:
            part.add_argument("--bugs")
            part.add_argument("--out", help="同时把完整 summary JSON 写入指定路径；缺省只打印 stdout")
            part.add_argument("--force", action="store_true",
                              help="显式允许原子替换 --out 已存在的文件；缺省独占新建，拒绝覆盖")
            part.add_argument("--phase-state", help="收尾复核用：同轮最终的 phase_gate.py 状态文件")
            part.add_argument("--attack-coverage", help="收尾复核用：同轮最终的 attack_coverage.py 结论输出")
            part.add_argument("--adversarial-gate", help="收尾复核用：同轮最终的 adversarial_gate.py 结论输出")
            part.add_argument("--write-ops-ledger",
                              help="写操作台账（figma write_ops_ledger.py 产物）；可选，仅对显式关联的只读修订对账")
    for command in ("begin-batch", "record-batch"):
        part = sub.add_parser(command)
        part.add_argument("workspace")
        part.add_argument("design")
        part.add_argument("context")
        part.add_argument("--file", required=True,
                          help=("批次计划 JSON（{\"batch_id\":..., \"probes\"/\"cases\":[...]}）"
                                if command == "begin-batch"
                                else "批次结果 JSON（数组，每条须带 batch_id，字段与 finish 一致）"))
    args = parser.parse_args()
    try:
        design, context = _load(args.design), _load(args.context)
        if args.command == "init":
            result = initialize(args.workspace, design, context, args.round_id,
                                _load(args.bugs) if args.bugs else None,
                                _load(args.batches) if args.batches else None,
                                _load(args.gate_report) if args.gate_report else None,
                                _load(args.adversarial_gate) if args.adversarial_gate else None,
                                args.adversarial_waiver,
                                _load(args.phase_state) if getattr(args, "phase_state", None) else None,
                                _load(args.attack_coverage) if getattr(args, "attack_coverage", None) else None,
                                _load(args.blocked_faces) if getattr(args, "blocked_faces", None) else None,
                                _load(args.data_shapes) if getattr(args, "data_shapes", None) else None)
        elif args.command == "begin":
            result = begin(args.workspace, design, context, args.attempt_id, args.case_id, args.intended_action)
        elif args.command == "finish":
            result = finish(args.workspace, design, context, **_load(args.result_json))
        elif args.command == "begin-batch":
            result = begin_batch(args.workspace, design, context, _load(args.file))
        elif args.command == "record-batch":
            result = record_batch(args.workspace, design, context, _load(args.file))
        elif args.command == "resume":
            result = resume_view(
                args.workspace, design, context,
                phase_state_path=getattr(args, "phase_state", None),
                delivery_manifest_path=getattr(args, "delivery_manifest", None),
                summary_path=getattr(args, "summary", None),
                guard_state_path=getattr(args, "guard_state", None))
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0 if result.get("ok") else 2
        elif args.command == "finalize":
            result = finalize_summary(
                args.workspace, design, context,
                summary_path=args.summary_out)
            remaining = resume_view(
                args.workspace, design, context,
                phase_state_path=getattr(args, "phase_state", None),
                delivery_manifest_path=getattr(args, "delivery_manifest", None),
                summary_path=args.summary_out)
            result["pending_finalize"] = remaining.get("pending_finalize") if remaining.get("ok") else []
            result["resume_ok"] = bool(remaining.get("ok"))
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0 if remaining.get("ok") else 2
        else:
            result = summarize(args.workspace, design, context, _load(args.bugs) if args.bugs else None,
                               phase_state=_load(args.phase_state) if args.phase_state else None,
                               attack_coverage=_load(args.attack_coverage) if args.attack_coverage else None,
                               adversarial_gate=_load(args.adversarial_gate) if args.adversarial_gate else None,
                               write_ops_ledger=_load(args.write_ops_ledger) if args.write_ops_ledger else None)
            if args.out:
                _write_json_summary(args.out, result, force=args.force)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except Exception as exc:
        print(f"Ledger input/state error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
