# 砺衡自主测试能力与降本增效专项整改落地记录（LH-EFF-03，v2.12.0 候选）

- 任务书：《砺衡降本增效与自主测试能力提升方案（自审修订版）》LH-EFF-03（E0–E5）
- 执行基线：A = v2.11.0（`c0cb4f5`）；B = v2.12.0 复审后候选（`7ea484e`）；C = 本轮整改后工作树
- 版本口径：保持 v2.12.0 候选，不跳大版本、不推送、不发布
- 文本说明：收到的任务书文本在第 14 章指令第 13 条末尾被截断（30000 字符），E0–E5 各章任务与指令 1–13 完整可见，已按可见条款逐项对照；被截断部分未执行、未宣称
- 补完说明：在本地可完成范围内已补齐 E1-02 业务关系发现、E2-03 逐步执行与现场中断、E4-02/E4-03 策略复盘与过度探索防护、E5-03 1038027 专用回放保护（见 §14）；真实平台对照仍缺条件

## 1. 本任务书的开工审核结论（13.1-1）

方向正确，且与项目现状一致：做减法（消除重复决策、重复传输、重复维护事实、重复校验）+ 做加法（业务推理、风险假设、异常追查、多维验证）；程序只做确定性检查、统计、关联与证据管理。审核后确认任务书指出的大部分问题在当前工作树真实存在（`task_pool.py` 许可语义混杂、`run_cost.py` 部分实测可标 measured、`eval_compare.py` 不比较影响范围、`browser_observer.js` 多处静默上限、业务域模型只在 `docs/` 不进分发包），已当场修复而非只报问题。

任务书本身存在两处需如实记录的缺口，执行时未机械照搬：

1. E5-04 要求保留 LH-EFF-02 的 REG-059～100，但该清单文本不在仓库与本轮输入中。本轮仅保留现有测试并新增 REG-101～120 的机械保护，不宣称已逐条核对 REG-059～100。
2. 任务书第 14 章指令列表在可见范围内止于第 13 条（截断），未见的后续条款未执行。

## 2. 发现的错误、歧义与架构冲突（13.1-2）

| 编号 | 问题 | 处理 |
|---|---|---|
| P-1 | `executable=False` 同时承担“未评估/明确禁止/结果未知/非批处理来源”多种含义，批量计划只按来源放行或全拦 | 引入 `PERMIT_STATES` 六态与 `classify_permit`，每次规划/审计从当前事实重算；明确禁止不可被 `lead`/`formal` 来源覆盖 |
| P-2 | `writes_allowed=false` 返回 `approval_required`，与“明确禁止”混为一谈 | `classify_authorization` 对 `prohibited`、`policy.denies`、`writes_allowed=false` 一律 `denied` 并写原因 |
| P-3 | 成本统计只按“存在 measured 记录”标 measured，局部实测可算单位成本 | `completeness` 四态（complete/partial/estimated/unavailable）+ `measurement_completeness`/`counter_completeness`；单位成本仅完整实测才计算 |
| P-4 | 评测只比缺陷数量/严重级别，缺陷编号保留但影响入口缩水不判退化 | defects 支持 `affected_objects`/`affected_entries`/`verified_scope`；新增 `scope_reduced`/`impact_scope_retention_rate`，缩水或新版未提供范围记 `defect_impact_scope` |
| P-5 | 同一 defect_id 多个表现后写覆盖前写，丢失严重级别与影响范围 | 缺陷索引归并：严重级别取高、范围取并集，重复不计数 |
| P-6 | 观察器在文本/列表/选项/页面/攻击面数组处静默截断，两个版本共同漏报会被判“无异常” | `captureLimits` 源头记录并输出 `observation_limits`（truncated/requires_expansion/observed_scope/unobserved_scope/items/source_ref） |
| P-7 | `observation_bridge.py` 不消费 `observation_limits`，截断在桥接处丢失 | 新增 `OBS-observation-limits` NOT_RUN 条目与 CLI summary 披露；加载中区域（`aria-busy`/`data-loading`）记 `pending_region` |
| P-8 | 业务域模型只在 `docs/`，分发包不含，skill 无法按路径读取；文件头部还写“不随包分发” | `git mv` 到 `references/wenjuanxing-domain-model.md`，更新回链、README 清单（33→34）与头部声明 |
| P-9 | 参数化展开只有脚本没有用例生成入口说明，模型可能继续逐条手写 | `skills/case-generator/SKILL.md` 新增 §2.6 同构用例参数化展开 |
| P-10 | E2-03 只有批量计划与批后进度判定，缺少逐步执行时每步重核许可、异常即停与证据不被覆盖的入口 | `task_pool.py` 新增 `StepwiseExecutor`，复用 `plan_deterministic_batch`/`evaluate_batch_progress`，不新建批量执行系统 |
| P-11 | E1-02 关系候选只从通用生命周期词表推导，未按六类来源保留来源，词表方向可能被误当已验证依赖 | `business_knowledge.py` 新增 `discover_relations` 与 CLI `relations`：六来源合并保留、全部待确认、通用词表单列、缺来源披露 |
| P-12 | E4-02 五类策略缺口无识别机制；E4-03 降低成本/零缺陷判定未形式化；`evaluate_stop` 在仍有策略缺口时会直接结束 | `exploration_runner.py` 新增 `review_strategy`/`assess_deprioritization`，`evaluate_stop(..., strategy=...)` 有信号时返回 `strategy_review_required` 而非结束 |
| P-13 | E5-03 历史需求 1038027 只有样本登记，缺少专门可执行回放用例 | 新增 `tests/test_history_1038027_replay.py`（3 项）：独立义务保留、数据×入口矩阵、样本分组保护 |

