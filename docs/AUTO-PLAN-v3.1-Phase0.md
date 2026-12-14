# 测试自主探索测试体系 v3.1 · Phase 0 核验记录与对照表
**性质**：方案（AUTO-PLAN v3.1 执行稿）第四部分要求的只读核验产物。核验基线＝仓库 `f6932fa`（2026-12-14）。本文件零代码改动，全部结论以源码/文档实测为准；对不上处如实标注，不粉饰。
---

## 一、N-a～N-h 核验结论汇总

| # | 核验项 | 结论 | 证据锚点 |
|---|---|---|---|
| N-a | v1.4 行号锚点抽检 | **命中**。字段级核对通过：`if ready:` → `ceiling="待核实"`，字段 `ready`/`ready_pending`/`ready_pending_ids` 均在 gate 输出真实存在 | `scripts/exploration_state.py:482-484`；tests/test_exploration_state.py:181-188（ready_pending 断言） |
| N-b | `observation_bridge.py` 存在性与职责 | **存在**→处方一按原设计。职责实测：浏览器观察→探索清单草稿（NOT_RUN 待复核），不执行浏览器操作、不判定缺陷；夹具自述标记不剔除条目 | `scripts/observation_bridge.py:1-12` |
| N-c | bombadil 参照项／unregistered_expansion／ordered 自陈 | 三项卡点定性全部确认：①bombadil 加权随机搜索在借鉴清单登记为**真空白**（exploration 调度无加权偏向）——即 Z1 加权采样与 T05-b 的共同落点；②`unregistered_expansion` 为**纯披露**、不作门禁与停机判据（Z3 前提成立）；③`_next_actions` 自陈"只排序不剔除、不剪门禁复测单元"原文在位 | `docs/借鉴清单-阶段0定案与阶段1改造.md:101,110,170`；`scripts/iteration_delta.py:208-221`；`scripts/exploration_state.py:592-595` |
| N-d | `state_fingerprint.py` 存在性仲裁 | **存在**→按三条红线用于次级排序/采样权重（N-d 定案生效）：已在 `_next_actions` 新颖度键服役（`_novelty` 消费指纹），T05-a 已扩展其输入 | `scripts/state_fingerprint.py`（存在）；`exploration_state.py:613-615` |
| N-e | 全方案引用脚本总核对 | **引用幻觉清零**。方案引用的全部脚本逐一 ls 实存：trace_matrix／gap_audit／probe_kit／variant_leads／oracle_cross（方案名"oracle-contract"）、assertion_mutation／pair_execution／resource_leak／phase_gate（check-verdict 子命令）／gap_view／delivery_bundle／threshold_calibration／independence_register／golden_recall／state_matrix／iteration_delta／state_fingerprint／observation_to_lead／rework_plans／finding_summary／exploration_runner／blind_eval／attack_coverage／execution_ledger／delivery_ledger_binding／mutation_relations／observation_bridge | `scripts/` 目录实测 49 项；phase_gate check_verdict 见 `scripts/phase_gate.py:609,664,724` |
| N-f | `exploration_expand.py` ⑩ 等价物核查 | **四来源三有基础、一真空白**（详见第三节）。**字段名幻觉修正一处**：方案写"消费 state_matrix 的 uncovered_cells"——真实字段名为 `uncovered`（数组，元素含 `cell_id`/`values`/`exclusion_pending`），且 `state_matrix.expand(dimensions)` 组合格点函数既有 | `scripts/state_matrix.py:55-83,230-246`；`skills/case-generator/config/policy.json:285-302`（coverage_layers L1–L4）；`docs/借鉴清单…md:101`（加权采样真空白） |
| N-g | 纪律层 C1–C9↔①–⑬ 对照表 | **14 条全部落锚，零撤回**（执行定稿为外部文档，仓库内容由守门规则/借鉴清单/源码承载——双锚点见第二节） | 第二节对照表 |
| N-h | 四停机条件清单核验 | **定案**：三条收敛停机 `queue_empty`／`increment_zero`／`budget_exhausted` ＋ 一条安全联锁 `side_effect_pending`；水位线（`iteration_delta`）为增量唯一统计归属；gate 状态不参与停机判定 | `docs/evals-baseline/autonomy-protocol.md:22,41`；`scripts/iteration_delta.py:143`；`scripts/exploration_runner.py:265` |

---

## 二、N-g：纪律层 14 条 ↔ 仓库编号对照表（零撤回）

