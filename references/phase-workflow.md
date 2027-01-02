# 三阶段执行闸门（规划 → 采集 → 裁决，明确授权交接）

**gated 模式**下把一次测试拆成三段执行，**阶段收尾后必须由用户明确授权才能续跑下一阶段**：用户可用明确授权原话在同一会话 `resume`，也可在新会话凭原确认文本或“任务号+目标阶段+正确确认码” `resume`；未授权一律不给过。只读 autonomous 路径沿用 `phase_gate.py` 实际条件：`init --mode autonomous` 后 `submit` 即放行，单会话跑完，不 checkpoint、不 resume、不需确认码。目的不是流程好看，而是三件实事：

1. 建议把"规划质量"和"判定质量"放在强推理模型，"点、填、读"交给快模型；模型与思考强度只是建议，不强制、实际未知可留空，同会话也可明确授权推进；
2. 用机械手段禁止采集环节越界下结论；
3. 让每个阶段的下游都拿到一份明确的交接包，而不是靠同一段上下文记忆滚动。

同会话明确授权的 `resume` 记 `same_session_authorized`，不再因未换会话压上限；legacy `approve` 保留兼容但一律记 `same_session`，结论上限仍压"待核实"——两者不得混淆。

## 0. 需求可疑点（先声明，再执行）

本方案落地时必须承认四件事，不能包装成"已全自动实现"：

| 疑点 | 事实 | 处置 |
|---|---|---|
| 模型路由不可由专家包强制 | 专家包是提示词 + 脚本资产，实际模型由会话/平台决定。脚本换不了模型 | 仅作**效率建议**：不强制填写模型类别/思考强度，实际未知可留空；声明与建议路由不同只在 warnings 可见，不阻断、不压上限。**不得宣称"已实现自动路由"，不得伪造实际模型** |
| 路由表依据的是外部对比数据 | "GPT-6.1-Sol medium 领先 33.5 分""GLM 约 2.3 倍速 / $0.41 每任务"等数值来自需求方陈述，本包无独立来源 | 只作为**选型建议**写进路由表，不作判据、不进报告结论 |
| 采集环节的"不判定"只能机械拦一部分 | 脚本可拦判定字段与 PASS/FAIL 枚举，但拦不住把判定写进自然语言观察文本（如"看起来功能正常"） | 键名/枚举机械拦截 + 文档纪律双管；**如实标注该盲区**，不宣称"已杜绝误判" |
| 阶段切分与自适应探索有张力 | 采集期发现新风险面时，严格执行“计划不可变”会扼杀探索 | 提供**修订申请**通道（`amend` → 用户批准），批准前不得出裁决；不许静默扩写计划 |
| “停会话、新开会话”不是脚本能执行的动作（gated） | 脚本只能校验会话标识与用户原话，停会话、新开会话与授权由人完成 | 交接包显式输出“操作步骤（由用户明确授权）”；`resume` 同会话用受限整句匹配绑定当前唯一待接任务的明确用户指令，跨会话要求原确认文本或“任务号+目标阶段+正确确认码”整句且新会话标识未使用过；**如实声明**确认码防误操作不防伪造。缺宿主ID时沿用已绑定逻辑会话，不把未知跨会话假定为原会话。只读 autonomous 路径不 checkpoint/resume，不套用本行 |

## 1. 三阶段定义

| 阶段 | 名称 | 路由类别 | 执行会话 | 核心产出 | 进门条件 | 准出条件 |
|---|---|---|---|---|---|---|
| `plan` | 规划与用例生成 | 建议 `strong-reasoning`（可选 GPT-6.1-Sol medium） | S1（`init` 创建） | 需求评审结论、功能点/场景/用例、风险面与对抗 plan | 收到需求/网址（`init` 即放行） | 产物齐备、下一阶段已 submit、已 checkpoint |
| `execute` | 批量执行与状态采集 | 建议 `fast`（可选 GLM-5.3-Flash high） | 建议 S2（同会话或新会话） | 执行轨迹：每步页面快照、网络响应、控制台日志、元素状态、证据路径 | `plan` 已 done + 用户明确授权 `resume` 成功 | 批次闭环、采集记录合规、下一阶段已 submit、已 checkpoint |
| `adjudicate` | 结果裁决与缺陷分类 | 建议 `strong-reasoning`（可选 GPT-6.1-Sol medium） | 建议 S3（同会话或新会话） | 产品缺陷/环境故障/测试步骤问题/需求问题的分类与证据等级 | `execute` 已 done + 用户明确授权 `resume` 成功 | 裁决条目合规、缺陷登记、已 checkpoint |

上表的执行会话、进门与准出条件均按 gated 描述：同会话明确授权与新会话授权均可；只读 autonomous 路径三阶段均在 S1 单会话推进，`submit` 即放行下一阶段，不要求 checkpoint、新会话、确认码与 resume，收尾按 `complete`/`verify` 的既有规则执行。

阶段与既有工作流程的映射：阶段一 ↔ 工作流程 1–3；阶段二 ↔ 工作流程 3–4；阶段三 ↔ 工作流程 4–6。**步骤是动作清单，阶段是放行边界**——动作可以在同一阶段内反复，阶段内不因常规步骤停等确认；gated 模式下跨阶段必须由用户明确授权并 `resume`，可同会话或新会话继续，只读 autonomous 路径按脚本实际条件单会话推进。

### 1.1 统一交付入口

**唯一推荐入口（LH-USABILITY-01）**：完整验收在裁决收尾直接运行既有 `phase_gate.py complete`（见下方可复制调用），脚本自动调用 `delivery_bundle.py` 构建并核验交付，无需人手补跑渲染或另传 `--delivery`：

