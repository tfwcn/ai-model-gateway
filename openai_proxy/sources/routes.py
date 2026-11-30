"""数据源管理接口 - /admin/sources/*

鉴权与其它 /admin/* 一致，由 service.py 的中间件统一处理。
"""
import asyncio
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from openai_proxy.config_store.routes import PatchRequest
from openai_proxy.config_store.service import ConfigConflict, ConfigInvalid
from openai_proxy.core.api_errors import ApiError
from openai_proxy.sources.service import SourceService


class PreviewRequest(BaseModel):
    """预览请求：可以按平台名，也可以直接给插件 code"""

    platform: Optional[str] = Field(None, description="已有平台名")
    code: Optional[str] = Field(None, description="plugin.code，例如 dynamic.example")
    plugin_config: Dict[str, Any] = Field(default_factory=dict, description="临时插件配置")
    api_key: Optional[str] = Field(None, description="临时凭据；不落盘")
    base_url: Optional[str] = Field(None, description="临时 baseUrl；不落盘")
    timeout: float = Field(30, ge=0.1, le=300, description="预览超时（秒）")


class ValidateRequest(BaseModel):
    """静态校验请求"""

    platform: Optional[str] = None
    code: Optional[str] = None
    plugin_config: Dict[str, Any] = Field(default_factory=dict)
    api_key: Optional[str] = None
    base_url: Optional[str] = None


def build_sources_router(service_provider: Callable[[], SourceService]) -> APIRouter:
    """构建数据源路由"""
    router = APIRouter()

    @router.get("/admin/sources")
    async def list_sources() -> Dict[str, Any]:
        """当前平台、插件来源、版本与调度器状态"""
        return await asyncio.to_thread(service_provider().list_sources)

    @router.post("/admin/sources/validate")
    async def validate_source(body: ValidateRequest) -> Dict[str, Any]:
        """只做导入与契约检查，不发网络请求"""
        return await service_provider().validate(body.model_dump())

    @router.post("/admin/sources/preview")
    async def preview_source(body: PreviewRequest) -> Dict[str, Any]:
        """dry-run 预览：临时实例，不写配置、不启动调度器"""
        return await service_provider().preview(body.model_dump())

    # ---------- 平台配置文件（插件目录，自动发现） ----------

    @router.get("/admin/sources/platforms")
    async def list_platform_files() -> Dict[str, Any]:
        """所有带 platform.yaml 的插件平台，含可直接渲染的配置视图"""
        return await asyncio.to_thread(service_provider().list_platform_files)

    @router.get("/admin/sources/platforms/{platform_name}/config")
    async def platform_file(platform_name: str) -> Dict[str, Any]:
        """单个平台配置"""
        return await asyncio.to_thread(service_provider().platform_file, platform_name)

    @router.post("/admin/sources/platforms/{platform_name}/config/plan")
    async def plan_platform_file(platform_name: str, body: PatchRequest) -> Dict[str, Any]:
        """预演平台配置补丁，不写盘"""
        return await asyncio.to_thread(
            service_provider().plan_platform_file, platform_name, body.ops, body.version
        )

    @router.post("/admin/sources/platforms/{platform_name}/config/apply")
    async def apply_platform_file(platform_name: str, body: PatchRequest) -> Dict[str, Any]:
        """保存平台配置；写盘后按需优雅重载"""
        service = service_provider()
        try:
            result = await asyncio.to_thread(
                service.apply_platform_file, platform_name, body.ops, body.version, body.note
            )
        except ConfigConflict as exc:
            raise ApiError(
                409,
                "config_conflict",
                "平台配置已在别处被修改，请刷新后重试",
                {"expected": exc.expected, "actual": exc.actual},
            ) from exc
        except ConfigInvalid as exc:
            raise ApiError(400, "validation_failed", exc.message, {"errors": exc.errors}) from exc
        except FileNotFoundError as exc:
            raise ApiError(404, "platform_not_found", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc

        if not result.get("valid"):
            raise ApiError(
                400,
                "validation_failed",
                "平台配置校验未通过",
                {"errors": result.get("errors", [])},
            )

        if body.reload:
            outcome = await service.reload(platform_name)
            result["reload"] = outcome
            result["reloaded"] = bool(outcome.get("reloaded"))
            result["pending"] = bool(outcome.get("pending"))
        return result

    @router.post("/admin/sources/{platform_name}/reload")
    async def reload_source(platform_name: str) -> Dict[str, Any]:
        """强制重载指定平台插件"""
        result = await service_provider().reload(platform_name)
        if not result:
            raise ApiError(404, "source_not_found", f"平台不存在或无法重载: {platform_name}")
        return result

    return router
