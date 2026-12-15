# 文本布局审计（7.46–7.50）

五个维度共用 `scripts/text_layout_audit.py`，输入是 `collect_page_inventory.js` 产出的 `page.json`，
输出 `text_layout.json`（`findings[]` 结构同 `schemas/defect.schema.json`）。

这四个维度的共同前提是：**页面盘点必须采集文本节点**。旧版 `collect_page_inventory.js` 只盘点
按钮/输入/图片，导致「移动端标题多了个逗号」「报告文案超出显示」这类问题在报告里只剩像素差异率，
无法定位到元素与属性。因此采集层新增了 `texts[]`、`overflow[]`、`hiddenTexts[]`、`spacings[]`、
`styleSamples[]` 五段数据。

## 命令

```bash
python scripts/text_layout_audit.py --page runs/<run>/page.json --out runs/<run>/text_layout.json
python scripts/text_layout_audit.py --page runs/<run>/page.json --design runs/<run>/design-model.json --viewport 390 --out runs/<run>/text_layout.json
```

`--design` 可选。提供时 7.47 与 7.48 才有判定基线；不提供时这两项降为 `pending` 或不出结论。

## 判据

| 维度 | 判据 | 定级 |
|---|---|---|
| 7.46 | `scrollWidth - clientWidth > 2` 且容器承载可见文案 | 被 `overflow:hidden` 裁切 P1；正常溢出 P2；无文案的装饰容器 P3 待核实 |
| 7.47 | 页面实测行数（容器高 / 行高）与设计侧行数不一致；设计侧行数 = `max(硬换行数, 设计容器高 / 行高)` | P2，`confirmed`，需 `--design`；行数来自容器高估算的那部分置信度记 0.6 |
| 7.48 | 独立成节点的分隔类标点（逗号/顿号/分号/冒号/句号）可见；有设计稿时该端文本本就不含此标点 | 有设计对照 P2 `confirmed`；无设计稿 P2 `pending` |
| 7.49 | 同一父容器直接子块的纵向 gap | 重叠（gap < -2）P1；留白 > 200px P3 待核实 |
| 7.50 | 交互元素自身的背景层数（`background-image` 的 gradient 层数、背景色与背景图并存）；`background-clip:text` 除外 | 多层渐变 P2 `pending`；色图并存 P3 `pending` |

## 必须避免的三类误报

1. **跨层级算间距**：把 `section` 与其内部的 `section-head` 混在一起排序，会算出 -1310px 之类
   的负间距。所以间距只在**同一父容器的直接子块**之间比较。
2. **渐变标题当背景层叠**：`background-clip:text` 是把渐变当文字色用，属于 7.50 的背景层叠检测范围，
   但必须显式排除，否则每个渐变标题都会被报成「底色重叠」。采集侧已记录 `backgroundClip`。
3. **装饰容器的裁切**：卡片光晕、示意图滚动容器普遍使用 `overflow:hidden`，本身不承载文案。
   这类只记 P3 待核实，不与「文字被裁掉」同级。

还有一类源自**设计侧数据形状**的误报：Figma 的自动换行不写进 `characters`，只有硬换行才有 `\n`。
若直接拿 `characters.count('\n') + 1` 当设计行数，它恒等于 1，任何折成两行的段落都会被判成
「页面多了一行」。7.47 因此改为以设计容器高 / 行高估算为主、硬换行数取 max；估算不可用且没有
硬换行时直接不出结论。

## 管线接入

`run_parity_pipeline.py` 在拿到 `--page-json` 时自动执行本脚本并把 `text_layout.json` 接进汇总入参；
没有 `--page-json` 时，7.46/7.49 会在 `plan_run` 阶段被显式豁免（否则这两条 auto 维度必然排程，
而驱动拿不到输入，`pre_assemble_gate` 会因「计划产物不存在」熔断整条管线）。手工执行时同样要
把产物以 `--findings` 传给 `assemble_report.py`。

## 边界

- 行数由「容器高度 / 行高」估算，`line-height:normal` 或行内混排字号不一致时可能偏差，此时取不到
  `lines` 即不出结论，不硬判。
- 7.47 用 `textFull`（400 字符）与设计文本配对，等值不中时退到前缀匹配且只在唯一命中时采用；
  仍配不上的超长文案会静默跳过，这类只能靠像素比对与人工走查补位。
- 7.48 只覆盖分隔类标点。引号、括号常作为装饰 span（如对话气泡的 `“` `”`），纳入会产生大量噪声。
- 间距只做纵向；横向留白需要设计稿左右基线，当前不覆盖。
