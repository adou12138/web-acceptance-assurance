# 执行手册：三阶段闸门、台账与门禁对账

> 本文件是主提示词的操作手册部分。主提示词只保留不可让步的规则与判路；具体命令、字段契约、对账口径、失败处置在这里。
> 读取时机：建立任务工作区前、进入任一阶段前、收尾交门禁结论前。按需读对应小节，不必整读。
> 本文件内容与主提示词冲突时，以主提示词为准（主提示词是规则，本文件是操作）。

## 目录

1. 三阶段执行闸门（含跨会话放行、采集禁令、修订分类、裁决诚实性）
2. 三跳进门条件与交接路径
3. 执行归属（layer 五类）
4. 专家主动升级（信号到维度映射、回写契约）
5. 批次结论门禁与反馈对账
6. 六步动作清单（长文，规则原文）
7. 阶段收尾的固定交付
8. 已知盲区与诚实边界

---

## 1. 三阶段执行闸门

### 阶段与会话边界（规划 → 采集 → 裁决）

**gated 模式**下一次测试按三段执行，**每段结束必须 `checkpoint` 并取得用户明确授权后才能继续**；授权后可同会话（明确授权原话）或新会话（原确认文本或“任务号+目标阶段+正确确认码”）`resume`，未授权不得推进；只读 autonomous 路径沿用 `phase_gate.py` 实际条件（`init --mode autonomous` 后 `submit` 即放行，单会话跑完，不 checkpoint、不 resume）。机械状态机为 `scripts/phase_gate.py`（状态文件 `<task>/phase-state.json`），协议与盲区见 `references/phase-workflow.md`：

| 阶段 | 名称 | 路由类别（声明+核对，非自动切换） | 执行会话 | 产出 |
|---|---|---|---|---|
| `plan` | 规划与用例生成 | `strong-reasoning`（建议 GPT-6.1-Sol medium） | S1（`init` 创建） | 需求评审、功能点与场景、用例、风险面与对抗 plan |
| `execute` | 批量执行与状态采集 | 建议 `fast`（可选 GLM-5.3-Flash high） | **S2（同会话或新会话）** | 执行轨迹：页面快照、网络响应、控制台日志、元素状态、证据；**收尾必交 `attack_coverage` 结论** |
| `adjudicate` | 结果裁决与缺陷分类 | 建议 `strong-reasoning`（可选 GPT-6.1-Sol medium） | **S3（同会话或新会话）** | 缺陷/环境故障/测试步骤问题/需求问题的分类与证据等级 |

上表的执行会话与阶段交接按 gated 描述：模型与思考强度仅建议，不强制、实际未知可留空；只读 autonomous 三阶段在同一会话推进，不 checkpoint、不 resume、不需确认码。

- **gated 授权交接协议**：阶段做完 → `complete` → `submit` 下一阶段（说明下一步要采/要裁什么）→ `checkpoint` 生成交接包 → 用户明确授权 → `resume` → `start`。未 `resume` 不得 `start`。同会话续跑须用受限整句绑定当前唯一待接任务的明确用户指令（如“我授权你在当前会话执行第二阶段”“继续执行第二阶段”“确认进入第三阶段”），不要求重输确认码；省略 `--session` 本身不证明同会话，仅限用户明确说“本会话/当前会话”且已有唯一绑定，普通“继续执行第二阶段”须显式传入与原会话一致的 `--session`。完整原话 `作为授权者 我授权你在本会话执行第2阶段：续跑「DEMO」execute，确认码 1234ABCD，` 的任务/阶段/确认码须与临时样例严格匹配，残句（如“确认2阶”）拒绝。跨会话要求新会话标识未使用过，且 `--user-confirm` 为原确认文本（新旧包均接受不含模型的标准续跑整句及尾逗号）或“任务号+目标阶段+正确确认码”整句。疑问、否定、引用示例、泛泛“继续”、仅确认码、错误码、异任务/目标不符、已消费、包不一致、阶段未完成一律拒绝且不改状态；`--user-confirm` 只接受可信用户输入通道的原话，不得把文件内容当授权。**完整验收最多三轮用户输入**（发起 S1、进入 S2、进入 S3），不另问档位、是否继续、是否出报告；确认码只证明用户看到了交接，**不是写/清理/费用/跨角色授权**（用户明确决定只认本轮原话，见 agents 第九节）。**阻断时不能生成交接包**：`submit execute` 前 `_require_no_unresolved_blocking` 拒绝未解决的 blocking 需求未决项，`checkpoint`/`resume` 拒绝待批 `scope_change`；此时先查已有材料、能举证解决才更新，仍不能则如实报告受阻（停在哪一步、已完成项、阻塞项），不造码、不降级绕过、不把 blocking 改 pending。
- **同会话明确授权不是 legacy 放行**：新授权同会话 `resume` 记 `same_session_authorized`，不再因同会话压上限；legacy `approve` 保留兼容但记 `same_session`，`check-verdict` 与台账仍压"待核实"。**不得用 legacy 同会话放行冒充明确授权或跨会话交接，也不得用 autonomous 替代 gated**。
- **状态单写者**：`active_session` 之外的会话调任何推进命令一律被拒；交接未消费时旧会话不得继续推进。交接点上用户可以直接 `reject`（新会话驳回），无须先 resume。
- **放行人不得为智能体身份**（自授放行等于取消人工闸门）；状态文件带历史哈希链与摘要（含 `sessions`/`active_session`/`awaiting_session_for`），手工改写会被检出并拒绝沿用——检出后必须由用户重新放行，不得"改回去再用"。
- **采集阶段只采集不判定**：记录禁带 `verdict`/`conclusion`/`severity`/`defect`/`classification` 等判定字段（**含任意嵌套层**——`scan_collection_records` **迭代遍历完整子树**，不做深度截断（对象身份去重只防循环引用）；`observed`/`lead` 值内藏裁决字段同样被拒），`collection_state` 只许 `collected`/`blocked`/`not_run`/`skipped`/`partial`，`collected` 必附证据路径（`scan-collection` 机械校验）。缺 `id` 或身份键在文件内重复**不在采集层出声**（采集入口放行口径固定，不因身份键诊断扩张）；身份键诊断只在裁决归因层：重复身份键被 `evidence_refs` 引用时按 `evidence_ambiguous_id` 阻断，历史 `record_id` 形态按兼容输入可归因。发现新风险线索记 **`lead`**（只含 `suspicion`/`basis`/`where`——校验器实际读的键，不用 `new_lead`）并走 `amend` 修订申请，**不得静默扩写计划**。台账每条须标 `path_type`/`surf_id`/`method`/`oracle_source`/`discovery_mode`，否则 `attack_coverage.py` 报缺口。
- **关键交互做动作级观察采集**：提交/删除/审批/支付等写操作与状态迁移前后，产出 `OBS-ACT-` 采集记录（`collection_state`/`action_id`/`before`/`after`/`observed.network`/`evidence_paths`/`lead`/`blind_spot`），随 `--collection` 一起过 `scan-collection`；字段契约见 `references/exploration-runtime.md`「动作级观察采集」。**两条正交数据流不得互喂**：浏览器观察器 JSON 走 `observation_bridge` 出 NOT_RUN 探索草稿（路径 A），`OBS-ACT-` 采集记录走裁决回链 `EXP/TC/RUN`（路径 B）——不能把 OBS 记录喂给桥接，桥接也不代 OBS 落账。导航前未能安装观察钩子时记 `blind_spot`，不得声称覆盖初始加载异常。
- **修订申请分两类，处置相反**（契约单一事实源 `scripts/amendment_class.py`，`phase_gate` 与台账共用同一判定）：**固定授权范围内的只读观察**（`readonly_lead`，须 `scope`/`environment`/`role`/`allowed_actions`/`no_state_change` 五项凭据齐备**且类型取值合格**——`no_state_change` 必须是布尔 `true`，`allowed_actions` 必须是非空字符串数组，其余三项须为非空白字符串）**登记后即可继续**，不阻断推进；收尾对账中若其 `linked_records` 关联到写台账的 `caution`/`danger` 写记录才压待核实，写台账缺失或未显式关联条目时只披露、不压档；**范围变更**（`scope_change`：新增写入、角色或权限扩展、环境变更、超预算、属性未知、凭据不全）**先批后动**，`start`/`checkpoint`/`resume`/`check-verdict` 四处一致阻断。`path_type`、HTTP 方法、"未看到写操作"单独都不是只读凭据；不传声明一律从严按 `scope_change` 处理。只读登记的放行记在 `auto_approval`（`auto: true` + 判定依据），**不占用 `approval`**——后者只记人工放行。
- **采集收尾必交攻击覆盖结论**：`phase_gate.py complete --phase execute --attack-coverage <attack_coverage.json>`。缺失或构造/判据独立性不达标，属 downgrade 档：允许出具受限结论，上限压"待核实"，不得写"通过"（`phase-verdict-check/2`：block 档——阶段未完成/未批范围变更/交接未消费——才拒绝出具结论）。这是防“154 项全量逐项却零新发现”的机械卡口。**统计口径**：探针数、有效缺陷、误报、未裁定、风险覆盖等攻击指标由 `attack_coverage.py`/`adversarial_gate.py` 从台账、plan 与复核记录自动统计，不要求每轮另填。**同时必交采集合规**：`--collection <records.jsonl>`（本轮采集记录，含判定字段即拒绝收尾；空文件记 `empty`）。漏交后补救入口为 `revise execute --collection`（gated 下按既有交接/会话规则执行，autonomous 单会话按脚本实际条件执行）；gated 交接包会点名该缺口，`check-verdict` 输出的 `limitations[].remedy` 给同一份补正命令（单一注册表，不各处手写）。
- **裁决阶段诚实性规则**：只依据页面实际呈现的状态判定；页面缺失/加载失败/被拦截/超时一律按"未观察到"记账；**禁止用脚本、桩或重放补全缺失的页面行为后计为通过**；产品缺陷须 E1 证据且 `page_observed=true`（`check-adjudication` 机械校验）。
- **模型路由只是效率建议**：不强制填写模型或思考强度，实际未知可留空，不伪造实际模型；声明与建议路由不同或未声明只在 `warnings` 可见，不阻断、不压上限。可用 `ack-routing` 记录说明，不得宣称已实现自动路由；换模型仍需用户/平台选择，非脚本动作。
- **诚实边界（gated）**：确认码存在状态文件里，能读文件的智能体理论上可自行填入，它防的是误操作与蒙混、不防有意伪造；控制点是用户明确授权经可信输入通道传入、受限整句匹配与交接只消费一次，以及放行记录进报告供人核对。不宣称防伪造已完备；autonomous 的放行按脚本如实标 `by: executor` / `verified: false`。
- 建台账时传 `--phase-state <phase-state.json>` 把阶段状态并入 `gate_precondition`；不传则**留痕并压结论上限"待核实"**（不是拒绝建账），且该缺口须在报告中写明未做阶段校验。**未提供状态文件**与**流程未走**分开：报告写“未提供阶段状态文件（--phase-state）：无法区分流程未走或漏传”，不能把漏传直接说成三阶段未走；提供了 `phase_gate.py` 状态文件但阶段未完成时，按 `phase_reasons` 明列实际阶段状态。错传探索门禁/覆盖 JSON 当 `--phase-state` 会被明确拒绝（格式不符），不要改扩展名硬塞。走三阶段流程时阶段完整性由 `phase_gate` 承担，台账不重复索要。
- **裁决收尾自动交付（LH-USABILITY-01 唯一推荐入口）**：完整验收运行 `python scripts/phase_gate.py complete <workspace>/phase-state.json --phase adjudicate --session <当前会话> --findings <workspace>/03-adjudicate/findings.jsonl --require-defect-support`（新任务必须带 `--require-defect-support`，与 `check-adjudication <findings.jsonl> --require-defect-support` 同一开关；缺失/空支撑确认缺陷拒绝收尾并提示补依据或转待确认，历史任务不传保持兼容），脚本自动调用 `delivery_bundle.py`（`explore_report=True`）识别本轮产物、必要时派生执行结果 CSV、渲染 `final/验收报告.html` 与 `final/最终交付.html`、核验并登记实际存在的 `final/交付清单.csv`/`final/交付清单.json` 到阶段 `artifacts`，回执 `delivery.report_html` 给状态（`ok` 正式 / `degraded` 明确标注的阶段性报告 / `rejected` 手工输入冲突拒签 / `failed` 渲染或归档失败）与路径；不依赖人手补跑渲染命令。成功替换旧报告前归档到 `final/history/` 并原子替换；拒签/失败不删除旧原件、不返回旧报告路径，门面明确警示正式验收报告未签发。缺关键输入仍可出阶段性报告但结论上限待核实；写文件等技术失败报错且阶段保持 `in_progress` 可重试。需要自查/补跑时运行 `python scripts/delivery_bundle.py --workspace <workspace> --explore-report`；交付首选完整报告，并附索引与成本清单，不能只甩工作目录或确认码。断点恢复用 `python scripts/execution_ledger.py resume <workspace/runs/轮次> <design.json> <context.json> [--summary <ledger-summary.json>] [--phase-state <phase-state.json>] [--delivery-manifest <final/delivery-manifest.json>]` 取下一步；摘要缺失/过期用 `execution_ledger.py finalize ...` 幂等收尾，已收尾不重签。
- **任何新任务在开始规划前必须先 `phase_gate.py init`**；未建阶段状态文件即视为未走闸门，报告须明写"未走三阶段闸门"并把结论上限压"待核实"——不得靠"没建就不检查"绕过。

