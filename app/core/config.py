"""应用配置：全部从环境变量 / .env 读取，禁止把密钥写进代码。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Ad Helper Qianchuan ERP"
    DEBUG: bool = True

    # 巨量开放平台应用凭证
    OCEANENGINE_APP_ID: str = ""
    OCEANENGINE_SECRET: str = ""
    OCEANENGINE_API_BASE: str = "https://api.oceanengine.com/open_api"

    # MySQL，示例：mysql+pymysql://root:password@127.0.0.1:3306/ad_helper?charset=utf8mb4
    DATABASE_URL: str = "mysql+pymysql://root:123456@127.0.0.1:3306/ad_helper?charset=utf8mb4"

    # 启动时自动建表，方便本地联调
    AUTO_CREATE_TABLES: bool = True

    # OAuth 回调公网地址，必须与巨量后台完全一致
    OAUTH_CALLBACK_URL: str = (
        "https://chuanqian-test.free.idcfengye.com/api/oauth/callback"
    )

    # 千川授权页；留空则按 app_id 自动拼接
    OAUTH_AUTHORIZE_URL: str = ""

    # Redis：ROI 提醒倒计时（默认 DB0）
    REDIS_URL: str = "redis://127.0.0.1:6379/0"

    # Redis：子账户今天/7天/30天数据缓存（默认 DB1）
    REDIS_CACHE_URL: str = "redis://127.0.0.1:6379/1"

    # 子账户消耗并发拉取上限
    DASHBOARD_CONCURRENCY: int = 2

    # 每日 03:00 入库：更低并发、更多重试，尽量把昨天数据写齐
    DAILY_SYNC_CONCURRENCY: int = 1
    DAILY_SYNC_MAX_RETRIES: int = 5
    DAILY_SYNC_RETRY_BASE_SECONDS: float = 3.0
    DAILY_SYNC_PAUSE_SECONDS: float = 2.0

    # 今天 15 分钟刷新：同时从千川页面拉取的账户数
    TODAY_PLAN_CONCURRENCY: int = 8

    # 今天 15 分钟刷新：并发为 1 时，每个账户之间的间隔（秒）
    TODAY_ACCOUNT_PAUSE_SECONDS: float = 0.8

    # 计划与ROI页只抓这些负责人名下的店铺（从店铺名括号里提取）。
    # 逗号分隔，留空表示不限制。人员变动时只改这里，重启服务生效。
    PLAN_OWNERS: str = "陈志永,张晨乐,陈林晟"

    # 开放平台报表类接口（data/get 等）两次请求最小间隔（秒）。官方未公开精确 QPS，现场以 40100 为准调慢。
    OCEAN_REPORT_GAP_SECONDS: float = 0.65

    # 巨量频控后单请求最多再试几次（与 daily_sync 的账户级重试叠加）
    OCEAN_RATE_LIMIT_RETRIES: int = 6

    # token 检查间隔（秒），默认半小时
    DASHBOARD_CACHE_INTERVAL_SECONDS: int = 1800

    # 登录账号在 sys_user 表，密码只存哈希。这里只保留会话签名密钥。
    SESSION_SECRET: str = "change-me-ad-helper-session-secret"
    SESSION_MAX_AGE_SECONDS: int = 60 * 60 * 24 * 7

    @property
    def plan_owners(self) -> list[str]:
        """计划与ROI的负责人白名单；空字符串表示不限制。"""
        return [name.strip() for name in self.PLAN_OWNERS.split(",") if name.strip()]

    @property
    def ocean_ready(self) -> bool:
        return bool(self.OCEANENGINE_APP_ID and self.OCEANENGINE_SECRET)

    @property
    def authorize_url(self) -> str:
        if self.OAUTH_AUTHORIZE_URL.strip():
            return self.OAUTH_AUTHORIZE_URL.strip()
        if not self.OCEANENGINE_APP_ID:
            return ""
        return (
            "https://qianchuan.jinritemai.com/openapi/qc/audit/oauth.html"
            f"?app_id={self.OCEANENGINE_APP_ID}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
