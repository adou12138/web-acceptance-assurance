# LH-KB-08 剩余事项执行报告（2026-12-27）

按《LH-KB-08-REMAINING-EXEC-20261227.md》W0–W6 执行完毕。基线 HEAD `bb29381`（v2.13.0），未提交、未推送。

## 状态六分账

| 状态 | 事项 |
|---|---|
| 已本地验证 | W0 异常文件清理、W1 共享引擎配置与四命令、W2.1 消费链路、W5.1 安装 dry-run 预检、W6 全量回归与打包 |
| 已用真实 KB 验证 | `related --object 问卷 --action 复制`（8 候选）、`search --include-enrichment`（8 条透传）、`capabilities`、`resolve`、无库不隐式查询 |
| 已在真实宿主联调 | **未完成**（阻塞，见下） |
| 已在真实网站/接口验证 | **未执行**（无用户授权，未发任何请求） |
| 仅代码存在但未运行 | W4 缺陷导入流程（源码核实，无真实缺陷源保持空）、W5.2 Linux/macOS 分支 |
| 外部条件阻塞 | 真实宿主源码、真实部署机、Linux/macOS 环境、真实站点授权 |

## 1. W0 现场保护与异常文件清理

- 四件套审查输出存项目外：`C:/Users/91336/AppData/Local/Temp/lh-kb08-w0/git-review.txt`。
- 根目录 22 个零字节未跟踪文件（`0`/`200%`/`H`/`duration_ms`/`与`/17 个乱码长名）逐项核实：零字节、未跟踪、无源码与测试引用（内容词命中均为 run_cost 列名等正当用途）→ 已删除。
- 回收站 API 被执行环境沙箱拦截（Add-Type/COM 均禁）；零字节删除天然无损，改用 `Remove-Item` 精确按清单删除。已跟踪零字节占位文件（`avatars/.gitkeep` 等 7 项）未动。
- 删除后 `git status` 仅剩合法成果（15 个未跟踪 + 47 项修改），`git diff --check` 干净。
- 提交边界报告：`docs/LH-KB-08-COMMIT-BOUNDARY-20261227.md`（计划提交/排除/私有路径扫描/真实数据扫描/异常处置五节）。

## 2. W1 正式 H 确认与运行时验证

**正式 H 选择依据**（`qa-knowledge-local` 下不按目录名猜）：
- 证据：`qa-knowledge-local/evidence/round2_acceptance.json` 明确记录 H = `离线 验收环境\C2 主流程-86b11f\安装 根H`（最终 C2 主流程验收，2026-12-27 15:43 最新一轮）。
- 引擎版本 1.0.0；活动代次 `gen-dfba896733b86f0096a9`（wjx-local）；`manage.py verify` 实跑 rc=0（461 条结构化记录、5612 源、errors=[]）。

**运行时验证**（会话级 `QA_KB_HOME`=<上述 H>，`KB_PATH`=真实 K 只读）：
- `related --object 问卷 --action 复制`：status=ok，8 条候选，全部 `confirmed=false`/`verified_on_site=false`，`source_refs`/`source_states` 全有；反例 4 条、正常对照 4 条；含 M01_R180（`s1-r180-vs-raw-title`）与 M01_R186（`s1-m186-cross-account-receive`）。
- `search --query 复制问卷 --include-enrichment --limit 10`：10 条命中 + 顶层 enrichment 8 条透传，`filtered_hold_or_excluded_count=2`（hold/excluded 被滤出正向候选，候选内零泄漏）。
- 代次一致性：related / search enrichment / capabilities / resolve 四入口均为 `gen-dfba896733b86f0096a9`，`dataset_bound=true`。
- 无 `--kb`、无 `KB_PATH`：`related` 返回结构化 `unavailable` +「禁止隐式查其它库」，不隐式读库。
- 施工单 W1.2 中的 `related --query` 形式与实际 CLI 契约不符（实际要求 `--object`），按实际契约执行并记录。

## 3. W2 宿主消费联调

