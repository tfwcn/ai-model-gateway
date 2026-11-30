"""Agent Skill 注册表

Skill 是「按需展开的说明书」：系统提示只注入目录，Agent 需要时再调用
skill.load 读取正文，避免每轮对话都塞进大量上下文。
"""
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import yaml

logger = logging.getLogger(__name__)


@dataclass
class Skill:
    """一个 Skill 的元数据与正文"""

    name: str
    description: str = ""
    when_to_use: str = ""
    allowed_tools: List[str] = field(default_factory=list)
    body: str = ""
    path: str = ""

    def catalog_item(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "when_to_use": self.when_to_use,
            "allowed_tools": self.allowed_tools,
        }


class SkillRegistry:
    """从 `skills/<name>/SKILL.md` 加载 Skill"""

    def __init__(self, root: Optional[str] = None):
        self.root = root or "skills"
        self._skills: Dict[str, Skill] = {}
        self._snapshot = ""
        self.reload()

    def reload(self) -> int:
        """重新扫描目录；单个 Skill 坏了不影响其它"""
        skills: Dict[str, Skill] = {}
        if not os.path.isdir(self.root):
            logger.info(f"Skill 目录不存在: {self.root}")
            self._skills = skills
            return 0

        for name in sorted(os.listdir(self.root)):
            path = os.path.join(self.root, name, "SKILL.md")
            if not os.path.isfile(path):
                continue
            skill = self._load_one(name, path)
            if skill is not None:
                skills[skill.name] = skill
        self._skills = skills
        self._snapshot = self._dir_snapshot()
        logger.info(f"已加载 {len(skills)} 个 Skill: {sorted(skills)}")
        return len(skills)

    def _dir_snapshot(self) -> str:
        """Skill 文件的轻量指纹；目录变化后下一次访问自动重载"""
        if not os.path.isdir(self.root):
            return ""
        parts = []
        for name in sorted(os.listdir(self.root)):
            path = os.path.join(self.root, name, "SKILL.md")
            if not os.path.isfile(path):
                continue
            try:
                stat = os.stat(path)
            except OSError:
                continue
            parts.append(f"{name}:{stat.st_size}:{stat.st_mtime_ns}")
        return "|".join(parts)

    def reload_if_changed(self) -> bool:
        """文件有变化时自动重载，避免界面上再放一个「重载 Skills」按钮"""
        snapshot = self._dir_snapshot()
        if snapshot == self._snapshot:
            return False
        self.reload()
        return True

    def catalog(self) -> List[Dict[str, Any]]:
        self.reload_if_changed()
        return [skill.catalog_item() for skill in self._skills.values()]

    def load(self, name: str) -> Optional[Skill]:
        self.reload_if_changed()
        return self._skills.get(str(name or "").strip())

    def names(self) -> List[str]:
        self.reload_if_changed()
        return sorted(self._skills)

    @staticmethod
    def _load_one(directory_name: str, path: str) -> Optional[Skill]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            logger.error(f"读取 Skill 失败: {path}: {exc}")
            return None

        meta: Dict[str, Any] = {}
        body = text
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                try:
                    loaded = yaml.safe_load(parts[1]) or {}
                    meta = loaded if isinstance(loaded, dict) else {}
                except Exception as exc:  # noqa: BLE001 - frontmatter 坏了只影响这个 Skill
                    logger.warning(f"解析 Skill frontmatter 失败: {path}: {exc}")
                body = parts[2].strip()

        name = str(meta.get("name") or directory_name)
        tools = meta.get("allowed_tools") or []
        return Skill(
            name=name,
            description=str(meta.get("description") or ""),
            when_to_use=str(meta.get("when_to_use") or ""),
            allowed_tools=[str(item) for item in tools] if isinstance(tools, list) else [],
            body=body,
            path=path,
        )
