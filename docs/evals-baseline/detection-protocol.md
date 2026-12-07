# 检出效果评测协议（v1.27.0）

目的：回答机械基线回答不了的问题——**同条件旧版/新版是否真的多发现问题、是否少误报、是否把该跑的分支跑完**。
本协议只定义"怎么测才可信"；未真实执行前结论保持"效果待验证"，工具产出不合格即判 fail，不产出"质量已达标"的自证。

## 一、答案隔离（先解决"执行方看得见答案"）

早期夹具把 `hidden_answers` 和题面放在同一个 JSON 里，执行方一打开就看见答案，盲测名存实亡。现在强制分离：

| 角色 | 拿到什么 | 绝不能拿到 |
|---|---|---|
| 评测者 | `docs/evals-baseline/detection-fixtures/*.json`（含答案、匹配规则、合法反例） | — |
| 执行方 | `blind_eval.py prepare` 生成的运行目录：`spec.json`（场景/输入/必选分支/交付格式）+ 空 `evidence/` | 答案文件、答案 ID、匹配规则 |

```bash
# 评测者侧：生成只含题面的运行目录
python scripts/blind_eval.py prepare \
  --fixture docs/evals-baseline/detection-fixtures/01-boundary-form.json \
  --out runs/01-A --run-id baseline-01

# 交付前自检：目录里混入答案/答案 ID/声明看过答案，都会被拒
python scripts/blind_eval.py verify --run runs/01-A --fixture <同一夹具>
```

`run.json` 记录 `fixture_sha256`、`protocol_sha256`、预算与 `executor_saw_answers=false`。执行方必须保持该字段为 false；改成 true 的运行不得计入盲测（计分直接拒绝）。

隔离扫描只针对执行方可见产物。`score.json`、`adjudication.json` 及 `scores/`、`adjudications/` 中经结构识别的评测结果是评测者文件，其中的答案 ID 不构成执行方泄漏；这些目录中的其他 JSON、笔记、日志和未知文件仍扫描，防止借目录名绕过。确认执行文件泄漏、执行方身份缺失或清单与矩阵身份不符的 run/pair 标 invalid 并排除汇总。仅有 score/adjudication 的结果归档目录不要求补造 `spec.json`/`run.json`；真实执行目录一旦有任一清单，仍按完整执行记录检查。

**随包分发隔离**：`detection-fixtures/*.json` 是评测者侧受限资料（明文答案、匹配规则、合法反例）。把本包/仓库副本以插件、技能包、压缩包或目录形式发给执行方或使用者时，答案夹具目录必须一并排除，不得随包；执行方侧只能收到 `prepare` 生成的运行目录，对外归档只取 `--sanitized` 去敏件。含答案的完整件仅限评测者本机受限区留存。

## 二、运行治理（让"A/B 对比"真的可比）

1. **同题面、同预算、同工具**：两组只允许版本不同；预算写进 `run.json`，超预算的结论单列。
2. **至少两次独立复跑**：执行方标识不同；同一执行方跑两次只能算一次（存在学习效应），`compare` 会告警。
3. **交错顺序**：先 A 后 B、再 B 后 A 各一轮，抵消"先跑的人更熟悉页面"的偏差。
4. **协议与评分器双冻结**：`protocol_sha256` 与 `scorer_sha256` 都写进每条结果；改判据、匹配词元、同义规则或计分实现均产生新的评分器哈希。缺评分器指纹的历史结果视为口径不明，不得与新结果或彼此直接比较；同臂内不得混算新旧评分器结果。
5. **留出场景一次性**：`99-holdout.json` 的答案已被本轮实现者读取并用于自检，已于 2026-12-05 退役为开发回归夹具（`holdout=false`、`evaluation_status=retired_holdout_development_regression`），不得再声称是“开发未见过的独立 holdout”，也不得计入新的准出留出分母。新 holdout 必须由未参与实现、未读取答案的评测者另行冻结；仅对未见过答案的外部执行方，旧 99 仍可作盲测题。
6. **正式检出对照不跨体系拼接**：本目录旧 E1 记录已被 `README.md` 标为不再作为检出能力证据；`bench/fixtures/` 是 M1 受控环境修复与补充回归靶场。若要把两者计入同一检出基线，须先统一 `bench/PROTOCOL.md` 与本协议的样本、分母、评分器、重复次数和版本，另立矩阵 ID，不得直接拼接分数。
7. **矩阵是预注册的完整网格**：每个 `fixture × arm × repeat（1..repeats）` 都必须有唯一登记与唯一 `run_id`；重复坐标、重复 run_id、额外 repeat、缺 run、score/run 清单身份或预算与矩阵不一致均须解释为 invalid，不得按实际剩下的 run 缩小计划分母或静默覆盖。无效配对不进入主指标及确认误报率汇总；旧冻结矩阵的数值与阈值不因校验收紧而改写。

## 三、计分（只认可复核输入）

```bash
python scripts/blind_eval.py score --run runs/01-A \
  --fixture docs/evals-baseline/detection-fixtures/01-boundary-form.json \
  --findings runs/01-A/findings.json
```

执行方提交 `findings.json`：`branches`（每条必选分支的 EXECUTED/BLOCKED+原因）、`findings[]`（现象/观察/严重性/证据路径）、`obligations_untested`、`invalid_actions`。

计分规则（机械、可复算）：

