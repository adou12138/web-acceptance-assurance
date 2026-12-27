# LH-SKILL-04 独立审查问题修正记录（2026-12-27）

审查基线：`bb29381`（v2.13.0）＋ 工作区 LH-SKILL-04 改动。审查结论为“有条件通过”，提出 2 项 P1、3 项 P2。本次逐项复核并修正，未推翻原改造方向，未新增门禁、台账或专项调度器。

## 一、复核结论

审查提出的 5 项均属实，其中 P1-01 的 4 个反向用例在修正前已用实际 `gap_view.build()` 复现：

| 实际缺口原因 | 修正前输出 | 修正后输出 |
|---|---|---|
| 未提供设计稿，要求 375 宽无截断 | `recover_or_record_gap` | `main_then_figma`（`structured`） |
| 无数据时空状态文案与布局未测 | `recover_or_record_gap` | `main_then_figma`（`structured`） |
| 缺少测试账号，恢复时间待确认 | `clarify_or_review` | `recover_or_record_gap`（`blocking_fact`） |
| 键盘焦点未测 | `main_then_figma` | `main_then_figma`（`structured`） |

其他确认事实：

- API 准入在 `api-test/SKILL.md` 正文与描述、主提示词、runbook 中存在“正式 `layer=api` TC 可单独准入”与“契约未过文档审查不行为执行”的表述冲突。
- `generate_reports.py` 仅判断 `meta.get("designProvided") is not False`，`designProvided` 缺失或为字符串 `"false"`/`"true"` 时未拦截还原度标题。
- `verification_routing` 已接入主提示词与自主测试规范，但无程序级追踪；按审查建议不建调度器，改用规范内的结果三问收口。
- `route-prompts.json` 的 R16 预期路径隐含“已存在正式 TC”，提示实际未提供；路由反例测试缺少多义措辞覆盖。

## 二、逐项备选方案与选择

### P1-01 缺口路由误判

从三个维度比较：

| 维度 | 备选 | 取舍 |
|---|---|---|
| 规则结构 | A. 只调整关键词顺序、删除误伤词 | 最小改动，但多义词仍会随新词反复回归，分类逻辑继续膨胀 |
| 规则结构 | B. 结构化字段与明确阻塞事实优先；关键词只作辅助分；无法判定返回 `general` 交主体 | 与现有产物的 `attribute`/`kind`/`source_gate` 对齐，误判面可控，不新增模型或黑盒 |
| 规则结构 | C. 引入独立分类模型/LLM 判定 | 增加不可复现性与运行成本，违背“只提示、主体判断”的定位 |
| 可观测性 | A. 只给分类结果 | 无法区分“规则确定”与“退回主体判断” |
| 可观测性 | B. 增加 `routing_basis`（`structured`/`requirement_fact`/`blocking_fact`/`keyword`/`fallback_main_judgment`） | 让主控知道何处不能机械采信，成本仅一个字段 |
| 可观测性 | C. 另建路由决策台账 | 与“不新增台账”约束冲突，且路由只是提示 |
| 分类集合 | A. 保留现有 5 类，`general` 承担无法判定 | 不破坏下游消费方 |
| 分类集合 | B. 新增 `unknown/needs_human` 类 | 需要同步所有文档与消费方，收益与 `general` 重叠 |

**选择：规则结构 B ＋ 可观测性 B ＋ 分类集合 A。**

实际修改 `scripts/gap_view.py`（`gap_view/1.4` → `gap_view/1.5`）：

- 删除阻塞词中的 `无数据`、`缺数据`、`未提供数据`、`缺设计稿`、`未提供设计稿`、`条件不足`、`需人工提供`；仅保留账号、权限、环境、工具与显式“测试数据”缺失等真实阻塞。
- 从需求歧义词中移除 `待确认`、`不清楚`、`歧义`、`需求未`，改为显式需求缺陷/歧义措辞；`待确认` 不再抢在真实阻塞之前判为需求歧义。
- 服务端关键词删除过宽的 `数据`，避免“无数据”被推成服务端判据。
- 分类顺序改为：结构化 `open_question` → 明确需求歧义措辞 → 明确阻塞事实 → `attribute`/`kind`/探索 UI 视角 → 关键词计分 → `general`（`fallback_main_judgment`）。
- 新增 `routing_basis` 字段；`general.main_action` 明确由主体结合业务上下文判断，不把可测业务状态记为环境阻塞。

