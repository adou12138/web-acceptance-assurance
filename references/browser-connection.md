# 浏览器连接与工具选择

本文件规定「用什么连、怎么连、句柄怎么用」。它是执行期工具层的唯一入口；具体业务断言、证据归因仍按 `methodology.md`、`execution-evidence.md`、`exploration-runtime.md` 执行。工具能力只提供观察与操作通道，不构成业务通过证据。

## 一、先判定会话里有哪套 MCP

判定只看会话中实际出现的工具名，不靠猜：

| 工具名特征 | 结论 |
|---|---|
| `take_snapshot` / `list_pages` / `evaluate_script` / `wait_for` / `click`（无 `browser_` 前缀） | Chrome DevTools MCP |
| `browser_snapshot` / `browser_evaluate` / `browser_wait_for` / `browser_click` | Playwright MCP |
| 两套都没有 | 先按第四节处置，不得改用 HTTP 探测替代页面验证 |

**默认独立 Playwright MCP 操作**；Chrome DevTools MCP 只用于**同一浏览器实例**上的诊断（控制台/网络/运行时），不作为默认驱动。仅在用户明确要求，或既有多轮资产已按 Chrome DevTools 记录 `uid` 时才切其驱动；切换必须在报告中留痕并重取该通道快照——两套的 `uid`/`ref` 互不相通。

**默认执行纪律（LH-USABILITY-01）**：
- **先观察窗口，再行动作**：每次动作前先取当次页面快照/可交互元素窗口并留存，再执行点击/输入/导航；不凭上一轮印象盲点。
- **同实例判定看目标页面身份**：Playwright 标签列表与 DevTools `list_pages` 比对时，用非敏感页面标识（页面标题、页面内稳定对象/表单名、标签序号与打开顺序）确认是否同一目标页；**不把 URL 当唯一身份**（跳转/参数/重定向会误判），也不把 URL 写入对外报告作为身份依据。
- **保存后必须重开同一对象核验**：保存/提交后离开并重新打开同一记录（按名称/编号定位，不靠列表第一行），核对保存值与非目标对象未被误改。
- **通道缺失如实记影响**：所需通道不可用或能力未实测时，记录受影响用例/检查项与业务影响，按缺口分类登记并保持阻塞；**不得静默降级**为 HTTP 探测、仅截图或半套通道冒充完成。
- **不自动接管用户日常浏览器、不改全局设置**：登录由用户在有头窗口手动完成；不自动附着用户正在使用的日常 Chrome，不修改全局 MCP/系统/浏览器配置或安全开关。需要配置变更时停下来说明并等待用户确认。
- **复用已有能力记录**：优先读取当次会话已有能力表/前序通道记录；能力结论随环境变化，执行前实测刷新，不重复探测已确认项，也不把历史结论当永久保证。

**注入类挑战的通道降级路由**（与 `assertion-challenges.md` 能力表一致）：需要做请求拦截/路由替换（`page.route` + `route.fulfill` 注入已知故障）时，先探测当次通道能力——Chrome DevTools MCP 只有观测类工具（`list_network_requests`/`get_network_request`），**无 route/fulfill 能力，不能完成注入**。此时两条出路：

1. 切到 Playwright MCP 执行注入挑战（切换留痕、重取快照）；
2. 当次无法切换时，把该项按缺口四分类登记，标注「能力待探测，未实测」并附恢复条件，**不得虚构注入结果**，也不得用观测类工具回看的网络记录冒充注入证据。

通道能力会随环境变化：以上结论基于 2026-11-19 实测，每次执行前仍须实测当次通道，历史结论不作保证。

**CDP `Fetch` domain 全集盘点（借鉴清单改进方案 2.2，缺口清单——机制级骨架，逐项待实测）**：Chrome DevTools MCP 当前只暴露观测类工具，注入类能力（`Fetch.enable` → `requestPaused` → `continueRequest` / `fulfillRequest` / `failRequest`）未在 MCP 工具面登记。以下清单是探索手段的物理上限账，逐项标注状态，执行前实测刷新，**不得虚构未实测项的能力**：

