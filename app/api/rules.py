"""规则 API：CRUD（admin 管理，operator 只读）+ 预览 + 测试发送 + 启停。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.database import get_db
from app.models.reminder_rule import ReminderRule
from app.models.user import ROLE_ADMIN, User
from app.schemas.rule import RuleIn
from app.services import rule_service
from app.utils.responses import ok

router = APIRouter(prefix="/api/rules", tags=["rules"])


@router.get("")
def list_rules(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rules = db.query(ReminderRule).order_by(ReminderRule.id.desc()).all()
    return ok([rule_service.to_view(db, r) for r in rules])


@router.post("")
def create_rule(payload: RuleIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rule = rule_service.create_rule(db, payload.model_dump())
    return ok(rule_service.to_view(db, rule), "规则已创建")


@router.put("/{rule_id}")
def update_rule(rule_id: int, payload: RuleIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rule = rule_service.update_rule(db, rule_id, payload.model_dump())
    return ok(rule_service.to_view(db, rule), "规则已更新")


@router.post("/{rule_id}/toggle")
def toggle_rule(rule_id: int, payload: dict, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rule = rule_service.toggle_rule(db, rule_id, bool(payload.get("enabled", True)))
    return ok(rule_service.to_view(db, rule), "状态已更新")


@router.delete("/{rule_id}")
def delete_rule(rule_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rule_service.delete_rule(db, rule_id)
    return ok(None, "规则已删除")


@router.post("/{rule_id}/preview")
def preview_rule(rule_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return ok(rule_service.preview_rule(db, rule_id))


@router.post("/{rule_id}/test-send")
def test_send(rule_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return ok(rule_service.test_send_rule(db, rule_id))
