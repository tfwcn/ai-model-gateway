"""
可编辑字段的字典 - 让管理台与 CLI 能直接把「这个字段是干什么的」显示出来

存在理由：字段名（timeout / weight / first_chunk_timeout ...）本身不解释行为，
只看配置很容易改错。这里的每条说明都对应代码里的实际语义，改代码语义时要同步改这里。

约定：
- 一律用通用占位符（example-platform / model-a / https://api.example.com/v1 / EXAMPLE_PLATFORM_API_KEY）
- default 写「不配置时发生什么」，包括回落到哪个环境变量
- effect 只有两种：热重载（进程内立即生效）/ 重启（进程内改不干净）
"""
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Tuple

RELOAD = "热重载"
RESTART = "重启"


@dataclass(frozen=True)
class FieldDoc:
    """一个字段的说得清的说明"""

    label: str       # 中文名，界面直接显示
    summary: str     # 它到底控制什么
    unit: str        # 取值单位或取值范围写法
    default: str     # 不配置时的行为（含回落来源）
    example: str     # models.yaml 里的写法示例
    effect: str      # RELOAD | RESTART
    note: str = ""             # 边界与容易踩的坑
    values: Tuple[str, ...] = ()  # 取值只有有限几种时列出：界面给下拉，不让人猜写法
    allow_none: bool = False      # 这个字段可以「不配置」（界面上是一个回落选项）


