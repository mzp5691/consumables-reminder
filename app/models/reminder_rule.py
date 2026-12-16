"""提醒规则模型（v0.3：overdue_policy + followup_* 替代 repeat_policy/expire_silence_days）。

规则与物品类型需匹配（cycle/expiry/stock 各一套默认规则）。
"""
from __future__ import annotations

from sqlalchemy import JSON, Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

SCOPE_ALL = "all"
SCOPE_CATEGORY = "category"
SCOPE_SUBJECTS = "subjects"

# 逾期策略（替代 v0.2 的 repeat_policy 两态开关）
OVERDUE_FOLLOWUP = "followup"   # 逾期持续追提醒（周期型默认）
OVERDUE_ONCE = "once"           # 逾期只提醒一次（保质期型默认）
OVERDUE_NONE = "none"           # 不追（库存型默认）
OVERDUE_POLICIES = (OVERDUE_FOLLOWUP, OVERDUE_ONCE, OVERDUE_NONE)
OVERDUE_LABELS: dict[str, str] = {
    OVERDUE_FOLLOWUP: "追提醒（按间隔持续提醒）",
    OVERDUE_ONCE: "只提醒一次",
    OVERDUE_NONE: "不追提醒",
}

# v0.3 家居化消息模板（占位符见 ARCHITECTURE §6.4）
DEFAULT_MESSAGE_TEMPLATE = (
    "【该换了】{name} 还有 {days_left} 天到更换周期（{next_due_date}），可以准备更换了。"
)
DEFAULT_AGGREGATE_TEMPLATE = (
    "【家里这些该处理了】{today}「{rule_name}」共 {total_count} 条："
    "该换了 {due_count} / 快到期 {soon_count} / 该补货 {stock_count}。"
    "明细见清单页，最紧急：{first_lines}"
)

# 按物品类型区分的默认单条模板
DEFAULT_TEMPLATES: dict[str, str] = {
    "cycle": "【该换了】{name} 还有 {days_left} 天到更换周期（{next_due_date}），可以准备更换了。",
    "expiry": "【快到期】{name} 有效期至 {expiry_date}，还剩 {days_left} 天，请尽快使用。",
    "stock": "【该补货】{name} 只剩 {current_stock}{unit}（阈值 {low_stock_threshold}{unit}），该买了。",
}

# 默认提前天数
DEFAULT_ADVANCE_DAYS: dict[str, list[int]] = {
    "cycle": [7, 3, 0],
    "expiry": [30, 7, 0],
    "stock": [0],
}

# 已退役占位符（渲染为空并告警，管理页标黄提示改写）
RETIRED_PLACEHOLDERS = ("batch_no", "location", "owner", "quantity", "sku_code", "spec", "supplier", "has_expiry")


class ReminderRule(Base, TimestampMixin):
    """提醒规则：什么物品、提前多久、追不追、推给谁。"""

    __tablename__ = "reminder_rule"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(50), nullable=False, default="consumable")
    scope_type: Mapped[str] = mapped_column(String(20), nullable=False, default=SCOPE_ALL)
    scope_value: Mapped[list | None] = mapped_column(JSON, nullable=True)
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="cycle")
    advance_days: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    scan_time: Mapped[str] = mapped_column(String(5), nullable=False, default="09:00")
    overdue_policy: Mapped[str] = mapped_column(String(10), nullable=False, default=OVERDUE_FOLLOWUP)
    followup_interval_days: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    followup_max_days: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    aggregate_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    channel_id: Mapped[int] = mapped_column(Integer, nullable=False)
    message_template: Mapped[str] = mapped_column(Text, nullable=False, default=DEFAULT_MESSAGE_TEMPLATE)
    aggregate_template: Mapped[str] = mapped_column(Text, nullable=False, default=DEFAULT_AGGREGATE_TEMPLATE)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # —— v0.2 退役列（保留一版兼容历史数据，代码不再读取，下版删除）——
    repeat_policy: Mapped[str | None] = mapped_column(String(20), nullable=True, default="once")
    expire_silence_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=30)
