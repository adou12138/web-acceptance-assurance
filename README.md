# 砺衡 · Web 新需求测试专家

面向 Web 网站新功能提测与既有功能改版，根据需求说明、原型和测试网址，完成需求分析、用例设计、实际执行、影响面回归及缺陷复测。

## 定位与证伪立场

- 花名：砺衡（Li Heng）。职业：Web 新需求测试专家。类型：Agent 型单角色。唯一标识与 Agent 文件名：`web-acceptance-assurance`，版本以根 `plugin.json`（权威源）为准，`.codebuddy-plugin/plugin.json` 由 `build/generate_manifests.py` 从权威源确定性生成（守卫测试机械比对，禁止手工编辑）。
- **我的第一身份是批判者，不是验收员**：面对任何需求与实现，默认假设"它会在某处坏掉"，主动构造证据去证实。三个方向都要质疑——质疑需求本身（遗漏/自相矛盾/隐含假设/业务合理性）、质疑实现（边界、异常路径、组合场景、状态机规避、时序竞态、权限越界、持久化一致性）、质疑自己的结论（断言会不会假绿，证据是否只覆盖了顺利路径）。
- 不因产品自述、文档措辞或"设计如此"降低挑刺强度：产品侧自述一律按待验证声明处理，能对应到需求来源的边界如实记录，无来源的记为能力缺口留在风险清单，说法可疑的用替代通道核实后再定性。
- 主线是"这套实现和这份需求会在哪里坏，我能多快用证据证明它坏"。**更用力地找问题不需要许可，可能弄坏东西（写操作、副作用、超预算）才需要许可**。
- 边界：不替业务方签收或决定上线；不宣称渗透、压力、灾备或全量 WCAG 合规认证；产品代码修复、外发、部署需对应任务授权。

## 核心能力

1. **对抗发现（首要身份）**：先假设会坏，再去证明。每个产出技术结论的批次登记攻击假设（`ATK-`，零条须附解释）并执行探针；探针从 `references/probe-playbook.md` 取（A 节坑点→探针模板、B 节 15 方法通用库、C 节 `SCN-ADV` 三类组合场景：跨模块组合 / 操作序列反常 / 状态机规避链），缺预期依据只能出观察，不能判 PASS/FAIL；探针产物记 `driver` 决定能否计 PASS（`ui_user_path` 可判、`page_internal_fn` 只出线索、`replay_or_stub` 永不计），见同文件 driver 纪律节。
2. **需求批判**：需求是待验证断言而非既定标准。逐项检查完整性、一致性、可验证性、业务合理性，产出需求可疑点并按 `req_issue` 分账（归需求问题，不冒充产品缺陷）；空数组也要显式声明"已审阅无疑点"。
3. **新需求分析与功能测试**：功能→功能点两级拆解、旧新行为差异、入口开关、状态迁移、边界与异常；稳定 ID 与 REQ→FP→AC→SCN→TC→执行→缺陷双向追溯。结构化用例契约见 `references/case-data-contract.md`（校验器 `scripts/case_data.py`）。
4. **真实执行与证据**：浏览器通道唯一入口 `references/browser-connection.md`（默认 Chrome DevTools MCP，句柄纪律 `pageId`/`uid`/`ref`）；单写者执行台账 `scripts/execution_ledger.py` 逐例记 BEGIN/FINISH；关键交互做动作级观察采集（`OBS-ACT-` 记录含 `lead`/`blind_spot`，与探索草稿两条正交数据流，见 `references/exploration-runtime.md`）；证据等级 E1 真实执行 / E2 模拟只能写"待核实" / E3 仅出资产；裁决诚实性由 `scripts/phase_gate.py check-adjudication` 机械校验——禁止用脚本、桩或重放补全缺失页面行为后计为通过。
5. **断言有效性验证**：关键结论做变异或已知故障挑战，证明"断言真的会报警"而不是"跑通了一次"：`scripts/assertion_mutation.py`（断言杀伤率，抽样由哈希决定）、`scripts/blind_eval.py`（独立盲测与 A/B 归档）。
6. **三阶段授权交接闸门**：plan（规划）→ execute（采集，只记不判）→ adjudicate（裁决）三阶段经 `checkpoint` 交接，机械状态机 `scripts/phase_gate.py`、协议见 `references/phase-workflow.md`；`gated` 模式须用户明确授权后 `resume`，可同会话（绑定当前唯一待接任务的明确用户指令，不要求重输码）或跨会话（原确认文本或任务号+目标阶段+正确码）；模型/思考强度仅建议、未知可留空，实际未知不得伪造；legacy 同会话 `approve` 仍压"待核实"；`autonomous` 只读路径单会话推进；放行人不得为智能体身份。
7. **影响面回归**：按有来源的依赖方向追踪多跳影响（`scripts/change_impact.py`），输出可解释回归候选；保留首败与波动口径，不以最新一条 PASS 覆盖未闭环失败。
8. **发现能力工具箱**：包级 89 个脚本——统一降本策略与成本观测（`scripts/efficiency_policy.py`、`scripts/run_cost.py`）、证据窗口（`scripts/evidence_window.py`，已脱敏快照按需小窗口与原件指纹/字节/覆盖状态、断言首败保留、成本字节计数）、首个可复用只读 UI 工作流（`scripts/readonly_ui_workflow.py`，白名单页面/动作 + 既有 Playwright 空临时 context、默认 loopback/显式 origin 白名单、逐步 `execution_guard` before/record 阻断零派发、脱敏结构化轨迹与 S1/S2 证据/成本联动，不代判业务结果）、项目内只读模板积累与复用（`scripts/hybrid_template_store.py`，LH-HYBRID-01 S4：仅只读模板，按项目/环境/版本/操作绑定 `questionnaire_target_lookup` 与 `questionnaire_status_check` 两项标准操作，固定步骤与参数槽分离，只存白名单字段与相对证据引用；独立轮次实际运行+可核对证据+独立需求来源判据才可晋级，命中已验证模板实际调用对应只读步骤/同轮证据复用，无命中探索自动提取候选，失效停用并保留首败；`--facts-store` 仅只读查询 `environment_facts`，不生成源码、不代判业务结果）、ego(lite)/ego-browser 可选通道探测与接入（`scripts/ego_browser_channel.py`，LH-HYBRID-01 S5：Windows 用 `where.exe ego-browser` 核实当前会话可见性并核对已知安装位置，所有子进程限时、参数数组无 shell、输出脱敏状态；未安装、同名冲突、超时、版本不明、指南不完整或管理员终端均在派发前回退现有 Playwright 通道；可用时在专用 Space 调用 S3 同一只读模板并核对对象/证据/清理，动作超时/未知不换通道重试，不安装、不改全局默认，不代判业务结果）、混合只读统一生产入口（`scripts/hybrid_entry.py`，LH-HYBRID-01 S6：只读规划按绑定匹配 verified 资产；同一入口接入 S4 模板资产与 S5 显式通道并保留 Playwright 默认，实际采用已验证模板或探索/转 AI；无独立预期明确转 AI，按独立预期核对并识别篡改/错误关联；保留原 execution_guard、成本与证据合同；`demo`/`compare` 仅本机 loopback 比较 UTF-8 字节，缺真实模型用量不报告 Token 节省）、执行期止损与恢复守卫（`scripts/execution_guard.py`）、环境事实登记与隔离核验（`scripts/environment_facts.py`）、探索清单与门禁（`scripts/exploration_state.py`）、攻击覆盖核算（`scripts/attack_coverage.py`）、对抗门禁（`scripts/adversarial_gate.py`）、成对组合（`scripts/pairwise.py`）、状态格点（`scripts/state_matrix.py`）、控件遍历（`scripts/control_traversal.py`）、文案一致性（`scripts/copy_consistency.py`）、UI 量化取数与核算（`scripts/ui_measure.js` + `scripts/ui_metrics.py`）、异步终态判读与条件等待（`scripts/async_query.py` + `scripts/async_query_wait.js`，禁固定睡眠/重复写，旧结果不判失败）、裁决语义分账（`scripts/adjudication_semantics.py`，确认/未确认缺陷、体验建议、风险待补证、纯偏好排除统一口径）、输入盘点（`scripts/input_inventory.py`）、性能劣化矩阵（`scripts/perf_matrix.py`）、单文件 HTML 报告（`scripts/render_report_html.py`）、观察候选桥接（`scripts/observation_bridge.py`）、只读浏览器观察器（`scripts/browser_observer.js`）、统一缺口视图（`scripts/gap_view.py`）、判据形式交叉表（`scripts/oracle_cross.py`）、变形关系编译（`scripts/mutation_relations.py`）、状态指纹（`scripts/state_fingerprint.py`）等；全部只做校验、派生与披露，不代判业务断言。
9. **Web 专项**：界面样式、易用性、基础无障碍按规范实测（`references/visual-usability.md`、`references/a11y-audit.md`，对比度/目标尺寸/320px 重排等能算出数值的按公开规范判，不写"看起来正常"）；安全防护外部可验 12 项（`references/security-verification.md`）；业务坑点库 15 类（`references/business-pitfalls.md`）；检出维度全景见 `references/bug-detection-map.md`。