### P1-02 API 契约与正式 TC 准入语义冲突

| 维度 | 备选 | 取舍 |
|---|---|---|
| 语义口径 | A. 规定“正式 `layer=api` TC 隐含已完成契约审查” | 与 R1 冲突，且正式 TC 可能由用例阶段生成、未必带已审契约 |
| 语义口径 | B. 统一为“正式 TC 只决定结果归属，不替代契约审查；须已审查契约或等价正式依据” | 与 `api-test/SKILL.md` 既有 R1 “用例只标 layer=api 而契约未过审不行为执行”一致，无需新增门禁 |
| 语义口径 | C. 允许无条件用正式 TC 行为执行，再在报告披露 | 直接放开 R1，风险最高，否决 |
| 落地范围 | A. 只改 `api-test/SKILL.md` | 主控与 runbook 仍冲突 |
| 落地范围 | B. 统一改主提示词、两个 `SKILL.md`、runbook、autonomous-testing、README、路由样例与 `gap_view` 规则文案 | 口径单一可检索，无新机制 |

**选择：语义口径 B ＋ 落地范围 B。**

### P2-01 无设计稿报告拦截的元数据边界

| 维度 | 备选 | 取舍 |
|---|---|---|
| 判定规则 | A. 维持仅 `designProvided is False` 才拦截 | 缺失/字符串元数据可绕过，审查已复现 |
| 判定规则 | B. 仅布尔 `true` 视为有设计稿；其余状态均不得出现“还原度”，但无该措辞的普通走查报告放行 | 同时满足“不误伤普通走查报告”和“未知状态不得下还原度结论” |
| 判定规则 | C. 元数据无效直接拒绝所有报告 | 误伤正常页面走查，过严 |
| 落点 | A. 只在 `generate_reports.py` 补丁 | `wording_gate.scan_restore_claims` 自身仍会放行，`assemble_report` 的 `restoreClaimGate` 记录与最终报告不一致 |
| 落点 | B. 源头 `wording_gate.scan_restore_claims` 与出报告门禁 `restore_claim_guard` 同步收紧 | 单一判定语义，装配与出报告一致 |

**选择：判定规则 B ＋ 落点 B。**

实际修改 `skills/figma-ui-parity/scripts/wording_gate.py`、`generate_reports.py` 及测试；同步 `figma-ui-parity/SKILL.md`、`runbook-gates.md`、`README.md`。门禁不可用仍 fail closed；普通页面走查报告（无“还原度”措辞）在元数据未知时仍可生成。

### P2-02 专项结果推动后续探索

| 维度 | 备选 | 取舍 |
|---|---|---|
| 载体 | A. 新增专项任务调度器/专项执行台账 | 审查明确不建议，且与主体自主判断冲突 |
| 载体 | B. 在现有执行与探索规范内加入结果三问 | 不改程序结构，模型每次回填后必须回答改变哪个业务判断、还剩什么无法证明、下一步最有价值动作 |
| 载体 | C. 只在 `after_result` 增加字段而文档不写 | 模型未必消费，留在程序字段里无行为约束 |

**选择：B。**

已写入 `runbook-gates.md` §3 与 `autonomous-testing.md` 的证据缺口段落；主提示词 §八同步一句。`no_new_evidence` 明确要求记录不重复调用理由并停止追加。

### P2-03 路由样例隐含假设与反例覆盖

| 维度 | 备选 | 取舍 |
|---|---|---|
| 样例修正 | A. 只改 R16 文案 | 反例仍缺代表 prompt |
| 样例修正 | B. 修正 R12/R14/R16 隐含假设，并新增 R17 无数据空态、R18 测试条件阻塞待确认 | 覆盖审查指出的多义场景，条数声明同步为 18 |
| 测试覆盖 | A. 只保留明确关键词正例 | 回归会漏掉多义误判 |
| 测试覆盖 | B. 在 `tests/test_gap_view.py` 补审查复现的 4 个反例＋纯“无数据/未提供设计稿”退回 `general` 断言 | 直接锁住本次缺陷，不扩大专家测试体系 |

