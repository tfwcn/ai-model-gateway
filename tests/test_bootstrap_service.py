"""首次启动引导测试

首启的 LLM 配置不再单独记录：它就是一个普通插件平台。
"""
import pytest

from openai_proxy.agent.config import AgentSettings
from openai_proxy.bootstrap.service import BootstrapService
from openai_proxy.core.config_loader import ConfigLoader
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.secrets.store import SecretStore


def _registry(tmp_path):
    return PluginRegistry(
        seed_dir=str(tmp_path / "plugin"),
        runtime_dir=str(tmp_path / "data" / "plugins"),
    )


def _service(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEYS_ENCRYPTION_KEY", "example-secret")
    calls = []
    service = BootstrapService(
        config_file=str(tmp_path / "models.yaml"),
        secret_store=SecretStore(db_path=str(tmp_path / "secrets.db")),
        backup_dir=str(tmp_path / "backups"),
        reload_callback=lambda: calls.append(True) or {"reloaded": True},
        registry=_registry(tmp_path),
    )
    return service, calls


@pytest.mark.unit
async def test_首次写入插件平台与别名(tmp_path, monkeypatch):
    service, calls = _service(tmp_path, monkeypatch)
    config = tmp_path / "models.yaml"

    assert service.status()["configured"] is False
    result = service.configure(
        "https://api.example.com/v1", "model-a", "value-a", alias="agent"
    )

    assert result["ok"] is True
    assert result["code"] == "config.bootstrap"
    assert result["secret"]
    assert calls == [True]

    platform_file = tmp_path / "data" / "plugins" / "config" / "bootstrap" / "platform.yaml"
    manifest_file = platform_file.with_name("plugin.yaml")
    platform_text = platform_file.read_text(encoding="utf-8")
    assert "${secret:" in platform_text
    assert "value-a" not in platform_text
    assert "bootstrap: true" not in platform_text
    assert manifest_file.is_file()

    # models.yaml 只留自动发现与别名，不再内联平台
    catalog = config.read_text(encoding="utf-8")
    assert "plugins: auto" in catalog
    assert "baseUrl:" not in catalog
    assert "all_aliases:" in catalog
    assert service.status()["configured"] is True
    assert service.status()["plugin_platform_count"] == 1

    snapshot = await ConfigLoader(str(config), registry=_registry(tmp_path)).load_snapshot()
    assert "bootstrap" in snapshot.models
    assert snapshot.all_aliases["agent"] == ["bootstrap|model-a"]
    settings = AgentSettings.from_snapshot(snapshot)
    assert settings.model == "agent"


@pytest.mark.unit
def test_重复配置会更新而不是重复写(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, monkeypatch)
    config = tmp_path / "models.yaml"
    platform_file = tmp_path / "data" / "plugins" / "config" / "bootstrap" / "platform.yaml"

    service.configure("https://api.example.com/v1", "model-a", "value-a")
    service.configure("https://api.example.com/v2", "model-b", "value-b")

    platform_text = platform_file.read_text(encoding="utf-8")
    catalog = config.read_text(encoding="utf-8")
    assert platform_text.count("baseUrl:") == 1
    assert "model-a" in platform_text and "model-b" in platform_text
    assert catalog.count("plugins:") == 1


@pytest.mark.unit
async def test_不填密钥也作为普通平台加载(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, monkeypatch)

    service.configure("https://api.example.com/v1", "model-a", "", platform="local-model")

    manifest = (tmp_path / "data" / "plugins" / "config" / "local-model" / "plugin.yaml").read_text(encoding="utf-8")
    assert "requires_api_key: false" in manifest
    snapshot = await ConfigLoader(
        str(tmp_path / "models.yaml"), registry=_registry(tmp_path)
    ).load_snapshot()
    assert "local-model" in snapshot.models


@pytest.mark.unit
def test_非法地址被拒绝(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        service.configure("ftp://example.com", "model-a")


@pytest.mark.unit
def test_首启接口(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from openai_proxy.bootstrap.routes import build_bootstrap_router

    service, _ = _service(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(build_bootstrap_router(lambda: service))
    client = TestClient(app)

    assert client.get("/admin/bootstrap/status").json()["configured"] is False
    response = client.post("/admin/bootstrap", json={
        "base_url": "https://api.example.com/v1",
        "model": "model-a",
        "api_key": "value-a",
    })
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["code"] == "config.bootstrap"
    assert client.get("/admin/bootstrap/status").json()["configured"] is True


@pytest.mark.unit
async def test_没有配置也允许空启动(tmp_path, monkeypatch):
    config = tmp_path / "missing.yaml"
    snapshot = await ConfigLoader(str(config), registry=_registry(tmp_path)).load_snapshot()
    assert snapshot.models == {}


@pytest.mark.unit
async def test_严格启动模式拒绝缺失配置(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_STRICT_STARTUP", "true")
    config = tmp_path / "missing.yaml"
    with pytest.raises(FileNotFoundError):
        await ConfigLoader(str(config), registry=_registry(tmp_path)).load_snapshot()

