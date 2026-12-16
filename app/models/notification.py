"""通知记录模型：轮次化幂等核心，dedup_key 全局唯一。

v0.3 新增 period_key（轮次锚点）/ event_kind（level/followup）/ followup_seq /
overdue_days，用于按轮次查询与排障；status 增 canceled（发送前复核发现轮次已变）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

STATUS_PENDING = "pending"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
# 发送前复核发现 period_key 已变（用户刚点过"已更换"）-> 取消发送，不计入失败率
STATUS_CANCELED = "canceled"

STATUS_LABELS: dict[str, str] = {
    STATUS_PENDING: "待发送",
    STATUS_SUCCESS: "成功",
    STATUS_FAILED: "失败",
    STATUS_CANCELED: "已取消",
}

BUDGET_FALLBACK_REF = "budget_fallback"

RETRYABLE_ERROR_KINDS = {"network", "rate_limited", "unknown"}

# 事件类型
EVENT_LEVEL = "level"
EVENT_FOLLOWUP = "followup"

EVENT_KIND_LABELS: dict[str, str] = {
    EVENT_LEVEL: "级别提醒",
    EVENT_FOLLOWUP: "追提醒",
}


class Notification(Base, TimestampMixin):
    """每条推送留痕。两阶段铁律：先 INSERT(status=pending) 占位，后发送。"""

    __tablename__ = "notification"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    subject_type: Mapped[str] = mapped_column(String(50), nullable=False)
    subject_id: Mapped[int] = mapped_column(Integer, nullable=False)
    subject_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    rule_id: Mapped[int] = mapped_column(Integer, nullable=False)
    trigger_level: Mapped[int] = mapped_column(Integer, nullable=False)
    event_kind: Mapped[str] = mapped_column(String(10), nullable=False, default=EVENT_LEVEL)
    period_key: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    followup_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    overdue_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dedup_key: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    channel_id: Mapped[int] = mapped_column(Integer, nullable=False)
    target: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    batch_ref: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default=STATUS_PENDING)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("idx_notification_status", "status"),
        Index("idx_notification_rule", "rule_id"),
        Index("idx_notification_subject", "subject_type", "subject_id"),
        Index("idx_notification_period", "period_key"),
    )

    @property
    def round_anchor(self) -> str:
        """兼容别名（v0.3 早期命名），语义同 period_key。"""
        return self.period_key