## 3. 比较过的实现方式（13.1-3）

| 议题 | 备选方案 | 选择与理由 |
|---|---|---|
| 许可语义 | A 所有 `False` 允许正式任务例外；B 所有 `False` 一律禁止；C 规划/授权/执行许可三分并保留 `executable` 兼容 | 选 C。A 会让明确禁止任务被重新放行；B 会让授权已满足的 lead 只读任务永远无法进入调度 |
| 成本完整性 | A 继续用 `measurement_kind` 三态；B 另建成本报告模块 | 选 B 的最小形式：在现有 `run_cost.py` 增加字段级 `completeness` 四态，不再新增脚本与配置 |
| 影响范围比较 | A 只统计缺陷数量与严重级别；B 新增独立缺陷对照脚本 | 选 B 的最小形式：直接扩展现有 `eval_compare.py` 的缺陷对象与指标，避免第二套评测口径 |
| 观察截断披露 | A 在结果摘要处事后推断截断；B 在观察源头记录截断事实 | 选 B。事后推断无法知道被 `slice`/上限丢弃了什么；源头记录同时可覆盖加载中区域 |
| 业务知识分发 | A 在 `docs/` 复制一份到 `references/`；B 直接迁移原文件并改引用 | 选 B。保留单一事实源，避免两份知识漂移 |
| 截断在桥接的落点 | A 只放进 CLI summary；B 生成可核对的 NOT_RUN 清单条目 + summary 披露 | 选 B。只有清单条目能进入台账可追踪的复核去向，避免“摘要看到了却无任务承接” |
| 参数化 | A 新建参数化生成脚本；B 复用 `case_data.expand` 只补 skill 入口 | 选 B。脚本、编号规则、验收展开均已存在，缺的是真实调用入口 |
| 逐步中断 | A 另建浏览器逐步执行器；B 在既有任务池增加 `StepwiseExecutor` 复用批次计划与进度判定 | 选 B。方案明确不得新建第二套批量执行系统；运行通道是否支持实时中断仍由 Agent 按通道能力接入 |
| 关系发现 | A 新建关系图/知识库；B 扩展 `business_knowledge.py` 作为来源汇总候选派生 | 选 B。规则要求“模型推导关系、脚本维护来源并防遗失”，不新增框架 |
| 策略复盘 | A 另建策略引擎；B 扩展 `exploration_runner.py` 并只在 `evaluate_stop` 增加可选 `strategy` 入参 | 选 B。优先映射既有停止状态，不新增第二套停止系统 |
| 1038027 回放 | A 寻找原始历史资料原文；B 依据样本登记中的场景说明构造机制回放 | 选 B。原始历史资料不在仓库，禁止编造原始材料；回放明确标注非盲测 |

## 4. 最终采用方案及理由（13.1-4）

统一遵循“复用已有组件、在最小必要处补齐语义与披露”：

