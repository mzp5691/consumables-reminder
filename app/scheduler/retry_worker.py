"""pending 通知退避重发：1m/5m/15m 三次后置 failed。

- 可重试失败保持 pending，scheduled_at 已被 executor 推进到下次退避时刻。
- batch_ref=budget_fallback（额度顺延）的记录只在次日及以后重试。
- **发送前复核 period_key**：重发前对象可能已被"已更换/已补货"，轮次已变则置 canceled
  不发（与引擎同一条铁律，避免隔天补发旧轮次的"该换了"）。
"""
from __future__ import annotations

import logging
from datetime import timedelta

from app.channels.executor import (
    CANCEL_REASON,
    create_channel_instance,
    current_period_key,
    today_success_count,
)
from app.config import settings
from app.database import SessionLocal
from app.models.channel import Channel
from app.models.notification import (
    BUDGET_FALLBACK_REF,
    STATUS_CANCELED,
    STATUS_PENDING,
    STATUS_SUCCESS,
    Notification,
)
from app.utils.timeutil import as_utc, local_day_start_utc, now_utc, today_shanghai

logger = logging.getLogger(__name__)

MAX_RETRY = 3


def retry_due_notifications() -> int:
    """扫描到期 pending 通知并重发。返回本次尝试条数。

    注意：SQLite 读回的 datetime 为 naive（UTC 墙钟），必须经 as_utc 统一时区后再比较。
    """
    now = now_utc()
    due: list[tuple] = []
    try:
        session = SessionLocal()
        try:
            rows = (
                session.query(Notification)
                .filter(
                    Notification.status == STATUS_PENDING,
                    Notification.retry_count < MAX_RETRY,
                    Notification.scheduled_at <= now,
                    Notification.content.isnot(None),
                    Notification.content != "",
                )
                .all()
            )
            today_start = local_day_start_utc(today_shanghai())
            for row in rows:
                scheduled = as_utc(row.scheduled_at) if row.scheduled_at else None
                if row.batch_ref == BUDGET_FALLBACK_REF:
                    # 额度顺延：仅次日起由本 worker 接管补发
                    if scheduled and scheduled >= today_start:
                        continue
                    # 次日额度已重置，检查是否仍在预算内
                    if row.channel_id and today_success_count(row.channel_id) >= settings.channel_budget(row.channel_id):
                        continue
                channel = session.get(Channel, row.channel_id)
                if channel is None or not channel.enabled:
                    continue
                due.append((row.id, channel.id))
        finally:
            session.close()
    except Exception as exc:
        # 任何单轮收集异常都不允许炸掉 worker 主循环（否则全部 pending 重试停摆）
        logger.exception("event=retry_worker_error stage=collect error=%s", exc)
        return 0

    if not due:
        return 0

    attempted = 0
    for notif_id, channel_id in due:
        session = SessionLocal()
        try:
            row = session.get(Notification, notif_id)
            channel = session.get(Channel, channel_id)
            if row is None or channel is None or row.status != STATUS_PENDING:
                continue
            # 发送前轮次复核：轮次已变（用户已处理）-> 取消，不补发旧轮次
            # period_key 为空的旧记录无从复核（v0.2 遗留 pending），按原样重发
            if row.period_key:
                now_key = current_period_key(row.subject_type, row.subject_id)
                if now_key is None or now_key != row.period_key:
                    row.status = STATUS_CANCELED
                    row.last_error = CANCEL_REASON
                    session.commit()
                    logger.info(
                        "event=retry_canceled_period_changed notification_id=%s old=%s now=%s",
                        notif_id, row.period_key, now_key,
                    )
                    continue
            impl = create_channel_instance(channel)
            result = impl.send(channel.target, row.content)
            if result["ok"]:
                row.status = STATUS_SUCCESS
                row.sent_at = now_utc()
                row.last_error = None
                logger.info("event=retry_send_ok notification_id=%s", notif_id)
            elif result["error_kind"] in ("config_error", "invalid_content"):
                row.status = "failed"
                row.last_error = f"[{result['error_kind']}] {(result['raw_error'] or '')[:450]}"
                logger.warning("event=retry_send_dead notification_id=%s kind=%s", notif_id, result["error_kind"])
            else:
                row.retry_count += 1
                if row.retry_count >= MAX_RETRY:
                    row.status = "failed"
                    logger.warning("event=retry_exhausted notification_id=%s", notif_id)
                else:
                    idx = min(row.retry_count, len(settings.retry_backoff_list)) - 1
                    row.scheduled_at = now_utc() + timedelta(seconds=settings.retry_backoff_list[max(idx, 0)])
                row.last_error = f"[{result['error_kind']}] {(result['raw_error'] or '')[:450]}"
            session.commit()
            attempted += 1
        except Exception:
            session.rollback()
            logger.exception("event=retry_error notification_id=%s", notif_id)
        finally:
            session.close()
    return attempted
