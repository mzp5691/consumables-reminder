"""通道执行器：发送前轮次复核 + 每日额度护栏 + 平滑限速 + 结果落库。

约定（TASKS 三.10 / ARCHITECTURE v1.2 §2.3）：
- **发送前复核 period_key**：取候选与占位之间用户可能刚点"已更换"，
  重读对象当前 period_key，与 notification.period_key 不一致 -> status='canceled'，
  绝不发送（避免刚换完就收到"该换了"）；canceled 与 failed 分开，不计入失败率。
- send 前查该通道当日（上海自然日）success 条数：
  达预算 80% -> 强制聚合（budget_mode=force_aggregate）
  达预算 100% -> 不再发送，剩余 pending 标 batch_ref=budget_fallback（budget_mode=exhausted）
- 错误分类仅 network/rate_limited/unknown 可重试；config_error/invalid_content 立即 failed。
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta

from sqlalchemy import func, select

import app.engine.adapters  # noqa: F401 触发 SubjectAdapter 注册（复核轮次用）
from app.channels.base import NON_RETRYABLE_KINDS, SendResult
from app.config import settings
from app.database import SessionLocal
from app.engine.registry import get_channel_class, get_subject_adapter
from app.models.channel import Channel
from app.models.notification import (
    BUDGET_FALLBACK_REF,
    STATUS_CANCELED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SUCCESS,
    Notification,
)
from app.utils.logging_conf import get_logger
from app.utils.security import decrypt_config
from app.utils.timeutil import local_day_bounds_utc, now_utc, today_shanghai

logger = get_logger(__name__)

CANCEL_REASON = "轮次已变更（用户已处理该物品），本条取消发送"


def create_channel_instance(channel_row: Channel):
    """按通道行构建插件实例（config 解密）。"""
    cls = get_channel_class(channel_row.channel_type)
    return cls(decrypt_config(channel_row.config))


def current_period_key(subject_type: str, subject_id: int) -> str | None:
    """现查对象当前轮次锚点；返回 None 表示对象已删除/不可提醒。"""
    try:
        adapter = get_subject_adapter(subject_type)
    except KeyError:
        logger.warning("event=period_key_no_adapter subject_type=%s", subject_type)
        return None
    subject = adapter.describe_subject(subject_id)
    if subject is None or not subject.is_alertable(today_shanghai()):
        return None
    return subject.period_key()


def today_success_count(channel_id: int) -> int:
    """该通道当日已成功条数——额度统计口径，按业务时区（today_shanghai）自然日过滤。"""
    start_utc, end_utc = local_day_bounds_utc(today_shanghai())
    session = SessionLocal()
    try:
        stmt = (
            select(func.count(Notification.id))
            .where(
                Notification.channel_id == channel_id,
                Notification.status == STATUS_SUCCESS,
                Notification.sent_at >= start_utc,
                Notification.sent_at < end_utc,
            )
        )
        return int(session.scalar(stmt) or 0)
    finally:
        session.close()


def budget_mode(channel_id: int) -> str:
    """normal / force_aggregate / exhausted 三档护栏。"""
    usage = today_success_count(channel_id)
    budget = settings.channel_budget(channel_id)
    if budget <= 0:
        return "exhausted"
    if usage >= budget:
        return "exhausted"
    if usage >= budget * 0.8:
        return "force_aggregate"
    return "normal"


class ChannelExecutor:
    """发送执行器。引擎与重试 worker 共用。"""

    def __init__(self, min_interval_seconds: float | None = None) -> None:
        self._min_interval = (
            min_interval_seconds
            if min_interval_seconds is not None
            else settings.SEND_MIN_INTERVAL_SECONDS
        )
        self._last_send_ts: float = 0.0

    def _throttle(self) -> None:
        """令牌桶式平滑限速：默认 1 条 / SEND_MIN_INTERVAL_SECONDS 秒。"""
        if self._min_interval <= 0:
            return
        now = time.monotonic()
        wait = self._last_send_ts + self._min_interval - now
        if wait > 0:
            time.sleep(wait)
        self._last_send_ts = time.monotonic()

    def _recheck_rows(self, rows: list[Notification]) -> tuple[list[Notification], int]:
        """发送前复核 period_key：轮次已变的行置 canceled 并剔除出本次发送。"""
        alive: list[Notification] = []
        canceled = 0
        cache: dict[tuple[str, int], str | None] = {}
        for row in rows:
            # period_key 为空的旧记录无从复核（v0.2 遗留 pending），按原样发送
            if not row.period_key:
                alive.append(row)
                continue
            cache_key = (row.subject_type, row.subject_id)
            if cache_key not in cache:
                cache[cache_key] = current_period_key(row.subject_type, row.subject_id)
            now_key = cache[cache_key]
            if now_key is None or now_key != (row.period_key or ""):
                row.status = STATUS_CANCELED
                row.last_error = CANCEL_REASON
                canceled += 1
                logger.info(
                    "event=send_canceled_period_changed notification_id=%s subject=%s/%s "
                    "old_period=%s now_period=%s",
                    row.id, row.subject_type, row.subject_id, row.period_key, now_key,
                )
                continue
            alive.append(row)
        return alive, canceled

    def execute(self, channel_row: Channel, entries: list) -> tuple[int, int, int, int]:
        """执行发送计划（entries: list[DispatchEntry]），逐条更新 notification 状态。

        三条护栏顺序：① 轮次复核（canceled，不发）② 额度护栏（pending 顺延）
        ③ 平滑限速 + 实际发送。通道宕机绝不回滚扫描——reserve 已提交落库。

        返回 (sent, failed, budget_fallback, canceled)。
        """
        sent = failed = fallback = canceled = 0
        channel_impl = create_channel_instance(channel_row)
        session = SessionLocal()
        try:
            budget = settings.channel_budget(channel_row.id)
            usage = today_success_count(channel_row.id)  # 起始额度用量
            for entry in entries:
                rows = [
                    session.get(Notification, row_id)
                    for row_id in [r.id for r in entry.rows]
                ]
                rows = [r for r in rows if r is not None]
                if not rows:
                    continue
                # ① 发送前轮次复核：用户可能刚点了"已更换"，旧轮次 pending 必须作废
                rows, canceled_now = self._recheck_rows(rows)
                canceled += canceled_now
                if not rows:
                    continue
                # ② 额度护栏：每发一条前重新核算（含本次扫描已发出的条数）
                if budget <= 0 or usage >= budget:
                    for row in rows:
                        row.batch_ref = BUDGET_FALLBACK_REF
                        row.status = STATUS_PENDING
                        row.last_error = "今日通道发送额度已达上限，顺延待发（可手动重发）"
                    fallback += len(rows)
                    logger.info(
                        "event=channel_budget_guard channel_id=%s usage=%s budget=%s "
                        "skipped=%s mode=exhausted",
                        channel_row.id, usage, budget, len(rows),
                    )
                    continue
                self._throttle()
                result: SendResult = channel_impl.send(channel_row.target, entry.content)
                if result["ok"]:
                    for row in rows:
                        row.status = STATUS_SUCCESS
                        row.sent_at = now_utc()
                        row.last_error = None
                    sent += len(rows)
                    usage += len(rows)  # 本次扫描内的额度消耗实时累加
                    logger.info(
                        "event=channel_send_ok channel_id=%s rows=%s content=%s",
                        channel_row.id, len(rows), entry.content[:80],
                    )
                else:
                    kind = result["error_kind"]
                    raw = (result["raw_error"] or "")[:450]
                    if kind in NON_RETRYABLE_KINDS:
                        for row in rows:
                            row.status = STATUS_FAILED
                            row.last_error = f"[{kind}] {raw}"
                        failed += len(rows)
                    else:
                        # 可重试错误：保持 pending，scheduled_at 推进到下次退避时刻
                        for row in rows:
                            row.status = STATUS_PENDING
                            row.retry_count = (row.retry_count or 0) + 1
                            backoff_idx = min(row.retry_count, len(settings.retry_backoff_list)) - 1
                            backoff_idx = max(backoff_idx, 0)
                            row.scheduled_at = now_utc() + timedelta(
                                seconds=settings.retry_backoff_list[backoff_idx]
                            )
                            row.last_error = f"[{kind}] {raw}"
                        logger.warning(
                            "event=channel_send_retry channel_id=%s error_kind=%s rows=%s raw=%s",
                            channel_row.id, kind, len(rows), raw,
                        )
                    logger.info(
                        "event=channel_send_fail channel_id=%s error_kind=%s rows=%s raw=%s",
                        channel_row.id, kind, len(rows), raw,
                    )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return sent, failed, fallback, canceled