**选择：样例修正 B ＋ 测试覆盖 B。**

## 三、本轮修改文件

- 代码：`scripts/gap_view.py`（1.5）、`skills/figma-ui-parity/scripts/wording_gate.py`、`skills/figma-ui-parity/scripts/generate_reports.py`
- 测试：`tests/test_gap_view.py`、`skills/figma-ui-parity/scripts/tests/test_wording_gate.py`
- 规范与样例：`agents/web-acceptance-assurance.md`、`skills/api-test/SKILL.md`、`skills/figma-ui-parity/SKILL.md`、`references/runbook-gates.md`、`references/autonomous-testing.md`、`references/output-templates.md`、`references/route-prompts.json`（16 → 18）、`README.md`
- 本文档：`docs/AUTO-FIX-LH-SKILL-04-REVIEW-20261227.md`

未新增门禁、未新增台账、未改动 `verification_routing` 的 advisory 定位，也未改变三类分账计数。

## 四、本地验证结果（2026-12-27）

- 受影响根测试：`192 passed, 4 subtests passed`（`test_gap_view`、`test_v150_coverage_fixes`、`test_om_fixes`、`test_v1471_fixes`、`test_v147_route_and_gates`、`test_lh_eff_03`）。
- 根目录全量：`2094 passed, 3 skipped, 1 warning, 495 subtests passed`（3 个跳过项仍为既有环境依赖：缺 `chromium_headless_shell` 1、`WAA_BACKUP_DIR`/插件缓存 2；提示词体积 31,271 B 仅披露）。
- 全部 skill 测试：`552 passed, 7 skipped, 115 subtests passed`（跳过含缺真实知识库 `KB_PATH`、缺 `openpyxl` 等既有项）。
- 措辞门禁定向：`19 passed`（覆盖元数据缺失、字符串 `"false"`/`"true"`、非布尔 `1`、普通走查报告放行）。
- 清单与打包：`build/generate_manifests.py --check` 通过、`build/validate_manifest.py` 通过、`build/package.py --out <临时目录> --verify` 通过（863 个文件，隔离副本关键脚本执行通过）、`git diff --check` 干净。
- 实际路由复验：审查表中的 3 个误判反例已修正为预期路径；`gap_view/1.5` 输出含 `routing_basis`。

## 五、未验证与边界

- 未在真实宿主会话中验证模型是否按三问调整后续探索，也未验证真实部署机知识库与真实业务站点；这些仍属部署端验收项。
- 本轮工作区改动尚未提交、未推送、未改版本号（仍为 v2.13.0）；是否提交由用户决定。
- 路由仍是 advisory 提示：`routing_basis=fallback_main_judgment` 或词面多义时，结论以主体结合实际业务判断为准，不把路由当作执行许可或验收判据。

## 六、同源问题扩展审查（其他 skill 与遗留口径）

按本次审查暴露的同类模式（文档命令与实现不一致、元数据默认放行、依赖缺失降级、旧口径残留、结果不驱动后续）复查其余 skill，发现并修正：

1. **requirement-review：文档校验命令照抄必失败（与 P1-02 同类）**
   - 复现：按 `skills/requirement-review/SKILL.md` 的 `review_check.py --input <review-result.json>` 实跑夹具，返回 rc=1，报“未声明需求可疑点”——CLI 已强制要求 `--requirement-issues`，但 SKILL 的步骤 5、命令块与路由样例 R1 均未带该参数；runbook 第 1 跳产物也只写 `review-result.json`。
   - 修正：SKILL 输出/步骤 5/全部命令示例补 `--requirement-issues` 并注明空数组也须显式提供；runbook 第 1 跳产物与 R1 样例同步；新增 `tests/test_requirement_issues_declared.py` 文档命令断言。
