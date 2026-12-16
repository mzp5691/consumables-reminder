"""发送前轮次复核（v1.2 §2.3）：handle 与新轮次并发 -> 旧 pending 被 canceled 而非误发。

这是架构师标注"最易漏的第 3 坑"：用户刚点完"已更换"，扫描正在跑的旧轮次 pending 行
如果照发，用户会立刻收到"该换了"。执行器必须在真正调用通道 send 之前重读 period_key，
不一致就置 status='canceled'（与 failed 分开，不计入失败率）。
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func

from app.channels.executor import CANCEL_REASON, ChannelExecutor
from app.engine.aggregator import DispatchEntry
from app.engine.engine import run_rule
from app.models.channel import Channel
from app.models.notification import STATUS_CANCELED, STATUS_SUCCESS, Notification
from app.models.scan_run import STATUS_DONE, ScanRun
from app.services.handle_service import handle_item
from app.services.notification_service import today_push_stats
from tests.conftest import FAKE_TODAY


class _StubExecutor(ChannelExecutor):
    """假执行器：只占位不发送，模拟"扫描已取候选但还没发出去"的残留窗口。"""

    def __init__(self) -> None:
        super().__init__(min_interval_seconds=0)
        self.calls = 0

    def execute(self, channel_row, entries):  # noqa: D401 - 测试替身
        self.calls += 1
        return 0, 0, 0, 0


def test_pending_row_canceled_when_period_changed(
    db, mock_channel, make_rule, make_item
):
    """旧轮次 pending 在发送前复核时被置 canceled，且不会真的发出去。"""
    item = make_item("滤芯", due_offset=0, months=6)
    rule = make_rule(channel_id=mock_channel.id)

    # 1) 扫描占位（不发送）-> 产生一条 pending，period_key = c:今天
    stub = _StubExecutor()
    summary = run_rule(rule.id, "schedule", FAKE_TODAY, executor=stub)
    assert summary.reserved == 1 and stub.calls == 1
    row = db.query(Notification).filter(Notification.rule_id == rule.id).one()
    assert row.status == "pending"
    assert row.period_key == "c:" + FAKE_TODAY.strftime("%Y-%m-%d")

    # 2) 用户此刻点了"已更换" -> next_due 变成 6 个月后，轮次已换
    handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")

    # 3) 执行器真正发送前复核：period_key 不一致 -> canceled，通道一条没发
    channel_row = db.get(Channel, mock_channel.id)
    sent, failed, fallback, canceled = ChannelExecutor(min_interval_seconds=0).execute(
        channel_row, [DispatchEntry(content=row.content, rows=[row])]
    )
    db.refresh(row)
    assert (sent, failed, fallback, canceled) == (0, 0, 0, 1)
    assert row.status == STATUS_CANCELED
    assert row.last_error == CANCEL_REASON
    assert db.query(func.count(Notification.id)).filter(
        Notification.status == STATUS_SUCCESS
    ).scalar() == 0


def test_canceled_not_counted_as_failure(db, mock_channel, make_rule, make_item):
    """提醒记录页口径：canceled 单列一档，不计入失败数。"""
    item = make_item("滤芯", due_offset=0, months=6)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY, executor=_StubExecutor())
    handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")
    row = db.query(Notification).one()
    ChannelExecutor(min_interval_seconds=0).execute(
        db.get(Channel, mock_channel.id), [DispatchEntry(content="x", rows=[row])]
    )
    stats = today_push_stats()
    assert stats["today_canceled"] == 1
    assert stats["today_failed"] == 0
    assert stats["today_success"] == 0


def test_stock_pending_canceled_after_restock(db, mock_channel, make_rule, make_item):
    """库存型同理：补货后 last_handled_at 变化 -> 旧轮次 pending 作废。"""
    item = make_item("洗衣液", trigger_type="stock", stock=0.5, threshold=1)
    rule = make_rule(trigger_type="stock", channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY, executor=_StubExecutor())
    row = db.query(Notification).one()
    assert row.period_key == "s:init"

    handle_item(db, item.id, "restocked", FAKE_TODAY, operator="alice", quantity=5)
    sent, _failed, _fallback, canceled = ChannelExecutor(min_interval_seconds=0).execute(
        db.get(Channel, mock_channel.id), [DispatchEntry(content=row.content, rows=[row])]
    )
    db.refresh(row)
    assert sent == 0 and canceled == 1
    assert row.status == STATUS_CANCELED


def test_new_round_scan_does_not_cancel(db, mock_channel, make_rule, make_item):
    """新轮次产生的 pending 与当前 period_key 一致 -> 正常发送（不误杀）。"""
    item = make_item("滤芯", due_offset=0, months=6)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY, executor=_StubExecutor())
    handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")
    db.refresh(item)
    item.cycle_months = 6
    db.commit()

    # 新轮次命中 L0（今天 + 6 个月不是 L0），改为手工造一条与新轮次一致的 pending：
    row = db.query(Notification).one()
    from app.services.handle_service import period_key_of

    row.period_key = period_key_of(item)
    db.commit()
    sent, _failed, _fallback, canceled = ChannelExecutor(min_interval_seconds=0).execute(
        db.get(Channel, mock_channel.id), [DispatchEntry(content=row.content, rows=[row])]
    )
    db.refresh(row)
    assert sent == 1 and canceled == 0
    assert row.status == STATUS_SUCCESS


def test_retry_worker_cancels_stale_round(db, mock_channel, make_rule, make_item):
    """退避重发也必须复核：隔天补发时轮次已变 -> canceled，不补发旧轮次。"""
    from app.scheduler.retry_worker import retry_due_notifications
    from app.utils.timeutil import now_utc

    item = make_item("滤芯", due_offset=0, months=6)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY, executor=_StubExecutor())
    row = db.query(Notification).one()
    # 伪造"可立即重发"的 pending
    row.status = "pending"
    row.retry_count = 0
    row.scheduled_at = now_utc() - timedelta(minutes=5)
    db.commit()

    handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")
    attempted = retry_due_notifications()
    db.refresh(row)
    assert attempted == 0  # 取消不算"发送尝试"
    assert row.status == STATUS_CANCELED
    assert row.sent_at is None


def test_scan_run_watermark_still_done(db, mock_channel, make_rule, make_item):
    """复核只影响发送，不影响水位语义（同日不重复扫描）。"""
    make_item("滤芯", due_offset=7)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    run_rule(rule.id, "catchup", FAKE_TODAY)
    runs = db.query(ScanRun).filter(ScanRun.rule_id == rule.id).all()
    assert len(runs) == 1 and runs[0].status == STATUS_DONE
    assert (FAKE_TODAY + timedelta(days=0)).day == FAKE_TODAY.day
