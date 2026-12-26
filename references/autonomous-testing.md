# 自主测试能力（前置基线与五批改造）

本文件是五批改造与闭环六阶段的总入口，只规定目标、决策与按需读取；不新增独立事实源，不把流程文件当成果。

## 0. 目标与边界

- 目标：在用户给出的需求、环境与授权内，主动理解业务、持续选择下一步、实际执行并发现计划外问题，而不是只确认已生成用例通过。
- 边界：授权决定可做什么；探索不能无限扩范围，不能把理论上可能关联的低价值场景当必测项；知识只作候选，不替代本次已确认需求。不承诺“零漏测”：验收落在可观察、可复现的行为与证据上（见第 6 节）。
- 基线：改造前基线见 `docs/samples/20261225/baseline.md`；样本分组与盲测隔离见同目录 `sample-groups.csv`（机器可读列：sample_id/group/known_answer/layer/status/note）；冻结基线与评分口径见同目录 `baseline-freeze.json`、`eval-conditions.json`、`eval-scoring.json`。本轮落地记录见 `docs/砺衡-五批改造落地-v2.10.0-20261225.md`、`docs/砺衡-闭环六阶段落地-v2.11.0-20261225.md` 与 `docs/砺衡-降本增效与缺陷发现能力提升-v2.12.0-20261226.md`；v2.12.0 修改前基线冻结在 `docs/samples/20261226/baseline-before-v2.12.0.json`。

## 每批必须执行的业务闭环

1. 首轮先从原文独立列出对象、条件、动作、禁止结果和下游，再看已有用例。针对实际入口寻找字段的写入者、读取者和相邻状态，用同一对象的具体数据设计一次读回和一个正常对照；模板和关键词不作覆盖证明。
2. 每批或中断后运行 `python scripts/task_pool.py --cases cases.json --ledger ledger --context current-context.json --exploration exploration.json --collection records-collection.jsonl`。使用当下核实的环境，不得复制旧上下文冒充现场。可加 `--rules rules.json`，按观察 ID 提供独立的 expected、basis，按需给 reference、expect_change。保留人工复核；自由文本先核对事实，不能凭字符串差异报缺陷。
3. 先核 needs_reconcile。approval_required 先区分权限不足与动作属性未分类，回查已授权范围，禁止改写冻结用例或重复索要已有授权。数据不足时先查已有隔离对象及等价性，再按已授权常规操作准备、读回并记录恢复条件；条件未满足先做独立项。review 不是已测或缺陷：对照原始记录，追查相邻入口或状态，登记去向并保留来源。
4. 发现可验证的新业务分支时按下文登记、重算批次，在阶段和预算允许下由专家实际操作，记录新的 BEGIN/FINISH 和证据，重跑待办。收尾先独立从原文和观察找反例，再核对结论。尚有未处理观察、未决写入、恢复待测或重要新方向时，不得用空队列声称充分完成。只读脚本不执行页面、不批准操作。

## 1. 业务认知层（第一批）

- 业务知识：读本文件后按需执行 `scripts/business_knowledge.py select --model references/wenjuanxing-domain-model.md --requirement "<需求>"`，只加载命中的业务域片段；业务域模型随分发包提供（`references/` 在内），只作业务假设来源，不得把历史缺陷答案当判据；非问卷星项目不加载，不得用旧知识覆盖本次需求。
- 需求原文反向检查：`scripts/trace_matrix.py --cases <cases.json> --requirement-text "<原文或原文文件>"`，从原文独立拆出验证义务再与已有 AC/用例链交叉；原文未明确的推断标待确认。
- 影响推导：`scripts/business_knowledge.py impacts --change "问卷标题修改" --object 问卷` 生成生命周期候选（编辑→刷新→复制→下游展示→导出→历史兼容→副作用），再用 `change_impact.py` 计算已知依赖；候选按本次需求筛选。
- 数据×入口组合：`scripts/business_knowledge.py matrix --tokens "['普通中文','常用标点符号','长名称']" --entries "['列表','编辑','复制','统计']"`；复用 `coverage_matrix.py`、`state_matrix.py`、`pairwise.py`，高影响组合必测，普通组合代表性抽样。
- 负向结果与副作用：每个关键写操作同时检查“应发生”“不应发生（误改其他对象/清空无关字段/失败显示成功/取消仍修改）”。