2. **figma-ui-parity：真实环境证据脚本的元数据边界（与 P2-01 同类）**
   - 复现：`capture_real_env_evidence.py` 用 `coverage.get("fullCoverage", False) is not False`，`fullCoverage: "false"` 或 `null` 时 `gatesPassed=true`、输出 `e4Status=显著增益（已查证）`；且 `designExtracted`/`compareRan` 硬编码 `true`，无设计稿报告也会被写成已做设计比对。
   - 修正：仅严格布尔 `fullCoverage is True` 且 `meta.designProvided is True` 才 `gatesPassed`；`designExtracted`/`compareRan` 随 `designProvided`；新增 `skills/figma-ui-parity/scripts/tests/test_real_env_evidence.py`（4 项，覆盖字符串 `"false"`、`null`、缺 `designProvided` 与合法通过）。
3. **case-generator：COV-LAYERS 依赖缺失降级为警告（与 P2-01/门禁放行同类）**
   - 复现：模拟 `coverage_matrix` 不可用，`gate_checks` 记 COV-LAYERS `WARN`、整体 `status=warning`、CLI exit 0；而 `execution_ledger._gate_precondition` 接受 `status ∈ {pass, warning}`，L2/L4 未判定仍可进入执行台账。
   - 修正：依赖不可用改记 `BLOCK`（整体 fail，exit 1），不再让未执行的 L2/L4 判定以 warning 放行；`skills/case-generator/tests/test_cov_layers.py` 增加回归。
4. **api-test：旧“选测档/OP_MATRIX/默认查询”口径残留（与 P1-02 同类）**
   - 复核：`applicability.judge()` 已默认全开且 `optional_plan` 恒为空，但 `seven_step.md`、`workflow_steps.md`、`applicability_matrix.md`、`auto_generation.md`、`case_schema.md`、`intelligence_policy.md`、`asset_inventory.md`、`mechanisms.md` 仍称 AD/J 为“选测”或继续引用 `OP_MATRIX`/`NA_REASON`；`flow.py` 待确认提示仍称“E 维已降选测”。代码中 `OP_MATRIX`/`NA_REASON` 实际无调用方。
   - 修正：文档统一改为“默认全开条件判定、选测档已取消、`optional_plan` 兼容空数组”；`OP_MATRIX`/`NA_REASON` 明确标为遗留兼容常量；`flow.py` 待确认提示改为“按查询基线暂排、写操作专属维度可能少判，须人工确认”；生成输出仅在 `optional_plan` 非空时打印兼容字段。
5. **case-generator：需求可疑点交接未传时静默省略（与 R16 隐含假设同类）**
   - `review_bridge.build_adversarial_handoff` 未传 `--requirements-input` 时无任何提示即不产 `origin=requirement_issues` 草稿；现补 note 明示未传入及应传 `requirement-issues.json`，并更新 `tests/test_review_bridge_adversarial.py`。

**扩展审查后的验证（2026-12-27，同轮）**

- 根目录全量：`2095 passed, 3 skipped, 1 warning, 495 subtests passed`。
- 全部 skill 测试：`557 passed, 7 skipped, 115 subtests passed`。
- 清单：`build/generate_manifests.py --check`、`build/validate_manifest.py` 通过；`git diff --check` 干净。
- 复验：按 SKILL 文档带 `--requirement-issues` 跑 `review_check.py` 返回 rc=0；`capture_real_env_evidence` 对 `"false"`/`null`/缺 `designProvided` 均输出“推断”；`coverage_matrix` 不可用时 COV-LAYERS 为 fail。

**尚未修改、留作边界的两项观察**

- `requirement-issues.json` 除可选 `review_bridge --requirements-input` 外无强制消费方，`review-summary.md` 按“不得出现 JSON 中不存在条目”不会渲染它；若要让它稳定进入人读交付，需要调整评审输出合同（不是本轮小修）。
- `case_data.py` 对 `not_applicable` 对象只强制 `reason`，`business_object`/`checked_at` 缺失仅告警、字符串形态仅告警（历史兼容）；`gate_checks` COV-PATH 也只以非空 `reason` 判豁免成立，与参考文档的“对象须含三项”不完全一致，属有意保留的向后兼容边界。
