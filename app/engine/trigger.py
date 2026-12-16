"""Trigger 协议 + TriggerHit（v0.3 新增）。

引擎按 rule.trigger_type 从 TriggerRegistry 取对应实现，
evaluate(subject, rule, today) 产出 TriggerHit 列表；
差异全部收敛在 trigger 内，引擎流程不变。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from app.engine.subject import ReminderSubject
from app.models.notification import EVENT_FOLLOWUP, EVENT_LEVEL


@dataclass
class TriggerHit:
    """一次命中。event_part 用于去重键第二段（L7 / F2 / F1）。"""

    event_kind: str            # level / followup
    trigger_level: int         # 提前天数（0=当日/即时）
    event_part: str            # 去重事件段
    days_left: int | None = None
    overdue_days: int | None = None
    followup_seq: int | None = None   # 第几批追提醒（级别提醒为 None）


def level_hit(level: int, days_left: int | None) -> TriggerHit:
    return TriggerHit(EVENT_LEVEL, level, f"L{level}", days_left, None, None)


def followup_hit(overdue_days: int, followup_seq: int) -> TriggerHit:
    """追提醒命中：event_part = F{seq}，seq = overdue_days // interval。"""
    return TriggerHit(EVENT_FOLLOWUP, 0, f"F{followup_seq}", None, overdue_days, followup_seq)


class Trigger(Protocol):
    """触发算法协议：只回答'这一轮命中了什么事件'。"""

    trigger_type: str

    def evaluate(self, subject: ReminderSubject, rule: Any, today: date) -> list[TriggerHit]:
        ...
