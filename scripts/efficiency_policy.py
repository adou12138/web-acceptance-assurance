#!/usr/bin/env python3
"""降本增效优化的统一轻量开关策略（只读解析，不执行任何优化动作）。

约定每个优化有逻辑名称、默认状态、风险等级与关闭后的回退行为；配置来源复用
执行上下文已有的 `feature_flags`（见 execution_ledger._context），不新建
配置文件。显式 `false` 可关闭任一优化；高风险优化默认关闭，需在 context/调用参数
中显式启用后才能改变调度、裁剪或复用行为。

独立性保证：关闭某一个优化只改变该优化的调用方分支，不影响其它优化的解析结果。

用法：
    python scripts/efficiency_policy.py --flags '{"adaptive_scheduling": true}'
    python scripts/efficiency_policy.py --flags flags.json --out policy.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCHEMA = "efficiency-policy/1"
TOOL_VERSION = "1.0"

# 默认开启的只影响“避免重复/可叠加标注”的低风险优化；会改变调度顺序、裁剪或
# 复用条件的优化默认关闭，必须显式开启，避免未经真实质量验证就成为默认行为。
OPTIMIZATIONS = {
    "incremental_context": {
        "default": True, "risk": "medium",
        "fallback": "每次重新全文读取参考资料并重新汇总上下文",
        "effect": "同一任务内已可靠读取且未变化的资料不重复全文读取，保留原文定位",
    },
    "compact_output": {
        "default": True, "risk": "low",
        "fallback": "输出完整 JSON 给模型消费",
        "effect": "高频脚本提供摘要视图（计数、重要异常编号、证据引用），完整结果仍可读取",
    },
    "delta_observation": {
        "default": True, "risk": "medium",
        "fallback": "回传完整页面观察与完整覆盖统计",
        "effect": "只向模型回传增量变化与截断披露，原始观察与证据继续保存",
    },
    "deterministic_batch": {
        "default": False, "risk": "high",
        "fallback": "逐步执行并逐次由模型确认下一步",
        "effect": "已知稳定步骤按批执行，遇异常立即中断并保留未执行项",
    },
    "verified_state_reuse": {
        "default": True, "risk": "medium",
        "fallback": "每次重新准备并核对测试数据",
        "effect": "满足证据与范围条件的隔离测试数据可复用，状态变化即失效",
    },
    "parameterized_design": {
        "default": True, "risk": "low",
        "fallback": "逐条展开书写独立正式用例",
        "effect": "相同意图的变体用参数化表达，再由程序展开为独立编号的正式用例",
    },
    "adaptive_scheduling": {
        "default": False, "risk": "high",
        "fallback": "保持既有风险/异常跟进/指纹新颖度顺序",
        "effect": "在业务价值相近时按页面/对象复用与等待成本调整顺序，且不牺牲必测责任",
    },
    "adaptive_exploration": {
        "default": False, "risk": "high",
        "fallback": "沿用既有队列与连续零增量停机",
        "effect": "低收益方向优先切换而不是直接结束，并保留未决事项披露",
    },
    "incremental_validation": {
        "default": True, "risk": "medium",
        "fallback": "每次完整重新校验",
        "effect": "输入、依赖、校验器版本、规则与契约都未变时复用确定性结构校验结果",
    },
}


def resolve(flags=None):
    """把 feature_flags 解析成每个优化的启用状态与回退行为；不修改入参。"""
    flags = flags if isinstance(flags, dict) else {}
    enabled, disabled, ignored = {}, [], []
    for name, spec in OPTIMIZATIONS.items():
        value = flags.get(name, spec["default"])
        if not isinstance(value, bool):
            raise ValueError(f"feature_flags.{name} 必须是布尔值：{value!r}")
        enabled[name] = value
        if not value:
            disabled.append(name)
    for name in flags:
        if name not in OPTIMIZATIONS:
            ignored.append(str(name))
    return {
        "schema": SCHEMA, "tool_version": TOOL_VERSION,
        "enabled": enabled, "disabled": sorted(disabled),
        "ignored_flags": sorted(ignored),
        "fallbacks": {name: OPTIMIZATIONS[name]["fallback"] for name in disabled},
        "risk": {name: spec["risk"] for name, spec in OPTIMIZATIONS.items()},
        "source": "execution context.feature_flags（复用既有配置，不新建开关文件）",
        "note": "关闭单个优化只回退该优化自身行为；不得因关闭一个优化而停用其他能力。",
    }


def is_enabled(flags, name):
    if name not in OPTIMIZATIONS:
        raise ValueError(f"未知优化名称：{name}（允许 {sorted(OPTIMIZATIONS)}）")
    value = (flags or {}).get(name, OPTIMIZATIONS[name]["default"]) if isinstance(flags, dict) else OPTIMIZATIONS[name]["default"]
    if not isinstance(value, bool):
        raise ValueError(f"feature_flags.{name} 必须是布尔值：{value!r}")
    return value


def apply(flags, name, fn, *args, **kwargs):
    """统一调用形状：启用时执行 fn，关闭时返回回退结果而不执行；便于定位与回退。"""
    if not callable(fn):
        raise ValueError("apply(fn) 必须可调用")
    if is_enabled(flags, name):
        return {"enabled": True, "result": fn(*args, **kwargs), "fallback": None}
    return {"enabled": False, "result": None, "fallback": OPTIMIZATIONS[name]["fallback"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="解析降本增效优化的统一开关状态")
    ap.add_argument("--flags", help="feature_flags JSON 字符串或 JSON 文件路径")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        flags = None
        if args.flags:
            path = Path(args.flags)
            flags = (json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file()
                     else json.loads(args.flags))
        res = resolve(flags)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
