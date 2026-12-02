# 响应式 / 多视口实测（维度 7.4 详细版）

本文件由 SKILL.md 维度 7.4 下沉而来。

#### 7.4 响应式 / 多视口实测对比（使用 `mcp__playwright`）

**⚠️ 这一步不能省**：仅在一个视口下比对，会漏掉真实的破版缺陷。Figma 的 `constraints` 虽在 DOM 里没有同名字段，但其**行为可以实测**——用 `browser_resize` 切换视口，把 `constraints` 翻译成"跨视口断言"，再逐断点跑出来核对。

**7.4.1 确定断点**

1. 先看设计稿有没有多断点 frame：从流程阶段 2 取到的文件结构里，查找同级或同页面下名称含尺寸/断点关键词的 frame（如 `1440`、`1280`、`768`、`Mobile`、`响应式`）。
   - **有** → 逐断点导出 PNG 并逐一比对，与设计稿逐一对齐。
   - **无** → 只做页面侧的「响应式健康检查」，**不判还原度**，只报破版类问题（溢出可见/重叠/截断/触控区过小），并在报告中注明"设计稿未提供多断点稿，本节仅做响应式健康检查"。
2. 断点列表取 `RESPONSIVE_BREAKPOINTS`（默认 `1440,1280,1024,768,414,375`）；若设计稿 frame 已给出断点，以设计稿为准。**必须包含设计稿原始宽度**（作为基准断点，用于校验缩放是否等比）。

**7.4.2 逐断点执行**

对每个断点 `W`：

```text
1. browser_resize  →  width=W, height=<设计稿高度或 900>
2. browser_evaluate → 等待布局稳定（等字体/图片加载完）：
     await document.fonts.ready;
     await new Promise(r => setTimeout(r, 300));
3. browser_evaluate → 跑「响应式健康检查脚本」（见下）
4. browser_take_screenshot → 保存为 screenshot_<W>.png
5. browser_evaluate → 跑脚本 A（容器）与脚本 B（文本），保存为 elements_<W>.json / texts_<W>.json
```

**关键点**：
- 每切换一个断点都要**重新提取**，不要用上一个断点的坐标去推断（绝对坐标会变）。
- 截图统一用 `fullPage: false`（视口内），便于逐断点横向对比；需要整页时另存一份 `fullPage` 图。
- 断点切换后若页面发生重定向或登录态丢失（跳转到登录页），记录该断点为"无法验证"，回到 `references/headed-login-fallback.md` 重新注入登录态。

**响应式健康检查脚本**（在每个断点下执行）：

判据单源：健康检查只有 `skills/figma-ui-parity/scripts/responsive_check.js` 一份实现，手动路径加载它执行，不在文档或会话里维护第二份副本（历史教训：文档内嵌副本与脚本构成两条执行通道，副本漂移时脚本单测仍全绿、报告却看不出判据已分叉）。

```text
MCP browser_evaluate 手动路径（推荐托管加载，规避传参吃反斜杠——见 extraction.md「MCP 传参会吃掉一层反斜杠」）：
  1. 本地起静态服务器托管 skills/figma-ui-parity/scripts/ 目录
  2. 传给 browser_evaluate（该片段本身不含反斜杠，可安全传参）：
       (async () => {
         const src = await (await fetch('http://127.0.0.1:<PORT>/responsive_check.js')).text();
         return eval(src);
       })()

无托管条件时改走 node 入口（读同一份脚本，天然无传参变形）：
  node scripts/node/run_page_probes.cjs --url "<页面URL>" --probes responsive
```

产出为 JSON 字符串：`{ viewport, issueCount, truncated, issues }`——`issueCount` 始终为全量计数，`issues` 按严重度排序（high 在前）后截断保留前 50 条，`truncated` 标记保留条数 < 全量（消费方可区分完整计数与展示条数）；issues 逐条含 `type` / `severity` / `detail` / `element`。判据一览：

