# build/ — 构建流水线（可执行，进仓库）

本目录是"装得上"的全部机制：**一份合规范的根 manifest + 一条可重复且离库可验的构建流水线**。三个脚本均为纯标准库，无第三方依赖。

## 权威源与派生物（P3：确定性单源生成）

| 文件 | 角色 |
|---|---|
| `../plugin.json` | **权威源**：Agent Plugins 标准清单（必填仅 `$schema`＋`name`）；WorkBuddy 专有数据存于 `extensions["com.liheng.workbuddy"]` |
| `../.codebuddy-plugin/plugin.json` | **派生物**：WorkBuddy 兼容清单，由 `generate_manifests.py` 从权威源生成，**禁止手工编辑** |

映射规则按老清单现状定死：`skills` 是 `./` 开头的目录路径数组、`plugin` 是字符串；生成器有形态断言，误写名称数组/对象会被拒绝。

## 命令

```bash
# 双清单一致性守卫（守卫测试 tests/test_manifest_guard.py 与 CI 机械执行）
python build/generate_manifests.py --check

# 根 manifest 最小结构校验（离线机械下限）
python build/validate_manifest.py

# 构建分发包（白名单 + SHA256SUMS.txt）
python build/package.py --out dist/waa-2.8.0

# 构建并做离库独立验证（复制到独立临时目录，复核完整性并实际执行包内关键脚本）
python build/package.py --out dist/waa-2.8.0 --verify
```

## Schema 校验工具链（固定版本）

离线环境下 `validate_manifest.py` 提供封闭集合级校验（`$schema` canonical 逐字符、顶层字段封闭集合、extensions 形态）。若需官方 JSON Schema 全量校验，使用固定版本的 ajv（**版本写死，不得漂移**）：

```bash
npm install --global ajv-cli@5.0.0   # ajv-cli 5.x 对应 ajv 8.x
ajv validate -s plugin.schema.json -d ../plugin.json --strict=false
```

官方 schema 文件从 `https://agent-plugins.org/schemas/1.0.0/plugin.schema.json` 下载为本地副本后传给 `--schema-file` 亦可（`validate_manifest.py` 内置极简子集校验，不联网）。

## 发布包白名单

- **入包**：`plugin.json`、`README.md`、`.codebuddy-plugin/`、`agents/`、`skills/`（4 个单项 skill）、`scripts/`（内核留包根，含 `probes/`）、`references/`（协议层全量）
- **不入包（开发态专有）**：`tests/`、`bench/`、`docs/`、`reports/`、`examples/`、`parity-test/`、`avatars/`、`debug.log`、各类缓存目录

解压后目录结构与仓库一致（白名单子集），`scripts/` 以包根为基准定位（`parents[N]` 类稳定路径原样保留）；`blind_eval.py` 等评测脚本属开发态评测协议，随 `scripts/` 入包但仅服务评测基线，不影响运行。

## 运行时依赖清单（以实测为准，详见 `references/portability.md`）

- Python ≥ 3.9（api-test）/ ≥ 3.10（figma-ui-parity），标准库可跑零配置路径；
- `pyyaml`、`grpcio` 按需安装（见 `skills/api-test/requirements.txt`）；
- Node.js + `playwright-core` 可选（figma-ui-parity 页面提取探针）；
- 浏览器工具（MCP/CLI）由宿主提供，包不内置；
- 用户配置经 `WJX_CONFIG` 显式指定或默认用户配置目录（`~/.liheng/waa/`），不依赖宿主安装目录。