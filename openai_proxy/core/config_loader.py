"""
配置加载器 - 负责读取配置文件并构建一份完整的运行时快照

这里不再长期持有配置状态：
- `load_snapshot()` 返回 `ConfigSnapshot`，调用方（ConfigManager）决定何时提交
- `load_config()` 只是取快照里的模型表，保留给只关心模型表的调用方
- `load_platforms_only()` 只返回平台结构，用于启动插件调度器

这样解析失败时不会把当前生效的配置改到一半。
"""
import fnmatch
import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

import yaml

from openai_proxy.core.config_version import normalize_version
from openai_proxy.env_expand import expand_env
from openai_proxy.core.model_entry import ModelEntry
from openai_proxy.core.plugin_manager import PluginManager
from openai_proxy.models import ModelConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConfigSnapshot:
    """一份完整的运行时配置快照

    构建完成后只读；需要变化时由 `ConfigManager` 构建新快照整体替换。
    """

    models: Dict[str, List[ModelConfig]] = field(default_factory=dict)
    all_aliases: Dict[str, List[str]] = field(default_factory=dict)
    audit: Dict[str, Any] = field(default_factory=dict)
    passthrough: Dict[str, Any] = field(default_factory=dict)
    # Agent 设置：顶层 agent: 段；不存在时使用空字典（调用方回退到 bootstrap）
    agent: Dict[str, Any] = field(default_factory=dict)
    # 运行时设置：顶层 runtime: 段（服务级开关与默认值）
    runtime: Dict[str, Any] = field(default_factory=dict)
    # 平台结构（含插件配置）：启动调度器与热重载 reconcile 时使用
    platform_configs: Dict[str, Any] = field(default_factory=dict)
    # 配置结构版本：统一 3 段（如 "2.0.0"）
    config_version: str = "1.0.0"
    # 配置文件内容的哈希，与配置管理接口的 version 语义一致
    version: str = ""

    @property
    def plugin_signature(self) -> Dict[str, Any]:
        """所有平台的 plugin 配置：用于判断插件定义是否发生变化"""
        signature: Dict[str, Any] = {}
        for name, config in self.platform_configs.items():
            plugin = config.get("plugin") if isinstance(config, dict) else None
            signature[name] = plugin
        return signature


