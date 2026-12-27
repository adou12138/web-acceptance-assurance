# LH-REASON-11 执行报告｜砺衡独立推理与可拔插知识增强

2026-12-27 · 执行范围仅 R（`E:/ai/web-acceptance-assurance`）。未改外部引擎、知识数据、种子、安装器、项目绑定、系统配置；未访问真实网站；未提交、未推送。

## 0. 开工基线（§0/§1）

- `git status --short` 开工时存在并行会话未提交改动：`agents/web-acceptance-assurance.md`、`references/autonomous-testing.md`、`scripts/business_knowledge.py`、`scripts/kb_engine/cli.py`、`scripts/kb_query.py`、`tests/test_kb_enrichment_consumption.py`、`tests/test_kb_query.py`（`module` 透传相关）。全部保留、只做局部合并，未回滚未覆盖。
- 基线命令：`python -m pytest -q tests/test_kb_enrichment_consumption.py` → **15 passed**（与施工单一致）；`relations -h`、`relations-from-kb -h` 正常。
- 真实兼容缺陷已确认：引擎 1.1.0 的 `rule_backlinks` 公开键为 `rule_id/rule_ref/title/rule_status/references_summary/raw_source_backlinks/independent_raw_source_count/advisory`，无 `source/id/rel_path`；R 旧摘要逐项全空 → 在本单修复（§3）。
- 调用链核查：`scripts/change_impact.py`、`obligation_audit.py`、`observation_bridge.py`、`observation_to_lead.py` 对 `knowledge_signals/discover_from_related/relations-from-kb` 零直接调用（已核对，不强行串联、未改这些脚本）；知识→动作的落点在主控触发 + `autonomous-testing.md` / `runbook-gates.md` 的模型读取入口与 `discover_from_related` 结构化输出。

## 1. 变更文件与职责（仅 R）

| 文件 | 变更 |
|---|---|
| `scripts/business_knowledge.py` | ① `KbUnavailableError`（值错误子类，带 `reason_code`）；② `related_from_engine`：`disabled` 单次关闭优先于环境变量、有限超时 60s、同任务进程内去重（参数键含 kb_root/project/home/limit，返回深拷贝）、`command=related`/`schema=kb-query/1`/`items` 数组/`query` 回显绑定校验、错命令/错绑定/错协议/超时/畸形返回结构化归因、`_sanitize_diag` 诊断脱敏；③ `discover_from_related(..., optional=False, disabled=False, module=None)`：`optional=True` 失败保留诊断并继续原生 `discover_relations(facts)`，默认严格路径仍抛错；④ `_backlink_summary_item`/`build_backlink_summary`：兼容新旧两套反链键、优先真 `rule_ref/rule_id`、不伪造 `rel_path`、不可识别条目计入 `unidentified_count` 不进 `sample`、空样本 `sample=[]`，反链不计入 relations；⑤ `truncated` 缺失保持 `None` 不伪装 `False`；⑥ CLI `relations-from-kb --no-kb`：显式禁用 → 结构化 `status=disabled`（rc 0），未配置等严格诊断仍 rc 2。 |
| `agents/web-acceptance-assurance.md` | 第 76 条只补触发与引用：独立推理为默认路径、知识为可拔掉候选源、不可用仅留简短诊断继续原生；引向 `autonomous-testing.md` / `runbook-gates.md`。 |
| `references/autonomous-testing.md` | 新增「独立推理（默认路径，不依赖知识库）」：独立解释需求 / 推导关联 / 质疑预期 / 验证最终结果 / 追查异常五动作；新增「增强可拔插边界」：`--no-kb` 优先于环境变量、`optional=True` 可选降级、返回校验、同任务去重、缺失≠false、反链双键兼容、诊断脱敏。 |
| `references/runbook-gates.md` | §6 新增「独立推理与增强可拔插的收口口径」：结论只以本次实测为准、增强未参与写明未验证影响、反链/摘要/命中不计入已验证关系、提示成功≠提交成功≠持久化≠他人可见≠产物正确、探索停止≠正式验收完成。 |
| `build/hermes_skills.py` | 修复既有入口缺陷：历史提交删掉 `DEFAULT_OUT` 定义但 `main()` 仍引用 → NameError；`--out` 改为必填（不复活个人硬编码路径）。 |
| `tests/test_kb_enrichment_consumption.py` | +16 项边界回归（见 §4）。 |
| `tests/test_hermes_skills.py` | +1 项 CLI 回归（`--out` 必填 + 显式生成通过 + 缺参 SystemExit 2）。 |
| `docs/LH-REASON-11-REPLAY-EVIDENCE-20261227.json` | 去业务化 A/B/C 回放的确定性层输出证据。 |

