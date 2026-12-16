"""通知记录 API：查询 + 手动重发（admin）。"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.database import get_db
from app.models.user import User
from app.services import notification_service
from app.utils.responses import ok

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("")
def list_notifications(
    status: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    subject_type: str | None = None,
    rule_id: int | None = None,
    page: int = 1,
    size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(notification_service.list_notifications(
        db, status=status, date_from=date_from, date_to=date_to,
        subject_type=subject_type, rule_id=rule_id, page=page, size=size,
    ))


@router.post("/{notification_id}/resend")
def resend(notification_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return ok(notification_service.resend_notification(db, notification_id))
