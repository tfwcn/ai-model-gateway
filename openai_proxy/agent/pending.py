"""Agent 待确认动作

写配置、改别名、输入密钥这类动作先生成 pending_action，
由前端展示 diff 并点击批准后才真正执行。令牌一次性、默认 10 分钟过期。
"""
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class PendingAction:
    """一条待确认动作"""

    id: str
    kind: str
    summary: str
    payload: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "summary": self.summary,
            "payload": self.payload,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


class PendingManager:
    """内存中的一次性动作表"""

    def __init__(self, ttl: int = 600):
        self.ttl = max(30, int(ttl))
        self._items: Dict[str, PendingAction] = {}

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
        return action

    def get(self, action_id: str) -> Optional[PendingAction]:
        self._prune()
        return self._items.get(action_id)

    def pop(self, action_id: str) -> Optional[PendingAction]:
        self._prune()
        return self._items.pop(action_id, None)

    def list(self) -> List[Dict[str, Any]]:
        self._prune()
        return [item.to_dict() for item in self._items.values()]

    def _prune(self) -> None:
        now = time.time()
        expired = [key for key, item in self._items.items() if item.expires_at <= now]
        for key in expired:
            self._items.pop(key, None)
