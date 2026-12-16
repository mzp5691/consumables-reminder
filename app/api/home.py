"""首页与待处理 API（v0.3）：三卡汇总 + 待处理列表。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.database import get_db
from app.models.user import User
from app.services import item_service
from app.utils.responses import ok

router = APIRouter(prefix="/api", tags=["home"])


@router.get("/home/summary")
def home_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """三卡：该换了 / 快到期 / 该补货（各含 Top5 明细与一键处理按钮信息）。"""
    return ok(item_service.home_summary(db))


@router.get("/home/counts")
def home_counts(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(item_service.counts_by_view(db))


@router.get("/pending/list")
def pending_list(
    tab: str = "due",
    page: int = 1,
    size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """待处理清单：tab = due|soon|stock|all（原到期清单页）。"""
    view = tab if tab in ("due", "soon", "stock", "all") else "all"
    return ok(item_service.list_items(db, view=view, page=page, size=size))


# ---------------- v0.2 兼容别名（ARCHITECTURE v1.2 §8：保留一版） ----------------
# QA/旧脚本仍可能调用 /api/expiry/*，语义映射到新的三卡口径，避免 404。

@router.get("/expiry/summary")
def expiry_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """兼容：等价 /api/home/summary（该换了 / 快到期 / 该补货）。"""
    return ok(item_service.home_summary(db))


@router.get("/expiry/list")
def expiry_list(
    tab: str = "due",
    page: int = 1,
    size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """兼容：tab 兼容旧值 expiry_group/expired 等，统一映射到 due/soon/stock/all。"""
    mapping = {"expired": "due", "d7": "soon", "d30": "soon", "due": "due",
               "soon": "soon", "stock": "stock", "all": "all"}
    view = mapping.get(tab, "all")
    return ok(item_service.list_items(db, view=view, page=page, size=size))
