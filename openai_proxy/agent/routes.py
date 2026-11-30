"""Agent 接口 - /admin/agent/*

对话使用 SSE：每个事件是一行 `data: {json}`。
"""
import asyncio
import json
from typing import Any, AsyncIterator, Callable, Dict, Optional

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from openai_proxy.agent.service import AgentService
from openai_proxy.core.api_errors import ApiError


class ChatRequest(BaseModel):
    """一次对话请求"""

    session_id: Optional[str] = Field(None, description="为空时自动创建会话")
    message: str = Field(..., min_length=1, max_length=20000)


class SettingsRequest(BaseModel):
    """Agent 设置更新"""

    enabled: Optional[bool] = None
    model: Optional[str] = None
    system_prompt: Optional[str] = None


class SessionCreateRequest(BaseModel):
    """新建会话"""

    title: str = Field("新对话", max_length=120)


def build_agent_router(service_provider: Callable[[], AgentService]) -> APIRouter:
    """构建 Agent 路由"""
    router = APIRouter()

    @router.get("/admin/agent/status")
    async def status() -> Dict[str, Any]:
        return await asyncio.to_thread(service_provider().status)

    @router.get("/admin/agent/settings")
    async def settings() -> Dict[str, Any]:
        service = service_provider()
        return {
            "settings": await asyncio.to_thread(service.settings().to_dict),
            "selectors": await asyncio.to_thread(service.selectors),
        }

    @router.post("/admin/agent/settings")
    async def update_settings(body: SettingsRequest) -> Dict[str, Any]:
        return await service_provider().update_settings(body.model_dump(exclude_none=True))

    @router.get("/admin/agent/skills")
    async def skills() -> Dict[str, Any]:
        service = service_provider()
        return {"items": service.skills.catalog()}

    @router.post("/admin/agent/skills/reload")
    async def reload_skills() -> Dict[str, Any]:
        service = service_provider()
        count = await asyncio.to_thread(service.skills.reload)
        return {"reloaded": True, "count": count, "items": service.skills.catalog()}

    @router.get("/admin/agent/tools")
    async def tools() -> Dict[str, Any]:
        return {"items": service_provider().toolbox.definitions()}

    # ---------- 会话 ----------

    @router.get("/admin/agent/sessions")
    async def list_sessions(
        limit: int = Query(20, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(
            service_provider().list_sessions, limit, offset
        )

    @router.post("/admin/agent/sessions")
    async def create_session(body: SessionCreateRequest) -> Dict[str, Any]:
        return await asyncio.to_thread(service_provider().create_session, body.title)

    @router.get("/admin/agent/sessions/{session_id}")
    async def get_session(session_id: str) -> Dict[str, Any]:
        return await asyncio.to_thread(service_provider().get_session, session_id)

    @router.delete("/admin/agent/sessions/{session_id}")
    async def delete_session(session_id: str) -> Dict[str, Any]:
        return await asyncio.to_thread(service_provider().delete_session, session_id)

    # ---------- 待确认动作 ----------

    @router.get("/admin/agent/pending")
    async def list_pending() -> Dict[str, Any]:
        return {"items": service_provider().pending.list()}

    @router.post("/admin/agent/pending/{action_id}/approve")
    async def approve(action_id: str) -> Dict[str, Any]:
        return await service_provider().approve_pending(action_id)

    @router.post("/admin/agent/pending/{action_id}/reject")
    async def reject(action_id: str) -> Dict[str, Any]:
        return await asyncio.to_thread(service_provider().reject_pending, action_id)

    # ---------- 对话 ----------

    @router.post("/admin/agent/chat")
    async def chat(body: ChatRequest) -> Dict[str, Any]:
        """启动后台对话；真正的输出通过 runs/{id}/events 订阅"""
        service = service_provider()
        try:
            return service.runs.start(body.session_id, body.message)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(400, "agent_start_failed", f"启动对话失败: {exc}") from exc

    @router.get("/admin/agent/runs/active")
    async def active_run(session_id: str) -> Dict[str, Any]:
        """查询会话当前正在运行的任务，用于刷新后重连"""
        run = service_provider().runs.active(session_id)
        return {"run": run}

    @router.get("/admin/agent/runs/{run_id}")
    async def run_status(run_id: str) -> Dict[str, Any]:
        run = service_provider().runs.get(run_id)
        if run is None:
            raise ApiError(404, "run_not_found", f"运行不存在: {run_id}")
        return run.status()

    @router.get("/admin/agent/runs/{run_id}/events")
    async def run_events(
        run_id: str,
        from_seq: int = Query(0, alias="from", ge=0),
    ) -> StreamingResponse:
        """订阅运行事件；先重放缓冲，再持续推送"""
        run = service_provider().runs.get(run_id)
        if run is None:
            raise ApiError(404, "run_not_found", f"运行不存在: {run_id}")

        async def events() -> AsyncIterator[bytes]:
            try:
                async for event in run.subscribe(from_seq):
                    yield _sse(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 流已开始只能以事件通报
                yield _sse({"type": "error", "message": f"{type(exc).__name__}: {exc}"})

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/admin/agent/runs/{run_id}/stop")
    async def stop_run(run_id: str) -> Dict[str, Any]:
        return service_provider().runs.stop(run_id)

    return router


def _sse(event: Dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")