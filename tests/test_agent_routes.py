"""Agent 管理接口冒烟测试"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openai_proxy.agent.routes import build_agent_router
from openai_proxy.agent.service import AgentService
from openai_proxy.core.config_loader import ConfigSnapshot
from openai_proxy.core.plugin_manager import PluginManager
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.secrets.store import SecretStore


class FakeConfigManager:
    def __init__(self, plugin_manager):
        self.plugin_manager = plugin_manager
        self.current = ConfigSnapshot(
            all_aliases={"agent": ["bootstrap|model-a"]},
            agent={"model": "agent"},
            version="v1",
        )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "agent.db"))
    monkeypatch.setenv("API_KEYS_ENCRYPTION_KEY", "example-secret")
    registry = PluginRegistry(
        seed_dir=str(tmp_path / "plugin"),
        runtime_dir=str(tmp_path / "data" / "plugins"),
    )
    agent = AgentService(
        config_manager=FakeConfigManager(PluginManager(registry=registry)),
        config_service_provider=lambda: None,
        source_service_provider=lambda: None,
        secret_store=SecretStore(db_path=str(tmp_path / "secrets.db")),
        failover_provider=lambda: None,
    )
    app = FastAPI()
    app.include_router(build_agent_router(lambda: agent))
    yield TestClient(app)
    agent.store.close()


@pytest.mark.unit
def test_状态与设置(client):
    status = client.get("/admin/agent/status")
    assert status.status_code == 200
    assert status.json()["settings"]["model"] == "agent"

    settings = client.get("/admin/agent/settings")
    assert settings.status_code == 200
    assert settings.json()["selectors"]


@pytest.mark.unit
def test_会话创建与读取(client):
    created = client.post("/admin/agent/sessions", json={"title": "测试"})
    assert created.status_code == 200
    session_id = created.json()["id"]

    listed = client.get("/admin/agent/sessions")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["id"] == session_id

    detail = client.get(f"/admin/agent/sessions/{session_id}")
    assert detail.status_code == 200
    assert detail.json()["title"] == "测试"


@pytest.mark.unit
def test_技能列表(client):
    result = client.get("/admin/agent/skills")
    assert result.status_code == 200
    assert result.json()["items"]

@pytest.mark.unit
def test_会话列表分页(client):
    for index in range(3):
        client.post("/admin/agent/sessions", json={"title": f"会话 {index}"})

    page = client.get("/admin/agent/sessions?limit=2&offset=0").json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert page["limit"] == 2

    second = client.get("/admin/agent/sessions?limit=2&offset=2").json()
    assert len(second["items"]) == 1