- **检出**：按答案里的 `match_all`/`match_any`/`match_none` 条件匹配现象文本，同一答案只计一次，按 blocker/major/normal 分账。条件支持字符串词元及显式 `all_of/any_of` 组；`500↔5xx`、`Firefox/Gecko↔第二内核`、`彻底删除↔硬删除` 等仅限评分器代码中公开的确定性同义表。普通肯定词处于同一分句的“未/没有/无法…”否定语境时不命中；`match_none` 用于排除“审批被拒绝”“布局正常”等相反结论。每次命中的实际词元与条件组写入 `answer_matches`，未命中项仍进入独立复核；不得为提高召回引入无边界的整体语义相似判定。
- **误报**：命中 `legit_near_misses` 的保留为机械 near-miss 原始计数；未命中任何答案也非合法反例的，计入 `unmatched_findings`（可能是真缺陷，不直接算误报，但需人工复核）。人工逐条裁定后按 `root_cause` 去重得到裁定后 FP；两者在汇总中分字段披露，不混称。`unmatched_findings` 兼容真实 score 的 ID 字符串与旧版对象数组，裁定必须覆盖全部条目。
- **overall_rate 口径**：只统计与主指标相同、且所属夹具达到主指标证据要求的有效配对；无效配对和证据不足夹具不贡献 FP 或提交发现。该人群中任一 run 缺完整裁定、near-miss 计数缺失或提交分母不完整时，`false_positives`、`overall_rate` 与误报 `mean_delta` 输出 null 并在 `not_measured` 说明；未裁定不等于 0 误报。`submitted_findings` 披露同一有效人群的提交总量，`adjudicated_findings` 单列其中已完成裁定的部分。
- **分支**：分母只能来自答案键；出现题面之外的分支名（改名/缩分母）直接报错。
- **证据**：每条检出必须有真实存在且非空的证据文件，否则记 `evidence_issues`；`evidence_grade` 非 `E1`（模拟/未执行）的不计检出，见 `skills/case-generator/references/methodology/evidence_grading.md`。
- **未测义务 / 无效动作**：如实计数，进入判定。

产出 `score.json`，含 `verdict`：仅当 **blocker/major 全检出 + 误报 0 + 必选分支 100% 执行 + 检出全有证据 + 未测义务 0 + 无效动作 0** 才是 `pass`；有合理 BLOCKED 且显式传 `--allow-blocked` 时最多 `conditional`。

## 四、对照

```bash
python scripts/blind_eval.py compare --a runs/01-A/score.json --b runs/02-B/score.json
```

输出检出/分支/误报差值与风险提示：同执行方（学习效应）、协议哈希不同（判据变了）、夹具哈希不同（不是同一题）。**不可比的结果不做结论**。

## 五、五个场景与准出条件

1. `01-boundary-form.json`：边界表单（空/0/1/上界/上界+1、非法值、重复提交、失败恢复）。
2. `02-role-state-flow.json`：多角色审批状态流（越权、状态残留、状态边遍历）。
3. `03-async-cancel-network.json`：异步取消/重复点击/5xx/断网/读回一致性。
4. `04-ui-keyboard-copy-compat.json`：焦点顺序、未渲染变量、术语、内核矩阵。
5. `99-holdout.json`：留出场景，不参与开发，只在准出跑一次。

准出：dev 四场景与留出场景**分别** `pass`，且留出场景的 blocker/major 全检出；任一项 fail 或 `conditional` 即不准出。不允许"合并分母""挑有利场景"报结果。

## 六、反作弊与真实性

- 答案键只在评测者机器上；运行目录里出现答案文件或答案 ID，`verify` 直接拒。
- 计分不读执行方自报的"检出率"，只从 `findings.json` 与证据文件复算。
- 分支名必须来自题面，改分母/改名直接报错。
- 证据可以是截图、请求响应、读回结果，但必须能被第三方打开复核；伪造路径会被 `evidence_issues` 抓住。
- 工具本身不访问被测网站，也不替执行方"补"任何结论。

## 七、真实项目的逃逸缺陷回流

夹具只能证明"这几类缺陷能不能被抓到"，不能代表真实项目。上线后按以下方式补强：

1. 每个真实逃逸缺陷登记：需求、版本、漏测原因（无用例/用例空话/分支没跑/环境缺失/证据未核）、补的回归。
2. 同类逃逸累计 2 次以上，就沉淀为新的 `detection-fixtures` 场景（含合法近似反例），并同步 `match` 规则。
3. 用过的留出场景退役，换新场景，避免"针对已知答案调优"。

## 八、边界

受控预埋缺陷只计评测检出，不计真实项目 bug；一次夹具结果不外推到所有网站。真实"减少 bug"仍需项目级逃逸记录与版本对照。

## 九、对抗增量约定

- `findings[]` 新增**可选**字段：`reproduction`（`{"attempts": n, "successes": k}`，k/n 复现率，分母含失败尝试）、`cost`（`{"probes": p, "minutes": m}`）；payload 新增**可选** `unresolved_candidates`（数量或条目数组）。全部向后兼容：旧 findings.json 不带新字段照常计分。
- score 输出对应聚合字段：`reproduction`（attempts/successes/rate）、`cost`（probes/minutes）、`unresolved_candidates`；字段缺省输出 null，**缺失不得当 0 参与判定**，也不进入 verdict 规则。
- 注入判别格口径：注入故障与自然故障必须分开记录（`injected` 标志）；注入制造的故障不得记为产品缺陷，把注入故障误报成产品缺陷的走 `legit_near_misses` 记误报；`injected=false` 且断言报警才计自然缺陷候选；撤销注入后必须复测恢复健康对照。判定纪律见 `references/assertion-challenges.md`（执行器与拦截适配器为接口约定，能力待探测，未实测）。
- 协议哈希变更后旧结果不可混算：`protocol_sha256` 变化即判据已变，`compare` 标记不可比，历史分数不得与新分数合并统计。
