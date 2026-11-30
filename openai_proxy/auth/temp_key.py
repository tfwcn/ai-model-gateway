"""启动时生成的临时管理密钥

目标：
- 管理台不需要输入长期 GATEWAY_API_KEY，也能安全登录；
- 临时密钥只用于 /admin 与 /metrics，不进入数据面；
- 进程内一直有效，服务重启后自动轮换；
- 明文只输出到启动横幅和 0600 权限的文件，内存里只保留摘要。

临时密钥不落库：文件只作为运维取回入口，服务正常关闭时会删除。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

from openai_proxy.auth.keys import ADMIN_NAME, ADMIN_ROLE, GatewayCaller

logger = logging.getLogger(__name__)

# 可读前缀：前端据此识别临时密钥，用户密钥不会使用这个前缀
TEMP_ADMIN_KEY_PREFIX = "gw_tmp_"

# 随机部分长度：32 字节足够对抗离线猜解
_KEY_RANDOM_BYTES = 32

# 启动时把密钥写到数据目录；data/ 已在 .gitignore 与 .dockerignore 中
DEFAULT_KEY_FILE = os.path.join("data", "admin_temp_key.json")


def hash_temp_key(token: str) -> str:
    """计算临时密钥摘要；内存里只保存这个值"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


class TempAdminKey:
    """一次进程生命周期内有效的临时管理密钥"""

    def __init__(self, token: str, issued_at: Optional[datetime] = None):
        self._digest = hash_temp_key(token)
        self.issued_at = issued_at or datetime.now(timezone.utc)

    @classmethod
    def issue(cls) -> Tuple["TempAdminKey", str]:
        """生成一把新的临时密钥，返回（对象，明文）"""
        token = f"{TEMP_ADMIN_KEY_PREFIX}{secrets.token_urlsafe(_KEY_RANDOM_BYTES)}"
        return cls(token), token

    def matches(self, token: str) -> bool:
        """常量时间比较，避免通过响应时间试探密钥"""
        return hmac.compare_digest(hash_temp_key(token), self._digest)

    def resolve(self, token: str) -> Optional[GatewayCaller]:
        """把临时密钥解析成管理员身份；不匹配时返回 None"""
        if not token or not self.matches(token):
            return None
        return GatewayCaller(name=ADMIN_NAME, role=ADMIN_ROLE)


class TempKeyFile:
    """临时密钥文件：原子覆盖、0600 权限、关闭时清理"""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)

    def write(self, token: str, url: str, issued_at: datetime) -> None:
        """写入当前进程的临时密钥信息"""
        payload: Dict[str, Any] = {
            "url": url,
            "key": token,
            "issued_at": issued_at.isoformat(),
            "valid_until": "service_restart",
            "note": "仅本次进程有效；服务重启后自动覆盖",
        }
        self._atomic_write(payload)

    def remove(self) -> None:
        """删除密钥文件；文件不存在或删除失败都不影响关闭流程"""
        try:
            os.remove(self.path)
        except FileNotFoundError:
            return
        except OSError as exc:  # noqa: BLE001 - 清理阶段只记录
            logger.debug(f"删除临时密钥文件失败: {exc}")

    def _atomic_write(self, payload: Dict[str, Any]) -> None:
        """同目录临时文件 + os.replace，避免读到写了一半的 JSON"""
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(
            prefix=".admin_temp_key.",
            suffix=".tmp",
            dir=directory,
            text=True,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            # mkstemp 默认就是 0600；这里显式再设一次，避免受 umask 影响
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, self.path)
        except Exception:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise


def build_admin_ui_url(
    token: str,
    public_url: str = "",
    host: str = "0.0.0.0",
    port: int = 8000,
) -> str:
    """构造带 #gw_key 片段的管理台地址

    片段不会随请求发送给服务端，也不会进入访问日志；前端读取后会立即清除。
    """
    base = _admin_ui_base(public_url=public_url, host=host, port=port)
    return f"{base}#gw_key={quote(token, safe='')}"


def format_startup_banner(url: str, token: str, key_file_path: str = "") -> str:
    """启动横幅：只负责排版，便于测试与替换输出通道"""
    ui_url = url.split("#", 1)[0]
    if key_file_path:
        file_line = f" 密钥文件: {key_file_path}"
    else:
        file_line = " 密钥文件: 写入失败，仅本次控制台可见"
    return "\n".join(
        [
            "=" * 64,
            f" 管理台: {ui_url}",
            f" 临时密钥: {token}",
            f" 直接打开: {url}",
            file_line,
            " 有效期: 直到服务重启（仅限 /admin 与 /metrics）",
            "=" * 64,
        ]
    )


def _admin_ui_base(public_url: str, host: str, port: int) -> str:
    """优先使用显式公网地址，否则按监听地址推导本机地址"""
    configured = (public_url or "").strip()
    if configured:
        # 去掉调用方可能带进来的 query / fragment，统一补上 /admin/ui/
        base = configured.split("#", 1)[0].split("?", 1)[0].rstrip("/")
        if not base.endswith("/admin/ui"):
            base = f"{base}/admin/ui"
        return f"{base}/"

    display_host = _display_host(host)
    return f"http://{display_host}:{int(port)}/admin/ui/"


def _display_host(host: str) -> str:
    """监听通配地址时给出浏览器可访问的本机地址"""
    value = (host or "").strip()
    if value in {"", "0.0.0.0"}:
        return "127.0.0.1"
    if value in {"::", "[::]"}:
        return "[::1]"
    if ":" in value and not value.startswith("["):
        return f"[{value}]"
    return value