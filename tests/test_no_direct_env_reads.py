"""约束：业务代码不直接读环境变量

配置统一写在 YAML；需要在部署时取值就在 YAML 里写 `${VAR}` 占位符。
这里用静态扫描防止回退：新增的直读环境变量必须显式加入白名单，
并且只允许「密钥 / 部署入口 / 占位符展开 / 测试排障」这几类。
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent / "openai_proxy"

# 允许直读环境变量的模块及原因
ALLOWED = {
    "env_expand.py": "YAML 占位符 ${VAR} 展开",
    "core/base_plugin.py": "插件参数里的 ${VAR} 占位符",
    "core/plugin_manager.py": "插件参数里的 ${VAR} 占位符",
    "passthrough/config.py": "透传密钥的 ${VAR} 占位符",
    "core/startup_check.py": "把当前环境透传给自检子进程",
    "core/ui_build.py": "把 NUXT_OUTPUT_DIR 传给前端构建子进程（不做业务配置读取）",
    "core/config_loader.py": "CONFIG_STRICT_STARTUP 启动排障开关",
    "cli/main.py": "MODEL_CONFIG_FILE 配置文件路径（部署入口）",
    "secrets/store.py": "GATEWAY_API_KEY 与密钥库路径（密钥 / 部署入口）",
    "auth/crypto.py": "API_KEYS_ENCRYPTION_KEY 加密密钥",
    "auth/manager.py": "GATEWAY_API_KEY 与用户密钥库路径",
    "service.py": "GATEWAY_API_KEY（启动时读取一次）",
    "config_store/document.py": "只检查 ${VAR} 占位符是否已设置，不读取业务配置",
    "config_store/schema.py": "只检查 ${VAR} 占位符是否已设置，不读取业务配置",
}

_PATTERN = re.compile(r"os\.(getenv|environ)\b")


@pytest.mark.unit
def test_business_code_does_not_read_env_directly():
    offenders = []
    for path in sorted(ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(ROOT).as_posix()
        if relative in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            if _PATTERN.search(line):
                offenders.append(f"{relative}:{number}: {line.strip()}")

    assert offenders == [], "发现未登记的直读环境变量：\n" + "\n".join(offenders)