# 交付模板与最小输出契约

按任务规模使用下列模板，少量用例可在回复中完整呈现，大规模任务按用户需要交付文件。用户未要求文件时不强制创建文件。模板中的字段名不是已测结果，不得复制为实际结论；空项填“未知/未提供/不适用及理由”。

## 0. 四类交付导航

先给范围限定结论、关键遗留风险及影响面/建议动作，再按四类列出已有内容的定位、版本/轮次和当前状态。小任务用本回复小节即可；大任务链接现有文件和记录，不要求新建四份文件或重复抄写数据。

| 交付入口 | 读者要找到的内容 | 状态边界 |
|---|---|---|
| 测试用例 | 用例表/设计JSON、需求与AC来源、前置数据、执行结果与证据位置 | 分开“设计完成”和“实际执行”；缺环境时明确NOT_RUN/BLOCKED |
| 缺陷报告 | 本轮已证实问题、复现与证据、缺陷状态及待归因项 | 仅设计时写未执行、未形成实测缺陷；已测无发现则限定范围；未知台账不当零缺陷 |
| 回归清单 | 原问题复测、关联旧功能、所选TC/执行入口、必选与排除理由、结果及未测风险 | 清楚区分待执行计划与已有复测证据，不以清单存在代表回归已通过 |
| 自主攻击假设与游离观察 | `ATK-` 攻击假设、`OBS-` 游离观察、密封状态、处置去向 | 假设是待验证命题而非结论；未关联 TC/AC 不构成排除理由 |

基础资料和口径按具体字段标注：规则→REQ/AC及来源；输入→数据引用/准备方法；运行→版本/环境/时间；结论→本轮证据及观测范围。派生视图不复制修改规格。需要数值统计时给公式、分子分母和轮次，不手填过期数字。攻击指标（探针数、有效缺陷、误报、未裁定、风险覆盖）取 `attack_coverage.py`/`adversarial_gate.py` 从已有记录自动统计的 `stats`，不要求每轮另填汇总；但真实高风险与显式专项范围探针仍必须实际执行留痕。

### 第 4 类：自主攻击假设与游离观察（ATK- / OBS-）

第 4 类与前三类平级，独立成表：它承载**不依附于任何 TC/AC** 的发现——攻击假设（`ATK-`，待验证命题）与游离观察（`OBS-`，执行中撞见但未进任何用例的现象）。这类内容过去只能塞进用例备注或风险清单，结果是"打到了但记不下来"，或被当作不合格的用例删掉。

| 字段 | 必填 | 说明 |
|---|---|---|
| 假设/观察 ID | 是 | `ATK-` / `OBS-` 前缀 + 稳定标识；跨轮次引用不变号 |
| 类型 | 是 | 攻击假设 / 游离观察 |
| 触发条件 | 是 | 什么输入、状态或时序会触发 |
| 所挑战的默认预期 | 是 | 被挑战的是哪条"正常应该成立"的预期 |
| 若成立的影响面 | 是 | 功能 / 数据 / 权限 / 体验 / 其他 |
| 严重度 | 是 | blocker / major / minor / 待评估；"待评估"合法，不得留空 |
| 范围归属 | 是 | 本次验收范围内 / 范围外 / 待复核。归属待复核时不得直接按范围外处理 |
| 是否关联 TC/AC | 否 | 关联则填 ID；**不关联不构成排除理由**——未关联只是尚未固化 |
| 验证状态 | 是 | 未执行 / 执行中 / 命中 / 未命中 / 无法验证 |
| 验证路径 | 是 | 怎么验的：实操步骤、场景推演、代码走读、留待后续均可。"未执行"时写明打算怎么验 |
| 证据引用 | 是 | 命中的证据定位；未执行时写"待产生" |
| 若未命中 | 未命中时必填 | 三段式：①**扰动构造**——输入/序列/注入/时序，做了什么扰动；②**判定依据**——来自哪条 REQ/契约/不变量，读回了哪个独立通道；③**锐度段——按轨道必填其一**：<br>`linked_tc` 非空**且该 TC 的断言已进入 `assertion_mutation.py` 输入** → 填变异结果；<br>`linked_tc` 非空但无对应断言输入 → 写"不适用（该 TC 无变异断言输入）"，改填独立通道读回 + 扰动强度；<br>独立 ATK → 直接填独立通道读回 + 扰动强度。<br>**①和②必填；③按上述轨道必填其一，不允许整段留空。** 其余状态留空。对应"缺少证据不是放弃的理由" |
| 处置建议 | 是 | 转缺陷 / 需跟踪 / 已排除（附排除理由）/ 待固化 |
| 密封状态 | 是 | 已密封 / 已开封（记密封包提交时间） |

**零条目也要说明**：若本轮判断不存在值得前置登记的攻击假设，在本类说明区写明"为何"。**零条本身不是问题，未解释才是问题**——不设数量要求，脚本不检查条目数量或文本非空。

**范围归属的判定顺序**：先看它是否影响本次验收范围，再看它是否阻断验收成立。归属不明先列待复核，不得为让结论好看而直接归为范围外。

## 0.1 前置与数据就绪记录

| TC/批次 | 目标版本/角色/初始状态 | 具体数据或引用 | 准备方法/归属标识 | 来源/日期或版本/假设 | 就绪状态及依据 | 恢复/清理条件 |
|---|---|---|---|---|---|---|

按 `specification-contract.md` 检查实际可复跑性。已就绪/未就绪/待核实是准备状态，不是执行结论。只对需要修改状态或产生数据的项记录恢复/清理方案，不机械要求所有纯读取用例都有回滚脚本。

## 0.2 待补清单

| GAP ID | 缺少的规则/资料/能力 | 影响REQ/AC/TC | 可继续执行的部分 | 提供方或待指定 | 补齐方式 | 恢复检查与完成条件 | 当前状态 |
|---|---|---|---|---|---|---|---|

将缺规则、缺账号/数据、缺环境、缺证据和缺工具分开描述。未知责任人写待指定；有缺口不自动认定产品缺陷。补齐后检查版本与初始状态，按需新建轮次再复测，不能把待补条目关闭就当关联TC已通过。

## 0.3 首屏事实（取自台账摘要，不手写推断）

首屏的**技术结论上限、完成范围、必查项状态、限档原因**四项，统一取自
`execution_ledger.py summary` 输出的 `headline` 字段（`schema=ledger-headline/1`）。
`render_report_html.py --summary <台账 summary>` 消费的是同一份事实；
手写交付物必须逐项沿用同一份数值，**不得另行推断**——各算一次必然漂移，
而漂移方向通常是报好看的那个。

交付所需的根 `ledger-summary.json` 由本轮台账直接落盘，不要从 stdout 手抄：

```bash
python scripts/execution_ledger.py summary <本轮目录> <cases.json> <context.json> \
  --out ledger-summary.json
# 已有摘要且确认要刷新同一交付文件时：
python scripts/execution_ledger.py summary <本轮目录> <cases.json> <context.json> \
  --out ledger-summary.json --force
```

`--out` 缺省独占新建，已存在时拒绝覆盖；`--force` 才允许原子替换。stdout 仍打印同一份完整 JSON，统计口径不变。多轮工作区中，根摘要的 `round_id`（及 `baseline.round_id`、`design_hash`、`context_hash`、`current_context`）必须与唯一所选轮次的 `baseline.json` 和事件 `round_id` 一致；`delivery_bundle.py [--round <round_id>]` 只登记所选轮次并在 build/verify 时重算绑定。未声明轮次且只有一份旧台账/旧摘要时保持兼容；多轮无法唯一确定时判 `summary_round_ambiguous`/`summary_round_missing`，不得把多轮 events 混合登记。`--round` 只收窄台账选择，不能替代摘要自身的轮次声明，也不能覆盖已声明的不同轮次。

