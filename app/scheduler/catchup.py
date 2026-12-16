"""补扫：启动补扫 catch_up + 每 5 分钟自检 check_pending（scan_run 水位比对）。"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from app.database import SessionLocal
from app.engine.engine import run_rule
from app.models.reminder_rule import ReminderRule
from app.models.scan_run import ScanRun
from app.utils.timeutil import now_local, parse_scan_time, today_shanghai

logger = logging.getLogger(__name__)


def _rule_scheduled_at(rule: ReminderRule, today: date) -> datetime:
    hh, mm = parse_scan_time(rule.scan_time)
    return datetime.combine(today, datetime.min.time()).replace(
        hour=hh, minute=mm, tzinfo=now_local().tzinfo
    )


def _has_scan_run(session, rule_id: int, today: date) -> bool:
    return (
        session.query(ScanRun.id)
        .filter(ScanRun.rule_id == rule_id, ScanRun.scan_date == today)
        .first()
        is not None
    )


def catch_up(today: date | None = None, now: datetime | None = None) -> list[int]:
    """启动补扫：对每个 enabled 规则，若今日已到扫描时刻且无 scan_run 水位 -> 补扫。

    now 支持假时钟注入（测试）；默认取当前业务时区时间。
    """
    today = today or today_shanghai()
    if now is None:
        now = now_local()
    session = SessionLocal()
    triggered: list[int] = []
    try:
        rules = session.query(ReminderRule).filter(ReminderRule.enabled.is_(True)).all()
        pending = [
            rule.id
            for rule in rules
            if not _has_scan_run(session, rule.id, today)
            and now >= _rule_scheduled_at(rule, today)
        ]
    finally:
        session.close()
    for rule_id in pending:
        logger.info("event=catchup_start rule_id=%s scan_date=%s", rule_id, today)
        summary = run_rule(rule_id, "catchup", today)
        triggered.append(rule_id)
        logger.info("event=catchup_done rule_id=%s status=%s detail=%s", rule_id, summary.status, summary.detail)
    if triggered:
        logger.info("event=catchup_finished triggered=%s", triggered)
    return triggered


def check_pending(today: date | None = None, now: datetime | None = None) -> list[int]:
    """每 5 分钟轻量自检：计划时刻已过 10 分钟仍无当日水位 -> 就地触发。"""
    today = today or today_shanghai()
    if now is None:
        now = now_local()
    session = SessionLocal()
    triggered: list[int] = []
    try:
        rules = session.query(ReminderRule).filter(ReminderRule.enabled.is_(True)).all()
        pending = [
            rule.id
            for rule in rules
            if not _has_scan_run(session, rule.id, today)
            and now >= _rule_scheduled_at(rule, today) + timedelta(minutes=10)
        ]
    finally:
        session.close()
    for rule_id in pending:
        logger.warning("event=check_pending_fire rule_id=%s scan_date=%s", rule_id, today)
        run_rule(rule_id, "catchup", today)
        triggered.append(rule_id)
    return triggered