- `task_pool.py`：`classify_permit` 为执行许可唯一派生入口；`build_task_pool` 写 `permit`/`permit_text`；`plan_deterministic_batch` 与 `audit_tasks` 每次按当前事实重算许可；新增审计问题 `invalid_permit_state`、`prohibited_task_ready`。
- `run_cost.py`：字段级 `completeness`，顶层 `measurement_completeness` 与 `counter_completeness`；`complete_scoped_total` 仅完整实测时给出；`unit_cost` 仅完整时计算。
- `eval_compare.py`：范围三字段校验、影响范围保留率、`scope_reduced` 记退化；`verified_obligations_per_business_action` 附“仅辅助诊断”说明；重复 defect 归并。
- `browser_observer.js` + `observation_bridge.py`：源头 `observation_limits`、加载中 `pending_region`、桥接 `OBS-observation-limits`。
- 文档：`references/methodology.md` 新增风险假设章；`references/autonomous-testing.md` 同步许可、观察、评测、成本、业务推理与模型路径；`skills/case-generator/SKILL.md` 新增 §2.6。
- 验证：新增 `tests/test_lh_eff_03.py`（REG-101～120 与补完机制共 27 项）、`tests/test_live_controlled_interactions.py` + `tests/fixtures/live_site/index.html`（LIVE-01～16 真实无头 Chrome 交互）、`tests/test_history_1038027_replay.py`（3 项）。
- `task_pool.py`：`StepwiseExecutor` 复用既有计划/进度；每步前重算许可；`record` 单次写入拒绝覆盖；异常信号即停；`unexpected_executed` 如实记录。
- `exploration_runner.py`：`review_strategy` 五类信号 + `assess_deprioritization` 六类有效条件与两类拒绝；`evaluate_stop` 可选 `strategy` 接入。
- `business_knowledge.py`：`discover_relations`（六来源、来源合并、待确认、无来源不生成、词表单列）。

## 5. 实际修改的文件与能力（13.1-5）

scripts：`task_pool.py`（含 `StepwiseExecutor`）、`run_cost.py`、`eval_compare.py`、`observation_bridge.py`、`browser_observer.js`、`exploration_runner.py`（策略复盘/过度探索防护）、`business_knowledge.py`（业务关系发现）。
references：`autonomous-testing.md`（补业务关系发现、逐步执行、策略复盘条目）、`methodology.md`、`wenjuanxing-domain-model.md`（由 `docs/问卷星-业务域模型-v1.md` 迁移并更新头部声明）。
skills：`case-generator/SKILL.md`。
README：references 清单登记新文件并更新计数。
tests：新增 `test_lh_eff_03.py`、`test_live_controlled_interactions.py`、`test_history_1038027_replay.py`、`fixtures/live_site/index.html`；扩展 `test_browser_observer.js`、`test_efficiency_lh_eff_01.py`、`test_autonomous_upgrade.py`。
docs/samples/20261226：新增 `baseline-B-…pre-LH-EFF-03.json`、`baseline-C-…post-LH-EFF-03.json`、`baseline-compare-B-C-LH-EFF-03.json` 与四份 CSV（见 §13.3）。

## 6. 已消除的重复实现或无效工作（13.1-6）

- 许可状态不再由批量计划、审计、任务构建各自用 `executable/source/authorization` 推断，统一为 `classify_permit` 单点派生；缓存 `permit` 在规划/审计时一律重算，错误状态无法被旧缓存掩盖。
- 成本完整性不再依赖调用方自行区分“是否有估算混入”，统一由 `completeness` 表达；局部实测不再能算出整体单位成本。
- 缺陷重复表现不再覆盖影响范围；影响范围与严重级别分别计算。
- 观察截断信息不再止于 observer 内部或只在摘要中出现，而由桥接生成待展开清单条目。
- 业务域模型从打包不可达的 `docs/` 迁入可分发的 `references/`，去掉一条必断路径。
- 未新增任何运行脚本、门禁或配置文件；E2-03 逐步执行、E1-02 关系发现、E4-02/E4-03 策略复盘均落在既有脚本内，避免第二套系统。

## 7. 对各修改对原有能力的影响（13.1-7）