| CDP 能力 | 状态 | 对探索的影响 |
|---|---|---|
| 请求拦截改写（fulfill/fail/continue） | 待实测——MCP 工具面未见 | 5xx/断网/延迟注入的通道级实现；不可用时降级 Playwright MCP `page.route`（见上） |
| 请求暂停后修改请求头/体再放行 | 待实测 | 变形输入、异常头注入（token 篡改/边界值） |
| 鉴权挑战拦截（401 回放） | 待实测 | 会话过期路径、重试策略 |
| 模拟网络条件（`Network.emulateNetworkConditions`） | 待实测 | 弱网/高延迟下的加载态与防重 |
| 响应体逐字节改写 | 待实测 | 契约违反类探针（字段缺失/类型漂移） |
| CORS/凭据行为改写 | 待实测 | 跨域边界（v1.47.2 已有 crossorigin 专项，通道级复验待测） |

盘点纪律：本表是**缺口账不是能力宣言**——实测到一项就刷新一行并留证据路径；实测不到的保持"待实测"，对应探针按缺口四分类登记，不得用观测记录冒充注入证据。

## 二、连接与登录态

| 连法 | 配置要点 | 适用 |
|---|---|---|
| 独立 Playwright MCP（默认） | 专用测试 profile/独立上下文，不共用用户日常浏览器 | 常规测试、需 route/注入挑战、独立证据 |
| 自起 + 固定 profile（主推） | `--userDataDir <固定目录>` | 常规测试，登录态跨会话保留 |
| `--autoConnect` | Chrome ≥144 且已开远程调试 | 仅在用户明确同意后复用已登录 Chrome |
| `--browser-url` | 先手动带 `--remote-debugging-port` 起浏览器 | 沙箱起不了浏览器或端口方案 |

- **不要自动接管用户日常浏览器**：未获明确同意不调用 `--autoConnect`/附着日常 Chrome；测试优先独立上下文/固定测试 profile。
- **不要用 `--isolated`**：临时目录，关闭即清空，登录态不保留，测完无法复跑。
- **不修改全局设置**：不改系统/MCP/全局浏览器配置；通过 MCP 参数做的连接选择须留痕。
- **登录由用户在有头窗口手动完成**：不自动填账号密码、不读浏览器 Cookie（读凭据会被安全策略拦）。
- 登录成功用多信号判定：URL 离开登录页 **且** 出现真实业务内容（账号名、列表首项），不看「还有没有密码框」。
- 掉登录就让用户重登一次，比导出 Cookie 快。

## 三、机器人检测（只在真被拦时处理）

表现：页面早跳验证码、直接回「访问异常」、登录反复失败而手动浏览器正常。先切连接模式（`--autoConnect` / `--browser-url`，不注入自动化开关）；必须自起时**两个参数一起加**：

| 层 | 消除方式 |
|---|---|
| 浏览器 UI 层（顶部「正受到自动测试软件控制」信息栏） | `--ignoreDefaultChromeArg=--enable-automation` |
| JS 特征层（`navigator.webdriver === true`） | `--chromeArg=--disable-blink-features=AutomationControlled` |

只加一个会漏：删开关 ≠ 关特性。命中检测时把手段记入问题单；无证据不假设被封。

## 四、连不上或工具缺失时

1. 确认 `~/.workbuddy/mcp.json`（不是 `.mcp.json`）已配置对应 server，args 与 schema 一致；
2. 改配置不热加载：重启宿主 + 在连接器管理里手动「连接 / 信任」；
3. 仍不可用：报告工具阻塞，受影响用例记 `BLOCKED` 并写明缺口，**不得**以 `curl`/HTTP 状态码冒充页面渲染与交互验证——HTTP 探测只能作为可达性旁证，需与页面证据分开标注。

## 五、句柄与调用纪律

