"""Agent 工具测试"""
import json
import os

import pytest

from openai_proxy.agent.pending import PendingManager
from openai_proxy.agent.skills import SkillRegistry
from openai_proxy.agent.tools import AgentToolbox, _assert_probe_allowed
from openai_proxy.core.config_loader import ConfigSnapshot
from openai_proxy.core.plugin_manager import PluginManager
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.secrets.store import SecretStore
from openai_proxy.sources.service import SourceService

PLUGIN = """
from openai_proxy.core.base_plugin import BasePlugin

class DemoPlugin(BasePlugin):
    PLUGIN_CLASS = "DemoPlugin"
    plugin_id = "demo"
    async def get_models(self, plugin_config=None):
        return ["model-a"]
    async def health_check(self, plugin_config=None):
        return {"status": "healthy"}
"""


class FakeConfigManager:
    def __init__(self, plugin_manager, config_file="models.yaml"):
        self.plugin_manager = plugin_manager
        self.config_file = config_file
        self.current = ConfigSnapshot(
            all_aliases={"agent": ["bootstrap|model-a"]},
            platform_configs={
                "bootstrap": {"baseUrl": "https://api.example.com/v1", "apiKey": "x"},
            },
            version="v1",
        )


class FakeConfigService:
    def __init__(self):
        self.calls = []

    def write(self, ops, version=None, note="", reload=True):
        self.calls.append({"ops": ops, "version": version, "note": note, "reload": reload})
        return {"reloaded": True, "needs_restart": False, "changes": ops}

    def backups(self):
        return {"items": [{"name": "models.yaml.20260101T000000Z.bak"}]}

    def rollback(self, name, reload=True):
        return {"rolled_back_to": name, "reloaded": reload}


@pytest.fixture
def toolbox(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEYS_ENCRYPTION_KEY", "example-secret")
    runtime = str(tmp_path / "data" / "plugins")
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=runtime)
    manager = PluginManager(registry=registry)
    config_file = tmp_path / "models.yaml"
    config_file.write_text(
        "runtime:\n  server:\n    port: 8000\naudit:\n  retention_days: 30\n",
        encoding="utf-8",
    )
    config_manager = FakeConfigManager(manager, config_file=str(config_file))
    secret_store = SecretStore(db_path=str(tmp_path / "secrets.db"))
    pending = PendingManager()
    skills_root = tmp_path / "skills" / "demo"
    skills_root.mkdir(parents=True)
    (skills_root / "SKILL.md").write_text(
        "---\nname: demo\ndescription: 示例\n---\n正文内容\n", encoding="utf-8"
    )
    skills = SkillRegistry(str(tmp_path / "skills"))
    service = SourceService(config_manager)
    from openai_proxy.passthrough.files import PassthroughFileStore

    passthrough_dir = tmp_path / "data" / "passthrough"
    passthrough_dir.mkdir(parents=True)
    (passthrough_dir / "example-service.yaml").write_text(
        "description: 示例路由\nupstream: https://api.example.com/v1\n", encoding="utf-8"
    )
    passthrough_store = PassthroughFileStore(
        directory=str(passthrough_dir), backup_dir=str(tmp_path / "backups")
    )
    box = AgentToolbox(
        config_manager=config_manager,
        config_service_provider=lambda: FakeConfigService(),
        source_service_provider=lambda: service,
        secret_store=secret_store,
        pending=pending,
        skills=skills,
        passthrough_store_provider=lambda: passthrough_store,
    )
    return box, config_manager, secret_store, pending


@pytest.mark.unit
async def test_plugin_write_写入动态目录(toolbox, tmp_path):
    box, _, _, _ = toolbox
    result = await box.execute("plugin_write", {
        "platform": "demo",
        "code": PLUGIN,
        "class_name": "DemoPlugin",
    })
    data = json.loads(result)

    assert data["ok"] is True
    assert data["code"] == "dynamic.demo"
    assert os.path.isfile(os.path.join(data["path"], "plugin.py"))
    assert os.path.isfile(os.path.join(data["path"], "plugin.yaml"))


@pytest.mark.unit
async def test_validate_and_preview(toolbox):
    box, _, _, _ = toolbox
    await box.execute("plugin_write", {
        "platform": "demo", "code": PLUGIN, "class_name": "DemoPlugin",
    })

    validated = json.loads(await box.execute("plugin_validate", {"code": "dynamic.demo"}))
    previewed = json.loads(await box.execute("plugin_preview", {"code": "dynamic.demo"}))

    assert validated["ok"] is True
    assert previewed["ok"] is True
    assert previewed["preview"]["model_count"] == 1


