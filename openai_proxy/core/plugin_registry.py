"""插件注册表

统一解析 `plugin.code` 的四种来源：
- builtin.<id>  运行时复制目录，缺失时回退种子
- plugin.<id>   旧写法，优先运行时复制目录，缺失时交给旧的 importlib 逻辑
- dynamic.<id>  Agent 生成
- market.<id>   市场安装（通过 lock.yaml 定位激活版本）
"""
import hashlib
import logging
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import yaml

from openai_proxy.core.base_plugin import PLUGIN_API_VERSION
from openai_proxy.core.plugin_manifest import (
    PluginManifest,
    discover_seed_manifests,
    load_manifest,
    manifest_from_dict,
)

logger = logging.getLogger(__name__)


@dataclass
class PluginDescriptor:
    """一个已解析的插件来源"""

    code: str
    plugin_id: str
    source: str
    manifest: PluginManifest
    directory: Optional[str] = None
    module_path: Optional[str] = None
    seed_path: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def plugin_api(self) -> int:
        return self.manifest.plugin_api

    @property
    def entry_path(self) -> Optional[str]:
        """入口文件：目录插件取 manifest.entry，单文件插件直接返回文件"""
        if self.directory:
            entry = os.path.join(self.directory, self.manifest.entry or "plugin.py")
            return entry if os.path.isfile(entry) else None
        return self.module_path

    def file_hash(self) -> str:
        """入口文件与 manifest 的内容哈希，用于判断是否需要重新加载"""
        digest = hashlib.sha256()
        for path in (self.entry_path, os.path.join(self.directory or "", "plugin.yaml")):
            if path and os.path.isfile(path):
                with open(path, "rb") as handle:
                    digest.update(handle.read())
        return digest.hexdigest()

    def to_dict(self) -> Dict[str, object]:
        return {
            "code": self.code,
            "id": self.plugin_id,
            "source": self.source,
            "version": self.version,
            "plugin_api": self.plugin_api,
            "directory": self.directory,
            "entry": self.entry_path,
            "warnings": list(self.warnings),
        }


