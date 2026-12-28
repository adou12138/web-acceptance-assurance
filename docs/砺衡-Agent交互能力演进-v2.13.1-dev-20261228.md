# 砺衡 Agent 类需求验收能力演进交付报告（v2.13.1-dev）

- 日期：2026-12-28
- 基线：HEAD `ebd5992eadead3c4c1f9a536f2e5b3fb7e2ee040`，plugin version 2.13.0，development baseline 2.13.1-dev
- 任务来源：TAPD 1037937 十八条外部漏测反馈的通用化能力演进（LH-AGENT-01~09）
- 配套数据：`docs/samples/20261228/`（UTF-8-sig CSV 五份：sample-groups / F18追溯表 / 修改文件清单 / 回归结果摘要 / AC对账）

**结论口径**：相关基础机制已实施并通过对应本地验证；真实 Token/耗时收益与缺陷检出率提升**尚未通过独立盲测或真实新需求对照证明**，不得表述为漏测率改善。18 条已知样本回放与跨业务样本均为合成脱敏夹具（离线模拟显式标记），不代表真实网站实测。

## 一、修改前后能力差异清单

**原有能力**（2.13.1-dev 基线）：三阶段闸门与台账、对抗探针、闭环六阶段、产物核对器 result_check（六态分账）、知识库可拔插边界、独立推理规范。断点：对 Agent/对话式对象缺少九类通用核对能力——自然意图会被提示词诱导掩盖、字段契约只有"与网页一致"总体断言、配置只查修改后值不核旧值、Agent 主动附加声明被忽略、链接只验存在不验业务闭环、拒绝止于"是否正确拒绝"、语义冲突可被自行解释掩盖、媒体承诺只看资源存在、载体体验探索无纪律。

**本次新增**（8 个通用脚本 + 1 个既有脚本扩展，全部 stdlib、无业务词硬编码、产物只披露不判定）：

| 能力 | 脚本（schema） | 核心不变量 |
|---|---|---|
| 自然意图 vs 提示词诱导 | `intent_probe.py`（intent-probe/1） | 自然意图优先；明确要求只作对照；对照通过不改变自然场景结论（retained_difference）；只有对照结果时整体记 reverse_substitution_detected |
| 字段契约与跨载体一致 | `field_contract.py`（field-contract/1） | 六类契约分类；重复列即使值完整也识别；错位行、必返列空值、链接列对应关系逐行披露；合法多级表头不误报；预览与实际文件逐载体独立出账 |
| 配置初态/旧值/变更语义 | `config_state_chain.py`（config-chain/1） | 旧值冲突带 masked_by_final_success——最终保存正确不掩盖；状态链缺步骤逐项披露（chain_step_missing，final_effect 可选）；状态语义由调用方成对提供、机械比对 |
| 完整回复与主动声明 | `reply_claims.py`（reply-claims/1） | 主任务与附加声明三本分账互不覆盖；无法证实进待确认；related_to 自相矛盾候选 |
| 链接业务可达闭环 | `link_closure.py`（link-closure/1） | 页面能打开≠入口正确（模块/对象/资格/承诺操作/终端/范围/同条件对照任一不符即 entry_mismatch）；副作用未授权记 not_authorized |
| 拒绝后引导一致性 | `rejection_guidance.py`（rejection-guidance/1） | 能力差异先进待确认；网页入口≠角色可操作；单项能力不得外推全模块 |
| 混合输入与澄清 | `semantic_clarify.py`（semantic-clarify/1） | 歧义须澄清或按明确规则；合法自由文本不误判；澄清≠写审批 |
| 媒体与内容承诺 | `media_promise.py`（media-promise/1） | 五层核查（引用→存在→可加载→内容可识别→对象一致），verified_layer 如实披露，不以资源存在替代内容正确 |
| 产物核对扩展 | `result_check.py` 可选 `table_structure` | 不改变既有六态语义；结构发现单独出账 |

