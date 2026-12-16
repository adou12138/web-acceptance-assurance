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