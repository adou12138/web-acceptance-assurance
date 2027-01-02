# 探索观察、下一步候选与真实执行

## 责任分层

专家负责理解规则、实际操作浏览器、选择下一步、复核证据内容及判断业务结果。本包工具提供观察候选、清单验证和派生视图，不自动浏览网站、不授予操作权限、不承诺零漏测。内部JSON是记录/交换格式，面向用户的数据结果使用UTF-8-sig、逗号分隔CSV；不生成TSV。工具层「用哪套 MCP、怎么连、句柄怎么用」统一按 `browser-connection.md`，本文件只讲探索循环与清单契约。

原设计源继续遵循 `case-data-contract.md`，正式执行事实继续使用 `execution-management.md` 的 `execution_ledger.py`，变更回归沿用 `change_impact.py`。探索清单是可修改的观察与计划工作稿，不代替冻结规格、attempt历史或缺陷台账；每次有效发现关联REQ/SCN/PATH/TC/RUN/EXP，缺引用时先补来源而非编造。纯结构检查不证明业务完整。

## 按需读取

- 不知道下一步、异常追查、保存/列表不一致 → `动态探索工作循环`、`异常后的下一步与事实核对`。
- 需求外入口、候选回灌与清单 → `候选展开、变体与回灌`、`探索清单工具`。
- 测量/质量属性/键盘/升级信号 → 对应条目；缺触发信号不默认整读。
- 观察桥接、浏览器观察器、移动端模拟 → 需要采集或解释现场差异时再读对应小节。
- 停止、无进展恢复、诚实出口 → `循环队列与停机口径`、`无验证进展恢复协议`、`诚实记录的出口`。
  - 常用入口：退出码只表示命令是否执行成功，停止看 `should_stop`，业务完成看未决义务与证据；无验证进展连续 2 次先核副作用，再换观察层/可行路径，仍无进展记 `BLOCKED` 待核实，不无限重试；`acknowledged_unexplored` 与 `falsify_action` 是诚实出口，必须写下一步与复核条件，缺失必测项仍影响结论。
## 动态探索工作循环

1. 从需求、初次观察、历史风险和导航/菜单可见的需求外同业务入口建立实际可见入口/页面/角色/状态清单（需求外入口按 runbook-gates §6 步骤 1 有界扫描，独立线索不伪造需求编号）。先登记用户目标与判据来源，未定义规则保持待确认。
2. 选择高影响、高未知及有异常线索的下一步；难探测（用户或现有控制不易发现）、暴露持续（跨会话/跨端留存）与控制未验证的风险同属优先候选，并落成具体探针与独立观测，排序口径见 `methodology.md`「业务风险与专项选择」。常规安全测试沿已授权范围推进。预算是批次与停止依据，不是充分性证明；必选未测仍影响最终结论。
3. 核对前置、数据、角色、写入与恢复边界后实际执行；每次动作后重新观察，不复用过期元素句柄；截图、网络、业务读回与具体断言关联。
4. 观察到新页面、弹窗、错误态或交互后立即补清单；异常扩查同类字段、共享组件、相邻状态与数据组合。不把盲猜地址或未经授权接口重放当自主性。
5. 已失败项列复现候选；写操作状态未知先核对副作用，不能因候选排序自动重放。中断按原执行台账恢复。
6. 每批核对剩余前沿、重复操作、阻塞与当前版本；需要继续则选下一项，停止则写预算/环境/风险依据及未测项。发现转为可复跑TC，并保留原EXP/RUN证据。

### 异常后的下一步与事实核对

- **知识信号驱动的问题驱动型追查（LH-KB-09）**：现场异常、依据不足或关系行 `knowledge_signals[]` 出现 `relation_type=conflicts_with` 时，把异常状态写入 `observed_states` 作 `--facts` 再跑一轮 `business_knowledge.py relations-from-kb`；按角色/终端/状态缩小范围并 `read` 回查来源原文。列出互斥解释、能推翻各自的观察与正常对照；`unknowns`/`verified_on_site=false` 只作待验证假设。查不到时换同义词或上位对象再查流程/原文；没有新增依据就保留待确认，不循环改写同一查询；新事实出现后允许重开。落点格式：`来源标识 → 原计划缺什么 → 增删/调整哪个步骤 → 如何区分 → 实际证据或待执行原因`。
- **先锁定再决定**：观察到异常后先锁定同一业务对象与操作前状态，保留首个差异；若有多个合理解释，选择最能区分它们且影响最小的真实动作，由宿主执行并记录结果后，再决定追查、换方向、保留未决或结束。不要求输出长篇推理或固定数量假设；已有正式尝试保留原 ID，不重复登记。
- **业务例子（保存后列表仍旧）**：先核对对象并重开详情；详情也为旧值，再查持久化表现；详情为新值而列表仍旧，则核对更新时限与入口差异。允许延迟加载且最终一致时不报错；规则未定时不自设时限。未确认写入结果前不重写；受影响批次中止不拖停其他独立任务。
- **沿用既有链路**：`observation_bridge → closed_loop → task_pool → 宿主操作 → execution_ledger → followup` 按各脚本实际输入输出对接，不假定互相自动喂数据；已有适配直接复用。每个新观察关联已有对象、任务标识与证据；已有正式尝试不得用 `collection_to_ledger` 重复生成；观察截断只补读相关区域；一个动作的多条业务断言分别留结果。
- **StepwiseExecutor/CLI 事实边界**：`stepwise next` 每次从 state 文件恢复任务快照，`next_step` 只按 `self.tasks` 重算许可，跨进程调用不会自动读取外部对象状态、前置条件或权限变化；CLI 也没有把新事实带入下一步的更新入口（跨进程核对：修改 state 内 `precondition.satisfied=false` 仍返回 `authorized/ready`，只有 `result_unknown` 等状态才触发 `permit_changed`；正常路径下外部事实变化对 `next` 不可见）。因此宿主必须在每个 `next` 步骤实际执行前自行核对最新对象、前置条件、权限与对象变化；发现变化立即暂停当前步骤、保留未执行项，走既有任务池/重新规划入口按新事实重排，不静默覆盖旧记录、不把快照当实时凭据。这只是逐步执行安全网，不得宣称实时中断已接通；默认关闭的批量优化不是必经路径。

### 执行阶段安全并发（LH-PARALLEL-01）

第二阶段等待独立业务动作（外部生成、异步任务、慢加载）时，可在**同一已授权批次**内推进无关已授权任务，不增加确认节点。单主控、多条受限执行线：宿主提供真实动作，脚本只做确定性冲突检查、派发与收回，不让通用程序猜业务语义。

- **入口**：`scripts/exploration_runner.py` 的 `execute_batch(batch, bindings, perform, *, capacity=1, on_result=None, evidence_root=None, timeout=None)`；实现位于 `scripts/parallel_execution.py`（`run_ready`）。`batch` 为 `build_batch_plan()` 生成的可执行批次（对象只取 `batches[0]`，不从 `blocked_with_recovery` 或 `bindings` 扩充范围），也可直接传当前批次条目 ID 列表。`execute_batch` 不得自动跨批次、跨阶段或在失败中重放写操作。
- **bindings（按真实条目 ID 的本轮临时信息，不改原用例/台账 schema）**：`authorized`（严格 bool，明确授权）、`side_effect`（`readonly`/`write`）、`isolation`（`true` 已确认独立上下文/存储/会话；`false` 或缺省=隔离未知）、`resources`（完整资源键集合，规范化 NFKC/去空白/大小写折叠后按集合交集判冲突，账号、会话、对象、租户共享配额、证据输出等任一共享单键都不得重叠）、`depends_on`（本批次依赖 ID）、`write_scope`（写操作必填；每项按 resource 同口径规范化后作为资源标识键，合并进占用、冲突与冻结集合；与 `resources` 共享同一冲突判定，写写同目标、写范围与读取资源交叉都不得重叠；含非法/空键含混杂在合法键中一律拒绝执行，不静默丢弃；主控仍须主动声明完整 `resources`）。缺授权、非法布尔、未知副作用、写作用域不明确一律不执行；授权明确的只读但隔离未知只能独占串行。重复 ID 在任何动作前拒绝；未知依赖、环、前置失败不执行后继。逐项结果带 `resources`、`write_scope` 与合并后的 `conflict_keys` 供追溯。
- **容量**：默认 `capacity=1` 串行。只在宿主确认具备多路隔离上下文（如独立 Chromium context/驱动，而非同一页面驱动）、授权额度与剩余预算允许时主动传入更大容量（取各上限中的小值），不要求用户指定。只有单页能力时保持串行。
- **perform / on_result 契约**：`perform(entry_id, binding, evidence_dir)` 是宿主可信回调，在工作线程内独立创建并销毁自己的 Playwright 驱动/浏览器上下文，禁止跨线程共享同步 Playwright 对象；返回 `{"status": "completed"|"failed", "item_id": entry_id, ...}`（`completed` 只表示动作真实完成、结果已知，不等价于验证通过；不写 verdict/PASS/FAIL 裁决）。异常、未知返回、超时不会自动重试或伪装成功；写入结果不明或出现 `side_effect_pending`/`result_unknown` 时冻结冲突资源并触发安全联锁停机。证据按条目分目录（`evidence_root/<条目ID>`，已存在拒绝复用/覆盖），结果必须携带等于当前条目 ID 的 `item_id`（缺 `item_id` 按 `rejected/identity_missing` 拒绝，绝不释放依赖后继；带 `entry_id` 时也必须一致），`evidence_id` 错配/重复覆盖会被拒绝。`on_result(record)` 只在主线程按真实完成顺序串行调用，负责按原票据/预算/台账规则处理证据；返回 `{"stop": true, "reason": "..."}` 可请求停派（在途排空后在途结果仍收回，未派发项记 `not_executed`）。主控不得从 worker 写共享台账、阶段状态或裁决。宿主动作自身必须设置有限超时；`timeout` 触发后只停派并冻结资源，仍等待已提交线程真实结束后才返回。
- **等待外部动作时**：保留原对象占用（资源键不释放），只推进无冲突的无关任务；回收后重新检查原对象状态，不靠固定等待或盲重放。新发现由主控在 `on_result` 中调整后续任务并发出停派信号；未收齐不收尾。不新增审批、比例门禁、固定分工或强制逐条填表。

