"""内置插件种子复制

启动时把 `plugin/<id>.py` + `<id>.yaml` 复制到 `data/plugins/builtin/<id>/`，
运行时以复制后的目录为准。这样所有插件都走同一套热加载与预览逻辑。

冲突策略（BUILTIN_PLUGIN_SEED）：
- versioned：缺失则复制；运行时未被修改则随种子升级；被修改则保留（默认）
- missing：只补缺失
- force：每次都覆盖（先备份）
- off：不复制，加载器回退种子目录
"""
import fcntl
import hashlib
import json
import logging
import os
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

import yaml

from openai_proxy.core.plugin_manifest import discover_seed_manifests
from openai_proxy.core.plugin_registry import PluginRegistry

logger = logging.getLogger(__name__)

SEED_META = ".seed.json"
DEFAULT_MODE = "versioned"
VALID_MODES = ("versioned", "missing", "force", "off")


@dataclass
class SeedResult:
    """一次启动复制的结果"""

    copied: List[str] = field(default_factory=list)
    updated: List[str] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, List[str]]:
        return {
            "copied": self.copied,
            "updated": self.updated,
            "kept": self.kept,
            "skipped": self.skipped,
            "errors": self.errors,
        }

    def summary(self) -> str:
        return (
            f"内置插件种子: 复制 {len(self.copied)}，升级 {len(self.updated)}，"
            f"保留 {len(self.kept)}，跳过 {len(self.skipped)}，失败 {len(self.errors)}"
        )


