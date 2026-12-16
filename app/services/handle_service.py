"""一键处理服务（v0.3）：单事务写日志 + 重置轮次 + 按钮级幂等。

语义（PRD B 表）：
- cycle  + replaced  -> 记日志、last_replaced_date=处理日期、next_due 重算（新轮次）
- expiry + consumed/discarded -> 记日志、status=archived（不再提醒，历史归档可见）
- stock  + restocked -> 记日志、current_stock 恢复（默认阈值 2 倍，可手填）
幂等：replacement_log UNIQUE(subject_id, action, handled_date) 冲突 -> created=false，
不报错、不重复计时、状态字段只被更新一次。旧轮次通知记录永不删除。

操作人必填（每人一个账号）：operator 一律取当前登录用户。
"""
from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.engine.adapters.consumable_adapter import ConsumableSubjectAdapter
from app.models.consumable import ITEM_STATUS_ARCHIVED, Consumable
from app.models.replacement_log import (
    ACTION_LABELS,
    ALLOWED_ACTIONS,
    ReplacementLog,
)
from app.services.item_service import get_item, to_view
from app.utils.responses import ApiError, CODE_ACTION_MISMATCH, CODE_PARAM
from app.utils.timeutil import TRIGGER_CYCLE, TRIGGER_EXPIRY, TRIGGER_STOCK, add_cycle, now_utc

logger = logging.getLogger(__name__)


def period_key_of(item: Consumable) -> str:
    """物品当前轮次锚点（与引擎/执行器同一份计算，避免口径漂移）。"""
    return ConsumableSubjectAdapter._to_subject(item).period_key()


def _decimal_or_none(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def handle_item(
    db: Session,
    item_id: int,
    action: str,
    handled_date: date,
    operator: str,
    note: str | None = None,
    cost: float | None = None,
    quantity: float | None = None,
    amount: float | None = None,
) -> dict:
    """一键处理：返回 {created, log_id, next_due_date?, new_period_key, message}。

    cost/amount 二选一（amount 为兼容旧名）。operator 必填。
    """
    if not operator or not str(operator).strip():
        raise ApiError(CODE_PARAM, "处理人不能为空（需登录后操作）")
    operator = str(operator).strip()
    if cost is None and amount is not None:
        cost = amount

    item = get_item(db, item_id)
    trigger_type = item.trigger_type

    # ① 动作与类型必须匹配（2004）
    allowed = ALLOWED_ACTIONS.get(trigger_type, ())
    if action not in allowed:
        raise ApiError(
            CODE_ACTION_MISMATCH,
            f"「{ACTION_LABELS.get(action, action)}」与当前提醒类型（{trigger_type}）不匹配，"
            f"允许的动作：{'/'.join(ACTION_LABELS[a] for a in allowed)}",
        )

    # ② 幂等：先 INSERT 日志（唯一索引兜底），冲突即重复提交
    log = ReplacementLog(
        subject_id=item.id,
        action=action,
        handled_date=handled_date,
        note=note,
        cost=_decimal_or_none(cost),
        quantity=_decimal_or_none(quantity),
        operator=operator,
        created_at=now_utc(),
    )
    try:
        db.add(log)
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(ReplacementLog)
            .filter(
                ReplacementLog.subject_id == item_id,
                ReplacementLog.action == action,
                ReplacementLog.handled_date == handled_date,
            )
            .one_or_none()
        )
        logger.info(
            "event=handle_duplicate item_id=%s action=%s handled_date=%s operator=%s",
            item_id, action, handled_date, operator,
        )
        current = get_item(db, item_id)
        return {
            "created": False,
            "log_id": existing.id if existing else None,
            "action": action,
            "action_label": ACTION_LABELS.get(action, action),
            "handled_date": handled_date.strftime("%Y-%m-%d"),
            "item_id": item_id,
            "next_due_date": (
                current.next_due_date.strftime("%Y-%m-%d") if current.next_due_date else None
            ),
            "new_period_key": period_key_of(current),
            "message": "已处理过、本次未重复记录（幂等）",
        }

    # ③ 更新基准（轮次重置）
    next_due_text: str | None = None
    if trigger_type == TRIGGER_CYCLE:
        item.last_replaced_date = handled_date
        item.next_due_date = add_cycle(handled_date, item.cycle_months, item.cycle_days)
        next_due_text = item.next_due_date.strftime("%Y-%m-%d") if item.next_due_date else None
    elif trigger_type == TRIGGER_EXPIRY:
        item.status = ITEM_STATUS_ARCHIVED
    elif trigger_type == TRIGGER_STOCK:
        threshold = Decimal(str(item.low_stock_threshold or 0))
        item.current_stock = _decimal_or_none(quantity) if quantity is not None else threshold * 2

    item.last_handled_at = now_utc()
    db.commit()
    db.refresh(item)

    new_period_key = period_key_of(item)
    logger.info(
        "event=handle_ok item_id=%s action=%s handled_date=%s next_due=%s stock=%s operator=%s",
        item_id, action, handled_date, next_due_text, item.current_stock, operator,
    )
    return {
        "created": True,
        "log_id": log.id,
        "action": action,
        "action_label": ACTION_LABELS.get(action, action),
        "handled_date": handled_date.strftime("%Y-%m-%d"),
        "item_id": item_id,
        "next_due_date": next_due_text,
        "new_period_key": new_period_key,
        # 数量按数值返回（与 schemas/handle.py 的 float 声明一致）；展示层需要时再用 fmt_qty
        "current_stock": (
            float(item.current_stock) if item.current_stock is not None else None
        ),
        "message": (
            f"已记录「{ACTION_LABELS.get(action, action)}」"
            + (f"，下次到期 {next_due_text}" if next_due_text else "")
        ),
        "item": to_view(item),
    }


