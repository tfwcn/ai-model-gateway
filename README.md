# 🤖 AI Model Gateway v2.0.0

![AI Model Gateway](docs/screenshots/agent-chat.png)

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.104+-green.svg)](https://fastapi.tiangolo.com/)
[![Version](https://img.shields.io/badge/version-2.0.0-blue.svg)](VERSION)

> **不用手写配置的 AI 模型网关**：部署后打开管理台添加第一个平台，之后的平台、插件、透传路由都交给 Agent 对话完成。
>
> **AI Model Gateway without hand-written config**: deploy, add the first platform in the admin UI, then let the Agent handle the rest through conversation.

💡 v2.0.0 的配置原则：**配置文件仍然存在，但你不需要手写**。平台配置在插件目录，
透传路由一条一个文件，运行参数由管理台或 Agent 修改；所有写操作先预演、再确认、写前备份。

🌐 Languages: [中文](README.md) | [English](README_EN.md)

**[🚀 部署](#-部署)** · **[🎛️ 首次配置](#-首次配置)** · **[🤖 Agent 交互](#-agent-交互)** · **[📖 文档](#-文档)**

---

## 🚀 部署

### 方式一：Docker（推荐）

```bash
git clone https://github.com/tfwcn/ai-model-gateway.git
cd ai-model-gateway

cp .env.example .env
# 编辑 .env：至少设置 GATEWAY_API_KEY（管理台密码）
# 平台密钥可以先留空，首次配置时再填

touch models.yaml          # 首启为空配置，由管理台引导添加第一个平台
docker compose up -d --build
```

打开管理台：

```text
http://localhost:8000/admin/ui/
```

### 方式二：裸机 / 服务器

```bash
git clone https://github.com/tfwcn/ai-model-gateway.git
cd ai-model-gateway

cp .env.example .env
# 编辑 .env，设置 GATEWAY_API_KEY
bash start.sh
```

`start.sh` 会自动准备 Python / Node 依赖、构建管理台、准备 Playwright 与 Redis，
最后启动服务。常用参数：

```bash
bash start.sh --port 8000          # 指定端口
bash start.sh --rebuild-frontend   # 强制重建管理台
bash start.sh --skip-install       # 跳过系统依赖安装
ENV_FILE=/etc/gateway.env bash start.sh
```

### 部署检查

```bash
curl http://localhost:8000/health
# {"status":"healthy", ...}

curl http://localhost:8000/v1/models
```

- 管理台地址：`http://localhost:8000/admin/ui/`
- 管理密钥：`.env` 里的 `GATEWAY_API_KEY`
- 没有设置管理密钥时：启动日志会打印临时密钥，同时写入 `data/admin_temp_key.json`
- 临时密钥只用于 `/admin/*` 与 `/metrics`，服务重启后自动轮换

### 数据目录

首次启动会自动创建，不需要手工准备：

```text
data/
├── plugins/                 # 插件与平台配置
│   ├── builtin/             # 内置插件（启动时从 plugin/ 复制）
│   ├── dynamic/             # Agent 写的插件草稿
│   └── config/<平台>/       # 平台配置：platform.yaml + plugin.yaml
├── passthrough/             # 透传路由：一条路由一个 yaml
├── config_backups/          # 写配置前的自动备份
├── audit.db                 # 审计与用量
└── agent.db                 # Agent 会话
```

> `models.yaml` 只保留 `plugins: auto`、`agent` 别名和 `runtime:` 运行参数；
> 平台连接信息不写在这里，也不用手写。

---

## 🎛️ 首次配置

首次启动时 `models.yaml` 为空，管理台会弹出「添加第一个平台」：

![首次配置](docs/screenshots/first-run.png)

填写四项即可：

| 字段 | 说明 | 示例 |
| --- | --- | --- |
| 平台名 | 自己起一个名字，后续用它路由 | `example-platform` |
| baseUrl | OpenAI 兼容接口前缀，一般写到 `/v1` | `https://api.example.com/v1` |
| model | 先填一个可用模型 | `model-a` |
| apiKey | 上游密钥；只写入加密密钥库 | `sk-...` |

点击「保存并开始」后，系统会自动完成：

1. 平台配置写入 `data/plugins/config/<平台>/platform.yaml`
2. 密钥写入加密密钥库，配置文件里只保留 `${secret:NAME}` 引用
3. `models.yaml` 打开 `plugins: auto`，并写入 `agent` 别名
4. 热重载，不需要重启服务

之后管理台「模型配置」页会显示这个平台；需要新增模型、改权重、改超时，直接在页面上改，
或者对 Agent 说一句即可。

> 已经有 `models.yaml` / 平台配置的环境，不需要重新初始化；启动后直接进管理台。

---

## 🤖 Agent 交互

打开「AI 数据源助手」页，用对话描述需求。Agent 会：

1. 探测接口、读取模型列表
2. 编写插件草稿
3. dry-run 预览
4. 生成**待确认动作**
5. 你点「批准」后才写盘并热加载

![Agent 对话](docs/screenshots/agent-chat.png)

### 示例

```text
你：帮我接入一个 OpenAI 兼容接口：https://api.example.com/v1，
    模型列表在 /models，密钥用环境变量 EXAMPLE_PLATFORM_API_KEY。

Agent：我检查了接口，返回 200，包含 2 个模型。
       已生成待确认动作，确认后写入平台配置并热重载。
```

点「批准」后平台生效；点「拒绝」什么都不改。

### Agent 能管理什么

| 范围 | 是否需要确认 |
| --- | --- |
| 查看平台、模型、透传路由、整份配置 | 否 |
| 探测接口、校验插件、dry-run 预览、测试模型 | 否 |
| 新增平台 / 停用 / 删除 | **是** |
| 修改别名、audit / agent / runtime 配置 | **是** |
| 新增 / 修改 / 删除透传路由 | **是** |
| 修改线上插件文件 | **是** |
| 新建动态插件草稿 | 否（草稿不生效） |
| 回滚配置 | **是**（回滚前先备份当前内容） |

### 安全边界

- 所有会写配置的动作都进入「待确认动作」，批准前不落盘
- 密钥只显示名称与是否已设置，**永不返回明文**
- 写盘前自动备份，可随时在「备份与回滚」页撤销
- 线上插件文件（`builtin/`、`config/`、`market/`）的编辑需要确认；
  只有 `dynamic/` 草稿可以直接改
- Agent 不能改核心代码，也不能自己重启服务
- 对话不限制轮次和总时长，需要结束时点「停止」

---

## 📖 文档

- [部署与配置](docs/CONFIGURATION_GUIDE.md)
- [AI 数据源助手](docs/AGENT.md)
- [管理台使用](docs/ADMIN_UI.md)
- [插件架构](docs/PLUGIN_ARCHITECTURE.md)
- [热更新看门狗](docs/WATCHDOG.md)
- [审计与用量](docs/AUDIT.md)
- [监控指标](docs/MONITORING.md)
- [命令行工具](docs/CONFIG_CLI.md)

---

## 📄 许可证

[MIT](LICENSE)

## 🙏 致谢

感谢所有贡献者，以及提供 OpenAI 兼容接口的平台与开源项目。