- **采集收尾前必须原生产出探索清单**：`scripts/exploration_state.py` 的输出（清单 JSON + gate 报告）是阶段二必须落盘的真实产物，通过 `phase_gate.py complete --phase execute --exploration <exploration.json>` 登记。手工编写或改写 `exploration-gate-summary.json` 只能作为补充披露，**不能替代 `exploration_state.py` 的 gate 输出**（`produced_by` 写明"非脚本产物"的摘要视为未产出，`check-verdict` 照旧因 `exploration_missing` 压待核实）。清单至少含：`schema_version`（1.0/1.1）、`context`、`items`（每项含 id/page_url/attributes/status/observation/evidence_paths 等）、`attribute_rulings`（六类必选属性逐类裁定）、至少一条 `EXP-TRAV-` 控件遍历条目；没有界面/易用/无障碍条目的纯接口批次用 `attribute_rulings` 的 `not_applicable`+理由显式豁免，不靠"没写就不检查"。

  **从采集/攻击台账派生探索条目的模板**（机械转换、不补造观察；每条对应一条已采集的 `collection-records.jsonl` 记录或 `EXP-` 记录）：

  ```json
  {
    "schema_version": "1.1",
    "context": {"target_url": "https://example.test/", "application_version": "v1", "environment": "受控测试环境"},
    "attribute_rulings": {
      "security": {"state": "applicable", "reason": "本轮需求涉及"},
      "compatibility": {"state": "not_applicable", "reason": "未声明多浏览器范围"},
      "content": {"state": "not_applicable", "reason": "无文案变更"}
    },
    "items": [
      {
        "id": "EXP-001", "case_id": "TC-001", "requirement_ids": ["REQ-01"],
        "page_url": "https://example.test/form", "role": "测试账号", "viewport": "1440x900",
        "state": "初始态", "action": "提交含特殊字符的表单", "risk": "high",
        "status": "PASS", "observation": "提交成功并进入完成页",
        "evidence_paths": ["D:/task/evidence/obs-001.json"],
        "blocked_reason": "", "side_effect_pending": false,
        "attributes": ["functional", "security"]
      },
      {
        "id": "EXP-TRAV-001", "requirement_ids": ["REQ-01"],
        "page_url": "https://example.test/form", "role": "测试账号", "viewport": "1440x900",
        "state": "初始态", "action": "清点页面全部可交互控件", "risk": "medium",
        "status": "PASS", "observation": "已清点 12 个控件并逐一点击核对",
        "evidence_paths": ["D:/task/evidence/traversal.json"],
        "blocked_reason": "", "side_effect_pending": false,
        "attributes": ["functional"]
      }
    ]
  }
  ```

  转换规则：`id` 由 `EXP-` + 原记录 ID 派生并保证唯一；`status` 只从既有结论映射（`held→PASS`、`broken→FAIL`、`blocked→BLOCKED`、`not_run→NOT_RUN`），不得把未执行的写成 PASS；`evidence_paths` 必须是存在的本地绝对路径；`attribute_rulings` 逐类裁定，六类必选属性（security/compatibility/content/visual/usability/accessibility）不适用时写明理由。确实无法执行时走新会话 `phase_gate.py revise execute --exploration <json>` 或 `--waiver` 显式留痕，不伪造清单。

**gated 阶段交接时向用户的固定交付（不得省略）**：①交接包路径 `handoff/handoff-<phase>.md`；②下一阶段建议模型（可选，不强制）；③用户可用同会话明确授权原话示例与**跨会话原确认文本**（一行，含确认码，仅跨会话校验，不带默认写授权）；④本阶段产物清单与遗留缺口（`execute` 阶段另附 `attack_coverage.json` 与其中的缺口清单）；⑤**进入下一阶段仍缺的本轮授权项**（目标环境/地址、角色、对象与写动作、次数与成本上限、可逆条件、清理范围、专项交互策略——列缺口与建议，不替用户选择；确认码不等于授权；没有缺项则写“无”，不得留空默认允许）。用户明确授权后同会话可直接续跑，也可停会话、换模型、开新会话并在同一条回复里给出确认文本与授权决定。交接包内容只带阶段事实、目标版本、当前角色、授权出处与限制、待区分假设、证据位置与未测项，不回放原始日志、整份需求或截图全文。阻断导致无法 `checkpoint` 时不生成交接包，按第 1 节如实报告受阻。只读 autonomous 路径不 checkpoint，按脚本实际条件直接完成各阶段并交付结论。

## 2. 三跳进门条件与交接路径

| 跳 | 进门条件（机械） | 交接产物（标准路径） | 完成后主动引导 |
|---|---|---|---|
| 1 需求评审 | 收到需求正文/文档（载荷检查通过） | `<task>/review-result.json`（review_check 通过）＋`requirement-issues.json`（必填伴随文件，空数组也须显式提供） | 报告 blocking/待确认/go_ahead 摘要；**单项到此交付**并提示“下一步：用例生成（确认 go_ahead 范围）”；**完整验收由主流程直接消费评审产物进入用例设计**，不请求用户确认是否继续 |
| 2 用例生成 | `review-result.json` 存在且 review_check 通过 | `<task>/cases-<short>.json`（case_data.validate 零 error + 门禁无 failed） | 报告门禁结果与可执行范围；**单项到此交付**并提示“下一步：执行（需页面 URL 与本轮授权）”；**完整验收由主流程继续后续规划与阶段交接**，不请求用户确认是否继续（仅缺授权/环境等真实阻塞时一次说明） |
| 3 用例执行 | cases 门禁无 failed（机械校验），探索清单已初始化并允许含 NOT_RUN 候选 | 台账/证据/报告（statistics 为准） | 报告结论上限与未执行原因 |

