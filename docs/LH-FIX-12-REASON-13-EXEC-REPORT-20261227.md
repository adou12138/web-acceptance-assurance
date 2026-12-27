# LH-FIX-12 + LH-REASON-13 执行报告｜可拔插可靠性修复 + 独立测试推理

2026-12-27 · 单会话顺序施工（先 FIX-12，后 REASON-13）· 仅改 R，未提交未推送

## 0. 基线（施工前）

- `git status --short`：10 个已修改文件 + `docs/LH-REASON-11-*` 三份未跟踪材料（与施工单基线一致）；HEAD `b93ae5f`；`git diff --cached --stat` 空。
- 改前副本（sha256 前 16 位）：`agents/web-acceptance-assurance.md e87b5ab8486c0f53`、`references/autonomous-testing.md 7deff47d428f3d34`、`references/runbook-gates.md df23a1741edbe229`、`references/business-pitfalls.md 7f2d342c2c961109`、`scripts/business_knowledge.py 9509e97ce8577028`、`scripts/result_check.py 5fc2ab2d357f1b04`、`tests/test_kb_enrichment_consumption.py fb82d9952ddd77e0`（存于 `%TEMP%/lh-fix12-13/backup`，随临时目录清理后不影响仓库）。
- 真实授权隔离安装只读复验：`QA_KB_HOME=…/隔离 环境/round4/H`、`KB_PATH=…/user_knowledge`，`gen-910f0e7ad61f0fe54a95`（公开 `related` 入口直调，未写库、未读内部文件做缓存逻辑）。

### §0 探针（修复前 → 修复后，真实库只读 + 内存变体）

| 探针 | 修前 | 修后 |
|---|---|---|
| 问卷/复制 base（limit=12） | rc0 ok 12 条，`discover_from_related` → ok 12 行 12 信号 | ok 12 行 12 信号（正常样本继续贡献可归属信号） |
| 同响应 `disabled=True`（off） | **ok 12 行 12 信号**（禁用未切断注入） | `unavailable` 0 行 0 信号（禁用零贡献） |
| 同响应 `status=error` | **error 仍 12 行 12 信号**（错误状态被采纳） | `unavailable` 0 行 0 信号（`invalid_status` 拒收） |
| 同响应 `excluded=1`（bad_shape） | **EXCEPTION TypeError** | `unavailable` 0 行 0 信号（`malformed_envelope`，不打断可选主任务） |
| 考试/防作弊 | ok 3 条 | ok 3 条 |
| 不存在对象/测试 | no_match 0 条 | no_match 0 条 |
| 缓存：只换 `KB_PATH` A→B（不传 kb_root） | **返回 ds-A，子进程仅 1 次** | 依次 A、B、A（每次独立查询，3 次调用） |
| 缓存：同路径两次任务 | 第二次取缓存旧代 | g1 → g2（各自查询） |
| `rc=2` + `status=ok` 载荷 | **被当成功接纳，可缓存** | `nonzero_exit` 拒收（严格抛出 / optional 降级原生） |

## 1. 已修复（LH-FIX-12，`scripts/business_knowledge.py` + 回归）

