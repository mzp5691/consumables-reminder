"""应用入口：FastAPI 组装 + 健康检查 + 启动补扫 + 调度器线程。

生产运行：python app/main.py（uvicorn，无 reload）；NSSM 注册 Windows 服务。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.utils.logging_conf import setup_logging
from app.utils.responses import ApiError, CODE_CONFLICT, CODE_INTERNAL

setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动：建表（幂等）+ 启动补扫 + 调度器
    from app.database import init_db

    init_db()
    if not settings.is_test_env:
        from app.scheduler.catchup import catch_up
        from app.scheduler.runner import start_scheduler

        start_scheduler()
        catch_up()
    yield
    if not settings.is_test_env:
        from app.scheduler.runner import stop_scheduler

        stop_scheduler()


app = FastAPI(title="耗材到期提醒系统", version="1.0.0", lifespan=lifespan)


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_body())


# 唯一键冲突关键字（SQLite / MySQL 两种措辞）
_UNIQUE_HINTS = ("unique constraint", "duplicate entry", "duplicate key", "is not unique")


def _integrity_is_unique(exc: IntegrityError) -> bool:
    """判断 IntegrityError 是否为唯一键冲突（-> 2002），其余 DB 约束 -> 4001。"""
    detail = f"{getattr(exc, 'orig', '')}{exc}".lower()
    return any(hint in detail for hint in _UNIQUE_HINTS)


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError) -> JSONResponse:
    """数据库约束冲突 -> 业务码，绝不把 SQL 原文抛给前端（详情只进日志）。"""
    is_unique = _integrity_is_unique(exc)
    logger.warning(
        "event=integrity_error unique=%s path=%s detail=%s",
        is_unique, request.url.path, str(getattr(exc, "orig", exc))[:300],
    )
    if is_unique:
        return JSONResponse(
            status_code=409,
            content={
                "code": CODE_CONFLICT,
                "data": None,
                "message": "该记录已存在（重复提交或唯一键冲突），请刷新页面后重试",
            },
        )
    return JSONResponse(
        status_code=500,
        content={
            "code": CODE_INTERNAL,
            "data": None,
            "message": "数据保存失败：有必填字段未填写或格式不符，请检查表单后重试",
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # 完整堆栈只进日志，响应里不回显 SQL / 文件路径（前端只需知道"找管理员看日志"）
    logger.exception("event=unhandled_error path=%s", request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "code": CODE_INTERNAL,
            "data": None,
            "message": "服务器内部错误，请稍后重试（详情见 logs/app.log）",
        },
    )


# API 路由
from app.api.auth import router as auth_router  # noqa: E402
from app.api.channels import router as channels_router  # noqa: E402
from app.api.consumables import router as consumables_router  # noqa: E402
from app.api.home import router as home_router  # noqa: E402
from app.api.notifications import router as notifications_router  # noqa: E402
from app.api.rules import router as rules_router  # noqa: E402
from app.api.scan import router as scan_router  # noqa: E402
from app.api.users import router as users_router  # noqa: E402

app.include_router(auth_router)
app.include_router(consumables_router)
app.include_router(home_router)
app.include_router(rules_router)
app.include_router(channels_router)
app.include_router(notifications_router)
app.include_router(users_router)
app.include_router(scan_router)

# 页面路由
from app.web.pages import router as pages_router  # noqa: E402

app.include_router(pages_router)

# 静态资源
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/healthz")
def healthz():
    return {"code": 0, "data": {"status": "ok", "env": settings.APP_ENV}, "message": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=False,  # Windows 生产入口禁用 reload（后台调度线程与 reload 不兼容）
    )
