"""家庭物品服务（v0.3）：CRUD / 三类型筛选 / 状态现算 / 首页三卡汇总。"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models.consumable import (
    ITEM_STATUS_ARCHIVED,
    ITEM_STATUS_DISABLED,
    ITEM_STATUS_IN_USE,
    STATUS_TEXTS,
    Consumable,
)
from app.models.replacement_log import ACTION_CONSUMED, ACTION_REPLACED, ACTION_RESTOCKED
from app.schemas.consumable import validate_item_branch
from app.utils.responses import ApiError, CODE_NOT_FOUND, CODE_PARAM
from app.utils.timeutil import (
    SOON_WINDOW_DAYS,
    TRIGGER_CYCLE,
    TRIGGER_EXPIRY,
    TRIGGER_SHORT_LABELS,
    TRIGGER_STOCK,
    add_cycle,
    compute_item_status,
    fmt_qty,
    format_date,
    format_datetime,
    today_shanghai,
)

logger = logging.getLogger(__name__)

# 各类型的一键处理动作与按钮文案
HANDLE_BUTTONS: dict[str, dict[str, str]] = {
    TRIGGER_CYCLE: {"action": ACTION_REPLACED, "label": "已更换"},
    TRIGGER_EXPIRY: {"action": ACTION_CONSUMED, "label": "已用完"},
    TRIGGER_STOCK: {"action": ACTION_RESTOCKED, "label": "已补货"},
}

VIEW_TABS: dict[str, str] = {
    "due": "该换了",
    "soon": "快到期",
    "stock": "该补货",
    "all": "全部",
    "archived": "历史归档",
}


def _view_condition(view: str, today: date):
    """把 view（due/soon/stock/archived/all）翻译为 SQL 条件。

    口径（卡片按提醒类型划分）：
    - due「该换了」= 只展示周期型：next_due_date <= 今天+7
      （含已超期(红) / 今天该换(红) / 还剩N天(黄)，完整紧迫度梯度）
    - soon「快到期」= 只展示保质期型：expiry_date <= 今天+7
      （含已过期(红，"已超 N 天") / 今天(红) / 还剩N天(黄)）
    - 两个 view 条件互斥（按 trigger_type 划分），due ∪ soon ∪ stock
      覆盖原来按日期混排时两个 view 的全部物品，任何物品不从首页消失。
    """
    soon_end = today + timedelta(days=SOON_WINDOW_DAYS)
    if view == "due":
        return and_(
            Consumable.trigger_type == TRIGGER_CYCLE,
            Consumable.next_due_date.isnot(None),
            Consumable.next_due_date <= soon_end,
        )
    if view == "soon":
        return and_(
            Consumable.trigger_type == TRIGGER_EXPIRY,
            Consumable.expiry_date.isnot(None),
            Consumable.expiry_date <= soon_end,
        )
    if view == "stock":
        return and_(
            Consumable.trigger_type == TRIGGER_STOCK,
            Consumable.current_stock.isnot(None),
            Consumable.low_stock_threshold.isnot(None),
            Consumable.current_stock <= Consumable.low_stock_threshold,
        )
    if view == "archived":
        return Consumable.status == ITEM_STATUS_ARCHIVED
    return None


def _base_query(db: Session, view: str | None, today: date):
    query = db.query(Consumable).filter(Consumable.is_deleted.is_(False))
    if view == "archived":
        return query.filter(Consumable.status == ITEM_STATUS_ARCHIVED)
    # 主列表默认不展示归档（历史数据归档只读，见 ARCHITECTURE §4.5 第 8 步）
    query = query.filter(Consumable.status != ITEM_STATUS_ARCHIVED)
    condition = _view_condition(view or "all", today)
    if condition is not None:
        query = query.filter(condition)
    return query


def _order_key(view: str | None):
    """排序。

    - due/soon：按到期日升序 = 已超期在前（超期天数降序），其余按剩余天数升序。
      （卡内只含单一 trigger_type，next_due_date / expiry_date 二选一生效，nullslast 兜底）
    - stock：按缺口升序。
    - all/archived：按更新时间倒序。
    """
    if view == "stock":
        return (Consumable.current_stock.asc(), Consumable.id.desc())
    return (Consumable.next_due_date.asc().nullslast(), Consumable.expiry_date.asc().nullslast())


def list_items(
    db: Session,
    keyword: str | None = None,
    category: str | None = None,
    trigger_type: str | None = None,
    view: str | None = None,
    page: int = 1,
    size: int = 20,
    today: date | None = None,
) -> dict:
    """筛选分页列表（归档默认不出现，view=archived 时只返回归档）。

    today 可注入（测试/补扫场景用），缺省取业务时区自然日。
    """
    page = max(1, int(page))
    size = min(max(1, int(size)), 200)
    if today is None:
        today = today_shanghai()
    query = _base_query(db, view, today)
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(or_(Consumable.name.like(like), Consumable.category.like(like),
                                 Consumable.remark.like(like)))
    if category:
        query = query.filter(Consumable.category == category)
    if trigger_type:
        query = query.filter(Consumable.trigger_type == trigger_type)
    total = query.count()
    order = _order_key(view) if view != "archived" else (Consumable.updated_at.desc(),)
    rows = query.order_by(*order).offset((page - 1) * size).limit(size).all()
    return {
        "total": total,
        "page": page,
        "size": size,
        "items": [to_view(row, today) for row in rows],
    }


def to_view(row: Consumable, today: date | None = None) -> dict:
    """ORM 行 -> 视图 dict（含现算状态标签与一键处理按钮）。"""
    if today is None:
        today = today_shanghai()
    status = compute_item_status(row, today)
    button = HANDLE_BUTTONS.get(row.trigger_type or TRIGGER_EXPIRY, {})
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "trigger_type": row.trigger_type,
        "trigger_type_text": TRIGGER_SHORT_LABELS.get(row.trigger_type, row.trigger_type),
        "unit": row.unit or "",
        "cycle_months": row.cycle_months,
        "cycle_days": row.cycle_days,
        "last_replaced_date": format_date(row.last_replaced_date),
        "next_due_date": format_date(row.next_due_date),
        "expiry_date": format_date(row.expiry_date),
        "current_stock": float(row.current_stock) if row.current_stock is not None else None,
        "current_stock_text": fmt_qty(row.current_stock) if row.current_stock is not None else "",
        "low_stock_threshold": (
            float(row.low_stock_threshold) if row.low_stock_threshold is not None else None
        ),
        "low_stock_threshold_text": (
            fmt_qty(row.low_stock_threshold) if row.low_stock_threshold is not None else ""
        ),
        "status": row.status,
        "status_text": STATUS_TEXTS.get(row.status, row.status),
        "last_handled_at": format_datetime(row.last_handled_at),
        "remark": row.remark,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        # 现算状态
        "status_view": status.view,
        "status_view_text": status.view_text,
        "status_label": status.label,
        "status_color": status.color,
        "days_left": status.days_left,
        "overdue_days": status.overdue_days,
        # 一键处理按钮
        "handle_action": button.get("action", ""),
        "handle_label": button.get("label", ""),
    }


def get_item(db: Session, item_id: int) -> Consumable:
    row = (
        db.query(Consumable)
        .filter(Consumable.id == item_id, Consumable.is_deleted.is_(False))
        .one_or_none()
    )
    if row is None:
        raise ApiError(CODE_NOT_FOUND, f"物品不存在：{item_id}", http_status=404)
    return row


def _sanitize_by_type(payload: dict) -> dict:
    """清空与当前类型无关的字段（表单隐藏字段残留不影响数据）。"""
    trigger_type = payload.get("trigger_type", TRIGGER_EXPIRY)
    if trigger_type == TRIGGER_CYCLE:
        payload["expiry_date"] = None
        payload["current_stock"] = None
        payload["low_stock_threshold"] = None
        if payload.get("cycle_months"):
            payload["cycle_days"] = None
    elif trigger_type == TRIGGER_EXPIRY:
        payload["cycle_months"] = None
        payload["cycle_days"] = None
        payload["last_replaced_date"] = None
        payload["next_due_date"] = None
        payload["current_stock"] = None
        payload["low_stock_threshold"] = None
    elif trigger_type == TRIGGER_STOCK:
        payload["cycle_months"] = None
        payload["cycle_days"] = None
        payload["last_replaced_date"] = None
        payload["next_due_date"] = None
        payload["expiry_date"] = None
    return payload


def compute_next_due(payload: dict) -> date | None:
    """周期型下次到期日 = 上次更换日 + 周期（允许手改覆盖）。"""
    if payload.get("trigger_type") != TRIGGER_CYCLE:
        return None
    if payload.get("next_due_date"):
        return payload["next_due_date"]
    last = payload.get("last_replaced_date")
    if last is None:
        return None
    return add_cycle(last, payload.get("cycle_months"), payload.get("cycle_days"))


def _branch_probe(data: dict):
    """把散装 dict 适配为 validate_item_branch 可读的鸭子对象。"""
    from types import SimpleNamespace

    return SimpleNamespace(
        trigger_type=data.get("trigger_type", TRIGGER_EXPIRY),
        last_replaced_date=data.get("last_replaced_date"),
        cycle_months=data.get("cycle_months"),
        cycle_days=data.get("cycle_days"),
        expiry_date=data.get("expiry_date"),
        current_stock=data.get("current_stock"),
        low_stock_threshold=data.get("low_stock_threshold"),
    )


def create_item(db: Session, payload: dict, username: str) -> Consumable:
    """新增物品：分支校验 + 自动算 next_due_date。"""
    data = _sanitize_by_type(dict(payload))
    validate_item_branch(_branch_probe(data))
    row = Consumable(
        name=data["name"].strip(),
        category=(data.get("category") or "其他").strip(),
        trigger_type=data["trigger_type"],
        unit=data.get("unit"),
        cycle_months=data.get("cycle_months"),
        cycle_days=data.get("cycle_days"),
        last_replaced_date=data.get("last_replaced_date"),
        next_due_date=compute_next_due(data),
        expiry_date=data.get("expiry_date"),
        current_stock=data.get("current_stock"),
        low_stock_threshold=data.get("low_stock_threshold"),
        status=data.get("status") or ITEM_STATUS_IN_USE,
        remark=data.get("remark"),
        created_by=username,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_item(db: Session, item_id: int, payload: dict) -> tuple[Consumable, str]:
    """编辑物品。改 trigger_type/日期会重算轮次，返回提示文案。"""
    row = get_item(db, item_id)
    data = _sanitize_by_type(dict(payload))
    old_type = row.trigger_type
    validate_item_branch(_branch_probe(data))
    note = ""
    if data.get("trigger_type") != old_type:
        note = "提醒类型已变更，到期日将按新类型重算"
    for key in (
        "name", "category", "trigger_type", "unit", "cycle_months", "cycle_days",
        "last_replaced_date", "expiry_date", "current_stock", "low_stock_threshold",
        "status", "remark",
    ):
        value = data.get(key)
        if key in ("name", "category", "trigger_type"):
            if value:
                setattr(row, key, value)
        elif key in ("cycle_months", "cycle_days", "last_replaced_date", "expiry_date",
                     "current_stock", "low_stock_threshold", "remark"):
            setattr(row, key, value)
        elif key == "status" and value:
            setattr(row, key, value)
        elif key == "unit":
            setattr(row, key, value)
    # 周期型：重算下次到期日（显式覆盖优先）；非周期型清掉残留到期日
    if row.trigger_type == TRIGGER_CYCLE:
        if data.get("next_due_date"):
            row.next_due_date = data["next_due_date"]
        elif row.last_replaced_date:
            row.next_due_date = add_cycle(row.last_replaced_date, row.cycle_months, row.cycle_days)
    else:
        row.next_due_date = None
    db.commit()
    db.refresh(row)
    return row, note


def set_status(db: Session, item_id: int, status: str) -> Consumable:
    """停用/启用/归档（归档=历史只读，首页与清单默认不展示）。"""
    if status not in (ITEM_STATUS_IN_USE, ITEM_STATUS_DISABLED, ITEM_STATUS_ARCHIVED):
        raise ApiError(CODE_PARAM, f"状态非法：{status}")
    row = get_item(db, item_id)
    row.status = status
    db.commit()
    db.refresh(row)
    return row


def soft_delete(db: Session, item_id: int) -> None:
    from app.utils.timeutil import now_utc

    row = get_item(db, item_id)
    row.is_deleted = True
    row.deleted_at = now_utc()
    db.commit()


def list_categories(db: Session) -> list[str]:
    rows = (
        db.query(Consumable.category)
        .filter(Consumable.is_deleted.is_(False))
        .distinct()
        .order_by(Consumable.category)
        .all()
    )
    return [r[0] for r in rows if r[0]]


def counts_by_view(db: Session, today: date | None = None) -> dict[str, int]:
    """三卡计数（该换了 / 快到期 / 该补货）。"""
    today = today or today_shanghai()
    result: dict[str, int] = {}
    for view in ("due", "soon", "stock"):
        result[view] = _base_query(db, view, today).count()
    return result


def home_summary(db: Session, today: date | None = None, top_n: int = 5) -> dict:
    """首页三卡：计数 + Top N 明细 + 今日推送统计（原四数字卡下沉为小字）。"""
    from app.services.notification_service import today_push_stats

    today = today or today_shanghai()
    # 卡片按提醒类型划分的口径副标题（让用户理解各卡只装哪一类物品）
    CARD_SUBTITLES: dict[str, str] = {
        "due": "周期型物品",
        "soon": "保质期型物品",
        "stock": "",
    }
    cards = []
    for view in ("due", "soon", "stock"):
        page = list_items(db, view=view, page=1, size=top_n, today=today)
        cards.append({
            "view": view,
            "title": VIEW_TABS[view],
            "subtitle": CARD_SUBTITLES.get(view, ""),
            "color": {"due": "red", "soon": "amber", "stock": "orange"}[view],
            "total": page["total"],
            "items": page["items"],
        })
    stats = today_push_stats()
    return {
        "today": today.strftime("%Y-%m-%d"),
        "cards": cards,
        "today_success": stats["today_success"],
        "today_failed": stats["today_failed"],
        "today_pending": stats["today_pending"],
        "today_canceled": stats.get("today_canceled", 0),
        "channel_budgets": stats["channel_budgets"],
    }
