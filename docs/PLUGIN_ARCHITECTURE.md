# 插件架构

所有插件（内置、Agent 生成、市场安装）统一走「包 + manifest + 动态加载器」。

## 目录

```text
plugin/                          # 种子源（随镜像发布）
├─ <id>.py
└─ <id>.yaml

data/plugins/
├─ builtin/<id>/                 # 启动时从种子复制
│  ├─ plugin.py
│  ├─ plugin.yaml
│  ├─ platform.yaml              # 可选：用户私有平台配置，种子升级不覆盖
│  ├─ cache/                     # 插件私有缓存（模型列表、能力测试等）
│  └─ .seed.json
├─ dynamic/<id>/                 # Agent 生成
│  ├─ plugin.py
│  ├─ plugin.yaml
│  └─ platform.yaml
├─ config/<id>/                  # 配置型插件（静态平台，无代码）
│  ├─ plugin.yaml
│  └─ platform.yaml
├─ market/<id>/<version>/        # 市场安装（后续）
│  └─ lock.yaml
└─ .backup/                      # 覆盖前的备份
```

运行时以 `data/plugins/` 为准；`plugin/` 只作为种子。

插件缓存统一放在插件目录的 `cache/` 下。旧版放在 `data/*_free_models.json`
和 `data/tool_capability.json` 的缓存，会在启动复制种子时自动迁入对应插件目录。

## manifest

```yaml
id: example-plugin
name: Example Plugin
version: "1.0.0"
plugin_api: 1
kind: api                 # api | scrape | custom
entry: plugin.py
class: ExamplePlugin
requires_api_key: true
requires_base_url: true
description: "示例数据源"
preview_note: "首次预览可能为空"
# 可选：平台配置内聚在插件目录
platform:
  name: example-platform
  baseUrl: "https://api.example.com/v1"
  apiKey: "${secret:EXAMPLE_PLATFORM_API_KEY}"
  models: []
  timeout: 120
  weight: 1
  enabled: true
  args:
    model_list_url: "https://api.example.com/v1/models"
```

`platform` 单独放在同目录的 `platform.yaml`，种子升级不会覆盖。

默认直接打开自动发现：

```yaml
plugins: auto
```

也支持显式注册（`plugins:` 下列出平台与 code）和列表写法
（`plugins: [builtin.example-plugin]`）。插件注册由目录自动发现，
管理台不需要维护注册关系。

没有代码的静态平台也可以做成「配置型插件」：目录里只放
`plugin.yaml`（`kind: static`）和 `platform.yaml`，自动发现后即可在
「模型配置」页直接编辑并保存。首次启动的 LLM 配置也走这条路：
平台写入 `data/plugins/config/<平台>/platform.yaml`，不再单独记录一份 bootstrap 平台。

`plugin_api` 高于核心支持的版本时，插件会被拒绝加载。

## plugin.code 解析顺序

| 写法 | 解析 |
| --- | --- |
| `builtin.<id>` | `data/plugins/builtin/<id>/`，缺失时回退 `plugin/<id>.py` |
| `dynamic.<id>` | `data/plugins/dynamic/<id>/` |
| `config.<id>` | `data/plugins/config/<id>/`（只有配置，没有代码） |
| `market.<id>` | `lock.yaml` 指向的版本目录 |

## 启动复制

`BuiltinSeeder` 在配置加载前执行：

- `BUILTIN_PLUGIN_SEED=versioned`（默认）：缺失则复制；运行时文件未被修改则随种子升级；被修改则保留并告警。
- `missing`：只补缺失。
- `force`：每次覆盖，先备份到 `data/plugins/.backup/`。
- `off`：不复制，加载器回退种子目录。

`.seed.json` 记录 `seed_hash` 与复制后的 `runtime_hash`，用来判断用户是否改过运行时文件。

## 热加载边界

| 改动 | 是否需要重启 |
| --- | --- |
| `data/plugins/**/plugin.py` | 否 |
| 插件目录内的本地子模块 | 否（新包名重新执行） |
| `models.yaml` 插件 args / version | 否 |
| `openai_proxy/scraper/*` 等核心模块 | 是 |
| `audit:` 段 | 是 |

## 插件契约

继承 `openai_proxy.core.base_plugin.BasePlugin`：

- 必须实现 `get_models()` 与 `health_check()`。
- 可选覆盖 `describe()` / `preview()` / `close()`。
- `requires_api_key` / `requires_base_url` 决定配置加载时是否强制凭据/地址。

## 版本与迁移

配置结构版本统一为 3 段（当前 `2.0.0`）：大改动升第一段、阶段性更新升第二段、小改升第三段。
启动时会校验版本、补齐缺失的 `config_version`，并在写盘前备份。

启动时会把平台块收进插件目录：平台配置写入对应的 `platform.yaml`，
`models.yaml` 只保留 `plugins: auto` 或显式注册。用 `CONFIG_PLUGINIZE_ENABLED=false` 可关闭。
管理台「模型配置」页会自动列出这些平台文件，保存后先备份、再热更新。

## 安全边界

插件是受信任的 Python 代码，默认在网关进程内执行。只有持有管理密钥的管理员才能新增或激活插件。不要把 `/admin` 暴露到公网。