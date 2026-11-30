# 🤖 AI Model Gateway v2.0.0

![AI Model Gateway](docs/screenshots/agent-chat.png)

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.104+-green.svg)](https://fastapi.tiangolo.com/)
[![Version](https://img.shields.io/badge/version-2.0.0-blue.svg)](VERSION)

> **An AI model gateway you do not configure by hand**: deploy it, add the first platform in the admin UI, then let the Agent handle the rest through conversation.
>
> **不用手写配置的 AI 模型网关**：部署后打开管理台添加第一个平台，之后的平台、插件、透传路由都交给 Agent 对话完成。

💡 v2.0.0 configuration principle: **the files still exist, but you do not have to write them**.
Platforms live in plugin directories, each passthrough route has its own file, and runtime settings
are changed from the admin UI or by the Agent. Every write is previewed, confirmed and backed up.

🌐 Languages: [中文](README.md) | [English](README_EN.md)

**[🚀 Deploy](#-deploy)** · **[🎛️ First-run setup](#-first-run-setup)** · **[🤖 Agent](#-agent)** · **[📖 Docs](#-docs)**

---

## 🚀 Deploy

### Option 1: Docker (recommended)

```bash
git clone https://github.com/tfwcn/ai-model-gateway.git
cd ai-model-gateway

cp .env.example .env
# Edit .env: at least set GATEWAY_API_KEY (admin password)
# Platform keys can stay empty; the first-run dialog will ask for them

touch models.yaml          # Start empty; the admin UI adds the first platform
docker compose up -d --build
```

Open the admin UI:

```text
http://localhost:8000/admin/ui/
```

### Option 2: Bare metal

```bash
git clone https://github.com/tfwcn/ai-model-gateway.git
cd ai-model-gateway

cp .env.example .env
# Edit .env and set GATEWAY_API_KEY
bash start.sh
```

`start.sh` prepares Python / Node dependencies, builds the admin UI, prepares Playwright and
Redis, then starts the service. Common flags:

```bash
bash start.sh --port 8000          # custom port
bash start.sh --rebuild-frontend   # force rebuild the admin UI
bash start.sh --skip-install       # skip system dependency installation
ENV_FILE=/etc/gateway.env bash start.sh
```

### Health check

```bash
curl http://localhost:8000/health
# {"status":"healthy", ...}

curl http://localhost:8000/v1/models
```

- Admin UI: `http://localhost:8000/admin/ui/`
- Admin key: `GATEWAY_API_KEY` from `.env`
- Without an admin key: the startup log prints a temporary key and writes it to `data/admin_temp_key.json`
- The temporary key only protects `/admin/*` and `/metrics`; it rotates on restart

### Data layout

Everything is created on first start:

```text
data/
├── plugins/                 # plugins and platform configs
│   ├── builtin/             # built-in plugins copied from plugin/ at startup
│   ├── dynamic/             # plugin drafts written by the Agent
│   └── config/<platform>/   # platform.yaml + plugin.yaml per platform
├── passthrough/             # one YAML file per passthrough route
├── config_backups/          # automatic backups before every config write
├── audit.db                 # audit and usage data
└── agent.db                 # Agent sessions
```

> `models.yaml` only keeps `plugins: auto`, the `agent` alias and the `runtime:` section.
> Platform connection details are not stored there, and you do not have to write them.

---

## 🎛️ First-run setup

On the first start, `models.yaml` is empty and the admin UI shows the "Add your first platform" dialog:

![First-run setup](docs/screenshots/first-run.png)

Four fields are enough:

| Field | Description | Example |
| --- | --- | --- |
| Platform name | A name you choose; used for routing later | `example-platform` |
| baseUrl | OpenAI-compatible endpoint prefix, usually ending at `/v1` | `https://api.example.com/v1` |
| model | One working model to start with | `model-a` |
| apiKey | Upstream credential; stored only in the encrypted secret store | `sk-...` |

After clicking "Save and start":

1. The platform config is written to `data/plugins/config/<platform>/platform.yaml`
2. The key goes into the encrypted secret store; the file keeps only a `${secret:NAME}` reference
3. `models.yaml` enables `plugins: auto` and adds the `agent` alias
4. The config hot-reloads; no restart needed

The platform then appears on the "Model config" page. Add models, adjust weights or timeouts
from the UI, or simply ask the Agent.

> Existing deployments with `models.yaml` / platform configs do not need to re-initialize.

---

## 🤖 Agent

Open "AI data source assistant" and describe what you need. The Agent will:

1. Probe the endpoint and read the model list
2. Write a plugin draft
3. Run a dry-run preview
4. Create a **pending action**
5. Write to disk only after you approve it

![Agent conversation](docs/screenshots/agent-chat.png)

### Example

```text
You: Connect an OpenAI-compatible endpoint: https://api.example.com/v1,
     the model list is at /models, use EXAMPLE_PLATFORM_API_KEY.

Agent: I checked the endpoint: HTTP 200, 2 models found.
       A pending action is ready; approving it writes the platform config and hot-reloads.
```

Approve to apply; reject to leave everything unchanged.

### What the Agent can manage

| Area | Confirmation required |
| --- | --- |
| Read platforms, models, passthrough routes, full config | No |
| Probe endpoints, validate plugins, dry-run, test models | No |
| Add / disable / remove platforms | **Yes** |
| Change aliases, audit / agent / runtime settings | **Yes** |
| Create / update / delete passthrough routes | **Yes** |
| Edit production plugin files | **Yes** |
| Create dynamic plugin drafts | No (drafts are not active) |
| Roll back config | **Yes** (current content is backed up first) |

### Safety boundaries

- Every config write becomes a pending action; nothing is written before approval
- Secrets are never returned in plaintext; only names and whether they are set
- Every write is backed up and can be rolled back from the admin UI
- Editing production plugins (`builtin/`, `config/`, `market/`) requires confirmation;
  only `dynamic/` drafts can be edited directly
- The Agent cannot modify core code and cannot restart the service itself
- Conversations have no turn or duration limit; click "Stop" when you are done

---

## 📖 Docs

- [Deployment and configuration](docs/CONFIGURATION_GUIDE.md)
- [AI data source assistant](docs/AGENT.md)
- [Admin UI](docs/ADMIN_UI.md)
- [Plugin architecture](docs/PLUGIN_ARCHITECTURE.md)
- [Hot-reload watchdog](docs/WATCHDOG.md)
- [Audit and usage](docs/AUDIT.md)
- [Monitoring](docs/MONITORING.md)
- [CLI](docs/CONFIG_CLI.md)

---

## 📄 License

[MIT](LICENSE)

## 🙏 Thanks

Thanks to all contributors and to the platforms and open-source projects that provide
OpenAI-compatible APIs.
