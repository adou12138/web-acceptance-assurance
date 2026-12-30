# 配置与环境检查

本指南覆盖 `check_environment.py` 实际检查的 8 项依赖：`python-runtime`、`node-runtime`、`playwright-core`、`headed-browser`、`playwright-mcp`、`figma-source`、`visual-parity`、`output-directory`。下文「playwright」一节涵盖 `playwright-core` / `headed-browser` / `playwright-mcp` 三项，「report-export」一节对应 `output-directory` 的可写性探测。

## 必需输入

- Figma 设计稿 URL。
- 页面 URL。
- 访问受保护页面时使用已有 storage state、Cookie 或人工登录；不提供密码给 Skill。
- 缺少页面 URL 时，用 `AskUserQuestion` 只询问缺失项，不猜历史地址；Figma URL 缺失不算缺料，按「最小可行跑法」降级。
- **本轮交互安全策略**：先核验本轮有效授权（用户本轮直接给出的四档选择，或完整验收主流程当前轮已确认并传入的授权记录）；已有覆盖所需操作的授权直接复用并记录来源，不重复询问，不得沿用历史运行。单项调用缺少或不足时才询问；完整验收不新开确认轮次、缺授权只做无需许可的观察并回报缺口。未获得覆盖所需操作的授权前不得启动交互测试，不得以 `safe` 默认兜底。选项为：`全部操作`（用户确认是隔离测试环境，所有分级均执行）、`安全操作`（只执行 safe）、`写操作拦截`（safe 真执行，caution 拦截写请求后执行）或 `仅静态检查`（不执行交互）。

### 交互安全策略确认

在环境初始化完成、访问页面或生成场景前，先核验本轮有效授权；仅单项调用在缺少必要授权或现有授权不覆盖所需操作时，用 `AskUserQuestion` 只确认缺失部分；完整验收不新开确认轮次，缺授权只做无需许可观察并回报缺口：

> 本次 UI 测试采用哪种交互安全策略？

| 选择 | manifest 值 | 可执行范围 | 必须标记 notRun 的范围 |
|---|---|---|---|
| 全部操作 | `all` | safe、caution、danger 全部分级，允许真实写入、删除、清空、支付、退款、解绑和下线 | 无；但必须记录 `testEnvironmentConfirmed=true`、动作前后证据和不可逆风险 |
| 安全操作 | `safe` | safe 分级点击及页面还原 | caution 与 danger 操作 |
| 写操作拦截 | `mockWrites` | safe 点击；caution 先拦截非 GET/HEAD/OPTIONS 请求再点击 | danger 操作 |
| 仅静态检查 | `staticOnly` | DOM、截图、样式、ARIA、无副作用探测 | 全部点击、键盘输入、表单校验、路由往返与浮层打开 |

通过 `--user-safety-selection` 传入本轮授权原始表述与来源（继承时由编排层附上来源），由门禁写入 `run-manifest.json` 的 `userSafetySelection`；规范化模式、写请求策略和由此受影响的维度一并记录。选择 `全部操作` 时还必须写入 `testEnvironmentConfirmed=true`，表示用户确认当前页面属于隔离测试环境；确认后允许执行包括不可逆动作在内的全部分级操作，并必须记录每个高风险动作的操作前后证据、请求/响应摘要和恢复性。未确认不得启用 `all`。本轮无有效授权时不得启动交互测试，也不得把 `safe` 当作默认值。

### 最小可行跑法

| 手上有什么 | 能跑到哪一步 | 必须标注的未覆盖 |
|---|---|---|
| 只有页面 URL | 页面盘点、按钮可用性、响应式、可访问性、资源与偏好维度、运行期观测（7.19–7.38 中不需设计稿的部分） | 7.1–7.8、7.23 全部 `notRun:未提供设计稿`；不得产出"还原度"结论 |
| 只有设计稿导出（PNG/JSON） | 设计侧模型、字段换算、像素 diff 准备 | 无页面数据 → 除设计侧检查外全部 `notRun` |
| 设计稿 + 页面 | 全流程 | 按实际执行情况填覆盖率 |
| 设计稿 + 页面 + 多角色凭据 | 全流程 + 7.34 | — |

去掉 Figma URL 时，报告标题不得写"还原度对比"，只能写"页面 UI 走查"。

### 无设计稿快速档（只有页面 URL 时）

只有页面 URL 也能跑完一条完整链路——**关键是别去凑设计稿**。管线对缺失输入有既定约定：缺哪个输入就跳过对应阶段，并在 `pipeline-log.json` 里写 `notRun` + 原因，不伪造成功。所以只要不传 `--design-json` / `--figma-png`，设计侧阶段会自动让位。

