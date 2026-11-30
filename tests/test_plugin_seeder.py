"""内置插件启动复制测试"""
import os

import pytest

from openai_proxy.core.builtin_seeder import BuiltinSeeder
from openai_proxy.core.plugin_registry import PluginRegistry

PLUGIN_CODE = """
from openai_proxy.core.base_plugin import BasePlugin

class DemoPlugin(BasePlugin):
    PLUGIN_CLASS = "DemoPlugin"

    async def get_models(self, plugin_config=None):
        return ["model-a"]

    async def health_check(self, plugin_config=None):
        return {"status": "healthy"}
"""


def _write_seed(seed_dir, version="1.0.0", code=PLUGIN_CODE):
    os.makedirs(seed_dir, exist_ok=True)
    with open(os.path.join(seed_dir, "demo.py"), "w", encoding="utf-8") as handle:
        handle.write(code)
    with open(os.path.join(seed_dir, "demo.yaml"), "w", encoding="utf-8") as handle:
        handle.write(
            f'id: demo\nversion: "{version}"\nplugin_api: 1\nkind: api\n'
            "class: DemoPlugin\n"
        )
    return seed_dir


@pytest.fixture
def dirs(tmp_path):
    seed = _write_seed(str(tmp_path / "plugin"))
    runtime = str(tmp_path / "data" / "plugins")
    registry = PluginRegistry(seed_dir=seed, runtime_dir=runtime)
    return seed, runtime, registry


@pytest.mark.unit
def test_首次启动复制并写入元数据(dirs):
    _, runtime, registry = dirs
    result = BuiltinSeeder(registry=registry).seed()

    assert result.copied == ["demo"]
    target = os.path.join(runtime, "builtin", "demo")
    assert os.path.isfile(os.path.join(target, "plugin.py"))
    assert os.path.isfile(os.path.join(target, "plugin.yaml"))
    assert os.path.isfile(os.path.join(target, ".seed.json"))


@pytest.mark.unit
def test_重复启动跳过未变化(dirs):
    _, _, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    result = BuiltinSeeder(registry=registry).seed()
    assert result.skipped == ["demo"]


@pytest.mark.unit
def test_种子升级会更新未修改的运行时(dirs):
    seed, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    _write_seed(seed, version="1.1.0", code=PLUGIN_CODE + "\n# v1.1\n")

    result = BuiltinSeeder(registry=registry).seed()

    assert result.updated == ["demo"]
    with open(os.path.join(runtime, "builtin", "demo", "plugin.py"), encoding="utf-8") as handle:
        assert "v1.1" in handle.read()


@pytest.mark.unit
def test_用户修改运行时后保留(dirs):
    seed, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    target = os.path.join(runtime, "builtin", "demo", "plugin.py")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write("\n# user change\n")
    _write_seed(seed, version="1.2.0", code=PLUGIN_CODE + "\n# seed change\n")

    result = BuiltinSeeder(registry=registry).seed()

    assert result.kept == ["demo"]
    with open(target, encoding="utf-8") as handle:
        assert "user change" in handle.read()
        assert "seed change" not in handle.read()


@pytest.mark.unit
def test_force_覆盖用户修改(dirs):
    seed, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    target = os.path.join(runtime, "builtin", "demo", "plugin.py")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write("\n# user change\n")
    _write_seed(seed, version="1.3.0", code=PLUGIN_CODE + "\n# forced\n")

    result = BuiltinSeeder(registry=registry, mode="force").seed()

    assert result.updated == ["demo"]
    with open(target, encoding="utf-8") as handle:
        assert "forced" in handle.read()


@pytest.mark.unit
def test_missing_模式不覆盖(dirs):
    seed, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    _write_seed(seed, version="1.4.0", code=PLUGIN_CODE + "\n# newer\n")

    result = BuiltinSeeder(registry=registry, mode="missing").seed()

    assert result.skipped == ["demo"]


@pytest.mark.unit
def test_off_模式不复制(tmp_path):
    seed = _write_seed(str(tmp_path / "plugin"))
    runtime = str(tmp_path / "data" / "plugins")
    registry = PluginRegistry(seed_dir=seed, runtime_dir=runtime)

    result = BuiltinSeeder(registry=registry, mode="off").seed()

    assert result.skipped == ["all"]
    assert not os.path.isdir(os.path.join(runtime, "builtin"))


@pytest.mark.unit
def test_运行时目录被删除后自动恢复(dirs):
    _, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    import shutil

    shutil.rmtree(os.path.join(runtime, "builtin", "demo"))
    result = BuiltinSeeder(registry=registry).seed()
    assert result.copied == ["demo"]

@pytest.mark.unit
def test_升级保留用户平台配置(dirs):
    seed, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    platform_file = os.path.join(runtime, "builtin", "demo", "platform.yaml")
    with open(platform_file, "w", encoding="utf-8") as handle:
        handle.write("baseUrl: https://api.example.com/v1\n")

    _write_seed(seed, version="2.0.0", code=PLUGIN_CODE + "\n# v2\n")
    BuiltinSeeder(registry=registry).seed()

    with open(platform_file, encoding="utf-8") as handle:
        assert "api.example.com" in handle.read()


@pytest.mark.unit
def test_旧缓存迁入插件目录(dirs):
    seed, runtime, registry = dirs
    BuiltinSeeder(registry=registry).seed()
    data_dir = os.path.dirname(runtime)
    with open(os.path.join(data_dir, "demo_free_models.json"), "w", encoding="utf-8") as handle:
        handle.write('{"models": []}')
    with open(os.path.join(data_dir, "tool_capability.json"), "w", encoding="utf-8") as handle:
        handle.write('{"models": {}}')

    BuiltinSeeder(registry=registry).seed()

    cache_dir = os.path.join(runtime, "builtin", "demo", "cache")
    assert os.path.isfile(os.path.join(cache_dir, "models.json"))
    assert os.path.isfile(os.path.join(cache_dir, "tool_capability.json"))
    assert not os.path.exists(os.path.join(data_dir, "demo_free_models.json"))
    assert not os.path.exists(os.path.join(data_dir, "tool_capability.json"))