```bash
python scripts/phase_gate.py complete phase-state.json --phase adjudicate --session SESS-1
```

- 自动从本轮确定路径识别 `01-plan/`、`02-execute/`、`03-adjudicate/` 与 `runs/` 产物；单值角色多候选标引用冲突不静默择一，空文件/坏 JSON 标证据无效，缺项写入清单 `delivery_gaps`（未生产/定位失败/引用冲突/证据无效/不适用）并给下一动作。
- 本轮有执行结果 CSV 生产者则优先复用；没有时由本轮 `cases-*.json` 与合法 `ledger-summary.json` 派生 `final/派生_执行结果表.csv` 并标明来源。手工 `--dataset` 仍兼容，但与自动发现冲突或数字不一致时拒绝正式签发（`state=rejected`）。
- 关键输入齐全→正式 `final/验收报告.html`（`state=ok`）；仅缺可选/门禁输入→明确标注“阶段性报告（非完整验收报告）”的 `final/验收报告.html`（`state=degraded`，结论上限压待核实）；生成技术失败/归档失败→报错且阶段保持 `in_progress` 可重试，不替换或删除旧报告原件，门面明确警示未签发；成功替换前先把旧报告逐字节归档到 `final/history/验收报告-<时间戳>-<sha8>.html`（校验 sha256 一致）再临时文件原子替换，归档失败保留原件不动；拒签/失败不把旧报告路径作为本轮报告返回。
- 每次生成 `final/最终交付.html`（自包含门面）、`交付清单.csv`、`delivery-manifest.json`；生成后回读核验非空、HTML 结构、记录数、用例/裁决 ID 与证据引用，记录输入/报告 sha256。`phase_gate` 将实际存在的 manifest/CSV/最终交付.html/验收报告.html 绝对路径追加到阶段 `artifacts`，并在 `delivery` 记自动构建与报告状态。
- 仍可单独运行 `python scripts/delivery_bundle.py --workspace <任务目录> --explore-report` 自查/重生成，但正式收尾以上述自动路径为准；`verify` 会检出报告输入在其生成后被改动或 HTML 被改写（`source_changed_after_report`/`html_modified`）。
- `submit` 传入的交付清单登记与 `verify` 仍是同一来源；未登记或有缺口时压「待核实」，不拒绝收尾（交付完整性可补正）。旧批次状态文件无该字段时仅披露。

工作区若存在执行结果 CSV（`*执行结果*.csv` 或 `ledger-*.csv`），总装和 verify 会自动执行 S10：非 `NOT_RUN` 行必须有对应用例 FINISH，事件链必须可读且通过 digest/seq/previous 校验；缺失、坏行、篡改或多轮无法唯一绑定均形成交付缺口。无链旧事件只给 `case_id_presence_only`，产生 `s10_chain_unverified` 并压「待核实」；`evidence_reverified=false`，证据哈希/断言/统计仍以正式 `ledger-summary` 为准。没有执行结果 CSV 时 `s10_binding.state=not_applicable`，不要求为走门禁另造重复表格。

## 2. 放行协议：checkpoint 交接 → 用户明确授权 → resume（机械，不靠口头）

状态机：`pending → awaiting_approval → approved → in_progress → done`，另有 `rejected`。会话维度另有两个字段：`active_session`（状态当前持有者）与 `awaiting_session_for`（交接未消费时指向待续跑阶段）。本节规则适用于 gated 模式；只读 autonomous 路径按第 1 节与脚本实际条件执行，不套用 checkpoint/resume。

### 2.1 一个阶段的标准动作序列

以阶段一为例（phase-state.json；同会话与新会话两种明确授权均可）：

