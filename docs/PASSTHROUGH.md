# 🔀 透传接口与维度用量

透传用于把任意第三方接口按前缀原样转发，同时复用网关的用户鉴权与审计能力。
所有示例使用占位符：`example-platform` / `https://api.example.com/v1` / `${EXAMPLE_PLATFORM_API_KEY}` / `model-a`。

---

## 1. 配置

推荐一条路由一个文件，放在 `data/passthrough/<路由名>.yaml`（目录可用
`runtime.passthrough_dir` 改）：

```yaml
# data/passthrough/example-service.yaml
description: "示例透传路由"
enabled: true
prefix: "/proxy/example-service"
upstream: "https://api.example.com/v1"
apiKey: "${EXAMPLE_PLATFORM_API_KEY}"
timeout: 300
connect_timeout: 10
body_limit: 16777216
forward_headers:
  - "x-request-id"
extra_headers:
  X-API-Version: "2026-01-01"
dimensions:
  model: "body.model"
  size: "body.size"
  quality: "body.quality"
```

文件名就是路由名；新增/删除文件后由配置监听自动热重载。

也兼容 `models.yaml` 原有的顶层写法：

```yaml
passthrough:
  example-service:
    description: "示例透传路由"
    upstream: "https://api.example.com/v1"
```

两处同名时**以 `data/passthrough/` 里的文件为准**，可以先把一条路由拆到文件里，
确认没问题后再从 `models.yaml` 删除。

路径映射：

```text
客户端  /proxy/example-service/assets/render?size=1024
上游    https://api.example.com/v1/assets/render?size=1024
```

常用字段：

| 字段 | 说明 |
| --- | --- |
| `description` | 备注说明，只展示，不参与转发 |
| `prefix` | 对外前缀，必须以 `/proxy/` 开头；不写默认 `/proxy/<路由名>` |
| `upstream` | 上游基地址，剩余路径与查询串原样拼在它后面 |
| `apiKey` | 上游密钥；只支持 `${ENV_VAR}` 或 `${secret:NAME}` 占位符 |
| `auth_header` / `auth_prefix` | 上游鉴权头名称与前缀，默认 `Authorization` / `Bearer ` |
| `timeout` / `connect_timeout` | 总超时与连接超时（秒） |
| `body_limit` | 允许缓存的请求体上限，超过返回 413 |
| `forward_headers` | 额外放行的客户端请求头；`Authorization` 永不转发 |
| `extra_headers` | 固定附加到上游请求的头 |
| `dimensions` | 从请求里提取的汇总维度 |

管理接口按路由独立预演与保存：

```text
GET    /admin/passthrough
GET    /admin/passthrough/{name}
POST   /admin/passthrough/{name}/config/plan
POST   /admin/passthrough/{name}/config/apply
POST   /admin/passthrough
DELETE /admin/passthrough/{name}
```

写盘前会备份到 `data/config_backups/passthrough/<路由名>/`。

---

## 2. 维度

维度是唯一可扩展的分组概念：

```yaml
dimensions:
  model: "body.model"
  size: "body.size"
  tenant: "header.x-tenant"
  stage: "path.0"
```

支持四种来源：

| 写法 | 来源 |
| --- | --- |
| `body.data.items[0].name` | JSON 请求体，支持嵌套路径与数组下标 |
| `query.size` | 查询参数 |
| `header.x-tenant` | 请求头，大小写不敏感 |
| `path.0` | 前缀之后的第 1 段路径 |

`model`、`platform`、`model_id`、`selector` 是标准维度键，转发器会给默认值：

```text
platform = passthrough
model    = 路由名
model_id = 路由名
selector = 路由名
```

如果配置里声明了同名键，就覆盖默认值。例如：

```yaml
dimensions:
  model: "body.model"
```

此时 `model` 就是请求体里的业务模型；查询、审计明细与管理台的“按模型”视图都会用它。
`model_id` 是独立的标准键，需要它也跟着变时再写一行 `model_id: "body.model"`。

没有“模型维度”这种第二概念：**键名就是分组名**。如果上游参数叫 `engine`，但你想按模型汇总，就把它命名为 `model`：

```yaml
dimensions:
  model: "body.engine"
```

---

## 3. 审计口径

每次透传请求记一条审计行：

```text
endpoint   = passthrough:example-service
platform   = passthrough（可由 dimensions.platform 覆盖）
model_name = dimensions.model
dimensions = {"platform":"passthrough","model":"model-a","size":"1024x1024",...}
```

