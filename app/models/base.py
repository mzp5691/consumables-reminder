"""SQLAlchemy 基类与公共 Mixin。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.utils.timeutil import now_utc


class Base(DeclarativeBase):
    """全库声明式基类。"""


class TimestampMixin:
    """UTC 时间戳（秒级）。"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: now_utc()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: now_utc(), onupdate=lambda: now_utc()
    )


class SoftDeleteMixin:
    """软删除标记（仅业务表使用）。"""

    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