def list_item_history(db: Session, item_id: int) -> list[dict]:
    """物品处理时间线（倒序）。"""
    get_item(db, item_id)
    rows = (
        db.query(ReplacementLog)
        .filter(ReplacementLog.subject_id == item_id)
        .order_by(ReplacementLog.handled_date.desc(), ReplacementLog.id.desc())
        .all()
    )
    return [_log_view(r) for r in rows]


def list_history(
    db: Session,
    subject_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = 1,
    size: int = 50,
) -> dict:
    """全局处理历史（可按物品/日期筛选），供时间线渲染。"""
    page = max(1, int(page))
    size = min(max(1, int(size)), 200)
    query = db.query(ReplacementLog)
    if subject_id:
        query = query.filter(ReplacementLog.subject_id == subject_id)
    if date_from:
        query = query.filter(ReplacementLog.handled_date >= date_from)
    if date_to:
        query = query.filter(ReplacementLog.handled_date <= date_to)
    total = query.count()
    rows = (
        query.order_by(ReplacementLog.handled_date.desc(), ReplacementLog.id.desc())
        .offset((page - 1) * size)
        .limit(size)
        .all()
    )
    names = {
        c.id: c.name
        for c in db.query(Consumable.id, Consumable.name).filter(
            Consumable.id.in_([r.subject_id for r in rows] or [0])
        )
    }
    items = []
    for row in rows:
        view = _log_view(row)
        view["subject_name"] = names.get(row.subject_id, f"#{row.subject_id}")
        items.append(view)
    return {"total": total, "page": page, "size": size, "items": items}


def _log_view(row: ReplacementLog) -> dict:
    return {
        "id": row.id,
        "subject_id": row.subject_id,
        "action": row.action,
        "action_label": ACTION_LABELS.get(row.action, row.action),
        "handled_date": row.handled_date.strftime("%Y-%m-%d"),
        "note": row.note or "",
        "cost": float(row.cost) if row.cost is not None else None,
        "quantity": float(row.quantity) if row.quantity is not None else None,
        "operator": row.operator or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