1. **删除跨调用/跨任务缓存**（`_RELATED_CACHE` 及读写逻辑）——不再靠时间戳猜代次或按参数键复用；同一步骤复用以传入同一 envelope 为准。回归：`test_single_decision_single_query_independent_decisions_requery`、`test_kb_path_switch_a_b_a_uses_current_config_each_call`、`test_two_independent_tasks_same_path_get_fresh_generation`、`test_no_match_then_data_and_timeout_then_recovery`、`test_disabled_zero_subprocess_after_previous_real_call`、`test_cross_project_or_dataset_not_shared_in_cache`（原意保留，不再依赖清缓存）。
2. **统一响应采纳边界 `_validate_related_envelope`**（`related_from_engine` 带 `returncode`；`discover_from_related` 注入 `returncode=None`，不假装已验证进程）：
   - 非零退出：仅 `unavailable/not_built`（合法不可用）保留原因且只能当不可用；`ok/partial/error/未知` 一律 `nonzero_exit` 拒收；
   - 状态：`ok/partial` 经结构校验后可用；`no_match` 必须零项（带项=`contradictory_response`）；`unavailable/not_built` 剥离 `items/excluded/rule_backlinks`（业务载荷不参与判断）；`error`/未知/缺失=`invalid_status`；
   - 命令与回显绑定：`command != related`=`wrong_command`；`query.object/action/entry/module` 与请求显式冲突、顶层 `project` 冲突=`wrong_binding`；未回显字段不宣称已验证，项目名不等于数据集名（不比较）；缺 `schema`/`command` 的旧响应兼容；
   - 结构：`items` 非数组/含非对象、`excluded` 非数组或含非对象、`rule_backlinks` 非数组、`query` 非对象、`scope` 非对象、`evidence` 非数组或含非对象、`source_refs/source_states/omitted_conditions/distinct_from/related_actions/unknowns/exceptions` 非数组、`counterexamples/normal_controls` 非数组或含非对象 → 整份 `malformed_envelope` 拒收；`warnings` 等纯展示字段容忍并归一（字符串→单条、非列表忽略，不逐字拆）。
3. **`disabled` 最优先**：`discover_from_related` 入口先判 `disabled`——即使同时传入合法或畸形 `related_envelope`、设置了 `QA_KB_HOME`，也不触碰增强、零子进程、不采纳注入，只返回原生 facts + `reason_code=disabled` + 稳定 `signal_digest` 空形状（不删除调用者已有 facts）。
4. **异常隔离与原生保真**：`optional=True` 只捕获 `KbUnavailableError` 转诊断并等价 `discover_relations(同一份 facts)`；原生代码错误照常抛出；`facts` 输入不被修改（normal/fallback/malformed 三种路径均断言）；原生关系与原生反例保留。
5. **CLI 严格/可选路径**：`relations-from-kb --no-kb` 返回 `status=disabled`（rc0，原生 facts 保留）；严格路径遇未配置/超时/非零退出/畸形响应 rc2 明确失败不重试；文档写明降级用同份 facts 执行 `relations --input` 或 `relations-from-kb --no-kb --facts`，并实跑验证（`test_cli_strict_error_then_native_relations_input_fallback`）。

**LRQ-13 已修复**（`scripts/result_check.py`）：新增 `identity_anchor` 最小兼容——spec 声明 `object_id` 却既无 `expected_sha256`、也无任何检查的 `locator/expected` 绑定该对象标识时，追加 `identity_anchor=no_basis` 项，`summary.suggest` 不再为 `pass`（"无身份锚点应标证据不足"）；有锚点（键检查/哈希）时行为与既有完全一致。回归 +4：相邻对象同标题同总数+锚点→identity/title/count 均 mismatch、suggest=fail；正确对象→pass；无锚点→no_basis/incomplete；sha256 作为锚点→pass。**没有改既有状态机/评分/门禁，也不把解析失败算产品缺陷。**

**文档接线**（`agents` 只保留触发与引用，未改）：`references/autonomous-testing.md` 独立推理条合并 REASON-13——应变化链+应不变链（含可验证下游目标/基线/对照）、成功表象不等于闭环（同一响应两处展示非独立证据、高影响/冲突结论必须配推翻性观察、普通场景不机械加动作）、异常后保留对象/状态/入口/已试动作/未解释差异并选区分性观察（被反驳解释不重试、无新证据写阻塞/剩余风险）、`signal_digest` 只定位不代替推理、导出先验身份再验内容；增强边界条补不缓存/严格降级/采纳规则；`references/runbook-gates.md` §3 补身份锚点调用约定、收口口径合并 REASON-13；`references/business-pitfalls.md` 新增 §20 可迁移经验 7 条（含"文件存在≠内容正确""显示相同≠同一对象"迁移表述，注明合成经验非产品历史缺陷）。

## 2. 已复现但未修复

