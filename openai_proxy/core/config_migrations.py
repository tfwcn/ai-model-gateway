"""配置结构迁移

启动时把旧配置升级到当前结构。设计原则：
- 只改能确定语义的字段（例如已知内置插件的 `plugin.<id>` → `builtin.<id>`）
- 保留注释与格式，写盘前备份，版本冲突时放弃本次迁移
- 迁移结果记录在独立的 state 文件里，重复启动不会重复执行
"""
import fcntl
import hashlib
import json
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import yaml
from ruamel.yaml.comments import CommentedMap

from openai_proxy.config_store import schema
from openai_proxy.config_store.document import ConfigDocument
from openai_proxy.config_store.writer import ConfigWriteError, ConfigWriter
from openai_proxy.core.config_version import (
    CURRENT_CONFIG_VERSION,
    is_newer,
    normalize_version,
    version_tuple,
)
from openai_proxy.core.passthrough_migration import PassthroughMigration
from openai_proxy.core.plugin_registry import PluginRegistry

logger = logging.getLogger(__name__)

MIGRATION_STATE_FILE = "data/config_migrations.json"


@dataclass
class MigrationResult:
    """一次启动迁移的结果"""

    ok: bool = True
    from_version: str = "1.0.0"
    to_version: str = "1.0.0"
    applied: List[str] = field(default_factory=list)
    changes: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    dry_run: bool = False
    backup: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "applied": self.applied,
            "changes": self.changes,
            "warnings": self.warnings,
            "errors": self.errors,
            "dry_run": self.dry_run,
            "backup": self.backup,
        }

    def summary(self) -> str:
        if not self.changes and not self.errors:
            return "配置结构无需迁移"
        return (
            f"配置迁移: {self.from_version} → {self.to_version}，"
            f"变更 {len(self.changes)} 项，告警 {len(self.warnings)}，错误 {len(self.errors)}"
        )


