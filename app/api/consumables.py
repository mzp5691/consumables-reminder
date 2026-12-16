"""物品 API（v0.3）：CRUD + 一键处理 + 处理历史 + Excel 导入导出。

路径沿用 `/api/consumables`（ARCHITECTURE v1.2 §8 已确认，前端模板与既有测试依赖），
新增 `/api/consumables/{id}/handle`、`/api/consumables/{id}/history`、`/api/history`。
"""
from __future__ import annotations

import logging
from datetime import date

from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import settings
from app.database import get_db
from app.models.user import User
from app.schemas.consumable import ItemCreate, ItemUpdate
from app.schemas.handle import HandleRequest
from app.services import excel_service, handle_service, item_service
from app.utils.responses import ApiError, CODE_EXCEL, ok
from app.utils.timeutil import now_utc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["consumables"])

_XLSX_MAGIC = b"PK"


@router.get("/consumables")
def list_items(
    keyword: str | None = None,
    category: str | None = None,
    trigger_type: str | None = None,
    view: str | None = None,
    page: int = 1,
    size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """清单：view=due|soon|stock|archived|all + 分类/类型/关键词筛选。"""
    return ok(item_service.list_items(
        db, keyword=keyword, category=category, trigger_type=trigger_type,
        view=view, page=page, size=size,
    ))


@router.post("/consumables")
def create_item(
    payload: ItemCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = item_service.create_item(db, payload.model_dump(), user.username)
    data = item_service.to_view(row)
    data["period_key"] = handle_service.period_key_of(row)
    return ok(data, "已保存")


@router.post("/consumables/import")
async def import_items(
    file: UploadFile,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data = await file.read()
    if len(data) > settings.UPLOAD_MAX_MB * 1024 * 1024:
        raise ApiError(CODE_EXCEL, f"文件超过 {settings.UPLOAD_MAX_MB}MB 上限")
    if not data.startswith(_XLSX_MAGIC):
        raise ApiError(CODE_EXCEL, "请上传 .xlsx 格式文件")
    result = excel_service.import_upload(data, user.username)
    return ok(result.model_dump(), "导入完成" if result.success else "导入失败，已整批回滚")


@router.get("/consumables/template")
def download_template(user: User = Depends(get_current_user)):
    data = excel_service.build_template()
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=item_template.xlsx"},
    )


@router.get("/consumables/export")
def export_items(
    keyword: str | None = None,
    category: str | None = None,
    trigger_type: str | None = None,
    view: str | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = item_service.list_items(
        db, keyword=keyword, category=category, trigger_type=trigger_type,
        view=view, page=1, size=10000,
    )
    data = excel_service.export_items(result["items"])
    filename = f"items_{now_utc().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/consumables/categories")
def list_categories(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(item_service.list_categories(db))


@router.get("/history")
def global_history(
    subject_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = 1,
    size: int = 50,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """全局处理历史（可按物品/日期筛选）。"""
    return ok(handle_service.list_history(
        db, subject_id=subject_id, date_from=date_from, date_to=date_to, page=page, size=size,
    ))


@router.get("/consumables/{item_id}")
def get_item(
    item_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = item_service.get_item(db, item_id)
    data = item_service.to_view(row)
    data["period_key"] = handle_service.period_key_of(row)
    return ok(data)


@router.put("/consumables/{item_id}")
def update_item(
    item_id: int,
    payload: ItemUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """编辑物品；改类型/日期=新轮次，返回 recalc_hint 供前端提示"可能再次提醒"。"""
    row, note = item_service.update_item(db, item_id, payload.model_dump())
    data = item_service.to_view(row)
    data["period_key"] = handle_service.period_key_of(row)
    data["recalc_hint"] = note
    return ok(data, note or "已保存")


@router.delete("/consumables/{item_id}")
def delete_item(
    item_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item_service.soft_delete(db, item_id)
    return ok(None, "已删除")


@router.post("/consumables/{item_id}/status")
def set_status(
    item_id: int,
    payload: dict,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """停用 / 启用 / 归档（归档=历史只读）。"""
    row = item_service.set_status(db, item_id, payload.get("status", ""))
    return ok(item_service.to_view(row), "状态已更新")


@router.post("/consumables/{item_id}/handle")
def handle_item(
    item_id: int,
    payload: HandleRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """一键处理（已更换/已用完/已丢弃/已补货）：单事务写日志 + 重置轮次，幂等。"""
    result = handle_service.handle_item(
        db,
        item_id=item_id,
        action=payload.action,
        handled_date=payload.handled_date,
        note=payload.note,
        cost=payload.cost,
        quantity=payload.quantity,
        operator=user.username,
    )
    return ok(result, result["message"])


@router.get("/consumables/{item_id}/history")
def item_history(
    item_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(handle_service.list_item_history(db, item_id))