## 2. 动态探索与调度（第二批）

- 统一任务池：`scripts/task_pool.py` 从正式用例、探索报告、动态候选、授权与阻塞恢复派生待办视图；不替代执行台账。`--authorizations` 是任务级授权声明，仅声明范围内写入为 ready，范围外写入强制 `approval_required`；阶段闸门仍按 `phase_gate.py` 执行。
- 候选去向：来自页面观察、线索、变体、缺口回灌的候选必须填写 `disposition`：`ready`（可立即执行，需 action/title 与 expected/oracle）、`merged`（写 merged_into 与 reason）、`prepare`（待准备数据）、`blocked`（写恢复条件）、`approval_required`（范围内写操作保留审批）、`not_applicable`/`deferred`（写 reason）。
- 回灌：`exploration_runner.py loop --candidates <数组>` 只核对已登记的同 ID 探索项。专家先按阶段规则核实授权、走 amend，把只读项写入同源探索清单并重算批次，候选需明确 requires_write=false、side_effect_pending=false；核对失败先补登记，不得跳过或重置预算。执行后保留去向历史，下一轮只提交尚待处理项；仍存在无处置候选时，`evaluate_stop` 不得按旧队列为空停机。真实写操作不因候选排序自动重放。
- 观察驱动下一步：每批重看页面/入口、状态、异常线索、恢复条件、预算与业务影响；发现异常后按业务关系追查同类、相邻状态、数据格式与历史数据，不能推定同一根因。
- 停止：保留副作用未决、预算耗尽、队列为空、连续零增量；声明“充分”前另需独立补漏通过且没有未处置候选。`budget_exhausted` 只表示停止执行，不等于充分完成。
- 禁止：只生成建议清单就宣称已探索；`ready` 候选必须经执行台账实际执行并留证据。

## 3. 测试敏感度与独立补漏（第三批）

- 关键动作前后对照：操作前（基线）→操作时→操作后→重新进入→下游使用；用 `observation_review.py review --observations` 比对 before/after、saved/shown、saved/reread、page_a/page_b、actual/expected。
- 多来源对照：需求与实际、参考功能、页面间、操作前后、保存与读回、Agent 回复与实际状态；参考功能差异仅在需求明确要求一致时有依据，否则登记待确认。
- 采集反向复核：`observation_review.py review` 会列出已出现但无验证结论的异常现象，不因所属用例阻塞而丢弃；确认后交 `observation_to_lead.py` 转换线索。
- 独立遗漏挑战：`observation_review.py challenge` 输出六个视角的缺口；有效缺口转成任务池任务，不只写报告建议。
- 误报约束：差异是线索不是缺陷；无实际观察不得编造差异；有明确判据才进入缺陷复核。

## 4. 自主执行保障（第四批）

- 任务级授权：开工前登记环境、角色、对象、允许动作、数据准备、恢复与清理、必须再次确认的操作；`task_pool.py --authorizations` 对范围内写入标 ready，超范围标 `approval_required`。不把全部有写入验收改无审批。
- 测试数据：前置清单逐项处理（已满足/范围内可准备/等价对象/调整顺序/外部依赖）；不要把局部缺数据当整个任务阻塞，其他独立任务继续。
- 阻塞恢复：阻塞项记录已完成、最后确定事实、未验证断言、原因、恢复条件与下一步；恢复条件经核对后 `task_pool.py` 重新排为 ready，恢复条件成立不等于测试通过。
- 长任务续测：以正式台账为事实源恢复，不依赖模糊记忆；写操作结果未知先核副作用，不重复执行。
- 减少负担：同一事实只维护一次，内部统计由脚本派生；报告只保留结论、问题、未完成事项与必要复盘。