**剩余限制**：媒体内容识别层只凭外部证据（不新增识别依赖）；状态语义区分、歧义判断、资格证据由调用方依据独立页面证据声明，脚本不猜业务；真实 Agent 会话与真实网站行为未实测。

## 二、18 条漏测反馈追溯

逐条见 `docs/samples/20261228/F18漏测反馈追溯表.csv`（ID/反馈摘要/施工项/触发检查/漏测位置/新方法/回归去向/验证结果/合法对照/是否明确承诺 十列）。要点：

- 全部 18 条经 `tests/test_history_1037937_f18_replay.py` 以真实脚本 CLI/库入口消费（21 项断言），禁止关键词比对的约束由夹具结构保证；
- F04/F05/F09/F11 三类表现按"明确需求/能力差异/体验建议"三账处理：待确认与体验建议均不直接报缺陷；
- 编号 F01~F18 仅作已知样本回归编号，不进入通用运行时检查表。

## 三、主链接入（AC13）

新能力全部经 `references/agent-interaction-checks.md` 单一索引接入七类执行节点（需求分析→用例规划→首批执行→动态探索→证据采集→裁决→交付前），回链入口：agents md §六（两行）+ §四能力行、methodology、autonomous-testing 第 8 节、runbook-gates §5.1、exploration-runtime、execution-evidence、discovery-capabilities §三点五、ai_feature_testing 第 8 节、README（计数 75 + 8 条清单 + references 35 项）。消费证据：`tests/test_lh_agent_chains.py` 三条链路把各脚本产物经既有 `closed_loop.py` 状态机（观察→候选→登记任务→审计链）消费并全部通过；`result_check.py` 直接消费 `field_contract.check_table`。

## 四、回归与效果验证（四层）

| 层级 | 内容 | 结果 |
|---|---|---|
| 1 原有能力防退化 | 全量 `pytest tests/`（初审轮 2366 passed；复审轮 2375 passed / 3 failed 均为修改前既有环境性失败 / 1 skipped / 496 subtests，3 分 52 秒） |
| 2 已知样本回放 | `test_history_1037937_f18_replay.py`（18 条经真实入口） | 21 passed |
| 3 跨业务泛化 | `test_cross_business_generalization.py`（订单/成员/报表/活动 × 正常/异常/合法例外/证据不足 + AC12 源码词表扫描） | 21 passed |
| 4 链路串联 | `test_lh_agent_chains.py`（三条代表性链路→closed_loop 终点消费者） | 3 passed |

明细：基线（改动前）同一命令 2224 passed / 4 failed——其中 test_reference_links 失败由本轮 README 更新修复，其余 3 项 kb 失败前后一致；新增收集 151 项（8 个新脚本单测 95 + result_check 扩展 3 + F18 回放 22 + 跨业务 23 + 链路 3 + 守卫 1；含复审轮 9 项）。

说明：修改前既有失败 3 项（test_kb_query ×2、test_kb_enrichment_consumption ×1）为知识库共享引擎探测的环境性问题，与本轮改动无关、本轮未触碰该模块；基线中原有的 test_reference_links README 计数失败已由本轮 README 更新顺带修复。本轮引入失败 0。

## 五、验收标准逐项对账（AC01~AC16）

16 项全部满足，逐项证据见 `docs/samples/20261228/AC对账.csv`。机械能力 16/16（每项都有脚本自动判断与测试证据），方法能力 0 项——本轮交付的九个施工项中 LH-AGENT-09 载体体验探索以纪律条款落地（exploration-runtime 新节），其"体验建议不升级缺陷"的裁定由 field_contract/link_closure 的机械披露支撑，未按方法能力单独记账。

## 六、残余风险与未验证能力