class BuiltinSeeder:
    """把种子插件复制到运行时目录"""

    def __init__(
        self,
        registry: Optional[PluginRegistry] = None,
        mode: Optional[str] = None,
        backup_dir: Optional[str] = None,
        max_backups: int = 5,
    ):
        self.registry = registry or PluginRegistry.from_env()
        self.mode = (mode or DEFAULT_MODE).strip().lower()
        if self.mode not in VALID_MODES:
            logger.warning(f"未知的 BUILTIN_PLUGIN_SEED={self.mode}，回退 versioned")
            self.mode = DEFAULT_MODE
        self.backup_dir = backup_dir or os.path.join(self.registry.runtime_dir, ".backup")
        self.max_backups = max(1, int(max_backups))

    @property
    def target_dir(self) -> str:
        return self.registry.builtin_dir

    def seed(self) -> SeedResult:
        """执行一次复制；单个插件失败不影响其它插件"""
        result = SeedResult()
        if self.mode == "off":
            result.skipped.append("all")
            logger.info("内置插件复制已关闭（BUILTIN_PLUGIN_SEED=off）")
            return result

        manifests = discover_seed_manifests(self.registry.seed_dir)
        if not manifests:
            logger.info(f"没有找到内置插件种子: {self.registry.seed_dir}")
            return result

        try:
            os.makedirs(self.target_dir, exist_ok=True)
        except OSError as exc:
            message = f"无法创建运行时插件目录 {self.target_dir}: {exc}"
            logger.error(message)
            result.errors.append(message)
            return result

        with self._lock():
            for manifest in manifests:
                try:
                    self._seed_one(manifest, result)
                except Exception as exc:  # noqa: BLE001 - 单个插件失败不阻塞启动
                    message = f"{manifest.id}: {type(exc).__name__}: {exc}"
                    logger.error(f"复制内置插件失败: {message}", exc_info=True)
                    result.errors.append(message)

        # 旧版本的插件缓存都在 data/ 根目录；启动时收进插件自己的 cache/
        self._migrate_legacy_caches(result)
        logger.info(result.summary())
        return result

    def _migrate_legacy_caches(self, result: SeedResult) -> None:
        """把 data/*_free_models.json 与共享能力缓存迁入插件目录"""
        data_dir = os.path.dirname(os.path.abspath(self.registry.runtime_dir))
        if not os.path.isdir(data_dir):
            return
        for name in sorted(os.listdir(data_dir)):
            if not name.endswith("_free_models.json"):
                continue
            plugin_id = name[: -len("_free_models.json")]
            source = os.path.join(data_dir, name)
            target_dir = os.path.join(self.target_dir, plugin_id, "cache")
            target = os.path.join(target_dir, "models.json")
            if not os.path.isfile(source) or os.path.exists(target):
                continue
            try:
                os.makedirs(target_dir, exist_ok=True)
                shutil.move(source, target)
                logger.info(f"插件缓存已迁移: {source} -> {target}")
            except OSError as exc:
                logger.warning(f"迁移插件缓存失败: {source}: {exc}")

        capability = os.path.join(data_dir, "tool_capability.json")
        if not os.path.isfile(capability):
            return
        copied = 0
        for plugin_id in sorted(os.listdir(self.target_dir)):
            plugin_dir = os.path.join(self.target_dir, plugin_id)
            if not os.path.isdir(plugin_dir):
                continue
            target_dir = os.path.join(plugin_dir, "cache")
            target = os.path.join(target_dir, "tool_capability.json")
            if os.path.exists(target):
                continue
            try:
                os.makedirs(target_dir, exist_ok=True)
                shutil.copy2(capability, target)
                copied += 1
            except OSError as exc:
                logger.warning(f"迁移能力缓存失败: {target}: {exc}")
        if copied:
            try:
                os.remove(capability)
                logger.info(f"共享能力缓存已分发到 {copied} 个插件目录")
            except OSError as exc:
                logger.warning(f"删除旧能力缓存失败: {exc}")

    # ---------- 单个插件 ----------

    def _seed_one(self, manifest, result: SeedResult) -> None:
        seed_file = os.path.join(self.registry.seed_dir, f"{manifest.id}.py")
        if not os.path.isfile(seed_file):
            result.errors.append(f"{manifest.id}: 种子文件不存在")
            return

        seed_files = self._seed_files(seed_file, manifest)
        seed_hash = _hash_files(seed_files)
        target = os.path.join(self.target_dir, manifest.id)

        if not os.path.isdir(target):
            self._write_runtime(target, seed_files, manifest, seed_hash)
            result.copied.append(manifest.id)
            return

        meta = self._read_meta(target)
        if seed_hash == meta.get("seed_hash"):
            result.skipped.append(manifest.id)
            return

        if self.mode == "missing":
            result.skipped.append(manifest.id)
            return

        runtime_hash = _hash_files(self._runtime_files(target))
        modified = bool(meta.get("runtime_hash")) and runtime_hash != meta.get("runtime_hash")
        if self.mode != "force" and modified:
            warning = (
                f"{manifest.id}: 种子版本 {manifest.version or 'unknown'} 有更新，"
                "但运行时文件已被修改，保留当前版本"
            )
            logger.warning(warning)
            result.kept.append(manifest.id)
            return

        self._backup(target, manifest.id)
        self._write_runtime(target, seed_files, manifest, seed_hash)
        result.updated.append(manifest.id)

    def _seed_files(self, seed_file: str, manifest) -> Dict[str, bytes]:
        """运行时目录里的文件：plugin.py + plugin.yaml"""
        with open(seed_file, "rb") as handle:
            code = handle.read()
        manifest_data = manifest.raw or {
            "id": manifest.id,
            "version": manifest.version,
            "plugin_api": manifest.plugin_api,
            "kind": manifest.kind,
            "entry": "plugin.py",
            "class": manifest.class_name,
            "requires_api_key": manifest.requires_api_key,
            "requires_base_url": manifest.requires_base_url,
        }
        manifest_data = {**manifest_data, "id": manifest.id, "entry": "plugin.py"}
        text = yaml.safe_dump(manifest_data, allow_unicode=True, sort_keys=False)
        return {"plugin.py": code, "plugin.yaml": text.encode("utf-8")}

    def _write_runtime(self, target: str, files: Dict[str, bytes], manifest, seed_hash: str) -> None:
        """先写临时目录，再整体替换；失败不破坏旧目录"""
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        temp = os.path.join(parent, f".{os.path.basename(target)}.tmp-{uuid.uuid4().hex[:8]}")
        os.makedirs(temp, exist_ok=True)
        try:
            # platform.yaml 是用户私有平台配置，种子升级时必须原样保留
            preserved_platform = None
            platform_path = os.path.join(target, "platform.yaml")
            if os.path.isfile(platform_path):
                with open(platform_path, "rb") as handle:
                    preserved_platform = handle.read()

            for name, content in files.items():
                with open(os.path.join(temp, name), "wb") as handle:
                    handle.write(content)
            if preserved_platform is not None and "platform.yaml" not in files:
                with open(os.path.join(temp, "platform.yaml"), "wb") as handle:
                    handle.write(preserved_platform)
            runtime_hash = _hash_files(self._runtime_files(temp))
            meta = {
                "id": manifest.id,
                "seed_version": manifest.version,
                "seed_hash": seed_hash,
                "runtime_hash": runtime_hash,
                "copied_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": self.registry.seed_dir,
            }
            with open(os.path.join(temp, SEED_META), "w", encoding="utf-8") as handle:
                json.dump(meta, handle, ensure_ascii=False, indent=2)

            if os.path.isdir(target):
                # 调用方已经备份过；这里直接替换
                shutil.rmtree(target)
            os.replace(temp, target)
        except BaseException:
            shutil.rmtree(temp, ignore_errors=True)
            raise

    # ---------- 备份与元数据 ----------

    def _backup(self, target: str, plugin_id: str) -> None:
        try:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            destination = os.path.join(self.backup_dir, plugin_id, stamp)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            shutil.copytree(target, destination)
            self._prune_backups(plugin_id)
            logger.info(f"内置插件已备份: {destination}")
        except OSError as exc:
            logger.warning(f"备份内置插件失败（继续升级）: {plugin_id}: {exc}")

    def _prune_backups(self, plugin_id: str) -> None:
        directory = os.path.join(self.backup_dir, plugin_id)
        if not os.path.isdir(directory):
            return
        items = sorted(os.listdir(directory))
        for name in items[:-self.max_backups]:
            shutil.rmtree(os.path.join(directory, name), ignore_errors=True)

    @staticmethod
    def _read_meta(target: str) -> Dict[str, object]:
        path = os.path.join(target, SEED_META)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _runtime_files(target: str) -> Dict[str, bytes]:
        files: Dict[str, bytes] = {}
        for name in ("plugin.py", "plugin.yaml"):
            path = os.path.join(target, name)
            if os.path.isfile(path):
                with open(path, "rb") as handle:
                    files[name] = handle.read()
        return files

    # ---------- 锁 ----------

    def _lock(self):
        """跨进程锁：多副本共享 data 时串行复制"""
        from contextlib import contextmanager

        @contextmanager
        def locked():
            lock_path = os.path.join(self.registry.runtime_dir, ".seed.lock")
            os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
            handle = open(lock_path, "a+", encoding="utf-8")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                finally:
                    handle.close()

        return locked()


def _hash_files(files: Dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[name])
        digest.update(b"\0")
    return digest.hexdigest()