## 2. 实际调用路径

`main()`（主控：独立推理默认路径；按风险触发可选增强）→ `business_knowledge.py relations-from-kb [--no-kb]`（严格诊断 CLI，rc 0 合法态 / rc 2 配置或协议错误）→ `related_from_engine`（可关闭/超时/去重/校验，子进程只读 `<H>/kb.py related`）→ `discover_from_related`（`optional=True` 主任务可选调用，失败→诊断+原生 `discover_relations(facts)` 继续；成功→`product_knowledge_from_related` → `discover_relations`）→ 关系行 `knowledge_signals[]` / `guardrails` / `counterexamples` → 模型读取计划与探索入口（`autonomous-testing.md` 判读规则、`runbook-gates.md` 收口口径）。

## 3. 知识确实改变动作（§4；去业务化 A/B/C 回放）

回放为**人工回放**（非宿主运行）：确定性层由真实代码执行、证据见 `docs/LH-REASON-11-REPLAY-EVIDENCE-20261227.json`；计划片段按当前主控与 `autonomous-testing.md` 书写。A=无库原生（清空 `QA_KB_HOME/KB_PATH`，不启子进程）；B=注入候选 envelope；C=加相反/冲突证据 或 撤掉旧假设。所有样本均为去业务化合成对象（对象A/资源/导出物/申请单）。

| 样本 | A 无库（原生） | B 注入候选后的真实变化 | C 反证/冲突 |
|---|---|---|---|
| 1 批量复制到文件夹 | 1 行原生关系：副本与源 ID 不同、数量一致、内容独立、重开详情；**无库不中断**（kb:`unavailable/not_configured`） | 3 行 3 信号可归属到原行/新行：`r-cond` omitted_conditions「仅可复制到本账号创建的目录」「默认追加副本后缀」→ **新增本人/共享目录正反对照 + 默认/自定义标题分支**；`r-distinct` distinct_from「移动副本 vs 导出副本」→ 增加可编辑性对照；`r-related` related_actions→ 下游重开详情/列表刷新读回 | 冲突/重复来源不覆盖；无关信号注明不采用，不为每条建例 |
| 2 转交资源 | 1 行：只验「发送方提示成功 + 接收方可打开」 | 2 行 2 信号：`r-transfer` omitted_conditions「需接收方确认后生效」「超有效期未接收则失效」+ `unknowns=[有效期起算点与边界包含性]` + `verified_on_site=false` → **新增待接收 / 确认后可用 / 过期失效三态区分**；`unknowns` 未说明的起算点与等号保留待查，不在用例中指定；`r-transfer-conflict` conflicts_with「发送即生效」→ 双方并存，设计区分观察；guardrail 命中 → 两行 `assertion_blocked_by_guardrail`（阻断断言，不判 PASS/FAIL） | C 去掉冲突后仅剩 1 信号——证明冲突清除时不会残留伪结论 |
| 3 列表与详情不一致 | 2 行（原生 + observed_states 行）：同 ID 重读、刷新、区分错对象/陈旧视图 | 4 行 2 信号：`r-role` 只读访客角色解释**单独成行**（scope.role 不同不串用到默认行）；`r-sim-refresh` conflicts_with「刷新后仍不一致可能来自写入路径未同步下游列表」→ 下一步从"缓存/旧视图"改为对比**写入路径与下游列表同步** | 角色解释不自动套用；模拟观察注明 simulated |
| 4 自定义模板导出 | 1 行：按字段语义核对所选字段与标题，不默认首段/A1 | 2 行 1 信号：`r-old-title`「标题总在文档第一行」（basis_type=inferred，verified_on_site=false）仅作**待验证假设**；`r-cover` counterexample「封面模板首个非空行是模板名，标题在变量占位字段」作为反例素材 | C 撤掉旧假设 → 剩余 `r-corrected`「标题位于用户选择的变量占位字段，不固定首行」：**拒绝错误旧知识**，仍按字段语义定位 |
| 5 完全陌生跨角色场景（无库） | `optional=True` 无配置 → kb:`unavailable/not_configured`，**原生候选仍产出**（申请单提交→审批生效→终态可执行；提交成功≠审批生效≠终态可执行；撤回仅终审前） | 无注入 | — |

