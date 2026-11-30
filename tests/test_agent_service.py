"""Agent 对话循环与确认动作测试"""
import asyncio
import json

import pytest

from openai_proxy.agent.service import AgentService
from openai_proxy.core.api_errors import ApiError
from openai_proxy.core.config_loader import ConfigSnapshot
from openai_proxy.core.plugin_manager import PluginManager
from openai_proxy.core.plugin_registry import PluginRegistry
from openai_proxy.secrets.store import SecretStore


class FakeConfigManager:
    def __init__(self, plugin_manager):
        self.plugin_manager = plugin_manager
        self.current = ConfigSnapshot(
            all_aliases={"agent": ["bootstrap|model-a"]},
            platform_configs={},
            agent={},
            version="v1",
        )


class FakeConfigService:
    def __init__(self):
        self.calls = []

    def write(self, ops, version=None, note="", reload=True):
        self.calls.append({"ops": ops, "version": version, "note": note, "reload": reload})
        return {"reloaded": True, "needs_restart": False, "changes": ops}

    def rollback(self, name, reload=True):
        return {"rolled_back_to": name, "reloaded": reload}


class FakeSourceService:
    def list_sources(self):
        return {"items": [{"platform": "bootstrap", "model_count": 1}]}

    async def validate(self, payload):
        return {"ok": True}

    async def preview(self, payload):
        return {"ok": True, "preview": {"model_count": 1}}

    def platform_file(self, platform):
        # 默认没有平台文件，平台动作回退 models.yaml
        raise FileNotFoundError(platform)

    def apply_platform_file(self, platform, ops, version=None, note=""):
        return {"valid": True, "changes": ops}

    def delete_platform_file(self, platform, note=""):
        return {"removed": True, "name": platform}

    async def reload(self, platform):
        return {"reloaded": True}


class FakePlatformSourceService(FakeSourceService):
    """带平台文件的假数据源服务"""

    def __init__(self):
        self.writes = []
        self.deletes = []
        self.reloads = []

    def platform_file(self, platform):
        if platform != "demo":
            raise FileNotFoundError(platform)
        return {"version": "pv1"}

    def apply_platform_file(self, platform, ops, version=None, note=""):
        self.writes.append({"platform": platform, "ops": ops, "version": version})
        return {"valid": True, "changes": ops}

    def delete_platform_file(self, platform, note=""):
        self.deletes.append(platform)
        return {"removed": True, "name": platform}

    async def reload(self, platform):
        self.reloads.append(platform)
        return {"reloaded": True}


class FakeFailover:
    def __init__(self, responses):
        self.responses = list(responses)

    async def chat_completion_non_stream(self, request, audit_ctx=None):
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "agent.db"))
    monkeypatch.setenv("API_KEYS_ENCRYPTION_KEY", "example-secret")
    registry = PluginRegistry(
        seed_dir=str(tmp_path / "plugin"),
        runtime_dir=str(tmp_path / "data" / "plugins"),
    )
    plugin_manager = PluginManager(registry=registry)
    config_manager = FakeConfigManager(plugin_manager)
    responses = [
        {"choices": [{"message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call-1",
                "type": "function",
                "function": {"name": "sources_list", "arguments": "{}"},
            }],
        }}]},
        {"choices": [{"message": {"role": "assistant", "content": "完成"}}]},
    ]
    failover = FakeFailover(responses)
    from openai_proxy.passthrough.files import PassthroughFileStore

    passthrough_dir = tmp_path / "data" / "passthrough"
    passthrough_dir.mkdir(parents=True)
    (passthrough_dir / "example-service.yaml").write_text(
        "upstream: https://api.example.com/v1\n", encoding="utf-8"
    )
    passthrough_store = PassthroughFileStore(
        directory=str(passthrough_dir), backup_dir=str(tmp_path / "backups")
    )
    agent = AgentService(
        config_manager=config_manager,
        config_service_provider=lambda: FakeConfigService(),
        source_service_provider=lambda: FakeSourceService(),
        secret_store=SecretStore(db_path=str(tmp_path / "secrets.db")),
        failover_provider=lambda: failover,
        passthrough_store_provider=lambda: passthrough_store,
    )
    yield agent, failover
    agent.store.close()


@pytest.mark.unit
async def test_对话循环包含工具事件(service):
    agent, _ = service
    events = []
    async for event in agent.chat_stream(None, "看看现在有哪些数据源"):
        events.append(event)

    types = [event["type"] for event in events]
    assert "session" in types
    assert "tool_start" in types
    assert "tool_result" in types
    assert "delta" in types
    assert types[-1] == "done"
    assert any(event.get("text") == "完成" for event in events if event["type"] == "delta")


