#!/usr/bin/env python3
"""阶段 0：冻结可比较的评测基线，并检查前后版本是否满足“同题面、同环境、同评分口径”。

只记录静态事实（版本、提交、提示词与脚本哈希、样本分组、条件清单），不运行测试、
不评检出率；对“检出能力提升”的声明一律不背书。样本分组校验：已知答案的样本不得
标为独立盲测（blind）。

用法：
    python scripts/baseline_freeze.py freeze --root . --samples docs/samples/20261225/sample-groups.csv \
        --conditions conditions.json --scoring scoring.json --tests-passed 2460 --out baseline-freeze.json
    python scripts/baseline_freeze.py compare --old old.json --new new.json --out compare.json
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

SCHEMA = "baseline-freeze/1"
COMPARE_SCHEMA = "baseline-compare/1"
TOOL_VERSION = "1.0"
GROUPS = ("dev", "regression", "blind", "control", "live")
STATUSES = ("ready", "pending")
# 比较两份基线是否同一道题：任意一项不同就不能直接比较检出能力。
CONDITION_KEYS = ("task_set_sha256", "environment", "authorization", "scoring_rules_sha256", "model")
# 冻结进基线的代码资产（改动任一文件都会反映在 trees 哈希里）。
TREES = ("agents", "references", "scripts")


def _sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha_file(path):
    return _sha_bytes(Path(path).read_bytes())


def _parse_bool(value, field, sample_id):
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "y", "是", "允许"):
        return True
    if text in ("false", "0", "no", "n", "否", "不允许"):
        return False
    raise ValueError(f"样本 {sample_id} 的 {field} 无法解析为布尔：{value!r}")


def read_samples(path):
    """读取样本分组清单（CSV，utf-8-sig）。列：sample_id,group,known_answer,layer,status,note。"""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"样本清单不存在：{p}")
    with p.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        headers = set(reader.fieldnames or [])
        needed = {"sample_id", "group", "known_answer"}
        if not needed <= headers:
            raise ValueError(f"样本清单缺少列：{sorted(needed - headers)}")
        rows, seen = [], set()
        for raw in reader:
            sid = str(raw.get("sample_id") or "").strip()
            if not sid:
                continue
            if sid in seen:
                raise ValueError(f"样本编号重复：{sid}")
            seen.add(sid)
            group = str(raw.get("group") or "").strip()
            if group not in GROUPS:
                raise ValueError(f"样本 {sid} 分组非法：{group}（允许 {GROUPS}）")
            known = _parse_bool(raw.get("known_answer"), "known_answer", sid)
            status = str(raw.get("status") or "ready").strip() or "ready"
            if status not in STATUSES:
                raise ValueError(f"样本 {sid} 状态非法：{status}（允许 {STATUSES}）")
            if group == "blind" and known and status == "ready":
                raise ValueError(f"样本 {sid} 已讨论答案，不得作为独立盲测样本（blind+known_answer）")
            rows.append({"sample_id": sid, "group": group, "known_answer": known,
                         "layer": str(raw.get("layer") or "").strip() or None,
                         "status": status, "note": str(raw.get("note") or "").strip()})
    return rows


def _tree(root, name):
    base = Path(root) / name
    files = {}
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files[path.relative_to(Path(root)).as_posix()] = _sha_file(path)
    combined = _sha_bytes(json.dumps(files, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return {"hash": combined, "files": files}


def _git_commit(root):
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True,
                             text=True, timeout=10)
        if out.returncode == 0:
            return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _git_dirty(root):
    try:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=str(root), capture_output=True,
                             text=True, timeout=10)
        if out.returncode == 0:
            return bool(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _load_conditions(path):
    if not path:
        return None
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("conditions 文件必须是 JSON 对象")
    missing = [k for k in CONDITION_KEYS if k not in data]
    if missing:
        raise ValueError(f"conditions 缺少比较必需项：{missing}")
    return data


def _scoring_hash(path):
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"scoring 文件不存在：{p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        canonical = json.dumps(data, ensure_ascii=False, sort_keys=True)
    except json.JSONDecodeError:
        canonical = p.read_text(encoding="utf-8-sig")
    return _sha_bytes(canonical.encode("utf-8"))


def freeze(root, samples_path=None, conditions_path=None, scoring_path=None, tests=None, out=None):
    root = Path(root)
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8-sig"))
    prompt = root / "agents" / "web-acceptance-assurance.md"
    conditions = _load_conditions(conditions_path)
    scoring_hash = _scoring_hash(scoring_path)
    if conditions is not None and scoring_hash and conditions.get("scoring_rules_sha256") != scoring_hash:
        raise ValueError("conditions.scoring_rules_sha256 与 scoring 文件实际哈希不一致")
    samples = read_samples(samples_path) if samples_path else []
    counts = {g: {"ready": 0, "pending": 0} for g in GROUPS}
    for row in samples:
        counts[row["group"]][row["status"]] += 1
    trees = {name: _tree(root, name) for name in TREES}
    result = {
        "schema": SCHEMA, "tool_version": TOOL_VERSION,
        "frozen_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "version": manifest.get("version"), "commit": _git_commit(root),
        "worktree_dirty": _git_dirty(root),
        "commit_note": "commit 为冻结时 HEAD；worktree_dirty=true 表示冻结的树含未提交改动，树内容以 trees/tree_files 哈希为准",
        "python": platform.python_version(),
        "prompt_sha256": _sha_file(prompt) if prompt.is_file() else None,
        "trees": {name: {"hash": t["hash"], "file_count": len(t["files"])} for name, t in trees.items()},
        "tree_files": {name: t["files"] for name, t in trees.items()},
        "conditions": conditions, "scoring_rules_sha256": scoring_hash,
        "tests": tests or None,
        "samples": {"counts": counts, "ready": [r for r in samples if r["status"] == "ready"],
                    "pending": [r for r in samples if r["status"] == "pending"]},
        "claims": {"detection_improvement": "not_established_by_baseline",
                   "note": "本文件只冻结可比较条件；单测通过、版本号变化都不等于检出能力提升。"},
    }
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def compare(old, new):
    """检查两份基线是否能直接比较；不能时逐条给出原因，不替代实测评测。"""
    reasons, differences = [], []
    for label, doc in (("old", old), ("new", new)):
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            raise ValueError(f"{label} 不是 {SCHEMA} 基线文件")
    old_c, new_c = old.get("conditions"), new.get("conditions")
    if not isinstance(old_c, dict) or not isinstance(new_c, dict):
        reasons.append("缺少题面/环境/授权/评分口径条件（conditions）")
    else:
        for key in CONDITION_KEYS:
            if old_c.get(key) != new_c.get(key):
                reasons.append(f"比较条件不一致：{key}")
    if old.get("scoring_rules_sha256") != new.get("scoring_rules_sha256"):
        reasons.append("评分口径哈希不一致")
    old_ready = {(r["sample_id"], r["group"]) for r in (old.get("samples") or {}).get("ready", [])}
    new_ready = {(r["sample_id"], r["group"]) for r in (new.get("samples") or {}).get("ready", [])}
    if not old_ready or not new_ready:
        reasons.append("无已就绪的评测样本")
    elif old_ready != new_ready:
        only_old = sorted(old_ready - new_ready)
        only_new = sorted(new_ready - old_ready)
        reasons.append(f"样本集合不一致（仅旧版 {only_old}，仅新版 {only_new}）")
    for key in ("version", "commit", "worktree_dirty", "prompt_sha256", "scoring_rules_sha256", "tests"):
        if old.get(key) != new.get(key):
            differences.append(key)
    old_files, new_files = old.get("tree_files") or {}, new.get("tree_files") or {}
    changed = {}
    for tree in TREES:
        a, b = old_files.get(tree) or {}, new_files.get(tree) or {}
        names = sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))
        if names:
            changed[tree] = names
    result = {
        "schema": COMPARE_SCHEMA, "tool_version": TOOL_VERSION,
        "old_version": old.get("version"), "new_version": new.get("version"),
        "comparable": not reasons, "reasons": reasons,
        "differences": differences, "changed_files": changed,
        "detection_claim": "not_established_by_baseline",
        "note": ("条件一致时可进入独立评测对照；基线本身不证明检出提升，"
                 "也不得用单测通过替代盲测结论。"),
    }
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="阶段 0 基线冻结与可比性检查")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("freeze")
    a.add_argument("--root", default=".")
    a.add_argument("--samples")
    a.add_argument("--conditions")
    a.add_argument("--scoring")
    a.add_argument("--tests-passed", type=int)
    a.add_argument("--tests-note")
    a.add_argument("--out")
    b = sub.add_parser("compare")
    b.add_argument("--old", required=True)
    b.add_argument("--new", required=True)
    b.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "freeze":
            tests = None
            if args.tests_passed is not None or args.tests_note:
                tests = {"passed": args.tests_passed, "note": args.tests_note}
            res = freeze(args.root, args.samples, args.conditions, args.scoring, tests, args.out)
        elif args.cmd == "compare":
            load = lambda p: json.loads(Path(p).read_text(encoding="utf-8-sig"))
            res = compare(load(args.old), load(args.new))
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            ap.print_help()
            return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
