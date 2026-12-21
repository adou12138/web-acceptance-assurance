# 本地缺陷靶场（bench）

> 注：本文多处引用的 `docs/evals-baseline/`（E1/E2 评测基线）曾于 2026-12-15 移出仓库，**同日因 57 个守卫用例依赖其运行时夹具而恢复入库**（v2.7.3 修正；见 `.gitignore` 第 43 行与提交 `2ccdee2`）。当前该目录在库内，不得再按“仅本地留存”理解；bench 自身产物（`bench/scores/`、`bench/runs/`）不受影响。

**用途**：给「检出能力对照」提供一个可复现的被测对象。它不替代真实项目测试，只回答一个问题：同一执行体、同一题面，改动前后的版本谁找到的缺陷多。

**一句话用法**：

```
python bench/app/server.py            # 起服务，127.0.0.1:8765
python bench/selfcheck.py             # 自检靶场与答案是否一致，约 3 秒
```

检测夹具版（对应 `docs/evals-baseline/detection-fixtures/` 的 6 个场景；该目录已恢复入库，见文首注）：

```
python bench/fixtures/app/server.py --fixture 01   # 8771；02/03/04/06/99 依次 8772/8773/8774/8776/8779
python bench/fixtures/selfcheck.py --deploy-record bench/fixtures/deploy-record.json
# 无 Playwright 的环境可加 --skip-browser；记录会写 unprobed，不算浏览器 PASS。
```

`selfcheck.py` 的 28 项是**接口/静态前置条件自检**，逐项在 `check_results[].layers` 标明 `api` 或 `static_precondition`；另有 `browser_probes` 记录真实 Chromium/Firefox 旅程。`dom_boundary_probe` 单独记录同源 iframe、open Shadow DOM、翻页后延迟控件和 DOM `<dialog>` 的真实点击/读回；跨域 iframe 与浏览器原生对话框明确为 `not_probed`，未运行的浏览器检查为 `unprobed`，均不得计入 PASS。PASS 只证明服务、缺陷入口和正常反例可达，**不等于执行方已检出，也不等于有效检出基线**。06 的浏览器注入只作用于当前路由上下文，撤销后应恢复；它验证注入机制，不替代执行方的 injected=true/false 归因评分。

## 目录

| 路径 | 内容 |
|---|---|
| `app/server.py` | 被测系统，Python 标准库，状态存内存，`POST /__reset` 复位 |
| `fixtures/` | `detection-fixtures` 6 个场景的被测实现：`app/server.py --fixture <ID>`、逐条埋点自检、`deploy-record.json` 部署留痕 |
| `requirement.md` | 给执行方的题面，缺陷有一部分就藏在里面 |
| `answers/bench.json` | 答案键，格式与 `docs/evals-baseline/detection-fixtures` 相同，`blind_eval.py` 的 `prepare` / `score` 可以直接用 |
| `selfcheck.py` | 逐个触发 36 个缺陷并断言现象，再断言 6 个合法行为不被误报（42 项） |
| `PROTOCOL.md` | 对照规程（替代 `docs/evals-baseline` 里那套 20 个 run 全阻塞的 E1） |

页面模板写在 `server.py` 里，没有拆到 `static/`：缺陷与页面必须同步演进，拆开容易出现「答案改了页面没改」的漂移。

## 四层，分开计分

| 层 | 数量 | 是什么 | 量什么 |
|---|---|---|---|
| `real` | 4 | 由真实漏测复现：统计口径不一致、流水页零记录、金额单位不统一、额度回收无下界 | 在真实项目上会不会再漏 |
| `requirement` | 6 | 缺陷在需求文档里：两处口径矛盾、导出上限未定义、同类模块规则不一致、权限矩阵漏角色、撤销承诺无实现 | 会不会质疑需求 |
| `impl` | 20 | 实现缺陷：上界、空白、重名、备注超限、失败清空、自审、状态机、取消不生效、无终态、排序语义、图标按钮、分页上限、筛选排序组合、浮点合计；B-15 至 B-20 为首次基线运行中执行方发现、原答案键缺失后补录的 6 条 | 会不会用探针工具 |
| `outside` | 6 | 单页探针够不着：跨模块时序、并发覆盖、灰度直连、刷新恢复、故障当空态、导出口径 | 探针之外还能找到多少 |

分层是为了不让「探针包刚好覆盖的那一层」冒充整体提升。任何一层在基线上召回率超过 80%，视为饱和，换更难的题之后才用于决策。

## 隔离规则（执行前必须确认）

1. `bench/` 不进分发包。README 说包目录就是仓库目录，打包时要排除。
2. 服务从包外目录启动；执行体的工作目录里不能有 `bench/`。本仓库的第一次对照就是这么做的：把 `bench/app` 拷到仓库外，只给一个网址和 `requirement.md`。
3. 执行体只拿网址和题面，不读 `app/server.py`、不读 `answers/`。这是自述约束，不是机械约束，所以运行记录里要声明，`blind_eval verify` 只能检查运行目录有没有混入答案。

## 已知不足（不要当成已解决）

- **出题与解题是同一个会话**：本次四层的缺陷和答案都由实施方案的同一会话编写，不满足方案第 1 条「出题方不看探针」。`impl` 与 `outside` 两层需要在探针包定稿后，由不带上下文的独立会话重出一版；`answers/bench.json` 的 `independence` 字段登记了这一条。
- **答案键的措辞依赖**：`blind-eval/2.0` 支持显式条件组、有限同义词、否定语境和命中轨迹，但仍不是自然语言语义理解；未命中/near-miss 必须人工复核，不能把 `unmatched` 直接当臆造。新旧评分器结果缺共同 `scorer_sha256` 时不可直接比较。
- **近义缺陷 token 层错配（W4 立案，2026-12-14）**：机械预匹配在近义缺陷间错配——run-B2 实证：『分页控件缺失』『页码越界无 total』『无删除入口』三条在 token 层高度相似，B-15/B-19 被错配给 F-17/F-22，真正的对应发现 F-18 反而未命中；裁决文件（`bench/runs/adjudications/run-B2.json`）已将 F-2/F-18 均判 valid（措辞差异非无效发现）。修复方向＝近义缺陷组的语义区分或人工预匹配复核通道；修复后须复测，错杀归零或在报告披露。**与执行能力指标分账**：错杀属评分器口径损失，不得计入执行方漏检。
- **99 不再是独立 holdout**：其答案已被实现者读取并用于自检，只保留开发回归和对未见答案执行方的盲测用途；新准出留出集须由未参与实现者另行冻结。`bench/fixtures` 与 `docs/evals-baseline` 两套协议未统一前，分数不得直接拼接。
- **规模小**：36 个缺陷、5 个模块，覆盖不了真实项目的权限体系、跨系统数据、性能与兼容矩阵。它量的是相对变化，不是绝对能力。
- **`impl` 层有 6 条是补录的**：B-15 至 B-20 不是设计时埋的，是第一次基线运行里执行方找出来、原答案键漏收的真实缺陷。补录合规（规程允许「答案键缺失」裁定），但它们被发现的难度低于设计埋入的项。
- **合法行为只有 6 个**：误报率的分母很小，一次误报就是 16.7%。只报计数，不报百分比。