```bash
# ── 会话 S1：规划 ─────────────────────────────
python scripts/phase_gate.py init phase-state.json --task "<任务名>" \
  --session SESS-1 --model-class strong-reasoning --model-name "GPT-6.1-Sol medium"
# 模型/思考强度可省略；init 即放行规划阶段（用户下达任务＝同意规划），无需再 approve
python scripts/phase_gate.py start    phase-state.json --phase plan  --session SESS-1
# …规划工作：评审、功能点、场景、用例、风险面…
python scripts/phase_gate.py complete phase-state.json --phase plan  --session SESS-1
python scripts/phase_gate.py submit   phase-state.json --phase execute --session SESS-1 \
  --artifact <task>/cases-xxx.json            # 说明下一步要采什么
python scripts/phase_gate.py checkpoint phase-state.json --phase plan --session SESS-1
# → 生成 handoff/handoff-plan.md 与原确认文本；等待用户明确授权

# ── 用户明确授权（同会话示例）────────────────
# 用户说：“我授权你在当前会话执行第二阶段”或“继续执行第二阶段”
# 完整原话样例：“作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」execute，确认码 1234ABCD，”
python scripts/phase_gate.py resume phase-state.json --phase execute --session SESS-1 \
  --user-confirm "继续执行第2阶段"       # 省略 --session 仅限用户明确说本会话/当前会话且绑定唯一
python scripts/phase_gate.py start  phase-state.json --phase execute --session SESS-1

# ── 或：跨会话示例（新开 S2，原样粘贴交接包确认文本）─
# 续跑「X」execute，确认码 19469EA8
python scripts/phase_gate.py resume phase-state.json --phase execute --session SESS-2 \
  --user-confirm "<原确认文本或 任务号+目标阶段+正确码>"; # --model-class 可选

# ── 采集阶段：只采集，不判定（以 SESS-1 同会话为例）──
python scripts/phase_gate.py complete phase-state.json --phase execute --session SESS-1 \
    --attack-coverage <attack_coverage.json>   # 采集收尾必交，缺失即压待核实
# 采集收尾/裁决前按需跑发现能力自检（命令/产物/消费方见 references/discovery-capabilities.md）：
#   gap_audit.py（沉默格·条件4）、mutation_relations.py+pair_execution.py（变形·条件2）、
#   independence_register.py（判据独立性）、resource_leak.py、exploration_expand.py、variant_leads.py
# 跑到即交产物作证据；判断不适用须登记理由，不因未跑自动压档。
python scripts/phase_gate.py submit   phase-state.json --phase adjudicate --session SESS-1
python scripts/phase_gate.py checkpoint phase-state.json --phase execute --session SESS-1

# ── 用户明确授权进入裁决（示例）──────────────
# 用户说：“确认进入第三阶段”（必须显式传入与原会话一致的 --session）
python scripts/phase_gate.py resume phase-state.json --phase adjudicate --session SESS-1 \
  --user-confirm "确认进入第三阶段"
python scripts/phase_gate.py start  phase-state.json --phase adjudicate --session SESS-1
# ── 收尾自动交付（无需另跑渲染；详见 1.1）──
python scripts/phase_gate.py complete phase-state.json --phase adjudicate --session SESS-1
# 回执中 delivery.auto_built/report_html 与 artifacts 给出可打开路径：final/验收报告.html、final/最终交付.html、final/交付清单.csv、final/交付清单.json
python scripts/phase_gate.py checkpoint phase-state.json --phase adjudicate --session SESS-1

# 随时查看与终检（风险假设与回归影响面缺一即压上限）
python scripts/phase_gate.py status phase-state.json
python scripts/phase_gate.py check-verdict phase-state.json \
    --assumptions <assumptions.json> --regression <regression.json>
```

`assumptions.json`：`{"reviewed": true, "items": [{"id": "ASM-01", "assumption": "…", "basis": "…", "falsify_action": "…", "result": "confirmed|refuted|open"}]}`。空假设允许，但必须显式 `reviewed=true`——"没写"与"没有"不能混为一谈；`result=open` 即压上限。

`regression.json`：`{"changed_areas": ["…"], "candidates": [{"id": "RG-01", "basis": "依赖/旅程来源"}]}`，或 `{"changed_areas": [], "candidates": [], "no_impact_reason": "…"}`。有变更面却零候选、候选无依据，均压上限。

### 2.2 硬规则（全部机械校验，违反即 rc=2）

- **未 `resume` 不得 `start`**（规划阶段由 `init` 放行）。不允许"边做边等同意"。
- **前一阶段未 `done` 不得提交下一阶段**；`checkpoint` 必须先把下一阶段 `submit` 好（末阶段除外），否则交接包没有明确的下一步。
- **`resume` 是领取交接的唯一入口**：交接包未消费（`consumed=false`）且双文件与任务/阶段/会话一致；显式传入与交接一致的 `--session` 时接受受限整句（如“我授权你在当前会话执行第二阶段”“继续执行第二阶段”“确认进入第三阶段”），不要求重输确认码；省略 `--session` 本身不证明同会话，仅允许用户明确说“本会话/当前会话”且已有唯一绑定，普通“继续执行第二阶段”省略 `--session` 时拒绝，须显式传入与原会话一致的 session。完整原话 `作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」execute，确认码 1234ABCD，` 的后缀任务/阶段/确认码必须与临时样例严格匹配（允许尾标点），残句“确认2阶”等拒绝。跨会话须使用未使用过的新会话标识，且确认文本为交接包原确认文本（新旧包均接受不含模型的标准续跑整句及尾逗号）或“任务号+目标阶段+正确确认码”整句。疑问、否定、引用示例、泛泛“继续”、仅确认码、错误码、异任务或目标阶段不符一律拒绝且不改状态。
- **每次交接只给一次完整恢复指引**：`checkpoint` 生成的交接包（`handoff/handoff-<phase>.md` 与 JSON）是唯一完整指引；有效 `resume` 后直接开始该阶段工作，不再询问是否继续。旧交接包（无 `auth_policy` 标记）保留原确认文本与旧版布局读取兼容，不改写或重算其原确认文本。恢复失效时（确认码不符、会话标识重复、交接包已消费、包不一致、阶段未完成等）脚本拒绝并告知具体原因，按既有回退协议处理（`reject` 或重新 `submit`/`checkpoint` 生成交接），不手改确认码、不伪造新会话或放行、不新增模式取值。
- **交接点可以驳回**：用户在新会话不满意交接产物，可直接 `reject --session <新会话>`，无需先 resume。
- **状态单写者**：`active_session` 之外的会话调任何推进命令一律拒绝（"无权操作"）。会话交替改同一份状态被机械禁止。
- 放行人、放行时间、放行依据三者缺一，`approve` / `resume` 拒绝。
- 被驳回（`reject`）后须修订再 `submit`，驳回理由进 history，不得覆盖。
- **未批准的范围变更修订申请（`scope_change`）存在时，`start` / `checkpoint` / `resume` / `check-verdict` 一律阻断**；**只读观察（`readonly_lead`，凭据齐备）登记后即可继续**，不阻断也不压上限（判据见 2.3）。
- **交接产物必须真实存在**：`submit` 逐条校验 `--artifact` 为已存在的绝对路径；规划阶段交给执行阶段时还必须凑齐**需求评审结论 / 用例集 / 对抗 plan** 三件（文件名分别含 `review`、`cases`、`adversarial`）。状态流转不能代替这三件产物——曾经零产物加三个不存在的路径也能推进到执行阶段。
- **blocking 需求未决项先处置**：新版 `submit execute` 同时读取交接的评审与 cases。仍未回答/关闭的 `blocking` 项、或被标为 `blocking` 的 `open_questions` 会拒绝进入执行；文件缺失、JSON 损坏或字段类型错误因无法证明“无阻断项”同样拒绝。普通 `pending` 不硬拦，但在 `check-verdict` 的 `warnings/open_questions_pending` 中披露。批准处置必须由非 Agent 批准人在修订记录中用 `open_question_ids`（兼容 `question_ids/issue_ids`）显式关联题号；不从自由文本猜关联。`check-verdict` 会重读当前交接文件，放行后新增 blocking 仍阻止出具结论。旧状态未登记本轮 `open_questions.policy=blocking_v1` 时不追溯新增阻断，只按原缺口视图披露。