**计划差异示例（人工回放，节选）**：
- 样本 2 A 步骤：`S1 发送转交→看提示；S2 接收方登录→打开资源`。B 步骤增改：`S1 发送转交→发送方提示成功；S2 接收方未确认前尝试打开（应不可用/待接收）；S3 接收方确认→资源归接收方；S4 超有效期未确认→自动失效（起算点原文未知，只记录不指定）；S5 对照：发送方视角断言不得写"转出后不可撤回"（guardrail）`。来源标识 → 原计划缺什么 → 增删哪步 → 如何区分 → 待执行/证据 均落齐。
- 样本 4 C 步骤：`S1 下载导出文件；S2 不再读首行当标题，改为按字段语义读取标题字段；S3 用带封面模板对照（首行=模板名，标题在占位段）`——旧假设被反证后拒绝。

**如实说明**：A 样本 1/3/4 的独立推理已覆盖基础验证（同 ID 重读、字段语义、内容独立）；B 的增量是**边界条件、三态分支、冲突双方、错误假设拒绝**，不是把"无库"说成不能测。C 的观察均为合成输入；不是真实站点 PASS。

## 4. 最小回归（§5 表要求）

`tests/test_kb_enrichment_consumption.py` 新增 `OptionalAdapterBoundaryTests` 16 项：反链新键（`ref` 优先 `rule_ref`、不伪造 `rel_path`、反链不进 relations）；反链旧键保留 + 不可识别不进 sample + 全不可识别 `sample=[]`；`disabled=True` 优先于 `QA_KB_HOME`（子进程零调用）；CLI `--no-kb` 结构化 disabled rc 0；`optional=True` 未配置→原生继续 + 诊断；严格路径仍抛 `KbUnavailableError`；超时只调用一次且原生继续；畸形 JSON 诊断脱敏（`<path>` 无真实路径）；错命令拒绝；`query` 回显错绑定拒绝（对象/动作）；`items` 非数组与错 schema 拒绝；旧版缺字段不解释为 false（`truncated=null`、unknown 字段忽略）；空结果 `no_match` 不虚构关系；同任务同参数只启一次子进程且返回副本不污染缓存；无 `--kb/--project/KB_PATH` 拒绝隐式跨项目查库（`no_kb_scope`）；不同库不共用缓存。另 `test_hermes_skills.py` +1。

## 5. 命令与结果

| 命令 | 结果 |
|---|---|
| `python -m pytest -q tests/test_kb_enrichment_consumption.py tests/test_change_impact.py tests/test_observation_bridge.py tests/test_observation_to_lead.py tests/test_exploration_runner.py` | **156 passed, 20 subtests passed** |
| `python -m pytest tests -q`（全量根测试） | **2200 passed, 3 skipped, 496 subtests passed**（基线 2182；含并行会话新增 2 项与本单边界回归 16 项，零失败）；随后新增的 hermes CLI 回归 1 项单独复跑通过（`tests/test_hermes_skills.py`+`tests/test_reference_links.py` = 17 passed） |
| `python build/package.py --out <temp> --verify` | 873 文件，隔离副本完整性与关键脚本执行通过 |
| `python build/hermes_skills.py --out <temp>` | 生成 4 skill + 共享层，verify OK（修复 `--out` NameError 后） |
| 隔离冒烟（清空 `QA_KB_HOME/KB_PATH/PYTHONPATH`，cwd 在临时目录）`<pkg>/scripts/business_knowledge.py relations-from-kb --object 任意对象 --action 任意动作 --no-kb` | rc=0，`status=disabled`，`relations=[]`，kb 未探测未启子进程 |
| 同上不带 `--no-kb`（无配置） | rc=2，stderr `{"error": "未配置有效 QA_KB_HOME 或 --home..."}`（严格诊断不静默） |
| 打包产物泄漏扫描（`qa-req2testcase-generator/qa-knowledge-local/C:\Users/E:\Ai_work/E:/ai/deid-ds/r-cond/gen-deid` 等） | 命中均为既有守卫文案/占位符（路由表、示例路径）；合成样本串零命中 |
| `python build/generate_manifests.py --check` | 一致 |
| `git diff --check` | `scripts/`、`references/`、`agents/`、`tests/test_kb_enrichment_consumption.py` 干净；`build/hermes_skills.py` 与 `tests/test_hermes_skills.py` 提示 CR：两文件在 HEAD 中即以 CRLF 存储（i/crlf，既有状态），按原换行保留，非本次引入 |

