"""Agent 待确认动作

写配置、改别名、输入密钥这类动作先生成 pending_action，
由前端展示 diff 并点击批准后才真正执行。令牌一次性、默认 10 分钟过期。

动作会同步写入 SQLite：服务重启后仍能恢复未过期的动作；
动作被批准/拒绝/过期后保留最终状态，供会话历史回显“已失效”，
避免出现「对话里还写着待确认，审批列表却已经空了」的错位。
"""
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

# 动作状态：pending 之外都表示不可再批准
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"
STATUS_ACKNOWLEDGED = "acknowledged"
STATUS_UNKNOWN = "unknown"

# 动作 ID 形如 act_xxxxxxxx，会话历史里用它在聊天记录中定位引用的动作
ACTION_ID_PATTERN = re.compile(r"act_[A-Za-z0-9_-]{8,}")


def extract_action_ids(*texts: Optional[str]) -> List[str]:
    """从聊天记录文本里提取动作 ID，按出现顺序去重"""
    found: List[str] = []
    seen = set()
    for text in texts:
        for action_id in ACTION_ID_PATTERN.findall(str(text or "")):
            if action_id in seen:
                continue
            seen.add(action_id)
            found.append(action_id)
    return found


@dataclass
class PendingAction:
    """一条待确认动作"""

    id: str
    kind: str
    summary: str
    payload: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = STATUS_PENDING

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "summary": self.summary,
            "payload": self.payload,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PendingAction":
        return cls(
            id=str(data.get("id") or ""),
            kind=str(data.get("kind") or ""),
            summary=str(data.get("summary") or ""),
            payload=dict(data.get("payload") or {}),
            created_at=float(data.get("created_at") or 0.0),
            expires_at=float(data.get("expires_at") or 0.0),
            status=str(data.get("status") or STATUS_PENDING),
        )


class PendingManager:
    """一次性动作表

    内存里只保留 pending 的动作；最终状态以注入的 store 为准。
    store 为 None 时退化为纯内存实现，便于单测和独立使用。
    """

    def __init__(self, ttl: int = 600, store: Any = None):
        self.ttl = max(30, int(ttl))
        self._store = store
        self._items: Dict[str, PendingAction] = {}
        self._restore()

    # ---------- 生命周期 ----------

    def _restore(self) -> None:
        """启动时从 SQLite 恢复未过期的动作，过期的就地标记"""
        if self._store is None:
            return
        now = time.time()
        for row in self._store.list_pending_actions([STATUS_PENDING]):
            action = PendingAction.from_dict(row)
            if action.expires_at <= now:
                self._store.update_pending_action_status(action.id, STATUS_EXPIRED)
                continue
            self._items[action.id] = action

    def create(self, kind: str, summary: str, payload: Dict[str, Any]) -> PendingAction:
        self._prune()
        action = PendingAction(
            id=f"act_{secrets.token_urlsafe(12)}",
            kind=kind,
            summary=summary,
            payload=payload or {},
            expires_at=time.time() + self.ttl,
        )
        self._items[action.id] = action
        self._persist(action)
        return action

    def get(self, action_id: str) -> Optional[PendingAction]:
        """取仍可批准的动作；已过期或已处理返回 None"""
        self._prune()
        item = self._items.get(action_id)
        if item is not None:
            return item
        return self._load_pending(action_id)

    def resolve(self, action_id: str, status: str = STATUS_APPROVED) -> Optional[PendingAction]:
        """结束一条动作并写入最终状态；重复处理返回 None"""
        self._prune()
        item = self._items.get(action_id)
        if item is None:
            row = self._store.get_pending_action(action_id) if self._store else None
            if row is None or row.get("status") != STATUS_PENDING:
                return None
            item = PendingAction.from_dict(row)
        self._items.pop(action_id, None)
        self._persist_status(action_id, status)
        item.status = status
        return item

    def list(self) -> List[Dict[str, Any]]:
        self._prune()
        self._merge_from_store()
        return [item.to_dict() for item in self._items.values()]

    def statuses(self, action_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """查询一组动作的最终状态，供会话历史回显

        找不到记录时返回 unknown：历史动作可能产生于持久化之前，
        界面按「已失效」处理，避免继续显示成待确认。
        """
        result: Dict[str, Dict[str, Any]] = {}
        self._prune()
        now = time.time()
        for action_id in action_ids:
            row = self._store.get_pending_action(action_id) if self._store else None
            if row is None:
                item = self._items.get(action_id)
                row = item.to_dict() if item is not None else None
            if row is None:
                result[action_id] = {"id": action_id, "status": STATUS_UNKNOWN}
                continue
            # 会话打开时动作可能刚过期：顺手标记，避免历史里仍显示 pending
            if row.get("status") == STATUS_PENDING and float(row.get("expires_at") or 0) <= now:
                self._persist_status(action_id, STATUS_EXPIRED)
                row["status"] = STATUS_EXPIRED
            result[action_id] = {
                "id": action_id,
                "kind": row.get("kind") or "",
                "summary": row.get("summary") or "",
                "status": row.get("status") or STATUS_UNKNOWN,
                "expires_at": row.get("expires_at") or 0.0,
            }
        return result

    # ---------- 内部 ----------

    def _prune(self) -> None:
        """内存中到期的动作转为 expired，并从可批准列表移除"""
        now = time.time()
        expired = [key for key, item in self._items.items() if item.expires_at <= now]
        for key in expired:
            self._items.pop(key, None)
            self._persist_status(key, STATUS_EXPIRED)

    def _merge_from_store(self) -> None:
        """把其它进程写入的 pending 动作补进内存，保证列表一致"""
        if self._store is None:
            return
        now = time.time()
        for row in self._store.list_pending_actions([STATUS_PENDING]):
            if row.get("id") in self._items:
                continue
            if float(row.get("expires_at") or 0) <= now:
                self._persist_status(row["id"], STATUS_EXPIRED)
                continue
            self._items[row["id"]] = PendingAction.from_dict(row)

    def _load_pending(self, action_id: str) -> Optional[PendingAction]:
        """多进程部署时，动作可能由其它进程创建；从库里补一次"""
        if self._store is None:
            return None
        row = self._store.get_pending_action(action_id)
        if row is None or row.get("status") != STATUS_PENDING:
            return None
        action = PendingAction.from_dict(row)
        if action.expires_at <= time.time():
            self._persist_status(action_id, STATUS_EXPIRED)
            return None
        self._items[action_id] = action
        return action

    def _persist(self, action: PendingAction) -> None:
        if self._store is None:
            return
        self._store.save_pending_action(action.to_dict())

    def _persist_status(self, action_id: str, status: str) -> None:
        if self._store is None:
            return
        self._store.update_pending_action_status(action_id, status)
