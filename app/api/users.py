"""家庭成员账号管理 API（admin 专用）：列表 / 新增 / 重置密码 / 停用启用。

设计取舍（用户拍板）：每人一个账号，能登录、能记操作人即可；
不做复杂权限体系，不做删除（停用代替，保留历史操作留痕）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.database import get_db
from app.models.user import ROLE_OPERATOR, User
from app.services import auth_service
from app.utils.responses import ok

router = APIRouter(prefix="/api/users", tags=["users"])


class UserCreateBody(BaseModel):
    """新增家庭成员账号。"""

    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=6, max_length=64)
    role: str = ROLE_OPERATOR


class PasswordBody(BaseModel):
    """重置密码。"""

    password: str = Field(min_length=6, max_length=64)


class EnabledBody(BaseModel):
    """停用/启用。"""

    enabled: bool = True


@router.get("")
def list_users(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return ok(auth_service.list_users(db))


@router.post("")
def create_user(
    payload: UserCreateBody,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = auth_service.create_user(db, payload.username, payload.password, payload.role)
    return ok({"id": user.id, "username": user.username, "role": user.role}, "成员已添加")


@router.post("/{user_id}/password")
def reset_password(
    user_id: int,
    payload: PasswordBody,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = auth_service.reset_password(db, user_id, payload.password)
    return ok({"id": user.id, "username": user.username}, "密码已重置")


@router.post("/{user_id}/enabled")
def set_enabled(
    user_id: int,
    payload: EnabledBody,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = auth_service.set_enabled(db, user_id, payload.enabled)
    return ok({"id": user.id, "enabled": user.enabled}, "已启用" if user.enabled else "已停用")
