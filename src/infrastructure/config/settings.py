"""
统一配置管理模块
使用 Pydantic 进行类型安全的配置管理
"""
try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
    _USING_PYDANTIC_SETTINGS = True
except ImportError:
    from pydantic import BaseSettings
    _USING_PYDANTIC_SETTINGS = False
from pydantic import Field
from typing import Literal, Optional
import os

DEFAULT_TELEGRAM_API_BASE_URL = "https://api.telegram.org"


def _env_field(default, env_name: str, **kwargs):
    if _USING_PYDANTIC_SETTINGS:
        return Field(default, validation_alias=env_name, **kwargs)
    return Field(default, env=env_name, **kwargs)


if _USING_PYDANTIC_SETTINGS:
    class _EnvSettings(BaseSettings):
        model_config = SettingsConfigDict(
            env_file=".env",
            env_file_encoding="utf-8",
            extra="ignore",
            protected_namespaces=(),
            populate_by_name=True,
        )
else:
    class _EnvSettings(BaseSettings):
        class Config:
            env_file = ".env"
            env_file_encoding = "utf-8"
            extra = "ignore"
            protected_namespaces = ()
            populate_by_name = True


class AISettings(_EnvSettings):
    """AI模型配置"""
    api_key: Optional[str] = _env_field(None, "OPENAI_API_KEY")
    base_url: str = _env_field("", "OPENAI_BASE_URL")
    model_name: str = _env_field("", "OPENAI_MODEL_NAME")
    proxy_url: Optional[str] = _env_field(None, "PROXY_URL")
    debug_mode: bool = _env_field(False, "AI_DEBUG_MODE")
    enable_response_format: bool = _env_field(True, "ENABLE_RESPONSE_FORMAT")
    enable_thinking: bool = _env_field(False, "ENABLE_THINKING")
    skip_analysis: bool = _env_field(False, "SKIP_AI_ANALYSIS")

    def is_configured(self) -> bool:
        """检查AI是否已正确配置"""
        return bool(self.base_url and self.model_name)


class NotificationSettings(_EnvSettings):
    """通知服务配置"""
    ntfy_topic_url: Optional[str] = _env_field(None, "NTFY_TOPIC_URL")
    pushplus_token: Optional[str] = _env_field(None, "PUSHPLUS_TOKEN")
    pushplus_topic: Optional[str] = _env_field(None, "PUSHPLUS_TOPIC")
    gotify_url: Optional[str] = _env_field(None, "GOTIFY_URL")
    gotify_token: Optional[str] = _env_field(None, "GOTIFY_TOKEN")
    bark_url: Optional[str] = _env_field(None, "BARK_URL")
    wx_bot_url: Optional[str] = _env_field(None, "WX_BOT_URL")
    telegram_bot_token: Optional[str] = _env_field(None, "TELEGRAM_BOT_TOKEN")
    telegram_chat_id: Optional[str] = _env_field(None, "TELEGRAM_CHAT_ID")
    telegram_api_base_url: Optional[str] = _env_field(
        DEFAULT_TELEGRAM_API_BASE_URL,
        "TELEGRAM_API_BASE_URL",
    )
    webhook_url: Optional[str] = _env_field(None, "WEBHOOK_URL")
    webhook_method: str = _env_field("POST", "WEBHOOK_METHOD")
    webhook_headers: Optional[str] = _env_field(None, "WEBHOOK_HEADERS")
    webhook_content_type: str = _env_field("JSON", "WEBHOOK_CONTENT_TYPE")
    webhook_query_parameters: Optional[str] = _env_field(None, "WEBHOOK_QUERY_PARAMETERS")
    webhook_body: Optional[str] = _env_field(None, "WEBHOOK_BODY")
    pcurl_to_mobile: bool = _env_field(True, "PCURL_TO_MOBILE")

    def has_any_notification_enabled(self) -> bool:
        """检查是否配置了任何通知服务"""
        return any([
            self.ntfy_topic_url,
            self.pushplus_token,
            self.wx_bot_url,
            self.gotify_url and self.gotify_token,
            self.bark_url,
            self.telegram_bot_token and self.telegram_chat_id,
            self.webhook_url
        ])


