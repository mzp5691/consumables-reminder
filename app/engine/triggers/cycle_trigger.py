"""周期型触发算法：提前 N 天级别 + 逾期按间隔追提醒（受上限约束）。"""
from __future__ import annotations

from datetime import date

from app.engine.registry import register_trigger
from app.engine.subject import ReminderSubject
from app.engine.trigger import TriggerHit, followup_hit, level_hit
from app.models.reminder_rule import OVERDUE_FOLLOWUP
from app.utils.timeutil import days_left


@register_trigger("cycle")
class CycleTrigger:
    """next_due_date 已由 handle_service / 创建时算好并落库（轮次锚点）。"""

    def evaluate(self, subject: ReminderSubject, rule, today: date) -> list[TriggerHit]:
        if subject.due_date is None:
            return []
        dl = days_left(subject.due_date, today)
        advance_days = set(rule.advance_days or [])

        if dl >= 0:
            # 级别提醒：每轮每级只发一次（去重键含级别）
            return [level_hit(dl, dl)] if dl in advance_days else []

        # 已超期：仅 followup 策略追提醒
        if rule.overdue_policy != OVERDUE_FOLLOWUP:
            return []
        overdue = -dl
        max_days = int(rule.followup_max_days or 0)
        if max_days > 0 and overdue > max_days:
            return []  # 超过追提醒上限：仅在清单页红色标记，不再推送
        interval = max(1, int(rule.followup_interval_days or 1))
        if overdue % interval != 0:
            return []  # 只在"已超天数 ÷ 间隔"整除的当天产出批次（漏扫顺延到下一个批次日）
        return [followup_hit(overdue, overdue // interval)]