最小可运行示例（宿主把 `perform` 换成真实浏览器动作；真实双隔离 Chromium + 双回环服务完整验收见 `tests/test_parallel_execution.py::test_real_two_chromium_contexts_overlap_causal_order_and_isolation`）：

```python
from pathlib import Path
from exploration_runner import execute_batch

def perform(item_id, binding, evidence_dir):
    out = Path(evidence_dir) / f"{item_id}.json"
    out.write_text('{"item_id": "%s"}' % item_id, encoding="utf-8")
    return {"status": "completed", "item_id": item_id, "evidence": [str(out)]}

plan = {"schema": "batch-plan/1", "batches": [["EXP-1", "EXP-2"]]}
bindings = {
    "EXP-1": {"authorized": True, "side_effect": "readonly", "isolation": True,
              "resources": ["account:alice", "tenant:acme", "evidence:run-1"], "depends_on": []},
    "EXP-2": {"authorized": True, "side_effect": "readonly", "isolation": True,
              "resources": ["account:bob", "tenant:acme2", "evidence:run-2"], "depends_on": []},
}
summary = execute_batch(plan, bindings, perform, capacity=2,
                        evidence_root="/tmp/lh-evidence",
                        on_result=lambda rec: print("主线程收回", rec["item_id"], rec["status"]))
```

范围与局限：仅承诺本地宿主可显式调用的受限并发与主流程接入；不宣称任意宿主自动并行、真实业务站已提速、现有任务会自动切换，或多会话共享写入安全。普通宿主没有并发能力仍按原串行批次执行。

### 断点接续与等待期推进（LH-USABILITY-01）

- **等待不等于停摆**：外部生成、异步任务、慢加载等待期间，先在同一已授权批次内推进无冲突的独立可做项（`parallel_execution.run_ready` / `exploration_runner.execute_batch`）；保留原对象占用与资源冻结，不重置预算、不释放未知写入占用的资源键。独立可做项先推进与受阻项核对并行不悖。
- **统一恢复视图（真实 CLI 入口）**：`scripts/execution_ledger.py resume <workspace/runs/轮次> <design.json> <context.json> [--summary <ledger-summary.json>] [--phase-state <phase-state.json>] [--delivery-manifest <final/delivery-manifest.json>]` 只从可信台账派生，不追加/改写事件、不清锁、不凭日志时间猜进程退出。输出明确区分 `active`（写锁进程仍存活且有未收尾尝试）、`unknown`（有 BEGIN 无 FINISH，写入/回执未知，禁止直接重放）、`executable`（`ready` 中可独立推进）、`blocked`（需先核对受阻依据与最新恢复证据）、`done`（PASS/FAIL/SKIPPED 既有终态不重复执行）、`pending_finalize`（已 FINISH 但摘要未写/过期、报告未生成或交付未登记）。`next_actions` 先列独立可做项，再列独立读回/恢复验证/收尾；重复查询结果稳定、事件数不变。真实任务摘要若落任务根而非 `runs/<轮次>/`，用 `--summary <任务根>/ledger-summary.json` 显式指定；库 API `execution_ledger.resume_view(...)` 仍保留。
- **未知写入先独立读回**：回执丢失时不得重发写请求；先用独立通道读回对象当前状态并存证，确认已生效则据回执为原尝试补 `FINISH`（`finish`），确认未生效且具备阻塞解除证据时才经 `blockage_recovery.new_linked_attempt` 新建带 `resumed_from` 的关联尝试（该动作当前仍是 Python API，无独立 CLI）。受阻恢复必须满足 `verify_recovery`（恢复证据晚于阻塞时间、副作用未决为 false、条件匹配），恢复只重排不等于通过（`auto_pass=false`）。
- **崩溃收尾不重放（真实 CLI 入口）**：最后一次 FINISH 后进程退出、摘要未写或过期时，运行 `python scripts/execution_ledger.py finalize <workspace/runs/轮次> <design.json> <context.json> [--summary-out <ledger-summary.json>] [--phase-state <phase-state.json>] [--delivery-manifest <final/delivery-manifest.json>]`；它只从事件重算并原子写摘要，事件数不变，摘要已一致时返回 `changed=false`/`already_finalized=true` 且不重写；不触碰报告、交付清单或阶段状态。报告生成后阶段登记前退出，由 `resume` 报 `delivery_unregistered`（或 `report_missing`），收尾走原 `phase_gate.complete` / 既有登记入口，不重复渲染或重签。库 API `execution_ledger.finalize_summary(...)` 仍保留。
- **集合转换只追加**：`collection_to_ledger.adapt(..., force=True)` 恢复时不再删除旧目录；已有合法台账只跳过已 FINISH 的记录、补写半途尝试，`replayed=0`、`already_converted_skipped` 披露跳过项；设计/上下文不兼容或目录损坏时拒绝覆盖。
- **并发重启恢复**：`execute_batch(..., resume_log=<路径>)` / `run_ready` 将终态与未决写入快照原子落盘。重启后复用原绑定签名、已完成/失败结果与冻结键；已完成项不重跑，unknown 写入不重放且保持冻结，原安全联锁（halt/stop_dispatch）优先；绑定变化标 `resume_binding_mismatch` 并停机，不借旧完成状态。预算仍由 `budget-consumption.json`/`loop-state.json` 累计，不因重启清零。

### 现场体验与过程区分（LH-USABILITY-01）

- **现场异常驱动反证与下一步**：出现与预期不符的现场现象时，先保留第一现场与操作前状态，列出可区分的解释，选择影响最小的真实观察或反证动作，再决定追查/换入口/保留未决/停止；每个异常都带具体下一步，不只抱怨现象。`exploration_state._next_actions` 会排序 `linked_fail`/`recheck`/`fail_candidates`，`exploration_runner review-strategy` 会给出 `anomaly_untraced` 信号，但现场异常仍需宿主手工登记证据并串联到下一动作，脚本不自动构造反证动作或驱动浏览器执行。
- **待处理线索自动带入**：观察/候选/待复核条目由既有桥接链进入待办与下一步输出（`observation_bridge → task_pool → execution_ledger → followup`）；`task_pool.resume_pool` 会把外部传入的 observations 归一为 `review:<id>` 通用待办，但不自动读取/喂入新观察，宿主仍需显式传入或经桥接落盘；未复核线索只作待办，不直接计缺陷。
- **脚本预置动作与模型临场发现分开报告**：报告/日志分别列「脚本按计划预置执行的动作」与「执行中模型根据观察新发现并追加的动作/线索」，避免把脚本固定流程算作探索能力，也避免把模型临场发现混成预置覆盖。

## 候选展开、变体与回灌（见 discovery-capabilities）

探索调度在"清单可执行项（ordered）"之外，还有两类机械候选生成端与一条回灌链，统一登记于 `discovery-capabilities.md`：

- `exploration_expand.py`：按方向全集机械展开方向×层候选（B6 汇流：已执行 ordered 全量保留），产出候选池；`coverage_closed` 仅当方向×层槽位全登记且无未覆盖格点时为真（重复层去重后计）。候选池按《候选消费契约 v1》候选区处置后，**授权内只读候选先走 amend 并登记同源探索项，再用相同 ID 核对 ready；单写 disposition 不能入批**；新增写入、扩权或范围外操作仍走 `request_amendment` 人工批准，不自动执行。
- `variant_leads.py`：从执行台账 FINISH 机械派生有界输入变体候选（三重上限、无判定字段、历史去重），**裁决确认后才入**下一轮。
- `gap_view.py --unregistered`：产出 `reentry_candidates` 回灌链（归因反查命中／计划外执行披露→候选），同样走候选区，不自动入清单。

## 探索清单工具

`scripts/exploration_state.py` 标准库实现，测试为 `tests/test_exploration_state.py`。API 为 `summarize(data, seen_fingerprints=None)`、`history_fingerprints(reports)` 和 `export_csv(data, output, seen_fingerprints=None)`；CLI：

```bash
python scripts/exploration_state.py <本轮exploration.json> --output <新的检查视图.csv> \
  [--history-report <历史摘要.json> ...]
```

`items[].fingerprint` 是可选的稳定页面状态 ID；根级 `fingerprint_status` 可取 `collected_embedded`/`collected_external`/`not_collected`，可选 `fingerprint_history` 是显式指纹字符串数组。历史指纹只用于 `gate.next_actions.ordered` 的同风险新颖度排序和 `frontier` 披露，**不会把条目标成已执行、已覆盖或已裁定，也不会从 ready 集合删除**。未提供历史时不虚构“已见”；未采集攻击面时不得生成空状态指纹，gate 会明确提示 frontier 为空不代表没有新状态。`exploration_runner.py` 的 plan 与 loop 均接受可重复的 `--history-report <显式历史摘要/gate/指纹 JSON>`，与根级历史合并；只读取显式路径，不自动扫描目录。批次执行器消费 ordered 顺序，但校验其 ID 集合与完整 ready 集合一致，禁止借排序裁剪单元。

使用绝对路径或以专家包根为当前目录；输出父目录必须存在，拒绝覆盖。退出码0仅表示校验/导出完成，2表示数据或工具错误，不是网站质量门禁。

