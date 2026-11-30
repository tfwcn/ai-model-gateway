"""数据源管理与预览服务

预览一律使用临时实例：不写配置、不启动调度器，失败也不会影响线上插件。
"""
import logging
from typing import Any, Callable, Dict, List, Optional

from openai_proxy.core.base_plugin import PLUGIN_API_VERSION
from openai_proxy.core.config_manager import ConfigManager
from openai_proxy.core.plugin_registry import PluginDescriptor
from openai_proxy.sources.contract import DataSourcePreview
from openai_proxy.sources.platform_files import PlatformFileStore

logger = logging.getLogger(__name__)


class SourceService:
    """数据源列表、校验、预览与重载"""

    def __init__(
        self,
        config_manager: ConfigManager,
        reload_callback: Optional[Callable[[], Any]] = None,
        boot_report_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    ):
        self.config_manager = config_manager
        self.reload_callback = reload_callback
        self.boot_report_provider = boot_report_provider
        self.platform_files = PlatformFileStore(config_manager.plugin_manager.registry)

    @property
    def plugin_manager(self):
        return self.config_manager.plugin_manager

    # ---------- 列表 ----------

    def list_sources(self) -> Dict[str, Any]:
        """当前平台与插件状态"""
        snapshot = self.config_manager.current
        items = []
        for platform_name, config in snapshot.platform_configs.items():
            if not isinstance(config, dict):
                continue
            plugin_config = config.get("plugin") or {}
            descriptor = self.plugin_manager.registry.resolve(plugin_config.get("code"))
            instance = self.plugin_manager.get_plugin(platform_name)
            models = snapshot.models.get(platform_name) or []
            items.append({
                "platform": platform_name,
                "baseUrl": config.get("baseUrl"),
                "has_plugin": bool(plugin_config),
                "plugin": descriptor.to_dict() if descriptor else None,
                # model_count 保留给旧调用方；models 供管理台展示模型清单
                "model_count": len(models),
                "models": [
                    {
                        # name 是带平台前缀的 selector，model 是上游真实模型名
                        "name": model.name,
                        "model": model.model,
                        "enabled": bool(model.enabled),
                    }
                    for model in models
                ],
                "scheduler": self._scheduler_status(instance),
                "enabled": bool(config.get("enabled", True)),
            })

        payload: Dict[str, Any] = {"items": items, "config_version": snapshot.config_version}
        if self.boot_report_provider is not None:
            payload["boot"] = self.boot_report_provider()
        return payload

    @staticmethod
    def _scheduler_status(instance: Any) -> Optional[Dict[str, Any]]:
        if instance is None or not hasattr(instance, "get_scraper_status"):
            return None
        try:
            return instance.get_scraper_status()
        except Exception as exc:  # noqa: BLE001 - 状态读取失败不影响列表
            return {"error": str(exc)}

    # ---------- 平台配置文件 ----------

    def list_platform_files(self) -> Dict[str, Any]:
        """插件目录里的平台配置（插件自动发现，不需要注册）"""
        return self.platform_files.list()

    def platform_file(self, platform_name: str) -> Dict[str, Any]:
        """单个平台配置的脱敏视图"""
        return self.platform_files.detail(platform_name)

    def plan_platform_file(self, platform_name: str, ops: List[Dict[str, Any]], version: Optional[str] = None) -> Dict[str, Any]:
        """预演平台配置补丁"""
        return self.platform_files.plan(platform_name, ops, version)

    def apply_platform_file(
        self,
        platform_name: str,
        ops: List[Dict[str, Any]],
        version: Optional[str] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """写回平台配置（保存后由调用方触发优雅重载）"""
        return self.platform_files.apply(platform_name, ops, version, note)

    def delete_platform_file(self, platform_name: str, note: str = "") -> Dict[str, Any]:
        """删除平台配置文件（先备份），用于 Agent 的删除平台动作"""
        return self.platform_files.delete(platform_name, note)

    # ---------- 校验 ----------

    async def validate(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """只做导入与契约检查，不发网络请求"""
        descriptor, plugin_config, error = self._resolve_target(payload)
        if error:
            return {"ok": False, "errors": [error]}
        if descriptor.plugin_api > PLUGIN_API_VERSION:
            return {
                "ok": False,
                "errors": [f"插件需要契约版本 {descriptor.plugin_api}，当前支持 {PLUGIN_API_VERSION}"],
                "plugin": descriptor.to_dict(),
            }

        loaded = self.plugin_manager.loader.load_class(descriptor)
        if loaded is None:
            return {"ok": False, "errors": ["插件入口无法导入"], "plugin": descriptor.to_dict()}

        instance = self.plugin_manager.loader.create_instance(
            descriptor,
            plugin_config,
            api_key=payload.get("api_key"),
            base_url=payload.get("base_url"),
            cache_ttl=int(plugin_config.get("cache_timeout", 300) or 300),
        )
        if instance is None:
            return {"ok": False, "errors": ["插件类实例化失败"], "plugin": descriptor.to_dict()}

        try:
            info = instance.describe() if hasattr(instance, "describe") else {}
        finally:
            await _safe_close(instance)
        return {
            "ok": True,
            "plugin": descriptor.to_dict(),
            "describe": info,
            "requires_api_key": descriptor.manifest.requires_api_key,
            "requires_base_url": descriptor.manifest.requires_base_url,
        }

    # ---------- 预览 ----------

    async def preview(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """dry-run：临时实例调用 preview()，结束后立即关闭"""
        descriptor, plugin_config, error = self._resolve_target(payload)
        if error:
            return {"ok": False, "plugin": None, "preview": DataSourcePreview(ok=False, errors=[error]).to_dict()}
        if descriptor.plugin_api > PLUGIN_API_VERSION:
            return {
                "ok": False,
                "plugin": descriptor.to_dict(),
                "preview": DataSourcePreview(
                    ok=False,
                    errors=[f"插件需要契约版本 {descriptor.plugin_api}，当前支持 {PLUGIN_API_VERSION}"],
                ).to_dict(),
            }

        timeout = float(payload.get("timeout") or 30)
        instance = self.plugin_manager.loader.create_instance(
            descriptor,
            plugin_config,
            api_key=payload.get("api_key"),
            base_url=payload.get("base_url"),
            cache_ttl=int(plugin_config.get("cache_timeout", 300) or 300),
        )
        if instance is None:
            return {
                "ok": False,
                "plugin": descriptor.to_dict(),
                "preview": DataSourcePreview(ok=False, errors=["插件类实例化失败"]).to_dict(),
            }

        try:
            preview = await instance.preview(plugin_config, timeout=timeout)
            data = preview.to_dict() if hasattr(preview, "to_dict") else preview
        except Exception as exc:  # noqa: BLE001 - 预览失败返回结构化结果
            data = DataSourcePreview(
                ok=False,
                errors=[f"{type(exc).__name__}: {exc}"],
            ).to_dict()
        finally:
            await _safe_close(instance)

        return {
            "ok": bool(data.get("ok")),
            "platform": payload.get("platform"),
            "plugin": descriptor.to_dict(),
            "preview": data,
        }

    # ---------- 重载 ----------

    async def reload(self, platform_name: str) -> Dict[str, Any]:
        """强制丢弃实例并按当前配置重载"""
        await self.plugin_manager.invalidate(platform_name)
        if self.reload_callback is None:
            return {"reloaded": False, "message": "服务未提供重载回调"}
        return await self.reload_callback()

    # ---------- 内部 ----------

    def _resolve_target(self, payload: Dict[str, Any]):
        """从平台名或 code 解析出 descriptor 与 plugin 配置"""
        platform_name = str(payload.get("platform") or "").strip()
        snapshot = self.config_manager.current
        platform_config = snapshot.platform_configs.get(platform_name) if platform_name else None

        plugin_config = payload.get("plugin_config")
        if not isinstance(plugin_config, dict):
            plugin_config = {}
        if platform_name and isinstance(platform_config, dict):
            plugin_config = {**(platform_config.get("plugin") or {}), **plugin_config}
            # 预览已有平台时沿用平台凭据；请求体显式给了才覆盖
            payload.setdefault("api_key", platform_config.get("apiKey"))
            payload.setdefault("base_url", platform_config.get("baseUrl"))
        if not plugin_config.get("code"):
            code = str(payload.get("code") or "").strip()
            if code:
                plugin_config["code"] = code

        code = str(plugin_config.get("code") or "").strip()
        if not code:
            return None, plugin_config, "缺少 platform 或 plugin.code"

        descriptor = self.plugin_manager.registry.resolve(code)
        if descriptor is None:
            return None, plugin_config, f"无法解析插件: {code}"
        # 平台配置内聚在插件目录时，预览也要能拿到 baseUrl / 密钥
        bundled = descriptor.manifest.platform or {}
        if isinstance(bundled, dict):
            if not payload.get("base_url") and bundled.get("baseUrl"):
                payload["base_url"] = bundled.get("baseUrl")
            if not payload.get("api_key") and bundled.get("apiKey"):
                payload["api_key"] = self._resolve_placeholder(bundled.get("apiKey"))
        return descriptor, plugin_config, ""

    def _resolve_placeholder(self, value: Any) -> Any:
        """解析 ${secret:NAME} 与 ${ENV}，预览时不会把明文写盘"""
        if not isinstance(value, str):
            return value
        loader = getattr(self.config_manager, "loader", None)
        secret_store = getattr(loader, "secret_store", None)
        if secret_store is not None:
            value = secret_store.resolve_placeholders(value)
        plugin_manager = getattr(self.config_manager, "plugin_manager", None)
        if plugin_manager is not None:
            value = plugin_manager.resolve_env_vars(value)
        return value

    async def activate_preview_instance(self, descriptor: PluginDescriptor, plugin_config: Dict[str, Any]):
        """给 Agent 复用：创建一个临时实例（调用方负责关闭）"""
        return self.plugin_manager.loader.create_instance(
            descriptor,
            plugin_config,
            cache_ttl=int(plugin_config.get("cache_timeout", 300) or 300),
        )


async def _safe_close(instance: Any) -> None:
    """收尾临时实例；异常只记录，不影响预览结果"""
    import inspect

    try:
        closer = getattr(instance, "close", None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result
            return
        stopper = getattr(instance, "stop_scheduler", None)
        if callable(stopper):
            result = stopper()
            if inspect.isawaitable(result):
                await result
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"关闭临时插件实例失败: {exc}")
