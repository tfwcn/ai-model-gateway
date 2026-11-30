"""NVIDIA API 平台插件 - 动态获取可用免费模型列表"""

import asyncio
import aiohttp
import logging
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
import json
import time
from datetime import datetime, timezone

from openai_proxy.utils.error_classifier import ErrorClassifier, ErrorType
from openai_proxy.core.base_plugin import BasePlugin
from openai_proxy.scraper.nvidia import NVIDIAModelScraper
from openai_proxy.model.cache import ModelCacheManager
from openai_proxy.scraper.scheduled import ScheduledScraper
from openai_proxy.model.capability.cache import CapabilityCacheManager
from openai_proxy.model.capability.tester import ToolCapabilityTester

logger = logging.getLogger(__name__)


@dataclass
class NVIDIAModel:
    """NVIDIA 模型信息"""
    model_id: str
    model_name: str
    context_window: Optional[int] = None
    capabilities: List[str] = None

    def __post_init__(self):
        if self.capabilities is None:
            self.capabilities = ["text"]


class NVIDIAPlugin(BasePlugin):
    """NVIDIA API 平台插件"""

    PLUGIN_CLASS = "NVIDIAPlugin"
    plugin_id = "nvidia"
    plugin_api = 1
    kind = "scrape"
    requires_api_key = True
    requires_base_url = True

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        cache_ttl: int = 3600,
        use_api: bool = True,
        plugin_config: Optional[Dict[str, Any]] = None,
        **kwargs
    ):
        """
        初始化 NVIDIA 插件

        Args:
            api_key: API 密钥，由平台配置传入
            base_url: API 基础URL，如果为 None 则使用默认值
            cache_ttl: 缓存有效期（秒），默认3600秒（1小时）
            use_api: 是否优先使用官方 API 获取模型，默认True
            plugin_config: 插件配置字典，包含 args 等配置项
            **kwargs: 其他插件特定参数（保留用于向后兼容）
        """
        # 设置默认值
        if base_url is None:
            base_url = "https://integrate.api.nvidia.com/v1"

        # 调用父类初始化
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            cache_ttl=cache_ttl,
            plugin_config=plugin_config,
            **kwargs
        )

        if not self.api_key:
            logger.warning("NVIDIA API 密钥未配置，插件将无法工作")

        # 是否优先使用官方 API 获取模型（网页爬虫作为降级方案）
        # 注意：NVIDIA 的 /v1/models 接口不区分免费与付费模型，
        # 免费模型只能通过 build.nvidia.com 的 "Free Endpoint" 过滤器识别。
        # 因此 NVIDIA 必须使用网页爬虫获取免费模型，API 客户端不适用于此。
        self.use_api = False

        # 爬虫配置参数 - 使用统一的 get_plugin_arg 方法
        self.free_model_count = self.get_plugin_arg('free_model_count', 10)
        configured_cache = self.get_plugin_arg('cache_file', '')
        if not configured_cache or configured_cache == 'data/nvidia_free_models.json':
            self.cache_file = self.plugin_cache_path('models.json', 'data/nvidia_free_models.json')
        else:
            self.cache_file = configured_cache
        self.scraper_timeout = self.get_plugin_arg('scraper_timeout', 60)
        self.headless = self.get_plugin_arg('headless', True)
        self.schedule_cron = self.get_plugin_arg('schedule_cron', '0 2 * * *')
        self.enable_scheduled_task = self.get_plugin_arg('enable_scheduled_task', True)
        self.scrape_url = self.get_plugin_arg('scrape_url', None)  # 可选的自定义爬虫URL

        # 验证和修正配置参数
        self._validate_scraper_config()

        # 工具调用能力测试配置 - 使用统一的 get_plugin_arg 方法
        self.enable_tool_capability_test = self.get_plugin_arg('enable_tool_capability_test', True)
        self.max_concurrent_tests = self.get_plugin_arg('max_concurrent_tests', 10)
        self.test_timeout_seconds = self.get_plugin_arg('test_timeout_seconds', 5)

        # 初始化缓存管理器
        self.cache_manager = ModelCacheManager(cache_file=self.cache_file)
        
        # 初始化工具调用能力缓存管理器
        configured_capability_cache = self.get_plugin_arg('capability_cache_file', '')
        if not configured_capability_cache or configured_capability_cache == 'data/tool_capability.json':
            capability_cache_file = self.plugin_cache_path('tool_capability.json', 'data/tool_capability.json')
        else:
            capability_cache_file = configured_capability_cache
        self.capability_cache = CapabilityCacheManager(cache_file=capability_cache_file)
        
        # 初始化工具调用能力测试器
        if self.api_key:
            self.capability_tester = ToolCapabilityTester(
                base_url=self.base_url,
                api_key=self.api_key,
                timeout=self.test_timeout_seconds
            )
        else:
            self.capability_tester = None
            logger.warning("API 密钥未配置，工具调用能力测试将不可用")

        # 初始化爬虫和调度器（始终启用）
        self.scraper: Optional[NVIDIAModelScraper] = None
        self.scheduler: Optional[ScheduledScraper] = None

        # 标记是否已完成首次爬虫任务
        self.initial_scrape_completed: bool = False

        self._init_scraper()
        if self.enable_scheduled_task:
            self._init_scheduler()

    def _validate_scraper_config(self) -> None:
        """验证和修正爬虫配置参数"""
        # 验证 free_model_count 范围
        if not isinstance(self.free_model_count, int) or self.free_model_count < 1:
            logger.warning(f"free_model_count 无效 ({self.free_model_count})，使用默认值 10")
            self.free_model_count = 10
        elif self.free_model_count > 100:
            logger.warning(f"free_model_count 过大 ({self.free_model_count})，限制为 100")
            self.free_model_count = 100

        # 验证 timeout 范围
        if not isinstance(self.scraper_timeout, (int, float)) or self.scraper_timeout < 10:
            logger.warning(f"scraper_timeout 无效 ({self.scraper_timeout})，使用默认值 60")
            self.scraper_timeout = 60
        elif self.scraper_timeout > 300:
            logger.warning(f"scraper_timeout 过大 ({self.scraper_timeout})，限制为 300")
            self.scraper_timeout = 300

        logger.debug(
            f"爬虫配置: count={self.free_model_count}, "
            f"timeout={self.scraper_timeout}s, headless={self.headless}"
        )

    def _init_scraper(self) -> None:
        """初始化NVIDIA模型爬虫（始终启用）"""
        try:
            # 验证 scrape_url 是否配置
            if not self.scrape_url:
                raise ValueError("scrape_url 是必填参数，请在 models.yaml 中配置")

            logger.info(f"✓ 使用配置的爬虫URL: {self.scrape_url}")

            self.scraper = NVIDIAModelScraper(
                scrape_url=self.scrape_url,
                free_model_count=self.free_model_count,
                timeout=self.scraper_timeout,
                headless=self.headless
            )
            logger.info(f"✓ NVIDIA网页爬虫已初始化 (free_model_count={self.free_model_count})")
        except Exception as e:
            logger.error(f"初始化爬虫失败: {e}")
            raise

    def _init_scheduler(self) -> None:
        """初始化定时任务调度器"""
        try:
            async def scrape_task():
                """包装爬虫任务"""
                await self._run_scraper_and_cache()

            self.scheduler = ScheduledScraper(
                scrape_func=scrape_task,
                cron_expression=self.schedule_cron,
                run_on_start=True,
                timezone="Asia/Shanghai"
            )
            logger.info(f"✓ 定时调度器已初始化 (cron='{self.schedule_cron}')")
        except Exception as e:
            logger.error(f"初始化调度器失败: {e}")

    async def _run_scraper_and_cache(self) -> None:
        """执行模型获取并缓存结果"""
        if not self.scraper:
            logger.warning("爬虫未初始化")
            return

        try:
            logger.info("开始执行爬虫任务...")
            models = await self.scraper.scrape()

            if models:
                # 保存至缓存
                metadata = {
                    "fetch_time": time.time(),
                    "total_count": len(models),
                    "returned_count": len(models),
                    "source": "api_filter"
                }

                success = self.cache_manager.save(
                    models=models,
                    metadata=metadata,
                    success=True
                )

                if success:
                    logger.info(f"✓ 爬虫任务完成，缓存 {len(models)} 个模型")
                    # 标记首次爬虫已完成
                    if not self.initial_scrape_completed:
                        self.initial_scrape_completed = True
                        logger.info("✓ 首次爬虫任务完成，后续将使用最新数据")
                else:
                    logger.error("✗ 保存缓存失败")
            else:
                logger.warning("爬虫返回空结果")

        except Exception as e:
            error_msg = f"爬虫任务异常: {type(e).__name__}: {e}"
            logger.error(error_msg, exc_info=True)

            # 记录错误
            self.cache_manager.save(
                models=[],
                metadata={"error": error_msg},
                success=False
            )
            raise

    async def health_check(self, config: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        健康检查

        Args:
            config: 插件配置

        Returns:
            健康检查结果，包含API状态和爬虫状态
        """
        # 基础API健康检查
        if not self.api_key:
            return {
                "status": "unhealthy",
                "error": "API 密钥未配置",
                "response_time_ms": 0,
                "scraper": self.get_scraper_status()
            }

        start_time = time.time()
        try:
            async with aiohttp.ClientSession() as session:
                headers = {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "openai-proxy-plugin/1.0"
                }

                # 简单的健康检查 - 尝试获取模型列表
                url = f"{self.base_url}/models"
                async with session.get(url, headers=headers, timeout=10) as response:
                    response_time = (time.time() - start_time) * 1000

                    health_status = {
                        "status": "healthy" if response.status == 200 else "unhealthy",
                        "response_time_ms": int(response_time),
                        "last_check": time.time(),
                        "scraper": self.get_scraper_status()
                    }

                    if response.status != 200:
                        error_text = await response.text()
                        health_status["error"] = f"HTTP {response.status}: {error_text}"

                    return health_status

        except asyncio.TimeoutError:
            return {
                "status": "timeout",
                "timeout_ms": 10000,
                "response_time_ms": int((time.time() - start_time) * 1000)
            }
        except Exception as e:
            return {
                "status": "unhealthy",
                "error": str(e),
                "response_time_ms": int((time.time() - start_time) * 1000)
            }

    async def get_models(self, plugin_config: Dict[str, Any] = None) -> List[NVIDIAModel]:
        """
        获取 NVIDIA 免费模型列表

        策略：
        1. 如果首次爬虫已完成：从内存缓存返回最新数据
        2. 如果首次爬虫未完成：返回空列表（等待爬虫完成）

        注意：服务启动时会等待首次爬虫完成，因此正常使用时不会遇到空列表情况

        Args:
            plugin_config: 插件配置字典

        Returns:
            模型列表
        """
        plugin_config = plugin_config or {}

        # 验证配置
        warnings = self._validate_request_config(plugin_config)
        for warning in warnings:
            logger.warning(f"NVIDIA 配置警告: {warning}")

        # 检查是否已完成首次爬虫
        if not self.initial_scrape_completed:
            logger.warning("首次爬虫任务尚未完成，尝试从缓存加载模型...")
            # 尝试从文件缓存加载（作为降级方案）
            if self.cache_manager.is_valid():
                try:
                    cache_data = self.cache_manager.load()
                    if cache_data and cache_data.get('models'):
                        cached_models = cache_data['models']
                        logger.info(f"✓ 从文件缓存加载 {len(cached_models)} 个免费模型")

                        # 转换为 NVIDIAModel 对象
                        models = [
                            NVIDIAModel(
                                model_id=m['model_id'],
                                model_name=m.get('model_name', m['model_id']),
                                capabilities=["text"]
                            )
                            for m in cached_models
                        ]
                        # 应用能力过滤
                        return await self._filter_by_capability(models)
                except Exception as e:
                    logger.error(f"从缓存加载模型失败: {e}")
            
            logger.warning("缓存中没有可用模型，返回空列表")
            return []

        # 从内存缓存获取模型（爬虫完成后已更新到内存）
        if self.models_cache and self.is_cache_valid():
            logger.debug(f"从内存缓存返回 {len(self.models_cache)} 个模型")
            # 应用能力过滤
            return await self._filter_by_capability(self.models_cache)

        # 如果内存缓存不可用，尝试从文件缓存加载（作为降级方案）
        if self.cache_manager.is_valid():
            try:
                cache_data = self.cache_manager.load()
                if cache_data and cache_data.get('models'):
                    cached_models = cache_data['models']
                    logger.info(f"✓ 从文件缓存加载 {len(cached_models)} 个免费模型（降级方案）")

                    # 转换为 NVIDIAModel 对象
                    models = [
                        NVIDIAModel(
                            model_id=m['model_id'],
                            model_name=m.get('model_name', m['model_id']),
                            capabilities=["text"]
                        )
                        for m in cached_models
                    ]

                    # 更新内部缓存
                    self.update_cache(models)
                    # 应用能力过滤
                    return await self._filter_by_capability(models)
            except Exception as e:
                logger.warning(f"从文件缓存加载失败: {e}")

        # 最后的降级方案：返回空列表
        logger.warning("无法获取模型列表，返回空列表")
        return []

    async def _filter_by_capability(self, models: List[NVIDIAModel]) -> List[NVIDIAModel]:
        """
        根据工具调用能力过滤模型列表

        Args:
            models: 原始模型列表

        Returns:
            过滤后的模型列表（只包含支持工具调用的模型）
        """
        # 如果禁用能力测试，返回所有模型
        if not self.enable_tool_capability_test:
            logger.debug("工具调用能力测试已禁用，返回所有模型")
            return models

        # 如果没有测试器，返回所有模型并记录警告
        if not self.capability_tester:
            logger.warning("能力测试器未初始化，跳过能力测试")
            return models

        if not models:
            return models

        logger.info(f"开始对 {len(models)} 个 NVIDIA 模型进行工具调用能力测试")

        # 提取模型 ID 列表
        model_ids = [m.model_id for m in models]

        # 加载现有缓存
        cache_data = self.capability_cache.load() or {"models": {}}
        cached_capabilities = cache_data.get("models", {})

        # 识别需要测试的模型（不在缓存中的）
        untested_model_ids = [mid for mid in model_ids if mid not in cached_capabilities]

        if untested_model_ids:
            logger.info(f"发现 {len(untested_model_ids)} 个未测试的模型，开始测试...")

            # 并行测试新模型
            new_results = await self.capability_tester.test_models_concurrently(
                models=untested_model_ids,
                max_concurrent=self.max_concurrent_tests,
                platform="nvidia"
            )

            # 构建新的能力数据
            new_capabilities = {}
            for model_id, supports_tools in new_results.items():
                new_capabilities[model_id] = {
                    "supports_tools": supports_tools,
                    "tested_at": datetime.now(timezone.utc).isoformat(),
                    "platform": "nvidia"
                }

            # 保存新结果到缓存
            if new_capabilities:
                self.capability_cache.save(new_capabilities, platform="nvidia")

            # 合并缓存
            cached_capabilities.update(new_capabilities)
        else:
            logger.debug(f"所有 {len(model_ids)} 个模型都已在缓存中，跳过测试")

        # 过滤模型：只保留支持工具调用的
        filtered_models = []
        for model in models:
            capability = cached_capabilities.get(model.model_id)
            if capability and capability.get("supports_tools"):
                filtered_models.append(model)
            else:
                logger.debug(f"过滤掉模型: {model.model_id} (不支持工具调用或未测试)")

        logger.info(
            f"能力测试完成: {len(filtered_models)}/{len(models)} 个 NVIDIA 模型支持工具调用"
        )

        return filtered_models

    async def parse_error(self, response_data: Any) -> ErrorType:
        """
        解析错误响应

        Args:
            response_data: 响应数据

        Returns:
            错误类型
        """
        try:
            if isinstance(response_data, dict):
                error_info = response_data.get("error", {})
                if isinstance(error_info, dict):
                    error_message = error_info.get("message", "").lower()

                    # 检查配额相关错误
                    if any(keyword in error_message for keyword in ['quota', 'rate limit', '超出配额']):
                        return ErrorType.QUOTA_EXCEEDED

                    # 检查认证相关错误
                    if any(keyword in error_message for keyword in ['authentication', 'unauthorized', '认证失败']):
                        return ErrorType.AUTH_ERROR

            # 使用通用错误分类
            return ErrorClassifier.classify_by_response(500, str(response_data))

        except Exception:
            return ErrorType.UNKNOWN_ERROR

    async def start_scheduler(self, wait_for_initial: bool = True) -> None:
        """
        启动定时任务调度器

        Args:
            wait_for_initial: 是否等待初始爬虫任务完成，默认True
                             这样可以确保服务启动时使用最新的模型数据

        应在服务启动时调用此方法。
        """
        if self.scheduler:
            try:
                await self.scheduler.start(wait_for_initial=wait_for_initial)
                logger.info("✓ NVIDIA爬虫调度器已启动")
            except Exception as e:
                logger.error(f"启动调度器失败: {e}")
        else:
            logger.debug("调度器未初始化（可能未启用爬虫功能）")

    async def stop_scheduler(self) -> None:
        """
        停止定时任务调度器

        应在服务关闭时调用此方法。
        """
        if self.scheduler:
            try:
                await self.scheduler.stop(wait=True, timeout=5)
                logger.info("✓ NVIDIA爬虫调度器已停止")
            except Exception as e:
                logger.error(f"停止调度器失败: {e}")

    def get_scraper_status(self) -> Dict[str, Any]:
        """
        获取爬虫状态信息

        Returns:
            包含爬虫状态的字典
        """
        status = {
            "cache_valid": self.cache_manager.is_valid(),
            "scheduler_running": False
        }

        if self.scheduler:
            scheduler_status = self.scheduler.get_status()
            status.update({
                "scheduler_running": scheduler_status["running"],
                "last_success": scheduler_status["last_success_time"],
                "consecutive_failures": scheduler_status["consecutive_failures"],
                "success_rate": scheduler_status["success_rate"]
            })

        cache_info = self.cache_manager.get_cache_info()
        status["cache_info"] = cache_info

        return status