摘要另含`gate`执行门禁：`ready_pending`为仍可执行的NOT_RUN项数，`ready_high_risk`其中高风险数，`missing_views`为界面样式、交互易用性、基础无障碍、功能、性能中**没有 PASS/FAIL 实测记录**的视角，`failed_items`为状态为 FAIL 的条目，`verdict_ceiling`为当前允许的最高技术结论。`ready_pending>0`、有视角无实测记录或**覆盖过薄**（同一视角的 `(page_url, state)` 单元少于 2 个）、清单中没有任何已记录控件遍历条目（`traversal_recorded`为假，ID 前缀 `EXP-TRAV-` 且状态非 NOT_RUN）、`failed_items`非空或必选质量属性未闭合时上限为“待核实”，报告不得写“通过”；存在 FAIL 时须按缺陷必选性与闭环状态判为“不通过”或“待核实”。`traversal_pending`单列仍为 NOT_RUN 的遍历条目数。`views`保留全部记录，`executed_views`只含 PASS/FAIL，`skipped_views`只含 BLOCKED/SKIPPED——后两者**不计覆盖**，但须留痕并写明缺口。门禁只约束结论上限，不代替缺陷、断言与证据判定。探索门禁不掌握缺陷闭环信息，对 FAIL 条目只机械压到「待核实」；是否判「不通过」由裁决阶段按缺陷必选性、证据与闭环状态独立判定，不得因结论停在「待核实」就默认未闭环的 FAIL 可以放行。需要分清两层：机械「不通过」来自台账中未闭环的 FAIL 用例；探索清单的 FAIL 属观察候选，须先落成台账里的缺陷/用例条目并经闭环核对，才进入「不通过」判定，探索门禁本身不代判缺陷是否成立。

### 必选质量属性逐类裁定（`attribute_rulings`）

安全、兼容、文案、**界面样式、交互易用性、基础无障碍**六类**不能靠"本次没提"默认不需要**。清单根对象用可选 `attribute_rulings` 逐类给出裁定，否则 `gate.mandatory_attributes` 记为 `undeclared`、上限压到"待核实"：

```json
"attribute_rulings": {
  "security": {"state": "not_applicable", "reason": "本次仅改列表文案，无权限/会话变更"},
  "compatibility": {"state": "applicable", "reason": "需求承诺 Chrome/Firefox 双内核"},
  "content": {"state": "applicable", "reason": "新增错误提示与按钮文案"},
  "visual": {"state": "applicable", "reason": "新增弹层与表格列"},
  "usability": {"state": "applicable", "reason": "新增批量操作入口"},
  "accessibility": {"state": "applicable", "reason": "新增自定义下拉与快捷键"}
}
```

界面/易用/无障碍纳入必选的理由：这三类最容易被一张首页截图"顺带通过"，而用户实际投诉最多的正是文案错误、布局遮挡、按钮太小、提示误导。判 `applicable` 就要有同属性 PASS 实测记录，判 `not_applicable` 要写清为什么（例如"本批次为纯接口验证，无页面渲染"）。

- `state`：`applicable`（必须有同属性 PASS 实测记录才算闭合）/ `not_applicable`（必须写理由）/ `blocked`（写明缺什么环境或角色）。
- 判为 `applicable` 但只有 NOT_RUN/BLOCKED，或根本没写裁定，都进入"必选质量属性未闭合"，不得由功能视角的一条 PASS 抵消。
- 文案类检查面（术语、单位、未渲染变量、错误定位与恢复指引）见 `references/visual-usability.md`；兼容须记录真实内核/设备，视口模拟不得冒充。

**视角覆盖按页面×状态单元计**（`executed_cells`）：同一页面同一状态下的一条 PASS 不能清空整个视角——曾出现 7 条同页同状态的记录各带一个属性，就把界面样式/易用性/无障碍全部点亮，等于"截一张首页图 = UI 已测"。每个必查视角至少 2 个不同 `(page_url, state)` 单元；确属单页单状态的小任务，用根对象可选 `view_scope` 显式缩小下限并写理由：

```json
"view_scope": {"界面样式": {"cells": 1, "reason": "本需求仅一个弹窗，无其他页面"}}
```

`cells` 取 1~2 的整数；不写则默认 2。

根对象严格含`schema_version: "1.0"`、`context`及`items`。context严格含非空`target_url/application_version/environment`，无其他字段。每份清单严格同源：`page_url` 必须与 `target_url` 同协议、主机和有效端口。被测对象分布在不同域时**不得合成单份跨域清单**——视角覆盖按 (page_url, state) 单元统计，跨域同池会让一域的记录补齐另一域的缺口（"每域各自达标"变"跨域合计达标"），构成放水旁路（v1.47.2 实测证实后于 v1.47.3 回退该设计）。正确做法：每域各出一份同源清单，用 `phase_gate.py` 的 `--exploration`（可重复）一次登记多份 gate，合并取最严 ceiling、缺口合并、任一份缺控件遍历即整体缺。每个item必填：

| 字段 | 约束 |
|---|---|
| id | 清单内唯一稳定ID，字符集为字母数字及`_.:-`，首字符字母数字 |
| requirement_ids | 非空且无重复ID数组；只校验格式，不加载外部REQ目录验证存在性 |
| page_url | 无凭据的绝对http/https，与target_url同协议、主机和有效端口（严格同源；跨域见上文多份清单路径） |
| role / viewport / state / action | 非空字符串，写真实角色、视口、状态及拟做/已做动作 |
| risk | high / medium / low；具体风险依据记录在场景/manifest |
| status | NOT_RUN / PASS / FAIL / BLOCKED / SKIPPED |
| observation | 字符串，PASS/FAIL必须非空，写实际观察不写臆测 |
| evidence_paths | 无重复绝对本地证据文件数组；PASS/FAIL至少一项，重新读文件计算当前SHA-256 |
| blocked_reason | 字符串；BLOCKED/SKIPPED必须非空，NOT_RUN有阻塞原因也不进入ready |
| side_effect_pending | 严格布尔，待核对副作用时为true，不推荐直接执行 |
| attributes | 非空无重复属性：functional/visual/usability/accessibility/performance/security/reliability/compatibility/content（data/recovery 归并 reliability；usability 与 content 为探索域特有） |
| case_id | 可选声明式 TC 引用；脚本只校验形状，存在性与必选性由专家按设计源/执行计划核对 |

文件权限和路径受平台规则约束；不能用链接、空文件名或随便一个有哈希的文件代替内容证据。API输出原始清单记录和证据当前指纹；没有冻结旧摘要就不能宣称检测历史篡改。

## 控件遍历条目（EXP-TRAV-）

`control_traversal.py` 对账时，缺少非空 `action` 的记录进入 `invalid_observations`（`action_missing` 缺口），不创建 observed 条目、不计入 `coverage_rate`，也不凭空 effect 生成 no-effect 线索。`--evidence-root <目录>` 可选：提供后相对路径相对 root 解析且必须是真实文件，缺失进入 `evidence_missing` 缺口；不提供时旧 CLI 不因相对路径失败，路径只列入 `evidence_unverified`，不得声称文件已核实。攻击面来源的清单另保留 `coverage_rate=已有效触碰/已列出控件`、`coverage_scope=listed_controls_only`；截断或缺少总量分别出 `truncated_inventory`/`unknown_inventory_total`，`full_inventory_coverage_rate` 仅在显式提供可信 `controls_total` 时可算。旧 `--inventory` 无采集元数据时为 `unspecified`，不追溯新增完整性缺口。

控件遍历是对本次需求触达的每个页面/弹窗做一次系统性控件清点（输入项、按钮、开关、链接、下拉），逐个记录可交互性与当前态，ID 使用 `EXP-TRAV-` 前缀以便门禁识别。属性用 `functional+visual+usability` 组合（遍历同时服务功能可用性、界面样式与交互易用性三个视角）。每个产出技术结论的批次，清单中必须至少有一条已记录（非 NOT_RUN）的遍历条目：没有时 `gate.traversal_recorded` 为假，`verdict_ceiling` 上限为待核实；仍为 NOT_RUN 的遍历条目数单列在 `gate.traversal_pending`。确无控件可遍历（如纯接口批次）时写一条 SKIPPED 遍历条目并给出原因，不静默缺席。遍历条目是观察记录，不替代逐控件断言用例，也不把“清点过”当作“测过”。

## 必逛清单（must_visit，根级可选）

防"只逛边角料（帮助页/设置页）、核心下单支付登录没碰"的兜底。根对象可选 `must_visit` 数组，每条 `{page_url, reason, state?}`：page_url 与 target_url 严格同源（跨域每域各出一份清单并各自登记），reason 写明为什么必逛，state 可选（限定"哪个状态下的核心页"）。

对账口径：该 `page_url[+state]` 出现过 **PASS/FAIL** 记录才算走查过——SKIPPED/BLOCKED/NOT_RUN 不计（"登记了没去"与"去了没测"都必须显式存在）。**省略 state 不等于任意状态走过即可**：它声明该页全部核心状态都要走到，因此要求该页出现 PASS/FAIL 的**不同状态数 ≥ 2**；只有单一状态的页面请显式写 `state` 走精确对账。这条规则挡的是"核心弹窗/失败态从未被碰、一条首页轻量 PASS 就清空整页义务"。未走查项进入 `gate.must_visit.unmet`，`verdict_ceiling` 压"待核实"；`phase_gate._exploration_check_one` 将其并入 gaps（自报 ceiling=通过 会被缺口从严压回）。修订清单放弃某条必逛须改 reason 留痕，不得删条目洗掉缺口。

必逛清单是**下限保证而非覆盖证明**：逛到核心页 ≠ 核心页已测，逐页断言仍由正式用例与探索条目承担。机器对账结果中的 `min_states_for_unqualified` 是“未限定 state 时要求的最少不同状态数”（当前为 2），不是新增的探索预算或剪枝开关。

## 键盘遍历条目（EXP-KBD-）

量化仪器测不出「键盘走不通」与「焦点不可见」——这两类只能靠真的按 Tab。schema 1.1 清单要求至少一条 `EXP-KBD-` 条目（状态非 NOT_RUN），记录 Tab 顺序、焦点是否可见、有无焦点陷阱；缺失时 `gate.keyboard_recorded` 为假、上限压待核实。纯接口批次在 `attribute_rulings` 裁 `accessibility=not_applicable` 后可省略。schema 1.0 清单只披露、不压档（兼容旧批次）。

## 测量证据（schema 1.1）

视觉、无障碍的 PASS 不能只挂截图：截图既证明不了「测过」，也证明不了「没测到信号」——「没升级」可能只是「没看」。schema 1.1 清单要求这两类属性的 PASS 至少挂一份结构化测量产物（`ui_measure.js` 记录或 `ui_metrics.py` 判定，JSON 内含 `kind` / `viewport_width_px` / `scroll_width_px` 之一）；不足时 `gate.measurement_gaps` 列出条目 ID，上限压待核实。

