"""加密密钥库

配置里写 `${secret:NAME}`，启动加载时解密后注入；密钥本身不落 models.yaml。
复用用户密钥的 Fernet 加密与密钥来源（API_KEYS_ENCRYPTION_KEY，缺失时回退管理密钥）。
"""
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from openai_proxy.auth.crypto import KeyDecryptionFailed, UserKeyCipher

logger = logging.getLogger(__name__)

SECRET_DB_ENV = "SECRETS_DB_PATH"
DEFAULT_DB_PATH = "data/secrets.db"
SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
SECRET_PLACEHOLDER_RE = re.compile(r"^\$\{secret:([^}]+)\}$")


class SecretUnavailable(Exception):
    """没有可用的加密密钥或数据库，无法写入密钥"""


class SecretDecryptionFailed(Exception):
    """密文无法解密（加密密钥轮换或数据损坏）"""


class SecretStore:
    """SQLite 加密密钥库"""

    def __init__(self, db_path: Optional[str] = None, cipher: Optional[UserKeyCipher] = None):
        self.db_path = db_path or os.getenv(SECRET_DB_ENV) or DEFAULT_DB_PATH
        self.cipher = cipher or UserKeyCipher.from_env(os.getenv("GATEWAY_API_KEY", ""))
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

    @classmethod
    def from_env(cls, admin_key: str = "") -> "SecretStore":
        """按环境变量创建；数据库延迟打开，未使用密钥库时不产生文件"""
        return cls(
            db_path=os.getenv(SECRET_DB_ENV, DEFAULT_DB_PATH),
            cipher=UserKeyCipher.from_env(admin_key),
        )

    @property
    def enabled(self) -> bool:
        return self.cipher is not None

    # ---------- 读 ----------

    def list_names(self) -> List[Dict[str, Any]]:
        """只返回名称与时间，永不返回明文"""
        rows = self._query("SELECT name, updated_at FROM secrets ORDER BY name ASC")
        return [{"name": row["name"], "updated_at": row["updated_at"]} for row in rows]

    def get(self, name: str) -> Optional[str]:
        """解密读取；不存在返回 None"""
        clean = str(name or "").strip()
        if not clean:
            return None
        rows = self._query("SELECT ciphertext, updated_at FROM secrets WHERE name = ?", (clean,))
        if not rows:
            return None
        if self.cipher is None:
            raise SecretUnavailable("未配置加密密钥，无法解密密钥库")
        try:
            return self.cipher.decrypt(rows[0]["ciphertext"])
        except KeyDecryptionFailed as exc:
            raise SecretDecryptionFailed(f"密钥 {clean} 无法解密，可能是加密密钥已轮换") from exc

    def resolve_placeholders(self, value: Any) -> Any:
        """把 `${secret:NAME}` 替换成明文；其它字符串原样返回"""
        if not isinstance(value, str):
            return value
        match = SECRET_PLACEHOLDER_RE.match(value.strip())
        if not match:
            return value
        name = match.group(1).strip()
        try:
            resolved = self.get(name)
        except (SecretUnavailable, SecretDecryptionFailed) as exc:
            logger.error(f"解析密钥 {name} 失败: {exc}")
            return value
        if resolved is None:
            logger.warning(f"密钥库中不存在: {name}")
            return value
        return resolved

    # ---------- 写 ----------

    def set(self, name: str, value: str) -> Dict[str, Any]:
        """新增或更新密钥"""
        clean = str(name or "").strip()
        if not SECRET_NAME_RE.match(clean):
            raise ValueError("密钥名只能是字母、数字、下划线、点和短横线，长度 1-128")
        if not str(value or "").strip():
            raise ValueError("密钥值不能为空")
        if self.cipher is None:
            raise SecretUnavailable("未配置加密密钥（API_KEYS_ENCRYPTION_KEY 或 GATEWAY_API_KEY）")

        ciphertext = self.cipher.encrypt(str(value))
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute(
                    "INSERT INTO secrets (name, ciphertext, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET ciphertext=excluded.ciphertext, "
                    "updated_at=excluded.updated_at",
                    (clean, ciphertext, now, now),
                )
        return {"name": clean, "updated_at": now}

    def delete(self, name: str) -> bool:
        """删除密钥，返回是否真的删掉"""
        clean = str(name or "").strip()
        with self._lock:
            conn = self._connection()
            with conn:
                cursor = conn.execute("DELETE FROM secrets WHERE name = ?", (clean,))
                return cursor.rowcount > 0

    # ---------- 内部 ----------

    def _query(self, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            conn = self._connection()
            return conn.execute(sql, params).fetchall()

    def _connection(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS secrets ("
            "name TEXT PRIMARY KEY,"
            "ciphertext TEXT NOT NULL,"
            "created_at TEXT NOT NULL,"
            "updated_at TEXT NOT NULL"
            ")"
        )
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None