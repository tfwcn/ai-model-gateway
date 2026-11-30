"""临时管理密钥单元测试

覆盖：
- 生成、摘要比较与管理员身份解析
- 密钥文件的 0600 权限、覆盖写入与删除
- 启动横幅与前端链接
- 鉴权中间件：临时密钥只保护管理路径，不进入数据面
"""
import json
import os
import stat
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from openai_proxy.auth.temp_key import (
    TempAdminKey,
    TempKeyFile,
    build_admin_ui_url,
    format_startup_banner,
)
from openai_proxy.service import OpenAIProxyService

_TEMP_KEY = "gw_tmp_example-token"
_ADMIN_KEY = "test-admin-key"
_CONFIG = (
    'example-platform:\n  baseUrl: "https://api.example.com/v1"\n'
    '  apiKey: "${EXAMPLE_PLATFORM_API_KEY}"\n  models:\n    - "model-a"\n'
)


class TestTempAdminKey:
    """临时密钥本身的生成与解析"""

    @pytest.mark.unit
    def test_生成的密钥带可读前缀(self):
        key, token = TempAdminKey.issue()

        assert token.startswith("gw_tmp_")
        assert key.resolve(token).is_admin is True

    @pytest.mark.unit
    def test_错误密钥返回空(self):
        key = TempAdminKey(_TEMP_KEY)

        assert key.matches(_TEMP_KEY) is True
        assert key.resolve("gw_tmp_wrong") is None
        assert key.resolve("") is None


class TestTempKeyFile:
    """密钥文件必须私有、可覆盖、可清理"""

    @pytest.fixture
    def key_file(self, tmp_path):
        return TempKeyFile(str(tmp_path / "data" / "admin_temp_key.json"))

    @pytest.mark.unit
    def test_写入内容与权限(self, key_file):
        issued_at = datetime.now(timezone.utc)

        key_file.write(
            token=_TEMP_KEY,
            url="http://127.0.0.1:8000/admin/ui/#gw_key=" + _TEMP_KEY,
            issued_at=issued_at,
        )

        with open(key_file.path, encoding="utf-8") as handle:
            payload = json.load(handle)
        assert payload["key"] == _TEMP_KEY
        assert payload["valid_until"] == "service_restart"
        assert "服务重启后自动覆盖" in payload["note"]
        assert stat.S_IMODE(os.stat(key_file.path).st_mode) == 0o600

    @pytest.mark.unit
    def test_再次写入会覆盖旧密钥(self, key_file):
        key_file.write(token="gw_tmp_old", url="http://old", issued_at=datetime.now(timezone.utc))
        key_file.write(token="gw_tmp_new", url="http://new", issued_at=datetime.now(timezone.utc))

        with open(key_file.path, encoding="utf-8") as handle:
            text = handle.read()
        assert "gw_tmp_new" in text
        assert "gw_tmp_old" not in text

    @pytest.mark.unit
    def test_删除文件可以重复调用(self, key_file):
        key_file.write(token=_TEMP_KEY, url="http://localhost", issued_at=datetime.now(timezone.utc))

        key_file.remove()
        key_file.remove()

        assert os.path.exists(key_file.path) is False


class TestAdminUiUrl:
    """启动链接的地址推导"""

    @pytest.mark.unit
    def test_公网地址自动补全管理台路径(self):
        url = build_admin_ui_url(
            _TEMP_KEY,
            public_url="https://gateway.example.com",
            host="0.0.0.0",
            port=8000,
        )

        assert url == "https://gateway.example.com/admin/ui/#gw_key=" + _TEMP_KEY

    @pytest.mark.unit
    def test_已包含管理台路径时不重复拼接(self):
        url = build_admin_ui_url(
            _TEMP_KEY,
            public_url="https://gateway.example.com/gateway/admin/ui/",
            host="0.0.0.0",
            port=8000,
        )

        assert url == "https://gateway.example.com/gateway/admin/ui/#gw_key=" + _TEMP_KEY

    @pytest.mark.unit
    def test_通配监听显示本机地址(self):
        url = build_admin_ui_url(_TEMP_KEY, host="0.0.0.0", port=9000)

        assert url == "http://127.0.0.1:9000/admin/ui/#gw_key=" + _TEMP_KEY

    @pytest.mark.unit
    def test_ipv6通配监听显示回环地址(self):
        url = build_admin_ui_url(_TEMP_KEY, host="::", port=8000)

        assert url == "http://[::1]:8000/admin/ui/#gw_key=" + _TEMP_KEY

    @pytest.mark.unit
    def test_ipv6地址补方括号(self):
        url = build_admin_ui_url(_TEMP_KEY, host="::1", port=8000)

        assert url.startswith("http://[::1]:8000/admin/ui/#gw_key=")


