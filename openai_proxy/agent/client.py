"""Agent 的模型客户端

直接复用 ModelFailoverManager，不绕本机 HTTP：
别名、平台、`platform|model` 与裸模型名的解析逻辑与数据面完全一致。
调用统一走流式，正文在读取过程中就能逐字回给界面。
"""
import logging
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from openai_proxy.agent.streaming import (
    DONE_MARKER,
    AssistantStreamAccumulator,
    extract_data,
    parse_chunk,
)
from openai_proxy.utils.sse_parser import SSEEventParser
from openai_proxy.utils.stream_metrics import StreamPerformanceMonitor

logger = logging.getLogger(__name__)


class AgentStreamResult:
    """一次流式调用的最终结果"""

    def __init__(self, message: Dict[str, Any], model: str, usage: Dict[str, Any]):
        self.message = message
        self.model = model
        self.usage = usage


class AgentUpstreamStream:
    """上游流 + 埋点 + 审计上下文，一次性拆成 SSE 事件

    failover 返回的是原始字节流：这里按 \\n\\n 切成完整事件，
    只把带 data 载荷的事件往下游抛，并在 finally 里关闭上游。
    """

    def __init__(self, upstream: Any, audit_ctx: Any = None, requested_model: str = ""):
        self.upstream = upstream
        self.audit_ctx = audit_ctx
        self.requested_model = requested_model
        # 流对象上带着 failover 写入的 model_name/request_id/attempt_key
        self.monitor = StreamPerformanceMonitor.from_stream(upstream)

    def events(self) -> AsyncIterator[str]:
        """产出 SSE 事件；[DONE] 以原样字符串产出，供调用方判断正常收尾"""
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[str]:
        parser = SSEEventParser(normalize=False)
        try:
            async for chunk in self.upstream:
                if not chunk:
                    continue
                for event in parser.feed(chunk):
                    self.monitor.observe(event)
                    data = extract_data(event)
                    if data is None:
                        continue
                    if data.strip() == DONE_MARKER:
                        yield DONE_MARKER
                        continue
                    yield event
        finally:
            self.close()

    def close(self) -> None:
        """关闭上游连接；重复调用安全

        failover 返回的是 StreamResponseWrapper，本身没有 close，
        要回落到原始 aiohttp response 才能释放连接。
        """
        upstream = self.upstream
        self.upstream = None
        if upstream is None:
            return
        target = getattr(upstream, "original_response", upstream)
        close = getattr(target, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:  # noqa: BLE001 - 关闭失败不影响结果
                logger.debug(f"关闭 Agent 上游流失败: {exc}")


class AgentLLMClient:
    """调用网关故障转移管理器完成一次流式对话"""

    def __init__(
        self,
        failover_provider: Callable[[], Any],
        audit: Any = None,
    ):
        self.failover_provider = failover_provider
        self.audit = audit

    async def open_stream(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        fallback_model: str = "",
        temperature: float = 0.2,
    ) -> AgentUpstreamStream:
        """建立上游流；等首块、错误分类与重试都由 failover 负责"""
        failover = self.failover_provider()
        if failover is None:
            raise RuntimeError("网关尚未初始化完成，请稍后重试")

        request = {
            "model": model,
            "messages": messages,
            "stream": True,
            "temperature": temperature,
            # 不显式加 stream_options：部分兼容平台会因未知字段直接 400，
            # 拿不到 usage 时审计仍有 output_chars 兜底
        }
        if tools:
            request["tools"] = tools
            request["tool_choice"] = "auto"

        try:
            return await self._call(failover, request, model)
        except Exception as exc:  # noqa: BLE001 - 配置了兜底模型时再试一次
            if fallback_model and fallback_model != model:
                logger.warning(f"Agent 模型 {model} 失败，回退 {fallback_model}: {exc}")
                request["model"] = fallback_model
                return await self._call(failover, request, fallback_model)
            raise

    async def _call(self, failover: Any, request: Dict[str, Any], model: str) -> AgentUpstreamStream:
        audit_ctx = self._new_audit_ctx(model, request)
        upstream = await failover.chat_completion_stream(request, audit_ctx)
        if upstream is None:
            raise RuntimeError("上游流为空")
        return AgentUpstreamStream(upstream, audit_ctx, requested_model=model)

    async def consume(self, stream: AgentUpstreamStream) -> AsyncIterator[Dict[str, Any]]:
        """边走边产出正文增量，结束后给出一条完整 message

        产出：
        - {"type": "text", "text": "..."}   新增正文，可直接推给前端
        - {"type": "end", "result": AgentStreamResult}  流正常结束
        - {"type": "error", ...}  兜底（正常情况下 failover 已经抛异常）

        工具调用分片在 accumulator 里累积，直到流结束才拼好，
        所以 tool_calls 不会以半截参数的形式出现在界面上。
        """
        accumulator = AssistantStreamAccumulator()
        done_sent = False
        try:
            async for event in stream.events():
                if event == DONE_MARKER:
                    done_sent = True
                    break
                payload = parse_chunk(event)
                if payload is None:
                    continue
                added = accumulator.feed(payload)
                if added:
                    yield {"type": "text", "text": added}
        finally:
            # 提前结束（停止按钮/切会话）时 done_sent 仍为 False，审计记 aborted
            _finalize_audit(stream.audit_ctx, stream.monitor, done_sent)
            stream.close()

        yield {
            "type": "end",
            "result": AgentStreamResult(
                message=accumulator.message(),
                usage=accumulator.usage,
                model=stream.requested_model or _display_model(stream, accumulator),
            ),
        }

    def _new_audit_ctx(self, model: str, request: Dict[str, Any]) -> Any:
        """Agent 对话的审计上下文；没配审计时返回 None"""
        if self.audit is None:
            return None
        return self.audit.new_context(
            endpoint="agent_chat",
            selector=model,
            stream=True,
            msg_count=len(request.get("messages") or []),
            api_user="admin",
        )


def _finalize_audit(audit_ctx: Any, monitor: StreamPerformanceMonitor, done_sent: bool) -> None:
    """流式审计收尾：补齐用量、标记 aborted；异常只降级为不统计"""
    if audit_ctx is None:
        return
    try:
        stats = monitor.finish()
        audit_ctx.finalize_last(stats, aborted=not done_sent, done_sent=done_sent)
    except Exception as exc:  # noqa: BLE001 - 审计收尾不得影响对话
        logger.debug(f"Agent 流式审计收尾失败: {exc}")


def _display_model(stream: AgentUpstreamStream, accumulator: AssistantStreamAccumulator) -> str:
    """对外展示的模型名：优先别名解析后的上游模型，没拿到时回退上游 id"""
    name = getattr(stream.monitor, "model_name", "") or ""
    if name and name != "unknown":
        return name
    return accumulator.upstream_id or ""