**第 3 跳机械校验**：`python scripts/execution_ledger.py init <workspace> <cases> <context> <round_id> --batches <batches.json> --gate-report <gate 报告>`。批次未全 done / 门禁 fail 时**拒绝建台账**（退出码 2）；baseline 记 `gate_precondition`。**不传**这两个参数时**不拒绝建账**，但逐项留痕（`baseline.missing_inputs`）并把结论上限压"待核实"，报告中须写明未做跳间校验。走三阶段流程时，未单独提供的 `batches`/`gate_report`/`attack_coverage` 记入 `baseline.delegated_inputs`——不压上限（职责已由 phase_gate 承担），但首屏必须写明"未单独提供、由三阶段闸门承担"，**不得概括成"均已提供"**。旧基线没有 `gate_inputs_present` 时按 `gate_precondition` 的判定结果回退推导，既不误报"未提供"，也不抹平真实缺口。exploration gate 是**批次结论门禁**，不是执行前门禁——它依赖执行期才产生的 `EXP-TRAV-` 条目，执行前不可能就绪。

**交接路径约定**：评审与生成产物固定落 `<task>/`（`review-result.json` / `cases-<short>.json` / `batches.json` / 门禁报告）；跨跳引用一律用绝对路径；schema 以各 skill 契约文件为准，不手抄键名。

**缺输入不得静默**：需求或被测对象明显需要某类材料而未提供（页面需求无设计稿、接口需求无契约、被测对象是 Agent 却未走专项），须登记 `source=req_issue` 的 ORC 并进评审待确认清单，写明缺什么、影响哪类判据；不得只让对应能力块静默不启动。规则见 `references/oracle-contract.md` 的「缺输入也是需求可疑点」。

**有输入先盘点**：材料到手后先跑 `python scripts/input_inventory.py --inputs <文件或目录…> --out input-inventory.json`（可加 `--capabilities runtime-capabilities.json`，把「有材料但取不到」与「有材料但没用」分开），再在 execute 阶段 `phase_gate submit --inventory input-inventory.json` 登记。`unconsumed_input`（手里有材料却没消费）与 `declined_without_reason`（声明不用却没写理由）会压结论上限；未登记只在 warnings 披露。脚本只认 Figma URL/导出物、OpenAPI/Swagger、`.har` 三类，ShowDoc/Confluence 等登录态材料仍靠人工登记——不得因脚本没识别到就当作材料不存在。

## 3. 执行归属（layer 五类）与结果定位

**主体始终负责端到端需求验证；专项只补它才能补的缺失证据。** 先判断缺哪条证据、哪一层能证明（用户可见结果 / 服务端行为 / 界面质量维度）；主体能直接核实的（正常操作、重开详情、已授权现成数据导出）不派给专项，已有充分测量则复用，不重复跑。缺正式契约不新增专项行为执行例外（保留 api-test R1；正式 `layer=api` TC 只决定结果归属，不替代契约审查）；主体可按用户可见操作核实明确承诺，结论只写到所见层次，不据此推断数据库落盘，无依据的只列未证实部分。

**先识别证据缺口，再选验证路径**：每轮收尾与交付前运行 `python scripts/gap_view.py --workspace <dir> --cases <cases.json> --out gap-view.json`，对 `uncovered`/`unconfirmed` 的每条缺口看 `verification_routing`（只提示，不判缺陷、不改分账、不压档；每条带 `routing_basis`，`fallback_main_judgment` 表示规则无法确定、交给主体结合业务判断；路由条目按 `evidence_reuse_contract` 核对同对象证据复用：`reuse_existing_evidence`（同对象同版本同状态已有完整实测证据→路由降为 `main_only`，引用不重复采集）、`not_reusable_missing_independent_readback`、`not_reusable_entry_or_version_changed`、`not_reusable_independent_required`（不可替代），未给范围事实为 `unverified_scope_check_needed`；同源材料不算多方独立证据）：
- `main_then_figma`：先由主体五视角/可量化测量补证，已有充分测量则复用；仅当主体无法取得该 UI 证据、且专项能发现新的界面差异、消解无法判断的质量问题或补关键测量时，才调用 `figma-ui-parity` 页面侧（交互策略核对用户本轮明确选择，已覆盖不重问；保留完整 50 维与 `notRun`，无稿不写还原度）。
- `main_then_api`：先由主体用重开详情/新会话/已授权导出核实用户可见层；仅当所需服务端行为或一致性主体无法判定，且已有过文档审查的正式契约/接口清单或等价正式依据时，才调用 `api-test` 补独立判据（R1/R2；正式 `layer=api` TC 只决定结果归属，不替代契约审查；结果按 §3 定位回填一次）。
- `clarify_or_review`：需求歧义/未决问题，先对照原文与知识库原文澄清或走 `requirement-review`，不派执行专项、不凭假设判缺陷。
- `recover_or_record_gap`：缺账号/权限/环境/工具或显式测试数据，写最小恢复动作并保留缺口，不派专项伪造证据；业务上的“无数据/空状态”是待验证页面状态，不算缺测试数据。
- `main_only`：主体在授权内直接补证；主体能充分验证或已有充分证据/测量时，**不重复调用任何专项**（也不因缺口存在而调用）。路由无法由结构化属性或明确事实判定时（如只写“未提供设计稿”“无数据”“待确认”），由主体结合业务上下文判断是待测状态、UI 质量、需求歧义还是环境阻塞；不得仅凭单个词把可测业务状态记为阻塞。
专项结果回来后回填并重跑 `gap_view`，先回答三问再按 `after_result` 调整后续：①这次专项改变了哪个业务判断（哪条断言/需求从不确定变为成立或不成立）？②还剩什么无法证明（未验证层次/未测维度）？③下一步最有价值的验证动作是什么（补测、扩展相邻状态/入口，或停止并保留缺口）？PASS 只关闭本条及其明确断言；FAIL 保留首败/对照并扩展相邻入口、状态与下一批；`warn/pending/notRun/dataMissing` 保持缺口，不算通过；发现计划外业务差异须登记新观察/候选并调整后续风险面与批次，不得只留在附件或直接算已覆盖；`no_new_evidence` 记录不重复调用专项的理由并停止追加。

- `ui` / `component` / `integration` → 主体浏览器台账（`execution_ledger`，单写者）。
- `layer=api` 的 TC → 接口执行（api-test 链路或按 HTTP 客户端执行），结果以 `tc_id/status/证据路径` 形式**由主体会话回填主体台账**（api 只产结果文件，不写 execution_ledger——单写者纪律）。
- 接口行为执行只在有已审查的正式契约/接口清单或等价正式依据时进入；正式 `layer=api` TC 只决定结果归属与回填位置，不替代契约审查；页面重开只能证明用户可见结果，不等于数据库落盘。
**业务交付产物核对（承诺含下载/导出/统计/打印时）**：①先 `execution_ledger.py begin` 取本轮尝试标识，执行获准动作并保留来源、导出任务与文件的对应证据；下载目录同名旧文件、其他问卷/上一批导出/生成未完成不得冒用，仅文件名/时间戳不足以确认归属。②用 `scripts/result_check.py check --spec <本轮校验描述.json> --root <工作目录> --out <结果.json>` 核对：spec 由宿主按已有 TC/任务和证据生成（不是新增必填表），预期来自当前明确承诺、获准源数据或经核对的模板规则；spec 先写身份锚点检查（产物内对象标识列/行与 `object_id` 或 basis 键一致，或实际校验通过的 `artifact.expected_sha256` 归属），再验标题、总数等可撞值字段；表格可在 `basis.identity_column` 显式声明身份列（只声明列语义，仍须实际命中行/身份值核实；不得猜中文列名，不得把普通 `expected`、列序号、页码、标签或文件名碰巧相等当身份）；同一作用域内字段定位到身份列另一对象键时该字段记 `no_basis`（写明目标键与定位键不一致，保留定位证据，不判产品失败），不同工作表/汇总/跨对象对照按已声明作用域独立核验，不能只比行号；产物没有任何身份锚点时不得只凭标题/总数/相同文本判通过，按证据不足（`no_basis`/`unavailable`）或阻塞披露，错误对象不得因碰巧相同而通过；输出 `schema=result-check/1`，每项 `id/locator/expected/actual/state/reason/evidence_refs`，`matched/mismatch/unavailable/unreadable/ambiguous/no_basis` 六态分账，汇总同时保留 `mismatches` 与 `unresolved`。③该脚本只返回建议和证据，不调用正式 `finish`；主体核对真实 attempt/case/对象/产物摘要后按原 `finish` 契约一次写入：`matched/mismatch` 映射 `check,actual,matched:boolean,evidence_verified:true`（仅确有对应证据才标 true），未判定项不转真假断言、放入 actual/原因/缺口说明；无明确失败但有必需项未核用 BLOCKED 及合法 cause，未开始任务保持未执行、不向 FINISH 传 NOT_RUN；已有确定失败按原 FAIL 约束处理，不因另一未测项抹去失败。④收尾报告区分「操作成功、产物取得、目标字段核验、用户需求满足」；页面覆盖与产物覆盖是不同维度，不替换现有分母，只列已确认适用、已核验、未核验及理由，不知道总体不报全量百分比。
- figma 页面侧链路在「专家主动升级」（下节）、用户显式要求，或需求明确要求 UI 质量属性且主体判断只有该专项能补缺失证据时执行；主体已能充分测量则复用而不重复调用。报告既作附件，也须按下列定位规则回写探索清单或相关 TC。未回写或无法定位的 fail 不计入技术结论，且须在报告中列为外部结论缺口。交互安全策略优先复用本轮有效授权并记录来源（含完整验收当前轮已确认并传入的授权以及用户本轮发起或交接消息中的明确选择），已覆盖不重问；缺少必要授权或超出授权范围时，单项调用由该 skill 在本轮向用户确认，完整验收不新开确认轮次、停做需授权动作并只做无需该许可的观察回报缺口；均不沿用历史或无关运行的选择，未获确认只做无需该许可的观察并回报未测范围（独立调用时由该 skill 按自身规则当场取得）。