- 无未修复的已复现缺陷：§0 四个反例（禁用仍带信号、error 状态仍产候选、`excluded=1` 崩溃、缓存串库/rc2 被采纳）均已修复并有回归锁定。
- 保留限制（非缺陷）：`result_check` 对 PDF 无文本层、旧格式不支持、合并格仅左上持值/日期为存储值原样返回/页眉页脚文本框不支持——capabilities 原有披露未改；`relations-from-kb` 注入路径无退出码只能按"未验证进程"处理。

## 3. 模型回放（人工执笔，非宿主执行）

`docs/LH-FIX-12-REASON-13-ACCEPTANCE-20261227.json`：五场景 A（无库，`kb status=unavailable/not_configured` 仍产原生候选）/ B（注入候选）/ C（反驳或撤掉），每场景含 `evidence_level` 标注（function-output / model-replay）。关键可观察差异：
- 批量复制：A 已覆盖源/副本身份、数量、内容独立、重开（如实不削弱）；B 增补目录资格正反对照、后缀可选分支、复制 vs 导出区分，旧摘要冲突不判错只记录区分。
- 列表详情不一致：`observed_states` 两种分叉实际产生不同 observed 行；分叉1（纠正后一致）停止错误归因；分叉2（独立重读仍不一致）转向状态/入口与写入同步；只读访客解释单独成行不套用。
- 接收方不可用：A 分清发出与接收；B 增加确认/过期三态、起算点未知不判超时、管理员范围解释不套用；C 输入确认后可用观察 → 调整读回点。
- 导出相邻对象：`result_check` 真实执行——正确文件（首段封面、字段在表格）pass；相邻对象同标题同总数+身份锚点 fail；无身份锚点 incomplete（no_basis）。
- 自选跨角色场景（审批链，未写入提示词）：无库仍推得受益人与终态可执行、反例与成功表象分层。

**如实声明**：模型回放片段是人工按当前规范执笔，证明的是"按现有输入可得这些判断"的合理路径，**不能证明宿主自主决策**；A 已覆盖的项记无增量；所有观察为合成/模拟，非真实站点结果。

## 4. 宿主或现场待验

- 宿主是否真正按提示词读取 `knowledge_signals/signal_digest` 并改变计划：本机无独立宿主运行证据，标待验。
- 真实网站业务执行、真实导出产物核对、真实宿主与部署端知识库联调：未执行（未授权/无宿主），不宣称检出率提升。
- 真实隔离安装 1.1.0 仅做只读探针（§0 表），不作为生产代次或默认接入证明。

## 5. 命令与结果

| 命令 | 结果 |
|---|---|
| `python -m pytest -q tests/test_kb_enrichment_consumption.py tests/test_kb_query.py` | **85 passed**（消费测试 39→50，+11 净增：新增 `LhFix12AcceptanceTests` 7 项 + 缓存/切换/独立任务/空后数据/禁用零调用等替换与新增） |
| `python -m pytest -q tests/test_change_impact.py tests/test_observation_bridge.py tests/test_observation_to_lead.py tests/test_exploration_runner.py tests/test_result_check.py` | **168 passed, 20 subtests passed** |
| `python -m pytest -q tests -rs` | **2224 passed, 3 skipped, 1 warning, 496 subtests passed**；跳过原因：①本机 Playwright/Chromium 不可用（`test_dom_boundary_probe.py`）；②未设 `WAA_BACKUP_DIR`；③插件缓存目录不可定位/不存在（后两项 `test_skill_registration.py`） |
| `python build/package.py --help` / `python build/hermes_skills.py --help` | 已确认参数：`package.py --out <dir> [--verify]`；`hermes_skills.py --out DIR [--root ROOT]`（`--out` 必填） |
| `python build/package.py --out <隔离新目录> --verify` | 隔离副本完整性与关键脚本执行通过 |
| `python build/hermes_skills.py --out <隔离新目录>` | verify OK（5 SKILL + description≤60 + 残留 0 + 共享层齐全） |
| 隔离目录（清空 `QA_KB_HOME/KB_PATH/PYTHONPATH`、cwd 在临时目录）①`relations --input facts.json` ②`relations-from-kb --no-kb --facts facts.json` ③`relations-from-kb` 无配置 ④注入正常合成增强 ⑤注入畸形 `excluded=1` optional | ① rc0 原生关系 ② rc0 `disabled` 且原生保留 ③ rc2 明确错误 ④ signals=['n-1']、digest.omitted=1 ⑤ `malformed_envelope` + 原生关系 1 + 原生反例 1；加载模块确认来自打包目录；包内扫描仅命中任务编号标注与既有路由标签，无私有路径/样本 |

