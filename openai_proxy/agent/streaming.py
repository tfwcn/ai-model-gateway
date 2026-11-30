"""Agent 流式响应解析

上游 chat/completions 的流式 chunk 里：
- 正文 `delta.content` 通常逐字下发；
- `tool_calls` 按 `index` 分片下发，`id` / `name` / `arguments` 都可能被切断。

本模块负责把一串 chunk 累积成一条完整的 assistant message，
也负责从原始 SSE 事件里取出 data 载荷。
"""
import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 上游流结束标记
DONE_MARKER = "[DONE]"


def extract_data(event: str) -> Optional[str]:
    """从一条 SSE 事件里取出 data 载荷；没有 data 行时返回 None

    规范允许多行 data:，按 SSE 规则用换行拼接后再交给 JSON 解析。
    """
    parts: List[str] = []
    for line in event.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        parts.append(line[5:].lstrip())
    if not parts:
        return None
    return "\n".join(parts)


def parse_chunk(event: str) -> Optional[Dict[str, Any]]:
    """把一条 SSE 事件解析成 chunk 字典；[DONE]、空载荷与坏 JSON 都返回 None"""
    raw = extract_data(event)
    if raw is None:
        return None
    raw = raw.strip()
    if not raw or raw == DONE_MARKER:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        logger.debug("跳过无法解析的流式 chunk: %s", raw[:200])
        return None
    return payload if isinstance(payload, dict) else None


class AssistantStreamAccumulator:
    """把流式 chunk 累积为一条完整的 assistant message"""

    def __init__(self) -> None:
        self.content = ""
        self.usage: Dict[str, Any] = {}
        self.finish_reason = ""
        self.upstream_id = ""
        # index -> {id, type, function:{name, arguments}}
        self._tool_calls: Dict[int, Dict[str, Any]] = {}

    def feed(self, payload: Dict[str, Any]) -> str:
        """吃一条 chunk，返回本次新增的正文（没有正文时返回空串）"""
        usage = payload.get("usage")
        if isinstance(usage, dict) and usage:
            self.usage = usage
        upstream_id = payload.get("id")
        if isinstance(upstream_id, str) and upstream_id:
            self.upstream_id = upstream_id

        added = ""
        for choice in payload.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                # 少数上游会把完整 message 塞进流里
                delta = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            text = delta.get("content")
            if isinstance(text, str) and text:
                added += text
            self._merge_tool_calls(delta.get("tool_calls"))
            if choice.get("finish_reason"):
                self.finish_reason = str(choice["finish_reason"])
        self.content += added
        return added

    def _merge_tool_calls(self, items: Any) -> None:
        """合并 tool_calls 分片：id/type 覆盖，name 只补空，arguments 追加"""
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            if not isinstance(index, int):
                index = self._index_of(item)
            slot = self._tool_calls.setdefault(index, {
                "id": "",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            })
            if item.get("id"):
                slot["id"] = str(item["id"])
            if item.get("type"):
                slot["type"] = str(item["type"])
            function = item.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if isinstance(name, str) and name and not slot["function"]["name"]:
                slot["function"]["name"] = name
            arguments = function.get("arguments")
            if isinstance(arguments, str) and arguments:
                slot["function"]["arguments"] += arguments

    def _index_of(self, item: Dict[str, Any]) -> int:
        """没有 index 时：能按 id 找到已有槽就复用，否则追加到末尾"""
        call_id = item.get("id")
        if call_id:
            for index, slot in self._tool_calls.items():
                if slot.get("id") == call_id:
                    return index
        return max(self._tool_calls, default=-1) + 1

    def message(self) -> Dict[str, Any]:
        """拼出标准 assistant message；没有工具调用时不带 tool_calls 字段"""
        message: Dict[str, Any] = {"role": "assistant", "content": self.content}
        calls = [self._tool_calls[index] for index in sorted(self._tool_calls)]
        calls = [call for call in calls if call["function"]["name"]]
        if calls:
            message["tool_calls"] = calls
        return message
