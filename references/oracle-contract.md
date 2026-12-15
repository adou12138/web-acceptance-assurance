# 风险面与判据登记（adversarial-plan 契约）

定位：对抗循环启动前，把"风险面—判据—对抗义务"登记为一份伴随契约文件 `adversarial-plan.json`（下称 plan）。plan 是对抗执行的唯一判据事实源：探针只能从 ADV 义务出发，事件（EVT）只引用 ADV，复核只引用事件产生的候选。字段形态见 `schemas/adversarial-plan.schema.json`，机器校验用 `scripts/adversarial_data.py`（`load` / `validate` / `fingerprint` 三个入口，标准库实现）。

## 三类条目

### SURF（风险面条目）

每个高风险交互或未证实假设登记一条风险面，字段：入口（entry）、角色（role）、状态（state）、数据（data）、依赖（dependencies）与**失效假设**（failure_hypothesis，写清"怀疑哪里会怎么坏"），并给风险等级（high/medium/low）。失效假设没有依据时不编造根因，写"假设待核验"并说明怀疑点。surfaces 不允许为空——没有风险面就不启用对抗循环，而不是空跑。

### ORC（判据条目）

每条判定依据登记一条：来源 `source` 只允许 REQ / AC / contract / invariant / req_issue 五类枚举（需求原文、验收标准、接口契约、明确业务不变量、需求可疑点），观测入口（observation_entry，写明从哪里观测到什么）与适用条件（applicable_condition）。模型自猜的规则不得登记为 ORC——先按 `adversarial-testing.md` 记"待核验"，确认后再入账。

**独立判据的同源判定（v1.55 R2）**：台账 `oracle_source=independent` 时必须同时声明 `oracle_scope ∈ {cross_system, cross_module, same_backend}`。同一后端/同一数据表的另一个视图（如同域接口换参数、页面 DOM 再读一遍）**不算独立**——额度任务把 `SubAccountResource.ashx` 的接口读回当独立通道，实际与界面同源。台账落账即拒绝 `independent + same_backend` 组合；未声明 scope 按同源嫌疑计（same_source_unverified）。真正的独立通道来自不同系统或不同模块：交易流水页、素材库、真实扣减行为、第三方账单。

**CLI 封装与裸 HTTP 同源（v2.7.1）**：被测对象是 CLI/命令行包装时，CLI 命令与它调用的裸 HTTP action 共享同一后端——按 `same_backend` 计，只能用来定位"封装层 vs 接口层"差异（例如 CLI 请求体与直调请求对照），**不能算独立业务判据**；写操作结论仍需带外通道（另一入口读回、独立页面/第三方视图、不同系统数据）。

**接口专项（api-test）的调用判据与认证校准（v2.7.1）**：
- 按**验证目标**决定是否调用：需要验证 HTTP 契约、核对 CLI 之外的接口行为、或定位封装与接口差异时调用；只做界面/功能黑盒且无接口判据需求时不必强套。
- 调用前先契约审查（schema/契约文件作输入）；目标环境、认证方式与响应口径先用**单条只读请求**校准。
- **认证失败 = 测试前置未满足**，记测试阻塞/环境前置，不计为业务接口失败或产品缺陷（例如带占位符/未展开的 Key 发出 401，不得统计成接口 FAIL）。
- catalog 中 `source=builtin/shortcut`（`action=builtin:*`/`shortcut:*`）的本地工具与快捷条目（completion/skill/diagnostics/url/preview-url/shortlink 等）不计入 HTTP 接口覆盖分母——覆盖分母只算 `source=api` 的 HTTP action。

**判据独立性四项定义（借鉴清单改进方案 G3 第一批，登记制）**：同源判定只回答"通道独不独立"，宣称"多判据交叉"还需要逐对登记四项独立性——缺项时交叉结论的采信上限按未登记压档：

