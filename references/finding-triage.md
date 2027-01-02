# 对抗事件与候选复核

定位：对抗批次产生的每个事件（探针执行、故障注入、时序扰动、权限挑战）先入**事件台账**，再从事件中产生**候选**（candidate）进入复核；复核通过的候选才升级为正式缺陷。事件与复核的单文件形态见 `schemas/adversarial-events.schema.json` 与 `schemas/finding-reviews.schema.json`；探针、预算与扰动纪律见 `adversarial-testing.md`，判据登记见 `oracle-contract.md`。

## 事件台账（EVT-）

- **单写者**：主会话统一记录事件台账；采集工具、子代理只提供原始观察，不直接写台账。事件为 JSONL 追加写入，每行一个事件对象。
- 每个事件必含：事件 ID（`EVT-` 前缀）、类型 `type`（probe / fault_injection / timing / permission）、`probe_ref`（指向执行的 `ADV-` 义务）、观察记录 `observation`、证据路径数组 `evidence_paths`、以及**必填布尔 `injected`**——区分自然暴露的故障与人工注入的扰动；注入事件还须能对应到扰动启停记录。
- 事件只记事实，不定缺陷：`observation` 写"观察到什么"，不写"这是产品 bug"。

## 候选状态机（candidate）

事件中值得追查的发现登记为候选，状态机单向推进：

```
raw → triaged → accepted / rejected / unresolved
```

- **raw**：刚登记，只有现象与引用的事件；
- **triaged**：完成聚类与最小化（见下节），写明竞争假设与证据；
- **accepted**：判据（ORC）成立、证据可复核、判定为产品侧问题——**只有 accepted 才可建立正式缺陷（BUG-）**；
- **rejected**：判定为误报、环境/数据问题或判据不成立，写明理由归档；
- **unresolved**：证据不足或判据缺失，暂时无法定性。

**候选与正式缺陷分离**：候选编号不进入 BUG- 台账，也不冒充缺陷计数。`unresolved` 候选**既不计有效缺陷、也不计误报**，保留在分母中并压低结论上限（见 `scripts/adversarial_gate.py`）。复核记录（`finding_id`、`verdict`、`reviewer`、`rationale`、`tie_to_bug` 可空）逐条落 `finding-reviews`，`accepted` 且 `tie_to_bug` 为空视为未闭环——必须补建 BUG 并关联后才能解除门禁影响。

**req_issue 类候选单独分账**：判据来源为 `req_issue`（需求可疑点，见 `oracle-contract.md`）的候选，accepted 后归入**需求问题清单**（关联 REQ-），不建产品 BUG-、不计有效缺陷数——需求问题与产品缺陷是两本账。同一发现若同时违背其它已确认规则，另建产品候选走正常流程；两类候选分别复核记录，不合并销号。

`classification` 使用上游固定机器值，不得自造近义枚举：`requirement_issue`（需求/规则问题）、`product_defect`（产品实现缺陷）、`test_step_error`（测试步骤或数据错误）、`environment_failure`（环境/依赖故障）、`not_a_defect`（已证实非缺陷）。分类只改变归因与分账，不豁免证据、复核或门禁。

## 高风险候选的独立复核

高风险候选（阻断/严重级、涉及写操作或权限、来源单一通道）在 accepted 前必须过**独立复核**，检查项：

- 复核者只接收需求判据、观察证据和复现步骤，**不接收实现者/发现者的根因叙述作为事实**——根因叙述是待验证假设，不是复核输入；
- 核对 `observed_*` 证据、动作窗口（OBS-ACT- 的 before/after 边界）、实际影响和判据来源（ORC）；
- 检查是否把体验建议、需求问题、测试方法问题误报为产品缺陷（三类分账不混）；
- 检查是否保留首败、是否重复计数（同事件被多候选引用）、是否存在未解决的竞争假设；
- 复核结果写入现有 `finding-reviews` 记录（`finding_id`/`verdict`/`reviewer`/`rationale`），**不另建评审真相库**。

