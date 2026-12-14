# 发现能力 Runbook 实操记录（压时方案 v1.3 · W5）

> 目的：七项发现能力脚本已接线（见 `references/discovery-capabilities.md`），本文件补齐
> **实操留痕**——⑫ 双条件之"机制一手确认（rc=0 实跑）"的入账记录。口径为 bench 演练：
> 产物证明链路与 CLI 可运行，**不作为业务结论**；消费契约照旧（候选不自动入队）。
> 执行日期：2026-12-14；执行环境：本仓工作区（无浏览器通道）。
>
> **口径澄清（审核修正）**：下表共 **8 条命令**＝七项发现能力 7 个 + `gap_view.py` 前置链 1 个。
> `gap_view` 不是七项之一（它是既有派生视图），列在表中仅因为 `gap_audit` 需要它作输入。

## 一、实操命令与结果（全部 rc=0）

| # | 能力 | 命令（工作区根执行） | 输入来源 | rc | 产物 |
|---|---|---|---|---|---|
| 1 | `mutation_relations.py` | `--cases bench/runs/z2b-drill-1/ledger/cases.snapshot.json --out bench/runs/runbook-discovery/mutation-relations.json` | **真实**（z2b-drill-1 台账快照） | 0 | 变形关系 4 条：compiled 3（EQUI/MONO/IDEM）、待补输入 1（INV）；关键路径自动标记 1 命中、未执行规则 2 项已披露 |
| 2 | `pair_execution.py` | `--relations mutation-relations.json --pairs pairs-runbook.json --out pair-execution.json` | 真实关系＋**演练观测对** | 0 | pairs 2：consistent 1 / inconsistent 1（EQUI 对因首尾空白观测差异判不一致 → `verdict=pending` 候选，演示候选生成）；unexecuted 2（IDEM 未配对＋INV 待补输入）如实披露 |
| 3 | `gap_view.py` | `--cases cases.snapshot.json --out gap-view-z2b.json` | **真实** | 0 | z2b 视图（gap_audit 前置链） |
| 4 | `gap_audit.py` | `--cases cases.snapshot.json --gap-view gap-view-z2b.json --out gap-audit.json` | **真实** | 0 | 9 维度：declared 9 / evidenced 1 / **silent 0** / missing_sources 5（如实披露缺来源） |
| 5 | `independence_register.py` | `--register independence-register-runbook.json --critical-finding F-RUNBOOK-1 --out independence-audit.json` | **演练登记表** | 0 | registrations 1 · complete 1（四项成立：来源/通道/逻辑互异＋不共杀）· unverified 0 · incomplete 0 |
| 6 | `resource_leak.py` | `--samples leak-samples-runbook.json --out resource-leak.json` | **演练采样**（三时点） | 0 | memory_bytes +9MB / handles +5 等：**阈值未提供 → status=unconfigured 只披露不判泄漏**（口径正确） |
| 7 | `exploration_expand.py` | `--directions bench/runs/z2b-drill-1/directions.json --out candidate-pool-runbook.json` | **真实**（z2b 方向全集） | 0 | 候选池 20 条（未登记方向×层展开；按消费契约须经转正，不自动入队） |
| 8 | `variant_leads.py` | `--events bench/runs/z2b-drill-1/ledger/events.jsonl --out variant-leads-runbook.jsonl` | **真实**（z2b 台账事件） | 0 | 变体 0 条（该台账无满足生成条件的失败事件——**如实输出 0，不凑数**） |

## 二、输入与产物清单（bench/runs/runbook-discovery/）

- 输入：`pairs-runbook.json`、`independence-register-runbook.json`、`leak-samples-runbook.json`
  （三份均为演练样例，文件内 note 已标注）；真实输入直接引用 `z2b-drill-1` 既有产物，不复制。
- 产物：`mutation-relations.json`、`pair-execution.json`、`gap-view-z2b.json`、`gap-audit.json`、
  `independence-audit.json`、`resource-leak.json`、`candidate-pool-runbook.json`、
  `variant-leads-runbook.jsonl`、`rc-*.log`（各命令控制台输出留痕）。

## 三、诚实边界

1. pair_execution 的观测对、independence 登记表、resource_leak 采样为**演练构造值**——
   真实项目的成对执行须绑定被测系统实际观测（输入/动作序列/版本/角色/初态）。
2. variant_leads 输出 0 条是该台账的真实结果，不是工具未运行；不得为凑数构造失败事件。
3. 候选池 20 条未消费：按《候选消费契约 v1》须经 request_amendment 人工转正，本 runbook 不转正。
4. 本记录是能力**可用性**留痕（⑫ 双条件之一）；判据完备性仍以真实跑批为准。
