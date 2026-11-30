"""热更新看门狗测试"""
import asyncio

import pytest
import yaml

from openai_proxy.watchdog.service import HotReloadWatchdog


def _write_plugin(root, version="1.0.0"):
    target = root / "dynamic" / "demo"
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    (target / "plugin.yaml").write_text(
        yaml.safe_dump({"id": "demo", "version": version, "plugin_api": 1}),
        encoding="utf-8",
    )


@pytest.mark.unit
async def test_插件版本变化触发热重载(tmp_path):
    root = tmp_path / "plugins"
    _write_plugin(root)
    version_file = tmp_path / "VERSION"
    version_file.write_text("2.0.0\n", encoding="utf-8")

    called = asyncio.Event()
    count = 0

    async def reload():
        nonlocal count
        count += 1
        called.set()
        return {"message": "ok"}

    watchdog = HotReloadWatchdog(
        root=str(root), on_reload=reload, version_file=str(version_file),
        interval=0.1, debounce=0.1,
    )
    await watchdog.start()
    try:
        _write_plugin(root, "1.0.1")
        await asyncio.wait_for(called.wait(), timeout=2)
    finally:
        await watchdog.stop()

    assert count == 1
    assert watchdog.status()["plugin_versions"]["dynamic/demo"] == "1.0.1"


@pytest.mark.unit
async def test_补丁版本变化热重载(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    version_file = tmp_path / "VERSION"
    version_file.write_text("2.0.0\n", encoding="utf-8")

    called = asyncio.Event()

    async def reload():
        called.set()
        return {"message": "ok"}

    watchdog = HotReloadWatchdog(
        root=str(root), on_reload=reload, version_file=str(version_file),
        interval=0.1, debounce=0.1,
    )
    await watchdog.start()
    try:
        version_file.write_text("2.0.1\n", encoding="utf-8")
        await asyncio.wait_for(called.wait(), timeout=2)
    finally:
        await watchdog.stop()

    assert watchdog.status()["requires_restart"] is False
    assert watchdog.status()["reload_count"] >= 1


@pytest.mark.unit
async def test_pending_reload_is_not_failure(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()

    async def reload():
        return {"reloaded": False, "pending": True, "message": "已排队热更新"}

    watchdog = HotReloadWatchdog(root=str(root), on_reload=reload, interval=0.1, debounce=0)
    event = await watchdog.reload_now("manual")

    assert event["ok"] is True
    assert event["pending"] is True
    assert event["rolled_back"] is False
    assert event["message"] == "已排队热更新"


@pytest.mark.unit
async def test_failed_reload_marks_rolled_back(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()

    async def reload():
        return {"reloaded": False, "message": "重载失败: boom"}

    watchdog = HotReloadWatchdog(root=str(root), on_reload=reload, interval=0.1, debounce=0)
    event = await watchdog.reload_now("manual")

    assert event["ok"] is False
    assert event["pending"] is False
    assert event["rolled_back"] is True
    assert watchdog.status()["reload_count"] == 0


@pytest.mark.unit
async def test_exception_reload_marks_rolled_back(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()

    async def reload():
        raise RuntimeError("boom")

    watchdog = HotReloadWatchdog(root=str(root), on_reload=reload, interval=0.1, debounce=0)
    event = await watchdog.reload_now("manual")

    assert event["ok"] is False
    assert event["rolled_back"] is True
    assert "RuntimeError" in event["message"]


@pytest.mark.unit
async def test_stage_version_change_only_requires_restart(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    version_file = tmp_path / "VERSION"
    version_file.write_text("2.0.0\n", encoding="utf-8")

    async def reload():
        raise AssertionError("阶段版本变化不应触发热重载")

    watchdog = HotReloadWatchdog(
        root=str(root), on_reload=reload, version_file=str(version_file),
        interval=0.1, debounce=0.1,
    )
    await watchdog.start()
    try:
        version_file.write_text("2.1.0\n", encoding="utf-8")
        for _ in range(30):
            await asyncio.sleep(0.1)
            if watchdog.status()["requires_restart"]:
                break
    finally:
        await watchdog.stop()

    status = watchdog.status()
    assert status["requires_restart"] is True
    assert status["events"][0]["reason"] == "core_version"
    assert status["events"][0]["requires_restart"] is True
