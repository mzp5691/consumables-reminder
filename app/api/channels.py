"""通道 API：CRUD（admin）+ 测试连通。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.database import get_db
from app.models.channel import Channel
from app.models.user import User
from app.schemas.channel import ChannelIn
from app.services import channel_service
from app.utils.responses import ok

router = APIRouter(prefix="/api/channels", tags=["channels"])


@router.get("")
def list_channels(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return ok([channel_service.to_view(db, c) for c in db.query(Channel).order_by(Channel.id).all()])


@router.post("")
def create_channel(payload: ChannelIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = channel_service.create_channel(db, payload.model_dump())
    return ok(channel_service.to_view(db, row), "通道已创建")


@router.put("/{channel_id}")
def update_channel(channel_id: int, payload: ChannelIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = channel_service.update_channel(db, channel_id, payload.model_dump())
    return ok(channel_service.to_view(db, row), "通道已更新")


@router.delete("/{channel_id}")
def delete_channel(channel_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    channel_service.delete_channel(db, channel_id)
    return ok(None, "通道已删除")


@router.post("/{channel_id}/test")
def test_channel(channel_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return ok(channel_service.test_channel(db, channel_id))
