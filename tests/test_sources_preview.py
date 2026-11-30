"""数据源预览接口测试"""
import asyncio
import os

import pytest
import yaml

from openai_proxy.core.config_loader import ConfigSnapshot
from openai_proxy.core.plugin_manager import PluginManager
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.sources.service import SourceService

PLUGIN = """
import asyncio
from openai_proxy.core.base_plugin import BasePlugin

class DemoPlugin(BasePlugin):
    PLUGIN_CLASS = "DemoPlugin"
    plugin_id = "demo"
    async def get_models(self, plugin_config=None):
        return ["model-a", "model-b"]
    async def health_check(self, plugin_config=None):
        return {"status": "healthy"}
"""

SLOW_PLUGIN = PLUGIN.replace(
    'return ["model-a", "model-b"]',
    'await asyncio.sleep(2)\n        return ["model-a"]',
)


class FakeConfigManager:
    def __init__(self, plugin_manager):
        self.plugin_manager = plugin_manager
        self.current = ConfigSnapshot()


def _write_dynamic(runtime, code=PLUGIN):
    target = os.path.join(runtime, "dynamic", "demo")
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, "plugin.py"), "w", encoding="utf-8") as handle:
        handle.write(code)
    with open(os.path.join(target, "plugin.yaml"), "w", encoding="utf-8") as handle:
        yaml.safe_dump({
            "id": "demo",
            "version": "1.0.0",
            "plugin_api": 1,
            "kind": "api",
            "entry": "plugin.py",
            "class": "DemoPlugin",
        }, handle)


def _service(tmp_path, code=PLUGIN):
    runtime = str(tmp_path / "data" / "plugins")
    _write_dynamic(runtime, code)
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=runtime)
    manager = PluginManager(registry=registry)
    return SourceService(FakeConfigManager(manager)), manager


@pytest.mark.unit
def test_数据源列表带模型清单与启用状态(tmp_path):
    """管理台「当前数据源」要展示平台是否启用及下面有哪些模型"""
    from openai_proxy.models import ModelConfig

    service, _ = _service(tmp_path)
    model = ModelConfig(
        name="example-platform|model-a",
        api_key="sk-test",
        base_url="https://api.example.com/v1",
        model="model-a",
        enabled=False,
    )
    service.config_manager.current = ConfigSnapshot(
        models={"example-platform": [model]},
        platform_configs={
            "example-platform": {"baseUrl": "https://api.example.com/v1", "enabled": False},
        },
    )

    items = service.list_sources()["items"]

    assert items[0]["platform"] == "example-platform"
    assert items[0]["enabled"] is False
    assert items[0]["model_count"] == 1
    assert items[0]["models"] == [{"name": "example-platform|model-a", "model": "model-a", "enabled": False}]


@pytest.mark.unit
async def test_预览成功且不注册实例(tmp_path):
    service, manager = _service(tmp_path)

    result = await service.preview({"code": "dynamic.demo", "timeout": 5})

    assert result["ok"] is True
    assert result["preview"]["model_count"] == 2
    assert manager.list_instances() == {}


@pytest.mark.unit
async def test_预览超时返回结构化错误(tmp_path):
    service, _ = _service(tmp_path, SLOW_PLUGIN)

    result = await service.preview({"code": "dynamic.demo", "timeout": 0.1})

    assert result["ok"] is False
    assert "超时" in result["preview"]["errors"][0]


@pytest.mark.unit
async def test_未知插件返回错误(tmp_path):
    service, _ = _service(tmp_path)

    result = await service.preview({"code": "dynamic.missing"})

    assert result["ok"] is False
    assert result["preview"]["errors"]


@pytest.mark.unit
async def test_静态校验通过(tmp_path):
    service, _ = _service(tmp_path)

    result = await service.validate({"code": "dynamic.demo"})

    assert result["ok"] is True
    assert result["describe"]["id"] == "demo"

@pytest.mark.unit
def test_build_services_accepts_runtime_settings(tmp_path):
    """服务装配层不能给子服务传不存在的参数（曾把 runtime= 传给 SourceService）"""
    from openai_proxy.service import OpenAIProxyService

    service = OpenAIProxyService(config_file=str(tmp_path / "models.yaml"))

    sources = service.build_sources_service()
    assert sources is service.build_sources_service()
    assert sources.list_sources()["items"] == []
    assert service.build_agent_service() is not None
