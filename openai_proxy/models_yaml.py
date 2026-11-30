"""只读 models.yaml 的辅助函数

给日志、指标等需要在服务启动前读取配置的模块使用；不直接读环境变量，
YAML 里的 ${VAR} 占位符统一在这里展开。
"""
from typing import Any, Dict

import yaml

from openai_proxy.env_expand import expand_env


def load_section(name: str, config_file: str = "models.yaml") -> Dict[str, Any]:
    """读取顶层段（runtime / audit / agent 等），失败时返回空字典"""
    try:
        with open(config_file, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except Exception:  # noqa: BLE001 - 配置读不动时由调用方回退默认值
        return {}
    section = data.get(name) if isinstance(data, dict) else {}
    section = expand_env(section)
    return section if isinstance(section, dict) else {}
