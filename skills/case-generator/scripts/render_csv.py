#!/usr/bin/env python3
"""render_csv.py — 用例 CSV 渲染（从 cases JSON 派生，只渲染不判定）。

视角映射直接复用专家包 scripts/exploration_state.py 的 VIEWS，避免与执行期门禁漂移；
列头与顺序复用 policy.json views.columns，与 19 列 Excel 逐字一致。

默认合并输出 <outdir>/测试用例_<task-id>.csv 单文件（utf-8-sig）：每个用例一行，
新增首列「视角」列出其命中的视角名（多视角用「/」连接），跨视角只出现一次。
--split 切回旧行为，输出 <outdir>/测试用例_<task-id>_<视角>.csv 共 5 个文件。

--verify：渲染后读回，核对 BOM、表头、列数与 case_id 集合；不一致退出码 1。
--only P0,P1：只渲染指定优先级（冒烟精选视图）；回读校验以**筛选后集合**为基准，避免按全集比对造成假失败。
默认拒绝覆盖已有文件；--force 显式允许。task_id 限字母数字与 . _ -（作文件名片段）。

退出码：0=成功；1=回读一致性失败；2=用法/输入错误。
"""

import argparse
import csv
import importlib.util
import json
import re
import sys
from pathlib import Path


class UsageError(Exception):
    """用法或输入不合法（退出码 2）。"""


class VerifyError(Exception):
    """渲染后回读校验不一致（退出码 1）。"""


TASK_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

SCRIPTS = Path(__file__).resolve().parent
SKILL_DIR = SCRIPTS.parent
PACKAGE_ROOT = SCRIPTS.parents[2]
DEFAULT_POLICY = SKILL_DIR / "config" / "policy.json"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from render_xlsx import load, row_for  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("exploration_state", PACKAGE_ROOT / "scripts" / "exploration_state.py")
es = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(es)


def select(cases, attributes, only=None):
    picked = [tc for tc in cases.get("testcases", []) if set(tc.get("attributes") or []) & set(attributes)]
    if only:
        picked = [tc for tc in picked if str(tc.get("priority", "")) in only]
    return picked


def verify_view(path, columns, expected):
    """回读单个视图：BOM、表头、列数、case_id 列存在与 id 集合五项校验。"""
    path = Path(path)
    if not path.read_bytes().startswith(b"\xef\xbb\xbf"):
        raise VerifyError(f"{path.name}: 缺少 utf-8-sig BOM")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    headers = [c["header"] for c in columns]
    if not rows or rows[0] != headers or any(len(r) != len(headers) for r in rows[1:]):
        raise VerifyError(f"{path.name}: 表头或列数不一致")
    id_columns = [i for i, c in enumerate(columns) if c["field"] == "case_id"]
    if not id_columns:
        raise VerifyError(f"{path.name}: 列契约缺少 case_id 字段，无法回读校验")
    id_index = id_columns[0]
    actual = {r[id_index] for r in rows[1:]}
    if actual != expected:
        raise VerifyError(f"{path.name}: case_id 集合不一致（回读 {len(actual)} / 预期 {len(expected)}）")


def totals(cases, only=None):
    """视图行数与去重用例数分开统计：同一用例跨视角只计一次。"""
    rows = 0
    unique = set()
    for attributes in es.VIEWS.values():
        picked = select(cases, attributes, only)
        rows += len(picked)
        unique |= {str(tc.get("id", "")) for tc in picked}
    return {"view_rows": rows, "unique_cases": len(unique)}


def views_for(tc):
    """返回用例命中的视角名列表，顺序与 es.VIEWS 声明一致；无归属返回空列表。"""
    attrs = set(tc.get("attributes") or [])
    return [view for view, needed in es.VIEWS.items() if attrs & set(needed)]


def render_combined(cases, task_id, outdir, columns, force=False, verify=False, only=None):
    """合并渲染：每个用例一行，首列「视角」列出其归属，跨视角去重只写一次。"""
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise UsageError(f"task_id 仅允许字母数字与 . _ -（最长 64 位）：{task_id!r}")
    outdir = Path(outdir)
    if not outdir.parent.is_dir():
        raise ValueError("输出目录的父目录必须已存在")
    outdir.mkdir(exist_ok=True)
    path = outdir / f"测试用例_{task_id}.csv"
    if path.exists() and not force:
        raise FileExistsError(f"拒绝覆盖已有视图：{path}（如确认重渲染请加 --force）")

    picked = [tc for tc in cases.get("testcases", [])
              if views_for(tc) and (not only or str(tc.get("priority", "")) in only)]
    headings = ["视角"] + [c["header"] for c in columns]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headings)
        for tc in picked:
            writer.writerow(["/".join(views_for(tc))] + row_for(tc, columns))
    if verify:
        verify_combined(path, columns, {str(tc.get("id", "")) for tc in picked})
    return {"path": str(path), "count": len(picked)}