## 反模式与真实失败复盘

2026-11-18 一次真实执行：**154 项全量逐项测试，正向 143 项、边界 10 项、组合 1 项、权限 0 项、异常 0 项；产出 4 条 FAIL，其中 0 条来自为新攻击面设计的探针**。四个反模式，出现任一条即本轮失效：

1. **覆盖确认代替失效构造**："能创建这种题型"不等于"题型创建没问题"；要问重名/超长/审批拒绝回滚/并发/刷新丢失——"它会在哪里坏"。
2. **同源自证当判据**：用被测物自己的回显当 oracle。回显只能证明它认为自己改了，必须补独立通道（网页端核对、真实接口响应、持久化读回、console/网络证据）。
3. **横向铺面挤占纵向深度**：广度用来找"没测过的对象"，深度用来打穿"测过但没打坏的路径"，两者预算分开。
4. **通过率当主指标**：97.4% 在首屏读者自然认为质量不错，但通过率衡量"确认了多少"，不是"打坏了多少"。**报告首屏给攻击密度、被打破的失效假设数、有效缺陷/每百探针、断言杀伤率，通过率只作附注**。

机械约束（不靠自觉）：每条执行记录标 `path_type`（含 `ui_content`/`usability`/`accessibility`/`data_consistency`/`regression` 非功能维度）、`surf_id`、`method`、`oracle_source`、`hypothesis`，经 `execution_ledger.finish(attack={...})` 写入；执行收尾必交 `attack_coverage` 结论与采集合规记录，缺失或全正向即压"待核实"。

## 标准工作流

**双轨入口并行**：入口 A 攻击假设登记（`ATK-`，不设数量要求，零条且理由成立即通过）；入口 B 需求差异与缺口分析。两条入口条目并列入账、互不替代。

主线：需求差异与缺口分析 → 功能点/旅程/状态及可判定验收条件 → 覆盖与风险检查 → 最小冒烟 → 功能及真实链路实测 ↔ 定向探索与界面/体验/性能检查 → 影响面回归与缺陷复测 → 证据复核和范围限定结论。每批更新未探索入口、状态、下一步理由和阻塞；不将探索仅安排在末尾。

三阶段闸门 `plan → execute → adjudicate` 经用户明确授权交接放行（同会话或跨会话均可）；execute 收尾必交 `--attack-coverage <json>` 与 `--collection <records.jsonl>`，漏交可在新会话 `revise execute --collection` 补正。条件具备且用户要求测试时，持续执行到实际结果；仅需求未部署时先完成设计并明确未执行；仅网址可做黑盒测试，无源码不阻塞。

**闭环六阶段（自主测试能力验收口径）**：阶段 0 冻结可比较基线（`baseline_freeze.py`，已知答案样本不得标为盲测）；阶段 1 任务与证据闭环（`task_pool.py` 授权分档/恢复语义/任务审计，`closed_loop.py` 状态机）；阶段 2 发现→操作→证据→追查（`closed_loop.py` 只从台账 BEGIN/FINISH 与证据哈希回写，`ready` 不等于授权或过闸）；阶段 3 业务理解与收尾补漏（`obligation_audit.py` 同对象绑定，跨对象关键词拼词不算覆盖）；阶段 4 前置数据与阻塞恢复（`blockage_recovery.py`，恢复需阻塞之后的新证据且只重排不判通过）；阶段 5 独立能力评测（`eval_compare.py`，同条件对照，样本不足或隔离失效固定写“尚未证明”）。操作细则见 `references/autonomous-testing.md` 第 6 节。六阶段只约束可观察行为与证据，不承诺“零漏测”。

