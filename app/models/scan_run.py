"""扫描水位模型：(rule_id, scan_date, trigger_level) 唯一，按天幂等。"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

SOURCE_SCHEDULE = "schedule"
SOURCE_CATCHUP = "catchup"
SOURCE_MANUAL = "manual"

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"


class ScanRun(Base):
    """每规则每自然日每级别的扫描水位。多实例/重跑安全。"""

    __tablename__ = "scan_run"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(Integer, nullable=False)
    scan_date: Mapped[date] = mapped_column(Date, nullable=False)
    trigger_level: Mapped[int] = mapped_column(Integer, nullable=False)
    trigger_source: Mapped[str] = mapped_column(String(20), nullable=False, default=SOURCE_SCHEDULE)
    candidates: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default=STATUS_RUNNING)
    error_detail: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "rule_id", "scan_date", "trigger_level", name="uq_scan_run_rule_date_level"
        ),
    )
