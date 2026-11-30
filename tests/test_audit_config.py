"""审计配置单元测试

审计配置只来自 models.yaml 的 audit: 段。
"""

import pytest

from openai_proxy.audit.config import AuditConfig


class TestAuditConfigDefaults:
    """默认值与关闭开关"""

    @pytest.mark.unit
    def test_默认开启审计并使用默认库路径(self):
        config = AuditConfig()

        assert config.enabled is True
        assert config.db_path == "data/audit.db"
        assert config.retention_days == 30
        assert config.batch_size == 200
        # 默认不带 model 标签：爬虫模式下标签基数会失控
        assert config.metrics_label_model is False

    @pytest.mark.unit
    def test_关闭开关支持多种写法(self):
        for value in (False, "false", "0", "no"):
            assert AuditConfig().apply_yaml({"enabled": value}).enabled is False

    @pytest.mark.unit
    def test_非法数值回落到默认值(self):
        config = AuditConfig().apply_yaml({
            "retention_days": "abc",
            "batch_size": -5,
            "flush_interval": 0,
        })

        assert config.retention_days == 30
        assert config.batch_size == 200
        assert config.flush_interval == 2.0


class TestAuditConfigYaml:
    """配置文件覆盖"""

    @pytest.mark.unit
    def test_yaml段覆盖默认值(self):
        config = AuditConfig().apply_yaml({"retention_days": 90, "db_path": "data/custom.db"})

        assert config.retention_days == 90
        assert config.db_path == "data/custom.db"

    @pytest.mark.unit
    def test_yaml非法值不破坏既有配置(self):
        config = AuditConfig().apply_yaml({"retention_days": "not-a-number", "batch_size": None})

        assert config.retention_days == 30
        assert config.batch_size == 200

    @pytest.mark.unit
    def test_retention_days写0不会变成永不清理(self):
        """字段字典写着「下限是 1」：小于 1 的取值一律退回默认 30"""
        assert AuditConfig().apply_yaml({"retention_days": 0}).retention_days == 30
        assert AuditConfig().apply_yaml({"retention_days": -5}).retention_days == 30

    @pytest.mark.unit
    def test_缺少或非字典的audit段时保持原配置(self):
        config = AuditConfig()

        assert config.apply_yaml(None) is config
        assert config.apply_yaml("oops") is config

    @pytest.mark.unit
    def test_to_dict暴露全部字段供管理接口展示(self):
        payload = AuditConfig().to_dict()

        assert payload["enabled"] is True
        assert payload["db_path"] == "data/audit.db"
        assert "retention_days" in payload and "flush_interval" in payload