> 执行定稿（①–⑬ 编号）为**外部文档**，不在仓库内；其内容在仓库由守门规则（借鉴清单 §十）、借鉴清单正文与源码承载。下表"仓库锚点"列全部经源码/文档实测；"外部锚点"列保留执行定稿编号供追溯。

| # | 条款（v3.1 纪律层） | 仓库锚点（实测） | 外部锚点 | 核实 |
|---|---|---|---|---|
| 1 | 结论上限压待核实；未穷尽本来就压档（不新建披露项） | `exploration_state.py:482`（`if ready: ceiling="待核实"`） | — | ✅ |
| 2 | 判定只发生在裁决阶段；唯一裁决通道 check-verdict；放行人非智能体 | `phase_gate.py` check_verdict 全链（:609/:664/:724）；`gap_view.py:803-820`（物理不可测关闭须具名人类放行人，AGENT_IDENTITIES fail-closed）；`execution_ledger.py` 判定字段拒收循环产物 | 执行定稿 ② | ✅ |
| 3 | 候选不代定：生成器只产候选，不自动写入清单 | 借鉴清单 §十守门规则 1/6；`mutation_relations.py`（只编译候选、编不出标 needs_manual_input） | 守门规则 | ✅ |
| 4 | 实现优先派生视图；新脚本过 ⑩ 等价物核查 | 借鉴清单 §十守门规则 4（已有能力只写对齐/收紧）；quarantine（f6932fa）即派生视图先例 | 守门规则 4/6 | ✅ |
| 5 | 数字不预设；参数表数字经真实数据校准 | 借鉴清单 §九待定参数表（8 行待定）；`threshold_calibration.py`（候选不代定） | 执行定稿 ⑥ | ✅ |
| 6 | 账目封闭：任务级最终交付走 final/ 三文件；过程结论进 SYNC-NOTES＋§0.4 登记 | `delivery_bundle.py:67-82` DELIVERY_ROLES 单一来源；本文件第四节即 §0.4 对照表 | 执行定稿 ⑧（I8① 修正口径） | ✅ |
| 7 | 停机四条件之外不新增；水位线唯一停机归属；指纹三条红线 | `autonomy-protocol.md:22`（三条收敛＋安全联锁）；`iteration_delta.py:143`；`exploration_state.py:591-596`（不进增量键/不新增停机/不剪复测单元） | `iteration_delta.py`／`state_fingerprint.py` | ✅ |
| 8 | ordered 必选基线：只排序不剔除；sampled 与必选遍历单元指纹已见也保留 | `exploration_state.py:591-596` 红线原文；tests/test_exploration_state.py:255-270（已见指纹单元仍在队列） | `_next_actions` 红线原文 | ✅ |
| 9 | 关键路径六类判据 100% 过门槛、高风险面 ≥2 独立判据——已定案不重议 | 借鉴清单 §八（资金/鉴权/核心数据流转/must_visit/SURF 高风险面/历史盲区，标记来源全为既有登记字段） | 执行定稿 §八 | ✅ |
| 10 | 变形裁决确定性接口：挂账待拍板，不写成已解决 | 挂账待办（2026-12-11/12-14）；`mutation_relations.py` 只出候选 | 执行定稿 G3 | ✅ |
| 11 | mission 调度/act-assert 缓存/ECR：维持 ⏳，⑩核验＋最小原型后自动升格 | 挂账待办（D 项定案）；借鉴清单第五节升格判据 | 执行定稿 D 项 | ✅ |
| 12 | 跨 run 记忆：仅思路 ⏳；记忆只影响预算不影响裁决 | 定案（同升格判据）；`exploration_runner.py` 预算账本既有、裁决权不在预算 | 定案 §3.1 | ✅ |
| 13 | 黄金集不可见性：种子信息出现在探索产物即作废；包内预置种子表本身即违规 | `golden_recall.py`（泄题即 recall_rate 置空＋评测侧文件排除扫描，f6932fa）；`docs/借鉴清单…md`（种子表落点不预设） | golden_recall 纪律 | ✅ |
| 14 | 历史争议项不进方案 | 借鉴清单 §十守门规则 6（不满足三要件进待观察） | 守门规则 | ✅ |

---

## 三、N-f ⑩ 逐行改判表（2026-12-14 终裁定案：禁止"部分成立"作终态，拆到可判定粒度）

