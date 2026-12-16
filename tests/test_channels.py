"""通道测试（v0.3）：错误分类、退避、额度护栏（逐条）、双通道切换、重试 worker。"""
from __future__ import annotations

from datetime import timedelta, timezone

import httpx
import pytest

import app.channels.pushplus as pp_module
import app.channels.wxpusher as wx_module
from app.channels.executor import budget_mode
from app.engine.engine import run_rule
from app.models.notification import Notification
from app.scheduler.retry_worker import retry_due_notifications
from app.utils.security import encrypt_config
from app.utils.timeutil import now_utc
from tests.conftest import FAKE_TODAY


def _mock_post(responses):
    """构造 httpx.post 替身队列：依次返回 Response 或抛异常。"""
    calls = {"n": 0}

    def fake_post(url, json=None, timeout=None):
        item = responses[min(calls["n"], len(responses) - 1)]
        calls["n"] += 1
        if isinstance(item, Exception):
            raise item
        return item

    return fake_post


# ---------------- PushPlus 错误分类 ----------------

def test_pushplus_success(monkeypatch):
    monkeypatch.setattr(pp_module.httpx, "post", _mock_post([httpx.Response(200, json={"code": 200, "msg": "ok"})]))
    from app.channels.pushplus import PushPlusChannel
    assert PushPlusChannel({"token": "t"}).send("topic1", "hello")["ok"] is True


def test_pushplus_code_903_is_config_error(monkeypatch):
    """真实 PushPlus code=903「用户令牌不正确」→ config_error（不重试）。"""
    monkeypatch.setattr(
        pp_module.httpx, "post",
        _mock_post([httpx.Response(200, json={"code": 903, "msg": "用户令牌不正确"})]),
    )
    from app.channels.pushplus import PushPlusChannel
    r = PushPlusChannel({"token": "bad"}).send("", "x")
    assert r["ok"] is False and r["error_kind"] == "config_error"


def test_pushplus_network_and_rate_and_content(monkeypatch):
    from app.channels.pushplus import PushPlusChannel
    ch = PushPlusChannel({"token": "t"})
    monkeypatch.setattr(pp_module.httpx, "post", _mock_post([httpx.ConnectError("refused")]))
    assert ch.send("", "x")["error_kind"] == "network"
    monkeypatch.setattr(pp_module.httpx, "post", _mock_post([httpx.Response(200, json={"code": 429, "msg": "请求频繁，触发限流"})]))
    assert ch.send("", "x")["error_kind"] == "rate_limited"
    monkeypatch.setattr(pp_module.httpx, "post", _mock_post([httpx.Response(200, json={"code": 500, "msg": "内容含敏感词被审核拒收"})]))
    assert ch.send("", "x")["error_kind"] == "invalid_content"
    monkeypatch.setattr(pp_module.httpx, "post", _mock_post([httpx.Response(502, text="bad gateway")]))
    assert ch.send("", "x")["error_kind"] == "network"


def test_pushplus_missing_token_config_error():
    from app.channels.pushplus import PushPlusChannel
    assert PushPlusChannel({}).send("", "x")["error_kind"] == "config_error"


# ---------------- WxPusher ----------------

def test_wxpusher_success_and_topic_parse(monkeypatch):
    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured.update(json or {})
        return httpx.Response(200, json={"code": 1000, "msg": "成功"})

    monkeypatch.setattr(wx_module.httpx, "post", fake_post)
    from app.channels.wxpusher import WxpusherChannel
    r = WxpusherChannel({"app_token": "AT"}).send("[123]", "hello")
    assert r["ok"] is True
    assert captured["topicIds"] == [123] and captured["contentType"] == 2


def test_wxpusher_config_error(monkeypatch):
    monkeypatch.setattr(
        wx_module.httpx, "post",
        _mock_post([httpx.Response(200, json={"code": 1002, "msg": "appToken 无效"})]),
    )
    from app.channels.wxpusher import WxpusherChannel
    assert WxpusherChannel({"app_token": "bad"}).send("[1]", "x")["error_kind"] == "config_error"


# ---------------- 额度护栏（BUG-1 回归：逐条生效） ----------------