## 5. 真实需求反馈与持续演进（第五批）

- 样本分组：开发样本只用于设计改进；回归样本验证既有修复；独立盲测样本不得提前给答案；正常对照用于检查误报；新需求现场用于真实生产力对照。
- 反馈登记：`scripts/feedback_triage.py --feedback` 将人工遗漏归入 M01–M12 单一主因，并给出能力改进建议；不记需求编号答案到通用规则。
- 历史经验到改进：检查已有能力→调用调度改进或补通用能力→增加正例/反例/边界/独立验证→新旧版本盲测对照→通过后沉淀。
- 分层评测：复用 `bench/PROTOCOL.md`、`blind_eval.py`、`golden_recall.py`；设计盲测、观察盲测、流程回放、隔离真实交互、新需求对照五层，环境无法恢复时只做适用层级。题目包用 `scripts/eval_pack.py --layer design|observation|replay|live_interaction|new_requirement --task-dir <题目目录> --out <运行目录>` 准备，题目目录含答案文件会被拒绝；它只确认不含答案，不替代评分前隔离复核。
- 指标与首期目标：明确义务遗漏率 0%、核心关联召回率 ≥95%、已知有效问题检出率 ≥90%、可执行任务遗漏率 0%、候选无去向率 0%、重复漏测率 0%、误报率 ≤5%、不必要人工干预持续降低；首轮以基线为准，不预填分数。
- 评测产物与用户可见结果统一用 UTF-8-sig 逗号分隔 CSV；内部交换保留 JSON/JSONL。

## 6. 闭环六阶段（验收口径与命令）

恢复条件预先登记非空 `expected`，新证据 `observed` 须同值；无法比较时保留阻塞。`verify` 和 `defer` 均为未结，复查须独立执行留证，只有 `close` 并说明依据才收口。审计结构合法不代表已执行。正式任务须核对环境、角色、对象、动作和未决副作用，`ready` 不签发授权。盲测按独立样本编号计数，层级须与清单一致，草案条件不得评分为提升。

目标校正：不承诺“测试全部问题没有遗漏”。可验收目标是：在明确范围、权限、环境和预算内尽量发现真实问题；所有发现都有处置去向；停止时如实说明覆盖、未测项和不确定性；用独立样本衡量漏报和误报。模型负责业务推理，脚本只负责校验结构、证据、授权与边界，机械词表不作“已理解业务”的证明。