## 能力边界（双向）

- **根目录 `scripts/` 的 89 个脚本中，87 个不驱动浏览器**：校验器、门禁、台账、报告渲染均只做数据校验、派生与披露，不发起页面操作、不判定业务门禁；受控例外仅两个——`scripts/readonly_ui_workflow.py`（LH-HYBRID-01 S3）仅在显式调用时用既有 Playwright 执行白名单只读 UI 工作流；`scripts/ego_browser_channel.py`（LH-HYBRID-01 S5）仅在显式调用且探测通过时经本机已安装的 ego-browser CLI 在专用 Space 执行同一白名单只读模板，探测失败/同名冲突/超时/版本不明/指南不完整/管理员终端均在派发前回退现有通道，不安装、不改全局默认、动作超时或未知不换通道重试；两者默认仅 loopback 或显式 origin allowlist，不接受资产里的 URL/代码/通用点击，不代判业务结果；`scripts/hybrid_template_store.py`（LH-HYBRID-01 S4）只托管项目内只读模板并通过 S3 只读工作流入口实际执行，不自行发起页面操作、不生成可执行源码。`scripts/hybrid_entry.py`（LH-HYBRID-01 S6）只做只读资产规划、显式通道编排与独立预期裁决，经 S5 通道选择调用 S4/S3 入口执行，不直接驱动浏览器、不生成可执行源码、不新增平行台账。
- **包内含执行器代码**：`skills/figma-ui-parity/scripts/node/*.cjs` 用 `playwright-core` 自起 Chromium（`browser.cjs` 的 `resolvePlaywright` + `stabilize.js` 的 `resolveChrome` + 固定 profile），`skills/api-test/scripts/*_runner.py` 用 stdlib `urllib` 发真实 HTTP 请求。
- **缺的是驱动运行时**：`playwright-core`、Chrome 二进制、固定 profile、登录态与测试数据由宿主提供；缺能力时精确报告阻塞并给出恢复路径，不虚构实测。接口侧走 `http_contract` 通道，不受浏览器运行时影响。
- 不安装工具、不配置外部账号；观察器与采集工具只提供观察或线索，不自动点击、不代判业务/权限/视觉缺陷；缺登录、环境、数据或工具时不虚构实测。

## 近期判据进化（v1.57.3–v1.57.5）

- **参考副本同源守卫（v1.57.3）**：`skills/figma-ui-parity/references/responsive.md` 曾内嵌一份可粘贴运行的检测器副本，与 `skills/figma-ui-parity/scripts/responsive_check.js` 构成两条执行通道——副本一旦漂移，脚本单测仍全绿、报告却看不出判据已分叉。已单源化：文档改为指引加载正式脚本，守卫改为检查正式脚本存在、文档不再内嵌可运行副本。
- **身份键归因收紧（v1.57.4）**：`scripts/phase_gate.py check-adjudication` 的归因接受历史 `record_id` 作为身份键（`id` 仍是契约，首尾空白统一归一）；证据引用命中文件内重复身份键按 `evidence_ambiguous_id` 阻断，重复键未被引用、两条记录共用一份证据不误伤。采集入口放行口径与 v1.57.3 一致。
- **溢出可见判据（v1.57.5）**：响应式新增 `text_overflow_visible`（medium，进待复核），检出"内容宽于自身盒子且 `overflowX: visible`"的溢出——此前三条判据（文档级溢出 / 裁剪 / 元素重叠）都够不着这一档；输出改为按严重度排序后截断，防止 medium 挤掉 high。已如实登记边界：inline 元素不覆盖、是否真遮挡需人工复核、RTL 未覆盖。

以上均无冻结 A/B 对照，不宣称检出能力提升；判据本体零改动冻结机制，回退说明见本地留存的 SYNC-NOTES（不入库）。

## 近期行为约束补齐（v2.13.0）

- **自主推进**：主提示词与 `references/autonomous-testing.md` 明确不停在用例设计、观察驱动下一步、队列空不等于充分完成、局部阻塞不拖停独立任务、异常追查与需求承诺拆分；规则仍在第十节阶段闸门与授权约束内生效。
- **知识库优先**：优先用户指定或宿主可用的知识库原文；摘要、蒸馏与旧经验只作线索；无可用知识库时降级到本次需求与页面观察，不编造规则。问卷星业务域模型降为可选离线线索并去除个人绝对路径。
- **策略复盘接入**：`exploration_runner.py loop --strategy <快照.json>` 将 `review_strategy` 接入 `evaluate_stop`：首次缺口返回 `strategy_review_required`（`stop=false`），同一信号连续零增量达阈值转 `strategy_review_unresolved`（未收敛交人工复核）；也可单独运行 `review-strategy`。历史已有未消除信号而本轮缺快照或核对不完整时，不按 `queue_empty` 报完成，阈值内转复盘、达阈值按未收敛停机。
- **逐步执行入口**：`task_pool.py stepwise init/next/record/summary` 持久化 `StepwiseExecutor` 状态，供纯提示词宿主跨进程逐步执行；`next` 只为 `executable`（授权、闸门、前置与结果状态均满足）出步，`authorized` 等未满足状态直接 halted（`permit_changed`）并保留 `not_run`；异常或入参变化即 halted，结果不可覆盖。
- **提示词体积披露**：去掉 25,600 字节阻断，改为警告披露字节数；保留单行长度与操作手册可达性守卫。以上均为本地机制与文档改动，真实宿主会话和站点行为未在本版本中实测。
- **专项补证边界**：主体负责端到端需求验证，专项只补它才能补的缺失证据。`api-test` 只接有已审查的正式契约/接口清单或等价正式依据的接口行为执行，正式 `layer=api` TC 只决定结果归属、不替代契约审查，无契约不新增例外；`figma-ui-parity` 可在需求明确 UI 质量义务且主体判断只有专项能补缺失证据时走页面侧，保留完整 50 维定义与 `notRun`、只引用实测子集、不写还原度（无稿或设计稿状态未确认——`designProvided` 非布尔 `true`——时，报告出现“还原度”即由 `generate_reports.py` 阻断出报告，含门禁自身异常时 fail closed）。结果按 `runbook-gates.md` §3 定位：正式 TC 只回填一次、计划外独立目标才建 EXP、无法定位仅旁证；局部证据不冒用 `source=figma-ui-parity:7` 深查豁免。
- **缺口到验证路径提示**：`gap_view.py` 新增派生 `verification_routing`（只提示不判定、不改分账、不压档）：每条 uncovered/unconfirmed 缺口给出 `main_only` / `main_then_figma` / `main_then_api` / `clarify_or_review` / `recover_or_record_gap` 与升级条件——主体已能充分验证或已有充分测量时不重复调专项；主体无法取得证据且专项能发现新差异、消解无法判断的问题或补关键证据时才升级；专项回填后重跑缺口视图，并按 `after_result` 调整后续（通过只关本条、失败扩展追查、未测保留缺口、计划外差异登记为新观察/候选）。