@pytest.mark.unit
async def test_source_activate_只生成待确认动作(toolbox):
    box, _, _, pending = toolbox
    await box.execute("plugin_write", {
        "platform": "demo", "code": PLUGIN, "class_name": "DemoPlugin",
    })

    result = json.loads(await box.execute("source_activate", {
        "platform": "demo",
        "code": "dynamic.demo",
        "base_url": "https://api.example.com/v1",
        "api_key_secret": "EXAMPLE_API_KEY",
        "alias": "agent",
    }))

    assert result["ok"] is True
    assert result["status"] == "pending_confirmation"
    assert result["missing_secrets"] == ["EXAMPLE_API_KEY"]
    assert len(pending.list()) == 1
    ops = pending.list()[0]["payload"]["ops"]
    assert ops[0]["op"] == "add_platform"
    assert ops[0]["config"]["plugin"]["code"] == "dynamic.demo"
    assert ops[-1]["op"] == "set_alias_selectors"


@pytest.mark.unit
async def test_secrets_request(toolbox):
    box, _, _, pending = toolbox
    result = json.loads(await box.execute("secrets_request", {
        "names": ["EXAMPLE_API_KEY"], "reason": "需要鉴权",
    }))
    assert result["status"] == "pending_confirmation"
    assert pending.list()[0]["kind"] == "secret_input"


@pytest.mark.unit
async def test_skill_load(toolbox):
    box, _, _, _ = toolbox
    result = json.loads(await box.execute("skill_load", {"name": "demo"}))
    assert result["ok"] is True
    assert "正文内容" in result["body"]


@pytest.mark.unit
async def test_默认禁止探测内网():
    with pytest.raises(ValueError):
        await _assert_probe_allowed("http://127.0.0.1:8000/v1/models")

@pytest.mark.unit
async def test_内聚平台配置注册而不是写整块平台(toolbox):
    box, _, _, pending = toolbox
    await box.execute("plugin_write", {
        "platform": "demo",
        "code": PLUGIN,
        "class_name": "DemoPlugin",
        "platform_config": {
            "baseUrl": "https://api.example.com/v1",
            "apiKey": "${secret:EXAMPLE_API_KEY}",
            "models": ["model-a"],
            "timeout": 60,
        },
    })

    result = json.loads(await box.execute("source_activate", {
        "platform": "demo",
        "code": "dynamic.demo",
        "alias": "agent",
    }))

    assert result["status"] == "pending_confirmation"
    ops = pending.list()[0]["payload"]["ops"]
    assert ops[0]["op"] == "set_plugin_registration"
    assert ops[0]["platform"] == "demo"
    assert ops[0]["code"] == "dynamic.demo"
    assert result["missing_secrets"] == ["EXAMPLE_API_KEY"]


@pytest.mark.unit
async def test_toolbox_只暴露一个入口(toolbox):
    box, _, _, _ = toolbox
    defs = box.definitions()
    assert len(defs) == 1
    assert defs[0]["function"]["name"] == "toolbox"


@pytest.mark.unit
async def test_toolbox_目录搜索与查看(toolbox):
    box, _, _, _ = toolbox
    root = json.loads(await box.execute("toolbox", {"action": "list"}))
    assert root["ok"] is True
    assert "plugin" in root["text"]

    found = json.loads(await box.execute("toolbox", {"action": "search", "keyword": "edit"}))
    assert "plugin/edit" in found["text"]

    shown = json.loads(await box.execute("toolbox", {"action": "show", "name": "plugin/edit"}))
    assert shown["ok"] is True
    assert "old_string" in shown["schema"]


@pytest.mark.unit
async def test_toolbox_call(toolbox):
    box, _, _, _ = toolbox
    result = json.loads(await box.execute("toolbox", {
        "action": "call",
        "name": "sources/list",
        "args": {},
    }))
    assert result["ok"] is True
    assert result["tool"] == "sources/list"