测不了的仍走既有诚实出口：背景为图片/渐变记 `not_evaluable` 转人工视觉通道，环境跑不了仪器记 BLOCKED 带理由——两者都不要求伪造测量 JSON。schema 1.0 清单只披露，不追溯压档。

## 升级信号抽样复测（EXP-SIG-）

主体五视角走查在命中六类信号（键盘走不通、对比度不足、焦点不可见、CLS 异常、首响 ≥2000ms、断点溢出）时升级 figma 页面侧链路；需求明确要求 UI 质量属性且主体判断只有该专项能补缺失证据时，也可由主体评估后进入页面侧（见 runbook-gates.md §3–§4，保留完整维度与 notRun，不写还原度）。问题在「一个都没命中」与「压根没看」在产物上完全一样：走得越粗，信号越不会出现，于是越不需要细看——不升级成了自我实现的结论，「检查后无需升级」与「没检查」无法区分。

schema 1.1 给「没有升级」加一个机械前提：本批次只要有界面/易用/无障碍条目（即存在页面×状态单元），就必须对抽样单元各留一条 `EXP-SIG-` 条目，除非**该单元自己**有 figma 回写。抽样由脚本定：按 `sha256(站点 + 版本 + 页面|状态)` 排序取前 2 个（不足 2 个则全取）——同一版本内恒定、主体挑不掉好测的单元，版本一变就换样本，避免每轮都复测同一页。抽样池只排除 `EXP-SIG-` 条目（它们计入所在单元的覆盖，但**不建池**——否则另编两个页面写两条复测就能挤掉真样本；指向池外单元的单列 `orphan_probed` 披露）；`EXP-TRAV-`（控件遍历）与 `EXP-KBD-`（键盘遍历）**仍在池内**：它们记的是控件清单，不是六类信号结论，替代不了信号复测；若把它们排除，把页面条目改名成 `EXP-TRAV-` 就能让池为空，等于开一条免测捷径。

复测条目的要求：状态 PASS/FAIL、带证据、**必须写 `falsify_action`**（说明什么动作会让信号出现）、属性含 visual/usability/accessibility 之一（纯 functional 条目不算看过界面），`observation` 写明六类信号逐条结论（键盘/对比度/焦点可见/CLS/首响/断点）。抽样单元未被覆盖时 `gate.signal_probe.missing` 列出缺口，上限压待核实；`reason=no_page_units`（`required=false`）是唯一整体免测，只发生在清单没有界面/易用/无障碍条目时。`gate.signal_probe` 另出 `sampled/covered/deep_covered/probed_covered/pool_exhausted/orphan_probed/coverage_note`。

覆盖判定是**逐单元**的，不是全批次开关：某页有以 `source=figma-ui-parity:7` 开头的 PASS/FAIL 回写条目（原六类信号升级的完整回写契约形态；字样出现在句中任意位置不算），该页免复测；其它页照常抽。需求级局部 UI 证据、API 证据以及 `source=figma-ui-parity:partial:...` 等非深查标记不算升级，不得豁免抽样复测。这样「在最容易的一页升级一次」洗不掉整批义务——之前全局免测正是这条门禁最大的绕过口。抽样是**下限保证而非全站覆盖率**：50 页抽 2 页只能说这 2 页细看过；若 `pool_exhausted` 为真（盘点单元 ≤ 抽样量），缺口在**盘点**而不是抽样，`coverage_note` 会点名，报告不得写成「全站无信号」。

schema 1.0 清单只披露（`enforced=false`），不追溯压档。下游 `phase_gate._exploration_check_one` 把 `measurement_gaps`、1.1 的 `keyboard_recorded=false`（`accessibility=not_applicable` 除外）与 `signal_probe.missing` 三项并入 gaps——**自报 `verdict_ceiling=通过` 压不住这些缺口**，按缺口从严回到待核实；摘要既没有 `input_schema_version` 标记又自报通过时，另出 `exploration_summary_incomplete` 警告（只披露不压档）：三项 1.1 规则是否被应用过无从核对，这种情况下的「门禁通过」属于自报，报告首屏须如实标注。

摘要含`planned/counts/ready/reproduction_candidates/needs_reconcile/views/executed_views/skipped_views/items/scope/gate`。ready仅为NOT_RUN、无阻塞且无待核对副作用的项，按风险再ID排序。FAIL列复现候选；所有有副作用待核对项单独列出。排序不基于完整站点知识，不是自动规划引擎，新增观察及风险仍由专家更新。

`gate.next_actions` 是把上述排序落成可执行的换路视图：`ordered`（可执行项，按风险→异常跟进→ID 排序——与 FAIL 条目同 case_id 的待执行项标记 `linked_fail` 并排前，把"发现异常后补测能区分解释的取值"提到普通待执行之前）、`recheck`（BLOCKED 条目及其复查条件）、`next_focus`（清单首项，执行遇阻时的显式切换目标）、`fail_candidates`。某条链路受阻（等待审核、环境不可达）时按 `next_focus` 切换，而不是空等或就地收尾；清单只呈现排序与依据，选择仍由专家负责并在台账留痕。

CSV派生“界面样式”“交互易用性”“基础无障碍”“功能”“性能”视角，一条记录可属于多个视角，planned与总量按唯一id去重。CSV采用标准引号转义，疑似公式单元格加前导单引号避免表格应用执行，原始JSON不改。此视图不自动生成BUG严重度、UX评分或AC满足率；业务判断仍用实际断言与证据。正式执行结果不要直接从可编辑清单反向覆盖events.jsonl。

## 动作级观察采集（OBS-ACT-，路径 B 的采集记录）

关键交互（提交、删除、审批、登录、支付等写操作与状态迁移）前后，产出**动作级观察采集记录**（JSONL，`id` 用 `OBS-ACT-` 前缀），走路径 B：`scan-collection` 校验 → 裁决阶段回链 `EXP/TC/RUN` → `finding-triage` 裁定。它与路径 A（观察器 JSON → `observation_bridge` → NOT_RUN 草稿）是**两条正交数据流**：OBS-ACT- 记录不喂给 `observation_bridge`，桥接也不代 OBS 落账。

每条记录必须包含：`id`、`collection_state`、`tc_ref`、`action_id`、动作类型与目标引用、动作前后 `page_url`/客户端状态/角色（`before`/`after`）、动作相关的 console 增量 / page error / unhandled rejection、动作相关网络请求摘要与失败请求（`observed.network`）、动作后的 DOM/可见文本/截图证据路径（`evidence_paths`）。

- **`lead`（只含 `suspicion`/`basis`/`where` 三键）**进入候选复核；**`blind_spot`**（数组）进入限制披露——如导航前未能安装观察钩子时，如实写明"初始加载异常未采集"，不得声称覆盖。
- **触发方式声明（v1.56 S5）**：执行记录可带 `driver ∈ {ui_user_path, page_internal_fn, replay_or_stub}`。自动化驱动但走 UI 路径的记 `ui_user_path`，**可以**计通过；`page_internal_fn`（直调页面内部函数，如 sarLoad()）/`replay_or_stub`（重放或桩补全页面行为）不是用户可达路径，其观察**不得计 PASS**——落账时强制：这两类 + PASS 必须附非空 `driver_justified`（为何该观察可作通过证据），否则拒绝；门禁侧对绕径记录出披露 notice。
- `observed.network[].status:500` 这类取值是**可观测事实**，不是裁决字段；但 `severity`/`verdict`/`conclusion`/`classification`/`root_cause` 等裁决字段**不得出现在记录的任何嵌套层**（含 `observed`/`lead` 的值内部）——`scan_collection_records` **迭代遍历完整子树**（`judgement_key_nested`；不做深度截断，对象身份去重只防循环引用；12 层深嵌套与循环引用用例已锁定），只扫顶层绕不过去（测试 `test_nested_severity_in_observed_is_rejected` 锁定）。
- `collected` 状态必须有非空 `evidence_paths`（`no_evidence` 违规）；DOM/截图路径与 `observed.dom/screenshot` 重复是允许的，但 `evidence_paths` 仍须显式列出（校验器读这一项）。`observation_to_lead.py` 新增可选 `--action-type`、`--target-ref`、`--before`、`--after`；CLI 的后两者为 JSON **对象字符串**（`convert` 也接受字典），可含 `page_url`/`role`/`client_state`，转换器不额外校验其内部键。四者缺失任一仍保留已采集事实与候选，但 `collection_state=partial`（`scan-collection` 不接受 `incomplete`），并在 `missing_fields` 与 `blind_spot` 披露；补齐后才可为 `collected`。旧调用不传这些参数不会被拒绝，但产物不再冒充完整动作链。`collection_notice` 固定说明空结果仅代表本动作窗口已返回事实，不等于无异常或全页面覆盖。
- 「网络失败→是否缺陷」不在采集层判定，交裁决阶段；预期校验失败（4xx 表单校验、取消请求、轮询）保留为观察，不自动升级为缺陷；5xx/未捕获异常可作高优先级候选，仍需裁决核 `observed_*`。
- **异步查询/操作（LH-OBJECTIVE-01 二轮）**：采集记录可在 `observed.async_trace` 记录轨迹；页面等待用 `scripts/async_query_wait.js` 的 `AsyncQueryWait.runOnce({trigger, read, operationId, timeoutMs})`——只调用一次 `trigger`（禁重复写），用 `requestAnimationFrame` 检查同 `operation_id` 终态与截止时间（禁固定睡眠）。轨迹 `async_trace` 至少含 `operation_id`、`wait.method=condition_wait`、`wait.timeout_ms`、`wait.elapsed_ms`、`write`/`attempts`、`events[]`（`request_started`/`response`/`ui`/`action`，带 `operation_id`、`status`、`result`、`at_ms`）与 `ui.displayed_result`；`python scripts/async_query.py --input trace.json` 确定性判读：等待中旧结果→`pending_wait`（不判失败），超时无终态→`pending_verification`（待核实），终态失败→`failed`，终态成功且页面与同操作结果一致→`settled_success`/`settled_no_change`，乱序旧响应晚到但页面保持终态→`out_of_order` 忽略，旧结果覆盖终态→`failed`；固定睡眠/重复写→`invalid`。`scan-collection` 对固定睡眠/重复写阻断，超时只出 notice；缺陷条目带 `async_trace` 未到终态不得按缺陷交付。
- **规则-读回裁决**：明确适用规则与同范围独立读回矛盾交 `observation_review.py rule-readback`/`adjudicate_rule_readback`；规则须 `applicable=true`、有原文/来源/预期且无歧义/冲突，读回须 `independent=true`、scope 同对象/字段/版本且有 evidence。满足才 `confirmed_conflict`；歧义、证据不足、范围/独立性不足、规则或读回冲突返回 `pending_counter_evidence` 与 `counter_evidence` 反证动作，不盲升；缺陷条目带 `rule_readback` 未证实升级被 `phase_gate` 拒签。
- 动作前安装观察钩子（复用 `skills/figma-ui-parity/scripts/node/run_journeys.cjs` 的 `page.addInitScript` 前置注入），避免把交互前的异常计入动作后观察；无法前置安装时记 `blind_spot`。
- 观察钩子采集带**增量游标**（`__vpObs.lastRead`，`collect` 返回 `sinceLastRead`/`cursor`）：台账与 OBS-ACT- 记录只对 `sinceLastRead` 入账，重复采集同一事件不重复计数——游标随页面生命周期归零，跨页应逐动作采集而非跨页累积（spike 001 实证，本地方案留存，不入库）。
- **旧产物只有累计 findings（无 `windowFindings` 字段）且有 finding 可归属时**，转换（`observation_to_lead.py`）在记录 `blind_spot` 披露「窗口归属待核对」——回退累计视图不静默当作本窗口新增（受控试点 2026-11-30 实测缺口后修复）。

