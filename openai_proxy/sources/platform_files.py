"""平台配置文件存储

平台配置已经内聚到插件目录的 `platform.yaml`，页面不再需要注册插件。
这个模块只负责：找到文件、给出脱敏视图、把前端补丁写回去。
"""
import hashlib
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
from typing import Any, Dict, List, Optional

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from openai_proxy.config_store import schema
from openai_proxy.config_store.document import ConfigDocument, platform_view
from openai_proxy.config_store.editor import apply_patch
from openai_proxy.config_store.service import ConfigConflict
from openai_proxy.config_store.writer import ConfigWriter


@dataclass(frozen=True)
class PlatformFileInfo:
    """一个平台配置文件"""

    name: str
    code: str
    source: str
    path: str
    directory: str


# 单个平台文件只接受平台级与模型级补丁
PLATFORM_FILE_OPS = frozenset({
    "set_platform_field",
    "unset_platform_field",
    "set_platform_plugin",
    "unset_platform_plugin",
    "add_model",
    "remove_model",
    "set_model_field",
    "unset_model_field",
})


class PlatformFileStore:
    """插件目录里的 platform.yaml 读写"""

    def __init__(self, registry, backup_dir: str = "data/plugins/.backup/platform_config"):
        self.registry = registry
        self.backup_dir = backup_dir

    # ---------- 读取 ----------

    def list(self) -> Dict[str, Any]:
        """列出所有带 platform.yaml 的插件目录"""
        items = []
        seen = set()
        for info in self._iter_files():
            if info.name in seen:
                continue
            seen.add(info.name)
            items.append(self._detail(info))
        items.sort(key=lambda item: item["name"])
        return {"items": items}

    def detail(self, platform: str) -> Dict[str, Any]:
        """读取单个平台配置"""
        return self._detail(self._require(platform))

    # ---------- 写入 ----------

    def plan(self, platform: str, ops: List[Dict[str, Any]], version: Optional[str] = None) -> Dict[str, Any]:
        """预演补丁：只返回差异，不写盘"""
        return self._apply(platform, ops, version, write=False)

    def apply(
        self,
        platform: str,
        ops: List[Dict[str, Any]],
        version: Optional[str] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """应用补丁并原子写回 platform.yaml（写前自动备份）"""
        return self._apply(platform, ops, version, write=True, note=note)

    def delete(self, platform: str, note: str = "") -> Dict[str, Any]:
        """删除平台的 platform.yaml（先备份），保留插件代码文件"""
        info = self._require(platform)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = os.path.join(self.backup_dir, info.name, stamp)
        os.makedirs(destination, exist_ok=True)
        backup = os.path.join(destination, "platform.yaml")
        shutil.copy2(info.path, backup)
        os.unlink(info.path)
        return {"name": info.name, "removed": True, "backup": backup, "note": note}

    # ---------- 内部：定位 ----------

    def _iter_files(self):
        """遍历可用插件 code，只挑出真的有 platform.yaml 的目录"""
        for code in self.registry.iter_available_codes():
            descriptor = self.registry.resolve(code)
            if descriptor is None or not descriptor.directory:
                continue
            path = os.path.join(descriptor.directory, "platform.yaml")
            if not os.path.isfile(path):
                continue
            name = self._platform_name(path, descriptor)
            if not name:
                continue
            yield PlatformFileInfo(
                name=name,
                code=code,
                source=descriptor.source,
                path=path,
                directory=descriptor.directory,
            )

    def _require(self, platform: str) -> PlatformFileInfo:
        target = str(platform or "").strip()
        for info in self._iter_files():
            if info.name == target:
                return info
        raise FileNotFoundError(f"平台配置不存在: {target}")

    @staticmethod
    def _platform_name(path: str, descriptor) -> str:
        """平台名优先取 platform.yaml 里的 name，其次 manifest，最后目录 id"""
        try:
            text = _read_text(path)
            document = ConfigDocument.from_text(path, text)
            data = document.raw if isinstance(document.raw, dict) else {}
        except Exception:  # noqa: BLE001 - 坏文件也要能在列表里报出来
            data = {}
        name = str(data.get("name") or "").strip()
        if name:
            return name
        bundled = descriptor.manifest.platform or {}
        if isinstance(bundled, dict):
            name = str(bundled.get("name") or "").strip()
            if name:
                return name
        return descriptor.plugin_id

    # ---------- 内部：视图 ----------

    def _detail(self, info: PlatformFileInfo) -> Dict[str, Any]:
        """脱敏后的配置视图，形状与 /admin/config/document 的平台条目一致"""
        try:
            text = _read_text(info.path)
            document = ConfigDocument.from_text(info.path, text)
        except Exception as exc:  # noqa: BLE001 - 单个坏文件不能拖垮整个列表
            return self._broken_detail(info, exc)
        data = dict(document.raw) if isinstance(document.raw, dict) else {}
        name = str(data.get("name") or info.name)
        config = {key: value for key, value in data.items() if key != "name"}
        view = platform_view(name, config)
        # 插件来源放在视图里，前端能直接展示「这个平台由哪个插件提供」
        descriptor = self.registry.resolve(info.code)
        manifest = descriptor.manifest if descriptor is not None else None
        view["plugin"] = view.get("plugin") or {
            "code": info.code,
            "version": getattr(manifest, "version", "") or "",
            "requires_api_key": getattr(manifest, "requires_api_key", True),
            "requires_base_url": getattr(manifest, "requires_base_url", True),
            "cache_timeout": None,
            "scraper": False,
            "args": {},
        }
        return {
            "name": name,
            "code": info.code,
            "source": info.source,
            "path": _display_path(info.path),
            "directory": _display_path(info.directory),
            "version": document.version,
            "modified_at": _mtime_iso(info.path),
            "view": view,
            "editable": {
                "platform_fields": sorted(
                    field for field in schema.PLATFORM_FIELDS
                    if field not in ("models", "plugin")
                ),
                "model_fields": sorted(schema.MODEL_FIELDS),
            },
            "warnings": [] if data else [{"level": "warning", "path": "", "message": "platform.yaml 为空或不是对象"}],
        }

    def _broken_detail(self, info: PlatformFileInfo, exc: Exception) -> Dict[str, Any]:
        """无法解析的文件也返回一个占位视图，页面能提示去修而不是整页报错"""
        return {
            "name": info.name,
            "code": info.code,
            "source": info.source,
            "path": _display_path(info.path),
            "directory": _display_path(info.directory),
            "version": "",
            "modified_at": _mtime_iso(info.path),
            "view": {"name": info.name, "invalid": True},
            "editable": {"platform_fields": [], "model_fields": []},
            "warnings": [{"level": "error", "path": "", "message": f"platform.yaml 无法解析: {exc}"}],
        }

    # ---------- 内部：写盘 ----------

    def _apply(
        self,
        platform: str,
        ops: List[Dict[str, Any]],
        version: Optional[str],
        write: bool,
        note: str = "",
    ) -> Dict[str, Any]:
        if not ops:
            raise ValueError("没有任何要应用的改动")
        self._check_ops(platform, ops)
        info = self._require(platform)
        text = _read_text(info.path)
        before = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if version and version != before:
            raise ConfigConflict(version, before)

        document = ConfigDocument.from_text(info.path, text)
        if not isinstance(document.raw, dict):
            raise ValueError(f"平台配置必须是对象: {info.path}")

        wrapped = self._wrap(info.name, document)
        result = apply_patch(wrapped, ops)
        summary = result.summary()
        # name 是平台文件的保留字段，不在可编辑白名单里；它带来的「未知字段」提示不算问题
        summary["warnings"] = [
            warning for warning in summary.get("warnings", [])
            if not _is_name_warning(warning)
        ]
        if not self._requires_api_key(info):
            # 最小 plugin.yaml 声明了不需要密钥：校验器不知道这条上下文，去掉误报
            summary["errors"] = [
                error for error in summary.get("errors", [])
                if not _is_api_key_error(error)
            ]
            summary["warnings"] = [
                warning for warning in summary["warnings"]
                if not _is_api_key_error(warning)
            ]
            summary["valid"] = not summary["errors"]
        after = self._render(info.name, result.document)
        summary["version_after"] = hashlib.sha256(after.encode("utf-8")).hexdigest()
        summary["diff"] = _unified_diff(text, after)
        summary["needs_restart"] = False

        if not summary["valid"] or not write:
            return summary

        # 每个平台独立备份目录：同名文件不会互相覆盖，排查时也能直接按平台找
        writer = ConfigWriter(info.path, os.path.join(self.backup_dir, info.name))
        written = writer.write_text(after, note or "管理台编辑平台配置", expected_version=before)
        summary["backup"] = written["backup"]
        summary["version_after"] = written["version_after"]
        return summary

    def _requires_api_key(self, info: PlatformFileInfo) -> bool:
        descriptor = self.registry.resolve(info.code)
        if descriptor is None:
            return True
        return bool(descriptor.manifest.requires_api_key)

    @staticmethod
    def _check_ops(platform: str, ops: List[Dict[str, Any]]) -> None:
        """平台文件只允许操作自己，避免误改 models.yaml 的顶层结构"""
        for op in ops:
            name = str(op.get("op") or "")
            if name not in PLATFORM_FILE_OPS:
                raise ValueError(f"平台配置文件不支持操作: {name}")
            target = str(op.get("platform") or "").strip()
            if target and target != platform:
                raise ValueError(f"补丁目标平台不匹配: {target} != {platform}")

    @staticmethod
    def _wrap(name: str, document: ConfigDocument) -> ConfigDocument:
        """把单个平台包成 {平台名: 配置}，复用现有的补丁与校验逻辑

        保留 name 字段的原始位置，避免每次保存都把 name 从末尾挪到开头、产生无意义 diff。
        """
        wrapper = CommentedMap({name: document.raw})
        return ConfigDocument.from_text(document.path, _dump(wrapper))

    @staticmethod
    def _render(name: str, document: ConfigDocument) -> str:
        """从包装文档里取出平台内容，保留原有字段顺序与注释"""
        raw = document.raw
        config = raw.get(name) if isinstance(raw, dict) else None
        if not isinstance(config, dict):
            raise ValueError("补丁之后平台配置不是对象")
        return _dump(config)


# ---------- 小工具 ----------


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _dump(data: Any) -> str:
    """平台文件沿用现有写法：列表项不额外缩进，避免每次保存都刷新整段 diff"""
    handler = YAML(typ="rt")
    handler.preserve_quotes = True
    handler.width = 4096
    handler.map_indent = 2
    handler.block_seq_indent = 0
    handler.sequence_indent = 2
    buffer = StringIO()
    handler.dump(data, buffer)
    return buffer.getvalue()


def _display_path(path: str) -> str:
    """仓库内路径用相对路径展示，越界路径保持原样"""
    try:
        return os.path.relpath(path)
    except ValueError:
        return path


def _mtime_iso(path: str) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat(timespec="seconds")


def _is_api_key_error(issue: Dict[str, Any]) -> bool:
    """配置型平台可以在 plugin.yaml 里声明不需要 apiKey"""
    path = str(issue.get("path") or "")
    message = str(issue.get("message") or "")
    return path.endswith(".apiKey") and "缺少 apiKey" in message


def _is_name_warning(warning: Dict[str, Any]) -> bool:
    """platform.yaml 的 name 是保留字段，忽略校验器对它的未知字段提示"""
    path = str(warning.get("path") or "")
    message = str(warning.get("message") or "")
    return path.endswith(".name") and "未知字段 name" in message


def _unified_diff(before: str, after: str) -> List[str]:
    import difflib

    return list(difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile="当前平台配置",
        tofile="保存后",
        lineterm="",
        n=2,
    ))
