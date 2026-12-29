# 多载体特殊字符转译一致性核对（LH-ENC-01）

> 单一映射索引：本文件登记"一处输入、多处输出"的文本在特殊字符下的转译
> 核对能力的触发节点、命令、产物与消费方（v2.13.1-dev，源于 TAPD 1037999
> 反射型 XSS 整改复测后用户提交的约 18 条漏测反馈的通用化演进）。方法与
> `discovery-capabilities.md` 同纪律：**只做比对与披露，不判定业务断言**；
> 产物不含 verdict/severity，哪个载体"应该"是原文由需求/契约决定。

## 一、为什么入口过滤通过≠出口一致

反射型 XSS 整改把入口拦住之后，漏测全部发生在**出口**：同一份含 `< > & " ' / %` 的
文本，页面展示是原文、下拉选项是 `&lt;`、Excel 单元格是 `&amp;lt;`、压缩包内文件夹名
是 `%3C`、通知正文是乱码、提示语被截断、外发正文静默丢失。历史用例的共同模式是
**只验到链路某一层就停了**：验了"能导出"没解压看文件名；验了"发送成功"没在接收端
打开；验了"模板能选"没看替换结果；验了"规则能保存"没触发一次真实导出。

因此本能力的硬要求只有一条：**凡输入含特殊字符，必须按 `plan` 列出的载体清单逐条
取观测，取不到的也要登记为 `null`（not_observed），不允许"没测"从清单上消失。**

## 二、命令与产物

| 子命令 | 做什么 | 输入 | 产物 |
|---|---|---|---|
| `python scripts/text_transport.py plan --source <原文> [--risk <ATK-/REQ-ID>] --out plan.json` | 按原文里实际出现的字符类别列出**必测载体类别**与理由 | 原始输入文本 | `required_carrier_kinds` + `rationale` |
| `python scripts/text_transport.py profile --source <原文> --observed <obs.json> --out p.json` | 对每个载体识别处于哪一层转译，超出声明允许范围的标记 | `obs.json`：`{allowed_transforms?: {carrier_id 或 "*:kind": [...]}, observed: [{carrier_id, kind, value, evidence}]}` | 每载体 `transform`/`missing_segments`/`within_allowed` + `findings`（`transport_divergence`/`carrier_fork`） |
| `python scripts/text_transport.py compare --observations p.json [--expected-kinds a,b] --out c.json` | 载体两两比对出分叉；列出沉默面 | profile 产物 | `matrix`/`forks`/`silent_carriers`/`not_observed_kinds` |

转译层枚举（`transform`，13 层）：`identity` 原文 · `html_escaped` 实体一次 · `html_escaped_twice`
实体二次 · `url_encoded` URL 编码 · `fullwidth` 全角化 · `trimmed` 首尾空白裁剪 · `json_escaped` JSON 转义 · `truncated` 截断 · `stripped` 剥离 · `mojibake` 乱码 · `empty` 空值 · `other` 归不了类 · `not_observed` 未观测。

判定用**逆变换能否还原原文**而非枚举正变换（正变换有 quote 与否、全角先后等多种
变体，手写正变换本身就容易出错——本轮夹具初稿即因此错了一次）。

## 三、主链消费节点

| 执行节点 | 接入要求 | 用什么 |
|---|---|---|
| 需求分析 | 对含特殊字符的输入字段，逐字段落"按原文保存/输出编码"承诺；未声明输出编码的载体先登记需求可疑点 | 需求原文 → 契约条目（`allowed_transforms` 的来源） |
| 用例规划 | 每个含特殊字符的输入一条 P42 探针；`plan` 的 `required_carrier_kinds` 全部进观测清单；"没测"必须显式写理由 | `text_transport.py plan`、`probes/payloads/strings.json` 的 `string.transport_marker` / `string.entity_encoded` / `string.url_encoded` |
| 首批执行 | 保存带标记输入后逐载体采集 `value` 与 `evidence`；导出表格解压读原始 XML，通知/接口取原始报文，不以上层预览代替 | 浏览器 DOM、解压文件、抓包原文 |
| 动态探索 | 发现某载体与页面不一致时，用同类载体的无特殊字符基线证明差异由字符触发而非链路本身 | `compare` 的 `forks` + 基线对照 |
| 证据采集 | 每载体独立出账、独立证据引用；`not_observed` 原样保留 | `profile` 产物按 `carrier_id` 回链证据 |
| 裁决 | `findings` 是机械结果：`within_allowed=false` 才能升级候选缺陷；`within_allowed=null`（未声明）先走需求可疑点；`not_observed` 不计通过也不计失败 | `profile.findings` + `compare.silent_carriers` / `not_observed_kinds` |
| 交付前 | 沉默载体与未观测载体分两栏披露；声称覆盖该面却拿不出产物 → 按 batch 门禁压"待核实" | `compare` 产物随交付披露 |

## 四、使用要点（防误报与防掩盖）

- **允许清单由需求决定**：导出 CSV 的 HTML 实体一次通常是合法的（`allowed_transforms:
  {"*:export_table": ["identity","html_escaped"]}`），二次转义不在其列；名称字段若需求
  声明"仅允许字母数字与中文"，`stripped` 可被声明为合法——但**未声明时只披露**。
- **`not_observed` ≠ 通过 ≠ 失败**：登记了但取不到的进 `not_observed_kinds`，根本没登记
  的进 `silent_carriers`，两者交付时都必须列出。
- **`other/other` 不是一致**：两个都归不了类的载体 `compare` 记 `both_unclassified`，
  需人工核对原始值，不得互证。
- **`trimmed` 默认只披露**：观测值等于原文经首尾空白裁剪后的结果时判 `trimmed`，是否属于合法转译由需求/契约声明，默认 `within_allowed=null`。
- **`json_escaped` 默认只披露**：观测值是原文的 JSON 字符串转义形态（如 `\"`）时判 `json_escaped`，不再误归 `stripped`；是否允许由需求声明，默认 `within_allowed=null`。
- **入口拦截不改变本核对**：入口过滤（含一、二次解码检查）通过后，P42 仍必须执行；
  整改反馈里"入口已拦截"不能作为出口免测理由。
- **原文本身含实体字样**：`&lt;b&gt;` 作为输入时，出口原样输出判 `identity`，再转一次
  判 `html_escaped`——脚本按"最解形态"归一，不会自误判。

## 五、来源与回放

本能力源于 TAPD 1037999 反射型 XSS 整改复测后用户提交的约 18 条漏测反馈（X01~X18
仅作已知样本回归编号，不是运行时检查表）。脱敏合成回放见
`tests/test_history_1037999_xss_replay.py`（全部经 `plan/profile/compare` 真实 CLI 入口
消费，转译形态用标准库生成不手写）；探针模板 P42 与载荷集见 `probe-playbook.md` A2 节
与 `scripts/probes/payloads/strings.json`。真实链路效果尚未经独立盲测证明，不得宣称
漏测率下降。
