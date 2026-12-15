# evals-baseline — 用例生成质量的机械基线

> **检出对照已迁移（2026-11-30）**：本目录的 E1 检出协议首轮 20 个 run 全部因「被测页面从未实现」阻塞，有效样本 0。检出能力对照改在 `bench/`（本地缺陷靶场，30 个缺陷分四层）按 `bench/PROTOCOL.md` 执行。本目录保留用例生成质量基线与 E1/E2 的历史记录，不再作为检出能力的证据来源。

## 这是什么

`scripts/eval_cases.py` 对同一批 cases JSON 打分，把分数存成本目录的 JSON，作为**跨版本比对**的尺子。
用途：改门禁、改 prompt、改判据之后，跑一次比对，低于基线就说明"合法但更空洞"，需要回查。

```bash
# 打分并与可比基线比对（确认退化退出码 1；不可比退出码 3）
python scripts/eval_cases.py --cases <cases JSON> --out <报告>.csv --baseline docs/evals-baseline/fixture-12-v2.json
# 重新存基线（仅在确认质量确实提升并评审通过后；新增 question_identity 字段）
python scripts/eval_cases.py --cases <cases JSON> --save-baseline docs/evals-baseline/<name>.json
# 条目级差异定位（结构 / 覆盖 / 断言，UTF-8 BOM）
python scripts/eval_cases.py --cases <cases JSON> --baseline <基线> --out-diff <差异>.csv
```

退出码：`0` 为评分完成且可比基线未触发退化阈值，`1` 为**可比**基线确认退化，
`2` 为用法/输入错误，`3` 为题目身份、schema 或评分口径不可比。不可比时仍输出
`comparable=false`、`incomparable_reasons` 与原因说明；`degraded={}`，原始阈值差异
仅放入 `unconfirmed_differences`，CSV 的退化计数标 `unknown`，不得解释为回归。

新保存的基线在 `case-eval-baseline/2` 内**增加** `question_identity`：对 `meta`
与 `requirements` 规范化后取 sha256，不依赖文件名、路径或键顺序；待评的功能设计、
验收拆解、场景、适用范围和 testcases 变化不会误判为换题。`input.sha256` 仍是整份
cases 的字节指纹。已发布的 `fixture-12-v2.json` 等旧 v2 基线没有题目身份，但当前
输入与整文件 sha256 完全相同时仍按 `matched_exact_input` 兼容；一旦用例发生变化，
因无法证明同题会返回 `3 / unknown`，而不是仅凭整文件 hash 不同断言换题。

更早的顶层指标基线（如 `fixture-12.json`）仍可读取，指标和历史值不回写，但没有
题目身份、工具版本或条目级摘要。只有整文件 sha256 精确匹配时可作同题比较；否则
标 `question_identity_missing` 并返回 `3`。需要在同一题的后续版本持续比较时，应在
评审确认后重新保存带 `question_identity` 的基线。工具版本或 `metrics_schema` 不同、
基线结构损坏、退化指标缺失时同样不可比并返回 `3`。

差异定位把指标级差异落到条目：结构（新增/已修复的结构错误逐条列出）、覆盖（新增/
已闭合的缺口、缺层变化）、断言（哪条用例的断言数从几变到几）、用例（新增/删除）。
主 CSV 的「条目级定位」列给出对应条目，`--out-diff` 给出完整明细。

样本与基线的目录规范见 `samples/README.md`（含真实需求样本的接入与脱敏要求）。

## 指标与退化方向

| 指标 | 含义 | 退化判定 |
|---|---|---|
| `coverage_layers_missing` | 四层矩阵缺层数 | 变大即退化 |
| `feature_l1_ratio` | 有 L1 用例的功能点占比 | 变小即退化 |
| `method_variety` | 有见证的设计方法数 | 变小即退化 |
| `assertion_density` | 平均每用例断言数 | 变小即退化 |
| `vague_or_placeholder` | 空话/占位命中数 | 只记录，高值需人工看 |
| `smoke_ratio` / `p0_ratio` | 冒烟 / P0 占比 | 只记录，越界由 RATIO 门禁判 |
| `gaps_open` | 覆盖缺口条数 | 只记录；缺口是义务不是得分 |
| `structural_errors` | `case_data` 结构错误数 | 应为 0 |

## 盲测工具（`scripts/blind_eval.py`）

机械基线只说明"用例结构是否更完整"，不回答"能不能抓到缺陷"。盲测用另一条链，协议见 `detection-protocol.md`：

```bash
# 1) 评测者生成"只含题面"的运行目录（答案键不进去）
python scripts/blind_eval.py prepare --fixture detection-fixtures/01-boundary-form.json --out runs/01-A

# 2) 交付前自检：目录里混入答案文件 / 答案 ID / 声明看过答案，都会被拒
python scripts/blind_eval.py verify --run runs/01-A --fixture detection-fixtures/01-boundary-form.json

# 3) 执行方提交 findings.json 后计分（检出/误报/分支/证据/未测义务），写 score.json
python scripts/blind_eval.py score --run runs/01-A --fixture detection-fixtures/01-boundary-form.json \
  --findings runs/01-A/findings.json

# 4) 新旧两版对照，标出不可比风险（同执行方/协议变更/夹具不同）
python scripts/blind_eval.py compare --a runs/01-A/score.json --b runs/02-B/score.json
```

