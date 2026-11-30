"""透传路由迁移

旧版把透传路由写在 `models.yaml` 顶层 `passthrough:` 段里；新版推荐一条路由一个
文件，管理台也按文件独立读写。这里在启动迁移时把旧段拆成
`data/passthrough/<路由名>.yaml`，然后从 `models.yaml` 删除已迁出的路由。

设计原则：
- 只迁出能安全写成文件的配置；写文件失败或文件名非法时保留原段；
- 目标文件已存在时不覆盖，避免盖掉管理台后来维护的版本；
- dry-run 只报告，不写文件、不修改文档。
"""
import os
from dataclasses import dataclass, field
from io import StringIO
from typing import Any, Dict, List

from openai_proxy.config_store.document import ConfigDocument, new_yaml
from openai_proxy.config_store.schema import valid_name

MIGRATION_ID = "m005_passthrough_files"
ROUTE_FILE_HEADER = "# 透传路由：文件名就是路由名，管理台按路由独立保存\n"


@dataclass
class PassthroughMigrationResult:
    """一次透传路由迁移的结果"""

    moved: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    changes: List[Dict[str, Any]] = field(default_factory=list)


class PassthroughMigration:
    """把 models.yaml 的 passthrough 段拆成单路由文件"""

    def __init__(self, directory: str = "data/passthrough"):
        self.directory = directory

    def migrate(self, document: ConfigDocument, dry_run: bool = False) -> PassthroughMigrationResult:
        """执行迁移；单个路由失败不影响其它路由"""
        result = PassthroughMigrationResult()
        if not isinstance(document.raw, dict):
            return result

        section = document.raw.get("passthrough")
        if not isinstance(section, dict) or not section:
            return result

        if not dry_run:
            try:
                os.makedirs(self.directory, exist_ok=True)
            except OSError as exc:
                result.warnings.append(f"无法创建透传路由目录 {self.directory}: {exc}")
                return result

        for name in list(section.keys()):
            route_name = str(name or "").strip()
            config = section.get(name)
            if not valid_name(route_name) or not isinstance(config, dict):
                result.warnings.append(f"跳过无法迁移的透传路由: {route_name or repr(name)}")
                continue

            target = os.path.join(self.directory, f"{route_name}.yaml")
            if os.path.exists(target):
                # 文件优先于 models.yaml；保留原段，交给用户决定是否清理
                result.skipped.append(route_name)
                result.warnings.append(
                    f"透传路由文件已存在，保留 models.yaml 原段: {target}"
                )
                continue

            if dry_run:
                result.changes.append(self._change(route_name, target))
                continue

            try:
                self._write_route(target, config)
            except OSError as exc:
                result.warnings.append(f"写入透传路由失败，保留原段: {target}: {exc}")
                continue

            del section[name]
            result.moved.append(route_name)
            result.changes.append(self._change(route_name, target))

        if not dry_run and not section:
            # 所有路由都已迁出，去掉空段，避免管理台继续显示旧配置
            del document.raw["passthrough"]
        return result

    def _write_route(self, path: str, config: Dict[str, Any]) -> None:
        """把单条路由写成独立 yaml，保留原配置里的注释"""
        text = self._strip_trailing_comments(self._dump(config))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def _dump(config: Dict[str, Any]) -> str:
        handler = new_yaml()
        buffer = StringIO()
        handler.dump(config, buffer)
        return ROUTE_FILE_HEADER + buffer.getvalue()

    @staticmethod
    def _strip_trailing_comments(text: str) -> str:
        """去掉拆分时被带到路由末尾的孤立注释块"""
        lines = text.rstrip("\n").splitlines()
        while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith("#")):
            lines.pop()
        return "\n".join(lines) + "\n"

    @staticmethod
    def _change(name: str, target: str) -> Dict[str, Any]:
        return {
            "id": MIGRATION_ID,
            "platform": f"passthrough.{name}",
            "before": "models.yaml passthrough block",
            "after": target,
        }
