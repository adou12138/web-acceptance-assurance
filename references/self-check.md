# 自检清单（v1.55 R11：开工前 / 交付前）

> 来源：额度分配（web-quota-1037678）与访谈独立模块两轮任务的漏测归因。两轮的共同病灶
> 不是规则缺失，而是**规则在、没有任何东西在正确的时间问一遍**。本清单把既有规则的触发
> 点固定下来：开工前问一遍（决定要测什么、怎么判），交付前问一遍（决定结论能不能写）。
> 每问都指向包内已有规则；答不上来的项照既有口径压档或转待确认，不在清单里发明新判据。

## 开工前（建工作区/建台账时，逐问答）

1. **适用性九类都裁了吗？** `applicability` 九类（functional/security/performance/accessibility/compatibility/visual/reliability/usability/content）逐类给出 state 与 reason。声明 `applicable` 的 visual/usability/accessibility，用例里要有对应 `coverage_flags`（VISUAL/USABILITY/ACCESSIBILITY）——声明可测却没测会被 `coverage_matrix.py` 的 dimension_gaps 阻断（R1）。
2. **同类已有模块登记了吗？** 被测模块在同一产品里有"同类已有模块"（如统计分析之于交叉分析、AI 问卷之于点数扣除）时，把规则口径/样式口径/账号体系登记为第二 oracle 参照；不要求行为相同，但"不一致"必须是有据差异或已登记待确认（访谈任务：点数口径 0 条登记）。
3. **"实际值"的来源盘点了吗？** 凡"与实际不符"类风险面，先登记实际值取自哪个页面/接口，并声明 `oracle_scope`——同一后端的另一个视图不算独立（R2，额度任务 08 证据实证）。
4. **校验类规则标方向了吗？** 输入校验/上界/阈值类风险面在 plan SURF 声明 `direction`（increase/decrease/both/n/a），增减两个方向都要有探针（R3/P25，额度 #12 回收被伪上界拦截）。
5. **恶劣数据形状列了吗？** 长名称、空记录页签、多类型账户、大文件、重复输入——逐条标注"环境可构造/需申请/不可构造"，不可构造的进缺口清单（访谈：Excel 100 条、重复文件、800MB）。
6. **无判据的 UI 项列清单了吗？** 间距/图标/字号/列对齐/弹框尺寸够用性——开工时知道哪些项将"无判据可依"，交付时逐项进放弃清单（R4）。
7. **端覆盖盘点了吗？** 存在移动入口、或端范围不明（需求未声明端、同类功能已有移动端）时，PC 与移动的入口及核心动作分别盘点，逐端记录"真机 / 模拟 / 未验证"；桌面视口缩放不算移动端已测。320px 桌面视口重排是独立检查（`scripts/ui_metrics.py`），不因桌面视口通过而免除；反过来做了 320px 检查也不等于移动端已覆盖——两个方向都不能互相替代。

## 交付前（出报告/收尾时，逐问答）

1. **台账/门禁产物都在吗？** 有执行类产物就必须有台账、attack_coverage、exploration gate——用 `scripts/gate_absent_check.py --dir <工作区> --enforce` 机械检测（R9）；缺席则首屏明写"未走门禁"并压上限。
2. **定性 UI 放弃项交了吗？** `--ui-handoff` 清单或 `not_applicable` 显式豁免；清单里每条要么有判据要么有 not_evaluable 理由（R4）。
3. **采集记录里有没有"写了但没进通道"的线索？** 线索键只认 `lead`；`new_lead` 等疑似键会被 scan-collection 出声（R6），当场改键名。
4. **阻断的面都安排替代通道了吗？** "留待手动核验"不算安排——每条 BLOCKED/SKIPPED 须有替代通道+责任人+状态，进 baseline `blocked_faces` 与报告首屏"已声明阻断"栏（R8）。
5. **报告里"已声明阻断"和"未覆盖"分栏了吗？** 两者禁止混列（R7）——读者把阻断当漏测、或把漏测当阻断，都是交付失败。
6. **九类逐类结论都写了吗？** 报告须按 applicability 九类逐类给结论（含"未测"类），缺类即交付不完整（R10）。
7. **跨视图互比跑了吗？** 平行子视图（页签/模块/资源类型）的量词单位、数值精度、术语——`copy_consistency.py --cross-view` 出观察候选，人工裁定（R5）。
8. **对每条"按设计拒绝"反向打过吗？** 校验规则的减少/回收/撤销方向有没有探针（R3/P25）。

## 交付前补问（v1.56 S 批次）

9. **持久化面零一致性路径？**（S2）涉及持久化写入的 SURF 声明 `persistence: true`；台账零条
   `data_consistency` 即缺口（`consistency_path_absent`）——流水页从未访问=0 条记录，旧判据照漏。