class ScraperSettings(_EnvSettings):
    """爬虫相关配置"""
    run_headless: bool = _env_field(True, "RUN_HEADLESS")
    login_is_edge: bool = _env_field(False, "LOGIN_IS_EDGE")
    running_in_docker: bool = _env_field(False, "RUNNING_IN_DOCKER")
    state_file: str = _env_field("xianyu_state.json", "STATE_FILE")


class SelectionBridgeSettings(_EnvSettings):
    """8010 监控台到自研选品系统的受限桥接配置。"""

    enabled: bool = _env_field(False, "SELECTION_BRIDGE_ENABLED")
    # S4：控制台选品库/成色报告只读入口。默认关闭；关闭时不访问自研只读接口。
    library_enabled: bool = _env_field(False, "SELECTION_LIBRARY_ENABLED")
    backend_base_url: str = _env_field("", "SELECTION_BRIDGE_BACKEND_BASE_URL")
    source_instance_id: str = _env_field("", "SELECTION_BRIDGE_SOURCE_INSTANCE_ID")
    service_token: Optional[str] = _env_field(None, "SELECTION_BRIDGE_SERVICE_TOKEN")
    allowed_space_ids: str = _env_field("", "SELECTION_BRIDGE_ALLOWED_SPACE_IDS")
    deep_link_origin: str = _env_field("", "SELECTION_BRIDGE_DEEP_LINK_ORIGIN")
    source_timezone: str = _env_field("Asia/Shanghai", "SELECTION_BRIDGE_SOURCE_TIMEZONE")
    connect_timeout_seconds: float = _env_field(3.0, "SELECTION_BRIDGE_CONNECT_TIMEOUT")
    read_timeout_seconds: float = _env_field(10.0, "SELECTION_BRIDGE_READ_TIMEOUT")
    total_timeout_seconds: float = _env_field(15.0, "SELECTION_BRIDGE_TOTAL_TIMEOUT")
    max_rows: int = _env_field(100, "SELECTION_BRIDGE_MAX_ROWS", ge=1, le=100)
    preview_ttl_minutes: int = _env_field(30, "SELECTION_BRIDGE_PREVIEW_TTL_MINUTES", ge=1)
    image_ref_limit: int = _env_field(5, "SELECTION_BRIDGE_IMAGE_REF_LIMIT", ge=0)
    response_body_limit_bytes: int = _env_field(
        2 * 1024 * 1024, "SELECTION_BRIDGE_RESPONSE_BODY_LIMIT_BYTES", ge=1
    )

    def parse_allowed_space_ids(self) -> list[str]:
        seen: list[str] = []
        for raw in self.allowed_space_ids.split(","):
            space_id = raw.strip()
            if space_id and space_id not in seen:
                seen.append(space_id)
        return seen