FIELD_DOCS: Dict[str, FieldDoc] = {
    # ---------- 时间与重试预算 ----------
    "timeout": FieldDoc(
        "总超时",
        "一次上游调用的时间预算。非流式是整个响应的读预算；流式是相邻两次读到数据之间的最大间隔，"
        "所以长回答本身不会被它掐断。它同时是连接超时、首块预算和探测窗口的上限。",
        "秒（整数）", "30 秒", "timeout: 120", RELOAD,
        "超时后换下一个模型，不会把这个模型拉黑。",
    ),
    "connect_timeout": FieldDoc(
        "连接超时",
        "只覆盖建立连接这一段（DNS + TCP + TLS），避免连接卡死把整个总超时吃光。",
        "秒（可小数）", "不写则用全局 5 秒（环境变量 STREAM_CONNECT_TIMEOUT）",
        "connect_timeout: 5", RELOAD,
        "实际取值是 min(这里写的值, 该模型的 timeout)；删掉这个字段就是回落到全局值。",
    ),
    "first_chunk_timeout": FieldDoc(
        "首块预算",
        "流式专用：从发出请求那一刻起，到「拿到响应头 + 首个有效内容」为止的总等待上限。",
        "秒（可小数）", "不写则用全局 20 秒（环境变量 STREAM_FIRST_CHUNK_TIMEOUT）",
        "first_chunk_timeout: 30", RELOAD,
        "预算耗尽时不重试同一个模型、也不拉黑模型，直接换下一个；非流式请求不使用它；"
        "它被 timeout 夹住，且读首块另有一个不可配置的 5 秒硬上限。",
    ),
    "stream_probe_timeout": FieldDoc(
        "内容探测窗口",
        "流式专用：已经拿到响应头之后，允许上游只发心跳/空行多久而不被判为「空响应」。",
        "秒（可小数）", "不写则用全局 10 秒（环境变量 STREAM_PROBE_TIMEOUT）",
        "stream_probe_timeout: 10", RELOAD,
        "与首块预算共用同一个起点，取 min(这里写的值, timeout, 首块预算剩余)；"
        "窗口内只有心跳会触发换模型并可能拉黑该模型。",
    ),
    "retry_count": FieldDoc(
        "单模型重试次数",
        "只在请求的 model 写成「平台名|模型名」时生效。写 all 或只写平台名时，每个模型只尝试一次，"
        "容错靠换模型，不靠重试。",
        "次数（整数）", "3 次", "retry_count: 1", RELOAD,
        "只试一次请写 1：写 0 会走到没有兜底的重试分支，非流式请求可能变成 500。"
        "重试是否发生还取决于错误类型（限流/5xx 才重试）。",
    ),
    # ---------- 选择与额度 ----------
    "weight": FieldDoc(
        "平台优先级",
        "值越大越先被尝试。平台之间的排序键是 (-weight, 文件里平台的书写顺序)。",
        "无量纲数值", "1", "weight: 10", RELOAD,
        "只有「该平台第一个模型」的 weight 会被采用；同一个平台内部不按权重排序，"
        "按 models 列表顺序逐个尝试。所以模型级 weight 基本只影响这一个条目。",
    ),
    "enabled": FieldDoc(
        "是否参与转发",
        "关掉后这个模型不进入候选池；整平台都被关掉时报「平台无可用模型」，并继续尝试下一个平台。",
        "true/false", "true", "enabled: false", RELOAD,
        "关掉的模型仍会出现在 GET /v1/models 里（只是 metadata 标记），别指望它从列表消失。",
    ),
    "quota_period": FieldDoc(
        "失败后拉黑多久",
        "决定模型被判失败后是否被周期性拉黑：不配置就只在本次请求的剩余尝试里避开它。",
        "hourly / daily / weekly / monthly", "不配置（不做周期拉黑）", "quota_period: hourly", RELOAD,
        "到期时间：hourly 下个整点、daily 次日 0 点、weekly 下周一 0 点、monthly 下月 1 号 0 点，"
        "其它写法按 daily 处理。拉黑状态存在进程内存：重启即清空，热重载也保留；"
        "正被拉黑的模型不会因为改这个字段而解禁。",
        values=("hourly", "daily", "weekly", "monthly"), allow_none=True,
    ),
    "enable_tool_call_conversion": FieldDoc(
        "工具调用格式改写",
        "是否把上游的非标准工具调用改写成标准 tool_calls 结构。",
        "true/false", "true", "enable_tool_call_conversion: false", RELOAD,
        "只有写在模型条目的覆盖里才生效（写在平台级当前不会被读取）；"
        "当前只有非流式响应会真正改写，流式没有可观察的差异。",
    ),
    # ---------- 上游与模型清单 ----------
    "description": FieldDoc(
        "备注说明",
        "只用来写人看的备注，不参与转发与路由。",
        "字符串", "空", 'description: "企业内部测试平台"', RELOAD,
        "适合记录用途、负责人、申请单号等；管理台会原样展示。",
    ),
    "baseUrl": FieldDoc(
        "上游入口",
        "上游聊天端点前缀：调用时拼成 <baseUrl>/chat/completions，所以一般写到 /v1 这一层。",
        "URL 字符串", "必填；缺失时整个平台在启动时被跳过",
        'baseUrl: "https://api.example.com/v1"', RELOAD,
        "这里不做 ${VAR} 环境变量展开（只有密钥做）；爬虫平台的插件不使用它。",
    ),
    "apiKey": FieldDoc(
        "密钥引用",
        "上游请求的 Bearer 密钥来源。",
        "字符串或 ${ENV_VAR} 占位符", "非爬虫模式必填；爬虫模式可省略",
        'apiKey: "${EXAMPLE_PLATFORM_API_KEY}"', RELOAD,
        "只认 yaml 里写的 ${VAR}；不再按平台名猜环境变量。${VAR} 没设置时占位符会原样保留，"
        "上游鉴权会失败（401）；管理台和接口永远不返回密钥内容，只告诉你引用了哪个环境变量、它是否已设置。",
    ),
    "models": FieldDoc(
        "静态模型条目",
        "字符串写法（- \"model-a\"）只声明模型，全部参数继承平台级；对象写法（- name: model-b）可以带覆盖。",
        "字符串 / 对象混合的列表", "空列表", '- "model-a"', RELOAD,
        "有插件时插件灌入的条目在前、静态条目在后（同名时静态覆盖优先），所以静态条目在平台内故障转移更靠后。"
        "爬虫平台的条目不能删除，只能用 blacklist 屏蔽。",
    ),
    "blacklist": FieldDoc(
        "屏蔽模型",
        "按通配符模式剔除模型（匹配的是原始模型名，不含平台前缀），可用于屏蔽一整批前缀相同的模型。",
        "字符串列表（界面只能勾列出来的模型条目）", "空列表", 'blacklist: ["prefix-*"]', RELOAD,
        "这是屏蔽爬虫灌入模型的唯一手段；被屏蔽的模型连 GET /v1/models 都不再出现。"
        "通配写法（例如 prefix-*）在界面上挑不出来：下拉只列真实条目，那种模式要手改 models.yaml。",
    ),
    "plugin": FieldDoc(
        "插件（模型来源）",
        "code 是可导入的模块路径，args 是插件自定义参数袋；插件负责把模型灌进这个平台。",
        "对象（code / cache_timeout / args）", "不配置即为纯静态平台",
        "plugin:\n    code: \"plugin.example_plugin\"\n    cache_timeout: 300\n    args:\n      page_size: 50", RESTART,
        "cache_timeout 写在 plugin 顶层（和 code 同级），不配置即 300 秒；写在 args 里不会被读到。"
        "插件参数里的密钥用 ${ENV_VAR} 或 ${secret:NAME} 占位符，不按模块名猜环境变量。插件实例按模块名复用，"
        "改 args 不重启不会喂给已存在的实例。args.scrape_url 存在即爬虫模式：不要求 apiKey，且禁止删除模型条目。",
    ),
    # ---------- audit 段（与平台字段同名时要按所属段落取，例如 enabled） ----------
}

