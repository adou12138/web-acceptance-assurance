#!/usr/bin/env python3
"""分层盲测/回归样本包的准备检查：只准备隔离的运行目录与协议清单，不替执行方跑测试。

五个层级：设计盲测、观察盲测、流程回放、真实交互盲测、新需求对照；每层运行目录
不得包含答案文件或答案编号，材料只能是题目与必要的脱敏观察/回放数据。
"""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

SCHEMA = "eval-pack/1"
TOOL_VERSION = "1.0"
LAYERS = ("design", "observation", "replay", "live_interaction", "new_requirement")
FORBIDDEN = ("hidden_answers", "golden-seeds", "answers")


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prepare(layer, task_dir, out_dir, sample_id=None):
    if layer not in LAYERS:
        raise ValueError(f"未知评测层：{layer}（允许 {LAYERS}）")
    task = Path(task_dir)
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        raise ValueError("运行目录必须不存在或为空")
    if not task.is_dir():
        raise ValueError(f"题目目录不存在：{task}")
    if task.resolve() in out.resolve().parents or task.resolve() == out.resolve():
        raise ValueError('运行目录必须独立于题目目录')
    checked = []
    files = []
    for path in sorted(task.rglob("*")):
        if not path.is_file():
            continue
        low = path.name.lower()
        if any(tok in low for tok in FORBIDDEN):
            raise ValueError(f"题目目录含答案文件：{path.name}")
        if path.suffix.lower() not in {".md", ".txt", ".json", ".csv", ".jsonl", ".html"}:
            continue
        rel = path.relative_to(task)
        text = path.read_text(encoding='utf-8-sig')
        if low.endswith('.json'):
            text = json.dumps(json.loads(text), ensure_ascii=False)
        elif low.endswith('.jsonl'):
            text = json.dumps([json.loads(s) for s in text.splitlines() if s.strip()], ensure_ascii=False)
        markers = FORBIDDEN + ('legit_near_misses','match_any','match_all','gold-')
        if (not path.resolve().is_relative_to(task.resolve()) or rel.as_posix().lower() == 'eval-manifest.json'
                or any(m in (rel.as_posix() + '\n' + text).lower() for m in markers)):
            raise ValueError(f'题面需隔离复核：{rel}')
        if text.strip():
            checked.append((path, rel))
    if not checked:
        raise ValueError('缺少题面')
    out.mkdir(parents=True, exist_ok=True)
    for path, rel in checked:
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
        files.append({"path": str(rel).replace("\\", "/"), "sha256": _sha(dest)})
    manifest = {"schema": SCHEMA, "tool_version": TOOL_VERSION, "layer": layer,
                "sample_id": sample_id, "files": files, "answer_included": False,
                "protocol": {"design": "仅需求原文与必要背景，不看人工答案", "observation": "脱敏观察与判据",
                             "replay": "脱敏用例/执行记录/阻塞状态", "live_interaction": "隔离环境与授权",
                             "new_requirement": "新需求与必要业务资料，与人工结果独立对照"}[layer],
                "limits": "只确认题目目录不含答案；隔离性仍需评分前独立检查，不能由本工具证明能力提升。"}
    (out / "eval-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description="分层盲测题目包准备（隔离答案，不替执行）")
    ap.add_argument("--layer", required=True)
    ap.add_argument("--task-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample-id", default=None)
    args = ap.parse_args(argv)
    try:
        res = prepare(args.layer, args.task_dir, args.out, args.sample_id)
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