class PluginRegistry:
    """按 `plugin.code` 解析插件来源"""

    def __init__(
        self,
        seed_dir: str = "plugin",
        runtime_dir: str = "data/plugins",
        plugin_api: int = PLUGIN_API_VERSION,
    ):
        self.seed_dir = seed_dir
        self.runtime_dir = runtime_dir
        self.plugin_api = plugin_api

    @classmethod
    def from_env(cls) -> "PluginRegistry":
        """从 models.yaml 的 runtime.plugins 构造

        名称保留 from_env 是为了兼容旧调用；实际不再读环境变量。
        """
        from openai_proxy.runtime_settings import RuntimeSettings

        settings = RuntimeSettings.from_file("models.yaml")
        return cls(
            seed_dir=settings.get("plugins.seed_dir"),
            runtime_dir=settings.get("plugins.runtime_dir"),
        )

    # ---------- 目录 ----------

    @property
    def builtin_dir(self) -> str:
        return os.path.join(self.runtime_dir, "builtin")

    @property
    def dynamic_dir(self) -> str:
        return os.path.join(self.runtime_dir, "dynamic")

    @property
    def config_dir(self) -> str:
        """配置型插件：只有 platform.yaml，没有代码"""
        return os.path.join(self.runtime_dir, "config")

    @property
    def market_dir(self) -> str:
        return os.path.join(self.runtime_dir, "market")

    # ---------- 解析 ----------

    def resolve(self, code: Optional[str]) -> Optional[PluginDescriptor]:
        """解析 code；无法识别时返回 None（由调用方决定是否走旧逻辑）"""
        text = str(code or "").strip()
        if not text:
            return None
        if text.startswith("builtin."):
            return self._resolve_builtin(text, text.split(".", 1)[1], fallback_legacy=False)
        if text.startswith("plugin."):
            return self._resolve_builtin(text, text.split(".", 1)[1], fallback_legacy=True)
        if text.startswith("dynamic."):
            return self._resolve_dynamic(text, text.split(".", 1)[1])
        if text.startswith("config."):
            return self._resolve_config(text, text.split(".", 1)[1])
        if text.startswith("market."):
            return self._resolve_market(text, text.split(".", 1)[1])
        return None

    def known_builtin_ids(self) -> List[str]:
        """种子与运行时里已知的内置插件 id，供配置迁移使用"""
        ids = {manifest.id for manifest in discover_seed_manifests(self.seed_dir)}
        if os.path.isdir(self.builtin_dir):
            ids.update(name for name in os.listdir(self.builtin_dir)
                       if os.path.isdir(os.path.join(self.builtin_dir, name)))
        return sorted(ids)

    def iter_available_codes(self) -> List[str]:
        """所有可注册的插件 code（builtin / dynamic / config / market）"""
        codes: List[str] = []
        seen = set()
        for plugin_id in self.known_builtin_ids():
            code = f"builtin.{plugin_id}"
            if code not in seen:
                seen.add(code)
                codes.append(code)
        for directory, prefix in (
            (self.dynamic_dir, "dynamic"),
            (self.config_dir, "config"),
            (self.market_dir, "market"),
        ):
            if not os.path.isdir(directory):
                continue
            for name in sorted(os.listdir(directory)):
                if name.startswith(".") or name == "lock.yaml":
                    continue
                path = os.path.join(directory, name)
                if not os.path.isdir(path):
                    if directory == self.dynamic_dir and name.endswith(".py"):
                        code = f"dynamic.{name[:-3]}"
                        if code not in seen:
                            seen.add(code)
                            codes.append(code)
                    continue
                if directory == self.market_dir:
                    for version in sorted(os.listdir(path)):
                        code = f"market.{name}"
                        if code not in seen and os.path.isdir(os.path.join(path, version)):
                            seen.add(code)
                            codes.append(code)
                else:
                    code = f"{prefix}.{name}"
                    if code not in seen:
                        seen.add(code)
                        codes.append(code)
        return codes

    def describe(self, code: Optional[str]) -> Optional[Dict[str, object]]:
        descriptor = self.resolve(code)
        return descriptor.to_dict() if descriptor else None

    # ---------- 内部 ----------

    def _resolve_builtin(self, code: str, plugin_id: str, fallback_legacy: bool) -> Optional[PluginDescriptor]:
        plugin_id = plugin_id.strip()
        runtime = os.path.join(self.builtin_dir, plugin_id)
        descriptor = self._descriptor_from_directory(code, plugin_id, "builtin", runtime)
        if descriptor:
            return descriptor

        if fallback_legacy:
            # 旧写法 `plugin.<module>`：没有运行时复制目录时交给 importlib，
            # 这样自定义模块和测试替身仍然可用
            return None

        seed_file = os.path.join(self.seed_dir, f"{plugin_id}.py")
        if os.path.isfile(seed_file):
            manifest = load_manifest(os.path.join(self.seed_dir, f"{plugin_id}.yaml"))
            if manifest is None:
                manifest = PluginManifest(id=plugin_id)
            manifest.id = plugin_id
            return PluginDescriptor(
                code=code,
                plugin_id=plugin_id,
                source="builtin-seed",
                manifest=manifest,
                module_path=seed_file,
                seed_path=seed_file,
            )

        if fallback_legacy:
            # 旧写法允许加载任意 `plugin.<module>`，由 PluginManager 走 importlib
            return None
        logger.warning(f"内置插件不存在: {plugin_id}")
        return None

    def _resolve_dynamic(self, code: str, plugin_id: str) -> Optional[PluginDescriptor]:
        plugin_id = plugin_id.strip()
        directory = os.path.join(self.dynamic_dir, plugin_id)
        descriptor = self._descriptor_from_directory(code, plugin_id, "dynamic", directory)
        if descriptor:
            return descriptor

        single_file = os.path.join(self.dynamic_dir, f"{plugin_id}.py")
        if os.path.isfile(single_file):
            manifest = load_manifest(os.path.join(self.dynamic_dir, f"{plugin_id}.yaml"))
            if manifest is None:
                manifest = PluginManifest(id=plugin_id)
            return PluginDescriptor(
                code=code,
                plugin_id=plugin_id,
                source="dynamic",
                manifest=manifest,
                module_path=single_file,
            )
        logger.warning(f"动态插件不存在: {plugin_id}")
        return None

    def _resolve_config(self, code: str, plugin_id: str) -> Optional[PluginDescriptor]:
        plugin_id = plugin_id.strip()
        directory = os.path.join(self.config_dir, plugin_id)
        descriptor = self._descriptor_from_directory(code, plugin_id, "config", directory)
        if descriptor:
            return descriptor
        logger.warning(f"配置型插件不存在: {plugin_id}")
        return None

    def _resolve_market(self, code: str, plugin_id: str) -> Optional[PluginDescriptor]:
        plugin_id = plugin_id.strip()
        lock = self._load_market_lock()
        version = (lock.get("plugins") or {}).get(plugin_id)
        if not version:
            logger.warning(f"市场插件未安装或未激活: {plugin_id}")
            return None
        directory = os.path.join(self.market_dir, plugin_id, str(version))
        descriptor = self._descriptor_from_directory(code, plugin_id, "market", directory)
        if descriptor:
            return descriptor
        logger.warning(f"市场插件目录不完整: {plugin_id}@{version}")
        return None

    def _descriptor_from_directory(
        self,
        code: str,
        plugin_id: str,
        source: str,
        directory: str,
    ) -> Optional[PluginDescriptor]:
        if not os.path.isdir(directory):
            return None
        manifest_path = os.path.join(directory, "plugin.yaml")
        manifest = load_manifest(manifest_path)
        if manifest is None:
            manifest = PluginManifest(id=plugin_id)
        manifest.id = manifest.id or plugin_id
        # 用户私有平台配置放在 platform.yaml：种子升级不会覆盖它
        platform_path = os.path.join(directory, "platform.yaml")
        if os.path.isfile(platform_path):
            try:
                with open(platform_path, "r", encoding="utf-8") as handle:
                    extra = yaml.safe_load(handle) or {}
                if isinstance(extra, dict):
                    manifest.platform = {**manifest.platform, **extra}
            except Exception as exc:  # noqa: BLE001 - 平台配置坏了只影响这个插件
                logger.error(f"读取 platform.yaml 失败: {platform_path}: {exc}")
        descriptor = PluginDescriptor(
            code=code,
            plugin_id=plugin_id,
            source=source,
            manifest=manifest,
            directory=directory,
        )
        if descriptor.entry_path is None:
            # 只有 platform.yaml 的目录视为「配置型插件」：静态平台也能把配置内聚过来
            if os.path.isfile(os.path.join(directory, "platform.yaml")):
                descriptor.warnings.append("config-only")
                return descriptor
            logger.error(f"插件入口文件不存在: {directory}/{manifest.entry}")
            return None
        if descriptor.plugin_api > self.plugin_api:
            logger.error(
                f"插件 {plugin_id} 需要契约版本 {descriptor.plugin_api}，"
                f"当前网关只支持 {self.plugin_api}"
            )
        return descriptor

    def _load_market_lock(self) -> Dict[str, object]:
        path = os.path.join(self.market_dir, "lock.yaml")
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
            return data if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001 - lock 坏了只影响市场插件
            logger.error(f"读取市场 lock.yaml 失败: {exc}")
            return {}


def manifest_from_directory(directory: str) -> Optional[PluginManifest]:
    """读取目录插件 manifest（供预览/安装器复用）"""
    data = load_manifest(os.path.join(directory, "plugin.yaml"))
    if data is not None:
        return data
    return manifest_from_dict({}, fallback_id=os.path.basename(directory))
