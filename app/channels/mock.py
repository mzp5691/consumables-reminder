"""Mock 通道：无 token 演示/测试用，直接返回成功。"""
from __future__ import annotations

import logging
from typing import Any

from app.channels.base import SendResult, success_result
from app.engine.registry import register_channel

logger = logging.getLogger(__name__)


@register_channel("mock")
class MockChannel:
    """永远成功的假通道：内网演示、pytest、无 token 环境下验证全链路。"""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = dict(config)

    def send(self, recipient: str, content: str) -> SendResult:
        logger.info("event=mock_send recipient=%s content=%s", recipient, content[:100])
        return success_result()

    def test_connection(self) -> SendResult:
        return success_result()
