# AI 数据源助手

管理台「AI 数据源助手」页签通过对话增加、调试和停用数据源。

## 首次启动

`models.yaml` 不存在或为空时，管理台首页会弹出「添加第一个平台」对话框：
填写平台名 / baseUrl / model / apiKey 后，平台配置写入
`data/plugins/config/<平台>/platform.yaml`，密钥写入加密密钥库，配置里只保留 `${secret:NAME}`。
`models.yaml` 只保留 `plugins: auto` 和 `agent` 别名；首启平台与后续添加的平台走同一套加载路径，
不再有单独的 `bootstrap` 平台标记。

## 平台配置内聚

Agent 写插件时把 `baseUrl`、`apiKey`、`models`、`timeout` 等放进插件目录的
`platform` 段，`models.yaml` 只需要：

```yaml
plugins:
  example-platform:
    code: dynamic.example-platform
```

支持 `plugins: auto`、列表和对象三种写法，详见 [插件架构](PLUGIN_ARCHITECTURE.md)。

## Agent 设置

`models.yaml`：

```yaml
agent:
  enabled: true
  model: "agent"
  # system_prompt: "可选：完全覆盖内置提示"
```

对话不设轮次上限，也不设总时长上限：验证爬虫插件时耗时不可控，需要结束时点页面上的「停止」按钮。

`model` 支持：

- 别名：`agent`
- 平台：`example-platform`
- 平台+模型：`example-platform|model-a`
- 裸模型名：跨平台查找，唯一时自动改写

找不到或调用失败时回退到 bootstrap 选择器。

## 工具

模型只看到一个 `toolbox` 工具，具体工具通过目录/搜索/查看 Schema/调用四步按需加载，
工具数量增加不会线性占用上下文：

```text
toolbox(action="list")
toolbox(action="search", keyword="edit")
toolbox(action="show", name="plugin/edit")
toolbox(action="call", name="plugin/edit", args={...})
```

| 路径 | 作用 | 是否需确认 |
| --- | --- | --- |
| `sources/list` / `sources/inspect` | 查看数据源 | 否 |
| `probe/http` | 探测 HTTP 接口 | 否 |
| `plugin/list` / `plugin/read` | 查看插件文件、按行读取源码 | 否 |
| `plugin/write` | 新建/整体重写动态插件草稿 | 否 |
| `plugin/edit` | 精确替换插件文件；动态草稿直接写，线上插件生成待确认动作 | 视来源 |
| `plugin/validate` | 导入与契约检查 | 否 |
| `plugin/preview` | dry-run 预览 | 否 |
| `source/activate` | 生成激活动作 | **是** |
| `source/disable` / `source/remove` | 停用/删除 | **是** |
| `alias/set` | 修改别名 | **是** |
| `config/read` / `config/backups` | 读整份脱敏配置、列备份 | 否 |
| `config/rollback` | 回滚配置（回滚前先备份当前内容） | **是** |
| `settings/set` | 修改 audit / agent / runtime 配置 | **是** |
| `passthrough/list` / `passthrough/get` | 查看透传路由 | 否 |
| `passthrough/apply` / `create` / `remove` | 修改/新增/删除透传路由文件 | **是** |
| `models/list` / `models/test` | 列模型、最小请求验证 | 否 |
| `secrets/list` / `secrets/request` | 密钥名称与安全输入 | 否 |
| `skills/load` | 展开 Skill | 否 |

修改已有插件时优先 `plugin/read` + `plugin/edit`，不要整文件重写。
动态目录（`data/plugins/dynamic/`）是草稿区，可以直接改；`builtin/`、`config/`、`market/`
属于线上插件，`plugin/edit` 只生成待确认动作，批准后才写盘并热重载。
`plugin/edit` 参考 OpenCode：唯一匹配、原子写、匹配多处时返回行号、替换后返回附近行号片段。

激活动作写入 `models.yaml` 前会显示 diff，用户点击「批准」才执行。

## 密钥

配置里写：

```yaml
apiKey: "${secret:EXAMPLE_PLATFORM_API_KEY}"
```

密钥通过管理台「待确认动作」里的安全输入框写入 `data/secrets.db`，或调用：

```bash
curl -X POST http://localhost:8000/admin/secrets \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"EXAMPLE_PLATFORM_API_KEY","value":"..."}'
```

接口只返回名称与时间，永不返回明文。Agent 的对话上下文里不会出现密钥值。

## 对话体验

- 对话运行在后台任务中，页面刷新会通过 `runs/{id}/events?from=` 自动重连，不中断生成。
- 回复端到端流式：Agent 直接读取上游流式响应，正文每收到一段就通过 SSE 推给页面，
  前端用 `requestAnimationFrame` 合并重绘，只更新当前气泡，不整页重建。
- 工具调用参数在流结束后才拼好展示，不会出现半截参数；工具调用前的正文照常流式显示。
- 发送中显示「停止」按钮，调用 `runs/{id}/stop` 取消当前运行，同时释放上游连接。
- 会话列表默认折叠，支持分页（每页 8 个）和单个会话删除。
- 工具调用以可折叠卡片展示，避免长输出撑开页面。

## 接口

```text
GET  /admin/agent/status
GET  /admin/agent/settings
POST /admin/agent/settings
GET  /admin/agent/sessions?limit=&offset=
POST /admin/agent/sessions
GET  /admin/agent/sessions/{id}
DELETE /admin/agent/sessions/{id}
POST /admin/agent/chat                 # 启动后台运行，返回 run_id
GET  /admin/agent/runs/active?session_id=
GET  /admin/agent/runs/{run_id}
GET  /admin/agent/runs/{run_id}/events?from=   # SSE 订阅/重连
POST /admin/agent/runs/{run_id}/stop
GET  /admin/agent/pending
POST /admin/agent/pending/{id}/approve
POST /admin/agent/pending/{id}/reject
GET  /admin/agent/skills
POST /admin/agent/skills/reload
GET  /admin/agent/tools
```

待确认动作会写入 `data/agent.db`：服务重启后未过期的动作仍可批准，
批准/拒绝/过期后保留最终状态。`GET /admin/agent/sessions/{id}` 返回的
`action_status` 会带上会话里引用过的动作状态，管理台据此把历史消息里的
「待确认」标记为已过期/已处理，避免和实时审批列表不一致。

## 安全提示

- Agent 插件是受信任代码，默认进程内执行。
- `http_probe` 默认禁止探测内网地址；本地调试可设 `AGENT_PROBE_ALLOW_PRIVATE=true`。
- 对话运行在后台任务中，刷新页面用 `runs/{id}/events` 重连；停止按钮调用 `runs/{id}/stop`。
- 不要把 `/admin` 暴露到公网；建议放在反向代理或内网后面。