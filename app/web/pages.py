"""页面路由（Jinja2 服务端渲染，v0.3 家居化）。全部页面强制登录。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.channel import CHANNEL_TYPE_LABELS, Channel
from app.models.consumable import DEFAULT_CATEGORIES
from app.models.reminder_rule import DEFAULT_ADVANCE_DAYS, DEFAULT_TEMPLATES, OVERDUE_LABELS, ReminderRule
from app.models.user import ROLE_ADMIN, User
from app.services import (
    auth_service,
    handle_service,
    item_service,
    notification_service,
    rule_service,
)
from app.services.channel_service import CHANNEL_CONFIG_FIELDS, default_config, to_view as channel_view
from app.services.item_service import VIEW_TABS
from app.utils.security import SESSION_COOKIE_NAME, read_session_token
from app.utils.timeutil import (
    TRIGGER_LABELS,
    TRIGGER_SHORT_LABELS,
    TRIGGER_TYPES,
    today_shanghai,
)

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))

router = APIRouter(include_in_schema=False)


def _current_user(request: Request, db: Session) -> User | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user_id = read_session_token(token) if token else None
    if user_id is None:
        return None
    user = db.get(User, user_id)
    if user is None or not user.enabled:
        return None
    return user


def _ctx(request: Request, user: User, **extra) -> dict:
    """公共上下文：用户、角色、导航、常量。"""
    context = {
        "request": request,
        "user": user,
        "is_admin": user.role == ROLE_ADMIN,
        "trigger_labels": TRIGGER_LABELS,
        "trigger_short": TRIGGER_SHORT_LABELS,
        "trigger_types": TRIGGER_TYPES,
        "default_categories": list(DEFAULT_CATEGORIES),
    }
    context.update(extra)
    return context


def _redirect_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=302)


@router.get("/login")
def login_page(request: Request, db: Session = Depends(get_db)):
    user = _current_user(request, db)
    if user is not None:
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse(request, "login.html", {"request": request})


@router.get("/")
def index(request: Request, db: Session = Depends(get_db)):
    """首页：该换了 / 快到期 / 该补货 三卡（每卡 Top5 + 查看全部 + 一键处理按钮）。"""
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    summary = item_service.home_summary(db)
    return templates.TemplateResponse(
        request, "index.html", _ctx(request, user, summary=summary)
    )


@router.get("/items")
def items_page(
    request: Request,
    keyword: str | None = None,
    category: str | None = None,
    trigger_type: str | None = None,
    view: str | None = None,
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    result = item_service.list_items(
        db, keyword=keyword, category=category, trigger_type=trigger_type,
        view=view, page=page, size=20,
    )
    total_pages = max(1, (result["total"] + result["size"] - 1) // result["size"])
    return templates.TemplateResponse(
        request,
        "items.html",
        _ctx(
            request, user,
            items=result["items"],
            total=result["total"],
            page=result["page"],
            total_pages=total_pages,
            categories=item_service.list_categories(db),
            view_tabs=VIEW_TABS,
            filters={
                "keyword": keyword or "",
                "category": category or "",
                "trigger_type": trigger_type or "",
                "view": view or "all",
            },
        ),
    )


@router.get("/items/new")
def item_new_page(request: Request, db: Session = Depends(get_db)):
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    return templates.TemplateResponse(
        request, "item_form.html",
        _ctx(request, user, item=None, history=[], today=today_shanghai().strftime("%Y-%m-%d")),
    )


@router.get("/items/{item_id}/edit")
def item_edit_page(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    row = item_service.get_item(db, item_id)
    return templates.TemplateResponse(
        request, "item_form.html",
        _ctx(
            request, user,
            item=item_service.to_view(row),
            history=handle_service.list_item_history(db, item_id),
            today=today_shanghai().strftime("%Y-%m-%d"),
        ),
    )


@router.get("/pending")
def pending_page(
    request: Request,
    tab: str = "due",
    page: int = 1,
    db: Session = Depends(get_db),
):
    """待处理：该换了 / 快到期 / 该补货 / 全部（支持批量处理）。"""
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    view = tab if tab in ("due", "soon", "stock", "all", "archived") else "due"
    result = item_service.list_items(db, view=view, page=page, size=20)
    total_pages = max(1, (result["total"] + result["size"] - 1) // result["size"])
    return templates.TemplateResponse(
        request,
        "pending.html",
        _ctx(
            request, user,
            items=result["items"],
            total=result["total"],
            page=result["page"],
            total_pages=total_pages,
            tab=view,
            view_tabs=VIEW_TABS,
            today=today_shanghai().strftime("%Y-%m-%d"),
        ),
    )


@router.get("/history")
def history_page(
    request: Request,
    subject_id: int | None = None,
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    """更换/处理历史：按物品分组的时间线。"""
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    df = date.fromisoformat(date_from) if date_from else None
    dt = date.fromisoformat(date_to) if date_to else None
    result = handle_service.list_history(
        db, subject_id=subject_id, date_from=df, date_to=dt, page=page, size=100
    )
    grouped: dict[str, list[dict]] = {}
    for row in result["items"]:
        grouped.setdefault(row["subject_name"], []).append(row)
    items = item_service.list_items(db, page=1, size=200)["items"]
    return templates.TemplateResponse(
        request,
        "history.html",
        _ctx(
            request, user,
            grouped=grouped,
            total=result["total"],
            items=items,
            filters={
                "subject_id": subject_id or "",
                "date_from": date_from,
                "date_to": date_to,
            },
        ),
    )


@router.get("/members")
def members_page(request: Request, db: Session = Depends(get_db)):
    """家庭成员账号管理（admin）：新增成员 / 重置密码 / 停用启用。"""
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    if user.role != ROLE_ADMIN:
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse(
        request,
        "members.html",
        _ctx(request, user, members=auth_service.list_users(db)),
    )


@router.get("/rules")
def rules_page(request: Request, db: Session = Depends(get_db)):
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    rules = db.query(ReminderRule).order_by(ReminderRule.id.desc()).all()
    channels = db.query(Channel).filter(Channel.enabled.is_(True)).all()
    return templates.TemplateResponse(
        request,
        "rules.html",
        _ctx(
            request, user,
            rules=[rule_service.to_view(db, r) for r in rules],
            channels=[{"id": c.id, "name": c.name, "channel_type": c.channel_type} for c in channels],
            overdue_labels=OVERDUE_LABELS,
            default_advance=DEFAULT_ADVANCE_DAYS,
            default_templates=DEFAULT_TEMPLATES,
        ),
    )


@router.get("/channels")
def channels_page(request: Request, db: Session = Depends(get_db)):
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    rows = db.query(Channel).order_by(Channel.id).all()
    return templates.TemplateResponse(
        request,
        "channels.html",
        _ctx(
            request, user,
            channels=[channel_view(db, c) for c in rows],
            channel_types=CHANNEL_TYPE_LABELS,
            defaults={
                "fields": CHANNEL_CONFIG_FIELDS,
                "config_default": {k: default_config(k) for k in CHANNEL_CONFIG_FIELDS},
            },
        ),
    )


@router.get("/notifications")
def notifications_page(
    request: Request,
    status: str = "",
    rule_id: int | None = None,
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = _current_user(request, db)
    if user is None:
        return _redirect_login()
    df = date.fromisoformat(date_from) if date_from else None
    dt = date.fromisoformat(date_to) if date_to else None
    result = notification_service.list_notifications(
        db, status=status or None, rule_id=rule_id, date_from=df, date_to=dt,
        page=page, size=20,
    )
    rules = db.query(ReminderRule).order_by(ReminderRule.id.desc()).all()
    total_pages = max(1, (result["total"] + result["size"] - 1) // result["size"])
    return templates.TemplateResponse(
        request,
        "notifications.html",
        _ctx(
            request, user,
            items=result["items"],
            total=result["total"],
            page=result["page"],
            total_pages=total_pages,
            rules=[{"id": r.id, "name": r.name} for r in rules],
            filters={
                "status": status or "",
                "rule_id": rule_id or "",
                "date_from": date_from or "",
                "date_to": date_to or "",
            },
        ),
    )
