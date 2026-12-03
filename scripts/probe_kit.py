#!/usr/bin/env python3
"""probe_kit.py — 可执行探针包的命令行入口（v4.1 D3）。

用法：
    python scripts/probe_kit.py list
    python scripts/probe_kit.py list --json
    python scripts/probe_kit.py gen --probe P-21
    python scripts/probe_kit.py gen --probe P-21 --field note --json

约定：
- 只读探针（mode=readonly）可以直接执行；写探针（mode=write）只输出载荷与步骤，
  脚本不替调用方执行写操作。
- `gen` 输出的 inputs 就是执行台账里 `actual_inputs` 应填的值。
- 每个探针都关联 `references/probe-playbook.md` 的模板号；无对应模板时显式写「无模板」。
- gen 附带生成链路语义自检（selfcheck 字段）：可执行性 + 攻击意图已实现两类，
  失败留痕披露并以 3 退回，不静默跳过；自检只约束产物质量，不是门禁或停机条件。
- 探针登记表不是探索白名单：库外 ATK 探针照常登记执行，自检不拒绝它们。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from probes import registry  # noqa: E402


def _json_out(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_list(args):
    probes = registry.iter_probes()
    if args.json:
        _json_out({
            "count": len(probes),
            "probes": [{
                "id": item["id"],
                "name": item["name"],
                "category": item["category"],
                "mode": item["mode"],
                "template": item["template"],
                "description": item["description"],
                "payload_set": item["payload_set"],
                "snippet": item["snippet"],
                "defects": item["defects"],
            } for item in probes],
        })
        return 0
    print(f"共 {len(probes)} 个探针（只读 / 写 分级；模板号对应 references/probe-playbook.md）")
    print(f"{'ID':<6} {'类别':<16} {'读写':<9} {'模板':<7} 说明")
    print("-" * 92)
    for item in probes:
        mode = "只读" if item["mode"] == "readonly" else "写"
        print(f"{item['id']:<6} {item['category']:<16} {mode:<9} {item['template']:<7} {item['name']}")
        print(f"{'':<6} {item['description']}")
    return 0


def _merge_args(target, patch):
    """把一组嵌套参数合并进 target；同键 dict 深合并，标量后者覆盖前者。"""
    for key, value in patch.items():
        if key in target and isinstance(target[key], dict) and isinstance(value, dict):
            _merge_args(target[key], value)
        else:
            target[key] = value


def _execute_args(inputs):
    """把登记的 inputs 展开成片段可执行的对象参数。

    片段读的是 args 对象（args.url / args.times / args.body.name），
    不是 [{field, value}] 数组——直接注入数组只会得到 undefined。
    field 按 "." 拆分嵌套（P-31 的 body.name → {body: {name: …}}）。
    file 型载荷无法变成注入参数，单独列出提醒，不静默丢弃。

    返回 (merged, groups, skipped)：
    - merged：全部非 file 样本合并成的单一对象（同字段多样本时后者覆盖前者，
      只作兼容参考，不再假装它代表全部样本）；
    - groups：每个非 file 输入条目各生成一组参数——同字段多样本（P-21 的
      21 字符/20 字符对照）不再互相覆盖，每个样本都可独立注入；
    - skipped：无法转换的字段清单（file 型 / 未命名字段）。
    """
    merged = {}
    groups = []
    skipped = []
    for index, item in enumerate(inputs or []):
        field = str(item.get("field") or "").strip()
        if not field or "file" in item:
            skipped.append(field or "(未命名字段)")
            continue
        args = {}
        keys = field.split(".")
        node = args
        for key in keys[:-1]:
            child = node.get(key)
            if not isinstance(child, dict):
                child = {}
                node[key] = child
            node = child
        node[keys[-1]] = item.get("value")
        groups.append({"index": index, "field": field, "args": args})
        _merge_args(merged, args)
    return merged, groups, skipped


# ---------------------------------------------------------------- 生成链路语义自检
# 两类检查（Ephyra verify/check.rs 的对应物，作用在生成链路而非执行结果）：
#   (a) 工具可执行性：参数映射完整、样本不丢失、文件描述完整、次数/时长为有限值；
#   (b) 攻击意图已实现：上界/下界/越权/非法迁移/唯一性约束的攻击材料确实被构造，
#       而不是登记了意图却只生成普通值。
# 边界（红线，勿越）：
#   - 自检只作用于 gen 的产物质量：失败留痕（selfcheck 字段）+ stderr 披露 +
#     以非零码退回，绝不静默跳过；但它不是门禁也不是停机条件——执行与判定层
#     （exploration_runner / adversarial_gate / adjudicate）不看它。
#   - 不得过滤业务非法或负向输入：那是攻击材料本身，可执行性只查"能否交给
#     片段执行"，不查"值是否合法"。
#   - 探针登记表不是探索白名单：库外 ATK 探针照常登记执行，自检不拒绝它们。

FINITE_NUMBER_FIELDS = ("times", "poll_seconds", "cancel_delay_ms", "delay_ms",
                        "delay_seconds", "timeout", "timeout_ms", "limit")
ACTOR_FIELDS = ("role", "by", "owner_id", "user_id", "actor", "tenant_id")
STATE_FIELDS = ("from", "to", "status", "state")


def _selfcheck_executability(probe, inputs, groups, skipped):
    """可执行性检查：返回问题列表 [{check, detail}]。"""
    issues = []
    material = [i for i in inputs or [] if isinstance(i, dict)]
    if not material:
        # 只读探针多数由步骤/片段承载（如 P-01 注入 request_recorder 无需参数），
        # 不强制有材料；写探针没有攻击材料则片段与台账都拿不到实际输入。
        if probe.get("mode") == "write":
            issues.append({"kind": "executability", "check": "material_present",
                           "detail": "写探针无 inputs 且无 payload_set，拿不到任何攻击材料"})
        return issues
    fields = [str(i.get("field") or "").strip() for i in material]
    unnamed = [f for f in fields if not f]
    if unnamed:
        issues.append({"kind": "executability", "check": "field_mapping",
                       "detail": f"{len(unnamed)} 个输入条目缺 field 名，无法映射到参数"})
    # 样本数量不丢失：非 file 条目数 == 生成组数（file 条目走 skipped 披露）。
    file_count = sum(1 for i in material if "file" in i)
    convertible = len(material) - file_count - len(unnamed)
    if convertible != len(groups):
        issues.append({"kind": "executability", "check": "sample_count_preserved",
                       "detail": f"可转换样本 {convertible} 个，仅生成 {len(groups)} 组参数，存在覆盖丢失"})
    # 文件描述完整：能据此构造出文件——filename + size_bytes + 内容来源
    # （content_hex 或 fill_byte，二者有其一即可）；mime 只是伪装字段，可缺省。
    for i in material:
        if "file" not in i:
            continue
        desc = i.get("file") or {}
        missing = [k for k in ("filename", "size_bytes") if desc.get(k) is None]
        if desc.get("content_hex") is None and desc.get("fill_byte") is None:
            missing.append("content_hex/fill_byte")
        if missing:
            issues.append({"kind": "executability", "check": "file_description_complete",
                           "detail": f"file 条目缺 {missing}（field={i.get('field')}）"})
    # 次数/时长只查「能否交给片段执行」：非数值、nan/inf 无法作为有限参数使用，
    # 会让片段空转或永不超时。0 与负数是合法输入（下界/边界攻击材料），**不拦**——
    # 拦它们等于把业务非法输入当生成缺陷过滤，违背「可执行性不查值是否合法」。
    for group in groups:
        def _walk(node):
            for key, value in node.items():
                if isinstance(value, dict):
                    _walk(value)
                elif key in FINITE_NUMBER_FIELDS:
                    if not isinstance(value, (int, float)) or isinstance(value, bool):
                        issues.append({"kind": "executability", "check": "finite_number",
                                       "detail": f"{group['field']}.{key}={value!r} 不是数值类型"})
                    elif value != value or value in (float("inf"), float("-inf")):
                        issues.append({"kind": "executability", "check": "finite_number",
                                       "detail": f"{group['field']}.{key}={value!r} 非有限值"})
        _walk(group["args"])
    return issues


def _selfcheck_intent(probe, inputs):
    """攻击意图已实现检查：返回 (issues, mode)。

    mode=material_verified 表示按载荷材料机械核验；mode=steps_carried 表示
    该探针攻击意图由步骤承载（无载荷材料），如实披露而非放行。
    """
    desc = probe.get("description") or ""
    material = [i for i in inputs or [] if isinstance(i, dict)]
    if probe.get("mode") != "write" or not material:
        return [], "steps_carried"

    values_by_field = {}
    file_material = False
    for item in material:
        if "file" in item:
            file_material = True
            continue
        field = str(item.get("field") or "").strip()
        values_by_field.setdefault(field, []).append(item.get("value"))
    issues = []

    def _strings():
        return [v for values in values_by_field.values() for v in values
                if isinstance(v, str) and v]

    # 下界：必须真的构造负向样本。
    if "下界" in desc:
        negatives = [v for values in values_by_field.values() for v in values
                     if isinstance(v, (int, float)) and not isinstance(v, bool) and v < 0]
        if not negatives:
            issues.append({"kind": "intent", "check": "negative_materialized",
                           "detail": "声明下界攻击但未构造负值样本"})
    # 上界/上限/超长/超限：必须构造超出对照或声明限值的样本。
    if any(word in desc for word in ("上界", "上限", "超长", "超限")):
        if file_material:
            # 文件探针引用单个集（如 file.zero_byte），超限样本在同库其它集且由
            # 步骤引用——核验整个文件载荷库而非仅当前集。
            oversize = any(
                isinstance(s.get("size_bytes"), (int, float)) and s["size_bytes"] > 1024
                for payload in registry.PAYLOADS.values()
                if payload.get("category") == "file"
                for s in payload.get("sets", []))
            if not oversize:
                issues.append({"kind": "intent", "check": "over_limit_materialized",
                               "detail": "声明超限文件攻击但文件载荷库不含超限样本"})
        else:
            strings = _strings()
            limits = [int(n) for n in re.findall(r"(\d+)\s*(?:字符|字)", desc)]
            realized = (len(strings) >= 2 and max(len(s) for s in strings)
                        > min(len(s) for s in strings))
            # strings 为空时不得调 max()：写探针的材料可能全是数值/文件（无字符串），
            # 此时"上界未构造"照常报出，但不能让自检自己崩溃。
            if not realized and strings and limits:
                realized = max(len(s) for s in strings) >= max(limits)
            if not realized:
                issues.append({"kind": "intent", "check": "over_limit_materialized",
                               "detail": "声明上界攻击但样本无超出对照/声明限值的构造"})
    # 越权：必须构造非默认主体的操作材料。
    if probe.get("category") == "permission":
        actor = [f for f in values_by_field if str(f) in ACTOR_FIELDS
                 and any(v not in ("", None) for v in values_by_field[f])]
        if not actor:
            issues.append({"kind": "intent", "check": "actor_materialized",
                           "detail": "越权探针未构造 role/by/owner 等主体字段材料"})
    # 非法迁移：必须构造 from/to/status 的迁移对材料。
    if "迁移" in desc or "置为" in desc:
        state_pairs = {f: values_by_field[f] for f in STATE_FIELDS if f in values_by_field}
        if len(state_pairs) < 2:
            issues.append({"kind": "intent", "check": "transition_materialized",
                           "detail": "状态迁移探针未构造 from/to/status 迁移对材料"})
    # 唯一性：必须构造重复样本。
    if "唯一" in desc or "同名" in desc:
        dup = any(len(values) >= 2 and len(set(map(str, values))) == 1
                  for values in values_by_field.values())
        if not dup:
            issues.append({"kind": "intent", "check": "duplicate_materialized",
                           "detail": "唯一性探针未构造重复提交材料"})
    return issues, "material_verified"


def semantic_selfcheck(probe, inputs, groups, skipped):
    """生成链路语义自检入口：合并两类检查，返回 {ok, issues, intent_mode}。"""
    issues = _selfcheck_executability(probe, inputs, groups, skipped)
    intent_issues, intent_mode = _selfcheck_intent(probe, inputs)
    issues.extend(intent_issues)
    return {"ok": not issues, "issues": issues, "intent_mode": intent_mode}


def cmd_gen(args):
    probe = registry.by_id(args.probe)
    if probe is None:
        print(f"未知探针：{args.probe}（用 list 查看可用 ID）", file=sys.stderr)
        return 2
    inputs = registry.probe_inputs(probe, field_override=args.field)
    payload = {
        "probe": probe["id"],
        "name": probe["name"],
        "category": probe["category"],
        "mode": probe["mode"],
        "template": probe["template"],
        "field": args.field or probe["field"],
        "inputs": inputs,
        "steps": probe["steps"],
        "snippet": probe["snippet"],
        "note": ("写探针：仅生成载荷与步骤，须取得写授权后由智能体执行。"
                 if probe["mode"] == "write" else
                 "只读探针：可直接执行，结果可批量落台账。"),
    }
    # 执行参数对所有探针统一输出：片段探针直接可注入；载荷型探针拿到空对象
    # 与被跳过的字段清单（file 型载荷无法变成注入参数，显式列出而非静默丢弃）。
    exec_args, arg_groups, skipped_fields = _execute_args(inputs)
    payload["execute_args"] = exec_args
    if skipped_fields:
        payload["execute_args_skipped_fields"] = skipped_fields
    # 同字段多样本时 merged 对象只保留最后一条——此时把逐条样本组与被覆盖字段
    # 显式披露出来，保证每个样本（如 P-21 的 21/20 字符对照）都可独立注入。
    # 字段互不重复的多条目（P-31 的 url+body.name）merged 即完整，不加包装。
    collapsed = sorted({g["field"] for g in arg_groups
                        if sum(1 for x in arg_groups if x["field"] == g["field"]) > 1})
    if collapsed:
        payload["execute_args_groups"] = arg_groups
        payload["execute_args_collapsed_fields"] = collapsed
    # 生成链路语义自检：可执行性 + 攻击意图已实现。失败留痕、披露并以 3 退回，
    # 不静默跳过；自检不参与门禁与停机判定。自检自身异常同样留痕退回（exit 3），
    # 绝不让 gen 因自检内部错误崩溃——崩溃会让产物与问题清单一起丢失。
    try:
        selfcheck = semantic_selfcheck(probe, inputs, arg_groups, skipped_fields)
    except Exception as exc:  # noqa: BLE001 —— 兜底只为留痕退回，不吞掉退出口径
        selfcheck = {"ok": False, "intent_mode": "unknown",
                     "issues": [{"kind": "selfcheck_error", "check": "internal",
                                 "detail": f"{type(exc).__name__}: {exc}"}]}
    payload["selfcheck"] = selfcheck
    if probe["snippet"]:
        payload["snippet_source"] = str(registry.SNIPPET_DIR / probe["snippet"])
        payload["inject_hint"] = (
            "读取 snippet_source 后，按 (片段函数)(execute_args_json) 注入；"
            "execute_args_json 即上方 execute_args 的 JSON 对象。"
            "inputs 数组只作台账 actual_inputs 登记，片段读的是对象参数，"
            "直接注入数组会拿到 undefined")
        if collapsed:
            payload["inject_hint"] += (
                f"；字段 {collapsed} 有多个样本，execute_args 只含最后一条，"
                "逐样本注入请用 execute_args_groups")
    if probe["payload_set"]:
        payload["payload_set"] = probe["payload_set"]
        payload["payload_set_meta"] = {
            key: value for key, value in registry.get_payload_set(probe["payload_set"]).items()
            if key != "values"
        }
    _json_out(payload)
    if not selfcheck["ok"]:
        for issue in selfcheck["issues"]:
            print(f"生成链路自检未通过 [{issue['kind']}/{issue['check']}]：{issue['detail']}",
                  file=sys.stderr)
        print(f"共 {len(selfcheck['issues'])} 项自检问题，产物已输出留痕但按失败退回（exit 3）",
              file=sys.stderr)
        return 3
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="可执行探针包：列出探针、生成实际输入")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="列出全部探针")
    p_list.add_argument("--json", action="store_true", default=None, help="机器可读输出")
    p_list.set_defaults(func=cmd_list)

    p_gen = sub.add_parser("gen", help="生成指定探针的实际输入")
    p_gen.add_argument("--probe", required=True, help="探针 ID，如 P-21")
    p_gen.add_argument("--field", help="覆盖载荷字段名")
    p_gen.add_argument("--json", action="store_true", default=None,
                       help="机器可读输出（gen 始终输出 JSON）")
    p_gen.set_defaults(func=cmd_gen)

    raw = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(raw)
    # 顶层 --json 对子命令同样生效（argparse 的父级值不会自动下发）。
    if getattr(args, "json", None) is None:
        args.json = "--json" in raw
    errors = registry.validate()
    if errors:
        for error in errors:
            print(f"探针登记表错误：{error}", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
