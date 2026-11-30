"""Agent 编排：会话、工具循环、待确认动作与设置"""
import asyncio
import json
import logging
from contextlib import aclosing
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from openai_proxy.agent.client import AgentLLMClient
from openai_proxy.agent.config import (
    AgentSettings,
    available_selectors,
    default_selector,
    resolve_selector,
)
from openai_proxy.agent.pending import (
    STATUS_ACKNOWLEDGED,
    STATUS_APPROVED,
    STATUS_REJECTED,
    PendingManager,
    extract_action_ids,
)
from openai_proxy.agent.runs import AgentRunManager
from openai_proxy.agent.skills import SkillRegistry
from openai_proxy.agent.store import AgentStore
from openai_proxy.agent.tools import AgentToolbox
from openai_proxy.config_store.service import ConfigConflict, ConfigInvalid
from openai_proxy.config_store.writer import ConfigWriteError
from openai_proxy.core.api_errors import ApiError
from openai_proxy.core.config_manager import ConfigManager
from openai_proxy.runtime_settings import RuntimeSettings
from openai_proxy.secrets.store import SecretStore
from openai_proxy.sources.platform_files import PLATFORM_FILE_OPS
from openai_proxy.sources.service import SourceService

logger = logging.getLogger(__name__)

# 失败/中断时写入的提示消息；只用于界面展示，不能再喂给模型
ERROR_MESSAGE_NAME = "__agent_error__"