10. **多资源面逐轴铺了吗？**（S3）`resource_axes` 声明轴清单，执行记录用 `axis` 标注；
   任一轴零记录即缺口（`axis_uncovered`）。
11. **计划探针参数与实执行一致吗？**（S4）ADV 声明 `probe_inputs`（含边界 schema），
   记录用 `adv_id`+`actual_inputs` 对照；不满足即 `probe_input_mismatch`（F2 场景）。
12. **触发方式声明了吗？**（S5）`driver ∈ {ui_user_path, page_internal_fn, replay_or_stub}`；
    后两类不得计 PASS（落账强制 driver_justified）。
13. **跨视图互比按同语义量分组了吗？**（S6）`--cross-view` 须带 `groups`；无分组只披露
    （不同资源的单位差异是合法的，全语料比对是噪声源）。
14. **ui_handoff 豁免与事实一致吗？**（S7/S8）not_applicable 与 ui_content/usability/
    accessibility 采集记录矛盾即拒收；放弃项须给 criterion_source 或 not_evaluable_reason，
    且报告逐条列出。
15. **交付记录绑定台账了吗？**（S10）`delivery_ledger_binding.py --enforce`：交付 CSV 中
    非 NOT_RUN 行须能在 events.jsonl 找到 FINISH；NOT_RUN 单列，不要求伪造完成事件。
    有 digest/seq/previous 链字段的台账会按 `execution_ledger.read_events()` 验链，坏行/篡改
    不再静默跳过；无链旧事件只作 `case_id_presence_only`，标结论上限“待核实”。该独立检查器
    不重算证据哈希、断言或 summary（`evidence_reverified=false`），证据完整性以正式
    `ledger-summary` 的 `evidence_issues/outcomes` 为准；它不是 `delivery_bundle` 的强制门禁。
16. **恶劣数据形状登记了吗？**（S9）`init --data-shapes`；impossible 进 headline.uncovered。

## 交付前对账补问（v2.7.1 R12，2026-12-15 评审后固定）

17. **用例×证据×问题表机械对账跑了吗？** 交付前跑
    `python scripts/delivery_reconcile.py --ledger <workspace> --cases <cases.json> --issue-table <问题审核筛选表.csv> [--report-html <报告.html>] [--restricted <受限项.csv>] [--inventory <命令覆盖盘点.csv>] [--catalog <schema.json>] [--review-log <复核记录.csv>] [--dispositions <dispositions.json>] [--retractions <retractions.json>] [--scope-corrections <corrections.json>] [--exploration-records <records.jsonl>] --enforce`
    ——存在 gaps 即首屏写明并压上限（待核实），不得只凭人工挑选放行：证据文件缺失/哈希不一致、PASS 无证据、覆盖盘点声称"已测"却未绑定台账 FINISH/探索记录（文件名命中不算）、catalog HTTP action 未进盘点表（数字开头子命令不能漏）、计划外场景覆盖既有用例成绩、撤回判据仍出现在问题表/报告/受限清单、原始发现无去向；台账事件链不可验（篡改/断链）即缺口；去向映射的值须为 展示/合并/排除（展示/合并须有存在于问题表的目标，排除须写理由）；输出 `not_checked` 列出未提供输入而未执行的检查面，区分"没查"与"查了无缺口"。
18. **新增场景独立编号了吗？** 专项/探索场景不得挂在既有用例上改写原成绩：走计划变更、新用例/探索编号与独立证据，原用例结果保留；既有台账不改写，用 `--scope-corrections` 登记归属更正并重算成绩（更正记录随报告披露）。
19. **翻案后所有交付物同步了吗？** 判据/归因被撤回时写进 `retractions.json`（撤回条目+问题编号+撤回判据原文），问题表、报告、受限清单同步改写；观察—预期—归因三列分列（见 `finding-triage.md`）；每条原始发现都要有去向（展示/合并/排除，`dispositions.json`）。
20. **测试数据是"恢复"还是"重建"写清了吗？** 按 `execution-evidence.md`「测试数据隔离与恢复验收」：仅本轮创建且可确认归属的资源可清理；清空共享数据后重灌只能记"重建"（内容可能一致、ID/时间已变），不得写成恢复；清理失败列残留清单。
21. **输入含特殊字符时，转译一致性的三件产物齐了吗？** 规划期 `text_transport.py plan` 的必测载体清单是否每个类别都有观测登记；证据采集期每个载体是否有 `profile` 观测（含取不到的 `null`）；交付前 `compare` 的 `silent_carriers`（根本没登记）与 `not_observed_kinds`（登记了但取不到）是否分两栏披露。声称覆盖该面却拿不出任一产物 → 压"待核实"（`agents` 第十一节）。索引 `references/text-transport-checks.md`。