- 既有接口保持：`run_cost`/`eval_compare`/`task_pool` 原有字段保留，仅追加字段与指标；旧任务缺 `authorization` 时许可为 `not_assessed` 并披露原因，不阻断无关任务。
- 既有测试仅一处需随语义修正：`test_unknown_and_nested_writes_never_batch` 中 `pending` 任务原依赖 `executable=False` 被拦，现改为显式 `authorization.decision='denied'` 才表达“明确禁止”；这是许可语义修正的直接结果，其余断言未放宽。
- 关闭任一优化开关仍只影响该优化分支（EfficiencyPolicyTests 通过）。
- 主提示词未改动，保持 25591 字节（≤25600）。

## 8. 实际运行消费证据（13.1-8）

| 能力 | 真实消费证据 |
|---|---|
| 许可六态 | `task_pool` 规划/审计直接调用；LIVE-09/10 受控页面受阻与继续执行对照；`test_lh_eff_03.py` 19 项 |
| 成本完整性四态 | `run_cost.summarize` 实测输出 partial/complete 与 null 单位成本；`CostCompletenessTests` |
| 影响范围比较 | `eval_compare.compare_runs` 输出 `scope_reduced_count`、`impact_scope_retention_rate`、`defect_impact_scope`；`EvalScopeTests` |
| 观察完整性 | 真实 Chrome 采集 `observation_limits`；`observation_bridge.build_items` 生成 `OBS-observation-limits`；LIVE-04/14 |
| 业务知识分发 | `business_knowledge.load_model/select` 读取 `references/wenjuanxing-domain-model.md`；`test_reference_links` 与打包校验通过 |
| 参数化 | `case_data.expand_parameterized` 已有测试 + skill 2.6 文档入口 |
| 逐步执行与现场中断 | `task_pool.StepwiseExecutor` 在 `StepwiseExecutionTests` 被真实调用：异常即停、许可变化即停、证据拒绝覆盖、意外执行记录 |
| 策略复盘与过度探索防护 | `exploration_runner.review_strategy` 输出接入 `evaluate_stop(strategy=...)`；`assess_deprioritization` 拒绝成本/零缺陷单一理由 |
| 业务关系发现 | `business_knowledge.discover_relations` 六来源合并与缺来源披露；`generic_reminders` 与关系分离 |
| 1038027 回放 | `collection_to_ledger.adapt` 真实写入哈希链台账并保留两项独立断言；`combine_matrix` 保留未观察格 |

上述消费证据均属于单测/受控页面级；真实专家会话是否消费及节省幅度尚未证明。

## 9. 真实验证结果（13.1-9）

- 全仓：`python -m pytest tests/ -q -p no:cacheprovider` → **2073 passed + 493 subtests（98.00s）**
- 观察器 JS：`node --test tests/test_browser_observer.js` → **32 passed**
- 受控交互：`tests/test_live_controlled_interactions.py` → **16 passed**（LIVE-01～16，无头 Chrome 实际点击/输入/悬浮/延迟加载）
- 专项：`tests/test_lh_eff_03.py` → **27 passed**；`tests/test_history_1038027_replay.py` → **3 passed**；`test_efficiency_lh_eff_01.py` 62 passed
- 基线：`baseline_freeze.py compare` B vs C → `comparable=true`，差异仅 `worktree_dirty` 与 `tests`
- 真实 Token/费用/耗时、独立盲测（T5/T6）、实验 A/B/D **均未执行**，结论为“尚未证明/未获取”，未编造任何节省比例。

## 10. 新增及遗留风险（13.1-10）

1. REG-059～100 清单缺失，无法核对旧风险逐条覆盖；本轮只保证现有测试全绿与 REG-101～120。
2. E5-03 历史需求 1038027 已补 3 项专用回放保护，但素材仅来自样本登记的已知场景说明（原始历史资料不在仓库），只能作回归保护，不能当作独立盲测；1037802/1037937/1037842 有既有测试保护。
3. 真实会话的 Token/时间/交互次数/重复读取量无数据；无法证明 E3 的“可复现下降”，也无法证明 B0/E5-05 的成本收益。
4. 受控页面为自建样本（T4），不能代表生产系统的权限、跨系统数据与兼容矩阵；页面观察未在真实复杂页面上三方对照。
5. `observation_limits` 为新增输出，真实调用方（MCP 采集链路）是否全部透传需在真实运行中确认；当前 CLI 与测试已覆盖。
6. C 基线首次冻结时工作树未提交（`worktree_dirty=true`）；已在内容提交后的干净树重新冻结（`worktree_dirty=false`），提交号与测试数见 `baseline-C-v2.12.0-post-LH-EFF-03.json`。
7. 部分许可/审计行为依赖任务字典提供 `gate`/`precondition`；旧数据缺失时仅降级为 `authorized` 披露，不会自动放行到批量步骤，但需要真实旧任务回放核对。