def verify_combined(path, columns, expected):
    """回读合并视图：在 19 列契约前多验首列「视角」非空，其余与 verify_view 同口径。"""
    path = Path(path)
    if not path.read_bytes().startswith(b"\xef\xbb\xbf"):
        raise VerifyError(f"{path.name}: 缺少 utf-8-sig BOM")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    headings = ["视角"] + [c["header"] for c in columns]
    if not rows or rows[0] != headings or any(len(r) != len(headings) for r in rows[1:]):
        raise VerifyError(f"{path.name}: 表头或列数不一致")
    if any(not r[0].strip() for r in rows[1:]):
        raise VerifyError(f"{path.name}: 存在「视角」为空的行")
    id_columns = [i for i, c in enumerate(columns) if c["field"] == "case_id"]
    if not id_columns:
        raise VerifyError(f"{path.name}: 列契约缺少 case_id 字段，无法回读校验")
    id_index = id_columns[0] + 1  # 合并视图首列是「视角」，列契约整体右移一位
    actual = {r[id_index] for r in rows[1:]}
    if actual != expected:
        raise VerifyError(f"{path.name}: case_id 集合不一致（回读 {len(actual)} / 预期 {len(expected)}）")


def render(cases, task_id, outdir, columns, force=False, verify=False, only=None, split=False):
    """兼容入口：split=False（默认）产合并单视图，split=True 产旧五视角。"""
    if split:
        return render_split(cases, task_id, outdir, columns, force, verify, only)
    info = render_combined(cases, task_id, outdir, columns, force, verify, only)
    return {"combined": info}


def render_split(cases, task_id, outdir, columns, force=False, verify=False, only=None):
    """旧行为：按视角输出 5 份 CSV，由 --split 显式触发。"""
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise UsageError(f"task_id 仅允许字母数字与 . _ -（最长 64 位）：{task_id!r}")
    outdir = Path(outdir)
    if not outdir.parent.is_dir():
        raise ValueError("输出目录的父目录必须已存在")
    outdir.mkdir(exist_ok=True)
    headings = [c["header"] for c in columns]
    result = {}
    for view, attributes in es.VIEWS.items():
        path = outdir / f"测试用例_{task_id}_{view}.csv"
        if path.exists() and not force:
            raise FileExistsError(f"拒绝覆盖已有视图：{path}（如确认重渲染请加 --force）")
        selected = select(cases, attributes, only)
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(headings)
            for tc in selected:
                writer.writerow(row_for(tc, columns))
        expected = {str(tc.get("id", "")) for tc in selected}
        if verify:
            verify_view(path, columns, expected)
        result[view] = {"path": str(path), "count": len(selected)}
    return result


def main():
    ap = argparse.ArgumentParser(description="从 cases JSON 渲染五视角 CSV")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--out", required=True, dest="outdir", help="输出目录")
    ap.add_argument("--task-id", default="task")
    ap.add_argument("--policy", default=str(DEFAULT_POLICY))
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--force", action="store_true", help="允许覆盖同名视图")
    ap.add_argument("--only", help="只渲染指定优先级（逗号分隔，如 P0,P1）；回读校验以筛选后集合为基准")
    ap.add_argument("--split", action="store_true",
                    help="切回旧行为：输出 5 份单视角 CSV；默认输出带「视角」列的合并单文件")
    args = ap.parse_args()
    try:
        cases = load(args.cases)
        policy = load(args.policy)
        columns = policy.get("views", {}).get("columns", [])
        if len(columns) != 19:
            raise UsageError(f"policy.views.columns 应为 19 列，当前 {len(columns)}")
        only = {p.strip().upper() for p in (args.only or "").split(",") if p.strip()} or None
        if only:
            unknown = sorted(only - {"P0", "P1", "P2"})
            if unknown:
                raise UsageError(f"--only 只接受 P0/P1/P2，收到 {unknown}")
        result = render(cases, args.task_id, args.outdir, columns, args.force, args.verify,
                        only, split=args.split)
    except VerifyError as exc:
        print(f"回读校验失败：{exc}", file=sys.stderr)
        sys.exit(1)
    except (UsageError, ValueError, OSError) as exc:
        print(f"渲染失败：{exc}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps({"views": result, "mode": "split" if args.split else "combined",
                      "only": sorted(only) if only else [], **totals(cases, only)},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
