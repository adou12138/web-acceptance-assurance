# Agent 对象交互与承诺核对（LH-AGENT-01~09）

> 单一映射索引：本文件登记 Agent/对话式对象专项核对能力的触发节点、命令、
> 产物与消费方（v2.13.1-dev，源于 TAPD 1037937 十八条外部漏测反馈的通用化
> 演进）。方法与 `references/discovery-capabilities.md` 同纪律：**只做校验、
> 派生与披露，不判定业务断言**；产物不含 verdict/severity，最终裁决仍由
> 主体按 `runbook-gates.md` §3 映射回填；按业务风险选用，不因未跑某能力
> 自动降结论，但**声称要覆盖该面却拿不出产物**照批次门禁压"待核实"。

## 一、九个施工项 → 脚本 → 主链节点

| 施工项 | 能力 | 机械脚本（产物 schema） | 主链消费节点 |
|---|---|---|---|
| LH-AGENT-01 | 自然意图与提示词诱导检查：自然意图优先，明确要求只作对照，不得反向替代 | `scripts/intent_probe.py`（`intent-probe/1`） | 需求分析（提取必返承诺）→ 用例规划（probe plan）→ 首批执行（compare） |
| LH-AGENT-02 | 字段契约与跨载体一致性：必返/条件/额外/禁止/有意差异/未确认六类；重复列、缺列、禁列、错位、必返空值、链接列对应关系、行唯一键、分页披露逐载体出账 | `scripts/field_contract.py`（`field-contract/1`）；`scripts/result_check.py check` 的可选 `spec.table_structure` | 用例规划（契约分类）→ 证据采集（逐载体核对）→ 交付前 |
| LH-AGENT-03 | 配置初态、旧值与变更语义：状态链八步核对（缺步骤逐项披露 chain_step_missing）；旧值冲突不被最终保存成功掩盖 | `scripts/config_state_chain.py`（`config-chain/1`） | 用例规划（状态链设计）→ 证据采集 → 裁决 |
| LH-AGENT-04 | Agent 完整回复与主动声明核查：声明八类分账；主任务与附加声明互不覆盖 | `scripts/reply_claims.py`（`reply-claims/1`） | 首批执行（register）→ 裁决（audit） |
| LH-AGENT-05 | 链接业务可达性与后续操作闭环：页面能打开≠入口正确；主站等价入口同条件对照（control_entry）；副作用不因检查链接自动授权 | `scripts/link_closure.py`（`link-closure/1`） | 证据采集（逐链接）→ 裁决 |
| LH-AGENT-06 | 能力、权限与拒绝后引导一致性：拒绝原因、替代建议、同身份可完成性独立核查 | `scripts/rejection_guidance.py`（`rejection-guidance/1`） | 首批执行 → 裁决 |
| LH-AGENT-07 | 混合输入、语义冲突与澄清：歧义须澄清或按明确规则；合法自由文本不误判；澄清≠写审批 | `scripts/semantic_clarify.py`（`semantic-clarify/1`） | 用例规划（输入矩阵）→ 首批执行（audit） |
| LH-AGENT-08 | 生成产物、媒体与内容承诺真实性：引用→存在→可加载→内容可识别→对象一致五层，验证层次如实披露 | `scripts/media_promise.py`（`media-promise/1`）；配合 `result_check.py` | 证据采集 → 裁决 → 交付前 |
| LH-AGENT-09 | 真实载体与交互体验探索：预览/表格/按钮/跨终端的实际表现；无明确契约记体验建议，不升级确定缺陷 | 方法能力（无独立脚本）：复用 `exploration_state.py`、`ui_metrics.py`、`copy_consistency.py` + `field_contract.py` 的载体维度 | 动态探索（readonly_lead / 观察候选）→ 裁决（建议分账） |

## 二、七类执行节点接入要求

