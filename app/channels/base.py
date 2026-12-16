"""通道协议基座：Channel 协议 + SendResult + 错误分类四类。"""
from __future__ import annotations

from typing import Any, Literal, Protocol, TypedDict

ErrorKind = Literal["network", "rate_limited", "config_error", "invalid_content", "unknown"]

RETRYABLE_KINDS: set[str] = {"network", "rate_limited", "unknown"}
NON_RETRYABLE_KINDS: set[str] = {"config_error", "invalid_content"}


class SendResult(TypedDict):
    ok: bool
    error_kind: ErrorKind
    raw_error: str | None


def success_result() -> SendResult:
    return {"ok": True, "error_kind": "network", "raw_error": None}


def failure_result(kind: ErrorKind, raw_error: str | None) -> SendResult:
    return {"ok": False, "error_kind": kind, "raw_error": raw_error}


def classify_business_code(
    code: Any,
    msg: str,
    success_codes: set[int],
    config_error_codes: set[int] = frozenset(),
) -> ErrorKind | None:
    """按业务码/文案把第三方失败映射为四类错误之一。

    成功码由各通道自行判定；此处只做失败语义归类（业务码优先于关键词）：
    - code 命中 config_error_codes（如 PushPlus 903 鉴权错）-> config_error
    - token/令牌/appToken/topic 群组无效 -> config_error
    - 限流/频繁 -> rate_limited
    - 内容超长/审核拒收 -> invalid_content
    - 其余 -> unknown
    """
    # ① 业务码映射优先（第三方文档定义的鉴权错误码）
    if config_error_codes and code in config_error_codes:
        return "config_error"
    # ② 关键词归类
    text = f"{code} {msg}".lower()
    if any(k in text for k in ("token", "apptoken", "令牌", "鉴权", "无效", "不存在", "未绑定", "非法", "密钥")):
        return "config_error"
    if any(k in text for k in ("频繁", "限流", "限制", "rate", "超速", "配额")):
        return "rate_limited"
    if any(k in text for k in ("审核", "敏感", "超长", "长度", "内容不合法", "过滤")):
        return "invalid_content"
    return "unknown"


class Channel(Protocol):
    """通道插件协议：注册表键 = channel_type。"""

    channel_type: str

    def __init__(self, config: dict[str, Any]) -> None: ...

    def send(self, recipient: str, content: str) -> SendResult:
        """发送一条消息；recipient 为接收组 target（群组编码/主题 ID 列表 JSON 等）。"""
        ...

    def test_connection(self) -> SendResult:
        """发送一条测试消息，连通性 + 凭据有效性一起验。"""
        ...