### 2.3 修订申请分级（`readonly_lead` / `scope_change`）

修订申请分两类，**处置完全相反**，判错就是"没批就写了"或"该批的不批"：

| 分类 | 含义 | 处置 |
|---|---|---|
| `readonly_lead` | 固定授权范围内的只读观察：已获授权、无业务状态变化、可凭计划与通道记录核对 | **登记后即可继续**，状态记 `approved_readonly`，不阻断推进、不压结论上限 |
| `scope_change` | 范围变更：新增写入、角色或权限扩展、环境变更、超预算、属性未知、凭据不全 | **先批后动**，状态记 `awaiting_approval`，未批准不得执行 |

判定只认**已登记事实**（申报字段本身），不认自然语言自述：

```bash
# 只读观察：五项凭据齐备 → 登记后继续
python scripts/phase_gate.py amend phase-state.json --phase plan --by tester \
  --note "计划外发现一个只读线索" --declaration readonly-lead.json
# readonly-lead.json：
# {"kind":"readonly_lead","scope":"查看已授权项目的列表页","environment":"sandbox",
#  "role":"editor","allowed_actions":["view_list","read_dom"],"no_state_change":true}
```

- `readonly_lead` 须同时具备 `scope` / `environment` / `role` / `allowed_actions` / `no_state_change` 五项凭据，**缺任一项或类型取值不合格均从严归 `scope_change`**。凭据校验判类型与取值，不只判真假：`no_state_change` 必须是布尔 `true`；`allowed_actions` 必须是非空字符串数组；`scope`/`environment`/`role` 必须是非空白字符串。写成 `"false"` / `[]` / `"   "` 在真值判断下都算"已填"，而它们恰恰表示"会发生状态变化 / 没有任何已授权动作 / 范围空着"——只判真假会把一条明确写着会变化的申报放行。
- `is_blocking()` 对 `readonly_lead` 记录还会复验 `declaration` 里的凭据：记录里的 `kind` 可被改写，宣称只读但凭据不合格的记录仍按须先批处理。
- 只读登记的"可继续"**不是人工放行**：记录在 `auto_approval`（含 `auto: true` 与判定依据），`approval` 字段留空——后者只记人工放行的 `by`/`at`/`note`，两者混同会让审计分不清哪些结论走的是人工闸门。
- 申报命中 `writes` / `role_change` / `environment_change` / `over_budget` / `unknown_attributes` / `incomplete_evidence` 任一信号 → 直接归 `scope_change`，**即使只读凭据齐备**。
- **`path_type`、HTTP 方法或"未看到写操作"单独都不是只读凭据**——凭"看着像只读"放行，等于把先批后动变成先做后说。
- 不传 `--declaration`（或声明里没有有效 `kind`）→ 从严按 `scope_change` 处理（保留旧行为，不放宽）。
- 分类契约的**单一事实源是 `scripts/amendment_class.py`**：`phase_gate` 与 `execution_ledger` 共用同一个 `is_blocking()` 判定函数，两端各判一份必然漂移（分类口径不同 = 放行口径不同）。口径是「**类别决定需不需要先批，状态决定批了没有**」。
- **只读修订 × 写台账交叉核对（N8）**：`readonly_lead` 修订可在 `linked_records` 显式登记关联的台账/写操作条目 ID；收尾复核时，仅对显式关联的条目核对写台账（`write_ops_ledger.py` 产物）中无 `caution`/`danger` 写记录。**默认不压档**：写台账未提供、或修订未显式关联条目时，只披露「未做机械对账」，不把结论压到待核实；时间窗/会话兜底关联仅作线索，不作压档依据。发现关联到写记录时，登记过程问题、压待核实并在首屏披露「只读申报与写记录不符」。

未批准的范围变更在 `start` / `checkpoint` / `resume` / `check-verdict` 四处一致阻断；`approve-amendment` 批准后即放行（`resume` 也不例外——不得借跨会话绕过先批后动）。

### 2.4 防自授、防篡改与防蒙混（自攻发现，均已修）

