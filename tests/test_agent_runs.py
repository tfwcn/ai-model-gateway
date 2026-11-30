"""Agent 后台运行、停止与重连测试"""
import asyncio

import pytest

from openai_proxy.agent.runs import AgentRunManager


class FakeStore:
    def __init__(self):
        self.messages = []

    def ensure_session(self, session_id=None):
        return {"id": session_id or "session-1", "title": "test"}


class FakeService:
    def __init__(self):
        self.store = FakeStore()

    def record_interruption(self, session_id, message):
        self.store.messages.append((session_id, message))

    async def chat_stream(self, session_id, message):
        yield {"type": "status", "step": 1}
        await asyncio.sleep(0.02)
        yield {"type": "delta", "text": "ok"}
        yield {"type": "done", "message": "完成"}


class HangingService(FakeService):
    async def chat_stream(self, session_id, message):
        yield {"type": "status", "step": 1}
        await asyncio.Event().wait()


@pytest.mark.unit
async def test_运行可订阅并保留事件():
    manager = AgentRunManager(FakeService())
    started = manager.start(None, "hello")
    run_id = started["run"]["run_id"]

    events = []
    async for event in manager.get(run_id).subscribe(0):
        events.append(event)

    assert [event["type"] for event in events] == ["status", "delta", "done"]
    assert [event["seq"] for event in events] == [0, 1, 2]
    assert manager.active("session-1") is None


@pytest.mark.unit
async def test_按序号重连():
    manager = AgentRunManager(FakeService())
    run_id = manager.start(None, "hello")["run"]["run_id"]
    for _ in range(30):
        await asyncio.sleep(0.02)
        if manager.get(run_id).finished:
            break

    events = []
    async for event in manager.get(run_id).subscribe(1):
        events.append(event)

    assert [event["type"] for event in events] == ["delta", "done"]


@pytest.mark.unit
async def test_停止运行会广播_stopped():
    manager = AgentRunManager(HangingService())
    run_id = manager.start(None, "wait")["run"]["run_id"]
    await asyncio.sleep(0.02)
    assert manager.active("session-1") is not None

    stopped = manager.stop(run_id)
    assert stopped["ok"] is True
    events = []
    async for event in manager.get(run_id).subscribe(0):
        events.append(event)

    assert any(event["type"] == "stopped" for event in events)
    assert manager.active("session-1") is None
    assert manager.service.store.messages == [("session-1", "已停止生成")]


@pytest.mark.unit
async def test_同会话重复启动复用运行():
    manager = AgentRunManager(FakeService())
    first = manager.start(None, "one")
    await asyncio.sleep(0.01)
    second = manager.start("session-1", "two")
    assert second["resumed"] is True
    assert second["run"]["run_id"] == first["run"]["run_id"]