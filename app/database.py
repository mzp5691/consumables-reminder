"""SQLAlchemy engine / session 工厂。SQLite 启用 WAL + busy_timeout。"""
from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.utils.timeutil import now_utc

logger = logging.getLogger(__name__)

_IS_SQLITE = settings.database_url_resolved.startswith("sqlite")


def _make_engine():
    url = settings.database_url_resolved
    if _IS_SQLITE:
        # sqlite 相对路径已在 settings 解析为绝对路径；确保父目录存在
        raw = url[len("sqlite:///"):]
        if raw and not raw.startswith(":memory:"):
            Path(raw).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 10},
            pool_pre_ping=True,
        )
    return create_engine(url, pool_size=5, pool_pre_ping=True, pool_recycle=3600)


engine = _make_engine()

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

if _IS_SQLITE:

    @event.listens_for(engine, "connect")
    def _sqlite_pragma(dbapi_connection, connection_record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def get_db() -> Session:
    """FastAPI 依赖：请求级 session。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """建表（幂等）。生产环境推荐 alembic upgrade head；此处保证开发/测试可用。"""
    import app.models  # noqa: F401 确保全部模型注册到 metadata

    from app.models.base import Base

    Base.metadata.create_all(engine)
    logger.info("event=init_db_done url=%s ts=%s", settings.DATABASE_URL, now_utc())