| 攻击 | 修复前 | 修复后 |
|---|---|---|
| 智能体以 `--by agent` 给自己放行 | 成功 → 人工闸门变自动放行 | 放行人命中智能体身份集合（`agent`/`assistant`/`bot`/`system`/`ai`/`expert`/`砺衡`/`助手`/`智能体`）即拒绝 |
| 直接改 `phase-state.json` 把三个阶段置 `done`，或删除 digest 绕过摘要校验 | 旧实现删除 digest 后可不校验状态摘要 | history 哈希链 + 非空状态摘要（含 `sessions`/`active_session`/`awaiting_session_for`）校验；**缺少 digest 同样拒绝**，不得自动补算摘要来继承被篡改/旧文件中的批准记录。极旧或摘要被删的状态须重建阶段状态并重新放行，`load` 时报"阶段状态不可信" |
| 同会话换个会话标识假装跨会话 | 旧实现根本没有会话概念 | 跨会话 `resume` 要求新标识从未使用过；同会话 `resume` 须绑定当前唯一待接任务的明确用户指令并记 `same_session_authorized`；legacy `approve` 记 `same_session`，结论上限仍只能"待核实" |
| 交接后在旧会话继续推进 | — | `active_session` 单写者校验 + 交接未消费时旧会话 `start` 被拒 |

**诚实边界（必须写进报告，不得夸大）**：

- 确认码存在状态文件里，能读文件的智能体理论上可以自行填入。它防的是**误操作与蒙混**，不是防有意伪造——那等同伪造哈希链，脚本在无签名密钥前提下无法证明"这行字确实是人打的"。gated 模式下控制点是：用户明确授权经可信输入通道（`--user-confirm`）传入、同会话受限整句匹配绑定当前唯一待接任务、跨会话原确认文本/简短确认整句校验、交接只消费一次；放行记录（`by: user_declared`、`verified: false`）进报告供人核对，被检出的状态不得"修好再用"；autonomous 的放行如实标 `by: executor` / `verified: false`。
- 哈希链能检出朴素手工改写，检不出"拿脚本按格式重算整条链"的伪造。
- 本包不能切换模型；模型类别与思考强度只作建议，实际未知可留空，不得伪造实际模型（见第 5 节）。

## 3. 阶段二禁令：只采集，不判定

采集方输出**执行轨迹**，不输出结论。记录形态（JSONL，一行一条）：

```json
{"id": "OBS-1", "tc_ref": "TC-1", "collection_state": "collected",
 "model_class": "fast",
 "action_sequence": [{"step": 1, "action": "click", "target": "保存"}],
 "observed": {"page": "...", "dom": "...", "network": [{"status": 500, "url": "..."}], "console": []},
 "evidence_paths": ["evidence/step1.png"], "lead": null}
```

机械禁令（`python scripts/phase_gate.py scan-collection <records.jsonl>`，有阻断级违规 rc=1；notice 级（疑似线索键）出声留痕但 rc=0（身份键诊断在裁决归因层：重复身份键被引用按 `evidence_ambiguous_id` 阻断，缺 `id` 不在采集层出声），与 `check-adjudication` 的 `ok` 口径一致）：

- 禁判定字段：`verdict` / `judgement` / `conclusion` / `severity` / `defect` / `classification` / `root_cause` / `pass_fail`——**含任意嵌套层**（`observed`/`lead` 值/列表深层同样被拒，`judgement_key_nested`；`observed.network[].status=500` 是可观测事实不受影响）。
- `collection_state` 只许 `collected` / `blocked` / `not_run` / `skipped` / `partial`；出现 `PASS` / `FAIL` / `通过` 即拒绝。
- `collected` 必须附 `evidence_paths`，否则裁决阶段无法复核。
- 新发现的风险线索写 **`lead`**（只含 `suspicion`/`basis`/`where`——校验器实际读的键，不用 `new_lead`），**不得**自行扩写计划或改判用例——走 `amend` 修订申请。申请按 **2.3** 分级：固定授权范围内的只读观察（`readonly_lead`，五项凭据齐备）登记后即可继续；写入、扩权、换环境、超预算、属性未知、凭据不全一律 `scope_change`，先批后动。

**已知盲区**：自然语言观察文本里的判定（"功能看起来正常"）拦不住。发现此类记录按流程缺陷处理，并计入本批次的过程问题。

**收尾消费**：`complete execute --collection <records.jsonl>` 把上述禁令接入执行阶段收尾——有违规即拒绝收尾（修正后再交）。三态口径：提供且合规记 `provided`；文件为空（0 条记录）记 `empty`，与 `not_provided` 同样在裁决终检压「待核实」并留痕（空清单不构成"已校验通过"）；收尾未提供记 `not_provided`，保留受限交付能力。旧批次状态文件无该字段时按原契约披露，不拒绝。

**现场字段信号（S3，可选字段，不要求无关用例填写）**：采集时若现场观察到两类通用信号，可把事实块放进 `observed.field_observations`（`observation_to_lead.py --field-observation '<JSON>'` 已支持，只落事实与 lead，不做判定）：

- `{"kind": "selection", "object_id", "operation", "before", "after", 可选 "settled_after" / "restored_after_wait" / "clear_trigger" / "expected_clear" / "rerun": {"observed": true, "extra_clicks": N}}`：操作前后同对象选择丢失与可核实复跑开销。正常延迟（等待后恢复）与合法清空（显式清空/切换对象）只记关闭理由；只声明丢失未实测复跑开销记待补证；实测到额外操作才带 `impact_observed=true` 进体验建议。
- `{"kind": "rule_hint", "object_id", "hint_text", "hint_source", "expected_fields", 可选 "rule" / "expected" / "readback": {"source", "independent", "scope", "value" 或 "fields", "missing_fields", "evidence"}}`：规则提示与现场读回不全。复用规则-读回裁决的缺口与反证动作；仅有提示或读回不全只记待补证风险（附下一步），不自动报缺陷；完整一致读回关闭。

