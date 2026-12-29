# 砺衡 漏测驱动的转译一致性能力演进交付报告（v2.13.1-dev · LH-ENC-01）

- 日期：2026-12-29
- 基线：HEAD `76120d1`（F1/F2 对象核验缺陷整改），plugin version 2.13.1-dev
- 任务来源：TAPD 1037999「反射型 XSS 整改」三阶段复测（2026-12-28）后，用户提交约 18 条漏测反馈，要求"使用漏测问题对砺衡进行持续演进"
- 配套数据：`docs/samples/20261229/`（UTF-8-sig CSV：X18漏测反馈追溯表 / 修改文件清单）
- 原始复测证据：`<工作区>/xss-reflect-1037999-20261224/retest-20261228/`（复测报告、six-issues/dev-feedback/requirement-conformance 三份结构化证据、导出原件、截图）

**结论口径**：相关机械能力已实施并通过本地回放与全量防退化回归；**真实漏测率下降未经独立盲测或新需求对照证明**，不得表述为"漏测已消除"。18 条已知样本回放为脱敏合成夹具（观测值形态取自本轮实测中真实出现过的转译层，转译形态用标准库生成），不代表对真实网站的再次实测。

## 一、漏测的共同模式与原有能力断点

复测技术结论恒为**不通过（NEW-01 + BUG-008 + BUG-011）**；入口过滤（含一、二次解码副本检查、`%25250a` 返 404）实测通过，但用户的 18 条漏测**全部发生在出口**：

| 出口 | 实测/反馈形态 | 历史用例停在哪一层 |
|---|---|---|
| 页面展示 | 原文（正确） | ✔ 已验 |
| 前端控件（下拉/选择器） | `&lt;` 一次转译或裂图（224738 报告列表、`selectpick.js`） | 只验"能选" |
| Excel 单元格 | `&amp;lt;` 二次转义（225594） | 只验"能导出" |
| 压缩包内文件夹名 | `%3C` / 转译 | 只验"能下载"，未解压 |
| 联系人发送 / 外发 | 乱码 | 只验"发送成功"回执 |
| 提示语（自定义链接前置提示、224739） | 本轮实测按原文通过；同类未逐一验 | 只验"弹框出现" |
| 导出 docx / csv / 单 PDF | 未导出 | 未测 |
| 文件命名规则展开 | 未触发真实导出 | 未测 |
| API / 自动化查询 | 未用含特殊字符数据核对 | 未测 |
| 模板库 / 样本服务 / 自动翻译 / 配额与量表下拉 / 自定义查询与答卷筛选 / 多用户名称 | 未测 | 未测 |

原有能力（2.13.1-dev 基线）有 `field_contract.py`（跨载体**结构**核对：列/行/键）与 `result_check.py`（产物**字段**核对），但对"同一文本在不同载体被转译到哪一层"没有机械比对；`probe-playbook` P13/P19 只给了"打特殊字符"和"四处取值比对"的方向，没有载体清单纪律。断点：**没有东西阻止"没测的载体"从清单上消失**。

## 二、本次新增

| 能力 | 落点 | 核心不变量 |
|---|---|---|
| 载体清单纪律 | `scripts/text_transport.py plan` | 按原文实际出现的字符类别（尖括号/安培/引号/斜杠/百分号/花括号…）列出必测载体类别与理由；每个类别至少一条观测，取不到也登记 `null` |
| 转译层识别 | `scripts/text_transport.py profile` | 以**逆变换能否还原原文**判定 13 层（原文/实体一次/二次/URL/全角/首尾空白裁剪（trimmed）/JSON 转义（json_escaped）/截断/剥离/乱码/空值/未观测/归不了类），列出丢失片段；`allowed_transforms` 由需求声明，超出才 `within_allowed=false` |
| 分叉与沉默面 | `scripts/text_transport.py compare` | 载体两两比对出 `forks`；`silent_carriers`（根本没登记）与 `not_observed_kinds`（登记了但取不到）分账；`other/other` 记 `both_unclassified` 不互证一致 |
| 探针模板 | `probe-playbook.md` P42 + `strings.json` 三组载荷 + `registry.py` P-41 | 入口拦截通过不改变 P42 必须执行；独立通道=解压读原始 XML/抓原始报文/无特殊字符基线对照 |
| 主链接入 | `references/text-transport-checks.md` 单一索引；agents md 读取契约/第 13 条能力/判路表 R19/第十一节门禁；discovery-capabilities 三点六；execution-evidence 第 ⑥ 条；methodology | 与 Agent 类"按需"能力不同：**输入含特殊字符时本能力为必选**，声称覆盖却拿不出 plan/profile/compare 产物 → 压"待核实" |

脚本 stdlib、无业务词硬编码（测试 `test_no_domain_hardcoding` 锁定）、产物 `text-transport/1` 不含 verdict/severity。

## 三、18 条漏测反馈追溯

逐条见 `docs/samples/20261229/X18漏测反馈追溯表.csv`（11 列：ID/摘要/载体/历史形态/历史证据/历史断言/是否执行/正向对照/新方法/回归去向/是否需求明确承诺）。要点：

