"""平台配置文件读写测试

平台配置内聚在插件目录的 platform.yaml；这里验证：
- 自动发现，不需要注册
- 补丁只作用于当前平台
- 写盘前备份、版本冲突可发现
"""
import os

import pytest
import yaml

from openai_proxy.config_store.service import ConfigConflict
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.sources.platform_files import PlatformFileStore

PLATFORM = """name: example-platform
baseUrl: https://api.example.com/v1
apiKey: ${EXAMPLE_PLATFORM_API_KEY}
models:
- model-a
timeout: 30
"""


def _store(tmp_path):
    runtime = tmp_path / "data" / "plugins"
    directory = runtime / "config" / "example-platform"
    directory.mkdir(parents=True)
    (directory / "plugin.yaml").write_text(
        yaml.safe_dump({
            "id": "example-platform",
            "version": "1.0.0",
            "plugin_api": 1,
            "kind": "static",
            "entry": "",
            "class": "",
        }),
        encoding="utf-8",
    )
    platform_file = directory / "platform.yaml"
    platform_file.write_text(PLATFORM, encoding="utf-8")
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(runtime))
    return PlatformFileStore(registry, backup_dir=str(tmp_path / "backups")), platform_file


@pytest.mark.unit
def test_平台文件自动发现(tmp_path):
    store, _ = _store(tmp_path)

    items = store.list()["items"]

    assert [item["name"] for item in items] == ["example-platform"]
    assert items[0]["view"]["baseUrl"] == "https://api.example.com/v1"
    assert items[0]["view"]["models"][0]["name"] == "model-a"


@pytest.mark.unit
def test_保存平台字段并备份(tmp_path):
    store, platform_file = _store(tmp_path)

    result = store.apply("example-platform", [
        {"op": "set_platform_field", "platform": "example-platform", "field": "timeout", "value": 60},
    ])

    assert result["valid"] is True
    assert result["backup"]
    assert "timeout: 60" in platform_file.read_text(encoding="utf-8")
    assert not result["needs_restart"]


@pytest.mark.unit
def test_删除平台文件并备份(tmp_path):
    store, platform_file = _store(tmp_path)

    result = store.delete("example-platform")

    assert result["removed"] is True
    assert not platform_file.exists()
    assert os.path.isfile(result["backup"])


@pytest.mark.unit
def test_版本不匹配拒绝写入(tmp_path):
    store, platform_file = _store(tmp_path)

    with pytest.raises(ConfigConflict):
        store.apply(
            "example-platform",
            [{"op": "set_platform_field", "platform": "example-platform", "field": "timeout", "value": 60}],
            version="stale",
        )

    assert platform_file.read_text(encoding="utf-8") == PLATFORM


@pytest.mark.unit
def test_不允许修改别的平台(tmp_path):
    store, _ = _store(tmp_path)

    with pytest.raises(ValueError):
        store.plan("example-platform", [
            {"op": "set_platform_field", "platform": "other-platform", "field": "timeout", "value": 60},
        ])


@pytest.mark.unit
def test_校验不通过不写盘(tmp_path):
    store, platform_file = _store(tmp_path)

    result = store.apply("example-platform", [
        {"op": "set_platform_field", "platform": "example-platform", "field": "timeout", "value": -1},
    ])

    assert result["valid"] is False
    assert platform_file.read_text(encoding="utf-8") == PLATFORM
    assert not os.path.exists(store.backup_dir) or not os.listdir(store.backup_dir)

class _FakeConfigManager:
    """平台文件接口只需要 registry"""

    def __init__(self, registry):
        self.plugin_manager = type("Manager", (), {"registry": registry})()
        self.current = None


@pytest.mark.unit
def test_平台配置接口(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openai_proxy.sources.routes import build_sources_router
    from openai_proxy.sources.service import SourceService

    store, _ = _store(tmp_path)
    service = SourceService(_FakeConfigManager(store.registry))
    app = FastAPI()
    app.include_router(build_sources_router(lambda: service))
    client = TestClient(app)

    listed = client.get("/admin/sources/platforms")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["name"] == "example-platform"

    applied = client.post(
        "/admin/sources/platforms/example-platform/config/apply",
        json={
            "ops": [
                {"op": "set_platform_field", "platform": "example-platform", "field": "timeout", "value": 45},
            ],
            "reload": False,
        },
    )
    assert applied.status_code == 200
    assert applied.json()["valid"] is True


@pytest.mark.unit
def test_平台配置校验失败返回_400(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openai_proxy.sources.routes import build_sources_router
    from openai_proxy.sources.service import SourceService

    store, platform_file = _store(tmp_path)
    service = SourceService(_FakeConfigManager(store.registry))
    app = FastAPI()
    app.include_router(build_sources_router(lambda: service))
    client = TestClient(app)

    response = client.post(
        "/admin/sources/platforms/example-platform/config/apply",
        json={
            "ops": [
                {"op": "set_platform_field", "platform": "example-platform", "field": "timeout", "value": -1},
            ],
            "reload": False,
        },
    )

    assert response.status_code == 400
    assert platform_file.read_text(encoding="utf-8") == PLATFORM


@pytest.mark.unit
def test_坏文件出现在列表里而不是拖垮整页(tmp_path):
    store, platform_file = _store(tmp_path)
    platform_file.write_text("name: [unclosed\n", encoding="utf-8")

    items = store.list()["items"]

    assert items[0]["name"] == "example-platform"
    assert items[0]["view"]["invalid"] is True
    assert items[0]["warnings"][0]["level"] == "error"