AUDIT_DOCS: Dict[str, FieldDoc] = {
    "enabled": FieldDoc(
        "审计总开关",
        "关掉后不建库、不采集，转发路径零开销，用量与审计页面查空库。",
        "true/false", "true", "enabled: true", RESTART,
        "关掉之后即使 prometheus_enabled 为 true，/metrics 也只有零值：打点是在审计行落库时才喂给 Prometheus 的。"
        "审计库打不开时会自动降级为关闭审计，不影响启动。",
    ),
    "db_path": FieldDoc(
        "审计库路径",
        "SQLite 审计库文件位置，一次上游尝试一行。",
        "文件路径", "data/audit.db", "db_path: data/audit.db", RESTART,
        "相对路径按进程的工作目录解析，父目录会自动创建。改路径等于换库：旧数据不会迁移，"
        "历史查询会「看起来消失了」。",
    ),
    "retention_days": FieldDoc(
        "保留天数",
        "定期清理早于「现在 - N 天」的审计明细；全量日用量永久保留。",
        "天（整数）", "30 天", "retention_days: 45", RESTART,
        "启动时清理一次，运行中每 6 小时再检查一次；临时清理用 POST /admin/audit/prune，body 传 before。"
        "下限是 1，配置层面写不出「永不清理」，要长期保留就写一个大天数。",
    ),
    "queue_size": FieldDoc(
        "缓冲行数上限",
        "内存里最多挂多少条还没落库的审计行；超限时丢弃最旧的一条并计数。",
        "行数（整数）", "10000", "queue_size: 20000", RESTART,
        "丢弃计数在 POST /admin/audit/stats 里能看到。采集是同步非阻塞的：审计出问题不会变成转发失败。",
    ),
    "batch_size": FieldDoc(
        "刷盘块大小",
        "单次刷盘把缓冲切成多大一块写进 SQLite。",
        "行数（整数）", "200", "batch_size: 500", RESTART,
        "写库失败时会保留全部缓冲等下一轮重试，并计入写库失败次数。",
    ),
    "flush_interval": FieldDoc(
        "刷盘间隔",
        "后台刷盘任务的间隔，也就是「一条明细最多滞后多久能被查到」。",
        "秒（可小数）", "2.0 秒", "flush_interval: 1", RESTART, "",
    ),
    "record_failed_only": FieldDoc(
        "只记录失败",
        "只把失败的尝试写进审计库，成功的直接跳过并计数。",
        "true/false", "false", "record_failed_only: true", RESTART,
        "省磁盘的代价很大：耗时、首块时间、tokens/s 这些正向指标是随成功的审计行落库时才打点的，"
        "开了以后「用量与性能」页和 /metrics 基本没有正向数据。",
    ),
    "include_request_meta": FieldDoc(
        "记录请求消息条数",
        "是否在审计行里记「这个请求里有几条消息」这个计数。",
        "true/false", "false", "include_request_meta: true", RESTART,
        "任何情况都不记录消息内容，只记条数。",
    ),
    "prometheus_enabled": FieldDoc(
        "Prometheus 打点",
        "是否把落库的审计行同时喂给 Prometheus，并暴露 POST /metrics（GET 保留给 Prometheus 抓取）。",
        "true/false", "true", "prometheus_enabled: true", RESTART,
        "关掉时 /metrics 返回 404 并说明原因。没装 prometheus_client 时打点自动停用，服务照常运行。"
        "/metrics 同样受 GATEWAY_API_KEY 保护。",
    ),
    "metrics_label_model": FieldDoc(
        "指标带模型标签",
        "是否让 Prometheus 的指标多带一个 model 标签（爬虫模式下标签组合会爆炸，默认关掉）。",
        "true/false", "false", "metrics_label_model: false", RESTART,
        "启动时读取一次，改完需要重启。爬虫模式下模型组合很多，打开前先确认 Prometheus 能承受。",
    ),
}

