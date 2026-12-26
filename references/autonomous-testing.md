# 自主测试能力（前置基线与五批改造）

本文件是五批改造与闭环六阶段的总入口，只规定目标、决策与按需读取；不新增独立事实源，不把流程文件当成果。

## 0. 目标与边界

- 目标：在用户给出的需求、环境与授权内，主动理解业务、持续选择下一步、实际执行并发现计划外问题，而不是只确认已生成用例通过。
- 边界：授权决定可做什么；探索不能无限扩范围，不能把理论上可能关联的低价值场景当必测项；知识只作候选，不替代本次已确认需求。不承诺“零漏测”：验收落在可观察、可复现的行为与证据上（见第 6 节）。
- 基线：改造前基线见 `docs/samples/20261225/baseline.md`；样本分组与盲测隔离见同目录 `sample-groups.csv`（机器可读列：sample_id/group/known_answer/layer/status/note）；冻结基线与评分口径见同目录 `baseline-freeze.json`、`eval-conditions.json`、`eval-scoring.json`。本轮落地记录见 `docs/砺衡-五批改造落地-v2.10.0-20261225.md` 与 `docs/砺衡-闭环六阶段落地-v2.11.0-20261225.md`。

## 每批必须执行的业务闭环

1. 首轮先从原文独立列出对象、条件、动作、禁止结果和下游，再看已有用例。针对实际入口寻找字段的写入者、读取者和相邻状态，用同一对象的具体数据设计一次读回和一个正常对照；模板和关键词不作覆盖证明。
2. 每批或中断后运行 `python scripts/task_pool.py --cases cases.json --ledger ledger --context current-context.json --exploration exploration.json --collection records-collection.jsonl`。使用当下核实的环境，不得复制旧上下文冒充现场。可加 `--rules rules.json`，按观察 ID 提供独立的 expected、basis，按需给 reference、expect_change。保留人工复核；自由文本先核对事实，不能凭字符串差异报缺陷。
3. 先核 needs_reconcile。approval_required 先区分权限不足与动作属性未分类，回查已授权范围，禁止改写冻结用例或重复索要已有授权。数据不足时先查已有隔离对象及等价性，再按已授权常规操作准备、读回并记录恢复条件；条件未满足先做独立项。review 不是已测或缺陷：对照原始记录，追查相邻入口或状态，登记去向并保留来源。
4. 发现可验证的新业务分支时按下文登记、重算批次，在阶段和预算允许下由专家实际操作，记录新的 BEGIN/FINISH 和证据，重跑待办。收尾先独立从原文和观察找反例，再核对结论。尚有未处理观察、未决写入、恢复待测或重要新方向时，不得用空队列声称充分完成。只读脚本不执行页面、不批准操作。

## 1. 业务认知层（第一批）

- 业务知识：读本文件后按需执行 `scripts/business_knowledge.py select --model docs/问卷星-业务域模型-v1.md --requirement "<需求>"`，只加载命中的业务域片段；非问卷星项目不加载，不得用旧知识覆盖本次需求。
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
