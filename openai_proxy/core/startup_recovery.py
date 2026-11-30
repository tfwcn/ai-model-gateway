"""启动时的配置恢复

只做一件事：当前配置加载失败时，先把坏掉的文件备份下来，再回退到最近一份
能正常解析的备份。回退本身也会失败时，把用户刚写的内容原样放回去，保持现场。

这里刻意只管「配置能不能用」，不负责代码回滚；代码问题由重启前自检拦截。
"""
import glob
import logging
import os
import shutil
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import yaml

logger = logging.getLogger(__name__)


def _now_tag() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class StartupRecovery:
    """坏配置备份 + 最近可用备份回退"""

    def __init__(self, config_file: str, backup_dir: str):
        self.config_file = os.path.abspath(config_file)
        self.backup_dir = os.path.abspath(backup_dir)
        # 最近一次「坏文件备份」的路径，回退失败时用于还原现场
        self.original_backup = ""

    # ---------- 对外 ----------

    def backup_current(self) -> str:
        """回退前先备份当前（坏）配置，返回备份路径"""
        os.makedirs(self.backup_dir, exist_ok=True)
        base = os.path.basename(self.config_file)
        target = os.path.join(self.backup_dir, f"{base}.{_now_tag()}.broken.bak")
        counter = 1
        while os.path.exists(target):
            target = os.path.join(self.backup_dir, f"{base}.{_now_tag()}-{counter}.broken.bak")
            counter += 1
        shutil.copy2(self.config_file, target)
        self.original_backup = target
        return target

    def candidates(self) -> List[str]:
        """按修改时间从新到旧列出可用备份（排除坏文件备份）"""
        base = os.path.basename(self.config_file)
        pattern = os.path.join(self.backup_dir, f"{base}.*.bak")
        items = [path for path in glob.glob(pattern) if not path.endswith(".broken.bak")]
        items.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        return items

    def recover(self) -> Optional[Dict[str, Any]]:
        """备份当前文件后回退到最近一份可解析的备份"""
        if not os.path.isfile(self.config_file):
            return None
        original = self.backup_current()
        for candidate in self.candidates():
            if not self._parsable(candidate):
                continue
            if self._same_content(candidate, self.config_file):
                continue
            try:
                self._atomic_write(candidate)
            except OSError as exc:  # noqa: BLE001 - 写不进去就继续找更旧的
                logger.warning(f"回退到 {candidate} 失败: {exc}")
                continue
            logger.warning(
                f"配置加载失败，已回退到备份: {candidate}；原文件已备份到: {original}"
            )
            return {
                "backup": original,
                "restored_from": candidate,
                "restored_at": _now_tag(),
            }
        logger.error("没有找到可用的配置备份，保持原文件不动")
        return None

    def restore_original(self) -> bool:
        """回退后的配置仍然不可用时，把用户原来的文件放回去"""
        if not self.original_backup or not os.path.isfile(self.original_backup):
            return False
        try:
            shutil.copy2(self.original_backup, self.config_file)
        except OSError as exc:  # noqa: BLE001 - 还原失败只能提示
            logger.error(f"还原原始配置失败: {exc}")
            return False
        logger.warning(f"回退后的配置仍不可用，已还原原始文件: {self.config_file}")
        return True

    # ---------- 内部 ----------

    @staticmethod
    def _parsable(path: str) -> bool:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle)
        except Exception:  # noqa: BLE001 - 坏备份直接跳过
            return False
        return isinstance(data, dict)

    @staticmethod
    def _same_content(left: str, right: str) -> bool:
        try:
            with open(left, "rb") as a, open(right, "rb") as b:
                return a.read() == b.read()
        except OSError:
            return False

    def _atomic_write(self, source: str) -> None:
        directory = os.path.dirname(self.config_file) or "."
        descriptor, temp_path = tempfile.mkstemp(dir=directory, prefix=".recover-", suffix=".yaml")
        try:
            with os.fdopen(descriptor, "wb") as target, open(source, "rb") as handle:
                shutil.copyfileobj(handle, target)
            os.replace(temp_path, self.config_file)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
