---
name: preview-activate
description: 预览、确认并安全激活一个数据源
when_to_use: 插件已经写好，准备写入 models.yaml 之前
allowed_tools: [plugin/validate, plugin/preview, source/activate, alias/set, models/test]
---

# 预览与激活检查清单

## 激活前必须确认

- [ ] `plugin/validate` 通过：入口可导入、类继承 BasePlugin、契约版本兼容。
- [ ] `plugin/preview` 返回 `ok=true`，并且模型数量大于 0。
- [ ] 预览里的模型 id 与用户预期一致，没有把错误字段当成模型名。
- [ ] 需要的密钥已经通过 `secrets/request` 让用户输入，配置里只写 `${secret:NAME}`。
- [ ] 如果加入别名，确认别名 diff；不要覆盖用户已有的选择器，除非用户明确要求 `replace`。
- [ ] 预览为空时不要激活，先走 troubleshoot-source。

## 激活

调用 `source/activate` 生成待确认动作。回复用户时说明：

1. 将要新增/修改的平台；
2. 将写入的配置项（不含密钥明文）；
3. 是否加入别名、加入哪些 selector；
4. 需要用户点击「批准」才会生效。

## 激活后

- 调用 `models/test` 用新 selector 发一次最小请求。
- 如果失败，检查 baseUrl、鉴权头、模型名和上游错误。
- 需要回滚时，让用户在「备份与回滚」页操作，或调用 source/disable。