**阶段与分账边界**：S2 只留观察事实（位置、状态、可见差异、任务影响线索、证据引用），不预判类别；S3 才按 `classification`（固定五类，不自造新分类）与展示语义裁定。非缺陷不等于丢弃：`not_a_defect` 中有 `observed_*` 依据、观察、`evidence_refs` 且有用户影响（`impact`）的**有证据体验问题**，即使不构成缺陷也单列为**体验建议**（建议/验证方法缺失标“未提供”，不降为排除项）；有建议但缺影响或事实依据不足的留作**风险（待补证）**并写明缺什么；显式 `preference_only:true` 或 `disposition:preference` 的纯偏好才排除；其余需求/环境/步骤问题沿用原分类。展示字段 `location/observation/basis/impact/suggestion/priority/verification_method/evidence_refs` 从正式 complete 校验到 HTML/门面/manifest 保持一致，缺项如实标"未提供"不编造；建议与风险都不计入确认缺陷、不影响验收结论，也不重复列入非缺陷表。遮挡导致无法操作等有依据的失败按缺陷或客观异常处理，不得降为建议。同根因多处表现按显式 `root_key`/`defect_ref` 归组只计一次并保留影响范围，不按文案相似合并。

**规则-读回与异步终态裁决（LH-OBJECTIVE-01 二轮）**：明确适用规则（`applicable=true`、原文/来源、无歧义/冲突、可比较预期）与同对象/字段/版本范围独立读回（`independent=true`、有证据）矛盾时，用 `observation_review.adjudicate_rule_readback` 裁决为 `confirmed_conflict` 并带 `rule_readback` 证据；规则歧义、证据不足、范围/独立性不足、规则冲突或读回冲突只返回 `pending_counter_evidence` 与反证动作，不盲升，`phase_gate.check_adjudications` 拒绝未证实的缺陷升级。异步查询/操作未等到同一 `operation_id` 终态前，旧结果不可判失败；超时无终态记待核实；仅终态失败（或终态成功后旧结果覆盖终态/结果不符）可判失败；固定睡眠与重复写为无效证据（`async_query.py` + `scan-collection`/`phase_gate` 校验）。

**确认缺陷支撑（R2）**：确认缺陷在 `defect_support` 显式声明依据：`kind=explicit_rule` 须带规则原文 `rule_text`、来源 `rule_source`（`applicable=false`/歧义/冲突不成立），或 `kind=business_necessity` 须带业务必要性 `necessity` 与证据（`evidence`/`evidence_refs` 或已有证据）；预期仅推断（如刷新/重登后入口消失但仍可直接访问且需求未规定保留入口）标 `kind=inference`（或顶层 `inference_only=true`），转待确认/风险并保留事实观察与证据，不得按确认缺陷交付。`phase_gate.check_adjudications`/`check-adjudication` 与 `delivery_bundle` 交付入口拦截明确仅推断或支撑不全的确认缺陷（`defect_support_inference_only`/`defect_support_incomplete`），展示层转「待确认」且保留事实证据；明确需求约定的对比度不达标（如需求写明 WCAG 4.5:1 实测更低）仍可判缺陷，纯建议不升缺陷。**新任务必须加 `--require-defect-support`**（`check-adjudication` 与 `complete --phase adjudicate` 复用同一开关）：确认缺陷未声明 `defect_support` 或支撑为空同样拦截（`defect_support_missing`/`defect_support_incomplete`），违规项保留 `preserved_facts` 事实快照并提示补规则/业务必要性依据或转待确认；建议与风险不受影响；不传开关的历史记录保持原行为兼容。可照用命令：

```bash
python scripts/phase_gate.py check-adjudication <workspace>/03-adjudicate/findings.jsonl --require-defect-support
python scripts/phase_gate.py complete <workspace>/phase-state.json --phase adjudicate --session <当前会话> --findings <workspace>/03-adjudicate/findings.jsonl --require-defect-support
```

## 聚类与最小化

- **保留原失败与全部样本**：聚类不覆盖原始记录；重试波动保留每次结果，不撤销首败。
- **同文案不同原因不合并**：现象相似但触发路径、角色或状态不同的候选分别保留；文案相同不等于同根因。
- **无法证实同根因只标疑似重复**：没有共享组件、共享判据或可复现的共同条件的，只能标"疑似重复"并注明怀疑依据，不得直接合并销号。
- **最小化不得删除必要前置**：缩减复现步骤时保留必要角色、并发顺序与前置数据；删掉这些前置使问题消失，等于没有最小化。
- **缩减失败不撤销首败**：最小化复现失败时，原失败记录与候选保持原状态，另记缩减结果；不能以"缩不出来了"推翻首败。

## 观察—预期—归因分列与翻案同步（v2.7.1 R12）

候选/问题记录必须把三件事分开写，不得用归因代替观察，也不得把尚未验证的归因写成已确认缺陷：