1. **来源契约条款不同**：两条判据的 `source` 指向不同的 REQ/AC/contract/invariant 条款，同一条款的两种解读不算；
2. **观测通道不同**：`observation_entry` 使用物理上不同的采集通道（同源判定 same_backend 不算，见上）；
3. **断言逻辑不同**：两条判据的比较/判定逻辑不得复用同一段检测代码路径（实现来源多样性是共同盲区的缓解项）；
4. **变异不共杀**：同一变异算子不会同时杀死两条判据——以 `assertion_mutation.py` 的杀伤记录佐证，同杀对不满足独立性。

登记口径：**不新增 plan schema 字段**（避免第二事实源），四项逐条写进复核记录（`finding-triage.md` 候选复核）与报告披露；只登记不机械阻断——关键路径上"每问题 ≥2 条满足独立性四项定义的判据"是 G3 验收判据，由裁决按登记完整性压缩结论上限。

（四项登记完整性可用 `independence_register.py` 机械校验，产物 `independence-audit.json`、未登记与不成立分账；见 `discovery-capabilities.md`。只校验不判定、不新增 schema。）

**持久化面与逐轴覆盖（v1.56 S2/S3）**：涉及持久化写入的 SURF 须声明 `persistence: true`——
声明后台账零条 `data_consistency` 记录即缺口（`consistency_path_absent`，额度任务原形：
流水页从未访问=0 条记录）；多资源/多变体面声明 `resource_axes`（轴名清单），执行记录用
`axis` 标注落在哪个轴上，任一轴零记录即缺口（`axis_uncovered`，额度实证：sms 有通道、
OCR/多媒体/实人零通道）。

**计划参数与实执行对照（v1.56 S4）**：义务项（ADV）可声明结构化 `probe_inputs`
（`[{field, op ∈ eq/ne/lt/le/gt/ge/in/range, value}]`——边界必须有 schema 才可机械判定）；
执行记录用 `adv_id` 关联义务、`actual_inputs` 记录实际输入取值。声明了 probe_inputs 的
ADV 无关联记录 → `probe_inputs_unexecuted`（披露）；有记录但实执行不满足声明边界 →
`probe_input_mismatch`（缺口）——F2 场景机械化：ADV-01 声明"余额恰差一单位"、
实执行"余额 100 填 200"，旧流程只能靠人眼发现。

### req_issue（需求可疑点判据）与需求批判

批判者不只批判实现，也批判需求本身。评审阶段产出的**需求可疑点**（遗漏 / 冲突 / 隐含假设 / 业务合理性存疑，见 `skills/requirement-review/SKILL.md` 的伴随文件约定）登记为 `source=req_issue` 的 ORC，驱动"挑战需求"类探针：验证产品在需求未定义、自相矛盾或违背业务常识之处的行为是否可辩护。纪律：

- req_issue 探针的产物**只能是"需求问题候选"或"待业务确认"事项**，不得直接判产品缺陷——实现按一条错误需求正确执行时，错的是需求不是实现；
- req_issue 候选 accepted 后归入**需求问题清单**（关联 REQ-，走需求问题分账），不建产品 BUG-；若实现同时违背了其它已确认规则（REQ/AC/contract/invariant 判据），另行走正常产品候选流程，两账不混；
- 需求可疑点未澄清前，相关功能点的"通过"结论保持"待业务确认"标注，不以需求原文单方判定。

**缺输入也是需求可疑点**：需求或被测对象明显需要某类材料而实际未提供时，不得只让对应能力块静默不启动，须登记 `source=req_issue` 的 ORC 并进需求评审的待确认清单：

- 页面需求但未给设计稿 → "还原度无验收基准"，可走页面 UI 走查但不得写"还原度"；
- 有接口需求但未给契约文件/接口清单 → "契约不可审查、契约驱动与 M2/M3 无法建立"；
- 被测对象本身是对话式 Agent/助手但未走 Agent 专项 → "多轮、审批、澄清与副作用路径未按专项口径覆盖"。

这类条目属"需求问题候选"，不是产品缺陷；若同一功能另有已确认规则被违背，另行走正常产品候选流程。质疑须带可核对的事项（缺什么材料、影响哪类判据），不接受一句笼统抱怨。

