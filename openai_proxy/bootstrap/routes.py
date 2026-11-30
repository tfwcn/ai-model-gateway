"""首次启动引导接口 - /admin/bootstrap"""
import asyncio
from typing import Any, Callable, Dict

from fastapi import APIRouter
from pydantic import BaseModel, Field

from openai_proxy.bootstrap.service import BootstrapService
from openai_proxy.core.api_errors import ApiError


class BootstrapRequest(BaseModel):
    """首次启动的第一个平台"""

    base_url: str = Field(..., description="OpenAI 兼容 baseUrl")
    model: str = Field(..., description="模型名")
    api_key: str = Field("", description="明文只写入加密密钥库；平台文件里保存占位符")
    platform: str = Field("bootstrap", max_length=64, description="平台名；会写入插件目录")
    alias: str = Field("agent", max_length=64)
    timeout: int = Field(120, ge=1, le=3600)


def build_bootstrap_router(service_provider: Callable[[], BootstrapService]) -> APIRouter:
    router = APIRouter()

    @router.get("/admin/bootstrap/status")
    async def bootstrap_status() -> Dict[str, Any]:
        return await asyncio.to_thread(service_provider().status)

    @router.post("/admin/bootstrap")
    async def bootstrap(body: BootstrapRequest) -> Dict[str, Any]:
        service = service_provider()
        try:
            return await asyncio.to_thread(
                service.configure,
                body.base_url,
                body.model,
                body.api_key,
                body.platform,
                body.alias,
                body.timeout,
            )
        except ValueError as exc:
            raise ApiError(400, "bootstrap_invalid", str(exc)) from exc

    return router