**动作窗口与不重计入账的验收方式**（S3 口径，可核验而非全自动化）：

1. **窗口边界**用三组事件核对：窗口**前**（导航/首屏加载期异常应在 `blind_spot` 或首窗记录中）、窗口**内**（本次动作产生的 console/network 增量必须完整）、窗口**后**（动作结束后的残留事件不得计入本窗口）——三组各取一条有据可查的实例，而非只看"有无输出"。
2. **重复读取归零**：同一动作窗口连续 `collect` 两次，第二次 `sinceLastRead` 必须为 0（smoke 断言 `test`...`sinceLastRead` 已锁定此机制）。
3. **消费端不重复入账**：`sinceLastRead=0` 只证明"读取侧增量归零"，**不等于**"台账/OBS-ACT- 未重复入账"——验收还须直接检查**消费端产物**：同一 `action_id` 在台账 events / OBS-ACT- JSONL 中只应出现一次，同一事件不因多次 collect 而在台账中被记多条。消费端排查以产物（台账/JSONL）为准，不以"脚本说已去重"为准。

## 观察结果桥接

`scripts/observation_bridge.py` 把观察器JSON中的候选映射为可校验的待复核条目，测试为 `tests/test_observation_bridge.py`。CLI：

```bash
python scripts/observation_bridge.py <观察.json> --target-url <同源URL> --application-version <版本> \
  --environment <环境> --requirement <REQ> --output <新的清单草稿.json> \
  [--attack-surface <独立攻击面.json>] [--history-report <历史摘要.json> ...] [--no-auto-history]
```

观察结果内嵌 `attackSurface` 或显式提供 `--attack-surface` 时，桥接用 `state_fingerprint.fingerprint()` 派生条目指纹；`status=not-collected` 不生成假的空状态指纹。默认还会读取输出目录内结构可确认的既有探索摘要/gate JSON，汇总历史指纹；非探索 JSON 会列入 `history_skipped`，不会被猜作历史。可用 `--no-auto-history` 关闭自动发现，显式 `--history-report` 始终追加。

攻击面完整性读取观察器真实的顶层 `coverage.totalNodes/scannedNodes/truncated`，并兼容独立攻击面内的 `coverage`/`scan`、`totalElements`/`scannedElements`。`truncated=true` 或扫描量小于总量时，桥接追加 `OBS-inventory-completeness` NOT_RUN 项（计数在 `action` 与 `observation.inventory_completeness` JSON 中），gate 输出 `inventory_completeness`、`inventory_gaps=truncated_inventory`、`inventory_coverage_complete=false` 与 disclosure；缺任一波及总量/扫描量的字段为 `unknown_inventory_total`，不得标 complete。`fingerprint_status` 仍只表示指纹来源，不是完整性位；缺口项不带指纹。这里的 totalNodes 是 **DOM 节点数而非控件总数**，`controls_total` 未提供时不得计算全控件覆盖率，也不修复或宣称修复 DOM 采集边界。

增量输出（`delta_observation`）同时给出 `new_item_ids`/`repeated_item_ids`/`changed_item_ids`/`unchanged_item_ids` 与 `missing_item_ids`/`uncompared_missing_ids`。内容摘要按业务字段与 finding 证据计算，排除原始文件路径；同 ID 文案、可见性、禁用、业务值变化会进入 `changed_item_ids`，须回看 `raw_evidence_ref`。角色、视口、页面入口或应用版本不同不沿旧基线算增量；`missing_item_ids` 仅在前后清单都为 `complete` 且当前清单有条目上下文时成立，截断或当前零条目时只列 `uncompared_missing_ids`，不把不完整清单或无法确认上下文的缺失当删除。


映射按finding code固定属性与风险：`unnamed-control`为无障碍+易用性高风险；`horizontal-overflow`、`missing-body`、`blank-content`、`occluded-control`为高风险；`text-clipping`、`broken-image`、`image-aspect-distortion`、`placeholder-link`为中风险。所有条目状态为NOT_RUN，finding/性能条目的观察为空、证据指向观察文件绝对路径，必须由专家复核后回填；`OBS-inventory-completeness` 仅在采集不完整/未知时出现，其 observation 是机器可读缺口元数据，不是执行结论。

未映射的code直接报错而不是丢弃；观察状态为blocked或page.url与target-url不同源时拒绝生成；生成后先调用`exploration_state.summarize`自检字段、同源与门禁，通过后才独占新建文件。桥接只减少手工转写，不代表候选已证实，也不自动执行或重放。

页面声明为受控夹具（`page.fixture.declared`为真）时，所有条目（含`OBS-performance`）的`action`前置统一标记，提示其中的异常可能是预埋项、不得直接作为产品缺陷上报或计入缺陷率；标记不改变状态与风险等级，也不把条目从清单里剔除，避免用一句声明替代实际判断。`page.fixture`结构非法时报错退出，不猜默认值。

观察结果带已实测性能数据时，另生成一条`performance`属性的汇总复核条目`OBS-performance`：动作里写明已采族与仍未覆盖的族，仍有未采族时风险为中、全部覆盖时为低。性能状态为未请求或不可用时不生成该条目，宁可让门禁继续报性能视角缺失，也不伪造覆盖。宿主追踪或审计产物用`--performance-evidence`多次追加，必须是绝对存在的本地文件，登记为该条目证据链。

## 只读浏览器观察器

`scripts/browser_observer.js` 为返回API的IIFE；Node中可`require`后调用纯逻辑`evaluateFacts(facts, options)`；真实浏览器内调用`collect(options)`。测试见 `tests/test_browser_observer.js`。平台支持文件脚本时读取该文件为表达式，再对返回API调用collect；具体传参以当次浏览器工具schema为准。不支持直接把API函数对象作为JSON结果，必须调用collect后返回可序列化结果。平台仅运行脚本文本而不调用返回API时，结果不是一次采集。

可选局部现场观察接口：同一文件另提供`snapshotLocalField(options)`（只读显式局部范围快照：选择控件布尔/计数、可见规则提示文本、显式读回区域字段；不读输入值/密码/控件原文，不点击、不注入业务逻辑）与`observeLocalField(options)`（按`before`/`after`/`settledAfter`稳定快照、同对象标识与宿主显式声明/实测复跑计数输出`local-field-observations/1`的`fieldObservations`；缺失、不稳定、对象不一致或复跑计数不完整保留`uncertainty`待核实）。默认`collect(options)`未传这些选项时不改变输出与开销。触发方式与`observation_to_lead.py --observer`消费示例见`phase-workflow.md`“现场字段信号（S3）”段落。

options可含`expectedOrigin`（精确http/https origin，不能含路径、查询或凭据）、`collectPerformance`（严格布尔）、`maxElements`（1..20000，默认5000）。同源不保证同页面，必须由专家继续核对实际目标路径、状态和角色；URL输出移除查询/片段及凭据，不能据净化路径判断业务实体一致。平台拒绝读取路径时停止该通道，说明阻塞，不换路径或内联复制绕过拒绝。

输出`status`为`observed/incomplete/blocked`，不是PASS。扫描截断为incomplete，错origin为blocked；`findings`均为candidate且needsReview，`confirmedBugs`为空。有限规则涉及横溢出、文本裁切（含祖先容器裁切、后代持文本的常见结构）、图片已完成但零自然宽、交互控件缺可辨名称、控件中心点被其他元素接收、object-fit为fill且比例明显失真的图片、占位链接，以及文档未声明`width=device-width`的viewport元信息。裁切在多层嵌套时只报最内层，`viaDescendant`标明由后代文本触发；`ellipsis`、遮挡与viewport类候选附`needsReviewReason`提示可能合法或误报；viewport检查只按文档声明判断，不代表真机缩放后的实际观感。合法省略、滚动容器、透明浮层和故意隐藏仍可能产生误报。索引仅对应本次事实数组次序，非稳定选择器；回到实时快照或实际页面定位。

观察器不读取表单value，不输出正文、控件名称和href原文；为了布尔判断会在页面内读文本及相关属性。标题与净化后的URL路径仍可能含敏感信息，导出前人工核对脱敏。不会导航、点击、修改DOM或存储、发送网络请求，不代表动态安全证明。遮挡只抽样控件中心点，iframe、Shadow DOM、完整辅助树与布局位移不在有限采集范围。