| 首屏项 | 取值来源 | 写法要求 |
|---|---|---|
| 技术结论上限 | `headline.verdict_ceiling` | 与台账 `verdict_ceiling` 同值，不得按印象改写 |
| 完成范围 | `headline.completion_scope.text` | 写清计划数、已执行数与未执行/阻塞/跳过数 |
| 必查项状态 | `headline.required_checks[]` | 逐项列出（label/status/detail），状态三取值：通过 / 受限 / 缺失（均由台账事实机械判定，不设"未知"；detail 里写明「未单独提供、由三阶段闸门承担」的条目属通过，但该说明须原样保留） |
| 限档原因 | `headline.limitation_reasons[]` | 逐条列出 code 与说明，一条不许省 |

- **输入盘点与测量证据缺口也要上首屏**：`inventory_unconsumed`（材料在场但未登记处置）属限档原因，须逐条列出；探索 gate 的 `measurement_gaps`（视觉/无障碍 PASS 缺结构化测量产物）、`keyboard_recorded=false`（缺 `EXP-KBD-` 键盘遍历）与 `signal_probe.missing`（未命中升级信号却无 `EXP-SIG-` 抽样复测覆盖）同样列入。四者不得被概括成「已做 UI 检查 / 材料已核对 / 已确认无需升级」——它们恰恰表示没做、没测或没看。信号复测通过时首屏仍须带 `signal_probe` 的抽样规模（`page_units`/`sample_size`）；`pool_exhausted` 或 `orphan_probed` 非空时必须照抄 `coverage_note`——前者说明盘点页面本就少（缺口在盘点），后者说明复测指向没盘点过的页面，两者都不能写成「已抽样确认无信号」。

- `headline.completion_scope.can_claim_readonly_complete` 为 true 时**方可**写「只读范围内已完成」；为 false 时不得写——授权限制不能替代未完成的必查项。
- **摘要缺 `headline` 字段**（旧摘要）时，首屏须显式标注「台账摘要缺首屏事实字段，限制因素由报告渲染器推断」，并按渲染器推断口径给出；不得静默按推断口径出首屏。
- **限档原因的档位口径（B1，`phase-verdict-check/2`）**：缺证据类缺口（attack/exploration/采集/假设/回归/路由误配）呈现为「结论上限压待核实 + 未覆盖范围 + 补正命令」——补正命令取 `check-verdict` 输出 `limitations[].remedy`，不另手写；只有 block 档（阶段未完成/未批范围变更/交接未消费）才呈现为「拒绝出具结论」（`blocking_reasons`）。两类在报告中分账，不得混写成一种。
- 报告中另有各数据集门禁自身的判定（如「门禁自身结论上限」）。那是门禁单项结论，**不是**技术结论上限；两者冲突时以首屏为准，并写明差异原因。
- **「已声明阻断」与「未覆盖」必须分栏（v1.55 R7，headline/2）**：首屏消费 `headline.blocked`（faces：面名/原因/替代通道）与 `headline.uncovered`（items：来源+条目），两栏各配计数，**禁止混列**——额度任务的自充值、访谈任务的录音转录都是"已声明阻断"，被外部读者当漏测提出即属呈现失败；`headline.blocked` 数据来自 baseline `blocked_faces`（R8）。
- **逐类适用性结论表（v1.55 R10）**：报告须按 `applicability` 九类（functional/security/performance/accessibility/compatibility/visual/reliability/usability/content）逐类给一行结论——类名｜裁定（applicable/not_applicable/insufficient_evidence/deferred）｜本轮结论（已验/未验/不通过/未测）｜一句说明｜证据指针。缺类即交付不完整；"这次只测了功能"式的交付（访谈实测：摘要 8 个功能域、四类视角无声消失）不得再出现。
- **`headline.schema` 与渲染器要求不符**（旧版或更新版摘要）时，渲染器一律回退推断并在首屏标注版本不符，不按当前口径硬读旧字段——字段语义会随版本变，硬读会得出"看起来合规"的错结论。手写交付物同样不得引用版本不符的摘要数值。
- **关键结论旁标注证据边界**：结论叙述区分直接观察事实、尚未验证的解释与缺失证据及其限制——单一场景或分支的通过只支持对应范围的结论，不得外推为整体（如"某停机条件触发"不等于"状态机全部行为已验证"）。统计值与技术结论上限仍取既有台账与门禁，解释性文字不得抬高上限；不强制新增固定章节，简单任务一句话写明即可。

## 0.4 产物与消费脚本对照

同一流程阶段的"结论"有多份产物，字段集互不兼容；写错文件往往不报错，只会静默产出空结果。落盘前按下表确认目标文件与消费方。