def _seed_success_rows(db, channel_id, n):
    for i in range(n):
        db.add(Notification(
            subject_type="consumable", subject_id=1000 + i,
            subject_snapshot={}, rule_id=999, trigger_level=0,
            dedup_key=f"seed{i:04d}" + "0" * 32,
            channel_id=channel_id, target="", content="seed",
            status="success", scheduled_at=now_utc(), sent_at=now_utc(),
        ))
    db.commit()


def test_budget_guard_per_entry_overshoot(db, mock_channel, make_rule, make_item, monkeypatch):
    """预算 2、命中 3：只允许发 2 条，第 3 条落 pending(budget_fallback)；次日补发不重复。"""
    monkeypatch.setenv(f"CHANNEL_DAILY_BUDGET_{mock_channel.id}", "2")
    make_item("滤芯7", due_offset=7)
    make_item("滤芯3", due_offset=3)
    make_item("滤芯0", due_offset=0)
    rule = make_rule(channel_id=mock_channel.id, advance_days=[7, 3, 0])

    s = run_rule(rule.id, "schedule", FAKE_TODAY)
    assert s.hit == 3
    rows = db.query(Notification).filter(Notification.rule_id == rule.id).all()
    success = [r for r in rows if r.status == "success"]
    fallback = [r for r in rows if r.status == "pending" and r.batch_ref == "budget_fallback"]
    assert len(success) == 2 and len(fallback) == 1
    assert fallback[0].last_error and "额度" in fallback[0].last_error

    # 次日额度重置 -> worker 补发
    monkeypatch.setenv(f"CHANNEL_DAILY_BUDGET_{mock_channel.id}", "100")
    for r in fallback:
        r.scheduled_at = now_utc() - timedelta(days=1)
    db.commit()
    attempted = retry_due_notifications()
    assert attempted == 1
    db.refresh(fallback[0])
    assert fallback[0].status == "success"
    assert db.query(Notification).filter(Notification.rule_id == rule.id).count() == 3


def test_budget_guard_exhausted_from_start(db, mock_channel, make_rule, make_item, monkeypatch):
    """当日预算已用尽：新命中只落库 pending，不发送。"""
    _seed_success_rows(db, mock_channel.id, 3)
    monkeypatch.setenv(f"CHANNEL_DAILY_BUDGET_{mock_channel.id}", "3")
    assert budget_mode(mock_channel.id) == "exhausted"
    make_item("滤芯", due_offset=7)
    rule = make_rule(channel_id=mock_channel.id)
    s = run_rule(rule.id, "schedule", FAKE_TODAY)
    row = db.query(Notification).filter(Notification.rule_id == rule.id).one()
    assert row.status == "pending" and row.batch_ref == "budget_fallback"
    assert s.sent == 0


def test_budget_guard_force_aggregate(db, mock_channel, make_rule, make_item, monkeypatch):
    """达 80% 预算：强制聚合（规则阈值 0 也合并）。"""
    _seed_success_rows(db, mock_channel.id, 4)
    monkeypatch.setenv(f"CHANNEL_DAILY_BUDGET_{mock_channel.id}", "5")
    assert budget_mode(mock_channel.id) == "force_aggregate"
    for offset in (7, 3, 0):
        make_item(f"聚合{offset}", due_offset=offset)
    rule = make_rule(channel_id=mock_channel.id, advance_days=[7, 3, 0], aggregate_threshold=0)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    rows = db.query(Notification).filter(Notification.rule_id == rule.id).all()
    assert len(rows) == 3 and all(r.status == "success" for r in rows)
    assert len({r.batch_ref for r in rows}) == 1
    assert rows[0].batch_ref.startswith("budget_")


# ---------------- 重试 worker ----------------

def test_retry_worker_success_and_naive_dates(db, mock_channel):
    """pending 记录重发成功；SQLite naive/aware 混合时间不崩（BUG-2 回归）。"""

    def _mk(dedup, batch_ref, scheduled_at):
        row = Notification(
            subject_type="consumable", subject_id=1, subject_snapshot={},
            rule_id=1, trigger_level=0, dedup_key=dedup,
            channel_id=mock_channel.id, target="", content="重发内容",
            batch_ref=batch_ref, status="pending", scheduled_at=scheduled_at,
        )
        db.add(row)
        return row

    row_yesterday = _mk("bug2a" + "0" * 34, "budget_fallback", now_utc() - timedelta(days=1))
    row_today = _mk("bug2b" + "0" * 34, "budget_fallback", now_utc())
    row_normal = _mk("bug2c" + "0" * 34, None, now_utc() - timedelta(seconds=1))
    db.commit()
    for r in (row_yesterday, row_today, row_normal):
        db.expire(r)

    attempted = retry_due_notifications()
    assert attempted == 2
    db.refresh(row_yesterday); db.refresh(row_today); db.refresh(row_normal)
    assert row_yesterday.status == "success"
    assert row_normal.status == "success"
    assert row_today.status == "pending"


