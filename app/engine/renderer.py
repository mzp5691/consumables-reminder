"""消息渲染器（v0.3 家居化）：{占位符} 渲染，未知/退役占位符替换为空串并告警。"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

from app.engine.subject import ReminderSubject
from app.models.notification import EVENT_FOLLOWUP
from app.models.reminder_rule import RETIRED_PLACEHOLDERS, ReminderRule
from app.utils.timeutil import (
    TRIGGER_CYCLE,
    TRIGGER_EXPIRY,
    TRIGGER_STOCK,
    compute_item_status,
    days_left,
    fmt_qty,
    format_date,
)

logger = logging.getLogger(__name__)

# 追提醒/过期文案（§6.4 家居化模板）
TEMPLATE_FOLLOWUP_CYCLE = (
    "【已超期】{name} 已超过更换时间 {overdue_days} 天，换好后点一下"
    "「已更换」就会自动重新计时。"
)
TEMPLATE_OVERDUE_EXPIRY = (
    "【已过期】{name} 有效期至 {expiry_date}，已过期 {overdue_days} 天，"
    "确认用完/丢弃后不再提醒。"
)
TEMPLATE_TEST = "【用品管家】通道测试成功。时间：{now}，通道：{channel_name}。收到本条说明 token 与群组/主题配置正常。"


class _SafeDict(dict):
    """未知占位符 -> 空串；退役占位符单独告警（便于迁移核对）。"""

    def __missing__(self, key: str) -> str:
        if key in RETIRED_PLACEHOLDERS:
            logger.warning("event=retired_placeholder placeholder=%s", key)
        else:
            logger.warning("event=template_unknown_placeholder placeholder=%s", key)
        return ""


def _format(template: str, context: dict[str, Any]) -> str:
    try:
        return template.format_map(_SafeDict(context))
    except (ValueError, IndexError):
        logger.warning("event=template_render_error template=%s", template[:100])
        return template


def build_single_context(
    subject: ReminderSubject,
    rule: ReminderRule,
    today: date,
    overdue_days: int | None = None,
    followup_seq: int | None = None,
) -> dict[str, Any]:
    """单条消息上下文：subject 基本字段 -> metric 透传 -> 系统变量。"""
    metric = subject.metric or {}
    status = compute_item_status(_StatusProbe(subject, today), today)
    dl = days_left(subject.due_date, today) if subject.due_date else None
    context: dict[str, Any] = {
        "name": subject.title,
        "title": subject.title,
        "subject_id": subject.subject_id,
        "trigger_type": subject.trigger_type,
        "category": metric.get("category", ""),
        "due_date": format_date(subject.due_date),
        "next_due_date": metric.get("next_due_date", "") or format_date(subject.due_date),
        "expiry_date": metric.get("expiry_date", ""),
        "last_replaced_date": metric.get("last_replaced_date", ""),
        "days_left": dl if dl is not None else "",
        "overdue_days": overdue_days if overdue_days is not None else 0,
        "followup_seq": followup_seq if followup_seq is not None else "",
        "current_stock": fmt_qty(metric.get("current_stock")),
        "low_stock_threshold": fmt_qty(metric.get("low_stock_threshold")),
        "unit": metric.get("unit", ""),
        "status_text": metric.get("status_text", ""),
        "status_label": status.label,
        "today": format_date(today),
        "rule_name": rule.name,
        "total_count": 1,
    }
    context.update(subject.extras or {})
    return context


class _StatusProbe:
    """把 ReminderSubject 适配为 compute_item_status 可读的鸭子对象。"""

    def __init__(self, subject: ReminderSubject, today: date) -> None:
        self.trigger_type = subject.trigger_type
        self.status = subject.status
        self.next_due_date = subject.due_date if subject.trigger_type == TRIGGER_CYCLE else None
        self.expiry_date = subject.due_date if subject.trigger_type == TRIGGER_EXPIRY else None
        self.current_stock = subject.metric.get("current_stock")
        self.low_stock_threshold = subject.metric.get("low_stock_threshold")
        self.unit = subject.metric.get("unit", "")


def pick_template(rule: ReminderRule, event_kind: str) -> str:
    """按事件选模板：追提醒用内置文案，级别提醒用规则自定义模板。"""
    if event_kind == EVENT_FOLLOWUP:
        if (rule.trigger_type or "") == TRIGGER_CYCLE:
            return TEMPLATE_FOLLOWUP_CYCLE
        if (rule.trigger_type or "") == TRIGGER_EXPIRY:
            return TEMPLATE_OVERDUE_EXPIRY
    return rule.message_template


def render_single(
    template: str,
    subject: ReminderSubject,
    rule: ReminderRule,
    today: date,
    overdue_days: int | None = None,
    followup_seq: int | None = None,
) -> str:
    """渲染单条消息。"""
    return _format(
        template, build_single_context(subject, rule, today, overdue_days, followup_seq)
    )


def _summary_line(subject: ReminderSubject, today: date) -> str:
    status = compute_item_status(_StatusProbe(subject, today), today)
    return f"· {subject.title} {status.label}"


def build_aggregate_context(
    subjects: list[ReminderSubject], rule: ReminderRule, today: date, top_n: int = 3
) -> dict[str, Any]:
    """聚合上下文：三卡口径统计 + 最紧急前 N 条。"""
    due = soon = stock = 0
    lines: list[str] = []
    ordered: list[tuple[int, ReminderSubject]] = []
    for subject in subjects:
        probe = _StatusProbe(subject, today)
        status = compute_item_status(probe, today)
        if status.view == "due":
            due += 1
            ordered.append((-1000 + (status.overdue_days or 0) * -1, subject))
        elif status.view == "soon":
            soon += 1
            ordered.append((status.days_left or 0, subject))
        elif status.view == "stock":
            stock += 1
            ordered.append((0, subject))
    ordered.sort(key=lambda pair: pair[0])
    for _, subject in ordered[:top_n]:
        lines.append(_summary_line(subject, today))
    return {
        "today": format_date(today),
        "rule_name": rule.name,
        "total_count": len(subjects),
        "due_count": due,
        "soon_count": soon,
        "stock_count": stock,
        "first_lines": "<br/>".join(lines),
        "first_line": lines[0].lstrip("· ") if lines else "",
    }


def render_aggregate(
    template: str, subjects: list[ReminderSubject], rule: ReminderRule, today: date
) -> str:
    """渲染聚合汇总消息。"""
    return _format(template, build_aggregate_context(subjects, rule, today))


def render_test_message(now_text: str, channel_name: str) -> str:
    """测试消息固定文案。"""
    return _format(TEMPLATE_TEST, {"now": now_text, "channel_name": channel_name})