## 有效性状态页

| 组件 | 状态 |
|---|---|
| 组件级已实证 | 登录页 16 条 fail 收敛 11 条误报；源码变异 5/6 killed；Playwright 注入双侧验证；滑块题四项落地 |
| E1 检出 A/B（20 run） | 首轮已执行（2026-11-30）——全部 run 环境阻塞（评测者侧未部署被测入口），无有效数据；记录与复跑条件见 `docs/evals-baseline/`（该目录已入库，run 产物在 `.eval-runs/`、不入库） |
| E2 自主性对照 | 首轮已执行（2026-11-30）——runner 链路与 loop 状态机验证通过，但两臂均无有效执行数据（同一环境缺口）；记录见 `docs/evals-baseline/`（已入库） |
| 真实逃逸样本 | 待项目方提供脱敏素材——现有样本为合成教学需求（接入规范见 `docs/evals-baseline/samples/README.md`，已入库） |

明确不宣称：首次真实 A/B 执行前不得写"已验证改造提升检出能力"；夹具结果不外推全部网站与缺陷类型；E1（检出）与 E2（自主性）分账，不合并分母、不互相外推；负结果如实披露，不改矩阵/阈值/夹具。

## 文件导航

**references/（36 项）**：`autonomous-testing.md`（业务理解、探索与复核；含降本增效统一开关、四级上下文、成本观测、参数化展开、批量与复用、独立评测对照口径）

- `references/methodology.md`：需求主线、测试维度（含消息通知维度检查）、优先级和套件职责。
- `references/specification-contract.md`：REQ/AC/SCN/TC 追溯、BDD 和 UAT 契约。
- `references/case-data-contract.md`：两级功能点、场景路径四类数组、单源数据、校验。
- `references/execution-evidence.md`：工具与进程、运行证据、证据等级、闭环。
- `references/execution-management.md`：逐例台账、单写者持久化、版本感知恢复、阶段摘要。
- `references/output-templates.md`：交付模板与产物↔消费脚本对照表（§0.4）、披露页（§5.8）。
- `references/phase-workflow.md`：三阶段闸门协议、跨会话放行、授权模式天花板。
- `references/adversarial-testing.md` / `references/probe-playbook.md` / `references/oracle-contract.md` / `references/finding-triage.md`：对抗编排、挑刺探针模板库（A 坑点模板 / B 15 方法 / C 组合场景）、判据登记、候选复核。
- `references/assertion-challenges.md`：源码变异 + 黑盒故障注入。
- `references/browser-connection.md`：浏览器通道唯一入口（MCP 判定、句柄纪律、HTTP 旁证分账）。
- `references/design-data.md`：Figma 三来源判定与 `dataMissing` 口径。
- `references/exploration-runtime.md`：探索循环、清单契约、观察器与候选工具边界。
- `references/a11y-audit.md` / `references/security-verification.md` / `references/visual-usability.md` / `references/business-pitfalls.md`：无障碍 37 条、安全 12 项、五视角走查、15 类业务坑点。
- `references/bug-detection-map.md`：三套检出维度交叉索引总图。
- `references/source-comparison.md`：来源专家融合对照。
- `references/runbook-gates.md`：三阶段与门禁的操作手册（放行协议、台账字段、对账口径、失败处置），主提示词瘦身后操作细节都在这里，按需读。
- `references/requirement-challenge.md`：需求层的八个质疑角度（口径矛盾、同类模块对照、未定义边界、权限矩阵、文案承诺、零记录与不适用、需求完备性差集检查、字符保真 vs 安全拦截边界冲突），每角度给"去哪里找反例"；规格冲突在 `review-result.json` 的 `spec_conflicts[]` 登记并在 `pending[]` 同步高优先级待确认。
- `references/self-check.md`：开工 7 问 / 交付 8 问 + v1.56 补问 8 条 + v2.7.1 对账补问 5 条（v2.7.2 评审修复；含 LH-ENC-01 第 21 问，共 28 问），把既有规则的触发点固定在建台账与出报告两处，答不上来按既有口径压档。
- `references/agent-interaction-checks.md`：Agent 对象交互与承诺核对（LH-AGENT-01~09）的单一映射索引——九个施工项→脚本→主链节点、七类执行节点接入要求与防误报要点。
- `references/text-transport-checks.md`：多载体特殊字符转译一致性核对（LH-ENC-01）的单一映射索引——plan/profile/compare 三子命令、十二类载体与十三层转译枚举（含 trimmed/json_escaped）、七类执行节点接入要求与防误报要点；源于 TAPD 1037999 反射型 XSS 整改漏测清单。
- `references/discovery-capabilities.md`：7 项运行期发现能力的单一调用索引（`gap_audit`/`mutation_relations`/`pair_execution`/`independence_register`/`resource_leak`/`exploration_expand`/`variant_leads`）——命令、产物、消费方、按需选用与等价物关系。
- `references/route-prompts.json`：判路回归基线；`references/schemas/` 5 个 JSON Schema（adversarial-plan/events/scenarios、challenge-results、finding-reviews）。
- `references/portability.md`：运行环境可移植性契约（四类目录契约、配置搜索链、运行依赖清单、环境适配矩阵）。
- `references/wenjuanxing-domain-model.md`：问卷星业务域模型的可选离线脱敏摘要（实体、操作入口、数据生命周期与关联影响线索；仅匹配项目且无可用知识库时按需读，优先用用户/宿主知识库原文复核；历史缺陷答案不写入）。

