"""首次启动引导：没有可用模型时写入第一个平台

和普通平台一致：平台配置落在 `data/plugins/config/<平台>/platform.yaml`，
由插件自动发现加载；models.yaml 只保留 `plugins: auto` 与 `agent` 别名。
密钥写入加密密钥库，平台文件里只保存 `${secret:NAME}`。
"""
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from openai_proxy.bootstrap.platform_writer import FirstRunPlatformWriter
from openai_proxy.config_store.document import ConfigDocument
from openai_proxy.config_store.writer import ConfigWriter
from openai_proxy.core.config_version import CURRENT_CONFIG_VERSION, normalize_version
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.secrets.store import SecretStore

logger = logging.getLogger(__name__)

_PLATFORM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_RESERVED = {"all_aliases", "audit", "passthrough", "agent", "plugins", "config_version"}


class BootstrapService:
    """第一份 LLM 配置的读写"""

    def __init__(
        self,
        config_file: str = "models.yaml",
        secret_store: Optional[SecretStore] = None,
        backup_dir: str = "data/config_backups",
        reload_callback: Optional[Callable[[], Any]] = None,
        registry: Optional[PluginRegistry] = None,
    ):
        self.config_file = config_file
        self.secret_store = secret_store
        self.writer = ConfigWriter(config_file, backup_dir)
        self.reload_callback = reload_callback
        self.registry = registry or PluginRegistry.from_env()
        self.platform_writer = FirstRunPlatformWriter(self.registry)

    # ---------- 状态 ----------

    def status(self) -> Dict[str, Any]:
        """是否已经存在可用的平台（插件平台或旧版内联平台）"""
        inline_platforms = []
        config_version = "1.0.0"
        if os.path.isfile(self.config_file):
            try:
                document = ConfigDocument.load(self.config_file)
                raw = document.raw if isinstance(document.raw, dict) else {}
                inline_platforms = [name for name in raw if name not in _RESERVED]
                config_version = normalize_version(raw.get("config_version", "1.0.0"))
            except Exception as exc:  # noqa: BLE001 - 状态读取失败不阻塞页面
                return {"configured": False, "path": self.config_file, "reason": str(exc)}

        plugin_platforms = self._plugin_platforms()
        return {
            "configured": bool(inline_platforms or plugin_platforms),
            "path": self.config_file,
            "platform_count": len(inline_platforms) + len(plugin_platforms),
            "inline_platform_count": len(inline_platforms),
            "plugin_platform_count": len(plugin_platforms),
            "config_version": config_version,
        }

    def _plugin_platforms(self) -> List[str]:
        """插件目录里带 platform 段的平台名（与运行时自动发现同一来源）"""
        names = []
        for code in self.registry.iter_available_codes():
            descriptor = self.registry.resolve(code)
            if descriptor is None or not descriptor.manifest.platform:
                continue
            name = str(descriptor.manifest.platform.get("name") or descriptor.plugin_id).strip()
            if name:
                names.append(name)
        return names

    # ---------- 写入 ----------

    def configure(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        platform: str = "bootstrap",
        alias: str = "agent",
        timeout: int = 120,
    ) -> Dict[str, Any]:
        """写入第一个可用 LLM；已存在时更新该平台与别名"""
        base_url = str(base_url or "").strip()
        model = str(model or "").strip()
        platform = str(platform or "bootstrap").strip()
        alias = str(alias or "agent").strip()

        if not base_url.startswith(("http://", "https://")):
            raise ValueError("baseUrl 必须以 http:// 或 https:// 开头")
        if not model:
            raise ValueError("model 不能为空")
        if not _PLATFORM_RE.match(platform) or platform in _RESERVED:
            raise ValueError("平台名不合法或使用了保留字")

        api_key_ref = ""
        secret_name = ""
        if str(api_key or "").strip():
            if self.secret_store is None or not self.secret_store.enabled:
                raise ValueError("加密密钥库不可用，请配置 API_KEYS_ENCRYPTION_KEY 或 GATEWAY_API_KEY")
            secret_name = f"{platform.upper().replace('-', '_')}_API_KEY"
            self.secret_store.set(secret_name, str(api_key).strip())
            api_key_ref = f"${{secret:{secret_name}}}"

        # 平台落到插件目录：之后由 plugins: auto 自动发现，不再有独立的 bootstrap 记录
        platform_result = self.platform_writer.write(
            platform=platform,
            base_url=base_url,
            model=model,
            api_key_ref=api_key_ref,
            timeout=int(timeout or 120),
        )
        written = self._write_catalog(platform, model, alias, platform_result["code"])
        outcome = self.reload_callback() if self.reload_callback is not None else {}
        logger.info(f"首个平台已写入: {platform_result['code']} / {platform}|{model}")
        return {
            "ok": True,
            "platform": platform,
            "model": model,
            "alias": alias,
            "secret": secret_name,
            "code": platform_result["code"],
            "directory": platform_result["directory"],
            "platform_file": platform_result["platform_file"],
            "write": written,
            "reload": outcome,
        }

    def _write_catalog(self, platform: str, model: str, alias: str, code: str) -> Dict[str, Any]:
        """models.yaml 只维护自动发现开关、别名与版本号"""
        existed = os.path.isfile(self.config_file)
        document = ConfigDocument.load(self.config_file) if existed else ConfigDocument.from_text(self.config_file, "")
        if not isinstance(document.raw, dict):
            document.raw = CommentedMap()

        # 旧版内联平台（包括 bootstrap: true）统一迁走，避免与插件平台重名
        if platform in document.raw and platform not in _RESERVED:
            document.raw.pop(platform)
        self._ensure_discovery(document.raw, platform, code)

        aliases = document.raw.get("all_aliases")
        if not isinstance(aliases, dict):
            aliases = CommentedMap()
            document.raw["all_aliases"] = aliases
        selectors = aliases.get(alias)
        if not isinstance(selectors, list):
            selectors = CommentedSeq()
            aliases[alias] = selectors
        selector = f"{platform}|{model}"
        if selector not in [str(item) for item in selectors]:
            selectors.append(selector)

        document.raw["config_version"] = CURRENT_CONFIG_VERSION
        return self.writer.write_text(
            document.dump(),
            note="首次启动：启用插件自动发现并写入 agent 别名",
            expected_version=document.version if existed else "",
        )

    @staticmethod
    def _ensure_discovery(raw: Dict[str, Any], platform: str, code: str) -> None:
        """优先打开 auto；已有显式注册时补一条，不覆盖用户自己的列表"""
        plugins = raw.get("plugins")
        if plugins is None:
            raw["plugins"] = "auto"
            return
        if plugins == "auto" or (isinstance(plugins, dict) and plugins.get("auto") is True):
            return
        if isinstance(plugins, list):
            if code not in [str(item) for item in plugins]:
                plugins.append(code)
            return
        if isinstance(plugins, dict):
            plugins[platform] = CommentedMap({"code": code})
            return
        raw["plugins"] = "auto"