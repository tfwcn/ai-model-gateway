"""插件 manifest 解析

manifest 是插件与网关之间的稳定契约：加载器只依赖这里声明的字段，
不再通过模块名猜类名，也不需要把插件元数据散落在代码里。
"""
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import yaml

from openai_proxy.core.base_plugin import PLUGIN_API_VERSION

logger = logging.getLogger(__name__)


@dataclass
class PluginManifest:
    """一份插件 manifest"""

    id: str
    version: str = ""
    plugin_api: int = PLUGIN_API_VERSION
    kind: str = "api"
    entry: str = "plugin.py"
    class_name: str = ""
    requires_api_key: bool = True
    requires_base_url: bool = True
    name: str = ""
    description: str = ""
    preview_note: str = ""
    # 平台配置内聚：baseUrl / apiKey / models / timeout 等可以直接写在插件目录里
    platform: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """可序列化视图（不要把 raw 里的敏感字段带出去）"""
        return {
            "id": self.id,
            "name": self.name or self.id,
            "version": self.version,
            "plugin_api": self.plugin_api,
            "kind": self.kind,
            "entry": self.entry,
            "class": self.class_name,
            "requires_api_key": self.requires_api_key,
            "requires_base_url": self.requires_base_url,
            "description": self.description,
            "preview_note": self.preview_note,
            "has_platform_config": bool(self.platform),
        }


def load_manifest(path: str) -> Optional[PluginManifest]:
    """读取并校验 manifest；文件不存在或格式错误时返回 None"""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except Exception as exc:  # noqa: BLE001 - manifest 坏了只影响这个插件
        logger.error(f"读取插件 manifest 失败: {path}: {exc}")
        return None
    if not isinstance(data, dict):
        logger.error(f"插件 manifest 根节点必须是对象: {path}")
        return None
    return manifest_from_dict(data, fallback_id="")


def manifest_from_dict(data: Dict[str, Any], fallback_id: str = "") -> Optional[PluginManifest]:
    """把字典归一化成 PluginManifest"""
    plugin_id = str(data.get("id") or fallback_id or "").strip()
    if not plugin_id:
        return None
    try:
        plugin_api = int(data.get("plugin_api", PLUGIN_API_VERSION))
    except (TypeError, ValueError):
        plugin_api = PLUGIN_API_VERSION
    return PluginManifest(
        id=plugin_id,
        version=str(data.get("version") or ""),
        plugin_api=plugin_api,
        kind=str(data.get("kind") or "api"),
        entry=str(data.get("entry") or "plugin.py"),
        class_name=str(data.get("class") or data.get("class_name") or ""),
        requires_api_key=bool(data.get("requires_api_key", True)),
        requires_base_url=bool(data.get("requires_base_url", True)),
        name=str(data.get("name") or ""),
        description=str(data.get("description") or ""),
        preview_note=str(data.get("preview_note") or ""),
        platform=dict(data.get("platform") or {}) if isinstance(data.get("platform"), dict) else {},
        raw=dict(data),
    )


def discover_seed_manifests(seed_dir: str) -> List[PluginManifest]:
    """扫描种子目录：`<id>.py` + 同名 `<id>.yaml`"""
    if not os.path.isdir(seed_dir):
        return []
    manifests: List[PluginManifest] = []
    for filename in sorted(os.listdir(seed_dir)):
        if not filename.endswith(".py") or filename.startswith("_"):
            continue
        plugin_id = filename[:-3]
        manifest_path = os.path.join(seed_dir, f"{plugin_id}.yaml")
        manifest = load_manifest(manifest_path)
        if manifest is None:
            # 没有 manifest 时仍然允许加载，类名交给加载器回退发现
            manifest = PluginManifest(id=plugin_id, class_name="", raw={})
        elif not manifest.id:
            manifest.id = plugin_id
        manifests.append(manifest)
    return manifests


def default_class_name(plugin_id: str) -> str:
    """常见的类名推导：仅作为最后的兜底"""
    tail = plugin_id.split(".")[-1].replace("-", "_")
    return "".join(part.capitalize() for part in tail.split("_") if part) + "Plugin"
