"""Agent 的模型客户端

直接复用 ModelFailoverManager，不绕本机 HTTP：
别名、平台、`platform|model` 与裸模型名的解析逻辑与数据面完全一致。
"""
import logging
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


class AgentLLMClient:
    """调用网关故障转移管理器完成一次非流式对话"""

    def __init__(
        self,
        failover_provider: Callable[[], Any],
        audit: Any = None,
    ):
        self.failover_provider = failover_provider
        self.audit = audit

    async def complete(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        fallback_model: str = "",
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        """返回 assistant message 与用量信息"""
        failover = self.failover_provider()
        if failover is None:
            raise RuntimeError("网关尚未初始化完成，请稍后重试")

        request = {
            "model": model,
            "messages": messages,
            "stream": False,
            "temperature": temperature,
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

    async def _call(self, failover: Any, request: Dict[str, Any], model: str) -> Dict[str, Any]:
        audit_ctx = None
        if self.audit is not None:
            audit_ctx = self.audit.new_context(
                endpoint="agent_chat",
                selector=model,
                stream=False,
                msg_count=len(request.get("messages") or []),
                api_user="admin",
            )
        result = await failover.chat_completion_non_stream(request, audit_ctx)
        if not isinstance(result, dict):
            raise RuntimeError(f"上游返回了无法识别的结果: {type(result).__name__}")
        choices = result.get("choices") or []
        if not choices:
            raise RuntimeError("上游没有返回 choices")
        message = choices[0].get("message") or {}
        if not isinstance(message, dict):
            raise RuntimeError("上游返回的 message 格式不正确")
        return {
            "message": message,
            "usage": result.get("usage") or {},
            "model": model,
            "raw": result,
        }
