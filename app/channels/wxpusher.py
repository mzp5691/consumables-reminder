"""WxPusher 备通道：POST https://wxpusher.zjiecode.com/api/send/message，code=1000 为成功。"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.channels.base import SendResult, classify_business_code, failure_result, success_result
from app.engine.registry import register_channel

logger = logging.getLogger(__name__)

WXPUSHER_URL = "https://wxpusher.zjiecode.com/api/send/message"
WXPUSHER_SUCCESS_CODES = {1000}
# WxPusher 鉴权/配置类错误码（appToken 缺失/无效/被禁用等）
WXPUSHER_CONFIG_ERROR_CODES = {1001, 1002, 1003, 1004, 1005}
REQUEST_TIMEOUT = 15.0

_TAG_RE = re.compile(r"<[^>]+>")


@register_channel("wxpusher")
class WxpusherChannel:
    """备通道。config: {"app_token": "..."}；target = topicId 的 JSON 数组字符串，如 "[123]"。"""

    def __init__(self, config: dict[str, Any]) -> None:
        self.app_token = str(config.get("app_token", "") or "")
        self.app_url = str(config.get("url", "") or "")

    def send(self, recipient: str, content: str) -> SendResult:
        if not self.app_token:
            return failure_result("config_error", "wxpusher appToken 未配置")
        plain_lines = _TAG_RE.sub("", content).strip().splitlines()
        summary = plain_lines[0][:20] if plain_lines else "耗材到期提醒"
        payload: dict[str, Any] = {
            "appToken": self.app_token,
            "content": content,
            "summary": summary,
            "contentType": 2,  # html
        }
        if self.app_url:
            payload["url"] = self.app_url
        recipient = (recipient or "").strip()
        if recipient:
            try:
                topic_ids = json.loads(recipient)
                if not isinstance(topic_ids, list):
                    topic_ids = [topic_ids]
            except ValueError:
                # 兼容直接填 "123" 或逗号分隔
                topic_ids = [int(x) for x in re.split(r"[,，\s]+", recipient) if x.strip().isdigit()]
            payload["topicIds"] = topic_ids
        return _post_and_classify(WXPUSHER_URL, payload)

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
    data: dict[str, Any] = {}
    try:
        data = resp.json()
    except ValueError:
        pass
    if resp.status_code < 200 or resp.status_code >= 300:
        if data:
            kind = classify_business_code(data.get("code"), str(data.get("msg", "")), WXPUSHER_SUCCESS_CODES)
            if kind:
                return failure_result(kind, f"HTTP {resp.status_code} code={data.get('code')} msg={data.get('msg')}")
        return failure_result("network", f"HTTP {resp.status_code}")
    code = data.get("code")
    if code in WXPUSHER_SUCCESS_CODES:
        return success_result()
    kind = classify_business_code(
        code, str(data.get("msg", "")), WXPUSHER_SUCCESS_CODES, WXPUSHER_CONFIG_ERROR_CODES
    )
    return failure_result(kind or "unknown", f"code={code} msg={data.get('msg', '')}")
