"""运行时配置

只从 models.yaml 顶层 `runtime:` 读取。
需要环境变量时在 YAML 里写 ${VAR} 占位符，由 env_expand 在读取时展开。
"""
import os
from typing import Any, Dict, Optional

import yaml

from openai_proxy.env_expand import expand_env

# YAML 路径 → (默认值, 类型)；环境变量在 YAML 里用 ${VAR} 占位符
_FIELDS: Dict[str, tuple] = {
    "server.host": ("0.0.0.0", str),
    "server.port": (8000, int),
    "admin_ui.enabled": (True, bool),
    "admin_ui.public_url": ("", str),
    "admin_ui.dir": ("", str),
    "api.config_enabled": (True, bool),
    "api.bootstrap_enabled": (True, bool),
    "api.sources_enabled": (True, bool),
    "api.secrets_enabled": (True, bool),
    "api.agent_enabled": (True, bool),
    "api.watchdog_enabled": (True, bool),
    "watcher.config_enabled": (True, bool),
    "watcher.config_interval": (2.0, float),
    "watcher.watchdog_enabled": (True, bool),
    "watcher.watchdog_interval": (2.0, float),
    "watcher.watchdog_debounce": (1.0, float),
    "watcher.version_file": ("VERSION", str),
    "restart.enabled": (True, bool),
    "recovery.enabled": (True, bool),
    "restart.preflight": (True, bool),
    "restart.mode": ("auto", str),
    "restart.command": ("", str),
    "plugins.seed_mode": ("versioned", str),
    "plugins.skip_scraper": (False, bool),
    "plugins.seed_dir": ("plugin", str),
    "plugins.runtime_dir": ("data/plugins", str),
    "passthrough_dir": ("data/passthrough", str),
    "migrations.enabled": (True, bool),
    "migrations.dry_run": (False, bool),
    "migrations.state_file": ("data/config_migrations.json", str),
    "migrations.pluginize_enabled": (True, bool),
    "reload.idle_grace": (0.5, float),
    "reload.max_wait": (300.0, float),
    "models_api_cache_ttl": (300, int),
    "backup_dir": ("data/config_backups", str),
    "redis.url": ("", str),
    "redis.session_ttl": (86400, int),
    "stream.probe_timeout": (10.0, float),
    "stream.first_chunk_timeout": (20.0, float),
    "stream.connect_timeout": (5.0, float),
    "stream.done_drain_timeout": (0.5, float),
    "stream.keepalive_interval": (1.0, float),
    "stream.fast_fail_seconds": (3.0, float),
    "stream.slow_first_chunk_warning": (15.0, float),
    "agent.db_path": ("data/agent.db", str),
    "agent.skills_dir": ("skills", str),
    "agent.probe_allow_private": (False, bool),
}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _to_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class RuntimeSettings:
    """一份只读的运行时配置；服务启动时加载一次"""

    def __init__(self, raw: Optional[Dict[str, Any]] = None):
        self.raw = raw if isinstance(raw, dict) else {}

    @classmethod
    def from_file(cls, config_file: str) -> "RuntimeSettings":
        if not os.path.isfile(config_file):
            return cls({})
        try:
            with open(config_file, "r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
        except Exception:  # noqa: BLE001 - 运行时配置坏了不能阻止启动
            return cls({})
        section = data.get("runtime") if isinstance(data, dict) else {}
        return cls(expand_env(section) if isinstance(section, dict) else {})

    def _yaml_value(self, dotted: str) -> Any:
        current: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(current, dict) or part not in current:
                return None
            current = current[part]
        return current

    def _get(self, dotted: str) -> Any:
        default, kind = _FIELDS[dotted]
        value = self._yaml_value(dotted)
        if value is None or value == "":
            return default
        if kind is bool:
            return _to_bool(value, default)
        if kind is int:
            return _to_int(value, default)
        if kind is float:
            return _to_float(value, default)
        return str(value)

    def get(self, dotted: str, default: Any = None) -> Any:
        """按点路径读取；未注册的键直接读 runtime 树"""
        if dotted in _FIELDS:
            return self._get(dotted)
        value = self._yaml_value(dotted)
        return default if value is None else value

    def as_dict(self) -> Dict[str, Any]:
        """当前会生效的运行时配置（用于状态接口/排障）"""
        return {key: self._get(key) for key in sorted(_FIELDS)}