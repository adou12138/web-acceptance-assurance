# portability.md — 运行环境可移植性契约（阶段 3 产物）

> 目标：分发包脱离源码仓库独立可跑（V11）、不依赖 WorkBuddy 安装目录和已有配置（V15）、不要求用户修改项目源码（V12/V18）。本文件是四类目录契约与运行依赖的单一权威说明。

## 一、四类目录契约

| 目录 | 定位 | 权限 | 约定 |
|---|---|---|---|
| **插件安装目录**（包根及其子目录） | 只读分发的代码与协议 | 只读（不写入） | 所有内核脚本以自身文件位置为基准定位（`parents[N]` 类稳定路径）；安装目录迁移后无需任何配置改动 |
| **用户工作目录**（宿主会话 cwd） | 执行 agent 的工作现场 | 按宿主授权 | skill 命令示例标注"包根/业务目录"两种执行口径；禁止依赖 cwd 命中包内文件 |
| **测试产物目录** | 台账、证据、报告落盘 | 可写 | 默认落在用户工作目录下按任务命名；与安装目录严格分离；卸载插件不删除产物 |
| **用户配置目录**（独立） | 个人配置、基线、token | 独立于宿主与安装目录 | api-test 默认 `~/.liheng/waa/wjx-api-test/`（WorkBuddy 旧路径 `~/.workbuddy/wjx-api-test/` 作为兼容回退保留）；`WJX_CONFIG` 显式指定优先于一切默认 |

## 二、配置与路径解析规则（api-test）

按优先级（高→低）：

1. 命令行显式参数（`--config` / `--personal`）；
2. 环境变量（`WJX_CONFIG` / `WJX_UI_BASELINE`）；
3. 用户配置目录默认：`~/.liheng/waa/wjx-api-test/`（宿主无关新默认）；
4. 兼容回退：`~/.workbuddy/wjx-api-test/`（仅当该文件已存在时生效，老用户零迁移）；
5. skill 内 `assets/*.example.json` 占位模板（仅格式样例，运行时主动跳过）。

任何一步都**不读取宿主安装目录下与包无关的既有配置**（V15）；无任何配置时可跑零配置路径（文档审查、`--plan-only`/`--dry-run`），需要真实环境时按契约 8 明确披露而非伪造。

## 三、运行依赖清单

| 依赖 | 范围 | 说明 |
|---|---|---|
| Python ≥ 3.9 | 主体与 api-test | 标准库可跑零配置路径 |
| Python ≥ 3.10 | figma-ui-parity | 按 SKILL.md 各自声明 |
| `pyyaml` / `grpcio` | api-test 按需 | `skills/api-test/requirements.txt` |
| Node.js + `playwright-core` | figma-ui-parity 探针（可选） | 候选链加载：全局 / cwd node_modules / `PLAYWRIGHT_CORE_PATH` |
| 浏览器工具 | 宿主提供 | 包不内置；缺浏览器时按降级链执行并披露 |
| 宿主权限 | 读写工作目录、执行包内脚本 | 只读安装目录可运行（产物不入安装目录） |

## 四、环境适配验证矩阵

| 验证项 | 状态 |
|---|---|
| Windows / macOS / Linux 三平台 | Windows 实测（本仓库全量测试）；macOS/Linux 未实测 |
| 中文 / 空格 / 长目录路径 | **未实测**——本仓库全量测试路径（`C:\Users\<用户名>\.workbuddy\...`）不含中文与空格，此行不构成覆盖证据；仅代码层面无路径硬编码 |
| 只读安装目录运行 | 代码与文档契约已满足（产物与配置均落安装目录外）；真机只读挂载未实测 |
| 安装目录迁移后运行 | 脚本定位全部基于自身位置（无 cwd 假设、无绝对路径）；迁移实测未执行 |

## 五、宿主 MCP / 工具配置的宿主适配原则

figma-ui-parity 的 Figma token、MCP 工具等宿主侧配置，一律表述为"宿主的 MCP 配置机制"，WorkBuddy 具体路径（`~/.workbuddy/mcp.json`）仅作为该宿主的实例注记保留；本包代码不读取任何宿主专有配置路径。

## 六、守卫

- `tests/test_portability.py`：默认路径行为（含兼容回退）、SKILL.md 无裸 cwd 相对命令、本文件契约锚点存在。
- `tests/test_package_integrity.py`：分发包离库独立验证（V11）。

## 七、Hermes 宿主接入实录（2026-12-16 实测，Hermes CN Desktop 0.21.0-cn.27 / Windows）

> 本节是 B 类宿主的首份实测记录，只登记实际发生的结果，未实测项显式标注。

### 7.1 实测结论（2026-12-16 五 skill 期历史记录；当前为 4 skill）

