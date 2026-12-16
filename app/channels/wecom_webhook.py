"""企业微信群机器人 Webhook 通道（预留实现，公司日后上企微时启用）。

send: POST config.webhook_url {"msgtype":"text","text":{"content":content}}，errcode=0 成功。
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.channels.base import SendResult, classify_business_code, failure_result, success_result
from app.engine.registry import register_channel

logger = logging.getLogger(__name__)

WECOM_SUCCESS_CODES = {0}
WECOM_CONFIG_ERROR_CODES = {93000, 93001}  # webhook 无效/已过期
REQUEST_TIMEOUT = 15.0


@register_channel("wecom_webhook")
class WecomWebhookChannel:
    """预留第三实现。config: {"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."}。"""

    def __init__(self, config: dict[str, Any]) -> None:
        self.webhook_url = str(config.get("webhook_url", "") or "")

    def send(self, recipient: str, content: str) -> SendResult:
        if not self.webhook_url:
            return failure_result("config_error", "wecom webhook_url 未配置")
        payload = {"msgtype": "text", "text": {"content": content[:2048]}}
        try:
            resp = httpx.post(self.webhook_url, json=payload, timeout=REQUEST_TIMEOUT)
        except httpx.HTTPError as exc:
            logger.warning("event=channel_network_error url=wecom error=%s", exc)
            return failure_result("network", str(exc))
        data: dict[str, Any] = {}
        try:
            data = resp.json()
        except ValueError:
            pass
        if resp.status_code < 200 or resp.status_code >= 300:
            return failure_result("network", f"HTTP {resp.status_code}")
        code = data.get("errcode", 0)
        if code in WECOM_SUCCESS_CODES:
            return success_result()
        kind = classify_business_code(
            code, str(data.get("errmsg", "")), WECOM_SUCCESS_CODES, WECOM_CONFIG_ERROR_CODES
        )
        return failure_result(kind or "unknown", f"errcode={code} errmsg={data.get('errmsg', '')}")

    def test_connection(self) -> SendResult:
        from app.engine.renderer import render_test_message
        from app.utils.timeutil import format_datetime, now_utc

        content = render_test_message(format_datetime(now_utc()), "通道测试")
        return self.send("", content)