- 全部 18 条经 `tests/test_history_1037999_xss_replay.py` 以真实 CLI 入口消费（24 项断言）；
- X11/X15 含**合法对照**：导出表格一次实体转义在允许清单内只披露；名称字段若需求声明仅允许字母数字则 `stripped` 合法——未声明时一律先记需求可疑点；
- X16 锁定 `not_observed ≠ 通过`：登记 `null` 的载体进 `not_observed_kinds`，根本没登记的进 `silent_carriers`；
- 回放中修正了脚本两处真实缺陷（乱码判定被逆变换路径吞掉；`other/other` 被误判一致）与夹具一处错误（手写实体形态漏字符——反向证明"逆变换判定"的设计选择）。

## 四、回归

| 层级 | 内容 | 结果 |
|---|---|---|
| 已知样本回放 | `test_history_1037999_xss_replay.py` | 24 passed |
| 相邻能力防退化 | `test_probe_kit` / `test_cross_business_generalization` / `test_history_1037937_f18_replay` | 114 passed（含上项） |
| 判路与链接 | `test_v147_route_and_gates` / `test_v1471_fixes`（R19 计数 19）/ `test_om_fixes` / `test_reference_links`（README 76 脚本 / 36 references） | 44 passed |
| 全量 | `unittest discover -s tests -p "test_*.py"`（本机无 pytest，140s） | **2394 ran，1 failure / 1 error / 3 skipped**；两项均与本轮无关：`test_dom_boundary_probe` 为 `import pytest` 环境性加载错误；`test_case_data.test_real_cli_chain_and_strict_gap_failure` 的 `to-yaml` 返回 2 跑的是 case-generator 脚本，本轮未触碰 `skills/case-generator/` 与该测试文件（基线既有，与 v2.13.1-dev 文档记录的环境性失败同类）。**本轮引入失败 0。** |

说明：工作树在本轮开始前已有未提交改动（figma-ui-parity 系列、`bug-detection-map.md`、`runbook-gates.md`、`plugin.json` 等），本轮未触碰这些文件。

## 五、残余风险与未验证能力

1. **真实效果未证明**：全部验证为本地合成夹具；真实 Agent 会话会不会按 `plan` 列全载体并逐条取证，未经盲测。
2. **转译层枚举有限**：13 层覆盖本轮实测与反馈形态；Base64、Unicode 转义（`\u003c`）等未单列，落入 `other` 时 `compare` 记 `both_unclassified` 需人工核对——不会误报一致，但也不会自动归层。
3. **"哪个载体才对"仍由需求决定**：`allowed_transforms` 为空时全部只披露；18 条反馈中需求均未逐载体声明输出编码，追溯表"是否需求明确承诺"列全部记为待确认——这本身是需求侧缺口。
4. **18 条清单的原文未逐字取回**：transcript 读取被宿主拒绝，本轮按压缩摘要中列出的条目（联系人发送乱码、自定义链接弹框、样本服务、自动翻译、提交后显示条件、企业模板库、质量控制配额/量表下拉、统计导出 docx/csv/单 PDF、自定义查询与查看下载答卷筛选下拉、多用户管理、批量导出文件夹命名、API 数据查询自动化等）脱敏映射；若原文有条目不在其中，按 `plan` 的载体类别补样本即可，不影响脚本与门禁。

## 六、验收对账

| 项 | 状态 | 证据 |
|---|---|---|
| 漏测逐条有追溯 | ✔ | X18 追溯表 18 行，每行有回归去向 |
| 每条经真实入口消费 | ✔ | 回放测试 24 项全走 `tt.main([...])` |
| 机械能力无业务词 | ✔ | `test_no_domain_hardcoding` |
| 合法对照与证据缺失处理 | ✔ | X11/X15 合法对照；X16 not_observed 分账 |
| 主链接入（读取契约/判路/门禁/证据/方法论/发现索引） | ✔ | 六处接线，`test_reference_links` 通过 |
| README 计数与登记 | ✔ | 76 / 36，两个新文件已登记 |
| 全量防退化 | ✔（本轮引入失败 0；2 项基线既有环境性失败见第四节） | `.tmp` 全量记录已并入第四节 |

## 七、审核后修复记录

| 项 | 修复去向 |
|---|---|
| A1 恒真断言 | 回放测试直接断言载体进入 `plan` 必测清单；临时移除 notification 必选时 `_assert_double_escaped_finding` 系列失败，恢复后通过 |
| A2 门禁悬空 | `references/self-check.md` 增加第 21 问；`references/runbook-gates.md` §5.1 追加 LH-ENC-01 三节点附加检查 |
| B1 JSON 转义误判 | `scripts/text_transport.py` 新增 `json_escaped` 判定与 `TRANSFORM_LABELS`，不再误归 `stripped` |
| B2 trim 归不了类 | `scripts/text_transport.py` 新增 `trimmed` 判定；回放测试新增 `test_json_escape_and_trim_are_classified` |
| B3 行尾漂移 | README、execution-evidence、discovery-capabilities、strings.json 恢复索引行尾后重做内容改动 |
| B4 枚举同步 | 本报告与 `references/text-transport-checks.md` 同步为 13 层并登记 `trimmed`/`json_escaped` |
