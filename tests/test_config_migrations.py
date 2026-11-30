"""配置结构迁移测试"""
import os

import pytest

from openai_proxy.core.config_migrations import ConfigMigrationManager
from openai_proxy.core.plugin_registry import PluginRegistry

BASE = """# 顶部注释
example-platform:
  baseUrl: "https://api.example.com/v1"
  apiKey: "${EXAMPLE_API_KEY}"
  plugin:
    code: "plugin.demo"  # 保留这条注释
  models: []
"""


@pytest.fixture
def env(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text("x = 1", encoding="utf-8")
    (seed / "demo.yaml").write_text("id: demo\n", encoding="utf-8")
    config = tmp_path / "models.yaml"
    config.write_text(BASE, encoding="utf-8")
    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins"))
    manager = ConfigMigrationManager(
        config_file=str(config),
        registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )
    return config, manager


@pytest.mark.unit
def test_迁移已知插件并写入版本(env):
    config, manager = env
    result = manager.migrate()

    assert result.ok
    assert result.from_version == "1.0.0"
    assert result.to_version == "2.0.0"
    text = config.read_text(encoding="utf-8")
    assert 'code: "builtin.demo"' in text
    assert "# 保留这条注释" in text
    assert "config_version: 2.0.0" in text
    assert "顶部注释" in text
    assert os.path.isfile(os.path.join(os.path.dirname(str(config)), "data", "migrations.json"))


@pytest.mark.unit
def test_迁移幂等(env):
    _, manager = env
    first = manager.migrate()
    second = manager.migrate()

    assert first.changes
    assert second.changes == []


@pytest.mark.unit
def test_未知插件保持原样(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    config = tmp_path / "models.yaml"
    config.write_text(BASE.replace("plugin.demo", "plugin.custom"), encoding="utf-8")
    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins"))
    manager = ConfigMigrationManager(
        config_file=str(config), registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )

    result = manager.migrate()

    assert result.warnings
    assert 'code: "plugin.custom"' in config.read_text(encoding="utf-8")


@pytest.mark.unit
def test_dry_run_不写盘(env):
    config, manager = env
    manager.dry_run = True
    before = config.read_text(encoding="utf-8")

    result = manager.migrate()

    assert result.changes
    assert config.read_text(encoding="utf-8") == before


@pytest.mark.unit
def test_高版本配置拒绝迁移(tmp_path):
    config = tmp_path / "models.yaml"
    config.write_text("config_version: 99.0.0\nexample-platform:\n  models: []\n", encoding="utf-8")
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(tmp_path / "data"))
    manager = ConfigMigrationManager(
        config_file=str(config), registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )

    result = manager.migrate()

    assert result.ok is False
    assert result.errors
    assert "高于" in result.errors[0]

@pytest.mark.unit
def test_迁移_plugins_注册段里的旧写法(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text("x = 1", encoding="utf-8")
    (seed / "demo.yaml").write_text("id: demo\n", encoding="utf-8")
    config = tmp_path / "models.yaml"
    config.write_text(
        "plugins:\n  demo-platform:\n    code: plugin.demo\n", encoding="utf-8"
    )
    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data"))
    manager = ConfigMigrationManager(
        config_file=str(config), registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )

    result = manager.migrate()

    assert result.ok
    assert "builtin.demo" in config.read_text(encoding="utf-8")


@pytest.mark.unit
def test_旧版本号规范化为三段(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text("x = 1", encoding="utf-8")
    (seed / "demo.yaml").write_text("id: demo\n", encoding="utf-8")
    config = tmp_path / "models.yaml"
    config.write_text("config_version: 2\nexample-platform:\n  models: []\n", encoding="utf-8")
    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(tmp_path / "data"))
    manager = ConfigMigrationManager(
        config_file=str(config), registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )

    manager.migrate()

    assert "config_version: 2.0.0" in config.read_text(encoding="utf-8")


@pytest.mark.unit
async def test_平台配置全部迁入插件目录(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_PLUGINIZE_ENABLED", "true")
    seed = tmp_path / "plugin"
    seed.mkdir()
    (seed / "demo.py").write_text("x = 1", encoding="utf-8")
    (seed / "demo.yaml").write_text("id: demo\nversion: 1.0.0\n", encoding="utf-8")
    runtime = tmp_path / "data" / "plugins"
    builtin = runtime / "builtin" / "demo"
    builtin.mkdir(parents=True)
    (builtin / "plugin.py").write_text("x = 1", encoding="utf-8")
    (builtin / "plugin.yaml").write_text("id: demo\nversion: 1.0.0\nentry: plugin.py\n", encoding="utf-8")

    config = tmp_path / "models.yaml"
    config.write_text(
        "config_version: 2.0.0\n"
        "all_aliases:\n  agent: [demo-platform]\n"
        "example-platform:\n  baseUrl: https://api.example.com/v1\n  apiKey: example-key\n  models: [model-a]\n"
        "demo-platform:\n  baseUrl: https://api.example.com/v1\n  apiKey: example-key\n"
        "  plugin:\n    code: builtin.demo\n  models: []\n",
        encoding="utf-8",
    )
    registry = PluginRegistry(seed_dir=str(seed), runtime_dir=str(runtime))
    manager = ConfigMigrationManager(
        config_file=str(config), registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )

    result = manager.migrate()

    assert result.ok
    text = config.read_text(encoding="utf-8")
    data = __import__("yaml").safe_load(text)
    assert "example-platform" not in data
    assert "demo-platform" not in data
    assert data["plugins"] == "auto"

    from openai_proxy.core.config_loader import ConfigLoader
    platforms = await ConfigLoader(str(config), registry=registry).load_platforms_only()
    assert "example-platform" in platforms
    assert "demo-platform" in platforms
    assert (runtime / "config" / "example-platform" / "platform.yaml").is_file()
    assert (runtime / "builtin" / "demo" / "platform.yaml").is_file()


@pytest.mark.unit
async def test_首启平台也迁入插件目录并保留免密钥能力(tmp_path):
    from openai_proxy.core.config_loader import ConfigLoader

    config = tmp_path / "models.yaml"
    config.write_text(
        """config_version: 2.0.0
bootstrap:
  baseUrl: "https://api.example.com/v1"
  bootstrap: true
  models:
  - "model-a"
""",
        encoding="utf-8",
    )
    registry = PluginRegistry(seed_dir=str(tmp_path / "plugin"), runtime_dir=str(tmp_path / "data" / "plugins"))
    manager = ConfigMigrationManager(
        config_file=str(config),
        registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
    )

    result = manager.migrate()

    assert result.ok
    assert "bootstrap:" not in config.read_text(encoding="utf-8")
    directory = tmp_path / "data" / "plugins" / "config" / "bootstrap"
    assert "name: bootstrap" in (directory / "platform.yaml").read_text(encoding="utf-8")
    assert "requires_api_key: false" in (directory / "plugin.yaml").read_text(encoding="utf-8")

    snapshot = await ConfigLoader(str(config), registry=registry).load_snapshot()
    assert "bootstrap" in snapshot.models
