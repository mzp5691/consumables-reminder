"""轮次化去重测试：同轮重跑 0 新增 / 换轮次可再发 / 追提醒每批各一次。"""
from __future__ import annotations

import hashlib
from datetime import date, timedelta

from sqlalchemy import func

from app.engine.dedup import make_key
from app.engine.engine import run_rule
from app.models.notification import Notification
from app.models.scan_run import ScanRun
from app.services.handle_service import handle_item
from tests.conftest import FAKE_TODAY


def _count(db, **filters):
    return db.query(func.count(Notification.id)).filter_by(**filters).scalar()


def test_dedup_key_formula_exact():
    """dedup_key = sha1(subject_type|subject_id|round_anchor|event_part|rule_id)。"""
    key = make_key("consumable", 42, "2026-03-15", "L7", 3)
    raw = "consumable|42|2026-03-15|L7|3"
    assert key == hashlib.sha1(raw.encode("utf-8")).hexdigest()
    assert len(key) == 40 and key == key.lower()
    key2 = make_key("consumable", 42, "stock:2026-03-08", "F2", 3)
    assert key2 == hashlib.sha1("consumable|42|stock:2026-03-08|F2|3".encode()).hexdigest()


def test_rerun_same_round_zero_new(db, mock_channel, make_rule, make_item):
    """同一轮重跑当日任务：新增通知 = 0（P0-4/P0-19 验收）。"""
    make_item("滤芯", due_offset=7)
    make_item("牙刷", trigger_type="expiry", due_offset=0)
    rule = make_rule(channel_id=mock_channel.id)
    rule_expiry = make_rule(name="保质期", trigger_type="expiry", channel_id=mock_channel.id)

    s1 = run_rule(rule.id, "schedule", FAKE_TODAY)
    s2 = run_rule(rule_expiry.id, "schedule", FAKE_TODAY)
    assert s1.reserved == 1 and s2.reserved == 1
    assert _count(db, status="success") == 2

    # 手动重跑（复用水位重新执行）：0 新增
    s3 = run_rule(rule.id, "manual", FAKE_TODAY)
    assert s3.reserved == 0 and s3.skipped_dup == 1
    assert _count(db) == 2

    # 非 manual 触发：当日水位已 done -> 直接跳过
    s4 = run_rule(rule.id, "catchup", FAKE_TODAY)
    assert s4.status == "already_done"
    assert _count(db) == 2


def test_handle_replaced_new_round_refires(db, mock_channel, make_rule, make_item):
    """换轮次：已更换后新 next_due 的级别可再发，旧轮次不再发（P0-14）。"""
    item = make_item("滤芯", due_offset=0, months=6)  # 今天到期 -> 锚点 = 今天
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    assert _count(db) == 1
    old_anchor = db.query(Notification).one().period_key
    assert old_anchor == "c:" + FAKE_TODAY.strftime("%Y-%m-%d")

    # 换周期 7 天：处理日期 = FAKE_TODAY → 新 next_due = +7 天，命中 L7（新锚点）
    item.cycle_months = None
    item.cycle_days = 7
    db.commit()
    result = handle_item(db, item.id, "replaced", FAKE_TODAY, note="换了新滤芯", operator="tester")
    assert result["created"] is True
    assert result["next_due_date"] == (FAKE_TODAY + timedelta(days=7)).strftime("%Y-%m-%d")

    s = run_rule(rule.id, "manual", FAKE_TODAY)
    assert s.reserved == 1  # 新轮次 L7 可再发
    anchors = {n.period_key for n in db.query(Notification).all()}
    assert len(anchors) == 2 and old_anchor in anchors


def test_followup_batches_each_once(db, mock_channel, make_rule, make_item):
    """追提醒按批次各发一次：-2d → F1；-3d 不产出；-4d → F2 发第二条。"""
    make_item("滤芯", due_offset=-2)
    rule = make_rule(channel_id=mock_channel.id, followup_interval_days=2)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    assert _count(db) == 1

    run_rule(rule.id, "schedule", FAKE_TODAY + timedelta(days=1))  # -3 天：不整除，无命中
    assert _count(db) == 1

    s = run_rule(rule.id, "schedule", FAKE_TODAY + timedelta(days=2))  # -4 天 → F2
    assert s.reserved == 1
    assert _count(db) == 2
    events = [n.event_kind for n in db.query(Notification).all()]
    assert events.count("followup") == 2


