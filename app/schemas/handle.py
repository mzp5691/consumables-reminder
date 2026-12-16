"""一键处理 schema（v0.3）：动作 + 处理日期 + 备注 + 可选花费/补货数量。"""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import AliasChoices, BaseModel, Field, field_validator

from app.models.replacement_log import (
    ACTION_CONSUMED,
    ACTION_DISCARDED,
    ACTION_REPLACED,
    ACTION_RESTOCKED,
)
from app.utils.timeutil import parse_date_flexible

HANDLE_ACTIONS = (ACTION_REPLACED, ACTION_CONSUMED, ACTION_DISCARDED, ACTION_RESTOCKED)


class HandleRequest(BaseModel):
    """{action, handled_date, note?, cost?, quantity?}。

    cost 兼容旧名 amount（AliasChoices）；
    quantity 仅库存型"已补货"使用：填了就设为该值，不填默认恢复到阈值 2 倍。
    operator 不由请求体传入——一律取当前登录用户（每人一个账号，留痕可追溯）。
    """

    action: str
    handled_date: date
    note: str | None = Field(default=None, max_length=500)
    cost: float | None = Field(
        default=None, ge=0, validation_alias=AliasChoices("cost", "amount")
    )
    quantity: float | None = Field(default=None, ge=0)

    @field_validator("action")
    @classmethod
    def _check_action(cls, v: str) -> str:
        if v not in HANDLE_ACTIONS:
            raise ValueError(f"处理动作非法：{v}")
        return v

    @field_validator("handled_date", mode="before")
    @classmethod
    def _parse_date(cls, v: Any) -> Any:
        if isinstance(v, date):
            return v
        parsed = parse_date_flexible(v)
        if parsed is None:
            raise ValueError(f"处理日期格式无法识别: {v}")
        return parsed


class HandleResult(BaseModel):
    """处理结果：created=false 表示重复提交（幂等命中，不报错不重复计时）。"""

    created: bool = True
    log_id: int | None = None
    action: str = ""
    handled_date: str = ""
    item_id: int = 0
    next_due_date: str | None = None
    new_period_key: str | None = None
    current_stock: float | None = None
    message: str = ""
