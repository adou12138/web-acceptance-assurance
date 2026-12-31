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
- 快照过大时工具会落盘为文件，**必须读落盘全文**再断言，预览截断处往往正是要判的内容。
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
