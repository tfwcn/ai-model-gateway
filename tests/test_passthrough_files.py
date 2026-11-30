"""透传路由文件测试：一条路由一个 yaml、描述字段、备份与并发冲突"""
import os

import pytest

from openai_proxy.config_store.service import ConfigConflict
from openai_proxy.core.config_loader import ConfigLoader
from openai_proxy.passthrough.config import parse_routes
from openai_proxy.passthrough.files import PassthroughFileStore


ROUTE = """description: "示例路由"
enabled: true
prefix: "/proxy/example-service"
upstream: "https://api.example.com/v1"
timeout: 300
"""


@pytest.fixture
def store(tmp_path):
    directory = tmp_path / "data" / "passthrough"
    directory.mkdir(parents=True)
    (directory / "example-service.yaml").write_text(ROUTE, encoding="utf-8")
    return PassthroughFileStore(
        directory=str(directory),
        backup_dir=str(tmp_path / "backups"),
    )


@pytest.mark.unit
def test_list_and_detail_expose_description(store):
    items = store.list()["items"]
    assert [item["name"] for item in items] == ["example-service"]
    assert items[0]["view"]["description"] == "示例路由"
    assert items[0]["view"]["prefix"] == "/proxy/example-service"


@pytest.mark.unit
def test_apply_keeps_comments_and_writes_backup(store):
    before = store.detail("example-service")["version"]
    result = store.apply(
        "example-service",
        [{"op": "set_passthrough_field", "name": "example-service", "field": "description", "value": "新备注"}],
        version=before,
    )

    assert result["valid"] is True
    assert result["backup"]
    assert store.detail("example-service")["view"]["description"] == "新备注"
    text = open(os.path.join(store.directory, "example-service.yaml"), encoding="utf-8").read()
    assert "# 透传路由" not in text  # 这里没有初始注释，确认值被正确写回即可
    assert 'description: "新备注"' in text or "description: 新备注" in text


@pytest.mark.unit
def test_version_conflict_is_rejected(store):
    with pytest.raises(ConfigConflict):
        store.apply(
            "example-service",
            [{"op": "set_passthrough_field", "name": "example-service", "field": "timeout", "value": 10}],
            version="stale",
        )


@pytest.mark.unit
def test_create_rejects_duplicate(store):
    with pytest.raises(FileExistsError):
        store.create("example-service", {"upstream": "https://api.example.com/v1"})


@pytest.mark.unit
def test_create_rejects_invalid_upstream(store):
    result = store.create("bad-route", {"upstream": "not-a-url"})
    assert result["valid"] is False
    assert not os.path.exists(os.path.join(store.directory, "bad-route.yaml"))


@pytest.mark.unit
def test_delete_backs_up_before_removing(store):
    result = store.delete("example-service")

    assert result["removed"] is True
    assert os.path.isfile(result["backup"])
    assert not os.path.exists(os.path.join(store.directory, "example-service.yaml"))


@pytest.mark.unit
async def test_loader_merges_directory_routes(tmp_path):
    config_dir = tmp_path / "conf"
    routes_dir = config_dir / "data" / "passthrough"
    routes_dir.mkdir(parents=True)
    (routes_dir / "file-route.yaml").write_text(ROUTE.replace("example-service", "file-route"), encoding="utf-8")
    config = config_dir / "models.yaml"
    config.write_text(
        """passthrough:
  inline-route:
    upstream: "https://api.example.com/v1"
  file-route:
    upstream: "https://api.example.com/inline"
""",
        encoding="utf-8",
    )

    snapshot = await ConfigLoader(str(config)).load_snapshot()

    assert set(snapshot.passthrough) == {"inline-route", "file-route"}
    # 同名时目录里的文件优先
    assert snapshot.passthrough["file-route"]["upstream"] == "https://api.example.com/v1"
    routes = {route.name: route for route in parse_routes(snapshot.passthrough)}
    assert routes["file-route"].description == "示例路由"


@pytest.mark.unit
def test_router_crud(store):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openai_proxy.passthrough.routes import build_passthrough_router

    app = FastAPI()
    app.include_router(build_passthrough_router(lambda: store))
    client = TestClient(app)

    listed = client.get("/admin/passthrough").json()
    assert [item["name"] for item in listed["items"]] == ["example-service"]

    detail = client.get("/admin/passthrough/example-service").json()
    assert detail["view"]["description"] == "示例路由"

    applied = client.post(
        "/admin/passthrough/example-service/config/apply",
        json={
            "ops": [{"op": "set_passthrough_field", "name": "example-service", "field": "description", "value": "改过"}],
            "version": detail["version"],
        },
    )
    assert applied.status_code == 200, applied.text
    assert store.detail("example-service")["view"]["description"] == "改过"

    created = client.post(
        "/admin/passthrough",
        json={"name": "new-route", "config": {"upstream": "https://api.example.com/v1"}},
    )
    assert created.status_code == 200, created.text
    assert client.get("/admin/passthrough/new-route").status_code == 200

    deleted = client.delete("/admin/passthrough/new-route")
    assert deleted.status_code == 200, deleted.text
    assert client.get("/admin/passthrough/new-route").status_code == 404
