"""优雅热更新协调器测试"""
import asyncio

import pytest

from openai_proxy.core.reload_coordinator import ReloadCoordinator


@pytest.mark.unit
async def test_有活跃连接时排队等待():
    calls = []

    async def reload():
        calls.append(True)
        return {"reloaded": True}

    coordinator = ReloadCoordinator(reload, idle_grace=0.05, max_wait=2)
    coordinator.begin_request()

    result = coordinator.request("test")
    assert result["pending"] is True
    await asyncio.sleep(0.2)
    assert calls == []

    coordinator.end_request()
    for _ in range(30):
        await asyncio.sleep(0.05)
        if calls:
            break

    assert calls == [True]
    assert coordinator.status()["pending"] is False


@pytest.mark.unit
async def test_多次请求合并():
    calls = []

    async def reload():
        calls.append(True)
        return {"reloaded": True}

    coordinator = ReloadCoordinator(reload, idle_grace=0.05, max_wait=2)
    coordinator.request("one")
    coordinator.request("two")
    coordinator.request("three")

    for _ in range(30):
        await asyncio.sleep(0.05)
        if calls:
            break

    assert calls == [True]


@pytest.mark.unit
async def test_超时后强制应用():
    calls = []

    async def reload():
        calls.append(True)
        return {"reloaded": True}

    coordinator = ReloadCoordinator(reload, idle_grace=0.05, max_wait=0.2)
    coordinator.begin_request()
    coordinator.request("long_stream")

    for _ in range(30):
        await asyncio.sleep(0.05)
        if calls:
            break

    assert calls == [True]
    assert coordinator.status()["forced"] is True