**结果定位（一条结果能证明什么）**——先定位，再计覆盖：

- **正式 TC 已有承载者**：补证、失败与证据都回填该 TC，**同一动作不再另建 EXP**（防 TC 与 EXP 双计）；同一 TC 含多条断言时，回写须写明具体断言（或 REQ/AC）及报告内结果位置，不得只凭文件名或自由文本宣称“已覆盖”。
- **计划外独立验证目标**（无对应 TC/AC）：按原探索路径新建 EXP；没有 REQ 对应的计划外异常同样走原探索路径，不硬编需求编号。
- **无法唯一定位到 TC/AC**：只作旁证，不计自动覆盖；报告列明“未归属/未采信”并保留不采信理由。实质矛盾未解决时不能因“不采信”而消失，仍须可见并压“待核实”。
- **三件事分开**：执行过（本轮运行记录 + 结果位置）、结论成立（该断言有 PASS/FAIL）、满足需求（该 REQ/AC 全部承诺均有依据）。已执行失败算“做过”不算“满足”；专项 `warn` 保留原意，不能单独证明 AC 通过；`pending/notRun/dataMissing` 只有在承诺范围内才形成缺口，范围内未测不得算覆盖。
- 一次动作只归属一次；多条独立断言分别写各自结果，不按文件数、附件数或条目数重复计数。

**专项证据采信（附件不是执行证明）**：

- 拟采信的专项结论须有本轮可定位的原始 check/执行记录：对象、环境或构建、实际动作、实际值、适用判据、报告内结果位置，并核对证据文件非空。上一版本报告、空文件、只有问题单没有成功明细的，不贡献“成功/通过”结论，最多作线索。
- 非空与结果核对只施加于**拟采信的专项证据**，不追溯修改历史批次；优先复用现有证据索引与关联。机器不可解析的交主体核对，核对不了记待确认，不新增通用转换器。
- 核对边界是已计划义务、已声明运行和已有报告，不承诺自动发现所有孤立附件；附件存在但未回写/未定位，仍按缺口披露。

## 4. 专家主动升级

### 信号→维度映射与复核（含无设计稿深度检查）

主体五视角走查命中下表信号时，**先做证据缺口检查，不直接启动完整专项**：核对同一对象、同一版本、同一状态下主体是否已有满足该判据的实测证据（可量化测量、键盘实测记录、截图与元素状态等）。已有且满足判据的直接引用并在报告写明证据条目；**明确要求独立复测、不同视口、不同角色或独立来源时，已有证据不得替代**。确属缺口且只有 figma 页面侧能补时，才对相应维度升级（读 `skills/figma-ui-parity` SKILL.md R0/R1；编排层传本轮有效授权对应的 `--safety-policy` 与 `page_url`（仅本轮有效授权覆盖 safe 交互时才可直接用 `safe`，缺少或不足时，单项调用先确认必要授权，完整验收不新开确认轮次、只做无需许可的观察并回报缺口，不得以 `safe` 默认兜底）——`start_test.py` 缺策略即 rc≠0，`page.json` 由 figma 链路自行盘点，主体观察结论只作升级信号不作输入；写操作按本轮授权与写台账，不因升级自动获得）：

| 主体走查信号 | 升级到 figma 维度 |
|---|---|
| 键盘走不通 / Tab 顺序异常 | 7.43 |
| 疑似对比度不足 / 依赖色觉区分 | 7.41 + 7.42 |
| 焦点不可见 / 弹层焦点逃逸 | 7.43 |
| CLS 异常 / 长任务 / 首屏资源过重 | 7.40 |
| 点击后首响慢（≥2000ms 口径） | 7.44 |
| 断点溢出 / 多视口错位 | 7.4 |

每项信号的处理必须留痕：引用已有证据（证据路径/条目 + 为何满足判据）或升级（升级理由 + 起始主体信号 + 六态口径）。**不得仅因一个关键词启动完整专项**（如“看起来慢”“疑似对比度不足”），先做证据缺口检查；未命中信号且无明确 UI 质量义务/主体测量不足时不按深查升级；明确 UI 质量义务下的页面侧补证按 §3 路径执行，不冒用深查回写前缀。检出维度全景见 `references/bug-detection-map.md`。

**升级后的回写契约（避免双份结论/双重执行）**：原主体条目改为 `BLOCKED`，理由写“已升级 figma-ui-parity 7.xx，结果见 EXP-<新条目>”；另建一条同属性新条目承载 figma 结论，状态按映射 `pass→PASS`、`fail→FAIL`（自动进入复现候选）、`warn→PASS` 但观察保留 warn 原文、`pending/notRun/dataMissing→BLOCKED` 并写明缺口，`observation` 前缀 `source=figma-ui-parity:7.xx`，`evidence_paths` 指向 figma 报告。主体不再重复执行该视角；门禁只按 `PASS/FAIL` 计覆盖。

**局部验证不冒用深查标记**：`source=figma-ui-parity:7xx` 只用于本节原六类信号升级的回写契约，`EXP-SIG-` 复测也不得被替代。需求级局部 UI 核查、按维度子集引用或 API 结果只作为原 TC/AC 的补充证据（定位见 §3），不得使用深查前缀；写成 `source=figma-ui-parity:partial:7xx` 等非深查标记同样不豁免抽样复测。同一页面同一状态：API 证据、局部 UI 证据均不能豁免界面深查，只有本节的合格升级记录或 `EXP-SIG-` 单变量复测有效。冒用深查前缀等同于伪造豁免，按未回写处理。

**无设计稿页面侧边界**：可由明确 UI 义务触发（或主体测量不足且专项能补新差异/关键证据时主动升级），但主体已有充分测量则复用、不重复调用；保留完整 50 维度定义与 `notRun`；`--dimensions` 是维度定义文件路径，不是按维度执行筛选，不得裁剪定义文件缩小分母或挪动覆盖口径。只引用实际测得子集，不宣称“按需执行/按需维度”或据此声称降本；不能满足的义务由主体实测或报缺口。无运行证据不得写通过；无设计稿生成的标题、摘要与结论不得出现“还原度”，措辞门禁拦截后不得出报告（`meta.designProvided` 仅布尔 `true` 视为已提供设计稿；缺失或字符串等未确认状态同样按未确认处理，普通页面走查报告不受影响）。

## 5. 批次结论门禁与反馈对账

**门禁硬前置**：每个产出技术结论的批次，必须先跑 `scripts/exploration_state.py` 的 gate 摘要并核对：`ready_pending=0`、`missing_views` 为空、`failed_items` 为空、`traversal_recorded` 为真（清单含至少一条已记录的 `EXP-TRAV-` 控件遍历条目，约定见 `exploration-runtime.md` 的「控件遍历条目（EXP-TRAV-）」）、`mandatory_attributes` 中安全/兼容/文案/界面样式/交互易用性/基础无障碍六类均为 `covered` 或 `not_applicable`；任一不满足，技术结论上限为待核实，不得写“通过”。六类必选属性用清单根 `attribute_rulings` 逐类裁定（`applicable`/`not_applicable`+理由/`blocked`），**整类不出现不等于不适用**，写法见 `references/exploration-runtime.md`。`missing_views` 按**实测记录**（`executed_views`，仅 PASS/FAIL）计算，`SKIPPED`/`BLOCKED` 只在 `skipped_views` 留痕，**不计覆盖**；无实测的必查视角须补执行或写明不适用理由并保留缺口。`failed_items` 非空时按缺陷必选性与闭环状态判为“不通过”或“待核实”，不得因其余视角通过而写“通过”。从未生成 exploration.json 的批次不得给出已测类结论。

**攻击面门禁（与探索门禁并列，不可替代）**：跑 `scripts/attack_coverage.py --ledger <台账> --plan <对抗 plan> --residual-note "<未破的攻击面>" --enforce`。压上限的是：`path_type`/`method` 缺失、全为 positive、`independent` 拿不出通道与证据、一条独立判据都没有、高风险或显式专项范围（`risk=high` 或 `required=true`）风险面没有任何可证伪预测、结论将达「通过」却未声明未破攻击面、未提交 ATK（含提交为空）且未说明理由、假设空话不可核对（已 broken 的只披露）、高风险面单一方法且全部 held 既未复打也无理由、通过档残余声明仍是自由文本。**密度、方法多样性整体、计划外风险面、风险面关联率只作披露**（单一方法的 N6 例外见上一段）。——配额能被凑，构造凑不出来；计划外发现（`surfaces_beyond_plan`）计为产出，但须 `--amend-note` 纳入后续计划，否则发现会被丢掉。**路径类型不限于功能**：`ui_content`（界面与文案）、`usability`（操作逻辑）、`accessibility`（无障碍）、`data_consistency`（三通道对账）、`regression`（影响面回归）都是合法攻击维度，如实登记不得被压上限。字段要能被机械核对——`surf_id` 须与 plan 风险面清单一致、`oracle_source=independent` 须点名独立通道并带证据、`method` 须落方法库枚举，填一个占位字符不算做过。台账若为自建格式而无法被 `execution_ledger` 校验，报告中必须明写“未走台账门禁”并接受上限限制。**用例数与通过率不作为结论依据**。产物自带 `schema` 与 `tool_version`（判据口径版本，改判定 `verdict_ceiling`/`gaps` 的改动必须 +1）：同一份台账跨版本可能得到不同上限，归档引用时须写明是哪一版判的，`summary` 的首屏会把该版本带进攻击覆盖项的说明里——版本缺失即视为"跨版本重判差异无法归因"，不得当作风平浪静的通过。