class ConfigLoader:
    """配置加载器 - 负责加载和解析配置文件"""

    def __init__(self, config_file: str = "models.yaml", registry=None, secret_store=None):
        self.config_file = config_file
        self.plugin_manager = PluginManager(registry=registry)
        self.secret_store = secret_store

    async def load_snapshot(self) -> ConfigSnapshot:
        """构建一份完整快照（模型、别名、audit、passthrough、平台结构）"""
        return await self._load(load_models=True)

    async def load_config(self) -> Dict[str, List[ModelConfig]]:
        """只取模型表（保留给只需要模型的调用方）"""
        return (await self.load_snapshot()).models

    async def load_platforms_only(self) -> Dict[str, Any]:
        """
        仅加载平台列表（不加载模型）

        用于在爬虫完成前获取平台配置，避免重复加载。

        Returns:
            平台配置字典，键为平台名称，值为平台配置
        """
        return (await self._load(load_models=False)).platform_configs

    async def _load(self, load_models: bool) -> ConfigSnapshot:
        """读取并解析配置，返回快照；任何异常都会向上抛出，由调用方保留旧快照"""
        text, config_data = self._read_config()
        # 读 YAML 时统一展开 ${VAR} / ${VAR:-default}；业务代码只消费展开后的结果
        config_data = expand_env(config_data)

        raw_aliases = config_data.pop("all_aliases", {}) or {}
        # 顶层审计段：不属于平台配置
        raw_audit = config_data.pop("audit", {}) or {}
        # 顶层透传段：同样不是平台配置
        raw_passthrough = config_data.pop("passthrough", {}) or {}
        # Agent 设置段：不属于平台配置
        raw_agent = config_data.pop("agent", {}) or {}
        # 运行时设置段：服务级开关与默认值
        raw_runtime = config_data.pop("runtime", {}) or {}
        # 插件注册段：平台配置内聚在插件目录时，models.yaml 只需要列 code
        raw_plugins = config_data.pop("plugins", None)
        # 配置结构版本：由启动迁移维护
        raw_config_version = config_data.pop("config_version", "1.0.0")

        aliases = self._parse_aliases(raw_aliases)
        audit = raw_audit if isinstance(raw_audit, dict) else {}
        passthrough = self._merge_passthrough(
            raw_passthrough if isinstance(raw_passthrough, dict) else {},
            raw_runtime if isinstance(raw_runtime, dict) else {},
        )
        agent = raw_agent if isinstance(raw_agent, dict) else {}
        runtime = raw_runtime if isinstance(raw_runtime, dict) else {}

        # 平台配置内聚：把插件目录里的 platform 段展开成平台配置
        self._inject_plugin_platforms(config_data, raw_plugins)

        models: Dict[str, List[ModelConfig]] = {}
        platform_configs: Dict[str, Any] = {}

        for platform_name, platform_config in config_data.items():
            if not isinstance(platform_config, dict):
                continue

            base_url = platform_config.get("baseUrl")
            # 解析并替换配置中的环境变量占位符
            config_api_key = platform_config.get("apiKey")
            if isinstance(config_api_key, str):
                resolved_api_key = self._resolve_placeholder(config_api_key)
            else:
                resolved_api_key = config_api_key

            # 密钥只认配置里的 ${ENV} / ${secret:NAME} 占位符，不再按平台名猜环境变量
            api_key = resolved_api_key

            # 检查是否有插件配置
            plugin_config = platform_config.get("plugin")
            if plugin_config is not None and not isinstance(plugin_config, dict):
                logger.warning(f"平台 {platform_name} 的 plugin 配置不是对象，已忽略")
                plugin_config = None
            if plugin_config:
                plugin_config = self._resolve_plugin_values(plugin_config)
            plugin_descriptor = self.plugin_manager.registry.resolve(
                (plugin_config or {}).get("code")
            ) if plugin_config else None
            requires_api_key = (
                plugin_descriptor.manifest.requires_api_key if plugin_descriptor else True
            )
            requires_base_url = (
                plugin_descriptor.manifest.requires_base_url if plugin_descriptor else True
            )
            # 配置里可以显式覆盖 manifest（例如全新数据源在预览阶段先放宽凭据）
            if isinstance(plugin_config, dict):
                requires_api_key = bool(plugin_config.get("requires_api_key", requires_api_key))
                requires_base_url = bool(plugin_config.get("requires_base_url", requires_base_url))
            elif "requires_api_key" in platform_config or "requires_base_url" in platform_config:
                requires_api_key = bool(platform_config.get("requires_api_key", requires_api_key))
                requires_base_url = bool(platform_config.get("requires_base_url", requires_base_url))
            plugin_models_list = []
            static_models_list = []
            model_entries: List[ModelEntry] = []

            if load_models and plugin_config:
                logger.info(f"平台 {platform_name} 检测到插件配置: {plugin_config.get('code')}")
                # 使用插件动态获取模型列表；凭据由平台级配置统一传入
                plugin_models_list = await self.plugin_manager.load_plugin_models(
                    plugin_config,
                    platform_name=platform_name,
                    api_key=api_key,
                    base_url=base_url,
                )
                logger.info(f"平台 {platform_name} 插件返回 {len(plugin_models_list)} 个模型")
                # 获取静态配置的模型列表（如果有），按模型名合并去重（静态覆盖优先）
                static_models_list = platform_config.get("models", [])
                plugin_entries = ModelEntry.parse_all(plugin_models_list)
                static_entries = ModelEntry.parse_all(static_models_list)
                model_entries = ModelEntry.merge(plugin_entries, static_entries)
                logger.info(
                    f"平台 {platform_name} 总共 {len(model_entries)} 个模型 "
                    f"(插件: {len(plugin_entries)}, 静态: {len(static_entries)})"
                )
            elif plugin_config and not load_models:
                # 不加载模型时，也需要创建插件实例（以便后续启动调度器）
                logger.info(f"平台 {platform_name} 检测到插件配置，创建插件实例（不加载模型）")
                # 创建插件实例但不调用 get_models
                await self.plugin_manager.create_plugin_instance(
                    plugin_config,
                    platform_name=platform_name,
                    api_key=api_key,
                    base_url=base_url,
                )
                static_models_list = platform_config.get("models", [])
                model_entries = []
            elif load_models:
                # 使用静态配置的模型列表
                static_models_list = platform_config.get("models", [])
                model_entries = ModelEntry.parse_all(static_models_list)
            else:
                # 不加载模型，只记录平台存在；静态模型列表仍要保留，
                # 否则启动阶段会把只有静态模型的平台误判为「没有模型来源」
                static_models_list = platform_config.get("models", [])
                model_entries = []

            # 应用黑名单过滤
            blacklist = platform_config.get("blacklist", [])
            if blacklist and load_models and model_entries:
                filtered = [
                    entry for entry in model_entries
                    if not any(fnmatch.fnmatch(entry.name, p) for p in blacklist)
                ]
                removed = len(model_entries) - len(filtered)
                if removed > 0:
                    logger.info(f"平台 {platform_name} 黑名单过滤: 移除 {removed} 个模型")
                model_entries = filtered

            timeout = platform_config.get("timeout", 30)
            weight = platform_config.get("weight", 1)
            enabled = platform_config.get("enabled", True)
            quota_period = platform_config.get("quota_period")  # 支持 quota_period 配置
            retry_count = platform_config.get("retry_count", 3)  # 单个模型重试次数
            stream_probe_timeout = platform_config.get("stream_probe_timeout")  # 流式探测超时（可选）
            connect_timeout = platform_config.get("connect_timeout")  # 连接建立超时（可选）
            first_chunk_timeout = platform_config.get("first_chunk_timeout")  # 首块预算（可选）

            # 如果有插件配置且返回了模型，或者静态配置有模型，才添加该平台
            # 注意：如果只有插件配置但返回空列表，仍然添加平台（让定时任务去填充）
            has_plugin = plugin_config is not None
            has_static_models = static_models_list and len(static_models_list) > 0

            # 检查是否是爬虫模式（插件配置中包含 scrape_url）
            is_scraper_mode = False
            if plugin_config:
                plugin_args = plugin_config.get("args", {})
                is_scraper_mode = "scrape_url" in plugin_args
            is_bootstrap = bool(platform_config.get("bootstrap"))

            # 跳过条件：既没有插件也没有静态模型，或者插件要求的连接信息缺失
            # 爬虫模式不需要 API 密钥；插件可通过 manifest 声明不依赖凭据/地址
            if requires_base_url and not base_url:
                logger.warning(f"跳过无效的平台配置（缺少base_url）: {platform_name}")
                continue

            if requires_api_key and not is_scraper_mode and not api_key and not is_bootstrap:
                logger.warning(f"跳过无效的平台配置（缺少api_key）: {platform_name}")
                continue

            # 如果没有任何模型来源，但有插件配置，仍然创建平台（让定时任务填充）
            if not has_plugin and not has_static_models:
                logger.warning(f"跳过无效的平台配置（没有模型来源）: {platform_name}")
                continue

            # 平台结构同时用于「启动调度器」和「判断插件是否变化」
            platform_configs[platform_name] = {
                "baseUrl": base_url,
                "apiKey": api_key,
                "plugin": plugin_config,
                "plugin_source": plugin_descriptor.source if plugin_descriptor else None,
                "plugin_version": plugin_descriptor.version if plugin_descriptor else "",
                "requires_api_key": requires_api_key,
                "requires_base_url": requires_base_url,
                "bootstrap": is_bootstrap,
                "blacklist": blacklist,
                "timeout": timeout,
                "weight": weight,
                "enabled": enabled,
                "quota_period": quota_period,
                "retry_count": retry_count,
                "stream_probe_timeout": stream_probe_timeout,
                "connect_timeout": connect_timeout,
                "first_chunk_timeout": first_chunk_timeout,
            }

            if load_models:
                models[platform_name] = []
                # 平台级默认参数；模型条目可按字段覆盖
                platform_settings = dict(
                    timeout=timeout,
                    weight=weight,
                    enabled=enabled,
                    quota_period=quota_period,
                    retry_count=retry_count,
                    stream_probe_timeout=stream_probe_timeout,
                    connect_timeout=connect_timeout,
                    first_chunk_timeout=first_chunk_timeout,
                )
                for entry in model_entries:
                    settings = {**platform_settings, **entry.overrides}
                    model_config = ModelConfig(
                        name=f"{platform_name}|{entry.name.replace('/', '-')}",
                        api_key=api_key,
                        base_url=base_url,
                        model=entry.name,
                        **settings,
                    )
                    models[platform_name].append(model_config)

        if load_models:
            logger.info(f"成功加载配置文件: {self.config_file}")
            logger.info(f"可用模型组: {list(models.keys())}")
            for platform, platform_models in models.items():
                model_names = [m.name for m in platform_models]
                logger.info(f"平台 [{platform}] 共 {len(platform_models)} 个模型:")
                for index, name in enumerate(model_names, 1):
                    logger.info(f"  {index}. {name}")
            logger.info(f"总计加载 {sum(len(items) for items in models.values())} 个模型")

        config_version = self._parse_config_version(raw_config_version)

        return ConfigSnapshot(
            models=models,
            all_aliases=aliases,
            audit=audit,
            passthrough=passthrough,
            agent=agent,
            runtime=runtime,
            platform_configs=platform_configs,
            config_version=config_version,
            version=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )

    # ---------- 内部 ----------

    def _resolve_placeholder(self, value: str) -> str:
        """先解析密钥库，再解析环境变量占位符"""
        resolved = value
        if self.secret_store is not None:
            resolved = self.secret_store.resolve_placeholders(resolved)
        return self.plugin_manager.resolve_env_vars(resolved)

    def _resolve_plugin_values(self, value: Any) -> Any:
        """递归解析插件配置里的 ${secret:NAME} / ${ENV} 占位符"""
        if isinstance(value, str):
            return self._resolve_placeholder(value)
        if isinstance(value, dict):
            return {key: self._resolve_plugin_values(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._resolve_plugin_values(item) for item in value]
        return value

    def _inject_plugin_platforms(self, platforms: Dict[str, Any], raw_plugins: Any) -> None:
        """把插件目录里的 `platform:` 段展开成平台配置

        models.yaml 支持三种写法：
            plugins: auto
            plugins: [builtin.example-a, dynamic.example-b]
            plugins:
              example-platform:
                code: builtin.example-a
                enabled: false
        """
        if raw_plugins is None:
            return
        registry = self.plugin_manager.registry
        entries: List[Tuple[Any, str, Dict[str, Any]]] = []
        auto_enabled = raw_plugins == "auto" or (
            isinstance(raw_plugins, dict) and raw_plugins.get("auto") is True
        )
        auto_platform_names = set()

        if raw_plugins == "auto":
            entries.extend((None, code, {}) for code in self._auto_plugin_codes(registry))
        elif isinstance(raw_plugins, list):
            entries.extend((None, str(item), {}) for item in raw_plugins if str(item).strip())
        elif isinstance(raw_plugins, dict):
            auto = raw_plugins.get("auto")
            if auto is True:
                entries.extend((None, code, {}) for code in self._auto_plugin_codes(registry))
            for name, value in raw_plugins.items():
                if name == "auto":
                    continue
                if isinstance(value, str):
                    entries.append((name, value, {}))
                elif isinstance(value, dict):
                    code = str(value.get("code") or "").strip()
                    if code:
                        entries.append((name, code, {k: v for k, v in value.items() if k != "code"}))
        else:
            logger.warning("plugins 段必须是 auto / 列表 / 对象，已忽略")
            return

        for platform_key, code, overrides in entries:
            descriptor = registry.resolve(code)
            if descriptor is None and code.startswith("plugin."):
                # 未开启运行时复制时，plugin.<id> 回退到种子 manifest
                descriptor = registry.resolve(f"builtin.{code.split('.', 1)[1]}")
            if descriptor is None:
                logger.warning(f"插件注册失败，无法解析 code: {code}")
                continue
            section = descriptor.manifest.platform or {}
            if not isinstance(section, dict) or not section:
                logger.warning(f"插件 {code} 没有 platform 配置，无法注册平台")
                continue

            platform_name = str(
                platform_key or section.get("name") or descriptor.plugin_id
            ).strip()
            if not platform_name:
                logger.warning(f"插件 {code} 的平台名为空，已跳过")
                continue
            if auto_enabled and platform_key is None:
                auto_platform_names.add(platform_name)
            if platform_name in platforms:
                # auto 发现后再用显式条目覆盖字段（例如临时停用某个平台）
                if platform_name in auto_platform_names and overrides:
                    platforms[platform_name].update(overrides)
                    logger.info(f"插件平台 {platform_name} 已应用显式覆盖")
                else:
                    logger.warning(f"平台 {platform_name} 已存在，插件注册被忽略: {code}")
                continue

            config = dict(section)
            config.pop("name", None)
            section_args = config.pop("args", {}) if isinstance(config.get("args"), dict) else {}
            config.update({k: v for k, v in overrides.items() if k != "code"})
            override_args = config.pop("args", {}) if isinstance(config.get("args"), dict) else {}
            plugin_cache_timeout = config.pop("cache_timeout", None)
            if descriptor.entry_path is None:
                # 配置型插件：没有代码，只贡献静态平台配置。
                # 是否需要凭据优先看 platform.yaml，其次看最小 plugin.yaml 的声明。
                config.setdefault(
                    "requires_api_key",
                    bool(config.pop(
                        "requires_api_key", descriptor.manifest.requires_api_key,
                    )),
                )
                config.setdefault(
                    "requires_base_url",
                    bool(config.pop(
                        "requires_base_url", descriptor.manifest.requires_base_url,
                    )),
                )
            else:
                plugin_config = dict(config.get("plugin") or {}) if isinstance(config.get("plugin"), dict) else {}
                plugin_config.update({
                    "code": code,
                    "version": plugin_config.get("version") or descriptor.version,
                    "requires_api_key": plugin_config.get(
                        "requires_api_key", descriptor.manifest.requires_api_key
                    ),
                    "requires_base_url": plugin_config.get(
                        "requires_base_url", descriptor.manifest.requires_base_url
                    ),
                    "args": {**section_args, **override_args, **(plugin_config.get("args") or {})},
                })
                if plugin_cache_timeout is not None:
                    plugin_config["cache_timeout"] = plugin_cache_timeout
                config["plugin"] = plugin_config
            config.setdefault("models", [])
            config["platform_source"] = "plugin"
            platforms[platform_name] = config
            logger.info(f"已注册插件平台: {platform_name} <- {code}")

    def _merge_passthrough(self, inline: Dict[str, Any], runtime: Dict[str, Any]) -> Dict[str, Any]:
        """合并 models.yaml 的 passthrough 段与 data/passthrough 下的单路由文件

        目录里的同名路由优先，方便逐步从 models.yaml 迁出；
        坏文件只跳过自己，不影响启动。
        """
        merged: Dict[str, Any] = dict(inline)
        merged.update(self._load_passthrough_files(runtime))
        return merged

    def _load_passthrough_files(self, runtime: Dict[str, Any]) -> Dict[str, Any]:
        """读取一条路由一个文件的透传配置"""
        directory = str(runtime.get("passthrough_dir") or "").strip()
        if not directory:
            # 默认跟着配置文件走：测试用临时配置时不会误读仓库里的真实路由
            directory = os.path.join(os.path.dirname(os.path.abspath(self.config_file)), "data", "passthrough")
        if not os.path.isdir(directory):
            return {}

        routes: Dict[str, Any] = {}
        for name in sorted(os.listdir(directory)):
            if name.startswith(".") or not name.endswith((".yaml", ".yml")):
                continue
            path = os.path.join(directory, name)
            route_name = os.path.splitext(name)[0]
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = yaml.safe_load(handle) or {}
                data = expand_env(data)
            except Exception as exc:  # noqa: BLE001 - 单个坏文件不能阻塞启动
                logger.error(f"读取透传路由文件失败，已跳过 {path}: {exc}")
                continue
            if not isinstance(data, dict):
                logger.error(f"透传路由文件必须是对象，已跳过: {path}")
                continue
            declared = str(data.get("name") or "").strip()
            if declared and declared != route_name:
                logger.warning(f"透传路由文件名与 name 不一致，按文件名处理: {path} (name={declared})")
            routes[route_name] = data
        return routes

    @staticmethod
    def _auto_plugin_codes(registry) -> List[str]:
        """自动发现带 platform 段的插件"""
        codes = []
        for code in registry.iter_available_codes():
            descriptor = registry.resolve(code)
            if descriptor is not None and descriptor.manifest.platform:
                codes.append(code)
        return codes

    def _read_config(self) -> Tuple[str, Dict[str, Any]]:
        """读取文件文本与解析结果；文件不存在或格式错误时抛出异常"""
        if not os.path.exists(self.config_file):
            if os.getenv("CONFIG_STRICT_STARTUP", "false").strip().lower() == "true":
                error_msg = f"配置文件不存在: {self.config_file}"
                logger.error(error_msg)
                raise FileNotFoundError(error_msg)
            # 首启场景：允许空配置启动，管理台会弹出「添加第一个平台」
            logger.warning(
                f"配置文件不存在，将以空配置启动: {self.config_file}；"
                "请在管理台添加第一个平台"
            )
            return "", {}

        try:
            with open(self.config_file, "r", encoding="utf-8") as handle:
                text = handle.read()
            if self.config_file.endswith(".yaml") or self.config_file.endswith(".yml"):
                loaded = yaml.safe_load(text)
            else:
                loaded = json.loads(text)
        except Exception as exc:
            logger.error(f"加载配置文件失败: {exc}")
            raise

        return text, loaded if isinstance(loaded, dict) else {}

    @staticmethod
    def _parse_config_version(value: Any) -> str:
        """统一成 3 段版本号；旧写法 2 / 2.0 自动补齐"""
        return normalize_version(value)

    @staticmethod
    def _parse_aliases(raw_aliases: Any) -> Dict[str, List[str]]:
        """别名段的形状归一化：非列表取值直接当作空列表"""
        if not isinstance(raw_aliases, dict):
            return {}
        return {
            key: value if isinstance(value, list) else []
            for key, value in raw_aliases.items()
        }