- **Chrome DevTools**：页面级工具（`take_snapshot`/`evaluate_script`/`wait_for`/`click`/`fill`）必填 `pageId`，取自 `list_pages` 行首编号；刷新或新开标签后重取。`fill` 参数名是 `value`（不是 `text`）；`wait_for` 的 `text` 是数组；**没有「等消失」语义**，判断结束要「先等出现 → 轮询快照直到不在」。
- **Playwright**：`ref` 来自最近一次快照；需要坐标判重叠时启动加 `--snapshot-boxes`。
- **`uid`/`ref` 只在当次快照有效**：页面异步刷新、路由跳转、弹层开合后必须重读快照再操作，禁止跨轮复用。
- 快照过大时工具会落盘为文件：保留完整脱敏原件，正常模型回传首选 `python scripts/evidence_window.py deliver --evidence-dir <证据目录> --path <相对路径> --target <目标> [--assertion '<断言 JSON>'] --compact [--run-id <轮次> --phase plan|execute|adjudicate --cost-records <成本.jsonl>]`（或 `python scripts/hybrid_entry.py evidence --trace-dir <运行目录> --step <步骤> --target <目标> [--assertion '<断言 JSON>'] --compact`）：`--compact` 是 Agent 获取正文的首选精简输出，stdout 仅一份正文+来源指纹+定位范围+覆盖/截断+结论+`allowed_as_pass`+`needs_expand`+`next_action`+`risks`（非通过断言/歧义/缺失/截断风险不省略），`model_usage.available=false` 时无宿主用量不虚报；完整诊断 JSON 不带 `--compact` 或用 `--out` 落盘按需存取。程序内部决定是否扩读，一次只回送一份最终正文——小页或必需全局直接返回完整正文一次，大页唯一可靠命中只返回带行范围的局部；目标缺失、歧义、截断或否定断言覆盖不足均不得判通过（看 `verdict`/`allowed_as_pass`/`next_action`），按实际最终正文 UTF-8 字节与回传次数记入既有三阶段成本（缺宿主用量标 unavailable，缓存与推理不重复加总）；原 `window` 保留为按需小窗口生成/诊断模式，需要记录断言时用同一脚本 `assert --window <窗口.json> --assertion '<断言 JSON>' [--session <会话.json>]`，首败保留、不得择优重放；`hybrid_entry.py evidence --diagnostic` 仅输出完整/局部/扩读字节对比，不回送多份正文；证明不存在、全局数量与跨区断言仍须完整覆盖原件，不得据局部窗口判通过，按 `coverage.status`、`needs_expand`/`expand_reasons` 换目标或转待核实。
- 截图落盘：Chrome DevTools MCP 有 workspace roots 限制——`take_screenshot --filePath` 只能写入工作区根目录（通常是宿主打开的 workspace），任务工作区在 workspace 之外（例如 `<工作区外的任务目录>/`）时直接写可能被拒（Access denied / outside workspace roots）。实测可行的绕行：先把截图写到系统临时目录，再复制回任务工作区 `evidence/shots/`：
  1. 调用 `take_screenshot` 时 `filePath` 用临时目录绝对路径：`C:/Users/<用户>/AppData/Local/Temp/<任务>-<序号>.png`（也可先向工具查询允许的 roots）；
  2. 用命令行把临时文件复制到 `<task>/evidence/shots/`（如 `cp "$TEMP/<文件>.png" "<task>/evidence/shots/"`）；
  3. 复制后确认落盘成功且非空（`ls -l` 或检查文件大小；0 字节或文件未出现即失败，重截而不是假设成功）；
  4. 在 `findings.jsonl` 的 `screenshots` 里写相对工作区路径（如 `evidence/shots/BUG-001.png`），由 `delivery_bundle.py` 总装内嵌。
  实测命令示例：`take_screenshot --filePath C:/Users/<用户>/AppData/Local/Temp/shot-01.png`，随后复制；不要改系统配置或把截图写到工作区外的无关目录。
- 等待用状态信号（文本出现/消失、列表项、按钮恢复、URL 变化），不用固定 `sleep`；超时不是失败，重等一次并记录。
- 资源泄漏（内存/句柄/监听器/连接池）增长可用 `resource_leak.py` 机械检测（阈值未定只披露、超阈出 pending 候选不直接 FAIL），见 `discovery-capabilities.md`。

## 六、双通道协同（驱动归 Playwright，观察归 DevTools）

