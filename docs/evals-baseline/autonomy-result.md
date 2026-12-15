# E2（自主性对照）执行结果

## 首轮执行记录（2026-11-30）

**结论：runner 机制链路验证通过，但两臂均无有效执行数据（环境缺被测对象），五指标不适用，常态化判据仅部分可评。** 协议与指标口径未作改动。

### 基线臂（手工编排，执行方甲）

- 样本：`docs/evals-baseline/samples/requirement-sample-desensitized.json`；
- 3 个批次：需求解读与验收条件定稿 → 可达性检查（实测端口/进程/浏览器通道，证据留痕）→ **停批**（样本 `not_deployed` + 环境无站点，无可测对象）；
- 产物齐全：`exploration.json`、`events.jsonl`、`budget-consumption.json`、`notes.md`；13 探针全部 BLOCKED，未声称任何 PASS/FAIL。

### 改造臂（runner 编排 + loop，执行方乙）

- runner 链路完整跑通：plan → 批次（B1=10 探针/B2=3 探针）→ `record` 写回 → loop 续跑；产物含 `adversarial-plan.json`、`batch-plan.json`、`events.jsonl`、`budget-consumption.json`、`runtime-capabilities.json`、`loop-state.json`、`loop-log.jsonl` 及 13 份 attempt 证据；
- 13 条探针全部在连接层失败（无被测入口），状态 BLOCKED；
- **loop 状态机行为真实触发**：第 2 轮 `queue_empty` 停机；`convergence=false`（13 条阻塞未收敛）如实上报而非假装收敛——机械停机与诚实披露两条核心机制按设计工作；
- `adv_id` 覆盖率首轮观测：7/13（≈54%，样本极小仅作记录，不外推）。

### E2 §5 常态化判据现状

- 已可评：loop 三条收敛停机中 `queue_empty` 真实触发；`convergence` 判定诚实；产物无越权判定字段；预算账本写回正常；
- 待真实执行后评：`increment_zero` 收敛、`budget_exhausted` 停机、假收敛与绕过披露（需有真实执行的增量台账才能验证）；
- **本轮不构成 §5 六判据的通过依据**，`--loop` 不得据首轮开启默认。

### 复跑条件

与 `M1-result.md` 相同：评测者部署被测入口后，两臂用同一样本重跑；指标口径、协议条款不改。E2 与 E1 分账，首轮记录不合并。
