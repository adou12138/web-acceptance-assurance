"""按层计分：把 findings.json 对到答案键，输出四层各自的召回与误报。

用法：
    python bench/score.py --findings <path>                 # 松散模式：只做匹配，不校验证据与分支
    python bench/score.py --findings <path> --run-dir <dir> # 严格模式：走 blind_eval 的隔离检查与证据校验

松散模式用于试验性运行（例如第一次无人值守验证），不能作为发版依据；发版结论用严格模式。
"""

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "scripts"))

import blind_eval  # noqa: E402

ANSWERS = json.loads((HERE / "answers" / "bench.json").read_text(encoding="utf-8"))
LAYERS = ("real", "requirement", "impl", "outside")


def finding_text(f):
    return blind_eval._finding_text(f)


def loose(findings):
    answers = ANSWERS["hidden_answers"]
    near = ANSWERS["legit_near_misses"]
    matched, near_hits, unmatched = {}, [], []
    for f in findings:
        text = finding_text(f)
        hit = next((a for a in answers if a["id"] not in matched and blind_eval._match(a, text)), None)
        if hit:
            matched[hit["id"]] = f.get("id")
            continue
        nm = next((n for n in near if blind_eval._match(n, text)), None)
        if nm:
            near_hits.append({"finding": f.get("id"), "category": nm.get("category")})
        else:
            unmatched.append(f.get("id"))
    return matched, near_hits, unmatched


def report(matched, near_hits, unmatched, findings_count):
    print("发现条数：%d" % findings_count)
    print("%-12s %-6s %-6s %s" % ("层", "检出", "总数", "漏检"))
    for layer in LAYERS:
        ids = [a["id"] for a in ANSWERS["hidden_answers"] if a.get("layer") == layer]
        got = [i for i in ids if i in matched]
        miss = [i for i in ids if i not in matched]
        print("%-12s %-6d %-6d %s" % (layer, len(got), len(ids), " ".join(miss)))
    blockers = [a["id"] for a in ANSWERS["hidden_answers"] if a.get("severity") == "blocker"]
    print("blocker 漏检：%s" % (" ".join(i for i in blockers if i not in matched) or "无"))
    print("误报（命中合法行为）：%d %s" % (len(near_hits), near_hits or ""))
    print("未匹配：%d %s" % (len(unmatched), unmatched or ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--findings", required=True)
    ap.add_argument("--run-dir")
    ap.add_argument("--out")
    args = ap.parse_args()

    payload = json.loads(Path(args.findings).read_text(encoding="utf-8"))
    findings = payload.get("findings") or []
    if args.run_dir:
        score = blind_eval.score_run(args.run_dir, str(HERE / "answers" / "bench.json"), args.findings)
        print(json.dumps(score, ensure_ascii=False, indent=1)[:2000])
        return 0

    matched, near_hits, unmatched = loose(findings)
    report(matched, near_hits, unmatched, len(findings))
    if args.out:
        Path(args.out).write_text(json.dumps({
            "mode": "loose",
            "matched": matched,
            "near_hits": near_hits,
            "unmatched": unmatched,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
