"""家庭物品适配器（唯一一期实现）：候选查询 -> 统一 ReminderSubject 映射（三类型统一）。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.database import SessionLocal
from app.engine.registry import register_subject
from app.engine.subject import ReminderSubject
from app.models.consumable import ITEM_STATUS_IN_USE, STATUS_TEXTS, Consumable
from app.utils.timeutil import TRIGGER_CYCLE, TRIGGER_EXPIRY, TRIGGER_STOCK, to_local


@register_subject("consumable")
class ConsumableSubjectAdapter:
    """把物品表翻译为可提醒对象；领域层其余代码对'物品类型'零感知。"""

    def fetch_candidates(
        self, trigger_type: str, scope: dict[str, Any], today: date
    ) -> list[ReminderSubject]:
        max_advance = int(scope.get("max_advance_days", 0) or 0)
        silence_days = int(scope.get("followup_max_days", 0) or 0)
        window_end = today + timedelta(days=max_advance)
        window_start = today - timedelta(days=silence_days)

        session = SessionLocal()
        try:
            query = session.query(Consumable).filter(
                Consumable.is_deleted.is_(False),
                Consumable.status == ITEM_STATUS_IN_USE,
                Consumable.trigger_type == trigger_type,
            )
            scope_type = scope.get("scope_type", "all")
            scope_value = scope.get("scope_value") or []
            if scope_type == "category" and scope_value:
                query = query.filter(Consumable.category.in_(scope_value))
            elif scope_type == "subjects" and scope_value:
                ids = [int(s) for s in scope_value]
                query = query.filter(Consumable.id.in_(ids))

            if trigger_type == TRIGGER_CYCLE:
                query = query.filter(
                    Consumable.next_due_date.isnot(None),
                    Consumable.next_due_date >= window_start,
                    Consumable.next_due_date <= window_end,
                ).order_by(Consumable.next_due_date.asc())
            elif trigger_type == TRIGGER_EXPIRY:
                query = query.filter(
                    Consumable.expiry_date.isnot(None),
                    Consumable.expiry_date >= window_start,
                    Consumable.expiry_date <= window_end,
                ).order_by(Consumable.expiry_date.asc())
            elif trigger_type != TRIGGER_STOCK:
                return []

            rows = query.all()
            return [self._to_subject(row) for row in rows]
        finally:
            session.close()

    def describe_subject(self, subject_id: int) -> ReminderSubject | None:
        session = SessionLocal()
        try:
            row = session.get(Consumable, subject_id)
            if row is None or row.is_deleted:
                return None
            return self._to_subject(row)
        finally:
            session.close()

    @staticmethod
    def _to_subject(row: Consumable) -> ReminderSubject:
        trigger_type = row.trigger_type or TRIGGER_EXPIRY
        due_date = row.next_due_date if trigger_type == TRIGGER_CYCLE else row.expiry_date
        if trigger_type == TRIGGER_STOCK:
            due_date = None
        last_handled_date = (
            to_local(row.last_handled_at).date().strftime("%Y-%m-%d")
            if row.last_handled_at
            else None
        )
        metric = {
            "category": row.category,
            "unit": row.unit or "",
            "current_stock": float(row.current_stock) if row.current_stock is not None else None,
            "low_stock_threshold": (
                float(row.low_stock_threshold) if row.low_stock_threshold is not None else None
            ),
            "next_due_date": row.next_due_date.strftime("%Y-%m-%d") if row.next_due_date else "",
            "expiry_date": row.expiry_date.strftime("%Y-%m-%d") if row.expiry_date else "",
            "last_replaced_date": (
                row.last_replaced_date.strftime("%Y-%m-%d") if row.last_replaced_date else ""
            ),
            "cycle_months": row.cycle_months,
            "cycle_days": row.cycle_days,
            "last_handled_date": last_handled_date,
            "status_text": STATUS_TEXTS.get(row.status, row.status),
        }
        return ReminderSubject(
            subject_type="consumable",
            subject_id=row.id,
            title=row.name,
            trigger_type=trigger_type,
            due_date=due_date,
            status=row.status,
            metric=metric,
            extras={"remark": row.remark or ""},
        )
