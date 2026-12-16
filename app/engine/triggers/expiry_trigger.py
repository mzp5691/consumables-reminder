"""保质期型触发算法：提前 N 天级别 + 过期仅提醒一次（F1）。"""
from __future__ import annotations

from datetime import date

from app.engine.registry import register_trigger
from app.engine.subject import ReminderSubject
from app.engine.trigger import TriggerHit, followup_hit, level_hit
from app.models.reminder_rule import OVERDUE_NONE
from app.utils.timeutil import days_left


@register_trigger("expiry")
class ExpiryTrigger:
    def evaluate(self, subject: ReminderSubject, rule, today: date) -> list[TriggerHit]:
        if subject.due_date is None:
            return []
        dl = days_left(subject.due_date, today)
        advance_days = set(rule.advance_days or [])

        if dl >= 0:
            return [level_hit(dl, dl)] if dl in advance_days else []

        # 已过期：提醒一次即归档（event_part 恒为 F1 / seq 恒 1，同轮次天然只发一次）
        if rule.overdue_policy == OVERDUE_NONE:
            return []
        overdue = -dl
        max_days = int(rule.followup_max_days or 0)
        if max_days > 0 and overdue > max_days:
            return []
        return [followup_hit(overdue, 1)]