| 阶段 | 产物文件 | 字段集要点 | 消费方 |
|---|---|---|---|
| 采集 | `collection.jsonl` / 台账 `events.jsonl` | 只写观察，禁止判定字段 | `phase_gate.py scan-collection`、`attack_coverage.py --ledger` |
| 定性 UI 放弃清单 | `ui-handoff.json` 或字面量 `not_applicable` | 每条 view/item + criterion_source（判据来源）或 not_evaluable_reason（v1.55 R4；v1.56 S8 收紧：裸 criterion 不算判据）；**报告须逐条列出放弃项**，不只给计数 | `phase_gate.py complete --ui-handoff`、`revise --ui-handoff`；报告「转人工通道清单」 |
| 门禁缺席结论 | `gate-absent-check` 输出 | absent 列表 + `verdict_ceiling_suggestion`（v1.55 R9） | `scripts/gate_absent_check.py --dir --enforce`；self-check 交付前问 1 |
| 对抗计划 | `adversarial-plan.json` | `SURF-` 风险面与 `hypothesis` | `attack_coverage.py --plan` |
| 对抗场景 | `adversarial-scenarios.json` | `SCN-ADV-` 三类（cross_module/operation_sequence/state_bypass）、`sequence≥2`、cross_module≥2 SURF；id/note 带设计场景 ID 前缀作回链（约定见 case-data-contract.md「对抗场景回链」） | `adversarial_data.py --scenarios`、`adversarial_gate.py --scenarios` |
| 攻击覆盖结论 | `attack-coverage.json` | `verdict_ceiling` / `gaps` / `notices` | `phase_gate.py complete --attack-coverage` |
| 判据形式交叉表 | `oracle-cross.json` | `method`×`oracle_source`×`ORC.source` 分布 + `observations`；只披露不压档，不新增 oracle_kind 字段 | `gap_view.py --oracle-cross`、报告 |
| 残余风险声明 | `residual-declaration.json` | `items:[{id,status}]`，status∈unbroken/broken/not_verified | `attack_coverage.py --residual-declaration` |
| 探索清单 | `exploration.json` | `schema_version` / `context` / `items[]` / `attribute_rulings` | `exploration_state.py`、`phase_gate.py complete --exploration` |
| 探索门禁结论 | 探索清单输出的整份报告（含顶层 `gate`） | `gate.verdict_ceiling` / `missing_views` / `thin_views` / `view_cells` | `phase_gate.py complete --exploration`、`render_report_html.py --dataset` |
| 统一缺口视图 | `gap-view.json` | 三类分账（`uncovered`/`unconfirmed`/`not_applicable`）+ `req_issue_candidates` + 归因反查（`attributions`/`attribution_gaps`）+ `frontier`；另含 `coverage_status`/`missing_sources`/`sources_present` 与 `dirty_case_ids`/`pending_dirty_case_ids`/`dirty_case_resolutions`；`verification_routing` 为逐缺口验证路径提示（先主体补证、条件满足才升级专项，只提示不判定不压档；`routing_basis` 标明 structured/blocking_fact/keyword/fallback_main_judgment）；`gap_id` 由来源门禁+种类+目标稳定派生 | `delivery_bundle.py`（可选角色 `gap_view`）、报告「发现缺口」；dirty 复核可选 `--execution`、`--phase-state`、`--dirty-dispositions` |
| 裁决条目 | `findings.jsonl` | `classification` / `evidence_grade` / `page_observed` / `observed_*` / `screenshots[]`（产品缺陷应附，路径相对工作区，如 `evidence/shots/F-001-1.png`；确实无法截图的在 symptom 写明原因） | `phase_gate.py check-adjudication`、`delivery_bundle.py`（内嵌到交付门面） |
| 候选复核记录 | `reviews.jsonl` | `finding_id` / `verdict`（accepted/rejected/unresolved），须配 `--events` | `finding_summary.py --reviews` |
| 运行时能力探测 | `runtime-capabilities.json` | 五通道三态 + `reason`/`recovery`（`runtime-capabilities/1`） | `exploration_runner.py` 队列过滤；探索清单 `blocked_reason` 依据；报告「能力边界」段；交接包 `runtime_diagnostics` |
| 运行时 manifest | `runtime-manifest.json` | 已存在资源声明 + `read_only_budget`（`runtime-manifest/1`）；环境声明不是放行凭据，不写进 `approval` | `runtime_probe.py`、`exploration_runner.py` |
| 批次编排计划 | `batch-plan.json` | `ready_queue`/`queue_state`（ready/承认/阻塞三态）/`budget`/`stop_conditions`（三条收敛 `queue_empty`/`increment_zero`/`budget_exhausted` + 安全联锁 `side_effect_pending`）/`reconcile_items`/`writeback_commands`（发射模板）/`honest_exits`（`batch-plan/1`） | Agent 批次执行、报告「未探索前沿」 |
| 预算账本 | `budget-consumption.json` | 三口径累计 + `auto_approval` + `auto_judgements`（每次判定都记，含 auto=false）+ `recorded_through_seq` 水位线（`budget-consumption/1`） | 交接包 `runtime_diagnostics`、`autonomy-result.md` 指标源 |
| 循环状态与日志 | `loop-state.json` / `loop-log.jsonl` | 每轮 `new_executions`/`new_case_ids`/`new_surf_ids`/`method_counts`/`new_fail_count`/`oracle_executions`/`unregistered_expansion`/`unknown_adv_ids`/`amendment_required`/`surfaces_missing`/`obligations_missing`/`queue` 三态/`budget`/`stop`/`convergence`/`requires_human`；`n_zero_rounds` 与 `plan_hash` 首轮写死，`--plan` 必填，作废轮须 `--resume-after-human` 才可推进（`loop-state/1`、`loop-log/1`） | 有界自迭代的停机核对、覆盖扩张与检出披露、留档复算 |
| 风险假设清算 | `assumptions.json` | `reviewed` / `items[].result`∈confirmed/refuted/open | `phase_gate.py check-verdict --assumptions` |
| 回归影响面 | `regression.json` | `changed_areas` / `candidates[].basis` / `no_impact_reason` | `phase_gate.py check-verdict --regression` |

`gap-view.json` 的 `coverage_status` 只按 coverage/state/exploration/attack/change_impact/cases 六类基础来源判定：六者均以非 `None` 载荷提供为 `complete`，否则为 `partial`；`cases:{}` 是已提供的空对象，不等同于 cases 文件缺失。`oracle_cross` 与 `attribution` 是可选增强，不影响该状态。`counts.total` 始终只是本次实际聚合的条目数；`partial` 时“未知不等于0”，不得把该数当作完整缺口数或零缺口结论。未提供 change_impact 时，视图会明确提示在有设计修订时用 `change_impact.py`（必要时 `--prev-design`）重算，不把“未分析变更”当成无回归义务。coverage 矩阵的 `design_basis` 现含精确 `design_hash`；若 coverage/state/exploration/cases 自带的哈希与 change_impact 不一致，会列入 `stale_design_basis`/`design_hash_mismatches` 并提示重算，但不自动新增 dirty、不改变 covered 或缺口分账；旧产物缺哈希时不武断判定过期。

`dirty_case_ids` 永久保留原始标脏事实，只有 `pending_dirty_case_ids` 生成 `dirty_case_rerun_pending`。执行台账 outcomes 现含 `pass_fail_attempt_ids`、`last_pass_fail_status`、`last_pass_fail_attempt_id`、`last_pass_fail_at`（均来自有效 FINISH 事件）。在 `baseline.design_hash` 与标脏 `design_hash` 一致且未明确 `compatible=false` 时，可把最近有效 PASS/FAIL 记为 `rerun_done`；没有精确哈希时，也可用带时区的 `dirty_marked_at` 与 `last_pass_fail_at` 严格比较先后，相等/更早/时间不明均不认可。FAIL 同样表示重跑义务已执行，但不抹掉首败/缺陷历史。`--dirty-dispositions` 接受 `case_id→{status: rerun_done/deferred/amended, reason, evidence?, attempt_id?}`：`rerun_done` 必须提供可核验的 `attempt_id` 或 `evidence` 引用，不能只凭自报状态；deferred/amended 必须有非空原因和显式批准。引用会如实披露，正式证据完整性仍由执行台账校验。`--phase-state` 只消费 amendments 中通过 `case_id`/`case_ids`/`linked_case_ids`/`dirty_case_ids` 显式关联、有原因且已批准的记录，不解析 note 猜测关联。上述关闭仅针对 dirty 待办，不新增 dirty→covered 规则，也不改变任何门禁上限。

`findings.jsonl`（裁决结论）与 `reviews.jsonl`（候选复核记录）字段集不同：前者供 `check-adjudication` 做诚实性校验，后者供 `finding_summary.py` 聚类。用错文件不会报错，只会聚出 0 簇。高风险候选的独立复核检查项（复核者只收判据/证据/复现步骤、核对 `observed_*` 与动作窗口、三类分账不混、首败保留与重复计数检查）见 `finding-triage.md`「高风险候选的独立复核」；报告呈现复核结果时引用既有 `reviews.jsonl` 记录，不另建评审真相库。

## 1. 新需求分析

| REQ ID | 来源 | 新增/修改点 | 旧行为→新行为 | 角色/入口/开关 | 业务规则 | 影响模块 | 确认状态/歧义 |
|---|---|---|---|---|---|---|---|

列出范围、测试目标、优先级、目标环境、已知版本、假设和排除项。需求缺失时说明哪些只能按常规可用性检查，不能宣称符合业务要求。

## 1.0 测试计划与阶段条件

复用现有范围与基线，小任务用简短记录，不要求独立文档或额外等待审批。

| 目标/范围与排除 | 风险与策略/测试批次 | 环境/数据/外部依赖 | 工作量依据/真实排期或待协调 | 参与人或待指定 | 进入/停止/恢复/完成条件 | 交付入口 |
|---|---|---|---|---|---|---|

区分“设计完成、执行记录已交付、技术验收通过”；条件及结果按methodology.md与execution-evidence.md，不降低必选AC判据以满足期限。

