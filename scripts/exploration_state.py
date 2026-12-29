"""轻量探索清单与下一步候选工具；标准库实现，不启动浏览器或访问网络。

API：summarize(data) 严格校验并返回派生摘要；export_csv(data, output) 返回同一
摘要并独占新建 UTF-8-sig CSV。两者均不修改输入，非法数据抛 ValueError；文件
访问错误抛 OSError。CLI：python exploration_state.py input.json --output new.csv，
成功向 stdout 输出 JSON 摘要，输入/工具错误向 stderr 输出原因并以 2 退出。

输入根字段 schema_version("1.0"/"1.1")、context、items，可选 attribute_rulings/view_scope。context 必须含非空字符串
 target_url/application_version/environment。items 可为空；每项必须含 id、非空
 requirement_ids 字符串数组、page_url、role、viewport（如 1440x900 的非空描述）、
 state、action、risk(high/medium/low)、status(NOT_RUN/PASS/FAIL/BLOCKED/SKIPPED)、
 observation、evidence_paths、blocked_reason、严格布尔 side_effect_pending、非空
 attributes 数组；可选 case_id。ID/引用使用 [A-Za-z0-9][A-Za-z0-9_.:-]*，项 ID
 全局唯一；数组不能重复。引用只校验形状，未加载外部需求/用例目录，不证明其存在。
属性允许 functional/visual/usability/accessibility/performance/security/reliability/
compatibility/content。其中 security/compatibility/content 为必选质量属性，被阻塞/未执行会压低结论上限。
URL 限无用户信息的绝对 http/https，page_url 与 target_url 同源
（协议、主机、有效端口）。被测对象分布在不同域时，每域各出一份同源
清单、由 phase_gate 以多份 gate 数组合并判定（取最严、缺口合并），
不允许在单份清单里混入跨域记录。不解析跳转、不执行 action、不验证
浏览器最终访问地址。

PASS/FAIL 必须有非空观察和绝对存在的本地证据文件；每次派生时重新读取并计算
SHA-256，只记录当前内容指纹，不声称判断内容真实性或发现历史篡改。BLOCKED/
SKIPPED 必须有原因。ready 只列 NOT_RUN、无阻塞原因且无待核对副作用的项，按
高风险优先、再 ID 排序。FAIL 只列 reproduction_candidates，不自动重放；任意
状态的 side_effect_pending 都进入 needs_reconcile，由调用者核对后更新自己的源。

CSV 是派生检查视图，每项可出现在多个视角，整体 planned/counts 按唯一 ID 统计。
界面样式=visual；交互易用性=usability；基础无障碍=accessibility；功能=functional/
security/data/recovery/compatibility；性能=performance。数组/证据用 JSON 单元格保存。
CSV 中疑似公式的文本单元格添加前导单引号，防止表格应用执行；JSON 摘要及源
内容保留原文。输出必须为 .csv，父目录已存在，拒绝覆盖。摘要含 gate：仍有可执行
未执行项、必查视角无记录、缺控件遍历条目（EXP-TRAV-）或缺 EXP-SIG- 抽样复测
（schema 1.1，见 _signal_probe）时 verdict_ceiling 为待核实，限制报告结论上限；门禁不
替代缺陷与证据判定。摘要只表达已提供的清单进度，不判定业务或总体门禁；正式结论
仍需断言与证据内容复核。仅有 ID/记录绝不等于业务通过。
"""
import argparse
import copy
import csv
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

STATUSES = {"NOT_RUN", "PASS", "FAIL", "BLOCKED", "SKIPPED"}
RISKS = {"high": 0, "medium": 1, "low": 2}
# E12：与 scripts/case_data.py 的七类用例属性对齐（data/recovery 归并 reliability）；
# usability 为探索域特有（交互易用性五视角必需），属领域差异而非白名单漂移。
ATTRIBUTES = {"functional", "visual", "usability", "accessibility", "performance", "security", "reliability", "compatibility", "content"}
VIEWS = {
    "界面样式": {"visual"},
    "交互易用性": {"usability"},
    "基础无障碍": {"accessibility"},
    "功能": {"functional", "security", "reliability", "compatibility"},
    "性能": {"performance"},
}
REQUIRED_VIEWS = ("界面样式", "交互易用性", "基础无障碍", "功能", "性能")
# 必选质量属性：一旦清单里出现这些属性且未执行/被阻塞，必须压低结论上限，
# 不得由同视角的一条 functional PASS 记录清空（v3 目标审计 G08/G16）。
# content=文案（术语/单位/错误提示/未渲染变量）；compatibility=兼容内核/设备；
# security=权限/会话。三者均有独立必选义务，不能被功能视角覆盖稀释。
MANDATORY_ATTRIBUTES = ("security", "compatibility", "content", "visual", "usability", "accessibility")
# 视角覆盖的最小单元数：一个"页面×状态"单元。同一页面同一状态的一条 PASS 不足以
# 证明整个视角已覆盖——界面样式尤其容易被一张首页截图清空。
MIN_VIEW_CELLS = 2
# 必逛清单不带 state 时的最小状态数：省略 state 声明的是"该页全部核心状态"，
# 一条单状态 PASS 不得清空整页义务。单状态页面请显式写 state 走精确对账。
MUST_VISIT_MIN_STATES = 2
ITEM_FIELDS = {"id", "requirement_ids", "page_url", "role", "viewport", "state", "action", "risk",
               "status", "observation", "evidence_paths", "blocked_reason", "side_effect_pending",
               "attributes"}
# 可选字段：acknowledged_unexplored 是诚实记录的出口（带 next_action + owner 才生效），
# falsify_action 是"这条观察构造了什么让它坏的条件"，用于替代凑页面的覆盖口径。
# case_id 只是声明式 TC 引用：脚本只校验 ID 形状，不加载计划/台账验证存在性，
# 也不判断该 TC 是否必选。
ITEM_OPTIONAL = {"case_id", "acknowledged_unexplored", "falsify_action", "fingerprint", "content_digest"}
# 承认项接受门槛（v2.1.0）：未声明映射的探索项仍按 next_action+owner 出口；
# 声明了 case_id 的承认项统一要求明确接受人与复审条件。当前实现对任意 case_id
# 生效，属于保守超集，不代表已证明该 TC 必选。
ACK_ACCEPTANCE_KEYS = ("accepted_by", "accepted_at", "consequence", "next_review")
SCOPE = "仅清单进度与人工下一步候选；不判定业务或总体门禁；证据内容和外部引用需复核；不自动执行或重放"