class WatchlistSettings(_EnvSettings):
    """控制台按商品跟踪配置；默认关闭，开启前不产生任何抓取。"""

    enabled: bool = _env_field(False, "WATCHLIST_ENABLED")
    interval_minutes: int = _env_field(360, "WATCHLIST_INTERVAL_MINUTES", ge=1)
    max_items: int = _env_field(20, "WATCHLIST_MAX_ITEMS", ge=1, le=100)
    min_delay_seconds: float = _env_field(3.0, "WATCHLIST_MIN_DELAY_SECONDS", ge=0)
    max_delay_seconds: float = _env_field(6.0, "WATCHLIST_MAX_DELAY_SECONDS", ge=0)
    max_runtime_seconds: int = _env_field(900, "WATCHLIST_MAX_RUNTIME_SECONDS", ge=1)
    failure_threshold: int = _env_field(3, "WATCHLIST_FAILURE_THRESHOLD", ge=1)
    targets_file: str = _env_field("watch_targets.json", "WATCHLIST_TARGETS_FILE")
    # 闲鱼当前拦截无头浏览器，真实抓取默认使用有头 Chromium（容器部署需虚拟显示）。
    headless: bool = _env_field(False, "WATCHLIST_HEADLESS")

    # S1b：跟踪清单来源。默认 local，开启 self_built 才读取 v2 只读接口。
    source: Literal["local", "self_built"] = _env_field("local", "WATCHLIST_SOURCE")
    backend_base_url: str = _env_field("", "WATCHLIST_BACKEND_BASE_URL")
    service_token: str = _env_field("", "WATCHLIST_SERVICE_TOKEN")
    space_ids: str = _env_field("", "WATCHLIST_SPACE_IDS")
    max_targets: int = _env_field(100, "WATCHLIST_MAX_TARGETS", ge=1, le=500)
    page_size: int = _env_field(20, "WATCHLIST_PAGE_SIZE", ge=1, le=100)
    connect_timeout_seconds: float = _env_field(
        3.0, "WATCHLIST_CONNECT_TIMEOUT", gt=0
    )
    read_timeout_seconds: float = _env_field(10.0, "WATCHLIST_READ_TIMEOUT", gt=0)
    total_timeout_seconds: float = _env_field(15.0, "WATCHLIST_TOTAL_TIMEOUT", gt=0)

    # S2a：观测回写 v2。默认关闭；启用前不产生任何自研写入。
    writeback_enabled: bool = _env_field(False, "WATCHLIST_WRITEBACK_ENABLED")
    writeback_batch_size: int = _env_field(
        20, "WATCHLIST_WRITEBACK_BATCH_SIZE", ge=1, le=50
    )

    # S3b1：已回写观测的图片自动下载与媒体交接。默认关闭；开启前不产生图片外发。
    media_writeback_enabled: bool = _env_field(False, "WATCHLIST_MEDIA_WRITEBACK_ENABLED")
    media_max_items: int = _env_field(12, "WATCHLIST_MEDIA_MAX_ITEMS", ge=1, le=200)
    media_max_attempts: int = _env_field(
        3, "WATCHLIST_MEDIA_MAX_ATTEMPTS", ge=1, le=10
    )
    # 真实 alicdn 连续请求会返回 420：3 秒约 5 张后仍触发，默认放宽到 10 秒。
    media_item_delay_seconds: float = _env_field(
        10.0, "WATCHLIST_MEDIA_ITEM_DELAY_SECONDS", ge=0, le=60
    )

    # S3b2：控制台按 asset_id 的认证展示代理。默认关闭；关闭时不访问自研媒体。
    media_proxy_enabled: bool = _env_field(False, "WATCHLIST_MEDIA_PROXY_ENABLED")

    def parse_space_ids(self) -> list[str]:
        seen: list[str] = []
        for raw in self.space_ids.split(","):
            space_id = raw.strip()
            if space_id and space_id not in seen:
                seen.append(space_id)
        return seen


class AppSettings(_EnvSettings):
    """应用主配置"""
    server_port: int = _env_field(8000, "SERVER_PORT")
    web_username: str = _env_field("admin", "WEB_USERNAME")
    web_password: str = _env_field("admin123", "WEB_PASSWORD")
    web_session_ttl_hours: int = _env_field(12, "WEB_SESSION_TTL_HOURS", ge=1)
    task_log_retention_days: int = _env_field(7, "TASK_LOG_RETENTION_DAYS", ge=1)

    # 文件路径配置
    config_file: str = "config.json"
    image_save_dir: str = "images"
    task_image_dir_prefix: str = "task_images_"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # 创建必要的目录
        os.makedirs(self.image_save_dir, exist_ok=True)


# 全局配置实例（单例模式）
_settings_instance = None

def get_settings() -> AppSettings:
    """获取全局配置实例"""
    global _settings_instance
    if _settings_instance is None:
        _settings_instance = AppSettings()
    return _settings_instance


def reload_settings() -> None:
    """重新加载全局配置实例"""
    global _settings_instance, settings, ai_settings, notification_settings, scraper_settings, selection_bridge_settings, watchlist_settings
    from dotenv import load_dotenv
    from src.infrastructure.config.env_manager import env_manager

    load_dotenv(dotenv_path=env_manager.env_file, override=True)
    _settings_instance = None
    settings = get_settings()
    ai_settings = AISettings()
    notification_settings = NotificationSettings()
    scraper_settings = ScraperSettings()
    selection_bridge_settings = SelectionBridgeSettings()
    watchlist_settings = WatchlistSettings()


# 导出便捷访问的配置实例
settings = get_settings()
ai_settings = AISettings()
notification_settings = NotificationSettings()
scraper_settings = ScraperSettings()
selection_bridge_settings = SelectionBridgeSettings()
watchlist_settings = WatchlistSettings()
