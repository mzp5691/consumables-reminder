"""APScheduler 调度器：按规则 scan_time 触发 + 重试 worker + 自检兜底。

注意：调度可靠性不依赖 APScheduler——漏跑由 catchup.py 三层补偿兜底。
Windows 生产入口不做 reload（uvicorn reload 与后台线程不兼容）。
"""
from __future__ import annotations

import logging
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import settings
from app.engine.engine import run_rule
from app.models.reminder_rule import ReminderRule
from app.utils.timeutil import get_tz, parse_scan_time

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None


def build_scheduler() -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=str(get_tz()), daemon=True)
    return sched


def refresh_rule_jobs() -> None:
    """规则增删改/启停后重新注册 cron 任务（job id = rule_<id>）。"""
    if _scheduler is None:
        return
    from app.database import SessionLocal

    session = SessionLocal()
    try:
        rules = session.query(ReminderRule).filter(ReminderRule.enabled.is_(True)).all()
        live_ids = set()
        for rule in rules:
            job_id = f"rule_{rule.id}"
            live_ids.add(job_id)
            hh, mm = parse_scan_time(rule.scan_time)
            if _scheduler.get_job(job_id) is None:
                _scheduler.add_job(
                    run_rule,
                    CronTrigger(hour=hh, minute=mm, timezone=str(get_tz())),
                    args=[rule.id, "schedule"],
                    id=job_id,
                    name=rule.name,
                    misfire_grace_time=300,
                    coalesce=True,
                    replace_existing=True,
                )
            else:
                _scheduler.reschedule_job(
                    job_id,
                    trigger=CronTrigger(hour=hh, minute=mm, timezone=str(get_tz())),
                )
        # 移除已删除/停用规则的任务
        for job in list(_scheduler.get_jobs()):
            if job.id.startswith("rule_") and job.id not in live_ids:
                job.remove()
        logger.info("event=scheduler_jobs_refreshed rules=%s", len(rules))
    finally:
        session.close()


def start_scheduler() -> BackgroundScheduler | None:
    """随 FastAPI 启动拉起。测试环境（APP_ENV=test）不启动。"""
    global _scheduler
    if settings.is_test_env:
        return None
    if _scheduler is not None:
        return _scheduler
    _scheduler = build_scheduler()
    from app.scheduler.catchup import check_pending
    from app.scheduler.retry_worker import retry_due_notifications
    from app.services.notification_service import cleanup_expired

    _scheduler.add_job(
        refresh_rule_jobs, "interval", seconds=60, id="rule_sync",
        next_run_time=None, replace_existing=True,
    )
    _scheduler.add_job(
        check_pending, IntervalTrigger(minutes=5), id="catchup_check",
        replace_existing=True, misfire_grace_time=60,
    )
    _scheduler.add_job(
        retry_due_notifications, "interval", seconds=60, id="retry_worker",
        replace_existing=True, misfire_grace_time=60,
    )
    _scheduler.add_job(
        cleanup_expired, "cron", hour=3, minute=30, id="notification_cleanup",
        replace_existing=True,
    )
    _scheduler.start()
    refresh_rule_jobs()
    logger.info("event=scheduler_started jobs=%s", len(_scheduler.get_jobs()))
    return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
