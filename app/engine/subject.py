"""领域层协议：ReminderSubject + SubjectAdapter + Trigger。

v0.3 关键点：`period_key()` 是轮次化去重的锚点（ARCHITECTURE v1.2 §2）——
周期型 = `c:<下次到期日>` / 保质期型 = `e:<到期日>` / 库存型 = `s:<上次补货日|init>`。
换轮次（更换/补货）后 period_key 变化 → 所有级别重新可发。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

from app.utils.timeutil import (
    TRIGGER_CYCLE,
    TRIGGER_EXPIRY,
    TRIGGER_STOCK,
    format_date,
)


@dataclass
class ReminderSubject:
    """统一可提醒对象（三类型共用），一切'物品'细节由适配器映射进来。"""

    subject_type: str
    subject_id: int
    title: str
    trigger_type: str
    due_date: date | None
    status: str
    metric: dict[str, Any] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)

    def period_key(self) -> str:
        """本轮锚点（去重键第一段）：c:日期 / e:日期 / s:补货日|init。"""
        if self.trigger_type == TRIGGER_CYCLE:
            return f"c:{format_date(self.due_date)}" if self.due_date else "c:none"
        if self.trigger_type == TRIGGER_EXPIRY:
            return f"e:{format_date(self.due_date)}" if self.due_date else "e:none"
        # 库存型：以上一次处理（补货）日期为基准；未处理过取 init
        last_handled = self.metric.get("last_handled_date")
        return f"s:{last_handled or 'init'}"

    def round_anchor(self) -> str:
        """兼容别名（v0.3 早期命名），语义同 period_key()。"""
        return self.period_key()

    def is_alertable(self, today: date) -> bool:
        """状态维度是否参与提醒（归档/停用不提醒）。"""
        if self.status != "in_use":
            return False
        if self.trigger_type in (TRIGGER_CYCLE, TRIGGER_EXPIRY):
            return self.due_date is not None
        return True

    def snapshot(self) -> dict[str, Any]:
        """发送时关键快照（JSON 安全，防对象被改后无法追溯）。"""
        return {
            "subject_type": self.subject_type,
            "subject_id": self.subject_id,
            "title": self.title,
            "name": self.title,
            "trigger_type": self.trigger_type,
            "due_date": format_date(self.due_date),
            "status": self.status,
            "metric": dict(self.metric),
            "extras": dict(self.extras),
        }


class SubjectAdapter(Protocol):
    """对象类型适配器协议。"""

    subject_type: str

    def fetch_candidates(
        self,
        trigger_type: str,
        scope: dict[str, Any],
        today: date,
    ) -> list[ReminderSubject]:
        """按规则类型/范围/窗口产出候选对象。"""
        ...

    def describe_subject(self, subject_id: int) -> ReminderSubject | None:
        """按 ID 描述单个对象（消息预览用）。"""
        ...