## 1.1 功能点与场景覆盖

| 业务域 | FUNC ID/功能/说明 | FP ID/功能点/说明 | REQ ID | 涉及接口及来源 | 局部风险/覆盖缺口 |
|---|---|---|---|---|---|

| SCN ID/目标 | 涉及 FP | PATH ID/路径类别 | 路径及预期结果 | AC/TC | 不适用理由/待确认 |
|---|---|---|---|---|---|

复杂流程可附业务流程图或状态图，图节点映射 SCN/PATH ID。覆盖检查先于大量详细用例，评审与画图按复杂度及已有授权裁剪，不机械增加等待。

## 1.2 业务风险、组合与断言复核

按methodology.md逐项选择适用风险，复用既有ID。小任务在用例备注记录即可，复杂任务用下表；这是专家内容检查，不是新增自动校验器。

| 风险引用/触发依据 | 关联REQ/FP/SCN/PATH | 可能失效及业务影响 | 风险等级及依据 | 组合维度/具体取值/约束 | 已选TC/未选及理由 | 观测与能力缺口 |
|---|---|---|---|---|---|---|

| TC/断言 | 预期来源/版本/确认状态 | 独立比较依据或业务不变量 | 实际观测入口 | 时间窗/误差及来源 | 变更漂移检查 | 满足/缺口及处理 |
|---|---|---|---|---|---|---|

风险未证实前仅为假设，不进入已证实缺陷数；不可达组合须说明业务约束。数量对账、权限拒绝后的零副作用、重复事件只处理一次等判据需引用本次规则，不能把经验示例当需求。字段放manifest或关联TC的说明，不改变现有JSON设计schema。

## 2. 验收与追溯矩阵

| REQ ID | AC ID/必选/通过标准 | SCN ID | TC ID/必选组合 | 实现入口/步骤定义 | 资产状态 | 执行状态/归因 | RUN/证据 | 业务确认 |
|---|---|---|---|---|---|---|---|---|

资产状态使用“已找到/未找到/待核实”，执行状态遵循 execution-evidence.md，业务确认使用“待业务确认/已签收/未接受”。未找到仅表示本次检索未命中，注明检索范围；不写“没有做”。

## 3. 用例表

| TC ID | 需求/AC/场景 | 标题 | 优先级/必选理由 | 套件/链路模式 | 角色/前置 | 具体数据 | 步骤 | 预期与业务断言 | 观测入口/清理 |
|---|---|---|---|---|---|---|---|---|---|

用例多时按主链路、边界、异常、权限、状态拆组。复杂多步场景可表格列摘要，另列完整步骤；不能为省篇幅删掉预期或数据定义。没有自动化资产时用同一契约记录浏览器人工式执行。

### 3.1 验收条件的负面场景（解释性）

**每条验收条件都要交代它"怎么坏"**——考的是有没有认真想过它会坏，不是填了几个格子。

| AC ID | 正常路径用例 | 负面场景（解释性） | 预期失效方式或未破原因 |
|---|---|---|---|

三种合法写法，任选其一即可，**不要求数量、不设非空校验**：

1. **已实际验证**：写了针对该 AC 的负面用例并已执行，填预期失效方式与执行结果（关联 TC）。
2. **已尝试未破**：构造了扰动但没有打破，填尝试了哪些扰动、以及为什么认为它没破（缺少证据不是放弃的理由，是继续找的理由）。
3. **不适用并说明理由**：判断该 AC 不存在有意义的负面场景，写明理由（如"纯数据映射，负面等价于输入校验，已由 TC-xxx 覆盖"）。

**解释成立即通过，不解释不通过**。脚本不校验本表的条目数量或文本非空——检查它是否有意义的是人工复核，不是机器填空。这与"不强制凑满二十类测试、不按固定配比判断质量"的既有口径一致：把压力从"凑够格子"转向"认真想过它怎么坏"。

## 4. 套件选择与变更回归

| 套件 | 目标 | 选中 TC | 选择依据/变更→依赖→旧功能 | 环境/前置 | 时间预算/实际耗时 | 未选项/风险 |
|---|---|---|---|---|---|---|

冒烟与全量回归分开报告；新需求功能集为主。多个套件可引用同一 TC，但汇总按唯一 ID 去重。

传递影响另列直接变更REQ、受影响REQ、每个变更源的传播路径、依赖边来源、关联TC、已设计但仍需本轮回归项、无覆盖/未知依赖缺口。用methodology.md中的change_impact.py生成候选，不改变全范围验收分母；缺图不等于没有间接影响。

回归资产台账另列：TC ID、资产版本、应用版本范围、脚本/手工步骤路径、数据与角色、责任人、可重复执行入口、CI job/触发条件（无则人工入口）、最近 RUN、维护状态及废弃原因。

## 4.1 兼容性选样与结果矩阵

| 组合ID/选择依据/必选 | 系统及版本 | 浏览器及版本/内核 | 视口/实际设备或模拟方式 | 角色/开关 | TC/独立RUN/轮次 | 实际结果/证据 | 未测缺口及影响 |
|---|---|---|---|---|---|---|---|

仅列实际确认环境，模拟方式须显式标注。每个组合独立绑定上下文，复用TC，不复用其他环境的PASS。矩阵计数与整体TC计数分列；缺真机、目标浏览器或支持范围时保留待核实，不能由桌面缩放推导移动端兼容通过。

## 5. 执行记录

RUN 元信息：目标、环境、版本或不可得声明、开始/结束时间、工具与命令、角色/数据、依赖模式、范围及数据残留。

| RUN/TC/attempt | 前置检查 | 动作/命令 | 预期 | 实际/业务断言 | 状态 | 归因/波动标记 | 证据定位 |
|---|---|---|---|---|---|---|---|

截图、视频、trace与审计报告仅列真实生成且已归档的附件路径；宿主只允许写受控目录时，复制到证据目录后列出，并附文件指纹。报告不携带登录凭证。无失败时仍给未测项与边界，不用“全部正常”省略范围。

**业务交付产物核验披露**：承诺含下载/导出/统计/打印的 TC，收尾按四层分开写——①操作成功（页面提示/接口返回）；②产物取得（文件真实落地+归属核对，`result_check.py` 输出的 sha256 与 `artifact_identity` 结论）；③目标字段核验（`result-check/1` 的 `matched/mismatch/unresolved` 逐项结果与 `where` 定位）；④用户需求满足（综合前三层与需求承诺的判断）。页面覆盖与产物覆盖是不同维度，不替换现有分母；未核验项写明原因（工具限制/依据不足/范围超限），不合并进通过率。

## 5.0 截止快照与关闭证据

快照元信息：as_of及原始时区、目标版本/规格/环境/角色/开关、采用的正式轮次、缺陷状态来源时间、计数公式、证据内容核验范围及不足。

| 记录ID/TC/轮次 | 完成时间及上下文 | 纳入/排除/待核实及理由 | 原始状态/当前汇总 | 证据引用/文件一致/内容核验层次 | 关联缺口 |
|---|---|---|---|---|---|

| BUG | 关闭声明/状态时点 | 原TC及必要回归 | 修复版本/环境 | 合格RUN/attempt | 业务断言与证据核验 | 关闭核验结果/缺口 |
|---|---|---|---|---|---|---|

按execution-evidence.md筛选，整轮summary不冒充as_of历史结果；原首败和波动规则保留。证据位置不等于内容核验，缺陷closed字段不等于关闭已核验。不自动访问外来URL或执行附件命令。

## 5.1 阶段进度与恢复记录

