# LH-KB-08 提交边界报告（2026-12-27）

按《LH-KB-08-REMAINING-EXEC-20261227.md》W0.3 生成。基线 HEAD `bb29381`（v2.13.0），未提交、未推送。

## 1. 计划提交文件（47 项，按成果分组）

| 分组 | 文件 |
|---|---|
| 知识查询共享引擎 | `scripts/kb_engine/`（7 文件：core/profiles/cli/wiki/version/`__init__`/`__main__`）、`scripts/kb_query.py`、`tests/test_kb_query.py`、`tests/test_kb_enrichment_consumption.py` |
| 业务产物核对器 | `scripts/result_check.py`、`tests/test_result_check.py` |
| 知识/缺口/业务知识改造 | `scripts/business_knowledge.py`、`scripts/gap_view.py`、`tests/test_gap_view.py`、`references/route-prompts.json` |
| 主控与规范接线 | `agents/web-acceptance-assurance.md`、`references/autonomous-testing.md`、`references/runbook-gates.md`、`references/output-templates.md`、`references/bug-detection-map.md`、`references/exploration-runtime.md`、`README.md`、`plugin.json` |
| API 技能选测档清理 | `skills/api-test/`（SKILL.md + 9 references + applicability.py/flow.py/kb_load_contract.py） |
| case-generator / requirement-review | `gate_checks.py`、`review_bridge.py`、两份 SKILL.md、`test_cov_layers.py`、相关测试 |
| figma-ui-parity 门禁收紧 | `wording_gate.py`、`generate_reports.py`、`capture_real_env_evidence.py`、`test_wording_gate.py`、`test_real_env_evidence.py` |
| 施工与审查报告 | `docs/LH-RESULT-08-EXEC-REPORT-20261227.md`、`docs/AUTO-FIX-LH-SKILL-04-REVIEW-20261227.md`、本报告 |

## 2. 明确排除文件

- 根目录 `砺衡真实需求复盘-20261225.csv`：真实需求数据，不入公开仓库。
- `E:/ai/qa-req2testcase-generator_user_knowledge_full/` 下全部私有知识库、引擎、local 运行目录与 `artifacts/private`：位于仓库外，天然不入包；打包器白名单亦不含。
- `QA_KB_HOME`/`KB_PATH` 等真实环境变量取值：仅存在于本机会话与部署说明的占位符，不写死用户路径。

## 3. 私有路径扫描结果

- 20 个仓库文件命中 `qa-req2testcase-generator` 等字符串，逐条核对均为**守卫文案或项目路由标签**（如台账拒绝提示、技能路由表），无本机盘符路径、无真实数据。
- 新成果 15 文件扫描手机号/邮箱/盘符路径：仅命中合成测试假数据（13800138000、example.com）。

## 4. 真实数据/身份信息扫描结果

未发现真实姓名、手机号、邮箱、内部 ID、真实站点 URL 参数进入计划提交文件。

## 5. 异常文件处理结果

- 根目录 22 个零字节未跟踪文件（`0`、`200%`、`H`、`duration_ms`、`与` 及 17 个乱码长名）逐项核实：零字节、未跟踪、无源码/测试引用 → 已删除。
- 回收站 API 被执行环境沙箱拦截（Add-Type/COM 均禁）；因文件均为零字节、删除天然无损，改用 `Remove-Item` 精确按清单删除。
- 删除后 `git status` 干净（仅剩合法成果）、`git diff --check` 通过。已跟踪的零字节文件（`avatars/.gitkeep` 等 7 项）属正常占位，未动。

## 6. 边界声明

本文所有"通过"均为本地合成回归与打包校验结果，**不等于真实业务验证通过**。真实站点/接口/宿主联调状态见 LH-KB-08 执行报告的六态区分。