## 11. 保留、关闭、合并或回退建议（13.1-11）

| 能力 | 建议 |
|---|---|
| 许可六态、成本完整性四态、影响范围比较、观察截断披露 | 保留（低风险语义修正，独立回退为原字段口径即可） |
| `deterministic_batch`、`adaptive_scheduling`、`adaptive_exploration` | 维持默认关闭，待真实对照证明净收益后再讨论启用 |
| 增量上下文、摘要、参数化、增量校验、数据复用 | 保留现状；继续补齐真实会话消费证据 |
| 业务域模型迁移 | 保留单源 `references/wenjuanxing-domain-model.md`；其他站点替换知识文件，不共用问卷星答案 |
| E1-02 关系发现 / E2-03 逐步执行 / E4-02 策略复盘 / E4-03 过度探索防护 | 保留（均为复用既有脚本的候选派生或判定入口，不自动执行、不自动放行；逐步执行需真实通道接入后再按受控页面核验） |

## 12. 是否建议正式启用优化（13.1-12）

**暂不建议宣称“正式启用并已证明收益”。** 建议将本轮定位为“机制与证据口径已补齐、回归全绿的 v2.12.0 候选”。理由：G19 要求的“至少一项真实净收益获得证明”尚缺真实平台数据与独立对照（T5/T6、实验 A/B/D 未执行）。高风险的批量/调度/探索仍保持默认关闭。

## 13.2 新旧版本对照（A/B/C）

| 指标 | A：v2.11.0 | B：整改前 | C：整改后 | 数据依据 |
|---|---:|---:|---:|---|
| 实际 Token | 未获取 | 未获取 | 未获取 | 无平台数据 |
| 实际费用 | 未获取 | 未获取 | 未获取 | 无平台数据 |
| 有效业务耗时 | 未获取 | 未获取 | 未获取 | 无真实执行 |
| 模型交互次数 | 未获取 | 未获取 | 未获取 | 无运行记录 |
| 页面业务操作次数 | 未获取 | 未获取 | 未获取 | 无真实需求操作记录 |
| 重复读取量 | 未获取 | 未获取 | 未获取 | 无运行统计 |
| 有效缺陷数 | 未获取 | 未获取 | 未获取 | 无独立复核 |
| 严重缺陷数 | 未获取 | 未获取 | 未获取 | 无独立复核 |
| 原有缺陷保留率 | — | 未获取 | 未获取 | 无缺陷集合对照 |
| 影响范围保留率 | — | 未获取 | 未获取 | 已建计算口径，未实跑 |
| 关联场景设计召回率 | 未获取 | 未获取 | 未获取 | 无独立参考集 |
| 关联场景执行召回率 | 未获取 | 未获取 | 未获取 | 无真实执行证据 |
| 新增计划外有效缺陷 | 未获取 | 未获取 | 未获取 | 无真实自主探索运行 |
| 误报占比 | 未获取 | 未获取 | 未获取 | 无独立复核样本 |
| 不必要人工介入 | 未获取 | 未获取 | 未获取 | 无真实执行轨迹 |
| 全仓本地测试（机制参考，非质量结论） | 1965 passed（历史冻结记录） | 2026 passed | 2073 passed + 493 subtests | 本轮 pytest 实测 |

| 历史回放 1038027 专用保护 | 无 | 无 | 3 passed（机制级） | `test_history_1038027_replay.py` |

完整逐项说明见 `docs/samples/20261226/砺衡-质量与成本新旧版本对照.csv`。

## 13.3 数据文件（UTF-8-sig、英文逗号）

