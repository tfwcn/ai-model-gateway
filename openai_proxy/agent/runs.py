"""Agent 对话运行管理

一次对话在后台任务中执行，SSE 只是订阅者：
- 页面刷新/断开不会取消运行
- 多个订阅者可以同时观看同一 run
- 支持按事件序号重放和手动停止
"""
import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


@dataclass
class AgentRun:
    """一次后台 Agent 运行"""

    run_id: str
    session_id: str
    message: str
    task: Optional[asyncio.Task] = None
    events: List[Dict[str, Any]] = field(default_factory=list)
    subscribers: Set[asyncio.Queue] = field(default_factory=set)
    finished: bool = False
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    stop_requested: bool = False

    def emit(self, event: Dict[str, Any]) -> None:
        """追加事件并广播给所有订阅者"""
        payload = {**event, "seq": len(self.events)}
        self.events.append(payload)
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(payload)
            except Exception:  # noqa: BLE001 - 单个订阅者异常不影响运行
                self.subscribers.discard(queue)

    def finish(self) -> None:
        self.finished = True
        self.finished_at = time.time()
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(None)
            except Exception:  # noqa: BLE001
                pass
        self.subscribers.clear()

    async def subscribe(self, from_seq: int = 0) -> AsyncIterator[Dict[str, Any]]:
        """从指定序号开始订阅；先重放缓冲，再接收实时事件"""
        index = max(0, int(from_seq or 0))
        queue: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(queue)
        try:
            while index < len(self.events):
                event = self.events[index]
                yield event
                index += 1
            if self.finished:
                return
            while True:
                event = await queue.get()
                if event is None:
                    return
                if event.get("seq", 0) < index:
                    continue
                yield event
                index = int(event.get("seq", index)) + 1
                if event.get("type") in ("done", "error", "stopped"):
                    return
        finally:
            self.subscribers.discard(queue)

    def status(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "event_count": len(self.events),
            "finished": self.finished,
            "stop_requested": self.stop_requested,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class AgentRunManager:
    """按 session 管理后台运行，并保留最近事件用于刷新重连"""

    def __init__(self, service: Any, retention: float = 600.0):
        self.service = service
        self.retention = retention
        self._runs: Dict[str, AgentRun] = {}
        self._active_by_session: Dict[str, str] = {}

    def start(self, session_id: Optional[str], message: str) -> Dict[str, Any]:
        """启动一次运行；同一会话已有运行则复用它"""
        self._prune()
        if session_id and session_id in self._active_by_session:
            run = self._runs.get(self._active_by_session[session_id])
            if run is not None and not run.finished:
                return {"run": run.status(), "resumed": True, "session": {"id": run.session_id}}

        session = self.service.store.ensure_session(session_id)
        run = AgentRun(
            run_id=f"run_{uuid.uuid4().hex[:16]}",
            session_id=session["id"],
            message=message,
        )
        self._runs[run.run_id] = run
        self._active_by_session[run.session_id] = run.run_id
        run.task = asyncio.create_task(self._execute(run))
        return {"run": run.status(), "resumed": False, "session": session}

    async def _execute(self, run: AgentRun) -> None:
        terminal = False
        try:
            async for event in self.service.chat_stream(run.session_id, run.message):
                run.emit(event)
                if event.get("type") in ("done", "error", "stopped"):
                    terminal = True
                    break
        except asyncio.CancelledError:
            self._record(run, "已停止生成")
            run.emit({"type": "stopped", "message": "已停止"})
            terminal = True
            raise
        except Exception as exc:  # noqa: BLE001 - 运行失败也要让订阅者收到
            logger.error(f"Agent run {run.run_id} 失败: {exc}", exc_info=True)
            self._record(run, f"运行失败: {exc}")
            run.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            terminal = True
        finally:
            if not terminal:
                run.emit({"type": "done", "message": "完成"})
            run.finish()
            self._active_by_session.pop(run.session_id, None)

    def _record(self, run: AgentRun, message: str) -> None:
        """把中断原因写进会话；记录失败不能影响运行结束"""
        recorder = getattr(self.service, "record_interruption", None)
        if recorder is None:
            return
        try:
            recorder(run.session_id, message)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"记录 Agent 中断消息失败: {exc}")

    def stop(self, run_id: str) -> Dict[str, Any]:
        run = self._runs.get(run_id)
        if run is None:
            return {"ok": False, "error": "run 不存在"}
        if run.finished:
            return {"ok": True, "status": run.status(), "message": "运行已结束"}
        run.stop_requested = True
        if run.task is not None:
            run.task.cancel()
        return {"ok": True, "status": run.status(), "message": "正在停止"}

    def get(self, run_id: str) -> Optional[AgentRun]:
        return self._runs.get(run_id)

    def active(self, session_id: str) -> Optional[Dict[str, Any]]:
        self._prune()
        run_id = self._active_by_session.get(session_id)
        if not run_id:
            return None
        run = self._runs.get(run_id)
        return run.status() if run else None

    def _prune(self) -> None:
        now = time.time()
        expired = [
            run_id for run_id, run in self._runs.items()
            if run.finished and now - run.finished_at > self.retention
        ]
        for run_id in expired:
            self._runs.pop(run_id, None)