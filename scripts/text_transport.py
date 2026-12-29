#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""text_transport.py — LH-ENC-01 多载体特殊字符转译一致性核对（text-transport/1）。

问题：同一份含特殊字符的文本（标题、名称、备注、提示语、文件夹名……）
经过「输入 → 保存 → 展示 → 下拉 → 导出 → 压缩 → 通知 → 外发」后会经过
多次编码/解码层。任一层多做一次或少做一次，用户看到的就是 `&lt;`、
`&amp;lt;`、`%3C`、全角 `＜`、被截断的尾巴或整条静默丢失。入口过滤通过
≠ 出口一致；页面正常 ≠ 导出正常。

本脚本不猜业务，只做机械比对：
- profile：把每个载体的观测值与原文比对，识别它处于哪一层转译
  （原文 / HTML 实体一次 / 二次 / URL 编码 / 全角化 / 截断 / 剥离 /
  乱码 / 静默缺失），并指出"原文里有、观测值里没有"的字符段；
- compare：对同一文本的多个载体两两比对，找出分叉（载体间呈现不一致）、
  载体与输入不一致、以及"该载体本应观测却未观测"的沉默面；
- plan：根据输入文本里实际出现的字符类别，列出必须覆盖的载体类别清单
  （输入清单纪律，防止只测页面不测导出）。

设计边界：
- 产物 schema `text-transport/1`，findings.kind 是机械结构结论，不含
  verdict/severity；"哪个载体才是正确的"由需求/契约决定（可用
  `allowed_transforms` 声明合法转译，如导出 CSV 的 HTML 实体一次是合法的），
  脚本不替业务裁决；
- 观测不到的载体记 `not_observed`，不等于通过，也不等于失败；
- 不依赖任何第三方库，不做网络请求，不读被测物以外的资源。

CLI：
  python scripts/text_transport.py profile --source <原文> --observed <观测 JSON> --out <x.json>
  python scripts/text_transport.py compare --observations <obs.json> --out <x.json>
  python scripts/text_transport.py plan --source <原文> --out <x.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote

TOOL_VERSION = "text-transport/1"
SCHEMA = "text-transport/1"

# 载体类别（只用于 plan 的覆盖清单与 compare 的沉默面，不与任何业务绑定）
CARRIER_KINDS = (
    "input",          # 输入框/表单回填
    "display",        # 页面展示（标题、列表、详情）
    "control",        # 前端控件选项（下拉、选择器、自动完成）
    "tooltip",        # 提示语 / 确认框 / toast
    "export_table",   # Excel / CSV 单元格
    "export_doc",     # docx / PDF 等文档正文
    "archive_name",   # 压缩包内文件/文件夹名
    "filename_rule",  # 用户配置的文件命名规则展开结果
    "notification",   # 站内通知 / 邮件 / 短信 / IM 卡片
    "external_send",  # 外发到第三方（联系人发送、分享卡片、webhook）
    "api_output",     # 开放接口返回 / 自动化查询结果
    "template_render",# 模板库套用后的占位符替换结果
)

TRANSFORM_LABELS = {
    "identity": "原文",
    "html_escaped": "HTML 实体一次",
    "html_escaped_twice": "HTML 实体二次",
    "url_encoded": "URL 编码",
    "fullwidth": "全角化",
    "trimmed": "首尾空白裁剪",
    "json_escaped": "JSON 转义",
    "truncated": "截断",
    "stripped": "剥离特殊字符",
    "mojibake": "乱码",
    "missing": "静默缺失",
    "empty": "空值",
    "not_observed": "未观测",
    "other": "其他差异",
}


class UsageError(Exception):
    """调用错误 → 退出码 2。"""


