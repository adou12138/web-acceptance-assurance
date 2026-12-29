# 运行期发现能力调用索引（discovery-capabilities）

> **单一权威索引**：本文件是 7 个"发现/补漏"机械能力脚本的触发时机、命令、产物、消费方、适用条件与等价物关系的唯一登记处。**它不是第四套维度事实源、不判定业务**；其余 reference/agents 只指向本表，避免能力散落多处造成接线漂移（历史成因：脚本进了 README 文件清单，却没有任何执行期文档告诉 agent 它存在、何时调、产物给谁 → 能力空转）。

## 一、纪律（先读）

- **按需选用，不强制配比**：这些是"可选深挖武器"，按任务风险与可观测性选用；**不因未跑某能力而降低结论**（遵循 `agents/web-acceptance-assurance.md` §五"不强制凑满、不按固定配比判断质量"、§九"更用力找问题不需要许可"）。
- **声明性登记**：跑到即交产物作证据；判断本次不适用则登记"为何不适用"（空清单也声明"已评估"）；**只有"声称要覆盖该面却拿不出产物"才按批次结论门禁压"待核实"**，不是"缺失一律压档"。
- **只产候选/披露，不判定**：所有产物不含 `verdict`/`severity`/`status`/`bucket` 等判定字段；技术结论上限仍由 `execution_ledger`/`phase_gate` 唯一算出。
- **消费闭环**：候选/变体**不自动入队**，须经下表"消费方"转正后才回到正式清单或台账。

## 二、七项能力索引

| 能力脚本 | 触发时机 | 命令（参数以 `--help` 为准） | 产物 | 消费方 / 下一步 | 适用 / 不适用 | 等价物关系 |
|---|---|---|---|---|---|---|
| `gap_audit.py` | 交付前/裁决前的缺口完备性自检（执行定稿 5.2 **条件4 前提**） | `gap_audit.py --cases <cases.json> --gap-view <gap-view.json> --out gap-audit.json` | `gap-audit.json`（`cells`＋沉默格 `counts`） | 沉默格（既未探测又未登记理由的维度）非空 → 补测或显式登记"为何不探"；并入裁决披露 | 有 cases＋gap-view 时；纯探索无 cases 可裁剪 | **互补**：`exploration_state` 的 gate/`gap_view` 只查"已登记项覆盖"，本脚本查"未探测且未登记理由"的沉默格 |
| `mutation_relations.py` | 执行定稿 5.2 **条件2 变形复核**（规划/裁决） | `mutation_relations.py --cases <> [--state <>] [--plan <>] --out mutation-relations.json` | `mutation-relations.json`（`relations` 四族候选） | 交 `pair_execution` 成对判定；编不出标 `needs_manual_input` | 有 cases 且具可编译字段；只读小任务可裁剪 | **全新**（references 无等价描述，非重复） |
| `pair_execution.py` | 条件2 变形关系判定 | `pair_execution.py --relations <> --pairs <> --out pair-execution.json` | `pair-execution.json`（`pairs`＋`candidates`） | 关系不成立 → `verdict=pending` 候选 → finding-triage 复核；**缺值/未执行不得计通过** | 配套 `mutation_relations` 产物 | **互补**：`adversarial-testing` 的成对/基线变形方法描述 → 本脚本机械判定关系是否成立 |
| `independence_register.py` | 判据独立性登记校验（裁决） | `independence_register.py --register <independence-register.json> [--critical-finding <ID>] --out independence-audit.json` | `independence-audit.json`（`counts`/`checks`/`findings`；pair 状态 complete／unverified=未登记／incomplete=登记不成立） | 未登记/四项不成立 → 裁决按登记完整性压上限（不新增 schema 字段） | 宣称"多判据交叉"时 | **机械化 `oracle-contract.md` §判据独立性四项定义**（文档定要求、本脚本机械校验，非新规则） |
| `resource_leak.py` | 执行观察：资源泄漏浅探 | `resource_leak.py --samples <> [--thresholds <>] --out resource-leak.json` | `resource-leak.json`（`counts`＋`candidates`） | 超阈 → `pending` 候选复核；阈值未定只披露、不直接 FAIL | 有内存/句柄/监听器/连接池采样时 | **互补**：`browser-connection.md` §五 句柄纪律（操作要求）→ 本脚本数值增长检测 |
| `exploration_expand.py` | 探索调度：候选机械展开（Z1） | `exploration_expand.py --directions <> [--gate-report <>] [--state-matrix <>] [--seen-hashes <>] [--max-per-source/--max-total/--max-per-direction] --out candidate-pool-<run>.json` | `candidate-pool-<run>.json`（`candidates`/`diff`/`merge`） | 候选池 → 按《候选消费契约 v1》候选区经 `request_amendment` 人工转正，**不自动入清单** | 有方向全集（directions）时 | **互补**：`exploration_state` 清单只含已登记项 → 本脚本补"未登记方向×层"候选 |
| `variant_leads.py` | 第二阶段有界探索：执行反馈→输入变体 | `variant_leads.py --events <ws>/events.jsonl [--plan <>] [--max-leads/--max-per-signature/--variants-per-lead] --out variant-leads.jsonl` | `variant-leads.jsonl`（有界输入变体候选） | 第二阶由 `exploration_runner --variant-leads` 钩子生成；**裁决确认后才入**下一轮 exploration/plan（不自动入队、不靠刷输入维持增量） | 有 FINISH 台账时 | **互补**：`iteration_delta` 只做 `input_variant_retries` 披露 → 本脚本生成有界变体 |

