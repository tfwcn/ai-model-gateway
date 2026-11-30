"""Agent 工具目录

只向模型暴露一个 `toolbox` 工具；具体工具的 Schema 通过
toolbox(action="show") 按需读取，避免工具数量增加时上下文线性膨胀。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


def _str(description: str) -> Dict[str, Any]:
    return {"type": "string", "description": description}


def _obj(description: str) -> Dict[str, Any]:
    return {"type": "object", "description": description}


def _bool(description: str) -> Dict[str, Any]:
    return {"type": "boolean", "description": description}


def _array(description: str, item_type: str = "string") -> Dict[str, Any]:
    return {"type": "array", "items": {"type": item_type}, "description": description}


@dataclass(frozen=True)
class ToolSpec:
    """一个可经 toolbox 寻址的工具"""

    namespace: str
    name: str
    description: str
    method: str
    properties: Dict[str, Any] = field(default_factory=dict)
    required: Tuple[str, ...] = ()
    tags: Tuple[str, ...] = ()

    @property
    def path(self) -> str:
        return f"{self.namespace}/{self.name}"

    @property
    def category(self) -> str:
        return self.namespace.split("/", 1)[0]

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": self.properties,
            "required": list(self.required),
            "additionalProperties": False,
        }


TOOL_SPECS: Tuple[ToolSpec, ...] = (
    ToolSpec(
        "sources", "list", "列出当前数据源、插件来源、版本和调度器状态。",
        "_tool_sources_list", tags=("数据源", "平台", "插件"),
    ),
    ToolSpec(
        "sources", "inspect", "查看一个平台的脱敏配置。",
        "_tool_source_inspect",
        {"platform": _str("平台名")}, ("platform",), ("数据源", "配置"),
    ),
    ToolSpec(
        "probe", "http", "探测 HTTP 接口，返回状态码、响应头和截断后的响应体。",
        "_tool_http_probe",
        {
            "url": _str("完整 URL"),
            "method": _str("GET/POST/PUT/PATCH，默认 GET"),
            "headers": _obj("请求头对象"),
            "body": _obj("请求体；对象按 JSON 发送，字符串按原文发送"),
            "timeout": {"type": "number", "description": "超时秒数，默认 20"},
            "max_bytes": {"type": "integer", "description": "最多读取字节数，默认 65536"},
        },
        ("url",), ("探测", "接口", "http", "api"),
    ),
    ToolSpec(
        "plugin", "list", "列出插件目录下的文件，便于阅读和修改。",
        "_tool_plugin_list",
        {"platform": _str("平台/插件标识"), "path": _str("相对插件目录的子路径，默认根目录")},
        ("platform",), ("插件", "文件", "目录", "coding"),
    ),
    ToolSpec(
        "plugin", "read", "读取插件目录中的文本文件，可按行读取。",
        "_tool_plugin_read",
        {
            "platform": _str("平台/插件标识"),
            "path": _str("相对插件目录的文件路径，例如 plugin.py"),
            "offset": {"type": "integer", "description": "起始行，从 1 开始"},
            "limit": {"type": "integer", "description": "最多读取行数，默认 400"},
        },
        ("platform", "path"), ("插件", "读取", "源码", "coding"),
    ),
    ToolSpec(
        "plugin", "write", "写入完整插件源码与 manifest；只写草稿，不激活。",
        "_tool_plugin_write",
        {
            "platform": _str("插件/平台标识"),
            "code": _str("Python 源码"),
            "class_name": _str("插件类名"),
            "kind": _str("api/scrape/custom，默认 api"),
            "overwrite": _bool("是否覆盖已有草稿"),
            "manifest": _obj("额外 manifest 字段"),
            "platform_config": _obj("平台配置（baseUrl/apiKey/models/timeout/args），写进插件目录"),
        },
        ("platform", "code", "class_name"), ("插件", "写入", "新建", "coding"),
    ),
    ToolSpec(
        "plugin", "edit", "对插件文件做精确替换：old_string 必须唯一匹配（或显式 replace_all）。",
        "_tool_plugin_edit",
        {
            "platform": _str("平台/插件标识"),
            "path": _str("相对插件目录的文件路径，例如 plugin.py"),
            "old_string": _str("要被替换的原文，必须精确匹配且非空"),
            "new_string": _str("替换后的文本，可为空字符串"),
            "replace_all": _bool("是否替换全部匹配，默认 false"),
        },
        ("platform", "path", "old_string", "new_string"),
        ("插件", "编辑", "替换", "edit", "coding"),
    ),
    ToolSpec(
        "plugin", "validate", "导入并检查插件契约，不发网络请求。",
        "_tool_plugin_validate",
        {"code": _str("plugin.code，例如 dynamic.example"), "plugin_config": _obj("临时插件配置")},
        ("code",), ("插件", "校验"),
    ),
    ToolSpec(
        "plugin", "preview", "dry-run 调用插件，返回统一预览结果。",
        "_tool_plugin_preview",
        {
            "code": _str("plugin.code"),
            "plugin_config": _obj("临时插件配置"),
            "api_key": _str("临时凭据，不会落盘"),
            "base_url": _str("临时 baseUrl"),
            "timeout": {"type": "number", "description": "预览超时秒数，默认 30"},
        },
        ("code",), ("插件", "预览"),
    ),
    ToolSpec(
        "source", "activate", "生成数据源激活待确认动作；用户批准后才写配置。",
        "_tool_source_activate",
        {
            "platform": _str("平台名"),
            "code": _str("plugin.code"),
            "base_url": _str("平台 baseUrl；插件不依赖时可省略"),
            "api_key_secret": _str("密钥库里的名称；配置写成 ${secret:名称}"),
            "api_key_placeholder": _str("环境变量占位符，例如 ${EXAMPLE_API_KEY}"),
            "models": _array("静态模型条目"),
            "alias": _str("要加入或覆盖的别名"),
            "alias_mode": _str("add 或 replace，默认 add"),
            "plugin_config": _obj("完整 plugin 配置"),
            "requires_api_key": {"type": "boolean"},
            "requires_base_url": {"type": "boolean"},
        },
        ("platform", "code"), ("数据源", "激活"),
    ),
    ToolSpec(
        "source", "disable", "生成停用平台的待确认动作。", "_tool_source_disable",
        {"platform": _str("平台名")}, ("platform",), ("数据源", "停用"),
    ),
    ToolSpec(
        "source", "remove", "生成删除平台的待确认动作。", "_tool_source_remove",
        {"platform": _str("平台名")}, ("platform",), ("数据源", "删除"),
    ),
    ToolSpec(
        "alias", "set", "生成修改别名的待确认动作。", "_tool_alias_set",
        {"alias": _str("别名"), "selectors": _array("选择器列表")},
        ("alias", "selectors"), ("别名", "路由"),
    ),
    ToolSpec(
        "models", "list", "列出可用的别名、平台与模型选择器。", "_tool_models_list",
        tags=("模型", "别名", "平台"),
    ),
    ToolSpec(
        "models", "test", "通过网关选择器发一次最小请求，验证是否可用。", "_tool_models_test",
        {"selector": _str("别名 / 平台 / platform|model / 裸模型名")},
        ("selector",), ("模型", "测试"),
    ),
    ToolSpec(
        "secrets", "list", "列出密钥库中的名称（不返回明文）。", "_tool_secrets_list",
        tags=("密钥", "凭据"),
    ),
    ToolSpec(
        "secrets", "request", "生成让用户输入密钥的待确认动作。", "_tool_secrets_request",
        {"names": _array("需要输入的密钥名"), "reason": _str("为什么需要这些密钥")},
        ("names",), ("密钥", "凭据"),
    ),
    ToolSpec(
        "config", "read", "读取整份配置的脱敏视图（runtime / agent / audit / 别名 / 平台注册）。",
        "_tool_config_read", tags=("配置", "读取"),
    ),
    ToolSpec(
        "config", "backups", "列出 models.yaml 的可用备份。",
        "_tool_config_backups", tags=("配置", "备份", "回滚"),
    ),
    ToolSpec(
        "config", "rollback", "生成回滚配置的待确认动作；回滚前会先备份当前内容。",
        "_tool_config_rollback", {"name": _str("备份文件名")}, ("name",),
        ("配置", "备份", "回滚"),
    ),
    ToolSpec(
        "settings", "set", "生成修改 audit / agent / runtime 配置的待确认动作。",
        "_tool_settings_set",
        {
            "scope": _str("audit / agent / runtime"),
            "field": _str("字段名；runtime 用点路径，例如 server.port"),
            "value": {"description": "新取值（字符串/数字/布尔/null）"},
        },
        ("scope", "field", "value"), ("配置", "设置", "runtime", "audit", "agent"),
    ),
    ToolSpec(
        "passthrough", "list", "列出 data/passthrough 下的透传路由。",
        "_tool_passthrough_list", tags=("透传", "路由", "配置"),
    ),
    ToolSpec(
        "passthrough", "get", "读取一条透传路由的脱敏配置。",
        "_tool_passthrough_get", {"name": _str("路由名")}, ("name",), ("透传", "路由", "配置"),
    ),
    ToolSpec(
        "passthrough", "apply", "生成修改透传路由的待确认动作。",
        "_tool_passthrough_apply",
        {
            "name": _str("路由名"),
            "ops": _array("补丁操作列表", "object"),
            "version": _str("客户端看到的文件版本号"),
        },
        ("name", "ops"), ("透传", "路由", "配置"),
    ),
    ToolSpec(
        "passthrough", "create", "生成新增透传路由的待确认动作。",
        "_tool_passthrough_create",
        {"name": _str("路由名"), "config": _obj("路由配置（upstream 必填）")},
        ("name", "config"), ("透传", "路由", "新增"),
    ),
    ToolSpec(
        "passthrough", "remove", "生成删除透传路由的待确认动作。",
        "_tool_passthrough_remove", {"name": _str("路由名")}, ("name",), ("透传", "路由", "删除"),
    ),
    ToolSpec(
        "skills", "load", "按名称展开 Skill 说明书。", "_tool_skill_load",
        {"name": _str("Skill 名称")}, ("name",), ("skill", "说明书"),
    ),
)

SPEC_BY_PATH: Dict[str, ToolSpec] = {spec.path: spec for spec in TOOL_SPECS}
SHORT_MATCHES: Dict[str, list] = {}
for _spec in TOOL_SPECS:
    for _alias in {_spec.name, _spec.method.removeprefix("_tool_")}:
        SHORT_MATCHES.setdefault(_alias, []).append(_spec)

CATEGORIES: Dict[str, Tuple[ToolSpec, ...]] = {}
for _spec in TOOL_SPECS:
    CATEGORIES.setdefault(_spec.category, ())
    CATEGORIES[_spec.category] += (_spec,)


def resolve_spec(name: str) -> Any:
    """按完整路径或短名解析；短名重名时返回候选列表"""
    text = (name or "").strip().strip("/")
    if text in SPEC_BY_PATH:
        return SPEC_BY_PATH[text]
    matches = SHORT_MATCHES.get(text) or []
    if len(matches) == 1:
        return matches[0]
    return matches or None


def toolbox_schema() -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "toolbox",
            "description": (
                "统一工具入口。先用 action=list 查看目录，action=search 检索，"
                "action=show 查看参数 Schema，最后 action=call 执行。不要猜工具参数。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "search", "show", "call"]},
                    "path": _str("list 的目录路径，例如 plugin；不传则列出根目录"),
                    "keyword": _str("search 的关键字"),
                    "name": _str("show/call 的工具完整路径，例如 plugin/edit"),
                    "args": _obj("call 的参数对象"),
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    }