结局：

- 响应完整转发且上游状态码 2xx/3xx：`success`
- 上游 4xx/5xx：`failure`，记录 `http_status` 与 `upstream_4xx` / `upstream_5xx`
- 客户端中途断开：`aborted`
- 连接失败 / 超时：`failure`，返回 502 / 504

透传不重试、不做故障转移，一个请求只有一条 attempt。
这类接口通常没有 token usage，tokens 列为空；调用量、耗时、状态码照常统计。

---

## 4. 永久维度日汇总

后台刷盘时会把已收尾的审计行累加进 `usage_dimension_daily`：

```text
(day, endpoint, api_user, dimensions)
  → requests / attempts / success / failure / aborted / retries
  → input_tokens / cached_tokens / output_tokens
  → 平均耗时 / 平均首块 / tokens/s / 耗时直方图（估算 P95）
```

- 按完整维度组合存一行，查询时可按任意子集分组；
- 只累加、不删除，审计明细保留期清理后历史仍在；
- token 来自审计行；上游没有返回 usage 时按 0 累计；
- 耗时指标用 sum/count 加权，跨天分组不会变成「平均值的平均」；P95 用固定桶直方图估算；
- `group_by` 支持 `day`、`month`、`user`、`endpoint` 与任意维度名；
- 每个透传请求只有一条 attempt，所以按用户/维度求和不会重复计数请求。

查询命令：

```bash
python manage.py usage dimensions --group-by model,size --since 30d
python manage.py usage dimensions --group-by month,user,model --since 90d
python manage.py usage dimensions --group-by day,user,model --since 30d \
  --endpoint passthrough:example-service
```

HTTP：

```bash
curl -X POST -H "Authorization: Bearer $GATEWAY_API_KEY" \
  "http://localhost:8000/admin/usage/dimensions?group_by=month,user,model&since=90d"

curl -X POST -H "Authorization: Bearer $GATEWAY_API_KEY" \
  "http://localhost:8000/admin/usage/dimensions?group_by=day,user,model,size&user=user-a"
```

审计明细保留期内也可以直接按维度聚合：

```bash
python manage.py usage summary --group-by dim:model,size --since 7d
```

---

## 5. 管理台

- 「模型配置」页的“透传接口”面板可以新增/删除路由、编辑字段、维护维度键值对；
- 「用量与性能」页只显示永久汇总（`usage_daily` / `usage_dimension_daily`），不读审计明细；
  30 天内的明细、聚合与趋势统一放到「审计明细」页；
- 「用量与性能」页的“维度汇总”页签可以选择维度组合、入口和排序方式，时间范围与用户标签沿用页签上方的全局筛选；
  结果除了请求 / 尝试 / 成功 / 失败 / 中断 / 重试 / tokens / 成功率，还包含首块、平均耗时、tokens/s 与 P95；
  排序既支持这些指标，也支持按选中的维度值升序或降序；P95 用固定桶直方图估算，精确值看「审计明细」页的 30 天聚合；
  浏览器会记住最近 10 个维度组合，查询成功后自动置顶；同一个组合再次查询只更新这一条，排序 / 方向 / 筛选以最后一次为准；
  输入框、入口、排序、方向和维度筛选默认恢复上一次查询的条件；
  「按维度筛选」随当前组合动态生成输入框，只筛当前组合里的维度，精确匹配，多个值用英文逗号分隔；
  可用维度键来自 `/admin/usage/dimension-keys`，维度键是多选式按钮，点一下加入、再点一下移除；
  每日用量不再单独占页签，用 `day,user` 组合即可查看；
- 所有改动走现有补丁、预演、备份、回滚与热重载机制。

---

## 6. 边界与安全

- 只代理 HTTP/HTTPS；不跟随上游重定向，3xx 原样返回给客户端。
- 客户端 `Authorization`、`Cookie`、`Host` 等头不会转发到上游；上游鉴权统一使用配置密钥。
- 请求体会被缓存以支持维度提取，默认上限 16MB，超过返回 413。
- 只提取配置声明的维度字段，单值截断 200 字符；不记录请求体内容。
- `audit.record_failed_only=true` 会导致成功调用不进入维度汇总，需要完整维度统计时保持默认 `false`。
- 依赖 SQLite 3.31+ 的 JSON1 与生成列；当前运行环境为 3.37.2，已满足。
