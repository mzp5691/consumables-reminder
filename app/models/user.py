"""用户模型：admin/operator 两角色。"""
from __future__ import annotations

from sqlalchemy import Boolean, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

ROLE_ADMIN = "admin"
ROLE_OPERATOR = "operator"

ROLE_LABELS: dict[str, str] = {ROLE_ADMIN: "管理员", ROLE_OPERATOR: "录入者"}

MAX_LOGIN_FAILURES = 5
LOGIN_LOCK_MINUTES = 10


class User(Base, TimestampMixin):
    """内网简单账号体系。password 为 bcrypt 哈希。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default=ROLE_OPERATOR)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