# 平台级与模型级共用同一份语义；audit 段单独一份（enabled 在两边含义完全不同）
RUNTIME_DOCS: Dict[str, FieldDoc] = {
    "server.host": FieldDoc(
        "监听地址", "服务绑定到哪个网卡；容器里一般是 0.0.0.0。",
        "IP 或主机名", "0.0.0.0", "server:\n    host: 0.0.0.0", RESTART,
    ),
    "server.port": FieldDoc(
        "监听端口", "网关对外端口；改完需要重启，start.sh 也要用同一个端口。",
        "整数", "8000", "server:\n    port: 8000", RESTART,
    ),
    "logging.level": FieldDoc(
        "日志等级", "DEBUG / INFO / WARNING / ERROR / CRITICAL。",
        "字符串", "INFO", "logging:\n    level: INFO", RELOAD,
    ),
    "logging.console": FieldDoc(
        "控制台日志", "是否同时打印到终端；生产可以关掉只写文件。",
        "true/false", "true", "logging:\n    console: true", RELOAD,
    ),
    "api.agent_enabled": FieldDoc(
        "Agent 接口", "关闭后 /admin/agent/* 不再注册。",
        "true/false", "true", "api:\n    agent_enabled: true", RESTART,
    ),
    "restart.mode": FieldDoc(
        "重启方式", "auto / exec / spawn / exit；容器里通常用 exec。",
        "字符串", "auto", "restart:\n    mode: exec", RESTART,
    ),
    "restart.preflight": FieldDoc(
        "重启前自检", "重启前先编译并导入项目，失败就不重启。",
        "true/false", "true", "restart:\n    preflight: true", RESTART,
    ),
    "watcher.config_enabled": FieldDoc(
        "配置文件监听", "监听 models.yaml 与透传路由文件并自动热重载。",
        "true/false", "true", "watcher:\n    config_enabled: true", RESTART,
    ),
    "watcher.watchdog_enabled": FieldDoc(
        "插件看门狗", "监听插件目录与 VERSION，变化后热重载。",
        "true/false", "true", "watcher:\n    watchdog_enabled: true", RESTART,
    ),
    "plugins.skip_scraper": FieldDoc(
        "跳过爬虫", "启动时直接用缓存的模型列表，适合离线或快速启动。",
        "true/false", "false", "plugins:\n    skip_scraper: false", RELOAD,
    ),
    "passthrough_dir": FieldDoc(
        "透传路由目录", "一条路由一个 yaml 文件的目录。",
        "路径", "data/passthrough", "passthrough_dir: data/passthrough", RESTART,
    ),
}

