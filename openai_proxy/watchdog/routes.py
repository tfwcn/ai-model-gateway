"""看门狗接口 - /admin/watchdog/*"""
import asyncio
from typing import Any, Callable, Dict

from fastapi import APIRouter

from openai_proxy.core.api_errors import ApiError
from openai_proxy.watchdog.service import HotReloadWatchdog


def build_watchdog_router(provider: Callable[[], HotReloadWatchdog]) -> APIRouter:
    router = APIRouter()

    def watchdog() -> HotReloadWatchdog:
        instance = provider()
        if instance is None:
            raise ApiError(503, "watchdog_disabled", "热更新看门狗未启动")
        return instance

    @router.get("/admin/watchdog/status")
    async def status() -> Dict[str, Any]:
        return await asyncio.to_thread(watchdog().status)

    @router.post("/admin/watchdog/reload")
    async def reload_now() -> Dict[str, Any]:
        return await watchdog().reload_now("manual")

    return router