| 环节（README 八环节） | 结果 | 证据 |
|---|---|---|
| 安装（B 类适配包平铺） | ✅ | 生成器产物 5 skill 目录平铺至 `<HERMES_HOME>/skills/`，共享层 `scripts/ references/ agents/ config/` 平铺至 `<HERMES_HOME>/` 根 |
| 注册/发现 | ✅ | `skills list` 5/5 enabled（waa-core、requirement-review、case-generator、api-test、figma-ui-parity） |
| 调用（脚本实跑） | ✅ | `python <HERMES_HOME>/skills/case-generator/scripts/render_json.py --cases <HERMES_HOME>/skills/case-generator/tests/fixtures/cases-sample-12.json --out <临时目录>/render.json`（`--out` 必选）→ `summary.testcases = 12`；waa-core 经 `scripts/phase_gate.py scan-collection` 同样从新位置实跑通过 |
| 启动（自然语言命中 waa-core 三阶段） | **未实测** | 需真实会话验证，当前一律不推定 |
| 更新 / 卸载 | **未实测** | 未执行 |

> **2026-12-18 后续裁定**：`waa-core`（完整专家入口 skill）已删除——其内容与 `agents/web-acceptance-assurance.md` 主控重合，且缺会话二分等完整主控要素（会话二分 R1′/R2′ 本就在 agents 主文件 §十）。重部署时为 **4 skill**；本节保留 2026-12-16 五 skill 期实测事实作为历史记录，相关守卫（`test_waa_core_contract.py`）与判路样本（`route-prompts-core.json`）随 skill 一并移除。

### 7.2 A 类（原生 `plugins install`）实测受阻——内容扫描，非网络问题

- `plugins install <本地路径>`：该命令只接受 Git URL / `owner/repo`，本地目录路径被拒。
- `plugins install <GitHub URL>`（代理通畅、clone 成功后）：被宿主**插件安全扫描**拦截——verdict `DANGEROUS`（358 项命中），`--force` 不能覆盖。命中内容均为本包作为攻击测试工具的正常产物：`security_payloads.json` 的路径穿越载荷（测试夹具）、`smoke_runner.py` 中用于*检测* `eval/exec` 的词表、`bench/` 本地 `127.0.0.1` 端点。
- **启示**：任何对分发内容做危险内容扫描的 A 类宿主，都会对本包产生同类误判。A 类落地的前提是宿主提供信任名单/扫描豁免机制，或包内容形态调整——两者都属宿主侧上游问题。

### 7.3 根因：v1 manifest 协议不含 skills，Hermes skills 发现是目录约定

- 官方 Agent Plugins v1 schema（`plugin.schema.json`）顶层字段封闭集合：`$schema/name/version/description/author/homepage/repository/license/keywords/extensions`——**没有 skills 字段**。根 `plugin.json` 里的 skills 声明只有 `extensions["com.liheng.workbuddy"]` 一份，属 WorkBuddy 专有扩展，Hermes 无对应读取器。
- Hermes 技能系统的发现来源是固定的目录根集合（受信任项目目录、`<HERMES_HOME>/skills`、`skills.external_dirs` 配置），外加插件技能元数据通道；`plugins/<slug>/` 不在扫描根内。
- 插件技能通道只有一条：原生 `plugin.yaml` 插件在 `register(ctx)` 里显式 `ctx.register_skill(name, path)`（命名空间 `plugin:skill`）。v1 包是纯数据包、无 Python 注册代码，物理上走不了这条通道。
- 实证闭环：完整包（含 skills/）放入 `<HERMES_HOME>/plugins/<slug>/`，`plugins doctor` 通过（`registrations: 0 tool(s), 0 hook(s)`）、`plugins capabilities` 为空、`skills list` 零命中——Hermes 对 v1 包只做 manifest 层注册，包内 skills/ 不会进入对话技能系统。

### 7.4 对本包的落地口径

- **B 类适配包是 Hermes 的完整注册方式**（`build/hermes_skills.py` 产物：四 skill 平铺 + 共享层 + `identity/plugin.json` 壳）。identity 壳仅含 manifest、可被 `plugins enable` 成功启用（插件列表显示版本），但不携带任何 skills/工具——**两层缺一不可，验收 = `plugins list` enabled 且 `skills list` 4/4 enabled**。
- 升级链路：源仓更新 → 重新生成适配包（`--out` 用全新临时目录，生成器会清空输出）→ 重新平铺 → 按 7.1 验收。目标侧平铺时不覆盖既有无关文件。
- 共享层（`scripts/`、`references/`、`agents/`、`config/`）平铺至 `<HERMES_HOME>/` 根是适配包形态（SKILL.md 相对引用 `../../scripts/...` 依赖该布局），这是 B 类"独立 Skill 兼容包"定义的实例，不改变本文件"安装目录只读"的契约语义。
- 技能列表在宿主会话启动时固定：安装/更新后须**新开会话**才可见；会话中途只可直读包文件使用。