> 格式照执行定稿 1.1：核查对象｜结论｜依据｜对第 2 步的影响。**总结论（审核方给出）：既有四落点均不覆盖"方向×格点×风险面机械展开＋差集披露"这一核心职责 → 等价物不成立 → `exploration_expand.py` 新建成立（A 类，即刻开工已实施）。**

| 核查对象 | 结论 | 依据 | 对第 2 步的影响 |
|---|---|---|---|
| `variant_leads.py` | **等价物不成立**：变体线索生产者（输入变体重打），无方向×格点×风险面机械展开职责、无差集披露 | 职责单一（源码） | Z1 新建；variant_leads 保持既有职责，不改造 |
| `observation_bridge.py` | **等价物不成立**：浏览器观察→清单草稿桥（NOT_RUN 待复核），无展开职责 | `observation_bridge.py:1-12` | Z1 新建 |
| `probe_kit.py` | **等价物不成立**：探针集登记/执行通道；但**探针集来源零新建**——走既有纪律（attack_coverage 风险面必配） | 既有义务口径 | Z1 不接管探针集 |
| `state_matrix.py` | **整体等价物不成立，格点职责既有**：组合格点展开＋`uncovered` 账已覆盖格点来源；但无规则层展开、无 B6 汇流、无差集双比例披露 | `state_matrix.py:55-83,230-246` | Z1 格点来源**消费其产物**（`--state-matrix`），零新建展开器 |
| 加权采样（bombadil） | **无等价物（真空白）**，且终裁并入 T05-b 默认关闭 | 借鉴清单 :101,:170 | Z1 不含采样 |
| 差集披露 | **无等价物**：trace_matrix 有方向账但无"已覆盖比例/未覆盖比例带分母＋闭合判定"机械形态 | trace_matrix 职责比对 | Z1 新增 `diff` 派生披露 |
| **总结论** | 四落点均不覆盖核心职责 → **新建成立**；范围收窄写死：规则展开→候选→B6 汇流→差集双比例披露；采样/格点/探针集三来源零新建 | 本表逐行 | 已实施：`scripts/exploration_expand.py`＋单测＋runbook（⑫ 生效） |

---

## 四、§0.4 产物↔消费脚本对照表（纪律 6 载体，按 DELIVERY_ROLES 单一来源）

