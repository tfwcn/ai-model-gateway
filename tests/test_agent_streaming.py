"""Agent 流式响应累积器测试"""
import json

import pytest

from openai_proxy.agent.streaming import (
    AssistantStreamAccumulator,
    extract_data,
    parse_chunk,
)


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}"


@pytest.mark.unit
def test_正文增量按顺序累积():
    acc = AssistantStreamAccumulator()
    assert acc.feed({"choices": [{"delta": {"content": "你"}}]}) == "你"
    assert acc.feed({"choices": [{"delta": {"content": "好"}}]}) == "好"
    assert acc.content == "你好"
    assert acc.message()["content"] == "你好"


@pytest.mark.unit
def test_工具调用参数跨分片拼接():
    acc = AssistantStreamAccumulator()
    acc.feed({"choices": [{"delta": {"tool_calls": [{
        "index": 0,
        "id": "call-1",
        "type": "function",
        "function": {"name": "toolbox", "arguments": '{"action":'},
    }]}}]})
    acc.feed({"choices": [{"delta": {"tool_calls": [{
        "index": 0,
        "function": {"arguments": '"call"}'},
    }]}}]})

    calls = acc.message()["tool_calls"]
    assert len(calls) == 1
    assert calls[0]["id"] == "call-1"
    assert calls[0]["function"]["name"] == "toolbox"
    assert calls[0]["function"]["arguments"] == '{"action":"call"}'


@pytest.mark.unit
def test_没有工具调用时不输出_tool_calls_字段():
    acc = AssistantStreamAccumulator()
    acc.feed({"choices": [{"delta": {"content": "完成"}}]})
    assert "tool_calls" not in acc.message()


@pytest.mark.unit
def test_usage_与上游_id_被记录():
    acc = AssistantStreamAccumulator()
    acc.feed({"id": "up-1", "choices": [{"delta": {}, "finish_reason": "stop"}],
              "usage": {"completion_tokens": 3}})
    assert acc.upstream_id == "up-1"
    assert acc.usage == {"completion_tokens": 3}
    assert acc.finish_reason == "stop"


@pytest.mark.unit
def test_解析_done_与空事件():
    assert extract_data("data: [DONE]") == "[DONE]"
    assert parse_chunk("data: [DONE]") is None
    assert parse_chunk(": keepalive") is None
    assert parse_chunk("data: not-json") is None
