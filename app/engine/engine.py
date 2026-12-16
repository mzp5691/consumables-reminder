"""提醒引擎主流程（v0.3）：候选 -> Trigger 命中 -> 轮次化幂等占位 -> 聚合 -> 发送 -> 水位。

铁律：
1. 先 INSERT notification(status=pending)（唯一索引冲突=本轮该事件已处理，跳过），再发送。
2. send 失败只改状态，绝不回滚扫描/去重落库。
3. scan_run (rule_id, scan_date, trigger_level) 唯一水位，按天幂等。
4. 轮次即时生效：每次扫描现读物品行、现算 round_anchor，不缓存轮次
   （"换完当天重跑"不产生旧轮次命中，靠候选评估而非去重拦截）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.exc import IntegrityError

import app.channels  # noqa: F401 触发通道注册
import app.engine.triggers  # noqa: F401 触发 trigger 注册
from app.channels.executor import ChannelExecutor, budget_mode
from app.database import SessionLocal
from app.engine.adapters import consumable_adapter  # noqa: F401 触发适配器注册
from app.engine.aggregator import DispatchEntry, build_batch_ref, should_aggregate
from app.engine.dedup import make_key, try_reserve
from app.engine.registry import get_subject_adapter, get_trigger
from app.engine.renderer import pick_template, render_aggregate, render_single
from app.models.channel import Channel
from app.models.reminder_rule import ReminderRule
from app.models.scan_run import STATUS_DONE, STATUS_FAILED, STATUS_RUNNING, ScanRun
from app.utils.logging_conf import get_logger
from app.utils.timeutil import now_utc, today_shanghai

logger = get_logger(__name__)


@dataclass
class ScanSummary:
    """一次规则扫描的结果摘要。"""

    rule_id: int
    scan_run_id: int | None = None
    scan_date: str = ""
    candidates: int = 0
    hit: int = 0
    reserved: int = 0
    skipped_dup: int = 0
    sent: int = 0
    failed: int = 0
    canceled: int = 0
    status: str = "skipped"
    error: str | None = None
    detail: str = ""


class ReminderEngine:
    """领域层核心：对'物品类型'零感知，类型差异由 Trigger 与 Adapter 承担。"""

    def __init__(self, session, today: date, scan_run_id: int, executor: ChannelExecutor | None = None):
        self.session = session
        self.today = today
        self.scan_run_id = scan_run_id
        self.executor = executor or ChannelExecutor()
        self.candidates = 0
        self.hit = 0
        self.reserved = 0
        self.skipped_dup = 0

    def execute(self, rule: ReminderRule) -> ScanSummary:
        adapter = get_subject_adapter(rule.subject_type)
        trigger = get_trigger(rule.trigger_type)
        scope = {
            "scope_type": rule.scope_type or "all",
            "scope_value": rule.scope_value or [],
            "max_advance_days": max(rule.advance_days or [0]),
            "followup_max_days": int(rule.followup_max_days or 0),
        }
        candidates = adapter.fetch_candidates(rule.trigger_type, scope, self.today)
        self.candidates = len(candidates)

        channel_row = self.session.get(Channel, rule.channel_id)
        if channel_row is None:
            raise ValueError(f"规则 {rule.id} 绑定的通道 {rule.channel_id} 不存在")

        # 1) Trigger 求值 + 轮次化幂等占位（两阶段铁律第一步）
        reserved: list[tuple[Any, Any, Any]] = []  # (row, subject, hit)
        for subject in candidates:
            if not subject.is_alertable(self.today):
                continue
            period_key = subject.period_key()
            for hit in trigger.evaluate(subject, rule, self.today):
                self.hit += 1
                key = make_key(
                    subject_type=subject.subject_type,
                    subject_id=subject.subject_id,
                    period_key=period_key,
                    event_part=hit.event_part,
                    rule_id=rule.id,
                )
                row = try_reserve(
                    self.session,
                    {
                        "subject_type": subject.subject_type,
                        "subject_id": subject.subject_id,
                        "subject_snapshot": subject.snapshot(),
                        "rule_id": rule.id,
                        "trigger_level": hit.trigger_level,
                        "event_kind": hit.event_kind,
                        "period_key": period_key,
                        "followup_seq": hit.followup_seq,
                        "overdue_days": hit.overdue_days,
                        "dedup_key": key,
                        "channel_id": rule.channel_id,
                        "target": channel_row.target or "",
                        "content": "",
                        "batch_ref": None,
                    },
                )
                if row is None:
                    self.skipped_dup += 1
                else:
                    self.reserved += 1
                    reserved.append((row, subject, hit))

        # 2) 渲染 + 发送计划（聚合 / 额度护栏 / 发送前轮次复核）
        sent = failed = fallback = canceled = 0
        if reserved:
            mode = budget_mode(rule.channel_id)
            force_aggregate = mode == "force_aggregate"
            entries = self._build_plan(rule, reserved, force_aggregate)
            # 两阶段：占位 INSERT 与内容渲染先提交（先落库后发送），
            # 释放 SQLite 写锁后再由 executor 独立会话更新行状态。
            self.session.commit()
            sent, failed, fallback, canceled = self.executor.execute(channel_row, entries)
            if fallback:
                logger.info(
                    "event=channel_budget_guard scan_run_id=%s rule_id=%s fallback=%s",
                    self.scan_run_id, rule.id, fallback,
                )
            if canceled:
                logger.info(
                    "event=send_canceled scan_run_id=%s rule_id=%s canceled=%s",
                    self.scan_run_id, rule.id, canceled,
                )

        return ScanSummary(
            rule_id=rule.id,
            scan_run_id=self.scan_run_id,
            scan_date=self.today.strftime("%Y-%m-%d"),
            candidates=self.candidates,
            hit=self.hit,
            reserved=self.reserved,
            skipped_dup=self.skipped_dup,
            sent=sent,
            failed=failed,
            canceled=canceled,
            status="done",
            detail=(
                f"候选 {self.candidates}，命中 {self.hit}，新占位 {self.reserved}，"
                f"去重跳过 {self.skipped_dup}，取消 {canceled}"
            ),
        )

    def _build_plan(
        self, rule: ReminderRule, reserved: list[tuple[Any, Any, Any]], force_aggregate: bool
    ) -> list[DispatchEntry]:
        """渲染内容并构造发送计划（超阈值/额度 80% 强制聚合，否则逐条）。"""
        entries: list[DispatchEntry] = []
        rows = [r for r, _, _ in reserved]
        subjects = [s for _, s, _ in reserved]
        need_aggregate = force_aggregate or should_aggregate(len(reserved), rule.aggregate_threshold)
        for row, subject, hit in reserved:
            template = pick_template(rule, hit.event_kind)
            row.content = render_single(
                template, subject, rule, self.today, hit.overdue_days, hit.followup_seq
            )
        if need_aggregate:
            batch_ref = build_batch_ref(self.scan_run_id, 1)
            if force_aggregate:
                batch_ref = f"budget_{batch_ref}"[:40]
            for row in rows:
                row.batch_ref = batch_ref
            aggregate_content = render_aggregate(rule.aggregate_template, subjects, rule, self.today)
            entries.append(DispatchEntry(content=aggregate_content, rows=rows))
        else:
            for row in rows:
                entries.append(DispatchEntry(content=row.content, rows=[row]))
        return entries


def _open_scan_run(session, rule: ReminderRule, today: date, trigger_source: str) -> ScanRun | None:
    """创建/复用当日水位。非 manual 触发遇 done 水位则跳过（按天幂等）。"""
    trigger_level = max(rule.advance_days or [0])
    existing = (
        session.query(ScanRun)
        .filter(
            ScanRun.rule_id == rule.id,
            ScanRun.scan_date == today,
            ScanRun.trigger_level == trigger_level,
        )
        .one_or_none()
    )
    if existing is not None:
        if trigger_source != "manual" and existing.status == STATUS_DONE:
            return None
        existing.trigger_source = trigger_source
        existing.status = STATUS_RUNNING
        existing.candidates = 0
        existing.hit = 0
        existing.sent = 0
        existing.failed = 0
        existing.error_detail = None
        existing.started_at = now_utc()
        existing.finished_at = None
        session.flush()
        return existing
    try:
        with session.begin_nested():
            run = ScanRun(
                rule_id=rule.id,
                scan_date=today,
                trigger_level=trigger_level,
                trigger_source=trigger_source,
                status=STATUS_RUNNING,
                started_at=now_utc(),
            )
            session.add(run)
            session.flush()
        return run
    except IntegrityError:
        # 并发兜底：另一个实例已建水位
        run = (
            session.query(ScanRun)
            .filter(
                ScanRun.rule_id == rule.id,
                ScanRun.scan_date == today,
                ScanRun.trigger_level == trigger_level,
            )
            .one_or_none()
        )
        if run is None:
            raise
        if trigger_source != "manual" and run.status == STATUS_DONE:
            return None
        run.status = STATUS_RUNNING
        run.started_at = now_utc()
        run.finished_at = None
        session.flush()
        return run


def run_rule(
    rule_id: int,
    trigger_source: str = "schedule",
    today: date | None = None,
    executor: ChannelExecutor | None = None,
) -> ScanSummary:
    """规则扫描统一入口（调度器/补扫/手动触发都走这里）。"""
    today = today or today_shanghai()
    session = SessionLocal()
    try:
        rule = session.get(ReminderRule, rule_id)
        if rule is None:
            return ScanSummary(rule_id=rule_id, status="not_found", scan_date=today.strftime("%Y-%m-%d"))
        if rule.enabled is not True and trigger_source != "manual":
            return ScanSummary(rule_id=rule_id, status="skipped_disabled", scan_date=today.strftime("%Y-%m-%d"))

        run = _open_scan_run(session, rule, today, trigger_source)
        if run is None:
            session.commit()
            return ScanSummary(
                rule_id=rule_id, scan_run_id=None, scan_date=today.strftime("%Y-%m-%d"),
                status="already_done",
                detail="当日水位已完成，按天幂等跳过",
            )
        session.commit()  # 提交水位，避免长事务

        engine = ReminderEngine(session, today, run.id, executor=executor)
        try:
            summary = engine.execute(rule)
            run = session.get(ScanRun, run.id)
            run.candidates = summary.candidates
            run.hit = summary.hit
            run.sent = summary.sent
            run.failed = summary.failed
            run.status = STATUS_DONE
            run.finished_at = now_utc()
            session.commit()
            logger.info(
                "event=scan_run_done scan_run_id=%s rule_id=%s %s",
                run.id, rule.id, summary.detail,
            )
            return summary
        except Exception as exc:
            session.rollback()
            session2 = SessionLocal()
            try:
                failed_run = session2.get(ScanRun, run.id)
                if failed_run is not None:
                    failed_run.status = STATUS_FAILED
                    failed_run.error_detail = str(exc)[:1000]
                    failed_run.finished_at = now_utc()
                    session2.commit()
            finally:
                session2.close()
            logger.exception("event=scan_run_failed scan_run_id=%s rule_id=%s", run.id, rule_id)
            return ScanSummary(
                rule_id=rule_id, scan_run_id=run.id, scan_date=today.strftime("%Y-%m-%d"),
                status="failed", error=str(exc),
            )
    finally:
        session.close()