@pytest.mark.unit
async def test_批准动作会写配置(service):
    agent, _ = service
    action = agent.pending.create(
        kind="activate_source",
        summary="激活",
        payload={
            "config_version": "v1",
            "ops": [{"op": "set_platform_field", "platform": "bootstrap", "field": "weight", "value": 2}],
        },
    )

    result = await agent.approve_pending(action.id)

    assert result["ok"] is True
    assert result["write"]["reloaded"] is True
    assert agent.pending.get(action.id) is None


@pytest.mark.unit
async def test_批准停用平台时写平台文件(service):
    agent, _ = service
    fake = FakePlatformSourceService()
    agent.source_service_provider = lambda: fake
    action = agent.pending.create(
        kind="disable_source",
        summary="停用平台 demo",
        payload={
            "platform": "demo",
            "config_version": "v1",
            "ops": [{
                "op": "set_platform_field",
                "platform": "demo",
                "field": "enabled",
                "value": False,
            }],
        },
    )

    result = await agent.approve_pending(action.id)

    assert result["write"]["valid"] is True
    assert fake.writes == [{
        "platform": "demo",
        "ops": [{
            "op": "set_platform_field",
            "platform": "demo",
            "field": "enabled",
            "value": False,
        }],
        "version": "pv1",
    }]
    assert fake.reloads == ["demo"]
    assert agent.pending.get(action.id) is None


@pytest.mark.unit
async def test_批准删除平台时删除平台文件(service):
    agent, _ = service
    fake = FakePlatformSourceService()
    agent.source_service_provider = lambda: fake
    action = agent.pending.create(
        kind="remove_source",
        summary="删除平台 demo",
        payload={
            "platform": "demo",
            "config_version": "v1",
            "ops": [{"op": "remove_platform", "platform": "demo"}],
        },
    )

    result = await agent.approve_pending(action.id)

    assert result["write"]["removed"] is True
    assert fake.deletes == ["demo"]
    assert fake.reloads == ["demo"]
    assert agent.pending.get(action.id) is None


@pytest.mark.unit
async def test_平台文件缺失时停用动作不回退_models_yaml(service):
    agent, _ = service
    action = agent.pending.create(
        kind="disable_source",
        summary="停用平台 missing",
        payload={
            "platform": "missing",
            "config_version": "v1",
            "ops": [{
                "op": "set_platform_field",
                "platform": "missing",
                "field": "enabled",
                "value": False,
            }],
        },
    )

    with pytest.raises(ApiError) as exc:
        await agent.approve_pending(action.id)

    assert exc.value.status_code == 404
    assert exc.value.code == "platform_not_found"
    # 动作保留，修正后还能重试
    assert agent.pending.get(action.id) is not None


@pytest.mark.unit
async def test_平台文件缺失时删除动作不回退_models_yaml(service):
    agent, _ = service
    action = agent.pending.create(
        kind="remove_source",
        summary="删除平台 missing",
        payload={
            "platform": "missing",
            "config_version": "v1",
            "ops": [{"op": "remove_platform", "platform": "missing"}],
        },
    )

    with pytest.raises(ApiError) as exc:
        await agent.approve_pending(action.id)

    assert exc.value.status_code == 404
    assert exc.value.code == "platform_not_found"
    assert agent.pending.get(action.id) is not None


@pytest.mark.unit
async def test_拒绝动作会移除(service):
    agent, _ = service
    action = agent.pending.create(kind="alias_set", summary="别名", payload={"ops": []})
    result = agent.reject_pending(action.id)
    assert result["status"] == "rejected"
    assert agent.pending.get(action.id) is None

@pytest.mark.unit
async def test_对话可以通过_toolbox_调用工具(service):
    agent, failover = service
    failover.responses = [
        {"choices": [{"message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call-toolbox",
                "type": "function",
                "function": {
                    "name": "toolbox",
                    "arguments": '{"action":"call","name":"sources/list","args":{}}',
                },
            }],
        }}]},
        {"choices": [{"message": {"role": "assistant", "content": "完成"}}]},
    ]

    events = []
    async for event in agent.chat_stream(None, "用 toolbox 看看数据源"):
        events.append(event)

    assert any(event.get("type") == "tool_start" and event.get("name") == "toolbox" for event in events)
    result = next(event for event in events if event.get("type") == "tool_result")
    assert result["output"]["ok"] is True


@pytest.mark.unit
async def test_模型超时会写入可读的错误消息(service):
    agent, failover = service
    failover.responses = [asyncio.TimeoutError()]

    events = []
    async for event in agent.chat_stream(None, "请详细解释一个很长的问题"):
        events.append(event)

    assert events[-1]["type"] == "error"
    assert "超时" in events[-1]["message"]
    session_id = next(event["session"]["id"] for event in events if event["type"] == "session")
    messages = agent.store.messages(session_id)
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert messages[-1]["name"] == "__agent_error__"
    assert "超时" in messages[-1]["content"]
    # 错误提示只给界面看，不再作为模型上下文
    assert [item["role"] for item in agent._llm_history(messages)] == ["user"]


