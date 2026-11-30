---
name: scrape-data-source
description: 从网页或非标准接口提取模型列表
when_to_use: 平台没有可用的 /models 接口，只能从页面或内嵌 JSON 获取模型时
allowed_tools: [probe/http, plugin/write, plugin/validate, plugin/preview, secrets/request]
---

# 编写网页抓取数据源插件

## 优先级

1. 先找页面背后的 JSON 接口（浏览器开发者工具的 Network 面板，或直接 `probe/http`）。
2. 只有拿不到 JSON 时才解析 HTML。
3. 不要为了一个静态列表引入 Playwright；只有必须执行 JavaScript 时才用。

## 步骤

1. 用 `probe/http` 抓取页面/接口，确认返回的是 HTML 还是 JSON。
2. 找出稳定的数据位置，避免依赖会变化的 CSS class。
3. 写入插件草稿，`plugin/validate`、`plugin/preview`。
4. 预览为空时先检查是否被登录、防风控或分页限制。
5. 通过后 `source/activate`，由用户确认。

## 解析建议

- JSON：优先按字段名取值，不要按数组下标。
- HTML：优先匹配内嵌的 `__NEXT_DATA__`、`window.__INITIAL_STATE__` 等 JSON 块。
- 分页：设置最大页数上限，避免无限循环。
- 编码：使用 `response.text()` 并显式处理编码。
- 去重：按模型 id 去重。

## 规则

- 抓取失败要返回可读异常，不要静默返回空列表。
- 不要绕过登录、验证码或付费墙。
- 控制并发与请求频率，尊重目标站点。
- manifest 里设置 `"kind": "scrape"` 和 `preview_note`，提示首次预览可能为空。
- 不要把真实供应商名、地址或密钥写进示例。