| 执行节点 | 接入要求 | 用什么 |
|---|---|---|
| 需求分析 | 提取明确承诺、默认行为、隐含假设、有意差异及待确认能力；逐字段落契约六类 | `field_contract.py classify`（`unassigned_fields` 必须归零或说明） |
| 用例规划 | 区分自然意图、指定要求、状态对照、载体、后续入口和独立判据；自然意图探针优先排程 | `intent_probe.py plan`、`semantic_clarify.py plan`、状态链设计（`config_state_chain` 输入） |
| 首批执行 | 检查实际完整回复是否存在未纳入计划的字段、链接、建议或产物；新发现可验证声明进闭环 | `reply_claims.py register` + 对照计划差异；新发现走 `closed_loop.py` 观察→候选→任务 |
| 动态探索 | 新发现的可验证声明进入现有观察、候选、任务池或修订流程；载体体验线索记 readonly_lead | 本表各脚本产物作为观察证据；`observation_bridge.py` / `task_pool.py` 转正 |
| 证据采集 | 分别保留回复、页面、预览、下载、目标页等真实证据；每类载体独立出账 | `field_contract.py structure`（按 carrier_id）、`link_closure.py`（逐链接）、证据等级按 `execution-evidence.md` |
| 裁决 | 主任务结果、附加声明、需求疑点、体验建议分别处理；待确认与缺陷分开 | `reply_claims.py audit` 三本分账、`rejection_guidance.py`（capability_difference_pending）、`config_state_chain.py`（masked_by_final_success） |
| 交付前 | 逐项对账已识别承诺、已验证范围、未验证内容及原因 | 各脚本产物的 counts/notes 随交付披露；未验证声明以 pending_confirmation / not_observed 原样列出 |

## 三、使用要点（防误报与防掩盖）

- **自然意图优先**：`intent_probe.py plan` 会拒绝"只有明确要求"的 spec；自然探针建议独立会话（`isolated_session`），同会话先问明确要求再问自然问题会污染结果。明确要求对照通过**不改变**自然意图场景的结论（`retained_difference` 保留）。
- **字段契约不是网页字段照搬**：仅存在于主站且未承诺返回的字段不自动判缺陷（落 `intentional_difference`/`extra_allowed`/`unconfirmed_web_capability`）；合法多级表头用 `duplicate_headers_allowed` 声明；明确允许的分页差异只披露不判缺陷。
- **旧值冲突独立保留**：`config_state_chain.py` 中 `old_value_conflict` 带 `masked_by_final_success` 标记——最终保存正确不能覆盖修改前状态陈述错误；初态语义区分（从未配置≠主动关闭、未设置≠设置为零、总量≠周期量）由调用方以 `state_kinds` 成对提供。
- **附加声明独立分账**：`reply_claims.py` 的 `main_task_result` 与 `claim_anomalies` 互不覆盖；无法证实的能力声明进 `pending_confirmation`，不直接报缺陷；`related_to` 由调用方依回复原文声明，命中即记自相矛盾候选。
- **链接核对看闭环**：`link_closure.py` 中模块/对象/资格/承诺操作/终端/范围限定任一不符即 `entry_mismatch`；有副作用的后续操作未获授权记 `not_authorized`，不因检查链接自动获得授权。
- **能力差异先进待确认**：`rejection_guidance.py` 中"网页存在而 Agent 称不支持"默认 `capability_difference_pending`，只有需求明确承诺 Agent 支持（`agent_support_promised=true` 且带 `promise_source`）才升级确认缺口；网页存在入口≠当前角色可操作。
- **澄清与写审批分开**：`semantic_clarify.py` 中涉及写入的记录同时核对 `write_approved`；合法自由文本（`free_text_allowed=true`）不判缺陷。
- **媒体承诺分层披露**：`media_promise.py` 的 `verified_layer` 是当前能证明的最高层；内容识别层只凭外部证据，资源存在不能替代内容正确；不新增任何媒体识别依赖。

## 四、来源与回放

本组能力源于 TAPD 1037937 十八条外部漏测反馈的通用化演进（施工项编号见任务书，
F01~F18 仅作已知样本回归编号，不是运行时检查表）。脱敏合成回放见
`tests/test_history_1037937_f18_replay.py`（经上述脚本真实入口消费）、跨业务
泛化对照见 `tests/test_cross_business_generalization.py`、端到端串联见
`tests/test_lh_agent_chains.py`（终点消费者为 `closed_loop.py`）。
真实链路效果尚未经独立盲测证明，不得宣称检出率提升。