| 列 | 写什么 | 约束 |
|---|---|---|
| 观察（observation） | 实际看到的事实：请求/响应、读回值、错误消息、状态 | 只写可复核事实，不写"服务端故障/未持久化"这类判断 |
| 预期（expected/oracle） | 预期依据的来源（REQ/AC/contract/invariant/req_issue 或对照结果） | 无来源的推断不得作为判据；探针判据必须能证伪预期 |
| 归因（attribution） | 原因假设 + 状态：`confirmed`（有隔离对照证据）/`pending`（待核实）/`retracted`（已撤回） | 只有 confirmed 可写"缺陷/故障"；pending 写"待服务端确认"；推演/单次现象不得升 confirmed |

**翻案同步纪律**：任何判据或归因被推翻时（如原"行为探针"判据不成立、原"服务端故障"实为参数格式错误），① 在复核台账写明原判据为何失效（不删除历史）；② 写 `retractions.json`：

```json
{"retractions": [{"id": "R-01", "source": "E-16", "finding_ids": ["P-01"],
  "retracted_criteria": ["原判据原文片段"],
  "note": "被撤回原因与修正后的观察/归因"}]}
```

③ 问题审核表、报告、受限清单从同一裁决记录派生并全部改写——只有紧邻"已撤回/已作废/翻案"等披露标记的更正说明可保留旧判据原文，其他出现位置按"仍引用已撤回判据"论处；④ 交付前跑 `delivery_reconcile.py --issue-table ... --report-html ... --restricted ... --retractions ... --enforce` 机械检查残留。

**原始发现去向**：复核台账每条原始发现（E-xx）须在 `dispositions.json` 登记去向——展示（→问题编号）/合并（→目标条目）/排除（写明理由）；交付前用 `delivery_reconcile.py --review-log <复核记录.csv> --dispositions <dispositions.json>` 核对，未登记或无目标即缺口。发现清单必须从台账全量映射生成，不靠人工挑选。

## 固定情形的最小验证判据（命中才读，不逐条全跑）

以下只约束遇到相同现场时的下一步验证与取证，不要求列清单式全测，也不把期望动作写进待测输入；先基于现有输入独立产出，再补充新观察或知识并比较下一步是否更有区分力。

- **批量提示成功但少一项 / 总数相同但一项重复**：操作前保存对象集合；操作后核对成功、失败、缺失、重复与最终明细，按业务标识及必要重复次数判断，不看提示、HTTP 成功或总数。
- **复制新增后缀，旧默认行为与自定义分支并存**：同对象检查列表和重开详情，验证改副本不影响源；核查设计有而需求未写的目录状态，不按旧摘要或新日期直接判错。
- **筛选后导出，文件存在却来自另一对象**：从入口、范围提示、生成反馈到文件对象、筛选条件与内容可用性逐段核对；复用 `scripts/result_check.py`，无法定位时记缺证，不只验下载或以首段/A1 定位。
- **窄屏操作按钮被遮挡，同页组件风格不一致**：S2 留视口、截图、影响与正常对照；S3 按可复现影响区分缺陷、客观异常与体验建议；不把所有视觉问题降为建议，也不把审美偏好报缺陷。遮挡致无法操作按缺陷或客观异常。
- **同一异常分别出现在列表和详情**：先锁定对象与版本，做一次能区分显示层还是持久化的验证；相同证据归并位置，根因未证实只标疑似重复，不重复报告，也不把同源两处展示当独立证据。
- **未见过的跨角色任务且无外部库**：先推导接收方最终能否使用、旧权限是否应保持、失败能否恢复；缺角色或接收方证据就标未验证，不因无库停工，也不假装已观察接收方。

一次主路径操作可同时观察功能、交互反馈、布局和状态恢复；新疑点下一步必须能区分解释。正式 TC、探索与专项引用同一证据时保留各自判据，不重复统计发现；无依据猜想只作候选，S3 可推翻初始解释。

## 与门禁的关系

事件与复核数据是对抗补充门禁（`scripts/adversarial_gate.py`）的输入：accepted 的 blocker/major 未闭环候选把结论上限压到"不通过"，存在 unresolved 候选压到"待核实"，必选高风险 SURF 无对应已执行探针同样压到"待核实"。复核 JSONL 为追加写入，同一候选多条记录时**判定只认最新一条**（追加顺序末条为准）——历史记录既不永久压上限，也不能盖住新裁定；`adversarial_gate` 与 `attack_coverage` 的折叠口径一致。报告呈现口径见 `output-templates.md` 的对抗门禁呈现。
