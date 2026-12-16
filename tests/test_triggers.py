"""三种 Trigger 求值与边界测试：级别命中 / 追提醒批次 / 上限 / 库存阈值。"""
from __future__ import annotations

from datetime import timedelta

from app.engine.registry import get_trigger
from app.engine.subject import ReminderSubject
from tests.conftest import FAKE_TODAY


def _subject(trigger_type="cycle", due_offset=7):
    return ReminderSubject(
        subject_type="consumable",
        subject_id=1,
        title="滤芯",
        trigger_type=trigger_type,
        due_date=FAKE_TODAY + timedelta(days=due_offset),
        status="in_use",
        metric={"unit": "个", "current_stock": 0.5, "low_stock_threshold": 1},
        extras={},
    )


def test_cycle_level_hits(db, make_rule):
    """周期型：7/3/0 各级命中，其他天数不命中。"""
    rule = make_rule(trigger_type="cycle", advance_days=[7, 3, 0])
    trigger = get_trigger("cycle")
    assert [h.event_part for h in trigger.evaluate(_subject("cycle", 7), rule, FAKE_TODAY)] == ["L7"]
    assert [h.event_part for h in trigger.evaluate(_subject("cycle", 3), rule, FAKE_TODAY)] == ["L3"]
    assert [h.event_part for h in trigger.evaluate(_subject("cycle", 0), rule, FAKE_TODAY)] == ["L0"]
    assert trigger.evaluate(_subject("cycle", 5), rule, FAKE_TODAY) == []
    assert trigger.evaluate(_subject("cycle", 8), rule, FAKE_TODAY) == []


def test_cycle_overdue_followup_batches(db, make_rule):
    """周期型追提醒：间隔整除当天产出批次 F1/F2，不整除不产出，超上限不产出。"""
    rule = make_rule(trigger_type="cycle", overdue_policy="followup",
                     followup_interval_days=2, followup_max_days=60)
    trigger = get_trigger("cycle")
    h = trigger.evaluate(_subject("cycle", -2), rule, FAKE_TODAY)
    assert [(x.event_kind, x.event_part, x.overdue_days) for x in h] == [("followup", "F1", 2)]
    h = trigger.evaluate(_subject("cycle", -3), rule, FAKE_TODAY)
    assert h == []  # 3 % 2 != 0
    h = trigger.evaluate(_subject("cycle", -4), rule, FAKE_TODAY)
    assert h[0].event_part == "F2" and h[0].overdue_days == 4
    h = trigger.evaluate(_subject("cycle", -62), rule, FAKE_TODAY)
    assert h == []  # 超 60 天上限


def test_cycle_overdue_policy_once_and_none(db, make_rule):
    """周期型：once / none 策略下逾期不追提醒。"""
    trigger = get_trigger("cycle")
    for policy in ("once", "none"):
        rule = make_rule(trigger_type="cycle", overdue_policy=policy)
        assert trigger.evaluate(_subject("cycle", -4), rule, FAKE_TODAY) == []


def test_expiry_levels_and_single_overdue(db, make_rule):
    """保质期型：30/7/0 命中；过期后恒为 F1（同轮次只发一次由去重保证）。"""
    rule = make_rule(trigger_type="expiry", advance_days=[30, 7, 0], overdue_policy="once")
    trigger = get_trigger("expiry")
    assert [h.event_part for h in trigger.evaluate(_subject("expiry", 30), rule, FAKE_TODAY)] == ["L30"]
    assert [h.event_part for h in trigger.evaluate(_subject("expiry", 0), rule, FAKE_TODAY)] == ["L0"]
    h1 = trigger.evaluate(_subject("expiry", -1), rule, FAKE_TODAY)
    h2 = trigger.evaluate(_subject("expiry", -9), rule, FAKE_TODAY)
    assert [x.event_part for x in h1] == ["F1"]
    assert [x.event_part for x in h2] == ["F1"]  # 事件段恒定 -> 同轮只发一次
    assert h1[0].overdue_days == 1 and h2[0].overdue_days == 9


def test_stock_threshold_boundary(db, make_rule):
    """库存型：current_stock <= threshold 命中（等于即命中）。"""
    rule = make_rule(trigger_type="stock", advance_days=[0], overdue_policy="none")
    trigger = get_trigger("stock")
    assert len(trigger.evaluate(_subject("stock"), rule, FAKE_TODAY)) == 1  # 0.5 <= 1
    subject_equal = ReminderSubject(
        subject_type="consumable", subject_id=2, title="洗衣液", trigger_type="stock",
        due_date=None, status="in_use",
        metric={"current_stock": 1.0, "low_stock_threshold": 1.0, "unit": "瓶"}, extras={},
    )
    assert len(trigger.evaluate(subject_equal, rule, FAKE_TODAY)) == 1
    subject_ok = ReminderSubject(
        subject_type="consumable", subject_id=3, title="洗衣液", trigger_type="stock",
        due_date=None, status="in_use",
        metric={"current_stock": 2.0, "low_stock_threshold": 1.0, "unit": "瓶"}, extras={},
    )
    assert trigger.evaluate(subject_ok, rule, FAKE_TODAY) == []


def test_round_anchor_three_types():
    """轮次锚点：cycle=next_due / expiry=expiry / stock=上次处理日或 init。"""
    assert _subject("cycle", 7).period_key() == "c:" + (
        FAKE_TODAY + timedelta(days=7)).strftime("%Y-%m-%d")
    assert _subject("expiry", 3).period_key() == "e:" + (
        FAKE_TODAY + timedelta(days=3)).strftime("%Y-%m-%d")
    # 兼容别名与 canonical 一致
    assert _subject("cycle", 7).round_anchor() == _subject("cycle", 7).period_key()
    stock_init = ReminderSubject(
        subject_type="consumable", subject_id=1, title="x", trigger_type="stock",
        due_date=None, status="in_use", metric={}, extras={},
    )
    assert stock_init.period_key() == "s:init"
    stock_done = ReminderSubject(
        subject_type="consumable", subject_id=1, title="x", trigger_type="stock",
        due_date=None, status="in_use", metric={"last_handled_date": "2026-03-08"}, extras={},
    )
    assert stock_done.period_key() == "s:2026-03-08"


def test_dummy_trigger_registrable():
    """新增触发算法只注册即可用（扩展点验证）。"""
    from app.engine.registry import TRIGGER_REGISTRY, register_trigger

    @register_trigger("dummy")
    class DummyTrigger:
        def evaluate(self, subject, rule, today):
            return []

    try:
        assert get_trigger("dummy").evaluate(None, None, FAKE_TODAY) == []
    finally:
        TRIGGER_REGISTRY.pop("dummy", None)
