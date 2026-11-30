"""运行时配置优先级测试"""
import pytest

from openai_proxy.config_store.document import ConfigDocument
from openai_proxy.runtime_settings import RuntimeSettings


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.mark.unit
def test_models_yaml_优先于环境变量(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_UI_ENABLED", "false")
    config = _write(tmp_path / "models.yaml", """
runtime:
  admin_ui:
    enabled: true
  api:
    config_enabled: false
""")

    settings = RuntimeSettings.from_file(config)

    assert settings.get("admin_ui.enabled") is True
    assert settings.get("api.config_enabled") is False


@pytest.mark.unit
def test_环境变量通过_yaml_占位符展开(tmp_path, monkeypatch):
    monkeypatch.setenv("PORT", "9999")
    monkeypatch.setenv("WATCHDOG_INTERVAL", "7")
    config = _write(tmp_path / "models.yaml", """
runtime:
  server:
    port: ${PORT:-8000}
  watcher:
    watchdog_interval: ${WATCHDOG_INTERVAL:-2}
""")

    settings = RuntimeSettings.from_file(config)

    assert settings.get("server.port") == 9999
    assert settings.get("watcher.watchdog_interval") == 7


@pytest.mark.unit
def test_没有写占位符时不读环境变量(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCHDOG_INTERVAL", "7")
    monkeypatch.setenv("SERVICE_RESTART_ENABLED", "false")
    config = _write(tmp_path / "models.yaml", "config_version: 2.0.0\n")

    settings = RuntimeSettings.from_file(config)

    assert settings.get("watcher.watchdog_interval") == 2
    assert settings.get("restart.enabled") is True


@pytest.mark.unit
def test_runtime_不会被当成平台(tmp_path):
    config = _write(tmp_path / "models.yaml", """
config_version: 2.0.0
runtime:
  admin_ui:
    enabled: true
example-platform:
  baseUrl: https://api.example.com/v1
  apiKey: ${EXAMPLE_PLATFORM_API_KEY}
  models:
  - model-a
""")

    document = ConfigDocument.load(config)

    assert list(document.platforms) == ["example-platform"]
    assert document.runtime["admin_ui"]["enabled"] is True
    assert document.errors() == []