**第 1 步：主链路（一条命令）**

```bash
python scripts/run_parity_pipeline.py \
  --workdir ./parity-test \
  --page-url "<页面URL>" \
  --page-json ./parity-test/page.json \
  --report ./parity-test/report.json \
  --outdir ./parity-test/reports
```

不传 `--design-json` / `--figma-png`，`compare_fields` 与像素 diff 阶段自动跳过并留痕。

**第 2 步：交互类维度（按本轮安全策略挑选，不交互的一项都不跑）**

```bash
# 按钮可用性与双向盘点（7.22）
node scripts/node/run_button_audit.cjs --url "<页面URL>" --safety-policy <策略> --out ./parity-test/buttons

# 状态场景（7.25 暗色 / 7.26 打印 / 7.33 接口异常）
node scripts/node/run_state_scenarios.cjs --url "<页面URL>" --safety-policy <策略> --out ./parity-test/state-scenarios

# 多页用户旅程（7.39）
node scripts/node/run_journeys.cjs --url "<页面URL>" --safety-policy <策略> --out ./parity-test/journeys
```

参数以各脚本 `--help` 为准；`staticOnly` 策略下这三个脚本都不启动浏览器，相应维度填 `notRun:策略不允许交互`。

**第 3 步：报告**

跑 `generate_reports.py` 出 HTML/JSON/CSV 三件套。标题写"页面 UI 走查"，**不得出现"还原度"**。

**预期 `notRun` 清单**（这些是缺设计稿的必然结果，写清原因即可，不算漏测）：

| 维度 | 原因 |
|---|---|
| 7.1–7.6（像素层） | 未提供设计稿，无比对基准 |
| 7.7–7.8（样式/图标层） | 同上 |
| 7.23（元素双向盘点） | 只有单侧（页面）数据，无法双向 |
| 7.34（角色差异） | 未提供 `--roles`，非默认步骤 |

**能覆盖到的**：7.9–7.22（响应式 / 健壮性 / 行为 / 按钮）、7.24–7.27（静态探测）、7.28–7.33（控件细节 / 状态场景 / 网络条件矩阵）、7.35–7.38 与 7.45（运行期观测 / 载荷完整性）、7.39（旅程）、7.40 与 7.44（性能 / 首响应时延）、7.41 与 7.43（可访问性规则 / 键盘可达性）——占 50 个维度里的一半以上。只有 7.42 需要设计稿（有 `--design-json` 时同样自动执行）。

> 反例提醒：不要因为"没有设计稿"就整体拒答，也不要为了凑数去网上找一张相似图当基准——那会把主观比对伪装成还原度结论。

## 测试启动门禁

环境检查不是 Skill 加载动作。以下任一情况调用 `scripts/start_test.py`：① 用户明确表达启动意图（开始 / 启动 / 重新执行 / 检查 / 查看 / 走查 / 验证 / 测 / 审 + parity / Figma / 视觉 / 还原 / 对照 / 响应式 / 自适应 / 断点 / 适配）；② 同一轮同时提供 Figma URL 与页面 URL。**只有单个页面 URL 但带检查意图时同样启动**（按输入矩阵降级为页面侧链路）。纯咨询（解释依赖、查看配置、问"响应式是什么"）或「无指令文本 + 单个页面 URL」不触发。口径与 `scripts/start_test.py` 的 `TRIGGERS` / `should_start` 一致。

启动前由编排层核验本轮有效授权：已有覆盖所需操作的有效授权则直接复用并传入策略与用户原始授权表述；单项调用缺少或不足时才用 `AskUserQuestion` 确认缺失部分，完整验收不新开确认轮次、缺授权只做无需许可观察并回报缺口；未获覆盖所需操作的授权时不得启动交互测试，再传给门禁；门禁缺少策略时仍阻断，不默认使用 `safe`：

```bash
python scripts/start_test.py --instruction "<原始指令>" \
  --figma-url "<Figma URL>" --page-url "<页面 URL>" \
  --safety-policy <all|safe|mockWrites|staticOnly> \
  --user-safety-selection "<本轮授权原始表述>" [--test-environment-confirmed]
```

门禁成功后才可访问页面、恢复登录态或执行交互，并将环境检查和安全策略写入 `parity-test/run-manifest.json`。

## 凭据与工作目录（先做这一步）

```bash
python scripts/init_workdir.py --root .
```