class ConfigMigrationManager:
    """按版本顺序执行配置迁移"""

    def __init__(
        self,
        config_file: str = "models.yaml",
        registry: Optional[PluginRegistry] = None,
        state_file: str = MIGRATION_STATE_FILE,
        backup_dir: str = "data/config_backups",
        enabled: bool = True,
        dry_run: bool = False,
        pluginize_enabled: bool = True,
        passthrough_dir: str = "data/passthrough",
    ):
        self.config_file = config_file
        self.registry = registry or PluginRegistry.from_env()
        self.state_file = state_file
        self.writer = ConfigWriter(config_file, backup_dir)
        self.enabled = enabled
        self.dry_run = dry_run
        self.pluginize_enabled = pluginize_enabled
        self.passthrough_migration = PassthroughMigration(directory=passthrough_dir)

    @classmethod
    def from_env(cls, config_file: str = "models.yaml", registry: Optional[PluginRegistry] = None):
        """兼容旧调用：实际从 models.yaml 的 runtime 段读取"""
        from openai_proxy.runtime_settings import RuntimeSettings

        settings = RuntimeSettings.from_file(config_file)
        return cls(
            config_file=config_file,
            registry=registry,
            state_file=settings.get("migrations.state_file"),
            backup_dir=settings.get("backup_dir"),
            enabled=settings.get("migrations.enabled"),
            dry_run=settings.get("migrations.dry_run"),
            pluginize_enabled=settings.get("migrations.pluginize_enabled"),
            passthrough_dir=settings.get("passthrough_dir"),
        )

    def migrate(self) -> MigrationResult:
        """执行迁移；任何异常都转成结果，不阻塞服务启动"""
        result = MigrationResult(dry_run=self.dry_run)
        if not self.enabled:
            result.warnings.append("配置迁移已关闭（CONFIG_MIGRATION_ENABLED=false）")
            return result
        if not os.path.isfile(self.config_file):
            result.warnings.append(f"配置文件不存在，跳过迁移: {self.config_file}")
            return result

        try:
            with self._lock():
                return self._migrate_locked(result)
        except ConfigWriteError as exc:
            result.ok = False
            result.errors.append(f"迁移写入失败: {exc}")
            logger.error(result.errors[-1])
            return result
        except Exception as exc:  # noqa: BLE001 - 迁移失败不能阻塞启动
            result.ok = False
            result.errors.append(f"{type(exc).__name__}: {exc}")
            logger.error(f"配置迁移失败: {exc}", exc_info=True)
            return result

    def _migrate_locked(self, result: MigrationResult) -> MigrationResult:
        document = ConfigDocument.load(self.config_file)
        raw_version = document.raw.get("config_version", "1.0.0") if isinstance(document.raw, dict) else "1.0.0"
        from_version = normalize_version(raw_version)
        result.from_version = from_version
        result.to_version = from_version

        if is_newer(from_version):
            result.ok = False
            result.errors.append(
                f"配置版本 {from_version} 高于当前网关支持的 {CURRENT_CONFIG_VERSION}，"
                "请升级网关后再启动"
            )
            return result

        if version_tuple(from_version) < version_tuple(CURRENT_CONFIG_VERSION):
            self._migrate_plugin_namespace(document, result)
            self._set_config_version(document, CURRENT_CONFIG_VERSION, result)
            result.to_version = CURRENT_CONFIG_VERSION
        elif isinstance(document.raw, dict) and str(
            document.raw.get("config_version")
        ).strip() != CURRENT_CONFIG_VERSION:
            # 非 3 段写法统一写成当前版本
            self._set_config_version(document, CURRENT_CONFIG_VERSION, result)
            result.to_version = CURRENT_CONFIG_VERSION

        if self.pluginize_enabled:
            self._pluginize_platforms(document, result)
        self._compact_plugin_registrations(document, result)

        # 透传路由：把 models.yaml 的旧段拆到 data/passthrough/<路由名>.yaml
        passthrough_result = self.passthrough_migration.migrate(document, dry_run=self.dry_run)
        result.changes.extend(passthrough_result.changes)
        result.warnings.extend(passthrough_result.warnings)

        if not result.changes:
            logger.info(result.summary())
            return result

        if self.dry_run:
            result.applied = ["dry-run"]
            logger.info(f"{result.summary()}（dry-run，不写盘）")
            return result

        written = self.writer.write_text(
            document.dump(),
            note=f"启动迁移 {from_version} → {result.to_version}",
            expected_version=document.version,
        )
        result.backup = str(written.get("backup") or "")
        result.applied = [change_id for change_id in self._change_ids(result)]
        self._record_state(result)
        logger.warning(result.summary())
        return result

    # ---------- 迁移步骤 ----------

    def _migrate_plugin_namespace(self, document: ConfigDocument, result: MigrationResult) -> None:
        """plugin.<id> → builtin.<id>，只处理已知的内置插件"""
        known = set(self.registry.known_builtin_ids())
        for platform_name, config in document.platforms.items():
            if not isinstance(config, dict):
                continue
            plugin = config.get("plugin")
            if not isinstance(plugin, dict):
                continue
            code = str(plugin.get("code") or "").strip()
            if not code.startswith("plugin."):
                continue
            plugin_id = code.split(".", 1)[1]
            if plugin_id not in known:
                result.warnings.append(
                    f"{platform_name}: 插件 {code} 不是已知内置插件，保留原写法"
                )
                continue
            plugin["code"] = f"builtin.{plugin_id}"
            result.changes.append({
                "id": "m001_plugin_namespace",
                "platform": platform_name,
                "before": code,
                "after": plugin["code"],
            })

        # 新的 plugins 注册段同样使用 plugin.code，需要一起规范化
        registrations = document.raw.get("plugins") if isinstance(document.raw, dict) else None
        if isinstance(registrations, dict):
            for platform_name, value in list(registrations.items()):
                if platform_name == "auto":
                    continue
                if isinstance(value, str):
                    code = value.strip()
                    target = registrations
                elif isinstance(value, dict):
                    code = str(value.get("code") or "").strip()
                    target = value
                else:
                    continue
                if not code.startswith("plugin."):
                    continue
                plugin_id = code.split(".", 1)[1]
                if plugin_id not in known:
                    result.warnings.append(
                        f"plugins.{platform_name}: 插件 {code} 不是已知内置插件，保留原写法"
                    )
                    continue
                new_code = f"builtin.{plugin_id}"
                if isinstance(value, str):
                    registrations[platform_name] = new_code
                else:
                    target["code"] = new_code
                result.changes.append({
                    "id": "m001_plugin_namespace",
                    "platform": f"plugins.{platform_name}",
                    "before": code,
                    "after": new_code,
                })
        elif isinstance(registrations, list):
            for index, value in enumerate(list(registrations)):
                code = str(value or "").strip()
                if not code.startswith("plugin."):
                    continue
                plugin_id = code.split(".", 1)[1]
                if plugin_id not in known:
                    result.warnings.append(
                        f"plugins[{index}]: 插件 {code} 不是已知内置插件，保留原写法"
                    )
                    continue
                new_code = f"builtin.{plugin_id}"
                registrations[index] = new_code
                result.changes.append({
                    "id": "m001_plugin_namespace",
                    "platform": f"plugins[{index}]",
                    "before": code,
                    "after": new_code,
                })

    def _pluginize_platforms(self, document: ConfigDocument, result: MigrationResult) -> None:
        """把平台配置迁入插件目录，models.yaml 只保留 plugins 注册"""
        if not isinstance(document.raw, dict):
            return
        platforms = document.platforms
        if not platforms:
            return

        registrations = document.raw.get("plugins")
        if isinstance(registrations, list):
            converted = CommentedMap()
            for item in registrations:
                code = str(item or "").strip()
                if code:
                    converted[code.split(".", 1)[-1]] = CommentedMap({"code": code})
            registrations = converted
        elif not isinstance(registrations, dict):
            registrations = CommentedMap()

        keys = [key for key in schema.PLATFORM_FIELDS if key != "plugin"]
        for platform_name, config in list(platforms.items()):
            if not isinstance(config, dict):
                continue
            plugin_config = config.get("plugin") if isinstance(config.get("plugin"), dict) else None
            code = str((plugin_config or {}).get("code") or "").strip()
            if code.startswith("plugin."):
                code = f"builtin.{code.split('.', 1)[1]}"
            kind = "api"
            if code:
                descriptor = self.registry.resolve(code)
                if descriptor is None or not descriptor.directory:
                    result.warnings.append(
                        f"{platform_name}: 插件 {code} 没有运行时目录，跳过平台配置迁移"
                    )
                    continue
                target_dir = descriptor.directory
                target_code = code
                kind = descriptor.manifest.kind
            else:
                target_dir = os.path.join(self.registry.config_dir, platform_name)
                target_code = f"config.{platform_name}"
                kind = "static"

            section: Dict[str, Any] = {
                key: _plain(config[key]) for key in keys if key in config
            }
            section["name"] = platform_name
            if plugin_config and plugin_config.get("cache_timeout") is not None:
                section["cache_timeout"] = _plain(plugin_config["cache_timeout"])
            if plugin_config and isinstance(plugin_config.get("args"), dict) and plugin_config["args"]:
                section["args"] = _plain(plugin_config["args"])

            if self.dry_run:
                result.changes.append({
                    "id": "m003_pluginize_platforms",
                    "platform": platform_name,
                    "before": "platform block",
                    "after": target_code,
                })
                continue

            # 旧版首启平台允许没有 apiKey；迁入插件目录时把这一能力写进 manifest
            allow_no_key = bool(config.get("bootstrap")) and not section.get("apiKey")
            try:
                self._write_platform_files(
                    platform_name,
                    target_dir,
                    section,
                    static=not code,
                    kind=kind,
                    requires_api_key=not allow_no_key,
                )
            except Exception as exc:  # noqa: BLE001 - 单个平台失败保留原配置
                result.warnings.append(
                    f"{platform_name}: 写入插件目录失败，保留原平台配置: {exc}"
                )
                continue

            document.raw["plugins"] = registrations
            registrations[platform_name] = CommentedMap({"code": target_code})
            del document.raw[platform_name]
            result.changes.append({
                "id": "m003_pluginize_platforms",
                "platform": platform_name,
                "before": "platform block",
                "after": target_code,
            })

    def _compact_plugin_registrations(self, document: ConfigDocument, result: MigrationResult) -> None:
        """把逐个平台注册压缩成 plugins: auto

        只有「平台名与 manifest.platform.name 一致、且没有额外覆盖」时才压缩；
        有 enabled/weight 等覆盖时保留成 auto + 显式覆盖条目。
        """
        if not isinstance(document.raw, dict):
            return
        registrations = document.raw.get("plugins")
        if registrations is None or (isinstance(registrations, str) and registrations == "auto"):
            return
        if not isinstance(registrations, dict):
            return
        if registrations.get("auto") is True:
            return

        entries: Dict[str, tuple] = {}
        for platform_name, value in registrations.items():
            if platform_name == "auto":
                continue
            if isinstance(value, str):
                code = value.strip()
                overrides: Dict[str, Any] = {}
            elif isinstance(value, dict):
                code = str(value.get("code") or "").strip()
                overrides = {k: v for k, v in value.items() if k != "code"}
            else:
                return
            descriptor = self.registry.resolve(code)
            if descriptor is None or not descriptor.manifest.platform:
                return
            manifest_name = str(descriptor.manifest.platform.get("name") or descriptor.plugin_id)
            if manifest_name != platform_name:
                return
            entries[platform_name] = (code, overrides)

        if not entries:
            return
        if not any(overrides for _, overrides in entries.values()):
            document.raw["plugins"] = "auto"
        else:
            compacted = CommentedMap()
            compacted["auto"] = True
            for platform_name, (code, overrides) in entries.items():
                entry = CommentedMap({"code": code})
                for key, value in overrides.items():
                    entry[key] = _plain(value)
                compacted[platform_name] = entry
            document.raw["plugins"] = compacted
        result.changes.append({
            "id": "m004_auto_plugins",
            "platform": "plugins",
            "before": "explicit registrations",
            "after": "auto",
        })

    def _write_platform_files(
        self,
        platform_name: str,
        target_dir: str,
        section: Dict[str, Any],
        static: bool,
        kind: str,
        requires_api_key: bool = True,
    ) -> None:
        """写 platform.yaml；静态平台额外补一个最小 plugin.yaml"""
        os.makedirs(target_dir, exist_ok=True)
        self._backup_plugin_files(platform_name, target_dir)
        if static:
            manifest_path = os.path.join(target_dir, "plugin.yaml")
            if not os.path.isfile(manifest_path):
                _atomic_write_text(manifest_path, yaml.safe_dump({
                    "id": platform_name,
                    "name": platform_name,
                    "version": "1.0.0",
                    "plugin_api": 1,
                    "kind": kind or "static",
                    "entry": "",
                    "class": "",
                    "requires_api_key": requires_api_key,
                    "requires_base_url": True,
                }, allow_unicode=True, sort_keys=False))
        _atomic_write_text(
            os.path.join(target_dir, "platform.yaml"),
            yaml.safe_dump(section, allow_unicode=True, sort_keys=False),
        )

    def _backup_plugin_files(self, platform_name: str, target_dir: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = os.path.join(
            self.registry.runtime_dir, ".backup", "pluginize", platform_name, stamp
        )
        existing = [
            os.path.join(target_dir, "plugin.yaml"),
            os.path.join(target_dir, "platform.yaml"),
        ]
        if not any(os.path.isfile(path) for path in existing):
            return
        os.makedirs(destination, exist_ok=True)
        for path in existing:
            if os.path.isfile(path):
                with open(path, "rb") as source, open(
                    os.path.join(destination, os.path.basename(path)), "wb"
                ) as target:
                    target.write(source.read())

    @staticmethod
    def _set_config_version(document: ConfigDocument, version: str, result: MigrationResult) -> None:
        """写入 config_version；已有相同 3 段版本时跳过"""
        if not isinstance(document.raw, dict):
            return
        before = document.raw.get("config_version")
        if isinstance(before, str) and before.strip() == version:
            return
        document.raw["config_version"] = version
        result.changes.append({
            "id": "m002_config_version",
            "before": before,
            "after": version,
        })

    # ---------- 状态 ----------

    @staticmethod
    def _change_ids(result: MigrationResult) -> List[str]:
        return sorted({str(change.get("id")) for change in result.changes if change.get("id")})

    def _record_state(self, result: MigrationResult) -> None:
        state = self._read_state()
        applied = list(state.get("applied") or [])
        existing = {item.get("id") for item in applied if isinstance(item, dict)}
        for migration_id in result.applied:
            if migration_id and migration_id not in existing:
                applied.append({
                    "id": migration_id,
                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "backup": result.backup,
                })
        state.update({
            "schema_version": result.to_version,
            "applied": applied,
            "last_config_hash": _file_hash(self.config_file),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        _atomic_json(self.state_file, state)

    def _read_state(self) -> Dict[str, Any]:
        try:
            with open(self.state_file, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    # ---------- 锁 ----------

    @contextmanager
    def _lock(self):
        lock_path = f"{self.state_file}.lock"
        os.makedirs(os.path.dirname(os.path.abspath(lock_path)) or ".", exist_ok=True)
        handle = open(lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()


def _atomic_json(path: str, data: Dict[str, Any]) -> None:
    """状态文件原子写"""
    import tempfile

    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, prefix=".migrations.", delete=False
    )
    try:
        with handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        if os.path.exists(handle.name):
            os.unlink(handle.name)
        raise


def _file_hash(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ""


def _atomic_write_text(path: str, text: str) -> None:
    """同目录临时文件 + os.replace"""
    import tempfile

    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, prefix=".pluginize.", delete=False
    )
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        if os.path.exists(handle.name):
            os.unlink(handle.name)
        raise


def _plain(value: Any) -> Any:
    """ruamel 容器转普通 Python 对象，交给 yaml.safe_dump"""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, bool) or isinstance(value, (int, float)) or value is None:
        return value
    return str(value)
