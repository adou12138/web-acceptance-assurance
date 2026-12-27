# LH-RESULT-08 施工执行报告（2026-12-27）

按《LH-RESULT-08-EXEC-20261227.md》W0–W6 完成。基线 HEAD `bb29381`（v2.13.0），版本号未改，未提交、未推送。根目录异常命名文件（`0`、`200%`、`H`、`duration_ms`、`与` 及中文长名文件）按施工单要求未删除、未整理、未入包。

## 1. 修改文件与职责

| 文件 | 职责 |
|---|---|
| `scripts/result_check.py`（新增） | 正常业务产物核对器：`capabilities` / `check` 子命令；`read_artifact → locate → compare → summarize` 四层独立函数；`check_result(spec, root)` 纯调用入口；输出 `schema=result-check/1`；退出码 0=完成判定 / 2=调用错误 / 3=无法完成核验；只读，不写台账、不调 `finish` |
| `tests/test_result_check.py`（新增） | 33 项测试：格式能力、A–I 反例、台账映射契约（H）、知识决策回放（I/W4） |
| `agents/web-acceptance-assurance.md` | 第 12 条追加短触发语：交付承诺先确认用户最终拿到的对象，操作成功不替代结果核验 |
| `references/autonomous-testing.md` | 新增「业务交付结果核验」条目：预期来源纪律（不得反向生成预期）、六态分账、closed_loop 登记边界 |
| `references/runbook-gates.md` §3 | 新增「业务交付产物核对」映射细则：begin→核对→finish 适配、`matched/mismatch`→`check/actual/matched/evidence_verified`、未判定不转真假断言、收尾四层披露 |
| `references/output-templates.md` §5 | 新增「业务交付产物核验披露」：操作成功/产物取得/目标字段核验/用户需求满足四层分开写，不替换现有分母 |
| `README.md` | scripts 清单登记 `result_check.py`，三处计数 66→67（守卫测试机械核对） |

未新增门禁、评分体系、第二套台账或必填表。`execution_ledger.py`、`delivery_reconcile.py`、`closed_loop.py`、`kb_query.py`、`business_knowledge.py` 零改动（W0 已核实其现有契约并直接复用）。

## 2. 各格式真实可用范围（本地实测）

| 格式 | 状态 | 已实测 | 明确边界 |
|---|---|---|---|
| CSV | 可用 | 列序无关、前导零不规范化、空值/0/文本分账、缺行确定性 mismatch | 仅 UTF-8/UTF-8-sig |
| XLSX | 可用 | 命名工作表、非首行表头（header_row）、字符串/数值、公式缓存值+披露 | 日期为存储值原样返回不转换；合并单元格只有左上角持值；标准库 OOXML 子集（未用 openpyxl） |
| DOCX | 可用 | 表格键定位（不从第一段取代）、跨文本段拆分字段拼接、锚点段落取值 | 页眉/页脚/文本框/嵌入对象不支持（按未核验披露） |
| PPTX | 可用 | 标题占位符（type=title/ctrTitle）判定；普通文本框明确不充当标题 | 备注页/母版不支持 |
| PDF | 不可用 | — | 无文本层读取库且不装全局依赖；归 unreadable，不判产品失败 |
| doc/xls/ppt/未知 | unsupported | — | 无转换器；归 unreadable |

防失控：文件大小、解压总量、单元格/行/段落/页数限额；超限标记 `partial`，受影响检查判 unavailable（读取不完整不得判「确定不存在」）。

## 3. 三个代表样本实跑结果（构建包隔离副本，无源码导入路径）

| 样本 | 退出码 | 状态 | 汇总 |
|---|---|---|---|
| 正确件（CSV 金额=100，依据含 R-1） | 0 | matched | suggest=pass |
| 位置/内容错误件（金额=999） | 0 | mismatch（actual=999） | suggest=fail |
| 证据不足件（依据文件缺失/对象键不在依据中） | 3 | no_basis（「依据不足：…」） | 全部 unresolved |

## 4. 同一 TC 的台账对账（W5-H）

复用 `examples/cases-example.json`（case_data schema 1.0），TC-NAME-001 设计两条断言（名称/份数），`result_check` 输出映射为 `check/actual/matched:boolean/evidence_verified:true`：

- 多字段分别记断言，一次 FINISH：名称不符→`FAIL`（cause=product，bug_ids 必填），份数相符不抹去失败。通过。
- 必需项未核（产物缺列→ambiguous）时试图只带一条断言 `PASS`：被 `_assemble_finish` 拒绝（结果断言必须覆盖全部设计检查且全部 matched）。通过——未判定项无法借道变 PASS。
- `result_check` 自身不调用 finish；归属防冒用（`expected_sha256` 不符→`artifact_identity` mismatch）与系统重命名（`report (1).csv`→unavailable 需人工确认，不判业务失败）均有测试锁定。

## 5. 真实知识如何改变动作（W4，离线回放，可复跑）