边界：`scripts/input_inventory.py` 只能机械识别 Figma URL/导出物、OpenAPI/Swagger 结构、`.har` 抓包；ShowDoc、Confluence 等需登录或纯 Markdown 契约仍靠评审阶段人工登记，不得因为脚本没识别到就当作材料不存在。

### ADV（对抗义务条目）

每个待执行探针登记一条义务：必须关联至少一条 SURF（surface_ref）与一条 ORC（oracle_ref）、探针类型（probe_type：challenge / fault_injection / timing / permission）、预算（budget，探针数/时间盒/副作用配额任一口径）与状态（status：planned / executed / cancelled）。状态只能由主会话按事实更新；executed 必须有对应 EVT 事件佐证（见 `finding-triage.md`）。

## ATK（攻击假设条目）：与 SURF 并列的第二条轨道

攻击假设（`ATK-`）是**独立于 plan 的登记条目**，走自己的校验轨道，与需求来源的 SURF 平级并列，互不替代。

**为什么另立轨道**：SURF 要求"可证伪预测"（`failure_hypothesis` 写成"如果 X 则 Y 会坏"），是因为需求来源的风险面必须能被证伪。而攻击假设的价值恰恰在于**模糊与整体**——"这个功能大概会在某个地方不对劲"这种直觉，拆成单条预测就失去了攻击力。强迫 ATK 套用可证伪格式，等于消灭它。

**字段**（`scripts/attack_coverage.py --atk` 读取，数组或含 `assumptions`/`atk`/`entries` 数组的对象）：

| 字段 | 说明 |
|---|---|
| `id` | `ATK-` 前缀 + 稳定标识，跨轮次不变号 |
| `hypothesis` | 模糊假设。允许不精确，但不得为空 |
| `validation_path` | 验证路径：人工步骤、场景推演、代码走读均可，**不要求脚本探针** |
| `impact` | 影响面：功能 / 数据 / 权限 / 体验 / 其他 |
| `status` | 未执行 / 执行中 / 命中 / 未命中 / 无法验证 |
| `linked_tc` / `linked_ac` | 可选。关联则填 ID；**不关联不构成排除理由** |
| `severity` | 可选。blocker / major / minor；缺省按影响面推定（功能/数据/权限 → major，体验/其他 → minor），显式登记优先 |
| `note` | 可选。自由备注 |
| `verified_by` | 可选。这条结论（尤其「未命中」）是怎么得来的：`practical`（实操探针）/ `simulation`（场景推演）/ `code_walk`（代码走读）/ `unknown`。缺省 `unknown`——旧台账零改动兼容，不触发任何证据门禁 |
| `attempt_id` | 可选。`verified_by=practical` 且判「未命中」时的首选证据：绑定执行台账 FINISH 事件（见下） |
| `evidence` | 可选。降级证据路径：`[{"path","sha256"}]` 数组，落盘文件+哈希的完整引用（不是 `Path.exists()` 的放宽版）。仅当该 ATK 确实不依附任何执行时使用，`note` 须写明为何没有 `attempt_id` |

**校验规则**：

- `status=未执行` **不触发**结论上限——允许假设长期悬置。这是对低质量假设的**有意让步**：代价是低质量 ATK 也能存续，靠披露与抽样复核间接施压。
- `status=命中` 且 `impact` 属功能/数据/权限 → 升级为严重度复核候选；**尚未裁定闭环时结论上限压"待核实"**。
- 其余状态（执行中 / 未命中 / 无法验证 / 体验类命中）只作披露，不压上限。
- **「未命中」的证据等级门禁（M1）**：判「未命中」且 `verified_by` 为 `simulation`/`code_walk`（推演/走读）且 `impact` 属功能/数据/权限时，须 `--replay-note` 点名该 ATK 并引用既有观察（解释为什么不复打），或补一条实操探针——纯脑内推演不得冒充否定结论的证据。`verified_by=practical` 判「未命中」时**不可用 `--replay-note` 豁免**（一句话解释证明不了"做了实操"），须满足其一：① `attempt_id` 绑定台账 FINISH——该 attempt 已登记、status 为 PASS/FAIL、`evidence_grade` 为 E1（旧格式未设按历史兼容处理，降级为 notice 披露）、`linked_tc` 非空时 FINISH 的 `case_id` 必须与之匹配（防止拿任意 E1 记录挂攻击面）、证据文件读时哈希复核通过；② `evidence` 落盘文件+哈希核验通过。两者皆无 → gap（`atk_practical_negative_unproven`）。旧格式判定只认 `evidence_grade` 键缺失或 null——键存在但为空串或非法值只能来自手工拼 JSON 绕过工具写入，属新写入规避，判 gap 不放行。绑定通过但 `linked_tc` 为空且 `linked_ac` 非空时，覆盖关系未经自动核验，单列 notice `atk_practical_negative_link_manual` 披露人工核对义务（只披露，不压结论上限）。体验类「未命中」不受此约束——不扩大义务。