要点：`detection-fixtures/*.json` **含答案**，只能留在评测者手里；执行方只拿 `prepare` 产物。计分不读自报数字，分支分母只能来自答案键，证据路径必须真实存在。随包（插件/技能包/仓库副本）对外分发时必须排除答案夹具目录，对外归档只用 `--sanitized` 去敏件，详见 `detection-protocol.md` 的「随包分发隔离」。

**2026-12-05 评分口径变更**：`blind_eval.py` 升至 `blind-eval/2.0`，增加显式条件组、有限同义词、否定语境与命中轨迹；`score.json` 新增 `scorer_version/scorer_sha256/answer_matches`。旧 score 缺评分器指纹，不得与新分数直接比较或混算；夹具答案键变更还会改变 `fixture_sha256`。历史结果保留原貌，不回写、不重算。

**99 已失去独立 holdout 地位**：`99-holdout.json` 的答案已被实现者读取并用于开发自检，现标 `holdout=false`、`evaluation_status=retired_holdout_development_regression`，只作开发回归及对未见答案执行方的盲测，不再计入准出留出集。新独立 holdout 须由未参与实现者另行冻结。

**靶场体系边界**：`bench/fixtures/deploy-record.json` 的 `browser_probes` 只证明部署和 UI 旅程可达；`api_and_static`、`browser_interaction`、`detection_efficacy` 分账，`unprobed` 不是 PASS。它不是正式检出率结果，也不能与本目录旧 E1 分数直接拼接。

## 冻结的运行矩阵（`run-matrix.json`）

`run-matrix.json` 是本轮实验的**预注册**：5 个夹具 × 2 臂 × 2 次重复 = 20 次运行，
逐条登记（夹具、臂、重复编号、run_id）、预算、规则与**冻结阈值**。出分后不得改
夹具、重复数、阈值或预算；如需变更，另立矩阵 ID 并同时披露。

```bash
# 单夹具配对评分（按夹具 + 重复编号配对，不是臂内聚合）
python scripts/blind_eval.py pair --matrix docs/evals-baseline/run-matrix.json \
  --fixture 01-boundary-form --results runs/ --fixtures-dir docs/evals-baseline/detection-fixtures

# 汇总：先夹具内取均值，再夹具间等权汇总；并给可复算 CSV
python scripts/blind_eval.py matrix --matrix docs/evals-baseline/run-matrix.json \
  --results runs/ --out-csv out/summary.csv

# 独立裁定：机械未匹配的发现逐条裁定（valid/false_positive/insufficient_evidence）
python scripts/blind_eval.py adjudicate --score runs/01-A/scores/01-A-1.json \
  --adjudication adjudication-01-A-1.json

# 归档：受限区完整件 / 常规去敏件（--sanitized 不含原始计分与答案 ID）
python scripts/blind_eval.py archive --matrix docs/evals-baseline/run-matrix.json \
  --results runs/ --out archive/M1 --sanitized
```

口径要点：

- **配对**按（夹具，重复编号），两臂用等价环境、相同授权、版本与重置方式，
  以及相同的时间与操作预算；臂内聚合会把不同环境的运行混在一起，配对差值就不再是
  「同一条件下换个做法」的差值。
- **无效配对**（夹具/协议指纹不同、预算不同、跨臂同一执行方、缺一侧 run）一律排除，
  原因逐条列在 `invalid_pairs`；**有效配对不足的夹具标为证据不足，不计入汇总分母**。
- **主指标** = 配对运行中命中冻结答案键的 blocker/major 缺陷数差值（B−A），
  先对同夹具重复取均值，再将各夹具等权汇总。
- **明细**按夹具给出新增命中、共同命中、A 有 B 无、两臂皆漏，以及「A 命中 B 未命中
  的 blocker」（新增 blocker 漏检）。
- **冻结阈值**由 `threshold_check` 逐项对照，只给事实；是否达标由人按
  `ab-protocol.md` 解读，工具不自动下「改造有效/无效」的结论。
- **归档分两层**：受限区完整件含原始计分与答案 ID；常规去敏件（`--sanitized`）
  不含答案 ID 与原始计分，只留汇总事实、去敏明细与 UTF-8 BOM 的可复算 CSV。

## 盲测复跑前置：E1/E2 都必须先过逐夹具就绪实测

首轮 E1（M1 检出对照，`M1-result.md`）与 E2（自主性对照，`autonomy-result.md`）均因**被测入口未部署**而无效——20 个 run 全 BLOCKED，两臂无有效业务执行数据。重新派发前，评测方必须按 `M1-execution-checklist.md` 第 5 节完成逐入口就绪实测登记：真实读回、重置结果、证据路径缺一不可，**首页能打开或 HTTP 200 只说明可达性**。五个夹具全部就绪才重发 E1 正式矩阵；E2 依据自己的已部署样本单独判断就绪，不与 E1 捆绑。在复跑产生有效数据前，有效性状态不得写"已验证"。

## 边界（不得夸大）

- 这里全是**机械指标**，只能回答"结构是否更完整、方法是否更多样、断言是否更密"。
- **不能回答**"用例是否抓到了真缺陷"——那需要真实执行与缺陷证据，只能靠评审抽检。
- **M10 的结构评分与 M9 的检出指标分账出具，两者不可互相替代**：结构更完整不等于
  抓到了更多真缺陷；M9 的检出收益也不能反推结构评分达标。
- 基线相同不代表质量相同；基线下降一定要查，基线持平不等于没问题。
- `fixture-12.json` 基于 12 条样例用例（回收站需求），只作口径样例，不代表真实项目基线；真实项目基线按 `<name>-<日期>.json` 另存。
