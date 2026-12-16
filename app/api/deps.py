"""API 依赖注入：登录态与角色。未登录访问任何 /api 返回 3001。"""
from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import ROLE_ADMIN, User
from app.utils.responses import ApiError, CODE_FORBIDDEN, CODE_UNAUTHORIZED
from app.utils.security import SESSION_COOKIE_NAME, read_session_token


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user_id = read_session_token(token) if token else None
    if user_id is None:
        raise ApiError(CODE_UNAUTHORIZED, "未登录", http_status=401)
    user = db.get(User, user_id)
    if user is None or not user.enabled:
        raise ApiError(CODE_UNAUTHORIZED, "登录态失效，请重新登录", http_status=401)
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != ROLE_ADMIN:
        raise ApiError(CODE_FORBIDDEN, "需要管理员权限", http_status=403)
    return user
