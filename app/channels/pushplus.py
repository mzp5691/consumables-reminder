"""PushPlus 主通道：POST https://www.pushplus.plus/send，业务 code=200 为成功。"""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from app.channels.base import SendResult, classify_business_code, failure_result, success_result
from app.engine.registry import register_channel

logger = logging.getLogger(__name__)

PUSHPLUS_URL = "https://www.pushplus.plus/send"
PUSHPLUS_SUCCESS_CODES = {200}
# PushPlus 文档定义的鉴权/配置类错误码（如 903 用户令牌不正确）——直接 config_error 不重试
PUSHPLUS_CONFIG_ERROR_CODES = {900, 901, 903, 906, 907}
REQUEST_TIMEOUT = 15.0

_TAG_RE = re.compile(r"<[^>]+>")


@register_channel("pushplus")
class PushPlusChannel:
    """主通道。config: {"token": "..."}；target = 群组编码（topic）。"""

    def __init__(self, config: dict[str, Any]) -> None:
        self.token = str(config.get("token", "") or "")
        self.template = str(config.get("template", "html") or "html")

    def send(self, recipient: str, content: str) -> SendResult:
        if not self.token:
            return failure_result("config_error", "pushplus token 未配置")
        title = _TAG_RE.sub("", content).strip().splitlines()
        title_text = title[0][:100] if title else "耗材到期提醒"
        payload: dict[str, Any] = {
            "token": self.token,
            "title": title_text,
            "content": content,
            "template": self.template,
        }
        if recipient:
            payload["topic"] = recipient
        return _post_and_classify(PUSHPLUS_URL, payload)

    def test_connection(self) -> SendResult:
        from app.engine.renderer import render_test_message

        from app.utils.timeutil import format_datetime, now_utc

        content = render_test_message(format_datetime(now_utc()), "通道测试")
        return self.send("", content)


def _post_and_classify(url: str, payload: dict[str, Any]) -> SendResult:
    try:
        resp = httpx.post(url, json=payload, timeout=REQUEST_TIMEOUT)
    except httpx.HTTPError as exc:
        logger.warning("event=channel_network_error url=%s error=%s", url, exc)
        return failure_result("network", str(exc))
    # HTTP 层错误：尝试解析业务 body，无 body 则按网络错误处理
    data: dict[str, Any] = {}
    try:
        data = resp.json()
    except ValueError:
        pass
    if resp.status_code < 200 or resp.status_code >= 300:
        if data:
            kind = classify_business_code(data.get("code"), str(data.get("msg", "")), PUSHPLUS_SUCCESS_CODES)
            if kind:
                return failure_result(kind, f"HTTP {resp.status_code} code={data.get('code')} msg={data.get('msg')}")
        return failure_result("network", f"HTTP {resp.status_code}")
    code = data.get("code")
    if code in PUSHPLUS_SUCCESS_CODES:
        return success_result()
    kind = classify_business_code(
        code, str(data.get("msg", "")), PUSHPLUS_SUCCESS_CODES, PUSHPLUS_CONFIG_ERROR_CODES
    )
    return failure_result(kind or "unknown", f"code={code} msg={data.get('msg', '')}")