## 6. 已知局限与未验项

- **适配器/模型回放已验；宿主自动执行待验**：本单未在真实宿主与真实网站运行，A/B/C 为人工回放 + 确定性层真实代码执行；无真实站点 PASS/FAIL 结论，不宣称检出率提升。
- 未接入外部知识库真实引擎做端到端（按本单"无需真实库"要求，核心验收不依赖提供方）；以注入 envelope + 模拟子进程验证边界，真实 H 版本差异仅以公开 envelope 键核对。
- `disabled` / 协议校验为本次新增行为；旧引擎若连 `schema=kb-query/1` 都不满足则按协议不符降级——旧版本兼容依赖其遵守公开协议，未知可选字段忽略、缺失不伪装 false。
- 同任务去重为进程内（单次会话范围），不跨进程持久缓存；上限 32 条、无 TTL（任务生命周期内足够）。
- 反链摘要 `sample` 保留最多 5 条（不变），新增 `identified_count/unidentified_count` 供判断完整性；不改变"反链不是关系"的既有口径。
- `build/hermes_skills.py` 修复仅针对 CLI 入口 `--out` 必填；生成/校验逻辑未改。

## 7. 事后审核轮（LH-REASON-11 二审：从“能查阅”到“能主动发现问题”）

按目标逐项审核本单改动 + 对抗探针，发现 4 处问题并修复（均为 R 内确定性层，不动知识库、不加门禁/评分）：

1. **信息丢失（真缺陷）**：`relations-from-kb` 在 `env.status=no_match/unavailable` 分支和 `--no-kb` 分支直接返回 `relations: []`，把 `--facts` 的原生候选（如本次 `observed_states`/产品知识）整包丢弃——与“增强无结果不能排除风险”相反。**方案对比**：A 分支各自补一次 `discover_relations(facts)`（三处重复，易漏）；**B 统一出口（选定）**：ok/partial/no_match/unavailable 全部经 `discover_from_related`，disabled 走 `optional=True, disabled=True` 同一出口，facts 始终参与、`kb_enrichment` 始终披露状态；C 让 no_match 报错（错，合法态非错误）。修复后隔离冒烟 `--no-kb --facts` → `status=disabled` 且原生候选保留。
2. **引擎警告丢失 + 非列表 warnings 隐患**：`held_note` 从未输出、`list("字符串")` 会逐字拆开。修复：`_str_list` 归一并把 `warnings` 输出到 `kb_enrichment`；`enrichment_state` 原样透出。
3. **主动发现缺少确定性索引**：信号散落各关系行，需模型手工全扫才不易漏。**方案对比**：A 只改提示词（已有，不稳定）；**B 结果级 `kb_enrichment.signal_digest`（选定）**：把 conflicts/unverified/omitted_conditions/distinct_from/related_actions/source_changed/assertion_blocked_relation_ids/guardrail_record_ids/counterexample_record_ids 按 record_id + 原始值归并，note 明示“只归位不评分不判 PASS/FAIL”；不可用时也给空形状，稳定可读；C 程序生成用例/断言（越权，知识不代判）。回放证据已纳入 digest（场景2 B：conflicts 1 / unverified 2 / omitted 1 / blocked 2 / guardrail 1）。
4. **source_states 只读 evidence**：真实引擎 item 级公开 `source_states` 被忽略。修复：`_item_source_states` 取 item.source_states ∪ evidence[].source_state，信号与 `source_changed_items`/条件提示统一使用。

**新增锁定测试 8 项**（`KnowledgeToDiscoveryTests`，消费测试 31→39）：no_match/unavailable/`--no-kb` 三态保留 facts 与 warnings/enrichment_state；warnings 字符串不拆字；source_states 并集；digest 各分类与不升级 confirmed；空形状稳定；不可用态 digest 形状稳定。

**回归**：消费测试 **39 passed**；指定组合+引用守卫 **174 passed**；打包 `--verify` 通过（pkg3：873 个复制文件 + 校验单 = 874；与首轮文件清单逐项一致）；隔离冒烟 `--no-kb --facts` rc=0、relations=1、digest 键齐全；最终态全量 `pytest tests` **2209 passed / 3 skipped / 496 subtests**（较上一轮 2200 增 8 项新锁定测试 + 1 项补充；零失败）。