- `docs/samples/20261226/砺衡-整改实施及架构精简明细.csv`（16 项改动）
- `docs/samples/20261226/砺衡-九项优化真实消费与收益审计.csv`（F01～F09，验收等级均止于 L2/受控串联，未宣称 L3+）
- `docs/samples/20261226/砺衡-质量与成本新旧版本对照.csv`（A/B/C 与数据依据）
- `docs/samples/20261226/砺衡-真实交互及专项退化验证.csv`（LIVE-01～16、REG-101～120、补完机制 3 组、历史回放含 1038027、实验 A–D、全量回归）
- 基线：`baseline-B-v2.12.0-pre-LH-EFF-03.json`、`baseline-C-v2.12.0-post-LH-EFF-03.json`、`baseline-compare-B-C-LH-EFF-03.json`

## 13.4 最终验证清单

| 项目 | 状态 |
|---|---|
| 修改范围针对性回归 | 通过（受影响测试文件逐项回归） |
| 原有专项回归 | 通过（LH-EFF-01 专项 62 项等） |
| 本轮新增风险反例 | 通过（REG-101～120 与补完机制 8 项） |
| 全仓测试 | 通过（2073 passed + 493 subtests） |
| 真实上下游产物串联 | 通过（observer→bridge；collection→ledger；eval/baseline） |
| 历史业务材料回放 | 通过（1037802/1037937/1037842 有既有测试；1038027 新增 3 项专用回放保护，基于样本登记场景构造） |
| 本地受控页面实际交互 | 通过（LIVE-01～16） |
| 九项优化真实消费检查 | 机制级完成；真实会话消费未证明 |
| 优化开关关闭及回退 | 通过（单开关关闭与 fallback 测试） |
| 页面真实状态与观察结果对照 | 通过（受控页面独立状态 vs 有界/完整采集） |
| 主提示词字节预算 | 通过（25591 ≤ 25600） |
| 文档及脚本回链 | 通过（README/references 清单校验） |
| 分发包必要资源可用性 | 通过（业务域模型已入 `references/`；打包校验见构建记录） |
| 专家清单及兼容清单 | 通过（`validate_manifest.py`） |
| Git 差异格式及非预期改动 | 通过（复核发现 8 个文件被写成 CRLF 造成噪声 diff，已统一恢复 LF；提交后 diff 仅实质改动） |
| 专家规范校验及本地重新注册 | 本地清单/打包校验通过；宿主侧重新注册未执行（需在专家中心按更新流程完成） |
| 最终候选版本冻结 | C 基线已在提交后干净树重新冻结 |
| 条件允许时独立未见需求对照 | 未执行（条件不具备，结论为尚未验证） |

## 13.5 复核审核发现与修订（本轮审核）

对首轮提交（`5cfa3b2`）按方案和项目目的再次审核后，发现并当场修掉：

| 编号 | 问题 | 修订 |
|---|---|---|
| R-1 | 8 个文件（4 个既有脚本、1 个既有测试、1 个夹具、2 个新增测试）被写成 CRLF，导致提交 diff 含约 4700 行纯换行噪声，违背方案 13.4“Git 差异格式及非预期改动”检查 | 统一恢复/保持 LF；提交后 `git diff 7ea484e` 仅剩实质改动 |
| R-2 | 旧任务 `authorization` 为字符串（如 `"allowed"`）时 `classify_permit` 误判为 `not_assessed`，合法只读任务会被跳过批量 | 兼容字符串授权；新增 `test_string_authorization_remains_compatible`（19 项专项） |
| R-3 | `browser_observer.js` 重复调用 `validateOptions`、`evaluateFactsCore` 带未使用参数 | 删除重复校验与无效参数，行为不变 |
| R-4 | `run_cost` 的 `scope_note` 对 estimated/unavailable 文案不准确；`unit_cost` 循环含未用变量 | 修正文案并清理变量 |
| R-5 | 复核文档与 CSV 中两处用例文件名写错（LIVE-02/12/16 被写成 `test_lh_eff_03`）、C 列仍写“工作树”、13.4“CRLF 仅 JS 测试文件噪声”的表述不实 | 修正 CSV 引用与文档口径（如实写明宿主侧注册未执行） |

审核确认**仍成立的限制（未完成项）**：真实 Token/费用/耗时与独立对照（T5/T6、实验 A/B/D）未执行；REG-059～100 清单缺失无法逐条核对；宿主侧重新注册未执行；任务书文本截断后的条款未执行。原列出的 1038027 回放、E1-02 关系发现、E2-03 逐步中断、E4-02/E4-03 策略复盘已在 §14 补完。**结论口径不变**：相关基础机制已实施并通过本地验证，真实效果尚未通过独立对照证明。