@pytest.mark.unit
async def test_对话轮次不设上限(service):
    """验证爬虫插件时可能有很多轮工具调用，Agent 不应在第 12 轮停下"""
    agent, failover = service
    rounds = [
        {"choices": [{"message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": f"call-{index}",
                "type": "function",
                "function": {"name": "sources_list", "arguments": json.dumps({"i": index})},
            }],
        }}]}
        for index in range(15)
    ]
    failover.responses = rounds + [
        {"choices": [{"message": {"role": "assistant", "content": "完成"}}]}
    ]

    events = []
    async for event in agent.chat_stream(None, "多轮验证一个爬虫插件"):
        events.append(event)

    assert events[-1]["type"] == "done"
    assert not any("最大工具步数" in str(event.get("message", "")) for event in events)
    assert sum(1 for event in events if event["type"] == "tool_start") == 15


def _same_call(call_id: str, name: str, args: dict) -> dict:
    return {"choices": [{"message": {
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }],
    }}]}


@pytest.mark.unit
async def test_非连续的同参数工具调用不会被拦截(service):
    """调试时可能反复读取同一状态，只要中间插入了别的调用就不算循环"""
    agent, failover = service
    failover.responses = [
        _same_call("a1", "sources_list", {}),
        _same_call("b1", "sources_list", {"detail": True}),
        _same_call("a2", "sources_list", {}),
        _same_call("b2", "sources_list", {"detail": True}),
        _same_call("a3", "sources_list", {}),
        {"choices": [{"message": {"role": "assistant", "content": "完成"}}]},
    ]

    events = []
    async for event in agent.chat_stream(None, "反复检查数据源状态"):
        events.append(event)

    outputs = [event for event in events if event["type"] == "tool_result"]
    assert len(outputs) == 5
    assert not any("连续多次以相同参数" in str(item.get("output")) for item in outputs)


@pytest.mark.unit
async def test_连续同参数工具调用第三次被拦截(service):
    agent, failover = service
    failover.responses = [
        _same_call("c1", "sources_list", {}),
        _same_call("c2", "sources_list", {}),
        _same_call("c3", "sources_list", {}),
        {"choices": [{"message": {"role": "assistant", "content": "完成"}}]},
    ]

    events = []
    async for event in agent.chat_stream(None, "原地打转"):
        events.append(event)

    outputs = [event for event in events if event["type"] == "tool_result"]
    assert len(outputs) == 3
    assert "连续多次以相同参数" not in str(outputs[0].get("output"))
    assert "连续多次以相同参数" not in str(outputs[1].get("output"))
    assert "连续多次以相同参数" in str(outputs[2].get("output"))



@pytest.mark.unit
async def test_批准透传路由动作会写文件(service):
    agent, _ = service
    detail = agent.passthrough_store_provider().detail("example-service")
    action = agent.pending.create(
        kind="passthrough_apply",
        summary="修改透传",
        payload={
            "name": "example-service",
            "ops": [{"op": "set_passthrough_field", "name": "example-service", "field": "description", "value": "已确认"}],
            "version": detail["version"],
        },
    )

    result = await agent.approve_pending(action.id)

    assert result["write"]["valid"] is True
    assert agent.passthrough_store_provider().detail("example-service")["view"]["description"] == "已确认"


@pytest.mark.unit
async def test_批准回滚动作(service):
    agent, _ = service
    action = agent.pending.create(
        kind="config_rollback",
        summary="回滚",
        payload={"name": "models.yaml.20260101T000000Z.bak"},
    )

    result = await agent.approve_pending(action.id)

    assert result["write"]["rolled_back_to"].endswith(".bak")


@pytest.mark.unit
async def test_批准线上插件编辑(service, tmp_path):
    agent, _ = service
    target = tmp_path / "data" / "plugins" / "config" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.yaml").write_text("id: demo\nversion: 1.0.0\n", encoding="utf-8")
    (target / "platform.yaml").write_text("description: old\n", encoding="utf-8")
    action = agent.pending.create(
        kind="plugin_edit",
        summary="改插件",
        payload={
            "platform": "demo", "path": "platform.yaml",
            "old_string": "old", "new_string": "new", "replace_all": False,
        },
    )

    result = await agent.approve_pending(action.id)

    assert result["write"]["ok"] is True
    assert (target / "platform.yaml").read_text(encoding="utf-8") == "description: new\n"
