"""通知渠道模型：config 敏感字段 Fernet 加密落库。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

CHANNEL_TYPE_PUSHPLUS = "pushplus"
CHANNEL_TYPE_WXPUSHER = "wxpusher"
CHANNEL_TYPE_WECOM_WEBHOOK = "wecom_webhook"
CHANNEL_TYPE_MOCK = "mock"

CHANNEL_TYPE_LABELS: dict[str, str] = {
    CHANNEL_TYPE_PUSHPLUS: "PushPlus（主通道）",
    CHANNEL_TYPE_WXPUSHER: "WxPusher（备通道）",
    CHANNEL_TYPE_WECOM_WEBHOOK: "企业微信群机器人（预留）",
    CHANNEL_TYPE_MOCK: "Mock（测试用，直接成功）",
}


class Channel(Base, TimestampMixin):
    """通道配置。config 为加密 JSON（如 {"token": "..."}）。"""

    __tablename__ = "channel"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    channel_type: Mapped[str] = mapped_column(String(30), nullable=False)
    config: Mapped[str] = mapped_column(Text, nullable=False, default="")
    target: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_test_result: Mapped[str | None] = mapped_column(String(20), nullable=True)