## 三、Z1 候选展开的闭合判据（口径）

`exploration_expand` 的 `coverage_closed` 仅在**方向×层槽位全部登记且无未覆盖格点**时为真（`covered_layers` 去重后计；候选池非空＝有未登记方向×层待消费，不得同时声明覆盖闭合）。重复列同一层不得把槽位重复计数伪装成全覆盖。

## 三点五、Agent 交互核对能力（LH-AGENT-01~09，v2.13.1-dev）

被测对象含 Agent/对话式交互或交付承诺时，另有 8 个机械脚本（触发时机、命令、消费节点与防误报要点在 `references/agent-interaction-checks.md` 单一登记，此处只列名防接线漂移）：`intent_probe.py`（自然意图 vs 明确要求对照）、`field_contract.py`（字段契约六类+跨载体结构）、`config_state_chain.py`（配置状态链与旧值冲突）、`reply_claims.py`（回复声明八类分账）、`link_closure.py`（链接业务可达闭环）、`rejection_guidance.py`（拒绝原因与引导一致性）、`semantic_clarify.py`（混合输入与澄清）、`media_promise.py`（媒体/内容承诺分层核查）；另有 `result_check.py` 可选 `table_structure`。同纪律：只披露不判定、按需选用、不因未跑自动降结论。

## 三点六、多载体转译一致性核对（LH-ENC-01，v2.13.1-dev）

输入含特殊字符且会多处输出时，另有 1 个机械脚本 `text_transport.py`（plan 按字符类别列必测载体、profile 以逆变换识别每个载体处于哪一层转译、compare 出分叉与沉默面；命令、产物与防误报要点在 `references/text-transport-checks.md` 单一登记，此处只列名防接线漂移），配合探针模板 P42 与载荷集 `string.transport_marker`。同纪律：只披露不判定；但与 Agent 类能力不同，**输入含特殊字符时本能力是必选而非按需**——声称覆盖该面却拿不出 plan/profile/compare 产物照批次门禁压"待核实"。

## 四、接线落点（本索引被谁指向）

- `agents/web-acceptance-assurance.md` §六读取契约表、§十一批次结论门禁（**按需声明性**，非硬压）；
- `references/exploration-runtime.md`（探索调度 / 候选 / 变体）；
- `references/bug-detection-map.md` §三（按检出对象映射能力）；
- `references/phase-workflow.md` §2.1（S2 采集收尾 / S3 裁决前的按需自检）、§5（结论上限合并，按需并入）；
- `references/oracle-contract.md`（判据独立性四项 → `independence_register`）；
- `references/browser-connection.md` §五（句柄纪律 → `resource_leak`）。