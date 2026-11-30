"""动态插件加载器

- 目录插件按包加载，支持 `from .helper import ...`
- 每次重载使用带内容哈希的新包名，插件本地子模块也会重新执行
- 类发现优先 manifest.class，其次 PLUGIN_CLASS，最后找 BasePlugin 子类
"""
import importlib.util
import inspect
import logging
import os
import re
import sys
import types
from dataclasses import dataclass
from typing import Any, Dict, Optional

from openai_proxy.core.base_plugin import BasePlugin
from openai_proxy.core.plugin_registry import PluginDescriptor

logger = logging.getLogger(__name__)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_]")


@dataclass
class LoadedPluginClass:
    """一次类加载的结果"""

    descriptor: PluginDescriptor
    module: types.ModuleType
    plugin_class: type
    module_name: str
    file_hash: str


class DynamicPluginLoader:
    """负责把插件文件变成可实例化的类"""

    def __init__(self) -> None:
        # (source, plugin_id) -> (module_name, file_hash)
        self._loaded: Dict[tuple, tuple] = {}

    def load_class(self, descriptor: PluginDescriptor, force: bool = False) -> Optional[LoadedPluginClass]:
        """加载插件入口模块并找到插件类"""
        entry = descriptor.entry_path
        if not entry or not os.path.isfile(entry):
            logger.error(f"插件入口不存在: {descriptor.code}")
            return None

        file_hash = descriptor.file_hash()
        key = (descriptor.source, descriptor.plugin_id)
        cached = self._loaded.get(key)
        if cached and not force and cached[1] == file_hash:
            module = sys.modules.get(cached[0])
            if module is not None:
                plugin_class = self._find_class(module, descriptor)
                if plugin_class is not None:
                    return LoadedPluginClass(descriptor, module, plugin_class, cached[0], file_hash)

        if cached:
            self._drop_modules(cached[0])

        try:
            if descriptor.directory:
                module = self._exec_package(descriptor, file_hash)
            else:
                module = self._exec_file(descriptor, file_hash)
        except Exception as exc:  # noqa: BLE001 - 加载失败要保留旧实例
            logger.error(f"加载插件 {descriptor.code} 失败: {type(exc).__name__}: {exc}", exc_info=True)
            return None

        plugin_class = self._find_class(module, descriptor)
        if plugin_class is None:
            logger.error(f"插件 {descriptor.code} 找不到 BasePlugin 子类")
            return None

        self._loaded[key] = (module.__name__, file_hash)
        return LoadedPluginClass(descriptor, module, plugin_class, module.__name__, file_hash)

    def create_instance(
        self,
        descriptor: PluginDescriptor,
        plugin_config: Dict[str, Any],
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        cache_ttl: int = 300,
        force: bool = False,
    ) -> Any:
        """加载类并构建实例；失败返回 None"""
        loaded = self.load_class(descriptor, force=force)
        if loaded is None:
            return None

        kwargs: Dict[str, Any] = {
            "cache_ttl": cache_ttl,
            "plugin_config": plugin_config,
        }
        if descriptor.directory:
            # 插件私有数据统一放在插件目录下，避免污染 data/ 根目录
            kwargs["plugin_data_dir"] = os.path.join(descriptor.directory, "cache")
        if api_key is not None:
            kwargs["api_key"] = api_key
        if base_url is not None:
            kwargs["base_url"] = base_url

        try:
            instance = loaded.plugin_class(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 构造失败不能影响旧实例
            logger.error(
                f"实例化插件 {descriptor.code} 失败: {type(exc).__name__}: {exc}",
                exc_info=True,
            )
            return None

        if hasattr(instance, "attach_manifest"):
            instance.attach_manifest(descriptor.manifest.raw)
        instance._plugin_descriptor = descriptor
        instance._plugin_file_hash = loaded.file_hash
        return instance

    # ---------- 内部 ----------

    def _exec_package(self, descriptor: PluginDescriptor, file_hash: str) -> types.ModuleType:
        """把插件目录作为包加载，入口文件作为子模块执行"""
        directory = os.path.abspath(descriptor.directory or "")
        entry = os.path.abspath(descriptor.entry_path or "")
        unique = self._module_name(descriptor, file_hash)

        package = types.ModuleType(unique)
        package.__path__ = [directory]  # type: ignore[attr-defined]
        package.__package__ = unique
        package.__file__ = os.path.join(directory, "__init__.py")
        sys.modules[unique] = package

        relative = os.path.relpath(entry, directory)
        parts = relative[:-3].split(os.sep) if relative.endswith(".py") else relative.split(os.sep)
        # 入口在子目录时，先补出中间包，保证相对导入能解析
        parent = unique
        for index, part in enumerate(parts[:-1]):
            parent = f"{parent}.{part}"
            namespace = types.ModuleType(parent)
            namespace.__path__ = [os.path.join(directory, *parts[:index + 1])]  # type: ignore[attr-defined]
            namespace.__package__ = parent
            sys.modules[parent] = namespace

        module_name = f"{unique}.{'.'.join(parts)}"
        spec = importlib.util.spec_from_file_location(module_name, entry)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法创建入口模块: {entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    def _exec_file(self, descriptor: PluginDescriptor, file_hash: str) -> types.ModuleType:
        """单文件插件按普通模块加载"""
        entry = os.path.abspath(descriptor.entry_path or "")
        unique = self._module_name(descriptor, file_hash)
        spec = importlib.util.spec_from_file_location(unique, entry)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法创建模块: {entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[unique] = module
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _module_name(descriptor: PluginDescriptor, file_hash: str) -> str:
        safe_id = _SAFE_NAME_RE.sub("_", descriptor.plugin_id)
        safe_source = _SAFE_NAME_RE.sub("_", descriptor.source)
        return f"gateway_plugin_{safe_source}_{safe_id}_{file_hash[:12]}"

    @staticmethod
    def _find_class(module: types.ModuleType, descriptor: PluginDescriptor) -> Optional[type]:
        """按 manifest → PLUGIN_CLASS → 子类发现的顺序找插件类"""
        candidates = []
        if descriptor.manifest.class_name:
            candidates.append(descriptor.manifest.class_name)
        declared = getattr(module, "PLUGIN_CLASS", "")
        if declared:
            candidates.append(declared)

        for name in candidates:
            candidate = getattr(module, name, None)
            if inspect.isclass(candidate) and issubclass(candidate, BasePlugin) and candidate is not BasePlugin:
                return candidate

        for _, candidate in vars(module).items():
            if (
                inspect.isclass(candidate)
                and issubclass(candidate, BasePlugin)
                and candidate is not BasePlugin
                and candidate.__module__ == module.__name__
            ):
                return candidate
        return None

    @staticmethod
    def _drop_modules(module_name: str) -> None:
        """删除旧包及其子模块，避免重载后仍命中缓存"""
        for name in list(sys.modules):
            if name == module_name or name.startswith(f"{module_name}."):
                sys.modules.pop(name, None)
