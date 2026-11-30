---
name: api-data-source
description: 为 OpenAI 兼容或普通 HTTP 接口编写数据源插件
when_to_use: 用户给出 baseUrl、API 文档或 /models 接口，需要自动发现模型时
allowed_tools: [probe/http, plugin/write, plugin/validate, plugin/preview, secrets/request]
---

# 编写 API 数据源插件

## 步骤

1. 用 `probe/http` 访问接口，确认状态码、返回结构和鉴权方式。
2. 确认凭据名称。不要在聊天里索取明文；调用 `secrets/request` 让用户在前端输入。
3. 新建插件用 `plugin/write`（写动态草稿）；修改已有插件先用 `plugin/read` 看源码，再用 `plugin/edit` 做精确替换，避免整文件重写。动态草稿直接写盘；`builtin/`、`config/`、`market/` 属于线上插件，`plugin/edit` 只生成待确认动作，批准后才写盘。把 `baseUrl`、`apiKey`、`models`、`timeout` 等放进 `platform_config`，工具会写成 `platform.yaml`。
4. 依次调用 `plugin/validate`、`plugin/preview`。
5. 预览通过后调用 `source/activate`，由用户确认。

## 插件模板

```python
"""示例数据源插件"""
import aiohttp
from typing import Any, Dict, List, Optional

from openai_proxy.core.base_plugin import BasePlugin


class ExamplePlugin(BasePlugin):
    PLUGIN_CLASS = "ExamplePlugin"
    plugin_id = "example-platform"
    plugin_api = 1
    kind = "api"
    requires_api_key = True
    requires_base_url = True

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 cache_ttl: int = 300, plugin_config: Optional[Dict[str, Any]] = None, **kwargs):
        super().__init__(api_key=api_key, base_url=base_url, cache_ttl=cache_ttl,
                         plugin_config=plugin_config, **kwargs)
        self.model_list_url = self.get_plugin_arg(
            "model_list_url", f"{self.base_url}/models" if self.base_url else ""
        )

    async def get_models(self, plugin_config: Dict[str, Any] = None) -> List[str]:
        if not self.model_list_url:
            raise ValueError("缺少 model_list_url 或 base_url")
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        async with aiohttp.ClientSession() as session:
            async with session.get(self.model_list_url, headers=headers,
                                   timeout=aiohttp.ClientTimeout(total=20)) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status}: {await response.text()}")
                data = await response.json()

        # 按实际返回结构调整：常见形状是 {"data": [{"id": "model-a"}, ...]}
        items = data.get("data") if isinstance(data, dict) else data
        models = []
        for item in items or []:
            if isinstance(item, dict):
                model_id = item.get("id") or item.get("name") or item.get("model")
            else:
                model_id = str(item)
            if model_id:
                models.append(str(model_id))
        return models

    async def health_check(self, plugin_config: Dict[str, Any] = None) -> Dict[str, Any]:
        try:
            models = await self.get_models(plugin_config)
            return {"status": "healthy", "model_count": len(models)}
        except Exception as exc:
            return {"status": "unhealthy", "error": str(exc)}
```

## 规则

- 只依赖标准库、`aiohttp` 与 `openai_proxy.*`。
- `get_models` 必须返回字符串或带 `model_id` 的对象。
- 不要在代码里写死密钥、真实供应商名或真实地址；用配置和占位符。
- 请求超时要有上限，异常要抛出可读信息。
- 如果接口不需要密钥，把 `requires_api_key = False` 并在 manifest 里同步。
- 如果接口不需要 baseUrl（插件内部用完整 URL），把 `requires_base_url = False`。