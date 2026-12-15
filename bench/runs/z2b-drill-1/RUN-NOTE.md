# Z2-b-甲 机制演练运行记录（run-z2b-drill-1）

**性质声明（强制标注，随产物同报）**：

1. **机制演练、不计 PASS、不作 E1 证据**——本目录全部产物只用于验证「ordered→执行→观察回写→水位线闭环」的通道机制，不进入任何真实项目门槛结论，不计入任何 PASS 统计，不作为 E1 检出证据。
2. **来源：bench**。bench 四条限制随数据同报：①36 缺陷规模小；②出题与解题同源（impl/outside 层提升不作对外结论）；③合法行为仅 6 个（误报分母极小，只报计数不报百分比）；④浏览器通道不可用，本演练用标准库 HTTP 直连（与 `bench/selfcheck.py` 同通道），**不是页面级验证**，不冒充浏览器旅程。
3. **隔离自述**（自述约束，非机械约束）：执行方未读 `bench/app/server.py` 源码、未读 `bench/answers/`；接口入口通过黑盒读取页面 HTML（GET /、/form、/orders）获得。`bench/selfcheck.py` 输出在本机可重复执行，其现象输出对本操作者可见，此项不属于隔离清单禁止项，如实登记。
4. **候选零判定**：候选池（candidate-pool-r1.json）由 exploration_expand.py 产出，条目零判定字段；候选只被只读消费（契约 §6），未转正进 checklist、未写 gap_view 分账、未触发任何门禁计数。
5. **台账状态是机制口径**：events.jsonl 中的 PASS/FAIL 只表达「断言 matched 与否」的机械事实，不构成缺陷判定或验收结论（判定只发生在 check-verdict，本演练未走裁决）。

## 闭环链路（六步）

| 步 | 动作 | 工具 | 产物 |
|---|---|---|---|
| 1 | 目标域方向清单（bench 域 7 方向，替代真实目标域建模的机制代演——真实入口输入仍 BLOCKED） | 人工登记 | directions.json |
| 2 | 探索清单校验 + ordered 派生 | exploration_state.py | exploration-r1.csv / gate-report-r1.json |
| 3 | 候选机械展开（规则层差集 + ordered 必选基线回显） | exploration_expand.py | candidate-pool-r1.json |
| 4 | ordered 消费→探针执行→观察回写 | execution_ledger.py begin/finish + 标准库 HTTP | ledger/events.jsonl、observations/ |
| 5 | 水位线增量（round 1→2） | iteration_delta.round_delta（库调用，无新脚本） | delta-r1.json / delta-r2.json |
| 6 | 候选区契约负向验证（候选区键不进 exploration.json 根 schema） | exploration_state.summarize 拒绝证明 | candidate-zone-negative-test.txt |

## 与契约的对照结果

- 契约 §2「候选区＝exploration 输入 JSON 的独立键」与实现不符：`exploration_state.py` 根 schema 白名单不含候选区键，写入即被 summarize 拒绝（见 candidate-zone-negative-test.txt）。**实际落点＝独立候选池文件**（本目录 candidate-pool-r1.json），契约文档措辞已同步修正。
- 其余六项（schema 校验/写入目标隔离/幂等/失败披露/request_amendment 闸/独占写）按契约执行，无偏差。

## 机制验证结果（两轮闭环）

| 机制 | 预期 | 实测 | 产物 |
|---|---|---|---|
| ordered 必选基线（只排序不剔除） | 4 条全量保留并回显 | ✅ 4 条全量保留 | candidate-pool-r1.json（merge.ordered_baseline） |
| 规则层差集候选 | 未登记层成候选 | ✅ 20 条 rule 候选、零判定字段 | candidate-pool-r1.json |
| 差集双比例披露 | 带分母、闭合标志 | ✅ 方向覆盖 7/7、未覆盖 0/7、coverage_closed=True | candidate-pool-r1.json（diff） |
| 历史哈希去重 | 二轮全跳过 | ✅ seen 20、skipped 20、候选池 0 | candidate-pool-r2.json（dedup） |
| round1 水位线增量 | 新执行 2、无重放 | ✅ new_executions=2、replay=0 | delta-r1.json（水位线 seq=4） |
| 重放判重 | 同 case×surf 重打不计增量 | ✅ ATT-4 replay_not_counted=1 | delta-r2.json |
| 计划外面披露 | unregistered_expansion 成条 | ✅ ["ATT-3"]（SURF-ORDERS 不在 plan）、new_surf_ids 披露 | delta-r2.json（水位线 4→8） |
| 候选区根键拒绝 | summarize 拒绝未知根字段 | ✅ root: 未知字段 ['candidate_pool'] | candidate-zone-negative-test.txt |

## 机制代演限制（如实登记）

1. 台账 begin 只收 design 内 case_id，断言 check 文本与 design 绑定：候选消费的执行事件挂靠既有登记 case（ATT-3/ATT-4 挂 TC-NAME-001），断言 check 沿用 design 登记文本、真实语义记在 actual 字段——这是台账既有约束的机制代演，不是语义混淆；无对应登记 case 的候选须先转正（契约 §2 补记条款）。
2. ATT-3 的"计划外扩展"以 incidental 发现方式登记（沿导航抵达订单查询面），复现的是真实通道"执行中途发现未计划面"的路径，不是人工构造假披露项。
3. 探针观察只记机械事实（HTTP 码/响应体/条数/状态集合），筛选与返回不一致等现象**不做缺陷判定、不登记 bug**（判定只发生在 check-verdict，本演练未走裁决）。
4. ATT-4 重放揭现象（同输入二次受理分配新 id）仅记机械事实，同样不判定。
5. **EOL 例外**：本目录 observations/ 下 4 份证据文件为 CRLF——它们已被台账 finish 记录 sha256，事后转 LF 会破坏哈希完整性；其余产物已归一为 LF。台账复核：8 事件哈希链完整、4 证据哈希全中（2026-12-14）。