追查与交付：`python scripts/field_signals.py apply --collection <collection.jsonl> --findings <findings.jsonl>` 从采集字段提取/去重观察并生成带 `signal_ref` 的裁决条目（已关闭信号不生成）；`field_signals.py extract` 查看观察与关闭理由，`field_signals.py check` 核对去向。`check-adjudication --collection` 与正式交付总装会核对每条开放信号是否有去向，未进入裁决交付按 `field_signal_unaddressed` 阻断，仅有提示/推测的待补证信号被直接写成 `product_defect` 按 `field_signal_not_confirmed_defect` 阻断。

**现场采集补接（S3b，可选局部观察接口，默认 `collect()` 保持原轻量输出不变）**：`scripts/browser_observer.js` 另有 `snapshotLocalField(options)` 与 `observeLocalField(options)`（只读显式局部范围，不点击、不注入事件/业务逻辑，不读取输入值/密码/选项或控件原文）；观察器输出 `schema=local-field-observations/1` 的 `fieldObservations`，由 `observation_to_lead.py --observer <observer-field.json>`（或 `convert(..., observer_result=...)`）实际消费，之后仍走上面的 `field_signals.py apply` → `check-adjudication --collection` → 正式交付，不另造流程。宿主可复制触发方式（Playwright Python；仅在本地/已授权的明确范围执行）：

```python
from pathlib import Path
import json
from playwright.sync_api import sync_playwright

OBSERVER_JS = Path("scripts/browser_observer.js").read_text(encoding="utf-8")
def observer_call(page, method, args):
    js = "(async (a) => { const api = " + OBSERVER_JS + "; return await api." + method + "(a); })"
    return page.evaluate(js, args)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("http://127.0.0.1:8000/local-page")          # 本地/已授权页面
    scope = {"selector": "#scope", "objectId": "LIST-A"}    # 明确局部选择器 + 对象标识（可选 objectAttribute，默认 data-object-id）
    before = observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope})
    page.locator("#run").click()                             # 宿主真实操作；观察器不点击
    after = observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope, "waitForStable": False})
    settled = observer_call(page, "snapshotLocalField", {"kind": "selection", "scope": scope, "quietMs": 220, "timeoutMs": 1200})
    observed = observer_call(page, "observeLocalField", {
        "kind": "selection", "scope": scope, "operation": "执行汇总",
        "before": before, "after": after, "settledAfter": settled,
        "rerun": {"observed": False},   # 仅实际复跑并计数后传 {"observed": True, "extra_clicks": N}
        # 仅规则/需求明确该操作就是清空时显式声明 clearTrigger/expectedClear，不凭按钮文案猜意图
    })
    # 规则提示与现场读回（同页 DOM 读回固定 independent=false，不自动关闭；期望字段来自规则/需求原文）
    rule_observed = observer_call(page, "observeLocalField", {
        "kind": "rule_hint", "objectId": "BILL-A",
        "hint": {"selector": ".rule-tip", "source": "页面规则提示条"},
        "expectedFields": ["优惠金额", "剩余额度"],
        "readback": {"selector": "#bill", "source": "同页结算摘要只读"},
    })
    Path("02-execute/observer-field.json").write_text(
        json.dumps(observed, ensure_ascii=False, indent=2), encoding="utf-8")
    browser.close()
```

```powershell
python scripts/observation_to_lead.py --collect <runtime-collect.json> --observer 02-execute/observer-field.json `
  --action-id A1 --tc-ref TC-1 --page-url <同页URL> --evidence 02-execute/evidence/observer-a1.json `
  --class background-noise --out-obs 02-execute/obs-a1.jsonl
```

缺失作用域、快照不稳定/对象标识不一致或复跑计数不完整时，观察器在采集块写入 `uncertainty` 而不把缺失当 0，`field_signals.py` 保留为待补证风险并给出下一步；正常延迟（立即读数丢失、稳定读数恢复）、显式声明的合法清空、完整一致但非独立读回等分别按 S3 既有口径关闭或待补证，不自动报缺陷。

**漏交的补正入口**：采集缺口属 downgrade 档（B1 起允许受限交付、结论上限压「待核实」），而 `complete` 只能调一次——漏交必须能用 `revise execute --collection <records.jsonl>` 补登，否则补正无门。**`--collection` 补正必须带 `--note` 写明依据（B3）**：该入口无需人工放行即可解除采集缺口，note 连同 `{auto: true, basis}` 写进 history 留痕供人核对——**不防有意伪造**，gated 下防线是停会话/新开会话这两个人工控制点，autonomous 路径按脚本实际约束留痕；不占用 `approval`（后者只记人工放行）。补正走与 `complete` 同一套 `scan-collection` 校验（脏记录照拒、空文件照记 `empty`），只解除「采集未校验」这一档缺口，不改变 attack/exploration 各自算出的上限。交接包的 `pending_inputs` 会点名该缺口并给出补正命令（`remedy` 文案与 `check-verdict` 输出的 `limitations[].remedy` 同源，单一注册表 `REASON_POLICY` 承担）。裁决语义口径（`phase-verdict-check/2`）：`verdict_allowed` 仅由 block 档决定（阶段未完成/未批范围变更/交接未消费）；缺证据类缺口（attack/exploration/采集/假设/回归）允许出具结论但上限压「待核实」，`blocking_reasons` 与 `limitations[]`（code/message/remedy/needs_human）分账呈现；模型路由差异与未声明仅进 `warnings`，不压上限。

## 4. 阶段三纪律：只依据实际观察裁决

