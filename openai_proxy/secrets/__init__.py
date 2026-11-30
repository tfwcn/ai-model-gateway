"""加密密钥库：配置里用 ${secret:NAME} 引用"""
from openai_proxy.secrets.store import SecretStore, SecretUnavailable

__all__ = ["SecretStore", "SecretUnavailable"]