def _object(value, required, optional, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name}: 必须为对象")
    missing = sorted(required - set(value))
    unknown = sorted(set(value) - required - optional)
    if missing or unknown:
        # 缺字段与多余字段必须分别点名：合并成一句「缺少必填字段或包含未知字段」时，
        # 执行者无法判断该补哪个字段，只能回头读源码定位（实测阻塞点）。
        parts = []
        if missing:
            parts.append(f"缺字段 {missing}")
        if unknown:
            parts.append(f"未知字段 {unknown}")
        raise ValueError(f"{name}: " + "；".join(parts))


def _text(value, name, nonempty=True):
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise ValueError(f"{name}: 必须为{'非空' if nonempty else ''}字符串")


def _ident(value, name):
    _text(value, name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value):
        raise ValueError(f"{name}: 无效的稳定 ID")


def _strings(value, name, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        raise ValueError(f"{name}: 必须为{'非空' if nonempty else ''}字符串数组")
    for item in value:
        _text(item, name)
    if len(set(value)) != len(value):
        raise ValueError(f"{name}: 数组不能重复")


def _origin(value, name):
    _text(value, name)
    if "\\" in value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{name}: URL 含歧义字符")
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.password is not None:
            raise ValueError("仅允许无用户信息的绝对 http/https URL")
        host = url.hostname
        if "%" in host or url.netloc.endswith(":"):
            raise ValueError("无效的主机或端口")
        if ":" in host:
            host = ipaddress.IPv6Address(host).compressed
        else:
            host = host.encode("idna").decode("ascii").lower()
            if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.rstrip(".").split(".")):
                raise ValueError("无效的主机")
        port = url.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("无效的端口")
        return url.scheme, host, port if port is not None else (443 if url.scheme == "https" else 80)
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"{name}: 无效或不安全的 URL ({exc})") from exc


def _evidence(paths, name):
    result = []
    resolved = set()
    for value in paths:
        path = Path(value)
        if not path.is_absolute() or not path.is_file():
            raise ValueError(f"{name}: 证据必须为绝对存在的本地文件")
        path = path.resolve()
        if path in resolved:
            raise ValueError(f"{name}: 证据路径指向重复文件")
        resolved.add(path)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        result.append({"path": str(path), "sha256": digest.hexdigest()})
    return result


# v1.50 测量证据（schema 1.1）：视觉/无障碍的 PASS 不能只挂截图——截图证明不了
# 「测过」，也证明不了「没测到信号」。必须至少一份结构化测量产物（ui_measure.js
# 记录或 ui_metrics.py 判定），这样「没发现信号」才是「仪器跑过且没报到」，
# 而不是「压根没测」。1.0 清单保持兼容，只披露不压档。
MEASUREMENT_ATTRS = {"visual", "accessibility"}
MEASUREMENT_KEYS = ("kind", "viewport_width_px", "scroll_width_px")
SCHEMA_VERSIONS = ("1.0", "1.1")
KEYBOARD_PREFIX = "EXP-KBD-"
# v1.51 升级信号抽样复测（P4 第 3 层）：主体五视角走查命中六类信号（键盘走不通/
# 对比度不足/焦点不可见/CLS/首响慢/断点溢出）才升级 figma；走查粗糙时"一个都没命中"
# 与"压根没看"在产物上完全一样——不升级于是永远不需要细看，形成自我封闭。
# 治法是给"没有升级"这个结论加机械前提：有页面的批次要么留下 figma 7.xx 回写痕迹
# （已升级=已细查），要么对按站点哈希抽出的页面×状态单元各登记一条 EXP-SIG- 复测
# 条目。抽样由脚本定，主体不能挑好测的单元。
SIGNAL_PREFIX = "EXP-SIG-"
SIGNAL_DEPTH_MARK = "source=figma-ui-parity:7"
SIGNAL_SAMPLE_SIZE = 2
PAGE_ATTRS = {"visual", "usability", "accessibility"}


def _has_measurement_keys(node):
    return isinstance(node, dict) and any(key in node for key in MEASUREMENT_KEYS)


def _is_measurement_artifact(path):
    """结构化测量产物判定：兼容单条记录与常见包裹（records/results/items/measurements）。

    只认 JSON 且至少含一个测量字段；截图/文本一律不算——这是本条口径的全部意义。
    """
    p = Path(path)
    if p.suffix.lower() != ".json":
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        return False
    if _has_measurement_keys(data):
        return True
    if isinstance(data, list):
        return any(_has_measurement_keys(node) for node in data[:3])
    if isinstance(data, dict):
        for key in ("records", "results", "items", "measurements"):
            seq = data.get(key)
            if isinstance(seq, list) and any(_has_measurement_keys(node) for node in seq[:3]):
                return True
    return False


def _acknowledged(row):
    """承认项出口：未声明映射项按 next_action + owner；声明映射项另有接受门槛。

    case_id 只是声明式 TC 引用，存在性与是否必选均未在本层验证。当前实现对任意
    case_id 都要求 accepted_by/accepted_at/consequence/next_review，属保守超集；
    缺任一字段仍按待执行计，避免把声明了映射的条目静默移出 ready 队列。

    接受人不得与 owner 相同：脚本无法识别"接受人是否就是执行者本人"，但可以机械
    排除"自己给自己签字"——owner 通常就是提交承认项的执行方，同名即自批。
    自批视为未达门槛，仍按待执行计并单列，不得凭自填字段带走未测义务。
    """
    value = row.get("acknowledged_unexplored")
    if not isinstance(value, dict):
        return False
    if not (bool(str(value.get("next_action") or "").strip())
            and bool(str(value.get("owner") or "").strip())):
        return False
    if row.get("case_id"):
        if not all(bool(str(value.get(key) or "").strip())
                   for key in ACK_ACCEPTANCE_KEYS):
            return False
        return not _self_approved(value)
    return True


def _self_approved(value):
    """接受人与 owner 同名即自批（去空白、忽略大小写）。"""
    accepted = str(value.get("accepted_by") or "").strip().casefold()
    owner = str(value.get("owner") or "").strip().casefold()
    return bool(accepted) and accepted == owner


