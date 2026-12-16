"""应用服务层：鉴权（登录/锁定/角色）。"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy.orm import Session

from app.models.user import (
    LOGIN_LOCK_MINUTES,
    MAX_LOGIN_FAILURES,
    ROLE_ADMIN,
    ROLE_LABELS,
    ROLE_OPERATOR,
    User,
)
from app.utils.responses import (
    ApiError,
    CODE_FORBIDDEN,
    CODE_NOT_FOUND,
    CODE_PARAM,
    CODE_UNAUTHORIZED,
)
from app.utils.security import hash_password, verify_password
from app.utils.timeutil import now_utc

logger = logging.getLogger(__name__)

# 进程内登录失败锁定表：{username: (fail_count, lock_until_utc)}
_login_failures: dict[str, tuple[int, object]] = {}


def _lock_state(username: str) -> tuple[int, object | None]:
    state = _login_failures.get(username)
    if not state:
        return 0, None
    fail_count, lock_until = state
    if lock_until is not None and now_utc() < lock_until:  # type: ignore[operator]
        return fail_count, lock_until
    return fail_count, None


def register_failure(username: str) -> None:
    fail_count, lock_until = _lock_state(username)
    fail_count += 1
    if fail_count >= MAX_LOGIN_FAILURES:
        lock_until = now_utc() + timedelta(minutes=LOGIN_LOCK_MINUTES)
        _login_failures[username] = (0, lock_until)
        logger.warning("event=login_locked username=%s until=%s", username, lock_until)
    else:
        _login_failures[username] = (fail_count, lock_until)


def clear_failures(username: str) -> None:
    _login_failures.pop(username, None)


def authenticate(db: Session, username: str, password: str) -> User:
    """登录校验：锁定检查 -> 用户存在 -> bcrypt 校验 -> enabled。失败统一 3001 语义。"""
    if not username or not password:
        raise ApiError(CODE_PARAM, "用户名与密码不能为空", http_status=400)
    fail_count, lock_until = _lock_state(username)
    if lock_until is not None:
        raise ApiError(
            CODE_UNAUTHORIZED,
            f"登录失败次数过多，请 {LOGIN_LOCK_MINUTES} 分钟后重试",
            http_status=401,
        )
    user = db.query(User).filter(User.username == username).one_or_none()
    if user is None or not verify_password(password, user.password_hash):
        register_failure(username)
        raise ApiError(CODE_UNAUTHORIZED, "用户名或密码错误", http_status=401)
    if not user.enabled:
        raise ApiError(CODE_FORBIDDEN, "账号已停用", http_status=403)
    clear_failures(username)
    return user


def create_user(
    db: Session, username: str, password: str, role: str = ROLE_OPERATOR, enabled: bool = True
) -> User:
    """创建用户（create_admin / 后续用户管理用）。"""
    if role not in (ROLE_ADMIN, ROLE_OPERATOR):
        raise ApiError(CODE_PARAM, f"角色非法：{role}")
    exists = db.query(User).filter(User.username == username).one_or_none()
    if exists is not None:
        raise ApiError(CODE_PARAM, f"用户名已存在：{username}")
    user = User(
        username=username,
        password_hash=hash_password(password),
        role=role,
        enabled=enabled,
    )
    db.add(user)
    db.commit()
    return user


def is_admin(user: User) -> bool:
    return user.role == ROLE_ADMIN


def ensure_admin(user: User) -> None:
    if not is_admin(user):
        raise ApiError(CODE_FORBIDDEN, "需要管理员权限", http_status=403)


# ---------------- 家庭成员账号管理（admin 专用，不做复杂权限体系） ----------------

def list_users(db: Session) -> list[dict]:
    """家庭成员列表（不含密码哈希）。"""
    rows = db.query(User).order_by(User.id).all()
    return [
        {
            "id": u.id,
            "username": u.username,
            "role": u.role,
            "role_label": ROLE_LABELS.get(u.role, u.role),
            "enabled": u.enabled,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in rows
    ]


def get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise ApiError(CODE_NOT_FOUND, f"用户不存在：{user_id}", http_status=404)
    return user


def reset_password(db: Session, user_id: int, new_password: str) -> User:
    """重置密码（admin 代家庭成员重置，忘记密码场景）。"""
    if not new_password or len(new_password) < 6:
        raise ApiError(CODE_PARAM, "密码至少 6 位")
    user = get_user(db, user_id)
    user.password_hash = hash_password(new_password)
    db.commit()
    db.refresh(user)
    clear_failures(user.username)
    logger.info("event=password_reset user_id=%s username=%s", user.id, user.username)
    return user


def set_enabled(db: Session, user_id: int, enabled: bool) -> User:
    """停用/启用账号（停用后无法登录，历史操作记录保留）。"""
    user = get_user(db, user_id)
    user.enabled = bool(enabled)
    db.commit()
    db.refresh(user)
    logger.info("event=user_enabled_changed user_id=%s enabled=%s", user.id, user.enabled)
    return user
