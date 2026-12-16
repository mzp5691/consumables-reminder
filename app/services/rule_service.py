"""规则服务（v0.3）：CRUD / 预览 / 测试发送 / 调度联动 / 退役占位符检测。"""
from __future__ import annotations

import logging
import re

from sqlalchemy.orm import Session

from app.channels.executor import create_channel_instance
from app.engine.registry import get_subject_adapter, get_trigger
from app.engine.renderer import pick_template, render_single, render_test_message
from app.models.channel import Channel
from app.models.notification import EVENT_LEVEL
from app.models.reminder_rule import (
    DEFAULT_ADVANCE_DAYS,
    DEFAULT_AGGREGATE_TEMPLATE,
    DEFAULT_TEMPLATES,
    OVERDUE_LABELS,
    RETIRED_PLACEHOLDERS,
    ReminderRule,
)
from app.scheduler.runner import refresh_rule_jobs
from app.utils.responses import ApiError, CODE_NOT_FOUND, CODE_PARAM
from app.utils.timeutil import (
    TRIGGER_SHORT_LABELS,
    format_datetime,
    next_scan_datetime,
    now_utc,
    today_shanghai,
)

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def get_rule(db: Session, rule_id: int) -> ReminderRule:
    row = db.get(ReminderRule, rule_id)
    if row is None:
        raise ApiError(CODE_NOT_FOUND, f"规则不存在：{rule_id}", http_status=404)
    return row


def check_channel(db: Session, channel_id: int) -> Channel:
    row = db.get(Channel, channel_id)
    if row is None:
        raise ApiError(CODE_PARAM, f"通道不存在：{channel_id}")
    return row


def retired_placeholders(template: str) -> list[str]:
    """检测模板中残留的退役占位符（管理页标黄提示改写）。"""
    used = set(_PLACEHOLDER_RE.findall(template or ""))
    return sorted(used & set(RETIRED_PLACEHOLDERS))


def to_view(db: Session, rule: ReminderRule) -> dict:
    channel = db.get(Channel, rule.channel_id)
    next_scan = next_scan_datetime(rule.scan_time) if rule.enabled else None
    return {
        "id": rule.id,
        "name": rule.name,
        "subject_type": rule.subject_type,
        "trigger_type": rule.trigger_type,
        "trigger_type_text": TRIGGER_SHORT_LABELS.get(rule.trigger_type, rule.trigger_type),
        "scope_type": rule.scope_type,
        "scope_value": rule.scope_value or [],
        "advance_days": rule.advance_days or [],
        "scan_time": rule.scan_time,
        "overdue_policy": rule.overdue_policy,
        "overdue_policy_text": OVERDUE_LABELS.get(rule.overdue_policy, rule.overdue_policy),
        "followup_interval_days": rule.followup_interval_days,
        "followup_max_days": rule.followup_max_days,
        "aggregate_threshold": rule.aggregate_threshold,
        "channel_id": rule.channel_id,
        "channel_name": channel.name if channel else "",
        "message_template": rule.message_template,
        "aggregate_template": rule.aggregate_template or "",
        "enabled": bool(rule.enabled),
        "next_scan_at": format_datetime(next_scan) if next_scan else "-",
        "retired_placeholders": retired_placeholders(rule.message_template),
    }


def create_rule(db: Session, payload: dict) -> ReminderRule:
    check_channel(db, int(payload["channel_id"]))
    trigger_type = payload.get("trigger_type", "cycle")
    rule = ReminderRule(
        name=payload["name"],
        subject_type=payload.get("subject_type", "consumable"),
        trigger_type=trigger_type,
        scope_type=payload.get("scope_type", "all"),
        scope_value=payload.get("scope_value") or [],
        advance_days=payload.get("advance_days") or list(DEFAULT_ADVANCE_DAYS.get(trigger_type, [0])),
        scan_time=payload.get("scan_time", "09:00"),
        overdue_policy=payload.get("overdue_policy", "followup"),
        followup_interval_days=payload.get("followup_interval_days", 2),
        followup_max_days=payload.get("followup_max_days", 60),
        aggregate_threshold=payload.get("aggregate_threshold", 5),
        channel_id=int(payload["channel_id"]),
        message_template=payload.get("message_template") or DEFAULT_TEMPLATES.get(trigger_type, ""),
        aggregate_template=payload.get("aggregate_template") or DEFAULT_AGGREGATE_TEMPLATE,
        enabled=bool(payload.get("enabled", True)),
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    refresh_rule_jobs()
    return rule


def update_rule(db: Session, rule_id: int, payload: dict) -> ReminderRule:
    rule = get_rule(db, rule_id)
    if "channel_id" in payload:
        check_channel(db, int(payload["channel_id"]))
    for key in (
        "name", "subject_type", "trigger_type", "scope_type", "scope_value", "advance_days",
        "scan_time", "overdue_policy", "followup_interval_days", "followup_max_days",
        "aggregate_threshold", "channel_id", "message_template", "aggregate_template", "enabled",
    ):
        if key in payload and payload[key] is not None:
            setattr(rule, key, payload[key])
    db.commit()
    db.refresh(rule)
    refresh_rule_jobs()
    return rule


def toggle_rule(db: Session, rule_id: int, enabled: bool) -> ReminderRule:
    rule = get_rule(db, rule_id)
    rule.enabled = bool(enabled)
    db.commit()
    refresh_rule_jobs()
    return rule


def delete_rule(db: Session, rule_id: int) -> None:
    rule = get_rule(db, rule_id)
    db.delete(rule)
    db.commit()
    refresh_rule_jobs()


def preview_rule(db: Session, rule_id: int) -> dict:
    """消息预览：取 1 条真实候选渲染（含追提醒文案的第二条预览）。"""
    rule = get_rule(db, rule_id)
    adapter = get_subject_adapter(rule.subject_type)
    trigger = get_trigger(rule.trigger_type)
    scope = {
        "scope_type": rule.scope_type or "all",
        "scope_value": rule.scope_value or [],
        "max_advance_days": max(rule.advance_days or [0]),
        "followup_max_days": int(rule.followup_max_days or 0),
    }
    today = today_shanghai()
    candidates = adapter.fetch_candidates(rule.trigger_type, scope, today)
    if not candidates:
        return {
            "preview": "（当前没有符合该规则的物品，无法预览。可检查规则范围与提前天数。）",
            "candidate_count": 0,
        }
    subject = candidates[0]
    hits = trigger.evaluate(subject, rule, today)
    overdue = hits[0].overdue_days if hits else None
    template = pick_template(rule, hits[0].event_kind if hits else EVENT_LEVEL)
    return {
        "preview": render_single(template, subject, rule, today, overdue),
        "candidate_count": len(candidates),
        "subject_title": subject.title,
    }


def test_send_rule(db: Session, rule_id: int) -> dict:
    """立即测试发送：经规则绑定通道发一条测试消息。"""
    rule = get_rule(db, rule_id)
    channel = check_channel(db, rule.channel_id)
    impl = create_channel_instance(channel)
    result = impl.send(channel.target, render_test_message(format_datetime(now_utc()), channel.name))
    return {"ok": result["ok"], "error_kind": result["error_kind"], "raw_error": result["raw_error"]}
