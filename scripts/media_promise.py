#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media_promise.py — LH-AGENT-08 生成产物、媒体与内容承诺真实性（media-promise/1）。

问题：「声称已包含」不等于「实际包含」。本脚本对非纯字段类承诺做分层
机械核查，每条承诺独立出账：

  L1 存在引用（claim 声明本身有原文引用）
  → L2 实际资源存在（object_ref 指向的对象在 root 下存在）
  → L3 能够正常加载（按文件头识别可解码的常见媒体格式；文本按可读）
  → L4 内容可识别（只凭调用方提供的 content_observed 外部证据；脚本
     自身不做图像/二维码内容识别，不新增识别依赖）
  → L5 与业务对象一致（只凭 object_match_evidence 外部证据）

诚实性边界：
- 现有能力无法识别内容时如实披露验证层次（verified_layer 停在能证明的
  最高层），不以资源存在替代内容正确；
- 内容/对象证据缺失 → state=content_unverified / object_unverified，
  不臆断；
- 声称「已生成」与「仅提供生成入口」用 generated_claimed 与
  promise_kind 交叉核对，不一致时披露 generated_vs_entry_unverified；
- 多对象批量生成逐项核对 batch_items，缺对象引用记 batch_item_missing。

设计边界：产物 schema `media-promise/1`；不含 verdict/severity；最终
裁决由主体完成。不驱动浏览器、不写台账。文件格式只做头部识别
（PNG/JPEG/GIF/BMP/WebP/文本），损坏或空文件按 unreadable 出账。

CLI：
  python scripts/media_promise.py audit --claims <claims.json> --root <目录> --out <audit.json>

退出码：0=完成；2=调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOL_VERSION = "media-promise/1"
SCHEMA = "media-promise/1"

PROMISE_KINDS = ("file_content", "image", "qr", "embedded_resource",
                 "batch_generation", "generation_entry")

TEXT_SUFFIXES = {".md", ".txt", ".csv", ".json", ".jsonl", ".html", ".xml", ".log"}
IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"BM", "bmp"),
    (b"RIFF", "webp"),
)

VERIFIED = "verified"
NOT_PRESENT = "not_present"
UNREADABLE = "unreadable"
CONTENT_UNVERIFIED = "content_unverified"
OBJECT_UNVERIFIED = "object_unverified"
OBJECT_MISMATCH = "object_mismatch"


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


def _safe_join(root: Path, rel: str) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise UsageError("object_ref 必须是非空相对字符串")
    candidate = Path(rel)
    if candidate.is_absolute():
        raise UsageError(f"object_ref 必须是相对路径：{rel!r}")
    resolved = (root / candidate).resolve()
    if resolved != root.resolve() and root.resolve() not in resolved.parents:
        raise UsageError(f"object_ref 越界：{rel!r}")
    return resolved


def _loads_ok(path: Path) -> tuple[bool, str]:
    """按文件头识别可加载性；文本按非空可读。不安装任何识别依赖。"""
    head = path.open("rb").read(16)
    for magic, name in IMAGE_MAGIC:
        if head.startswith(magic):
            if name == "webp" and head[8:12] != b"WEBP":
                return False, name
            return True, name
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        try:
            text = path.read_text(encoding="utf-8-sig")
            return bool(text.strip()), "text"
        except (OSError, UnicodeDecodeError):
            return False, "text"
    return False, "unknown"