## 14. 本地可完成项补完（2026-12-26）

| 任务 | 补完内容 | 验证 | 仍有限制 |
|---|---|---|---|
| E2-03 逐步执行与现场中断 | `task_pool.StepwiseExecutor` 复用 `plan_deterministic_batch`/`evaluate_batch_progress`；每步 `next_step()` 重算许可；`record()` 拒绝覆盖已写证据；异常/新入口/对象或数据变化/页面变化/结果不明即停；未执行步骤留 `not_run`；异常后意外执行记 `unexpected_executed` | `StepwiseExecutionTests` 3 项通过 | 真实浏览器通道的逐步中断仍需运行时接入核对；批后检查不冒充逐步中断 |
| E4-02 低成本广度发现与重点深挖 | `exploration_runner.review_strategy` 识别五类策略缺口；缺输入记 `unchecked`；`evaluate_stop(..., strategy=...)` 有信号时返回 `stop=false`/`strategy_review_required`/`further_review_required` | `StrategyReviewTests` 3 项通过 | 只识别策略缺口，不代判缺陷或覆盖通过 |
| E4-03 防止过度探索 | `exploration_runner.assess_deprioritization` 逐项核对六类有效条件；成本高、连续零缺陷单独拒绝；重要责任延后标 `deferred_not_dropped=true` | 同上（含成本/零缺陷反例） | 仅判定当前方向优先级，不自动扩范围 |
| E1-02 业务关系发现 | `business_knowledge.discover_relations` 与 CLI `relations`：六类来源合并保留 `sources`/`basis`；全部 `verified_dependency=false`；通用词表单列 `generic_reminders`；缺来源写 `sources_missing` | `BusinessRelationDiscoveryTests` 2 项通过 | 均为待确认候选；历史缺陷模式只作提醒，不作本次缺陷结论 |
| E5-03 历史需求 1038027 | `tests/test_history_1038027_replay.py` 3 项：复制名称与备注持久化两项独立义务经采集转台账分别保留实际值；数据×入口 12 格矩阵保留 11 格未观察且不当缺陷；样本分组确认 known_answer 回归非盲测 | `pytest tests/test_history_1038027_replay.py` 3 passed | 基于样本登记场景构造，非原始历史资料，不得作为独立盲测 |
| E5-03 历史需求 1037937 特别检查 | `tests/test_history_1037937_replay.py` 6 项（合成模拟夹具）：30 条正式任务未执行前不计完成；7 条探索任务全部保留；17 条观察均有候选去向且闭环审计通过；缺授权/禁止写入不越权且不能绑定执行；完整授权下只读与可恢复写入任务均可执行；样本登记为 known_answer 开发样本非盲测 | `pytest tests/test_history_1037937_replay.py` 6 passed | 原始历史资料与执行台账不在仓库；30/7/17 为合成模拟夹具，不是原始历史回放，不得作为独立盲测或检出证明 |

补完后本地回归：全仓 **2073 passed + 493 subtests（98.00s）**；观察器 JS 32 passed；受控交互 16 passed。真实平台对照与独立盲测仍缺条件，未编造数据。
新增 1037937 合成回放 6 项后：全仓 **2079 passed + 493 subtests（106.51s）**。

## 15. 任务书未见部分复核

对分享文件（`lh_shared_20261226_142124.txt`）再次从链接下载核对：文件 67,381 字节、30,000 个字符、2,281 行，恰好在 30,000 字符处止于第 14 章第 13 条中途（“评测必须比较具体缺陷集合、严重程度及已验证影响范围，”），第 14 章第 13 条后半句及其后可能存在的指令条款不在文件内；同目录、下载/桌面/文档及共享空间也未找到其他副本。已见条款（第 1–13 章与第 14 章第 1–13 条）均已对照，剩余未完成项见 §10/§13.4；截断部分未执行、未宣称。

## 结论口径

**相关基础机制已实施并通过对应本地验证，但真实效果尚未通过独立对照证明。** 不得将本轮单元测试、受控页面交互或基线可比较性描述为检出能力提升或成本节省已证明。
