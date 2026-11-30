"""加密密钥库测试"""
import pytest

from openai_proxy.secrets.store import SecretStore, SecretUnavailable


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEYS_ENCRYPTION_KEY", "example-encryption-secret")
    return SecretStore(db_path=str(tmp_path / "secrets.db"))


@pytest.mark.unit
def test_写入读取与占位符(store):
    store.set("EXAMPLE_API_KEY", "value-a")

    assert store.get("EXAMPLE_API_KEY") == "value-a"
    assert store.resolve_placeholders("${secret:EXAMPLE_API_KEY}") == "value-a"
    assert store.resolve_placeholders("${EXAMPLE_API_KEY}") == "${EXAMPLE_API_KEY}"
    assert store.list_names()[0]["name"] == "EXAMPLE_API_KEY"


@pytest.mark.unit
def test_更新与删除(store):
    store.set("EXAMPLE_API_KEY", "value-a")
    store.set("EXAMPLE_API_KEY", "value-b")
    assert store.get("EXAMPLE_API_KEY") == "value-b"

    assert store.delete("EXAMPLE_API_KEY") is True
    assert store.get("EXAMPLE_API_KEY") is None
    assert store.delete("EXAMPLE_API_KEY") is False


@pytest.mark.unit
def test_不存在的密钥返回空(store):
    assert store.get("MISSING") is None
    assert store.resolve_placeholders("${secret:MISSING}") == "${secret:MISSING}"


@pytest.mark.unit
def test_没有加密密钥时拒绝写入(tmp_path, monkeypatch):
    monkeypatch.delenv("API_KEYS_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("GATEWAY_API_KEY", raising=False)
    store = SecretStore(db_path=str(tmp_path / "secrets.db"))

    with pytest.raises(SecretUnavailable):
        store.set("EXAMPLE_API_KEY", "value-a")


@pytest.mark.unit
def test_非法名称被拒绝(store):
    with pytest.raises(ValueError):
        store.set("../bad", "value-a")