"""热更新看门狗

职责：
- 监控 data/plugins 下的代码、manifest、platform 配置与插件版本
- 监控根目录 VERSION 文件
- 补丁版本变化 / 插件版本变化：触发热重载
- 阶段版本（major.minor）变化：只记录“需要重启”，绝不自行重启服务
"""
import asyncio
import logging
import os
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

_WATCH_SUFFIXES = (".py", ".yaml", ".yml")
_VERSION_RE = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)\s*$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_version(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read().strip()
        return text if _VERSION_RE.match(text) else ""
    except OSError:
        return ""


def _stage(version: str) -> Tuple[int, int]:
    match = _VERSION_RE.match(version or "")
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


@dataclass
class WatchEvent:
    """一次看门狗事件"""

    at: str
    reason: str
    requires_restart: bool = False
    ok: bool = True
    message: str = ""
    # 新配置已登记排队（有活跃连接），还没真正应用
    pending: bool = False
    # 应用失败时服务层已回退到上一份快照，这里只做标记
    rolled_back: bool = False
    plugin_versions: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "at": self.at,
            "reason": self.reason,
            "requires_restart": self.requires_restart,
            "ok": self.ok,
            "pending": self.pending,
            "rolled_back": self.rolled_back,
            "message": self.message,
            "plugin_versions": self.plugin_versions,
        }