- 阶段 0 基线：`python scripts/baseline_freeze.py freeze --root . --samples docs/samples/20261225/sample-groups.csv --conditions conditions.json --scoring scoring.json --out baseline-freeze.json`；前后对照 `compare --old --new` 只回答是否同题面/同环境/同口径，`comparable=false` 时不得比较检出能力；已知答案样本不得标为 blind（读取样本清单时直接拒绝）。
- 阶段 1 任务与证据：任务须可追溯 source/object/entry/operation/expected/authorization/precondition/status；`task_pool.classify_authorization` 分四档（已授权只读、已授权可恢复写、不可逆或高影响写、属性或授权不明），缺声明一律 approval_required；`task_pool.classify_recovery` 区分 done/in_progress/result_unknown/not_executed，result_unknown 先核对象状态、不得直接重放；`task_pool.audit_tasks`（或 `task_pool.py --audit`）查越权、已完成重排、结果未知重放、阻塞冒充通过（结果对象取其 status）。未决操作只拦自身或同一业务对象，其他独立任务继续。前次副作用未核（`side_effect_pending` 不是 false）的任务不算可执行。
- 阶段 2 发现→操作→证据→追查：`scripts/closed_loop.py` 的 `observe → propose → register → bind → followup → audit`。`ready` 只是候选去向，任务 `executable` 需同时满足授权 allowed、前置条件有证据、候选副作用已核对（`side_effect_pending=false`）、闸门凭据通过；结果只从 `execution_ledger` 的 BEGIN/FINISH 与证据哈希回写（`bind`），且 BEGIN 必须晚于任务登记时间，不能用既有结果回写新任务；不凭自述写通过。新场景用独立编号登记，不改写既有用例成绩；完成必须登记追查去向（verify/close/defer，defer 未收口算缺口）；停掉的候选不得再登记执行，跨对象候选必须写 `cross_object_basis`。
- 阶段 3 业务理解与独立补漏：模型先提出对象/角色/入口/状态/数据/下游（业务地图：显式依据或待确认推断，待确认项只作提示）；收尾用 `python scripts/obligation_audit.py audit --requirement <原文或文件> --verdicts <json> --map <json> --observations <json>` 核对：义务只在同对象结论上算覆盖；有锚点但关键词只在其他对象出现记 `stitched`，无锚点的义务直接记缺口（不算覆盖）；无证据或无判据的 PASS/FAIL 记 `verdict_problems` 且不计覆盖；已观察异常没有结论列 `unverified_observations`。`no_open_obligation` 只表示显式义务已核对，不代表测试充分。
- 阶段 4 前置与阻塞恢复：`python scripts/blockage_recovery.py prepare --preconditions <json> --policy <json>` 先判已有数据（有证据才算 satisfied），再按隔离对象/等价对象（需等价性依据并确认）/授权内准备/调整顺序/待审批/阻塞给出处置，局部阻塞只影响自身任务；`recover --block <json> --evidence <json>` 要求恢复证据晚于阻塞时间且副作用已核对，返回 `requeue=true, auto_pass=false`；`cleanup --items <json>` 每项需恢复证据，缺证据记为限制。
- 阶段 5 独立能力评测：`python scripts/eval_compare.py --old <run.json> --new <run.json> --samples docs/samples/20261225/sample-groups.csv --scoring scoring.json --out report.json --csv metrics.csv`。只有同条件、盲测样本达到 `min_blind_samples`、无答案泄露且有正常对照时，才给 improved / not_improved / regressed；否则固定 `not_proven`（尚未证明）。误报率变化须超过 `false_positive_tolerance` 才计改善或恶化。历史已讨论答案的样本只作开发或回归，不能替代盲测。
- 验收顺序：先确保任务不丢、操作不越权、证据不拼错；再让实际发现驱动下一步操作；最后用独立样本证明能力是否提升。

## 7. 降本增效与缺陷发现（v2.12.0，LH-EFF-01）

本节只规定如何消费既有能力，不新增第二套事实源、状态机或配置文件。统一开关复用执行上下文 `feature_flags`，由 `scripts/efficiency_policy.py` 解析；默认关闭的高风险优化（`deterministic_batch`、`adaptive_scheduling`、`adaptive_exploration`）必须显式开启，关闭任一项只回退该项行为。真实 Token/成本收益与检出提升仍以独立对照为准，本地验证通过不等于真实效果已证明。

