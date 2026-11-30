"""配置结构版本

统一使用 3 段版本号（如 `2.0.0`），不兼容 `2` / `2.0` 等旧写法。
缺少版本号时按 1.0.0 处理，交给启动迁移补齐。
"""
import re
from typing import Any, Optional, Tuple

CURRENT_CONFIG_VERSION = "2.0.0"
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def is_valid_version(value: Any) -> bool:
    """是否为合法的 3 段版本号字符串"""
    return isinstance(value, str) and bool(_VERSION_RE.match(value.strip()))


def normalize_version(value: Any) -> str:
    """合法 3 段版本原样返回；缺失/旧写法统一按 1.0.0 处理"""
    if is_valid_version(value):
        return str(value).strip()
    return "1.0.0"


def version_tuple(value: Any) -> Tuple[int, int, int]:
    """用于比较的整数三元组"""
    major, minor, patch = normalize_version(value).split(".")
    return int(major), int(minor), int(patch)


def is_newer(value: Any, than: Any = CURRENT_CONFIG_VERSION) -> bool:
    """value 是否高于 than"""
    return version_tuple(value) > version_tuple(than)


def is_supported(value: Any) -> bool:
    """是否不高于当前网关支持的版本"""
    return version_tuple(value) <= version_tuple(CURRENT_CONFIG_VERSION)


def missing_or_invalid(value: Any) -> Optional[str]:
    """返回缺失/非法的原因，合法时返回 None"""
    if value is None or str(value).strip() == "":
        return "缺少 config_version"
    if not is_valid_version(value):
        return "config_version 必须是 3 段版本号，例如 2.0.0"
    return None