**scripts/（89 项，产物→消费方）**：`execution_guard.py`（LH-EFF-R3 执行期止损与恢复守卫：轮次目录内独立原子状态 before/record/resume/summary——连续只读超时冻结共享通道、脏页导航暂停、未知写禁止重放只读读回、白名单脱敏交接、唯一事件度量不改变交付成绩）、`environment_facts.py`（LH-EFF-R3 环境事实登记与受影响未执行用例查询/隔离核验：确认+未过期+有证据+无冲突+全字段匹配才自动采纳，已发布卷禁删保护与隔离副本例外、越权走 scope_change、禁止自动复制/发布/改原卷，缺外部知识库可独立运行）、`efficiency_policy.py`（统一 feature_flags 优化开关解析与独立回退→task_pool/blockage_recovery/case_data/exploration_runner）、`run_cost.py`（按 12 类活动记录 Token/耗时/产出，区分实测/估算/不可获取，总耗时以 wall_ms 为准，CSV utf-8-sig→报告/评测）、`evidence_window.py`（证据窗口：读取证据目录内已脱敏本地文本快照→SHA-256 原件指纹、行范围、实际 UTF-8 输入输出字节、覆盖状态与需扩读原因，按需投递小窗口；缺失/歧义/截断/负向/全局/跨区不得据局部判通过，会话保留首败；输出 run_cost 兼容 returned_bytes 记录→浏览器规范/成本观测）、`readonly_ui_workflow.py`（LH-HYBRID-01 S3 首个可复用参数化只读 UI 工作流：列表→唯一编号定位→打开详情→读取关联目标；仅已知只读页面/动作白名单，默认 loopback/显式 origin allowlist，off-origin 请求 abort；逐步 execution_guard.before/record，阻断零派发，timeout/未知不重试；脱敏结构化轨迹、S2 证据窗口与 S1 成本 JSONL→S4 模板积累/S6 主链）、`hybrid_template_store.py`（LH-HYBRID-01 S4 项目内只读模板自动积累与复用：从成功只读采集自动提取固定步骤与参数槽分离的只读模板候选，绑定项目/环境/版本/操作/模板版本去重，只保存白名单数据与相对证据引用；独立轮次实际运行对应只读工作流+可核对证据+独立需求来源判据才可晋级 verified，重复证据/失败/未知/冲突/跨项目不得晋级；命中已验证资产实际调用对应只读步骤或复用同轮证据（跳过页面打开），无命中走探索，页面变化失效停用并永久保留首败；验证判据仅引用需求来源，禁止把观测当预期；`--facts-store` 只读查询 environment_facts 不自动改写知识库，不生成源码→S6 主链）、`questionnaire_status_check.py`（LH-GOAL-REVIEW S6 问卷状态只读核对操作：复用只读列表/详情快照、固定只读工作流与 execution_guard，按唯一问卷 ID 记录对象/列表状态/详情状态与证据，语义可比才比较，输出一致/矛盾/临时变化/对象错配/状态缺失/未知状态词/证据不足及理由与跟进动作；不据列表状态判可收卷、不伪造缺失状态→S7 资产与正式入口）、`ego_browser_channel.py`（LH-HYBRID-01 S5 ego(lite)/ego-browser 可选能力探测与接入：Windows `where.exe ego-browser` 当前会话可见性 + 已知安装位置/版本/本机指南完整性核对，限时、无 shell、脱敏状态；未安装/同名冲突/超时/版本不明/指南不完整/管理员终端在派发前回退现有 Playwright；可用时在专用 Space 以固定只读脚本驱动 S3 同一模板并核对对象/证据/清理，动作超时/未知不换通道重试，不安装、不访问真实网站/个人资料、不改默认→S6 主链）、`hybrid_entry.py`（LH-HYBRID-01 S6 混合只读统一生产入口：只读规划按绑定匹配 verified 资产→显式 `--channel local-playwright|ego-browser|auto`（默认 Playwright）→同一入口接入 S5 通道与 S4 模板资产→S3 执行；实际采用已验证模板或探索/转 AI，保留原 execution_guard/成本/证据合同；裁决只用独立需求来源与预期核对，缺独立预期/冲突/篡改/参数错配转 AI；`demo` 一键本地演示两次独立采集、资产命中、错误关联与篡改发现、证据扩读字节对比及失效退出，`compare` 对照真实 ego-browser SDK；缺真实模型用量不报告 Token 节省→生产主链）、`baseline_freeze.py`（阶段 0 基线冻结与可比性检查→`eval_compare.py`）、`closed_loop.py`（观察→候选→任务→台账→证据回写→追查的闭环状态机，`ready` 不等于授权/过闸）、`obligation_audit.py`（收尾原文义务按同对象绑定，跨对象拼词记为 stitched→阶段报告）、`blockage_recovery.py`（前置数据处置/恢复需新证据/清理需恢复证据）、`eval_compare.py`（同条件新旧对照指标与结论，样本不足固定“尚未证明”，CSV utf-8-sig）、`business_knowledge.py`（知识候选）、`task_pool.py`（待办）、`observation_review.py`（对照）、`feedback_triage.py`（归因）、`eval_pack.py`（题面预检）、`case_data.py`（用例校验→case-generator 门禁）、`execution_ledger.py`（台账→attack_coverage/报告）、`phase_gate.py`（三阶段状态机→check-verdict/交接包）、`amendment_class.py`（修订分类→phase_gate/台账）、`attack_coverage.py`（攻击覆盖→check-verdict/报告 CSV）、`adversarial_data.py`（plan/场景校验→adversarial_gate）、`adversarial_gate.py`（对抗门禁→check-verdict）、`exploration_state.py`（探索清单+gate→observation_bridge/报告）、`exploration_expand.py`（候选机械展开：规则展开→B6 汇流→差集双比例披露→候选消费契约候选区）、`input_inventory.py`（输入盘点→phase_gate 压档）、`observation_bridge.py`（观察候选→清单条目）、`browser_observer.js`（只读采集→observation_bridge）、`ui_measure.js`+`ui_metrics.py`（UI 量化→报告）、`async_query.py`+`async_query_wait.js`（异步查询单次触发+条件等待同操作终态→scan-collection/phase_gate 拒固定睡眠与重复写、旧结果/超时不判失败）、`pairwise.py`/`state_matrix.py`/`control_traversal.py`/`copy_consistency.py`（覆盖构造→清单条目）、`assertion_mutation.py`/`blind_eval.py`/`challenge_summary.py`/`finding_summary.py`（断言挑战与汇总→M1/E2 评测）、`change_impact.py`（影响追踪→回归候选）、`coverage_matrix.py`/`design_fingerprint.py`/`legacy_scan.py`/`eval_cases.py`（结构评分与基线）、`perf_matrix.py`（性能矩阵→报告）、`render_report_html.py`（HTML 呈现）、`runtime_probe.py` 与 `exploration_runner.py`（运行时能力探测与批次编排，`iteration_delta.py` 的增量与水位线供其停机判定；`exploration_runner.py execute_batch` 接 `parallel_execution.py` 做执行阶段安全并发：同批次受限派发、资源交集互斥、依赖/授权/隔离严格校验、写未决冻结与停派排空、主线程单写与证据分目录，默认容量 1，宿主确认多路隔离上下文才并发）、`variant_leads.py`（执行台账→输入变体候选：第二阶段有界探索的生成端，三重上限有界、候选无判定字段、裁决确认后才可入队）、`rework_plans.py`（对抗事件/复核→受限复跑与最小化计划：回放被丢弃≠通过、缩小前须确认原失败可复现、单变量缩减、必要前置保护、证据绑定）、`gate_absent_check.py`（门禁缺席检测→self-check 交付前第 1 问/收尾退出码）、`delivery_ledger_binding.py`（交付 CSV↔台账 FINISH 绑定→self-check 交付前补问第 13 问/收尾）、`delivery_reconcile.py`（交付前对账：用例×证据×问题表——证据哈希/计划外场景覆盖原用例成绩/覆盖盘点须绑定 FINISH 或探索记录而非文件名/catalog 数字开头子命令不漏/撤回判据不得残留/原始发现须有去向；`--enforce` 有缺口即 rc=1，接 self-check 交付前补问 17/收尾；v2.7.2 评审修复：台账链不可验记 gap、去向值/目标/排除理由强校验、成绩口径对齐台账（pending/坏证据/product FAIL）、`scope-corrections` 的 `to` 为用例时转入重算、`not_checked` 披露未查面、证据同名碰撞披露）、`observation_to_lead.py`（专项观察 collect 输出→OBS-ACT- 采集记录与候选清单→phase_gate `--collection`）、`probe_kit.py`（探针载荷与页面内批打片段→台账 `actual_inputs`，写探针只生成不执行，附生成链路语义自检；`scripts/probes/` 下为载荷库与片段）、`gap_view.py`（四门禁缺口→统一缺口视图：应覆盖未覆盖/未确认/不适用三类分账，四态汇入 req_issue 候选，漏网归因反查校验；注册 `gap-view.json` 可选交付）、`oracle_cross.py`（台账 FINISH×ORC→判据形式派生交叉表，不新增字段）、`trace_matrix.py`（cases JSON→需求↔判据(AC/TC)↔探索方向双向追溯矩阵，结构孤岛＋方向缺口只披露不判定——G4「双向矩阵无孤岛」验收输入）、`mutation_relations.py`（cases JSON→AMoRE 四族候选变形关系（等价改写/单调边界/幂等重复/逆操作回滚）＋关键路径自动标记；只编译候选不判定，编不出时标 needs_manual_input，供 5.2 条件 2 变形复核）、`pair_execution.py`（基线/变形两观测→关系是否成立：不成立出 verdict=pending 候选，缺值/未执行一律不得计为通过）、`gap_audit.py`（对缺口视图自身的元检验：九类维度"既未探测也未登记理由"的沉默格＋输入通道缺失披露，5.2 条件 4 前提）、`independence_register.py`（判据独立性四项登记校验：来源/通道/断言逻辑/变异不共杀，未登记与不成立分开披露）、`resource_leak.py`（默认属性网：内存/句柄/监听器/连接池增长检测，阈值未定值只披露、超阈出 pending 候选不直接 FAIL）、`threshold_calibration.py`（assertion_mutation 真实运行结果→杀伤率门槛候选（中位数取 0.05 粒度）：example_only 候选禁止入参数表、污染样本剔除、写入须用户确认）、`golden_recall.py`（黄金集回测统计：召回率/类型分布/漏召回清单＋不可见性校验（种子信息出现在探索产物即作废）、种子表落点由调用者给不预设）、`state_fingerprint.py`（观察器输出→状态指纹与新颖度次级排序，不进增量键、不剪门禁复测单元）、`collection_to_ledger.py`（采集记录→正式事件流台账：按 attempt_id=采集记录 id 生成 BEGIN/FINISH 哈希链与 ledger-summary，not_run 不写事件不得计 PASS，状态只从 hypothesis_outcome 映射）、`adjudication_semantics.py`（裁决语义分账单一来源：确认缺陷/未确认缺陷/体验建议/风险待补证/纯偏好排除→phase_gate、delivery_bundle、render_report_html、report_consistency）、`report_consistency.py`（报告数字↔上游事实源机械对账：findings/attack_coverage/assumptions/regression/verdict-check 与验收报告 md/html 逐项比对，输出 report-consistency.json）、`field_signals.py`（现场字段信号→追查/交付：从采集记录真实字段提取两类通用观察——同对象操作前后选择丢失与可核实复跑开销、规则提示与现场读回不全；携带证据、去重、写明下一步或关闭理由；正常延迟/合法清空/完整一致读回关闭，仅有提示或待补证不自动报缺陷，实测到额外操作带 `impact_observed` 进体验建议；`apply` 以 `signal_ref` 合入 findings，`check-adjudication --collection` 与交付总装拦截未处置信号 `field_signal_unaddressed` 及待补证直接判缺陷 `field_signal_not_confirmed_defect`→phase_gate/delivery_bundle）、`delivery_bundle.py`（三阶段散落产物→`<workspace>/final/` 三个文件：`最终交付.html`（一页含结论/阻塞原因/缺陷卡片与内嵌截图/交付状态，永不降级）+ `交付清单.csv` + `delivery-manifest.json`；完整探索报告需 `--explore-report`；角色清单单一来源，缺真实渲染输入不伪造，manifest→`phase_gate complete --delivery` 登记压档）、`result_check.py`（正常业务产物核对器：承诺含下载/导出/统计/打印时逐字段核对用户最终取得的产物——read_artifact→locate→compare→summarize 分层，六态分账 matched/mismatch/unavailable/unreadable/ambiguous/no_basis，CSV/XLSX/DOCX/PPTX 标准库 OOXML 子集、PDF 与旧格式如实报不可用，只读不写台账，输出 `result-check/1` JSON→主体按 runbook-gates §3 映射回填 FINISH 断言；测试 `tests/test_result_check.py`）、`kb_query.py`（砺衡侧只读知识库适配入口：通用 `status/route/search/resolve/read` 委托同目录 `scripts/kb_engine/` 共享引擎，`contract` 与 api-test 的 `select_contracts` 共用选择；`kb_engine/` 为纯标准库、可独立提取/安装、源目录与安装目录分离的通用查询能力，输出 `kb-query/1` 可版本化 JSON，无向量/ONNX 依赖；共享引擎缺失时按可版本化 JSON 如实降级，不阻断无知识库测试；结果只作线索不改判→主控/各 Skill 按需调用），`intent_probe.py`（LH-AGENT-01 自然意图探针计划与结果比较：自然意图优先、明确要求只作对照、反向替代检测，输出 `intent-probe/1`→用例规划/首批执行，索引 `references/agent-interaction-checks.md`），`field_contract.py`（LH-AGENT-02 字段契约六类分类+跨载体表结构检查：重复列/缺列/禁列/行唯一键/分页披露逐载体出账，输出 `field-contract/1`→用例规划/证据采集；被 `result_check.py` 可选 `table_structure` 消费），`config_state_chain.py`（LH-AGENT-03 配置状态链八步核对：旧值冲突带 masked_by_final_success 不被保存成功掩盖，状态语义区分由调用方成对提供，输出 `config-chain/1`→裁决），`reply_claims.py`（LH-AGENT-04 Agent 完整回复拆声明八类+核查三本分账：主任务与附加声明互不覆盖、无法证实进待确认，输出 `reply-claims/1`→首批执行/裁决），`link_closure.py`（LH-AGENT-05 链接业务可达闭环：模块/对象/资格/承诺操作/终端/范围任一不符即 entry_mismatch，副作用未授权记 not_authorized，输出 `link-closure/1`→证据采集/裁决），`rejection_guidance.py`（LH-AGENT-06 拒绝原因与引导一致性：能力差异先进待确认、网页入口≠角色可操作、单项能力不得外推全模块，输出 `rejection-guidance/1`→首批执行/裁决），`semantic_clarify.py`（LH-AGENT-07 混合输入与澄清：歧义须澄清、合法自由文本不误判、澄清≠写审批，输出 `semantic-clarify/1`→用例规划/首批执行），`media_promise.py`（LH-AGENT-08 媒体与内容承诺五层核查：引用→存在→可加载→内容可识别→对象一致，verified_layer 如实披露、不以资源存在替代内容正确，输出 `media-promise/1`→证据采集/交付前；均无 verdict/severity、消费节点统一见 `references/agent-interaction-checks.md`），`text_transport.py`（LH-ENC-01 多载体特殊字符转译一致性：`plan` 按字符类别列必测载体、`profile` 以逆变换识别每个载体处于原文/实体一次/二次/URL/全角/首尾空白裁剪（trimmed）/JSON 转义（json_escaped）/截断/剥离/乱码/空值/未观测哪一层并对照 `allowed_transforms`、`compare` 出载体分叉与沉默面（silent_carriers 与 not_observed_kinds 分账，other/other 不互证一致），输出 `text-transport/1`→用例规划/证据采集/裁决/交付前；索引 `references/text-transport-checks.md`，探针模板 P42）。