`page.fixture`用于区分受控夹具与真实待测站：`declared`为真表示页面自身声明为非生产样例、演练站或夹具，`declaredBy`给出命中位置（`attribute`、`meta`、`title`、`body`），`keywords`列出命中的自述词。强信号包括“受控”“夹具”“预埋”“非生产”，以及显式的`data-acceptance-fixture="true"`或`meta[name=acceptance-fixture][content=true]`；只命中“样例、示例、演示、测试站”这类弱词时`declared`仍为假，仅记录关键词交人工判断，避免把正常页面的文案当成声明。声明为真时`limitations`追加一条：页面内异常可能是预埋项，不得直接作为产品缺陷上报或计入缺陷率。判定依据是页面自述而非内容核实，生产站误写这类自述同样会命中，没写自述的夹具也不会被识别，两种情况都需人工确认用途。受控夹具用于校验采集链路时，结论只能写成“按要求检出预埋项”，不能写成“发现产品缺陷”。

性能摘要只读取当前Performance API已有的缓冲，按族给出`coverage`：`navigation`（导航时序）、`resources`（资源数量与体积）、`loading`（FCP）、`contentful`（LCP）可能为available/partial/missing，`interaction`（INP）与`layout`（CLS）固定为not-collected，`notCollected`列出cls/inp/longtask。导航与资源齐全时`status`仍为`partial`，不得读成性能已测或达标。资源耗时合计不是页面总耗时或平均请求时延，零传输量可能是缓存或跨源限制，不直接判快。LCP/FCP为采集时缓冲快照，后续内容变化可能改变结论。完整视觉与体验检查按 `visual-usability.md` 实际执行。

只读观察拿不到交互、布局与长任务，须用当次会话真实提供的性能追踪与审计能力补齐全族，按以下顺序执行：

1. 加载型：开启追踪并刷新页面（冷缓存时注明忽略缓存），读取LCP及其分解（TTFB、渲染延迟）、FCP、CLS，并保留原始追踪文件。
2. 交互型：不刷新、直接开始录制，用真实指针或键盘操作目标控件，停止录制后读取INP；脚本合成的点击不产生可用交互样本，不能替代真实操作。
3. 审计型：用会话提供的审计能力获取无障碍、最佳实践等结论，与只读观察是两套独立证据，同一元素被两边同时命中时可互相印证。
4. 归档：原始追踪与审计报告必须落盘并登记为条目证据；把已采族与未采族写回观察结果或作为桥接的外部证据，避免“采到了却没有进台账”。

采集结果只表达“哪个族有实测数据、取到什么值”，是否达标由阈值与业务判据决定。真实用户分位数需要现场数据或压测样本，单次实验不得外推。缺少追踪能力时明确记录未测族与影响，不用0或“达标”代替未知。

### 条件劣化矩阵

单一条件的一次采集容易被读成“页面性能达标”。按条件格组织，才能看出哪一维在恶化、恶化多少：

- 视口与设备身份用设备模拟**成套**设置（参数表见下），不用宿主窗口尺寸代替。只改宽度不算移动端模拟：UA、DPR、方向、触摸任一不同，页面走的分支就可能不同。宿主窗口最小宽度不足以达到目标宽度时，改用设备模拟而不是改写目标值。
- 网络与CPU各取两档（如Slow 4G与Fast 3G、1倍与4倍降速），与视口组合成矩阵；每组条件只采集一次，避免同条件多样本混算。冷缓存加载标cold，交互型标warm。
- 加载型与交互型分开读数：加载型读LCP及其分解、FCP、CLS；交互型读INP，且必须先不刷新开录、真实操作、再停录。
- 每格必须保留原始追踪文件与SHA-256。阈值必须写明来源（如Core Web Vitals良好线），没有出处的阈值不得用于判定。
- 用 `scripts/perf_matrix.py` 汇总：`python perf_matrix.py <矩阵数据.json> --output <新矩阵.csv>`。工具校验指标值只能是非负数字或null、同条件不重复、每格证据哈希可核验，导出UTF-8-sig CSV。指标判定（`overall`）与结论（`conclusion`）分开：空指标/全未判为 `not-judged`，缺证据的达标指标为 `unverified`（结论待核实），部分未采为 `partial`，全部有证据且达标才是 `pass`——缺证据不能算通过；摘要给 `matrix_overall`/`matrix_conclusion`/`statistics_boundary`，明确只是单次实验条件格汇总，不是真实人群统计或分位数结论；证据未通过哈希校验时结论一律“待核实”，指标超标也不得作为已证实结论。
- 移动端还需检查文档是否声明 `width=device-width`；缺少时移动浏览器会按默认布局视口渲染再整体缩放，矩阵里的移动格数据必须同时注明这一点。

矩阵结论只覆盖所列条件组合。同一页面在8格加载中全部达标、却在交互格超出INP阈值是常见结果，说明只测加载会漏掉交互问题；报告须按条件分别陈述，不合并成一句“性能通过”。

#### 移动端设备模拟参数（成套设置，可直接照抄）

**为什么必须成套**：站点按 UA 分发移动版、按 DPR 取图、按方向/触摸绑事件。只把视口调成 375 宽，页面拿到的仍是桌面 UA 与桌面事件模型——测的是「窄窗口的桌面浏览器」，不是移动端。这类漏测最隐蔽：布局看着对，UA 分支的跳转、下载、支付、内嵌浏览器适配一个都没覆盖。

**先看通道能力，再填表**（做不到的必须如实记录，不得假定已生效）：

| 通道 | 能设什么 | 不能设什么 |
|---|---|---|
| Chrome DevTools MCP `emulate` | `viewport`（宽×高×DPR，可加 `mobile`/`touch`/`landscape` 标记）、`userAgent`、`networkConditions`、`cpuThrottlingRate` | 屏幕物理分辨率、`navigator.platform`、`maxTouchPoints` 无独立开关 |
| Playwright MCP | `browser_resize` 只改窗口；设备模拟须在创建浏览器上下文时传 `deviceScaleFactor`/`isMobile`/`hasTouch`/`userAgent`——**当前通道是否暴露建上下文能力须先实测**，不成立时按缺口登记，不得假定已生效 | 同上；`browser_resize` 单独用＝只改窗口，不等于设备模拟 |

`emulate` 一次调用会替换全部模拟设置（`extraHttpHeaders` 除外），**所有参数必须一次传齐**，分多次调用会互相覆盖。

**参数表**：

| 参数名称 | 推荐取值 | 适用场景 | 落地方式 |
|---|---|---|---|
| `userAgent` | 主流三档（版本号按目标环境实际抓包替换）：<br>iOS Safari：`Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1`<br>Android Chrome：`Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36`<br>微信内置：`Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.49(0x18003129) NetType/WIFI Language/zh_CN` | UA 分发（移动版跳转/下载页/支付通道）、内嵌浏览器适配、服务端按 UA 返回不同字段 | `emulate.userAgent`；矩阵记 `device.user_agent` |
| `viewport` 视口尺寸 | 375×667（iPhone SE/8，最小主流，WCAG 1.4.10 重排须 ≤320 另测）、390×844（iPhone 12–14）、393×852（iPhone 15/16）、412×915（Pixel 7/8）、360×800（多数 Android 中端）；横屏互换宽高 | 响应式断点、首屏信息量、固定/粘性区域、键盘弹出后的可操作区 | `emulate.viewport` 前三段 `宽x高xDPR` |
| 设备像素比 `DPR` | 2（iPhone SE/8、部分 Android）、3（iPhone Plus/Pro/15、多数 Android 旗舰）、2.625（Pixel 7/8） | 高清图取图与清晰度、1px 边框、canvas/图片模糊、`srcset` 选图分支 | `emulate.viewport` 第三段；矩阵记 `device.dpr` |
| `mobile` / `touch` 标记 | 移动端两项都开：`...,mobile,touch` | 触发移动端事件模型（`ontouchstart`、触摸滚动惯性）、视口 meta 生效、hover 态缺失 | `emulate.viewport` 尾部标记；矩阵记 `device.touch`（布尔） |
| 横竖屏 `orientation` | `portrait`（默认）/ `landscape`（加标记并互换宽高） | 横屏视频/表格、方向锁定、旋转后状态保持、键盘遮挡 | `emulate.viewport` 加 `landscape`；矩阵记 `device.orientation` |
| `networkConditions` | `Slow 4G`（基线）、`Fast 3G`（劣化重测）、`Offline`（离线态）；枚举仅 `Offline`/`Slow 3G`/`Fast 3G`/`Slow 4G`/`Fast 4G` | 弱网首屏、超时重试、离线缓存与降级、骨架屏时序 | `emulate.networkConditions` |
| `cpuThrottlingRate` | 1（基准）/ 4（低端机），1–20 | 交互延迟、动画卡顿、主线程长任务 | `emulate.cpuThrottlingRate` |
| 屏幕尺寸 `screen`（CSS 像素） | 与设备标称一致，通常等于竖屏视口：390×844（iPhone 12–14）、393×852（iPhone 15/16）、412×915（Pixel 7/8）。**`screen.width` 返回 CSS 像素，不是物理像素**；物理分辨率 = `screen` × DPR（如 390×844@3 → 1170×2532），仅作换算说明，不得填进该字段 | `screen.width/height` 媒体查询、全屏/截图基准、横屏判定 | **无独立开关**：页面内读回 `screen.width/height`，以读回值为准；矩阵记 `device.screen_w`/`screen_h`（同为 CSS 像素） |
| 平台标识 `platform` | 与 UA 同源的平台串（如 `iPhone`/`Linux armv8l`） | `navigator.platform` 分支、客户端提示（Client Hints） | **无独立开关**：UA 覆盖不等改 `navigator.platform`，页面内读回记录；矩阵记 `device.platform` |
| 多点触控 `maxTouchPoints` | 主流 5，部分 Android 10 | 双指缩放、手势库、地图/画布交互 | **无独立开关**：`touch` 标记不保证点数为 5，页面内读回 `navigator.maxTouchPoints` 记录；矩阵记 `device.max_touch_points` |

**直接可用的配置片段**（Chrome DevTools MCP，宽度/DPR/UA/网络/CPU 一次传齐）：

