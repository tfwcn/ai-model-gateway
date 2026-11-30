"""日志配置来自 models.yaml 的 runtime.logging"""
import logging

import pytest

from openai_proxy.log_config import load_logging_settings


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.mark.unit
def test_日志等级与目录从_yaml_读取(tmp_path):
    config = _write(tmp_path / "models.yaml", """
runtime:
  logging:
    level: DEBUG
    console: false
    dir: var/log
    max_str_len: 120
""")

    settings = load_logging_settings(config)

    assert settings.level == logging.DEBUG
    assert settings.console is False
    assert settings.dir == "var/log"
    assert settings.max_str_len == 120


@pytest.mark.unit
def test_环境变量通过_yaml_占位符展开(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    config = _write(tmp_path / "models.yaml", """
runtime:
  logging:
    level: ${LOG_LEVEL:-INFO}
""")

    assert load_logging_settings(config).level == logging.WARNING


@pytest.mark.unit
def test_没写占位符时不直接读环境变量(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    config = _write(tmp_path / "models.yaml", "runtime:\n  logging:\n    level: INFO\n")

    assert load_logging_settings(config).level == logging.INFO


@pytest.mark.unit
def test_非法等级回退_INFO(tmp_path):
    config = _write(tmp_path / "models.yaml", "runtime:\n  logging:\n    level: noisy\n")

    assert load_logging_settings(config).level == logging.INFO