- **四级上下文（L0–L3）**：L0 为专家目标、质量底线、授权与证据纪律，始终有效；L1 为当前需求明确义务、风险与例外，无损保留；L2 为当前任务、页面状态、新变化与待追查异常，增量更新；L3 为原始资料、完整台账、历史观察与详细证据，按编号精确回查。禁止有损压缩的内容：业务条件与限定范围、否定要求、例外条件、数据阈值、关键文案、角色与状态、未验证断言、已观察异常、未确认需求、矛盾证据、未决副作用、授权限制、恢复条件、重要关联业务，且保留原文定位。必须重看原文：独立反向补漏、证据矛盾、发现新关键业务关系、需求变更、摘要歧义、结论影响较大、新会话无法确认完整性、最终裁决需核依据。相同任务内已可靠读取且未变化的资料不重复全文读取；输入变化、跨会话或内容不可确认时必须重新核实，不能以“记得”替代。业务知识载入用 `python scripts/business_knowledge.py select --model <业务域模型.md> --requirement <需求> --model-cache <cache.json> --feature-flags <json>`：`incremental_context` 开启且缓存中的来源与内容 sha256 都一致时输出 `model_reused=true` 并复用已解析模型，内容变化或换会话即重读；关闭该优化时每次重读并写 `fallback`。
- **授权、规划与执行许可分离**：`scripts/task_pool.py` 的 `classify_permit(task)` 输出六态 `permit`：`not_assessed`（未评估）、`planning_only`（允许规划/待授权）、`authorized`（授权满足但阶段/前置未核）、`executable`（授权+闸门+前置+副作用均满足）、`denied`（明确禁止）、`state_unknown`（结果未知/未核副作用）。`authorization.decision=denied`（如 `writes_allowed=false` 或 `denies` 命中）与任务 `prohibited=true` 均为明确禁止，任何来源不得覆盖；`executable=false` 只是任务池不签发执行许可，不等同禁止。批量计划按 `permit` 放行 `authorized/executable` 的只读任务，分别写明“明确禁止/未评估/授权未放行/先核实状态”跳过原因；审计对 `denied` 却标 ready/executable 报 `prohibited_task_ready`，对非法许可状态报 `invalid_permit_state`。任务为已判定完成的旧数据不再重排；旧任务属性缺失时只保留待核，不默认只读、不推定授权、不阻断无关任务。
- **业务关系发现**：`python scripts/business_knowledge.py relations --input <关系来源.json> --out relations.json` 从六类来源收集关系候选：`requirement`（当前需求）、`page_entries`（实际页面入口）、`data_changes`（真实业务数据变化）、`product_knowledge`（已确认产品知识）、`historical_defects`（相关历史缺陷模式）、`observed_states`（当前操作发现的新状态和新对象）。每条关系保留 `sources`/`basis` 与“业务对象＋操作＋条件＋可核对结果”，同一关系被多来源确认时合并来源而不覆盖；全部为 `verified_dependency=false` 的待确认候选，只有提供 `confirmed=true` 且带 `evidence` 的产品知识标 `applicability=confirmed`；通用生命周期词表方向单列 `generic_reminders`（`reminder_only`），不得当作已验证真实依赖；没有来源的关系不生成，缺失来源写入 `sources_missing`。历史缺陷模式只作风险提醒，不是本次缺陷结论。
- **输出分级与决策摘要**：完整 JSON 始终保留为事实源；续批/批处理优先用摘要视图。`python scripts/task_pool.py ... --summary` 返回计数、重要阻塞/待复核编号、待对账与证据提示，不替代完整任务列表；`exploration_runner.py loop` 每轮写 `digest`（当前目标/对象/角色环境、确认事实、新增事实编号、异常编号、未决义务、需模型决策、预算与回查路径），`compact_output` 关闭时保留完整报告并写 `digest_fallback`。摘要只压缩传输，所有异常、阻塞、未决候选保留可追溯编号，原始事实按编号从 JSON / 台账回查。
- **参数化用例展开**：`python scripts/case_data.py expand <design.json> <out.json>`（受 `parameterized_design` 控制）把 `parameterized[{id, base_id|template, variants[{variant_id, params, overrides}]}]` 展开为独立编号 `模板id-variant_id` 的正式用例，再走原 `validate` 校验；验收条目已引用模板 id 时，展开会自动把各变体编号纳入同一验收义务，不需要再手写展开后的用例编号；扩展后不得覆盖 `id`、不得有重复编号、不得残留未替换占位符。展开结果是唯一正式事实源，变体预期独立、一条失败不自动连带其他变体或误判为通过；普通写法仍可直接使用，不强制参数化。
- **批量执行**：`python scripts/task_pool.py ... --batch-plan`（受 `deterministic_batch` 控制，默认关闭）只排列已知稳定、非写入、非高风险、非新入口/未知页面的只读步骤；写操作必须逐次台账与授权；授权未放行/需新增授权、高风险、未知页面、新入口、正在追查异常或需业务判断的任务一律不进批量。`task_pool.plan_deterministic_batch` 列出全部中断条件（对象变化、角色环境变化、页面结构变化、预期未满足、未预期提示、新业务入口、数据未预料变化、结果不明确、继续操作破坏证据、需要重新判断业务信息）；`task_pool.evaluate_batch_progress` 在任一步异常或结果缺失（视为当前操作结果不明确）后把后续步骤保留为未执行（`not_run`），`batch_complete=false`，异常回模型决策，不得因批次已启动计整批完成。
- **测试数据复用**：`python scripts/blockage_recovery.py reuse --objects <json> --context <ctx.json>`（受 `verified_state_reuse` 控制）只有环境/对象/账号/角色/状态/来源/最近核对/范围/清理责任齐全、最近核对有证据、`affected_by_ops` 明确声明为空（未声明同样视为缺少必需事实）、无未核副作用、未受其他操作影响、授权未变且不在首次操作/干净初始/历史兼容/独立对照/初始状态用途时才可复用；状态未知、污染或变化立即失效。复用只减少准备，不替代验证，不得因缺少现成对象放弃必需验证。
- **调度与方向切换**：`python scripts/task_pool.py ... --schedule --cost-hints <json> --deferrals <json>`（受 `adaptive_scheduling` 控制）按第一层必测责任（明确验收、核心链路、高影响关联、历史回归、已观察重大异常、独立补漏）> 第二层业务价值/新增信息 > 第三层成本排序；长期延后的重要任务提权，同层同成本档按页面/对象聚合但保留独立任务身份与独立结果，不裁剪、不因成本取消必测。`exploration_runner.py loop --feature-flags ...`（受 `adaptive_exploration` 控制）在连续零增量时给出切换方向提示（当前页面→关联页面、正常操作→状态变化、当前对象→关联对象、单字段→字段组合、新数据→历史数据、即时显示→持久化结果、当前结论→独立反向质疑），先切换方向而非直接结束；没有新缺陷不等于没有新信息，验证风险、排除不确定性、进入新状态、验证下游、发现新入口、取得独立证据、完成义务与恢复阻塞均属有效活动。停机前逐项核查：原文明确义务是否均有去向、高风险可执行任务是否处理、已产生候选是否有去向、未确认观察、应复查任务是否仍处 `verify`、未决 `defer`、未决副作用、可自主解决的阻塞、未验证关键入口、业务数据×具体入口的高风险缺口、独立补漏是否发现新方向、已有结论能否追溯到实际证据；独立补漏须从原始需求、业务对象、实际观察与变更影响重审，不只看已完成用例清单。停机 `status`：`running`、`completed`（当前范围必要工作完成）、`externally_blocked`（队列已空但剩余任务均因外部条件阻塞，需外部恢复后重排）、`budget_limited`、`risk_paused`、`further_review_required`；停止执行不等于充分完成。
- **逐步执行与现场中断**：当前通道不支持实时中断时，用 `task_pool.StepwiseExecutor(tasks, flags=None, max_steps=5)` 逐步执行，不得假装批后检查具有同等效果。它复用 `plan_deterministic_batch` 的步骤筛选：`next_step()` 每步执行前重新调用 `classify_permit` 核对许可，许可不再满足即以 `permit_changed` 停止；`record(task_id, outcome)` 只允许写当前步骤一次，已有结果与证据不得被后续动作覆盖（重复写入直接拒绝）；任一步出现异常、未预期提示、新业务入口、目标对象/数据变化、页面结构变化、结果不明确或缺失、证据矛盾时立即停止，后续步骤保留在 `summary()["not_run"]`；异常后仍发生的意外执行写入 `unexpected_executed` 并如实说明，不覆盖中止结论；最终 `progress` 复用 `evaluate_batch_progress`，整批不因已启动计为完成。同一页面多个字段可在 outcome 的 `field_checks` 中逐项保留独立结果。
- **策略复盘与过度探索防护**：`exploration_runner.review_strategy(snapshot)` 识别 E4-02 五类策略缺口：`only_direct_entries`（只测需求直接提到的入口）、`no_planned_exploration`（没有计划外探索或尚未执行）、`only_low_cost_done`（只完成简单低成本任务）、`high_risk_pending`（高风险任务长期未执行）、`anomaly_untraced`（已观察但未追查的异常）；缺输入列入 `unchecked` 且 `inputs_complete=false`，不推断为无问题。发现任一信号时 `strategy_review_required=true`，把结果传给 `evaluate_stop(..., strategy=review)` 会返回 `stop=false`、`code=strategy_review_required`、`status=further_review_required`，要求先重新评价策略而非直接结束。`exploration_runner.assess_deprioritization(direction)` 逐项核对 E4-03 降低当前方向优先级的有效条件（分支等价证据、无新增信息、复现已充分、已证明不适用、超出授权、存在更重要可执行风险）；仅成本高或仅连续未发现缺陷一律拒绝，重要业务责任即使延后也标 `deferred_not_dropped=true`，不等于放弃。
- **异常驱动关联放大**：`python scripts/observation_review.py amplify --anomaly <json> --context <json>` 从复现、输入、状态、入口、历史对象、关联字段、上下游、严重度八个维度生成 `AMP-xx` 追查线索（`lead_only`、`auto_execute=false`、`expected_basis_required=true`），只提示下一步，不自动执行也不直接判缺陷。`observation_review.py group --findings <json>` 只按显式 `root_key`/`defect_ref` 合并同一根因的多个表现，保留全部受影响对象与入口，分别计独立缺陷数与表现数；不按文案相似自动合并，不因去重丢失影响范围。
- **页面观察完整性**：观察器保留 `totalNodes/scannedNodes/truncated`，并在 `observation_limits` 记录源头截断：`truncated`、`requires_expansion`、`coverage`、`observed_scope`、`unobserved_scope`、`reason`、`items`（文本/列表/选项上限及丢弃数量）与 `source_ref`；发生任何文本或数量上限截断即 `requires_expansion=true`，不得当作未存在。`observation_bridge.py` 对截断或总量未知追加 `OBS-inventory-completeness` 缺口项，并在 `inventory_completeness` 输出 `state/truncated/requires_expansion/omitted_reason/raw_evidence_ref`，gate 标 `inventory_coverage_complete=false` 与缺口代码。`delta_observation` 只减少重复传输，不删除原始观察与证据：`observation_bridge.py ... --feature-flags <json>` 开启时 stdout 只回传 `delta`（`new_item_ids`/`repeated_item_ids`/`inventory_requires_expansion`，原始清单仍写入输出文件并按 `raw_evidence_ref` 回查），关闭时回传 `full_items` 并写 `delta_fallback`。结构指纹只辅助判断变化、排序与发现重复导航，不得替代真实业务值检查、证明断言通过/已持久化/其他入口无异常，也不得跳过必测验证。无法完整观察时不得输出确定性通过结论；需要对真实页面状态作三方对照时，以独立页面的真实业务值为答案，不能只因原版与新版观察都没报异常就判无遗漏。
- **成本观测**：`python scripts/run_cost.py summarize --records <jsonl> --wall-ms <n> --out cost.json --csv cost.csv` 按 12 类活动记录输入/输出/推理/缓存 Token、费用、耗时、交互与业务动作计数，逐条校验 `measurement_kind`：`measured` 才写实测，`estimated` 必填来源单列，`unavailable` 必须为空且原因保留；不得用字符数填 Token。同 `record_id` 重复拒绝；`waiting_ms > duration_ms` 拒绝；总耗时以 `wall_ms` 为准，`activity_duration_sum_ms` 与并发/等待分开披露。每项指标另给 `measurement_completeness`（`complete`/`partial`/`estimated`/`unavailable`）与各计数 `counter_completeness`：只有全部记录实测才可算 `complete`；局部实测的合计不得冒充整体，且不得与估算直接相加。`run_cost.py derive --events <events.jsonl> --run-id <id>` 从正式台账派生新增执行、验证义务、有效缺陷、重试、线索等计数。单位缺陷成本/Tokens 仅在分子分母完整实测且分母 > 0 时计算，否则 `null` 并说明；无真实缺陷时不产生错误单缺陷成本。`valid_defects` 口径为去重产品缺陷，观测脚本不修改正式业务结果。
- **独立评测对照（阶段 5）**：`python scripts/eval_compare.py --old old.json --new new.json --samples sample-groups.csv --scoring scoring.json --out report.json --csv metrics.csv`。样本可按组提供 `defects[{defect_id, severity, affected_objects, affected_entries, verified_scope}]` 时计算 `retained=A∩B`、`added=B-A`、`lost=A-B` 与严重缺陷保留率、丢失缺陷待查清单；缺陷编号保留但受影响对象/入口/验证范围减少时记 `scope_reduced` 与 `defect_impact_scope` 并判退化（新版未提供影响范围字段按未保留计），不只看缺陷编号；`affected_objects/affected_entries/verified_scope` 全缺时 `impact_scope_retention_rate=null` 标不适用。补充指标含 `verified_obligations_per_business_action`（有证据的独立业务义务÷实际业务操作，用于一次操作多维验证，仅辅助诊断；缺 `business_actions` 给 `null` 不填 0）。缺缺陷清单/实际 Token/费用/耗时的指标标 `not_applicable` 或 `unavailable`，不得填 0 或估算冒充实测。盲测样本重复不扩大独立样本数；已知答案样本标盲测、答案接触、条件未冻结/不一致、盲测层级混用、样本不足或缺正常对照时结论固定 `not_proven`。误报上升即使处于 `false_positive_tolerance` 容差内也不自动判为不退化（记入 `minor_regressions` 并 `not_proven`），需人工复核；任一项旧版有效缺陷（尤其严重缺陷）丢失即判退化，不用其他新增数量抵消。旧版与新版补充指标各用自己的有效缺陷数作分子；报告另出 `quality`、`cost_comparison` 与 `admission`：准入与结论分离，只有质量不退化且实测成本下降才给出 `candidate`，质量退化一律 `rejected_quality`，质量提高但成本未降/未实测为 `separate_analysis`，容差内回归或指标互有升降为 `needs_review`，样本或成本数据不足为 `not_proven`；成本方向只比较 `measurement_kind=measured` 的字段，估算不用于宣布节省。单次运行结果不宣称整体能力提升，不以综合分掩盖单项退化。
- **增量结构校验**（受 `incremental_validation` 控制）：`python scripts/case_data.py validate <design.json> --cache <cache.json> --environment <env> --feature-flags <json>` 仅当输入内容、校验器版本、规则版本、契约版本与运行环境全部一致且缓存完整性校验通过时复用上次结构校验结果；任一变化、缓存被改动或无缓存即重新执行并写回。只复用结构校验，不复用尚未实际执行的业务结果、过期授权、已变化业务状态、缺原始证据的结论或需独立复核的新结论，也不替代真实业务执行、最终裁决与整体一致性交付。
- **能力审计与覆盖对照**：B0-01 能力消费链审计见 `docs/samples/20261226/砺衡-能力消费链审计.csv`（入口/消费方/接入状态）；方案任务完成度见 `docs/samples/20261226/砺衡-方案完成度对照.csv`；专项退化覆盖见 `docs/samples/20261226/砺衡-REG专项覆盖对照.csv`。
- **业务推理与风险假设**（见 `references/methodology.md`「风险假设驱动与业务推理」）：模型先理解变更目的/对象/内容/入口/生命周期/原有行为/异常风险/关联影响/真实判据/未知部分，再定测试；有效方向须含“业务对象＋操作＋条件＋可核对结果＋产生依据”，固定词表只作提醒、不当作已验证依赖；一次操作的多项验证义务各给预期/实际/证据/结果，未取证义务不得因其他项通过自动通过；异常追查方向按证据与信息价值选择，不因一个问题停止相关业务。
- **降本改造的验证边界**：以上机制均有正例/反例/边界本地验证，但真实业务环境的 Token 节省比例、时间节省比例与独立缺陷发现提升尚未通过独立盲测对照证明；无独立真实需求、实际 Token 数据或可用环境时，只能报告“机制已实施并通过本地验证，真实效果尚未通过独立对照证明”。