仅当两套附着同一浏览器实例时可用：先比对 Playwright 标签列表与 DevTools `list_pages`，以非敏感页面标识（标题、页面内稳定对象名、打开顺序）确认指向同一目标页；**不以 URL 作为唯一身份**。不一致或无法确认时**退化为单通道**（独立 Playwright 完成驱动与观察），并在记录中写明缺失的是哪个诊断通道及其影响，不静默假称双通道。

1. **单通道写操作**：任一时刻只有一个通道点击/输入/导航，切换前对齐页面并记一行 `[切换] 驱动 → 诊断，原因：…`；
2. **标识不互通**：`ref` 只给 Playwright、`uid` 只给 DevTools，换通道必须重取快照；
3. **驱动成功但状态没变 → 换诊断通道**，顺序固定：控制台 → 网络 → 运行时求值；不要同通道重复点击制造「工具返回成功」的噪音；
4. 弹窗只由驱动通道处理；测试期间不调用关闭浏览器的动作。

未对齐时看到的差异一律不采信；通道越权、标识混用、未对齐导致的异常记为**流程错误**，不计入应用缺陷。页面状态确实没变且控制台/网络/运行时均正常，才升级为前端逻辑缺陷候选。

## 七、证据边界

- 快照、截图、控制台日志、网络记录按 `execution-evidence.md` 归档到当轮 `evidence/`，命名带时间前缀；
- 采集工具返回空 issues、进程成功退出、候选排名靠前，**都不构成**业务通过证据；
- 只用观察通道看到的现象记「待复核候选」，附复现动作后才转缺陷；
- 因工具限制未做成的检查（跨域 iframe 内脚本、无坐标快照、文件写入受限）如实记为证据缺口，不写「已检查」。

## 八、深层排障入口

跨域 iframe 读取、审批卡循环、流式输出结束判定、标签接管失败等细节，若本机装有 `web-agent-stream-capture` 技能，按其 references 目录下的 MCP 适配层与排障文档处理；没有该技能时按本文件与当次工具 schema 自行收敛，并把新踩的坑补进当轮工作记录，不写回站点专属选择器。

## 九、跨调用通道止损与脏页导航（LH-EFF-R3 EFF-01/02）

每次外部浏览器/接口派发前调用 `python scripts/execution_guard.py before --state <轮次目录>/execution-guard.json --round-id <轮次> --target <目标> --browser-channel <通道> --case-id <用例> --attempt-id <尝试> --step-id <步骤> --action-kind <readonly|readback|write|navigation> --action <动作短名>`，返回后调用 `record --outcome <ok|timeout|empty|error|unknown|interrupted|pending_verification|...>`；`allowed=false` 一律不派发。同轮同通道同目标首次只读超时只允许一次有界只读诊断或重等，第二次连续只读超时立即冻结该共享通道并停派，换命令或重启 CLI 不清零，其他独立通道/对象继续；冻结只在 `record --record-kind recovery --outcome recovered --evidence <本地证据>` 确认恢复后解除。业务异步查询等待无终态记 `pending_verification`（不判产品失败、不计入只读超时预算）。写前落盘意图、写后记确认或未知：超时、空返回、进程中断立即禁止重放，恢复第一步必须换独立只读通道读回；读回 `confirmed_effect` 才转只读验证，`unconfirmed` 保持待核实。离开编辑页前必须提供 `--page-state clean|dirty|unknown`，`dirty` 或未知暂停导航，不自动保存/丢弃/强关。交接摘要只使用 `resume` 返回的脱敏白名单字段，不传密码、Cookie、令牌、原始响应或含查询参数的地址。

## 十、混合只读生产入口（LH-HYBRID-01 S6）