裁决必须给出：分类、证据引用、依据类型、证据等级。合法依据类型只有观测类：
`observed_ui` / `observed_dom` / `observed_network` / `observed_console` / `observed_screenshot` / `observed_api_response`。

**高风险候选先过独立复核再 accepted**：复核者只接收需求判据、观察证据与复现步骤，不接收根因叙述作为事实；检查项与记录口径见 `finding-triage.md`「高风险候选的独立复核」，复核结果写入既有 `finding-reviews`，不另建评审真相库。

`python scripts/phase_gate.py check-adjudication <findings.json> --require-defect-support` 机械拒绝（新任务必须带 `--require-defect-support`，`complete --phase adjudicate --findings <findings.json> --require-defect-support` 复用同一开关；不传保持历史兼容）：

| 违规码 | 触发条件 | 为什么 |
|---|---|---|
| `no_evidence_refs` | 无证据引用 | 无证据即意见，不是缺陷 |
| `no_observed_basis` | 依据里没有 `observed_*` | 仅凭需求推断或设计稿想象，等于自证 |
| `forbidden_source` | `assumed` / `inferred_from_design` / `script_inferred` / `fabricated` / `script_completed` / `expected_only` | 推断与伪造不得入账 |
| `script_completed_behavior` | `page_behavior_completed_by_script=true` | **禁止用脚本补全或伪造缺失的页面行为**——页面没做的事不能替它做完再报成功 |
| `defect_grade_too_low` | 产品缺陷用 E2/E3 证据 | 模拟/静态扫描只能记"待核实" |
| `defect_not_observed` | 产品缺陷 `page_observed != true` | 页面实际没呈现，就不能判成页面缺陷 |
| `defect_support_missing` | 带 `--require-defect-support` 时确认缺陷未声明 `defect_support` | 预期缺明确规则或可验证业务必要性依据；保留事实并提示补依据或转待确认 |
| `defect_support_incomplete` | `defect_support` 为空或规则/业务必要性依据不全 | 支撑不完整不得按确认缺陷交付；保留事实并提示补依据或转待确认 |
| `defect_support_inference_only` | 支撑声明为仅推断（`kind=inference`/`inference_only=true`） | 推断不可判缺陷；转待确认，建议与风险不受影响 |
| `evidence_unattributed` | 提供 `--collection` 时，引用对应不上任何记录身份键或登记证据文件（全路径/文件名） | 无落点的引用是错账，台账会带走不属于自己的证据 |
| `evidence_ambiguous_id` | 提供 `--collection` 时，引用命中文件内重复的身份键 | 歧义引用无法唯一回链；不得靠同名登记文件回退放行 |
| `field_signal_unaddressed` | 提供 `--collection` 时，现场字段提取的开放信号没有 `signal_ref`/条目引用 | 高价值现场信号不得在交付静默消失 |
| `field_signal_not_confirmed_defect` | 待补证信号（仅提示/推测/读回不全）被直接写成 `product_defect` | 未证实前不得自动报缺陷 |

**诚实性规则（裁决阶段必读，直接写进裁决记录与报告）**：

1. 只依据页面实际呈现的状态判定；页面缺失、加载失败、被拦截、超时，一律按"未观察到"记账，不得推定行为。
2. 禁止用脚本、桩、请求重放补全缺失的页面行为后计为通过。
3. 证据等级必须写实际值（E1 真实执行 / E2 模拟 / E3 仅资产）；E2/E3 不得支撑"产品缺陷"。
4. 采集轨迹与裁决结论冲突时，以轨迹为准，冲突本身作为过程问题登记。

## 5. 结论上限的合并顺序

阶段闸门只约束**顺序与合规**，不产生业务结论。最终技术结论按最严合并：

```
execution_ledger.verdict_ceiling
  = strictest(台账事实上限, adversarial_ceiling, phase_ceiling)
```

`phase_ceiling = "待核实"` 当且仅当：任一阶段未 done、存在**未批准的范围变更修订**（`scope_change`；只读观察 `readonly_lead` 不计）、存在 legacy **同会话放行**（`approval.mode = same_session`；新授权 `same_session_authorized` 不在此列）、交接未消费（`awaiting_session_for` 非空）、执行阶段收尾未交攻击覆盖结论、执行阶段收尾未交探索清单 gate 结论、风险假设未清算或有开放项、回归影响面未评估。模型路由差异/未声明不在此列（仅警告提示）。

执行阶段的 `--exploration`（`complete` 与 `revise` 均支持，参数可**重复传**）可登记一份或多份 gate：被测对象嵌入跨域 iframe、独立核验页在另一域时，单份同源清单无法表达，按域各出一份后用多个 `--exploration` 路径一起登记（单文件含 JSON 数组亦可）。每份清单必须严格同源——跨域混入单份会让视角覆盖跨池互补（一域的记录补齐另一域缺口），属放水旁路，`exploration_state` 直接拒绝。合并口径是取最严 `ceiling`、合并全部缺口（`mandatory_attributes` 逐键取最严）、任一份缺控件遍历即整体缺——不因「其中一份通过」而解锁验收；每份的判定原样记入 `sources` 供追溯。补登属机械结论回填，不改阶段状态、不清除同会话放行等流程缺口。

（发现能力自检产物按需并入裁决披露，见 `discovery-capabilities.md`：跑到则作证据、判断不适用须登记理由；不因未跑自动压上限，仅"声称要覆盖该面却无产物"压档。）

### 5.0 授权模式决定的天花板（开工前先说清，别让用户反复收到「待核实」）

