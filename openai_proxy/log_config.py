"""日志配置

只从 models.yaml 顶层 `runtime.logging` 读取；需要环境变量时在 YAML 写
`${LOG_LEVEL:-INFO}` 这类占位符，读取时统一展开。
"""
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict

import yaml

from openai_proxy.env_expand import expand_env

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
_DEFAULT_LEVEL = "INFO"


@dataclass(frozen=True)
class LoggingSettings:
    level_name: str = _DEFAULT_LEVEL
    console: bool = True
    dir: str = "logs"
    max_str_len: int = 500

    @property
    def level(self) -> int:
        """转成 logging 模块的数值等级；非法值回退 INFO"""
        import logging

        return getattr(logging, self.level_name, logging.INFO)


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def load_logging_settings(config_file: str = "models.yaml") -> LoggingSettings:
    """读取 models.yaml 的 runtime.logging；文件缺失或格式错误时用默认值"""
    try:
        with open(config_file, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except Exception:  # noqa: BLE001 - 日志配置坏了不能阻止进程启动
        return LoggingSettings()

    runtime = data.get("runtime") if isinstance(data, dict) else {}
    section = runtime.get("logging") if isinstance(runtime, dict) else {}
    section = expand_env(section) if isinstance(section, dict) else {}

    level_name = str(section.get("level") or _DEFAULT_LEVEL).strip().upper()
    return LoggingSettings(
        level_name=level_name,
        console=_bool(section.get("console"), True),
        dir=str(section.get("dir") or "logs").strip(),
        max_str_len=_int(section.get("max_str_len"), 500),
    )


@lru_cache(maxsize=1)
def get_logging_settings() -> LoggingSettings:
    """进程内只读一次；日志目录与等级属于启动配置"""
    return load_logging_settings()