def _signal_probe(rows, salt, strict):
    """升级信号的抽样复测登记：返回必测单元、已覆盖、缺口与诚实性标注。

    抽样池是本批次的页面×状态单元（含界面/易用/无障碍属性的条目）。`EXP-SIG-` 条目
    **不建池**，只计入它所在单元的复测痕迹——否则另编两个页面写两条 EXP-SIG- 就能
    挤掉真样本；指向池外单元的复测单列为 orphan_probed。控件遍历与键盘遍历条目**留在池内**
    ——它们的 observation 是控件清单，不是六类信号结论，替代不了复测；若排除，把页面条目
    改名成 EXP-TRAV- 就能让池为空，等于开一条免测捷径。
    抽样按 sha256(站点 + 版本 + 单元) 排序取前 SIGNAL_SAMPLE_SIZE 个：同版本内恒定、
    主体改不掉；版本一变就换样本，避免每批次都复测同一页。
    覆盖按**逐单元**认定：该单元有 figma 7.xx 回写条目（observation 以
    `source=figma-ui-parity:7` 开头）或带 falsify_action 的 EXP-SIG- 条目才算已覆盖。
    一条回写只免它自己那一页——全局免测会让"在最容易的页做一次升级"洗掉整批义务。
    """
    pool, probed, deep_ids = {}, {}, []
    for row in rows:
        if not set(row["attributes"]) & PAGE_ATTRS:
            continue
        unit, ident = f'{row["page_url"]}|{row["state"]}', str(row["id"])
        if ident.startswith(SIGNAL_PREFIX):
            # 复测条目**不建池**：否则另编两个页面写两条 EXP-SIG- 就能挤掉真样本。
            # 指向池外单元的复测单列为 orphan，让"对着没盘点过的页面交差"可见。
            if row["status"] in {"PASS", "FAIL"} and str(row.get("falsify_action") or "").strip():
                probed.setdefault(unit, []).append(ident)
            continue
        slot = pool.setdefault(unit, [])
        if row["status"] in {"PASS", "FAIL"} \
                and str(row["observation"]).strip().startswith(SIGNAL_DEPTH_MARK):
            # 回写契约形态的 figma 结论，按**它自己的单元**计入，不作全局免测
            slot.append(ident)
            deep_ids.append(ident)
    page_units = sorted(pool)
    base = {"enforced": strict, "page_units": len(page_units),
            "sampled": [], "covered": [], "missing": [], "deep_ids": sorted(deep_ids)}
    if not page_units:
        return dict(base, required=False, reason="no_page_units",
                    orphan_probed=sorted(probed),
                    detail="清单无界面/易用/无障碍条目，按纯接口批次处理，不要求信号复测")
    picked = sorted(page_units,
                    key=lambda unit: hashlib.sha256(f"{salt}\x00{unit}".encode("utf-8")).hexdigest())[:SIGNAL_SAMPLE_SIZE]
    deep_covered = [unit for unit in picked if pool[unit]]
    probed_covered = [unit for unit in picked if not pool[unit] and unit in probed]
    covered = [unit for unit in picked if unit in deep_covered or unit in probed_covered]
    missing = [unit for unit in picked if unit not in covered]
    orphan = sorted(unit for unit in probed if unit not in pool)
    exhausted = len(page_units) <= SIGNAL_SAMPLE_SIZE
    note = "抽样为下限保证，非全站覆盖率；报告不得据此写「全站无信号」"
    if exhausted:
        note += (f"；本批次只登记了 {len(page_units)} 个页面×状态单元，抽样即全量——"
                 "这说明盘点只有这些单元，若被测站点页面更多，缺口在盘点而非抽样")
    if orphan:
        note += "；存在指向未盘点单元的复测条目：" + "、".join(orphan)
    return dict(base, required=True, reason="sampled", sampled=picked,
                covered=covered, missing=missing, sample_size=len(picked),
                deep_covered=deep_covered, probed_covered=probed_covered,
                pool_exhausted=exhausted, orphan_probed=orphan, coverage_note=note,
                detail="未命中升级信号的批次须对抽样单元留 EXP-SIG- 复测条目，"
                       "或由该单元的 figma 7.xx 回写覆盖（逐单元计，一条回写只免它自己那页）")