def test_expiry_overdue_only_once(db, mock_channel, make_rule, make_item):
    """保质期型过期提醒一次：次日重扫不再新增（F1 事件段恒定）。"""
    make_item("食用油", trigger_type="expiry", due_offset=-1)
    rule = make_rule(trigger_type="expiry", channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    assert _count(db) == 1
    s = run_rule(rule.id, "schedule", FAKE_TODAY + timedelta(days=1))
    assert s.reserved == 0 and s.skipped_dup == 1
    assert _count(db) == 1


def test_stock_round_resets_after_restock(db, mock_channel, make_rule, make_item):
    """库存型：低库存提醒一次；补货后本轮结束；再次跌破阈值进入新轮次可再发。"""
    item = make_item("洗衣液", trigger_type="stock", stock=0.5, threshold=1)
    rule = make_rule(trigger_type="stock", channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    assert _count(db) == 1

    # 同轮重跑不重发
    run_rule(rule.id, "manual", FAKE_TODAY)
    assert _count(db) == 1

    # 补货
    handle_item(db, item.id, "restocked", FAKE_TODAY, quantity=5, operator="tester")
    db.refresh(item)
    assert float(item.current_stock) == 5.0
    s = run_rule(rule.id, "manual", FAKE_TODAY)
    assert s.hit == 0  # 数量恢复，不命中

    # 用掉后再次跌破
    item.current_stock = 0.5
    db.commit()
    s2 = run_rule(rule.id, "manual", FAKE_TODAY)
    assert s2.reserved == 1  # 新轮次（锚点=补货日）可再发
    assert _count(db) == 2


def test_aggregate_keeps_per_row_trace(db, mock_channel, make_rule, make_item):
    """超阈值聚合：发 1 条汇总，但每条物品独立留痕。"""
    for i in range(6):
        make_item(f"滤芯{i}", due_offset=7)
    rule = make_rule(channel_id=mock_channel.id, aggregate_threshold=5)
    s = run_rule(rule.id, "schedule", FAKE_TODAY)
    assert s.hit == 6 and s.reserved == 6
    rows = db.query(Notification).filter(Notification.rule_id == rule.id).all()
    assert len(rows) == 6
    assert len({r.batch_ref for r in rows}) == 1 and rows[0].batch_ref
    assert len({r.content for r in rows}) == 6  # 各自明细


def test_scan_run_watermark_unique(db, mock_channel, make_rule, make_item):
    """scan_run (rule_id, scan_date, trigger_level) 唯一水位。"""
    make_item("滤芯", due_offset=3)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    run_rule(rule.id, "manual", FAKE_TODAY)
    runs = db.query(ScanRun).filter(ScanRun.rule_id == rule.id).all()
    assert len(runs) == 1
    assert runs[0].trigger_level == 7


def test_followup_within_max_days_still_fires(db, mock_channel, make_rule, make_item):
    """已超 60 天（=上限）且整除间隔：仍在窗口内，产出最后一批追提醒。"""
    make_item("滤芯", due_offset=-60, months=6)
    rule = make_rule(channel_id=mock_channel.id, followup_interval_days=2, followup_max_days=60)
    s = run_rule(rule.id, "schedule", FAKE_TODAY)
    assert s.reserved == 1
    row = db.query(Notification).one()
    assert row.event_kind == "followup" and row.followup_seq == 30 and row.overdue_days == 60


def test_followup_stops_beyond_max_days(db, mock_channel, make_rule, make_item):
    """超过追提醒上限（60 天）不再产出 hit：只在清单页红色标记，不写 notification。"""
    make_item("滤芯", due_offset=-62, months=6)
    rule = make_rule(channel_id=mock_channel.id, followup_interval_days=2, followup_max_days=60)
    s = run_rule(rule.id, "schedule", FAKE_TODAY)
    assert s.candidates == 0 and s.hit == 0 and s.reserved == 0
    assert _count(db) == 0


def test_followup_seq_not_repeated_within_round(db, mock_channel, make_rule, make_item):
    """同轮次内追提醒序号不重复：只整除当天产出，漏扫不补发也不重号。"""
    make_item("滤芯", due_offset=-1, months=6)
    rule = make_rule(channel_id=mock_channel.id, followup_interval_days=2, followup_max_days=60)
    # 已超 1 天：不整除 -> 无命中
    run_rule(rule.id, "schedule", FAKE_TODAY)
    assert _count(db) == 0
    # 已超 2 天：整除 -> F1
    run_rule(rule.id, "schedule", FAKE_TODAY + timedelta(days=1))
    assert _count(db) == 1
    # 已超 3 天：不整除 -> 0 新增
    run_rule(rule.id, "schedule", FAKE_TODAY + timedelta(days=2))
    assert _count(db) == 1
    # 已超 4 天：整除 -> F2
    run_rule(rule.id, "manual", FAKE_TODAY + timedelta(days=3))
    assert _count(db) == 2
    seqs = [n.followup_seq for n in db.query(Notification).all()]
    assert seqs == [1, 2] and len(set(seqs)) == len(seqs)


def test_expiry_archived_not_scanned(db, mock_channel, make_rule, make_item):
    """保质期型标记用完/丢弃后归档：引擎候选排除，不再扫描也不再提醒。"""
    item = make_item("食用油", trigger_type="expiry", due_offset=-1)
    rule = make_rule(trigger_type="expiry", channel_id=mock_channel.id)
    handle_item(db, item.id, "consumed", FAKE_TODAY, operator="alice")
    db.refresh(item)
    assert item.status == "archived"

    s = run_rule(rule.id, "schedule", FAKE_TODAY)
    assert s.candidates == 0 and s.reserved == 0
    assert _count(db) == 0