| round/规格哈希 | 目标版本/环境/角色/开关 | 计划/有效执行/五态数 | 需核对副作用 | 旧结果失效项 | 未解决波动/证据变化 | 下一批候选/恢复条件 |
|---|---|---|---|---|---|---|

基线对比另列：提测已知问题、当前未关闭问题、新发现/仍未关闭/已关闭/台账缺失项，以及变化依据。缺陷资料未提供标未知，不能按0计。下一批候选是建议，恢复前核对目标状态，不自动重放写操作。用 `execution-management.md` 的台账摘要计算进度，不能把摘要命令成功视作验收或发版门禁通过。

## 5.2 界面样式、易用性与无障碍视图

按 `visual-usability.md` 实际执行后，从同一观察和问题源分别展示“界面样式”“交互易用性”“基础无障碍”，必要时关联功能、性能、恢复等视角。不是新建彼此不一致的用例或BUG集合；同条记录可多视角出现，总量按稳定ID去重。结果类文件使用UTF-8-sig、逗号分隔CSV，所有字段按标准CSV转义；内部JSON设计与采集记录保留其原契约。

| 记录/TC/RUN | 页面/组件/角色 | 视口/设备/状态 | 用户任务与动作 | 判据来源/确认状态 | 实际观察/执行状态 | 类型/影响 | 截图/证据 | 建议/复测标准 | 未测缺口 |
|---|---|---|---|---|---|---|---|---|---|

类型区分已证实缺陷、需求问题、客观异常待核实、体验建议、风险待补证和自动检测候选；体验建议写位置、观察、依据、影响、修改建议、优先级、验证方法与证据引用，不计入已证实缺陷数；有建议但缺影响/观察/证据/验证方法的留作风险待补证，纯偏好排除；建议与风险均不重复列入非缺陷表、不影响验收。render_report_html/delivery 首屏、明细、门面与 manifest 的确认缺陷/体验建议/风险计数一致，字段文本转义、工作区内真实证据可点击、无效引用保留原文。遮挡致无法操作等有依据失败按缺陷或客观异常不降为建议，同根因多处表现按显式根因只计一次、影响范围另列。启发式体验评审不冒充真实用户研究，截图和DOM几何互相核对。没有设计基线不声称像素还原；没有实测的环境或状态不因视图存在就算已覆盖。观察候选可用 `scripts/observation_bridge.py` 转成NOT_RUN待复核条目；`scripts/exploration_state.py` 可生成带视角的基础CSV，专家补充判据和BUG内容核验，不声称脚本自动评出用户体验分数。需要可读交付时用 `scripts/render_report_html.py` 把台账与采集结果渲染成单文件HTML，截图以base64内联；HTML只作呈现，数据仍以CSV与JSON原件为准。

## 5.3 性能测量视图

| 记录/场景/动作 | 测量层次与指标 | 设备/浏览器/网络/数据量 | 冷暖缓存/工具版本 | 样本/统计方法 | 实际测量/原始证据 | 阈值来源 | 结论边界/未采项 |
|---|---|---|---|---|---|---|---|

页面加载、关键交互、资源与长任务、接口时延和并发容量分开；未采指标为未知而非0，分位数必须有实际样本。单次实验不外推真实用户总体体验。`perf_matrix.py` 判定：空指标、全未设阈值/全未判记 `not-judged`，缺证据的达标指标记 `unverified`（结论待核实），部分指标未采记 `partial`，只有全部有证据且达标才是 `pass`；摘要给出 `matrix_overall`/`matrix_conclusion` 与 `statistics_boundary`，明确条件格汇总是单次实验、不是真实人群统计或分位数结论。`browser_observer.js` 按族给覆盖：导航、资源、FCP、LCP可为available/partial/missing，交互(INP)、布局(CLS)与长任务固定未采集；导航与资源齐全时整体仍为partial，不得据此称性能已测或达标。交互与布局用宿主性能追踪补齐（加载型刷新取LCP/CLS，交互型不刷新开录并真实操作取INP），原始追踪与审计报告归档后用 `observation_bridge.py --performance-evidence` 登记进台账；采集到却没进台账，视图仍按缺失处理。压测与故障注入需专项授权。

## 5.4 结论门禁

交付前用 `scripts/exploration_state.py` 摘要中的`gate`复核：`ready_pending>0`（仍有可执行未执行）、`missing_views`非空（界面样式/交互易用性/基础无障碍/功能/性能中存在无 PASS/FAIL 实测记录的视角）或`failed_items`非空（已有 FAIL 条目）时，技术结论上限为“待核实”，不得写“通过”。逐条说明未执行理由与影响，或补执行后重算；SKIPPED/BLOCKED 须带原因，但只在 `skipped_views` 留痕，**不计入视角覆盖**。存在 FAIL 时须按缺陷必选性与闭环状态判为“不通过”或“待核实”，不得因其余视角通过而写“通过”。门禁只约束结论上限，不替代缺陷、断言与证据判定；存在已证实必选失败时仍判“不通过”。**报告链自检（借鉴 figma-ui-parity 的 smoke_chain）**：涉及脚本链改动或跨脚本产物重组时，交付前必须把“提取→校验→归一→渲染”整链空跑一遍全绿（如 `case_data.validate` 零 error → 视图回读一致 → 台账/报告数字与 statistics 一致），任何字段契约改动后重跑；链路不全绿不得交付报告。

**一屏交付摘要（整合 v1.14.0，多 skill 并存时的汇总口径）**：报告交付时先给一屏摘要，再展开明细——`结论（三态之一）｜覆盖率与未覆盖原因｜缺陷 Top3（P0/P1）｜附件清单（api-test / figma-ui-parity 报告路径）｜本次阈值与降级项`。附件（接口 16 列问题单、figma HTML/JSON/CSV）不合并、互不改写结论；每附件一行结论摘要即可，总报告仍是主体 HTML+CSV。

### 5.5 对抗门禁呈现

对抗循环为产出技术结论批次的必选项。批次报告须增列：探针数（已执行 ADV 义务数）、有效缺陷数（accepted 且已建 BUG）、误报数（rejected）、未裁定数（unresolved）与风险覆盖（高风险 SURF 已挑战/总数），数据取自 `scripts/adversarial_gate.py` 的结论输出，不得手写。结论不得高于该输出的 `verdict_ceiling`；`reasons` 逐条原样呈现，unresolved 计入"未裁定"分母，不计有效缺陷也不计误报。空 plan 且附 `--waiver` 豁免理由的批次写一行豁免附注（理由原样呈现），不列对抗统计且结论按基础 gate 上限；未豁免的空 plan 由门禁压为"待核实"，报告如实呈现。

**门禁默认启用**：门禁默认生效，关闭须显式 `--no-enforce` 并给出理由。关闭状态与理由**必须出现在交付物中**；交付物未声明"对抗门禁未启用"及理由时，按"交付未完成"处理，不得默认为默认同意。**关闭态的结论上限为"待核实"**——门禁未启用时本轮没有对抗证据，关闭只解除"对抗循环未启用"的阻断，不解除门禁已算出的更严结论（已有未闭环的 blocker/major 缺陷时上限仍为"不通过"）。抽样复核未提供功能面清单时写"未执行抽样复核"——**不得显示为"抽样通过"**。

### 5.6 质量结论组合规则

结论由"验收范围是否成立"与"是否存在游离风险"两条独立线合成，不是单一维度打分。