```json
{
  "pageId": 1,
  "viewport": "390x844x3,mobile,touch",
  "userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
  "networkConditions": "Slow 4G",
  "cpuThrottlingRate": 4
}
```

横屏只改一段：`"viewport": "844x390x3,mobile,touch,landscape"`。

**设置完必须读回核对**（设了不等于生效，`viewport` 字符串解析失败不会报错）：

```js
() => ({
  ua: navigator.userAgent, dpr: devicePixelRatio,
  vw: innerWidth, vh: innerHeight,
  screenW: screen.width, screenH: screen.height,
  orientation: matchMedia('(orientation: portrait)').matches ? 'portrait' : 'landscape',
  touch: 'ontouchstart' in window, maxTouchPoints: navigator.maxTouchPoints,
  platform: navigator.platform
})
```

读回值与设定不一致时，**以读回值为准**写进报告，并记一条「模拟参数与声明不符」——这本身可能就是原因（例如返回了桌面版页面导致 viewport 被重置）。

**证据记录要求**：每个移动条件格必须记录实际生效的 `UA`、`DPR`、视口宽高、屏幕分辨率、方向、`touch`/`maxTouchPoints`、`platform` 与网络/CPU 档位；`perf_matrix.py` 的 `device` 字段承载这组信息并参与条件去重（同视口不同 UA 算两个条件格，不是重复采集）。缺记时按「模拟参数不完整」记缺口，不得只写「移动端」三字。

**模拟 ≠ 真机**：以上只证明「在该模拟参数下的表现」。真实 GPU 渲染、字体度量、系统缩放、运营商网络、厂商 WebView 差异均未覆盖；结论写「iOS Safari（模拟）」，不写「iPhone 上验证通过」，兼容结论须另接真机独立 RUN。按 `skills/case-generator/references/methodology/evidence_grading.md`，设备模拟仍属 **E2**——配齐 UA/DPR/触摸只让「模拟了什么」可核对，不改变证据等级，不得据此写「已验证」。

## 样式与易用性证据串链

真实页面观察 → 核对当前URL/角色/视口/状态 → 实际截图与任务/键盘动作 → 人工复核候选及业务断言 → 关联TC/RUN/EXP → 写正式执行台账与缺陷 → 探索清单更新 → CSV派生视图 → 需要可读交付时渲染HTML报告。每一箭头都保留真实产物和字段对应，不能用手工编造下一阶段输入冒充采集器已串通。候选可用 `observation_bridge.py` 转成待复核条目，再用 `exploration_state.py` 校验与派生视图，两者都不替代人工复核。

## 报告呈现

`scripts/render_report_html.py` 把五视角CSV、门禁JSON、观察/性能/审计JSON渲染成单文件HTML，测试为 `tests/test_render_report_html.py`：

```bash
python scripts/render_report_html.py --output <新的报告.html> \
  --dataset "桌面::<台账.csv>::<门禁.json>" --dataset "窄屏::<台账.csv>::<门禁.json>" \
  --screenshot "<图片>::<标题>::<说明>" --performance <性能摘要.json> \
  --lighthouse <审计报告.json> --evidence-dir <证据目录> --note "<本次未测说明>"
```

数字全部来自台账与采集结果，不做手工改写；截图以base64内联，保证单文件搬移到别处仍能看图；输出拒绝覆盖，输入缺失即报错退出2，不产半成品。多数据集时同一记录按ID合并视角，缺失视角取各数据集的交集，单个数据集的缺口仍在门禁表逐行可见。

HTML是阅读视图，不是数据源：台账CSV与采集JSON仍是唯一事实，报告不替代它们，也不因渲染成功而构成验收通过。面向用户的数据结果仍交付CSV。

**统一交付自动收尾（LH-USABILITY-01）**：完整验收走 `phase_gate.py complete <state> --phase adjudicate` 时，无需人工补跑渲染命令——`phase_gate` 自动调用 `delivery_bundle.build(..., explore_report=True)`。自动映射只用本任务确定路径与已登记产物（`01-plan/`、`02-execute/`、`03-adjudicate/` 与轮次目录；禁止全盘递归猜最新/借相邻旧任务文件）：本轮用例 + 合法 `ledger-summary` + 裁决 `findings` + 覆盖门禁（若存在唯一合法门禁）→ 已有结果 CSV 优先；无生产者则由用例与 summary 确定性派生并标注来源。**统一裁决输入与确认口径**：显式 `--findings` 与自动发现共用同一选择器（`delivery_bundle.select_findings`），必须指向同一份文件；缺输入/显式与自动冲突/E2 或非法分类/未达确认条件的缺陷均拒绝签发，`complete` 报错并保持阶段 `in_progress` 可重试，不放行旁路。报告分账语义固定：确认缺陷（E1 且页面实测+四要素）、体验建议（有影响+事实支撑，单列不计缺陷）、风险待补证（依据不足，单列不计缺陷）、纯偏好排除；位置/观察/依据/影响/建议/优先级/验证方法/证据引用贯穿 HTML、门面与 manifest，首屏计数与明细一致并经报告对账核验，不把建议计入缺陷或影响验收。输入缺失门禁时仍复用 `render_report_html.py` 并通过 `--degraded-reason` 生成显著标注「阶段性报告（非完整验收报告）」的 HTML，不伪造门禁；空文件/错误版本/多候选冲突/与上游数字不一致则拒绝正式签发并记 `report_rejected` 缺口。生成后核验文件可读、标题/用例 ID/裁决分账计数与证据引用/记录总数确实落盘，报告摘要哈希写入 manifest，来源在报告生成后变化会被 `verify` 标为过期。生成技术失败保持阶段 `in_progress` 可重试，不更新 done、不用旧文件冒充。手工 `--dataset` 仍兼容，但与本轮自动发现结果表/门禁冲突时拒绝正式签发；旧 manifest 缺新分账字段仍可校验，不误拒合法旧交付。

截图证据先落盘归档再引用。宿主常限制可写目录：只允许写入受控目录（例如系统临时目录）而拒绝工作区路径时，先写入被允许的目录，再复制到证据目录并核对文件大小与SHA-256；也可直接写入证据目录。复制后的文件才是归档证据，临时目录里的原文件不算交付物。

两条路都不可用（平台拒绝任何写盘）时才降级：内联截图由人工复核并写下判断的具体区域与结论；DOM观察JSON作为可读证据文件登记；观察中明确标注“截图未归档”、复核方式与时间。不得把内联截图描述成已归档附件，也不为落盘绕过平台拒绝或改用未授权路径。降级只降低证据强度，不改变结论措辞。

若路径、截图、浏览器、账号或性能通道受阻，仍完成可做部分，但受影响模块保持BLOCKED/NOT_RUN或候选待核实；单元测试、VM入口、结构注册成功均不能替代真实浏览器采集或专家独立盲测。工具退化时如实交付范围，不自动安装依赖或改配置。


## 循环队列与停机口径

`exploration_runner.py` 的 `queue_state` 从当前清单逐条派生：所有 `BLOCKED`、有 `blocked_reason` 的 `NOT_RUN`，以及未获明确豁免的 `SKIPPED` 都进入 `blocked_ids`，同一 ID 与通道阻塞合并去重；`PASS/FAIL` 不计入。`SKIPPED` 不因状态名自动视为豁免：只有该条目的**每个属性**都被带理由的对应 `view_scope` 覆盖，或被 `attribute_rulings` 明确裁为 `not_applicable`，才转入单独的 `skipped_exempt_ids`；其余仍阻塞。完整有效的 `acknowledged_unexplored` 与字段不全的承认项保持原义，副作用待核对仍优先触发安全停机。

`ready=0` 且无未处置候选、无未消除策略缺口（或本轮已完整核对且无缺口）时机械停机码为 `queue_empty`；只要仍有阻塞、有效承认或承认字段不全，`convergence=false`。历史已有未消除策略缺口而本轮缺快照或核对不完整、或本轮仍检出缺口时，按策略复盘分支返回 `strategy_review_required` / `strategy_review_unresolved`，不得用 `queue_empty` 伪装完成。因此唯一 `BLOCKED` 项不会被误报为收敛，也不会被当成连续零新增执行。台账增量的历史重放签名、case×surf、证据哈希与输入变体基线只取水位线前 `PASS/FAIL` 的有效完成记录；`BLOCKED/SKIPPED` 不形成这些基线，但 `prior_ids`、seq 水位线与 `blocked_not_counted` 统计不变。

### 策略复盘跨轮计数（E4-02）

`loop-state.json` 每轮记录带 `strategy_codes`：无 `--strategy` 快照为 `null`，已核对无信号为 `[]`，有信号时为 `signals[].code` 去重排序。策略缺口（`strategy_review_required=true`）按稳定信号代码独立累计，只有**连续、有效（`products_invalid=false`）、零新增执行且该信号仍存在**的轮次才计数；中间有实际进展、该信号消失、旧轮缺少 `strategy_codes`（未知不补成已复盘）或信号切换（A→B；A+B→B+C→C 只算 C 连续 2 轮，不拼成三轮）都断开。

默认阈值 `n_zero_rounds=2`：首次出现缺口返回 `strategy_review_required`（`stop=false`，给一次复盘机会）；同一信号连续达阈值且零新增执行才返回 `strategy_review_unresolved`（`stop=true`、`convergence=false`、`unresolved_signals` 列明持续信号），交人工复核并按未收敛处理；显式 `n_zero_rounds=1` 保留首次即未解决的语义。预算耗尽与未知副作用安全联锁优先于策略停机；原有 `ready>0` 的 `increment_zero` 和未处置候选分支不改。若历史轮已有未消除信号而本轮未传 `--strategy` 或输入不完整（`inputs_complete=false`），不得把未核对当作已解决：`queue_empty` 分支返回 `strategy_review_required`（阈值内、`stop=false`、`convergence=false`、`strategy_unchecked=true`、`unresolved_signals` 列历史信号），连续零新增执行达阈值转 `strategy_review_unresolved`（`stop=true`）；不完整快照的 `strategy_codes` 记 `null`，只有完整核对无缺口才视为已解决。信号轮换不能无限续命：同一任务没有新事实且无法采取不同动作时，主控显式交未解决问题并停下，不反复重启；预算与调度上限仍照常生效。

