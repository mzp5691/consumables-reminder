"""pytest 公共夹具（v0.3）：假时钟 / 隔离库 / Mock 通道 / 三类型物品工厂。

环境变量必须在导入 app 之前设置（config 在 import 时实例化）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="cr_test_"))
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["APP_SECRET_KEY"] = "test-secret-key-for-pytest"
os.environ["CONFIG_ENCRYPT_KEY"] = "test-fernet-key-for-pytest"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
os.environ["LOG_DIR"] = str(_TMP / "logs")
os.environ["CHANNEL_DAILY_BUDGET"] = "100"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import app.channels  # noqa: E402,F401 触发通道注册
import app.engine.triggers  # noqa: E402,F401 触发 trigger 注册
from app.database import SessionLocal, engine, init_db  # noqa: E402
import app.models  # noqa: E402,F401 注册全部模型
from app.models.base import Base  # noqa: E402
from app.models.channel import Channel  # noqa: E402
from app.models.consumable import Consumable  # noqa: E402
from app.models.reminder_rule import ReminderRule  # noqa: E402
from app.utils.security import encrypt_config  # noqa: E402
from app.utils.timeutil import add_months  # noqa: E402

# 假时钟：2026-03-08（周期型/保质期型的"今天"）
FAKE_TODAY = date(2026, 3, 8)


@pytest.fixture(autouse=True)
def _isolated_db():
    """每个测试独立建表/清表。"""
    init_db()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    SessionLocal().close()


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def mock_channel(db):
    """Mock 通道：发送直接成功，无需 token 与网络。"""
    row = Channel(
        name="Mock 通道",
        channel_type="mock",
        config=encrypt_config({}),
        target="",
        enabled=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def make_rule(db, mock_channel):
    """规则工厂：默认周期型 7/3/0 + 追提醒 2 天 / 上限 60 天。

    channel_id 为 NOT NULL，缺省绑定 Mock 通道。
    """

    def _make(
        name="周期型默认",
        trigger_type="cycle",
        advance_days=None,
        overdue_policy=None,
        followup_interval_days=2,
        followup_max_days=60,
        aggregate_threshold=0,
        channel_id=None,
        scope_type="all",
        scope_value=None,
        scan_time="00:00",
        message_template=None,
    ):
        defaults = {"cycle": [7, 3, 0], "expiry": [30, 7, 0], "stock": [0]}
        if advance_days is None:
            advance_days = defaults[trigger_type]
        if overdue_policy is None:
            overdue_policy = {"cycle": "followup", "expiry": "once", "stock": "none"}[trigger_type]
        if channel_id is None:
            channel_id = mock_channel.id
        templates = {
            "cycle": "【该换了】{name} 还有 {days_left} 天到更换周期（{next_due_date}）。",
            "expiry": "【快到期】{name} 有效期至 {expiry_date}，还剩 {days_left} 天。",
            "stock": "【该补货】{name} 只剩 {current_stock}{unit}（阈值 {low_stock_threshold}{unit}）。",
        }
        rule = ReminderRule(
            name=name,
            subject_type="consumable",
            trigger_type=trigger_type,
            scope_type=scope_type,
            scope_value=scope_value or [],
            advance_days=list(advance_days),
            scan_time=scan_time,
            overdue_policy=overdue_policy,
            followup_interval_days=followup_interval_days,
            followup_max_days=followup_max_days,
            aggregate_threshold=aggregate_threshold,
            channel_id=channel_id,
            message_template=message_template or templates[trigger_type],
            aggregate_template=(
                "【家里这些该处理了】{today}「{rule_name}」共 {total_count} 条："
                "该换了 {due_count} / 快到期 {soon_count} / 该补货 {stock_count}。最紧急：{first_lines}"
            ),
            enabled=True,
        )
        db.add(rule)
        db.commit()
        db.refresh(rule)
        return rule

    return _make


@pytest.fixture
def make_item(db):
    """物品工厂：due_offset 相对 FAKE_TODAY 的天数（周期型/保质期型）。"""

    def _make(
        name="净水器滤芯",
        trigger_type="cycle",
        due_offset=7,
        months=6,
        days=None,
        stock=None,
        threshold=None,
        unit="个",
        category="净水",
        status="in_use",
    ):
        if trigger_type == "cycle":
            next_due = FAKE_TODAY + timedelta(days=due_offset)
            if months:
                last = add_months(next_due, -int(months))
            else:
                last = next_due - timedelta(days=int(days or 30))
            row = Consumable(
                name=name, category=category, trigger_type="cycle", unit=unit,
                cycle_months=months, cycle_days=days,
                last_replaced_date=last, next_due_date=next_due,
                status=status, created_by="tester",
            )
        elif trigger_type == "expiry":
            row = Consumable(
                name=name, category=category, trigger_type="expiry", unit=unit,
                expiry_date=FAKE_TODAY + timedelta(days=due_offset),
                status=status, created_by="tester",
            )
        else:
            row = Consumable(
                name=name, category=category, trigger_type="stock", unit=unit,
                current_stock=stock if stock is not None else 0.5,
                low_stock_threshold=threshold if threshold is not None else 1,
                status=status, created_by="tester",
            )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    return _make
