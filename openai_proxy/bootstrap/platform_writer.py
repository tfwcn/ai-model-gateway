"""首次启动写入平台目录

首次启动的 LLM 不再单独写一份 bootstrap 配置：
它和普通平台一样，落到 `data/plugins/config/<平台>/platform.yaml`，
由插件自动发现加载。
"""
import logging
import os
from io import StringIO
from typing import Any, Dict

from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml import YAML

from openai_proxy.config_store.document import ConfigDocument
from openai_proxy.config_store.writer import ConfigWriter

logger = logging.getLogger(__name__)


class FirstRunPlatformWriter:
    """把一个平台写进插件目录（platform.yaml + 最小 plugin.yaml）"""

    def __init__(self, registry, backup_dir: str = "data/plugins/.backup/first_run"):
        self.registry = registry
        self.backup_dir = backup_dir

    def write(
        self,
        platform: str,
        base_url: str,
        model: str,
        api_key_ref: str,
        timeout: int,
    ) -> Dict[str, Any]:
        """写入或更新平台文件；保留已有注释与额外字段"""
        directory = os.path.join(self.registry.config_dir, platform)
        os.makedirs(directory, exist_ok=True)
        backup = os.path.join(self.backup_dir, platform)

        platform_path = os.path.join(directory, "platform.yaml")
        platform_write = self._write_platform(
            platform_path, platform, base_url, model, api_key_ref, timeout, backup,
        )
        manifest_path = os.path.join(directory, "plugin.yaml")
        manifest_write = self._write_manifest(
            manifest_path, platform, bool(api_key_ref), backup,
        )
        return {
            "code": f"config.{platform}",
            "directory": directory,
            "platform_file": platform_path,
            "manifest_file": manifest_path,
            "platform_write": platform_write,
            "manifest_write": manifest_write,
        }

    def _write_platform(
        self,
        path: str,
        platform: str,
        base_url: str,
        model: str,
        api_key_ref: str,
        timeout: int,
        backup_dir: str,
    ) -> Dict[str, Any]:
        existed = os.path.isfile(path)
        document = ConfigDocument.load(path) if existed else ConfigDocument.from_text(path, "")
        raw = document.raw if isinstance(document.raw, dict) else CommentedMap()

        raw["name"] = platform
        raw["baseUrl"] = base_url
        if api_key_ref:
            raw["apiKey"] = api_key_ref
        models = raw.get("models")
        if not isinstance(models, list):
            models = CommentedSeq()
            raw["models"] = models
        if model not in [str(item) for item in models]:
            models.append(model)
        raw.setdefault("timeout", int(timeout or 120))
        raw.setdefault("weight", 1)
        raw.setdefault("enabled", True)
        # 旧版首启配置里的标记；现在平台统一由插件发现，不再需要
        raw.pop("bootstrap", None)

        writer = ConfigWriter(path, backup_dir)
        written = writer.write_text(
            _dump(raw),
            note="首次启动：写入平台配置",
            expected_version=document.version if existed else "",
        )
        return written

    def _write_manifest(
        self,
        path: str,
        platform: str,
        requires_api_key: bool,
        backup_dir: str,
    ) -> Dict[str, Any]:
        existed = os.path.isfile(path)
        document = ConfigDocument.load(path) if existed else ConfigDocument.from_text(path, "")
        raw = document.raw if isinstance(document.raw, dict) else CommentedMap()
        raw["id"] = platform
        raw["name"] = platform
        raw.setdefault("version", "1.0.0")
        raw.setdefault("plugin_api", 1)
        raw["kind"] = "static"
        raw["entry"] = ""
        raw["class"] = ""
        raw["requires_api_key"] = requires_api_key
        raw["requires_base_url"] = True

        writer = ConfigWriter(path, backup_dir)
        written = writer.write_text(
            _dump(raw),
            note="首次启动：写入静态平台 manifest",
            expected_version=document.version if existed else "",
        )
        return written


def _dump(raw: Any) -> str:
    """沿用平台文件的写法：列表项不额外缩进"""
    handler = YAML(typ="rt")
    handler.preserve_quotes = True
    handler.width = 4096
    handler.map_indent = 2
    handler.block_seq_indent = 0
    handler.sequence_indent = 2
    buffer = StringIO()
    handler.dump(raw, buffer)
    return buffer.getvalue()