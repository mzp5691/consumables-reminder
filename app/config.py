"""应用配置：全部配置项唯一出口。

约定：任何模块禁止 os.environ 直读，统一通过 settings.XXX 获取。
"""
from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """系统配置（.env / 环境变量覆盖，extra 允许 CHANNEL_DAILY_BUDGET_<ID> 等动态项）。"""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="allow",
    )

    APP_ENV: str = "dev"
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 8000
    APP_TIMEZONE: str = "Asia/Shanghai"
    APP_SECRET_KEY: str = "change-me-32bytes-please-override-in-prod"
    CONFIG_ENCRYPT_KEY: str = "change-me-fernet-key-please-override"
    DATABASE_URL: str = "sqlite:///data/app.db"
    SESSION_TTL_HOURS: int = 12
    UPLOAD_MAX_MB: int = 5
    IMPORT_MAX_ROWS: int = 10000
    LOG_LEVEL: str = "INFO"
    LOG_DIR: str = "logs"
    NOTIFICATION_RETENTION_DAYS: int = 365
    RETRY_BACKOFF_SECONDS: str = "60,300,900"
    DEFAULT_SCAN_TIME: str = "09:00"
    CHANNEL_DAILY_BUDGET: int = 100
    PUSHPLUS_TOKEN: str = ""
    WXPUSHER_APP_TOKEN: str = ""
    SEND_MIN_INTERVAL_SECONDS: float = 3.0

    @property
    def base_dir(self) -> Path:
        return BASE_DIR

    @property
    def database_url_resolved(self) -> str:
        """将相对 sqlite 路径解析为基于项目根目录的绝对路径。"""
        url = self.DATABASE_URL
        if url.startswith("sqlite:///") and not url.startswith("sqlite:////"):
            # sqlite:///data/app.db -> 相对路径，锚定项目根
            raw = url[len("sqlite:///"):]
            if not Path(raw).is_absolute():
                abs_path = (BASE_DIR / raw).resolve()
                abs_path.parent.mkdir(parents=True, exist_ok=True)
                return f"sqlite:///{abs_path.as_posix()}"
        return url

    @property
    def retry_backoff_list(self) -> list[int]:
        parts = [p.strip() for p in self.RETRY_BACKOFF_SECONDS.split(",") if p.strip()]
        return [int(p) for p in parts] or [60, 300, 900]

    def channel_budget(self, channel_id: int) -> int:
        """单通道每日发送预算；可被 CHANNEL_DAILY_BUDGET_<通道ID> 覆盖。

        动态通道 ID 的环境变量无法预声明，故在此读取 os.environ——
        config.py 是全系统唯一允许接触环境变量的出口，其余模块仍只用 settings.XXX。
        """
        key = f"CHANNEL_DAILY_BUDGET_{channel_id}"
        override = os.environ.get(key)
        if override is None:
            override = getattr(self, key, None)  # 兼容 .env / 初始化注入
        if override is not None:
            try:
                return int(override)
            except (TypeError, ValueError):
                pass
        return self.CHANNEL_DAILY_BUDGET

    @property
    def is_test_env(self) -> bool:
        return self.APP_ENV == "test"


settings = Settings()