| 情况 | 结论 | 附加要求 |
|---|---|---|
| 验收范围全部通过，无未闭环游离风险 | 通过 | 披露非必选缺口与残余风险 |
| 验收范围通过，但存在需跟踪的游离重大风险（第 4 类中严重度 major 及以上、范围归属为范围外或待复核、且未闭环） | **通过（附游离风险清单）** | 逐条列出风险、影响面、处置去向；**不得自动降为"不通过"或"待核实"** |
| 验收范围存在已证实的必选失败，或有未闭环的阻断/严重产品缺陷 | 不通过 | 列未知项 |
| 验收范围未全部实测、判据不明、必选项被阻塞或证据不足 | 待核实 | 按"缺能力/缺证据/主动未探明"分三级写 |

**游离风险不等于已通过**：范围归属为"待复核"的条目，在归属判定完成前不得按范围外处理，也不得按范围内处理——此时结论取更严的一侧（待核实）。只有明确判定为范围外、且不影响验收成立的重大风险，才走"通过 + 附清单"。

**判定顺序**：先保留基础验收结论与既有门禁上限，再判断发现是否影响验收范围，最后生成附注。附注不覆盖既有上限——基础门禁已压"待核实"的，附游离风险清单后仍是"待核实"。

### 5.7 跨任务风险台账

第 4 类中标记为"需跟踪"、且无法在本次验收范围内闭环的条目，不进入本次缺陷计数、不拉低本次结论，转入跨任务风险台账，由后续任务继承。

- **路径**：`<工作区>/risk-backlog.csv`（UTF-8-sig、逗号分隔、特殊字段加引号）。与执行台账同目录，随工作区交付。
- **列**：条目 ID、来源任务、来源轮次、挑战的默认预期、触发条件、影响面、严重度、范围归属、处置状态、登记时间、闭环条件、闭环证据。
- **继承**：后续任务的入口 A 攻击假设登记从台账取未闭环条目作为初始候选，**须重新判断在本轮是否适用**——上一轮的假设在本轮环境已不成立时，直接标"已失效"并写明原因，不得原样照搬。
- **去重**：同一条目重跑时更新原记录（按条目 ID），不新增重复行。不同任务各自命中同一风险面但结论不同，保留各自记录并互相引用。

### 5.8 披露页（只披露，不评分）

结论页固定披露九项，均给出分子分母；分母为零写"不适用"，不写 0 掩盖。

| 披露项 | 口径 |
|---|---|
| `ATK-` 登记数 / 命中数 / 未破数 | 本轮第 4 类中类型为"攻击假设"的条目数；命中=验证状态为"命中"；未破=验证状态为"未命中" |
| `OBS-` 游离观察数 | 本轮第 4 类中类型为"游离观察"的条目数 |
| 计划外 SURF 数 | `scripts/attack_coverage.py` 输出的 `surfaces_beyond_plan` |
| ATK 未命中的验证方式分布 | `practical` / `simulation` / `code_walk` / `unknown` 各 N 条（取 `scripts/attack_coverage.py` 输出的 `atk.not_hit_verified_by`）——让读者看见有多少"没破"是实测证出来的、多少只是推演 |
| ATK 无法验证条数与验证方式分布 | 验证状态为"无法验证"的条目数及其 `practical` / `simulation` / `code_walk` / `unknown` 分布（取 `atk.unable_verified_by`）——"无法验证"不受证据义务约束，改标即绕开，须显性呈现 |
| 未覆盖状态格点 | 三态：**已运行**：N 格未覆盖 / **未运行** / **不适用（附理由、非 Agent 批准人及显式批准状态）**。取 `scripts/state_matrix.py` 输出的 `uncovered_cells`；只有 `reason` 或只有 `approved_by` 的旧排除项、Agent 自批及冲突记录均保留在 `pending_exclusions` 和未覆盖集合，`gap_view` 列为待确认豁免，不得直接写成已批准的“不适用”。矩阵默认 `coverage_basis=self_reported_executed_ids_not_ledger_verified`，只表示自报格点 ID 的组合覆盖，不证明格点内断言已通过。可选 `executed_evidence` 显式提供 `cell/case_id/attempt_id`，并通过 `state_matrix.py --execution ledger-summary.json` 核对正式 outcome 的 `pass_fail_attempt_ids` 后，分别披露 `ledger_verified_cells`、`ledger_unverified_cells` 与 `evidence_issues`；PASS/FAIL 只表示该 attempt 已完成，不表示格点内全部断言通过。无效映射进入 `gap_view.unconfirmed/cell_execution_evidence_invalid`，summary 不兼容单列；不按名称猜映射，也不把 case 级最新状态当成历史 attempt 结果。矩阵始终 `evidence_reverified=false`，不重算事件链、证据文件哈希、断言或统计 |
| 未覆盖参数对 | 三态：**已运行**：N 对未覆盖 / **未运行** / **不适用（附理由）**。取 `scripts/pairwise.py` 输出的 `missing_pairs` |
| `combo` 路径数 | 取 `attack_coverage.py` 输出的 `path_type.combo`（CSV 的 `section=path_type` 行即有）；**零脚本改动**（复用现有导出）。组合也可能已在 `SCN-ADV` 场景侧完成——计数为 0 时先看对抗场景登记，不得据此判"组合未测" |
| 高风险面攻击路径分布 | 逐面列已执行 `path_type`（取 `attack_coverage.py` CSV 的 `section=surface_path` 行）；三态沿用本表"未覆盖状态格点"行：已运行 / 未运行 / 不适用（附理由）。旧产物无 `surface_path` 行时写"不适用（旧攻击覆盖结论无此字段）"，**不得写 0** |

后三行的"未运行"**单列，不得并入"不适用"**——"没测"和"不适用"是两件事，合并会把没测到的缺口伪装成结构上不可测。"未运行"可附一句原因/计划，但不作硬性义务（避免变成可凑字段）；"不适用"**必须附理由**，与前文各处口径一致。

**披露不参与结论判定**：九项只呈现事实，不加分不扣分。目的是让读者看见攻击投入、产出规模与组合覆盖缺口，不制造"披露越多结论越好看"的反向激励。

## 6. 缺陷五要素及复现

| BUG ID/严重度/优先级 | 问题描述 | 测试 bug 点 | 最优修改方案 | 修改目的 | 闭环方式与通过标准 |
|---|---|---|---|---|---|

每条再列：关联 REQ/TC/RUN、环境/版本/角色、具体输入/请求参数、复现步骤、预期、实际、影响范围、证据、复现次数/有效尝试次数及条件、归因、当前状态、责任人（未知可待分派）、修复版本、复测结果及回归项。没有源码时以网址/页面/请求/操作定位，不能编造文件行号。

「最优修改方案」按可见证据填写：根因未确认时写修复目标、可选方向与验证办法，不冒充确定的实现方案或代码位置，原因猜测标"待验证"；无论根因是否明确，均给出原失败场景及邻近影响面的复测标准。

用户要两列表时额外导出以下兼容摘要，完整证据保留在上述缺陷记录中：

| 问题描述 | 请求参数 |
|---|---|

UI 问题的“请求参数”可填实际表单输入与操作，未观察到网络请求时明确说明，不编造 API 字段。

**缺陷详情必须进最终报告**：交付的 HTML 报告（`render_report_html.py --adjudication`）逐条呈现每个确认缺陷的详情——现象（symptom）、复现步骤、预期、实际、证据引用；确认缺陷缺任一字段时报告须显式标注“裁决条目未提供该字段”，不得静默省略。只有缺陷计数或标题的“缺陷单”不算交付完成——外部读者拿不到复现步骤与证据的缺陷清单等于没交付（实测：报告引用了 13 条裁决记录而分类表只合计 11 条，缺陷详情整块缺失，交付后被外部追问补出）。