class HotReloadWatchdog:
    """版本与文件变化的热更新看门狗"""

    def __init__(
        self,
        root: str,
        on_reload: Callable[[], Awaitable[Any]],
        version_file: str = "VERSION",
        interval: float = 2.0,
        debounce: float = 1.0,
    ):
        self.root = root
        self.on_reload = on_reload
        self.version_file = version_file
        self.interval = max(0.2, float(interval))
        self.debounce = max(0.0, float(debounce))
        self._task: Optional[asyncio.Task] = None
        self._fingerprint = ""
        self._versions: Dict[str, str] = {}
        self._core_version = ""
        self._last_check = ""
        self._last_reload = ""
        self._reload_count = 0
        self._events: Deque[WatchEvent] = deque(maxlen=20)
        self.requires_restart = False

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._task is not None:
            return
        self._fingerprint, self._versions = self._scan()
        self._core_version = _read_version(self.version_file)
        self._last_check = _now()
        self._task = asyncio.create_task(self._loop())
        logger.info(f"热更新看门狗已启动: plugins={self.root}, version={self._core_version or 'unknown'}")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 关闭阶段不抛
            pass
        self._task = None

    async def reload_now(self, reason: str = "manual") -> Dict[str, Any]:
        """手动触发热重载"""
        return await self._do_reload(reason, requires_restart=False)

    # ---------- 状态 ----------

    def status(self) -> Dict[str, Any]:
        return {
            "running": self._task is not None,
            "root": self.root,
            "version_file": self.version_file,
            "core_version": self._core_version,
            "plugin_versions": dict(self._versions),
            "plugin_count": len(self._versions),
            "requires_restart": self.requires_restart,
            "last_check": self._last_check,
            "last_reload": self._last_reload,
            "reload_count": self._reload_count,
            "events": [event.to_dict() for event in reversed(self._events)],
        }

    # ---------- 轮询 ----------

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.interval)
                await self._check_once()
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001 - 看门狗失败不能影响转发
                logger.warning(f"看门狗检查失败: {exc}")

    async def _check_once(self) -> None:
        self._last_check = _now()
        fingerprint, versions = self._scan()
        core_version = _read_version(self.version_file)
        if fingerprint == self._fingerprint and versions == self._versions and core_version == self._core_version:
            return

        if self.debounce:
            await asyncio.sleep(self.debounce)
        fingerprint_after, versions_after = self._scan()
        core_after = _read_version(self.version_file)
        if (fingerprint_after, versions_after, core_after) != (fingerprint, versions, core_version):
            return

        changed_plugins = {
            key: value for key, value in versions_after.items()
            if self._versions.get(key) != value
        }
        core_changed = bool(core_after and core_after != self._core_version)
        files_changed = fingerprint_after != self._fingerprint
        requires_restart = core_changed and _stage(core_after) != _stage(self._core_version)
        if core_changed and not requires_restart:
            logger.warning(f"检测到补丁版本变化: {self._core_version} → {core_after}，触发热重载")

        self._fingerprint = fingerprint_after
        self._versions = versions_after
        self._core_version = core_after or self._core_version
        self._last_check = _now()

        if requires_restart:
            self.requires_restart = True
            self._events.append(WatchEvent(
                at=_now(),
                reason="core_version",
                requires_restart=True,
                ok=False,
                message=f"阶段版本变化 {self._core_version} → {core_after}，需要重启服务",
                plugin_versions=changed_plugins,
            ))
            logger.warning("阶段版本发生变化，需要用户自行重启服务；看门狗不会自行重启")
            return

        if core_changed or changed_plugins or files_changed:
            reason = "core_version" if core_changed else (
                "plugin_version" if changed_plugins else "plugin_files"
            )
            await self._do_reload(reason, requires_restart=False, changed_plugins=changed_plugins)

    async def _do_reload(
        self,
        reason: str,
        requires_restart: bool,
        changed_plugins: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        try:
            result = await self.on_reload()
            payload = result if isinstance(result, dict) else {}
            # 有活跃连接时服务层只登记排队，这不算失败，也不是回退
            pending = bool(payload.get("pending"))
            # reloaded=False 且不是排队：应用新快照失败，服务层已保留/回退旧配置
            rolled_back = not pending and payload.get("reloaded") is False
            ok = not rolled_back
            if pending:
                message = str(payload.get("message") or "新配置已排队，等待当前连接结束")
                logger.info(f"看门狗热重载已排队: {reason}")
            elif rolled_back:
                message = str(payload.get("message") or "热重载失败，已保留上一份配置")
                logger.error(f"看门狗热重载失败，已回退到上一份配置: {reason}: {message}")
            else:
                message = str(payload.get("message") or "热重载完成")
                self._reload_count += 1
                self._last_reload = _now()
                logger.info(f"看门狗热重载完成: {reason}")

            event = WatchEvent(
                at=_now(),
                reason=reason,
                requires_restart=requires_restart,
                ok=ok,
                pending=pending,
                rolled_back=rolled_back,
                message=message,
                plugin_versions=changed_plugins or {},
            )
            self._events.append(event)
            return event.to_dict()
        except Exception as exc:  # noqa: BLE001 - 失败保留旧配置
            event = WatchEvent(
                at=_now(),
                reason=reason,
                requires_restart=requires_restart,
                ok=False,
                rolled_back=True,
                message=f"{type(exc).__name__}: {exc}",
                plugin_versions=changed_plugins or {},
            )
            self._events.append(event)
            logger.error(f"看门狗热重载失败，已回退到上一份配置: {exc}", exc_info=True)
            return event.to_dict()

    # ---------- 扫描 ----------

    def _scan(self) -> Tuple[str, Dict[str, str]]:
        if not os.path.isdir(self.root):
            return "", {}
        parts: List[str] = []
        versions: Dict[str, str] = {}
        for directory, subdirs, files in os.walk(self.root):
            subdirs[:] = sorted(name for name in subdirs if not name.startswith("."))
            for name in sorted(files):
                if name.startswith(".") or not name.endswith(_WATCH_SUFFIXES):
                    continue
                path = os.path.join(directory, name)
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                relative = os.path.relpath(path, self.root)
                parts.append(f"{relative}:{stat.st_size}:{stat.st_mtime_ns}")
                if name in ("plugin.yaml", "plugin.yml"):
                    version = self._manifest_version(path)
                    if version:
                        versions[os.path.dirname(relative) or "."] = version
        return "|".join(parts), versions

    @staticmethod
    def _manifest_version(path: str) -> str:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
            if isinstance(data, dict):
                value = data.get("version")
                if isinstance(value, str) and _VERSION_RE.match(value.strip()):
                    return value.strip()
        except Exception:  # noqa: BLE001 - manifest 坏了只影响版本展示
            pass
        return ""