def _load_json(path_text: str, what: str) -> dict:
    path = Path(path_text)
    if not path.is_file():
        raise UsageError(f"{what}文件不存在：{path_text}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UsageError(f"{what}无法解析：{exc}")
    if not isinstance(data, dict):
        raise UsageError(f"{what}必须是 JSON 对象")
    return data


# ---------------------------------------------------------------------------
# 字符类别：原文里有哪些"危险字符"，决定必须覆盖的载体
# ---------------------------------------------------------------------------

_CHAR_CLASSES = (
    ("angle",       re.compile(r"[<>]"),                       "尖括号 < >"),
    ("amp",         re.compile(r"&"),                           "安培符 &"),
    ("quote",       re.compile(r"['\"]"),                       "引号 ' \""),
    ("backslash",   re.compile(r"\\"),                          "反斜杠 \\"),
    ("slash",       re.compile(r"[/]"),                         "斜杠 /"),
    ("percent",     re.compile(r"[%]"),                         "百分号 %（编码链敏感）"),
    ("whitespace",  re.compile(r"[\r\n\t]"),                    "换行/制表"),
    ("backtick",    re.compile(r"`"),                           "反引号"),
    ("dollar",      re.compile(r"\$"),                          "$ 模板变量符"),
    ("brace",       re.compile(r"[{}]"),                        "花括号 { }"),
    ("colon",       re.compile(r":"),                           "冒号 :"),
    ("semicolon",   re.compile(r";"),                           "分号 ;"),
    ("paren",       re.compile(r"[()]"),                        "圆括号 ( )"),
    ("cjk",         re.compile(r"[\u3400-\u9fff\uf900-\ufaff]"), "中日韩文字"),
    ("emoji",       re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]"), "emoji/符号"),
    ("combining",   re.compile(r"[\u0300-\u036F\u200b-\u200f\u202a-\u202e\u2060]"),
     "组合/零宽/双向控制符"),
)


def char_classes(text: str) -> list[dict]:
    out = []
    for key, rx, label in _CHAR_CLASSES:
        found = sorted(set(rx.findall(text)))
        if found:
            out.append({"class": key, "label": label, "chars": found})
    return out


def _is_mostly_cjk(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    cjk = sum(1 for c in letters if "\u3400" <= c <= "\u9fff" or "\uf900" <= c <= "\ufaff")
    return cjk / len(letters) >= 0.5


def _nfkc_map(text: str) -> str:
    """全角→半角（NFKC）后的文本。"""
    return unicodedata.normalize("NFKC", text)


# ---------------------------------------------------------------------------
# 单载体画像
# ---------------------------------------------------------------------------

def _missing_segments(source: str, observed: str) -> list[str]:
    """原文中出现、观测值中找不到的"有意义片段"（长度≥1，去重）。"""
    segs = []
    for m in re.finditer(r"[^\s]+", source):
        tok = m.group(0)
        if tok and tok not in observed:
            segs.append(tok)
    # 也标出单个危险字符的丢失
    for key, rx, _ in _CHAR_CLASSES:
        for ch in sorted(set(rx.findall(source))):
            if ch not in observed and ch not in segs:
                segs.append(ch)
    seen, out = set(), []
    for s in segs:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def profile_one(source: str, obs: dict) -> dict:
    carrier_id = obs.get("carrier_id")
    if not isinstance(carrier_id, str) or not carrier_id.strip():
        raise UsageError("每条观测必须有非空 carrier_id")
    kind = obs.get("kind", "display")
    if kind not in CARRIER_KINDS:
        raise UsageError(f"载体 {carrier_id} 的 kind {kind!r} 不受支持"
                         f"（支持：{list(CARRIER_KINDS)}）")
    evidence = obs.get("evidence")
    value = obs.get("value")
    rec = {
        "carrier_id": carrier_id,
        "kind": kind,
        "evidence": evidence,
        "observed": value is not None,
        "transform": "not_observed",
        "transform_label": TRANSFORM_LABELS["not_observed"],
        "missing_segments": [],
        "notes": [],
    }
    if value is None:
        rec["notes"].append("未观测：不得计为通过或失败，交付时按 not_observed 披露")
        return rec
    if not isinstance(value, str):
        raise UsageError(f"载体 {carrier_id} 的 value 必须是字符串或 null")

    v = value
    # 以"逆变换能否还原原文"判定转译层，而不是枚举正变换——正变换有多种
    # 变体（quote 与否、全角先后），逆变换只有一条路，更稳。
    full = _nfkc_map(source)
    stripped_rx = r"[<>&\"'`\\/\r\n\t]"

    def _layers(s: str) -> list[str]:
        """返回 s 逐层 unescape 的序列：[s, unescape(s), unescape(unescape(s))]。"""
        out = [s]
        cur = s
        for _ in range(2):
            nxt = html.unescape(cur)
            if nxt == cur:
                break
            out.append(nxt)
            cur = nxt
        return out

    lv = _layers(v)
    lsrc = _layers(source)
    # 原文本身若含实体字样，先统一到"最解"形态再比，避免自误判
    base_src = lsrc[-1]
    depth_src = len(lsrc) - 1

    def _is_fullwidth(s: str) -> bool:
        return _nfkc_map(s) == base_src and s != base_src

    def _is_json_escaped(s: str) -> bool:
        try:
            return json.loads('"' + s + '"') == source
        except (ValueError, TypeError):
            return False

    t = None
    looks_mojibake = ("\ufffd" in v or "Ã" in v or "â€" in v or "ï¿½" in v)
    if v == source or v == base_src or (depth_src and v == lsrc[-1]):
        t = "identity"
    elif looks_mojibake:
        # 乱码探测先于逆变换：乱码字节不会被 unescape/unquote 还原，放后面会落到 other
        t = "mojibake"
    elif _is_fullwidth(v):
        t = "fullwidth"
    elif _is_fullwidth(lv[1]) if len(lv) > 1 else False:
        t = "fullwidth"
        rec["notes"].append("先全角化再做 HTML 转义：两层叠加")
    elif len(lv) >= 2 and lv[1] == source or (len(lv) >= 2 and lv[1] == base_src):
        t = "html_escaped"
    elif len(lv) >= 3 and (lv[2] == source or lv[2] == base_src):
        t = "html_escaped_twice"
    elif unquote(v) in (source, base_src):
        t = "url_encoded"
    elif unquote(unquote(v)) in (source, base_src) and unquote(v) != v:
        t = "url_encoded"
        rec["notes"].append("URL 编码两层（%25xx）：核对是否为入口过滤声明范围")
    elif _nfkc_map(unquote(v)) in (source, base_src):
        t = "fullwidth"
        rec["notes"].append("URL 编码 + 全角化叠加")
    elif v.strip() == "" and source.strip() != "":
        t = "empty"
    elif v != source and v.strip() == source.strip():
        t = "trimmed"
    elif _is_json_escaped(v):
        t = "json_escaped"
    elif source.startswith(v) and len(v) < len(source):
        t = "truncated"
    elif v.startswith(source) and len(v) > len(source):
        t = "other"
        rec["notes"].append("观测值比原文更长：可能是追加了后缀或发生了编码")
    elif re.sub(stripped_rx, "", source) == re.sub(stripped_rx, "", v) and v != source:
        t = "stripped"
    else:
        t = "other"

    rec["transform"] = t
    rec["transform_label"] = TRANSFORM_LABELS.get(t, t)
    rec["missing_segments"] = _missing_segments(source, v) if t != "identity" else []
    if t == "fullwidth":
        rec["notes"].append("若差异仅为全角/半角空格（U+3000），核对需求是否视为转译")
    if t == "trimmed":
        rec["notes"].append("首尾空白被裁剪：核对需求是否声明首尾空白裁剪")
    if t == "html_escaped_twice":
        rec["notes"].append("双重转义：输出层多转了一次，用户会直接看到 &lt; 等字样")
    if t == "truncated":
        rec["notes"].append(f"截断：原文 {len(source)} 字符，观测 {len(v)} 字符，"
                            f"丢失尾部 {source[len(v):]!r}")
    if t == "stripped":
        rec["notes"].append("特殊字符被剥离：核对需求是否允许，以及剥离是否在入口提示")
    if t == "other":
        idx = next((i for i, (a, b) in enumerate(zip(source, v)) if a != b),
                   min(len(source), len(v)))
        start = max(0, idx - 20)
        rec["first_diff_index"] = idx
        rec["diff_context"] = {"source": source[start:idx + 20],
                               "observed": v[start:idx + 20]}
        rec["notes"].append("无法归入已知转译层：请核对原文与观测值差异，必要时人工判定")
    return rec


def profile(source: str, observations: list, allowed: dict | None = None) -> dict:
    if not isinstance(source, str):
        raise UsageError("source 必须是字符串")
    if not isinstance(observations, list) or not observations:
        raise UsageError("observed 必须是非空数组")
    allowed = allowed or {}
    recs = []
    seen = set()
    for obs in observations:
        if not isinstance(obs, dict):
            raise UsageError("observed 每项必须是对象")
        rec = profile_one(source, obs)
        if rec["carrier_id"] in seen:
            raise UsageError(f"carrier_id 重复：{rec['carrier_id']}")
        seen.add(rec["carrier_id"])
        allow = allowed.get(rec["carrier_id"], allowed.get(f"*:{rec['kind']}", []))
        rec["allowed_transforms"] = list(allow)
        rec["within_allowed"] = (rec["transform"] in allow) if allow else None
        if allow and rec["transform"] not in allow:
            rec["notes"].append(f"超出声明允许的转译 {allow}")
        recs.append(rec)
    counts: dict[str, int] = {}
    for r in recs:
        counts[r["transform"]] = counts.get(r["transform"], 0) + 1
    findings = []
    kinds = {r["kind"] for r in recs}
    for r in recs:
        if r["transform"] == "not_observed":
            continue
        if r["transform"] not in ("identity",):
            findings.append({"kind": "transport_divergence", "carrier_id": r["carrier_id"],
                             "carrier_kind": r["kind"], "transform": r["transform"],
                             "missing_segments": r["missing_segments"],
                             "within_allowed": r["within_allowed"]})
    # 同类载体多个实例之间的分叉（例如两份导出文件）
    by_kind: dict[str, list] = {}
    for r in recs:
        if r["transform"] != "not_observed":
            by_kind.setdefault(r["kind"], []).append(r)
    for k, items in by_kind.items():
        transforms = {i["transform"] for i in items}
        if len(items) > 1 and len(transforms) > 1:
            findings.append({"kind": "carrier_fork", "carrier_kind": k,
                             "carrier_ids": [i["carrier_id"] for i in items],
                             "transforms": sorted(transforms)})
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "source": source,
        "source_length": len(source),
        "char_classes": char_classes(source),
        "counts": counts,
        "carriers": recs,
        "findings": findings,
        "notes": [
            "findings 是机械比对结果，是否构成缺陷由需求/契约与主体裁决",
            "allowed_transforms 由调用方按需求声明（例如导出表格允许 html_escaped），"
            "未声明时 within_allowed=null，只披露不判",
            "not_observed 不等于通过：交付时必须原样列出未观测载体",
        ],
    }


# ---------------------------------------------------------------------------
# 多载体比对
# ---------------------------------------------------------------------------

def compare(report: dict, expected_kinds: list | None = None) -> dict:
    if report.get("schema") != SCHEMA:
        raise UsageError(f"输入不是 {SCHEMA} 产物")
    carriers = report.get("carriers", [])
    if not carriers:
        raise UsageError("产物没有 carriers")
    by_id = {c["carrier_id"]: c for c in carriers}
    matrix = []
    forks = []
    for i, a in enumerate(carriers):
        for b in carriers[i + 1:]:
            ta, tb = a["transform"], b["transform"]
            if ta == tb == "not_observed":
                state = "both_not_observed"
            elif "not_observed" in (ta, tb):
                state = "one_side_not_observed"
            elif ta == "other" and tb == "other":
                # 两个都归不了类的值不能互证一致：other/other 只是"都不知道"
                state = "both_unclassified"
            elif ta == tb:
                state = "consistent"
            else:
                state = "fork"
            row = {"a": a["carrier_id"], "b": b["carrier_id"],
                   "a_transform": ta, "b_transform": tb, "state": state}
            matrix.append(row)
            if state == "fork":
                forks.append(row)
    silent = []
    registered_unobserved = []
    ek = expected_kinds or [k for k in CARRIER_KINDS if k != "input"]
    present = {c["kind"] for c in carriers if c["transform"] != "not_observed"}
    unobserved = {c["kind"] for c in carriers if c["transform"] == "not_observed"}
    for k in ek:
        if k not in present:
            # 已登记但取不到观测 → 不是沉默，是显式未观测；两者交付时都要披露
            (registered_unobserved if k in unobserved else silent).append(k)
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "source": report.get("source"),
        "matrix": matrix,
        "forks": forks,
        "silent_carriers": silent,
        "not_observed_kinds": registered_unobserved,
        "carrier_count": len(carriers),
        "observed_count": sum(1 for c in carriers if c["transform"] != "not_observed"),
        "notes": [
            "fork=两载体转译层不同（用户可见不一致）；silent_carriers=本应覆盖却未观测的类别",
            "consistent 仅表示转译层相同，不表示业务正确；allowed_transforms 仍以 profile 为准",
            "both_unclassified=两载体都归不了类（other），不得当作一致，需人工核对原始值",
            "silent_carriers（根本没登记）与 not_observed_kinds（登记了但取不到）都不等于通过",
        ],
    }


