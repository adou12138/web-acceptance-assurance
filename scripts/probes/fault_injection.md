# 故障注入配方（只给步骤，不代执行）

边界：本文件是**配方**，不是执行器。故障注入会改变被测页面的网络行为，须在隔离环境
（本地靶场或已授权的沙箱）使用；对真实环境注入前先确认不影响他人数据。

Playwright 路由统一用 `context.route()` / `page.route()`。注入结束后必须
`await route.continue_()` 或 `context.unroute()`，否则同一上下文里的后续探针会继续吃故障。

## 1. 5xx（服务端错误）

用途：核对「故障」与「空数据」是否被区分（P-19）；错误提示是否定位到用户动作。

```python
async def inject_5xx(page, pattern="**/api/orders*"):
    async def handler(route):
        await route.fulfill(status=500, content_type="application/json",
                            body='{"error":"internal"}')
    await page.route(pattern, handler)
```

观察点：页面状态区是否出现「暂无数据」/空表；是否有重试入口；前端是否把 500 当成功渲染。
恢复：`await page.unroute(pattern)`。

## 2. 断网（请求直接失败）

用途：核对失败态、重试策略、已填内容是否保留（P-25）。

```python
async def inject_offline(page, pattern="**/api/**"):
    async def handler(route):
        await route.abort("internetdisconnected")
    await page.route(pattern, handler)
```

观察点：是否出现网络错误提示；是否有无限重试；表单值是否被清空。
恢复：`await page.unroute(pattern)`，再触发一次正常请求确认恢复。

## 3. 延迟 10 秒（慢响应）

用途：核对加载态、按钮防重、超时提示（P-12/P-18）。

```python
import asyncio

async def inject_delay(page, pattern="**/api/tasks**", seconds=10):
    async def handler(route):
        await asyncio.sleep(seconds)
        await route.continue_()
    await page.route(pattern, handler)
```

观察点：10 秒内是否有 loading/骨架；按钮是否可再次点击；是否有超时文案。
恢复：`await page.unroute(pattern)`。

## 4. 慢响应下连点（防重与幂等）

用途：在 3 秒延迟下连点提交 5 次，核对是否创建多条记录（P-32）。

```python
async def inject_slow_then_continue(page, pattern="**/api/names", delay_ms=3000):
    async def handler(route):
        await asyncio.sleep(delay_ms / 1000)
        await route.continue_()
    await page.route(pattern, handler)
```

执行顺序：

1. 注入 3 秒延迟；
2. 注入 `form_click_burst.js`（`times=5`, `intervalMs=30`）；
3. 等所有响应落地后 `GET /api/names` 核对记录数；
4. `unroute` 后再提交一次，确认正常路径未受影响。

## 5. 响应截断/畸形 JSON

用途：核对前端解析失败时的兜底（P-8/P-19）。

```python
async def inject_truncated(page, pattern="**/api/orders*"):
    async def handler(route):
        await route.fulfill(status=200, content_type="application/json", body='{"items": [')
    await page.route(pattern, handler)
```

观察点：是否白屏、是否把解析失败显示成空列表、是否污染后续状态。

## 记录要求

每次注入必须成对记录「注入结果」与「自然结果」：

- 注入：时间、路由模式、注入类型、观察到的页面行为；
- 自然：撤掉注入后同一路径的实际行为；
- 分账：注入导致的现象不得直接记为产品缺陷，只能作为线索；
  只有自然路径可复现的才进缺陷台账（与 `references/assertion-challenges.md` B 节一致）。