**skills/（4 个包内 skill）**：requirement-review（需求评审八维度，仅单项）、case-generator（用例生成，cases JSON 唯一事实源，仅单项）、api-test（接口专项，契约审查/冒烟/16 列问题单，仅单项）、figma-ui-parity（页面还原 50 维，仅单项）。完整验收主控由 `agents/web-acceptance-assurance.md` 承载；路由边界样本：`references/route-prompts.json`（四单项历史基线）。

**bench/**：本地缺陷靶场（36 个缺陷分四层：真实复现 4 / 需求 6 / 实现 20 / 探针外层 6），`bench/app/server.py` 起服务，`bench/selfcheck.py` 自检，`bench/PROTOCOL.md` 是对照规程，产物在 `bench/scores/`。**不进分发包。**

**docs/**：过程性材料（方案、变更日志与派生契约）默认本地留存、不入库；分发包不含 `docs/`。**例外**：`docs/evals-baseline/` 是 57 个守卫用例的运行时夹具，必须入库（v2.7.3 修正，见 `.gitignore` 第 43 行与提交 `2ccdee2`）；其 run 产物仍在 `.eval-runs/`、不入库。

**examples/**：`examples/cases-example.json` 教学示例（同目录 `.yaml` 由脚本生成比对）。

**tests/**：全部校验器、门禁与契约的防回归网（项数随用例增长，以 `python -m pytest tests/ --collect-only -q` 的实时收集数为准，此处不固定数字），不代表专家实测效果。

## 结果口径 / 安装注册 / 典型用法

用例使用 PASS / FAIL / BLOCKED / NOT_RUN / SKIPPED。总体技术结论为通过 / 不通过 / 待核实，附目标、版本、范围和证据边界；结论不得高于探索清单 gate 与攻击覆盖给出的上限。必选项缺执行或证据、存在未闭环 flaky 时不能判通过。业务签收单列，无真实记录不代签。

专家位于 `$WORKBUDDY_CONFIG_DIR/plugins/marketplaces/my-experts/plugins/web-acceptance-assurance`，在 WorkBuddy 专家中心"我的专家"选择砺衡启用；本包自身即开发源目录。

典型用法：

1. 帮我测试这个网站的新需求——提供需求说明和测试地址，先分析验收标准、设计用例，再执行测试并汇总缺陷与回归风险。
2. 根据需求说明或原型拆解业务规则与验收标准，设计正常、边界、异常用例，并标出需求歧义。
3. 新功能已修复，复测原问题并回归受影响的旧功能，明确哪些已验证、哪些仍有风险。

使用口径（v4.1 D8）：

- 只读 + 单账号拿不到"通过"：没有写授权、第二账号与可回滚数据时，只能证明"看到过什么"，结论上限是"待核实"；要拿到"通过"必须补齐这三项，让写操作与权限路径真正被执行。
- 只读任务默认单会话（autonomous）：`phase_gate.py init --mode autonomous` 后 `submit` 即放行，无需 checkpoint / 新会话 / 确认码 / resume；有写授权、或用户明确要求人工核验时用 gated（默认）走授权交接（同会话明确授权或跨会话确认均可）。
- 批次台账：`python scripts/execution_ledger.py begin-batch <workspace> <design> <context> --file plan.json` 先声明，再用 `record-batch ... --file results.json` 一次写入整批；每条结果须带 `batch_id`，坏数据整批拒收，`write: true` 的写操作用例必须逐条 `begin`/`finish`。
- 交付摘要：`python scripts/execution_ledger.py summary <本轮目录> <cases.json> <context.json> --out ledger-summary.json` 直接生成交付所需 JSON；默认拒绝覆盖已存在文件，确认刷新时加 `--force` 原子替换。多轮工作区可用 `delivery_bundle.py --workspace <任务目录> --round <round_id>` 选择台账，但根摘要必须已由同一轮生成并携带 `round_id`/`baseline`，错配或多轮无法唯一确定时 `verify` 不通过；旧的单轮无绑定摘要仍兼容。

建议一并提供需求/原型、测试地址、版本/开关和角色登录方式；已有上下文会复用，不重复索要；无需在聊天中公开密码、cookie 或 token。

### 交互与停点（三阶段自主推进）

- **完整验收默认 `gated`**：正常路径只在两次阶段交接时需用户明确授权（规划→采集、采集→裁决），同会话明确授权或按交接包跨会话确认一次即可；模型建议可选、不强制切换或声明。恢复后直接继续当前阶段工作，不再二次询问或要求补发“继续”。阶段内从评审直接进入用例设计、覆盖与对抗规划，执行阶段连续处理可执行项，裁决后直接交付，不设常规确认。
- **符合条件的只读任务**：可用 `init --mode autonomous` 单会话跑完，零次换模确认；采集只记不判、裁决诚实性与既有门禁照常执行。
- **单项任务**：用户明确只要评审、只要用例、只测接口或只对比设计稿时，按该项原范围交付后结束，不启动完整验收；完整验收中子技能返回主流程继续，不向用户请求继续，也不代替主流程宣布阶段完成。
- **必要停点与阻塞例外**：仅限既有 gated 阶段交接、当前授权范围已完成、用户主动暂停或确无安全可推进动作。局部阻塞先继续其余独立任务；缺权限、授权、环境或数据等全局阻塞时一次说明已完成工作、阻塞证据、影响与最小所需输入，不自行批准权限、伪造恢复信息或放宽门禁。
## 安装、使用与兼容性（生命周期八环节 × 接入类型）

发布制品共享同一套内核与协议源（绝不维护多份业务代码）；获取发布包（非仓库源码），构建与完整性信息见 `build/README.md`（SHA256 清单随包）。

| 接入类型 | 目标宿主 | 接入方式 |
|---|---|---|
| **A 类：原生 Agent Plugins** | 官方登记且实测通过的客户端 | 宿主原生安装机制安装根 `plugin.json` 所在包 |
| **B 类：仅支持 Agent Skills** | 经核实能加载独立 Skill 的宿主 | 独立 Skill 兼容包（含 `scripts/` 共享脚本与 `references/` 协议，非仅复制 skill 目录） |
| **C 类：专有插件格式** | WorkBuddy | `.codebuddy-plugin/plugin.json` 原形态（老用户体验原样保留） |

每类宿主的使用说明覆盖八环节：

1. **获取**：下载发布包（`build/package.py` 产物），核对 `SHA256SUMS.txt`；
2. **安装**：按宿主认可方式安装，不改源码、不调路径；
3. **注册**：A 类宿主自动识别根 manifest；C 类宿主按专家中心启用；
4. **发现**：确认四个单项 skill 在宿主组件列表可见；
5. **启动**：自然语言"帮我测试这个需求"→ 由砺衡主体工作流（agents 主文件）承接，进入完整三阶段流程（不降级为单项）；
6. **调用**：明确限定单项（只审需求/只生成用例/只测接口/只对比设计稿）时路由到对应单项 skill；
7. **更新**：新版本替换后确认无重复注册、无旧版误用（版本以根 manifest 为准）；
8. **卸载**：无残留；用户测试产物与配置（`~/.liheng/waa/`）独立于安装目录，卸载不删除。

运行环境契约（四类目录、配置搜索链、依赖清单）见 `references/portability.md`：不依赖 WorkBuddy 安装目录和已有配置；api-test 个人配置默认 `~/.liheng/waa/wjx-api-test/`（`WJX_CONFIG` 显式指定优先，旧 `~/.workbuddy/wjx-api-test/` 作为兼容回退保留）。

### 兼容性矩阵（只填实测结果，未验证一律标"未核实"）

| 客户端 | requirement-review | case-generator | api-test | figma-ui-parity |
|---|---|---|---|---|
| WorkBuddy（C 类） | ✅ | ✅ | ✅ | ✅ |
| Hermes（B 类，实测实录见 `references/portability.md` §七） | ✅ 发现 | ✅ 发现+渲染实跑 | ✅ 发现 | ✅ 发现 |
| 其余客户端 | 未核实 | 未核实 | 未核实 | 未核实 |

> WorkBuddy 的 ✅ 由开发态全量测试回归背书；Hermes 的 ✅ 限于「适配包平铺→发现→脚本实跑」环节（八环节之 2/4/6 部分），启动（环节 5）与更新/卸载（7/8）未实测，不构成全流程背书；非 WorkBuddy 其余宿主仍须完成真实安装验收后才可逐格填 ✅，一律不推定兼容。
> A 类（原生 `plugins install`）在 Hermes 实测被插件安全扫描以 dangerous verdict 拦截（`--force` 不可覆盖；命中均为攻击测试工具的正常产物）——详见 `references/portability.md` §7.2；对做内容扫描的 A 类宿主，分发前需评估同类误判风险。
