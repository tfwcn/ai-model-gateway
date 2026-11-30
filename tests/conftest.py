"""测试隔离：不要把运行时文件写进仓库的 data/ 目录"""
import os

import pytest

from openai_proxy.runtime_settings import RuntimeSettings

# 只在测试里把隔离路径映射进 runtime，生产代码不读这些环境变量
_TEST_ENV_TO_RUNTIME = {
    "PLUGIN_RUNTIME_DIR": "plugins.runtime_dir",
    "BUILTIN_PLUGIN_SEED_DIR": "plugins.seed_dir",
    "CONFIG_MIGRATION_STATE_FILE": "migrations.state_file",
    "CONFIG_BACKUP_DIR": "backup_dir",
    "ADMIN_UI_ENABLED": "admin_ui.enabled",
    "CONFIG_API_ENABLED": "api.config_enabled",
    "ADMIN_UI_DIR": "admin_ui.dir",
    "AGENT_DB_PATH": "agent.db_path",
    "AGENT_SKILLS_DIR": "agent.skills_dir",
    "AGENT_PROBE_ALLOW_PRIVATE": "agent.probe_allow_private",
}


@pytest.fixture(autouse=True)
def _isolate_runtime_files(tmp_path, monkeypatch):
    """每个测试使用独立的插件/迁移/Agent/密钥路径

    部分单元测试会直接构造 PluginManager()，如果仓库里已经存在
    data/plugins/builtin，它们会绕过 importlib mock，导致测试结果依赖本机状态。
    """
    monkeypatch.setenv("PLUGIN_RUNTIME_DIR", str(tmp_path / "runtime-plugins"))
    monkeypatch.setenv("BUILTIN_PLUGIN_SEED_DIR", str(tmp_path / "runtime-seed"))
    monkeypatch.setenv("CONFIG_MIGRATION_STATE_FILE", str(tmp_path / "config_migrations.json"))
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "agent.db"))
    monkeypatch.setenv("SECRETS_DB_PATH", str(tmp_path / "secrets.db"))
    # 测试配置里的示例占位符默认有值；需要测缺失场景的用例自己 delenv
    monkeypatch.setenv("EXAMPLE_PLATFORM_API_KEY", "example-key")

    original = RuntimeSettings.from_file.__func__

    def from_file(cls, config_file):
        settings = original(cls, config_file)
        for env_name, dotted in _TEST_ENV_TO_RUNTIME.items():
            value = os.getenv(env_name)
            if value is None:
                continue
            cursor = settings.raw
            parts = dotted.split(".")
            for part in parts[:-1]:
                if not isinstance(cursor.get(part), dict):
                    cursor[part] = {}
                cursor = cursor[part]
            # 测试环境变量只补测试隔离路径；YAML 里显式写了的配置不能被覆盖
            cursor.setdefault(parts[-1], value)
        return settings

    monkeypatch.setattr(RuntimeSettings, "from_file", classmethod(from_file))