class AgentService:
    """对话式数据源助手"""

    def __init__(
        self,
        config_manager: ConfigManager,
        config_service_provider: Callable[[], Any],
        source_service_provider: Callable[[], SourceService],
        secret_store: SecretStore,
        failover_provider: Callable[[], Any],
        audit: Any = None,
        boot_report_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        runtime: Optional[RuntimeSettings] = None,
        passthrough_store_provider: Callable[[], Any] = lambda: None,
        reload_callback: Optional[Callable[[], Any]] = None,
    ):
        self.config_manager = config_manager
        self.config_service_provider = config_service_provider
        self.source_service_provider = source_service_provider
        self.secret_store = secret_store
        self.failover_provider = failover_provider
        self.audit = audit
        self.boot_report_provider = boot_report_provider
        self.passthrough_store_provider = passthrough_store_provider
        self.reload_callback = reload_callback
        runtime = runtime or RuntimeSettings.from_file("models.yaml")
        self.store = AgentStore(db_path=runtime.get("agent.db_path"))
        self.skills = SkillRegistry(root=runtime.get("agent.skills_dir"))
        # 动作落库：重启不丢未过期动作，过期/处理后也能在会话历史里回显状态
        self.pending = PendingManager(store=self.store)
        self.client = AgentLLMClient(failover_provider, audit)
        self.runs = AgentRunManager(self)
        self.toolbox = AgentToolbox(
            config_manager=config_manager,
            config_service_provider=config_service_provider,
            source_service_provider=source_service_provider,
            secret_store=secret_store,
            pending=self.pending,
            skills=self.skills,
            failover_provider=failover_provider,
            audit=audit,
            probe_allow_private=runtime.get("agent.probe_allow_private"),
            passthrough_store_provider=passthrough_store_provider,
        )

    # ---------- 状态 ----------

    def settings(self) -> AgentSettings:
        return AgentSettings.from_snapshot(self.config_manager.current)

    def status(self) -> Dict[str, Any]:
        settings = self.settings()
        payload = {
            "enabled": settings.enabled,
            "settings": settings.to_dict(),
            "model": settings.model,
            "skills": self.skills.catalog(),
            "pending": self.pending.list(),
        }
        if self.boot_report_provider is not None:
            payload["boot"] = self.boot_report_provider()
        return payload

    def selectors(self) -> List[Dict[str, Any]]:
        return available_selectors(self.config_manager.current)

    # ---------- 会话 ----------

    def create_session(self, title: str = "新对话") -> Dict[str, Any]:
        return self.store.create_session(title)

    def list_sessions(self, limit: int = 20, offset: int = 0) -> Dict[str, Any]:
        return {
            "items": self.store.list_sessions(limit=limit, offset=offset),
            "total": self.store.count_sessions(),
            "limit": max(1, min(200, int(limit))),
            "offset": max(0, int(offset)),
        }

    def get_session(self, session_id: str) -> Dict[str, Any]:
        session = self.store.get_session(session_id)
        if session is None:
            raise ApiError(404, "session_not_found", f"会话不存在: {session_id}")
        # 历史消息只保存了生成动作时的文本；这里补上动作最终状态，
        # 前端据此把「待确认」标记为已过期/已处理，避免与实时审批列表不一致
        session["action_status"] = self._session_action_status(session.get("messages") or [])
        return session

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        removed = self.store.delete_session(session_id)
        if not removed:
            raise ApiError(404, "session_not_found", f"会话不存在: {session_id}")
        return {"id": session_id, "removed": True}

    # ---------- 设置 ----------

    async def update_settings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """通过配置补丁写回 agent 段，写盘后热重载"""
        ops = []
        for field in ("enabled", "model", "system_prompt"):
            if field in payload and payload[field] is not None:
                ops.append({"op": "set_agent_field", "field": field, "value": payload[field]})
        if not ops:
            raise ApiError(400, "no_changes", "没有要修改的 Agent 设置")

        resolved_model = ""
        if "model" in payload and payload.get("model"):
            resolved_model = resolve_selector(
                str(payload["model"]), self.config_manager.current
            )

        service = self.config_service_provider()
        summary = await asyncio.to_thread(
            service.write,
            ops,
            self.config_manager.current.version,
            "Agent 设置更新",
            True,
        )
        return {
            "ok": True,
            "settings": self.settings().to_dict(),
            "resolved_model": resolved_model,
            "write": summary,
        }

    # ---------- 待确认动作 ----------

    async def _run_passthrough_action(self, action, payload: Dict[str, Any]) -> Dict[str, Any]:
        """执行透传路由文件的新增/修改/删除，并热重载"""
        store = self.passthrough_store_provider()
        if store is None:
            raise ApiError(503, "passthrough_disabled", "透传路由文件管理未启用")
        try:
            if action.kind == "passthrough_create":
                summary = await asyncio.to_thread(store.create, payload["name"], payload["config"])
            elif action.kind == "passthrough_delete":
                summary = await asyncio.to_thread(store.delete, payload["name"])
            else:
                summary = await asyncio.to_thread(
                    store.apply,
                    payload["name"],
                    payload.get("ops") or [],
                    payload.get("version") or None,
                    f"Agent 确认动作: {action.kind}",
                )
        except FileExistsError as exc:
            raise ApiError(409, "passthrough_exists", str(exc)) from exc
        except FileNotFoundError as exc:
            raise ApiError(404, "passthrough_not_found", str(exc)) from exc
        except ConfigConflict as exc:
            raise ApiError(
                409, "version_conflict", "透传路由已被他人修改，请刷新后重试",
                {"expected": exc.expected, "actual": exc.actual},
            ) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc

        if summary.get("valid") is False:
            raise ApiError(400, "validation_failed", "透传路由校验未通过", {"errors": summary.get("errors", [])})
        if self.reload_callback is not None:
            summary["reload"] = await self.reload_callback()
        return summary

    async def _apply_platform_file_ops(self, action, payload: Dict[str, Any]):
        """平台级补丁写平台文件，不再兼容 models.yaml 里的旧平台块

        启动迁移会把旧平台拆到 data/plugins/config/<name>/platform.yaml；
        只有「新增平台」在文件还不存在时才走 models.yaml 的插件注册。
        """
        platform = str(payload.get("platform") or "").strip()
        ops = payload.get("ops") or []
        if not platform or not ops:
            return None

        source_service = self.source_service_provider()
        try:
            detail = await asyncio.to_thread(source_service.platform_file, platform)
        except FileNotFoundError:
            # 新增平台还没有 platform.yaml，走 models.yaml 的插件注册；
            # 已存在平台缺文件说明状态异常，不再回退旧格式。
            if action.kind == "activate_source" and platform not in self.config_manager.current.platform_configs:
                return None
            raise ApiError(404, "platform_not_found", f"平台配置不存在: {platform}") from None

        file_ops = [
            op for op in ops
            if str(op.get("op") or "") in PLATFORM_FILE_OPS
            and str(op.get("platform") or platform) == platform
        ]
        if not file_ops:
            raise ApiError(400, "bad_request", f"平台 {platform} 没有可应用到 platform.yaml 的操作")

        note = f"Agent 确认动作: {action.kind}"
        try:
            summary = await asyncio.to_thread(
                source_service.apply_platform_file,
                platform,
                file_ops,
                detail.get("version"),
                note,
            )
            if summary.get("valid") is False:
                raise ConfigInvalid(summary.get("errors", []))

            # 同一动作里可能还带别名修改，那部分仍然写 models.yaml
            other_ops = [op for op in ops if op not in file_ops]
            if other_ops:
                service = self.config_service_provider()
                summary["other"] = await asyncio.to_thread(
                    service.write, other_ops, payload.get("config_version"), note, True
                )
            summary["reload"] = await source_service.reload(platform)
            return summary
        except ConfigConflict as exc:
            raise ApiError(
                409, "version_conflict", "平台配置已被他人修改，请刷新后重试",
                {"expected": exc.expected, "actual": exc.actual},
            ) from exc
        except ConfigInvalid as exc:
            raise ApiError(400, "validation_failed", exc.message, {"errors": exc.errors}) from exc
        except ConfigWriteError as exc:
            raise ApiError(500, "write_failed", exc.message) from exc
        except ValueError as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc

    async def _remove_platform_source(self, action, payload: Dict[str, Any]):
        """删除插件平台时直接移除 platform.yaml，不再改 models.yaml"""
        platform = str(payload.get("platform") or "").strip()
        if not platform:
            return None
        source_service = self.source_service_provider()
        try:
            await asyncio.to_thread(source_service.platform_file, platform)
        except FileNotFoundError:
            raise ApiError(404, "platform_not_found", f"平台配置不存在: {platform}") from None

        note = f"Agent 确认动作: {action.kind}"
        try:
            summary = await asyncio.to_thread(
                source_service.delete_platform_file, platform, note
            )
            summary["reload"] = await source_service.reload(platform)
            return summary
        except OSError as exc:
            raise ApiError(500, "delete_failed", str(exc)) from exc

    async def approve_pending(self, action_id: str) -> Dict[str, Any]:
        action = self.pending.get(action_id)
        if action is None:
            raise ApiError(404, "pending_not_found", f"待确认动作不存在或已过期: {action_id}")

        payload = action.payload or {}
        if action.kind == "secret_input":
            missing = [
                name for name in (payload.get("names") or [])
                if self.secret_store.get(name) is None
            ]
            if missing:
                raise ApiError(400, "missing_secrets", "还有密钥未输入", {"missing": missing})
            self.pending.resolve(action_id, STATUS_ACKNOWLEDGED)
            return {"ok": True, "action": action.to_dict(), "status": "acknowledged"}

        missing = [
            name for name in (payload.get("missing_secrets") or [])
            if self.secret_store.get(name) is None
        ]
        if missing:
            raise ApiError(400, "missing_secrets", "请先输入缺失的密钥", {"missing": missing})

        # 线上插件文件：审批后直接写盘，再触发热重载
        if action.kind == "plugin_edit":
            result = await asyncio.to_thread(self.toolbox.apply_plugin_edit, payload)
            self.pending.resolve(action_id, STATUS_APPROVED)
            if self.reload_callback is not None:
                result["reload"] = await self.reload_callback()
            return {"ok": True, "action": action.to_dict(), "write": result}

        # 透传路由是独立文件，不走 models.yaml 的补丁写入
        if action.kind in {"passthrough_apply", "passthrough_create", "passthrough_delete"}:
            summary = await self._run_passthrough_action(action, payload)
            self.pending.resolve(action_id, STATUS_APPROVED)
            return {"ok": True, "action": action.to_dict(), "write": summary}

        # 平台配置已内聚到插件目录，平台级动作优先写 platform.yaml
        if action.kind == "remove_source":
            summary = await self._remove_platform_source(action, payload)
            if summary is not None:
                self.pending.resolve(action_id, STATUS_APPROVED)
                logger.info(f"Agent 动作已批准: {action.kind} {payload.get('platform') or ''}")
                return {"ok": True, "action": action.to_dict(), "write": summary}

        if action.kind in {"disable_source", "activate_source"}:
            summary = await self._apply_platform_file_ops(action, payload)
            if summary is not None:
                self.pending.resolve(action_id, STATUS_APPROVED)
                logger.info(f"Agent 动作已批准: {action.kind} {payload.get('platform') or ''}")
                return {"ok": True, "action": action.to_dict(), "write": summary}

        service = self.config_service_provider()
        try:
            if action.kind == "config_rollback":
                summary = await asyncio.to_thread(service.rollback, payload["name"])
            else:
                ops = payload.get("ops") or []
                if not ops:
                    raise ApiError(400, "empty_action", "待确认动作没有可执行的操作")
                summary = await asyncio.to_thread(
                    service.write,
                    ops,
                    payload.get("config_version"),
                    f"Agent 确认动作: {action.kind}",
                    True,
                )
        except ConfigConflict as exc:
            raise ApiError(
                409, "version_conflict", "配置已被他人修改，请刷新后重试",
                {"expected": exc.expected, "actual": exc.actual},
            ) from exc
        except ConfigInvalid as exc:
            raise ApiError(400, "validation_failed", exc.message, {"errors": exc.errors}) from exc
        except ConfigWriteError as exc:
            raise ApiError(500, "write_failed", exc.message) from exc
        except Exception:
            # 保留动作，用户可以修正后重试
            raise

        self.pending.resolve(action_id, STATUS_APPROVED)
        logger.info(f"Agent 动作已批准: {action.kind} {payload.get('platform') or ''}")
        return {"ok": True, "action": action.to_dict(), "write": summary}

    def reject_pending(self, action_id: str) -> Dict[str, Any]:
        action = self.pending.resolve(action_id, STATUS_REJECTED)
        if action is None:
            raise ApiError(404, "pending_not_found", f"待确认动作不存在: {action_id}")
        return {"ok": True, "action": action.to_dict(), "status": "rejected"}

    def _session_action_status(self, messages: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """收集会话里引用过的动作 ID，并补上它们的最终状态"""
        action_ids: List[str] = []
        for row in messages:
            action_ids.extend(extract_action_ids(row.get("content")))
        if not action_ids:
            return {}
        return self.pending.statuses(set(action_ids))

    # ---------- 对话 ----------

    async def chat_stream(self, session_id: Optional[str], message: str) -> AsyncIterator[Dict[str, Any]]:
        """一次 Agent 对话，产出 SSE 事件字典"""
        settings = self.settings()
        if not settings.enabled:
            yield {"type": "error", "message": "Agent 已禁用"}
            return

        text = str(message or "").strip()
        if not text:
            yield {"type": "error", "message": "消息不能为空"}
            return

        session = self.store.ensure_session(session_id)
        if not session_id:
            yield {"type": "session", "session": session}
        if session.get("title") in (None, "", "新对话"):
            self.store.update_title(session["id"], text[:40])
        self.store.append_message(session["id"], "user", text)

        history = self._llm_history(self.store.messages(session["id"], limit=60))
        messages: List[Dict[str, Any]] = [{"role": "system", "content": self._system_prompt(settings)}]
        messages.extend(history)

        tools = self.toolbox.definitions()
        snapshot = self.config_manager.current
        model = resolve_selector(settings.model, snapshot)
        fallback = default_selector(snapshot)
        # 只拦「连续」重复：中间插入别的工具调用就重新计数，
        # 避免调试时同参数多次调用（例如反复读取同一状态）被误判
        last_call_key = ""
        consecutive_repeats = 0

        # 不限制轮次与总时长：验证爬虫插件时耗时不可控，由用户点「停止」结束
        step = 0
        while True:
            step += 1
            yield {"type": "status", "step": step, "model": model}
            # 流式调用：正文边收边推，工具调用参数等整轮结束后才拼好
            try:
                stream = await self.client.open_stream(
                    model,
                    messages,
                    tools=tools,
                    fallback_model=fallback if model != fallback else "",
                )
            except asyncio.TimeoutError:
                # 上游自己的超时仍要给出可读提示；Agent 不再设置总时长上限
                message = "模型调用超时（上游未在超时时间内返回）"
                self.record_interruption(session["id"], message)
                yield {"type": "error", "message": message}
                return
            except Exception as exc:  # noqa: BLE001 - 失败信息要回给前端
                logger.error(f"Agent 模型调用失败: {exc}", exc_info=True)
                message = f"模型调用失败: {exc}"
                self.record_interruption(session["id"], message)
                yield {"type": "error", "message": message}
                return

            finished = None
            try:
                # aclosing：用户点「停止」时让上游流和累计器一起收尾
                async with aclosing(self.client.consume(stream)) as events:
                    async for item in events:
                        if item.get("type") == "text":
                            yield {"type": "delta", "text": item["text"]}
                        elif item.get("type") == "end":
                            finished = item["result"]
            except asyncio.TimeoutError:
                message = "模型调用超时（上游未在超时时间内返回）"
                self.record_interruption(session["id"], message)
                yield {"type": "error", "message": message}
                return
            except Exception as exc:  # noqa: BLE001 - 流中途失败也要给前端提示
                logger.error(f"Agent 流式调用失败: {exc}", exc_info=True)
                message = f"模型调用失败: {exc}"
                self.record_interruption(session["id"], message)
                yield {"type": "error", "message": message}
                return

            if finished is None:
                # 生成器被提前关闭（停止按钮），不再继续后续轮次
                return

            assistant = finished.message or {}
            content = _content_text(assistant.get("content"))
            tool_calls = _normalize_tool_calls(assistant.get("tool_calls"))
            if not content and not tool_calls:
                message = "模型没有返回内容"
                self.record_interruption(session["id"], message)
                yield {"type": "error", "message": message}
                return
            self.store.append_message(
                session["id"], "assistant", content, tool_calls=tool_calls or None
            )

            if not tool_calls:
                yield {
                    "type": "done",
                    "session_id": session["id"],
                    "model": finished.model or settings.model,
                    "usage": finished.usage or {},
                }
                return

            messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
            for call in tool_calls:
                name = call["function"]["name"]
                raw_args = call["function"].get("arguments") or "{}"
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except ValueError:
                    arguments = {}
                key = f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False)}"
                # 与上一次调用完全相同才算连续；换了工具或参数就重置
                if key == last_call_key:
                    consecutive_repeats += 1
                else:
                    last_call_key = key
                    consecutive_repeats = 1

                yield {"type": "tool_start", "id": call.get("id"), "name": name, "arguments": arguments}
                if consecutive_repeats > 2:
                    output = json.dumps(
                        {"ok": False, "error": "连续多次以相同参数调用同一工具，已中止；请换一种方式或先检查当前状态"},
                        ensure_ascii=False,
                    )
                else:
                    output = await self.toolbox.execute(name, arguments)
                yield {"type": "tool_result", "id": call.get("id"), "name": name, "output": _safe_json(output)}

                self.store.append_message(
                    session["id"],
                    "tool",
                    output,
                    tool_call_id=call.get("id"),
                    name=name,
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "name": name,
                    "content": output,
                })

    # ---------- 内部 ----------

    def record_interruption(self, session_id: str, message: str = "已停止生成") -> None:
        """把失败/停止写进会话，刷新后不会只剩一条没有回复的用户消息"""
        self.store.append_message(
            session_id,
            "assistant",
            f"⚠️ {message}",
            name=ERROR_MESSAGE_NAME,
        )

    def _llm_history(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """把存储行转换成 OpenAI messages"""
        messages: List[Dict[str, Any]] = []
        for row in rows:
            if row.get("name") == ERROR_MESSAGE_NAME:
                continue
            role = row.get("role")
            item: Dict[str, Any] = {"role": role, "content": row.get("content") or ""}
            if row.get("tool_calls"):
                item["tool_calls"] = _normalize_tool_calls(row["tool_calls"])
            if row.get("tool_call_id"):
                item["tool_call_id"] = row["tool_call_id"]
            if row.get("name"):
                item["name"] = row["name"]
            messages.append(item)
        return messages

    def _system_prompt(self, settings: AgentSettings) -> str:
        if settings.system_prompt:
            return settings.system_prompt
        snapshot = self.config_manager.current
        sources = []
        for platform_name, models in snapshot.models.items():
            sources.append(f"- {platform_name}: {len(models)} 个模型")
        aliases = ", ".join(sorted(snapshot.all_aliases)) or "无"
        skills = "\n".join(
            f"- {item['name']}: {item['description']}（{item['when_to_use']}）"
            for item in self.skills.catalog()
        ) or "无"
        return (
            "你是 AI Model Gateway 的数据源助手，负责通过对话帮助管理员增加、调试和停用模型数据源。\n"
            "工具规则：\n"
            "1. 只有一个 toolbox 工具。先用 toolbox(action=\"list\") 看目录，"
            "用 search 找工具，用 show 看参数 Schema，最后 call 执行；不要猜参数。\n"
            "2. 修改已有插件时优先 toolbox call plugin/read + plugin/edit，做精确替换；"
            "只有新建或整体重写时才用 plugin/write。\n"
            "3. 写插件后必须依次 plugin/validate、plugin/preview；预览通过后才 source/activate。\n"
            "4. source/activate、source/disable、source/remove、alias/set 只会生成待确认动作，"
            "不要在回复里声称已经生效；要提示用户点击确认。\n"
            "5. 永远不要输出、猜测或要求用户在聊天里粘贴密钥明文。需要密钥时用 secrets/request，"
            "配置里使用 ${secret:NAME} 或 ${ENV_NAME} 占位符。\n"
            "6. 示例和文档使用通用占位符：example-platform、model-a、https://api.example.com/v1。\n"
            "7. 插件必须继承 openai_proxy.core.base_plugin.BasePlugin，并实现 get_models 与 health_check。\n"
            "8. 写插件前先通过 toolbox call skills/load 加载对应 Skill；预览为空时先排障，不要直接激活。\n\n"
            f"当前数据源：\n{chr(10).join(sources) or '无'}\n"
            f"当前别名：{aliases}\n"
            f"可用 Skill：\n{skills}\n"
        )


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    return str(content)


def _normalize_tool_calls(raw: Any) -> List[Dict[str, Any]]:
    """兼容字符串与对象两种 tool_calls 形状"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    calls = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        function = item.get("function") or {}
        name = function.get("name") or item.get("name")
        if not name:
            continue
        arguments = function.get("arguments")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments or {}, ensure_ascii=False)
        calls.append({
            "id": item.get("id") or f"call_{len(calls)}",
            "type": "function",
            "function": {"name": str(name), "arguments": arguments},
        })
    return calls


def _safe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text
