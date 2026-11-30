import asyncio
import importlib
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from openai_proxy.core.base_plugin import PLUGIN_API_VERSION
from openai_proxy.core.dynamic_plugins import DynamicPluginLoader
from openai_proxy.core.plugin_registry import PluginDescriptor, PluginRegistry

logger = logging.getLogger(__name__)


class PluginManager:
    """插件管理器 - 负责解析、加载和执行插件

    新架构下按 `plugin.code` 交给 PluginRegistry 解析；无法识别的旧写法
    仍然走 `importlib.import_module`，保证现有配置和测试不被破坏。
    """

    def __init__(
        self,
        registry: Optional[PluginRegistry] = None,
        loader: Optional[DynamicPluginLoader] = None,
    ):
        self.registry = registry or PluginRegistry.from_env()
        self.loader = loader or DynamicPluginLoader()
        # 平台名（或旧式模块名）→ 插件实例
        self._plugins: Dict[str, Any] = {}
        # 用于判断是否需要重建实例：code + 文件哈希 + 配置 + 凭据
        self._signatures: Dict[str, str] = {}

    @staticmethod
    def resolve_env_vars(value: str) -> str:
        """解析并替换字符串中的环境变量占位符 ${VAR_NAME}"""
        if not isinstance(value, str):
            return value

        def replace_match(match):
            var_name = match.group(1)
            return os.getenv(var_name, match.group(0))

        return re.sub(r"\$\{([^}]+)\}", replace_match, value)

    # ---------- 创建 ----------

    async def create_plugin_instance(
        self,
        plugin_config: Dict[str, Any],
        platform_name: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        force: bool = False,
    ) -> Any:
        """创建（或复用）插件实例，不调用 get_models"""
        plugin_code = (plugin_config or {}).get("code")
        if not plugin_code:
            logger.warning("插件配置缺少 code 字段")
            return None

        cache_ttl = (plugin_config or {}).get("cache_timeout", 300)
        descriptor = self.registry.resolve(plugin_code)
        if descriptor is not None:
            if descriptor.plugin_api > PLUGIN_API_VERSION:
                logger.error(
                    f"插件 {plugin_code} 需要契约版本 {descriptor.plugin_api}，"
                    f"当前只支持 {PLUGIN_API_VERSION}"
                )
                return None
            return await self._create_registered(
                descriptor, plugin_config, platform_name, api_key, base_url, cache_ttl, force
            )

        return await self._create_legacy(
            str(plugin_code), plugin_config, platform_name, api_key, base_url, cache_ttl, force
        )

    async def _create_registered(
        self,
        descriptor: PluginDescriptor,
        plugin_config: Dict[str, Any],
        platform_name: Optional[str],
        api_key: Optional[str],
        base_url: Optional[str],
        cache_ttl: int,
        force: bool,
    ) -> Any:
        key = platform_name or descriptor.plugin_id
        signature = self._signature(descriptor, plugin_config, api_key, base_url)
        existing = self._plugins.get(key)
        if existing is not None and not force and self._signatures.get(key) == signature:
            logger.debug(f"复用插件实例: {descriptor.code} ({key})")
            return existing

        instance = self.loader.create_instance(
            descriptor,
            plugin_config,
            api_key=api_key,
            base_url=base_url,
            cache_ttl=cache_ttl,
        )
        if instance is None:
            # 新实例失败时保留旧实例，避免一次坏改动把线上插件打掉
            if existing is not None:
                logger.error(f"插件 {descriptor.code} 重载失败，继续使用旧实例")
                return existing
            return None

        if existing is not None:
            await self._close_instance(existing)
        self._plugins[key] = instance
        self._signatures[key] = signature
        logger.info(f"✓ 插件实例已创建: {descriptor.code} ({key})")
        return instance

    async def _create_legacy(
        self,
        plugin_code: str,
        plugin_config: Dict[str, Any],
        platform_name: Optional[str],
        api_key: Optional[str],
        base_url: Optional[str],
        cache_ttl: int,
        force: bool,
    ) -> Any:
        """旧写法：importlib 导入模块，按模块名猜类名"""
        key = platform_name or plugin_code.split(".")[-1]
        signature = self._signature(None, plugin_config, api_key, base_url) + f":{plugin_code}"
        existing = self._plugins.get(key)
        if existing is not None and not force and self._signatures.get(key) == signature:
            return existing

        try:
            module = importlib.import_module(plugin_code)
            plugin_class = self._legacy_class(module, plugin_code)
            if plugin_class is None:
                return existing
            kwargs = {
                "api_key": api_key if api_key is not None else "",
                "cache_ttl": cache_ttl,
                "plugin_config": plugin_config,
            }
            # 旧测试/旧插件的构造函数不一定接受 base_url
            if base_url is not None:
                kwargs["base_url"] = base_url
            instance = plugin_class(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 插件失败保留旧实例
            logger.error(f"创建插件实例 {plugin_code} 时发生错误: {exc}")
            return existing

        if existing is not None:
            await self._close_instance(existing)
        self._plugins[key] = instance
        self._signatures[key] = signature
        logger.info(f"✓ 旧式插件实例已创建: {plugin_code}")
        return instance

    # ---------- 加载模型 ----------

    async def load_plugin_models(
        self,
        plugin_config: Dict[str, Any],
        platform_name: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> List[str]:
        """加载插件并获取模型列表"""
        plugin_code = (plugin_config or {}).get("code")
        if not plugin_code:
            return []

        instance = await self.create_plugin_instance(
            plugin_config,
            platform_name=platform_name,
            api_key=api_key,
            base_url=base_url,
        )
        if instance is None:
            return []

        try:
            models = await instance.get_models(plugin_config)
            model_ids: List[str] = []
            for model in models or []:
                if hasattr(model, "model_id"):
                    model_ids.append(str(model.model_id))
                elif isinstance(model, dict):
                    model_ids.append(str(model.get("id") or model.get("model") or model.get("name")))
                else:
                    model_ids.append(str(model))
            logger.info(f"插件 {plugin_code} 成功加载 {len(model_ids)} 个模型")
            return model_ids
        except Exception as exc:  # noqa: BLE001 - 加载失败返回空列表
            logger.error(f"加载插件 {plugin_code} 时发生错误: {exc}", exc_info=True)
            return []

    # ---------- 实例管理 ----------

    def get_plugin(self, platform_name: str) -> Any:
        """获取指定平台的插件实例"""
        return self._plugins.get(platform_name)

    def list_instances(self) -> Dict[str, Any]:
        """当前已创建的插件实例（排障用）"""
        return dict(self._plugins)

    async def invalidate(self, platform_name: str, close: bool = True) -> None:
        """丢弃某个平台的实例，下次加载时重建"""
        instance = self._plugins.pop(platform_name, None)
        self._signatures.pop(platform_name, None)
        if instance is not None and close:
            await self._close_instance(instance)
        logger.info(f"插件实例已失效: {platform_name}")

    async def remove(self, platform_name: str) -> None:
        """平台被删除时关闭并移除实例"""
        await self.invalidate(platform_name, close=True)

    async def close_all(self) -> None:
        """服务关闭时收尾所有插件"""
        for name in list(self._plugins):
            await self.invalidate(name, close=True)

    # ---------- 内部 ----------

    @staticmethod
    def _signature(
        descriptor: Optional[PluginDescriptor],
        plugin_config: Dict[str, Any],
        api_key: Optional[str],
        base_url: Optional[str],
    ) -> str:
        payload = {
            "config": plugin_config or {},
            "api_key": api_key or "",
            "base_url": base_url or "",
        }
        file_hash = descriptor.file_hash() if descriptor is not None else ""
        return f"{file_hash}:{json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)}"

    @staticmethod
    async def _close_instance(instance: Any) -> None:
        """优先调用插件的 close()，旧插件回退 stop_scheduler()"""
        closer = getattr(instance, "close", None)
        try:
            if callable(closer):
                result = closer()
                if asyncio.iscoroutine(result):
                    await result
                return
            stopper = getattr(instance, "stop_scheduler", None)
            if callable(stopper):
                result = stopper()
                if asyncio.iscoroutine(result):
                    await result
        except Exception as exc:  # noqa: BLE001 - 收尾失败不能阻塞替换
            logger.warning(f"关闭插件实例失败: {exc}")

    @staticmethod
    def _legacy_class(module: Any, plugin_code: str) -> Optional[type]:
        module_name = plugin_code.split(".")[-1]
        candidates = [
            getattr(module, "PLUGIN_CLASS", "") if isinstance(getattr(module, "PLUGIN_CLASS", ""), str) else "",
            module_name.capitalize() + "Plugin",
            module_name.title().replace(" ", "") + "Plugin",
            module_name.upper() + "Plugin",
            "OpenRouterPlugin",
            "ModelScopePlugin",
            "NVIDIAPlugin",
        ]
        for class_name in candidates:
            if class_name and hasattr(module, class_name):
                return getattr(module, class_name)
        logger.error(f"插件 {plugin_code} 缺少对应的插件类，尝试了: {candidates}")
        return None