_SCOPES = {"platform": FIELD_DOCS, "model": FIELD_DOCS, "audit": AUDIT_DOCS, "passthrough": {}}
_SCOPES["runtime"] = RUNTIME_DOCS


PASSTHROUGH_DOCS: Dict[str, FieldDoc] = {
    "description": FieldDoc(
        "备注说明",
        "只用来写人看的备注，不参与转发。",
        "字符串", "空", 'description: "Memory worker 图片生成入口"', RELOAD,
        "适合记录调用方、用途、负责人等；管理台会原样展示。",
    ),
    "enabled": FieldDoc(
        "是否启用透传",
        "关掉后这个前缀不再转发，请求会落到 404。",
        "true/false", "true", "enabled: false", RELOAD,
    ),
    "prefix": FieldDoc(
        "对外前缀",
        "客户端访问这个前缀下的路径，剩余部分原样拼到 upstream 后面。",
        "以 /proxy/ 开头的路径", "不写默认 /proxy/<路由名>",
        "prefix: \"/proxy/example-service\"", RELOAD,
        "必须 /proxy/ 开头，且不能与其它透传路由重复；这样可以避开 /v1、/admin 等内置接口。",
    ),
    "upstream": FieldDoc(
        "上游基地址",
        "透传请求的目标基地址；剩余路径与查询串会拼在它后面。",
        "http(s) URL", "必填；缺失时该路由被跳过",
        "upstream: \"https://api.example.com/v1\"", RELOAD,
        "不会跟随上游重定向；上游返回的 3xx 会原样交给客户端。",
    ),
    "apiKey": FieldDoc(
        "上游密钥",
        "替换客户端 Authorization 的密钥来源；客户端密钥永远不会被转发到上游。",
        "字符串或 ${ENV_VAR} 占位符", "不写则不带上游鉴权（并给 warning）",
        "apiKey: \"${EXAMPLE_PLATFORM_API_KEY}\"", RELOAD,
        "只认 yaml 里写的 ${VAR} 或 ${secret:NAME}，不按路由名猜环境变量；管理台只显示引用了哪个变量、是否已设置。",
    ),
    "auth_header": FieldDoc(
        "鉴权头名称",
        "把配置的上游密钥写进哪个请求头；同一个头里的客户端取值会被替换掉。",
        "HTTP 头名称", "Authorization", "auth_header: \"x-api-key\"", RELOAD,
    ),
    "auth_prefix": FieldDoc(
        "鉴权头前缀",
        "密钥值前面的前缀，例如 Bearer 加一个空格。",
        "字符串（可为空）", "Bearer ", "auth_prefix: \"\"", RELOAD,
        "用 x-api-key 这类头时通常设成空串。",
    ),
    "timeout": FieldDoc(
        "总超时",
        "等待上游响应与读取响应体的时间预算；SSE 按相邻两次读数据的间隔计算。",
        "秒（可小数）", "300 秒", "timeout: 600", RELOAD,
        "超时返回 504 并记一条失败审计。",
    ),
    "connect_timeout": FieldDoc(
        "连接超时",
        "只覆盖建立连接（DNS + TCP + TLS）这一段。",
        "秒（可小数）", "10 秒", "connect_timeout: 5", RELOAD,
    ),
    "body_limit": FieldDoc(
        "请求体上限",
        "允许缓存的请求体最大字节数，超过直接 413。",
        "字节（整数）", "16MB", "body_limit: 33554432", RELOAD,
        "有 body 维度时请求体一定会被缓存；没有 body 维度时也走同一上限，避免大文件撑爆内存。",
    ),
    "forward_headers": FieldDoc(
        "转发请求头白名单",
        "除了默认的 accept/content-type/user-agent 等，额外放行哪些客户端请求头。",
        "字符串列表", "只放行默认白名单", "forward_headers: [\"x-request-id\"]", RELOAD,
        "Authorization、Cookie、Host 等头永远不会转发；上游鉴权统一由 apiKey 决定。",
    ),
    "extra_headers": FieldDoc(
        "附加请求头",
        "每次转发都固定加到上游请求上的头。",
        "键值对", "空", "extra_headers:\n  X-API-Version: \"2026-01-01\"", RELOAD,
    ),
    "dimensions": FieldDoc(
        "汇总维度",
        "从请求里提取参数，写进审计的 dimensions，并进入永久维度日汇总。",
        "键值对：维度名 -> body./query./header./path. 表达式",
        "空（只记录标准维度）",
        "dimensions:\n  model: \"body.model\"\n  size: \"body.size\"", RELOAD,
        "键名就是查询时的分组名；标准键 platform/model/model_id/selector 可覆盖默认值。",
    ),
}

