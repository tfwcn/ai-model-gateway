---
name: troubleshoot-source
description: 排查数据源预览为空、鉴权失败、超时或模型列表异常
when_to_use: plugin/preview 返回空列表、报错或激活后 models/test 失败时
allowed_tools: [probe/http, plugin/validate, plugin/preview, models/test, sources/list, secrets/list]
---

# 数据源排障

## 按顺序检查

1. **插件能否导入**
   - 调用 `plugin/validate`。
   - 常见问题：类名与 manifest 不一致、忘记继承 BasePlugin、缺少 `get_models`。

2. **请求是否成功**
   - 用 `probe/http` 复现插件里的请求。
   - 检查状态码、`content-type`、是否返回 HTML 登录页。
   - 401/403：凭据缺失或 header 名称不对。
   - 429：触发限流，降低频率或换接口。
   - 超时：调大超时前先确认地址可达。

3. **返回结构是否匹配**
   - 对比 `probe/http` 的响应体与插件解析逻辑。
   - 常见问题：模型列表在 `data` / `models` / `result.items` 下；字段是 `id` / `name` / `model`。
   - 空列表但 `ok=true`：解析字段不对，或接口需要分页。

4. **凭据是否正确**
   - 调用 `secrets/list` 看名称是否存在。
   - 不要在聊天里打印密钥；让用户重新在前端输入。
   - 确认配置里是 `${secret:NAME}`，不是明文。

5. **激活后仍失败**
   - 用 `models/test` 指定 `platform|model`。
   - 检查 baseUrl 是否包含 `/v1`、上游是否要求额外 header。
   - 检查模型名是否需要原样保留大小写或斜杠。

## 输出要求

- 先给结论，再给证据（状态码、响应片段、报错）。
- 给出下一步最小修改，不要一次改太多。
- 修改插件后重新 `plugin/validate` + `plugin/preview`。