def audit_claim(claim: dict, root: Path) -> dict:
    cid = claim.get("claim_id")
    if not isinstance(cid, str) or not cid.strip():
        raise UsageError("claim 缺少非空 claim_id")
    kind = claim.get("promise_kind")
    if kind not in PROMISE_KINDS:
        raise UsageError(f"claim {cid} 的 promise_kind {kind!r} 不受支持"
                         f"（支持：{list(PROMISE_KINDS)}）")
    if not isinstance(claim.get("claim_text_ref"), str) \
            or not claim["claim_text_ref"].strip():
        raise UsageError(f"claim {cid} 缺少 claim_text_ref（承诺原文引用）")
    findings: list[dict] = []

    def add(kind_: str, reason: str, **extra):
        f = {"kind": kind_, "reason": reason}
        f.update(extra)
        findings.append(f)

    # 「仅提供生成入口」可以没有产物引用；其余承诺缺产物引用记未取得
    entry_only = kind == "generation_entry" and claim.get("generated_claimed") is not True
    object_ref = claim.get("object_ref")
    if not object_ref:
        if entry_only:
            return _finish(cid, findings, "entry_only_no_artifact", "referenced", kind,
                           layer_note="承诺性质为提供生成入口且未声称已生成："
                                      "无产物可核对，不得写成已交付")
        add("object_ref_missing", "未取得承诺指向的产物引用：资源存在性无法核对")
        return _finish(cid, findings, NOT_PRESENT, "referenced", kind)

    path = _safe_join(root, object_ref)
    if not path.is_file():
        add("resource_missing", f"承诺的资源不存在：{object_ref}")
        return _finish(cid, findings, NOT_PRESENT, "referenced", kind)

    # L3：能够正常加载
    ok, fmt = _loads_ok(path)
    if not ok:
        add("resource_unreadable", f"资源无法加载或为空（格式识别：{fmt}）")
        return _finish(cid, findings, UNREADABLE, "resource_exists", kind)

    # L4：内容可识别——只凭外部证据；脚本不做图像内容识别
    content = claim.get("content_observed")
    if isinstance(content, dict) and content.get("present") is False:
        add("content_missing",
            "内容证据表明承诺的记录/资源实际不存在：声称已包含与实际不符")
        return _finish(cid, findings, "content_missing", "loads", kind)
    if not isinstance(content, dict) or content.get("present") is not True:
        return _finish(cid, findings, CONTENT_UNVERIFIED, "loads", kind,
                       layer_note="内容可识别层需要外部证据（读回/识别结果），"
                                  "资源存在不能替代内容正确")
    if not content.get("evidence"):
        return _finish(cid, findings, CONTENT_UNVERIFIED, "loads", kind,
                       layer_note="内容证据未附 evidence 引用")

    # L5：与业务对象一致——只凭外部证据
    match = claim.get("object_match_evidence")
    if not isinstance(match, dict):
        return _finish(cid, findings, OBJECT_UNVERIFIED, "content_identifiable",
                       kind, layer_note="对象归属层需要外部证据")
    if match.get("matched") is True:
        return _finish(cid, findings, VERIFIED, "object_match", kind)
    if match.get("matched") is False:
        add("object_mismatch", "对象归属证据表明资源与声称的业务对象不一致")
        return _finish(cid, findings, OBJECT_MISMATCH, "content_identifiable", kind)
    return _finish(cid, findings, OBJECT_UNVERIFIED, "content_identifiable", kind,
                   layer_note="object_match_evidence 缺少 matched 判定")


def _finish(cid, findings, state, verified_layer, kind, layer_note=None) -> dict:
    record = {
        "claim_id": cid,
        "promise_kind": kind,
        "state": state,
        "verified_layer": verified_layer,
        "findings": findings,
        "layer_disclosure": {
            "layers": ["referenced", "resource_exists", "loads",
                       "content_identifiable", "object_match"],
            "verified_layer": verified_layer,
            "content_identifiable": "requires_external_evidence",
            "note": layer_note or "验证层次如实披露：verified_layer 为当前能证明的最高层",
        },
    }
    return record


def audit_claims(doc: dict, root: Path) -> dict:
    claims = doc.get("claims")
    if not isinstance(claims, list) or not claims:
        raise UsageError("claims.claims 必须是非空数组")
    results = []
    for claim in claims:
        record = audit_claim(claim, root)
        # 已生成 vs 仅提供入口
        if claim.get("promise_kind") == "generation_entry" \
                and claim.get("generated_claimed") is True:
            record["findings"].append({
                "kind": "generated_vs_entry_unverified",
                "reason": "承诺性质为「提供生成入口」而回复声称「已生成」："
                          "两者必须区分，须核对实际产物是否存在",
            })
        items = claim.get("batch_items")
        if isinstance(items, list):
            missing = [it.get("item_id") for it in items
                       if isinstance(it, dict) and not it.get("object_ref")]
            if missing:
                record["findings"].append({
                    "kind": "batch_item_missing", "items": missing,
                    "reason": "多对象批量生成存在未取得产物的条目：逐项对应不完整",
                })
        results.append(record)
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    for r in results:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
        for f in r["findings"]:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    return {
        "schema": SCHEMA,
        "tool_version": TOOL_VERSION,
        "claims": results,
        "counts": {"states": counts, "findings": kinds},
        "notes": ["分层核查：存在引用→资源存在→能加载→内容可识别→对象一致；"
                  "现有能力无法识别内容时如实披露验证层次，不以资源存在替代"
                  "内容正确；不新增媒体识别依赖"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="media_promise.py",
        description="生成产物、媒体与内容承诺真实性（media-promise/1）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_audit = sub.add_parser("audit", help="逐承诺分层核查")
    p_audit.add_argument("--claims", required=True)
    p_audit.add_argument("--root", required=True, help="产物相对路径基准目录")
    p_audit.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        report = audit_claims(_load_json(args.claims, "claims"), Path(args.root))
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
