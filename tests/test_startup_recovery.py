"""启动配置恢复测试：回退前先备份，回退失败还原现场"""
import os

import pytest

from openai_proxy.core.config_manager import ConfigManager
from openai_proxy.core.startup_recovery import StartupRecovery


def _config(tmp_path, text: str) -> str:
    path = tmp_path / "models.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _backup(tmp_path, name: str, text: str, mtime: float) -> str:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(exist_ok=True)
    path = backup_dir / name
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return str(path)


@pytest.mark.unit
def test_backs_up_before_restore(tmp_path):
    config = _config(tmp_path, "broken: [\n")
    good = _backup(tmp_path, "models.yaml.1.bak", "platforms: {}\n", mtime=1000)

    recovery = StartupRecovery(config, str(tmp_path / "backups"))
    info = recovery.recover()

    assert info is not None
    assert info["restored_from"] == good
    assert os.path.isfile(info["backup"])
    assert info["backup"].endswith(".broken.bak")
    assert "broken: [" in open(info["backup"], encoding="utf-8").read()
    assert open(config, encoding="utf-8").read() == "platforms: {}\n"


@pytest.mark.unit
def test_picks_newest_parsable_backup(tmp_path):
    config = _config(tmp_path, "broken: [\n")
    _backup(tmp_path, "models.yaml.1.bak", "old: true\n", mtime=1000)
    newest = _backup(tmp_path, "models.yaml.2.bak", "new: true\n", mtime=2000)
    _backup(tmp_path, "models.yaml.3.bak", "newer: [\n", mtime=3000)  # 更新的坏备份

    info = StartupRecovery(config, str(tmp_path / "backups")).recover()

    assert info is not None
    assert info["restored_from"] == newest
    assert open(config, encoding="utf-8").read() == "new: true\n"


@pytest.mark.unit
def test_keeps_file_when_no_backup(tmp_path):
    config = _config(tmp_path, "broken: [\n")

    info = StartupRecovery(config, str(tmp_path / "backups")).recover()

    assert info is None
    assert open(config, encoding="utf-8").read() == "broken: [\n"


@pytest.mark.unit
def test_restore_original_after_failed_recovery(tmp_path):
    config = _config(tmp_path, "original: [\n")
    _backup(tmp_path, "models.yaml.1.bak", "restored: true\n", mtime=1000)

    recovery = StartupRecovery(config, str(tmp_path / "backups"))
    assert recovery.recover() is not None
    assert recovery.restore_original() is True
    assert open(config, encoding="utf-8").read() == "original: [\n"


@pytest.mark.unit
async def test_config_manager_recovers_on_startup(tmp_path):
    config = _config(tmp_path, "all_aliases: [\n")
    _backup(tmp_path, "models.yaml.1.bak", "all_aliases: {}\n", mtime=1000)
    manager = ConfigManager(
        config,
        recovery=StartupRecovery(config, str(tmp_path / "backups")),
    )

    snapshot = await manager.initialize()

    assert snapshot.all_aliases == {}
    assert manager.last_recovery is not None
    assert open(config, encoding="utf-8").read() == "all_aliases: {}\n"


@pytest.mark.unit
async def test_platform_list_load_also_recovers(tmp_path):
    config = _config(tmp_path, "all_aliases: [\n")
    _backup(tmp_path, "models.yaml.1.bak", "all_aliases: {}\n", mtime=1000)
    manager = ConfigManager(
        config,
        recovery=StartupRecovery(config, str(tmp_path / "backups")),
    )

    platforms = await manager.load_platforms_only()

    assert platforms == {}
    assert manager.last_recovery is not None

