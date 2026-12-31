#!/usr/bin/env python3
"""批次编排器（D2）：只编排，不执行。

不自动浏览、不点击、不代判 PASS/FAIL、不生成缺陷、不重放未知写入；浏览器动作
仍由 Agent 在已选通道做。输入 exploration.json + runtime-capabilities.json
（+ runtime-manifest.json），输出 batch-plan.json（schema: batch-plan/1）与
预算账本 budget-consumption.json（schema: budget-consumption/1）。

- ready_queue 全部来自 exploration_state.summarize()["ready"]（唯一事实源），
  **不另建排序**；capabilities 页面交互通道均 missing 时整批转
  blocked_with_recovery（保留 recovery 原文，不借此免压档）。
- 自动续批（X-02）走 amendment_class.classify() + is_blocking() 双层凭据校验，
  仅 readonly_lead 且凭据合格且未超预算才 auto；**不触碰 checkpoint/resume
  的 approval**（人工放行不变）。
- writeback_commands[] 是**发射**给 Agent 逐条执行的命令模板（P3 显式口径）：
  脚本不自行调用 execution_ledger、不代写证据与结论。
- honest_exits（X-13）只登记「条目上已填齐 acknowledged_unexplored / falsify_action
  的条目 ID + 未填清单」——两字段由 Agent 填，脚本不代写。

用法：
    python scripts/exploration_runner.py --exploration <exploration.json> \
        --capabilities <runtime-capabilities.json> [--runtime-manifest <m.json>] \
        --out <batch-plan.json> [--budget-ledger <budget-consumption.json>] \
        [--declaration <只读声明.json>] [--batch-size N]
    python scripts/exploration_runner.py record --ledger <budget-consumption.json> \
        --events <工作区>/events.jsonl --batch-id B1 \
        [--write-ops-ledger <写台账.json>] [--runtime-manifest <m.json>] \
        [--declaration <只读声明.json>]
    python scripts/exploration_runner.py loop --exploration <exploration.json> \
        --capabilities <runtime-capabilities.json> --plan <adversarial-plan.json> \
        --events <工作区>/events.jsonl --ledger <budget-consumption.json> \
        --state <loop-state.json> --log <loop-log.jsonl> \
        [--n-zero-rounds 2] [--candidates <本轮候选.json>] [--resume-after-human] \
        [--runtime-manifest <m.json>] [--strategy <策略快照.json>]
    python scripts/exploration_runner.py review-strategy --snapshot <策略快照.json> \
        [--out <review.json>]

record 模式把「一批」的消耗累计进账本：探针数由台账逐条 attack.probes 求和，
时长由 BEGIN→FINISH 时间戳派生，写入次数取写台账条目数。**总量不由人填**；
逐项声明仍是执行方给的（脚本看不到网络），未声明项单列计数，不按 0 冒充。
账本记录 `recorded_through_seq` 水位线：重复调用只累计水位线之后的新 FINISH，
不会把历史批次重复计费。

loop 模式只推进「有界自迭代」的状态机，不执行探针、不改门禁语义：
停机条件为三条收敛条件（队列空 / 连续 N 轮增量归零 / 预算耗尽）加一条安全联锁
（副作用未决）；N 与 plan_hash 在首轮写入 loop-state.json，之后改值即拒绝；
--plan 必填（缺省即关闭自扩边界检查）。每轮追加一行 loop-log.jsonl（增量、新增
case/surf/方法、新增 FAIL、独立 oracle、计划外面、计划外 ADV、队列三态、预算、
停机判定、输入变体重打与变体候选摘要）。第二阶段起每轮自动生成输入变体候选
（variant_leads，有界三重上限）：候选不入队不执行，裁决确认后经人工进入清单或
义务才成为下一轮的新签名执行；实际重打同签名仍按重放处理，增量键不变。
上一轮产物含判定字段时，下一轮必须带 --resume-after-human 才可推进（人工核对
loop-log 的 product_violations）。record 与 loop 都先校验 events 的
digest/seq/previous 哈希链，并把消耗写回账本共用的 recorded_through_seq 水位线。
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import amendment_class as _AMD
import design_fingerprint as _FP
import efficiency_policy as _EFF
import exploration_state as _EXP
import iteration_delta as _DELTA
import parallel_execution as _PAR

SCHEMA = "batch-plan/1"
BUDGET_SCHEMA = "budget-consumption/1"
PAGE_CHANNELS = ("browser_selfhost", "browser_mcp")
DEFAULT_BATCH_SIZE = 10
TOOL_VERSION = "exploration-runner/1.0"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _load(path):
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _history_reports(paths):
    """只读取显式 --history-report；不扫描目录、不推断历史文件。"""
    reports = []
    for path in paths or []:
        value = _load(path)
        if isinstance(value, list):
            reports.extend(value)
        else:
            reports.append(value)
    return reports


BUDGET_KEYS = ("probes", "minutes", "writes")


def _consumed(consumed, key):
    """按预算口径取已消耗量，兼容台账的 *_consumed 键名。

    修复的实测缺陷：main() 传的是 probes_consumed/minutes_consumed/writes_consumed，
    而 read_only_budget 声明的是 probes/minutes/writes；键名对不上时 consumed.get(key)
    恒为 None → 预算拦截静默失效（实测上限 1、累计 999 仍判 auto）。
    """
    for name in (key, key + "_consumed"):
        value = (consumed or {}).get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
    return 0


def _event_seq(event, fallback):
    """事件序号；旧台账无 seq 时按行号兜底，保证水位线仍可前进。"""
    value = (event or {}).get("seq")
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def _undeclared_probes(consumed):
    """未声明 probes 的 FINISH 数（按每条至少 1 次探针计的下限）。"""
    total = 0
    for batch in (consumed or {}).get("batches") or []:
        detail = (batch or {}).get("detail") or {}
        value = detail.get("probes_undeclared_attempts")
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total


def within_budget(manifest, consumed):
    """三口径（探针数/时长/写入次数）任一达上限即 False；无预算声明不拦截。

    上限为 0 表示「不允许发生」：此时已消耗必须为 0 才算未超，不能用 0>=0 把
    「一次都没写」判成超预算——否则只读声明（writes:0）会让自动续批永久失效。
    探针口径把「未声明 probes 的 FINISH」按每条至少 1 次计入下限：否则执行方
    不填 probes，预算永远显示 0，停机条件形同虚设。
    """
    budget = ((manifest or {}).get("read_only_budget") or {})
    undeclared = _undeclared_probes(consumed)
    for key, limit in budget.items():
        if not isinstance(limit, (int, float)) or isinstance(limit, bool):
            continue
        used = _consumed(consumed, key)
        if key == "probes":
            used += undeclared
        if (used > limit) if limit == 0 else (used >= limit):
            return False
    return True


def budget_status(manifest, consumed):
    """预算三口径的可核对状态（供 evaluate_stop 与 loop-log 使用）。"""
    budget = ((manifest or {}).get("read_only_budget") or {})
    undeclared = _undeclared_probes(consumed)
    details, exhausted = {}, False
    for key, limit in budget.items():
        if not isinstance(limit, (int, float)) or isinstance(limit, bool):
            continue
        used = _consumed(consumed, key)
        floor = used + (undeclared if key == "probes" else 0)
        hit = (floor > limit) if limit == 0 else (floor >= limit)
        exhausted = exhausted or hit
        details[key] = {"limit": limit, "used": used, "used_floor": floor,
                        "exhausted": hit}
    return {"declared": bool(budget), "exhausted": exhausted,
            "probes_undeclared_attempts": undeclared, "details": details}


def _ack_state(row):
    """承认项三态：complete（出口成立）/ incomplete（有对象但未达门槛）/ None。

    复用 exploration_state._acknowledged：未声明映射项按 next_action+owner；
    声明了 case_id 的条目还须 accepted_by/accepted_at/consequence/next_review，
    且 accepted_by 不得与 owner 同名（自批不算签署）。
    该要求对所有 case_id 生效，属保守超集，不表示已证明 TC 必选。
    """
    ack = row.get("acknowledged_unexplored")
    if not isinstance(ack, dict):
        return None
    return "complete" if _EXP._acknowledged(row) else "incomplete"


def queue_state(report, capabilities=None):
    """ready 三态：可执行 / 已承认 / 被阻塞；字段不全单列，不当作已收敛。

    承认/阻塞直接从 items 派生，**不读 gate 结论**（gate 只作判定输出，不参与停机）；
    仅读取其中已校验的 view_scope/attribute_rulings 来识别明确的 SKIPPED 豁免。
    BLOCKED 与有 blocked_reason 的 NOT_RUN 都属于未执行阻塞。SKIPPED 默认同样阻塞，
    只有其全部属性均被明确视角范围或 not_applicable 裁定覆盖时才单列豁免。
    提供 capabilities 且页面交互通道均不可用时，ready 计为 blocked_by_capability，
    避免循环空跑两轮才因增量归零停下。
    """
    report = report or {}
    items = report.get("items") or []
    ready = list(report.get("ready") or [])
    gate = report.get("gate") or {}
    view_scope = gate.get("view_scope") or {}
    mandatory = gate.get("mandatory_attributes") or {}
    acknowledged = incomplete = 0
    blocked, skipped_exempt = [], []
    blocked_seen = set()

    def add_blocked(ident):
        if ident not in blocked_seen:
            blocked_seen.add(ident)
            blocked.append(ident)

    def explicitly_exempt(row):
        attrs = set(row.get("attributes") or [])
        if not attrs:
            return False
        for attr in attrs:
            ruled_out = mandatory.get(attr) == "not_applicable"
            scoped_out = any(
                attr in (_EXP.VIEWS.get(view) or set())
                and isinstance(scope, dict) and scope.get("cells") is not None
                and str(scope.get("reason") or "").strip()
                for view, scope in view_scope.items())
            if not (ruled_out or scoped_out):
                return False
        return True

    for row in items:
        state = _ack_state(row)
        if state == "complete" and row.get("status") == "NOT_RUN":
            acknowledged += 1
        elif state == "incomplete":
            incomplete += 1
        status = row.get("status")
        if status == "SKIPPED" and explicitly_exempt(row):
            skipped_exempt.append(row.get("id"))
        elif (status == "BLOCKED" or status == "SKIPPED"
              or (status == "NOT_RUN"
                  and str(row.get("blocked_reason") or "").strip())):
            add_blocked(row.get("id"))
    blocked_by_capability = 0
    if capabilities is not None:
        channels = (capabilities or {}).get("channels") or {}
        page_ok = any((channels.get(name) or {}).get("state") == "available"
                      for name in PAGE_CHANNELS)
        if not page_ok and ready:
            blocked_by_capability = len(ready)
            for ident in ready:
                add_blocked(ident)
            ready = []
    # 动态候选回灌：来自页面观察/线索且已明确处置为 ready 的候选，
    # 与正式探索队列合并；未处置候选不得静默消失，也不得在旧队列为空时直接停机。
    candidate_rows = (report.get("candidates") or report.get("dynamic_candidates") or [])
    from task_pool import check_candidates
    audit = check_candidates(candidate_rows, set(ready) | blocked_seen)
    ready_candidates = [r.get('id') for r in candidate_rows if isinstance(r, dict)
                        and r.get('disposition') == 'ready' and r.get('id') in ready]
    for row in candidate_rows:
        if isinstance(row, dict) and row.get('disposition') in ('blocked','prepare','approval_required','deferred'):
            add_blocked(row.get('id'))
    return {
        "ready": len(ready),
        "ready_ids": ready,
        "ready_candidate_ids": ready_candidates,
        'candidate_problems': audit['problems'],
        'unprocessed_candidates': len(audit['problems']),
        "acknowledged": acknowledged,
        "acknowledged_incomplete": incomplete,
        "blocked": len(blocked),
        "blocked_ids": blocked,
        "blocked_by_capability": blocked_by_capability,
        "skipped_exempt": len(skipped_exempt),
        "skipped_exempt_ids": skipped_exempt,
        "needs_reconcile": len(report.get("needs_reconcile") or []),
    }


def _strategy_signal_codes(strategy):
    """从策略复盘结果取稳定信号代码。

    无快照返回 None；输入不完整（inputs_complete=false）且无信号时也返回 None
    （未核对完整，不能记成已核对无缺口）；完整核对无信号返回 []。
    """
    if not isinstance(strategy, dict):
        return None
    codes = set()
    for signal in strategy.get("signals") or []:
        if isinstance(signal, dict):
            code = signal.get("code")
            if isinstance(code, str) and code.strip():
                codes.add(code.strip())
    if not codes and strategy.get("inputs_complete") is False:
        return None
    return sorted(codes)


def _last_known_strategy_codes(previous_rounds):
    """取历史轮次最近一次已核对策略结果；从未核对返回 []。"""
    for row in reversed(list(previous_rounds or [])):
        if not isinstance(row, dict) or row.get("products_invalid") is True:
            continue
        codes = row.get("strategy_codes")
        if isinstance(codes, list):
            return sorted({str(code).strip() for code in codes
                           if isinstance(code, str) and code.strip()})
    return []


def _strategy_gap_pending(strategy, previous_rounds):
    """历史存在未消除策略缺口，而本轮证据不足以证明已解决时返回待补信号。

    本轮仍检出缺口走缺口分支（由信号连续计数处理）；本轮完整核对且未检出缺口
    视为已解决；未提供快照或输入不完整时不得把「未核对」当成「已解决」。
    """
    pending = _last_known_strategy_codes(previous_rounds)
    if not pending:
        return []
    if isinstance(strategy, dict) and strategy.get("strategy_review_required") is True:
        return []
    if isinstance(strategy, dict) and strategy.get("inputs_complete") is True:
        return []
    return pending


def _strategy_signal_streaks(strategy, increments, n_zero_rounds, previous_rounds=None):
    """按信号代码计算连续未解决轮次（含当前轮）。

    只对连续、有效（非 products_invalid）、零新增执行且同一信号仍存在的轮次计数；
    未知历史（缺 strategy_codes/null）、不同信号、已解决或中间有实际进展时断开。
    """
    codes = _strategy_signal_codes(strategy)
    if not isinstance(strategy, dict) or strategy.get("strategy_review_required") is not True:
        return {}, []
    if not codes:
        return {}, []
    current_zero = bool(increments) and increments[-1] == 0
    streaks = {}
    for code in codes:
        streak = 1 if current_zero else 0
        if streak:
            for prev in reversed(list(previous_rounds or [])):
                if not isinstance(prev, dict):
                    break
                if prev.get("products_invalid") is True:
                    break
                if prev.get("new_executions") != 0:
                    break
                prev_codes = prev.get("strategy_codes")
                if not isinstance(prev_codes, list) or code not in prev_codes:
                    break
                streak += 1
        streaks[code] = streak
    return streaks, codes


def evaluate_stop(queue, increments, n_zero_rounds=2, budget=None,
                  side_effect_pending=None, flags=None, strategy=None,
                  previous_rounds=None):
    """机械停机判定（只读入参，不读清单、不看 gate 结论）。

    优先级：安全联锁（副作用未决）> 预算耗尽 > 队列空 > 连续 N 轮增量归零。
    - queue_empty 的 convergence 只有在「无承认项、无阻塞项、无字段不全项」时为真；
      有承认/阻塞时停机但 convergence=false，避免把诚实登记当成已收敛。
    - increment_zero 停机时 ready 仍可能有剩余，必须把 ready_remaining 写进记录并
      置 convergence=false，避免把「执行方卡住」伪装成「已收敛」。
    """
    if int(n_zero_rounds) < 1:
        raise ValueError("n_zero_rounds 必须 >= 1（N 在循环启动前写死）")
    pending = list(side_effect_pending or [])
    if pending:
        return {"stop": True, "code": "side_effect_pending", "class": "safety",
                "convergence": False, "pending": pending, "status": "risk_paused",
                "reason": "写操作状态未知：先核副作用再继续，不因排序自动重放"}
    budget = budget or {}
    if budget.get("exhausted"):
        return {"stop": True, "code": "budget_exhausted", "class": "convergence",
                "convergence": False, "budget": budget, "status": "budget_limited",
                "reason": "预算三口径任一耗尽；停机记录须写已消耗量+剩余义务+影响"}
    queue = queue or {}
    if queue.get("ready", 0) == 0:
        if queue.get("unprocessed_candidates", 0) > 0:
            return {"stop": False, "code": None, "class": None, "convergence": False,
                    "queue": queue, "zero_rounds": 0, "ready_remaining": 0,
                    "status": "further_review_required",
                    "reason": "仍有新产生但未处置去向的候选，不能按旧队列为空停机"}
        pending_codes = _strategy_gap_pending(strategy, previous_rounds)
        if pending_codes:
            trailing = 0
            for value in reversed(list(increments or [])):
                if value == 0:
                    trailing += 1
                else:
                    break
            bounded = trailing >= int(n_zero_rounds)
            code = "strategy_review_unresolved" if bounded else "strategy_review_required"
            reason = (
                f"历史轮次存在未消除策略缺口（{', '.join(pending_codes)}），"
                + ("连续 " + str(trailing) + " 轮未获完整策略核对且无新增执行："
                   "按未收敛停机交人工复核，补真实快照后再判断，不视为完成"
                   if bounded else
                   "本轮未提供完整策略快照，不能按队列为空视为完成；"
                   "先补真实快照核对缺口是否已消除，不把未核对当作已解决")
            )
            return {"stop": bounded, "code": code, "class": "convergence",
                    "convergence": False, "queue": queue, "strategy": strategy,
                    "strategy_unchecked": True, "zero_rounds": trailing,
                    "checked_signals": None, "unresolved_signals": pending_codes,
                    "status": "further_review_required", "reason": reason}
        if isinstance(strategy, dict) and strategy.get("strategy_review_required") is True:
            streaks, codes = _strategy_signal_streaks(strategy, increments,
                                                      n_zero_rounds, previous_rounds)
            unresolved = sorted(code for code, count in streaks.items()
                                if count >= int(n_zero_rounds))
            max_streak = max(streaks.values()) if streaks else 0
            if unresolved:
                return {"stop": True, "code": "strategy_review_unresolved", "class": "convergence",
                        "convergence": False, "queue": queue, "strategy": strategy,
                        "zero_rounds": max_streak, "checked_signals": codes,
                        "unresolved_signals": unresolved, "status": "further_review_required",
                        "reason": (f"连续 {max_streak} 轮同一策略缺口未消除"
                                   f"（{', '.join(unresolved)}）且无新增执行：按未收敛停机交人工复核，"
                                   "不得按队列为空视为完成；先重新评价策略并改变实际做法，"
                                   "不重复提交同一快照")}
            return {"stop": False, "code": "strategy_review_required", "class": "convergence",
                    "convergence": False, "queue": queue, "strategy": strategy,
                    "zero_rounds": max_streak, "checked_signals": codes,
                    "status": "further_review_required",
                    "reason": ("识别到探索策略缺口信号：先重新评价测试策略（补广度/重点深挖/追查异常），"
                               "不得直接结束；同一缺口连续零新增执行达阈值才按未收敛停机")}
        converged = (queue.get("acknowledged", 0) == 0
                     and queue.get("acknowledged_incomplete", 0) == 0
                     and queue.get("blocked", 0) == 0)
        if converged:
            status = "completed"
            reason = "ready 队列为空"
        elif queue.get("blocked", 0) > 0 and queue.get("acknowledged", 0) == 0 \
                and queue.get("acknowledged_incomplete", 0) == 0:
            status = "externally_blocked"
            reason = ("ready 队列为空，剩余任务均因外部条件阻塞：需外部恢复后重新排队补测，"
                      "不得当作已收敛")
        else:
            status = "further_review_required"
            reason = "ready 队列为空，但仍有承认/阻塞/字段不全项，不得当作已收敛"
        return {"stop": True, "code": "queue_empty", "class": "convergence",
                "convergence": converged, "queue": queue,
                "blocked_ids": list(queue.get("blocked_ids") or []),
                "status": status, "reason": reason}
    trailing = 0
    for value in reversed(list(increments or [])):
        if value == 0:
            trailing += 1
        else:
            break
    if trailing >= int(n_zero_rounds):
        result = {
            "stop": True, "code": "increment_zero", "class": "convergence",
            "convergence": False, "zero_rounds": trailing,
            "ready_remaining": queue.get("ready"),
            "status": "further_review_required",
            "reason": (f"连续 {trailing} 轮新增执行数为 0；"
                       f"ready 仍有 {queue.get('ready')} 项，按未收敛停机；"
                       "先切换探索方向（不是直接结束需求测试），再按剩余义务判断是否再次启动"
                       if _EFF.is_enabled(flags, "adaptive_exploration")
                       else f"连续 {trailing} 轮新增执行数为 0；"
                            f"ready 仍有 {queue.get('ready')} 项，按未收敛停机"),
        }
        if _EFF.is_enabled(flags, "adaptive_exploration"):
            result["switch_directions"] = list(_DELTA.SWITCH_DIRECTIONS)
        else:
            result["fallback"] = "adaptive_exploration 未启用：保持原停机行为，不自动提示切换方向"
        return result
    return {"stop": False, "code": None, "class": None, "convergence": None,
            "zero_rounds": trailing, "ready_remaining": queue.get("ready"), "status": "running"}


STRATEGY_SIGNAL_TEXT = {
    "only_direct_entries": "只测试了需求直接提到的入口",
    "no_planned_exploration": "完全没有计划外探索，或计划外探索尚未实际执行",
    "only_low_cost_done": "只完成简单低成本任务",
    "high_risk_pending": "高风险任务长期未执行",
    "anomaly_untraced": "存在已经观察到但未追查的异常",
}
_DONE_STATUSES = ("done", "PASS", "completed", "passed")


def _is_high_task(task):
    return (task.get("risk") == "high" or task.get("priority") in ("P0", "high", "critical")
            or task.get("mandatory") is True)


def review_strategy(snapshot):
    """E4-02 策略缺口识别：发现五类信号时要求重新评价策略，不得直接结束。

    只读派生：缺输入字段列入 unchecked（未核对），不推断为“没有问题”；
    不代判缺陷或覆盖通过。
    """
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    signals, unchecked = [], []

    def check(label, keys):
        missing = [key for key in keys if key not in snapshot or snapshot.get(key) is None]
        if missing:
            unchecked.append({"signal": label, "missing_fields": missing})
            return False
        return True

    if check("only_direct_entries", ("requirement_entries", "tested_entries")):
        direct = {str(x).strip() for x in snapshot.get("requirement_entries") or [] if str(x).strip()}
        tested = {str(x).strip() for x in snapshot.get("tested_entries") or [] if str(x).strip()}
        if tested and not (tested - direct):
            signals.append({
                "code": "only_direct_entries", "text": STRATEGY_SIGNAL_TEXT["only_direct_entries"],
                "evidence": {"tested_entries": sorted(tested), "direct_entries": sorted(direct),
                             "untested_direct_entries": sorted(direct - tested)}})

    tasks = snapshot.get("planned_tasks")
    if check("planned_tasks", ("planned_tasks",)):
        tasks = [t for t in tasks if isinstance(t, dict)]
        exploration = [t for t in tasks if str(t.get("source") or "") in ("exploration", "lead", "gap_fill")]
        executed_exploration = [t for t in exploration if str(t.get("status") or "") in _DONE_STATUSES]
        if not exploration:
            signals.append({"code": "no_planned_exploration",
                            "text": STRATEGY_SIGNAL_TEXT["no_planned_exploration"],
                            "evidence": {"planned_count": len(tasks), "exploration_count": 0}})
        elif not executed_exploration:
            signals.append({"code": "no_planned_exploration",
                            "text": STRATEGY_SIGNAL_TEXT["no_planned_exploration"],
                            "evidence": {"exploration_count": len(exploration),
                                         "executed_exploration_ids": []}})

        done = [t for t in tasks if str(t.get("status") or "") in _DONE_STATUSES]
        unfinished = [t for t in tasks if str(t.get("status") or "") not in _DONE_STATUSES]
        if done and unfinished:
            def low_cost(task):
                cost = task.get("cost", 1)
                return (isinstance(cost, (int, float)) and not isinstance(cost, bool)
                        and cost <= 1 and not _is_high_task(task))
            if all(low_cost(t) for t in done):
                signals.append({"code": "only_low_cost_done",
                                "text": STRATEGY_SIGNAL_TEXT["only_low_cost_done"],
                                "evidence": {"done_ids": [t.get("id") for t in done],
                                             "unfinished_ids": [t.get("id") for t in unfinished]}})

        high_tasks = [t for t in tasks if _is_high_task(t)]
        pending_high = [t for t in high_tasks if str(t.get("status") or "") not in _DONE_STATUSES]
        if pending_high:
            threshold = snapshot.get("starvation_rounds")
            threshold = threshold if isinstance(threshold, int) and not isinstance(threshold, bool) else 2
            high_done = [t for t in high_tasks if str(t.get("status") or "") in _DONE_STATUSES]
            starved = [t for t in pending_high
                       if max(t.get("defer_count") or 0, t.get("waiting_rounds") or 0) >= threshold]
            rounds = snapshot.get("rounds_run")
            if starved or (high_done == [] and isinstance(rounds, int) and rounds >= threshold):
                signals.append({"code": "high_risk_pending",
                                "text": STRATEGY_SIGNAL_TEXT["high_risk_pending"],
                                "evidence": {"pending_high_ids": [t.get("id") for t in pending_high],
                                             "starved_ids": [t.get("id") for t in starved],
                                             "threshold_rounds": threshold}})

    if check("observed_anomalies", ("observed_anomalies",)):
        untraced = []
        for row in snapshot.get("observed_anomalies") or []:
            if not isinstance(row, dict):
                continue
            traced = (row.get("investigated") is True
                      or str(row.get("disposition") or row.get("status") or "")
                      in ("investigating", "closed", "done", "confirmed", "resolved", "merged"))
            if not traced:
                untraced.append(row.get("id") or row.get("anomaly_id") or "?")
        if untraced:
            signals.append({"code": "anomaly_untraced",
                            "text": STRATEGY_SIGNAL_TEXT["anomaly_untraced"],
                            "evidence": {"untraced_ids": untraced}})

    required = bool(signals)
    if required:
        recommendation = ("重新评价测试策略：按 signals 补齐广度发现、重点深挖或异常追查，"
                          "再按停止与充分性判断决定是否结束")
    elif unchecked:
        recommendation = "输入不完整：按 unchecked 补齐后再判断，不得把未核对当作无缺口"
    else:
        recommendation = "未发现五类策略缺口信号；是否结束仍按停止与充分性判断"
    return {
        "schema": "strategy-review/1", "tool_version": TOOL_VERSION,
        "signals": signals, "signal_count": len(signals),
        "strategy_review_required": required, "inputs_complete": not unchecked, "unchecked": unchecked,
        "recommendation": recommendation,
        "limits": "只识别 E4-02 五类策略缺口信号；不代判缺陷或覆盖通过；缺输入不推断为无问题。",
    }


DEPRIORITIZE_BASIS = {
    "branch_equivalence": "有充分证据证明业务分支等价",
    "no_new_information": "新操作无法提供有效新增信息",
    "reproduction_sufficient": "多次验证已经满足必要复现要求",
    "relation_not_applicable": "已明确证明关联方向不适用",
    "out_of_authorization": "当前方向已超出授权范围",
    "more_important_risk": "存在更重要的可执行风险",
}


def assess_deprioritization(direction):
    """E4-03 过度探索防护：逐项核对降低当前方向优先级的有效条件。

    成本高、连续没发现缺陷都不是有效条件；重要业务责任不因成本被放弃。
    """
    d = direction if isinstance(direction, dict) else {}
    accepted, rejected = [], []

    def add(code, why):
        accepted.append({"code": code, "text": DEPRIORITIZE_BASIS[code], "why": why})

    proof = d.get("branch_equivalence_proof")
    if (isinstance(proof, str) and proof.strip()) or (isinstance(proof, list) and proof)             or (isinstance(proof, dict) and proof.get("evidence")):
        add("branch_equivalence", "已提供等价证明或证据")
    new_info = d.get("new_info_count")
    if new_info == 0 and isinstance(d.get("checked_rounds"), int) and not isinstance(d.get("checked_rounds"), bool)             and d.get("checked_rounds") >= 1:
        add("no_new_information", f"已核对 {d['checked_rounds']} 轮仍无有效新增信息")
    reproductions, required = d.get("reproductions"), d.get("required_reproductions")
    if isinstance(reproductions, int) and isinstance(required, int)             and not isinstance(reproductions, bool) and not isinstance(required, bool)             and required > 0 and reproductions >= required:
        add("reproduction_sufficient", f"已复现 {reproductions} 次，达到必要复现要求 {required} 次")
    if str(d.get("applicability") or "") == "not_applicable" and str(d.get("reason") or "").strip():
        add("relation_not_applicable", "已说明不适用理由：" + str(d.get("reason")).strip())
    if d.get("authorized") is False or d.get("out_of_scope") is True             or str(d.get("permit_state") or "") in ("planning_only", "denied"):
        add("out_of_authorization", "授权范围不允许继续该方向")
    higher = d.get("higher_priority_risks") or d.get("higher_priority_risk")
    if isinstance(higher, dict):
        higher = [higher]
    if isinstance(higher, list) and any(
            (isinstance(x, str) and x.strip()) or (isinstance(x, dict) and x.get("executable") is not False)
            for x in higher):
        add("more_important_risk", "存在更重要的可执行风险，优先处理")

    basis = d.get("basis") if isinstance(d.get("basis"), list) else []
    if any(str(code) in ("cost", "high_cost", "expensive", "cost_high") for code in basis)             or d.get("cost_high") is True or d.get("expensive") is True:
        rejected.append({"code": "cost", "text": "成本较高不是放弃重要业务责任的充分理由"})
    if any(str(code) in ("no_defects_found", "zero_defects") for code in basis)             or d.get("no_defects_found") is True:
        rejected.append({"code": "no_defects_found",
                         "text": "连续未发现缺陷不能作为停止整个测试任务的依据"})
    for code in basis:
        code = str(code)
        if code not in DEPRIORITIZE_BASIS and code not in ("cost", "high_cost", "expensive",
                                                           "cost_high", "no_defects_found", "zero_defects"):
            rejected.append({"code": code, "text": "不属于 E4-03 列明的有效条件"})

    mandatory = d.get("mandatory") is True or str(d.get("responsibility") or "") in ("mandatory", "core", "high")
    if accepted:
        deprioritize = True
        reason = "满足有效条件：" + "；".join(x["text"] for x in accepted)
        deferred_not_dropped = bool(mandatory and any(x["code"] in ("more_important_risk", "out_of_authorization")
                                                       for x in accepted))
        if mandatory and deferred_not_dropped and not any(x["code"] in ("out_of_authorization",) for x in accepted):
            reason += "；重要业务责任仅延后不丢弃，较高风险处理后回到计划"
    else:
        deprioritize = False
        deferred_not_dropped = False
        reason = ("未满足 E4-03 任一有效条件，不得降低优先级或结束整个测试任务"
                  + ("；已拒绝：" + "；".join(x["text"] for x in rejected) if rejected else ""))
    return {
        "schema": "exploration-deprioritize/1", "tool_version": TOOL_VERSION,
        "direction_id": d.get("id") or d.get("direction_id"),
        "deprioritize": deprioritize, "accepted_basis": accepted,
        "rejected_basis": rejected, "mandatory": mandatory,
        "deferred_not_dropped": deferred_not_dropped, "reason": reason,
        "note": "降低当前方向优先级不等于结束需求测试；关键业务责任不得因成本高被放弃。",
    }


def _stop_conditions():
    """写进 batch-plan 的停机契约：三条收敛条件 + 一条安全联锁。

    明确不设「门禁通过 / 缺口为零 / 无新增可证伪预测」当停机：门禁通过是判定结果
    不是收敛信号，后两者是语义判断或会逼出凑数。配额类不再作为独立 code——
    writes/污染/告警配额属于预算口径，并入 budget_exhausted。
    """
    conditions = [
        {"code": "side_effect_pending", "class": "safety", "mechanical": True,
         "when": "needs_reconcile 非空（任意状态的写操作状态未知）",
         "source": "exploration_state.summarize()['needs_reconcile']",
         "on_stop": "优先于其余停机；先核副作用再继续，不因排序自动重放"},
        {"code": "budget_exhausted", "class": "convergence", "mechanical": True,
         "when": "read_only_budget 三口径任一耗尽（未声明 probes 的 FINISH 按每条至少 1 次计）",
         "source": "budget-consumption/1 + runtime-manifest.json",
         "on_stop": "停机记录写「已消耗量 + 剩余未执行 ADV 义务 + 影响」，不改判已执行探针结论"},
        {"code": "queue_empty", "class": "convergence", "mechanical": True,
         "when": "ready 队列为空且无 NOT_RUN 可执行项",
         "source": "exploration_state.summarize()['ready'] + gate.ready_pending_ids",
         "on_stop": "输出 done/acknowledged/blocked 三态；承认/阻塞/字段不全 >0 时 convergence=false"},
        {"code": "increment_zero", "class": "convergence", "mechanical": True,
         "when": "连续 N 轮无验证进展（稳定口径见 exploration-runtime.md；N 由启动参数写死，默认 2）",
         "source": "events.jsonl（iteration_delta.round_delta）",
         "on_stop": "按无验证进展恢复协议执行：先核副作用，再只读/可逆换层，再换路径；"
                    "仍无进展记 BLOCKED+待核实并选下一独立项。预算不重置，不得当作已收敛"},
    ]
    for item in conditions:
        # 兼容旧字段名 trigger（仓内无消费者，但外部脚本可能读）。
        item.setdefault("trigger", item["when"])
    return conditions


def auto_continue(declaration, manifest=None, consumed=None):
    """X-02 自动续批判定（phase_gate 与台账共用 amendment_class 单一事实源）。

    构造 declaration（scope/environment/role/allowed_actions/no_state_change 五项）
    → classify → 仅当 kind == "readonly_lead" 且 reasons == [] 且
    not is_blocking(record) 且未超 read_only_budget → 写 auto_approval
    {auto: true, basis: "readonly batch within declared budget"}；
    其余一律 requires_human: true，classify reasons 原文附在输出里。
    凭据类型不合格（no_state_change 写成字符串 "false"、allowed_actions 空数组、
    scope 空白）在 classify 内归 scope_change，落到 requires_human 分支。
    """
    declaration = declaration or {}
    kind, reasons = _AMD.classify(declaration)
    # record 用台账式形状（kind + 内嵌 declaration）：is_blocking 对 readonly_lead
    # 会复验 declaration 凭据（第二层），kind 字段被改写也拦得住（amendment_class 133-137）。
    record = {"kind": kind, "status": None, "declaration": declaration}
    budget_ok = within_budget(manifest, consumed)
    if (kind == "readonly_lead" and not reasons
            and not _AMD.is_blocking(record) and budget_ok):
        return {"auto": True, "requires_human": False,
                "basis": "readonly batch within declared budget",
                "kind": kind, "classify_reasons": [], "over_budget": False}
    return {"auto": False, "requires_human": True, "basis": None,
            "kind": kind, "classify_reasons": list(reasons or []),
            "over_budget": not budget_ok}


def _writeback_commands(ready_ids):
    """发射给 Agent 的回写命令模板（P3 显式口径：脚本不自行执行、不代写证据）。
    占位符由 Agent 逐条填实；证据仍逐例记 BEGIN/FINISH（agents 责任分层）。"""
    commands = []
    for ident in ready_ids:
        commands.append(
            f"python scripts/execution_ledger.py begin <workspace> --case {ident} "
            "--session <当前会话>   # Agent 执行探针前落 BEGIN")
        commands.append(
            f"python scripts/execution_ledger.py finish <workspace> --case {ident} "
            "--status <PASS|FAIL|BLOCKED|NOT_RUN|SKIPPED> --evidence <证据路径> "
            "--session <当前会话>   # Agent 落 FINISH 与证据，不代写结论")
    return commands


def _honest_exits(items):
    """X-13：只登记已填齐/未填清单的条目 ID；字段由 Agent 填，脚本不代写。
    出口成立口径复用 exploration_state._acknowledged：未声明映射项需 next_action+owner；
    声明了 case_id 的条目还需 accepted_by/accepted_at/consequence/next_review，
    且接受人不得与 owner 同名（自批按未达门槛处理）。
    该要求对所有 case_id 生效，属保守超集，不表示已证明 TC 必选。"""
    filled, unfilled = [], []
    for row in items or []:
        if row.get("status") != "NOT_RUN":
            continue
        ack_ok = bool(row.get("acknowledged_unexplored")) and _EXP._acknowledged(row)
        falsify_ok = bool(str(row.get("falsify_action") or "").strip())
        (filled if (ack_ok and falsify_ok) else unfilled).append(row["id"])
    return {"filled_ids": filled, "unfilled_ids": unfilled,
            "note": "条目级可选字段（ITEM_OPTIONAL）；未填清单不是压档依据也不是免压档依据"}


def build_batch_plan(report, capabilities, manifest=None, batch_size=None):
    """从 summarize() 报告 + capabilities 构造 batch-plan（只编排，不执行）。"""
    channels = (capabilities or {}).get("channels") or {}
    page_ok = any((channels.get(c) or {}).get("state") == "available"
                  for c in PAGE_CHANNELS)
    ready_ids = list(report.get("ready") or [])
    actions = ((report.get("gate") or {}).get("next_actions")
               or report.get("next_actions") or {})
    ordered = [str(row.get("id")) for row in actions.get("ordered") or []
               if isinstance(row, dict) and row.get("id")]
    if isinstance(actions.get("ordered"), list):
        # 指纹/异常跟进只允许重排，不允许借机漏掉任何 ready 单元（含空列表裁剪）。
        if set(ordered) != set(ready_ids) or len(ordered) != len(ready_ids):
            raise ValueError("next_actions.ordered 与 ready 集合不一致：拒绝裁剪探索单元")
        ready_ids = ordered
    ready, blocked = [], []
    for ident in ready_ids:
        if page_ok:
            ready.append(ident)
        else:
            recovery = "；".join(x for x in (
                (channels.get("browser_selfhost") or {}).get("recovery"),
                (channels.get("browser_mcp") or {}).get("recovery")) if x)
            blocked.append({
                "id": ident,
                "reason": "页面交互通道均不可用（capabilities missing/unprobed→missing）",
                "recovery": recovery})
    size = max(1, int(batch_size or DEFAULT_BATCH_SIZE))
    batches = [ready[i:i + size] for i in range(0, len(ready), size)]
    budget = ((manifest or {}).get("read_only_budget") or None)
    return {
        "schema": SCHEMA,
        "built_at": _now(),
        "ready_queue": ready,
        "blocked_with_recovery": blocked,
        "batch_size": size,
        "batches": batches,
        "budget": budget,
        "queue_state": queue_state(report, capabilities),
        "stop_conditions": _stop_conditions(),
        "reconcile_items": {
            "needs_reconcile": list(report.get("needs_reconcile") or []),
            "reproduction_candidates": list(report.get("reproduction_candidates") or []),
            "note": "写操作状态未知先核副作用；FAIL 复现候选按 finding-triage 处理，不自动重放"},
        "writeback_commands": _writeback_commands(ready),
        "honest_exits": _honest_exits(report.get("items") or []),
        "source": {
            "ready_from": ("exploration_state.summarize()[\"ready\"] 完整集合；"
                           "顺序采用 gate.next_actions.ordered（风险→异常跟进→指纹新颖度→ID），"
                           "只重排不裁剪"),
            "channel_gate": "页面交互类条目由 browser_selfhost/browser_mcp 门控；"
                            "清单条目无通道字段，接口类条目的门控由 Agent 按 blocked_reason 承担",
            "discipline": "只编排不执行：不点击、不代判、不重放未知写入"},
    }


def execute_batch(batch, bindings, perform, *, capacity=1, on_result=None,
                  evidence_root=None, timeout=None, resume_log=None):
    """可调用批次执行入口（LH-PARALLEL-01）：仅执行当前可执行批次内的已绑定条目。

    只从 batch 提取条目（batch-plan 对象仅取第一批 batches[0]，不从 blocked_with_recovery
    或 bindings 扩充任务范围）；并发、冲突检查、依赖与收回由 `parallel_execution.run_ready`
    实现。capacity 默认 1，主控确认宿主具备多路隔离上下文且授权/预算允许时传入真实容量。
    resume_log 为跨进程续跑日志：复用原绑定签名/终态/冻结键/停机联锁，不重跑已完成项、
    不重放 unknown 写入；预算与 loop-state 仍由既有 budget-consumption/loop-state 负责，
    本入口不重置任何预算计数。
    """
    return _PAR.run_ready(batch, bindings, perform, capacity=capacity, on_result=on_result,
                          evidence_root=evidence_root, timeout=timeout,
                          resume_log=resume_log)


def new_budget_ledger(manifest):
    """预算账本（budget-consumption/1）：三口径累计 + auto_approval 事件
    （E2 自主性对照的 auto_approval_ratio 指标数据源）。"""
    return {"schema": BUDGET_SCHEMA, "created_at": _now(),
            "declared_budget": (manifest or {}).get("read_only_budget"),
            "batches": [], "auto_approval": [], "auto_judgements": [],
            "probes_consumed": 0, "minutes_consumed": 0, "writes_consumed": 0,
            # 缺失项单列：不把「没申报」写成 0（0 与 null 含义相反）
            "minutes_missing_batches": 0, "writes_missing_batches": 0,
            # 已计入的最后一个事件序号：重复 record 只累计其后的新 FINISH，
            # 否则每轮调用都会把历史批次重新求和，预算虚增导致提前停机。
            "recorded_through_seq": 0}


def record_batch(ledger, batch_id, probes=0, minutes=None, writes=None, auto=None,
                 source=None, detail=None):
    """登记一个批次的消耗；auto 为 auto_continue 的输出（None = 未走自动续批判定）。

    minutes/writes 传 None 表示「本批无法派生」，不累加进总量并单列缺失批次；
    传 0 才是「确实为 0」。这条区分是为了避免用 0 冒充未测。
    """
    ledger.setdefault("minutes_missing_batches", 0)
    ledger.setdefault("writes_missing_batches", 0)
    entry = {"batch_id": batch_id, "recorded_at": _now(),
             "probes": probes, "minutes": minutes, "writes": writes}
    if source:
        entry["source"] = source
    if detail:
        entry["detail"] = detail
    ledger["batches"].append(entry)
    ledger["probes_consumed"] += probes
    if minutes is None:
        ledger["minutes_missing_batches"] += 1
    else:
        ledger["minutes_consumed"] += minutes
    if writes is None:
        ledger["writes_missing_batches"] += 1
    else:
        ledger["writes_consumed"] += writes
    if auto is not None:
        # 每次判定都登记（含 auto=false）：否则 auto_approval_ratio 只有分子没有分母。
        ledger.setdefault("auto_judgements", []).append({
            "batch_id": batch_id, "recorded_at": _now(),
            "auto": bool(auto.get("auto")),
            "requires_human": auto.get("requires_human"),
            "basis": auto.get("basis"),
            "classify_reasons": auto.get("classify_reasons"),
            "over_budget": auto.get("over_budget")})
    if auto and auto.get("auto"):
        ledger["auto_approval"].append({"batch_id": batch_id, "recorded_at": _now(),
                                        "auto": True, "basis": auto.get("basis"),
                                        "classify_reasons": auto.get("classify_reasons")})
    return ledger


def consumption_from_ledger(events, write_ops=None, since_seq=0):
    """从执行台账派生一批消耗：探针求和、时长按 BEGIN→FINISH 墙钟。

    - 探针数只能来自逐条 attack.probes 声明（脚本看不到网络请求），但**总量由脚本
      求和**，不再由人填汇总；未声明 probes 的 FINISH 单列计数。
    - 只统计 `seq > since_seq` 的 FINISH：账本用水位线防止重复调用重复计费。
    - 时长缺任一端时间戳的 attempt 不计入并单列，避免用 0 冒充「没花时间」。
    - 写入次数取写台账 entries 条数；未提供写台账时为 None（不写 0）。
    """
    events = list(events or [])
    since = int(since_seq or 0)
    indexed = [(_event_seq(event, number), event)
               for number, event in enumerate(events, 1)]
    begins = {event.get("attempt_id"): event for _, event in indexed
              if event.get("kind") == "BEGIN"}
    finishes = [event for seq, event in indexed
                if event.get("kind") == "FINISH" and seq > since]
    through_seq = max([seq for seq, _ in indexed] or [since])
    probes = 0
    undeclared = 0
    for event in finishes:
        declared = event.get("probes")
        if isinstance(declared, int) and not isinstance(declared, bool):
            probes += declared
        else:
            undeclared += 1
    seconds, unpaired = 0.0, 0
    for event in finishes:
        started = begins.get(event.get("attempt_id"))
        try:
            elapsed = (datetime.fromisoformat(str(event["timestamp"]))
                       - datetime.fromisoformat(str(started["timestamp"]))).total_seconds()
        except (KeyError, TypeError, ValueError):
            unpaired += 1
            continue
        seconds += max(0.0, elapsed)
    paired = len(finishes) - unpaired
    writes = None
    if isinstance(write_ops, dict) and isinstance(write_ops.get("entries"), list):
        writes = len(write_ops["entries"])
    return {"probes": probes, "probes_undeclared_attempts": undeclared,
            "minutes": round(seconds / 60.0, 2) if paired else None,
            "minutes_unpaired_attempts": unpaired,
            "writes": writes,
            "since_seq": since, "through_seq": through_seq,
            "finishes_counted": len(finishes)}


def plan_main(argv=None):
    parser = argparse.ArgumentParser(
        description="批次编排器（只编排不执行）：ready 队列/预算/停止条件/回写命令模板")
    parser.add_argument("--exploration", required=True, help="探索清单 JSON（summarize 唯一事实源）")
    parser.add_argument("--capabilities", required=True,
                        help="runtime-capabilities.json（D1 输出）")
    parser.add_argument("--runtime-manifest", dest="runtime_manifest",
                        help="runtime-manifest.json（预算声明；缺省不拦截预算）")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--declaration", help="只读声明 JSON（触发 X-02 自动续批判定）")
    parser.add_argument("--budget-ledger", help="budget-consumption.json 路径（新建或追加）")
    parser.add_argument("--history-report", action="append", default=[],
                        help="显式历史摘要/gate/指纹 JSON，可重复；只影响排序，不裁剪 ready")
    parser.add_argument("--out", required=True, help="batch-plan.json 输出路径")
    args = parser.parse_args(argv)

    data = json.loads(Path(args.exploration).read_text(encoding="utf-8-sig"))
    report = _EXP.summarize(data, seen_fingerprints=_history_reports(args.history_report))
    capabilities = _load(args.capabilities) or {}
    manifest = _load(args.runtime_manifest)
    plan = build_batch_plan(report, capabilities, manifest, args.batch_size)

    auto = None
    ledger = None
    if args.budget_ledger:
        ledger_path = Path(args.budget_ledger)
        if ledger_path.is_file():
            ledger = json.loads(ledger_path.read_text(encoding="utf-8-sig"))
        else:
            ledger = new_budget_ledger(manifest)
        if args.declaration:
            # 消耗只读账本累计值；键名经 _consumed 归一，兼容 *_consumed 形态。
            auto = auto_continue(_load(args.declaration), manifest, ledger)
            # 编排本身不产生探针消耗：只登记判定事件，不追加 0 消耗占位批。
            # auto_judgements 记录每次判定（auto 真/假），给 auto_approval_ratio 提供分母。
            judgement = {
                "batch_id": f"plan-{plan['built_at']}", "recorded_at": _now(),
                "auto": bool(auto.get("auto")),
                "requires_human": auto.get("requires_human"),
                "basis": auto.get("basis"),
                "classify_reasons": auto.get("classify_reasons"),
                "over_budget": auto.get("over_budget")}
            # 编排期判定是「当前一次判定」而非历史批次事件：反复重排同一计划
            # 不得虚增 auto_approval_ratio 的分子分母，先清掉旧的 plan-* 条目。
            ledger["auto_judgements"] = [
                row for row in ledger.setdefault("auto_judgements", [])
                if not str(row.get("batch_id") or "").startswith("plan-")]
            ledger["auto_judgements"].append(judgement)
            ledger["auto_approval"] = [
                row for row in ledger.get("auto_approval") or []
                if not str(row.get("batch_id") or "").startswith("plan-")]
            if auto.get("auto"):
                ledger["auto_approval"].append({
                    "batch_id": f"plan-{plan['built_at']}",
                    "recorded_at": _now(), "auto": True,
                    "basis": auto.get("basis"),
                    "classify_reasons": auto.get("classify_reasons")})
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    plan["auto_continue"] = auto
    plan["budget_ledger_present"] = ledger is not None
    Path(args.out).write_text(json.dumps(plan, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(json.dumps({"out": args.out, "ready": len(plan["ready_queue"]),
                      "blocked": len(plan["blocked_with_recovery"]),
                      "requires_human": (auto or {}).get("requires_human")},
                     ensure_ascii=False))
    return 0


def _read_events(path):
    events = []
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events


def verify_event_chain(events):
    """校验执行台账的哈希链（digest/seq/previous）。

    增量与预算都以 events.jsonl 为唯一事实源；若只 json.loads 不验链，手改一行就能
    同时抬高增量、压低消耗，B′「执行台账难伪造」的前提会被绕过。返回 (ok, reason)。
    """
    previous = None
    for number, event in enumerate(events or [], 1):
        digest = event.get("digest")
        if not isinstance(digest, str) or not digest:
            return False, f"第 {number} 行缺 digest：执行台账必须由 execution_ledger 追加"
        content = {key: value for key, value in event.items() if key != "digest"}
        if _FP.fingerprint(content) != digest:
            return False, f"第 {number} 行 digest 不匹配：事件被改动"
        if event.get("seq") != number:
            return False, f"第 {number} 行 seq 不连续（期望 {number}）"
        if event.get("previous") != previous:
            return False, f"第 {number} 行 previous 链断裂"
        previous = digest
    return True, None


def record_main(argv=None):
    parser = argparse.ArgumentParser(
        prog="exploration_runner.py record",
        description="把一批消耗累计进预算账本（探针/时长由执行台账派生，不手填总量）")
    parser.add_argument("--ledger", required=True, help="budget-consumption.json 路径")
    parser.add_argument("--events", required=True, help="执行台账 events.jsonl")
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--write-ops-ledger", dest="write_ops_ledger",
                        help="写操作台账 JSON（按 entries 条数计写入次数；缺省不计写入）")
    parser.add_argument("--runtime-manifest", dest="runtime_manifest",
                        help="runtime-manifest.json（预算声明）")
    parser.add_argument("--declaration", help="只读声明 JSON（触发自动续批判定）")
    args = parser.parse_args(argv)

    manifest = _load(args.runtime_manifest)
    ledger_path = Path(args.ledger)
    ledger = (json.loads(ledger_path.read_text(encoding="utf-8-sig"))
              if ledger_path.is_file() else new_budget_ledger(manifest))
    if any(batch.get("batch_id") == args.batch_id
           for batch in ledger.get("batches") or []):
        print(json.dumps({"error": f"重复的 batch_id {args.batch_id}："
                                   "同一批不得重复登记（会重复累计探针）"},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    events = _read_events(args.events)
    ok, reason = verify_event_chain(events)
    if not ok:
        print(json.dumps({"error": reason}, ensure_ascii=False), file=sys.stderr)
        return 2
    # 水位线：只累计上次已计入序号之后的新 FINISH，重复调用不重复计费。
    since = int(ledger.get("recorded_through_seq") or 0)
    usage = consumption_from_ledger(events, _load(args.write_ops_ledger),
                                    since_seq=since)
    # 判定用「记录本批之前」的累计：本批是已经发生的事，不能用它给自己放行。
    auto = None
    if args.declaration:
        auto = auto_continue(_load(args.declaration), manifest, ledger)
    record_batch(ledger, args.batch_id, probes=usage["probes"],
                 minutes=usage["minutes"], writes=usage["writes"], auto=auto,
                 source="ledger", detail=usage)
    ledger["recorded_through_seq"] = max(since, int(usage.get("through_seq") or 0))
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    print(json.dumps({"batch_id": args.batch_id, **usage,
                      "probes_consumed": ledger.get("probes_consumed"),
                      "minutes_consumed": ledger.get("minutes_consumed"),
                      "writes_consumed": ledger.get("writes_consumed")},
                     ensure_ascii=False))
    return 0


LOOP_STATE_SCHEMA = "loop-state/1"
LOOP_LOG_SCHEMA = "loop-log/1"


def _load_json(path, default=None):
    if not path or not Path(path).is_file():
        return default
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _loop_stop_output(payload, stop_shape, verdict, *, stopped_view=False):
    """loop CLI 两处输出共用的同义字段构造：保留原 stop 形状，直接取判定对象。

    追加（与原有 convergence 不重复）：
    - stop_code: 判定码字符串或 null
    - should_stop: 是否结束当前循环（来自 verdict.stop，不用 bool(code)）
    - status: 判定状态；stopped_view 缺细节时保守为 further_review_required
    - convergence: 是否收敛；convergence=false 或缺失时不可报 completed
    """
    verdict = verdict if isinstance(verdict, dict) else {}
    if stopped_view:
        if isinstance(stop_shape, str):
            code = stop_shape
        else:
            code = verdict.get("code") if isinstance(verdict.get("code"), str) else None
        should = verdict.get("stop") if isinstance(verdict.get("stop"), bool) else True
        status = verdict.get("status") if isinstance(verdict.get("status"), str) else None
        if status is None:
            status = "further_review_required"
        convergence = verdict.get("convergence")
        if not isinstance(convergence, bool):
            convergence = False
    else:
        code = stop_shape if isinstance(stop_shape, str) or stop_shape is None else verdict.get("code")
        should = verdict.get("stop") if isinstance(verdict.get("stop"), bool) else False
        status = verdict.get("status") if isinstance(verdict.get("status"), str) else None
        convergence = verdict.get("convergence")
    if status == "completed" and convergence is not True:
        status = "further_review_required"
    result = dict(payload)
    result["stop"] = stop_shape
    result["stop_code"] = code
    result["should_stop"] = bool(should)
    result["status"] = status
    result["convergence"] = convergence
    return result


def loop_main(argv=None):
    """推进一轮有界自迭代：只读入参与追加日志，不执行探针、不改门禁语义。"""
    parser = argparse.ArgumentParser(
        prog="exploration_runner.py loop",
        description="有界自迭代状态机：三条收敛停机 + 一条安全联锁；不做执行与判定")
    parser.add_argument("--exploration", required=True)
    parser.add_argument("--capabilities", required=True)
    parser.add_argument("--plan", required=True,
                        help="adversarial-plan.json（surfaces 用于计划外面判定；"
                             "缺省即关闭自扩边界检查，故必填）")
    parser.add_argument("--events", required=True, help="执行台账 events.jsonl")
    parser.add_argument("--ledger", required=True, help="budget-consumption.json")
    parser.add_argument("--state", required=True, help="loop-state.json（首轮新建）")
    parser.add_argument("--log", required=True, help="loop-log.jsonl（追加）")
    parser.add_argument("--n-zero-rounds", dest="n_zero_rounds", type=int, default=2,
                        help="连续多少轮增量归零停机；首轮写进 state，之后改值即拒绝")
    parser.add_argument("--candidates", help="本轮循环候选 JSON（数组；含判定字段则该轮产物作废）")
    parser.add_argument("--leads-out", dest="leads_out",
                        help="变体候选 JSONL 输出路径（variant_leads 生成；缺省只记摘要不入文件）")
    parser.add_argument("--resume-after-human", dest="resume_after_human",
                        action="store_true",
                        help="上一轮产物作废（含判定字段）时，人工核对后凭此标志才可推进下一轮")
    parser.add_argument("--runtime-manifest", dest="runtime_manifest")
    parser.add_argument("--history-report", action="append", default=[],
                        help="显式历史摘要/gate/指纹 JSON，可重复；只影响排序，不裁剪 ready")
    parser.add_argument("--feature-flags", dest="feature_flags",
                        help="feature_flags JSON 字符串或文件（控制 adaptive_exploration/compact_output 等）")
    parser.add_argument("--strategy", dest="strategy",
                        help="策略复盘快照 JSON（requirement_entries/tested_entries/planned_tasks/"
                             "observed_anomalies/starvation_rounds/rounds_run）；提供后调用 "
                             "review_strategy 并接入停止判定；未提供时日志 strategy=null 表示未核对")
    args = parser.parse_args(argv)

    n_zero = args.n_zero_rounds
    if n_zero < 1:
        print(json.dumps({"error": "n_zero_rounds 必须 >= 1"}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    flags = None
    if args.feature_flags:
        fp = Path(args.feature_flags)
        flags = json.loads(fp.read_text(encoding="utf-8-sig") if fp.is_file() else args.feature_flags)
    state_path = Path(args.state)
    state = _load_json(state_path)
    if state is None:
        state = {"schema": LOOP_STATE_SCHEMA, "n_zero_rounds": n_zero,
                 "started_at": _now(), "updated_at": None,
                 "last_seq": 0, "rounds": [], "stopped": False, "stop": None}
    elif state.get("n_zero_rounds") != n_zero:
        # N 必须在循环启动前写死；中途改 N 等于把「续命」写进状态，直接拒绝。
        print(json.dumps({"error": "n_zero_rounds 与 loop-state 不一致："
                                   "N 必须启动时写死，不得中途调整",
                          "state_n": state.get("n_zero_rounds"),
                          "arg_n": n_zero}, ensure_ascii=False), file=sys.stderr)
        return 2
    if state.get("stopped"):
        print(json.dumps(_loop_stop_output(
            {"stopped": True, "rounds": len(state.get("rounds") or [])},
            state.get("stop"), state.get("stop"), stopped_view=True), ensure_ascii=False))
        return 0
    # G-A：上一轮产物含判定字段时循环必须停住等人核——「循环内不自我裁决」是硬约束，
    # 只记 requires_human 字段不拦下一轮，等于把硬约束降级成日志。
    rounds = state.get("rounds") or []
    if rounds and rounds[-1].get("products_invalid") and not args.resume_after_human:
        print(json.dumps({"error": "上一轮循环产物含判定字段，须人工核对 loop-log 的 "
                                   "product_violations 后带 --resume-after-human 才可推进"},
                         ensure_ascii=False), file=sys.stderr)
        return 2

    capabilities = _load(args.capabilities) or {}
    report = _EXP.summarize(
        json.loads(Path(args.exploration).read_text(encoding="utf-8-sig")),
        seen_fingerprints=_history_reports(args.history_report))
    queue = queue_state(report, capabilities)
    plan = _load_json(args.plan)
    try:
        surfaces = _DELTA.plan_surface_ids(plan) if plan is not None else None
        advs = _DELTA.plan_adv_ids(plan) if plan is not None else None
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    # 换 plan 等于换风险面口径：必须新建 loop-state，不能沿用同一轮收敛计数。
    plan_hash = _FP.fingerprint(plan) if plan is not None else None
    if state.get("plan_hash"):
        if plan_hash != state["plan_hash"]:
            print(json.dumps({"error": "plan 与 loop-state 不一致："
                                       "换 plan 必须新建 loop-state 并留痕"},
                             ensure_ascii=False), file=sys.stderr)
            return 2
    elif plan_hash:
        state["plan_hash"] = plan_hash

    events = _read_events(args.events)
    ok, reason = verify_event_chain(events)
    if not ok:
        print(json.dumps({"error": reason}, ensure_ascii=False), file=sys.stderr)
        return 2
    delta = _DELTA.round_delta(events, surfaces, state.get("last_seq") or 0,
                               plan_adv_ids=advs)

    candidates = _load_json(args.candidates)
    if candidates is not None and not isinstance(candidates, list):
        print(json.dumps({"error": "--candidates 必须为数组"}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    violations = (_DELTA.scan_loop_products(candidates)
                  if candidates is not None else [])
    invalid = bool(violations)
    increment = 0 if invalid else delta["new_executions"]

    manifest = _load(args.runtime_manifest)
    ledger_path = Path(args.ledger)
    ledger = (json.loads(ledger_path.read_text(encoding="utf-8-sig"))
              if ledger_path.is_file() else new_budget_ledger(manifest))
    # 先用「本轮之前」的累计判定，本轮消耗不能给自己放行。
    budget = budget_status(manifest, ledger)
    # 产物作废的轮次不计入增量归零：该轮需人核，不能靠空转自动停机。
    increments = [row.get("new_executions", 0)
                  for row in state.get("rounds") or []
                  if not row.get("products_invalid")]
    if not invalid:
        increments.append(increment)
    candidate_rows = [r for r in (candidates or []) if isinstance(r, dict)]
    if args.candidates and candidates is None:
        parser.error('指定的候选输入缺失或为空值')
    if candidates:
        queue = queue_state(dict(report, candidates=candidates), capabilities)
        if queue['candidate_problems'] and not invalid:
            print(json.dumps({'candidate_problems':queue['candidate_problems'], 'convergence':False}, ensure_ascii=False), file=sys.stderr)
            return 2
    if invalid:
        queue['unprocessed_candidates'] = max(1, queue['unprocessed_candidates'])
    strategy = None
    if args.strategy:
        strategy_path = Path(args.strategy)
        if not strategy_path.is_file():
            print(json.dumps({"error": "策略快照文件不存在：" + str(strategy_path)},
                             ensure_ascii=False), file=sys.stderr)
            return 2
        try:
            strategy_snapshot = json.loads(strategy_path.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            print(json.dumps({"error": "策略快照不是合法 JSON：" + str(exc)},
                             ensure_ascii=False), file=sys.stderr)
            return 2
        if not isinstance(strategy_snapshot, dict):
            print(json.dumps({"error": "--strategy 必须为 JSON 对象（策略快照）"},
                             ensure_ascii=False), file=sys.stderr)
            return 2
        strategy = review_strategy(strategy_snapshot)
    prior_rounds = list(state.get("rounds") or [])
    stop = evaluate_stop(queue, increments, n_zero, budget,
                         report.get("needs_reconcile"), flags=flags, strategy=strategy,
                         previous_rounds=prior_rounds)

    round_no = len(state.get("rounds") or []) + 1
    iteration_id = f"ITER-{round_no:03d}"
    # 第二阶段：执行反馈→输入变体候选（有界、无判定字段、不入队不执行）。
    # 延迟导入——variant_leads 顶层 import 本模块的 verify_event_chain。
    import variant_leads as _VL
    leads, leads_summary = _VL.generate(events, surfaces, advs, iteration_id=iteration_id)
    if args.leads_out and leads:
        with Path(args.leads_out).open("a", encoding="utf-8", newline="\n") as stream:
            for lead in leads:
                stream.write(json.dumps(lead, ensure_ascii=False) + "\n")
        leads_summary["out"] = args.leads_out
    # 产物自检：变体候选与 --candidates 同口径，含判定字段即生成器缺陷——
    # 生成是确定性的，违规会逐轮复现，直接拒绝本轮（exit 2）让人修生成器，
    # 不把缺陷降级成可恢复的轮次状态。
    lead_violations = _DELTA.scan_loop_products(leads)
    if lead_violations:
        print(json.dumps({"error": "variant_leads 产物含判定字段（生成器缺陷，须修生成器）",
                          "violations": lead_violations}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    entry = {
        "schema": LOOP_LOG_SCHEMA,
        "round": round_no,
        "iteration_id": iteration_id,
        "at": _now(),
        "new_executions": increment,
        "new_attempt_ids": [] if invalid else delta["new_attempt_ids"],
        "new_case_ids": delta["new_case_ids"],
        "new_surf_ids": delta["new_surf_ids"],
        "method_counts": delta["method_counts"],
        # 检出披露：新增 FAIL 即本轮新发现，S5 第二轮观测检出的数据源。
        "new_fail_count": delta["new_fail_count"],
        "fail_attempt_ids": delta["fail_attempt_ids"],
        # 输入变体重打披露（第二阶段）：不计增量、不进停机，只让探索变体可见。
        "input_variant_retries": delta["input_variant_retries"],
        "input_variant_attempt_ids": delta["input_variant_attempt_ids"],
        # 变体候选生成摘要（有界三重上限，裁决确认后才可入队）。
        "variant_leads": {**leads_summary, "lead_ids": [lead["id"] for lead in leads]},
        # plan 无 surfaces 字段时自扩边界无法判定，必须显式披露而非静默为空。
        "surfaces_missing": surfaces is None,
        # plan 无 obligations 字段时 ADV 归属检查无法判定，同上不得静默为零。
        "obligations_missing": advs is None,
        "oracle_executions": delta["oracle_executions"],
        "oracle_attempt_ids": delta["oracle_attempt_ids"],
        "evidence_reused": delta["evidence_reused"],
        "replay_not_counted": delta["replay_not_counted"],
        "blocked_not_counted": delta["blocked_not_counted"],
        "unregistered_expansion": delta["unregistered_expansion"],
        # 现造 ADV 号维持增量的绕过披露：照常计入增量，只标记不阻断。
        "unknown_adv_ids": delta["unknown_adv_ids"],
        # loop 不自动登记 amendment（没有 declaration 与人工状态）；列出待补项，
        # 由执行方在下一轮前走 request_amendment 登记。
        "amendment_required": delta["unregistered_expansion"],
        "candidate_dispositions": [{"id": r.get("id") or r.get("candidate_id"), "disposition": r.get("disposition")} for r in candidate_rows],
        "products_invalid": invalid,
        "requires_human": invalid,
        "product_violations": violations,
        "queue": queue,
        "next_actions": {
            "ordered_ids": [row["id"] for row in
                            report["gate"]["next_actions"]["ordered"]],
            "note": "仅按风险/异常跟进/历史指纹排序，不裁剪 ready"},
        "budget": budget,
        "strategy": strategy,
        "stop": stop,
        "digest": (_DELTA.decision_digest(
            report, queue, delta, budget,
            {"evidence_refs": {"exploration": str(args.exploration), "events": str(args.events),
                               "loop_log": str(args.log)}})
            if _EFF.is_enabled(flags, "compact_output") else None),
        "digest_fallback": (None if _EFF.is_enabled(flags, "compact_output")
                            else "compact_output 未启用：保留完整报告与队列，不生成决策摘要"),
        "since_seq": delta["since_seq"],
        "through_seq": delta["through_seq"],
    }

    # 本轮消耗写回账本：与 record 共用 recorded_through_seq，互不重复计费。
    since = int(ledger.get("recorded_through_seq") or 0)
    usage = consumption_from_ledger(events, None, since_seq=since)
    # batch_id 带 plan 指纹前缀：同一 workspace 重开 loop（新 state）不会与旧轮次撞号。
    batch_id = f"loop-{str(state.get('plan_hash') or 'noplan')[:8]}-{iteration_id}"
    already = any(batch.get("batch_id") == batch_id
                  for batch in ledger.get("batches") or [])
    if usage["finishes_counted"] and not already:
        record_batch(ledger, batch_id, probes=usage["probes"],
                     minutes=usage["minutes"], writes=usage["writes"],
                     source="loop", detail=usage)
        ledger["recorded_through_seq"] = max(since,
                                             int(usage.get("through_seq") or 0))
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        entry["budget_after"] = budget_status(manifest, ledger)

    with Path(args.log).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    state["rounds"].append({"round": round_no,
                            "iteration_id": iteration_id,
                            "new_executions": increment,
                            "new_case_ids": delta["new_case_ids"],
                            "new_surf_ids": delta["new_surf_ids"],
                            "strategy_codes": _strategy_signal_codes(strategy),
                            "unregistered_expansion": delta["unregistered_expansion"],
                            "unknown_adv_ids": delta["unknown_adv_ids"],
                            "products_invalid": invalid})
    state["last_seq"] = delta["through_seq"]
    state["updated_at"] = _now()
    if stop["stop"]:
        state["stopped"] = True
        state["stop"] = stop
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    print(json.dumps(_loop_stop_output(
        {"round": round_no, "new_executions": increment,
         "new_cases": len(delta["new_case_ids"]),
         "new_fails": delta["new_fail_count"],
         "oracle_executions": delta["oracle_executions"],
         "unregistered_expansion": len(delta["unregistered_expansion"]),
         "products_invalid": invalid},
        stop.get("code"), stop), ensure_ascii=False))
    return 0


def review_strategy_main(argv=None):
    """策略复盘独立入口：读快照并调用 review_strategy（只读派生，不代判缺陷或通过）。"""
    parser = argparse.ArgumentParser(
        prog="exploration_runner.py review-strategy",
        description="策略复盘：输入策略快照，输出 E4-02 五类策略缺口信号与未核对项")
    parser.add_argument("--snapshot", required=True, help="策略快照 JSON（对象）")
    parser.add_argument("--out", help="可选：将结果 JSON 写入文件")
    args = parser.parse_args(argv)
    path = Path(args.snapshot)
    if not path.is_file():
        print(json.dumps({"error": "策略快照文件不存在：" + str(path)},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        print(json.dumps({"error": "策略快照不是合法 JSON：" + str(exc)},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    if not isinstance(snapshot, dict):
        print(json.dumps({"error": "策略快照必须为 JSON 对象"},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    result = review_strategy(snapshot)
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "record":
        return record_main(argv[1:])
    if argv and argv[0] == "loop":
        return loop_main(argv[1:])
    if argv and argv[0] == "review-strategy":
        return review_strategy_main(argv[1:])
    return plan_main(argv)


if __name__ == "__main__":
    sys.exit(main())