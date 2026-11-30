"""透传路由文件存储

一条路由一个文件：`data/passthrough/<路由名>.yaml`。
和平台配置一样，管理台只给出脱敏视图，写盘前先备份、按版本号做乐观并发检查。
"""
import hashlib
import os
from dataclasses import dataclass
from io import StringIO
from typing import Any, Dict, List, Optional

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from openai_proxy.config_store.document import ConfigDocument, _passthrough_view
from openai_proxy.config_store.editor import apply_patch
from openai_proxy.config_store.service import ConfigConflict
from openai_proxy.config_store.writer import ConfigWriter

# 单条路由文件只接受路由级补丁
_ALLOWED_OPS = {
    "set_passthrough_field",
    "unset_passthrough_field",
}


@dataclass(frozen=True)
class PassthroughFileInfo:
    """一条透传路由文件"""

    name: str
    path: str


class PassthroughFileStore:
    """data/passthrough 下的单路由 yaml 读写"""

    def __init__(self, directory: str = "data/passthrough", backup_dir: str = "data/passthrough/.backup"):
        self.directory = directory
        self.backup_dir = backup_dir

    # ---------- 读取 ----------

    def list(self) -> Dict[str, Any]:
        items = [self._detail(info) for info in self._iter_files()]
        items.sort(key=lambda item: item["name"])
        return {"items": items}

    def detail(self, name: str) -> Dict[str, Any]:
        return self._detail(self._require(name))

    # ---------- 写入 ----------

    def plan(self, name: str, ops: List[Dict[str, Any]], version: Optional[str] = None) -> Dict[str, Any]:
        return self._apply(name, ops, version, write=False)

    def apply(
        self,
        name: str,
        ops: List[Dict[str, Any]],
        version: Optional[str] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        return self._apply(name, ops, version, write=True, note=note)

    def create(self, name: str, config: Dict[str, Any], note: str = "") -> Dict[str, Any]:
        """新增一条路由文件；已存在时拒绝，避免覆盖手写配置"""
        route_name = str(name or "").strip()
        if not route_name or not _valid_name(route_name):
            raise ValueError(f"路由名不合法: {route_name}")
        path = os.path.join(self.directory, f"{route_name}.yaml")
        if os.path.exists(path):
            raise FileExistsError(f"透传路由已存在: {route_name}")

        text = _dump(_normalize(config))
        summary = self._validate(route_name, text)
        if not summary["valid"]:
            return summary
        os.makedirs(self.directory, exist_ok=True)
        writer = ConfigWriter(path, os.path.join(self.backup_dir, route_name))
        written = writer.write_text(text, note or "管理台新增透传路由", expected_version="")
        summary.update({
            "name": route_name,
            "backup": written["backup"],
            "version_after": written["version_after"],
        })
        return summary

    def delete(self, name: str, note: str = "") -> Dict[str, Any]:
        """删除路由文件（先备份）"""
        info = self._require(name)
        os.makedirs(os.path.join(self.backup_dir, info.name), exist_ok=True)
        backup = os.path.join(
            self.backup_dir, info.name, f"{info.name}.{_now_tag()}.bak"
        )
        with open(info.path, "rb") as source, open(backup, "wb") as target:
            target.write(source.read())
        os.unlink(info.path)
        return {"name": info.name, "removed": True, "backup": backup, "note": note}

    # ---------- 内部 ----------

    def _iter_files(self):
        if not os.path.isdir(self.directory):
            return
        for filename in sorted(os.listdir(self.directory)):
            if filename.startswith(".") or not filename.endswith((".yaml", ".yml")):
                continue
            yield PassthroughFileInfo(
                name=os.path.splitext(filename)[0],
                path=os.path.join(self.directory, filename),
            )

    def _require(self, name: str) -> PassthroughFileInfo:
        target = str(name or "").strip()
        for info in self._iter_files():
            if info.name == target:
                return info
        raise FileNotFoundError(f"透传路由不存在: {target}")

    def _detail(self, info: PassthroughFileInfo) -> Dict[str, Any]:
        try:
            text = _read_text(info.path)
            document = ConfigDocument.from_text(info.path, text)
            data = document.raw if isinstance(document.raw, dict) else {}
        except Exception as exc:  # noqa: BLE001 - 单个坏文件不能拖垮列表
            return {
                "name": info.name,
                "path": _display_path(info.path),
                "version": "",
                "view": {"name": info.name, "invalid": True},
                "warnings": [{"level": "error", "path": "", "message": f"透传路由文件无法解析: {exc}"}],
            }
        view = _passthrough_view(info.name, data)
        return {
            "name": info.name,
            "path": _display_path(info.path),
            "version": document.version,
            "view": view,
            "warnings": [] if data else [{"level": "warning", "path": "", "message": "透传路由文件为空"}],
        }

    def _apply(
        self,
        name: str,
        ops: List[Dict[str, Any]],
        version: Optional[str],
        write: bool,
        note: str = "",
    ) -> Dict[str, Any]:
        if not ops:
            raise ValueError("没有任何要应用的改动")
        info = self._require(name)
        self._check_ops(name, ops)

        text = _read_text(info.path)
        before = _hash_text(text)
        if version and version != before:
            raise ConfigConflict(version, before)

        document = ConfigDocument.from_text(info.path, text)
        if not isinstance(document.raw, dict):
            raise ValueError(f"透传路由配置必须是对象: {info.path}")
        wrapped = ConfigDocument.from_text(
            info.path, _dump(CommentedMap({"passthrough": {info.name: document.raw}}))
        )
        result = apply_patch(wrapped, ops)
        summary = result.summary()
        after_config = _inner_route(result.document, info.name)
        after = _dump(after_config)
        summary["version_after"] = _hash_text(after)
        summary["diff"] = _unified_diff(text, after)
        summary["needs_restart"] = False
        if not summary["valid"] or not write:
            return summary

        writer = ConfigWriter(info.path, os.path.join(self.backup_dir, info.name))
        written = writer.write_text(after, note or "管理台编辑透传路由", expected_version=before)
        summary["backup"] = written["backup"]
        summary["version_after"] = written["version_after"]
        return summary

    def _validate(self, name: str, text: str) -> Dict[str, Any]:
        """复用整份文档的校验规则，但不写盘"""
        document = ConfigDocument.from_text(os.path.join(self.directory, f"{name}.yaml"), text)
        wrapped = ConfigDocument.from_text(
            document.path, _dump(CommentedMap({"passthrough": {name: document.raw}}))
        )
        errors = [issue.to_dict() for issue in wrapped.validate() if issue.level == "error"]
        warnings = [issue.to_dict() for issue in wrapped.validate() if issue.level == "warning"]
        return {
            "name": name,
            "valid": not errors,
            "errors": errors,
            "warnings": warnings,
            "version_after": _hash_text(text),
        }

    @staticmethod
    def _check_ops(name: str, ops: List[Dict[str, Any]]) -> None:
        for op in ops:
            kind = str(op.get("op") or "")
            if kind not in _ALLOWED_OPS:
                raise ValueError(f"透传路由文件不支持操作: {kind}")
            target = str(op.get("name") or "").strip()
            if target and target != name:
                raise ValueError(f"补丁目标路由不匹配: {target} != {name}")


# ---------- 小工具 ----------


def _inner_route(document: ConfigDocument, name: str) -> Dict[str, Any]:
    raw = document.raw
    route = raw.get("passthrough", {}).get(name) if isinstance(raw, dict) else None
    if not isinstance(route, dict):
        raise ValueError("补丁之后透传路由不是对象")
    return route


def _normalize(config: Dict[str, Any]) -> Dict[str, Any]:
    return {str(key): value for key, value in (config or {}).items() if value is not None}


def _valid_name(name: str) -> bool:
    from openai_proxy.config_store.schema import valid_name

    return valid_name(name)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _dump(data: Any) -> str:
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
    try:
        return os.path.relpath(path)
    except ValueError:
        return path


def _now_tag() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _unified_diff(before: str, after: str) -> List[str]:
    import difflib

    return list(difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile="当前透传路由",
        tofile="保存后",
        lineterm="",
        n=2,
    ))