「通过」在有些授权组合下**结构性不可达**，这是数学结果而非执行不力。压上限的典型缺口是 `surface_without_hypothesis`——落在写操作、权限、数据一致性三类风险面，都必须有写授权或第二个账号才可能构造探针。开工前按下表声明本轮天花板，并在报告首屏解释成因：

| 授权组合 | 可达到的结论上限 | 说明 |
|---|---|---|
| 只读 + 单账号 | **待核实** | 写/权限/一致性三类风险面无法构造探针，跑再多只读探针也抬不起来 |
| 只读 + 多账号 | **待核实** | 跨账号隔离可测，但写操作与状态迁移仍不可达 |
| 写授权 + 单账号 | **待核实** | 写与状态可测，跨账号/租户隔离仍是缺口 |
| 写授权 + 多账号 + 可回滚数据 | **可能通过** | 三类风险面均可构造探针；仍须过攻击覆盖与对抗门禁 |

完整验收只在发起、S1→S2、S2→S3 三轮接收用户决定。S1 汇总授权缺口，用户在进入 S2 时明确批准的对象、角色、环境、动作、上限和清理条件仅本轮有效；写前逐次核对，不重复问。放行码不授权写入。需要额外许可的动作停做，继续独立项；不得绕过阻塞校验或在 S3 补执行。无法合法交接时交付受阻说明，不冒充已完成。

### 5.1 两套状态枚举的映射（口径不同，不得混用）

| 采集记录 `collection_state` | 执行台账 `status` | 语义 |
|---|---|---|
| `collected` | `PASS` / `FAIL`（**裁决阶段**才能定） | 已观察到结果，采集阶段不写判定 |
| `partial` | 不直接对应，按实际观察记 `PASS`/`FAIL`/`BLOCKED` | 部分完成，缺的部分须补或登记缺口 |
| `blocked` | `BLOCKED` | 被前置条件阻塞 |
| `skipped` | `SKIPPED` | 主动跳过并写明理由，不计覆盖 |
| `not_run` | `NOT_RUN` | 未执行 |

规则：采集阶段只允许左列；右列只能由裁决阶段依据证据落定。两套枚举**不互相推导**——`collected` 不是 `PASS`。`execution_ledger init --phase-state <state>` 会把这几项写入 `baseline.gate_precondition`；不传该参数时**不拒绝建账**，但该缺口逐项记入 `baseline.missing_inputs` 并把 `summary` 的 `verdict_ceiling` 压"待核实"（`gate_precondition` 结构不变，便于存量批次复跑）。

## 6. 常见错误与处置

| 错误 | 后果 | 正确做法 |
|---|---|---|
| 采集阶段顺手写“通过/失败” | 快模型的误判直接变成结论，方案的核心收益被抵消 | 只记 `observed` 与 `collection_state`，判定留到裁决阶段 |
| （gated）同会话未经明确授权就想推进下一阶段 | 没有用户明确授权，阶段放行不成立 | 阶段结束 `checkpoint` 后，由用户明确授权原话同会话 `resume`（跨会话则原确认文本/任务号+阶段+正确码），再 `start` |
| 同会话授权说了疑问、否定、引用示例、残句（如“确认2阶”）或泛泛“继续” | 不构成明确授权，`resume` 拒绝且不改状态 | 用完整授权句（如“我授权你在当前会话执行第二阶段”“继续执行第二阶段”或“确认进入第三阶段”），显式传入原 session；确认码不需要重输 |
| 跨会话忘了原确认文本/写错码 | `resume` 因确认文本不匹配被拒（rc=2），流程停住 | 打开 `handoff/handoff-<phase>.md` 原样发出，或用“任务号+目标阶段+正确确认码”整句 |
| 跨会话复用已用过的会话标识 | 被拒：“已使用过” | 跨会话每个阶段用新的会话标识（SESS-2/3…）；同会话可沿用已绑定会话 |
| 模型与建议路由不同或未填写 | 仅 warnings 可见，不阻断、不压上限 | 无需伪造模型或强度；必要时用 `ack-routing` 留痕说明 |
| 用“页面应该有”填缺失证据 | 盲测里“帮页面把测试做完”的同型错误 | 记 `blocked` / `not_run`，在报告中列缺口 |
| 阶段完成但台账不传 `--phase-state` | 阶段闸门形同虚设 | 建台账时显式传状态文件，报告引用 `phase_state` 字段 |
| 交接产物写占位路径（`D:/不存在/review-result.json`） | 规划阶段等于没做，却显示"已放行" | `submit` 会逐条校验文件存在且为绝对路径，缺三件直接拒 |
| 风险假设只在报告里写"应该没问题" | 假设既不验证也不登记缺口 | 写进 `assumptions.json`，`result=open` 的项会压上限并要求复测或转为风险条目 |
| 有变更但不列回归候选 | 破坏旧功能无机械要求 | 交 `regression.json`：候选带 `basis`，或写 `no_impact_reason` |
| 计划外发现一律按"要扩范围"走审批 | 如实登记只读线索比先做后说更糟，登记行为反被惩罚 | 按 2.3 分级：只读观察（`readonly_lead`，凭据齐备）登记后即可继续；确有写入/扩权/换环境才走 `scope_change` 先批后动 |
| 只读观察只写 `path_type=positive` 或"看着像只读"就放行 | 凭据不足的只读申报放行 = 先批后动变先做后说 | `readonly_lead` 须五项凭据齐备；`path_type`、HTTP 方法、"未看到写操作"单独都不算凭据，缺任一项从严归 `scope_change` |
