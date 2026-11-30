"""透传路由文件接口 - /admin/passthrough/*

一条路由一个文件，管理台按路由独立预演、保存、删除。
写盘成功后触发一次优雅热重载，不需要重启服务。
"""
import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from openai_proxy.config_store.routes import PatchRequest
from openai_proxy.config_store.service import ConfigConflict, ConfigInvalid
from openai_proxy.core.api_errors import ApiError
from openai_proxy.passthrough.files import PassthroughFileStore

ReloadCallback = Callable[[], Awaitable[Any]]


class CreatePassthroughRequest(BaseModel):
    """新增一条透传路由"""

    name: str = Field(..., min_length=1, max_length=80, description="路由名，同时作为文件名")
    config: Dict[str, Any] = Field(default_factory=dict, description="路由配置")
    reload: bool = Field(True, description="写盘后是否触发热重载")


def build_passthrough_router(
    provider: Callable[[], PassthroughFileStore],
    reload_callback: Optional[ReloadCallback] = None,
) -> APIRouter:
    """构建透传路由文件路由"""
    router = APIRouter()

    def store() -> PassthroughFileStore:
        return provider()

    async def refresh(reload: bool) -> Dict[str, Any]:
        if not reload or reload_callback is None:
            return {"reloaded": False, "message": "未触发热重载"}
        return await reload_callback()

    @router.get("/admin/passthrough")
    async def list_routes() -> Dict[str, Any]:
        return await asyncio.to_thread(store().list)

    @router.get("/admin/passthrough/{name}")
    async def get_route(name: str) -> Dict[str, Any]:
        try:
            return await asyncio.to_thread(store().detail, name)
        except FileNotFoundError as exc:
            raise ApiError(404, "passthrough_not_found", str(exc)) from exc

    @router.post("/admin/passthrough")
    async def create_route(body: CreatePassthroughRequest) -> Dict[str, Any]:
        try:
            result = await asyncio.to_thread(store().create, body.name, body.config)
        except FileExistsError as exc:
            raise ApiError(409, "passthrough_exists", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc
        if not result.get("valid"):
            raise ApiError(400, "validation_failed", "透传路由校验未通过", {"errors": result.get("errors", [])})
        result["reload"] = await refresh(body.reload)
        return result

    @router.post("/admin/passthrough/{name}/config/plan")
    async def plan_route(name: str, body: PatchRequest) -> Dict[str, Any]:
        try:
            return await asyncio.to_thread(store().plan, name, body.ops, body.version)
        except FileNotFoundError as exc:
            raise ApiError(404, "passthrough_not_found", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc

    @router.post("/admin/passthrough/{name}/config/apply")
    async def apply_route(name: str, body: PatchRequest) -> Dict[str, Any]:
        try:
            result = await asyncio.to_thread(
                store().apply, name, body.ops, body.version, body.note
            )
        except ConfigConflict as exc:
            raise ApiError(
                409,
                "config_conflict",
                "透传路由已在别处被修改，请刷新后重试",
                {"expected": exc.expected, "actual": exc.actual},
            ) from exc
        except ConfigInvalid as exc:
            raise ApiError(400, "validation_failed", exc.message, {"errors": exc.errors}) from exc
        except FileNotFoundError as exc:
            raise ApiError(404, "passthrough_not_found", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc

        if not result.get("valid"):
            raise ApiError(400, "validation_failed", "透传路由校验未通过", {"errors": result.get("errors", [])})
        result["reload"] = await refresh(body.reload)
        return result

    @router.delete("/admin/passthrough/{name}")
    async def delete_route(name: str, reload: bool = True) -> Dict[str, Any]:
        try:
            result = await asyncio.to_thread(store().delete, name)
        except FileNotFoundError as exc:
            raise ApiError(404, "passthrough_not_found", str(exc)) from exc
        result["reload"] = await refresh(reload)
        return result

    return router
