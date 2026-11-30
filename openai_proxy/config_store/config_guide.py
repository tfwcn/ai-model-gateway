"""配置文件本身的结构说明 - 管理台与 CLI 直接展示的「页面即文档」正文

与 field_docs.py 的分工：这里讲结构和生效方式（读一次就够），field_docs.py 讲单个字段。
内容必须与代码一致：改语义时同步改这里，测试 tests/test_config_field_docs.py 会检查段落不缺失。
"""
from typing import Any, Dict, List

SECTIONS: List[Dict[str, str]] = [
    {
        "title": "models.yaml 的顶层段",
        "body": "\n".join([
            "1. runtime：服务级开关与默认值（管理台、接口开关、看门狗、重启、插件目录、迁移等）。",
            "2. agent：Agent 的 enabled / model / system_prompt；不限制轮次与时长，用停止按钮结束。",
            "3. audit：审计与用量统计的设置。",
            "4. passthrough：第三方接口透传。推荐一条路由一个文件放在 data/passthrough/<路由名>.yaml；"
            "对外前缀必须 /proxy/ 开头，剩余路径与查询串原样转发到 upstream。"
            "维度写在 dimensions 里，键名就是汇总时的分组名；description 只用于备注。",
            "5. plugins 与平台段：平台配置优先放插件目录的 platform.yaml；旧写法可以继续写在顶层。"
            "all_aliases 是模型组昵称，不是平台。",
            "既没有 models 也没有 plugin 的平台会在启动时被跳过（预演会警告）。",
        ]),
    },
    {
        "title": "模型条目有两种写法",
        "body": "\n".join([
            '字符串写法 - "model-a"：只声明模型，全部参数继承平台级。',
            "对象写法 - name: model-b 加覆盖字段：只允许覆盖 timeout / weight / enabled / retry_count / "
            "quota_period / connect_timeout / first_chunk_timeout / stream_probe_timeout / enable_tool_call_conversion。",
            "合并规则：平台级先取，条目覆盖再覆盖它。界面里「可覆盖 / 字符串写法」只是当前书写形态的提示，"
            "不是权限：给字符串条目加覆盖会自动升级成对象条目，删掉最后一个覆盖会退回字符串写法，两者都可能带走那行的注释。",
            "有插件时插件灌入的条目在前、静态条目在后（同名时静态覆盖优先），所以静态条目在平台内故障转移顺序更靠后。",
        ]),
    },
    {
        "title": "请求里的 model 可以有四种写法",
        "body": "\n".join([
            'all：所有平台的所有模型（不写 model 时就是这个）。',
            "平台名：该平台的全部模型，逐个尝试一次（靠换模型容错，不用 retry_count）。",
            "平台名|模型名：只试这一个模型，retry_count 只在这里生效；找不到直接 400。",
            "别名：先按别名解析成 selector 的并集。别名优先于同名的平台，所以别名不要跟平台名撞车；"
            "一个模型都没命中返回 400。",
        ]),
    },
    {
        "title": "改动什么时候真正生效",
        "body": "\n".join([
            "热重载做的事：重读 models.yaml、构建一份完整的新配置快照、重建平台与模型表、替换别名表、替换透传路由表、清空 /v1/models 缓存；"
            "连接池、正在进行的流、模型被拉黑的内存状态都保留。",
            "热重载会重建新增/删除的平台与插件实例；插件 args、plugin 注册与平台参数都立即生效。"
            "仍然必须重启的只有 audit 段的每一个字段（audit 只在启动时应用一次）。",
            "runtime: 里的服务级开关在启动时读；平台自己的超时/权重/重试写在 platform.yaml，改完热重载即可。",
            "环境变量只作为部署与测试兜底（例如 CONFIG_WATCH_ENABLED、SERVICE_RESTART_ENABLED）；"
            "日常配置应写在 models.yaml 的 runtime: 段。",
            "默认会监听 models.yaml：手改保存后自动做一次热重载；也可以在 runtime.watcher 里关闭监听，"
            "改为点「进程内重载配置」（或 CLI 重载）手动生效。",
            "网关永不自行重启：需要重启时页面、日志和命令都只提示。",
        ]),
    },
    {
        "title": "注释会被怎样对待",
        "body": "\n".join([
            "只改取值：注释原地不动。",
            "删除条目：摘掉挂在那一行上的注释，并修正其余条目的注释下标（不会串到别的模型上）。",
            "条目写法在字符串与对象之间来回、别名整列表覆盖：附着在这些行上的注释会丢，预演的警告里逐条列出。",
            "配置文件里已有硬错误时，任何写盘都会被拒绝，先修错误。",
        ]),
    },
    {
        "title": "并发保护与回滚",
        "body": "\n".join([
            "每次写请求都带文件版本号（If-Match 或请求体 version）。编辑期间别人（或 CLI）改过 → 409，"
            "界面会刷新成最新配置并清空待提交清单，不会覆盖别人的改动。",
            "写盘前一定先备份旧内容，所以任何一次改动都能回滚；回滚之前当前内容也会再备份一份。",
            "写盘是原子的（加文件锁，临时文件写完再替换），并且会自检：改动前后的注释差异会如实报告。",
        ]),
    },
]


def guide_sections() -> List[Dict[str, Any]]:
    """给接口直接返回的段落列表"""
    return [{"title": item["title"], "body": item["body"]} for item in SECTIONS]
