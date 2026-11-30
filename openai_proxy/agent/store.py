"""Agent 会话存储 - SQLite

只保存对话与工具调用记录，不保存密钥明文。
"""
import json
import logging
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = "data/agent.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AgentStore:
    """会话与消息的 SQLite 存储"""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS agent_sessions ("
                "id TEXT PRIMARY KEY,"
                "title TEXT NOT NULL,"
                "created_at TEXT NOT NULL,"
                "updated_at TEXT NOT NULL"
                ")"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS agent_messages ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "session_id TEXT NOT NULL,"
                "role TEXT NOT NULL,"
                "content TEXT,"
                "tool_calls TEXT,"
                "tool_call_id TEXT,"
                "name TEXT,"
                "created_at TEXT NOT NULL"
                ")"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_messages_session "
                "ON agent_messages(session_id, id)"
            )
            # 待确认动作落库：重启后能恢复未过期动作，并保留最终状态供历史回显
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS agent_pending_actions ("
                "id TEXT PRIMARY KEY,"
                "kind TEXT NOT NULL,"
                "summary TEXT NOT NULL,"
                "payload TEXT NOT NULL,"
                "status TEXT NOT NULL,"
                "created_at REAL NOT NULL,"
                "expires_at REAL NOT NULL,"
                "updated_at TEXT NOT NULL"
                ")"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_pending_status "
                "ON agent_pending_actions(status, expires_at)"
            )

    # ---------- 会话 ----------

    def create_session(self, title: str = "新对话") -> Dict[str, Any]:
        session_id = uuid.uuid4().hex[:16]
        now = utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO agent_sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (session_id, title or "新对话", now, now),
            )
        return {"id": session_id, "title": title or "新对话", "created_at": now, "updated_at": now}

    def ensure_session(self, session_id: Optional[str]) -> Dict[str, Any]:
        if session_id:
            found = self.get_session(session_id, include_messages=False)
            if found is not None:
                return found
        return self.create_session()

    def list_sessions(self, limit: int = 20, offset: int = 0) -> List[Dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, title, created_at, updated_at FROM agent_sessions "
                "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_sessions(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS total FROM agent_sessions").fetchone()
        return int(row["total"]) if row else 0

    def get_session(self, session_id: str, include_messages: bool = True) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, title, created_at, updated_at FROM agent_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        session = dict(row)
        if include_messages:
            session["messages"] = self.messages(session_id)
        return session

    def update_title(self, session_id: str, title: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
                ((title or "新对话")[:120], utc_now(), session_id),
            )

    def delete_session(self, session_id: str) -> bool:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM agent_messages WHERE session_id = ?", (session_id,))
            cursor = self._conn.execute("DELETE FROM agent_sessions WHERE id = ?", (session_id,))
            return cursor.rowcount > 0

    # ---------- 消息 ----------

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str = "",
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        tool_call_id: Optional[str] = None,
        name: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = utc_now()
        payload = json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO agent_messages "
                "(session_id, role, content, tool_calls, tool_call_id, name, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, role, content, payload, tool_call_id, name, now),
            )
            message_id = int(cursor.lastrowid)
            self._conn.execute(
                "UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
        return {
            "id": message_id,
            "role": role,
            "content": content,
            "tool_calls": tool_calls or [],
            "tool_call_id": tool_call_id,
            "name": name,
            "created_at": now,
        }

    def messages(self, session_id: str, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, content, tool_calls, tool_call_id, name, created_at "
                "FROM (SELECT * FROM agent_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?) "
                "ORDER BY id ASC",
                (session_id, max(1, int(limit))),
            ).fetchall()
        items: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["tool_calls"] = json.loads(item.get("tool_calls") or "[]")
            except ValueError:
                item["tool_calls"] = []
            items.append(item)
        return items

    # ---------- 待确认动作 ----------

    def save_pending_action(self, action: Dict[str, Any]) -> None:
        """新增一条待确认动作（同一 ID 只写一次）"""
        payload = json.dumps(action.get("payload") or {}, ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO agent_pending_actions "
                "(id, kind, summary, payload, status, created_at, expires_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    action.get("id"),
                    action.get("kind") or "",
                    action.get("summary") or "",
                    payload,
                    action.get("status") or "pending",
                    float(action.get("created_at") or 0),
                    float(action.get("expires_at") or 0),
                    utc_now(),
                ),
            )

    def get_pending_action(self, action_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, kind, summary, payload, status, created_at, expires_at, updated_at "
                "FROM agent_pending_actions WHERE id = ?",
                (action_id,),
            ).fetchone()
        return self._pending_row(row)

    def list_pending_actions(self, statuses: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """按状态筛选动作；不传状态时返回全部记录"""
        sql = (
            "SELECT id, kind, summary, payload, status, created_at, expires_at, updated_at "
            "FROM agent_pending_actions"
        )
        params: List[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            sql += f" WHERE status IN ({placeholders})"
            params.extend(statuses)
        sql += " ORDER BY created_at ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._pending_row(row) for row in rows]

    def update_pending_action_status(self, action_id: str, status: str) -> bool:
        """只更新仍为 pending 的记录，避免重复批准"""
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE agent_pending_actions SET status = ?, updated_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (status, utc_now(), action_id),
            )
            return cursor.rowcount > 0

    @staticmethod
    def _pending_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        item = dict(row)
        try:
            item["payload"] = json.loads(item.get("payload") or "{}")
        except ValueError:
            item["payload"] = {}
        return item

    def close(self) -> None:
        with self._lock:
            self._conn.close()