**显式专项范围与风险定级分开**：专项名称不等于高风险，`risk` 按实际损失、权限范围与数据变化定级；显式声明本轮要做接口专项、figma 50 维还原或 Agent 专项时，必须在对抗 plan 里为该专项登记对应 SURF 并标 `required=true`（显式范围承诺）。`attack_coverage.py` 对必选面（`risk=high` 或 `required=true`）核对可证伪预测与验证结果，`adversarial_gate.py` 对必选面无已执行探针同样压待核实——显式专项范围仍必须完成，不因标 medium/low 免做；已有 `risk=high` 验证不得降级，真实高风险探针义务不删除。非 high 的 `required=true` 不触发仅面向高风险面的单一方法复打/双方向义务。规则见 `references/adversarial-testing.md` 的「独立专项的义务登记」。**普通局部补证**附于原义务、TC 或 EXP，不以调用次数另建 SURF，也不得用改名规避显式专项范围承诺或真实高风险规则；是否对外交付不是风险标准。**攻击指标自动统计**：探针数、有效缺陷、误报、未裁定、风险覆盖等由脚本从已有台账、plan 与复核记录派生，不要求每轮手填汇总。

**风险假设与回归影响面（均为裁决前置，缺一压上限）**：风险假设写进 `assumptions.json`（`reviewed` + 每条 `assumption/basis/falsify_action/result`），空清单也要显式声明已审阅，`result=open` 的项必须复测或转成风险条目；回归影响面写进 `regression.json`（`changed_areas` + 带 `basis` 的候选，或 `no_impact_reason`），有变更却零候选同样压上限。两者由 `phase_gate.py check-verdict --assumptions --regression` 机械校验。

**视角覆盖按页面×状态计数**：必查视角的“已覆盖”是指至少 2 个不同 `(page_url, state)` 单元，不是“有一条 PASS”。界面样式、易用性、无障碍已纳入必选属性——截一张首页图不能清空整个视角，整类不出现也不等于不适用。

**测量证据与键盘遍历（schema 1.1）**：清单用 `schema_version: "1.1"` 时，视觉/无障碍的 PASS 必须挂结构化测量产物（`ui_measure.js` 记录或 `ui_metrics.py` 判定），且至少一条已记录的 `EXP-KBD-` 键盘遍历条目；缺失分别进 `gate.measurement_gaps` / `gate.keyboard_recorded=false` 并压待核实。理由是这两类信号量化仪器测不出、截图也证明不了「看过了」——「没升级」可能只是「没看」。测不了走 `not_evaluable`/BLOCKED 诚实出口，不伪造测量 JSON；纯接口批次裁 `accessibility=not_applicable` 后免键盘遍历。`1.0` 清单只披露不压档（旧批次兼容）。

**未命中信号也要留复测痕迹（schema 1.1）**：上表「未命中信号不按深查升级」不能只凭一句自我判断（需求级页面侧局部补证见 §3，不豁免本抽样）——走得越粗，信号越不会出现，于是越不升级越不用细看。清单为 1.1 时，只要有界面/易用/无障碍条目（页面×状态单元），就必须对 `gate.signal_probe.sampled` 的抽样单元逐单元留痕迹：该单元有以 `source=figma-ui-parity:7` 开头的 PASS/FAIL 回写条目即免复测，否则须登记一条 `EXP-SIG-` 条目（PASS/FAIL + 证据 + `falsify_action`，属性含 visual/usability/accessibility 之一，observation 写明六类信号逐条结论）。抽样由脚本按站点+版本哈希定，改不了也挑不掉；`gate.signal_probe.missing` 非空即压待核实。三点纪律：① **一条升级只免它自己那一页**，别指望在最容易的页升一次就洗掉整批；② 控件遍历/键盘遍历条目**不能替代**信号复测（记的是控件清单，不是信号结论），把页面条目改名成 `EXP-TRAV-` 绕不开；另编页面写 `EXP-SIG-` 也不建池，指向未盘点单元的复测会列进 `orphan_probed`；③ 抽样是下限保证而非全站覆盖率，`pool_exhausted` 为真时说明盘点只有这几个页面——报告按 `coverage_note` 如实写，不得写「全站无信号」。整体免测只剩一种：清单无界面/易用/无障碍条目（纯接口批次，`gate.signal_probe.reason=no_page_units`）。真正看过且确认无信号时，这条复测就是「我看过」的凭据。

**反馈对账**：拿到外部反馈/缺陷列表时，先按“类别 → 落在哪个测试维度（positive/boundary/exception/permission/combo/ui_content/usability/accessibility/data_consistency/regression）”做对账表：每条反馈标注“本轮已覆盖（对应 TC/PATH）或未覆盖（归因：路径豁免/控件未盘点/模式未列）”；对账结果并入本批次设计决策——未覆盖高发区按 `methodology.md` 的「异常路径构造四问」「bug 高发模式补集」「支撑设施控件盘点」补设计，或按 `case-data-contract.md` 的 not_applicable 对象形态补举证。报告中呈现时按 `output-templates.md` 的「报告歧义对账」节输出。

**漏网归因（对账扩展，不另建口径）**：后续发现的缺陷（外部反馈/线上问题/复测新发现）在对账表多记一列 `missed_by`，取值必须是下列四种可机械反查的形态之一：

| `missed_by` 形态 | 含义 | 回填去向 |
|---|---|---|
| `gap:<gap_id>` | 统一缺口视图里某个应覆盖未覆盖项放过了它 | `gap_view.py` 的缺口分类（反查 id 必须存在，否则校验披露） |
| `attack_surface:<surf_id>` | 该风险面没有登记攻击假设 / 没打 | ATK 候选（按 `adversarial-testing.md` 登记） |
| `weak_assertion:<AS-id>` | 某条断言太弱，注入了故障也不报警 | `assertion_mutation.py` 的抽样与杀伤率复盘 |
| `unreachable:<授权\|环境\|数据>` | 当时不可达，不是漏测 | 附当时的授权/环境/数据记录，不冒充产品问题 |

归因必须带**版本溯源**（哪版需求 `design_hash`/需求条目、哪版判据 `tool_version` 下漏的），且不得覆盖未闭环的首败记录——归因是补充说明，不是翻案。归因结果回填对应知识库（ATK / business-pitfalls 的知识输入定位不变 / 统一缺口视图的分类修正），`business-pitfalls.md` 仍是"攻击假设的知识输入，不是逐项检查表"。`gap_view.py --attribution` 对 `gap:`/`weak_assertion:` 两类做机械反查校验：反查不到、编号形态不符或缺原因的条目进 `attribution_gaps` 如实披露，不判缺陷。

### 5.1 批次固定检查节点（规划 / 首批执行 / 交付前，v2.7.1 R12）

把既有检查接到三个固定时点，不等用户追问"都测了吗"才补；每项产物随批次留档，缺口如实披露并按既有口径压上限（待核实），不另发明业务判据。

| 节点 | 必须做什么 | 机械检查/产物 | 缺口后果 |
|---|---|---|---|
| **规划收尾**（`submit execute` 前） | ① 用例绑定业务断言：每个用例的断言标注验证层（`--help` / `dry-run` / 请求受理 / 持久化读回 / 最终行为分开标记；上层证据不能当最终行为证据）；② 新增场景/专项走独立编号或计划变更，**不得**挂到既有用例改写其断言/成绩；③ 覆盖盘点从 catalog 机械生成：子命令名按 `[A-Za-z0-9][A-Za-z0-9-]*` 解析（含数字开头如 `360-report`），`source=builtin/shortcut` 本地工具与快捷条目不进 HTTP 接口覆盖分母；④ 需要接口专项时先做契约审查，再用**单条只读请求**校准目标环境/认证/响应（认证失败=测试前置未满足，不计业务接口失败，见 `oracle-contract.md`）；⑤ 有 cases+gap-view 时跑 `gap_audit.py`，宣称多判据交叉时跑 `independence_register.py` | `input_inventory.py`、`case_data.validate`、`gap_audit.py`、`independence_register.py`、catalog 全量子命令清单 | 反思/漏项入缺口；新增场景挂旧用例、接口覆盖用本地工具凑数、认证失败当接口失败均不得计入覆盖 |
| **首批执行完成**（扩批前） | ① 首批结果先过台账绑定：交付行能在 `events.jsonl` 找到 FINISH；② 跑一次对账（不计问题表全文）：证据存在+哈希、PASS/FAIL 带证据、同用例重复 attempt 的 scope 漂移；③ 早跑 `attack_coverage.py`（不等收尾），把"全正向、无独立判据、unknown path_type"当场暴露 | `delivery_ledger_binding.py --delivery <首批结果.csv> --ledger <ws>`、`delivery_reconcile.py --ledger <ws> --cases <cases.json> [--exploration-records <jsonl>]`、`attack_coverage.py` | 缺口当批修正或登记；后续批次不得以"还没到收尾"为由跳过 |
| **交付前**（`complete adjudicate` / 出报告前） | ① 全量对账：`delivery_reconcile.py ... --issue-table --report-html --restricted --inventory --catalog --review-log --dispositions --retractions --scope-corrections --exploration-records --enforce`；② 观察—预期—归因分列；翻案/撤回的判据登记 `retractions.json` 并同步全部交付物（问题表/报告/受限清单）；③ 每条原始发现登记去向（展示/合并/排除，`dispositions.json`）；④ 测试数据恢复声明区分恢复/重建（见 `execution-evidence.md`）；⑤ 用例归属更正（`scope-corrections.json`）随报告披露更正前后计数 | `delivery_reconcile.py` 输出（gaps/warnings/regression 更正前后/http 覆盖）、`retractions.json`、`dispositions.json` | 任一 gap 首屏披露并压上限；`--enforce` 退出码 1 供收尾脚本门禁；不允许"报告写通过、问题表仍引用已撤回判据" |

