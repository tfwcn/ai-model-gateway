"""优雅热更新协调器

目标：热更新尽量等当前连接结束再应用，不打断正在进行的流式响应。
- 数据面请求（/v1、/proxy、Agent 对话流）开始/结束时计数
- 有活跃连接时只登记“待更新”，不立即执行
- 活跃连接归零并稳定一小段时间后执行
- 超过最大等待时间则强制应用（只替换配置快照，不关闭已有响应流）
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional

logger = logging.getLogger(__name__)


@dataclass
class ReloadStatus:
    """一次热更新排队/执行的状态"""

    pending: bool = False
    active_requests: int = 0
    reason: str = ""
    requested_at: float = 0.0
    started_at: float = 0.0
    finished_at: float = 0.0
    forced: bool = False
    last_result: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pending": self.pending,
            "active_requests": self.active_requests,
            "reason": self.reason,
            "requested_at": self.requested_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "forced": self.forced,
            "last_result": self.last_result,
        }


class ReloadCoordinator:
    """串行、空闲感知的热更新协调器"""

    def __init__(
        self,
        reload_callback: Callable[[], Awaitable[Any]],
        idle_grace: float = 0.5,
        max_wait: float = 300.0,
    ):
        self.reload_callback = reload_callback
        self.idle_grace = max(0.0, float(idle_grace))
        self.max_wait = max(1.0, float(max_wait))
        self._active = 0
        self._task: Optional[asyncio.Task] = None
        self._status = ReloadStatus()

    # ---------- 请求计数 ----------

    def begin_request(self) -> None:
        self._active += 1
        self._status.active_requests = self._active

    def end_request(self) -> None:
        self._active = max(0, self._active - 1)
        self._status.active_requests = self._active

    @property
    def active_requests(self) -> int:
        return self._active

    # ---------- 排队 ----------

    def request(self, reason: str = "config_changed") -> Dict[str, Any]:
        """登记一次热更新；已有排队任务时只更新时间线"""
        self._status.pending = True
        self._status.reason = reason
        self._status.requested_at = time.time()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())
        return {
            "reloaded": False,
            "pending": True,
            "active_requests": self._active,
            "message": "已排队热更新，等待当前连接结束",
        }

    async def request_async(self, reason: str = "config_changed") -> Dict[str, Any]:
        return self.request(reason)

    def status(self) -> Dict[str, Any]:
        payload = self._status.to_dict()
        payload["running"] = self._task is not None and not self._task.done()
        return payload

    # ---------- 执行 ----------

    async def _run(self) -> None:
        requested = time.monotonic()
        idle_since: Optional[float] = None
        forced = False

        while True:
            if self._active <= 0:
                idle_since = idle_since or time.monotonic()
                if time.monotonic() - idle_since >= self.idle_grace:
                    break
            else:
                idle_since = None

            if time.monotonic() - requested >= self.max_wait:
                forced = True
                logger.warning(
                    f"热更新等待超时（{self.max_wait}s），仍有 {self._active} 个连接；"
                    "强制应用新配置，但不关闭已有响应流"
                )
                break
            await asyncio.sleep(0.2)

        self._status.started_at = time.time()
        self._status.forced = forced
        self._status.pending = False
        try:
            result = await self.reload_callback()
            self._status.last_result = result if isinstance(result, dict) else {"result": result}
            logger.info(f"热更新已应用: {self._status.reason}")
        except Exception as exc:  # noqa: BLE001 - 失败保留旧配置
            self._status.last_result = {"reloaded": False, "error": f"{type(exc).__name__}: {exc}"}
            logger.error(f"热更新失败: {exc}", exc_info=True)
        finally:
            self._status.finished_at = time.time()