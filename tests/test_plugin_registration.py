"""平台配置内聚到插件目录的加载测试"""
import os

import pytest

from openai_proxy.core.config_loader import ConfigLoader
from openai_proxy.core.plugin_registry import PluginRegistry

PLUGIN = """
from openai_proxy.core.base_plugin import BasePlugin

class DemoPlugin(BasePlugin):
    PLUGIN_CLASS = "DemoPlugin"
    plugin_id = "demo"
    async def get_models(self, plugin_config=None):
        return ["model-a", "model-b"]
    async def health_check(self, plugin_config=None):
        return {"status": "healthy"}
"""

MANIFEST = """id: demo
version: "1.0.0"
plugin_api: 1
kind: api
entry: plugin.py
class: DemoPlugin
platform:
  name: demo-platform
  baseUrl: "https://api.example.com/v1"
  apiKey: "${EXAMPLE_API_KEY}"
  models: ["model-a"]
  timeout: 60
  weight: 2
  enabled: true
  args:
    model_list_url: "https://api.example.com/v1/models"
"""


def _env(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text(PLUGIN, encoding="utf-8")
    (seed / "demo.yaml").write_text(MANIFEST, encoding="utf-8")
    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins"))
    return seed, registry


@pytest.mark.unit
async def test_列表注册从插件目录读取平台配置(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMPLE_API_KEY", "example-key")
    _, registry = _env(tmp_path)
    config = tmp_path / "models.yaml"
    config.write_text("plugins:\n  - builtin.demo\n", encoding="utf-8")

    loader = ConfigLoader(str(config), registry=registry)
    snapshot = await loader.load_snapshot()

    assert "demo-platform" in snapshot.models
    assert [item.model for item in snapshot.models["demo-platform"]] == ["model-a", "model-b"]
    assert snapshot.platform_configs["demo-platform"]["weight"] == 2
    assert snapshot.platform_configs["demo-platform"]["plugin"]["args"]["model_list_url"].endswith("/models")


@pytest.mark.unit
async def test_对象注册可以覆盖平台名与字段(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMPLE_API_KEY", "example-key")
    _, registry = _env(tmp_path)
    config = tmp_path / "models.yaml"
    config.write_text(
        "plugins:\n  custom-name:\n    code: builtin.demo\n    enabled: false\n    weight: 9\n",
        encoding="utf-8",
    )

    loader = ConfigLoader(str(config), registry=registry)
    snapshot = await loader.load_snapshot()

    platform = snapshot.platform_configs["custom-name"]
    assert platform["enabled"] is False
    assert platform["weight"] == 9


@pytest.mark.unit
async def test_auto_注册只加载带_platform_段的插件(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMPLE_API_KEY", "example-key")
    seed, registry = _env(tmp_path)
    (seed / "plain.py").write_text(PLUGIN, encoding="utf-8")
    (seed / "plain.yaml").write_text(
        "id: plain\nversion: '1.0.0'\nclass: DemoPlugin\n", encoding="utf-8"
    )
    config = tmp_path / "models.yaml"
    config.write_text("plugins: auto\n", encoding="utf-8")

    loader = ConfigLoader(str(config), registry=registry)
    snapshot = await loader.load_snapshot()

    assert "demo-platform" in snapshot.models
    assert "plain" not in snapshot.models

@pytest.mark.unit
async def test_配置型插件没有代码也能注册静态平台(tmp_path):
    runtime = tmp_path / "data" / "plugins" / "builtin" / "static-demo"
    runtime.mkdir(parents=True)
    (runtime / "plugin.yaml").write_text("id: static-demo\nversion: '1.0.0'\nkind: static\n", encoding="utf-8")
    (runtime / "platform.yaml").write_text(
        "name: static-platform\nbaseUrl: https://api.example.com/v1\n"
        "apiKey: example-key\nmodels: [model-a]\n",
        encoding="utf-8",
    )
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(tmp_path / "data" / "plugins"))
    config = tmp_path / "models.yaml"
    config.write_text("plugins: [builtin.static-demo]\n", encoding="utf-8")

    snapshot = await ConfigLoader(str(config), registry=registry).load_snapshot()

    assert "static-platform" in snapshot.models
    assert [item.model for item in snapshot.models["static-platform"]] == ["model-a"]
    assert snapshot.platform_configs["static-platform"]["plugin"] is None
