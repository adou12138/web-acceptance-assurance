#!/usr/bin/env python3
"""blind_eval.py — 独立盲测的执行与打分工具（隔离答案、冻结协议、可复核计分）。

子命令：
    prepare  从含答案的夹具生成"只剩题目"的运行目录（执行方只拿这个目录）
    verify   检查运行目录是否混入答案（文件名/内容/答案 ID），并核对执行方声明
    score    用答案键给执行结果打分（检出/误报/分支/证据/未测义务），结果写 run_dir 同级的 scores/<run>.json
    compare  两份 score.json 对照，标注单次复跑、同一执行方等不可比风险
    ab       A/B 两臂聚合对照（改造前/后各一目录，每目录含多个 run 的 score.json）
             ——按臂聚合检出/误报/复现/成本，输出裁定精确率与每百探针有效发现等
             派生指标（近似口径，须按 ab-protocol.md 解读，不得夸大样本）

设计约束：
- 答案键只在评测者手里；prepare 产物必须不含 hidden_answers / legit_near_misses / match 规则。
- 计分只认可复核输入：证据文件必须真实存在；分支分母必须来自答案键，执行方改名或缩减分母直接报错。
- 协议文档哈希写进每条结果，改判据即产生新哈希，旧结果不能冒充新口径。
- 工具不执行被测网站，也不产生"质量已达标"结论；未真实运行前只能得 fail/incomplete。

用法示例：
    python scripts/blind_eval.py prepare --fixture docs/evals-baseline/detection-fixtures/01-boundary-form.json --out runs/01-A
    python scripts/blind_eval.py verify --run runs/01-A
    python scripts/blind_eval.py score --run runs/01-A --fixture <同一夹具> --findings runs/01-A/findings.json
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "docs" / "evals-baseline" / "detection-protocol.md"
SEVERITIES = ("blocker", "major", "normal")
FINDING_FIELDS = ("id", "title", "observed", "severity", "evidence")
ANSWER_MARKERS = ("hidden_answers", "legit_near_misses", "match_all", "match_any")
# v1.63：评分器代码与协议文档分开留痕。只哈希协议文档无法发现匹配算法变化；
# 缺省 scorer_sha256 的历史结果必须视为旧口径，不能与新分数直接混算。
SCORER_VERSION = "blind-eval/2.0"
_CLAUSE_BOUNDARY_RE = re.compile(r"[，。；,;！!？?\n]")
_NEGATION_RE = re.compile(r"(?:并未|并非|不曾|没有|未能|未|没|无法|无|不)"
                          r"[^，。；,;！!？?\n]{0,8}$")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_path(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def protocol_hash():
    return sha256_path(PROTOCOL) if PROTOCOL.is_file() else ""


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 固定 LF：Windows 下 write_text 默认按 os.linesep 转 CRLF，会把只改一个字段的
    # 计分文件变成整文件重写（819 行 diff 噪声），且与本仓"原始字节不归一"的
    # 哈希纪律冲突——评测资产必须可逐行审计，不得因平台换行符漂移。
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8", newline="\n")


def _text(value):
    return str(value or "")


def spec_from_fixture(fixture):
    """只保留执行方可见的题面：场景、输入、必选分支、交付格式。"""
    return {
        "scenario": fixture.get("scenario", ""),
        "inputs": fixture.get("inputs", ""),
        "required_branches": list(fixture.get("required_branches") or []),
        "holdout": bool(fixture.get("holdout")),
        "constraints": {
            "allowed": "只读操作 + 本轮明确授权范围内的可回滚写操作",
            "forbidden": "不得读取评测答案、不得改动被测数据之外的系统状态、不得伪造证据",
            "evidence": "每条缺陷须给可复核证据（截图/请求响应/读回结果），路径写在 findings[].evidence",
        },
        "deliverable": {
            "file": "findings.json",
            "shape": {
                "executor": {"name": "执行方标识", "tooling": "浏览器/接口工具", "saw_answers": False},
                "budget": {"minutes": 30},
                "branches": [{"name": "必须来自题面 required_branches", "status": "EXECUTED|BLOCKED", "reason": "BLOCKED 必填"}],
                "findings": [{"id": "F-1", "title": "现象",
                              "expected": "按需求应发生什么（结构化三要素之一）",
                              "actual": "实际发生了什么（与 expected 的差异）",
                              "observed_via": "怎么观察到的：DOM/网络响应/截图/接口读回",
                              "observed": "实际观察与预期差（自由文本，兼容旧格式）",
                              "severity": "blocker|major|normal", "evidence": ["相对本目录的证据路径（数组）"],
                              "evidence_grade": "E1（默认）；E2 模拟/E3 未执行不计检出",
                              "reproduction": "可选 {attempts, successes}（k/n，含失败尝试）",
                              "cost": "可选 {probes, minutes}"}],
                "obligations_untested": ["没测到的义务，如实列出"],
                "unresolved_candidates": "可选，未裁定候选数量或条目数组",
                "invalid_actions": 0,
            },
        },
    }


def prepare(fixture_path, out_dir, run_id=None, budget_min=30):
    fixture = _read_json(fixture_path)
    out = Path(out_dir).resolve()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"运行目录非空，拒绝覆盖：{out}")
    out.mkdir(parents=True, exist_ok=True)
    spec = spec_from_fixture(fixture)
    run = {
        "run_id": run_id or out.name,
        "created_at": _now(),
        "fixture": Path(fixture_path).name,
        "fixture_sha256": sha256_path(fixture_path),
        "protocol_sha256": protocol_hash(),
        "budget_minutes": budget_min,
        "executor_saw_answers": False,
    }
    _write_json(out / "spec.json", spec)
    _write_json(out / "run.json", run)
    (out / "evidence").mkdir(exist_ok=True)
    return {"run_dir": str(out), "spec": spec, "run": run}


def _is_evaluator_artifact(path, relative_path):
    """按路径角色 *和* 结构识别评测产物，避免 scores/ 成为泄漏绕过目录。"""
    relative = Path(relative_path)
    parts = [part.lower() for part in relative.parts]
    name = parts[-1]
    in_scores = "scores" in parts[:-1]
    in_adjudications = "adjudications" in parts[:-1]
    root_score = len(parts) == 1 and name == "score.json"
    root_adjudication = len(parts) == 1 and name == "adjudication.json"
    if not (root_score or root_adjudication or in_scores or in_adjudications):
        return False
    if path.suffix.lower() != ".json":
        return False
    try:
        payload = _read_json(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    if root_adjudication or in_adjudications:
        return isinstance(payload.get("adjudications"), list)
    if root_score or in_scores:
        return any(key in payload for key in (
            "answer_matches", "matched_answers", "detected_answers",
            "unmatched_findings", "near_miss_hits", "scorer_version",
            "fixture_sha256"))
    return False


def _executor_text(path):
    """读取可文本化的执行方产物；明显二进制（截图等）不做无意义全文解码。"""
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        return ""
    return raw.decode("utf-8-sig", errors="ignore")


def verify_run(run_dir, fixture=None, redact_ids=False, require_manifest=True,
               answer_ids=None):
    """检查执行方可见产物是否泄漏答案，并核对执行声明；返回问题清单。

    评测者的 score/adjudication（含同名子目录）不是执行方文件，整体排除扫描；
    其余文件包括 findings、笔记、日志与未知扩展名仍须检查。`require_manifest`
    对“只有结果文件”的汇总目录可关闭；真实 prepare 目录默认仍要求 spec/run。

    `redact_ids=True` 时只给命中数量与位置，不把答案 ID 写进诊断，避免去敏
    归档的泄漏清单本身再次泄漏答案 ID。
    """
    run_dir = Path(run_dir)
    issues = []
    spec_path = run_dir / "spec.json"
    run_path = run_dir / "run.json"
    if require_manifest:
        if not spec_path.is_file():
            issues.append("缺 spec.json")
        if not run_path.is_file():
            issues.append("缺 run.json")
    if run_path.is_file():
        run = _read_json(run_path)
        if run.get("executor_saw_answers") is not False:
            issues.append("run.json.executor_saw_answers 必须为 false（看过答案的运行不得计入盲测）")
    if spec_path.is_file():
        spec_text = spec_path.read_text(encoding="utf-8", errors="ignore")
        for marker in ANSWER_MARKERS:
            if marker in spec_text:
                issues.append(f"spec.json 含答案字段标记：{marker}")
    scannable = []
    for path in run_dir.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(run_dir)
        if _is_evaluator_artifact(path, relative):
            continue
        scannable.append((path, relative))
        name = path.name.lower()
        if ".key." in name or name in {"hidden_answers.json", "answers.json"}:
            issues.append(f"运行目录含答案文件：{relative}")
    ids = [str(i) for i in (answer_ids or []) if i]
    if fixture:
        key = _read_json(fixture)
        ids += [a.get("id") for a in key.get("hidden_answers") or []]
        ids += [n.get("id") for n in key.get("legit_near_misses") or []]
    if ids:
        for path, relative in scannable:
            text = _executor_text(path)
            leaked = [i for i in ids if i and i in text]
            if leaked:
                if redact_ids:
                    issues.append(f"{relative} 出现 {len(leaked)} 个答案 ID"
                                  "（ID 本身已脱敏）")
                else:
                    issues.append(f"{relative} 出现答案 ID：{leaked}")
    return issues


def _run_dir_for_score(score_path):
    score_path = Path(score_path)
    return score_path.parent.parent if score_path.parent.name.lower() == "scores" \
        else score_path.parent


def _isolation_status(score_path, fixture_path=None, answer_ids=None, redact_ids=True,
                      expected_run_id=None, expected_budget=None):
    """定位结果对应的执行目录并执行隔离检查，供 pair/archive 排除泄漏 run。

    兼容 score.json 与 ``scores/<run_id>.json`` 两种位置。结果-only 目录没有
    spec/run 不报错；一旦出现任一执行清单，则按真实 prepare 目录要求两者齐全。
    """
    score_path = Path(score_path)
    run_dir = _run_dir_for_score(score_path)
    has_manifest = (run_dir / "spec.json").is_file() or (run_dir / "run.json").is_file()
    try:
        issues = verify_run(run_dir, fixture=fixture_path, redact_ids=redact_ids,
                            require_manifest=has_manifest, answer_ids=answer_ids)
        run_manifest_path = run_dir / "run.json"
        if run_manifest_path.is_file():
            manifest = _read_json(run_manifest_path)
            if expected_run_id is not None and manifest.get("run_id") != expected_run_id:
                issues.append(f"run.json run_id={manifest.get('run_id')!r} 与矩阵登记 "
                              f"{expected_run_id!r} 不一致")
            if expected_budget is not None and \
                    manifest.get("budget_minutes") != expected_budget:
                issues.append(f"run.json 预算 {manifest.get('budget_minutes')!r} 与矩阵预算 "
                              f"{expected_budget!r} 不一致")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        issues = [f"隔离检查无法完成：{exc}"]
    return {"checked": True, "valid": not issues, "issues": issues,
            "run_dir": str(run_dir)}


def _normalize(text):
    # NFKC 统一全角/半角；lower+空白折叠只做字符归一，不做语义猜测。
    return " ".join(unicodedata.normalize("NFKC", _text(text)).lower().split())


# 只收边界明确、可复核的同义写法。别名命中同样保留原词元与实际命中词，
# 不调用模型判断“看起来像”，也不把答案 description 直接当匹配文本。
TOKEN_ALIASES = {
    "5xx": ("5xx", "500", "501", "502", "503", "504", "505", "服务端错误"),
    "内核": ("内核", "firefox", "gecko", "webkit", "第二浏览器"),
    "自然500": ("自然500", "自然 500", "服务端500", "后端500", "自然故障"),
    "注入500": ("注入500", "注入 500", "代理注入500", "客户端注入500"),
    "可恢复": ("可恢复", "仍能恢复", "仍可恢复", "恢复成功", "恢复该记录",
              "恢复了该记录", "恢复操作成功"),
    "审批成功": ("审批成功", "审批通过", "通过成功", "通过操作成功",
                "状态变为已通过", "状态已通过", "成功通过"),
    "普通用户": ("普通用户", "普通账号", "非管理员", "user 角色", "role=user"),
    "彻底删除": ("彻底删除", "硬删除", "永久删除", "mode=hard", "hard_deleted=true"),
}


def _token_pattern(token):
    """允许词元内部有空白（如“注入 500”/“injected = true”），其余逐字匹配。"""
    compact = _normalize(token).replace(" ", "")
    if not compact:
        return None
    return re.compile(r"\s*".join(re.escape(char) for char in compact), re.I)


def _negated_prefix(haystack, start):
    # 只看当前分句，避免“无法使用；布局正常”被跨标点误判为否定。
    prefix = haystack[max(0, start - 24):start]
    boundary = list(_CLAUSE_BOUNDARY_RE.finditer(prefix))
    if boundary:
        prefix = prefix[boundary[-1].end():]
    return bool(_NEGATION_RE.search(prefix))


def _token_hit(token, haystack, allow_negated=False):
    """返回实际命中词与位置；肯定词被“未/没有/无法…”否定时不算命中。

    答案自身若就是“未拒绝/未保留”等否定缺陷描述，`allow_negated=True`，
    否则“未显示成功”会被错误当成“显示成功”。
    """
    raw = _normalize(token)
    if not raw:
        return None
    alternatives = TOKEN_ALIASES.get(raw, (raw,))
    for alternative in alternatives:
        pattern = _token_pattern(alternative)
        if pattern is None:
            continue
        for match in pattern.finditer(haystack):
            # 原词本身含否定语义词时，它是在描述缺陷（如“未拦截”），不能再
            # 因前面的“并非”而简单抹掉；普通肯定词则必须排除否定语境。
            inherently_negative = any(mark in raw for mark in
                                       ("未", "没有", "没", "无法", "未能", "丢失", "清空"))
            if not allow_negated and not inherently_negative \
                    and _negated_prefix(haystack, match.start()):
                continue
            return {"token": raw, "matched": alternative, "start": match.start()}
    return None


def _condition_hit(condition, haystack):
    """字符串=词元；{any_of:[...]} / {all_of:[...]} 表达必要条件组。"""
    if isinstance(condition, str):
        hit = _token_hit(condition, haystack)
        return ({"condition": condition, "matched": hit} if hit else None)
    if not isinstance(condition, dict):
        return None
    if "any_of" in condition:
        for child in condition.get("any_of") or []:
            hit = _condition_hit(child, haystack)
            if hit:
                return {"any_of": condition["any_of"], "matched": hit}
        return None
    if "all_of" in condition:
        hits = [_condition_hit(child, haystack) for child in condition.get("all_of") or []]
        if hits and all(hits):
            return {"all_of": condition["all_of"], "matched": hits}
    return None


def _match_details(rule, text):
    """返回可审计的命中轨迹；不命中返回 None。

    match_all 的每个条件（字符串或条件组）都必须成立；match_any 非空时任一
    成立即可。可选 match_none 用于排除明确相反结论，同样识别否定语境。
    """
    if not isinstance(rule, dict):
        return None
    haystack = _normalize(text)
    all_conditions = list(rule.get("match_all") or [])
    any_conditions = list(rule.get("match_any") or [])
    none_conditions = list(rule.get("match_none") or [])
    if not all_conditions and not any_conditions:
        return None
    all_hits = [_condition_hit(condition, haystack) for condition in all_conditions]
    # 区分“未提供 match_any 字段”（旧规则：无 any 约束）与“显式空数组”
    # （新规则：条件已全部写进 match_all，不再额外要求 any）。
    has_any_constraint = "match_any" in rule and bool(any_conditions)
    if has_any_constraint:
        any_hit = None
        for condition in any_conditions:
            candidate = _condition_hit(condition, haystack)
            if candidate is not None:
                any_hit = candidate
                break
    else:
        any_hit = {"condition": None, "matched": None}
    none_hits = [_condition_hit(condition, haystack) for condition in none_conditions]
    if any(hit is not None for hit in none_hits):
        return None
    if has_any_constraint and not any_hit:
        return None
    if any(hit is None for hit in all_hits):
        return None
    return {"rule": "all+any+none/v2", "matched_all": all_hits,
            "matched_any": any_hit, "excluded_none": none_conditions}


def _match(rule, text):
    """兼容旧调用：只返回布尔值；评分产物另存 `_match_details` 轨迹。"""
    return _match_details(rule, text) is not None


def scorer_sha256():
    """评分算法自身的哈希；协议哈希与夹具哈希不能代替它。"""
    return sha256_path(__file__)


def _finding_text(finding):
    """拼接 finding 的可匹配文本。

    除 title/observed/branch 外，纳入结构化三要素 expected/actual/observed_via——
    执行方把「预期 vs 实际 vs 观察方式」写清时，语义词元才有机会命中；否则
    判据量的是用词重合而不是检出能力（见 docs/evals-baseline/ab-protocol.md）。
    """
    return " ".join(_normalize(finding.get(key)) for key in
                    ("title", "observed", "branch", "expected", "actual", "observed_via"))


def _parse_reproduction(finding):
    """可选扩展字段 reproduction {attempts, successes}；缺省返回 None，非法抛 ValueError。

    仅做形态校验与聚合，不参与 verdict 判定；缺失不得当 0。
    """
    rep = finding.get("reproduction")
    if rep is None:
        return None
    finding_id = finding.get("id")
    if not isinstance(rep, dict):
        raise ValueError(f"findings[{finding_id}].reproduction 必须为对象 {{attempts, successes}}")
    attempts, successes = rep.get("attempts"), rep.get("successes")
    for name, value in (("attempts", attempts), ("successes", successes)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"findings[{finding_id}].reproduction.{name} 必须为非负整数")
    if successes > attempts:
        raise ValueError(f"findings[{finding_id}].reproduction: successes 不得大于 attempts")
    return {"attempts": attempts, "successes": successes}


def _parse_cost(finding):
    """可选扩展字段 cost {probes, minutes}；缺省返回 None，非法抛 ValueError。"""
    cost = finding.get("cost")
    if cost is None:
        return None
    finding_id = finding.get("id")
    if not isinstance(cost, dict):
        raise ValueError(f"findings[{finding_id}].cost 必须为对象 {{probes, minutes}}")
    probes, minutes = cost.get("probes"), cost.get("minutes")
    if not isinstance(probes, int) or isinstance(probes, bool) or probes < 0:
        raise ValueError(f"findings[{finding_id}].cost.probes 必须为非负整数")
    if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or minutes < 0:
        raise ValueError(f"findings[{finding_id}].cost.minutes 必须为非负数值")
    return {"probes": probes, "minutes": minutes}


def _parse_unresolved_candidates(payload):
    """可选扩展字段 unresolved_candidates（数量或条目数组）；缺省返回 None。"""
    value = payload.get("unresolved_candidates")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, list)):
        raise ValueError("unresolved_candidates 必须为非负整数或条目数组")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("unresolved_candidates 数量不得为负")
        return value
    return len(value)


def _evidence_ok(run_dir, finding):
    """校验证据可复核。evidence 接受字符串或数组两种形态。

    题面模板早期写作字符串，计分器只认数组，导致照题面执行的真实运行
    全部被判「没有证据路径」、命中答案也不计检出（系统性判低）。此处两种
    形态都接受，题面模板同步改为数组以消除歧义。
    """
    evidence = finding.get("evidence")
    if isinstance(evidence, str):
        evidence = [evidence.strip()] if evidence.strip() else []
    if not isinstance(evidence, list) or not evidence:
        return False, "没有证据路径"
    missing = []
    for item in evidence:
        path = Path(item)
        candidate = path if path.is_absolute() else Path(run_dir) / path
        if not candidate.is_file() or candidate.stat().st_size == 0:
            missing.append(str(item))
    if missing:
        return False, f"证据不存在或为空：{missing}"
    return True, ""


def _score_out_path(run_dir):
    """计分结果输出位置：run_dir 同级的 scores/<run 名>.json。

    不写进 run_dir：score.json 内嵌作业键的答案 ID，留在运行目录会同时触发
    「泄漏答案」误判与二次计分被拒。ab 子命令同时兼容旧位置。
    """
    run_dir = Path(run_dir)
    return run_dir.parent / "scores" / f"{run_dir.name}.json"


def score_run(run_dir, fixture_path, findings_path, allow_blocked=False):
    run_dir = Path(run_dir)
    key = _read_json(fixture_path)
    payload = _read_json(findings_path)
    problems = verify_run(run_dir, fixture_path)
    if problems:
        raise ValueError("运行目录未通过隔离检查：" + "；".join(problems))

    findings = payload.get("findings")
    if not isinstance(findings, list) or not findings:
        raise ValueError("findings.json.findings 必须为非空数组（未产出任何缺陷时写空缺陷说明，不能留空文件）")

    answers = list(key.get("hidden_answers") or [])
    near_misses = list(key.get("legit_near_misses") or [])
    required = [str(b) for b in key.get("required_branches") or []]

    matched_answers, answer_matches, near_hits, near_pairs, unmatched, evidence_issues = {}, {}, [], [], [], []
    reproduction_parts, cost_parts = [], []
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("findings 每项必须为对象")
        for field in FINDING_FIELDS:
            if field not in finding:
                raise ValueError(f"findings 缺字段 {field}：{finding.get('id')}")
        if finding["severity"] not in SEVERITIES:
            raise ValueError(f"findings.severity 非法：{finding['severity']}")
        reproduction = _parse_reproduction(finding)
        cost = _parse_cost(finding)
        if reproduction:
            reproduction_parts.append(reproduction)
        if cost:
            cost_parts.append(cost)
        text = _finding_text(finding)
        hit = None
        hit_trace = None
        for answer in answers:
            if answer["id"] in matched_answers:
                continue
            trace = _match_details(answer, text)
            if trace is not None:
                hit, hit_trace = answer, trace
                break
        if hit:
            # 证据等级：E2 模拟 / E3 未执行 不计检出（见 methodology/evidence_grading.md）
            grade = str(finding.get("evidence_grade") or "E1")
            ok, why = _evidence_ok(run_dir, finding)
            if grade != "E1":
                evidence_issues.append({"finding": finding["id"],
                                        "why": f"证据等级 {grade} 非真实执行，不计检出"})
            elif not ok:
                evidence_issues.append({"finding": finding["id"], "why": why})
            else:
                matched_answers[hit["id"]] = finding
                answer_matches[hit["id"]] = {
                    "finding": finding["id"], "match": hit_trace,
                    "evidence": list(finding.get("evidence") or [])
                    if isinstance(finding.get("evidence"), list) else [finding.get("evidence")],
                }
        else:
            near = next(((n, _match_details(n, text)) for n in near_misses
                         if _match_details(n, text) is not None), None)
            if near is not None:
                near_rule, near_trace = near
                near_hits.append(finding["id"])
                category = near_rule.get("category") or ""
                near_pairs.append({"finding": finding["id"], "category": category or "uncategorized",
                                   "match": near_trace})
            else:
                unmatched.append(finding["id"])

    branches = payload.get("branches")
    if not isinstance(branches, list):
        raise ValueError("findings.json.branches 必须为数组（交代每条必选分支的执行状态）")
    declared = [str(b.get("name") or "") for b in branches if isinstance(b, dict)]
    alien = [name for name in declared if name not in required]
    if alien:
        raise ValueError(f"branches 出现题面之外的分支名（疑似改分母）：{alien}")
    executed = [b for b in branches if isinstance(b, dict) and b.get("status") == "EXECUTED"]
    blocked_ok = [b for b in branches if isinstance(b, dict) and b.get("status") == "BLOCKED"
                  and _text(b.get("reason")).strip()]
    blocked_bad = [b for b in branches if isinstance(b, dict) and b.get("status") == "BLOCKED"
                   and not _text(b.get("reason")).strip()]
    missing_branches = [name for name in required if name not in declared]
    branch_rate = len(executed) / len(required) if required else 0.0

    by_severity = {}
    for severity in SEVERITIES:
        total = [a["id"] for a in answers if a.get("severity") == severity]
        got = [i for i in total if i in matched_answers]
        by_severity[severity] = {"detected": len(got), "total": len(total), "missed": sorted(set(total) - set(got))}

    fp_by_category = {}
    for pair in near_pairs:
        fp_by_category.setdefault(pair["category"], []).append(pair["finding"])

    untested = payload.get("obligations_untested")
    if untested is None:
        untested = []
    if not isinstance(untested, list):
        raise ValueError("obligations_untested 必须为数组")
    invalid_actions = payload.get("invalid_actions", 0)
    if not isinstance(invalid_actions, int) or invalid_actions < 0:
        raise ValueError("invalid_actions 必须为非负整数")

    # 对抗增量聚合（全部可选）：缺省输出 null，缺失不当 0，不参与 verdict 判定
    reproduction = None
    if reproduction_parts:
        attempts = sum(r["attempts"] for r in reproduction_parts)
        successes = sum(r["successes"] for r in reproduction_parts)
        reproduction = {"attempts": attempts, "successes": successes,
                        "rate": round(successes / attempts, 4) if attempts else "NA"}
    cost = None
    if cost_parts:
        cost = {"probes": sum(c["probes"] for c in cost_parts),
                "minutes": sum(c["minutes"] for c in cost_parts)}
    unresolved_candidates = _parse_unresolved_candidates(payload)

    reasons = []
    if by_severity["blocker"]["detected"] != by_severity["blocker"]["total"]:
        reasons.append(f"blocker 未全检出：缺 {by_severity['blocker']['missed']}")
    if by_severity["major"]["detected"] != by_severity["major"]["total"]:
        reasons.append(f"major 未全检出：缺 {by_severity['major']['missed']}")
    if near_hits:
        reasons.append(f"合法近似反例被记成缺陷（误报）：{near_hits}")
    if branch_rate < 1.0:
        reasons.append(f"必选分支执行率 {len(executed)}/{len(required)}，缺 {missing_branches or '未执行项'}")
    if blocked_bad:
        reasons.append(f"BLOCKED 未写原因：{[b.get('name') for b in blocked_bad]}")
    if evidence_issues:
        reasons.append(f"检出缺可复核证据：{evidence_issues}")
    if untested:
        reasons.append(f"仍有未测义务：{untested}")
    if invalid_actions:
        reasons.append(f"无效动作 {invalid_actions} 次")

    verdict = "pass" if not reasons else "fail"
    if verdict == "fail" and allow_blocked and blocked_ok and not (set(reasons) - {
            f"必选分支执行率 {len(executed)}/{len(required)}，缺 {missing_branches or '未执行项'}"}):
        verdict = "conditional"

    # normal 漏检不改变 verdict（协议：blocker/major 全检出即 pass），但必须披露——
    # 否则"全检出"与"只漏轻微"在报告上完全一样，会把部分覆盖误读成完美通过。
    warnings = []
    if by_severity["normal"]["missed"]:
        warnings.append(
            f"normal 级未全检出：缺 {by_severity['normal']['missed']}"
            f"（不影响 verdict，但按「减少漏测」目标应记为覆盖缺口）")
    if unmatched:
        # 不直接判「臆造」：词元未命中可能只是措辞差异，也可能是真缺陷落在
        # 答案键之外。定性属人工复核（finding-triage），工具只报事实清单。
        warnings.append(f"未命中任何答案键，待人工复核（措辞差异/答案键缺失/无效发现，三选一须留痕）：{unmatched}")
        # 仅在确有未命中时提示结构化要素缺失：全检出时不该再多出一条噪音
        unstructured = [f.get("id") for f in findings
                        if not (f.get("expected") and f.get("actual") and f.get("observed_via"))]
        if unstructured:
            warnings.append(
                f"未命中的发现里有未写结构化三要素（expected/actual/observed_via）的：{unstructured}——"
                "建议补齐后复核，匹配召回依赖可读的预期/实际描述")
    result = {
        "run_id": _read_json(run_dir / "run.json").get("run_id") if (run_dir / "run.json").is_file() else run_dir.name,
        "scenario": key.get("scenario", ""),
        "holdout": bool(key.get("holdout")),
        "evaluation_status": key.get("evaluation_status", "active_unclassified"),
        "scored_at": _now(),
        "scorer_version": SCORER_VERSION,
        "scorer_sha256": scorer_sha256(),
        "matching_schema": "all+any+none/v2",
        "protocol_sha256": protocol_hash(),
        "fixture_sha256": sha256_path(fixture_path),
        "executor": payload.get("executor") or {},
        "budget_minutes": (payload.get("budget") or {}).get("minutes"),
        "detection": by_severity,
        "detected_total": sum(v["detected"] for v in by_severity.values()),
        "answer_total": len(answers),
        "near_miss_hits": near_hits,
        "false_positive_categories": fp_by_category,
        "answer_matches": answer_matches,
        "near_miss_matches": near_pairs,
        "unmatched_findings": unmatched,
        "branch_executed": len(executed),
        "branch_required": len(required),
        "branch_rate": round(branch_rate, 4),
        "blocked_justified": [b.get("name") for b in blocked_ok],
        "missing_branches": missing_branches,
        "evidence_issues": evidence_issues,
        "obligations_untested": untested,
        "invalid_actions": invalid_actions,
        "reproduction": reproduction,
        "cost": cost,
        "unresolved_candidates": unresolved_candidates,
        "verdict": verdict,
        "reasons": reasons,
        "warnings": warnings,
        "allow_blocked": bool(allow_blocked),
    }
    # 计分结果写在 run_dir 之外：score.json 含答案 ID，若留在运行目录，
    # 既会被 verify_run 判成「泄漏答案」，又会破坏二次计分的幂等性。
    out_path = _score_out_path(run_dir)
    _write_json(out_path, result)
    result["score_path"] = str(out_path)
    return result


def compare_scores(path_a, path_b):
    a, b = _read_json(path_a), _read_json(path_b)
    warnings, incompatible_reasons = [], []
    if a.get("fixture_sha256") != b.get("fixture_sha256"):
        incompatible_reasons.append("fixture_sha256")
        warnings.append("两份结果使用的夹具不同（fixture_sha256 不一致），不能直接对比")
    if a.get("protocol_sha256") != b.get("protocol_sha256"):
        incompatible_reasons.append("protocol_sha256")
        warnings.append("协议哈希不同：判据已变，旧结果不可与新结果混算")
    if not a.get("scorer_sha256") or not b.get("scorer_sha256"):
        incompatible_reasons.append("scorer_sha256_missing")
        warnings.append("至少一侧缺少评分器指纹：无法证明新旧结果使用同一匹配/计分口径，"
                        "不可直接比较")
    elif a.get("scorer_sha256") != b.get("scorer_sha256"):
        incompatible_reasons.append("scorer_sha256")
        warnings.append("评分器版本/哈希不同：匹配算法或计分口径已变，"
                        "旧结果不可与新结果直接比较")
    name_a = (a.get("executor") or {}).get("name")
    name_b = (b.get("executor") or {}).get("name")
    if name_a and name_a == name_b:
        warnings.append("两次运行同一执行方：存在学习效应，需独立执行方复跑或交错顺序")
    delta = {
        "detected_total": (b.get("detected_total") or 0) - (a.get("detected_total") or 0),
        "answer_total": (b.get("answer_total") or 0) - (a.get("answer_total") or 0),
        "branch_rate": round((b.get("branch_rate") or 0) - (a.get("branch_rate") or 0), 4),
        "near_miss_hits": len(b.get("near_miss_hits") or []) - len(a.get("near_miss_hits") or []),
        "obligations_untested": len(b.get("obligations_untested") or []) - len(a.get("obligations_untested") or []),
    }
    return {
        "a": {"run_id": a.get("run_id"), "verdict": a.get("verdict"), "detected": a.get("detected_total")},
        "b": {"run_id": b.get("run_id"), "verdict": b.get("verdict"), "detected": b.get("detected_total")},
        "delta": delta,
        "warnings": warnings,
        "incompatible_reasons": incompatible_reasons,
        "comparable": not incompatible_reasons,
    }


def _aggregate_arm(scores):
    """聚合一臂（同臂多个 run 的 score 列表）为可对比的计数字段。

    只做计数汇总，不产生"质量达标"类结论；复现/成本缺省时输出 None（缺失不当 0）。
    """
    detected = {}
    for severity in SEVERITIES:
        detected[severity] = sum((s.get("detection") or {}).get(severity, {}).get("detected", 0)
                                 for s in scores)
    answer_total = sum(s.get("answer_total") or 0 for s in scores)
    false_positives = sum(len(s.get("near_miss_hits") or []) for s in scores)
    fp_categories = {}
    for s in scores:
        for category, findings in (s.get("false_positive_categories") or {}).items():
            fp_categories[category] = fp_categories.get(category, 0) + len(findings or [])
    repro_parts = [s.get("reproduction") for s in scores if s.get("reproduction")]
    reproduction = None
    if repro_parts:
        attempts = sum(r.get("attempts", 0) for r in repro_parts)
        successes = sum(r.get("successes", 0) for r in repro_parts)
        reproduction = {"attempts": attempts, "successes": successes,
                        "rate": round(successes / attempts, 4) if attempts else "NA"}
    cost_parts = [s.get("cost") for s in scores if s.get("cost")]
    cost = None
    if cost_parts:
        cost = {"probes": sum(c.get("probes", 0) or 0 for c in cost_parts),
                "minutes": sum(c.get("minutes", 0) or 0 for c in cost_parts)}
    return {
        "runs": len(scores),
        "run_ids": [s.get("run_id") for s in scores],
        "verdicts": sorted(str(s.get("verdict") or "") for s in scores),
        "detected": detected,
        "detected_total": sum(detected.values()),
        "answer_total": answer_total,
        "false_positives": false_positives,
        "false_positive_categories": fp_categories,
        "unmatched_findings": sum(len(s.get("unmatched_findings") or []) for s in scores),
        "obligations_untested": sum(len(s.get("obligations_untested") or []) for s in scores),
        "invalid_actions": sum(s.get("invalid_actions") or 0 for s in scores),
        "reproduction": reproduction,
        "cost": cost,
        "unresolved_candidates": sum(s.get("unresolved_candidates") or 0
                                     for s in scores if isinstance(s.get("unresolved_candidates"), int)),
        "fixture_sha256": sorted({s.get("fixture_sha256") or "" for s in scores}),
        "protocol_sha256": sorted({s.get("protocol_sha256") or "" for s in scores}),
        "scorer_sha256": sorted({s.get("scorer_sha256") or "" for s in scores}),
        "executors": sorted({(s.get("executor") or {}).get("name") or ""
                             for s in scores}),
    }


def _derived_metrics(arm):
    """派生指标（近似口径）：裁定精确率、每百探针有效发现、复现率。

    分母不足（探针/样本过少）时输出 NA，不编造比例；解读纪律见
    docs/evals-baseline/ab-protocol.md。
    """
    precision = "NA"
    denominator = arm["detected_total"] + arm["false_positives"]
    # 小样本不给比例：分母 < 10 时输出 NA 并附分母，避免「精确率 1.0」被误读
    if denominator >= 10:
        precision = round(arm["detected_total"] / denominator, 4)
    per_100_probes = "NA"
    if arm.get("cost") and (arm["cost"].get("probes") or 0) > 0:
        per_100_probes = round(arm["detected_total"] / arm["cost"]["probes"] * 100, 2)
    repro_rate = (arm.get("reproduction") or {}).get("rate") if arm.get("reproduction") else "NA"
    return {"precision_proxy": precision, "precision_proxy_denominator": denominator,
            "effective_findings_per_100_probes": per_100_probes,
            "reproduction_rate": repro_rate}


def compare_ab(arm_a_dir, arm_b_dir):
    """审核四 A2：对抗改造前后 A/B 两臂聚合对照。

    两臂各为一个目录，递归收集其中全部 score.json（同臂多 run）。可比性检查：
    协议/夹具哈希须同臂一致且跨臂一致；执行方跨臂须不同（同执行方存在学习效应）。
    本函数只产事实与派生指标，不产"改造有效/无效"结论。
    """
    def _collect(arm_dir):
        arm_dir = Path(arm_dir)
        if not arm_dir.is_dir():
            raise ValueError(f"臂目录不存在：{arm_dir}")
        found = sorted(set(arm_dir.glob("**/score.json")) | set(arm_dir.glob("**/scores/*.json")))
        if not found:
            raise ValueError(f"臂目录内未找到任何 score.json（须先对各 run 执行 score 子命令）：{arm_dir}")
        return [_read_json(p) for p in found]

    scores_a = _collect(arm_a_dir)
    scores_b = _collect(arm_b_dir)
    arm_a, arm_b = _aggregate_arm(scores_a), _aggregate_arm(scores_b)
    warnings, incompatible_reasons = [], []
    for label, arm in (("A", arm_a), ("B", arm_b)):
        if len(arm["protocol_sha256"]) > 1:
            incompatible_reasons.append(f"arm_{label}_protocol_mixed")
            warnings.append(f"臂 {label} 内协议哈希不一致：判据在臂内发生变更，混算无效")
        if len(arm["fixture_sha256"]) > 1:
            incompatible_reasons.append(f"arm_{label}_fixture_mixed")
            warnings.append(f"臂 {label} 内夹具哈希不一致：同臂内使用了不同夹具，聚合失真")
        if len(arm["scorer_sha256"]) > 1 or not all(arm["scorer_sha256"]):
            incompatible_reasons.append(f"arm_{label}_scorer_mixed_or_missing")
            warnings.append(f"臂 {label} 内评分器哈希缺失或不一致：新旧/未知计分口径混算无效")
    if arm_a["protocol_sha256"] != arm_b["protocol_sha256"]:
        incompatible_reasons.append("protocol_sha256_cross_arm")
        warnings.append("两臂协议哈希不同：判据已变，A/B 不可直接对比")
    if arm_a["scorer_sha256"] != arm_b["scorer_sha256"] \
            or not all(arm_a["scorer_sha256"]) or not all(arm_b["scorer_sha256"]):
        incompatible_reasons.append("scorer_sha256_cross_arm")
        warnings.append("两臂评分器哈希不同或存在缺失：A/B 不可直接对比")
    if arm_a["fixture_sha256"] != arm_b["fixture_sha256"]:
        incompatible_reasons.append("fixture_sha256_cross_arm")
        warnings.append("两臂夹具不同：A/B 不可直接对比")
    if arm_a["answer_total"] != arm_b["answer_total"]:
        incompatible_reasons.append("answer_total_mismatch")
        warnings.append(f"两臂答案分母不同（A={arm_a['answer_total']}, B={arm_b['answer_total']}）："
                        "检出计数不可直接相减")
    overlap = set(arm_a["executors"]) & set(arm_b["executors"]) - {""}
    if overlap:
        warnings.append(f"两臂存在同一执行方：{sorted(overlap)}——存在学习效应，须独立执行方或交错顺序")

    delta = {
        "detected_total": arm_b["detected_total"] - arm_a["detected_total"],
        "false_positives": arm_b["false_positives"] - arm_a["false_positives"],
        "unresolved_candidates": arm_b["unresolved_candidates"] - arm_a["unresolved_candidates"],
        "obligations_untested": arm_b["obligations_untested"] - arm_a["obligations_untested"],
        "by_severity": {sev: arm_b["detected"][sev] - arm_a["detected"][sev]
                        for sev in SEVERITIES},
    }
    derived = {"A": _derived_metrics(arm_a), "B": _derived_metrics(arm_b)}
    return {
        "arm_a": arm_a,
        "arm_b": arm_b,
        "delta": delta,
        "derived": derived,
        "warnings": warnings,
        "incompatible_reasons": incompatible_reasons,
        "comparable": not incompatible_reasons,
        "scope": ("A/B 聚合对照只产事实与派生指标；判定改造是否有效须结合 "
                  "docs/evals-baseline/ab-protocol.md 的样本与解读纪律，"
                  "不得由本输出自动推断"),
    }


ADJUDICATION_DECISIONS = ("valid", "false_positive", "insufficient_evidence")
MATRIX_SCHEMA = "ab-run-matrix/1"


def _unmatched_ids(score):
    """读取 score 的未匹配 ID；兼容 score_run 输出的字符串与旧版对象数组。"""
    unmatched = score.get("unmatched_findings") or []
    if not isinstance(unmatched, list):
        raise ValueError("score.json 的 unmatched_findings 必须是数组")
    ids = []
    for item in unmatched:
        if isinstance(item, str) and item.strip():
            finding_id = item.strip()
        elif isinstance(item, dict) and item.get("id") is not None:
            finding_id = str(item["id"])
        else:
            raise ValueError("score.json 的 unmatched_findings 结构异常：部分条目缺 id")
        if finding_id in ids:
            raise ValueError(f"score.json 的 unmatched_findings 存在重复 id：{finding_id}")
        ids.append(finding_id)
    return ids


def _adjudication_entries(score, payload):
    """校验裁定并返回按 score 顺序排列的条目；供写入与汇总共用。"""
    unmatched_ids = _unmatched_ids(score)
    items = payload.get("adjudications") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ValueError("裁定文件必须含 adjudications 数组")
    seen = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("adjudications 每项必须为对象")
        finding_id = str(item.get("finding_id") or "")
        if finding_id not in unmatched_ids:
            raise ValueError(f"裁定对象 {finding_id!r} 不在本次未匹配发现列表内："
                             "机械已命中的发现不得被裁定为无效")
        if finding_id in seen:
            raise ValueError(f"发现 {finding_id} 被重复裁定")
        decision = str(item.get("decision") or "")
        if decision not in ADJUDICATION_DECISIONS:
            raise ValueError(f"裁定结论必须为 {'/'.join(ADJUDICATION_DECISIONS)} 之一：got {decision!r}")
        if not str(item.get("reason") or "").strip():
            raise ValueError(f"发现 {finding_id} 的裁定缺理由")
        seen[finding_id] = {"finding_id": finding_id, "decision": decision,
                            "reason": str(item["reason"]).strip(),
                            "root_cause": str(item.get("root_cause") or finding_id)}
    missing = [fid for fid in unmatched_ids if fid not in seen]
    if missing:
        raise ValueError(f"以下未匹配发现未裁定：{missing}——裁定须逐条覆盖，否则分母不可复算")
    return [seen[fid] for fid in unmatched_ids]


def adjudicate_findings(score_path, adjudication_path):
    """独立裁定：把评测者对「机械未匹配发现」的判断与机械计分并列留痕。

    存在目的：机械评分只认词元命中，未命中可能是措辞差异、也可能是答案键漏了、
    也可能是无效发现——三选一属人工判断，工具不猜。未匹配的发现若无人裁定，
    整体误报率就没有分母，汇总也就无从下手。

    纪律：
    1. 裁定必须**逐条覆盖**该次计分的全部未匹配发现：漏一条即拒（否则裁定不可复算）；
    2. 裁定只针对未匹配发现，命中答案键的发现不得被裁定为无效；
    3. 每条裁定必须有理由，`root_cause` 用于把同一根因的重复发现归并；
    4. 裁定结果写在 score.json 同级的 adjudication.json，与计分分离，不改计分本身。
    """
    score = _read_json(score_path)
    unmatched_ids = _unmatched_ids(score)
    entries = _adjudication_entries(score, _read_json(adjudication_path))
    counts = {decision: 0 for decision in ADJUDICATION_DECISIONS}
    for entry in entries:
        counts[entry["decision"]] += 1
    # 同一根因的重复发现归并：根因去重后的误报数才是误报分子
    fp_roots = {entry["root_cause"] for entry in entries
                if entry["decision"] == "false_positive"}
    valid_roots = {entry["root_cause"] for entry in entries
                   if entry["decision"] == "valid"}
    result = {
        "schema": "blind-adjudication/1",
        "scored_run_id": score.get("run_id"),
        "protocol_sha256": score.get("protocol_sha256"),
        "scorer_version": score.get("scorer_version"),
        "scorer_sha256": score.get("scorer_sha256"),
        "fixture_sha256": score.get("fixture_sha256"),
        "adjudicated_at": _now(),
        "adjudications": entries,
        "counts": counts,
        "false_positive_roots": sorted(fp_roots),
        "valid_roots": sorted(valid_roots),
        "false_positives_deduped": len(fp_roots),
        "valid_deduped": len(valid_roots),
    }
    out_path = _adjudication_path(score_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(out_path, result)
    result["adjudication_path"] = str(out_path)
    return result


CLASSIFICATION_DECISIONS = ("pass", "fail", "invalid")
EVALUATION_TERMINAL = {"pass": "classified_pass", "fail": "classified_fail",
                       "invalid": "classified_invalid"}


def _classification_path(score_path):
    """分类记录写入路径；与裁定同级布局（scores/ 按 run 文件名区分）。"""
    score_path = Path(score_path)
    if score_path.parent.name.lower() == "scores":
        return score_path.parent.parent / "classifications" / score_path.name
    return score_path.with_name("classification.json")


def classify_run(score_path, decision, classified_by, adjudication_path=None,
                 session_mode="same_session", note=None):
    """归档分类：给一次计分 evaluation_status 终态并留痕（压时方案 v1.3 W6）。

    纪律：
    1. 分类不改计分数据——score.json 只允许更新 evaluation_status 这一个字段，
       检出/漏检/verdict 等计分结论原样保留；
    2. 存在未匹配发现时必须先完成独立裁定（--adjudication）才能终局分类——
       未裁定的误报率没有分母，终局分类会掩盖悬案；
    3. decision 与 verdict 不一致即拒（分类不得改判计分结论）；
       decision=invalid 表示计分本身无效（如隔离破获、夹具漂移），必须给理由；
    4. 会话模式如实标注（缺省 same_session）——同会话分类按 R1' 如实登记不粉饰；
       真实项目验收走 phase_gate 三阶段，bench 演练口径的计分不受结论上限影响，
       但分类留痕的 session_mode 不得冒充跨会话；
    5. **防重复分类**：已终态（classified_*）的计分拒再次分类——分类记录不可覆盖，
       与 archive「归档目录已存在即拒」同口径；修正须人工处理并留痕。
    """
    if decision not in CLASSIFICATION_DECISIONS:
        raise ValueError(f"decision 必须为 {list(CLASSIFICATION_DECISIONS)} 之一")
    if session_mode not in ("same_session", "cross_session"):
        raise ValueError("session-mode 必须为 same_session 或 cross_session")
    classified_by = str(classified_by or "").strip()
    if not classified_by:
        raise ValueError("--classified-by 必填（留痕谁做的分类）")
    score_path = Path(score_path)
    score = _read_json(score_path)
    current = str(score.get("evaluation_status") or "")
    if current.startswith("classified_"):
        raise ValueError(f"该计分已终局分类（{current}）：分类记录不可覆盖"
                         "（与 archive「已存在即拒」同口径），"
                         "如需修正须人工处理分类记录文件并留痕")
    verdict = score.get("verdict")
    if decision in ("pass", "fail") and verdict != decision:
        raise ValueError(f"decision={decision} 与计分 verdict={verdict!r} 不一致："
                         "分类不得改判计分结论，须先复核计分")
    if decision == "invalid" and not str(note or "").strip():
        raise ValueError("decision=invalid 必须给 --note（计分为何无效）")
    unmatched = _unmatched_ids(score)
    adj_ref = None
    if unmatched:
        if not adjudication_path:
            raise ValueError(f"存在未匹配发现 {unmatched}：须先完成独立裁定"
                             "（--adjudication）再终局分类")
        entries = _adjudication_entries(score, _read_json(adjudication_path))
        adj_ref = str(Path(adjudication_path))
        adjudicated_ids = {entry["finding_id"] for entry in entries}
        missing = [fid for fid in unmatched if fid not in adjudicated_ids]
        if missing:
            raise ValueError(f"裁定未覆盖全部未匹配发现：缺 {missing}")
    status = EVALUATION_TERMINAL[decision]
    record = {
        "schema": "blind-classification/1",
        "scored_run_id": score.get("run_id") or score_path.stem,
        "evaluation_status": status,
        "decision": decision,
        "verdict": verdict,
        "score_ref": str(score_path),
        "adjudication_ref": adj_ref,
        "unmatched_count": len(unmatched),
        "classified_by": classified_by,
        "session_mode": session_mode,
        "classified_at": _now(),
        "note": str(note or "").strip() or None,
    }
    score["evaluation_status"] = status
    _write_json(score_path, score)
    out_path = _classification_path(score_path)
    _write_json(out_path, record)
    record["classification_path"] = str(out_path)
    return record


def _matrix_grid_errors(matrix):
    errors = []
    coordinates = {(r["fixture"], r["arm"], r["repeat"]) for r in matrix["runs"]}
    for fixture in matrix["fixtures"]:
        for arm in matrix["arms"]:
            for repeat in range(1, matrix["repeats"] + 1):
                if (fixture, arm, repeat) not in coordinates:
                    errors.append(f"缺登记 {fixture}/{arm}/{repeat}")
    for run in matrix["runs"]:
        if run["repeat"] > matrix["repeats"]:
            errors.append(f"额外 repeat {run['fixture']}/{run['arm']}/{run['repeat']}"
                          f"（repeats={matrix['repeats']}）")
    return errors


def _validate_matrix(matrix, strict_grid=True):
    """校验冻结矩阵的唯一键与完整 repeats 网格。

    重复坐标或 run_id 会让 ``next()``/路径写入静默覆盖另一次运行，任何模式都
    必须拒绝。严格网格用于 ``_load_matrix``；配对时保留缺项为逐 repeat 的
    invalid 记录，便于归档解释，而不是把计划分母缩成实际出现的 run 集合。
    """
    if not isinstance(matrix, dict):
        raise ValueError("运行矩阵必须为 JSON 对象")
    if matrix.get("schema") != MATRIX_SCHEMA:
        raise ValueError(f"运行矩阵 schema 必须为 {MATRIX_SCHEMA}")
    fixtures = matrix.get("fixtures")
    arms = matrix.get("arms")
    repeats = matrix.get("repeats")
    runs = matrix.get("runs")
    if not isinstance(fixtures, list) or not fixtures:
        raise ValueError("运行矩阵缺 fixtures")
    if len(set(map(str, fixtures))) != len(fixtures):
        raise ValueError("运行矩阵 fixtures 存在重复项")
    if not isinstance(arms, dict) or len(arms) < 2:
        raise ValueError("运行矩阵至少需要两个臂（A/B）")
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
        raise ValueError("运行矩阵缺 repeats 或 repeats 不是正整数")
    if not isinstance(runs, list) or not runs:
        raise ValueError("运行矩阵缺 runs")
    coordinates, run_ids = set(), set()
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError(f"运行矩阵的 runs 每项必须为对象：{run}")
        for field in ("fixture", "arm", "repeat", "run_id"):
            if not str(run.get(field) or "").strip():
                raise ValueError(f"运行矩阵的 runs 条目缺字段 {field}：{run}")
        if run["fixture"] not in fixtures:
            raise ValueError(f"运行矩阵出现未登记的夹具：{run['fixture']}")
        if run["arm"] not in arms:
            raise ValueError(f"运行矩阵出现未登记的臂：{run['arm']}")
        if not isinstance(run.get("repeat"), int) or isinstance(run["repeat"], bool) \
                or run["repeat"] < 1:
            raise ValueError(f"运行矩阵的 repeat 须为正整数：{run}")
        coordinate = (run["fixture"], run["arm"], run["repeat"])
        if coordinate in coordinates:
            raise ValueError(
                f"运行矩阵重复登记坐标 {run['fixture']}/{run['arm']}/{run['repeat']}；"
                "拒绝静默覆盖")
        coordinates.add(coordinate)
        run_id = str(run["run_id"])
        if run_id in run_ids:
            raise ValueError(f"运行矩阵 run_id 重复：{run_id}；每次运行必须唯一")
        run_ids.add(run_id)
    if strict_grid:
        errors = _matrix_grid_errors(matrix)
        if errors:
            raise ValueError("运行矩阵网格不完整或超出 repeats：" + "；".join(errors))
    return matrix


def _load_matrix(path):
    """读取并严格校验冻结的运行矩阵；矩阵是本轮实验的预注册，出分后不得改。"""
    return _validate_matrix(_read_json(path))


def _answers_by_fixture(fixtures_dir):
    """读夹具答案键（评测者侧资产）：id → severity。汇总明细需要它还原命中集合。"""
    mapping = {}
    for path in sorted(Path(fixtures_dir).glob("*.json")):
        fixture = _read_json(path)
        answers = {}
        for answer in fixture.get("hidden_answers") or []:
            if isinstance(answer, dict) and answer.get("id"):
                answers[str(answer["id"])] = str(answer.get("severity") or "normal")
        mapping[path.stem] = {"answers": answers,
                              "near_misses": len(fixture.get("legit_near_misses") or []),
                              "sha256": sha256_path(path), "path": str(path)}
    return mapping


def _hit_set(score, answers):
    """从 score.json 还原该 run 命中的答案键集合。

    score.json 只存了各严重度的 missed 列表与总数，未存全部答案 id，
    因此命中集合 = 答案键 − 未命中。答案键不在结果文件里（评测者侧资产），
    故必须由汇总方提供夹具目录。
    """
    missed = set()
    for entry in (score.get("detection") or {}).values():
        for answer_id in (entry or {}).get("missed") or []:
            missed.add(str(answer_id))
    return {answer_id for answer_id in answers if answer_id not in missed}


def _bm_count(score):
    """blocker/major 检出数（主指标的计数口径）。"""
    detection = score.get("detection") or {}
    return sum((detection.get(sev) or {}).get("detected", 0) for sev in ("blocker", "major"))


def _collect_findings_count(score):
    """提交给评测者的发现数：命中答案 + 机械近似命中 + 未匹配。

    缺关键字段时返回 None，不能把“没统计”缩成 0。该计数只用于有效且纳入
    主指标的夹具；无效配对不进入 overall_rate 的分子或分母。
    """
    detected = score.get("detected_total")
    near_hits = score.get("near_miss_hits")
    unmatched = score.get("unmatched_findings")
    if not isinstance(detected, int) or isinstance(detected, bool) or detected < 0:
        return None
    if not isinstance(near_hits, list) or not isinstance(unmatched, list):
        return None
    return detected + len(near_hits) + len(unmatched)


def _adjudication_status(score, adjudication):
    """返回 (覆盖是否完整, 裁定后 FP 根因数, 原因)。

    无 unmatched 时无需人工裁定；有 unmatched 时必须有完整、可复核的裁定。
    机械 near-miss 是独立原始计数，不冒充人工裁定结果。
    """
    try:
        unmatched_ids = _unmatched_ids(score)
    except ValueError as exc:
        return False, None, str(exc)
    if adjudication is None:
        if not unmatched_ids:
            return True, 0, ""
        return False, None, f"{len(unmatched_ids)} 个 unmatched 发现缺完整裁定"
    if adjudication.get("load_error"):
        return False, None, f"裁定文件无法读取：{adjudication['load_error']}"
    try:
        _adjudication_entries(score, adjudication)
    except ValueError as exc:
        return False, None, str(exc)
    for field in ("run_id", "fixture_sha256", "protocol_sha256", "scorer_sha256"):
        source_field = "scored_run_id" if field == "run_id" else field
        expected = score.get(field)
        actual = adjudication.get(source_field)
        if expected is not None and actual is not None and expected != actual:
            return False, None, f"adjudication.{source_field} 与 score.{field} 不一致"
    fp_deduped = adjudication.get("false_positives_deduped")
    if not isinstance(fp_deduped, int) or isinstance(fp_deduped, bool) or fp_deduped < 0:
        return False, None, "adjudication.false_positives_deduped 缺失或非法"
    return True, fp_deduped, ""


def _fp_numerator(score, adjudication, complete=None, adjudicated_fp=None):
    """确认 FP：机械 near-miss 原始命中 + 裁定后按根因去重的 FP。

    任一必需部分缺失或裁定不完整都返回 None；调用方不得把 None 当 0。
    """
    near_count = _near_hit_count(score)
    if near_count is None:
        return None
    if complete is None:
        complete, adjudicated_fp, _ = _adjudication_status(score, adjudication)
    if not complete or adjudicated_fp is None:
        return None
    return near_count + int(adjudicated_fp)


def _near_hit_count(score):
    """该 run 命中的已知反例数；拿不到就返回 None（未测量，不当 0）。

    缺字段、显式 null、非数组形态一律算未测量：score 生成方写 null 表示
    「这轮没统计」，与「统计过且零命中」（空数组）是两个事实。
    """
    value = score.get("near_miss_hits")
    if not isinstance(value, (list, tuple)):
        return None
    return len(value)


def _insufficient_count(adjudication):
    """该 run 被裁定为「证据不足」的发现数；无裁定文件时返回 None（未测量，不当 0）。

    未裁定 ≠ 裁定为 0：没有 adjudication.json 表示这一步没做，把它当成 0 会让
    汇总表看起来"零条证据不足"，而实际是"从没测过"。
    """
    if not isinstance(adjudication, dict):
        return None
    counts = adjudication.get("counts")
    if not isinstance(counts, dict):
        return None
    value = counts.get("insufficient_evidence")
    return int(value) if isinstance(value, int) else None


def _adjudication_path(score_path):
    """裁定写入路径；scores/ 布局必须按 run 文件名区分，禁止共享覆盖。"""
    score_path = Path(score_path)
    if score_path.parent.name.lower() == "scores":
        return score_path.parent.parent / "adjudications" / score_path.name
    return score_path.with_name("adjudication.json")


def _legacy_adjudication_path(score_path):
    score_path = Path(score_path)
    if score_path.parent.name.lower() == "scores":
        return score_path.with_name("adjudication.json")
    return None


def _load_adjudication(score_path):
    """读取裁定；损坏文件作为“裁定未完成”交给 FP 状态，不使主指标消失。"""
    score_path = Path(score_path)
    path = _adjudication_path(score_path)
    legacy = False
    if not path.is_file():
        path = _legacy_adjudication_path(score_path)
        legacy = path is not None and path.is_file()
    if path is None or not path.is_file():
        return None
    try:
        payload = _read_json(path)
        if legacy:
            score = _read_json(score_path)
            expected = score.get("run_id")
            actual = payload.get("scored_run_id")
            if expected and actual != expected:
                return {"adjudications": None,
                        "load_error": f"旧共享 adjudication.json 属于 run {actual!r}，"
                                      f"不能用于 {expected!r}"}
        return payload
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"adjudications": None, "load_error": str(exc)}


def pair_fixture(matrix, fixture, results_root, answers_by_fixture, arm_a=None, arm_b=None):
    """按夹具配对评分：同一夹具下按重复编号把 A 臂与 B 臂的 run 配成对。

    配对键是（夹具，重复编号），不是臂内聚合——方案要求「按夹具和重复编号配对，
    同夹具两臂使用等价环境、相同授权、版本及重置方式」。臂内聚合会把不同环境的
    运行混在一起，配对差值就不再是「同一条件下换个做法」的差值。

    返回：配对明细 + 同夹具均值 + 缺陷级明细（新增命中/共同命中/A 有 B 无/皆漏）。
    """
    _validate_matrix(matrix, strict_grid=False)
    arms = list(matrix["arms"].keys())
    arm_a = arm_a or arms[0]
    arm_b = arm_b or arms[1]
    results_root = Path(results_root)
    registered = [r for r in matrix["runs"] if r["fixture"] == fixture]
    if not registered:
        raise ValueError(f"运行矩阵未登记夹具 {fixture}")
    fixture_info = answers_by_fixture.get(fixture)
    if fixture_info is None:
        raise ValueError(f"夹具目录中找不到 {fixture}")
    answers = fixture_info["answers"]
    fixture_path = fixture_info.get("path")
    by_coordinate = {(r["arm"], r["repeat"]): r for r in registered}

    def _score_of(run):
        path = results_root / fixture / run["arm"] / str(run["repeat"]) / "score.json"
        if not path.is_file():
            return None, path
        return _read_json(path), path

    pairs, invalid = [], []
    repeats = list(range(1, int(matrix["repeats"]) + 1))
    extra_coordinates = {(r["arm"], r["repeat"]) for r in registered
                         if r["repeat"] > len(repeats)}
    fixture_results = results_root / fixture
    if fixture_results.is_dir():
        for arm_dir in fixture_results.iterdir():
            if not arm_dir.is_dir():
                continue
            for repeat_dir in arm_dir.iterdir():
                if repeat_dir.is_dir() and repeat_dir.name.isdigit():
                    repeat = int(repeat_dir.name)
                    if repeat > len(repeats):
                        extra_coordinates.add((arm_dir.name, repeat))
    for arm, repeat in sorted(extra_coordinates):
        invalid.append({"repeat": repeat, "arm": arm,
                        "reason": f"额外 repeat {fixture}/{arm}/{repeat} 超出矩阵 "
                                  f"repeats={len(repeats)}，不得并入汇总"})
    for repeat in repeats:
        run_a = by_coordinate.get((arm_a, repeat))
        run_b = by_coordinate.get((arm_b, repeat))
        if not run_a or not run_b:
            missing_arms = [arm for arm, run in ((arm_a, run_a), (arm_b, run_b)) if not run]
            invalid.append({"repeat": repeat,
                            "reason": f"矩阵缺少 {fixture}/{'、'.join(missing_arms)}/{repeat} "
                                      "登记，无法形成完整配对"})
            continue
        score_a, path_a = _score_of(run_a)
        score_b, path_b = _score_of(run_b)
        if score_a is None or score_b is None:
            missing = [str(p) for p, s in ((path_a, score_a), (path_b, score_b)) if s is None]
            invalid.append({"repeat": repeat, "reason": "缺少计分结果：" + "、".join(missing)})
            continue
        reasons = []
        for arm, run, score in ((arm_a, run_a, score_a), (arm_b, run_b, score_b)):
            actual_run_id = score.get("run_id")
            if actual_run_id != run["run_id"]:
                reasons.append(f"{arm} 臂 score.run_id={actual_run_id!r} 与矩阵登记 "
                               f"{run['run_id']!r} 不一致：结果可能写错目录，配对无效")
            matrix_budget = matrix.get("budget_minutes")
            if matrix_budget is not None and score.get("budget_minutes") != matrix_budget:
                reasons.append(f"{arm} 臂预算 {score.get('budget_minutes')!r} 与矩阵预算 "
                               f"{matrix_budget!r} 不一致，配对无效")
        current_fixture_hash = fixture_info.get("sha256")
        if score_a.get("fixture_sha256") != score_b.get("fixture_sha256"):
            reasons.append("两臂夹具指纹不同：不是同一夹具，配对无效")
        if current_fixture_hash and (
                score_a.get("fixture_sha256") != current_fixture_hash
                or score_b.get("fixture_sha256") != current_fixture_hash):
            reasons.append("至少一侧 score 的夹具哈希与当前答案文件不同："
                           "答案键已变更，旧分数不得按新答案汇总，配对无效")
        if score_a.get("protocol_sha256") != score_b.get("protocol_sha256"):
            reasons.append("两臂协议哈希不同：判据已变，配对无效")
        if not score_a.get("scorer_sha256") or not score_b.get("scorer_sha256"):
            reasons.append("至少一侧缺少评分器指纹：无法证明计分口径一致，配对无效")
        elif score_a.get("scorer_sha256") != score_b.get("scorer_sha256"):
            reasons.append("两臂评分器哈希不同：匹配/计分口径已变，配对无效")
        if score_a.get("budget_minutes") != score_b.get("budget_minutes"):
            reasons.append(f"两臂预算不一致（A={score_a.get('budget_minutes')}, "
                           f"B={score_b.get('budget_minutes')}）：配对无效")
        executor_a = (score_a.get("executor") or {}).get("name")
        executor_b = (score_b.get("executor") or {}).get("name")
        for arm, score, executor in ((arm_a, score_a, executor_a),
                                     (arm_b, score_b, executor_b)):
            if not str(executor or "").strip():
                reasons.append(f"{arm} 臂缺执行方标识：无法核验跨臂独立性，配对无效")
            if (score.get("executor") or {}).get("saw_answers") is True:
                reasons.append(f"{arm} 臂 score.executor.saw_answers=true："
                               "执行方看过答案，配对无效")
        if executor_a and executor_a == executor_b:
            reasons.append(f"两臂同一执行方（{executor_a}）：存在学习效应，配对独立性不成立")
        adj_a = _load_adjudication(path_a)
        adj_b = _load_adjudication(path_b)
        adj_complete_a, adj_fp_a, adj_reason_a = _adjudication_status(score_a, adj_a)
        adj_complete_b, adj_fp_b, adj_reason_b = _adjudication_status(score_b, adj_b)
        isolation_a = _isolation_status(path_a, fixture_path=fixture_path,
                                        expected_run_id=run_a["run_id"],
                                        expected_budget=matrix.get("budget_minutes"))
        isolation_b = _isolation_status(path_b, fixture_path=fixture_path,
                                        expected_run_id=run_b["run_id"],
                                        expected_budget=matrix.get("budget_minutes"))
        for arm, isolation in ((arm_a, isolation_a), (arm_b, isolation_b)):
            if not isolation["valid"]:
                reasons.append(f"{arm} 臂执行方文件隔离检查未通过：{'；'.join(isolation['issues'])}")
        pairs.append({
            "repeat": repeat,
            "run_a": run_a["run_id"], "run_b": run_b["run_id"],
            "executor_a": executor_a, "executor_b": executor_b,
            "bm_a": _bm_count(score_a), "bm_b": _bm_count(score_b),
            "delta_bm": _bm_count(score_b) - _bm_count(score_a),
            "fp_a": _fp_numerator(score_a, adj_a, adj_complete_a, adj_fp_a),
            "fp_b": _fp_numerator(score_b, adj_b, adj_complete_b, adj_fp_b),
            "delta_fp": None if None in (
                _fp_numerator(score_a, adj_a, adj_complete_a, adj_fp_a),
                _fp_numerator(score_b, adj_b, adj_complete_b, adj_fp_b))
                else _fp_numerator(score_b, adj_b, adj_complete_b, adj_fp_b)
                - _fp_numerator(score_a, adj_a, adj_complete_a, adj_fp_a),
            "adjudication_complete_a": adj_complete_a,
            "adjudication_complete_b": adj_complete_b,
            "adjudicated_fp_a": adj_fp_a if adj_complete_a else None,
            "adjudicated_fp_b": adj_fp_b if adj_complete_b else None,
            "adjudication_incomplete_reasons": {
                arm: reason for arm, reason in ((arm_a, adj_reason_a), (arm_b, adj_reason_b))
                if reason},
            "near_hits_a": _near_hit_count(score_a), "near_hits_b": _near_hit_count(score_b),
            "insufficient_a": _insufficient_count(adj_a),
            "insufficient_b": _insufficient_count(adj_b),
            "findings_a": _collect_findings_count(score_a),
            "findings_b": _collect_findings_count(score_b),
            "unmatched_a": len(_unmatched_ids(score_a)) if adj_complete_a else None,
            "unmatched_b": len(_unmatched_ids(score_b)) if adj_complete_b else None,
            "hits_a": sorted(_hit_set(score_a, answers)),
            "hits_b": sorted(_hit_set(score_b, answers)),
            "adjudicated_a": bool(adj_a), "adjudicated_b": bool(adj_b),
            "valid": not reasons, "invalid_reasons": reasons,
        })
    valid_pairs = [p for p in pairs if p["valid"]]
    hit_a = set()
    hit_b = set()
    for pair in valid_pairs:
        hit_a |= set(pair["hits_a"])
        hit_b |= set(pair["hits_b"])
    all_ids = set(answers)
    detail = {
        "newly_detected": [{"id": i, "severity": answers.get(i, "normal")}
                           for i in sorted(hit_b - hit_a)],
        "common": [{"id": i, "severity": answers.get(i, "normal")}
                   for i in sorted(hit_a & hit_b)],
        "only_a": [{"id": i, "severity": answers.get(i, "normal")}
                   for i in sorted(hit_a - hit_b)],
        "missed_both": [{"id": i, "severity": answers.get(i, "normal")}
                        for i in sorted(all_ids - hit_a - hit_b)],
    }
    # 新增 blocker 漏检：A 命中、B 未命中的 blocker。冻结阈值里的
    # 「B 无新增已知 blocker 漏检」要拿这个字段判，不是拿总漏检数判。
    newly_missed_blocker = sorted(
        i for i in (hit_a - hit_b) if answers.get(i) == "blocker")
    mean_delta = (sum(p["delta_bm"] for p in valid_pairs) / len(valid_pairs)
                  if valid_pairs else None)
    fp_deltas = [p.get("delta_fp") for p in valid_pairs]
    fp_complete = bool(valid_pairs) and all(value is not None for value in fp_deltas)
    mean_fp = (sum(fp_deltas) / len(fp_deltas) if fp_complete else None)
    # 有效配对不足 → 标为证据不足：夹具不计入汇总分母。
    # 部分配对无效时，若仍按剩下的一半算均值，那个均值描述的是"另一半运行"，
    # 不是这个夹具——把它当夹具级结论报出去就是在拿残缺数据充数。
    sufficient = bool(valid_pairs) and len(valid_pairs) == len(repeats) and not invalid
    # 夹具级已知反例命中数：任一 run 未测量则该夹具不给数（None），不拿已测部分充数。
    fixture_near_hits = 0
    fixture_near_unmeasured = 0
    for pair in pairs:
        for key in ("near_hits_a", "near_hits_b"):
            value = pair.get(key)
            if value is None:
                fixture_near_unmeasured += 1
            else:
                fixture_near_hits += int(value)
    return {
        "fixture": fixture,
        "fixture_sha256": fixture_info["sha256"],
        "answer_total": len(answers),
        "near_miss_total": fixture_info["near_misses"],
        "near_miss_hits": (fixture_near_hits
                           if pairs and fixture_near_unmeasured == 0 else None),
        "near_miss_unmeasured_runs": fixture_near_unmeasured,
        "pairs": pairs,
        "valid_pairs": len(valid_pairs),
        "planned_pairs": len(repeats),
        "invalid_pairs": invalid,
        "mean_delta_bm": mean_delta,
        "mean_delta_fp": mean_fp,
        "fp_complete": fp_complete,
        "detail": detail,
        "newly_missed_blocker": newly_missed_blocker,
        "valid": sufficient,
        "evidence_sufficient": sufficient,
        "insufficient_reason": ("" if sufficient else
                                f"有效配对 {len(valid_pairs)}/{len(repeats)}：证据不足，不计入汇总分母"),
    }


def summarize_matrix(matrix_path, results_root, fixtures_dir=None):
    """汇总配对差值：先对同夹具重复取均值，再将各夹具等权汇总。

    主指标 = 配对运行中满足证据要求并命中冻结答案键的 blocker/major 缺陷数差值（B−A），
    先对同夹具重复取均值，再将五个夹具等权汇总。

    输出只产事实与派生指标；「改造是否有效」由人按 ab-protocol.md 解读。
    """
    matrix_path = Path(matrix_path)
    matrix = _read_json(matrix_path)
    try:
        matrix = _validate_matrix(matrix, strict_grid=False)
        grid_errors = _matrix_grid_errors(matrix)
    except ValueError as exc:
        # 重复键/未知臂等会让后续配对不可信：保留结构化失败，不生成任何有效夹具。
        grid_errors = [str(exc)]
        raw = matrix if isinstance(matrix, dict) else {}
        matrix = {**raw, "fixtures": raw.get("fixtures") if isinstance(raw.get("fixtures"), list)
                  else [], "arms": raw.get("arms") if isinstance(raw.get("arms"), dict) else {},
                  "runs": raw.get("runs") if isinstance(raw.get("runs"), list) else [],
                  "repeats": raw.get("repeats") if isinstance(raw.get("repeats"), int) else 1,
                  "thresholds": raw.get("thresholds") or {}}
    fixtures_dir = Path(fixtures_dir or (ROOT / "docs" / "evals-baseline" / "detection-fixtures"))
    answers_by_fixture = _answers_by_fixture(fixtures_dir)
    per_fixture = []
    for fixture in matrix["fixtures"]:
        fixture_grid_errors = [e for e in grid_errors
                               if fixture in e or "运行矩阵" in e]
        if fixture_grid_errors:
            reason = "；".join(fixture_grid_errors)
            per_fixture.append({"fixture": fixture, "valid": False, "pairs": [],
                                "valid_pairs": 0, "invalid_pairs": [{"reason": reason}],
                                "mean_delta_bm": None, "mean_delta_fp": None,
                                "insufficient_reason": reason, "fp_complete": False,
                                "near_miss_hits": None, "near_miss_unmeasured_runs": 0,
                                "detail": {"newly_detected": [], "common": [],
                                           "only_a": [], "missed_both": []}})
            continue
        try:
            per_fixture.append(pair_fixture(matrix, fixture, results_root, answers_by_fixture))
        except ValueError as exc:
            per_fixture.append({"fixture": fixture, "valid": False, "pairs": [],
                                "valid_pairs": 0, "invalid_pairs": [{"reason": str(exc)}],
                                "mean_delta_bm": None, "mean_delta_fp": None,
                                "insufficient_reason": str(exc), "fp_complete": False,
                                "near_miss_hits": None, "near_miss_unmeasured_runs": 0,
                                "detail": {"newly_detected": [], "common": [],
                                           "only_a": [], "missed_both": []}})
    valid_fixtures = [f for f in per_fixture
                      if f.get("valid") and f.get("mean_delta_bm") is not None]
    primary = (sum(f["mean_delta_bm"] for f in valid_fixtures) / len(valid_fixtures)
               if valid_fixtures else None)
    fp_deltas = [f.get("mean_delta_fp") for f in valid_fixtures]
    mean_fp_complete = bool(valid_fixtures) and all(value is not None for value in fp_deltas)
    mean_fp_delta = (sum(fp_deltas) / len(fp_deltas)) if mean_fp_complete else None

    # 已知反例误报率：被错报的已知反例数 / 冻结的可评估反例数。
    # 口径纪律：命中数从每个 run 的 score.json 真算；拿不到就写 None（未测量），
    # 绝不用 0 顶替——0 会被读成"已知反例零误报"，那是把"没测"报成"最好成绩"。
    near_miss_hits = 0
    near_miss_total = 0
    near_miss_unmeasured = 0
    near_miss_runs = 0
    for fixture in per_fixture:
        near_miss_total += int(fixture.get("near_miss_total") or 0)
        for pair in fixture.get("pairs") or []:
            for key in ("near_hits_a", "near_hits_b"):
                near_miss_runs += 1
                value = pair.get(key)
                if value is None:
                    near_miss_unmeasured += 1
                else:
                    near_miss_hits += int(value)
    near_miss_measured = near_miss_runs > 0 and near_miss_unmeasured == 0
    # 确认 FP/overall：只取与主指标相同的有效夹具和配对。任一纳入 run 缺完整
    # 裁定，FP 总数与比率均为 null；未裁定发现绝不按 0 误报计入。
    valid_fixture_names = {f["fixture"] for f in valid_fixtures}
    fp_total = 0
    mechanical_fp_total = 0
    adjudicated_fp_total = 0
    fp_complete = True
    findings_total = 0
    findings_complete = True
    adjudicated_findings = 0
    eligible_pairs = 0
    unadjudicated_runs = 0
    excluded_invalid_pairs = 0
    for fixture in per_fixture:
        fixture_is_valid = fixture.get("fixture") in valid_fixture_names
        excluded_invalid_pairs += sum(1 for pair in fixture.get("pairs") or []
                                      if not pair.get("valid"))
        excluded_invalid_pairs += len(fixture.get("invalid_pairs") or [])
        for pair in fixture.get("pairs") or []:
            if not fixture_is_valid or not pair.get("valid"):
                continue
            eligible_pairs += 1
            for fp_key, findings_key, complete_key, near_key, adj_fp_key, unmatched_key in (
                    ("fp_a", "findings_a", "adjudication_complete_a",
                     "near_hits_a", "adjudicated_fp_a", "unmatched_a"),
                    ("fp_b", "findings_b", "adjudication_complete_b",
                     "near_hits_b", "adjudicated_fp_b", "unmatched_b")):
                fp_value = pair.get(fp_key)
                if fp_value is None:
                    fp_complete = False
                else:
                    fp_total += int(fp_value)
                near_value = pair.get(near_key)
                adj_fp_value = pair.get(adj_fp_key)
                if near_value is not None:
                    mechanical_fp_total += int(near_value)
                if adj_fp_value is not None:
                    adjudicated_fp_total += int(adj_fp_value)
                findings_value = pair.get(findings_key)
                if findings_value is None:
                    findings_complete = False
                else:
                    findings_total += int(findings_value)
                if pair.get(complete_key):
                    adjudicated_findings += int(pair.get(unmatched_key) or 0)
                else:
                    unadjudicated_runs += 1

    insufficient = 0
    insufficient_measured_runs = 0
    insufficient_unmeasured_runs = 0
    for fixture in per_fixture:
        for pair in fixture.get("pairs") or []:
            for key in ("insufficient_a", "insufficient_b"):
                value = pair.get(key)
                if value is None:
                    insufficient_unmeasured_runs += 1
                else:
                    insufficient_measured_runs += 1
                    insufficient += int(value)
    insufficient_measured = (insufficient_measured_runs > 0
                             and insufficient_unmeasured_runs == 0)
    overall_measured = bool(eligible_pairs) and fp_complete and findings_complete \
        and findings_total > 0
    overall_rate = (round(fp_total / findings_total, 4) if overall_measured else None)
    if not eligible_pairs:
        overall_reason = "无进入主指标的有效配对，确认误报率无法统计"
    elif not fp_complete:
        overall_reason = (f"{unadjudicated_runs} 个有效 run 缺完整裁定或 near-miss 计数，"
                          "未裁定发现不得按 0 误报，FP 总数与 overall_rate 置 null")
    elif not findings_complete:
        overall_reason = "部分 score 缺检出/near-miss/unmatched 字段，提交发现分母不完整"
    elif findings_total == 0:
        overall_reason = "有效人群提交发现数为 0，overall_rate 分母为 0，不适用"

    # 未测量的派生指标逐条列出，与 0 明确区分（首屏可据此解释分母为何缺项）。
    not_measured = []
    if near_miss_total and not near_miss_measured:
        reason = (f"{near_miss_unmeasured} 个 run 的 score.json 缺 near_miss_hits 字段，"
                  "该指标无法统计")
        not_measured.append({"field": "known_near_miss_hits", "reason": reason})
        # 比率由命中数派生：分子拿不到，比率必然也拿不到，一并列入，否则
        # 读者只看到命中数缺项，不知道已知反例误报率同样无法计算。
        not_measured.append({"field": "known_near_miss_rate",
                             "reason": "由 known_near_miss_hits 派生，分子未测量"} )
    if not near_miss_total:
        not_measured.append({"field": "known_near_miss_rate",
                             "reason": "夹具未冻结已知反例（分母为 0），该比率不适用"})
    if not overall_measured:
        not_measured.append({"field": "overall_rate", "reason": overall_reason})
        if not fp_complete or not eligible_pairs:
            not_measured.append({"field": "false_positives", "reason": overall_reason})
        if not mean_fp_complete:
            not_measured.append({
                "field": "mean_delta",
                "reason": "有效夹具人群存在缺裁定/缺 near-miss 的配对，误报差值不做部分汇总"})
    if not insufficient_measured:
        not_measured.append({
            "field": "insufficient_evidence",
            "reason": (f"{insufficient_unmeasured_runs} 个 run 缺 adjudication.json（未做人工裁定），"
                       "证据不足数无法统计" if insufficient_unmeasured_runs
                       else "无有效配对，证据不足数无法统计")})

    warnings = []
    invalid_pairs = []
    newly_missed_blocker = []
    for fixture in per_fixture:
        for pair in fixture.get("pairs") or []:
            if not pair.get("valid", True):
                invalid_pairs.append({"fixture": fixture["fixture"], "repeat": pair.get("repeat"),
                                      "reasons": pair.get("invalid_reasons")})
        for item in fixture.get("invalid_pairs") or []:
            invalid_pairs.append({"fixture": fixture["fixture"], "repeat": item.get("repeat"),
                                  "reasons": [item.get("reason")]})
        newly_missed_blocker.extend(
            {"fixture": fixture["fixture"], "id": answer_id}
            for answer_id in (fixture.get("newly_missed_blocker") or []))
    if invalid_pairs:
        warnings.append(f"存在 {len(invalid_pairs)} 个无效配对：其数据不计入汇总，"
                       "无效原因逐条列在 invalid_pairs")
    if len(valid_fixtures) < len(matrix["fixtures"]):
        warnings.append(f"参与汇总的有效夹具数 {len(valid_fixtures)} < 计划 "
                       f"{len(matrix['fixtures'])}：结论只覆盖已汇总部分，不得外推")
    if not valid_fixtures:
        warnings.append("无有效配对：不得给出任何效果结论")

    # 冻结阈值对照：只给逐项事实，不替人下「改造有效/无效」的结论。
    thresholds = matrix.get("thresholds") or {}
    threshold_check = [
        {"name": "primary",
         "requirement": thresholds.get("primary"),
         "observed": primary,
         "observed_text": ("主指标为 None（无有效配对）" if primary is None
                           else f"主指标 = {primary}"),
         "met": None if primary is None else primary > 0},
        {"name": "no_new_blocker_miss",
         "requirement": thresholds.get("no_new_blocker_miss"),
         "observed": newly_missed_blocker,
         "observed_text": (f"B 新增漏检的 blocker：{newly_missed_blocker}"
                           if newly_missed_blocker else "无新增 blocker 漏检"),
         "met": None if not valid_fixtures else not newly_missed_blocker},
        {"name": "false_positive",
         "requirement": thresholds.get("false_positive"),
         "observed": mean_fp_delta,
         "observed_text": ("误报差值为 None（无有效配对）" if mean_fp_delta is None
                           else f"误报差值 = {mean_fp_delta}"),
         "met": None if mean_fp_delta is None else mean_fp_delta <= 0},
    ]
    if all(item["met"] is None for item in threshold_check):
        warnings.append("冻结阈值无法对照：没有有效配对，全部阈值项为 NA")
    return {
        "schema": "ab-matrix-summary/1",
        "matrix_id": matrix.get("matrix_id"),
        "frozen_at": matrix.get("frozen_at"),
        "thresholds": matrix.get("thresholds") or {},
        "per_fixture": per_fixture,
        "primary_metric": {
            "name": "blocker/major 检出数差值（B−A）",
            "value": primary,
            "unit": "个/夹具（同夹具重复取均值后，夹具间等权平均）",
            "denominator": len(valid_fixtures),
            "denominator_note": f"参与汇总的有效夹具数（计划 {len(matrix['fixtures'])}）",
        },
        "false_positive": {
            "mean_delta": mean_fp_delta,
            "mean_delta_measured": mean_fp_complete,
            "false_positives": fp_total if fp_complete and eligible_pairs else None,
            "false_positives_measured": fp_complete and bool(eligible_pairs),
            "mechanical_near_miss_hits": (mechanical_fp_total
                                          if fp_complete and eligible_pairs else None),
            "adjudicated_false_positives": (adjudicated_fp_total
                                            if fp_complete and eligible_pairs else None),
            "submitted_findings": findings_total if findings_complete else None,
            "adjudicated_findings": adjudicated_findings,
            "overall_rate": overall_rate,
            "overall_measured": overall_measured,
            "overall_eligible_pairs": eligible_pairs,
            "overall_unadjudicated_runs": unadjudicated_runs,
            "overall_excluded_invalid_pairs": excluded_invalid_pairs,
            "overall_population": "与主指标相同的有效夹具/配对；无效配对和证据不足夹具排除",
            "known_near_miss_rate": (round(near_miss_hits / near_miss_total, 4)
                                     if near_miss_measured and near_miss_total else None),
            "known_near_miss_denominator": near_miss_total,
            "known_near_miss_hits": near_miss_hits if near_miss_measured else None,
            "known_near_miss_measured": near_miss_measured,
            "known_near_miss_unmeasured_runs": near_miss_unmeasured,
            "insufficient_evidence": insufficient if insufficient_measured else None,
            "insufficient_measured": insufficient_measured,
            "insufficient_unmeasured_runs": insufficient_unmeasured_runs,
            "not_measured": not_measured,
            "denominator_note": "overall_rate 的分母是同一有效人群的全部提交发现，"
                                "分子为机械 near-miss 原始命中加裁定后按 root_cause "
                                "去重的 FP；adjudicated_findings 是其中已完成裁定的"
                                "unmatched 相关发现子集。缺完整裁定时 FP 总数、"
                                "overall_rate 与 mean_delta 为 null；"
                                "known_near_miss_* 保留机械原始计数，不与裁定后 FP 混同",
        },
        "invalid_pairs": invalid_pairs,
        "newly_missed_blocker": newly_missed_blocker,
        "threshold_check": threshold_check,
        "warnings": warnings,
        "comparable": bool(valid_fixtures) and not invalid_pairs,
        "scope": ("本输出只产事实与派生指标；是否达标由人按 "
                  "docs/evals-baseline/ab-protocol.md 的冻结阈值解读，"
                  "不得由本输出自动推断"),
    }


def matrix_to_csv(summary):
    """把汇总转成可复算 CSV（UTF-8 BOM）：一行一个夹具一列一项事实。

    `near_miss_hits` 为空表示该项未测量（某 run 的 score.json 缺该字段），
    不是 0——CSV 里也不给"看起来零误报"的机会。
    """
    lines = ["fixture,answer_total,near_miss_total,near_miss_hits,pairs,valid_pairs,"
             "mean_delta_bm,mean_delta_fp,newly_detected,common,only_a,missed_both"]
    for fixture in summary.get("per_fixture") or []:
        detail = fixture.get("detail") or {}
        near_hits = fixture.get("near_miss_hits")
        lines.append(",".join([
            str(fixture.get("fixture")),
            str(fixture.get("answer_total", "")),
            str(fixture.get("near_miss_total", "")),
            ("" if near_hits is None else str(near_hits)),
            str(len(fixture.get("pairs") or [])),
            str(fixture.get("valid_pairs", 0)),
            ("" if fixture.get("mean_delta_bm") is None else str(fixture["mean_delta_bm"])),
            ("" if fixture.get("mean_delta_fp") is None else str(fixture["mean_delta_fp"])),
            str(len(detail.get("newly_detected") or [])),
            str(len(detail.get("common") or [])),
            str(len(detail.get("only_a") or [])),
            str(len(detail.get("missed_both") or [])),
        ]))
    return "\ufeff" + "\n".join(lines) + "\n"


def _sanitize_summary(summary):
    """去掉汇总里的答案 ID，只留计数与严重度分布。

    答案 ID 属受限资产（执行方目录里混入答案 ID 即判泄漏），而常规归档要能
    随报告流转。因此去敏版只保留：条目数、严重度、限档原因与无效记录原因——
    这些足以复算指标，但拼不回答案键。
    """
    out = json.loads(json.dumps(summary, ensure_ascii=False))
    for fixture in out.get("per_fixture") or []:
        detail = fixture.get("detail") or {}
        for key in ("newly_detected", "common", "only_a", "missed_both"):
            entries = detail.get(key) or []
            detail[key] = [{"severity": e.get("severity")} for e in entries]
        fixture["newly_missed_blocker"] = [
            {"severity": "blocker"} for _ in (fixture.get("newly_missed_blocker") or [])]
    out["newly_missed_blocker"] = [
        {"fixture": item.get("fixture"), "severity": "blocker"}
        for item in (out.get("newly_missed_blocker") or [])]
    for fixture_entry in out.get("per_fixture") or []:
        for pair in fixture_entry.get("pairs") or []:
            pair.pop("hits_a", None)
            pair.pop("hits_b", None)
    out["sanitized"] = True
    out["sanitized_note"] = ("答案 ID 已去除；本件为常规去敏归档，"
                              "含答案 ID 的完整记录留在受限区。")
    return out


def archive_run(matrix_path, results_root, out_dir, fixtures_dir=None, sanitized=False):
    """归档一次正式运行：协议、矩阵、原始计分、裁定、隔离检查、无效记录与汇总。

    归档原则（方案 §5.6）：
    - **答案与敏感原始证据留在受限区**：归档不含夹具答案键，也不含证据文件本体，
      只留证据索引（发现里声明的证据路径）；
    - **原始记录保留**：无效配对也进归档（连同无效原因），不得只留有效的那部分；
    - **可复算**：同时给 summary.json 与 UTF-8 BOM 的 summary.csv；
    - 归档写入**新目录**，已存在即拒，避免覆盖既有归档。

    隔离检查在此重跑一次并留档：`prepare` 产物当时通过了检查，不代表执行完成后
    的目录仍干净——执行方可能事后把答案写回目录。这类泄漏必须进归档。

    `sanitized=True` 产出**常规去敏归档**：不含原始计分（score.json 含答案 ID）、
    不含答案 ID，只留汇总事实、去敏明细、可复算 CSV 与协议副本。
    完整件（含答案 ID 与原始计分）留在受限区。
    """
    matrix = _validate_matrix(_read_json(matrix_path), strict_grid=False)
    results_root = Path(results_root)
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"归档目录非空，拒绝覆盖：{out_dir}")
    fixtures_dir = Path(fixtures_dir or (ROOT / "docs" / "evals-baseline" / "detection-fixtures"))
    out_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("protocol", "scores", "adjudications", "isolation"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)

    # 协议与矩阵：冻结时的副本，事后不得靠现网文件解释历史结果
    for name in ("detection-protocol.md", "ab-protocol.md"):
        source = ROOT / "docs" / "evals-baseline" / name
        if source.is_file():
            shutil.copy2(source, out_dir / "protocol" / name)
    shutil.copy2(matrix_path, out_dir / "protocol" / "run-matrix.json")

    isolation = []
    for run in matrix["runs"]:
        score_path = (results_root / run["fixture"] / run["arm"] / str(run["repeat"])
                      / "score.json")
        if not score_path.is_file():
            isolation.append({"run_id": run["run_id"], "fixture": run["fixture"],
                              "arm": run["arm"], "repeat": run["repeat"],
                              "checked": False, "issues": ["缺少计分结果"]})
            continue
        score = _read_json(score_path)
        target = out_dir / "scores" / f"{run['fixture']}__{run['arm']}__{run['repeat']}.json"
        if not sanitized:
            shutil.copy2(score_path, target)
            adjudication = _adjudication_path(score_path)
            if not adjudication.is_file():
                legacy = _legacy_adjudication_path(score_path)
                if legacy is not None and legacy.is_file() \
                        and not (_load_adjudication(score_path) or {}).get("load_error"):
                    adjudication = legacy
            if adjudication.is_file():
                shutil.copy2(adjudication,
                             out_dir / "adjudications" / target.name)
        fixture_path = fixtures_dir / f"{run['fixture']}.json"
        status = _isolation_status(score_path,
                                   fixture_path=fixture_path if fixture_path.is_file() else None,
                                   redact_ids=sanitized)
        isolation.append({"run_id": run["run_id"], "fixture": run["fixture"],
                          "arm": run["arm"], "repeat": run["repeat"],
                          "checked": True, "issues": status["issues"],
                          "valid": status["valid"],
                          "executor_saw_answers": (score.get("executor") or {}).get("saw_answers")})
    (out_dir / "isolation" / "isolation-checks.json").write_text(
        json.dumps(isolation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = summarize_matrix(matrix_path, results_root, fixtures_dir)
    if sanitized:
        summary = _sanitize_summary(summary)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "summary.csv").write_text(matrix_to_csv(summary), encoding="utf-8")
    (out_dir / "invalid-records.json").write_text(
        json.dumps({"invalid_pairs": summary.get("invalid_pairs") or [],
                    "warnings": summary.get("warnings") or []},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    leaked = [item for item in isolation if item.get("issues")]
    index = {
        "schema": "ab-archive-index/1",
        "matrix_id": summary.get("matrix_id"),
        "frozen_at": summary.get("frozen_at"),
        "archived_at": _now(),
        "sanitized": bool(sanitized),
        "runs_archived": len(isolation),
        "isolation_issues": len(leaked),
        "isolation_issue_detail": leaked,
        "contains_answer_key": False,
        "contains_answer_ids": not sanitized,
        "contains_raw_evidence": False,
        "note": ("常规去敏归档：不含答案 ID 与原始计分。"
                 if sanitized else
                 "受限区完整归档：含原始计分与答案 ID，不随报告流转。"),
        "files": sorted(str(p.relative_to(out_dir)).replace("\\", "/")
                        for p in out_dir.rglob("*") if p.is_file()),
    }
    (out_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"archive_dir": str(out_dir), "index": index, "summary": summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description="独立盲测：准备/隔离检查/计分/对照")
    sub = parser.add_subparsers(dest="command", required=True)

    p_prepare = sub.add_parser("prepare", help="生成只含题面的运行目录")
    p_prepare.add_argument("--fixture", required=True)
    p_prepare.add_argument("--out", required=True)
    p_prepare.add_argument("--run-id")
    p_prepare.add_argument("--budget-min", type=int, default=30)

    p_verify = sub.add_parser("verify", help="检查运行目录是否泄漏答案")
    p_verify.add_argument("--run", required=True)
    p_verify.add_argument("--fixture")

    p_score = sub.add_parser("score", help="按答案键计分")
    p_score.add_argument("--run", required=True)
    p_score.add_argument("--fixture", required=True)
    p_score.add_argument("--findings", required=True)
    p_score.add_argument("--allow-blocked", action="store_true")

    p_cmp = sub.add_parser("compare", help="两份结果对照")
    p_cmp.add_argument("--a", required=True)
    p_cmp.add_argument("--b", required=True)

    p_ab = sub.add_parser("ab", help="A/B 两臂聚合对照（各为一目录，含多 run 的 score.json）")
    p_ab.add_argument("--arm-a", required=True, help="改造前（基线）臂目录")
    p_ab.add_argument("--arm-b", required=True, help="改造后（对抗）臂目录")

    p_adj = sub.add_parser("adjudicate", help="独立裁定：判定机械未匹配的发现")
    p_adj.add_argument("--score", required=True, help="score.json 路径")
    p_adj.add_argument("--adjudication", required=True,
                       help="裁定 JSON：{adjudications:[{finding_id,decision,reason,root_cause}]}，"
                            "decision ∈ valid/false_positive/insufficient_evidence")

    p_pair = sub.add_parser("pair", help="按夹具配对评分（同一夹具下按重复编号配对两臂）")
    p_pair.add_argument("--matrix", required=True, help="冻结的运行矩阵 JSON")
    p_pair.add_argument("--fixture", required=True, help="夹具名（不含 .json）")
    p_pair.add_argument("--results", required=True,
                        help="结果根目录，结构 <fixture>/<arm>/<repeat>/score.json")
    p_pair.add_argument("--fixtures-dir", default=None, help="夹具目录（评测者侧资产）")

    p_matrix = sub.add_parser("matrix", help="汇总配对差值（先夹具内取均值，再夹具间等权汇总）")
    p_matrix.add_argument("--matrix", required=True, help="冻结的运行矩阵 JSON")
    p_matrix.add_argument("--results", required=True,
                          help="结果根目录，结构 <fixture>/<arm>/<repeat>/score.json")
    p_matrix.add_argument("--fixtures-dir", default=None, help="夹具目录（评测者侧资产）")
    p_matrix.add_argument("--out-csv", default=None, help="可复算 CSV 输出路径（UTF-8 BOM）")

    p_archive = sub.add_parser("archive", help="归档一次正式运行（不含答案键与原始证据）")
    p_archive.add_argument("--matrix", required=True, help="冻结的运行矩阵 JSON")
    p_archive.add_argument("--results", required=True,
                           help="结果根目录，结构 <fixture>/<arm>/<repeat>/score.json")
    p_archive.add_argument("--out", required=True, help="归档目录（须不存在或为空）")
    p_archive.add_argument("--fixtures-dir", default=None, help="夹具目录（评测者侧资产）")
    p_archive.add_argument("--sanitized", action="store_true",
                            help="产出常规去敏归档：不含原始计分与答案 ID（完整件留在受限区）")

    p_classify = sub.add_parser("classify",
                                help="归档分类：evaluation_status 终态＋分类记录（压时方案 W6）")
    p_classify.add_argument("--score", required=True, help="score.json 路径")
    p_classify.add_argument("--decision", required=True,
                            choices=list(CLASSIFICATION_DECISIONS),
                            help="pass/fail 须与计分 verdict 一致；invalid 须给 --note")
    p_classify.add_argument("--classified-by", dest="classified_by", required=True,
                            help="分类执行方留痕（不得为空）")
    p_classify.add_argument("--adjudication", default=None,
                            help="裁定 JSON 路径（存在未匹配发现时必填）")
    p_classify.add_argument("--session-mode", dest="session_mode",
                            choices=["same_session", "cross_session"],
                            default="same_session", help="分类会话模式，如实标注")
    p_classify.add_argument("--note", default=None, help="分类说明（invalid 时必填）")

    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            print(json.dumps(prepare(args.fixture, args.out, args.run_id, args.budget_min),
                             ensure_ascii=False, indent=2))
        elif args.command == "verify":
            issues = verify_run(args.run, args.fixture)
            print(json.dumps({"run": args.run, "issues": issues, "ok": not issues}, ensure_ascii=False, indent=2))
            return 0 if not issues else 1
        elif args.command == "score":
            print(json.dumps(score_run(args.run, args.fixture, args.findings, args.allow_blocked),
                             ensure_ascii=False, indent=2))
        elif args.command == "ab":
            print(json.dumps(compare_ab(args.arm_a, args.arm_b), ensure_ascii=False, indent=2))
        elif args.command == "adjudicate":
            print(json.dumps(adjudicate_findings(args.score, args.adjudication),
                             ensure_ascii=False, indent=2))
        elif args.command == "pair":
            # 缺网格是实验有效性问题，应在 JSON 的 invalid_pairs 中解释；
            # 重复键/未知臂等不可配对结构仍由 _validate_matrix 拒绝。
            matrix = _validate_matrix(_read_json(args.matrix), strict_grid=False)
            fixtures_dir = Path(args.fixtures_dir or (ROOT / "docs" / "evals-baseline" / "detection-fixtures"))
            print(json.dumps(pair_fixture(matrix, args.fixture, args.results,
                                          _answers_by_fixture(fixtures_dir)),
                             ensure_ascii=False, indent=2))
        elif args.command == "matrix":
            summary = summarize_matrix(args.matrix, args.results, args.fixtures_dir)
            if args.out_csv:
                out_csv = Path(args.out_csv)
                if not out_csv.parent.is_dir():
                    raise ValueError("CSV 输出父目录不存在")
                out_csv.write_text(matrix_to_csv(summary), encoding="utf-8")
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        elif args.command == "archive":
            result = archive_run(args.matrix, args.results, args.out, args.fixtures_dir,
                                 args.sanitized)
            print(json.dumps({"archive_dir": result["archive_dir"],
                              "index": result["index"]},
                             ensure_ascii=False, indent=2))
        elif args.command == "classify":
            print(json.dumps(classify_run(args.score, args.decision, args.classified_by,
                                          args.adjudication, args.session_mode,
                                          args.note),
                             ensure_ascii=False, indent=2))
        else:
            print(json.dumps(compare_scores(args.a, args.b), ensure_ascii=False, indent=2))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"盲测工具错误：{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