def _validate_must_visit(raw, origin):
    """校验根级 must_visit 可选字段，返回归一化条目列表（无该字段返回 []）。

    每条须为对象：page_url（与 target_url 同源的绝对 http/https）与 reason 必填，
    state 可选（限定"哪个状态下的核心页"）。**不写 state 不等于"任意状态走过即可"**：
    它声明该页全部核心状态都要走到，对账时要求 ≥MUST_VISIT_MIN_STATES 个不同状态
    有 PASS/FAIL 记录；单状态页面请显式写 state。跨域条目拒绝——跨域用每域一份清单
    + phase_gate 多份 gate 合并的既有路径表达，不合成跨域必逛。
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("must_visit: 必须为数组")
    out = []
    for number, entry in enumerate(raw):
        name = f"must_visit[{number}]"
        _object(entry, {"page_url", "reason"}, {"state"}, name)
        _text(entry["page_url"], name + ".page_url")
        _text(entry["reason"], name + ".reason")
        page_origin = _origin(entry["page_url"], name + ".page_url")
        if page_origin != origin:
            raise ValueError(
                f"{name}.page_url: 必须与 target_url 同源（跨域请每域各出一份清单并各自登记 must_visit）")
        normalized = {"page_url": entry["page_url"], "reason": entry["reason"]}
        if "state" in entry:
            _text(entry["state"], name + ".state")
            normalized["state"] = entry["state"]
        out.append(normalized)
    return out


def _must_visit_report(entries, rows):
    """对账必逛清单：该 page_url[+state] 出现过 PASS/FAIL 记录才算走查过。

    带 state 的条目按 (page_url, state) 精确对账，与该状态是否真的被测到绑定。
    不带 state 的条目是"这页的**全部核心状态**都要走到"的声明，因此要求该页出现
    PASS/FAIL 的**不同状态数 ≥ MUST_VISIT_MIN_STATES**——否则一条轻量 PASS 就能
    清空整页义务，"核心弹窗/失败态从未被碰"仍然算达标。只有单一状态的页面请显式
    写 state，用精确对账表达，不要用省略 state 换取宽松匹配。
    SKIPPED/BLOCKED/NOT_RUN 不计——"登记了没去"与"去了没测"都必须显式存在。
    """
    if not entries:
        return None
    done = [row for row in rows if row["status"] in {"PASS", "FAIL"}]
    visited_pairs = {(row["page_url"], row.get("state")) for row in done}
    states_by_page = {}
    for row in done:
        states_by_page.setdefault(row["page_url"], set()).add(row.get("state"))
    met, unmet = [], []
    for entry in entries:
        if entry.get("state") is not None:
            visited = (entry["page_url"], entry["state"]) in visited_pairs
        else:
            visited = len(states_by_page.get(entry["page_url"]) or set()) \
                >= MUST_VISIT_MIN_STATES
        (met if visited else unmet).append(entry)
    return {"total": len(entries),
            "met": met,
            "min_states_for_unqualified": MUST_VISIT_MIN_STATES,
            "unmet": [{"page_url": e["page_url"],
                       "state": e.get("state"),
                       "reason": e["reason"]} for e in unmet]}


def _gate(rows, executed_views, executed_cells=None, rulings=None, view_scope=None,
          measurement_gaps=None, strict=False, target_url=None, version=None,
          seen_fingerprints=None, must_visit=None, feedback=None):
    """按已提供清单计算执行门禁：未消费候选、必查视角覆盖不足、缺控件遍历条目或存在 FAIL 时降低结论上限。

    SKIPPED / BLOCKED 属于"已留痕但未执行"，不能使必查视角计为已覆盖；
    FAIL 属"已实测到异常"，同样不得写"通过"。
    必选质量属性（安全/兼容/文案/界面/易用/无障碍）须逐类裁定：要么有 PASS 实测，
    要么显式写明 not_applicable 理由；整类不出现不等于不适用。

    视角覆盖按**页面×状态单元**计数，不按"有没有一条记录"：曾出现 7 条同页面同状态的
    记录各带一个属性，就把界面样式/易用性/无障碍三个视角全部点亮——等于截一张首页图
    就算"UI 已测"。每视角至少 MIN_VIEW_CELLS 个不同 (page_url, state) 单元，或在
    view_scope 里写明该视角只有 N 个单元及理由。
    """
    rulings = rulings or {}
    view_scope = view_scope or {}
    executed_cells = executed_cells or {view: set() for view in VIEWS}
    ready = [row["id"] for row in rows if row["status"] == "NOT_RUN" and not row["side_effect_pending"] and not row["blocked_reason"].strip() and not _acknowledged(row)]
    # 升级信号抽样复测（v1.51）：行内说明见 _signal_probe；此处只负责把缺口并入
    # 上限判定与 gate 字段，避免"没升级"被当成"确认无需升级"。
    # 如实登记"看到可疑但还没设计探针"不该被罚：实测中同一份清单只把 3 条观察写成
    # NOT_RUN，结论就从「通过」掉到「待核实」——等于"写下我还没查就自己降级"。
    # 带 next_action + owner 的承认项单列跟踪，不计入 ready_pending；缺字段仍计入。
    acknowledged = [{"id": row["id"],
                     "case_id": row.get("case_id"),
                     "mapped": bool(row.get("case_id")),
                     "next_action": row["acknowledged_unexplored"]["next_action"],
                     "owner": row["acknowledged_unexplored"]["owner"],
                     "risk": row["risk"]}
                    for row in rows if _acknowledged(row)]
    acknowledged_incomplete = [row["id"] for row in rows
                               if row["status"] == "NOT_RUN"
                               and isinstance(row.get("acknowledged_unexplored"), dict)
                               and not _acknowledged(row)]
    # 自批单列：接受字段齐备但接受人=owner。它与"字段不全"都按待执行计，
    # 但原因不同——前者是独立性缺失，后者是信息缺失，报告不能混成一句。
    acknowledged_self_approved = [row["id"] for row in rows
                                  if row["status"] == "NOT_RUN"
                                  and isinstance(row.get("acknowledged_unexplored"), dict)
                                  and all(str(row["acknowledged_unexplored"].get(key) or "").strip()
                                          for key in ACK_ACCEPTANCE_KEYS)
                                  and _self_approved(row["acknowledged_unexplored"])]
    missing = [view for view in REQUIRED_VIEWS if not executed_views[view]]
    executed_actions = {}
    for view, attrs in VIEWS.items():
        executed_actions[view] = {row["falsify_action"] for row in rows
                                  if row["status"] in {"PASS", "FAIL"}
                                  and set(row["attributes"]) & attrs
                                  and row.get("falsify_action")}
    thin, thin_detail = [], []
    for view in REQUIRED_VIEWS:
        need = int((view_scope.get(view) or {}).get("cells") or MIN_VIEW_CELLS)
        cells = executed_cells.get(view) or set()
        # 覆盖口径从"凑够几个页面×状态"改为"有没有两种不同的构造动作"：
        # 前者可以靠人为多切一个状态凑满，后者凑不出来——写下的动作要能被执行。
        actions = executed_actions.get(view) or set()
        if cells and len(cells) < need and len(actions) < need:
            thin.append(view)
            thin_detail.append(f"{view}（{len(cells)}/{need} 个页面×状态单元，"
                               f"{len(actions)}/{need} 种构造动作）")
    traversal_items = [row for row in rows if str(row.get("id", "")).startswith("EXP-TRAV-")]
    traversal_pending = sum(1 for row in traversal_items if row["status"] == "NOT_RUN")
    traversal_recorded = bool([row for row in traversal_items if row["status"] != "NOT_RUN"])
    keyboard_items = [row for row in rows if str(row.get("id", "")).startswith(KEYBOARD_PREFIX)]
    keyboard_pending = sum(1 for row in keyboard_items if row["status"] == "NOT_RUN")
    keyboard_recorded = bool([row for row in keyboard_items if row["status"] != "NOT_RUN"])
    probe = _signal_probe(rows, f"{target_url or ''}\x00{version or ''}", strict)
    failed = [row["id"] for row in rows if row["status"] == "FAIL"]
    # 必选义务（v3 G08）：副作用未决、必选质量属性被阻塞/未执行、必选页面未遍历，
    # 都不能因其余视角已有 PASS 而放行结论上限。非必选项仍只披露不阻断。
    unreconciled_pending = [row["id"] for row in rows if row["side_effect_pending"]]
    blocked_mandatory = [row["id"] for row in rows
                         if set(row["attributes"]) & set(MANDATORY_ATTRIBUTES)
                         and row["status"] in {"BLOCKED", "NOT_RUN", "SKIPPED"}]
    # 必选质量属性逐类裁定：有 PASS 实测=覆盖；not_applicable 有理由=豁免；其余都算未闭合。
    passed_attrs = {attr for row in rows if row["status"] == "PASS" for attr in row["attributes"]}
    mandatory_status, unresolved_mandatory = {}, {}
    for attr in MANDATORY_ATTRIBUTES:
        if attr in passed_attrs:
            mandatory_status[attr] = "covered"
        elif attr in rulings:
            ruling = rulings[attr]
            if ruling["state"] == "not_applicable":
                mandatory_status[attr] = "not_applicable"
            else:
                mandatory_status[attr] = ruling["state"]
                unresolved_mandatory[attr] = ruling["state"]
        else:
            mandatory_status[attr] = "undeclared"
            unresolved_mandatory[attr] = "undeclared"
    blocking_notes = []
    if unreconciled_pending:
        blocking_notes.append("未决副作用：" + "、".join(unreconciled_pending))
    if blocked_mandatory:
        blocking_notes.append("必选质量属性未执行/被阻塞：" + "、".join(blocked_mandatory))
    if traversal_pending:
        blocking_notes.append("页面遍历未完成：" + str(traversal_pending) + " 项")
    if unresolved_mandatory:
        detail = []
        for attr, state in unresolved_mandatory.items():
            if state == "undeclared":
                detail.append(f"{attr}=未裁定")
            elif state == "blocked":
                detail.append(f"{attr}=已裁定阻塞")
            else:
                detail.append(f"{attr}=已裁定适用但无 PASS 记录")
        blocking_notes.append("必选质量属性未闭合：" + "、".join(detail)
                              + "（须实测或有理由的 not_applicable 裁定）")
    if ready:
        ceiling = "待核实"
        message = f"仍有{len(ready)}项可执行未执行，技术结论上限为待核实；需执行或逐项写明未执行理由与影响"
        if acknowledged_self_approved:
            message += ("；其中 " + str(len(acknowledged_self_approved))
                        + " 项承认项的接受人与 owner 相同（自批），仍按待执行计："
                        + "、".join(acknowledged_self_approved[:6])
                        + ("…" if len(acknowledged_self_approved) > 6 else "")
                        + "；须由独立接受人签署或补测")
    elif missing:
        ceiling = "待核实"
        message = "必查视角无实测记录（PASS/FAIL）：" + "、".join(missing) + "；需补执行或写明不适用理由"
    elif thin:
        ceiling = "待核实"
        message = ("必查视角覆盖过薄（同一页面同一状态的一条记录不能清空整个视角）："
                   + "、".join(thin_detail)
                   + "；需补不同页面/状态，或在 view_scope 里写明该视角只有 N 个单元及理由")
    elif not traversal_recorded:
        ceiling = "待核实"
        message = "清单中无控件遍历条目（EXP-TRAV- 前缀）：按 exploration-runtime.md 的控件遍历约定补充条目或写明不适用理由；技术结论上限为待核实"
    elif (strict and not keyboard_recorded
          and (rulings or {}).get("accessibility", {}).get("state") != "not_applicable"):
        ceiling = "待核实"
        message = ("schema 1.1 清单无键盘遍历条目（EXP-KBD- 前缀）：键盘走不通/焦点不可见"
                   "无法由量化仪器测出，须按 Tab 走一遍主流程并记录焦点顺序；"
                   "纯接口批次可在 attribute_rulings 裁 accessibility=not_applicable 后省略")
    elif strict and measurement_gaps:
        ceiling = "待核实"
        message = ("视觉/无障碍 PASS 未挂结构化测量产物：" + "、".join(measurement_gaps[:6])
                   + "（须挂 ui_measure.js 记录或 ui_metrics.py 判定；截图不能证明测过）")
    elif strict and probe["missing"]:
        ceiling = "待核实"
        message = ("未命中升级信号却无抽样复测记录：" + "、".join(probe["missing"])
                   + f"（从 {probe['page_units']} 个页面×状态单元按站点+版本哈希抽 "
                   f"{probe['sample_size']} 个，主体不可自选；抽样是下限保证，不是全站覆盖率）；"
                   "须对抽中单元各留一条 EXP-SIG- 复测条目（PASS/FAIL + falsify_action，"
                   "observation 写明六类信号逐条结论），或让该单元出现 figma 7.xx 回写条目"
                   + ("；注意本批次只登记了 " + str(probe["page_units"])
                      + " 个单元，抽样即全量——先核对盘点是否漏页" if probe["pool_exhausted"] else ""))
    elif must_visit and must_visit.get("unmet"):
        unmet = must_visit["unmet"]
        ceiling = "待核实"
        preview = "；".join(
            f"{e['page_url']}" + (f"（state={e['state']}）" if e.get("state") else "")
            for e in unmet[:4])
        message = (f"必逛清单有 {len(unmet)}/{must_visit['total']} 个核心页面未走查：{preview}"
                   + ("…" if len(unmet) > 4 else "")
                   + "；须以 PASS/FAIL 实测记录覆盖（SKIPPED/BLOCKED 不算走过），"
                   + f"未写 state 的条目还要求该页 ≥{MUST_VISIT_MIN_STATES} 个不同状态实测"
                     "（单状态页面请显式写 state），"
                     "或修订清单说明为何不再必逛——只逛边角料、核心页面没碰不得写「通过」")
    elif failed:
        ceiling = "待核实"
        message = f"存在{len(failed)}项FAIL条目：不得写“通过”，须按缺陷必选性与闭环状态判为“不通过”或“待核实”"
    elif blocking_notes:
        ceiling = "待核实"
        message = "存在未关闭的必选探索义务：" + "；".join(blocking_notes) + "；须执行、解除阻塞或写明不适用与影响"
    else:
        ceiling = "通过"
        message = "无未消费候选、必查视角均有记录且含控件遍历条目；仍须按缺陷、断言和证据判定，不代表已通过"
    ready_set = set(ready)
    report_gate = {
        # 下游（phase_gate）据此区分「1.1 严格批次的缺口」与「旧版/手写摘要」——
        # 没有这个标记，收尾只带 ceiling 时无法判断哪些 1.1 字段本应被核对。
        "input_schema_version": "1.1" if strict else "1.0",
        "ready_pending": len(ready),
        "ready_pending_ids": ready,
        "ready_high_risk": sum(1 for row in rows if row["id"] in ready_set and row["risk"] == "high"),
        "missing_views": missing,
        "thin_views": thin,
        "view_actions": {view: sorted(actions) for view, actions in executed_actions.items()},
        "acknowledged_unexplored": acknowledged,
        "acknowledged_incomplete": acknowledged_incomplete,
        "acknowledged_self_approved": acknowledged_self_approved,
        "view_cells": {view: sorted(cells) for view, cells in executed_cells.items()},
        "view_scope": {view: dict(scope) for view, scope in view_scope.items()},
        "executed_views": {view: list(ids) for view, ids in executed_views.items()},
        "failed_items": failed,
        "unreconciled_pending": unreconciled_pending,
        "blocked_mandatory": blocked_mandatory,
        "skipped_views": {view: [row["id"] for row in rows if row["status"] in {"BLOCKED", "SKIPPED"} and set(row["attributes"]) & attrs]
                          for view, attrs in VIEWS.items()},
        "traversal_pending": traversal_pending,
        "traversal_recorded": traversal_recorded,
        "keyboard_recorded": keyboard_recorded,
        "keyboard_pending": keyboard_pending,
        "measurement_gaps": list(measurement_gaps or []),
        "signal_probe": probe,
        "must_visit": must_visit or {"total": 0, "met": [], "unmet": []},
        "mandatory_attributes": mandatory_status,
        "verdict_ceiling": ceiling,
        "message": message,
    }
    report_gate["next_actions"] = _next_actions(
        rows, report_gate, failed, seen_fingerprints=seen_fingerprints,
        feedback=feedback)
    return report_gate


# —— 运行时换路（v1.48.4）——
# 存在目的：探索门禁能算出 ready_pending/ready_high_risk，但滑块题实测证明它不会驱动
# 下一步——收尾仍有 3 项可执行（含 1 项高风险）照样结束。这里把「还剩什么可做」变成
# 带重排依据的确定性清单：排除前置不满足/副作用待核对/被阻塞项，按风险→复现候选→
# 稳定 ID 排序；阻塞项单独列出复查条件，异常候选单列追踪动作。
def _next_actions(rows, gate, failed, seen_fingerprints=None, feedback=None):
    """按风险与异常线索排序的可执行清单；判定业务仍由专家负责。

    FAIL 条目本身不可执行，不进 ordered；与 FAIL 用例同 case_id 的待执行项
    视为异常跟进，同级风险下排前——把「发现 0 分档异常 → 补测 5」这类判别
    动作提到普通待执行之前。

    v1.62 增量5：同风险同级下按**状态指纹新颖度**（未见过的排前）作次级键。
    指纹只是排序键——**不剔除任何行**，`gate.signal_probe.sampled` 单元与必选
    遍历单元即使指纹已见也照常保留在 ordered 里，避免给门禁复测开绕过通道。
    行上无 `fingerprint` 字段时新颖度同值，顺序与旧版完全一致。

    T05-a（终裁 #2：接线替代发明）：探索反馈**只扩排序键的输入源**——
    - `failure_case_ids`（台账失败信号，如 iteration_delta 的 fail_attempt_ids
      对应 case）并入**异常跟进键**的 fail_cases：台账已有 FAIL 而清单行尚未
      翻转时，同链路待执行项照样排前；
    - `seen_fingerprints`（指纹前沿/水位线内已计数指纹）并入**新颖度键**的
      seen：已计入水位线的状态不再按未见过排序。
    不新增输出字段、不改判定权（ceiling/gate 不读 feedback）；feedback 缺省
    None 时行为与旧版逐项相同（可 diff 验证）。注入反馈后 ordered 顺序变化
    逐项可由四键（风险/异常跟进/新颖度/稳定 ID）解释。
    """
    fb = feedback if isinstance(feedback, dict) else {}
    seen = set(seen_fingerprints or ())
    seen |= {str(f).strip() for f in (fb.get("seen_fingerprints") or [])
             if str(f).strip()}

    def _novelty(row):
        fp = str(row.get("fingerprint") or "").strip()
        return 0 if (fp and fp not in seen) else 1
    fail_cases = {row.get("case_id") for row in rows
                  if row["status"] == "FAIL" and row.get("case_id")}
    fail_cases |= {str(c).strip() for c in (fb.get("failure_case_ids") or [])
                   if str(c).strip()}
    ledger_linked = fail_cases - {row.get("case_id") for row in rows
                                  if row["status"] == "FAIL" and row.get("case_id")}
    ready_rows = [row for row in rows
                  if row["status"] == "NOT_RUN" and not row["side_effect_pending"]
                  and not row["blocked_reason"].strip() and not _acknowledged(row)]
    ready_rows.sort(key=lambda row: (RISKS[row["risk"]],
                                     row.get("case_id") not in fail_cases,
                                     _novelty(row), row["id"]))
    actionable = [{"id": row["id"],
                   "risk": row["risk"],
                   "linked_fail": row.get("case_id") in fail_cases and bool(fail_cases),
                   "case_id": row.get("case_id"),
                   "reason": ("异常跟进（执行反馈：台账存在该链路 FAIL）"
                              if row.get("case_id") in ledger_linked
                              else "异常跟进（与 FAIL 用例同链路）"
                              if row.get("case_id") in fail_cases
                              else f"可执行（{row['risk']} 风险）")}
                  for row in ready_rows]
    blocked = [{"id": row["id"],
                "risk": row["risk"],
                "recheck": row["blocked_reason"].strip(),
                "side_effect_pending": row["side_effect_pending"]}
               for row in rows if row["status"] == "BLOCKED"]
    top = actionable[0] if actionable else None
    fingerprint_index = {}
    for row in rows:
        fp = str(row.get("fingerprint") or "").strip()
        if fp:
            fingerprint_index.setdefault(fp, []).append(row["id"])
    frontier = {
        "seen_fingerprints": sorted(fp for fp in fingerprint_index if fp in seen),
        "novel_fingerprints": sorted(fp for fp in fingerprint_index if fp not in seen),
        "units_by_fingerprint": {fp: ids for fp, ids in sorted(fingerprint_index.items())},
        "note": ("指纹只用于新颖度排序与前沿呈现，不进增量键、不新增停机条件；"
                 "sampled 与必选遍历单元不作为去重对象"),
    }
    return {
        "ordered": actionable,
        "recheck": blocked,
        "next_focus": top,
        "frontier": frontier,
        "fail_candidates": [row["id"] for row in rows if row["status"] == "FAIL"],
        "note": ("发现异常时优先安排能区分解释的验证；阻塞项等复查条件出现后重试"
                 if actionable or blocked else "无待执行项"),
    }


def history_fingerprints(reports):
    """从历史摘要/gate 报告/指纹列表汇总已见状态；不读取文件、不推断覆盖。

    接受单个对象或可迭代对象。只收集显式 fingerprint 字符串；历史 items 的
    status 不影响集合——“见过该页面状态”不等于“该探索单元已执行/已裁定”。
    """
    if reports is None:
        return set()
    if isinstance(reports, (str, dict)):
        reports = [reports]
    seen = set()
    for report in reports:
        if isinstance(report, str):
            if report.strip():
                seen.add(report.strip())
            continue
        if not isinstance(report, dict):
            raise ValueError("历史指纹输入必须是字符串、对象或其列表")
        gate = report.get("gate")
        actions = ((gate.get("next_actions") if isinstance(gate, dict) else None)
                   or report.get("next_actions") or {})
        frontier = ((actions.get("frontier") if isinstance(actions, dict) else None)
                    or report.get("frontier") or {})
        for key in ("seen_fingerprints", "novel_fingerprints"):
            values = frontier.get(key) if isinstance(frontier, dict) else None
            for value in values or []:
                if isinstance(value, str) and value.strip():
                    seen.add(value.strip())
        for row in report.get("items") or []:
            if isinstance(row, dict) and isinstance(row.get("fingerprint"), str) \
                    and row["fingerprint"].strip():
                seen.add(row["fingerprint"].strip())
        units = frontier.get("units_by_fingerprint") if isinstance(frontier, dict) else None
        if isinstance(units, dict):
            seen.update(key.strip() for key in units if isinstance(key, str) and key.strip())
    return seen


def summarize(data, seen_fingerprints=None, feedback=None):
    """校验单份探索输入，返回当前进度、候选 ID、检查视角和带证据指纹的记录。

    `seen_fingerprints` 可直接传集合，也可传历史报告/指纹列表（由
    history_fingerprints 归一）；不传时不虚构历史，当前条目指纹仅进入 frontier，
    不用于把任何单元标成“已覆盖”。

    `feedback`（T05-a，可选）：探索反馈只扩 next_actions 排序键的输入源——
    `failure_case_ids`（台账失败信号 case 列表）并入异常跟进键、
    `seen_fingerprints`（水位线内已计数指纹）并入新颖度键；
    不新增输出字段、不改判定权；缺省 None 时行为与旧版逐项相同。

    schema_version=1.1 额外要求：视觉/无障碍 PASS 挂结构化测量产物、存在
    EXP-KBD- 键盘遍历条目（纯接口批次以 accessibility=not_applicable 豁免）；
    未命中升级信号且无 figma 回写时，须有 EXP-SIG- 复测条目覆盖哈希抽中的页面单元。
    """
    _object(data, {"schema_version", "context", "items"},
            {"attribute_rulings", "view_scope", "fingerprint_status",
             "fingerprint_history", "must_visit", "inventory_state"}, "root")
    embedded_history = data.get("fingerprint_history")
    if embedded_history is not None:
        if not isinstance(embedded_history, list):
            raise ValueError("fingerprint_history: 必须为显式指纹字符串数组")
        for fingerprint in embedded_history:
            _text(fingerprint, "fingerprint_history[]", False)
    seen_fingerprints = (history_fingerprints(embedded_history)
                         | history_fingerprints(seen_fingerprints))
    if feedback is not None:
        if not isinstance(feedback, dict):
            raise ValueError("feedback: 必须为对象")
        unknown = set(feedback) - {"failure_case_ids", "seen_fingerprints"}
        if unknown:
            raise ValueError(f"feedback: 未知键 {sorted(unknown)}（只收 "
                             "failure_case_ids/seen_fingerprints，其余反馈走"
                             "对应工具，不在此发明接口）")
        for key in ("failure_case_ids", "seen_fingerprints"):
            value = feedback.get(key)
            if value is None:
                continue
            if (not isinstance(value, list)
                    or any(not isinstance(x, str) or not x.strip() for x in value)):
                raise ValueError(f"feedback.{key}: 必须为非空字符串数组")
    fingerprint_status = data.get("fingerprint_status", "unspecified")
    if fingerprint_status not in {"unspecified", "collected_embedded",
                                  "collected_external", "not_collected"}:
        raise ValueError("fingerprint_status: 非法采集状态")
    inventory_state = data.get("inventory_state")
    if inventory_state is not None and inventory_state not in {"complete", "truncated", "unknown"}:
        raise ValueError("inventory_state: 必须为 complete/truncated/unknown")
    if data["schema_version"] not in SCHEMA_VERSIONS:
        raise ValueError("schema_version: 必须为字符串 1.0 或 1.1（1.1 启用测量证据与键盘遍历校验）")
    strict_measurement = data["schema_version"] == "1.1"
    rulings = data.get("attribute_rulings")
    if rulings is not None:
        if not isinstance(rulings, dict):
            raise ValueError("attribute_rulings: 必须为对象")
        unknown = set(rulings) - set(MANDATORY_ATTRIBUTES)
        if unknown:
            raise ValueError(f"attribute_rulings: 未知属性 {sorted(unknown)}")
        for attr, ruling in rulings.items():
            name = "attribute_rulings." + attr
            _object(ruling, {"state", "reason"}, set(), name)
            _text(ruling["state"], name + ".state")
            _text(ruling["reason"], name + ".reason")
            if ruling["state"] not in {"applicable", "not_applicable", "blocked"}:
                raise ValueError(f"{name}.state: 必须为 applicable/not_applicable/blocked")
    view_scope = data.get("view_scope")
    if view_scope is not None:
        if not isinstance(view_scope, dict):
            raise ValueError("view_scope: 必须为对象")
        unknown = set(view_scope) - set(REQUIRED_VIEWS)
        if unknown:
            raise ValueError(f"view_scope: 未知视角 {sorted(unknown)}")
        for view, scope in view_scope.items():
            name = "view_scope." + view
            _object(scope, {"cells", "reason"}, set(), name)
            if type(scope["cells"]) is not int or not 1 <= scope["cells"] <= MIN_VIEW_CELLS:
                raise ValueError(f"{name}.cells: 必须为 1~{MIN_VIEW_CELLS} 的整数（缩小覆盖下限须留痕）")
            _text(scope["reason"], name + ".reason")
    context = data["context"]
    # 严格同源：单份清单只表达一个域。跨域混入会换掉视角覆盖的统计池
    # （"每域各自达标"变"跨域合计达标"，一域的记录可补齐另一域的缺口），
    # v1.47.2 实测证实该旁路能把覆盖不足洗成通过，故不允许——跨域场景
    # 用每域一份清单 + phase_gate 多份 gate 合并（取最严）表达。
    _object(context, {"target_url", "application_version", "environment"},
            set(), "context")
    for key in ("target_url", "application_version", "environment"):
        _text(context[key], "context." + key)
    origin = _origin(context["target_url"], "context.target_url")
    # 必逛清单（must_visit，可选）：防"只逛边角料、核心页面没碰"的兜底。
    # 只约束"真正走查过"（该 page_url[+state] 出现过 PASS/FAIL 记录）；
    # SKIPPED/BLOCKED/NOT_RUN 不计覆盖，延续既有口径。
    must_visit_rows = _validate_must_visit(data.get("must_visit"), origin)
    if not isinstance(data["items"], list):
        raise ValueError("items: 必须为数组")
    rows, seen, measurement_gaps = [], set(), []
    for number, item in enumerate(data["items"]):
        name = f"items[{number}]"
        _object(item, ITEM_FIELDS, ITEM_OPTIONAL, name)
        _ident(item["id"], name + ".id")
        if item["id"] in seen:
            raise ValueError(f"{name}.id: 重复的稳定 ID")
        seen.add(item["id"])
        if "case_id" in item:
            _ident(item["case_id"], name + ".case_id")
        _strings(item["requirement_ids"], name + ".requirement_ids", True)
        for ident in item["requirement_ids"]:
            _ident(ident, name + ".requirement_ids")
        for key in ("role", "viewport", "state", "action", "risk", "status"):
            _text(item[key], name + "." + key)
        if item["risk"] not in RISKS or item["status"] not in STATUSES:
            raise ValueError(f"{name}: 无效的风险或状态")
        page_origin = _origin(item["page_url"], name + ".page_url")
        if page_origin != origin:
            raise ValueError(f"{name}.page_url: 必须与 target_url 同源（跨域请每域各出一份清单，用 phase_gate 多份 gate 合并登记）")
        for key in ("observation", "blocked_reason"):
            _text(item[key], name + "." + key, False)
        if "falsify_action" in item:
            _text(item["falsify_action"], name + ".falsify_action")
        if "fingerprint" in item:
            # 机器派生的稳定状态 ID；空串等价于未提供，但类型必须是字符串。
            _text(item["fingerprint"], name + ".fingerprint", False)
        if "content_digest" in item:
            _text(item["content_digest"], name + ".content_digest", False)
        if "acknowledged_unexplored" in item:
            if item["status"] != "NOT_RUN":
                raise ValueError(f"{name}.acknowledged_unexplored: 只适用于 NOT_RUN")
            _object(item["acknowledged_unexplored"], {"next_action", "owner"},
                    set(ACK_ACCEPTANCE_KEYS),
                    name + ".acknowledged_unexplored")
            for key in ("next_action", "owner", *ACK_ACCEPTANCE_KEYS):
                if key not in item["acknowledged_unexplored"]:
                    continue
                # 允许空串：半填不算结构性错误，按"未完成"计入待执行（不给免罚）
                _text(item["acknowledged_unexplored"][key],
                      name + ".acknowledged_unexplored." + key, False)
        if type(item["side_effect_pending"]) is not bool:
            raise ValueError(f"{name}.side_effect_pending: 必须为布尔值")
        _strings(item["attributes"], name + ".attributes", True)
        if set(item["attributes"]) - ATTRIBUTES:
            raise ValueError(f"{name}.attributes: 未知属性")
        _strings(item["evidence_paths"], name + ".evidence_paths")
        if item["status"] in {"PASS", "FAIL"}:
            _text(item["observation"], name + ".observation")
            if not item["evidence_paths"]:
                raise ValueError(f"{name}.evidence_paths: PASS/FAIL 必须提供证据")
        if item["status"] in {"BLOCKED", "SKIPPED"}:
            _text(item["blocked_reason"], name + ".blocked_reason")
        row = copy.deepcopy(item)
        row["evidence"] = _evidence(item["evidence_paths"], name + ".evidence_paths")
        if (strict_measurement and item["status"] == "PASS"
                and not str(item["id"]).startswith(KEYBOARD_PREFIX)
                and set(item["attributes"]) & MEASUREMENT_ATTRS
                and not any(_is_measurement_artifact(entry["path"]) for entry in row["evidence"])):
            measurement_gaps.append(item["id"])
        rows.append(row)
    rows.sort(key=lambda row: (RISKS[row["risk"]], row["id"]))
    report = {
        "schema_version": "1.0",
        "input_schema_version": data["schema_version"],
        "context": copy.deepcopy(context),
        "planned": len(rows),
        "counts": {status: sum(row["status"] == status for row in rows) for status in sorted(STATUSES)},
        "ready": [row["id"] for row in rows if row["status"] == "NOT_RUN" and not row["side_effect_pending"] and not row["blocked_reason"].strip() and not _acknowledged(row)],
        "reproduction_candidates": [row["id"] for row in rows if row["status"] == "FAIL"],
        "needs_reconcile": [row["id"] for row in rows if row["side_effect_pending"]],
        "views": {view: [row["id"] for row in rows if set(row["attributes"]) & attributes] for view, attributes in VIEWS.items()},
        "executed_views": {view: [row["id"] for row in rows if row["status"] in {"PASS", "FAIL"} and set(row["attributes"]) & attributes]
                           for view, attributes in VIEWS.items()},
        "executed_cells": {view: sorted({f'{row["page_url"]}|{row["state"]}' for row in rows
                                         if row["status"] in {"PASS", "FAIL"} and set(row["attributes"]) & attributes})
                           for view, attributes in VIEWS.items()},
        "items": rows,
        "fingerprint_status": fingerprint_status,
        "scope": SCOPE,
    }
    report["gate"] = _gate(rows, report["executed_views"],
                           {view: set(cells) for view, cells in report["executed_cells"].items()},
                           data.get("attribute_rulings"), data.get("view_scope"),
                           measurement_gaps, strict_measurement,
                           context["target_url"], context["application_version"],
                           seen_fingerprints=seen_fingerprints,
                           must_visit=_must_visit_report(must_visit_rows, rows),
                           feedback=feedback)
    report["gate"]["fingerprint_status"] = fingerprint_status
    if fingerprint_status == "not_collected":
        report["gate"].setdefault("disclosure", []).append(
            "状态指纹未采集：frontier 为空不代表页面状态已探索或没有新状态；"
            "需运行浏览器攻击面采集或提供 --attack-surface。")
    return report


def export_csv(data, output, seen_fingerprints=None, feedback=None):
    """先完整校验，再独占新建 CSV；各检查视角复用同一项，不增加整体计数。"""
    report = summarize(data, seen_fingerprints=seen_fingerprints, feedback=feedback)
    output = Path(output)
    if output.suffix.lower() != ".csv" or not output.parent.is_dir():
        raise ValueError("输出必须为 CSV，父目录必须已存在")
    # falsify_action / acknowledged_unexplored（均在 ITEM_OPTIONAL 内）必须列进来：
    # DictWriter 遇到未登记字段直接抛 ValueError，真实批次里带这两个键的记录会让
    # 整次导出失败——口径上这两项正是"诚实记录"的出口，最不该导不出来。
    fields = ["view", "id", "requirement_ids", "case_id", "target_url", "application_version", "environment", "page_url", "role", "viewport", "state", "action", "risk", "status", "attributes", "observation", "evidence_paths", "evidence", "falsify_action", "acknowledged_unexplored", "blocked_reason", "side_effect_pending", "fingerprint", "content_digest"]
    indexed = {row["id"]: row for row in report["items"]}
    with output.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for view, ids in report["views"].items():
            for ident in ids:
                row = dict(indexed[ident], view=view, **report["context"])
                for key in ("requirement_ids", "attributes", "evidence_paths", "evidence", "acknowledged_unexplored", "side_effect_pending"):
                    # 可选键不保证出现在每条记录里：缺键留空，别在这里抛 KeyError。
                    row[key] = json.dumps(row.get(key), ensure_ascii=False, allow_nan=False)
                for key, value in row.items():
                    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
                        row[key] = "'" + value
                writer.writerow(row)
    return report


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"JSON 对象包含重复字段: {key}")
        value[key] = item
    return value


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="校验探索清单，输出派生 CSV 与 JSON 摘要；不执行浏览器操作")
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    parser.add_argument("--history-report", action="append", default=[],
                        help="历史探索摘要/gate JSON，可重复；只汇总指纹用于排序，不视为已覆盖")
    parser.add_argument("--exploration-feedback",
                        help="探索反馈 JSON（T05-a，可选）：{failure_case_ids:[…], "
                             "seen_fingerprints:[…]}——只扩 next_actions 排序键输入源，"
                             "不改判定权；缺省行为与旧版逐项相同")
    args = parser.parse_args(argv)
    try:
        data = json.loads(Path(args.input).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)
        history = [json.loads(Path(path).read_text(encoding="utf-8-sig"))
                   for path in args.history_report]
        feedback = (json.loads(Path(args.exploration_feedback).read_text(encoding="utf-8-sig"))
                    if args.exploration_feedback else None)
        report = export_csv(data, args.output, seen_fingerprints=history,
                            feedback=feedback)
        print(json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(f"探索清单输入/工具错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