**两条逃逸口只堵「留痕」，不堵「免义务」**（只披露、不改判定）：

- 把「未命中」改标「无法验证」即不适用 M1 的证据义务（义务只约束「未命中」）——「无法验证」按验证方式分布披露（notice `atk_unable_to_verify`），进报告披露页。
- 不填 `verified_by`（缺省 `unknown`）即绕过 M1——台账 FINISH 已携带 `evidence_grade`（新格式）时，未声明验证方式的「未命中」条目单列 notice `atk_negative_verified_by_unset` 逐条确认；旧台账不触发该披露。
- **闭环的判定与缺陷复核同一口径**（见 `finding-triage.md`）：`rejected`（判为误报）已定性，闭环；`accepted` **且已关联 BUG**（`tie_to_bug` 非空）闭环；`accepted` 但未建 BUG、或 `unresolved`（未裁定）、或缺 verdict，**均视为未闭环**，仍压"待核实"。只有一条复核记录不等于已裁定。复核 JSONL 为追加写入，同一候选可能有多条记录——**判定只认每条候选的最新一条记录**（追加顺序末条为准）：历史记录不得永久压上限（先 accepted 未闭环、补建 BUG 后追加关联的候选应解除），也不得被旧裁定盖住（翻案后的新未闭环记录照压）；`adversarial_gate` 与 `attack_coverage` 两侧折叠口径一致。
- **ATK 存续不依赖事后 amend 纳入计划**：登记时即为合法条目。计划外的 ATK 不计入 `surfaces_beyond_plan`（那是需求轨道的指标）。
- 字段缺失、ID 前缀非法、枚举越界 → 报缺口，不默认通过。

ATK 与 SURF 的产物都可以进入第 4 类交付物（见 `output-templates.md`）；ATK 的复核记录走同一套候选状态机（见 `finding-triage.md`），`finding_id` 用 `ATK-` 编号。

## 冻结来源指纹

plan 头部 `source_fingerprints` 必须登记两枚 sha256：

- `material`：本次需求材料（需求文档/正文文件）的内容指纹；
- `cases_json`：cases JSON 的内容指纹。

指纹在 plan 定稿时计算并冻结；需求或用例资产变更后指纹失配，须重建或显式重新登记 plan，不得沿用旧 plan 挑战新版本。`scripts/adversarial_data.py` 的 `validate` 支持传入实际文件路径复核指纹一致性，失配报错。

## 风险面不可用单条 PASS 抵消

一条 SURF 覆盖缺口不能被另一条 SURF 的通过掩盖：SURF-001 的探针未执行或被阻塞时，不得以"SURF-002 已挑战通过"为由把结论上限恢复为通过。对抗补充门禁（`scripts/adversarial_gate.py`）按条目逐条核算：必选高风险 SURF 无对应已执行探针即压低上限；同理，风险面登记后不得通过删除 SURF 条目来"清零"未覆盖项，取消探针只能把 ADV 置 cancelled 并写明理由，SURF 本身保留在账上。

## 与既有资产的关系

plan 只登记对抗专用的风险面与判据，不复制 cases JSON 的用例内容；判据与既有 REQ/AC/R-xx 用引用关联（ORC.source + source_ref），不另立编号体系。plan 是只读输入：门禁脚本只读不改；更新由主会话按单写者纪律改写 plan 文件本身。