| 阶段 | 产物角色 | glob | 消费方（实测） |
|---|---|---|---|
| plan | review（需求评审结论） | review-result.json | case-generator／gate_checks |
| plan | cases（用例唯一事实源） | cases-*.json | execution_ledger（init 建账）／trace_matrix |
| plan | case_views（用例视图） | 测试用例_*.csv | 人工对照 |
| plan | adversarial（对抗计划） | adversarial-plan.json | adversarial_gate／attack_coverage／probe_kit |
| execute | ledger（执行台账） | runs/*/events.jsonl | execution_ledger summarize／iteration_delta（水位线）／attack_coverage／pair_execution |
| execute | ledger_summary（执行统计） | ledger-summary.json | delivery_ledger_binding／render_report_html |
| execute | ledger_csv（执行结果表 S10） | *执行结果*.csv | delivery_ledger_binding.check |
| execute | attack_coverage（攻击覆盖） | attack-coverage.csv | execution_ledger（收尾复核）／gap_view |
| execute | collection（动作级采集记录） | collection.jsonl | phase_gate scan-collection／observation_to_lead 产物入 complete/revise |
| execute | gap_view（发现缺口视图） | gap-view.json | gap_view attributions 反查／盲区三分类账 |
| adjudicate | findings（裁决明细） | findings.jsonl | finding_summary（归簇）／check_verdict |
| adjudicate | verdict（裁决结果） | 裁决结果.csv | delivery_bundle 总装／verdict_check |
| adjudicate | report_md（验收报告） | 验收报告.md | render_report_html／人工终审 |
| adjudicate | verdict_check（结论门禁） | verdict-check.json | delivery_bundle（final/ 三文件入账） |

> 过程性产物（不进 final/）：SYNC-NOTES 变更清单＋本文件（§0.4 登记）＋各派生视图（quarantine／frontier／silent_dimensions 等）——按纪律 6"任务级最终交付才走 final/ 三文件"。

---

## 五、车市目标域模型（S1 输入资产①，B2——骨架已落，待实测校准）

> 方案 §4.2 给定映射骨架照录；**每行标注待实测**：被测入口（宿主输入 1）到位后按真实页面/接口校准，不得在无入口时编造页面清单。

| 业务面 | 映射到（仓库机制） | 状态 |
|---|---|---|
| 车辆列表/筛选比价/详情页 | C01–C14 方向＋九类 DIMENSIONS（gap_audit 消费） | ☐ 待实测校准 |
| 车源状态（在售/已售/下架/锁定） | 状态机格点（state_matrix dimensions 消费） | ☐ 待实测校准 |
| 预约试驾/询价/下单/支付 | 关键路径六类：资金＋核心数据流转（借鉴清单 §八） | ☐ 待实测校准 |
| 金融方案/门店 | 探针集映射（风险面类型→probe_kit 探针） | ☐ 待实测校准 |
| 权限矩阵（买家/卖家/顾问） | 角色×状态格点（state_matrix 角色维度） | ☐ 待实测校准 |
| 订单状态机 | 状态迁移边覆盖（state_matrix 状态维度＋trace_matrix） | ☐ 待实测校准 |

## 六、S1 就绪清单（宿主侧四项输入，阻塞一切实跑）

| # | 输入 | 状态 |
|---|---|---|
| 1 | 被测入口：车市网址＋需求/原型文档＋版本开关＋登录方式 | ☐ 待提供 |
| 2 | 运行时：Chrome DevTools MCP / Playwright＋固定 profile＋登录态 | ☐ 待提供 |
| 3 | 授权边界：写授权／第二账号／可回滚数据／人类放行人 | ☐ 待拍板 |
| 4 | 真值材料：历史逃逸缺陷、线上故障记录、脱敏样本 | ☐ 待提供（无则结论止于内部自洽） |

## 七、争议表（2026-12-14 结构修复版：增设前轮承接栏＋类型/解锁条件两列）

### 7.0 前轮争议承接栏（争议归档前置，L1）
| 前轮争议 | 承接状态 |
|---|---|
| flaky 隔离区 | ✅ 按 v1.3 三段落地（quarantine 派生视图，f6932fa），隔离参数挂 §9 校准 |
| T05 权重 | ✅ 拆 T05-a/b：T05-a 接线已落地；T05-b（乘性权重）默认关闭 |
| S4 放行端改写 | ✅ 已销项（AUTO-PLAN v2.3，计划内零命中） |
| resume vs C6 | ✅ 2026-12-14 已拍板"不改代码走引用纪律"——此前"缺口丢失"经查为记账丢失而非决策丢失，本栏即记账恢复，不需重新拍板 |
| P1–P3 启动前提 | ➡️ 并入 Z5 A/B/C 重排（见第八节），不在争议表重复挂账 |

### 7.1 争议类型与解锁条件（L2：授权题／顺序题／前置未满足／事实核验题四类分开）
| # | 类型 | 事项 | 状态 | 解锁条件 |
|---|---|---|---|---|
| 1 | 授权题 | Z2-b-甲 bench 机制演练（ordered→执行→观察回写→水位线闭环） | 待拍板② | bench 写授权拍板；标注"机制演练、不计 PASS、不作 E1 证据" |
| 2 | 前置未满足 | Z2-b-乙 真实目标实跑验证 | BLOCKED | 宿主输入 2（运行时）；通道缺失零 PASS；禁 HTTP 探测冒充页面验证 |
| 3 | 顺序题 | 冷启动 N／回溯步数 k 定值 | 待定值 | 第 2 步生效前由真实数据校准（决策 5，已删 ≥2/100% 成定案项） |
| 4 | 前置未满足 | Z4 维度级 join（**已降级：移出第 3 步前置清单，降为可选增强，属 G-2b 下游消费，不能反过来当 G-2b 前置**） | 触发制 | 前置规格 a–d 独立可完成（silent 稳定 id／只用九类验收维度／走 E 项先例路径＋变更清单／三项影响确认）；触发＝bench 首轮人工对照负担数据，无需拍板；默认人工对照 |
| 5 | 事实核验题 | 本文件全部核验输出 | 已登记 | ——（见第一～三节） |

### 7.2 全局前置门（原争议表第 5 条移位单列，对应方案决策 1–4；保留"七步≠必经路径"）
| # | 输入 | 状态 |
|---|---|---|
| 1 | 被测入口：车市网址＋需求/原型文档＋版本开关＋登录方式 | ☐ 待提供 |
| 2 | 运行时：Chrome DevTools MCP / Playwright＋固定 profile＋登录态 | ☐ 待提供 |
| 3 | 授权边界：写授权／第二账号／可回滚数据／人类放行人 | ☐ 待拍板 |
| 4 | 真值材料：历史逃逸缺陷、线上故障记录、脱敏样本 | ☐ 待提供（无则结论止于内部自洽） |

### 7.3 目标级补位（表外显式登记三个最贴目标的缺口，L3）
| 缺口 | 目标词 | 状态 |
|---|---|---|
| 车市目标域建模 | 全面有对象 | **合法等待**——唯一真正等宿主输入的引擎输入，与引擎线解耦（骨架已落，见第五节） |
| ordered 消费闭环（B3） | 自主有执行端 | Z2-a 已接上（契约生效）；闭环闭合状态随 Z2-b 更新 |
| 接口面黑盒枚举（run-B2 实测缺口，2026-12-14 登记） | 不遗漏 | **候选身份**——B 臂盲测中审批操作接口页面零暴露＋约 60 个黑盒候选路径全 404，致 4 分支 BLOCKED、2 个 blocker 漏检（B-06/B-07）；"深度自主探索发现需求全部问题"在服务端渲染无 API 暴露的面上当前结构性够不着。处置：走候选身份不逐项拍板；可行方向（探针包补接口枚举探针／页面行为差分推断）入借鉴清单评审，未落地前声明口径受限于此（"已探测空间内"不含黑盒不可达面） |

## 八、Z5 A/B/C 重排与第 7 步声明形态（A 类不含阈值）

### 8.1 A/B/C 重排（每条标类型＋判据＋是否需外部条件；A 类产物零未标来源数字）
| 类 | 动作 | 判据 | 外部条件 | 状态 |
|---|---|---|---|---|
| A | Z1 候选机械展开 | ⑩ 改判表＋单测＋runbook | 无 | ✅ 已落地 |
| A | Z3＋Z2-a 回灌链＋候选消费契约 | 契约七项＋机制级三成条 | 无 | ✅ 已落地 |
| A | T05-a 接线既有排序键 | exploration_state.py:613-615 四键解释 | 无 | ✅ f6932fa |
| A | flaky 全量标记＋全量复核（v1.3 三段搬运） | quarantine 守卫机械核验 | 无 | ✅ f6932fa |
| A | 第 7 步声明形态与逐需求声明（不含阈值） | 8.2 模板 | 无 | ✅ 本节落定 |
| B | Z2-b 契约实跑验证／盲测与归因实跑／通道能力快照留痕 | 规格可写、实跑待运行时 | 拍板②／输入 2 | ⏸ |
| C | 判据门槛／T05-b 权重表／声明闸阈值／跨轮记忆升格 | 真实数据落数值后参数表确认 | S1＋用户确认 | ⏸ |

**配套纪律**：A 类产物一律不落数字（参数表空缺＝默认关闭＝行为不变）；bench 产物强制标注来源且不进真实项目门槛结论（四条限制随数据同报：36 规模小／出题解题同源／合法行为仅 6 个／浏览器通道不可用）。

### 8.2 第 7 步声明形态（不含阈值——阈值挂参数表，A 类零数字）
**完备声明＝既有派生视图拼装**，框架名词退出：
```
完备声明行（逐需求一行）：
  需求 → 方向账（trace_matrix：C01–C14 逐方向 tc_ids／空账分列）
       → 判据覆盖（oracle_cross method×oracle 形式表＋weak_assertion 编号）
       → 盲区账（gap_view 盲区三分类：开口/关闭被拒/登记不完整/经放行关闭）
       → 差集账（exploration_expand diff：covered_ratio/uncovered_ratio/
         coverage_closed）
       → 账目状态（delivery_bundle final/ 三文件完整性＋VOID 标记）
```
- 声明行措辞用执行定稿 5.2 原句：**"在已登记需求与已探测空间内未发现遗漏"**；
- `coverage_closed=false` 或 `null` 时，声明禁用"覆盖闭合"表述；
- 死锁与 UI 视觉暂降"待观察"，无脚本落点不承重；观察面挂既有判别器（崩溃类→observation_to_lead 三分类；一致性→attack_coverage persistence/oracle_cross）；
- 指纹"增速"若作声明指标须先定义口径＋阈值来自参数表（当前不承重）；
- 无百分比遍历率：差集双比例是带分母的覆盖层计数，非遍历百分比。