| type | severity | 触发条件 |
|---|---|---|
| `horizontal_overflow` | high | 文档 scrollWidth > clientWidth（页面出现横向滚动条） |
| `overflow_right` | high | 元素矩形越出视口右边界 |
| `overflow_left` | medium | 元素矩形越出视口左边界 |
| `text_clipped` | medium | 内容超宽且 `overflowX: hidden` 或省略号（被裁剪） |
| `text_overflow_visible` | medium | 直属文本宽于盒子且 `overflowX: visible`（溢出可见、未被裁剪，溢出部分画出盒外可能压住相邻内容）；祖先虽有裁剪样式但溢出仍在其可见区内时**不豁免**（按几何事实判定，不看样式） |
| `touch_target_small` | medium | 窄屏（≤480px）可交互元素小于 44×44 |
| `overlap` | medium | 同层非包含元素面积相交 >30% |

**已知边界**：`text_overflow_visible` 是待复核的布局信号——单断点几何无法确认溢出部分是否真遮挡邻居（`overlap` 判据按元素盒矩形相交计算，文本画出盒外的部分不在盒矩形内，抓不到这类遮挡），需结合逐断点截图人工复核；不可断的长串（长 URL、无空格连续字母）在窄容器内同样触发，属真实溢出形态而非误报；`display: inline` 元素（如无盒子的 span 长文本）`scrollWidth`/`clientWidth` 恒为 0，本判据与 `text_clipped` 均不覆盖，行内长文本溢出需靠截图复核；表格单元格被内容撑开时盒子随内容增长、不属本判据（表格固定布局或受限宽度时仍会触发）；祖先为滚动容器（`auto`/`scroll`）时子元素溢出被滚动区容纳、按几何事实豁免；`body`/`html` 级 `overflow: hidden` 时元素级溢出仍会报——文档级 `horizontal_overflow` 同步报 high，两者是同一事实的不同层级信号，取高处理不重复计数；RTL 布局的方向假设未覆盖，detail 给出实测数字供人工核对。

**7.4.3 跨视口断言（把 `constraints` 翻译成可验证的规则）**

对设计稿中标注了 `constraints` 的关键元素，用两个断点（如基准断点 `W0` 和窄断点 `W1`）的实测数据核对下表：

| `constraints.horizontal` | 预期行为 | 断言方式 |
|--------------------------|---------|---------|
| `LEFT` | 左边界相对容器固定，宽度不变 | `x - 容器x` 在两断点相等；`width` 相等 |
| `RIGHT` | 右边界相对容器固定，宽度不变 | `容器右边 - right` 两断点相等；`width` 相等 |
| `LEFT_RIGHT` | 左右边距固定，宽度随容器拉伸 | `left` 与 `右边距` 两断点相等；`width` 差 = 容器宽度差 |
| `CENTER` | 保持水平居中，宽度不变 | `元素中心x - 容器中心x` 两断点都 ≈ 0；`width` 相等 |
| `SCALE` | 按比例缩放 | `width_1 / width_0` ≈ `容器宽_1 / 容器宽_0`（容差 2%） |

`constraints.vertical` 同规则，作用于 `y` / `height` / 上下边距。

**判定**：
- 断言成立 → 记"响应式行为符合设计约束"。
- 断言不成立 → **判为缺陷**，等级按影响面定：窄屏下破版/不可点击 → 高；仅位置偏移 → 中；仅比例微差（<5%）→ 低。
- 设计稿未标注 `constraints`（缺省为 `LEFT`/`TOP`）→ 默认按"位置固定、尺寸不变"断言；若页面实际表现为拉伸，需与产品确认后再判，先记"观察项"。

**7.4.4 输出**

每个断点产出三项：健康检查 issue 列表、元素样式 JSON、截图。汇总为一张跨断点矩阵：

| 元素 | 1440 | 1280 | 1024 | 768 | 414 | 375 | 结论 |
|------|------|------|------|-----|-----|-----|------|
| 顶部导航 | ✅ | ✅ | ⚠️ 溢出 | ❌ 重叠 | ❌ 破版 | ❌ 破版 | 中风险：≤1024 需修复 |

并在报告（HTML / JSON / Excel）中新增「响应式」章节，缺陷类型统一填 `响应式缺陷`。