- **帮助 480（Word 自定义模板）**：`kb_query.py read --source wjx_help --id 480` 实查确认答题结果位置由模板指定、评分值与普通回答不同域。回放测试（`KnowledgeReplayTests.test_help_480_...`）证明：把第一段当答案来源会取到评分展示域（mismatch），按「先取模板/题序/业务标识/值类型」用表格键定位才 matched；两域分开核对不混用。
- **M08_R084（占比一致性，resolve 实测 partial 且引用 unresolved）**：回放测试证明——预期只来自未解析规则而无独立口径依据（分母/筛选/时间/舍入未约定）时，核对结果为 `no_basis` 进 `unresolved`，不进 `mismatches`，不生成正式相等断言、不判产品缺陷。
- **降级**：知识库不可用时 `result_check` 不依赖知识，按原文承诺与产物直接核对（`KnowledgeDegradationTests`）。
- **`import-defects` 预览未执行**：共享引擎位于 R 之外的盘符，调用被执行环境沙箱策略拦截；按提示未重试。此项如实披露为未验证；机制层面（默认预览、须 confirmed=true+来源、--apply 才写入）已从源码核实，未传 --apply、未写正式经验库。

## 6. 构建与回归结果

- `py -3.13 -B build/package.py --out <临时目录> --verify`：873 文件，隔离副本完整性通过；包内无私有根路径/真实样本/垃圾文件（grep 命中的 5 处 `qa-req2testcase-generator` 为仓库既有守卫文案，非路径泄漏）；docs/、bench/、根目录垃圾文件均未入包。临时包已删除。
- 定向：`tests/test_result_check.py + test_closed_loop_stages.py + test_kb_query.py` = 98 passed。
- 全量根测试：2161 passed / 3 skipped / 1 failed（`test_reference_links` 因 README 未登记新脚本，修复后 11 passed）/ 494 subtests。台账与交付对账回归（ledger/ledger_batch/delivery_reconcile/delivery_bundle/closed_loop）= 178 passed / 12 subtests。
- `git diff --check` 干净；`generate_manifests.py --check` 一致；`plugin.json` 与 HEAD 内容一致（版本仍 2.13.0）。
- 跳过项均为既有环境依赖（chromium_headless_shell、WAA_BACKUP_DIR、真实 KB_PATH 4 项、openpyxl）。

## 7. 未验证与边界（不得虚报）

1. **真实业务产物未核对**：全部验收为合成业务数据回放（已按 W5 分账：合成回归只证明确定性行为）。历史 20 项未复现（无原件），未把历史描述标 confirmed，未承诺任何召回率。
2. **真实站点/真实导出**：未操作任何真实站点、未读取真实导出原件；真实业务写入/生成/清理仍按原授权约束，获授权后须单列现场验证。
3. **PDF 文本层**：本机无读取库，能力为 unavailable；若用户提供文本层或授权安装解析依赖，需另行实测。
4. **共享引擎 `import-defects` 预览**：被沙箱拦截未执行（见第 5 节）。
5. **宿主真实接线**：主控触发语与 runbook 映射为提示词/规范改动，真实宿主会话是否按四层披露收尾，须部署端实测。
6. XLSX 日期/合并格、DOCX 页眉文本框等格式边界按第 2 节披露，未做更深的解析覆盖。

## 8. 事后审核补充（同日第二轮，畸形输入退出码契约修复）

施工完成后对 `result_check.py` 做对抗性审核（构造畸形 XLSX/CSV/DOCX 探测退出码契约），发现并修复一处契约破坏：

- **问题**：压缩包内 XML 截断/损坏时，`ET.ParseError` 未捕获 → 裸 traceback、退出码 1，违反「退出码只允许 0/2/3」契约；调用方无法解析业务结果。另发现 `read_xlsx` 行缺 `r` 属性时行键为 `None` 混入 grid：与有 `r` 的行共存会触发 `sorted({0, None})` TypeError（同类退出码 1），全部缺 `r` 时多行数据合并丢失。
- **方案择优**：A 仅 CLI 顶层兜底（丢归因、库调用者拿不到异常）／B 仅逐点修复（穷举不了畸形变体）／**C 分层防御（选定）**——按 ECMA-376 语义修复行号缺省（`r` 缺省=前行+1，首行缺则按位置 0）、解析错误归类 `unreadable`（`_parse_xml`/`_zip_read` fail-closed）、CLI 顶层安全网（未预期异常→exit 3 不泄漏 traceback）、`--out` 写盘失败→exit 2、CSV/依据读取的编码与 csv.Error 收口。
- **验证**：新增 `MalformedInputTests` 6 项（缺 `r` 行语义×3、截断 XLSX/DOCX XML、GBK 编码 CSV）；`test_result_check.py` 39 passed；全量根测试 2168 passed / 3 skipped / 496 subtests；打包 verify 通过；畸形探测复跑确认 exit=3 + `unreadable` + 精确原因，无 traceback。
