"""通知渠道 schema。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.channel import CHANNEL_TYPE_LABELS, CHANNEL_TYPE_MOCK, CHANNEL_TYPE_PUSHPLUS, CHANNEL_TYPE_WECOM_WEBHOOK, CHANNEL_TYPE_WXPUSHER


class ChannelIn(BaseModel):
    """通道新增/编辑请求体。config 由服务层加密落库。"""

    name: str = Field(min_length=1, max_length=100)
    channel_type: str
    config: dict[str, Any] = {}
    target: str = Field(default="", max_length=200)
    enabled: bool = True

    @field_validator("channel_type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if v not in CHANNEL_TYPE_LABELS:
            raise ValueError(f"通道类型非法：{v}")
        return v


class ChannelOut(BaseModel):
    """通道响应体（不回传解密后的 config）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    channel_type: str
    channel_type_text: str = ""
    target: str
    enabled: bool
    last_test_at: Any = None
    last_test_result: str | None = None
    today_sent: int = 0
    today_budget: int = 0
    config_keys: list[str] = []


__all__ = [
    "ChannelIn",
    "ChannelOut",
    "CHANNEL_TYPE_MOCK",
    "CHANNEL_TYPE_PUSHPLUS",
    "CHANNEL_TYPE_WXPUSHER",
    "CHANNEL_TYPE_WECOM_WEBHOOK",
]
