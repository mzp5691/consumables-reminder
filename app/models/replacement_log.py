"""更换/处理日志（v0.3 新增）。

唯一索引 (subject_id, action, handled_date) 做"一键处理"按钮级幂等：
双击/网络重试不会产生重复日志，也不会重复重置轮次。

`operator` 必填（每人一个账号，操作留痕可追溯到人）；`cost`/`quantity` 可空。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

# 处理动作
ACTION_REPLACED = "replaced"      # 周期型：已更换
ACTION_CONSUMED = "consumed"      # 保质期型：已用完
ACTION_DISCARDED = "discarded"    # 保质期型：已丢弃
ACTION_RESTOCKED = "restocked"    # 库存型：已补货

ACTION_LABELS: dict[str, str] = {
    ACTION_REPLACED: "已更换",
    ACTION_CONSUMED: "已用完",
    ACTION_DISCARDED: "已丢弃",
    ACTION_RESTOCKED: "已补货",
}

# 各提醒类型允许的动作（动作与类型不匹配 -> 2004）
ALLOWED_ACTIONS: dict[str, tuple[str, ...]] = {
    "cycle": (ACTION_REPLACED,),
    "expiry": (ACTION_CONSUMED, ACTION_DISCARDED),
    "stock": (ACTION_RESTOCKED,),
}


class ReplacementLog(Base):
    """物品处理时间线。旧轮次记录永久保留，禁止删除（审计完整性优先）。"""

    __tablename__ = "replacement_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    subject_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    handled_date: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    operator: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("subject_id", "action", "handled_date", name="uq_replacement_log_action"),
        Index("idx_replacement_log_subject", "subject_id", "handled_date"),
    )

    @property
    def amount(self) -> Decimal | None:
        """兼容别名（v0.3 早期命名），语义同 cost。"""
        return self.cost