**判缺陷的机械条件**（`phase_gate.py check-adjudication`）：symptom/reproduction_steps/expected/actual 四要素齐备且非空、evidence_grade=E1、page_observed=true、evidence_refs 非空且能归因到本轮采集记录或登记证据文件（唯一记录身份键——`id` 为契约、`record_id` 历史兼容，或证据文件名；引用命中重复身份键按 `evidence_ambiguous_id` 阻断）；缺任一项按待核实记，不判缺陷。旧格式裁决条目（完全不含四要素字段）显式披露兼容处理并留痕，不静默放行；只缺其中一部分按缺字段阻断——“写了一半”比“整块没写”更难被读者发现。

**交付失败与业务结论分开判定**：裁决条目结构违规拒绝收尾（complete --findings，属交付失败），不自动改写业务结论；业务结论由 check_verdict 与既有门禁另行合成。同一份结构化裁决依次走 校验（check-adjudication）→ 渲染（--adjudication）→ 收尾（complete --findings），三步吃同一份文件，不各算一套。

## 7. 探索章程与记录

EXP ID；目标风险；范围/排除项；环境/角色/数据；时间盒与实际起止；启发式（例如重复提交、返回刷新、会话过期、异常恢复）；实际路径/操作；观察；BUG/RUN/证据；未探索区域；建议转为 TC 的项目。

没有实际执行时标 NOT_RUN，只能交付章程，不能生成虚构会话日志。探索穿插正式执行：每批后列新发现入口/状态、下一候选选择理由、未探索前沿、暂停或结束条件。按 `exploration-runtime.md` 使用 `scripts/exploration_state.py` 维护候选与副作用待核对清单，不把候选排序冒充浏览器自动调度或业务覆盖率。

缺陷原因不明时附最小复现、至少可区分的竞争假设、支持/反对证据、确认或排除它的最小动作及置信度；证据不足可以只保留待归因，不机械凑假设数量。保留原始失败前置，不能靠不断重试直至通过清洗结果。

## 8. 总结与 UAT

先给“本轮范围内技术结论：通过/不通过/待核实”及直接依据，紧接关键遗留风险、影响面和建议动作，再列：

首屏只解释结论、影响、主要发现和未验风险；明细、证据、追溯链接到派生文件或后续小节，不重复粘贴；数字取同轮台账摘要或脚本字段，模型不另抄一份。

- 本次需求、目标环境与版本、已测范围及链路模式。
- 计划 TC、PASS、FAIL、BLOCKED、NOT_RUN、SKIPPED 数量，重试/波动项单列；总数按 ID 去重。Markdown 整体状态另起一行写 `整体用例状态：1 PASS / 0 FAIL / 0 BLOCKED / 0 NOT_RUN / 0 SKIPPED`（数字取同轮台账摘要），供 `report_consistency.py` 对账。专项子集标明范围，不使用整体状态行。交付前执行 `python scripts/report_consistency.py --workspace <同轮目录> --enforce`，核实实际命中整体状态；缺摘要、未匹配或零检查不等于核对通过。
- 使用 `collection_to_ledger.py` 转换时，多断言用例的通过结论须在独立裁决输入 `--outcomes` 对应观察 ID 下提供 `assertions`（每项 `check`、`actual` 文本、`matched` 布尔值），不得把裁决写进原始采集记录。仅有总体结论时保留缺口。复盘反馈按“原判据、历史观察、遗漏位置、正反例”登记；用新的真实报告检验能识别错误，也能识别正确记录。
- 执行率、已执行通过率、需求证据覆盖率、需求满足率，给出分子/分母，零分母用 N/A。
- **攻击面（报告首屏必列，优先于通过率）**：非正向路径条数与占比，按组拆分——功能逻辑（boundary/exception/permission/combo）、界面与文案（ui_content/usability/accessibility）、数据与回归（data_consistency/regression）；被打破的失效假设数、独立判据占比、方法多样性、`designed_probe` 与 `incidental` 的缺陷构成、有效缺陷/每百探针。数据取自 `scripts/attack_coverage.py`，不得手写；缺口（`gaps`）逐条原样呈现。
- **第 4 类披露（按 5.8 披露页口径）**：`ATK-` 登记数/命中数/未破数、`OBS-` 游离观察数、计划外 SURF 数。三项只披露不评分，分母为零写"不适用"。
- **需求外覆盖**：列出本次扫描过的需求未提及入口/模块/业务及已查/未查/缺口（真实关联或独立线索），不计入需求覆盖率分母。
- **界面量化项单列**：对比度/目标尺寸/间距覆盖/重排的实测值与阈值（`scripts/ui_metrics.py` 输出），通过项写"已核 x 项"，失败、待取证、待裁定逐条列；不得用"界面看起来正常"代替。
- **首屏给攻击指标，不给通过率**：依次给 工具误报率（false_positive ÷ 已裁定）、检出数、断言杀伤率、前沿透明度（承认项数/已闭环）、计划外发现数。通过率可作附注，**不得当主指标**——它衡量"确认了多少"，不是"打坏了多少"。
- **「待核实」分三级**：`缺能力`（工具/环境做不到）、`缺证据`（做了没留证）、`主动未探明`（已登记 next_action 的已知空白）。三者处置不同，混成一个词等于让读者无法判断严重性。
- **未破攻击面必写**：本轮尝试了哪些攻击面而没打破，逐条写构造方式；同时至少写一条"最值得怀疑但没打穿的假设"（`--residual-note` 的原文），否则"通过"不成立；只写"测试通过"等于没写。
  **声明与实际必须一致**：用结构化声明（`--residual-declaration`，`{"items":[{"id","status"}]}`，
  `status` 取 `unbroken`/`broken`/`not_verified`）时，编号须在已登记清单内、
  状态须与该编号的实际验证状态相符；不符按缺口压上限。
  报告首屏按 `residual_declaration` 的**实际条目**呈现三态
  （有未破项 / 无未破项 / 尚未验证），不得只写一句"已声明残余风险"。
- **缺结果不是未破**：失效假设没有结果（`hypotheses.no_result`）不得计入"未打破"，
  也不得计入"已验证"；报告须单列缺结果的条目。
- **风险假设与回归影响面**：从 `assumptions.json` 与 `regression.json` 原样带出，`result=open` 的假设与未覆盖的回归候选都要在首屏点名。
- **通过率不是战果**：`150/154 = 97.4%` 只说明"确认了多少条可用"，不说明"打坏了多少种失效方式"。两者并列时，前者作附注。若攻击密度低于门槛而通过率很高，这本身就是一条需要在报告里点明的风险信号。
- 阻断/严重产品缺陷、其余问题、覆盖缺口及未观测依赖。
- 修复复测结果、尚未闭环事项、下轮最小复评集合。
- UAT：需求/版本、业务确认人、确认状态、日期、意见来源；没有签收时为待业务确认。

文件化用例遵循 `case-data-contract.md`：JSON单源、按需派生YAML及评审稿。用例表补充FP/PATH引用、layer、attributes、suites、四要素、逐类适用性裁定和分类理由。多视角来自同一批TC，无接口映射也不得隐藏；前置、步骤、断言完整展开。manifest记录拆解、范围、分类、图/评审选择、覆盖缺口、待确认问题及校验结果，不能只记录命令未执行。生成HTML时按契约核对唯一TC数和字段完整性。