def test_retry_worker_backoff_and_exhaustion(db, mock_channel, make_rule, make_item):
    """可重试错误退避 1m/5m/15m，3 次后置 failed。"""
    from app.engine.registry import CHANNEL_REGISTRY, register_channel

    @register_channel("always_fail")
    class AlwaysFailChannel:
        def __init__(self, config):
            pass

        def send(self, recipient, content):
            return {"ok": False, "error_kind": "rate_limited", "raw_error": "too fast"}

        def test_connection(self):
            return {"ok": False, "error_kind": "rate_limited", "raw_error": "too fast"}

    make_item("退避滤芯", due_offset=7)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    row = db.query(Notification).filter(Notification.rule_id == rule.id).one()

    # 切通道类型为永远失败（验证通道插件可切换，业务代码零改动）
    mock_channel.channel_type = "always_fail"
    mock_channel.config = encrypt_config({})
    db.commit()
    row.status = "pending"
    row.retry_count = 0
    row.scheduled_at = now_utc() - timedelta(seconds=1)
    db.commit()

    for expected in (1, 2, 3):
        row.scheduled_at = now_utc() - timedelta(seconds=1)
        db.commit()
        retry_due_notifications()
        db.refresh(row)
        if expected < 3:
            assert row.status == "pending" and row.retry_count == expected
            assert row.scheduled_at.replace(tzinfo=timezone.utc) > now_utc()
        else:
            assert row.status == "failed" and "rate_limited" in (row.last_error or "")
    CHANNEL_REGISTRY.pop("always_fail", None)


def test_config_error_goes_straight_to_failed(db, mock_channel, make_rule, make_item):
    """config_error 不重试，立即置 failed、retry_count=0。"""
    from app.engine.registry import CHANNEL_REGISTRY, register_channel

    @register_channel("bad_config")
    class BadConfigChannel:
        def __init__(self, config):
            pass

        def send(self, recipient, content):
            return {"ok": False, "error_kind": "config_error", "raw_error": "token 无效"}

        def test_connection(self):
            return {"ok": False, "error_kind": "config_error", "raw_error": "token 无效"}

    make_item("配置错滤芯", due_offset=7)
    mock_channel.channel_type = "bad_config"
    db.commit()
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    row = db.query(Notification).filter(Notification.rule_id == rule.id).one()
    assert row.status == "failed" and "config_error" in (row.last_error or "")
    assert row.retry_count == 0
    CHANNEL_REGISTRY.pop("bad_config", None)


def test_channel_switch_no_code_change(db, mock_channel, make_rule, make_item):
    """改规则绑定 channel_id 即完成通道切换。"""
    from app.models.channel import Channel

    make_item("切换滤芯", due_offset=7)
    backup = Channel(name="备用", channel_type="mock", config=encrypt_config({}), target="", enabled=True)
    db.add(backup)
    db.commit()
    db.refresh(backup)
    rule = make_rule(channel_id=mock_channel.id)
    run_rule(rule.id, "schedule", FAKE_TODAY)
    row = db.query(Notification).filter(Notification.rule_id == rule.id).one()
    assert row.channel_id == mock_channel.id

    rule.channel_id = backup.id
    db.commit()
    # 新轮次（改 due）制造新命中
    from app.models.consumable import Consumable
    item = db.get(Consumable, row.subject_id)
    item.next_due_date = FAKE_TODAY + timedelta(days=3)
    db.commit()
    s = run_rule(rule.id, "manual", FAKE_TODAY)
    assert s.reserved == 1
    new_row = db.query(Notification).filter(
        Notification.rule_id == rule.id, Notification.channel_id == backup.id
    ).one()
    assert new_row.trigger_level == 3