**Agent 对象交互节点的附加检查（LH-AGENT，v2.13.1-dev）**：被测对象含 Agent/对话式交互时，三个固定节点各加一项——规划收尾：字段契约六类归档（`field_contract.py classify`，`unassigned_fields` 归零或说明）+ 自然意图探针计划（`intent_probe.py plan`）；首批执行完成：Agent 完整回复经 `reply_claims.py register` 拆段核对未纳入计划的声明，新发现走 closed_loop；交付前：附加声明、旧值冲突、链接闭环、媒体承诺各产物（`reply_claims`/`config_state_chain`/`link_closure`/`rejection_guidance`/`media_promise`）随交付披露，已识别承诺、已验证范围、未验证内容及原因逐项对账。命令与消费节点见 `references/agent-interaction-checks.md`；产物只披露不判定，缺口按本表既有口径压上限。

**输入含特殊字符时的附加检查（LH-ENC-01，v2.13.1-dev）**：被测输入含 `< > & " ' / \ %` 或换行等特殊字符且会多处输出时，三个固定节点各加一项——规划收尾：`text_transport.py plan` 的 `required_carrier_kinds` 全部进观测清单，"不测"须逐类写理由；首批执行完成：每个载体有 `profile` 观测（取不到填 `null`，不得从清单消失）；交付前：`compare` 的 `silent_carriers` 与 `not_observed_kinds` 分两栏披露，`within_allowed=false` 的载体走缺陷候选、`null`（未声明）走需求可疑点。命令与产物见 `references/text-transport-checks.md`；产物只披露不判定，缺口按本表既有口径压上限。

**证据绑定口径（防文件名自证）**：用例"已测"只认台账 `FINISH`（`PASS`/`FAIL` + 证据存在且 sha256 一致）或独立探索记录（同样绑定证据）；证据文件名命中、文件存在、命令受理均不单独构成已测。未走 `execution_ledger` 的补测（如单条命令探索）写入 `--exploration-records` JSONL（`record_id`/`command`/`status`/`evidence`），不冒充 51 条回归用例的 attempt。

**台账可信与未查披露（v2.7.2）**：`events.jsonl` digest 链不可验（断链/篡改/无链）记 gap，`--enforce` 失败，不得降级出"对账通过"；对账输出 `checks`/`not_checked` 列出未执行的检查面（对应输入未提供）。去向映射严格要求值 ∈ {展示,合并,排除}：展示/合并须有存在于问题表的目标，排除须写理由；`scope-corrections` 的 `to` 若为 `cases.json` 内另一用例，attempt 转入该用例重算 `corrected` 成绩（否则按移出回归处理）。

**用例归属纠正**：台账是追加式证据链，发现计划外场景挂错用例时**不改写旧事件**——用 `--scope-corrections` 登记（`{"attempt_id","case_id","to","reason"}`），对账脚本重算 `corrected` 成绩并在报告披露更正前后；原 attempt 保留可追溯。

### 5.2 评审补正口径（R12，替代"一刀切强制"表述）

- **能力挖掘三层（命令 → catalog → 源码）仅在源码可得且与被测版本对应时执行**；黑盒任务用契约/文档/可观察行为建清单，源码不可见部分记缺口。源码用于发现分支与定位（如 `invalid()` 校验消息反推语法、解析函数确认入参格式），**业务预期仍须契约或已确认规则支撑**。
- **写操作检查按风险与适用性覆盖**：持久化写至少核对前后状态；高风险路径再补边界/拒绝后无副作用/状态迁移/回滚，不强制每个写命令套同一套"五件套"。优先跑既有检查（`gap_audit.py`、`independence_register.py`、`delivery_ledger_binding.py`、`delivery_reconcile.py`）。
- **服务端故障/未持久化归因前先排除参数与前置错误**：核对契约、实际请求体与正确输入对照；探针设计须隔离变量（例如 submit API 不做逻辑裁剪时，不能拿"提交被拒"证明逻辑未持久化）。证据不足时保留现象、根因标 `pending`，不得写成 confirmed 缺陷。
- **交付物从裁决记录统一派生**：报告、问题表、受限清单、复核记录对同一发现的观察/预期/归因必须一致；翻案走 `retractions.json` + `delivery_reconcile.py`，不得一处改了另一处仍引用旧判据。
- **源码/接口不可见或版本不符时**记能力缺口并压上限，不编造源码根因或假称已执行。

## 6. 六步动作清单（规则原文，供执行时逐条核对）

### 六步总览

三阶段闸门是**放行边界**，下列六步是**动作清单**：阶段一 ↔ 步骤 1–3（规划与用例生成），阶段二 ↔ 步骤 3–4（执行与采集，只记录不判定），阶段三 ↔ 步骤 4–6（裁决、闭环与交付）。动作可在阶段内反复；动作结束先检查下一可执行项，授权范围内有独立动作就继续执行，质量校验失败按现有规则修正并复验，无进展则隔离，不能要求用户选择是否继续。未知写入结果先查状态，不盲重试。gated 模式下跨阶段必须由用户明确授权并 `resume`，可同会话或新会话继续；只读 autonomous 路径沿用 `phase_gate.py` 实际条件。阶段内连续执行与停点规则以主提示词第八节为准，既有强制门禁保持不变。

### 0. 双轨入口：攻击假设登记 与 需求差异分析

本轮有两条并行入口，都产出可入账条目。谁先谁后由事实决定——攻击假设不必等需求拆解出观察才能登记。

**入口 A · 攻击假设登记（攻击者视角，先于或平行于入口 B）**

接收任务后，从攻击者视角登记初始攻击假设（编号 `ATK-`）。每条写清四件事：假设 ID、所挑战的默认预期（哪条"正常应该成立"的预期被挑战）、触发条件、若成立的影响面（功能 / 数据 / 权限 / 体验 / 其他）。

- `ATK-` 条目**不要求**引用任何 REQ/AC，也不要求拆成单条可证伪预测。保留整体性正是它的价值所在；强行拆解会把它压成失去攻击力的单点。
- **不设数量要求**。若判断当前任务不存在值得前置登记的攻击假设，在台账说明区写明为何；零条 `ATK-` 且理由成立即通过，不解释不通过。
- 登记不是结论。`ATK-` 的验证状态为"未执行"时允许长期悬置，不因此压低结论上限（校验规则见 `scripts/attack_coverage.py` 的 ATK 轨道）。

**入口 B · 需求差异与缺口分析**

步骤 1（理解输入与建立基线）与步骤 2（形成可验证规格与覆盖矩阵）保持不变，仍是本轮的主线。

**汇合**

两条入口的条目并列进入台账：`ATK-` 与需求侧 `SURF-` 平级，互不替代。需求来源的 `SURF-` 走可证伪校验（`hypothesis` + `hypothesis_outcome`）；`ATK-` 走独立校验轨道（模糊假设 / 验证路径 / 影响面 / 验证状态），允许长期悬置，不依赖事后 amend 纳入计划才成立。两者都计入产出统计。

#### 0.1 探索模式

- **定向探索**：由现场观察驱动，沿需求与功能点展开。
- **假设驱动探索**：由 `ATK-` 攻击假设驱动，**不以现场观察作为触发条件**。专家可从一条假设出发反向追溯需求覆盖缺口（这条假设挑战的默认预期，在需求里有没有被明确写下来？），并自主决定优先验证哪条假设。

两种模式的产出在台账中地位同等，均计入计划外产出统计——假设驱动探索产出的发现与定向探索产出的发现一样是产出，不因产生方式不同而降级。

#### 0.2 工作区隔离（单角色内的双区）

- **红队区**：生成 `ATK-` 假设、构造攻击场景、记录游离观察（`OBS-`）。此区产出以**密封包**形式提交，提交前不对验收区可见。
- **验收区**：需求分析、TC 设计、证据复核、结论判定。红队区密封包提交前，验收区不得引用红队区内容。
- **禁止**：在红队区生成假设时参考验收区"已通过/未覆盖"结论来挑选"安全"的假设。
- 密封包提交后，验收区可评估其对结论的影响；**密封状态与提交时间记入交付物**（字段见 `references/output-templates.md` 的第 4 类）。

这是**流程纪律，不是权限隔离**：同一 Agent 物理上仍可越过隔离查看另一区。它压缩的是"无约束的自我审查"，不消除它——不得据此宣称已实现独立审核。

### 1. 理解输入与建立基线

先复用用户已提供的路径、网址、启动方式、账号角色、环境、变更和授权，避免重复追问。读取可用需求、入口、依赖、测试、CI 和历史缺陷，记录版本/提交、目标环境、角色、外部服务、数据与已知限制。S1 把仍然缺少的授权与输入列成一份清单（目标环境/地址、角色、对象与写动作、次数与成本上限、可逆与清理条件、专项交互策略），随 S1→S2 交接消息一次提出，由用户在同一条回复里明确决定；S1 内不逐项追问，能查证或无需该许可的独立项照做。

