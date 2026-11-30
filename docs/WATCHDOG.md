# 热更新看门狗

看门狗是一个进程内后台任务，负责在不重启网关的前提下热更新插件与配置。

## 版本规则

根目录 `VERSION` 统一使用 3 段版本号：

```text
2.0.0
```

- **大版本更新**（第一段，如 2 → 3）：重大架构变化，需要重启。
- **阶段性更新**（第二段，如 2.0 → 2.1）：需要重启，看门狗只记录提示。
- **小改动**（第三段，如 2.0.0 → 2.0.1）：看门狗自动触发热重载。

`VERSION` 是应用版本；`config_version` 是配置结构版本，两者都必须是 3 段。
缺失的 `config_version` 会在启动时补齐为 `2.0.0`。

## 监控内容

- `data/plugins/**/*.py`、`*.yaml`、`*.yml`
- 每个插件的 `plugin.yaml` 中的 `version`
- 根目录 `VERSION`

变化后等待 `WATCHDOG_DEBOUNCE` 秒确认写入稳定，再登记一次优雅热更新。

## 优雅热更新

看门狗和配置监听不会在有人正在对话时立刻替换配置：

- 统计 `/v1/*`、`/proxy/*`、`/admin/agent/chat` 的活跃连接（流式响应会统计到流结束）
- 有活跃连接时只排队，连接归零并稳定 `RELOAD_IDLE_GRACE` 秒后再应用
- 排队超过 `RELOAD_MAX_WAIT` 秒则强制应用；只替换配置快照，不主动关闭已有响应流
- 多次变更会合并成一次重载

`GET /admin/reload/status` 可查看排队状态。

## 接口

```text
GET  /admin/watchdog/status
POST /admin/watchdog/reload
```

状态包含：

- 当前核心版本 `core_version`
- 插件版本表 `plugin_versions`
- 是否需要重启 `requires_restart`
- 最近事件 `events`（含原因、是否成功、是否排队 `pending`、是否已回退 `rolled_back`、插件版本变化）

事件语义：

- `pending: true`：有活跃连接，新配置只登记排队，还没真正应用，**不算失败**；
- `rolled_back: true`：应用新快照失败，服务层已保留/回退上一份配置，旧配置继续服务；
- 其余 `ok: true` 才是真正应用成功。

## 重启前自检

管理台点「重启服务」时会先在子进程里跑一遍：

1. 编译 `openai_proxy/` 与 `run.py`（语法错误）；
2. 装了 flake8 时检查未定义名字 `F821`（漏 import 的典型症状）；
3. `import run`（模块级导入错误）。

任何一项失败都**不会重启**，接口返回 `400` 并带上失败文件与行号，旧进程继续服务。
需要临时跳过时把 `runtime.restart.preflight` 设为 `false`。

## 启动时配置恢复

配置加载失败时（YAML 写坏、插件入口引用不到等），启动流程会：

1. 先把当前坏文件备份成 `<配置名>.<时间>.broken.bak`；
2. 回退到最近一份能解析的备份；
3. 回退后仍然起不来，就把用户原来的文件放回去，保持现场。

开关是 `runtime.recovery.enabled`（默认开）。这只处理配置问题；代码语法/导入问题由上面的重启前自检拦截。

## 配置

写在 `models.yaml` 的 `runtime:` 段；环境变量只作部署兜底：

```yaml
runtime:
  api:
    watchdog_enabled: true
  watcher:
    watchdog_enabled: true
    watchdog_interval: 2
    watchdog_debounce: 1
    version_file: VERSION
```

## 边界

- 看门狗**不会自行重启服务**；阶段版本变化只设置 `requires_restart` 并记录事件。
- 核心 `openai_proxy/core/*`、`openai_proxy/model/*` 等模块的改动不会被进程内热加载；仍需重启。
- 插件本地模块会随插件包一起重新执行；核心 `openai_proxy/scraper/*` 仍使用已加载版本。