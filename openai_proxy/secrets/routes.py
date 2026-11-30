"""加密密钥库接口 - /admin/secrets

接口只返回名称与时间；明文只在配置加载时内部注入。
"""
import asyncio
from typing import Any, Callable, Dict

from fastapi import APIRouter
from pydantic import BaseModel, Field

from openai_proxy.core.api_errors import ApiError
from openai_proxy.secrets.store import SecretStore, SecretUnavailable


class SecretSetRequest(BaseModel):
    """写入密钥的请求体"""

    name: str = Field(..., min_length=1, max_length=128, description="配置里引用的名称")
    value: str = Field(..., min_length=1, description="明文密钥，只在内存与密文中出现")


def build_secrets_router(store_provider: Callable[[], SecretStore]) -> APIRouter:
    """构建密钥库路由"""
    router = APIRouter()

    @router.get("/admin/secrets")
    async def list_secrets() -> Dict[str, Any]:
        """列出密钥名称（不含明文）"""
        store = store_provider()
        items = await asyncio.to_thread(store.list_names)
        return {"enabled": store.enabled, "count": len(items), "items": items}

    @router.post("/admin/secrets")
    async def set_secret(body: SecretSetRequest) -> Dict[str, Any]:
        """新增或更新密钥"""
        store = store_provider()
        try:
            return await asyncio.to_thread(store.set, body.name, body.value)
        except SecretUnavailable as exc:
            raise ApiError(503, "secrets_unavailable", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_secret", str(exc)) from exc

    @router.delete("/admin/secrets/{name}")
    async def delete_secret(name: str) -> Dict[str, Any]:
        """删除密钥"""
        store = store_provider()
        removed = await asyncio.to_thread(store.delete, name)
        if not removed:
            raise ApiError(404, "secret_not_found", f"密钥不存在: {name}")
        return {"name": name, "removed": True}

    return router