- **统一入口与显式通道**：需要复用已验证只读 UI 模板或选择浏览器通道时，用 `python scripts/hybrid_entry.py plan|run|verify|audit|evidence ...`。`--channel` 可选 `local-playwright`（默认，Playwright 空临时 context）、`ego-browser`（显式启用本机已发现 SDK）或 `auto`（探测不可用仅在派发前回退）；已派发后的超时/未知不换通道重试，未探测不假设 SDK 可用。
- **规划与实际执行**：`plan` 只读匹配项目/环境/版本/操作绑定的 verified 资产，`candidate`/`disabled`/跨绑定一律走探索；`run` 实际采用已验证模板或探索并提取候选，失败/停用/候选未验证明确 `handoff.to_ai=true`；`verify` 仅 candidate 可在独立轮次实际运行并按独立需求预期晋级。`run`/`verify` 默认沿用既有 `execution_guard`、`cost-records.jsonl`/`cost-summary.json`、`evidence/`/`windows/` 合同，并额外输出 `channel-report.json` 与 `entry-report.json`，不新建平行台账。
- **两项标准操作**：`--workflow` 区分旧关联目标 `questionnaire_target_lookup` 与状态只读核对 `questionnaire_status_check`（第二项仅按 `questionnaire_id` 参数化，输出 `status-report.json`）。两者按项目/环境/版本/操作分别绑定模板资产，旧资产不串用到状态操作，状态资产也不串用到旧操作；旧模板、旧字段与旧命令保持兼容。
- **裁决边界**：旧操作只按调用方从需求来源取得的独立预期核对（`--requirement-source` 与 `--expected-target` 成对出现，禁止用观测值补齐）；状态操作使用 `--expected-status-json`（`outcome`/`list_status`/`detail_status` 至少一项）与 `--requirement-source` 成对独立复验/裁决，未知状态词、状态缺失、临时变化、矛盾或证据不足均不判通过并转 AI/人工，不据列表状态判可收卷，不代签业务通过。
- **同轮证据复用与边界**：仅在 verified 模板命中且 `--reuse-trace-dir` 指向同一 `run_id`+`round_id`、同一操作、同一对象、同一浏览器通道且证据校验通过的轨迹时复用；拒绝跨轮/跨操作/跨对象/跨通道或篡改证据，拒绝时不重新打开页面。命中本身仍执行固定只读步骤（省去探索/重新发现）；命中并复用同轮证据时跳过全部固定步骤与列表/详情 2 次页面打开（`hit_savings`/`same_round_evidence` 记录跳过步骤、动作和边界），不新增 trace/命中记录、不改原证据，也不代表重新访问当前页面或替代独立复验。独立 `verify` 拒绝复用同轮证据。
- **历史轨迹动作序列建议（B2，按需）**：`python scripts/hybrid_template_store.py suggest --store <库> --project <p> --environment <e> --version <v> --workflow <操作> [--trace-dir <历史轨迹目录> ...]` 仅只读汇总当前绑定已登记历史轨迹及可选真实只读轨迹，固定动作序列与对象参数分离，输出 `suggestion_only` 数据建议并标明 `covered_by_template` 或 `needs_review`（新参数组合/未覆盖来源）；不执行页面、不写库、不自动晋级。同轮复用/复制记录、停用失效、证据不一致、写入或未知副作用及跨项目/环境/版本/来源不计入命中。
- **本地隔离演示（独立终验一键命令）**：`python scripts/hybrid_entry.py demo --out-dir <新目录>` 仅访问本机 127.0.0.1 演示页，覆盖两次独立采集、资产命中、错误关联与篡改发现、证据扩读同页完整/局部 UTF-8 字节对比、页面变化失效停用与停用后转 AI；缺真实模型用量只报字节、`token_savings_reported=false`，不报告 Token 节省。
- **真实 SDK 对照**：`python scripts/hybrid_entry.py compare --out-dir <新目录>`（或 `demo --channel ego-browser --out-dir <新目录>`）在同一本地页面/模板/独立预期下对照默认 Playwright 与本机真实 ego-browser SDK，比较行为一致性与字节返回量，不宣称性能优越、不改全局默认、不安装。
- **S7 可复跑终验**：`python -m unittest tests.test_goal_s7_status_assets -v`（仅本机 127.0.0.1 隔离夹具，覆盖 Playwright 与真实 ego-browser 两通道的状态资产全流程、同轮证据复用零请求/零页面打开、拒绝越界复用、未知转 AI、失效停止与旧模板兼容）。