用户要求上线评估时，技术结论之后单列风险建议：已证实必选失败或未闭环阻断/严重缺陷→不建议上线；必选缺证据/判据或未测→证据不足，暂不能建议上线；全部必选技术通过→可建议进入项目发布评审，同时披露残余风险及待业务接受事项。非必选风险是否接受需真实责任人记录，不能用“带风险上线”把待核实改为通过。建议、业务签收、正式发布决定分别记录。

## 8.1 线上问题与漏测复盘

仅对实际问题或明确复盘任务使用，不生成虚构事故或自动认定根因。

| 事件/BUG/版本/影响范围 | 事实时间线与证据 | 产品失效原因及验证状态 | 测试逃逸原因及历史证据 | 改进动作/关联TC/回归入口 | 责任人/目标日期或待协调 | 验证标准/证据/状态 |
|---|---|---|---|---|---|---|

事实、假设、待补资料分开；线上新发现不自动认定本次引入。改进项须实际验证才算闭环，写了用例不等于已防止复发。仅有复盘材料不宣称已开展生产巡检。

## 8.2 需求评审交付（skills/requirement-review）

| 交付物 | 定位 | 核对 |
|---|---|---|
| review-result.json | 评审唯一事实源：需求/功能点/验收标准/模块/阻塞/待确认/推进范围/覆盖缺口/未评审维度 | `skills/requirement-review/scripts/review_check.py` 通过；每个 requirement 至少一个 required:true 的 AC；confirmation 只允许 confirmed/provisional/ambiguous |
| review-summary.md | `render_review.py` 渲染的派生视图 | 章节固定六节；条数与 JSON 数组逐项对账；不含 JSON 之外的结论 |

评审为定性输出：不打分不评级，材料不足记 not_reviewed；blocking 涉及的功能点不进入 go_ahead。模块码（^M\d{2}$）在本阶段分配后不得重排，需求变更只追加不重编号。

## 8.3 用例生成与门禁交付（skills/case-generator）

| 交付物 | 定位 | 核对 |
|---|---|---|
| cases-<short>.json | 唯一事实源（case_data schema 1.0） | S0：case_data.validate 无 errors；required 用例与 AC.case_ids 双向登记 |
| 门禁报告 | S0/G1~G7/V05~V13/COV/RATIO 判定，只报不改 | 门禁不通过标“待修订”（区别于执行 NOT_RUN）；不自动改用例 |
| 19 列 Excel | 派生视图（给人看） | `render_xlsx.py --verify`：case_id 集合与 JSON 完全相等；执行结果/截图列留空；手工改后用 `--verify-only` 判回流 |
| 交付 JSON | 派生视图（给程序） | `render_json.py`：投影 id 集合与源相等；不回写 |
| batches.json / aggregate-report | 分批状态与全量汇总 | 需求正文指纹比对不一致即全量重跑；聚合前各批 done 且无 gate=fail |

生成不等于执行：仅完成生成时执行项一律 NOT_RUN；台账（execution_ledger.py）直接吃同一份 cases JSON，只写执行事实不改 testcases[]。

## 8.4 报告歧义对账

收到外部反馈/缺陷清单时，交付前附**三态对账表**（v1.56 S11）：逐条映射
`found`（本轮已发现并交付）/ `declared_blocked`（已声明阻断，附原因与所需条件）/ `missed`
（未发现），missed 逐条写归因——对应本轮哪条改进缺口（self-check/口径/维度）或是新根因；
新根因须回写登记。**禁止把 missed 混进 declared_blocked**（"测不了"与"没测出来"结论不同）。
`missed` 行的归因列按 `runbook-gates.md` §5「漏网归因」的四种 `missed_by` 形态登记
（`gap:<gap_id>` / `attack_surface:<surf_id>` / `weak_assertion:<AS-id>` /
`unreachable:<授权|环境|数据>`）；其中 `unreachable` 是"当时不可达"，应移入
`declared_blocked` 并附当时记录，**不得留在 missed 里冒充漏测**。

外部反馈/缺陷列表与测试结论一起交付时，附「歧义对账」节：每条有争议或双方理解不一致的反馈列“我方判读 / 对方表述 / 差异点 / 需要澄清的问题 / 暂按哪一方执行”；没有歧义项时写“本轮对账无歧义项”，不省略该节。对账入口与维度归属按 agents 主文件的「批次结论门禁与反馈对账」，本节只定报告呈现形态，不另建口径。

## 9. 交付前关联核对

这是专家逐项完成的内容检查，不是包内自动检查器；已有设计校验/执行台账提供部分字段和事实，不能声称脚本覆盖本表全部规则。核对结果记录“满足 / 有缺口 / 不适用及理由”，缺口加入待补清单并影响结论，不能补造记录以凑齐关系。

| 核对关系 | 通过条件 | 有缺口时 |
|---|---|---|
| 风险→用例与判据 | 本次触发的高风险有TC或显式缺口；关键组合、不可达/未选理由、断言独立依据及漂移已复核 | 风险保持假设，判据不足的相关项待确认，不用自证断言判断通过 |
| 规格→用例 | 必选AC及必要TC链接完整，数据组合和适用角色明确；图/表/JSON引用相同ID | 标明覆盖或规格缺口，不从用例数量推导完整性 |
| 用例→执行 | 当前版本、规格与环境匹配；状态可回溯到RUN/attempt，汇总去重 | 没有当前有效证据的条目保留未测/受阻/待核实，旧结果不移植 |
| 失败→问题 | 每个失败有BUG链接或独立问题/归因记录；产品FAIL须有可复现缺陷，环境/脚本问题分开 | 无明确归因保持待归因，不把所有失败都当产品缺陷，也不丢弃首败 |
| 问题→复测 | 每个BUG有来源TC/RUN或EXP记录、状态、修复版本与复测条件 | 探索发现可先引用EXP，随后固化TC；禁止为历史缺陷伪造本轮失败 |
| 修复→回归 | 关闭条件含原场景及必要影响面回归；列TC、选择依据、执行入口与实际证据 | 未提供修复、未部署、未复测各保留对应状态；有回归计划而未执行不能关闭 |
| 回归→规格 | 回归TC存在且适用于当前版本；共享TC复用同一ID，排除项有理由 | 历史用例废弃/需求变化保留依据，不能删除必选失败规避结论 |
| 结论→证据与缺口 | 三类入口、详细记录、状态计数、未知项与最终结论相符 | 减少结论范围或标待核实，不以摘要文字覆盖证据 |

教学自查例：没有环境但已有用例时，导航显示“用例设计完成、缺陷未形成、回归待执行”；自动化脚本在登录前失败时，登记脚本阻塞，不误报产品业务失败；探索发现尚无TC时先关联EXP并保留固化项；修复后只验证原问题但未跑必要回归时，仍不能关闭BUG。以上是规范自查场景，不是实际网站测试记录。

文件交付前重读实际生成文件，核对源数据与报告的唯一ID、分子分母、快照时点、状态和风险，检查CSV编码及含逗号/换行字段的解析。生成HTML时检查宽窄视口、表格可读性及字段未截断；其他可视文件按实际格式核验。不要求为普通文字回复生成文件；缺少视觉核验能力则如实列未检查项，不声称格式验收已完成。单一数据源生成各视图，交付新目录或新文件避免覆盖已有用户成果；复读通过不证明软件已通过。

结论按 execution-evidence.md 的顺序判定。只完成规格时明确“设计已完成，实际执行未开始”；工具阻塞时说明已完成内容与精确阻塞原因。