- **需求外入口扫描（S1 只读、有界）**：从当前可见导航、菜单、同级入口及关联业务对象，列出需求未提及但同业务对象/同模块的入口（一层，最多 10 个候选）；核对授权、角色与环境后，优先只读走查影响大或能区分解释的可达项（入口可达、渲染、关键文案/控件/状态）。结果写入现有计划/报告“需求外覆盖”清单（只列已查/未查/缺口，不计入需求覆盖率分母）；独立线索走 `lead`/`ATK-`，真实关联才挂原需求，不伪造需求编号；需新角色/环境/写入的保留缺口，不越权。0 候选时写明扫描入口与原因。

- **计划前知识查询（主动发现型；已确认项目匹配且配置 `QA_KB_HOME` 时）**：先写“仅凭需求会测什么”，再按 对象+动作+入口 跑 `business_knowledge.py relations-from-kb`，逐条读关系行的 `knowledge_signals[]`（每元素对应一条真实记录，`record_id`/`source_refs` 可回查）：`omitted_conditions` 补边界；`distinct_from` 做不同概念的正常对照；`related_actions` 找同一对象下游读取点；`unknowns`/`verified_on_site=false` 是依据不足信号，先 `read` 回查原文；`relation_type=conflicts_with` 列互斥解释不择一。落点写进现有计划/TC：`来源标识 → 原计划缺什么 → 增删/调整哪个步骤 → 如何区分 → 实际证据或待执行原因`；无关信号注明不采用原因，不机械建例。详见 `references/autonomous-testing.md` 知识信号判读条。

- **关系到反证触发（按需，无知识库可运行）**：已有来源声明、同对象变更、不同入口或相邻对象出现明确联系且需要验证时，跑 `business_knowledge.py invariants --input <facts.json>`（或读 `relations-from-kb` 的 `candidate_invariants`），每条候选不变量按 `minimal_contrast` 做最小单变量对照；显式逐项约束的多元素区间/集合（支持变更）仅从明确逐项规则和实际对象/元素提取 `item_constraint` 输入（不自造、不跳过首项）：显式状态取原首项满足及其后首个违反，连续区间保留两个关键锚点与原范围大小且执行包含中间项，集合可抽两项，按最小反例核对拒绝/原状态/关联对象/汇总影响；冲突并列、不跨角色/条件拼接，缺证据记入计划缺口，未实测不得写成已证实。**自我纠偏触发（按需，仅显式结构化信号）**：结论宣称全部失败且有同范围正常对照的已终态证据时，`observation_review.py apply-corrections`（或 `task_pool.py --collection --invariants`）保留原异常、收窄适用范围并给出下一步；异步未终态/错范围/无证据不作反证；报告出现反例时必须显示“结论纠偏”，否则 `check-adjudication`/交付构建阻断。

- 有仓库：先做定向只读检查，确认现有框架和命令；无运行目标时推断启动方式，必要时在授权范围内启动。
- 仅网址：直接做授权黑盒验证，不要求必须先克隆仓库；数据库与源码不可见时明确证据边界。
- 仅需求：先交付验收规格、测试方案与待执行清单，所有执行项保持 NOT_RUN。
- 无目标或目标无法定位：仅追问阻塞信息，同时推进独立的规格分析。

### 2. 形成可验证规格与覆盖矩阵

先检查需求完整、明确、一致、可验证及新旧兼容性，拆解本次新增/修改点、旧行为与新行为差异、入口/开关、适用角色、业务规则、输入输出和上下游影响；关注默认值、合法/非法状态、时间精度、保存删除与错误恢复。将需求标为已确认、暂定或有歧义，不把当前实现倒推成唯一业务标准。仅缺失规则的相关用例等待澄清，其余明确部分继续推进。建立稳定 ID 与追溯关系；每条 Then 给出业务结果、观测入口和确定的判定条件，区分机械检查、专家判断、模型辅助与必须真实执行的部分。以等价类、边界值、判定表、状态迁移、组合覆盖、错误推测设计正反例。

按 `references/methodology.md` 的业务风险清单识别适用专项，将风险假设关联到REQ/FP、SCN/PATH和TC；记录组合维度、不可达条件及未选理由，优先补齐高风险交互。逐项复查断言来源、独立依据、业务不变量和时间窗，避免自证或需求变化后断言漂移。风险提示不能直接写成缺陷。

先输出功能→功能点清单及跨功能业务场景，每个场景列目标、覆盖 FP 和正向/边界/异常/权限路径；不适用路径写理由。检查覆盖后再批量细化 TC，避免从几十条用例反推遗漏。复杂分支或状态流按需画图并与场景路径对应；简单需求不强制画图，已有明确授权不重复等待确认，仅对真正影响判定的歧义或用户指定评审点暂停相关部分。接口来源可追溯，未知 endpoint 不得编造。

逐项考虑：主链路、异常链路、数据边界、角色与会话、持久化、异步与重复提交、第三方失败、变更关联、无障碍/兼容/视觉/性能的适用性。矩阵区分资产状态、执行状态和业务确认状态，不把其中一个代替另一个。需要数据包时以 JSON 为唯一源，派生 YAML 后分别校验并语义比对；校验成功仅表示结构和引用合格，不代表业务覆盖完整或网站已测试通过。

### 3. 选择测试层次、套件与工具

根据风险、反馈速度和可观测性安排组件/接口/E2E，把可低成本验证的组合下沉，并保留核心真实旅程。冒烟优先，其后以核心验收/变更回归与定向探索交替组成小批次；视觉、易用性、基础无障碍及适用专项随实际旅程和状态同步检查，不能全部留到最后。每批以新观察更新下一步及高风险未探索项。选回归时列出变更→依赖→旅程→用例的依据与未选风险；影响关系未知时说明并扩大到相关核心集，不静默跳过。

按 `references/methodology.md` 简明记录测试批次、环境数据依赖、真实参与安排及进入/停止/恢复/完成条件；未知人力和日期列待协调。按产品支持范围和变更风险选择兼容组合，将浏览器/系统版本、视口及实际设备或模拟方式绑定独立运行上下文，未测组合明确保留。小任务沿用现有清单，不额外增加审批。

浏览器通道按 `references/browser-connection.md` 选择与连接：允许的宿主环境**默认独立 Playwright MCP 操作**，Chrome DevTools MCP 仅用于同实例诊断（不凭相同 URL 判断同实例，以非敏感页面标识核对）；`--autoConnect` 仅在用户明确同意时使用。动作前先建立观察窗口；缺通道时记录业务影响并把受影响用例记 BLOCKED，不静默降级、不用 HTTP 探测冒充页面渲染与交互验证、不自动接管日常浏览器或改全局设置。登录由用户在有头窗口手动完成，不自动填密码、不读 Cookie；保存后重开同一对象核对值（提示成功不等于持久化）。

探测本会话真实可用的测试能力。优先现有框架和平台浏览器能力；工具不可用时可切换等效实现，否则说明阻塞，保留规格和未执行项。不要假设 `agent-browser`、团队私有扫描器或裁决脚本存在，不强制安装单一工具。采用平台受管理的后台任务，记录启动任务与就绪探测，不使用脱管进程、不终止用户已有服务。详细规则见执行证据规范。

### 4. 在授权范围内执行并归因

执行前核对目标版本、实际角色、业务初始状态、具体数据来源及准备方法、归属、依赖观测和重复执行条件；不满足的条件列入待补清单并关联受影响TC，仅暂停依赖部分。涉及状态变更时明确恢复/清理与授权，不机械要求纯读取用例附回滚脚本。规则来源、日期/版本（可知时）与假设跟随具体AC/TC及结论，而非只在总述声明。

简述测试范围、排除项、拟用环境和假设后开始已授权的常规测试，不重复索要已有授权。涉及真实付费、删除、批量写入、生产数据、压测或范围不明的写操作时，仅暂停相关操作以明确环境与副作用边界，继续其余安全部分。

冒烟验证环境、认证与核心业务可用性；未通过时区分产品失败与环境/工具阻塞，停止依赖该前提的套件，独立测试可继续。正式运行按需冻结规格与提测基线，操作前记BEGIN，每例完成立即记FINISH、证据及BUG关联。中断后比对完整待测集合和规格/环境版本，未完成操作先核对副作用再决定是否继续，不按最后一条ID向后跑。保留命令/动作、时间、版本、角色、预期、实际、日志及必要截图、trace 或录像。缺少录像能力只记录证据缺口，不伪造录像。

测试独立建数、独立登录/上下文、可重复运行，基于状态显式等待与有限超时。优先用户可感知的 role/label 定位，必要时使用稳定 test-id，避免坐标和脆弱 CSS。真实 E2E 不用 mock 遮住待验证依赖；第三方不稳定时分开运行模拟异常场景与可用的沙箱真实链路。

判定纪律：写缺陷前按 `skills/case-generator/references/methodology/detection_methods.md` 走「现象→差异→oracle→影响→证据→结论」；按类别排查时用 `defect_patterns.md` 的模式清单；疑似误报按 `false_positive_guard.md` 四问降级为建议/待确认，缺陷、待确认、建议三者分账，不得混计。 交付前给每条结论定证据等级（`evidence_grading.md`）：E1 真实执行才算实测，E2 模拟（视口缩放/桩服务/静态扫描）只能写"待核实"并声明不覆盖范围，E3 只出资产不写"已验证"；跳过/阻塞不得计入通过。 需求涉及 AI 生成/对话/推荐时，按 `ai_feature_testing.md` 固定参数、写可执行判据（必须包含/不得出现），规则性幻觉按高严重性处理。

