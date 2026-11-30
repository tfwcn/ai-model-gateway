"""插件注册表解析测试"""
import os

import pytest
import yaml

from openai_proxy.core.plugin_registry import PluginRegistry


def _write_plugin(directory, plugin_id="demo", plugin_api=1, code="class Demo: pass"):
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "plugin.py"), "w", encoding="utf-8") as handle:
        handle.write(code)
    with open(os.path.join(directory, "plugin.yaml"), "w", encoding="utf-8") as handle:
        yaml.safe_dump({
            "id": plugin_id,
            "version": "1.0.0",
            "plugin_api": plugin_api,
            "kind": "api",
            "entry": "plugin.py",
            "class": "Demo",
        }, handle)


@pytest.mark.unit
def test_builtin_优先运行时目录(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text("x = 1", encoding="utf-8")
    (seed / "demo.yaml").write_text("id: demo\nversion: '0.1.0'\n", encoding="utf-8")
    _write_plugin(str(tmp_path / "data" / "plugins" / "builtin" / "demo"))

    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins"))
    descriptor = registry.resolve("builtin.demo")

    assert descriptor is not None
    assert descriptor.version == "1.0.0"
    assert descriptor.source == "builtin"


@pytest.mark.unit
def test_plugin_旧写法没有运行时目录时交给_importlib(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text("x = 1", encoding="utf-8")
    (seed / "demo.yaml").write_text("id: demo\n", encoding="utf-8")

    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins"))

    assert registry.resolve("plugin.demo") is None
    assert registry.resolve("builtin.demo").source == "builtin-seed"


@pytest.mark.unit
def test_dynamic_目录与单文件(tmp_path):
    runtime = tmp_path / "data" / "plugins"
    _write_plugin(str(runtime / "dynamic" / "demo"))
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(runtime))

    descriptor = registry.resolve("dynamic.demo")
    assert descriptor is not None
    assert descriptor.entry_path.endswith("plugin.py")

    (runtime / "dynamic" / "single.py").write_text("x = 1", encoding="utf-8")
    single = registry.resolve("dynamic.single")
    assert single is not None
    assert single.module_path.endswith("single.py")


@pytest.mark.unit
def test_market_通过_lock_定位版本(tmp_path):
    runtime = tmp_path / "data" / "plugins"
    _write_plugin(str(runtime / "market" / "demo" / "1.2.0"))
    (runtime / "market").mkdir(parents=True, exist_ok=True)
    (runtime / "market" / "lock.yaml").write_text(
        "plugins:\n  demo: '1.2.0'\n", encoding="utf-8"
    )
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(runtime))

    descriptor = registry.resolve("market.demo")
    assert descriptor is not None
    assert descriptor.version == "1.0.0"
    assert descriptor.entry_path.endswith("1.2.0/plugin.py")


@pytest.mark.unit
def test_契约版本过高会被标记(tmp_path):
    runtime = tmp_path / "data" / "plugins"
    _write_plugin(str(runtime / "dynamic" / "demo"), plugin_api=99)
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(runtime))

    descriptor = registry.resolve("dynamic.demo")
    assert descriptor.plugin_api == 99


@pytest.mark.unit
def test_known_builtin_ids_合并种子与运行时(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "one.py").write_text("x = 1", encoding="utf-8")
    (seed / "one.yaml").write_text("id: one\n", encoding="utf-8")
    _write_plugin(str(tmp_path / "data" / "plugins" / "builtin" / "two"), plugin_id="two")

    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins"))
    assert registry.known_builtin_ids() == ["one", "two"]

@pytest.mark.unit
def test_config_来源是配置型插件(tmp_path):
    runtime = tmp_path / "data" / "plugins"
    target = runtime / "config" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.yaml").write_text(
        "id: demo\nversion: 1.0.0\nplugin_api: 1\nkind: static\nentry: ''\n",
        encoding="utf-8",
    )
    (target / "platform.yaml").write_text(
        "name: demo\nbaseUrl: https://api.example.com/v1\nmodels: [model-a]\n",
        encoding="utf-8",
    )
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(runtime))

    descriptor = registry.resolve("config.demo")
    assert descriptor is not None
    assert descriptor.source == "config"
    assert descriptor.entry_path is None
    assert descriptor.manifest.platform["name"] == "demo"
