"""补扫测试（v0.3）：漏扫 catchup、scan_run 水位、追提醒跨天补偿（H-4）。"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func
from zoneinfo import ZoneInfo

from app.engine.engine import run_rule
from app.models.notification import Notification
from app.models.scan_run import ScanRun
from app.scheduler.catchup import catch_up, check_pending
from tests.conftest import FAKE_TODAY

# 假时钟：FAKE_TODAY 上午 10 点（业务时区）
FAKE_NOW = datetime(2026, 3, 8, 10, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_catchup_runs_missed_scan(db, mock_channel, make_rule, make_item):
    """漏扫后启动补扫：自动补当日且通知正常发出，二次不重发。"""
    make_item("滤芯", due_offset=7)
    rule = make_rule(scan_time="00:00", channel_id=mock_channel.id)
    triggered = catch_up(FAKE_TODAY, now=FAKE_NOW)
    assert rule.id in triggered
    assert db.query(func.count(Notification.id)).scalar() == 1

    assert catch_up(FAKE_TODAY, now=FAKE_NOW) == []
    assert db.query(func.count(Notification.id)).scalar() == 1


def test_catchup_not_before_scan_time(db, mock_channel, make_rule, make_item):
    """scan_time 未到不补扫。"""
    make_item("滤芯", due_offset=7)
    rule = make_rule(scan_time="23:59", channel_id=mock_channel.id)
    triggered = catch_up(FAKE_TODAY, now=FAKE_NOW)
    assert rule.id not in triggered
    assert db.query(func.count(Notification.id)).scalar() == 0


def test_check_pending_after_grace(db, mock_channel, make_rule, make_item):
    """自检：水位缺失且已过计划时刻 -> 补扫；已有水位不再动作。"""
    make_item("滤芯", due_offset=3)
    rule = make_rule(scan_time="00:00", channel_id=mock_channel.id)
    check_pending(FAKE_TODAY, now=FAKE_NOW)
    assert db.query(func.count(Notification.id)).scalar() == 1
    check_pending(FAKE_TODAY, now=FAKE_NOW)
    assert db.query(func.count(Notification.id)).scalar() == 1


def test_followup_catchup_cross_day(db, mock_channel, make_rule, make_item):
    """H-4：追提醒批次日漏跑，次日补扫按当天已超天数重算批次，仍发 1 条不漏不重。"""
    make_item("滤芯", due_offset=-2)  # 已超 2 天 → F1
    rule = make_rule(channel_id=mock_channel.id, followup_interval_days=2, followup_max_days=60)

    # 第 1 天扫描：F1
    run_rule(rule.id, "schedule", FAKE_TODAY)
    assert db.query(func.count(Notification.id)).scalar() == 1

    # 第 2 天机器关机（漏扫，overdue 变 3 -> 本就不整除，无批次）
    # 第 3 天启动补扫：overdue=4 -> F2，补发 1 条
    day3 = FAKE_TODAY + timedelta(days=2)
    now3 = datetime.combine(day3, datetime.min.time(), tzinfo=ZoneInfo("Asia/Shanghai")).replace(hour=10)
    triggered = catch_up(day3, now=now3)
    assert rule.id in triggered
    assert db.query(func.count(Notification.id)).scalar() == 2  # 不漏、不重

    # 同日再补扫：水位已存在，不再新增
    catch_up(day3, now=now3)
    assert db.query(func.count(Notification.id)).scalar() == 2


def test_catchup_manual_coexist(db, mock_channel, make_rule, make_item):
    """catchup 与手动重跑共用同一水位行，通知不重复。"""
    make_item("滤芯", due_offset=3)
    rule = make_rule(channel_id=mock_channel.id)
    catch_up(FAKE_TODAY, now=FAKE_NOW)
    s = run_rule(rule.id, "manual", FAKE_TODAY)
    assert s.reserved == 0 and s.skipped_dup == 1
    assert len(db.query(ScanRun).filter(ScanRun.rule_id == rule.id).all()) == 1
    assert db.query(func.count(Notification.id)).scalar() == 1
