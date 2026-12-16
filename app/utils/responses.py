"""统一响应体 {code,data,message} + 错误码常量 + ApiError 异常。"""
from __future__ import annotations

from typing import Any

# 错误码表（ARCHITECTURE §5）
CODE_OK = 0
CODE_PARAM = 1001            # 参数缺失/非法
CODE_EXCEL = 1002            # Excel 格式错误
CODE_TYPE_MISMATCH = 1003    # 必填字段与 trigger_type 不匹配（v0.3）
CODE_NOT_FOUND = 2001        # 对象不存在
CODE_CONFLICT = 2002         # 唯一键冲突（含重复处理）
CODE_RULE_DISABLED = 2003    # 规则未启用
CODE_ACTION_MISMATCH = 2004  # 处理动作与物品类型不匹配（v0.3）
CODE_UNAUTHORIZED = 3001     # 未登录
CODE_FORBIDDEN = 3002        # 无权限
CODE_INTERNAL = 4001         # 内部错误
CODE_CHANNEL_FAIL = 4002     # 通道发送失败


def ok(data: Any = None, message: str = "ok") -> dict[str, Any]:
    """成功响应体。"""
    return {"code": CODE_OK, "data": data, "message": message}


class ApiError(Exception):
    """业务异常：由全局异常处理器转换为统一响应体。"""

    def __init__(self, code: int, message: str, http_status: int = 400, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data

    def to_body(self) -> dict[str, Any]:
        return {"code": self.code, "data": self.data, "message": self.message}


def fail(code: int, message: str, http_status: int = 400, data: Any = None) -> ApiError:
    """快捷抛出业务异常。"""
    return ApiError(code=code, message=message, http_status=http_status, data=data)