## 6. 变更文件

`scripts/business_knowledge.py`（FIX-12 边界与采纳规则）、`scripts/result_check.py`（identity_anchor）、`tests/test_kb_enrichment_consumption.py`（50 项）、`tests/test_result_check.py`（43 项）、`references/autonomous-testing.md`、`references/runbook-gates.md`、`references/business-pitfalls.md`、`docs/LH-FIX-12-REASON-13-ACCEPTANCE-20261227.json`、本报告。


## 7. 事后审核轮（22:35 起：从「能查阅业务资料」到「能用业务知识主动发现问题」复核）

按目标逐项审核本单改动 + 对抗探针（真实隔离 1.1.0 只读 + 内存/临时目录变体），发现 4 处问题并修复（仅 R；不动知识库/引擎/门禁/评分/状态机）：

### 7.1 畸形子字段击穿可选主任务（真缺陷：FIX-12 采纳规则未覆盖实际消费字段）

探针（去业务化合成，`discover_from_related(..., optional=True, facts=native)`）：`excluded=[{"id":["x"]}]`、`excluded=[{"id":{"a":1}}]`、`items[].id` 非标量（普通项与 `rule_status=excluded`）、`target_objects=5`、`target_aliases={"a":1}`、`forbidden_claim_terms=7`、`read_entries=9`、`discriminating_checks=3` —— 修前全部抛 `TypeError`（unhashable / not iterable），可选主任务被打断；根因是 `product_knowledge_from_related` 直接以 `id` 做 set 成员、直接迭代这些列表字段，而校验器只覆盖了部分字段。

**方案对比**：A 只在 `_validate_related_envelope` 加校验（边界干净，但文档允许的 `product_knowledge_from_related` 直接调用仍崩）；B 只在消费者做宽松归一（静默接受畸形数据，违背 fail-closed「整份拒收」）；**C 分层防御（选定）**——校验边界把这些实际消费的标识/列表字段纳入整份拒收，同时消费者用 `_dedup_key`（可哈希安全键）与 `_as_list` 兜底，直接调用也不崩。

修复后探针全部转为 `status=unavailable`、`reason_code=malformed_envelope`、原生关系/反例保留、零异常；正常响应继续贡献 12 信号（真实 1.1.0 复验 `validated ok 12` / `12 signals`）。

### 7.2 身份锚点漏掉 `basis.key` 与数字 `object_id`（真缺陷：错误对象可得到 pass）

探针（`result_check.check` 实际 CLI）：A) spec 无 `object_id`、只声明 `basis.key=ROW-07`，产物是相邻对象 ROW-08 且标题/份数碰巧相同 → 修前 `suggest=pass`（与文档口径「`object_id` 或 basis 键一致」直接矛盾）；B) `object_id=12345`（数字）→ 修前 `_has_identity_anchor` 因非字符串直接放行，`suggest=pass`。

**方案对比**：A 强制 schema 必填 `object_id`（破坏既有调用兼容，否决）；B 把任一 key 定位都当锚点（标题 key 也能冒充身份锚点，假锚点，否决）；**C 声明口径并集 + 标量文本归一（选定）**——`_declared_object_ids = object_id ∪ basis.key`（文档既有口径），锚点标量按 `str` 比较（数字 ID 与单元格文本可对齐），两者皆未声明时不臆造要求。

修复后：A → `identity_anchor=no_basis`、`suggest=incomplete`；B → 同样不再 pass；数字 `object_id` + 字符串 key 检查 → 锚点成立、行为与既有有锚点用例一致。

