"""YAML 里的 ${ENV} 展开

配置只写在 YAML 里；部署时需要从环境变量取值就在 YAML 写占位符：
    port: ${PORT:-8000}
    apiKey: ${EXAMPLE_PLATFORM_API_KEY}

读取 YAML 时统一展开，业务代码不再直接读取环境变量。
`${secret:NAME}` 不在这里处理，交给加密密钥库。
"""
import os
import re
from typing import Any

_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_env(value: Any) -> Any:
    """递归展开字符串里的 ${VAR} / ${VAR:-default}；字典与列表保持原结构"""
    if isinstance(value, str):
        def replace(match: re.Match) -> str:
            name, default = match.group(1), match.group(2)
            env_value = os.getenv(name)
            if env_value is not None:
                return env_value
            return default or ""

        return _PATTERN.sub(replace, value)
    if isinstance(value, dict):
        return {key: expand_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand_env(item) for item in value]
    return value