**W2.1 链路核对（代码级，全部通过）**：
1. 主控仅在判断缺依据/质疑历史设计/挖跨模块隐含关系/追查异常时触发 `related`（主提示词第 76 条），非每轮强制。
2. `product_knowledge_from_related` 把 related 输出映射进 `discover_relations` 输入（product_knowledge/historical_defects 分流），进入 facts 链。
3. 护栏按 `guardrail_constraints`/`assertion_blocked_by_guardrail` 阻断命中断言、不污染无关行（`test_guardrail_blocks_matching_assertion_without_polluting_unrelated` 锁定），不阻止其余验证。
4. 反例/正常对照构造可证伪假设（`test_counterexample_kind_is_falsifier_not_positive_rule`；决策实证文档 M01_R180 分支 A/B）。
5. 知识只改测试动作/依据，不直接改 PASS/FAIL（autonomous-testing §96 ①④）。
6. 未确认候选一律 `confirmed=false` 进候选，不进正式判据。
7. 现场异常写入 `observed_states` 再跑一轮 `relations-from-kb`（business_knowledge.py:479-489；验收记录 `observed_states_loop`：2 关系、0 重复 KB 行）。
8. 同一 TC 不另建 EXP（runbook-gates §122）。

**W2.2 真实宿主联调：阻塞。** 本机不存在外部"需求转测试用例"宿主项目真实源码（`E:/ai/` 下仅知识库/引擎目录；引擎自带 `examples/second_project/client.py` 按施工单明确禁止代替）。已完成的替代证据：验收记录 round2_acceptance.json 的 C2 主流程 + 消费者联测（A3）+ 决策改变实证文档（M01_R180/R186 改测与排除实例）。不能声称"已在真实宿主联调"。

## 4. W3 真实网站/接口 — 未授权，未执行

无用户明确授权，未发送任何请求、未创建/修改任何业务数据。W3.1 问卷复制七步场景与 W3.2 接口最小场景仅保持方案原文待授权后执行。结果未知不盲重放、页面提示成功不等于持久化成功等纪律已在 runbook 在位。

## 5. W4 真实缺陷经验 — 保持空

本机无可合法导入的真实历史缺陷源。`import-defects` 导入流程源码核实（默认预览、须 confirmed=true+来源、显式 `--apply` 才写入、幂等），未执行、未用合成数据伪装实际经验。

## 6. W5 部署边界

- W5.1 本地预检：从含 `PACKAGE_MANIFEST.json` 的引擎包（解压 引擎 1.0.0）对全新临时目标 `install --dry-run` 实跑 ok=true/applied=false（目标/kb/dataset/project 计划清晰，K 只读）；正式 H `manage.py verify` 通过。**真实部署机未接触，安装/升级/回滚未实测。**
- W5.2 Linux/macOS：本机 Windows+Python3.13 单平台，未实跑，按施工单标**未验证**，不宣称跨平台通过。

## 7. W6 最终审查

- `pytest tests`：**2173 passed / 3 skipped / 496 subtests**（与施工单基线一致）。
- `build/package.py --out <仓库外临时目录> --verify`：通过；打包产物 grep `qa-knowledge-local`/`离线 验收环境`/`安装 根H` 零命中。
- `plugin.json` 与 `.codebuddy-plugin/plugin.json` 版本一致（2.13.0）。
- `QA_KB_HOME` 在仓库内仅出现为环境变量读取代码与占位说明，无写死本机路径。
- 文档措辞：全程"候选回放/离线回放/待授权"，无线上检出宣称；知识命中数仅作事实陈述，不当质量收益。
- 私有隔离：真实 K 未修改（全程只读）；`qa-knowledge-local/artifacts/private` 在仓库外未入 Git；本机路径不入公开产出。

## 8. 提交切分建议（供审查，未执行）

1. **提交 A（砺衡公开包）**：47 项修改 + 15 个未跟踪成果（kb_engine 共享引擎、kb_query、result_check、接线与测试）——见 `docs/LH-KB-08-COMMIT-BOUNDARY-20261227.md` 第 1 节。
2. **排除**：根目录 `砺衡真实需求复盘-20261225.csv`（真实需求）、qa-knowledge-* 全部（仓库外）。
3. 知识库私有改动（qa-knowledge-local 侧）与砺衡公开包分开提交，前者不入公开仓库。

## 9. 未完成事项清单

| # | 事项 | 阻塞原因 |
|---|---|---|
| 1 | 真实部署机安装/升级/回滚 | 无真实目标机 |
| 2 | 真实宿主项目源码联调 | 源码不在本机 |
| 3 | 真实网站/接口业务测试 | 无用户授权 |
| 4 | 真实历史缺陷源导入 | 无合法缺陷源 |
| 5 | Linux/macOS 文件锁与安装行为 | 无对应环境 |
| 6 | `related --query` 参数形式 | 施工单笔误，实际契约为 `--object`（已按实际执行） |