1. **真实效果未证明**：全部验证为本地合成夹具；真实 Agent 会话、真实网站、真实 Token/耗时收益未经独立盲测对照。
2. **外部证据依赖**：媒体内容识别（L4）、对象归属（L5）、状态语义区分、资格证据均需调用方提供独立证据；证据缺失时脚本如实停在对应层（content_unverified/not_observed），不会自动升级为缺陷结论，但也意味着无人提供证据时这些层不会被验证。
3. **业务词表扫描的边界**：AC12 词表扫描覆盖 11 个问卷星专属词，不能证明"任何具体业务规则"都未硬编码；脚本内部仍保留少量通用示例措辞（如"升级入口"）。
4. **对照代判的残余面**：intent_probe 的配对逻辑覆盖自然意图/明确要求/等价改写/连续追问/复合意图五类，但探针输入质量仍取决于规划者对"必返字段"契约的提取质量。

## 七、方案与目标自检审核轮（2026-12-28 复审，同日修复）

对照任务书逐条 + `references/self-check.md` 交付问复审，发现并当场修复 5 项缺口：

| 缺口 | 来源条款 | 修复 |
|---|---|---|
| 错位（行宽≠表头）、必返列空值/不可用状态、链接与对应记录关系 三类结构检查缺失 | LH-AGENT-02 列表核对清单与验收 | `field_contract.check_table` 新增 `misaligned_row`/`empty_required_cell`/`link_column_empty`/`link_column_missing`（+3 测试） |
| 主站等价入口同条件对照未实现 | LH-AGENT-05 检查项 | `link_closure` 新增 `control_entry`（divergence 计 entry_mismatch；未核记 `control_entry_unverified` 披露）（+3 测试） |
| 状态链步骤完整性不披露 | LH-AGENT-03 完整状态链 | `config_state_chain` 新增 `chain_step_missing`（六必选步骤，final_effect 可选）（+1 测试） |
| F18 追溯表缺历史列 | 交付要求第 2 条"每条样本补充记录" | 追溯表补「历史用例或既有证据/历史明确断言/历史是否执行/应有的正向对照」四列，依据 `交付/网页测试结果-证据复核版.md` 明细表保守映射，无法对应的如实写"无" |
| 成员/报表两类缺独立合法例外 | 6.3 "每一类都要包含…合法例外" | 跨业务测试补 RJ-M4（能力边界如实声明不报缺陷）与 M-R4（仅生成入口不冒充已交付）（+2 测试） |

**自检问对照（references/self-check.md）**：本任务是专家包能力开发，不是需求验收轮——开工前 7 问与交付前 1/2/15/16/17 问（台账、ui_handoff、delivery_ledger_binding、data-shapes、delivery_reconcile）针对"被测需求的正式执行"，本轮无被测需求执行，按其精神核对如下：①证据等级——全部样本为合成模拟，报告按 E2/E3 口径写"待核实/不外推"，未冒充 E1（对应问 12 driver 纪律：夹具=离线模拟，不计真实执行）；②"已声明阻断"与"未覆盖"分栏——主报告第六节残余风险与未验证能力单列（对应问 5）；③新增场景独立编号——F01~F18/XB-*/CHAIN-* 均独立编号，不改写历史台账（对应问 18）；④恶劣/无判据项开工即列——LH-AGENT-09 体验建议与无展示契约项在 exploration-runtime 新节固定为"建议不升级缺陷"（对应问 6）；⑤翻案/去向——审计轮发现的 5 项缺口在本节逐条登记修复去向（对应问 19）。

修复后回归：受影响测试全绿（本轮复审未引入失败），全量回归数字见第四节；F18 追溯表 14 列、AC 对账与修改文件清单 CSV 同步更新。

## 八、版本与注册

- 插件版本保持 2.13.0（权威源 `plugin.json`），开发基线 2.13.1-dev 延续，未跳大版本、未推送远端、未对外发布；
- `build/validate_manifest.py`：plugin.json 最小结构校验通过；
- 全量回归与引用守卫（test_reference_links 11 passed + 30 subtests）通过；
- Git：本次变更以一次提交落库（工作树在提交前含 8 个新脚本、10 个新测试文件、7 个文档改动、README、样本与交付材料）。
