"""别名选择时跳过停用平台"""
import pytest

from openai_proxy.core.error_envelope import GatewayFailoverError
from openai_proxy.model.failover import ModelFailoverManager
from openai_proxy.models import ModelConfig

_REQUEST = {"messages": [{"role": "user", "content": "hi"}]}


def _model(name: str, model: str, enabled: bool = True) -> ModelConfig:
    return ModelConfig(
        name=name,
        api_key="EXAMPLE_PLATFORM_API_KEY",
        base_url="https://api.example.com/v1",
        model=model,
        timeout=10,
        retry_count=1,
        enabled=enabled,
    )


def _manager() -> ModelFailoverManager:
    return ModelFailoverManager(
        {
            "stopped": [_model("stopped|model-a", "model-a", enabled=False)],
            "enabled": [_model("enabled|model-b", "model-b")],
        },
        all_aliases={"alias-a": ["stopped|model-a", "enabled|model-b"]},
    )


@pytest.mark.unit
def test_别名解析跳过停用平台():
    manager = _manager()

    platforms = manager._collect_alias_models("alias-a")

    assert set(platforms) == {"enabled"}
    assert [item.name for item in platforms["enabled"]] == ["enabled|model-b"]


@pytest.mark.unit
async def test_别名只含停用平台时返回无可用模型():
    manager = _manager()
    manager.all_aliases = {"alias-b": ["stopped|model-a"]}

    with pytest.raises(GatewayFailoverError) as exc:
        await manager.chat_completion_non_stream({"model": "alias-b", **_REQUEST})

    assert exc.value.envelope.http_status == 503
    assert exc.value.envelope.primary.category == "no_available_model"


@pytest.mark.unit
async def test_直接指定停用平台模型时返回无可用模型():
    manager = _manager()

    with pytest.raises(GatewayFailoverError) as exc:
        await manager.chat_completion_non_stream({"model": "stopped|model-a", **_REQUEST})

    assert exc.value.envelope.http_status == 503
    assert exc.value.envelope.primary.category == "no_available_model"