"""家庭物品模型（v0.3：表名 consumable 保留，语义=家里的一个物品）。

判定单元从"批次"改为"物品"；三类型：cycle（周期性更换）/ expiry（保质期）/ stock（库存）。
到期状态一律由 timeutil.compute_item_status 现算，不落库。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import JSON, Date, DateTime, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SoftDeleteMixin, TimestampMixin

# 物品状态（精简：已用尽/已报废合并为 archived）
ITEM_STATUS_IN_USE = "in_use"
ITEM_STATUS_ARCHIVED = "archived"
ITEM_STATUS_DISABLED = "disabled"
ITEM_STATUSES = (ITEM_STATUS_IN_USE, ITEM_STATUS_ARCHIVED, ITEM_STATUS_DISABLED)

STATUS_TEXTS: dict[str, str] = {
    ITEM_STATUS_IN_USE: "在用",
    ITEM_STATUS_ARCHIVED: "已归档",
    ITEM_STATUS_DISABLED: "已停用",
}

# 家用分类（供表单下拉；允许自由填写其他值）
DEFAULT_CATEGORIES = ("净水", "厨房", "清洁", "个护", "药品", "其他")


class Consumable(Base, TimestampMixin, SoftDeleteMixin):
    """家庭物品（原耗材台账）。"""

    __tablename__ = "consumable"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False, default="other")
    unit: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # 提醒类型（三选一）
    trigger_type: Mapped[str] = mapped_column(String(10), nullable=False, default="expiry")

    # 周期型
    cycle_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cycle_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_replaced_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # 保质期型
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # 库存型
    current_stock: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    low_stock_threshold: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default=ITEM_STATUS_IN_USE)
    last_handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    remark: Mapped[str | None] = mapped_column(String(500), nullable=True)
    extras: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(50), nullable=True)

    __table_args__ = (
        Index("idx_consumable_name", "name"),
        Index("idx_consumable_category", "category"),
        Index("idx_consumable_trigger_type", "trigger_type"),
        Index("idx_consumable_next_due", "next_due_date"),
        Index("idx_consumable_expiry", "expiry_date"),
        Index("idx_consumable_status", "status"),
    )
