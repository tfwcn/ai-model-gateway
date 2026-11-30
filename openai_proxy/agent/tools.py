"""Agent 工具集

所有工具返回 JSON 字符串，方便直接作为 tool message 交给模型。
写配置和改别名的动作只生成 pending_action，必须由前端确认后才执行。
"""
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import aiohttp

from openai_proxy.agent.pending import PendingManager
from openai_proxy.agent.skills import SkillRegistry
from openai_proxy.agent.tool_specs import (
    CATEGORIES,
    TOOL_SPECS,
    ToolSpec,
    resolve_spec,
    toolbox_schema,
)
from openai_proxy.core.api_errors import ApiError
from openai_proxy.config_store.document import ConfigDocument
from openai_proxy.core.config_manager import ConfigManager
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.secrets.store import SecretStore
from openai_proxy.sources.service import SourceService

logger = logging.getLogger(__name__)

_PLATFORM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MAX_TOOL_RESULT = 24_000


class AgentToolbox:
    """工具定义与执行"""

    def __init__(
        self,
        config_manager: ConfigManager,
        config_service_provider: Callable[[], Any],
        source_service_provider: Callable[[], SourceService],
        secret_store: SecretStore,
        pending: PendingManager,
        skills: SkillRegistry,
        failover_provider: Callable[[], Any] = lambda: None,
        audit: Any = None,
        probe_allow_private: bool = False,
        passthrough_store_provider: Callable[[], Any] = lambda: None,
    ):
        self.config_manager = config_manager
        self.config_service_provider = config_service_provider
        self.source_service_provider = source_service_provider
        self.secret_store = secret_store
        self.pending = pending
        self.skills = skills
        self.failover_provider = failover_provider
        self.audit = audit
        self.probe_allow_private = bool(probe_allow_private)
        self.passthrough_store_provider = passthrough_store_provider
        self.registry = config_manager.plugin_manager.registry

    # ---------- 定义 ----------

    def definitions(self) -> List[Dict[str, Any]]:
        """只暴露一个 toolbox；具体工具 Schema 按需 show"""
        return [toolbox_schema()]

    async def execute(self, name: str, arguments: Dict[str, Any]) -> str:
        """执行工具并返回 JSON 字符串

        `toolbox` 是唯一暴露给模型的入口；直接工具名保留给内部调用与测试。
        """
        try:
            if name == "toolbox":
                return _json(await self._toolbox(arguments or {}))[:_MAX_TOOL_RESULT]

            spec = resolve_spec(name)
            if isinstance(spec, list):
                return _json({
                    "ok": False,
                    "error": f"工具名 {name} 有多个匹配，请用完整路径",
                    "candidates": [item.path for item in spec],
                })
            handler_name = spec.method if isinstance(spec, ToolSpec) else f"_tool_{name}"
            handler = getattr(self, handler_name, None)
            if handler is None:
                return _json({"ok": False, "error": f"未知工具: {name}"})
            result = await handler(arguments or {})
            text = _json(result)
            return text[:_MAX_TOOL_RESULT]
        except ApiError as exc:
            return _json({"ok": False, "error": exc.message, "code": exc.code})
        except Exception as exc:  # noqa: BLE001 - 工具失败要回给模型而不是打断循环
            logger.error(f"Agent 工具 {name} 失败: {exc}", exc_info=True)
            return _json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    # ---------- toolbox ----------

    async def _toolbox(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """单入口工具箱：list / search / show / call"""
        action = str(args.get("action") or "").strip()
        if action == "list":
            return self._toolbox_list(str(args.get("path") or ""))
        if action == "search":
            return self._toolbox_search(str(args.get("keyword") or ""))
        if action == "show":
            return self._toolbox_show(str(args.get("name") or ""))
        if action == "call":
            return await self._toolbox_call(str(args.get("name") or ""), args.get("args") or {})
        return {"ok": False, "error": "action 必须是 list/search/show/call"}

    def _toolbox_list(self, path: str) -> Dict[str, Any]:
        """按目录渐进式展示，根目录只给分类数量"""
        parts = [part for part in path.strip("/").split("/") if part]
        if not parts:
            lines = ["工具箱（用 path 下钻，或用 search/show/call）", ""]
            for category, specs in sorted(CATEGORIES.items()):
                lines.append(f"- {category}（{len(specs)} 个工具）")
            lines.append("")
            lines.append('示例：toolbox(action="list", path="plugin")')
            return {"ok": True, "text": "\n".join(lines)}

        category = parts[0]
        specs = CATEGORIES.get(category)
        if not specs:
            return {"ok": False, "error": f"目录不存在: {category}", "categories": sorted(CATEGORIES)}
        if len(parts) > 1:
            target = "/".join(parts)
            spec = resolve_spec(target)
            if isinstance(spec, ToolSpec):
                return self._toolbox_show(spec.path)
            return {"ok": False, "error": f"工具不存在: {target}"}

        lines = [f"📂 {category}（{len(specs)} 个工具）", ""]
        for spec in specs:
            lines.append(f"- {spec.path}  {spec.description[:60]}")
        lines.append("")
        lines.append('调用前先 toolbox(action="show", name="完整路径") 查看参数。')
        return {"ok": True, "text": "\n".join(lines)}

    def _toolbox_search(self, keyword: str) -> Dict[str, Any]:
        """按名称/描述/标签搜索，返回完整路径"""
        text = keyword.strip().lower()
        if not text:
            return {"ok": False, "error": "keyword 不能为空"}
        matches = []
        for spec in TOOL_SPECS:
            haystack = " ".join((spec.path, spec.name, spec.description, " ".join(spec.tags))).lower()
            if text in haystack:
                matches.append(spec)
        if not matches:
            return {"ok": False, "error": f"没有匹配: {keyword}", "hint": "可以先用 list 查看目录"}
        lines = [f"匹配 {len(matches)} 个工具："]
        for spec in matches[:20]:
            lines.append(f"- {spec.path}  {spec.description[:80]}")
        return {"ok": True, "text": "\n".join(lines)}

    def _toolbox_show(self, name: str) -> Dict[str, Any]:
        spec = resolve_spec(name)
        if spec is None:
            return {"ok": False, "error": f"工具不存在: {name}"}
        if isinstance(spec, list):
            return {"ok": False, "error": "工具名不唯一，请用完整路径", "candidates": [item.path for item in spec]}
        schema = _json(spec.schema())
        return {"ok": True, "tool": spec.path, "description": spec.description, "schema": schema}

    async def _toolbox_call(self, name: str, args: Any) -> Dict[str, Any]:
        spec = resolve_spec(name)
        if spec is None:
            return {"ok": False, "error": f"工具不存在: {name}"}
        if isinstance(spec, list):
            return {"ok": False, "error": "工具名不唯一，请用完整路径", "candidates": [item.path for item in spec]}
        if not isinstance(args, dict):
            return {"ok": False, "error": "args 必须是 JSON 对象"}

        missing = [key for key in spec.required if key not in args]
        if missing:
            return {
                "ok": False,
                "error": f"缺少必填参数: {', '.join(missing)}",
                "tool": spec.path,
                "schema": _json(spec.schema()),
            }
        unknown = [key for key in args if key not in spec.properties]
        if unknown:
            return {
                "ok": False,
                "error": f"未知参数: {', '.join(unknown)}",
                "tool": spec.path,
                "schema": _json(spec.schema()),
            }

        output = await self.execute(spec.path, args)
        try:
            parsed = json.loads(output)
        except ValueError:
            parsed = output
        ok = not (isinstance(parsed, dict) and parsed.get("ok") is False)
        return {"ok": ok, "tool": spec.path, "result": parsed}

    # ---------- 查询 ----------

    async def _tool_sources_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self.source_service_provider().list_sources()}

    async def _tool_source_inspect(self, args: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(args.get("platform") or "").strip()
        config = self.config_manager.current.platform_configs.get(platform)
        if not isinstance(config, dict):
            return {"ok": False, "error": f"平台不存在: {platform}"}
        safe = dict(config)
        safe["apiKey"] = "***" if config.get("apiKey") else ""
        descriptor = self.registry.describe((config.get("plugin") or {}).get("code"))
        return {"ok": True, "platform": platform, "config": safe, "plugin": descriptor}

    async def _tool_models_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        snapshot = self.config_manager.current
        aliases = {name: selectors for name, selectors in snapshot.all_aliases.items()}
        models = []
        for platform_name, platform_models in snapshot.models.items():
            for model in platform_models[:200]:
                models.append({"selector": f"{platform_name}|{model.model}", "platform": platform_name, "model": model.model, "weight": model.weight})
        return {"ok": True, "aliases": aliases, "models": models[:400]}

    async def _tool_secrets_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "enabled": self.secret_store.enabled, "items": self.secret_store.list_names()}

    # ---------- 全局配置 ----------

    async def _tool_config_read(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """返回整份配置的脱敏视图，不包含任何密钥明文"""
        document = ConfigDocument.load(self.config_manager.config_file)
        view = document.view()
        return {
            "ok": True,
            "version": view["version"],
            "config_version": view["config_version"],
            "runtime": view["runtime"],
            "agent": view["agent"],
            "audit": view["audit"],
            "aliases": view["aliases"],
            "platforms": view["platforms"],
            "passthrough": view["passthrough"],
            "errors": view["errors"],
            "warnings": view["warnings"],
        }

    async def _tool_config_backups(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self.config_service_provider().backups()}

    async def _tool_config_rollback(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "name 不能为空"}
        action = self.pending.create(
            kind="config_rollback",
            summary=f"回滚配置到备份 {name}",
            payload={"name": name, "config_version": self.config_manager.current.version},
        )
        return {
            "ok": True,
            "status": "pending_confirmation",
            "action": action.to_dict(),
            "hint": "回滚前会先备份当前内容；确认后才会写盘。",
        }

    async def _tool_settings_set(self, args: Dict[str, Any]) -> Dict[str, Any]:
        scope = str(args.get("scope") or "").strip().lower()
        field = str(args.get("field") or "").strip()
        if scope not in {"audit", "agent", "runtime"}:
            return {"ok": False, "error": "scope 只能是 audit / agent / runtime"}
        if not field:
            return {"ok": False, "error": "field 不能为空"}
        op_name = {
            "audit": "set_audit_field",
            "agent": "set_agent_field",
            "runtime": "set_runtime_field",
        }[scope]
        op = {"op": op_name, "field": field, "value": args.get("value")}
        action = self.pending.create(
            kind="config_update",
            summary=f"修改 {scope}.{field}",
            payload={
                "scope": scope,
                "field": field,
                "ops": [op],
                "config_version": self.config_manager.current.version,
            },
        )
        return {
            "ok": True,
            "status": "pending_confirmation",
            "action": action.to_dict(),
            "hint": "请在管理台确认；确认前不会写盘。",
        }

    # ---------- 透传路由文件 ----------

    def _passthrough_store(self):
        store = self.passthrough_store_provider()
        if store is None:
            raise ApiError(503, "passthrough_disabled", "透传路由文件管理未启用")
        return store

    async def _tool_passthrough_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, **self._passthrough_store().list()}

    async def _tool_passthrough_get(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(args.get("name") or "").strip()
        try:
            return {"ok": True, **self._passthrough_store().detail(name)}
        except FileNotFoundError as exc:
            return {"ok": False, "error": str(exc)}

    async def _tool_passthrough_apply(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(args.get("name") or "").strip()
        ops = args.get("ops")
        if not name or not isinstance(ops, list) or not ops:
            return {"ok": False, "error": "name 与 ops 必填"}
        action = self.pending.create(
            kind="passthrough_apply",
            summary=f"修改透传路由 {name}",
            payload={"name": name, "ops": ops, "version": str(args.get("version") or "")},
        )
        return {
            "ok": True,
            "status": "pending_confirmation",
            "action": action.to_dict(),
            "hint": "确认后写回 data/passthrough/<路由名>.yaml 并热重载。",
        }

    async def _tool_passthrough_create(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(args.get("name") or "").strip()
        config = args.get("config")
        if not name or not isinstance(config, dict):
            return {"ok": False, "error": "name 与 config 必填"}
        action = self.pending.create(
            kind="passthrough_create",
            summary=f"新增透传路由 {name}",
            payload={"name": name, "config": config},
        )
        return {"ok": True, "status": "pending_confirmation", "action": action.to_dict()}

    async def _tool_passthrough_remove(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "name 不能为空"}
        action = self.pending.create(
            kind="passthrough_delete",
            summary=f"删除透传路由 {name}",
            payload={"name": name},
        )
        return {"ok": True, "status": "pending_confirmation", "action": action.to_dict()}

    async def _tool_skill_load(self, args: Dict[str, Any]) -> Dict[str, Any]:
        skill = self.skills.load(str(args.get("name") or ""))
        if skill is None:
            return {"ok": False, "error": "Skill 不存在", "available": self.skills.names()}
        return {"ok": True, "name": skill.name, "body": skill.body, "allowed_tools": skill.allowed_tools}

    # ---------- 探测 ----------

    async def _tool_http_probe(self, args: Dict[str, Any]) -> Dict[str, Any]:
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return {"ok": False, "error": "url 必须以 http:// 或 https:// 开头"}
        await _assert_probe_allowed(url, self.probe_allow_private)

        method = str(args.get("method") or "GET").upper()
        headers = self._resolve_headers(args.get("headers") or {})
        body = args.get("body")
        timeout = max(1.0, min(120.0, float(args.get("timeout") or 20)))
        max_bytes = max(1024, min(512_000, int(args.get("max_bytes") or 65536)))

        started = time.time()
        request_kwargs: Dict[str, Any] = {"headers": headers}
        if body is not None:
            if isinstance(body, (dict, list)):
                request_kwargs["json"] = body
            else:
                request_kwargs["data"] = str(body)

        async with aiohttp.ClientSession() as session:
            async with session.request(
                method, url, timeout=aiohttp.ClientTimeout(total=timeout), **request_kwargs
            ) as response:
                raw = await response.content.read(max_bytes + 1)
                truncated = len(raw) > max_bytes
                text = raw[:max_bytes].decode(response.charset or "utf-8", errors="replace")
                return {
                    "ok": 200 <= response.status < 400,
                    "status": response.status,
                    "url": str(response.url),
                    "headers": {key: value for key, value in response.headers.items()
                                if key.lower() in ("content-type", "content-length", "server", "date")},
                    "bytes": len(raw),
                    "truncated": truncated,
                    "body": text,
                    "elapsed_ms": int((time.time() - started) * 1000),
                }

    # ---------- 插件草稿 ----------

    async def _tool_plugin_write(self, args: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(args.get("platform") or "").strip()
        if not _PLATFORM_RE.match(platform):
            return {"ok": False, "error": "platform 只能包含字母、数字、下划线、点和短横线"}
        code = str(args.get("code") or "")
        if not code.strip():
            return {"ok": False, "error": "code 不能为空"}
        class_name = str(args.get("class_name") or "").strip()
        if not class_name.isidentifier():
            return {"ok": False, "error": "class_name 必须是合法 Python 标识符"}

        target = os.path.join(self.registry.dynamic_dir, platform)
        if os.path.isdir(target) and not bool(args.get("overwrite")):
            return {"ok": False, "error": f"草稿已存在: {platform}；需要覆盖请传 overwrite=true"}

        manifest = {
            "id": platform,
            "name": str((args.get("manifest") or {}).get("name") or platform),
            "version": str((args.get("manifest") or {}).get("version") or "0.1.0"),
            "plugin_api": 1,
            "kind": str(args.get("kind") or (args.get("manifest") or {}).get("kind") or "api"),
            "entry": "plugin.py",
            "class": class_name,
            "requires_api_key": bool((args.get("manifest") or {}).get("requires_api_key", True)),
            "requires_base_url": bool((args.get("manifest") or {}).get("requires_base_url", True)),
            "description": str((args.get("manifest") or {}).get("description") or ""),
        }
        manifest.update(args.get("manifest") or {})
        # 目录名、入口与类名必须以本次写入为准，避免 manifest 把加载器带偏
        manifest.update({"id": platform, "entry": "plugin.py", "class": class_name, "plugin_api": 1})
        platform_config = args.get("platform_config")
        if isinstance(platform_config, dict) and platform_config:
            platform_config = dict(platform_config)
            platform_config.setdefault("name", platform)

        if os.path.isdir(target):
            self._backup_draft(target, platform)
        files = {
            "plugin.py": code.encode("utf-8"),
            "plugin.yaml": _yaml_dump(manifest).encode("utf-8"),
        }
        if platform_config:
            # 平台配置独立成 platform.yaml：Agent 重新写插件代码时不会把它丢掉
            files["platform.yaml"] = _yaml_dump(platform_config).encode("utf-8")
        _atomic_write_dir(target, files)
        digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
        return {
            "ok": True,
            "code": f"dynamic.{platform}",
            "path": target,
            "sha256": digest,
            "manifest": manifest,
            "platform_config": platform_config or None,
            "next": ["plugin_validate", "plugin_preview"],
        }

    def _backup_draft(self, target: str, platform: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = os.path.join(self.registry.runtime_dir, ".backup", "dynamic", platform, stamp)
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        shutil.copytree(target, destination)
        logger.info(f"动态插件草稿已备份: {destination}")

    async def _tool_plugin_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        root = self._plugin_dir(args.get("platform"))
        if root is None:
            return {"ok": False, "error": "找不到插件目录"}
        base = self._safe_join(root, str(args.get("path") or ""))
        if base is None:
            return {"ok": False, "error": "路径不能超出插件目录"}
        if not os.path.isdir(base):
            return {"ok": False, "error": f"目录不存在: {args.get('path')}"}
        items = []
        for directory, subdirs, files in os.walk(base):
            subdirs[:] = sorted(
                name for name in subdirs
                if name not in {"cache", "__pycache__", ".backup"} and not name.startswith(".")
            )
            for name in sorted(files):
                if name.startswith(".") or name == ".seed.json":
                    continue
                path = os.path.join(directory, name)
                items.append({
                    "path": os.path.relpath(path, root),
                    "size": os.path.getsize(path),
                })
                if len(items) >= 200:
                    break
            if len(items) >= 200:
                break
        return {"ok": True, "platform": args.get("platform"), "root": root, "items": items}

    async def _tool_plugin_read(self, args: Dict[str, Any]) -> Dict[str, Any]:
        root = self._plugin_dir(args.get("platform"))
        if root is None:
            return {"ok": False, "error": "找不到插件目录"}
        path = self._safe_join(root, str(args.get("path") or ""))
        if path is None:
            return {"ok": False, "error": "路径不能超出插件目录"}
        if not os.path.isfile(path):
            return {"ok": False, "error": f"文件不存在: {args.get('path')}"}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
        except UnicodeDecodeError:
            return {"ok": False, "error": "不是 UTF-8 文本文件"}
        offset = max(1, int(args.get("offset") or 1))
        limit = max(1, min(1000, int(args.get("limit") or 400)))
        selected = lines[offset - 1: offset - 1 + limit]
        content = "\n".join(f"{offset + index}: {line}" for index, line in enumerate(selected))
        return {
            "ok": True,
            "path": os.path.relpath(path, root),
            "start_line": offset,
            "end_line": offset + len(selected) - 1,
            "total_lines": len(lines),
            "content": content,
        }

    async def _tool_plugin_edit(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """编辑插件文件

        动态目录是草稿区，可以直接改；builtin/config/market 是线上插件，
        只能生成待确认动作，避免 Agent 绕过审批改现有平台配置。
        """
        root = self._plugin_dir(args.get("platform"))
        if root is None:
            return {"ok": False, "error": "找不到插件目录"}
        path = self._safe_join(root, str(args.get("path") or ""))
        if path is None:
            return {"ok": False, "error": "路径不能超出插件目录"}
        old_string = str(args.get("old_string") or "")
        new_string = str(args.get("new_string") or "")
        replace_all = bool(args.get("replace_all"))
        error = self._check_edit(path, old_string, new_string, replace_all)
        if error:
            return error

        source = self._plugin_source(path)
        if source != "dynamic":
            action = self.pending.create(
                kind="plugin_edit",
                summary=f"修改线上插件文件 {args.get('platform')}/{args.get('path')}",
                payload={
                    "platform": str(args.get("platform") or ""),
                    "path": str(args.get("path") or ""),
                    "old_string": old_string,
                    "new_string": new_string,
                    "replace_all": replace_all,
                },
            )
            return {
                "ok": True,
                "status": "pending_confirmation",
                "action": action.to_dict(),
                "hint": "线上插件文件需要用户确认；确认后才会写盘并热重载。",
            }
        return self._perform_edit(root, path, old_string, new_string, replace_all)

    def _check_edit(
        self, path: str, old_string: str, new_string: str, replace_all: bool
    ) -> Optional[Dict[str, Any]]:
        """写盘前的静态检查；返回错误字典或 None"""
        if not old_string:
            return {"ok": False, "error": "old_string 不能为空"}
        if old_string == new_string:
            return {"ok": False, "error": "old_string 与 new_string 相同"}
        if not os.path.isfile(path):
            return {"ok": False, "error": f"文件不存在: {os.path.basename(path)}"}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
        except UnicodeDecodeError:
            return {"ok": False, "error": "不是 UTF-8 文本文件"}
        count = text.count(old_string)
        if count == 0:
            return {
                "ok": False,
                "error": "未找到要替换的文本",
                "hint": "先用 plugin/read 查看原文，注意缩进、空行与换行符必须完全一致",
            }
        if count > 1 and not replace_all:
            return {
                "ok": False,
                "error": f"old_string 匹配到 {count} 处，不唯一",
                "lines": _match_line_numbers(text, old_string),
                "hint": "补充更多上下文使其唯一，或传 replace_all=true",
            }
        return None

    def _perform_edit(
        self, root: str, path: str, old_string: str, new_string: str, replace_all: bool
    ) -> Dict[str, Any]:
        """真正写盘（只用于动态草稿）"""
        error = self._check_edit(path, old_string, new_string, replace_all)
        if error:
            return error
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        count = text.count(old_string)
        new_text = text.replace(old_string, new_string, -1 if replace_all else 1)
        self._backup_plugin_file(path, root)
        _atomic_write_file(path, new_text)
        snippet = _context_snippet(new_text, new_string)
        return {
            "ok": True,
            "path": os.path.relpath(path, root),
            "replaced": count if replace_all else 1,
            "snippet": snippet,
        }

    def apply_plugin_edit(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """审批通过后写线上插件文件"""
        root = self._plugin_dir(payload.get("platform"))
        if root is None:
            raise ApiError(404, "plugin_not_found", f"找不到插件目录: {payload.get('platform')}")
        path = self._safe_join(root, str(payload.get("path") or ""))
        if path is None:
            raise ApiError(400, "bad_path", "路径不能超出插件目录")
        result = self._perform_edit(
            root,
            path,
            str(payload.get("old_string") or ""),
            str(payload.get("new_string") or ""),
            bool(payload.get("replace_all")),
        )
        if not result.get("ok"):
            raise ApiError(400, "plugin_edit_failed", result.get("error") or "插件编辑失败")
        return result

    def _plugin_source(self, path: str) -> str:
        """文件属于哪个来源：dynamic / builtin / config / market"""
        for source, directory in (
            ("dynamic", self.registry.dynamic_dir),
            ("builtin", self.registry.builtin_dir),
            ("config", self.registry.config_dir),
            ("market", self.registry.market_dir),
        ):
            try:
                if os.path.commonpath([os.path.abspath(path), os.path.abspath(directory)]) == os.path.abspath(directory):
                    return source
            except ValueError:
                continue
        return ""

    def _plugin_dir(self, platform: Any) -> Optional[str]:
        text = str(platform or "").strip()
        if not text:
            return None
        candidates = [text] if "." in text else [
            f"dynamic.{text}", f"builtin.{text}", f"config.{text}", f"market.{text}",
        ]
        for code in candidates:
            descriptor = self.registry.resolve(code)
            if descriptor is not None and descriptor.directory:
                return descriptor.directory
        return None

    @staticmethod
    def _safe_join(root: str, relative: str) -> Optional[str]:
        text = str(relative or "").strip().lstrip("/")
        root_abs = os.path.abspath(root)
        target = os.path.abspath(os.path.join(root_abs, text))
        if os.path.commonpath([root_abs, target]) != root_abs:
            return None
        return target

    def _backup_plugin_file(self, path: str, root: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        relative = os.path.relpath(path, root)
        destination = os.path.join(
            self.registry.runtime_dir, ".backup", "plugin-edit", os.path.basename(root), stamp, relative
        )
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        shutil.copy2(path, destination)

    async def _tool_plugin_validate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return await self.source_service_provider().validate({
            "code": args.get("code"),
            "plugin_config": args.get("plugin_config") or {},
        })

    async def _tool_plugin_preview(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return await self.source_service_provider().preview({
            "code": args.get("code"),
            "plugin_config": args.get("plugin_config") or {},
            "api_key": args.get("api_key"),
            "base_url": args.get("base_url"),
            "timeout": args.get("timeout") or 30,
        })

    # ---------- 待确认动作 ----------

    async def _tool_source_activate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(args.get("platform") or "").strip()
        if not _PLATFORM_RE.match(platform):
            return {"ok": False, "error": "platform 不合法"}
        code = str(args.get("code") or "").strip()
        if not code:
            return {"ok": False, "error": "code 不能为空"}
        descriptor = self.registry.resolve(code)
        if descriptor is None:
            return {"ok": False, "error": f"无法解析插件: {code}"}

        plugin_config = dict(args.get("plugin_config") or {})
        plugin_config.setdefault("code", code)
        plugin_config.setdefault("requires_api_key", bool(args.get("requires_api_key", descriptor.manifest.requires_api_key)))
        plugin_config.setdefault("requires_base_url", bool(args.get("requires_base_url", descriptor.manifest.requires_base_url)))
        if descriptor.version and not plugin_config.get("version"):
            plugin_config["version"] = descriptor.version

        snapshot = self.config_manager.current
        existing = snapshot.platform_configs.get(platform)
        secret_name = str(args.get("api_key_secret") or "").strip()
        api_key_value = ""
        if secret_name:
            api_key_value = f"${{secret:{secret_name}}}"
        elif args.get("api_key_placeholder"):
            api_key_value = str(args["api_key_placeholder"])

        ops: List[Dict[str, Any]] = []
        bundled = bool(descriptor.manifest.platform)
        if bundled and not isinstance(existing, dict):
            # 平台配置已经内聚在插件目录：models.yaml 只保留一条注册
            overrides: Dict[str, Any] = {"enabled": True}
            if args.get("base_url"):
                overrides["baseUrl"] = args["base_url"]
            if api_key_value:
                overrides["apiKey"] = api_key_value
            if args.get("models"):
                overrides["models"] = list(args["models"])
            ops.append({
                "op": "set_plugin_registration",
                "platform": platform,
                "code": code,
                "overrides": overrides,
            })
        elif isinstance(existing, dict):
            ops.append({"op": "set_platform_plugin", "platform": platform, "plugin": plugin_config})
            if args.get("base_url"):
                ops.append({"op": "set_platform_field", "platform": platform, "field": "baseUrl", "value": args["base_url"]})
            if api_key_value:
                ops.append({"op": "set_platform_field", "platform": platform, "field": "apiKey", "value": api_key_value})
        else:
            config = {
                "baseUrl": str(args.get("base_url") or ""),
                "plugin": plugin_config,
                "models": list(args.get("models") or []),
                "timeout": 120,
                "weight": 1,
                "enabled": True,
            }
            if api_key_value:
                config["apiKey"] = api_key_value
            ops.append({"op": "add_platform", "platform": platform, "config": config})

        alias = str(args.get("alias") or "").strip()
        alias_ops: List[Dict[str, Any]] = []
        if alias:
            current = list(snapshot.all_aliases.get(alias) or [])
            new_selectors = [f"{platform}|{model}" for model in (args.get("models") or [])] or [platform]
            if str(args.get("alias_mode") or "add") == "replace":
                selectors = new_selectors
            else:
                selectors = current + [item for item in new_selectors if item not in current]
            alias_ops.append({"op": "set_alias_selectors", "alias": alias, "selectors": selectors})

        missing_secrets = self._missing_secrets(
            secret_name,
            api_key_value,
            (descriptor.manifest.platform or {}).get("apiKey") if bundled else "",
        )

        action = self.pending.create(
            kind="activate_source",
            summary=f"激活平台 {platform}（插件 {code}）",
            payload={
                "platform": platform,
                "code": code,
                "ops": ops + alias_ops,
                "config_version": snapshot.version,
                "missing_secrets": missing_secrets,
                "alias": alias,
            },
        )
        return {
            "ok": True,
            "status": "pending_confirmation",
            "action": action.to_dict(),
            "missing_secrets": missing_secrets,
            "hint": "请让用户在管理台确认；确认前不会写入配置。",
        }

    async def _tool_source_disable(self, args: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(args.get("platform") or "").strip()
        snapshot = self.config_manager.current
        if platform not in snapshot.platform_configs:
            return {"ok": False, "error": f"平台不存在: {platform}"}
        action = self.pending.create(
            kind="disable_source",
            summary=f"停用平台 {platform}",
            payload={
                "platform": platform,
                "config_version": snapshot.version,
                "ops": [{"op": "set_platform_field", "platform": platform, "field": "enabled", "value": False}],
            },
        )
        return {"ok": True, "status": "pending_confirmation", "action": action.to_dict()}

    async def _tool_source_remove(self, args: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(args.get("platform") or "").strip()
        snapshot = self.config_manager.current
        if platform not in snapshot.platform_configs:
            return {"ok": False, "error": f"平台不存在: {platform}"}
        action = self.pending.create(
            kind="remove_source",
            summary=f"删除平台 {platform}",
            payload={
                "platform": platform,
                "config_version": snapshot.version,
                "ops": [{"op": "remove_platform", "platform": platform}],
            },
        )
        return {"ok": True, "status": "pending_confirmation", "action": action.to_dict()}

    async def _tool_alias_set(self, args: Dict[str, Any]) -> Dict[str, Any]:
        alias = str(args.get("alias") or "").strip()
        selectors = args.get("selectors")
        if not alias or not isinstance(selectors, list):
            return {"ok": False, "error": "alias 与 selectors 必填"}
        snapshot = self.config_manager.current
        action = self.pending.create(
            kind="alias_set",
            summary=f"设置别名 {alias}（{len(selectors)} 个选择器）",
            payload={
                "alias": alias,
                "config_version": snapshot.version,
                "ops": [{"op": "set_alias_selectors", "alias": alias, "selectors": selectors}],
            },
        )
        return {"ok": True, "status": "pending_confirmation", "action": action.to_dict()}

    async def _tool_secrets_request(self, args: Dict[str, Any]) -> Dict[str, Any]:
        names = [str(item).strip() for item in (args.get("names") or []) if str(item).strip()]
        if not names:
            return {"ok": False, "error": "names 不能为空"}
        action = self.pending.create(
            kind="secret_input",
            summary=f"需要用户输入 {len(names)} 个密钥",
            payload={"names": names, "reason": str(args.get("reason") or "")},
        )
        return {"ok": True, "status": "pending_confirmation", "action": action.to_dict()}

    # ---------- 模型测试 ----------

    async def _tool_models_test(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from openai_proxy.agent.config import resolve_selector

        selector = resolve_selector(str(args.get("selector") or ""), self.config_manager.current)
        failover = self.failover_provider()
        if failover is None:
            return {"ok": False, "error": "网关尚未就绪"}
        started = time.time()
        audit_ctx = None
        if self.audit is not None:
            audit_ctx = self.audit.new_context(
                endpoint="agent_model_test", selector=selector, stream=False,
                msg_count=1, api_user="admin",
            )
        result = await asyncio.wait_for(
            failover.chat_completion_non_stream({
                "model": selector,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 16,
                "stream": False,
            }, audit_ctx),
            timeout=90,
        )
        content = ""
        if isinstance(result, dict):
            choices = result.get("choices") or []
            if choices:
                content = str((choices[0].get("message") or {}).get("content") or "")
        return {
            "ok": True,
            "selector": selector,
            "elapsed_ms": int((time.time() - started) * 1000),
            "content": content[:500],
        }

    # ---------- 内部 ----------

    def _missing_secrets(self, *values: Any) -> List[str]:
        """从 `api_key_secret` / `${secret:NAME}` 里找出尚未写入密钥库的名称"""
        names: List[str] = []
        for value in values:
            text = str(value or "")
            if not text:
                continue
            explicit = text.strip()
            match = re.match(r"^\$\{secret:([^}]+)\}$", explicit)
            name = match.group(1).strip() if match else explicit
            if not name or name in names:
                continue
            try:
                present = self.secret_store.get(name) is not None
            except Exception:  # noqa: BLE001 - 密钥库不可用时按缺失处理
                present = False
            if not present:
                names.append(name)
        return names

    def _resolve_headers(self, headers: Any) -> Dict[str, str]:
        if not isinstance(headers, dict):
            return {}
        resolved = {}
        for key, value in headers.items():
            resolved[str(key)] = str(self.secret_store.resolve_placeholders(str(value)))
        return resolved


def _tool(name: str, description: str, properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
                "additionalProperties": False,
            },
        },
    }


def _str(description: str) -> Dict[str, Any]:
    return {"type": "string", "description": description}


def _obj(description: str) -> Dict[str, Any]:
    return {"type": "object", "description": description}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _yaml_dump(data: Dict[str, Any]) -> str:
    import yaml

    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _atomic_write_dir(target: str, files: Dict[str, bytes]) -> None:
    """临时目录 + 整体替换，避免写出半个插件"""
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    temp = os.path.join(parent, f".{os.path.basename(target)}.tmp-{uuid.uuid4().hex[:8]}")
    os.makedirs(temp, exist_ok=True)
    try:
        for name, content in files.items():
            with open(os.path.join(temp, name), "wb") as handle:
                handle.write(content)
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.replace(temp, target)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise


async def _assert_probe_allowed(url: str, allow_private: bool = False) -> None:
    """默认禁止探测内网地址；需要时在 runtime.agent.probe_allow_private 打开"""
    if allow_private:
        return
    from urllib.parse import urlparse

    host = urlparse(url).hostname
    if not host:
        raise ValueError("URL 缺少主机名")
    if host in ("localhost", "localhost.localdomain"):
        raise ValueError("默认禁止探测本机地址")
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except OSError as exc:
        raise ValueError(f"无法解析主机: {host}: {exc}") from exc
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError(f"默认禁止探测内网地址: {host} -> {address}")

def _match_line_numbers(text: str, needle: str, limit: int = 5) -> List[int]:
    """返回 needle 出现位置的行号（1 基）"""
    numbers: List[int] = []
    start = 0
    while len(numbers) < limit:
        position = text.find(needle, start)
        if position < 0:
            break
        numbers.append(text.count("\n", 0, position) + 1)
        start = position + max(1, len(needle))
    return numbers


def _context_snippet(text: str, needle: str, around: int = 2) -> str:
    """替换位置附近带行号的片段"""
    if not needle:
        return ""
    position = text.find(needle)
    if position < 0:
        return ""
    first_line = text.count("\n", 0, position) + 1
    lines = text.splitlines()
    span = max(1, len(needle.splitlines()))
    start = max(1, first_line - around)
    end = min(len(lines), first_line + span + around - 1)
    return "\n".join(f"{index}: {lines[index - 1]}" for index in range(start, end + 1))


def _atomic_write_file(path: str, text: str) -> None:
    """同目录临时文件 + os.replace"""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(directory, f".{os.path.basename(path)}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
