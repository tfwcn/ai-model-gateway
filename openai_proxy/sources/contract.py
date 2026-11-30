"""数据源预览契约

所有插件（内置、动态、市场）都用同一份结构返回 dry-run 结果，
管理台、Agent 和 CLI 不需要理解具体插件的内部对象。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class DataSourcePreview:
    """一次数据源预览的结果"""

    ok: bool
    kind: str = "api"
    models: List[Dict[str, Any]] = field(default_factory=list)
    sample: List[str] = field(default_factory=list)
    requests: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    duration_ms: int = 0

    @property
    def model_count(self) -> int:
        """去重后的模型数量，便于摘要展示"""
        return len({str(item.get("id") or "") for item in self.models if item.get("id")})

    def to_dict(self) -> Dict[str, Any]:
        """接口层使用的可序列化结构"""
        return {
            "ok": self.ok,
            "kind": self.kind,
            "model_count": self.model_count,
            "models": self.models,
            "sample": self.sample,
            "requests": self.requests,
            "warnings": self.warnings,
            "errors": self.errors,
            "duration_ms": self.duration_ms,
        }