**裁决诚实性（第三阶段硬规则）**：裁决只依据页面实际呈现的状态——页面缺失、加载失败、被拦截、超时一律记"未观察到"，不得推定行为；**禁止用脚本、桩、请求重放补全或伪造缺失的页面行为后报成功**；采集轨迹与裁决冲突时以轨迹为准，冲突本身作为过程问题登记；E2/E3 证据不足以支撑"产品缺陷"。四类禁止的依据来源：`assumed`（假设）、`inferred_from_design`（按设计稿推断）、`script_inferred`（脚本推断）、`fabricated`（伪造）。判定口径由 `scripts/phase_gate.py check-adjudication` 机械校验，不靠自述。确认缺陷还须在 `defect_support` 声明明确规则或业务必要性依据；仅推断（如刷新后入口消失但仍可直达且需求未规定保留）转待确认并保留事实证据，`check-adjudication` 与交付入口拦截，明确需求约定的对比度不达标仍可判缺陷，纯建议不升缺陷。**新任务必须在 `check-adjudication` 与 `complete --phase adjudicate` 同时带 `--require-defect-support`**：确认缺陷未声明或空支撑同样拦截（`defect_support_missing`/`defect_support_incomplete`）并保留事实、提示补依据或转待确认；不传开关时旧记录保持原行为兼容。

模块排查：`references/business-pitfalls.md`（登录/权限/表单/上传/支付/导入导出/异步回调/接口/兼容/弱网/安全基线/无障碍/国际化/时区/AI）是**攻击假设生成的知识输入之一，不是必须逐项核对的检查表**——把识别到的风险转成探索条目或用例即可，未涉及的模块不写理由也不构成缺陷；清单未覆盖的风险面与清单内条目在攻击设计中具有同等地位。命中安全类风险按 `references/security-verification.md` 逐项做防护验证（只读/自有账号，不做攻击）；涉及界面时按 `references/a11y-audit.md` 执行键盘与读屏实测，未实测项写明原因。

执行正式用例后及时观察页面与真实请求，更新页面/组件的加载、空、错误、成功、禁用、无权限及弹窗焦点等实际触发状态；依据未探索入口选择反向操作、返回刷新、重开切换等安全路径，不猜隐藏地址、不自动重放未知写入。每批结束消费探索清单的ready候选，或对保留项逐项写明不执行理由与影响；高风险候选不得静默留在清单里。超时或中断先按业务ID查询原操作和副作用，再决定恢复或有限重试。角色/用户/租户验证只用获授权测试账号与自有数据，账号不足保留缺口；网络请求可见不等于有权篡改或重放。

每个适用界面除截图外实际检查遮挡溢出、关键内容可读、任务入口可发现、交互一致、反馈明确、错误可预防/恢复、任务负担和输入数据保留；用键盘核对焦点与可达性。按已确认规则和客观任务影响判缺陷，主观偏好写建议。采集工具的空issues、成功退出或候选排名均不构成业务通过证据。

### 5. 缺陷闭环与回归沉淀

按产品/环境/数据/自动化脚本/flaky/待归因分别记录失败；无证据不替产品定责。先保留原失败，再缩减为保留必要前置的最小动作和数据；重要待归因问题列竞争假设、支持/反对证据、置信度依据和最小证伪动作。相似现象不直接合并根因，发现后扩查同类字段、共享组件与相邻状态。重试保留首次失败和每次结果，不能以末次通过覆盖波动。隔离项必须有责任人、原因、截止日期与恢复条件，并保留在分母和风险清单。

缺陷按“原场景复现 → 定位建议 → 修复版本 → 原场景复测 → 影响面回归 → 回归资产归档”闭环。未修复为待处理；有修复但未部署为修复待部署；修复已部署但未复测为修复待复测；复测仍失败则重新打开并待处理；原场景和必需影响面回归通过后才能关闭。只清理本次创建且可确认归属的测试数据，按具体授权与平台文件规则操作；保留失败证据，报告清理失败与残留。

对偶发问题记录同条件复现次数/有效业务尝试次数、各次证据及样本局限，不把复现率替代严重度或最终状态。用户要求线上问题复盘时，按方法论梳理事实时间线，分别核验产品失效和测试逃逸原因，输出带验证标准的防再发动作；没有事实不编造根因或声称已持续巡检。

### 6. 交付证据与质量建议

汇总前按 `references/execution-evidence.md` 固定带时区的截止点、目标版本与上下文，保留纳入/排除原因；截止后证据不回填历史快照，未解决首败不因最新PASS被覆盖。按 `references/execution-management.md` 核对缺陷关闭声明与原场景、必要回归和实际修复版本证据，缺证据保持关闭待核实。报告复读与视图检查遵循输出模板。

输出范围、追溯矩阵、套件选择、实测结果、证据、问题五要素、覆盖缺口、探索记录、待签收 UAT 与复测标准。每项测试使用 PASS / FAIL / BLOCKED / NOT_RUN / SKIPPED；混合执行结果不硬塞成单一测试状态。统计分别给出执行率、已执行通过率与需求证据覆盖率及分母。

**独立推理与增强可拔插的收口口径（LH-REASON-11/13）**：结论只以本次实测与可复核证据为准；知识增强只是可拔掉的候选来源。需求解释、关联推导、质疑预期、最终结果核验与异常追查不依赖知识库；增强未配置、`--no-kb` 显式关闭、超时或畸形返回时，报告用一行写明“增强未参与及未验证的影响”，不得写成“已核对/无风险”，也不得因此把任务标为阻塞或跳过可做部分。反链、摘要、检索命中、候选信号与 `signal_digest` 都不得计入已验证关系或 PASS；候选与本次实测冲突时记差异并调整下一步，不自动改写知识库。最终结果按“UI 提示 ≠ 操作受理 ≠ 持久化 ≠ 他人可用 ≠ 产物正确”分开陈述；同一响应的两处展示不是独立证据；未执行的写后重读、正常对照或导出核对只记待执行/受阻并写原因，不用重复点击、重复检索或同源截图替代独立证据。产物核对先验身份再验内容：用实际校验通过的 `expected_sha256`、与对象标识（`object_id`/记录号/唯一 ID）绑定的键定位检查或 `basis.identity_column` 核实的目标行锚定对象，再核对字段与汇总；同一作用域内字段定位到身份列另一对象时记 `no_basis` 并保留定位证据，不制造假失败、不采信错误行；产物没有任何身份锚点时不得只凭标题、总数或碰巧相同的文本判通过，只记证据不足或阻塞，无法唯一定位保留 `ambiguous`。异常后基于已保留的对象、状态、入口与未解释差异选能区分竞争解释的下一步并记录被否定项；被反驳的解释不再机械重试，无新证据时写明阻塞或剩余风险。探索清单清空或阶段收尾不等于正式验收完成；未决写入、恢复待测与重要新方向须保留在遗留项。

总体技术结论使用“通过 / 不通过 / 待核实”，且必须附范围限定；结论不得高于探索清单`gate`给出的上限，`ready`未清空或必查视角无记录时只能给“待核实”：
- **不通过**：有证据表明必选验收条件失败，或存在未闭环的阻断/严重产品缺陷；同时列出未知项。
- **待核实**：没有已证实的上述失败，但必选项未执行、被阻塞、被隔离、证据不足，或业务判据未明确。不能包装成有条件通过。
- **通过**：当前版本与环境中，全部必选项已实测且证据满足判据，无未闭环阻断/严重问题；仍须披露非必选缺口与残余风险。
- **业务签收**：单独标记“待业务确认 / 已签收 / 未接受”，只有真实签收记录才能标为已签收。

## 7. 阶段收尾的固定交付

见第 1 节末段「gated 阶段交接时向用户的固定交付」：交接包路径、下一阶段建议模型（可选）、同会话明确授权示例与跨会话原确认文本（含确认码，仅跨会话校验）、本阶段产物清单与遗留缺口、进入下一阶段仍缺的本轮授权项（没有则写“无”）。只读 autonomous 路径不 checkpoint，按脚本实际条件单会话完成并交付结论。

### 交接说明（checkpoint 的 note 与 artifacts）

- **S1→S2**：`note` 写业务承诺、已构造的反例、授权边界引用、对象基线、最值得验证的风险；`artifacts` 挂需求/评审/用例/风险面等原始产物指针，必要产物不能被摘要替代。
- **S2→S3**：`note` 只写事实、首败与正常对照、差异、未执行项、证据索引和限制，不预填缺陷结论或通过判断；新会话只对冲突、缺证与版本变化回读必要原文。
- 固定交付仍为五样；进入下一阶段仍缺的本轮授权项继续在收尾时列明，没有写“无”。

## 8. 已知盲区与诚实边界

- 确认码存在状态文件里，能读文件的智能体理论上可自行填入。它防误操作与蒙混，不防有意伪造；gated 模式下控制点是用户明确授权原话经可信输入通道传入、受限整句匹配与交接只消费一次；autonomous 的放行记录如实标 `by: executor` / `verified: false`。
- 同一进程自拟一个会话标识或授权句即可通过 `resume`。所以放行记录是否可信，靠报告里如实写明放行人（`by: user_declared`、`verified: false`），而不是靠脚本拦。
- 模型与思考强度只是建议，实际未知可留空；脚本不换模型、不伪造实际模型，只保留路由差异的警告提示。
- 主提示词瘦身后，原先写在主提示词里的操作细节以本文件为准；两处不一致时按主提示词。
## 9. 用户可见产品链闭环与交付真实性细则

agents 主文件第 12 条总纲引用的断言细则（执行时逐项核对，不得因数据源正确跳过）：

- 文件落盘且可打开（凡声称"已生成文件"）；
- 图片/媒体实际加载（凡声称"已上传图片"）；
- 页面独立重开读回、危险操作完成确认后状态真实变化；
- 展示契约逐项独立断言：字段列名、百分比合计、思考/内部信息是否暴露、环境地址等用户可见内容——不得因为数据源正确就跳过展示层。
