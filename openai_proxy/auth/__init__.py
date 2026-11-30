"""网关鉴权子包：管理密钥、用户级密钥存储与归属判定"""

from openai_proxy.auth.keys import (
    ADMIN_KEY_ENV,
    ADMIN_NAME,
    ADMIN_ROLE,
    USER_KEY_PREFIX,
    USER_ROLE,
    ApiKeyRegistry,
    GatewayCaller,
    hash_api_key,
)
from openai_proxy.auth.manager import UserKeyManager, UserKeyStoreUnavailable
from openai_proxy.auth.temp_key import (
    DEFAULT_KEY_FILE,
    TEMP_ADMIN_KEY_PREFIX,
    TempAdminKey,
    TempKeyFile,
    build_admin_ui_url,
    format_startup_banner,
    hash_temp_key,
)

__all__ = [
    "ADMIN_KEY_ENV",
    "ADMIN_NAME",
    "ADMIN_ROLE",
    "DEFAULT_KEY_FILE",
    "TEMP_ADMIN_KEY_PREFIX",
    "USER_KEY_PREFIX",
    "USER_ROLE",
    "ApiKeyRegistry",
    "GatewayCaller",
    "TempAdminKey",
    "TempKeyFile",
    "UserKeyManager",
    "UserKeyStoreUnavailable",
    "build_admin_ui_url",
    "format_startup_banner",
    "hash_api_key",
    "hash_temp_key",
]