### 7.3 `exceptions`（原文例外/限制）在消费边界被丢弃（真缺陷：主动发现少一类信号）

引擎文档约定 `knowledge_signals[]` 字段包含 `exceptions`；真实 1.1.0 响应中 `limit-receive-24h-window` 的 `exceptions=["不在用例中指定 24h 的起点与边界值；不做秒级临界验证"]`。校验器已把它纳入信号数组字段，但 `_KB_SIGNAL_FIELDS` 与 `signal_digest` 都没有它 → 模型看不到这条限制（“限制/例外”恰是主动发现需求遗漏的素材）。

**方案对比**：A 只透传进 `knowledge_signals`、不进索引（模型需手工全扫，易漏）；**B 信号透传 + `signal_digest.exceptions` 定位索引（选定，与既有 omissions 等一致、只定位不判分）**；C 用其自动生成排除用例/断言（知识越权代判，否决）。

修复：`_KB_SIGNAL_FIELDS` 增 `exceptions`（键存在才带，空值/原样保留）、`build_signal_digest` 增 `exceptions` 分类并保留空形状；文档（autonomous-testing 判读条 + 主控字段列表）同步 `exceptions` 判读口径（作为排除边界，不扩展为正向断言）。真实响应复验：`digest.exceptions=1`，关系行信号带出原文例外。

### 7.4 文档自相矛盾

`references/autonomous-testing.md`「增强可拔插边界」③ 仍写「同一任务相同参数进程内去重」，与同段 ⑦（LH-FIX-12 不缓存）及代码冲突 → 改为「有限超时（60s）不反复等待，不做跨调用缓存（见⑦）」，测试类 docstring 同步。

### 7.5 本轮新增锁定与验证

- `tests/test_kb_enrichment_consumption.py`：畸形用例 +9（excluded id 非标量×2、id 非标量×2、护栏/读取列表字段非数组×5）、矩阵 +`rc2+no_match`、digest `exceptions` 正向与空形状、判读字段断言；`tests/test_result_check.py`：+2（`basis.key` 声明强制锚点；数字 `object_id` 归一与锚点）。
- 回归（最终态）：`tests/test_kb_enrichment_consumption.py tests/test_kb_query.py` **85 passed**；`tests/test_change_impact.py tests/test_observation_bridge.py tests/test_observation_to_lead.py tests/test_exploration_runner.py tests/test_result_check.py tests/test_reference_links.py` **181 passed / 50 subtests**；全量 `pytest tests -q -rs` **2226 passed / 3 skipped / 496 subtests**（较上轮 2224 +2 新用例；跳过原因同上：Playwright 不可用、WAA_BACKUP_DIR 未设、插件缓存目录不可定位）。
- 真实 1.1.0 只读复验：`_validate_related_envelope` 接纳 ok 12；`discover_from_related` 12 关系行 / 12 信号；digest：conflicts 3 / unverified 12 / omitted_conditions 3 / distinct_from 4 / related_actions 8 / exceptions 1。
- 重新打包 `build/package.py --out <隔离目录> --verify` 通过；`build/generate_manifests.py --check` 一致；隔离目录（清空环境变量、cwd 临时目录）`relations-from-kb --no-kb --facts` rc0、relations=1、digest 键含 `exceptions`。
- `docs/LH-FIX-12-REASON-13-ACCEPTANCE-20261227.json` 用当前代码重生成（5 场景 A/B/C 与 6 段模型回放不变，证据等级标注不变）；临时探针与临时包目录未入库。

### 7.6 剩余缺口（如实）

宿主是否实际读取 `knowledge_signals/signal_digest/exceptions` 并改变计划仍待真实宿主运行验证；真实站点/真实导出/部署端知识库联调未做；`result_check` 的 PDF 无文本层、旧格式不支持、合并格/日期/页眉文本框边界沿用既有披露；A/B/C 中模型回放仍为人工执笔（非宿主自主决策）；不宣称检出率提升。