### 循环输出与主控路由（两分支同义字段）

`loop` 正常一轮输出与读取已停状态（提前返回）共用同一字段构造，保留原 `stop` 形状：正常输出 `stop` 仍为停止码字符串或 `null`，已停状态读取仍为原判定对象。两分支都追加 `stop_code`（字符串或 `null`）、`should_stop`（布尔）、`status`（字符串）、`convergence`（布尔或 `null`，与原有顶层字段只出现一次）。`should_stop` 直接取判定对象 `stop` 字段，不用 `bool(stop_code)`，所以 `strategy_review_required` 有非空码但 `should_stop=false`。已停状态缺细节时保持 `should_stop=true`、`convergence=false`、`status=further_review_required`，不推定收敛；`queue_empty` 且 `convergence=false` 不报 `completed`。

主控只保留一条路由：**退出码表示命令是否执行成功**（0 正常返回，2 输入/状态错误），**是否结束当前循环看 `should_stop`**，**是否完成业务看未决义务与证据**，不由 `status` 单独推定。`strategy_review_required` 时改选一条有依据的未验证路径，不能只反复提交同一快照；`increment_zero` 时先分清没有执行、未入账还是路径重复。已停状态会提前返回，`--resume-after-human` 不是通用重启；不得删除状态、重置预算或反复调用已停循环。只通过已有合法续做入口处理可做事项；无入口则明确报未完成及最小恢复条件，不自行另建循环。

### 现场证据驱动与冻结边界（OD11）

- 允许执行方依据现场证据更换探针、调整待执行项顺序：`gate.next_actions.ordered` 可按风险/异常跟进/指纹新颖度重排，但集合必须与完整 `ready` 一致，禁止借排序裁剪义务或漏掉任何 ready 单元。
- 本轮不静默扩大预算或改写已冻结的停机参数：预算以显式 `--runtime-manifest` 的 `read_only_budget` 与账本水位线为准，不因换探针、换层或换路径重置/自动扩容；`--n-zero-rounds`（N）在首轮写入 `loop-state.json`，之后改值即拒绝；更换 `--plan` 须新建 `loop-state` 留痕，不沿用旧收敛计数。
- 不解除副作用未决联锁：`side_effect_pending` 优先于队列空、预算耗尽与增量归零；写操作状态未知先核副作用，不因排序或换探针自动重放。
- 若现场证据表明确需调整停机参数或预算，报告实际失败路径、已尝试动作与证据，交独立评估决定；不在本轮静默改参或绕过联锁。

### 无验证进展恢复协议

这是探索循环的恢复纪律，不是业务判定自动化；结论仍由台账、证据与裁决阶段决定。

- **验证进展**只认台账中可核对的稳定事实：新增执行签名（`case_id × surf_id × adv_id`，与 `iteration_delta.new_executions` 同口径）、新增 `FAIL`。执行签名已在派生层排除重放与同签名输入变体，因此"跑了多少次"不计；模型自述"有进展"、仅截图哈希变化、证据复用都不算。
  副作用核对**不计入循环进展**：它一旦出现就是 `side_effect_pending` 安全联锁，先于收敛判定停机，本就不会进入下一轮；把它写成循环进展只会让口径与代码分叉。
- 当前路径连续 2 次无验证进展（即 `increment_zero` 触发）时，恢复顺序是：先核副作用；再在只读或可逆通道内换观察层（DOM/网络/截图/业务读回）；再换可行路径；仍无进展则该路径记 `BLOCKED` 并按待核实归因，选择下一独立项，不无限重试。停机本身按未收敛记录（`convergence=false` + `ready_remaining`），恢复动作由执行方在下一轮或人工接续时完成。
- 换层只允许只读或可逆通道切换；新角色、新环境、写操作仍核对本轮用户明确授权（agents 第九节，`task_pool.classify_authorization`）；缺许可只暂停该动作，不代用户允许、不向后续阶段借授权。
- 单项预算与全局预算**不因换层或换路径重置**；换层次数有限，不得形成新的空转循环。

## 诚实记录的出口：`acknowledged_unexplored` 与 `falsify_action`

两个可选字段，解决的是"如实登记反而被罚"这个反向激励：

| 字段 | 用法 | 效果 |
|---|---|---|
| `acknowledged_unexplored` | 挂在 `status=NOT_RUN` 的条目上，`{next_action, owner}` 两项都非空 | 未映射探索项不计入 `ready_pending`、不压结论上限；缺任一项仍按待执行计 |
| `falsify_action` | 任意条目，写清"这条观察构造了什么让它坏的条件" | 视角覆盖从"凑够 2 个页面×状态"改为"≥2 种不同构造动作"，二者满足其一即可 |

承认项分两档：

- **未声明映射的探索项**：没有 `case_id`，`next_action + owner` 齐备即可作为“主动未探明”披露，不算已闭合义务。
- **声明映射的条目**：条目带 `case_id`，但 `case_id` 只是**声明式 TC 引用**——脚本只校验 ID 形状，不加载执行计划/台账验证其存在性，也不判断该 TC 是否必选。当前实现对任意 `case_id` 统一要求下列四项（保守超集）：
  - `accepted_by`：谁明确接受延期；
  - `accepted_at`：接受时间；
  - `consequence`：不做的后果；
  - `next_review`：复审时间或复审条件。

四项任一缺失，仍按待执行计，不得冒充“主动未探明”或“已接受延期”。**`accepted_by` 不得与 `owner` 同名**（去空白、忽略大小写比较）：owner 就是提交承认项的执行方，同名即自批；自批按未达门槛处理，条目仍留在 `ready_pending`，并在 `gate.acknowledged_self_approved` 单列。脚本识别不了"接受人是否就是执行者本人"，但能机械堵住最常见的一种自签。承认项不改变正式台账的总体结论上限；必选义务仍按执行与证据判定。后续若要精确化，应从执行计划读取该 TC 的必选性，而不是在 EXP 层自填布尔值。

跨批次纪律：承认项必须在后续批次出现进展；长期 open 且 `next_action` 无变化时升级为风险条目并重新压上限——**罚的是停滞，不是诚实**。

现场怀疑但不是判定时，用结构化出口而不是塞判定字段：

```json
{"id": "EXP-012", "collection_state": "collected",
 "lead": {"suspicion": "审批卡片按钮顺序可疑", "basis": "与同页其他弹窗顺序相反", "where": "审批卡片"},
 "evidence_paths": ["/abs/card.png"]}
```

`lead` 只接受 `suspicion / basis / where` 三个键，夹带 `verdict`/`status` 会被 `scan_collection_records` 判违规。

## 真实载体与交互体验探索（LH-AGENT-09，v2.13.1-dev）

对 Agent 实际返回的组件开展探索，而不只检查聊天输入框或首页：链接文字是否错误扩大点击范围（静态文本呈链接样式）、右侧预览能否区分业务对象、结果表格列是否重复/遮挡/异常换行、回复是否明显重复且影响理解、拒绝后的按钮是否产生误导、移动端打开入口是否进入可用页面（跨终端不符由 `link_closure.py` 的 `terminal_mismatch` 机械核对）。证据边界：实际页面与仿真页面分开记证据等级；**没有明确展示契约或客观影响的内容一律记体验建议（readonly_lead / 观察候选），不升级为确定缺陷**——对象可识别性建议（如预览应展示对象标识）与回复重复属此类。载体维度已并入 `references/agent-interaction-checks.md`。

## 执行期守卫与环境事实预检（LH-EFF-R3）

- **逐步执行台接线**：`python scripts/task_pool.py stepwise init --tasks <tasks.json> --state <stepwise.json> --guard-state <轮次目录>/execution-guard.json --round-id <轮次> --target <目标> --browser-channel <通道> [--attempt-id --role-code --login-status --environment --version]`；`next` 在返回 `ready` 前自动调用 `execution_guard.before`（通道冻结/降级、导航脏状态、未知写重放、状态损坏或错绑一律 `halt`，`halt.code=guard_blocked` 且 `halt.at=before_execution`，保留既有更严格停派条件），`record` 在业务结果落盘后自动调用 `execution_guard.record` 并把守卫回执放在 `guard` 字段；写入超时/空返回/中断/未知时 `pending_readback=true` 并停止后续步骤，先独立只读读回。任务可带 `guard` 元数据（`browser_channel/action_kind/action/object_id/write_group/page_state/step_id/attempt_id/evidence/retry_of`）覆盖默认推断（`requires_write=true` 推断为 write，其余默认 readonly）。
- **MCP 外部调用的宿主边界**：`task_pool.py stepwise` 覆盖脚本回调步骤；直接使用外部浏览器/接口工具的步骤由宿主（模型）在工具调用前执行 `execution_guard.py before`、调用后执行 `execution_guard.py record`，返回 JSON 的 `allowed/status/reason_codes/report/next_action/pending_readback` 按 `agents/web-acceptance-assurance.md` 第四节第 18 条处理；`before` 被阻断不得派发，退出码 2 须停止写入。`execution_ledger.resume_view` 与 `resume_pool` 会自动读取 `<workspace>/execution-guard.json`（也可传 `--guard-state`），把只读恢复动作合并进 `next_actions`，台账终态与审批优先。
- **环境事实接入评审/设计与剩余任务预检**：`environment_facts.py query --store <事实库> --tasks <任务池或设计 JSON> --apply-task-pool` 或 `task_pool.py --cases ... --env-facts <事实库> --env-context <默认上下文>` 只对相关未执行用例附加 `fact_hints`/`isolation_required`，命中已发布卷禁删类事实且无 `isolation_exception` 时仅暂停相关 `ready` 项（`environment_fact_blocked`），已完成项不动；过期、冲突、缺证据、跨项目事实不自动采纳。`environment_facts.py demo --workdir <目录>` 以两个独立子进程演示登记与查询；`isolation-check --input <请求.json>` 核验隔离对象/授权/清理方式，禁止自动复制、发布、改动原卷与历史结果。