def plan(source: str, risk: str | None = None) -> dict:
    classes = char_classes(source)
    keys = {c["class"] for c in classes}
    must = ["input", "display", "control", "tooltip", "export_table", "archive_name",
            "notification"]
    rationale = {
        "input": "输入回填是否保留原文", "display": "页面是否按原文显示",
        "control": "下拉/选择器是双重转义高发区", "tooltip": "提示语/确认框是否按原文并限长输出编码",
        "export_table": "导出单元格是否多转义或少转义", "archive_name": "压缩包内文件/文件夹名是文件系统层",
        "notification": "通知/邮件/IM 是独立渲染层",
    }
    if "angle" in keys or "amp" in keys:
        must += ["export_doc", "template_render"]
        rationale["export_doc"] = "文档正文渲染引擎与页面不同"
        rationale["template_render"] = "模板占位符替换会再过一层转义"
    if "quote" in keys or "slash" in keys or "backslash" in keys or "colon" in keys:
        must += ["filename_rule", "external_send"]
        rationale["filename_rule"] = "文件命名规则展开会受文件系统非法字符影响"
        rationale["external_send"] = "外发链路（卡片/消息）各有自己的编码策略"
    if "percent" in keys or "brace" in keys or "dollar" in keys:
        must += ["api_output"]
        rationale["api_output"] = "接口/自动化查询会再经历一次序列化与模板展开"
    must = list(dict.fromkeys(must))
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "source": source,
        "risk_basis": risk,
        "char_classes": classes,
        "required_carrier_kinds": must,
        "rationale": rationale,
        "notes": [
            "每个 required 类别至少一条观测（value 或 null），null 也要登记为 not_observed",
            "未列入 required 的类别若业务上存在，也应按 compare 的 silent_carriers 披露",
        ],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="text_transport.py",
        description="多载体特殊字符转译一致性核对（text-transport/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_prof = sub.add_parser("profile", help="单文本多载体转译画像")
    p_prof.add_argument("--source", required=True, help="原始输入文本")
    p_prof.add_argument("--observed", required=True,
                        help="观测 JSON：{allowed_transforms?:{}, observed:[{carrier_id,kind,value,evidence}]}")
    p_prof.add_argument("--out", required=True)
    p_cmp = sub.add_parser("compare", help="载体两两比对与沉默面")
    p_cmp.add_argument("--observations", required=True, help="profile 产物 JSON")
    p_cmp.add_argument("--expected-kinds", help="逗号分隔的必须覆盖载体类别；缺省按全部类别")
    p_cmp.add_argument("--out", required=True)
    p_plan = sub.add_parser("plan", help="按输入字符类别列出必测载体")
    p_plan.add_argument("--source", required=True)
    p_plan.add_argument("--risk", help="风险依据（需求条款/攻击假设 ID）")
    p_plan.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "profile":
            doc = _load_json(args.observed, "observed")
            report = profile(args.source, doc.get("observed"),
                             doc.get("allowed_transforms") or None)
        elif args.cmd == "compare":
            ek = [k.strip() for k in args.expected_kinds.split(",")] if args.expected_kinds else None
            report = compare(_load_json(args.observations, "observations"), ek)
        else:
            report = plan(args.source, args.risk)
    except UsageError as exc:
        print(f"调用错误：{exc}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
