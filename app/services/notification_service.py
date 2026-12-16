"""通知服务：查询 / 手动重发 / 过期清理 / 今日统计。"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.channels.executor import ChannelExecutor  # noqa: F401 保留重发执行器引用
from app.config import settings
from app.database import SessionLocal
from app.models.channel import Channel
from app.models.notification import (
    EVENT_KIND_LABELS,
    STATUS_CANCELED,
    STATUS_FAILED,
    STATUS_LABELS,
    STATUS_PENDING,
    STATUS_SUCCESS,
    Notification,
)
from app.models.reminder_rule import ReminderRule
from app.utils.responses import ApiError, CODE_NOT_FOUND, CODE_PARAM
from app.utils.timeutil import local_day_bounds_utc, now_utc, today_shanghai

logger = logging.getLogger(__name__)


def list_notifications(
    db: Session,
    status: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    subject_type: str | None = None,
    rule_id: int | None = None,
    page: int = 1,
    size: int = 20,
) -> dict:
    page = max(1, int(page))
    size = min(max(1, int(size)), 200)
    query = db.query(Notification)
    if status:
        query = query.filter(Notification.status == status)
    if subject_type:
        query = query.filter(Notification.subject_type == subject_type)
    if rule_id:
        query = query.filter(Notification.rule_id == rule_id)
    if date_from:
        start, _ = local_day_bounds_utc(date_from)
        query = query.filter(Notification.created_at >= start)
    if date_to:
        _, end = local_day_bounds_utc(date_to)
        query = query.filter(Notification.created_at < end)
    total = query.count()
    rows = (
        query.order_by(Notification.id.desc())
        .offset((page - 1) * size)
        .limit(size)
        .all()
    )
    rule_names = {
        r.id: r.name for r in db.query(ReminderRule).all()
    }
    channel_names = {c.id: c.name for c in db.query(Channel).all()}
    items = []
    for n in rows:
        snap = n.subject_snapshot or {}
        items.append({
            "id": n.id,
            "subject_type": n.subject_type,
            "subject_id": n.subject_id,
            "subject_title": snap.get("title") or snap.get("name", ""),
            "trigger_type": snap.get("trigger_type", ""),
            "due_date": snap.get("due_date", ""),
            "rule_id": n.rule_id,
            "rule_name": rule_names.get(n.rule_id, str(n.rule_id)),
            "channel_id": n.channel_id,
            "channel_name": channel_names.get(n.channel_id, str(n.channel_id)),
            "trigger_level": n.trigger_level,
            "event_kind": n.event_kind,
            "event_kind_text": EVENT_KIND_LABELS.get(n.event_kind, n.event_kind),
            "period_key": n.period_key,
            "followup_seq": n.followup_seq,
            "overdue_days": n.overdue_days,
            "dedup_key": n.dedup_key,
            "target": n.target,
            "content": n.content,
            "batch_ref": n.batch_ref,
            "status": n.status,
            "status_text": STATUS_LABELS.get(n.status, n.status),
            "retry_count": n.retry_count,
            "last_error": n.last_error,
            "scheduled_at": n.scheduled_at.isoformat() if n.scheduled_at else None,
            "sent_at": n.sent_at.isoformat() if n.sent_at else None,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        })
    return {"total": total, "page": page, "size": size, "items": items}


def resend_notification(db: Session, notification_id: int, executor: ChannelExecutor | None = None) -> dict:
    """手动重发：仅 failed（以及额度顺延的 budget_fallback pending）可重发。"""
    row = db.get(Notification, notification_id)
    if row is None:
        raise ApiError(CODE_NOT_FOUND, f"通知记录不存在：{notification_id}", http_status=404)
    if row.status not in (STATUS_FAILED, STATUS_PENDING):
        raise ApiError(CODE_PARAM, "仅失败或待发的记录可重发")
    channel = db.get(Channel, row.channel_id)
    if channel is None:
        raise ApiError(CODE_PARAM, f"通道不存在：{row.channel_id}")
    if not row.content:
        raise ApiError(CODE_PARAM, "该记录无渲染内容，无法重发（请重新触发扫描）")

    executor = executor or ChannelExecutor()
    row.status = STATUS_PENDING
    row.retry_count = 0
    row.scheduled_at = now_utc()
    db.commit()

    from app.engine.aggregator import DispatchEntry

    _sent, _failed, _fallback, _canceled = executor.execute(
        channel, [DispatchEntry(content=row.content, rows=[row])]
    )
    db.refresh(row)
    return {"ok": row.status == STATUS_SUCCESS, "status": row.status, "last_error": row.last_error}


def today_push_stats() -> dict:
    """首页卡片：今日（上海自然日）推送成功/失败数 + 各通道额度使用。"""
    start_utc, end_utc = local_day_bounds_utc(today_shanghai())
    session = SessionLocal()
    try:
        rows = (
            session.query(Notification.status, func.count(Notification.id))
            .filter(Notification.created_at >= start_utc, Notification.created_at < end_utc)
            .group_by(Notification.status)
            .all()
        )
        counts = {status: int(cnt) for status, cnt in rows}
        channels = session.query(Channel).all()
        budgets = []
        for c in channels:
            if not c.enabled:
                continue
            stmt = (
                select(func.count(Notification.id))
                .where(
                    Notification.channel_id == c.id,
                    Notification.status == STATUS_SUCCESS,
                    Notification.sent_at >= start_utc,
                    Notification.sent_at < end_utc,
                )
            )
            used = int(session.scalar(stmt) or 0)
            budgets.append({
                "channel_id": c.id,
                "channel_name": c.name,
                "used": used,
                "budget": settings.channel_budget(c.id),
            })
        return {
            "today_success": counts.get(STATUS_SUCCESS, 0),
            "today_failed": counts.get(STATUS_FAILED, 0),
            "today_pending": counts.get(STATUS_PENDING, 0),
            "today_canceled": counts.get(STATUS_CANCELED, 0),
            "channel_budgets": budgets,
        }
    finally:
        session.close()


def cleanup_expired(retention_days: int | None = None) -> int:
    """清理超过保留期的通知记录（默认 NOTIFICATION_RETENTION_DAYS）。"""
    days = retention_days or settings.NOTIFICATION_RETENTION_DAYS
    cutoff = now_utc() - timedelta(days=days)
    session = SessionLocal()
    try:
        deleted = (
            session.query(Notification)
            .filter(Notification.created_at < cutoff)
            .delete(synchronize_session=False)
        )
        session.commit()
        if deleted:
            logger.info("event=notification_cleanup deleted=%s cutoff=%s", deleted, cutoff)
        return deleted
    finally:
        session.close()
