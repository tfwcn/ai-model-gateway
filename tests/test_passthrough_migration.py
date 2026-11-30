"""透传路由迁移测试"""
import os

import pytest

from openai_proxy.core.config_migrations import ConfigMigrationManager
from openai_proxy.core.plugin_registry import PluginRegistry

BASE = """# 顶部注释
passthrough:
  route-a:
    enabled: true
    prefix: "/proxy/a"
    upstream: "http://example.com/a"
    timeout: 10
  route-b:
    enabled: true
    prefix: "/proxy/b"
    upstream: "http://example.com/b"
config_version: 2.0.0
"""


def build_manager(tmp_path):
    seed = tmp_path / "plugin"
    seed.mkdir()
    config = tmp_path / "models.yaml"
    config.write_text(BASE, encoding="utf-8")
    registry = PluginRegistry(
        seed_dir=str(seed), runtime_dir=str(tmp_path / "data" / "plugins")
    )
    return config, ConfigMigrationManager(
        config_file=str(config),
        registry=registry,
        state_file=str(tmp_path / "data" / "migrations.json"),
        backup_dir=str(tmp_path / "data" / "backups"),
        passthrough_dir=str(tmp_path / "data" / "passthrough"),
    )


@pytest.mark.unit
def test_把透传段拆成单路由文件(tmp_path):
    config, manager = build_manager(tmp_path)

    result = manager.migrate()

    assert result.ok
    route_dir = tmp_path / "data" / "passthrough"
    assert os.path.isfile(route_dir / "route-a.yaml")
    assert os.path.isfile(route_dir / "route-b.yaml")
    route_text = (route_dir / "route-a.yaml").read_text(encoding="utf-8")
    assert 'prefix: "/proxy/a"' in route_text
    assert 'upstream: "http://example.com/a"' in route_text
    assert "timeout: 10" in route_text
    # 迁移时不应把下一条路由前的注释带到文件末尾
    assert route_text.rstrip().endswith("timeout: 10")
    # models.yaml 里不再保留旧段，但其它内容不动
    text = config.read_text(encoding="utf-8")
    assert "passthrough:" not in text
    assert "顶部注释" in text
    assert "config_version: 2.0.0" in text


@pytest.mark.unit
def test_透传迁移幂等(tmp_path):
    _, manager = build_manager(tmp_path)

    first = manager.migrate()
    second = manager.migrate()

    assert first.changes
    assert second.changes == []


@pytest.mark.unit
def test_目标文件已存在时不覆盖并保留原段(tmp_path):
    config, manager = build_manager(tmp_path)
    target = tmp_path / "data" / "passthrough" / "route-a.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("enabled: false\n", encoding="utf-8")

    result = manager.migrate()

    assert result.ok
    assert (tmp_path / "data" / "passthrough" / "route-b.yaml").exists()
    assert target.read_text(encoding="utf-8") == "enabled: false\n"
    # route-a 没迁出，models.yaml 里仍保留它，避免丢失旧配置
    text = config.read_text(encoding="utf-8")
    assert "route-a" in text
    assert "route-b" not in text