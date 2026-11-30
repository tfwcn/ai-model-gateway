"""Agent 运行设置与模型选择器解析

Agent 自身也走网关的故障转移：`agent.model` 支持别名、平台、
`platform|model` 与裸模型名，和 /v1/chat/completions 的语义保持一致。
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from openai_proxy.core.config_loader import ConfigSnapshot


@dataclass
class AgentSettings:
    """一份 Agent 设置"""

    enabled: bool = True
    model: str = "all"
    system_prompt: str = ""

    @classmethod
    def from_snapshot(cls, snapshot: ConfigSnapshot) -> "AgentSettings":
        section = snapshot.agent if isinstance(snapshot.agent, dict) else {}
        enabled = bool(section.get("enabled", True))
        model = str(section.get("model") or "").strip()
        model = model or default_selector(snapshot)
        # 不限制对话轮次与总时长：验证爬虫插件时耗时不可控，由用户手动停止
        return cls(
            enabled=enabled,
            model=model,
            system_prompt=str(section.get("system_prompt") or ""),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "model": self.model,
            "system_prompt": self.system_prompt,
        }


def default_selector(snapshot: ConfigSnapshot) -> str:
    """没有显式配置时的默认 Agent 模型"""
    if "agent" in snapshot.all_aliases:
        return "agent"
    bootstrap_models = snapshot.models.get("bootstrap") or []
    if bootstrap_models:
        return f"bootstrap|{bootstrap_models[0].model}"
    return "all"


def resolve_selector(selector: str, snapshot: ConfigSnapshot) -> str:
    """把裸模型名解析成平台限定选择器；别名/平台/组合选择器原样返回"""
    text = (selector or "").strip()
    if not text:
        return default_selector(snapshot)
    if text == "all" or text in snapshot.all_aliases or text in snapshot.models:
        return text
    if "|" in text:
        return text

    matches: List[tuple] = []
    for platform_name, models in snapshot.models.items():
        for model in models:
            if text in (model.model, model.name):
                matches.append((model.weight, platform_name, model.model))
    if not matches:
        return text
    matches.sort(key=lambda item: (-item[0], item[1]))
    _, platform_name, model_name = matches[0]
    return f"{platform_name}|{model_name}"


def available_selectors(snapshot: ConfigSnapshot, limit: int = 300) -> List[Dict[str, Any]]:
    """管理台下拉框使用的候选模型"""
    items: List[Dict[str, Any]] = [{
        "selector": "all",
        "label": "all（全部平台）",
        "kind": "all",
        "model_count": sum(len(models) for models in snapshot.models.values()),
    }]
    for alias_name, selectors in sorted(snapshot.all_aliases.items()):
        items.append({
            "selector": alias_name,
            "label": f"别名 · {alias_name}",
            "kind": "alias",
            "model_count": len(selectors),
        })
    for platform_name, models in sorted(snapshot.models.items()):
        for model in models:
            items.append({
                "selector": f"{platform_name}|{model.model}",
                "label": f"{platform_name} · {model.model}",
                "kind": "model",
                "weight": model.weight,
            })
            if len(items) >= limit:
                return items
    return items