- 建立 `parity-test/{reports,shots,extract,button-audit,baseline/runs}` 与 `parity-test/.auth/`（基线目录是单数 `baseline`，与 `baseline_regression.cjs` 的读取路径一致）。
- 向工作区 `.gitignore` 追加 `parity-test/`、`.auth/`、`*.storage.json`、`*.cookies.json`、`auth_info.json`、`.vp_profile*/`。**只追加缺失行，不改写已有内容**。
- 凭据只落 `parity-test/.auth/`，报告、日志与对话均不得出现 Cookie 或 token 原文；失败重登时删除旧文件再登录。

## figma-source

官方主页：https://www.figma.com/；官方文档：https://www.figma.com/developers/api；登录：https://www.figma.com/login；设置入口：https://www.figma.com/settings。

优先使用已连接的 Figma MCP。MCP 不可用时，使用用户已配置的 Figma REST token。按“Account settings → Personal access tokens”创建最小只读 token，写入受信任 WorkBuddy MCP 配置。运行只读用户探测验证；token 失效时在官方设置中轮换或撤销。token 不得回显、写入报告或提交仓库。

## playwright

官方主页：https://playwright.dev/；官方文档：https://playwright.dev/docs；认证说明：https://playwright.dev/docs/auth。需要浏览器导航、调整视口、执行页面脚本、截图和存储态能力。登录优先恢复已有 storage state；无 storage state 时请用户在可见浏览器中完成登录。禁止自动填充密码、验证码或绕过登录。认证状态只保存在 workspace storage state，失效时删除后重新人工登录。

## visual-parity

官方参考：https://playwright.dev/docs/screenshots。可选连接，用于整页及区块像素/样式 diff；连接后运行 `compare_pages` 探测。不可用时降级为 Playwright 截图和 computed style，对报告标记 `partial`，不得声称像素级验证完成。

## python-runtime

官方下载：https://www.python.org/；官方文档：https://docs.python.org/3/。需要 Python 3.10+；运行 `python scripts/check_environment.py` 验证版本。用于环境检查、场景生成、证据归一化、基线和报告辅助。不读取凭据。

## report-export

CSV 官方参考：https://docs.python.org/3/library/csv.html。确认 `./parity-test/reports` 可写，执行只读创建/删除探测文件。报告只写 workspace 输出目录；写入失败时保留 JSON/HTML 或结构化标准输出，不伪称 CSV 已生成。

## 国内环境（代理与镜像）

大陆网络访问 Figma 官方服务与下载 Playwright 浏览器常不稳定，首次搭建容易卡在依赖。按下列顺序处理，仍不通再走离线降级（见各依赖段「不可用时降级」）。

### 1. Figma API / 页面访问

- Figma REST API（`api.figma.com`）与 `figma.com` 在大陆通常需要**代理或合规 VPN**；优先在公司网络或已配置代理的终端运行。
- 给运行环境设置代理（不影响 token 本身）：

```bash
# 仅对该会话生效；不要写进仓库或报告
export HTTPS_PROXY=http://<代理host>:<port>
export HTTP_PROXY=http://<代理host>:<port>
```

- 若使用 Figma MCP，确认 MCP 宿主进程继承了上述代理环境变量；MCP 不可用时，`run_official_extraction.cjs` 走 node 路径同样继承代理。

### 2. Playwright 浏览器下载（国内镜像源）

Playwright 默认从 `playwright.azureedge.net` 下载 Chromium，大陆常超时。改用国内镜像：

```bash
# 国内镜像（任选其一，推荐 npmmirror）
export PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright
# 或
export PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright

# 再安装浏览器
npx playwright install chromium          # 独立使用 playwright 时
# node 兜底路径（run_official_extraction.cjs）依赖 playwright-core：
npm i playwright-core && node -e "require('playwright-core')"   # 其浏览器仍走上面的 DOWNLOAD_HOST
```

> 若浏览器已装在非默认目录，用 `PLAYWRIGHT_BROWSERS_PATH` 指向它，`resolveChrome()` 会优先读取（Windows/macOS/Linux 路径均已支持）。

### 3. npm 镜像（安装 playwright-core / playwright 时）

```bash
npm config set registry https://registry.npmmirror.com
```

### 4. 仍不可用的兜底

- Figma 拿不到：用设计稿导出的 **PNG/JSON** 走「只有设计稿导出」最小可行跑法（见上文表格），相关还原度维度标 `notRun`。
- 浏览器装不上 / 页面打不开：放弃像素级对比，降级为 Playwright 截图 + computed style，报告标记 `partial`，不得声称像素级验证完成。

## 验证与恢复

先运行：

```bash
python scripts/check_environment.py
```

只读检查不安装、不修改 MCP、不登录。返回 `ready`、`partial`、`needs_setup` 或 `unavailable` 后按结果路由。服务超时最多有限重试；认证失败回到授权恢复；核心设计数据、页面权限或对象匹配缺失时停止受影响阶段。
