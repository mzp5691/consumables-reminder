"""家庭物品 schema（v0.3）：API 请求体 + 按 trigger_type 分支校验 + Excel 行模型。

命名沿用 Consumable（表名/对象类型不改，见 ARCHITECTURE §11.2）；
业务语义为"家里的一个物品"。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.utils.responses import ApiError, CODE_TYPE_MISMATCH
from app.utils.timeutil import (
    TRIGGER_TYPES,
    parse_date_flexible,
)


class ItemBase(BaseModel):
    """物品公共字段（三类型合并的扁平表单）。"""

    name: str = Field(min_length=1, max_length=200)
    category: str = Field(default="其他", max_length=100)
    trigger_type: str = "expiry"
    unit: str | None = Field(default=None, max_length=20)
    remark: str | None = Field(default=None, max_length=500)
    status: str = "in_use"

    # 周期型
    cycle_months: int | None = Field(default=None, ge=1, le=120)
    cycle_days: int | None = Field(default=None, ge=1, le=3650)
    last_replaced_date: date | None = None
    next_due_date: date | None = None

    # 保质期型
    expiry_date: date | None = None

    # 库存型
    current_stock: float | None = Field(default=None, ge=0)
    low_stock_threshold: float | None = Field(default=None, ge=0)

    @field_validator("trigger_type")
    @classmethod
    def _check_trigger_type(cls, v: str) -> str:
        if v not in TRIGGER_TYPES:
            raise ValueError(f"提醒类型非法：{v}")
        return v

    @field_validator("last_replaced_date", "next_due_date", "expiry_date", mode="before")
    @classmethod
    def _parse_date(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        if isinstance(v, date):
            return v
        parsed = parse_date_flexible(v)
        if parsed is None:
            raise ValueError(f"日期格式无法识别: {v}")
        return parsed


class ItemCreate(ItemBase):
    """新增物品请求体。"""


class ItemUpdate(ItemBase):
    """编辑物品请求体。"""


class ItemRow(ItemBase):
    """Excel 导入行模型（家庭物品模板）。"""


class ImportFailure(BaseModel):
    """行级失败原因。"""

    row: int
    reason: str


class ImportResult(BaseModel):
    """Excel 导入结果：任一行失败整批回滚，success=0。"""

    success: int = 0
    failures: list[ImportFailure] = []


class ItemOut(BaseModel):
    """物品响应体（含现算状态标签）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    category: str
    trigger_type: str
    trigger_type_text: str = ""
    unit: str | None = None
    cycle_months: int | None = None
    cycle_days: int | None = None
    last_replaced_date: date | None = None
    next_due_date: date | None = None
    expiry_date: date | None = None
    current_stock: float | None = None
    low_stock_threshold: float | None = None
    status: str = "in_use"
    status_text: str = ""
    last_handled_at: Any = None
    remark: str | None = None
    created_at: Any = None
    updated_at: Any = None
    # 现算字段
    status_label: str = ""
    status_color: str = ""
    status_view: str = ""
    days_left: int | None = None
    overdue_days: int | None = None


def validate_item_branch(payload: "ItemBase") -> None:
    """按 trigger_type 分支校验必填（缺失 -> 1003 必填字段与类型不匹配）。"""
    trigger_type = payload.trigger_type
    if trigger_type == "cycle":
        if payload.last_replaced_date is None:
            raise ApiError(CODE_TYPE_MISMATCH, "周期型必须填写上次更换日期")
        if not payload.cycle_months and not payload.cycle_days:
            raise ApiError(CODE_TYPE_MISMATCH, "周期型必须填写更换周期（月或天）")
        if payload.cycle_months and payload.cycle_days:
            raise ApiError(CODE_TYPE_MISMATCH, "更换周期只能填月或天其中一种")
    elif trigger_type == "expiry":
        if payload.expiry_date is None:
            raise ApiError(CODE_TYPE_MISMATCH, "保质期型必须填写到期日")
    elif trigger_type == "stock":
        if payload.current_stock is None:
            raise ApiError(CODE_TYPE_MISMATCH, "库存型必须填写当前数量")
        if payload.low_stock_threshold is None:
            raise ApiError(CODE_TYPE_MISMATCH, "库存型必须填写提醒阈值")
    else:
        raise ApiError(CODE_TYPE_MISMATCH, f"提醒类型非法：{trigger_type}")