@pytest.mark.unit
async def test_plugin_read_and_edit(toolbox):
    box, _, _, _ = toolbox
    await box.execute("plugin_write", {
        "platform": "demo", "code": PLUGIN, "class_name": "DemoPlugin",
    })

    read = json.loads(await box.execute("toolbox", {
        "action": "call", "name": "plugin/read",
        "args": {"platform": "demo", "path": "plugin.py"},
    }))
    assert read["ok"] is True
    assert "class DemoPlugin" in read["result"]["content"]

    edited = json.loads(await box.execute("toolbox", {
        "action": "call", "name": "plugin/edit",
        "args": {
            "platform": "demo", "path": "plugin.py",
            "old_string": "return [\"model-a\"]",
            "new_string": "return [\"model-a\", \"model-b\"]",
        },
    }))
    assert edited["ok"] is True
    assert edited["result"]["replaced"] == 1

    read2 = json.loads(await box.execute("toolbox", {
        "action": "call", "name": "plugin/read",
        "args": {"platform": "demo", "path": "plugin.py"},
    }))
    assert "model-b" in read2["result"]["content"]


@pytest.mark.unit
async def test_plugin_edit_拒绝路径逃逸(toolbox):
    box, _, _, _ = toolbox
    await box.execute("plugin_write", {
        "platform": "demo", "code": PLUGIN, "class_name": "DemoPlugin",
    })
    result = json.loads(await box.execute("toolbox", {
        "action": "call", "name": "plugin/edit",
        "args": {
            "platform": "demo", "path": "../escape.py",
            "old_string": "a", "new_string": "b",
        },
    }))
    assert result["ok"] is False
    assert "不能超出插件目录" in result["result"]["error"]


@pytest.mark.unit
async def test_skills_文件变化自动重载(toolbox, tmp_path):
    box, _, _, _ = toolbox
    skill_file = tmp_path / "skills" / "demo" / "SKILL.md"
    skill_file.write_text(
        "---\nname: demo\ndescription: 新描述\n---\n新的正文\n",
        encoding="utf-8",
    )
    result = json.loads(await box.execute("skill_load", {"name": "demo"}))
    assert result["ok"] is True
    assert "新的正文" in result["body"]



@pytest.mark.unit
async def test_config_read_and_backups(toolbox):
    box, _, _, _ = toolbox
    read = json.loads(await box.execute("config_read", {}))
    assert read["ok"] is True
    assert read["runtime"]["server"]["port"] == 8000
    assert read["audit"]["retention_days"] == 30

    backups = json.loads(await box.execute("config_backups", {}))
    assert backups["ok"] is True
    assert backups["items"][0]["name"].endswith(".bak")


@pytest.mark.unit
async def test_settings_set_only_creates_pending_action(toolbox):
    box, _, _, pending = toolbox
    result = json.loads(await box.execute("settings_set", {
        "scope": "runtime", "field": "server.port", "value": 9000,
    }))

    assert result["status"] == "pending_confirmation"
    op = pending.list()[0]["payload"]["ops"][0]
    assert op == {"op": "set_runtime_field", "field": "server.port", "value": 9000}


@pytest.mark.unit
async def test_config_rollback_is_pending(toolbox):
    box, _, _, pending = toolbox
    result = json.loads(await box.execute("config_rollback", {"name": "models.yaml.20260101T000000Z.bak"}))
    assert result["status"] == "pending_confirmation"
    assert pending.list()[0]["kind"] == "config_rollback"


@pytest.mark.unit
async def test_passthrough_tools_read_and_stage(toolbox):
    box, _, _, pending = toolbox
    listed = json.loads(await box.execute("passthrough_list", {}))
    assert listed["items"][0]["view"]["description"] == "示例路由"

    got = json.loads(await box.execute("passthrough_get", {"name": "example-service"}))
    assert got["ok"] is True

    applied = json.loads(await box.execute("passthrough_apply", {
        "name": "example-service",
        "ops": [{"op": "set_passthrough_field", "name": "example-service", "field": "description", "value": "改过"}],
        "version": got["version"],
    }))
    assert applied["status"] == "pending_confirmation"
    assert pending.list()[0]["kind"] == "passthrough_apply"


@pytest.mark.unit
async def test_线上插件编辑需要确认(toolbox, tmp_path):
    box, _, _, pending = toolbox
    target = tmp_path / "data" / "plugins" / "config" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.yaml").write_text("id: demo\nversion: 1.0.0\n", encoding="utf-8")
    (target / "platform.yaml").write_text("description: old\n", encoding="utf-8")

    result = json.loads(await box.execute("plugin_edit", {
        "platform": "demo", "path": "platform.yaml",
        "old_string": "old", "new_string": "new",
    }))

    assert result["status"] == "pending_confirmation"
    assert pending.list()[0]["kind"] == "plugin_edit"
    assert (target / "platform.yaml").read_text(encoding="utf-8") == "description: old\n"