AGENT_DOCS: Dict[str, FieldDoc] = {
    "enabled": FieldDoc(
        "启用 Agent",
        "关闭后 /admin/agent/* 的对话与工具仍可见，但不会再调用模型。",
        "true / false", "true", "agent:\n  enabled: true", RELOAD,
    ),
    "model": FieldDoc(
        "Agent 模型",
        "Agent 自身使用的模型选择器，支持别名、平台、platform|model 与裸模型名。",
        "选择器字符串", "优先别名 agent，其次 bootstrap 平台", "agent:\n  model: \"agent\"", RELOAD,
        "找不到时回退到 bootstrap 选择器，并在对话里提示。",
    ),
    "system_prompt": FieldDoc(
        "系统提示覆盖",
        "完全替换内置的系统提示；留空使用内置提示。",
        "字符串", "空", "agent:\n  system_prompt: \"你是数据源助手\"", RELOAD,
        "覆盖后内置的工具规则不再注入，请自行保留安全约束。",
    ),
}

_SCOPES["passthrough"] = PASSTHROUGH_DOCS
_SCOPES["agent"] = AGENT_DOCS


def doc_for(field: str, scope: str = "platform") -> Dict[str, Any]:
    """
    取一个字段的说明；没有说明的字段返回空 dict（界面不会显示假文档）

    取值选项转成 list：字典要同时喂给接口 JSON 与命令行 --json，
    tuple 在一边是 ()、在另一边是 []，会让「两边必须同一份」的测试对不上。
    """
    entry = _SCOPES.get(scope, FIELD_DOCS).get(field)
    if not entry:
        return {}
    document = asdict(entry)
    document["values"] = list(document["values"])
    return document


def docs_for(fields: List[str], scope: str = "platform") -> Dict[str, Dict[str, Any]]:
    """给一批字段名取说明，供 /admin/config/schema 一次性返回"""
    result: Dict[str, Dict[str, Any]] = {}
    for field in fields:
        entry = doc_for(field, scope)
        if entry:
            result[field] = entry
    return result


def documented_fields() -> List[str]:
    """所有已写字典的字段名（测试用它对照白名单）"""
    return sorted(set(FIELD_DOCS) | set(AUDIT_DOCS) | set(PASSTHROUGH_DOCS) | set(AGENT_DOCS))


def enum_fields() -> Dict[str, Dict[str, Any]]:
    """
    取值只有有限几种的字段 → 候选取值

    界面对这些字段渲染下拉框（而不是让人在输入框里猜写法），说明与选项同一份来源。
    """
    result: Dict[str, Dict[str, Any]] = {}
    for table in (FIELD_DOCS, AUDIT_DOCS, AGENT_DOCS):
        for field, doc in table.items():
            if doc.values:
                result[field] = {"values": list(doc.values), "allow_none": doc.allow_none}
    return result


def missing_documentation(fields: List[str]) -> List[str]:
    """哪些字段还没有说明（测试用它保证界面不会出现「能改但没解释」的字段）"""
    return [
        field for field in fields
        if field not in FIELD_DOCS and field not in AUDIT_DOCS
        and field not in PASSTHROUGH_DOCS and field not in AGENT_DOCS
    ]