class TestStartupBanner:
    """启动横幅只负责展示，不写入日志文件"""

    @pytest.mark.unit
    def test_横幅包含密钥链接与文件路径(self):
        url = "http://127.0.0.1:8000/admin/ui/#gw_key=" + _TEMP_KEY

        text = format_startup_banner(
            url=url,
            token=_TEMP_KEY,
            key_file_path="/app/data/admin_temp_key.json",
        )

        assert "管理台:" in text
        assert _TEMP_KEY in text
        assert "admin/ui/" in text
        assert "/app/data/admin_temp_key.json" in text
        assert "直到服务重启" in text

    @pytest.mark.unit
    def test_文件写入失败时横幅提示仅控制台(self):
        text = format_startup_banner(
            url="http://127.0.0.1:8000/admin/ui/#gw_key=" + _TEMP_KEY,
            token=_TEMP_KEY,
            key_file_path="",
        )

        assert "写入失败" in text


class TestStartupInstall:
    """启动时的生成、落文件与控制台输出"""

    @pytest.mark.unit
    def test_管理台开启时生成密钥并写入文件(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("ADMIN_UI_ENABLED", "true")
        service = OpenAIProxyService(config_file=str(tmp_path / "models.yaml"))
        service.project_root = str(tmp_path)
        service.admin_ui_mounted = True
        service.service_restarter.host = "0.0.0.0"
        service.service_restarter.port = 9000

        service._install_temp_admin_key()

        key_path = tmp_path / "data" / "admin_temp_key.json"
        payload = json.loads(key_path.read_text(encoding="utf-8"))
        output = capsys.readouterr().out
        assert service.temp_admin_key is not None
        assert payload["key"].startswith("gw_tmp_")
        assert payload["key"] in output
        assert "http://127.0.0.1:9000/admin/ui/#gw_key=" in output
        assert str(key_path) in output

        service.temp_key_file.remove()

    @pytest.mark.unit
    def test_管理台关闭时不生成密钥(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ADMIN_UI_ENABLED", "false")
        service = OpenAIProxyService(config_file=str(tmp_path / "models.yaml"))
        service.project_root = str(tmp_path)

        service._install_temp_admin_key()

        assert service.temp_admin_key is None
        assert (tmp_path / "data" / "admin_temp_key.json").exists() is False


class TestAuthMiddleware:
    """临时密钥的权限边界"""

    def _client(self, tmp_path, monkeypatch, admin_key=None, temp_token=None):
        config_path = tmp_path / "models.yaml"
        config_path.write_text(_CONFIG, encoding="utf-8")
        monkeypatch.setenv("ADMIN_UI_ENABLED", "false")
        if admin_key is None:
            monkeypatch.delenv("GATEWAY_API_KEY", raising=False)
        else:
            monkeypatch.setenv("GATEWAY_API_KEY", admin_key)

        service = OpenAIProxyService(config_file=str(config_path))
        if temp_token:
            service.temp_admin_key = TempAdminKey(temp_token)
        return TestClient(service.create_app())

    @pytest.mark.unit
    def test_没有管理密钥时临时密钥可以访问管理接口(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch, admin_key=None, temp_token=_TEMP_KEY)
        headers = {"Authorization": f"Bearer {_TEMP_KEY}"}

        assert client.get("/admin/reload/status", headers=headers).status_code == 200
        assert client.get("/admin/reload/status").status_code == 401

    @pytest.mark.unit
    def test_没有管理密钥也没有临时密钥时返回403(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch, admin_key=None, temp_token=None)

        response = client.get("/admin/reload/status")

        assert response.status_code == 403
        assert response.json()["error"]["code"] == "admin_disabled"

    @pytest.mark.unit
    def test_错误临时密钥返回401(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch, admin_key=None, temp_token=_TEMP_KEY)

        response = client.get(
            "/admin/reload/status",
            headers={"Authorization": "Bearer gw_tmp_wrong"},
        )

        assert response.status_code == 401

    @pytest.mark.unit
    def test_临时密钥不进入数据面(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch, admin_key=_ADMIN_KEY, temp_token=_TEMP_KEY)

        response = client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer {_TEMP_KEY}"},
        )

        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"

    @pytest.mark.unit
    def test_原有管理密钥仍然可用(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch, admin_key=_ADMIN_KEY, temp_token=_TEMP_KEY)

        response = client.get(
            "/admin/reload/status",
            headers={"Authorization": f"Bearer {_ADMIN_KEY}"},
        )

        assert response.status_code == 200

    @pytest.mark.unit
    def test_没有管理密钥时数据面保持原有开放行为(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch, admin_key=None, temp_token=_TEMP_KEY)

        assert client.get("/v1/models").status_code == 200